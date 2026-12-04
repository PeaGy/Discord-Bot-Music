"""Theo dõi Discord presence cho allowlist nhỏ (Peto Presence MVP).

Chỉ giữ snapshot trong RAM của các `user_id` trong `PRESENCE_ALLOWLIST_IDS`.
Không ghi database, không lịch sử, không opt-in công khai.

Sự kiện: `on_presence_update` (cần Presence Intent + Members Intent trên bot
và trong Discord Developer Portal). Sau restart cache trống cho đến event kế.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

import aiohttp
import discord
from discord.ext import commands


logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def parse_allowlist(raw: str | None = None) -> frozenset[int]:
    """Parse danh sách snowflake từ env (phẩy / khoảng trắng)."""
    text = raw if raw is not None else os.getenv("PRESENCE_ALLOWLIST_IDS", "")
    ids: set[int] = set()
    for part in str(text or "").replace(",", " ").split():
        if not part.isdigit():
            logger.warning("PRESENCE_ALLOWLIST_IDS bỏ qua giá trị không hợp lệ: %r", part)
            continue
        if not (17 <= len(part) <= 20):
            logger.warning("PRESENCE_ALLOWLIST_IDS bỏ qua snowflake lạ: %r", part)
            continue
        ids.add(int(part))
    return frozenset(ids)


PRESENCE_TRACKING_ENABLED = _env_bool("PRESENCE_TRACKING_ENABLED")
ALLOWLIST_IDS = parse_allowlist()


def _status_name(value: Any) -> str:
    if value is None:
        return "offline"
    if isinstance(value, discord.Status):
        if value is discord.Status.dnd:
            return "dnd"
        if value is discord.Status.invisible:
            return "offline"
        return str(value.value)
    text = str(getattr(value, "value", value) or "offline").casefold()
    if text in {"dnd", "do_not_disturb"}:
        return "dnd"
    if text in {"invisible", "offline"}:
        return "offline"
    if text in {"online", "idle"}:
        return text
    return "offline"


def _client_active(status: Any) -> bool:
    return _status_name(status) != "offline"


def _ms_timestamp(value: datetime | None) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1000)


def _field(source: Any, key: str) -> Any:
    """Đọc field từ dict (discord.py lưu timestamps/assets dạng dict) hoặc object."""
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key, None)


def _ms_value(value: Any) -> int | None:
    """datetime hoặc epoch ms (int/str) → epoch ms."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ms_timestamp(value)
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _activity_timestamps(activity: Any) -> dict[str, int]:
    raw = getattr(activity, "timestamps", None)
    stamp: dict[str, int] = {}
    for key in ("start", "end"):
        value = _ms_value(_field(raw, key))
        if value is None:
            # Activity/Game/Spotify của discord.py đều có property start/end (datetime).
            value = _ms_value(getattr(activity, key, None))
        if value is not None:
            stamp[key] = value
    return stamp


def asset_image_url(key: Any, application_id: Any = None) -> str | None:
    """Đổi mã ảnh Rich Presence thành URL ảnh công khai."""
    if not key:
        return None
    text = str(key)
    if text.startswith("mp:"):
        return "https://media.discordapp.net/" + text[3:]
    if text.startswith("spotify:"):
        return "https://i.scdn.co/image/" + text[8:]
    if text.startswith("youtube:"):
        return f"https://i.ytimg.com/vi/{text[8:]}/hqdefault.jpg"
    if text.startswith(("http://", "https://")):
        return text
    if text.isdigit() and application_id:
        return f"https://cdn.discordapp.com/app-assets/{application_id}/{text}.png"
    return None


