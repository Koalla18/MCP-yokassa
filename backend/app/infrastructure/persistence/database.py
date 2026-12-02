"""PostgreSQL engine management, Alembic migration runner with advisory locks, and idempotent seeding."""

from collections.abc import Callable

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session

from ...application.ports import Clock
from ..clock import SystemClock
from ..config import ROOT, normalize_database_url
from .orm import (
    AuditEventModel,
    ObligationModel,
    ObligationRevisionModel,
    PaymentSnapshotModel,
    RefundSnapshotModel,
    WorkspaceModel,
)

MIGRATION_ADVISORY_LOCK_ID = 7_422_091_842
SEED_ADVISORY_LOCK_ID = 7_422_091_843
ALEMBIC_INI_PATH = ROOT / "alembic.ini"
MIGRATIONS_DIR = ROOT / "backend" / "migrations"

CORE_WORKSPACE_KEYS = frozenset(
    {
        "profile",
        "display_name",
        "business_type",
        "merchant_id",
        "mode",
        "custom_profile",
        "history_start",
        "as_of",
        "coverage",
        "obligations",
        "payments",
        "refunds",
        "tools",
        "unassigned_funds",
        "writes_enabled",
    }
)


def create_pg_engine(database_url: str, *, pool_size: int = 10, max_overflow: int = 20) -> Engine:
    """Create a SQLAlchemy 2.x Engine configured for Psycopg 3 and PostgreSQL."""
    normalized = normalize_database_url(database_url)
    return create_engine(
        normalized,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        future=True,
    )


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH)) if ALEMBIC_INI_PATH.is_file() else Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", normalize_database_url(database_url))
    return cfg


def get_head_revision() -> str:
    """Return the single head revision identifier from backend/migrations."""
    script = ScriptDirectory(str(MIGRATIONS_DIR))
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"Expected a single Alembic head revision, found: {heads}")
    return heads[0]


def get_current_revision(engine: Engine) -> str | None:
    """Query alembic_version table safely; returns None if schema has not been migrated yet."""
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar()
        if not exists:
            return None
        return conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()


def run_migrations(database_url: str) -> str:
    """Apply all pending Alembic migrations safely under a PostgreSQL session advisory lock."""
    normalized = normalize_database_url(database_url)
    cfg = _alembic_config(normalized)
    lock_engine = create_engine(normalized, pool_pre_ping=True, future=True)
    try:
        with lock_engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:lock_id)"), {"lock_id": MIGRATION_ADVISORY_LOCK_ID})
            conn.commit()
            try:
                command.upgrade(cfg, "head")
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": MIGRATION_ADVISORY_LOCK_ID})
                conn.commit()
    finally:
        lock_engine.dispose()
    return get_head_revision()


def verify_schema_current(engine: Engine) -> str:
    """Verify PostgreSQL is reachable and migrated to Alembic head; raises RuntimeError otherwise."""
    head = get_head_revision()
    current = get_current_revision(engine)
    if current != head:
        raise RuntimeError(
            f"Database schema revision mismatch: current={current!r}, expected={head!r}. "
            "Run Alembic migrations before starting the application."
        )
    return current


