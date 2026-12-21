"""Owner request 5/12: the near-expiry strip must never cover a button. Sales screen with a full draft and the
purchase screen with a full invoice, at 1366x768, 1024x768 and 412x800: the strip sits at the bottom of the
screen and إتمام البيع / اعتماد stay fully above it, with the dhikr strip on as well and with nothing to warn
about (no bar at all). Screenshots are written next to the run for the owner."""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app import config
from app.catalog import service as catalog
from app.core import people, staff_ui
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales, local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SHOTS = Path("/tmp/shots")

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, dir, pid] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  const measure = () => p.evaluate(() => {
    const box = (sel) => { const el = document.querySelector(sel); if (!el) return null;
      const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right }; };
    const strip = document.querySelector('#alertBar');
    const shown = strip && !strip.hidden && strip.getBoundingClientRect().height > 0;
    return { strip: shown ? { ...box('#alertBar'), text: strip.textContent.trim() } : null,
             dhikr: box('#dhikrBar'), done: box('#posDone'), approve: box('#approve'),
             side: box('.invoice-side'), bar: box('.pos-bar'), quick: box('#posQuick'),
             bodyPad: parseFloat(getComputedStyle(document.body).paddingBottom) || 0,
             vw: innerWidth, vh: innerHeight, scrollW: document.documentElement.scrollWidth };
  });
  const shot = async (name) => p.screenshot({ path: dir + '/' + name + '.png' });
  const out = { widths: {}, zero: null, dhikr: null, errors };
  for (const [w, h] of [[1366, 768], [1024, 768], [412, 800]]) {
    await p.setViewportSize({ width: w, height: h });
    await p.goto(base + '/#/pos');
    await p.waitForSelector('table.cart tbody tr');
    await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const pos = await measure();
    await shot(`pos-${w}`);
    await p.evaluate(() => scrollTo(0, document.body.scrollHeight));
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const posBottom = await measure();
    await p.evaluate(() => scrollTo(0, 0));
    await p.goto(base + '/#/purchases/' + pid);
    await p.waitForSelector('table.lines tbody tr');
    await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const purchase = await measure();
    await shot(`purchase-${w}`);
    out.widths[w] = { pos, posBottom, purchase };
  }
  // both strips on: the warning strip sits on top of the dhikr one, and neither covers a button
  await p.setViewportSize({ width: 1024, height: 768 });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart tbody tr');
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await p.waitForSelector('#dhikrBar', { timeout: 8000 }).catch(() => {});
  await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  out.dhikr = await measure();
  await shot('both-strips-1024');
  // nothing to warn about: no bar at all
  await p.evaluate(async () => { await fetch('/api/settings/staff-ui', { method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
    body: JSON.stringify({ expiry_months: 1, alerts_on: true }) }); });
  await p.reload();
  await p.waitForSelector('table.cart tbody tr');
  await p.waitForTimeout(800);
  out.zero = await measure();
  await shot('no-warnings-1024');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


QUIET = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const asked = [], errors = [];
  // the approval flow starts by asking who can approve (/api/approvers) and ends at /api/approvals/check:
  // neither may happen for this path
  p.on('request', (r) => { if (/\/api\/(approvals\/check|approvers)/.test(r.url())) asked.push(r.url()); });
  p.on('pageerror', (e) => errors.push(String(e)));
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart tbody tr').catch(() => {});
  await p.waitForTimeout(3000);
  const out = {
    strip: await p.evaluate(() => { const b = document.querySelector('#alertBar'); return b && !b.hidden ? b.textContent.trim() : null; }),
    dialog: await p.locator('#approveDlg').count(),
    approvals: asked.length,
    asked,
    errors,
  };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


