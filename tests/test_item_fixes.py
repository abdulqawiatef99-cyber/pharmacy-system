"""«فحص بيانات الأصناف»: the most sold item first, a ready correction with one press, and one press back (the owner's notes 21/12
and his message of 23/12/2026: «تصحيح و تدقيق داتا البرنامج و الاكواد و الاسعار عربي و انجليزي»). Invented data only."""
import json
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import item_fixes as fx, matching, service as cat
from app.catalog.normalize import normalize_text
from app.catalog.tidy_names import tidy
from app.core.accounts import iso, utcnow
from app.core.clock import local_today
from app.core.errors import Conflict, DomainError, Forbidden, NotFound, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.reports.item_health import item_health
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase


class TestTidyNames(unittest.TestCase):
    def test_what_changes_nothing_but_the_look(self):
        for name, want in (("زانتاب 500مجم 30قرص", "زانتاب 500 مجم 30 قرص"), ("زانتاب  500 مجم ", "زانتاب 500 مجم"), ("زانتاب50 مجم", "زانتاب 50 مجم"), ("زانتاب ***30*** قرص", "زانتاب 30 قرص"),
                           ("زانتــاب 5 مجم", "زانتاب 5 مجم"), ("ZANTAB  500MG  24 TAB", "ZANTAB 500MG 24 TAB"), ("زان 10 مج / 20 مج", "زان 10 مجم / 20 مجم"),
                           ("زان 500مكج 10قرص", "زان 500 ميكروجرام 10 قرص"), ("زان 24ميكروجرام 30كبسولة", "زان 24 ميكروجرام 30 كبسولة"), ("زان 100ملجرام", "زان 100 مجم"), ("زان 5 مللى", "زان 5 مل"), ("زان 5ملل", "زان 5 مل")):
            self.assertEqual(tidy(name), (want, True), name)

    def test_what_a_person_accepts(self):
        for name, want in (("زانكاب 40مجم #4شرررريط", "زانكاب 40 مجم #4 شريط"), ("زان اطفال اطفال 30 مل", "زان اطفال 30 مل"), ("ZANNNTAB 5MG", "ZANTAB 5MG"),
                           ("زان 8مجم/4مللي 5 امبول", "زان 8 مجم/4 مل 5 امبول")):                      # it reads «8 mg» before and «8 mg in 4 ml» after
            self.assertEqual(tidy(name), (want, False), name)

    def test_what_is_right_already(self):
        for name in ("زانتاب 500 مجم 30 قرص", "زانفيت د3 5000 وحدة", "ZAN FACTOR III 5*3ML", "زان 14*2 قطعة", "سن قلم 4 ملل*32", "زان مجموعة 5 مجموعات", "", None):
            self.assertIsNone(tidy(name), name)


class Pharmacy(APICase):
    def setUp(self):
        super().setUp()
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive'")
        self.sup = self.db.one("SELECT id FROM suppliers")["id"]

    def item(self, sold=0, **data):
        iid = cat.create_item(self.db, self.ctx, {"public_price": 1000, "base_unit_name": "علبة", **data}, force=True)
        with self.db.transaction():                          # the card is an old one: an invoice of now comes after it
            self.db.execute("UPDATE item_price_history SET observed_at='2020-01-01T00:00:00.000Z' WHERE item_id=?", (iid,))
        if sold:
            end = local_today().replace(day=1) - timedelta(days=1)
            with self.db.transaction():
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start, period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, iid, end.replace(day=1).isoformat(), end.isoformat(), sold * max(data.get("pack_size", 1), 1)))
        return iid

    def bought(self, item, price, raw="x", at=None):
        inv_id, at = new_id(), at or iso(utcnow())
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, invoice_date, status, source_type, approved_at) VALUES (?,?,?,?,?,?,'approved','manual',?)",
                            (inv_id, self.ctx.org_id, self.ctx.branch_id, self.sup, inv_id[-6:], at[:10], at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty, bonus_qty, public_price, unit_net_price, match_status, match_method)"
                            " VALUES (?,?,?,1,?,?,1,0,?,?,'confirmed','manual')", (new_id(), inv_id, self.ctx.org_id, raw, item, price, price * 8 // 10))

    def shelf(self, item, **prices):
        """Boxes on the shelf: {batch: its own price, or None for one that follows the card}; the owner's question is on."""
        lots = {}
        with self.db.transaction():
            for n, price in prices.items():
                lots[n] = inv.get_or_create_batch(self.db, self.ctx, item, n, f"20{29 + len(lots)}-06-30")
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, lots[n]))
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=4, batch_id=lots[n], movement_type="purchase", unit_cost=Decimal("5"))
            self.db.execute("INSERT OR REPLACE INTO org_settings (org_id, key, value) VALUES (?,?,'1')", (self.ctx.org_id, cat.STOCK_REPRICE_KEY))
        return lots

    def check(self, item=None, key=None, ctx=None):
        rows = item_health(self.db, ctx or self.ctx)["rows"]
        return [r for r in rows if item in (None, r["item_id"]) and key in (None, r["key"])]

    def fixes(self, item, key):
        return [f["changes"] for r in self.check(item, key) for f in r["fixes"]]

    def card(self, item, *fields):
        r = self.db.one("SELECT * FROM items WHERE id=?", (item,))
        return tuple(r[f] for f in fields) if len(fields) > 1 else r[fields[0]]


