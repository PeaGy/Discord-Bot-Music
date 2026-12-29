"""Luật Buckshot, nhà cái, bàn chơi trên Discord và phần cộng/trừ án."""

from __future__ import annotations

import os
import random
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import buckshot_table
import moderation as rules
from buckshot import DEALER, ITEMS, MAX_ITEMS, MAX_LIVES, PLAYER, Game
from buckshot_table import START_ID, Casino, GameView, LobbyView, casino_facts
from commands.moderation import Moderation
from moderation import GambleLog
from tests.test_moderation import GUILD, OWNER, Channel, ModerationCase, http_error


def setup(shells, *, player=(), dealer=(), lives=(MAX_LIVES, MAX_LIVES), seed=1) -> Game:
    """``shells`` như "LB": viên thật rồi viên giả."""
    game = Game(random.Random(seed))
    game.shells = [shell == "L" for shell in shells]
    game.position, game.load, game.log = 0, 2, []
    for side, items, count in zip(game.sides, (player, dealer), lives):
        side.items, side.lives = Counter(items), count
    return game


class RuleTests(unittest.TestCase):
    def test_loads_and_items_follow_the_agreed_rhythm(self):
        for seed in range(150):
            game = Game(random.Random(seed))
            self.assertTrue(2 <= len(game.shells) <= 8)
            self.assertEqual(set(game.shells), {True, False})
            self.assertEqual([side.items.total() for side in game.sides], [0, 0])
            game._reload()
            self.assertEqual([side.items.total() for side in game.sides], [2, 2])
            game._reload()
            self.assertEqual([side.items.total() for side in game.sides], [6, 6])
            game._reload()
            self.assertEqual([side.items.total() for side in game.sides], [MAX_ITEMS, MAX_ITEMS])

    def test_shot_outcomes_decide_the_next_turn(self):
        for shell, target, turn, lives in (
            ("L", DEALER, DEALER, [5, 4]), ("B", DEALER, DEALER, [5, 5]),
            ("L", PLAYER, DEALER, [4, 5]), ("B", PLAYER, PLAYER, [5, 5]),
        ):
            with self.subTest(shell=shell, target=target):
                game = setup(shell + "LB")
                game.shoot(PLAYER, target)
                self.assertEqual((game.turn, [side.lives for side in game.sides]), (turn, lives))

    def test_empty_gun_reloads_and_the_player_starts(self):
        game = setup("B", lives=(3, 2))
        game.shoot(PLAYER, DEALER)
        self.assertEqual((game.load, game.turn), (3, PLAYER))
        self.assertEqual([side.lives for side in game.sides], [3, 2])

    def test_last_life_ends_the_game(self):
        game = setup("LL", lives=(5, 1))
        game.shoot(PLAYER, DEALER)
        self.assertEqual(game.winner, PLAYER)
        with self.assertRaises(ValueError):
            game.shoot(DEALER, PLAYER)

    def test_saw_counts_for_one_shot_even_a_blank(self):
        game = setup("LBL", player=["saw", "saw"])
        game.use(PLAYER, "saw")
        self.assertIn("cưa rồi", game.blocked(PLAYER, "saw"))
        game.shoot(PLAYER, DEALER)
        self.assertEqual((game.sides[DEALER].lives, game.sawed), (3, False))
        game = setup("BL", player=["saw"])
        game.use(PLAYER, "saw")
        game.shoot(PLAYER, PLAYER)
        self.assertFalse(game.sawed)

    def test_cuffs_skip_one_turn_and_cannot_be_chained(self):
        game = setup("BBBBL", player=["cuffs", "cuffs"])
        game.use(PLAYER, "cuffs")
        self.assertIsNotNone(game.blocked(PLAYER, "cuffs"))
        game.shoot(PLAYER, DEALER)
        self.assertEqual(game.turn, PLAYER)
        self.assertIsNotNone(game.blocked(PLAYER, "cuffs"))
        game.shoot(PLAYER, DEALER)
        self.assertEqual(game.turn, DEALER)
        game.shoot(DEALER, PLAYER)
        self.assertIsNone(game.blocked(PLAYER, "cuffs"))

    def test_healing_is_locked_on_the_last_life_and_capped(self):
        game = setup("LB", player=["smoke", "medicine", "adrenaline"], dealer=["smoke"], lives=(1, 5))
        self.assertEqual(game.usable(PLAYER), [])  # Lấy thuốc của nhà cái cũng không hồi được.
        game.sides[PLAYER].lives = MAX_LIVES
        self.assertIsNotNone(game.blocked(PLAYER, "smoke"))
        game.sides[PLAYER].lives = 4
        with patch.object(game.rng, "random", return_value=0.0):
            game.use(PLAYER, "medicine")
        self.assertEqual(game.sides[PLAYER].lives, MAX_LIVES)
        game = setup("LB", player=["medicine"], lives=(2, 5))
        with patch.object(game.rng, "random", return_value=0.99):
            game.use(PLAYER, "medicine")
        self.assertEqual((game.sides[PLAYER].lives, game.winner), (1, None))

    def test_beer_inverter_glass_and_phone(self):
        game = setup("LBL", player=["glass", "inverter", "beer", "phone"])
        game.use(PLAYER, "glass")
        self.assertIn("đạn thật", game.log[-1])
        self.assertEqual(game.live_chance(PLAYER), 1.0)
        game.use(PLAYER, "inverter")
        self.assertEqual(game.live_chance(PLAYER), 0.0)
        game.use(PLAYER, "beer")
        self.assertIn("đạn giả", game.log[-1])
        self.assertEqual((game.inverted, game.turn), (False, PLAYER))
        self.assertEqual(game.live_chance(PLAYER), 0.5)
        game.use(PLAYER, "phone")
        self.assertIn("viên thứ 2", game.log[-1])
        self.assertEqual(game.live_chance(PLAYER), 0.0)
        game.sides[PLAYER].items["phone"] = 1
        game.shoot(PLAYER, PLAYER)
        self.assertIsNotNone(game.blocked(PLAYER, "phone"))

    def test_log_keeps_only_what_followed_the_players_last_move(self):
        game = setup("BBLB", player=["glass"])
        game.use(PLAYER, "glass")
        game.shoot(PLAYER, DEALER)
        self.assertEqual(len(game.log), 1)
        game.shoot(DEALER, PLAYER)
        self.assertEqual(len(game.log), 2)
        with self.assertRaises(ValueError):
            game.use(PLAYER, "saw")  # Bấm hụt thì không mất lời thoại.
        self.assertEqual(len(game.log), 2)

    def test_beer_on_the_last_shell_reloads(self):
        game = setup("L", player=["beer"])
        game.use(PLAYER, "beer")
        self.assertEqual((game.load, game.turn), (3, PLAYER))

    def test_adrenaline_takes_one_item_but_never_adrenaline(self):
        game = setup("LB", player=["adrenaline"], dealer=["adrenaline"])
        self.assertIsNotNone(game.blocked(PLAYER, "adrenaline"))
        game = setup("LB", player=["adrenaline"], dealer=["saw", "adrenaline"])
        self.assertEqual(game.stealable(PLAYER), ["saw"])
        with self.assertRaises(ValueError):
            game.steal(PLAYER, "adrenaline")
        game.steal(PLAYER, "saw")
        self.assertTrue(game.sawed)
        self.assertFalse(game.sides[PLAYER].items)
        self.assertEqual(game.sides[DEALER].items, Counter(["adrenaline"]))


