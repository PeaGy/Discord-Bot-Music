"""Storage, wording and permission rules for Peto's playful moderation.

Nothing here talks to Discord. Everything is started by a moderator's command;
the only automatic step is the short jail term after ``WARNINGS_PER_JAIL``
warnings and letting inmates out when their time is up.
"""

from __future__ import annotations

import os
import random
import re
import time
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import aiosqlite


WARNINGS_PER_JAIL = 3
AUTO_JAIL_SECONDS = 10 * 60
DEFAULT_SENTENCE_SECONDS = 10 * 60
MIN_SENTENCE_SECONDS = 60
MAX_SENTENCE_SECONDS = 28 * 86400  # Discord không cho timeout lâu hơn 28 ngày.
MAX_REASON_LENGTH = 200

# Vượt ngục: tỉ lệ cố định cho mọi lần đào, không cộng dồn may mắn.
ESCAPE_CHANCE = 0.02
ESCAPE_COOLDOWN_SECONDS = 60
ESCAPE_PENALTY_SECONDS = 5 * 60
ESCAPE_MAX_PENALTY_SECONDS = 2 * 3600
_ESCAPE_WORDS = {"!đào", "!dao"}

# Sòng Buckshot: thắng ra tù ngay, thua cộng án.
GAMBLE_PENALTY_SECONDS = 10 * 60
GAMBLE_MAX_PENALTY_SECONDS = 2 * 3600
GAMBLE_COOLDOWN_SECONDS = 2 * 60

# Chép phạt: mỗi lần chép đúng được giảm án, tối đa nửa án.
PENANCE_TEXT = "Em xin lỗi mommy Ducky, em hứa không tái phạm"
PENANCE_COOLDOWN_SECONDS = 60
PENANCE_REWARD_SECONDS = 60

STATUS_COOLDOWN_SECONDS = 30
STATUS_VISIBLE_SECONDS = 10
_STATUS_WORDS = {"!án", "!an"}

DISABLED_MESSAGE = (
    "❌ Moderation đang tắt trên server này. "
    "Quản trị viên (Manage Server) bật lại bằng `/settings moderation`."
)

_UNIT_SECONDS = {
    **dict.fromkeys(("s", "sec", "second", "seconds", "giay"), 1),
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes", "p", "ph", "phut"), 60),
    **dict.fromkeys(("h", "hr", "hour", "hours", "g", "gio", "tieng"), 3600),
    **dict.fromkeys(("d", "day", "days", "ngay"), 86400),
    **dict.fromkeys(("w", "week", "weeks", "tuan"), 7 * 86400),
}
_DURATION_PART = re.compile(r"(\d{1,6})\s*([a-z]*)")


def parse_duration(text: str) -> int | None:
    """Read ``10m``, ``2 giờ``, ``1h30p``; a bare number means minutes."""
    folded = unicodedata.normalize("NFD", str(text or "").casefold().replace("đ", "d"))
    folded = "".join(char for char in folded if not unicodedata.combining(char)).strip()
    if not folded:
        return None
    total = 0
    position = 0
    for match in _DURATION_PART.finditer(folded):
        if folded[position:match.start()].strip(" ,"):
            return None
        amount, unit = match.groups()
        # "1h30" nghĩa là 1 giờ 30 phút, giống số trơn.
        seconds = _UNIT_SECONDS.get(unit or "m")
        if seconds is None:
            return None
        total += int(amount) * seconds
        position = match.end()
    if position == 0 or folded[position:].strip():
        return None
    return total or None


def format_duration(seconds: int) -> str:
    parts = []
    rest = max(0, int(seconds))
    for size, label in ((86400, "ngày"), (3600, "giờ"), (60, "phút"), (1, "giây")):
        amount, rest = divmod(rest, size)
        if amount:
            parts.append(f"{amount} {label}")
    return " ".join(parts[:2]) or "0 giây"


def clean_reason(reason: str | None) -> str:
    text = re.sub(r"\s+", " ", str(reason or "")).strip()
    if len(text) > MAX_REASON_LENGTH:
        text = text[: MAX_REASON_LENGTH - 1].rstrip() + "…"
    return text


# --- Lời thoại -------------------------------------------------------------

