"""The balance beside a purchase line, as the pharmacist reads it on the screen.

Same scenario as test_purchase_line_balance_own_stock (240 sellable units, 120 expired, 96 belonging to the Hikma
hospital store), read from the real screen in a real browser: the picker's «الرصيد الحالي» and the line's
«الرصيد» cell must say 10 boxes (240 units), never 19 (456 units, which counted the expired shelf and the
hospital's stock as the pharmacy's own).

Run with PHARM_REQUIRE_BROWSER=1 and a real Chrome (tests/node_modules/playwright → playwright-core).
"""
from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import hospital_store, service as inventory
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

FUTURE = (date.today() + timedelta(days=700)).isoformat()
PAST = (date.today() - timedelta(days=30)).isoformat()

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, iid, name] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('dialog', (d) => d.accept());
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/purchases/' + iid);
  await p.waitForSelector('#qaQ', { timeout: 8000 });
  await p.locator('#qaQ').fill(name);
  await p.waitForSelector('#qaRes [data-qa]', { timeout: 8000 });
  await p.locator('#qaRes [data-qa]').first().click();
  await p.waitForSelector('#qaQty', { timeout: 5000 });
  out.picked = await p.locator('#qaPicked').innerText({ timeout: 3000 }).catch(() => null);
  await p.locator('#qaQty').fill('1');
  await p.locator('#qaDisc').fill('0');
  await p.screenshot({ path: '/downloads/purchase-line-balance.png', fullPage: true });
  await p.locator('#qaAdd').click();
  await p.waitForTimeout(1200);
  out.cell = await p.evaluate(() => {
    const td = document.querySelector('td[data-label="الرصيد"]');
    return td ? td.innerText.trim() : null;
  });
  out.api = await p.evaluate(async (u) => {
    const d = await (await fetch(u)).json();
    return d.lines.map((l) => ({ stock_qty: l.stock_qty, expired_qty: l.expired_qty, on_hand_qty: l.on_hand_qty }));
  }, '/api/purchases/' + iid);
  await p.screenshot({ path: '/downloads/purchase-line-balance-after.png', fullPage: true });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPurchaseLineBalanceOnScreen(APICase):
    def test_the_line_shows_the_pharmacy_sellable_boxes(self):
        cat.create_item(self.db, self.ctx, {"name_en": "Review Balance 24 tab", "pack_size": 24,
                                            "public_price": 4000, "is_drug": 1}, force=True)
        item = self.db.one("SELECT id FROM items WHERE org_id=? AND name_en='Review Balance 24 tab'",
                           (self.ctx.org_id,))["id"]
        with self.db.transaction():
            good = inventory.get_or_create_batch(self.db, self.ctx, item, "GOOD", FUTURE)
            old = inventory.get_or_create_batch(self.db, self.ctx, item, "OLD", PAST)
            for batch, qty in ((good, 240), (old, 120)):
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty,
                                        movement_type="opening", batch_id=batch,
                                        unit_cost=Decimal("1.500000"))
        hospital_store.set_enabled(self.db, self.ctx, True)
        hospital_store.post_opening(self.db, self.ctx, [{"item_id": item, "units": 96, "expiry_date": FUTURE,
                                                         "batch_no": "HK1", "pack_cost": 3600}],
                                    hospital_store.new_ref(), note="opening")
        inv_id = Purchasing(self.db).create_manual(self.ctx)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, inv_id, "Review Balance")
        self.assertIn("10", (out.get("picked") or "").replace(",", ""),
                      f"the picker must say 10 boxes (240 units), not the 19 of the raw sum: {out}")
        self.assertNotIn("19", (out.get("picked") or ""))
        self.assertIn("10", (out.get("cell") or "").replace(",", ""), f"the line's الرصيد cell: {out}")
        self.assertEqual(out["api"][0]["stock_qty"], 240)
        self.assertEqual(out["api"][0]["expired_qty"], 120)
        self.assertEqual(out["api"][0]["on_hand_qty"], 360)


if __name__ == "__main__":
    unittest.main()
