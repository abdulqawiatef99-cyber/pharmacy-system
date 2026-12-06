"""Trial #2 (#36, Codex on #37): the browser fallback prints from a hidden frame, never a pop-up.

`window.open` after an `await` is a pop-up the browser may block (it did on the pharmacy PC). The first
test checks the source in CI; the second drives a real Chromium against the running app where Node +
Playwright exist (skipped elsewhere, like the raqm tests), clicking a button whose handler awaits the
API before printing."""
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

from app.inventory import service as inv
from app.printing import settings as rs
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")



class TestPrintFallbackSource(unittest.TestCase):
    def test_printable_pages_are_never_opened_as_popups(self):
        self.assertNotRegex(JS, r"window\.open\(`/(receipt|labels|shift-report)")
        # receipts, slips and reports no longer reach the frame on their own: they go to the printer first
        # (printDoc) and the frame is only the cashier's choice (tests/test_direct_print_docs.py); labels keep it
        self.assertIn("printInFrame(`/labels?items=", JS)
        self.assertIn("printInFrame(pageUrl)", JS)

    def test_frame_is_hidden_and_loads_the_page(self):
        body = re.search(r"function printInFrame\(url\) \{(.*?)\n\}", JS, re.S).group(1)
        self.assertIn('createElement("iframe")', body)
        self.assertIn("f.src = url", body)
        self.assertIn("width:0;height:0", body)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const ctx = await b.newContext();
  // every frame records print() instead of opening a dialog
  await ctx.addInitScript(() => { window.print = () => { window.top.__printed = (window.top.__printed || []).concat(location.pathname); }; });
  const p = await ctx.newPage();
  let popups = 0;
  ctx.on('page', () => { popups += 1; });
  await p.goto(base + '/');
  // the app's first check (no session -> 401 -> #/login) must finish before we log in and change the hash,
  // or its late answer sends the page back to the login screen (seen once on CI, #91)
  await p.waitForSelector('#loginForm');
  const st = await p.evaluate(async ([u, w]) => (await fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) })).status, [user, pw]);
  await p.goto(base + '/#/system');
  await p.locator('#rcTry').click();
  await p.waitForFunction(() => (window.__printed || []).length > 0, null, { timeout: 15000 });
  const out = await p.evaluate(() => ({ printed: window.__printed,
      frame: !!document.querySelector('#printFrame'),
      text: document.querySelector('#printFrame').contentDocument.body.innerText }));
  console.log(JSON.stringify({ login: st, popups, ...out }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPrintFallbackInBrowser(APICase):
    def test_receipt_prints_from_hidden_frame_after_await(self):
        import uvicorn
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 0)
        rs.save(self.db, self.ctx, {"receipt_target": "browser"})   # browser printing chosen on purpose: the page prints
        s = Sales(self.db)
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, self.pan, units=1)
        f = s.safety_check(self.ctx, sid)
        s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "x" for i in range(len(f))})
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
            r = subprocess.run([shutil.which("node"), "-e", SCRIPT, f"http://127.0.0.1:{port}", "owner", OWNER_PW],
                               capture_output=True, text=True, timeout=90, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            t.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["login"], 200)
        self.assertEqual(out["popups"], 0)                       # no new tab / window
        self.assertTrue(out["frame"])
        self.assertEqual(out["printed"], [f"/receipt/{sid}"])    # printed inside the frame, not the app
        self.assertIn("المطلوب", out["text"])                    # the receipt itself loaded (not blocked)


SCRIPT_ASK = SCRIPT.replace("""  await p.locator('#rcTry').click();
  await p.waitForFunction(() => (window.__printed || []).length > 0, null, { timeout: 15000 });
  const out = await p.evaluate(() => ({ printed: window.__printed,
      frame: !!document.querySelector('#printFrame'),
      text: document.querySelector('#printFrame').contentDocument.body.innerText }));
  console.log(JSON.stringify({ login: st, popups, ...out }));""", """  await p.locator('#rcTry').click();
  await p.waitForSelector('#printChoice[open]', { timeout: 15000 });
  await p.waitForTimeout(1500);                                   // long enough for a page to open by itself
  const asked = await p.evaluate(() => ({ dialog: document.querySelector('#printChoice').innerText,
      frameBefore: document.querySelectorAll('#printFrame').length, printedBefore: (window.__printed || []).length }));
  await p.locator('#printChoice button[value=page]').click();
  await p.waitForFunction(() => (window.__printed || []).length > 0, null, { timeout: 15000 });
  const after = await p.evaluate(() => ({ printed: window.__printed, frameAfter: document.querySelectorAll('#printFrame').length }));
  console.log(JSON.stringify({ login: st, popups, ...asked, ...after }));""")


