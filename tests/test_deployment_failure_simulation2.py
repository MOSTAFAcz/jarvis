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

    real = Path("/home/chlup/jarvis/deploy/deploy.sh")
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
    shutil.copy2(Path("/home/chlup/jarvis/deploy/deploy.sh"), repo / "deploy" / "deploy.sh")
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
    shutil.copy2(Path("/home/chlup/jarvis/deploy/deploy.sh"), repo / "deploy" / "deploy.sh")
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

