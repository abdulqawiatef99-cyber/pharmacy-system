"""Small things of the counter that the readers of 1012, 1013 and 1027 left open (25/12/2026): the answer of «اعرضهم» for a name he has left moves nothing among the
answers of the next one, and a list that has come to its end says what to do; on a phone the red lines of refused boxes, over the foot of the invoice, hide nothing
he works on; and who may not read the stock is told the other price on the shelf, and not how much stands there. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

GOOD = [f"62200000{n:05}" for n in range(11, 17)]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, other, otherPw, ...good] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  const marked = () => p.evaluate(() => [...document.querySelectorAll('#posRes .res')].findIndex((r) => r.classList.contains('on'))), first = () => p.evaluate(() => document.querySelector('#posRes .res .grow > b')?.innerText.trim().split(' ')[0] || '');
  const bill = () => p.$$eval('#posCart [data-rm]', (x) => x.map((r) => r.closest('tr').querySelector('.name-line b').innerText.trim().split(/\s+/).slice(0, 2).join(' ')));
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.focus('#posQ');
  // «↓» on the last of eight asks for the rest, and he types another name before they come: the first of the new answers is the one Enter takes
  let free; const late = new Promise((ok) => { free = ok; });
  await p.route('**/api/items?**limit=60**', async (r) => { await late; await r.continue(); });
  await p.keyboard.type('manykind', { delay: 30 }); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 8);
  for (let i = 0; i < 8; i += 1) await p.keyboard.press('ArrowDown'); out.at = await marked();
  await p.fill('#posQ', ''); await p.keyboard.type('otherkind', { delay: 30 }); await p.waitForFunction(() => /OTHERKIND/.test(document.querySelector('#posRes .res')?.innerText || ''));
  const was = await marked(); free(); await wait(700); out.moved = [was, await marked(), await first()];
  await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-rm]', { timeout: 4000 }).catch(() => {}); await wait(200); out.bill = await bill();
  await p.keyboard.press('Control+Delete'); await wait(600);
  // a name of more kinds than the server gives: sixty more each time, and at the end what to do instead of the same press again
  await p.focus('#posQ'); await p.keyboard.type('endless', { delay: 30 }); await p.waitForSelector('#posMore'); out.end = [];
  for (let i = 0; i < 4; i += 1) { const n = await p.locator('#posRes .res').count(); await p.click('#posMore'); await p.waitForFunction((n) => document.querySelectorAll('#posRes .res').length > n, n, { timeout: 5000 }).catch(() => {}); out.end.push(await p.locator('#posRes .res').count()); }
  out.end.push(await p.locator('#posMore').count(), (await p.innerText('#posRes .res-more')).trim()); await p.keyboard.press('Escape');

  // on a phone: three good boxes, five that are refused, and three good ones behind them
  await p.setViewportSize({ width: 390, height: 844 }); await p.reload(); await p.waitForSelector('#posQ'); await p.focus('#posQ');
  const scan = async (code) => { await p.keyboard.type(code, { delay: 4 }); await p.keyboard.press('Enter'); await wait(450); };
  const see = () => p.evaluate(() => { const rows = [...document.querySelectorAll('#posCart [data-rm]')].map((b) => b.closest('tr').getBoundingClientRect()), red = document.querySelector('#posMissed').getBoundingClientRect(), last = rows.at(-1);
    return { lines: rows.length, red: Math.round(red.height), over: Math.round(last.bottom - red.top) }; });
  for (const code of good.slice(0, 3)) await scan(code);
  for (const n of [1, 2, 3, 4, 5]) await scan(`622999999999${n}`);
  out.phone = [];
  for (const code of good.slice(3)) { await scan(code); out.phone.push(await see()); }      // the line he has just scanned
  await p.evaluate(() => { const pane = document.querySelector('#posCart .invoice-lines'); pane.scrollTop = 0; pane.scrollTop = pane.scrollHeight; }); out.foot = await see();
  // a colleague who may not read the stock
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async ([u, w]) => { const h = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }; await fetch('/api/auth/logout', { method: 'POST', headers: h, body: '{}' }); await fetch('/api/auth/login', { method: 'POST', headers: h, body: JSON.stringify({ username: u, password: w }) }); }, [other, otherPw]);
  await p.goto('about:blank'); await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.reload(); await p.waitForSelector('#posQ'); await wait(300); await p.focus('#posQ'); await scan(good[0]); await p.waitForSelector('#posCart .other-price');
  out.blind = await p.evaluate(() => document.querySelector('#posCart .other-price').innerText.replace(/\\s+/g, ' ').trim());
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class WhatHeDidMeanwhile(APICase):
    def test_an_older_answer_and_a_red_line_are_in_nobodys_way(self):
        names = [f"Manykind {n:02}mg 20 tab" for n in range(1, 13)] + [f"Otherkind {n}mg 20 tab" for n in (5, 10, 20, 40)] + [f"Phoneline {n}mg 20 tab" for n in range(1, 7)] + [f"Endless {n}mg 20 tab" for n in range(1, 206)]
        for n, name in enumerate(names):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 5000}, barcodes=[GOOD[n - 16]] if 16 <= n < 22 else [], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=9, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            if n == 16:
                with self.db.transaction():
                    lot = inv.get_or_create_batch(self.db, self.ctx, item, "B", (local_today() + timedelta(days=500)).isoformat(), public_price=6500)
                    inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        seller = people.add_user(self.db, self.ctx, username="seller", full_name="بائع للاختبار", password="Seller-Pass-2026", role_code="assistant")
        people.set_exception(self.db, self.ctx, seller, "inventory.read", "deny")
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, "seller", "Seller-Pass-2026", *GOOD)
        self.assertEqual((out["at"], out["moved"], out["bill"]), (7, [0, 0, "OTHERKIND"], ["OTHERKIND 5MG"]))
        self.assertEqual([see["lines"] for see in out["phone"]], [4, 5, 6])
        for see in (*out["phone"], out["foot"]):
            self.assertGreater(see["red"], 100)
            self.assertLessEqual(see["over"], 1, out)
        self.assertEqual(out["end"], [60, 120, 180, 200, 0, "5 صنف آخر بهذا الاسم على الرف — اكتب حروفًا أكثر من الاسم"])
        self.assertEqual(out["blind"], "⚠ بسعر 65.00 على الرف: راجع السعر المكتوب على العلبة")
        self.assertEqual(out["errors"], [])
