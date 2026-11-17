"""Tests for logging setup."""

import io
import logging

import pytest

from jarvis.core.config import Settings
from jarvis.core.logging import configure_logging, get_logger


def test_configure_logging_writes_message() -> None:
    stream = io.StringIO()
    logger = configure_logging(Settings(log_level="DEBUG"), stream=stream)
    logger.debug("hello %s", "world")
    output = stream.getvalue()
    assert "hello world" in output
    assert "DEBUG" in output
    assert logger.level == logging.DEBUG


def test_invalid_level_rejected() -> None:
    with pytest.raises(ValueError, match="invalid log level"):
        configure_logging(Settings(log_level="NONSENSE"))


def test_get_logger_uses_namespace() -> None:
    assert get_logger("jarvis.api").name == "jarvis.api"
