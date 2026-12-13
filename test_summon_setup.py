import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from summon_setup import ConfirmSetup, check_server, rebuild


class SummonSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id = 123456789
        self.guild.name = "도화"
        self.guild.roles = []
        self.guild.features = []
        self.guild.me = SimpleNamespace(guild_permissions=discord.Permissions.all(), top_role=SimpleNamespace(id=99))
        self.guild.fetch_channels.return_value = []
        self.guild.me.top_role.is_default = lambda: False
        self.guild.me.top_role.managed = True
        self.guild.me.top_role.position = 8
        self.guild.me.top_role.permissions = discord.Permissions.all()
        self.guild.me.roles = [self.guild.me.top_role]
        self.guild.fetch_roles.return_value = self.guild.me.roles
        self.created = [MagicMock() for _ in range(4)]
        self.guild.create_role.side_effect = self.created
        self.logs = AsyncMock()
        self.progress = {"deleted": 0, "roles_deleted": 0}
        self.category = MagicMock(spec=discord.CategoryChannel)
        self.text = MagicMock(spec=discord.TextChannel)
        self.channels = [self.category, self.text]

    async def run_setup(self):
        await rebuild(self.guild, self.channels, self.logs, "test", self.progress,
                      check_server(self.guild, self.guild.roles))

    async def test_delete_before_creation_and_permissions(self):
        actions = MagicMock()
        actions.attach_mock(self.text.delete, "text")
        actions.attach_mock(self.category.delete, "category")
        actions.attach_mock(self.guild.fetch_channels, "verify")
        actions.attach_mock(self.guild.edit, "system")
        actions.attach_mock(self.logs.create_channels, "logs")
        actions.attach_mock(self.guild.create_category, "create")
        await self.run_setup()
        self.assertEqual([c[0] for c in actions.mock_calls][:10],
                         ["text", "category", "verify", "system", *(["create"] * 5), "logs"])
        self.assertFalse(any(value for _, value in self.guild.edit.await_args.kwargs["system_channel_flags"]))
        self.assertIsNone(self.guild.edit.await_args.kwargs["system_channel"])
        self.logs.create_channels.assert_awaited_once_with(self.guild, new_category=self.guild.create_category.return_value)
        categories = self.guild.create_category.await_args_list
        self.assertEqual([c.args[0] for c in categories], ["입퇴장로그", "상단배너", "중요", "일반", "소집"])
        texts = self.guild.create_text_channel.await_args_list
        self.assertEqual([c.args[0] for c in texts], ["일반홍보", "공지", "채팅", "소집채팅"])
        self.assertEqual([c.kwargs["overwrites"][self.guild.default_role].send_messages for c in categories[1:]],
                         [False, False, True, True])
        for channel in texts:
            self.assertNotIn("overwrites", channel.kwargs)
        voice = self.guild.create_voice_channel.await_args
        self.assertIs(voice.kwargs["overwrites"][self.guild.default_role].speak, False)
        roles = self.guild.create_role.await_args_list
        self.assertEqual([(c.kwargs["name"], c.kwargs["colour"].value) for c in roles],
                         [("🔒", 0), ("정점", 0x000CFF), ("관리자", 0xFF9900), ("부관리자", 0xFF0000)])
        self.assertEqual([c.kwargs["permissions"].value for c in roles], [8, 0, 0, 8])
        self.assertEqual([c.kwargs["hoist"] for c in roles], [False, True, True, True])
        self.assertEqual(self.guild.edit_role_positions.await_args.kwargs["positions"],
                         dict(zip(self.created, [7, 6, 5, 4])))

    async def test_reset_deletes_only_manageable_roles(self):
        roles = [MagicMock(spec=discord.Role) for _ in range(5)]
        for role in roles:
            role.is_default.return_value = False
            role.managed = False
            role.__lt__.return_value = True
        roles[0].is_default.return_value = True
        roles[1].managed = True
        roles[2].__lt__.return_value = False
        roles[3].name = "🔒"
        roles[4].name = "기존 역할"
        self.guild.roles = roles
        await self.run_setup()
        for role in roles[:3]:
            role.delete.assert_not_awaited()
        for role in roles[3:]:
            role.delete.assert_awaited_once_with(reason="test")
        self.assertEqual(self.progress["roles_deleted"], 2)
        self.assertEqual(self.guild.create_role.await_count, 4)

    async def test_empty_server_skips_deletion(self):
        self.channels = []
        await self.run_setup()
        self.assertEqual(self.progress["deleted"], 0)
        self.assertEqual(self.progress["roles_deleted"], 0)
        self.assertEqual(self.guild.create_category.await_count, 5)
        self.assertEqual(self.guild.create_role.await_count, 4)

    async def test_leftover_stops_creation(self):
        self.guild.fetch_channels.return_value = [self.text]
        with self.assertRaises(ValueError):
            await self.run_setup()
        self.logs.create_channels.assert_not_awaited()
        self.guild.create_category.assert_not_awaited()

    async def test_delete_failure_stops_creation(self):
        self.text.delete.side_effect = RuntimeError("failed")
        with self.assertRaises(RuntimeError):
            await self.run_setup()
        self.category.delete.assert_not_awaited()
        self.guild.edit.assert_not_awaited()
        self.logs.create_channels.assert_not_awaited()

    async def test_unconfirmed_setup_does_nothing(self):
        modal = ConfirmSetup(MagicMock(), self.logs, self.guild, 123, self.channels, None)
        interaction = SimpleNamespace(guild=self.guild, user=SimpleNamespace(id=123), response=AsyncMock())
        await modal.on_submit(interaction)
        self.guild.fetch_channels.assert_not_awaited()
        self.text.delete.assert_not_awaited()

    async def test_completion_goes_to_bot_owner_after_role_order(self):
        bot = MagicMock(owner_id=987)
        inbox = AsyncMock()
        bot.get_user.return_value.create_dm = AsyncMock(return_value=inbox)
        interaction = SimpleNamespace(guild=self.guild, user=SimpleNamespace(id=123),
                                      response=AsyncMock(), followup=AsyncMock(),
                                      delete_original_response=AsyncMock(side_effect=discord.NotFound(
                                          SimpleNamespace(status=404, reason="Not Found"),
                                          {"code": 10008, "message": "Unknown Message"})))
        modal = ConfirmSetup(bot, self.logs, self.guild, 123, [], asyncio.Lock())
        self.assertEqual(modal.confirmation.placeholder, "확인")
        modal.confirmation._value = "확인"
        actions = MagicMock()
        actions.attach_mock(self.guild.edit_role_positions, "order")
        actions.attach_mock(inbox.send, "notify")
        await modal.on_submit(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        interaction.response.send_message.assert_not_awaited()
        interaction.followup.send.assert_not_awaited()
        bot.get_user.assert_called_once_with(987)
        self.assertEqual([c[0] for c in actions.mock_calls], ["order", "notify"])
        self.assertIn("완료", inbox.send.await_args.args[0])

    async def test_preflight_error_uses_private_followup_and_stops(self):
        bot = MagicMock(owner_id=123)
        modal = ConfirmSetup(bot, self.logs, self.guild, 123, [], asyncio.Lock())
        modal.confirmation._value = modal.phrase
        self.guild.fetch_channels.return_value = [self.text]
        interaction = SimpleNamespace(guild=self.guild, user=SimpleNamespace(id=123),
                                      response=AsyncMock(), followup=AsyncMock())
        await modal.on_submit(interaction)
        interaction.followup.send.assert_awaited_once_with("채널 목록이 바뀌었습니다. 다시 확인해 주세요.", ephemeral=True)
        self.text.delete.assert_not_awaited()
        self.guild.create_category.assert_not_awaited()
