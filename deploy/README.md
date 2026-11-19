# M6.1 Production Preparation

This directory contains deployment templates only. M6.1 did not contact, inspect or modify the Raspberry Pi and did not configure real GitHub credentials.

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

## Deployment script audit

Findings from the previous `deploy/deploy.sh`:

- Critical: `rsync --delete` could remove local-only files under `/opt/jarvis`.
- High: deployment proceeded without a backup or migration verification.
- High: service restart happened before schema validation.
- Medium: no confirmation guard, so an accidental invocation could target production.
- Medium: no branch or working-tree checks.
- Medium: no target OS, architecture, Python or service-account validation.
- Medium: dependencies were installed into the live virtual environment, leaving no safe rollback venv.
- Medium: source builds were allowed if a wheel was unavailable.
- Low: `/etc/jarvis` was referenced by the service but not prepared consistently.
- Low: no explicit exclusion of `config.toml`, PEM files or key files from rsync.

Changes made:

- Removed `rsync --delete`.
- Added `JARVIS_DEPLOY_CONFIRM=DEPLOY` guard.
- Rejects `master`, `main` and dirty working trees.
- Uses `bash -s` heredocs for remote compound commands so `set -euo pipefail` and quoting are preserved.
- Verifies Debian 13, aarch64, Python 3.13, `ensurepip`, the `jarvis` user and required remote tools.
- Requires passwordless sudo, `/etc/jarvis/jarvis.env` and `/etc/jarvis/config.toml` readable by `jarvis`.
- Verifies ownership and mode of `/opt/jarvis` and `/var/lib/jarvis` are `jarvis:jarvis` and `750`.
- Backs up the existing systemd unit file when present and attempts to restore it if a later step fails.
- Stops the service before taking a timestamped, checksummed backup and verifies the checksum.
- Excludes virtual environments, local config, environment files, databases and key material from rsync and backup archives.
- Runs rsync, dependency installation, migration and venv swap as `jarvis`, avoiding root-owned database files.
- Installs dependencies into `.venv.next` with `--only-binary=:all:`, verifies import, then swaps the venv after migration validation.
- Asserts schema version 4, `integrity_check=ok`, schema phase 4 and installed migration files before swapping the venv.
- Enables and starts the service, then verifies `systemctl is-active`, `/health` and `/status` from loopback.
- Leaves the service stopped with a clear error message if a later step fails; rollback instructions must then be followed.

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
- `JARVIS_GITHUB_ENABLED=false` until explicitly approved
- `JARVIS_GITHUB_WORKER_ENABLED=false` until explicitly approved
- `PYTHONDONTWRITEBYTECODE=1`

File permissions:

- `/etc/jarvis/jarvis.env`: owner `root:jarvis`, mode `0640` or stricter.
- `/etc/jarvis/config.toml`: owner `root:jarvis`, mode `0640` or stricter.
- GitHub private key: owner `jarvis:jarvis`, mode `0600`.
- `/var/lib/jarvis`: owner `jarvis:jarvis`, mode `0750`.
- `/var/backups/jarvis`: owner `root:root`, mode `0700`. Includes `predeploy.tar.gz`, its checksum and a backup copy of `/etc/systemd/system/jarvis.service` when it previously existed.

## Pre-deployment backup

Before running `deploy/deploy.sh`:

1. Confirm the maintenance window and record the exact local commit to be deployed.
2. Take a full disk or image backup outside the Pi if an OS-level change is involved.
3. The script stops the service before taking the automatic backup.
4. The script writes and verifies:
   - `/var/backups/jarvis/<timestamp>/predeploy.tar.gz`
   - `/var/backups/jarvis/<timestamp>/predeploy.tar.gz.sha256`
   - `/var/backups/jarvis/systemd-jarvis-<timestamp>.service.bak` when a previous unit file existed
5. Confirm the checksum on the Pi before proceeding:
   - `sudo sha256sum -c /var/backups/jarvis/<timestamp>/predeploy.tar.gz.sha256`
6. Copy the backup archive and checksum off the Pi to independent storage.
7. Record the pre-deployment service state, database version and commit hash:
   - `systemctl is-active jarvis`
   - `sha256sum /var/lib/jarvis/jarvis.db*`
   - `curl -fsS http://127.0.0.1:8000/status`

`deploy/deploy.sh` keeps `root` `ReadWritePaths` at `/var/lib/jarvis` only and drops no capabilities. That is intentional because the service runs as `jarvis`; if the database location ever moves outside `/var/lib/jarvis`, the service unit must be reviewed.

Example manual backup command for an emergency snapshot:

```bash
sudo systemctl stop jarvis
sudo install -d -o root -g root -m 0700 /var/backups/jarvis/manual
sudo tar -C / --exclude='opt/jarvis/.venv*' -czf \
  /var/backups/jarvis/manual/predeploy.tar.gz \
  etc/jarvis var/lib/jarvis opt/jarvis etc/systemd/system/jarvis.service
sudo sha256sum /var/backups/jarvis/manual/predeploy.tar.gz \
  > /var/backups/jarvis/manual/predeploy.tar.gz.sha256
sudo sha256sum -c /var/backups/jarvis/manual/predeploy.tar.gz.sha256
```

