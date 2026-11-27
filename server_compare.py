"""Compare the human members of two Discord servers by account ID."""
import logging
import re

import discord
from discord import app_commands

LOG = logging.getLogger(__name__)
PAGE_SIZE = 20


async def human_ids(guild):
    return {
        member.id async for member in guild.fetch_members(limit=None) if not member.bot
    }


def exclusive_pages(current, current_ids, target, target_ids):
    pages = []
    for guild, only_ids in ((current, current_ids - target_ids), (target, target_ids - current_ids)):
        ordered_ids = sorted(only_ids)
        name = discord.utils.escape_markdown(guild.name)
        for start in range(0, len(ordered_ids), PAGE_SIZE):
            pages.append((name, ordered_ids[start:start + PAGE_SIZE]))
    return pages


class ComparisonView(discord.ui.View):
    def __init__(self, requester_id, pages):
        super().__init__(timeout=300)
        self.requester_id = requester_id
        self.pages = pages
        self.index = 0

    async def interaction_check(self, interaction):
        if interaction.user.id == self.requester_id:
            return True
        await interaction.response.send_message('명령어를 실행한 사람만 사용할 수 있습니다.', ephemeral=True)
        return False

    def content(self):
        name, user_ids = self.pages[self.index]
        self.previous.disabled = self.index == 0
        self.next_page.disabled = self.index == len(self.pages) - 1
        rows = '\n'.join(f'<@{user_id}> `{user_id}`' for user_id in user_ids)
        return f'**{name}에만 가입한 유저** ({self.index + 1}/{len(self.pages)})\n{rows}'

    async def move(self, interaction, offset):
        self.index = min(max(self.index + offset, 0), len(self.pages) - 1)
        await interaction.response.edit_message(
            content=self.content(), view=self, allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label='이전', style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        await self.move(interaction, -1)

    @discord.ui.button(label='다음', style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction, button):
        await self.move(interaction, 1)

    @discord.ui.button(label='복사', style=discord.ButtonStyle.primary)
    async def copy(self, interaction, button):
        _, user_ids = self.pages[self.index]
        rows = '\n'.join(f'<@{user_id}> {user_id}' for user_id in user_ids)
        fence = '```'
        await interaction.response.send_message(
            f'{fence}\n{rows}\n{fence}', ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


def register(bot):
    @bot.tree.command(name='서버비교', description='현재 서버와 다른 서버를 비교해 한쪽에만 가입한 유저를 확인합니다.')
    @app_commands.guild_only()
    @app_commands.describe(서버='도화가 가입한 서버 중 비교할 서버를 선택하세요.')
    async def compare(interaction: discord.Interaction, 서버: str):
        current = interaction.guild
        if not re.fullmatch(r'[0-9]{1,20}', 서버.strip()):
            await interaction.response.send_message('자동완성 목록에서 비교할 서버를 골라 주세요.', ephemeral=True)
            return
        target_id = int(서버.strip())
        if target_id == current.id:
            await interaction.response.send_message('현재 서버와 다른 서버를 골라 주세요.', ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        target = bot.get_guild(target_id)
        no_access = '비교할 서버를 확인할 수 없습니다. 도화가 두 서버에 가입해 있어야 하며 서버장 권한은 두 서버에서 필요합니다.'
        try:
            if target is None or target.unavailable:
                await interaction.edit_original_response(content=no_access)
                return
            if interaction.user.id != bot.owner_id:
                try:
                    requester = await target.fetch_member(interaction.user.id)
                except (discord.NotFound, discord.Forbidden):
                    await interaction.edit_original_response(content=no_access)
                    return
                if not bot.profile_store.has_role_category(target.id, requester.roles, ('서버장',)):
                    await interaction.edit_original_response(content=no_access)
                    return
            current_ids = await human_ids(current)
            target_ids = await human_ids(target)
        except discord.HTTPException:
            LOG.warning('Could not complete server member comparison', exc_info=True)
            await interaction.edit_original_response(content='서버원 목록을 끝까지 조회하지 못했습니다. 잠시 후 다시 시도해 주세요.')
            return

        pages = exclusive_pages(current, current_ids, target, target_ids)
        if not pages:
            await interaction.edit_original_response(content='한쪽에만 가입한 유저가 없습니다.')
            return
        view = ComparisonView(interaction.user.id, pages)
        await interaction.edit_original_response(
            content=view.content(), view=view, allowed_mentions=discord.AllowedMentions.none(),
        )

    @compare.autocomplete('서버')
    async def servers(interaction: discord.Interaction, current: str):
        owner = interaction.user.id == bot.owner_id
        if not owner and not bot.has_role_category(interaction, '서버장'):
            return []
        query = current.strip().casefold()
        choices = []
        for guild in sorted(bot.guilds, key=lambda item: (item.name.casefold(), item.id)):
            if guild.id == interaction.guild_id or guild.unavailable:
                continue
            guild_id = str(guild.id)
            if query not in guild.name.casefold() and query not in guild_id:
                continue
            if not owner:
                member = guild.get_member(interaction.user.id)
                if member is None or not bot.profile_store.has_role_category(guild.id, member.roles, ('서버장',)):
                    continue
            suffix = f' ({guild_id})'
            choices.append(app_commands.Choice(name=guild.name[:100 - len(suffix)] + suffix, value=guild_id))
            if len(choices) == 25:
                break
        return choices
