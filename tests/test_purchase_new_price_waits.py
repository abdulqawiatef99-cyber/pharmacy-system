"""A new public price in a purchase, approved by someone who may not change a price (the pharmacist's second day, 24/12/2026).

He typed 60.00 for 56.00 and confirmed «تأكيد الأسعار»; the boxes, printed 60.00, were sold at 56.00, and only the owner's bell said so. The rule
stays (the price is the owner's); now he is told before he approves what the boxes will be sold at, and the owner's PIN can let the price in there.
Synthetic data only."""
from datetime import timedelta

from app.catalog import service as cat
from app.purchasing.service import Purchasing
from app.sales.service import Sales, local_today
from tests.helpers import needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H
from tests.test_approval_says_what import PW, Box


class NewPrice(Box):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, self.s0)
        self.pharm = self.a
        self.http_login("hany", PW, client=self.pharm)                        # a pharmacist with his default rights: he approves, the price is not his
        self.assertFalse(self.pctx.can("items.price"))
        self.assertTrue(self.pctx.can("purchases.approve"))
        self.fresh = cat.create_item(self.db, self.ctx, {"name_en": "Zanfresh 10 tab", "public_price": 5600})      # nothing of it on the shelf
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")

    def invoice(self, *lines):
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        for n, (item, price) in enumerate(lines):
            self.p.add_line(self.ctx, i, {"item_id": item, "qty": 2, "public_price": price, "discount_bp": 2000, "batch_no": f"N{n}",
                                          "expiry_date": (local_today() + timedelta(days=700)).strftime("%m/%Y")}, None, picked=True)
        return i

    def look(self, i):
        r = self.pharm.get(f"/api/purchases/{i}/approve", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def go(self, i, review, *, token=None, key=None, **more):
        return self.send("POST", f"/api/purchases/{i}/approve", {"version": review["version"], "price_token": review["token"],
                         "price_decisions": {c["item_id"]: {"mode": "keep", "batches": []} for c in review["changes"]}, **more}, token=token, key=key)

    def prices(self, item):
        """The card's price, and what each lot is sold at."""
        card = self.db.one("SELECT public_price p FROM items WHERE id=?", (item,))["p"]
        return card, sorted(r["p"] for r in self.db.all("SELECT coalesce(b.public_price, i.public_price) p FROM stock_balances s JOIN batches b ON b.id=s.batch_key"
                                                        " JOIN items i ON i.id=s.item_id WHERE s.item_id=? AND s.qty>0", (item,)))


class TestTheServer(NewPrice):
    def test_what_waits_is_said_before_anything_is_written(self):
        i = self.invoice((self.cream, 48000), (self.fresh, 6000))
        waits = self.look(i)["waits"]
        self.assertEqual([(w["name"], w["old"], w["new"]) for w in waits], [("Tenprilex 5mg cream", 45000, 48000), ("Zanfresh 10 tab", 5600, 6000)])
        self.assertEqual(self.look(self.invoice((self.cream, 45000)))["waits"], [])              # the registered price: nothing to ask
        self.assertEqual(self.p.price_review(self.ctx, i)["waits"], [])                            # the owner sets it himself

    def test_without_the_owner_the_registered_price_stays_and_he_is_told(self):
        i = self.invoice((self.cream, 48000), (self.fresh, 6000))
        r = self.go(i, self.look(i))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.prices(self.cream), self.prices(self.fresh)), ((45000, [45000, 45000]), (5600, [5600])))
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications WHERE kind='price_not_applied' AND entity_id=?", (i,))["n"], 1)

    def test_the_owners_pin_lets_the_new_price_in(self):
        i = self.invoice((self.cream, 48000), (self.fresh, 6000))
        review = self.look(i)
        asked = self.refused(self.go(i, review, with_prices=True), "items.price")
        self.assertEqual(self.p.get(self.ctx, i)["invoice"]["status"], "draft")                    # refused whole
        self.assertEqual(self.said(asked)[-6:], [("الصنف", "Tenprilex 5mg cream"), ("السعر الآن", "450.00 ج"), ("السعر الجديد", "480.00 ج"),
                                                 ("الصنف", "Zanfresh 10 tab"), ("السعر الآن", "56.00 ج"), ("السعر الجديد", "60.00 ج")])
        r = self.go(i, review, with_prices=True, key=f"k{self.n}", token=self.approve(asked)["token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.prices(self.cream), self.prices(self.fresh)), ((48000, [45000, 48000]), (6000, [6000])))      # what stood on the shelf keeps its price
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications WHERE kind='price_not_applied'")["n"], 0)

    def test_who_may_neither_approve_nor_price_is_asked_for_both_and_nothing_is_written_between(self):
        i = self.invoice((self.fresh, 6000))
        self.http_login("asst", PW, client=self.pharm)
        review, key, token = self.look(i), "both", None
        self.assertEqual([(w["old"], w["new"]) for w in review["waits"]], [(5600, 6000)])
        for right in ("purchases.approve", "items.price"):
            asked = self.refused(self.go(i, review, with_prices=True, key=key, token=token), right)
            self.assertEqual(self.p.get(self.ctx, i)["invoice"]["status"], "draft")
            r = self.pharm.post("/api/approvals/check", headers={**H, "X-Approver": self.owner, "X-Approver-Pin": "9753"}, json={
                "permission": right, "method": "POST", "path": f"/api/purchases/{i}/approve", "challenge": asked["challenge"], "previous": token})
            self.assertEqual(r.status_code, 200, r.text)
            token = r.json()["token"]
        self.assertEqual(self.go(i, review, with_prices=True, key=key, token=token).status_code, 200)
        self.assertEqual(self.prices(self.fresh), (6000, [6000]))

    def test_only_a_true_asks_for_it(self):
        for value in (None, 0, "true", "", []):
            i = self.invoice((self.fresh, 6000))
            self.assertEqual(self.go(i, self.look(i), with_prices=value).status_code, 200, value)
        self.assertEqual(self.prices(self.fresh)[0], 5600)


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, first, second, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  p.on('dialog', (d) => d.accept());
  const out = {}, open = async (id) => { await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + id); await p.waitForSelector('#approve'); await p.click('#approve'); await p.waitForSelector('dialog[open] [value=later]'); };
  const words = async (s) => (await p.locator(s).innerText()).replace(/\s+/g, ' ').trim();
  await open(first); out.box = await words('dialog[open]'); if (shot) await p.screenshot({ path: shot + '-price.png' });
  await p.click('dialog[open] [value=later]'); await p.waitForFunction(() => /تم اعتماد الفاتورة/.test(document.querySelector('#toast').innerText)); out.later = await words('#toast');
  await open(second); await p.click('dialog[open] [value=cancel]'); await p.waitForFunction(() => !document.querySelector('dialog[open]')); out.back = await p.locator('#approve').count();
  await p.click('#approve'); await p.click('dialog[open] [value=ask]'); await p.click('dialog[open] [value=approve]');      // then, as for the owner, what becomes of the boxes on the shelf
  await p.waitForSelector('dialog[open] input[type=password], dialog[open] input[inputmode=numeric]');
  out.asked = await words('dialog[open]'); if (shot) await p.screenshot({ path: shot + '-pin.png' });
  const pin = p.locator('dialog[open] input[type=password], dialog[open] input[inputmode=numeric]').first(); await pin.fill('9753'); await pin.press('Enter');
  await p.waitForFunction(() => /تم اعتماد الفاتورة/.test(document.querySelector('#toast').innerText) && !document.querySelector('#approve')); out.done = await words('#toast');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(NewPrice):
    def test_he_is_told_and_chooses(self):
        import os
        first, second = self.invoice((self.fresh, 6000)), self.invoice((self.fresh, 6100))
        out = run_node(self, SCREEN, "hany", PW, first, second, os.environ.get("PHARM_SHOTS", ""))
        self.assertIn("المسجل 56.00 ج، والمكتوب في الفاتورة 60.00 ج", out["box"])
        self.assertIn("هتتباع بالسعر المسجل", out["box"])
        self.assertEqual(out["later"], "تم اعتماد الفاتورة وإضافتها للمخزون، والسعر الجديد مستني المالك")
        self.assertEqual(out["back"], 1)                                                            # «رجوع»: nothing is approved
        self.assertIn("61.00 ج", out["asked"])
        self.assertEqual(out["done"], "تم اعتماد الفاتورة وإضافتها للمخزون")
        self.assertEqual(self.prices(self.fresh), (6100, [5600, 6100]))


if __name__ == "__main__":
    import unittest
    unittest.main()
