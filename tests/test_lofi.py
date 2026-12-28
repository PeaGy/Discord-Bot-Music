import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import bot as bot_module
from commands.play import Play
from music import lofi
from music.state import get_guild_state, remove_guild_state


BOT_ID, GUILD_ID, LOFI_ID, ROOM_ID = 1, 77, 500, 600


class FakeVoice:
    def __init__(self, guild, channel):
        self.guild, self.channel = guild, channel
        self.connected, self.playing, self.paused = True, False, False
        self.after = None
        self.played = []

    def is_connected(self): return self.connected
    def is_playing(self): return self.playing
    def is_paused(self): return self.paused

    def play(self, source, after):
        self.playing, self.after = True, after
        self.played.append(source)

    def pause(self): self.playing, self.paused = False, True
    def resume(self): self.playing, self.paused = True, False

    def finish(self):
        self.playing = False
        self.after(None)

    def stop(self): self.playing = self.paused = False

    async def disconnect(self, force=False):
        self.stop()
        self.connected = False
        self.channel.voice_states.pop(BOT_ID, None)
        self.guild.voice_client = None


class FakeChannel:
    def __init__(self, guild, channel_id):
        self.guild, self.id = guild, channel_id
        self.name, self.mention = f"room-{channel_id}", f"<#{channel_id}>"
        self.voice_states = {}
        self.statuses = []
        self.connect_error = None
        self.can_set_status = True

    def permissions_for(self, _member):
        return SimpleNamespace(set_voice_channel_status=self.can_set_status)

    async def edit(self, status): self.statuses.append(status)

    async def connect(self, **_options):
        if self.connect_error:
            raise self.connect_error
        if self.guild.voice_client is not None:
            raise discord.ClientException("Already connected to a voice channel.")
        self.guild.voice_client = FakeVoice(self.guild, self)
        self.voice_states[BOT_ID] = object()
        return self.guild.voice_client


class LofiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.write_library(3)
        self.guild = SimpleNamespace(id=GUILD_ID, voice_client=None, me=object(), get_member=lambda _id: None)
        self.lofi, self.room = FakeChannel(self.guild, LOFI_ID), FakeChannel(self.guild, ROOM_ID)
        self.bot = SimpleNamespace(
            user=SimpleNamespace(id=BOT_ID),
            get_channel=lambda channel_id: {LOFI_ID: self.lofi, ROOM_ID: self.room}.get(channel_id),
            get_guild=lambda _id: self.guild,
        )
        self.station = lofi.LofiStation(self.bot, LOFI_ID, self.folder)
        lofi.set_station(self.station)
        self.addCleanup(lofi.set_station, None)
        remove_guild_state(GUILD_ID)
        self.addCleanup(remove_guild_state, GUILD_ID)
        self.now = 1000.0
        for target, value in ((f"{lofi.__name__}._open_cached_opus", lambda path: path.name),
                              (f"{lofi.__name__}.time", SimpleNamespace(monotonic=lambda: self.now))):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_library(self, count):
        items = [{"file": f"{n}.opus", "title": f"Bài {n}", "artist": "Miku"} for n in range(count)]
        for item in items:
            (self.folder / item["file"]).write_bytes(b"x")
        (self.folder / "library.json").write_text(json.dumps(items), encoding="utf-8")

    async def tick(self, seconds=0):
        self.now += seconds
        await self.station.tick()
        await asyncio.sleep(0)

    @property
    def vc(self): return self.guild.voice_client

    async def start_lofi(self):
        self.lofi.voice_states[9] = object()
        await self.tick()
        self.assertTrue(self.vc.is_playing())

    async def request(self, channel):
        """Một lệnh nhạc: giành Peto, vào kênh và bắt đầu phát."""
        self.assertIsNone(await lofi.claim_voice(self.guild))
        channel.voice_states[8] = object()
        vc = await channel.connect()
        vc.play("yêu cầu", after=lambda _error: None)
        return vc

    async def test_plays_every_track_once_before_repeating_and_shows_the_name(self):
        await self.start_lofi()
        for _ in range(5):
            self.now += 200
            self.vc.finish()
            await asyncio.sleep(0)
            await self.tick()
        played = self.vc.played
        self.assertEqual(len(set(played[:3])), 3)
        self.assertEqual(len(set(played[3:])), 3)
        self.assertNotEqual(played[2], played[3])
        self.assertEqual(self.lofi.statuses[0], f"🎧 Bài {played[0][0]} – Miku")
        self.assertEqual(len(self.lofi.statuses), 6)

    async def test_pauses_without_listeners_and_resumes_the_same_track(self):
        await self.tick()
        self.assertFalse(self.vc.is_playing())
        await self.start_lofi()
        self.lofi.voice_states.pop(9)
        await self.tick()
        self.assertTrue(self.vc.is_paused())
        self.lofi.voice_states[9] = object()
        await self.tick()
        self.assertTrue(self.vc.is_playing())
        self.assertEqual(len(self.vc.played), 1)

    async def test_other_bots_do_not_count_as_listeners(self):
        self.guild.get_member = lambda user_id: SimpleNamespace(bot=user_id == 9)
        self.lofi.voice_states[9] = object()
        await self.tick()
        self.assertFalse(self.vc.is_playing())

    async def test_commands_do_not_see_lofi_as_requested_music(self):
        await self.start_lofi()
        self.assertIsNone(lofi.user_voice(self.guild))
        self.assertIsNotNone(self.vc)
        other = SimpleNamespace(id=2, voice_client="khác")
        self.assertEqual(lofi.user_voice(other), "khác")
        self.assertEqual(await lofi.claim_voice(other), "khác")
        self.assertTrue(self.vc.is_playing())

    async def test_request_moves_peto_and_lofi_waits_for_it(self):
        await self.start_lofi()
        self.assertIsNone(await lofi.claim_voice(self.guild))
        self.assertIsNone(self.vc)
        self.assertIsNone(self.lofi.statuses[-1])
        await self.tick(5)
        self.assertIsNone(self.vc, "lofi không được chen vào lúc lệnh đang vào kênh")
        vc = await self.request(self.room)
        await self.tick(600)
        self.assertIs(self.vc, vc)
        self.assertIs(lofi.user_voice(self.guild), vc)

    async def test_failed_request_gives_the_channel_back(self):
        await self.start_lofi()
        await lofi.claim_voice(self.guild)
        await self.tick(lofi.RESERVE_SECONDS + 1)
        self.assertEqual(self.vc.channel.id, LOFI_ID)

    async def test_returns_after_stop(self):
        await self.start_lofi()
        vc = await self.request(self.room)
        await vc.disconnect()
        lofi.release_voice(self.guild)
        self.assertTrue(self.station.wake.is_set())
        await self.tick()
        self.assertEqual(self.vc.channel.id, LOFI_ID)
        self.assertTrue(self.station.active)

    async def test_leaves_an_empty_room_after_a_minute(self):
        await self.start_lofi()
        vc = await self.request(self.room)
        get_guild_state(self.guild).queue.append({"title": "x"})
        self.room.voice_states.pop(8)
        await self.tick()
        await self.tick(30)
        self.room.voice_states[8] = object()
        await self.tick(5)
        self.room.voice_states.pop(8)
        await self.tick(5)
        await self.tick(59)
        self.assertIs(self.vc, vc)
        await self.tick(2)
        self.assertIsNone(self.vc)
        self.assertFalse(get_guild_state(self.guild).queue)
        await self.tick()
        self.assertEqual(self.vc.channel.id, LOFI_ID)

    async def test_finished_request_inside_lofi_channel_resumes_quickly(self):
        await self.start_lofi()
        vc = await self.request(self.lofi)
        await self.tick()
        vc.playing = False
        state = get_guild_state(self.guild)
        state.idle_task = asyncio.create_task(asyncio.sleep(60))
        self.addCleanup(state.cancel_idle_task)
        await self.tick()
        self.assertIs(self.vc, vc)
        state.always_on = True
        await self.tick(20)
        self.assertIs(self.vc, vc)
        state.always_on = False
        await self.tick()
        await self.tick(lofi.SAME_CHANNEL_IDLE_SECONDS + 1)
        await self.tick()
        self.assertTrue(self.station.active)
        self.assertTrue(self.vc.is_playing())

    async def test_finished_request_elsewhere_keeps_the_normal_idle_timer(self):
        await self.start_lofi()
        vc = await self.request(self.room)
        vc.playing = False
        state = get_guild_state(self.guild)
        state.idle_task = asyncio.create_task(asyncio.sleep(60))
        self.addCleanup(state.cancel_idle_task)
        await self.tick()
        await self.tick(170)
        self.assertIs(self.vc, vc)

    async def test_returns_when_dragged_or_kicked(self):
        await self.start_lofi()
        self.vc.channel = self.room
        await self.tick()
        self.assertIsNone(self.vc)
        await self.tick()
        self.assertEqual(self.vc.channel.id, LOFI_ID)
        await self.vc.disconnect()
        await self.tick()
        self.assertEqual(self.vc.channel.id, LOFI_ID)

    async def test_connect_failure_backs_off(self):
        self.lofi.connect_error = discord.ClientException("x")
        with self.assertLogs(lofi.logger, "WARNING"):
            await self.tick()
        self.assertFalse(self.station.active)
        self.lofi.connect_error = None
        await self.tick(5)
        self.assertIsNone(self.vc)
        await self.tick(lofi.RETRY_SECONDS)
        self.assertIsNotNone(self.vc)

    async def test_request_during_lofi_connect_wins(self):
        entered, proceed = asyncio.Event(), asyncio.Event()
        real_connect = self.lofi.connect

        async def slow_connect(**options):
            entered.set()
            await proceed.wait()
            return await real_connect(**options)

        self.lofi.connect = slow_connect
        joining = asyncio.create_task(self.station.tick())
        await entered.wait()
        self.assertIsNone(lofi.user_voice(self.guild))
        claim = asyncio.create_task(lofi.claim_voice(self.guild))
        await asyncio.sleep(0)
        proceed.set()
        await asyncio.gather(joining, claim)
        self.assertIsNone(self.vc)
        self.assertFalse(self.station.active)

    async def test_empty_library_or_missing_permission_is_harmless(self):
        self.lofi.can_set_status = False
        await self.start_lofi()
        self.assertEqual(self.lofi.statuses, [])
        await self.station.close()
        self.assertIsNone(self.vc)
        (self.folder / "library.json").unlink()
        self.station._deck.clear()
        with self.assertLogs(lofi.logger, "WARNING"):
            await self.tick()
        self.assertIsNone(self.vc)

    async def test_broken_track_does_not_spin(self):
        await self.start_lofi()
        self.vc.finish()
        await asyncio.sleep(0)
        await self.tick()
        self.assertEqual(len(self.vc.played), 1)
        await self.tick(6)
        self.assertEqual(len(self.vc.played), 2)

    async def test_play_takes_peto_out_of_lofi(self):
        await self.start_lofi()
        self.room.voice_states[8] = object()
        interaction = SimpleNamespace(
            guild=self.guild, channel=object(),
            user=SimpleNamespace(id=8, voice=SimpleNamespace(channel=self.room),
                                 display_avatar=SimpleNamespace(url="https://example.test/a.png")),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        )
        song = {"title": "Bài", "url": "https://example.test/x", "duration": 10}
        with patch("commands.play.resolve_song", return_value=song), \
                patch("commands.play.play_next", AsyncMock()) as play_next:
            await Play(self.bot)._play(interaction, "bài", front=False)
        self.assertEqual(self.vc.channel.id, ROOM_ID)
        self.assertIs(play_next.await_args.args[1], self.vc)
        self.assertEqual(len(get_guild_state(self.guild).queue), 1)

    async def test_play_outside_voice_does_not_interrupt_lofi(self):
        await self.start_lofi()
        interaction = SimpleNamespace(
            guild=self.guild, user=SimpleNamespace(voice=None),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        )
        await Play(self.bot)._play(interaction, "bài", front=False)
        self.assertTrue(self.vc.is_playing())

    async def test_bot_keeps_autoplay_choice_when_lofi_gives_way(self):
        await self.start_lofi()
        state = get_guild_state(self.guild)
        state.autoplay = True
        me = SimpleNamespace(guild=self.guild)
        left = SimpleNamespace(channel=None)
        fake_bot = MagicMock(user=me)
        await bot_module.MusicBot.on_voice_state_update(fake_bot, me, SimpleNamespace(channel=self.lofi), left)
        self.assertTrue(state.autoplay)
        self.station.active = False
        await bot_module.MusicBot.on_voice_state_update(fake_bot, me, SimpleNamespace(channel=self.room), left)
        self.assertFalse(state.autoplay)


class MusicCommandRoutingTests(unittest.TestCase):
    def test_commands_ask_lofi_before_touching_the_voice_client(self):
        # latency đo kết nối thật; connect chỉ đọc lại khi Discord báo đã nối rồi.
        allowed = {"latency.py": 1, "connect.py": 1}
        for path in Path("commands").glob("*.py"):
            with self.subTest(path.name):
                count = path.read_text(encoding="utf-8").count("guild.voice_client")
                self.assertEqual(count, allowed.get(path.name, 0))


if __name__ == "__main__":
    unittest.main()
