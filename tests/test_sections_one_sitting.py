"""Every item in its section, in one sitting (the owner's note 12 and his message of 23/12/2026; invented data only).

What the program is sure of goes together with one press, after he saw how many go where; what it doubts comes one by one, the
most sold first; one press takes all of it back. It never files an item by itself."""
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from unittest import mock

from app.catalog import card, service as cat, suggest_sections as sg
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db import new_id
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

SOLID, EYE, ORAL, SKIN = "أقراص وكبسولات", "قطرات عين وأذن وأنف", "نقط بالفم", "كريمات ومراهم"


class Sitting(APICase):
    FORMS = True

    def setUp(self):
        super().setUp()
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive'")         # the item every API test begins with
        card.ensure_default_categories(self.db)
        if self.FORMS:
            sg.add_form_sections(self.db, self.ctx)
        self.id = {c["name"]: c["id"] for c in card.list_categories(self.db, self.ctx)}
        self.name = {v: k for k, v in self.id.items()}

    def item(self, name, sold=0, section=None, **more):
        iid = cat.create_item(self.db, self.ctx, {("name_en" if name.isascii() else "name_ar"): name, "public_price": 1000, **more})
        with self.db.transaction():
            if sold:
                end = local_today().replace(day=1) - timedelta(days=1)
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start, period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, iid, end.replace(day=1).isoformat(), end.isoformat(), sold))
            if section:
                self.db.execute("UPDATE items SET category_id=? WHERE id=?", (self.id[section], iid))
        return iid

    def where(self, *ids):
        got = {r["id"]: self.name.get(r["category_id"]) for r in self.db.all("SELECT id, category_id FROM items WHERE status='active'")}
        return [got[i] for i in ids] if ids else got

    def sure(self, r=None):
        return {g["category"]: g["ids"] for g in (r or sg.suggest(self.db, self.ctx))["groups"]}

    def press(self, off=(), ctx=None):
        shown = {g["category_id"]: g["count"] for g in sg.suggest(self.db, self.ctx)["groups"]}
        return sg.apply_sure(self.db, ctx or self.ctx, shown, off)


