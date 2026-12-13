import asyncio
import logging

import discord
from discord import app_commands

LOG = logging.getLogger(__name__)
LAYOUT = (("상단배너", "일반홍보"), ("중요", "공지"), ("일반", "채팅"), ("소집", "소집채팅"))
ADMIN = discord.Permissions(administrator=True)
ROLES = (("🔒", 0), ("정점", 0x000CFF), ("관리자", 0xFF9900), ("부관리자", 0xFF0000))
ADMIN_ROLES = {"🔒", "부관리자"}


def check_server(guild):
    if not guild.me.guild_permissions.administrator:
        raise ValueError("도화봇에 관리자 권한이 필요합니다.")
    if "COMMUNITY" in guild.features:
        raise ValueError("커뮤니티 필수 채널은 삭제할 수 없습니다. 커뮤니티 기능을 먼저 해제해 주세요.")
    existing = {}
    for name, colour in ROLES:
        matches = [role for role in guild.roles if role.name == name]
        if not matches:
            continue
        role = matches[0]
        # Accept the previous setup's admin-only roles, but never elevate an unrelated role.
        allowed = (ADMIN.value,) if name in ADMIN_ROLES else (0, ADMIN.value)
        if (len(matches) > 1 or role.managed or role >= guild.me.top_role
                or role.permissions.value not in allowed or role.colour.value != colour):
            raise ValueError(f"기존 ‘{name}’ 역할과 충돌합니다. 해당 역할 이름을 먼저 변경해 주세요.")
        existing[name] = role
    if len(guild.roles) + len(ROLES) - len(existing) > 250:
        raise ValueError("소집 역할을 만들 공간이 부족합니다.")
    return existing


async def rebuild(guild, channels, logs, reason, progress):
    roles = check_server(guild)
    progress["stage"] = "기존 채널 삭제"
    for channel in sorted(channels, key=lambda c: isinstance(c, discord.CategoryChannel)):
        await channel.delete(reason=reason)
        progress["deleted"] += 1
    if await guild.fetch_channels():
        raise ValueError("서버에 남아 있는 채널이 있어 생성을 중단했습니다.")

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
    for name, colour in ROLES:
        permissions = ADMIN if name in ADMIN_ROLES else discord.Permissions.none()
        hoist = name != "🔒"
        if name not in roles:
            roles[name] = await guild.create_role(
                name=name, colour=discord.Colour(colour), hoist=hoist,
                permissions=permissions, reason=reason,
            )
        elif roles[name].permissions != permissions or roles[name].hoist != hoist:
            roles[name] = await roles[name].edit(permissions=permissions, hoist=hoist, reason=reason)

    # Creation shifts existing positions. Fetch the current hierarchy before ordering.
    current = await guild.fetch_roles()
    top = next(role.position for role in current if role.id == guild.me.top_role.id)
    positions = {roles[name]: top - offset for offset, (name, _) in enumerate(ROLES, 1)}
    await guild.edit_role_positions(positions=positions, reason=reason)


class ConfirmSetup(discord.ui.Modal, title="소집세팅 · 모든 채널 삭제 확인"):

    def __init__(self, bot, logs, guild, user_id, channels, lock):
        super().__init__(timeout=120)
        self.bot, self.logs, self.guild_id = bot, logs, guild.id
        self.user_id, self.lock = user_id, lock
        self.channel_ids = {c.id for c in channels}
        self.phrase = f"삭제 {str(guild.id)[-6:]}"
        self.confirmation = discord.ui.TextInput(placeholder=self.phrase, max_length=40)
        self.add_item(discord.ui.Label(
            text=f"{guild.name[:18]} · {len(channels)}개 영구 삭제",
            description=f"모든 채널과 대화는 복구할 수 없습니다. 계속하려면 ‘{self.phrase}’ 입력",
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
            await interaction.response.defer(ephemeral=True)
            progress = {"stage": "사전 확인", "deleted": 0}
            try:
                channels = await guild.fetch_channels()
                if self.channel_ids != {c.id for c in channels}:
                    raise ValueError("채널 목록이 바뀌었습니다. 다시 확인해 주세요.")
                check_server(guild)
                owner = self.bot.get_user(self.bot.owner_id) or await self.bot.fetch_user(self.bot.owner_id)
                inbox = await owner.create_dm()
                await interaction.edit_original_response(content="소집세팅 시작 · 결과는 도화봇 소유자에게 DM으로 전송합니다.")
            except (ValueError, discord.HTTPException) as exc:
                message = str(exc) if isinstance(exc, ValueError) else "채널 조회와 결과 안내용 DM 수신 설정을 확인해 주세요."
                await interaction.edit_original_response(content=message)
                return
            try:
                await rebuild(guild, channels, self.logs, f"소집세팅 실행자 {self.user_id}", progress)
                result = f"{guild.name} 소집세팅 완료 · 기존 채널 및 카테고리 {len(channels)}개 삭제"
            except Exception as exc:
                LOG.exception("소집세팅 중단 guild=%s", guild.id)
                result = (f"{guild.name} · {progress['stage']} 중단 · {progress['deleted']}/{len(channels)}개 삭제됨. "
                          f"이미 삭제된 채널은 복구할 수 없습니다. {str(exc)[:300]}")
            try:
                await inbox.send(result, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                LOG.warning("소집세팅 결과 DM 실패 %s", result)


def register(bot, logs):
    locks = {}

    @bot.tree.command(name="소집세팅", description="모든 채널과 대화를 영구 삭제한 뒤 소집 서버와 역할을 설정합니다.")
    @app_commands.guild_only()
    async def setup(interaction: discord.Interaction):
        guild = interaction.guild
        try:
            check_server(guild)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        lock = locks.setdefault(guild.id, asyncio.Lock())
        await interaction.response.send_modal(ConfirmSetup(bot, logs, guild, interaction.user.id, guild.channels, lock))
