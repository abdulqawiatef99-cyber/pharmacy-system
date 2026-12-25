"""At the sale Enter takes only the item he named, and one press adds it once (the testers' second day at the counter, 24/12/2026).

A name the pharmacy has not («voltaren») sold the nearest spray; «… 1» with the 1 g finished sold the syrup of 120; a customer's name typed after
«توصيل للمنزل» went to the items' search and put a medicine on the bill; and Enter pressed twice, or held, while the answer was on its way
added a box for each press. Every name here is invented."""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.catalog.normalize import normalize_text
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.named import Typed, as_written
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

LABEL = "0a1b2c3d4e5f"
SHELF = (("Zentrovex 20mg 20 tab", "زنتروفكس 20 مجم", 2, 40), ("Corvanol 2.5mg 30 tab", "كورفانول 2.5 مجم", 3, 60), ("Corvanol 5mg 30 tab", "كورفانول 5 مجم", 3, 60),
         ("Corvanol 10mg 30 tab", "كورفانول 10 مجم", 3, 60), ("Paramolin 120 mg/5 ml syrup", "بارامولين 120 مجم شراب", 1, 9), ("Volexan 120mg/5ml spray", "فولكسان بخاخ", 1, 9),
         ("Co-Valsamin 80/12.5 mg", "كو فالسامين", 1, 9), ("Levocetrizan 5mg", "ليفوستريزان", 1, 9), ("Insulomar 100iu vial", "انسولومار", 1, 9), ("Amlorin 5mg 10 tab", "املورين", 1, 9),
         ("Paramolin 1 g 15 tab", "بارامولين 1 جم", 1, 0), ("Valsamin 80 mg", "فالسامين", 1, 0))


