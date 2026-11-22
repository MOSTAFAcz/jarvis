#!/usr/bin/env bash
set -euo pipefail

service_unit_changed=0
service_unit_backup=""
BACKUP_DIR=""
NEXT_RELEASE=""
PREV_RELEASE=""
UNIT_BACKED_UP=0

cleanup_on_error() {
  local line="${1:-unknown}"
  echo "deployment failed at line $line; service may be stopped; see deploy/README.md for rollback/recovery" >&2
  if [[ "$UNIT_BACKED_UP" -eq 1 && -n "${service_unit_backup:-}" ]]; then
    ssh -t "$PI_HOST" "sudo cp '$service_unit_backup' /etc/systemd/system/${SERVICE}.service 2>/dev/null && sudo chmod 0644 /etc/systemd/system/${SERVICE}.service && sudo systemctl daemon-reload 2>/dev/null" >&2 || true
  fi
  if [[ -n "${PI_HOST:-}" && -n "${NEXT_RELEASE:-}" ]]; then
    ssh -t "$PI_HOST" "sudo rm -rf '$NEXT_RELEASE' 2>/dev/null" >&2 || true
  fi
  if [[ -n "${UPLOAD_DIR:-}" && -n "${PI_HOST:-}" ]]; then
    ssh -t "$PI_HOST" "sudo rm -rf '$UPLOAD_DIR' 2>/dev/null" >&2 || true
  fi
}

trap 'cleanup_on_error $LINENO' ERR

: "${PI_HOST:?Set PI_HOST to the Raspberry Pi SSH host}"
: "${JARVIS_DEPLOY_CONFIRM:?Set JARVIS_DEPLOY_CONFIRM=DEPLOY to confirm deployment}"

if [[ "$JARVIS_DEPLOY_CONFIRM" != "DEPLOY" ]]; then
  echo "refusing deployment: JARVIS_DEPLOY_CONFIRM must be exactly DEPLOY" >&2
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

echo "Deploy target (local): branch=$branch commit=$(git rev-parse --short HEAD)"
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
BACKUP_NAME="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$BACKUP_NAME"
service_unit_backup="/var/backups/jarvis/systemd-${SERVICE}-${BACKUP_NAME}.service.bak"
NEXT_RELEASE="${APP_DIR}.next-${BACKUP_NAME}"
PREV_RELEASE="${APP_DIR}.prev-${BACKUP_NAME}"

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

ssh -t "$PI_HOST" "sudo systemctl stop '$SERVICE' >/dev/null 2>&1 || true"
ssh "$PI_HOST" bash -s "$SERVICE" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
service="$1"
data_dir="$2"
# Require service inactive after stop attempt (fail closed)
if systemctl is-active --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is still active after stop request" >&2
  exit 1
fi
if systemctl is-failed --quiet "$service" 2>/dev/null; then
  echo "deploy aborted: service '$service' is in failed state; inspect logs before retrying" >&2
  exit 1
fi
# Best-effort: detect processes holding the SQLite DB or WAL/SHM (if fuser/lsof available)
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
ssh -t "$PI_HOST" sudo bash -s "$BACKUP_DIR" "$SERVICE" "$service_unit_backup" "$APP_DIR" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
service="$2"
unit_backup="$3"
app_dir="$4"
paths=()
if [[ -e "$app_dir" ]]; then
  paths+=("${app_dir#/}")
fi
for path in etc/jarvis var/lib/jarvis etc/systemd/system/"$service".service; do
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
if [[ -f "/etc/systemd/system/$service.service" ]]; then
  cp "/etc/systemd/system/$service.service" "$unit_backup"
  chmod 0600 "$unit_backup"
fi
REMOTE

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
}
assert version == 4, f"unexpected schema version: {version}"
assert integrity == "ok", f"integrity check failed: {integrity}"
assert phase == "4", f"unexpected schema phase: {phase}"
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

UNIT_BACKED_UP=0
if ssh "$PI_HOST" test -f /etc/systemd/system/"$SERVICE".service; then
  UNIT_BACKED_UP=1
fi
ssh -t "$PI_HOST" sudo install -m 0644 "$APP_DIR/deploy/jarvis.service" "/etc/systemd/system/${SERVICE}.service"
ssh -t "$PI_HOST" sudo systemctl daemon-reload
ssh -t "$PI_HOST" sudo systemctl enable --now "$SERVICE"

ssh "$PI_HOST" sudo -u jarvis bash -s "$CONFIG_DIR" "$SERVICE" <<'REMOTE'
set -euo pipefail
config_dir="$1"
service="$2"
for _ in {1..30}; do
  if systemctl is-active --quiet "$service"; then
    break
  fi
  sleep 1
done
systemctl is-active "$service"
set -a
. "$config_dir/jarvis.env"
set +a
for _ in {1..30}; do
  if curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health" >/dev/null && curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status" >/dev/null; then
    curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health"
    curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status"
    exit 0
  fi
  sleep 1
done
echo "health/status checks failed after retries on http://127.0.0.1:${JARVIS_PORT:-8000}" >&2
exit 1
REMOTE

echo "deployment complete; backup: $BACKUP_DIR"
echo "service unit backup (if any existed): $service_unit_backup"
echo "previous release dir on Pi: $PREV_RELEASE (for rollback reference)"
