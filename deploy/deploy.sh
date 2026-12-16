#!/usr/bin/env bash
set -euo pipefail

PI_HOST="${PI_HOST:?set PI_HOST, for example jarvis@jarvis}"
DEPLOY_BRANCH="feature/m7-incident-analysis"
SERVICE="jarvis"
DISCORD_SERVICE=jarvis-discord
APP_DIR="/opt/jarvis"
DATA_DIR="/var/lib/jarvis"
CONFIG_DIR="/etc/jarvis"
UNIT_DIR="/etc/systemd/system"
BACKUP_ROOT="/var/backups/jarvis"
BACKUP_NAME="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$BACKUP_NAME"
NEXT_RELEASE="/opt/jarvis.next-${BACKUP_NAME}"
PREV_RELEASE="/opt/jarvis.prev-${BACKUP_NAME}"
UPLOAD_DIR="${NEXT_RELEASE}.upload"
service_unit_backup="/var/backups/jarvis/systemd-${SERVICE}-${BACKUP_NAME}.service.bak"
discord_unit_backup="/var/backups/jarvis/systemd-${DISCORD_SERVICE}-${BACKUP_NAME}.service.bak"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLLBACK_HELPER="$SCRIPT_DIR/rollback_remote.sh"

DISCORD_START="${JARVIS_DISCORD_START:-false}"
export JARVIS_GITHUB_ENABLED="${JARVIS_GITHUB_ENABLED:-true}"
export JARVIS_GITHUB_WEBHOOK_ENABLED="${JARVIS_GITHUB_WEBHOOK_ENABLED:-true}"
export JARVIS_GITHUB_WORKER_ENABLED="${JARVIS_GITHUB_WORKER_ENABLED:-false}"
export JARVIS_AI_ENABLED="${JARVIS_AI_ENABLED:-false}"

STATE_INITIALIZED=0
SERVICES_STOPPED=0
BACKUP_CREATED=0
STAGED=0
MIGRATION_STARTED=0
MIGRATION_COMPLETED=0
CODE_SWAP_STARTED=0
CODE_SWAPPED=0
UNITS_UPDATED=0
HEALTH_CHECKED=0
DISCORD_CONFIGURED=0
DEPLOYMENT_COMMITTED=0
DEPLOY_PHASE="init"

PRE_MAIN_UNIT_EXISTS="no"
PRE_MAIN_ENABLED="unknown"
PRE_MAIN_ACTIVE="unknown"
PRE_MAIN_UNIT_SHA=""
PRE_DISCORD_UNIT_EXISTS="no"
PRE_DISCORD_ENABLED="unknown"
PRE_DISCORD_ACTIVE="unknown"
PRE_DISCORD_UNIT_SHA=""
PRE_DB_VERSION="unknown"
PRE_DB_PHASE="unknown"
PRE_DB_INTEGRITY="unknown"
PRE_MIGRATIONS=""

unit_path() {
  printf '%s/%s.service' "$UNIT_DIR" "$1"
}

require_tools() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || {
      echo "deploy aborted: required tool not found: $tool" >&2
      exit 1
    }
  done
}

