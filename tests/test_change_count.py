"""The periodic count of the small change (app/finance/change_count.py, owner 22/12/2026).

What this file holds the program to: the difference is against the owner's target for each note; a count moves no
money and never touches the shift; the reminder is off until he chooses the days, and is worked out per drawer;
impossible counts are refused with nothing written; a saved count can never be changed.
"""
import sqlite3
from datetime import timedelta

from app.core import people
from app.core.clock import local_today
from app.core.errors import Conflict, DomainError, Forbidden, ValidationFailed
from app.finance import change_count as cc
from app.reports import service as reports
from app.sales import shift_tools
from app.sales.cash import CashDrawer
from dataclasses import replace
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

PW = "Staff-Pass-2026"
TARGET = {"10000": 20000, "5000": 10000, "2000": 0, "1000": 5000, "500": 2500, "coins": 1000}
# 3x100, 1x50, 0x20, 2x10, 5x5, 6 pounds and four quarters
COUNT = {"10000": 3, "5000": 1, "1000": 2, "500": 5, "100": 6, "25": 4}


class Base(APICase):
    def setUp(self):
        super().setUp()
        shift_tools.save_target(self.db, self.ctx, TARGET)

    def remind(self, ctx=None):
        return [a for a in reports.home(self.db, ctx or self.ctx)["alerts"] if a["link"] == "#/change-count"]


class TestCount(Base):
    def test_each_note_against_its_target(self):
        r = cc.record(self.db, self.ctx, COUNT, " قبل الزحمة ")
        self.assertEqual({x["key"]: x["diff"] for x in r["rows"]},
                         {"10000": 10000, "5000": -5000, "2000": 0, "1000": -3000, "500": 0, "coins": -300})
        self.assertEqual((r["total"], r["short"], r["extra"], r["note"]), (40200, 8300, 10000, "قبل الزحمة"))
        self.assertEqual(r["total"] - sum(TARGET.values()), r["extra"] - r["short"])

    def test_it_moves_no_money_and_needs_no_open_shift(self):
        cc.record(self.db, self.ctx, COUNT)
        drawer = CashDrawer(self.db)
        sid = drawer.open(self.ctx, 40000)
        before = drawer.summary(self.ctx, sid)
        cc.record(self.db, self.ctx, {"100": 0})
        self.assertEqual(drawer.summary(self.ctx, sid), before)
        for table in ("cash_movements", "money_movements"):
            self.assertEqual(self.db.one(f"SELECT count(*) c FROM {table}")["c"], 0)

    def test_an_old_count_keeps_the_target_it_was_made_against(self):
        cc.record(self.db, self.ctx, COUNT)
        shift_tools.save_target(self.db, self.ctx, {**TARGET, "10000": 90000})
        old = cc.state(self.db, self.ctx)["history"][0]
        self.assertEqual((old["rows"][0]["target"], old["short"]), (20000, 8300))

    def test_impossible_counts_are_refused_and_write_nothing(self):
        for bad in ({}, {"20000": 1}, {"700": 1}, {"100": -1}, {"100": 1.5}, {"100": "x"}, None, [1]):
            with self.subTest(bad=bad):
                self.assertRaises(ValidationFailed, cc.record, self.db, self.ctx, bad)
        self.assertRaises(ValidationFailed, cc.record, self.db, self.ctx, COUNT, 5)
        self.assertRaises(Conflict, cc.record, self.db, replace(self.ctx, register_id=None), COUNT)
        self.assertEqual(self.db.one("SELECT count(*) c FROM change_counts")["c"], 0)

    def test_a_saved_count_is_never_changed(self):
        cc.record(self.db, self.ctx, COUNT)
        for sql in ("UPDATE change_counts SET total=0", "DELETE FROM change_counts"):
            with self.assertRaises(sqlite3.Error), self.db.transaction():
                self.db.execute(sql)

    def test_the_owner_hears_about_a_shortage_only(self):
        n = "SELECT count(*) c FROM notifications WHERE kind='change_count_short'"
        cc.record(self.db, self.ctx, {"10000": 2, "5000": 2, "1000": 5, "500": 5, "100": 10})
        self.assertEqual(self.db.one(n)["c"], 0)
        cc.record(self.db, self.ctx, COUNT)
        self.assertEqual(self.db.one(n)["c"], 1)


