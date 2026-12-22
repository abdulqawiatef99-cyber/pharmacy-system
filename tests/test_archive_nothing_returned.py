"""An old sale line of which nothing came back is not a return, however the export wrote it: the text 0, the text 0.0000,
the number 0, an empty text, or nothing at all. The archive keeps a value as text, and the text "0" is not empty: every
line went through the reading of a return, and the plan's first read of a long archive took three times as long.
Invented data only."""
import json
import os
import sqlite3
import stat
from contextlib import closing
from unittest import mock

from app.dataimport import estock_history as eh
from app.dataimport.estock_units import SoldUnits
from app.procurement import demand
from app.procurement import purchase_plan as pp
from tests.test_estock_sold_unit import BOX, SACHET, TODAY, Case, archive, back, sale

LINES = '"e_Branches_sales_details"'


class TestNothingReturned(Case):
    def test_the_plan_is_the_same_and_only_a_real_return_is_read_as_one(self):
        t = archive()
        for m in range(1, 11):                                                         # sold every month: in the plan
            sale(t, 100 + m, 10, 5, SACHET, "12.0000", at=f"2026-{m:02d}-10T10:00:00.000")
            sale(t, 200 + m, 10, 2, BOX, "288.0000", at=f"2026-{m:02d}-20T10:00:00.000")
        sale(t, 300, 10, 6, SACHET, "12.0000", at="2026-10-21T10:00:00.000", back_amount="2", back_unit_change="24")
        sale(t, 301, 10, 7, SACHET, "12.0000", at="2026-10-22T10:00:00.000")           # and one by a paper of its own
        back(t, 301, 10, 3, "36.0000")
        self.months(t)
        path = eh.archive_path(self.db)
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        with closing(sqlite3.connect(path)) as con, con:
            kept = con.execute(f"SELECT rowid FROM {LINES} WHERE back_amount='2'").fetchone()[0]
            con.execute(f"ALTER TABLE {LINES} DROP COLUMN back_amount")                # a column that keeps a number a number
            con.execute(f"ALTER TABLE {LINES} ADD COLUMN back_amount")
        answers, returns = {}, {}
        for way in ("0", "0.0000", 0, "", None):
            with closing(sqlite3.connect(path)) as con, con:
                con.execute(f"UPDATE {LINES} SET back_amount=CASE WHEN rowid=? THEN '2' ELSE ? END", (kept, way))
                self.assertEqual(con.execute(f"SELECT count(*) FROM {LINES} WHERE back_amount IS ?", (way,)).fetchone()[0], 46)
            demand._cache.clear()
            with mock.patch.object(SoldUnits, "invoice", autospec=True, side_effect=SoldUnits.invoice) as read:
                plan = pp.plan(self.db, self.ctx, today=TODAY, scope="all")
            plan.pop("timings_ms")
            answers[repr(way)] = json.dumps(plan, ensure_ascii=False)
            returns[repr(way)] = sum(len(c.args[1]) for c in read.call_args_list)
        row = next(r for r in plan["rows"] if r["code"] == "200")
        self.assertEqual(row["units"][-2:], [5 + 48, 5 + 48 + (6 - 2) + (7 - 3)])      # September and October
        self.assertEqual(len(set(answers.values())), 1, "the plan's answer depends on how a zero is written")
        self.assertEqual(returns, dict.fromkeys(returns, 2))                           # the two lines that had a return
