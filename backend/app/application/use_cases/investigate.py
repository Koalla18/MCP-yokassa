"""Incident investigation use case powered by the unified AgentOrchestrator."""

import asyncio
from collections import defaultdict

from ...domain.errors import NotFoundError
from ...domain.policy import investigation_fingerprint
from ...domain.reconciliation import reconcile_snapshot
from ..agent import AgentFocus, AgentOrchestrator, SnapshotInvestigationDataSource
from ..ports import Clock, LLMProvider, UnitOfWorkFactory


class InvestigateIncident:
    """Run or return cached Agent Engine investigation for a single reconciled incident."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        orchestrator: AgentOrchestrator,
        clock: Clock,
        *,
        llm_provider: LLMProvider | None = None,
        model_tag: str | None = None,
    ):
        self._uow = uow_factory
        self._orchestrator = orchestrator
        self._clock = clock
        self._llm = llm_provider
        self._model_tag = model_tag
        self._locks: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def execute(self, profile: str, case_id: str, *, force: bool = False) -> dict:
        lock = self._locks[(profile, case_id)]
        async with lock:
            with self._uow.begin(write=False) as uow:
                ws = uow.workspaces.get(profile)
                reconciled = reconcile_snapshot(ws.source)
                case = reconciled.case_by_id(case_id)
                if case is None:
                    raise NotFoundError("Открытое дело не найдено", code="case_not_found")
                fingerprint = investigation_fingerprint(case, self._model_tag)
                existing = (
                    None
                    if force
                    else uow.investigations.find_by_fingerprint(profile, case_id, fingerprint)
                )
                source_snapshot = ws.source

            if existing is not None and not existing.get("failure"):
                return existing

            data_source = SnapshotInvestigationDataSource(
                source_snapshot,
                AgentFocus.from_case_id(case_id),
                privacy_alias=True,
            )
            run_result = await self._orchestrator.run(
                data_source,
                provider=self._llm,
                single_pass=False,
                proposal_style="operator",
            )
            record = run_result.to_workspace_record()
            with self._uow.begin(write=True) as uow:
                uow.investigations.save(profile, case_id, self._clock.utc_iso(), record, fingerprint)
                uow.audits.record(
                    profile,
                    "investigation",
                    "Завершено расследование по доказательствам дела.",
                    case_id,
                )
            return record
