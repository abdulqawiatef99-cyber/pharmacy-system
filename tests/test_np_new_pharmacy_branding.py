"""A copy handed to another pharmacy carries no owner branding (docs/SECOND_PHARMACY.md §2 item 2).

The installer's publisher and the program's own example texts name the product, not the owner's
pharmacy. The pharmacy name, the owner's name and the receipt title are entered on the setup screen at
the pharmacy itself, so nothing in a build from main needs to say whose pharmacy made the program.

New-pharmacy behaviour is structural, not a setting: the installer ships the repository's tracked files
only (no database), and the first run opens the setup screen. This test guards the branding half.
No real data."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNER_NAMES = ("Abdelkawy", "Abdul Qawi", "عبد القوي")


def text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def lines_with(body: str, names) -> list:
    """The lines that name the owner, as line number and first 60 characters (a failure stays readable)."""
    return [(n, line.strip()[:60]) for n, line in enumerate(body.splitlines(), 1)
            if any(name in line for name in names)]


class NoOwnerBrandingInACopyForAnotherPharmacy(unittest.TestCase):
    def test_installer_publisher_is_the_product(self):
        iss = text("installer/pharmacy.iss")
        self.assertEqual(lines_with(iss, OWNER_NAMES), [])
        self.assertIn("AppPublisher=منصة الصيدلية", iss)

    def test_program_examples_are_generic(self):
        js = text("app/web/app.js")
        self.assertEqual(lines_with(js, OWNER_NAMES), [])
        # the setup screen asks the pharmacy for its own names, with a generic example
        self.assertIn('placeholder="مثال: صيدلية الشفاء"', js)
        self.assertIn('placeholder="مثال: د. أحمد محمود"', js)

    def test_no_database_is_shipped(self):
        for base in (ROOT, ROOT / "app", ROOT / "tests" / "fixtures", ROOT / "scripts"):
            for path in base.glob("*"):
                self.assertNotIn(path.suffix.lower(), (".db", ".sqlite", ".sqlite3"), str(path))


if __name__ == "__main__":
    unittest.main()
