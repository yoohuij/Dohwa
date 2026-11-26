"""Reset a guild's human members to their default Discord display names."""
import logging

import discord
from discord import app_commands

LOG = logging.getLogger(__name__)


class ResetConfirmation(discord.ui.View):
    def __init__(self, bot, requester_id):
        super().__init__(timeout=60)
        self.bot = bot
        self.requester_id = requester_id
        self.confirmed = False
        self.answered = False

    async def interaction_check(self, interaction):
        user_id = interaction.user.id
        if user_id == self.requester_id and (
            user_id == self.bot.owner_id or self.bot.has_role_category(interaction, '서버장')
        ):
            return True
        await interaction.response.send_message('명령을 실행한 서버장 또는 도화 소유자만 확인할 수 있습니다.', ephemeral=True)
        return False

    async def answer(self, interaction, confirmed):
        if self.answered:
            await interaction.response.send_message('이미 처리한 확인입니다.', ephemeral=True)
            return
        self.answered = True
        try:
            message = '서버 닉네임을 초기화하고 있습니다.' if confirmed else '닉네임 초기화를 취소했습니다.'
            await interaction.response.edit_message(content=message, view=None)
            self.confirmed = confirmed
        finally:
            self.stop()

    @discord.ui.button(label='초기화', style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        await self.answer(interaction, True)

    @discord.ui.button(label='취소', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await self.answer(interaction, False)


async def reset_members(guild, bot_member, requester_id):
    members = [member async for member in guild.fetch_members(limit=None) if not member.bot]
    counts = dict(reset=0, unchanged=0, restricted=0, failed=0)
    for member in members:
        if member.nick is None:
            counts['unchanged'] += 1
            continue
        if member.id == guild.owner_id or member.top_role >= bot_member.top_role:
            counts['restricted'] += 1
            continue
        try:
            await member.edit(nick=None, reason=f'도화 서버 닉네임 초기화 요청자 {requester_id}')
        except discord.Forbidden:
            counts['restricted'] += 1
        except discord.HTTPException:
            counts['failed'] += 1
            LOG.warning('Nickname reset failed in guild %s for member %s', guild.id, member.id, exc_info=True)
        else:
            counts['reset'] += 1
    return counts


def register(bot):
    resetting = set()

    @bot.tree.command(name='닉네임초기화', description='서버장·도화 소유자: 서버원 전체의 서버 닉네임을 초기화합니다.')
    @app_commands.guild_only()
    async def reset(interaction: discord.Interaction):
        guild = interaction.guild
        bot_member = guild.me
        if not bot.intents.members:
            await interaction.response.send_message(
                '전체 서버원 조회를 위해 Server Members Intent와 DISCORD_MEMBERS_INTENT=1을 설정해 주세요.',
                ephemeral=True,
            )
            return
        if bot_member is None or not bot_member.guild_permissions.manage_nicknames:
            await interaction.response.send_message('도화에 닉네임 관리 권한이 필요합니다.', ephemeral=True)
            return
        if guild.id in resetting:
            await interaction.response.send_message('이미 닉네임 초기화가 진행 중입니다.', ephemeral=True)
            return

        resetting.add(guild.id)
        try:
            view = ResetConfirmation(bot, interaction.user.id)
            await interaction.response.send_message(
                '변경 가능한 서버원 전체의 서버 닉네임을 지우고 기본 표시 이름으로 되돌릴까요?',
                view=view, ephemeral=True,
            )
            if await view.wait():
                await interaction.edit_original_response(content='확인 시간이 지나 닉네임 초기화를 취소했습니다.', view=None)
                return
            if not view.confirmed:
                return
            try:
                counts = await reset_members(guild, bot_member, interaction.user.id)
            except discord.HTTPException:
                LOG.warning('Could not list members in guild %s', guild.id, exc_info=True)
                await interaction.edit_original_response(
                    content='서버원 목록을 가져오지 못했습니다. Server Members Intent 설정을 확인해 주세요.',
                )
                return
            summary = (
                f"닉네임 초기화 결과\n변경 {counts['reset']}명 · 이미 기본 이름 {counts['unchanged']}명 · "
                f"권한상 건너뜀 {counts['restricted']}명 · 실패 {counts['failed']}명"
            )
            LOG.info('Nickname reset completed in guild %s: %s', guild.id, counts)
            await interaction.edit_original_response(content=summary)
        finally:
            resetting.discard(guild.id)
