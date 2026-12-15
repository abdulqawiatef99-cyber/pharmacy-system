"""Review 14/12/2026, F2 and F3 (owner 14/12: a solution for near expiry).
F2: stock with no expiry date was outside every expiry list, and no list said so.
F3: the two lists stopped at 500 lots, and nothing gave the months one by one.
`app/reports/expiry.py` is the whole shelf: expired apart, one block per coming month, stock with no expiry date
under its own name, totals over every row, and lists read a page at a time that always say how many rows exist.
Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import staff_ui
from app.core.errors import Forbidden, ValidationFailed
from app.inventory import service as inv
from app.reports import expiry as exp
from app.reports import service as rep
from tests.helpers import OWNER_PW, DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 14)


class Shelf:
    def item(self, name, price=100, pack=1, is_drug=1, hidden=0):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": price})
        with self.db.transaction():
            self.db.execute("UPDATE items SET is_drug=?, hidden=? WHERE id=?", (is_drug, hidden, it))
        return it

    def stock(self, item, batch_no, expiry, qty=1, cost="1", ctx=None, owner=None):
        ctx = ctx or self.ctx
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, ctx, item, batch_no, expiry)
            if owner:
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal(cost) if cost is not None else None)
        return b

    def overview(self, **kw):
        return exp.expiry_overview(self.db, self.ctx, today=TODAY, **{"months": 6, **kw})

    def rows(self, group, **kw):
        return exp.expiry_list(self.db, self.ctx, group, today=TODAY, **{"months": 6, **kw})


class TestNoExpiryGroup(Shelf, DBTestCase):
    """F2: before this module the two kinds of stock below were on no expiry list at all."""

    def test_the_short_lists_still_leave_it_out_and_the_new_group_names_it(self):
        a = self.item("Synthetic Aspirin 75")
        self.stock(a, None, None, qty=5)                    # received with no lot and no date
        self.stock(a, "LOT-ONLY", None, qty=3)              # a lot number, but an empty date
        self.assertEqual(rep.stock_report(self.db, self.ctx, today=TODAY)["expiring"], [])     # the blind spot
        o = self.overview()
        self.assertEqual((o["no_expiry"]["lots"], o["no_expiry"]["items"], o["no_expiry"]["qty"]), (2, 1, 8))
        self.assertEqual(o["no_expiry"]["value"], 800)
        got = self.rows("no_expiry")
        self.assertEqual(got["total"], 2)
        self.assertEqual(sorted((r["batch_no"] or "", r["batch_id"] is None, r["qty"]) for r in got["rows"]),
                         [("", True, 5), ("LOT-ONLY", False, 3)])
        self.assertTrue(all(r["expiry_date"] is None and r["days_left"] is None for r in got["rows"]))

    def test_drugs_are_counted_apart_and_listed_first(self):
        drug, unknown, other = self.item("Zeta Drug"), self.item("Mid Unknown", is_drug=None), \
            self.item("Alpha Shampoo", is_drug=0)
        for it in (drug, unknown, other):
            self.stock(it, None, None, qty=2)
        o = self.overview()["no_expiry"]
        self.assertEqual((o["lots"], o["drug_lots"], o["drug_items"]), (3, 2, 2))     # not marked = treated as a drug
        names = [r["name_en"] for r in self.rows("no_expiry")["rows"]]
        self.assertEqual(names, ["Mid Unknown", "Zeta Drug", "Alpha Shampoo"])

    def test_dated_stock_is_not_in_the_group_and_an_emptied_balance_neither(self):
        a = self.item("Synthetic Dated")
        self.stock(a, "D1", "2027-02-28", qty=4)
        b = self.item("Synthetic Emptied")
        self.stock(b, None, None, qty=2)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=b, qty_delta=-2, batch_id=None, movement_type="adjustment",
                              unit_cost=Decimal("1"))
        self.assertEqual(self.overview()["no_expiry"]["lots"], 0)
        self.assertEqual(self.rows("no_expiry")["rows"], [])

    def test_the_same_filters_as_the_strip(self):
        hidden, hosp, mine = self.item("Hidden One", hidden=1), self.item("Hospital One"), self.item("Mine One")
        self.stock(hidden, None, None)
        self.stock(hosp, "H1", None, owner="hospital")
        self.stock(mine, None, None)
        self.assertEqual(self.overview()["no_expiry"]["lots"], 2)            # the owner sees the hidden item
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertEqual(exp.expiry_overview(self.db, blind, today=TODAY, months=6)["no_expiry"]["lots"], 1)
        _, other = self.second_tenant()
        self.assertEqual(exp.expiry_overview(self.db, other, today=TODAY, months=6)["no_expiry"]["lots"], 0)
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)", ("br2", self.ctx.org_id, "فرع تاني"))
        self.assertEqual(exp.expiry_overview(self.db, replace(self.ctx, branch_id="br2"), today=TODAY,
                                             months=6)["no_expiry"]["lots"], 0)


class TestMonthByMonth(Shelf, DBTestCase):
    def test_every_month_of_the_view_is_there_with_its_own_totals(self):
        a = self.item("Synthetic Monthly", price=1000, pack=2)
        self.stock(a, "X0", "2026-12-10", qty=2)            # already expired: its own list, not December's block
        self.stock(a, "M0", "2026-12-31", qty=4)
        self.stock(a, "M2A", "2027-02-10", qty=2)
        self.stock(a, "M2B", "2027-02-28", qty=6)
        self.stock(a, "M6", "2027-06-30", qty=2)            # the end of the sixth month: inside the view
        self.stock(a, "M7", "2027-07-01", qty=2)            # the day after: outside
        o = self.overview()
        self.assertEqual(o["until"], "2027-06-30")
        self.assertEqual([m["month"] for m in o["by_month"]],
                         ["2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05", "2027-06"])
        by = {m["month"]: m for m in o["by_month"]}
        self.assertEqual((by["2026-12"]["lots"], by["2026-12"]["qty"], by["2026-12"]["value"]), (1, 4, 2000))
        self.assertEqual((by["2027-01"]["lots"], by["2027-01"]["value"]), (0, 0))      # an empty month says 0
        self.assertEqual((by["2027-02"]["lots"], by["2027-02"]["qty"], by["2027-02"]["value"]), (2, 8, 4000))
        self.assertEqual(by["2027-06"]["lots"], 1)
        self.assertEqual((o["expired"]["lots"], o["expired"]["qty"]), (1, 2))
        self.assertEqual((o["near"]["lots"], o["near"]["qty"], o["near"]["value"]), (4, 14, 7000))
        self.assertEqual(sum(m["lots"] for m in o["by_month"]), o["near"]["lots"])
        self.assertEqual(sum(m["value"] for m in o["by_month"]), o["near"]["value"])

    def test_a_month_can_be_opened_alone_and_the_expired_list_is_separate(self):
        a = self.item("Synthetic Monthly")
        self.stock(a, "X0", "2026-12-13")
        self.stock(a, "T0", "2026-12-14")                   # ends today: still sellable today, so not expired
        self.stock(a, "M2A", "2027-02-10")
        self.stock(a, "M2B", "2027-02-28")
        self.assertEqual([r["batch_no"] for r in self.rows("expired")["rows"]], ["X0"])
        self.assertEqual([r["batch_no"] for r in self.rows("near", month="2027-02")["rows"]], ["M2A", "M2B"])
        self.assertEqual([r["batch_no"] for r in self.rows("near")["rows"]], ["T0", "M2A", "M2B"])
        self.assertEqual(self.rows("near", month="2027-03")["rows"], [])
        self.assertEqual(self.rows("expired")["rows"][0]["days_left"], -1)

    def test_the_view_follows_the_owners_months_when_none_is_asked(self):
        a = self.item("Synthetic Monthly")
        self.stock(a, "M1", (date.today() + timedelta(days=20)).isoformat())
        staff_ui.save(self.db, self.ctx, {"expiry_months": 2})
        o = exp.expiry_overview(self.db, self.ctx)
        self.assertEqual((o["months"], len(o["by_month"])), (2, 3))
        self.assertEqual(o["until"], exp.horizon_end(date.today(), 2).isoformat())

    def test_the_end_of_the_view_is_a_month_end_across_a_year(self):
        self.assertEqual(exp.horizon_end(date(2026, 12, 14), 6), date(2027, 6, 30))
        self.assertEqual(exp.horizon_end(date(2026, 8, 31), 6), date(2027, 2, 28))
        self.assertEqual(exp.horizon_end(date(2027, 1, 1), 1), date(2027, 2, 28))

    def test_value_at_cost_only_for_who_may_see_costs_and_a_missing_cost_is_said(self):
        a, b = self.item("Synthetic Costed", price=1000), self.item("Synthetic Costless", price=1000)
        self.stock(a, "C1", "2027-02-28", qty=3, cost="2.50")
        self.stock(b, "C2", "2027-02-28", qty=3, cost=None)
        m = {x["month"]: x for x in self.overview()["by_month"]}["2027-02"]
        self.assertEqual((m["value_cost"], m["no_cost_lots"]), (750, 1))
        rows = {r["batch_no"]: r for r in self.rows("near", month="2027-02")["rows"]}
        self.assertEqual((rows["C1"]["value_cost"], rows["C2"]["value_cost"]), (750, None))
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"})
        o = exp.expiry_overview(self.db, blind, today=TODAY, months=6)
        self.assertFalse(o["with_cost"])
        self.assertNotIn("value_cost", o["by_month"][2])
        self.assertNotIn("value", o["by_month"][2])          # a group's money total goes with the costs
        self.assertNotIn("value", o["no_expiry"])
        self.assertEqual(o["by_month"][2]["lots"], 2)        # the counts stay
        self.assertNotIn("value_cost", exp.expiry_list(self.db, blind, "near", today=TODAY, months=6)["rows"][0])


class TestNothingIsCut(Shelf, DBTestCase):
    """F3: 501 lots in the sixth month. The short list drops one and says so; here every lot is counted and read."""

    def test_501_lots_in_month_six_are_all_counted_and_all_read(self):
        a = self.item("Synthetic Many Lots")
        n = rep.EXPIRY_ROWS + 1
        with self.db.transaction():
            for i in range(n):
                b = inv.get_or_create_batch(self.db, self.ctx, a, f"L{i:04d}", "2027-06-30")
                inv.post_movement(self.db, self.ctx, item_id=a, qty_delta=1, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("1"))
        short = rep.stock_report(self.db, self.ctx, today=TODAY, months=7)
        self.assertEqual((len(short["expiring"]), short["expiry_cut"]), (rep.EXPIRY_ROWS, ["near_expiry"]))
        o = self.overview()
        self.assertEqual(o["by_month"][-1]["lots"], n)
        self.assertEqual(o["near"]["lots"], n)
        seen, offset, pages = [], 0, 0
        while True:
            page = self.rows("near", offset=offset, limit=200)
            self.assertEqual(page["total"], n)
            seen += [r["batch_no"] for r in page["rows"]]
            pages += 1
            if not page["has_more"]:
                break
            offset += len(page["rows"])
        self.assertEqual(pages, 3)
        self.assertEqual(len(seen), n)
        self.assertEqual(len(set(seen)), n)                 # no lot twice, no lot missing: the order is stable

    def test_a_page_that_is_not_a_page_is_refused(self):
        for kw in ({"offset": -1}, {"limit": 0}, {"limit": exp.PAGE_MAX + 1}, {"limit": True}, {"offset": 1.5}):
            with self.assertRaises(ValidationFailed, msg=str(kw)):
                self.rows("near", **kw)
        for bad in ("2027-13", "202702", "2027-2", "x"):
            with self.assertRaises(ValidationFailed, msg=bad):
                self.rows("near", month=bad)
        with self.assertRaises(ValidationFailed):
            self.rows("expired", month="2027-02")           # a month belongs to the coming months only
        with self.assertRaises(ValidationFailed):
            self.rows("everything")
        for bad in (0, 37, True, "6"):
            with self.assertRaises(ValidationFailed, msg=str(bad)):
                self.overview(months=bad)

    def test_no_stock_permission_no_list(self):
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"inventory.read"})
        with self.assertRaises(Forbidden):
            exp.expiry_overview(self.db, blind, today=TODAY, months=6)
        with self.assertRaises(Forbidden):
            exp.expiry_list(self.db, blind, "expired", today=TODAY, months=6)

    def test_it_only_reads(self):
        a = self.item("Synthetic Read Only")
        self.stock(a, None, None)
        before = [tuple(r) for r in self.db.all("SELECT count(*) FROM stock_movements UNION ALL"
                                               " SELECT count(*) FROM audit_log UNION ALL SELECT count(*) FROM batches")]
        self.overview()
        self.rows("no_expiry")
        after = [tuple(r) for r in self.db.all("SELECT count(*) FROM stock_movements UNION ALL"
                                              " SELECT count(*) FROM audit_log UNION ALL SELECT count(*) FROM batches")]
        self.assertEqual(before, after)


class TestRoutes(Shelf, APICase):
    def test_the_two_routes_answer_and_refuse(self):
        a = self.item("Synthetic Routed")
        soon = (date.today() + timedelta(days=20)).isoformat()
        self.stock(a, "R1", soon)
        self.stock(a, None, None, qty=2)
        self.assertEqual(self.c.get("/api/reports/expiry").status_code, 401)
        self.http_login()
        o = self.c.get("/api/reports/expiry", headers=H).json()
        self.assertEqual((o["near"]["lots"], o["no_expiry"]["lots"], o["expired"]["lots"]), (1, 1, 0))
        r = self.c.get(f"/api/reports/expiry/list?group=near&month={soon[:7]}&limit=1", headers=H).json()
        self.assertEqual((r["total"], r["has_more"], r["rows"][0]["batch_no"]), (1, False, "R1"))
        r = self.c.get("/api/reports/expiry/list?group=no_expiry", headers=H).json()
        self.assertEqual((r["total"], r["rows"][0]["qty"]), (1, 2))
        for bad in ("group=nope", "group=near&limit=abc", "group=near&offset=-1", "group=near&limit=5000",
                    "group=near&month=2027-99", "group=near&limit=٥"):
            self.assertEqual(self.c.get(f"/api/reports/expiry/list?{bad}", headers=H).status_code, 422, bad)


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, month, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.goto(base + '/#/reports');
  await p.waitForSelector('#rExpAllBody [data-exp]');
  const summary = await p.evaluate(() => [...document.querySelectorAll('#rExpAllBody [data-exp]')].map((tr) =>
    [tr.dataset.exp, ...[...tr.children].slice(1, 3).map((td) => td.textContent.trim())]));
  const note = await p.evaluate(() => !!document.querySelector('#rExpAllBody p.badge.b-warn'));
  const nocost = await p.evaluate(() => [[...document.querySelectorAll('#rExpAllBody [data-exp-nocost]')].map((x) =>
    [x.closest('tr').dataset.exp, x.textContent.replace(/\s+/g, ' ').trim()]), !!document.querySelector('[data-exp-nocost-note]')]);
  const counts = () => p.evaluate(() => [document.querySelector('[data-exp-shown]').textContent,
    document.querySelector('[data-exp-total]').textContent, document.querySelectorAll('#rExpAllList tbody tr').length,
    !!document.querySelector('[data-exp-more]')]);
  await p.locator('[data-exp="near|' + month + '"]').click();
  await p.waitForSelector('[data-exp-more]');
  const first = await counts();
  await p.locator('[data-exp-more]').click();
  await p.waitForFunction(() => document.querySelector('[data-exp-shown]').textContent !== '200');
  const second = await counts();
  await p.locator('[data-exp="no_expiry"]').click();
  await p.waitForFunction(() => document.querySelector('#rExpAllList h3')?.textContent.includes('بدون تاريخ'));
  const none = await p.evaluate(() => [...document.querySelectorAll('#rExpAllList tbody tr')].map((tr) => tr.textContent.replace(/\s+/g, ' ').trim()));
  await p.locator('[data-exp="expired"]').click();
  await p.waitForFunction(() => document.querySelector('#rExpAllList h3')?.textContent.trim() === 'منتهي الصلاحية');
  const expired = await counts();
  // the file carries every lot: the request the Excel button sends is read here, not a download
  const [req] = await Promise.all([p.waitForRequest((r) => r.url().endsWith('/api/export/xlsx')), p.locator('#rExpAllXl').click()]);
  const sheets = JSON.parse(req.postData()).sheets.map((s) => [s.name, s.rows.length]);
  if (shot) { await p.locator('[data-exp="no_expiry"]').click(); await p.waitForTimeout(300);
    await p.locator('#rExpAll').screenshot({ path: shot }); }
  const sumRows = JSON.parse(req.postData()).sheets[0];
  console.log(JSON.stringify({ summary, note, nocost, first, second, none, expired, sheets,
    sumHead: sumRows.columns.map((c) => c.label), sumLast: sumRows.rows[sumRows.rows.length - 1] })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(Shelf, APICase):
    def test_the_panel_shows_every_group_pages_a_long_month_and_exports_all_of_it(self):
        import os
        today = date.today()
        end = exp.horizon_end(today, 6)
        a, drug, other = self.item("Synthetic Many Lots"), self.item("Synthetic Undated Drug"), \
            self.item("Synthetic Undated Brush", is_drug=0)
        with self.db.transaction():
            for i in range(250):
                b = inv.get_or_create_batch(self.db, self.ctx, a, f"L{i:04d}", end.isoformat())
                inv.post_movement(self.db, self.ctx, item_id=a, qty_delta=1, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("1"))
        self.stock(a, "OLD1", (today - timedelta(days=40)).isoformat())
        self.stock(drug, None, None, qty=3, cost=None)        # no recorded cost: its value is not in the cost total
        self.stock(other, "NODATE", None, qty=2)
        month = end.isoformat()[:7]
        out = run_node(self, SCREEN, "owner", OWNER_PW, month, os.environ.get("PHARM_EXPIRY_SHOT", ""))
        rows = {r[0]: r[1:] for r in out["summary"]}
        self.assertEqual(len(out["summary"]), 1 + 7 + 1, out)             # expired, seven months, no expiry
        self.assertEqual(rows["expired"], ["1", "1"], out)
        self.assertEqual(rows[f"near|{month}"], ["250", "1"], out)
        self.assertEqual(rows["no_expiry"], ["2", "2"], out)
        self.assertTrue(out["note"], out)                                 # a drug with no date is said in words
        # Codex on #797: a cost total that leaves lots out says how many, on the screen and in the file
        self.assertEqual(out["nocost"], [[["no_expiry", "1 بدون تكلفة"]], True], out)
        self.assertIn("تشغيلات بدون تكلفة (خارج قيمة التكلفة)", out["sumHead"], out)
        self.assertEqual(out["sumLast"][-1], 1, out)
        self.assertEqual(out["first"], ["200", "250", 200, True], out)    # the page says it is a part
        self.assertEqual(out["second"], ["250", "250", 250, False], out)  # and the rest is one press away
        self.assertEqual(len(out["none"]), 2, out)
        self.assertIn("Undated Drug".upper(), out["none"][0].upper(), out)       # the drug first
        self.assertIn("بدون تشغيلة", out["none"][0], out)
        self.assertEqual(out["expired"][:3], ["1", "1", 1], out)
        self.assertEqual(out["sheets"], [["الملخص", 9], ["منتهي الصلاحية", 1], ["الشهور القادمة", 250],
                                         ["بدون تاريخ صلاحية", 2]], out)


if __name__ == "__main__":
    import unittest
    unittest.main()
