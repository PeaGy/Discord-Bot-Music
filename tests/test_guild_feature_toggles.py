import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from commands.danbooru import Danbooru
from commands.settings import ArtSettingsView, Settings
from guild_feature_toggles import (
    ART_CATEGORY,
    ART_DISABLED_MESSAGE,
    GuildFeatureToggle,
    GuildFeatureToggleStore,
)


class GuildFeatureToggleStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = GuildFeatureToggleStore(Path(self.tempdir.name) / "settings.db")
        await self.store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_missing_row_treats_art_as_enabled(self):
        self.assertTrue(await self.store.is_enabled(99, ART_CATEGORY))
        self.assertIsNone(await self.store.get(99, ART_CATEGORY))

    async def test_new_guild_ensure_defaults_art_on(self):
        toggle = await self.store.ensure(42, ART_CATEGORY, legacy=False)
        self.assertEqual(toggle.category, ART_CATEGORY)
        self.assertTrue(toggle.enabled)
        self.assertFalse(toggle.legacy)
        self.assertTrue(await self.store.is_enabled(42, ART_CATEGORY))

    async def test_ensure_does_not_rewrite_existing_toggle(self):
        await self.store.ensure(7, ART_CATEGORY, legacy=True)
        await self.store.set_enabled(7, ART_CATEGORY, False, 1)
        again = await self.store.ensure(7, ART_CATEGORY, legacy=False)
        self.assertFalse(again.enabled)
        self.assertTrue(again.legacy)

    async def test_first_rollout_seeds_existing_on_and_later_guild_is_new(self):
        await self.store.seed_existing_guilds([1, 2], ART_CATEGORY)
        first = await self.store.get(1, ART_CATEGORY)
        second = await self.store.get(2, ART_CATEGORY)
        self.assertTrue(first.enabled)
        self.assertTrue(second.enabled)
        self.assertTrue(first.legacy)
        self.assertTrue(second.legacy)

        await self.store.seed_existing_guilds([1, 2, 3], ART_CATEGORY)
        third = await self.store.get(3, ART_CATEGORY)
        self.assertTrue(third.enabled)
        self.assertFalse(third.legacy)
        # Already-seeded guilds stay ON even after later seed passes.
        self.assertTrue((await self.store.get(1, ART_CATEGORY)).enabled)

    async def test_set_enabled_persists_off_and_on(self):
        await self.store.ensure(5, ART_CATEGORY)
        off = await self.store.set_enabled(5, ART_CATEGORY, False, 9)
        self.assertFalse(off.enabled)
        self.assertFalse(await self.store.is_enabled(5, ART_CATEGORY))
        on = await self.store.set_enabled(5, ART_CATEGORY, True, 9)
        self.assertTrue(on.enabled)


class ArtSettingsPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = GuildFeatureToggleStore(Path(self.tempdir.name) / "settings.db")
        await self.store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_art_settings_panel_and_command_surface(self):
        cog = Settings(bot=object())
        cog.feature_store = self.store
        self.assertEqual(
            {command.name for command in cog.settings.commands},
            {"notifications", "ai", "art"},
        )
        toggle = GuildFeatureToggle(
            guild_id=1,
            category=ART_CATEGORY,
            enabled=True,
            updated_by=0,
            updated_at=0,
        )
        view = ArtSettingsView(cog, guild_id=1, user_id=2, toggle=toggle)
        self.assertEqual(len(view.children), 2)
        embed = await view.build_embed()
        self.assertIn("Danbooru", embed.description or "")
        self.assertIn("Đang bật", embed.description or "")
        self.assertIn("/settings ai", embed.description or "")
        self.assertLessEqual(len(embed.description or ""), 4096)


class DanbooruArtGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_art_command_denies_when_category_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = Danbooru(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 11
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()

        await cog.art.callback(cog, interaction, tags="hatsune_miku")

        interaction.response.send_message.assert_awaited_once()
        denial = interaction.response.send_message.await_args.args[0]
        self.assertEqual(denial, ART_DISABLED_MESSAGE)
        interaction.response.defer.assert_not_awaited()
        store.is_enabled.assert_awaited_once_with(11, ART_CATEGORY)

    async def test_art_command_defers_when_category_on(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=True)
        cog = Danbooru(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 11
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch(
            "commands.danbooru.danbooru_client.search_posts",
            new=AsyncMock(return_value=[]),
        ):
            await cog.art.callback(cog, interaction, tags="hatsune_miku")

        interaction.response.defer.assert_awaited_once()
        interaction.response.send_message.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
