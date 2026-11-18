# JARVIS – Phase 2 Development

JARVIS is a personal monitoring assistant designed for a Raspberry Pi 5. This branch contains the Phase 1 foundation plus local Phase 2 work for GitHub webhook ingestion, a durable queue, a background worker, read-only context fetching and read-only administrative endpoints.

GitHub support is disabled by default. Telegram, AI, monitoring, repair functionality and M6 are not implemented. Pi deployment is unchanged and has not been executed for Phase 2.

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

The worker requires `JARVIS_GITHUB_ENABLED=true`, a positive app ID and installation ID, an RSA private key path, and a webhook secret. Startup fails closed if the worker is enabled without valid credentials.

## GitHub flow

1. `POST /webhooks/github` verifies the HMAC signature, enforces a body-size limit and validates the delivery ID, event name and payload shape.
2. Accepted deliveries are stored atomically with an initial queue job. Duplicate delivery IDs are ignored and audited.
3. The worker claims jobs under a SQLite lease, recovers expired leases and retries failures with bounded backoff. GitHub `Retry-After` values are respected and clamped to 24 hours.
4. The handler supports `issues`, `pull_request`, `issue_comment`, `workflow_run` and `push`. Other events are ignored safely.
5. Context is fetched only through read-only GitHub API endpoints and is kept transient in process memory. No webhook payload, token, JWT, private key or authorization header is stored.
6. Installation IDs are checked against the payload, the stored delivery and the configured installation. Audit details and error messages are sanitized and redacted.

The handler receives only the configured installation ID, database and API client; it never receives `Settings` or credentials.

## API

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check; returns status and version |
| `GET /status` | Readiness check; returns uptime, database state and CPU/RAM/disk usage |
| `POST /webhooks/github` | GitHub webhook ingestion; disabled by default |
| `GET /github/admin/status` | Local-only GitHub status, schema readiness and queue counts |
| `GET /github/admin/events` | Local-only paginated webhook delivery metadata |
| `GET /github/admin/jobs` | Local-only paginated queue job state |
| `GET /github/admin/audit` | Local-only paginated sanitized audit events |

`/status` returns HTTP 503 if the database has not been initialized. Admin endpoints return HTTP 503 if the Phase 2 schema is unavailable. Admin query parameters are strictly validated and pages are limited to 100 items. Webhook payloads are never returned.

## Database

The SQLite file is created on startup at `JARVIS_DB_PATH` (default `data/jarvis.db`). Migrations live in `src/jarvis/database/migrations` and are applied once, tracked by SQLite's `user_version`. Running startup twice is safe. Phase 2 adds durable webhook events, jobs and audit tables and queue lease columns.

## Deployment (template only)

`deploy/` contains a systemd unit, an example environment file and an SSH-based deployment script. These are templates and have not been executed for Phase 2:

- Application: `/opt/jarvis`
- Persistent data: `/var/lib/jarvis`
- Configuration and environment: `/etc/jarvis`

Before using them on the Pi:

1. Create the `jarvis` system user and confirm the SSH account can run `sudo` non-interactively.
2. Copy `config/config.example.toml` to `/etc/jarvis/config.toml` and `deploy/jarvis.env.example` to `/etc/jarvis/jarvis.env`.
3. Restrict both files with `sudo chmod 600 /etc/jarvis/*`.
4. Run `PI_HOST=<user@pi> ./deploy/deploy.sh`. The script installs `python3-venv` and `python3-pip` through apt if `ensurepip` is missing.

No credentials are included; secrets belong only in the protected environment file.

## Security notes

- No credentials, tokens or keys are included in this repository.
- `.gitignore` excludes environment files, keys, databases, virtual environments and caches.
- The systemd unit uses a dedicated user and restricts write access to the data directory.
- The API binds to `127.0.0.1` by default; external access is not part of Phase 1 or Phase 2.
- Uvicorn proxy-header rewriting is disabled so the local-admin check uses the real socket peer.
- Admin endpoints use the peer address only; `X-Forwarded-For` is ignored and hidden from OpenAPI/docs.
- GitHub API calls are GET-only, origin-checked and restricted to a fixed set of read-only endpoints.
- Token values are restricted to installation token endpoints and never logged.
- Audit and error fields are character-filtered and redacted before exposure through admin endpoints.
