"""Bàn Buckshot trong kênh sòng: Bigdeck làm nhà cái, lời thoại viết sẵn, không gọi AI."""

from __future__ import annotations

import asyncio
import logging

import discord

import moderation as rules
from buckshot import (
    BLANK, DEALER, ITEM_RULES, ITEMS, LIVE, MAX_LIVES, PLAYER, RULES, Game,
)


logger = logging.getLogger(__name__)

IDLE_SECONDS = 120
DEALER_PAUSE_SECONDS = 1.8
START_ID = "buckshot:start"
RULES_ID = "buckshot:rules"
GAME_PREFIX = "buckshot:game:"
LOBBY_SEARCH = 50
LOBBY_TITLE = "## Buckshot Roulette"
# Bàn chơi thử xong thì tự dọn, kẻo lấn hết kênh của tù nhân.
PRACTICE_CLEANUP_SECONDS = 300
ACCENT = discord.Colour.dark_red()
STAKES = (
    f"-# Thắng: ra tù ngay. Thua: cộng {rules.format_duration(rules.GAMBLE_PENALTY_SECONDS)}, "
    f"tối đa {rules.format_duration(rules.GAMBLE_MAX_PENALTY_SECONDS)} mỗi án. "
    f"Bỏ bàn {rules.format_duration(IDLE_SECONDS)} là thua.\n"
    "-# Không ở tù thì ngồi vào là chơi thử, thắng thua không ảnh hưởng gì."
)
RULES_TEXT = f"## Luật bàn\n{RULES}\n\n{ITEM_RULES}\n\n{STAKES}"


def _hearts(lives: int) -> str:
    return "❤️" * lives + "🖤" * (MAX_LIVES - lives)


def _items(side) -> str:
    return " · ".join(
        f"{ITEMS[key].emoji} {ITEMS[key].name}" + (f" ×{side.items[key]}" if side.items[key] > 1 else "")
        for key in ITEMS if side.items[key]
    ) or "không có đồ"


def _notes(game: Game) -> str:
    """Những viên người chơi đã biết, để khỏi phải lội lại lời thoại cũ."""
    notes = []
    for index, live in sorted(game.sides[PLAYER].known.items()):
        if index >= game.position:
            here = index == game.position
            shell = LIVE if live ^ (here and game.inverted) else BLANK
            notes.append(f"viên {'trên nòng' if here else f'thứ {index - game.position + 1}'} {shell}")
    return f"\n📝 Ngươi biết: {', '.join(notes)}" if notes else ""


def describe(game: Game, name: str) -> str:
    dealer, player = game.sides[DEALER], game.sides[PLAYER]
    live = sum(game.shells)
    status = [
        text for on, text in (
            (game.sawed, "🪚 súng đã cưa"),
            (game.inverted, "🔄 viên trên nòng đã bị đảo"),
            (dealer.cuff == 2, "⛓️ nhà cái đang bị còng"),
            (player.cuff == 2, "⛓️ ngươi đang bị còng"),
        ) if on
    ]
    return (
        f"**Nhà cái** {_hearts(dealer.lives)}\n-# {_items(dealer)}\n"
        f"**{name}** {_hearts(player.lives)}\n-# {_items(player)}\n\n"
        f"**Lần nạp {game.load}:** {live} {LIVE} thật, {len(game.shells) - live} {BLANK} giả, "
        f"còn {game.shells_left} viên\n"
        f"Đã ra: {' '.join(game.spent) or 'chưa viên nào'}"
        + (f"\n{' · '.join(status)}" if status else "")
        + _notes(game)
    )


class StartButton(discord.ui.Button):
    def __init__(self, casino: Casino):
        super().__init__(label="Ngồi vào bàn", emoji="🔫", style=discord.ButtonStyle.danger, custom_id=START_ID)
        self.casino = casino

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.casino.start(interaction)


class RulesButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Luật bàn", style=discord.ButtonStyle.secondary, custom_id=RULES_ID)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(RULES_TEXT, ephemeral=True)


class LobbyView(discord.ui.LayoutView):
    """Lời mời ngồi vào bàn. Nút sống qua khởi động lại nhờ custom_id cố định."""

    def __init__(self, casino: Casino, text: str = ""):
        super().__init__(timeout=None)
        text = text or (
            f"{LOBBY_TITLE}\nMột khẩu súng. Hai kẻ ngồi đối diện. Một người đứng dậy.\n"
            f"{RULES}\n{STAKES}"
        )
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(text),
            discord.ui.ActionRow(StartButton(casino), RulesButton()),
            accent_colour=ACCENT,
        ))


class GameButton(discord.ui.Button):
    def __init__(self, table: GameView, action: str, **options):
        super().__init__(custom_id=GAME_PREFIX + action, **options)
        self.table, self.action = table, action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.table.act(interaction, self.action)


class ItemSelect(discord.ui.Select):
    def __init__(self, table: GameView, action: str, keys: list[str], placeholder: str, disabled: bool):
        super().__init__(
            custom_id=GAME_PREFIX + action, placeholder=placeholder, disabled=disabled,
            options=[
                discord.SelectOption(
                    label=ITEMS[key].name, value=key, emoji=ITEMS[key].emoji, description=ITEMS[key].effect
                ) for key in keys
            ],
        )
        self.table, self.action = table, action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.table.act(interaction, self.action, self.values[0])


