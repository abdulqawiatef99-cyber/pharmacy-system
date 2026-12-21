"""Owner note 20/12, item 6: «تغيير مكان شريط الذكر - فوق مش تحت» — the dhikr strip stands on the top edge of the
screen now, not on the bottom one. Nothing else about it changes: the same motion, the same timing, the same texts,
the same owner setting.

Measured on the real sale screen in a browser (Playwright + Chromium), because the JSON cannot see a strip:
- the strip is on the very top edge, and the header starts under it: the header never covers the strip and the
  strip never covers the header;
- the things at the top of the screen — the notification bell (with its count), the screen's own tabs, and the
  header itself — are all clear of the strip;
- the near-expiry strip keeps the bottom edge, and the sale's «إتمام البيع» stays above it;
- the page reserves the strip's height at the top (body padding-top = --dhikr-h), so nothing of the screen is
  pushed off the bottom, including the compact cashier that cannot scroll;
- «شريط الأزرار» in each of its four places: the strip stays on the top edge in all four (the header's place is a
  setting; the owner's rule about the dhikr strip is not), and the header never sits on it.
Screenshots are written next to the run for the owner.
"""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as catalog
from app.core import staff_ui
from app.inventory import service as inventory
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
  const setPlace = (place) => p.evaluate(async (place) => {
    const r = await fetch('/api/settings/ui', { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ topbar: place }) });
    return r.status;
  }, place);
  const settle = () => p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
  const measure = () => p.evaluate(() => {
    const box = (sel) => { const el = document.querySelector(sel); if (!el) return null;
      const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      return { top: +r.top.toFixed(1), bottom: +r.bottom.toFixed(1), left: +r.left.toFixed(1),
               right: +r.right.toFixed(1), width: +r.width.toFixed(1), height: +r.height.toFixed(1),
               z: cs.zIndex, hidden: el.hidden }; };
    const bell = document.querySelector('#bell'), toast = document.querySelector('#toast');
    // the bell shows only with an unread notice and the toast only for a moment: shown here to be measured
    const bellWas = bell ? bell.hidden : null, toastWas = toast ? toast.hidden : null;
    if (bell) bell.hidden = false;
    if (toast) { toast.hidden = false; toast.textContent = 'toast'; }
    const strip = document.querySelector('#alertBar');
    const cs = getComputedStyle(document.body);
    const out = {
      place: document.body.dataset.topbar || null,
      dhikrVar: cs.getPropertyValue('--dhikr-h').trim(),
      bodyPad: { top: parseFloat(cs.paddingTop) || 0, bottom: parseFloat(cs.paddingBottom) || 0 },
      bar: box('#dhikrBar'),
      topbar: box('#topbar'),
      bell: bell ? box('#bell') : null,
      tabs: box('.pos .tabs') || box('.tabs'),
      alert: strip && !strip.hidden && strip.getBoundingClientRect().height > 0 ? box('#alertBar') : null,
      done: box('#posDone'),
      ws: box('.invoice-workspace'),
      toast: toast ? box('#toast') : null,
      lines: document.querySelectorAll('#dhikrBar .dhikr-line').length,
      stopLabel: (() => { const b = document.querySelector('#dhikrBar .dhikr-stop');
        return b ? b.getAttribute('aria-label') : null; })(),
      vw: innerWidth, vh: innerHeight,
      scrollW: document.documentElement.scrollWidth, scrollY: Math.round(scrollY),
    };
    if (bell) bell.hidden = bellWas;
    if (toast) { toast.hidden = toastWas; toast.textContent = ''; }
    return out;
  });
  const out = { places: {}, compact: null, errors };
  await p.setViewportSize({ width: 1366, height: 768 });
  for (const place of ['top', 'bottom', 'right', 'left']) {
    out.places[place] = { saved: await setPlace(place) };
    await p.goto(base + '/#/pos');
    await p.reload();                    // the place is read at boot
    await p.waitForSelector('table.cart tbody tr');
    await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
    await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
    await settle();
    out.places[place] = { ...out.places[place], ...(await measure()) };
    await p.screenshot({ path: dir + '/dhikr-top-' + place + '.png' });
  }
  // the compact cashier: a short window that cannot scroll, so a strip the page did not reserve is a row lost
  await setPlace('bottom');
  await p.setViewportSize({ width: 1024, height: 600 });
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('table.cart tbody tr');
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await settle();
  out.compact = await measure();
  await p.screenshot({ path: dir + '/dhikr-top-compact.png' });
  // scrolled: the header is sticky, so on a long screen it must stop under the strip, never over it
  await setPlace('top');
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/items');
  await p.reload();
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForSelector('table tbody tr', { timeout: 10000 });
  await p.evaluate(() => scrollTo(0, 400));
  await settle();
  out.scrolled = await measure();
  await p.screenshot({ path: dir + '/dhikr-top-scrolled.png' });
  await p.evaluate(() => scrollTo(0, 0));
  // the phone
  await p.setViewportSize({ width: 412, height: 800 });
  await p.goto(base + '/#/pos');
  await p.reload();
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 10000 });
  await p.waitForSelector('#alertBar:not([hidden])', { timeout: 8000 }).catch(() => {});
  await settle();
  out.phone = await measure();
  await p.screenshot({ path: dir + '/dhikr-top-phone.png' });
  await setPlace('top');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestDhikrStripOnTop(APICase):
    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        self.sale_id = sale.create(self.ctx)
        far = (date.today() + timedelta(days=730)).isoformat()
        soon = (date.today() + timedelta(days=45)).isoformat()
        for i in range(3):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Top Item {i:02}", "pack_size": 2,
                                                           "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
                near = inventory.get_or_create_batch(self.db, self.ctx, item, "B2", soon)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=near,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            sale.add_line(self.ctx, self.sale_id, item, packs=1)
        for i in range(40):                    # a long screen, so the sticky header can be measured scrolled
            catalog.create_item(self.db, self.ctx, {"name_en": f"Scrolled Item {i:02}", "pack_size": 1,
                                                    "public_price": 100})
        staff_ui.save(self.db, self.ctx, {"dhikr_on": True})     # the owner turned the strip on for everyone
        SHOTS.mkdir(parents=True, exist_ok=True)

    def _top_edge(self, m, name):
        """The strip is on the very top edge, the header starts under it, and the page gave it its height."""
        self.assertIsNotNone(m["bar"], f"{name}: no dhikr strip on screen {m}")
        self.assertLessEqual(m["bar"]["top"], 1, f"{name}: the dhikr strip is not on the top edge {m['bar']}")
        self.assertGreaterEqual(m["bar"]["height"], 15, f"{name}: the strip has no height {m['bar']}")
        # the reserve is the strip's own measured height (like --alertbar-h), so nothing of the page shows in a slit
        # between the strip and the header (review of v1, P1: the literal 1.6em left 7.7px)
        self.assertRegex(m["dhikrVar"], r"^\d+(\.\d+)?px$", f"{name}: --dhikr-h is not a measured height {m}")
        self.assertLessEqual(abs(float(m["dhikrVar"][:-2]) - m["bar"]["height"]), 1,
                             f"{name}: --dhikr-h is not the strip's height {m['dhikrVar']} vs {m['bar']['height']}")
        self.assertGreaterEqual(m["bodyPad"]["top"], m["bar"]["height"] - 1,
                                f"{name}: the page does not reserve the strip at the top {m['bodyPad']}")
        self.assertLessEqual(m["bodyPad"]["top"], 40, f"{name}: the page reserves too much at the top {m['bodyPad']}")
        # the header never runs under the strip (in «فوق» that means it starts below it, and the case below checks
        # that; in the other places the header is a bar on an edge of the screen, so the boxes are compared)
        self.assertIsNotNone(m["topbar"], f"{name}: no header")
        self.assertFalse(_overlaps(m["bar"], m["topbar"]), f"{name}: the strip and the header overlap {m}")

    def _nothing_of_the_top_under_it(self, m, name):
        """The bell with its count, the screen's own tabs and a toast: none of them under the strip."""
        for key in ("bell", "tabs"):
            self.assertIsNotNone(m[key], f"{name}: no {key} on screen to check")
            self.assertGreaterEqual(m[key]["top"], m["bar"]["bottom"] - 1,
                                    f"{name}: the {key} is under the dhikr strip ({m[key]} vs {m['bar']})")
            self.assertFalse(_overlaps(m["bar"], m[key]), f"{name}: the {key} runs under the strip {m}")
        if m["toast"]:
            self.assertFalse(_overlaps(m["bar"], m["toast"]), f"{name}: the toast runs under the strip {m}")

    def _bottom_still_the_expiry_strip(self, m, name):
        """The near-expiry strip keeps the bottom edge, and the sale's finish button stays above it."""
        self.assertIsNotNone(m["alert"], f"{name}: no near-expiry strip on screen {m}")
        self.assertFalse(_overlaps(m["bar"], m["alert"]), f"{name}: the two strips overlap {m}")
        self.assertGreaterEqual(m["alert"]["bottom"], m["vh"] - m["topbar"]["height"] - 2,
                                f"{name}: the expiry strip left the bottom of the screen {m}")
        self.assertIsNotNone(m["done"], f"{name}: no إتمام البيع button")
        self.assertLessEqual(m["done"]["bottom"], m["alert"]["top"] + 1,
                             f"{name}: إتمام البيع is under the expiry strip {m['done']} vs {m['alert']}")
        self.assertGreaterEqual(m["done"]["top"], m["bar"]["bottom"] - 1,
                                f"{name}: إتمام البيع starts under the dhikr strip {m['done']} vs {m['bar']}")

    def test_the_strip_stands_on_the_top_edge(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW, str(SHOTS))
        self.assertEqual(out["errors"], [])
        top = out["places"]["top"]
        self.assertEqual(top["saved"], 200, top)
        self.assertEqual(top["place"], "top", top)
        self._top_edge(top, "top place")
        self.assertGreaterEqual(top["topbar"]["top"], top["bar"]["bottom"] - 1,
                                f"top place: the header covers the dhikr strip ({top['topbar']} vs {top['bar']})")
        self.assertLessEqual(top["topbar"]["top"] - top["bar"]["bottom"], 1,
                             f"top place: a slit is left between the strip and the header ({top['topbar']} vs {top['bar']})")
        self._nothing_of_the_top_under_it(top, "top place")
        self._bottom_still_the_expiry_strip(top, "top place")
        self.assertEqual(top["lines"], 1, top)                      # the strip itself is unchanged
        self.assertEqual(top["stopLabel"], "إيقاف حركة الذكر", top)  # and so is its button
        self.assertLessEqual(top["scrollW"], top["vw"] + 1, top)    # the strip adds no sideways scroll
        self.assertLessEqual(top["scrollY"], 0, top)

        # the owner's rule holds in every place of «شريط الأزرار», not only in the header's own default place
        for place in ("bottom", "right", "left"):
            m = out["places"][place]
            self.assertEqual(m["saved"], 200, f"{place}: the place was not saved {m}")
            self.assertEqual(m["place"], place, f"{place}: the screen did not take the place {m}")
            self._top_edge(m, place)
            self.assertFalse(_overlaps(m["bar"], m["alert"]), f"{place}: the two strips overlap {m}")
            self.assertLessEqual(m["scrollW"], m["vw"] + 1, f"{place}: the strip made the page scroll sideways")
            if place == "bottom":
                self.assertGreaterEqual(m["topbar"]["bottom"], m["vh"] - 2,
                                        f"bottom: the header is not on the bottom edge {m['topbar']}")
        # a bar on a side takes one end of the strip, and the strip stays clear of it
        for place in ("right", "left"):
            m = out["places"][place]
            self.assertFalse(_overlaps(m["bar"], m["topbar"]),
                             f"{place}: the dhikr strip runs under the side bar ({m['bar']} vs {m['topbar']})")

        # scrolled: the sticky header stops under the strip (the header's own sticky line is --dhikr-h now)
        sc = out["scrolled"]
        self.assertGreaterEqual(sc["scrollY"], 300, f"scrolled: the screen did not scroll {sc}")
        self._top_edge(sc, "scrolled")
        self.assertGreaterEqual(sc["topbar"]["top"], sc["bar"]["bottom"] - 1,
                                f"scrolled: the sticky header covers the dhikr strip ({sc['topbar']} vs {sc['bar']})")
        # the header stops on the strip's own edge: no band between them for the scrolled content to pass through
        self.assertLessEqual(sc["topbar"]["top"] - sc["bar"]["bottom"], 1,
                             f"scrolled: a slit is left between the strip and the header ({sc['topbar']} vs {sc['bar']})")

        # the compact cashier (a short window that cannot scroll): the strip takes its height and no row is lost
        c = out["compact"]
        self.assertEqual(c["place"], "bottom", c)
        self._top_edge(c, "compact")
        self.assertLessEqual(c["ws"]["bottom"], c["vh"] + 1,
                             f"compact: the sale screen runs past the bottom of the window {c['ws']}")
        self.assertLessEqual(c["done"]["bottom"], c["vh"] + 1, f"compact: إتمام البيع is off the window {c['done']}")
        self.assertLessEqual(c["done"]["bottom"], c["alert"]["top"] + 1, f"compact: {c['done']} vs {c['alert']}")
        # the phone: the strip is one line with its button, and the screen keeps its own height
        ph = out["phone"]
        self._top_edge(ph, "phone")
        self.assertLessEqual(ph["scrollW"], ph["vw"] + 1, ph)
        self.assertLessEqual(ph["done"]["bottom"], ph["vh"] + 1, f"phone: إتمام البيع is off the screen {ph['done']}")

        for name in ("dhikr-top-top", "dhikr-top-bottom", "dhikr-top-right", "dhikr-top-left",
                     "dhikr-top-compact", "dhikr-top-phone", "dhikr-top-scrolled"):
            self.assertTrue((SHOTS / f"{name}.png").exists(), name)


if __name__ == "__main__":
    import unittest
    unittest.main()
