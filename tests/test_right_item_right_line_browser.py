"""The right strength, the right line, the right customer on the sale screen (23/12/2026).

Three strengths of one medicine were on the screen; ↓ moved among the invoice's lines behind them and Enter added the first
strength. An old line chosen by the arrows stayed chosen after the next scan, so Delete took the old item out and left the wrong
scan in. Enter in the customer's box did nothing, and the sale went out with no customer. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

CODES = ["6223001000011", "6223001000028", "6223001000035"]

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, ...codes] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  const lines = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].filter((r) => !r.querySelector('td[colspan]'))
    .map((r) => (r.querySelector('.c-name, td')?.innerText || '').match(/STRENGTH \d+MG|PIECE|(NE)?OUTDATED/i)?.[0].toUpperCase() + (r.classList.contains('sel') ? ' *' : '')));
  const count = (n) => p.waitForFunction((n) => [...document.querySelectorAll('#posCart tbody tr')].filter((r) => !r.querySelector('td[colspan]')).length === n, n, { timeout: 8000 })
    .catch(async () => { throw new Error(`wanted ${n} lines, the screen has ${JSON.stringify(await lines())}`); });
  const answers = () => p.evaluate(() => [...document.querySelectorAll('#posRes .res')].map((r) => (r.innerText.match(/STRENGTH \d+MG|PIECE|(NE)?OUTDATED/i)?.[0].toUpperCase()) + (r.classList.contains('on') ? ' *' : '') + (r.innerText.includes('↵') ? ' ↵' : '')));
  const list = async (text, n) => { await p.fill('#posQ', text); await p.waitForFunction((n) => document.querySelectorAll('#posRes .res').length === n, n, { timeout: 8000 }); };
  const scan = async (code, n) => { await p.focus('#posQ'); await p.keyboard.type(code); await p.keyboard.press('Enter'); await count(n); };
  const toast = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.textContent : ''; });
  const quiet = () => p.evaluate(() => { const t = document.querySelector('#toast'); t.hidden = true; t.textContent = ''; });
  const out = {};
"""
TAIL = r"""
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

LINES = HEAD + r"""
  // three strengths: the arrows walk among them, and Enter adds the one that is marked
  await list('Strength', 3);
  out.first = await answers();
  await p.keyboard.press('ArrowDown'); out.second = await answers();
  await p.keyboard.press('ArrowDown'); await p.keyboard.press('ArrowDown'); out.last = await answers();
  await p.keyboard.press('ArrowUp'); out.back = await answers();
  await p.keyboard.press('Enter'); await count(1);
  out.sold = await lines(); out.closed = await answers();
  await p.keyboard.press('Control+Delete'); await count(0);
  // an old line chosen by the arrows, then a new scan: the new one is the chosen one, and Delete takes that one out
  await scan(codes[0], 1); await scan(codes[1], 2);
  await p.keyboard.press('ArrowUp'); out.old = await lines();
  await scan(codes[2], 3); out.scanned = await lines();
  await quiet(); await p.keyboard.press('Delete'); await count(2);
  out.after = await lines(); await p.waitForFunction(() => !document.querySelector('#toast').hidden); out.said = await toast();
  // nothing is chosen after it: a second press takes nothing out and says so
  await quiet(); await p.keyboard.press('Delete'); await p.waitForFunction(() => !document.querySelector('#toast').hidden);
  out.none = { lines: await lines(), said: await toast() };
  // a letter taken out of a name being typed is not a line taken out of the invoice
  await p.keyboard.press('ArrowUp'); await p.fill('#posQ', 'Str'); await p.keyboard.press('Home'); await p.keyboard.press('Delete');
  await p.waitForTimeout(300);
  out.typing = { q: await p.inputValue('#posQ'), lines: (await lines()).length };
  // an item whose stock has all expired says so in the answer, with the box in his hand
  await p.fill('#posQ', codes[3]); await p.keyboard.press('Enter'); await p.waitForSelector('#posRes .res');
  out.expired = await p.innerText('#posRes .res');
  // its name typed: it stands first and says so, and another medicine that only holds the same letters is not sold by Enter
  await p.keyboard.press('Escape'); await list('Outdated', 2); out.named = await answers();
  await p.keyboard.press('Enter'); await p.waitForTimeout(700); out.notSold = [(await lines()).length, (await answers()).length];
  await p.keyboard.press('ArrowDown'); out.other = await answers(); await p.keyboard.press('Enter'); await count(3);
  // letters typed for the telephone, then the next customer's box: the scan is heard, not glued to the letters
  await p.focus('#posQ'); await p.keyboard.type('stren', { delay: 60 }); await p.waitForTimeout(400);
  await p.keyboard.press('ArrowDown');
  await p.keyboard.type(codes[2]); await p.keyboard.press('Enter'); await count(4);
  out.glued = (await lines()).filter((l) => l.endsWith('*'));
