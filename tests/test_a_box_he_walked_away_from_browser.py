"""A box is scanned at the sale, and he goes to another screen before the program has answered: it is on the invoice it was scanned for, or he is told (25/12/2026).

It was on no invoice, with no word; and when he was back at once and pressed F9 the sale went out without it. The same for a box scanned while the next invoice
was opening, for one that waited behind the legal warning, and for one whose code was cut in two by the change of the screen. The server's answer is held here until
he stands where the case wants him: nothing counts a time. Every name here is invented."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW = "Seller-Pass-2026"
NOT_OPEN = "لم تُفتح الفاتورة، ولم يُضف إليها ما مسحته. افتحها وامسحه مرة أخرى"
LEFT = "لم يُضف إلى الفاتورة السابقة"
#        name, code, days to its expiry, how many are left, more
BOXES = (("Corvanol 5mg 30 tab", "6220000000044", 400, 60, {}), ("Notarex 5mg 30 tab", "6220000000068", 400, 60, {"rx_required": True, "sale_note": "يُسأل العميل عن الضغط"}),
         ("Zentrovex 20mg 20 tab", "6220000000013", 400, 60, {}), ("Lapsodrin 10mg 20 tab", "6220000000024", -40, 5, {}), ("Emptazol 40mg 14 cap", "6220000000031", 300, 0, {}),
         ("Nullozin 5mg 10 tab", "6220000000105", 300, 0, {}),
         ("Pregalin 75mg 20 cap", "6220000000055", 300, 30, {"active_ingredient": "pregabalin"}))

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, square] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const out = { errors: [] }, wait = (ms) => new Promise((ok) => setTimeout(ok, ms)); p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  const PLAIN = '6220000000044', NOTE = '6220000000068', OTHER = '6220000000013', EXPIRED = '6220000000024', NONE = '6220000000031', NONE2 = '6220000000105', LAW = '6220000000055', NOBODY = '6229999999990';
  // the next answer of one kind is held from the moment the server has given it until go()
  const held = {}, hold = (name) => { const h = {}; h.came = new Promise((ok) => { h.arrived = ok; }); h.wait = new Promise((ok) => { h.go = ok; }); held[name] = h; return h; };
  const gate = (name, match, method) => p.route(match, async (r) => { const h = r.request().method() === method ? held[name] : null; if (!h) return r.fallback(); delete held[name];
    const got = await r.fetch(); h.url = r.request().url(); h.arrived(); await h.wait; await r.fulfill({ response: got }); });
  await gate('items', '**/api/items?**', 'GET'); await gate('make', '**/api/sales', 'POST'); await gate('open', /\/api\/sales\/[0-9a-f-]{12,}$/, 'GET'); await gate('line', /\/api\/sales\/[^/]+\/lines$/, 'POST');
  await gate('change', /\/api\/sales\/[^/]+\/lines\/[^/]+$/, 'PATCH'); await gate('drafts', '**/api/sales/drafts', 'GET');
  // a scanner's own times on the keys, whatever this machine is doing
  const cdp = await p.context().newCDPSession(p); let at = 0;
  const keys = async (text, first = 0.4) => { at = Math.max(at + first, Date.now() / 1000); for (const k of text) { const e = k === '\n' ? { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' } : { key: k, code: 'Digit' + k, windowsVirtualKeyCode: k.charCodeAt(0), text: k };
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', timestamp: at, ...e }); await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', timestamp: at + 0.001, ...e, text: undefined }); at += 0.006; } };
  const scan = (code) => keys(code + '\n');
  const flying = new Set(); p.on('request', (r) => { if (r.url().includes('/api/')) flying.add(r); }); for (const done of ['requestfinished', 'requestfailed']) p.on(done, (r) => flying.delete(r));
  const quiet = async (held = 0) => { for (let still = 0; still < 5;) { await wait(50); still = flying.size > held ? 0 : still + 1; } };      // nothing on its way but what is held here
  const on = () => p.evaluate(() => document.querySelector('.tab.on')?.dataset.tab), moved = (was) => p.waitForFunction((w) => { const t = document.querySelector('.tab.on'); return t && t.dataset.tab !== w; }, was);
  const said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t.hidden ? '' : t.innerText.replace(/\s+/g, ' ').trim(); }), hush = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; });
  const go = async (hash) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForFunction((pos) => !!document.querySelector('#posQ') === pos, hash === '#/pos'); };
  const home = () => go('#/home'), back = async () => { await go('#/pos'); await quiet(); };
  const next = async () => { const was = await on(); await p.focus('#posQ'); await p.keyboard.press('Insert'); await moved(was); await quiet(); await p.focus('#posQ'); await hush(); return on(); };
  const bill = () => p.evaluate(() => [...document.querySelectorAll('#posCart .name-line b')].map((x) => x.textContent.trim().split(' ')[0].toUpperCase()).sort());
  const red = () => p.evaluate(() => [...document.querySelectorAll('#posMissed p')].map((x) => x.innerText.replace(/\s+/g, ' ').trim())), boxes = () => p.locator('dialog[open]').count();
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

WALKED = HEAD + r"""
  await go('#/pos'); await quiet();
  const left = async (name, code, stand = '#posQ') => { const sale = await next(), h = hold('items'); await p.focus(stand); await scan(code); await h.came; await home(); h.go(); await quiet(); const there = await said(); await back(); out[name] = { sale, there, bill: await bill(), red: await red() }; };
  await left('plain', PLAIN); await left('note', NOTE); await left('nobody', NOBODY); await left('expired', EXPIRED); await left('elsewhere', PLAIN, '#posCust');
  { // a name and Enter, before its list has come
    const sale = await next(), h = hold('items'); await p.keyboard.type('corvanol', { delay: 5 }); await p.keyboard.press('Enter'); await h.came; await home(); h.go(); await quiet(); await back(); out.name = { sale, bill: await bill() }; }
  { // letters he is still typing are for the screen they were typed on: their list is not drawn over the one he has come back to
    await next(); const h = hold('items'); await p.keyboard.type('corva', { delay: 5 }); await h.came; await home(); await go('#/pos'); h.go(); await quiet(); out.typing = [await p.evaluate(() => document.querySelector('#posRes').innerText.trim()), await said()]; }
  { // nor are they drawn under a new box of the same invoice: he pressed its own tab again, and typed while it was opening
    const sale = await next(), o = hold('open'); await p.click(`[data-tab="${sale}"]`); await o.came; const h = hold('items'); await p.keyboard.type('corva', { delay: 45 }); await h.came; const k = hold('items'); o.go(); await k.came; h.go(); await quiet(1);
    const under = () => p.evaluate(() => [document.querySelector('#posQ').value, document.querySelectorAll('#posRes .res').length]); out.redrawn = [await under()]; k.go(); await quiet(); out.redrawn.push(await under()); }
  { // back before the answer, and «إتمام البيع»
    const sale = await next(); await scan(OTHER); await p.waitForSelector('#posCart [data-rm]'); await quiet(); const h = hold('items'); await scan(PLAIN); await h.came; await home(); await go('#/pos');
    await p.keyboard.press('F9'); await p.waitForFunction(() => document.querySelector('#posDone')?.getAttribute('aria-busy') === 'true'); h.go(); await p.waitForSelector('#saleDone'); await quiet(); out.sold = { sale }; }
  { // the next box behind the legal warning, and the warning is closed on the other screen
    const sale = await next(); await scan(LAW); await p.waitForSelector('#regDlg[open]'); await scan(PLAIN); await home(); await p.click('#regDlg button'); await quiet(); await back(); out.behind = { sale, bill: await bill() }; }
  { // in the middle of a code, to a screen whose own search has the cursor
    const sale = await next(); await keys(PLAIN.slice(0, 6)); await go('#/items'); await p.focus('#q'); await keys(PLAIN.slice(6) + '\n', 0); await quiet(); const cursor = await p.evaluate(() => document.activeElement?.id); await back(); out.middle = { sale, cursor, bill: await bill() }; }
  { // the line's own answer is the late one: what he sees the moment he is back, with nothing asked of the server yet
    const sale = await next(), h = hold('line'); await scan(PLAIN); await h.came; await home(); h.go(); await quiet(); const o = hold('open'); await go('#/pos'); out.moment = { sale, bill: await bill() }; o.go(); await quiet(); }
  { // behind a quantity that is being saved, and the search is asked for from another screen: it names its invoice, whose shelf is the one that counts
    const sale = await next(); await scan(OTHER); await p.waitForSelector('#posCart [data-plus]'); await quiet(); const h = hold('change'), i = hold('items'); await p.click('#posCart [data-plus]'); await h.came; await scan(PLAIN); await home(); h.go(); await i.came;
    await go('#/sales'); i.go(); await quiet(); await back(); out.behindSave = { sale, asked: new URL(i.url).searchParams.get('sale'), bill: await bill() }; }
  { // refused, then the stock came and the same box again, answered when he had left, or after the box scanned behind it: it is on the invoice, and its red line goes
    const sale = await next(); await scan(NONE); await scan(NONE2); await p.waitForFunction(() => document.querySelectorAll('#posMissed p').length === 2); await p.evaluate(() => fetch('/api/test-stock', { method: 'POST' }).then((r) => r.text()));
    const h = hold('items'); await scan(NONE); await h.came; await home(); h.go(); await quiet(); await back(); out.came = { sale, red: await red() };
    const l = hold('line'); await scan(NONE2); await l.came; await scan(PLAIN); await p.waitForFunction(() => document.querySelectorAll('#posCart [data-rm]').length === 3); await quiet(1); l.go(); await quiet(); Object.assign(out.came, { bill: await bill(), then: await red() }); }
