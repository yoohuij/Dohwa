import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import mafia
import settings_panel as settings


class TimerTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel(self):
        with TemporaryDirectory() as folder:
            bot = SimpleNamespace(owner_id=1)
            feature = settings.PanelFeature(bot, {'database': lambda: sqlite3.connect(Path(folder) / 'test.db')})
            feature.initialize()
            bot.mafia_timers = feature.mafia_timers
            interaction = SimpleNamespace(guild_id=7, guild=SimpleNamespace(id=7), user=SimpleNamespace(id=1), response=AsyncMock())
            panel = settings.Panel(feature, interaction)
            panel.category = '마피아'
            panel.build()
            self.assertEqual(sum(getattr(item, 'label', None) == '수정' for item in panel.walk_children()), 6)

            async def edit(key, value):
                modal = settings.TextModal(panel, 'mafia_' + key)
                modal.input._value = value
                await modal.on_submit(interaction)

            for invalid in ('0', '-5', '10.5', 'abc', '3610', '11'):
                await edit('night', invalid)
                self.assertFalse(panel.changed())
            for key, (_, default, step) in mafia.MAFIA_TIMERS.items():
                await edit(key, str(default + step))
            self.assertEqual(feature.mafia_timers(7), {})
            await feature.apply(panel, interaction)
            with patch.object(mafia, 'bot', bot):
                game = {'timers': mafia.configured_timers(7)}
                self.assertEqual(mafia.configured_timers(8), {})
                panel = settings.Panel(feature, interaction)
                panel.category = '마피아'
                for key in mafia.MAFIA_TIMERS:
                    await edit(key, '')
                await feature.apply(panel, interaction)
                self.assertEqual(mafia.configured_timers(7), {})
                for key, (_, default, step) in mafia.MAFIA_TIMERS.items():
                    self.assertEqual(mafia.phase_seconds(game, key), default + step)
                    self.assertEqual(mafia.phase_seconds({}, key), default)
