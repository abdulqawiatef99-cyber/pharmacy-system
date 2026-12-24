"""An answer that comes late belongs to the invoice it was asked about, and what he typed stays on the invoice he typed it on (24/12/2026).

He chose the customer, or wrote an address, and opened the next customer's invoice before the answer came: the answer put the first invoice
back under his hands while the screen showed the second, and the next box went on the first customer's. An address, a quantity or a discount
typed and left with Insert, with no Tab, was on neither. And a box is for the invoice he was on when he scanned it: one scanned just before
Insert was on no invoice, with no word, and one scanned while the new invoice was opening went on the last customer's."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [], cases: {} }; p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  // while `hold` is set, the server has done what was asked and its answer is on the way
  let hold = 0, held = [];
  await p.route(/\/api\/sales\/[^/]+(\/lines\/[^/]+|\/invoice-discount)?$/, async (r) => {
    if (!hold || r.request().method() === 'GET') return r.continue();
    const got = await r.fetch(), wait = hold;
    held.push(new Promise((ok) => setTimeout(async () => { await r.fulfill({ response: got }); ok(); }, wait)));
  });
  const open = () => p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab);
  const next = async () => { const was = await open(); await p.keyboard.press('Insert'); await p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was); return open(); };
  const scan = async (code, name) => { await p.focus('#posQ'); await p.keyboard.type(code, { delay: 4 }); await p.keyboard.press('Enter');
    await p.waitForFunction((n) => [...document.querySelectorAll('#posCart .name-line b')].some((x) => x.textContent.toUpperCase().includes(n)), name); };
  const one = async (name, late, act) => {
    const first = await next(); await scan('6220000000013', 'ZENTROVEX');
    await p.click('#posSide [data-kind=delivery]'); await p.waitForSelector('#posSide [data-dl=address]');
    await act(async () => { hold = late; });
    const second = await next(); await p.waitForTimeout(80); await Promise.all(held); hold = 0; held = []; await p.waitForTimeout(150);
    await scan('6220000000044', 'CORVANOL'); out.cases[name] = { first, second, open: await open() };
  };
  const chosen = async () => { await p.fill('#posCust', 'هدى'); await p.waitForSelector('#posCustRes [data-cust]'); };
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  // the key held a moment too long: one invoice
  const tabs = () => p.locator('[data-tab]').count(), had = await tabs(); for (let i = 0; i < 6; i += 1) await p.keyboard.down('Insert'); await p.keyboard.up('Insert'); await p.waitForTimeout(500); out.held = await tabs() - had;
  // the answer comes after the next customer's invoice is open
  await one('address', 500, async (late) => { await p.fill('[data-dl=address]', 'ش تجربة'); await late(); await p.focus('[data-dl=phone]'); });
  await one('kind', 500, async (late) => { await late(); await p.click('#posSide [data-kind=store]'); });
  await one('customer', 500, async (late) => { await chosen(); await late(); await p.click('#posCustRes [data-cust]'); });
  await one('customer off', 500, async (late) => { await chosen(); await p.click('#posCustRes [data-cust]'); await p.waitForSelector('#custClear'); await p.waitForTimeout(300); await late(); await p.click('#custClear'); });
  await one('invoice discount', 500, async (late) => { await p.fill('#posInvDisc', '5'); await late(); await p.focus('#posQ'); });
  await one('x', 500, async (late) => { await late(); await p.click('#posCart [data-rm]'); });
  await one('minus', 500, async (late) => { await late(); await p.click('#posCart [data-minus]'); });
  // typed, and Insert with the cursor still in the box
  await one('address typed', 0, async () => { await p.fill('[data-dl=address]', 'ش تجربة'); });
  await one('quantity typed', 0, async () => { await p.fill('#posCart [data-qty]', '3'); });
  await one('line discount typed', 0, async () => { await p.fill('#posCart [data-disc]', '5'); });
  await one('invoice discount typed', 0, async () => { await p.fill('#posInvDisc', '5'); });
  // more than there is: refused aloud, and the next customer's invoice is open and can be finished
  await one('quantity refused', 0, async () => { await p.fill('#posCart [data-qty]', '900'); });
  // two tabs pressed one after the other, and the first answers last: he is on the one he pressed last, and stays there
  const a = out.cases.address.first, z = out.cases.kind.first;
  let slowA = true; await p.route(`**/api/sales/${a}`, async (r) => { if (slowA) await new Promise((ok) => setTimeout(ok, 500)); await r.continue(); });
  await p.evaluate(([x, y]) => { document.querySelector(`[data-tab="${x}"]`).click(); document.querySelector(`[data-tab="${y}"]`).click(); }, [a, z]);
  await p.waitForFunction((y) => document.querySelector('.tab.on')?.dataset.tab === y, z); await p.waitForTimeout(900); out.tabs = [await open() === z]; slowA = false;
  await scan('6220000000044', 'CORVANOL'); out.tabs.push(await open() === z); out.a = a; out.z = z;
  // a scan just before Insert, just after it and across it, while the server is slow
  let find = 0, make = 0; await p.route('**/api/items?**', async (r) => { if (find) await new Promise((ok) => setTimeout(ok, find)); await r.continue(); });
  await p.route('**/api/sales', async (r) => { if (make && r.request().method() === 'POST') await new Promise((ok) => setTimeout(ok, make)); await r.continue(); });
  const said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText.trim() : ''; });
  const keys = async (code) => { await p.keyboard.type(code, { delay: 4 }); };
  const near = async (name, act) => {
    const first = await next(); await p.focus('#posQ'); await act(); await p.waitForFunction((f) => document.querySelector('.tab.on')?.dataset.tab !== f, first); await p.waitForTimeout(900);
    find = make = 0; out.near[name] = { first, second: await open(), said: await said(), box: await p.inputValue('#posQ'), at: await p.evaluate(() => document.activeElement?.id) };
  };
  const enter = () => p.keyboard.press('Enter'), insert = () => p.keyboard.press('Insert'); out.near = {};
  await near('scanned, then Insert', async () => { find = 500; await keys('6220000000013'); await enter(); await insert(); });
  await near('Insert, then scanned', async () => { make = 500; await insert(); await keys('6220000000044'); await enter(); });
  await near('Insert, then scanned, all of it slow', async () => { find = make = 400; await insert(); await keys('6220000000044'); await enter(); });
  await near('scanned across the opening', async () => { make = 400; await insert(); await keys('62200'); await p.waitForTimeout(700); await keys('00000044'); await enter(); });
  await near('Insert, then a name', async () => { make = 400; await insert(); await keys('corv'); });
  await near('a finished one scanned, then Insert', async () => { find = 500; await keys('6220000000051'); await enter(); await insert(); });
  // the second customer changes his mind: his invoice is closed, and the next one is empty. The first one's, who went to bring money, waits in its tab
  const wait = await next(); await p.focus('#posQ'); await keys('6220000000013'); await enter(); await p.waitForSelector('#posCart [data-rm]');
  const gone = await next(); await p.focus('#posQ'); await keys('6220000000013'); await enter(); await p.waitForSelector('#posCart [data-rm]');
  make = 400; await p.keyboard.press('Control+Delete'); await keys('6220000000044'); await enter(); await p.waitForFunction((g) => !document.querySelector(`[data-tab="${g}"]`), gone); await p.waitForTimeout(900); make = 0;
  out.closed = { wait, gone, open: await open(), tab: await p.locator(`[data-tab="${wait}"].waits`).count() };
  // he pressed a tab and went to another screen before it opened: back on the sale, a scan waits for nothing
  await next(); slowA = true; await p.click(`[data-tab="${a}"]`); await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForFunction(() => !document.querySelector('#posQ')); await p.waitForTimeout(700); slowA = false;
  await p.evaluate(() => { location.hash = '#/pos'; }); await p.waitForSelector('#posQ'); await p.waitForTimeout(300); const back = await open(); await p.focus('#posQ'); await keys('6220000000013'); await enter(); await p.waitForTimeout(900);
  out.back = { sale: back, names: await p.evaluate(() => [...document.querySelectorAll('#posCart .name-line b')].map((x) => x.textContent.trim().split(' ')[0].toUpperCase())) };
  await next();
  // the new invoice never opened: what was scanned for it is on no other, and he is told
  await p.route('**/api/sales', async (r) => { if (r.request().method() !== 'POST') return r.continue(); await new Promise((ok) => setTimeout(ok, 400)); await r.fulfill({ status: 409, json: { error: { code: 'x', message: 'تعذّر' } } }); });
  const stay = await open(); await insert(); await keys('6220000000013'); await enter(); await p.waitForTimeout(700); out.failed = { sale: stay, open: await open(), said: await said() };
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestALateAnswerKeepsItsInvoice(APICase):
    def on(self, sale):
        s = self.db.one("SELECT s.kind, s.invoice_discount_bp bp, c.name customer, d.address, d.phone FROM sales s LEFT JOIN customers c ON c.id=s.customer_id"
                        " LEFT JOIN sale_deliveries d ON d.sale_id=s.id WHERE s.id=?", (sale,))
        lines = self.db.all("SELECT i.name_en n, l.qty_base q, l.discount_bp bp FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=? ORDER BY l.line_no", (sale,))
        return [f"{r['n'].split()[0]} x{r['q']}{' -5%' if r['bp'] else ''}" for r in lines], {k: s[k] for k in s.keys() if s[k] and s[k] != "store"}

    def test_the_next_customers_invoice(self):
        for name, code, qty in (("Zentrovex 20mg 20 tab", "6220000000013", 60), ("Corvanol 5mg 30 tab", "6220000000044", 60), ("Finidrex 10mg 20 tab", "6220000000051", 0)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000}, barcodes=[code], force=True)
            if qty:
                with self.db.transaction():
                    lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                    inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        self.http_login()
        made = self.c.post("/api/customers", json={"name": "هدى السيد", "phone": "01000000000", "address1": "بيت تجربة"}, headers={"X-Requested-With": "pharm"})
        self.assertEqual(made.status_code, 201, made.text)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        with self.subTest("no error on the page"):
            self.assertEqual(out["errors"], [])
        z, home, hoda = "Zentrovex x1", {"kind": "delivery"}, {"customer": "هدى السيد"}
        reached = {"phone": "01000000000", "address": "بيت تجربة"}
        want = {"address": ([z], {**home, "address": "ش تجربة"}), "kind": ([z], {}), "customer": ([z], {**home, **hoda, **reached}), "customer off": ([z], {**home, **reached}),
                "invoice discount": ([z], {**home, "bp": 500}), "x": ([], home), "minus": ([], home), "address typed": ([z], {**home, "address": "ش تجربة"}),
                "quantity typed": (["Zentrovex x3"], home), "line discount typed": ([z + " -5%"], home), "invoice discount typed": ([z], {**home, "bp": 500}), "quantity refused": ([z], home)}
        for name, case in out["cases"].items():
            if case["first"] == out["z"]:
                want[name] = ([z, "Corvanol x1"], {})                    # the last tab he pressed took the last box
            with self.subTest(name):
                self.assertEqual(self.on(case["first"]), want[name], "the first customer's")
                self.assertEqual(self.on(case["second"]), (["Corvanol x1"], {}), "the next customer's")
                self.assertEqual(case["open"], case["second"])
        self.assertEqual(sorted(out["cases"]), sorted(want))
        with self.subTest("a held key"):
            self.assertEqual(out["held"], 1)
        with self.subTest("two tabs"):
            self.assertEqual(out["tabs"], [True, True])
        # the lines of the invoice he was on, of the one he asked for, and what is left in the box
        want = {"scanned, then Insert": ([z], [], ""), "Insert, then scanned": ([], ["Corvanol x1"], ""), "Insert, then scanned, all of it slow": ([], ["Corvanol x1"], ""),
                "scanned across the opening": ([], ["Corvanol x1"], ""), "Insert, then a name": ([], [], "corv"), "a finished one scanned, then Insert": ([], [], "")}
        for name, case in out["near"].items():
            if case["second"] == out["closed"]["open"]:
                want[name] = (want[name][0], ["Corvanol x1"], want[name][2])      # an empty one was there already: it is the next one after a closed one
            with self.subTest(name):
                self.assertEqual((self.on(case["first"])[0], self.on(case["second"])[0], case["box"]), want[name])
                self.assertEqual(case["at"], "posQ")
        self.assertEqual(sorted(out["near"]), sorted(want))
        with self.subTest("the refusal is said"):
            self.assertIn("لم يُضف إلى الفاتورة السابقة", out["near"]["a finished one scanned, then Insert"]["said"])
            self.assertIn("FINIDREX", out["near"]["a finished one scanned, then Insert"]["said"])
        with self.subTest("back from another screen"):
            self.assertIn("ZENTROVEX", out["back"]["names"])
        with self.subTest("closed"):
            now = out["closed"]
            self.assertEqual((self.on(now["wait"])[0], self.on(now["open"])[0], now["tab"]), ([z], ["Corvanol x1"], 1))
            self.assertNotIn(now["open"], (now["wait"], now["gone"]))
        with self.subTest("it never opened"):
            self.assertEqual((out["failed"]["open"], self.on(out["failed"]["sale"])[0]), (out["failed"]["sale"], []))
            self.assertIn("لم تُفتح الفاتورة", out["failed"]["said"])
