"""What he reads is day/month/year (owner 05/12), in the sentences the server writes too; what is stored stays as it is.

Half of the screens still showed 2026-12-22 (the suppliers, the shift, the notifications, the reports) and the other half
22/12/2026: on a phone the first broke over two lines. (manager's review of the screens, 22/12/2026)"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import unittest
from datetime import datetime
from pathlib import Path

from app.core import messages
from app.inventory.counting import Counting
from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import needs_node
from tests.test_cashier_acceptance import Base

APP = Path(__file__).resolve().parents[1] / "app"
JS = (APP / "web" / "app.js").read_text(encoding="utf-8")


class TestTheSentencesOfTheServer(unittest.TestCase):
    def test_a_stored_day_is_written_day_first_and_named_by_its_month_in_english(self):
        text = messages.msg("hikma.claim_issued", start="2026-02-01", end="2026-02-28", total="10.00")
        self.assertIn("01/02/2026", text)
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}")
        english = messages.translate(text)
        self.assertIn("01 Feb 2026", english)
        self.assertNotIn("01/02/2026", english)
        self.assertIn("01 Feb 2026", messages.msg_en("hikma.claim_issued", start="2026-02-01", end="2026-02-28", total="10.00"))

    def test_no_arabic_sentence_carries_a_stored_day(self):
        """The notifications, the reminder a customer gets on WhatsApp and the reasons of the plan said 2026-12-22: the scan reads
        every Arabic f-string of the program, for a value that is a stored day and went through no helper."""
        raw = re.compile(r"expiry_date'\]|lot_expiry|\['(?:due|since|day|date|spent_on|invoice_date|as_of|\w+_at)'\]|'(?:expiry|due|since|date)', ''\)"
                         r"|^(?:due|iso|day|month|period|today)$|\[:(?:7|10|16)\]|isoformat\(\)")
        helped = re.compile(r"day_read|month_read|moment_read|_dmy\(|_when\(|_local\(|fmt_month\(|^t\(")
        found = []
        for path in sorted(APP.rglob("*.py")):
            if "dataimport" in path.parts:                   # the one-time move from E-Stock writes its own review files
                continue
            for text in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(text, ast.JoinedStr) and re.search("[\u0600-\u06ff]", ast.unparse(text)):
                    said = [ast.unparse(v.value) + (ast.unparse(v.format_spec) if v.format_spec else "") for v in text.values if isinstance(v, ast.FormattedValue)]
                    found += [f"{path.name}:{text.lineno} {x}" for x in said if raw.search(x) and not helped.search(x) and "%d/%m/%Y" not in x]
        self.assertEqual([x for x in found if not x.startswith("counting.py") or "today.isoformat()" not in x], [])   # yesterday's name of the daily count

    def test_what_is_not_a_day_is_left_alone(self):
        for value in ("P20261221-10", "2026-12-05T10:00:00Z", "2026-1", 5, None, ""):
            self.assertEqual(messages.day_read(value), value)
        self.assertEqual(messages.moment_read("2026-02-01T13:20:05"), "01/02/2026 13:20")
        self.assertEqual(messages.month_read("2026-02"), "02/2026")


class TestTheScreens(unittest.TestCase):
    def test_no_screen_writes_a_stored_day_or_moment_as_it_is(self):
        """dayOf() gives the stored form, for a comparison or a file: on a screen it goes through dayDmy() or stamp()."""
        self.assertNotRegex(JS, r"esc\(dayOf\(|\[r\.supplier, dayOf\(|esc\(String\([\w.]+\)\.slice\(0, 10\)\)|esc\([\w.]+\.slice\(0, 1[06]\)")
        self.assertRegex(JS, r"const stamp = \(iso\) => \(iso \? `\$\{dayDmy\(iso\)\} \$\{hhmm\(iso\)\}`")
        names = ("day|day_date|date|month|period|expiry|as_of|since|from|to|due|refill_due|spent_on|first_day|last_day|last_date|last_paid|last_invoice|last_purchase"
                 "|last_bought|last_sold|invoice_date|expiry_date|nearest_expiry|shortage_at|next_refill")
        raw = [JS[m.start() - 50:m.end()] for m in re.finditer(rf"(?:esc\(|\$\{{)[\w.]+\.(?:{names})(?: \|\| [^)}}]*)?[)}}]", JS)
               if not re.search(r"""(?:data-[\w-]+|value|&\w+|from|to)=["']?(?:\$\{)?$|near\|$""", JS[:m.start()][-22:])        # a button's data and an address
               and "p.expiry" not in m[0]]                                                      # words, not a day
        self.assertEqual(raw, [])
        self.assertNotIn("r.supplier_name, r.invoice_date", JS)        # the search box joins its parts itself
        # the line under a title, on paper and in the file
        self.assertEqual(re.findall(r"subtitle: (?:isoDay\(|today\b)[^,]*|(?:إلى|يوم|شهر) \$\{(?:today|month|day)\}", JS), [])

    def test_no_screen_writes_a_month_year_first(self):
        """The month on the box is 05/2027: on the sale's page, the movements of an item and the lots of a return it was 2027-05."""
        year_first = [JS[m.start() - 60:m.end()] for m in re.finditer(r"\.slice\(0, 7\)", JS)
                      if "expiry" in JS[m.start() - 30:m.start()] and not re.search(r"dmy\(|expMonth\(|expRaw", JS[m.start() - 130:m.start()])]
        self.assertEqual(year_first, [])

    @needs_node
    def test_an_english_screen_names_the_month(self):
        """Its reader takes 07/12/2026 for 12 July. Every text of the page passes here, a cell with nothing but the day too."""
        said = {"07/12/2026": "07 Dec 2026", " 31/01/2027 ": " 31 Jan 2027 ", "موعده يوم 07/12/2026": None, "12/2026": None, "07/13/2026": None,
                "10/07/12/2026": None, "2026-12-07": None}
        r = subprocess.run([shutil.which("node"), str(APP.parent / "tests" / "i291_tr.js"), str(APP.parent), json.dumps([*said, "من 01/02/2026 إلى 07/12/2026"])],
                           capture_output=True, text=True, check=True)
        got = {k: v and v.replace("\u00a0", " ") for k, v in json.loads(r.stdout).items()}
        self.assertIn("07 Dec 2026", got.pop("موعده يوم 07/12/2026"))
        self.assertEqual(got.pop("من 01/02/2026 إلى 07/12/2026"), "from 01 Feb 2026 to 07 Dec 2026")
        self.assertEqual(got, {k: v for k, v in said.items() if "موعده" not in k})

    def test_the_dictionary_shows_no_day_with_slashes(self):
        """«e.g. 26/11/2026» in the refusal of a day would turn into 26 Nov 2026, which the field does not take."""
        english = (APP / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'": "[^"\n]*\d\d/\d\d/\d{4}[^"\n]*"', english), [])

    def test_a_file_gets_the_stored_moment(self):
        """In Excel the column is sorted, so the export writes the moment itself (owner 05/12)."""
        self.assertEqual([l for l in JS.splitlines() if re.search(r"rows: .*\b(stamp|hhmm)\(", l)], [])


class TestTheSmallDailyCount(Base):
    def test_it_is_named_day_first_and_opened_once_a_day(self):
        from app.sales.service import local_today
        c = Counting(self.db)
        sid = c.create_daily(self.ctx)
        title = self.db.one("SELECT title FROM count_sessions WHERE id=?", (sid,))["title"]
        self.assertEqual(title, f"جرد يومي صغير {local_today():%d/%m/%Y}")
        with self.assertRaises(Exception) as again:
            c.create_daily(self.ctx)
        self.assertEqual(again.exception.code, "daily_open")
        with self.db.transaction():              # one opened today by the program before this update
            self.db.execute("UPDATE count_sessions SET title=? WHERE id=?", (f"جرد يومي صغير {local_today().isoformat()}", sid))
        with self.assertRaises(Exception) as again:
            c.create_daily(self.ctx)
        self.assertEqual(again.exception.code, "daily_open")


if __name__ == "__main__":
    unittest.main()
