"""Pure Application-layer unit tests using in-memory fake ports (zero PostgreSQL / FastAPI)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from backend.app.application.dto import ApproveActionCommand
from backend.app.application.use_cases.approvals import ApproveRecoveryAction
from backend.app.domain.errors import ConflictError, PolicyViolationError
from backend.app.domain.models import (
    OPEN_ACTION_STATES,
    BusinessPolicy,
    RecoveryAction,
    WorkspaceState,
)
from backend.app.domain.reconciliation import reconcile_snapshot
from backend.app.infrastructure.fixture.sample_data import dataset


class FakeClock:
    def __init__(self, ts: int = 1_796_202_000):
        self._ts = ts

    def now(self) -> datetime:
        return datetime.fromtimestamp(self._ts, tz=UTC)

    def timestamp(self) -> int:
        return self._ts

    def utc_iso(self) -> str:
        return self.now().isoformat().replace("+00:00", "Z")


class FakeGateway:
    mode = "FIXTURE"

    def writes_enabled(self) -> bool:
        return True

    def source_meta(self, profile: str) -> dict:
        return {"mode": "FIXTURE", "profile": profile}

    async def refresh_history(self, profile: str) -> None:
        return None


class InMemoryWorkspaceRepo:
    def __init__(self, workspaces: dict[str, WorkspaceState]):
        self._ws = workspaces

    def get(self, profile: str) -> WorkspaceState:
        return self._ws[profile]


class InMemoryActionRepo:
    def __init__(self):
        self.items: dict[str, RecoveryAction] = {}

    def find_open_for_entity(self, profile: str, entity_id: str) -> RecoveryAction | None:
        for action in self.items.values():
            if action.profile == profile and action.entity_id == entity_id and action.status in OPEN_ACTION_STATES:
                return action
        return None

    def expire_stale(self, profile: str, now_ts: float, claim_timeout: float) -> list[tuple[str, str]]:
        return []

    def create(self, action: RecoveryAction) -> None:
        if self.find_open_for_entity(action.profile, action.entity_id) is not None:
            raise ConflictError("Duplicate open action", code="open_action_exists")
        self.items[action.id] = action


class InMemoryAuditRepo:
    def __init__(self):
        self.events: list[tuple[str, str, str, str | None]] = []

    def record(self, profile: str, kind: str, message: str, subject: str | None = None) -> None:
        self.events.append((profile, kind, message, subject))


class InMemoryInvestigationRepo:
    def find_by_fingerprint(self, profile: str, case_id: str, fingerprint: str) -> dict | None:
        return None


class FakeUnitOfWork:
    def __init__(self, workspaces: dict[str, WorkspaceState], actions: InMemoryActionRepo, audits: InMemoryAuditRepo):
        self.workspaces = InMemoryWorkspaceRepo(workspaces)
        self.actions = actions
        self.audits = audits
        self.investigations = InMemoryInvestigationRepo()


class FakeUnitOfWorkFactory:
    def __init__(self, workspaces: dict[str, WorkspaceState]):
        self._ws = workspaces
        self.actions = InMemoryActionRepo()
        self.audits = InMemoryAuditRepo()

    @contextmanager
    def begin(self, *, write: bool = False):
        yield FakeUnitOfWork(self._ws, self.actions, self.audits)


def _studio_workspace_and_collectible_case():
    source = dataset("studio")
    ws = WorkspaceState(
        profile="studio",
        source=source,
        policy=BusinessPolicy(mode="assisted", limit_minor=1_500_000),
        scanned_at="2026-12-02T09:00:00Z",
    )
    collectible = next(c for c in reconcile_snapshot(source).cases if c.entity_id == "BR-1042")
    return ws, collectible


@pytest.mark.unit
@pytest.mark.application
def test_approve_recovery_action_works_with_pure_fake_ports_without_postgres():
    ws, case = _studio_workspace_and_collectible_case()
    factory = FakeUnitOfWorkFactory({"studio": ws})
    use_case = ApproveRecoveryAction(factory, FakeGateway(), FakeClock())

    cmd = ApproveActionCommand(
        profile="studio",
        case_id=case.id,
        revision=case.revision,
        amount_minor=case.balance_minor,
        currency=case.currency,
        principal="operator:test",
    )
    action_id = asyncio.run(use_case.execute(cmd))
    assert action_id.startswith("act_")
    assert factory.actions.items[action_id].status == "approved"
    assert any(kind == "approved" for _, kind, _, _ in factory.audits.events)

    # Idempotent replay by same principal returns same action_id
    replayed_id = asyncio.run(use_case.execute(cmd))
    assert replayed_id == action_id


@pytest.mark.unit
@pytest.mark.application
def test_approve_recovery_action_rejects_mismatched_amount_and_records_audit():
    ws, case = _studio_workspace_and_collectible_case()
    factory = FakeUnitOfWorkFactory({"studio": ws})
    use_case = ApproveRecoveryAction(factory, FakeGateway(), FakeClock())

    with pytest.raises(PolicyViolationError):
        asyncio.run(
            use_case.execute(
                ApproveActionCommand(
                    profile="studio",
                    case_id=case.id,
                    revision=case.revision,
                    amount_minor=case.balance_minor + 60_000,
                    currency=case.currency,
                    principal="operator:test",
                )
            )
        )
    assert factory.actions.items == {}
    assert any(kind == "blocked" for _, kind, _, _ in factory.audits.events)