class TestWhatIsFound(Pharmacy):
    def test_the_most_sold_first_whatever_the_fault(self):
        quiet = self.item(name_en="Zanquiet 21 tab", pack_size=6, base_unit_name="شريط", public_price=1200, sold=1)                 # «bad», sells once
        busy = self.item(name_ar="زانبييييزى 5 مجم 10 قرص", sold=50)                                                      # a slip, sells every day
        idle = self.item(name_en="Zanidle")
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=idle, qty_delta=2, batch_id=None, movement_type="opening", unit_cost=Decimal("1"))   # no expiry: nothing ready for it
        rows = self.check()
        self.assertEqual([(r["item_id"], r["key"], r["sold"]) for r in rows], [(busy, "name_slip", 50), (quiet, "pack_vs_name", 1), (idle, "stock_no_expiry", 0)])

    def test_two_names_that_say_two_boxes(self):
        it = self.item(name_en="Zantab 500mg 24 tab", name_ar="زانتاب 250مجم 24قرص")
        self.assertEqual(self.fixes(it, "names_differ"), [{"name_ar": "زانتاب 500مجم 24قرص"}, {"name_en": "Zantab 250mg 24 tab"}])
        self.bought(it, 1000, raw="ZANTAB 250 MG 24 TAB")                                          # the supplier's paper agrees with the Arabic
        self.assertEqual(self.fixes(it, "names_differ"), [{"name_en": "Zantab 250mg 24 tab"}, {"name_ar": "زانتاب 500مجم 24قرص"}])
        grams = self.item(name_en="Zangram 500mg 14 tab", name_ar="زانجرام 1 جم 14 قرص")
        self.assertEqual(self.fixes(grams, "names_differ"), [{"name_ar": "زانجرام 0.5 جم 14 قرص"}, {"name_en": "Zangram 1000mg 14 tab"}])
        count = self.item(name_en="Zancount 30 tab", name_ar="زانكاونت 20 قرص #2شريط", pack_size=2)
        self.assertEqual(self.fixes(count, "names_differ"), [{"name_ar": "زانكاونت 30 قرص #2شريط"}, {"name_en": "Zancount 20 tab"}])
        form = self.item(name_en="Zanform 60ml syrup", name_ar="زانفورم 20 قرص")
        self.assertEqual([(r["key"], r["fixes"]) for r in self.check(form)], [("names_differ", [])])          # two shapes: no number to put right

    def test_two_names_that_agree_are_left_alone(self):
        for en, ar in (("Zana 1gm 14 tab", "زانا 1000 مجم 14 قرص"), ("Zanb 875/125 mg 14 tab", "زانب 1 جم 14 قرص"), ("Zanc 50/1000 mg 30 tab", "زانك 1000/50 مجم 30 قرص"),
                       ("Zand 48 tab", "زاند 48 قرص #4شرايط"), ("Zane 5mg/5ml syrup", "زانإى شراب 100 مل"), ("Zanf", "زانف 5 مجم"), ("Zang 10mg/20mg 30 tab", "زانج 10 مج 20 مج 30 قرص")):
            it = self.item(name_en=en, name_ar=ar)
            self.assertEqual(self.check(it, "names_differ"), [], (en, ar))

    def test_the_price_of_the_last_invoice(self):
        late, early, same = (self.item(name_en=f"Zanprice{n}", public_price=1000) for n in range(3))
        self.bought(late, 1250), self.bought(early, 1100, at="2001-01-01T00:00:00.000Z"), self.bought(same, 1000)
        with self.db.transaction():                                                                  # the card's price was set after the old invoice
            self.db.execute("INSERT INTO item_price_history (id, org_id, item_id, public_price, source) VALUES (?,?,?,1000,'manual')", (new_id(), self.ctx.org_id, early))
        self.assertEqual(self.fixes(late, "price_not_last"), [{"public_price": 1250}])
        self.assertEqual((self.check(early), self.check(same)), ([], []))
        self.bought(late, 2000, at="2099-01-02T00:00:00.000Z")                                       # far away: one row, not two
        self.assertEqual([r["key"] for r in self.check(late)], ["price_not_last"])

    def test_no_price_no_unit_and_the_strength_field(self):
        priced = self.item(name_en="Zannoprice", public_price=None)
        self.bought(priced, 700)
        bare = self.item(name_en="Zanbare", public_price=None)
        self.assertEqual((self.fixes(priced, "no_public_price"), self.fixes(bare, "no_public_price")), ([{"public_price": 700}], []))
        units = {self.item(name_en=n, pack_size=p, base_unit_name="وحدة"): w for n, p, w in (
            ("Zanu 30 tab", 3, "شريط"), ("Zanv 6 amp", 6, "امبول"), ("Zanw cream", 1, "علبة"), ("Zanx", 4, None),
            # counted by the tablet, the capsule, the effervescent tablet: one of its units is that, and never a strip or a sachet (Codex on 971)
            ("Zany 30 tab", 30, "قرص"), ("Zanz 20 cap", 20, "كبسولة"), ("زانكيو 12 قرص فوار", 12, "قرص"), ("Zanr 10 supp", 2, "شريط"), ("Zans 10 supp", 10, "لبوسة"),
            ("Zant amp", 5, "امبول"), ("Zano 30 tab", 7, None), ("Zanp tab", 3, None), ("Zank 20 eff tab", 2, None),
            # the word after the number is what was counted: a sachet that fizzes was offered as a tablet (REVIEW, 24/12/2026)
            ("زانج فوار 12 كيس", 12, "كيس"), ("زانك 12 كيس فوار", 12, "كيس"), ("Zanl eff 12 sachets", 12, "كيس"), ("زانم فوار 10 أكياس", 10, "كيس"))}
        units[self.item(name_en="Zantwo 12 tab", name_ar="زانتو 12 كيس", pack_size=12, base_unit_name="وحدة")] = None      # two names, two things: he says which
        with self.db.transaction():
            for it in units:
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=12, batch_id=None, movement_type="opening", unit_cost=Decimal("1"))
        for it, want in units.items():
            self.assertEqual(self.fixes(it, "no_unit"), [{"base_unit_name": want}] if want else [])
        field = self.item(name_en="Zanfield 40mg 20 tab", strength="20mg")
        self.assertEqual(self.fixes(field, "strength_field"), [{"strength": "40mg"}])


