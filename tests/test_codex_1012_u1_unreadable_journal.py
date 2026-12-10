"""Codex audit 2026-12-10, U1 (P1): an update journal that cannot be read must stop the start.

The journal says which database swap is half done. read_journal() answered "{}" for a journal that is
present but unreadable, so settled() said "nothing to do" and the program started on top of a half-swapped
database. Synthetic files only; nothing here touches a real installation.
"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import release_bootstrap as releases


class UnreadableJournal(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory(prefix="pharm-u1-")
        self.home = Path(self._tmp.name) / "code"
        self.home.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, text):
        releases.journal_path(self.home).write_text(text, encoding="utf-8")

    def test_a_half_written_journal_is_not_settled(self):
        self.write('{"state": "ready", "swaps": [')
        self.assertFalse(releases.settled(self.home),
                         "a journal that cannot be read was treated as 'no swap to finish'")

    def test_a_journal_that_is_not_an_object_is_not_settled(self):
        self.write('["ready", "swapped"]')
        self.assertFalse(releases.settled(self.home),
                         "a journal of the wrong shape was treated as 'no swap to finish'")

    def test_resuming_an_unreadable_journal_refuses_to_start(self):
        self.write("garbage")
        with self.assertRaises(releases.ReleaseError):
            releases.resume_journal(self.home)

    def test_reading_a_damaged_journal_never_pretends_it_is_empty(self):
        self.write("{")
        with self.assertRaises(releases.ReleaseError):
            releases.read_journal(self.home)

    def test_no_journal_at_all_is_still_a_normal_start(self):
        self.assertTrue(releases.settled(self.home))
        self.assertEqual(releases.resume_journal(self.home), "none")
        self.assertEqual(releases.read_journal(self.home), {})


if __name__ == "__main__":
    unittest.main()