NO_REASON_LINES = (
    "chưa rõ tội gì, cứ bắt trước đã",
    "nhìn mặt là thấy có tội rồi",
    "mod thích thế",
    "tội gì thì tự kiểm điểm đi",
    "không khai, nhưng ai cũng biết",
)
WARN_LINES = (
    "🥢 {target} vừa ăn một gậy.",
    "🥢 Cốp! {target} nhận gậy, xin mời ký tên.",
    "🥢 {target} bị ghi sổ. Sổ này không có trang trắng đâu nha.",
    "🥢 Trọng tài rút thẻ, {target} cúi đầu nhận tội.",
)
JAIL_LINES = (
    "⚖️ Tòa tuyên: {target} bóc lịch **{time}**.",
    "🚔 {target} bị áp giải về trại, án **{time}**. Khóc cũng vô ích.",
    "⛓️ Cạch! {target} vào hộp **{time}**.",
    "🔨 Bộp! Thẩm phán gõ búa, {target} lãnh **{time}** trong bóng tối.",
)
AUTO_JAIL_LINES = (
    "🚨 Đủ {limit} gậy! {target} đi tù **{time}**, khỏi kháng cáo.",
    "🚨 {limit} gậy gom thành một vé vào tù. {target} bóc lịch **{time}** nha.",
)
WELCOME_LINES = (
    "🚪 Chào mừng {target} tới nhà tù. Cơm tù hôm nay có lê 🍐",
    "🚪 Phạm nhân mới: {target}. Anh em trong này chừa chỗ nằm nha.",
    "🚪 {target} vào rồi thì ngồi yên, đào hầm là cộng án đó.",
)
RELEASE_LINES = (
    "🕊️ {target} mãn hạn tù. Ra ngoài nhớ làm người tốt.",
    "🕊️ Hết giờ! {target} được trả tự do, nhớ trả lại bộ đồ sọc.",
    "🕊️ {target} ra tù. Hẹn không gặp lại 👋",
)
PARDON_LINES = (
    "📜 Ân xá! {target} được thả sớm.",
    "📜 {target} được mod thương tình thả ra. Lần này thôi đó.",
)
# Câu do chủ server chọn, giữ nguyên chất riêng của server.
ESCAPE_FAIL_LINES = (
    "{target} cố gắng vượt ngục nhưng đã bị cai ngục phát hiện và tóm cổ.",
    "{target} hối lộ hộp khô gà nhưng bất thành.",
    "{target}, đột nhiên mommy Ducky sau lưng bạn.",
    "{target}, Secret Technique của nhà Joestar cũng không thể cứu nổi anh bạn 🙏",
    "{target} vượt ngục bất thành, bị cho đày xuống thêm 1 tầng ngục Impel Down.",
    "{target} vượt ngục bất thành, vui vẻ thêm trong Ngục Môn Cương đi nhé.",
)
ESCAPE_WIN_LINES = (
    "{target} có vẻ đã hối lộ Duck robux, à thì ừm không ai biết gì hết.",
    "{target} quá mạnh, trại giam không đủ sức giam hắn ta.",
    "{target} quá may mắn, vượt ngục thành công, có vẻ như plot armor đã cứu hắn ta.",
)
MUTE_LINES = (
    "🤐 {target} bị dán băng keo **{time}**. Đọc được nhưng không cãi được.",
    "🔇 {target} tắt mic **{time}**. Bình yên quá đi.",
)
UNMUTE_LINES = (
    "🔊 {target} được gỡ băng keo, nói gì thì nói đi.",
    "🔊 {target} có lại tiếng nói. Dùng cho cẩn thận.",
)
UNWARN_LINES = (
    "🧽 Xóa cho {target} một gậy.",
    "🧽 {target} được giảm một gậy, chắc có người nói đỡ.",
)


def pick_line(lines: tuple[str, ...], **values: object) -> str:
    return random.choice(lines).format(**values)


def _words(text: str) -> str:
    """Chỉ giữ chữ và số: hoa thường, dấu câu, khoảng trắng thừa đều bỏ qua."""
    text = unicodedata.normalize("NFC", str(text or "")).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in text).split())


