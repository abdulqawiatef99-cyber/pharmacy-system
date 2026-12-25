"""Owner 20/12/2026: «إظهار للمالك نسبة خصم الأصناف و سعر الشراء او التكلفة».

While he writes a sale invoice the owner sees, on each line, the item's discount percentage and what that line
costs him (the branch's average cost, or the hospital lots' own cost), plus what it leaves. The figures are sent to
the owner's own invoice only: a manager or a cashier — even a manager handed costs.read — gets no cost figure here,
and no price, stock or money rule moves: these are read-only figures for the screen.

Synthetic data only."""
import json
import re
import shutil
import subprocess
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.inventory import service as inventory
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H
from tests.test_owner_plan_priority_1_2 import PlanCase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
PW = "Staff-Pass-2026"


class TestTheOwnersLineFigures(PlanCase):
    def setUp(self):
        super().setUp()
        self.sid = self.draft()
        self.line(self.sid, self.pan, units=2)             # 2 strips at 20.00, cost 15.00 each

    def as_user(self, username, role, grants=()):
        if not self.db.one("SELECT 1 FROM users WHERE username=?", (username,)):
            people.add_user(self.db, self.ctx, username=username, full_name=username, password=PW, role_code=role)
        uid = self.db.one("SELECT id FROM users WHERE username=?", (username,))["id"]
        for perm in grants:
            people.set_exception(self.db, self.ctx, uid, perm, "grant")
        self.c.post("/api/auth/logout", headers=H)
        self.http_login(username, PW)

    def test_the_owner_sees_the_cost_the_margin_and_the_discount_percentage(self):
        d = self.call("GET", f"/api/sales/{self.sid}")
        l = d["lines"][0]
        self.assertEqual(l["qty_base"], 2)
        self.assertEqual(l["cost_unit"], 1500)              # 15.00 per strip, in piasters
        self.assertEqual(l["cost"], 3000)                   # what the two strips cost him
        self.assertEqual(l["net"], 4000)
        self.assertEqual(l["margin"], 1000)                 # 20.00 sold, 15.00 cost
        self.assertEqual(l["line_discount_bp"], 0)          # the percentage is there even with no discount
        self.assertEqual(d["total"], 4000)                  # the invoice's own money is untouched

    def test_a_cost_with_a_fraction_of_a_piaster_rounds_half_up_like_the_profit_report(self):
        # Codex on release 37: 1.006 EGP a unit read 100 piasters here and 101 in cost_piasters().
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='15.006' WHERE item_id=?", (self.pan,))
        l = self.call("GET", f"/api/sales/{self.sid}")["lines"][0]
        self.assertEqual(l["cost_unit"], 1501)              # 1500.6 piasters, half up
        self.assertEqual(l["cost"], 3001)                   # 3001.2 for the two strips
        self.assertEqual(l["margin"], 4000 - 3001)

    def test_a_discount_shows_its_percentage_and_the_cost_stays_exact(self):
        d = self.call("GET", f"/api/sales/{self.sid}")
        lid = d["lines"][0]["id"]
        d = self.call("PATCH", f"/api/sales/{self.sid}/lines/{lid}", json={"discount_bp": 1000})   # 10%
        l = d["lines"][0]
        self.assertEqual(l["line_discount_bp"], 1000)
        self.assertEqual(l["discount"], 400)                # 10% of 40.00
        self.assertEqual(l["net"], 3600)
        self.assertEqual((l["cost"], l["margin"]), (3000, 600))

    def test_a_manager_handed_the_cost_permission_still_reads_no_cost_on_the_invoice(self):
        self.as_user("mgr", "manager", grants=("costs.read",))
        d = self.call("GET", f"/api/sales/{self.sid}")
        self.assertNotIn("cost", d["lines"][0])             # owner only, not a permission anyone can be given
        self.assertNotIn("cost_unit", d["lines"][0])
        self.assertNotIn("margin", d["lines"][0])
        self.assertEqual(d["total"], 4000)

    def test_a_cashier_reads_no_cost_on_his_own_invoice(self):
        self.as_user("cash1", "assistant")
        sid = self.draft()                                 # his own draft: the owner's invoice is not his to open
        self.line(sid, self.pan, units=2)
        d = self.call("GET", f"/api/sales/{sid}")
        self.assertNotIn("cost", d["lines"][0])
        self.assertNotIn("margin", d["lines"][0])
        self.assertEqual(d["lines"][0]["net"], 4000)

    def test_a_line_with_no_recorded_cost_says_so_instead_of_a_made_up_figure(self):
        free = cat.create_item(self.db, self.ctx, {"name_en": "Trial Service", "pack_size": 1,
                                                   "public_price": 2000, "is_service": 1})
        self.line(self.sid, free, packs=1)
        d = self.call("GET", f"/api/sales/{self.sid}")
        l = [x for x in d["lines"] if x["item_id"] == free][0]
        self.assertIn("cost", l)
        self.assertIsNone(l["cost"])
        self.assertIsNone(l["margin"])


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestTheLineShowsThem(unittest.TestCase):
    """The screen draws the owner's figures from what the server sent — and nothing at all for anyone else.

    They ride on the balance line under the item's name (21/12): a line of their own under every item cost the
    cashier's invoice a whole line of height per item — five visible lines became three at 1366x768 — so the figures
    share the line the balance is already on. A line with no discount draws no discount anywhere: the discount column
    already carries the percentage, and «خصم 0%» on every normal line is noise. The separator before each part sits
    inside that part's own span, so the narrow-window rule that hides the figures leaves no «·  ·» on the line, and
    the line then says «ⓘ مخفية» (review of the first fix, 21/12)."""

    def run_js(self, body):
        m = re.search(r"\nfunction lineBalance\(l\) \{.*?\n\}\n", JS, re.S)
        self.assertIsNotNone(m, "lineBalance is missing")
        src = ("const money = (p) => (p == null ? '' : (p / 100).toFixed(2));\n"
               "const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');\n"
               "const fmtStock = (q) => String(q);\n"
               "const estockLookOn = () => false;\n" + m.group(0) + body)
        r = subprocess.run([shutil.which("node"), "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_owner_line_reads_the_cost_and_the_profit(self):
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, line_discount_bp: 1000,
  item: { pack_size: 2 } };
console.log(JSON.stringify(lineBalance(line)));""")
        for part in ("تكلفة", "30.00", "ربح", "10.00"):     # 2 packs at 15.00 cost him 30.00 and leave 10.00
            self.assertIn(part, out)

    def test_the_unit_cost_is_in_the_line_tooltip(self):
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, item: { pack_size: 2 } };
console.log(JSON.stringify(lineBalance(line)));""")
        self.assertIn("15.00 ج للوحدة", out)                # 15.00 per pack, in the title

    def test_a_line_with_no_discount_draws_no_discount(self):
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, line_discount_bp: 0,
  item: { pack_size: 2 } };