## Deployment and migration

Deployment command template, to be run only after explicit approval:

```bash
PI_HOST=<operator-provided-host> JARVIS_DEPLOY_CONFIRM=DEPLOY ./deploy/deploy.sh
```

The script performs the migration while the service is stopped. Manual migration check after deployment:

```bash
sudo systemctl stop jarvis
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
}
assert version == 4
assert integrity == "ok"
assert phase == "4"
assert expected <= migrations
print(f"schema_version={version} integrity={integrity} schema_phase={phase}")
connection.close()
PY
REMOTE
sudo systemctl start jarvis
```

Expected result:

- `schema_version=4 integrity=ok schema_phase=4`
- all four migration files present in the installed package's migrations directory

## Rollback

Use rollback only after stopping the service.

Application-only rollback, when the database schema is unchanged and version remains 4:

```bash
sudo systemctl stop jarvis
sudo -u jarvis bash -s <<'REMOTE'
set -euo pipefail
cd /opt/jarvis
if [[ -d .venv ]]; then mv .venv .venv.failed; fi
if [[ -d .venv.previous-<timestamp> ]]; then mv .venv.previous-<timestamp> .venv; fi
REMOTE
sudo tar -C / --exclude='opt/jarvis/.venv*' -xzf \
  /var/backups/jarvis/<timestamp>/predeploy.tar.gz opt/jarvis
sudo systemctl daemon-reload
sudo systemctl start jarvis
```

Full rollback, including database/configuration:

```bash
sudo systemctl stop jarvis
sudo sha256sum -c /var/backups/jarvis/<timestamp>/predeploy.tar.gz.sha256
sudo tar -C / --exclude='opt/jarvis/.venv*' -xzf \
  /var/backups/jarvis/<timestamp>/predeploy.tar.gz \
  etc/jarvis var/lib/jarvis opt/jarvis etc/systemd/system/jarvis.service
sudo -u jarvis bash -s <<'REMOTE'
set -euo pipefail
cd /opt/jarvis
if [[ -d .venv ]]; then mv .venv .venv.failed; fi
if [[ -d .venv.previous-<timestamp> ]]; then mv .venv.previous-<timestamp> .venv; fi
REMOTE
sudo systemctl daemon-reload
sudo systemctl start jarvis
```

If no matching `.venv.previous-<timestamp>` exists, rebuild the environment as `jarvis` with `python3 -m venv .venv` and install `requirements.lock.txt` plus the package wheel/source before starting the service.

If `deploy/deploy.sh` recorded a systemd unit backup, restore it explicitly when needed:

```bash
sudo cp /var/backups/jarvis/systemd-jarvis-<timestamp>.service.bak \
  /etc/systemd/system/jarvis.service
sudo chmod 0644 /etc/systemd/system/jarvis.service
sudo systemctl daemon-reload
```

After any rollback, verify:

- `systemctl is-active jarvis`
- `curl -fsS http://127.0.0.1:8000/health`
- `curl -fsS http://127.0.0.1:8000/status`
- database version is 4 or the known previous version
- logs contain no secret values

A rollback to a pre-v4 database is valid only together with the matching pre-v4 application code and restored database files.

## M6.1.5 – Deployment failure simulation and recovery validation (local)

**Environment:** simulated locally on this development machine using temporary directories and mocked/subprocess checks. **No** Raspberry Pi access, **no** SSH, **no** real GitHub traffic/credentials, **no** production changes.

### Simulated failure scenarios and observed behavior (from automated tests)

| Stage / scenario (simulated) | What was simulated | Result |
|---|---|---|
| Preflight: missing `JARVIS_DEPLOY_CONFIRM` | Run `deploy.sh` from a clean temp git repo (non-master) without env var | **Pass (by design):** exits non-zero; message indicates confirmation required. (Covered by `tests/test_deployment_failure_simulation2.py::test_preflight_requires_confirm`) |
| Preflight: branch `master` | Temp git repo on `master`, clean tree | **Pass:** exits non-zero with “refusing deployment from branch master”. (`test_preflight_rejects_master_branch`) |
| Preflight: dirty working tree | Temp git repo on allowed branch with uncommitted change | **Pass:** exits non-zero with “refusing deployment from a dirty working tree”. (`test_preflight_rejects_dirty_tree`) |
| Rollback file ops: venv swap then restore | Temp dirs: `.venv` + `.venv.next` → move old to `.venv.previous-*`, move next to `.venv`, then simulate failure by moving failed `.venv` aside and restoring previous | **Pass:** previous `.venv` content restored (`marker_old`), failed venv preserved as `.venv.failed` (`marker_new`). (`tests/test_deployment_failure_simulation.py::test_rollback_restores_previous_venv_and_unit_from_backup_dir`) |
| Rollback file ops: systemd unit restore | Temp `etc/systemd/system/jarvis.service` overwritten; backup copy restored from temp backup path | **Pass:** unit content restored from backup copy. (`test_rollback_restores_unit_file_from_backup_copy`) |
| Backup content safety (tar exclude) | Temp tree with `.venv/` and data files; `tar` with `--exclude='opt/jarvis/.venv*'` | **Pass:** archive contains app/data files only; no `.venv` entries. (`test_backup_tar_excludes_venv_dirs`) |
| SQLite WAL backup/restore + integrity | In-memory/temp SQLite with WAL, tables (`app_meta`, `github_events`, `github_jobs`), checkpoint, `sqlite3.Connection.backup`, restore to new file | **Pass:** `PRAGMA integrity_check` ok before/after; row counts and `schema_phase=4` preserved. (`test_sqlite_wal_backup_restore_and_integrity`) |
| SQLite corruption recovery (file-level) | Overwrite live DB with invalid bytes, restore by copying known-good backup | **Pass:** integrity ok, data intact after restore. (`test_sqlite_restore_after_simulated_corruption_replaced_by_backup`) |

