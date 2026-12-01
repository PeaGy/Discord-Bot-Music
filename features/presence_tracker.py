"""Theo dõi Discord presence cho allowlist nhỏ (Peto Presence MVP).

Chỉ giữ snapshot trong RAM của các `user_id` trong `PRESENCE_ALLOWLIST_IDS`.
Không ghi database, không lịch sử, không opt-in công khai.

Sự kiện: `on_presence_update` (cần Presence Intent + Members Intent trên bot
và trong Discord Developer Portal). Sau restart cache trống cho đến event kế.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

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


def serialize_activity(activity: discord.BaseActivity) -> dict[str, Any]:
    """Chuẩn hóa activity Discord thành JSON an toàn cho peagy.com."""
    activity_type = getattr(activity, "type", None)
    payload: dict[str, Any] = {
        "name": getattr(activity, "name", None),
        "type": int(activity_type) if activity_type is not None else None,
        "state": getattr(activity, "state", None),
        "details": getattr(activity, "details", None),
        "url": getattr(activity, "url", None),
        "application_id": (
            str(activity.application_id)
            if getattr(activity, "application_id", None) is not None
            else None
        ),
    }

    timestamps = getattr(activity, "timestamps", None)
    if timestamps:
        start = _ms_timestamp(getattr(timestamps, "start", None))
        end = _ms_timestamp(getattr(timestamps, "end", None))
        stamp: dict[str, int] = {}
        if start is not None:
            stamp["start"] = start
        if end is not None:
            stamp["end"] = end
        if stamp:
            payload["timestamps"] = stamp
    elif isinstance(activity, discord.Spotify):
        start = _ms_timestamp(getattr(activity, "start", None))
        end = _ms_timestamp(getattr(activity, "end", None))
        stamp = {}
        if start is not None:
            stamp["start"] = start
        if end is not None:
            stamp["end"] = end
        if stamp:
            payload["timestamps"] = stamp

    assets = getattr(activity, "assets", None)
    if assets:
        asset_payload = {
            "large_image": getattr(assets, "large_image", None),
            "large_text": getattr(assets, "large_text", None),
            "small_image": getattr(assets, "small_image", None),
            "small_text": getattr(assets, "small_text", None),
        }
        cleaned = {key: value for key, value in asset_payload.items() if value}
        if cleaned:
            payload["assets"] = cleaned

    # Bỏ key None để payload gọn; frontend chỉ cần field có nghĩa.
    return {key: value for key, value in payload.items() if value is not None}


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
        self.upsert_member(after)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PresenceTracker(bot))
