"""Logging configuration for JARVIS."""

from __future__ import annotations

import logging
from typing import TextIO

from .config import Settings
from .redaction import redact_text

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"
_LOGGER_NAME = "jarvis"


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            exc_type, exc_value, exc_tb = record.exc_info
            if exc_value is not None:
                message = redact_text(str(exc_value))
                try:
                    safe_value = exc_type(message)
                except Exception:
                    safe_value = RuntimeError(message)
                record.exc_info = (type(safe_value), safe_value, exc_tb)
                record.exc_text = None
        return True


class _JarvisStreamHandler(logging.StreamHandler):
    pass


def configure_logging(settings: Settings, stream: TextIO | None = None) -> logging.Logger:
    """Configure the package logger and return it."""
    level = logging.getLevelName(settings.log_level.upper())
    if not isinstance(level, int):
        raise ValueError(f"invalid log level: {settings.log_level}")

    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        if isinstance(handler, _JarvisStreamHandler):
            logger.removeHandler(handler)

    handler = _JarvisStreamHandler(stream)
    handler.addFilter(_RedactingFilter())
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger.addHandler(handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a logger inside the JARVIS namespace."""
    return logging.getLogger(name if name else _LOGGER_NAME)
