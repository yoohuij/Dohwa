import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from bot import bot


class ChatLockTests(unittest.IsolatedAsyncioTestCase):
    def interaction(self, channel):
        everyone = NS(id=10)
        return NS(
            channel_id=20, user=NS(id=5),
            guild=NS(default_role=everyone, fetch_channel=AsyncMock(return_value=channel)),
            response=NS(defer=AsyncMock()), edit_original_response=AsyncMock(),
        )

    async def test_lock_and_unlock_preserve_other_permissions(self):
        channel = Mock(spec=discord.TextChannel)
        overwrite = discord.PermissionOverwrite(view_channel=False, attach_files=True)
        channel.overwrites_for.return_value = overwrite
        interaction = self.interaction(channel)
        for name, can_send, notice in (
            ('채팅잠금', False, '🔒채팅을 잠갔습니다'),
            ('채팅잠금해제', True, '🔓채팅을 잠금 해제했습니다'),
        ):
            await bot.tree.get_command(name).callback(interaction)
            args = channel.set_permissions.await_args
            self.assertIs(args.args[0], interaction.guild.default_role)
            self.assertEqual(args.kwargs['overwrite'].send_messages, can_send)
            self.assertIs(overwrite.view_channel, False)
            self.assertIs(overwrite.attach_files, True)
            interaction.edit_original_response.assert_awaited_with(content=notice)
        self.assertEqual(channel.set_permissions.await_count, 2)

    async def test_thread_does_not_change_parent_permissions(self):
        thread = Mock(spec=discord.Thread)
        interaction = self.interaction(thread)
        await bot.tree.get_command('채팅잠금').callback(interaction)
        self.assertIn('따로 설정할 수 없습니다', interaction.edit_original_response.await_args.kwargs['content'])
        thread.parent.set_permissions.assert_not_called()
