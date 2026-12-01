import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
import discord

from features.presence_tracker import (
    PresenceTracker,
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

    async def test_setup_hook_exists(self):
        import features.presence_tracker as module

        self.assertTrue(callable(module.setup))


if __name__ == "__main__":
    unittest.main()
