import discord
import yt_dlp
import asyncio
import concurrent.futures
import logging
import random
import time
from collections import deque
from functools import partial
from music.controls import (
    MusicControl,
    create_error_panel,
    create_loading_panel,
    create_queue_ended_panel,
    create_radio_panel,
    edit_panel_message,
    send_panel_message,
)
from music.lofi import claim_voice, home_channel, user_voice
from music.resolver import resolve_song
from music.state import active_track, get_guild_state
from music.source_fallback import (
    get_cached_audius_track_id,
    get_cached_soundcloud_page,
    resolve_audio_fallback_sync,
)
from music.stream_source import open_fallback_stream, STREAM_STARTUP_TIMEOUT
from music.timing import log_phase_timing, phase_timer
from music.urls import canonical_youtube_url, spotify_track_id
from music_library import cached_search_match, read_search_match, remember_search_match, track_key
from cache_manager import (
    get_audio_source,
    get_cached_audio_source,
    get_long_audio_source,
    preload_audio,
)
from ytdlp_support import (
    MUSIC_AUDIO_FORMAT,
    audio_fallback_enabled,
    audio_fallback_timeout_seconds,
    extract_info_with_retry,
    is_transient_ytdlp_error,
    is_youtube_proxy_offline,
    should_use_long_audio_temp,
    youtube_ydl_options,
)


logger = logging.getLogger(__name__)

# A track that dies in the first few seconds never actually played. Showing
# "Hết hàng đợi" makes a broken source look like a finished song.
IMMEDIATE_PLAYBACK_FAILURE_SECONDS = 3
PLAYBACK_START_FAILURE_REASON = (
    "Không phát được bài này vì trình phát thoát ngay lúc bắt đầu."
)


def playback_failed_immediately(error, listened_seconds) -> bool:
    """True when ffmpeg (or another source) dies before audible playback."""
    if error is None:
        return False
    try:
        listened = float(listened_seconds)
    except (TypeError, ValueError):
        listened = 0
    return listened < IMMEDIATE_PLAYBACK_FAILURE_SECONDS

# ==============================
# YTDLP & FFMPEG OPTIONS
# ==============================
YDL_OPTIONS = youtube_ydl_options({
    "format": MUSIC_AUDIO_FORMAT,
    "quiet": True,
    "noplaylist": True,
    "default_search": "ytsearch",
})

FFMPEG_OPTIONS = {
    "before_options": (
        "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 "
        "-reconnect_at_eof 1 -reconnect_on_network_error 1"
    ),
    # ⚠️ Đây là stream SỐNG (radio) -> không có file để đo loudness trước (2-pass
    # loudnorm không khả thi). Dùng dynaudnorm với cửa sổ dài (f=500) + giới hạn
    # gain thấp (m=10) để đỡ "bơm" âm lượng hơn nhiều so với loudnorm real-time
    # mặc định (loudnorm real-time là nguyên nhân chính gây pumping trước đây).
    "options": "-vn -af dynaudnorm=f=500:g=31:m=10:s=0",
}


def _schedule_from_audio_thread(bot, coroutine, *, guild_id, action):
    """Đưa coroutine từ audio thread về event loop và ghi lại lỗi nền."""
    try:
        future = asyncio.run_coroutine_threadsafe(coroutine, bot.loop)
    except RuntimeError as error:
        coroutine.close()
        logger.warning(
            "Không thể lên lịch %s (guild=%s): %s",
            action,
            guild_id,
            error,
        )
        return

    def report_result(done_future):
        try:
            done_future.result()
        except concurrent.futures.CancelledError:
            pass
        except Exception:
            logger.exception("Tác vụ %s thất bại (guild=%s)", action, guild_id)

    future.add_done_callback(report_result)


async def _record_recent_safely(
    guild_id: int, song: dict, *, legacy_spotify_key: str | None = None,
) -> None:
    try:
        import music_library

        if legacy_spotify_key:
            await asyncio.to_thread(
                remember_search_match, legacy_spotify_key, song["playback_url"], song,
            )
        await music_library.record_recent(guild_id, song)
    except Exception:
        logger.exception("Không thể lưu lịch sử nghe (guild=%s)", guild_id)


async def _record_play_event_safely(guild_id: int, song: dict, seconds: int, skipped: bool) -> None:
    try:
        import music_library
        await music_library.record_play_event(guild_id, song, seconds, skipped=skipped)
    except Exception:
        logger.exception("Không thể lưu thống kê nghe (guild=%s)", guild_id)