class TestWhatIsNamed(unittest.TestCase):
    """The rule by itself: 0 is a guess, and of two that are named the one named better has the higher rank."""

    def rank(self, query, name, *, ar=None, hint=None, **more):
        return Typed(query, hint).rank({"id": "00000000-0000-0000-0000-" + LABEL, "name_en": name, "name_ar": ar, **more})

    def test_each_word_begins_a_word_and_a_number_is_the_strength(self):
        for query, name, named in (
                ("corvanol", "Corvanol 5mg", True), ("5 cor", "Corvanol 5mg", True), ("cor ٥", "Corvanol 5mg", True), ("vanol", "Corvanol 5mg", False),
                ("corvanol 1", "Corvanol 10mg", False), ("corvanol 2", "Corvanol 2.5mg", False), ("corvanol 5", "Corvanol 2.5mg", False), ("corvanol 2,5", "Corvanol 2.5mg", True),
                ("corvanol 20", "Corvanol 50mg 20 cap", False), ("corvanol 50 20", "Corvanol 50mg 20 cap", True), ("paramolin 5", "Paramolin 120 mg/5 ml", False),
                ("paramolin 120/5", "Paramolin 120 mg/5 ml", True), ("valsamin 12.5", "Co-Valsamin 80/12.5", True), ("alzolin .5", "Alzolin 0.5 mg", True),
                ("alzolin .5", "Alzolin 0.25 mg", False), ("alzolin .5", "Alzolin 5 mg", False), ("alzolin 0.5", "Alzolin 5 mg", False), ("vitamol b1", "Vitamol B12 1000 mcg", False),
                ("vitamol b12", "Vitamol B12 1000 mcg", True), ("cor%nol", "Corvanol 5mg", True), ("%", "Corvanol", False)):
            with self.subTest(query=query, name=name):
                self.assertEqual(self.rank(query, name) > 0, named)

    def test_a_strength_is_the_one_that_is_written(self):
        """«Alzolin .5 mg» was read as 5, and «alzolin 5» put it on the bill at the first Enter, with no list (24/12/2026)."""
        for query, name, named in (
                ("alzolin 5", "Alzolin .5 mg 30 tab", False), ("alzolin 25", "Alzolin (.25mg) 30 tab", False), ("alzolin 5", "Alzolin.5mg", False), ("الزولين ٥", "ألزولين ٫٥ مجم", False),
                ("alzolin .5", "Alzolin .5mg", True), ("alzolin 0.5", "Alzolin .5 mg 30 tab", True), ("الزولين ٫٥", "ألزولين ٫٥ مجم", True), ("alzolin .5 30", "Alzolin .5mg 30 tab", True),
                ("alzolin 1", "Alzolin 1,000 mg", False), ("alzolin 1", "Alzolin 1,200,000 iu", False), ("alzolin 1,000", "Alzolin 1,000 mg", True), ("alzolin 1,000", "Alzolin 1000 mg", True),
                ("alzolin 2,5", "Alzolin 2,5 mg", True), ("alzolin 125", "Alzolin 0,125 mg", False), ("alzolin 0.125", "Alzolin 0,125 mg", True), ("alzolin 200", "Alzolin 200.000 iu", True),
                ("corvanol 1", "Corvanol ½ mg", False), ("corvanol 1", "Corvanol 1/2mg", False), ("corvanol 2", "Corvanol 2½ mg", False), ("corvanol 1/2", "Corvanol 2 1/2 mg", False), ("corvanol 2 1/2", "Corvanol 2½ mg", True),
                ("corvanol 1/2", "Corvanol ½ mg", True), ("corvanol .5", "Corvanol 1/2 mg", True), ("corvanol 1", "Corvanol 1/250 mg", True), ("corvanol 80", "Corvanol 80/12.5", True),
                ("corvanol 50 2", "Corvanol 50mg 20 cap", False), ("corvanol 50 20", "Corvanol 50mg tab.20", True), ("corvanol 3", "Corvanol 3 cap.20", True)):
            with self.subTest(query=query, name=name):
                self.assertEqual(self.rank(query, name) > 0, named)
                self.assertEqual(self.rank(query, name, name_norm=normalize_text(name)) > 0, named)       # as the search sends it

    def test_a_name_with_nothing_odd_is_read_as_it_was(self):
        for name in (*(n for row in SHELF for n in row[:2]), "Corvanol 2,5 mg", "Vitamol B12 1000 mcg/2 ml", "Co-Valsamin 160/12.5", "كورفانول ١٠ مجم", "Alzolin 0.05% cream 30 gm", "Insulomar 200.000 i.u."):
            with self.subTest(name=name):
                self.assertEqual(as_written(name), normalize_text(name))

    def test_the_better_named_of_two(self):
        for query, better, other in (("valsamin", "Valsamin 80", "Co-Valsamin 80/12.5"), ("corbac", "Corbac 5mg", "Corbacmol 5mg"), ("corbac 120", "Corbac 120 mg/5 ml", "Corbacmol 120 mg/5 ml"),
                                     ("cor 5", "Cor 5mg", "Corvanol 5mg"), ("corvanol 20", "Corvanol 20mg 30 tab", "Corvanol 50mg 20 tab")):
            with self.subTest(query=query):
                self.assertGreater(self.rank(query, better), self.rank(query, other))
        self.assertEqual(self.rank("corb", "Corbac 5mg"), self.rank("corb", "Corbacmol 5mg"))              # still being typed: the list's own order

    def test_the_other_keyboard_and_the_near_names(self):
        self.assertGreater(self.rank(";,vthk,g", "Corvanol", ar="كورفانول", hint={"kind": "layout", "query": "كورفانول"}), 0)
        self.assertEqual(self.rank("هدى", "Insulomar 100iu", hint={"kind": "layout", "query": "i]n"}), 0)        # ] is a letter lost: no name was typed there
        for hint in ({"kind": "spelling"}, {"kind": "fuzzy"}, {"kind": "layout", "query": "corvanol", "guess": True}):
            self.assertEqual(self.rank("corvanol", "Corvanol 5mg", hint=hint), 0)
        self.assertEqual(self.rank("corvanol", "Corvanol 5mg", match="spelling"), 0)
        self.assertEqual([self.rank(q, "Corvanol 5mg", hint={"kind": "section", "section": "x"}) > 0 for q in ("#قلب", "#قلب cor")], [False, True])

    def test_a_code_a_barcode_and_a_label_are_no_guess(self):
        for query, more in (("e3796", {"code": "E3796"}), ("3796", {"code": "E3796"}), ("a5", {"code": "A5"}), ("6221234567897", {}), (LABEL, {})):
            with self.subTest(query=query):
                self.assertGreater(self.rank(query, "Extra5 tab a5e", **more), 0)