def jail_action(text: str) -> str | None:
    """Tù nhân đang làm gì: escape, status, penance, penance_wrong hay chỉ chat."""
    command = unicodedata.normalize("NFC", str(text or "")).strip().casefold()
    if command in _ESCAPE_WORDS:
        return "escape"
    if command in _STATUS_WORDS:
        return "status"
    words = _words(text)
    if words == _words(PENANCE_TEXT):
        return "penance"
    folded = unicodedata.normalize("NFD", words)
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return "penance_wrong" if folded.startswith("em xin loi mommy") else None


def penance_fits(sentence_seconds: int, reduced: int) -> bool:
    """Giảm thêm một lần nữa có còn trong nửa án không. Án tính cả phần đã giảm."""
    return (reduced + PENANCE_REWARD_SECONDS) * 2 <= sentence_seconds + reduced


def casino_channel_id() -> int:
    """Kênh sòng trong tù, 0 là không có."""
    value = os.getenv("JAIL_CASINO_CHANNEL_ID", "").strip()
    return int(value) if value.isdecimal() else 0


def escape_succeeds() -> bool:
    return random.random() < ESCAPE_CHANCE


def record_title(warnings: int, jails: int, mutes: int) -> str:
    """Danh hiệu trên hồ sơ, tính theo toàn bộ lịch sử."""
    score = warnings + mutes + jails * 3
    if score == 0:
        return "😇 Công dân gương mẫu"
    if score < 4:
        return "🙂 Có tiền sử nghịch ngợm"
    if score < 10:
        return "😈 Thành phần cần theo dõi"
    if score < 25:
        return "🦹 Khách quen của nhà tù"
    return "👑 Trùm trại giam"


# --- Quyền -----------------------------------------------------------------

def is_moderator(member, mod_role_ids) -> bool:
    """Timeout Members (Administrator luôn có) hoặc role mod đã chọn."""
    permissions = getattr(member, "guild_permissions", None)
    if permissions and (permissions.administrator or permissions.moderate_members):
        return True
    allowed = set(mod_role_ids)
    return any(int(role.id) in allowed for role in getattr(member, "roles", ()))


def is_untouchable(member) -> bool:
    """Discord bỏ qua mọi khóa kênh và timeout với hai nhóm này."""
    return (
        int(member.id) == int(member.guild.owner_id or 0)
        or bool(member.guild_permissions.administrator)
    )


def target_refusal(actor, target, bot_id: int, mod_role_ids) -> str | None:
    """Why ``actor`` may not act on ``target``; None when it is fine."""
    if int(target.id) == int(bot_id):
        return "🍐 Định phạt mình hả? Lê thì sao bỏ tù được."
    if target.bot:
        return "🤖 Tha cho bot đi, nó chỉ làm theo lệnh thôi."
    if int(target.id) == int(actor.id):
        return "🙋 Muốn tự thú thì nhờ mod khác nha."
    guild_owner = int(actor.guild.owner_id or 0)
    if int(actor.id) == guild_owner:
        return None
    if int(target.id) == guild_owner:
        return "👑 Đó là chủ server mà, bạn gan ghê."
    # Role trang trí hay nằm lung tung nên chỉ so bậc khi người kia cũng là mod.
    if is_moderator(target, mod_role_ids) and target.top_role > actor.top_role:
        return "🫡 Người này chức cao hơn bạn, mình không dám."
    return None


# --- Lưu trữ ---------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ModerationSettings:
    guild_id: int
    enabled: bool = True
    jail_role_id: int | None = None
    jail_channel_id: int | None = None
    mod_role_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Case:
    case_no: int
    guild_id: int
    user_id: int
    moderator_id: int
    action: str  # warn | mute | jail
    reason: str
    duration: int | None
    created_at: int
    status: str  # active | served | revoked


@dataclass(frozen=True, slots=True)
class Inmate:
    guild_id: int
    user_id: int
    moderator_id: int
    reason: str
    started_at: int
    release_at: int


@dataclass(frozen=True, slots=True)
class EscapeLog:
    """Các lần đào hầm trong án hiện tại."""

    attempts: int = 0
    penalty: int = 0
    last_at: int = 0


@dataclass(frozen=True, slots=True)
class PenanceLog:
    """Các lần chép phạt được tính trong án hiện tại."""

    count: int = 0
    reduced: int = 0
    last_at: int = 0