def serialize_activity(activity: discord.BaseActivity) -> dict[str, Any]:
    """Chuẩn hóa activity Discord thành JSON an toàn cho peagy.com."""
    activity_type = getattr(activity, "type", None)
    application_id = getattr(activity, "application_id", None)
    payload: dict[str, Any] = {
        "name": getattr(activity, "name", None),
        "type": int(activity_type) if activity_type is not None else None,
        "state": getattr(activity, "state", None),
        "details": getattr(activity, "details", None),
        "url": getattr(activity, "url", None),
        "application_id": str(application_id) if application_id is not None else None,
    }

    stamp = _activity_timestamps(activity)
    if stamp:
        payload["timestamps"] = stamp

    assets = getattr(activity, "assets", None)
    if assets:
        asset_payload = {
            "large_image": _field(assets, "large_image"),
            "large_text": _field(assets, "large_text"),
            "small_image": _field(assets, "small_image"),
            "small_text": _field(assets, "small_text"),
        }
        asset_payload["large_image_url"] = asset_image_url(asset_payload["large_image"], application_id)
        asset_payload["small_image_url"] = asset_image_url(asset_payload["small_image"], application_id)
        cleaned = {key: value for key, value in asset_payload.items() if value}
        if cleaned:
            payload["assets"] = cleaned

    # Bỏ key None để payload gọn; frontend chỉ cần field có nghĩa.
    return {key: value for key, value in payload.items() if value is not None}


class AppIconResolver:
    """Tra icon công khai của ứng dụng/game Discord theo application_id.

    Game không có Rich Presence (vd. ROBLOX) chỉ gửi application_id; icon lấy từ
    endpoint công khai `/applications/{id}/rpc`. Kết quả cache trong RAM, lỗi cũng
    cache ngắn để không gọi lại liên tục.
    """

    API = "https://discord.com/api/v10/applications/{}/rpc"
    ICON = "https://cdn.discordapp.com/app-icons/{}/{}.png?size=128"
    OK_TTL = 24 * 3600
    FAIL_TTL = 3600

    def __init__(self, fetch: Any = None, *, timeout: float = 5.0):
        self._fetch = fetch
        self._timeout = timeout
        self._cache: dict[str, tuple[str | None, float]] = {}
        self._pending: dict[str, asyncio.Task] = {}
        self._session: aiohttp.ClientSession | None = None

    def cached(self, app_id: str) -> str | None:
        hit = self._cache.get(app_id)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        return None

    async def _default_fetch(self, app_id: str) -> dict[str, Any] | None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._timeout)
            )
        async with self._session.get(self.API.format(app_id)) as response:
            if response.status != 200:
                return None
            return await response.json(content_type=None)

    async def _resolve(self, app_id: str) -> str | None:
        url: str | None = None
        try:
            fetch = self._fetch or self._default_fetch
            info = await asyncio.wait_for(fetch(app_id), self._timeout)
            icon = (info or {}).get("icon")
            if icon and str(icon).isalnum():
                url = self.ICON.format(app_id, icon)
        except Exception as exc:  # mạng lỗi không được làm hỏng presence
            logger.debug("Không lấy được icon app %s: %s", app_id, exc)
        ttl = self.OK_TTL if url else self.FAIL_TTL
        self._cache[app_id] = (url, time.monotonic() + ttl)
        return url

    async def lookup(self, app_id: str | None) -> str | None:
        if not app_id or not str(app_id).isdigit():
            return None
        app_id = str(app_id)
        hit = self._cache.get(app_id)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        task = self._pending.get(app_id)
        if task is None:
            task = asyncio.ensure_future(self._resolve(app_id))
            self._pending[app_id] = task
            task.add_done_callback(lambda _t, key=app_id: self._pending.pop(key, None))
        return await task

    async def attach(self, snapshot: dict[str, Any]) -> None:
        """Gắn `icon_url` cho activity có application_id nhưng không có ảnh."""
        for activity in snapshot.get("activities") or ():
            if (activity.get("assets") or {}).get("large_image_url"):
                continue
            icon = await self.lookup(activity.get("application_id"))
            if icon:
                activity["icon_url"] = icon

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None


