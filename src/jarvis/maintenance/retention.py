"""Disabled-by-default retention maintenance runner for JARVIS.

This module is a one-shot process intended to be started by an external
scheduler (for example a systemd timer). It reuses the existing, domain-specific
retention functions; it does not implement its own deletion logic.

Retention only runs when ``JARVIS_RETENTION_ENABLED`` is an explicit truthy
value. A missing, empty or unrecognised value disables the runner, so a
misconfiguration can never trigger deletion. The guard lives in this runner and
does not depend on systemd ordering or documentation.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path

from jarvis.core.config import Settings, load_settings
from jarvis.core.logging import configure_logging
from jarvis.database.database import Database
from jarvis.github.repository import retention_cleanup_github_events
from jarvis.infra_monitoring.repository import retention_cleanup_infra_monitoring
from jarvis.notifications.repository import retention_cleanup_notifications
from jarvis.web_monitoring.repository import retention_cleanup_web_monitoring

logger = getLogger("jarvis.maintenance.retention")

RETENTION_ENV_VAR = "JARVIS_RETENTION_ENABLED"
GITHUB_EVENTS_RETENTION_DAYS = 180
NOTIFICATIONS_RETENTION_DAYS = 90
WEB_MONITORING_RETENTION_DAYS = 90
INFRA_MONITORING_RETENTION_DAYS = 90
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class RetentionOutcome:
    """Result of a single retention pass."""

    enabled: bool
    github_events_deleted: int = 0
    notifications_deleted: int = 0
    web_checks_deleted: int = 0
    web_findings_deleted: int = 0
    infra_checks_deleted: int = 0
    infra_findings_deleted: int = 0
    github_error: str | None = None
    notifications_error: str | None = None
    web_monitoring_error: str | None = None
    infra_monitoring_error: str | None = None

    @property
    def ok(self) -> bool:
        return (
            self.github_error is None
            and self.notifications_error is None
            and self.web_monitoring_error is None
            and self.infra_monitoring_error is None
        )


def retention_enabled_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """Return True only for an explicit, recognised enable value.

    Missing, empty, whitespace-only and unrecognised values all return False so
    that an absent or malformed configuration is treated as disabled.
    """
    env = os.environ if environ is None else environ
    raw = env.get(RETENTION_ENV_VAR)
    if raw is None:
        return False
    return raw.strip().lower() in _TRUTHY_VALUES


def run_retention(
    database: Database,
    *,
    enabled: bool,
    now: str | None = None,
) -> RetentionOutcome:
    """Run both retention cleanups once, isolating failures of each part.

    ``enabled`` must be ``True`` for any work to happen; any other value makes
    this a pure no-op that never opens a connection or deletes a row. When
    enabled, a failure in one cleanup is logged and does not stop the other
    cleanup from being evaluated.
    """
    if not enabled:
        logger.info("event=retention.disabled reason=flag_off detail=no cleanup performed")
        return RetentionOutcome(enabled=False)

    github_deleted = 0
    github_error: str | None = None
    try:
        github_deleted = retention_cleanup_github_events(
            database,
            older_than_days=GITHUB_EVENTS_RETENTION_DAYS,
            now=now,
        )
    except Exception as exc:
        github_error = type(exc).__name__
        logger.exception("event=retention.github_cleanup.error")
    else:
        logger.info(
            "event=retention.github_cleanup.done retention_days=%d deleted=%d",
            GITHUB_EVENTS_RETENTION_DAYS,
            github_deleted,
        )

    notifications_deleted = 0
    notifications_error: str | None = None
    try:
        notifications_deleted = retention_cleanup_notifications(
            database,
            older_than_days=NOTIFICATIONS_RETENTION_DAYS,
            now=now,
        )
    except Exception as exc:
        notifications_error = type(exc).__name__
        logger.exception("event=retention.notifications_cleanup.error")
    else:
        logger.info(
            "event=retention.notifications_cleanup.done retention_days=%d deleted=%d",
            NOTIFICATIONS_RETENTION_DAYS,
            notifications_deleted,
        )

    web_checks_deleted = 0
    web_findings_deleted = 0
    web_monitoring_error: str | None = None
    try:
        web_result = retention_cleanup_web_monitoring(
            database,
            older_than_days=WEB_MONITORING_RETENTION_DAYS,
            now=now,
        )
        web_checks_deleted = int(web_result.get("web_checks_deleted", 0))
        web_findings_deleted = int(web_result.get("web_findings_deleted", 0))
    except Exception as exc:
        web_monitoring_error = type(exc).__name__
        logger.exception("event=retention.web_monitoring_cleanup.error")
    else:
        logger.info(
            "event=retention.web_monitoring_cleanup.done "
            "retention_days=%d checks_deleted=%d findings_deleted=%d",
            WEB_MONITORING_RETENTION_DAYS,
            web_checks_deleted,
            web_findings_deleted,
        )

    infra_checks_deleted = 0
    infra_findings_deleted = 0
    infra_monitoring_error: str | None = None
    try:
        infra_result = retention_cleanup_infra_monitoring(
            database,
            older_than_days=INFRA_MONITORING_RETENTION_DAYS,
            now=now,
        )
        infra_checks_deleted = int(infra_result.get("infra_checks_deleted", 0))
        infra_findings_deleted = int(infra_result.get("infra_findings_deleted", 0))
    except Exception as exc:
        infra_monitoring_error = type(exc).__name__
        logger.exception("event=retention.infra_monitoring_cleanup.error")
    else:
        logger.info(
            "event=retention.infra_monitoring_cleanup.done "
            "retention_days=%d checks_deleted=%d findings_deleted=%d",
            INFRA_MONITORING_RETENTION_DAYS,
            infra_checks_deleted,
            infra_findings_deleted,
        )

    return RetentionOutcome(
        enabled=True,
        github_events_deleted=github_deleted,
        notifications_deleted=notifications_deleted,
        web_checks_deleted=web_checks_deleted,
        web_findings_deleted=web_findings_deleted,
        infra_checks_deleted=infra_checks_deleted,
        infra_findings_deleted=infra_findings_deleted,
        github_error=github_error,
        notifications_error=notifications_error,
        web_monitoring_error=web_monitoring_error,
        infra_monitoring_error=infra_monitoring_error,
    )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run JARVIS retention maintenance once (disabled by default)"
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.toml")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run a single retention pass and return a process exit code."""
    env = os.environ if environ is None else environ
    args = _parse_args(argv)
    enabled = retention_enabled_from_env(env)

    try:
        settings = load_settings(config_path=args.config, environ=env)
    except Exception as exc:
        configure_logging(Settings(log_level="INFO"))
        logger.error(
            "event=retention.config.error error=%s detail=no cleanup performed",
            type(exc).__name__,
        )
        return 1

    configure_logging(settings)
    if not enabled:
        reason = "flag_off" if RETENTION_ENV_VAR in env else "flag_missing"
        logger.info(
            "event=retention.disabled reason=%s detail=no cleanup performed",
            reason,
        )
        return 0

    database = Database(settings.db_path)
    try:
        database.initialize()
    except Exception as exc:
        logger.error(
            "event=retention.database.error error=%s detail=no cleanup performed",
            type(exc).__name__,
        )
        return 1

    outcome = run_retention(database, enabled=True)
    if not outcome.ok:
        logger.error(
            "event=retention.completed_with_errors github_error=%s notifications_error=%s",
            outcome.github_error,
            outcome.notifications_error,
        )
        return 1

    logger.info(
        "event=retention.completed github_events_deleted=%d notifications_deleted=%d "
        "web_checks_deleted=%d web_findings_deleted=%d "
        "infra_checks_deleted=%d infra_findings_deleted=%d",
        outcome.github_events_deleted,
        outcome.notifications_deleted,
        outcome.web_checks_deleted,
        outcome.web_findings_deleted,
        outcome.infra_checks_deleted,
        outcome.infra_findings_deleted,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