""" + TAIL

OPENING = HEAD + r"""
  await go('#/pos'); await quiet();
  const filled = async () => { const s = await next(); await scan(OTHER); await p.waitForSelector('#posCart [data-rm]'); await quiet(); return s; };
  const told = async (name, h) => { await h.came; await scan(PLAIN); await home(); h.go(); await quiet(); out[name] = await said(); await back(); };
  { await filled(); const h = hold('make'); await p.keyboard.press('Insert'); await told('new', h); }
  { const first = await filled(); await filled(); const h = hold('open'); await p.click(`[data-tab="${first}"]`); await told('tab', h); }
  { await filled(); const h = hold('drafts'); await p.keyboard.press('Control+Delete'); await told('closed', h); }
  { // the sale is opened again from the search of the bar, at its own address, while that invoice was on its way
    const first = await filled(); await filled(); const h = hold('open'); await p.click(`[data-tab="${first}"]`); await h.came; await scan(PLAIN); await p.focus('#gsQ'); await p.keyboard.type('البيع', { delay: 40 }); await p.click('#gsBox a[href="#/pos"]'); await p.waitForFunction(() => !document.querySelector('#toast').hidden, null, { timeout: 5000 }).catch(() => {}); out.again = await said(); h.go(); await quiet(); }
  { // closed at another device, and he scans as the screen finds that out
    const sale = await filled(); await home(); await p.evaluate(async (id) => (await fetch(`/api/sales/${id}/discard`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: '{}' })).text(), sale);
    const h = hold('drafts'); await go('#/pos'); await h.came; const k = hold('drafts'); h.go(); await k.came; await p.focus('#posQ'); await scan(PLAIN); out.elsewhere = await said(); await p.fill('#posQ', 'corvanol'); await p.keyboard.press('Enter'); k.go(); await quiet(); }