class Shelf(APICase):
    def setUp(self):
        super().setUp()
        self.items = {}
        for name, ar, pack, qty in SHELF:
            item = self.items[name] = cat.create_item(self.db, self.ctx, {"name_en": name, "name_ar": ar, "pack_size": pack, "public_price": 3000,
                                                                         **({"base_unit_name": "شريط"} if pack > 1 else {})}, force=True)
            if qty:
                with self.db.transaction():
                    batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                    inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        self.http_login()


class TestTheAnswers(Shelf):
    def find(self, q, stock="only"):
        got = self.c.get("/api/items", params={"q": q, "limit": 8, "meta": 1, "stock": stock}, headers=H).json()
        return (got["gone"] or {}).get("name_en"), [(r["name_en"].split(" ", 1)[0] + " " + r["name_en"].split(" ")[1], r["guess"]) for r in got["items"]]

    def test_a_number_he_typed_is_the_whole_number(self):
        self.assertEqual(self.find("paramolin 1"), ("Paramolin 1 g 15 tab", [("Paramolin 120", True)]))
        self.assertEqual(self.find("بارامولين 1"), ("Paramolin 1 g 15 tab", [("Paramolin 120", True)]))
        self.assertEqual(self.find("par 120"), (None, [("Paramolin 120", False)]))
        self.assertEqual(self.find("corvanol 1"), (None, [("Corvanol 10mg", True)]))
        self.assertEqual(self.find("corvanol 5"), (None, [("Corvanol 5mg", False), ("Corvanol 2.5mg", True)]))

    def test_the_finished_one_he_named_is_said_before_another_that_holds_its_name(self):
        self.assertEqual(self.find("valsamin"), ("Valsamin 80 mg", [("Co-Valsamin 80/12.5", False)]))
        self.assertEqual(self.find("co valsamin"), (None, [("Co-Valsamin 80/12.5", False)]))
        self.assertEqual(self.find("cetrizan"), (None, [("Levocetrizan 5mg", True)]))

    def test_the_count_of_a_box_is_no_strength(self):
        """«corvanol 20», with its 20 mg finished: never the 50 mg that holds twenty."""
        for name, qty in (("Corvanol 20mg 14 cap", 0), ("Corvanol 50mg 20 cap", 6), ("Corvanolex 20mg 14 cap", 6)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 3000}, force=True)
            if qty:
                with self.db.transaction():
                    batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                    inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
        gone, rows = self.find("corvanol 20")
        self.assertEqual((gone, rows[0], ("Corvanol 50mg", True) in rows), ("Corvanol 20mg 14 cap", ("Corvanolex 20mg", False), True))
        self.assertIsNone(self.find("corvanol")[0])                      # some of that name is there: the first of it is marked

    def test_a_strength_with_no_digit_before_its_point(self):
        """The half is on the shelf beside the fifty and no five: «5» marks neither, «.5» the half."""
        for name in ("Alzolin .5 mg 30 tab", "Alzolin 50 mg 30 tab", "Kordelan 1,000 mg 10 tab", "Kordelan 10 mg 10 tab"):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 3000}, force=True)
            with self.db.transaction():
                batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=9, batch_id=batch, movement_type="purchase", unit_cost=Decimal("5"))
        gone, near = self.find("alzolin 5")                                          # two guesses, in whatever order the search gives them
        self.assertEqual((gone, sorted(near)), (None, [("Alzolin .5", True), ("Alzolin 50", True)]))
        self.assertEqual(self.find("alzolin .5"), (None, [("Alzolin .5", False)]))      # the search reads the point too: the fifty is not even near
        self.assertEqual(self.find("kordelan 1"), (None, [("Kordelan 10", True), ("Kordelan 1,000", True)]))
        self.assertEqual(self.find("kordelan 1,000"), (None, [("Kordelan 1,000", False)]))

    def test_a_scanned_code_is_never_a_guess(self):
        with self.db.transaction():
            self.db.execute("UPDATE items SET code='500' WHERE id=?", (self.items["Corvanol 5mg 30 tab"],))
        got = self.c.get("/api/items", params={"q": "500", "limit": 8, "meta": 1, "stock": "first", "scan": 1}, headers=H).json()
        self.assertEqual([(r["code"], r["guess"]) for r in got["items"]], [("500", False)])


HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  p.on('dialog', (d) => d.accept());
  const out = { errors: [] }; p.on('pageerror', (e) => out.errors.push(e.message));
  let slow = 0;                                    // how late the server answers, for what is matched
  for (const at of ['**/api/items?**', '**/api/sales/*/lines', '**/api/sales/*']) await p.route(at, async (r) => { if (slow) await new Promise((ok) => setTimeout(ok, slow)); await r.continue(); });
  let open = 0; const ours = (r) => /\/api\/(items|sales|customers|returns)/.test(r.url());
  p.on('request', (r) => { if (ours(r)) open += 1; }); for (const e of ['requestfinished', 'requestfailed']) p.on(e, (r) => { if (ours(r)) open -= 1; });
  const still = async () => { for (let quiet = 0; quiet < 3;) { await p.waitForTimeout(60); quiet = open ? 0 : quiet + 1; } };      // every answer is in and drawn
  const bill = () => p.evaluate(() => [...document.querySelectorAll('#posCart tbody tr')].filter((r) => r.querySelector('[data-rm]')).map((r) => {
    const n = (k) => +(r.querySelector(`[data-${k}]`)?.value || 0), name = r.querySelector('.name-line b'); return (name.firstElementChild || name).innerText.split(' ').slice(0, 2).join(' ') + ' × ' + (n('qp') || n('qty')) + (n('qu') ? '+' + n('qu') : ''); }));
  const at = () => p.evaluate(() => { const a = document.activeElement; return a === document.body ? '' : a.id || a.dataset.dl || a.tagName; });
  const marked = () => p.evaluate(() => [...document.querySelectorAll('#posRes .res.on .grow > b')].map((b) => (b.firstElementChild || b).innerText.split(' ').slice(0, 2).join(' ')));
  const next = async () => { slow = 0; const n = await p.locator('[data-tab]').count(); await p.keyboard.press('Insert'); await p.waitForFunction((n) => document.querySelectorAll('[data-tab]').length === n + 1, n); await still(); await p.focus('#posQ'); };
  const type = async (t) => { await p.keyboard.type(t, { delay: 45 }); await p.waitForTimeout(300); await still(); };
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posQ');
"""
TAIL = r"""
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

GUESS = HEAD + r"""
  for (const t of ['voltaren', 'هدى', 'corvanol 1', 'paramolin 1', 'cetrizan', 'valsamin', 'corvanol 5', 'vthk']) {
    await next(); await type(t); const o = out[t] = { marked: await marked(), said: await p.innerText('#posRes') };
    await p.keyboard.press('Enter'); await still(); await p.keyboard.press('Enter'); await still(); o.bill = await bill();
    if (!o.bill.length) { await p.keyboard.press('ArrowDown'); o.walked = await marked(); await p.keyboard.press('Enter'); await still(); o.chosen = await bill(); }
  }
""" + TAIL