class GameView(discord.ui.LayoutView):
    def __init__(
        self, casino: Casino, player, guild_id: int, game: Game | None = None, *, practice: bool = False
    ):
        super().__init__(timeout=IDLE_SECONDS)
        self.practice = practice
        self.title = "Bàn chơi thử của" if practice else "Bàn của"
        self.casino, self.player, self.guild_id = casino, player, guild_id
        self.name = discord.utils.escape_markdown(player.display_name)
        self.game = game or Game()
        self.message: discord.Message | None = None
        self._edit_message = None
        self.busy = False
        self.stealing = False
        self.closed = False
        # Discord không cho cập nhật bàn thì người chơi không bấm được, đừng xử thua họ.
        self.stuck = False
        self.render()

    def render(self) -> None:
        game, mine = self.game, self.game.turn == PLAYER
        self.clear_items()
        prompt = "Tới lượt ngươi." if mine else "Tới lượt ta."
        if self.stealing:
            prompt = "Ngươi muốn lấy món nào của ta?"
        parts = [
            discord.ui.TextDisplay(f"## {self.title} {self.name}\n{describe(game, self.name)}"),
            discord.ui.Separator(),
            discord.ui.TextDisplay("\n".join(game.log) + f"\n\n**{prompt}**"),
        ]
        if self.stealing:
            parts += [
                discord.ui.ActionRow(ItemSelect(
                    self, "steal", game.stealable(PLAYER), "Lấy món nào?", not mine
                )),
                discord.ui.ActionRow(GameButton(self, "cancel", label="Thôi", disabled=not mine)),
            ]
        else:
            usable = game.usable(PLAYER) if mine else []
            if usable:
                parts.append(discord.ui.ActionRow(
                    ItemSelect(self, "use", usable, "Dùng đồ", False)
                ))
            parts.append(discord.ui.ActionRow(
                GameButton(self, "dealer", label="Bắn nhà cái", emoji="🔫",
                           style=discord.ButtonStyle.danger, disabled=not mine),
                GameButton(self, "self", label="Tự bắn mình", emoji="🎯",
                           style=discord.ButtonStyle.primary, disabled=not mine),
                RulesButton(),
            ))
        self.add_item(discord.ui.Container(*parts, accent_colour=ACCENT))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.player.id or (interaction.data or {}).get("custom_id") == RULES_ID:
            return True
        await interaction.response.send_message("Bàn này không phải của ngươi.", ephemeral=True)
        return False

    async def act(self, interaction: discord.Interaction, action: str, key: str = "") -> None:
        if self.busy or self.closed:
            await interaction.response.defer()
            return
        self.busy = True
        try:
            await interaction.response.defer()
            # Sửa qua lượt bấm thì mỗi bàn có hạn mức riêng, nhiều bàn không làm chậm nhau.
            self._edit_message = interaction.edit_original_response
            if not self.practice and not await self.casino.still_serving(self.guild_id, self.player.id):
                await self._close("Ngươi không còn là tù nhân. Ván này bỏ.")
                return
            try:
                self._play(action, key)
            except ValueError as error:
                # Bấm nhầm nút cũ; vẽ lại bàn cho đúng.
                logger.info("Nước đi không hợp lệ ở bàn của %s: %s", self.player.id, error)
            await self._show()
            while self.game.winner is None and self.game.turn == DEALER:
                await asyncio.sleep(DEALER_PAUSE_SECONDS)
                self.game.dealer_move()
                await self._show()
            if self.game.winner is not None:
                await self._finish(self.game.winner == PLAYER)
        finally:
            self.busy = False

    def _play(self, action: str, key: str) -> None:
        game = self.game
        self.stealing = action == "use" and key == "adrenaline" and "adrenaline" in game.usable(PLAYER)
        if self.stealing or action == "cancel":
            return
        if action == "use":
            game.use(PLAYER, key)
        elif action == "steal":
            game.steal(PLAYER, key)
        else:
            game.shoot(PLAYER, DEALER if action == "dealer" else PLAYER)

    async def _show(self) -> None:
        if self.game.winner is None:
            self.render()
            await self._edit(self)

    async def _edit(self, view: discord.ui.LayoutView) -> None:
        try:
            await (self._edit_message or self.message.edit)(view=view)
            self.stuck = False
        except discord.HTTPException as error:
            self.stuck = True
            logger.warning("Không cập nhật được bàn của %s: %s", self.player.id, error)

    async def on_timeout(self) -> None:
        if self.closed:
            return
        if self.stuck or self.busy:
            await self._close("Bàn bị kẹt. Ván này không tính.")
            return
        self.busy = True
        self.game.log = [*self.game.log, "⏳ Ngươi bỏ bàn. Tính là thua."]
        await self._finish(False)

    async def _finish(self, won: bool) -> None:
        if self.practice:
            result = "Ngươi thắng. Chơi thử nên không có gì để nhận." if won else (
                "Ngươi thua. Chơi thử nên không cộng án."
            )
        else:
            result = await self.casino.settle(self.guild_id, self.player.id, won)
        await self._close(result, won)

    async def _close(self, result: str, won: bool | None = None) -> None:
        self.closed = True
        self.casino.leave(self.guild_id, self.player.id)
        self.stop()
        title = {True: "thắng", False: "thua", None: "dừng"}[won]
        await self._edit(LobbyView(self.casino, (
            f"## {self.title} {self.name}: {title}\n{describe(self.game, self.name)}\n\n"
            + "\n".join(self.game.log) + f"\n\n**{result}**"
        )))
        if self.practice:
            await self.message.delete(delay=PRACTICE_CLEANUP_SECONDS)


