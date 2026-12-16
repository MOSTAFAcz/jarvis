"""Tests for local M6.1 deployment preparation artifacts."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_relative(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_deploy_script_requires_confirmation_and_checks_target() -> None:
    script = read_relative("deploy/deploy.sh")
    assert "JARVIS_DEPLOY_CONFIRM" in script
    assert 'JARVIS_DEPLOY_CONFIRM" != "DEPLOY' in script
    assert "--delete" not in script
    assert "bash -lc" not in script
    assert "bash -s" in script
    assert '"master"' in script
    assert '"main"' in script
    assert "git status --porcelain" in script
    assert "sudo -n true" not in script
    assert "VERSION_ID" in script
    assert 'arch="$(uname -m)"' in script or "uname -m" in script
    assert "3.13.5" in script
    assert "id -u jarvis" in script
    assert "app directory owner is not jarvis:jarvis" in script
    assert "data directory mode is not 750" in script


def test_deploy_script_protects_backup_migration_and_rollback() -> None:
    script = read_relative("deploy/deploy.sh")
    assert "predeploy.tar.gz" in script
    assert "predeploy.tar.gz.sha256" in script
    assert 'systemd-${SERVICE}-${BACKUP_NAME}.service.bak' in script
    assert "is-active" in script and "still active after stop request" in script
    assert "DISCORD_SERVICE=jarvis-discord" in script
    assert "systemctl stop \"$main_service\"" in script
    assert "systemctl daemon-reload" in script
    assert "systemctl enable \"$discord_service\"" in script
    assert "systemctl disable \"$discord_service\"" in script
    assert "systemctl enable --now \"$discord_service\"" not in script
    assert "JARVIS_DISCORD_START" in script
    assert "discord_start=false: unit installed, disabled and not started" in script
    assert "rollback verification failed" in (
        script + (ROOT / "deploy" / "rollback_remote.sh").read_text(encoding="utf-8")
    )
    assert "BACKUP_CREATED" in script
    assert "tar -C / -czf \"$archive\"" in script
    assert "sha256sum -c" in script
    assert script.index('systemctl stop "$main_service"') < script.index(
        'tar -C / -czf "$archive"'
    )
    assert ".venv" in script
    assert "--exclude '.venv*'" in script or "--exclude='.venv*'" in script
    assert "config/config.toml" in script
    assert "*.pem" in script
    assert "*.key" in script
    assert ".upload" in script
    assert "sudo -u jarvis bash -s" in script
    assert "python3 -m venv .venv" in script
    assert "--prefer-binary" in script
    assert "Database(get_settings().db_path)" in script
    assert "initialize()" in script
    assert "current_version(connection)" in script
    assert "integrity_check" in script
    assert "schema_phase" in script
    assert "MIGRATIONS_DIR" in script
    assert '"004_queue_indexes.sql"' in script
    assert '"005_incident_analysis.sql"' in script
    assert '"006_notifications.sql"' in script
    assert '"007_discord_hardening.sql"' in script
    assert "NEXT_RELEASE" in script or "PREV_RELEASE" in script
    assert 'curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health"' in script
    assert 'curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status"' in script
    assert "chmod 0600" in script


def test_systemd_unit_uses_expected_paths_and_hardening() -> None:
    unit = read_relative("deploy/jarvis.service")
    assert "EnvironmentFile=/etc/jarvis/jarvis.env" in unit
    assert "WorkingDirectory=/opt/jarvis" in unit
    assert "ExecStart=/opt/jarvis/.venv/bin/python -m jarvis.main" in unit
    assert "User=jarvis" in unit
    assert "Group=jarvis" in unit
    assert "NoNewPrivileges=yes" in unit
    assert "PrivateTmp=yes" in unit
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=yes" in unit
    assert "ReadWritePaths=/var/lib/jarvis" in unit
    assert "MemoryMax=2G" in unit
    assert "CPUQuota=100%" in unit


def test_environment_example_is_safe_by_default() -> None:
    env = read_relative("deploy/jarvis.env.example")
    assert "JARVIS_HOST=127.0.0.1" in env
    assert "JARVIS_DB_PATH=/var/lib/jarvis/jarvis.db" in env
    assert "JARVIS_GITHUB_ENABLED=false" in env
    assert "JARVIS_GITHUB_WORKER_ENABLED=false" in env
    assert "JARVIS_GITHUB_JOB_LEASE_SECONDS=900" in env
    assert "JARVIS_AI_ANALYSIS_ENABLED=false" in env
    assert "JARVIS_OLLAMA_BASE_URL=http://127.0.0.1:11434" in env
    assert "JARVIS_OLLAMA_MODEL=llama3.2:3b" in env
    assert "JARVIS_OLLAMA_TIMEOUT_SECONDS=180" in env
    assert "JARVIS_OLLAMA_MAX_RESPONSE_BYTES=65536" in env
    assert "SECRET" not in env
    assert "PRIVATE_KEY" not in env


def test_deployment_documentation_lists_required_secrets_and_app_settings() -> None:
    docs = read_relative("deploy/README.md")
    for value in (
        "JARVIS_GITHUB_WEBHOOK_SECRET",
        "JARVIS_GITHUB_PRIVATE_KEY_PATH",
        "JARVIS_GITHUB_APP_ID",
        "JARVIS_GITHUB_INSTALLATION_ID",
        "issues",
        "pull_request",
        "issue_comment",
        "workflow_run",
        "push",
        "Metadata: read-only",
        "Contents: read-only",
        "Issues: read-only",
        "Pull requests: read-only",
        "Actions: read-only",
        "predeploy.tar.gz",
        "predeploy.tar.gz.sha256",
        "bash -s",
        "sudo -u jarvis",
        "0640",
        "schema_version=13 integrity=ok schema_phase=13",
        "013_ai_extension.sql",
        "installed package's migrations directory",
        "Four-hour stability window",
        "Twenty-four-hour soak",
    ):
        assert value in docs
    assert "/tmp/jarvis-backup.tar.gz" not in docs


def test_deployment_documentation_records_compatibility_evidence() -> None:
    docs = read_relative("deploy/README.md")
    for value in (
        "Debian 13",
        "Python 3.13",
        "arm64",
        "--only-binary=:all:",
        "cp313",
        "manylinux2014_aarch64",
        "manylinux_2_17_aarch64",
        "py3-none-any",
    ):
        assert value in docs


def test_runtime_dependencies_are_pinned() -> None:
    lock = read_relative("requirements.lock.txt")
    lines = [line.strip() for line in lock.splitlines() if line.strip()]
    assert lines
    assert all("==" in line for line in lines)
    for package in ("cryptography==", "fastapi==", "psutil==", "pydantic_core==", "uvicorn=="):
        assert package in lock


def test_python_requirement_allows_313() -> None:
    pyproject = read_relative("pyproject.toml")
    assert 'requires-python = ">=3.11"' in pyproject
    assert 'target-version = "py311"' in pyproject


def test_migration_chain_is_contiguous_and_current() -> None:
    migrations_dir = ROOT / "src/jarvis/database/migrations"
    names = sorted(path.name for path in migrations_dir.glob("*.sql"))
    assert names == [
        "001_init.sql",
        "002_github.sql",
        "003_queue_lease.sql",
        "004_queue_indexes.sql",
        "005_incident_analysis.sql",
        "006_notifications.sql",
        "007_discord_hardening.sql",
        "008_web_monitoring.sql",
        "009_web_monitoring_leases.sql",
        "010_web_monitoring_incident_analyses.sql",
        "011_notification_delivery_priority.sql",
        "012_infra_monitoring.sql",
        "013_ai_extension.sql",
    ]
    indexes = (migrations_dir / "004_queue_indexes.sql").read_text(encoding="utf-8")
    assert "CREATE INDEX IF NOT EXISTS idx_github_audit_delivery_outcome" in indexes
    assert "CREATE INDEX IF NOT EXISTS idx_github_audit_event_outcome" in indexes
    assert "CREATE INDEX IF NOT EXISTS idx_github_jobs_status_updated" in indexes
    assert "UPDATE app_meta SET value = '4' WHERE key = 'schema_phase';" in indexes
    analysis = (migrations_dir / "005_incident_analysis.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS github_incident_analyses" in analysis
    assert "delivery_id TEXT NOT NULL UNIQUE" in analysis
    assert "UPDATE app_meta SET value = '5' WHERE key = 'schema_phase';" in analysis
    notifications = (migrations_dir / "006_notifications.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS notification_events" in notifications
    assert "CREATE TABLE IF NOT EXISTS notification_deliveries" in notifications
    assert "CREATE TABLE IF NOT EXISTS notification_audit" in notifications
    assert "dedupe_key  TEXT NOT NULL UNIQUE" in notifications
    assert "UPDATE app_meta SET value = '6' WHERE key = 'schema_phase';" in notifications
    hardening = (migrations_dir / "007_discord_hardening.sql").read_text(encoding="utf-8")
    assert "lease_until" in hardening
    assert "worker_id" in hardening
    assert "claim_token" in hardening
    assert "discord_command_state" in hardening
    assert "UPDATE app_meta SET value = '7' WHERE key = 'schema_phase';" in hardening
    web = (migrations_dir / "008_web_monitoring.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS web_monitors" in web
    assert "CREATE TABLE IF NOT EXISTS web_checks" in web
    assert "CREATE TABLE IF NOT EXISTS web_findings" in web
    assert "CREATE TABLE IF NOT EXISTS web_audit" in web
    assert "UPDATE app_meta SET value = '8' WHERE key = 'schema_phase';" in web
    leases = (migrations_dir / "009_web_monitoring_leases.sql").read_text(encoding="utf-8")
    assert "lease_until" in leases
    assert "lease_owner" in leases
    assert "UPDATE app_meta SET value = '9' WHERE key = 'schema_phase';" in leases
    incidents = (
        migrations_dir / "010_web_monitoring_incident_analyses.sql"
    ).read_text(encoding="utf-8")
    assert "finding_id" in incidents
    assert "monitor_id" in incidents
    assert "UPDATE app_meta SET value = '10' WHERE key = 'schema_phase';" in incidents
    priority = (
        migrations_dir / "011_notification_delivery_priority.sql"
    ).read_text(encoding="utf-8")
    assert "ADD COLUMN priority" in priority
    assert "idx_notification_deliveries_unique_priority" in priority
    assert "UPDATE app_meta SET value = '11' WHERE key = 'schema_phase';" in priority
    ai_ext = (migrations_dir / "013_ai_extension.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS ai_recurring_patterns" in ai_ext
    assert "CREATE TABLE IF NOT EXISTS ai_trend_snapshots" in ai_ext
    assert "CREATE TABLE IF NOT EXISTS ai_recommendations" in ai_ext
    assert "UPDATE app_meta SET value = '13' WHERE key = 'schema_phase';" in ai_ext
