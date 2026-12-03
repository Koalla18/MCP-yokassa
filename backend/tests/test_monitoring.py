import asyncio
from types import SimpleNamespace

import pytest

from backend.app.bootstrap.worker import MonitoringWorker


def test_worker_resumes_after_the_database_was_unavailable(monkeypatch):
    worker = MonitoringWorker(SimpleNamespace(), interval_seconds=2)
    sleeps = []
    ticks = []

    async def wait(interval):
        sleeps.append(interval)
        if len(sleeps) == 3:
            raise asyncio.CancelledError

    async def tick():
        ticks.append(True)
        if len(ticks) == 1:
            raise ConnectionError("temporary loss of database connection")
        return 1

    monkeypatch.setattr(asyncio, "sleep", wait)
    monkeypatch.setattr(worker, "tick_once", tick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.run_forever())
    assert sleeps == [2, 2, 2]
    assert len(ticks) == 2
