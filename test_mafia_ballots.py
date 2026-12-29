import unittest
from unittest.mock import patch

import mafia


def game(count):
    ids = list(range(1, count + 1))
    return dict(alive=ids, assignments={str(i): "mafia" if i <= 2 else "citizen" for i in ids},
                votes={}, vote_id="vote", names={}, id="night", kill_votes={}, doctors={}, police=[])


class Ballots(unittest.TestCase):
    def test_split_and_agreement(self):
        state = game(12)
        state["kill_votes"] = {"1": [3], "2": [4]}
        with patch.object(mafia.random, "sample", return_value=[4]) as draw:
            self.assertEqual(mafia.resolve_kills(state), {4})
            draw.assert_called_once_with([3, 4], 1)
        state["kill_votes"]["2"] = [3]
        self.assertEqual(mafia.resolve_kills(state), {3})
        mafia.mark_ghost(state, 3, "사망")
        self.assertEqual(mafia.resolve_kills(state), set())

    def test_only_last_slot_is_random(self):
        state = game(20)
        state["assignments"]["3"] = "mafia"
        state["kill_votes"] = {"1": [4, 5], "2": [4, 6], "3": [4]}
        with patch.object(mafia.random, "sample", return_value=[6]) as draw:
            self.assertEqual(mafia.resolve_kills(state), {4, 6})
            draw.assert_called_once_with([5, 6], 1)

    def test_living_candidates(self):
        state = game(30)
        mafia.mark_ghost(state, 7, "이탈")
        state["ghosts"]["40"] = "관전"
        for kind in ("mafia", "police", "doctor"):
            modal = mafia.ActionModal(state, kind, 1)
            self.assertFalse({7, 40}.intersection(modal.page_ids))
        pages = [mafia.LiveVoteModal(state, 1, page) for page in (0, 1)]
        self.assertEqual([int(o.value) for m in pages for o in m.pick.options], state["alive"])