ONCE = HEAD + r"""
  const twice = async (name, late, go) => { await next(); await p.keyboard.type('Zentrovex', { delay: 20 }); if (name.startsWith('marked')) { await p.waitForTimeout(300); await still(); } slow = late; await go(); await still(); await still(); out[name] = await bill(); };
  const enters = (n, gap) => async () => { for (let i = 0; i < n; i++) { await p.keyboard.press('Enter'); await p.waitForTimeout(gap); } };
  const held = async () => { for (let i = 0; i < 12; i++) { await p.keyboard.down('Enter'); await p.waitForTimeout(30); } await p.keyboard.up('Enter'); };
  await twice('search', 700, enters(2, 80)); await twice('search held', 500, held); await twice('marked', 700, enters(3, 120)); await twice('marked held', 500, held);
  await twice('marked pressed', 500, async () => { const b = p.locator('#posRes [data-add]').first(); await b.click(); await b.click({ force: true, timeout: 300 }).catch(() => {}); });
  // the one he named, whether the list had time to come before his Enter or not
  for (const wait of [0, 700]) { await next(); slow = 250; await p.keyboard.type('corvanol 5', { delay: 15 }); await p.waitForTimeout(wait); await p.keyboard.press('Enter'); await still(); await still(); out['named ' + wait] = await bill(); }
  // several named: the first press of a fast hand opens the list and takes none
  await next(); slow = 250; await p.keyboard.type('corvanol', { delay: 15 }); await p.keyboard.press('Enter'); await still(); out.several = [await bill(), await p.locator('#posRes .res').count()];
  // the same name again, on purpose, is another box
  await next(); await type('Zentrovex'); await p.keyboard.press('Enter'); await still(); await type('Zentrovex'); await p.keyboard.press('Enter'); await still(); out.again = await bill();
""" + TAIL

NAMES = HEAD + r"""
  const item = async () => { await next(); await type('Zentrovex'); await p.keyboard.press('Enter'); await still(); };
  const chosen = () => p.inputValue('#posCust'), press = (sel) => p.click(sel);
  for (const [name, text, late] of [['at once', 'أمل', 500], ['after it', 'أمل', 0], ['a guess', 'هدى', 0]]) {
    await item(); slow = late; await press('#posSide [data-kind=delivery]'); if (!late) await still(); const o = out[name] = { at: await at() };
    await p.keyboard.type(text, { delay: 60 }); await still(); slow = 0; await p.waitForTimeout(400); o.search = await p.inputValue('#posQ'); await p.keyboard.press('Enter'); await still(); o.who = await chosen(); o.bill = await bill();
  }
  // back to the counter's kind, with the customer known: the letters are seen where they go; then the wrong customer is taken out
  await press('#posSide [data-kind=store]'); await still(); out.known = await at();
  await press('#posSide [data-kind=delivery]'); await still(); out.address = await at();
  await press('#custClear'); out.cleared = { at: await at() }; await still(); await p.keyboard.type('أمل', { delay: 60 }); await still(); await p.keyboard.press('Enter'); await still(); Object.assign(out.cleared, { who: await chosen(), bill: await bill() });
""" + TAIL

EXCHANGE = HEAD + r"""
  await p.goto(base + '/#/exchange'); await p.waitForSelector('#exF'); await p.keyboard.type('1'); await p.keyboard.press('Enter'); await p.waitForSelector('#exSale [data-xr]');
  const now = () => p.evaluate(() => [...document.querySelectorAll('#exNew tr')].map((r) => r.innerText.replace(/\s+/g, ' ').trim()));
  const ask = async (t, keys, gap) => { await p.fill('#exAdd [name=q]', ''); await p.focus('#exAdd [name=q]'); await p.keyboard.type(t, { delay: 20 }); for (const k of keys) { await p.keyboard.press(k); await p.waitForTimeout(gap); } await still(); await still(); return now(); };
  out.guess = await ask('voltaren', ['Enter', 'Enter'], 500); out.said = await p.innerText('#exRes'); out.chosen = await ask('voltaren', ['Enter', 'ArrowDown', 'Enter'], 500);
  slow = 600; out.twice = await ask('Zentrovex', ['Enter', 'Enter'], 90);
""" + TAIL


