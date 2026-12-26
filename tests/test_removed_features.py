"""Regression: retired features stay out while old production data keeps working."""

import ast
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from commands.settings import AI_CAPABILITY_LABELS, AI_ROLE_LABELS
from features.ai_chat import MATH_FORMATTING_PROMPT, GrokChat, TOOLS, _ToolCall
from guild_ai_settings import AI_CAPABILITIES, ROLE_CAPABILITIES, GuildAIPolicy, GuildAISettingsStore
from guild_feature_toggles import ART_CATEGORY, GuildFeatureToggleStore
from guild_settings import GuildSettingsStore
from peto_help_catalog import HELP_CATEGORIES
from tests.test_ai_self_help import make_chat, make_message


ROOT = Path(__file__).resolve().parents[1]
REMOVED_MODULES = {
    "economy_store",
    "study_mode",
    "commands.image_assets",
    "features.daily_reset",
    "features.economy",
    "features.limbus_gacha",
    "features.limbus_kit_view",
    "features.limbus_wiki",
    "features.projectmoon_youtube",
    "features._blue_archive_gacha",
    "features._brown_dust_2_gacha",
    "features._fgo_gacha",
}
REMOVED_COMMANDS = (
    "/gacha", "/exchange", "/points", "/collection", "/rank", "/economy",
    "/limbusasset", "/dailyreset", "/projectmoon", "/sticker", "/emoji",
    "/settings games",
)


