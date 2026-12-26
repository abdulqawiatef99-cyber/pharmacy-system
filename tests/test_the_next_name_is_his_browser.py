"""He adds a box at the sale and types the next medicine's name before the program has answered: what he types is his, whole, whenever the answer comes (26/12/2026).

The answer of the first box used to empty the search. One that came in the middle of the next name took its first letters with it, what was left of the name («zeta» of
«Kolzeta») found another medicine, and Enter put it on the bill, with no word; one in the middle of the next box's code left the end of that code, and it can be another item's
own. The server's answer is held here until he has typed as much as the case wants: nothing counts a time. Every name here is invented."""
import re
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import needs_browser
from tests.pos_browser import run_node
from tests.test_a_box_he_walked_away_from_browser import HEAD, NOT_OPEN, TAIL
from tests.test_api import APICase

PW = "Seller-Pass-2026"
#        name, code, how many are left, more
SHELF = (("Kolbarin 20 tab", "6220000000204", 60, {"active_ingredient": "kolbarin"}), ("Kolzeta 10mg 20 tab", "6220000000044", 60, {}), ("Zeta 5mg 20 tab", "6220000000501", 60, {}),
         ("Probemol 20 tab", "6220000000105", 60, {"active_ingredient": "kolbarin"}), ("Corvanol 5mg 30 tab", "6220000000068", 60, {}), ("Corvanol 10mg 30 tab", "6220000000075", 60, {}),
         ("Lastbox 20 tab", "6220000000112", 1, {}), ("Stripanol 30 tab", "6220000000129", 60, {"pack_size": 3, "base_unit_name": "شريط"}), ("Quickanol 20 tab", "6220000000136", 60, {"quick_pin": 1}),
         ("Etaflam 5mg 20 tab", "6220000000150", 60, {}), ("Oxamol 20 tab", "6220000000167", 60, {}))

SAID = r"""
  await go('#/pos'); await quiet();
  const box = () => p.inputValue('#posQ'), cursor = () => p.evaluate(() => document.activeElement?.id || document.activeElement?.tagName), marked = () => p.evaluate(() => document.querySelector('#posRes .res.on b')?.innerText.trim().split(' ')[0] || '');
  const rows = () => p.locator('#posRes .res').count();
  const type = async (text) => { for (const k of text) { await p.keyboard.type(k); await wait(55); } }, listed = async (held = 0) => { await wait(330); await quiet(held); };
  const list = async (text, held = 0) => { await type(text); await p.waitForSelector('#posRes [data-add]'); await quiet(held); }, enter = () => p.keyboard.press('Enter'), all = () => p.keyboard.press('Control+A');
  const shelf = (n) => p.evaluate((n) => fetch('/api/test-shelf/' + n, { method: 'POST' }).then((r) => r.text()), n);
  const answered = (n = 1) => p.waitForFunction((n) => document.querySelectorAll('#posCart [data-rm]').length === n, n);
"""

