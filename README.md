# JARVIS – Local Development (M7–M8.2.5)

JARVIS is a personal monitoring assistant designed for a Raspberry Pi 5. This branch contains the Phase 1/Phase 2 foundation plus local M7–M8.2.5 work: GitHub webhook ingestion, a durable queue, a background worker, read-only context fetching, local AI incident analysis, a notification outbox and an outbound-only Discord text bot.

GitHub support, AI analysis and Discord are disabled by default. GitHub monitoring and local AI incident analysis are implemented in code; web/server/network monitoring, repair automation, Telegram and M6 runtime work are not implemented. M6.1 prepared deployment documentation only, and M7–M8.2.5 added the incident-analysis and notification code locally; Pi deployment has not been executed.

## Requirements

- Python 3.11 or newer
- Windows and Linux are both supported for development and tests

## Local setup

```bash
python3 -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
python -m pip install -e ".[dev]"
```

For exact, reproducible versions use the lock files instead. `requirements-dev.lock.txt` includes runtime and test packages; `requirements.lock.txt` is runtime-only and is what deployment uses:

```bash
python -m pip install -r requirements-dev.lock.txt
python -m pip install --no-deps -e .
```

Run the checks:

```bash
python -m pytest
ruff check .
```

Run the application:

```bash
python -m jarvis.main --config config/config.toml
```

With no `--config` argument the app uses `config/config.toml` if present, otherwise built-in defaults. Override individual values with environment variables:

```bash
JARVIS_PORT=8001 JARVIS_LOG_LEVEL=DEBUG python -m jarvis.main
```

Then open `http://127.0.0.1:8000/health` or `/status`.

## Configuration

Precedence is:

1. Built-in defaults
2. Values from `config.toml` (see `config/config.example.toml`)
3. Environment variables

Non-secret values may be placed in `config.toml`. GitHub secrets must come only from a protected environment file or the process environment:

- `JARVIS_GITHUB_ENABLED`
- `JARVIS_GITHUB_WORKER_ENABLED`
- `JARVIS_GITHUB_APP_ID`
- `JARVIS_GITHUB_INSTALLATION_ID`
- `JARVIS_GITHUB_PRIVATE_KEY_PATH`
- `JARVIS_GITHUB_WEBHOOK_SECRET`
- `JARVIS_GITHUB_WEBHOOK_MAX_BYTES`
- `JARVIS_GITHUB_API_BASE_URL`
- `JARVIS_GITHUB_API_TIMEOUT_SECONDS`
- `JARVIS_GITHUB_ALLOWED_API_ORIGINS`
- `JARVIS_GITHUB_QUEUE_POLL_SECONDS`
- `JARVIS_GITHUB_JOB_LEASE_SECONDS`
- `JARVIS_GITHUB_RETRY_BASE_SECONDS`
- `JARVIS_GITHUB_RETRY_MAX_SECONDS`
- `JARVIS_GITHUB_MAX_ATTEMPTS`

The worker requires `JARVIS_GITHUB_ENABLED=true`, a positive app ID and installation ID, an RSA private key path, and a webhook secret. Startup fails closed if the worker is enabled without valid credentials. The bind host is validated as a loopback IP address; non-loopback hosts and hostnames are rejected. With the worker enabled, `github_job_lease_seconds` must be at least four times `github_api_timeout_seconds` plus five seconds so a job cannot expire during bounded API calls.

## GitHub flow

1. `POST /webhooks/github` verifies the HMAC signature, enforces a body-size limit and validates the delivery ID, event name and payload shape. Deeply nested JSON is rejected as invalid rather than raising `RecursionError`.
2. Accepted deliveries are stored atomically with an initial queue job. Replays are ignored; only one `duplicate_delivery` audit row is kept per delivery so repeated signed replays cannot grow the audit table without bound.
3. The worker claims jobs under a SQLite lease, renews the lease while a handler runs, recovers leases lost after a crash and retries transient failures with bounded backoff. GitHub `Retry-After`, `X-RateLimit-Reset-After` and `X-RateLimit-Reset` are respected and clamped to 24 hours. Permanent context errors dead-letter immediately.
4. The handler supports `issues`, `pull_request`, `issue_comment`, `workflow_run` and `push`. Other events are ignored safely. Deleted branches are treated as context without a GitHub commit request.
5. Context is fetched only through read-only GitHub API endpoints and is kept transient in process memory. Webhook payload text is stored for deterministic processing; tokens, JWTs, private keys and authorization headers are never stored or logged.
6. Installation IDs are checked against the payload, the stored delivery and the configured installation. Audit details, error messages and log records are sanitized and redacted.

