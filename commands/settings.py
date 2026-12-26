"""Per-server notification settings controlled through Discord components."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from commands.moderation import missing_permissions
from features.coupon_codes import GAMES as COUPON_GAMES
from guild_ai_settings import (
    AI_CAPABILITIES,
    GLOBAL_MAX_CONCURRENT,
    GLOBAL_MAX_VIDEO_SECONDS,
    ROLE_CAPABILITIES,
    GuildAIPolicy,
    GuildAISettingsStore,
)
from guild_feature_toggles import (
    ART_CATEGORY,
    MEDIA_CATEGORY,
    MEDIA_EMBEDS_CATEGORY,
    GuildFeatureToggle,
    GuildFeatureToggleStore,
)
from guild_settings import GuildNotification, GuildSettingsStore
from moderation import ModerationSettings, ModerationStore


logger = logging.getLogger(__name__)

FEATURE_LABELS = {
    "coupon": "Coupon Code",
}
TARGET_LABELS = {
    "coupon": {slug: game.name for slug, game in COUPON_GAMES.items()},
}

AI_CAPABILITY_LABELS = {
    "memory": "Trí nhớ cá nhân",
    "web": "Web và đọc liên kết",
    "image_read": "Đọc ảnh",
    "image_generation": "Tạo và sửa ảnh AI",
    "video": "Đọc video ngắn",
    "danbooru": "Tìm ảnh Danbooru",
    "music": "Điều khiển nhạc bằng lời nói",
}
AI_ROLE_LABELS = {
    "chat": "Chat AI nói chung",
    "web": "Web",
    "image": "Đọc/tạo ảnh",
    "video": "Video",
    "music": "Điều khiển nhạc",
}

# Hub categories for /settings features. Music has no kill-switch row.
HUB_CATEGORY_ORDER = (
    "chat_ai",
    "media",
    "art",
    "moderation",
    "notifications",
)
HUB_CATEGORY_LABELS = {
    "chat_ai": "Chat AI",
    "media": "Media",
    "art": "Art",
    "moderation": "Moderation",
    "notifications": "Notifications",
}


def _status_dot(enabled: bool) -> str:
    return "🟢 Đang bật" if enabled else "🔴 Đang tắt"


def _iter_notification_targets() -> list[tuple[str, str, str]]:
    """Return (feature, target, label) rows for every notification destination."""
    rows: list[tuple[str, str, str]] = []
    for feature, targets in TARGET_LABELS.items():
        feature_label = FEATURE_LABELS[feature]
        for target, target_label in targets.items():
            rows.append((feature, target, f"{feature_label}: {target_label}"))
    return rows


def can_manage_guild(interaction: discord.Interaction) -> bool:
    permissions = getattr(interaction.user, "guild_permissions", None)
    return bool(permissions and (permissions.manage_guild or permissions.administrator))


class SettingsChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, panel: "NotificationSettingsView"):
        self.panel = panel
        super().__init__(
            placeholder="Chọn kênh nhận thông báo",
            channel_types=[
                discord.ChannelType.text,
                discord.ChannelType.news,
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = self.values[0]
        await self.panel.store.set_channel(
            self.panel.guild_id,
            self.panel.feature,
            self.panel.target,
            int(channel.id),
            interaction.user.id,
        )
        await self.panel.refresh(interaction)


class SettingsRoleSelect(discord.ui.RoleSelect):
    def __init__(self, panel: "NotificationSettingsView"):
        self.panel = panel
        super().__init__(
            placeholder="Chọn role được ping",
            min_values=1,
            max_values=1,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        role = self.values[0]
        if int(role.id) == self.panel.guild_id:
            return await interaction.response.send_message(
                "❌ Không thể dùng `@everyone` làm role thông báo.", ephemeral=True
            )
        await self.panel.store.set_role(
            self.panel.guild_id,
            self.panel.feature,
            self.panel.target,
            int(role.id),
            interaction.user.id,
        )
        await self.panel.refresh(interaction)


class NotificationSettingsView(discord.ui.View):
    def __init__(
        self,
        cog: "Settings",
        guild_id: int,
        user_id: int,
        feature: str,
        target: str,
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.store = cog.store
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.feature = feature
        self.target = target
        self.add_item(SettingsChannelSelect(self))
        self.add_item(SettingsRoleSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings notifications` của riêng bạn.",
                ephemeral=True,
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        setting = await self.store.get(self.guild_id, self.feature, self.target)
        enabled = bool(setting and setting.enabled)
        self.toggle.label = "Tắt thông báo" if enabled else "Bật thông báo"
        self.toggle.style = (
            discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success
        )
        channel = f"<#{setting.channel_id}>" if setting and setting.channel_id else "Chưa chọn"
        role = f"<@&{setting.role_id}>" if setting and setting.role_id else "Không ping"
        embed = discord.Embed(
            title="⚙️ Cấu hình thông báo Peto",
            description=(
                f"**Tính năng:** {FEATURE_LABELS[self.feature]}\n"
                f"**Nội dung:** {TARGET_LABELS[self.feature][self.target]}\n\n"
                f"**Trạng thái:** {'🟢 Đang bật' if enabled else '⚫ Đang tắt'}\n"
                f"**Kênh:** {channel}\n"
                f"**Role ping:** {role}"
            ),
            color=0x57F287 if enabled else 0x5865F2,
        )
        embed.set_footer(
            text="Chỉ người có quyền Manage Server hoặc chủ bot mới thay đổi được."
        )
        return embed

    async def refresh(self, interaction: discord.Interaction) -> None:
        setting = await self.store.get(self.guild_id, self.feature, self.target)
        self.toggle.label = "Tắt thông báo" if setting and setting.enabled else "Bật thông báo"
        self.toggle.style = (
            discord.ButtonStyle.danger
            if setting and setting.enabled
            else discord.ButtonStyle.success
        )
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Bật thông báo", emoji="🔔", style=discord.ButtonStyle.success, row=2)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        current = await self.store.get(self.guild_id, self.feature, self.target)
        try:
            await self.store.set_enabled(
                self.guild_id,
                self.feature,
                self.target,
                not bool(current and current.enabled),
                interaction.user.id,
            )
        except ValueError as error:
            return await interaction.response.send_message(f"❌ {error}", ephemeral=True)
        await self.refresh(interaction)

    @discord.ui.button(label="Gửi thử", emoji="🧪", style=discord.ButtonStyle.primary, row=2)
    async def test(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        setting = await self.store.get(self.guild_id, self.feature, self.target)
        if setting is None or setting.channel_id is None:
            return await interaction.response.send_message(
                "❌ Hãy chọn kênh trước khi gửi thử.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            jump_url = await self.cog.send_feature_test(setting)
        except Exception as error:
            logger.exception(
                "Gửi thử cấu hình %s/%s guild=%s thất bại",
                self.feature,
                self.target,
                self.guild_id,
            )
            return await interaction.followup.send(
                f"❌ Gửi thử thất bại: `{str(error)[:300]}`", ephemeral=True
            )
        await interaction.followup.send(
            f"✅ Đã gửi bản thử: [mở tin nhắn]({jump_url}). Không ping role.",
            ephemeral=True,
        )

    @discord.ui.button(label="Bỏ role", emoji="🔕", style=discord.ButtonStyle.secondary, row=2)
    async def clear_role(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self.store.set_role(
            self.guild_id,
            self.feature,
            self.target,
            None,
            interaction.user.id,
        )
        await self.refresh(interaction)

    @discord.ui.button(label="Xóa cấu hình", emoji="🗑️", style=discord.ButtonStyle.danger, row=3)
    async def clear(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self.store.clear(
            self.guild_id,
            self.feature,
            self.target,
            interaction.user.id,
        )
        await self.refresh(interaction)


class AIResponseModeSelect(discord.ui.Select):
    def __init__(self, panel: "AISettingsView", policy: GuildAIPolicy):
        self.panel = panel
        options = [
            discord.SelectOption(
                label="Bật Chat AI (chỉ mention/reply)",
                value="mention",
                description="Trả lời khi được mention hoặc reply tin của bot.",
                default=policy.response_mode == "mention",
            ),
            discord.SelectOption(
                label="Kênh riêng cho Peto (chat không cần tag)",
                value="channels",
                description="Peto chat tự do trong kênh đã chọn; kênh khác vẫn tag như thường.",
                default=policy.response_mode == "channels",
            ),
            discord.SelectOption(
                label="Tắt Chat AI",
                value="off",
                description="DM và server khác không bị ảnh hưởng.",
                default=policy.response_mode == "off",
            ),
        ]
        super().__init__(placeholder="Chat AI — chế độ phản hồi", options=options, row=0)

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.panel.store.update(
            self.panel.guild_id,
            interaction.user.id,
            response_mode=self.values[0],
        )
        await self.panel.replace(interaction)


class AIChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, panel: "AISettingsView"):
        self.panel = panel
        super().__init__(
            placeholder=(
                "Chọn kênh riêng cho Peto"
                if panel.policy.response_mode == "channels"
                else "Chỉ cho dùng AI trong các kênh này (tối đa 10)"
            ),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=10,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.panel.store.set_channels(
            self.panel.guild_id, [int(channel.id) for channel in self.values]
        )
        await self.panel.replace(interaction)


class AIRoleSelect(discord.ui.RoleSelect):
    def __init__(self, panel: "AISettingsView"):
        self.panel = panel
        super().__init__(
            placeholder=f"Role được dùng: {AI_ROLE_LABELS[panel.role_capability]}",
            min_values=1,
            max_values=10,
            row=2,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        role_ids = [int(role.id) for role in self.values]
        if self.panel.guild_id in role_ids:
            return await interaction.response.send_message(
                "❌ Không cần chọn `@everyone`; hãy bấm **Bỏ giới hạn role**.",
                ephemeral=True,
            )
        await self.panel.store.set_roles(
            self.panel.guild_id, self.panel.role_capability, role_ids
        )
        await self.panel.replace(interaction)


class AICapabilitySelect(discord.ui.Select):
    def __init__(self, panel: "AISettingsView", policy: GuildAIPolicy):
        self.panel = panel
        options = [
            discord.SelectOption(
                label=AI_CAPABILITY_LABELS[name],
                value=name,
                default=policy.capability_enabled(name),
            )
            for name in AI_CAPABILITIES
        ]
        super().__init__(
            placeholder="Bật/tắt khả năng AI",
            options=options,
            min_values=0,
            max_values=len(options),
            row=3,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        enabled = set(self.values)
        await self.panel.store.update(
            self.panel.guild_id,
            interaction.user.id,
            **{f"{name}_enabled": name in enabled for name in AI_CAPABILITIES},
        )
        await self.panel.replace(interaction)


class AILimitsModal(discord.ui.Modal, title="Giới hạn AI của server"):
    cooldown = discord.ui.TextInput(
        label="Cooldown mỗi người (0-300 giây)",
        max_length=3,
    )
    concurrent = discord.ui.TextInput(
        label=f"Số câu chạy cùng lúc (1-{GLOBAL_MAX_CONCURRENT})",
        max_length=2,
    )
    heavy_cooldown = discord.ui.TextInput(
        label="Cooldown tác vụ nặng (0-900 giây)",
        max_length=3,
    )
    video_seconds = discord.ui.TextInput(
        label=f"Video tối đa (5-{GLOBAL_MAX_VIDEO_SECONDS} giây)",
        max_length=4,
    )

    def __init__(self, panel: "AISettingsView", policy: GuildAIPolicy):
        super().__init__()
        self.panel = panel
        self.cooldown.default = str(policy.cooldown_seconds)
        self.concurrent.default = str(policy.max_concurrent)
        self.heavy_cooldown.default = str(policy.heavy_cooldown_seconds)
        self.video_seconds.default = str(policy.max_video_seconds)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            values = {
                "cooldown_seconds": int(self.cooldown.value),
                "max_concurrent": int(self.concurrent.value),
                "heavy_cooldown_seconds": int(self.heavy_cooldown.value),
                "max_video_seconds": int(self.video_seconds.value),
            }
        except ValueError:
            return await interaction.response.send_message(
                "❌ Các giới hạn phải là số nguyên.", ephemeral=True
            )
        await self.panel.store.update(
            self.panel.guild_id, interaction.user.id, **values
        )
        await self.panel.replace(interaction)


class AISettingsView(discord.ui.View):
    def __init__(
        self,
        cog: "Settings",
        guild_id: int,
        user_id: int,
        role_capability: str,
        policy: GuildAIPolicy,
        channels: set[int],
        roles: set[int],
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.store = cog.ai_store
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.role_capability = role_capability
        self.policy = policy
        self.channels = channels
        self.roles = roles
        self.add_item(AIResponseModeSelect(self, policy))
        self.add_item(AIChannelSelect(self))
        self.add_item(AIRoleSelect(self))
        self.add_item(AICapabilitySelect(self, policy))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings ai` của riêng bạn.", ephemeral=True
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        chat_ai_on = self.policy.response_mode != "off"
        mode_labels = {
            "mention": "🟢 Đang bật — chỉ mention/reply",
            "channels": "🟢 Đang bật — có kênh riêng, kênh khác thì tag/reply",
            "off": "🔴 Đang tắt",
        }
        channel_list = ", ".join(f"<#{channel_id}>" for channel_id in sorted(self.channels))
        if self.policy.response_mode == "channels":
            channel_label = "Kênh riêng của Peto"
            channel_text = channel_list or "⚠️ Chưa chọn, hãy chọn kênh ở ô bên dưới"
        else:
            channel_label = "Kênh AI"
            channel_text = (
                f"Chỉ trong {channel_list}, kênh khác bị chặn" if channel_list else "Mọi kênh"
            )
        role_text = (
            ", ".join(f"<@&{role_id}>" for role_id in sorted(self.roles))
            if self.roles
            else "Không giới hạn role"
        )
        enabled = [
            AI_CAPABILITY_LABELS[name]
            for name in AI_CAPABILITIES
            if self.policy.capability_enabled(name)
        ]
        disabled = [
            AI_CAPABILITY_LABELS[name]
            for name in AI_CAPABILITIES
            if not self.policy.capability_enabled(name)
        ]
        embed = discord.Embed(
            title="🤖 Cấu hình Chat AI của Peto",
            description=(
                f"**Chat AI:** {mode_labels[self.policy.response_mode]}\n"
                f"**{channel_label}:** {channel_text}\n"
                f"**Role cho {AI_ROLE_LABELS[self.role_capability]}:** {role_text}\n\n"
                f"**Đang bật:** {', '.join(enabled) or 'Không có'}\n"
                f"**Đang tắt:** {', '.join(disabled) or 'Không có'}\n\n"
                f"**Chống spam:** {self.policy.cooldown_seconds}s/người · "
                f"{self.policy.heavy_cooldown_seconds}s/tác vụ nặng · "
                f"{self.policy.max_concurrent} câu cùng lúc/server · "
                f"video tối đa {self.policy.max_video_seconds}s\n\n"
                "Server mới mời Peto mặc định **tắt Chat AI**. "
                "Lệnh `/art*` (Danbooru) dùng công tắc riêng `/settings art`; "
                "nhạc luôn sẵn sàng."
            ),
            color=0x57F287 if chat_ai_on else 0xED4245,
        )
        embed.set_footer(
            text="Chọn capability của role ngay trong tham số lệnh /settings ai."
        )
        return embed

    async def replace(self, interaction: discord.Interaction) -> None:
        view = await self.cog.create_ai_view(
            self.guild_id, self.user_id, self.role_capability
        )
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(
        label="Bật Chat AI",
        emoji="🟢",
        style=discord.ButtonStyle.success,
        row=4,
    )
    async def enable_chat_ai(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        # Đang bật sẵn thì giữ nguyên, kẻo kênh riêng thành danh sách giới hạn.
        current = await self.store.ensure(self.guild_id)
        if current.response_mode == "off":
            await self.store.update(
                self.guild_id, interaction.user.id, response_mode="mention"
            )
        await self.replace(interaction)

    @discord.ui.button(
        label="Tắt Chat AI",
        emoji="🔴",
        style=discord.ButtonStyle.danger,
        row=4,
    )
    async def disable_chat_ai(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.update(
            self.guild_id, interaction.user.id, response_mode="off"
        )
        await self.replace(interaction)

    @discord.ui.button(label="Giới hạn", emoji="⏱️", style=discord.ButtonStyle.primary, row=4)
    async def limits(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await interaction.response.send_modal(AILimitsModal(self, self.policy))

    @discord.ui.button(label="Bỏ chọn kênh", emoji="🧹", style=discord.ButtonStyle.secondary, row=4)
    async def clear_channels(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self.store.set_channels(self.guild_id, [])
        await self.replace(interaction)

    @discord.ui.button(label="Bỏ giới hạn role", emoji="👥", style=discord.ButtonStyle.secondary, row=4)
    async def clear_roles(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self.store.set_roles(self.guild_id, self.role_capability, [])
        await self.replace(interaction)


class ArtSettingsView(discord.ui.View):
    """Guild toggle for Danbooru slash (`/art*`); independent from Chat AI."""

    def __init__(
        self,
        cog: "Settings",
        guild_id: int,
        user_id: int,
        toggle: GuildFeatureToggle,
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.store = cog.feature_store
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.toggle = toggle
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        enabled = bool(self.toggle.enabled)
        self.enable_art.disabled = enabled
        self.disable_art.disabled = not enabled
        self.enable_art.style = (
            discord.ButtonStyle.secondary if enabled else discord.ButtonStyle.success
        )
        self.disable_art.style = (
            discord.ButtonStyle.danger if enabled else discord.ButtonStyle.secondary
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings art` của riêng bạn.", ephemeral=True
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        enabled = bool(self.toggle.enabled)
        status = "🟢 Đang bật" if enabled else "🔴 Đang tắt"
        embed = discord.Embed(
            title="🎨 Cấu hình Danbooru (Art)",
            description=(
                f"**Danbooru `/art*`:** {status}\n\n"
                "Gồm `/art`, `/wallpaper`, `/artinfo`, `/artecchi`, `/artnsfw`.\n"
                "Công tắc này **không** tắt Chat AI hay tìm ảnh Danbooru "
                "trong hội thoại AI (xem `/settings ai`).\n"
                "Nhạc và Media (`/settings media`) là công tắc riêng.\n\n"
                "Server mới mời Peto mặc định **bật** Danbooru. "
                "Server đã có bot giữ nguyên hành vi cũ cho đến khi bạn đổi ở đây."
            ),
            color=0x57F287 if enabled else 0xED4245,
        )
        embed.set_footer(
            text="Chỉ người có quyền Manage Server hoặc chủ bot mới thay đổi được."
        )
        return embed

    async def replace(self, interaction: discord.Interaction) -> None:
        view = await self.cog.create_art_view(self.guild_id, self.user_id)
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(
        label="Bật Danbooru",
        emoji="🟢",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def enable_art(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, ART_CATEGORY, True, interaction.user.id
        )
        await self.replace(interaction)

    @discord.ui.button(
        label="Tắt Danbooru",
        emoji="🔴",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def disable_art(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, ART_CATEGORY, False, interaction.user.id
        )
        await self.replace(interaction)


class MediaSettingsView(discord.ui.View):
    """Guild toggles for /download and social embeds (independent of Chat AI / Art)."""

    def __init__(
        self,
        cog: "Settings",
        guild_id: int,
        user_id: int,
        download_toggle: GuildFeatureToggle,
        embeds_toggle: GuildFeatureToggle,
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.store = cog.feature_store
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.download_toggle = download_toggle
        self.embeds_toggle = embeds_toggle
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        download_on = bool(self.download_toggle.enabled)
        embeds_on = bool(self.embeds_toggle.enabled)
        self.enable_download.disabled = download_on
        self.disable_download.disabled = not download_on
        self.enable_download.style = (
            discord.ButtonStyle.secondary if download_on else discord.ButtonStyle.success
        )
        self.disable_download.style = (
            discord.ButtonStyle.danger if download_on else discord.ButtonStyle.secondary
        )
        self.enable_embeds.disabled = embeds_on
        self.disable_embeds.disabled = not embeds_on
        self.enable_embeds.style = (
            discord.ButtonStyle.secondary if embeds_on else discord.ButtonStyle.success
        )
        self.disable_embeds.style = (
            discord.ButtonStyle.danger if embeds_on else discord.ButtonStyle.secondary
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings media` của riêng bạn.", ephemeral=True
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        download_on = bool(self.download_toggle.enabled)
        embeds_on = bool(self.embeds_toggle.enabled)
        download_status = "🟢 Đang bật" if download_on else "🔴 Đang tắt"
        embeds_status = "🟢 Đang bật" if embeds_on else "🔴 Đang tắt"
        both_on = download_on and embeds_on
        embed = discord.Embed(
            title="📥 Cấu hình Media",
            description=(
                f"**`/download`:** {download_status}\n"
                f"**Social embed** (Pixiv / X·Twitter / Instagram): {embeds_status}\n\n"
                "Hai công tắc độc lập — tắt tải file không ảnh hưởng preview link, "
                "và ngược lại.\n"
                "`/saucy` vẫn luôn sẵn sàng.\n"
                "Không liên quan Chat AI (`/settings ai`) hay Danbooru "
                "(`/settings art`). Nhạc không có công tắc tắt.\n\n"
                "Server mới mời Peto mặc định **bật** cả hai. "
                "Server đã có bot giữ nguyên hành vi cũ cho đến khi bạn đổi ở đây."
            ),
            color=0x57F287 if both_on else (0xFEE75C if download_on or embeds_on else 0xED4245),
        )
        embed.set_footer(
            text="Chỉ người có quyền Manage Server hoặc chủ bot mới thay đổi được."
        )
        return embed

    async def replace(self, interaction: discord.Interaction) -> None:
        view = await self.cog.create_media_view(self.guild_id, self.user_id)
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(
        label="Bật /download",
        emoji="🟢",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def enable_download(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, MEDIA_CATEGORY, True, interaction.user.id
        )
        await self.replace(interaction)

    @discord.ui.button(
        label="Tắt /download",
        emoji="🔴",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def disable_download(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, MEDIA_CATEGORY, False, interaction.user.id
        )
        await self.replace(interaction)

    @discord.ui.button(
        label="Bật social embed",
        emoji="🟢",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def enable_embeds(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, MEDIA_EMBEDS_CATEGORY, True, interaction.user.id
        )
        await self.replace(interaction)

    @discord.ui.button(
        label="Tắt social embed",
        emoji="🔴",
        style=discord.ButtonStyle.danger,
        row=1,
    )
    async def disable_embeds(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, MEDIA_EMBEDS_CATEGORY, False, interaction.user.id
        )
        await self.replace(interaction)


class ModerationRoleSelect(discord.ui.RoleSelect):
    def __init__(self, panel: "ModerationSettingsView"):
        self.panel = panel
        super().__init__(
            placeholder="Chọn role mod (bỏ chọn hết để xóa)",
            min_values=0,
            max_values=5,
            default_values=[
                discord.SelectDefaultValue(
                    id=role_id, type=discord.SelectDefaultValueType.role
                )
                for role_id in panel.mod_role_ids[:5]
            ],
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        role_ids = [int(role.id) for role in self.values]
        if self.panel.guild_id in role_ids:
            return await interaction.response.send_message(
                "❌ Cho `@everyone` làm mod thì loạn mất. Chọn role khác nha.", ephemeral=True
            )
        await self.panel.store.set_mod_roles(self.panel.guild_id, role_ids)
        await self.panel.replace(interaction)


class ModerationSettingsView(discord.ui.View):
    """Bật/tắt mod vui, chọn role mod và xây nhà tù."""

    def __init__(
        self,
        cog: "Settings",
        guild: discord.Guild,
        user_id: int,
        settings: ModerationSettings,
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.store = cog.moderation_store
        self.guild = guild
        self.guild_id = int(guild.id)
        self.user_id = int(user_id)
        self.settings = settings
        # Role đã xóa mà còn đưa vào menu thì Discord từ chối cả bảng.
        self.mod_role_ids = [
            role_id for role_id in settings.mod_role_ids if guild.get_role(role_id)
        ]
        self.role = guild.get_role(settings.jail_role_id) if settings.jail_role_id else None
        self.channel = (
            guild.get_channel(settings.jail_channel_id) if settings.jail_channel_id else None
        )
        self.add_item(ModerationRoleSelect(self))
        self.toggle.label = "Tắt moderation" if settings.enabled else "Bật moderation"
        self.toggle.style = (
            discord.ButtonStyle.danger if settings.enabled else discord.ButtonStyle.success
        )
        if self.role and self.channel:
            self.build.label = "Kiểm tra lại nhà tù"
            self.build.style = discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings moderation` của riêng bạn.", ephemeral=True
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        if self.role and self.channel:
            jail = f"🟢 {self.channel.mention} · role {self.role.mention}"
        elif self.settings.jail_role_id:
            jail = "🟡 Thiếu role hoặc kênh, bấm **Xây nhà tù** để làm lại"
        else:
            jail = "⚫ Chưa xây"
        mods = " ".join(f"<@&{role_id}>" for role_id in self.mod_role_ids)
        lines = [
            f"**Trạng thái:** {_status_dot(self.settings.enabled)}",
            f"**Nhà tù:** {jail}",
            f"**Role mod:** {mods or 'Chưa chọn'} (ai có quyền Timeout Members cũng dùng được)",
            "",
            "`/warn` phát gậy, đủ 3 gậy vào tù 10 phút · `/jail` bỏ tù · "
            "`/mute` cấm nói · `/hoso` xem lý lịch",
        ]
        missing = missing_permissions(self.guild)
        if missing:
            lines += ["", f"⚠️ Peto đang thiếu quyền: **{', '.join(missing)}**"]
        elif self.role and self.role >= self.guild.me.top_role:
            lines += ["", f"⚠️ Kéo role của Peto lên trên {self.role.mention} thì mới nhốt được."]
        lines += [
            "",
            "-# Discord không cho nhốt hay cấm nói chủ server và người có Administrator. "
            "Muốn bỏ nhà tù thì xóa role và kênh đó đi là xong.",
        ]
        embed = discord.Embed(
            title="⛓️ Moderation cho vui",
            description="\n".join(lines),
            color=0x57F287 if self.settings.enabled else 0xED4245,
        )
        embed.set_footer(
            text="Chỉ người có quyền Manage Server hoặc chủ bot mới thay đổi được."
        )
        return embed

    async def replace(self, interaction: discord.Interaction) -> None:
        view = await self.cog.create_moderation_view(self.guild, self.user_id)
        await interaction.response.edit_message(embed=await view.build_embed(), view=view)

    @discord.ui.button(label="Xây nhà tù", emoji="⛓️", style=discord.ButtonStyle.primary, row=1)
    async def build(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        missing = [name for name in missing_permissions(self.guild) if name != "Timeout Members"]
        if missing:
            return await interaction.response.send_message(
                f"❌ Peto cần thêm quyền **{', '.join(missing)}** để xây nhà tù.", ephemeral=True
            )
        cog = self.cog.bot.get_cog("Moderation")
        if cog is None:
            return await interaction.response.send_message(
                "❌ Moderation chưa sẵn sàng, thử lại sau nha.", ephemeral=True
            )
        # Server nhiều kênh có thể mất cả phút vì Discord giới hạn tốc độ.
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await cog.build_jail(self.guild, interaction.user.id)
        except discord.HTTPException as error:
            logger.warning("Xây nhà tù guild=%s thất bại: %s", self.guild_id, error)
            return await interaction.followup.send(
                f"❌ Discord không cho xây: `{str(error)[:300]}`", ephemeral=True
            )
        view = await self.cog.create_moderation_view(self.guild, self.user_id)
        if interaction.message is not None:
            try:
                await interaction.followup.edit_message(
                    interaction.message.id, embed=await view.build_embed(), view=view
                )
            except discord.HTTPException as error:
                logger.warning("Không cập nhật được bảng moderation: %s", error)
        await interaction.followup.send(
            describe_jail_build(result),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Tắt moderation", emoji="🔁", style=discord.ButtonStyle.danger, row=1)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        del button
        await self.store.set_enabled(
            self.guild_id, not self.settings.enabled, interaction.user.id
        )
        await self.replace(interaction)


def describe_jail_build(result) -> str:
    def names(channels) -> str:
        shown = ", ".join(channel.mention for channel in channels[:15])
        return shown + (f" và {len(channels) - 15} kênh nữa" if len(channels) > 15 else "")

    lines = [
        f"✅ Nhà tù sẵn sàng: {result.channel.mention}, role {result.role.mention}.",
        f"Đã ẩn **{result.locked}** kênh với tù nhân.",
    ]
    if result.failed:
        lines.append(f"⚠️ Không chỉnh được quyền ở: {names(result.failed)}")
    lines.append(
        "Trong nhà tù chỉ tù nhân, role mod và admin chat được; người khác chỉ vào xem. "
        "Tù nhân tag Peto thì mình làm ngơ, gõ lệnh bot cũng không được."
    )
    lines.append(
        "Kênh nào mở riêng cho một role thì lúc bỏ tù Peto khóa thêm cho đúng người đó, ra tù trả lại như cũ."
    )
    return "\n".join(lines)[:2000]


class FeaturesHubSelect(discord.ui.Select):
    """Pick a category to open its specialized panel."""

    def __init__(self, panel: "FeaturesHubView"):
        self.panel = panel
        options = [
            discord.SelectOption(
                label=HUB_CATEGORY_LABELS[key],
                value=key,
                description={
                    "chat_ai": "Mở /settings ai",
                    "media": "Mở /settings media",
                    "art": "Mở /settings art",
                    "moderation": "Mở /settings moderation",
                    "notifications": "Chọn đích thông báo",
                }[key],
            )
            for key in HUB_CATEGORY_ORDER
        ]
        super().__init__(
            placeholder="Mở chi tiết một nhóm tính năng",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.panel.open_category(interaction, self.values[0])


class FeaturesHubView(discord.ui.View):
    """Ephemeral Manage Server dashboard for guild feature categories."""

    def __init__(
        self,
        cog: "Settings",
        guild_id: int,
        user_id: int,
        *,
        status_lines: list[str],
        accent_on: bool,
    ):
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.status_lines = list(status_lines)
        self.accent_on = bool(accent_on)
        self.add_item(FeaturesHubSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings features` của riêng bạn.",
                ephemeral=True,
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🧩 Tổng quan tính năng Peto",
            description=(
                "\n".join(self.status_lines)
                + "\n\n"
                "Chọn một nhóm bên dưới để mở bảng chi tiết.\n"
                "Nhạc luôn sẵn sàng — **không** có công tắc tắt nhạc."
            ),
            color=0x57F287 if self.accent_on else 0x5865F2,
        )
        embed.set_footer(
            text="Chỉ Manage Server / chủ bot. Tin nhắn riêng tư (ephemeral)."
        )
        return embed

    async def open_category(
        self, interaction: discord.Interaction, category: str
    ) -> None:
        if category == "chat_ai":
            view = await self.cog.create_ai_view(self.guild_id, self.user_id, "chat")
            return await interaction.response.edit_message(
                embed=await view.build_embed(), view=view
            )
        if category == "art":
            view = await self.cog.create_art_view(self.guild_id, self.user_id)
            return await interaction.response.edit_message(
                embed=await view.build_embed(), view=view
            )
        if category == "media":
            view = await self.cog.create_media_view(self.guild_id, self.user_id)
            return await interaction.response.edit_message(
                embed=await view.build_embed(), view=view
            )
        if category == "moderation":
            view = await self.cog.create_moderation_view(interaction.guild, self.user_id)
            return await interaction.response.edit_message(
                embed=await view.build_embed(), view=view
            )
        if category == "notifications":
            view = NotificationPickerView(self.cog, self.guild_id, self.user_id)
            return await interaction.response.edit_message(
                embed=await view.build_embed(), view=view
            )
        await interaction.response.send_message(
            "❌ Nhóm tính năng không hợp lệ.", ephemeral=True
        )

    @discord.ui.button(
        label="Làm mới",
        emoji="🔄",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def refresh(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        view = await self.cog.create_features_view(self.guild_id, self.user_id)
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class NotificationTargetSelect(discord.ui.Select):
    def __init__(self, panel: "NotificationPickerView"):
        self.panel = panel
        options = [
            discord.SelectOption(
                label=label[:100],
                value=f"{feature}:{target}",
                description=f"/settings notifications · {feature}"[:100],
            )
            for feature, target, label in _iter_notification_targets()[:25]
        ]
        super().__init__(
            placeholder="Chọn đích thông báo để cấu hình",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        feature, target = self.values[0].split(":", 1)
        view = NotificationSettingsView(
            self.panel.cog,
            self.panel.guild_id,
            self.panel.user_id,
            feature,
            target,
        )
        await interaction.response.edit_message(
            embed=await view.build_embed(), view=view
        )


class NotificationPickerView(discord.ui.View):
    """Bridge from the features hub into an existing notification panel."""

    def __init__(self, cog: "Settings", guild_id: int, user_id: int):
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.add_item(NotificationTargetSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Hãy mở bảng `/settings features` của riêng bạn.",
                ephemeral=True,
            )
            return False
        if interaction.guild_id != self.guild_id or not (
            can_manage_guild(interaction) or await self.cog.bot.is_owner(interaction.user)
        ):
            await interaction.response.send_message(
                "❌ Bạn cần quyền **Manage Server** để thay đổi cấu hình này.",
                ephemeral=True,
            )
            return False
        return True

    async def build_embed(self) -> discord.Embed:
        summary = await self.cog.describe_notifications_status(self.guild_id)
        embed = discord.Embed(
            title="🔔 Thông báo server",
            description=(
                f"{summary}\n\n"
                "Chọn một đích bên dưới để mở bảng "
                "`/settings notifications` tương ứng."
            ),
            color=0x5865F2,
        )
        embed.set_footer(text="Quay lại tổng quan bất cứ lúc nào.")
        return embed

    @discord.ui.button(
        label="← Tổng quan",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def back_to_hub(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        view = await self.cog.create_features_view(self.guild_id, self.user_id)
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class Settings(commands.Cog):
    settings = app_commands.Group(
        name="settings",
        description="Cấu hình Peto riêng cho server này",
        guild_only=True,
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store = GuildSettingsStore()
        self.ai_store = GuildAISettingsStore()
        self.feature_store = GuildFeatureToggleStore()
        self.moderation_store = ModerationStore()
        self._ai_guilds_seeded = False
        self._art_guilds_seeded = False
        self._media_guilds_seeded = False

    async def cog_load(self) -> None:
        await self.store.init()
        await self.ai_store.init()
        await self.feature_store.init()
        await self.moderation_store.init()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        guild_ids = [int(guild.id) for guild in self.bot.guilds]
        if not self._ai_guilds_seeded:
            await self.ai_store.seed_existing_guilds(guild_ids)
            self._ai_guilds_seeded = True
        if not self._art_guilds_seeded:
            await self.feature_store.seed_existing_guilds(guild_ids, ART_CATEGORY)
            self._art_guilds_seeded = True
        if not self._media_guilds_seeded:
            await self.feature_store.seed_existing_guilds(guild_ids, MEDIA_CATEGORY)
            await self.feature_store.seed_existing_guilds(
                guild_ids, MEDIA_EMBEDS_CATEGORY
            )
            self._media_guilds_seeded = True

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        if self._ai_guilds_seeded:
            await self.ai_store.ensure(int(guild.id), legacy=False)
        if self._art_guilds_seeded:
            await self.feature_store.ensure(
                int(guild.id), ART_CATEGORY, legacy=False
            )
        if self._media_guilds_seeded:
            await self.feature_store.ensure(
                int(guild.id), MEDIA_CATEGORY, legacy=False
            )
            await self.feature_store.ensure(
                int(guild.id), MEDIA_EMBEDS_CATEGORY, legacy=False
            )

    async def _allowed(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id and (
            can_manage_guild(interaction) or await self.bot.is_owner(interaction.user)
        ):
            return True
        await interaction.response.send_message(
            "❌ Bạn cần quyền **Manage Server** để cấu hình Peto.", ephemeral=True
        )
        return False

    async def target_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        feature_option = getattr(interaction.namespace, "feature", "")
        feature = (
            feature_option.value
            if isinstance(feature_option, app_commands.Choice)
            else str(feature_option)
        )
        labels = TARGET_LABELS.get(feature, {})
        needle = current.casefold().strip()
        return [
            app_commands.Choice(name=label[:100], value=target)
            for target, label in labels.items()
            if not needle or needle in label.casefold() or needle in target.casefold()
        ][:25]

    @settings.command(
        name="notifications",
        description="Chọn kênh và role cho thông báo của server",
    )
    @app_commands.describe(
        feature="Loại thông báo",
        target="Game cần cấu hình",
    )
    @app_commands.choices(
        feature=[
            app_commands.Choice(name=label, value=value)
            for value, label in FEATURE_LABELS.items()
        ]
    )
    @app_commands.autocomplete(target=target_autocomplete)
    async def notifications(
        self,
        interaction: discord.Interaction,
        feature: app_commands.Choice[str],
        target: str,
    ) -> None:
        if not await self._allowed(interaction):
            return
        feature_value = feature.value
        normalized_target = target.strip().casefold().replace("-", "_")
        if normalized_target not in TARGET_LABELS.get(feature_value, {}):
            return await interaction.response.send_message(
                "❌ Nội dung không hợp lệ. Hãy chọn một gợi ý trong danh sách.",
                ephemeral=True,
            )
        view = NotificationSettingsView(
            self,
            interaction.guild_id,
            interaction.user.id,
            feature_value,
            normalized_target,
        )
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    async def create_ai_view(
        self,
        guild_id: int,
        user_id: int,
        role_capability: str,
    ) -> AISettingsView:
        policy = await self.ai_store.ensure(guild_id)
        channels = await self.ai_store.list_channels(guild_id)
        roles = await self.ai_store.list_roles(guild_id, role_capability)
        return AISettingsView(
            self,
            guild_id,
            user_id,
            role_capability,
            policy,
            channels,
            roles,
        )

    async def create_art_view(self, guild_id: int, user_id: int) -> ArtSettingsView:
        toggle = await self.feature_store.ensure(guild_id, ART_CATEGORY)
        return ArtSettingsView(self, guild_id, user_id, toggle)

    async def create_moderation_view(
        self, guild: discord.Guild, user_id: int
    ) -> ModerationSettingsView:
        settings = await self.moderation_store.settings(guild.id)
        return ModerationSettingsView(self, guild, user_id, settings)

    async def create_media_view(self, guild_id: int, user_id: int) -> MediaSettingsView:
        download_toggle = await self.feature_store.ensure(guild_id, MEDIA_CATEGORY)
        embeds_toggle = await self.feature_store.ensure(
            guild_id, MEDIA_EMBEDS_CATEGORY
        )
        return MediaSettingsView(
            self, guild_id, user_id, download_toggle, embeds_toggle
        )

    async def describe_chat_ai_status(self, guild_id: int) -> tuple[str, bool]:
        policy = await self.ai_store.get(guild_id)
        if policy is None:
            return "⚫ Chưa cấu hình (mở Chi tiết để khởi tạo)", False
        if policy.response_mode == "off":
            return "🔴 Đang tắt", False
        if policy.response_mode == "channels":
            return "🟢 Đang bật — có kênh riêng, kênh khác thì tag/reply", True
        return "🟢 Đang bật — chỉ mention/reply", True

    async def describe_media_status(self, guild_id: int) -> str:
        download_on = await self.feature_store.is_enabled(guild_id, MEDIA_CATEGORY)
        embeds_on = await self.feature_store.is_enabled(
            guild_id, MEDIA_EMBEDS_CATEGORY
        )
        if download_on and embeds_on:
            summary = "🟢 Cả hai đang bật"
        elif not download_on and not embeds_on:
            summary = "🔴 Cả hai đang tắt"
        else:
            summary = "🟡 Một phần đang tắt"
        return (
            f"{summary}\n"
            f"**`/download`:** {_status_dot(download_on)}\n"
            f"**Social embed** (Pixiv / X·Twitter / IG): {_status_dot(embeds_on)}"
        )

    async def describe_art_status(self, guild_id: int) -> str:
        enabled = await self.feature_store.is_enabled(guild_id, ART_CATEGORY)
        return _status_dot(enabled)

    async def describe_moderation_status(self, guild_id: int) -> str:
        settings = await self.moderation_store.settings(guild_id)
        if settings.enabled and not (settings.jail_role_id and settings.jail_channel_id):
            return "🟡 Đang bật, chưa xây nhà tù"
        return _status_dot(settings.enabled)

    async def describe_notifications_status(self, guild_id: int) -> str:
        rows = _iter_notification_targets()
        enabled = 0
        for feature, target, _label in rows:
            setting = await self.store.get(guild_id, feature, target)
            if setting and setting.enabled and setting.channel_id:
                enabled += 1
        total = len(rows)
        if enabled == 0:
            return f"⚫ {enabled}/{total} đích đang bật"
        return f"🟢 {enabled}/{total} đích đang bật"

    async def create_features_view(
        self, guild_id: int, user_id: int
    ) -> FeaturesHubView:
        chat_line, chat_on = await self.describe_chat_ai_status(guild_id)
        media_summary = (await self.describe_media_status(guild_id)).split("\n", 1)[0]
        art_line = await self.describe_art_status(guild_id)
        moderation_line = await self.describe_moderation_status(guild_id)
        notif_line = await self.describe_notifications_status(guild_id)
        status_lines = [
            f"**Chat AI:** {chat_line}",
            f"**Media:** {media_summary}",
            f"**Art (Danbooru `/art*`):** {art_line}",
            f"**Moderation:** {moderation_line}",
            f"**Notifications:** {notif_line}",
        ]
        return FeaturesHubView(
            self,
            guild_id,
            user_id,
            status_lines=status_lines,
            accent_on=chat_on,
        )

    @settings.command(
        name="features",
        description="Xem tổng quan bật/tắt tính năng của server",
    )
    async def features(self, interaction: discord.Interaction) -> None:
        if not await self._allowed(interaction):
            return
        view = await self.create_features_view(
            int(interaction.guild_id), interaction.user.id
        )
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @settings.command(
        name="ai",
        description="Bật/tắt Chat AI, chọn kênh/role, khả năng và chống spam",
    )
    @app_commands.describe(
        capability="Nhóm tính năng cần chọn role được phép sử dụng",
    )
    @app_commands.choices(
        capability=[
            app_commands.Choice(name=AI_ROLE_LABELS[value], value=value)
            for value in ROLE_CAPABILITIES
        ]
    )
    async def ai(
        self,
        interaction: discord.Interaction,
        capability: app_commands.Choice[str] | None = None,
    ) -> None:
        if not await self._allowed(interaction):
            return
        role_capability = capability.value if capability else "chat"
        view = await self.create_ai_view(
            int(interaction.guild_id), interaction.user.id, role_capability
        )
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @settings.command(
        name="art",
        description="Bật/tắt lệnh Danbooru /art* trên server này",
    )
    async def art(self, interaction: discord.Interaction) -> None:
        if not await self._allowed(interaction):
            return
        view = await self.create_art_view(
            int(interaction.guild_id), interaction.user.id
        )
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @settings.command(
        name="media",
        description="Bật/tắt /download và social embed trên server này",
    )
    async def media(self, interaction: discord.Interaction) -> None:
        if not await self._allowed(interaction):
            return
        view = await self.create_media_view(
            int(interaction.guild_id), interaction.user.id
        )
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @settings.command(
        name="moderation",
        description="Mod cho vui: xây nhà tù, chọn role mod, bật/tắt",
    )
    async def moderation(self, interaction: discord.Interaction) -> None:
        if not await self._allowed(interaction):
            return
        view = await self.create_moderation_view(interaction.guild, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    async def send_feature_test(self, setting: GuildNotification) -> str:
        cog_names = {
            "coupon": "CouponCodes",
        }
        cog = self.bot.get_cog(cog_names[setting.feature])
        if cog is None or not hasattr(cog, "send_settings_preview"):
            raise RuntimeError("Tính năng này chưa sẵn sàng; hãy thử lại sau.")
        return await cog.send_settings_preview(setting)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Settings(bot))
