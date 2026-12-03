"""Owner request 23 (2/12): the purchase line remembers the last discount this item came at from the SAME
supplier and shows it as a suggestion the user may take and edit. It is never applied by itself: the lookup only
reads, and the screen writes the percent only when the suggestion is pressed. Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from app.catalog import service as catalog
from app.core.errors import Forbidden, NotFound
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

FUT = (date.today() + timedelta(days=700)).isoformat()
ROOT = Path(__file__).resolve().parent.parent


class TestLastSupplierDiscount(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.p = Purchasing(self.db, self.s)
        self.sup = catalog.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.other = catalog.create_supplier(self.db, self.ctx, name="Synthetic Other", supplier_type="company")
        self.item = catalog.create_item(self.db, self.ctx, {"name_en": "Remember tab", "public_price": 4000})
        self.n = 0

    def invoice(self, sup, discount_bp, day, *, approve=True, item=None):
        self.n += 1
        inv = self.p.create_manual(self.ctx, supplier_id=sup)
        self.p.update_header(self.ctx, inv, {"invoice_no": f"L-{self.n}", "invoice_date": day}, None)
        self.p.add_line(self.ctx, inv, {"item_id": item or self.item, "qty": 2, "public_price": 4000,
                                        "discount_bp": discount_bp, "batch_no": f"B{self.n}", "expiry_date": FUT}, None)
        if approve:
            self.p.approve(self.ctx, inv, None)
        return inv

    def ask(self, sup=None, item=None, ctx=None):
        draft = self.p.create_manual(self.ctx, supplier_id=sup or self.sup)
        return self.p.last_supplier_discount(ctx or self.ctx, draft, item or self.item)

    def test_latest_approved_invoice_of_the_same_supplier(self):
        day = date.today()
        self.invoice(self.sup, 2000, (day - timedelta(days=9)).isoformat())
        newest = self.invoice(self.sup, 2250, (day - timedelta(days=3)).isoformat())
        self.invoice(self.other, 3000, (day - timedelta(days=1)).isoformat())      # another supplier: not his
        got = self.ask()
        self.assertEqual(got["discount_bp"], 2250)
        self.assertEqual(got["invoice_id"], newest)
        self.assertEqual(got["invoice_no"], "L-2")
        self.assertEqual(got["date"], (day - timedelta(days=3)).isoformat())
        self.assertEqual(self.ask(sup=self.other)["discount_bp"], 3000)

    def test_cancelled_and_draft_invoices_are_ignored(self):
        day = date.today().isoformat()
        self.invoice(self.sup, 1500, (date.today() - timedelta(days=5)).isoformat())
        gone = self.invoice(self.sup, 4000, day)
        self.p.cancel(self.ctx, gone, "اختبار", None)
        self.invoice(self.sup, 3500, day, approve=False)
        self.assertEqual(self.ask()["discount_bp"], 1500)

    def test_nothing_to_suggest(self):
        self.assertIsNone(self.ask())                                              # never bought from him
        draft = self.p.create_manual(self.ctx)                                     # no supplier chosen yet
        self.assertIsNone(self.p.last_supplier_discount(self.ctx, draft, self.item))
        other_item = catalog.create_item(self.db, self.ctx, {"name_en": "Unrelated cap", "public_price": 4000})
        self.invoice(self.sup, 1000, date.today().isoformat(), item=other_item)
        self.assertIsNone(self.ask())

    def test_the_lookup_only_reads_and_the_line_is_never_filled(self):
        self.invoice(self.sup, 2250, date.today().isoformat())
        draft = self.p.create_manual(self.ctx, supplier_id=self.sup)
        before = self.db.one("SELECT count(*) c FROM audit_log")["c"]
        self.p.last_supplier_discount(self.ctx, draft, self.item)
        self.assertEqual(self.db.one("SELECT count(*) c FROM audit_log")["c"], before)
        self.p.add_line(self.ctx, draft, {"item_id": self.item, "qty": 1, "public_price": 4000, "discount_bp": 0,
                                          "batch_no": "Z", "expiry_date": FUT}, None)
        line = self.p.get(self.ctx, draft)["lines"][0]
        self.assertEqual(line["discount_bp"], 0)                                   # what was typed, not the memory

    def test_permission_and_other_org(self):
        self.invoice(self.sup, 2250, date.today().isoformat())
        draft = self.p.create_manual(self.ctx, supplier_id=self.sup)
        nobody = replace(self.ctx, permissions=frozenset({"items.read"}))
        with self.assertRaises(Forbidden):
            self.p.last_supplier_discount(nobody, draft, self.item)
        with self.assertRaises(NotFound):
            self.p.last_supplier_discount(self.ctx, "no-such-invoice", self.item)

    def test_route(self):
        self.invoice(self.sup, 2250, date.today().isoformat())
        draft = self.p.create_manual(self.ctx, supplier_id=self.sup)
        r = self.c.get(f"/api/purchases/{draft}/last-discount?item={self.item}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["last"]["discount_bp"], 2250)
        r = self.c.get(f"/api/purchases/{draft}/last-discount?item=nothing", headers=H)
        self.assertEqual(r.json(), {"last": None})

    def test_screen_suggests_and_never_fills_by_itself(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="qaLastDisc"', js)
        self.assertIn("/last-discount?item=", js)
        start = js.index("const suggestDiscount")
        block = js[start:js.index("};", start)]
        self.assertNotIn('$("#qaDisc").value =', block)            # showing the suggestion writes nothing in the field
        self.assertIn('$("#qaLastDisc", picker).addEventListener("click"', js)
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"آخر خصم من نفس المورد": "Last discount from this supplier",', en)


BROWSER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, otherSupplier] = process.argv.slice(1);
""" + LOGIN + r"""
  p.on('dialog', d => d.dismiss());
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/purchases/' + invoice);
  await p.waitForSelector(`#qa[data-invoice="${invoice}"] #qaQ`);
  const hiddenFirst = await p.locator('#qaLastDisc').isHidden();
  await p.fill('#qaQ', 'Remember tab');
  await p.locator('#qaRes [data-qa]').first().click();
  await p.locator('#qaLastDisc').waitFor({ state: 'visible' });
  const text = await p.locator('#qaLastDisc').innerText();
  const before = await p.inputValue('#qaDisc');
  await p.fill('#qaNet', '39');
  await p.locator('#qaLastDisc').click();
  const taken = await p.inputValue('#qaDisc');
  const net = await p.inputValue('#qaNet');
  await p.fill('#qaDisc', '20');
  const edited = await p.inputValue('#qaDisc');
  await p.selectOption('[data-h="supplier_id"]', otherSupplier);
  await p.locator('#qaLastDisc').waitFor({ state: 'hidden' });
  const picked = await p.inputValue('#qaQ');
  const otherText = await p.locator('#qaLastDisc').textContent();
  await p.fill('#qaQ', 'Unrelated');
  await p.waitForTimeout(600);
  const hiddenAfter = await p.locator('#qaLastDisc').isHidden();
  console.log(JSON.stringify({ hiddenFirst, text, before, taken, net, edited, picked, otherText, hiddenAfter }));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSuggestionOnScreen(APICase):
    def test_shown_not_typed_until_pressed_then_editable(self):
        p = Purchasing(self.db, self.s)
        sup = catalog.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Remember tab", "public_price": 4000})
        catalog.create_item(self.db, self.ctx, {"name_en": "Unrelated cap", "public_price": 4000})
        old = p.create_manual(self.ctx, supplier_id=sup)
        p.update_header(self.ctx, old, {"invoice_no": "L-1", "invoice_date": date.today().isoformat()}, None)
        p.add_line(self.ctx, old, {"item_id": item, "qty": 2, "public_price": 4000, "discount_bp": 2250,
                                   "batch_no": "B1", "expiry_date": FUT}, None)
        p.approve(self.ctx, old, None)
        draft = p.create_manual(self.ctx, supplier_id=sup)
        other = catalog.create_supplier(self.db, self.ctx, name="Synthetic Other", supplier_type="company")
        out = run_node(self, BROWSER, "owner", OWNER_PW, draft, other)
        self.assertTrue(out["hiddenFirst"])
        self.assertIn("آخر خصم من نفس المورد: 22.5%", out["text"])
        self.assertEqual(out["before"], "")                 # shown, not typed
        self.assertEqual(out["taken"], "22.5")              # typed only when pressed
        self.assertEqual(out["net"], "")                    # a typed pharmacist price no longer overrides it at save
        self.assertEqual(out["edited"], "20")               # and still editable
        # the supplier changed with the item still picked: the first supplier's discount is no longer offered
        self.assertIn("remember tab", out["picked"].lower())
        self.assertTrue(out["hiddenAfter"])                 # gone when the item is no longer picked
