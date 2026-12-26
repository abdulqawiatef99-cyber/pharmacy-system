"""A phone 360 px across, the common one, through a day (walked with a thumb, 25/12/2026). The shift and the suppliers were 6 and 13 px wider than the
glass and the whole screen stood askew, its bar cut; the way to the count of the drawer was at 1,008 px; a purchase written by hand opened at what is
written already, the box of its items at 938 px; a supplier of the list was 34 px high; the button of a new invoice stood outside the strip.
Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app import config
from app.catalog import service as catalog
from app.inventory import service as inventory
from app.inventory.counting import Counting
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, written, empty, count] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [], wide: {} };
  const p = await (await b.newContext({ viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true })).newPage(); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  const go = async (hash, ready) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForSelector(ready); await p.waitForTimeout(500); const w = await p.evaluate(() => document.documentElement.scrollWidth); if (w > 360) out.wide[hash.split('/')[1]] = w; };
  // under the thumb: on the glass as it opened, and nothing lies over it
  const free = (...sel) => p.evaluate((all) => all.map((s) => { const el = document.querySelector(s); if (!el?.checkVisibility()) return false; const r = el.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return r.top >= 0 && r.bottom <= innerHeight && !!at && (el.contains(at) || at.contains(el)); }), sel);
  await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#app h1, #app h2');
  // ---- the shift: the way to the count, and two figures in a row
  await go('#/shift', '#shClose'); out.door = await free('#shToCount'); out.row = await p.evaluate(() => { const [a, b2] = document.querySelectorAll('.totals > div'); return a.getBoundingClientRect().top === b2.getBoundingClientRect().top; });
  await p.evaluate(() => document.querySelector('#shClose fieldset').scrollIntoView()); out.frame = await p.evaluate(() => { const r = document.querySelector('#shClose fieldset').getBoundingClientRect(); return r.left >= 0 && r.right <= 360; });
  await go('#/suppliers', '#supNew');
  // ---- the count of the change: a thousand of a note, and no figure is cut; the three coins have one difference beside the three of them
  await go('#/change-count', '#ccForm'); for (const box of await p.locator('[data-cc]').all()) await box.fill('1200');
  out.change = await p.evaluate(() => { const box = document.querySelector('.denoms').parentElement.getBoundingClientRect(), all = [...document.querySelectorAll('.denoms :is(td, th)')].filter((c) => c.innerText.trim()).map((c) => { const r = document.createRange(); r.selectNodeContents(c); return r.getBoundingClientRect(); }), coins = document.querySelector('[data-cc-diff=coins]');
    return [all.filter((r) => r.left < box.left - 1 || r.right > box.right + 1).length, all.length > 20, coins.innerText, Math.round(coins.getBoundingClientRect().height / document.querySelector('[data-cc="25"]').closest('tr').getBoundingClientRect().height)]; });
  // ---- a supplier under a thumb
  await go('#/purchases', '#manForm .spIn'); await p.locator('#manForm .spIn').scrollIntoViewIfNeeded(); await p.tap('#manForm .spIn'); await p.waitForSelector('#manForm .spOpt'); out.option = await p.evaluate(() => document.querySelector('#manForm .spOpt').getBoundingClientRect().height);
  // ---- a purchase by hand opens at the box of its items; one with no supplier at its supplier
  await go('#/purchases/' + written, '#qaQ'); await p.waitForSelector('#pTabs .tab.on'); await p.waitForTimeout(300); out.items = await free('#qaQ', '#qaCam', '#qaQty', '#qaExp', '#qaAdd');
  await go('#/items', '#itTable'); await p.evaluate(() => scrollTo(0, 0)); await go('#/purchases/' + empty, '#qaQ'); out.empty = await p.evaluate(() => scrollY);
  // ---- «back» is where he was, not the box
  await p.goBack(); await p.waitForTimeout(500); await go('#/purchases/' + written, '#qaQ'); await p.evaluate(() => scrollTo(0, 40)); await p.waitForTimeout(100); await go('#/items', '#itTable'); await p.goBack(); await p.waitForSelector('#qaQ'); await p.waitForTimeout(700); out.back = await p.evaluate(() => scrollY);
  // ---- the next customer: his button is in sight with one invoice and with four
  await go('#/pos', '#posQ'); const tabs = () => p.evaluate(() => document.querySelectorAll('.pos-work .tab:not(.add, .pos-book)').length); out.plus = []; const had = await tabs();
  for (let i = 1; i < 5; i++) { out.plus.push(...await free('#tabNew')); await p.tap('#tabNew'); await p.waitForFunction((n) => document.querySelectorAll('.pos-work .tab:not(.add, .pos-book)').length === n, had + i); await p.waitForTimeout(250); }
  out.tab = await free('.pos-work .tab.on', '.pos-work .tab.on .x');
  // ---- a packed item's whole quantity stands in one band: its card is as high as on a wider phone
  await p.tap('#posQ'); await p.keyboard.type('6221043010403'); await p.keyboard.press('Enter'); await p.waitForSelector('#posCart [data-qp]'); await p.waitForTimeout(200); out.card = await p.evaluate(() => document.querySelector('#posCart tbody tr').offsetHeight);
  // ---- a box that is not of this count: its number goes, and he scans the next
  await go('#/counts/' + count, '#cntQ'); await p.fill('#cntQ', '6221043010397'); await p.keyboard.press('Enter'); await p.waitForSelector('#cntSave'); await p.fill('#cntQty', '4'); await p.tap('#cntSave');
  await p.waitForFunction(() => /خارج نطاق/.test(document.querySelector('#toast').innerText)); out.outside = await p.evaluate(() => [document.querySelector('#cntItem').innerHTML, document.querySelector('#cntQ').value, document.activeElement.id]);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestANarrowPhone(APICase):
    def test_a_day_at_360(self):
        item, other = (catalog.create_item(self.db, self.ctx, {"name_en": en, "name_ar": ar, "pack_size": pack, "public_price": 1000}, barcodes=[code])
                       for en, ar, pack, code in (("Phone Item", "", 1, "6221043010397"), ("Counted Item 25 mg 30 tab", "صنف تجربة 25 مجم", 3, "6221043010403")))
        with self.db.transaction():
            for i in (item, other):
                lot = inventory.get_or_create_batch(self.db, self.ctx, i, "B1", (date.today() + timedelta(days=700)).isoformat())
                inventory.post_movement(self.db, self.ctx, item_id=i, qty_delta=50, batch_id=lot, movement_type="purchase", unit_cost=Decimal("2"))
        CashDrawer(self.db).open(self.ctx, 0)
        supplier = catalog.create_supplier(self.db, self.ctx, name="مورد تجربة")
        purchasing = Purchasing(self.db, config.load())
        written, empty = purchasing.create_manual(self.ctx, supplier_id=supplier), purchasing.create_manual(self.ctx)
        count = Counting(self.db).create(self.ctx, title="رف", scope="items", item_ids=[other])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, written, empty, count)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["wide"], {}, "a screen wider than the phone")
        self.assertEqual((out["door"], out["row"], out["frame"]), ([True], True, True), "the shift")
        self.assertEqual(out["change"][:2], [0, True], "a figure of the count of the change is cut")
        self.assertRegex(out["change"][2], r"^\+[\d,]+\.\d\d$")
        self.assertEqual(out["change"][3], 3, "the difference of the three coins is not one cell beside the three of them")
        self.assertGreaterEqual(out["option"], 44)
        self.assertEqual(out["items"], [True] * 5, "the boxes of an item are not on the glass when the purchase opens")
        self.assertEqual((out["empty"], out["back"]), (0, 40), "a purchase with no supplier, and «back»")
        self.assertEqual((out["plus"], out["tab"]), ([True] * 4, [True, True]), "the button of a new invoice, or the mark that closes this one, is out of the strip")
        self.assertLessEqual(out["card"], 140, "the quantity of a packed item takes two bands")
        self.assertEqual(out["outside"], ["", "", "cntQ"])
