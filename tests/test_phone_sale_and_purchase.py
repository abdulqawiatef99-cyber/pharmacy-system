"""A sale and a purchase invoice under a thumb (owner 23/12/2026: the whole system on the phone, sales and purchases).

Found on 23/12 at 390x844 with one invented pharmacy, each one measured below:
- the camera's button was an empty white box: its only content was a symbol that the program takes out of every text;
- a name typed at the sale had its answers in half the width, one of eight in sight;
- after every sale the green card stood in a column of 88px with its buttons at 990px of a screen of 844 that does not scroll;
- a name typed in a purchase invoice had its answers under the ten boxes of the line, behind the totals;
- the bar took 203px of every screen.
A phone's keyboard takes about 300px: what he has to see while he types is above it. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice] = process.argv.slice(1);
  const b = await chromium.launch(), out = {};
  for (const [name, width, height] of [['tall', 390, 844], ['small', 360, 720]]) {
    const ctx = await b.newContext({ viewport: { width, height }, hasTouch: true, isMobile: true });
    const p = await ctx.newPage(), o = out[name] = {};
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    // a control a thumb can press: on the screen, and nothing drawn over its middle
    const hit = (sel, floor = 0) => p.evaluate(([s, f]) => [...document.querySelectorAll(s)].map((el) => {
      const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2, at = document.elementFromPoint(x, y);
      return { text: el.innerText.trim(), w: Math.round(r.width), h: Math.round(r.height), top: Math.round(r.top), bottom: Math.round(r.bottom), over: at && at.outerHTML.slice(0, 160),
               ok: r.width > 0 && r.top >= 0 && r.bottom <= innerHeight - f && !!at && (el === at || el.contains(at) || at.contains(el)) }; }), [sel, floor]);
    // the picture in a button: a drawing of its own size, or letters that are really there
    const drawn = (sel) => p.evaluate((s) => { const el = document.querySelector(s), c = getComputedStyle(el, '::before');
      return c.maskImage !== 'none' && c.content !== 'none' ? parseInt(c.inlineSize) : el.innerText.trim().length * parseInt(getComputedStyle(el).fontSize); }, sel);
    // ---- the bar
    await p.goto(base + '/#/items'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(600);
    o.bar = await p.evaluate(() => Math.round(document.querySelector('#topbar').getBoundingClientRect().height));
    o.barButtons = await hit('#topbar .brand, #navMore > summary, #logout, #helpBtn, #topbar .gs-wrap');
    await p.tap('#navMore > summary'); await p.waitForTimeout(200);
    o.menu = (await hit('#navMore .menu a[data-nav="shift"]'))[0];
    await p.tap('#navMore > summary');
    await p.tap('#gsQ'); await p.waitForTimeout(200);
    o.find = await p.evaluate(() => ({ w: Math.round(document.querySelector('#gsQ').getBoundingClientRect().width), nav: !!document.querySelector('#topbar nav').getClientRects().length }));
    await p.keyboard.type('Probe', { delay: 30 }); await p.waitForSelector('#gsBox a'); await p.evaluate(() => document.activeElement.blur()); await p.waitForTimeout(200);
    o.findKept = (await hit('#gsBox a'))[0];                      // the box stays open under his finger while it holds what he typed
    await p.fill('#gsQ', ''); await p.evaluate(() => document.activeElement.blur()); await p.waitForTimeout(200);
    o.findShut = await p.evaluate(() => !!document.querySelector('#topbar nav').getClientRects().length);
    // ---- the sale
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ'); await p.waitForTimeout(500);
    o.camSale = await drawn('#posCam');
    await p.tap('#posQ'); await p.keyboard.type('Probe', { delay: 30 }); await p.waitForSelector('#posRes .res'); await p.waitForTimeout(600);
    o.answers = await hit('#posRes .res', 300);
    await p.tap('#posRes [data-add]'); await p.waitForSelector('#posCart tbody tr'); await p.waitForTimeout(500);
    await p.tap('#posDone'); await p.waitForSelector('#saleDone'); await p.waitForTimeout(300);
    o.done = await hit('#saleDone button');                       // at once, with the message of the sale on the screen
    // ---- the purchase invoice
    await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaQ'); await p.waitForTimeout(500);
    o.camPurchase = await drawn('#qaCam');
    await p.tap('#qaQ'); await p.keyboard.type('Probe', { delay: 30 }); await p.waitForSelector('#qaRes button'); await p.waitForTimeout(600);
    o.cands = await hit('#qaRes button', 300);
    await p.tap('#qaRes button'); await p.waitForTimeout(900);
    o.boxes = await hit('#qa :is(#qaQty, #qaExp, #qaDisc, #qaNet, #qaBonus, #qaBatch, #qaPrice, #qaAdd)');
    o.wide = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    await ctx.close();
  }
  // the counter keeps its own bar: four parts beside each other, the search as wide as it was
  const p = await b.newPage({ viewport: { width: 1366, height: 768 } });
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForTimeout(400);
  out.desk = await p.evaluate(() => { const w = (s) => Math.round(document.querySelector(s).getBoundingClientRect().width);
    return { brand: document.querySelector('.brand').innerText, find: w('#gsQ'), note: w('#fbBtn'), cam: w('#posCam') }; });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestASaleAndAPurchaseUnderAThumb(APICase):
    out = None

    def setUp(self):
        super().setUp()
        if type(self).out is None:
            type(self).out = self.measure()

    def measure(self):
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=supplier)
        expiry = (date.today() + timedelta(days=730)).isoformat()
        for i in range(8):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Probe Long Item Name {i} 500 mg Tablets", "pack_size": 2,
                                                          "public_price": 1000, "name_ar": f"صنف تجربة باسم طويل {i} أقراص"})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        return run_node(self, SCRIPT, "owner", OWNER_PW, invoice)

    def phones(self):
        return [self.out[name] for name in ("tall", "small")]

    def test_the_cameras_button_has_a_picture_on_both_screens(self):
        for o in self.phones():
            self.assertGreaterEqual(o["camSale"], 20, "the camera's button of the sale is an empty box")
            self.assertGreaterEqual(o["camPurchase"], 20, "the camera's button of the purchase is an empty box")

    def test_the_answers_of_the_sale_have_the_whole_width_above_the_keyboard(self):
        for o in self.phones():
            self.assertGreaterEqual(o["answers"][0]["w"], 330, o["answers"][0])
            self.assertTrue(o["answers"][0]["ok"], o["answers"][0])
        # a long name of two lines, two prices and four buttons each: the second one's name is above the keyboard too
        self.assertLessEqual(self.out["tall"]["answers"][1]["top"], 844 - 300 - 80, self.out["tall"]["answers"][:2])

    def test_the_finished_sale_can_be_printed_from_the_phone(self):
        for o in self.phones():
            self.assertEqual(len(o["done"]), 3, o["done"])
            for button in o["done"]:
                self.assertTrue(button["ok"], button)

    def test_a_name_typed_in_a_purchase_shows_its_answers_at_once(self):
        for o in self.phones():
            self.assertTrue(o["cands"] and o["cands"][0]["ok"], o["cands"][:2])
            self.assertEqual(o["wide"], 0, "the purchase invoice is wider than the phone")
        for box in self.out["tall"]["boxes"]:
            self.assertTrue(box["ok"], (box, "every box of the line and its button stand on one screen"))

    def test_the_bar_is_two_rows_and_every_way_is_in_it(self):
        for o in self.phones():
            self.assertLessEqual(o["bar"], 104, o["bar"])
            for button in o["barButtons"]:
                self.assertTrue(button["ok"] and button["w"] >= 44 and button["h"] >= 44, button)
            self.assertTrue(o["menu"]["ok"], o["menu"])
            self.assertGreaterEqual(o["find"]["w"], 340, "the search opens over the whole row")
            self.assertFalse(o["find"]["nav"], "the search and the screens stand over each other")
            self.assertTrue(o["findKept"]["ok"], "the answers went away with the keyboard")
            self.assertTrue(o["findShut"], "the screens do not come back after the search")

    def test_the_counters_bar_is_as_it_was(self):
        d = self.out["desk"]
        self.assertEqual((d["brand"], d["cam"]), ("منصة الصيدلية", 0), d)
        self.assertTrue(200 <= d["find"] <= 262 and d["note"] > 60, d)
