"""M8.2.3 local deployment safety preparation tests."""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import sqlite3
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SCRIPT = ROOT / "deploy" / "deploy.sh"
MIGRATIONS_4 = ["001_init.sql", "002_github.sql", "003_queue_lease.sql", "004_queue_indexes.sql"]


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | 0o111)


def _extract_preamble(tmp_path: Path) -> Path:
    lines = DEPLOY_SCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)
    end = next(
        index
        for index, line in enumerate(lines)
        if line.startswith("trap 'cleanup_on_error")
    )
    path = tmp_path / "preamble.sh"
    path.write_text("".join(lines[:end]), encoding="utf-8")
    return path


def _make_fakebin(tmp_path: Path) -> Path:
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _write_executable(
        fakebin / "ssh",
        """#!/usr/bin/env bash
set -euo pipefail
args=("$@")
if [[ "${args[0]:-}" == "-t" ]]; then args=("${args[@]:1}"); fi
if [[ ${#args[@]} -eq 0 ]]; then exit 64; fi
args=("${args[@]:1}")
rewrite() {
  if [[ $# -gt 0 ]]; then
    printf '%s' "$1"
  else
    cat
  fi | sed \
    -e "s#-C / #-C ${FAKE_ROOT} #g" \
    -e "s#/etc/systemd/system#${FAKE_ROOT}/etc/systemd/system#g" \
    -e "s#/etc/jarvis#${FAKE_ROOT}/etc/jarvis#g" \
    -e "s#/opt/jarvis#${FAKE_ROOT}/opt/jarvis#g" \
    -e "s#/var/lib/jarvis#${FAKE_ROOT}/var/lib/jarvis#g" \
    -e "s#/var/backups/jarvis#${FAKE_ROOT}/var/backups/jarvis#g"
}
rewritten=()
for arg in "${args[@]}"; do rewritten+=("$(rewrite "$arg")"); done
has_bash=0
for arg in "${rewritten[@]}"; do
  if [[ "$arg" == "bash" ]]; then has_bash=1; fi
done
if [[ "$has_bash" != "1" ]]; then
  exec "${rewritten[@]}"
fi
mkdir -p "${FAKE_ROOT}/state"
input_file="$(mktemp "${FAKE_ROOT}/state/ssh-input.XXXXXX")"
script_file="$(mktemp "${FAKE_ROOT}/state/ssh-script.XXXXXX")"
cat > "$input_file"
rewrite < "$input_file" > "$script_file"
start=0
for index in "${!rewritten[@]}"; do
  if [[ "${rewritten[$index]}" == "-s" ]]; then start=$((index + 1)); fi
done
exec bash -c "$(cat "$script_file")" bash "${rewritten[@]:start}"
""",
    )
    _write_executable(
        fakebin / "sudo",
        """#!/usr/bin/env bash
set -euo pipefail
while [[ $# -gt 0 ]]; do
  case "$1" in
    -u|-g|-H|-n) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
exec "$@"
""",
    )
    _write_executable(
        fakebin / "systemctl",
        """#!/usr/bin/env bash
set -u
state="${FAKE_ROOT}/state/systemd"
mkdir -p "$state"
printf '%s\\n' "$*" >> "${FAKE_ROOT}/state/systemctl.log"
unit="${!#}"
unit_file="${FAKE_ROOT}/etc/systemd/system/${unit}.service"
case "$1" in
  cat)
    [[ -f "$unit_file" ]]
    ;;
  daemon-reload)
    exit 0
    ;;
  stop)
    printf 'inactive\\n' > "$state/active.${unit}"
    rm -f "$state/failed.${unit}"
    ;;
  start)
    [[ -f "$unit_file" ]] || exit 5
    printf 'active\\n' > "$state/active.${unit}"
    rm -f "$state/failed.${unit}"
    ;;
  enable)
    [[ -f "$unit_file" ]] || exit 5
    printf 'enabled\n' > "$state/enabled.${unit}"
    if [[ ! -f "$state/active.${unit}" ]]; then
      printf 'inactive\n' > "$state/active.${unit}"
    fi
    ;;

  disable)
    rm -f "$state/enabled.${unit}"
    ;;
  reset-failed)
    rm -f "$state/failed.${unit}"
    ;;
  is-active)
    quiet=0
    if [[ "${2:-}" == "--quiet" ]]; then quiet=1; fi
    value=inactive
    if [[ -f "$state/active.${unit}" ]]; then value="$(cat "$state/active.${unit}")"; fi
    if [[ "$quiet" == "1" ]]; then
      [[ "$value" == "active" ]]
    else
      printf '%s\\n' "$value"
    fi
    ;;
  is-failed)
    quiet=0
    if [[ "${2:-}" == "--quiet" ]]; then quiet=1; fi
    value=no
    if [[ -f "$state/failed.${unit}" ]]; then value=yes; fi
    if [[ "$quiet" == "1" ]]; then
      [[ "$value" == "no" ]]
    else
      printf '%s\\n' "$value"
    fi
    ;;
  is-enabled)
    if [[ -f "$state/enabled.${unit}" ]]; then printf 'enabled\\n'; exit 0; fi
    printf 'disabled\\n'
    exit 1
    ;;
  *)
    exit 0
    ;;
esac
""",
    )
    _write_executable(fakebin / "curl", '#!/usr/bin/env bash\nprintf \'{"status":"ok"}\\n\'\n')
    return fakebin


