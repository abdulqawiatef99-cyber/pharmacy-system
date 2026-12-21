"""Owner request 10/12, 1:48 AM: the dhikr strip is there, but its display has to change — each dhikr comes down
from the top of the strip, disappears, and the next one follows; a calm motion that never pulls the eye during a
sale; and a button stops it.

Measured on the real sales screen (Playwright + Chromium), not on the JSON:
- a line slides down from above the strip's top edge while the previous one leaves downwards, then one line is
  left and it is the next dhikr;
- the strip's own box and `--dhikr-h` never change while a line moves, the page does not scroll or grow, and the
  screen's own buttons do not move by a pixel (no reflow);
- the dhikr strip stands on the top edge of the screen (owner, note of 20/12) and the expiry strip keeps the bottom
  edge, so the two never meet, and the stop button stays inside the dhikr strip's box;
- a real click on the button leaves the strip still (no running animation) and the next dhikr does not come for a
  full cycle, and it is still still after a reload — the press is remembered, not just this page;
- pressing again brings the motion back at once;
- `prefers-reduced-motion: reduce` starts with no motion at all, and an explicit press still works.
The second test puts «شريط الأزرار» in each of its four places (top/bottom/right/left, the patch this one is stacked
on) and measures the same strip there: still on the top edge of the screen in every place, never under the bar,
still clear of a side bar, and the button still stops and restarts the motion.
Screenshots are written next to the run for the owner."""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as catalog
from app.core import staff_ui
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SHOTS = Path("/tmp/shots")


def _overlaps(a, b, touch=1):
    """Two measured boxes touch, allowing a sub-pixel edge."""
    return not (a["right"] <= b["left"] + touch or a["left"] >= b["right"] - touch
                or a["bottom"] <= b["top"] + touch or a["top"] >= b["bottom"] - touch)

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, dir] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  const measure = () => p.evaluate(() => {
    const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, h: r.height, w: r.width }; };
    const bar = document.querySelector('#dhikrBar');
    const alert = document.querySelector('#alertBar');
    const stop = document.querySelector('#dhikrBar .dhikr-stop');
    const ty = (el) => { const t = getComputedStyle(el).transform;
      if (!t || t === 'none') return 0; return Math.round(new DOMMatrixReadOnly(t).m42); };
    const lines = [...document.querySelectorAll('#dhikrBar .dhikr-line')];
    return {
      dhikrVar: getComputedStyle(document.body).getPropertyValue('--dhikr-h').trim(),
      bodyPad: Math.round((parseFloat(getComputedStyle(document.body).paddingBottom) || 0) * 100) / 100,
      bar: box(bar),
      alert: alert && !alert.hidden && alert.getBoundingClientRect().height > 0 ? box(alert) : null,
      done: box(document.querySelector('#posDone')),
      stop: box(stop),
      stopText: stop ? stop.textContent.trim() : null,
      stopLabel: stop ? stop.getAttribute('aria-label') : null,
      lines: lines.map((el) => ({ text: el.textContent.trim(), ty: ty(el), anims: el.getAnimations().length,
                                  box: box(el), sw: el.scrollWidth, cw: el.clientWidth })),
      anims: bar ? bar.getAnimations({ subtree: true }).length : -1,
      scrollH: document.documentElement.scrollHeight,
      scrollW: document.documentElement.scrollWidth,
      scrollY: Math.round(scrollY),
      vw: innerWidth, vh: innerHeight,
    };
  });
  const shot = (name) => p.screenshot({ path: dir + '/' + name + '.png' });
  const out = { errors };
  await p.setViewportSize({ width: 1024, height: 768 });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('table.cart tbody tr');
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
  out.before = await measure();
  await shot('dhikr-before-1024');
  // the same strip on a wide screen and on a phone: the text and the button never sit on top of each other
  out.widths = {};
  for (const [w, h] of [[1366, 768], [412, 800]]) {
    await p.setViewportSize({ width: w, height: h });
    await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
    out.widths[w] = await measure();
    await shot('dhikr-' + w);
  }
  await p.setViewportSize({ width: 1024, height: 768 });
  await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));

  // the next dhikr comes down: for a moment the old line and the new one are both in the strip
  await p.waitForFunction(() => document.querySelectorAll('#dhikrBar .dhikr-line').length === 2, null,
                          { timeout: 25000 });
  out.during = await measure();
  await shot('dhikr-slide-1024');
  await p.waitForTimeout(150);
  out.during2 = await measure();
  await p.waitForTimeout(1000);
  out.after = await measure();
  await shot('dhikr-after-1024');

  // a real click on the stop button: the strip goes still and stays still
  await p.click('#dhikrBar .dhikr-stop');
  await p.waitForTimeout(400);
  out.stopped = await measure();
  out.stored = await p.evaluate(() => localStorage.getItem('dhikrMotion'));
  await shot('dhikr-stopped-1024');
  await p.waitForTimeout(21500);                 // a whole cycle: the next dhikr would have come by now
  out.stillAfter = await measure();

  // a reload keeps it still: the press was remembered, not just this page
  await p.reload();
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForTimeout(1500);
  out.afterReload = await measure();

  // pressing again brings the motion back at once
  await p.click('#dhikrBar .dhikr-stop');
  await p.waitForTimeout(250);
  out.resumed = await measure();
  out.storedOn = await p.evaluate(() => localStorage.getItem('dhikrMotion'));

  // the system setting alone: reduced motion means no motion at all
  await p.emulateMedia({ reducedMotion: 'reduce' });
  await p.evaluate(() => localStorage.removeItem('dhikrMotion'));
  await p.reload();
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForTimeout(1500);
  out.reduced = await measure();
  await shot('dhikr-reduced-1024');
  // and the person's own press still wins over the system setting
  await p.click('#dhikrBar .dhikr-stop');
  await p.waitForTimeout(250);
  out.reducedPressed = await measure();
  await p.emulateMedia({ reducedMotion: 'no-preference' });
  await p.evaluate(() => localStorage.removeItem('dhikrMotion'));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