console.log(JSON.stringify(lineBalance(line)));""")
        self.assertNotIn("خصم", out)
        self.assertNotIn("0%", out)

    def test_no_cost_sent_means_nothing_is_drawn(self):
        out = self.run_js("""console.log(JSON.stringify(lineBalance({ cost: undefined, item: {} })));""")
        self.assertEqual(out, "")

    def test_a_line_without_a_recorded_cost_says_so(self):
        out = self.run_js("""console.log(JSON.stringify(lineBalance({ cost: null, qty_base: 1, line_discount_bp: 0, item: {} })));""")
        self.assertIn("التكلفة مش معروفة", out)
        self.assertNotIn("0%", out)

    def test_the_separator_rides_inside_the_part_it_separates(self):
        # hiding a part is `display:none` on its own span: a separator outside that span would stay on the line as
        # «·  ·» (review of the first fix, 21/12), so each part carries its own
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, item: { stock: 10 } };
console.log(JSON.stringify(lineBalance(line)));""")
        self.assertIn('<span class="line-cost"> · ', out)
        self.assertIn('<span class="cost-hint"', out)
        self.assertIn('"> · <bdi>', out)
        self.assertNotIn("</span> · <span class=\"line-cost\"", out)   # nothing separates from outside

    def test_the_line_says_the_figures_are_hidden(self):
        out = self.run_js("""const line = { cost: 3000, cost_unit: 1500, qty_base: 2, margin: 1000, item: {} };
console.log(JSON.stringify(lineBalance(line)));""")
        self.assertIn('class="cost-hint"', out)
        self.assertIn("مخفية", out)
        self.assertIn("التكلفة والربح بيظهروا على شاشة أوسع", out)      # the tooltip says where they went

    def test_a_cashier_sees_no_hint_because_he_has_no_figures(self):
        out = self.run_js("""console.log(JSON.stringify(lineBalance({ cost: undefined, item: { stock: 3 } })));""")
        self.assertNotIn("cost-hint", out)

    def test_the_hint_speaks_english_too(self):
        i18n = (Path(__file__).resolve().parent.parent / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"مخفية": "hidden",', i18n)
        self.assertIn('"التكلفة والربح بيظهروا على شاشة أوسع": "Cost and profit show on a wider screen",', i18n)

    def test_the_balance_line_is_where_the_cart_draws_it(self):
        self.assertIn("${lineBalance(l)}", JS)
        self.assertNotIn("${lineOwnerMoney(l)}", JS)


SIZES_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const sizes = [[1366, 768], [1280, 800], [1200, 768], [1024, 768], [1024, 600]];
  const out = {};
  for (const [w, h] of sizes) {
    await p.setViewportSize({ width: w, height: h });
    await p.goto(base + '/#/pos');
    await p.waitForFunction(() => document.querySelectorAll('table.cart tbody tr').length === 24);
    await p.evaluate(() => document.fonts.ready);
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const measure = () => p.evaluate(() => {
      const t = document.querySelector('table.cart'), pane = t.closest('.tablewrap');
      const rect = pane.getBoundingClientRect(), head = document.querySelector('#topbar').getBoundingClientRect().bottom;
      const top = Math.max(head, rect.top, t.tHead.rows[0].cells[0].getBoundingClientRect().bottom);
      const rows = [...t.tBodies[0].rows];
      // owner 23/12/2026: one text row for each item, and what else is known of a line stands in the strip under the rows
      const said = t.querySelector('tbody tr.in-strip') || rows[1];
      const drawn = (sel) => [...said.querySelectorAll(sel)].some((el) => el.getBoundingClientRect().height > 0);
      const bal = said.querySelector('td .muted.small');
      return {
        visible: rows.filter((row) => { const r = row.getBoundingClientRect();
          return r.top >= top && r.bottom <= Math.min(rect.bottom, innerHeight); }).length,
        height: rows[1].getBoundingClientRect().height,
        costDrawn: drawn('.line-cost'),
        hintDrawn: drawn('.cost-hint'),
        balance: bal ? bal.innerText.replace(/\s+/g, ' ').trim() : '',
      };
    });
    out[w + 'x' + h] = await measure();
    // the control: the same invoice with the owner's figures and the hint taken out of the drawing, which is the row
    // the screen had before 858. The figures must cost the row no height at any size (21/12 review of the first fix).
    await p.evaluate(() => {
      const st = document.createElement('style');
      st.id = 'no-owner-figures';
      st.textContent = '#posCart .line-cost, #posCart .cost-hint { display: none !important; }';
      document.head.append(st);
    });
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    out[w + 'x' + h].control = await measure();
    await p.evaluate(() => document.getElementById('no-owner-figures').remove());
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheFiguresCostTheCashierNoRow(APICase):
    """The owner's cost and profit never cost the cashier a row, at any size (21/12 review of the first fix).

    The first fix hid them only at ≤1000px wide, but the balance line wraps onto a second line from 1240px down,
    where the name cell is 179–214px: at 1200x768 and 1024x768 the invoice showed 2 rows where the screen before 858
    showed 3. So the narrow tall window hides them (app.css) and the line says «ⓘ مخفية» — and the row is exactly the
    height of the same row with no figures at all."""

    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        self.sale_id = sale.create(self.ctx)
        expiry = (date.today() + timedelta(days=730)).isoformat()
        for i in range(24):
            item = cat.create_item(self.db, self.ctx, {"name_en": f"Synthetic Item {i:02}", "pack_size": 2,
                                                       "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            sale.add_line(self.ctx, self.sale_id, item, packs=1)

    def test_the_owner_figures_never_cost_a_row_and_the_narrow_window_says_they_are_hidden(self):
        out = run_node(self, SIZES_SCRIPT, "owner", OWNER_PW)
        for size, got in out.items():
            with self.subTest(size=size):
                self.assertEqual(got["height"], got["control"]["height"],
                                 f"the owner's line is taller than the same row with no figures at {size}: {got}")
                self.assertEqual(got["visible"], got["control"]["visible"],
                                 f"the owner's figures cost a visible row at {size}: {got}")
                if got["costDrawn"]:
                    self.assertFalse(got["hintDrawn"], f"the hint is drawn while the figures are: {got}")
                else:
                    self.assertTrue(got["hintDrawn"], f"the figures are hidden and nothing says so at {size}: {got}")
                    self.assertNotIn("·  ·", got["balance"], f"a dangling separator at {size}: {got}")
                    self.assertFalse(got["balance"].rstrip().endswith("·"), f"a dangling separator at {size}: {got}")
        # the strip under the rows (owner 23/12/2026) has room for the figures at every width of the counter: at the two
        # narrow sizes of the review they had been hidden, because each row paid for them (3 rows were seen there)
        for size in ("1366x768", "1200x768", "1024x768"):
            self.assertTrue(out[size]["costDrawn"], out[size])
            self.assertGreaterEqual(out[size]["visible"], 7, out[size])
        self.assertFalse(out["1024x600"]["costDrawn"], out["1024x600"])      # the compact layout, as before


if __name__ == "__main__":
    unittest.main()