capture_predeploy_state() {
  local output
  output="$(
    ssh "$PI_HOST" bash -s "$SERVICE" "$DISCORD_SERVICE" "$UNIT_DIR" \
      "$APP_DIR" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
main_service="$1"
discord_service="$2"
unit_dir="$3"
app_dir="$4"
data_dir="$5"
main_unit="$unit_dir/$main_service.service"
discord_unit="$unit_dir/$discord_service.service"
main_exists="no"
discord_exists="no"
main_enabled="missing"
main_active="missing"
discord_enabled="missing"
discord_active="missing"
main_sha=""
discord_sha=""
if [[ -f "$main_unit" ]]; then
  main_exists="yes"
  main_enabled="$(systemctl is-enabled "$main_service" 2>/dev/null || true)"
  main_active="$(systemctl is-active "$main_service" 2>/dev/null || true)"
  main_sha="$(sha256sum "$main_unit" | awk '{print $1}')"
fi
if [[ -f "$discord_unit" ]]; then
  discord_exists="yes"
  discord_enabled="$(systemctl is-enabled "$discord_service" 2>/dev/null || true)"
  discord_active="$(systemctl is-active "$discord_service" 2>/dev/null || true)"
  discord_sha="$(sha256sum "$discord_unit" | awk '{print $1}')"
fi
db_version="$(python3 - "$data_dir/jarvis.db" <<'PY' 2>/dev/null || echo unknown
import sqlite3, sys
connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print(connection.execute("PRAGMA user_version").fetchone()[0])
PY
)"
db_phase="$(python3 - "$data_dir/jarvis.db" <<'PY' 2>/dev/null || echo unknown
import sqlite3, sys
connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
row = connection.execute("SELECT value FROM app_meta WHERE key = 'schema_phase'").fetchone()
print(row[0] if row else "unknown")
PY
)"
db_integrity="$(python3 - "$data_dir/jarvis.db" <<'PY' 2>/dev/null || echo unknown
import sqlite3, sys
connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print(connection.execute("PRAGMA integrity_check").fetchone()[0])
PY
)"
migration_files="$(find "$app_dir/src/jarvis/database/migrations" -maxdepth 1 -name '*.sql' -printf '%f\n' 2>/dev/null | sort | paste -sd, - || true)"
printf 'PRE_MAIN_UNIT_EXISTS=%s\n' "$main_exists"
printf 'PRE_MAIN_ENABLED=%s\n' "$main_enabled"
printf 'PRE_MAIN_ACTIVE=%s\n' "$main_active"
printf 'PRE_MAIN_UNIT_SHA=%s\n' "$main_sha"
printf 'PRE_DISCORD_UNIT_EXISTS=%s\n' "$discord_exists"
printf 'PRE_DISCORD_ENABLED=%s\n' "$discord_enabled"
printf 'PRE_DISCORD_ACTIVE=%s\n' "$discord_active"
printf 'PRE_DISCORD_UNIT_SHA=%s\n' "$discord_sha"
printf 'PRE_DB_VERSION=%s\n' "$db_version"
printf 'PRE_DB_PHASE=%s\n' "$db_phase"
printf 'PRE_DB_INTEGRITY=%s\n' "$db_integrity"
printf 'PRE_MIGRATIONS=%s\n' "$migration_files"
REMOTE
  )"

  while IFS='=' read -r key value; do
    case "$key" in
      PRE_MAIN_UNIT_EXISTS) PRE_MAIN_UNIT_EXISTS="$value" ;;
      PRE_MAIN_ENABLED) PRE_MAIN_ENABLED="$value" ;;
      PRE_MAIN_ACTIVE) PRE_MAIN_ACTIVE="$value" ;;
      PRE_MAIN_UNIT_SHA) PRE_MAIN_UNIT_SHA="$value" ;;
      PRE_DISCORD_UNIT_EXISTS) PRE_DISCORD_UNIT_EXISTS="$value" ;;
      PRE_DISCORD_ENABLED) PRE_DISCORD_ENABLED="$value" ;;
      PRE_DISCORD_ACTIVE) PRE_DISCORD_ACTIVE="$value" ;;
      PRE_DISCORD_UNIT_SHA) PRE_DISCORD_UNIT_SHA="$value" ;;
      PRE_DB_VERSION) PRE_DB_VERSION="$value" ;;
      PRE_DB_PHASE) PRE_DB_PHASE="$value" ;;
      PRE_DB_INTEGRITY) PRE_DB_INTEGRITY="$value" ;;
      PRE_MIGRATIONS) PRE_MIGRATIONS="$value" ;;
    esac
  done <<< "$output"

  [[ "$PRE_MAIN_UNIT_EXISTS" == "yes" ]] || {
    echo "deploy aborted: previous main unit was not found" >&2
    exit 1
  }
  [[ -n "$PRE_MAIN_UNIT_SHA" ]] || {
    echo "deploy aborted: previous main unit checksum was not captured" >&2
    exit 1
  }
  [[ "$PRE_DB_INTEGRITY" == "ok" ]] || {
    echo "deploy aborted: pre-deploy DB integrity is not ok: $PRE_DB_INTEGRITY" >&2
    exit 1
  }
  [[ "$PRE_DB_VERSION" =~ ^[0-9]+$ ]] || {
    echo "deploy aborted: pre-deploy DB version is invalid: $PRE_DB_VERSION" >&2
    exit 1
  }
  [[ "$PRE_DB_PHASE" != "unknown" ]] || {
    echo "deploy aborted: pre-deploy schema phase is unknown" >&2
    exit 1
  }
}

