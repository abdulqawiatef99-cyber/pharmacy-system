"""Review of 6 Dec on the print-choice card: after a sale with no printer the card must not take the keyboard focus
(the next barcode + Enter went to its first button and left the sale) and must not cover the payment column."""
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from PIL import Image

from app.catalog import service as cat
from app.inventory import service as inv
from app.printing import escpos, settings as rs
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase
from tests.test_spooler import FakeSpooler

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code, w, h] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: +w, height: +h } });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, x]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: x }) }), [user, pw]);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForSelector('table.cart [data-minus]', { timeout: 10000 });
  // put a second line in the basket's way: the next customer's first scan
  await p.keyboard.press('F9');
  await p.waitForFunction(() => document.querySelectorAll('table.cart [data-minus]').length === 0, null, { timeout: 15000 });
  await p.waitForSelector('#printChoice[open]', { timeout: 10000 });
  await p.waitForTimeout(300);
  const out = await p.evaluate(() => {
    const card = document.getElementById('printChoice');
    const r = card.getBoundingClientRect();
    const covered = (sel) => { const e = document.querySelector(sel); if (!e) return null;
      const q = e.getBoundingClientRect(); if (!q.width) return null;
      const hit = document.elementFromPoint(q.left + q.width / 2, q.top + q.height / 2);
      return !!hit && card.contains(hit); };
    const overlap = (sel) => { const e = document.querySelector(sel); if (!e) return null;
      const q = e.getBoundingClientRect(); if (!q.width) return null;
      return !(q.right <= r.left || q.left >= r.right || q.bottom <= r.top || q.top >= r.bottom); };
    return { modal: card.matches(':modal'), active: document.activeElement && (document.activeElement.id || document.activeElement.tagName),
      insideCard: card.contains(document.activeElement),
      covered: { done: covered('#posDone'), cash: covered('[data-m="cash"]'), given: covered('#payGiven'), q: covered('#posQ') },
      overlap: { done: overlap('#posDone'), cash: overlap('[data-m="cash"]'), given: overlap('#payGiven'), q: overlap('#posQ'), cart: overlap('table.cart') },
      card: [r.left, r.top, r.width, r.height].map(Math.round) };
  });
  // the next customer: the cashier scans without touching the mouse
  await p.locator('#posQ').focus();
  await p.keyboard.type(code, { delay: 5 }); await p.keyboard.press('Enter');
  await p.waitForTimeout(800);
  out.hash = await p.evaluate(() => location.hash);
  out.cartLines = await p.locator('table.cart [data-minus]').count();
  // a keyboard user presses Enter with nothing focused by hand: still not the card's first button
  out.cardStillThere = await p.locator('#printChoice').count();
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestPrintCardNeverBlocksTheCounter(APICase):
    def _run(self, w, h):
        import uvicorn
        it = cat.create_item(self.db, self.ctx, {"name_en": "Test Item", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010359")
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        rs.save(self.db, self.ctx, {"auto_receipt": True, "auto_receipt_min": 0})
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
            r = subprocess.run([shutil.which("node"), "-e", SCRIPT, f"http://127.0.0.1:{port}", "owner", OWNER_PW,
                                "6221043010359", str(w), str(h)], capture_output=True, text=True, timeout=120, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            t.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def check(self, w, h):
        out = self._run(w, h)
        self.assertFalse(out["modal"], out)
        self.assertFalse(out["insideCard"], out)                       # the keyboard stays with the cashier
        self.assertEqual(out["hash"], "#/pos", out)                     # the next scan did not press a card button
        self.assertEqual(out["cartLines"], 1, out)                      # ... and it added a line
        self.assertEqual(out["cardStillThere"], 1, out)                 # the card is still there to read and close
        for k in ("done", "cash", "given", "q"):
            self.assertFalse(out["covered"][k], (k, out))
            self.assertFalse(out["overlap"][k], (k, out))

    def test_desktop_window(self):
        self.check(1280, 720)

    def test_small_window(self):
        self.check(1024, 600)
