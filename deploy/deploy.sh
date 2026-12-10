#!/usr/bin/env bash
set -euo pipefail

service_unit_backup=""
discord_unit_backup=""
BACKUP_DIR=""
BACKUP_CREATED=0
NEXT_RELEASE=""
PREV_RELEASE=""
DISCORD_START=false
SERVICES_STOPPED=0
PRE_MAIN_UNIT_EXISTS=no
PRE_MAIN_ENABLED=unknown
PRE_MAIN_ACTIVE=inactive
PRE_MAIN_UNIT_SHA=""
PRE_DISCORD_UNIT_EXISTS=no
PRE_DISCORD_ENABLED=missing
PRE_DISCORD_ACTIVE=missing
PRE_DISCORD_UNIT_SHA=""
PRE_DB_VERSION=unknown
PRE_DB_PHASE=unknown
PRE_DB_INTEGRITY=unknown
PRE_MIGRATIONS=""

capture_predeploy_state() {
  local raw
  raw="$(ssh "$PI_HOST" bash -s "$SERVICE" "$DISCORD_SERVICE" "$APP_DIR" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
main_service="$1"
discord_service="$2"
app_dir="$3"
data_dir="$4"
unit_path() { printf '/etc/systemd/system/%s.service' "$1"; }
unit_exists() {
  if [[ -f "$(unit_path "$1")" ]]; then printf 'yes\n'; else printf 'no\n'; fi
}
unit_enabled() {
  if [[ ! -f "$(unit_path "$1")" ]]; then
    printf 'missing\n'
    return
  fi
  local value
  value="$(systemctl is-enabled "$1" 2>/dev/null || true)"
  if [[ -n "$value" ]]; then printf '%s\n' "$value"; else printf 'disabled\n'; fi
}
unit_active() {
  if [[ ! -f "$(unit_path "$1")" ]]; then
    printf 'missing\n'
    return
  fi
  if systemctl is-active --quiet "$1" 2>/dev/null; then printf 'active\n'; else printf 'inactive\n'; fi
}
unit_sha() {
  local path
  path="$(unit_path "$1")"
  if [[ -f "$path" ]]; then sha256sum "$path" | awk '{print $1}'; else printf '\n'; fi
}
printf 'main_unit_exists=%s\n' "$(unit_exists "$main_service")"
printf 'main_enabled=%s\n' "$(unit_enabled "$main_service")"
printf 'main_active=%s\n' "$(unit_active "$main_service")"
printf 'main_unit_sha=%s\n' "$(unit_sha "$main_service")"
printf 'discord_unit_exists=%s\n' "$(unit_exists "$discord_service")"
printf 'discord_enabled=%s\n' "$(unit_enabled "$discord_service")"
printf 'discord_active=%s\n' "$(unit_active "$discord_service")"
printf 'discord_unit_sha=%s\n' "$(unit_sha "$discord_service")"
python3 - "$data_dir/jarvis.db" <<'PY'
import sqlite3
import sys

try:
    connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    row = connection.execute(
        "SELECT value FROM app_meta WHERE key = 'schema_phase'"
    ).fetchone()
    phase = row[0] if row else "unknown"
    connection.close()
except Exception:
    version = "unknown"
    phase = "unknown"
    integrity = "unknown"
print(f"db_version={version}")
print(f"db_phase={phase}")
print(f"db_integrity={integrity}")
PY
migrations=""
if [[ -d "$app_dir/src/jarvis/database/migrations" ]]; then
  migrations="$(for f in "$app_dir"/src/jarvis/database/migrations/*.sql; do
    [[ -f "$f" ]] && basename "$f"
  done | sort | paste -sd, -)"
