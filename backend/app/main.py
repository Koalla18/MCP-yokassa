"""ASGI entrypoint and thin compatibility factory delegating to Bootstrap + HTTP Presentation."""

from typing import Callable

from fastapi import FastAPI

from .application.ports import Clock, LLMProvider, PaymentGateway
from .bootstrap.container import AppContainer
from .infrastructure.config import AppSettings, TestShopSettings
from .infrastructure.persistence.repositories import PostgresUnitOfWorkFactory
from .presentation.http.app import create_http_app


def create_app(
    database_url: str | None = None,
    *,
    gateway_factory: Callable[[PostgresUnitOfWorkFactory], PaymentGateway] | None = None,
    model: LLMProvider | None = None,
    monitoring: bool = True,
    auto_migrate: bool = False,
    live: TestShopSettings | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    """Create a FastAPI app wired through AppContainer with zero import-time side effects."""
    settings = AppSettings.from_env(
        database_url=database_url,
        test_shop=live,
        monitoring_enabled=monitoring,
        auto_migrate=auto_migrate,
        env={} if (database_url is not None or live is not None or model is not None) else None,
    )
    container = AppContainer(
        settings,
        clock=clock,
        gateway_factory=gateway_factory,
        llm_provider=model,
    )
    return create_http_app(container)


def configured_app() -> FastAPI:
    container = AppContainer.build()
    return create_http_app(container)


_DEFAULT_APP: FastAPI | None = None


def __getattr__(name: str):
    """PEP 562 lazy ASGI app resolution so importing create_app never triggers env/DB side effects."""
    global _DEFAULT_APP
    if name == "app":
        if _DEFAULT_APP is None:
            _DEFAULT_APP = configured_app()
        return _DEFAULT_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
