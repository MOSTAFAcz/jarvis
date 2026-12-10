"""FastAPI application factory and local entry point."""

from __future__ import annotations

import argparse
from dataclasses import replace
from functools import partial
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from jarvis import __version__
from jarvis.api.router import router as api_router
from jarvis.core.config import Settings, get_settings, load_settings
from jarvis.core.lifecycle import lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application; settings can be injected for tests."""
    settings = settings or get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=partial(lifespan, settings=settings),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(api_router)
    return app


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the JARVIS API locally")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.toml")
    parser.add_argument("--host", default=None, help="Override the bind address")
    parser.add_argument("--port", type=int, default=None, help="Override the port")
    return parser.parse_args()


def main() -> None:
    """Run the service with uvicorn."""
    args = _parse_args()
    settings = load_settings(config_path=args.config)
    overrides: dict[str, object] = {}
    if args.host is not None:
        overrides["host"] = args.host
    if args.port is not None:
        overrides["port"] = args.port
    if overrides:
        settings = replace(settings, **overrides)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
