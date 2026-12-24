"""What ran out, at the sale (his note of 21/12/2026, and the two testers' day at the counter, 23/12): the item he names is on the screen at once though there is
none of it, with its last price and the expiry of its last box, and one press writes it on the shortages. Invented data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.catalog.last_price import last_price
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import H, APICase

TODAY = local_today()
PW = "Staff-Pass-2026"


class Ran(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)
        self.out = cat.create_item(self.db, self.ctx, {"name_en": "Zanfinish 10mg Tab", "public_price": 4500})
        self.other = cat.create_item(self.db, self.ctx, {"name_en": "Neozanfinish 20mg Tab", "public_price": 6000})
        self.http_login()

    def move(self, item, qty, days, *, owner="pharmacy", batch="B1", kind="purchase"):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, batch, (TODAY + timedelta(days=days)).isoformat(), owner=owner)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type=kind, unit_cost=None if qty < 0 else Decimal("5"))

    def find(self, q, **more):
        sale = self.c.post("/api/sales", headers=H, json={}).json()["id"]
        return self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": "only", "sale": sale, **more}, headers=H).json()


class TestTheNamedItem(Ran):
    def test_it_is_shown_alone_with_no_other_press(self):
        got = self.find("zanfinish")
        self.assertEqual((got["gone"]["id"], got["items"], got["hidden_no_stock"]), (self.out, [], 1))      # the other one that holds the name has none either
        self.assertEqual(got["gone"]["last_price"]["price"], 4500)
        self.move(self.other, 3, 300)
        got = self.find("zanfinish")
        self.assertEqual((got["gone"]["id"], [r["id"] for r in got["items"]]), (self.out, [self.other]))
        self.move(self.out, 1, 300)
        self.assertIsNone(self.find("zanfinish")["gone"])

    def test_the_expiry_of_the_last_box(self):
        self.assertIsNone(last_price(self.db, self.ctx.org_id, self.out, 4500)["last_expiry"])
        self.move(self.out, 1, 100, batch="NEAR")
        self.move(self.out, 1, 500, batch="FAR")
        self.move(self.out, -1, 500, batch="FAR", kind="sale")
        self.move(self.out, -1, 100, batch="NEAR", kind="sale")                # the last box he had in his hand
        self.assertEqual(last_price(self.db, self.ctx.org_id, self.out, 4500)["last_expiry"], (TODAY + timedelta(days=100)).isoformat())
        self.move(self.out, 1, 700, batch="H", owner="hospital")
        self.assertEqual([last_price(self.db, self.ctx.org_id, self.out, 4500, s)["last_expiry"] for s in ("pharmacy", "hospital")],
                         [(TODAY + timedelta(days=d)).isoformat() for d in (100, 700)])
        self.assertIsNone(last_price(self.db, "other", self.out, 4500)["last_expiry"])


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1), b = await chromium.launch(), out = {};
  for (const [name, size, more] of [['pc', { width: 1366, height: 768 }, {}], ['phone', { width: 390, height: 844 }, { hasTouch: true, isMobile: true }]]) {
    const ctx = await b.newContext({ viewport: size, ...more }), p = await ctx.newPage(), o = out[name] = { errors: [] }; p.on('pageerror', (e) => o.errors.push(e.message));
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ username: u, password: w }) }); const { organization, user } = await (await fetch('/api/me')).json();
      localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ');
    const term = name === 'pc' ? 'zanfinish' : 'zanmobile';
    await p.type('#posQ', term); await p.waitForSelector('#posRes .res'); await p.waitForTimeout(200);
    o.text = (await p.evaluate(() => document.querySelector('#posRes').innerText)).replace(/\s+/g, ' ');
    o.enter = await p.evaluate(() => document.querySelectorAll('#posRes .res.on').length);
    const press = await p.$('#posRes [data-short]'); o.press = !!press;
    if (press) { o.fits = await press.evaluate((x) => { const r = x.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; });
      await press.click(); await p.waitForFunction(() => !document.querySelector('#posRes [data-short]')); o.after = (await p.evaluate(() => document.querySelector('#posRes .res').innerText)).replace(/\s+/g, ' ');
      o.focus = await p.evaluate(() => document.activeElement?.id); }
    await ctx.close();
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestAtTheCounter(Ran):
    def setUp(self):
        super().setUp()
        self.phone = cat.create_item(self.db, self.ctx, {"name_en": "Zanmobile 5mg Cap", "public_price": 3000})
        for item, days in ((self.out, 100), (self.phone, 40)):
            self.move(item, 1, days)
            self.move(item, -1, days, kind="sale")

    def short(self, item):
        return self.db.one("SELECT shortage_at FROM items WHERE id=?", (item,))["shortage_at"]

    def test_one_press_and_it_is_on_the_shortages(self):
        o = run_node(self, SCRIPT, "owner", OWNER_PW)
        last = {self.out: TODAY + timedelta(days=100), self.phone: TODAY + timedelta(days=40)}
        for name, item, price in (("pc", self.out, "45.00"), ("phone", self.phone, "30.00")):
            s = o[name]
            self.assertEqual((s["errors"], s["enter"], s["press"], s["fits"]), ([], 0, True, True), s)
            self.assertIn(f"آخر سعر: {price} ج", s["text"])
            self.assertIn(f"آخر صلاحية {last[item]:%m/%Y}", s["text"])
            self.assertIn("ليس منه ما يُباع الآن", s["text"])
            self.assertNotIn("لبيع صنف آخر من النتائج", s["text"])                # there is no other in the answers
            self.assertIn("في النواقص", s["after"])
            self.assertEqual(self.short(item), TODAY.isoformat())
        self.assertEqual(o["pc"]["focus"], "posQ")

    def test_not_for_whoever_may_not_write_on_items(self):
        people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد تجربة", password=PW, role_code="assistant")
        o = run_node(self, SCRIPT, "asst1", PW)
        self.assertEqual([(s["errors"], s["press"]) for s in o.values()], [([], False)] * 2)
        self.assertIn("ليس منه ما يُباع الآن", o["pc"]["text"])
