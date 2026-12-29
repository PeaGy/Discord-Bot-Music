"""Mod vui: gậy, băng keo và nhà tù. Peto chỉ làm khi mod ra lệnh."""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import timedelta

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import moderation as rules
from moderation import EscapeLog, Inmate, ModerationSettings, ModerationStore, PenanceLog
from record_card import MAX_ROWS, CardData, CardRow, render_card


logger = logging.getLogger(__name__)

JAIL_ROLE_NAME = "Tù nhân"
JAIL_CHANNEL_NAME = "nhà-tù"
JAIL_TOPIC = (
    f"!đào để vượt ngục: {rules.ESCAPE_CHANCE:.0%} thoát ngay, bị tóm thì cộng "
    f"{rules.format_duration(rules.ESCAPE_PENALTY_SECONDS)}. | "
    f"Chép \"{rules.PENANCE_TEXT}\" để giảm "
    f"{rules.format_duration(rules.PENANCE_REWARD_SECONDS)}, tối đa nửa án. | "
    "!án để xem còn bao lâu. | Mỗi phút đào và chép được 1 lần."
)
# Chủ đề Peto từng tự ghi; chỉ thay những câu này, không đụng câu admin tự viết.
OLD_JAIL_TOPICS = {
    "Nơi bóc lịch. Ra vào do mod quyết định.",
    "Gõ !đào (hoặc !dao) để vượt ngục: 2% thoát ngay, bị tóm thì cộng 5 phút. Mỗi phút đào được 1 lần.",
}
RELEASE_CHECK_SECONDS = 15
RELEASE_RETRY_SECONDS = 300
CHANNEL_EDITS_AT_ONCE = 5
AVATAR_TIMEOUT_SECONDS = 5
DURATION_SUGGESTIONS = ("5 phút", "10 phút", "30 phút", "1 giờ", "6 giờ", "1 ngày")
NO_JAIL_MESSAGE = (
    "Server chưa có nhà tù. Quản trị viên mở `/settings moderation` rồi bấm **Xây nhà tù** nha."
)


class JailError(Exception):
    """Lý do không nhốt được, viết sẵn để hiện cho mod."""


@dataclass(slots=True)
class JailBuild:
    role: discord.Role
    channel: discord.TextChannel
    locked: int = 0
    failed: list = field(default_factory=list)


def can_see(channel, member: discord.Member, jail_role: discord.Role) -> bool:
    """Tù nhân có thấy kênh này không, tính theo đúng thứ tự ưu tiên của Discord.

    Không dùng ``permissions_for``: ngay sau khi gắn, role tù chưa kịp có trong cache.
    """
    everyone = member.guild.default_role
    roles = {role.id: role for role in (*member.roles, jail_role) if role.id != everyone.id}
    visible = everyone.permissions.view_channel or any(
        role.permissions.view_channel for role in roles.values()
    )
    base = channel.overwrites_for(everyone).view_channel
    if base is not None:
        visible = base
    by_role = {channel.overwrites_for(role).view_channel for role in roles.values()}
    if True in by_role:
        visible = True
    elif False in by_role:
        visible = False
    personal = channel.overwrites_for(member).view_channel
    return visible if personal is None else personal


def visitor_overwrite(guild: discord.Guild) -> discord.PermissionOverwrite:
    """Người ngoài vào thăm: xem được, không chat được."""
    own = guild.me.guild_permissions
    names = (
        "send_messages", "send_messages_in_threads",
        "create_public_threads", "create_private_threads",
    )
    # Discord từ chối cả lệnh nếu Peto chặn một quyền mà chính nó không có.
    return discord.PermissionOverwrite(
        **{name: False for name in names if name == "send_messages" or getattr(own, name)}
    )


def missing_permissions(guild: discord.Guild) -> list[str]:
    permissions = guild.me.guild_permissions
    labels = {
        "manage_roles": "Manage Roles",
        "manage_channels": "Manage Channels",
        "moderate_members": "Timeout Members",
    }
    return [label for name, label in labels.items() if not getattr(permissions, name)]


async def duration_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    del interaction
    seconds = rules.parse_duration(current)
    if seconds:
        label = rules.format_duration(seconds)
        return [app_commands.Choice(name=label, value=current.strip()[:100])]
    return [app_commands.Choice(name=item, value=item) for item in DURATION_SUGGESTIONS]


