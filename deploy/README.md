# M7–M8.2.5 Production Preparation

This directory contains deployment templates only. Local M7–M8.2.5 preparation did not contact, inspect or modify the Raspberry Pi and did not configure real GitHub or Discord credentials.

## Scope and assumptions

- Target: Raspberry Pi 5, Raspberry Pi OS Lite 64-bit based on Debian 13 `trixie`, `arm64`/aarch64.
- Python: system Python 3.13 from Debian 13, used only through a project virtual environment.
- Application user/group: `jarvis`.
- Application directory: `/opt/jarvis`.
- Data directory: `/var/lib/jarvis`.
- Configuration and environment: `/etc/jarvis`.
- Service: `jarvis.service`.
- Bind address: `127.0.0.1` only. There is no supported public webhook exposure path yet.
- GitHub remains disabled until an operator explicitly enables it after the prerequisites below are satisfied.

## Compatibility verification

- Debian 13 ships Python 3.13 and officially supports the `arm64` architecture.
- Current 64-bit Raspberry Pi OS images are based on Debian 13 `trixie`.
- Debian 13 marks the system Python as externally managed, so installation into a virtual environment is required; the deployment script does this.
- `pyproject.toml` requires Python `>=3.11`, so Python 3.13 is within the supported range.
- All locked runtime dependencies were checked with `pip download --only-binary=:all: --python-version 3.13 --implementation cp --abi cp313` for aarch64 platform tags:
  - `cffi==2.1.1`: `cp313-cp313-manylinux2014_aarch64`
  - `cryptography==50.0.2`: `cp311-abi3-manylinux2014_aarch64`
  - `psutil==6.1.1`: `cp36-abi3-manylinux_2_17_aarch64`
  - `pydantic_core==2.50.4`: `cp313-cp313-manylinux2014_aarch64`
  - remaining locked packages provide `py3-none-any` wheels
- No runtime dependency requires compilation on aarch64 with Python 3.13.
- SQLite is provided by the Python standard library and needs no separate apt package.
- `systemd` in Debian 13 supports the resource and filesystem hardening directives used by `jarvis.service`.
- Do not place large or persistent service files in `/tmp`; the configured database and backups live under `/var/lib/jarvis` and `/var/backups/jarvis`.

Compatibility has been verified from package metadata and offline wheel resolution only. It has not yet been verified on the actual Raspberry Pi.

## Deployment script audit (current hardened flow)

Key safety properties of `deploy/deploy.sh` and `deploy/rollback_remote.sh` (implemented and covered by isolated fake-Pi/sandbox tests; **not** verified on a real Raspberry Pi):

