"""Chạy Bigdeck (jail_bot.py) cạnh Peto; Bigdeck hỏng thì Peto vẫn hoạt động bình thường."""

import asyncio
import logging
import os

import discord
from discord.ext import commands

from buckshot_table import Casino
from jail_bot import NAME, JailBot
from moderation import casino_channel_id


logger = logging.getLogger(__name__)


class JailCompanion(commands.Cog):
    def __init__(self, bot, token: str, api_key: str):
        self.bot = bot
        self._token = token
        self.client = JailBot(api_key, self._store)
        if channel_id := casino_channel_id():
            self.client.casino = Casino(
                self.client, lambda: self.bot.get_cog("Moderation"), channel_id
            )
        self._task: asyncio.Task | None = None
        self._students_task: asyncio.Task | None = None

    def _store(self):
        moderation = self.bot.get_cog("Moderation")
        return moderation.store if moderation else None

    async def cog_load(self):
        self._task = asyncio.create_task(self._run())
        self._students_task = asyncio.create_task(self.client.students.keep_fresh())

    async def cog_unload(self):
        await self.client.close()
        for task in (self._task, self._students_task):
            if task:
                task.cancel()

    @commands.Cog.listener()
    async def on_member_jailed(self, member: discord.Member):
        """Sự kiện riêng của Peto, phát từ commands/moderation.py khi có người mới vào tù."""
        try:
            await self.client.greet(member.guild.id, member)
        except Exception:
            logger.exception("%s chào người mới bị lỗi", NAME)

    async def _run(self):
        try:
            await self.client.start(self._token)
        except discord.LoginFailure:
            logger.error("%s không đăng nhập được: JAIL_BOT_TOKEN sai hoặc đã bị đổi", NAME)
        except discord.PrivilegedIntentsRequired:
            logger.error("%s cần bật Message Content Intent trong Discord Developer Portal", NAME)
        except Exception:
            logger.exception("%s dừng vì lỗi", NAME)
        finally:
            if not self.client.is_closed():
                await self.client.close()


async def setup(bot: commands.Bot) -> None:
    token = os.getenv("JAIL_BOT_TOKEN", "").strip()
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if token and api_key:
        await bot.add_cog(JailCompanion(bot, token, api_key))
