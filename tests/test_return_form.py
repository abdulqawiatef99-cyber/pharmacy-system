"""#114 on the invoice screen's return form: the refund method defaults to how the sale was paid (a credit
sale goes back to the customer's account, not cash from the drawer). Part 2 of simple returns (owner 04/12/2026):
a sale paid one way shows no list at all, and nothing is saved until the one confirmation screen is accepted.
The quantity field starts empty and typing replaces (owner 18/11: 3 became 30)."""
import json
import re
import shutil
import socket
import subprocess
import threading
import time
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")
FN = re.search(r"\nfunction refundDefault\(.*?\n\}\n", JS, re.S).group(0)

RULE = FN + r"""
const s = (paid_cash, paid_card, on_credit, customer_id = "c1", paid_transfer = 0) =>
  ({ paid_cash, paid_card, on_credit, customer_id, paid_transfer });
console.log(JSON.stringify([
  refundDefault(s(0, 0, 5000)),            // all on credit -> the customer's account
  refundDefault(s(0, 2000, 3000)),         // card + credit -> original tenders
  refundDefault(s(2000, 0, 3000)),         // cash + credit -> original tenders
  refundDefault(s(0, 5000, 0)),            // card only -> card
  refundDefault(s(5000, 0, 0)),            // cash -> cash
  refundDefault(s(0, 0, 5000, null)),      // no customer (cannot happen for credit): never an option it lacks
  refundDefault(s(0, 2000, 0, null, 3000)) // card + transfer -> original tenders
]));
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestRefundDefault(unittest.TestCase):
    def test_default_follows_the_payment(self):
        r = subprocess.run([shutil.which("node"), "-e", RULE], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["credit", "original", "original", "card", "cash", "cash", "original"])


OPTS_FN = "".join(re.search(rf"\nfunction {n}\(.*?\n\}}\n", JS, re.S).group(0)
                  for n in ("refundDefault", "cashRefundRoom", "refundOptions"))
OPTS = "const money = (p) => (p / 100).toFixed(2);\n" + OPTS_FN + r"""
const sale = (o) => ({ paid_cash: 0, paid_card: 0, paid_transfer: 0, on_credit: 0, customer_id: "c1", total: 0,
                       returned_total: 0, returns: [], kind: "store", ...o });
const view = (s) => refundOptions(s).map((o) => [o.value, o.disabled, o.selected]);
console.log(JSON.stringify([
  view(sale({ on_credit: 5000, total: 5000 })),                                   // credit only
  view(sale({ paid_cash: 3000, on_credit: 5000, total: 8000 })),                  // cash + credit
  refundOptions(sale({ paid_cash: 3000, on_credit: 5000, total: 8000 }))[0].label,
  view(sale({ paid_card: 4000, total: 4000, customer_id: null })),                // card, walk-in
  view(sale({ paid_cash: 4000, total: 4000, customer_id: null })),                // cash, walk-in
  view(sale({ paid_cash: 4000, total: 4000, kind: "delivery", delivery: { status: "out" } })),   // courier has it
  view(sale({ paid_cash: 4000, total: 4000, returned_total: 4000, returns: [{ refund_method: "cash", total: 4000 }] }))
]));
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestRefundOptions(unittest.TestCase):
    """#142: only the wrong refund choice is disabled; the best one is preselected; the rest stay available."""
    def test_options_follow_the_money_received(self):
        r = subprocess.run([shutil.which("node"), "-e", OPTS], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out[0], [["cash", True, False], ["credit", False, True]])           # cash disabled
        self.assertEqual(out[1], [["cash", False, False], ["original", False, True], ["credit", False, False]])
        self.assertEqual(out[2], "نقدًا من الخزينة (حتى 30.00 ج)")                          # the cap is shown
        self.assertEqual(out[3], [["cash", False, False], ["card", False, True]])           # card back to card
        self.assertEqual(out[4], [["cash", False, True]])                                   # no card option
        self.assertEqual(out[5], [["cash", True, False], ["credit", False, True]])          # courier's cash
        self.assertEqual(out[6], [["cash", True, False], ["credit", False, True]])          # cash already paid back


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, sid] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  let previews = 0, saves = 0;
  p.on('request', (r) => {
    if (r.method() !== 'POST' || !r.url().endsWith('/return')) return;
    let body = {};
    try { body = r.postDataJSON() || {}; } catch (e) { body = {}; }
    if (body.preview) previews++; else saves++;
  });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/sales/' + sid);
  await p.waitForSelector('#rGo');
  // part 2 (owner 04/12): a sale paid one way has no list at all, only a sentence saying where the money goes
  const out = { lists: await p.locator('#rMethod').count(), how: await p.locator('#rHow').innerText() };
  // owner 18/11: typing must replace, never append to a 0 (typing 3 gave 30)
  out.startValue = await p.locator('[data-ret]').first().inputValue();
  await p.locator('[data-ret]').first().click();
  await p.keyboard.press('Home');
  await p.keyboard.type('1');
  out.typed = await p.locator('[data-ret]').first().inputValue();
  await p.locator('#rReason').click();
  await p.locator('[data-ret]').first().click();                     // coming back: typing replaces what is there
  await p.keyboard.type('1');
  out.retyped = await p.locator('[data-ret]').first().inputValue();
  await p.locator('#rReason').fill('العميل غيّر رأيه');
  await p.locator('#rGo').click();
  await p.locator('dialog[open]').waitFor();                         // the one confirmation screen
  out.confirm = await p.locator('dialog[open]').innerText();
  out.beforeSave = saves;
  await p.locator('dialog[open] button[value="ok"]').click();
  await p.waitForTimeout(1500);
  out.previews = previews;
  out.saves = saves;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestReturnFormInBrowser(APICase):
    def test_credit_sale_shows_no_list_and_saves_only_after_the_confirmation(self):
        import uvicorn
        it = cat.create_item(self.db, self.ctx, {"name_en": "Test Strip", "pack_size": 3, "public_price": 3000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=30, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))
        s = Sales(self.db)
        from app.sales.cash import CashDrawer
        CashDrawer(self.db).open(self.ctx, 0)  # every store sale needs an open shift (final review P2-2)
        cust = s.create_customer(self.ctx, name="عميل آجل", credit_limit=100000)
        sid = s.create(self.ctx, customer_id=cust)
        d = s.add_line(self.ctx, sid, it, units=3)
        s.complete(self.ctx, sid, on_credit=d["total"])
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error"))
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            r = subprocess.run([shutil.which("node"), "-e", SCRIPT, f"http://127.0.0.1:{port}", "owner", OWNER_PW, sid],
                               capture_output=True, text=True, timeout=120, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            t.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["lists"], 0)                       # one way paid: no list to choose from
        self.assertEqual(out["how"], "الفلوس ترجع على حساب العميل")
        self.assertEqual((out["startValue"], out["typed"], out["retyped"]), ("", "1", "1"))
        self.assertIn("الأصناف اللي راجعة المخزون", out["confirm"])
        self.assertIn("الفلوس رايحة فين", out["confirm"])
        self.assertEqual(out["beforeSave"], 0)                  # nothing is written before the confirmation
        self.assertEqual((out["previews"], out["saves"]), (1, 1))
        rets = self.db.all("SELECT refund_method, total FROM sale_returns WHERE sale_id=?", (sid,))
        self.assertEqual([(x["refund_method"], x["total"]) for x in rets], [("credit", 1000)])
        self.assertEqual(s.balance(self.ctx, cust), 2000)
        self.assertFalse(self.db.one("SELECT count(*) c FROM cash_movements WHERE kind='refund'")["c"])
