"""856, second round: the two lines of app.js the first fix changed had no test that failed without them.

1. A text that is not a whole number is refused and the field goes back to the quantity the line holds. On the base
   the field kept the refused text («abc», «0.5») while the line stayed at 1, so the cashier read a number on the
   line that was not the one that would be sold, and the only place the difference showed was the total.
2. The `data-was` guard. A quantity the server refused (more than the stock) stays as text in the field — the line
   is still at 1 — and then the same line is changed by another screen. The next redraw reloads the invoice from the
   server and draws the line from the quantity it now holds; an older text left in the field must not be painted
   back over it. On the base it is: the field says 7 on a line the invoice has at 3, and the total is the only
   place the difference shows.

Both are driven in a real browser against the real server (needs_browser; CI runs them with PHARM_REQUIRE_BROWSER=1).
Synthetic data only."""
import time

from app.catalog import service as cat
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_owner_plan_priority_1_2 import PlanCase

REFUSAL = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.fill('#posQ', 'Trial Syrup');
  await p.waitForSelector('#posRes [data-add]');
  await p.click('#posRes [data-add="0"]');                       // one piece: the line has a typed field
  await p.waitForSelector('#posCart [data-qty]');
  const field = () => p.inputValue('#posCart [data-qty]');
  const total = async () => (await p.textContent('#posCart tbody tr td.num b')).trim();
  const out = { before: await field(), total_before: await total() };
  for (const bad of ['abc', '0.5']) {                            // a word and a fraction: neither is a quantity
    await p.fill('#posCart [data-qty]', bad);
    await p.press('#posCart [data-qty]', 'Enter');               // Enter leaves the field: its own save runs
    await p.waitForSelector('#toast.error:not([hidden])', { timeout: 10000 });
    await p.waitForTimeout(400);                                 // the redraw that follows the refusal
    out['field_' + bad] = await field();
    out['total_' + bad] = await total();
    out['toast_' + bad] = (await p.textContent('#toast')).trim();
    await p.evaluate(() => { document.querySelector('#toast').hidden = true; });   // the next wait is its own toast
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

REDRAWN = r"""
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const [base, user, pw, dir] = process.argv.slice(1);
""" + LOGIN + r"""
  p.on('dialog', (d) => d.accept());
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  await p.fill('#posQ', 'Trial Syrup');
  await p.waitForSelector('#posRes [data-add]');
  await p.click('#posRes [data-add="0"]');
  await p.waitForSelector('#posCart [data-qty]');
  const out = { before: await p.inputValue('#posCart [data-qty]') };
  // more than the stock is typed: refused, and the text stays in the field while the line is still at 1
  await p.fill('#posCart [data-qty]', '7');
  await p.press('#posCart [data-qty]', 'Enter');
  await p.waitForTimeout(1200);
  out.refused = { field: await p.inputValue('#posCart [data-qty]'),
                  drawn_from: await p.evaluate(() => document.querySelector('#posCart [data-qty]')?.dataset.was ?? null),
                  toast: (await p.textContent('#toast')).trim() };
  // another screen changes the same line, inside the stock this time
  fs.writeFileSync(dir + '/ready', '1');
  for (let i = 0; i < 300 && !fs.existsSync(dir + '/go'); i++) await p.waitForTimeout(50);
  // the next redraw reloads the invoice from the server: a second item is added
  await p.fill('#posQ', 'Trial Box');
  await p.waitForSelector('#posRes [data-add]');
  await p.click('#posRes [data-add="0"]');
  await p.waitForTimeout(1500);
  out.after = { field: await p.inputValue('#posCart [data-qty]'),
                drawn_from: await p.evaluate(() => document.querySelector('#posCart [data-qty]')?.dataset.was ?? null),
                totals: await p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr td.num b')]
                                                  .map((b) => b.textContent.trim())) };
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestARefusedTextGoesBackToTheSavedQuantity(PlanCase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 10000)
        self.syrup = cat.create_item(self.db, self.ctx, {"name_en": "Trial Syrup 120ml", "pack_size": 1,
                                                         "public_price": 5000})
        self.stock(self.syrup, 20, "30")

    def test_the_field_shows_the_quantity_the_line_holds_not_the_refused_text(self):
        out = run_node(self, REFUSAL, "owner", OWNER_PW)
        self.assertEqual(out["before"], "1")
        self.assertEqual(out["total_before"], "50.00")
        for bad in ("abc", "0.5"):
            self.assertEqual(out["field_" + bad], "1", (bad, out))          # was the refused text on the base
            self.assertEqual(out["total_" + bad], "50.00", (bad, out))      # the line never moved
            self.assertIn("الكمية غير صحيحة", out["toast_" + bad])          # and the cashier is told why


@needs_browser
class TestAnOlderTextDoesNotCoverAQuantityThatMoved(PlanCase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 10000)
        self.syrup = cat.create_item(self.db, self.ctx, {"name_en": "Trial Syrup 120ml", "pack_size": 1,
                                                         "public_price": 5000})
        self.stock(self.syrup, 5, "30")             # the refused 7 is above the stock, the other screen's 3 is not
        self.sales = Sales(self.db)

    def test_the_reloaded_line_shows_the_saved_three_not_the_refused_seven(self):
        flags = self.tmp / "flags"
        flags.mkdir()

        def another_screen_changes_the_line():
            for _ in range(600):
                if (flags / "ready").exists():
                    sid = self.db.one("SELECT id FROM sales WHERE status='draft' AND org_id=?",
                                      (self.ctx.org_id,))["id"]
                    line_id = self.db.one("SELECT id FROM sale_lines WHERE sale_id=? AND item_id=?",
                                          (sid, self.syrup))["id"]
                    self.sales.update_line(self.ctx, sid, line_id, qty_base=3)
                    (flags / "go").write_text("1")
                    return
                time.sleep(0.05)

        out = run_node(self, REDRAWN, "owner", OWNER_PW, str(flags), behind=another_screen_changes_the_line)
        self.assertEqual(out["before"], "1")
        # refused: the field goes back to what the invoice holds (23/12/2026: left at 7, F9 sold 1 under a written 7)
        self.assertEqual(out["refused"]["field"], "1", out)
        self.assertEqual(out["refused"]["drawn_from"], "1", out)            # the line is still at 1
        self.assertIn("الكمية المتاحة", out["refused"]["toast"], out)       # the server refused it, the stock is 5
        self.assertEqual(out["after"]["drawn_from"], "3", out)              # the reload drew the saved 3
        self.assertEqual(out["after"]["field"], "3", out)                   # was «7» on the base
        self.assertIn("150.00", out["after"]["totals"], out)                # 3 × 50.00: the number on the screen