class TestLeftAsItIs(Pharmacy):
    def test_a_row_he_left_comes_back_with_a_new_fact_only(self):
        it = self.item(name_en="Zanprice", public_price=1000)
        self.bought(it, 1250)
        row = self.check(it)[0]
        before = tuple(self.db.one("SELECT * FROM items WHERE id=?", (it,)))
        fx.leave(self.db, self.ctx, it, row["key"], row["text"], True)
        r = item_health(self.db, self.ctx)
        self.assertEqual((r["rows"], r["counts"], r["total"], [x["item_id"] for x in r["left"]]), ([], {}, 0, [it]))
        self.assertEqual(tuple(self.db.one("SELECT * FROM items WHERE id=?", (it,))), before)
        self.bought(it, 1300, at="2099-01-01T00:00:00.000Z")                                       # another price: another question
        self.assertEqual((self.fixes(it, "price_not_last"), item_health(self.db, self.ctx)["left"]), ([{"public_price": 1300}], []))
        row = self.check(it)[0]
        for left, there in ((True, []), (False, [row["text"]])):
            fx.leave(self.db, self.ctx, it, row["key"], row["text"], left)
            self.assertEqual([x["text"] for x in self.check(it)], there)
        for bad in (("", "x", True), ("k", "", True), ("k", "x", 1), (None, "x", True), ("k", "x" * 1001, True)):
            with self.assertRaises(ValidationFailed):
                fx.leave(self.db, self.ctx, it, *bad)
        with self.assertRaises(NotFound):
            fx.leave(self.db, self.second_tenant()[1], it, "k", "x", True)