def _make_remote_root(tmp_path: Path) -> Path:
    root = tmp_path / "remote"
    for rel in (
        "etc/jarvis",
        "etc/systemd/system",
        "var/lib/jarvis",
        "var/backups/jarvis/ts",
        "opt/jarvis/src/jarvis/database/migrations",
        "opt/jarvis/deploy",
        "state/systemd",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    return root


def _write_db(path: Path, version: int, phase: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(f"PRAGMA user_version={version}")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT OR REPLACE INTO app_meta(key, value) VALUES('schema_phase', ?)", (phase,)
        )
        connection.commit()
    finally:
        connection.close()


def _read_db(path: Path) -> tuple[str, str, str]:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        version = str(connection.execute("PRAGMA user_version").fetchone()[0])
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        phase = str(
            connection.execute(
                "SELECT value FROM app_meta WHERE key = 'schema_phase'"
            ).fetchone()[0]
        )
        return version, phase, integrity
    finally:
        connection.close()


def _write_backup(
    root: Path,
    *,
    discord_unit: bool,
    app_marker: str = "old",
    db_version: int = 4,
    phase: str = "4",
    migrations: list[str] | None = None,
) -> tuple[str, str, str]:
    if migrations is None:
        migrations = MIGRATIONS_4
    app = root / "opt" / "jarvis"
    migration_dir = app / "src" / "jarvis" / "database" / "migrations"
    for existing in migration_dir.glob("*.sql"):
        existing.unlink()
    (app / "marker").write_text(app_marker, encoding="utf-8")
    for name in migrations:
        (migration_dir / name).write_text("-- placeholder\n", encoding="utf-8")
    _write_db(root / "var" / "lib" / "jarvis" / "jarvis.db", db_version, phase)
    (root / "etc" / "jarvis" / "jarvis.env").write_text("JARVIS_PORT=8000\n", encoding="utf-8")
    (root / "etc" / "systemd" / "system" / "jarvis.service").write_text(
        "OLD MAIN\n", encoding="utf-8"
    )
    main_sha = hashlib.sha256(
        (root / "etc" / "systemd" / "system" / "jarvis.service").read_bytes()
    ).hexdigest()
    paths = [
        "opt/jarvis",
        "etc/jarvis",
        "var/lib/jarvis",
        "etc/systemd/system/jarvis.service",
    ]
    discord_sha = ""
    discord_path = root / "etc" / "systemd" / "system" / "jarvis-discord.service"
    if discord_unit:
        discord_path.write_text("OLD DISCORD\n", encoding="utf-8")
        paths.append("etc/systemd/system/jarvis-discord.service")
        discord_sha = hashlib.sha256(discord_path.read_bytes()).hexdigest()
    else:
        discord_path.unlink(missing_ok=True)
    backup_dir = root / "var" / "backups" / "jarvis" / "ts"
    archive = backup_dir / "predeploy.tar.gz"
    subprocess.check_call(["tar", "-C", str(root), "-czf", str(archive), *paths])
    checksum = backup_dir / "predeploy.tar.gz.sha256"
    checksum.write_text(
        subprocess.check_output(["sha256sum", str(archive)], text=True), encoding="utf-8"
    )
    backup_root = root / "var" / "backups" / "jarvis"
    shutil.copy2(
        root / "etc" / "systemd" / "system" / "jarvis.service",
        backup_root / "systemd-jarvis-ts.service.bak",
    )
    if discord_unit:
        shutil.copy2(
            discord_path, backup_root / "systemd-jarvis-discord-ts.service.bak"
        )
    else:
        (backup_root / "systemd-jarvis-discord-ts.service.bak").unlink(missing_ok=True)
    return main_sha, discord_sha, ",".join(migrations)


def _set_systemd_state(root: Path, unit: str, *, enabled: bool, active: bool) -> None:
    state = root / "state" / "systemd"
    marker = state / f"enabled.{unit}"
    if enabled:
        marker.write_text("enabled\n", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)
    (state / f"active.{unit}").write_text(
        "active\n" if active else "inactive\n", encoding="utf-8"
    )


def _systemd_value(root: Path, unit: str, kind: str) -> str:
    path = root / "state" / "systemd" / f"{kind}.{unit}"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def _run_cleanup(
    tmp_path: Path,
    root: Path,
    fakebin: Path,
    variables: dict[str, object],
) -> subprocess.CompletedProcess[str]:
    preamble = _extract_preamble(tmp_path)
    runner = tmp_path / "runner.sh"
    assignments = "\n".join(f"{key}={shlex.quote(str(value))}" for key, value in variables.items())
    runner.write_text(
        f"{preamble.read_text(encoding='utf-8')}\n{assignments}\ncleanup_on_error 999\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["FAKE_ROOT"] = str(root)
    env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    env["PI_HOST"] = "fake"
    shutil.copy2(
        Path(__file__).resolve().parents[1] / "deploy" / "rollback_remote.sh",
        tmp_path / "rollback_remote.sh",
    )
    assignments += f"ROLLBACK_HELPER={shlex.quote(str(tmp_path / 'rollback_remote.sh'))}\n"
    return subprocess.run(
        ["bash", str(runner)], env=env, capture_output=True, text=True, timeout=60
    )


def _cleanup_variables(
    *,
    main_sha: str,
    discord_sha: str,
    migrations: str,
    discord_existed: bool,
    discord_enabled: str | None = None,
    discord_active: str | None = None,
) -> dict[str, object]:
    if discord_enabled is None:
        discord_enabled = "disabled" if discord_existed else "missing"
    if discord_active is None:
        discord_active = "inactive" if discord_existed else "missing"
    return {
        "PI_HOST": "fake",
        "SERVICE": "jarvis",
        "DISCORD_SERVICE": "jarvis-discord",
        "APP_DIR": "/opt/jarvis",
        "DATA_DIR": "/var/lib/jarvis",
        "CONFIG_DIR": "/etc/jarvis",
        "BACKUP_ROOT": "/var/backups/jarvis",
        "BACKUP_DIR": "/var/backups/jarvis/ts",
        "BACKUP_CREATED": 1,
        "SERVICES_STOPPED": 1,
        "NEXT_RELEASE": "/opt/jarvis.next-ts",
        "PREV_RELEASE": "/opt/jarvis.prev-ts",
        "UPLOAD_DIR": "/opt/jarvis.next-ts.upload",
        "service_unit_backup": "/var/backups/jarvis/systemd-jarvis-ts.service.bak",
        "discord_unit_backup": "/var/backups/jarvis/systemd-jarvis-discord-ts.service.bak",
        "PRE_MAIN_UNIT_EXISTS": "yes",
        "PRE_MAIN_ENABLED": "enabled",
        "PRE_MAIN_ACTIVE": "active",
        "PRE_MAIN_UNIT_SHA": main_sha,
        "PRE_DISCORD_UNIT_EXISTS": "yes" if discord_existed else "no",
        "PRE_DISCORD_ENABLED": discord_enabled,
        "PRE_DISCORD_ACTIVE": discord_active,
        "PRE_DISCORD_UNIT_SHA": discord_sha,
        "PRE_DB_VERSION": "4",
        "PRE_DB_PHASE": "4",
        "PRE_DB_INTEGRITY": "ok",
        "PRE_MIGRATIONS": migrations,
        "STATE_INITIALIZED": 1,
        "STAGED": 0,
        "MIGRATION_STARTED": 1,
        "MIGRATION_COMPLETED": 1,
        "CODE_SWAP_STARTED": 1,
        "CODE_SWAPPED": 1,
        "UNITS_UPDATED": 1,
        "HEALTH_CHECKED": 1,
        "DISCORD_CONFIGURED": 0,
        "DEPLOYMENT_COMMITTED": 0,
        "DEPLOY_PHASE": "migration_started",
        "DISCORD_START": "false",
    }


def _simulate_deployed_state(root: Path, *, discord_unit: bool) -> None:
    app = root / "opt" / "jarvis"
    (app / "marker").write_text("new", encoding="utf-8")
    _write_db(root / "var" / "lib" / "jarvis" / "jarvis.db", 7, "7")
    for name in ("005_incident_analysis.sql", "006_notifications.sql", "007_discord_hardening.sql"):
        (app / "src" / "jarvis" / "database" / "migrations" / name).write_text(
            "-- placeholder\n", encoding="utf-8"
        )
    if discord_unit:
        (root / "etc" / "systemd" / "system" / "jarvis-discord.service").write_text(
            "NEW DISCORD\n", encoding="utf-8"
        )
    _set_systemd_state(root, "jarvis", enabled=True, active=True)
    _set_systemd_state(root, "jarvis-discord", enabled=True, active=True)


def test_deploy_script_requires_explicit_safe_discord_start() -> None:
    script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert ': "${JARVIS_DISCORD_START:=false}"' in script
    assert 'DISCORD_START" != "true"' in script
    assert 'DISCORD_START" != "false"' in script
    assert "systemctl enable \"$discord_service\"" in script
    assert "systemctl disable \"$discord_service\"" in script
    assert "systemctl start \"$discord_service\"" in script
    assert "systemctl enable --now \"$discord_service\"" not in script
    main_start = script.index('systemctl enable --now "$main_service"')
    main_health = script.index('systemctl is-active "$main_service"', main_start)
    health_ok = script.index("health/status checks failed after retries", main_health)
    discord_enable = script.index('systemctl enable "$discord_service"', health_ok)
    discord_disable = script.index('systemctl disable "$discord_service"', health_ok)
    discord_start = script.index('systemctl start "$discord_service"', discord_enable)
    assert script.index("Database(get_settings().db_path)") < discord_start
    assert script.find('systemctl enable "$discord_service"', main_start, health_ok) == -1
    assert main_start < main_health < health_ok < discord_enable < discord_start
    assert main_start < main_health < health_ok < discord_disable
    assert "JARVIS_DISCORD_START=false" in script
    assert "discord_start=false: unit installed, disabled and not started" in script
    assert 'mv "$app_dir" "$prev_release"' in script
    assert "rollback verification failed" in (
        ROOT / "deploy" / "rollback_remote.sh"
    ).read_text(encoding="utf-8")
    assert "service_state_verified" in (
        script + (ROOT / "deploy" / "rollback_remote.sh").read_text(encoding="utf-8")
    )


def test_deploy_script_rejects_invalid_discord_start(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy2(DEPLOY_SCRIPT, repo / "deploy" / "deploy.sh")
    fakebin = _make_fakebin(tmp_path)
    unused = tmp_path / "unused-remote"
    env = os.environ.copy()
    env.update(
        {
            "PI_HOST": "fake",
            "JARVIS_DEPLOY_CONFIRM": "DEPLOY",
            "JARVIS_DISCORD_START": "maybe",
            "FAKE_ROOT": str(unused),
            "PATH": f"{fakebin}{os.pathsep}{env['PATH']}",
        }
    )
    result = subprocess.run(
        ["bash", "deploy/deploy.sh"], cwd=repo, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "JARVIS_DISCORD_START must be exactly true or false" in result.stderr
    assert not (unused / "state").exists()


def test_discord_false_disables_and_survives_reboot(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    (root / "etc" / "systemd" / "system" / "jarvis.service").write_text("MAIN\n", encoding="utf-8")
    release = root / "opt" / "jarvis" / "deploy"
    (release / "jarvis-discord.service").write_text("DISCORD\n", encoding="utf-8")
    _set_systemd_state(root, "jarvis-discord", enabled=True, active=False)
    script = f"""set -euo pipefail
app="{root}/opt/jarvis"
install -m 0644 "$app/deploy/jarvis-discord.service" \
  "{root}/etc/systemd/system/jarvis-discord.service"
systemctl daemon-reload
systemctl enable --now jarvis
curl -fsS http://127.0.0.1:8000/health >/dev/null
curl -fsS http://127.0.0.1:8000/status >/dev/null
systemctl disable jarvis-discord
if systemctl is-enabled jarvis-discord >/dev/null 2>&1; then exit 1; fi
if systemctl is-active --quiet jarvis-discord; then exit 1; fi
"""
    env = os.environ.copy()
    env["FAKE_ROOT"] = str(root)
    env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    log = (root / "state" / "systemctl.log").read_text(encoding="utf-8")
    assert "disable jarvis-discord" in log
    assert "enable jarvis-discord" not in log
    assert "enable --now jarvis-discord" not in log
    assert "start jarvis-discord" not in log
    assert (root / "etc" / "systemd" / "system" / "jarvis-discord.service").exists()

    enabled = subprocess.run(
        [str(fakebin / "systemctl"), "is-enabled", "jarvis-discord"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert enabled.stdout.strip() == "disabled"

    for marker in (root / "state" / "systemd").glob("active.*"):
        marker.unlink()
    rebooted = subprocess.run(
        [str(fakebin / "systemctl"), "is-active", "jarvis-discord"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert rebooted.stdout.strip() == "inactive"
    quiet = subprocess.run(
        [str(fakebin / "systemctl"), "is-active", "--quiet", "jarvis-discord"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert quiet.returncode != 0


def test_discord_true_enables_and_starts_after_main_health(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    (root / "etc" / "systemd" / "system" / "jarvis.service").write_text("MAIN\n", encoding="utf-8")
    release = root / "opt" / "jarvis" / "deploy"
    (release / "jarvis-discord.service").write_text("DISCORD\n", encoding="utf-8")
    script = f"""set -euo pipefail
app="{root}/opt/jarvis"
install -m 0644 "$app/deploy/jarvis-discord.service" \
  "{root}/etc/systemd/system/jarvis-discord.service"
systemctl daemon-reload
systemctl enable --now jarvis
curl -fsS http://127.0.0.1:8000/health >/dev/null
curl -fsS http://127.0.0.1:8000/status >/dev/null
systemctl enable jarvis-discord
systemctl is-enabled jarvis-discord >/dev/null
systemctl start jarvis-discord
systemctl is-active jarvis-discord
"""
    env = os.environ.copy()
    env["FAKE_ROOT"] = str(root)
    env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    result = subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    log = (root / "state" / "systemctl.log").read_text(encoding="utf-8")
    assert script.index("curl -fsS") < script.index("systemctl enable jarvis-discord")
    assert script.index("systemctl enable jarvis-discord") < script.index(
        "systemctl start jarvis-discord"
    )
    assert "enable jarvis-discord" in log
    assert "start jarvis-discord" in log
    assert _systemd_value(root, "jarvis-discord", "enabled") == "enabled"
    assert _systemd_value(root, "jarvis-discord", "active") == "active"


def test_rollback_removes_discord_unit_when_it_did_not_exist(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    main_sha, _, migrations = _write_backup(root, discord_unit=False)
    _simulate_deployed_state(root, discord_unit=True)
    prev = root / "opt" / "jarvis.prev-ts"
    prev.mkdir()
    (prev / "marker").write_text("stale\n", encoding="utf-8")
    variables = _cleanup_variables(
        main_sha=main_sha,
        discord_sha="",
        migrations=migrations,
        discord_existed=False,
    )
    result = _run_cleanup(tmp_path, root, fakebin, variables)
    assert result.returncode == 0, result.stderr
    assert "rollback_verified" in result.stdout
    assert not (root / "etc" / "systemd" / "system" / "jarvis-discord.service").exists()
    assert (root / "opt" / "jarvis" / "marker").read_text(encoding="utf-8") == "old"
    assert _read_db(root / "var" / "lib" / "jarvis" / "jarvis.db") == ("4", "4", "ok")
    assert _systemd_value(root, "jarvis", "active") == "active"
    assert _systemd_value(root, "jarvis-discord", "active") == "inactive"
    assert not prev.exists()


def test_rollback_restores_existing_discord_unit_and_state(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    main_sha, discord_sha, migrations = _write_backup(root, discord_unit=True)
    _simulate_deployed_state(root, discord_unit=True)
    variables = _cleanup_variables(
        main_sha=main_sha,
        discord_sha=discord_sha,
        migrations=migrations,
        discord_existed=True,
    )
    result = _run_cleanup(tmp_path, root, fakebin, variables)
    assert result.returncode == 0, result.stderr
    assert "rollback_verified" in result.stdout
    unit = root / "etc" / "systemd" / "system" / "jarvis-discord.service"
    assert unit.read_text(encoding="utf-8") == "OLD DISCORD\n"
    assert _systemd_value(root, "jarvis-discord", "enabled") == ""
    assert _systemd_value(root, "jarvis-discord", "active") == "inactive"
    assert (root / "opt" / "jarvis" / "marker").read_text(encoding="utf-8") == "old"
    assert _read_db(root / "var" / "lib" / "jarvis" / "jarvis.db") == ("4", "4", "ok")


def test_rollback_restores_original_enabled_active_discord_state(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    main_sha, discord_sha, migrations = _write_backup(root, discord_unit=True)
    _simulate_deployed_state(root, discord_unit=True)
    _set_systemd_state(root, "jarvis-discord", enabled=False, active=False)
    variables = _cleanup_variables(
        main_sha=main_sha,
        discord_sha=discord_sha,
        migrations=migrations,
        discord_existed=True,
        discord_enabled="enabled",
        discord_active="active",
    )
    result = _run_cleanup(tmp_path, root, fakebin, variables)
    assert result.returncode == 0, result.stderr
    assert "rollback_verified" in result.stdout
    unit = root / "etc" / "systemd" / "system" / "jarvis-discord.service"
    assert unit.read_text(encoding="utf-8") == "OLD DISCORD\n"
    assert _systemd_value(root, "jarvis-discord", "enabled") == "enabled"
    assert _systemd_value(root, "jarvis-discord", "active") == "active"


def test_migration_failure_rolls_back_database_and_code(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    main_sha, _, migrations = _write_backup(root, discord_unit=False)
    _simulate_deployed_state(root, discord_unit=False)
    variables = _cleanup_variables(
        main_sha=main_sha,
        discord_sha="",
        migrations=migrations,
        discord_existed=False,
    )
    result = _run_cleanup(tmp_path, root, fakebin, variables)
    assert result.returncode == 0, result.stderr
    assert "rollback_verified db_version=4 phase=4" in result.stdout
    assert sorted(
        path.name
        for path in (root / "opt" / "jarvis" / "src" / "jarvis" / "database" / "migrations").glob(
            "*.sql"
        )
    ) == MIGRATIONS_4


def test_service_start_failure_rolls_back_and_verifies_both_services(tmp_path: Path) -> None:
    root = _make_remote_root(tmp_path)
    fakebin = _make_fakebin(tmp_path)
    main_sha, discord_sha, migrations = _write_backup(root, discord_unit=True)
    _simulate_deployed_state(root, discord_unit=True)
    (root / "state" / "systemd" / "failed.jarvis").write_text("failed\n", encoding="utf-8")
    variables = _cleanup_variables(
        main_sha=main_sha,
        discord_sha=discord_sha,
        migrations=migrations,
        discord_existed=True,
    )
    result = _run_cleanup(tmp_path, root, fakebin, variables)
    assert result.returncode == 0, result.stderr
    assert "rollback_verified" in result.stdout
    assert _systemd_value(root, "jarvis", "active") == "active"
    assert _systemd_value(root, "jarvis-discord", "active") == "inactive"
    assert not (root / "state" / "systemd" / "failed.jarvis").exists()