The handler receives only the configured installation ID, database and API client; it never receives `Settings` or credentials.

Graceful shutdown and cancellation release a running job back to `queued` without consuming an attempt or applying backoff. An expired lease is recovered by the atomic claim path and consumes an attempt. Ownership is fenced by job ID, worker ID, attempt number and lock timestamp, so late heartbeats or completions from an old owner cannot affect a reclaimed job.

## API

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check; returns status and version |
| `GET /status` | Readiness check; returns uptime, database state and CPU/RAM/disk usage |
| `POST /webhooks/github` | GitHub webhook ingestion; disabled by default |
| `GET /github/admin/status` | Local-only GitHub status, schema readiness, derived metrics and queue timing |
| `GET /github/admin/events` | Local-only paginated webhook delivery metadata |
| `GET /github/admin/jobs` | Local-only paginated queue job state |
| `GET /github/admin/audit` | Local-only paginated sanitized audit events |

`/status` returns HTTP 503 if the database has not been initialized. Admin endpoints return HTTP 503 with a generic message if the current schema or database is unavailable; internal database error text is logged by type only. Admin query parameters are strictly validated and pages are limited to 100 items. Webhook payloads are never returned. `/github/admin/status` also reports worker ID, queue settings, event/audit breakdowns and the age of the oldest queued/running job.

## Database

The SQLite file is created on startup at `JARVIS_DB_PATH` (default `data/jarvis.db`). Migrations live in `src/jarvis/database/migrations` and are applied once, tracked by SQLite's `user_version`. Running startup twice is safe. Phase 2 added durable webhook events, jobs and audit tables, queue lease columns, and indexes for claim, audit-filter and duplicate-delivery queries. M7 adds local incident-analysis persistence in `github_incident_analyses`. M8.1 adds the notification outbox, delivery records and audit tables. M8.2 adds a separate outbound-only Discord process that reads the same outbox. M8.2.1 adds leased atomic delivery claims, guarded acknowledgements, persistent command cursors and best-effort Discord reconciliation; exactly-once delivery is not guaranteed. The current schema version is 7, and M8.2.5 reliability hardening is included in the code and tests.

## Deployment (template only)

`deploy/` contains systemd units, example environment files, a hardened deployment script and `deploy/README.md` with compatibility, backup, migration, rollback, secret and stability plans for the current M7–M8.2.5 code. The Discord bot is a separate process with its own environment file; its token is never part of the API configuration. These are templates and have not been executed for Phase 2, M6.1, M7, M8.2, M8.2.1 or M8.2.5:

- Application: `/opt/jarvis`
- Persistent data: `/var/lib/jarvis`
- Configuration and environment: `/etc/jarvis`

Before using them on the Pi:

1. Install Debian 13 with Python 3.13, `python3-venv`, `python3-pip`, `rsync`, `tar` and `curl`. The script verifies these prerequisites but does not apt-install them.
2. Create the `jarvis` system user, make `/opt/jarvis` writable by it and confirm the SSH account can answer interactive `sudo` prompts through a TTY (`ssh -t`); the deploy script does not use `sudo -n` or passwordless sudo.
3. Copy `config/config.example.toml` to `/etc/jarvis/config.toml` and `deploy/jarvis.env.example` to `/etc/jarvis/jarvis.env`.
4. Set both files to `root:jarvis` with mode `0640` so the service user can read them.
5. Run `PI_HOST=<operator-provided-host> JARVIS_DEPLOY_CONFIRM=DEPLOY ./deploy/deploy.sh`.

See `deploy/README.md` for backups, migrations, rollback, required secrets, GitHub App settings and stability checks.

No credentials are included; secrets belong only in the protected environment file.

## Security notes

