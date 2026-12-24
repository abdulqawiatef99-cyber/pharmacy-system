"""The guard that keeps keys and the pharmacy's files out of the repository (scripts/check_secrets.py). It runs on every request and nothing had
tried it: a token of a newer shape passed it (24/12/2026). Every key here is invented, and put together only when the test runs, or the guard
would rightly refuse this file."""
import tempfile
import unittest
from pathlib import Path

from scripts import check_secrets

FILL = "A1b2C3d4" * 5


class TestTheGuard(unittest.TestCase):
    def said(self, text: str, name: str = "notes.txt") -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / name
            p.write_text(text, encoding="utf-8")
            return check_secrets.check([str(p)])

    def test_a_key_of_any_known_shape_is_refused(self):
        for head in ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "sk-ant-"):
            with self.subTest(head):
                said = self.said(f"token: {head}{FILL}")
                self.assertEqual(len(said), 1)
                self.assertNotIn(FILL, said[0], "the guard's own message must not print the key")
        self.assertEqual(len(self.said("gh" + "s_123456_" + FILL[:12] + "." + FILL[:12] + "-" + FILL[:12])), 1, "with other marks inside it")
        for kind in ("", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "):
            with self.subTest(kind):
                self.assertEqual(len(self.said("-----BEGIN " + kind + "PRIVATE KEY-----")), 1)
        self.assertEqual(len(self.said('pass' + 'word = "' + FILL + '"')), 1)

    def test_what_is_no_key_passes(self):
        for text in ("ghs_ is how a workflow's token begins", "github_pat_ is how the newer ones begin", 'password = "Owner-Pass-2026"', "a line of a program"):
            with self.subTest(text):
                self.assertEqual(self.said(text), [])

    def test_a_file_of_the_pharmacy_is_refused_by_its_kind(self):
        for name in ("sales.xlsx", "pharmacy.db", "scan.JPG", "stock.csv", "backup.zip", "update.pem"):
            with self.subTest(name):
                self.assertEqual(len(self.said("x", name)), 1)
        self.assertEqual(check_secrets.check(["app/web/icon.png"]), [])
