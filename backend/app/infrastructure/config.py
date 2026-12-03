"""Centralized, eagerly validated server configuration. Only module reading os.environ."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
import os
from pathlib import Path
import re

from sqlalchemy import URL

from ..application.ports import ModelError

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROFILES = {"studio": "Студия бронирования", "workshop": "Сервисная мастерская"}
DEFAULT_MONITOR_INTERVAL = 60
DEFAULT_BODY_LIMIT_BYTES = 256_000
DEFAULT_LOCAL_DATABASE_URL = "postgresql+psycopg://paymentops:paymentops@127.0.0.1:5432/paymentops"
VALID_APP_ENVS = frozenset({"development", "production", "test"})


def normalize_database_url(url: str) -> str:
    """Normalize PostgreSQL URLs to the SQLAlchemy + Psycopg 3 driver dialect."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("DATABASE_URL must not be empty")
    if cleaned.startswith("postgresql+psycopg://"):
        return cleaned
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    raise ValueError("Only PostgreSQL DATABASE_URL values are supported (postgresql+psycopg:// or postgresql://)")


def resolve_database_url(
    env: dict[str, str] | None = None,
    *,
    explicit: str | None = None,
) -> str:
    """Resolve PostgreSQL connection URL from explicit override, DATABASE_URL, or POSTGRES_* variables."""
    if explicit is not None:
        return normalize_database_url(explicit)
    source = os.environ if env is None else env
    raw = source.get("DATABASE_URL", "").strip()
    if raw:
        return normalize_database_url(raw)
    if any(source.get(k) for k in ("POSTGRES_HOST", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD")):
        return URL.create(
            "postgresql+psycopg",
            username=source.get("POSTGRES_USER", "paymentops"),
            password=source.get("POSTGRES_PASSWORD", "paymentops"),
            host=source.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(source.get("POSTGRES_PORT", "5432")),
            database=source.get("POSTGRES_DB", "paymentops"),
        ).render_as_string(hide_password=False)
    return DEFAULT_LOCAL_DATABASE_URL


def _parse_allowed_hosts(app_domain: str, extra: str) -> tuple[str, ...]:
    hosts: list[str] = ["localhost", "127.0.0.1", "[::1]"]
    candidates = [app_domain] + [item.strip() for item in extra.split(",") if item.strip()]
    for candidate in candidates:
        host = candidate.split("://")[-1].split("/")[0].split(":")[0].strip()
        if host and host != "*" and host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def initial_shop_snapshot(profile: str, shop_id: str, history_start: str, as_of: str) -> dict:
    return {
        "profile": profile,
        "merchant_id": shop_id,
        "as_of": as_of,
        "mode": "LIVE MCP",
        "coverage": {
            "business_complete": True,
            "payments_complete": False,
            "refunds_complete": False,
        },
        "obligations": [],
        "payments": [],
        "refunds": [],
        "tools": [],
        "history_start": history_start,
    }


@dataclass(frozen=True)
class TestShopSettings:
    __test__ = False
    profile: str
    shop_id: str
    history_start: str
    operator_password: str = field(repr=False)
    mcp_token: str = field(default="", repr=False)
    reads_enabled: bool = True
    writes_enabled: bool = False

    def seed(self, profile: str, as_of: str) -> dict:
        return initial_shop_snapshot(profile, self.shop_id, self.history_start, as_of)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "TestShopSettings | None":
        source = os.environ if env is None else env
        if source.get("PAYMENTOPS_SOURCE") != "LIVE_TEST":
            return None
        try:
            profile = source["PAYMENTOPS_PROFILE"]
            shop_id = source["PAYMENTOPS_TEST_SHOP_ID"]
            start = source["PAYMENTOPS_TEST_HISTORY_START"]
            password = source["PAYMENTOPS_OPERATOR_PASSWORD"]
        except KeyError as exc:
            raise ValueError(f"Missing required LIVE_TEST setting: {exc.args[0]}") from None
        since = datetime.fromisoformat(start)
        if (
            profile not in {"studio", "workshop"}
            or len(password) < 16
            or not shop_id.isdigit()
            or since.utcoffset() is None
            or since >= datetime.now(UTC)
            or source.get("PAYMENTOPS_TEST_READS") != "1"
            or source.get("PAYMENTOPS_DEDICATED_STORE_FULL_HISTORY") != "1"
        ):
            raise ValueError("Invalid dedicated test shop, history bounds or operator settings")
        return cls(
            profile=profile,
            shop_id=shop_id,
            history_start=start,
            operator_password=password,
            mcp_token=source.get("YOOKASSA_MCP_TOKEN", ""),
            reads_enabled=source.get("PAYMENTOPS_TEST_READS") == "1",
            writes_enabled=source.get("PAYMENTOPS_TEST_WRITES") == "1",
        )


@dataclass(frozen=True)
class ModelSettings:
    provider: str
    model: str
    api_key: str = field(repr=False)
    database_url: str = ""
    allocation: str = "pilot"
    budget_limit_micro: int = 0
    billing_currency: str = "USD"
    input_rate: str = "0.30"
    output_rate: str = "1.20"
    context_limit: int = 1_048_576

    @classmethod
    def from_env(
        cls,
        env: dict[str, str] | None = None,
        *,
        database_url: str | None = None,
    ) -> "ModelSettings | None":
        source = os.environ if env is None else env
        if source.get("PAYMENTOPS_ALLOW_PAID_AI") != "1":
            return None
        try:
            selected = source["PAYMENTOPS_AI_PROVIDER"]
            allocation = source["PAYMENTOPS_AI_ALLOCATION"]
            ai_db_override = source.get("PAYMENTOPS_AI_DATABASE_URL", "").strip()
            resolved_db = (
                normalize_database_url(ai_db_override)
                if ai_db_override
                else (normalize_database_url(database_url) if database_url else resolve_database_url(source))
            )
            if selected == "timeweb":
                rubles = source["PAYMENTOPS_AI_LIMIT_RUB"]
                if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", rubles):
                    raise ModelError("invalid_budget")
                return cls(
                    provider="timeweb",
                    model=source["TIMEWEB_MODEL"],
                    api_key=source["TIMEWEB_AI_TOKEN"],
                    database_url=resolved_db,
                    allocation=allocation,
                    budget_limit_micro=int(Decimal(rubles) * 1_000_000),
                    billing_currency="RUB",
                    input_rate=source.get("PAYMENTOPS_AI_INPUT_RUB_PER_MTOK", "40.50"),
                    output_rate=source.get("PAYMENTOPS_AI_OUTPUT_RUB_PER_MTOK", "162"),
                    context_limit=1_048_576,
                )
            limit_micro = int(source["PAYMENTOPS_AI_LIMIT_MICROUSD"])
            if selected == "deepseek":
                return cls(
                    provider="deepseek",
                    model="deepseek-flash",
                    api_key=source["DEEPSEEK_API_KEY"],
                    database_url=resolved_db,
                    allocation=allocation,
                    budget_limit_micro=limit_micro,
                    billing_currency="USD",
                    input_rate="0.30",
                    output_rate="1.20",
                    context_limit=1_048_576,
                )
            if selected != "openai":
                raise ModelError("provider_unavailable")
            return cls(
                provider="openai",
                model=source["PAYMENTOPS_MODEL"],
                api_key=source["OPENAI_API_KEY"],
                database_url=resolved_db,
                allocation=allocation,
                budget_limit_micro=limit_micro,
                billing_currency="USD",
                input_rate=source["PAYMENTOPS_AI_INPUT_USD_PER_MTOK"],
                output_rate=source["PAYMENTOPS_AI_OUTPUT_USD_PER_MTOK"],
                context_limit=int(source["PAYMENTOPS_MODEL_CONTEXT_LIMIT"]),
            )
        except ModelError:
            raise
        except (KeyError, ArithmeticError, ValueError):
            raise ModelError("invalid_provider_config") from None


@dataclass(frozen=True)
class AppSettings:
    database_url: str = field(repr=False)
    app_env: str = "development"
    app_domain: str = "localhost"
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "[::1]")
    backend_host: str = "0.0.0.0"
    backend_port: int = 8787
    log_level: str = "INFO"
    auto_migrate: bool = False
    test_shop: TestShopSettings | None = None
    model: ModelSettings | None = None
    monitoring_enabled: bool = True
    monitor_interval_seconds: int = DEFAULT_MONITOR_INTERVAL
    max_body_bytes: int = DEFAULT_BODY_LIMIT_BYTES
    static_dir: Path = ROOT / "frontend" / "dist"

    @property
    def profiles(self) -> dict[str, str]:
        if self.test_shop is not None:
            return {self.test_shop.profile: DEFAULT_PROFILES[self.test_shop.profile]}
        return dict(DEFAULT_PROFILES)

    @classmethod
    def from_env(
        cls,
        *,
        database_url: str | None = None,
        test_shop: TestShopSettings | None = None,
        monitoring_enabled: bool = True,
        auto_migrate: bool | None = None,
        env: dict[str, str] | None = None,
    ) -> "AppSettings":
        source = os.environ if env is None else env
        resolved_env = source.get("APP_ENV", "development").strip().lower() or "development"
        if resolved_env not in VALID_APP_ENVS:
            raise ValueError(f"Invalid APP_ENV: {resolved_env}")
        resolved_shop = test_shop if test_shop is not None else TestShopSettings.from_env(source)
        resolved_db = resolve_database_url(source, explicit=database_url)
        resolved_model = ModelSettings.from_env(source, database_url=resolved_db)
        app_domain = source.get("APP_DOMAIN", "localhost").strip() or "localhost"
        extra_hosts = source.get("APP_ALLOWED_HOSTS", "")
        allowed_hosts = _parse_allowed_hosts(app_domain, extra_hosts)
        backend_host = source.get("BACKEND_HOST", "0.0.0.0").strip() or "0.0.0.0"
        backend_port = int(source.get("BACKEND_PORT", "8787"))
        log_level = source.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
        resolved_auto_migrate = (
            auto_migrate if auto_migrate is not None else (source.get("PAYMENTOPS_AUTO_MIGRATE") == "1")
        )
        return cls(
            database_url=resolved_db,
            app_env=resolved_env,
            app_domain=app_domain,
            allowed_hosts=allowed_hosts,
            backend_host=backend_host,
            backend_port=backend_port,
            log_level=log_level,
            auto_migrate=resolved_auto_migrate,
            test_shop=resolved_shop,
            model=resolved_model,
            monitoring_enabled=monitoring_enabled,
        )


def read_mcp_env_authorization(shop_id: str, env: dict[str, str] | None = None) -> tuple[str, bool]:
    """Read test-shop MCP token and write permission from environment for CLI/default session."""
    source = os.environ if env is None else env
    if source.get("PAYMENTOPS_TEST_SHOP_ID") != shop_id or source.get("PAYMENTOPS_TEST_READS") != "1":
        raise PermissionError("test_shop_not_authorized")
    token = source.get("YOOKASSA_MCP_TOKEN", "")
    if not token:
        raise PermissionError("token_missing")
    return token, source.get("PAYMENTOPS_TEST_WRITES") == "1"


def live_writes_flag_enabled(env: dict[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return source.get("PAYMENTOPS_TEST_WRITES") == "1"
