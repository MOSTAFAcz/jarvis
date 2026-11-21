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
    assert "sudo -n true" in script
    assert "VERSION_ID" in script
    assert "dpkg --print-architecture" in script
    assert "sys.version_info[:2] == (3, 13)" in script
    assert "import ensurepip" in script
    assert "id jarvis" in script
    assert "expected $app_dir owned by jarvis:jarvis" in script
    assert "expected $data_dir owned by jarvis:jarvis" in script


def test_deploy_script_protects_backup_migration_and_rollback() -> None:
    script = read_relative("deploy/deploy.sh")
    assert "predeploy.tar.gz" in script
    assert "predeploy.tar.gz.sha256" in script
    assert 'systemd-${SERVICE}-${BACKUP_NAME}.service.bak' in script
    assert "UNIT_BACKED_UP" in script
    assert "is-active" in script and "still active after stop request" in script
    assert "sha256sum -c" in script
    assert script.index("systemctl stop") < script.index("predeploy.tar.gz")
    assert ".venv" in script
    assert "--exclude '.venv*'" in script or "--exclude='.venv*'" in script
    assert "config/config.toml" in script
    assert "*.pem" in script
    assert "*.key" in script
    assert "--rsync-path='sudo -u jarvis rsync'" in script
    assert "sudo -u jarvis bash -s" in script
    assert "python3 -m venv .venv" in script
    assert "--only-binary=:all:" in script
    assert "Database(get_settings().db_path)" in script
    assert "initialize()" in script
    assert "current_version(connection)" in script
    assert "integrity_check" in script
    assert "schema_phase" in script
    assert "MIGRATIONS_DIR" in script
    assert '"004_queue_indexes.sql"' in script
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
        "schema_version=4 integrity=ok schema_phase=4",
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
    ]
    indexes = (migrations_dir / "004_queue_indexes.sql").read_text(encoding="utf-8")
    assert "CREATE INDEX IF NOT EXISTS idx_github_audit_delivery_outcome" in indexes
    assert "CREATE INDEX IF NOT EXISTS idx_github_audit_event_outcome" in indexes
    assert "CREATE INDEX IF NOT EXISTS idx_github_jobs_status_updated" in indexes
    assert "UPDATE app_meta SET value = '4' WHERE key = 'schema_phase';" in indexes
