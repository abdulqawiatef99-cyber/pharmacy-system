"""Idea 55: Arabic-Indic digits (١٢٣) are accepted in every number field.

What was true on ff415cba: the server already read them — whole_number goes through int(), which takes Unicode
digits — so every API field answered exactly like ASCII (checked on the shift cash, sale line, tender, purchase
line, count, item adjust, settings). The failure was in the browser: a number box (type=number) drops a «١»
keystroke and stays EMPTY, so a cashier typing ١٠٠٠٠ into the opening cash opened the shift on 0, and the same in
the tender or a quantity. This file proves the fix where it was broken: four fields on the screens (shift cash, a
sale line, the tender, a counted quantity) typed with Arabic-Indic digits and read back from the program's own
data, plus the purchase line's quantity through the API contract below. The purchase SCREEN's own box is not
driven here: its quick-add does not pick deterministically yet, and it goes in its own patch rather than a flaky
test. Synthetic data only.
"""
import re
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core.numbers import MAX_SAFE, normalize_digits, whole_number
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

AR = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
ar = lambda v: str(v).translate(AR)      # noqa: E731
FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
fa = lambda v: str(v).translate(FA)      # noqa: E731


class TestTheParsePoint(APICase):
    """One place reads a typed number: app/core/numbers.py."""

    def test_arabic_indic_and_persian_digits_are_the_same_number(self):
        for digits_of in (ar, fa):
            for n in (0, 7, 12, 100, 1234, MAX_SAFE):
                with self.subTest(n=n):
                    self.assertEqual(whole_number(digits_of(n)), n)
        self.assertEqual(whole_number("١2٣"), 123)                    # mixed with ASCII, as a phone keyboard sends
        self.assertEqual(whole_number(" ١٢٣ "), 123)

    def test_a_fraction_or_a_boolean_is_still_refused(self):
        for bad in ("١٢.٥", "١٢٫٥", 2.5, True, None, "x", ar(MAX_SAFE + 1), ar(2 ** 63)):
            with self.subTest(bad=bad), self.assertRaises((TypeError, ValueError)):
                whole_number(bad)

    def test_only_digits_change(self):
        self.assertEqual(normalize_digits("١٢٣"), "123")
        self.assertEqual(normalize_digits("12"), "12")
        self.assertEqual(normalize_digits("١٢٠٠٠ ج"), "12000 ج")     # the unit is left as typed
        self.assertEqual(normalize_digits("-١٢,٥"), "-12,5")          # separators untouched: still a refusal

    def test_the_digit_table_is_imported_not_copied(self):
        # catalog/normalize and sales/customers used to carry their own copy; they now import the one in numbers.py.
        # The scan below sees only the 20-character table, so it cannot see the older Arabic-only copies that are
        # still there: core/unified_search.py:15, purchasing/service.py:52, dataimport/service.py:398 and
        # recalls/service.py:25. Those are outside this patch. purchasing/model.py keeps a table with the
        # separators ٫٬٪ and is reserved for the v5 area, left alone on purpose.
        root = Path(__file__).resolve().parent.parent / "app"
        owners = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py")
                        if "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹" in p.read_text(encoding="utf-8"))
        self.assertEqual(owners, ["core/numbers.py", "core/unified_search.py", "purchasing/model.py"])
        self.assertIn("DIGIT_TABLE", (root / "catalog/normalize.py").read_text(encoding="utf-8"))
        self.assertIn("normalize_digits", (root / "sales/customers.py").read_text(encoding="utf-8"))


