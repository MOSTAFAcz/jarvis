#!/usr/bin/env bash
set -euo pipefail

service_unit_changed=0
service_unit_backup=""

cleanup_on_error() {
  echo "deployment failed; service may be stopped; follow deploy/README.md rollback" >&2
  if [[ "$service_unit_changed" -eq 1 && -n "$service_unit_backup" ]]; then
    ssh "$PI_HOST" "sudo cp '$service_unit_backup' /etc/systemd/system/${SERVICE}.service && sudo chmod 0644 /etc/systemd/system/${SERVICE}.service && sudo systemctl daemon-reload" >&2 || true
  fi
}

trap cleanup_on_error ERR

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

APP_DIR=/opt/jarvis
DATA_DIR=/var/lib/jarvis
CONFIG_DIR=/etc/jarvis
BACKUP_ROOT=/var/backups/jarvis
SERVICE=jarvis
BACKUP_NAME="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$BACKUP_NAME"
service_unit_backup="/var/backups/jarvis/systemd-${SERVICE}-${BACKUP_NAME}.service.bak"

ssh "$PI_HOST" sudo -n true

ssh "$PI_HOST" bash -s <<'REMOTE'
set -euo pipefail
. /etc/os-release
[[ "$VERSION_ID" == "13" ]]
[[ "$(dpkg --print-architecture)" == "arm64" ]]
python3 -c 'import sys; assert sys.version_info[:2] == (3, 13)'
python3 -c 'import ensurepip'
id jarvis >/dev/null
for tool in rsync tar curl; do
  command -v "$tool" >/dev/null
done
REMOTE

ssh "$PI_HOST" sudo install -d -o jarvis -g jarvis -m 0750 "$APP_DIR" "$DATA_DIR"
ssh "$PI_HOST" sudo install -d -o root -g jarvis -m 0750 "$CONFIG_DIR"
ssh "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_ROOT"
ssh "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_DIR"
ssh "$PI_HOST" sudo -u jarvis test -r "$CONFIG_DIR/jarvis.env"
ssh "$PI_HOST" sudo -u jarvis test -r "$CONFIG_DIR/config.toml"

ssh "$PI_HOST" bash -s "$APP_DIR" "$DATA_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
data_dir="$2"
owner="$(stat -c '%U:%G' "$app_dir")"
mode="$(stat -c '%a' "$app_dir")"
if [[ "$owner" != "jarvis:jarvis" ]]; then
  echo "expected $app_dir owned by jarvis:jarvis, found $owner" >&2
  exit 1
fi
if [[ "$mode" != "750" ]]; then
  echo "expected $app_dir mode 750, found $mode" >&2
  exit 1
fi
owner="$(stat -c '%U:%G' "$data_dir")"
mode="$(stat -c '%a' "$data_dir")"
if [[ "$owner" != "jarvis:jarvis" ]]; then
  echo "expected $data_dir owned by jarvis:jarvis, found $owner" >&2
  exit 1
fi
if [[ "$mode" != "750" ]]; then
  echo "expected $data_dir mode 750, found $mode" >&2
  exit 1
fi
REMOTE

ssh "$PI_HOST" sudo systemctl stop "$SERVICE" >/dev/null 2>&1 || true

ssh "$PI_HOST" sudo bash -s "$BACKUP_DIR" "$SERVICE" "$service_unit_backup" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
service="$2"
unit_backup="$3"
paths=()
for path in etc/jarvis var/lib/jarvis opt/jarvis etc/systemd/system/"$service".service; do
  if [[ -e "/$path" ]]; then
    paths+=("$path")
  fi
done
if (( ${#paths[@]} == 0 )); then
  echo "nothing to back up" >&2
  exit 1
fi
tar -C / --exclude='opt/jarvis/.venv*' -czf "$backup_dir/predeploy.tar.gz" "${paths[@]}"
sha256sum "$backup_dir/predeploy.tar.gz" > "$backup_dir/predeploy.tar.gz.sha256"
sha256sum -c "$backup_dir/predeploy.tar.gz.sha256"
if [[ -f "/etc/systemd/system/$service.service" ]]; then
  cp "/etc/systemd/system/$service.service" "$unit_backup"
  chmod 0644 "$unit_backup"
fi
REMOTE

rsync -av --checksum --rsync-path='sudo -u jarvis rsync' \
  --exclude '.git' \
  --exclude '.venv' \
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
  ./ "${PI_HOST}:${APP_DIR}/"

ssh "$PI_HOST" sudo -u jarvis bash -s "$APP_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
cd "$app_dir"
python3 -m venv .venv.next
.venv.next/bin/pip install --no-cache-dir --only-binary=:all: -r requirements.lock.txt
.venv.next/bin/pip install --no-deps .
.venv.next/bin/python -c 'import jarvis.main'
REMOTE

ssh "$PI_HOST" sudo -u jarvis bash -s "$APP_DIR" "$CONFIG_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
config_dir="$2"
set -a
. "$config_dir/jarvis.env"
set +a
cd "$app_dir"
.venv.next/bin/python - <<'PY'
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

ssh "$PI_HOST" sudo -u jarvis bash -s "$APP_DIR" "$BACKUP_NAME" <<'REMOTE'
set -euo pipefail
app_dir="$1"
backup_name="$2"
cd "$app_dir"
if [[ -d .venv ]]; then
  mv .venv ".venv.previous-$backup_name"
fi
mv .venv.next .venv
REMOTE

if ssh "$PI_HOST" test -f /etc/systemd/system/"$SERVICE".service; then
  service_unit_changed=1
fi
ssh "$PI_HOST" sudo install -m 0644 "$APP_DIR/deploy/jarvis.service" "/etc/systemd/system/${SERVICE}.service"
ssh "$PI_HOST" sudo systemctl daemon-reload
ssh "$PI_HOST" sudo systemctl enable --now "$SERVICE"
service_unit_changed=0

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
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/health"
curl -fsS "http://127.0.0.1:${JARVIS_PORT:-8000}/status"
REMOTE

echo "deployment complete; backup: $BACKUP_DIR"
echo "service unit backup (if any existed): $service_unit_backup"