NAMES = HEAD + SAID + r"""
  // the first box is taken in one way, «Kolzeta» is typed, and the answer of the first comes after so many of its letters; then Enter
  const one = async (name, take, letters, over = false) => {
    const sale = await next(), h = await take(); if (over) await all();
    for (const [i, k] of [...'Kolzeta'].entries()) { if (i === letters) { h.go(); await answered(); } await type(k); }
    if (letters > 6) { h.go(); await answered(); }
    await listed(); const o = out[name] = { sale, box: await box(), marked: await marked() }; await enter(); await quiet(); o.left = [await box(), await rows()]; o.bill = await bill();
  };
  const taken = (words, press) => async () => { await list(words); if (words === 'Kol' && await marked() !== 'KOLBARIN') await p.keyboard.press('ArrowDown'); const h = hold('line'); await press(); await h.came; return h; };
  await one('typed over it, the same beginning, 3', taken('Kol', enter), 3, true); await one('typed over it, the same beginning, 7', taken('Kol', enter), 7, true);
  await one('typed behind it, 1', taken('Kol', enter), 1); await one('typed behind it, 5', taken('Kol', enter), 5); await one('another name, 3', taken('Probem', enter), 3); await one('another name, 7', taken('Probem', enter), 7);
  await one('pressed with the mouse', taken('Probem', () => p.click('#posRes [data-add]')), 3);
  await one('a box and a strip', taken('Stripan', async () => { await p.keyboard.press('Alt+Enter'); await p.waitForSelector('dialog.qtydlg, dialog[open] .qtydlg'); await enter(); }), 4);
  await one('an alternative', taken('Probem', async () => { await p.click('#posRes [data-alt]'); await p.click('#posRes [data-aa]'); }), 3);
  await one('a quick button', async () => { const h = hold('line'); await p.click('#posQuick [data-q]'); await h.came; return h; }, 3);
  // Enter before the list has come: the only one he named goes on the invoice by itself. Two answers are on their way, one behind the other
  const early = (h) => async () => { await type('Probemol'); const i = hold('items'); await enter(); await i.came; return { go() { h.l = hold('line'); i.go(); h.l.came.then(() => h.l.go()); } }; };
  await one('Enter before the list, 3', early({}), 3); await one('Enter before the list, typed over it, 4', early({}), 4, true);
  { // the words of that Enter, and a name that begins with them, typed over them
    const sale = await next(); await type('Kolbarin'); const i = hold('items'); await enter(); await i.came; await all(); await type('Kol'); await type('b'); const l = hold('line'); i.go(); await l.came; await type('x'); l.go(); await answered(); await listed(); out.over = { sale, box: await box() }; }
  { // the same in one piece: a paste, a word that a phone's keyboard offers
    const sale = await next(); await type('Kolbarin'); const i = hold('items'); await enter(); await i.came; await all(); await p.keyboard.insertText('Kolbarin5'); i.go(); await answered(); await listed(); out.piece = { sale, box: await box() }; }
  { // or he took a letter of those words off, wrote it again, and went on
    const sale = await next(); await type('Kolbarin'); const i = hold('items'); await enter(); await i.came; await p.keyboard.press('Backspace'); await type('n5'); i.go(); await answered(); await listed(); out.corrected = { sale, box: await box() }; }
  { // the search's answer in the middle of the name, the invoice's after it
    const sale = await next(); await type('Probemol'); const i = hold('items'), l = hold('line'); await enter(); await i.came; await type('Ko'); i.go(); await l.came; const seen = await box(); await type('lzeta'); await listed(1); const list = await marked(); l.go(); await answered(); out.both = { sale, seen, box: await box(), list, still: await marked() }; await enter(); await quiet(); out.both.bill = await bill(); }
  { // several are named: what he types behind them is the rest of that name
    const sale = await next(); await type('corvanol'); const i = hold('items'); await enter(); await i.came; await type(' 5'); i.go(); await listed(); out.rest = { sale, box: await box(), marked: await marked() }; await enter(); await quiet(); out.rest.bill = await bill(); }
  { // the whole of the next name, and its Enter, before any answer
    const sale = await next(); await list('Kolb'); const a = hold('line'); await enter(); await a.came; await type('Kolzeta'); const b = hold('line'); await enter(); await b.came; b.go(); a.go(); await answered(2); await quiet(); out.ahead = { sale, bill: await bill(), box: await box() }; }
  { // the same name written again while its first box is on its way is a second box
    const sale = await next(); await type('Probemol'); const a = hold('line'); await enter(); await a.came; await type('Probemol'); const b = hold('line'); await enter(); await b.came; a.go(); b.go(); await quiet(); out.twice = { sale, box: await box() }; }
  { // and each of the two is one box, however often he presses, when the first is answered while the second is still looked for
    const sale = await next(); await type('Probemol'); const a = hold('line'); await enter(); await a.came; await type('Probemol'); const i = hold('items'); await enter(); await i.came; a.go(); await answered(); await quiet(1); await enter(); await wait(200); await enter(); await quiet(1); i.go(); await quiet(); out.each = { sale, box: await box() }; }
  { // the next customer's name, typed while his invoice is opening
    const sale = await next(); await list('Probem'); const h = hold('line'); await enter(); await h.came; const m = hold('make'); await p.keyboard.press('Insert'); await m.came; await type('Kolz'); h.go(); await quiet(1); await type('eta'); m.go(); await moved(sale); await listed();
    out.customer = { sale, second: await on(), box: await box() }; await enter(); await quiet(); out.customer.bill = await bill(); }
  { // his first box is a press of a button in that very moment, and the name comes after it
    const sale = await next(), m = hold('make'); await list('Kolz'); await p.keyboard.press('Insert'); await m.came; await p.click('#posQuick [data-q]'); await type('Kolz'); const h = hold('line'); m.go(); await h.came; await type('eta'); h.go(); await answered(); await listed(); out.button = { sale, second: await on(), box: await box() }; }
  { // that invoice never opened: what he chose for it is on no other, and its words are back
    const sale = await next(); await scan(PLAIN); await answered(); await p.route('**/api/sales', async (r) => { if (r.request().method() !== 'POST') return r.fallback(); while (!out.stop) await wait(20); await r.fulfill({ status: 409, json: { error: { code: 'x', message: 'تعذّر' } } }); });
    await p.keyboard.press('Insert'); await list('Kolb', 1); await enter(); await wait(100); const away = await box(); out.stop = true; await quiet(); out.closed = { sale, away, box: await box(), said: await said(), bill: await bill() }; }
""" + TAIL

