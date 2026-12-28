"""Kênh lofi 24/7 của riêng một server: phát nhạc có sẵn, nhường chỗ khi có người yêu cầu bài.

Một bot chỉ ở được một kênh voice mỗi server, nên lofi và nhạc theo yêu cầu dùng chung một
kết nối. Lệnh nhạc phải đi qua ``user_voice`` (coi lofi như chưa phát gì) và ``claim_voice``
(bảo lofi rời kênh) thay vì đọc thẳng ``guild.voice_client``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from pathlib import Path

import discord

from cache_manager import _open_cached_opus
from music.state import get_guild_state


logger = logging.getLogger(__name__)

# Lệnh vừa gọi Peto cần chừng này để vào kênh và tìm bài trước khi lofi được giành lại chỗ.
RESERVE_SECONDS = 45
EMPTY_ROOM_SECONDS = 60
# Nghe nhạc yêu cầu ngay trong kênh lofi thì không cần im lặng đủ 3 phút.
SAME_CHANNEL_IDLE_SECONDS = 10
RETRY_SECONDS = 60
OFFLINE_SECONDS = 120
CONNECT_TIMEOUT = 20
STATUS_LIMIT = 500

_station: LofiStation | None = None


def set_station(station: LofiStation | None) -> None:
    global _station
    _station = station


def _station_of(guild) -> LofiStation | None:
    if _station is not None and guild is not None and guild.id == _station.guild_id:
        return _station
    return None


def is_playing_lofi(guild) -> bool:
    station = _station_of(guild)
    return station is not None and station.active


def user_voice(guild):
    """Kết nối đang phục vụ người dùng; None khi Peto chỉ đang ngồi phát lofi."""
    return None if is_playing_lofi(guild) else guild.voice_client


async def claim_voice(guild):
    """Giữ Peto cho lệnh nhạc: lofi rời kênh nếu đang phát. Trả về kết nối còn dùng được."""
    station = _station_of(guild)
    if station is not None:
        await station.give_way()
    return user_voice(guild)


def release_voice(guild) -> None:
    """Người dùng cho Peto nghỉ (/stop, /leave) nên lofi được quay lại ngay."""
    station = _station_of(guild)
    if station is not None:
        station.reserved_until = 0.0
        station.wake.set()


def home_channel(guild):
    station = _station_of(guild)
    return station.channel() if station is not None else None


def load_library(folder: Path) -> list[dict]:
    try:
        items = json.loads((folder / "library.json").read_text(encoding="utf-8"))
        return [item for item in items if (folder / item["file"]).is_file()]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.warning("Không đọc được kho nhạc lofi %s: %s", folder, error)
        return []


def status_text(track: dict) -> str:
    artist = str(track.get("artist") or "").strip()
    text = f"🎧 {track['title']}" + (f" – {artist}" if artist else "")
    return text[:STATUS_LIMIT]


class LofiStation:
    def __init__(self, bot, channel_id: int, folder):
        self.bot = bot
        self.channel_id = channel_id
        self.folder = Path(folder)
        self.guild_id: int | None = None
        # True từ lúc bắt đầu vào kênh lofi tới khi đã rời hẳn.
        self.active = False
        self.reserved_until = 0.0
        self.wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._deck: list[dict] = []
        self._last_file: str | None = None
        self._retry_at = 0.0
        self._play_after = 0.0
        self._started_at = 0.0
        self._empty_since: float | None = None
        self._idle_since: float | None = None
        self._offline_since: float | None = None

    def channel(self):
        return self.bot.get_channel(self.channel_id)

    def _listeners(self, channel) -> int:
        count = 0
        for user_id in channel.voice_states:
            member = channel.guild.get_member(user_id)
            if user_id != self.bot.user.id and not (member and member.bot):
                count += 1
        return count

    async def give_way(self) -> None:
        self.reserved_until = time.monotonic() + RESERVE_SECONDS
        async with self._lock:
            self.reserved_until = time.monotonic() + RESERVE_SECONDS
            if self.active:
                await self._leave()

    async def close(self) -> None:
        async with self._lock:
            if self.active:
                await self._leave()

    async def tick(self) -> None:
        """Một nhịp kiểm tra; gọi mỗi vài giây và ngay khi có người ra vào voice."""
        async with self._lock:
            channel = self.channel()
            if channel is None:
                return self._wait("Không thấy kênh lofi %s", self.channel_id)
            self.guild_id = channel.guild.id
            vc = channel.guild.voice_client
            if vc is None:
                self.active = False
                self._empty_since = self._idle_since = None
                now = time.monotonic()
                if now < self.reserved_until or now < self._retry_at:
                    return
                if not await self._join(channel):
                    return
                vc = channel.guild.voice_client
            if self.active:
                await self._keep_lofi(channel, vc)
            else:
                await self._watch_request(channel, vc)

    def _wait(self, message, *args) -> None:
        now = time.monotonic()
        if now >= self._retry_at:
            logger.warning(message, *args)
            self._retry_at = now + RETRY_SECONDS

    async def _join(self, channel) -> bool:
        if not await self._fill_deck():
            self._wait("Kho nhạc lofi %s đang trống", self.folder)
            return False
        # Đặt cờ trước khi nối để lệnh nhạc gõ đúng lúc này không tưởng kết nối là của mình.
        self.active = True
        try:
            await channel.connect(self_deaf=True, timeout=CONNECT_TIMEOUT)
        except Exception as error:
            self._wait("Không vào được kênh lofi %s: %s", channel.id, error)
            if channel.guild.voice_client is not None:
                await self._leave()
            self.active = False
            return False
        self._offline_since = None
        self._play_after = 0.0
        logger.info("Peto vào kênh lofi (guild=%s)", channel.guild.id)
        return True

    async def _leave(self) -> None:
        guild = self.bot.get_guild(self.guild_id)
        vc = guild.voice_client if guild else None
        if vc is not None:
            if vc.channel is not None and vc.channel.id == self.channel_id:
                await self._set_status(vc.channel, None)
            await self._disconnect(vc)
        self.active = False

    async def _disconnect(self, vc) -> None:
        if vc.is_playing() or vc.is_paused():
            vc.stop_request = True
            vc.stop()
        await vc.disconnect(force=True)

    async def _keep_lofi(self, channel, vc) -> None:
        now = time.monotonic()
        if vc.channel is None or vc.channel.id != channel.id:
            # Có người kéo Peto đi; ngắt rồi nhịp sau vào lại đúng kênh.
            await self._leave()
            self.wake.set()
            return
        if not vc.is_connected():
            # discord.py tự nối lại; chỉ can thiệp khi nó kẹt quá lâu.
            self._offline_since = self._offline_since or now
            if now - self._offline_since >= OFFLINE_SECONDS:
                logger.warning("Kênh lofi mất kết nối quá lâu, vào lại (guild=%s)", channel.guild.id)
                await self._leave()
            return
        self._offline_since = None
        if not self._listeners(channel):
            if vc.is_playing():
                vc.pause()
        elif vc.is_paused():
            vc.resume()
        elif not vc.is_playing() and now >= self._play_after:
            await self._play_next(channel, vc)

    async def _fill_deck(self) -> bool:
        if not self._deck:
            # Đọc lại kho mỗi vòng nên thêm bài mới không cần khởi động lại bot.
            tracks = await asyncio.to_thread(load_library, self.folder)
            random.shuffle(tracks)
            if len(tracks) > 1 and tracks[-1]["file"] == self._last_file:
                tracks.insert(0, tracks.pop())
            self._deck = tracks
        return bool(self._deck)

    async def _play_next(self, channel, vc) -> None:
        if not await self._fill_deck():
            self._play_after = time.monotonic() + RETRY_SECONDS
            return
        track = self._deck.pop()
        self._last_file = track["file"]
        loop = asyncio.get_running_loop()

        def after_playing(error):
            if error:
                logger.warning("Bài lofi %s bị lỗi: %s", track["file"], error)
            loop.call_soon_threadsafe(self._track_ended)

        source = None
        try:
            source = await asyncio.to_thread(_open_cached_opus, self.folder / track["file"])
            vc.play(source, after=after_playing)
        except Exception as error:
            if source is not None:
                source.cleanup()
            logger.warning("Không phát được bài lofi %s: %s", track["file"], error)
            self._play_after = time.monotonic() + 5
            return
        self._started_at = time.monotonic()
        await self._set_status(channel, status_text(track))

    def _track_ended(self) -> None:
        # File hỏng kết thúc ngay lập tức; nghỉ một chút để không quay vòng liên tục.
        now = time.monotonic()
        if now - self._started_at < 2:
            self._play_after = now + 5
        self.wake.set()

    async def _set_status(self, channel, text: str | None) -> None:
        """Dòng chữ dưới tên kênh; thiếu quyền hay lỗi mạng đều không ảnh hưởng tới nhạc."""
        if not channel.permissions_for(channel.guild.me).set_voice_channel_status:
            return
        try:
            await asyncio.wait_for(channel.edit(status=text), timeout=3 if text else 1.5)
        except (discord.HTTPException, asyncio.TimeoutError) as error:
            logger.info("Không đổi được trạng thái kênh lofi: %s", type(error).__name__)

    async def _watch_request(self, channel, vc) -> None:
        """Peto đang phát theo yêu cầu: chỉ rời khi phòng trống hoặc đã hết nhạc ở kênh lofi."""
        now = time.monotonic()
        state = get_guild_state(channel.guild)
        busy = vc.is_playing() or vc.is_paused()
        if vc.is_playing():
            self.reserved_until = 0.0

        if vc.channel is None or self._listeners(vc.channel):
            self._empty_since = None
        else:
            self._empty_since = self._empty_since or now
            if now - self._empty_since >= EMPTY_ROOM_SECONDS:
                logger.info("Phòng nghe nhạc trống, Peto về kênh lofi (guild=%s)", channel.guild.id)
                state.queue.clear()
                await self._disconnect(vc)
                self.release_after_request()
                return

        # Đồng hồ chờ của trình phát chỉ chạy khi đã hết nhạc hoặc chưa có bài nào.
        waiting = state.idle_task is not None and not state.idle_task.done()
        if (busy or not waiting or state.queue or state.always_on or now < self.reserved_until
                or vc.channel is None or vc.channel.id != channel.id):
            self._idle_since = None
            return
        self._idle_since = self._idle_since or now
        if now - self._idle_since >= SAME_CHANNEL_IDLE_SECONDS:
            await self._disconnect(vc)
            self.release_after_request()

    def release_after_request(self) -> None:
        self.reserved_until = 0.0
        self._empty_since = self._idle_since = None
        self.wake.set()
