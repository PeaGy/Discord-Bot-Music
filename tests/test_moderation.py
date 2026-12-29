"""Playful moderation: warnings, mutes, and a jail that always lets people out."""

from __future__ import annotations

import asyncio
import io
import sqlite3
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

import moderation as rules
from commands.moderation import JAIL_TOPIC, Moderation, can_see, missing_permissions
from commands.settings import ModerationSettingsView, Settings, describe_jail_build
from features.ai_chat import TOOLS
from moderation import Inmate, ModerationStore
from record_card import CardData, CardRow, clean_text, render_card

GUILD = 100
BOT = 1
OWNER = 2


def http_error(cls=discord.Forbidden, status=403):
    return cls(SimpleNamespace(status=status, reason="no"), "no")


class Role:
    def __init__(self, role_id, position):
        self.id, self.position, self.mention = role_id, position, f"<@&{role_id}>"
        self.permissions = discord.Permissions.none()

    def __gt__(self, other):
        return self.position > other.position

    def __ge__(self, other):
        return self.position >= other.position


class Channel:
    """Text channel keeping real overwrites, so the jail layout can be checked."""

    kind = discord.TextChannel

    def __init__(self, channel_id, overwrites=None, fail=False):
        self.id, self.mention, self.fail = channel_id, f"<#{channel_id}>", fail
        self.overwrites = dict(overwrites or {})
        self.send = AsyncMock()
        self.edits, self.topic = 0, None

    @property
    def __class__(self):
        return self.kind

    def overwrites_for(self, target):
        return self.overwrites.get(target, discord.PermissionOverwrite())

    async def set_permissions(self, target, *, overwrite, reason=None):
        if self.fail:
            raise self.fail if isinstance(self.fail, Exception) else http_error()
        self.edits += 1
        if overwrite is None:
            self.overwrites.pop(target, None)
        else:
            self.overwrites[target] = overwrite


    async def edit(self, *, topic, reason=None):
        self.topic = topic


class Category(Channel):
    kind = discord.CategoryChannel


class Person(SimpleNamespace):
    """Passes isinstance(discord.Member); a real spec mock is slow to create."""

    __class__ = discord.Member
    __hash__ = object.__hash__
    __eq__ = object.__eq__


def make_member(guild, user_id, *, position=1, roles=(), mod=False, admin=False, bot=False):
    member = Person()
    member.id, member.guild, member.bot = user_id, guild, bot
    member.mention, member.display_name = f"<@{user_id}>", f"user{user_id}"
    member.guild_permissions = discord.Permissions(
        administrator=admin, moderate_members=mod
    )
    member.top_role = Role(user_id * 1000, position)
    member.roles = list(roles)
    member.voice = None
    member.is_timed_out = MagicMock(return_value=False)
    member.timeout, member.move_to = AsyncMock(), AsyncMock()
    member.name, member.joined_at = f"user{user_id}", None
    picture = io.BytesIO()
    Image.new("RGB", (64, 64), "green").save(picture, "PNG")
    asset = SimpleNamespace(url="https://example.com/a.png", read=AsyncMock(return_value=picture.getvalue()))
    asset.replace = MagicMock(return_value=asset)
    member.display_avatar = asset

    async def add_roles(role, reason=None):
        member.roles.append(role)

    async def remove_roles(role, reason=None):
        if role in member.roles:
            member.roles.remove(role)

    member.add_roles = AsyncMock(side_effect=add_roles)
    member.remove_roles = AsyncMock(side_effect=remove_roles)
    guild.members[user_id] = member
    return member


def make_guild():
    guild = SimpleNamespace(
        id=GUILD, name="Hội bạn 🍐", owner_id=OWNER, unavailable=False, members={}, roles={}, channels=[],
    )
    guild.default_role = Role(GUILD, 0)
    guild.default_role.permissions = discord.Permissions(view_channel=True)
    guild.get_member = guild.members.get
    guild.fetch_member = AsyncMock(side_effect=lambda _id: (_ for _ in ()).throw(
        http_error(discord.NotFound, 404)))
    guild.get_role = guild.roles.get
    guild.get_channel = lambda cid: next((c for c in guild.channels if c.id == cid), None)
    me = make_member(guild, BOT, position=50, bot=True)
    me.guild_permissions = discord.Permissions(
        manage_roles=True, manage_channels=True, moderate_members=True, move_members=True,
        use_application_commands=True,
    )
    guild.me = me

    async def create_role(**kwargs):
        role = Role(700, 1)
        guild.roles[role.id] = role
        return role

    async def create_text_channel(name, *, overwrites, **kwargs):
        channel = Channel(800, overwrites)
        guild.channels.append(channel)
        return channel

    guild.create_role = AsyncMock(side_effect=create_role)
    guild.create_text_channel = AsyncMock(side_effect=create_text_channel)
    return guild


class ModerationCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "moderation.db"
        self.store = ModerationStore(self.path)
        await self.store.init()
        # Giữ một kết nối mở để SQLite khỏi dọn WAL sau từng lệnh; test chạy nhanh hơn hẳn.
        self.keep_open = sqlite3.connect(self.path)
        self.keep_open.execute("SELECT * FROM moderation_cases").fetchall()
        self.guild = make_guild()
        self.bot = SimpleNamespace(
            user=SimpleNamespace(id=BOT),
            get_user=lambda uid: None,
            fetch_user=AsyncMock(side_effect=http_error(discord.NotFound, 404)),
            get_guild=lambda gid: self.guild if gid == GUILD else None,
            dispatch=MagicMock(),
        )
        self.cog = Moderation(self.bot, self.store)
        self.mod = make_member(self.guild, 10, position=5, mod=True)
        self.friend = make_member(self.guild, 20, position=2)

    async def asyncTearDown(self):
        self.keep_open.close()
        self.tempdir.cleanup()

    async def build(self):
        self.guild.channels += [Channel(31), Channel(32)]
        result = await self.cog.build_jail(self.guild, OWNER)
        self.role, self.jail = result.role, result.channel
        return result

    def interaction(self, actor):
        return SimpleNamespace(
            guild_id=GUILD, guild=self.guild, user=actor,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def run_command(self, command, actor, *args):
        """Return (public text, private refusal)."""
        interaction = self.interaction(actor)
        await command.callback(self.cog, interaction, *args)
        public = interaction.followup.send.await_args
        private = interaction.response.send_message.await_args
        if private and "embed" not in private.kwargs:
            self.assertTrue(private.kwargs["ephemeral"])
        self.last = interaction
        return (public.args[0] if public else None), (
            private.args[0] if private and private.args else None
        )


class DurationTests(unittest.TestCase):
    def test_vietnamese_and_short_forms(self):
        for text, seconds in {
            "10m": 600, "10": 600, "2 giờ": 7200, "1h30": 5400, "1h30p": 5400,
            "1 ngày": 86400, "1 tuần": 604800, "90 giây": 90, "1 tiếng 5 phút": 3900,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(rules.parse_duration(text), seconds)

    def test_nonsense_is_rejected(self):
        for text in ("", "abc", "5 tháng", "10m abc", "0", "-5m", None):
            with self.subTest(text=text):
                self.assertIsNone(rules.parse_duration(text))

    def test_every_line_can_be_filled_in(self):
        for name in dir(rules):
            if name.endswith("_LINES"):
                for line in getattr(rules, name):
                    self.assertTrue(line.format(target="A", time="1 phút", limit=3))


class PermissionTests(ModerationCase):
    async def test_ordinary_member_is_refused_privately(self):
        for command in (Moderation.warn, Moderation.jail, Moderation.mute,
                        Moderation.unwarn, Moderation.unjail, Moderation.unmute):
            with self.subTest(command=command.name):
                public, private = await self.run_command(command, self.friend, self.mod)
                self.assertIsNone(public)
                self.assertIn("đâu phải mod", private)

    async def test_chosen_role_makes_a_moderator(self):
        role = Role(900, 1)
        helper = make_member(self.guild, 30, position=1, roles=[role])
        await self.store.set_mod_roles(GUILD, [900])
        public, private = await self.run_command(Moderation.warn, helper, self.friend)
        self.assertIsNone(private)
        self.assertIn("1/3", public)

    async def test_who_cannot_be_punished(self):
        boss = make_member(self.guild, 40, position=9, mod=True)
        owner = make_member(self.guild, OWNER, position=1)
        robot = make_member(self.guild, 41, bot=True)
        for target, words in (
            (self.guild.me, "Lê"), (robot, "bot"), (self.mod, "tự thú"),
            (owner, "chủ server"), (boss, "chức cao hơn"),
        ):
            with self.subTest(target=target.id):
                public, private = await self.run_command(Moderation.warn, self.mod, target)
                self.assertIsNone(public)
                self.assertIn(words, private)

    async def test_equal_mods_and_decorative_roles_are_fair_game(self):
        equal = make_member(self.guild, 42, position=5, mod=True)
        shiny = make_member(self.guild, 43, position=30)
        for target in (equal, shiny):
            public, private = await self.run_command(Moderation.warn, self.mod, target)
            self.assertIsNone(private)
            self.assertIn("1/3", public)

    async def test_switch_turns_commands_off(self):
        await self.store.set_enabled(GUILD, False, 1)
        for command in (Moderation.warn, Moderation.hoso):
            _public, private = await self.run_command(command, self.mod, self.friend)
            self.assertEqual(private, rules.DISABLED_MESSAGE)

    async def test_person_who_left_is_reported(self):
        gone = SimpleNamespace(id=77, bot=False, mention="<@77>")
        _public, private = await self.run_command(Moderation.warn, self.mod, gone)
        self.assertIn("không còn trong server", private)

    def test_ai_cannot_moderate(self):
        names = {tool["function"]["name"] for tool in TOOLS}
        self.assertFalse(names & {"warn", "jail", "unjail", "mute", "unmute"})


class WarningTests(ModerationCase):
    async def test_three_warnings_become_ten_minutes_in_jail_and_reset(self):
        await self.build()
        for count in (1, 2):
            public, _ = await self.run_command(Moderation.warn, self.mod, self.friend, "spam")
            self.assertIn(f"{count}/3", public)
            self.assertNotIn(self.role, self.friend.roles)
        before = int(time.time())
        public, _ = await self.run_command(Moderation.warn, self.mod, self.friend, "spam")
        self.assertIn("3/3", public)
        self.assertIn("10 phút", public)
        self.assertIn(self.role, self.friend.roles)
        inmate = await self.store.inmate(GUILD, 20)
        self.assertAlmostEqual(inmate.release_at, before + 600, delta=30)
        summary = await self.store.summary(GUILD, 20)
        self.assertEqual((summary.active_warnings, summary.warnings, summary.jails), (0, 3, 1))

    async def test_warnings_in_jail_add_to_the_sentence(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend, "1 giờ", "quậy")
        for _ in range(3):
            await self.run_command(Moderation.warn, self.mod, self.friend)
        inmate = await self.store.inmate(GUILD, 20)
        self.assertAlmostEqual(inmate.release_at, time.time() + 4200, delta=30)
        self.assertEqual(self.friend.roles.count(self.role), 2)  # Discord bỏ qua role trùng

    async def test_without_a_jail_the_warnings_are_kept(self):
        for _ in range(3):
            public, _ = await self.run_command(Moderation.warn, self.mod, self.friend)
        self.assertIn("chưa có nhà tù", public)
        self.assertEqual((await self.store.summary(GUILD, 20)).active_warnings, 3)

    async def test_unwarn_removes_one_and_says_so_when_there_is_none(self):
        await self.run_command(Moderation.warn, self.mod, self.friend)
        await self.run_command(Moderation.warn, self.mod, self.friend)
        public, _ = await self.run_command(Moderation.unwarn, self.mod, self.friend)
        self.assertIn("1/3", public)
        await self.run_command(Moderation.unwarn, self.mod, self.friend)
        public, private = await self.run_command(Moderation.unwarn, self.mod, self.friend)
        self.assertIsNone(public)
        self.assertIn("không có gậy", private)

    async def test_reason_cannot_ping_everyone(self):
        public, _ = await self.run_command(
            Moderation.warn, self.mod, self.friend, "@everyone\n\n<@&5> vào xem"
        )
        self.assertIn("@everyone <@&5> vào xem", public)
        mentions = self.last.followup.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.everyone)
        self.assertFalse(mentions.roles)
        self.assertEqual(mentions.users, [self.friend])


class JailTests(ModerationCase):
    async def test_jail_keeps_other_roles_and_releases_on_time(self):
        await self.build()
        own = Role(901, 1)
        self.friend.roles.append(own)
        self.friend.voice = object()
        public, _ = await self.run_command(
            Moderation.jail, self.mod, self.friend, "30m", "spam meme nhạt"
        )
        self.assertIn("30 phút", public)
        self.assertIn("spam meme nhạt", public)
        self.assertEqual(self.friend.roles, [own, self.role])
        self.friend.move_to.assert_awaited_once_with(None, reason="Vào tù")
        self.assertIn("<@20>", self.jail.send.await_args.args[0])
        self.bot.dispatch.assert_called_once_with("member_jailed", self.friend)

        await self.cog.release_due()
        self.assertIn(self.role, self.friend.roles)

        # Peto khởi động lại: chỉ còn dữ liệu trên ổ đĩa.
        inmate = await self.store.inmate(GUILD, 20)
        await self.store.put_inmate(Inmate(
            GUILD, 20, 10, "x", inmate.started_at, int(time.time()) - 1
        ))
        restarted = Moderation(self.bot, ModerationStore(self.path))
        await restarted.release_due()
        self.assertEqual(self.friend.roles, [own])
        self.assertIsNone(await self.store.inmate(GUILD, 20))

    async def test_bad_or_out_of_range_time_is_refused(self):
        await self.build()
        for text in ("mãi mãi", "10 giây", "29 ngày"):
            with self.subTest(text=text):
                public, private = await self.run_command(
                    Moderation.jail, self.mod, self.friend, text
                )
                self.assertIsNone(public)
                self.assertTrue(private.startswith("❌"))
        self.friend.add_roles.assert_not_awaited()

    async def test_admin_and_missing_jail_are_explained(self):
        _, private = await self.run_command(Moderation.jail, self.mod, self.friend)
        self.assertIn("/settings moderation", private)
        await self.build()
        admin = make_member(self.guild, 50, position=1, admin=True)
        _, private = await self.run_command(Moderation.jail, self.mod, admin)
        self.assertIn("Administrator", private)

    async def test_failed_role_leaves_no_ghost_inmate(self):
        await self.build()
        self.friend.add_roles = AsyncMock(side_effect=http_error())
        with self.assertLogs("commands.moderation", "WARNING"):
            public, _ = await self.run_command(Moderation.jail, self.mod, self.friend)
        self.assertIn("không cho mình gắn role", public)
        self.assertIsNone(await self.store.inmate(GUILD, 20))
        self.assertEqual((await self.store.summary(GUILD, 20)).jails, 0)

    async def test_inmate_moderator_cannot_give_orders_or_free_themselves(self):
        await self.build()
        other = make_member(self.guild, 60, position=5, mod=True)
        await self.run_command(Moderation.jail, self.mod, other)
        for command, target in ((Moderation.unjail, other), (Moderation.warn, self.friend)):
            _, private = await self.run_command(command, other, target)
            self.assertIn("ngồi tù", private)
        public, _ = await self.run_command(Moderation.unjail, self.mod, other)
        self.assertIsNotNone(public)
        self.assertNotIn(self.role, other.roles)

    async def test_pardon_works_before_discord_reports_the_new_role(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend)
        self.friend.roles.clear()  # cache chưa cập nhật
        await self.run_command(Moderation.unjail, self.mod, self.friend)
        self.friend.remove_roles.assert_awaited_once()

    async def test_unjail_someone_who_is_free(self):
        await self.build()
        _, private = await self.run_command(Moderation.unjail, self.mod, self.friend)
        self.assertIn("có ở tù đâu", private)

    async def test_failed_release_keeps_the_record_and_waits_before_retrying(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend)
        await self.store.put_inmate(Inmate(GUILD, 20, 10, "x", 0, 1))
        working = self.friend.remove_roles
        self.friend.remove_roles = AsyncMock(side_effect=http_error())
        with self.assertLogs("commands.moderation", "WARNING"):
            await self.cog.release_due()
        await self.cog.release_due()
        self.friend.remove_roles.assert_awaited_once()
        self.assertIsNotNone(await self.store.inmate(GUILD, 20))

        self.friend.remove_roles = working
        self.cog._release_retry_at.clear()
        await self.cog.release_due()
        self.assertNotIn(self.role, self.friend.roles)

    async def test_new_sentence_wins_over_a_release_already_in_progress(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend)
        stale = Inmate(GUILD, 20, 10, "x", 0, 1)
        self.store.due_inmates = AsyncMock(return_value=[stale])
        await self.cog.release_due()
        self.assertIn(self.role, self.friend.roles)

    async def test_leaving_and_rejoining_does_not_escape(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend)
        back = make_member(self.guild, 20, position=1)
        await self.cog.on_member_join(back)
        self.assertEqual(back.roles, [self.role])
        self.assertIn("vượt ngục", self.jail.send.await_args.args[0])
        stranger = make_member(self.guild, 21)
        await self.cog.on_member_join(stranger)
        self.assertEqual(stranger.roles, [])

    async def test_expired_inmate_who_left_is_forgotten(self):
        await self.build()
        await self.store.put_inmate(Inmate(GUILD, 999, 10, "x", 0, 1))
        await self.cog.release_due()
        self.assertIsNone(await self.store.inmate(GUILD, 999))


class EscapeTests(ModerationCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend, "10m", "quậy")
        self.jail.send.reset_mock()

    async def dig(self, *, win=False, text="!đào", author=None, channel=None):
        message = SimpleNamespace(
            guild=self.guild, author=author or self.friend, content=text,
            channel=channel or self.jail, add_reaction=AsyncMock(),
        )
        with patch("moderation.random.random", return_value=0.0199 if win else 0.02):
            await self.cog.on_message(message)
        return message

    async def rest(self):
        log = await self.store.escape_log(GUILD, 20)
        await self.store.save_escape_log(GUILD, 20, replace(log, last_at=0))

    async def test_failing_is_public_and_shows_the_new_total(self):
        before = (await self.store.inmate(GUILD, 20)).release_at
        await self.dig()
        text = self.jail.send.await_args.args[0]
        self.assertIn("<@20>", text)
        self.assertIn("tăng thêm **5 phút**, tổng: **15 phút**", text)
        self.assertFalse(self.jail.send.await_args.kwargs["allowed_mentions"].users)
        self.assertEqual((await self.store.inmate(GUILD, 20)).release_at, before + 300)
        await self.rest()
        await self.dig(text=" !DAO ")
        self.assertIn("tổng: **20 phút**", self.jail.send.await_args.args[0])

    async def test_two_percent_wins_freedom_and_opens_the_channels(self):
        await self.dig(win=True)
        self.assertIn(
            self.jail.send.await_args.args[0],
            [line.format(target="<@20>") for line in rules.ESCAPE_WIN_LINES],
        )
        self.assertNotIn(self.role, self.friend.roles)
        self.assertIsNone(await self.store.inmate(GUILD, 20))
        self.assertEqual(await self.store.escape_log(GUILD, 20), rules.EscapeLog())

    async def test_winning_still_frees_when_discord_hiccups(self):
        working = self.friend.remove_roles
        self.friend.remove_roles = AsyncMock(side_effect=http_error())
        with self.assertLogs("commands.moderation", "WARNING"):
            await self.dig(win=True)
        self.friend.remove_roles = working
        await self.cog.release_due()
        self.assertNotIn(self.role, self.friend.roles)

    async def test_too_soon_costs_nothing_and_stays_quiet(self):
        await self.dig()
        before = await self.store.inmate(GUILD, 20)
        self.jail.send.reset_mock()
        message = await self.dig(win=True)
        message.add_reaction.assert_awaited_once_with("⏳")
        self.jail.send.assert_not_awaited()
        self.assertEqual(await self.store.inmate(GUILD, 20), before)

    async def test_two_hours_is_the_limit_until_a_new_sentence(self):
        await self.store.save_escape_log(GUILD, 20, rules.EscapeLog(23, 6900, 0))
        await self.dig()
        await self.rest()
        message = await self.dig(win=True)
        message.add_reaction.assert_awaited_once_with("🔒")
        self.assertIn(self.role, self.friend.roles)
        await self.run_command(Moderation.jail, self.mod, self.friend, "10m")
        self.assertEqual((await self.store.escape_log(GUILD, 20)).attempts, 0)

    async def test_only_inmates_inside_the_jail_can_dig(self):
        message = await self.dig(win=True, author=self.mod)
        message.add_reaction.assert_awaited_once_with("🤨")
        for text, channel in (("!đào", self.guild.channels[0]), ("đào hầm đi", self.jail)):
            message = await self.dig(win=True, text=text, channel=channel)
            message.add_reaction.assert_not_awaited()
        self.assertIn(self.role, self.friend.roles)

    async def test_welcome_message_explains_the_game(self):
        await self.run_command(Moderation.jail, self.mod, self.friend)
        welcome = self.jail.send.await_args.args[0]
        for words in ("`!đào` để vượt ngục: 2%", rules.PENANCE_TEXT, "`!án`"):
            self.assertIn(words, welcome)
            self.assertIn(words.strip("`").split("`")[0], JAIL_TOPIC)
        self.assertLessEqual(len(JAIL_TOPIC), 1024)

    async def copy(self, text=rules.PENANCE_TEXT, author=None, rest=True):
        if rest:
            log = await self.store.penance_log(GUILD, 20)
            await self.store.save_penance_log(GUILD, 20, replace(log, last_at=0))
        message = await self.dig(text=text, author=author)
        self.jail.send.assert_not_awaited()
        return message.add_reaction.await_args.args[0]

    async def test_copying_takes_a_minute_off_up_to_half_the_sentence(self):
        start = (await self.store.inmate(GUILD, 20)).release_at
        self.assertEqual([await self.copy() for _ in range(6)], ["✅"] * 5 + ["🔒"])
        self.assertEqual((await self.store.inmate(GUILD, 20)).release_at, start - 300)
        self.assertEqual((await self.store.penance_log(GUILD, 20)).count, 5)
        # Đào hụt làm án dài ra thì được chép thêm; án mới thì đếm lại từ đầu.
        await self.dig()
        self.jail.send.reset_mock()
        self.assertEqual(await self.copy(), "✅")
        await self.run_command(Moderation.jail, self.mod, self.friend, "10m")
        self.assertEqual(await self.store.penance_log(GUILD, 20), rules.PenanceLog())

    async def test_only_correct_copies_once_a_minute_count(self):
        self.assertEqual(await self.copy("EM XIN LỖI mommy ducky em hứa không tái phạm!!!"), "✅")
        self.assertEqual(await self.copy(rest=False), "⏳")
        for wrong in ("em xin loi mommy ducky em hua khong tai pham", "Em xin lỗi mommy Ducky"):
            self.assertEqual(await self.copy(wrong), "❌")
        self.assertEqual(await self.copy(author=self.mod), "🤨")
        self.assertIsNone(rules.jail_action("em xin lỗi mọi người"))
        self.assertEqual((await self.store.penance_log(GUILD, 20)).count, 1)

    async def test_last_minute_copy_lets_them_out(self):
        inmate = await self.store.inmate(GUILD, 20)
        now = int(time.time())
        await self.store.put_inmate(replace(inmate, started_at=now - 600, release_at=now + 30))
        self.assertEqual(await self.copy(), "✅")
        await self.cog.release_due()
        self.assertNotIn(self.role, self.friend.roles)

    async def status(self, author=None, **delete):
        message = SimpleNamespace(
            guild=self.guild, author=author or self.friend, content="!AN", channel=self.jail,
            add_reaction=AsyncMock(), delete=AsyncMock(**delete),
        )
        await self.cog.on_message(message)
        return message

    async def test_status_shows_progress_then_cleans_up(self):
        await self.dig()
        self.jail.send.reset_mock()
        await self.copy()
        message = await self.status()
        text, options = self.jail.send.await_args.args[0], self.jail.send.await_args.kwargs
        self.assertIn("chép phạt **1 lần** (giảm 1 phút)", text)
        self.assertIn("vượt ngục hụt **1 lần** (cộng 5 phút)", text)
        self.assertEqual(options["delete_after"], 10)
        message.delete.assert_awaited_once_with(delay=10)

    async def test_status_spam_is_swept_away(self):
        await self.status()
        self.assertIn("chưa chép phạt", self.jail.send.await_args.args[0])
        again = await self.status()
        again.delete.assert_awaited_once_with()
        blocked = await self.status(side_effect=http_error())
        blocked.add_reaction.assert_awaited_once_with("⏳")
        self.jail.send.assert_awaited_once()
        outsider = await self.status(author=self.mod)
        outsider.add_reaction.assert_awaited_once_with("🤨")

    def test_the_odds_really_are_two_percent(self):
        import random
        random.seed(1)
        wins = sum(rules.escape_succeeds() for _ in range(200_000))
        self.assertAlmostEqual(wins / 200_000, 0.02, delta=0.002)


class BuildJailTests(ModerationCase):
    async def test_hides_everything_but_the_jail_and_can_run_twice(self):
        fan = Role(902, 3)
        locked = Channel(33, fail=True)
        special = Channel(34, {fan: discord.PermissionOverwrite(view_channel=True)})
        self.guild.channels += [Category(30), locked, special]
        with self.assertLogs("commands.moderation", "WARNING"):
            result = await self.build()
        self.assertEqual(result.locked, 3)  # 31, 32, 34
        self.assertEqual(result.failed, [locked])
        self.assertTrue(self.jail.overwrites_for(self.role).send_messages)
        self.assertIs(self.jail.overwrites_for(self.role).view_channel, True)
        self.assertIs(self.guild.channels[0].overwrites_for(self.role).view_channel, False)
        self.assertIs(special.overwrites_for(fan).view_channel, True)
        text = describe_jail_build(result)
        self.assertIn("<#33>", text)
        self.assertNotIn("<#34>", text)

        locked.fail = False
        again = await self.cog.build_jail(self.guild, OWNER)
        self.assertEqual((again.locked, again.failed), (4, []))
        self.guild.create_role.assert_awaited_once()
        self.guild.create_text_channel.assert_awaited_once()

    async def test_visitors_can_look_but_not_talk(self):
        everyone, warden = self.guild.default_role, Role(903, 4)
        self.guild.roles[903] = warden
        await self.build()
        visitors = self.jail.overwrites_for(everyone)
        self.assertIs(visitors.send_messages, False)
        self.assertIsNone(visitors.view_channel)
        self.assertIs(self.jail.overwrites_for(self.role).send_messages, True)
        self.assertIs(self.jail.overwrites_for(self.role).use_application_commands, False)

        # Nhà tù xây từ bản cũ: bấm lại là được sửa, và role mod mới chọn cũng chat được.
        del self.jail.overwrites[everyone]
        self.jail.overwrites[self.role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        )
        await self.store.set_mod_roles(GUILD, [903, 904])
        await self.cog.build_jail(self.guild, OWNER)
        self.assertIs(self.jail.overwrites_for(everyone).send_messages, False)
        self.assertIs(self.jail.overwrites_for(warden).send_messages, True)
        self.assertIs(self.jail.overwrites_for(self.role).use_application_commands, False)

        # Admin tự mở chat thì tôn trọng.
        self.jail.overwrites[everyone] = discord.PermissionOverwrite(send_messages=True)
        await self.cog.build_jail(self.guild, OWNER)
        self.assertIs(self.jail.overwrites_for(everyone).send_messages, True)

    async def test_topic_teaches_the_escape_without_touching_a_custom_one(self):
        await self.build()
        for topic, expected in (
            ("Nơi bóc lịch. Ra vào do mod quyết định.", JAIL_TOPIC), ("", JAIL_TOPIC),
            ("Luật tù do mình viết", "Luật tù do mình viết"),
        ):
            with self.subTest(topic=topic):
                self.jail.topic = topic
                await self.cog.build_jail(self.guild, OWNER)
                self.assertEqual(self.jail.topic, expected)

    async def test_new_channel_is_hidden_from_inmates(self):
        await self.build()
        fresh = Channel(35)
        fresh.guild = self.guild
        await self.cog.on_guild_channel_create(fresh)
        self.assertIs(fresh.overwrites_for(self.role).view_channel, False)
        self.jail.guild = self.guild
        await self.cog.on_guild_channel_create(self.jail)
        self.assertIs(self.jail.overwrites_for(self.role).view_channel, True)


class ChannelLockTests(ModerationCase):
    """Kênh mở riêng cho một role: khóa theo từng người, ra tù trả lại y như cũ."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fan = Role(902, 3)
        self.friend.roles.append(self.fan)
        allow = discord.PermissionOverwrite(view_channel=True)
        self.lounge = Channel(41, {self.fan: allow})
        self.vip = Channel(42, {
            self.friend: discord.PermissionOverwrite(view_channel=True, send_messages=False)
        })
        self.quiet = Channel(43, {self.friend: discord.PermissionOverwrite(send_messages=False)})
        self.category = Category(44, {self.fan: allow})
        self.guild.channels += [self.lounge, self.vip, self.quiet, self.category]
        await self.build()

    def visible(self, member):
        return {
            channel.id for channel in self.guild.channels
            if not isinstance(channel, discord.CategoryChannel)
            and can_see(channel, member, self.role)
        }

    async def expire(self, user_id=20):
        inmate = await self.store.inmate(GUILD, user_id)
        await self.store.put_inmate(Inmate(GUILD, user_id, 10, "x", inmate.started_at, 1))

    async def test_inmate_sees_only_the_jail_then_everything_is_put_back(self):
        before = {c.id: dict(c.overwrites) for c in self.guild.channels}
        self.assertEqual(self.visible(self.friend), {41, 42, self.jail.id})
        public, _ = await self.run_command(Moderation.jail, self.mod, self.friend)
        self.assertNotIn("vẫn thấy", public)
        self.assertEqual(self.visible(self.friend), {self.jail.id})
        # Người khác cùng role không bị gì, danh mục không bị đụng tới.
        other = make_member(self.guild, 21, roles=[self.fan])
        self.assertNotIn(other, self.lounge.overwrites)
        self.assertEqual(self.category.overwrites, before[44])

        await self.expire()
        await Moderation(self.bot, ModerationStore(self.path)).release_due()
        self.assertEqual({c.id: dict(c.overwrites) for c in self.guild.channels}, before)
        self.assertEqual(await self.store.locks(GUILD, 20), {})

    async def test_jailing_twice_still_restores_the_first_state(self):
        await self.run_command(Moderation.jail, self.mod, self.friend, "10m")
        await self.run_command(Moderation.jail, self.mod, self.friend, "1h")
        # Bigdeck chỉ ra chào khi mới vào, không chào lại lúc đổi án.
        self.bot.dispatch.assert_called_once_with("member_jailed", self.friend)
        await self.run_command(Moderation.unjail, self.mod, self.friend)
        self.assertNotIn(self.friend, self.lounge.overwrites)
        self.assertIs(self.vip.overwrites_for(self.friend).view_channel, True)
        self.assertIs(self.vip.overwrites_for(self.friend).send_messages, False)

    async def test_channel_peto_cannot_lock_is_reported_and_not_remembered(self):
        self.lounge.fail = True
        with self.assertLogs("commands.moderation", "WARNING"):
            public, _ = await self.run_command(Moderation.jail, self.mod, self.friend)
        self.assertIn("vẫn thấy: <#41>", public)
        self.assertEqual(set(await self.store.locks(GUILD, 20)), {42})

    async def test_uncertain_failure_is_remembered_for_release(self):
        self.lounge.fail = http_error(discord.DiscordServerError, 500)
        with self.assertLogs("commands.moderation", "WARNING"):
            await self.run_command(Moderation.jail, self.mod, self.friend)
        self.assertEqual(set(await self.store.locks(GUILD, 20)), {41, 42})

    async def test_failed_unlock_is_retried_until_it_works(self):
        await self.run_command(Moderation.jail, self.mod, self.friend, "1h")
        self.lounge.fail = True
        with self.assertLogs("commands.moderation", "WARNING"):
            public, _ = await self.run_command(Moderation.unjail, self.mod, self.friend)
        self.assertIn("Chưa mở lại được <#41>", public)
        self.assertNotIn(self.role, self.friend.roles)
        self.assertEqual(set(await self.store.locks(GUILD, 20)), {41})
        # Không bị nhốt lại vì án đã hết, và lần thử sau mở được.
        self.lounge.fail = False
        self.cog._release_retry_at.clear()
        await self.store.put_inmate(Inmate(GUILD, 20, 10, "x", 0, 1))
        await self.cog.release_due()
        self.assertNotIn(self.friend, self.lounge.overwrites)
        self.assertIsNone(await self.store.inmate(GUILD, 20))

    async def test_person_who_left_is_unlocked_and_deleted_channels_are_forgotten(self):
        await self.run_command(Moderation.jail, self.mod, self.friend)
        self.guild.members.pop(20)
        self.guild.channels.remove(self.vip)
        self.bot.fetch_user = AsyncMock(return_value=self.friend)
        await self.expire()
        await self.cog.release_due()
        self.assertNotIn(self.friend, self.lounge.overwrites)
        self.assertEqual(await self.store.locks(GUILD, 20), {})
        self.assertIsNone(await self.store.inmate(GUILD, 20))

    async def test_new_role_or_channel_does_not_open_the_cell(self):
        plain = make_member(self.guild, 22)
        await self.run_command(Moderation.jail, self.mod, plain)
        self.assertEqual(self.visible(plain), {self.jail.id})
        before = SimpleNamespace(roles=list(plain.roles))
        plain.roles.append(self.fan)
        self.assertEqual(self.visible(plain), {41, self.jail.id})
        await self.cog.on_member_update(before, plain)
        self.assertEqual(self.visible(plain), {self.jail.id})

        fresh = Channel(45, {self.fan: discord.PermissionOverwrite(view_channel=True)})
        fresh.guild = self.guild
        self.guild.channels.append(fresh)
        await self.cog.on_guild_channel_create(fresh)
        self.assertEqual(self.visible(plain), {self.jail.id})

    async def test_free_people_are_left_alone(self):
        await self.cog.on_member_update(SimpleNamespace(roles=[]), self.friend)
        self.assertEqual((self.lounge.edits, self.vip.edits), (1, 1))  # chỉ lúc xây nhà tù


class MuteTests(ModerationCase):
    async def test_mute_and_unmute_use_discord_timeout(self):
        public, _ = await self.run_command(Moderation.mute, self.mod, self.friend, "28 ngày")
        self.assertIn("28 ngày", public)
        length = self.friend.timeout.await_args.args[0].total_seconds()
        self.assertLess(length, rules.MAX_SENTENCE_SECONDS)
        _, private = await self.run_command(Moderation.unmute, self.mod, self.friend)
        self.assertIn("có bị cấm nói đâu", private)
        self.friend.is_timed_out.return_value = True
        await self.run_command(Moderation.unmute, self.mod, self.friend)
        self.assertIsNone(self.friend.timeout.await_args.args[0])

    async def test_role_above_peto_and_discord_errors(self):
        high = make_member(self.guild, 70, position=60)
        _, private = await self.run_command(Moderation.mute, self.mod, high)
        self.assertIn("Timeout Members", private)
        self.friend.timeout = AsyncMock(side_effect=http_error())
        with self.assertLogs("commands.moderation", "WARNING"):
            public, _ = await self.run_command(Moderation.mute, self.mod, self.friend)
        self.assertTrue(public.startswith("❌"))
        self.assertEqual((await self.store.summary(GUILD, 20)).mutes, 0)


class RecordTests(ModerationCase):
    async def test_record_for_clean_and_busy_people(self):
        embed = await self.cog.build_record(GUILD, self.friend)
        self.assertIn("Công dân gương mẫu", embed.description)
        await self.build()
        await self.run_command(Moderation.warn, self.mod, self.friend, "nói nhảm")
        await self.run_command(Moderation.unwarn, self.mod, self.friend)
        await self.run_command(Moderation.jail, self.mod, self.friend, "1h", "x" * 200)
        for _ in range(6):
            await self.run_command(Moderation.mute, self.mod, self.friend, "5m", "y" * 200)
        embed = await self.cog.build_record(GUILD, self.friend)
        self.assertIn("Đang ngồi tù", embed.description)
        self.assertIn("**6** lần", embed.description)
        self.assertLessEqual(len(embed.description), 4096)

    async def test_command_sends_the_card_with_a_live_countdown(self):
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend, "1h", "nói nhảm")
        interaction = self.interaction(self.friend)
        await Moderation.hoso.callback(self.cog, interaction)
        sent = interaction.followup.send.await_args.kwargs
        self.assertIn("đang ngồi tù", sent["content"])
        with Image.open(sent["file"].fp) as card:
            self.assertEqual(card.format, "PNG")

    async def test_mod_reasons_reach_the_card(self):
        await self.run_command(Moderation.warn, self.mod, self.friend, "spam meme nhạt")
        await self.run_command(Moderation.mute, self.mod, self.friend, "1h", "hát dở")
        with patch("commands.moderation.render_card", return_value=b"x") as render:
            await self.cog.build_card(self.guild, self.friend)
        rows = render.call_args.args[0].rows
        self.assertEqual(
            [(row.action, row.reason, row.length) for row in rows],
            [("mute", "hát dở", "1 giờ"), ("warn", "spam meme nhạt", "")],
        )

    async def test_broken_avatar_or_drawing_still_shows_the_record(self):
        self.friend.display_avatar.read.side_effect = http_error(discord.NotFound, 404)
        with self.assertLogs("commands.moderation", "WARNING"):
            self.assertTrue(await self.cog.build_card(self.guild, self.friend))
        interaction = self.interaction(self.friend)
        with patch("commands.moderation.render_card", side_effect=RuntimeError("font")):
            with self.assertLogs("commands.moderation", "ERROR"):
                await Moderation.hoso.callback(self.cog, interaction)
        self.assertIn("Công dân", interaction.followup.send.await_args.kwargs["embed"].description)

    def test_card_survives_strange_names_and_long_reasons(self):
        self.assertEqual(clean_text("𝓜𝓮𝓸 Béo 🍐✨").split("✨")[0].strip(), "Meo Béo")
        self.assertEqual(clean_text("Nguyễn Văn Quậy đẹp"), "Nguyễn Văn Quậy đẹp")
        rows = [CardRow(10 ** 6 + i, "jail", "W" * 200, 0, "27 ngày 23 giờ", i == 1) for i in range(9)]
        for name in ("🍐🍐", "W" * 80, ""):
            with self.subTest(name=name):
                png = render_card(CardData(
                    name, "", "👑 Trùm trại giam", None, 9, 3, 999, 999,
                    "27 ngày 23 giờ", 999, True, b"not an image", rows,
                ))
                with Image.open(io.BytesIO(png)) as card:
                    self.assertEqual(card.size, (1200, 760))

    async def test_case_numbers_are_unique_when_two_mods_act_together(self):
        numbers = await asyncio.gather(*(
            self.store.add_case(GUILD, 20, 10, "warn", "x") for _ in range(12)
        ))
        self.assertEqual(sorted(numbers), list(range(1, 13)))
        self.assertEqual(await self.store.add_case(GUILD + 1, 20, 10, "warn", "x"), 1)


class SettingsPanelTests(ModerationCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.settings_bot = MagicMock()
        self.settings_bot.get_cog.return_value = self.cog
        self.settings_cog = Settings(self.settings_bot)
        self.settings_cog.moderation_store = self.store

    async def test_panel_builds_the_jail_and_shows_it(self):
        self.guild.channels.append(Channel(31))
        view = await self.settings_cog.create_moderation_view(self.guild, OWNER)
        self.assertIsInstance(view, ModerationSettingsView)
        self.assertIn("Chưa xây", (await view.build_embed()).description)
        interaction = self.interaction(self.mod)
        interaction.message = SimpleNamespace(id=5)
        interaction.followup.edit_message = AsyncMock()
        await view.build.callback(interaction)
        self.assertIn("Nhà tù sẵn sàng", interaction.followup.send.await_args.args[0])
        embed = interaction.followup.edit_message.await_args.kwargs["embed"]
        self.assertIn("<#800>", embed.description)

    async def test_panel_names_missing_permissions(self):
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.assertEqual(missing_permissions(self.guild), ["Manage Channels", "Timeout Members"])
        view = await self.settings_cog.create_moderation_view(self.guild, OWNER)
        self.assertIn("Timeout Members", (await view.build_embed()).description)
        interaction = self.interaction(self.mod)
        await view.build.callback(interaction)
        self.assertIn("Manage Channels", interaction.response.send_message.await_args.args[0])
        self.guild.create_role.assert_not_awaited()

    async def test_role_choice_and_toggle_are_saved(self):
        view = await self.settings_cog.create_moderation_view(self.guild, OWNER)
        interaction = self.interaction(self.mod)
        interaction.response.edit_message = AsyncMock()
        await view.toggle.callback(interaction)
        self.assertFalse((await self.store.settings(GUILD)).enabled)
        await self.store.set_mod_roles(GUILD, [900, 901])
        self.assertEqual((await self.store.settings(GUILD)).mod_role_ids, (900, 901))
        self.guild.roles[900] = Role(900, 1)  # 901 đã bị xóa khỏi server
        view = await self.settings_cog.create_moderation_view(self.guild, OWNER)
        self.assertEqual(view.toggle.label, "Bật moderation")
        self.assertIn("<@&900>", (await view.build_embed()).description)
        self.assertEqual([item.id for item in next(
            child for child in view.children if isinstance(child, discord.ui.RoleSelect)
        ).default_values], [900])
        await self.store.set_mod_roles(GUILD, [])
        self.assertEqual((await self.store.settings(GUILD)).mod_role_ids, ())


if __name__ == "__main__":
    unittest.main()
