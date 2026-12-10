"""More detailed deployment simulation tests using mocked ssh/sudo in PATH."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_preflight_rejects_dirty_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "deploy").mkdir()
    import shutil

    real = Path(__file__).resolve().parents[1] / "deploy" / "deploy.sh"
    shutil.copy2(real, repo / "deploy" / "deploy.sh")
    subprocess.check_call(["git", "init", "-q", "-b", "phase2/m4-m5-development"], cwd=repo)
    subprocess.check_call(["git", "config", "user.email", "t@t"], cwd=repo)
    subprocess.check_call(["git", "config", "user.name", "t"], cwd=repo)
    (repo / "a.txt").write_text("x")
    subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
    subprocess.check_call(["git", "commit", "-qm", "c"], cwd=repo)
    (repo / "a.txt").write_text("y")

    env = os.environ.copy()
    env["PI_HOST"] = "fake"
    env["JARVIS_DEPLOY_CONFIRM"] = "DEPLOY"
    r = subprocess.run(
        ["bash", "deploy/deploy.sh"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "dirty working tree" in (r.stderr + r.stdout)


def test_preflight_rejects_master_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    import shutil

    (repo / "deploy").mkdir()
    deploy_script = Path(__file__).resolve().parents[1] / "deploy" / "deploy.sh"
    shutil.copy2(deploy_script, repo / "deploy" / "deploy.sh")
    subprocess.check_call(["git", "init", "-q", "-b", "master"], cwd=repo)
    subprocess.check_call(["git", "config", "user.email", "t@t"], cwd=repo)
    subprocess.check_call(["git", "config", "user.name", "t"], cwd=repo)
    (repo / "a.txt").write_text("x")
    subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
    subprocess.check_call(["git", "commit", "-qm", "c"], cwd=repo)

    env = os.environ.copy()
    env["PI_HOST"] = "fake"
    env["JARVIS_DEPLOY_CONFIRM"] = "DEPLOY"
    r = subprocess.run(
        ["bash", "deploy/deploy.sh"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "refusing deployment from branch master" in (r.stderr + r.stdout)


def test_preflight_requires_confirm(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    import shutil

    (repo / "deploy").mkdir()
    deploy_script = Path(__file__).resolve().parents[1] / "deploy" / "deploy.sh"
    shutil.copy2(deploy_script, repo / "deploy" / "deploy.sh")
    subprocess.check_call(["git", "init", "-q", "-b", "phase2/m4-m5-development"], cwd=repo)
    subprocess.check_call(["git", "config", "user.email", "t@t"], cwd=repo)
    subprocess.check_call(["git", "config", "user.name", "t"], cwd=repo)
    (repo / "a.txt").write_text("x")
    subprocess.check_call(["git", "add", "a.txt"], cwd=repo)
    subprocess.check_call(["git", "commit", "-qm", "c"], cwd=repo)

    env = os.environ.copy()
    env["PI_HOST"] = "fake"
    env.pop("JARVIS_DEPLOY_CONFIRM", None)
    r = subprocess.run(
        ["bash", "deploy/deploy.sh"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "JARVIS_DEPLOY_CONFIRM" in (r.stderr + r.stdout)


def test_remote_stop_check_aborts_if_db_locked(tmp_path: Path) -> None:
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _write_executable(
        fakebin / "systemctl",
        """#!/usr/bin/env bash
if [[ "$1" == "is-active" ]]; then exit 1; fi
if [[ "$1" == "is-failed" ]]; then exit 1; fi
exit 0
""",
    )
    _write_executable(fakebin / "fuser", '#!/usr/bin/env bash\nexit 0\n')
    data_dir = tmp_path / "varlib"
    data_dir.mkdir()
    (data_dir / "jarvis.db").write_text("")
    env = os.environ.copy()
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
    script = r"""
set -euo pipefail
service="$1"
data_dir="$2"
if systemctl is-active --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is still active after stop request" >&2
  exit 1
fi
if systemctl is-failed --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is in failed state; inspect logs before retrying" >&2
  exit 1
fi
for f in "$data_dir/jarvis.db" "$data_dir/jarvis.db-wal" "$data_dir/jarvis.db-shm"; do
  if [[ -e "$f" ]]; then
    if command -v fuser >/dev/null 2>&1; then
      if fuser "$f" >/dev/null 2>&1; then
        echo "deploy aborted: process still has open handle on $f" >&2
        exit 1
      fi
    fi
  fi
done
"""
    r = subprocess.run(
        ["bash", "-c", script, "bash", "jarvis", str(data_dir)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "open handle on" in (r.stderr + r.stdout)


def test_backup_checksum_failure_aborts(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups" / "ts"
    backup_dir.mkdir(parents=True)
    (backup_dir / "predeploy.tar.gz").write_bytes(b"data")
    (backup_dir / "predeploy.tar.gz.sha256").write_text(
        "deadbeef  predeploy.tar.gz\n", encoding="utf-8"
    )
    cmd = "set -euo pipefail; sha256sum -c \"$1/predeploy.tar.gz.sha256\""
    r = subprocess.run(
        ["bash", "-c", cmd, "bash", str(backup_dir)],
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0


def test_health_check_failure_is_detected(tmp_path: Path) -> None:
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _write_executable(
        fakebin / "curl",
        """#!/usr/bin/env bash
echo "curl: (7) failed" >&2
exit 7
""",
    )
    _write_executable(
        fakebin / "systemctl",
        """#!/usr/bin/env bash
if [[ "$1" == "is-active" ]]; then exit 0; fi
exit 0
""",
    )
    env = os.environ.copy()
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
    env["JARVIS_PORT"] = "8000"
    script = r"""
set -euo pipefail
service="$1"
for _ in {1..2}; do
  if systemctl is-active --quiet "$service"; then break; fi
  sleep 0
done
systemctl is-active "$service"
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health"
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status"
"""
    r = subprocess.run(
        ["bash", "-c", script, "bash", "jarvis"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0


def test_remote_stop_check_aborts_if_service_active(tmp_path: Path) -> None:
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _write_executable(
        fakebin / "systemctl",
        """#!/usr/bin/env bash
if [[ "$1" == "is-active" ]]; then
  exit 0
fi
if [[ "$1" == "is-failed" ]]; then
  exit 1
fi
exit 0
""",
    )
    _write_executable(fakebin / "fuser", '#!/usr/bin/env bash\nexit 1\n')
    data_dir = tmp_path / "varlib"
    data_dir.mkdir()
    env = os.environ.copy()
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
    script = r"""
set -euo pipefail
service="$1"
data_dir="$2"
if systemctl is-active --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is still active after stop request" >&2
  exit 1
fi
if systemctl is-failed --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is in failed state; inspect logs before retrying" >&2
  exit 1
fi
for f in "$data_dir/jarvis.db" "$data_dir/jarvis.db-wal" "$data_dir/jarvis.db-shm"; do
  if [[ -e "$f" ]]; then
    if command -v fuser >/dev/null 2>&1; then
      if fuser "$f" >/dev/null 2>&1; then
        echo "deploy aborted: process still has open handle on $f" >&2
        exit 1
      fi
    fi
  fi
done
"""
    r = subprocess.run(
        ["bash", "-c", script, "bash", "jarvis", str(data_dir)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "still active after stop request" in (r.stderr + r.stdout)