class TestOnePressAndBack(Pharmacy):
    def take(self, item, key, n=0, ctx=None):
        return fx.accept(self.db, ctx or self.ctx, item, key, self.fixes(item, key)[n])["fixed"]

    def test_a_name_there_and_back(self):
        it = self.item(name_en="Zantab 500mg 24 tab", name_ar="زانتاب 250مجم 24قرص")
        whole = dict(self.db.one("SELECT * FROM items WHERE id=?", (it,)))
        fix = self.take(it, "names_differ")
        self.assertEqual((self.card(it, "name_ar"), self.check(it, "names_differ")), ("زانتاب 500مجم 24قرص", []))
        listed = item_health(self.db, self.ctx)["fixed"]
        self.assertEqual([(f["id"], f["key"], f["was"], f["now"]) for f in listed], [(fix, "names_differ", {"name_ar": "زانتاب 250مجم 24قرص"}, {"name_ar": "زانتاب 500مجم 24قرص"})])
        self.assertEqual(fx.undo(self.db, self.ctx, fix), {"back": {"name_ar": "زانتاب 250مجم 24قرص"}})
        now = dict(self.db.one("SELECT * FROM items WHERE id=?", (it,)))
        self.assertEqual({k for k in now if now[k] != whole[k]}, {"updated_at"})
        with self.assertRaises(NotFound):
            fx.undo(self.db, self.ctx, fix)                                                           # once

    def test_a_price_goes_through_its_own_door(self):
        it = self.item(name_en="Zanprice", public_price=1000)
        self.bought(it, 1250)
        fix = self.take(it, "price_not_last")
        self.assertEqual(self.card(it, "public_price"), 1250)
        self.assertEqual(self.db.one("SELECT public_price, previous_price, source FROM item_price_history WHERE item_id=? ORDER BY rowid DESC", (it,))[0:3], (1250, 1000, "manual"))
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications WHERE kind='price_change'")["n"], 1)
        self.assertEqual(self.check(it), [])
        fx.undo(self.db, self.ctx, fix)
        self.assertEqual((self.card(it, "public_price"), self.check(it)), (1000, []))                 # his answer after the invoice: asked no more

    def test_a_new_price_asks_about_the_shelf_and_the_way_back_puts_it_back(self):
        """The manager's review: with his question on, the button was refused and the screen had no place to answer."""
        it = self.item(name_en="Zanshelf", public_price=1000)
        self.bought(it, 1250)
        lots = self.shelf(it, OLD=900, FOLLOWS=None)
        now = lambda: (self.card(it, "public_price"), *(self.db.one("SELECT public_price p FROM batches WHERE id=?", (b,))["p"] for b in lots.values()))
        [change] = self.fixes(it, "price_not_last")
        with self.assertRaises(ValidationFailed) as e:
            fx.accept(self.db, self.ctx, it, "price_not_last", change)
        self.assertEqual((e.exception.code, now()), ("stock_price_required", (1000, 900, None)))
        for mode, chosen, want in (("all", [], (1250, 1250, 1250)), ("keep", [], (1250, 900, 1000)), ("per_batch", [lots["OLD"]], (1250, 1250, 1000))):
            fix = fx.accept(self.db, self.ctx, it, "price_not_last", change, {"mode": mode, "batches": chosen})["fixed"]
            self.assertEqual(now(), want, mode)
            self.assertEqual(fx.undo(self.db, self.ctx, fix), {"back": {"public_price": 1000, "no_price": 0}})
            self.assertEqual(now(), (1000, 900, None), mode)
            with self.assertRaises(NotFound):
                fx.undo(self.db, self.ctx, fix)
            self.again(it)
        fix = fx.accept(self.db, self.ctx, it, "price_not_last", change, {"mode": "all"})["fixed"]
        with self.db.transaction():                          # one lot was priced by hand after it: it is left, and said
            self.db.execute("UPDATE batches SET public_price=1300 WHERE id=?", (lots["OLD"],))
        self.assertEqual(fx.undo(self.db, self.ctx, fix)["kept"], 1)
        self.assertEqual(now(), (1000, 1300, None))

    def again(self, item):
        with self.db.transaction():                          # his answer was before the invoice again: the check asks once more
            self.db.execute("UPDATE item_price_history SET observed_at='2020-01-01T00:00:00.000Z' WHERE item_id=?", (item,))

    def test_a_correction_of_the_card_alone_goes_back_alone(self):
        it = self.item(name_en="Zanalone", public_price=1000)
        self.bought(it, 1250)
        fix = self.take(it, "price_not_last")                # nothing on the shelf: nothing was asked
        self.shelf(it, LATER=None)
        fx.undo(self.db, self.ctx, fix)                      # and a lot that came since follows the card, as it did
        self.assertEqual((self.card(it, "public_price"), self.db.one("SELECT public_price p FROM batches WHERE item_id=?", (it,))["p"]), (1000, None))

    def test_no_price_by_choice_comes_back_as_it_was(self):
        it = self.item(name_en="Zanchoice", public_price=None, no_price=True)
        self.bought(it, 700)
        fix = self.take(it, "no_public_price")
        self.assertEqual(self.card(it, "public_price", "no_price"), (700, 0))
        fx.undo(self.db, self.ctx, fix)
        self.assertEqual(self.card(it, "public_price", "no_price"), (None, 1))

    def test_a_barcode_there_and_back(self):
        self.item(name_en="Zanowner", code="6221000012341")
        it = self.item(name_en="Zanwrong")
        cat.add_barcode(self.db, self.ctx, it, "6221000012341")
        fix = self.take(it, "barcode_is_other_code")
        codes = lambda: [r["barcode"] for r in self.db.all("SELECT barcode FROM item_barcodes WHERE item_id=?", (it,))]      # noqa: E731
        self.assertEqual((codes(), self.check(it)), ([], []))
        fx.undo(self.db, self.ctx, fix)
        self.assertEqual(codes(), ["6221000012341"])

    def test_only_what_the_program_offers_now(self):
        it = self.item(name_en="Zanprice", public_price=1000)
        self.bought(it, 1250)
        for bad, wrong in ((lambda: fx.accept(self.db, self.ctx, it, "price_not_last", {"public_price": 1}), Conflict), (lambda: fx.accept(self.db, self.ctx, it, "names_differ", {"public_price": 1250}), Conflict),
                           (lambda: fx.accept(self.db, self.ctx, it, "price_not_last", {"pack_size": 9}), ValidationFailed), (lambda: fx.accept(self.db, self.ctx, it, "x", {}), ValidationFailed),
                           (lambda: fx.accept(self.db, self.ctx, it, None, "x"), ValidationFailed), (lambda: fx.accept(self.db, self.ctx, "nobody", "price_not_last", {"public_price": 1250}), NotFound)):
            with self.assertRaises(wrong):
                bad()
        self.bought(it, 1300, at="2099-02-01T00:00:00.000Z")                                         # another invoice came between the look and the press
        with self.assertRaises(Conflict) as e:
            fx.accept(self.db, self.ctx, it, "price_not_last", {"public_price": 1250})
        self.assertEqual((e.exception.code, self.card(it, "public_price")), ("fix_changed", 1000))

    def test_a_correction_somebody_changed_again_stays(self):
        it = self.item(name_en="Zantab 500mg 24 tab", name_ar="زانتاب 250مجم 24قرص")
        fix = self.take(it, "names_differ")
        cat.update_item(self.db, self.ctx, it, {"name_ar": "زانتاب 500 مجم 24 قرص جديد"})
        with self.assertRaises(Conflict) as e:
            fx.undo(self.db, self.ctx, fix)
        self.assertEqual((e.exception.code, self.card(it, "name_ar")), ("fix_overtaken", "زانتاب 500 مجم 24 قرص جديد"))

    def test_who_may(self):
        it = self.item(name_en="Zanprice", public_price=1000)
        self.bought(it, 1250)
        for gone in ("items.price", "items.write"):
            weak = replace(self.ctx, permissions=self.ctx.permissions - {gone})
            for do in (lambda: fx.accept(self.db, weak, it, "price_not_last", {"public_price": 1250}), lambda: fx.undo(self.db, weak, "x"), lambda: fx.tidy_spaces(self.db, weak, 1),
                       lambda: fx.undo_spaces(self.db, weak, "x")):
                with self.assertRaises(Forbidden):
                    do()
        fix = self.take(it, "price_not_last")
        other = self.second_tenant()[1]
        for do in (lambda: fx.accept(self.db, other, it, "price_not_last", {"public_price": 1250}), lambda: fx.undo(self.db, other, fix)):
            with self.assertRaises(NotFound):
                do()

    def test_a_hidden_item_is_nobodys_but_the_owners(self):
        it = self.item(name_en="Zanhidden", public_price=1000, hidden=True)
        self.bought(it, 1250)
        weak = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertEqual((self.check(it, ctx=weak), len(self.check(it))), ([], 1))
        with self.assertRaises(NotFound):
            fx.accept(self.db, weak, it, "price_not_last", {"public_price": 1250})
        self.take(it, "price_not_last")
        self.assertEqual((item_health(self.db, weak)["fixed"], len(item_health(self.db, self.ctx)["fixed"])), ([], 1))


