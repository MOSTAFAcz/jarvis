"""Application startup and shutdown hooks."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator

from fastapi import FastAPI

from jarvis import __version__
from jarvis.database.database import Database
from jarvis.github.worker import GitHubWorker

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
    app.state.worker = None
    logger.info("JARVIS %s started with database %s", __version__, database.path)

    worker: GitHubWorker | None = None
    if settings.github_enabled and settings.github_worker_enabled:
        worker = GitHubWorker(database, settings)
        await worker.start()
        app.state.worker = worker
        logger.info("event=github.worker.enabled worker_id=%s", worker.worker_id)

    try:
        yield
    finally:
        if worker is not None:
            await worker.stop()
        logger.info("JARVIS shutdown complete")
