import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
import discord

from features.presence_tracker import (
    AppIconResolver,
    PresenceTracker,
    asset_image_url,
    build_snapshot,
    extract_spotify,
    parse_allowlist,
    serialize_activity,
)


PEAGY_ID = 447975972147298305


def make_tracker(*, enabled: bool = True, allowlist: frozenset[int] | None = None) -> PresenceTracker:
    tracker = PresenceTracker.__new__(PresenceTracker)
    tracker.bot = SimpleNamespace(
        intents=SimpleNamespace(presences=True, members=True),
    )
    tracker.enabled = enabled
    tracker.allowlist = allowlist if allowlist is not None else frozenset({PEAGY_ID})
    tracker.snapshots = {}
    return tracker


def make_member(
    *,
    user_id: int = PEAGY_ID,
    status: discord.Status = discord.Status.online,
    raw_status: str = "online",
    activities: list | None = None,
    desktop=discord.Status.online,
    mobile=discord.Status.offline,
    web=discord.Status.offline,
    name: str = "peagykyo",
    global_name: str = "PeagyKyo",
    avatar_key: str | None = "abc123",
) -> SimpleNamespace:
    avatar = SimpleNamespace(key=avatar_key) if avatar_key else None
    return SimpleNamespace(
        id=user_id,
        status=status,
        raw_status=raw_status,
        activities=tuple(activities or ()),
        desktop_status=desktop,
        mobile_status=mobile,
        web_status=web,
        name=name,
        global_name=global_name,
        avatar=avatar,
    )


class ParseAllowlistTests(unittest.TestCase):
    def test_parses_comma_and_space(self):
        ids = parse_allowlist(f"{PEAGY_ID}, 123456789012345678")
        self.assertEqual(ids, frozenset({PEAGY_ID, 123456789012345678}))

    def test_rejects_garbage(self):
        self.assertEqual(parse_allowlist("abc, 12, 0"), frozenset())


