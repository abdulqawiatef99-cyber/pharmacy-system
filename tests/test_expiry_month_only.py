"""«العلبة المكتوب عليها شهر بس» (owner 23/12/2026; invented data only).

A box that shows a month and no day is sold to the last day of its month, and the seller reads one line in that month. By the
owner's switch it is stopped from the first of the month instead. One rule, read by every place that asks whether a lot is past
its date: were one of them left out, the shelf would say nine boxes and the sale none, and nobody would order the item again.
The lots end this month and the next, so nothing here depends on the day the tests run."""
import json
import re
from calendar import monthrange
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import alternatives, card, service as cat
from app.core import daily, people
from app.core.errors import ValidationFailed
from app.core.expiry_rules import MONTH_ONLY_KEY, last_day, month_stops_first
from app.db import new_id
from app.inventory import adjust, expired_bulk, hospital_store
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.procurement import clearance, purchase_plan, suppliers
from app.procurement.service import Procurement
from app.purchasing.service import Purchasing
from app.reports import distribution, expiry, service as reports
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase
from tests.test_expiry_printed_month import sell

ROOT = Path(__file__).resolve().parents[1]


def month_end(d):
    return d.replace(day=monthrange(d.year, d.month)[1])


class Shelf(APICase):
    def setUp(self):
        super().setUp()
        self.today = local_today()
        self.end = month_end(self.today)
        self.next = month_end(self.end + timedelta(days=1))
        CashDrawer(self.db).open(self.ctx, 0)
        self.month = self.box("Zanmonth Tab", self.end, "month")           # the box in question
        self.day = self.box("Zanday Tab", self.end, "day")                 # the same date, printed with its day
        self.later = self.box("Zanlater Tab", self.next, "month")
        self.http_login()

    def box(self, name, day, precision, owner="pharmacy"):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 1000, "min_stock": 2, "active_ingredient": "zaninol"})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, it, "X1", day.isoformat(), precision, owner=owner)
            if owner != "pharmacy":
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, batch_id=b, movement_type="purchase", unit_cost=Decimal("5"))
        return it

    def lot(self, it):
        return self.db.one("SELECT id FROM batches WHERE item_id=?", (it,))["id"]

    def switch(self, first, status=200):
        r = self.c.put("/api/settings/month-only-expiry", json={"stops_first": first}, headers=H)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def places(self, it):
        """{place: can the box still be sold there?}"""
        db, ctx, proc = self.db, self.ctx, Procurement(self.db)
        inv_id = Purchasing(db).create_manual(ctx)
        line = Purchasing(db).add_line(ctx, inv_id, {"item_id": it, "qty": 1}, None)["lines"][0]
        found = next(r for r in self.c.get("/api/items", params={"q": "Zan", "meta": 1}).json()["items"] if r["id"] == it)
        shown = card.card(db, ctx, it)
        plan = purchase_plan.plan(db, ctx)
        wanted = {r["item_id"]: r for r in plan["rows"]}
        lot = next(c for c in Counting(db)._lot_choices(ctx.org_id, ctx.branch_id, it))
        spread = next(r for r in distribution._collect(db, ctx, self.today, 2, 30)["items"] if r["name_en"] == shown["name_en"])
        out = {
            "sale": sell(self, it, self.today) == "sold",
            "search": (found["stock_qty"], found["expired_qty"], bool(found["nearest_expiry"])) == (9, 0, True),
            "card": (shown["stock_qty"], shown["expired_qty"]) == (9, 0),
            "alternatives": alternatives.rank(db, ctx, [dict(db.one("SELECT * FROM items WHERE id=?", (it,)))])[0]["stock_qty"] == 9,
            "stock": inv.stock_for_item(db, ctx, it, sellable_only=True)["total_qty"] == 9,
            "order, one item": proc._sellable(ctx, it) == (9, 0),
            "order, many": proc._sellable_many(ctx, [it])[it] == (9, 0),
            "not short": it not in {r["id"] for r in suppliers.shortages(db, ctx)},
            "clearance": it in clearance._lots(db, ctx, self.today),
            "purchase line": (line["item"].get("stock_qty", line.get("stock_qty")), line.get("expired_qty") or 0) != (0, 9),
            "not in the expired list": it not in {r["item_id"] for r in expiry.expiry_list(db, ctx, "expired")["rows"]},
            "near expiry": it in {r["item_id"] for r in expiry.expiry_list(db, ctx, "near", months=2)["rows"]},
            "not offered for zeroing": it not in {r["item_id"] for r in expired_bulk.candidates(db, ctx)["lots"]},
            "count": not lot["expired"],
            "surplus with no lot": not Counting(db)._has_expired_or_recalled_lot(ctx.org_id, it),
            "distribution": (spread["expired_lots"], spread["near_lots"]) == (0, 1),
        }
        if it in wanted:
            out["plan"] = wanted[it]["expired"] == 0
        return out