class DealerTests(unittest.TestCase):
    def test_dealer_does_not_peek_at_the_order(self):
        """Cùng thông tin thì phải đi cùng một nước, dù viên trên nòng khác nhau."""
        for shells in ("LBBB", "BLBB", "BBBL"):
            game = setup(shells)
            game.turn = DEALER
            with patch.object(game, "shoot") as shoot:
                game.dealer_move()
            shoot.assert_called_once_with(DEALER, DEALER)
        for shells in ("LLLB", "BLLL"):
            game = setup(shells)
            game.turn = DEALER
            with patch.object(game, "shoot") as shoot:
                game.dealer_move()
            shoot.assert_called_once_with(DEALER, PLAYER)

    def test_dealer_flips_a_coin_when_both_kinds_are_equal(self):
        targets = []
        for seed in range(20):
            picked = set()
            for shells in ("LBLB", "BLBL"):
                game = setup(shells, seed=seed)
                game.turn = DEALER
                game.rng = random.Random(seed)
                with patch.object(game, "shoot") as shoot:
                    game.dealer_move()
                picked.add(shoot.call_args.args[1])
            self.assertEqual(len(picked), 1)
            targets += picked
        self.assertEqual(set(targets), {PLAYER, DEALER})

    def test_dealer_never_reveals_what_it_saw(self):
        for key in ("glass", "phone"):
            game = setup("LBLB", dealer=[key])
            game.turn = DEALER
            game.dealer_move()
            self.assertNotIn("đạn", game.log[-1])
            self.assertEqual(game.sides[PLAYER].known, {})

    def test_whole_games_always_end_within_the_limits(self):
        wins = 0
        for seed in range(200):
            game = Game(random.Random(seed))
            for _ in range(500):
                for side in game.sides:
                    self.assertTrue(0 < side.lives <= MAX_LIVES and side.items.total() <= MAX_ITEMS)
                game.play(game.turn)
                if game.winner is not None:
                    break
            self.assertIsNotNone(game.winner)
            wins += game.winner == PLAYER
        self.assertTrue(0 < wins < 200)


