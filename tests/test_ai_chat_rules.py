"""Regression: web search, keyword routing and the 18+ channel gate in Peto's chat."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from features.ai_chat import (
    GENERAL_AUDIENCE_PROMPT,
    MATURE_EXCLUDED_USER_IDS,
    MATURE_TONE_PROMPT,
    MINOR_SAFETY_PROMPT,
    SYSTEM_PROMPT,
    GrokChat,
)
from guild_ai_settings import GuildAIPolicy


def reply(text="Trả lời.", output=()):
    return SimpleNamespace(output_text=text, output=list(output))


def web_reply(text, *urls, searches=1):
    notes = [SimpleNamespace(type="url_citation", url=url) for url in urls]
    return SimpleNamespace(
        output_text=text,
        output=[
            *(SimpleNamespace(type="web_search_call") for _ in range(searches)),
            SimpleNamespace(type="message", content=[SimpleNamespace(annotations=notes)]),
        ],
    )


class WebSearchTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, **create):
        chat = GrokChat.__new__(GrokChat)
        chat._prepare_client = AsyncMock()
        chat.client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(**(create or {"return_value": reply()})))
        )
        return chat, chat.client.responses.create

    async def test_grok_searches_by_itself_next_to_the_music_tools(self):
        chat, create = self.make_client()
        await chat._create_response(
            instructions="system", input_data="giá bitcoin", allow_image_tools=False,
            allowed_tool_names={"play_music", "web_search"},
        )
        sent = create.await_args.kwargs
        self.assertIn({"type": "web_search"}, sent["tools"])
        self.assertEqual([tool.get("name") for tool in sent["tools"]], ["play_music", None])
        # xAI: "Argument not supported: instructions and previous_response_id together".
        self.assertNotIn("previous_response_id", sent)
        self.assertIs(sent["store"], False)

    async def test_server_policy_removes_web_search(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled), memory_off():
                chat = make_chat()
                policy = GuildAIPolicy(1, memory_enabled=False, web_enabled=enabled)
                await chat._ask_grok(message(), "giá bitcoin hôm nay", policy=policy)
                args = chat._create_response.await_args.kwargs
                self.assertEqual("web_search" in args["allowed_tool_names"], enabled)
                self.assertEqual("Tìm web đang tắt" in args["instructions"], not enabled)

    async def test_slow_search_is_not_cut_off_and_asked_again(self):
        waits = []

        async def wait_for(call, timeout):
            call.close()
            waits.append(timeout)
            raise asyncio.TimeoutError

        for tools, expected in (({"web_search"}, 1), ({"play_music"}, 2)):
            waits.clear()
            chat, _ = self.make_client()
            with self.subTest(tools=tools), patch("features.ai_chat.asyncio.wait_for", wait_for):
                with self.assertRaises(asyncio.TimeoutError):
                    await chat._create_response(instructions="s", input_data="q", allowed_tool_names=tools)
                self.assertEqual(len(waits), expected)
                self.assertEqual(waits[0] >= 120, "web_search" in tools)

    async def test_answer_links_its_sources_once(self):
        with_sources = GrokChat._with_web_sources
        inline = with_sources(
            web_reply("", "https://a.com/x"), "Giá 1,27 tỷ. [[1]](https://a.com/x) [[2]](https://vi.wikipedia.org/wiki/A_(b))"
        )
        self.assertEqual(inline, "Giá 1,27 tỷ. [(1)](<https://a.com/x>) [(2)](<https://vi.wikipedia.org/wiki/A_(b)>)")
        listed = with_sources(
            web_reply("", "https://www.a.com/x", "https://a.com/y", "https://b.io/z", "https://c.vn", "https://d.vn"),
            "Bản 7.3.",
        )
        self.assertEqual(
            listed, "Bản 7.3.\n\n-# Nguồn: [a.com](<https://www.a.com/x>) · [b.io](<https://b.io/z>) · [c.vn](<https://c.vn>)"
        )
        self.assertEqual(with_sources(reply(), "Chào cậu"), "Chào cậu")

    async def test_searched_answer_reaches_the_user_with_sources(self):
        chat = make_chat()
        chat._create_response.return_value = web_reply("Bản 7.3.", "https://a.com/x")
        with memory_off():
            answer, _, _ = await chat._ask_grok(
                message(), "Genshin bản mấy rồi", policy=GuildAIPolicy(1, memory_enabled=False)
            )
        self.assertIn("[a.com](<https://a.com/x>)", answer)
        chat._create_response.assert_awaited_once()


class KeywordRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_everyday_messages_are_not_math(self):
        for text in (
            "phát bài Highway to Hell của AC/DC", "phát https://youtube.com/watch?v=dQw4w9WgXcQ&t=1 đi",
            "thời tiết Hà Nội ngày 25/12 thế nào", "bật nhạc 24/7 đi", "thanh toán momo bị lỗi thì sao",
            "ai làm kế toán ở đây không", "mấy giờ tan làm vậy", "đi cos ở fes", "đợi 5 sec nha",
            "mình mất chứng minh thư rồi", "truyện 18+ hay", "<@123456789012345678> ơi <:haha:123456>",
            "buồn quá T^T", "hihi ^^", "**giá 5** nha", "chúng mình đi ăn gì đây",
        ):
            with self.subTest(text=text):
                self.assertFalse(GrokChat._looks_like_math_content(text))

    def test_real_math_is_still_recognised(self):
        for text in (
            "giải bài này", "tính đạo hàm của x^3 - 3x", "sin x = 1/2 thì x bằng mấy", "tan 45 bằng bao nhiêu",
            "cos²x + sin²x", "1 + 1 = ?", "tính 3/4 của 100", "2*3 bằng mấy", "x = 5 thì y = 2x + 1 là mấy",
            "∫₀¹ x dx", "bảng công thức lượng giác", "cong thuc luong giac", "bài toán này khó quá",
        ):
            with self.subTest(text=text):
                self.assertTrue(GrokChat._looks_like_math_content(text))
        self.assertTrue(GrokChat._looks_like_math_content("chứng minh định lý Pytago"))

    async def test_every_request_uses_low_effort(self):
        # Math, code, proofs and web questions used to be raised to medium or high.
        for text in ("chứng minh định lý Pytago", "giải từng bước bài này", "gọi api bị lỗi", "giá bitcoin mới nhất", "chào Peto"):
            chat = make_chat()
            del chat._create_response
            create = AsyncMock(return_value=reply())
            chat._prepare_client = AsyncMock()
            chat.client = SimpleNamespace(responses=SimpleNamespace(create=create))
            with self.subTest(text=text), memory_off():
                await chat._ask_grok(message(), text, policy=GuildAIPolicy(1, memory_enabled=False))
                self.assertEqual(create.await_args.kwargs["reasoning"], {"effort": "low"})

    async def test_math_question_keeps_music_and_web_tools(self):
        # A false match used to drop every tool, so Peto could not play or search.
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(message(), "giải phương trình x + 1 = 2", policy=GuildAIPolicy(1, memory_enabled=False))
        args = chat._create_response.await_args.kwargs
        self.assertNotIn("use_tools", args)
        self.assertLessEqual({"play_music", "web_search"}, args["allowed_tool_names"])


def make_chat():
    chat = GrokChat.__new__(GrokChat)
    chat.ai_settings = SimpleNamespace(role_map=AsyncMock(return_value={}))
    chat._has_ai_capability_access = AsyncMock(return_value=False)
    chat._get_edit_source_data_url = AsyncMock(return_value=None)
    chat._create_response = AsyncMock(return_value=reply())
    return chat


def message(channel=None, user_id=1):
    return SimpleNamespace(
        author=SimpleNamespace(id=user_id, display_name="Member"),
        channel=channel or SimpleNamespace(id=20),
        guild=SimpleNamespace(id=1),
    )


def memory_off():
    return patch("features.ai_chat.user_memory.is_anonymous_mode", AsyncMock(return_value=False))


def channel(nsfw):
    return SimpleNamespace(id=20, is_nsfw=lambda: nsfw)


class MatureContentGateTests(unittest.IsolatedAsyncioTestCase):
    async def instructions(self, where, user_id=1):
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(message(where, user_id), "chào Peto nha", policy=GuildAIPolicy(1, memory_enabled=False))
        return chat._create_response.await_args.kwargs["instructions"]

    async def test_only_an_age_restricted_channel_gets_the_mature_prompt(self):
        dm = SimpleNamespace(id=20)
        for where, allowed in ((channel(True), True), (channel(False), False), (dm, False)):
            with self.subTest(allowed=allowed, dm=where is dm):
                text = await self.instructions(where)
                self.assertEqual(MATURE_TONE_PROMPT in text, allowed)
                self.assertEqual(GENERAL_AUDIENCE_PROMPT in text, not allowed)
                self.assertIn(MINOR_SAFETY_PROMPT, text)

    async def test_excluded_user_never_gets_the_mature_prompt(self):
        for user_id in MATURE_EXCLUDED_USER_IDS:
            text = await self.instructions(channel(True), user_id)
            self.assertNotIn(MATURE_TONE_PROMPT, text)
            self.assertIn(GENERAL_AUDIENCE_PROMPT, text)

    def test_shared_prompt_has_the_fixed_rule_and_no_mature_invitation(self):
        self.assertIn(MINOR_SAFETY_PROMPT, SYSTEM_PROMPT)
        without_rule = SYSTEM_PROMPT.replace(MINOR_SAFETY_PROMPT, "").casefold()
        for marker in ("nsfw", "18+", "sex"):
            self.assertNotIn(marker, without_rule)


if __name__ == "__main__":
    unittest.main()
