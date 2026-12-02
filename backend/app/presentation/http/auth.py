"""HTTP BasicAuth (live test shop) and cookie+CSRF+Origin session guard."""

import base64
import binascii
from dataclasses import dataclass
import hashlib
import secrets

from fastapi import Request, Response

from ...application.ports import Clock, UnitOfWorkFactory
from ...domain.errors import PermissionDeniedError

SESSION_COOKIE = "paymentops_operator"
SESSION_TTL_SECONDS = 8 * 3600


@dataclass(frozen=True)
class ActorSession:
    principal: str
    csrf_token: str


def verify_basic_auth(authorization_header: str, expected_password: str) -> bool:
    scheme, _, payload = authorization_header.partition(" ")
    try:
        supplied = base64.b64decode(payload, validate=True) if scheme.lower() == "basic" else b""
    except (ValueError, binascii.Error):
        supplied = b""
    return secrets.compare_digest(supplied, ("operator:" + expected_password).encode())


def create_session_dependency(uow_factory: UnitOfWorkFactory, clock: Clock):
    """Build a FastAPI dependency that uses read-only transactions on valid GET sessions."""

    def resolve_session(request: Request, response: Response) -> ActorSession:
        token = request.cookies.get(SESSION_COOKIE, "")
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = clock.timestamp()

        with uow_factory.begin(write=False) as uow:
            existing_csrf = uow.sessions.get_csrf(digest, now)

        if request.method != "GET":
            supplied_csrf = request.headers.get("X-CSRF-Token", "")
            if not existing_csrf or not secrets.compare_digest(existing_csrf.encode(), supplied_csrf.encode()):
                raise PermissionDeniedError(
                    "Сессия истекла или отсутствует подтверждение запроса",
                    code="invalid_csrf",
                )
            origin = request.headers.get("Origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                raise PermissionDeniedError(
                    "Источник запроса не совпадает с приложением",
                    code="origin_mismatch",
                )
            return ActorSession(principal=digest, csrf_token=existing_csrf)

        if existing_csrf is not None:
            return ActorSession(principal=digest, csrf_token=existing_csrf)

        new_token = secrets.token_urlsafe(32)
        new_csrf = secrets.token_urlsafe(24)
        new_digest = hashlib.sha256(new_token.encode()).hexdigest()
        with uow_factory.begin(write=True) as uow:
            uow.sessions.create(new_digest, new_csrf, now + SESSION_TTL_SECONDS, now)
        response.set_cookie(
            SESSION_COOKIE,
            new_token,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            max_age=SESSION_TTL_SECONDS,
            path="/api/",
        )
        return ActorSession(principal=new_digest, csrf_token=new_csrf)

    return resolve_session