fi
printf 'migrations=%s\n' "$migrations"
REMOTE
)"
  local key value
  while IFS='=' read -r key value; do
    case "$key" in
      main_unit_exists) PRE_MAIN_UNIT_EXISTS="$value" ;;
      main_enabled) PRE_MAIN_ENABLED="$value" ;;
      main_active) PRE_MAIN_ACTIVE="$value" ;;
      main_unit_sha) PRE_MAIN_UNIT_SHA="$value" ;;
      discord_unit_exists) PRE_DISCORD_UNIT_EXISTS="$value" ;;
      discord_enabled) PRE_DISCORD_ENABLED="$value" ;;
      discord_active) PRE_DISCORD_ACTIVE="$value" ;;
      discord_unit_sha) PRE_DISCORD_UNIT_SHA="$value" ;;
      db_version) PRE_DB_VERSION="$value" ;;
      db_phase) PRE_DB_PHASE="$value" ;;
      db_integrity) PRE_DB_INTEGRITY="$value" ;;
      migrations) PRE_MIGRATIONS="$value" ;;
    esac
  done <<< "$raw"
}

restore_services_only() {
  if [[ "$SERVICES_STOPPED" != "1" ]]; then
    return 0
  fi
  ssh -t "$PI_HOST" sudo bash -s "$SERVICE" "$DISCORD_SERVICE" \
    "$PRE_MAIN_UNIT_EXISTS" "$PRE_MAIN_ENABLED" "$PRE_MAIN_ACTIVE" \
    "$PRE_DISCORD_UNIT_EXISTS" "$PRE_DISCORD_ENABLED" "$PRE_DISCORD_ACTIVE" <<'REMOTE'
set -euo pipefail
main_service="$1"
discord_service="$2"
main_exists="$3"
main_enabled="$4"
main_active="$5"
discord_exists="$6"
discord_enabled="$7"
discord_active="$8"
unit_path() { printf '/etc/systemd/system/%s.service' "$1"; }
apply_state() {
  local unit="$1" enabled="$2" active="$3" path
  path="$(unit_path "$unit")"
  [[ -f "$path" ]] || return 0
  if [[ "$enabled" == "enabled" ]]; then
    systemctl enable "$unit" >/dev/null
  else
    systemctl disable "$unit" >/dev/null 2>&1 || true
  fi
  if [[ "$active" == "active" ]]; then
    systemctl start "$unit"
  fi
}
for service in "$main_service" "$discord_service"; do
  if systemctl cat "$service" >/dev/null 2>&1; then
    systemctl stop "$service"
    systemctl reset-failed "$service" >/dev/null 2>&1 || true
  fi
done
if [[ "$main_exists" != "yes" ]]; then
  echo "service restore failed: main unit was not present before deployment" >&2
  exit 1
fi
apply_state "$main_service" "$main_enabled" "$main_active"
apply_state "$discord_service" "$discord_enabled" "$discord_active"
for service in "$main_service" "$discord_service"; do
  if [[ "$service" == "$main_service" ]]; then
    expected_exists="$main_exists"
    expected_enabled="$main_enabled"
    expected_active="$main_active"
  else
    expected_exists="$discord_exists"
    expected_enabled="$discord_enabled"
    expected_active="$discord_active"
  fi
  if [[ "$expected_exists" == "no" ]]; then
    if [[ -e "$(unit_path "$service")" ]]; then
      echo "service restore failed: unexpected unit $service" >&2
      exit 1
    fi
    continue
  fi
  [[ -f "$(unit_path "$service")" ]] || { echo "service restore failed: $service unit missing" >&2; exit 1; }
  enabled="$(systemctl is-enabled "$service" 2>/dev/null || true)"
  [[ "$enabled" == "$expected_enabled" ]] || { echo "service restore failed: $service enabled=$enabled expected=$expected_enabled" >&2; exit 1; }
  if [[ "$expected_active" == "active" ]]; then
    systemctl is-active --quiet "$service" || { echo "service restore failed: $service is not active" >&2; exit 1; }
  else
    if systemctl is-active --quiet "$service"; then echo "service restore failed: $service is active" >&2; exit 1; fi
  fi
done
echo "service_state_verified main=$main_active discord=$discord_active"
REMOTE
}

