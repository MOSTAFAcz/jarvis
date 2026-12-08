"""Application startup and shutdown hooks."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator

from fastapi import FastAPI

from jarvis import __version__
from jarvis.analysis.ollama import OllamaClient
from jarvis.analysis.service import IncidentAnalyzer
from jarvis.database.database import Database
from jarvis.github.api import create_github_components
from jarvis.github.handler import GitHubJobHandler
from jarvis.github.worker import GitHubWorker
from jarvis.notifications.service import NotificationEngine, OutboxOnlyAdapter

from .config import Settings
from .logging import configure_logging, get_logger


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI, settings: Settings) -> AsyncIterator[None]:
    """Initialize shared state on startup and log a clean shutdown."""
    configure_logging(settings)
    logger = get_logger()
    database = Database(settings.db_path)
    app.state.settings = settings
    app.state.started_at = time.monotonic()
    app.state.worker = None
    app.state.github_api = None
    app.state.incident_analyzer = None
    app.state.notification_engine = None

    worker: GitHubWorker | None = None
    analyzer: IncidentAnalyzer | None = None
    notifier: NotificationEngine | None = None
    try:
        database.initialize()
        app.state.database = database
        logger.info("JARVIS %s started with database %s", __version__, database.path)
        if settings.github_enabled and settings.github_worker_enabled:
            _, _, api = create_github_components(settings)
            notifier = NotificationEngine(database, adapters=[OutboxOnlyAdapter("discord")])
            if settings.ai_analysis_enabled:
                client = OllamaClient(
                    base_url=settings.ollama_base_url,
                    model=settings.ollama_model,
                    timeout_seconds=settings.ollama_timeout_seconds,
                    max_response_bytes=settings.ollama_max_response_bytes,
                )
                analyzer = IncidentAnalyzer(database, client)
                logger.info("event=github.analysis.enabled model=%s", settings.ollama_model)
            handler = GitHubJobHandler(
                database, settings.github_installation_id, api, analyzer, notifier=notifier
            )
            worker = GitHubWorker(database, settings, handler=handler)
            await worker.start()
            app.state.worker = worker
            app.state.github_api = api
            app.state.incident_analyzer = analyzer
            app.state.notification_engine = notifier
            logger.info("event=github.worker.enabled worker_id=%s", worker.worker_id)
        yield
    finally:
        if worker is not None:
            await worker.stop()
        app.state.worker = None
        app.state.github_api = None
        app.state.incident_analyzer = None
        app.state.notification_engine = None
        logger.info("JARVIS shutdown complete")
