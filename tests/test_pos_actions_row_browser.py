"""The sale screen's buttons row survives a re-render (Codex P1 on 803).

The row is moved between the screen and «روابط البيع» by `placePosActions`, which remembers where the row belongs.
`drawPos` writes the screen with `app.innerHTML`, so on the next render the remembered parent is a detached node: the
row was moved into it and disappeared from the cashier's screen after the first refresh. Two renders, a real browser,
and the row must still be in the document, in its place, hittable, and still bound to its own handler.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  const look = () => p.evaluate(() => {
    const row = document.querySelector('.pos-actions');
    const btn = document.querySelector('#posDeliv');
    if (!row || !btn) return { row: false };
    const r = btn.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return { row: document.contains(row), inMain: !!row.closest('.pos-main'), inTools: !!row.closest('#posTools'),
             visible: r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight,
             hittable: !!hit && (btn === hit || btn.contains(hit)) };
  });
  const out = { renders: [await look()] };
  for (const q of ['Item A', 'Item B']) {              // every added line re-renders the screen
    await p.fill('#posQ', q);
    await p.waitForSelector('#posRes button');
    await p.click('#posRes button');
    await p.waitForTimeout(500);
    out.renders.push(await look());
  }
  // and a screen away and back: `viewPos` writes the whole screen again, so this is the render that found the
  // remembered parent detached and moved the row into it
  await p.goto(base + '/#/sales');
  await p.waitForTimeout(600);
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.waitForTimeout(800);
  out.renders.push(await look());
  // the row's own handler, on the element on screen now — clicked only when it is really there, so a row that is gone
  // fails on the assertion about the row, not on a click timeout
  const live = out.renders[out.renders.length - 1];
  out.hash = null;
  if (live.row && live.hittable) {
    await p.click('#posShift');
    await p.waitForTimeout(300);
    out.hash = await p.evaluate(() => location.hash);
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheButtonsRowSurvivesARender(APICase):
    def test_it_is_still_on_screen_and_bound_after_two_renders(self):
        for en, price in (("Item A", 4000), ("Item B", 2500)):
            it = cat.create_item(self.db, self.ctx, {"name_en": en, "pack_size": 12, "public_price": price})
            with self.db.transaction():
                bt = inv.get_or_create_batch(self.db, self.ctx, it, "R", (date.today() + timedelta(days=300)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=bt,
                                  movement_type="purchase", unit_cost=Decimal("10"))
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(len(out["renders"]), 4, out)          # the first screen, one per added line, and one away/back
        for n, render in enumerate(out["renders"]):
            self.assertTrue(render["row"], f"render {n + 1}: the row is not in the document: {out}")
            self.assertTrue(render["inMain"], f"render {n + 1}: the row left its place on the screen: {out}")
            self.assertFalse(render["inTools"], f"render {n + 1}: the row moved into «روابط البيع» on a wide screen")
            self.assertTrue(render["visible"], f"render {n + 1}: the row is not on screen: {out}")
            self.assertTrue(render["hittable"], f"render {n + 1}: the row is covered: {out}")
        self.assertEqual(out["hash"], "#/shift", out)          # its handler still runs on the element on screen