### Not fully simulated on a real Pi (reviewed only / mocked boundaries)

- Real `ssh`/`sudo`/`systemctl`/`rsync` execution against a Raspberry Pi. The production `deploy.sh` flow is **not** executed end-to-end here; only preflight guards and isolated filesystem/SQLite behaviors are tested.
- Live service stop/start timing, `systemctl is-active` flapping, real `curl` against the running app, and actual `daemon-reload` side effects on a host.
- True concurrent writers during a crash mid-write (WAL) beyond normal API usage patterns; tested checkpoint + backup API + file restore.
- Real permission/ownership on the Pi (`chown`/`chmod` results) except static checks in `tests/test_deployment_preparation.py` for script/unit strings and documented expectations.

### SQLite backup assessment (current implementation)

- `deploy/deploy.sh` uses **stop-first** then creates a tarball of selected paths (excluding `.venv*`) and verifies a SHA-256 checksum. This is **operationally safer than hot backups** but is **not** equivalent to SQLite’s online/consistent backup API for a live DB file that might be touched unexpectedly.
- Automated checks in this repo validate: (a) tar excludes venvs, (b) SQLite `backup()` API copies a consistent snapshot in-process and restored DB passes `integrity_check` and preserves representative rows. **Recommendation:** for production hardening, prefer `sqlite3` online backup (or `VACUUM INTO`/`.backup` via a controlled step) taken **after** `systemctl stop jarvis` (or under an exclusive lock) instead of relying solely on copying files in a tar while assuming quiescence; if tar is retained, document “service must be stopped” as mandatory (already stated) and consider adding an explicit `sqlite3 ... ".backup ..."` step in the runbook before tar for defense in depth. **Current M6.1.5 evidence does not prove Pi behavior**—only local behavior.

### Deployment recovery checklist (operator)

Before deploy:
- [ ] On approved branch (not `master`/`main`), clean `git status --porcelain`.
- [ ] `JARVIS_DEPLOY_CONFIRM=DEPLOY` set intentionally.
- [ ] Off-Pi backup plan and independent storage identified.

After deploy script success:
- [ ] `systemctl is-active jarvis` OK.
- [ ] `GET http://127.0.0.1:8000/health` and `/status` OK.
- [ ] DB: schema v4, `integrity_check ok`, phase 4, migration files present (script does this; optionally re-run manual check).

If deploy fails mid-way:
- [ ] Note the failure point and that service may be stopped (by design). Do **not** start service until rollback/repair path chosen.
- [ ] Use backup checksum + tar restore + venv restore procedure above; restore unit backup if applicable.
- [ ] Verify health/status and DB integrity after recovery.

If rollback performed:
- [ ] Confirm which venv is active (`.venv` vs restored `previous-*`) and service logs are clean of secrets.
- [ ] Record incident: commit, backup timestamp, reason.

### Known limitations

- No automated end-to-end test runs the full remote `deploy.sh` against a fake SSH target; coverage is static guards + local file/SQLite simulations.
- `ERR` trap unit-restore behavior in `deploy.sh` depends on shell/remote quoting and the moment of failure; operators must still follow documented manual rollback.
- No production safety claim is made from mocked/local tests alone.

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
   - version 4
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

## Remaining blockers before M6.2

- Explicit user approval to start M6.2.
- On-device confirmation of OS release, architecture and Python version.
- Operator-provisioned service user, `/etc/jarvis` files and private key with correct ownership and permissions.
- Approved webhook exposure plan; the current application is loopback-only.
- Real secrets and GitHub App settings provisioned outside the repository by the operator.
- Independent backup copied off the Pi and checksum verified.
- Operator review and acceptance of the corrected deployment script after the final safety findings.
- Operator acceptance of this deployment, verification and rollback plan.
- No permission to perform any of those actions was granted during M6.1.
