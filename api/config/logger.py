"""Application logging.

``get_logger`` only returns a stdlib logger: importing this module configures
nothing and reads no environment. Handlers and the level are attached once, at
a process entry point, by ``configure_logging(settings)``.

Writes to stdout always (that is what container platforms collect) and to a
rotating file only for local development.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from config.settings import Settings

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs"

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

# Handlers go on these namespaces rather than the root logger, so the Azure and
# HTTP libraries keep their own (quieter) defaults.
APP_NAMESPACES = ("app", "mcp", "evals")


def get_logger(name: str = "app") -> logging.Logger:
    return logging.getLogger(name)


def configure_logging(settings: Settings) -> None:
    """Attach handlers and the level from ``settings``. Idempotent."""
    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    for namespace in APP_NAMESPACES:
        target = logging.getLogger(namespace)
        target.setLevel(settings.log_level.upper())
        if target.handlers:
            continue
        target.propagate = False

        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        target.addHandler(stream_handler)

        # File logging is a local-dev convenience only. In dev/prod the
        # platform collects stdout, and a writable directory is not guaranteed.
        if settings.is_local:
            try:
                LOG_DIR.mkdir(exist_ok=True)
                file_handler = RotatingFileHandler(
                    LOG_DIR / f"{namespace}.log",
                    maxBytes=2_000_000,
                    backupCount=5,
                    encoding="utf-8",
                )
                file_handler.setFormatter(formatter)
                target.addHandler(file_handler)
            except OSError:
                target.debug("No writable log directory; stdout only")


logger = get_logger()
