import sqlite3
import unittest

from activity_stats import ActivityStats, DAY


class ActivityStatsTests(unittest.TestCase):
    def test_totals_survive_pruning_and_recent_windows_are_guild_scoped(self):
        with sqlite3.connect(':memory:') as db:
            stats = ActivityStats(db)
            now = 20 * DAY + 30
            for days in (0, 2, 8, 15):
                at = now - days * DAY
                stats.message((1, 2), at)
                stats.voice({(1, 2)}, at, 60)
            stats.message((2, 2), now)
            stats.prune(now)
            reopened = ActivityStats(db)
            summary = reopened.summary(1, 2, now)
            self.assertEqual((summary.messages, summary.voice_seconds), (4, 240))
            self.assertEqual(summary.recent_messages, (1, 2, 3))
            self.assertEqual(summary.recent_voice, (60, 120, 180))
            self.assertEqual(reopened.summary(2, 2, now).recent_messages, (1, 1, 1))

    def test_voice_intervals_are_split_across_minutes(self):
        with sqlite3.connect(':memory:') as db:
            stats = ActivityStats(db)
            stats.voice({(1, 2)}, 65, 10)
            rows = db.execute('SELECT minute, voice_seconds FROM profile_activity_minutes ORDER BY minute').fetchall()
            self.assertEqual(rows, [(0, 5), (1, 5)])
