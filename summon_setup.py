import asyncio
import logging

import discord
from discord import app_commands

LOG = logging.getLogger(__name__)
LAYOUT = (("상단배너", "일반홍보"), ("중요", "공지"), ("일반", "채팅"), ("소집", "소집채팅"))
ADMIN = discord.Permissions(administrator=True)
ROLES = (("🔒", 0), ("정점", 0x000CFF), ("관리자", 0xFF9900), ("부관리자", 0xFF0000))
ADMIN_ROLES = {"🔒", "부관리자"}


def check_server(guild, roles):
    if not guild.me.guild_permissions.administrator:
        raise ValueError("도화봇에 관리자 권한이 필요합니다.")
    if "COMMUNITY" in guild.features:
        raise ValueError("커뮤니티 필수 채널은 삭제할 수 없습니다. 커뮤니티 기능을 먼저 해제해 주세요.")
    top = guild.me.top_role
    targets = [role for role in roles if not role.is_default() and not role.managed and role < top]
    if len(roles) - len(targets) + len(ROLES) > 250:
        raise ValueError("소집 역할을 만들 공간이 부족합니다.")
    if targets and not any(role.permissions.administrator for role in guild.me.roles if role not in targets):
        raise ValueError("역할 삭제 시 도화봇이 권한을 잃습니다. 봇 전용 역할에 관리자 권한을 먼저 설정해 주세요.")
    return targets


async def rebuild(guild, channels, logs, reason, progress, targets):
    progress["stage"] = "기존 채널 삭제"
    for channel in sorted(channels, key=lambda c: isinstance(c, discord.CategoryChannel)):
        try:
            await channel.delete(reason=reason)
        except discord.NotFound as exc:
            if exc.code != 10003:
                raise
        else:
            progress["deleted"] += 1
    if await guild.fetch_channels():
        raise ValueError("서버에 남아 있는 채널이 있어 생성을 중단했습니다.")

    progress["stage"] = "기존 역할 삭제"
    for role in targets:
        try:
            await role.delete(reason=reason)
        except discord.NotFound as exc:
            if exc.code != 10011:
                raise
        else:
            progress["roles_deleted"] += 1

    progress["stage"] = "시스템 메시지 끄기"
    await guild.edit(system_channel=None, system_channel_flags=discord.SystemChannelFlags(), reason=reason)
    progress["stage"] = "카테고리 및 권한 설정"
    log_category = await guild.create_category("입퇴장로그", position=0, reason=reason)
    categories = {}
    readonly = discord.PermissionOverwrite(
        view_channel=True, send_messages=False, send_messages_in_threads=False,
        create_public_threads=False, create_private_threads=False,
    )
    writable = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    for position, (name, _) in enumerate(LAYOUT, start=1):
        progress["stage"] = f"{name} 생성"
        permissions = {guild.default_role: readonly if position <= 2 else writable}
        categories[name] = await guild.create_category(name, position=position, overwrites=permissions, reason=reason)

    progress["stage"] = "입퇴장 로그 생성"
    await logs.create_channels(guild, new_category=log_category)
    for name, text_name in LAYOUT:
        progress["stage"] = f"{text_name} 생성"
        category = categories[name]
        await guild.create_text_channel(text_name, category=category, reason=reason)
        if name == "소집":
            voice = discord.PermissionOverwrite(view_channel=True, connect=True, speak=False)
            await guild.create_voice_channel(
                "소집", category=category, overwrites={guild.default_role: voice}, reason=reason,
            )

    progress["stage"] = "소집 역할 설정"
    roles = {}
    for name, colour in ROLES:
        permissions = ADMIN if name in ADMIN_ROLES else discord.Permissions.none()
        hoist = name != "🔒"
        roles[name] = await guild.create_role(
            name=name, colour=discord.Colour(colour), hoist=hoist,
            permissions=permissions, reason=reason,
        )

    # Creation shifts existing positions. Fetch the current hierarchy before ordering.
    current = await guild.fetch_roles()
    top = next(role.position for role in current if role.id == guild.me.top_role.id)
    positions = {roles[name]: top - offset for offset, (name, _) in enumerate(ROLES, 1)}
    await guild.edit_role_positions(positions=positions, reason=reason)