class TestTheSitting(Sitting):
    def setUp(self):
        super().setUp()
        self.tab, self.amp = self.item("Zantab 500mg 20 tab", 40), self.item("زانجكت 75مجم 6امبولات", 30)
        self.cream = self.item("زانكريم 15جم كريم")
        self.drops, self.wash = self.item("زانفيت 15 مل نقط", 25), self.item("زان محلول 60 مل", 50)
        self.big = self.item("زانوفين 100مل شراب", 10, "أدوية")
        self.his = self.item("Zanhis 20 tab", 5, "مستلزمات طبية")
        self.item("زانجكت 25مجم 3امبولات", section="حقن")             # he said where this injection stands, so its other size is sure

    def test_the_sure_ones_together_and_the_rest_in_his_order(self):
        r = sg.suggest(self.db, self.ctx)
        self.assertEqual(self.sure(r), {"حقن": [self.amp], SOLID: [self.tab], "شراب ومعلق": [self.big], SKIN: [self.cream]})
        self.assertEqual([(d["id"], d["sold"], [o["name"] for o in d["options"]]) for d in r["doubtful"]["rows"]],
                         [(self.wash, 50, [SKIN, "أدوية", "شراب ومعلق"]), (self.drops, 25, [ORAL, EYE])])
        self.assertEqual(r["sold"], {"items": 6, "filed": 2, "sure": 2, "months": 6})
        self.assertEqual((r["unmatched"], r["last"]), (2, None))
        before = self.where()
        done = self.press()
        self.assertEqual((done["moved"], done["sections"]), (4, 4))
        self.assertEqual(self.where(self.tab, self.amp, self.cream, self.big), [SOLID, "حقن", SKIN, "شراب ومعلق"])
        self.assertEqual(self.where(self.drops, self.wash, self.his), [None, None, "مستلزمات طبية"])      # the doubtful and his own choice: untouched
        r = sg.suggest(self.db, self.ctx)
        self.assertEqual((r["groups"], r["sold"]["filed"], r["last"]["items"], r["last"]["run"]), ([], 4, 4, done["run"]))
        self.assertEqual(sg.undo(self.db, self.ctx, done["run"]), {"back": 4, "kept": 0, "his": 0})
        self.assertEqual(self.where(), before)
        with self.assertRaises(Conflict) as e:
            sg.undo(self.db, self.ctx, done["run"])
        self.assertEqual(e.exception.code, "already_undone")
        self.assertIsNone(sg.suggest(self.db, self.ctx)["last"])

    def test_what_he_unticked_stays_and_what_changed_is_looked_at_again(self):
        shown = {g["category_id"]: g["count"] for g in sg.suggest(self.db, self.ctx)["groups"]}
        new = self.item("Zannew 10 tab")
        with self.assertRaises(Conflict) as e:
            sg.apply_sure(self.db, self.ctx, shown)
        self.assertEqual((e.exception.code, self.where(self.tab, new)), ("suggestion_changed", [None, None]))
        self.assertEqual(self.press(off=[self.tab])["moved"], 4)
        self.assertEqual(self.where(self.tab, new), [None, SOLID])

    def test_one_press_in_the_doubt_is_part_of_the_sitting(self):
        run = self.press()["run"]
        for body in ({"item_ids": [self.drops], "category_id": self.id[ORAL]}, {"item_ids": [self.wash], "category_id": self.id[SKIN]},
                     {"item_ids": [self.wash], "category_id": self.id["أدوية"]}):                          # he changed his mind
            sg.file_one(self.db, self.ctx, body["item_ids"], body["category_id"])
        card.set_category(self.db, self.ctx, [self.tab], self.id["مستلزمات طبية"])                      # moved by hand since: his word stays
        last = sg.suggest(self.db, self.ctx)["last"]
        self.assertEqual((last["run"], last["items"]), (run, 6))
        self.assertEqual(sg.undo(self.db, self.ctx, run), {"back": 5, "kept": 1, "his": 0})
        self.assertEqual(self.where(self.tab, self.amp, self.cream, self.drops, self.wash, self.big),
                         ["مستلزمات طبية", None, None, None, None, "أدوية"])
        sg.file_one(self.db, self.ctx, [self.drops], self.id[ORAL])                                     # after it a new sitting begins
        self.assertNotEqual(sg.suggest(self.db, self.ctx)["last"]["run"], run)

    def test_what_he_chose_by_hand_stays_when_the_sitting_goes_back(self):
        """The owner's second day (24/12/2026): forty answers of his own went back with the program's 3,600, and with no word."""
        self.http_login()
        post = lambda url, **b: self.c.post(url, json=b, headers=H).json()      # noqa: E731
        run = self.press()["run"]
        post("/api/categories/assign", item_ids=[self.drops], category_id=self.id["ثلاجة"], sitting=True, hand=True)      # one row of the doubtful list
        post("/api/categories/assign", item_ids=[self.wash], category_id=self.id[SKIN], sitting=True)                      # a section's own button: the program chose it
        self.assertEqual(post("/api/categories/suggest/undo", run=run), {"back": 5, "kept": 0, "his": 1})
        self.assertEqual(self.where(self.tab, self.amp, self.cream, self.wash, self.drops, self.big), [None, None, None, None, "ثلاجة", "أدوية"])

    def test_the_audit_says_where_each_item_was(self):
        run = self.press()["run"]
        rows = [(r["entity_id"], json.loads(r["after_json"])) for r in self.db.all("SELECT entity_id, after_json FROM audit_log WHERE action='item.category' ORDER BY seq")]
        self.assertEqual({(self.name[to], a["items"], a["run"], *map(tuple, a["moves"])) for to, a in rows},
                         {("حقن", 1, run, (self.amp, None)), (SOLID, 1, run, (self.tab, None)), (SKIN, 1, run, (self.cream, None)), ("شراب ومعلق", 1, run, (self.big, self.id["أدوية"]))})

    def test_who_may(self):
        self.item("زانجكت 25 مجم 5 امبول #ثلاجة")                              # the fridge takes no returns: the owner's right
        weak = type(self.ctx)(**{**self.ctx.__dict__, "permissions": self.ctx.permissions - {"items.no_return"}})
        before = self.where()
        with self.assertRaises(Forbidden):
            self.press(ctx=weak)
        self.assertEqual(self.where(), before)                                  # refused whole, never half
        for do in (lambda c: sg.suggest(self.db, c), lambda c: sg.apply_sure(self.db, c, {"x": 1}), lambda c: sg.undo(self.db, c, "x"), lambda c: sg.file_one(self.db, c, [self.tab], None)):
            with self.assertRaises(Forbidden):
                do(type(self.ctx)(**{**self.ctx.__dict__, "permissions": frozenset({"items.read"})}))
        with self.assertRaises(NotFound):
            sg.undo(self.db, self.ctx, "no-such-run")
        for bad in (None, {}, [], "x"):
            with self.assertRaises(ValidationFailed):
                sg.apply_sure(self.db, self.ctx, bad)

    def test_a_hidden_item_goes_back_by_the_owner_alone(self):
        """Codex on 971: who may not see it took it back, though its card is «not found» to him."""
        unseen = self.item("Zanunseen 20 tab", hidden=True)
        run = self.press()["run"]
        weak = type(self.ctx)(**{**self.ctx.__dict__, "permissions": self.ctx.permissions - {"items.hidden"}})
        with self.assertRaises(NotFound):
            card.set_category(self.db, weak, [unseen], None)
        self.assertEqual(sg.undo(self.db, weak, run), {"back": 4, "kept": 0, "his": 0})                 # and he is not told that there is another
        self.assertEqual(self.where(self.tab, unseen), [None, SOLID])

    def test_an_item_goes_back_to_a_section_that_was_closed(self):
        """Codex on 971: one item of a closed section stopped the whole of it from going back."""
        old = self.item("Zanold 20 tab", section="مستلزمات طبية")
        with self.db.transaction():
            self.db.execute("UPDATE categories SET is_active=0 WHERE id=?", (self.id["مستلزمات طبية"],))
        run = self.press()["run"]
        self.assertEqual(self.where(old), [SOLID])
        with self.assertRaises(NotFound):
            card.set_category(self.db, self.ctx, [old], self.id["مستلزمات طبية"])                # nobody is put in it by hand
        self.assertEqual(sg.undo(self.db, self.ctx, run)["kept"], 0)
        self.assertEqual(self.where(old, self.tab), ["مستلزمات طبية", None])

    def test_another_pharmacy_neither_sees_nor_undoes_it(self):
        run, other = self.press()["run"], self.second_tenant()
        ctx = other[1] if isinstance(other, tuple) else other
        self.assertIsNone(sg.suggest(self.db, ctx)["last"])
        with self.assertRaises(NotFound):
            sg.undo(self.db, ctx, run)