normalize_rollback_state() {
  if [[ "$STATE_INITIALIZED" != "1" ]]; then
    PRE_MAIN_UNIT_EXISTS="yes"
    PRE_MAIN_ENABLED="enabled"
    PRE_MAIN_ACTIVE="active"
    PRE_MAIN_UNIT_SHA=""
    PRE_DISCORD_UNIT_EXISTS="no"
    PRE_DISCORD_ENABLED="missing"
    PRE_DISCORD_ACTIVE="missing"
    PRE_DISCORD_UNIT_SHA=""
    PRE_DB_VERSION="0"
    PRE_DB_PHASE="unknown"
    PRE_DB_INTEGRITY="ok"
    PRE_MIGRATIONS=""
  fi
}

encode_state_arg() {
  if [[ -z "$1" ]]; then
    printf '__EMPTY__'
  else
    printf '%s' "$1"
  fi
}

build_rollback_args() {
  ROLLBACK_ARGS=(
    "$(encode_state_arg "$BACKUP_DIR")"
    "$(encode_state_arg "$BACKUP_NAME")"
    "$(encode_state_arg "$DEPLOY_PHASE")"
    "$(encode_state_arg "$SERVICE")"
    "$(encode_state_arg "$DISCORD_SERVICE")"
    "$(encode_state_arg "$UNIT_DIR")"
    "$(encode_state_arg "$service_unit_backup")"
    "$(encode_state_arg "$discord_unit_backup")"
    "$(encode_state_arg "$APP_DIR")"
    "$(encode_state_arg "$DATA_DIR")"
    "$(encode_state_arg "$CONFIG_DIR")"
    "$(encode_state_arg "$NEXT_RELEASE")"
    "$(encode_state_arg "$PREV_RELEASE")"
    "$(encode_state_arg "$UPLOAD_DIR")"
    "$(encode_state_arg "$BACKUP_CREATED")"
    "$(encode_state_arg "$SERVICES_STOPPED")"
    "$(encode_state_arg "$STAGED")"
    "$(encode_state_arg "$MIGRATION_STARTED")"
    "$(encode_state_arg "$MIGRATION_COMPLETED")"
    "$(encode_state_arg "$CODE_SWAP_STARTED")"
    "$(encode_state_arg "$CODE_SWAPPED")"
    "$(encode_state_arg "$UNITS_UPDATED")"
    "$(encode_state_arg "$HEALTH_CHECKED")"
    "$(encode_state_arg "$DISCORD_CONFIGURED")"
    "$(encode_state_arg "$DEPLOYMENT_COMMITTED")"
    "$(encode_state_arg "$PRE_MAIN_UNIT_EXISTS")"
    "$(encode_state_arg "$PRE_MAIN_ENABLED")"
    "$(encode_state_arg "$PRE_MAIN_ACTIVE")"
    "$(encode_state_arg "$PRE_MAIN_UNIT_SHA")"
    "$(encode_state_arg "$PRE_DISCORD_UNIT_EXISTS")"
    "$(encode_state_arg "$PRE_DISCORD_ENABLED")"
    "$(encode_state_arg "$PRE_DISCORD_ACTIVE")"
    "$(encode_state_arg "$PRE_DISCORD_UNIT_SHA")"
    "$(encode_state_arg "$PRE_DB_VERSION")"
    "$(encode_state_arg "$PRE_DB_PHASE")"
    "$(encode_state_arg "$PRE_DB_INTEGRITY")"
    "$(encode_state_arg "$PRE_MIGRATIONS")"
  )
}

rollback_and_verify() {
  build_rollback_args
  ssh -t "$PI_HOST" sudo bash -s "${ROLLBACK_ARGS[@]}" < "$ROLLBACK_HELPER"
}

record_phase() {
  DEPLOY_PHASE="$1"
  if [[ "$BACKUP_CREATED" != "1" ]]; then
    return 0
  fi
  ssh "$PI_HOST" sudo bash -s "$BACKUP_DIR" "$DEPLOY_PHASE" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
phase="$2"
[[ -d "$backup_dir" ]] || {
  echo "phase update failed: backup directory missing: $backup_dir" >&2
  exit 1
}
printf '%s\n' "$phase" > "$backup_dir/deployment-phase"
chmod 0600 "$backup_dir/deployment-phase"
REMOTE
}