@needs_browser
class TestAtTheCounter(Shelf):
    def test_a_guess_waits_for_his_choice(self):
        out = run_node(self, GUESS, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        for typed, chosen in (("voltaren", "VOLEXAN 120MG/5ML"), ("corvanol 1", "CORVANOL 10MG"), ("paramolin 1", "PARAMOLIN 120"), ("cetrizan", "LEVOCETRIZAN 5MG"), ("valsamin", "CO-VALSAMIN 80/12.5")):
            with self.subTest(typed=typed):
                got = out[typed]
                self.assertEqual((got["marked"], got["bill"], len(got["walked"])), ([], [], 1), got)
                self.assertIn("اختره بالسهم ↓ أو بالماوس", got["said"])
                self.assertEqual(len(got["chosen"]), 1, got)                    # the arrow, then Enter: his own choice
                self.assertEqual(got["chosen"], [chosen + " × 1"])
        got = out["هدى"]                                            # her name is "i]n" on the other keyboard: an i and an n are no name, so no medicine at all
        self.assertEqual((got["marked"], got["bill"], got["walked"], got["chosen"]), ([], [], [], []), got)
        self.assertIn("ليس منه ما يُباع الآن", out["paramolin 1"]["said"])
        self.assertEqual((out["corvanol 5"]["marked"], out["corvanol 5"]["bill"]), (["CORVANOL 5MG"], ["CORVANOL 5MG × 1"]))
        self.assertEqual(out["corvanol 5"]["said"].count("اختره بالسهم"), 0)

    def test_one_press_is_one_box(self):
        out = run_node(self, ONCE, "owner", OWNER_PW)
        self.assertEqual(out.pop("errors"), [])
        self.assertEqual(out.pop("again"), ["ZENTROVEX 20MG × 2"])
        self.assertEqual((out.pop("named 0"), out.pop("named 700"), out.pop("several")), (["CORVANOL 5MG × 1"], ["CORVANOL 5MG × 1"], [[], 3]))
        self.assertEqual(out, dict.fromkeys(("search", "search held", "marked", "marked held", "marked pressed"), ["ZENTROVEX 20MG × 1"]))

    def test_a_customers_name_is_never_a_medicine(self):
        for name in ("أمل محمود", "هدى السيد"):
            self.assertEqual(self.c.post("/api/customers", json={"name": name}, headers=H).status_code, 201)
        out = run_node(self, NAMES, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        for how, who in (("at once", "أمل محمود"), ("after it", "أمل محمود"), ("a guess", "هدى السيد")):
            with self.subTest(how=how):
                self.assertEqual(out[how], {"at": "posCust", "search": "", "who": who, "bill": ["ZENTROVEX 20MG × 1"]})
        self.assertEqual((out["known"], out["address"]), ("posQ", "address"))
        self.assertEqual(out["cleared"], {"at": "posCust", "who": "أمل محمود", "bill": ["ZENTROVEX 20MG × 1"]})

    def test_the_exchange_keeps_the_same_two_rules(self):
        s = Sales(self.db)
        sale = s.create(self.ctx)
        s.add_line(self.ctx, sale, self.items["Corvanol 5mg 30 tab"], packs=2)
        s.complete(self.ctx, sale, paid_cash=6000)
        out = run_node(self, EXCHANGE, "owner", OWNER_PW)
        self.assertEqual((out["errors"], out["guess"]), ([], []), out)
        self.assertIn("اختره بالسهم ↓ أو بالماوس", out["said"])
        self.assertEqual([row.split(" ")[0] for row in out["chosen"]], ["VOLEXAN"], out)
        self.assertEqual([row for row in out["twice"] if "ZENTROVEX" in row], [row for row in out["twice"] if "ZENTROVEX" in row and " 1 علبة " in row], out)
        self.assertEqual(len(out["twice"]), 2, out)
