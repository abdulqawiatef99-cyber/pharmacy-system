"""The three steps of the expired returns on the counter's screen and on a phone (request 112): put apart, ask, received; and the
group write-off names what waits for a supplier. Synthetic data."""
from datetime import timedelta
from unittest.mock import patch

from app.core.clock import local_today
from app.inventory import service as inventory
from app.procurement import expired_returns as er
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase
from tests.test_cost_layers import Case

TODAY = local_today()
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, width, height, phone, code] = process.argv.slice(1);
  const b = await chromium.launch(), out = { errors: [], asked: [] };
  const ctx = await b.newContext({ viewport: { width: +width, height: +height }, hasTouch: phone === '1', isMobile: phone === '1' }), p = await ctx.newPage();
  p.on('pageerror', (e) => out.errors.push(e.message));
  p.on('request', (r) => { const u = new URL(r.url()); if (/^\/(expired-re|early-request)/.test(u.pathname)) out.asked.push(u.pathname.split('/')[1] + u.search); });
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  await p.goto(base + '/#/expired-returns'); await p.reload(); await p.waitForSelector('#erBody [data-pick]');
  const at = (s) => p.locator(s).first(), go = async (s) => { await at(s).scrollIntoViewIfNeeded(); await at(s).click(); };
  const wide = async (k) => { (out.wide ||= {})[k] = await p.evaluate(() => [document.documentElement.scrollWidth - innerWidth,
    [...document.querySelectorAll('#app button, #app input, #app select')].filter((e) => { const r = e.getBoundingClientRect(); return r.width && (r.right > innerWidth + 1 || r.left < -1); }).map((e) => e.outerHTML.slice(0, 80))]); };
  const heads = () => p.evaluate(() => [...document.querySelectorAll('#erBody h2')].slice(0, 3).map((h) => +h.innerText.match(/\((\d+)\)/)[1]));
  out.closed = await p.evaluate(() => ({ boxes: [...document.querySelectorAll('[data-pick]')].every((e) => e.disabled), put: document.querySelector('#erPut').disabled }));
  await wide('closed');
  await go('#erTog'); await p.waitForFunction(() => !document.querySelector('[data-pick]').disabled);
  out.first = await p.evaluate(() => [...document.querySelectorAll('[data-pick]')].map((e) => { const r = e.closest('tr'); return { row: r.innerText.replace(/\s+/g, ' '), offers: r.querySelectorAll('[data-sup] option').length, box: r.querySelector('[data-box]').value }; }));
  out.names = await p.evaluate(() => getComputedStyle(document.querySelector('#erBody .on-phone')).display);
  // the list by a name; a code of no item on it says so
  await p.fill('#erQ', 'bought'); out.found = await p.evaluate(() => [...document.querySelectorAll('[data-er]')].filter((r) => r.getBoundingClientRect().height).length); await p.fill('#erQ', '');
  await p.fill('#erQ', '6229999999990'); await p.press('#erQ', 'Enter'); await p.waitForFunction(() => /ليس في قائمة المنتهي/.test(document.querySelector('#toast')?.innerText || ''));
  // 1. the bought one as it stands; the moved one by its box: its square code finds the row and writes the maker's number; two of the
  // three are on the shelf, and the supplier is chosen by hand
  await go('[data-pick="0"]');
  await p.fill('#erQ', code); await p.press('#erQ', 'Enter'); await p.waitForFunction(() => document.querySelector('[data-box="1"]').value);
  out.scanned = await p.evaluate(() => [document.querySelector('[data-box="1"]').value, document.querySelector('#erQ').value]);
  await go('[data-less="1"]'); await p.fill('[data-qty="1"]', '2');
  await p.selectOption('[data-sup="1"]', await p.evaluate(() => [...document.querySelectorAll('[data-sup="1"] option')].pop().value)); await p.fill('[data-no="1"]', 'B-77');
  out.chosen = await p.evaluate(() => [[...document.querySelectorAll('[data-pick]')].map((e) => e.checked), document.querySelector('#erPut').innerText]);
  await go('#erPut'); await p.waitForSelector('[data-ask]'); out.put = await heads(); await wide('register');
  // 2. one request to the first supplier, printed at once
  await go('[data-ask]'); await p.waitForSelector('[data-print]'); await p.waitForFunction(() => document.querySelector('#printFrame')?.contentDocument?.querySelector('.sheet'));
  out.paper = await p.evaluate(() => document.querySelector('#printFrame').contentDocument.body.innerText.replace(/\s+/g, ' ')); out.ask = await heads();
  // 3. his receipt: one box of the two
  await go('[data-took-open]'); await p.waitForSelector('form[data-form]:not([hidden])'); await wide('receipt');
  await p.fill('[data-receipt]', 'R-5'); await p.fill('[data-took]', '1'); await go('[data-save]');
  await p.waitForFunction(() => !document.querySelector('form[data-form]')); out.took = await heads();
  out.ended = await p.evaluate(() => [...document.querySelectorAll('#erBody details')].map((d) => d.querySelector('summary').innerText));
  await go('#erReg'); await p.waitForFunction(() => /سجل/.test(document.querySelector('#printFrame')?.contentDocument?.title || ''));
  // 4. what will not sell by its date, while it is still good
  await go('#erEarlyGo'); await p.waitForSelector('[data-early]'); out.early = await p.evaluate(() => document.querySelector('#erEarly').innerText.replace(/\s+/g, ' ')); await wide('early');
  await go('[data-early]'); await p.waitForFunction(() => /استرداد/.test(document.querySelector('#printFrame')?.contentDocument?.title || ''));
  await p.goto(base + '/#/expired-zero'); await p.waitForSelector('#ezBody table'); out.kept = await p.evaluate(() => document.querySelector('[data-ez-kept]')?.innerText || '');
  await p.goto(base + '/#/reports'); await p.waitForSelector('[data-exp-returns]');
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# a lot received before its item's pack was corrected: its row says why, and nothing chooses it
STUCK = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch(), out = { errors: [] };
  const p = await (await b.newContext({ viewport: { width: 1366, height: 768 } })).newPage();
  p.on('pageerror', (e) => out.errors.push(e.message));
  await p.goto(base + '/'); await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
  await p.goto(base + '/#/expired-returns'); await p.reload(); await p.waitForSelector('#erBody [data-stuck]');
  out.row = await p.evaluate(() => { const r = document.querySelector('[data-stuck]').closest('tr');
    return { text: r.innerText.replace(/\s+/g, ' '), pick: r.querySelector('[data-pick]').disabled, box: r.querySelector('[data-box]').disabled,
      sup: !!r.querySelector('[data-sup]'), less: !!r.querySelector('[data-less]'), link: r.querySelector('[data-stuck] a').getAttribute('href') }; });
  await p.locator('#erAll').check();
  out.all = await p.evaluate(() => [[...document.querySelectorAll('[data-pick]')].map((e) => e.checked), document.querySelector('#erPut').innerText]);
  // its box is scanned: the row is found and shown, and still not chosen
  await p.fill('#erQ', '6229876543210'); await p.press('#erQ', 'Enter'); await p.waitForFunction(() => !document.querySelector('#erQ').value);
  out.scanned = await p.evaluate(() => document.querySelector('[data-stuck]').closest('tr').querySelector('[data-pick]').checked);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheThreeSteps(APICase, Case):
    def setUp(self):
        super().setUp()
        rules = patch.dict(er.RULES, starts="2020-01-01")
        rules.start(), self.addCleanup(rules.stop)
        self.bought, self.moved = self.item("Zan Bought Tab"), self.item("Zan Moved Tab")
        self.buy(self.bought, 2, 8000, lot="KX1")
        near = self.item("Zan Near Tab")
        self.buy(near, 3, 7000, lot="NR1")
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, item_id, barcode) VALUES (?,?,'6221234567890')", (self.ctx.org_id, self.moved))
            for item, lot, days in ((self.moved, "1-12", 3), (self.moved, "1-13", 4)):
                b = inventory.get_or_create_batch(self.db, self.ctx, item, lot, (TODAY - timedelta(days=days)).isoformat())
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=3, batch_id=b, movement_type="opening")
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY - timedelta(days=9)).isoformat(), self.bought))
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY + timedelta(days=70)).isoformat(), near))

    def steps(self, width, height, phone):
        code = f"0106221234567890{TODAY - timedelta(days=4):17%y%m%d}10MK9"          # the square code of a box of the lot that ended four days ago
        o = run_node(self, SCRIPT, "owner", OWNER_PW, str(width), str(height), "1" if phone else "0", code)
        self.assertEqual((o["names"], o["found"], o["scanned"]), ("block" if phone else "none", 1, ["MK9", ""]))
        self.assertEqual(o["errors"], [])
        self.assertEqual(o["closed"], {"boxes": True, "put": True})
        self.assertEqual([r["box"] for r in o["first"]], ["KX1", "", ""], "the counter of the old program is never shown as the maker's number")
        self.assertIn("T1", o["first"][0]["row"])
        self.assertEqual(o["chosen"], [[True, True, False], "سجّل المختار في سجل المنتهي (2)"])
        self.assertEqual((o["put"], o["ask"], o["took"]), ([2, 2, 0], [2, 1, 1], [3, 1, 0]))
        for words in ("طلب استلام أدوية منتهية الصلاحية رقم 1", "Zan Bought Tab", "KX1", "T1", "إخطار بأدوية منتهية الصلاحية"):
            self.assertIn(words, o["paper"])
        self.assertEqual(o["ended"][0], "طلبات انتهت (1)")
        self.assertIn("1 تشغيلة معزولة", o["kept"])
        r = self.db.one("SELECT qty_base, box_batch, invoice_no, source FROM expired_register WHERE item_id=?", (self.moved,))
        self.assertEqual(tuple(r), (2, "MK9", "B-77", "typed"))
        self.assertEqual([a.split("?")[0] for a in o["asked"]], ["expired-request", "expired-register", "early-request"])
        for words in ("مورد تجربة أ", "ZAN NEAR TAB", "3 علبة", "باقي 70 يوم", "T2"):
            self.assertIn(words, o["early"])
        self.assertEqual(self.db.one("SELECT sum(qty) q FROM stock_balances WHERE item_id=?", (self.bought,))["q"], 1)
        self.assertEqual(self.db.one("SELECT reason FROM supplier_return_lines")["reason"], "expired")
        self.assertEqual({k: v[0] <= 0 and v[1] == [] for k, v in o["wide"].items()}, {"closed": True, "register": True, "receipt": True, "early": True}, o["wide"])

    def test_at_the_counter(self):
        self.steps(1366, 768, False)

    def test_on_a_phone(self):
        self.steps(390, 844, True)

    def test_a_lot_whose_pack_was_corrected_since_is_said_and_never_chosen(self):
        """REVIEW on 974 (24/12/2026): half of such a lot stood as «no invoice», was written and asked for, and refused at the receipt."""
        from app.catalog import repack
        it = self.item("Zan Packed Tab")
        self.buy(it, 3, 8000, lot="PK1")
        repack.correct_pack(self.db, self.ctx, it, 2, "العلبة شريطان")
        with self.db.transaction():
            self.db.execute("INSERT INTO item_barcodes (org_id, item_id, barcode) VALUES (?,?,'6229876543210')", (self.ctx.org_id, it))
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY - timedelta(days=9)).isoformat(), it))
        er.set_enabled(self.db, self.ctx, True)
        o = run_node(self, STUCK, "owner", OWNER_PW)
        self.assertEqual(o["errors"], [])
        row = o["row"]
        self.assertEqual((row["pick"], row["box"], row["sup"], row["less"], row["link"]), (True, True, False, False, "#/expired-zero"))
        for words in ("zan packed tab", "3 علبة", "مورد تجربة أ", "لا ترجع للمورد من هنا: عُدّل عدد وحدات العبوة بعد استلامها.", "صفّرها من", "تصفير المنتهي جماعي"):
            self.assertIn(words, row["text"].lower())
        picks, button = o["all"]
        self.assertEqual((len(picks), sum(picks), button), (4, 3, "سجّل المختار في سجل المنتهي (3)"), "«الكل» takes what may be chosen")
        self.assertFalse(o["scanned"])
        self.assertEqual(self.db.one("SELECT count(*) n FROM expired_register")["n"], 0)

    def test_more_lines_than_one_request_holds_go_out_in_two(self):
        """Codex on 974: a supplier with more than 200 lines in the register had a button that was always refused. Here one request holds one."""
        two = self.item("Zan Second Tab")
        self.buy(two, 1, 5000, lot="KX2")
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=?", ((TODAY - timedelta(days=9)).isoformat(), two))
        er.set_enabled(self.db, self.ctx, True)
        er.set_aside(self.db, self.ctx, [{"batch_id": w["batch_id"], "qty_base": w["qty"], "line_id": w["line_id"], "box_batch": w["box_batch"]}
                                         for w in er.board(self.db, self.ctx)["waiting"] if w["line_id"]])
        with patch("app.procurement.returns.MAX_LINES", 1):
            said = run_node(self, SCRIPT.split("  const at = ")[0] + r"""
  const press = async (n) => { await p.click('[data-ask]'); await p.waitForFunction((n) => document.querySelectorAll('[data-print]').length === n, n); return p.innerText('#toast'); };
  out.said = [await press(1), await press(2)]; out.left = await p.$$eval('[data-ask]', (x) => x.length);
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
""", "owner", OWNER_PW, "1366", "768", "0", "")
        self.assertEqual((said["said"], said["left"], said["errors"]), (["✓ طلب رقم 1 بأول 1 سطر، وباقي 1: اضغط تاني لطلب جديد", "✓ طلب رقم 2"], 0, []))