remove_remote_path() {
  local path="$1" status
  [[ -n "$path" ]] || return 0
  if ssh "$PI_HOST" sudo test -e "$path"; then
    ssh -t "$PI_HOST" sudo rm -rf "$path" || return 1
    if ssh "$PI_HOST" sudo test -e "$path"; then
      echo "cleanup failed: $path is still present" >&2
      return 1
    fi
    return 0
  else
    status=$?
    if [[ "$status" -ne 1 ]]; then
      echo "cleanup check failed for $path (status $status)" >&2
      return 1
    fi
    return 0
  fi
}

cleanup_on_error() {
  local line="${1:-unknown}" rollback_status=0 cleanup_failed=0 path
  trap - ERR
  echo "deployment failed at line $line (phase=$DEPLOY_PHASE)" >&2
  normalize_rollback_state

  if [[ "$SERVICES_STOPPED" == "1" || "$BACKUP_CREATED" == "1" ]]; then
    if rollback_and_verify; then
      echo "rollback completed and verified (phase=$DEPLOY_PHASE)" >&2
    else
      rollback_status=1
      cleanup_failed=1
      echo "rollback failed (phase=$DEPLOY_PHASE); recovery artifacts preserved" >&2
      echo "backup: $BACKUP_DIR" >&2
      echo "previous release: $PREV_RELEASE" >&2
      echo "staged release: $NEXT_RELEASE" >&2
      echo "upload directory: $UPLOAD_DIR" >&2
      echo "do not delete these artifacts before manual recovery" >&2
    fi
  else
    echo "no service or backup mutation occurred; no rollback needed" >&2
  fi

  if [[ "$rollback_status" -ne 0 ]]; then
    return 1
  fi

  for path in "$NEXT_RELEASE" "$UPLOAD_DIR"; do
    remove_remote_path "$path" || cleanup_failed=1
  done
  if [[ "$BACKUP_CREATED" == "1" ]]; then
    remove_remote_path "$PREV_RELEASE" || cleanup_failed=1
  fi

  if [[ "$cleanup_failed" -ne 0 ]]; then
    echo "cleanup failed: recovery artifacts were preserved" >&2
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
UNIT_DIR=/etc/systemd/system
BACKUP_ROOT=/var/backups/jarvis
BACKUP_NAME="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$BACKUP_NAME"
NEXT_RELEASE="/opt/jarvis.next-${BACKUP_NAME}"
PREV_RELEASE="/opt/jarvis.prev-${BACKUP_NAME}"
UPLOAD_DIR="${NEXT_RELEASE}.upload"
service_unit_backup="/var/backups/jarvis/systemd-${SERVICE}-${BACKUP_NAME}.service.bak"
discord_unit_backup="/var/backups/jarvis/systemd-${DISCORD_SERVICE}-${BACKUP_NAME}.service.bak"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLLBACK_HELPER="$SCRIPT_DIR/rollback_remote.sh"

ssh "$PI_HOST" bash -s "$APP_DIR" "$DATA_DIR" "$CONFIG_DIR" "$UNIT_DIR" "$SERVICE" "$DISCORD_SERVICE" <<'REMOTE'
set -euo pipefail
app_dir="$1"
data_dir="$2"
config_dir="$3"
unit_dir="$4"
main_service="$5"
discord_service="$6"
fail() {
  echo "deploy preflight failed: $*" >&2
  exit 1
}
[[ "$(id -un)" == "jarvis" ]] || fail "remote user must be jarvis"
[[ -r /etc/os-release ]] || fail "missing /etc/os-release"
. /etc/os-release
[[ "${ID:-}" == "debian" ]] || fail "expected Debian, found ${ID:-unknown}"
[[ "$(uname -m)" == "aarch64" || "$(uname -m)" == "arm64" ]] || fail "expected aarch64"
[[ "${VERSION_ID:-}" == "13" ]] || fail "expected Debian version 13"
[[ "$(python3 --version | awk '{print $2}')" == "3.13.5" ]] || fail "expected Python 3.13.5"
for tool in rsync curl tar sha256sum python3 systemctl journalctl fuser; do
  command -v "$tool" >/dev/null 2>&1 || fail "missing required tool: $tool"
done
id -u jarvis >/dev/null 2>&1 || fail "user jarvis does not exist"
[[ -d "$app_dir" ]] || fail "app directory missing: $app_dir"
[[ -d "$data_dir" ]] || fail "data directory missing: $data_dir"
[[ -d "$config_dir" ]] || fail "config directory missing: $config_dir"
[[ -r "$config_dir/jarvis.env" ]] || fail "missing $config_dir/jarvis.env"
[[ "$(stat -c '%U:%G' "$app_dir")" == "jarvis:jarvis" ]] || fail "app directory owner is not jarvis:jarvis"
[[ "$(stat -c '%a' "$data_dir")" == "750" ]] || fail "data directory mode is not 750"
[[ "$(stat -c '%U:%G' "$config_dir")" == "root:jarvis" ]] || fail "config directory owner is not root:jarvis"
if systemctl is-active --quiet jarvis-maintenance.timer 2>/dev/null; then
  fail "jarvis-maintenance.timer is active"
fi
if systemctl is-enabled jarvis-maintenance.timer >/dev/null 2>&1; then
  fail "jarvis-maintenance.timer is enabled"
fi
for unit in "$main_service" "$discord_service"; do
  enabled="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
  active="$(systemctl is-active "$unit" 2>/dev/null || true)"
  printf '%s enabled=%s active=%s\n' "$unit" "${enabled:-unknown}" "${active:-unknown}"
done
REMOTE

for path in "$NEXT_RELEASE" "$PREV_RELEASE" "$UPLOAD_DIR"; do
  if ssh "$PI_HOST" test -e "$path"; then
    echo "deploy aborted: staging path already exists: $path" >&2
    exit 1
  fi
done

capture_predeploy_state
STATE_INITIALIZED=1
echo "Pre-deploy DB: version=$PRE_DB_VERSION phase=$PRE_DB_PHASE integrity=$PRE_DB_INTEGRITY"
echo "Pre-deploy main service: $PRE_MAIN_ENABLED/$PRE_MAIN_ACTIVE"
echo "Pre-deploy Discord service: $PRE_DISCORD_ENABLED/$PRE_DISCORD_ACTIVE"

ssh -t "$PI_HOST" sudo bash -s "$BACKUP_ROOT" "$BACKUP_DIR" <<'REMOTE'
set -euo pipefail
backup_root="$1"
backup_dir="$2"
install -d -o root -g root -m 0700 "$backup_root"
[[ ! -e "$backup_dir" ]] || {
  echo "deploy aborted: backup directory already exists: $backup_dir" >&2
  exit 1
}
REMOTE

SERVICES_STOPPED=1
DEPLOY_PHASE="services_stopped"

ssh -t "$PI_HOST" sudo bash -s "$SERVICE" "$DISCORD_SERVICE" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
main_service="$1"
discord_service="$2"
data_dir="$3"
fail() {
  echo "deploy stop failed: $*" >&2
  exit 1
}
systemctl cat "$main_service" >/dev/null 2>&1 || fail "$main_service unit was not found"
systemctl stop "$main_service"
if systemctl cat "$discord_service" >/dev/null 2>&1; then
  systemctl stop "$discord_service"
fi
for service in "$main_service" "$discord_service"; do
  if systemctl cat "$service" >/dev/null 2>&1; then
    if systemctl is-active --quiet "$service" 2>/dev/null; then
      echo "deploy aborted: service '$service' is still active after stop request" >&2
      exit 1
    fi
    if systemctl is-failed --quiet "$service" 2>/dev/null; then
      echo "deploy aborted: service '$service' is in failed state after stop request" >&2
      exit 1
    fi
  fi
done
if fuser "$data_dir/jarvis.db" >/dev/null 2>&1; then
  echo "process still has open handle" >&2
  fail "jarvis.db is still held open"
fi
echo "services stopped and verified"
REMOTE

ssh -t "$PI_HOST" sudo bash -s "$APP_DIR" "$DATA_DIR" "$CONFIG_DIR" "$UNIT_DIR" \
  "$SERVICE" "$DISCORD_SERVICE" "$BACKUP_DIR" "$BACKUP_NAME" <<'REMOTE'
set -euo pipefail
app_dir="$1"
data_dir="$2"
config_dir="$3"
unit_dir="$4"
main_service="$5"
discord_service="$6"
backup_dir="$7"
backup_name="$8"
fail() {
  echo "deploy backup failed: $*" >&2
  exit 1
}
mkdir -m 0700 "$backup_dir"
archive="$backup_dir/predeploy.tar.gz"
tar_paths=(opt/jarvis etc/jarvis var/lib/jarvis)
[[ -f "$unit_dir/$main_service.service" ]] && tar_paths+=("${unit_dir#/}/$main_service.service")
[[ -f "$unit_dir/$discord_service.service" ]] && tar_paths+=("${unit_dir#/}/$discord_service.service")
tar -C / -czf "$archive" "${tar_paths[@]}" || fail "archive creation failed"
chmod 0600 "$archive"
(
  cd "$backup_dir"
  sha256sum predeploy.tar.gz > predeploy.tar.gz.sha256
  chmod 0600 predeploy.tar.gz.sha256
  sha256sum -c predeploy.tar.gz.sha256
) || fail "backup checksum failed"
if [[ -f "$unit_dir/$main_service.service" ]]; then
  service_unit_backup="/var/backups/jarvis/systemd-${main_service}-${backup_name}.service.bak"
  cp "$unit_dir/$main_service.service" "$service_unit_backup"
  chmod 0600 "$service_unit_backup"
else
  fail "main unit file is missing"
fi
if [[ -f "$unit_dir/$discord_service.service" ]]; then
  discord_unit_backup="/var/backups/jarvis/systemd-${discord_service}-${backup_name}.service.bak"
  cp "$unit_dir/$discord_service.service" "$discord_unit_backup"
  chmod 0600 "$discord_unit_backup"
fi
printf '%s\n' "$backup_name" > "$backup_dir/backup-name"
chmod 0600 "$backup_dir/backup-name"
echo "backup created at $backup_dir"
REMOTE
BACKUP_CREATED=1

ssh -t "$PI_HOST" sudo bash -s "$BACKUP_DIR" "$BACKUP_NAME" "$SERVICE" "$DISCORD_SERVICE" \
  "$APP_DIR" "$DATA_DIR" "$CONFIG_DIR" "$PRE_MAIN_ENABLED" "$PRE_MAIN_ACTIVE" \
  "$PRE_DISCORD_UNIT_EXISTS" "$PRE_DISCORD_ENABLED" "$PRE_DISCORD_ACTIVE" \
  "$PRE_DB_VERSION" "$PRE_DB_PHASE" "$PRE_DB_INTEGRITY" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
backup_name="$2"
main_service="$3"
discord_service="$4"
app_dir="$5"
data_dir="$6"
config_dir="$7"
pre_main_enabled="$8"
pre_main_active="$9"
pre_discord_exists="${10}"
pre_discord_enabled="${11}"
pre_discord_active="${12}"
pre_db_version="${13}"
pre_db_phase="${14}"
pre_db_integrity="${15}"
state_file="$backup_dir/deployment-state.env"
{
  printf 'BACKUP_NAME=%s\n' "$backup_name"
  printf 'MAIN_SERVICE=%s\n' "$main_service"
  printf 'DISCORD_SERVICE=%s\n' "$discord_service"
  printf 'APP_DIR=%s\n' "$app_dir"
  printf 'DATA_DIR=%s\n' "$data_dir"
  printf 'CONFIG_DIR=%s\n' "$config_dir"
  printf 'PRE_MAIN_ENABLED=%s\n' "$pre_main_enabled"
  printf 'PRE_MAIN_ACTIVE=%s\n' "$pre_main_active"
  printf 'PRE_DISCORD_UNIT_EXISTS=%s\n' "$pre_discord_exists"
  printf 'PRE_DISCORD_ENABLED=%s\n' "$pre_discord_enabled"
  printf 'PRE_DISCORD_ACTIVE=%s\n' "$pre_discord_active"
  printf 'PRE_DB_VERSION=%s\n' "$pre_db_version"
  printf 'PRE_DB_PHASE=%s\n' "$pre_db_phase"
  printf 'PRE_DB_INTEGRITY=%s\n' "$pre_db_integrity"
} > "$state_file"
chmod 0600 "$state_file"
printf 'backup_created\n' > "$backup_dir/deployment-phase"
chmod 0600 "$backup_dir/deployment-phase"
REMOTE
record_phase "backup_created"

echo "Uploading release candidate"
ssh -t "$PI_HOST" sudo bash -s "$UPLOAD_DIR" <<'REMOTE'
set -euo pipefail
upload_dir="$1"
[[ ! -e "$upload_dir" ]] || {
  echo "deploy aborted: upload directory already exists: $upload_dir" >&2
  exit 1
}
install -d -o jarvis -g jarvis -m 0750 "$upload_dir"
REMOTE
rsync -a --exclude .git --exclude '.venv*' --exclude config/config.toml --exclude '*.pem' --exclude '*.key' ./ "$PI_HOST:$UPLOAD_DIR/"

ssh -t "$PI_HOST" sudo bash -s "$UPLOAD_DIR" "$NEXT_RELEASE" <<'REMOTE'
set -euo pipefail
upload_dir="$1"
next_release="$2"
[[ ! -e "$next_release" ]] || {
  echo "deploy aborted: next release path already exists: $next_release" >&2
  exit 1
}
install -d -o jarvis -g jarvis -m 0750 "$next_release"
rsync -a "$upload_dir/" "$next_release/"
rm -rf "$upload_dir"
chown -R jarvis:jarvis "$next_release"
echo "staged release at $next_release"
REMOTE

echo "Installing Python dependencies"
ssh -t "$PI_HOST" sudo -u jarvis bash -s "$NEXT_RELEASE" <<'REMOTE'
set -euo pipefail
next_release="$1"
cd "$next_release"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install --no-cache-dir --prefer-binary .
REMOTE
STAGED=1
record_phase "staged"

MIGRATION_STARTED=1
record_phase "migration_started"
echo "Running database migrations"
schema_info="$(
  ssh "$PI_HOST" sudo -u jarvis bash -s "$NEXT_RELEASE" "$CONFIG_DIR" <<'REMOTE'
set -euo pipefail
next_release="$1"
config_dir="$2"
set -a
. "$config_dir/jarvis.env"
set +a
cd "$next_release"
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
    "011_notification_delivery_priority.sql",
    "012_infra_monitoring.sql",
    "013_ai_extension.sql",
}
assert version == 13, f"unexpected schema version: {version}"
assert integrity == "ok", f"integrity check failed: {integrity}"
assert phase == "13", f"unexpected schema phase: {phase}"
assert expected <= migrations, f"missing migrations: {sorted(expected - migrations)}"
print(f"schema_version={version} integrity={integrity} schema_phase={phase}")
connection.close()
PY
REMOTE
)"
[[ "$schema_info" == *"schema_version=13 integrity=ok schema_phase=13"* ]] || {
  echo "deploy aborted: unexpected post-migration schema: $schema_info" >&2
  exit 1
}
echo "$schema_info"
MIGRATION_COMPLETED=1
record_phase "migration_completed"