class TestWithoutFormSections(Sitting):
    FORMS = False

    def test_medicines_are_one_section_until_he_asks_for_more(self):
        tab, plain, face = self.item("Zantab 20 tab"), self.item("Zandol 500mg"), self.item("زان سيروم للوجه 30 مل")
        self.assertEqual(self.sure(), {"مستحضرات تجميل": [face], "أدوية": [tab, plain]})
        sg.add_form_sections(self.db, self.ctx)
        r = sg.suggest(self.db, self.ctx)
        self.assertEqual(self.sure(r), {"مستحضرات تجميل": [face], SOLID: [tab]})
        self.assertEqual([(d["id"], [o["name"] for o in d["options"]]) for d in r["doubtful"]["rows"]], [(plain, ["أدوية", SOLID])])


class TestItsNeighbours(Sitting):
    def test_a_brand_and_an_ingredient_put_the_likely_section_first_and_settle_nothing(self):
        for n in range(3):
            self.item(f"Zanbrand {n}mg 20 tab")
            self.item(f"Drug{n} 20 sachet", active_ingredient="zaninol")
        brand, same = self.item("Zanbrand 60 ml"), self.item("Zother 40 gm", active_ingredient="zaninol")
        rows = {d["id"]: [o["name"] for o in d["options"]] for d in sg.suggest(self.db, self.ctx)["doubtful"]["rows"]}
        self.assertEqual((rows[brand][0], rows[same][0]), (SOLID, "فوار وأكياس"))