MEASURE_ALL = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, dir, label, lang] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  if (lang === 'en') {          // the person's own language setting, the same way the settings screen saves it
    await p.evaluate(async () => { await fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ lang: 'en' }) }); });
  }
  const out = { widths: {}, errors };
  for (const w of [1366, 1024, 412]) {
    await p.setViewportSize({ width: w, height: 768 });
    await p.goto(base + '/#/pos');
    if (lang === 'en') {                                  // the screen switches to English before it draws
      for (let i = 0; i < 60; i++) { if (await p.evaluate(() => document.documentElement.lang === 'en')) break; await p.waitForTimeout(100); }
    }
    await p.waitForSelector('table.cart tbody tr');
    await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
    await p.waitForTimeout(lang === 'en' ? 900 : 400);
    await p.keyboard.press('Escape').catch(() => {});     // a first-visit tour bubble would sit over the bottom strip
    await p.waitForTimeout(250);
    await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
    out.widths[w] = await p.evaluate(() => {
      const box = (sel) => { const el = document.querySelector(sel); if (!el) return null;
        const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom }; };
      const b = document.querySelector('#alertBar');
      if (!b || b.hidden) return { strip: null, vw: innerWidth };
      const wide = b.querySelector('.wide'), narrow = b.querySelector('.narrow');
      return { strip: { scrollW: b.scrollWidth, clientW: b.clientWidth, top: b.getBoundingClientRect().top,
                        text: (wide || b).textContent.trim(), shortText: (narrow || b).textContent.trim() },
               done: box('#posDone'), approve: box('#approve'), side: box('.invoice-side'),
               vw: innerWidth, vh: innerHeight, pageW: document.documentElement.scrollWidth,
               lang: document.documentElement.lang };
    });
    if (w !== 1024) await p.screenshot({ path: dir + '/' + lang + '-' + w + '-' + label + '.png' });
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