PRESSES = HEAD + SAID + r"""
  { // until the answer comes Enter is the same press again, and Delete takes no other line out; after a scan Enter is for the payment, as ever
    const sale = await next(); await scan(PLAIN); await answered(); await quiet(); await list('Probem'); const h = hold('line'); await enter(); await h.came; for (const k of ['Enter', 'Enter', 'Delete']) { await wait(200); await p.keyboard.press(k); }
    const o = out.again = { sale, box: await box(), at: await cursor() }; await quiet(1); h.go(); await answered(2); await quiet(); o.bill = await bill(); await enter(); o.then = await cursor(); await p.focus('#posQ');
    await list('Corvanol 5'); const l = hold('line'); await enter(); await l.came; const s = hold('line'); await scan(OTHER.replace('0013', '0204')); await s.came; await wait(400); await enter(); o.pay = await cursor(); s.go(); l.go(); await quiet(); }
  { // refused, for the other counter has sold the last one: the words are back with their answers, and Enter asks again
    const sale = await next(); await list('Lastb'); await shelf(-1); const h = hold('line'); await enter(); await h.came; const o = out.refused = { sale, away: await box() }; h.go(); await quiet();
    Object.assign(o, { box: await box(), marked: await marked(), said: await said() }); await hush(); await enter(); await quiet(); o.again = await said(); await hush();
    // refused when he is at the next name already: that name is whole, and the refusal says of what it speaks
    const l = hold('line'); await enter(); await l.came; await type('Kolz'); l.go(); await quiet(); await type('eta'); await listed(); Object.assign(o, { next: await box(), named: await said() }); await enter(); await quiet(); o.bill = await bill(); await shelf(1); }
  { // refused after an Enter that came before its list
    await next(); await type('Lastbox'); const i = hold('items'); await enter(); await i.came; await shelf(-1); i.go(); await quiet(); const o = out.early = { box: await box(), said: await said() };
    // and with the next box scanned over its words before that answer
    await hush(); await shelf(1); const j = hold('items'); await enter(); await j.came; await shelf(-1); await scan(PLAIN); await answered(); j.go(); await quiet(); Object.assign(o, { left: await box(), named: await said() }); await shelf(1); }
  { // the next box is scanned, and the answer comes in the middle of its code
    const sale = await next(); await list('Probem'); const h = hold('line'); await enter(); await h.came; await keys(PLAIN.slice(0, 9)); h.go(); await answered(); await quiet(); await keys(PLAIN.slice(9) + '\n', 0); await quiet(); out.code = { sale, bill: await bill(), box: await box() }; }
  { // the same, when the first was an Enter before its list, and its words stood in the box
    const sale = await next(); await type('Probemol'); const i = hold('items'); await enter(); await i.came; await keys(PLAIN.slice(0, 9)); i.go(); await answered(); await quiet(); await keys(PLAIN.slice(9) + '\n', 0); await quiet(); out.codeEarly = { sale, bill: await bill(), box: await box() }; }
  { // and when the next one carries the shop's own label, which holds letters: it stands in the search in the place of those words when their answer comes
    const sale = await next(); await type('Probemol'); const i = hold('items'); await enter(); await i.came; const j = hold('items'); await keys(square + '\n'); await j.came; i.go(); await answered(); await quiet(1); const seen = await box() === square; j.go(); await answered(2); await quiet(); out.label = { sale, bill: await bill(), box: await box(), seen }; }
  { // a name typed after a scan: the answer of the scanned box leaves the name's list as it is
    const sale = await next(), h = hold('line'); await scan(OTHER.replace('0013', '0204')); await h.came; await type('Kolz'); await listed(1); h.go(); await answered(); await quiet(); out.scanned = { sale, box: await box(), marked: await marked() }; }
  { // a scan with the cursor in another box is no press on the words that stand in the search: they stay, and their answers go, as ever
    const sale = await next(); await list('Kolz'); await p.focus('#posCust'); await scan(OTHER.replace('0013', '0204')); await answered(); await quiet(); out.beside = { sale, box: await box(), rows: await rows() }; }
  { // an Enter that waits for its list, then a scan, then a name that begins with the words of that Enter
    const sale = await next(); await type('Kolbarin'); const i = hold('items'); await enter(); await i.came; await scan(PLAIN); await type('Kolbarin2'); i.go(); await answered(2); await quiet(); out.after = { sale, box: await box(), bill: await bill() }; }
""" + TAIL