""" + TAIL

COLLEAGUE = HEAD + r"""
  await go('#/pos'); await quiet();
  const enter = async (who) => { await p.evaluate(() => { document.querySelector('#logout').click(); }); await p.waitForSelector('#loginForm'); await p.fill('#loginForm [name=username]', who); await p.fill('#loginForm [name=password]', pw);
    await p.click('#loginForm button'); await p.waitForFunction(() => location.hash === '#/home'); await hush(); };
  { const sale = await next(), h = hold('items'); await scan(PLAIN); await h.came; await enter('boss'); h.go(); await quiet(); out.said = await said(); out.sale = sale; }
  // and a box that waited behind a quantity that was being saved: its search is asked for when the colleague is signed in already
  await enter('seller'); await back(); { const sale = await next(); await scan(OTHER); await p.waitForSelector('#posCart [data-plus]'); await quiet(); const h = hold('change'); await p.click('#posCart [data-plus]'); await h.came; await scan(PLAIN); await enter('boss'); h.go(); await quiet(); out.behind = { sale, said: await said() }; }
  // his own sale screen is still being asked for, and what is kept is the invoice of the one before him: the box is on neither, and he is told
  const d = hold('drafts'); await p.evaluate(() => { location.hash = '#/pos'; }); await d.came; await hush(); await scan(PLAIN); out.early = await said(); d.go(); await quiet();
