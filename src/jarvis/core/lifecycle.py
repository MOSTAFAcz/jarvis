"""Application startup and shutdown hooks."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator

from fastapi import FastAPI

from jarvis import __version__
from jarvis.database.database import Database

from .config import Settings
from .logging import configure_logging, get_logger


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI, settings: Settings) -> AsyncIterator[None]:
    """Initialize shared state on startup and log a clean shutdown."""
    configure_logging(settings)
    logger = get_logger()
    database = Database(settings.db_path)
    database.initialize()
    app.state.settings = settings
    app.state.database = database
    app.state.started_at = time.monotonic()
    logger.info("JARVIS %s started with database %s", __version__, database.path)
    try:
        yield
    finally:
        logger.info("JARVIS shutdown complete")
