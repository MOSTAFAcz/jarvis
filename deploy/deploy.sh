#!/usr/bin/env bash
set -euo pipefail

PI_HOST="${PI_HOST:?Set PI_HOST to the Raspberry Pi SSH host}"
APP_DIR=/opt/jarvis
DATA_DIR=/var/lib/jarvis
SERVICE=jarvis

rsync -av --delete \
  --exclude '.git' \
  --exclude '.venv' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.pytest_cache' \
  --exclude '.ruff_cache' \
  --exclude 'data' \
  --exclude '*.db' \
  --exclude '.env' \
  ./ "${PI_HOST}:${APP_DIR}/"

ssh "${PI_HOST}" 'python3 -c "import ensurepip" >/dev/null 2>&1 || (sudo apt-get update -qq && sudo apt-get install -y -qq python3-venv python3-pip)'
ssh "${PI_HOST}" sudo install -d -o jarvis -g jarvis -m 0750 "${DATA_DIR}"
ssh "${PI_HOST}" sudo install -m 0644 "${APP_DIR}/deploy/jarvis.service" "/etc/systemd/system/${SERVICE}.service"
ssh "${PI_HOST}" "cd ${APP_DIR} && python3 -m venv .venv && .venv/bin/pip install -r requirements.lock.txt && .venv/bin/pip install --no-deps ."
ssh "${PI_HOST}" sudo systemctl daemon-reload
ssh "${PI_HOST}" sudo systemctl restart "${SERVICE}"
ssh "${PI_HOST}" sudo systemctl is-active "${SERVICE}"
