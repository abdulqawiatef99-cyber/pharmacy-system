"""An answer that comes late belongs to the invoice it was asked about, and what he typed stays on the invoice he typed it on (24/12/2026).

He chose the customer, or wrote an address, and opened the next customer's invoice before the answer came: the answer put the first invoice
back under his hands while the screen showed the second, and the next box went on the first customer's. An address, a quantity or a discount
typed and left with Insert, with no Tab, was on neither."""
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
    const first = await next(); await scan('6220000000017', 'ZENTROVEX');
    await p.click('#posSide [data-kind=delivery]'); await p.waitForSelector('#posSide [data-dl=address]');
    await act(async () => { hold = late; });
    const second = await next(); await p.waitForTimeout(80); await Promise.all(held); hold = 0; held = []; await p.waitForTimeout(150);
    await scan('6220000000048', 'CORVANOL'); out.cases[name] = { first, second, open: await open() };
  };
  const chosen = async () => { await p.fill('#posCust', 'هدى'); await p.waitForSelector('#posCustRes [data-cust]'); };
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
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
  await scan('6220000000048', 'CORVANOL'); out.tabs.push(await open() === z); out.a = a; out.z = z;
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
        for name, code in (("Zentrovex 20mg 20 tab", "6220000000017"), ("Corvanol 5mg 30 tab", "6220000000048")):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000}, barcodes=[code], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=60, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        self.http_login()
        made = self.c.post("/api/customers", json={"name": "هدى السيد", "phone": "01000000000", "address1": "بيت تجربة"}, headers={"X-Requested-With": "pharm"})
        self.assertEqual(made.status_code, 201, made.text)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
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
        self.assertEqual(out["tabs"], [True, True])
