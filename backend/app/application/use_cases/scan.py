"""Business reconciliation scan use case (manual operator scan & scheduled monitor)."""

from ...domain.reconciliation import reconcile_snapshot
from ..dto import ScanResult
from ..ports import Clock, PaymentGateway, UnitOfWorkFactory
from .execution import PollPendingActions, expire_stale_actions


class ScanBusinessPayments:
    """Poll in-flight actions, refresh live MCP history if enabled, expire stale actions, and reconcile."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        gateway: PaymentGateway,
        poll_pending: PollPendingActions,
        clock: Clock,
    ):
        self._uow = uow_factory
        self._gateway = gateway
        self._poll = poll_pending
        self._clock = clock

    async def execute(self, profile: str, *, automatic: bool = False) -> ScanResult:
        await self._poll.execute(profile)
        if self._gateway.mode == "LIVE MCP":
            await self._gateway.refresh_history(profile)
        with self._uow.begin(write=True) as uow:
            expire_stale_actions(uow, profile, self._clock)
            ws = uow.workspaces.get(profile)
            source = ws.source
            now_iso = self._clock.utc_iso()
            # Advance observation clock on custom FIXTURE profiles so due_at transitions naturally on scan.
            if source.get("custom_profile") is True and source.get("mode") == "FIXTURE":
                source["as_of"] = now_iso
                uow.workspaces.save_source(profile, source)
            reconciled = reconcile_snapshot(source)
            uow.workspaces.update_scanned_at(profile, now_iso)
            actor_label = "Мониторинг" if automatic else "Оператор"
            uow.audits.record(
                profile,
                "scan",
                f"{actor_label} запустил сверку. Проверено этапов: {len(reconciled.obligations)}; дел: {len(reconciled.cases)}.",
            )
            return ScanResult(
                profile=profile,
                obligations_checked=len(reconciled.obligations),
                cases_found=len(reconciled.cases),
            )
