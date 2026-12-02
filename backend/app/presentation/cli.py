"""Standalone headless CLI running PaymentOps Autopilot Use Cases without FastAPI or frontend.

Usage:
    python -m backend.app.presentation.cli migrate
    python -m backend.app.presentation.cli seed
    python -m backend.app.presentation.cli overview --profile studio
    python -m backend.app.presentation.cli scan --profile studio
    python -m backend.app.presentation.cli investigate --profile studio --case-id ob:BR-1042:full
    python -m backend.app.presentation.cli approve --profile studio --case-id ob:BR-1042:full --revision 2 --amount-minor 690000
    python -m backend.app.presentation.cli execute --profile studio --action-id act_...
    python -m backend.app.presentation.cli verify --profile studio --action-id act_...
    python -m backend.app.presentation.cli settle --profile studio --action-id act_...
"""

import argparse
import asyncio
import json
import sys

from ..application.dto import (
    ApproveActionCommand,
    ExecuteActionCommand,
    RejectActionCommand,
    UpdatePolicyCommand,
)
from ..bootstrap.container import AppContainer
from ..domain.errors import DomainError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PaymentOps Autopilot headless CLI")
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL connection URL (overrides DATABASE_URL)",
    )
    parser.add_argument("--principal", default="cli-operator", help="Operator principal identity")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="Apply Alembic PostgreSQL migrations under advisory lock")
    sub.add_parser("seed", help="Idempotently seed configured workspaces (requires migrated schema)")

    p_overview = sub.add_parser("overview", help="Show workspace reconciliation overview")
    p_overview.add_argument("--profile", default="studio")

    p_scan = sub.add_parser("scan", help="Run reconciliation scan and pending payment polling")
    p_scan.add_argument("--profile", default="studio")

    p_inv = sub.add_parser("investigate", help="Run unified Agent Engine investigation on a case")
    p_inv.add_argument("--profile", default="studio")
    p_inv.add_argument("--case-id", required=True)
    p_inv.add_argument("--force", action="store_true")

    p_approve = sub.add_parser("approve", help="Approve a verified collectible recovery payment")
    p_approve.add_argument("--profile", default="studio")
    p_approve.add_argument("--case-id", required=True)
    p_approve.add_argument("--revision", type=int, required=True)
    p_approve.add_argument("--amount-minor", type=int, required=True)
    p_approve.add_argument("--currency", default="RUB")

    p_exec = sub.add_parser("execute", help="Execute an approved recovery action")
    p_exec.add_argument("--profile", default="studio")
    p_exec.add_argument("--action-id", required=True)

    p_verify = sub.add_parser("verify", help="Independently verify provider payment state")
    p_verify.add_argument("--profile", default="studio")
    p_verify.add_argument("--action-id", required=True)

    p_reject = sub.add_parser("reject", help="Revoke an approved unexecuted action")
    p_reject.add_argument("--profile", default="studio")
    p_reject.add_argument("--action-id", required=True)

    p_settle = sub.add_parser("settle", help="Simulate buyer payment in FIXTURE mode")
    p_settle.add_argument("--profile", default="studio")
    p_settle.add_argument("--action-id", required=True)

    p_policy = sub.add_parser("policy", help="Update workspace mode and limit")
    p_policy.add_argument("--profile", default="studio")
    p_policy.add_argument("--mode", choices=["assisted", "shadow", "monitor"], required=True)
    p_policy.add_argument("--limit-minor", type=int, required=True)

    return parser


async def run_command(args: argparse.Namespace) -> dict:
    container = AppContainer.build(database_url=args.database_url, monitoring=False)
    try:
        if args.command == "migrate":
            revision = container.migrate()
            return {"migrated": True, "alembic_revision": revision}

        if args.command == "seed":
            container.startup()
            return {"seeded": True, "profiles": list(container.settings.profiles)}

        container.startup()

        if args.command == "overview":
            return container.get_overview.execute(args.profile)

        if args.command == "scan":
            result = await container.scan_business_payments.execute(args.profile, automatic=False)
            return {
                "profile": result.profile,
                "obligations_checked": result.obligations_checked,
                "cases_found": result.cases_found,
            }

        if args.command == "investigate":
            return await container.investigate_incident.execute(
                args.profile,
                args.case_id,
                force=args.force,
            )

        if args.command == "approve":
            action_id = await container.approve_action.execute(
                ApproveActionCommand(
                    profile=args.profile,
                    case_id=args.case_id,
                    revision=args.revision,
                    amount_minor=args.amount_minor,
                    currency=args.currency,
                    principal=args.principal,
                )
            )
            return {"action_id": action_id, "status": "approved"}

        if args.command == "execute":
            await container.execute_action.execute(
                ExecuteActionCommand(
                    profile=args.profile,
                    action_id=args.action_id,
                    principal=args.principal,
                )
            )
            overview = container.get_overview.execute(args.profile)
            action = next((a for a in overview["actions"] if a["id"] == args.action_id), None)
            return {"action": action}

        if args.command == "verify":
            await container.verify_payment.execute(args.profile, args.action_id)
            overview = container.get_overview.execute(args.profile)
            action = next((a for a in overview["actions"] if a["id"] == args.action_id), None)
            return {"action": action, "metrics": overview["metrics"]}

        if args.command == "reject":
            container.reject_action.execute(
                RejectActionCommand(
                    profile=args.profile,
                    action_id=args.action_id,
                    principal=args.principal,
                )
            )
            return {"action_id": args.action_id, "status": "expired"}

        if args.command == "settle":
            await container.settle_fixture_payment.execute(args.profile, args.action_id)
            return {"action_id": args.action_id, "settled": True}

        if args.command == "policy":
            changed = container.update_policy.execute(
                UpdatePolicyCommand(
                    profile=args.profile,
                    mode=args.mode,
                    limit_minor=args.limit_minor,
                )
            )
            return {"changed": changed, "mode": args.mode, "limit_minor": args.limit_minor}

        raise ValueError(f"Unknown command: {args.command}")
    finally:
        container.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        output = asyncio.run(run_command(args))
    except DomainError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.message}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
