"""«المزيد» menu: inside the window on all four sides, scrolls inside itself with the wheel, never scrolls the page.

Review P1 on the More-menu patch (PR 759): the CSS change shipped with no test that measures it. This one
drives the real sale screen in a real browser and measures, instead of trusting a screenshot:

- the menu box stays inside the viewport on every side (top, bottom, left, right) and its items are not cut
  off horizontally;
- the menu scrolls inside itself **with the wheel**, the way a person scrolls it: the test wheels over the
  menu until its own `scrollTop` stops moving, and then the last item has to be on screen;
- that wheel never moves the page behind the menu, not on the way down and not at the end of the list;
- the menu opens inside the window in all three placements: the wide dropdown, the flipped dropdown between
  701 and 800px, and the full-width panel at 700px and below.

Everything about the last item is measured against the window (`window.innerHeight`), not against the menu's
own inner box: a menu hanging 288px below the screen still has its last item "inside" its own box, so an
inner-box comparison passes on the broken CSS and proves nothing.

The page behind the menu is made tall on purpose (`#pageSpacer`) so a wheel that chains out of the menu is
visible as page movement; without it the page cannot scroll and the chaining would go unnoticed.
Synthetic data only.
"""
import json
import shutil
import socket
import subprocess
import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase

# the pharmacy PC's size, a short window, and one size for each placement of the menu, plus both sides of the
# 800px media-query boundary (801 hangs off the button's start edge, 800 off its end edge)
SIZES = [[1366, 768], [1366, 681], [900, 768], [801, 768], [800, 768], [768, 768], [711, 768], [701, 768],
         [700, 768], [613, 768]]

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code, sizes] = process.argv.slice(1);
  const b = await chromium.launch();
  const out = {};
  for (const [w, h] of JSON.parse(sizes)) {
    const p = await b.newPage({ viewport: { width: w, height: h } });
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, x]) => fetch('/api/auth/login', { method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: x }) }), [user, pw]);
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
    // a page that can scroll, so a wheel leaving the menu shows up as page movement
    await p.evaluate(() => {
      const s = document.createElement('div');
      s.id = 'pageSpacer'; s.style.height = '2400px';
      document.getElementById('app').appendChild(s);
      window.scrollTo(0, 0);
    });
    await p.locator('#navMore > summary').click();
    await p.waitForSelector('#navMore[open] .menu');
    const r = await p.evaluate(() => {
      const m = document.querySelector('#navMore .menu');
      const t = m.getBoundingClientRect();
      return { x: t.left + t.width / 2, y: t.top + Math.min(t.height, window.innerHeight - t.top) / 2 };
    });
    await p.mouse.move(r.x, r.y);

    // wheel over the menu, the way a person scrolls it, until its own scrollTop stops moving. If the menu has
    // no scroll range the very first wheel goes to the page instead, which is what we want to catch.
    const read = () => p.evaluate(() => {
      const m = document.querySelector('#navMore .menu');
      return { top: m.scrollTop, y: window.scrollY };
    });
    let steps = 0, stuck = 0, s = await read();
    while (steps < 60) {
      const prev = s;
      await p.mouse.wheel(0, 300);
      steps += 1;
      await p.waitForFunction((v) => {
        const m = document.querySelector('#navMore .menu');
        return m.scrollTop !== v || window.scrollY !== 0;
      }, prev.top, { timeout: 500 }).catch(() => {});   // wait for the wheel to land, not for a fixed time
      s = await read();
      if (s.y !== 0) break;                              // the wheel left the menu and took the page with it
      if (s.top === prev.top) { stuck += 1; if (stuck >= 2) break; } else { stuck = 0; }
    }
    const wheeled = { wheelMenuScrollTop: s.top, pageScrollYAtWheel: s.y, wheelSteps: steps };
    // one more wheel at the end of the list: the page behind still must not move
    await p.mouse.wheel(0, 900);
    await p.waitForFunction(() => window.scrollY !== 0, null, { timeout: 500 }).catch(() => {});

    out[w + 'x' + h] = await p.evaluate(() => {
      const m = document.querySelector('#navMore .menu');
      const btn = document.querySelector('#navMore > summary');
      const cs = getComputedStyle(m);
      const box = m.getBoundingClientRect();
      const bb = btn.getBoundingClientRect();
      const items = [...m.querySelectorAll('a')].filter((a) => a.getBoundingClientRect().height > 0);
      const last = items[items.length - 1].getBoundingClientRect();
      return {
        vw: window.innerWidth, vh: window.innerHeight,
        // the four sides: how far the menu box is outside the window
        overTop: Math.max(0, -box.top), overBottom: Math.max(0, box.bottom - window.innerHeight),
        overLeft: Math.max(0, -box.left), overRight: Math.max(0, box.right - window.innerWidth),
        // content cut off horizontally (a narrow menu clipping its own labels)
        clippedX: m.scrollWidth - m.clientWidth,
        position: cs.position, overscroll: cs.overscrollBehaviorY || cs.overscrollBehavior,
        items: items.length, menuHeight: box.height,
        scrolls: m.scrollHeight > m.clientHeight + 1,
        scrollHeight: m.scrollHeight, clientHeight: m.clientHeight,
        menuScrollTop: m.scrollTop, pageScrollY: window.scrollY,
        pageWider: document.documentElement.scrollWidth > window.innerWidth + 1,
        // the last item against the WINDOW: a menu hanging below the screen must fail this
        lastItemBottom: last.bottom, lastItemInside: last.bottom <= window.innerHeight + 1 && last.top >= 0,
        // where the menu is anchored: its edge against the «المزيد» button's matching edge
        gapToButtonStart: Math.abs(box.right - bb.right), gapToButtonEnd: Math.abs(box.left - bb.left),
        leftMargin: box.left, rightMargin: window.innerWidth - box.right,
      };
    });
    Object.assign(out[w + 'x' + h], wheeled);
    await p.close();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class MoreMenuFits(APICase):
    def test_the_more_menu_stays_on_screen_and_scrolls_inside_itself(self):
        import uvicorn
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is not on PATH: this test needs Node with Playwright installed")
        it = cat.create_item(self.db, self.ctx, {"name_en": "Menu Test Item 500mg", "public_price": 1000})
        cat.add_barcode(self.db, self.ctx, it, "6221043010381")
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=batch, movement_type="purchase",
                              unit_cost=Decimal("5"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            started = False
            for _ in range(300):
                if server.started:
                    started = True
                    break
                time.sleep(0.05)
            self.assertTrue(started, f"the test server never started on 127.0.0.1:{port}")
            r = subprocess.run([node, "-e", SCRIPT, f"http://127.0.0.1:{port}", "owner", OWNER_PW,
                                "6221043010381", json.dumps(SIZES)],
                               capture_output=True, text=True, timeout=600, cwd=str(Path(__file__).parent))
        finally:
            server.should_exit = True
            thread.join(10)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        print(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True))   # the numbers behind the report
        for w, h in SIZES:
            got = out[f"{w}x{h}"]
            where = f"{w}x{h}"
            # 1. the menu box is inside the window on all four sides
            self.assertLessEqual(got["overTop"], 0, where)
            self.assertLessEqual(got["overBottom"], 0, where)
            self.assertLessEqual(got["overLeft"], 0, where)
            self.assertLessEqual(got["overRight"], 0, where)
            # 2. and it did not widen the page
            self.assertFalse(got["pageWider"], where)
            # 3. no item is cut off sideways
            self.assertLessEqual(got["clippedX"], 0, where)
            # 4. more items than fit: the menu has an inner scroll range, the wheel over it scrolls it, and
            #    the last item ends up on screen (measured against window.innerHeight, not the menu's own box).
            #    Since 24/12/2026 it stands in groups, in three columns on the pharmacy's screen, and is seen whole there
            if w == 1366:
                self.assertFalse(got["scrolls"], where)
            else:
                self.assertTrue(got["scrolls"], where)
                self.assertGreater(got["wheelMenuScrollTop"], 0,
                                   f"{where}: a wheel over the menu did not scroll it (scrollTop {got['wheelMenuScrollTop']}, "
                                   f"page moved to {got['pageScrollYAtWheel']})")
            self.assertTrue(got["lastItemInside"],
                            f"{where}: the last item ends at {got['lastItemBottom']} but the window is {got['vh']}")
            # 5. neither the wheel over the menu nor the wheel at its end moved the page behind it
            self.assertEqual(got["pageScrollYAtWheel"], 0, where)
            self.assertEqual(got["pageScrollY"], 0, where)
            # 6. the menu opens inside the window in each of the three placements
            if w > 800:                       # wide: a dropdown hung off the button's start edge
                self.assertEqual(got["position"], "absolute", where)
                self.assertLessEqual(got["gapToButtonStart"], 1.5, where)
            elif w >= 701:                    # 701-800: the same dropdown, opened the other way
                self.assertEqual(got["position"], "absolute", where)
                self.assertLessEqual(got["gapToButtonEnd"], 1.5, where)
            else:                             # 700 and below: a full-width panel inset by 10px
                self.assertEqual(got["position"], "fixed", where)
                self.assertLessEqual(abs(got["leftMargin"] - 10), 1.5, where)
                self.assertLessEqual(abs(got["rightMargin"] - 10), 1.5, where)
            # 7. the full owner menu, not a three-item fixture
            self.assertGreaterEqual(got["items"], 20, where)
