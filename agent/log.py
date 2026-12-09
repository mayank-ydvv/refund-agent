"""Structured JSON logs, one object per line, with `thread_id` on every agent event.

Only small, known-safe fields are logged: never API responses, keys or customer text.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("refund_agent")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        return json.dumps(entry, default=str)


def configure(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.handlers = [handler]
    logger.setLevel(level)
    logger.propagate = False


def event(name: str, thread_id: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, name, extra={"fields": {"thread_id": thread_id, **fields}})


def failure(name: str, thread_id: str, exc: BaseException, **fields: Any) -> None:
    """Log a swallowed external error by type and HTTP status only: messages can echo secrets."""
    status = getattr(exc, "http_status", None) or getattr(exc, "status", None)
    event(name, thread_id, logging.WARNING, error_type=type(exc).__name__, status=status, **fields)
