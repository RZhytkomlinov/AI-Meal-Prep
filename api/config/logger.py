"""Application logging.

Writes to stdout always (that is what container platforms collect) and to a
rotating file only for local development. Level comes from ``LOG_LEVEL``, read
straight from the environment so this module stays free of other imports and
can be used by the MCP servers too.
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs"

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


def get_logger(name: str = "app", level: str | int | None = None) -> logging.Logger:
    logger = logging.getLogger(name)
    resolved = level or os.getenv("LOG_LEVEL", "INFO")

    if logger.handlers:
        logger.setLevel(resolved)
        return logger

    logger.setLevel(resolved)
    logger.propagate = False
    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    # File logging is a local-dev convenience only. In dev/prod the platform
    # collects stdout, and a writable log directory is not guaranteed.
    if os.getenv("APP_ENV", "local") == "local":
        try:
            LOG_DIR.mkdir(exist_ok=True)
            file_handler = RotatingFileHandler(
                LOG_DIR / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError:
            logger.debug("No writable log directory; stdout only")

    return logger


logger = get_logger()
