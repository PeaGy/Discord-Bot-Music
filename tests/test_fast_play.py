"""/play không đợi Discord, và chuyển sang SoundCloud ngay khi proxy YouTube tắt."""

import asyncio
import socket
import unittest
from collections import deque
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import cache_manager
import music.long_audio as long_audio
import music.player as player
import music.resolver as resolver
import music.source_fallback as source_fallback
import ytdlp_support
from commands.play import Play
from ytdlp_support import (
    YoutubeProxyOffline, extract_info_with_retry, is_transient_ytdlp_error,
    is_youtube_proxy_offline, youtube_proxy_refused,
)

URL = "https://www.youtube.com/watch?v=abcdefghijk"
REFUSED = "SocksHTTPSConnection: Failed to establish a new connection: [Errno 111] Connection refused"


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class PlayDoesNotWaitForDiscordTests(unittest.IsolatedAsyncioTestCase):
    def make_interaction(self):
        vc = Mock()
        vc.is_playing.return_value = vc.is_paused.return_value = False
        channel = SimpleNamespace(name="voice", connect=AsyncMock(return_value=vc))
        vc.channel = channel
        return SimpleNamespace(
            guild=SimpleNamespace(id=1, voice_client=vc), channel=Mock(),
            user=SimpleNamespace(id=2, voice=SimpleNamespace(channel=channel),
                                 display_avatar=SimpleNamespace(url="https://a.test/i")),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        ), SimpleNamespace(queue=deque(), history=[])

    async def run_play(self, interaction, state, *, lookup, play_next):
        with patch("commands.play.resolve_song", side_effect=lookup), patch(
            "commands.play.get_guild_state", return_value=state
        ), patch("commands.play.play_next", play_next), patch("commands.play.start_idle_timer", AsyncMock()):
            await Play(Mock())._play(interaction, "song", front=False)

    async def test_lookup_and_playback_run_while_discord_is_slow(self):
        interaction, state = self.make_interaction()
        loop = asyncio.get_running_loop()
        looked_up, playing = asyncio.Event(), asyncio.Event()

        def lookup(_query):
            loop.call_soon_threadsafe(looked_up.set)
            return {"title": "T", "duration": 10, "url": URL}

        async def play_next(*_):
            playing.set()

        # Each Discord call only returns once the work behind it has already begun.
        interaction.response.defer.side_effect = lambda **_: asyncio.wait_for(looked_up.wait(), 3)
        interaction.followup.send.side_effect = lambda **_: asyncio.wait_for(playing.wait(), 3)
        await self.run_play(interaction, state, lookup=lookup, play_next=play_next)
        interaction.followup.send.assert_awaited_once()
        self.assertEqual(len(state.queue), 1)

    async def test_wrong_voice_channel_never_starts_a_lookup(self):
        interaction, state = self.make_interaction()
        lookup = Mock()
        interaction.user.voice = SimpleNamespace(channel=SimpleNamespace(name="other"))
        await self.run_play(interaction, state, lookup=lookup, play_next=AsyncMock())
        self.assertIn("voice", interaction.followup.send.await_args.args[0])
        interaction.user.voice = None
        await self.run_play(interaction, state, lookup=lookup, play_next=AsyncMock())
        lookup.assert_not_called()

    async def test_link_with_proxy_off_suggests_typing_the_name(self):
        interaction, state = self.make_interaction()
        await self.run_play(interaction, state, lookup=YoutubeProxyOffline(), play_next=AsyncMock())
        self.assertIn("tên bài", interaction.followup.send.await_args.args[0])

    async def play_locked(self, song, *, open_audio, send_panel, edit_panel, **patches):
        state = SimpleNamespace(queue=deque([song]), history=[], text_channel=None, now_playing_message=None,
                                loop_mode="off", autoplay=False)
        vc = Mock(guild=SimpleNamespace(id=1))
        vc.is_connected.return_value = True
        with ExitStack() as stack:
            for name, value in {
                "cancel_idle_timer": Mock(), "start_idle_timer": AsyncMock(),
                "should_use_long_audio_temp": Mock(return_value=False),
                "get_cached_audio_source": AsyncMock(return_value=None), "get_audio_source": open_audio,
                "_cached_audio_fallback_hint": Mock(return_value=(None, None)),
                "create_loading_panel": Mock(return_value="loading"), "MusicControl": Mock(return_value="now playing"),
                "create_error_panel": Mock(side_effect=lambda song, reason, has_next: reason),
                "create_queue_ended_panel": Mock(return_value="ended"),
                "send_panel_message": send_panel, "edit_panel_message": edit_panel,
                "_record_recent_safely": AsyncMock(), **patches,
            }.items():
                stack.enter_context(patch.object(player, name, value))
            await player._play_next_locked(SimpleNamespace(user=Mock()), vc, Mock(), state)
        return vc

    async def test_audio_is_prepared_while_the_loading_panel_is_sent(self):
        opened, order = asyncio.Event(), []
        panel = Mock()

        async def open_audio(_url):
            opened.set()
            return Mock()

        async def send_panel(_channel, view):
            await asyncio.wait_for(opened.wait(), 3)
            order.append(view)
            return panel

        async def edit_panel(message, view):
            self.assertIs(message, panel)
            order.append(view)

        vc = await self.play_locked(
            {"title": "T", "duration": 60, "url": URL, "source": "youtube"},
            open_audio=open_audio, send_panel=send_panel, edit_panel=edit_panel,
        )
        vc.play.assert_called_once()
        self.assertEqual(order, ["loading", "now playing"])

    async def test_keyword_without_soundcloud_match_stops_without_a_download(self):
        open_audio, send_panel = AsyncMock(), AsyncMock(return_value=Mock())
        vc = await self.play_locked(
            {"title": "x", "duration": 0, "url": "x", "source": "youtube",
             "youtube_metadata_failed": True},
            open_audio=open_audio, send_panel=send_panel, edit_panel=AsyncMock(),
            _try_audio_fallback=AsyncMock(return_value=None),
            extract_info_with_retry=Mock(side_effect=YoutubeProxyOffline()),
        )
        open_audio.assert_not_awaited()
        vc.play.assert_not_called()
        self.assertIn("SoundCloud", send_panel.await_args.args[1])


class ProxyOfflineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.proxy = f"socks5h://127.0.0.1:{closed_port()}"
        env = {"YTDLP_PROXY": self.proxy, "YTDLP_YOUTUBE_CLIENT": "web_embedded,mweb",
               "YTDLP_YOUTUBE_DIRECT_FALLBACK": "false", "YTDLP_SOUNDCLOUD_FALLBACK": "true"}
        for patcher in (patch.dict("os.environ", env), patch("time.sleep"), patch("asyncio.sleep", AsyncMock())):
            self.sleep = patcher.start()
            self.addCleanup(patcher.stop)

    def ydl(self, *outcomes):
        instance = Mock()
        instance.extract_info.side_effect = list(outcomes)
        factory = Mock()
        factory.return_value.__enter__ = Mock(return_value=instance)
        factory.return_value.__exit__ = Mock(return_value=False)
        return factory, instance

    def test_only_a_closed_proxy_port_counts_as_offline(self):
        error = RuntimeError(REFUSED)
        self.assertTrue(youtube_proxy_refused(error, {"proxy": self.proxy}))
        self.assertFalse(youtube_proxy_refused(RuntimeError("HTTP Error 403"), {"proxy": self.proxy}))
        self.assertFalse(youtube_proxy_refused(error, {}))
        with socket.create_server(("127.0.0.1", 0)) as server:
            alive = f"socks5h://127.0.0.1:{server.getsockname()[1]}"
            self.assertFalse(youtube_proxy_refused(error, {"proxy": alive}))

    def test_lookup_gives_up_after_one_attempt_without_waiting(self):
        factory, instance = self.ydl(RuntimeError(REFUSED), AssertionError("retried"))
        with patch("yt_dlp.YoutubeDL", factory), patch.object(ytdlp_support.time, "sleep") as sleep:
            with self.assertRaises(YoutubeProxyOffline) as caught:
                extract_info_with_retry("ytsearch1:x", {"proxy": self.proxy})
        sleep.assert_not_called()
        self.assertEqual(instance.extract_info.call_count, 1)
        self.assertTrue(is_transient_ytdlp_error(caught.exception))

    def test_permitted_direct_route_is_still_used(self):
        factory, instance = self.ydl(RuntimeError(REFUSED), {"id": "x"})
        with patch.dict("os.environ", {"YTDLP_YOUTUBE_DIRECT_FALLBACK": "true"}), patch("yt_dlp.YoutubeDL", factory):
            self.assertEqual(extract_info_with_retry("ytsearch1:x", {"proxy": self.proxy}), {"id": "x"})
        self.assertEqual([call.args[0]["proxy"] for call in factory.call_args_list], [self.proxy, ""])

    async def test_downloads_give_up_after_one_attempt(self):
        factory, instance = self.ydl(RuntimeError(REFUSED), AssertionError("retried"))
        with patch.object(cache_manager.yt_dlp, "YoutubeDL", factory):
            with self.assertRaises(YoutubeProxyOffline):
                cache_manager.download_raw_sync(URL, "raw_x.%(ext)s")
        self.assertEqual(instance.extract_info.call_count, 1)
        download = AsyncMock(side_effect=RuntimeError(REFUSED))
        with patch.object(long_audio, "_download_long_audio", download), self.assertRaises(YoutubeProxyOffline):
            await long_audio.get_long_audio_source(URL, 1200)
        download.assert_awaited_once()

    def test_keyword_goes_to_soundcloud_and_known_link_uses_its_title(self):
        library = Mock()
        library.cached_search_match.return_value = None
        library.find_known_track_sync.return_value = {"title": "Lạc Trôi", "author": "MTP", "duration": 230}
        with patch.object(resolver, "extract_info_with_retry", side_effect=YoutubeProxyOffline()), patch.object(
            resolver, "music_library", library
        ), patch.object(resolver, "find_cached_audio_path", return_value=None):
            song = resolver.get_song_info("lạc trôi")
            self.assertEqual((song["title"], song["youtube_metadata_failed"]), ("lạc trôi", True))
            song = resolver.get_song_info(URL)
            self.assertEqual((song["title"], song["url"], song["youtube_metadata_failed"]), ("Lạc Trôi", URL, True))
            library.find_known_track_sync.return_value = None
            with self.assertRaises(YoutubeProxyOffline):
                resolver.get_song_info(URL)

    def test_unknown_artist_is_not_part_of_the_search(self):
        factory, instance = self.ydl({"entries": []}, {"entries": []})
        with patch.object(source_fallback.yt_dlp, "YoutubeDL", factory):
            source_fallback._search_soundcloud_candidates({"title": "lac troi", "author": "Unknown"})
            source_fallback._search_soundcloud_candidates({"title": "lac troi", "author": "MTP"})
        queries = [call.args[0].split(":", 1)[1] for call in instance.extract_info.call_args_list]
        self.assertEqual(queries, ["lac troi", "lac troi MTP"])

    def test_bare_search_skips_loops_and_mashups(self):
        def score(query, title, seconds):
            return source_fallback.score_soundcloud_candidate(
                {"title": query, "author": "Unknown", "duration": 0}, {"title": title, "duration": seconds})

        self.assertIsNotNone(score("sorry jack", "Sorry Jack", 240))
        self.assertIsNone(score("sorry jack", "Sorry Jack", 1000))
        self.assertIsNone(score("sorry jack", "Sorry Jack x Other Song Mashup", 160))
        self.assertIsNotNone(score("lofi 1 hour mix", "Lofi 1 Hour Mix", 3600))

    async def test_panel_shows_the_version_that_was_found(self):
        found = {"title": "Lạc Trôi", "artist": "MTP", "duration": 230, "webpage_url": "https://soundcloud.com/a/b",
                 "stream_url": "https://cdn.test/a", "fallback_source": "soundcloud"}
        for song, title in (({"title": "lạc trôi", "author": "Unknown", "duration": 0}, "Lạc Trôi"),
                            ({"title": "Lạc Trôi (MV)", "author": "Sơn Tùng", "duration": 231}, "Lạc Trôi (MV)")):
            song["source"] = "youtube"
            with patch.object(player, "resolve_audio_fallback_sync", return_value=dict(found)), patch.object(
                player, "open_fallback_stream", AsyncMock(return_value=Mock())
            ):
                self.assertIsNotNone(await player._try_audio_fallback(song))
            self.assertEqual(song["title"], title)

    def test_thirty_second_preview_is_not_a_song(self):
        page = {"url": "https://cdn.test/a", "title": "T", "duration": 30}
        factory, _ = self.ydl({**page, "format_id": "hls_mp3_1_0_preview"}, {**page, "format_id": "hls_mp3_1_0"})
        with patch.object(source_fallback.yt_dlp, "YoutubeDL", factory):
            with self.assertRaises(ValueError):
                source_fallback._resolve_soundcloud_page("https://soundcloud.com/a/b")
            self.assertEqual(source_fallback._resolve_soundcloud_page("https://soundcloud.com/a/b")["duration"], 30)

    def test_offline_is_recognised_through_wrapped_errors(self):
        try:
            try:
                raise YoutubeProxyOffline()
            except YoutubeProxyOffline as error:
                raise RuntimeError("wrapped") from error
        except RuntimeError as error:
            self.assertTrue(is_youtube_proxy_offline(error))
        self.assertFalse(is_youtube_proxy_offline(RuntimeError(REFUSED)))


if __name__ == "__main__":
    unittest.main()