rollback_and_verify() {
  if [[ "$BACKUP_CREATED" != "1" || -z "${BACKUP_DIR:-}" ]]; then
    echo "rollback failed: no verified backup available" >&2
    return 1
  fi
  ssh -t "$PI_HOST" sudo bash -s \
    "$BACKUP_DIR" "$SERVICE" "$DISCORD_SERVICE" \
    "$service_unit_backup" "$discord_unit_backup" \
    "$PRE_MAIN_UNIT_EXISTS" "$PRE_MAIN_ENABLED" "$PRE_MAIN_ACTIVE" "$PRE_MAIN_UNIT_SHA" \
    "$PRE_DISCORD_UNIT_EXISTS" "$PRE_DISCORD_ENABLED" "$PRE_DISCORD_ACTIVE" "$PRE_DISCORD_UNIT_SHA" \
    "$PRE_DB_VERSION" "$PRE_DB_PHASE" "$PRE_DB_INTEGRITY" "$PRE_MIGRATIONS" \
    "$APP_DIR" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
main_service="$2"
discord_service="$3"
main_unit_backup="$4"
discord_unit_backup="$5"
main_exists="$6"
main_enabled="$7"
main_active="$8"
main_sha="$9"
discord_exists="${10}"
discord_enabled="${11}"
discord_active="${12}"
discord_sha="${13}"
expected_version="${14}"
expected_phase="${15}"
expected_integrity="${16}"
expected_migrations="${17}"
app_dir="${18}"
data_dir="${19}"
unit_path() { printf '/etc/systemd/system/%s.service' "$1"; }
fail() { echo "rollback verification failed: $*" >&2; exit 1; }
stop_service() {
  if systemctl cat "$1" >/dev/null 2>&1; then
    systemctl stop "$1"
    systemctl reset-failed "$1" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "$1"; then fail "$1 still active before restore"; fi
  fi
}
stop_service "$main_service"
stop_service "$discord_service"
sha256sum -c "$backup_dir/predeploy.tar.gz.sha256"
rm -rf "$app_dir"
tar -C / -xzf "$backup_dir/predeploy.tar.gz"
if [[ "$main_exists" != "yes" || ! -f "$main_unit_backup" ]]; then
  fail "main unit backup missing"
fi
cp "$main_unit_backup" "$(unit_path "$main_service")"
chmod 0644 "$(unit_path "$main_service")"
if [[ -n "$main_sha" ]]; then
  printf '%s  %s\n' "$main_sha" "$(unit_path "$main_service")" | sha256sum -c -
fi
if [[ "$discord_exists" == "yes" ]]; then
  if [[ ! -f "$discord_unit_backup" ]]; then fail "Discord unit backup missing"; fi
  cp "$discord_unit_backup" "$(unit_path "$discord_service")"
  chmod 0644 "$(unit_path "$discord_service")"
  if [[ -n "$discord_sha" ]]; then
    printf '%s  %s\n' "$discord_sha" "$(unit_path "$discord_service")" | sha256sum -c -
  fi
else
  if [[ -e "$(unit_path "$discord_service")" ]]; then
    systemctl disable "$discord_service" >/dev/null 2>&1 || true
    rm -f "$(unit_path "$discord_service")"
  fi
  systemctl reset-failed "$discord_service" >/dev/null 2>&1 || true
fi
systemctl daemon-reload
python3 - "$data_dir/jarvis.db" "$expected_version" "$expected_phase" \
  "$expected_integrity" "$expected_migrations" "$app_dir" <<'PY'
import os
import sqlite3
import sys

path, version, phase, integrity, migrations, app_dir = sys.argv[1:7]
connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
actual_version = str(connection.execute("PRAGMA user_version").fetchone()[0])
actual_integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
row = connection.execute(
    "SELECT value FROM app_meta WHERE key = 'schema_phase'"
).fetchone()
actual_phase = str(row[0]) if row else "unknown"
connection.close()
migration_dir = os.path.join(app_dir, "src", "jarvis", "database", "migrations")
actual_migrations = sorted(
    name for name in os.listdir(migration_dir) if name.endswith(".sql")
)
expected_migrations = sorted(name for name in migrations.split(",") if name)
if actual_version != version:
    raise SystemExit(f"rollback mismatch: db version {actual_version} != {version}")
if actual_phase != phase:
    raise SystemExit(f"rollback mismatch: phase {actual_phase} != {phase}")
if actual_integrity != integrity:
    raise SystemExit(f"rollback mismatch: integrity {actual_integrity} != {integrity}")
if actual_migrations != expected_migrations:
    raise SystemExit(
        f"rollback mismatch: migrations {actual_migrations} != {expected_migrations}"
    )
PY
apply_state() {
  local unit="$1" enabled="$2" active="$3" path
  path="$(unit_path "$unit")"
  [[ -f "$path" ]] || return 0
  if [[ "$enabled" == "enabled" ]]; then
    systemctl enable "$unit" >/dev/null
  else
    systemctl disable "$unit" >/dev/null 2>&1 || true
  fi
  if [[ "$active" == "active" ]]; then
    systemctl start "$unit"
  fi
}
apply_state "$main_service" "$main_enabled" "$main_active"
apply_state "$discord_service" "$discord_enabled" "$discord_active"
verify_state() {
  local unit="$1" expected_exists="$2" expected_enabled="$3" expected_active="$4" expected_sha="$5"
  local path enabled
  path="$(unit_path "$unit")"
  if [[ "$expected_exists" != "yes" ]]; then
    [[ ! -e "$path" ]] || fail "$unit unit still present"
    if systemctl cat "$unit" >/dev/null 2>&1; then fail "$unit still known to systemd"; fi
    return
  fi
  [[ -f "$path" ]] || fail "$unit unit missing"
  enabled="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
  [[ "$enabled" == "$expected_enabled" ]] || fail "$unit enabled=$enabled expected=$expected_enabled"
  if [[ "$expected_active" == "active" ]]; then
    systemctl is-active --quiet "$unit" || fail "$unit is not active"
  else
    if systemctl is-active --quiet "$unit"; then fail "$unit is active"; fi
  fi
  if [[ -n "$expected_sha" ]]; then
    printf '%s  %s\n' "$expected_sha" "$path" | sha256sum -c -
  fi
}
verify_state "$main_service" "$main_exists" "$main_enabled" "$main_active" "$main_sha"
verify_state "$discord_service" "$discord_exists" "$discord_enabled" "$discord_active" "$discord_sha"
if [[ "$main_active" == "active" ]]; then
  set -a
  . /etc/jarvis/jarvis.env
  set +a
  for _ in {1..30}; do
    if curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null && \
       curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null; then
      break
    fi
    sleep 1
  done
  curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null
  curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null
fi
echo "rollback_verified db_version=$expected_version phase=$expected_phase main=$main_active discord=$discord_active"
REMOTE
}

