"""One box after another before the phone's camera (owner 23/12/2026), in Chromium with a made-up camera: a small film of
codes that this test draws, 640x360, nothing of it kept in the repository.

The sale: the card stays open over what stands above the invoice; every box makes its line, the same box held for a second
and a half is one, shown again it is a second one; the name and the price are written on the picture, with a sound; a code
that is on no item closes the card, and the screen says so. The purchase invoice: the card steps aside while the boxes of
the line are filled and comes back by itself after the line, and the next code goes to the invoice as it is then."""
import io
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

A, B, UNKNOWN = "2991000000016", "2991000000023", "2991000000030"
LEFT = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
FIRST = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def ean13(code: str) -> str:
    swap = str.maketrans("01", "10")
    right = [c.translate(swap) for c in LEFT]
    half = "".join(LEFT[int(d)] if p == "L" else right[int(d)][::-1] for p, d in zip(FIRST[int(code[0])], code[1:7]))
    return "101" + half + "01010" + "".join(right[int(d)] for d in code[7:]) + "101"


def picture(code: str | None) -> bytes:
    from PIL import Image, ImageDraw
    im = Image.new("L", (640, 360), 200)
    if code:
        bars, m = ean13(code), 3
        x = (640 - len(bars) * m) // 2
        d = ImageDraw.Draw(im)
        d.rectangle((x - 40, 90, 640 - x + 40, 270), fill=255)
        for i, bar in enumerate(bars):
            if bar == "1":
                d.rectangle((x + i * m, 110, x + i * m + m - 1, 250), fill=0)
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=85)
    return out.getvalue()