# ==============================
# ⏳ IDLE TIMER (3 Phut)
# ==============================
async def start_idle_timer(vc: discord.VoiceClient, channel: discord.TextChannel = None):
    guild = vc.guild
    state = get_guild_state(guild)

    if channel:
        state.text_channel = channel

    if state.idle_task and not state.idle_task.done():
        return

    async def idle_check():
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(180)

            if vc.is_connected() and not vc.is_playing() and not state.always_on:
                await vc.disconnect()
                logger.info("Đã rời voice do không hoạt động (guild=%s)", guild.id)

                send_channel = state.text_channel or guild.system_channel
                if not send_channel:
                    for c in guild.text_channels:
                        if c.permissions_for(guild.me).send_messages:
                            send_channel = c
                            break

                if send_channel:
                    lofi_channel = home_channel(guild)
                    embed = discord.Embed(
                        description=f"Hết nhạc rồi, quả lê về {lofi_channel.mention} nghe lofi đây 🍐"
                        if lofi_channel else """Không bài nào được phát trong 3 phút, sủi đây 👋\n\nbạn có thể để tôi ở lại lâu hơn với command 247!"""
                    )
                    try:
                        await send_channel.send(embed=embed)
                    except discord.Forbidden:
                        logger.debug(
                            "Không có quyền gửi thông báo idle (guild=%s)",
                            guild.id,
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Idle timer thất bại (guild=%s)", guild.id)
        finally:
            if state.idle_task is current_task:
                state.idle_task = None

    state.idle_task = asyncio.create_task(idle_check())

def cancel_idle_timer(vc: discord.VoiceClient):
    get_guild_state(vc.guild).cancel_idle_task()

# ==============================
# 🤖 AUTOPLAY QUERY BUILDER
# ==============================
def build_autoplay_query(song: dict) -> str:
    title = song.get("title", "")
    artist = title.split("-")[0]

    keywords = [
        artist.strip(),
        "official audio",
        "topic",
        "music",
    ]

    return " ".join(keywords)


def _is_youtube_page_url(value: object) -> bool:
    url = str(value or "").strip().casefold()
    return bool(
        "youtube.com/watch" in url
        or "youtube.com/shorts/" in url
        or "youtu.be/" in url
    )


def _needs_stream_lookup(song: dict, *, use_direct_stream: bool) -> bool:
    """Only resolve a stream URL when the selected playback path needs one."""
    if use_direct_stream:
        return True
    if song.get("source") == "spotify":
        return not _spotify_video_url(song)
    if song.get("source") == "youtube":
        return not _is_youtube_page_url(song.get("url"))
    return False


def _youtube_entry_url(entry: dict) -> str | None:
    webpage_url = entry.get("webpage_url")
    if webpage_url:
        return webpage_url
    video_id = str(entry.get("id") or "").strip()
    if len(video_id) == 11:
        return f"https://www.youtube.com/watch?v={video_id}"
    raw_url = str(entry.get("url") or "").strip()
    if len(raw_url) == 11 and "/" not in raw_url:
        return f"https://www.youtube.com/watch?v={raw_url}"
    return raw_url or None


def _spotify_video_url(song: dict) -> str | None:
    # Older library rows can already point at YouTube with source="spotify".
    url = song.get("playback_url") or song["url"]
    return url if canonical_youtube_url(url) else None


def _legacy_spotify_key(song: dict) -> str | None:
    # Older favorites/playlists retained only the YouTube video ID.
    url = canonical_youtube_url(song["url"])
    return "spotify-legacy:" + url.rsplit("=", 1)[-1] if url else None


async def _restore_spotify_video(song: dict) -> str | None:
    url = _spotify_video_url(song)
    if url and song.get("playback_url"):
        return url
    legacy_key = _legacy_spotify_key(song)
    if legacy_key:
        saved = await asyncio.to_thread(read_search_match, legacy_key)
    else:
        track_id = spotify_track_id(song["url"])
        saved = await asyncio.to_thread(cached_search_match, "spotify:" + track_id) if track_id else None
    if saved and not song.get("playback_url"):
        song["playback_url"] = saved["url"]
        song["playback_duration"] = saved.get("playback_duration")
    return _spotify_video_url(song)


class YouTubeSearchEmpty(ValueError):
    """A YouTube search completed without returning any entries."""


def _extract_stream_info(query: str, *, remember_for_download: bool) -> dict:
    info = extract_info_with_retry(
        query, YDL_OPTIONS, download=False, remember_for_download=remember_for_download,
    )
    if info and "entries" in info:
        entries = info["entries"]
        if query.startswith("ytsearch") and entries is not None and not entries:
            raise YouTubeSearchEmpty("YouTube không trả về kết quả tìm kiếm")
        info = next((entry for entry in entries or () if entry), None)
    if not info or not info.get("url"):
        raise ValueError("yt-dlp không trả về stream URL")
    return info


def _spotify_video_needs_replacement(song: dict, error: Exception) -> bool:
    if not song.get("search_query"):
        return False
    # Long-track downloads can wrap the original yt-dlp error.
    current: BaseException | None = error
    for _ in range(8):
        if current is None:
            break
        message = str(current).casefold()
        if isinstance(current, yt_dlp.utils.GeoRestrictedError) or any(marker in message for marker in (
            "video unavailable", "video is unavailable", "private video",
            "video is private", "video has been removed", "video has been deleted",
            "video is no longer available", "not made this video available in your country",
            "not available in your country", "blocked it in your country",
        )):
            return True
        current = current.__cause__ or current.__context__
    return False


_spotify_searches: dict[int, asyncio.Task] = {}


async def _search_spotify_video(song: dict) -> dict:
    query = song.get("search_query") or song["url"]
    if not query.startswith("ytsearch"):
        query = f"ytsearch1:{query}"
    try:
        info = await asyncio.to_thread(_extract_stream_info, query, remember_for_download=True)
    except YouTubeSearchEmpty:
        title = (song.get("title") or "").strip()
        original_terms = query.partition(":")[2].strip()
        if not title or title.casefold() in {"unknown", "unknown title", original_terms.casefold()}:
            raise
        info = await asyncio.to_thread(_extract_stream_info, f"ytsearch1:{title}", remember_for_download=True)
    url = canonical_youtube_url(_youtube_entry_url(info))
    if not url:
        raise ValueError("yt-dlp không trả về trang YouTube cho track Spotify")
    song["playback_url"] = url
    song["playback_duration"] = info.get("duration")
    track_id = spotify_track_id(song["url"])
    if track_id:
        await asyncio.to_thread(remember_search_match, "spotify:" + track_id, url, song)
    return info


async def _resolve_spotify_video(song: dict) -> dict:
    """Share a pending lookup between preloading and playback of one queue item."""
    key = id(song)
    task = _spotify_searches.get(key)
    if task is None:
        task = asyncio.create_task(_search_spotify_video(song))
        _spotify_searches[key] = task

        def finish(done: asyncio.Task) -> None:
            _spotify_searches.pop(key, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finish)
    return await asyncio.shield(task)


async def _lookup_spotify_stream(song: dict) -> dict:
    url = _spotify_video_url(song)
    if not url:
        return await _resolve_spotify_video(song)
    try:
        info = await asyncio.to_thread(_extract_stream_info, url, remember_for_download=True)
        if info.get("duration"):
            song["playback_duration"] = info["duration"]
        return info
    except Exception as error:
        if not _spotify_video_needs_replacement(song, error):
            raise
        return await _resolve_spotify_video(song)


async def _open_downloaded_audio(song, url, open_source, *, reuse_spotify_video):
    try:
        return await open_source(url)
    except Exception as error:
        if not reuse_spotify_video or not _spotify_video_needs_replacement(song, error):
            raise
        await _resolve_spotify_video(song)
        replacement_url = song["playback_url"]
        if canonical_youtube_url(replacement_url) == canonical_youtube_url(url):
            raise
        return await open_source(replacement_url)


async def preload_track(song: dict, delay: float = 0, *, queue: deque[dict] | None = None) -> None:
    if (
        song.get("source") == "radio"
        or song.get("stream_only")
        or song.get("youtube_metadata_failed")
        or int(song.get("duration") or 0) > 600
    ):
        return
    if delay:
        await asyncio.sleep(delay)
    if queue is not None and (not queue or queue[0] is not song):
        return
    if song.get("source") != "spotify":
        await preload_audio(song["url"])
        return

    try:
        url = await _restore_spotify_video(song)
        if not url:
            if queue is not None and (not queue or queue[0] is not song):
                return
            await _resolve_spotify_video(song)
            url = song["playback_url"]
        if queue is None or (queue and queue[0] is song):
            await preload_audio(url)
    except Exception as error:
        logger.warning("Không thể tải trước track Spotify: %s", type(error).__name__)


def _can_use_audio_fallback(song: dict, error: BaseException | None = None) -> bool:
    if not audio_fallback_enabled():
        return False
    if str(song.get("source") or "").casefold() not in {"youtube", "spotify"}:
        return False
    return error is None or is_transient_ytdlp_error(error)


def _can_use_soundcloud_fallback(song: dict, error: BaseException | None = None) -> bool:
    """Backwards-compatible name retained for callers outside this module."""
    return _can_use_audio_fallback(song, error)


def _cached_audio_fallback_hint(song: dict) -> tuple[str | None, str | None]:
    source = str(song.get("fallback_source") or "").casefold()
    locator = str(song.get("fallback_locator") or "").strip()
    if source == "soundcloud":
        return source, locator or str(song.get("fallback_url") or "").strip()
    if source == "audius" and locator:
        return source, locator

    soundcloud_page = get_cached_soundcloud_page(song)
    if soundcloud_page:
        return "soundcloud", soundcloud_page
    audius_track_id = get_cached_audius_track_id(song)
    if audius_track_id:
        return "audius", audius_track_id
    return None, None


async def _try_audio_fallback(
    song: dict,
    *,
    error: BaseException | None = None,
    preferred_source: str | None = None,
    preferred_locator: str | None = None,
) -> dict | None:
    """Return a matching stream only after FFmpeg produces its first PCM frame."""
    if not _can_use_audio_fallback(song, error):
        return None

    logger.info(
        "Tìm audio fallback trực tiếp cho %r (youtube_error=%s)",
        song.get("title", "Unknown"),
        str(error) if error else "cached-match",
    )
    deadline = time.monotonic() + audio_fallback_timeout_seconds()
    excluded = set()
    # One shared deadline covers search, resolve and first-frame validation.
    # A bad cached URL must not be retried on every iteration.
    for _attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    resolve_audio_fallback_sync,
                    dict(song),
                    preferred_source=preferred_source,
                    preferred_locator=preferred_locator,
                    excluded=frozenset(excluded),
                ),
                timeout=remaining,
            )
        except TimeoutError:
            logger.warning("Audio fallback quá thời gian chờ cho %r", song.get("title"))
            break
        except Exception as fallback_error:
            logger.warning("Tìm audio fallback thất bại: %s", fallback_error)
            break
        if not result:
            break
        fallback_source = str(result.get("fallback_source") or "").casefold()
        locator = str(result.get("fallback_locator") or result["webpage_url"])
        key = (fallback_source, locator)
        if key in excluded:
            break
        excluded.add(key)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            base_source = await open_fallback_stream(
                result, timeout=min(STREAM_STARTUP_TIMEOUT, remaining)
            )
        except (FileNotFoundError, discord.ClientException):
            # A missing FFmpeg installation is not fixed by choosing another song.
            logger.warning("Không khởi động được FFmpeg cho audio fallback")
            break
        except Exception as stream_error:
            # Do not log the raw exception: FFmpeg errors may contain signed URLs.
            logger.warning(
                "%s fallback không đọc được audio (%s), thử ứng viên khác: %s",
                fallback_source.capitalize(), type(stream_error).__name__,
                result["webpage_url"],
            )
            continue

        song["fallback_source"] = fallback_source
        song["fallback_url"] = result["webpage_url"]
        song["fallback_locator"] = locator
        song["stream_only"] = True
        if not song.get("duration"):
            # Chỉ có từ khóa người dùng gõ: hiện đúng tên bản đang phát.
            if str(song.get("author") or "").casefold() in {"", "unknown"} and result.get("title"):
                song["title"] = result["title"]
                song["author"] = result.get("artist") or "Unknown"
            if result.get("duration"):
                song["duration"] = result["duration"]
        logger.info(
            "Dùng %s fallback, đã đọc được audio cho %r: %s",
            fallback_source.capitalize(), song.get("title"), result["webpage_url"],
        )
        return {**result, "audio_source": base_source}

    for field in ("fallback_source", "fallback_url", "fallback_locator", "stream_only"):
        song.pop(field, None)
    logger.info("Không có audio fallback phù hợp và phát được cho %r", song.get("title"))
    return None