- No `rsync --delete`; staging uses `rsync` into a unique upload dir then moves into place. Excludes `.git`, `.venv*`, `config/config.toml`, `*.pem`, `*.key`.
- `JARVIS_DEPLOY_CONFIRM=DEPLOY` required; refuses `master`/`main` and dirty trees.
- Remote commands use `ssh`/`sudo bash -s` with stdin helpers/heredocs to preserve quoting and `set -euo pipefail`; rollback arguments are passed positionally as 37 encoded values (empty string encoded as `__EMPTY__`) to `rollback_remote.sh` (no shell interpolation of arbitrary values into remote command strings beyond the controlled argument list).
- Preflight checks (remote): Debian 13, `aarch64`, Python `3.13.5`, required tools (`git rsync curl tar sha256sum python3 systemctl journalctl fuser`), user `jarvis`, paths/ownership modes as enforced by the script, maintenance timer not active/enabled, predeploy DB integrity/version/phase sanity.
- Interactive sudo flow: script runs `ssh -t ... sudo -v` before mutating steps; the operator enters the Pi sudo password in the terminal when prompted. Passwords must never be stored in files/logs/env.
- Unique paths per run: `UPLOAD_DIR`, `NEXT_RELEASE=/opt/jarvis.next-<timestamp>`, `PREV_RELEASE=/opt/jarvis.prev-<timestamp>`, backup dir `BACKUP_DIR=/var/backups/jarvis/<timestamp>` (mode `0700`), files `0600`. Backup archives include app, config, data, and unit backups under `systemd-*.bak` naming in the backup dir.
- Phase/state tracking is written to backup metadata (`deployment-phase`, state env) to guide rollback decisions (e.g. whether services stopped, backup created, staged, migration started/completed, code swap started/swapped, units/health/discord configured).
- Migration runs in the staged release venv against the live DB after backup/staging; on failure the error trap triggers `rollback_and_verify()` (see below) before any final “committed” state.
- Rollback is performed by `deploy/rollback_remote.sh` (invoked via `ssh -t ... sudo bash -s <37 args> < helper`), not inline shell fragments assembled in deploy. The helper validates paths/names/flags, checks archive members and checksums/hashes of unit files, restores into a staged temp area, and then applies restore only when deployment progressed into mutating phases (otherwise it may verify-only / restore services context per helper rules). It emits verification output such as `service_state_verified` / `rollback_verified` (behavior depends on the path taken).
- On deploy error: if mutations occurred, rollback+verify is attempted; on rollback success the script removes transient paths (`NEXT_RELEASE`, `UPLOAD_DIR`) and may remove `PREV_RELEASE` only in the defined cleanup path after successful rollback/verification in that flow. If rollback fails, artifacts are preserved and the operator must recover manually (see `07_DEPLOYMENT_AND_ROLLBACK.md`).
- Discord: `JARVIS_DISCORD_START` must be `true` or `false` (default `false`). When `false`, Discord unit is installed/left disabled and not started. When `true`, started only after main health checks pass; post-checks verify expected state.
- Maintenance timer: deploy preflight fails if `jarvis-maintenance.timer` is active or enabled. Auto-enabling retention maintenance is out of scope for deploy.

**Sandbox note:** Rollback and failure paths were exercised in isolated test harnesses (fake `ssh`/systemd/filesystem), not on production hardware. Do not claim production rollback was performed.

## Raspberry Pi host compatibility (from M6.1.6 read-only inspection; not re-validated here)

Recorded facts (authoritative for planning until re-checked on-device):

| Item | Observed (M6.1.6) |
|---|---|
| OS | Raspberry Pi OS / Debian 13.6 Trixie (`aarch64`) |
| Python | 3.13.5 (`/usr/bin/python3`) |
| `/opt/jarvis` | `jarvis:jarvis`, mode **755** (script preflight accepts **750 or 755**) |
| `/var/lib/jarvis` | `jarvis:jarvis`, mode **755** (script preflight accepts **750 or 755**) |
| `/etc/jarvis` | `root:jarvis`, mode **750** (directory listing observed) |
| `/etc/systemd/system/jarvis.service` (live) | `root:root`, mode **644** (template is deployed by script as `0644`) |
| `sudo -n true` | **Fails** (password required) at historical inspection; the current script does not use it |
| `sqlite3` CLI | Absent; Python `sqlite3` works |

**Compatibility matrix (current state vs deploy script expectations):**

| Check | Script expects | Observed Pi | Status |
|---|---|---|---|
| Debian 13 / Trixie | Yes | Yes (13.6) | OK |
| aarch64 | Yes | Yes | OK |
| Python 3.13 + ensurepip | Yes | 3.13.5 present | OK (verify at deploy time) |
| `jarvis` user/group | present | present | OK |
| tools rsync/tar/curl | present | present | OK |
| non-interactive sudo (`sudo -n true`) | not required by current script | not available historically | Not a blocker for an interactive operator deploy |
| `/opt/jarvis` owner/mode | jarvis:jarvis 750 | jarvis:jarvis **755** | **Accepted by updated script (750 or 755)**; prefer tightening later with approval |
| `/var/lib/jarvis` owner/mode | jarvis:jarvis 750 | jarvis:jarvis **755** | **Accepted by updated script (750 or 755)** |
| `/etc/jarvis` readable by `jarvis` for env/config files | required | env/config files observed `jarvis`-readable per notes | Must verify modes (e.g. `0640`) at deploy time |
| systemd unit overwrite | installs template `0644` | live was `644 root:root` (observed) | Script will replace with template; backup taken |

**Not validated here:** live install success for locked deps on Pi (wheel evidence used `--only-binary=:all:`; the script now uses `--prefer-binary`), full `deploy.sh` run, service behavior after swap on real hardware.