cleanup_on_error() {
  local line="${1:-unknown}"
  local cleanup_failed=0
  trap - ERR
  echo "deployment failed at line $line; rolling back from $BACKUP_DIR" >&2
  if [[ "$BACKUP_CREATED" -eq 1 ]]; then
    rollback_and_verify || { echo "rollback verification failed; services left in a verified stopped or partial state" >&2; cleanup_failed=1; }
  else
    restore_services_only || { echo "service state restoration failed" >&2; cleanup_failed=1; }
  fi
  if [[ -n "${PI_HOST:-}" && -n "${NEXT_RELEASE:-}" ]]; then
    if ssh -t "$PI_HOST" sudo test -e "$NEXT_RELEASE"; then
      ssh -t "$PI_HOST" sudo rm -rf "$NEXT_RELEASE" || true
      if ssh -t "$PI_HOST" sudo test -e "$NEXT_RELEASE"; then
        echo "cleanup failed: $NEXT_RELEASE still present" >&2
        cleanup_failed=1
      fi
    fi
  fi
  if [[ -n "${UPLOAD_DIR:-}" && -n "${PI_HOST:-}" ]]; then
    if ssh -t "$PI_HOST" sudo test -e "$UPLOAD_DIR"; then
      ssh -t "$PI_HOST" sudo rm -rf "$UPLOAD_DIR" || true
      if ssh -t "$PI_HOST" sudo test -e "$UPLOAD_DIR"; then
        echo "cleanup failed: $UPLOAD_DIR still present" >&2
        cleanup_failed=1
      fi
    fi
  fi
  if [[ "$BACKUP_CREATED" -eq 1 && -n "${PREV_RELEASE:-}" && -n "${PI_HOST:-}" ]]; then
    if ssh -t "$PI_HOST" sudo test -e "$PREV_RELEASE"; then
      ssh -t "$PI_HOST" sudo rm -rf "$PREV_RELEASE" || true
      if ssh -t "$PI_HOST" sudo test -e "$PREV_RELEASE"; then
        echo "cleanup failed: $PREV_RELEASE still present" >&2
        cleanup_failed=1
      fi
    fi
  fi
  if [[ "$cleanup_failed" -ne 0 ]]; then
    return 1
  fi
}

