#!/usr/bin/env bash
set -euo pipefail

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

ssh "$PI_HOST" bash -lc 'set -euo pipefail; . /etc/os-release; [[ "$VERSION_ID" == "13" ]]; [[ "$(dpkg --print-architecture)" == "arm64" ]]; python3 -c "import sys; assert sys.version_info[:2] == (3, 13)"; id jarvis >/dev/null; command -v rsync >/dev/null; command -v tar >/dev/null; command -v curl >/dev/null'

ssh "$PI_HOST" sudo install -d -o jarvis -g jarvis -m 0750 "$CONFIG_DIR" "$DATA_DIR"
ssh "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_ROOT"
ssh "$PI_HOST" sudo install -d -o root -g root -m 0700 "$BACKUP_DIR"
ssh "$PI_HOST" test -f "$CONFIG_DIR/jarvis.env"
ssh "$PI_HOST" test -f "$CONFIG_DIR/config.toml"

ssh "$PI_HOST" sudo bash -s "$BACKUP_DIR" <<'REMOTE'
set -euo pipefail
backup_dir="$1"
paths=()
for path in etc/jarvis var/lib/jarvis opt/jarvis etc/systemd/system/jarvis.service; do
  if [[ -e "/$path" ]]; then
    paths+=("$path")
  fi
done
if (( ${#paths[@]} == 0 )); then
  echo "nothing to back up" >&2
  exit 1
fi
tar -C / -czf "$backup_dir/predeploy.tar.gz" "${paths[@]}"
sha256sum "$backup_dir/predeploy.tar.gz" > "$backup_dir/predeploy.tar.gz.sha256"
REMOTE

rsync -av --checksum \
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

ssh "$PI_HOST" bash -lc "set -euo pipefail; cd '$APP_DIR'; python3 -m venv .venv.next; .venv.next/bin/pip install --no-cache-dir --only-binary=:all: -r requirements.lock.txt; .venv.next/bin/pip install --no-deps .; .venv.next/bin/python -c 'import jarvis.main'"

ssh "$PI_HOST" sudo systemctl stop "$SERVICE" >/dev/null 2>&1 || true

ssh "$PI_HOST" sudo bash -s "$APP_DIR" "$CONFIG_DIR" <<'REMOTE'
set -euo pipefail
app_dir="$1"
config_dir="$2"
set -a
. "$config_dir/jarvis.env"
set +a
cd "$app_dir"
.venv.next/bin/python -c 'from jarvis.core.config import get_settings; from jarvis.database.database import Database; Database(get_settings().db_path).initialize()'
.venv.next/bin/python -c 'from jarvis.core.config import get_settings; from jarvis.database.database import Database; from jarvis.database.migrator import current_version; connection = Database(get_settings().db_path).connect(); print("schema_version=" + str(current_version(connection))); print("integrity=" + str(connection.execute("PRAGMA integrity_check").fetchone()[0])); connection.close()'
REMOTE

ssh "$PI_HOST" bash -lc "set -euo pipefail; cd '$APP_DIR'; if [[ -d .venv ]]; then mv .venv '.venv.previous-$BACKUP_NAME'; fi; mv .venv.next .venv"

ssh "$PI_HOST" sudo install -m 0644 "$APP_DIR/deploy/jarvis.service" "/etc/systemd/system/${SERVICE}.service"
ssh "$PI_HOST" sudo systemctl daemon-reload
ssh "$PI_HOST" sudo systemctl enable --now "$SERVICE"

ssh "$PI_HOST" bash -lc "set -euo pipefail; for _ in {1..30}; do systemctl is-active --quiet '$SERVICE' && break; sleep 1; done; systemctl is-active '$SERVICE'; set -a; . '$CONFIG_DIR/jarvis.env'; set +a; curl -fsS \"http://127.0.0.1:\${JARVIS_PORT:-8000}/health\""

echo "deployment complete; backup: $BACKUP_DIR"