@needs_browser
class TestExpiryBarLayout(APICase):
    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        sale_id = sale.create(self.ctx)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        self.purchase_id = purchase.create_manual(self.ctx, supplier_id=supplier)
        purchase.update_header(self.ctx, self.purchase_id, {"invoice_no": "STRIP-1"}, None)
        far = (local_today() + timedelta(days=730)).isoformat()
        soon = (local_today() + timedelta(days=45)).isoformat()
        for i in range(24):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Synthetic Item {i:02}",
                                                           "pack_size": 2, "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
                if i < 3:                       # three lots inside the default six months: the strip has work to do
                    near = inventory.get_or_create_batch(self.db, self.ctx, item, "B2", soon)
                    inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=near,
                                            movement_type="purchase", unit_cost=Decimal("5"))
            sale.add_line(self.ctx, sale_id, item, packs=1)
            purchase.add_line(self.ctx, self.purchase_id, {"item_id": item, "qty": 1, "public_price": 1000,
                                                            "discount_bp": 2000, "batch_no": "B1",
                                                            "expiry_date": far}, None)
        staff_ui.save(self.db, self.ctx, {"dhikr_on": True})     # both strips on for the whole run
        SHOTS.mkdir(parents=True, exist_ok=True)

    def check_width(self, name, m):
        """The strip is on the bottom of the screen and the screen's own buttons are above it."""
        self.assertIsNotNone(m["strip"], f"{name}: no strip on screen {m}")
        self.assertLessEqual(m["strip"]["bottom"], m["vh"] + 1, name)
        self.assertGreater(m["strip"]["bottom"], m["vh"] - 40, name)
        self.assertGreater(m["bodyPad"], 0, f"{name}: the page does not reserve the strip's height")
        self.assertLessEqual(m["scrollW"], m["vw"] + 1, f"{name}: the strip made the page scroll sideways")
        for key in ("done", "approve"):
            if m[key]:
                self.assertLessEqual(m[key]["bottom"], m["strip"]["top"] + 1,
                                     f"{name}: {key} is under the strip ({m[key]} vs {m['strip']})")
                self.assertGreaterEqual(m[key]["top"], 0, name)
        if m["side"]:
            self.assertLessEqual(m["side"]["bottom"], m["strip"]["top"] + 1, f"{name}: the payment panel is under the strip")

    def test_the_strip_never_covers_a_button(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(SHOTS), self.purchase_id)
        self.assertEqual(out["errors"], [])
        text = out["widths"]["1366"]["pos"]["strip"]["text"]
        self.assertIn("3 تشغيلات تنتهي خلال 6 شهور", text)      # the count and the owner's window, said correctly
        self.assertIn("تشغيلات", out["widths"]["412"]["pos"]["strip"]["text"])   # the short form keeps the window
        for w in ("1366", "1024", "412"):
            self.check_width(f"pos {w}", out["widths"][w]["pos"])
            self.check_width(f"purchase {w}", out["widths"][w]["purchase"])
            bottom = out["widths"][w]["posBottom"]
            if bottom.get("quick") and bottom.get("strip"):
                self.assertLessEqual(bottom["quick"]["bottom"], bottom["strip"]["top"] + 1,
                                     f"pos {w}: the quick-sale row is under the strip at the end of the page")
        # both strips: the warning strip keeps the bottom edge and the dhikr strip stands on the top one (owner,
        # note of 20/12), so the two never meet and neither covers a button
        d = out["dhikr"]
        self.assertIsNotNone(d["strip"])
        self.assertIsNotNone(d["dhikr"])
        self.assertLessEqual(d["dhikr"]["top"], 1, d)
        self.assertGreaterEqual(d["strip"]["bottom"], d["vh"] - 40, d)
        self.assertLessEqual(d["dhikr"]["bottom"], d["strip"]["top"] + 1, d)
        self.assertLessEqual(d["done"]["bottom"], d["strip"]["top"] + 1, d)
        # nothing to warn about: no bar at all, and the page gives the height back
        z = out["zero"]
        self.assertIsNone(z["strip"], z)
        self.assertLess(z["bodyPad"], 30, z)        # only the strip's own reserve at the top is left (~18px)
        self.assertLessEqual(z["dhikr"]["top"], 1, z)          # the dhikr strip keeps the top edge
        self.assertLessEqual(z["done"]["bottom"], z["vh"] + 1, z)
        for name in ("pos-1366", "pos-1024", "pos-412", "purchase-1366", "purchase-1024", "purchase-412",
                     "both-strips-1024", "no-warnings-1024"):
            self.assertTrue((SHOTS / f"{name}.png").exists(), name)

    def _expired_items(self, count):
        """`count` lots already expired seven days ago, each with stock on the shelf."""
        past = (local_today() - timedelta(days=7)).isoformat()
        made = []
        for n in range(1, count + 1):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Expired Item {n:02}", "pack_size": 1,
                                                           "public_price": 100})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "E1", past)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            made.append((item, batch))
        return made

    def _set_expired(self, items, n):
        """Exactly n of those lots in stock, the rest pulled off the shelf, so the strip counts what we say."""
        with self.db.transaction():
            for i, (item, batch) in enumerate(items, start=1):
                have = inventory.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, item, batch)
                want = 4 if i <= n else 0
                if have != want:
                    inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=want - have,
                                            batch_id=batch, movement_type="adjustment")

    def _drop_near_stock(self):
        """Nothing near: the three lots inside six months leave the shelf, so only expired ones are left."""
        soon = (local_today() + timedelta(days=45)).isoformat()
        rows = self.db.all("SELECT sb.item_id item_id, sb.batch_key batch_key, sb.qty qty FROM stock_balances sb"
                           " JOIN batches b ON b.id=sb.batch_key WHERE sb.org_id=? AND sb.branch_id=?"
                           " AND b.expiry_date=? AND sb.qty>0", (self.ctx.org_id, self.ctx.branch_id, soon))
        with self.db.transaction():
            for r in rows:
                inventory.post_movement(self.db, self.ctx, item_id=r["item_id"], qty_delta=-int(r["qty"]),
                                        batch_id=r["batch_key"], movement_type="adjustment")

    ARABIC = {
        (3, 1): ("✕ تشغيلة منتهية · 3 تشغيلات خلال 6 شهور — قبل 7 أيام",
                 "✕ تشغيلة منتهية الصلاحية · 3 تشغيلات تنتهي خلال 6 شهور — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (3, 2): ("✕ تشغيلتين منتهية · 3 تشغيلات خلال 6 شهور — قبل 7 أيام",
                 "✕ تشغيلتين منتهية الصلاحية · 3 تشغيلات تنتهي خلال 6 شهور — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (3, 3): ("✕ 3 تشغيلات منتهية · 3 تشغيلات خلال 6 شهور — قبل 7 أيام",
                 "✕ 3 تشغيلات منتهية الصلاحية · 3 تشغيلات تنتهي خلال 6 شهور — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (3, 11): ("✕ 11 تشغيلة منتهية · 3 تشغيلات خلال 6 شهور — قبل 7 أيام",
                  "✕ 11 تشغيلة منتهية الصلاحية · 3 تشغيلات تنتهي خلال 6 شهور — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (0, 1): ("✕ تشغيلة منتهية — قبل 7 أيام",
                 "✕ تشغيلة منتهية الصلاحية — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (0, 2): ("✕ تشغيلتين منتهية — قبل 7 أيام",
                 "✕ تشغيلتين منتهية الصلاحية — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (0, 3): ("✕ 3 تشغيلات منتهية — قبل 7 أيام",
                 "✕ 3 تشغيلات منتهية الصلاحية — أقربها Expired Item {n} انتهت قبل 7 أيام"),
        (0, 11): ("✕ 11 تشغيلة منتهية — قبل 7 أيام",
                  "✕ 11 تشغيلة منتهية الصلاحية — أقربها Expired Item {n} انتهت قبل 7 أيام"),
    }
    ENGLISH = {
        (3, 1): ("✕ 1 lot has expired · 3 lots within 6 months — 7 days ago",
                 "✕ 1 lot has expired · 3 lots end within 6 months — nearest Expired Item {n} ended 7 days ago"),
        (3, 2): ("✕ 2 lots have expired · 3 lots within 6 months — 7 days ago",
                 "✕ 2 lots have expired · 3 lots end within 6 months — nearest Expired Item {n} ended 7 days ago"),
        (3, 3): ("✕ 3 lots have expired · 3 lots within 6 months — 7 days ago",
                 "✕ 3 lots have expired · 3 lots end within 6 months — nearest Expired Item {n} ended 7 days ago"),
        (3, 11): ("✕ 11 lots have expired · 3 lots within 6 months — 7 days ago",
                  "✕ 11 lots have expired · 3 lots end within 6 months — nearest Expired Item {n} ended 7 days ago"),
        (0, 1): ("✕ 1 lot has expired — 7 days ago", "✕ 1 lot has expired — nearest Expired Item {n} ended 7 days ago"),
        (0, 2): ("✕ 2 lots have expired — 7 days ago", "✕ 2 lots have expired — nearest Expired Item {n} ended 7 days ago"),
        (0, 3): ("✕ 3 lots have expired — 7 days ago", "✕ 3 lots have expired — nearest Expired Item {n} ended 7 days ago"),
        (0, 11): ("✕ 11 lots have expired — 7 days ago", "✕ 11 lots have expired — nearest Expired Item {n} ended 7 days ago"),
    }

    def _walk_the_eight(self, lang):
        """The eight states (1, 2, 3, 11 expired, with three near lots and with none) on the real screen at
        1366, 1024 and 412. Returns {(near, expired): {width: measurement}} and checks the strip fits."""
        items = self._expired_items(11)
        seen = {}
        for near in (3, 0):
            if near == 0:
                self._drop_near_stock()                  # nothing near: only the expired segment is left
            for n in (1, 2, 3, 11):
                self._set_expired(items, n)
                out = run_node(self, MEASURE_ALL, "owner", OWNER_PW, str(SHOTS), f"{n}exp-{near}near", lang)
                self.assertEqual(out["errors"], [])
                for w in ("1366", "1024", "412"):
                    m = out["widths"][w]
                    self.assertIsNotNone(m["strip"], f"{lang} {n} expired {near} near at {w}: no strip {m}")
                    self.assertEqual(m["lang"], "en" if lang == "en" else "ar", m)
                    self.assertEqual(m["vw"], int(w), m)
                    self.assertEqual(m["strip"]["scrollW"], m["strip"]["clientW"],
                                     f"{lang} {n} expired {near} near at {w} overflows: {m['strip']}")
                    self.assertLessEqual(m["pageW"], m["vw"] + 1, f"{w}: the strip made the page scroll sideways")
                    self.assertLessEqual(m["strip"]["top"], m["vh"] + 1, m)
                    for key in ("done", "approve", "side"):
                        if m[key]:
                            self.assertLessEqual(m[key]["bottom"], m["strip"]["top"] + 1,
                                                 f"{lang} {w}: {key} is under the strip ({m[key]} vs {m['strip']})")
                seen[(near, n)] = out["widths"]
        return seen

    def test_the_arabic_strip_at_three_widths(self):
        """The eight Arabic sentences, wide at 1366 and 1024 and short at 412, measured on the real screen."""
        seen = self._walk_the_eight("ar")
        for key, (short, wide) in self.ARABIC.items():
            near, n = key
            self.assertEqual(seen[key]["412"]["strip"]["shortText"], short, key)
            for w in ("1366", "1024"):
                self.assertRegex(seen[key][w]["strip"]["text"], "^" + wide.format(n="[0-9][0-9]") + "$", key)

    def test_the_english_strip_at_three_widths(self):
        """English screens: the strip is written in English with real plurals, no Arabic left in it, and it fits
        at 1366, 1024 and 412. Screenshots of the English strip at 1366 and 412 go next to the run."""
        seen = self._walk_the_eight("en")
        for key, (short, wide) in self.ENGLISH.items():
            near, n = key
            self.assertEqual(seen[key]["412"]["strip"]["shortText"], short, key)
            for w in ("1366", "1024"):
                self.assertRegex(seen[key][w]["strip"]["text"], "^" + wide.format(n="[0-9][0-9]") + "$", key)
            for w in ("1366", "1024", "412"):
                text = seen[key][w]["strip"]["shortText"] + " " + seen[key][w]["strip"]["text"]
                self.assertNotRegex(text, "[\\u0600-\\u06FF]",
                                    f"{key} at {w}: Arabic left in the English strip: {text}")
        for name in ("en-1366-11exp-3near", "en-412-11exp-3near", "en-1366-11exp-0near", "en-412-11exp-0near"):
            self.assertTrue((SHOTS / f"{name}.png").exists(), name)

    def test_the_english_strip_names_the_item_in_english(self):
        """An item that carries both names: the English strip says the English one and has no Arabic in it. The
        review of 5/12 found the strip read name_ar first, so an English screen said «nearest أموكسيسيل ٥٠٠ ended
        10 days ago»; the fixtures above have name_en only, which is why they never caught it."""
        past = (local_today() - timedelta(days=10)).isoformat()
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Amoxil 500 Caps",
                                                       "name_ar": "أموكسيسيل ٥٠٠",
                                                       "pack_size": 1, "public_price": 100})
        with self.db.transaction():
            batch = inventory.get_or_create_batch(self.db, self.ctx, item, "N1", past)
            inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=batch,
                                    movement_type="purchase", unit_cost=Decimal("5"))
        out = run_node(self, MEASURE_ALL, "owner", OWNER_PW, str(SHOTS), "bothnames", "en")
        self.assertEqual(out["errors"], [])
        for w in ("1366", "1024", "412"):
            m = out["widths"][w]
            self.assertIsNotNone(m["strip"], f"{w}: no strip {m}")
            self.assertIn("nearest Amoxil 500 Caps ended 10 days ago", m["strip"]["text"], w)
            text = m["strip"]["shortText"] + " " + m["strip"]["text"]
            self.assertNotRegex(text, "[\\u0600-\\u06FF]", f"{w}: Arabic left in the English strip: {text}")

    def test_a_403_on_the_strip_asks_for_nothing(self):
        """A customised role without inventory.read: no approval box, no PIN prompt, no strip. The route answers
        403 and the client treats it as "nothing to show" instead of opening the owner's approval dialog."""
        uid = people.add_user(self.db, self.ctx, username="blind2", full_name="بدون مخزون",
                              password="Blind-Pass-2026", role_code="assistant")
        people.set_exception(self.db, self.ctx, uid, "inventory.read", "deny")
        out = run_node(self, QUIET, "blind2", "Blind-Pass-2026")
        self.assertIsNone(out["strip"], out)          # hidden, not an empty bar
        self.assertEqual(out["dialog"], 0, out)       # no approval dialog was drawn
        self.assertEqual(out["approvals"], 0, out)    # and the approval flow never started (no /api/approvers)
        self.assertEqual(out["errors"], [])
