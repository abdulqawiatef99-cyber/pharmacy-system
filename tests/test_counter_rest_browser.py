"""Small things left from the testers' day at the counter (23/12/2026): a name typed with the cursor on nothing went nowhere, a scan beside the
printer's card was lost, a code typed in Arabic digits found nothing, a refusal did not name the item, a colleague's invoice was
«لا يوجد», and a medicine with no price was told to be a service. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import search
from app.core import accounts
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden
from app.core.messages import MESSAGES
from app.catalog import service as catalog
from app.inventory import service as inventory
from app.sales import customers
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
  const out = {}, nowhere = () => p.evaluate(() => { document.activeElement?.blur(); return document.activeElement === document.body; });
  await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForTimeout(400);
  out.nowhere = await nowhere();
  await p.keyboard.type('zanad', { delay: 90 }); out.typed = await p.evaluate(() => [document.querySelector('#posQ').value, document.activeElement.id]);
  await p.waitForSelector('#posRes [data-add], #posRes button'); await p.keyboard.press('Enter'); await p.waitForFunction(() => document.querySelectorAll('#posCart tr [data-rm]').length === 1);
  // on a button of the line, and Arabic letters: the same
  await p.locator('#posCart [data-rm]').first().focus(); const cdp = await p.context().newCDPSession(p);
  for (const type of ['keyDown', 'keyUp']) await cdp.send('Input.dispatchKeyEvent', { type, key: 'ز', code: 'KeyC', ...(type === 'keyDown' ? { text: 'ز' } : {}) });
  out.button = await p.evaluate(() => [document.querySelector('#posQ').value, document.activeElement.id]);
  await p.fill('#posQ', '');
  // a digit is left to the scanner
  await nowhere(); await p.keyboard.press('7'); await p.waitForTimeout(200); out.digit = await p.evaluate(() => document.querySelector('#posQ').value);
  // the printer's card is open and the cursor stands on nothing: the box is still heard
  await p.evaluate(() => { const d = document.createElement('dialog'); d.className = 'soft'; d.id = 'printChoice'; d.innerHTML = '<form method="dialog"><button value="cancel">x</button></form>'; document.body.append(d); d.show(); document.activeElement?.blur(); });
  await p.waitForTimeout(300);
  for (const k of '6221234567890') await p.keyboard.press(k); await p.keyboard.press('Enter');
  await p.waitForFunction(() => /2/.test([...document.querySelectorAll('#posCart tr')].map((r) => r.querySelector('[data-qty]')?.value || r.querySelector('.qty b')?.innerText || '').join(' ')), null, { timeout: 6000 }).catch(() => {});
  out.lines = await p.evaluate(() => [...document.querySelectorAll('#posCart tr')].map((r) => r.querySelector('[data-qty]')?.value || r.querySelector('.qty b')?.innerText).filter(Boolean));
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Counter(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)
        self.s = Sales(self.db)
        self.zan = self.stock("Zanadex 500 Tab", 5, barcode="6221234567890")

    def stock(self, name, units, barcode=None):
        item = catalog.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 1000})
        with self.db.transaction():
            b = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=units, batch_id=b, movement_type="purchase", unit_cost=Decimal("5"))
            if barcode:
                self.db.execute("INSERT INTO item_barcodes (org_id, barcode, item_id) VALUES (?,?,?)", (self.ctx.org_id, barcode, item))
        return item


class TestWords(Counter):
    def test_a_code_in_arabic_digits_is_the_same_code(self):
        for q in ("6221234567890", "٦٢٢١٢٣٤٥٦٧٨٩٠"):
            for scan in (False, True):
                r = search.search(self.db, self.ctx, q, 8, scan=scan)
                self.assertEqual([i["id"] for i in r["items"]], [self.zan], (q, scan))

    def test_an_arabic_name_typed_with_the_keyboard_on_english(self):
        for en, ar in (("Concorix 5 Tab", "كونكوريكس 5 اقراص"), ("Kavolin 10 Tab", "كافولين 10 اقراص"), ("K V Jelly", "كي في جيل"), ("Depalix, 200 Tab", "ديباليكس 200")):
            catalog.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "pack_size": 1, "public_price": 1000})
        first = lambda q: search.search(self.db, self.ctx, q, 8)["items"][0]["name_en"]      # noqa: E731
        self.assertEqual(first(";,k;,v"), "Concorix 5 Tab")                 # «كونكور»: it gave the names that hold a k and a v
        self.assertEqual((first("k v"), first("depalix, 200"), first("concorix")), ("K V Jelly", "Depalix, 200 Tab", "Concorix 5 Tab"))

    def test_the_refusal_names_what_ran_out(self):
        items = [self.zan, self.stock("Vexal Syrup", 1), self.stock("Qorin Cream", 1)]
        a, b = self.s.create(self.ctx), self.s.create(self.ctx)
        for i in items:
            self.s.add_line(self.ctx, a, i, packs=1)
        for i in items[1:]:
            self.s.add_line(self.ctx, b, i, packs=1)
        self.s.complete(self.ctx, b, paid_cash=2000)
        with self.assertRaises(Conflict) as e:
            self.s.complete(self.ctx, a, paid_cash=3000)
        self.assertEqual(e.exception.code, "line_problems")
        for name in ("«Vexal Syrup»", "«Qorin Cream»"):
            self.assertIn(name, str(e.exception))
        self.assertNotIn("Zanadex", str(e.exception))

    def test_what_a_colleague_sold_is_never_said_to_be_nothing(self):
        c = self.s.create_customer(self.ctx, name="عميل وهمي", phone="01000000044", credit_limit=0)
        sale = self.s.create(self.ctx, c)
        self.s.add_line(self.ctx, sale, self.zan, packs=1)
        self.s.complete(self.ctx, sale, paid_cash=1000)
        self.assertEqual((len(customers.profile(self.db, self.ctx, c)["sales"]), customers.profile(self.db, self.ctx, c)["sales_not_shown"]), (1, 0))
        accounts.add_user(self.db, self.ctx, username="helper", full_name="Helper", password="Helper-Pass-2026", role_code="assistant")
        low = accounts.resolve_session(self.db, accounts.login(self.db, "helper", "Helper-Pass-2026")["token"])
        p = customers.profile(self.db, low, c)
        self.assertEqual((p["sales"], p["sales_not_shown"]), ([], 1))

    def test_a_medicine_with_no_price_is_never_told_to_be_a_service(self):
        self.assertNotIn("خدمة", MESSAGES["catalog.price_permission_required"]["ar"])
        with self.assertRaises(Forbidden) as e:
            catalog.create_item(self.db, replace(self.ctx, role_code="pharmacist", permissions=self.ctx.permissions - {"items.price"}), {"name_en": "Priceless Tab", "pack_size": 1}, price_required=True)
        self.assertEqual(e.exception.code, "price_permission_required")


@needs_browser
class TestTheSearchAlwaysListens(Counter):
    def test_letters_and_a_scan_with_the_cursor_on_nothing(self):
        o = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertTrue(o["nowhere"])
        self.assertEqual(o["typed"], ["zanad", "posQ"])
        self.assertEqual(o["button"], ["ز", "posQ"])
        self.assertEqual(o["digit"], "")
        self.assertEqual(o["lines"], ["2"])