trap 'cleanup_on_error $LINENO' ERR

: "${PI_HOST:?Set PI_HOST to the Raspberry Pi SSH host}"
: "${JARVIS_DEPLOY_CONFIRM:?Set JARVIS_DEPLOY_CONFIRM=DEPLOY to confirm deployment}"
: "${JARVIS_DISCORD_START:=false}"
DISCORD_START="$JARVIS_DISCORD_START"

if [[ "$JARVIS_DEPLOY_CONFIRM" != "DEPLOY" ]]; then
  echo "refusing deployment: JARVIS_DEPLOY_CONFIRM must be exactly DEPLOY" >&2
  exit 1
fi
if [[ "$DISCORD_START" != "true" && "$DISCORD_START" != "false" ]]; then
  echo "refusing deployment: JARVIS_DISCORD_START must be exactly true or false" >&2
  exit 1
fi

branch="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$branch" == "master" || "$branch" == "main" ]]; then
  echo "refusing deployment from branch $branch" >&2
  exit 1
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "refusing deployment from a dirty working tree" >&2
  exit 1
fi

echo "Deploy target (local): branch=$branch commit=$(git rev-parse --short HEAD) discord_start=$DISCORD_START"
echo "Operator: you will be prompted for sudo password on the Pi when required (interactive terminal). Never enter passwords into files/logs."
echo "Authenticating sudo on Pi (one prompt now if needed)..."
if ! ssh -t "$PI_HOST" "sudo -v"; then
  echo "ERROR: sudo authentication failed on $PI_HOST. Aborting (no changes made beyond possible prior state). Fix sudo access/password, then retry." >&2
  exit 1
fi
echo "Sudo authenticated."

APP_DIR=/opt/jarvis
DATA_DIR=/var/lib/jarvis
CONFIG_DIR=/etc/jarvis
BACKUP_ROOT=/var/backups/jarvis
SERVICE=jarvis
DISCORD_SERVICE=jarvis-discord
BACKUP_NAME="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$BACKUP_NAME"
service_unit_backup="/var/backups/jarvis/systemd-${SERVICE}-${BACKUP_NAME}.service.bak"
discord_unit_backup="/var/backups/jarvis/systemd-${DISCORD_SERVICE}-${BACKUP_NAME}.service.bak"
NEXT_RELEASE="${APP_DIR}.next-${BACKUP_NAME}"
PREV_RELEASE="${APP_DIR}.prev-${BACKUP_NAME}"

capture_predeploy_state