@needs_browser
class TestNoPrinterAsksInBrowser(APICase):
    """Owner 5 Dec, in a real Chromium: no receipt printer set -> the message and its buttons show, NO page and no
    print dialog open on their own; the page prints only after «اطبع في صفحة» is pressed."""

    def test_no_printer_shows_the_message_and_opens_nothing_until_the_button(self):
        import uvicorn
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 0)                                # no receipt printer is set in this test
        s = Sales(self.db)
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, self.pan, units=1)
        f = s.safety_check(self.ctx, sid)
        s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "x" for i in range(len(f))})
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
            r = subprocess.run([shutil.which("node"), "-e", SCRIPT_ASK, f"http://127.0.0.1:{port}", "owner", OWNER_PW],
                               capture_output=True, text=True, timeout=90, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            t.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["login"], 200)
        self.assertIn("لم تُختر طابعة الإيصال", out["dialog"])
        self.assertIn("افتح الإعدادات", out["dialog"])
        self.assertIn("اطبع في صفحة", out["dialog"])
        self.assertEqual((out["frameBefore"], out["printedBefore"], out["popups"]), (0, 0, 0))   # nothing opened on its own
        self.assertEqual(out["printed"], [f"/receipt/{sid}"])                                     # only after the button
        self.assertEqual(out["frameAfter"], 1)


SCRIPT_SUPPLIER = SCRIPT.replace("""  await p.goto(base + '/#/system');
  await p.locator('#rcTry').click();
  await p.waitForFunction(() => (window.__printed || []).length > 0, null, { timeout: 15000 });
  const out = await p.evaluate(() => ({ printed: window.__printed,
      frame: !!document.querySelector('#printFrame'),
      text: document.querySelector('#printFrame').contentDocument.body.innerText }));
  console.log(JSON.stringify({ login: st, popups, ...out }));""", """  await p.goto(base + '/#/supplier-returns/' + process.argv[4]);
  await p.locator('[data-print="supplier-return"]').click();
  await p.waitForSelector('#printChoice[open]', { timeout: 15000 });
  await p.waitForTimeout(1000);
  const before = await p.evaluate(() => ({ frameBefore: document.querySelectorAll('#printFrame').length, printedBefore: (window.__printed || []).length }));
  await p.locator('#printChoice button[value=page]').click();
  await p.waitForFunction(() => (window.__printed || []).length > 0, null, { timeout: 15000 });
  const out = await p.evaluate(() => ({ printed: window.__printed,
      text: document.querySelector('#printFrame').contentDocument.body.innerText }));
  console.log(JSON.stringify({ login: st, popups, ...before, ...out }));""")


@needs_browser
class TestSupplierSlipPageInBrowser(APICase):
    """Review of 5 Dec: with no printer set, «اطبع في صفحة» on the supplier-return slip must really load the page in the
    frame and print it (a missing frame-ancestors allowance made the browser refuse it, silently)."""

    def test_the_page_choice_loads_and_prints_the_supplier_slip(self):
        import uvicorn
        from app.procurement import returns
        from app.catalog import service as cat
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=10, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("15"))
        supplier = cat.create_supplier(self.db, self.ctx, name="مورد المتصفح")
        rid = returns.create(self.db, self.ctx, supplier, [{"item_id": self.pan, "batch_id": b, "qty_base": 2,
                                                          "reason": "overstock"}], "ملاحظة", explicit_unit_values=True)["id"]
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
            r = subprocess.run([shutil.which("node"), "-e", SCRIPT_SUPPLIER, f"http://127.0.0.1:{port}", "owner", OWNER_PW, rid],
                               capture_output=True, text=True, timeout=90, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            t.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["frameBefore"], out["printedBefore"], out["popups"]), (0, 0, 0))
        self.assertEqual(out["printed"], [f"/supplier-return/{rid}"])        # the page loaded in the frame and printed
        self.assertIn("إذن مرتجع للمورد", out["text"])                       # its content is really there
        self.assertIn("مورد المتصفح", out["text"])


if __name__ == "__main__":
    unittest.main()
