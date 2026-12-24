"""The program on a phone is an application and not a page (owner 23/12/2026): an icon on the phone's home, back on the same
invoice, and a pharmacy's PC out of reach said in words.

Found on 23/12: with the PC out of reach the phone showed the sign-in form, as if he had been signed out; on another
Wi-Fi, where nobody refuses and nobody answers, a white page for a minute; an item whose answer was lost was not on the
invoice he saw though it was on the server's; a purchase line typed while the network dropped was wiped from its boxes;
opened again from its address he was on the first page. Synthetic data only."""
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from PIL import Image

from app.api.app import create_app
from app.catalog import service as catalog
from app.core import accounts
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

WEB = Path(__file__).resolve().parent.parent / "app" / "web"

# a name of the PC on the shop's network, as in the pharmacy: the program tells a phone from the PC it runs on by it. A
# service worker needs https or the PC's own address, so what it does is tried on that one
PHONE = r"""
const { chromium } = require('playwright');
const [base, user, pw, ...more] = process.argv.slice(1);
const HOST = 'http://main-fixture:' + new URL(base).port, HEAD = { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' };
const open = () => chromium.launch({ args: ['--host-resolver-rules=MAP main-fixture 127.0.0.1'] });
const phone = (b, o = {}) => b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, ...o });
const signIn = async (p, at, u = user, w = pw) => { await p.goto(at + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w, head]) => { await fetch('/api/auth/login', { method: 'POST', headers: head, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [u, w, HEAD]); };
const type = async (p, u, w) => { await p.waitForSelector('#loginForm'); await p.fill('#loginForm [name=username]', u); await p.fill('#loginForm [name=password]', w); await p.tap('#loginForm button'); await p.waitForSelector('#topbar:not([hidden])'); };
const said = (p) => p.evaluate(() => { const t = document.querySelector('#toast'); return t.hidden ? '' : t.innerText; });
const shown = (p, sel) => p.evaluate((s) => { const el = document.querySelector(s); return !!el && !el.hidden; }, sel);
"""