class TestTheFridge(Sitting):
    """An ampoule, a vial or a pen of a name the program does not know may be a vaccine: among the sure ones for «حقن» it stood where anybody
    may take it back (the pharmacist's second day, 24/12/2026). What the card says it is made of is read, and the rest is asked for."""

    def rows(self):
        return {d["id"]: [o["name"] for o in d["options"]] for d in sg.suggest(self.db, self.ctx)["doubtful"]["rows"]}

    def test_an_unknown_injection_is_asked_for_and_never_sure(self):
        made = [self.item(n) for n in ("Zangrip 0.5 ml syringe prefilled", "Zanvax 1 vial", "زانجكت 75مجم 6امبولات", "Zanpen 100 iu 5 pens")]
        self.item("Zanmed 5 amp", dosage_form="amp"), self.item("Zanfiled 5 amp", 0, "أدوية")
        self.assertEqual(self.sure(), {})
        rows = self.rows()
        self.assertEqual({tuple(rows[i][:2]) for i in made}, {("حقن", "ثلاجة")})
        self.assertEqual(len(rows), 6)                                                          # the one that stands in the big section too

    def test_what_it_is_made_of_is_read_from_the_card(self):
        kept = [self.item(n, active_ingredient=a) for n, a in (("Zanasp 100 IU 5 cartridge", "Insulin aspart"), ("Zanbo 3 ml 5 pens", "insulin degludec + liraglutide"),
                                                               ("Zanweek 1 pen", "Semaglutide 1 mg"), ("Zanhep 1 vial", "hepatitis B vaccine"), ("زانتطعيم", "لقاح الانفلونزا"))]
        tab, drug = self.item("Zanoral 3 mg 30 tab", active_ingredient="semaglutide"), self.item("Zanbio 40 mg 2 pens", active_ingredient="adalimumab")
        self.assertEqual({k: set(v) for k, v in self.sure().items()}, {"ثلاجة": set(kept), SOLID: {tab}})
        self.assertEqual(self.rows(), {drug: ["ثلاجة", "حقن"]})                                  # most of them, says the reference: he answers

    def test_what_he_filed_answers_for_the_same_medicine(self):
        size, maker = self.item("Zanfen 75 mg 3 amp"), self.item("Zother 75 mg 5 amp", active_ingredient="zanfenac")
        self.item("Zanfen 25 mg 6 amp", section="حقن", active_ingredient="zanfenac")
        cold, unknown = self.item("Zancold 20 mg 2 amp"), self.item("Zanfenmax 5 amp")
        self.item("Zancold 80 mg 2 amp", section="ثلاجة")
        self.assertEqual(self.sure(), {"حقن": [size]})                                           # another maker's of the same ingredient may be kept cold: asked
        self.assertEqual(self.rows(), {cold: ["ثلاجة", "حقن"], unknown: ["حقن", "ثلاجة"], maker: ["حقن", "ثلاجة"]})
        self.item("زان 75 مجم 5 امبول ثلاجة", active_ingredient="zanfenac")                       # one of the same says the fridge on its box
        self.assertEqual({k for k in self.sure()}, {"حقن", "ثلاجة"})
        self.assertEqual(self.rows()[maker], ["ثلاجة", "حقن"])

    def test_his_answer_settles_the_fridge_and_not_how_it_is_taken(self):
        """What stands among the injections says of its likes that they are not kept cold. That an ampoule is drunk, or that the name says no form
        at all, is another doubt, and it stays one (Codex on 1007)."""
        self.item("زانفيت 5 امبول", section="حقن", active_ingredient="zanferol"), self.item("Zanfit 2 ml 3 amp", section="حقن", active_ingredient="zanferol")
        drunk, silent = self.item("زانفيت 10 امبول بالفم", active_ingredient="zanferol"), self.item("زانفيت 20", active_ingredient="zanferol")
        warm = self.item("زانفيت 3 امبول", active_ingredient="zanferol")
        self.item("زانفيت 6 امبول", section="حقن")
        self.assertEqual(self.sure(), {"حقن": [warm]})
        rows = self.rows()
        self.assertEqual((rows[drunk][0], set(rows)), ("حقن", {drunk, silent}))


