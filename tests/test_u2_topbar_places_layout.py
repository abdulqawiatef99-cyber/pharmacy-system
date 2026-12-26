"""«شريط الأزرار» في أربع مواضع: الشريط ما يغطيش تنبيه انتهاء الصلاحية ولا شريط الذكر ولا آخر شاشة البيع،
وما يعملش تمرير أفقي جوه نفسه، وما يسيبش مساحة بعد الخروج.

Owner request 10/12: the bar is a setting (top/bottom/right/left). The backend tests next door check the value is
kept and validated; this one opens the real screen in a browser and measures the four places in both screen
directions (Arabic rtl and English ltr), because the first version passed every JSON test and still covered the
near-expiry strip in «تحت» (review 10/12, P1-1/P1-2/P2-1/P2-2), and v3 shortened the strips with inset-inline, which
flipped on the English screen and put 220px of them under the side bar (review of v3, P2).
Screenshots are written next to the run for the owner.
"""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as catalog
from app.core import staff_ui
from app.inventory import service as inventory
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SHOTS = Path("/tmp/shots")


def _overlaps(a, b, touch=1):
    """Two measured boxes touch, allowing a sub-pixel edge (the same 1px slack the browser run uses)."""
    return not (a["right"] <= b["left"] + touch or a["left"] >= b["right"] - touch
                or a["bottom"] <= b["top"] + touch or a["top"] >= b["bottom"] - touch)

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, dir, pid] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  p.on('dialog', (d) => d.accept());           // the sign-out question
  const setPos = (pos) => p.evaluate(async (pos) => {
    const r = await fetch('/api/settings/ui', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ topbar: pos }) });
    return { status: r.status, body: (await r.text()).slice(0, 200) };
  }, pos);
  const settle = () => p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
  const measure = () => p.evaluate(() => {
    const box = (sel) => { const el = document.querySelector(sel); if (!el) return null;
      const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      return { top: +r.top.toFixed(1), bottom: +r.bottom.toFixed(1), left: +r.left.toFixed(1),
               right: +r.right.toFixed(1), width: +r.width.toFixed(1), height: +r.height.toFixed(1), z: cs.zIndex }; };
    const strip = document.querySelector('#alertBar');
    const bar = document.querySelector('#topbar');
    const ws = document.querySelector('.invoice-workspace');
    const cs = getComputedStyle(document.body);
    return {
      place: document.body.dataset.topbar || null,
      topbar: box('#topbar'),
      alert: strip && !strip.hidden ? box('#alertBar') : null,
      dhikr: box('#dhikrBar'),
      side: box('.pos-side'),
      ws: box('.invoice-workspace'),
      done: box('#posDone'),
      summary: box('.purchase-summary'),
      invoiceBottom: ws ? getComputedStyle(ws).getPropertyValue('--invoice-bottom').trim() : null,
      bodyPad: { top: parseFloat(cs.paddingTop) || 0, bottom: parseFloat(cs.paddingBottom) || 0,
                 left: parseFloat(cs.paddingLeft) || 0, right: parseFloat(cs.paddingRight) || 0 },
      barScroll: bar ? { scrollWidth: bar.scrollWidth, clientWidth: bar.clientWidth } : null,
      page: { scrollWidth: document.documentElement.scrollWidth,
              clientWidth: document.documentElement.clientWidth, vw: innerWidth, vh: innerHeight },
    };
  });
  const setLang = (lang) => p.evaluate(async (lang) => {
    const r = await fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ lang }) });
    return r.status;
  }, lang);
  // where a stop button inside the dhikr strip would land: the ticker patch puts one at the strip's inline start,
  // which is the left end on an English screen and the right end on an Arabic one, so both ends are measured.
  const probe = () => p.evaluate(() => {
    const strip = document.querySelector('#dhikrBar'), bar = document.querySelector('#topbar');
    if (!strip || !bar) return null;
    const touch = 1;   // a sub-pixel edge is not a covered button
    const hit = (r, t) => !(r.right <= t.left + touch || r.left >= t.right - touch
                            || r.bottom <= t.top + touch || r.top >= t.bottom - touch);
    const t = bar.getBoundingClientRect();
    const at = (edge) => { const el = document.createElement('span');
      el.style.cssText = 'position:absolute;' + edge + ':0;top:0;bottom:0;width:24px';
      strip.appendChild(el); const r = el.getBoundingClientRect(); el.remove();
      return { edge, left: +r.left.toFixed(1), right: +r.right.toFixed(1), overlap: hit(r, t) }; };
    const sr = strip.getBoundingClientRect(), probes = [at('left'), at('right')];
    const ar = document.querySelector('#alertBar');
    return { dir: document.documentElement.dir,
             padRight: getComputedStyle(strip).paddingRight, padLeft: getComputedStyle(strip).paddingLeft,
             size: getComputedStyle(document.body).getPropertyValue('--topbar-size').trim(),
             strip: { left: +sr.left.toFixed(1), right: +sr.right.toFixed(1),
                      top: +sr.top.toFixed(1), bottom: +sr.bottom.toFixed(1) },
             alert: ar && !ar.hidden ? { left: +ar.getBoundingClientRect().left.toFixed(1),
                                         right: +ar.getBoundingClientRect().right.toFixed(1) } : null,
             bar: { left: +t.left.toFixed(1), right: +t.right.toFixed(1),
                    top: +t.top.toFixed(1), bottom: +t.bottom.toFixed(1) },
             stripOverlap: hit(sr, t), probes, overlap: probes.some((x) => x.overlap) };
  });
  const out = { places: {}, ltr: {}, search: {}, searchLtr: {}, dhikrButton: {}, dhikrButtonLtr: {},
                compact: null, nodhikr: null, purchase: null, signout: null, dirs: {}, errors };
  const run = async (tag) => {
    const places = tag ? out.ltr : out.places;
    const buttons = tag ? out.dhikrButtonLtr : out.dhikrButton;
    const search = tag ? out.searchLtr : out.search;
    for (const pos of ['top', 'bottom', 'right', 'left']) {
      places[pos] = { saved: await setPos(pos) };
      await p.setViewportSize({ width: 1366, height: 768 });
      await p.goto(base + '/#/pos');
      await p.reload();                  // the place is read at boot: a hash change alone would keep the old one
      await p.waitForSelector('.pos-side');
      await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
      await p.waitForSelector('#dhikrBar', { timeout: 8000 }).catch(() => {});
      await settle();
      places[pos] = await measure();
      buttons[pos] = await probe();
      if (pos === 'right' || pos === 'left') {
        // the unified search opens its results box: it must stay inside the 220px column, not give it a sideways scroll
        await p.fill('.gs-q', 'syn');
        await p.waitForSelector('.gs-box', { timeout: 8000 }).catch(() => {});
        await settle();
        search[pos] = await p.evaluate(() => {
          const b = document.querySelector('.gs-box'), t = document.querySelector('#topbar');
          if (!b || !t) return null;
          const rb = b.getBoundingClientRect(), rt = t.getBoundingClientRect();
          return { box: { left: +rb.left.toFixed(1), right: +rb.right.toFixed(1), width: +rb.width.toFixed(1) },
                   bar: { left: +rt.left.toFixed(1), right: +rt.right.toFixed(1), width: +rt.width.toFixed(1) },
                   barScroll: { scrollWidth: t.scrollWidth, clientWidth: t.clientWidth } };
        });
      }
      await p.evaluate(() => scrollTo(0, document.body.scrollHeight));
      await settle();
      places[pos].scrolled = await measure();
      await p.screenshot({ path: dir + '/topbar-' + (tag ? tag + '-' : '') + pos + '.png' });
    }
  };
  await setLang('ar');
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForFunction(() => document.documentElement.dir === 'rtl', null, { timeout: 15000 });
  await run('');
  out.dirs.ar = await p.evaluate(() => ({ dir: document.documentElement.dir, lang: document.documentElement.lang }));
  // the English screen (dir=ltr) with the same four places: the bar stays on the side it was chosen for, so the two
  // strips have to step aside the same way. This is the case the v3 review found broken (P2): inset-inline flipped
  // with the direction and left the last 220px of both strips under the bar.
  await setLang('en');
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForFunction(() => document.documentElement.dir === 'ltr', null, { timeout: 15000 });
  await run('ltr');
  out.dirs.en = await p.evaluate(() => ({ dir: document.documentElement.dir, lang: document.documentElement.lang }));
  await setLang('ar');
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForFunction(() => document.documentElement.dir === 'rtl', null, { timeout: 15000 });
  // the compact cashier (a short window) fills the space it is given and cannot scroll: the bar is part of that
  await setPos('bottom');
  await p.setViewportSize({ width: 1024, height: 600 });
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('.pos-side');
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await settle();
  out.compact = await measure();
  await p.screenshot({ path: dir + '/topbar-bottom-compact.png' });
  // alerts with no dhikr ticker: --dhikr-h is 0, so the near-expiry strip sits straight on the bar
  await p.evaluate(async () => { await fetch('/api/settings/staff-ui', { method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
    body: JSON.stringify({ dhikr_on: false }) }); });
  await setPos('bottom');
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await settle();
  out.nodhikr = await measure();
  await p.screenshot({ path: dir + '/topbar-bottom-nodhikr.png' });
  // the purchase screen on a narrow window docks its summary to the bottom of the screen. It is position: fixed, so
  // it is placed against the screen and the body's padding never reaches it: the dock (and the «اعتماد» button in
  // it) sat under a side bar, where a button cannot be pressed (700x900, «يمين»: the button at 452..679 while the
  // bar starts at 480 — review of v4, P1). Every place, in both screen directions.
  const dock = () => p.evaluate(() => {
    const R = (el) => { const r = el.getBoundingClientRect();
      return { left: +r.left.toFixed(1), right: +r.right.toFixed(1), top: +r.top.toFixed(1),
               bottom: +r.bottom.toFixed(1) }; };
    const bar = document.querySelector('#topbar'), sum = document.querySelector('.purchase-summary');
    const toast = document.querySelector('#toast');
    if (toast) { toast.hidden = false; toast.textContent = 'toast'; }   // the transient message, shown to measure it
    const res = { dir: document.documentElement.dir, place: document.body.dataset.topbar || null,
                  bar: bar ? R(bar) : null, summary: sum ? R(sum) : null,
                  buttons: [...document.querySelectorAll('.purchase-summary .btn')].map((b) => ({ text: b.textContent.trim().slice(0, 30), ...R(b) })),
                  fields: [...document.querySelectorAll('.purchase-fields input, .purchase-fields select, #qa input, #qa select')].map(R),
                  toast: toast ? R(toast) : null, vw: innerWidth, vh: innerHeight };
    if (toast) { toast.hidden = true; toast.textContent = ''; }
    return res;
  });
  out.docks = {};
  for (const lang of ['ar', 'en']) {
    if (lang === 'en') {
      await setLang('en');
      await p.goto(base + '/#/pos');
      await p.reload();
      await p.waitForFunction(() => document.documentElement.dir === 'ltr', null, { timeout: 15000 });
    }
    for (const pos of ['right', 'left', 'top', 'bottom']) {
      if (lang === 'en' && pos !== 'right' && pos !== 'left') continue;   // English is the extra case; the two sides
      await setPos(pos);
      await p.setViewportSize({ width: 700, height: 900 });
      await p.goto(base + '/#/purchases/' + pid);
      await p.reload();
      await p.waitForSelector('.purchase-workspace');
      await settle();
      await p.evaluate(() => scrollTo(0, 0));            // at this width an invoice by hand opens at the box of its items, its first boxes gone up under the bar
      out.docks[lang + ':' + pos] = await dock();
      await p.screenshot({ path: dir + '/topbar-purchase-700-' + lang + '-' + pos + '.png' });
    }
  }
  await setLang('ar');
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForFunction(() => document.documentElement.dir === 'rtl', null, { timeout: 15000 });
  // signing out leaves the login box with no bar: no place on the body and no room reserved for it
  await setPos('right');
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('.pos-side');
  await settle();
  await p.click('#logout');
  await p.waitForSelector('#loginForm', { timeout: 8000 }).catch(() => {});
  await settle();
  out.signout = await p.evaluate(() => { const cs = getComputedStyle(document.body);
    return { place: document.body.dataset.topbar || null,
             size: document.body.style.getPropertyValue('--topbar-size') || null,
             pad: { left: parseFloat(cs.paddingLeft) || 0, right: parseFloat(cs.paddingRight) || 0 } }; });
  await p.screenshot({ path: dir + '/topbar-signed-out.png' });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTopbarPlacesLayout(APICase):
    def setUp(self):
        super().setUp()
        far = (date.today() + timedelta(days=730)).isoformat()
        soon = (date.today() + timedelta(days=45)).isoformat()
        for i in range(3):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Synthetic Item {i:02}",
                                                           "pack_size": 2, "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
                near = inventory.get_or_create_batch(self.db, self.ctx, item, "B2", soon)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=near,
                                        movement_type="purchase", unit_cost=Decimal("5"))
        from app.purchasing.service import Purchasing
        from tests.helpers import OWNER_PW as _PW   # noqa: F401  (the same owner the browser signs in as)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        self.purchase_id = purchase.create_manual(self.ctx, supplier_id=supplier)
        purchase.update_header(self.ctx, self.purchase_id, {"invoice_no": "STRIP-1"}, None)
        staff_ui.save(self.db, self.ctx, {"dhikr_on": True})     # both bottom strips on for the whole run
        SHOTS.mkdir(parents=True, exist_ok=True)

    def test_the_four_places(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(SHOTS), self.purchase_id)
        self.assertEqual(out["errors"], [])
        self._places(out, out["places"], out["dhikrButton"], out["search"], "")
        # the same four places on an English screen (dir=ltr): the bar keeps the side it was chosen for, and both
        # strips have to step aside from that same side (v3 review, P2: inset-inline flipped with the direction, so
        # «يمين» left the last 220px of both strips under the bar and the ticker's button inside it)
        self.assertEqual(out["dirs"]["en"]["dir"], "ltr", out["dirs"])
        self.assertEqual(out["dirs"]["ar"]["dir"], "rtl", out["dirs"])
        self._places(out, out["ltr"], out["dhikrButtonLtr"], out["searchLtr"], "ltr")

        # the compact cashier, as a sanity check (it passes before the fix as well: the same 48.5px of slack);
        # the guard for the --invoice-bottom fix is the 700px purchase dock below
        c = out["compact"]
        self.assertEqual(c["place"], "bottom")
        self.assertLessEqual(c["ws"]["bottom"], c["topbar"]["top"] + 1,
                             f"compact: the sale screen ends under the bar ({c['ws']} vs {c['topbar']})")
        if c["done"]:
            self.assertLessEqual(c["done"]["bottom"], c["topbar"]["top"] + 1,
                                 f"compact: «إتمام البيع» is under the bar ({c['done']} vs {c['topbar']})")
        self.assertLessEqual(c["alert"]["bottom"], c["topbar"]["top"] + 1,
                             f"compact: the expiry strip is under the bar ({c['alert']} vs {c['topbar']})")
        self.assertLessEqual(c["side"]["bottom"], c["page"]["vh"] + 1, f"compact: {c['side']}")
        # alerts with the ticker off (P3-1): the strip sits on the bar, so the bar has to move it up
        n = out["nodhikr"]
        self.assertEqual(n["place"], "bottom")
        self.assertIsNone(n["dhikr"], f"nodhikr: the ticker is still on screen {n['dhikr']}")
        self.assertIsNotNone(n["alert"], "nodhikr: no expiry strip")
        self.assertLessEqual(n["alert"]["bottom"], n["topbar"]["top"] + 1,
                             f"nodhikr: the expiry strip is under the bar ({n['alert']} vs {n['topbar']})")
        self.assertGreaterEqual(n["bodyPad"]["bottom"], n["topbar"]["height"] + n["alert"]["height"] - 2,
                                f"nodhikr: the page does not reserve the bar and the strip {n['bodyPad']}")
        # the narrow purchase screen: the docked summary, its buttons and the fields, in every place and direction
        self._docks(out["docks"])
        # P2-2: after signing out there is no place and no room reserved
        self.assertIsNone(out["signout"]["place"], out["signout"])
        self.assertLessEqual(out["signout"]["pad"]["right"], 1, out["signout"])
        self.assertLessEqual(out["signout"]["pad"]["left"], 1, out["signout"])
        for name in ("topbar-top", "topbar-bottom", "topbar-right", "topbar-left",
                     "topbar-ltr-top", "topbar-ltr-bottom", "topbar-ltr-right", "topbar-ltr-left",
                     "topbar-bottom-compact", "topbar-bottom-nodhikr", "topbar-signed-out",
                     "topbar-purchase-700-ar-right", "topbar-purchase-700-ar-left",
                     "topbar-purchase-700-ar-top", "topbar-purchase-700-ar-bottom",
                     "topbar-purchase-700-en-right", "topbar-purchase-700-en-left"):
            self.assertTrue((SHOTS / f"{name}.png").exists(), name)

    def _places(self, out, places, buttons, search, tag):
        pre = f"{tag} " if tag else ""
        for pos in ("top", "bottom", "right", "left"):
            m = places[pos]
            self.assertEqual(m["place"], pos, f"{pre}{pos}: the screen did not take the place")
            self.assertIsNotNone(m["topbar"], pre + pos)
            self.assertIsNotNone(m["alert"], f"{pre}{pos}: no near-expiry strip on screen")
            self.assertIsNotNone(m["dhikr"], f"{pre}{pos}: no dhikr strip on screen")
            self.assertLessEqual(m["page"]["scrollWidth"], m["page"]["clientWidth"] + 1,
                                 f"{pre}{pos}: the page scrolls sideways")
            self.assertLessEqual(m["side"]["bottom"], m["page"]["vh"] + 1,
                                 f"{pre}{pos}: the payment panel ends below the screen")
            if pos == "bottom":
                # P1-1: the two strips that live at the bottom move up above the bar instead of under it
                self.assertLessEqual(m["alert"]["bottom"], m["topbar"]["top"] + 1,
                                     f"{pre}bottom: the expiry strip is under the bar ({m['alert']} vs {m['topbar']})")
                self.assertLessEqual(m["dhikr"]["bottom"], m["topbar"]["top"] + 1,
                                     f"{pre}bottom: the dhikr strip is under the bar ({m['dhikr']} vs {m['topbar']})")
                # NOT a guard: the sale screen's own panel ends 48.5px above the bar before the fix too, because
                # --invoice-header already subtracts the bar's height from the top. The guard for the
                # --invoice-bottom fix is the 700px purchase dock further down.
                self.assertGreaterEqual(m["bodyPad"]["bottom"],
                                        m["topbar"]["height"] + m["alert"]["height"] - 2,
                                        f"{pre}bottom: the page does not reserve the bar and the strip {m['bodyPad']}")
            # neither strip ever runs under the bar, whichever side it stands on and whichever way the screen reads
            for name in ("alert", "dhikr"):
                if m[name]:
                    self.assertFalse(_overlaps(m[name], m["topbar"]),
                                     f"{pre}{pos}: the {name} strip runs under the bar "
                                     f"({m[name]} vs {m['topbar']})")
            # إتمام البيع: the bar never sits on it and it keeps its full height in every place, at the top of the
            # screen and at its end (measured before this rule: in «يمين» و«شمال» it ran to y=801.9 on a 768px
            # window, under the screen and under both strips)
            for where, m2 in (("at the top", m), ("at the end", m["scrolled"])):
                self.assertIsNotNone(m2["done"], f"{pre}{pos} {where}: no إتمام البيع button")
                self.assertGreaterEqual(m2["done"]["top"], 0, f"{pre}{pos} {where}: the button starts above the screen")
                self.assertLessEqual(m2["done"]["bottom"], m2["page"]["vh"] + 1,
                                     f"{pre}{pos} {where}: the button runs past the bottom of the screen {m2['done']}")
                # the near-expiry strip is on the bottom edge, so the button has to end above it; the dhikr strip
                # stands on the top edge (owner, note of 20/12), so the button has to start below that one
                if m2["alert"]:
                    self.assertLessEqual(m2["done"]["bottom"], m2["alert"]["top"] + 1,
                                         f"{pre}{pos} {where}: إتمام البيع is under the expiry strip "
                                         f"({m2['done']} vs {m2['alert']})")
                if m2["dhikr"]:
                    self.assertGreaterEqual(m2["done"]["top"], m2["dhikr"]["bottom"] - 1,
                                            f"{pre}{pos} {where}: إتمام البيع reaches into the dhikr strip "
                                            f"({m2['done']} vs {m2['dhikr']})")
                self.assertAlmostEqual(m2["done"]["height"], places["top"]["done"]["height"], delta=1,
                                       msg=f"{pre}{pos} {where}: the button lost part of its press area "
                                           f"({m2['done']} vs {places['top']['done']})")
            # the strip itself, and a stop button at either of its ends, stay out of the bar's way (P3-1 of the v3
            # review: one probe at inset-inline-start measured the right end on both sides and never the far one)
            b = buttons[pos]
            self.assertIsNotNone(b, f"{pre}{pos}: no dhikr strip to put a button in")
            self.assertEqual(b["dir"], "ltr" if tag else "rtl", f"{pre}{pos}: the screen direction is {b['dir']}")
            self.assertFalse(b["stripOverlap"], f"{pre}{pos}: the dhikr strip runs under the bar {b}")
            for pr in b["probes"]:
                self.assertFalse(pr["overlap"],
                                 f"{pre}{pos}: a button at the dhikr strip's {pr['edge']} end would be under the "
                                 f"bar {b}")
            if pos in ("right", "left"):
                # P2-1: nothing inside the column is wider than the column
                self.assertLessEqual(m["barScroll"]["scrollWidth"], m["barScroll"]["clientWidth"] + 1,
                                     f"{pre}{pos}: the bar scrolls sideways inside itself {m['barScroll']}")
                pad = m["bodyPad"]["right"] if pos == "right" else m["bodyPad"]["left"]
                self.assertGreaterEqual(pad, m["topbar"]["width"] - 1,
                                        f"{pre}{pos}: the page does not give the bar its width {m['bodyPad']}")
        for pos in ("right", "left"):
            s = search[pos]
            self.assertIsNotNone(s, f"{pre}{pos}: the search box never opened")
            self.assertLessEqual(s["box"]["width"], s["bar"]["width"] + 1,
                                 f"{pre}{pos}: the search box is wider than the bar {s}")
            self.assertLessEqual(s["barScroll"]["scrollWidth"], s["barScroll"]["clientWidth"] + 1,
                                 f"{pre}{pos}: the search box gave the bar a sideways scroll {s}")

    def _docks(self, docks):
        # 700x900, the purchase screen docked to the bottom of the screen. The dock is position: fixed, so the page's
        # own padding never reaches it and a side bar sat on top of it: in «يمين» the invoice's «اعتماد» button was at
        # 452..679 while the bar starts at 480, so it could not be pressed (review of v4, P1).
        for key in ("ar:right", "ar:left", "ar:top", "ar:bottom", "en:right", "en:left"):
            d = docks[key]
            pos = key.split(":")[1]
            self.assertEqual(d["place"], pos, f"{key}: the screen did not take the place")
            self.assertEqual(d["dir"], "ltr" if key.startswith("en") else "rtl", f"{key}: direction {d['dir']}")
            self.assertIsNotNone(d["summary"], f"{key}: the purchase summary is not docked")
            self.assertFalse(_overlaps(d["summary"], d["bar"]),
                             f"{key}: the docked purchase summary runs under the bar "
                             f"({d['summary']} vs {d['bar']})")
            self.assertTrue(d["buttons"], f"{key}: the dock has no buttons")
            for b in d["buttons"]:
                self.assertFalse(_overlaps(b, d["bar"]),
                                 f"{key}: «{b['text']}» runs under the bar ({b} vs {d['bar']})")
            self.assertTrue(d["fields"], f"{key}: no invoice fields on screen")
            for f in d["fields"]:
                self.assertFalse(_overlaps(f, d["bar"]),
                                 f"{key}: an invoice field runs under the bar ({f} vs {d['bar']})")
            if d["toast"]:
                self.assertFalse(_overlaps(d["toast"], d["bar"]),
                                 f"{key}: the toast runs under the bar ({d['toast']} vs {d['bar']})")
            if pos == "bottom":
                # P1-2: on the bottom bar the dock stays above it
                self.assertLessEqual(d["summary"]["bottom"], d["bar"]["top"] + 1,
                                     f"{key}: the purchase summary is under the bar ({d['summary']} vs {d['bar']})")
