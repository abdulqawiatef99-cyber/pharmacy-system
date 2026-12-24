"""Choosing the expiry on the sale screen (owner 23/12/2026): a press on the date in the line, or Alt+↓, opens the lots on the
shelf; ↑ ↓ Enter; the nearest is marked. More than the lot has asks before it opens a second line, the square code on a box
ties the line by itself, and a person without the right sees the date as before. Synthetic data only."""
import unittest
from datetime import date
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

STAFF_PW = "Cashier-Pass-2026"
YEAR = local_today().year

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, code2, code3] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const asked = []; let say = true;
  p.on('dialog', (d) => { asked.push(d.message()); return say ? d.accept() : d.dismiss(); });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  const add = async (text) => { await p.fill('#posQ', text); await p.waitForSelector('#posRes [data-add]'); await p.keyboard.press('Enter'); };
  // each line as the cashier reads it: how many units it was saved with, its date, its price and total, what is wrong with it
  const lines = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].map((tr) => ({ qty: tr.querySelector('[data-was]')?.dataset.was,
    exp: tr.querySelector('.c-exp').innerText.replace(/\s+/g, ' ').trim(), total: tr.querySelector('.c-total').innerText, bad: tr.querySelector('.badge.b-err')?.innerText || '',
    tied: !!tr.querySelector('.lotpick.tied'), button: !!tr.querySelector('.c-exp button') })));
  const dlg = () => p.evaluate(() => { const d = document.querySelector('.lotdlg'); return d && { rows: [...d.querySelectorAll('.lotbtn')].map((b) => b.innerText.replace(/\s+/g, ' ').trim()), on: document.activeElement.innerText.replace(/\s+/g, ' ').trim() }; });
  const total = (t) => p.waitForFunction((t) => [...document.querySelectorAll('#posCart .c-total')].map((x) => x.innerText).join('|') === t, t, { timeout: 8000 })
    .catch(async () => { throw new Error(`wanted ${t}, the screen has ${JSON.stringify(await lines())} ${await p.innerText('#posRes')} ${await p.evaluate(() => document.querySelector('#toast')?.innerText)}`); });
"""
TAIL = r"""
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

OWNER = HEAD + r"""
  const out = {};
  await add('Lots'); await total('100.00');
  await p.click('#posCart .c-exp button'); await p.waitForSelector('.lotdlg');
  out.open = await dlg();
  await p.keyboard.press('ArrowDown'); await p.keyboard.press('Enter'); await total('110.00');
  out.middle = await lines(); out.focus = await p.evaluate(() => document.activeElement.id);
  // by the keyboard alone: ↑ chooses the line, Alt+↓ its lots, Esc changes nothing
  await p.keyboard.press('ArrowUp'); await p.keyboard.press('Alt+ArrowDown'); await p.waitForSelector('.lotdlg');
  out.again = await dlg();
  await p.keyboard.press('Escape'); await p.waitForSelector('.lotdlg', { state: 'detached' });
  out.esc = await lines();
  // three boxes of a lot that holds one: «no» leaves the line as it was, «yes» opens the second line
  const type = async (n) => { await p.fill('#posCart [data-qp]', n); await p.keyboard.press('Enter'); };
  say = false; await type('3'); await p.waitForFunction(() => document.querySelector('#toast') && !document.querySelector('#toast').hidden);
  await p.waitForTimeout(200); out.no = await lines();
  say = true; await type('3'); await total('110.00|200.00'); out.yes = await lines();
  out.asked = asked.slice();
  // the nearest chosen: the line is again as the program would have it
  await p.click('#posCart .c-exp button.tied'); await p.waitForSelector('.lotdlg');
  await p.locator('.lotbtn').first().click(); await p.waitForFunction(() => !document.querySelector('.lotpick.tied'));
  out.nearest = await lines();
  await p.keyboard.press('Control+Delete'); await p.waitForFunction(() => !document.querySelector('#posCart [data-rm]'));
  // the box's own code: its lot by itself; the second box of that lot is not in the books and is said so
  await p.fill('#posQ', code2); await p.keyboard.press('Enter'); await total('110.00');
  out.box = await lines();
  await p.fill('#posQ', code2); await p.keyboard.press('Enter'); await total('110.00|100.00');
  out.box2 = await lines(); out.said = await p.innerText('#toast');
  // one expiry at two prices: he says which box is in his hand
  await p.fill('#posQ', code3); await p.keyboard.press('Enter'); await p.waitForSelector('.lotdlg');
  out.which = await dlg();
  await p.keyboard.press('ArrowDown'); await p.keyboard.press('Enter'); await total('110.00|100.00|130.00');
  await p.keyboard.press('F9');
  const ok = () => p.evaluate(() => document.querySelectorAll('#posSafety input').forEach((i) => { i.value = 'تمت المراجعة'; i.dispatchEvent(new Event('input', { bubbles: true })); }));
  await p.waitForSelector('#posSafety input, #saleDone'); await ok(); if (await p.$('#posConfirm')) await p.click('#posConfirm');
  await p.waitForSelector('#saleDone'); out.done = await p.innerText('#saleDone');
  console.log(JSON.stringify(out));
""" + TAIL