class TestAllTheSpaces(Pharmacy):
    def test_together_and_back(self):
        a = self.item(name_ar="زانتاب 500مجم 30قرص", sold=9)
        b = self.item(name_en="ZANTWO  20 TAB", name_ar="زانتو 20قرص")
        c, slip = self.item(name_en="ZANTHREE 10 TAB"), self.item(name_ar="زانفور فور فور 5 مجم")
        unit = self.item(name_ar="زانيونت 10 مج 20 قرص")
        self.item(name_ar="زاندوبل 5 مجم 20 قرص"), self.item(name_ar="زاندوبل 5ملجرام 20قرص")      # after the press they would be one name
        names = lambda: {r["id"]: (r["name_ar"], r["name_en"], r["name_norm"], r["name_ar_norm"], r["dedupe_key"]) for r in self.db.all("SELECT * FROM items WHERE status='active'")}      # noqa: E731
        before, found = names(), lambda q: [r["id"] for r in matching_ids(self, q)]
        at = found("زانتاب 500")
        s = item_health(self.db, self.ctx)["spaces"]
        self.assertEqual((s["count"], s["last"], s["sample"][0]), (4, None, ["زانتاب 500مجم 30قرص", "زانتاب 500 مجم 30 قرص"]))
        self.assertEqual({r["name"] for r in self.check(key="duplicate_name")}, {"زاندوبل 5 مجم 20 قرص", "زاندوبل 5ملجرام 20قرص"})
        with self.assertRaises(Conflict):
            fx.tidy_spaces(self.db, self.ctx, 3)
        done = fx.tidy_spaces(self.db, self.ctx, 4)
        self.assertEqual((done["items"], done["left"]), (3, 1))
        now = names()
        self.assertEqual((now[a][0], now[b][:2], now[c], now[slip]), ("زانتاب 500 مجم 30 قرص", ("زانتو 20 قرص", "ZANTWO 20 TAB"), before[c], before[slip]))
        self.assertEqual({i: v[2:] for i, v in now.items() if i != unit}, {i: v[2:] for i, v in before.items() if i != unit})      # what the search and the invoices read
        self.assertEqual((now[unit][0], now[unit][3], now[unit][4]), ("زانيونت 10 مجم 20 قرص", "زانيونت 10 مجم 20 قرص", before[unit][4]))      # the same item to the doubles
        self.assertEqual(found("زانتاب 500"), at)
        self.assertEqual((item_health(self.db, self.ctx)["spaces"]["count"], item_health(self.db, self.ctx)["spaces"]["last"]["items"]), (1, 3))
        cat.update_item(self.db, self.ctx, b, {"name_ar": "زانتو 20 قرص جديد"})
        self.assertEqual(fx.undo_spaces(self.db, self.ctx, done["run"]), {"back": 2, "kept": 1})
        self.assertEqual((names()[a], names()[unit], names()[b][0]), (before[a], before[unit], "زانتو 20 قرص جديد"))
        with self.assertRaises(NotFound):
            fx.undo_spaces(self.db, self.ctx, done["run"])
        self.assertEqual({r["action"] for r in self.db.all("SELECT action FROM audit_log WHERE entity_id IS NULL AND action LIKE 'item.%'")}, {"item.names_spaced"})

    def test_who_may_not_see_a_hidden_item_does_not_take_its_name_back(self):
        seen, unseen = self.item(name_ar="زانسين 500مجم 30قرص"), self.item(name_ar="زانخفي 500مجم 30قرص", hidden=True)
        name = lambda i: self.db.one("SELECT name_ar FROM items WHERE id=?", (i,))["name_ar"]      # noqa: E731
        run = fx.tidy_spaces(self.db, self.ctx, 2)["run"]
        weak = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertEqual(fx.undo_spaces(self.db, weak, run), {"back": 1, "kept": 0})                 # and he is not told that there is another
        self.assertEqual((name(seen), name(unseen)), ("زانسين 500مجم 30قرص", "زانخفي 500 مجم 30 قرص"))