## Sudo strategy (interactive, secure)

**Do not** enable unrestricted passwordless sudo and **do not** add broad wildcards. **Do not** pass passwords via env/args/files or use `sshpass`.

`deploy/deploy.sh` runs SSH with a TTY for privileged steps (`ssh -t`) so **you enter the sudo password in your terminal** when prompted. The script does **not** check `sudo -n` and does **not** store or log your password.

Options (explicit approval required before changing Pi):

1. **Interactive operator deploy (current design):** run from a terminal with SSH access to `PI_HOST`; answer sudo prompts when they appear. If your SSH session cannot allocate a TTY in your environment, you must run in an interactive shell (not a non-interactive CI runner).
2. **Least-privilege sudoers (narrow, host config):** allow only the exact commands/paths needed (documented in repo history) — review carefully; out of scope to apply here.
3. **Pre-stage privileged steps manually:** higher error risk; not recommended.

**Limitation:** if the Pi requires a password and you cannot provide it interactively, the deploy fails closed. Removing `sudo -n` is necessary but not sufficient alone; privileged remote commands use `ssh -t` so the sudo prompt can be answered in the local TTY.

## Required secrets and GitHub App settings

No real values are stored in this repository. The operator must provision these outside Git.

Runtime environment secrets and sensitive settings in `/etc/jarvis/jarvis.env`:

| Name | Type | Requirement |
|---|---|---|
| `JARVIS_GITHUB_WEBHOOK_SECRET` | secret | High-entropy webhook secret used to verify `X-Hub-Signature-256`; must exactly match the GitHub App webhook secret. |
| `JARVIS_GITHUB_PRIVATE_KEY_PATH` | sensitive path | Absolute path to the GitHub App RSA private key PEM, owned by `jarvis`, mode `0600`. The key content must never be placed in the environment file or repository. |
| `JARVIS_GITHUB_APP_ID` | sensitive identifier | Numeric GitHub App ID. Keep in the protected environment file even though it is not itself a bearer secret. |
| `JARVIS_GITHUB_INSTALLATION_ID` | sensitive identifier | Numeric installation ID for the selected repository installation. |

GitHub App settings eventually required:

- App authentication: RSA private key; JWT algorithm `RS256`.
- Webhook secret: same value as `JARVIS_GITHUB_WEBHOOK_SECRET`.
- Webhook events: `issues`, `pull_request`, `issue_comment`, `workflow_run`, `push`.
- Webhook payload format: JSON.
- Webhook URL: deferred until an explicit exposure plan is approved; the application only binds to `127.0.0.1`.
- Repository access: only explicitly selected repositories.
- Permissions, all read-only:
  - Metadata: read-only
  - Contents: read-only, for commit context
  - Issues: read-only
  - Pull requests: read-only
  - Actions: read-only, for workflow run context
- No write permissions are required or requested.
- API base URL remains `https://api.github.com`; `JARVIS_GITHUB_ALLOWED_API_ORIGINS` must include its origin explicitly.
- Installation token requests use the App JWT against the installation token endpoint only.
- Rotation plan: webhook secret and App private key must be rotatable by operator-controlled files/environment without repository changes.

Required non-secret environment values in the example file:

- `JARVIS_CONFIG=/etc/jarvis/config.toml`
- `JARVIS_HOST=127.0.0.1`
- `JARVIS_PORT=8000`
- `JARVIS_LOG_LEVEL=INFO`
- `JARVIS_DB_PATH=/var/lib/jarvis/jarvis.db`
- `JARVIS_GITHUB_ENABLED=false`
- `JARVIS_GITHUB_WORKER_ENABLED=false`
- `PYTHONDONTWRITEBYTECODE=1`

M7 local analysis values in the example file. AI analysis stays disabled for the initial deployment; enable it only after local Ollama is installed, running on loopback, and validated with a synthetic delivery:

- `JARVIS_AI_ANALYSIS_ENABLED=false`
- `JARVIS_OLLAMA_BASE_URL=http://127.0.0.1:11434`
- `JARVIS_OLLAMA_MODEL=llama3.2:3b`
- `JARVIS_OLLAMA_TIMEOUT_SECONDS=180` for Pi 5 CPU inference
- `JARVIS_OLLAMA_MAX_RESPONSE_BYTES=65536`
- `JARVIS_GITHUB_JOB_LEASE_SECONDS=900` when enabling AI analysis with the 180 second Ollama timeout

