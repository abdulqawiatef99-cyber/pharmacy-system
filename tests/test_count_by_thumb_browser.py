"""A shelf counted with the thumb (the assistant's day, 24/12/2026).

On a phone the box he scans in stood at 662 px of 844 and its answers at 825, under the keyboard. And an item he had counted before opened as if it had
never been: nine boxes, then three found on another shelf, and the count held three with no word. Now the box stands first, the item's numbers and «حفظ» in
one row above the keyboard, and the second number is asked about: added or replaced, each button with what the count will hold. Synthetic data only."""
from app.catalog import service as catalog
from app.core import people
from app.core.errors import Conflict
from app.inventory.counting import Counting
from tests.helpers import OWNER_PW, DBTestCase, needs_browser
from tests.pos_browser import run_node
from tests.test_api import APICase

STAFF_PW = "Staff-Pass-2026"
SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, count, code] = process.argv.slice(1), b = await chromium.launch(), out = { errors: [] };
  for (const [name, o] of [['phone', { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }], ['small', { viewport: { width: 360, height: 640 }, hasTouch: true, isMobile: true }], ['counter', { viewport: { width: 1366, height: 768 } }]]) {
    const p = await (await b.newContext(o)).newPage(), at = (s) => p.evaluate((s) => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)]; }, s); p.on('pageerror', (e) => out.errors.push(e.message));
    await p.goto(base + '/'); await p.waitForSelector('#loginForm');
    await p.evaluate(async ([u, w]) => { await fetch('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) });
      const { organization, user } = await (await fetch('/api/me')).json(); localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); }, [user, pw]);
    await p.goto(base + '/#/counts/' + count); await p.reload(); await p.waitForSelector('#cntQ'); await p.waitForLoadState('networkidle').catch(() => {}); await p.waitForTimeout(200);
    const got = out[name] = { box: await at('#cntQ'), cam: await at('#cntCam'), cancel: await at('#cntCancel'), wide: await p.evaluate(() => document.documentElement.scrollWidth - innerWidth) };
    const open = async (text) => { await p.fill('#cntQ', text); await p.press('#cntQ', 'Enter'); };
    await open('shelf'); await p.waitForSelector('#cntPick button'); got.answer = await at('#cntPick button');
    await open(code); await p.waitForSelector('#cntSave'); got.item = [await at('#cntQtyP'), await at('#cntQty'), await at('#cntSave')];
    if (name !== 'phone') { await p.context().close(); continue; }
    const write = async (n) => { if (!await p.$('#cntSave')) await open(code); await p.waitForSelector('#cntSave'); await p.fill('#cntQtyP', String(n)); await p.fill('#cntQty', ''); await p.press('#cntQtyP', 'Enter'); };
    const gone = () => p.waitForFunction(() => !document.querySelector('#cntSave')), asked = () => p.waitForSelector('dialog[open] .cnt-twice');
    const held = () => p.evaluate(async (id) => (await (await fetch(`/api/counts/${id}/items?offset=0&limit=50`)).json()).items.find((i) => i.name_en === 'Shelf One').counted_qty, count);
    // ---- the first time nothing is asked
    await write(9); await gone(); got.first = await held();
    // ---- three more: the question says both numbers, and a stray Enter presses nothing
    await write(3); await asked(); got.words = (await p.evaluate(() => document.querySelector('dialog[open]').innerText)).replace(/\s+/g, ' '); got.inside = await at('dialog[open] button[value=add]');
    await p.keyboard.press('Enter'); await p.waitForTimeout(250); got.stray = [await p.evaluate(() => !!document.querySelector('dialog[open]')), await held()];
    await p.tap('dialog[open] button[value=add]'); await gone(); got.added = await held();
    // ---- «رجوع» leaves his number in its box; then it replaces
    await write(5); await asked(); await p.tap('dialog[open] button[value=""]'); await p.waitForFunction(() => !document.querySelector('dialog[open]')); got.back = [await p.inputValue('#cntQtyP'), await held()];
    await p.tap('#cntSave'); await asked(); await p.tap('dialog[open] button[value=replace]'); await gone(); got.replaced = await held();
    // ---- the same number again is asked about too, and the box goes with its screen
    await write(5); await asked(); await p.evaluate(() => { location.hash = '#/counts'; }); await p.waitForTimeout(600); got.left = [await p.evaluate(() => !!document.querySelector('dialog[open]')), await held()];
    await p.context().close();
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestTheSecondNumber(DBTestCase):
    def test_the_same_person_is_asked_before_his_number_is_replaced(self):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Shelf One", "public_price": 1000, "pack_size": 10})
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="رف", scope="items", item_ids=[item])

        def write(qty, **kw):
            return cnt.record(self.ctx, sid, item_id=item, qty=qty, **{"ask_before_replace": True, **kw})
        write(90)
        for qty in (30, 90, 0):
            with self.subTest(qty=qty), self.assertRaises(Conflict) as e:
                write(qty)
            self.assertEqual((e.exception.code, e.exception.details["qty"]), ("counted_before", 90))
        self.assertEqual(write(30, mode="add")["qty"], 120)
        self.assertEqual(write(30, recount=True)["qty"], 30)
        self.assertEqual(write(7, location="رف 2")["qty"], 7, "another place is another line: nothing is asked")
        self.assertEqual(cnt.record(self.ctx, sid, item_id=item, qty=40)["qty"], 40, "who does not ask for the question is not asked")
        live = self.db.all("SELECT location, qty FROM count_entries WHERE session_id=? AND superseded_by IS NULL ORDER BY location", (sid,))
        self.assertEqual([tuple(r) for r in live], [("", 40), ("رف 2", 7)])

    def test_a_colleagues_number_is_asked_about_as_before(self):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Shelf One", "public_price": 1000})
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="رف", scope="items", item_ids=[item])
        cnt.record(self.ctx, sid, item_id=item, qty=9, ask_before_replace=True)
        people.add_user(self.db, self.ctx, username="helper", full_name="Helper", password=STAFF_PW, role_code="assistant")
        with self.assertRaises(Conflict) as e:
            cnt.record(self.login("helper", STAFF_PW), sid, item_id=item, qty=3, ask_before_replace=True)
        self.assertEqual(e.exception.code, "already_counted")


