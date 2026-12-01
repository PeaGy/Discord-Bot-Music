import asyncio
import json
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

from features.presence_gateway import PresenceGateway
from features.presence_tracker import PresenceTracker


PEAGY_ID = "447975972147298305"
TOKEN = "presence-token-test"


def make_tracker_cog(*, snapshot: dict | None = None) -> PresenceTracker:
    tracker = PresenceTracker.__new__(PresenceTracker)
    tracker.bot = SimpleNamespace()
    tracker.enabled = True
    tracker.allowlist = frozenset({int(PEAGY_ID)})
    tracker.snapshots = {}
    if snapshot is not None:
        tracker.snapshots[int(PEAGY_ID)] = snapshot
    return tracker


def make_gateway(
    *,
    token: str = "",
    allowlist: frozenset[int] | None = None,
    tracker: PresenceTracker | None = None,
    enabled: bool = True,
) -> PresenceGateway:
    gateway = PresenceGateway.__new__(PresenceGateway)
    gateway.bot = SimpleNamespace(
        get_cog=lambda name: tracker if name == "PresenceTracker" else None,
    )
    gateway.token = token
    gateway.allowlist = allowlist if allowlist is not None else frozenset({int(PEAGY_ID)})
    gateway.enabled = enabled
    gateway.requests = defaultdict(deque)
    gateway.lock = asyncio.Lock()
    gateway.runner = None
    gateway.site = None
    return gateway


def make_request(
    *,
    user_id: str = PEAGY_ID,
    token: str | None = None,
    remote: str = "127.0.0.1",
) -> web.Request:
    headers = {}
    if token is not None:
        headers["X-Peto-Token"] = token
    return SimpleNamespace(
        headers=headers,
        match_info={"user_id": user_id},
        remote=remote,
    )


def _payload(response: web.Response) -> dict:
    return json.loads(response.body.decode("utf-8"))


class PresenceGatewayLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_gateway_opens_no_port(self):
        gateway = make_gateway(enabled=False)
        with patch("features.presence_gateway.PRESENCE_TRACKING_ENABLED", False):
            # cog_load đọc self.enabled đã set False
            await gateway.cog_load()
        self.assertFalse(gateway.enabled)
        self.assertIsNone(gateway.site)
        self.assertIsNone(gateway.runner)

    async def test_non_loopback_host_refuses_to_start(self):
        gateway = make_gateway()
        with patch("features.presence_gateway.PRESENCE_HOST", "0.0.0.0"):
            await gateway.cog_load()
        self.assertFalse(gateway.enabled)
        self.assertIsNone(gateway.site)


class PresenceGatewayAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_mode_allows_requests_without_token(self):
        snap = {"discord_status": "online", "activities": []}
        gateway = make_gateway(token="", tracker=make_tracker_cog(snapshot=snap))
        response = await gateway._user(make_request())
        self.assertEqual(response.status, 200)
        self.assertTrue(_payload(response)["success"])

    async def test_token_mode_rejects_missing_or_wrong(self):
        snap = {"discord_status": "online"}
        gateway = make_gateway(token=TOKEN, tracker=make_tracker_cog(snapshot=snap))
        missing = await gateway._user(make_request())
        wrong = await gateway._user(make_request(token="sai"))
        self.assertEqual(missing.status, 401)
        self.assertEqual(wrong.status, 401)

    async def test_token_mode_accepts_matching_header(self):
        snap = {"discord_status": "dnd"}
        gateway = make_gateway(token=TOKEN, tracker=make_tracker_cog(snapshot=snap))
        response = await gateway._user(make_request(token=TOKEN))
        self.assertEqual(response.status, 200)
        self.assertEqual(_payload(response)["data"]["discord_status"], "dnd")


class PresenceGatewayReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_ok(self):
        response = await make_gateway()._health(make_request())
        body = _payload(response)
        self.assertEqual(response.status, 200)
        self.assertEqual(body["service"], "peto-presence-gateway")
        self.assertEqual(body["status"], "ok")

    async def test_non_allowlisted_is_404(self):
        gateway = make_gateway(tracker=make_tracker_cog())
        response = await gateway._user(make_request(user_id="123456789012345678"))
        self.assertEqual(response.status, 404)
        self.assertFalse(_payload(response)["success"])

    async def test_allowlisted_without_snapshot_is_404_not_ready(self):
        gateway = make_gateway(tracker=make_tracker_cog(snapshot=None))
        response = await gateway._user(make_request())
        self.assertEqual(response.status, 404)
        self.assertEqual(_payload(response)["code"], "not_ready")

    async def test_invalid_user_ids(self):
        gateway = make_gateway()
        for raw in ["", "abc", "12", "0" * 21]:
            with self.subTest(raw=raw):
                response = await gateway._user(make_request(user_id=raw))
                self.assertEqual(response.status, 400)

    async def test_rate_limit(self):
        snap = {"discord_status": "online"}
        gateway = make_gateway(tracker=make_tracker_cog(snapshot=snap))
        with patch("features.presence_gateway.MAX_REQUESTS_PER_MINUTE", 3):
            statuses = [
                (await gateway._user(make_request())).status for _ in range(5)
            ]
        self.assertEqual(statuses[:3], [200, 200, 200])
        self.assertEqual(statuses[3:], [429, 429])

    async def test_routes_use_api_presence_prefix(self):
        """Caddy reverse_proxy /api/presence* không strip — route phải khớp URI công khai."""
        import inspect

        import features.presence_gateway as module

        source = inspect.getsource(module)
        self.assertIn('"/api/presence/health"', source)
        self.assertIn('"/api/presence/users/{user_id}"', source)
        self.assertNotIn('add_get("/health"', source)
        self.assertNotIn('add_get("/v1/', source)

    async def test_setup_hook_exists(self):
        import features.presence_gateway as module

        self.assertTrue(callable(module.setup))


class BotIntentContractTests(unittest.TestCase):
    def test_bot_enables_presences_with_flag(self):
        # Đọc file thay vì import bot (config.py đòi DISCORD_TOKEN).
        from pathlib import Path

        source = Path("bot.py").read_text(encoding="utf-8")
        self.assertIn("PRESENCE_TRACKING_ENABLED", source)
        self.assertIn("intents.presences", source)
        # Presence bật thì Members cũng phải bật nếu Welcome tắt.
        self.assertIn("presence_enabled", source)
        self.assertIn("welcome_enabled or presence_enabled", source)


if __name__ == "__main__":
    unittest.main()