async def _try_soundcloud_fallback(
    song: dict,
    *,
    error: BaseException | None = None,
    preferred_page_url: str | None = None,
) -> dict | None:
    """Compatibility wrapper for older tests/extensions."""
    return await _try_audio_fallback(
        song,
        error=error,
        preferred_source="soundcloud" if preferred_page_url else None,
        preferred_locator=preferred_page_url,
    )

async def handle_autoplay(bot, vc, channel, song, guild_id, trigger_play=False):
    import re

    state = get_guild_state(guild_id)
    history = state.history
    queue = state.queue
    loop = bot.loop

    def fetch_autoplay_data():
        played_ids = []
        for h_song in history:
            h_url = h_song.get("playback_url") or h_song.get("url", "")
            h_match = re.search(r"(?:v=|/)([0-9A-Za-z_-]{11}).*", h_url)
            if h_match:
                played_ids.append(h_match.group(1))

        url = song.get("playback_url") or song.get("url", "")
        video_id = None
        match = re.search(r"(?:v=|/)([0-9A-Za-z_-]{11}).*", url)
        if match:
            video_id = match.group(1)
            played_ids.append(video_id)

        def fallback_autoplay():
            query = build_autoplay_query(song)
            with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
                res = ydl.extract_info(f"ytsearch5:{query} related music", download=False)
                return res.get("entries", [])

        entries = []
        if video_id:
            mix_url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
            opts = YDL_OPTIONS.copy()
            opts["extract_flat"] = True
            opts["playlist_end"] = 20
            opts["noplaylist"] = False
            
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(mix_url, download=False)
                    entries = [e for e in info.get("entries", []) if e.get("id") not in played_ids and e.get("title")]
            except Exception as error:
                logger.debug("Không lấy được YouTube Mix: %s", error)
        
        if not entries:
            entries = fallback_autoplay()
            entries = [e for e in entries if e.get("id") not in played_ids]
            
        return entries

    try:
        entries = await loop.run_in_executor(None, fetch_autoplay_data)

        # Người dùng có thể tắt autoplay trong lúc yt-dlp đang tìm bài.
        if not state.autoplay:
            return

        if entries:
            picked = random.choice(entries[:5])
            
            thumb = None
            if picked.get("thumbnail"):
                thumb = picked.get("thumbnail")
            elif picked.get("thumbnails") and len(picked["thumbnails"]) > 0:
                thumb = picked["thumbnails"][0]["url"]
                
            next_song = {
                "title": picked.get("title"),
                "author": picked.get("uploader") or picked.get("channel") or "Unknown",
                "url": _youtube_entry_url(picked),
                "duration": picked.get("duration"),
                "thumbnail": thumb,
                "requester": None,
                "source": "youtube",
            }
            
            # ĐƯA VÀO QUEUE ĐỂ TIÊN TRI
            if not queue:
                queue.append(next_song)
                logger.info(
                    "Autoplay chọn bài %s (guild=%s)",
                    next_song["title"],
                    guild_id,
                )
                
                # KHỞI ĐỘNG TẢI NGẦM LUÔN!
                duration = int(next_song.get("duration") or 0)
                if duration <= 600:
                    preload_delay = 3.0 if (vc.is_playing() or vc.is_paused()) else 0
                    await preload_track(next_song, delay=preload_delay, queue=queue)
                
                # Nếu bot đang dừng (do user skip quá nhanh hoặc API chậm) -> Ép phát luôn
                if not vc.is_playing() and not vc.is_paused():
                    trigger_play = True
                    
                if trigger_play:
                    await play_next(bot, vc, channel)
        else:
            logger.info("Autoplay không tìm thấy bài phù hợp (guild=%s)", guild_id)
            if trigger_play: await play_next(bot, vc, channel)
    except Exception as e:
        logger.exception("Autoplay thất bại (guild=%s): %s", guild_id, e)
        if trigger_play: await play_next(bot, vc, channel)