""" + TAIL

QUESTION = HEAD + r"""
  await go('#/pos'); await quiet();
  const sale = await next(), h = hold('items'); await scan(square); await h.came; await home(); h.go(); await quiet(); out.away = { boxes: await boxes(), said: await said() };
  await back(); out.back = { boxes: await boxes(), red: await red() }; await scan(square); await p.waitForSelector('.lotdlg[open]'); await p.click('.lotdlg .lotbtn'); await quiet(); out.asked = { sale, bill: await bill(), red: await red() };
""" + TAIL

# the camera of this page is a cloth of one colour, and what it «reads» is given by the test
CAMERA = HEAD + r"""
  await go('#/pos'); await quiet(); await next();
  await p.evaluate(() => { navigator.mediaDevices.getUserMedia = async () => document.createElement('canvas').captureStream(); HTMLMediaElement.prototype.play = async () => {}; globalThis.PharmBarcode = { ...globalThis.PharmBarcode, watch: async (v, o) => { window.reads = (code) => o.onCode(code, 'ean_13'); return { stop() {}, stopped: false }; } }; });
  await p.evaluate(() => document.querySelector('#posCam').click()); await p.waitForFunction(() => !!window.reads);
  const sale = await on(), h = hold('items'); await p.evaluate((c) => window.reads(c), PLAIN); await h.came; await p.evaluate((c) => window.reads(c), OTHER); await home(); h.go(); await quiet(); out.said = await said(); await back(); out.bill = await bill(); out.sale = sale;