CODE_SWAP_STARTED=1
record_phase "code_swap_started"
echo "Swapping application release"
ssh -t "$PI_HOST" sudo bash -s "$APP_DIR" "$NEXT_RELEASE" "$PREV_RELEASE" <<'REMOTE'
set -euo pipefail
app_dir="$1"
next_release="$2"
prev_release="$3"
[[ -e "$app_dir" ]] || {
  echo "deploy aborted: app directory missing: $app_dir" >&2
  exit 1
}
[[ -e "$next_release" ]] || {
  echo "deploy aborted: staged release missing: $next_release" >&2
  exit 1
}
[[ ! -e "$prev_release" ]] || {
  echo "deploy aborted: previous release path already exists: $prev_release" >&2
  exit 1
}
mv "$app_dir" "$prev_release"
mv "$next_release" "$app_dir"
chown -R jarvis:jarvis "$app_dir"
echo "release swapped; previous kept at $prev_release"
REMOTE
CODE_SWAPPED=1
record_phase "code_swapped"

echo "Updating systemd units"
ssh -t "$PI_HOST" sudo bash -s "$APP_DIR" "$UNIT_DIR" "$SERVICE" "$DISCORD_SERVICE" \
  "$JARVIS_GITHUB_ENABLED" "$JARVIS_GITHUB_WEBHOOK_ENABLED" \
  "$JARVIS_GITHUB_WORKER_ENABLED" "$JARVIS_AI_ENABLED" <<'REMOTE'