def duplicate_track_location(state, vc, song) -> str | None:
    key = track_key(song)
    current = active_track(state, vc)
    if current is not None and track_key(current) == key:
        return "đang tạm dừng" if vc.is_paused() else "đang phát"
    for position, item in enumerate(state.queue, 1):
        if track_key(item) == key:
            return f"đã ở vị trí #{position}"
    return None


async def play_song_by_query(
    bot: discord.Client,
    guild: discord.Guild,
    voice_channel: discord.VoiceChannel,
    text_channel: discord.TextChannel,
    requester,
    query: str,
) -> dict:
    vc = user_voice(guild)
    if vc and vc.channel != voice_channel:
        return {"ok": False, "reason": f"Bot đang ở kênh voice khác: {vc.channel.name}"}

    vc = await claim_voice(guild)
    if not vc:
        try:
            vc = await voice_channel.connect(self_deaf=True)
        except Exception as e:
            return {"ok": False, "reason": f"Không kết nối được voice: {e}"}

    loop = bot.loop
    try:
        song = await loop.run_in_executor(None, resolve_song, query)
        if not song:
            return {"ok": False, "reason": "Không lấy được thông tin bài hát Spotify"}
    except Exception as error:
        logger.warning(
            "Không lấy được metadata từ AI tool (guild=%s, query=%r): %s",
            guild.id,
            query,
            error,
        )
        if not vc.is_playing() and not vc.is_paused():
            await start_idle_timer(vc, channel=text_channel)
        if is_youtube_proxy_offline(error):
            return {"ok": False, "reason": "Peto chưa vào được YouTube lúc này, thử gõ tên bài thay cho link"}
        return {"ok": False, "reason": "Không lấy được thông tin bài hát"}

    state = get_guild_state(guild)
    location = duplicate_track_location(state, vc, song)
    if location:
        return {"ok": False, "reason": f"Bài này {location}, nên Peto không thêm trùng"}
    item = {**song, "requester": requester}
    state.queue.append(item)
    if (vc.is_playing() or vc.is_paused()) and len(state.queue) == 1:
        asyncio.create_task(preload_track(item, delay=3.0, queue=state.queue))

    if not vc.is_playing() and not vc.is_paused():
        await play_next(bot, vc, text_channel)

    return {"ok": True, "song": song}