def film(path, steps) -> str:
    """[(code or None, frames)] at thirty frames a second."""
    with open(path, "wb") as f:
        for code, frames in steps:
            f.write(picture(code) * frames)
    return str(path)


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, film, where, invoice] = process.argv.slice(1);
  const b = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--use-file-for-fake-video-capture=' + film] });
  const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const p = await ctx.newPage(), out = {};
  await p.addInitScript(() => {               // the sound and the light of a phone, written down
    window.__beeps = []; window.__light = []; window.__read = 0;
    navigator.vibrate = (x) => { if (x === 30) window.__read += 1; return true; };       // 30: a code was read
    const make = AudioContext.prototype.createOscillator;
    AudioContext.prototype.createOscillator = function () { const o = make.call(this), start = o.start.bind(o);
      o.start = (t) => { window.__beeps.push(Math.round(o.frequency.value)); return start(t); }; return o; };
    const can = MediaStreamTrack.prototype.getCapabilities;
    MediaStreamTrack.prototype.getCapabilities = function () { return { ...can.call(this), torch: true }; };
    MediaStreamTrack.prototype.applyConstraints = async function (c) { window.__light.push(c.advanced[0].torch); };
  });
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  const until = (fn, arg) => p.waitForFunction(fn, arg, { timeout: 45000, polling: 50 });
  const last = () => p.evaluate(() => document.querySelector('dialog.scan-dialog [data-last]').innerText.replace(/\s+/g, ' ').trim());
  if (where === 'pays at once') {                 // two boxes read, and «إتمام البيع» before the first of them was answered
    await p.route((u) => u.pathname === '/api/items' && u.searchParams.get('scan') === '1', async (r) => { await new Promise((k) => setTimeout(k, 2500)); await r.continue(); });
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posCam'); await p.waitForTimeout(400);
    await p.tap('#posCam'); await until(() => window.__read >= 2);
    out.answered = await p.evaluate(() => window.__beeps.length);
    await p.tap('#posDone'); await until(() => window.__read >= 3);
    out.third = await p.evaluate(() => [document.querySelector('#toast').innerText, window.__beeps.slice(-2)]);
    await until(() => document.querySelector('#saleDone')); await p.waitForTimeout(400);
    out.next = await p.evaluate(async () => (await (await fetch('/api/sales/drafts')).json()).drafts.map((d) => d.lines));
    out.done = await p.evaluate(() => document.querySelector('#saleDone').innerText.replace(/\s+/g, ' ').trim());
    console.log(JSON.stringify(out)); await b.close(); return;
  }
  if (where === 'slow') {
    await p.route((u) => u.pathname === '/api/items' && u.searchParams.get('scan') === '1', async (r) => { await new Promise((k) => setTimeout(k, 2500)); await r.continue(); });
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posCam'); await p.waitForTimeout(400);
    await p.tap('#posCam'); await until((n) => window.__beeps.length >= n, 1);
    await until(() => !document.querySelector('dialog.scan-dialog')); await p.waitForTimeout(300);
    out.beeps = await p.evaluate(() => window.__beeps);
    out.says = await p.evaluate(() => document.querySelector('#posRes').innerText);
    out.toast = await p.evaluate(() => document.querySelector('#toast').innerText);
    out.lines = await p.evaluate(async () => (await (await fetch('/api/sales/drafts')).json()).drafts.map((d) => d.lines));
    console.log(JSON.stringify(out)); await b.close(); return;
  }
  if (where === 'locked') {                      // the phone locked and opened again while the browser still asks for the camera
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posCam'); await p.waitForTimeout(400);
    await p.evaluate(() => { const ask = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices); window.__tracks = [];
      navigator.mediaDevices.getUserMedia = async (c) => { await new Promise((k) => setTimeout(k, 900)); const s = await ask(c); window.__tracks.push(...s.getVideoTracks()); return s; };
      window.__hide = (v) => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => v }); document.dispatchEvent(new Event('visibilitychange')); }; });
    await p.tap('#posCam'); await p.waitForTimeout(150);
    await p.evaluate(() => window.__hide(true)); await p.waitForTimeout(100); await p.evaluate(() => window.__hide(false));
    await until(() => window.__tracks.length === 2); await until((n) => window.__beeps.length >= n, 1); await p.waitForTimeout(1500);
    out.live = await p.evaluate(() => window.__tracks.filter((t) => t.readyState === 'live').length);
    out.beeps = await p.evaluate(() => window.__beeps); out.line = await last();
    await p.tap('dialog.scan-dialog [data-stop]'); out.after = await p.evaluate(() => window.__tracks.filter((t) => t.readyState === 'live').length);
    console.log(JSON.stringify(out)); await b.close(); return;
  }
  if (where === 'wrong box') {                   // he read the wrong box: the button brings the camera back, with nothing added yet
    await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaCam'); await p.waitForTimeout(400);
    await p.tap('#qaCam'); await until(() => document.querySelector('dialog.scan-dialog')?.hidden && document.querySelector('#qa').dataset.qaItem);
    out.first = await p.evaluate(() => document.querySelector('#qaQ').value);
    await p.tap('#qaCam'); out.back = await p.evaluate(() => !document.querySelector('dialog.scan-dialog').hidden);
    // the code itself stands in the box until its item is found
    await until((was) => document.querySelector('dialog.scan-dialog')?.hidden && document.querySelector('#qa').dataset.qaItem && document.querySelector('#qaQ').value !== was, out.first);
    out.second = await p.evaluate(() => document.querySelector('#qaQ').value);
    console.log(JSON.stringify(out)); await b.close(); return;
  }
  if (where === 'sale') {
    await p.goto(base + '/#/pos'); await p.waitForSelector('#posCam'); await p.waitForTimeout(400);
    const cart = await p.evaluate(() => document.querySelector('#posCart').getBoundingClientRect().top);
    await p.tap('#posCam'); await p.waitForSelector('dialog.scan-dialog');
    out.box = await p.evaluate(() => { const d = document.querySelector('dialog.scan-dialog').getBoundingClientRect(), hit = (s) => { const el = document.querySelector(s), r = el.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!at && (at === el || el.contains(at)); };
      return { top: d.top, bottom: d.bottom, width: d.width, close: hit('dialog.scan-dialog [data-stop]'), pay: hit('#posSide [data-m="card"]') }; });
    out.cart = cart;
    await until(() => !document.querySelector('[data-light]').hidden); await p.tap('[data-light]'); await p.waitForTimeout(50); await p.tap('[data-light]'); await p.waitForTimeout(50);
    out.light = await p.evaluate(() => window.__light);
    await until((n) => window.__beeps.length >= n, 1); out.one = await last();
    await until((n) => window.__beeps.length >= n, 2); out.two = await last();
    await until((n) => window.__beeps.length >= n, 3); out.three = await last();
    out.open = await p.evaluate(() => document.querySelectorAll('dialog.scan-dialog').length);
    await until(() => !document.querySelector('dialog.scan-dialog'));                  // the code of no item
    await p.waitForTimeout(300);
    out.says = await p.evaluate(() => document.querySelector('#posRes').innerText);
    out.beeps = await p.evaluate(() => window.__beeps);
    out.lines = await p.evaluate(async () => (await (await fetch('/api/sales/drafts')).json()).drafts.map((d) => d.lines));
  } else {
    await p.goto(base + '/#/purchases/' + invoice); await p.waitForSelector('#qaCam'); await p.waitForTimeout(400);
    await p.tap('#qaCam'); await p.waitForSelector('dialog.scan-dialog');
    for (const qty of ['3', '4']) {
      await until(() => document.querySelector('dialog.scan-dialog')?.hidden && document.querySelector('#qa').dataset.qaItem);
      (out.names ||= []).push(await p.evaluate(() => document.querySelector('#qaQ').value));
      await p.fill('#qaQty', qty); await p.fill('#qaDisc', '10'); await p.fill('#qaExp', '1230'); await p.tap('#qaAdd');
      await until(() => { const d = document.querySelector('dialog.scan-dialog'); return d && !d.hidden; });
    }
    await p.tap('dialog.scan-dialog [data-stop]');
    out.closed = await p.evaluate(() => !document.querySelector('dialog.scan-dialog'));
  }
  // away: the camera is let go with the screen
  await p.goto(base + (where === 'sale' ? '/#/pos' : '/#/purchases/' + invoice)); await p.waitForTimeout(300);
  await p.tap(where === 'sale' ? '#posCam' : '#qaCam'); await until(() => document.querySelector('dialog.scan-dialog video')?.srcObject);
  await p.evaluate(() => { window.__track = document.querySelector('dialog.scan-dialog video').srcObject.getVideoTracks()[0]; location.hash = '#/items'; });
  await until(() => !document.querySelector('dialog.scan-dialog'));
  out.track = await p.evaluate(() => window.__track.readyState);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOneBoxAfterAnotherBeforeTheCamera(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)
        expiry = (date.today() + timedelta(days=900)).isoformat()
        for name, code, price in (("Camera Item One", A, 1500), ("Camera Item Two", B, 2050)):
            item = catalog.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": price}, barcodes=[code])
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))

    def test_the_sale(self):
        path = film(self.tmp / "sale.mjpeg", [(None, 30), (A, 45), (None, 75), (B, 45), (None, 75), (B, 45), (None, 75), (UNKNOWN, 60), (None, 300)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "sale")
        self.assertEqual([out["one"], out["two"], out["three"]],
                         ["CAMERA ITEM ONE 1 وحدة · 15.00 ج", "CAMERA ITEM TWO 1 وحدة · 20.50 ج", "CAMERA ITEM TWO 2 وحدة · 41.00 ج"])
        self.assertEqual(out["open"], 1, "the card closed after a box")
        self.assertEqual(out["beeps"], [1760, 1760, 1760, 330, 262], "a high note for each line, two low ones for a code of no item")
        self.assertIn("الكود ليس على صنف", out["says"])
        self.assertEqual(out["lines"], [2])
        self.assertEqual(out["light"], [True, False])
        self.assertTrue(out["box"]["close"] and out["box"]["pay"], ("«إغلاق» and the ways of payment stay under the thumb", out["box"]))
        self.assertEqual((out["box"]["top"], out["box"]["width"]), (0, 390))
        self.assertLessEqual(out["box"]["bottom"], out["cart"], "the camera covers the invoice")
        self.assertEqual(out["track"], "ended", "the camera stayed on after he left the screen")

    def test_a_phone_locked_while_the_camera_was_opening_has_one_camera(self):
        path = film(self.tmp / "locked.mjpeg", [(A, 900)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "locked")
        self.assertEqual((out["live"], out["beeps"], out["line"], out["after"]), (1, [1760], "CAMERA ITEM ONE 1 وحدة · 15.00 ج", 0))

    def test_the_button_brings_the_camera_back_before_the_line_is_added(self):
        """It did nothing while the camera waited behind the line, so a wrong box, or a code of no item, left him with no camera
        until he left the invoice (the second reader, on 967)."""
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        path = film(self.tmp / "wrong.mjpeg", [(None, 20), (A, 120), (None, 20), (B, 900)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "wrong box", invoice)
        self.assertEqual((out["first"], out["back"], out["second"]), ("CAMERA ITEM ONE", True, "CAMERA ITEM TWO"))

    def test_a_box_read_before_the_one_before_it_was_answered(self):
        """A Wi-Fi of two and a half seconds: the second code is read while the first is still being asked for. Each has its own note,
        and a box that is on no item is never given the note of the one before it."""
        path = film(self.tmp / "slow.mjpeg", [(None, 30), (A, 45), (None, 10), (UNKNOWN, 60), (None, 600)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "slow")
        self.assertEqual(out["beeps"], [1760, 330, 262])
        self.assertIn("الكود ليس على صنف", out["says"])
        self.assertEqual(out["lines"], [1])

    def test_a_box_that_waits_for_its_turn_is_on_the_invoice_he_pays(self):
        """The second reader, on 967: the second code was in the camera's own line and not among the invoice's work, so the payment
        went out with the first box alone."""
        path = film(self.tmp / "pays.mjpeg", [(None, 30), (A, 45), (None, 10), (B, 60), (A, 45), (None, 900)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "pays at once")
        self.assertEqual(out["answered"], 0, "the press has to come before the first answer, or nothing is tried here")
        self.assertIn("35.50", out["done"])
        # a third box, shown while the sale was being completed, is on neither invoice, and he is told so at once
        self.assertIn("امسحها بعد إتمامه", out["third"][0])
        self.assertEqual((out["third"][1], out["next"]), ([330, 262], [0]))
        self.assertEqual([tuple(r) for r in self.db.all("SELECT s.status, s.total, (SELECT count(*) FROM sale_lines l WHERE l.sale_id=s.id) FROM sales s WHERE s.status='completed'")],
                         [("completed", 3550, 2)])

    def test_a_box_waiting_behind_a_question_is_told(self):
        path = film(self.tmp / "behind.mjpeg", [(None, 30), (UNKNOWN, 45), (None, 10), (A, 60), (None, 600)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "slow")
        self.assertEqual(out["beeps"], [330, 262])
        self.assertIn("الكود ليس على صنف", out["says"])
        self.assertIn("امسحها مرة أخرى", out["toast"])
        self.assertEqual(out["lines"], [0])

    def test_the_purchase_invoice(self):
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier"))
        path = film(self.tmp / "purchase.mjpeg", [(None, 20), (A, 120), (None, 20), (B, 900)])
        out = run_node(self, SCRIPT, "owner", OWNER_PW, path, "purchase", invoice)
        self.assertEqual(out["names"], ["CAMERA ITEM ONE", "CAMERA ITEM TWO"])
        rows = self.db.all("SELECT i.name_en, l.qty FROM purchase_invoice_lines l JOIN items i ON i.id=l.item_id WHERE l.invoice_id=? ORDER BY l.line_no", (invoice,))
        self.assertEqual([tuple(r) for r in rows], [("Camera Item One", 3), ("Camera Item Two", 4)])
        self.assertTrue(out["closed"])
        self.assertEqual(out["track"], "ended", "the camera stayed on after he left the screen")