class Moderation(commands.Cog):
    def __init__(self, bot: commands.Bot, store: ModerationStore | None = None):
        self.bot = bot
        self.store = store or ModerationStore()
        # Khóa theo server để thả tù và nhốt lại không giẫm lên nhau.
        self._locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._build_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._release_retry_at: dict[tuple[int, int], float] = {}
        self._status_ready_at: dict[tuple[int, int], float] = {}

    async def cog_load(self) -> None:
        await self.store.init()
        self.release_loop.start()

    def cog_unload(self) -> None:
        self.release_loop.cancel()

    # --- Kiểm tra chung ----------------------------------------------------

    async def _refuse(self, interaction: discord.Interaction, text: str) -> None:
        await interaction.response.send_message(text, ephemeral=True)

    async def _authorize(
        self, interaction: discord.Interaction, target: discord.Member | discord.User
    ) -> ModerationSettings | None:
        """Trả về cài đặt khi được phép, còn không thì tự trả lời riêng cho người gọi."""
        settings = await self.store.settings(interaction.guild_id)
        actor = interaction.user
        refusal = None
        if not settings.enabled:
            refusal = rules.DISABLED_MESSAGE
        elif not rules.is_moderator(actor, settings.mod_role_ids):
            refusal = "🫵 Bạn đâu phải mod. Mình ghi tên lại rồi nha."
        elif self._serving(await self.store.inmate(interaction.guild_id, actor.id)):
            refusal = "⛓️ Đang ngồi tù mà đòi ra lệnh hả? Ngồi yên đi."
        elif not isinstance(target, discord.Member):
            refusal = "❌ Người này không còn trong server."
        else:
            refusal = rules.target_refusal(
                actor, target, self.bot.user.id, settings.mod_role_ids
            )
        if refusal:
            await self._refuse(interaction, refusal)
            return None
        return settings

    @staticmethod
    def _serving(inmate: Inmate | None) -> bool:
        return inmate is not None and inmate.release_at > time.time()

    async def is_serving(self, guild_id: int, user_id: int) -> bool:
        return self._serving(await self.store.inmate(guild_id, user_id))

    async def _read_sentence(self, interaction: discord.Interaction, text: str | None) -> int | None:
        seconds = rules.parse_duration(text) if text else rules.DEFAULT_SENTENCE_SECONDS
        if seconds is None:
            await self._refuse(
                interaction, "❌ Mình không hiểu thời gian này. Thử `10m`, `2 giờ` hoặc `1 ngày` nha."
            )
            return None
        if not rules.MIN_SENTENCE_SECONDS <= seconds <= rules.MAX_SENTENCE_SECONDS:
            await self._refuse(interaction, "❌ Án chỉ từ **1 phút** tới **28 ngày** thôi.")
            return None
        return seconds

    @staticmethod
    def _audit(actor, reason: str) -> str:
        return f"{actor} ({actor.id}): {reason}"[:512]

    @staticmethod
    def _reason(reason: str | None) -> str:
        return rules.clean_reason(reason) or rules.pick_line(rules.NO_REASON_LINES)

    @staticmethod
    async def _announce(interaction: discord.Interaction, text: str, target) -> None:
        await interaction.followup.send(
            text, allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[target], replied_user=False
            ),
        )

    # --- Nhà tù ------------------------------------------------------------

    def _jail_parts(self, guild: discord.Guild, settings: ModerationSettings):
        role = guild.get_role(settings.jail_role_id) if settings.jail_role_id else None
        channel = (
            guild.get_channel(settings.jail_channel_id) if settings.jail_channel_id else None
        )
        return role, channel

    def _jail_refusal(self, target: discord.Member, settings: ModerationSettings) -> str | None:
        guild = target.guild
        role, channel = self._jail_parts(guild, settings)
        if role is None or channel is None:
            return NO_JAIL_MESSAGE
        if rules.is_untouchable(target):
            return (
                f"{target.mention} là chủ server hoặc có quyền Administrator nên Discord không cho nhốt."
            )
        if not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role:
            return (
                f"Mình cần quyền **Manage Roles** và role của mình phải nằm trên {role.mention}."
            )
        return None

    async def _imprison(
        self,
        target: discord.Member,
        actor: discord.Member,
        settings: ModerationSettings,
        seconds: int,
        reason: str,
        *,
        extend: bool = False,
    ) -> tuple[int, str]:
        """Nhốt; trả về thời điểm ra tù (epoch) và dòng cảnh báo kênh chưa khóa được."""
        refusal = self._jail_refusal(target, settings)
        if refusal:
            raise JailError(refusal)
        guild = target.guild
        role, channel = self._jail_parts(guild, settings)
        async with self._locks[guild.id]:
            previous = await self.store.inmate(guild.id, target.id)
            now = int(time.time())
            serving = self._serving(previous)
            start = previous.release_at if extend and serving else now
            release_at = min(start + seconds, now + rules.MAX_SENTENCE_SECONDS)
            # Lưu trước khi gắn role: nếu Peto tắt giữa chừng thì vẫn biết để thả.
            await self.store.put_inmate(Inmate(
                guild.id, target.id, actor.id, reason,
                previous.started_at if serving else now, release_at,
            ))
            try:
                await target.add_roles(role, reason=self._audit(actor, reason))
            except discord.HTTPException as error:
                if previous:
                    await self.store.put_inmate(previous)
                else:
                    await self.store.remove_inmate(guild.id, target.id)
                logger.warning("Không gắn được role tù guild=%s user=%s: %s", guild.id, target.id, error)
                raise JailError("Discord không cho mình gắn role Tù nhân cho người này.") from error
            self._release_retry_at.pop((guild.id, target.id), None)
            await self.store.add_case(guild.id, target.id, actor.id, "jail", reason, seconds)
            if not extend:
                await self.store.reset_logs(guild.id, target.id)
            still_open = await self._lock_channels(target, role, channel, guild.channels)

        if target.voice and guild.me.guild_permissions.move_members:
            try:
                await target.move_to(None, reason="Vào tù")
            except discord.HTTPException:
                pass
        await self._say_in_jail(
            channel,
            f"{rules.pick_line(rules.WELCOME_LINES, target=target.mention)}\n"
            f"-# Tội danh: {reason} · Ra tù <t:{release_at}:R>\n"
            f"-# Gõ `!đào` để vượt ngục: {rules.ESCAPE_CHANCE:.0%} thoát ngay, "
            f"bị tóm thì cộng {rules.format_duration(rules.ESCAPE_PENALTY_SECONDS)}.\n"
            f"-# Chép `{rules.PENANCE_TEXT}` để giảm "
            f"{rules.format_duration(rules.PENANCE_REWARD_SECONDS)}. Gõ `!án` xem còn bao lâu."
            + self._casino_hint(guild),
            target,
        )
        if not serving:
            self.bot.dispatch("member_jailed", target)
        warning = ""
        if still_open:
            names = ", ".join(item.mention for item in still_open[:10])
            warning = f"\n⚠️ Mình chưa khóa được, tù nhân vẫn thấy: {names}"
        return release_at, warning

    @staticmethod
    def _casino_hint(guild: discord.Guild) -> str:
        casino = guild.get_channel(rules.casino_channel_id())
        if casino is None:
            return ""
        return (
            f"\n-# Hoặc qua {casino.mention} chơi Buckshot: thắng ra tù ngay, "
            f"thua cộng {rules.format_duration(rules.GAMBLE_PENALTY_SECONDS)}."
        )

    async def _lock_channels(self, member, role, jail_channel, channels) -> list:
        """Khóa riêng cho một người những kênh họ vẫn thấy. Trả về kênh không khóa được.

        Gọi khi đang giữ khóa của server. Kênh được dò lại mỗi lần, không ghi sẵn trong code.
        """
        guild = member.guild
        locked = await self.store.locks(guild.id, member.id)
        targets = [
            channel for channel in channels
            if channel.id not in (jail_channel.id, rules.casino_channel_id())
            and channel.id not in locked
            # Khóa danh mục sẽ lan xuống kênh con đang đồng bộ, lúc trả lại dễ sai.
            and not isinstance(channel, discord.CategoryChannel)
            and can_see(channel, member, role)
        ]
        if not targets:
            return []
        await self.store.add_locks(guild.id, member.id, {
            channel.id: channel.overwrites_for(member).view_channel for channel in targets
        })

        async def lock(channel) -> None:
            overwrite = channel.overwrites_for(member)
            overwrite.update(view_channel=False)
            await channel.set_permissions(member, overwrite=overwrite, reason="Vào tù")

        failed = await self._edit_channels(targets, lock)
        # Chỉ quên kênh bị từ chối hẳn. Lỗi mạng thì có thể đã khóa rồi, phải nhớ để mở lại.
        await self.store.remove_locks(guild.id, member.id, [
            channel.id for channel, error in failed.items() if isinstance(error, discord.Forbidden)
        ])
        return list(failed)

    async def _unlock_channels(self, guild: discord.Guild, user) -> list:
        """Trả lại quyền xem như trước khi vào tù. Trả về kênh chưa gỡ được."""
        locked = await self.store.locks(guild.id, user.id)
        channels = {channel_id: guild.get_channel(channel_id) for channel_id in locked}

        async def unlock(channel) -> None:
            # Chỉ đụng quyền xem; quyền riêng khác của người này giữ nguyên.
            overwrite = channel.overwrites_for(user)
            overwrite.update(view_channel=locked[channel.id])
            await channel.set_permissions(
                user, overwrite=None if overwrite.is_empty() else overwrite, reason="Ra tù"
            )

        failed = await self._edit_channels([item for item in channels.values() if item], unlock)
        failed_ids = {channel.id for channel in failed}
        await self.store.remove_locks(
            guild.id, user.id, [channel_id for channel_id in locked if channel_id not in failed_ids]
        )
        return list(failed)

    @staticmethod
    async def _edit_channels(channels, edit) -> dict:
        slots = asyncio.Semaphore(CHANNEL_EDITS_AT_ONCE)
        failed = {}

        async def run(channel) -> None:
            async with slots:
                try:
                    await edit(channel)
                except discord.NotFound:
                    pass  # Kênh hoặc quyền riêng đã bị xóa từ trước.
                except (discord.HTTPException, aiohttp.ClientError, OSError) as error:
                    logger.warning("Không đổi được quyền xem kênh %s: %s", channel.id, error)
                    failed[channel] = error

        await asyncio.gather(*(run(channel) for channel in channels))
        return failed

    async def _say_in_jail(
        self, channel, text: str, target, *, delete_after: float | None = None
    ) -> None:
        if channel is None:
            return
        try:
            await channel.send(
                text,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[target] if target else False
                ),
                delete_after=delete_after,
            )
        except discord.HTTPException as error:
            logger.warning("Không nhắn được vào nhà tù channel=%s: %s", channel.id, error)

    async def _find_member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            return None

    async def _free(
        self, guild: discord.Guild, user_id: int, reason: str
    ) -> tuple[discord.Member | None, list]:
        """Gỡ role, mở lại kênh rồi mới xóa án. Gọi khi đang giữ khóa của server.

        Trả về người được thả và các kênh chưa mở lại được; còn kênh nào thì án vẫn
        được giữ ở trạng thái hết hạn để vòng lặp thử lại.
        """
        settings = await self.store.settings(guild.id)
        role, _channel = self._jail_parts(guild, settings)
        member = await self._find_member(guild, user_id)
        if member is not None and role is not None:
            # Không dựa vào member.roles: vừa nhốt xong thì cache có thể chưa có role,
            # bỏ qua là tù nhân kẹt mãi. Gỡ role không có thì Discord cũng không báo lỗi.
            await member.remove_roles(role, reason=reason)
        failed = []
        if await self.store.locks(guild.id, user_id):
            # Người đã rời server vẫn phải được mở kênh, không thì quay lại vẫn bị khóa.
            user = member or await self._find_user(user_id)
            if user is not None:
                failed = await self._unlock_channels(guild, user)
        if failed:
            now = int(time.time())
            inmate = await self.store.inmate(guild.id, user_id) or Inmate(
                guild.id, user_id, self.bot.user.id, "", now, now
            )
            await self.store.put_inmate(replace(inmate, release_at=now))
            self._release_retry_at[(guild.id, user_id)] = time.monotonic() + RELEASE_RETRY_SECONDS
            return member, failed
        await self.store.remove_inmate(guild.id, user_id)
        self._release_retry_at.pop((guild.id, user_id), None)
        return member, []

    async def _find_user(self, user_id: int) -> discord.User | None:
        try:
            return self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
        except discord.NotFound:
            return None

    async def release_due(self) -> None:
        for due in await self.store.due_inmates(int(time.time())):
            key = (due.guild_id, due.user_id)
            if self._release_retry_at.get(key, 0) > time.monotonic():
                continue
            guild = self.bot.get_guild(due.guild_id)
            if guild is None or guild.unavailable:
                continue
            try:
                async with self._locks[guild.id]:
                    # Có thể vừa bị tăng án trong lúc chờ khóa.
                    current = await self.store.inmate(*key)
                    if current is None or self._serving(current):
                        continue
                    member, failed = await self._free(guild, due.user_id, "Mãn hạn tù")
            except discord.HTTPException as error:
                self._release_retry_at[key] = time.monotonic() + RELEASE_RETRY_SECONDS
                logger.warning(
                    "Chưa thả được tù guild=%s user=%s, thử lại sau %ss: %s",
                    guild.id, due.user_id, RELEASE_RETRY_SECONDS, error,
                )
                continue
            if member is not None and not failed:
                _role, channel = self._jail_parts(guild, await self.store.settings(guild.id))
                await self._say_in_jail(
                    channel, rules.pick_line(rules.RELEASE_LINES, target=member.mention), member
                )

    @tasks.loop(seconds=RELEASE_CHECK_SECONDS)
    async def release_loop(self) -> None:
        try:
            await self.release_due()
        except Exception:
            # Lỗi một lượt không được làm dừng vòng lặp, nếu không tù nhân kẹt mãi.
            logger.exception("Lỗi khi kiểm tra tù nhân mãn hạn")

    @release_loop.before_loop
    async def _before_release_loop(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return
        action = rules.jail_action(message.content)
        if action is None:
            return
        settings = await self.store.settings(message.guild.id)
        if message.channel.id != settings.jail_channel_id:
            return
        if action == "escape":
            await self._try_escape(message)
        elif action == "status":
            await self._show_status(message)
        else:
            await self._do_penance(message, correct=action == "penance")

    async def _do_penance(self, message: discord.Message, *, correct: bool) -> None:
        guild, person = message.guild, message.author
        async with self._locks[guild.id]:
            inmate = await self.store.inmate(guild.id, person.id)
            now = int(time.time())
            log = await self.store.penance_log(guild.id, person.id)
            if not self._serving(inmate):
                emoji = "🤨"
            elif not correct:
                emoji = "❌"
            elif not rules.penance_fits(inmate.release_at - inmate.started_at, log.reduced):
                emoji = "🔒"
            elif now - log.last_at < rules.PENANCE_COOLDOWN_SECONDS:
                emoji = "⏳"
            else:
                emoji = "✅"
                reward = rules.PENANCE_REWARD_SECONDS
                # Hết án thì vòng lặp thả người, chậm nhất vài giây sau.
                await self.store.put_inmate(
                    replace(inmate, release_at=max(now, inmate.release_at - reward))
                )
                await self.store.save_penance_log(
                    guild.id, person.id, PenanceLog(log.count + 1, log.reduced + reward, now)
                )
        await self._react(message, emoji)

    async def _show_status(self, message: discord.Message) -> None:
        guild, person = message.guild, message.author
        inmate = await self.store.inmate(guild.id, person.id)
        if not self._serving(inmate):
            return await self._react(message, "🤨")
        key = (guild.id, person.id)
        if self._status_ready_at.get(key, 0) > time.monotonic():
            try:
                await message.delete()
            except discord.HTTPException:
                await self._react(message, "⏳")  # Thiếu quyền Manage Messages.
            return
        self._status_ready_at[key] = time.monotonic() + rules.STATUS_COOLDOWN_SECONDS
        penance = await self.store.penance_log(*key)
        escapes = await self.store.escape_log(*key)
        parts = []
        if penance.count:
            parts.append(
                f"chép phạt **{penance.count} lần** (giảm {rules.format_duration(penance.reduced)})"
            )
        if escapes.attempts:
            parts.append(
                f"vượt ngục hụt **{escapes.attempts} lần** "
                f"(cộng {rules.format_duration(escapes.penalty)})"
            )
        gambles = await self.store.gamble_log(*key)
        if gambles.losses:
            parts.append(
                f"thua Buckshot **{gambles.losses} ván** (cộng {rules.format_duration(gambles.penalty)})"
            )
        done = ", ".join(parts) or "chưa chép phạt hay vượt ngục lần nào"
        await self._say_in_jail(
            message.channel,
            f"📋 {person.mention}: {done}. Ra tù <t:{inmate.release_at}:R>.",
            None,
            delete_after=rules.STATUS_VISIBLE_SECONDS,
        )
        # Có delay thì discord.py tự bỏ qua lỗi thiếu quyền hoặc tin đã bị xóa.
        await message.delete(delay=rules.STATUS_VISIBLE_SECONDS)

    async def _try_escape(self, message: discord.Message) -> None:
        guild, person = message.guild, message.author
        async with self._locks[guild.id]:
            inmate = await self.store.inmate(guild.id, person.id)
            if not self._serving(inmate):
                return await self._react(message, "🤨")
            now = int(time.time())
            log = await self.store.escape_log(guild.id, person.id)
            penalty = log.penalty + rules.ESCAPE_PENALTY_SECONDS
            if penalty > rules.ESCAPE_MAX_PENALTY_SECONDS:
                return await self._react(message, "🔒")
            if now - log.last_at < rules.ESCAPE_COOLDOWN_SECONDS:
                return await self._react(message, "⏳")
            won = rules.escape_succeeds()
            if won:
                await self._free_early(guild, inmate, now, "Vượt ngục thành công")
            else:
                release_at = await self._extend(inmate, now, rules.ESCAPE_PENALTY_SECONDS)
                await self.store.save_escape_log(
                    guild.id, person.id, EscapeLog(log.attempts + 1, penalty, now)
                )
        if won:
            text = rules.pick_line(rules.ESCAPE_WIN_LINES, target=person.mention)
        else:
            added = rules.format_duration(rules.ESCAPE_PENALTY_SECONDS)
            total = rules.format_duration(release_at - inmate.started_at)
            text = (
                f"{rules.pick_line(rules.ESCAPE_FAIL_LINES, target=person.mention)}\n"
                f"Hạn tù tăng thêm **{added}**, tổng: **{total}**. Ra tù <t:{release_at}:R>"
            )
        await self._say_in_jail(message.channel, text, None)

    async def _free_early(self, guild: discord.Guild, inmate: Inmate, now: int, reason: str) -> None:
        """Thả trước hạn. Gọi khi đang giữ khóa của server."""
        # Đặt hết án trước: gỡ role lỗi thì vòng lặp vẫn thả tiếp.
        await self.store.put_inmate(replace(inmate, release_at=now))
        try:
            await self._free(guild, inmate.user_id, reason)
        except discord.HTTPException as error:
            logger.warning("%s nhưng chưa gỡ được role user=%s: %s", reason, inmate.user_id, error)

    async def _extend(self, inmate: Inmate, now: int, seconds: int) -> int:
        release_at = min(inmate.release_at + seconds, now + rules.MAX_SENTENCE_SECONDS)
        await self.store.put_inmate(replace(inmate, release_at=release_at))
        return release_at

    # Hai hàm dưới cho sòng Buckshot (buckshot_table.py) gọi.

    async def gamble_refusal(self, guild_id: int, user_id: int) -> str | None:
        """Vì sao người này chưa được ngồi vào bàn, hoặc None."""
        if not await self.is_serving(guild_id, user_id):
            return "Bàn này chỉ dành cho tù nhân."
        log = await self.store.gamble_log(guild_id, user_id)
        if log.penalty + rules.GAMBLE_PENALTY_SECONDS > rules.GAMBLE_MAX_PENALTY_SECONDS:
            return "Ngươi thua đủ rồi. Ngồi cho hết án."
        ready_at = log.last_at + rules.GAMBLE_COOLDOWN_SECONDS
        if ready_at > time.time():
            return f"Súng còn nóng. Quay lại <t:{ready_at}:R>."
        return None

    async def settle_gamble(self, guild_id: int, user_id: int, won: bool) -> int | None:
        """Chốt một ván; trả về giờ ra tù, None nếu người này đã hết án từ trước."""
        async with self._locks[guild_id]:
            inmate = await self.store.inmate(guild_id, user_id)
            if not self._serving(inmate):
                return None
            now = int(time.time())
            if won:
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    # Peto đang mất kết nối: hết án ngay, vòng lặp sẽ thả khi nối lại.
                    await self.store.put_inmate(replace(inmate, release_at=now))
                else:
                    await self._free_early(guild, inmate, now, "Thắng Buckshot")
                return now
            log = await self.store.gamble_log(guild_id, user_id)
            release_at = await self._extend(inmate, now, rules.GAMBLE_PENALTY_SECONDS)
            await self.store.save_gamble_log(guild_id, user_id, rules.GambleLog(
                log.losses + 1, log.penalty + rules.GAMBLE_PENALTY_SECONDS, now
            ))
            return release_at

    @staticmethod
    async def _react(message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException as error:
            logger.warning("Không thả được reaction trong nhà tù: %s", error)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if not self._serving(await self.store.inmate(member.guild.id, member.id)):
            return
        role, channel = self._jail_parts(
            member.guild, await self.store.settings(member.guild.id)
        )
        if role is None:
            return
        async with self._locks[member.guild.id]:
            inmate = await self.store.inmate(member.guild.id, member.id)
            if not self._serving(inmate):
                return
            try:
                await member.add_roles(role, reason="Vào lại server khi chưa hết án")
            except discord.HTTPException as error:
                logger.warning("Không nhốt lại được user=%s: %s", member.id, error)
                return
            if channel is not None:
                await self._lock_channels(member, role, channel, member.guild.channels)
        await self._say_in_jail(
            channel,
            f"🏃 {member.mention} vượt ngục thất bại. Ra tù <t:{inmate.release_at}:R>.",
            member,
        )

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        settings = await self.store.settings(channel.guild.id)
        role, jail = self._jail_parts(channel.guild, settings)
        if role is not None and jail is not None:
            await self._hide_new_channel(channel, role)
            await self._relock(channel.guild, role, jail, [channel])

    async def _hide_new_channel(self, channel, role: discord.Role) -> None:
        # Kênh nhà tù được tạo kèm quyền riêng nên không rơi vào đây.
        if channel.overwrites_for(role).view_channel is not None or channel.id == rules.casino_channel_id():
            return
        try:
            await self._hide_channel(channel, role)
        except discord.HTTPException as error:
            logger.warning("Không ẩn được kênh mới %s với tù nhân: %s", channel.id, error)

    async def _relock(self, guild, role, jail_channel, channels, only: int | None = None) -> None:
        """Khóa thêm kênh vừa lộ ra với những người đang ngồi tù."""
        async with self._locks[guild.id]:
            for inmate in await self.store.inmates(guild.id):
                if not self._serving(inmate) or only not in (None, inmate.user_id):
                    continue
                member = guild.get_member(inmate.user_id)
                if member is not None:
                    await self._lock_channels(member, role, jail_channel, channels)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        # Được thêm role lúc ngồi tù (ví dụ bot lên cấp) có thể mở lại kênh.
        if before.roles == after.roles:
            return
        guild = after.guild
        if not self._serving(await self.store.inmate(guild.id, after.id)):
            return
        role, jail = self._jail_parts(guild, await self.store.settings(guild.id))
        if role is not None and jail is not None:
            await self._relock(guild, role, jail, guild.channels, only=after.id)

    @staticmethod
    async def _hide_channel(channel, role: discord.Role) -> None:
        overwrite = channel.overwrites_for(role)
        overwrite.update(view_channel=False)
        await channel.set_permissions(role, overwrite=overwrite, reason="Nhà tù: ẩn kênh với tù nhân")

    async def build_jail(self, guild: discord.Guild, user_id: int) -> JailBuild:
        """Tạo (hoặc sửa) role, kênh và quyền. Bấm lại nhiều lần vẫn an toàn."""
        async with self._build_locks[guild.id]:
            settings = await self.store.settings(guild.id)
            role, channel = self._jail_parts(guild, settings)
            if role is None:
                role = await guild.create_role(
                    name=JAIL_ROLE_NAME,
                    permissions=discord.Permissions.none(),
                    colour=discord.Colour.dark_grey(),
                    reason="Xây nhà tù",
                )
                await self.store.set_jail_role(guild.id, role.id, user_id)
            inside = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
            if guild.me.guild_permissions.use_application_commands:
                # Tù nhân gõ lệnh được thì nhà tù thành chỗ spam bot.
                inside.update(use_application_commands=False)
            if channel is None:
                channel = await guild.create_text_channel(
                    JAIL_CHANNEL_NAME,
                    overwrites={
                        guild.default_role: visitor_overwrite(guild),
                        role: inside,
                        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
                    },
                    topic=JAIL_TOPIC,
                    reason="Xây nhà tù",
                )
                await self.store.set_jail_channel(guild.id, channel.id, user_id)
            elif (
                (current := channel.overwrites_for(role)).view_channel is not True
                or current.use_application_commands is not inside.use_application_commands
            ):
                await channel.set_permissions(role, overwrite=inside, reason="Sửa nhà tù")
            # Chỉ đặt khi chưa ai đặt, để admin tự mở chat thì bấm lại cũng không bị ghi đè.
            visitors = channel.overwrites_for(guild.default_role)
            if visitors.send_messages is None:
                visitors.update(**dict(
                    (name, value) for name, value in visitor_overwrite(guild) if value is not None
                ))
                await channel.set_permissions(
                    guild.default_role, overwrite=visitors, reason="Nhà tù: người ngoài chỉ xem"
                )
            for role_id in settings.mod_role_ids:
                warden = guild.get_role(role_id)
                if warden is None:
                    continue
                overwrite = channel.overwrites_for(warden)
                if overwrite.send_messages is None:
                    overwrite.update(send_messages=True)
                    await channel.set_permissions(
                        warden, overwrite=overwrite, reason="Nhà tù: mod được chat"
                    )

            if not channel.topic or channel.topic in OLD_JAIL_TOPICS:
                try:
                    await channel.edit(topic=JAIL_TOPIC, reason="Hướng dẫn vượt ngục")
                except discord.HTTPException as error:
                    logger.warning("Không đổi được chủ đề nhà tù %s: %s", channel.id, error)

            result = JailBuild(role, channel)
            # Danh mục trước: kênh đang đồng bộ sẽ đi theo, đỡ phải gọi thêm.
            ordered = sorted(
                guild.channels, key=lambda item: not isinstance(item, discord.CategoryChannel)
            )
            for item in ordered:
                if item.id in (channel.id, rules.casino_channel_id()):
                    continue
                if item.overwrites_for(role).view_channel is not False:
                    try:
                        await self._hide_channel(item, role)
                    except discord.HTTPException as error:
                        logger.warning("Không ẩn được kênh %s với tù nhân: %s", item.id, error)
                        if not isinstance(item, discord.CategoryChannel):
                            result.failed.append(item)
                        continue
                if not isinstance(item, discord.CategoryChannel):
                    result.locked += 1
            return result

    # --- Lệnh --------------------------------------------------------------

    @app_commands.command(name="warn", description="🥢 [Mod] Phát một gậy, đủ 3 gậy là vào tù 10 phút")
    @app_commands.describe(member="Người ăn gậy", reason="Tội gì")
    @app_commands.guild_only()
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, rules.MAX_REASON_LENGTH] | None = None,
    ) -> None:
        settings = await self._authorize(interaction, member)
        if settings is None:
            return
        await interaction.response.defer()
        crime = self._reason(reason)
        await self.store.add_case(
            interaction.guild_id, member.id, interaction.user.id, "warn", crime
        )
        count = (await self.store.summary(interaction.guild_id, member.id)).active_warnings
        limit = rules.WARNINGS_PER_JAIL
        text = (
            f"{rules.pick_line(rules.WARN_LINES, target=member.mention)}\n"
            f"-# Tội danh: {crime} · Gậy **{count}/{limit}**"
        )
        if count >= limit:
            try:
                release_at, warning = await self._imprison(
                    member, interaction.user, settings, rules.AUTO_JAIL_SECONDS,
                    f"đủ {limit} gậy, gậy cuối: {crime}", extend=True,
                )
            except JailError as error:
                text += f"\n⚠️ Đủ gậy vào tù rồi nhưng chưa nhốt được: {error}"
            else:
                await self.store.serve_warnings(interaction.guild_id, member.id)
                line = rules.pick_line(
                    rules.AUTO_JAIL_LINES, target=member.mention, limit=limit,
                    time=rules.format_duration(rules.AUTO_JAIL_SECONDS),
                )
                text += f"\n{line}\n-# Ra tù <t:{release_at}:R>{warning}"
        await self._announce(interaction, text, member)

    @app_commands.command(name="unwarn", description="🧽 [Mod] Gỡ gậy gần nhất của một người")
    @app_commands.describe(member="Người được gỡ gậy")
    @app_commands.guild_only()
    async def unwarn(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if await self._authorize(interaction, member) is None:
            return
        if not await self.store.revoke_last_warning(interaction.guild_id, member.id):
            return await self._refuse(interaction, f"ℹ️ {member.mention} đang không có gậy nào.")
        await interaction.response.defer()
        count = (await self.store.summary(interaction.guild_id, member.id)).active_warnings
        await self._announce(
            interaction,
            f"{rules.pick_line(rules.UNWARN_LINES, target=member.mention)}\n"
            f"-# Còn **{count}/{rules.WARNINGS_PER_JAIL}** gậy",
            member,
        )

    @app_commands.command(name="jail", description="⛓️ [Mod] Bỏ tù: chỉ còn thấy kênh nhà tù, hết giờ tự ra")
    @app_commands.describe(
        member="Người bị bỏ tù",
        duration="Bao lâu, ví dụ 10m, 2 giờ, 1 ngày (mặc định 10 phút)",
        reason="Tội gì",
    )
    @app_commands.autocomplete(duration=duration_autocomplete)
    @app_commands.guild_only()
    async def jail(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str | None = None,
        reason: app_commands.Range[str, 1, rules.MAX_REASON_LENGTH] | None = None,
    ) -> None:
        settings = await self._authorize(interaction, member)
        if settings is None:
            return
        seconds = await self._read_sentence(interaction, duration)
        if seconds is None:
            return
        refusal = self._jail_refusal(member, settings)
        if refusal:
            return await self._refuse(interaction, f"❌ {refusal}")
        await interaction.response.defer()
        crime = self._reason(reason)
        try:
            release_at, warning = await self._imprison(
                member, interaction.user, settings, seconds, crime
            )
        except JailError as error:
            return await self._announce(interaction, f"❌ {error}", member)
        line = rules.pick_line(
            rules.JAIL_LINES, target=member.mention, time=rules.format_duration(seconds)
        )
        await self._announce(
            interaction,
            f"{line}\n-# Tội danh: {crime} · Ra tù <t:{release_at}:R>{warning}",
            member,
        )

    @app_commands.command(name="unjail", description="📜 [Mod] Ân xá, thả một người ra khỏi tù")
    @app_commands.describe(member="Người được thả")
    @app_commands.guild_only()
    async def unjail(self, interaction: discord.Interaction, member: discord.Member) -> None:
        settings = await self._authorize(interaction, member)
        if settings is None:
            return
        role, _channel = self._jail_parts(interaction.guild, settings)
        inmate = await self.store.inmate(interaction.guild_id, member.id)
        if inmate is None and (role is None or role not in member.roles):
            return await self._refuse(interaction, f"ℹ️ {member.mention} có ở tù đâu.")
        await interaction.response.defer()
        try:
            async with self._locks[interaction.guild_id]:
                _member, failed = await self._free(
                    interaction.guild, member.id, self._audit(interaction.user, "Ân xá")
                )
        except discord.HTTPException as error:
            logger.warning("Không ân xá được user=%s: %s", member.id, error)
            return await self._announce(
                interaction, "❌ Discord không cho mình gỡ role Tù nhân của người này.", member
            )
        text = rules.pick_line(rules.PARDON_LINES, target=member.mention)
        if failed:
            names = ", ".join(channel.mention for channel in failed[:10])
            text += f"\n⚠️ Chưa mở lại được {names}, mình sẽ tự thử lại sau vài phút."
        await self._announce(interaction, text, member)

    @app_commands.command(name="mute", description="🤐 [Mod] Cấm nói một lúc, vẫn đọc được chat")
    @app_commands.describe(
        member="Người bị cấm nói",
        duration="Bao lâu, ví dụ 10m, 2 giờ, 1 ngày (mặc định 10 phút)",
        reason="Tội gì",
    )
    @app_commands.autocomplete(duration=duration_autocomplete)
    @app_commands.guild_only()
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str | None = None,
        reason: app_commands.Range[str, 1, rules.MAX_REASON_LENGTH] | None = None,
    ) -> None:
        if await self._authorize(interaction, member) is None:
            return
        seconds = await self._read_sentence(interaction, duration)
        if seconds is None:
            return
        refusal = self._mute_refusal(member)
        if refusal:
            return await self._refuse(interaction, refusal)
        await interaction.response.defer()
        crime = self._reason(reason)
        # Đúng 28 ngày dễ bị từ chối khi đồng hồ lệch vài giây.
        length = timedelta(seconds=min(seconds, rules.MAX_SENTENCE_SECONDS - 60))
        try:
            await member.timeout(length, reason=self._audit(interaction.user, crime))
        except discord.HTTPException as error:
            logger.warning("Không mute được user=%s: %s", member.id, error)
            return await self._announce(
                interaction, "❌ Discord không cho mình cấm nói người này.", member
            )
        await self.store.add_case(
            interaction.guild_id, member.id, interaction.user.id, "mute", crime, seconds
        )
        line = rules.pick_line(
            rules.MUTE_LINES, target=member.mention, time=rules.format_duration(seconds)
        )
        ends_at = int(time.time() + length.total_seconds())
        await self._announce(
            interaction, f"{line}\n-# Tội danh: {crime} · Nói lại được <t:{ends_at}:R>", member
        )

    @staticmethod
    def _mute_refusal(member: discord.Member) -> str | None:
        me = member.guild.me
        if rules.is_untouchable(member):
            return (
                f"❌ {member.mention} là chủ server hoặc có quyền Administrator "
                "nên Discord không cho cấm nói."
            )
        if not me.guild_permissions.moderate_members or member.top_role >= me.top_role:
            return (
                "❌ Mình cần quyền **Timeout Members** và role của mình phải nằm trên "
                f"role cao nhất của {member.mention}."
            )
        return None

    @app_commands.command(name="unmute", description="🔊 [Mod] Cho một người nói lại")
    @app_commands.describe(member="Người được nói lại")
    @app_commands.guild_only()
    async def unmute(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if await self._authorize(interaction, member) is None:
            return
        if not member.is_timed_out():
            return await self._refuse(interaction, f"ℹ️ {member.mention} có bị cấm nói đâu.")
        refusal = self._mute_refusal(member)
        if refusal:
            return await self._refuse(interaction, refusal)
        await interaction.response.defer()
        try:
            await member.timeout(None, reason=self._audit(interaction.user, "Cho nói lại"))
        except discord.HTTPException as error:
            logger.warning("Không unmute được user=%s: %s", member.id, error)
            return await self._announce(
                interaction, "❌ Discord không cho mình gỡ cấm nói người này.", member
            )
        await self._announce(
            interaction, rules.pick_line(rules.UNMUTE_LINES, target=member.mention), member
        )

    @app_commands.command(name="hoso", description="🪪 Xem thẻ lý lịch: mấy gậy, mấy lần đi tù, tội gì")
    @app_commands.describe(member="Người cần xem, bỏ trống là chính bạn")
    @app_commands.guild_only()
    async def hoso(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        settings = await self.store.settings(interaction.guild_id)
        if not settings.enabled:
            return await self._refuse(interaction, rules.DISABLED_MESSAGE)
        person = member or interaction.user
        await interaction.response.defer()
        inmate = await self.store.inmate(interaction.guild_id, person.id)
        content = (
            f"🚨 {person.mention} đang ngồi tù, ra <t:{inmate.release_at}:R>"
            if self._serving(inmate) else None
        )
        try:
            image = await self.build_card(interaction.guild, person)
        except Exception:
            # Thẻ chỉ để đẹp; vẽ hỏng thì vẫn phải xem được hồ sơ.
            logger.exception("Không vẽ được thẻ lý lịch user=%s", person.id)
            return await interaction.followup.send(
                embed=await self.build_record(interaction.guild_id, person),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await interaction.followup.send(
            content=content,
            file=discord.File(
                io.BytesIO(image), "ly-lich.png",
                description=f"Thẻ lý lịch của {person.display_name}",
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def build_card(self, guild: discord.Guild, person) -> bytes:
        summary = await self.store.summary(guild.id, person.id)
        cases = await self.store.recent_cases(guild.id, person.id, MAX_ROWS)
        inmate = await self.store.inmate(guild.id, person.id)
        try:
            avatar = await asyncio.wait_for(
                person.display_avatar.replace(size=256, format="png").read(),
                AVATAR_TIMEOUT_SECONDS,
            )
        except (discord.DiscordException, aiohttp.ClientError, asyncio.TimeoutError) as error:
            logger.warning("Không tải được avatar user=%s: %s", person.id, error)
            avatar = None
        data = CardData(
            name=person.display_name,
            username=person.name,
            title=rules.record_title(summary.warnings, summary.jails, summary.mutes),
            joined_at=getattr(person, "joined_at", None),
            active_warnings=summary.active_warnings,
            warning_limit=rules.WARNINGS_PER_JAIL,
            warnings=summary.warnings,
            jails=summary.jails,
            jail_time=rules.format_duration(summary.jail_seconds),
            mutes=summary.mutes,
            in_jail=self._serving(inmate),
            avatar=avatar,
            rows=[
                CardRow(
                    case.case_no, case.action, case.reason, case.created_at,
                    rules.format_duration(case.duration) if case.duration else "",
                    case.status == "revoked",
                )
                for case in cases
            ],
        )
        return await asyncio.to_thread(render_card, data)

    async def build_record(self, guild_id: int, person) -> discord.Embed:
        summary = await self.store.summary(guild_id, person.id)
        inmate = await self.store.inmate(guild_id, person.id)
        lines = [
            f"**{rules.record_title(summary.warnings, summary.jails, summary.mutes)}**",
            "",
            f"🥢 Gậy hiện tại: **{summary.active_warnings}/{rules.WARNINGS_PER_JAIL}** "
            f"(tổng cộng {summary.warnings})",
            f"⛓️ Đi tù: **{summary.jails}** lần"
            + (f", tổng án {rules.format_duration(summary.jail_seconds)}" if summary.jails else ""),
            f"🤐 Bị cấm nói: **{summary.mutes}** lần",
        ]
        if self._serving(inmate):
            lines.append(f"🚨 **Đang ngồi tù**, ra <t:{inmate.release_at}:R>")
        cases = await self.store.recent_cases(guild_id, person.id)
        if cases:
            icons = {"warn": "🥢", "jail": "⛓️", "mute": "🤐"}
            lines += ["", "**Tiền án gần đây**"]
            for case in cases:
                length = f" {rules.format_duration(case.duration)}" if case.duration else ""
                body = f"{icons.get(case.action, '•')}{length} {case.reason}"
                if case.status == "revoked":
                    body = f"~~{body}~~ (đã gỡ)"
                lines.append(f"`#{case.case_no}` {body} · <t:{case.created_at}:R>")
        embed = discord.Embed(
            title=f"📁 Hồ sơ của {person.display_name}"[:256],
            description="\n".join(lines),
            color=0xED4245 if self._serving(inmate) else 0x5865F2,
        )
        embed.set_thumbnail(url=person.display_avatar.url)
        return embed


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Moderation(bot))
