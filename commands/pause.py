# commands/pause.py
import discord
from discord.ext import commands
from discord import app_commands

from music.lofi import user_voice

class Pause(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="pause", description="Pause The Music")
    async def pause(self, interaction: discord.Interaction):
        vc = user_voice(interaction.guild)

        if vc and vc.is_playing():
            vc.pause()

            embed = discord.Embed(
                description="⏯️ **Music Paused**",
            )
            embed.set_footer(text="User /resume to resume the music")

            await interaction.response.send_message(embed=embed)

        else:
            embed = discord.Embed(
                description="**Không có nhạc nào được phát**",
            )

            await interaction.response.send_message(
                embed=embed,
            )

async def setup(bot):
    await bot.add_cog(Pause(bot))
