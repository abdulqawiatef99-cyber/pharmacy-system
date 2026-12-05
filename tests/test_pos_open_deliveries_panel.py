"""The POS «التوصيلات المفتوحة» panel fills for the owner.

Regression guard: bindPosExtras() built the panel with can("sales.void") while `can` was never defined in
that function, so the click handler threw ReferenceError before it wrote anything into #posSum and the panel
stayed empty on every till. The handler is the only place that draws it, so nothing else notices.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.inventory import service as inv
from app.sales import channels
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const errs = [];
  p.on('pageerror', (e) => errs.push('pageerror: ' + String(e)));
  // only script errors: the test app answers 501 for a few resources the real app serves (fonts, print), and
  // those are not what this guard is about
  p.on('console', (m) => {
    const t = m.text();
    if (m.type() === 'error' && /Uncaught|not defined|ReferenceError|TypeError/.test(t)) errs.push('console: ' + t);
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posDeliv');
  await p.click('#posDeliv');
  // the panel is written when /api/deliveries answers; a throw in the handler leaves #posSum untouched
  await p.waitForFunction(() => (document.querySelector('#posSum')?.innerHTML || '').trim() !== '', null,
                          { timeout: 5000 }).catch(() => {});
  const out = await p.evaluate(() => {
    const box = document.querySelector('#posSum');
    return { html: (box?.innerHTML || '').slice(0, 600), text: (box?.innerText || ''),
             rows: document.querySelectorAll('#posSum #dlvCash tbody tr').length };
  });
  console.log(JSON.stringify({ errs, ...out }));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPosOpenDeliveries(APICase):
    def setUp(self):
        super().setUp()
        self.sales, self.cd = Sales(self.db), CashDrawer(self.db)
        channels.ensure_defaults(self.db)
        self.cd.open(self.ctx, 10000)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1",
                                            (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=20, batch_id=batch,
                              movement_type="purchase", unit_cost=Decimal("15"))

    def test_the_open_deliveries_panel_fills_for_the_owner(self):
        sid = self.sales.create(self.ctx)
        draft = self.sales.add_line(self.ctx, sid, self.pan, units=2)
        self.sales.set_details(self.ctx, sid, {"kind": "delivery",
                                               "delivery": {"address": "شارع تجربة", "phone": "0100"}})
        findings = self.sales.safety_check(self.ctx, sid)
        done = self.sales.complete(self.ctx, sid, payments=[{"method": "cash", "amount": draft["total"]}],
                                   safety_decisions={i: "ok" for i in range(len(findings))})
        self.assertEqual((done["delivery"]["status"], done["delivery"]["cash_due"]), ("out", draft["total"]))
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errs"], [], f"the POS screen threw before it could draw the panel: {out['errs']}")
        self.assertIn("التوصيلات المفتوحة", out["text"])
        self.assertEqual(out["rows"], 1, out["text"])
        self.assertIn(f'#/sales/{sid}', out["html"])