set -euo pipefail
app_dir="$1"
unit_dir="$2"
main_service="$3"
discord_service="$4"
github_enabled="$5"
github_webhook_enabled="$6"
github_worker_enabled="$7"
ai_enabled="$8"
main_unit="$app_dir/deploy/$main_service.service"
discord_unit="$app_dir/deploy/$discord_service.service"
[[ -f "$main_unit" ]] || {
  echo "deploy aborted: missing staged main unit" >&2
  exit 1
}
[[ -f "$discord_unit" ]] || {
  echo "deploy aborted: missing staged Discord unit" >&2
  exit 1
}
install -m 0644 -o root -g root "$main_unit" "$unit_dir/$main_service.service"
install -m 0644 -o root -g root "$discord_unit" "$unit_dir/$discord_service.service"
systemctl daemon-reload
systemctl enable --now "$main_service"
systemctl is-enabled "$main_service" >/dev/null
systemctl is-active "$main_service"
if [[ "$github_worker_enabled" == "true" ]]; then
  [[ "$github_enabled" == "true" && "$github_webhook_enabled" == "true" ]] || {
    echo "deploy aborted: GitHub worker requires GitHub and webhook enabled" >&2
    exit 1
  }
fi
if [[ "$ai_enabled" == "true" ]]; then
  echo "warning: AI is enabled by explicit environment override" >&2