def skip_current(guild: discord.Guild) -> dict:
    vc = user_voice(guild)
    if not vc or not (vc.is_playing() or vc.is_paused()):
        return {"ok": False, "reason": "Không có nhạc nào đang phát"}
    vc.skip_request = True
    vc.stop()
    return {"ok": True}


# ==============================
# ▶️ PLAY NEXT SONG
# ==============================
async def play_next(
    bot: discord.Client,
    vc: discord.VoiceClient,
    channel: discord.TextChannel,
):
    state = get_guild_state(vc.guild)
    lock_started = time.perf_counter()
    async with state.play_lock:
        log_phase_timing(logger, "play-lock-wait", lock_started, guild_id=vc.guild.id)
        if not vc.is_connected():
            logger.info("Bỏ qua play_next vì voice đã ngắt (guild=%s)", vc.guild.id)
            return
        if vc.is_playing() or vc.is_paused():
            return
        await _play_next_locked(bot, vc, channel, state)


async def _notify_playback_start_failure(channel, state, song, *, has_next):
    """Leave a visible error instead of replacing the panel with queue-ended."""
    view = create_error_panel(
        song,
        reason=PLAYBACK_START_FAILURE_REASON,
        has_next=has_next,
    )
    message = state.now_playing_message
    try:
        if message is not None:
            await edit_panel_message(message, view)
        else:
            await send_panel_message(channel, view)
    except discord.HTTPException as exc:
        logger.warning(
            "Không gửi được thông báo ffmpeg thoát ngay (channel=%s): %s",
            getattr(channel, "id", None),
            exc,
        )
    else:
        # Keep the failure on screen when the queue advances or ends.
        if state.now_playing_message is message:
            state.now_playing_message = None


async def _notify_source_skip(channel, state, song, error, *, loading_message=None):
    if isinstance(error, YouTubeSearchEmpty):
        reason = "Không tìm thấy bài này trên YouTube."
    elif is_youtube_proxy_offline(error):
        reason = "Peto chưa vào được YouTube lúc này và không thấy bản phù hợp trên SoundCloud."
    else:
        reason = "Không lấy được nguồn phát cho bài này."
    view = create_error_panel(song, reason=reason, has_next=bool(state.queue))
    if loading_message is not None:
        try:
            await edit_panel_message(loading_message, view)
        except discord.HTTPException as exc:
            logger.warning("Không cập nhật được thông báo bỏ qua (channel=%s, message=%s): %s",
                           channel.id, loading_message.id, exc)
        else:
            # Leave the failure visible when the queue advances or ends.
            if state.now_playing_message is loading_message:
                state.now_playing_message = None
            return
    try:
        await send_panel_message(channel, view)
    except discord.HTTPException as exc:
        logger.warning("Không gửi được thông báo bỏ qua (channel=%s): %s", channel.id, exc)


