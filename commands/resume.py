import discord
from discord import app_commands
from discord.ext import commands

from music.lofi import user_voice

class Resume(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="resume",
        description="⏸️ Resume The Music"
    )
    async def resume(self, interaction: discord.Interaction):
        vc = user_voice(interaction.guild)

        if vc and vc.is_paused():
            vc.resume()

            embed = discord.Embed(
                description="⏸️ **Music Resumed**"
            )

            await interaction.response.send_message(embed=embed)

        else:
            embed = discord.Embed(
                description="❌ **Music Is Not Paused**"
            )

            await interaction.response.send_message(
                embed=embed,
                ephemeral=True
            )

async def setup(bot):
    await bot.add_cog(Resume(bot))