- No credentials, tokens or keys are included in this repository.
- `.gitignore` excludes environment files, keys, databases, virtual environments and caches.
- The systemd unit uses a dedicated user and restricts write access to the data directory.
- The API accepts only loopback bind IPs; external access is not part of the supported local or deployment setup.
- Uvicorn proxy-header rewriting is disabled so the local-admin check uses the real socket peer.
- Admin endpoints use the peer address only, reject `Forwarded`, `X-Forwarded-*`, `X-Real-IP` and are hidden from OpenAPI/docs.
- GitHub API calls are GET-only except installation token creation, origin-checked and restricted to a fixed set of read-only endpoints. Cross-origin redirects are rejected.
- Token values are restricted to installation token endpoints and never logged. Log records are redacted as a defense-in-depth layer.
- Audit and error fields are character-filtered and redacted before exposure through admin endpoints.

## Testing and validation

Run all local checks:

```bash
python -m pytest
python -m pytest tests/integration -q
ruff check .
git diff --check
```

`tests/integration` uses a temporary SQLite database, generated RSA keys, deterministic fixtures and a mocked HTTP opener. It verifies the complete webhook → signature → database → queue → worker → handler → API client → audit path for pushes, pull requests, issues, issue comments and workflow runs. It also covers duplicates, invalid signatures, malformed JSON, missing repositories, deleted branches and unexpected API failures. No production repository, real GitHub API call or Pi host is used.

Queue/worker tests cover stale lease recovery, heartbeat renewal, ownership fencing, concurrent workers, handler retries, permanent failures, cancellation, graceful shutdown and repeated shutdown. Webhook tests cover deep JSON nesting and replayed-audit growth. Auth/API tests cover rate-limit reset headers, malformed response objects, oversized bodies, unsafe identifiers, redirect rejection and token validation.

## Observability

Logging uses the `jarvis` namespace and key/value-style event fields. A logging filter redacts token-like values, JWT-like values, private-key blocks, authorization headers and password/token assignments before records reach the stream handler. Administrative status exposes only derived, sanitized information: database health, schema readiness, worker state, queue settings, event/audit breakdowns and job age. Database errors return generic HTTP 503 responses and are logged by error type only.

## Performance baseline

A synthetic local benchmark on a temporary SQLite database with 1,000 deliveries, 1,000 jobs and 1,000 audit rows produced:

- Database size: about 790 KiB
- 100 atomic job claims: about 0.93 s total
- 100 paginated job listings: about 0.15 s total
- 100 paginated audit listings: about 0.13 s total
- Resource sampling remained available; CPU/RAM/disk values are host-dependent

These are development-host measurements, not Pi performance guarantees. Migration 004 adds indexes used by claim, audit-filter and duplicate-delivery queries.

## Known limitations

- One worker is supported per process; multiple processes can safely claim jobs, but no cross-process metrics aggregation is implemented.
- Metrics are derived from SQLite at request time rather than exported as counters to a metrics backend.
- GitHub context is transient by design and is lost on restart; only delivery records, jobs and audit metadata are durable.
- The service accepts only loopback bind addresses and is not a public webhook receiver.
- Real GitHub webhook delivery requires an explicit, separately approved exposure plan; this branch does not create one.

## Manual checklist before Pi deployment

1. Run the full test suite, integration suite, Ruff and `git diff --check` on a clean tree.
2. Confirm GitHub support remains disabled in the default configuration and no secret values are committed.
3. Generate a dedicated RSA private key and webhook secret outside the repository; set file permissions to owner-only.
4. Configure the GitHub App with read-only webhook/event and repository metadata permissions only.
5. Set `JARVIS_GITHUB_*` values through the protected environment file or process environment, never `config.toml`.
6. Keep `host` as a loopback IP; do not add a reverse proxy or proxy-header path.
7. Start the app on loopback and check `/health`, `/status` and `/github/admin/status`.
8. Exercise only local signed fixtures unless real GitHub access has been explicitly approved.
9. Confirm admin responses and logs contain no tokens, JWTs, private keys or webhook payload bodies.
10. Record the final local commit and confirm any remote state only after separate approval; do not push without explicit authorization.
