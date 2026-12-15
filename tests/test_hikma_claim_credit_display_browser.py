"""A negative claim is a hospital credit, not a negative amount to collect. Real Chromium; synthetic sales."""
import os
from datetime import timedelta

from app.catalog import service as cat
from app.core.clock import local_day_bounds, local_today
from app.reports import hikma_claim as hk
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_money_wiring import WiringCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, save, picture, from, to] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({width: 1366, height: 800});
  await p.goto(base + '/#/hikma-claim');
  await p.locator('#hkOut .totals').waitFor();
  const dmy = iso => iso.split('-').reverse().join('/');
  await p.locator('#hkF').fill(dmy(from));
  await p.locator('#hkT').fill(dmy(to));
  const report = p.waitForResponse(r => r.url().includes('/api/reports/hikma-claim?') && r.url().includes(`from=${from}&to=${to}`));
  await p.locator('#hkGo').click();
  const res = await report;
  if (!res.ok()) throw Error(await res.text());
  const raw = await res.json();
  await p.locator('#hkGo:not([disabled])').waitFor();
  const totals = p.locator('#hkOut .totals');
  await totals.waitFor();
  const out = {
    due: await totals.getByText('إجمالي مستحقات الفترة', {exact: false}).locator('b').innerText(),
    net: await totals.getByText('صافي الفترة', {exact: false}).locator('b').innerText(),
    total: await totals.getByText('إجمالي المطلوب', {exact: false}).locator('b').innerText(),
    credits: await p.locator('#hkOut p').filter({hasText: 'رصيد لصالح المستشفى'}).locator('b').allTextContents(),
    raw: [raw.due, raw.total, raw.net],
    paid: [raw.paid_at_counter, raw.part_paid_at_counter],
    warnings: await p.locator('#hkOut p.t-warn, #hkOut p.t-err').allTextContents(),
  };
  if (picture) await p.locator('#hkOut').screenshot({path: picture});
  if (save === 'yes') {
    const issue = p.waitForResponse(r => r.url().endsWith('/api/reports/hikma-claim/issue'));
    await p.locator('#hkSave').click();
    const response = await issue;
    if (!response.ok()) throw Error(await response.text());
    const recorded = await response.json();
    out.saved = [recorded.claim.due, recorded.claim.total, recorded.claim.net];
    await p.locator('#hkOut').getByText('المطالبة مسجلة', {exact: false}).waitFor();
    await p.locator('#hkGo').click();
    await p.locator('#hkRegen').waitFor();
    out.savedNotice = await p.locator('#hkOut p.t-warn').first().innerText();
    out.savedCredit = await p.locator('#hkOut p').filter({hasText: 'رصيد لصالح المستشفى'}).locator('b').allTextContents();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestHospitalCreditDisplay(WiringCase):
    def setUp(self):
        super().setUp()
        self.end = local_today().replace(day=1) - timedelta(days=1)
        self.start = self.end.replace(day=1)
        self.cust = self.call("POST", "/api/customers", 201,
                              json={"name": "Synthetic Hikma credit", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 19 EGP", "pack_size": 1,
                                                       "public_price": 1900})
        self.stock(self.item, 20, "15.76")

    def sold(self, day, units, cash=0):
        credit = units * 1900 - cash
        payments = [{"method": method, "amount": amount}
                    for method, amount in (("cash", cash), ("credit", credit)) if amount]
        sale = self.sell(self.item, payments=payments, customer=self.cust, units=units)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?",
                            (local_day_bounds(day)[0], sale["id"]))
        return sale

    def show(self, save=False, picture=""):
        return run_node(self, SCRIPT, "owner", OWNER_PW, "yes" if save else "no", picture,
                        self.start.isoformat(), self.end.isoformat())

    def test_credit_is_shown_separately_and_the_negative_claim_still_saves(self):
        old_end = self.start - timedelta(days=1)
        old_period = (old_end.replace(day=1).isoformat(), old_end.isoformat())
        sale = self.sold(old_end, 1)
        claim = hk.claim(self.db, self.ctx, "shibin", *old_period)
        self.assertEqual(claim["due"], 1738)
        hk.issue(self.db, self.ctx, "shibin", *old_period, expected=claim["fingerprint"])
        self.call("POST", f"/api/sales/{sale['id']}/return", json={
            "lines": {sale["lines"][0]["id"]: 1}, "refund_method": "credit", "reason": "مرتجع تجربة"})
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE sale_id=?",
                            (local_day_bounds(self.start)[0], sale["id"]))
        out = self.show(save=True, picture=os.environ.get("PHARM_HIKMA_CREDIT_SCREENSHOT", ""))
        self.assertEqual((out["due"], out["total"], out["credits"]), ("0.00", "0.00", ["17.38"]))
        self.assertEqual(out["net"], "-10,017.38")
        self.assertEqual(out["raw"], [-1738, -1738, -1001738])
        self.assertEqual(out["saved"], out["raw"])
        self.assertIn("بإجمالي 0.00", out["savedNotice"])
        self.assertEqual(out["savedCredit"], ["17.38"])
        saved = self.db.one("SELECT due, total, net FROM hikma_claims WHERE date_to=?", (self.end.isoformat(),))
        self.assertEqual(tuple(saved), tuple(out["raw"]))

    def test_zero_positive_and_counter_paid_warnings_are_unchanged(self):
        zero = self.show()
        self.assertEqual((zero["due"], zero["total"], zero["credits"]), ("0.00", "0.00", []))
        self.sold(self.start, 2, cash=1900)
        self.sold(self.start, 1, cash=1900)
        positive = self.show()
        self.assertEqual((positive["due"], positive["total"], positive["credits"]), ("34.76", "34.76", []))
        self.assertEqual(positive["paid"], [1900, 1900])
        self.assertTrue(any("فمش محسوبة في المطالبة" in text for text in positive["warnings"]))
        self.assertTrue(any("لسه محسوبة كلها في المطالبة. راجعها واخصم المدفوع" in text
                            for text in positive["warnings"]))
