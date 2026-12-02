"""Regression tests for /settings features hub (feature-toggles Phase 2)."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from commands.settings import (
    HUB_CATEGORY_ORDER,
    FeatureStubView,
    FeaturesHubView,
    GamesSettingsView,
    MediaSettingsView,
    NotificationPickerView,
    Settings,
)
from economy_store import EconomyStore
from guild_ai_settings import GuildAISettingsStore
from guild_feature_toggles import (
    ART_CATEGORY,
    GAMES_CATEGORY,
    MEDIA_CATEGORY,
    MEDIA_EMBEDS_CATEGORY,
    GuildFeatureToggleStore,
)
from guild_settings import GuildSettingsStore


class FeaturesHubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.cog = Settings(bot=MagicMock())
        self.cog.bot.is_owner = AsyncMock(return_value=False)
        self.cog.store = GuildSettingsStore(root / "guild-settings.db")
        self.cog.ai_store = GuildAISettingsStore(root / "guild-ai.db")
        self.cog.feature_store = GuildFeatureToggleStore(root / "guild-features.db")
        self.cog.economy_store = EconomyStore(root / "economy.db")
        await self.cog.store.init()
        await self.cog.ai_store.init()
        await self.cog.feature_store.init()
        await self.cog.economy_store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_features_command_is_registered(self):
        names = {command.name for command in self.cog.settings.commands}
        self.assertTrue(
            {"notifications", "ai", "art", "media", "games", "features"} <= names
        )

    async def test_hub_embed_lists_all_categories_without_music_row(self):
        await self.cog.ai_store.ensure(10, legacy=False)
        await self.cog.feature_store.ensure(10, ART_CATEGORY, enabled=True)
        await self.cog.feature_store.ensure(10, MEDIA_CATEGORY, enabled=True)
        await self.cog.feature_store.ensure(10, MEDIA_EMBEDS_CATEGORY, enabled=True)
        await self.cog.feature_store.ensure(10, GAMES_CATEGORY, enabled=True)
        await self.cog.economy_store.update_settings(10, updated_by=1, enabled=True)

        view = await self.cog.create_features_view(10, 99)
        embed = view.build_embed()
        description = embed.description or ""

        self.assertIsInstance(view, FeaturesHubView)
        self.assertEqual(
            list(HUB_CATEGORY_ORDER),
            ["chat_ai", "media", "art", "games", "notifications", "economy"],
        )
        for label in (
            "Chat AI",
            "Media",
            "Art (Danbooru",
            "Games",
            "Notifications",
            "Economy",
        ):
            self.assertIn(label, description)
        self.assertIn("Đang tắt", description)  # Chat AI default off for new ensure
        self.assertIn("Đang bật", description)  # Art / Media / Economy
        self.assertIn("công tắc tắt nhạc", description.casefold())
        self.assertNotIn("**Music:**", description)
        self.assertLessEqual(len(description), 4096)

    async def test_hub_reflects_chat_ai_off_and_art_off(self):
        await self.cog.ai_store.ensure(11, legacy=False)
        await self.cog.feature_store.set_enabled(11, ART_CATEGORY, False, 5)
        await self.cog.feature_store.set_enabled(11, MEDIA_CATEGORY, False, 5)
        await self.cog.feature_store.set_enabled(11, MEDIA_EMBEDS_CATEGORY, True, 5)
        await self.cog.feature_store.set_enabled(11, GAMES_CATEGORY, False, 5)

        view = await self.cog.create_features_view(11, 5)
        description = view.build_embed().description or ""
        self.assertIn("**Chat AI:** 🔴 Đang tắt", description)
        self.assertIn("**Art (Danbooru `/art*`):** 🔴 Đang tắt", description)
        self.assertIn("**Media:** 🟡 Một phần đang tắt", description)
        self.assertIn("**Games:** 🔴 Đang tắt", description)

    async def test_hub_opens_ai_art_media_and_games_panels(self):
        await self.cog.ai_store.ensure(12, legacy=True)
        await self.cog.feature_store.ensure(12, ART_CATEGORY)
        await self.cog.feature_store.ensure(12, MEDIA_CATEGORY)
        await self.cog.feature_store.ensure(12, MEDIA_EMBEDS_CATEGORY)
        await self.cog.feature_store.ensure(12, GAMES_CATEGORY)

        hub = await self.cog.create_features_view(12, 7)
        interaction = MagicMock()
        interaction.response.edit_message = AsyncMock()

        await hub.open_category(interaction, "chat_ai")
        ai_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIn("Chat AI", ai_kwargs["embed"].title)

        interaction.response.edit_message.reset_mock()
        await hub.open_category(interaction, "art")
        art_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIn("Danbooru", art_kwargs["embed"].title)

        interaction.response.edit_message.reset_mock()
        await hub.open_category(interaction, "media")
        media_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIsInstance(media_kwargs["view"], MediaSettingsView)
        self.assertIn("Media", media_kwargs["embed"].title)

        interaction.response.edit_message.reset_mock()
        await hub.open_category(interaction, "games")
        games_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIsInstance(games_kwargs["view"], GamesSettingsView)
        self.assertIn("Games", games_kwargs["embed"].title)

    async def test_hub_notification_and_economy_detail(self):
        await self.cog.store.set_channel(14, "daily_reset", "limbus_company", 100, 1)
        await self.cog.store.set_enabled(14, "daily_reset", "limbus_company", True, 1)
        await self.cog.economy_store.update_settings(14, updated_by=1, enabled=False)
        await self.cog.feature_store.ensure(14, GAMES_CATEGORY, enabled=True)

        hub = await self.cog.create_features_view(14, 9)
        description = hub.build_embed().description or ""
        self.assertRegex(description, r"Notifications:\*\* 🟢 1/\d+ đích đang bật")
        self.assertIn("**Economy:** 🔴 Đang tắt", description)
        self.assertIn("**Games:** 🟢 Đang bật", description)

        interaction = MagicMock()
        interaction.response.edit_message = AsyncMock()

        await hub.open_category(interaction, "notifications")
        picker = interaction.response.edit_message.await_args.kwargs["view"]
        self.assertIsInstance(picker, NotificationPickerView)

        interaction.response.edit_message.reset_mock()
        await hub.open_category(interaction, "economy")
        economy_view = interaction.response.edit_message.await_args.kwargs["view"]
        self.assertIsInstance(economy_view, FeatureStubView)
        self.assertIn("/economy", economy_view.body)

    async def test_hub_rejects_other_users(self):
        hub = await self.cog.create_features_view(15, 42)
        foreign = SimpleNamespace(
            user=SimpleNamespace(
                id=99,
                guild_permissions=SimpleNamespace(
                    manage_guild=True, administrator=False
                ),
            ),
            guild_id=15,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        self.assertFalse(await hub.interaction_check(foreign))
        foreign.response.send_message.assert_awaited()


if __name__ == "__main__":
    unittest.main()