class TestTheSwitch(Shelf):
    def test_every_place_says_the_same(self):
        for it in (self.month, self.day, self.later):
            self.assertEqual({k for k, v in self.places(it).items() if not v}, set())
        self.assertEqual(self.switch(True), {"stops_first": True})
        self.assertEqual({k for k, v in self.places(self.month).items() if v}, set())
        for it in (self.day, self.later):                                   # a box with a day keeps its day; next month is next month
            self.assertEqual({k for k, v in self.places(it).items() if not v}, set())
        self.switch(False)
        self.assertEqual({k for k, v in self.places(self.month).items() if not v}, set())

    def test_the_figures_of_the_strip_the_report_the_home_and_the_notice(self):
        def seen():
            strip = reports.expiry_strip(self.db, self.ctx, 1)
            whole = expiry.expiry_overview(self.db, self.ctx, months=2)
            both = reports.stock_report(self.db, self.ctx, months=2)["expiring"]
            daily.run(self.db, self.today)
            state = daily._state(self.db, self.ctx.org_id)
            alert = [a["text"] for a in reports.home(self.db, self.ctx)["alerts"] if "انتهت صلاحيتها" in a["text"]]
            with self.db.transaction():
                self.db.execute("DELETE FROM org_settings WHERE key='daily_state'")
            return strip["expired"], whole["expired"]["lots"], whole["near"]["lots"], len(both), state["expired_count"], len(alert)
        self.assertEqual(seen(), (0, 0, 3, 3, 0, 0))
        self.switch(True)
        self.assertEqual(seen(), (1, 1, 2, 3, 1, 1))

    def test_the_stored_date_never_changes(self):
        before = [tuple(r) for r in self.db.all("SELECT * FROM batches ORDER BY id")]
        self.switch(True)
        self.switch(False)
        self.assertEqual([tuple(r) for r in self.db.all("SELECT * FROM batches ORDER BY id")], before)
        self.assertEqual([tuple(r) for r in self.db.all("SELECT before_json, after_json FROM audit_log WHERE action='settings.expiry_month_only' ORDER BY rowid")],
                         [('{"stops_first": false}', '{"stops_first": true}'), ('{"stops_first": true}', '{"stops_first": false}')])

    def test_the_notice_of_the_last_thirty_days_counts_to_the_last_day_it_may_be_sold(self):
        """By his switch next month's box stops with this month: the notice comes thirty days before that day, not before the printed one."""
        day = self.end - timedelta(days=20)
        for first, boxes in ((False, {self.month, self.day}), (True, {self.day, self.later})):
            with self.subTest(stops_first=first):
                self.switch(first)
                with self.db.transaction():
                    self.db.execute("DELETE FROM org_settings WHERE key='daily_state'")
                daily.run(self.db, day)
                self.assertEqual(set(daily._state(self.db, self.ctx.org_id)["soon_ids"]), {self.lot(i) for i in boxes})

    def test_the_day_before_its_month_it_is_sold_either_way(self):
        self.switch(True)
        self.assertEqual(sell(self, self.later, self.end), "sold")
        self.assertNotEqual(sell(self, self.later, self.end + timedelta(days=1)), "sold")
        self.switch(False)
        self.assertEqual((sell(self, self.later, self.next), sell(self, self.later, self.next + timedelta(days=1))), ("sold", "insufficient_stock"))

    def test_a_count_and_a_hand_adjustment_ask_for_the_reason_they_ask_for_an_expired_lot(self):
        for first, asks in ((False, False), (True, True)):
            self.switch(first)
            got = []
            c = Counting(self.db)
            sid = c.create(self.ctx, title=f"Z{first}")
            for do in (lambda: c.record(self.ctx, sid, item_id=self.month, qty=9, batch_id=self.lot(self.month)),
                       lambda: adjust.adjust(self.db, self.ctx, self.month, qty_delta=1, batch_id=self.lot(self.month), reason="found")):
                try:
                    do()
                    got.append(False)
                except ValidationFailed as e:
                    got.append(e.code in ("count_reason_required", "expired_stock_reason_required"))
            self.assertEqual(got, [asks, asks])
            c.cancel(self.ctx, sid)

    def test_the_hospitals_shelf_reads_the_same_rule(self):
        it = self.box("Zanhosp Tab", self.end, "month", owner="hospital")
        self.assertEqual([r["expired"] for r in hospital_store.stock(self.db, self.ctx)["rows"] if r["item_id"] == it], [False])
        self.switch(True)
        self.assertEqual([r["expired"] for r in hospital_store.stock(self.db, self.ctx)["rows"] if r["item_id"] == it], [True])

    def test_another_pharmacys_switch_is_not_ours(self):
        with self.db.transaction():
            other = new_id()
            self.db.execute("INSERT INTO organizations (id, name, org_type) VALUES (?, 'أخرى', 'pharmacy')", (other,))
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,'first')", (other, MONTH_ONLY_KEY))
        self.assertEqual((month_stops_first(self.db, other), month_stops_first(self.db, self.ctx.org_id)), (True, False))
        self.assertEqual({k for k, v in self.places(self.month).items() if not v}, set())

    def test_only_the_owner_and_only_yes_or_no(self):
        for bad in (None, "1", 1, "first"):
            self.switch(bad, 422)
        people.add_user(self.db, self.ctx, username="mgr", full_name="mgr", password="Staff-Pass-2026", role_code="manager")
        self.http_login("mgr", "Staff-Pass-2026")
        self.assertEqual(self.c.put("/api/settings/month-only-expiry", json={"stops_first": True}, headers=H).status_code, 403)
        self.assertFalse(month_stops_first(self.db, self.ctx.org_id))

    def test_no_second_rule_of_the_date(self):
        """A lot is compared with today through LAST_DAY (or last_day) alone; a later limit («near expiry») may use the date itself."""
        found = []
        for f in sorted((ROOT / "app").rglob("*.py")):
            for n, text in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"b\.expiry_date\s*(<|>=)\s*\?", text):
                    found.append(f"{f.relative_to(ROOT)}:{n}")
        self.assertEqual(found, [])

    def test_the_two_forms_of_the_rule_agree(self):
        for day, precision in (("2028-02-29", "month"), ("2028-02-29", "day"), ("2027-01-31", "month"), (None, None), ("2026-12-31", None)):
            row = {"expiry_date": day, "expiry_precision": precision}
            self.assertEqual(last_day(row, False), day)
            self.assertEqual(last_day(row, True), {"2028-02-29": "2028-01-31", "2027-01-31": "2026-12-31"}[day] if precision == "month" else day)


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot, codes] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  const out = {};
  await p.goto(base + '/#/users'); await p.reload();
  const f = p.locator('#moForm');
  await f.locator('input[value="last"]:checked').waitFor();
  if (shot) await f.screenshot({ path: shot + '-setting.png' });
  await f.locator('input[value="first"]').check();
  const [saved] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/api/settings/month-only-expiry') && r.request().method() === 'PUT'), f.locator('button').click()]);
  out.saved = await saved.json();
  await p.reload();
  await f.locator('input[value="first"]:checked').waitFor();
  await f.locator('input[value="last"]').check();
  await Promise.all([p.waitForResponse((r) => r.url().endsWith('/api/settings/month-only-expiry') && r.request().method() === 'PUT'), f.locator('button').click()]);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  for (const [i, code] of JSON.parse(codes).entries()) {
    await p.locator('#posQ').focus();
    await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
    await p.waitForFunction((n) => document.querySelectorAll('table.cart [data-minus]').length === n, i + 1);
  }
  out.lines = await p.locator('#posCart tbody tr').evaluateAll((rows) => rows.map((r) => [r.querySelector('.c-name b').textContent.trim(), r.innerText.includes('آخر شهر في صلاحيته: عرّف العميل')]));
  if (shot) await p.screenshot({ path: shot + '-sale.png' });
  out.over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})();
"""


@needs_browser
class TestScreens(Shelf):
    SHOT = ""

    def test_the_owner_chooses_and_the_seller_reads_the_line(self):
        codes = ["6221043010397", "6221025012345", "6221000000015"]
        for it, code in zip((self.month, self.day, self.later), codes):
            cat.add_barcode(self.db, self.ctx, it, code)
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.SHOT, json.dumps(codes))
        self.assertEqual((out["errors"], out["over"], out["saved"]), ([], 0, {"stops_first": True}))
        self.assertEqual(dict(out["lines"]), {"ZANMONTH TAB": True, "ZANDAY TAB": True, "ZANLATER TAB": False})