async def _play_next_locked(
    bot: discord.Client,
    vc: discord.VoiceClient,
    channel: discord.TextChannel,
    state,
):
    cancel_idle_timer(vc)
    queue = state.queue
    history = state.history
    state.text_channel = channel

    if not vc.is_connected():
        return

    # QUEUE HABIS
    if not queue:
        await start_idle_timer(vc, channel=channel)
        
        msg = state.now_playing_message
        state.now_playing_message = None
        if msg:
            try:
                await edit_panel_message(msg, create_queue_ended_panel(bot.user))
            except Exception as e:
                logger.debug("Không cập nhật được panel khi hết queue: %s", e)

        return

    song = queue.popleft()
    requester = song.get("requester")
    preparation_started = time.perf_counter()
    timing_url = canonical_youtube_url(song.get("playback_url") or song["url"])
    timing_track = timing_url.split("=")[-1] if timing_url else None

    duration = int(song.get("duration") or 0)
    is_radio = song.get("source") == "radio"
    is_spotify = song.get("source") == "spotify"
    is_too_long = duration > 600
    use_long_temp_file = should_use_long_audio_temp(
        duration,
        is_radio=is_radio,
    )
    use_direct_stream = is_radio or (is_too_long and not use_long_temp_file)
    source = song["url"]
    fallback_info = None
    fallback_attempted = False

    # Check local audio before any metadata request or external-provider hint.
    # This is cache-only: a miss must not start a YouTube download. Radio never
    # enters this path, and disk/FFmpeg errors do not discard the user's cache.
    cached_source = None
    if not is_radio:
        try:
            cached_url = await _restore_spotify_video(song) if is_spotify else song["url"]
            if cached_url:
                cached_source = await get_cached_audio_source(cached_url)
        except Exception as cache_error:
            logger.warning("Không mở được audio cache (%s), thử luồng thường", type(cache_error).__name__)
    if cached_source is not None:
        use_direct_stream = False
        use_long_temp_file = False
        for field in ("youtube_metadata_failed", "fallback_source", "fallback_url",
                      "fallback_locator", "stream_only"):
            song.pop(field, None)
        logger.info("Ưu tiên cache cục bộ cho %r, bỏ qua YouTube/audio fallback", song.get("title"))
    saved_spotify_url = _spotify_video_url(song) if is_spotify else None
    reuse_spotify_video = saved_spotify_url is not None

    # /play can preserve initial YouTube page metadata even when the extractor
    # returns no playable formats. This is the earliest failure point, so try
    # the external providers before starting another YouTube download cycle.
    if cached_source is None and song.get("youtube_metadata_failed"):
        fallback_attempted = True
        fallback_info = await _try_audio_fallback(song)
        if fallback_info:
            source = fallback_info["stream_url"]
            use_direct_stream = True

    # A successful match is remembered briefly in RAM. Replays during that
    # window can skip another doomed YouTube attempt, while the actual expiring
    # provider stream is always resolved afresh when required.
    preferred_source, preferred_locator = (
        _cached_audio_fallback_hint(song) if cached_source is None else (None, None)
    )
    if cached_source is None and not fallback_info and not fallback_attempted and preferred_locator:
        fallback_attempted = True
        fallback_info = await _try_audio_fallback(
            song,
            preferred_source=preferred_source,
            preferred_locator=preferred_locator,
        )
        if fallback_info:
            source = fallback_info["stream_url"]
            use_direct_stream = True

    # Cache/file-temp paths let yt-dlp download from the canonical page URL
    # directly.  Resolving a signed stream first would duplicate YouTube player
    # requests and that URL would be discarded immediately afterwards.
    if cached_source is None and not fallback_info and _needs_stream_lookup(
        song,
        use_direct_stream=use_direct_stream,
    ):
        try:
            logger.info(
                "yt-dlp phase=stream-metadata title=%r guild=%s",
                song.get("title", "Unknown"),
                vc.guild.id,
            )
            with phase_timer(logger, "stream-metadata-wait", guild_id=vc.guild.id, track_id=timing_track):
                if is_spotify:
                    info = await _lookup_spotify_stream(song)
                else:
                    query = song.get("search_query") or song["url"]
                    info = await asyncio.to_thread(
                        _extract_stream_info, query,
                        remember_for_download=song.get("source") == "youtube",
                    )
            source = info["url"]
            if not is_spotify and info.get("webpage_url"):
                song["url"] = info["webpage_url"]
            song.pop("youtube_metadata_failed", None)
        except Exception as error:
            if not fallback_attempted:
                fallback_attempted = True
                fallback_info = await _try_audio_fallback(song, error=error)
            if fallback_info:
                source = fallback_info["stream_url"]
                use_direct_stream = True
            else:
                logger.warning(
                    "yt-dlp phase=stream-metadata thất bại, bỏ qua bài %r "
                    "(guild=%s): %s",
                    song.get("title", "Unknown"),
                    vc.guild.id,
                    error,
                )
                log_phase_timing(
                    logger, "source-prepare", preparation_started,
                    guild_id=vc.guild.id, track_id=timing_track, outcome="error",
                )
                await _notify_source_skip(channel, state, song, error)
                return await _play_next_locked(bot, vc, channel, state)

    # ==============================
    # AFTER PLAYING CALLBACK
    # ==============================
    def after_playing(error):
        guild_id = vc.guild.id

        is_skip = getattr(vc, 'skip_request', False)
        is_prev = getattr(vc, 'is_previous_action', False)
        is_stop = getattr(vc, 'stop_request', False)

        started = getattr(vc, "play_start_time", time.time())
        paused = getattr(vc, "total_paused_duration", 0) or 0
        if getattr(vc, "paused_at", None):
            paused += max(0, time.time() - vc.paused_at)
        listened = max(0, int(time.time() - started - paused))
        failed_immediately = (
            playback_failed_immediately(error, listened)
            and not is_skip
            and not is_prev
            and not is_stop
        )
        if failed_immediately:
            logger.error(
                "ffmpeg thoát ngay khi bắt đầu phát %r (guild=%s, listened=%ss): %s",
                song.get("title"),
                guild_id,
                listened,
                error,
            )
        elif error:
            logger.warning("Audio player báo lỗi (guild=%s): %s", guild_id, error)
        _schedule_from_audio_thread(
            bot,
            _record_play_event_safely(guild_id, song, listened, bool(is_skip or is_prev or is_stop)),
            guild_id=guild_id,
            action="lưu thống kê nghe",
        )

        if hasattr(vc, 'skip_request'): del vc.skip_request
        if hasattr(vc, 'is_previous_action'): del vc.is_previous_action
        if hasattr(vc, 'stop_request'): del vc.stop_request

        if is_stop:
            return

        if not vc or not vc.is_connected():
            return

        if failed_immediately:
            # Do not loop a source that never started, and do not pretend the
            # queue finished successfully when this was the last track.
            has_next = bool(queue)
            _schedule_from_audio_thread(
                bot,
                _notify_playback_start_failure(channel, state, song, has_next=has_next),
                guild_id=guild_id,
                action="báo ffmpeg thoát ngay",
            )
            if state.autoplay and not has_next and not is_prev:
                _schedule_from_audio_thread(
                    bot,
                    handle_autoplay(bot, vc, channel, song, guild_id, trigger_play=True),
                    guild_id=guild_id,
                    action="autoplay",
                )
            elif has_next:
                _schedule_from_audio_thread(
                    bot,
                    play_next(bot, vc, channel),
                    guild_id=guild_id,
                    action="phát bài kế tiếp",
                )
            else:
                _schedule_from_audio_thread(
                    bot,
                    start_idle_timer(vc, channel=channel),
                    guild_id=guild_id,
                    action="chờ idle sau lỗi phát",
                )
            return

        # 🔁 LOOP MODE
        loop_mode = state.loop_mode
        
        if loop_mode == "track" and not is_skip and not is_prev:
            # Lặp bài hiện tại: Nhét lại ngay lên đầu hàng đợi
            queue.appendleft(song)
            _schedule_from_audio_thread(
                bot,
                play_next(bot, vc, channel),
                guild_id=guild_id,
                action="lặp bài",
            )
            
        elif loop_mode == "queue" and not is_skip and not is_prev:
            # Lặp danh sách: Nhét bài vừa hát xong xuống cuối hàng đợi
            queue.append(song)
            _schedule_from_audio_thread(
                bot,
                play_next(bot, vc, channel),
                guild_id=guild_id,
                action="lặp queue",
            )

        # 🤖 AUTOPLAY MODE
        elif state.autoplay and not queue and not is_prev:
            _schedule_from_audio_thread(
                bot,
                handle_autoplay(bot, vc, channel, song, guild_id, trigger_play=True), 
                guild_id=guild_id,
                action="autoplay",
            )
        
        # ➡️ BÌNH THƯỜNG (CÒN QUEUE HOẶC SKIP)
        else:
            _schedule_from_audio_thread(
                bot,
                play_next(bot, vc, channel),
                guild_id=guild_id,
                action="phát bài kế tiếp",
            )
