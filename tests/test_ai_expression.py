"""Peto's chat voice: real server emotes and reaction GIFs instead of raw markers."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from features.ai_chat import GIF_REACTIONS, SYSTEM_PROMPT, GrokChat
from guild_ai_settings import GuildAIPolicy
from tests.test_ai_chat_rules import make_chat, memory_off, message, reply

GIF_URL = "https://nekos.best/api/v2/pat/1.gif"


class Emote(SimpleNamespace):
    def __str__(self):
        return f"<:{self.name}:{self.id}>"

    def is_usable(self):
        return self.usable


GUILD = SimpleNamespace(id=1, emojis=[Emote(name="pepe_cry", id=11, usable=True), Emote(name="vip", id=12, usable=False)])


class ExpressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = GrokChat.__new__(GrokChat)
        self.chat._fetch_reaction_gif = AsyncMock(return_value=GIF_URL)

    async def test_gif_marker_becomes_an_image(self):
        text, embed = await self.chat._express("xỉu =)) [gif:pat]", GUILD)
        self.assertEqual((text, embed.image.url), ("xỉu =))", GIF_URL))
        text, embed = await self.chat._express("[GIF: Pat]", None)
        self.assertEqual((text, embed.image.url), ("", GIF_URL))

    async def test_unknown_or_failed_gif_never_shows_the_marker(self):
        self.assertEqual(await self.chat._express("ê [gif:kiss]", GUILD), ("ê", None))
        self.chat._fetch_reaction_gif.assert_not_awaited()
        self.chat._fetch_reaction_gif.return_value = None
        self.assertEqual(await self.chat._express("ê [gif:pat]", GUILD), ("ê", None))
        text, embed = await self.chat._express("[gif:pat]", GUILD)
        self.assertTrue(text)
        self.assertIsNone(embed)

    async def test_gif_service_failure_is_quiet(self):
        with patch("aiohttp.ClientSession", side_effect=OSError), self.assertLogs("features.ai_chat", "WARNING"):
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
        chat._fetch_reaction_gif = AsyncMock(return_value=GIF_URL)
        chat._create_response.return_value = reply("lại đây [gif:pat]")
        with memory_off():
            text, embed, files = await chat._ask_grok(message(), "mệt quá", policy=GuildAIPolicy(1, memory_enabled=False))
        self.assertEqual((text, embed.image.url, files), ("lại đây", GIF_URL, None))
        self.assertIn("[gif:", chat._create_response.await_args.kwargs["instructions"])

    async def test_shared_picture_gets_a_reaction_not_a_description(self):
        chat = make_chat()
        with memory_off():
            await chat._ask_grok(
                message(), "coi nè", image_parts=[{"type": "input_image", "image_url": "data:image/png;base64,AA=="}],
                policy=GuildAIPolicy(1, memory_enabled=False),
            )
        self.assertIn("đừng tả lại cả ảnh", chat._create_response.await_args.kwargs["instructions"])

    def test_peto_is_a_pear(self):
        self.assertIn("một quả lê. Không có tuổi", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
