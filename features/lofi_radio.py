"""Giữ kênh lofi 24/7 chạy; phần phát và nhường chỗ nằm trong music/lofi.py."""

import asyncio
import logging
import os

from discord.ext import commands

from music.lofi import LofiStation, set_station


logger = logging.getLogger(__name__)

TICK_SECONDS = 5


class LofiRadio(commands.Cog):
    def __init__(self, bot, station: LofiStation):
        self.bot = bot
        self.station = station
        self._task: asyncio.Task | None = None

    async def cog_load(self):
        set_station(self.station)
        self._task = asyncio.create_task(self._run())

    async def cog_unload(self):
        if self._task:
            self._task.cancel()
        set_station(None)
        await self.station.close()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, _before, _after):
        if member.guild.id == self.station.guild_id:
            self.station.wake.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.station.tick()
            except Exception:
                logger.exception("Kênh lofi gặp lỗi")
                await asyncio.sleep(TICK_SECONDS)
            try:
                await asyncio.wait_for(self.station.wake.wait(), timeout=TICK_SECONDS)
            except asyncio.TimeoutError:
                pass
            self.station.wake.clear()


async def setup(bot: commands.Bot) -> None:
    channel_id = os.getenv("LOFI_VOICE_CHANNEL_ID", "").strip()
    if not channel_id.isdigit():
        return
    folder = os.getenv("LOFI_LIBRARY_DIR", "").strip() or "lofi_music"
    await bot.add_cog(LofiRadio(bot, LofiStation(bot, int(channel_id), folder)))
