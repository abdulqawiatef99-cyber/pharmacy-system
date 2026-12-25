"""A purchase line whose reason was accepted says so, with the reason (the pharmacist's second day, 24/12/2026). It said «⛔ … اكتب السبب» for ever: on the
draft after he had written it, and on the approved invoice, where nothing can be written any more. Synthetic data only."""
from datetime import timedelta

from app.catalog import service as catalog
from app.purchasing.service import Purchasing
from app.sales.service import local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

REASON = "المورد وافق على الفرق"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, ...ids] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  const out = [];
  for (const id of ids) {
    await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + id); await p.waitForSelector('[data-purchase-line]');
    out.push(await p.locator('[data-purchase-line]').evaluateAll((rows) => rows.map((r) => ({ said: r.querySelector('.pu-said').textContent.replace(/\s+/g, ' ').trim(), red: r.classList.contains('has-err') }))));
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheAcceptedReason(APICase):
    def test_on_the_draft_and_on_the_approved_invoice(self):
        purch = Purchasing(self.db, self.s)
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Zanreason 20 tab", "public_price": 4000})
        supplier = catalog.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")

        def invoice(no, total):
            i = purch.create_manual(self.ctx, supplier_id=supplier)
            purch.update_header(self.ctx, i, {"invoice_no": no}, None)
            purch.add_line(self.ctx, i, {"item_id": item, "qty": 1, "public_price": 4000, "discount_bp": 2000, "line_total": total,
                                         "expiry_date": (local_today() + timedelta(days=700)).strftime("%m/%Y")}, None)
            return i

        asked, accepted, approved = invoice("A1", 3700), invoice("A2", 3600), invoice("A3", 3500)            # 32.00 is what the line makes
        for i in (accepted, approved):
            for x in purch.get(self.ctx, i)["issues"]:
                if x["level"] == "error":
                    purch.acknowledge(self.ctx, i, x["code"], REASON, x["line_id"], None)
        purch.approve(self.ctx, approved, None)
        first, second, third = run_node(self, SCRIPT, "owner", OWNER_PW, asked, accepted, approved)
        self.assertTrue(first[0]["red"] and first[0]["said"].startswith("⛔"), first)                              # not accepted yet: as before
        for row in (second[0], third[0]):
            self.assertFalse(row["red"], row)
            self.assertNotIn("⛔", row["said"])
            self.assertIn(f"✓ اتقبل: {REASON}", row["said"])


if __name__ == "__main__":
    import unittest
    unittest.main()
