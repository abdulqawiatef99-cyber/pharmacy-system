"""The claim's screen, rehearsed in a browser on 23/12/2026: what it lets through with a warning only has to be seen.

Two things can send the hospital a wrong amount and are not refused: an invoice paid in part at the counter (still claimed
whole) and an item with no cost on record (its cost counts as zero). Both were written in the colour of every other line:
the classes they carry have a colour inside the totals' boxes only. And a claim read again after a correction said
«المطالبة مسجلة» while the recorded one still had the old amount, until «حدّث المطالبة» is pressed. Invented data only."""
import re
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
  const [base, user, pw, from, to, lang] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({width: 1366, height: 768});
  await p.evaluate(async (c) => fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: c }), JSON.stringify({ lang }));
  await p.goto(base + '/#/hikma-claim');
  await p.reload();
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
  if (lang === 'en') { console.log(JSON.stringify(out)); await b.close(); return; }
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
        return d

    def recorded(self):
        """One invoice of the month before, and its claim recorded: (the period, the invoice, the amount on record)."""
        d = self.sold(self.pan, [{"method": "credit", "amount": 2000}])
        span = (self.start.isoformat(), self.end.isoformat())
        r = hk.claim(self.db, self.ctx, "shibin", *span)
        return span, d, hk.issue(self.db, self.ctx, "shibin", *span, expected=r["fingerprint"])["saved"]["total"]

    def what_is_wrong(self):
        """After the claim was recorded: an invoice paid in part at the counter, and an item nobody wrote the cost of."""
        self.sold(self.pan, [{"method": "cash", "amount": 500}, {"method": "credit", "amount": 1500}])
        bare = cat.create_item(self.db, self.ctx, {"name_en": "Probe With No Cost", "public_price": 3000})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=bare, qty_delta=2, movement_type="opening")
        self.sold(bare, [{"method": "credit", "amount": 3000}])

    def test_what_is_let_through_is_red_and_unrecorded_figures_are_not_called_recorded(self):
        span, _, first = self.recorded()
        self.what_is_wrong()
        out = run_node(self, SCRIPT, "owner", OWNER_PW, *span, "ar")

        def line(words, where):
            return next((x for x in out[where] if words in x["text"]), None)
        for words in ("اتدفع جزء منها عند الكاشير", "من غير تكلفة متسجلة", "لسه ماتسجلتش"):
            self.assertEqual(line(words, "read")["color"], out["red"], words)
        self.assertIn(f"{first / 100:,.2f}", line("لسه ماتسجلتش", "read")["text"])        # what is recorded, beside what he reads
        self.assertIsNone(line("المطالبة مسجلة", "read"))
        self.assertIsNone(line("لسه ماتسجلتش", "recorded"))
        self.assertIsNotNone(line("المطالبة مسجلة", "recorded"))

    def test_the_same_amount_of_other_invoices_is_not_called_recorded(self):
        """The recorded invoice came back whole inside the period and another of the same amount was sold: the total is the
        recorded one, the invoices behind it are not."""
        span, d, first = self.recorded()
        self.call("POST", f"/api/sales/{d['id']}/return", 200, json={"lines": {d["lines"][0]["id"]: 1}, "refund_method": "credit", "reason": "تجربة"})
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET created_at=? WHERE sale_id=?", (local_day_bounds(self.start)[0], d["id"]))
        self.sold(self.pan, [{"method": "credit", "amount": 2000}])
        again = hk.claim(self.db, self.ctx, "shibin", *span, regen=hk.issued_claims(self.db, self.ctx, "shibin")["claims"][0]["id"])
        self.assertEqual((again["total"], again["invoices"]), (first, 2))
        text = " ".join(x["text"] for x in run_node(self, SCRIPT, "owner", OWNER_PW, *span, "ar")["read"])
        self.assertIn("لسه ماتسجلتش", text)
        self.assertNotIn("المطالبة مسجلة", text)

    def test_the_same_number_of_invoices_and_the_same_total_of_other_goods(self):
        """The recorded invoice was cancelled and another was sold: as many invoices, and cost + half of the profit comes to the same amount, of goods that sell and cost another figure."""
        span, d, first = self.recorded()
        with self.db.transaction():                    # out of the month, as if it had never been of this claim
            self.db.execute("UPDATE sales SET customer_id=NULL WHERE id=?", (d["id"],))
        value = 2 * first - 1000
        other = cat.create_item(self.db, self.ctx, {"name_en": "Probe Of The Same Total", "public_price": value})
        self.stock(other, 1, "10")
        self.sold(other, [{"method": "credit", "amount": value}])
        again = hk.claim(self.db, self.ctx, "shibin", *span, regen=hk.issued_claims(self.db, self.ctx, "shibin")["claims"][0]["id"])
        self.assertEqual((again["total"], again["invoices"], again["pharmacy"]["value"]), (first, 1, value))
        out = {k: " ".join(x["text"] for x in v) for k, v in run_node(self, SCRIPT, "owner", OWNER_PW, *span, "ar").items() if k != "red"}
        self.assertIn("لسه ماتسجلتش", out["read"])
        self.assertNotIn("المطالبة مسجلة", out["read"])
        self.assertIn("المطالبة مسجلة", out["recorded"])                       # «حدّث المطالبة» was pressed: now it is
        self.assertNotIn("لسه ماتسجلتش", out["recorded"])

    def test_the_three_sentences_in_english(self):
        span, _, first = self.recorded()
        self.what_is_wrong()
        read = [x["text"] for x in run_node(self, SCRIPT, "owner", OWNER_PW, *span, "en")["read"] if x["coloured"] and x["text"].startswith("⚠")]
        self.assertEqual([x for x in read if re.search("[\u0600-\u06ff]", x)], [])
        self.assertIn(f"⚠ These figures are not recorded yet: the recorded claim is {first / 100:,.2f} EGP. Check them and press «Update the claim».", read)
        self.assertEqual([x.split(":")[0] for x in read[1:]],
                         ["⚠ 1 items have no recorded cost", "⚠ 1 invoices were paid in part at the counter (5.00 EGP)"])