PLACES_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, dir] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = [];
  p.on('pageerror', (e) => errors.push(String(e)));
  const setPlace = (place) => p.evaluate(async (place) => {
    const r = await fetch('/api/settings/ui', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ topbar: place }) });
    return r.status;
  }, place);
  // the screen's own language: English is dir=ltr, and the strip must not slide under a side bar there either
  const setLang = (lang) => p.evaluate(async (lang) => {
    const r = await fetch('/api/me/prefs', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ lang }) });
    return r.status;
  }, lang);
  const measure = () => p.evaluate(() => {
    const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
      return { top: +r.top.toFixed(1), bottom: +r.bottom.toFixed(1), left: +r.left.toFixed(1),
               right: +r.right.toFixed(1), height: +r.height.toFixed(1) }; };
    const bar = document.querySelector('#dhikrBar');
    const alert = document.querySelector('#alertBar');
    const top = document.querySelector('#topbar');
    const stop = document.querySelector('#dhikrBar .dhikr-stop');
    const ty = (el) => { const t = getComputedStyle(el).transform;
      if (!t || t === 'none') return 0; return Math.round(new DOMMatrixReadOnly(t).m42); };
    const lines = [...document.querySelectorAll('#dhikrBar .dhikr-line')];
    return {
      place: document.body.dataset.topbar || null,
      dir: document.documentElement.dir || getComputedStyle(document.documentElement).direction,
      lang: document.documentElement.lang,
      bar: box(bar), topbar: box(top),
      alert: alert && !alert.hidden && alert.getBoundingClientRect().height > 0 ? box(alert) : null,
      stop: box(stop), done: box(document.querySelector('#posDone')),
      lines: lines.map((el) => ({ text: el.textContent.trim(), ty: ty(el), box: box(el) })),
      anims: bar ? bar.getAnimations({ subtree: true }).length : -1,
      vw: innerWidth, vh: innerHeight,
      scrollW: document.documentElement.scrollWidth, scrollY: Math.round(scrollY),
      dhikrVar: getComputedStyle(document.body).getPropertyValue('--dhikr-h').trim(),
    };
  });
  const settle = () => p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
  const out = { places: {}, errors };
  await p.setViewportSize({ width: 1366, height: 768 });
  for (const lang of ['ar', 'en']) {                 // ar = dir=rtl, en = dir=ltr: the bar's side is physical
    out.places[lang] = { saved: await setLang(lang) };
    for (const place of ['top', 'bottom', 'right', 'left']) {
      const key = lang + '-' + place;
      out.places[lang][place] = { saved: await setPlace(place) };
      await p.goto(base + '/#/pos');
      await p.reload();                  // the place and the language are read at boot
      await p.waitForSelector('table.cart tbody tr');
      await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
      await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
      for (let i = 0; i < 60; i++) {      // the screen switches language before it draws
        if (await p.evaluate((lang) => document.documentElement.lang === lang, lang)) break;
        await p.waitForTimeout(100);
      }
      await settle();
      const rest = await measure();
      // the button still stops it and starts it again here: the press that brings it back paints at once.
      // A press that cannot land (something of the page on top of it) is recorded, not thrown: the test says
      // which place and which rectangle, not "a click timed out".
      let press = 'ok';
      try { await p.click('#dhikrBar .dhikr-stop', { timeout: 4000 }); }
      catch (e) { press = (String(e).split('\n').find((l) => l.includes('intercepts')) || 'the click timed out').trim(); }
      await p.waitForTimeout(300);
      const stopped = await measure();
      if (press === 'ok') {
        try { await p.click('#dhikrBar .dhikr-stop', { timeout: 4000 }); }
        catch (e) { press += ' / the press back did not land'; }
      }
      await p.waitForTimeout(150);
      const moving = await measure();
      await p.evaluate(() => localStorage.removeItem('dhikrMotion'));
      out.places[lang][place] = { ...out.places[lang][place], rest, press, stopped, moving };
      await p.screenshot({ path: dir + '/dhikr-place-' + key + '.png' });
    }
  }
  await setLang('ar');
  await setPlace('top');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestDhikrMotion(APICase):
    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        sale_id = sale.create(self.ctx)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        purchase_id = purchase.create_manual(self.ctx, supplier_id=supplier)
        far = (date.today() + timedelta(days=730)).isoformat()
        soon = (date.today() + timedelta(days=45)).isoformat()
        for i in range(4):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Motion Item {i:02}", "pack_size": 2,
                                                           "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
                if i < 2:                       # two lots inside the owner's window: the expiry strip is on too
                    near = inventory.get_or_create_batch(self.db, self.ctx, item, "B2", soon)
                    inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=near,
                                            movement_type="purchase", unit_cost=Decimal("5"))
            sale.add_line(self.ctx, sale_id, item, packs=1)
        staff_ui.save(self.db, self.ctx, {"dhikr_on": True})       # the owner turned the strip on for everyone
        SHOTS.mkdir(parents=True, exist_ok=True)

    def run_screen(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(SHOTS))
        self.assertEqual(out["errors"], [])
        return out

    def assert_reserve_is_the_strip(self, name, m):
        """--dhikr-h is the strip's own measured height, the way --alertbar-h is read from its bar (review of v1):
        the page gives the strip exactly the room it takes, so the header stands on its edge and no slit is left for
        the page's content to show through once the page is scrolled."""
        self.assertRegex(m["dhikrVar"], r"^\d+(\.\d+)?px$", f"{name}: --dhikr-h is not a measured height {m}")
        h = m["bar"].get("height", m["bar"].get("h"))     # the two scripts name the box height differently
        self.assertLessEqual(abs(float(m["dhikrVar"][:-2]) - h), 1,
                             f"{name}: --dhikr-h is not the strip's height {m['dhikrVar']} vs {h}")

    def assert_strip_still_in_the_layout(self, name, m):
        """The strip keeps its own box and the page keeps its height: nothing reflows, nothing scrolls."""
        self.assert_reserve_is_the_strip(name, m)
        self.assertIsNotNone(m["bar"], f"{name}: no dhikr strip")
        self.assertLessEqual(m["bar"]["top"], 1, f"{name}: the strip is not on the top edge {m['bar']}")
        self.assertLessEqual(m["bar"]["bottom"], m["vh"] + 1, f"{name}: the strip left the screen")
        self.assertLessEqual(m["scrollY"], 0, f"{name}: the strip scrolled the page")
        self.assertLessEqual(m["scrollW"], m["vw"] + 1, f"{name}: the strip made the page scroll sideways")

    def assert_button_apart(self, name, m, resting=True):
        """The stop button sits inside the strip and the dhikr text never runs under it. A line that is sliding may
        hang over the strip's own edge: the strip clips it (overflow: hidden), which is the whole trick."""
        self.assert_strip_still_in_the_layout(name, m)
        self.assertGreaterEqual(m["stop"]["top"], m["bar"]["top"] - 1, f"{name}: the button is outside the strip")
        self.assertLessEqual(m["stop"]["bottom"], m["bar"]["bottom"] + 1, f"{name}: the button is outside the strip")
        self.assertLessEqual(m["stop"]["right"], m["bar"]["right"] + 1, f"{name}: the button is outside the strip")
        self.assertGreaterEqual(m["stop"]["left"], m["bar"]["left"] - 1, f"{name}: the button is outside the strip")
        for line in m["lines"]:
            b = line["box"]
            if resting:
                self.assertGreaterEqual(b["top"], m["bar"]["top"] - 1, f"{name}: the line is outside the strip {line}")
                self.assertLessEqual(b["bottom"], m["bar"]["bottom"] + 1, f"{name}: the line is outside the strip {line}")
            overlaps = not (b["right"] <= m["stop"]["left"] + 1 or b["left"] >= m["stop"]["right"] - 1)
            self.assertFalse(overlaps, f"{name}: the dhikr runs under the button {b} vs {m['stop']}")

    def test_the_dhikr_comes_down_and_the_button_stops_it(self):
        out = self.run_screen()
        before, during, during2, after = out["before"], out["during"], out["during2"], out["after"]

        # one calm line at rest, the first dhikr of the owner's list, and a button next to it
        self.assertEqual([l["text"] for l in before["lines"]], ["سبحان الله"], before["lines"])
        self.assertIsNotNone(before["stop"], before)
        self.assertEqual(before["stopLabel"], "إيقاف حركة الذكر", before)

        # the next dhikr comes down from above the strip while the old one leaves downwards
        self.assertEqual(len(during2["lines"]), 2, during2["lines"])
        old, new = during2["lines"]
        self.assertEqual(new["text"], "الحمد لله", during2["lines"])
        self.assertLess(new["ty"], 0, f"the new line does not start above the strip: {during2['lines']}")
        self.assertGreaterEqual(old["ty"], 0, f"the old line does not leave downwards: {during2['lines']}")
        self.assertEqual(len(after["lines"]), 1, after["lines"])
        self.assertEqual(after["lines"][0]["text"], "الحمد لله", after["lines"])
        self.assertEqual(after["anims"], 0, after)

        # the strip's box and the screen behind it do not move by a pixel, before, during or after the slide
        for name, m in (("before", before), ("during", during), ("during2", during2), ("after", after)):
            self.assert_strip_still_in_the_layout(name, m)
            self.assertEqual(m["bar"], before["bar"], f"{name}: the strip's box moved {m['bar']} vs {before['bar']}")
            self.assertEqual(m["scrollH"], before["scrollH"], f"{name}: the page grew")
            self.assertEqual(m["bodyPad"], before["bodyPad"], f"{name}: the page's reserve changed")
            self.assertEqual(m["done"], before["done"], f"{name}: a button on the screen moved")

        # a wide screen and a phone: the same strip, the button inside it, the text clear of the button
        for w in ("1366", "412"):
            self.assert_button_apart(f"width {w}", out["widths"][w])
        # the button grew (owner 10/12, 2:35 AM) and the dhikr still fits on a phone: nothing is cut off
        for w in ("1366", "412"):
            for line in out["widths"][w]["lines"]:
                self.assertLessEqual(line["sw"], line["cw"] + 1,
                                     f"width {w}: the dhikr is cut off by the wider button {line}")

        # the expiry strip keeps the bottom edge and the dhikr strip the top one, so the two never meet; the button
        # stays inside the dhikr strip's own box
        self.assertIsNotNone(before["alert"], before)          # the expiry strip is really on screen
        for name, m in (("before", before), ("during2", during2), ("after", after)):
            self.assertFalse(_overlaps(m["alert"], m["bar"]), f"{name}: the strips overlap {m}")
            self.assertGreaterEqual(m["alert"]["bottom"], m["vh"] - 40, f"{name}: the expiry strip left the bottom {m}")
            self.assert_button_apart(name, m, resting=name != "during2")

        # a real click stops it: no animation left, and the next dhikr does not come for a whole cycle
        stopped, still = out["stopped"], out["stillAfter"]
        self.assertEqual(stopped["anims"], 0, stopped)
        self.assertEqual(len(stopped["lines"]), 1, stopped["lines"])
        self.assertEqual(stopped["stopLabel"], "تشغيل حركة الذكر", stopped)
        self.assertEqual(out["stored"], "off", out)
        self.assertEqual(still["lines"], stopped["lines"], f"the strip moved while stopped: {still['lines']}")
        self.assertEqual(still["anims"], 0, still)

        # remembered: after a reload it is still still, and the button offers the motion back
        reloaded = out["afterReload"]
        self.assertEqual(len(reloaded["lines"]), 1, reloaded["lines"])
        self.assertEqual(reloaded["anims"], 0, reloaded)
        self.assertEqual(reloaded["stopLabel"], "تشغيل حركة الذكر", reloaded)

        # and pressing again brings the motion back at once
        resumed = out["resumed"]
        self.assertEqual(len(resumed["lines"]), 2, resumed["lines"])
        self.assertGreater(resumed["anims"], 0, resumed)
        self.assertEqual(out["storedOn"], "on", out)
        self.assertEqual(resumed["stopLabel"], "إيقاف حركة الذكر", resumed)

        # prefers-reduced-motion: reduce starts with no motion at all, and an explicit press still works
        reduced = out["reduced"]
        self.assertEqual(len(reduced["lines"]), 1, reduced["lines"])
        self.assertEqual(reduced["anims"], 0, reduced)
        self.assertEqual(reduced["stopLabel"], "تشغيل حركة الذكر", reduced)
        pressed = out["reducedPressed"]
        self.assertEqual(len(pressed["lines"]), 2, pressed["lines"])
        self.assertGreater(pressed["anims"], 0, pressed)

        for name in ("dhikr-before-1024", "dhikr-slide-1024", "dhikr-after-1024", "dhikr-stopped-1024",
                     "dhikr-reduced-1024", "dhikr-1366", "dhikr-412"):
            self.assertTrue((SHOTS / f"{name}.png").exists(), name)

    def test_the_motion_works_in_every_place_of_the_bar(self):
        """The bar this patch is stacked on moves «شريط الأزرار» to any of four places; the strip and its motion
        have to keep working in all of them — in the Arabic screen (dir=rtl) and in the English one (dir=ltr),
        where the page's direction flips the strip's insets while the bar's place stays physical."""
        out = run_node(self, PLACES_SCRIPT, "owner", OWNER_PW, str(SHOTS))
        self.assertEqual(out["errors"], [])
        for lang, direction in (("ar", "rtl"), ("en", "ltr")):
            self.assertEqual(out["places"][lang]["saved"], 200, f"{lang}: the language was not saved")
            for place in ("top", "bottom", "right", "left"):
                self._check_place(out["places"][lang][place], f"{lang}/{place}", place, lang, direction)
        for lang in ("ar", "en"):
            for place in ("top", "bottom", "right", "left"):
                self.assertTrue((SHOTS / f"dhikr-place-{lang}-{place}.png").exists(), f"{lang}-{place}")

    def _check_place(self, m, name, place, lang, direction):
        self.assertEqual(m["saved"], 200, f"{name}: the place was not saved {m}")
        rest = m["rest"]
        self.assertEqual(rest["place"], place, rest)
        self.assertEqual(rest["lang"], lang, f"{name}: the screen is not in {lang} {rest}")
        self.assertEqual(rest["dir"], direction, f"{name}: the page is not {direction} {rest}")
        self.assert_reserve_is_the_strip(name, rest)
        self.assertIsNotNone(rest["bar"], f"{name}: no dhikr strip {rest}")
        self.assertLessEqual(rest["bar"]["top"], 1, f"{name}: the strip is not on the top edge {rest}")
        self.assertLessEqual(rest["bar"]["bottom"], rest["vh"] + 1, f"{name}: the strip left the screen {rest}")
        self.assertLessEqual(rest["scrollW"], rest["vw"] + 1, f"{name}: the strip made the page scroll {rest}")
        # the dhikr strip keeps the top edge and the expiry strip the bottom one in every place
        self.assertIsNotNone(rest["alert"], f"{name}: no expiry strip to check against {rest}")
        self.assertFalse(_overlaps(rest["alert"], rest["bar"]), f"{name}: the strips overlap {rest}")
        self.assertGreaterEqual(rest["alert"]["bottom"], rest["vh"] - rest["topbar"]["height"] - 2,
                                f"{name}: the expiry strip left the bottom of the screen {rest}")
        # the button is inside the strip, and the dhikr text is not under it
        self.assertGreaterEqual(rest["stop"]["top"], rest["bar"]["top"] - 1, f"{name}: the button is outside {rest}")
        self.assertLessEqual(rest["stop"]["bottom"], rest["bar"]["bottom"] + 1, f"{name}: the button is outside {rest}")
        line = rest["lines"][0]["box"]
        self.assertFalse(not (line["right"] <= rest["stop"]["left"] + 1 or line["left"] >= rest["stop"]["right"] - 1),
                         f"{name}: the dhikr runs under the button {line} vs {rest['stop']}")
        # the screen's own finish button stays above the bottom strip and below the top one, so nothing of the page
        # covers the button and the button covers neither strip
        self.assertLessEqual(rest["done"]["bottom"], rest["alert"]["top"] + 1,
                             f"{name}: «إتمام البيع» reaches into the expiry strip {rest}")
        self.assertGreaterEqual(rest["done"]["top"], rest["bar"]["bottom"] - 1,
                                f"{name}: «إتمام البيع» reaches into the dhikr strip {rest}")
        # the bar is never on the dhikr strip, whichever edge of the screen it stands on
        self.assertFalse(_overlaps(rest["bar"], rest["topbar"]),
                         f"{name}: the dhikr strip runs under the button bar {rest}")
        # a bar on a side takes one end of the strip: the writing and the button stay clear of it
        if place in ("right", "left"):
            for part in (line, rest["stop"]):
                overlaps = not (part["right"] <= rest["topbar"]["left"] + 1
                                or part["left"] >= rest["topbar"]["right"] - 1)
                self.assertFalse(overlaps, f"{name}: part of the strip is under the side bar {part} {rest['topbar']}")
        # the press lands, and the button still stops it and still starts it again
        self.assertEqual(m["press"], "ok", f"{name}: the stop button cannot be pressed {rest}")
        self.assertEqual(len(m["stopped"]["lines"]), 1, f"{name}: {m['stopped']['lines']}")
        self.assertEqual(m["stopped"]["anims"], 0, f"{name}: {m['stopped']}")
        self.assertEqual(len(m["moving"]["lines"]), 2, f"{name}: {m['moving']['lines']}")
        self.assertGreater(m["moving"]["anims"], 0, f"{name}: {m['moving']}")
        self.assertLess(m["moving"]["lines"][1]["ty"], 0, f"{name}: the new line does not come from above {m['moving']}")

if __name__ == "__main__":
    import unittest
    unittest.main()