ssh "$PI_HOST" bash -s <<'REMOTE'
set -euo pipefail
. /etc/os-release
[[ "$VERSION_ID" == "13" ]]
arch="$(uname -m)"
[[ "$arch" == "aarch64" || "$arch" == "arm64" ]]
python3 -c 'import sys; assert sys.version_info[:2] == (3, 13)'
python3 -c 'import ensurepip'
id jarvis >/dev/null
for tool in rsync tar curl; do
  command -v "$tool" >/dev/null
done
REMOTE

ssh -t "$PI_HOST" sudo install -d -o jarvis -g jarvis -m 0750 "$APP_DIR" "$DATA_DIR"
ssh -t "$PI_HOST" sudo install -d -o root -g jarvis -m 0750 "$CONFIG_DIR"
ssh -t "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_ROOT"
ssh -t "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_DIR"
ssh "$PI_HOST" sudo -u jarvis test -r "$CONFIG_DIR/jarvis.env"
ssh "$PI_HOST" sudo -u jarvis test -r "$CONFIG_DIR/config.toml"

ssh "$PI_HOST" bash -s "$APP_DIR" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
data_dir="$2"
if [[ -e "$app_dir" ]]; then
  owner="$(stat -c '%U:%G' "$app_dir")"
  mode="$(stat -c '%a' "$app_dir")"
  if [[ "$owner" != "jarvis:jarvis" ]]; then
    echo "expected $app_dir owned by jarvis:jarvis, found $owner" >&2
    exit 1
  fi
  if [[ "$mode" != "750" && "$mode" != "755" ]]; then
    echo "expected $app_dir mode 750 or 755, found $mode" >&2
    exit 1
  fi
fi
owner="$(stat -c '%U:%G' "$data_dir")"
mode="$(stat -c '%a' "$data_dir")"
if [[ "$owner" != "jarvis:jarvis" ]]; then
  echo "expected $data_dir owned by jarvis:jarvis, found $owner" >&2
  exit 1
fi
if [[ "$mode" != "750" && "$mode" != "755" ]]; then
  echo "expected $data_dir mode 750 or 755, found $mode" >&2
  exit 1
fi
REMOTE

ssh -t "$PI_HOST" "sudo systemctl stop '$SERVICE' >/dev/null 2>&1 || true; sudo systemctl stop '$DISCORD_SERVICE' >/dev/null 2>&1 || true"
SERVICES_STOPPED=1
ssh "$PI_HOST" bash -s "$SERVICE" "$DISCORD_SERVICE" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
main_service="$1"
discord_service="$2"
data_dir="$3"
if ! systemctl cat "$main_service" >/dev/null 2>&1; then
  echo "deploy aborted: main service unit '$main_service' is missing" >&2
  exit 1
fi
for service in "$main_service" "$discord_service"; do
  if ! systemctl cat "$service" >/dev/null 2>&1; then
    continue
  fi
  if systemctl is-active --quiet "$service" 2>/dev/null; then
    echo "deploy aborted: service '$service' is still active after stop request" >&2
    exit 1
  fi
  if systemctl is-failed --quiet "$service" 2>/dev/null; then
    echo "deploy aborted: service '$service' is in failed state; inspect logs before retrying" >&2
    exit 1
  fi
done
for f in "$data_dir/jarvis.db" "$data_dir/jarvis.db-wal" "$data_dir/jarvis.db-shm"; do
  if [[ -e "$f" ]]; then
    if command -v fuser >/dev/null 2>&1; then
      if fuser "$f" >/dev/null 2>&1; then
        echo "deploy aborted: process still has open handle on $f" >&2
        fuser -v "$f" >&2 || true
        exit 1
      fi
    fi
  fi
done
REMOTE

# Create backup of current state (includes opt/jarvis tree including .venv for consistent rollback)
ssh -t "$PI_HOST" sudo bash -s "$BACKUP_DIR" "$SERVICE" "$DISCORD_SERVICE" "$service_unit_backup" "$discord_unit_backup" "$APP_DIR" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
main_service="$2"
discord_service="$3"
main_unit_backup="$4"
discord_unit_backup="$5"
app_dir="$6"
paths=()
if [[ -e "$app_dir" ]]; then
  paths+=("${app_dir#/}")
