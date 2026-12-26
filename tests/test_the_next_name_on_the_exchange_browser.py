"""On the exchange he adds a box by its name and types the next name before the program has answered (26/12/2026).

The answer that came as he had written the first letters again, over the old words, emptied the search, and what was left of the next name found another medicine. And a box
that he had asked for with Enter, before its answer, was on no exchange when he typed on, with no word. The answers are held here until he has typed as much as the case wants.
Every name is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_a_box_he_walked_away_from_browser import HEAD, TAIL
from tests.test_api import APICase

SCRIPT = HEAD + r"""
  const Q = '#exAdd [name=q]', box = () => p.inputValue(Q), type = async (t) => { for (const k of t) { await p.keyboard.type(k); await wait(55); } }, enter = () => p.keyboard.press('Enter');
  const now = () => p.evaluate(() => [...document.querySelectorAll('#exNew tr')].map((r) => r.innerText.trim().split(' ')[0]).filter((n) => /^[A-Z]/.test(n)).sort()), marked = () => p.evaluate(() => document.querySelector('#exRes .res.on b')?.innerText.trim().split(' ')[0] || '');
  const open = async () => { await go('#/home'); await quiet(); await p.evaluate(() => { location.hash = '#/exchange'; }); await p.waitForSelector('#exF'); await p.focus('#exF [name=q]'); await type('1'); await enter(); await p.waitForSelector('#exSale [data-xr]'); await quiet(); await p.focus(Q); };
  const over = () => p.keyboard.press('Control+A'), added = (n) => p.waitForFunction((n) => document.querySelectorAll('#exNew [data-xdel]').length === n, n), rows = () => p.locator('#exRes .res').count();
  { // chosen from the list, and the next name begins as those words do: the answer stands between «Kol» and «zeta»
    await open(); await type('Kol'); await enter(); await p.waitForSelector('#exRes [data-xadd]'); await quiet(); for (let i = 0; i < 3 && await marked() !== 'KOLBARIN'; i += 1) await p.keyboard.press(i ? 'ArrowDown' : 'ArrowUp');
    const h = hold('line'); await enter(); await h.came; await over(); await type('Kol'); h.go(); await added(1); await type('zeta'); await quiet(); const seen = await box(); await enter(); await quiet(); out.same = { seen, on: await now(), box: await box() }; }
  for (const [name, first] of [['over', over], ['behind', async () => {}]]) { // Enter before its answer, and he types on: the one he named is on the exchange, and nothing that he has typed is gone
    await open(); await type('Probemol'); const i = hold('items'); await enter(); await i.came; await first(); await type('Kolz'); i.go(); await added(1); await quiet(); await type('eta'); out[name] = { on: await now(), box: await box() }; }
  { // several are named: he was typing the rest of that name, and no answers of its beginning are put before him
    await open(); await type('Kol'); const i = hold('items'); await enter(); await i.came; await type('zeta'); i.go(); await quiet(); const seen = await rows(); await enter(); await quiet(); out.rest = { seen, on: await now(), box: await box() }; }
  { // and as ever, when he types nothing: the box is free for the next one
    await open(); await type('Probemol'); await enter(); await added(1); await quiet(); out.plain = { on: await now(), box: await box() }; }
""" + TAIL


@needs_browser
class TestTheNextNameOnTheExchange(APICase):
    def test_what_he_types_is_his_and_what_he_asked_for_is_there(self):
        items = {}
        for n, name in enumerate(("Kolbarin", "Kolzeta", "Zeta", "Probemol", "Oldbox")):
            items[name] = item = cat.create_item(self.db, self.ctx, {"name_en": f"{name} {n + 1}mg 20 tab", "pack_size": 1, "public_price": 6000}, barcodes=[f"62200000{n:05d}"], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=60, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        sales = Sales(self.db)
        sale = sales.create(self.ctx)
        sales.add_line(self.ctx, sale, items["Oldbox"], packs=1)
        sales.complete(self.ctx, sale, paid_cash=6000)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out.pop("errors"), [])
        self.assertEqual(out, {"same": {"seen": "Kolzeta", "on": ["KOLBARIN", "KOLZETA"], "box": ""}, "over": {"on": ["PROBEMOL"], "box": "Kolzeta"}, "behind": {"on": ["PROBEMOL"], "box": "ProbemolKolzeta"},
                               "rest": {"seen": 0, "on": ["KOLZETA"], "box": ""}, "plain": {"on": ["PROBEMOL"], "box": ""}})
