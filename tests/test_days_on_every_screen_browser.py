"""Every screen of the program, opened on a small invented pharmacy: a day reads day/month/year (owner 05/12), and 07 Dec 2026 on an
English screen, whose reader takes 07/12/2026 for 12 July. The list of screens is the program's own, so a new one is opened too.
(full review of 22/12/2026: thirty places were still year first, and each had been looked at by somebody)"""
import json
import re
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from app import config
from app.api.app import create_app
from app.core import people
from app.core.clock import local_today
from app.db import Database
from app.finance import schedules
from app.procurement import returns
from app.purchasing.service import Purchasing
from app.sales import customers
from app.staff import messages
from tests.helpers import DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node

ROOT = Path(__file__).resolve().parents[1]
PW = "Perf-Owner-2026"                                   # the invented owner of scripts/perf/loadgen.py

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, list] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.route('**/api/system/update', (r) => r.fulfill({ json: { version: '1.0', installed: null, latest: null, channel: 'develop', available: false } }));   // not GitHub's business
  await p.evaluate(async () => { const m = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${m.organization.id}:${m.user.id}`, JSON.stringify({ all: 1 })); });
  const out = { ar: {}, en: {}, texts: 0, errors: [] }; p.on('pageerror', (e) => out.errors.push(e.message));
  for (const lang of ['ar', 'en']) {
    await p.evaluate(async (lang) => { await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang }) }); }, lang);
    await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#app h1');
    if (lang === 'en') await p.waitForFunction(() => document.documentElement.lang === 'en');
    for (const screen of JSON.parse(list)) {
      await p.evaluate((h) => { location.hash = h; }, '#/' + screen); await p.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {}); await p.waitForTimeout(120);
      const [n, bad] = await p.evaluate((lang) => {
        const wrong = lang === 'en' ? /(?<![\d/-])(?:\d\d\/\d\d\/20\d\d|20\d\d-\d\d(?:-\d\d)?)(?![\d/-])/ : /(?<![\d/-])20\d\d-\d\d(?:-\d\d)?(?![\d/-])/;
        const bad = new Set(), w = document.createTreeWalker(document.querySelector('#app'), NodeFilter.SHOW_TEXT);
        let n = 0;
        const look = (t) => { n += /\d/.test(t); if (wrong.test(t)) bad.add(t.replace(/\s+/g, ' ').trim().slice(0, 100)); };
        for (let t; (t = w.nextNode());) if (!t.parentElement.closest('script,style,[data-raw],.iname-ar')) look(t.nodeValue);
        document.querySelectorAll('#app [title]').forEach((e) => look(e.title));
        return [n, [...bad]];
      }, lang);
      out.texts += n; if (bad.length) out[lang][screen] = bad;
    }
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestEveryScreen(DBTestCase):
    def every_screen(self):
        """The invented pharmacy with something on every screen; the addresses of its screens (tests/test_phone_figures_whole_browser.py too)."""
        r = subprocess.run([sys.executable, str(ROOT / "scripts/perf/loadgen.py"), "--out", str(self.tmp / "fake"), "--days", "8", "--items", "60", "--customers", "6",
                            "--suppliers", "3", "--per-day", "4-6", "--attachment-kb", "1", "--quiet"], capture_output=True, text=True, timeout=200, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        data = self.tmp / "fake" / "final" / "data"
        self.db.close()
        self.db = Database(data / "pharmacy.db")
        self.ctx = ctx = self.login("owner", PW)
        settings = replace(config.load(), upload_dir=data / "uploads", anthropic_api_key=None, data_dir=data, backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, settings, purchasing := Purchasing(self.db, settings))
        today = local_today()

        def one(sql, *args):
            return self.db.one(sql, args)["id"]
        customer = one("SELECT customer_id id FROM sales WHERE customer_id IS NOT NULL AND status='completed' LIMIT 1")
        lot = self.db.one("SELECT m.item_id, m.batch_id, p.supplier_id, i.pack_size FROM stock_movements m JOIN items i ON i.id=m.item_id JOIN purchase_invoices p ON p.id=m.ref_id"
                          " JOIN stock_balances s ON s.item_id=m.item_id AND s.batch_key=m.batch_id WHERE m.movement_type='purchase' AND s.qty>=2*i.pack_size LIMIT 1")
        customers.save_refill(self.db, ctx, customer, lot["item_id"], 1, 30)
        returns.create(self.db, ctx, lot["supplier_id"], [{"item_id": lot["item_id"], "batch_id": lot["batch_id"], "qty_base": lot["pack_size"], "reason": "overstock"}])
        schedules.save(self.db, ctx, {"name": "إيجار", "amount": 50000, "day_of_month": 1, "every_months": 1, "remind_days": 5, "paid_from": "outside",
                                      "category_id": one("SELECT id FROM expense_categories LIMIT 1")})
        helper = people.add_user(self.db, ctx, username="mona", full_name="Mona", password="Staff-Pass-2026", role_code="assistant")
        messages.post(self.db, ctx, helper, "عدّ الرف", task=True, due=(today + timedelta(days=3)).isoformat())
        with self.db.transaction():
            self.db.execute("UPDATE items SET shortage_at='2026-12-01T10:00:00Z' WHERE id=?", (lot["item_id"],))
        draft = purchasing.create_manual(ctx, supplier_id=lot["supplier_id"])

        js = (ROOT / "app/web/app.js").read_text(encoding="utf-8")
        block = js[js.index("const SCREENS = {"):]
        screens = re.findall(r'(?:^|[,{]\s*|\n\s+)"?([a-z][a-z-]+)"?: \["', block[:block.index("\n};")])
        self.assertGreater(len(screens), 40)
        screens += [f"items/{lot['item_id']}", f"customers/{customer}", f"suppliers/{lot['supplier_id']}", f"purchases/{draft}", f"messages/{helper}", "customers?f=refill",
                    "purchases/" + one("SELECT id FROM purchase_invoices WHERE status='approved' LIMIT 1"), "sales/" + one("SELECT id FROM sales WHERE status='completed' LIMIT 1"),
                    "supplier-returns/" + one("SELECT id FROM supplier_returns LIMIT 1"), "users/" + helper]
        return screens

    def test_no_day_is_read_year_first(self):
        out = run_node(self, SCRIPT, "owner", PW, json.dumps(self.every_screen()))
        self.assertEqual(out["errors"], [])
        self.assertGreater(out["texts"], 1000, "the screens were empty")
        self.maxDiff = None
        self.assertEqual((out["ar"], out["en"]), ({}, {}))