def sync_workspace_snapshot(
    session: Session,
    ws: WorkspaceModel,
    source: dict,
) -> None:
    """Synchronize normalized obligation, revision, payment, and refund tables from a canonical source dict."""
    coverage = source.get("coverage") or {}
    ws.merchant_id = str(source["merchant_id"])
    ws.source_mode = str(source.get("mode", "FIXTURE"))
    if source.get("display_name"):
        ws.display_name = str(source["display_name"])
    if source.get("business_type"):
        ws.business_type = str(source["business_type"])
    ws.custom_profile = bool(source.get("custom_profile", ws.custom_profile))
    ws.history_start = source.get("history_start")
    ws.as_of = str(source["as_of"])
    ws.business_complete = bool(coverage.get("business_complete", True))
    ws.payments_complete = bool(coverage.get("payments_complete", True))
    ws.refunds_complete = bool(coverage.get("refunds_complete", True))
    ws.unassigned_funds = bool(source.get("unassigned_funds", False))
    ws.writes_enabled = bool(source.get("writes_enabled", False))
    ws.tools_json = list(source.get("tools", []))
    ws.extra_meta_json = {k: v for k, v in source.items() if k not in CORE_WORKSPACE_KEYS}

    profile = ws.profile

    # Replace child snapshot rows cleanly inside the locked workspace transaction.
    session.execute(
        ObligationRevisionModel.__table__.delete().where(ObligationRevisionModel.profile == profile)
    )
    session.execute(ObligationModel.__table__.delete().where(ObligationModel.profile == profile))
    session.execute(
        PaymentSnapshotModel.__table__.delete().where(PaymentSnapshotModel.profile == profile)
    )
    session.execute(
        RefundSnapshotModel.__table__.delete().where(RefundSnapshotModel.profile == profile)
    )
    session.flush()

    for idx, ob in enumerate(source.get("obligations", [])):
        session.add(
            ObligationModel(
                profile=profile,
                obligation_id=str(ob["id"]),
                merchant_id=str(ob["merchant_id"]),
                entity_id=str(ob["entity_id"]),
                stage=str(ob["stage"]),
                title=str(ob["title"]),
                currency=str(ob["currency"]),
                due_at=str(ob["due_at"]),
                status=str(ob.get("status", "active")),
                business_status=str(ob.get("business_status", "unknown")),
                price_review=bool(ob.get("price_review", False)),
                comment=str(ob.get("comment", "")),
                earliest_payment_at=ob.get("earliest_payment_at"),
                sort_order=idx,
            )
        )
    session.flush()

    for ob in source.get("obligations", []):
        ob_id = str(ob["id"])
        for rev in ob.get("revisions", []):
            session.add(
                ObligationRevisionModel(
                    profile=profile,
                    obligation_id=ob_id,
                    revision=int(rev["revision"]),
                    amount_minor=int(rev["amount_minor"]),
                    effective_at=str(rev["effective_at"]),
                    source=str(rev["source"]),
                    actor=str(rev["actor"]),
                    evidence_id=str(rev["evidence_id"]),
                    attested_by=rev.get("attested_by"),
                )
            )

    for idx, pay in enumerate(source.get("payments", [])):
        session.add(
            PaymentSnapshotModel(
                profile=profile,
                payment_id=str(pay["id"]),
                merchant_id=str(pay["merchant_id"]),
                entity_id=pay.get("entity_id"),
                stage=pay.get("stage"),
                amount_minor=int(pay["amount_minor"]),
                currency=str(pay["currency"]),
                status=str(pay["status"]),
                candidate_entity_ids=list(pay.get("candidate_entity_ids") or []),
                description=str(pay.get("description", "")),
                sort_order=idx,
            )
        )

    for idx, ref in enumerate(source.get("refunds", [])):
        session.add(
            RefundSnapshotModel(
                profile=profile,
                refund_id=str(ref["id"]),
                merchant_id=str(ref["merchant_id"]),
                payment_id=str(ref["payment_id"]),
                amount_minor=int(ref["amount_minor"]),
                currency=str(ref["currency"]),
                status=str(ref["status"]),
                sort_order=idx,
            )
        )
    session.flush()


def seed_workspaces(
    engine: Engine,
    profiles: dict[str, str],
    dataset_fn: Callable[[str], dict],
    *,
    clock: Clock | None = None,
) -> None:
    """Validate shop/environment isolation and idempotently seed configured profiles under advisory lock."""
    active_clock = clock or SystemClock()
    with Session(engine) as session:
        session.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": SEED_ADVISORY_LOCK_ID})
        existing_rows = session.execute(select(WorkspaceModel)).scalars().all()
        first_profile = next(iter(profiles))
        first_seed = dataset_fn(first_profile)

        for row in existing_rows:
            if row.profile not in profiles:
                if (
                    first_seed.get("mode") == "FIXTURE"
                    and row.source_mode == "FIXTURE"
                    and row.custom_profile
                    and row.merchant_id == "fixture-" + row.profile
                ):
                    continue
                raise RuntimeError("Database belongs to another operator environment")
            seed = dataset_fn(row.profile)
            if (
                row.source_mode != seed.get("mode")
                or row.merchant_id != seed.get("merchant_id")
                or row.history_start != seed.get("history_start")
            ):
                raise RuntimeError("Database belongs to another shop or environment")

        existing_ids = {r.profile for r in existing_rows}
        for profile, display_name in profiles.items():
            if profile in existing_ids:
                continue
            seed = dataset_fn(profile)
            is_live = seed.get("mode") == "LIVE MCP"
            ws = WorkspaceModel(
                profile=profile,
                display_name=str(seed.get("display_name") or display_name),
                business_type=str(seed.get("business_type") or ("workshop" if profile == "workshop" else "studio")),
                merchant_id=str(seed["merchant_id"]),
                source_mode=str(seed.get("mode", "FIXTURE")),
                custom_profile=bool(seed.get("custom_profile", False)),
                history_start=seed.get("history_start"),
                as_of=str(seed["as_of"]),
                business_complete=bool(seed.get("coverage", {}).get("business_complete", True)),
                payments_complete=bool(seed.get("coverage", {}).get("payments_complete", True)),
                refunds_complete=bool(seed.get("coverage", {}).get("refunds_complete", True)),
                unassigned_funds=bool(seed.get("unassigned_funds", False)),
                writes_enabled=bool(seed.get("writes_enabled", False)),
                tools_json=list(seed.get("tools", [])),
                extra_meta_json={k: v for k, v in seed.items() if k not in CORE_WORKSPACE_KEYS},
                policy_mode="shadow" if is_live else "assisted",
                policy_limit_minor=5_000_000,
                policy_currency="RUB",
                policy_version=1,
            )
            session.add(ws)
            session.flush()
            sync_workspace_snapshot(session, ws, seed)
            session.add(
                AuditEventModel(
                    profile=profile,
                    at=active_clock.utc_iso(),
                    kind="integration" if is_live else "import",
                    message=(
                        "Создан отдельный профиль тестового магазина в режиме наблюдения."
                        if is_live
                        else "Загружен синтетический реестр обязательств и платежей."
                    ),
                    subject=None,
                )
            )
        session.commit()
