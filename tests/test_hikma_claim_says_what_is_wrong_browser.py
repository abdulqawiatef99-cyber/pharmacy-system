"""The claim's screen, rehearsed in a browser on 23/12/2026: what it lets through with a warning only has to be seen.

Two things can send the hospital a wrong amount and are not refused: an invoice paid in part at the counter (still claimed
whole) and an item with no cost on record (its cost counts as zero). Both were written in the colour of every other line:
the classes they carry have a colour inside the totals' boxes only. And a claim read again after a correction said
«المطالبة مسجلة» while the recorded one still had the old amount, until «حدّث المطالبة» is pressed. Invented data only."""
from datetime import timedelta

from app.catalog import service as cat
from app.core.clock import local_day_bounds, local_today
from app.inventory import service as inv
from app.reports import hikma_claim as hk
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_money_wiring import WiringCase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, from, to] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({width: 1366, height: 768});
  await p.goto(base + '/#/hikma-claim');
  await p.locator('#hkLine p').first().waitFor();
  const dmy = iso => iso.split('-').reverse().join('/');
  await p.locator('#hkGo:not([disabled])').waitFor();
  await p.locator('#hkF').fill(dmy(from)); await p.locator('#hkT').fill(dmy(to));
  await p.locator('#hkGo').click();
  await p.locator('#hkRegen').waitFor();                         // the month was recorded: he writes why and reads it again
  await p.locator('#hkWhy').fill('فاتورة اتضافت بعد التسجيل');
  await p.locator('#hkRegen').click();
  await p.locator('#hkOut .totals').waitFor();
  const seen = async () => await p.evaluate(() => {
    const plain = getComputedStyle(document.querySelector('#hkOut h2')).color;
    return [...document.querySelectorAll('#hkOut > p')].map((x) => ({ text: x.innerText, coloured: getComputedStyle(x).color !== plain, color: getComputedStyle(x).color }));
  });
  const out = { red: await p.evaluate(() => { const d = document.createElement('i'); d.style.color = 'var(--err)'; document.body.append(d); return getComputedStyle(d).color; }), read: await seen() };
  await p.locator('#hkSave').click();
  await p.locator('#hkOut p.t-ok').filter({ hasText: 'المطالبة مسجلة' }).waitFor();
  out.recorded = await seen();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheClaimSaysWhatIsWrong(WiringCase):
    def setUp(self):
        super().setUp()
        self.end = local_today().replace(day=1) - timedelta(days=1)
        self.start = self.end.replace(day=1)
        self.cust = self.call("POST", "/api/customers", 201, json={"name": "Synthetic branch", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.cust)

    def sold(self, item, payments):
        d = self.sell(item, payments=payments, customer=self.cust, units=1)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (local_day_bounds(self.start)[0], d["id"]))

    def test_what_is_let_through_is_red_and_unrecorded_figures_are_not_called_recorded(self):
        self.sold(self.pan, [{"method": "credit", "amount": 2000}])
        span = (self.start.isoformat(), self.end.isoformat())
        r = hk.claim(self.db, self.ctx, "shibin", *span)
        first = hk.issue(self.db, self.ctx, "shibin", *span, expected=r["fingerprint"])["saved"]["total"]
        # after it was recorded: an invoice paid in part at the counter, and an item nobody wrote the cost of
        self.sold(self.pan, [{"method": "cash", "amount": 500}, {"method": "credit", "amount": 1500}])
        bare = cat.create_item(self.db, self.ctx, {"name_en": "Probe With No Cost", "public_price": 3000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=bare, qty_delta=2, movement_type="opening")
        self.sold(bare, [{"method": "credit", "amount": 3000}])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, *span)

        def line(words, where):
            return next((x for x in out[where] if words in x["text"]), None)
        for words in ("اتدفع جزء منها عند الكاشير", "من غير تكلفة متسجلة", "لسه ماتسجلتش"):
            self.assertEqual(line(words, "read")["color"], out["red"], words)
        self.assertIn(f"{first / 100:,.2f}", line("لسه ماتسجلتش", "read")["text"])        # what is recorded, beside what he reads
        self.assertIsNone(line("المطالبة مسجلة", "read"))
        self.assertIsNone(line("لسه ماتسجلتش", "recorded"))
        self.assertIsNotNone(line("المطالبة مسجلة", "recorded"))
