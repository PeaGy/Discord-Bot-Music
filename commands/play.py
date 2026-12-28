import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from music.lofi import claim_voice, user_voice
from music.player import duplicate_track_location, play_next, preload_track, start_idle_timer
from music.resolver import resolve_song
from music.state import get_guild_state
from music.timing import phase_timer
from ytdlp_support import is_youtube_proxy_offline

logger = logging.getLogger(__name__)


def format_duration(seconds):
    minutes, seconds = divmod(int(seconds or 0), 60)
    return f"{minutes}:{seconds:02d}"


def _enqueue_track(queue, song, requester, vc, *, front):
    item = {**song, "requester": requester}
    if front:
        queue.appendleft(item)
    else:
        queue.append(item)
    if queue[0] is item and (vc.is_playing() or vc.is_paused()):
        asyncio.create_task(preload_track(item, delay=3.0, queue=queue))


class DuplicateConfirmView(discord.ui.View):
    def __init__(self, bot, owner_id, guild, channel, vc, song, requester, front):
        super().__init__(timeout=30)
        self.bot, self.owner_id, self.guild, self.channel = bot, owner_id, guild, channel
        self.vc, self.song, self.requester, self.front = vc, song, requester, front

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ Đây không phải xác nhận của bạn.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Vẫn thêm", emoji="➕", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, _button):
        queue = get_guild_state(self.guild).queue
        _enqueue_track(queue, self.song, self.requester, self.vc, front=self.front)
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content=f"✅ Đã thêm **{self.song['title']}** lần nữa.", view=self)
        if not self.vc.is_playing() and not self.vc.is_paused():
            await play_next(self.bot, self.vc, self.channel)

    @discord.ui.button(label="Hủy", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, _button):
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content="Đã hủy, hàng đợi không thay đổi.", view=self)


class Play(commands.Cog):
    def __init__(self, bot): self.bot = bot

    async def _lookup_song(self, query, guild_id):
        with phase_timer(logger, "metadata-wait", guild_id=guild_id):
            song = await asyncio.to_thread(resolve_song, query)
            if not song:
                raise ValueError("metadata unavailable")
            return song

    async def _send_queue_ui(self, interaction, embed, guild_id):
        with phase_timer(logger, "queue-ui", guild_id=guild_id):
            await interaction.followup.send(embed=embed)

    async def _play(self, interaction, query, *, front):
        guild_id = getattr(interaction.guild, "id", None)
        user_channel = interaction.user.voice.channel if interaction.user.voice else None
        vc = user_voice(interaction.guild)
        # Tìm bài ngay, không đợi Discord nhận phản hồi (thường hơn nửa giây).
        metadata = None
        if user_channel and not (vc and vc.channel != user_channel):
            metadata = asyncio.create_task(self._lookup_song(query, guild_id))
        try:
            with phase_timer(logger, "interaction-defer", guild_id=guild_id):
                await interaction.response.defer(thinking=True)
        except BaseException:
            if metadata:
                metadata.cancel()
                await asyncio.gather(metadata, return_exceptions=True)
            raise
        if not user_channel:
            return await interaction.followup.send("❌ Bạn cần vào voice channel trước.", ephemeral=True)
        if metadata is None:
            return await interaction.followup.send(f"❌ Bot đang ở **{vc.channel.name}**.", ephemeral=True)
        vc = await claim_voice(interaction.guild)
        if not vc:
            try:
                with phase_timer(logger, "voice-connect", guild_id=guild_id):
                    vc = await user_channel.connect(self_deaf=True)
            except Exception as error:
                logger.warning("Không kết nối được voice: %s", error)
                return await interaction.followup.send("❌ Không thể kết nối voice lúc này.", ephemeral=True)
            finally:
                if not vc:
                    metadata.cancel()
                    await asyncio.gather(metadata, return_exceptions=True)
        try:
            song = await metadata
        except Exception as error:
            logger.warning("Không lấy được metadata /play (guild=%s): %s", interaction.guild.id, error)
            if not vc.is_playing() and not vc.is_paused(): await start_idle_timer(vc, channel=interaction.channel)
            text = (
                "❌ Peto chưa vào được YouTube lúc này. Bạn gõ tên bài thay cho link để "
                "Peto tìm trên SoundCloud nhé."
                if is_youtube_proxy_offline(error)
                else "❌ Không lấy được thông tin bài hát."
            )
            return await interaction.followup.send(text, ephemeral=True)

        state = get_guild_state(interaction.guild); queue = state.queue
        location = duplicate_track_location(state, vc, song)
        if location:
            view = DuplicateConfirmView(self.bot, interaction.user.id, interaction.guild, interaction.channel, vc, song, interaction.user, front)
            with phase_timer(logger, "duplicate-ui", guild_id=guild_id):
                return await interaction.followup.send(f"⚠️ **{song['title']}** {location}. Vẫn thêm lần nữa?", view=view, ephemeral=True)

        _enqueue_track(queue, song, interaction.user, vc, front=front)
        embed = discord.Embed(description=f"**{song['title']}** `[{format_duration(song['duration'])}]`")
        embed.set_author(name=f"Đã thêm vào hàng đợi (#{1 if front else len(queue)})", icon_url=interaction.user.display_avatar.url)
        if song.get("thumbnail"): embed.set_thumbnail(url=song["thumbnail"])
        # Tin này thế chỗ dòng "đang suy nghĩ" nên vẫn nằm trên panel nhạc.
        queue_ui = asyncio.create_task(self._send_queue_ui(interaction, embed, guild_id))
        try:
            if not vc.is_playing() and not vc.is_paused(): await play_next(self.bot, vc, interaction.channel)
        finally:
            await queue_ui

    @app_commands.command(name="play", description="Phát nhạc hoặc thêm vào cuối hàng đợi")
    async def play(self, interaction: discord.Interaction, query: str): await self._play(interaction, query, front=False)

    @app_commands.command(name="playnext", description="Thêm bài vào đầu hàng đợi")
    async def playnext(self, interaction: discord.Interaction, query: str): await self._play(interaction, query, front=True)


async def setup(bot): await bot.add_cog(Play(bot))