@needs_browser
class TestACountByThumb(APICase):
    def test_all_of_it_stands_over_the_keyboard_and_nothing_is_lost(self):
        ids = [catalog.create_item(self.db, self.ctx, {"name_en": n, "public_price": 1000, "pack_size": 10}) for n in ("Shelf One", "Shelf Two", "Shelf Three")]
        catalog.add_barcode(self.db, self.ctx, ids[0], "6221043010397")
        sid = Counting(self.db).create(self.ctx, title="رف 3", scope="items", item_ids=ids)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, sid, "6221043010397")
        self.assertEqual(out["errors"], [])
        for name, width, seen in (("phone", 390, 490), ("small", 360, 400)):            # what a keyboard leaves of the glass
            with self.subTest(phone=name):
                got = out[name]
                self.assertEqual(got["wide"], 0)
                for what, box in [("the box", got["box"]), ("the camera", got["cam"]), ("the first answer", got["answer"])] + list(zip(("boxes", "units", "save"), got["item"])):
                    self.assertTrue(box[0] >= 0 and box[2] <= width and box[1] >= 100 and box[3] <= seen, (what, box))
                self.assertLess(abs(got["box"][3] - got["cam"][3]), 4, "the camera stands beside the box")
                self.assertEqual(len({b[3] // 4 for b in got["item"]}), 1, "the numbers and «حفظ» in one row")
                self.assertGreater(got["cancel"][1], got["box"][3], "«إلغاء الجرد» is not the first thing under his thumb")
        got = out["phone"]
        self.assertEqual((got["first"], got["added"], got["replaced"]), (90, 120, 50))
        for words in ("جُرد من قبل في المكان نفسه: 9 علبة", "كتبت الآن: 3 علبة", "المجموع: 12 علبة", "فيبقى: 3 علبة"):
            self.assertIn(words, got["words"])
        self.assertTrue(got["inside"][0] >= 0 and got["inside"][2] <= 390)
        self.assertEqual(got["stray"], [True, 90], "a second Enter answered the question by itself")
        self.assertEqual(got["back"], ["5", 120])
        self.assertEqual(got["left"], [False, 50])
        self.assertLess(out["counter"]["cancel"][1], out["counter"]["box"][1], "the counter's screen is as it was")