""" + TAIL

SALE = HEAD + r"""
  await scan(codes[0], 1);
  // the customer: Enter marks the first of two, ↓ the second, Enter takes it, and the cursor is back on the items
  await p.focus('#posCust'); await p.keyboard.type('عميل تجربة');
  await p.keyboard.press('Enter'); await p.waitForFunction(() => document.querySelector('#posCustRes .on'));
  out.marked = await p.evaluate(() => [...document.querySelectorAll('#posCustRes [data-cust]')].map((b) => b.classList.contains('on')));
  await p.keyboard.press('ArrowDown');
  const want = await p.evaluate(() => document.querySelector('#posCustRes .on').dataset.name);
  await p.keyboard.press('Enter'); await p.waitForSelector('#custClear', { state: 'attached' });
  out.chosen = [want, await p.inputValue('#posCust')]; out.cursor = await p.evaluate(() => document.activeElement.id);
  await p.evaluate(() => document.querySelector('#custClear').click()); await p.waitForSelector('#custClear', { state: 'detached' });
  // his whole name typed: Enter takes him at once, though another name begins with it
  await p.focus('#posCust'); await p.keyboard.type('عميل تجربة أول'); await p.keyboard.press('Enter'); await p.waitForSelector('#custClear', { state: 'attached' });
  out.exact = await p.inputValue('#posCust');
  await p.evaluate(() => document.querySelector('#custClear').click()); await p.waitForSelector('#custClear', { state: 'detached' });
  // a name typed and nobody chosen: not sold to nobody
  await p.focus('#posCust'); await p.keyboard.type('عميل'); await quiet(); await p.keyboard.press('F9');
  await p.waitForFunction(() => !document.querySelector('#toast').hidden);
  out.nobody = { said: await toast(), cursor: await p.evaluate(() => document.activeElement.id), open: (await lines()).length };
  await p.fill('#posCust', '');
  // a quantity the server refuses, then F9: not sold, and it says why
  await scan(codes[4], 2);
  await p.locator('#posCart [data-qp]').first().fill('9'); await quiet(); await p.keyboard.press('F9');
  await p.waitForFunction(() => /لم يتم البيع/.test(document.querySelector('#toast').textContent), null, { timeout: 8000 })
    .catch(async () => { throw new Error(`the screen says: ${await toast()} ${JSON.stringify(await lines())} ${await p.innerText('#posCart')}`); });
  out.refused = { said: await toast(), open: (await lines()).length };
  // a delivery with no address: the cursor stands where the answer is typed
  await p.locator('button[data-kind="delivery"]').click(); await p.waitForSelector('[data-dl="address"]', { state: 'attached' });
  await p.focus('#posQ'); await p.keyboard.press('F9');
  await p.waitForFunction(() => document.activeElement?.dataset?.dl === 'address', null, { timeout: 8000 });
  await p.locator('button[data-kind="store"]').click(); await p.waitForSelector('[data-dl="address"]', { state: 'detached' });
  // F7 pressed while the sale is still being closed: the sale is closed, then the exchange opens
  await p.route('**/complete', async (r) => { await new Promise((ok) => setTimeout(ok, 900)); await r.continue(); });
  await p.focus('#posQ'); await p.keyboard.press('F9'); await p.waitForTimeout(250); await p.keyboard.press('F7');
  await p.waitForFunction(() => location.hash === '#/exchange', null, { timeout: 10000 });
  out.exchange = true;
