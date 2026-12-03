"""Non-destructive migration utility to export a legacy local SQLite workspace DB into PostgreSQL.

Usage:
    python -m scripts.migrate_sqlite_to_postgres --sqlite var/paymentops.sqlite --database-url "$DATABASE_URL"
    python -m scripts.migrate_sqlite_to_postgres --sqlite var/paymentops.sqlite --budget-sqlite var/model-budget.sqlite
"""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.infrastructure.config import DEFAULT_PROFILES, initial_shop_snapshot, resolve_database_url
from backend.app.infrastructure.fixture.sample_data import dataset
from backend.app.infrastructure.persistence.database import (
    SEED_ADVISORY_LOCK_ID,
    create_pg_engine,
    run_migrations,
    sync_workspace_snapshot,
)
from backend.app.infrastructure.persistence.orm import (
    AuditEventModel,
    FixturePaymentModel,
    InvestigationModel,
    LegacyImportModel,
    LlmBudgetAllocationModel,
    RecoveryActionModel,
    WorkspaceModel,
)
from backend.app.infrastructure.persistence.repositories import PostgresWorkspaceRepository


WORKSPACE_TABLES = ("workspaces", "actions", "fixture_provider", "activity", "investigations")


def _open_snapshot(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("BEGIN")
    return connection


def _claim_snapshot(session: Session, source: sqlite3.Connection, kind: str, tables: tuple[str, ...]) -> bool:
    # Hash rows in primary-key order inside the same SQLite read transaction used for import.
    digest = hashlib.sha256()
    for table in tables:
        digest.update(table.encode() + b"\n")
        for row in source.execute(f"SELECT * FROM {table} ORDER BY 1"):
            digest.update(json.dumps(dict(row), sort_keys=True, separators=(",", ":")).encode() + b"\n")
    key = (kind, digest.hexdigest())
    if session.get(LegacyImportModel, key) is not None:
        return False
    session.add(LegacyImportModel(kind=kind, digest=key[1]))
    return True


def _is_unused_seed(session: Session, ws: WorkspaceModel, source: dict) -> bool:
    live = ws.source_mode == "LIVE MCP"
    if (
        ws.custom_profile
        or ws.scanned_at is not None
        or ws.policy_version != 1
        or ws.policy_limit_minor != 5_000_000
        or ws.policy_currency != "RUB"
        or ws.policy_mode != ("shadow" if live else "assisted")
        or (ws.merchant_id, ws.source_mode, ws.history_start)
        != (source["merchant_id"], source.get("mode", "FIXTURE"), source.get("history_start"))
    ):
        return False
    for model in (RecoveryActionModel, FixturePaymentModel, InvestigationModel):
        if session.scalar(select(model.id).where(model.profile == ws.profile).limit(1)) is not None:
            return False
    events = session.scalars(select(AuditEventModel.kind).where(AuditEventModel.profile == ws.profile).limit(2)).all()
    if events != ["integration" if live else "import"]:
        return False
    current = PostgresWorkspaceRepository(session).get(ws.profile).source
    if live:
        if ws.history_start is None:
            return False
        expected = initial_shop_snapshot(ws.profile, ws.merchant_id, ws.history_start, ws.as_of)
        expected["writes_enabled"] = False
        return current == expected
    if ws.source_mode != "FIXTURE" or ws.profile not in DEFAULT_PROFILES:
        return False
    expected = dataset(ws.profile)
    for obligation in expected["obligations"]:
        obligation.setdefault("comment", "")
        obligation.setdefault("business_status", "unknown")
        obligation.setdefault("price_review", False)
    return current == expected


def _import_workspace(session: Session, row: sqlite3.Row) -> None:
    profile = row["profile"]
    source = json.loads(row["source"])
    if source["profile"] != profile:
        raise ValueError("SQLite profile does not match its snapshot.")
    ws = session.get(WorkspaceModel, profile, with_for_update=True)
    if ws is None:
        ws = WorkspaceModel(
            profile=profile,
            display_name=source.get("display_name") or DEFAULT_PROFILES.get(profile, profile),
            business_type=source.get("business_type") or ("workshop" if profile == "workshop" else "studio"),
        )
        session.add(ws)
    elif not _is_unused_seed(session, ws, source):
        raise ValueError(f"Target profile {profile!r} already contains data. Import into a fresh database.")
    ws.policy_mode = row["mode"]
    ws.policy_limit_minor = int(row["limit_minor"])
    ws.policy_currency = "RUB"
    ws.policy_version = int(row["version"])
    ws.scanned_at = row["scanned_at"]
    sync_workspace_snapshot(session, ws, source)


def _import_history(session: Session, src: sqlite3.Connection, stats: dict) -> None:
    cols = {r[1] for r in src.execute("PRAGMA table_info(actions)").fetchall()}
    for row in src.execute("SELECT * FROM actions").fetchall():
        if session.get(RecoveryActionModel, row["id"]) is not None:
            raise ValueError("Target already contains a recovery action with this ID.")
        session.add(
            RecoveryActionModel(
                id=row["id"],
                profile=row["profile"],
                case_id=row["case_id"],
                entity_id=row["entity_id"],
                stage=row["stage"],
                revision=int(row["revision"]),
                amount_minor=int(row["amount_minor"]),
                currency=row["currency"],
                merchant_id=row["merchant_id"],
                policy_version=int(row["policy_version"]),
                fingerprint=row["fingerprint"],
                principal=row["principal"],
                created_at=row["created_at"],
                expires=float(row["expires"]),
                status=row["status"],
                provider_id=row["provider_id"],
                verified_at=row["verified_at"],
                claimed_at=float(row["claimed_at"]) if row["claimed_at"] is not None else None,
                confirmation_url=row["confirmation_url"] if "confirmation_url" in cols else None,
                last_polled=float(row["last_polled"]) if "last_polled" in cols else 0.0,
                model_tag=row["model_tag"] if "model_tag" in cols else None,
            )
        )
        stats["actions"] += 1

    for row in src.execute("SELECT * FROM fixture_provider").fetchall():
        if session.get(FixturePaymentModel, row["id"]) is not None:
            raise ValueError("Target already contains a fixture payment with this ID.")
        session.add(
            FixturePaymentModel(
                id=row["id"],
                profile=row["profile"],
                correlation=row["correlation"],
                merchant_id=row["merchant_id"],
                entity_id=row["entity_id"],
                stage=row["stage"],
                amount_minor=int(row["amount_minor"]),
                currency=row["currency"],
                status=row["status"],
            )
        )
        stats["fixture_payments"] += 1

    for row in src.execute("SELECT * FROM activity ORDER BY id").fetchall():
        session.add(
            AuditEventModel(
                profile=row["profile"],
                at=row["at"],
                kind=row["kind"],
                message=row["message"],
                subject=row["subject"],
            )
        )
        stats["audits"] += 1

    inv_cols = {r[1] for r in src.execute("PRAGMA table_info(investigations)").fetchall()}
    for row in src.execute("SELECT * FROM investigations ORDER BY id").fetchall():
        parsed = json.loads(row["result"])
        usage = parsed.get("usage") or {}
        session.add(
            InvestigationModel(
                profile=row["profile"],
                case_id=row["case_id"],
                at=row["at"],
                fingerprint=row["fingerprint"] if "fingerprint" in inv_cols else None,
                mode=str(parsed.get("mode", "RULES")),
                billing_currency=usage.get("billing_currency"),
                model_calls=int(usage.get("calls") or 0),
                estimated_microusd=usage.get("estimated_microusd"),
                estimated_microrub=usage.get("estimated_microrub"),
                result_json=parsed,
            )
        )
        stats["investigations"] += 1


def _import_budgets(session: Session, path: Path) -> int:
    with closing(_open_snapshot(path)) as source:
        if not _claim_snapshot(session, source, "budget", ("ai_spend",)):
            return 0
        count = 0
        for row in source.execute("SELECT allocation, used FROM ai_spend"):
            allocation = row["allocation"]
            if session.get(LlmBudgetAllocationModel, allocation) is not None:
                raise ValueError("Target already contains this LLM budget allocation. Import into a fresh database.")
            session.add(
                LlmBudgetAllocationModel(
                    allocation=allocation,
                    currency="RUB" if allocation.startswith("RUB:") else "USD",
                    used_micro=int(row["used"]),
                )
            )
            count += 1
        return count


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    database_url: str,
    *,
    budget_sqlite_path: Path | None = None,
) -> dict:
    for path in (sqlite_path, budget_sqlite_path):
        if path is not None and not path.is_file():
            raise FileNotFoundError(f"SQLite file not found: {path}")

    run_migrations(database_url)
    engine = create_pg_engine(database_url)
    stats = {"workspaces": 0, "actions": 0, "audits": 0, "investigations": 0, "fixture_payments": 0, "budgets": 0}
    try:
        with closing(_open_snapshot(sqlite_path)) as src, Session(engine) as session, session.begin():
            # Serialize with other imports and application startup seeding.
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SEED_ADVISORY_LOCK_ID})
            if _claim_snapshot(session, src, "workspace", WORKSPACE_TABLES):
                for row in src.execute("SELECT * FROM workspaces ORDER BY profile"):
                    _import_workspace(session, row)
                    stats["workspaces"] += 1
                _import_history(session, src, stats)
            if budget_sqlite_path is not None:
                stats["budgets"] = _import_budgets(session, budget_sqlite_path)
    finally:
        engine.dispose()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Non-destructively migrate legacy SQLite DB into PostgreSQL")
    parser.add_argument("--sqlite", required=True, help="Path to existing legacy SQLite workspace file")
    parser.add_argument("--budget-sqlite", default=None, help="Optional legacy AI budget SQLite file")
    parser.add_argument("--database-url", default=None, help="Target PostgreSQL DATABASE_URL")
    args = parser.parse_args(argv)
    url = resolve_database_url(explicit=args.database_url)
    summary = migrate_sqlite_to_postgres(
        Path(args.sqlite),
        url,
        budget_sqlite_path=Path(args.budget_sqlite) if args.budget_sqlite else None,
    )
    print(json.dumps({"migrated": True, **summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
