"""Neither an arrow nor Enter takes an answer of another text: the cashier types on, the older answers are still on the screen while
the new ones are on their way, and a medicine of the search before this one was put on the invoice. And in an exchange a part of the
quantity that is no quantity («1.5» boxes) is never dropped because the other part (1 strip) is one, and Shift+Enter is a strip from the
first press. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  p.on('dialog', (d) => d.accept());
  const out = {};
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

STALE = HEAD + r"""
  let slow = 0;
  await p.route('**/api/items?**', async (r) => { if (r.request().url().includes('Alphazeta')) await new Promise((ok) => setTimeout(ok, slow)); await r.continue(); });
  const lines = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].filter((r) => r.querySelector('[data-rm]')).map((r) => r.querySelector('.name-line b').innerText.trim().split(' ')[0]));
  const answers = (word) => p.waitForFunction((w) => [...document.querySelectorAll('#posRes .res .grow > b')].some((x) => x.innerText.includes(w)), word, { timeout: 8000 });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  for (const [name, keys] of [['arrow', ['ArrowDown', 'Enter']], ['twice', ['Enter', 'Enter']], ['first', ['Enter']]]) {
    slow = 0; await p.fill('#posQ', ''); await p.focus('#posQ'); await p.keyboard.type('Alpha', { delay: 60 }); await answers('ALPHA');
    slow = 1200; await p.keyboard.type('zeta', { delay: 60 });
    out[name] = { shown: await p.evaluate(() => document.querySelector('#posRes .res .grow > b')?.innerText.trim().split(' ')[0]) };      // still the older ones
    for (const k of keys) { await p.keyboard.press(k); await p.waitForTimeout(60); }
    out[name].at_once = await lines();
    await p.waitForFunction(() => { const b = [...document.querySelectorAll('#posRes .res .grow > b')]; return b.length && b.every((x) => x.innerText.includes('ALPHAZETA')); }, null, { timeout: 8000 }); await p.waitForTimeout(700); out[name].later = await lines();
    await p.keyboard.press('ArrowDown'); await p.keyboard.press('Enter');                                    // the answers of this text: the second is taken
    await p.waitForFunction(() => document.querySelectorAll('#posCart tbody tr [data-rm]').length === 1, null, { timeout: 8000 });
    out[name].taken = await p.evaluate(() => document.querySelector('#posCart .name-line b').innerText.replace(/\s+/g, ' ').trim());
    await p.keyboard.press('Delete'); await p.waitForFunction(() => !document.querySelector('#posCart tbody tr [data-rm]'), null, { timeout: 8000 });
  }
""" + TAIL

PARTS = HEAD + r"""
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF');
  await p.keyboard.type('1'); await p.keyboard.press('Enter'); await p.waitForSelector('#exList [data-xs]'); await p.keyboard.press('Enter'); await p.waitForSelector('#exSale [data-xr]');
  // one answer only: Shift+Enter is a strip from the first press, Enter a box, and a press of the button after it a box again
  const put = async (go) => { await p.focus('#exAdd [name=q]'); await p.keyboard.type('Alphazeta 20'); await go(); await p.waitForFunction(() => /ALPHAZETA 20/i.test(document.querySelector('#exNew').innerText), null, { timeout: 8000 });
    return (await p.innerText('#exNew [data-xqty]')).trim(); };
  const away = async () => { await p.click('#exNew [data-xdel]'); await p.waitForFunction(() => !document.querySelector('#exNew [data-xdel]'), null, { timeout: 8000 }); };
  out.shift = await put(() => p.keyboard.press('Shift+Enter')); await away();
  out.button = await put(() => p.click('#exAdd button')); await away();
  out.enter = await put(() => p.keyboard.press('Enter'));
  const sent = []; p.on('request', (r) => { if (r.method() === 'POST' && /\/exchange$/.test(r.url())) sent.push(JSON.parse(r.postData()).lines); });
  const boxes = p.locator('#exSale [data-xr][data-size="3"]').first(), strips = p.locator('#exSale [data-xr][data-size="1"]').first();
  const ask = async (a, b) => { await boxes.fill(a); await strips.fill(b); await p.waitForTimeout(900); return { sent: Object.values(sent.at(-1) || {})[0], said: (await p.innerText('#exTot')).replace(/\s+/g, ' ').trim() }; };
  out.good = await ask('1', '1'); out.half_box = await ask('1.5', '1'); out.half_strip = await ask('1', '1.5');
""" + TAIL


@needs_browser
class TestTheAnswersOfTheText(APICase):
    def setUp(self):
        super().setUp()
        for name in ("Alpha 5mg 30 tab", "Alpha 10mg 30 tab", "Alphazeta 20mg 30 tab", "Alphazeta 40mg 30 tab"):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 3, "base_unit_name": "شريط", "public_price": 3000}, force=True)
            with self.db.transaction():
                batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=60, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
            self.first = getattr(self, "first", item)
        CashDrawer(self.db).open(self.ctx, 0)

    def test_a_medicine_of_the_search_before_is_never_taken(self):
        out = run_node(self, STALE, "owner", OWNER_PW)
        for name, got in out.items():
            with self.subTest(keys=name):
                self.assertEqual(got["shown"], "ALPHA", "the older answers were still on the screen when the keys were pressed")
                self.assertEqual((got["at_once"], got["later"]), ([], []), got)
                self.assertTrue(got["taken"].startswith("ALPHAZETA"), got)

    def test_the_exchange_takes_what_was_asked_and_drops_no_part_that_is_no_quantity(self):
        s = Sales(self.db)
        sid = s.create(self.ctx)
        s.add_line(self.ctx, sid, self.first, packs=2)
        s.complete(self.ctx, sid, paid_cash=6000)
        out = run_node(self, PARTS, "owner", OWNER_PW)
        self.assertEqual((out["shift"], out["button"], out["enter"]), ("1 شريط", "1 علبة", "1 علبة"))
        self.assertEqual(out["good"]["sent"], 4)
        for part in ("half_box", "half_strip"):
            self.assertEqual(out[part]["sent"], "1.5", out)                       # as it was typed: the server refuses it
            self.assertNotIn("قيمة المرتجع", out[part]["said"], out)