File permissions:

- `/etc/jarvis/jarvis.env`: owner `root:jarvis`, mode `0640` or stricter.
- `/etc/jarvis/config.toml`: owner `root:jarvis`, mode `0640` or stricter.
- GitHub private key: owner `jarvis:jarvis`, mode `0600`.
- `/var/lib/jarvis`: owner `jarvis:jarvis`, mode `0750`.
- `/var/backups/jarvis`: owner `root:root`, mode `0700`. Includes `predeploy.tar.gz` (mode `0600`), its checksum `predeploy.tar.gz.sha256` (mode `0600`) and a backup copy of `/etc/systemd/system/jarvis.service` (mode `0600`) when it previously existed.

## Pre-deployment backup

Before running `deploy/deploy.sh`:

1. Confirm the maintenance window and record the exact local commit to be deployed.
2. Take a full disk or image backup outside the Pi if an OS-level change is involved.
3. The script stops the service then **verifies** `systemctl is-active` is false and service not in failed state; aborts if still active/failed. It best-effort checks DB files (`/var/lib/jarvis/jarvis.db*`) with `fuser` if present.
4. The script writes and verifies (under `/var/backups/jarvis/<timestamp>/`, dir `0700`, files `0600`):
   - `predeploy.tar.gz` (contains current `/opt/jarvis` tree including `.venv`, plus `/etc/jarvis`, `/var/lib/jarvis`, and the unit file if present)
   - `predeploy.tar.gz.sha256`
   - `systemd-jarvis-<timestamp>.service.bak` when a previous unit file existed
5. Confirm the checksum on the Pi:
   - `sudo sha256sum -c /var/backups/jarvis/<timestamp>/predeploy.tar.gz.sha256`
6. Copy the backup archive and checksum off the Pi to independent storage (treat as sensitive).
7. Record: `systemctl is-active jarvis`, DB checksums (e.g. `sha256sum /var/lib/jarvis/jarvis.db*` if present), `curl -fsS http://127.0.0.1:8000/status`.

`deploy/deploy.sh` keeps `root` `ReadWritePaths` at `/var/lib/jarvis` only. If the DB path moves, review the unit.

Example manual backup (emergency):

```bash
sudo systemctl stop jarvis
sudo install -d -o root -g root -m 0700 /var/backups/jarvis/manual
sudo tar -C / -czf \
  /var/backups/jarvis/manual/predeploy.tar.gz \
  opt/jarvis etc/jarvis var/lib/jarvis etc/systemd/system/jarvis.service
sudo sha256sum /var/backups/jarvis/manual/predeploy.tar.gz \
  > /var/backups/jarvis/manual/predeploy.tar.gz.sha256
sudo sha256sum -c /var/backups/jarvis/manual/predeploy.tar.gz.sha256
```

## Deployment and migration

Deployment command template, to be run only after explicit approval:

```bash
PI_HOST=<operator-provided-host> JARVIS_DEPLOY_CONFIRM=DEPLOY JARVIS_DISCORD_START=false ./deploy/deploy.sh
```

### Discord start policy (M8.2.3.1)

`JARVIS_DISCORD_START` accepts only `true` or `false` and defaults to `false`.

- `false` (default, safe): the Discord unit is installed but **not enabled**. If it was enabled before deployment, the script disables it. Expected final state is `systemctl is-enabled jarvis-discord` = `disabled` and `systemctl is-active jarvis-discord` = `inactive`. It will not start after a Raspberry Pi reboot.
- `true`: the Discord unit is enabled and started **only after** `jarvis.service` is active and `/health` plus `/status` have passed. Expected final state is `enabled` and `active`.
- `enabled`/`active` describes a unit that is started now and again at boot. `disabled`/`inactive` describes a unit that is present but stopped now and not started at boot.
- Any other value is rejected before preflight checks and before any SSH operation.
- If deployment fails after a backup exists, rollback restores the exact pre-deployment `enabled`/`active` state of both services, including Discord.

