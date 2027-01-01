import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import mafia


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_without_server_channel_list(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(mafia, "DB_PATH", Path(folder) / "game.db"):
            guild = MagicMock(spec=discord.Guild)
            guild.id = 42
            guild.fetch_channels.side_effect = discord.InvalidData("Unknown channel type 20")
            category = MagicMock(spec=discord.CategoryChannel)
            category.id = 99
            guild.create_category.return_value = category
            rooms = {}
            for uid in range(1, 6):
                room = MagicMock(spec=discord.TextChannel)
                room.id = uid
                rooms[uid] = room
            guild.create_text_channel.side_effect = list(rooms.values())
            guild.get_channel.side_effect = lambda uid: category if uid == 99 else None
            guild.fetch_channel.side_effect = lambda uid: category if uid == 99 else rooms[uid]
            with patch.object(mafia, 'post_ghost_intro', AsyncMock()), patch.object(mafia, 'update_role_room_embed', AsyncMock()):
                for _ in range(2):
                    cat, roles = await mafia.ensure_role_rooms(guild)
                    main = await mafia.ensure_main_text_room(guild, cat, SimpleNamespace(id=7))
                    self.assertEqual(await mafia.game_channels(guild), dict(roles, main=main))
            guild.fetch_channels.assert_not_called()
            self.assertEqual(guild.create_text_channel.await_count, 5)
            guild.create_category.assert_awaited_once()

    async def test_missing_and_forbidden(self):
        guild = MagicMock(spec=discord.Guild)
        guild.get_channel.return_value = None
        guild.fetch_channel.side_effect = discord.NotFound(SimpleNamespace(status=404, reason="missing"), "missing")
        self.assertIsNone(await mafia.saved_channel(guild, 1))
        guild.fetch_channel.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="denied"), "denied")
        with self.assertRaises(discord.Forbidden):
            await mafia.saved_channel(guild, 1)