# «Kolz» names Kolzeta alone, and what is left of that name is where another one begins
REST = HEAD + SAID + r"""
  const begun = async (letters, list) => { // Enter in the middle of a name before its list has come, the rest of it, and its Enter, on the list of it or before that
    const sale = await next(); await type('Kolz'); const i = hold('items'); await enter(); await i.came; for (const [n, k] of [...'eta'].entries()) { if (n === letters) { i.go(); await answered(); } await type(k); }
    if (letters > 2) { i.go(); await answered(); } if (list) await listed(); await enter(); await quiet(); return { sale, box: await box(), said: await said(), bill: await bill() }; };
  out.asked = []; for (const [letters, list] of [[0, true], [2, true], [3, true], [0, false], [3, false]]) out.asked.push(await begun(letters, list));
  { // pressed again at once it is the same hand; when he has read it, it is his choice
    const o = out.again = await begun(3, true); await wait(150); await enter(); await quiet(); o.early = await bill(); await wait(1000); await enter(); await answered(2); await quiet(); o.late = await bill(); o.left = await box(); }
  { // Enter after the rest too, before the first one's answer: one box, and the rest is asked about. Pressed again at once, with an answer that is late: it is still the same hand
    const sale = await next(); await type('Kolz'); const i = hold('items'); await enter(); await i.came; await type('eta'); await enter(); await wait(500); i.go(); await answered(); await quiet(); const o = out.both = { sale, box: await box(), bill: await bill() };
    if (o.box) { await listed(); await enter(); await quiet(); o.said = await said(); await type('eta'); const j = hold('items'); await enter(); await j.came; await wait(1000); j.go(); await quiet(); o.bill = await bill(); } }
  { // a box scanned while an Enter is on its way is no part of a name, though its code begins as those words do
    await next(); await type('6'); const i = hold('items'); await enter(); await i.came; await wait(100); await scan(PLAIN); await answered(); i.go(); await quiet(); out.meanwhile = await bill(); }
  { // its box was refused, for another counter had sold the last one: the rest of its name is still not another medicine, and nothing is said to be on the invoice
    await next(); await type('Lastb'); const i = hold('items'); await enter(); await i.came; await type('ox'); await shelf(-1); i.go(); await quiet(); const o = out.refused = { no: await said() }; await hush(); await listed(); await enter(); await quiet(); Object.assign(o, { said: await said(), bill: await bill() }); await shelf(1); }
  { // the next name is written over it, and is asked nothing
    const o = out.next = await begun(3, true); await type('Probemol'); await listed(); o.next = await box(); await enter(); await quiet(); o.then = await bill(); }
  { // chosen with the mouse, and after a scan: nothing is asked
    const sale = await next(); await type('Kolz'); await enter(); await answered(); await quiet(); await list('eta'); await p.click('#posRes [data-add]'); await answered(2); await quiet(); out.mouse = await bill();
    await next(); await type('Kolz'); await enter(); await answered(); await quiet(); await scan(PLAIN); await quiet(); await list('eta'); await enter(); await answered(2); await quiet(); out.scan = await bill(); }
""" + TAIL


