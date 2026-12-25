"""What the sale screen knew and did not say (the testers' second day at the counter, 24/12/2026): more kinds of a name than the eight it shows, boxes of the
item on the shelf at another price than the line's, that the invoice he closes is open on his other device; and on a phone the strength itself, when a
note stood beside the name («2.5 MG» was read «…5 MG»). Every name is invented."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

KINDS = ("infant supp", "cold flu 20 tab", "extra 24 tab", "night 10 tab", "baby drops", "infant syrup", "child syrup", "joint 24 tab", "sinus 20 tab", "women 20 tab", "plain 24 tab", "soluble 12 eff")


class Shelf(APICase):
    def setUp(self):
        super().setUp()
        self.kinds = {k: self.item(f"Panadexa {k}") for k in KINDS}
        self.item("Panadexa forte 24 tab", qty=0)                                   # finished: counted with the finished ones, never as «more»
        self.item("Pandora hand cream")
        self.two = self.item("Lodexan 2% syrup", price=4500, days=200, qty=3)
        self.stock(self.two, 10, 600, "NEW", 5200)
        CashDrawer(self.db).open(self.ctx, 0)
        self.http_login()

    def item(self, name, *, price=3000, days=400, qty=5, **more):
        item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": price, **more}, force=True)
        if qty:
            self.stock(item, qty, days, "B1", price)
        return item

    def stock(self, item, qty, days, batch, price):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, batch, (local_today() + timedelta(days=days)).isoformat(), public_price=price)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))


class TestTheServerSaysIt(Shelf):
    def test_how_many_more_of_the_name(self):
        find = lambda q, limit: self.c.get("/api/items", params={"q": q, "limit": limit, "meta": 1, "stock": "only"}, headers=H).json()      # noqa: E731
        got = find("panadexa", 8)
        self.assertEqual((len(got["items"]), got["more"], got["hidden_no_stock"]), (8, 4, 1))
        got = find("panadexa", 60)
        self.assertEqual((len(got["items"]), got["more"]), (12, 0))
        self.assertEqual(find("panadexa extra", 8)["more"], 0)
        got = self.c.get("/api/items", params={"q": "panadexa", "limit": 8, "meta": 1, "stock": "first"}, headers=H).json()      # «اعرض كمان» is on: the finished one is no «more»
        self.assertEqual((len(got["items"]), got["more"]), (8, 4))
        self.assertEqual(find("panadexa 24", 2)["more"], 1)                          # three hold the number he typed
        for name in ("Zinadexol 10mg 20 tab", "Levozinadexol 5mg 20 tab"):
            self.item(name)
        got = [find("zinadexol", n) for n in (1, 8)]                                 # another medicine whose name holds the one he typed is a guess, and no «more» of it
        self.assertEqual([(len(g["items"]), g["more"]) for g in got], [(1, 0), (2, 0)])
        with self.db.transaction():                                                 # the last of them is stopped, with its stock on the shelf: it cannot be sold, so it is not promised
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (find("panadexa", 60)["items"][-1]["id"],))
        self.assertEqual(find("panadexa", 8)["more"], 3)

    def test_the_other_price_on_the_shelf(self):
        s = Sales(self.db)
        sid = s.create(self.ctx)
        line = lambda: next(x for x in s.get(self.ctx, sid)["lines"] if x["item_id"] == self.two)      # noqa: E731
        s.add_line(self.ctx, sid, self.two, packs=1)
        self.assertEqual(line()["other_prices"], [{"price": 5200, "qty": 10}])
        self.stock(self.two, 4, 700, "NEWER", 5200)                                  # two lots at that price: what stands of both
        self.assertEqual(line()["other_prices"], [{"price": 5200, "qty": 14}])
        s.update_line(self.ctx, sid, line()["id"], price=5200, price_note="السعر الجديد على العلبة")      # changed by hand for this line: the shelf still has two prices
        self.assertEqual(line()["other_prices"], [{"price": 5200, "qty": 14}])
        s.update_line(self.ctx, sid, line()["id"], price=None)
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"inventory.read"})      # who may not read the stock is told the price, and not how much stands there
        self.assertEqual([x["other_prices"] for x in s.get(blind, sid)["lines"]], [[{"price": 5200}]])
        s.update_line(self.ctx, sid, line()["id"], qty_base=4)                      # three of the old and one of the new: both prices are on the line
        self.assertNotIn("other_prices", line())
        packed = self.item("Lodexan 20mg 3x10 tab", price=9000, days=200, qty=6, pack_size=3, base_unit_name="شريط")      # and of a box of strips, what a strip of the other costs too
        self.stock(packed, 6, 600, "NEW", 12000)
        s.add_line(self.ctx, sid, packed, units=1)
        self.assertEqual(next(x for x in s.get(self.ctx, sid)["lines"] if x["item_id"] == packed)["other_prices"], [{"price": 12000, "unit": 4000, "qty": 6}])
        s.add_line(self.ctx, sid, self.kinds["plain 24 tab"], packs=1)
        self.assertTrue(all("other_prices" not in x for x in s.get(self.ctx, sid)["lines"] if x["item_id"] != packed))


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [], asked: [] }; p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => { out.asked.push(d.message()); d.dismiss(); });
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
  const rows = () => p.locator('#posRes .res').count(), marked = () => p.evaluate(() => document.querySelector('#posRes .res.on .grow > b')?.innerText.trim());
  await p.keyboard.type('panadexa', { delay: 30 }); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 8);
  out.foot = (await p.innerText('#posRes .res-more')).replace(/\s+/g, ' ').trim();
  out.seen = await p.evaluate(() => { const m = document.querySelector('.res-more').getBoundingClientRect(), r = document.querySelector('#posRes').getBoundingClientRect(); return m.bottom <= Math.min(r.bottom, innerHeight) + 1 && m.top >= r.top; });
  for (let i = 0; i < 7; i++) await p.keyboard.press('ArrowDown'); out.eighth = await marked();
  await p.keyboard.press('ArrowDown'); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 12); await p.waitForTimeout(100); out.ninth = await marked(); out.foot_after = await p.locator('#posRes .res-more').count();
  await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-rm]'); out.sold = await p.innerText('#posCart .name-line b');
  await p.keyboard.type('panadexa', { delay: 30 }); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 8); await p.click('#posMore'); await p.waitForFunction(() => document.querySelectorAll('#posRes .res').length === 12); out.cursor = await p.evaluate(() => document.activeElement.id);
  await p.keyboard.press('Escape'); await p.keyboard.type('lodexan', { delay: 30 }); await p.waitForSelector('#posRes .res'); await p.keyboard.press('Enter'); await p.waitForFunction(() => document.querySelector('#posCart .price-or'));
  out.price = (await p.evaluate(() => document.querySelector('#posCart .price-or').closest('td').innerText)).replace(/\s+/g, ' ').trim(); out.strip = (await p.evaluate(() => document.querySelector('#posCart .other-price').innerText)).replace(/\s+/g, ' ').trim();
  out.height = await p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].map((r) => Math.round(r.querySelector('.c-price').getBoundingClientRect().height)));
  // an invoice of his on another device: the tab's ✕ says that somebody may be working on it
  await p.evaluate(async () => { const h = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm', 'X-Device': 'the-other-one' }; const s = await (await fetch('/api/sales', { method: 'POST', headers: h, body: '{}' })).json();
    const items = await (await fetch('/api/items?q=pandora')).json(); await fetch(`/api/sales/${s.id}/lines`, { method: 'POST', headers: h, body: JSON.stringify({ item_id: items[0].id, packs: 1, units: 0 }) }); });
  // a phone, with a mark of the law and a note on the line: they stand under the name, and its strength is whole
  await p.keyboard.type('tramadexol', { delay: 30 }); await p.waitForSelector('#posRes .res.on'); await p.keyboard.press('Enter'); await p.waitForFunction(() => /TRAMADEXOL/.test(document.querySelector('#posCart tbody').innerText)); await p.evaluate(() => document.querySelectorAll('dialog[open]').forEach((d) => d.close()));
  out.phone = [];
  for (const [w, h] of [[390, 844], [360, 800]]) { await p.setViewportSize({ width: w, height: h }); await p.waitForTimeout(300); out.phone.push(...await p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].map((r) => {
    const box = r.querySelector('.name-line').getBoundingClientRect(), en = r.querySelector('.name-line b bdi, .name-line b > *') || r.querySelector('.name-line b'), t = document.createRange(); t.selectNodeContents(en); const whole = [...t.getClientRects()].every((x) => x.left >= box.left - 1 && x.right <= box.right + 1 && x.bottom <= box.bottom + 3);
    const total = r.querySelector('.c-total b').getBoundingClientRect(), exp = r.querySelector('.c-exp .badge').getBoundingClientRect(); return { name: en.innerText.trim(), whole, apart: total.right <= exp.left + 1 }; }))); }
  await p.setViewportSize({ width: 1366, height: 768 });
  // a strip, and then a box, of an item that stands there at two prices: each beside the other of its own kind
  const priced = async (name, keys) => { await p.keyboard.type(name, { delay: 30 }); await p.waitForSelector('#posRes .res.on'); await p.keyboard.press(keys); await p.waitForFunction((n) => document.querySelector('#posCart .just-added')?.innerText.includes(n), name.split(' ')[0].toUpperCase()); await p.waitForTimeout(150);
    return p.evaluate(() => { const r = document.querySelector('#posCart .just-added'); return [r.querySelector('.price-or').closest('td').innerText, r.querySelector('.other-price').innerText].map((t) => t.replace(/\s+/g, ' ').trim()); }); };
  out.a_strip = await priced('stripodex', 'Shift+Enter'); out.a_box = await priced('boxodex', 'Enter');
  // a name of more than sixty on the shelf: sixty more each time he asks, until none is left to ask for
  await p.keyboard.type('manykind', { delay: 30 }); await p.waitForSelector('#posMore'); out.many = [await rows()]; for (let i = 0; i < 2; i++) { const n = await rows(); await p.click('#posMore'); await p.waitForFunction((n) => document.querySelectorAll('#posRes .res').length > n, n, { timeout: 5000 }).catch(() => {}); out.many.push(await rows()); } out.many.push(await p.locator('#posMore').count()); await p.keyboard.press('Escape');
  await p.reload(); await p.waitForFunction(() => document.querySelectorAll('[data-tab]').length === 2); await p.waitForTimeout(400); out.asked.length = 0;
  for (const x of await p.$$('[data-close]')) await x.click();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreenSaysIt(Shelf):
    def test_at_the_counter_and_on_a_phone(self):
        self.item("Tramadexol 2.5 MG 20 CAP", rx_required=1, misuse_risk=1, sale_note="اسأل عن الحساسية أولًا")
        for name in ("Stripodex 20mg 3x10 tab", "Boxodex 20mg 3x10 tab"):
            self.stock(self.item(name, price=9000, days=200, qty=6, pack_size=3, base_unit_name="شريط"), 7, 600, "NEW", 12000)
        for n in range(70):
            self.item(f"Manykind {n + 1:02}mg 20 tab", qty=1)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertEqual((out["foot"], out["seen"]), ("4 صنف آخر بهذا الاسم على الرف — اعرضهم", True))
        self.assertTrue(out["eighth"] != out["ninth"] and out["ninth"].startswith("PANADEXA"), out)
        self.assertEqual((out["sold"].strip(), out["foot_after"], out["cursor"]), (out["ninth"], 0, "posQ"))
        self.assertEqual(out["price"], "45.00 أو 52.00")
        self.assertEqual(out["strip"], "⚠ 10 وحدة بسعر 52.00 على الرف: راجع السعر المكتوب على العلبة")
        self.assertEqual(len(set(out["height"])), 1, out["height"])                  # a second price makes no row higher
        self.assertEqual(out["a_strip"], ["30.00 أو 40.00", "⚠ 2 علبة + 1 شريط بسعر 120.00 للعلبة على الرف: راجع السعر المكتوب على العلبة"])
        self.assertEqual(out["a_box"], ["90.00 أو 120.00", "⚠ 2 علبة + 1 شريط بسعر 120.00 للعلبة على الرف: راجع السعر المكتوب على العلبة"])
        self.assertEqual(out["many"], [8, 60, 70, 0])
        self.assertEqual(len(out["phone"]), 6)
        for row in out["phone"]:
            self.assertEqual((row["whole"], row["apart"]), (True, True), row)
        self.assertEqual(sorted("جهاز آخر" in words for words in out["asked"]), [False, True], out["asked"])
