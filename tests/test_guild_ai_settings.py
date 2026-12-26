import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from guild_ai_settings import (
    AIAdmissionController,
    AIAdmissionDenied,
    GLOBAL_MAX_CONCURRENT,
    GLOBAL_MAX_VIDEO_SECONDS,
    GuildAIPolicy,
    GuildAISettingsStore,
)
from commands.settings import AISettingsView
from features.ai_actions import AIActions


class GuildAISettingsStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = GuildAISettingsStore(Path(self.tempdir.name) / "settings.db")
        await self.store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_new_guild_ensure_defaults_chat_ai_off(self):
        policy = await self.store.ensure(42, legacy=False)
        self.assertEqual(policy.response_mode, "off")
        self.assertFalse(policy.legacy)
        self.assertTrue(policy.memory_enabled)
        self.assertTrue(policy.web_enabled)

    async def test_legacy_ensure_keeps_historical_mention_default(self):
        policy = await self.store.ensure(10, legacy=True)
        self.assertEqual(policy.response_mode, "mention")
        self.assertTrue(policy.legacy)

    async def test_policy_channels_roles_and_limits_are_persistent(self):
        policy = await self.store.ensure(10, legacy=True)
        self.assertEqual(policy.response_mode, "mention")
        self.assertTrue(policy.memory_enabled)
        self.assertTrue(policy.legacy)

        policy = await self.store.update(
            10,
            99,
            response_mode="channels",
            memory_enabled=False,
            max_concurrent=999,
            max_video_seconds=99999,
        )
        self.assertEqual(policy.response_mode, "channels")
        self.assertFalse(policy.memory_enabled)
        self.assertEqual(policy.max_concurrent, GLOBAL_MAX_CONCURRENT)
        self.assertEqual(policy.max_video_seconds, GLOBAL_MAX_VIDEO_SECONDS)

        await self.store.set_channels(10, [100, 101, 100])
        await self.store.set_roles(10, "web", [200, 201, 200])
        self.assertEqual(await self.store.list_channels(10), {100, 101})
        self.assertEqual(await self.store.list_roles(10, "web"), {200, 201})

    async def test_ensure_does_not_rewrite_existing_response_mode(self):
        await self.store.ensure(7, legacy=True)
        await self.store.update(7, 1, response_mode="channels")
        again = await self.store.ensure(7, legacy=False)
        self.assertEqual(again.response_mode, "channels")
        self.assertTrue(again.legacy)

    async def test_first_rollout_preserves_existing_and_later_guild_is_new(self):
        await self.store.seed_existing_guilds([1, 2])
        first = await self.store.get(1)
        second = await self.store.get(2)
        self.assertTrue(first.legacy)
        self.assertTrue(second.legacy)
        self.assertEqual(first.response_mode, "mention")
        self.assertEqual(second.response_mode, "mention")

        await self.store.seed_existing_guilds([1, 2, 3])
        third = await self.store.get(3)
        self.assertFalse(third.legacy)
        self.assertEqual(third.response_mode, "off")
        # Already-seeded guilds stay on mention even after later seed passes.
        self.assertEqual((await self.store.get(1)).response_mode, "mention")

    async def test_ai_settings_panel_fits_discord_component_rows(self):
        cog = type("Cog", (), {"ai_store": self.store})()
        view = AISettingsView(
            cog,
            guild_id=1,
            user_id=2,
            role_capability="chat",
            policy=GuildAIPolicy(guild_id=1, response_mode="off"),
            channels=set(),
            roles=set(),
        )
        # 4 selects + enable/disable Chat AI + limits + two clear buttons
        self.assertEqual(len(view.children), 9)
        self.assertLessEqual(len(view.children), 25)
        by_row: dict[int, int] = {}
        for child in view.children:
            by_row[child.row] = by_row.get(child.row, 0) + 1
        self.assertLessEqual(max(by_row), 5)
        self.assertLessEqual(max(by_row.keys()), 4)
        embed = await view.build_embed()
        self.assertIn("Chat AI", embed.description or "")
        self.assertIn("Đang tắt", embed.description or "")
        self.assertLessEqual(len(embed.description or ""), 4096)

    async def test_home_channel_panel_explains_itself_and_enable_keeps_it(self):
        await self.store.init()
        await self.store.update(1, 2, response_mode="channels")
        cog = MagicMock(ai_store=self.store)
        for channels, expected in (({55}, "<#55>"), (set(), "Chưa chọn")):
            view = AISettingsView(
                cog, guild_id=1, user_id=2, role_capability="chat",
                policy=await self.store.get(1), channels=channels, roles=set(),
            )
            text = (await view.build_embed()).description
            self.assertIn("Kênh riêng của Peto", text)
            self.assertIn(expected, text)
            self.assertNotIn("bị chặn", text)
        view.replace = AsyncMock()
        await view.enable_chat_ai.callback(MagicMock(user=MagicMock(id=2)))
        self.assertEqual((await self.store.get(1)).response_mode, "channels")


class AskPetoContextMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_ask_peto_denies_when_chat_ai_off_before_modal(self):
        bot = MagicMock()
        policy = GuildAIPolicy(guild_id=11, response_mode="off")
        grok = MagicMock()
        grok.ai_settings = MagicMock()
        grok.ai_settings.ensure = AsyncMock(return_value=policy)
        bot.get_cog.return_value = grok

        cog = AIActions(bot)
        interaction = MagicMock()
        interaction.guild_id = 11
        interaction.response.send_message = AsyncMock()
        interaction.response.send_modal = AsyncMock()

        await cog.ask_peto(interaction, MagicMock())

        interaction.response.send_message.assert_awaited_once()
        denial = interaction.response.send_message.await_args.args[0]
        self.assertIn("Chat AI", denial)
        self.assertIn("/settings ai", denial)
        interaction.response.send_modal.assert_not_awaited()

    async def test_ask_peto_opens_modal_when_chat_ai_on(self):
        bot = MagicMock()
        policy = GuildAIPolicy(guild_id=11, response_mode="mention")
        grok = MagicMock()
        grok.ai_settings = MagicMock()
        grok.ai_settings.ensure = AsyncMock(return_value=policy)
        bot.get_cog.return_value = grok

        cog = AIActions(bot)
        interaction = MagicMock()
        interaction.guild_id = 11
        interaction.response.send_message = AsyncMock()
        interaction.response.send_modal = AsyncMock()

        await cog.ask_peto(interaction, MagicMock(content="hello"))

        interaction.response.send_modal.assert_awaited_once()
        interaction.response.send_message.assert_not_awaited()


class AIAdmissionControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_user_cannot_overlap(self):
        controller = AIAdmissionController()
        policy = GuildAIPolicy(guild_id=1, cooldown_seconds=0)
        async with controller.admit(1, 50, policy):
            with self.assertRaises(AIAdmissionDenied) as caught:
                async with controller.admit(1, 50, policy):
                    pass
        self.assertEqual(caught.exception.reason, "running")

    async def test_guild_limit_queues_fifo_without_blocking_other_guild(self):
        controller = AIAdmissionController()
        policy = GuildAIPolicy(guild_id=1, cooldown_seconds=0, max_concurrent=1)
        order = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def first():
            async with controller.admit(1, 1, policy):
                order.append("first")
                first_started.set()
                await release_first.wait()

        async def second():
            await first_started.wait()
            async with controller.admit(1, 2, policy):
                order.append("second")

        first_task = asyncio.create_task(first())
        second_task = asyncio.create_task(second())
        await first_started.wait()
        await asyncio.sleep(0)
        async with controller.admit(2, 3, policy):
            order.append("other")
        release_first.set()
        await asyncio.gather(first_task, second_task)
        self.assertEqual(order, ["first", "other", "second"])

    async def test_cooldown_applies_after_an_accepted_request(self):
        controller = AIAdmissionController()
        policy = GuildAIPolicy(guild_id=1, cooldown_seconds=10)
        async with controller.admit(1, 7, policy):
            pass
        with self.assertRaises(AIAdmissionDenied) as caught:
            async with controller.admit(1, 7, policy):
                pass
        self.assertEqual(caught.exception.reason, "cooldown")
        self.assertGreater(caught.exception.retry_after, 0)

    async def test_heavy_cooldown_does_not_block_later_ordinary_chat(self):
        controller = AIAdmissionController()
        policy = GuildAIPolicy(
            guild_id=1,
            cooldown_seconds=0,
            heavy_cooldown_seconds=30,
        )
        async with controller.admit(1, 8, policy, heavy=True):
            pass
        async with controller.admit(1, 8, policy, heavy=False):
            pass
        with self.assertRaises(AIAdmissionDenied) as caught:
            async with controller.admit(1, 8, policy, heavy=True):
                pass
        self.assertEqual(caught.exception.reason, "heavy_cooldown")


if __name__ == "__main__":
    unittest.main()
