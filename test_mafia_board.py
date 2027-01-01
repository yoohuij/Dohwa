from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import mafia
from mafia_board import render_board


class PrivateBoard(TestCase):
    def test_personal_marks_and_paging(self):
        with TemporaryDirectory() as folder, patch.object(mafia, "DB_PATH", Path(folder) / "game.db"):
            state = dict(game_id="one", assignments={str(i): "mafia" for i in range(1, 11)},
                         names={str(i): str(i) for i in range(1, 11)}, alive=list(range(1, 11)))
            mafia.write_checklist(1, "one", 1, 3, "police")
            mafia.write_checklist(1, "one", 2, 3, "doctor")
            first, _, pages = mafia.board_rows(1, 1, state, 0)
            second = mafia.board_rows(1, 2, state, 0)[0]
            self.assertEqual((first[2][2], second[2][2]), ("police", "doctor"))
            self.assertIsNone(first[1][2])
            self.assertEqual(pages, 2)
            self.assertEqual(mafia.board_rows(1, 1, state, 1)[0][0][0], "10")
            mafia.mark_ghost(state, 3, "투표 사망")
            rows = mafia.board_rows(1, 1, state, 0)[0]
            self.assertEqual(rows[2][3], "투표 사망")
            self.assertEqual(render_board(rows).getvalue(), render_board(mafia.board_rows(1, 2, state, 0)[0]).getvalue())
            mafia.clear_checklists(1)
            self.assertFalse(mafia.read_checklist(1, "one", 1))