fi
REMOTE
UNITS_UPDATED=1
record_phase "units_updated"

echo "Checking main service health as jarvis"
ssh "$PI_HOST" sudo -u jarvis bash -s "$CONFIG_DIR" "$SERVICE" <<'REMOTE'
set -euo pipefail
config_dir="$1"
main_service="$2"
set -a
. "$config_dir/jarvis.env"
set +a
healthy=0
for _ in {1..30}; do
  if systemctl is-active --quiet "$main_service"; then
    if curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null; then
      healthy=1
      break
    fi
  fi
  sleep 1
done
[[ "$healthy" == "1" ]] || {
  echo "health/status checks failed after retries" >&2
  exit 1
}
systemctl is-active "$main_service" >/dev/null
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null
journalctl -u "$main_service" -n 20 --no-pager >/dev/null
echo "health/status ok"
REMOTE
HEALTH_CHECKED=1
record_phase "health_checked"

echo "Applying Discord and retention policy as root"
ssh -t "$PI_HOST" sudo bash -s "$DISCORD_SERVICE" "$DISCORD_START" "$SERVICE" <<'REMOTE'
set -euo pipefail
discord_service="$1"
discord_start="$2"
main_service="$3"
fail() {
  echo "deploy post-check failed: $*" >&2
  exit 1
}
if [[ "$discord_start" == "true" ]]; then
  systemctl enable "$discord_service" || fail "could not enable $discord_service"
  systemctl start "$discord_service" || fail "could not start $discord_service"
  systemctl is-enabled "$discord_service" >/dev/null || fail "$discord_service is not enabled"
  systemctl is-active --quiet "$discord_service" || fail "$discord_service is not active"
