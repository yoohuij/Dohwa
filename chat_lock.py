"""Change @everyone's ability to send messages in the current channel."""
import asyncio
from weakref import WeakValueDictionary

import discord
from discord import app_commands


def register(bot):
    channel_locks = WeakValueDictionary()

    async def set_chat_locked(interaction, locked):
        await interaction.response.defer(thinking=True)
        lock = channel_locks.get(interaction.channel_id)
        if lock is None:
            lock = channel_locks[interaction.channel_id] = asyncio.Lock()
        try:
            async with lock:
                channel = await interaction.guild.fetch_channel(interaction.channel_id)
                if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
                    await interaction.edit_original_response(content='이 채널에는 채팅 잠금 권한을 따로 설정할 수 없습니다.')
                    return
                everyone = interaction.guild.default_role
                overwrite = channel.overwrites_for(everyone)
                can_send = not locked
                if overwrite.send_messages != can_send:
                    overwrite.send_messages = can_send
                    action = '채팅잠금' if locked else '채팅잠금해제'
                    await channel.set_permissions(
                        everyone, overwrite=overwrite, reason=f'도화 {action}: 요청자 {interaction.user.id}',
                    )
        except discord.Forbidden:
            await interaction.edit_original_response(content='도화에 이 채널의 역할 관리 권한이 필요합니다.')
            return
        except discord.HTTPException:
            await interaction.edit_original_response(content='채팅 권한을 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.')
            return
        message = '🔒채팅을 잠갔습니다' if locked else '🔓채팅을 잠금 해제했습니다'
        await interaction.edit_original_response(content=message)

    @bot.tree.command(name='채팅잠금', description='이 채널에서 @everyone의 메시지 보내기를 막습니다.')
    @app_commands.guild_only()
    async def lock_chat(interaction: discord.Interaction):
        await set_chat_locked(interaction, locked=True)

    @bot.tree.command(name='채팅잠금해제', description='이 채널에서 @everyone의 메시지 보내기를 허용합니다.')
    @app_commands.guild_only()
    async def unlock_chat(interaction: discord.Interaction):
        await set_chat_locked(interaction, locked=False)