@dataclass(frozen=True, slots=True)
class GambleLog:
    """Các ván Buckshot trong án hiện tại."""

    losses: int = 0
    penalty: int = 0
    last_at: int = 0


@dataclass(frozen=True, slots=True)
class RecordSummary:
    active_warnings: int
    warnings: int
    mutes: int
    jails: int
    jail_seconds: int


class ModerationStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.getenv("MODERATION_DB", "moderation.db")).resolve()

    @asynccontextmanager
    async def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(self.path)
        try:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA synchronous=NORMAL")
            yield db
        finally:
            await db.close()

    async def init(self) -> None:
        async with self._db() as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS moderation_settings (
                    guild_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    jail_role_id INTEGER,
                    jail_channel_id INTEGER,
                    updated_by INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS moderation_mod_roles (
                    guild_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, role_id)
                );
                CREATE TABLE IF NOT EXISTS moderation_cases (
                    guild_id INTEGER NOT NULL,
                    case_no INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    moderator_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    duration INTEGER,
                    created_at INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    PRIMARY KEY (guild_id, case_no)
                );
                CREATE INDEX IF NOT EXISTS idx_moderation_cases_user
                    ON moderation_cases(guild_id, user_id, case_no);
                CREATE TABLE IF NOT EXISTS moderation_inmates (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    moderator_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    started_at INTEGER NOT NULL,
                    release_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                -- Kênh Peto khóa riêng cho một tù nhân; previous là quyền xem riêng
                -- người đó có từ trước (NULL: không có) để ra tù trả lại y như cũ.
                CREATE TABLE IF NOT EXISTS moderation_locks (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    previous INTEGER,
                    PRIMARY KEY (guild_id, user_id, channel_id)
                );
                CREATE TABLE IF NOT EXISTS moderation_escapes (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    attempts INTEGER NOT NULL,
                    penalty INTEGER NOT NULL,
                    last_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS moderation_penance (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    count INTEGER NOT NULL,
                    reduced INTEGER NOT NULL,
                    last_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS moderation_gambles (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    losses INTEGER NOT NULL,
                    penalty INTEGER NOT NULL,
                    last_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_moderation_inmates_release
                    ON moderation_inmates(release_at);
                """
            )
            await db.commit()

    # Cài đặt

    async def settings(self, guild_id: int) -> ModerationSettings:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT * FROM moderation_settings WHERE guild_id=?", (int(guild_id),)
            )
            row = await cursor.fetchone()
            cursor = await db.execute(
                "SELECT role_id FROM moderation_mod_roles WHERE guild_id=? ORDER BY role_id",
                (int(guild_id),),
            )
            roles = tuple(int(item["role_id"]) for item in await cursor.fetchall())
        if row is None:
            return ModerationSettings(int(guild_id), mod_role_ids=roles)
        return ModerationSettings(
            guild_id=int(guild_id),
            enabled=bool(row["enabled"]),
            jail_role_id=row["jail_role_id"],
            jail_channel_id=row["jail_channel_id"],
            mod_role_ids=roles,
        )

    async def _set(self, guild_id: int, column: str, value: object, updated_by: int) -> None:
        async with self._db() as db:
            await db.execute(
                f"INSERT INTO moderation_settings (guild_id, {column}, updated_by, updated_at) "
                f"VALUES (?, ?, ?, ?) ON CONFLICT(guild_id) DO UPDATE SET {column}=excluded.{column}, "
                "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                (int(guild_id), value, int(updated_by), int(time.time())),
            )
            await db.commit()

    async def set_enabled(self, guild_id: int, enabled: bool, updated_by: int) -> None:
        await self._set(guild_id, "enabled", int(enabled), updated_by)

    async def set_jail_role(self, guild_id: int, role_id: int, updated_by: int) -> None:
        await self._set(guild_id, "jail_role_id", int(role_id), updated_by)

    async def set_jail_channel(self, guild_id: int, channel_id: int, updated_by: int) -> None:
        await self._set(guild_id, "jail_channel_id", int(channel_id), updated_by)

    async def set_mod_roles(self, guild_id: int, role_ids: list[int]) -> None:
        async with self._db() as db:
            await db.execute(
                "DELETE FROM moderation_mod_roles WHERE guild_id=?", (int(guild_id),)
            )
            await db.executemany(
                "INSERT OR IGNORE INTO moderation_mod_roles (guild_id, role_id) VALUES (?, ?)",
                [(int(guild_id), int(role_id)) for role_id in role_ids],
            )
            await db.commit()

    # Án tích

    async def add_case(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        action: str,
        reason: str,
        duration: int | None = None,
    ) -> int:
        async with self._db() as db:
            # Một câu lệnh duy nhất nên hai mod bấm cùng lúc không trùng số vụ.
            cursor = await db.execute(
                """
                INSERT INTO moderation_cases (
                    guild_id, case_no, user_id, moderator_id, action, reason, duration, created_at
                )
                SELECT ?, COALESCE(MAX(case_no), 0) + 1, ?, ?, ?, ?, ?, ?
                FROM moderation_cases WHERE guild_id=?
                """,
                (
                    int(guild_id), int(user_id), int(moderator_id), action, reason,
                    duration, int(time.time()), int(guild_id),
                ),
            )
            rowid = cursor.lastrowid
            cursor = await db.execute(
                "SELECT case_no FROM moderation_cases WHERE rowid=?", (rowid,)
            )
            case_no = int((await cursor.fetchone())["case_no"])
            await db.commit()
            return case_no

    async def recent_cases(self, guild_id: int, user_id: int, limit: int = 5) -> list[Case]:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT * FROM moderation_cases WHERE guild_id=? AND user_id=? "
                "ORDER BY case_no DESC LIMIT ?",
                (int(guild_id), int(user_id), int(limit)),
            )
            return [Case(**dict(row)) for row in await cursor.fetchall()]

    async def summary(self, guild_id: int, user_id: int) -> RecordSummary:
        async with self._db() as db:
            cursor = await db.execute(
                """
                SELECT
                    COALESCE(SUM(action='warn' AND status='active'), 0) AS active_warnings,
                    COALESCE(SUM(action='warn' AND status<>'revoked'), 0) AS warnings,
                    COALESCE(SUM(action='mute'), 0) AS mutes,
                    COALESCE(SUM(action='jail'), 0) AS jails,
                    COALESCE(SUM(CASE WHEN action='jail' THEN duration END), 0) AS jail_seconds
                FROM moderation_cases WHERE guild_id=? AND user_id=?
                """,
                (int(guild_id), int(user_id)),
            )
            return RecordSummary(**dict(await cursor.fetchone()))

    async def revoke_last_warning(self, guild_id: int, user_id: int) -> bool:
        async with self._db() as db:
            cursor = await db.execute(
                "UPDATE moderation_cases SET status='revoked' WHERE guild_id=? AND case_no=("
                "SELECT MAX(case_no) FROM moderation_cases "
                "WHERE guild_id=? AND user_id=? AND action='warn' AND status='active')",
                (int(guild_id), int(guild_id), int(user_id)),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def serve_warnings(self, guild_id: int, user_id: int) -> None:
        """Gậy đã đổi thành án tù: vẫn nằm trong hồ sơ nhưng đếm lại từ đầu."""
        async with self._db() as db:
            await db.execute(
                "UPDATE moderation_cases SET status='served' "
                "WHERE guild_id=? AND user_id=? AND action='warn' AND status='active'",
                (int(guild_id), int(user_id)),
            )
            await db.commit()

    # Tù nhân

    async def inmate(self, guild_id: int, user_id: int) -> Inmate | None:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT * FROM moderation_inmates WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            row = await cursor.fetchone()
            return Inmate(**dict(row)) if row else None

    async def put_inmate(self, inmate: Inmate) -> None:
        async with self._db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO moderation_inmates "
                "(guild_id, user_id, moderator_id, reason, started_at, release_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    inmate.guild_id, inmate.user_id, inmate.moderator_id,
                    inmate.reason, inmate.started_at, inmate.release_at,
                ),
            )
            await db.commit()

    async def remove_inmate(self, guild_id: int, user_id: int) -> None:
        async with self._db() as db:
            await db.execute(
                "DELETE FROM moderation_inmates WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            await self._forget_logs(db, guild_id, user_id)
            await db.commit()

    @staticmethod
    async def _forget_logs(db, guild_id: int, user_id: int) -> None:
        for table in ("moderation_escapes", "moderation_penance", "moderation_gambles"):
            await db.execute(
                f"DELETE FROM {table} WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )

    async def reset_logs(self, guild_id: int, user_id: int) -> None:
        """Án mới thì đếm lại số lần đào hầm, chép phạt và thua bàn."""
        async with self._db() as db:
            await self._forget_logs(db, guild_id, user_id)
            await db.commit()

    async def due_inmates(self, now: int) -> list[Inmate]:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT * FROM moderation_inmates WHERE release_at<=? ORDER BY release_at",
                (int(now),),
            )
            return [Inmate(**dict(row)) for row in await cursor.fetchall()]

    async def inmates(self, guild_id: int) -> list[Inmate]:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT * FROM moderation_inmates WHERE guild_id=?", (int(guild_id),)
            )
            return [Inmate(**dict(row)) for row in await cursor.fetchall()]

    async def escape_log(self, guild_id: int, user_id: int) -> EscapeLog:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT attempts, penalty, last_at FROM moderation_escapes "
                "WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            row = await cursor.fetchone()
            return EscapeLog(**dict(row)) if row else EscapeLog()

    async def save_escape_log(self, guild_id: int, user_id: int, log: EscapeLog) -> None:
        async with self._db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO moderation_escapes "
                "(guild_id, user_id, attempts, penalty, last_at) VALUES (?, ?, ?, ?, ?)",
                (int(guild_id), int(user_id), log.attempts, log.penalty, log.last_at),
            )
            await db.commit()

    async def penance_log(self, guild_id: int, user_id: int) -> PenanceLog:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT count, reduced, last_at FROM moderation_penance "
                "WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            row = await cursor.fetchone()
            return PenanceLog(**dict(row)) if row else PenanceLog()

    async def save_penance_log(self, guild_id: int, user_id: int, log: PenanceLog) -> None:
        async with self._db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO moderation_penance "
                "(guild_id, user_id, count, reduced, last_at) VALUES (?, ?, ?, ?, ?)",
                (int(guild_id), int(user_id), log.count, log.reduced, log.last_at),
            )
            await db.commit()

    async def gamble_log(self, guild_id: int, user_id: int) -> GambleLog:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT losses, penalty, last_at FROM moderation_gambles "
                "WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            row = await cursor.fetchone()
            return GambleLog(**dict(row)) if row else GambleLog()

    async def save_gamble_log(self, guild_id: int, user_id: int, log: GambleLog) -> None:
        async with self._db() as db:
            await db.execute(
                "INSERT OR REPLACE INTO moderation_gambles "
                "(guild_id, user_id, losses, penalty, last_at) VALUES (?, ?, ?, ?, ?)",
                (int(guild_id), int(user_id), log.losses, log.penalty, log.last_at),
            )
            await db.commit()

    # Kênh khóa riêng cho từng tù nhân

    async def locks(self, guild_id: int, user_id: int) -> dict[int, bool | None]:
        async with self._db() as db:
            cursor = await db.execute(
                "SELECT channel_id, previous FROM moderation_locks WHERE guild_id=? AND user_id=?",
                (int(guild_id), int(user_id)),
            )
            return {
                int(row["channel_id"]): None if row["previous"] is None else bool(row["previous"])
                for row in await cursor.fetchall()
            }

    async def add_locks(
        self, guild_id: int, user_id: int, previous: dict[int, bool | None]
    ) -> None:
        async with self._db() as db:
            # Giữ bản ghi đầu tiên: đó mới là quyền thật trước khi vào tù.
            await db.executemany(
                "INSERT OR IGNORE INTO moderation_locks (guild_id, user_id, channel_id, previous) "
                "VALUES (?, ?, ?, ?)",
                [
                    (int(guild_id), int(user_id), int(channel_id), None if value is None else int(value))
                    for channel_id, value in previous.items()
                ],
            )
            await db.commit()

    async def remove_locks(self, guild_id: int, user_id: int, channel_ids: list[int]) -> None:
        async with self._db() as db:
            await db.executemany(
                "DELETE FROM moderation_locks WHERE guild_id=? AND user_id=? AND channel_id=?",
                [(int(guild_id), int(user_id), int(channel_id)) for channel_id in channel_ids],
            )
            await db.commit()