class Response:
    def __init__(self):
        self.send_message, self.defer = AsyncMock(), AsyncMock()


def click(user, channel, custom_id="x"):
    return SimpleNamespace(
        user=user, guild_id=GUILD, channel=channel, channel_id=channel.id,
        response=Response(), data={"custom_id": custom_id}, edit_original_response=channel.edit,
    )


def text_of(view) -> str:
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def ids_of(view) -> set[str]:
    return {item.custom_id for item in view.walk_children() if getattr(item, "custom_id", None)}


class TableTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = SimpleNamespace(id=20, display_name="Mây")
        self.message = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
        self.channel = SimpleNamespace(
            id=55, send=AsyncMock(return_value=self.message), edit=self.message.edit
        )
        self.moderation = SimpleNamespace(
            gamble_refusal=AsyncMock(return_value=None), is_serving=AsyncMock(return_value=True),
            settle_gamble=AsyncMock(return_value=1234),
        )
        self.client = SimpleNamespace(
            user=SimpleNamespace(id=9), add_view=MagicMock(), get_channel=lambda _id: self.channel
        )
        self.casino = Casino(self.client, lambda: self.moderation, 55)
        pause = patch.object(buckshot_table, "DEALER_PAUSE_SECONDS", 0)
        pause.start()
        self.addCleanup(pause.stop)

    async def sit(self, game=None) -> GameView:
        await self.casino.start(click(self.user, self.channel))
        view = self.channel.send.await_args.kwargs["view"]
        if game:
            view.game = game
            view.render()
        return view

    def shown(self):
        return self.message.edit.await_args.kwargs["view"]

    async def test_refused_player_gets_a_private_reason(self):
        self.moderation.gamble_refusal.return_value = "Súng còn nóng."
        interaction = click(self.user, self.channel)
        await self.casino.start(interaction)
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.channel.send.assert_not_awaited()
        self.moderation.gamble_refusal.return_value = None
        await self.sit()  # Bị từ chối không được giữ chỗ.
        self.channel.send.assert_awaited_once()

    async def test_one_game_at_a_time_and_only_the_owner_plays(self):
        view = await self.sit()
        await self.casino.start(click(self.user, self.channel))
        self.channel.send.assert_awaited_once()
        stranger = click(SimpleNamespace(id=21), self.channel)
        self.assertFalse(await view.interaction_check(stranger))
        self.assertTrue(await view.interaction_check(click(self.user, self.channel)))

    async def test_win_frees_and_loss_adds_time(self):
        view = await self.sit(setup("LB", lives=(5, 1)))
        await view.act(click(self.user, self.channel), "dealer")
        self.moderation.settle_gamble.assert_awaited_once_with(GUILD, 20, True)
        self.assertIn("Ngươi thắng", text_of(self.shown()))
        self.assertIn(START_ID, ids_of(self.shown()))
        view = await self.sit(setup("LL", lives=(1, 5)))
        await view.act(click(self.user, self.channel), "self")
        self.moderation.settle_gamble.assert_awaited_with(GUILD, 20, False)
        self.assertIn("Cộng 10 phút", text_of(self.shown()))

    async def test_free_people_practice_without_touching_any_sentence(self):
        self.moderation.is_serving.return_value = False
        for game, action, result in (
            (setup("LB", lives=(5, 1)), "dealer", "Ngươi thắng"),
            (setup("LL", lives=(1, 5)), "self", "không cộng án"),
        ):
            view = await self.sit(game)
            self.assertIn("Bàn chơi thử của Mây", text_of(view))
            await view.act(click(self.user, self.channel), action)
            self.assertIn(result, text_of(self.shown()))
        # Bị nhốt giữa ván thử thì ván đó vẫn là chơi thử.
        view = await self.sit(setup("LB", lives=(5, 1)))
        self.moderation.is_serving.return_value = True
        await view.act(click(self.user, self.channel), "dealer")
        self.moderation.gamble_refusal.assert_not_awaited()
        self.moderation.settle_gamble.assert_not_awaited()
        self.assertEqual(self.message.delete.await_count, 3)

    async def test_real_games_are_kept_in_the_channel(self):
        view = await self.sit(setup("LB", lives=(5, 1)))
        await view.act(click(self.user, self.channel), "dealer")
        self.message.delete.assert_not_awaited()

    async def test_dealer_plays_until_it_is_the_players_turn(self):
        view = await self.sit(setup("BLBLBL"))
        await view.act(click(self.user, self.channel), "dealer")
        self.assertEqual((view.game.turn, view.busy), (PLAYER, False))
        self.assertGreaterEqual(self.message.edit.await_count, 2)

    async def test_adrenaline_asks_what_to_take_and_can_be_cancelled(self):
        view = await self.sit(setup("LB", player=["adrenaline"], dealer=["saw"]))
        await view.act(click(self.user, self.channel), "use", "adrenaline")
        self.assertIn("lấy món nào", text_of(self.shown()))
        await view.act(click(self.user, self.channel), "cancel")
        self.assertEqual(view.game.sides[PLAYER].items["adrenaline"], 1)
        await view.act(click(self.user, self.channel), "use", "adrenaline")
        await view.act(click(self.user, self.channel), "steal", "saw")
        self.assertTrue(view.game.sawed)

    async def test_stale_button_only_redraws_the_table(self):
        view = await self.sit(setup("LB"))
        with self.assertLogs(buckshot_table.logger, "INFO"):
            await view.act(click(self.user, self.channel), "use", "saw")
        self.assertEqual((view.game.position, view.busy), (0, False))
        view.busy = True
        await view.act(click(self.user, self.channel), "dealer")
        self.assertEqual(view.game.position, 0)

    async def test_leaving_the_table_loses_but_a_stuck_table_does_not(self):
        view = await self.sit()
        await view.on_timeout()
        await view.on_timeout()
        self.moderation.settle_gamble.assert_awaited_once_with(GUILD, 20, False)
        self.moderation.settle_gamble.reset_mock()
        view = await self.sit(setup("BLB"))
        self.message.edit.side_effect = http_error(discord.HTTPException, 500)
        with self.assertLogs(buckshot_table.logger, "WARNING"):
            await view.act(click(self.user, self.channel), "self")
            await view.on_timeout()
        self.moderation.settle_gamble.assert_not_awaited()

    async def test_table_does_not_count_shells_for_the_player(self):
        view = await self.sit(setup("LBLB", player=["glass"]))
        await view.act(click(self.user, self.channel), "use", "glass")
        self.assertIn("đạn thật", text_of(self.shown()))
        await view.act(click(self.user, self.channel), "dealer")
        self.assertNotRegex(buckshot_table.describe(view.game, "Mây"), "[🔴⚪]|viên|thật|giả")

    async def test_released_during_the_game_cancels_it(self):
        view = await self.sit()
        self.moderation.is_serving.return_value = False
        await view.act(click(self.user, self.channel), "self")
        self.assertIn("không còn là tù nhân", text_of(self.shown()))
        self.moderation.settle_gamble.assert_not_awaited()
        self.assertFalse(self.casino._seated)

    async def test_opening_posts_once_and_clears_interrupted_games(self):
        def history(*messages):
            async def walk(limit):
                for message in messages:
                    yield message
            return walk

        self.channel.history = history()
        await self.casino.open()
        await self.casino.open()
        self.channel.send.assert_awaited_once()
        self.assertIn(START_ID, ids_of(self.channel.send.await_args.kwargs["view"]))
        self.channel.send.reset_mock()
        button = SimpleNamespace(custom_id="buckshot:game:self")
        old = SimpleNamespace(
            author=self.client.user, edit=AsyncMock(),
            components=[SimpleNamespace(children=[SimpleNamespace(children=[button])])],
        )
        self.channel.history = history(old)
        await Casino(self.client, lambda: self.moderation, 55).open()
        self.assertIn("không tính", text_of(old.edit.await_args.kwargs["view"]))
        self.channel.send.assert_awaited_once()  # Bàn cũ không thay được lời mời.
        self.channel.send.reset_mock()
        lobby = SimpleNamespace(
            author=self.client.user, edit=AsyncMock(),
            components=[SimpleNamespace(content="## Buckshot Roulette\nLuật cũ")],
        )
        self.channel.history = history(lobby)
        await Casino(self.client, lambda: self.moderation, 55).open()
        self.assertIn("chơi thử", text_of(lobby.edit.await_args.kwargs["view"]))
        self.channel.send.assert_not_awaited()

    async def test_everything_fits_discord_limits(self):
        for seed in range(40):
            game = Game(random.Random(seed))
            view = GameView(self.casino, SimpleNamespace(id=1, display_name="*" * 32), GUILD, game)
            while game.winner is None:
                view.render()
                self.assertLess(view.content_length(), 4000)
                self.assertLessEqual(view.total_children_count, 40)
                game.play(game.turn)
        self.assertLess(len(buckshot_table.RULES_TEXT), 2000)
        self.assertTrue(LobbyView(self.casino).is_persistent())

    def test_bigdeck_learns_the_rules_only_when_asked(self):
        self.assertEqual(casino_facts(["chán vãi"]), "")
        facts = casino_facts(["buckshot chơi sao"])
        for item in ITEMS.values():
            self.assertIn(item.name, facts)