class TestTheServerContract(APICase):
    """The API keeps reading Arabic-Indic digits in the three areas the owner named."""

    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Digitol 500mg tab", "pack_size": 1,
                                                        "public_price": 4000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, "D1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=100, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        self.http_login()

    def test_sales_purchase_and_stocktake_read_them(self):
        sid = self.c.post("/api/sales", headers=H).json()["id"]
        r = self.c.post(f"/api/sales/{sid}/lines", headers=H, json={"item_id": self.item, "units": ar(3)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["lines"][0]["qty_base"], 3)                  # sales: a line quantity
        r = self.c.post("/api/purchases", headers=H, json={"supplier_id": self.sup, "invoice_no": "A-1"})
        iid, ver = r.json()["invoice"]["id"], r.json()["invoice"]["version"]
        r = self.c.post(f"/api/purchases/{iid}/lines", headers=H,
                        json={"line": {"item_id": self.item, "qty": ar(10), "unit_net_price": ar(1200)}, "version": ver})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["lines"][0]["qty"], r.json()["lines"][0]["unit_net_price"]), (10, 1200))
        cid = self.c.post("/api/counts", headers=H, json={"title": "جرد", "scope": "items",
                                                         "item_ids": [self.item]}).json()["id"]
        self.assertEqual(self.c.post(f"/api/counts/{cid}/entries", headers=H,
                                     json={"item_id": self.item, "qty": ar(5)}).status_code, 200)
        v = self.c.get(f"/api/counts/{cid}/variances", headers=H).json()
        self.assertEqual([(x["item_id"], x["difference"]) for x in v["lines"]], [(self.item, -95)])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code, pno, cid, itemName] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('dialog', (d) => d.accept());
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const arabic = (s) => String(s).replace(/[0-9]/g, (d) => "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"[+d]);
  // waitForFunction runs its predicate through eval, which the app's CSP refuses; poll with evaluate instead
  // a paste reaches beforeinput with data === null and the text on dataTransfer, so it needs its own path
  const pasteInto = async (sel, text) => {
    await p.evaluate(([s, t]) => {
      const el = document.querySelector(s);
      el.focus();
      const dt = new DataTransfer();
      dt.setData('text/plain', t);
      const ev = new InputEvent('beforeinput', { inputType: 'insertFromPaste', data: null, bubbles: true, cancelable: true });
      try { Object.defineProperty(ev, 'dataTransfer', { value: dt }); } catch (e) { /* older engine */ }
      el.dispatchEvent(ev);
    }, [sel, text]);
  };
  const until = async (fn, name, ms = 8000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await p.evaluate(fn)) return; await p.waitForTimeout(80); }
    throw new Error('until timeout: ' + name);
  };

  globalThis.__step = '1-drawer';
  // 1. stocktake: the counted quantity
  await p.goto(base + '/#/counts/' + cid);
  globalThis.__step = '5a-cntQ';
  await p.waitForSelector('#cntQ');
  await p.fill('#cntQ', itemName);
  await p.locator('#cntQ').press('Enter');
  globalThis.__step = '5-enter';
  await p.waitForTimeout(1200);
  if (!(await p.evaluate(() => !!document.querySelector('#cntQty')))) {
    // more than one match: the cashier picks the item from the list
    await p.evaluate(() => document.querySelector('#cntPick [data-pk]')?.click());
  }
  globalThis.__step = '5b-cntQty';
  await p.waitForSelector('#cntQty');
  await p.evaluate(() => document.querySelector('#cntQty').focus());
  await p.keyboard.type(arabic('5'));
  out.countType = await p.evaluate(() => document.querySelector('#cntQty').type);
  out.typedCount = await p.evaluate(() => document.querySelector('#cntQty').value);
  await p.keyboard.press('Enter');
  for (let i = 0; i < 50; i++) {
    out.variance = await p.evaluate(async (id) => {
      const v = await (await fetch(`/api/counts/${id}/variances`)).json();
      return v.lines.map((l) => l.difference);
    }, cid);
    if ((out.variance || []).length) break;
    await p.waitForTimeout(200);
  }
  // 2. sales / the drawer: the shift's opening cash, a number box
  await p.goto(base + '/#/shift');
  const open = await p.waitForSelector('#shOpen input[name=v]');
  await open.click();
  await p.keyboard.press('Control+A');
  await p.keyboard.type(arabic('10000'));
  out.typedCash = await open.inputValue();
  const [opened] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/api/cash/open')), p.click('#shOpen button')]);
  out.openStatus = opened.status();
  out.openBody = (await opened.text()).slice(0, 200);
  out.shiftCash = await p.evaluate(async () => (await (await fetch('/api/cash/current')).json()).expected_cash);
  out.toast = await p.evaluate(() => document.querySelector('#toast')?.textContent || '');

  globalThis.__step = '2-pos';
  // 3 and 4. sales: a line quantity in the F6 dialog, then the tender
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code);
  await p.keyboard.press('Enter');
  await until(() => document.querySelectorAll('table.cart [data-minus]').length === 1, 'cart line');
  await p.keyboard.press('ArrowUp');
  await p.keyboard.press('F6');
  await p.waitForSelector('dialog .qtydlg');
  const units = await p.locator('dialog [name=u]').count() ? 'dialog [name=u]' : 'dialog [name=p]';
  const box = await p.waitForSelector(units);
  await box.click();
  await p.keyboard.press('Control+A');           // the dialog comes filled with 1
  await p.keyboard.type(arabic('3'));
  out.typedQty = await box.inputValue();
  await p.keyboard.press('Enter');
  await until(() => !document.querySelector('dialog[open]'), 'dialog closed');
  await until(() => /^3\b/.test(document.querySelector('table.cart tbody tr .qty b')?.innerText ?? ''), 'line qty');
  out.lineQty = await p.locator('table.cart tbody tr .qty b').first().innerText();
  globalThis.__step = '3-tender';
  await p.keyboard.press('F10');
  const tender = await p.waitForSelector('#payGiven');
  await tender.click();
  await pasteInto('#payGiven', arabic('120'));   // a pasted «١٢٠» (a number box sanitises a pasted non-ASCII digit to "")
  out.pastedTender = await tender.inputValue();
  await p.keyboard.press('Control+A');
  await p.keyboard.type(arabic('120'));          // and typed: 120.00 EGP = the 12,000 piastres due
  out.typedTender = await tender.inputValue();
  const [done] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/complete')), p.keyboard.press('F10')]);
  out.completeStatus = done.status();
  out.sale = await done.json();

