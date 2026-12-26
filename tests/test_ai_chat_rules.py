"""Regression: web follow-ups, keyword routing and the 18+ channel gate in Peto's chat."""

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
    _ToolCall,
)
from guild_ai_settings import GuildAIPolicy


HISTORY = [
    {"role": "user", "content": "Regera giá bao nhiêu?"},
    {"role": "assistant", "content": "Khoảng 1,9 triệu đô."},
]


def reply(text="Trả lời.", output=()):
    return SimpleNamespace(output_text=text, output=list(output))


class WebFollowUpTests(unittest.IsolatedAsyncioTestCase):
    def make_chat(self, **create_response):
        chat = GrokChat.__new__(GrokChat)
        chat._search_web = AsyncMock(return_value="- Agera RS: 2,5 triệu đô (nguồn: https://example.org)")
        chat._create_response = AsyncMock(**(create_response or {"return_value": reply()}))
        return chat

    async def search(self, chat, question="Thế còn Agera RS?"):
        return await chat._handle_search_tool(
            _ToolCall("search_web", {"query": "agera rs giá"}, "call-1"),
            "system",
            input_messages=[*HISTORY, {"role": "user", "content": question}],
        )

    async def test_answer_after_search_still_sees_the_conversation(self):
        chat = self.make_chat()
        self.assertEqual(await self.search(chat), "Trả lời.")
        args = chat._create_response.await_args.kwargs
        self.assertEqual(args["input_data"][:2], HISTORY)
        current = args["input_data"][-1]["content"]
        self.assertTrue(current.startswith("Thế còn Agera RS?"))
        self.assertIn("2,5 triệu đô", current)
        self.assertFalse(args["use_tools"])
        chat._create_response.assert_awaited_once()

    async def test_question_with_an_image_keeps_the_image(self):
        chat = self.make_chat()
        image = {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
        await self.search(chat, [image, {"type": "input_text", "text": "Xe này giá bao nhiêu?"}])
        content = chat._create_response.await_args.kwargs["input_data"][-1]["content"]
        self.assertEqual(content[0], image)
        self.assertIn("2,5 triệu đô", content[-1]["text"])

    async def test_bad_answer_is_retried_once_but_a_timeout_is_not(self):
        promise = self.make_chat(side_effect=[reply("Để Peto tra lại rồi nói nhé"), reply("2,5 triệu đô.")])
        self.assertEqual(await self.search(promise), "2,5 triệu đô.")
        slow = self.make_chat(side_effect=asyncio.TimeoutError)
        self.assertIn("gặp lỗi khi tổng hợp", await self.search(slow))
        slow._create_response.assert_awaited_once()

    async def test_request_never_mixes_instructions_with_a_previous_response(self):
        # xAI: "Argument not supported: instructions and previous_response_id together".
        chat = GrokChat.__new__(GrokChat)
        chat._prepare_client = AsyncMock()
        create = AsyncMock(return_value=reply())
        chat.client = SimpleNamespace(responses=SimpleNamespace(create=create))
        chat._search_web = AsyncMock(return_value="dữ liệu")
        await self.search(chat)
        self.assertIn("instructions", create.await_args.kwargs)
        self.assertNotIn("previous_response_id", create.await_args.kwargs)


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
                self.assertNotEqual(GrokChat._reasoning_effort_for_request(text), "high")

    def test_real_math_is_still_recognised(self):
        for text in (
            "giải bài này", "tính đạo hàm của x^3 - 3x", "sin x = 1/2 thì x bằng mấy", "tan 45 bằng bao nhiêu",
            "cos²x + sin²x", "1 + 1 = ?", "tính 3/4 của 100", "2*3 bằng mấy", "x = 5 thì y = 2x + 1 là mấy",
            "∫₀¹ x dx", "bảng công thức lượng giác", "cong thuc luong giac", "bài toán này khó quá",
        ):
            with self.subTest(text=text):
                self.assertTrue(GrokChat._looks_like_math_content(text))
        self.assertEqual(GrokChat._reasoning_effort_for_request("chứng minh định lý Pytago"), "high")

    def test_technical_words_match_whole_words(self):
        effort = GrokChat._reasoning_effort_for_request
        self.assertEqual(effort("rapid là gì"), "low")
        self.assertEqual(effort("gọi api bị lỗi"), "medium")

    async def test_math_question_keeps_music_and_web_tools(self):
        # A false match used to drop every tool, so Peto could not play or search.
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(message(), "giải phương trình x + 1 = 2", policy=GuildAIPolicy(1, memory_enabled=False))
        args = chat._create_response.await_args.kwargs
        self.assertNotIn("use_tools", args)
        self.assertLessEqual({"play_music", "search_web"}, args["allowed_tool_names"])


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
