import sqlite3
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from events import EntryView, EventFeature, EventStore, entry_embed


class EventStoreTests(unittest.TestCase):
    def test_entry_deadline_unique_winners_and_restart(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        store = EventStore(db)
        store.open_event(1, 10, 20, 30, 300, 2)
        for user_id in (41, 42, 43):
            self.assertEqual(store.join(10, 30, user_id, 299), '참가했습니다!')
        self.assertEqual(store.join(10, 30, 41, 299), '이미 참가했습니다.')
        self.assertEqual(store.join(10, 30, 44, 300), '참가가 마감됐습니다.')
        self.assertEqual(store.ready_events(299), [])
        self.assertEqual(store.ready_events(300), [1])
        store.draw(1)
        winners = store.winners(1)
        self.assertEqual(len(winners), 2)
        self.assertLessEqual(set(winners), {41, 42, 43})
        reopened = EventStore(db)
        reopened.draw(1)
        self.assertEqual(reopened.winners(1), winners)
        self.assertEqual(reopened.ready_events(301), [1])

    def test_lobby_displays_requested_text_count_and_relative_time(self):
        embed = entry_embed(100, 10, 3)
        self.assertEqual(embed.title, '추첨을 시작합니다!')
        self.assertEqual(embed.colour.value, 0xF1C40F)
        self.assertEqual(embed.description, '아래 버튼을 눌러 참가하세요!\n\n**남은시간**\n10분\n\n**신청자 수**\n3명\n\n-# <t:100:R>')

    def test_reroll_preserves_entries_and_revokes_previous_result(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        store = EventStore(db)
        store.open_event(1, 10, 20, 30, 300, 2)
        for user_id in (41, 42, 43):
            store.join(10, 30, user_id, 100)
        with self.assertRaisesRegex(ValueError, '이벤트종료'):
            store.reroll(2, 10, 20, 101)
        store.draw(1)
        store.set_result(1, 60)
        first = set(store.winners(1))
        self.assertIsNotNone(store.winner_event(10, 60, next(iter(first))))
        store.reroll(2, 10, 20, 301)
        replacement = {41, 42, 43} - first
        reopened = EventStore(db)
        self.assertEqual(set(reopened.winners(2)), replacement)
        self.assertIsNone(reopened.winner_event(10, 60, next(iter(first))))
        self.assertEqual(reopened.ready_events(301), [2])
        reopened.set_result(2, 70)
        reopened.reroll(3, 10, 20, 302)
        self.assertEqual(set(reopened.winners(3)), first)

    def test_migration_keeps_older_entries_and_avoids_empty_reroll(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        legacy = EventStore(db)
        legacy.save_voice_winner(1, 10, 20, [41], 41, 100)
        legacy.set_result(1, 60)
        with db:
            db.execute('DROP INDEX giveaway_reroll_parent')
            db.execute('ALTER TABLE giveaway_events DROP COLUMN rerolled_from')
        store = EventStore(db)
        with self.assertRaisesRegex(ValueError, '참가자가 없습니다'):
            store.reroll(2, 10, 20, 101)
        self.assertEqual(store.winner_event(None, 60, 41), (1, 20))


class EventFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_reroll_announces_and_dms_the_replacement(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        replacement = NS(send=AsyncMock(return_value=NS(id=90)))
        channel = NS(send=AsyncMock(return_value=NS(id=80)))
        bot = NS(add_view=lambda _: None, get_channel=lambda _: channel, get_user=lambda _: replacement)
        feature = EventFeature(bot, db)
        feature.store.save_voice_winner(1, 10, 20, [41, 42], 41, 100)
        feature.store.set_result(1, 60)
        interaction = NS(id=2, guild_id=10, channel_id=20, response=NS(defer=AsyncMock()),
                         followup=NS(send=AsyncMock()))
        await feature.reroll(interaction)
        self.assertEqual(channel.send.await_args.args[0], '리롤 결과\n<@42>가 당첨되었습니다!')
        replacement.send.assert_awaited_once()
        self.assertEqual(feature.store.winner_event(None, 90, 42), (2, 20))
        self.assertIsNone(feature.store.winner_event(None, 60, 41))

    async def test_voice_draw_announces_winner_and_returns_dm_submission_to_origin(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        winner = NS(id=41, bot=False, send=AsyncMock(return_value=NS(id=80)))
        voice = NS(members=[NS(id=99, bot=True), winner])
        channel = NS(send=AsyncMock(side_effect=[NS(id=60), NS(id=70)]))
        bot = NS(add_view=lambda _: None, get_channel=lambda channel_id: channel if channel_id == 20 else None,
                 get_user=lambda user_id: winner if user_id == 41 else None)
        feature = EventFeature(bot, db)
        interaction = NS(id=1, guild_id=10, channel_id=20, response=NS(defer=AsyncMock()),
                         followup=NS(send=AsyncMock()))
        await feature.draw_voice(interaction, voice)
        self.assertEqual(channel.send.await_args.args[0], '<@41>가 당첨되었습니다!')
        self.assertEqual(winner.send.await_args.args[0], '아래 버튼을 눌러 내용을 작성하세요!')
        self.assertIsNone(feature.store.winner_event(None, 80, 42))
        dm = NS(guild_id=None, channel_id=200, user=winner, message=NS(id=80),
                response=NS(defer=AsyncMock(), send_modal=AsyncMock()), followup=NS(send=AsyncMock()))
        view = winner.send.await_args.kwargs['view']
        await view.enter.callback(dm)
        modal = dm.response.send_modal.await_args.args[0]
        self.assertEqual(modal.event_id, 1)
        await feature.submit(dm, modal.event_id, modal.result_id, modal.user_id, 'DM에서 작성')
        self.assertEqual(channel.send.await_args.kwargs['embed'].description, '<@41>\nDM에서 작성')
        self.assertIsNone(feature.store.winner_event(None, 80, 41))

    async def test_open_and_join_update_the_original_channel_post(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        message = NS(id=30, edit=AsyncMock())
        channel = NS(send=AsyncMock(return_value=message), get_partial_message=lambda _: message)
        feature = EventFeature(NS(add_view=lambda _: None, get_channel=lambda _: channel), db)
        response = NS(defer=AsyncMock(), send_message=AsyncMock())
        interaction = NS(id=(1000 << 22), guild_id=10, channel_id=20, channel=channel,
                         created_at=datetime.fromtimestamp(1420070401, tz=timezone.utc),
                         response=response, followup=NS(send=AsyncMock()),
                         message=message, user=NS(id=41, bot=False))
        with patch('events.time.time', return_value=1420070401):
            await feature.open(interaction, 2, 10)
            posted = channel.send.await_args.kwargs
            self.assertIsInstance(posted['view'], EntryView)
            self.assertIn('**신청자 수**\n0명', posted['embed'].description)
            await posted['view'].join.callback(interaction)
            self.assertIn('**신청자 수**\n1명', message.edit.await_args.kwargs['embed'].description)
            await posted['view'].join.callback(interaction)
            message.edit.assert_awaited_once()

    async def test_early_finish_and_single_winner_submission(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        lobby = NS(edit=AsyncMock())
        channel = NS(send=AsyncMock(side_effect=[NS(id=60), NS(id=70)]), get_partial_message=lambda _: lobby)
        bot = NS(add_view=lambda _: None, get_channel=lambda _: channel)
        feature = EventFeature(bot, db)
        feature.store.open_event(1, 10, 20, 30, 300, 3)
        feature.store.join(10, 30, 41, 100)
        interaction = NS(guild_id=10, channel_id=20, channel=channel, user=NS(id=41),
                         response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await feature.finish(interaction)
        self.assertEqual(feature.store.winners(1), [41])
        self.assertIsNone(feature.store.open_id(10, 20))
        self.assertEqual(channel.send.await_args.kwargs['content'], '<@41>')
        lobby.edit.assert_awaited_once()
        self.assertIsNone(feature.store.winner_event(10, 60, 42))

        interaction.user.id = 42
        await feature.submit(interaction, 1, 60, 41, '허용되지 않음')
        self.assertEqual(channel.send.await_count, 1)
        interaction.user.id = 41
        await feature.submit(interaction, 1, 60, 41, '첫 줄\n둘째 줄')
        self.assertEqual(channel.send.await_args.kwargs['embed'].description, '<@41>\n첫 줄\n둘째 줄')
        await feature.submit(interaction, 1, 60, 41, '중복 제출')
        self.assertEqual(channel.send.await_count, 2)


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.message = NS(edit=AsyncMock(), delete=AsyncMock())
        self.channel = NS(send=AsyncMock(), get_partial_message=lambda _: self.message)
        self.bot = NS(add_view=lambda _: None, get_channel=lambda _: self.channel, owner_id=99)
        self.feature = EventFeature(self.bot, self.db)
        self.store = self.feature.store
        self.store.open_event(1, 10, 20, 30, 100, 1)
        self.store.join(10, 30, 40, 50)
        self.not_found = lambda code: discord.NotFound(NS(status=404, reason='Not Found'), {'code': code})

    async def test_restart_with_deleted_channel(self):
        self.store.draw(1)
        self.bot.get_channel = lambda _: None
        self.bot.fetch_channel = AsyncMock(side_effect=self.not_found(10003))
        await self.feature.worker()
        await self.feature.worker()
        self.bot.fetch_channel.assert_awaited_once()
        self.assertEqual(EventStore(self.db).ready_events(200), [])
        self.assertEqual(self.store.entry_count(1), 0)

    async def test_deleted_lobby_before_announcement(self):
        self.message.edit.side_effect = self.not_found(10008)
        await self.feature.worker()
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.store.pending(), [])
        self.assertEqual(self.store.winners(1), [])

    async def test_channel_and_bulk_message_events(self):
        await self.feature.removed(20, {31, 32})
        self.assertEqual(self.store.open_id(10, 20), 1)
        await self.feature.removed(20, {30, 31})
        self.assertIsNone(self.store.open_id(10, 20))
        self.store.open_event(2, 10, 20, 32, 200, 1)
        await self.feature.removed(20)
        self.assertEqual(self.store.pending(), [])

    async def test_global_delete_limits_to_confirmed_pending_events(self):
        self.store.open_event(2, 11, 21, 31, 100, 1)
        self.store.draw(2)
        self.store.open_event(3, 12, 22, 32, 100, 1)
        ids = {row[0] for row in self.store.pending()}
        self.store.draw(3)
        self.store.set_result(3, 80)
        self.store.open_event(4, 13, 23, 33, 100, 1)
        self.assertEqual(await self.feature.delete_pending(ids), (2, 0))
        self.assertEqual(self.message.delete.await_count, 2)
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.store.entry_count(1), 0)
        self.assertEqual(self.store.open_id(13, 23), 4)
        self.assertEqual(self.db.execute('SELECT result_id FROM giveaway_events WHERE id=3').fetchone(), (80,))

    async def test_permission_failure_keeps_event(self):
        import discord
        self.message.edit.side_effect = discord.Forbidden(NS(status=403, reason='Forbidden'), 'blocked')
        with self.assertLogs('events', level='WARNING'):
            await self.feature.worker()
        self.assertEqual(self.store.ready_events(200), [1])
