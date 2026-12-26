"""Context menu AI ngay trong Discord."""

import discord
from discord import app_commands
from discord.ext import commands


class AskPetoModal(discord.ui.Modal, title="Hỏi Peto về tin nhắn này"):
    request = discord.ui.TextInput(
        label="Bạn muốn Peto làm gì?",
        placeholder="Ví dụ: giải thích, dịch, tóm tắt hoặc viết câu trả lời…",
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    def __init__(self, bot: commands.Bot, target: discord.Message):
        super().__init__()
        self.bot = bot
        self.target = target

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        cog = self.bot.get_cog("GrokChat")
        if cog is None:
            return await interaction.followup.send("❌ Peto AI chưa sẵn sàng.", ephemeral=True)
        answer = await cog.answer_context_message(
            interaction,
            self.target,
            str(self.request.value),
        )
        await interaction.followup.send(
            answer[:2000] or "Peto chưa tạo được câu trả lời.",
            ephemeral=True,
            suppress_embeds=True,
        )


class AIActions(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.ask_menu = app_commands.ContextMenu(name="Hỏi Peto", callback=self.ask_peto)
        self.bot.tree.add_command(self.ask_menu)

    def cog_unload(self):
        self.bot.tree.remove_command(self.ask_menu.name, type=self.ask_menu.type)

    async def ask_peto(self, interaction: discord.Interaction, message: discord.Message):
        # Global sync cannot hide Apps → Hỏi Peto per guild cleanly; deny early
        # when Chat AI (response_mode) is off so the modal never opens.
        if interaction.guild_id is not None:
            cog = self.bot.get_cog("GrokChat")
            ai_settings = getattr(cog, "ai_settings", None) if cog is not None else None
            if ai_settings is not None:
                policy = await ai_settings.ensure(int(interaction.guild_id))
                if getattr(policy, "response_mode", None) == "off":
                    return await interaction.response.send_message(
                        "❌ **Chat AI** đang tắt trong server này. "
                        "Quản trị viên bật lại bằng `/settings ai`.",
                        ephemeral=True,
                    )
        await interaction.response.send_modal(AskPetoModal(self.bot, message))


async def setup(bot: commands.Bot):
    await bot.add_cog(AIActions(bot))
