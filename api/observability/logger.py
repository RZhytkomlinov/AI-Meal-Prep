"""
Application logging.

``get_logger`` only returns a stdlib logger: importing this module configures
nothing and reads no environment. Handlers and the level are attached once, at
a process entry point, by ``configure_logging(settings)``.

Two things the first version did not do, both of which matter the moment this
runs anywhere but a laptop:

* **One line, one JSON object.** A container platform collects stdout and ships
  it to Log Analytics, where `2026-12-19 18:04:11 | INFO | app | ...` is a
  single opaque string. Structured fields are queryable; a formatted sentence
  is not. ``log_format`` decides, and defaults to JSON everywhere but local.
* **Every line carries the request id**, injected from a ``ContextVar`` by a
  filter rather than passed in by callers, so existing ``logger.info`` calls
  gained correlation without being touched. It is the join key between a log
  line, an Application Insights trace and a Langfuse span.

Writes to stdout always (that is what container platforms collect) and to a
rotating file only when ``Settings.log_to_file`` is set.
"""

from __future__ import annotations

import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from config.settings import Settings
from observability.request_metadata import UNSET, current_request_id, current_user_id

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs"

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(request_id)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

# Handlers go on these namespaces rather than the root logger, so libraries keep
# their own defaults. uvicorn's three are included because an access log that is
# still pipe-delimited text defeats the point of structured logging - its lines
# are the majority of them.
APP_NAMESPACES = (
    "app",
    "mcp",
    "evals",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
)

# The Azure SDKs log every HTTP request at INFO, which is noise in a log store
# that charges by the gigabyte. Raised unless the level is explicitly DEBUG.
CHATTY_LIBRARIES = (
    "azure",
    "azure.core.pipeline.policies.http_logging_policy",
    "azure.identity",
    "httpx",
    "httpcore",
    "openai",
    "urllib3",
)

# Attributes the stdlib puts on every record. Anything else a caller passed via
# `extra=` is application data and belongs in the JSON line.
_RESERVED = frozenset(
    """args asctime created exc_info exc_text filename funcName levelname levelno
    lineno module msecs message msg name pathname process processName relativeCreated
    stack_info thread threadName taskName request_id user_id""".split()
)


class RequestMetadataFilter(logging.Filter):
    """Copy the correlation ids onto the record.

    A filter rather than a ``LoggerAdapter`` because it applies to records from
    libraries too - uvicorn's access lines get the request id without uvicorn
    knowing anything about it.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = getattr(record, "request_id", None) or current_request_id()
        record.user_id = getattr(record, "user_id", None) or current_user_id()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with the fields a log query actually filters on."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            # ISO-8601 in UTC: sorts lexically and needs no timezone guessing.
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{record.msecs:03.0f}Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", UNSET),
        }

        user_id = getattr(record, "user_id", UNSET)
        if user_id != UNSET:
            payload["user_id"] = user_id

        if record.exc_info:
            # The traceback goes in one field rather than across many lines, so
            # the collector does not split one error into twenty entries.
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)

        # Whatever the caller passed as extra={...}.
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value

        payload["source"] = f"{record.module}:{record.lineno}"

        # default=str so a UUID, a Path or a datetime in `extra` cannot turn a
        # log call into a TypeError at the worst possible moment.
        return json.dumps(payload, default=str, ensure_ascii=False)


def get_logger(name: str = "app") -> logging.Logger:
    return logging.getLogger(name)


def _formatter(settings: Settings) -> logging.Formatter:
    """JSON unless this is a developer's own machine, where text reads better."""
    use_json = settings.log_format == "json" or (
        settings.log_format == "auto" and settings.app_env != "local"
    )
    if use_json:
        return JsonFormatter()
    return logging.Formatter(_FORMAT, datefmt=_DATEFMT)


def configure_logging(settings: Settings) -> None:
    """Attach handlers and the level from ``settings``. Idempotent."""
    formatter = _formatter(settings)
    level = settings.log_level.upper()
    context_filter = RequestMetadataFilter()

    for namespace in APP_NAMESPACES:
        target = logging.getLogger(namespace)
        target.setLevel(level)
        if target.handlers:
            continue
        target.propagate = False

        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(context_filter)
        target.addHandler(stream_handler)

        # Opt-in: the platform collects stdout, and a writable directory is
        # not guaranteed.
        if settings.log_to_file:
            try:
                LOG_DIR.mkdir(exist_ok=True)
                file_handler = RotatingFileHandler(
                    LOG_DIR / f"{namespace}.log",
                    maxBytes=2_000_000,
                    backupCount=5,
                    encoding="utf-8",
                )
                file_handler.setFormatter(formatter)
                file_handler.addFilter(context_filter)
                target.addHandler(file_handler)
            except OSError:
                target.debug("No writable log directory; stdout only")

    if level != "DEBUG":
        for library in CHATTY_LIBRARIES:
            logging.getLogger(library).setLevel(logging.WARNING)


logger = get_logger()
