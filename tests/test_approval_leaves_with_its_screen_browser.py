"""The box that asks for an approval leaves with the screen it was asked on (the independent review of the boxes, 24/12/2026).

An assistant confirmed the return of a colleague's invoice on a phone, «يحتاج إلى موافقة» opened, and he pressed «back». The box stayed over the list of
invoices, and the owner's PIN typed there wrote the return. The same for the box of a PIN session, and for the shift's boxes that take a reason and a PIN."""
import json
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts, people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

PW, PIN, OWN_PIN = "Staff-Pass-2026", "9753", "8642"
NOTE = "العملية محتاجة موافقة وانت سبت شاشتها، افتحها تاني"
SHORT = "الفكة للشيفت الجاي ناقصة"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, login, sold, pin] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  const p = await (await b.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })).newPage();
  p.on('pageerror', (e) => out.errors.push(e.message)); p.on('dialog', (d) => d.accept());
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async (who) => { await fetch('/api/auth/' + (who.pin ? 'pin' : 'login'), { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify(who) });
    const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, JSON.parse(login));
  await p.goto(base + '/#/home'); await p.waitForSelector('#app h1, #app h2');
  const writes = []; p.on('request', (r) => { if (r.method() !== 'GET' && /\/api\/(sales|cash)\//.test(r.url())) writes.push(new URL(r.url()).pathname.split('/').at(-1)); });
  const go = async (hash) => { await p.evaluate((h) => { location.hash = h; }, hash); await p.waitForTimeout(400); };
  const said = () => p.evaluate(() => { const t = document.querySelector('#toast'); return t && !t.hidden ? [t.className, t.innerText] : null; });
  const quiet = () => p.evaluate(() => { document.querySelector('#toast').hidden = true; });
  // the phone's «back» with the box open: what is left of it, what is said, and what is sent from there on
  const back = async (name, box, to) => {
    await p.waitForSelector(box + '[open]', { timeout: 15000 }); await quiet(); const n = writes.length;
    await p.goBack(); await p.waitForFunction((h) => location.hash === h, to); await p.waitForTimeout(500);
    out[name] = { boxes: await p.locator('dialog[open]').count(), said: await said(), sent: writes.slice(n) };
  };
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

RETURN = HEAD + r"""
  const approve = async () => { await p.waitForSelector('#approveDlg[open]', { timeout: 15000 }); await p.fill('#approveDlg [name=pin]', pin); await p.click('#approveDlg button[value=ok]'); };
  const confirm = async () => { await go('#/sales/' + sold); await approve(); await p.waitForSelector('[data-ret]'); await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'العميل غيّر رأيه');
    await p.click('#rGo'); await p.waitForSelector('#rConfirm[open]'); await p.click('#rConfirm [value=ok]'); await p.waitForSelector('#approveDlg[open]', { timeout: 15000 }); };
  await go('#/sales'); await go('#/sales/' + sold); await back('reading', '#approveDlg', '#/sales');
  await confirm(); await back('return', '#approveDlg', '#/sales');
  // the PIN is being checked when he leaves: nothing is written
  let late = 0; await p.route('**/api/approvals/check', async (r) => { if (late) await new Promise((ok) => setTimeout(ok, late)); await r.continue(); });
  const leaves = async (name) => { late = 700; await approve(); const n = writes.length; await back(name, '#approveDlg', '#/sales'); await p.waitForTimeout(900); out[name].sent = writes.slice(n); late = 0; };
  await confirm(); await leaves('return, checked');
  await go('#/sales/' + sold); await leaves('reading, checked');
  // he is back before the check has answered: its answer was for the box that has gone, and the one before him waits for a PIN of its own
  await go('#/sales/' + sold); late = 1600; await approve(); await p.goBack(); await go('#/sales/' + sold); await p.waitForSelector('#approveDlg[open]'); late = 0; await p.waitForTimeout(1600); out.again = await p.locator('#approveDlg[open]').count();
  // «إلغاء», and then his work where the box stands: once
  await p.click('#approveDlg [value=cancel]'); await p.waitForTimeout(300); out.cancelled = await p.locator('dialog[open]').count();
  await go('#/sales'); await confirm(); await approve(); await p.waitForFunction(() => !document.querySelector('dialog[open]')); await p.waitForTimeout(900); out.at = await p.evaluate(() => location.hash);
""" + TAIL

PIN_SESSION = HEAD + r"""
  await go('#/pos'); await go('#/suppliers'); await back('pin', '#pinLimitedDlg', '#/pos');
  await go('#/suppliers'); await p.click('#pinLimitedDlg [value=approve]'); await back('then', '#approveDlg', '#/pos');
  // a write that the PIN sign-in holds back (the server's answer is given here: at the sale it holds back nothing of his)
  await p.route(/\/api\/sales\/[^/]+$/, async (r) => (r.request().method() === 'PATCH' ? r.fulfill({ status: 403, json: { error: { code: 'pin_session_limited', message: 'كلمة المرور', details: { permission: 'x', label: 'x', challenge: 'c' } } } }) : r.continue()));
  await go('#/sales'); await go('#/pos'); if (!await p.isVisible('#posSide [data-kind=delivery]')) await p.click('#posDetailsToggle'); await p.click('#posSide [data-kind=delivery]'); await back('write', '#pinLimitedDlg', '#/sales');
""" + TAIL

# the shift's boxes: he presses, and leaves (or cancels) while the answer of one request is still on its way. What is open, said and sent from there on
EARLY = r"""
  const sent = []; p.on('request', (r) => { if (r.method() !== 'GET' && /\/api\/(cash\/(open|close)|approvals\/check)$/.test(r.url())) sent.push(r.url().split('/').at(-1)); });
  let hold = null, go_on = null, answer = null;
  await p.route(/\/api\/(cash|approvals)\//, async (r) => {
    if (!hold || !r.request().url().endsWith(hold)) return r.continue();
    hold = null; await new Promise((ok) => { go_on = ok; }); const a = answer; answer = null; return a ? r.fulfill(a) : r.continue();
  });
  const early = async (name, what, press, leave = async () => { await p.goBack(); await p.waitForFunction(() => location.hash === '#/home'); }) => {
    await quiet(); go_on = null; hold = what; await press(); while (!go_on) await p.waitForTimeout(20);
    const n = sent.length; await leave(); await quiet(); go_on(); await p.waitForTimeout(900);
    out[name] = { boxes: await p.locator('dialog[open]').count(), said: await said(), sent: sent.slice(n) };
  };
"""

SHIFT = HEAD + EARLY + r"""
  const count = async () => { await go('#/shift'); await p.fill('#shClose [data-d="20000"]', '1'); await p.uncheck('#shClose [name=ho]').catch(() => {}); await p.click('#shClose button.btn.big');
    await p.waitForSelector('#floatWhy[open]', { timeout: 15000 }); await p.fill('#floatWhy [name=why]', 'فكة ناقصة'); };
  await count(); await back('float', '#floatWhy', '#/home');
  const reason = async (pin) => { await count(); await p.click('#floatWhy button[value=ok]'); await p.waitForSelector('#delivWhy[open]', { timeout: 15000 }); await p.fill('#delivWhy [name=why]', 'المندوب لسه في الطريق'); await p.fill('#delivWhy [name=pin]', pin); };
  await reason(pin); await back('close', '#delivWhy', '#/home');
  const ok = (box) => () => p.click(box + ' button[value=ok]');
  await reason(pin); await early('check', '/approvals/check', ok('#delivWhy'));
  await reason(pin); await early('cancel', '/approvals/check', ok('#delivWhy'), () => p.click('#delivWhy button[value=cancel]'));
  await reason(pin); await early('try', '/cash/close', ok('#delivWhy'));
  await count(); await early('first', '/cash/close', ok('#floatWhy'));
  await count(); await early('back again', '/cash/close', ok('#floatWhy'), async () => { await p.goBack(); await go('#/shift'); });      // another count of the drawer: the box of the first one is not for it
  // the server answers with the float: no box for its reason on another screen
  const float = { status: 409, json: { error: { code: 'float_short_needs_ack', message: 'أكّد النقص', details: { short: 100, target: 200 } } } };
  await reason(pin); answer = float; await early('float, try', '/cash/close', ok('#delivWhy')); await count(); answer = float; await early('float, first', '/cash/close', ok('#floatWhy'));
  await go('#/shift'); await p.fill('#shClose [data-d="20000"]', '1'); await p.uncheck('#shClose [name=ho]').catch(() => {}); await p.waitForTimeout(900); await early('preview', '/cash/float-preview', () => p.click('#shClose button.btn.big'));
  // a wrong PIN, and he leaves while it is being checked: the refusal has no box to stand in, so it is said
  await p.route('**/api/approvals/check', async (r) => { await new Promise((ok) => setTimeout(ok, 700)); await r.continue(); });
  // What was said before is taken away first and the refusal is waited for: on a slow machine it came after a fixed moment, and the yellow note of the step before was read
  await reason('1111'); await quiet(); await p.click('#delivWhy button[value=ok]'); await p.waitForTimeout(300); await p.goBack();
  await p.waitForFunction(() => !document.querySelector('#toast').hidden, null, { timeout: 15000 }).catch(() => {}); await p.waitForTimeout(300); out.wrong = { boxes: await p.locator('dialog[open]').count(), said: await said() };
""" + TAIL

OPEN = HEAD + EARLY + r"""
  await go('#/shift'); await p.click('#shOpen button'); await p.waitForSelector('#openWhy[open]', { timeout: 15000 }); await p.fill('#openWhy [name=why]', 'المندوب لسه في الطريق'); await p.fill('#openWhy [name=pin]', pin);
  await back('open', '#openWhy', '#/home');
  const fill = async () => { await go('#/shift'); await p.click('#shOpen button'); await p.waitForSelector('#openWhy[open]', { timeout: 15000 }); await p.fill('#openWhy [name=why]', 'المندوب لسه في الطريق'); await p.fill('#openWhy [name=pin]', pin); };
  const ok = () => p.click('#openWhy button[value=ok]');
  await fill(); await early('check', '/approvals/check', ok);
  await fill(); await early('cancel', '/approvals/check', ok, () => p.click('#openWhy button[value=cancel]'));
  await fill(); await early('try', '/cash/open', ok);
  await go('#/home'); await go('#/shift'); await early('first', '/cash/open', () => p.click('#shOpen button'));
""" + TAIL


@needs_browser
class TestAnApprovalLeavesWithItsScreen(APICase):
    def setUp(self):
        super().setUp()
        people.set_pin(self.db, self.ctx, self.ctx.user_id, PIN)
        people.add_user(self.db, self.ctx, username="asst", full_name="كريم سامي", password=PW, role_code="assistant")
        self.ph = people.add_user(self.db, self.ctx, username="hany", full_name="هاني سامي", password=PW, role_code="pharmacist", pin=OWN_PIN)
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Zentrovex 20mg 20 tab", "pack_size": 2, "base_unit_name": "شريط", "public_price": 5000}, force=True)
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "A", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=40, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)

    def run_it(self, script, who, sold=""):
        out = run_node(self, script, json.dumps(who), sold, PIN)
        self.assertEqual(out.pop("errors"), [])
        return out

    def sell(self, ctx, **more):
        s = Sales(self.db)
        sid = s.create(ctx)
        s.add_line(ctx, sid, self.item, packs=2)
        if more:
            s.set_details(ctx, sid, more)
        s.complete(ctx, sid, paid_cash=10000)
        return sid

    def test_a_return_of_a_colleagues_invoice(self):
        sold = self.sell(self.login("hany", PW))
        out = self.run_it(RETURN, {"username": "asst", "password": PW}, sold)
        for how in ("", ", checked"):
            with self.subTest(how=how):
                self.assertEqual(out["reading" + how], {"boxes": 0, "said": None, "sent": []})            # he only looked: nothing to say
                self.assertEqual(out["return" + how], {"boxes": 0, "said": ["warn", NOTE], "sent": []})
        self.assertEqual((out["again"], out["cancelled"], out["at"]), (1, 0, f"#/sales/{sold}"))
        self.assertEqual([r["total"] for r in self.db.all("SELECT total FROM sale_returns WHERE sale_id=?", (sold,))], [2500])     # one strip, once

    def test_the_box_of_a_pin_session(self):
        out = self.run_it(PIN_SESSION, {"user_id": self.ph, "pin": OWN_PIN})
        self.assertEqual(out.pop("write"), {"boxes": 0, "said": ["warn", NOTE], "sent": []})
        self.assertEqual(out, {name: {"boxes": 0, "said": None, "sent": []} for name in ("pin", "then")})

    def test_the_boxes_of_the_shift(self):
        self.sell(self.ctx, kind="delivery", delivery={"address": "عنوان", "fee": 0})
        shift = lambda: self.db.one("SELECT status FROM cash_shifts ORDER BY rowid DESC LIMIT 1")["status"]      # noqa: E731
        out = self.run_it(SHIFT, {"username": "asst", "password": PW})
        wrong = out.pop("wrong")
        self.assertEqual((wrong["boxes"], wrong["said"][0]), (0, "error"))
        self.assertIn("الرقم السري غير صحيح", wrong["said"][1])
        left = {name: {"boxes": 0, "said": ["warn", NOTE], "sent": []} for name in ("check", "try", "first")}
        again = {"back again": left["first"]}
        self.assertEqual((out, shift()), ({**{name: {"boxes": 0, "said": None, "sent": []} for name in ("float", "close", "cancel")}, **left, **again, "preview": {"boxes": 0, "said": ["warn", SHORT], "sent": []},
                                           **{name: {"boxes": 0, "said": ["error", "أكّد النقص"], "sent": []} for name in ("float, try", "float, first")}}, "open"))
        CashDrawer(self.db).close(accounts.with_approval(self.db, self.login("asst", PW), self.ctx.user_id, PIN), 0, note="المندوب لسه في الطريق", float_ack=True)
        out = self.run_it(OPEN, {"username": "asst", "password": PW})
        self.assertEqual((out, shift()), ({**{name: {"boxes": 0, "said": None, "sent": []} for name in ("open", "cancel")}, **left}, "closed"))