fi
for path in etc/jarvis var/lib/jarvis etc/systemd/system/"$main_service".service etc/systemd/system/"$discord_service".service; do
  if [[ -e "/$path" ]]; then
    paths+=("$path")
  fi
done
if (( ${#paths[@]} == 0 )); then
  echo "nothing to back up" >&2
  exit 1
fi
tar -C / -czf "$backup_dir/predeploy.tar.gz" "${paths[@]}"
chmod 0600 "$backup_dir/predeploy.tar.gz"
sha256sum "$backup_dir/predeploy.tar.gz" > "$backup_dir/predeploy.tar.gz.sha256"
chmod 0600 "$backup_dir/predeploy.tar.gz.sha256"
sha256sum -c "$backup_dir/predeploy.tar.gz.sha256"
if [[ -f "/etc/systemd/system/$main_service.service" ]]; then
  cp "/etc/systemd/system/$main_service.service" "$main_unit_backup"
  chmod 0600 "$main_unit_backup"
fi
if [[ -f "/etc/systemd/system/$discord_service.service" ]]; then
  cp "/etc/systemd/system/$discord_service.service" "$discord_unit_backup"
  chmod 0600 "$discord_unit_backup"
fi
REMOTE
BACKUP_CREATED=1

# Stage new release (upload unprivileged to temp, then promote with sudo)
UPLOAD_DIR="${NEXT_RELEASE}.upload"
ssh -t "$PI_HOST" "sudo rm -rf '$NEXT_RELEASE' '$UPLOAD_DIR'; sudo mkdir -p '$UPLOAD_DIR'; sudo chown jarvis:jarvis '$UPLOAD_DIR'"

rsync -av --checksum \
  --exclude '.git' \
  --exclude '.venv' \
  --exclude '.venv*' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.pytest_cache' \
  --exclude '.ruff_cache' \
  --exclude 'data' \
  --exclude '*.db' \
  --exclude '*.db-wal' \
  --exclude '*.db-shm' \
  --exclude '.env' \
  --exclude 'config/config.toml' \
  --exclude '*.pem' \
  --exclude '*.key' \
  ./ "${PI_HOST}:${UPLOAD_DIR}/"

ssh -t "$PI_HOST" "sudo install -d -o jarvis -g jarvis -m 0750 '$NEXT_RELEASE'; sudo rsync -a '$UPLOAD_DIR/' '$NEXT_RELEASE/'; sudo rm -rf '$UPLOAD_DIR'; sudo chown -R jarvis:jarvis '$NEXT_RELEASE'"

ssh "$PI_HOST" sudo -u jarvis bash -s "$NEXT_RELEASE" <<'REMOTE'
set -euo pipefail
app_dir="$1"
cd "$app_dir"
python3 -m venv .venv
.venv/bin/pip install --no-cache-dir --prefer-binary -r requirements.lock.txt
.venv/bin/pip install --no-deps .
.venv/bin/python -c 'import jarvis.main'
REMOTE

# Migrate DB using new release code/venv (DB may be migrated here)
ssh "$PI_HOST" sudo -u jarvis bash -s "$NEXT_RELEASE" "$CONFIG_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
config_dir="$2"
set -a
. "$config_dir/jarvis.env"
set +a
cd "$app_dir"
.venv/bin/python - <<'PY'
from jarvis.core.config import get_settings
from jarvis.database.database import MIGRATIONS_DIR, Database
from jarvis.database.migrator import current_version

database = Database(get_settings().db_path)
database.initialize()
connection = database.connect()
version = current_version(connection)
integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
phase_row = connection.execute(
    "SELECT value FROM app_meta WHERE key = 'schema_phase'"
).fetchone()
phase = None if phase_row is None else str(phase_row[0])
migrations = {path.name for path in MIGRATIONS_DIR.glob("*.sql")}
expected = {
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
}
assert version == 10, f"unexpected schema version: {version}"
assert integrity == "ok", f"integrity check failed: {integrity}"
assert phase == "10", f"unexpected schema phase: {phase}"
assert expected <= migrations, f"missing migrations: {sorted(expected - migrations)}"
print(f"schema_version={version} integrity={integrity} schema_phase={phase}")
connection.close()
PY
REMOTE

# Atomically swap: move current aside, move next into place
ssh -t "$PI_HOST" sudo bash -s "$APP_DIR" "$PREV_RELEASE" "$NEXT_RELEASE" <<'REMOTE'
set -euo pipefail
app_dir="$1"
prev="$2"
next="$3"
if [[ -e "$app_dir" ]]; then
  if [[ -e "$prev" ]]; then
    rm -rf "$prev"
  fi
  mv "$app_dir" "$prev"
fi
mv "$next" "$app_dir"
chown -R jarvis:jarvis "$app_dir"
REMOTE

ssh -t "$PI_HOST" sudo bash -s "$APP_DIR" "$SERVICE" "$DISCORD_SERVICE" <<'REMOTE'
set -euo pipefail
app_dir="$1"
main_service="$2"
discord_service="$3"
install -m 0644 "$app_dir/deploy/jarvis.service" "/etc/systemd/system/${main_service}.service"
if [[ ! -f "$app_dir/deploy/jarvis-discord.service" ]]; then
  echo "deploy aborted: Discord unit template is missing from the release" >&2
  exit 1
fi
install -m 0644 "$app_dir/deploy/jarvis-discord.service" "/etc/systemd/system/${discord_service}.service"
systemctl daemon-reload
systemctl enable --now "$main_service"
REMOTE

ssh "$PI_HOST" sudo -u jarvis bash -s "$CONFIG_DIR" "$SERVICE" "$DISCORD_SERVICE" "$DISCORD_START" <<'REMOTE'
set -euo pipefail
config_dir="$1"
main_service="$2"
discord_service="$3"
discord_start="$4"
for _ in {1..30}; do
  if systemctl is-active --quiet "$main_service"; then
    break
  fi
  sleep 1
done
systemctl is-active "$main_service"
if ! systemctl cat "$discord_service" >/dev/null 2>&1; then
  echo "deploy aborted: Discord unit is not installed" >&2
  exit 1
fi
set -a
. "$config_dir/jarvis.env"
set +a
for _ in {1..30}; do
  if curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null && curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null; then
    curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health"
    curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status"
    break
  fi
  sleep 1
done
if ! curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null || \
   ! curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null; then
  echo "health/status checks failed after retries on http://127.0.0.1:${JARVIS_PORT:-8000}" >&2
  exit 1
fi
if [[ "$discord_start" == "true" ]]; then
  systemctl enable "$discord_service"
  systemctl is-enabled "$discord_service" >/dev/null
  systemctl start "$discord_service"
  for _ in {1..30}; do
    if systemctl is-active --quiet "$discord_service"; then
      break
    fi
    sleep 1
  done
  systemctl is-active "$discord_service"
else
  systemctl disable "$discord_service" >/dev/null 2>&1
  if systemctl is-enabled "$discord_service" >/dev/null 2>&1; then
    echo "deploy aborted: Discord service is enabled while JARVIS_DISCORD_START=false" >&2
    exit 1
  fi
  if systemctl is-active --quiet "$discord_service"; then
    echo "deploy aborted: Discord service is running while JARVIS_DISCORD_START=false" >&2
    exit 1
  fi
  echo "discord_start=false: unit installed, disabled and not started"
fi
REMOTE

echo "deployment complete; backup: $BACKUP_DIR"
echo "service unit backup (if any existed): $service_unit_backup"
echo "previous release dir on Pi: $PREV_RELEASE (for rollback reference)"
