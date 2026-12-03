"""Background monitoring worker driving scheduled scans and pending payment polling."""

import asyncio
import logging

from ..infrastructure.observability import log_event
from .container import AppContainer

logger = logging.getLogger(__name__)


class MonitoringWorker:
    """Periodic async monitor executing ScanBusinessPayments or PollPendingActions per workspace."""

    def __init__(self, container: AppContainer, *, interval_seconds: float | None = None):
        self._container = container
        self._interval = (
            interval_seconds
            if interval_seconds is not None
            else float(container.settings.monitor_interval_seconds)
        )

    async def tick_once(self) -> int:
        with self._container.uow_factory.begin(write=False) as uow:
            targets = uow.workspaces.list_monitor_targets()
        processed = 0
        for profile, mode in targets:
            try:
                if mode == "monitor":
                    await self._container.scan_business_payments.execute(profile, automatic=True)
                else:
                    await self._container.poll_pending.execute(profile)
                processed += 1
            except Exception as exc:
                log_event(
                    logger,
                    logging.ERROR,
                    "scheduled_monitor_cycle_failed",
                    profile=profile,
                    mode=mode,
                    error_type=type(exc).__name__,
                )
        return processed

    async def run_forever(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.tick_once()
            except Exception as exc:
                log_event(logger, logging.ERROR, "monitor_tick_failed", error_type=type(exc).__name__)