def matching_ids(case, q):
    return matching.search(case.db, case.ctx.org_id, q) if hasattr(matching, "search") else case.db.all("SELECT id FROM items WHERE name_ar_norm LIKE ?", (f"%{normalize_text(q)}%",))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/item-health'); await p.reload();
  const words = async (l) => (await l.innerText()).replace(/\s+/g, ' ').trim();
  const row = (n) => p.locator('#ihOut tbody tr').nth(n);
  await row(0).waitFor();
  out.first = await words(row(0)); out.spaces = await words(p.locator('#ihSpaces'));
  if (shot) await p.screenshot({ path: shot + '-1.png', fullPage: true });
  await row(0).locator('[data-take]').first().focus();
  await p.keyboard.press('Enter');
  await row(0).locator('[data-undo]').waitFor();
  out.next = await p.evaluate(() => document.activeElement.closest('tr')?.dataset.row);
  await p.keyboard.press('Enter');
  await row(1).locator('[data-undo]').waitFor();
  await row(1).locator('[data-undo]').click();
  await row(1).locator('[data-take]').first().waitFor();
  await row(2).locator('[data-leave]').click();
  await p.waitForFunction(() => document.querySelectorAll('#ihOut tbody tr').length === 2);
  await p.locator('#ihSpaceGo').click();
  await p.locator('#ihSpaceBack').waitFor();
  await p.locator('#ihFixed summary').nth(1).click();
  await p.locator('#ihFixed [data-again]').click();
  await p.waitForFunction(() => document.querySelectorAll('#ihOut tbody tr').length === 1 && document.querySelectorAll('#ihFixed details').length === 1);
  out.fixed = await words(p.locator('#ihFixed summary').first());
  await p.locator('#ihFixed summary').first().click();
  out.was = await words(p.locator('#ihFixed tbody tr').first());
  await p.setViewportSize({ width: 390, height: 844 });
  out.over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (shot) await p.screenshot({ path: shot + '-390.png', fullPage: true });
  await p.locator('#ihFixed [data-back]').first().click();
  await p.locator('#ihFixed summary').waitFor({ state: 'detached' });
  await p.locator('#ihSpaceBack').click();
  await p.locator('#ihSpaceGo').waitFor();
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