### Supported legacy upgrade path to schema 13 (M6.1.8 validated through schema 4)

This is the upgrade path described here for moving the observed production-era Phase 1 or Phase 2 database to the current schema 13.

**Exact legacy starting state (observed on Pi backup `/home/jarvis/backups/jarvis-m6/20261119T184727Z/jarvis.db.backup`, verified locally):**

- SQLite file present at the configured `JARVIS_DB_PATH` (production example: `/var/lib/jarvis/jarvis.db`).
- `PRAGMA integrity_check` = `ok`.
- `PRAGMA user_version` = `1` (recorded from that backup; operators must still record the actual `user_version` before deploy).
- `PRAGMA journal_mode` is typically `wal` after normal app behavior; migration runs under the application's connection settings.
- Tables (non-SQLite internal): only `app_meta`.
- `app_meta` contents include at least: `initialized_by='jarvis-phase-1'`. No `schema_phase` key is required to exist before upgrade.
- No Phase 2 tables/indexes exist yet (`github_events`, `github_jobs`, `github_audit`, and Phase 2 indexes are absent).

**How upgrade is performed (authoritative behavior):**

- The application uses `Database.initialize()` / `jarvis.database.migrator.migrate()` which applies SQL migration files in order by numeric prefix when `target > PRAGMA user_version`. Migration files are applied in transactions per file: on success the file's changes are committed and `PRAGMA user_version` is advanced to that target; on failure the transaction is rolled back and the error is raised (earlier successfully committed migration files remain applied).
- Migrations in this branch: `001_init.sql` (user_version becomes 1 after apply by migrator), `002_github.sql` (creates GitHub tables/indexes, sets `app_meta.schema_phase='2'`), `003_queue_lease.sql` (adds lease columns/indexes, sets `schema_phase='3'`), `004_queue_indexes.sql` (adds indexes, sets `schema_phase='4'`), `005_incident_analysis.sql` (creates incident-analysis table/indexes, sets `schema_phase='5'`), `006_notifications.sql` (creates notification outbox/delivery/audit tables, sets `schema_phase='6'`), `007_discord_hardening.sql` (adds leased delivery claims and persistent Discord command cursors, sets `schema_phase='7'`), `008_web_monitoring.sql` (creates web monitoring tables/indexes, sets `schema_phase='8'`), `009_web_monitoring_leases.sql` (adds monitor lease columns, sets `schema_phase='9'`), `010_web_monitoring_incident_analyses.sql` (creates incident-analysis table/indexes, sets `schema_phase='10'`), `011_notification_delivery_priority.sql` (adds delivery priority, backfills and de-duplicates existing deliveries, adds the unique delivery key, sets `schema_phase='11'`), `012_infra_monitoring.sql` (creates server/network monitoring tables/indexes, sets `schema_phase='12'`), `013_ai_extension.sql` (adds historical context indexes, recurring patterns, trend snapshots, and structured recommendations, sets `schema_phase='13'`).
- `deploy/deploy.sh` stops `jarvis.service` and any installed `jarvis-discord.service`, creates a timestamped backup (including the DB) **before** running the migration validation step, then runs a validation using the staged new code environment (`.venv.next-<timestamp>`) that calls `Database.initialize()` against the live DB and asserts the final state below. **This means the live database may be migrated to the current M8.2.5 schema during that validation step, before the new application virtualenv is promoted and before the units are installed/enabled in the final swap sequence.** If a later deployment step fails after migration has succeeded, the on-disk DB can already be at schema version 13 while the running/installed application code is still an older version — that is an unsupported mixed state.

**Final expected schema state after a successful upgrade:**