class SerializeTests(unittest.TestCase):
    def test_serialize_game_activity(self):
        activity = SimpleNamespace(
            name="Minecraft",
            type=discord.ActivityType.playing,
            state=None,
            details=None,
            url=None,
            application_id=None,
            timestamps=None,
            assets=None,
        )
        payload = serialize_activity(activity)
        self.assertEqual(payload["name"], "Minecraft")
        self.assertEqual(payload["type"], int(discord.ActivityType.playing))

    def test_extract_spotify_from_discord_spotify(self):
        start_ms = int(datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)
        end_ms = int(datetime(2026, 12, 1, 8, 3, tzinfo=timezone.utc).timestamp() * 1000)
        activity = discord.Spotify(
            id="spotify:1",
            name="Spotify",
            type=2,
            state="Artist",
            details="Song",
            timestamps={"start": start_ms, "end": end_ms},
            assets={"large_image": "spotify:albumcover", "large_text": "Album"},
            party={"id": "spotify:party"},
            sync_id="track123",
            session_id="sess",
            flags=48,
            created_at=start_ms,
        )
        spotify = extract_spotify([activity])
        self.assertIsNotNone(spotify)
        assert spotify is not None
        self.assertEqual(spotify["song"], "Song")
        self.assertEqual(spotify["artist"], "Artist")
        self.assertEqual(spotify["track_id"], "track123")
        self.assertEqual(spotify["album"], "Album")
        self.assertEqual(spotify["timestamps"]["start"], start_ms)

    def test_serialize_activity_keeps_dict_timestamps_and_assets(self):
        # discord.py lưu timestamps/assets dạng dict; trước đây bị bỏ mất.
        start_ms = int(datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)
        activity = discord.Activity(
            name="Genshin Impact",
            type=0,
            application_id=762434991303950386,
            timestamps={"start": start_ms},
            assets={"large_image": "1234567890", "large_text": "Teyvat", "small_image": "mp:external/abc/x.png"},
        )
        payload = serialize_activity(activity)
        self.assertEqual(payload["timestamps"], {"start": start_ms})
        self.assertEqual(payload["assets"]["large_text"], "Teyvat")
        self.assertEqual(
            payload["assets"]["large_image_url"],
            "https://cdn.discordapp.com/app-assets/762434991303950386/1234567890.png",
        )
        self.assertEqual(payload["assets"]["small_image_url"], "https://media.discordapp.net/external/abc/x.png")

    def test_serialize_detected_game_has_start(self):
        start_ms = int(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc).timestamp() * 1000)
        activity = discord.Activity(name="ROBLOX", type=0, application_id=363445589247131668, timestamps={"start": start_ms})
        payload = serialize_activity(activity)
        self.assertEqual(payload["application_id"], "363445589247131668")
        self.assertEqual(payload["timestamps"]["start"], start_ms)
        self.assertNotIn("assets", payload)

    def test_serialize_discord_game_start_property(self):
        # discord.Game không có thuộc tính timestamps, chỉ có property start.
        start_ms = int(datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
        game = discord.Game(name="Umamusume", timestamps={"start": start_ms})
        self.assertFalse(hasattr(game, "timestamps"))
        payload = serialize_activity(game)
        self.assertEqual(payload["timestamps"]["start"], start_ms)

    def test_asset_image_url_prefixes(self):
        self.assertEqual(asset_image_url("spotify:abc"), "https://i.scdn.co/image/abc")
        self.assertEqual(asset_image_url("youtube:vid"), "https://i.ytimg.com/vi/vid/hqdefault.jpg")
        self.assertIsNone(asset_image_url("123"))
        self.assertIsNone(asset_image_url(None))

    def test_build_snapshot_shape(self):
        member = make_member()
        snapshot = build_snapshot(member)
        self.assertEqual(snapshot["discord_status"], "online")
        self.assertTrue(snapshot["active_on_discord_desktop"])
        self.assertFalse(snapshot["active_on_discord_mobile"])
        self.assertEqual(snapshot["discord_user"]["id"], str(PEAGY_ID))
        self.assertEqual(snapshot["discord_user"]["username"], "peagykyo")
        self.assertIsNone(snapshot["spotify"])
        self.assertIn("T", snapshot["updated_at"])


class PresenceTrackerTests(unittest.IsolatedAsyncioTestCase):
    async def test_ignores_non_allowlisted(self):
        tracker = make_tracker()
        other = make_member(user_id=999999999999999999)
        await tracker.on_presence_update(other, other)
        self.assertEqual(tracker.snapshots, {})

    async def test_stores_allowlisted_snapshot(self):
        tracker = make_tracker()
        member = make_member(raw_status="idle", status=discord.Status.idle)
        await tracker.on_presence_update(member, member)
        snap = tracker.get_snapshot(PEAGY_ID)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap["discord_status"], "idle")

    async def test_disabled_tracker_stores_nothing(self):
        tracker = make_tracker(enabled=False)
        member = make_member()
        await tracker.on_presence_update(member, member)
        self.assertIsNone(tracker.get_snapshot(PEAGY_ID))

    async def test_attaches_app_icon_for_detected_game(self):
        calls = []

        async def fake_fetch(app_id):
            calls.append(app_id)
            return {"id": app_id, "icon": "f00dcafe"}

        tracker = make_tracker()
        tracker.icons = AppIconResolver(fetch=fake_fetch)
        roblox = discord.Activity(name="ROBLOX", type=0, application_id=363445589247131668)
        member = make_member(activities=[roblox])
        await tracker.on_presence_update(member, member)
        await tracker.on_presence_update(member, member)
        snap = tracker.get_snapshot(PEAGY_ID)
        assert snap is not None
        self.assertEqual(
            snap["activities"][0]["icon_url"],
            "https://cdn.discordapp.com/app-icons/363445589247131668/f00dcafe.png?size=128",
        )
        self.assertEqual(calls, ["363445589247131668"])  # cache: chỉ tra một lần

    async def test_icon_lookup_failure_is_cached_and_harmless(self):
        calls = []

        async def broken_fetch(app_id):
            calls.append(app_id)
            raise OSError("network down")

        resolver = AppIconResolver(fetch=broken_fetch)
        self.assertIsNone(await resolver.lookup("363445589247131668"))
        self.assertIsNone(await resolver.lookup("363445589247131668"))
        self.assertIsNone(await resolver.lookup("not-a-number"))
        self.assertEqual(len(calls), 1)

    async def test_attach_skips_activity_with_rich_image(self):
        async def fake_fetch(app_id):
            raise AssertionError("không được tra khi đã có ảnh")

        snapshot = {"activities": [{"application_id": "1", "assets": {"large_image_url": "https://x/y.png"}}]}
        await AppIconResolver(fetch=fake_fetch).attach(snapshot)
        self.assertNotIn("icon_url", snapshot["activities"][0])

    async def test_setup_hook_exists(self):
        import features.presence_tracker as module

        self.assertTrue(callable(module.setup))


if __name__ == "__main__":
    unittest.main()