CASHIER = HEAD + r"""
  await add('Lots'); await total('100.00');
  const out = { line: await lines(), help: await p.innerText('.keys') };
  await p.keyboard.press('ArrowUp'); await p.keyboard.press('Alt+ArrowDown'); await p.waitForTimeout(300);
  out.dialog = await dlg();
  // a code that says the batch and no expiry: the box is of a recalled batch, whatever else is on the shelf
  await p.fill('#posQ', code2); await p.keyboard.press('Enter');
  await p.waitForFunction(() => /L2/.test(document.querySelector('#toast')?.innerText || ''));
  out.recalled = [await p.innerText('#toast'), (await lines()).length];
  await p.fill('#posQ', code3); await p.keyboard.press('Enter'); await total('200.00');         // the same code of another batch
  console.log(JSON.stringify(out));
""" + TAIL


@needs_browser
class TestTheLotsOnTheSaleScreen(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 50000)
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW, role_code="assistant")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Lots 20 tab", "pack_size": 2, "base_unit_name": "شريط", "public_price": 10000},
                                    barcodes=["6221000012345"])
        self.lot = {}
        with self.db.transaction():
            for no, year, price, boxes in (("L1", 1, 10000, 3), ("L2", 2, 11000, 1), ("L3", 3, 12000, 1), ("L3", 3, 13000, 1)):
                key = inv.get_or_create_batch(self.db, self.ctx, self.item, no, date(YEAR + year, 6, 30).isoformat())
                if key in self.lot.values():             # the same lot bought again at a new price stands beside the first
                    from app.db import new_id
                    first, key = key, new_id()
                    cols = [r["name"] for r in self.db.all("PRAGMA table_info(batches)")]
                    keep = [c for c in cols if c not in ("id", "price_variant")]
                    self.db.execute(f"INSERT INTO batches (id, price_variant, {', '.join(keep)}) SELECT ?, 1, {', '.join(keep)} FROM batches WHERE id=?",
                                    (key, first))
                self.lot[f"{no}-{price}"] = key
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, key))
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=boxes * 2, batch_id=key, movement_type="purchase",
                                  unit_cost=Decimal("20"))
        self.codes = [f"010622100001234517{str(YEAR + n)[2:]}063010L{n}" for n in (2, 3)]

    def test_the_owner_sells_the_box_he_chooses(self):
        out = run_node(self, OWNER, "owner", OWNER_PW, *self.codes)
        d = {n: f"06/{YEAR + n}" for n in (1, 2, 3)}
        self.assertEqual(out["open"]["rows"], [f"{d[1]} 3 علبة 100.00 ج الأقرب", f"{d[2]} 1 علبة 110.00 ج",
                                               f"{d[3]} 1 علبة 120.00 ج", f"{d[3]} 1 علبة 130.00 ج"])
        self.assertEqual(out["open"]["on"], out["open"]["rows"][0])
        self.assertEqual([(x["qty"], x["total"], x["tied"]) for x in out["middle"]], [("2", "110.00", True)])
        self.assertIn(d[2], out["middle"][0]["exp"])
        self.assertEqual(out["focus"], "posQ")
        self.assertIn("المختارة", out["again"]["on"])
        self.assertEqual(out["esc"], out["middle"])
        self.assertEqual(out["no"], out["middle"])
        self.assertEqual([(x["qty"], x["total"], x["tied"]) for x in out["yes"]], [("2", "110.00", True), ("4", "200.00", False)])
        self.assertEqual(len(out["asked"]), 2)
        self.assertIn("2 علبة", out["asked"][0])
        self.assertEqual([x["tied"] for x in out["nearest"]], [False, False])
        self.assertEqual([(x["total"], x["tied"]) for x in out["box"]], [("110.00", True)])
        self.assertEqual([(x["total"], x["tied"]) for x in out["box2"]], [("110.00", True), ("100.00", False)])
        self.assertIn(d[2], out["said"])
        self.assertEqual([r.split(" ج")[0].split()[-1] for r in out["which"]["rows"]], ["120.00", "130.00"])
        sold = self.db.all("SELECT batch_id, sum(qty_base) q FROM sale_allocations GROUP BY batch_id")
        self.assertEqual({r["batch_id"]: r["q"] for r in sold}, {self.lot["L2-11000"]: 2, self.lot["L1-10000"]: 2, self.lot["L3-13000"]: 2})

    def test_without_the_right_the_date_is_only_read_and_a_recalled_box_is_refused(self):
        from app.db import new_id
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis, qty_in_stock, status)"
                            " VALUES (?,?,'x',?,?,'batch_only',2,'confirmed')", (new_id(), self.ctx.org_id, self.item, self.lot["L2-11000"]))
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        out = run_node(self, CASHIER, "cashier", STAFF_PW, *(f"https://id.example/01/06221000012345/10/{no}" for no in ("L2", "L1")))
        self.assertEqual(out["recalled"][1], 1)                       # the line that was there, and no other
        self.assertIn("سحب", out["recalled"][0])
        self.assertEqual([(x["button"], x["exp"]) for x in out["line"]], [(False, f"06/{YEAR + 1}")])
        self.assertIsNone(out["dialog"])
        self.assertNotIn("Alt+↓", out["help"])


if __name__ == "__main__":
    unittest.main()