- `PRAGMA user_version` = `13`.
- `PRAGMA integrity_check` = `ok`.
- `app_meta` contains `schema_phase='13'` (and preserves pre-existing keys such as `initialized_by='jarvis-phase-1'`).
- All thirteen migration files `001_init.sql`, `002_github.sql`, `003_queue_lease.sql`, `004_queue_indexes.sql`, `005_incident_analysis.sql`, `006_notifications.sql`, `007_discord_hardening.sql`, `008_web_monitoring.sql`, `009_web_monitoring_leases.sql`, `010_web_monitoring_incident_analyses.sql`, `011_notification_delivery_priority.sql`, `012_infra_monitoring.sql`, `013_ai_extension.sql` are present in the installed package's migrations directory.
- Current tables exist: `app_meta`, `github_events`, `github_jobs`, `github_audit`, `github_incident_analyses`, `notification_events`, `notification_deliveries`, `notification_audit`, `discord_command_state`, `infra_targets`, `infra_target_state`, `infra_checks`, `infra_findings`, `infra_audit`, `ai_recurring_patterns`, `ai_trend_snapshots`, `ai_recommendations` (plus SQLite internal objects as normal).

**Recovery implications if migration succeeds but a later deployment step fails:**

- Treat the automatic pre-deploy backup (taken at stop, before migration/rsync/deploy steps that change the deployed app) as the primary restore point for **full rollback** to the pre-upgrade state: restoring that backup's `var/lib/jarvis` (DB) together with matching `opt/jarvis` application files and `/etc/jarvis`/unit state as described in Rollback returns you to a coherent system only if you restore that consistent snapshot set.
- **Restoring only old application code is insufficient after a successful schema upgrade.** The migrated SQLite database (user_version 13, Phase 2 plus M7/M8.1/M8.2.1 tables/columns, `schema_phase='13'`) is not a validated pair with older application code. Starting old code against a schema-13 DB can cause startup failures, runtime errors, or data corruption risks; always restore DB and application code (and config/unit as appropriate) together to a known-matching pair.
- If you must recover after partial deployment: follow the Rollback section carefully. Prefer restoring from the timestamped backup taken by `deploy.sh` for the same deployment attempt when the DB was included in that backup **at the pre-migration snapshot time** (the script backs up before running the migration validation that calls `initialize()`). Confirm checksums before restore.

Manual migration check (reference):

```bash
sudo systemctl stop jarvis
sudo systemctl stop jarvis-discord 2>/dev/null || true
sudo -u jarvis bash -s <<'REMOTE'
set -euo pipefail
set -a
. /etc/jarvis/jarvis.env
set +a
cd /opt/jarvis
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
assert version == 13
assert integrity == "ok"
assert phase == "13"
assert expected <= migrations
print(f"schema_version={version} integrity={integrity} schema_phase={phase}")
connection.close()
PY
REMOTE
```

Expected result:

- `schema_version=13 integrity=ok schema_phase=13`
- all thirteen migration files present in the installed package's migrations directory

## Discord bot (M8.2, template only)

The Discord bot is a separate outbound-only process. It uses the M8.1 outbox through `NotificationEngine`; it does not open a port, does not modify FastAPI configuration, and does not run shell commands or system actions. Slash-command endpoints are not used; the bot polls the configured Discord channel and accepts `!ack <delivery_id>` or `/ack <delivery_id>` only from IDs in `JARVIS_DISCORD_ALLOWED_USER_IDS`.

M8.2.1 uses leased claims (`BEGIN IMMEDIATE`, `state='processing'`, `lease_until`, `worker_id`, `claim_token`) so two workers cannot claim the same delivery; an expired lease is reclaimable and a stale worker cannot overwrite a newer claim. Acknowledgements are accepted only for `sent` deliveries, and the audit row contains the Discord `actor=<user_id>`. Command polling paginates with `after`/`before`, respects HTTP 429 `retry_after`, and stores the cursor in `discord_command_state` so restarts do not replay commands. If Discord accepted a message but the process crashed before storing `message_id`, the adapter scans recent messages for the exact `delivery=<id>` footer and records a `recovered` outcome. Discord provides no idempotency key for message creation, so exactly-once delivery is **not** guaranteed; a duplicate remains possible when reconciliation cannot find the message.

For a later Raspberry Pi deployment, use this exact sequence after the application code is installed and schema version 11 is verified:

1. Install the template unit with `sudo install -m 0644 deploy/jarvis-discord.service /etc/systemd/system/jarvis-discord.service`.
2. Create the private environment file with `sudo install -m 0600 /dev/null /etc/jarvis/discord.env`, then edit it with `sudo -e /etc/jarvis/discord.env` and fill values from `deploy/jarvis-discord.env.example`. Never pass the token as a command-line argument or shell variable.
3. Set ownership and mode with `sudo chown root:jarvis /etc/jarvis/discord.env` and `sudo chmod 0640 /etc/jarvis/discord.env`.
4. Set `JARVIS_DB_PATH=/var/lib/jarvis/jarvis.db`, `JARVIS_DISCORD_CHANNEL_ID`, `JARVIS_DISCORD_ALLOWED_USER_IDS`, `JARVIS_DISCORD_BOT_USER_ID` (optional but recommended for reconciliation) and `JARVIS_DISCORD_BOT_TOKEN` in that file. Leave the `JARVIS_DISCORD_API_BASE_URL` default unset unless Discord changes its official API base URL.
5. Run `sudo systemctl daemon-reload`, then choose the policy explicitly:
   - Safe default (`disabled`/`inactive`, no autorun after reboot): `sudo systemctl disable --now jarvis-discord.service`, then verify `systemctl is-enabled jarvis-discord.service` reports `disabled` and `systemctl is-active jarvis-discord.service` reports `inactive`.
   - Explicit opt-in (`enabled`/`active`, starts after reboot): `sudo systemctl enable --now jarvis-discord.service`, then verify both commands report `enabled` and `active`.
6. Verify with `systemctl status jarvis-discord.service`, `journalctl -u jarvis-discord.service -n 50 --no-pager`, and `/status` for the unchanged API process. Logs must not contain the token.
7. Send a test notification through the existing Notification Core outbox, confirm delivery in the configured channel, then reply with `!ack <delivery_id>` from an allowed Discord user ID and confirm the delivery state becomes `acknowledged`.
8. Before any later deploy or manual DB restore, stop both writers with `sudo systemctl stop jarvis.service` and `sudo systemctl stop jarvis-discord.service`; keep the main `jarvis.service` GitHub/AI flags unchanged.

## Rollback and recovery (M6.1.10)

Use rollback only after stopping both DB writers (`sudo systemctl stop jarvis.service` and `sudo systemctl stop jarvis-discord.service`).

**Preferred (authoritative):** restore the full backup tar from the deployment attempt (`/var/backups/jarvis/<timestamp>/predeploy.tar.gz`) containing pre-deploy `/opt/jarvis` (incl. `.venv`), `/etc/jarvis`, `/var/lib/jarvis`, and both unit snapshots captured by `deploy/deploy.sh`:

```bash
sudo systemctl stop jarvis.service
sudo systemctl stop jarvis-discord.service 2>/dev/null || true
sudo sha256sum -c /var/backups/jarvis/<timestamp>/predeploy.tar.gz.sha256
sudo tar -C / -xzf /var/backups/jarvis/<timestamp>/predeploy.tar.gz
sudo chown -R jarvis:jarvis /opt/jarvis
sudo systemctl daemon-reload
sudo systemctl start jarvis.service
sudo systemctl start jarvis-discord.service 2>/dev/null || true
```

If the DB was migrated to v11 during a failed deploy (validation ran) but you restore an older app tree from backup, **do not run old code against a migrated DB**. Restore the matching backup set (tar includes DB snapshot taken before migration step in practice only if backup happened first; script backs up then migrates). Treat any post-migration failure as high risk: prefer restoring the full backup tar from the same timestamp and verify `PRAGMA integrity_check`, schema version, and that the restored app matches that DB state.

**Interrupted deployment (manual recovery):**
- Inspect: `/opt/jarvis.next-*` (partial staging), `/opt/jarvis.prev-*`, current `/opt/jarvis`, and latest `/var/backups/jarvis/<timestamp>/`.
- If `/opt/jarvis` is missing/corrupt and backup tar exists, restore tar (above). If only staging remains and backup is intact, remove staging (`sudo rm -rf /opt/jarvis.next-*`) and redeploy from a clean tree.
- Always verify `systemctl is-active jarvis` (expect inactive after manual stop) before recovery steps; after recovery verify `/health`, `/status`, and DB integrity.

If the systemd unit was replaced and a unit backup exists (`systemd-jarvis-<timestamp>.service.bak`):

