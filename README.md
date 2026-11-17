# JARVIS – Phase 1 Foundation

JARVIS is a personal monitoring assistant designed for a Raspberry Pi 5. This repository currently contains **Phase 1 only**: configuration, logging, SQLite initialization, a minimal FastAPI application and deployment templates.

GitHub, Telegram, AI, monitoring and repair functionality are deliberately not implemented yet.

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
3. Environment variables `JARVIS_APP_NAME`, `JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_LOG_LEVEL`, `JARVIS_DB_PATH`, `JARVIS_CONFIG`

Copy `config/config.example.toml` to `config/config.toml` to customize non-secret settings. Secrets are not part of Phase 1; when introduced they will be read only from protected environment files, never from source.

## API

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check; returns status and version |
| `GET /status` | Readiness check; returns uptime, database state and CPU/RAM/disk usage |

`/status` returns HTTP 503 if the database has not been initialized.

## Database

The SQLite file is created on startup at `JARVIS_DB_PATH` (default `data/jarvis.db`). Migrations live in `src/jarvis/database/migrations` and are applied once, tracked by SQLite's `user_version`. Running startup twice is safe.

## Deployment (template only)

`deploy/` contains a systemd unit, an example environment file and an SSH-based deployment script. These are templates and have not been executed:

- Application: `/opt/jarvis`
- Persistent data: `/var/lib/jarvis`
- Configuration and environment: `/etc/jarvis`

Before using them on the Pi:

1. Create the `jarvis` system user and confirm the SSH account can run `sudo` non-interactively.
2. Copy `config/config.example.toml` to `/etc/jarvis/config.toml` and `deploy/jarvis.env.example` to `/etc/jarvis/jarvis.env`.
3. Restrict both files with `sudo chmod 600 /etc/jarvis/*`.
4. Run `PI_HOST=<user@pi> ./deploy/deploy.sh`. The script installs `python3-venv` and `python3-pip` through apt if `ensurepip` is missing.

No credentials are included; any future secrets belong only in the protected environment file.

## Security notes

- No credentials, tokens or keys are included in this repository.
- `.gitignore` excludes environment files, keys, databases, virtual environments and caches.
- The systemd unit uses a dedicated user and restricts write access to the data directory.
- The API binds to `127.0.0.1` by default; external access is not part of Phase 1.
