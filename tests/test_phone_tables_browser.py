"""What decides is inside the glass (the owner's tester, 23/12/2026, rows 9 and A4 of the plan of release 42).

On a phone «اعتمد» of an expense stood at x -119, a shift's «عجز» at -223, the quantity of a return and a person's own right
beside the screen, and nothing said that there was more. A table whose buttons, boxes or marks do not fit is read as cards;
one that fits stays a table, and so does every table at the counter. And an assistant adds an item to a purchase invoice
without the box of the owner's PIN: the program asked for the last discount by itself, which he may not see. Synthetic data."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.core import people
from app.finance import expenses
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

STAFF_PW = "Staff-Pass-2026"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, staffPw, sale, person, invoice] = process.argv.slice(1);
  const b = await chromium.launch(), out = {};
  const enter = async (who, secret, width, height, phone) => {
    const ctx = await b.newContext({ viewport: { width, height }, hasTouch: phone, isMobile: phone }), p = await ctx.newPage();
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [who, secret]);
    return p;
  };
  const SCREENS = { expense: ['#/expenses', '[data-exok]'], shift: ['#/shift', '#shHist tbody .badge'], returned: ['#/sales/' + sale, '[data-ret], #app table input'], right: ['#/users/' + person, '[data-perm]'] };
  for (const [name, w, h, phone] of [['phone', 390, 844, true], ['small', 360, 720, true], ['counter', 1366, 768, false]]) {
    const p = await enter(user, pw, w, h, phone), o = out[name] = {};
    for (const [k, [hash, sel]] of Object.entries(SCREENS)) {
      await p.goto(base + '/' + hash); await p.reload(); await p.waitForSelector(sel); await p.waitForTimeout(500);
      await p.locator(sel).first().scrollIntoViewIfNeeded();
      o[k] = await p.evaluate((s) => { const el = document.querySelector(s), r = el.getBoundingClientRect(), t = el.closest('table'), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return { left: Math.round(r.left), right: Math.round(r.right), pressed: !!at && (el === at || el.contains(at) || at.contains(el)), table: getComputedStyle(t).display,
                 wide: document.documentElement.scrollWidth - innerWidth, row: el.closest('tr').innerText.replace(/\s+/g, ' ').trim().slice(0, 160),
                 label: getComputedStyle(el.closest('td'), '::before').content }; }, sel);
    }
    await p.context().close();
  }
  // an assistant with his own rights and a purchase invoice
  const p = await enter('helper', staffPw, 390, 844, true), asked = [];
  p.on('response', (r) => { if (r.status() === 403) asked.push(new URL(r.url()).pathname); });
  await p.goto(base + '/#/purchases/' + invoice); await p.reload(); await p.waitForSelector('#qaQ'); await p.waitForTimeout(400);
  out.lines = [];
  for (const [name, qty] of [['Glass One', '3'], ['Glass Two', '4']]) {
    await p.fill('#qaQ', name); await p.waitForSelector('#qaRes [data-qa]'); await p.tap('#qaRes [data-qa]');
    await p.waitForFunction(() => document.querySelector('#qa').dataset.qaItem); await p.waitForTimeout(700);
    out.lines.push(await p.evaluate(() => document.querySelectorAll('dialog[open]').length));
    await p.fill('#qaQty', qty); await p.fill('#qaDisc', '10'); await p.fill('#qaExp', '1230'); await p.tap('#qaAdd');
    await p.waitForFunction(() => !document.querySelector('#qa').dataset.qaItem); await p.waitForTimeout(300);
  }
  out.asked = asked;
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestWhatDecidesIsInsideTheGlass(APICase):
    out = None

    def setUp(self):
        super().setUp()
        if type(self).out is None:
            type(self).out, type(self).rows = self.measure()

    def measure(self):
        helper = people.add_user(self.db, self.ctx, username="helper", full_name="Helper", password=STAFF_PW, role_code="assistant")
        items = []
        for i, name in enumerate(("Glass One", "Glass Two")):
            item = catalog.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 1000 + i})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", (date.today() + timedelta(days=700)).isoformat())
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
            items.append(item)
        drawer, sales = CashDrawer(self.db), Sales(self.db)
        drawer.open(self.ctx, 0)
        sale = sales.create(self.ctx)
        sales.add_line(self.ctx, sale, item_id=items[0], packs=2)
        sales.complete(self.ctx, sale, paid_cash=2000)
        drawer.close(self.ctx, 1500, note="ناقص خمسة", float_ack=True)
        category = self.db.one("SELECT id FROM expense_categories LIMIT 1")["id"]
        expenses.record(self.db, self.login("helper", STAFF_PW), category_id=category, paid_from="outside", amount=3000)
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        out = run_node(self, SCRIPT, "owner", OWNER_PW, STAFF_PW, sale, helper, invoice)
        rows = self.db.all("SELECT i.name_en, l.qty FROM purchase_invoice_lines l JOIN items i ON i.id=l.item_id WHERE l.invoice_id=? ORDER BY l.line_no", (invoice,))
        return out, [tuple(r) for r in rows]

    def test_every_deciding_thing_is_on_the_phones_screen(self):
        for name, width in (("phone", 390), ("small", 360)):
            for what, got in self.out[name].items():
                with self.subTest(phone=name, what=what):
                    self.assertTrue(got["left"] >= 0 and got["right"] <= width and got["pressed"], got)
                    self.assertEqual(got["wide"], 0, got)
        self.assertIn("30.00", self.out["phone"]["expense"]["row"], "the amount stands on the card of «اعتمد»")
        self.assertIn("عجز", self.out["phone"]["shift"]["row"])
        self.assertIn("النتيجة", self.out["phone"]["shift"]["label"], "a figure on a card says what it is")

    def test_the_counter_keeps_its_tables(self):
        for what, got in self.out["counter"].items():
            with self.subTest(what=what):
                self.assertEqual((got["table"], got["label"]), ("table", "none"), got)

    def test_an_assistant_enters_a_purchase_and_nobody_is_asked_for_a_pin(self):
        self.assertEqual(self.out["lines"], [0, 0], "a box opened over the invoice")
        self.assertEqual([a for a in self.out["asked"] if a.endswith("/last-discount")], [])
        self.assertEqual(self.rows, [("Glass One", 3), ("Glass Two", 4)])