```bash
sudo cp /var/backups/jarvis/systemd-jarvis-<timestamp>.service.bak /etc/systemd/system/jarvis.service
sudo chmod 0644 /etc/systemd/system/jarvis.service
sudo systemctl daemon-reload
```

After rollback, verify `systemctl is-active jarvis`, `/health`, `/status`, and DB consistency with restored code.

## M6.1.9 notes (historical change set)

- `deploy/deploy.sh` stages releases under `/opt/jarvis.next-<timestamp>` and promotes by swapping to `/opt/jarvis`, keeping the previous tree at `/opt/jarvis.prev-<timestamp>` for operator reference (backup tar remains authoritative).
- Ownership/mode preflight accepts `755` in addition to `750` for `/opt/jarvis` and `/var/lib/jarvis` to match observed Pi baselines; tightening remains a separate approved hardening step.
- Full end-to-end remote deploy remains **not executed here** (no Pi/SSH). Mocked/local simulation coverage is documented below; see `docs/DEPLOYMENT_REHEARSAL_M6_1_11.md` for a Pi rehearsal checklist (read-only vs mutating steps).

## Deployment failure simulation (local, mocked)

See `tests/test_deployment_failure_simulation*.py` and `tests/test_deployment_preparation.py`. These validate preflight guards, tar/backup safety patterns, SQLite backup/restore behavior, and script string contracts (no real `ssh`/`systemctl` on Pi). **Pi hardware validation is still required.**

## Post-deployment verification and stability test plan

Immediate verification, within 15 minutes:

1. Confirm service is active and has not restarted unexpectedly:
   - `systemctl status jarvis --no-pager`
   - `systemctl show jarvis -p NRestarts -p ActiveEnterTimestamp`
2. Check health and readiness from loopback:
   - `/health` returns HTTP 200
   - `/status` returns HTTP 200 with healthy database state
3. Check GitHub status without enabling GitHub traffic:
   - `/github/admin/status` returns HTTP 200
   - GitHub enabled is `false` for the initial deployment
4. Verify database:
     - version 11

   - `PRAGMA integrity_check` returns `ok`
   - no unexpected growth in jobs or audit tables
5. Verify file permissions and ownership.
6. Review recent logs for errors, stack traces and redaction failures.

Four-hour stability window:

- No service restarts.
- No repeated SQLite lock or database initialization errors.
- CPU and RAM remain within `MemoryMax=2G` and `CPUQuota=100%`.
- Disk usage has enough headroom for database and backup growth.
- `/status` remains healthy.
- Admin metrics show no unexpected queued/running/dead jobs.
- Logs remain redacted.

Twenty-four-hour soak:

- Repeat health, status and admin checks at regular operator-defined intervals.
- Record uptime, restart count, CPU/RAM/disk and database file size.
- Confirm no unexpected GitHub API calls if GitHub remains disabled.
- Confirm no unauthorized local admin accesses in logs.
- Reboot once and verify `jarvis.service` starts automatically and health returns.

GitHub enablement test, only after exposure and credentials are approved:

- Do not use production repositories for the first enablement test.
- Use one dedicated test repository and signed test deliveries.
- Verify accepted delivery, queued/done job, audit trail, derived metrics and duplicate handling.
- Verify invalid signatures, oversized bodies, malformed JSON and unknown events are rejected.
- Verify no tokens, JWTs, private keys or payload bodies appear in logs or admin responses.

Exit criteria:

- All immediate checks pass.
- Four-hour and 24-hour stability checks show no unexplained restarts, errors or resource growth.
- Backup restore or rollback procedure has been reviewed by the operator.
- GitHub enablement test passes before using any real repository.

## Remaining blockers before production deployment / M6.2 follow-up

- Explicit user approval before any Pi deployment or M6.2 follow-up.
- On-device confirmation of OS release, architecture and Python version.
- Operator-provisioned service user, `/etc/jarvis` files and private key with correct ownership and permissions.
- Approved webhook exposure plan; the current application is loopback-only.
- Real secrets and GitHub App settings provisioned outside the repository by the operator.
- Independent backup copied off the Pi and checksum verified.
- Operator review and acceptance of the corrected deployment script after the final safety findings.
- Operator acceptance of this deployment, verification and rollback plan.
- No permission to perform any of those actions was granted during the local preparation.
