"""App factory and process entry point."""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.staticfiles import StaticFiles

from s20map import __version__, api
from s20map.auth import BasicAuthMiddleware, hash_password
from s20map.config import Settings
from s20map.service import MapService, ServiceError, VersionConflict
from s20map.switchbot.client import SwitchBotError

log = logging.getLogger("s20map")
STATIC_DIR = Path(__file__).parent / "static"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'"
    ),
    "Cache-Control": "no-store",
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response


def create_app(settings: Settings | None = None, service: MapService | None = None) -> FastAPI:
    settings = settings or Settings()
    if not settings.auth_enabled and not settings.app_auth_disabled:
        raise RuntimeError(
            "Set APP_AUTH_USER and APP_AUTH_PASSWORD (or APP_AUTH_PASSWORD_HASH), "
            "or APP_AUTH_DISABLED=true for a LAN-only deployment."
        )
    if settings.app_auth_disabled:
        log.warning("authentication is DISABLED; anyone who can reach this port can edit the map")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.service = service or MapService(settings)
        yield
        await app.state.service.close()

    app = FastAPI(
        title="s20map",
        version=__version__,
        lifespan=lifespan,
        root_path=settings.app_root_path,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(api.router)
    app.add_exception_handler(VersionConflict, api.version_conflict_handler)
    app.add_exception_handler(ServiceError, api.service_error_handler)
    app.add_exception_handler(SwitchBotError, api.switchbot_error_handler)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(BasicAuthMiddleware, settings=settings)
    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


def cli(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["hash"]:
        import getpass

        print(hash_password(argv[1] if len(argv) > 1 else getpass.getpass("password: ")))
        return

    settings = Settings()
    logging.basicConfig(
        level=settings.app_log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per cloud call is noise
    logging.getLogger("botocore").setLevel(logging.WARNING)
    uvicorn.run(
        create_app(settings),
        host=settings.app_host,
        port=settings.app_port,
        proxy_headers=True,
        forwarded_allow_ips=settings.app_forwarded_allow_ips,
        log_level=settings.app_log_level,
    )


if __name__ == "__main__":
    cli()