class ConfirmSetup(discord.ui.Modal, title="소집세팅 · 채널 및 역할 삭제 확인"):

    def __init__(self, bot, logs, guild, user_id, channels, lock):
        super().__init__(timeout=120)
        self.bot, self.logs, self.guild_id = bot, logs, guild.id
        self.user_id, self.lock = user_id, lock
        self.channel_ids = {c.id for c in channels}
        self.role_ids = {role.id for role in check_server(guild, guild.roles)}
        self.phrase = f"삭제 {str(guild.id)[-6:]}"
        self.confirmation = discord.ui.TextInput(placeholder=self.phrase, max_length=40)
        self.add_item(discord.ui.Label(
            text=f"{guild.name[:15]} · 채널 {len(channels)}개, 역할 {len(self.role_ids)}개",
            description=f"채널·대화·역할과 역할 배정이 영구 삭제됩니다. 계속하려면 ‘{self.phrase}’ 입력",
            component=self.confirmation,
        ))

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if (not guild or guild.id != self.guild_id or interaction.user.id != self.user_id
                or (interaction.user.id != self.bot.owner_id and not self.bot.has_role_category(interaction, "서버장"))
                or self.confirmation.value.strip() != self.phrase):
            await interaction.response.send_message("서버 또는 확인 문구가 일치하지 않아 취소했습니다.", ephemeral=True)
            return
        if self.lock.locked():
            await interaction.response.send_message("이미 소집세팅이 진행 중입니다.", ephemeral=True)
            return
        async with self.lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            progress = {"stage": "사전 확인", "deleted": 0, "roles_deleted": 0}
            try:
                channels = await guild.fetch_channels()
                if any(c.id not in self.channel_ids for c in channels):
                    raise ValueError("채널 목록이 바뀌었습니다. 다시 확인해 주세요.")
                targets = check_server(guild, await guild.fetch_roles())
                if any(role.id not in self.role_ids for role in targets):
                    raise ValueError("삭제할 역할이 추가됐습니다. 다시 확인해 주세요.")
                owner = self.bot.get_user(self.bot.owner_id) or await self.bot.fetch_user(self.bot.owner_id)
                inbox = await owner.create_dm()
            except (ValueError, discord.HTTPException) as exc:
                message = str(exc) if isinstance(exc, ValueError) else "채널 조회와 결과 안내용 DM 수신 설정을 확인해 주세요."
                try:
                    await interaction.followup.send(message, ephemeral=True)
                except discord.HTTPException:
                    LOG.warning("소집세팅 사전 확인 결과 전송 실패 guild=%s", guild.id, exc_info=True)
                return
            try:
                await interaction.delete_original_response()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOG.warning("소집세팅 임시 응답 정리 실패 guild=%s", guild.id, exc_info=True)
            try:
                await rebuild(guild, channels, self.logs, f"소집세팅 실행자 {self.user_id}", progress, targets)
                result = f"{guild.name} 소집세팅 완료 · 기존 채널 및 카테고리 {progress['deleted']}개, 역할 {progress['roles_deleted']}개 삭제"
            except Exception as exc:
                LOG.exception("소집세팅 중단 guild=%s", guild.id)
                result = (f"{guild.name} · {progress['stage']} 중단 · {progress['deleted']}/{len(channels)}개 삭제됨. "
                          f"역할 {progress['roles_deleted']}개 삭제. 삭제된 항목은 복구할 수 없습니다. {str(exc)[:300]}")
            try:
                await inbox.send(result, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                LOG.warning("소집세팅 결과 DM 실패 %s", result)


def register(bot, logs):
    locks = {}

    @bot.tree.command(name="소집세팅", description="채널·대화와 삭제 가능한 역할을 영구 삭제한 뒤 소집 서버와 역할을 설정합니다.")
    @app_commands.guild_only()
    async def setup(interaction: discord.Interaction):
        guild = interaction.guild
        try:
            check_server(guild, guild.roles)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        lock = locks.setdefault(guild.id, asyncio.Lock())
        await interaction.response.send_modal(ConfirmSetup(bot, logs, guild, interaction.user.id, guild.channels, lock))