class RemovedSurfaceTests(unittest.TestCase):
    def test_no_module_imports_a_removed_feature(self):
        sources = [
            *ROOT.glob("*.py"),
            *(path for folder in ("commands", "features", "music") for path in (ROOT / folder).glob("*.py")),
        ]
        for path in sources:
            # Walk the whole tree: several imports in this repo are function-local.
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    imported = {alias.name for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    imported = {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
                else:
                    continue
                with self.subTest(file=path.name, line=node.lineno):
                    self.assertFalse(imported & REMOVED_MODULES)

    def test_help_and_readme_do_not_advertise_removed_commands(self):
        documents = {
            "help": "\n".join(description for _, description in HELP_CATEGORIES.values()),
            "readme": (ROOT / "README.md").read_text(encoding="utf-8"),
        }
        for name, text in documents.items():
            self.assertNotIn("Study Mode", text)
            for command in REMOVED_COMMANDS:
                with self.subTest(document=name, command=command):
                    self.assertNotIn(f"`{command}", text)

    def test_ai_no_longer_offers_the_limbus_tool(self):
        self.assertNotIn("search_limbus_wiki", {tool["function"]["name"] for tool in TOOLS})
        self.assertNotIn("limbus", AI_CAPABILITIES)

    def test_study_mode_is_no_longer_configurable(self):
        for options in (AI_CAPABILITIES, ROLE_CAPABILITIES, AI_CAPABILITY_LABELS, AI_ROLE_LABELS):
            self.assertNotIn("study", options)
        self.assertEqual(set(AI_CAPABILITY_LABELS), set(AI_CAPABILITIES))
        self.assertEqual(set(AI_ROLE_LABELS), set(ROLE_CAPABILITIES))


class HomeworkIsOrdinaryChatTests(unittest.IsolatedAsyncioTestCase):
    def test_short_homework_requests_keep_discord_math_formatting(self):
        # The problem itself is usually in the photo, so the text has no math words.
        for text in ("giải bài này", "Giải câu 3 giúp mình", "giai de nay di"):
            with self.subTest(text=text):
                self.assertIn(MATH_FORMATTING_PROMPT, GrokChat._system_prompt_for_request(text))
                self.assertEqual(GrokChat._reasoning_effort_for_request(text), "medium")
        self.assertEqual(GrokChat._reasoning_effort_for_request("giải từng bước bài này"), "high")

    def test_chat_about_school_is_not_treated_as_math(self):
        for text in ("mai mình có bài kiểm tra, lo quá", "nay làm bài mệt ghê"):
            with self.subTest(text=text):
                self.assertNotIn(MATH_FORMATTING_PROMPT, GrokChat._system_prompt_for_request(text))
                self.assertEqual(GrokChat._reasoning_effort_for_request(text), "low")

    async def test_homework_reply_is_plain_text_without_buttons(self):
        chat = make_chat()
        chat._ask_grok = AsyncMock(return_value=("**Kết luận:** `k = 12`", None, None))
        for method in ("_iter_image_attachments", "_collect_image_parts", "_iter_video_attachments"):
            setattr(chat, method, AsyncMock(return_value=[]))
        chat._collect_link_context = AsyncMock(return_value=("", []))
        chat._has_ai_capability_access = AsyncMock(return_value=True)
        # A problem that mentions a figure used to be refused before reaching Grok.
        message = make_message(chat, "giải bài này, đồ thị như hình vẽ")
        with (
            patch("features.ai_chat.user_memory.is_ai_blacklisted", AsyncMock(return_value=False)),
            patch("features.ai_chat.user_memory.record_bot_response_provenance", AsyncMock()),
        ):
            await chat._handle_ai_message(message, policy=GuildAIPolicy(guild_id=1))
        chat._ask_grok.assert_awaited_once()
        message.reply.assert_awaited_once()
        self.assertEqual(message.reply.await_args.kwargs["content"], "**Kết luận:** `k = 12`")
        self.assertNotIn("view", message.reply.await_args.kwargs)


class LimbusQuestionFallsBackToOrdinaryChatTests(unittest.IsolatedAsyncioTestCase):
    def make_chat(self):
        chat = GrokChat.__new__(GrokChat)
        chat._create_response = AsyncMock(return_value=SimpleNamespace(output_text="Trả lời từ web.", output=[]))
        chat._search_web = AsyncMock(return_value="- Rupture: ... (nguồn: https://example.org)")
        return chat

    async def test_question_is_not_forced_into_a_tool(self):
        calls, _ = await self.make_chat()._resolve_tool_calls(
            SimpleNamespace(output_text="Rupture gây thêm sát thương khi bị đánh.", output=[]),
            user_text="Rupture trong Limbus hoạt động thế nào?",
            system_prompt="system",
            input_messages=[],
        )
        self.assertEqual(calls, [])

    async def test_model_chosen_web_search_still_answers(self):
        chat = self.make_chat()
        answer = await chat._handle_search_tool(
            None,
            _ToolCall("search_web", {"query": "limbus rupture"}, ""),
            "system",
            user_text="Rupture trong Limbus hoạt động thế nào?",
        )
        chat._search_web.assert_awaited_once_with("limbus rupture")
        self.assertEqual(answer, "Trả lời từ web.")

    async def test_failed_synthesis_never_leaks_the_raw_payload(self):
        chat = self.make_chat()
        chat._search_web.return_value = "RAW_PAYLOAD_SENTINEL"
        chat._create_response.side_effect = RuntimeError("upstream")
        for call_id in ("", "call-1"):
            with self.subTest(call_id=call_id):
                answer = await chat._handle_search_tool(
                    SimpleNamespace(id="response-1"),
                    _ToolCall("search_web", {"query": "limbus"}, call_id),
                    "system",
                    user_text="Limbus?",
                )
                self.assertIn("gặp lỗi khi tổng hợp", answer)
                self.assertNotIn("RAW_PAYLOAD_SENTINEL", answer)


class ExistingDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """guild_settings.db in production still has rows written by the old features."""

    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "guild_settings.db"

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    def execute(self, sql, values=()):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(sql, values).fetchall()
            db.commit()
            return rows

    async def test_old_ai_policy_with_retired_values_still_loads_and_updates(self):
        store = GuildAISettingsStore(self.path)
        await store.init()
        await store.ensure(1, legacy=True)
        self.execute("UPDATE guild_ai_settings SET limbus_enabled=0, study_enabled=0 WHERE guild_id=1")
        self.execute("INSERT INTO guild_ai_roles VALUES (1, 50, 'limbus'), (1, 51, 'study')")
        await store.set_roles(1, "web", [60])

        await store.init()
        policy = await store.update(1, 9, web_enabled=False)
        self.assertEqual(policy.response_mode, "mention")
        self.assertFalse(policy.web_enabled)
        roles = await store.role_map(1)
        self.assertNotIn("limbus", roles)
        self.assertNotIn("study", roles)
        self.assertEqual(roles["web"], {60})
        self.assertEqual(
            self.execute("SELECT limbus_enabled, study_enabled FROM guild_ai_settings"), [(0, 0)]
        )

    async def test_old_games_toggle_and_notifications_are_ignored_but_kept(self):
        toggles = GuildFeatureToggleStore(self.path)
        settings = GuildSettingsStore(self.path)
        await toggles.init()
        await settings.init()
        self.execute("INSERT INTO guild_feature_toggles VALUES (1, 'games', 0, 1, 0, 0, 0)")
        self.execute(
            "INSERT INTO guild_notification_settings VALUES (1, 'daily_reset', 'nikke', 1, 10, NULL, 0, 0, 0)"
        )

        await toggles.seed_existing_guilds([1], ART_CATEGORY)
        self.assertTrue(await toggles.is_enabled(1, ART_CATEGORY))
        self.assertEqual(await settings.list_destinations("coupon", "nikke", enabled_only=True), [])
        self.assertEqual(
            self.execute("SELECT enabled FROM guild_feature_toggles WHERE category='games'"), [(0,)]
        )
        self.assertEqual(self.execute("SELECT COUNT(*) FROM guild_notification_settings"), [(1,)])


if __name__ == "__main__":
    unittest.main()
