"""Per-guild category feature toggles (art / media / games).

Chat AI remains owned by ``guild_ai_settings.response_mode``. Music has no
kill-switch. Missing rows use the category default so existing guilds keep
current behavior until an admin opens the panel or a seed/join inserts a row.

Media uses two rows so ``/download`` and social embeds can be toggled
independently (both default ON for new guilds). Games is a single row covering
``/gacha``, ``/exchange``, and ``/limbusasset``.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

import aiosqlite
from dotenv import load_dotenv


load_dotenv()


# Categories that may appear in guild_feature_toggles. Music is intentionally
# absent.
FEATURE_CATEGORIES = ("art", "media", "media_embeds", "games")
CATEGORY_DEFAULTS: dict[str, bool] = {
    "art": True,  # Danbooru /art* — ON for new guilds; missing row = ON
    "media": True,  # /download — ON for new guilds; missing row = ON
    "media_embeds": True,  # Pixiv / FxTwitter / IG embeds — ON
    "games": True,  # /gacha /exchange /limbusasset — ON for new guilds
}
ART_CATEGORY = "art"
MEDIA_CATEGORY = "media"
MEDIA_EMBEDS_CATEGORY = "media_embeds"
GAMES_CATEGORY = "games"
ART_DISABLED_MESSAGE = (
    "❌ Danbooru (`/art*`) đang tắt trên server này. "
    "Quản trị viên (Manage Server) bật lại bằng `/settings art`."
)
MEDIA_DOWNLOAD_DISABLED_MESSAGE = (
    "❌ `/download` đang tắt trên server này. "
    "Quản trị viên (Manage Server) bật lại bằng `/settings media`."
)
GAMES_DISABLED_MESSAGE = (
    "❌ Nhóm Games (`/gacha`, `/exchange`, `/limbusasset`) đang tắt trên "
    "server này. Quản trị viên (Manage Server) bật lại bằng `/settings games`."
)


@dataclass(frozen=True, slots=True)
class GuildFeatureToggle:
    guild_id: int
    category: str
    enabled: bool
    updated_by: int
    updated_at: int
    legacy: bool = False


class GuildFeatureToggleStore:
    """SQLite repository for category-level enable bits in guild_settings.db."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(
            path or os.getenv("GUILD_SETTINGS_DB", "guild_settings.db")
        ).resolve()

    async def _connect(self) -> aiosqlite.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")
        return db

    async def init(self) -> None:
        db = await self._connect()
        try:
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS guild_feature_toggles (
                    guild_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    legacy INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_by INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, category)
                );
                CREATE TABLE IF NOT EXISTS guild_feature_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            await db.commit()
        finally:
            await db.close()

    @staticmethod
    def _from_row(row: aiosqlite.Row) -> GuildFeatureToggle:
        return GuildFeatureToggle(
            guild_id=int(row["guild_id"]),
            category=str(row["category"]),
            enabled=bool(row["enabled"]),
            updated_by=int(row["updated_by"]),
            updated_at=int(row["updated_at"]),
            legacy=bool(row["legacy"]),
        )

    @staticmethod
    def default_enabled(category: str) -> bool:
        if category not in CATEGORY_DEFAULTS:
            raise ValueError("Nhóm tính năng không hợp lệ")
        return bool(CATEGORY_DEFAULTS[category])

    async def get(self, guild_id: int, category: str) -> GuildFeatureToggle | None:
        if category not in FEATURE_CATEGORIES:
            raise ValueError("Nhóm tính năng không hợp lệ")
        db = await self._connect()
        try:
            cursor = await db.execute(
                "SELECT * FROM guild_feature_toggles WHERE guild_id=? AND category=?",
                (int(guild_id), category),
            )
            row = await cursor.fetchone()
            return self._from_row(row) if row else None
        finally:
            await db.close()

    async def is_enabled(self, guild_id: int, category: str) -> bool:
        """Return stored flag, or the category default when no row exists."""
        row = await self.get(guild_id, category)
        if row is None:
            return self.default_enabled(category)
        return bool(row.enabled)

    async def ensure(
        self,
        guild_id: int,
        category: str,
        *,
        legacy: bool = False,
        updated_by: int = 0,
        enabled: bool | None = None,
    ) -> GuildFeatureToggle:
        """Insert a category row only when missing; never rewrite existing rows.

        New invites and first-open panels use the category default (ON for
        art/media/media_embeds/games). ``legacy=True`` marks already-known
        guilds from that category's first rollout seed.
        """
        if category not in FEATURE_CATEGORIES:
            raise ValueError("Nhóm tính năng không hợp lệ")
        now = int(time.time())
        value = self.default_enabled(category) if enabled is None else bool(enabled)
        db = await self._connect()
        try:
            await db.execute(
                """
                INSERT OR IGNORE INTO guild_feature_toggles (
                    guild_id, category, enabled, legacy,
                    created_at, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(guild_id),
                    category,
                    int(value),
                    int(legacy),
                    now,
                    int(updated_by),
                    now,
                ),
            )
            await db.commit()
        finally:
            await db.close()
        row = await self.get(guild_id, category)
        if row is None:
            raise RuntimeError("Không khởi tạo được cấu hình tính năng của server")
        return row

    async def set_enabled(
        self,
        guild_id: int,
        category: str,
        enabled: bool,
        updated_by: int,
    ) -> GuildFeatureToggle:
        if category not in FEATURE_CATEGORIES:
            raise ValueError("Nhóm tính năng không hợp lệ")
        await self.ensure(guild_id, category, updated_by=updated_by)
        db = await self._connect()
        try:
            await db.execute(
                "UPDATE guild_feature_toggles SET enabled=?, updated_by=?, updated_at=? "
                "WHERE guild_id=? AND category=?",
                (
                    int(bool(enabled)),
                    int(updated_by),
                    int(time.time()),
                    int(guild_id),
                    category,
                ),
            )
            await db.commit()
        finally:
            await db.close()
        row = await self.get(guild_id, category)
        if row is None:
            raise RuntimeError("Không đọc lại được cấu hình tính năng vừa lưu")
        return row

    async def seed_existing_guilds(
        self,
        guild_ids: list[int],
        category: str = ART_CATEGORY,
    ) -> None:
        """First rollout for a category seeds known guilds ON; later joins use ensure()."""
        if category not in FEATURE_CATEGORIES:
            raise ValueError("Nhóm tính năng không hợp lệ")
        meta_key = f"existing_guilds_seeded_{category}"
        db = await self._connect()
        try:
            cursor = await db.execute(
                "SELECT value FROM guild_feature_meta WHERE key=?",
                (meta_key,),
            )
            first_rollout = await cursor.fetchone() is None
        finally:
            await db.close()
        for guild_id in guild_ids:
            if await self.get(guild_id, category) is None:
                await self.ensure(
                    guild_id,
                    category,
                    legacy=first_rollout,
                    enabled=self.default_enabled(category),
                )
        if first_rollout:
            db = await self._connect()
            try:
                await db.execute(
                    "INSERT OR REPLACE INTO guild_feature_meta(key, value) VALUES (?, ?)",
                    (meta_key, str(int(time.time()))),
                )
                await db.commit()
            finally:
                await db.close()
