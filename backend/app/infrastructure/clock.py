"""Clock implementations for production and deterministic testing."""

from datetime import UTC, datetime, timedelta


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def timestamp(self) -> float:
        return self.now().timestamp()

    def utc_iso(self) -> str:
        return self.now().isoformat(timespec="microseconds")


class FrozenClock:
    """Mutable deterministic clock for unit and integration tests."""

    def __init__(self, current: datetime):
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("FrozenClock requires timezone-aware datetime")
        self._current = current.astimezone(UTC)

    def now(self) -> datetime:
        return self._current

    def timestamp(self) -> float:
        return self._current.timestamp()

    def utc_iso(self) -> str:
        return self._current.isoformat(timespec="microseconds")

    def advance(self, *, seconds: float = 0) -> None:
        self._current = self._current + timedelta(seconds=seconds)
