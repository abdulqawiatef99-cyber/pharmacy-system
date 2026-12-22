"""The camera button on the sale screen: measured, not declared.

A 44px control inside the search row pushed the first invoice line off a 390x650 phone; a floating one sat on the
total and on an invoice row. The button now lives in the action bar, which is already 44px tall, so it costs no
height and covers nothing. This test measures that in a real browser at both sizes: the button's own hit area is
44x44, and it overlaps none of the total (`.sum.due`), no invoice row and not the finish button.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, purchase] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  const measure = () => p.evaluate(() => {
    const bookSize = () => { const r = document.querySelector('#posBook').getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; };
    const btn = document.querySelector('#posCam');
    if (!btn) return { missing: true };
    const b = btn.getBoundingClientRect();
    // not rendered at all (display: none above 700px): hidden means it covers nothing
    if (!b.width || !b.height) return { hidden: true, book: bookSize(), onTotal: 0, onRow: 0, onDone: 0 };
    const overlap = (el) => {
      const r = el.getBoundingClientRect();
      const w = Math.min(b.right, r.right) - Math.max(b.left, r.left);
      const h = Math.min(b.bottom, r.bottom) - Math.max(b.top, r.top);
      return w > 0 && h > 0 ? Math.round(w * h) : 0;
    };
    const rows = [...document.querySelectorAll('table.cart tbody tr')];
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return {
      width: Math.round(b.width), height: Math.round(b.height),
      ownHitArea: !!hit && btn.contains(hit),
      hit: hit ? (hit.id || hit.className || hit.tagName) : null,
      field: Math.round(document.querySelector('#posQ').getBoundingClientRect().width),
      book: bookSize(), bookInTabs: !!document.querySelector('#posBook').closest('.tabs'),
      onTotal: overlap(document.querySelector('.sum.due')),
      onRow: Math.max(0, ...rows.map(overlap)),
      onDone: overlap(document.querySelector('#posDone')),
      visibleRows: rows.filter((row) => {
        const r = row.getBoundingClientRect();
        return r.top >= 0 && r.bottom <= innerHeight && r.height > 0;
      }).length,
    };
  });
  const out = {};
  for (const [name, width, height] of [['phone', 390, 650], ['desk', 1280, 1024]]) {
    await p.setViewportSize({ width, height });
    await p.goto(base + '/#/pos');
    await p.waitForSelector('table.cart tbody tr');
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    if (process.env.SHOT_DIR) await p.screenshot({ path: `${process.env.SHOT_DIR}/${name}.png` });
    out[name] = await measure();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCameraButtonLayout(APICase):
    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        sale.create(self.ctx)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        self.purchase_id = purchase.create_manual(self.ctx, supplier_id=supplier)
        expiry = (date.today() + timedelta(days=730)).isoformat()
        for i in range(12):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Camera Item {i:02}", "pack_size": 2,
                                                            "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
        self.out = run_node(self, SCRIPT, "owner", OWNER_PW, self.purchase_id, "sale")

    def check(self, name):
        o = self.out[name]
        self.assertFalse(o.get("missing"), o)
        self.assertEqual(o["width"], 44, o)          # measured, not declared
        self.assertEqual(o["height"], 44, o)
        self.assertTrue(o["ownHitArea"], o)          # the thumb reaches it and nothing sits on top
        self.assertEqual(o["onTotal"], 0, o)         # the cashier reads the total
        self.assertEqual(o["onRow"], 0, o)           # and the invoice row
        self.assertEqual(o["onDone"], 0, o)          # and the finish button
        self.assertGreater(o["visibleRows"], 0, o)   # and the list still shows lines

    def test_the_button_measures_44_and_covers_nothing_on_a_phone(self):
        self.check("phone")

    def test_the_phone_field_stays_wide_enough_beside_the_camera(self):
        """With the shortage book's button in the same row the field was 82px: on a phone the button stands on the
        invoice tabs row, and stays beside the field on the counter's screen."""
        self.assertGreaterEqual(self.out["phone"]["field"], 125, self.out["phone"])
        self.assertTrue(self.out["phone"]["bookInTabs"], self.out["phone"])
        self.assertGreaterEqual(self.out["phone"]["book"][1], 44, self.out["phone"])
        self.assertGreater(self.out["desk"]["book"][0], 0)

    def test_the_button_is_not_on_the_counter_screen_at_all(self):
        """The counter PC has a hardware scanner and a cashier who knows that screen: the camera is for the phone
        only (plan, section 6). Not rendered means it covers nothing."""
        o = self.out["desk"]
        self.assertTrue(o.get("hidden"), o)
        self.assertEqual(o["onTotal"], 0, o)
        self.assertEqual(o["onRow"], 0, o)
        self.assertEqual(o["onDone"], 0, o)


RELEASE_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, purchase] = process.argv.slice(1);
  const b = await chromium.launch({ args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
  const p = await b.newPage();
  await p.addInitScript(() => {
    const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      let stream;
      try { stream = await real(constraints); } catch (err) { window.__camErr = String(err); throw err; }
      window.__cam = stream;
      await new Promise((done) => setTimeout(done, 600));
      return stream;
    };
  });
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' },
      body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  // the browser answers the camera request late, the way a phone does the first time: the card is closed while
  // the permission question is still open
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.setViewportSize({ width: 390, height: 650 });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posCam');
  await p.click('#posCam');
  await p.waitForSelector('dialog.scan-dialog');
  await p.click('dialog.scan-dialog [data-stop]');          // closed before the permission answer arrives
  await p.waitForTimeout(1200);
  const out = await p.evaluate(() => ({
    dialogGone: !document.querySelector('dialog.scan-dialog'),
    tracks: window.__cam ? window.__cam.getTracks().map((t) => t.readyState) : ['no stream at all'],
    err: window.__camErr || null,
  }));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheCameraIsReleased(APICase):
    """A card closed while the browser is still asking for the camera must not leave the camera on: the phone's
    camera light stays lit and the battery drains with nothing on the screen."""

    def test_closing_the_card_before_the_permission_answers_stops_the_camera(self):
        sale = Sales(self.db)
        sale.create(self.ctx)
        out = run_node(self, RELEASE_SCRIPT, "owner", OWNER_PW, "none", "sale")
        self.assertTrue(out["dialogGone"], out)
        self.assertTrue(out["tracks"], out)
        self.assertEqual(set(out["tracks"]), {"ended"}, out)
