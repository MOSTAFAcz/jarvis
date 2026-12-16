"""Behavioral tests that execute the real deploy script against a fake Pi."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SCRIPT = REPO_ROOT / "deploy" / "deploy.sh"

_FAKE_DISPATCHER = r'''
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

command = sys.argv[1]
args = sys.argv[2:]
root = Path(os.environ["SANDBOX"])
fake_bin = Path(os.environ["FAKE_BIN"])
original_path = os.environ["ORIGINAL_PATH"]
real_python = os.environ["REAL_PYTHON"]
fake_script = os.environ["FAKE_SCRIPT"]


def rewrite(value):
    text = str(value)
    if text.startswith(str(root)):
        return text
    for prefix in ("/etc", "/opt", "/var", "/home/jarvis"):
        text = text.replace(prefix, str(root) + prefix)
    return text.replace(" -C / ", " -C " + str(root) + " ")


def fake_env():
    env = os.environ.copy()
    env["PATH"] = str(fake_bin) + ":" + original_path
    return env


def run_real(executable, arguments, **kwargs):
    env = os.environ.copy()
    env["PATH"] = original_path
    return subprocess.run([executable, *arguments], env=env, **kwargs)


if command == "ssh":
    arguments = [item for item in args if item != "-t"]
    host = arguments[0]
    rest = arguments[1:]
    with open(os.environ["SSH_LOG"], "a", encoding="utf-8") as handle:
        handle.write(" ".join([host, *rest]) + "\n")
    if "bash" in rest and "-s" in rest:
        script = fake_bin.parent / ("ssh-remote-" + str(time.time_ns()) + ".sh")
        script.write_text(rewrite(sys.stdin.read()), encoding="utf-8")
        script.chmod(0o755)
        index = rest.index("-s")
        remote_args = [rewrite(item) for item in rest[index + 1 :]]
        result = subprocess.run(
            ["bash", str(script), *remote_args], env=fake_env(), check=False
        )
        sys.exit(result.returncode)
    command_text = " ".join(rewrite(item) for item in rest)
    result = subprocess.run(["bash", "-c", command_text], env=fake_env(), check=False)
    sys.exit(result.returncode)

if command == "sudo":
    if args and args[0] == "-v":
        sys.exit(0)
    while args and args[0] in ("-n", "-H"):
        args.pop(0)
    if args[:2] == ["-u", "jarvis"]:
        args = args[2:]
    if not args:
        sys.exit(0)
    os.execvpe(args[0], args, fake_env())

if command == "systemctl":
    state_path = Path(os.environ["SYSTEMCTL_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    options = [item for item in args if item.startswith("--")]
    targets = [item for item in args if not item.startswith("-")]
    operation = targets[0] if targets else ""
    unit = targets[1] if len(targets) > 1 else ""
    unit_path = root / "etc/systemd/system" / (unit + ".service")
    if operation == "cat":
        sys.exit(0 if unit_path.exists() else 1)
    if operation == "is-enabled":
        if not unit_path.exists():
            print("missing")
            sys.exit(1)
        enabled = bool(state["enabled"].get(unit, False))
        print("enabled" if enabled else "disabled")
        sys.exit(0 if enabled else 1)
    if operation == "is-active":
        active = bool(state["active"].get(unit, False))
        if "--quiet" in options:
            sys.exit(0 if active else 1)
        print("active" if active else "inactive")
        sys.exit(0)
    if operation == "is-failed":
        sys.exit(1)
    if operation == "enable":
        state["enabled"][unit] = True
        if "--now" in options:
            state["active"][unit] = True
    elif operation == "disable":
        state["enabled"][unit] = False
    elif operation == "start":
        state["active"][unit] = True
    elif operation == "stop":
        state["active"][unit] = False
    elif operation in ("daemon-reload", "reset-failed"):
        pass
    else:
        sys.exit(2)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    sys.exit(0)

if command == "curl":
    count_path = Path(os.environ["CURL_COUNT"])
    count = int(count_path.read_text(encoding="utf-8")) if count_path.exists() else 0
    count_path.write_text(str(count + 1), encoding="utf-8")
    if count < int(os.environ.get("CURL_FAIL_CALLS", "0")):
        sys.exit(22)
    print('{"status":"ok"}')
    sys.exit(0)

if command == "git":
    if args == ["rev-parse", "--abbrev-ref", "HEAD"]:
        print(os.environ.get("GIT_BRANCH", "feature/deploy-behavior"))
    elif args == ["status", "--porcelain"]:
        if os.environ.get("GIT_DIRTY") == "1":
            print(" M deploy/deploy.sh")
    elif args == ["rev-parse", "--short", "HEAD"]:
        print("abc1234")
    else:
        sys.exit(2)
    sys.exit(0)

if command == "rsync":
    destination = args[-1]
    if ":" in destination and not destination.startswith("/"):
        target = rewrite(destination.split(":", 1)[1])
        shutil.copytree(
            Path.cwd(),
            target,
            ignore=shutil.ignore_patterns(
                ".git", ".venv", ".venv*", "__pycache__", "*.pyc",
                ".pytest_cache", ".ruff_cache", "data", "*.db", "*.db-wal",
                "*.db-shm", ".env", "config/config.toml", "*.pem", "*.key",
            ),
            dirs_exist_ok=True,
        )
    else:
        shutil.copytree(rewrite(args[-2]), rewrite(args[-1]), dirs_exist_ok=True)
    sys.exit(0)

if command == "install":
    make_dirs = False
    mode = None
    paths = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "-d":
            make_dirs = True
            index += 1
        elif item in ("-o", "-g", "-m"):
            if item == "-m":
                mode = int(args[index + 1], 8)
            index += 2
        elif item.startswith("-"):
            index += 1
        else:
            paths.append(item)
            index += 1
    if make_dirs:
        for path in paths:
            Path(rewrite(path)).mkdir(parents=True, exist_ok=True)
    else:
        destination = Path(rewrite(paths[1]))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rewrite(paths[0]), destination)
        if mode is not None:
            destination.chmod(mode)
    sys.exit(0)

if command == "stat":
    if "%U:%G" in args:
        path = rewrite(args[-1])
        if path.endswith("/etc/jarvis"):
            print("root:jarvis")
        else:
            print("jarvis:jarvis")
    else:
        print("750")
    sys.exit(0)

if command == "python3" and args[:2] == ["-m", "venv"]:
    target = Path(args[2]) if len(args) > 2 else Path(".venv")
    bin_dir = target / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python_wrapper = bin_dir / "python"
    python_wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'RELEASE_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"\n'
        'export PYTHONPATH="$RELEASE_ROOT/src:${PYTHONPATH:-}"\n'
        f'exec "{real_python}" "{fake_script}" python_venv "$@"\n',
        encoding="utf-8",
    )
    pip_wrapper = bin_dir / "pip"
    pip_wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'exec "{real_python}" "{fake_script}" pip "$@"\n',
        encoding="utf-8",
    )
    python_wrapper.chmod(0o755)
    pip_wrapper.chmod(0o755)
    sys.exit(0)

if command == "python3":
    if args == ["--version"]:
        print("Python 3.13.5")
        sys.exit(0)
    if args in (
        ["-c", "import sys; assert sys.version_info[:2] == (3, 13)"],
        ["-c", "import ensurepip"],
    ):
        sys.exit(0)
    sys.exit(run_real(real_python, args, check=False).returncode)

if command == "python_venv":
    if "-" in args:
        source = sys.stdin.read()
        fail_sql = os.environ.get("FAIL_MIGRATION_SQL")
        if fail_sql:
            for release in sorted(root.glob("opt/jarvis.next-*")):
                target = release / "src/jarvis/database/migrations" / fail_sql
                if target.exists():
                    target.write_text("THIS SQL IS INTENTIONALLY INVALID;\n", encoding="utf-8")
                    sys.stderr.write("simulated SQL migration failure\n")
        if os.environ.get("FAIL_MIGRATION") == "1" and "MIGRATIONS_DIR" in source:
            sys.stderr.write("simulated migration failure\n")
            sys.exit(1)
        sys.exit(run_real(real_python, args, input=source, text=True, check=False).returncode)
    sys.exit(run_real(real_python, args, check=False).returncode)

if command == "pip":
    sys.exit(0)

if command == "fuser":
    if os.environ.get("FUSER_BUSY") == "1":
        print(args[-1])
        sys.exit(0)
    sys.exit(1)

if command == "id":
    if "-un" in args:
        print("jarvis")
    elif "-u" in args:
        print("1000")
    sys.exit(0)

if command == "uname":
    if "-m" in args:
        print("aarch64")
        sys.exit(0)
    sys.exit(run_real("uname", args, check=False).returncode)

if command == "chown":
    sys.exit(0)

if command == "tar":
    arguments = list(args)
    if "-C" in arguments:
        index = arguments.index("-C")
        if arguments[index + 1] == str(root):
            prefix = str(root).lstrip("/") + "/"
            arguments = [
                item[len(prefix) :] if item.startswith(prefix) else item
                for item in arguments
            ]
    sys.exit(run_real("tar", arguments, cwd=root, check=False).returncode)

if command == "rm":
    arguments = [rewrite(item) for item in args]
    if os.environ.get("FAIL_NEXT_CLEANUP") == "1":
        if any("opt/jarvis.next-" in item and ".upload" not in item for item in arguments):
            sys.exit(1)
    sys.exit(run_real("rm", arguments, check=False).returncode)

if command not in {"python3", "python_venv", "uname", "tar", "rm"}:
    sys.stderr.write(f"fake harness rejected unknown command: {command}\n")
    sys.exit(127)

sys.exit(run_real(command, args, check=False).returncode)
'''

_WRAPPER = "#!/usr/bin/env bash\nexec \"$REAL_PYTHON\" \"$FAKE_SCRIPT\" {command} \"$@\"\n"


def _write_fakebin(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    dispatcher = fake_bin / "fake"
    dispatcher.write_text(_FAKE_DISPATCHER, encoding="utf-8")
    dispatcher.chmod(0o755)
    for command in (
        "ssh",
        "sudo",
        "systemctl",
        "curl",
        "git",
        "rsync",
        "install",
        "stat",
        "python3",
        "fuser",
        "id",
        "uname",
        "chown",
        "tar",
        "rm",
    ):
        wrapper = fake_bin / command
        wrapper.write_text(_WRAPPER.format(command=command), encoding="utf-8")
        wrapper.chmod(0o755)
    return fake_bin


def _initialize_sandbox(tmp_path: Path, *, schema_version: int = 11) -> Path:
    sandbox = tmp_path / "pi"
    for directory in (
        sandbox / "etc/jarvis",
        sandbox / "etc/systemd/system",
        sandbox / "opt/jarvis/src/jarvis/database/migrations",
        sandbox / "var/lib/jarvis",
        sandbox / "var/backups/jarvis",
    ):
        directory.mkdir(parents=True, exist_ok=True)
    (sandbox / "etc/os-release").write_text(
        'ID=debian\nVERSION_ID="13"\n', encoding="utf-8"
    )
    db_path = sandbox / "var/lib/jarvis/jarvis.db"
    (sandbox / "etc/jarvis/jarvis.env").write_text(
        f"JARVIS_DB_PATH={db_path}\nJARVIS_PORT=8000\n", encoding="utf-8"
    )
    (sandbox / "etc/jarvis/config.toml").write_text("", encoding="utf-8")
    (sandbox / "etc/systemd/system/jarvis.service").write_text(
        "[Unit]\nDescription=fake\n", encoding="utf-8"
    )
    migrations = REPO_ROOT / "src/jarvis/database/migrations"
    for migration in migrations.glob("*.sql"):
        shutil.copy2(migration, sandbox / "opt/jarvis/src/jarvis/database/migrations")
    connection = sqlite3.connect(db_path)
    if schema_version == 4:
        for name in (
            "001_init.sql",
            "002_github.sql",
            "003_queue_lease.sql",
            "004_queue_indexes.sql",
        ):
            connection.executescript((migrations / name).read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version = 4")
    elif schema_version == 10:
        for name in (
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
        ):
            connection.executescript((migrations / name).read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version = 10")
    elif schema_version == 11:
        for name in (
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
        ):
            connection.executescript((migrations / name).read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version = 11")
    else:
        raise AssertionError(f"unsupported sandbox schema version: {schema_version}")
    connection.commit()
    connection.close()
    return sandbox


def _run_deploy(
    tmp_path: Path,
    *,
    discord_start: str,
    curl_fail_calls: int = 0,
    fuser_busy: bool = False,
    fail_migration: bool = False,
    fail_migration_sql: str | None = None,
    fail_next_cleanup: bool = False,
    schema_version: int = 11,
) -> tuple[subprocess.CompletedProcess[str], Path, dict[str, dict[str, bool]]]:
    fake_bin = _write_fakebin(tmp_path)
    sandbox = _initialize_sandbox(tmp_path, schema_version=schema_version)
    state_path = tmp_path / "systemctl-state.json"
    state_path.write_text(
        json.dumps(
            {
                "enabled": {"jarvis": True, "jarvis-discord": False},
                "active": {"jarvis": True, "jarvis-discord": False},
            }
        ),
        encoding="utf-8",
    )
    env = os.environ.copy()
    original_path = env.get("PATH", "")
    env.update(
        {
            "PI_HOST": "jarvis@10.0.0.23",
            "JARVIS_DEPLOY_CONFIRM": "DEPLOY",
            "JARVIS_DISCORD_START": discord_start,
            "SANDBOX": str(sandbox),
            "FAKE_BIN": str(fake_bin),
            "FAKE_SCRIPT": str(fake_bin / "fake"),
            "ORIGINAL_PATH": original_path,
            "REAL_PYTHON": os.sys.executable,
            "SYSTEMCTL_STATE": str(state_path),
            "SSH_LOG": str(tmp_path / "ssh.log"),
            "CURL_COUNT": str(tmp_path / "curl-count"),
            "CURL_FAIL_CALLS": str(curl_fail_calls),
            "FUSER_BUSY": "1" if fuser_busy else "0",
            "FAIL_MIGRATION": "1" if fail_migration else "0",
            "FAIL_MIGRATION_SQL": fail_migration_sql or "",
            "FAIL_NEXT_CLEANUP": "1" if fail_next_cleanup else "0",
            "JARVIS_GITHUB_ENABLED": "false",
            "JARVIS_GITHUB_WEBHOOK_ENABLED": "false",
            "JARVIS_GITHUB_WORKER_ENABLED": "false",
            "JARVIS_AI_ENABLED": "false",
            "GIT_BRANCH": "feature/m7-incident-analysis",
            "PATH": str(fake_bin) + ":" + original_path,
        }
    )
    result = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    return result, sandbox, state


@pytest.mark.parametrize("discord_start", ["false", "true"])
def test_deploy_executes_real_script_with_discord_policy(
    tmp_path: Path, discord_start: str
) -> None:
    result, sandbox, state = _run_deploy(tmp_path, discord_start=discord_start)
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "deployment complete" in combined
    assert "schema_version=13 integrity=ok schema_phase=13" in combined
    assert (
        sandbox / "opt/jarvis/src/jarvis/database/migrations/007_discord_hardening.sql"
    ).exists()
    assert (
        sandbox
        / "opt/jarvis/src/jarvis/database/migrations/011_notification_delivery_priority.sql"
    ).exists()
    assert (sandbox / "opt/jarvis/src/jarvis/database/migrations/013_ai_extension.sql").exists()
    assert state["enabled"]["jarvis"] is True
    assert state["active"]["jarvis"] is True
    if discord_start == "true":
        assert state["enabled"]["jarvis-discord"] is True
        assert state["active"]["jarvis-discord"] is True
    else:
        assert "discord_start=false: unit installed, disabled and not started" in combined
        assert state["enabled"]["jarvis-discord"] is False
        assert state["active"]["jarvis-discord"] is False
    assert (sandbox / "etc/systemd/system/jarvis-discord.service").exists()


def test_deploy_rolls_back_health_failure_with_migrations_001_to_011(tmp_path: Path) -> None:
    result, sandbox, state = _run_deploy(
        tmp_path, discord_start="true", curl_fail_calls=30
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "health/status checks failed" in combined
    assert "rollback_verified db_version=11 phase=11" in combined
    assert "rollback mismatch: migrations" not in combined
    assert state["active"]["jarvis"] is True
    assert not list(sandbox.glob("opt/jarvis.next-*"))
    assert not list(sandbox.glob("opt/jarvis.next-*.upload"))
    assert not list(sandbox.glob("opt/jarvis.prev-*"))


def test_deploy_rolls_back_migration_failure(tmp_path: Path) -> None:
    result, sandbox, state = _run_deploy(
        tmp_path, discord_start="false", fail_migration=True
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "simulated migration failure" in combined
    assert "rollback_verified db_version=11 phase=11" in combined
    assert state["active"]["jarvis"] is True
    assert not list(sandbox.glob("opt/jarvis.next-*"))
    assert not list(sandbox.glob("opt/jarvis.prev-*"))


def test_deploy_restores_services_when_failure_happens_before_backup(tmp_path: Path) -> None:
    result, sandbox, state = _run_deploy(
        tmp_path, discord_start="false", fuser_busy=True
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "process still has open handle" in combined
    assert "service_state_verified main=active discord=missing" in combined
    assert state["active"]["jarvis"] is True
    assert state["enabled"]["jarvis"] is True
    assert not list(sandbox.glob("var/backups/jarvis/*/predeploy.tar.gz"))
    assert not list(sandbox.glob("opt/jarvis.next-*"))


def test_deploy_rolls_back_real_sql_migration_failure_from_v4(tmp_path: Path) -> None:
    result, sandbox, _ = _run_deploy(
        tmp_path,
        discord_start="false",
        fail_migration_sql="005_incident_analysis.sql",
        schema_version=4,
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "simulated SQL migration failure" in combined
    assert "rollback_verified db_version=4 phase=4" in combined

    connection = sqlite3.connect(sandbox / "var/lib/jarvis/jarvis.db")
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 4
        phase = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_phase'"
        ).fetchone()[0]
        assert phase == "4"
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "github_incident_analyses" not in tables
        assert "notification_events" not in tables
    finally:
        connection.close()
    assert not list(sandbox.glob("opt/jarvis.next-*"))
    assert not list(sandbox.glob("opt/jarvis.prev-*"))


def test_cleanup_continues_after_next_release_removal_fails(tmp_path: Path) -> None:
    result, sandbox, _ = _run_deploy(
        tmp_path,
        discord_start="false",
        fail_migration=True,
        fail_next_cleanup=True,
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "simulated migration failure" in combined
    assert "cleanup failed:" in combined
    assert "rollback_verified db_version=11 phase=11" in combined
    assert not list(sandbox.glob("opt/jarvis.next-*.upload"))
    assert not list(sandbox.glob("opt/jarvis.prev-*"))
    remaining = [
        path
        for path in sandbox.glob("opt/jarvis.next-*")
        if ".upload" not in path.name
    ]
    assert remaining


def test_fake_harness_rejects_unknown_command(tmp_path: Path) -> None:
    fake_bin = _write_fakebin(tmp_path)
    wrapper = fake_bin / "touch"
    wrapper.write_text(_WRAPPER.format(command="touch"), encoding="utf-8")
    wrapper.chmod(0o755)
    sentinel = tmp_path / "sentinel"
    original_path = os.environ.get("PATH", "")
    env = os.environ.copy()
    env.update(
        {
            "SANDBOX": str(tmp_path / "pi"),
            "FAKE_BIN": str(fake_bin),
            "FAKE_SCRIPT": str(fake_bin / "fake"),
            "ORIGINAL_PATH": original_path,
            "REAL_PYTHON": os.sys.executable,
            "PATH": str(fake_bin) + ":" + original_path,
        }
    )

    result = subprocess.run(
        ["touch", str(sentinel)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 127
    assert "fake harness rejected unknown command: touch" in result.stderr
    assert not sentinel.exists()