class Casino:
    """Nối bàn chơi với án tù. ``get_moderation`` trả về cog Moderation của Peto."""

    def __init__(self, client: discord.Client, get_moderation, channel_id: int):
        self.client, self._get_moderation, self.channel_id = client, get_moderation, channel_id
        self._seated: set[tuple[int, int]] = set()
        self._opened = False

    async def open(self) -> None:
        """Gọi mỗi lần Bigdeck kết nối; chỉ dọn bàn và treo lời mời ở lần đầu."""
        if self._opened:
            return
        self._opened = True
        self.client.add_view(LobbyView(self))
        channel = self.client.get_channel(self.channel_id)
        if channel is None:
            logger.warning("Bigdeck không thấy kênh sòng %s", self.channel_id)
            return
        try:
            invited = False
            async for message in channel.history(limit=LOBBY_SEARCH):
                if message.author.id != self.client.user.id:
                    continue
                parts = list(_walk(message.components))
                ids = {getattr(item, "custom_id", None) or "" for item in parts}
                if any(custom_id.startswith(GAME_PREFIX) for custom_id in ids):
                    # Ván dở từ trước khi khởi động lại: nút đã chết, trả lại lời mời.
                    await message.edit(view=LobbyView(
                        self, "## Bàn đã dọn\nVán này bị ngắt giữa chừng nên không tính.\n" + STAKES
                    ))
                elif any(str(getattr(item, "content", "")).startswith(LOBBY_TITLE) for item in parts):
                    await message.edit(view=LobbyView(self))  # Luật có thể vừa đổi.
                    invited = True
            if not invited:
                await channel.send(view=LobbyView(self))
        except discord.HTTPException as error:
            logger.warning("Không mở được sòng %s: %s", self.channel_id, error)

    async def start(self, interaction: discord.Interaction) -> None:
        guild_id, player = interaction.guild_id, interaction.user
        moderation = self._get_moderation()
        if interaction.channel_id != self.channel_id or moderation is None:
            await interaction.response.send_message("Bàn đang đóng.", ephemeral=True)
            return
        seat = (guild_id, player.id)
        if seat in self._seated:
            await interaction.response.send_message("Ngươi đang có một ván chưa xong.", ephemeral=True)
            return
        self._seated.add(seat)
        view = None
        try:
            practice = not await moderation.is_serving(guild_id, player.id)
            refusal = None if practice else await moderation.gamble_refusal(guild_id, player.id)
            if refusal:
                await interaction.response.send_message(refusal, ephemeral=True)
                return
            await interaction.response.defer()
            table = GameView(self, player, guild_id, practice=practice)
            table.message = await interaction.channel.send(view=table)
            view = table
        except discord.HTTPException as error:
            logger.warning("Không mở được bàn cho %s: %s", player.id, error)
        finally:
            if view is None:
                self.leave(*seat)

    def leave(self, guild_id: int, user_id: int) -> None:
        self._seated.discard((guild_id, user_id))

    async def still_serving(self, guild_id: int, user_id: int) -> bool:
        moderation = self._get_moderation()
        return moderation is not None and await moderation.is_serving(guild_id, user_id)

    async def settle(self, guild_id: int, user_id: int, won: bool) -> str:
        moderation = self._get_moderation()
        try:
            release_at = await moderation.settle_gamble(guild_id, user_id, won)
        except Exception:
            logger.exception("Không chốt được ván của %s (thắng=%s)", user_id, won)
            return "Có lỗi khi tính án. Gọi mod giúp ngươi."
        if release_at is None:
            return "Ngươi không còn là tù nhân. Ván này bỏ."
        if won:
            return "Ngươi thắng. Cửa mở rồi, đi đi."
        added = rules.format_duration(rules.GAMBLE_PENALTY_SECONDS)
        return f"Ván kết thúc. Cộng {added}. Ra tù <t:{release_at}:R>."


def _walk(components):
    for item in components:
        yield item
        yield from _walk(getattr(item, "children", ()))


def casino_facts(texts: list[str]) -> str:
    """Luật bàn cho Bigdeck lúc tán gẫu, chỉ thêm khi có người nhắc tới sòng."""
    words = " ".join(texts[-3:]).casefold()
    if not any(word in words for word in ("buckshot", "cò quay", "sòng", "roulette", "nhà cái")):
        return ""
    return (
        "Trò Buckshot Roulette ở kênh sòng: mày làm nhà cái, người ta qua đó bấm nút \"Ngồi vào bàn\". "
        f"Mày không mở ván hay đổi án từ kênh này được.\n{RULES}\n{ITEM_RULES}\n{STAKES}"
    )
