"""A box is answered by its own closing, never by the closing of the one before it (found in a red run of the suite, 25/12/2026).

The box of an approval is one element, used again for the next question. The browser says that a box was closed a frame after it, and when the next one of the
same write stood open by then, that word was taken for its own: the owner's PIN was right, the server took it, and the discount, or the return whose money was
in the customer's hand, was never written, in silence. The same word took away what closes a box with its screen: the second one stayed over the next screen."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts, people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

PW, PIN = "Staff-Pass-2026", "9753"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, what, PIN] = process.argv.slice(1), out = { errors: [] };
""" + LOGIN + r"""
  p.on('pageerror', (e) => out.errors.push(e.message));
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  // the browser's word comes when the next box stands open already: by itself in one run of two, here every time (with no next box: after a second)
  const LATE = () => addEventListener('close', (e) => {
    const box = e.target, since = Date.now();
    if (!e.isTrusted || box.id !== 'approveDlg') return;
    e.stopImmediatePropagation();
    const give = () => (box.open || Date.now() - since > 1000 ? box.dispatchEvent(new Event('close')) : setTimeout(give, 4)); give();
  }, true);
  await p.addInitScript(LATE); await p.evaluate(LATE);
  const sent = []; p.on('request', (r) => { if (/\/api\/sales\//.test(r.url()) && r.method() !== 'GET' && !/"preview":true/.test(r.postData() || '')) sent.push(r.headers()['x-approval'] ? 'approved' : 'asked'); });
  // the next box, never the same one twice; and his PIN in it
  const box = async () => { await p.waitForFunction(() => { const f = document.querySelector('#approveDlg[open] form'); return f && !f.dataset.seen && (f.dataset.seen = 1); }, null, { timeout: 15000 }); return p.innerText('#approveDlg'); };
  const approve = async () => { await p.fill('#approveDlg [name=pin]', PIN); await p.click('#approveDlg [value=ok]'); };
  const rest = async (name, did) => { await did(); await p.waitForTimeout(1300); out[name] = { boxes: await p.locator('dialog[open]').count(), sent: sent.splice(0) }; };
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# the invoice changes on another device between the box and his PIN: the box comes back with the words of now
DISCOUNT = HEAD + r"""
  const onHisPhone = (units) => p.evaluate(([path, n]) => fetch(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ qty_base: n }) }).then((r) => r.status), [what, units]);
  const again = async (percent, units, name, did) => {
    await p.goto(base + '/#/home'); await p.waitForSelector('#app h1, #app h2'); await p.goto(base + '/#/pos'); await p.waitForSelector('table.cart [data-disc]');
    await p.click('table.cart [data-disc]'); await p.keyboard.press('Control+A'); await p.keyboard.type(percent); await p.keyboard.press('Tab');
    const first = await box(); await onHisPhone(units); sent.length = 0; await approve(); const second = await box(); await rest(name, did); Object.assign(out[name], { first, second });
    out[name].line = await p.evaluate(async (sale) => { const l = (await (await fetch(sale)).json()).lines[0]; return [l.qty_base, l.discount_bp]; }, what.split('/lines/')[0]);
  };
  await again('10', 20, 'approved', approve);
  await again('20', 10, 'no', () => p.click('#approveDlg [value=cancel]'));
  await again('20', 8, 'left', () => p.goBack());
""" + TAIL

# a late return of a colleague's invoice needs two rights: a box to open it, then two for the one save
RETURN = HEAD + r"""
  await p.goto(base + '/#/sales/' + what); await box(); await approve(); await p.waitForSelector('[data-ret]'); await p.fill('[data-ret]', '1'); await p.fill('#rReason', 'العميل غيّر رأيه');
  await p.click('#rGo'); await p.waitForSelector('#rConfirm[open]'); await p.waitForTimeout(1100); await p.click('#rConfirm [value=ok]');
  out.first = await box(); await approve(); out.second = await box(); await rest('return', approve);
  out.papers = await p.locator('[data-print=return]').count();
""" + TAIL


@needs_browser
class TestABoxHearsItsOwnClosing(APICase):
    def setUp(self):
        super().setUp()
        people.set_pin(self.db, self.ctx, self.ctx.user_id, PIN)
        asst = people.add_user(self.db, self.ctx, username="asst", full_name="كريم سامي", password=PW, role_code="assistant")
        people.set_discount(self.db, self.ctx, asst, 500)                          # a limit of his own, so the field is there
        people.add_user(self.db, self.ctx, username="hany", full_name="هاني سامي", password=PW, role_code="pharmacist")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Zentrovex 20mg 20 tab", "pack_size": 2, "base_unit_name": "شريط", "public_price": 9000}, force=True)
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.item, "A", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=40, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)

    def open_invoice(self, ctx):
        s = Sales(self.db)
        sale = s.create(ctx)
        return s, sale, s.add_line(ctx, sale, self.item, packs=1)["lines"][0]["id"]

    def run_it(self, script, what):
        out = run_node(self, script, "asst", PW, what, PIN)
        self.assertEqual(out.pop("errors"), [])
        return out

    def test_the_box_that_comes_back(self):
        _, sale, line = self.open_invoice(self.login("asst", PW))
        out = self.run_it(DISCOUNT, f"/api/sales/{sale}/lines/{line}")
        self.assertEqual([[box in out[k].pop(which) for which, box in zip(("first", "second"), boxes)] for k, boxes in
                          (("approved", ("1 علبة", "10 علبة")), ("no", ("10 علبة", "5 علبة")), ("left", ("5 علبة", "4 علبة")))], [[True, True]] * 3)
        # approved, refused for the invoice had changed, asked again by itself, approved: it is on the line. «إلغاء», or «back», there: nothing is
        self.assertEqual(out, {"approved": {"boxes": 0, "sent": ["approved", "asked", "approved"], "line": [20, 1000]},
                               "no": {"boxes": 0, "sent": ["approved", "asked"], "line": [10, 1000]},
                               "left": {"boxes": 0, "sent": ["approved", "asked"], "line": [8, 1000]}})

    def test_a_save_that_needs_two_rights(self):
        s, sale, _ = self.open_invoice(self.login("hany", PW))
        done = s.complete(self.login("hany", PW), sale, paid_cash=9000)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET completed_at=? WHERE id=?", (accounts.iso(accounts.parse_iso(done["completed_at"]) - timedelta(days=30)), sale))
        out = self.run_it(RETURN, sale)
        self.assertNotEqual(out.pop("first"), out.pop("second"))
        self.assertEqual(out, {"return": {"boxes": 0, "sent": ["asked", "approved", "approved"]}, "papers": 1})
        self.assertEqual([r["total"] for r in self.db.all("SELECT total FROM sale_returns WHERE sale_id=?", (sale,))], [4500])      # one strip, once
