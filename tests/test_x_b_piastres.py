"""Owner request 24 (2/12): the piastres in «الصافي» and «الإجمالي» are clear to read.
Purchase invoice lines: the net and total boxes show the whole number, piastres included, at the cashier's
screen size (nothing cut by the box edge or covered by the browser's up/down arrows). Net and total figures
(purchase summary, sale screen, sale view) draw the piastres as their own part. Display only: the numbers
themselves do not change."""
import shutil
import subprocess
import json
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from app.inventory import service as inventory
from decimal import Decimal
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, purchase, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/purchases/' + purchase);
  await p.waitForSelector('table.lines tbody tr');
  await p.waitForSelector('#pTabs .tab.on');
  await p.evaluate(() => document.fonts.ready);
  const out = {};
  out.boxes = await p.evaluate(() => [...document.querySelectorAll(
    'table.lines input[data-field="unit_net_price"], table.lines input[data-field="line_total"]')].map((i) => {
    // the width the digits need, measured with the input's own font
    const c = document.createElement('canvas').getContext('2d'), s = getComputedStyle(i);
    c.font = `${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
    const room = i.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
    return { field: i.dataset.field, value: i.value, need: Math.ceil(c.measureText(i.value).width), room,
             arrows: s.appearance !== 'textfield' };
  }));
  out.summary = await p.evaluate(() => [...document.querySelectorAll('.purchase-summary .totals b')].map((b) => ({
    text: b.textContent.trim(), pounds: b.querySelector('.mny-p')?.textContent ?? null,
    piastres: b.querySelector('.mny-q')?.textContent ?? null })).filter((f) => /\d/.test(f.text)).slice(0, 1));
  if (shot) await p.screenshot({ path: shot });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart tbody tr');
  out.sale = await p.evaluate(() => [...document.querySelectorAll('#posSide .sum b, .pos-bar .sum.due b')].map((b) => ({
    label: b.parentElement.querySelector('span').textContent.trim(), text: b.textContent.trim(),
    pounds: b.querySelector('.mny-p')?.textContent ?? null, piastres: b.querySelector('.mny-q')?.textContent ?? null,
    differs: b.querySelector('.mny-q') ? getComputedStyle(b.querySelector('.mny-q')).color !== getComputedStyle(b).color
      || getComputedStyle(b.querySelector('.mny-q')).fontSize !== getComputedStyle(b).fontSize : false })));
  
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestMoneyParts(unittest.TestCase):
    def run_js(self, expr):
        start = JS.index("const esc = ")
        end = JS.index("// the item lists send base_unit_name")
        r = subprocess.run([shutil.which("node"), "-e", JS[start:end] + f"\nconsole.log(JSON.stringify({expr}));"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_piastres_are_their_own_part_and_the_number_is_unchanged(self):
        import re
        for piastres in (0, 5, 50, 12345, 1185178, -250):
            html, plain = self.run_js(f"[moneyParts({piastres}), money({piastres})]")
            self.assertEqual(re.sub(r"<[^>]+>", "", html), plain)             # same digits as before, to the piastre
            self.assertIn(f'<span class="mny-q">.{abs(piastres) % 100:02d}</span>', html)
        self.assertEqual(self.run_js("moneyParts(null)"), "")


@needs_browser
class TestPiastresOnScreen(APICase):
    def setUp(self):
        super().setUp()
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        self.purchase_id = purchase.create_manual(self.ctx, supplier_id=supplier)
        expiry = (date.today() + timedelta(days=730)).isoformat()
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Synthetic Dear Item", "pack_size": 1,
                                                       "public_price": 123455})
        purchase.add_line(self.ctx, self.purchase_id, {"item_id": item, "qty": 12, "public_price": 123455,
                                                         "discount_bp": 2015, "batch_no": "B1",
                                                         "expiry_date": expiry}, None)
        with self.db.transaction():
            batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B0", expiry)
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                    movement_type="purchase", unit_cost=Decimal("5"))
        sale = Sales(self.db)
        sale.add_line(self.ctx, sale.create(self.ctx), item, packs=1)

    def test_net_and_total_show_their_piastres(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.purchase_id, "")
        self.assertEqual([b["field"] for b in out["boxes"]], ["unit_net_price", "line_total"], out)
        for box in out["boxes"]:
            self.assertRegex(box["value"], r"^\d+\.\d\d$", out)                # two piastre digits, always
            self.assertLessEqual(box["need"], box["room"], out)                # the whole number fits in the box
            self.assertFalse(box["arrows"], out)                               # no up/down arrows over the digits
        self.assertEqual(len(out["summary"]), 1, out)
        for fig in out["summary"]:
            self.assertRegex(fig["piastres"] or "", r"^\.\d\d$", out)
            self.assertEqual(fig["pounds"] + fig["piastres"], fig["text"], out)
        labels = {f["label"]: f for f in out["sale"]}
        self.assertIn("الإجمالي", labels, out)
        self.assertIn("المطلوب", labels, out)
        for fig in (labels["الإجمالي"], labels["المطلوب"]):
            self.assertEqual(fig["text"], "1,234.55", out)                     # one shape since 10/12: the separator
            self.assertEqual((fig["pounds"], fig["piastres"]), ("1,234", ".55"), out)
            self.assertTrue(fig["differs"], out)                               # the piastres look different from the pounds


if __name__ == "__main__":
    unittest.main()
