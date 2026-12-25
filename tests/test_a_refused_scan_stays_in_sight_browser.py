"""What a scan did not put on the invoice stays in sight until he closes it (the assistants' day at the counter, 24/12/2026).

Three boxes scanned one after another, the middle one expired: its answer was wiped by the next scan, two were on the bill and three in the bag.
And the Enter of the next box closed the legal warning unread, with that box on no invoice. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

#        name, code, days to its expiry, how many are left, active ingredient
BOXES = (("Zentrovex 20mg 20 tab", "6220000000017", 400, 20, None), ("Corvanol 5mg 30 tab", "6220000000048", 400, 20, None), ("Lapsodrin 10mg 20 tab", "6220000000024", -40, 5, None),
         ("Emptazol 40mg 14 cap", "6220000000031", 300, 0, None), ("Stopexil 5mg 10 tab", "6220000000062", 300, 5, None), ("Pregalin 75mg 20 cap", "6220000000055", 300, 9, "pregabalin"))

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  p.on('dialog', (d) => d.accept());
  const out = { errors: [] }; p.on('pageerror', (e) => out.errors.push(e.message));
  await p.addInitScript(() => { window.notes = 0; const start = OscillatorNode.prototype.start; OscillatorNode.prototype.start = function (...a) { window.notes += 1; return start.apply(this, a); }; });
  await p.goto(base + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ');
  const scan = async (code) => { await p.keyboard.type(code, { delay: 4 }); await p.keyboard.press('Enter'); await p.waitForTimeout(700); };
  const missed = () => p.evaluate(() => [...document.querySelectorAll('#posMissed p')].map((x) => x.innerText.replace(/\s+/g, ' ').trim()));
  const bill = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].filter((r) => r.querySelector('[data-rm]')).map((r) => r.querySelector('.name-line b').innerText.split(' ')[0]).sort());
  const toast = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? t.innerText : ''; });
  const [good, other, expired, finished, stopped, legal] = ['6220000000017', '6220000000048', '6220000000024', '6220000000031', '6220000000062', '6220000000055'];
  await p.focus('#posQ'); await scan(good); await scan(expired); out.sound = await p.evaluate(() => window.notes); await scan(other); out.expired = await missed();
  // the cursor in another box, as after a discount: the same
  await p.focus('#posInvDisc'); await scan(finished); await scan(stopped); await scan('6229999999990'); await scan(finished); out.all = await missed(); out.bill = await bill();
  out.fits = await p.evaluate(() => { const box = document.querySelector('#posMissed').getBoundingClientRect(), bill = document.querySelector('#posCart').getBoundingClientRect(); return box.bottom <= bill.top + 1 && bill.bottom <= innerHeight; });
  await p.keyboard.press('F9'); await p.waitForTimeout(900); out.said = await toast(); out.kept = await bill();
  await p.keyboard.press('Escape'); await p.click('#posMissed [data-seen]'); out.closed = await missed(); out.cursor = await p.evaluate(() => document.activeElement.id);
  await p.keyboard.press('F9'); await p.waitForFunction(() => !document.querySelector('#posCart [data-rm]'), null, { timeout: 8000 }); await p.waitForTimeout(500); out.sold = await missed();
  // on the invoice after all: its line goes by itself (the stock came, the same box again)
  await p.focus('#posQ'); await scan(finished); out.before = await missed();
  await p.evaluate(async () => { await fetch('/api/test-stock', { method: 'POST' }); }); await p.waitForTimeout(400); await scan(finished); out.came = { missed: await missed(), bill: await bill() };
  // another invoice is in front of him: waited for by its tab, for on a slow machine it comes later than any fixed wait
  const shown = () => p.evaluate(() => document.querySelector('.tab.on').dataset.tab), leaves = (id) => p.waitForFunction((x) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab && t.dataset.tab !== x; }, id);
  const cancel = async () => { const gone = await shown(); await p.keyboard.press('Control+Delete'); await leaves(gone); await p.waitForTimeout(700); };
  await cancel();
  // refused after he had opened the next customer's invoice: the line waits on the invoice the box was scanned on
  const first = await shown(), slow = async (r) => { await leaves(first); await new Promise((ok) => setTimeout(ok, 300)); await r.continue(); };
  await p.route('**/api/items?**', slow); await p.focus('#posQ'); await p.keyboard.type(expired, { delay: 4 }); await p.keyboard.press('Enter'); await p.keyboard.press('Insert'); await leaves(first); await p.waitForTimeout(1100);
  out.next = { missed: await missed(), said: await toast() }; await p.unroute('**/api/items?**', slow); await p.click(`[data-tab="${first}"]`); await p.waitForTimeout(600); out.back = await missed();
  // an expired box and a good one of the same item, each by its square code: the good one is on the invoice, and what is said of the other stays. Then one code on
  // two items: his choice of one of them ends its line
  await cancel(); await p.focus('#posQ'); await scan(process.argv[4]); out.lots = [await missed()]; await scan(process.argv[5]); out.lots.push(await missed(), await bill());
  await cancel(); await p.focus('#posQ'); await scan(process.argv[6]); out.twins = [await missed()]; await p.click('#posRes [data-add]'); await p.waitForSelector('#posCart [data-rm]'); await p.waitForTimeout(300); out.twins.push(await missed());
  await cancel();
  // the legal warning, and the next box behind it
  await p.focus('#posQ'); await scan(legal); await p.waitForSelector('#regDlg[open]'); await scan(good); out.warned = { open: await p.locator('#regDlg[open]').count(), bill: await bill() };
  await p.keyboard.press('Enter'); await p.waitForFunction(() => !document.querySelector('#regDlg[open]')); await p.waitForTimeout(800); out.read = await bill();
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestARefusedScan(APICase):
    def stock(self, item, qty, days):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=days)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))

    def test_it_stays_until_he_closes_it(self):
        self.items = {}
        for name, code, days, qty, ingredient in BOXES:
            item = self.items[name.split()[0]] = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 3000, "active_ingredient": ingredient}, barcodes=[code], force=True)
            if qty:
                self.stock(item, qty, days)
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (self.items["Stopexil"],))
        CashDrawer(self.db).open(self.ctx, 0)
        # one item in two lots, one of them expired, each with its square code; and one barcode on two items
        lots, day = cat.create_item(self.db, self.ctx, {"name_en": "Lotarex 5mg 20 tab", "pack_size": 1, "public_price": 3000}, barcodes=["6220000000086"], force=True), lambda n: local_today() + timedelta(days=n)
        self.square = []
        for batch, days in (("OLD1", -40), ("NEW1", 400)):
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, lots, batch, day(days).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=lots, qty_delta=4, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            self.square.append(f"010{'6220000000086'}17{day(days):%y%m%d}10{batch}")
        twins = [cat.create_item(self.db, self.ctx, {"name_en": f"Twinadol {n}mg 20 tab", "pack_size": 1, "public_price": 3000}, barcodes=["6220000000079"] if n == 5 else [], force=True) for n in (5, 10)]
        for item in twins:
            self.stock(item, 5, 300)
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, barcode, item_id) VALUES (?,?,?)", (self.ctx.org_id, "06220000000079", twins[1]))      # the same number, written with its fourteen digits

        # what comes from the supplier while the screen is open: asked for by the script in its own moment
        app, arrived = self.app, []

        async def with_stock(scope, receive, send):
            if scope["type"] == "http" and scope["path"] == "/api/test-stock":
                arrived.append(self.stock(self.items["Emptazol"], 3, 300))
                await send({"type": "http.response.start", "status": 204, "headers": []})
                return await send({"type": "http.response.body", "body": b""})
            return await app(scope, receive, send)

        self.app = with_stock
        try:
            out = run_node(self, SCRIPT, "owner", OWNER_PW, *self.square, "06220000000079")
        finally:
            self.app = app
        self.assertEqual((out["errors"], len(arrived)), ([], 1))
        self.assertGreater(out["sound"], 0)                                     # heard: his eyes are on the boxes
        self.assertEqual(len(out["expired"]), 1)
        self.assertIn("LAPSODRIN 10MG 20 TAB — منتهية الصلاحية لا تُباع", out["expired"][0])
        why = {"LAPSODRIN": "منتهية الصلاحية لا تُباع", "EMPTAZOL": "رصيده في البرنامج صفر", "STOPEXIL": "الصنف موقوف", "6229999999990": "الكود غير مسجل على أي صنف"}
        self.assertEqual(len(out["all"]), 4, out["all"])                        # the finished one was scanned twice: one line
        for name, words in why.items():
            self.assertEqual(sum(name in line and words in line for line in out["all"]), 1, (name, out["all"]))
        self.assertTrue(out["fits"])
        self.assertEqual((out["bill"], out["kept"]), (["CORVANOL", "ZENTROVEX"],) * 2)
        self.assertIn("لم يتم البيع — لم يُضف إلى الفاتورة:", out["said"])         # said once, by name; the second press sells
        for name in ("LAPSODRIN", "EMPTAZOL", "STOPEXIL"):
            self.assertIn(name, out["said"])
        self.assertEqual((len(out["closed"]), out["cursor"], out["sold"]), (3, "posQ", []))
        self.assertEqual((len(out["before"]), out["came"]), (1, {"missed": [], "bill": ["EMPTAZOL"]}))
        self.assertEqual((out["next"]["missed"], len(out["back"])), ([], 1))
        self.assertIn("لم يُضف إلى الفاتورة السابقة", out["next"]["said"])
        self.assertIn("LAPSODRIN 10MG 20 TAB — منتهية الصلاحية لا تُباع", out["back"][0])
        self.assertEqual((len(out["lots"][0]), out["lots"][1], out["lots"][2]), (1, out["lots"][0], ["LOTAREX"]))
        self.assertIn("LOTAREX", out["lots"][0][0])
        self.assertEqual((len(out["twins"][0]), out["twins"][1]), (1, []), out["twins"])
        self.assertIn("الكود على أكثر من صنف", out["twins"][0][0])
        self.assertEqual((out["warned"], out["read"]), ({"open": 1, "bill": ["PREGALIN"]}, ["PREGALIN", "ZENTROVEX"]))
