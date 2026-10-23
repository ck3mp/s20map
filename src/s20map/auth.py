"""HTTP basic auth for the whole app, as pure ASGI middleware so static files are covered too.

Credentials come from Settings: APP_AUTH_USER plus either APP_AUTH_PASSWORD (compared in
constant time) or APP_AUTH_PASSWORD_HASH (bcrypt). Verified credentials are remembered for
a few minutes so bcrypt is not paid on every request. Failures are delayed slightly.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import secrets
import time

import bcrypt
from starlette.types import ASGIApp, Receive, Scope, Send

from s20map.config import Settings

log = logging.getLogger(__name__)

REALM = "s20map"
OPEN_PATHS = {"/api/health"}
VERIFIED_TTL = 300.0
FAILURE_DELAY = 0.75


class BasicAuthMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self._verified: dict[str, float] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.settings.app_auth_disabled or scope["path"] in OPEN_PATHS:
            await self.app(scope, receive, send)
            return

        header = next((v for k, v in scope.get("headers", []) if k == b"authorization"), b"")
        if await self.authorised(header):
            await self.app(scope, receive, send)
            return

        await asyncio.sleep(FAILURE_DELAY)
        body = b"authentication required"
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"www-authenticate", f'Basic realm="{REALM}", charset="UTF-8"'.encode()),
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def authorised(self, header: bytes) -> bool:
        if not header.lower().startswith(b"basic "):
            return False
        try:
            user, _, password = base64.b64decode(header[6:].strip()).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            return False

        key = hashlib.sha256(header).hexdigest()
        if self._verified.get(key, 0.0) > time.time():
            return True

        ok = await self.check(user, password)
        if ok:
            self._verified[key] = time.time() + VERIFIED_TTL
        return ok

    async def check(self, user: str, password: str) -> bool:
        settings = self.settings
        if not settings.app_auth_user:
            return False
        user_ok = secrets.compare_digest(user.encode(), settings.app_auth_user.encode())
        if settings.app_auth_password_hash is not None:
            hashed = settings.app_auth_password_hash.get_secret_value().encode()
            try:
                password_ok = await asyncio.to_thread(bcrypt.checkpw, password.encode(), hashed)
            except ValueError:
                log.error("APP_AUTH_PASSWORD_HASH is not a valid bcrypt hash")
                return False
        elif settings.app_auth_password is not None:
            password_ok = secrets.compare_digest(
                password.encode(), settings.app_auth_password.get_secret_value().encode()
            )
        else:
            return False
        return user_ok and password_ok


def hash_password(password: str) -> str:
    """Helper for operators: `python -m s20map hash` prints a bcrypt hash for APP_AUTH_PASSWORD_HASH."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()
