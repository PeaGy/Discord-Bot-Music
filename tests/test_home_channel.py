"""Kênh riêng của Peto: gom tin, đáp không cần tag và biết im lặng."""

import asyncio
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import features.ai_chat as ai_chat
from features.ai_chat import GrokChat
from guild_ai_settings import AIAdmissionController, AIAdmissionDenied, GuildAIPolicy

HOME = 50
PETO = SimpleNamespace(id=900, bot=True, display_name="Pearto")


def make_chat(mode="channels", channels=(HOME,)):
    chat = GrokChat.__new__(GrokChat)
    chat.bot = SimpleNamespace(user=PETO, is_owner=AsyncMock(return_value=False))
    chat._home_pending, chat._home_workers, chat._recent_images = {}, {}, {}
    chat.ai_admission = AIAdmissionController()
    chat.ai_settings = SimpleNamespace(
        ensure=AsyncMock(return_value=GuildAIPolicy(guild_id=1, response_mode=mode, cooldown_seconds=0)),
        list_channels=AsyncMock(return_value=set(channels)),
        list_roles=AsyncMock(return_value=set()),
        role_map=AsyncMock(return_value={}),
    )
    return chat


def make_message(text, *, message_id=1, user=2, channel=HOME, mentions=(), attachments=()):
    @asynccontextmanager
    async def typing():
        yield

    target = SimpleNamespace(id=channel, last_message_id=message_id, typing=MagicMock(side_effect=typing),
                             send=AsyncMock(return_value=None))
    return SimpleNamespace(
        id=message_id, content=text, mentions=list(mentions), reference=None,
        type=discord.MessageType.default, guild=SimpleNamespace(id=1),
        author=SimpleNamespace(id=user, bot=False, roles=[], display_name=f"U{user}"),
        channel=target, attachments=list(attachments), reply=AsyncMock(return_value=None),
    )


class HomeChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, value in (("HOME_QUIET_SECONDS", 0.01), ("BUBBLE_DELAY_SECONDS", 0)):
            patcher = patch.object(ai_chat, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.blacklisted = AsyncMock(return_value=False)
        patcher = patch("features.ai_chat.user_memory.is_ai_blacklisted", self.blacklisted)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_messages(self, chat, *messages):
        for message in messages:
            await chat.on_message(message)
        await asyncio.gather(*chat._home_workers.values())

    async def test_messages_in_a_row_become_one_uninvited_turn(self):
        chat = make_chat()
        chat._handle_ai_message = AsyncMock()
        await self.run_messages(chat, make_message("trời ơi"), make_message("nay mưa quá", message_id=2))
        chat._handle_ai_message.assert_awaited_once()
        options = chat._handle_ai_message.await_args.kwargs
        self.assertEqual(options["text"], "trời ơi\nnay mưa quá")
        self.assertTrue(options["home"])
        self.assertFalse(options["must_reply"])
        self.assertEqual((chat._home_pending, chat._home_workers), ({}, {}))

    async def test_everyone_who_calls_peto_gets_an_answer(self):
        chat = make_chat()
        chat._handle_ai_message = AsyncMock()
        await self.run_messages(
            chat,
            make_message("<@900> hát đi", user=2, mentions=[PETO]),
            make_message("<@900> mấy giờ rồi", user=3, mentions=[PETO], message_id=2),
            make_message("haha", user=4, message_id=3),
        )
        calls = chat._handle_ai_message.await_args_list
        self.assertEqual([call.args[0].author.id for call in calls], [2, 3])
        self.assertTrue(all(call.kwargs["must_reply"] for call in calls))
        self.assertEqual(calls[0].kwargs["text"], "hát đi")

    async def test_message_arriving_mid_answer_is_not_lost(self):
        chat = make_chat()
        late = make_message("còn nữa", message_id=2)

        async def handle(message, **_):
            if message.id == 1:
                await chat.on_message(late)

        chat._handle_ai_message = AsyncMock(side_effect=handle)
        await self.run_messages(chat, make_message("alo"))
        self.assertEqual([call.args[0].id for call in chat._handle_ai_message.await_args_list], [1, 2])

    async def test_one_failure_does_not_stop_the_channel(self):
        chat = make_chat()
        chat._handle_ai_message = AsyncMock(side_effect=RuntimeError("boom"))
        with self.assertLogs("features.ai_chat", "ERROR"):
            await self.run_messages(chat, make_message("alo"))
        self.assertEqual(chat._home_workers, {})

    async def test_other_channels_still_need_a_mention_and_are_not_blocked(self):
        chat = make_chat()
        chat._handle_ai_message = AsyncMock()
        await self.run_messages(chat, make_message("alo", channel=60))
        chat._handle_ai_message.assert_not_awaited()
        called = make_message("<@900> alo", channel=60, mentions=[PETO])
        await self.run_messages(chat, called)
        chat._handle_ai_message.assert_awaited_once()
        self.assertNotIn("home", chat._handle_ai_message.await_args.kwargs)
        called.reply.assert_not_awaited()

    async def test_mention_mode_keeps_the_channel_list_as_a_limit(self):
        chat = make_chat(mode="mention")
        chat._handle_ai_message = AsyncMock()
        await self.run_messages(chat, make_message("alo"))
        outside = make_message("<@900> alo", channel=60, mentions=[PETO])
        await self.run_messages(chat, outside)
        chat._handle_ai_message.assert_not_awaited()
        self.assertIn("không nằm trong danh sách", outside.reply.await_args.args[0])

    async def test_blacklisted_or_system_messages_stay_silent(self):
        chat = make_chat()
        chat._handle_ai_message = AsyncMock()
        joined = make_message("")
        joined.type = discord.MessageType.new_member
        await self.run_messages(chat, joined)
        self.blacklisted.return_value = True
        blocked = make_message("alo")
        await self.run_messages(chat, blocked)
        blocked.reply.assert_not_awaited()
        chat._handle_ai_message.assert_not_awaited()

    async def test_cooldown_waits_instead_of_complaining(self):
        chat = make_chat()
        chat._admit_and_handle = AsyncMock(side_effect=[AIAdmissionDenied("cooldown", 0.5), None])
        message = make_message("alo")
        with patch("features.ai_chat.asyncio.sleep", AsyncMock()):
            await chat._answer_home_batch([(message, False)])
        self.assertEqual(chat._admit_and_handle.await_count, 2)
        message.reply.assert_not_awaited()

        chat._admit_and_handle = AsyncMock(side_effect=AIAdmissionDenied("busy"))
        await chat._answer_home_batch([(message, False)])
        message.reply.assert_not_awaited()
        await chat._answer_home_batch([(message, True)])
        message.reply.assert_awaited_once()

    async def test_names_of_other_people_are_kept(self):
        chat = make_chat()
        friend = SimpleNamespace(id=5, display_name="Bình")
        message = make_message("<@900> <@5> đi net không", mentions=[PETO, friend])
        self.assertEqual(chat._home_text(message), "@Bình đi net không")

    async def handle(self, chat, message, answer, **options):
        chat._collect_channel_context = AsyncMock(return_value="ctx")
        chat._collect_link_context = AsyncMock(return_value=("", []))
        chat._ask_grok = AsyncMock(return_value=answer)
        with patch("features.ai_chat.user_memory.record_bot_response_provenance", AsyncMock()):
            await chat._handle_ai_message(message, policy=GuildAIPolicy(guild_id=1), force=True, home=True, **options)

    async def test_silence_sends_nothing_and_shows_no_typing(self):
        message = make_message("ê Bình đi net")
        await self.handle(make_chat(), message, ("", None, None), must_reply=False)
        message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()
        message.channel.typing.assert_not_called()

    async def test_plain_message_unless_someone_spoke_after(self):
        message = make_message("chán quá")
        await self.handle(make_chat(), message, ("sao đấy", None, None), must_reply=False)
        message.reply.assert_not_awaited()
        self.assertEqual(message.channel.send.await_args.kwargs["content"], "sao đấy")
        self.assertNotIn("mention_author", message.channel.send.await_args.kwargs)

        message = make_message("chán quá")
        message.channel.last_message_id = 99
        await self.handle(make_chat(), message, ("sao đấy", None, None), must_reply=False)
        message.reply.assert_awaited_once()

    async def test_lone_sticker_is_ignored(self):
        chat, message = make_chat(), make_message("")
        await self.handle(chat, message, ("hả", None, None), must_reply=False)
        chat._ask_grok.assert_not_awaited()

    async def run_for_real(self, chat, messages, output):
        """Chỉ giả Discord, database và Grok; mọi bước ở giữa là code thật."""
        chat.ai_settings.role_map.return_value = {}
        chat._create_response = AsyncMock(return_value=SimpleNamespace(output_text=output, output=[]))
        channel = messages[-1].channel

        async def history(*, limit, before, oldest_first):
            for item in list(reversed(messages))[:limit]:
                if before is None or item.id < before.id:
                    yield item

        channel.history = history
        channel.permissions_for = lambda _: SimpleNamespace(view_channel=True, read_message_history=True)
        for item in messages:
            item.channel, item.clean_content = channel, item.content
            item.guild.emojis, item.guild.me = [], None
        with patch.multiple(
            "features.ai_chat.user_memory", is_anonymous_mode=AsyncMock(return_value=False),
            get_history=AsyncMock(return_value=[]), get_summary=AsyncMock(return_value=None),
            get_relevant_explicit_memories=AsyncMock(return_value=[]), add_message=AsyncMock(),
            increment_message_count=AsyncMock(return_value=1),
            get_bot_response_provenance=AsyncMock(return_value={}),
            record_bot_response_provenance=AsyncMock(),
        ), patch.object(chat, "_active_personalization", AsyncMock(return_value=None)):
            await self.run_messages(chat, *messages)
        return channel, chat._create_response.await_args.kwargs["instructions"]

    async def test_whole_path_from_message_to_answer(self):
        chat = make_chat()
        channel, instructions = await self.run_for_real(
            chat, [make_message("ok", user=3), make_message("yo peto", message_id=2)], "yo 🍐"
        )
        self.assertEqual(channel.send.await_args.kwargs["content"], "yo 🍐")
        self.assertIn("U3 (user_id=3): ok", instructions)
        self.assertIn("U2 (user_id=2): yo peto", instructions)

    async def test_channel_summary_on_mention_reads_the_channel(self):
        chat = make_chat(mode="mention", channels=())
        messages = [make_message("mai đi biển", user=3),
                    make_message("<@900> tóm tắt kênh này đi", message_id=2, mentions=[PETO])]
        channel, instructions = await self.run_for_real(chat, messages, "rủ nhau đi biển")
        messages[-1].reply.assert_awaited_once()
        self.assertIn("mai đi biển", instructions)

    async def ask(self, output, *, must_reply=False, error=None):
        chat = make_chat()
        chat._expression_prompt = MagicMock(return_value="")
        chat._mature_allowed = MagicMock(return_value=False)
        chat._create_response = AsyncMock(
            return_value=SimpleNamespace(output_text=output, output=[]), side_effect=error
        )
        saved = AsyncMock()
        with patch.multiple(
            "features.ai_chat.user_memory", is_anonymous_mode=AsyncMock(return_value=False),
            get_history=AsyncMock(return_value=[]), get_summary=AsyncMock(return_value=None),
            get_relevant_explicit_memories=AsyncMock(return_value=[]), add_message=saved,
            increment_message_count=AsyncMock(return_value=1),
        ), patch.object(chat, "_active_personalization", AsyncMock(return_value=None)):
            result = await chat._ask_grok(
                make_message("alo"), "alo", channel_context="## Kênh\n- U2: alo",
                policy=GuildAIPolicy(guild_id=1), home=True, must_reply=must_reply,
            )
        return result, saved, chat._create_response.await_args.kwargs["instructions"]

    async def test_silence_marker_is_not_sent_or_remembered(self):
        result, saved, instructions = await self.ask("[im lặng]")
        self.assertEqual(result, ("", None, None))
        saved.assert_not_awaited()
        self.assertIn("## Kênh riêng của Peto", instructions)
        self.assertIn("- U2: alo", instructions)
        self.assertNotIn("yêu cầu tóm tắt", instructions)

    async def test_called_peto_is_never_offered_silence(self):
        result, saved, instructions = await self.ask("alo gì", must_reply=True)
        self.assertEqual(result[0], "alo gì")
        self.assertEqual(saved.await_count, 2)
        self.assertNotIn("[im lặng]", instructions)

    async def test_errors_are_only_reported_to_people_who_called(self):
        with self.assertLogs("features.ai_chat", "ERROR"):
            quiet, _, _ = await self.ask("", error=asyncio.TimeoutError())
            loud, _, _ = await self.ask("", error=asyncio.TimeoutError(), must_reply=True)
        self.assertEqual(quiet[0], "")
        self.assertIn("❌", loud[0])


class JailedPeopleTests(unittest.IsolatedAsyncioTestCase):
    async def mention(self, serving, mode="mention"):
        chat = make_chat(mode=mode, channels=())
        moderation = SimpleNamespace(is_serving=serving)
        chat.bot.get_cog = lambda name: moderation if name == "Moderation" else None
        chat._is_reply_to_bot = AsyncMock(return_value=False)
        chat._admit_and_handle = AsyncMock()
        message = make_message("Peto ơi thả tao ra", mentions=[PETO])
        with patch.object(ai_chat.user_memory, "is_ai_blacklisted", AsyncMock(return_value=False)):
            await chat.on_message(message)
        return chat, message

    async def test_inmate_gets_no_answer_at_all(self):
        for mode in ("mention", "channels", "off"):
            with self.subTest(mode=mode):
                chat, message = await self.mention(AsyncMock(return_value=True), mode)
                chat._admit_and_handle.assert_not_awaited()
                message.reply.assert_not_awaited()

    async def test_free_people_and_database_errors_still_get_answers(self):
        chat, _ = await self.mention(AsyncMock(return_value=False))
        chat._admit_and_handle.assert_awaited_once()
        with self.assertLogs("features.ai_chat", "ERROR"):
            chat, _ = await self.mention(AsyncMock(side_effect=OSError("db")))
        chat._admit_and_handle.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