@needs_browser
class TestTheNextNameIsHis(APICase):
    def setUp(self):
        super().setUp()
        self.label = None                                          # what the shop's own label carries: letters and figures
        for name, code, qty, more in SHELF:
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 6000, **more}, barcodes=[code], force=True)
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "A", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal("5"))
                if not self.label and qty > 1 and not more and re.search(r"\d", item[-12:]) and re.search("[a-f]", item[-12:]):
                    self.label = item[-12:], name.split()[0].upper()
                if name.startswith("Lastbox"):
                    self.last = item, lot
                if name.startswith("Zeta"):
                    self.db.execute("UPDATE items SET code='0044' WHERE id=?", (item,))      # what is left of another box's code when its first digits are gone
        people.add_user(self.db, self.ctx, username="seller", full_name="Seller", password=PW, role_code="assistant")
        CashDrawer(self.db).open(self.ctx, 0)

    def play(self, script):
        app = self.app

        async def with_a_shelf(scope, receive, send):              # what the other counter sells, or gives back, in the script's own moment
            if scope["type"] == "http" and scope["path"].startswith("/api/test-shelf/"):
                with self.db.transaction():
                    inv.post_movement(self.db, self.ctx, item_id=self.last[0], qty_delta=int(scope["path"].split("/")[-1]), batch_id=self.last[1], movement_type="adjustment", reason="test")
                await send({"type": "http.response.start", "status": 200, "headers": []})
                return await send({"type": "http.response.body", "body": b"{}"})
            return await app(scope, receive, send)

        self.app = with_a_shelf
        try:
            out = run_node(self, script, "seller", PW, self.label[0])
        finally:
            self.app = app
        self.assertEqual(out.pop("errors"), [])
        return out

    def lines(self, sale):
        return sorted(r["n"].split()[0].upper() for r in self.db.all("SELECT i.name_en n FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=?", (sale,)))

    def test_it_is_whole_whenever_the_answer_comes(self):
        out = self.play(NAMES)
        over, piece, corrected, both, rest, ahead, twice, each, customer, button, closed, _ = (
            out.pop(k) for k in ("over", "piece", "corrected", "both", "rest", "ahead", "twice", "each", "customer", "button", "closed", "stop"))
        first = {"typed": "KOLBARIN", "a box and a strip": "STRIPANOL", "an alternative": "KOLBARIN", "a quick button": "QUICKANOL"}
        self.assertEqual(len(out), 12)
        for name, got in out.items():
            with self.subTest(name):
                want = sorted([next((v for k, v in first.items() if name.startswith(k)), "PROBEMOL"), "KOLZETA"])
                self.assertEqual((got["box"], got["marked"], self.lines(got["sale"]), got["bill"], got["left"]), ("Kolzeta", "KOLZETA", want, want, ["", 0]))
        with self.subTest("over the words of an Enter, and beginning as they do"):
            self.assertEqual((over["box"], self.lines(over["sale"])), ("Kolbx", ["KOLBARIN"]))
            for got in (piece, corrected):
                self.assertEqual((got["box"], self.lines(got["sale"])), ("Kolbarin5", ["KOLBARIN"]))
        with self.subTest("two answers"):
            self.assertEqual((both["seen"], both["box"], both["list"], both["still"], both["bill"]), ("Ko", "Kolzeta", "KOLZETA", "KOLZETA", ["KOLZETA", "PROBEMOL"]))
            self.assertEqual(self.lines(both["sale"]), both["bill"])
        with self.subTest("the rest of the same name"):
            self.assertEqual((rest["box"], rest["marked"], rest["bill"], self.lines(rest["sale"])), ("corvanol 5", "CORVANOL", ["CORVANOL"], ["CORVANOL"]))
            self.assertEqual(self.db.one("SELECT i.name_en n FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=?", (rest["sale"],))["n"], "Corvanol 5mg 30 tab")
        with self.subTest("all of it before any answer"):
            self.assertEqual((ahead["bill"], self.lines(ahead["sale"]), ahead["box"]), (["KOLBARIN", "KOLZETA"], ["KOLBARIN", "KOLZETA"], ""))
        with self.subTest("the same name again"):
            for got in (twice, each):
                self.assertEqual(([r["q"] for r in self.db.all("SELECT qty_base q FROM sale_lines WHERE sale_id=?", (got["sale"],))], got["box"]), ([2], ""))
        with self.subTest("the next customer's"):
            self.assertEqual((self.lines(customer["sale"]), customer["box"], self.lines(customer["second"]), customer["bill"]), (["PROBEMOL"], "Kolzeta", ["KOLZETA"], ["KOLZETA"]))
            self.assertEqual((self.lines(button["sale"]), button["box"], self.lines(button["second"])), ([], "Kolzeta", ["QUICKANOL"]))
            self.assertEqual((closed["away"], closed["box"], self.lines(closed["sale"]), closed["bill"]), ("", "Kolb", ["KOLZETA"], ["KOLZETA"]))
            self.assertEqual(closed["said"], NOT_OPEN)

    def test_a_press_again_a_refusal_and_a_code(self):
        out = self.play(PRESSES)
        with self.subTest("the same press"):
            got = out["again"]
            self.assertEqual((got["box"], got["at"], got["bill"], got["then"], got["pay"]), ("", "posQ", ["KOLZETA", "PROBEMOL"], "payGiven", "payGiven"))
            self.assertEqual({r["n"].split()[0]: r["q"] for r in self.db.all("SELECT i.name_en n, l.qty_base q FROM sale_lines l JOIN items i ON i.id=l.item_id WHERE l.sale_id=?", (got["sale"],))},
                             {"Kolzeta": 1, "Probemol": 1, "Corvanol": 1, "Kolbarin": 1})
        with self.subTest("refused"):
            got = out["refused"]
            self.assertEqual((got["away"], got["box"], got["marked"]), ("", "Lastb", "LASTBOX"))
            self.assertEqual((got["said"], got["again"]), (got["said"], got["said"]))
            self.assertIn("المتاح", got["said"])
            self.assertNotIn("LASTBOX", got["said"])                                              # its words are in front of him
            self.assertEqual((got["next"], got["named"]), ("Kolzeta", f"«LASTBOX 20 TAB»: {got['said']}"))
            self.assertEqual((got["bill"], self.lines(got["sale"])), (["KOLZETA"], ["KOLZETA"]))
            self.assertEqual((out["early"]["box"], out["early"]["said"], out["early"]["left"], out["early"]["named"]), ("Lastbox", got["said"], "", got["named"]))
        for name, second in (("code", "KOLZETA"), ("codeEarly", "KOLZETA"), ("label", self.label[1])):
            with self.subTest(name):
                want = sorted([second, "PROBEMOL"])
                self.assertEqual((out[name]["bill"], self.lines(out[name]["sale"]), out[name]["box"]), (want, want, ""))
        self.assertTrue(out["label"]["seen"])
        with self.subTest("a name after a scan"):
            self.assertEqual((out["scanned"]["box"], out["scanned"]["marked"], self.lines(out["scanned"]["sale"])), ("Kolz", "KOLZETA", ["KOLBARIN"]))
        with self.subTest("words that no press has used"):
            self.assertEqual((out["beside"]["box"], out["beside"]["rows"], self.lines(out["beside"]["sale"])), ("Kolz", 0, ["KOLBARIN"]))
        with self.subTest("an Enter, a scan, a name"):
            self.assertEqual((out["after"]["box"], out["after"]["bill"], self.lines(out["after"]["sale"])), ("Kolbarin2", ["KOLBARIN", "KOLZETA"], ["KOLBARIN", "KOLZETA"]))

    def test_the_rest_of_a_name_is_not_another_medicine(self):
        """An Enter in the middle of a name puts its box on the invoice by itself when that beginning names one item alone; the end of the name put another one on it, with no word."""
        out = self.play(REST)
        said = "هذا باقي اسم «KOLZETA 10MG 20 TAB»، وقد اخترته قبل أن تكمله. لإضافة «ETAFLAM 5MG 20 TAB» اضغط Enter مرة أخرى"
        for n, got in enumerate(out["asked"]):
            with self.subTest(n):
                self.assertEqual((got["said"], got["box"], got["bill"], self.lines(got["sale"])), (said, "eta", ["KOLZETA"], ["KOLZETA"]))
        self.assertEqual((out["again"]["early"], out["again"]["late"], out["again"]["left"]), (["KOLZETA"], ["ETAFLAM", "KOLZETA"], ""))
        self.assertEqual(out["meanwhile"], ["KOLZETA"])
        both = out["both"]
        self.assertEqual((both["box"], both.get("said"), both["bill"], self.db.all("SELECT qty_base FROM sale_lines WHERE sale_id=?", (both["sale"],))[0]["qty_base"]), ("eta", said, ["KOLZETA"], 1))
        self.assertIn("LASTBOX", out["refused"]["no"].upper())
        self.assertEqual((out["refused"]["said"], out["refused"]["bill"]), ("هذا باقي اسم «LASTBOX 20 TAB»، وقد اخترته قبل أن تكمله. لإضافة «OXAMOL 20 TAB» اضغط Enter مرة أخرى", []))
        self.assertEqual((out["next"]["next"], out["next"]["then"]), ("Probemol", ["KOLZETA", "PROBEMOL"]))
        self.assertEqual((out["mouse"], out["scan"]), (["ETAFLAM", "KOLZETA"], ["ETAFLAM", "KOLZETA"]))