class TestTheOldGroups(Sitting):
    def archive(self, groups: dict):
        """{item: group name}: the old program's own archive, with its groups."""
        names = {g: str(n) for n, g in enumerate(dict.fromkeys(groups.values()), 1)}
        path = self.db.path.parent / "estock-archive.sqlite" if hasattr(self.db.path, "parent") else self.tmp / "estock-archive.sqlite"
        with closing(sqlite3.connect(path)) as con, con:
            con.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT); CREATE TABLE map_items (estock_id TEXT PRIMARY KEY, program_id TEXT NOT NULL);"
                              "CREATE TABLE e_Products (product_id TEXT, group_id TEXT); CREATE TABLE e_Product_groups (group_id TEXT, group_name_ar TEXT, group_name_en TEXT);")
            con.execute("INSERT INTO meta VALUES ('org_id', ?)", (self.ctx.org_id,))
            for g, n in names.items():
                con.execute("INSERT INTO e_Product_groups VALUES (?,?,'')", (n, g))
            for k, (iid, g) in enumerate(groups.items()):
                con.execute("INSERT INTO map_items VALUES (?,?)", (str(k), iid))
                con.execute("INSERT INTO e_Products VALUES (?,?)", (f"{k}.0", names[g]))      # the export writes some ids so

    def setUp(self):
        super().setUp()
        from app.dataimport import estock_history as eh
        path = self.tmp / "estock-archive.sqlite"
        p = mock.patch.object(eh, "archive_path", lambda db: path if path.is_file() else None)
        p.start(), self.addCleanup(p.stop)
        self.silent, self.face = self.item("Zanplain"), self.item("زان كريم 50 جم")
        self.sera = [self.item(f"زان{n} سيروم 30 مل") for n in range(25)]

    def test_a_group_that_agrees_with_the_names_settles_a_silence_and_raises_a_doubt(self):
        self.archive({**dict.fromkeys(self.sera, "مستحضرات تجميل"), self.silent: "مستحضرات تجميل", self.face: "مستحضرات تجميل"})
        r = sg.suggest(self.db, self.ctx)
        self.assertEqual(set(self.sure(r)["مستحضرات تجميل"]), {*self.sera, self.silent})
        self.assertEqual([(d["id"], [o["name"] for o in d["options"]]) for d in r["doubtful"]["rows"]], [(self.face, ["مستحضرات تجميل", SKIN])])

    def test_a_group_that_disagrees_with_the_names_settles_nothing(self):
        self.archive({**dict.fromkeys(self.sera, "حقن"), self.silent: "حقن", self.face: "حقن"})
        r = sg.suggest(self.db, self.ctx)
        self.assertEqual((set(self.sure(r)["مستحضرات تجميل"]), self.sure(r)[SKIN]), (set(self.sera), [self.face]))
        self.assertEqual([(d["id"], [o["name"] for o in d["options"]]) for d in r["doubtful"]["rows"]], [(self.silent, ["حقن", "ثلاجة"])])      # shown first, never pressed for him


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/categories'); await p.reload();
  await p.locator('#catFormsGo').click();
  await p.waitForSelector('#catForms', { state: 'detached' });
  await p.locator('#sugGo').click();
  await p.waitForSelector('#sugAll');
  const words = async (s) => (await p.locator(s).innerText()).replace(/\s+/g, ' ').trim();
  out.sold = await words('#sugSold'); out.all = await words('#sugAll'); out.sample = await words('#sugBox details >> nth=0 >> summary');
  if (shot) await p.screenshot({ path: shot + '-1.png', fullPage: true });
  await p.locator('#sugAll').click();
  await p.waitForSelector('#sugBack');
  await p.waitForSelector('#sugAll', { state: 'detached' });
  out.after = await words('#sugSold'); out.rows = await p.locator('#sugDoubt tbody tr').count();
  await p.locator('#sugDoubt [data-to]').first().focus();
  for (let i = 0; i < 2; i++) {                                  // the hand stays on Enter
    await p.keyboard.press('Enter');
    await p.waitForFunction((n) => document.querySelectorAll('#sugDoubt [data-undo]').length === n, i + 1);
  }
  out.pressed = await words('#sugSold');
  await p.locator('#sugDoubt [data-undo]').first().click();
  await p.waitForFunction(() => document.querySelectorAll('#sugDoubt [data-undo]').length === 1);
  await p.locator('#sugDoubt [data-more]').first().selectOption({ label: 'مستلزمات طبية' });
  await p.waitForFunction(() => document.querySelectorAll('#sugDoubt [data-undo]').length === 2);
  out.first = await words('#sugDoubt tbody tr >> nth=0');
  if (shot) await p.screenshot({ path: shot + '-2.png', fullPage: true });
  await p.setViewportSize({ width: 390, height: 844 });
  out.over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (shot) await p.locator('#sugBox').screenshot({ path: shot + '-390.png' });
  await p.locator('#sugGo').click();
  await p.waitForFunction(() => document.querySelectorAll('#sugDoubt tbody tr').length === 1);
  await p.locator('#sugBack').click();
  await p.waitForSelector('#sugBack', { state: 'detached' });
  out.backSaid = (await p.locator('#toast').innerText());
  await p.waitForSelector('#sugAll');
  out.back = await words('#sugAll');
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Sitting):
    FORMS = False

    def test_the_whole_sitting(self):
        import os
        for n in range(8):
            self.item(f"Zantab{n} 20 tab", 10 + n)
        self.item("زانكريم 15جم كريم", 3)
        doubt = [self.item("زانفيت 15 مل نقط", 9), self.item("زان محلول 60 مل", 8), self.item("ZAN", 2)]
        out = run_node(self, SCREEN, "owner", OWNER_PW, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual(out["errors"], [])
        self.assertIn("0 من 12 صنف اتباعوا في آخر 6 شهور ليهم قسم (0%). بعد زر المؤكد: 9 (75%).", out["sold"])
        self.assertEqual(out["all"], "طبّق المؤكد كله (9 صنف في 2 قسم)")
        self.assertIn("ZANTAB7 20 TAB", out["sample"])
        self.assertIn("9 من 12 صنف اتباعوا في آخر 6 شهور ليهم قسم (75%).", out["after"])
        self.assertIn("11 من 12", out["pressed"])
        self.assertEqual(out["rows"], 3)
        self.assertIn("✓ مستلزمات طبية", out["first"])
        self.assertLessEqual(out["over"], 0)
        self.assertEqual(out["back"], "طبّق المؤكد كله (9 صنف في 2 قسم)")
        self.assertIn("و2 اخترت قسمهم بإيدك فضلوا فيه", out["backSaid"])                         # what he chose himself is not the program's to take back
        self.name = {c["id"]: c["name"] for c in card.list_categories(self.db, self.ctx)}           # with the sections made on the screen
        self.assertEqual(self.where(*doubt), ["مستلزمات طبية", SKIN, None])
        self.assertEqual({v for i, v in self.where().items() if i not in doubt}, {None})

    def test_the_routes(self):
        for url in ("/api/categories/suggest/apply", "/api/categories/suggest/undo"):
            self.assertEqual(self.c.post(url, json={}, headers=H).status_code, 401)
        self.http_login()
        self.assertEqual(self.c.post("/api/categories/suggest/apply", json={"shown": {}}, headers=H).status_code, 422)
        self.assertEqual(self.c.post("/api/categories/suggest/apply", json={"shown": {"a": 1}, "off": "x"}, headers=H).status_code, 422)
        self.assertEqual(self.c.post("/api/categories/suggest/undo", json={"run": "x"}, headers=H).status_code, 404)
        self.assertEqual(self.c.post("/api/categories/suggest/undo", json={"run": {"a": 1}}, headers=H).status_code, 404)