FAR = PHONE + r"""
(async () => {
  const b = await open(), out = {};
  // ---- 1. opened while nothing answers at all: the kept copy opens, and the words with it
  let ctx = await phone(b), p = await ctx.newPage();
  await signIn(p, base); await p.goto(base + '/#/items'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])');
  await p.evaluate(async () => { await navigator.serviceWorker.ready; }); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(500);
  await ctx.setOffline(true); await p.reload(); await p.waitForSelector('#farPc', { timeout: 15000 });
  out.far = await p.evaluate(() => ({ form: !!document.querySelector('#loginForm'), hash: location.hash, strip: !document.querySelector('#linkBar').hidden,
    button: Math.round(document.querySelector('#farTry').getBoundingClientRect().height), wide: document.documentElement.scrollWidth }));
  // a picture and a file that were never kept are not answered with the program's page
  out.picture = await p.evaluate(() => fetch('/static/icon-512.png').then(async (r) => (await r.text()).slice(0, 15), () => 'nothing'));
  await ctx.setOffline(false); await p.waitForSelector('#farPc', { state: 'detached', timeout: 15000 }); await p.waitForSelector('#topbar:not([hidden])');
  out.back = await p.evaluate(() => [location.hash, !!document.querySelector('#loginForm')]);
  await ctx.close();
  // ---- 2. another Wi-Fi: nobody refuses and nobody answers
  ctx = await phone(b, { serviceWorkers: 'block' }); p = await ctx.newPage();
  await signIn(p, HOST);
  let silent = true; const waiting = [];
  await p.route('**/api/**', (r) => (silent ? waiting.push(r) : r.continue()));
  await p.goto(HOST + '/#/items'); const t0 = Date.now(); await p.reload(); await p.waitForSelector('#farPc', { timeout: 20000 });
  out.silent = Date.now() - t0; out.words = await p.evaluate(() => document.querySelector('#farPc').innerText);
  silent = false; await p.waitForSelector('#farPc', { state: 'detached', timeout: 20000 });
  out.silentBack = await p.evaluate(() => [location.hash, !document.querySelector('#topbar').hidden]);
  await p.unrouteAll({ behavior: 'ignoreErrors' }); await ctx.close();
  await b.close(); console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

SALE = PHONE + r"""
(async () => {
  const b = await open(), out = {}, ctx = await phone(b, { serviceWorkers: 'block' }), p = await ctx.newPage();
  await signIn(p, HOST); await p.goto(HOST + '/#/pos'); await p.reload(); await p.waitForSelector('#posQ'); await p.waitForTimeout(500);
  // lost = the PC does the work and its answer never comes back; gone = nothing gets there at all
  let gone = false, lost = null, tries = 0;
  await p.route('**/api/**', async (r) => { const u = new URL(r.request().url()).pathname, post = r.request().method() === 'POST';
    if (gone) return r.abort('internetdisconnected');
    if (lost && post && lost.test(u)) { tries++; await r.fetch({ url: base + u, headers: { ...await r.request().allHeaders(), host: new URL(HOST).host } }); return r.abort('internetdisconnected'); }
    if (lost && u === '/api/health') return r.abort('internetdisconnected');
    return r.continue(); });
  const strip = (state) => p.waitForSelector('#linkBar', { state, timeout: 15000 });
  // ---- 1. a name typed while nobody answers: the words come, the name stays, and it is asked by itself afterwards
  gone = true; await p.tap('#posQ'); await p.keyboard.type('Probe', { delay: 30 }); await strip('visible');
  out.away = await p.evaluate(() => { const bar = document.querySelector('#linkBar'), r = bar.getBoundingClientRect(), top = document.querySelector('#topbar').getBoundingClientRect();
    return { words: bar.innerText, typed: document.querySelector('#posQ').value, inside: r.bottom <= top.bottom, wide: r.width, role: bar.getAttribute('role') }; });
  gone = false; await strip('hidden'); await p.waitForSelector('#posRes .res', { timeout: 15000 });
  out.asked = await p.evaluate(() => [document.querySelector('#posQ').value, document.querySelectorAll('#posRes .res').length]); out.backWords = await said(p);
  // ---- 2. an item whose answer was lost is on the invoice once, and he sees it without scanning again
  lost = /\/lines$/; await p.tap('#posRes [data-add]'); await strip('visible'); await p.waitForTimeout(2600); out.addTries = tries;
  lost = null; await strip('hidden'); await p.waitForSelector('#posCart [data-rm]', { timeout: 15000 });
  out.lines = await p.evaluate(() => document.querySelectorAll('#posCart [data-rm]').length);
  // ---- 3. the finish whose answer was lost: he is told to press again, and that makes no second sale
  tries = 0; lost = /\/complete$/; await p.tap('#posDone'); await strip('visible'); await p.waitForTimeout(2600); out.doneTries = tries; out.doneSaid = await said(p);
  lost = null; await strip('hidden'); await p.waitForTimeout(200); out.pressAgain = await said(p); out.stillThere = await p.evaluate(() => document.querySelectorAll('#posCart [data-rm]').length);
  await p.tap('#posDone'); await p.waitForSelector('#saleDone:not([hidden])', { timeout: 15000 }); out.card = await p.evaluate(() => document.querySelector('#saleDone').innerText);
  // ---- 4. a finish that is answered says nothing about pressing again
  await p.unrouteAll({ behavior: 'ignoreErrors' }); await b.close(); console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

PURCHASE = PHONE + r"""
(async () => {
  const b = await open(), out = {}, [invoice] = more, ctx = await phone(b, { serviceWorkers: 'block' }), p = await ctx.newPage();
  await signIn(p, HOST); await p.goto(HOST + '/#/purchases/' + invoice); await p.reload(); await p.waitForSelector('#qaQ'); await p.waitForTimeout(500);
  let mode = '', tries = 0, asked = null;          // gone = the save never gets there; lost = it does, and its answer is lost
  await p.route('**/api/**', async (r) => { const u = new URL(r.request().url()).pathname, write = r.request().method() !== 'GET';
    if (!mode) return r.continue();
    if (write) { tries++; asked = { ...await r.request().allHeaders(), host: new URL(HOST).host }; }
    if (write && mode === 'lost') await r.fetch({ url: base + u, headers: { ...await r.request().allHeaders(), host: new URL(HOST).host } });
    return r.abort('internetdisconnected'); });
  const boxes = () => p.evaluate(() => ['qaQ', 'qaQty', 'qaExp', 'qaDisc'].map((i) => document.getElementById(i).value));
  const server = () => p.evaluate(async (id) => (await (await fetch('/api/purchases/' + id)).json()).lines.map((l) => +l.qty), invoice);
  const press = () => p.evaluate(() => document.querySelector('#qaAdd').click());
  const line = async (name) => { await p.tap('#qaQ'); await p.keyboard.type(name, { delay: 30 }); await p.waitForSelector('#qaRes [data-qa]'); await p.tap('#qaRes [data-qa]'); await p.waitForTimeout(400);
    await p.fill('#qaQty', '3'); await p.fill('#qaExp', '12/2030'); await p.fill('#qaDisc', '20'); await p.waitForTimeout(200); };
  const drop = async (how, act) => { tries = 0; mode = how; await act(); await p.waitForSelector('#linkBar:not([hidden])', { timeout: 15000 }); await p.waitForTimeout(2600);
    const typed = await boxes(); mode = ''; await p.waitForSelector('#linkBar', { state: 'hidden', timeout: 15000 }); await p.waitForTimeout(900);
    return { tries, typed, words: await said(p), server: await server(), after: await boxes() }; };
  await line('Probe Tablets'); out.gone = await drop('gone', press); await press(); await p.waitForTimeout(900); out.pressed = await server();
  await line('Probe Syrup'); out.lost = await drop('lost', press);
  // a quantity corrected on a line already there: sent again as he made it, and never on top of a newer one
  const cell = '.invoice-lines [data-line][data-field=qty], [data-line][data-field=qty]';
  const edit = (v) => async () => { await p.fill(cell, v); await p.evaluate((c) => document.querySelector(c).dispatchEvent(new Event('change', { bubbles: true })), cell); };
  out.editGone = await drop('gone', edit('7')); out.editLost = await drop('lost', edit('9')); out.shown = await p.evaluate((c) => document.querySelector(c).value, cell);
  // each kind of save is known in the invoice by what the server keeps of it, whatever way it was typed
  const known = async (selector, v) => { const r = await drop('lost', () => p.evaluate(([c, v]) => { const e = document.querySelector(c); e.value = v; e.dispatchEvent(new Event('change', { bubbles: true })); }, [selector, v]));
    return /محفوظ في الفاتورة/.test(r.words); };
  const box = (f) => `[data-line][data-field=${f}]`;
  out.kinds = [await known(box('expiry_date'), '629'), await known(box('expiry_date'), 'MAY-30'), await known(box('expiry_date'), '15/7/2031'), await known(box('batch_no'), 'ab12'), await known(box('discount_bp'), ''), await known('[data-h=invoice_no]', ' MINE-7 ')];
  p.once('dialog', (d) => d.accept());
  out.kinds.push(/محفوظ في الفاتورة/.test((await drop('lost', () => p.evaluate(() => document.querySelector('[data-del]').click()))).words));
  // his correction never got there, and another device changed the invoice meanwhile: a newer version is no proof of his
  // (he leaves the box, as a person does: an event sent by hand is followed by the browser's own when the box goes away)
  tries = 0; mode = 'gone'; await p.fill(cell, '5'); await p.evaluate((c) => document.querySelector(c).blur(), cell);
  await p.waitForSelector('#linkBar:not([hidden])', { timeout: 15000 }); await p.waitForTimeout(2600);
  const at = await (await ctx.request.fetch(base + '/api/purchases/' + invoice, { headers: asked })).json();
  const r = await ctx.request.fetch(base + '/api/purchases/' + invoice, { method: 'PATCH', headers: asked, data: { changes: { invoice_no: 'OTHER-1' }, version: at.invoice.version } });
  mode = ''; await p.waitForSelector('#linkBar', { state: 'hidden', timeout: 15000 }); await p.waitForTimeout(900);
  out.other = { status: r.status(), tries, words: await said(p), server: await server(), no: await p.evaluate(async (id) => (await (await fetch('/api/purchases/' + id)).json()).invoice.invoice_no, invoice) };
  await b.close(); console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

HOME = PHONE + r"""
(async () => {
  const b = await open(), out = {}, [other, otherPw] = more;
  const offer = (p) => p.evaluate(() => { const e = new Event('beforeinstallprompt', { cancelable: true }); e.prompt = () => { window.asked = (window.asked || 0) + 1; };
    e.userChoice = Promise.resolve({ outcome: 'accepted' }); dispatchEvent(e); return e.defaultPrevented; });
  const at = async (p, hash) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForTimeout(700); };
  // ---- 1. the card: on a phone, when the browser can; never on the PC
  let ctx = await phone(b, { serviceWorkers: 'block' }), p = await ctx.newPage();
  await signIn(p, HOST); await p.goto(HOST + '/#/home'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(600);
  out.before = await shown(p, '#phoneApp'); out.kept = await offer(p); out.home = await shown(p, '#phoneApp');
  out.go = await p.evaluate(() => { const r = document.querySelector('#phoneAppGo').getBoundingClientRect(); return [Math.round(r.height), r.bottom <= innerHeight]; });
  await at(p, '#/items'); out.elsewhere = await shown(p, '#phoneApp'); await at(p, '#/home');
  await p.tap('#phoneAppLater'); out.later = await shown(p, '#phoneApp'); await at(p, '#/me'); out.own = await shown(p, '#phoneApp');
  await p.tap('#phoneAppGo'); await p.waitForTimeout(200); out.asked = await p.evaluate(() => window.asked); out.done = await shown(p, '#phoneApp');
  // ---- 2. opened again from its icon, with no address: where he stood
  await at(p, '#/purchases'); await p.goto('about:blank'); await p.goto(HOST + '/'); await p.waitForSelector('#topbar:not([hidden])'); out.icon = await p.evaluate(() => location.hash);
  // ---- 3. his session ended: signed in again he stands where he stood; another person does not
  const away = () => p.evaluate((head) => fetch('/api/auth/logout', { method: 'POST', headers: head }), HEAD);
  await at(p, '#/counts'); await away(); await p.reload(); await type(p, user, pw); await p.waitForTimeout(400); out.again = await p.evaluate(() => location.hash);
  await away(); await p.reload(); await type(p, other, otherPw); await p.waitForTimeout(400); out.other = await p.evaluate(() => location.hash);
  // ---- 4. he pressed «خروج» himself: the next sign-in begins at the first page
  await at(p, '#/items'); p.on('dialog', (d) => d.accept()); await p.evaluate(() => document.querySelector('#logout').click()); await type(p, other, otherPw); await p.waitForTimeout(400); out.left = await p.evaluate(() => location.hash);
  await ctx.close();
  // ---- 5. an iPhone makes no offer: the two presses are said in words
  ctx = await phone(b, { serviceWorkers: 'block', userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1' });
  p = await ctx.newPage(); await signIn(p, HOST); await p.goto(HOST + '/#/home'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(600);
  out.iphone = await p.evaluate(() => [document.querySelectorAll('#phoneApp .steps li').length, !!document.querySelector('#phoneAppGo')]); await ctx.close();
  // ---- 6. the PC itself keeps its browser's own offer, and the next person his own first page
  p = await b.newPage(); await signIn(p, base); await p.goto(base + '/#/home'); await p.reload(); await p.waitForSelector('#topbar:not([hidden])'); await p.waitForTimeout(600);
  out.pc = [await offer(p), await shown(p, '#phoneApp')]; await at(p, '#/items'); out.pcStand = await p.evaluate(() => localStorage.getItem('pharm-stand'));
  await b.close(); console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestTheIcon(APICase):
    """What a browser asks for before it offers an icon: a name, a start, a window of its own, a 192 and a 512 picture."""

    def test_each_picture_is_what_the_manifest_says(self):
        m = json.loads((WEB / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((m["display"], m["start_url"], m["id"]), ("standalone", "/", "/"))
        self.assertTrue(m["name"] and m["short_name"])
        seen = {}
        for i in (x for x in m["icons"] if x["type"] == "image/png"):
            r = self.c.get(i["src"])
            self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/png"), i["src"])
            im = Image.open(BytesIO(r.content))
            self.assertEqual("x".join(map(str, im.size)), i["sizes"])
            seen[(i["sizes"], i["purpose"])] = im
        self.assertEqual(set(seen), {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")})
        # a phone cuts its own shape out of the maskable one: the colour goes to every corner, and the mark is in the middle
        full = seen[("512x512", "maskable")].convert("RGBA")
        self.assertEqual({full.getpixel(at) for at in ((0, 0), (511, 0), (0, 511), (511, 511))}, {(15, 94, 87, 255)})
        for x in range(512):
            for y in range(0, 512, 4):
                if (x - 256) ** 2 + (y - 256) ** 2 > 204 ** 2 and full.getpixel((x, y)) != (15, 94, 87, 255):
                    self.fail(f"the mark leaves the safe circle at {x},{y}")

    def test_an_iphone_finds_its_picture(self):
        page = self.c.get("/").text
        self.assertIn('<link rel="apple-touch-icon" href="/static/icon-180.png">', page)
        im = Image.open(BytesIO(self.c.get("/static/icon-180.png").content))
        self.assertEqual((im.size, im.mode), ((180, 180), "RGB"))                # no see-through corner: an iPhone paints it black


@needs_browser
class TestThePhoneApp(APICase):
    def setUp(self):
        super().setUp()
        expiry = (date.today() + timedelta(days=400)).isoformat()
        for form in ("Tablets", "Syrup", "Cream"):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Probe {form}", "pack_size": 1, "public_price": 2000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", expiry)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("10"))
        CashDrawer(self.db).open(self.ctx, 0)
        self.app = create_app(self.db, replace(self.s, allowed_hosts=("main-fixture",)))

    def test_a_pc_out_of_reach_is_said_in_words_and_never_as_a_sign_out(self):
        out = run_node(self, FAR, "owner", OWNER_PW)
        self.assertFalse(out["far"]["form"], "the sign-in form says «you were signed out», and he was not")
        self.assertEqual(out["far"]["hash"], "#/items")
        self.assertFalse(out["far"]["strip"], "the page says it; a strip over it says it twice")
        self.assertGreaterEqual(out["far"]["button"], 44)
        self.assertLessEqual(out["far"]["wide"], 390)
        self.assertEqual(out["picture"], "nothing", "a picture answered with the program's page breaks in silence")
        self.assertEqual(out["back"], ["#/items", False])
        self.assertLess(out["silent"], 8000, "on another Wi-Fi he reads why within seconds")
        for words in ("الهاتف لا يصل إلى جهاز الصيدلية", "الواي فاي", "لم تخرج من حسابك"):
            self.assertIn(words, out["words"])
        self.assertEqual(out["silentBack"], ["#/items", True])

    def test_what_was_typed_stays_and_nothing_is_sold_twice(self):
        out = run_node(self, SALE, "owner", OWNER_PW)
        self.assertIn("لا اتصال بجهاز الصيدلية", out["away"]["words"])
        self.assertEqual((out["away"]["typed"], out["away"]["role"], out["away"]["wide"]), ("Probe", "status", 390))
        self.assertTrue(out["away"]["inside"], "the strip covers the bar, whose links open nothing now, and not the screen")
        self.assertEqual(out["asked"], ["Probe", 3], "the name is asked by itself when the PC is back")
        self.assertIn("رجع الاتصال", out["backWords"])
        self.assertEqual((out["addTries"], out["lines"]), (3, 1), "sent three times, on the invoice once, and seen")
        self.assertEqual(out["doneTries"], 3)
        self.assertIn("لم يتأكد حفظ العملية", out["doneSaid"])
        self.assertIn("اضغط «إتمام البيع» مرة أخرى", out["pressAgain"])
        self.assertEqual(out["stillThere"], 1, "the invoice stays under his eyes until he knows")
        rows = self.db.all("SELECT id FROM sales WHERE status='completed'")
        self.assertEqual(len(rows), 1, "one sale, whatever was pressed")
        self.assertIn("فاتورة رقم", out["card"])
        self.assertEqual(self.db.one("SELECT sum(qty_delta) q FROM stock_movements WHERE movement_type='sale'")["q"], -1)

    def test_a_purchase_line_is_never_typed_twice_nor_saved_twice(self):
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        invoice = Purchasing(self.db, self.s).create_manual(self.ctx, supplier_id=supplier)
        out = run_node(self, PURCHASE, "owner", OWNER_PW, invoice)
        gone, lost, typed = out["gone"], out["lost"], ["3", "12/2030", "20"]
        self.assertEqual((gone["tries"], gone["typed"][1:], gone["server"], gone["after"][1:]), (3, typed, [], typed), "the line he typed waits in its boxes")
        self.assertIn("آخر سطر لم يُحفظ", gone["words"])
        self.assertEqual(out["pressed"], [3])
        self.assertEqual((lost["tries"], lost["server"], lost["after"][0]), (3, [3, 3], ""), "it had arrived: once, and its boxes are free")
        self.assertIn("محفوظ في الفاتورة", lost["words"])
        self.assertEqual(out["editGone"]["server"][0], 7, "a corrected quantity is sent when the PC is back")
        self.assertEqual((out["editLost"]["server"][0], out["shown"]), (9, "9"))
        self.assertIn("محفوظ في الفاتورة", out["editLost"]["words"])
        other = out["other"]
        self.assertEqual((other["status"], other["no"], other["server"]), (200, "OTHER-1", [3]), other)
        self.assertIn("تغيّرت الفاتورة في هذه الأثناء", other["words"])
        self.assertEqual(out["kinds"], [True] * 7, "an expiry typed three ways, a batch, an emptied amount, the invoice's number and a taken line are known when they arrived")

    def test_the_icon_is_offered_and_opens_where_he_stood(self):
        accounts.add_user(self.db, self.ctx, username="second", full_name="Second", password="Second-Pass-2026", role_code="pharmacist")
        out = run_node(self, HOME, "owner", OWNER_PW, "second", "Second-Pass-2026")
        self.assertEqual((out["before"], out["kept"], out["home"]), (False, True, True), "offered when the browser can, not before")
        self.assertGreaterEqual(out["go"][0], 44)
        self.assertTrue(out["go"][1])
        self.assertEqual((out["elsewhere"], out["later"], out["own"]), (False, False, True), "one card on the first page, and always in his own")
        self.assertEqual((out["asked"], out["done"]), (1, False))
        self.assertEqual(out["icon"], "#/purchases")
        self.assertEqual(out["again"], "#/counts")
        self.assertEqual(out["other"], "#/home", "another person's screen is not his")
        self.assertEqual(out["left"], "#/home")
        self.assertEqual(out["iphone"], [2, False])
        self.assertEqual(out["pc"], [False, False], "a PC keeps its browser's own offer")
        self.assertIsNone(out["pcStand"], "at the counter the next person signs in on the same window")
