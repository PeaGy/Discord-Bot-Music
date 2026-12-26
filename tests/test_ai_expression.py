"""Peto's chat voice: real server emotes and reaction GIFs instead of raw markers."""

import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from features.ai_chat import BUBBLE_BREAK, GIF_REACTIONS, SYSTEM_PROMPT, GrokChat
from guild_ai_settings import GuildAIPolicy
from tests.test_ai_chat_rules import make_chat, memory_off, message, reply
from tests.test_ai_self_help import make_chat as make_full_chat, make_message

GIF = discord.File(io.BytesIO(b"GIF89a"), filename="pat.gif")


class Emote(SimpleNamespace):
    def __str__(self):
        return f"<:{self.name}:{self.id}>"

    def is_usable(self):
        return self.usable


GUILD = SimpleNamespace(id=1, emojis=[Emote(name="pepe_cry", id=11, usable=True), Emote(name="vip", id=12, usable=False)])


class ExpressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = GrokChat.__new__(GrokChat)
        self.chat._fetch_reaction_gif = AsyncMock(return_value=GIF)

    async def test_gif_marker_becomes_a_plain_file(self):
        text, gif = await self.chat._express("xỉu =)) [gif:pat]", GUILD)
        self.assertEqual((text, gif), ("xỉu =))", GIF))
        text, gif = await self.chat._express("[GIF: Pat]", None)
        self.assertEqual((text, gif), ("", GIF))

    async def test_unknown_or_failed_gif_never_shows_the_marker(self):
        self.assertEqual(await self.chat._express("ê [gif:kiss]", GUILD), ("ê", None))
        self.chat._fetch_reaction_gif.assert_not_awaited()
        self.chat._fetch_reaction_gif.return_value = None
        self.assertEqual(await self.chat._express("ê [gif:pat]", GUILD), ("ê", None))
        text, gif = await self.chat._express("[gif:pat]", GUILD)
        self.assertTrue(text)
        self.assertIsNone(gif)

    async def test_gif_service_failure_is_quiet(self):
        with patch("aiohttp.ClientSession", side_effect=OSError), self.assertLogs("features.ai_chat", "WARNING"):
            self.assertIsNone(await GrokChat._fetch_reaction_gif("pat"))

    async def test_gif_download_accepts_only_small_gifs_from_the_service(self):
        class Response:
            def __init__(self, url="", data=b""):
                self.url, self.data = url, data
                self.content = SimpleNamespace(read=AsyncMock(side_effect=[data, b""]))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            def raise_for_status(self):
                pass

            async def json(self):
                return {"results": [{"url": self.url}]}

        good = "https://nekos.best/api/v2/pat/1.gif"
        for url, data, accepted in (
            (good, b"GIF89a123", True), (good, b"<html>", False), ("https://evil.example/1.gif", b"GIF89a", False),
            (good, b"GIF89a" + b"x" * 20, False),
        ):
            session = Response()
            session.get = MagicMock(side_effect=[Response(url), Response(data=data)])
            with (
                self.subTest(url=url, data=data[:6], accepted=accepted),
                patch("aiohttp.ClientSession", return_value=session), patch("features.ai_chat.MAX_GIF_BYTES", 15),
            ):
                if accepted:
                    self.assertEqual((await GrokChat._fetch_reaction_gif("pat")).filename, "pat.gif")
                else:
                    with self.assertLogs("features.ai_chat", "WARNING"):
                        self.assertIsNone(await GrokChat._fetch_reaction_gif("pat"))

    async def test_only_usable_server_emotes_are_replaced_outside_code_and_links(self):
        for before, after in (
            ("buồn :pepe_cry:", "buồn <:pepe_cry:11>"),
            (":vip: :nope:", ":vip: :nope:"),
            ("<:pepe_cry:11>", "<:pepe_cry:11>"),
            ("`:pepe_cry:` https://a.com/:pepe_cry:", "`:pepe_cry:` https://a.com/:pepe_cry:"),
            ("```\n:pepe_cry:\n```", "```\n:pepe_cry:\n```"),
        ):
            with self.subTest(before=before):
                self.assertEqual((await self.chat._express(before, GUILD))[0], after)

    def test_prompt_lists_only_usable_emotes(self):
        text = GrokChat._expression_prompt(GUILD)
        self.assertIn(":pepe_cry:", text)
        self.assertNotIn(":vip:", text)
        self.assertNotIn("Emote riêng", GrokChat._expression_prompt(None))

    def test_reactions_fit_every_channel(self):
        self.assertFalse({"kiss", "peck", "blowkiss", "lappillow", "kabedon", "shoot"} & set(GIF_REACTIONS))

    async def test_chat_sends_the_gif(self):
        chat = make_chat()
        chat._fetch_reaction_gif = AsyncMock(return_value=GIF)
        chat._create_response.return_value = reply("lại đây [gif:pat]")
        with memory_off():
            text, embed, files = await chat._ask_grok(message(), "mệt quá", policy=GuildAIPolicy(1, memory_enabled=False))
        self.assertEqual((text, embed, files), ("lại đây", None, [GIF]))
        self.assertIn("[gif:", chat._create_response.await_args.kwargs["instructions"])

    async def test_shared_picture_gets_a_reaction_not_a_description(self):
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(
                message(), "coi nè", image_parts=[{"type": "input_image", "image_url": "data:image/png;base64,AA=="}],
                policy=GuildAIPolicy(1, memory_enabled=False),
            )
        self.assertIn("đừng tả lại cả ảnh", chat._create_response.await_args.kwargs["instructions"])

    def test_only_casual_lines_become_separate_messages(self):
        bubbles = GrokChat._as_chat_bubbles
        self.assertEqual(bubbles("aizen 💀\n\ndoom lật bàn"), f"aizen 💀{BUBBLE_BREAK}doom lật bàn")
        self.assertEqual(bubbles("một tin"), "một tin")
        self.assertEqual(bubbles("a\n\nb\nc\nd").split(BUBBLE_BREAK), ["a", "b", "c", "d"])
        self.assertEqual(bubbles("a\n\nb\nc\nd\ne"), "a\nb\nc\nd\ne")
        for text in (
            "chạy:\n```py\nx\n```", "**Đáp án:** 5\n\nxong", "bước:\n1. cộng", "bản 7.3\n\n-# Nguồn: [a](<https://a.com>)",
            "dài " * 300 + "\n\nhết",
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(bubbles(text), text)

    async def send(self, answer):
        chat = make_full_chat()
        chat._ask_grok = AsyncMock(return_value=answer)
        for method in ("_iter_image_attachments", "_collect_image_parts", "_iter_video_attachments"):
            setattr(chat, method, AsyncMock(return_value=[]))
        chat._collect_link_context = AsyncMock(return_value=("", []))
        chat._has_ai_capability_access = AsyncMock(return_value=True)
        sent = make_message(chat, "aizen hay doom")
        sent.channel.send = AsyncMock()
        with (
            patch("features.ai_chat.BUBBLE_DELAY_SECONDS", 0),
            patch("features.ai_chat.user_memory.is_ai_blacklisted", AsyncMock(return_value=False)),
            patch("features.ai_chat.user_memory.record_bot_response_provenance", AsyncMock()),
        ):
            await chat._handle_ai_message(sent, policy=GuildAIPolicy(guild_id=1))
        return sent

    async def test_messages_are_sent_in_order_with_the_gif_last(self):
        sent = await self.send((BUBBLE_BREAK.join(("aizen", "bình tĩnh", "khoan", "doom lật bàn")), None, [GIF]))
        messages = [call.kwargs for call in (*sent.reply.await_args_list, *sent.channel.send.await_args_list)]
        self.assertEqual([item["content"] for item in messages], ["aizen", "bình tĩnh", "khoan", "doom lật bàn"])
        self.assertEqual([item.get("files") for item in messages], [None, None, None, [GIF]])
        sent.reply.assert_awaited_once()

    async def test_really_long_answer_is_sent_as_messages_not_a_file(self):
        sent = await self.send(("dài lắm nha " * 1000, None, None))
        messages = [call.kwargs for call in (*sent.reply.await_args_list, *sent.channel.send.await_args_list)]
        self.assertGreater(len(messages), 3)
        self.assertEqual(" ".join(item["content"] for item in messages).split(), ("dài lắm nha " * 1000).split())
        self.assertFalse([item for item in messages if "files" in item or len(item["content"]) > 2000])

    async def test_tool_result_with_two_lines_stays_one_message(self):
        sent = await self.send(("Đã thêm bài\nvào hàng chờ", None, None))
        self.assertEqual(sent.reply.await_args.kwargs["content"], "Đã thêm bài\nvào hàng chờ")
        sent.channel.send.assert_not_awaited()

    async def test_short_chat_leaves_room_for_thinking(self):
        # The cap counts reasoning: 1000 tokens sometimes left nothing for the reply itself.
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(message(), "roast mình đi", policy=GuildAIPolicy(1, memory_enabled=False))
        self.assertGreaterEqual(chat._create_response.await_args.kwargs["max_output_tokens"], 3000)

    async def follow_up(self, chat, text, *, image=False, user_id=2):
        sent = make_message(chat, text)
        sent.author.id = user_id
        sent.attachments = [SimpleNamespace(id=1, url="https://cdn/a.png", filename="a.png", content_type="image/png")] if image else []
        chat._attachment_to_input_image = AsyncMock(return_value={"type": "input_image", "image_url": "data:x"})
        chat._ask_grok = AsyncMock(return_value=("ok", None, None))
        with (
            patch("features.ai_chat.user_memory.is_ai_blacklisted", AsyncMock(return_value=False)),
            patch("features.ai_chat.user_memory.record_bot_response_provenance", AsyncMock()),
        ):
            await chat._handle_ai_message(sent, policy=GuildAIPolicy(guild_id=1))
        args = chat._ask_grok.await_args.kwargs
        return len(args["image_parts"]), args["images_are_recent"]

    async def test_follow_up_question_still_sees_the_picture(self):
        chat = make_full_chat()
        chat._collect_link_context = AsyncMock(return_value=("", []))
        chat._has_ai_capability_access = AsyncMock(return_value=True)
        self.assertEqual(await self.follow_up(chat, "coi nè", image=True), (1, False))
        self.assertEqual(await self.follow_up(chat, "hửm nó như nào", user_id=3), (0, False))
        self.assertEqual(await self.follow_up(chat, "hửm nó như nào"), (1, True))
        for _ in range(4):
            await self.follow_up(chat, "rồi sao")
        self.assertEqual(await self.follow_up(chat, "rồi sao"), (0, False))
        await self.follow_up(chat, "coi nè", image=True)
        with patch("features.ai_chat.time.monotonic", return_value=time.monotonic() + 601):
            self.assertEqual(await self.follow_up(chat, "hửm"), (0, False))

    async def test_recalled_picture_is_not_recorded_as_newly_sent(self):
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(
                message(), "hửm nó như nào", image_parts=[{"type": "input_image", "image_url": "data:image/png;base64,AA=="}],
                policy=GuildAIPolicy(1, memory_enabled=False), images_are_recent=True,
            )
        sent = chat._create_response.await_args.kwargs
        self.assertIn("ít phút trước", sent["instructions"])
        self.assertIn("input_image", str(sent["input_data"]))

    async def test_empty_reply_is_asked_again_once(self):
        tool_call = SimpleNamespace(output_text="", output=[{"type": "function_call", "name": "skip_music", "arguments": "{}", "call_id": "1"}])
        for replies, calls in (([reply(""), reply("yo")], 2), ([reply(""), reply("")], 2), ([reply("yo")], 1), ([tool_call], 1)):
            chat = GrokChat.__new__(GrokChat)
            chat._prepare_client = AsyncMock()
            create = AsyncMock(side_effect=replies)
            chat.client = SimpleNamespace(responses=SimpleNamespace(create=create))
            with self.subTest(calls=calls, first=replies[0].output_text):
                self.assertIs(await chat._create_response(instructions="s", input_data="q"), replies[-1])
                self.assertEqual(create.await_count, calls)

    def test_peto_is_a_pear(self):
        self.assertIn("một quả lê. Không có tuổi", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
