"""Owner 07/12/2026 (ease report, item 19-3), Codex P2 on #695: the number on a «ملصق» button follows the count that
is stored for that item. This is the runtime check, not a read of the source: a real Chromium opens the invoice
labels dialog, ticks the item, sets its count to 30 and prints, and the button on the invoice line has to read 30 —
before the fix it kept reading «1» while its press would print 30. Real Chromium. Synthetic data only."""
from datetime import date, timedelta

from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

FUT = (date.today() + timedelta(days=700)).isoformat()

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, inv] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  // the label page itself is not what this test measures: it answers at once so the run stays about the button
  await p.route(/\/labels\?/, (r) => r.fulfill({ status: 200, contentType: 'text/html', body: '<p>ok</p>' }));
  await p.goto(base + '/#/purchases/' + inv);
  await p.waitForSelector('[data-lbl-item]');
  out.before = (await p.locator('[data-lbl-item] b').first().innerText()).trim();
  p.on('dialog', (d) => d.accept());
  await p.locator('#invLabels').click();
  await p.waitForSelector('dialog [data-i]');
  await p.locator('dialog [data-i="0"]').check();
  await p.locator('dialog [data-n="0"]').fill('30');
  await p.locator('dialog [data-go="1"]').click();
  await p.waitForFunction(() => (document.querySelector('[data-lbl-item] b')?.textContent || '').trim() === '30',
    null, { timeout: 4000 }).catch(() => { /* the assertion below says what it read */ });
  out.after = (await p.locator('[data-lbl-item] b').first().innerText()).trim();
  out.stored = await p.evaluate(() => localStorage.getItem('lblCounts'));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestLabelButtonFollowsTheCount(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        p = Purchasing(self.db, self.s)
        sup = catalog.create_supplier(self.db, self.ctx, name="Synthetic Label Supplier", supplier_type="company")
        self.item = catalog.create_item(self.db, self.ctx, {"name_en": "Label Box", "public_price": 4000, "price": 3000, "code": "1234"})
        inv = p.create_manual(self.ctx, supplier_id=sup)
        p.update_header(self.ctx, inv, {"invoice_no": "LB-1", "invoice_date": date.today().isoformat()}, None)
        p.add_line(self.ctx, inv, {"item_id": self.item, "qty": 2, "public_price": 4000, "discount_bp": 0, "batch_no": "B1",
                                   "expiry_date": FUT}, None)
        p.approve(self.ctx, inv, None)
        self.inv = inv

    def test_the_button_reads_the_count_the_dialog_stored(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, self.inv)
        self.assertEqual(out["before"], "1")           # nothing stored for this item yet: the first time is one
        self.assertIn("30", out["stored"])             # the dialog stored it
        self.assertEqual(out["after"], "30")           # and the button on the line followed it
