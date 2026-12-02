"""Redacted structured logging helper preventing leakage of secrets, URLs, or customer notes."""

import json
import logging

REDACTED_KEYS = frozenset({
    "token",
    "api_key",
    "password",
    "secret",
    "authorization",
    "csrf",
    "csrf_token",
    "confirmation_url",
    "description",
    "comment",
})


def log_event(logger: logging.Logger, level: int, event: str, **fields) -> None:
    safe: dict[str, object] = {"event": event}
    for key, value in fields.items():
        if key.lower() in REDACTED_KEYS:
            safe[key] = "[REDACTED]"
        elif isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = value
        else:
            safe[key] = str(type(value).__name__)
    logger.log(level, json.dumps(safe, ensure_ascii=False, sort_keys=True))
