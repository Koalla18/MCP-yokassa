"""FastAPI application factory with security headers, reverse-proxy support, body limits, and DomainError translation."""

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ...bootstrap.container import AppContainer
from ...bootstrap.worker import MonitoringWorker
from ...domain.errors import (
    ConflictError,
    DomainError,
    ExternalGatewayUnavailableError,
    NotFoundError,
    PermissionDeniedError,
    PolicyViolationError,
    UnauthorizedActorError,
    ValidationDomainError,
)
from .auth import create_session_dependency, verify_basic_auth
from .routes import build_router

CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'"
)
PROBE_PATHS = frozenset({"/api/health/live", "/api/health/ready"})


def _status_for_domain_error(exc: DomainError) -> int:
    if isinstance(exc, UnauthorizedActorError):
        return 401
    if isinstance(exc, PermissionDeniedError):
        return 403
    if isinstance(exc, NotFoundError):
        return 404
    if isinstance(exc, (ConflictError, PolicyViolationError)):
        return 409
    if isinstance(exc, ValidationDomainError):
        return 422
    if isinstance(exc, ExternalGatewayUnavailableError):
        return 503
    return 400


def create_http_app(container: AppContainer) -> FastAPI:
    settings = container.settings
    worker = MonitoringWorker(container)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        container.startup()
        task = asyncio.create_task(worker.run_forever()) if settings.monitoring_enabled else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            container.shutdown()

    app = FastAPI(
        title="PaymentOps Autopilot",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.container = container
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        if settings.test_shop is not None and request.url.path not in PROBE_PATHS:
            if not verify_basic_auth(request.headers.get("authorization", ""), settings.test_shop.operator_password):
                return Response(
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="PaymentOps test shop"'},
                )
        if request.method == "POST":
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > settings.max_body_bytes:
                    return JSONResponse({"detail": "Слишком большой запрос"}, status_code=413)
                body.extend(chunk)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = CSP_HEADER
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, _exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": "Проверьте формат, валюту, сумму и обязательные поля запроса"},
        )

    @app.exception_handler(DomainError)
    async def handle_domain_error(_request: Request, exc: DomainError):
        return JSONResponse(
            status_code=_status_for_domain_error(exc),
            content={"detail": exc.message},
        )

    session_dep = create_session_dependency(container.uow_factory, container.clock)
    app.include_router(build_router(container, session_dep))

    static_dir = settings.static_dir
    if static_dir.joinpath("index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="operator")
    return app