""" + TAIL


@needs_browser
class TestABoxHeWalkedAwayFrom(APICase):
    def setUp(self):
        super().setUp()
        self.items = {}
        for name, code, days, qty, more in BOXES:
            self.items[name.split()[0]] = item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 6000, **more}, barcodes=[code], force=True)
            if qty:
                self.stock(item, qty, days)
        for who, role in (("seller", "assistant"), ("boss", "manager")):
            people.add_user(self.db, self.ctx, username=who, full_name=who.title(), password=PW, role_code=role)
        CashDrawer(self.db).open(self.ctx, 0)

    def stock(self, item, qty, days):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=days)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))

    def play(self, script, who="seller", pw=PW, *more):
        out = run_node(self, script, who, pw, *more)
        self.assertEqual(out.pop("errors"), [])
        return out

    def lines(self, sale):
        return sorted(r["n"].split()[0].upper() for r in self.db.all("SELECT i.name_en n FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=?", (sale,)))

    def test_it_is_on_its_invoice_or_he_is_told(self):
        app = self.app

        async def with_stock(scope, receive, send):              # what comes from the supplier while the screen is open, in the script's own moment
            if scope["type"] == "http" and scope["path"] == "/api/test-stock":
                for name in ("Emptazol", "Nullozin"):
                    self.stock(self.items[name], 3, 300)
                await send({"type": "http.response.start", "status": 200, "headers": []})
                return await send({"type": "http.response.body", "body": b"{}"})
            return await app(scope, receive, send)

        self.app = with_stock
        try:
            out = self.play(WALKED)
        finally:
            self.app = app
        for case, names in (("plain", ["CORVANOL"]), ("note", ["NOTAREX"]), ("elsewhere", ["CORVANOL"]), ("name", ["CORVANOL"]), ("behind", ["CORVANOL", "PREGALIN"]), ("middle", ["CORVANOL"]),
                            ("moment", ["CORVANOL"]), ("behindSave", ["CORVANOL", "ZENTROVEX"]), ("came", ["CORVANOL", "EMPTAZOL", "NULLOZIN"]), ("nobody", []), ("expired", [])):
            with self.subTest(case):
                self.assertEqual((self.lines(out[case]["sale"]), out[case]["bill"]), (names, names))
        self.assertEqual((out["plain"]["there"], out["plain"]["red"]), ("", []))                          # it is where he thinks it is: nothing to say
        self.assertEqual(out["note"]["there"], "«NOTAREX 5MG 30 TAB» أُضيف إلى الفاتورة السابقة · بوصفة طبية فقط · يُسأل العميل عن الضغط")
        for case, name, why in (("nobody", "6229999999990", "الكود غير مسجل على أي صنف"), ("expired", "LAPSODRIN 10MG 20 TAB", "منتهية الصلاحية لا تُباع")):
            with self.subTest(case):
                self.assertIn(f"«{name}» {LEFT}", out[case]["there"])
                self.assertEqual(len(out[case]["red"]), 1)
                self.assertIn(f"{name} — {why}", out[case]["red"][0])
        self.assertEqual((self.db.one("SELECT status FROM sales WHERE id=?", (out["sold"]["sale"],))["status"], self.lines(out["sold"]["sale"])), ("completed", ["CORVANOL", "ZENTROVEX"]))
        self.assertEqual(out["behindSave"]["asked"], out["behindSave"]["sale"])
        self.assertEqual(out["typing"], ["", ""])
        self.assertEqual(out["redrawn"], [["corva", 0], ["corva", 1]])
        self.assertEqual(len(out["came"]["red"]), 1)
        self.assertIn("NULLOZIN", out["came"]["red"][0])
        self.assertEqual(out["came"]["then"], [])
        self.assertEqual(out["middle"]["cursor"], "q")                                               # and the box he works in on the other screen keeps the cursor

    def test_the_invoice_it_was_for_was_not_open_yet(self):
        self.assertEqual(self.play(OPENING), dict.fromkeys(("new", "tab", "closed", "again", "elsewhere"), NOT_OPEN))
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_lines WHERE item_id=?", (self.items["Corvanol"],))["c"], 0)

    def test_nothing_is_written_in_the_name_of_the_one_after_him(self):
        out = self.play(COLLEAGUE)
        for said in (out["said"], out["behind"]["said"]):
            self.assertIn(f"«CORVANOL 5MG 30 TAB» {LEFT}", said)
        self.assertEqual(out["early"], NOT_OPEN)
        self.assertEqual((self.lines(out["sale"]), self.lines(out["behind"]["sale"]), self.db.one("SELECT count(*) c FROM sale_lines")["c"]), ([], ["ZENTROVEX"], 1))

    def test_which_box_is_in_his_hand_is_not_asked_over_another_screen(self):
        item, day = self.items["Zentrovex"], local_today() + timedelta(days=700)
        with self.db.transaction():                                                      # one batch of one day, at two prices
            for batch, price in (("L2", 6000), ("L3", 7000)):
                lot = inv.get_or_create_batch(self.db, self.ctx, item, batch, day.isoformat())
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, lot))
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=3, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
            self.db.execute("UPDATE batches SET batch_no='L2', price_variant=1 WHERE id=?", (lot,))
        out = self.play(QUESTION, "owner", OWNER_PW, f"010622000000001317{day:%y%m%d}10L2")
        self.assertEqual(out["away"]["boxes"], 0)
        self.assertIn(LEFT, out["away"]["said"])
        self.assertEqual((out["back"]["boxes"], len(out["back"]["red"])), (0, 1))
        self.assertEqual((self.lines(out["asked"]["sale"]), out["asked"]["bill"], out["asked"]["red"]), (["ZENTROVEX"], ["ZENTROVEX"], []))

    def test_a_box_the_camera_had_read_behind_another(self):
        out = self.play(CAMERA)
        self.assertIn("قُرئت علبة بعدها ولم تُسجَّل: امسحها مرة أخرى", out["said"])
        self.assertEqual((self.lines(out["sale"]), out["bill"]), (["CORVANOL"], ["CORVANOL"]))