SHELF = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const errors = []; p.on('pageerror', (e) => errors.push(e.message));
  const out = {}, row = p.locator('#ihOut tbody tr').first(), id = () => row.locator('a[href*="/edit"]').getAttribute('href').then((h) => h.split('/')[2]);
  await p.goto(base + '/#/item-health'); await row.locator('[data-take]').waitFor();
  const item = await id();
  const now = () => p.evaluate(async (i) => { const c = await (await fetch(`/api/items/${i}/card`)).json(); return [c.public_price, c.reprice_stock[0].public_price]; }, item);
  await row.locator('[data-take]').click(); await p.locator('dialog[open] [data-sp-mode]').waitFor();
  out.asked = await p.locator('dialog[open]').innerText();
  await p.locator('dialog[open] button[value=cancel]').click(); await row.locator('[data-take]:enabled').waitFor(); out.left = await now();
  await row.locator('[data-take]').click(); await p.locator('dialog[open] button[value=save]').click(); await row.locator('[data-undo]').waitFor(); out.saved = await now();
  await row.locator('[data-undo]').click(); await row.locator('[data-take]:enabled').waitFor(); out.back = await now();
  out.errors = errors; console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Pharmacy):
    def test_one_press_each_by_the_keyboard_and_back(self):
        import os
        a = self.item(name_en="Zantab 500mg 24 tab", name_ar="زانتاب 250 مجم 24 قرص", sold=40)
        b = self.item(name_en="Zanprice", public_price=1000, sold=20)
        self.bought(b, 1250)
        self.item(name_ar="زانسبيس 30قرص"), self.item(name_ar="زانسلييييب 5 مجم", sold=10)
        before = [tuple(r) for r in self.db.all("SELECT id, name_ar, name_en, public_price FROM items ORDER BY id")]
        out = run_node(self, SCREEN, "owner", OWNER_PW, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual((out["errors"], out["next"], out["fixed"]), ([], "1", "اتصحح من هنا قبل كده (1)"))
        self.assertIn("اتباع في 40 فاتورة", out["first"])
        self.assertIn("الاسم العربي يبقى زانتاب 500 مجم 24 قرص", out["first"])
        self.assertIn("1 اسم ناقصه مسافة أو وحدته مكتوبة بطريقة تانية", out["spaces"])
        self.assertIn("الاسم العربي يبقى زانتاب 250 مجم 24 قرص", out["was"])
        self.assertLessEqual(out["over"], 0)
        self.assertEqual([tuple(r) for r in self.db.all("SELECT id, name_ar, name_en, public_price FROM items ORDER BY id")], before)
        self.assertEqual(len([1 for r in self.db.all("SELECT after_json FROM audit_log WHERE after_json IS NOT NULL") if "fix" in json.loads(r["after_json"])]), 2)
        self.assertTrue(a)

    def test_the_shelfs_question_on_the_screen(self):
        it = self.item(name_en="Zanshelf", public_price=1000, sold=20)
        self.bought(it, 1250)
        lot = self.shelf(it, OLD=900)["OLD"]
        out = run_node(self, SHELF, "owner", OWNER_PW)
        self.assertEqual(out["errors"], [])
        self.assertIn("هيتسعّر إزاي؟", out["asked"])
        self.assertEqual((out["left"], out["saved"], out["back"]), ([1000, 900], [1250, 1250], [1000, 900]))
        self.assertEqual((self.card(it, "public_price"), self.db.one("SELECT public_price p FROM batches WHERE id=?", (lot,))["p"]), (1000, 900))

    def test_the_routes(self):
        for url, body in (("/api/items/x/fix", {}), ("/api/item-fixes/x/undo", {}), ("/api/item-fixes/spaces", {})):
            self.assertEqual(self.c.post(url, json=body, headers=H).status_code, 401)
        self.http_login()
        for url, body, code in (("/api/items/x/fix", {}, 422), ("/api/items/x/fix", {"key": "a", "changes": {"strength": "1"}}, 404), ("/api/item-fixes/x/undo", {}, 404),
                                ("/api/item-fixes/spaces", {}, 409), ("/api/item-fixes/spaces", {"undo": "x"}, 404), ("/api/item-fixes/spaces", {"undo": {"a": 1}}, 404)):
            self.assertEqual(self.c.post(url, json=body, headers=H).status_code, code, (url, body))
        self.assertTrue(issubclass(Conflict, DomainError))
