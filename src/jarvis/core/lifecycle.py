"""Application startup and shutdown hooks."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import AsyncIterator

from fastapi import FastAPI

from jarvis import __version__
from jarvis.analysis.ollama import OllamaClient
from jarvis.analysis.service import IncidentAnalyzer
from jarvis.communication.discord.adapter import DiscordNotificationAdapter
from jarvis.communication.discord.gateway import HttpDiscordGateway
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.github.api import create_github_components
from jarvis.github.handler import GitHubJobHandler
from jarvis.github.worker import GitHubWorker
from jarvis.infra_monitoring.worker import InfraMonitorWorker, InfraMonitorWorkerConfig
from jarvis.notifications.service import NotificationEngine, OutboxOnlyAdapter
from jarvis.web_monitoring.worker import WebMonitorWorker, WebMonitorWorkerConfig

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
    app.state.web_monitor_worker = None
    app.state.infra_monitor_worker = None
    app.state.github_api = None
    app.state.incident_analyzer = None
    app.state.notification_engine = None
    app.state.discord_adapter = None

    worker: GitHubWorker | None = None
    web_worker: WebMonitorWorker | None = None
    analyzer: IncidentAnalyzer | None = None
    notifier: NotificationEngine | None = None
    discord_adapter: DiscordNotificationAdapter | None = None
    try:
        database.initialize()
        app.state.database = database
        logger.info("JARVIS %s started with database %s", __version__, database.path)

        discord_token = os.environ.get("JARVIS_DISCORD_BOT_TOKEN", "")
        if settings.discord_enabled and discord_token and settings.discord_channel_id:
            gateway = HttpDiscordGateway(
                discord_token,
                api_base_url="https://discord.com/api/v10",
                timeout_seconds=10.0,
            )
            discord_adapter = DiscordNotificationAdapter(
                gateway,
                settings.discord_channel_id,
            )
            app.state.discord_adapter = discord_adapter
            logger.info(
                "event=discord.adapter.enabled channel_id=%s", settings.discord_channel_id
            )

        if settings.github_enabled and settings.github_worker_enabled:
            _, _, api = create_github_components(settings)
            discord_adapter_for_notifier = discord_adapter or OutboxOnlyAdapter("discord")
            notifier = NotificationEngine(database, adapters=[discord_adapter_for_notifier])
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
        if settings.web_monitoring_enabled and settings.web_monitoring_worker_enabled:
            if notifier is None:
                discord_adapter_for_notifier = discord_adapter or OutboxOnlyAdapter("discord")
                notifier = NotificationEngine(
                    database, adapters=[discord_adapter_for_notifier]
                )
                app.state.notification_engine = notifier
            web_worker = WebMonitorWorker(
                database,
                notifier=notifier,
                config=WebMonitorWorkerConfig(
                    poll_seconds=settings.web_monitoring_poll_seconds,
                    lease_seconds=settings.web_monitoring_lease_seconds,
                    max_concurrency=settings.web_monitoring_max_concurrency,
                    max_attempts=settings.web_monitoring_max_attempts,
                ),
            )
            try:
                await web_worker.start()
            except Exception:
                await web_worker.stop()
                raise
            app.state.web_monitor_worker = web_worker
            logger.info("event=web_monitor.worker.enabled worker_id=%s", web_worker.worker_id)
        if settings.infra_monitoring_enabled and settings.infra_monitoring_worker_enabled:
            if notifier is None:
                discord_adapter_for_notifier = discord_adapter or OutboxOnlyAdapter("discord")
                notifier = NotificationEngine(
                    database, adapters=[discord_adapter_for_notifier]
                )
                app.state.notification_engine = notifier
            infra_worker = InfraMonitorWorker(
                database,
                notifier=notifier,
                config=InfraMonitorWorkerConfig(
                    poll_seconds=settings.infra_monitoring_poll_seconds,
                    lease_seconds=settings.infra_monitoring_lease_seconds,
                    max_concurrency=settings.infra_monitoring_max_concurrency,
                ),
            )
            try:
                await infra_worker.start()
            except Exception:
                await infra_worker.stop()
                raise
            app.state.infra_monitor_worker = infra_worker
            logger.info("event=infra_monitor.worker.enabled worker_id=%s", infra_worker.worker_id)
        yield
    finally:
        if discord_adapter is not None:
            discord_adapter.close()
        if web_worker is not None:
            await web_worker.stop()
        if worker is not None:
            await worker.stop()
        infra_worker = getattr(app.state, "infra_monitor_worker", None)
        if infra_worker is not None:
            await infra_worker.stop()
        app.state.web_monitor_worker = None
        app.state.worker = None
        app.state.infra_monitor_worker = None
        app.state.github_api = None
        app.state.incident_analyzer = None
        app.state.notification_engine = None
        app.state.discord_adapter = None
        logger.info("JARVIS shutdown complete")