class GambleTests(ModerationCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.casino = Channel(55)
        self.guild.channels.append(self.casino)
        environment = patch.dict(os.environ, {"JAIL_CASINO_CHANNEL_ID": "55"})
        environment.start()
        self.addCleanup(environment.stop)
        await self.build()
        await self.run_command(Moderation.jail, self.mod, self.friend, "10m", "quậy")

    async def settle(self, won):
        return await self.cog.settle_gamble(GUILD, self.friend.id, won)

    async def refusal(self):
        return await self.cog.gamble_refusal(GUILD, self.friend.id)

    async def test_jail_leaves_the_casino_open(self):
        self.assertIsNone(self.casino.overwrites_for(self.role).view_channel)
        self.assertIsNone(self.casino.overwrites_for(self.friend).view_channel)
        self.assertIs(self.guild.get_channel(31).overwrites_for(self.role).view_channel, False)
        self.assertIn(self.casino.mention, self.jail.send.await_args.args[0])

    async def test_winning_frees_the_inmate(self):
        self.assertIsNone(await self.refusal())
        self.assertIsNotNone(await self.settle(True))
        self.assertIsNone(await self.store.inmate(GUILD, self.friend.id))
        self.assertNotIn(self.role, self.friend.roles)
        self.assertIn("chỉ dành cho tù nhân", await self.refusal())
        self.assertIsNone(await self.settle(False))

    async def test_failed_release_is_retried_by_the_loop(self):
        self.friend.remove_roles.side_effect = http_error()
        with self.assertLogs("commands.moderation", "WARNING"):
            await self.settle(True)
        inmate = await self.store.inmate(GUILD, self.friend.id)
        self.assertLessEqual(inmate.release_at, time.time())

    async def test_losing_adds_time_then_cools_down_then_hits_the_cap(self):
        before = (await self.store.inmate(GUILD, self.friend.id)).release_at
        self.assertEqual(await self.settle(False), before + rules.GAMBLE_PENALTY_SECONDS)
        self.assertIn("còn nóng", await self.refusal())
        log = await self.store.gamble_log(GUILD, self.friend.id)
        self.assertEqual((log.losses, log.penalty), (1, 600))
        await self.store.save_gamble_log(GUILD, self.friend.id, GambleLog(11, 6600, 0))
        self.assertIsNone(await self.refusal())
        await self.store.save_gamble_log(GUILD, self.friend.id, GambleLog(12, 7200, 0))
        self.assertIn("thua đủ rồi", await self.refusal())

    async def test_new_sentence_starts_a_new_count(self):
        await self.settle(False)
        await self.run_command(Moderation.unjail, self.mod, self.friend)
        self.assertEqual(await self.store.gamble_log(GUILD, self.friend.id), GambleLog())

    async def test_rebuilding_the_jail_keeps_the_casino_permissions(self):
        self.casino.overwrites[self.role] = discord.PermissionOverwrite(view_channel=True)
        await self.cog.build_jail(self.guild, OWNER)
        self.assertIs(self.casino.overwrites_for(self.role).view_channel, True)


if __name__ == "__main__":
    unittest.main()
