"""The weekly order reads as a list: one low row for each item, the reasons one press away, the count, the money and the buttons on a strip that never
leaves the glass, and one line for each supplier (the owner's second day, 24/12/2026: 428 items of 126 px, one and a half on the screen, «اعتمد» 55,000 px
down and the order written a second time over it; 176 seconds, on the phone not usable). Synthetic items."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.db import new_id
from app.inventory import service as inv
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = {}, box = (s) => p.locator(s).first().boundingBox(), words = async (s) => (await p.locator(s).first().innerText()).replace(/\s+/g, ' ').trim();
  const open = async (w, h) => { await p.setViewportSize({ width: w, height: h }); await p.goto('about:blank'); await p.goto(base + '/#/procurement'); await p.waitForSelector('#prBody .prQty'); await p.waitForSelector('#alertBar:not([hidden])'); await p.waitForTimeout(200); };
  // the strip: whole on the glass, over the warning that stands at the bottom, wherever he is between the first item and the last supplier
  const strip = async () => { const seen = [];
    for (const at of ['#prBody > tr:first-child', '#prBody > tr:last-child', '#prOrder']) {
      await p.evaluate((s) => document.querySelector(s).scrollIntoView({ block: 'center' }), at); await p.waitForTimeout(80);
      seen.push(await p.evaluate(() => { const s = document.querySelector('#prStrip').getBoundingClientRect(), a = document.querySelector('#alertBar').getBoundingClientRect(), b = document.querySelector('#prApprove'), r = b.getBoundingClientRect();
        return s.top >= 0 && s.bottom <= a.top + 1 && b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); })); }
    return seen; };
  const rows = () => p.evaluate(() => { const r = [...document.querySelectorAll('#prBody > tr')].map((x) => x.getBoundingClientRect().height); return { n: r.length, tallest: Math.max(...r), wide: document.documentElement.scrollWidth - innerWidth }; });
  for (const [w, h] of [[1366, 768], [1200, 768], [900, 768], [1600, 900]]) { await open(w, h); out[w] = { ...(await rows()), strip: await strip() }; }
  await open(1366, 768);
  await p.locator('#prBody > tr').first().scrollIntoViewIfNeeded();
  await p.locator('#prBody .prQty').first().focus(); let hidden = 0;                                            // down the list by Tab: the box he types in is always in sight
  for (let i = 0; i < 60; i++) { await p.keyboard.press('Tab'); hidden += await p.evaluate(() => { const e = document.activeElement; if (!e.closest('#prBody')) return 0; const r = e.getBoundingClientRect(); return !e.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); }); }
  out.hidden = Number(hidden); await p.evaluate(() => scrollTo(0, 0));
  out.closed = await p.locator('#prBody > tr >> nth=0 >> details > div').first().isVisible();
  await p.locator('#prBody summary').first().focus(); await p.keyboard.press('Enter');
  out.why = await words('#prBody > tr >> nth=0 >> details');
  await p.locator('#prBody .prAdd').first().click(); await p.waitForFunction(() => /1 صنف/.test(document.querySelector('#prSum').innerText));
  out.still = await p.locator('#prBody > tr >> nth=0 >> details').first().evaluate((d) => d.open);          // the list was drawn again: what he opened is open
  out.one = { lines: await p.locator('#prOrder li:visible').count() };                                          // a small order shows its items by itself
  await p.click('#prAddAll'); await p.waitForFunction(() => /ج تقريبًا/.test(document.querySelector('#prSum').innerText));
  out.sum = await words('#prSum');
  out.all = { lines: await p.locator('#prOrder li:visible').count(), groups: await p.locator('.prGroup').count(), low: await p.evaluate(() => Math.max(...[...document.querySelectorAll('.prGroup')].map((g) => g.getBoundingClientRect().height))) };
  // two changes, and the answer about the first comes last: the money on the strip is of the order as it stands
  let first = true; await p.route('**/api/procurement/order-cost', async (r) => { const late = first; first = false; const a = await r.fetch(); if (late) await new Promise((ok) => setTimeout(ok, 900)); await r.fulfill({ response: a }); });
  const set = async (v) => { await p.locator('#prBody .prQty').first().fill(v); await p.locator('#prBody .prQty').first().dispatchEvent('change'); };
  await set('500'); await p.waitForTimeout(60); await set('2'); await p.waitForTimeout(1500); out.late = await words('#prSum'); await p.unroute('**/api/procurement/order-cost');
  await p.reload(); await p.waitForFunction(() => /ج تقريبًا/.test(document.querySelector('#prSum')?.innerText || '')); out.true = await words('#prSum');
  await p.locator('.prGroup summary').first().click(); await p.waitForTimeout(80); out.opened = await p.locator('#prOrder li:visible').count();
  if (shot) await p.screenshot({ path: shot + '-order.png' });
  await open(390, 844); out[390] = { ...(await rows()), strip: await strip() };
  await p.locator('#prBody > tr').nth(2).scrollIntoViewIfNeeded();
  const [q, s, a] = [await box('#prBody > tr >> nth=2 >> .prQty'), await box('#prBody > tr >> nth=2 >> .spIn'), await box('#prBody > tr >> nth=2 >> .prAdd')];
  out.apart = q.x >= s.x + s.width && Math.abs(q.y - s.y) < 6 && a.y + a.height <= q.y + 1;                       // the quantity beside the supplier, the button over them, none over another
  await p.setViewportSize({ width: 360, height: 800 }); await p.waitForTimeout(150); out.cut = await p.evaluate(() => [...document.querySelectorAll('#prBody .spIn')].filter((x) => x.scrollWidth > x.clientWidth + 1).length);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheOrderIsAList(APICase):
    def setUp(self):
        super().setUp()
        purch, today = Purchasing(self.db, self.s), local_today()
        items = [cat.create_item(self.db, self.ctx, {"name_en": f"Zanorder {chr(65 + i)}{chr(75 + i % 9)}x 120 mg/5 ml syrup {i + 1}00 ml", "public_price": 3000 + 100 * i}) for i in range(24)]
        with self.db.transaction():
            for k, item in enumerate(items):
                end = today.replace(day=1)
                for _ in range(12):
                    last = end - timedelta(days=1)
                    end = last.replace(day=1)
                    self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start, period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                    (new_id(), self.ctx.org_id, self.ctx.branch_id, item, end.isoformat(), last.isoformat(), 20 + k))
            late = inv.get_or_create_batch(self.db, self.ctx, items[0], "OLD", (today - timedelta(days=40)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=items[0], qty_delta=1, batch_id=late, movement_type="purchase", unit_cost=Decimal("1"))      # the red warning at the bottom of the glass
        for n, discount in enumerate((2000, 1800, 1500)):
            i = purch.create_manual(self.ctx, supplier_id=cat.create_supplier(self.db, self.ctx, name=f"مورد تجربة {n + 1}", supplier_type="company"))
            purch.update_header(self.ctx, i, {"invoice_no": f"S{n}"}, None)
            for k, item in enumerate(items):
                if n == 0 or k % 3 == n:
                    purch.add_line(self.ctx, i, {"item_id": item, "qty": 1, "public_price": 3000 + 100 * k, "discount_bp": discount + (900 if k % 3 == n else 0), "batch_no": "L",
                                                 "expiry_date": (today + timedelta(days=700)).strftime("%m/%Y")}, None)
            for x in purch.get(self.ctx, i)["issues"]:
                if x["level"] == "error" and not x["acknowledged"]:
                    purch.acknowledge(self.ctx, i, x["code"], "سعر تجربة مكتوب", x["line_id"], None)
            purch.approve(self.ctx, i, None)

    def test_low_rows_a_strip_that_stays_and_one_line_for_each_supplier(self):
        import os
        out = run_node(self, SCRIPT, "owner", OWNER_PW, os.environ.get("PHARM_SHOTS", ""))
        for width, low in (("1366", 52), ("1200", 72), ("900", 90), ("1600", 52)):                      # it was 137 at 1366
            r = out[width]
            self.assertEqual((r["n"], r["strip"], r["wide"]), (24, [True] * 3, 0), (width, r))
            self.assertLessEqual(r["tallest"], low, width)
        self.assertEqual(out["hidden"], 0)
        self.assertEqual((out["closed"], out["still"], out["one"]["lines"]), (False, True, 1), out)
        self.assertIn("منتظم: اتباع في 12 شهر من 12", out["why"])
        self.assertIn("مورد تجربة 1: ", out["why"])
        self.assertRegex(out["sum"], r"^في الطلبية: 24 صنف، \d+ علبة [\d,]+\.\d\d ج تقريبًا$")
        self.assertEqual(out["late"], out["true"])
        self.assertEqual((out["all"]["lines"], out["all"]["groups"]), (0, 3), out["all"])
        self.assertLessEqual(out["all"]["low"], 60)
        self.assertGreater(out["opened"], 0)
        self.assertEqual((out["390"]["strip"], out["390"]["wide"], out["apart"]), ([True] * 3, 0, True), out)
        self.assertEqual(out["cut"], 0)                                                                   # a supplier's name is read whole on the smallest phone
        self.assertLessEqual(out["390"]["tallest"], 300)                                                # it was 467


if __name__ == "__main__":
    import unittest
    unittest.main()