class TestReminder(Base):
    def age(self, days):
        """The last count as if it was made `days` ago (the table itself never lets a row change)."""
        from unittest.mock import patch
        return patch.object(cc, "local_today", lambda: local_today() + timedelta(days=days))

    def test_off_until_chosen_then_due_until_counted_then_due_again(self):
        self.assertEqual(self.remind(), [])
        cc.set_every_days(self.db, self.ctx, 2)
        self.assertEqual(len(self.remind()), 1)                       # never counted: due now
        cc.record(self.db, self.ctx, COUNT)
        self.assertEqual(self.remind(), [])
        with self.age(1):
            self.assertIsNone(cc.due(self.db, self.ctx))
        with self.age(2):
            self.assertEqual(cc.due(self.db, self.ctx)["late_days"], 0)
        with self.age(5):
            self.assertEqual(cc.due(self.db, self.ctx)["late_days"], 3)
        cc.set_every_days(self.db, self.ctx, 0)
        with self.age(90):
            self.assertIsNone(cc.due(self.db, self.ctx))

    def test_only_a_manager_sets_it_and_only_who_counts_is_reminded(self):
        people.add_user(self.db, self.ctx, username="asst", full_name="منى", password=PW, role_code="assistant")
        a = self.login("asst", PW)
        self.assertRaises(Forbidden, cc.set_every_days, self.db, a, 1)
        for bad in (-1, 31, 1.5, "2", True, None):
            self.assertRaises(ValidationFailed, cc.set_every_days, self.db, self.ctx, bad)
        cc.set_every_days(self.db, self.ctx, 1)
        self.assertEqual(len(self.remind(a)), 1)
        self.assertEqual(self.remind(replace(self.ctx, register_id=None)), [])   # a phone with no drawer
        people.set_exception(self.db, self.ctx, a.user_id, "cash.close", "deny")
        a = self.login("asst", PW)
        self.assertEqual(self.remind(a), [])
        self.assertRaises(DomainError, cc.record, self.db, a, COUNT)
        self.assertRaises(DomainError, cc.state, self.db, a)

    def test_a_damaged_setting_is_off(self):
        for v in ("x", "[]", "{}", '{"every_days": "2"}', '{"every_days": 900}'):
            with self.db.transaction():
                self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                                " DO UPDATE SET value=excluded.value", (self.ctx.org_id, cc.KEY, v))
            self.assertEqual(cc.every_days(self.db, self.ctx.org_id), 0, v)

    def test_one_key_records_one_count_over_http(self):
        self.http_login()
        ids = {self.c.post("/api/cash/change-count", json={"denominations": COUNT},
                           headers={**H, "Idempotency-Key": "cc-key-0001"}).json()["id"] for _ in range(2)}
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.c.post("/api/cash/change-count/days", json={"every_days": 7}, headers=H).json(), {"every_days": 7})
        got = self.c.get("/api/cash/change-count").json()
        self.assertEqual((len(got["history"]), got["every_days"], got["due"]), (1, 7, None))


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shots] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('pageerror', (e) => { out.error = e.message; });
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 390, height: 844 });
  await p.goto(base + '/#/home');
  await p.click('a[href="#/change-count"]');
  await p.waitForSelector('#ccForm');
  await p.fill('[data-cc="10000"]', '3');
  await p.click('#ccForm button');
  await p.waitForSelector('#toast:not([hidden])');
  out.refused = await p.locator('#toast').innerText();
  for (const [d, n] of [['5000', 1], ['2000', 0], ['1000', 2], ['500', 5], ['100', 6], ['50', 0], ['25', 4]]) await p.fill(`[data-cc="${d}"]`, String(n));
  out.total = await p.locator('#ccTotal').innerText();
  out.fifty = await p.locator('[data-cc-diff="5000"]').innerText();
  out.coins = await p.locator('[data-cc-diff="coins"]').innerText();
  await p.click('#ccForm button');
  await p.waitForSelector('#ccAdvice h3');
  out.advice = await p.locator('#ccAdvice').innerText();
  out.due = await p.locator('text=حان موعد عدّ الفكة').count();
  out.wide = await p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (shots) await p.screenshot({ path: shots + '/cc-390.png', fullPage: true });
  await p.setViewportSize({ width: 1366, height: 768 });
  if (shots) await p.screenshot({ path: shots + '/cc-1366.png', fullPage: true });
  await p.goto(base + '/#/shift');
  await p.waitForSelector('#shChangeDue', { state: 'attached' });
  out.onShift = await p.locator('a[href="#/change-count"]').innerText();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e.message); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Base):
    def test_from_the_reminder_to_what_to_bring(self):
        import os
        cc.set_every_days(self.db, self.ctx, 1)
        CashDrawer(self.db).open(self.ctx, 40000)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, os.environ.get("STM_SHOT_DIR", ""))
        self.assertNotIn("error", out)
        self.assertIn("50 جنيه", out["refused"])               # an empty box is not a zero
        self.assertEqual(out["total"], "402.00")
        self.assertIn("50.00", out["fifty"])
        self.assertIn("3.00", out["coins"])
        for part in ("50 جنيه × 1 = 50.00", "10 جنيه × 3 = 30.00", "100 جنيه × 1 = 100.00", "الزائد"):
            self.assertIn(part, out["advice"])
        self.assertEqual((out["due"], out["wide"], out["onShift"]), (0, 0, "عدّ الفكة"))
