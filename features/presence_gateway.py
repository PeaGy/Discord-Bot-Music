"""HTTP loopback phục vụ Discord presence cho peagy.com.

Caddy (Yui) reverse_proxy `/api/presence*` → `127.0.0.1:8767` **không** strip
path. Gateway mount đúng URI công khai:

- `GET /api/presence/health`
- `GET /api/presence/users/{user_id}`

Chỉ trả user trong allowlist. Token tùy chọn (`PRESENCE_GATEWAY_TOKEN`) — để
trống khi HTML same-origin trên peagy.com; nếu đặt thì bắt header `X-Peto-Token`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from collections import defaultdict, deque

from aiohttp import web
from discord.ext import commands

from features.presence_tracker import (
    ALLOWLIST_IDS,
    PRESENCE_TRACKING_ENABLED,
    PresenceTracker,
)


logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        logger.warning("%s không hợp lệ; dùng mặc định %s", name, default)
        return default


PRESENCE_HOST = os.getenv("PRESENCE_GATEWAY_HOST", "127.0.0.1").strip()
PRESENCE_PORT = _env_int("PRESENCE_GATEWAY_PORT", 8767, 1)
PRESENCE_TOKEN = (os.getenv("PRESENCE_GATEWAY_TOKEN") or "").strip()
MAX_REQUESTS_PER_MINUTE = _env_int("PRESENCE_GATEWAY_MAX_REQUESTS_PER_MINUTE", 60, 1)

_MIN_ID_LEN = 17
_MAX_ID_LEN = 20

_JSON_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class PresenceGateway(commands.Cog):
    """Gateway loopback Lanyard-like cho allowlist presence."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.token = PRESENCE_TOKEN
        self.allowlist = ALLOWLIST_IDS
        self.enabled = PRESENCE_TRACKING_ENABLED
        self.requests: dict[str, deque[float]] = defaultdict(deque)
        self.lock = asyncio.Lock()
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None

    # -- vòng đời -----------------------------------------------------------

    async def cog_load(self) -> None:
        if not self.enabled:
            logger.info(
                "Presence Gateway tắt (PRESENCE_TRACKING_ENABLED=false). "
                "Không mở cổng 8767."
            )
            return

        if PRESENCE_HOST not in {"127.0.0.1", "::1", "localhost"}:
            self.enabled = False
            logger.error(
                "Presence Gateway từ chối mở trên host %s — chỉ cho phép loopback.",
                PRESENCE_HOST,
            )
            return

        app = web.Application(client_max_size=1024)
        app.router.add_get("/api/presence/health", self._health)
        app.router.add_get("/api/presence/users/{user_id}", self._user)
        self.runner = web.AppRunner(app, access_log=None, handle_signals=False)
        try:
            await self.runner.setup()
            self.site = web.TCPSite(
                self.runner,
                host=PRESENCE_HOST,
                port=PRESENCE_PORT,
                shutdown_timeout=10,
            )
            await self.site.start()
        except Exception:
            self.enabled = False
            if self.runner:
                await self.runner.cleanup()
            self.runner = None
            self.site = None
            logger.exception(
                "Không thể mở Presence Gateway tại http://%s:%s",
                PRESENCE_HOST,
                PRESENCE_PORT,
            )
            return

        auth_mode = "token" if self.token else "open-loopback"
        logger.info(
            "Presence Gateway sẵn sàng (%s): http://%s:%s/api/presence/…",
            auth_mode,
            PRESENCE_HOST,
            PRESENCE_PORT,
        )

    async def cog_unload(self) -> None:
        if self.runner:
            await self.runner.cleanup()
        self.runner = None
        self.site = None

    # -- tiện ích -----------------------------------------------------------

    def _tracker(self) -> PresenceTracker | None:
        cog = self.bot.get_cog("PresenceTracker")
        return cog if isinstance(cog, PresenceTracker) else None

    @staticmethod
    def _error(status: int, message: str, *, code: str | None = None) -> web.Response:
        body: dict[str, object] = {"success": False, "error": message}
        if code:
            body["code"] = code
        return web.json_response(body, status=status, headers=_JSON_HEADERS)

    def _authorized(self, request: web.Request) -> bool:
        # Không đặt token = HTML peagy.com gọi same-origin không cần secret.
        if not self.token:
            return True
        supplied = request.headers.get("X-Peto-Token", "")
        if not supplied:
            return False
        return secrets.compare_digest(supplied, self.token)

    async def _rate_limited(self, request: web.Request) -> bool:
        key = request.remote or "unknown"
        now = time.monotonic()
        async with self.lock:
            bucket = self.requests[key]
            while bucket and now - bucket[0] > 60:
                bucket.popleft()
            if len(bucket) >= MAX_REQUESTS_PER_MINUTE:
                return True
            bucket.append(now)
        return False

    @staticmethod
    def _parse_user_id(raw: str) -> int | None:
        if not raw.isdigit() or not (_MIN_ID_LEN <= len(raw) <= _MAX_ID_LEN):
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    # -- route --------------------------------------------------------------

    async def _health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "service": "peto-presence-gateway",
                "allowlist_size": len(self.allowlist),
            },
            headers=_JSON_HEADERS,
        )

    async def _user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            logger.warning("Presence Gateway từ chối một yêu cầu không hợp lệ.")
            return self._error(401, "unauthorized", code="unauthorized")

        if await self._rate_limited(request):
            return self._error(429, "rate limited", code="rate_limited")

        user_id = self._parse_user_id(request.match_info.get("user_id", ""))
        if user_id is None:
            return self._error(400, "user_id không hợp lệ", code="bad_user_id")

        if user_id not in self.allowlist:
            return self._error(404, "not found", code="not_found")

        tracker = self._tracker()
        snapshot = tracker.get_snapshot(user_id) if tracker is not None else None
        if snapshot is None:
            return self._error(
                404,
                "presence chưa có (chờ event hoặc Presence Intent)",
                code="not_ready",
            )

        return web.json_response(
            {"success": True, "data": snapshot},
            headers=_JSON_HEADERS,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PresenceGateway(bot))