""" + TAIL


@needs_browser
class RightItemRightLine(APICase):
    def setUp(self):
        super().setUp()
        self.sales = Sales(self.db)
        self.codes = CODES + ["6223001000042", "6223001000059", "6223001000066"]
        names = ["Strength 5mg 30 tab", "Strength 10mg 30 tab", "Strength 25mg 30 tab", "Outdated 5mg 30 tab", "Piece syrup", "Neoutdated 5mg 30 tab"]
        with self.db.transaction():
            for i, (name, code) in enumerate(zip(names, self.codes)):
                item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1 if i == 4 else 3, "base_unit_name": "شريط",
                                                           "public_price": 3000 + 300 * i}, barcodes=[code], force=True)
                day = local_today() + timedelta(days=-40 if i == 3 else 400)
                batch = inv.get_or_create_batch(self.db, self.ctx, item, f"B{i}", day.isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=6, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        for n, name in enumerate(("عميل تجربة أول", "عميل تجربة أول مكرر")):
            self.sales.create_customer(self.ctx, name=name, phone=f"0100000004{n}", credit_limit=50000)

    def test_the_item_he_named_is_said_when_nothing_of_it_is_left(self):
        self.http_login()
        get = lambda q: self.c.get(f"/api/items?q={q}&limit=8&stock=only&meta=1", headers=H).json()         # noqa: E731
        name = lambda r: r and r["name_en"].split()[0]                                                      # noqa: E731
        got = get("Outdated")
        self.assertEqual((name(got["gone"]), [name(r) for r in got["items"]]), ("Outdated", ["Neoutdated"]))
        self.assertEqual(got["gone"]["expired_qty"], 6)
        self.assertIsNone(get("Strength")["gone"])                           # it has its own on the shelf
        self.assertIsNone(get("Neoutdated")["gone"])
        with self.db.transaction():
            other = self.db.one("SELECT b.id, b.item_id FROM batches b JOIN items i ON i.id=b.item_id WHERE i.name_en LIKE 'Neoutdated%'")
            inv.post_movement(self.db, self.ctx, item_id=other["item_id"], qty_delta=-6, batch_id=other["id"], movement_type="adjustment", unit_cost=Decimal("5"))
        alone = get("Outdated")                                              # expired, and nothing else to show: still said
        self.assertEqual((name(alone["gone"]), alone["items"]), ("Outdated", []))
        first = self.c.get("/api/items?q=Outdated&limit=8&stock=first", headers=H).json()
        self.assertEqual([name(r) for r in first], ["Outdated", "Neoutdated"])      # whoever does not ask for it loses no answer

    def test_the_marked_strength_is_sold_and_delete_takes_out_the_line_he_is_on(self):
        out = run_node(self, LINES, "owner", OWNER_PW, *self.codes)
        plain = [a.split(" *")[0].split(" ↵")[0] for a in out["first"]]
        mark = lambda n: [f"{a} * ↵" if i == n else a for i, a in enumerate(plain)]      # noqa: E731
        self.assertEqual(sorted(plain), ["STRENGTH 10MG", "STRENGTH 25MG", "STRENGTH 5MG"])
        self.assertEqual([out["first"], out["second"], out["last"], out["back"]], [mark(0), mark(1), mark(2), mark(1)])
        self.assertEqual(out["sold"], [f"{plain[1]} *"])                      # it was the first strength, whatever he walked to
        self.assertEqual(out["closed"], [])
        self.assertEqual(sum(line.endswith("*") for line in out["old"]), 1)
        self.assertEqual([line for line in out["scanned"] if line.endswith("*")], ["STRENGTH 25MG *"])
        self.assertEqual(sorted(out["after"]), ["STRENGTH 10MG", "STRENGTH 5MG"])        # the old line used to leave instead
        self.assertIn("أُزيل من الفاتورة", out["said"])
        self.assertIn("STRENGTH 25MG", out["said"].upper())
        self.assertEqual(len(out["none"]["lines"]), 2)
        self.assertIn("اختر الصنف", out["none"]["said"])
        self.assertEqual(out["typing"], {"q": "tr", "lines": 2})
        self.assertIn("منتهية الصلاحية", out["expired"])
        self.assertEqual(out["named"], ["OUTDATED", "NEOUTDATED"])
        self.assertEqual(out["notSold"], [2, 2])                             # Enter used to sell the other one
        self.assertEqual(out["other"], ["OUTDATED", "NEOUTDATED * ↵"])
        self.assertEqual(out["glued"], ["STRENGTH 25MG *"])

    def test_the_customer_is_taken_by_enter_and_a_refused_press_says_why(self):
        out = run_node(self, SALE, "owner", OWNER_PW, *self.codes)
        self.assertEqual(out["marked"], [True, False])
        self.assertEqual(out["chosen"][0], out["chosen"][1])
        self.assertEqual(out["cursor"], "posQ")
        self.assertEqual(out["exact"], "عميل تجربة أول")
        self.assertIn("لم يُختر عميل", out["nobody"]["said"])
        self.assertEqual([out["nobody"]["cursor"], out["nobody"]["open"]], ["posCust", 1])
        self.assertIn("لم يتم البيع", out["refused"]["said"])
        self.assertEqual(out["refused"]["open"], 2)
        self.assertTrue(out["exchange"])
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM sales WHERE status = 'completed'")["n"], 1)