else
  systemctl disable "$discord_service" || fail "could not disable $discord_service"
  systemctl stop "$discord_service" || fail "could not stop $discord_service"
  if systemctl is-enabled "$discord_service" >/dev/null 2>&1; then
    fail "$discord_service is enabled while JARVIS_DISCORD_START=false"
  fi
  if systemctl is-active --quiet "$discord_service"; then
    fail "$discord_service is running while JARVIS_DISCORD_START=false"
  fi
fi
systemctl is-enabled "$main_service" >/dev/null || fail "$main_service is not enabled"
systemctl is-active --quiet "$main_service" || fail "$main_service is not active"
if systemctl is-active --quiet jarvis-maintenance.timer 2>/dev/null; then
  fail "jarvis-maintenance.timer is active"
fi
if systemctl is-enabled jarvis-maintenance.timer >/dev/null 2>&1; then
  fail "jarvis-maintenance.timer is enabled"
fi
echo "service state verified"
REMOTE
DISCORD_CONFIGURED=1
if [[ "$DISCORD_START" == "false" ]]; then
  echo "discord_start=false: unit installed, disabled and not started"
else
  echo "discord_start=true: unit installed, enabled and started"
fi
record_phase "discord_configured"

ssh -t "$PI_HOST" sudo -u jarvis bash -s "$SERVICE" <<'REMOTE'
set -euo pipefail
main_service="$1"
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null
systemctl is-active --quiet "$main_service"
REMOTE

DEPLOYMENT_COMMITTED=1
record_phase "deployment_committed"
echo "deployment complete: $(git rev-parse --short HEAD)"
echo "Previous release kept at $PREV_RELEASE"
echo "Deployment backup kept at $BACKUP_DIR"