# ▶️ PLAY AUDIO
    # ==============================
    # LOADING PANEL V2 (hiện ngay trong lúc tải/cache/normalize nhạc)
    # ==============================
    async def show_loading_panel():
        message = None
        existing_msg = state.now_playing_message
        try:
            loading_view = create_loading_panel(song, long_track=use_long_temp_file)
            with phase_timer(logger, "loading-ui", guild_id=vc.guild.id, track_id=timing_track):
                if existing_msg:
                    await edit_panel_message(existing_msg, loading_view)
                    message = existing_msg
                else:
                    message = await send_panel_message(channel, loading_view)
        except Exception as e:
            logger.debug("Không thể hiện loading panel (guild=%s): %s", vc.guild.id, e)
        if message:
            state.now_playing_message = message
        return message

    # Discord mất khoảng nửa giây để hiện panel, nên tải nhạc luôn trong lúc đó.
    # Mọi chỗ sửa panel phía dưới phải chờ tác vụ này xong để không ghi đè nhau.
    loading_panel = None
    if cached_source is None and not is_radio and not use_direct_stream:
        loading_panel = asyncio.create_task(show_loading_panel())

    playback_url = _spotify_video_url(song) if is_spotify else song["url"]
    try:
        # Radio luôn giữ đường stream cũ. Máy nhà cũng tiếp tục stream nhạc dài.
        # Trên VPS dùng proxy, yt-dlp và FFmpeg có IP ra khác nhau nên signed URL
        # Googlevideo bị 403; tải file tạm qua yt-dlp để cả bài chỉ dùng một IP.
        if cached_source is not None:
            base_source = cached_source
        elif use_direct_stream:
            logger.info(
                "Stream trực tiếp %r, duration=%ss (guild=%s)",
                song.get("title"),
                song.get("duration") or duration,
                vc.guild.id,
            )
            base_source = (
                fallback_info["audio_source"] if fallback_info
                else discord.FFmpegPCMAudio(source, **FFMPEG_OPTIONS)
            )
        elif use_long_temp_file:
            logger.info(
                "Chuẩn bị file tạm cho bài dài %r, duration=%ss (guild=%s)",
                song.get("title"),
                duration,
                vc.guild.id,
            )
            base_source = await _open_downloaded_audio(
                song, playback_url, partial(get_long_audio_source, duration=duration),
                reuse_spotify_video=reuse_spotify_video,
            )
        else:
            logger.info(
                "Chuẩn bị cache %r, duration=%ss (guild=%s)",
                song.get("title"),
                duration,
                vc.guild.id,
            )
            base_source = await _open_downloaded_audio(
                song, playback_url, get_audio_source, reuse_spotify_video=reuse_spotify_video,
            )
            song.pop("youtube_metadata_failed", None)
    except Exception as e:
        # Fallback already validates/rotates finite streams within one deadline.
        # A failed early search is not repeated after the final YouTube attempt.
        replacement = None
        if not fallback_attempted:
            fallback_attempted = True
            replacement = await _try_audio_fallback(song, error=e)
        if replacement:
            try:
                source = replacement["stream_url"]
                fallback_info = replacement
                use_direct_stream = True
                base_source = replacement["audio_source"]
            except Exception as fallback_error:
                e = fallback_error
                replacement = None

        if not replacement:
            logger.warning(
                "Không thể tạo nguồn phát %r (guild=%s): %s",
                song.get("title"),
                vc.guild.id,
                e,
            )
            log_phase_timing(
                logger, "source-prepare", preparation_started,
                guild_id=vc.guild.id, track_id=timing_track, outcome="error",
            )
            loading_msg = await loading_panel if loading_panel else None
            await _notify_source_skip(channel, state, song, e, loading_message=loading_msg)
            return await _play_next_locked(bot, vc, channel, state)

    # This total includes nested metadata/cache/loading phases. Ready means the
    # source was prepared, not that Discord has delivered audible sound yet.
    log_phase_timing(
        logger, "source-prepare", preparation_started,
        guild_id=vc.guild.id, track_id=timing_track,
    )
    # Radio/stream dài vẫn giữ nguyên đường PCM + VolumeTransformer cũ.
    # Cache nhạc ngắn là Opus trực tiếp nên không được bọc PCMVolumeTransformer,
    # tránh decode rồi encode lossy thêm một lần trước khi gửi Discord.
    audio_source = None
    try:
        if use_direct_stream:
            audio_source = discord.PCMVolumeTransformer(base_source)
            audio_source.volume = getattr(vc, 'current_volume', 1.0)
        else:
            audio_source = base_source

        # Reset mốc thời gian
        vc.play_start_time = time.time()
        vc.total_paused_duration = 0
        vc.paused_at = None

        history.append(song)
        # Submission is synchronous; measuring it must not be described as a
        # first-audible-frame probe or introduce reads/re-encoding of Opus.
        with phase_timer(logger, "voice-submit", guild_id=vc.guild.id, track_id=timing_track):
            vc.play(
                audio_source,
                after=after_playing,
            )
        legacy_spotify_key = None
        if is_spotify and fallback_info is None and song.get("playback_url"):
            if canonical_youtube_url(saved_spotify_url) != canonical_youtube_url(song["playback_url"]):
                legacy_spotify_key = _legacy_spotify_key(song)
        asyncio.create_task(
            _record_recent_safely(vc.guild.id, song, legacy_spotify_key=legacy_spotify_key)
        )
    except Exception as error:
        if history and history[-1] is song:
            history.pop()
        try:
            (audio_source or base_source).cleanup()
        except Exception:
            pass
        logger.warning(
            "Không thể bắt đầu phát %r (guild=%s): %s",
            song.get("title"),
            vc.guild.id,
            error,
        )
        if loading_panel:
            await loading_panel
        return await _play_next_locked(bot, vc, channel, state)

    if loading_panel:
        await loading_panel

    # ==============================
    # ⚡ TÍNH NĂNG SMART PRE-CACHING
    # ==============================
    # Ngay khi bài hiện tại bắt đầu hát, tự động kiểm tra bài số 2 trong Queue
    if len(queue) > 0:
        # Nếu đã có bài sẵn trong hàng đợi -> Preload bài đó
        asyncio.create_task(preload_track(queue[0], delay=3.0, queue=queue))

    elif state.autoplay:
        # Nếu hàng đợi trống trơn NHƯNG Autoplay đang bật 
        # -> Gọi handle_autoplay để nó tự tìm bài mới và Preload ngầm!
        asyncio.create_task(handle_autoplay(bot, vc, channel, song, vc.guild.id, trigger_play=False))
    # ==============================
    # NOW PLAYING COMPONENTS V2
    # ==============================
    try:
        requester_mention = requester.mention if requester else "Autoplay"

        if song.get("source") == "radio":
            view = create_radio_panel(song, requester_mention)
        else:
            view = MusicControl(
                vc,
                track=song,
                current_time=0,
                queue_length=len(queue),
                requester_mention=requester_mention,
            )

        # Tái sử dụng cùng một tin nhắn để không làm đầy kênh chat.
        existing_msg = state.now_playing_message
        
        if existing_msg:
            try:
                await edit_panel_message(existing_msg, view)
            except Exception as edit_err:
                logger.debug("Không edit được Music Panel: %s", edit_err)
                msg = await send_panel_message(channel, view)
                state.now_playing_message = msg
        else:
            msg = await send_panel_message(channel, view)
            state.now_playing_message = msg
            
    except Exception as e:
        logger.exception("Không thể tạo Music Panel (guild=%s): %s", vc.guild.id, e)
