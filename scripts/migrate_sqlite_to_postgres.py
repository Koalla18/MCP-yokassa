"""Non-destructive migration utility to export a legacy local SQLite workspace DB into PostgreSQL.

Usage:
    python -m scripts.migrate_sqlite_to_postgres --sqlite var/paymentops.sqlite --database-url "$DATABASE_URL"
    python -m scripts.migrate_sqlite_to_postgres --sqlite var/paymentops.sqlite --budget-sqlite var/model-budget.sqlite
"""

import argparse
import json
from pathlib import Path
import sqlite3

from sqlalchemy.orm import Session

from backend.app.infrastructure.config import resolve_database_url
from backend.app.infrastructure.persistence.database import (
    CORE_WORKSPACE_KEYS,
    create_pg_engine,
    run_migrations,
    sync_workspace_snapshot,
)
from backend.app.infrastructure.persistence.orm import (
    AuditEventModel,
    FixturePaymentModel,
    InvestigationModel,
    LlmBudgetAllocationModel,
    RecoveryActionModel,
    WorkspaceModel,
)


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    database_url: str,
    *,
    budget_sqlite_path: Path | None = None,
) -> dict:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")

    run_migrations(database_url)
    engine = create_pg_engine(database_url)
    stats = {"workspaces": 0, "actions": 0, "audits": 0, "investigations": 0, "fixture_payments": 0, "budgets": 0}

    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        with Session(engine) as session:
            for row in src.execute("SELECT * FROM workspaces").fetchall():
                profile = row["profile"]
                if session.get(WorkspaceModel, profile) is not None:
                    continue
                source = json.loads(row["source"])
                cov = source.get("coverage") or {}
                ws = WorkspaceModel(
                    profile=profile,
                    display_name=str(source.get("display_name") or profile),
                    business_type=str(source.get("business_type") or "studio"),
                    merchant_id=str(source["merchant_id"]),
                    source_mode=str(source.get("mode", "FIXTURE")),
                    custom_profile=bool(source.get("custom_profile", False)),
                    history_start=source.get("history_start"),
                    as_of=str(source["as_of"]),
                    business_complete=bool(cov.get("business_complete", True)),
                    payments_complete=bool(cov.get("payments_complete", True)),
                    refunds_complete=bool(cov.get("refunds_complete", True)),
                    unassigned_funds=bool(source.get("unassigned_funds", False)),
                    writes_enabled=bool(source.get("writes_enabled", False)),
                    tools_json=list(source.get("tools", [])),
                    extra_meta_json={k: v for k, v in source.items() if k not in CORE_WORKSPACE_KEYS},
                    policy_mode=row["mode"],
                    policy_limit_minor=int(row["limit_minor"]),
                    policy_currency="RUB",
                    policy_version=int(row["version"]),
                    scanned_at=row["scanned_at"],
                )
                session.add(ws)
                session.flush()
                sync_workspace_snapshot(session, ws, source)
                stats["workspaces"] += 1

            cols = {r[1] for r in src.execute("PRAGMA table_info(actions)").fetchall()}
            for row in src.execute("SELECT * FROM actions").fetchall():
                if session.get(RecoveryActionModel, row["id"]) is not None:
                    continue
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
                    continue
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

            if budget_sqlite_path and budget_sqlite_path.is_file():
                bsrc = sqlite3.connect(f"file:{budget_sqlite_path}?mode=ro", uri=True)
                bsrc.row_factory = sqlite3.Row
                try:
                    for brow in bsrc.execute("SELECT allocation, used FROM ai_spend").fetchall():
                        alloc = str(brow["allocation"])
                        currency = "RUB" if alloc.startswith("RUB:") else "USD"
                        if session.get(LlmBudgetAllocationModel, alloc) is not None:
                            continue
                        session.add(
                            LlmBudgetAllocationModel(
                                allocation=alloc,
                                currency=currency,
                                used_micro=int(brow["used"]),
                            )
                        )
                        stats["budgets"] += 1
                finally:
                    bsrc.close()

            session.commit()
    finally:
        src.close()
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
