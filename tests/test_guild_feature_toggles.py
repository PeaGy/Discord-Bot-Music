import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from commands.danbooru import Danbooru
from commands.settings import ArtSettingsView, GamesSettingsView, MediaSettingsView, Settings
from features.limbus_gacha import LimbusGacha
from features.limbus_wiki import LimbusWiki
from features.media_downloader import MediaDownloader
from features.social_embeds import SocialEmbeds
from guild_feature_toggles import (
    ART_CATEGORY,
    ART_DISABLED_MESSAGE,
    GAMES_CATEGORY,
    GAMES_DISABLED_MESSAGE,
    MEDIA_CATEGORY,
    MEDIA_DOWNLOAD_DISABLED_MESSAGE,
    MEDIA_EMBEDS_CATEGORY,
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

    async def test_missing_row_treats_media_toggles_as_enabled(self):
        self.assertTrue(await self.store.is_enabled(99, MEDIA_CATEGORY))
        self.assertTrue(await self.store.is_enabled(99, MEDIA_EMBEDS_CATEGORY))
        self.assertIsNone(await self.store.get(99, MEDIA_CATEGORY))
        self.assertIsNone(await self.store.get(99, MEDIA_EMBEDS_CATEGORY))

    async def test_missing_row_treats_games_as_enabled(self):
        self.assertTrue(await self.store.is_enabled(99, GAMES_CATEGORY))
        self.assertIsNone(await self.store.get(99, GAMES_CATEGORY))

    async def test_new_guild_ensure_defaults_art_on(self):
        toggle = await self.store.ensure(42, ART_CATEGORY, legacy=False)
        self.assertEqual(toggle.category, ART_CATEGORY)
        self.assertTrue(toggle.enabled)
        self.assertFalse(toggle.legacy)
        self.assertTrue(await self.store.is_enabled(42, ART_CATEGORY))

    async def test_new_guild_ensure_defaults_media_on(self):
        download = await self.store.ensure(42, MEDIA_CATEGORY, legacy=False)
        embeds = await self.store.ensure(42, MEDIA_EMBEDS_CATEGORY, legacy=False)
        self.assertTrue(download.enabled)
        self.assertTrue(embeds.enabled)
        self.assertFalse(download.legacy)
        self.assertFalse(embeds.legacy)

    async def test_new_guild_ensure_defaults_games_on(self):
        toggle = await self.store.ensure(42, GAMES_CATEGORY, legacy=False)
        self.assertEqual(toggle.category, GAMES_CATEGORY)
        self.assertTrue(toggle.enabled)
        self.assertFalse(toggle.legacy)
        self.assertTrue(await self.store.is_enabled(42, GAMES_CATEGORY))

    async def test_media_download_and_embeds_are_independent(self):
        await self.store.ensure(7, MEDIA_CATEGORY)
        await self.store.ensure(7, MEDIA_EMBEDS_CATEGORY)
        await self.store.set_enabled(7, MEDIA_CATEGORY, False, 1)
        self.assertFalse(await self.store.is_enabled(7, MEDIA_CATEGORY))
        self.assertTrue(await self.store.is_enabled(7, MEDIA_EMBEDS_CATEGORY))
        await self.store.set_enabled(7, MEDIA_EMBEDS_CATEGORY, False, 1)
        self.assertFalse(await self.store.is_enabled(7, MEDIA_EMBEDS_CATEGORY))
        self.assertFalse(await self.store.is_enabled(7, MEDIA_CATEGORY))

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

    async def test_media_rollout_seeds_both_categories_independently(self):
        await self.store.seed_existing_guilds([1], MEDIA_CATEGORY)
        await self.store.seed_existing_guilds([1], MEDIA_EMBEDS_CATEGORY)
        download = await self.store.get(1, MEDIA_CATEGORY)
        embeds = await self.store.get(1, MEDIA_EMBEDS_CATEGORY)
        self.assertTrue(download.enabled)
        self.assertTrue(embeds.enabled)
        self.assertTrue(download.legacy)
        self.assertTrue(embeds.legacy)

        await self.store.set_enabled(1, MEDIA_CATEGORY, False, 9)
        await self.store.seed_existing_guilds([1, 2], MEDIA_CATEGORY)
        # Existing download off stays off; new guild gets ON without legacy.
        self.assertFalse((await self.store.get(1, MEDIA_CATEGORY)).enabled)
        second = await self.store.get(2, MEDIA_CATEGORY)
        self.assertTrue(second.enabled)
        self.assertFalse(second.legacy)

    async def test_games_rollout_seeds_on_without_rewriting(self):
        await self.store.seed_existing_guilds([1, 2], GAMES_CATEGORY)
        first = await self.store.get(1, GAMES_CATEGORY)
        second = await self.store.get(2, GAMES_CATEGORY)
        self.assertTrue(first.enabled)
        self.assertTrue(second.enabled)
        self.assertTrue(first.legacy)
        self.assertTrue(second.legacy)

        await self.store.set_enabled(1, GAMES_CATEGORY, False, 9)
        await self.store.seed_existing_guilds([1, 2, 3], GAMES_CATEGORY)
        self.assertFalse((await self.store.get(1, GAMES_CATEGORY)).enabled)
        third = await self.store.get(3, GAMES_CATEGORY)
        self.assertTrue(third.enabled)
        self.assertFalse(third.legacy)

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
            {"notifications", "ai", "art", "media", "games", "features"},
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


class MediaSettingsPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = GuildFeatureToggleStore(Path(self.tempdir.name) / "settings.db")
        await self.store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_media_settings_panel_shows_both_toggles(self):
        cog = Settings(bot=object())
        cog.feature_store = self.store
        download = GuildFeatureToggle(
            guild_id=1,
            category=MEDIA_CATEGORY,
            enabled=True,
            updated_by=0,
            updated_at=0,
        )
        embeds = GuildFeatureToggle(
            guild_id=1,
            category=MEDIA_EMBEDS_CATEGORY,
            enabled=False,
            updated_by=0,
            updated_at=0,
        )
        view = MediaSettingsView(
            cog, guild_id=1, user_id=2, download_toggle=download, embeds_toggle=embeds
        )
        self.assertEqual(len(view.children), 4)
        embed = await view.build_embed()
        self.assertIn("/download", embed.description or "")
        self.assertIn("Social embed", embed.description or "")
        self.assertIn("Đang bật", embed.description or "")
        self.assertIn("Đang tắt", embed.description or "")
        self.assertIn("/settings ai", embed.description or "")
        self.assertIn("/settings art", embed.description or "")
        self.assertLessEqual(len(embed.description or ""), 4096)


class GamesSettingsPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = GuildFeatureToggleStore(Path(self.tempdir.name) / "settings.db")
        await self.store.init()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_games_settings_panel_and_command_surface(self):
        cog = Settings(bot=object())
        cog.feature_store = self.store
        self.assertIn(
            "games",
            {command.name for command in cog.settings.commands},
        )
        toggle = GuildFeatureToggle(
            guild_id=1,
            category=GAMES_CATEGORY,
            enabled=True,
            updated_by=0,
            updated_at=0,
        )
        view = GamesSettingsView(cog, guild_id=1, user_id=2, toggle=toggle)
        self.assertEqual(len(view.children), 2)
        embed = await view.build_embed()
        self.assertIn("/gacha", embed.description or "")
        self.assertIn("/exchange", embed.description or "")
        self.assertIn("/limbusasset", embed.description or "")
        self.assertIn("Đang bật", embed.description or "")
        self.assertIn("/economy", embed.description or "")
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


class MediaDownloadGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_command_denies_when_media_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = MediaDownloader(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 22
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()

        await cog.download_command.callback(
            cog, interaction, link="https://youtu.be/dQw4w9WgXcQ", format="auto"
        )

        interaction.response.send_message.assert_awaited_once()
        denial = interaction.response.send_message.await_args.args[0]
        self.assertEqual(denial, MEDIA_DOWNLOAD_DISABLED_MESSAGE)
        interaction.response.defer.assert_not_awaited()
        store.is_enabled.assert_awaited_once_with(22, MEDIA_CATEGORY)

    async def test_download_command_allows_dm_without_toggle_check(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = MediaDownloader(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = None
        interaction.response.send_message = AsyncMock()

        await cog.download_command.callback(
            cog, interaction, link="https://example.com/not-supported", format="auto"
        )

        store.is_enabled.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        message = interaction.response.send_message.await_args.args[0]
        self.assertIn("YouTube", message)


class SocialEmbedsGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_on_message_skips_when_embeds_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = SocialEmbeds(bot=MagicMock())
        cog.feature_store = store

        message = MagicMock()
        message.author.bot = False
        message.webhook_id = None
        message.content = "https://www.pixiv.net/artworks/123"
        message.guild = MagicMock()
        message.guild.id = 33

        with patch(
            "features.social_embeds.social_links_from_text",
            return_value=[MagicMock()],
        ) as parse:
            await cog.on_message(message)

        store.is_enabled.assert_awaited_once_with(33, MEDIA_EMBEDS_CATEGORY)
        parse.assert_not_called()

    async def test_on_message_runs_when_embeds_on(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=True)
        cog = SocialEmbeds(bot=MagicMock())
        cog.feature_store = store
        cog._send_pixiv = AsyncMock(return_value=False)
        cog._send_x = AsyncMock(return_value=False)
        cog._send_fixed_links = AsyncMock(return_value=False)
        cog._suppress_original = AsyncMock()

        class _Typing:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        message = MagicMock()
        message.author.bot = False
        message.webhook_id = None
        message.content = "https://x.com/user/status/1"
        message.guild = MagicMock()
        message.guild.id = 44
        message.channel.typing = MagicMock(return_value=_Typing())

        link = MagicMock()
        link.platform = "X / Twitter"
        link.fixed = "https://fxtwitter.com/user/status/1"

        with patch(
            "features.social_embeds.social_links_from_text",
            return_value=[link],
        ):
            await cog.on_message(message)

        store.is_enabled.assert_awaited_once_with(44, MEDIA_EMBEDS_CATEGORY)
        cog._send_x.assert_awaited_once()


class GamesGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_gacha_denies_when_games_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = LimbusGacha(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 55
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()

        await cog.gacha.callback(cog, interaction)

        interaction.response.send_message.assert_awaited_once()
        denial = interaction.response.send_message.await_args.args[0]
        self.assertEqual(denial, GAMES_DISABLED_MESSAGE)
        interaction.response.defer.assert_not_awaited()
        store.is_enabled.assert_awaited_once_with(55, GAMES_CATEGORY)

    async def test_exchange_identity_denies_when_games_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = LimbusGacha(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 56
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()

        await cog.exchange_identity.callback(cog, interaction, identity="Dummy")

        interaction.response.send_message.assert_awaited_once_with(
            GAMES_DISABLED_MESSAGE, ephemeral=True
        )
        interaction.response.defer.assert_not_awaited()

    async def test_limbusasset_status_denies_when_games_off(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = LimbusWiki(bot=MagicMock())
        cog.feature_store = store

        interaction = MagicMock()
        interaction.guild_id = 57
        interaction.response.send_message = AsyncMock()

        await cog.asset_status.callback(cog, interaction)

        interaction.response.send_message.assert_awaited_once_with(
            GAMES_DISABLED_MESSAGE, ephemeral=True
        )
        store.is_enabled.assert_awaited_once_with(57, GAMES_CATEGORY)

    async def test_limbusasset_status_allows_dm_without_toggle_check(self):
        store = MagicMock()
        store.is_enabled = AsyncMock(return_value=False)
        cog = LimbusWiki(bot=MagicMock())
        cog.feature_store = store
        cog._asset_status_sync = MagicMock(
            return_value={"total": 1, "with_image": 1, "last_sync": None}
        )

        interaction = MagicMock()
        interaction.guild_id = None
        interaction.response.send_message = AsyncMock()

        with patch(
            "features.limbus_wiki.asyncio.to_thread",
            new=AsyncMock(return_value=cog._asset_status_sync()),
        ):
            await cog.asset_status.callback(cog, interaction)

        store.is_enabled.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        message = interaction.response.send_message.await_args.args[0]
        self.assertIn("Limbus Asset Sync", message)


if __name__ == "__main__":
    unittest.main()
