import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import mafia


class ChecklistTest(unittest.IsolatedAsyncioTestCase):
    async def test_private_message(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(mafia, "DB_PATH", Path(folder) / "game.db"):
            state = dict(game_id="one", phase="night", alive=[1, 2, 3, 4],
                         assignments={str(i): "citizen" for i in range(1, 7)}, names={})
            mafia.save_night(10, state)
            it = SimpleNamespace(guild_id=10, user=SimpleNamespace(id=1), response=AsyncMock())
            await mafia.open_checklist.callback(it)
            sent = it.response.send_message.await_args.kwargs
            self.assertTrue(sent["ephemeral"])
            view = sent["view"]
            self.assertEqual(len(view.to_components()), 5)
            self.assertTrue(await view.interaction_check(it))
            it.user.id = 2
            self.assertFalse(await view.interaction_check(it))
            it.user.id = 1
            await next(b for b in view.children if getattr(b, "label", "") == "▶").callback(it)
            view = it.response.edit_message.await_args.kwargs["view"]
            self.assertEqual(view.page, 1)
            menu = next(item for item in view.children if isinstance(item, discord.ui.Select))
            self.assertIn("사망", menu.placeholder)
            menu._values = ["doctor"]
            await menu.callback(it)
            self.assertEqual(mafia.read_checklist(10, "one", 1), {5: "doctor"})
            self.assertFalse(mafia.read_checklist(10, "one", 2))
            self.assertEqual(mafia.board_rows(10, 1, state, 0)[0][4][2], "doctor")
            await mafia.open_checklist.callback(it, 2)
            reopened = it.response.send_message.await_args.kwargs["view"]
            self.assertIn("의사", reopened.to_components()[0]["components"][0]["placeholder"])
            await reopened.update_message(it, 1, 5, "clear")
            self.assertFalse(mafia.read_checklist(10, "one", 1))
            mafia.save_night(10, dict(state, game_id="two"))
            await menu.callback(it)
            self.assertIn("이전 게임", it.response.send_message.await_args.args[0])
            self.assertFalse(mafia.read_checklist(10, "two", 1))