globalThis.__step = '5-count';
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error('STEP ' + (globalThis.__step || '?') + ' :: ' + e); process.exit(1); });
"""


@needs_browser
class TestDigitsInTheBrowser(APICase):
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Digitol 500mg tab", "pack_size": 1,
                                                        "public_price": 4000}, barcodes=["6221000012345"])
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, "D1", "2030-01-01")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=100, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("10"))
        self.http_login()
        r = self.c.post("/api/purchases", headers=H, json={"supplier_id": self.sup, "invoice_no": "P-55"})
        self.purchase = r.json()["invoice"]["id"]
        self.count = self.c.post("/api/counts", headers=H, json={"title": "جرد تجربة", "scope": "items",
                                                                "item_ids": [self.item]}).json()["id"]

    def test_the_screens_take_arabic_indic_digits(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "6221000012345", self.purchase, self.count,
                       "Digitol")
        # 1. the drawer's opening cash: typed ١٠٠٠٠, the shift opened on 10000, not on 0
        self.assertEqual(out["typedCash"], "10000")
        self.assertEqual(out["shiftCash"], 1000000)          # 10,000.00 EGP in piastres
        # 2. a sale line's quantity: typed ٣ in the F6 dialog (a text box, so it keeps the digit it was given;
        # the number is read when the line is saved)
        self.assertIn(out["typedQty"], ("3", "٣"))
        self.assertTrue(out["lineQty"].strip().startswith("3"), out["lineQty"])   # "3 وحدة"
        # 3. the tender: typed ١٢٠٠٠ and the sale went through on that cash
        self.assertEqual(out["pastedTender"], "120")       # pasted, not typed: data === null on that path
        self.assertEqual(out["typedTender"], "120")
        self.assertEqual(out["completeStatus"], 200)
        self.assertEqual(sum(p["amount"] for p in out["sale"]["payments"]), 12000)
        # 4. a counted quantity: typed ٥, the count recorded 5 (100 on hand, difference -95). This box is a text
        # box on this screen, so it keeps «٥» and the number is read when saving; a number box takes the ASCII 5.
        self.assertIn(out["typedCount"], ("5", "٥"))
        self.assertEqual(out["variance"], [-95])
