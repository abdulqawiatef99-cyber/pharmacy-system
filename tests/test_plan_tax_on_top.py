"""N2 (review 15/12/2026): a supplier who adds the tax on top of his price is ranked by what the box really costs (invented data).

A supplement at 100.00: a company sells it at 80.00 and adds 14% (91.20 a box), a warehouse at 88.00 with nothing on top. The
plan read 20% against 12%, sent the order to the company, and priced ten boxes at 800.00 where the invoice will say 912.00."""
import random
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from app.catalog import service as cat
from app.core.clock import local_today
from app.db import new_id
from app.procurement import purchase_plan as pp
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase
from tests.test_u4_purchase_plan import MONTHS12, TODAY, PlanBase


class TaxBase(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Zanvita Supplement", public_price=10000)
        self.months(self.it, {m: 30 for m in MONTHS12})

    def taxed(self, supplier, tax, included=0, **kw):
        """`tax`: of the whole line, as the invoice keeps it."""
        inv = self.buy(self.it, supplier, **kw)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET tax_amount=?, tax_included=? WHERE invoice_id=?", (tax, included, inv))
        return inv

    def row(self, **kw):
        return self.rows(**kw)[self.it]

    def cost(self, supplier, packs=10):
        out = pp.order_cost(self.db, self.ctx, [{"supplier_id": supplier, "lines": [{"item_id": self.it, "packs": packs}]}], today=TODAY)
        return out["groups"][0]["items"][0]


class TestTheRanking(TaxBase):
    def test_the_box_that_costs_less_wins(self):
        self.taxed(self.s1, 11200, public=10000, net=8000, qty=10, days_ago=5)
        self.buy(self.it, self.s2, public=10000, net=8800, qty=10, days_ago=6)
        r = self.row()
        self.assertEqual([(s["supplier_id"], s["discount_bp"], s.get("paid_bp")) for s in r["suppliers"]],
                         [(self.s2, 1200, None), (self.s1, 2000, 880)])
        self.assertEqual(r["best"]["supplier_id"], self.s2)
        self.assertFalse([k for s in (*r["suppliers"], r["best"]) for k in s if k.startswith("_") or k == "taxed"])

    def test_the_order_is_priced_with_the_tax_and_the_saving_is_the_real_one(self):
        self.taxed(self.s1, 11200, public=10000, net=8000, qty=10, days_ago=5)
        self.buy(self.it, self.s2, public=10000, net=8800, qty=10, days_ago=6)
        a, b = self.cost(self.s1), self.cost(self.s2)
        self.assertEqual((a["cost"], a["net_unit"], a["eff_unit"], a["bp"]), (91200, 8000, 9120, 880))
        self.assertEqual((a["cheaper"]["diff"], a["cheaper"]["supplier"]), (3200, "مورد ب"))
        self.assertEqual((b["cost"], b["cheaper"]), (88000, None))

    def test_free_boxes_share_the_tax(self):
        self.taxed(self.s1, 11200, public=10000, net=8000, qty=10, bonus=2, days_ago=5)      # 912.00 for twelve boxes: 76.00
        r = self.row()["best"]
        self.assertEqual((r["discount_bp"], r["paid_bp"]), (3333, 2400))
        self.assertEqual(self.cost(self.s1, 12)["cost"], 91200)

    def test_a_tax_inside_the_price_or_none_changes_nothing(self):
        self.taxed(self.s1, 9825, included=1, public=10000, net=8000, qty=10, days_ago=5)
        self.taxed(self.s2, None, included=None, public=10000, net=8100, qty=10, days_ago=5)
        r = self.row()
        self.assertEqual([(s["discount_bp"], s.get("paid_bp")) for s in r["suppliers"]], [(2000, None), (1900, None)])
        self.assertEqual((self.cost(self.s1)["cost"], self.cost(self.s2)["cost"]), (80000, 81000))

    def test_the_flags(self):
        """His official discount is before the tax, so a tax is no discount under it; less than last time is what he pays."""
        self.taxed(self.s1, 11200, public=10000, net=8000, qty=10, days_ago=5)               # official 20%, given in full
        self.assertEqual(self.row()["flags"], [])
        self.buy(self.it, self.s1, public=10000, net=8500, qty=10, days_ago=40)              # 15% before it, and no tax
        self.assertEqual(self.row()["flags"], ["below_last"])

    def test_who_may_not_see_costs_learns_nothing_new(self):
        self.taxed(self.s1, 11200, public=10000, net=8000, qty=10, days_ago=5)
        r = self.row(ctx=replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"}))
        self.assertEqual({s["discount_bp"] for s in r["suppliers"]}, {None})
        for shown in (*r["suppliers"], r["last"], self.row()["last"]):
            self.assertFalse({"paid_bp", "tax", "taxed"} & set(shown))


class TestAgainstTheApproval(PlanBase):
    def test_the_plans_box_is_the_box_the_approval_put_on_the_shelf(self):
        r, p, today = random.Random(9), Purchasing(self.db), date.today()
        for n in range(60):
            it = self.item(f"Zan{n} Tab", public_price=10000 + n)
            qty, bonus, net = r.randint(1, 24), r.choice((0, 0, 1, 2)), r.randint(6500, 9000)
            inv = p.create_manual(self.ctx, supplier_id=self.s1)
            p.update_header(self.ctx, inv, {"invoice_no": f"T{n}", "invoice_date": today.isoformat()}, None)
            p.add_line(self.ctx, inv, {"item_id": it, "qty": qty, "bonus_qty": bonus, "public_price": 10000 + n, "unit_net_price": net,
                                       "tax_amount": r.choice((None, net * qty * 14 // 100, 1)), "distributor_margin": r.choice((0, 0, 50)),
                                       "expiry_date": (today + timedelta(days=900)).isoformat()}, None)
            p.approve(self.ctx, inv, None)
            shelf = self.db.one("SELECT unit_cost FROM stock_movements WHERE ref_id=?", (inv,))["unit_cost"]
            got = pp.order_cost(self.db, self.ctx, [{"supplier_id": self.s1, "lines": [{"item_id": it, "packs": 1000}]}])
            line = got["groups"][0]["items"][0]
            self.assertLessEqual(abs(Decimal(line["cost"]) - Decimal(shelf) * 100000), 1, (n, qty, bonus, net))     # of a thousand boxes
            paid = 10000 - Fraction(Decimal(shelf)) * 100 * 10000 / (10000 + n)
            self.assertLessEqual(abs(line["bp"] - paid), Fraction(501, 1000))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, lang, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async (l) => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: l }) }); }, lang);
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/procurement'); await p.reload();
  const row = p.locator('#prBody tr').filter({ hasText: 'Company' });
  await row.waitFor();
  await p.waitForTimeout(400);
  const out = { row: await row.innerText(), errors, over: await p.evaluate(() => document.documentElement.scrollWidth - innerWidth),
    picked: await row.locator('.prSup').evaluate((s) => s.options[s.selectedIndex].text) };
  if (shot) await p.screenshot({ path: shot });
  console.log(JSON.stringify(out));
  await b.close();
})();
"""


@needs_browser
class TestScreen(APICase):
    SHOT = ""

    def setUp(self):
        super().setUp()
        self.it = cat.create_item(self.db, self.ctx, {"name_en": "Zanvita Supplement", "public_price": 10000})
        sups = [cat.create_supplier(self.db, self.ctx, name=n) for n in ("Company", "Warehouse")]
        d = local_today().replace(day=1)
        with self.db.transaction():
            for _ in range(12):
                end = d - timedelta(days=1)
                d = end.replace(day=1)
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start, period_end, qty_base,"
                                " source) VALUES (?,?,?,?,?,?,30,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, self.it, d.isoformat(), end.isoformat()))
            at = (local_today() - timedelta(days=5)).isoformat() + "T10:00:00.000Z"
            for sup, net, tax in zip(sups, (8000, 8800), (11200, None)):
                inv = new_id()
                self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, invoice_date, status,"
                                " source_type, approved_at, created_at) VALUES (?,?,?,?,?,?,'approved','manual',?,?)",
                                (inv, self.ctx.org_id, self.ctx.branch_id, sup, inv[-5:], at[:10], at, at))
                self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty, bonus_qty,"
                                " public_price, unit_net_price, tax_amount, match_status, match_method)"
                                " VALUES (?,?,?,1,'x',?,10,0,10000,?,?,'confirmed','manual')",
                                (new_id(), inv, self.ctx.org_id, self.it, net, tax))

    def test_the_owner_reads_both_discounts(self):
        for lang, words in (("ar", "Company: 20.00%، بعد الضريبة 8.80%"), ("en", "Company: 20.00%, after tax 8.80%")):
            with self.subTest(lang):
                out = run_node(self, SCREEN, "owner", OWNER_PW, lang, self.SHOT and f"{self.SHOT}-{lang}.png")
                self.assertEqual((out["errors"], out["picked"], out["over"]), ([], "Warehouse", 0))
                self.assertIn(words, out["row"])
                self.assertIn("Warehouse: 12.00%", out["row"])