def extract_spotify(activities: list[discord.BaseActivity]) -> dict[str, Any] | None:
    """Lấy Spotify Listening từ activity Discord (không gọi Spotify API)."""
    for activity in activities:
        if isinstance(activity, discord.Spotify):
            start = _ms_timestamp(activity.start)
            end = _ms_timestamp(activity.end)
            timestamps: dict[str, int] = {}
            if start is not None:
                timestamps["start"] = start
            if end is not None:
                timestamps["end"] = end
            return {
                "track_id": activity.track_id,
                "timestamps": timestamps or None,
                "song": activity.title,
                "artist": activity.artist,
                "album_art_url": activity.album_cover_url,
                "album": activity.album,
            }
    return None


def build_discord_user(member: discord.Member | discord.User) -> dict[str, Any]:
    avatar = member.avatar
    return {
        "id": str(member.id),
        "username": member.name,
        "global_name": getattr(member, "global_name", None),
        "avatar": avatar.key if avatar is not None else None,
    }


def build_snapshot(member: discord.Member) -> dict[str, Any]:
    """Snapshot Lanyard-like từ Member sau presence update."""
    activities = list(getattr(member, "activities", ()) or ())
    return {
        "discord_status": _status_name(getattr(member, "raw_status", None) or member.status),
        "activities": [serialize_activity(item) for item in activities],
        "spotify": extract_spotify(activities),
        "active_on_discord_desktop": _client_active(getattr(member, "desktop_status", None)),
        "active_on_discord_mobile": _client_active(getattr(member, "mobile_status", None)),
        "active_on_discord_web": _client_active(getattr(member, "web_status", None)),
        "discord_user": build_discord_user(member),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


class PresenceTracker(commands.Cog):
    """Giữ tối đa N snapshot (allowlist) trong RAM cho Presence Gateway."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.enabled = PRESENCE_TRACKING_ENABLED
        self.allowlist = ALLOWLIST_IDS
        self.snapshots: dict[int, dict[str, Any]] = {}
        self.icons = AppIconResolver()

    async def cog_unload(self) -> None:
        icons = getattr(self, "icons", None)
        if icons is not None:
            await icons.close()

    async def cog_load(self) -> None:
        if not self.enabled:
            logger.info(
                "Presence Tracker tắt (PRESENCE_TRACKING_ENABLED=false). "
                "peagy.com sẽ không nhận live presence từ Peto."
            )
            return

        if not self.allowlist:
            logger.error(
                "PRESENCE_TRACKING_ENABLED=true nhưng PRESENCE_ALLOWLIST_IDS trống — "
                "không theo dõi ai."
            )

        if not self.bot.intents.presences:
            logger.error(
                "PRESENCE_TRACKING_ENABLED=true nhưng intents.presences=False. "
                "Bật Presence Intent trong Discord Developer Portal và đảm bảo "
                "bot.py bật intents.presences khi flag bật."
            )
        if not self.bot.intents.members:
            logger.error(
                "PRESENCE_TRACKING_ENABLED=true nhưng intents.members=False. "
                "Presence updates cần Members Intent."
            )

        logger.info(
            "Presence Tracker sẵn sàng (allowlist=%s user(s))",
            len(self.allowlist),
        )

    def is_allowlisted(self, user_id: int) -> bool:
        return int(user_id) in self.allowlist

    def get_snapshot(self, user_id: int) -> dict[str, Any] | None:
        return self.snapshots.get(int(user_id))

    def upsert_member(self, member: discord.Member) -> dict[str, Any] | None:
        if not self.enabled or not self.is_allowlisted(member.id):
            return None
        snapshot = build_snapshot(member)
        self.snapshots[int(member.id)] = snapshot
        return snapshot

    @commands.Cog.listener()
    async def on_presence_update(
        self,
        before: discord.Member,
        after: discord.Member,
    ) -> None:
        if not self.enabled:
            return
        if after.id not in self.allowlist:
            return
        snapshot = self.upsert_member(after)
        icons = getattr(self, "icons", None)
        if snapshot is not None and icons is not None:
            # Snapshot đã lưu ngay; icon game (nếu cần tra) được gắn vào sau.
            await icons.attach(snapshot)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PresenceTracker(bot))
