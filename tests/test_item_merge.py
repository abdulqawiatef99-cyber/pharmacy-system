"""Two cards of one item made one (the owner's list of 23/12/2026; built switched off): the ledger is never rewritten, both codes go
on finding the item, and one press takes it back. Invented items only."""
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from unittest import mock

from app.catalog import matching, merge_items as mg, repack, service as cat
from app.catalog.card import card
from app.catalog.search import search
from app.core import people
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.procurement import demand
from app.inventory import layers
from app.recalls.service import Recalls
from app.sales.cash import CashDrawer
from app.sales.named import Typed
from app.sales.service import Sales
from tests import test_cost_layers as per_box
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import H, APICase

FAR, FARTHER = (local_today().replace(day=28) + timedelta(days=d) for d in (400, 500))


class Two(APICase):
    """`kept`: 10 units of lot B1 at a cost of 15. `gone`: 6 units of the same lot at 18, and 3 of lot B9."""

    def setUp(self):
        super().setUp()
        self.kept = self.item("701", name_en="Zanmerge 500mg 24 tab", public_price=4000)
        self.gone = self.item("702", name_ar="زانميرج 500 مجم 24 قرص", public_price=4000)
        self.stock(self.kept, "B1", FAR, 10, "15")
        self.b1, self.b9 = self.stock(self.gone, "B1", FAR, 6, "18"), self.stock(self.gone, "B9", FARTHER, 3, "18")
        cat.add_barcode(self.db, self.ctx, self.gone, "6221000012341")
        self.sup = self.db.one("SELECT id FROM suppliers")["id"]
        cat.set_supplier_code(self.db, self.ctx, self.sup, "S-9", self.gone)
        cat.add_alias(self.db, self.ctx, self.gone, "ZANMRG 500 F/C TAB", supplier_id=self.sup)
        mg.set_on(self.db, self.ctx, {"on": True})

    def item(self, code, **data):
        return cat.create_item(self.db, self.ctx, {"code": code, "pack_size": 2, "base_unit_name": "شريط", **data}, force=True)

    def stock(self, item, no, day, qty, cost, price=None):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, item, no, day and day.isoformat(), "day" if day else None, public_price=price)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=lot, movement_type="purchase", unit_cost=Decimal(cost))
        return lot

    def lots(self, item):
        return {(r["batch_no"], r["expiry_date"], r["public_price"]): r["qty"] for r in mg._lots(self.db, self.ctx.org_id, item)}

    def cost(self, item):
        return Decimal(self.db.one("SELECT avg_cost c FROM item_costs WHERE item_id=?", (item,))["c"])

    def merge(self, kept=None, gone=None):
        k, g = kept or self.kept, gone or self.gone
        return mg.merge(self.db, self.ctx, k, g, mg.look(self.db, self.ctx, k, g)["units"])

    def why(self, kept=None, gone=None):
        return mg.look(self.db, self.ctx, kept or self.kept, gone or self.gone)["why_not"]

    def sell(self, item, units):
        s = Sales(self.db)
        if not self.db.one("SELECT 1 FROM cash_shifts WHERE status='open'"):
            CashDrawer(self.db).open(self.ctx, 0)
        sid = s.create(self.ctx)
        d = s.add_line(self.ctx, sid, item, units=units)
        return s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(s.safety_check(self.ctx, sid)))})

    def found(self, q, **kw):
        return [i["id"] for i in search(self.db, self.ctx, q, **kw)["items"]]

    def everything(self):
        """All that a merge touches, lot by lot (a balance that went to nothing is as if it never was)."""
        tables = {t: sorted(map(repr, map(tuple, self.db.all(f"SELECT * FROM {t}")))) for t in ("items", "item_barcodes", "supplier_item_codes", "item_aliases", "customer_refills")}
        return tables, {i: (self.lots(i), self.cost(i)) for i in (self.kept, self.gone)}


class TestOneItem(Two):
    def test_the_shelf_moves_and_nothing_old_is_rewritten(self):
        old = self.sell(self.gone, 1)
        ledger = [tuple(r) for r in self.db.all("SELECT * FROM stock_movements ORDER BY rowid")]
        value = 10 * Decimal(15) + 8 * Decimal(18)
        run = self.merge()["merge"]
        self.assertEqual(self.lots(self.kept), {("B1", FAR.isoformat(), None): 15, ("B9", FARTHER.isoformat(), None): 3})
        self.assertEqual(self.lots(self.gone), {})
        self.assertAlmostEqual(self.cost(self.kept) * 18, value, delta=Decimal("0.0001"))                    # the money on the shelf is the same
        self.assertEqual([tuple(r) for r in self.db.all("SELECT * FROM stock_movements ORDER BY rowid LIMIT ?", (len(ledger),))], ledger)
        self.assertEqual({(r["movement_type"], r["ref_type"], r["ref_id"]) for r in self.db.all("SELECT * FROM stock_movements ORDER BY rowid DESC LIMIT 4")},
                         {("transfer_out", "item_merge", run), ("transfer_in", "item_merge", run)})
        self.assertEqual(self.db.one("SELECT item_id FROM sale_lines WHERE sale_id=?", (old["id"],))["item_id"], self.gone)
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_a_box_keeps_the_price_it_was_sold_at(self):
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4500})
        self.stock(self.gone, "B7", FAR, 2, "18", price=4200)
        self.merge()
        self.assertEqual(self.lots(self.kept), {("B1", FAR.isoformat(), None): 10, ("B1", FAR.isoformat(), 4500): 6, ("B9", FARTHER.isoformat(), 4500): 3, ("B7", FAR.isoformat(), 4200): 2})

    def test_both_codes_the_label_and_the_old_name_find_it(self):
        asked = ("702", "6221000012341", self.gone[-12:], "زانميرج")
        self.assertEqual([self.found(q) for q in asked], [[self.gone]] * 4)
        self.merge()
        self.assertEqual([self.found(q) for q in (*asked, "701", "Zanmerge")], [[self.kept]] * 6)
        self.assertEqual([self.found(q, scan=True) for q in ("702", "6221000012341", self.gone[-12:])], [[self.kept]] * 3)
        for line in ({"raw_name": "ZANMRG 500 F/C TAB"}, {"raw_name": "x", "raw_code": "S-9"}, {"raw_name": "x", "raw_barcode": "6221000012341"}, {"raw_name": "زانميرج 500 مجم 24 قرص"}):
            self.assertEqual(matching.match_line(self.db, self.ctx.org_id, supplier_id=self.sup, **line).item_id, self.kept, line)
        self.assertEqual((card(self.db, self.ctx, self.gone)["merged_into"]["item_id"], [m["code"] for m in card(self.db, self.ctx, self.kept)["merged_here"]]), (self.kept, ["702"]))

    def test_the_old_name_names_it_and_a_piece_of_it_does_not(self):
        self.merge()
        for q, named in (("زانميرج", True), ("زانميرج 500", True), ("702", True), ("zanmerge", True)):
            r = search(self.db, self.ctx, q)
            self.assertEqual([(i["id"], bool(Typed(q, r["hint"]).rank(i))) for i in r["items"]], [(self.kept, named)], q)      # Enter at the sale takes it
        self.assertEqual(mg.by_old_name(self.db, self.ctx.org_id, "ميرج"), [])                                                  # the middle of a word is no name

    def test_the_old_name_offers_no_card_that_was_stopped_since(self):
        self.merge()
        self.assertEqual([r["id"] for r in search(self.db, self.ctx, "زانميرج")["items"]], [self.kept])
        cat.update_item(self.db, self.ctx, self.kept, {"status": "inactive"})
        self.assertEqual(search(self.db, self.ctx, "زانميرج")["items"], [])

    def test_a_code_with_a_twin_of_its_own(self):
        other = self.item("E702", name_en="Zanother 10 tab")
        self.merge()
        self.assertEqual((self.found("702"), self.found("702", scan=True), self.found("E702")), ([self.kept], [self.kept], [other]))

    def test_what_was_sold_on_both_is_the_items_demand(self):
        end = local_today().replace(day=1) - timedelta(days=1)
        with self.db.transaction():
            for item, n in ((self.kept, 8), (self.gone, 6)):
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start, period_end, qty_base, source) VALUES (?,?,?,?,?,?,?,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, item, end.replace(day=1).isoformat(), end.isoformat(), n))
        said = lambda: {i: v[end.isoformat()[:7]] for i, v in demand.monthly(self.db, self.ctx, months=3)["items"].items()}      # noqa: E731
        self.assertEqual(said(), {self.kept: {"units": 8, "events": 4}, self.gone: {"units": 6, "events": 3}})
        run = self.merge()["merge"]
        self.assertEqual(said(), {self.kept: {"units": 14, "events": 7}})
        self.assertEqual(demand.monthly(self.db, self.ctx, months=3, item_id=self.kept)["items"], demand.monthly(self.db, self.ctx, months=3)["items"])
        mg.undo(self.db, self.ctx, run)
        self.assertEqual(said()[self.gone], {"units": 6, "events": 3})


class TestTheWayBack(Two):
    def test_everything_as_it_was(self):
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4500})
        with self.db.transaction():
            customer = new_id()
            self.db.execute("INSERT INTO customers (id, org_id, name) VALUES (?,?,'ع')", (customer, self.ctx.org_id))
            self.db.execute("INSERT INTO customer_refills (id, org_id, customer_id, item_id, qty_base) VALUES (?,?,?,?,2)", (new_id(), self.ctx.org_id, customer, self.gone))
        before = self.everything()
        run = self.merge()["merge"]
        self.assertNotEqual(self.everything(), before)
        self.assertEqual(self.db.one("SELECT item_id i FROM customer_refills")["i"], self.kept)
        mg.set_on(self.db, self.ctx, {"on": False})                                     # the switch never holds the way back
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 9, "stayed": 0})
        self.assertEqual(self.everything(), before)
        self.assertEqual((self.found("702"), inv.verify_balances(self.db, self.ctx.org_id)), ([self.gone], []))
        with self.assertRaises(NotFound):
            mg.undo(self.db, self.ctx, run)
        self.assertEqual([r["action"] for r in self.db.all("SELECT action FROM audit_log WHERE action LIKE 'item.merge%' ORDER BY seq")], ["item.merge", "item.merge_undo"])

    def test_what_was_sold_since_stays_sold(self):
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4500})
        run = self.merge()["merge"]
        self.sell(self.kept, 13)                                                         # the ten of lot B1 at the old price, and three of the six that came
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 6, "stayed": 3})
        self.assertEqual((sum(self.lots(self.kept).values()), sum(self.lots(self.gone).values())), (0, 6))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_what_was_bought_since_is_the_cards_own(self):
        """Six came to ten of the same lot, thirteen were sold and five bought: three of the merge are left. Six went back, and with them three of the new boxes."""
        run = self.merge()["merge"]
        self.sell(self.kept, 13)
        self.stock(self.kept, "B1", FAR, 5, "20")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 6, "stayed": 3})                                 # and the three of the other lot
        self.assertEqual((list(self.lots(self.kept).values()), sorted(self.lots(self.gone).values())), ([5], [3, 3]))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_what_is_sold_after_a_new_purchase_is_still_the_oldest(self):
        run = self.merge()["merge"]
        self.stock(self.kept, "B1", FAR, 5, "20")
        self.sell(self.kept, 13)                                                         # the ten of its own, and three of the six
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 6, "stayed": 3})

    def test_boxes_brought_later_are_counted_by_their_own_arrival(self):
        """All that came with the merge was sold, five were bought and sold after it, and then two of an old sale were given back and brought: those two are the merge's."""
        run = self.merge()["merge"]
        self.sell(self.kept, 16)
        self.stock(self.kept, "B1", FAR, 5, "20")
        self.sell(self.kept, 5)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=2, batch_id=self.b1, movement_type="sale_return", unit_cost=Decimal(18))
        mg.bring(self.db, self.ctx, run)
        self.stock(self.kept, "B1", FAR, 4, "20")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 5, "stayed": 6})                                 # the two, and the three of the other lot
        self.assertEqual((list(self.lots(self.kept).values()), sorted(self.lots(self.gone).values())), ([4], [2, 3]))

    def test_a_box_given_back_is_of_its_own_sale(self):
        """Ten were sold before the merge and all that came with it after it; two of the first sale come back, and none of them is the merge's."""
        first = self.sell(self.kept, 10)
        run = self.merge()["merge"]
        self.sell(self.kept, 6)
        Sales(self.db).return_items(self.ctx, first["id"], {first["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 3, "stayed": 6})                                 # the other lot alone
        self.assertEqual((list(self.lots(self.kept).values()), list(self.lots(self.gone).values())), ([2], [3]))

    def test_a_box_given_back_is_of_its_own_line(self):
        """Ten of its own on one line of a sale and the six of the merge on another, at another discount: two of the first line come back."""
        run = self.merge()["merge"]
        s = Sales(self.db)
        CashDrawer(self.db).open(self.ctx, 0)
        sid = s.create(self.ctx)
        s.add_line(self.ctx, sid, self.kept, units=10)
        d = s.add_line(self.ctx, sid, self.kept, units=6, discount_bp=500)
        self.assertEqual([l["qty_base"] for l in d["lines"]], [10, 6])
        s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(s.safety_check(self.ctx, sid)))})
        s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 3, "stayed": 6})                                 # the other lot alone
        self.assertEqual((list(self.lots(self.kept).values()), list(self.lots(self.gone).values())), ([2], [3]))

    def test_a_purchase_cancelled_since_takes_its_own_boxes(self):
        run = self.merge()["merge"]
        self.sell(self.kept, 13)
        self.stock(self.kept, "B1", FAR, 5, "20")
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='B1'", (self.kept,))["id"]
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.kept, qty_delta=-5, batch_id=lot, movement_type="purchase_reversal", unit_cost=Decimal(20))
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 6, "stayed": 3})

    def test_what_came_and_left_again_since_counts_for_nothing(self):
        """A count that found two and lost them again, while three of the merge are left; and a sale given back: its boxes had been there."""
        run = self.merge()["merge"]
        sold = self.sell(self.kept, 13)
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='B1'", (self.kept,))["id"]
        for found in (2, -2):
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=self.kept, qty_delta=found, batch_id=lot, movement_type="adjustment", unit_cost=Decimal(15), ref_type="count", ref_id=f"count {found}")
        Sales(self.db).return_items(self.ctx, sold["id"], {sold["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 8, "stayed": 1})
        self.assertEqual((self.lots(self.kept), sorted(self.lots(self.gone).values())), ({}, [3, 5]))

    def test_each_of_three_merges_takes_its_own_home(self):
        """Two, three and five came to one lot that held none. The first merge is taken back, three are sold: they are the second one's, and the third has its
        five. The first one's way back was counted on the newest boxes: the second got two that were sold, and the third three of its five (26/12/2026)."""
        kept, *three = (self.item(f"80{i}", name_en=f"Zanthree{w} 500mg 24 tab", public_price=4000) for i, w in enumerate("xabc"))
        for i, n in zip(three, (2, 3, 5)):
            self.stock(i, "B1", FAR, n, "15")
        a, b, c = (self.merge(kept, i)["merge"] for i in three)
        self.assertEqual(mg.undo(self.db, self.ctx, a), {"units": 2, "stayed": 0})
        sold = self.sell(kept, 3)
        self.assertEqual(mg.undo(self.db, self.ctx, b), {"units": 0, "stayed": 3})
        self.assertEqual(mg.undo(self.db, self.ctx, c), {"units": 5, "stayed": 0})
        self.assertEqual([sum(self.lots(i).values()) for i in (kept, *three)], [0, 2, 0, 5])
        Sales(self.db).return_items(self.ctx, sold["id"], {sold["lines"][0]["id"]: 3}, refund_method="cash", reason="مرتجع")      # its merge is gone: it stays where it was sold
        self.assertEqual([sum(self.lots(i).values()) for i in (kept, *three)], [3, 2, 0, 5])
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_an_old_sale_returned_comes_to_the_card_that_stayed_with_one_press(self):
        old = self.sell(self.gone, 2)
        run = self.merge()["merge"]
        here = lambda: [m["returned"] for m in card(self.db, self.ctx, self.kept)["merged_here"]]      # noqa: E731
        self.assertEqual(here(), [0])
        with self.assertRaises(Conflict):
            mg.bring(self.db, self.ctx, run)                                             # nothing there
        Sales(self.db).return_items(self.ctx, old["id"], {old["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        self.assertEqual((here(), sum(self.lots(self.kept).values()), sum(self.lots(self.gone).values())), ([2], 17, 2))      # seen on the card that stayed
        value = self.cost(self.kept) * 17 + self.cost(self.gone) * 2
        self.assertEqual((mg.bring(self.db, self.ctx, run), here(), sum(self.lots(self.kept).values()), self.lots(self.gone)), ({"units": 2}, [0], 19, {}))
        self.assertAlmostEqual(self.cost(self.kept) * 19, value, delta=Decimal("0.0001"))
        self.assertEqual((mg.undo(self.db, self.ctx, run), sum(self.lots(self.gone).values()), sum(self.lots(self.kept).values())), ({"units": 9, "stayed": 0}, 9, 10))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_a_return_and_then_the_way_back(self):
        old = self.sell(self.gone, 2)
        run = self.merge()["merge"]
        Sales(self.db).return_items(self.ctx, old["id"], {old["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        mg.undo(self.db, self.ctx, run)                                                  # not brought: it is on its own card already
        self.assertEqual((sum(self.lots(self.gone).values()), sum(self.lots(self.kept).values())), (9, 10))

    def another_first(self, act, run):
        """The same merge is taken back by a press that comes between his own press and the lock of the database."""
        real, came = self.db.transaction, []

        def transaction():
            if not came:
                came.append(run)
                mg.undo(self.db, self.ctx, run)
            return real()
        with mock.patch.object(self.db, "transaction", transaction), self.assertRaises(NotFound) as e:
            act(self.db, self.ctx, run)
        self.assertEqual(e.exception.code, "merge_gone")

    def test_of_two_presses_that_come_together_one_moves_the_units(self):
        """Ten and nine went back as one and eighteen."""
        before = {i: self.lots(i) for i in (self.kept, self.gone)}
        self.another_first(mg.undo, self.merge()["merge"])
        self.assertEqual({i: self.lots(i) for i in (self.kept, self.gone)}, before)
        old = self.sell(self.gone, 2)
        run = self.merge()["merge"]
        Sales(self.db).return_items(self.ctx, old["id"], {old["lines"][0]["id"]: 2}, refund_method="cash", reason="مرتجع")
        self.another_first(mg.bring, run)                                                # nor are boxes brought to a card that is no longer theirs
        self.assertEqual({i: self.lots(i) for i in (self.kept, self.gone)}, before)
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_the_card_that_went_is_left_alone(self):
        self.merge()
        with self.assertRaises(Conflict) as e, self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=-1, batch_id=self.b1, movement_type="purchase_reversal", unit_cost=Decimal(18))
        self.assertEqual(e.exception.code, "insufficient_stock")                         # its units are on the other card
        with self.assertRaises(Conflict) as e:
            cat.update_item(self.db, self.ctx, self.gone, {"status": "active"})
        self.assertEqual(e.exception.code, "merged_item")
        cat.update_item(self.db, self.ctx, self.kept, {"status": "inactive"})
        self.assertEqual(cat.update_item(self.db, self.ctx, self.kept, {"status": "active"})["status"], "active")      # any other card sleeps and wakes as before


class TestAPackCorrectedAfterIt(Two):
    """Units are counted in the pack of their day. After the pack of either card is corrected the merge waits, in words, for the pack it was
    made in: nine strips of a box of two came back as nine of a box of six (25/12/2026)."""

    def boxes(self):
        return sum(Fraction(sum(self.lots(i).values()), self.db.one("SELECT pack_size p FROM items WHERE id=?", (i,))["p"]) for i in (self.kept, self.gone))

    def pack(self, item, n):
        repack.correct_pack(self.db, self.ctx, item, n, "العلبة طلعت غير كده")

    def waits(self, press, run, *words):
        boxes, before = self.boxes(), self.everything()
        with self.assertRaises(Conflict) as e:
            press(self.db, self.ctx, run)
        self.assertEqual((e.exception.code, self.boxes(), self.everything()), ("merge_refused", boxes, before))
        for w in words:
            self.assertIn(w, e.exception.message)

    def test_the_way_back_waits_for_the_pack_it_was_made_in(self):
        before = self.everything()
        run = self.merge()["merge"]
        self.pack(self.kept, 6)
        self.waits(mg.undo, run, "Zanmerge", "من 2 لـ 6", "رجّعها 2 من «صحّح العبوة»")
        self.pack(self.kept, 2)
        self.assertEqual((mg.undo(self.db, self.ctx, run), {i: self.lots(i) for i in before[1]}), ({"units": 9, "stayed": 0}, {i: lots for i, (lots, _) in before[1].items()}))
        self.assertAlmostEqual(self.cost(self.kept), 15, delta=Decimal("0.00001"))                                    # two corrections: the sixth figure
        self.assertEqual((self.cost(self.gone), inv.verify_balances(self.db, self.ctx.org_id)), (18, []))

    def test_the_other_card_too(self):
        run = self.merge()["merge"]
        self.pack(self.gone, 3)
        self.waits(mg.undo, run, "زانميرج", "من 2 لـ 3")

    def test_a_pack_corrected_and_back_brought_no_box(self):
        run = self.merge()["merge"]
        self.pack(self.kept, 6)
        self.sell(self.kept, 39)                                                                                      # of 48 that were 16: nine are left, and nine are three
        self.pack(self.kept, 2)
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 6, "stayed": 3})

    def test_boxes_given_back_wait_for_it_too(self):
        old = self.sell(self.gone, 4)
        run = self.merge()["merge"]
        self.pack(self.kept, 6)
        Sales(self.db).return_items(self.ctx, old["id"], {old["lines"][0]["id"]: 4}, refund_method="cash", reason="رجع علبتين")
        boxes = self.boxes()
        self.waits(mg.bring, run, "من 2 لـ 6")
        self.pack(self.kept, 2)
        self.assertEqual((mg.bring(self.db, self.ctx, run), self.lots(self.gone), self.boxes()), ({"units": 4}, {}, boxes))
        self.pack(self.kept, 6)                                                                                       # and corrected again: the same boxes
        self.assertEqual(self.boxes(), boxes)


class TestACardWithNoCost(Two):
    """What a merge brought is no cost of the card it was taken back from."""
    open_now = per_box.Case.open_now

    def one_life(self):
        kept, gone = self.item(new_id()[-6:], name_en="Quolivex 500mg 24 tab", public_price=4000), self.item(new_id()[-6:], name_ar="كوليفكس 500 مجم 24 قرص", public_price=4000)
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, kept, "B1", FAR.isoformat(), "day")
            inv.post_movement(self.db, self.ctx, item_id=kept, qty_delta=4, batch_id=lot, movement_type="opening")
        self.stock(gone, "B1", FAR, 6, "18")
        for _ in range(2):                                                                                            # and again: the first merge stays in the ledger
            run = self.merge(kept, gone)["merge"]
            self.assertEqual(self.cost(kept), 18)
            mg.undo(self.db, self.ctx, run)
            self.assertIsNone(self.db.one("SELECT avg_cost FROM item_costs WHERE item_id=?", (kept,)))
            self.assertEqual((self.cost(gone), sum(self.lots(kept).values()), sum(self.lots(gone).values())), (18, 4, 6))
        self.stock(kept, "B2", FARTHER, 4, "20")                                                                      # its first cost is its own
        self.assertEqual(self.cost(kept), 20)

    def test_the_average(self):
        self.one_life()

    def test_the_cost_of_each_box_kept_and_not_read_yet(self):
        layers.choose(self.db, self.ctx, True)
        self.assertEqual(layers.state(self.db, self.ctx.org_id), "kept")
        self.one_life()

    def test_the_cost_of_each_box(self):
        self.open_now()
        self.one_life()


class TestEachBoxAtItsOwnCost(Two):
    """While the cost of each box is kept (ADR-032), every arrival of a lot goes to the other card as it was, and comes back so."""
    open_now, sound, rows = per_box.Case.open_now, per_box.Case.sound, per_box.Case.rows

    def setUp(self):
        super().setUp()
        self.stock(self.gone, "B1", FAR, 4, "12")                                        # the same lot, bought again cheaper: 6 at 18, 4 at 12

    def left(self, item):
        return [(r["no"], r["qty_left"], int(Decimal(r["unit_cost"])), r["basis"]) for r in self.db.all(
            "SELECT b.batch_no no, l.* FROM cost_layers l JOIN batches b ON b.id=l.batch_key WHERE l.item_id=? AND l.qty_left>0 ORDER BY b.batch_no, l.id", (item,))]

    def worth(self):
        return sum(n * c for i in (self.kept, self.gone) for _, n, c, _ in self.left(i))

    def test_the_arrivals_move_as_they_are_and_come_back_as_they_were(self):
        self.open_now()
        self.sell(self.gone, 2)
        before, worth = {i: self.left(i) for i in (self.kept, self.gone)}, self.worth()
        self.assertEqual(before, {self.kept: [("B1", 10, 15, "invoice")], self.gone: [("B1", 4, 18, "invoice"), ("B1", 4, 12, "invoice"), ("B9", 3, 18, "invoice")]})
        run = self.merge()["merge"]
        self.assertEqual(self.left(self.kept), [("B1", 10, 15, "invoice"), ("B1", 4, 18, "invoice"), ("B1", 4, 12, "invoice"), ("B9", 3, 18, "invoice")])
        self.assertEqual((self.left(self.gone), self.worth()), ([], worth))
        self.assertEqual(self.cost(self.kept), (Decimal(worth) / 21).quantize(Decimal("0.000001")))                  # the card's cost is what its boxes cost
        self.sound()
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 11, "stayed": 0})
        self.assertEqual({i: self.left(i) for i in (self.kept, self.gone)}, before)                                   # not the older boxes of the card that stayed
        self.assertEqual(self.cost(self.kept), 15)
        self.sound()

    def test_what_was_bought_since_stays_at_its_own_cost(self):
        self.open_now()
        run = self.merge()["merge"]
        self.sell(self.kept, 13)                                                                                     # ten of its own, and three that came at 18
        self.stock(self.kept, "B1", FAR, 5, "20")
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 10, "stayed": 3})
        self.assertEqual(self.left(self.kept), [("B1", 5, 20, "invoice")])
        self.assertEqual(self.left(self.gone), [("B1", 3, 18, "invoice"), ("B1", 4, 12, "invoice"), ("B9", 3, 18, "invoice")])
        self.sound()

    def test_what_was_sold_since_went_at_its_own_cost(self):
        self.open_now()
        run = self.merge()["merge"]
        sold = self.sell(self.kept, 13)                                                                              # ten of its own at 15, and three that came, at 18
        self.assertEqual([(r["qty_base"], int(Decimal(r["unit_cost"]))) for r in self.db.all("SELECT a.* FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id"
                                                                                            " WHERE l.sale_id=? ORDER BY a.rowid", (sold["id"],))], [(10, 15), (3, 18)])
        self.assertEqual(mg.undo(self.db, self.ctx, run), {"units": 10, "stayed": 3})
        self.assertEqual((self.left(self.kept), self.left(self.gone)), ([], [("B1", 3, 18, "invoice"), ("B1", 4, 12, "invoice"), ("B9", 3, 18, "invoice")]))
        self.sound()

    def test_kept_and_not_read_yet(self):
        layers.choose(self.db, self.ctx, True)
        value = self.cost(self.kept) * 10 + self.cost(self.gone) * 13
        self.assertEqual(layers.state(self.db, self.ctx.org_id), "kept")
        run = self.merge()["merge"]
        self.assertAlmostEqual(self.cost(self.kept) * 23, value, delta=Decimal("0.0001"))                             # the average is still the truth
        self.assertEqual(self.left(self.kept), [("B1", 10, 15, "invoice"), ("B1", 6, 18, "invoice"), ("B1", 4, 12, "invoice"), ("B9", 3, 18, "invoice")])
        self.sound()
        mg.undo(self.db, self.ctx, run)
        self.assertEqual(self.left(self.kept), [("B1", 10, 15, "invoice")])
        self.sound()

    def test_off_writes_nothing_and_a_switch_pressed_later_reads_the_ledger(self):
        average = int(self.cost(self.gone) * 13 / 13 * 1000)
        run = self.merge()["merge"]
        self.assertEqual(self.db.one("SELECT count(*) n FROM cost_layers")["n"], 0)
        self.assertEqual({r["ref_line_id"] for r in self.db.all("SELECT ref_line_id FROM stock_movements WHERE ref_id=?", (run,))}, {None})
        self.open_now()
        came = [(no, n, basis) for no, n, _, basis in self.left(self.kept)]
        self.assertEqual(came, [("B1", 10, "invoice"), ("B1", 10, "estimate"), ("B9", 3, "estimate")])                # moved at the average of that day: said to be an estimate
        self.assertEqual({int(Decimal(r["unit_cost"]) * 1000) for r in self.db.all("SELECT unit_cost FROM cost_layers WHERE item_id=? AND basis='estimate'", (self.kept,))}, {average})
        self.sound()
        mg.undo(self.db, self.ctx, run)
        self.assertEqual(self.left(self.kept), [("B1", 10, 15, "invoice")])
        self.sound()


class TestWhatStopsIt(Two):
    def refused(self, words, kept=None, gone=None):
        why = self.why(kept, gone)
        self.assertEqual(len(why), 1, why)
        self.assertIn(words, why[0])
        before = self.everything()
        with self.assertRaises(Conflict) as e:
            self.merge(kept, gone)
        self.assertEqual((e.exception.code, self.everything()), ("merge_refused", before))

    def test_two_cards_that_say_two_things(self):
        for words, data in (("التركيز مختلف", {"name_en": "Zanmerge 250mg 24 tab"}), ("الشكل مختلف", {"name_en": "Zanmerge 500mg syrup"}), ("العلبة هنا 2 شريط وهناك 3 شريط", {"name_en": "Zanmerge 500mg", "pack_size": 3}),
                            ("علامة سوء الاستخدام", {"name_en": "Zanmerge 500mg 10 tab", "misuse_risk": True}), ("علامة الروشتة", {"name_en": "Zanmerge 500mg 12 tab", "rx_required": True}),
                            ("الخدمة مابتتدمجش", {"name_en": "Zanmerge 500mg 14 tab", "is_service": True})):
            self.refused(words, gone=self.item(new_id()[-6:], public_price=4000, **data))
        self.refused("صنف تاني", gone=self.kept)
        a, b = (self.item(c, name_en=f"Zanmaker {c} tab", manufacturer=m) for c, m in (("801", "ZanCo"), ("802", "OtherCo")))
        self.refused("الشركة مختلفة", a, b)
        cream, ointment = (self.item(c, name_en=f"Zanskin {f} 15 gm") for c, f in (("803", "cream"), ("804", "ointment")))
        self.refused("الشكل مختلف", cream, ointment)                                          # two boxes of one brand on one shelf
        self.refused("الحجم مختلف", cream, self.item("805", name_ar="زانسكين كريم 30 جم"))       # and so are its two tubes, each one box
        one, other = (self.item(c, name_en=f"{n} 5mg 30 tab", active_ingredient=a) for c, n, a in (("811", "Zanlow", "Zanlodipine"), ("812", "Zanhair", "Zanasteride")))
        self.refused("المادة الفعالة مختلفة", one, other)
        slow, six, twelve = (self.item(c, name_en=n) for c, n in (("806", "Zanmerge SR 500mg 24 tab"), ("807", "Zanvit B6 24 tab"), ("808", "Zanvit B12 24 tab")))
        self.refused("نوعه مختلف", gone=slow)
        self.refused("الرقم في الاسم مختلف", six, twelve)
        both = self.item("809", name_en="Zanmerge SR 500mg 24 tab x", name_ar="زانميرج 500 مجم 24 قرص", public_price=4000)          # one card that says it two ways: he looks at the box
        self.assertEqual([mg.look(self.db, self.ctx, both, g)["why_not"] for g in (slow, self.gone)], [[], []])
        self.assertIn("مكتوب بطريقتين (sr والعادي): بص على العلبتين", mg.look(self.db, self.ctx, both, self.gone)["mind"])

    def test_what_he_looks_at_before_he_presses(self):
        mind = lambda g: mg.look(self.db, self.ctx, self.kept, g)["mind"]      # noqa: E731
        self.assertEqual(mind(self.gone), [])
        self.assertEqual(mind(self.item("901", name_en="Zanmerge 500mg 20 tab", public_price=4000)), ["العدد في الاسم مختلف (20 و24): بص على العلبتين"])
        self.assertEqual(mind(self.item("902", name_en="Zanmerge 500mg 24 tab x", name_ar="زانميرج 250 مجم 24 قرص", public_price=4000)), ["مكتوب بطريقتين (250mg و500mg): بص على العلبتين"])
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4500})
        with self.db.transaction():
            bought = new_id()
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, status, source_type, approved_at) VALUES (?,?,?,?,'78','approved','manual','2026-12-01T10:00:00.000Z')", (bought, self.ctx.org_id, self.ctx.branch_id, self.sup))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty, bonus_qty, match_status) VALUES (?,?,?,1,'x',?,1,0,'confirmed')", (new_id(), bought, self.ctx.org_id, self.gone))
        self.assertEqual([m.split(":")[0] for m in mind(self.gone)], ["السعر مختلف", "آخر شراء كان على الصنف التاني"])

    def test_the_card_offers_the_one_that_looks_like_it(self):
        self.item("911", name_en="Zanmerge 250mg 24 tab"), self.item("912", name_en="Zanother 500mg 24 tab")
        self.assertEqual([x["code"] for x in mg.likely(self.db, self.ctx, self.kept)["likely"]], ["702"])        # the other writing, the same box
        self.assertEqual([x["code"] for x in mg.likely(self.db, self.ctx, self.gone)["likely"]], ["701"])
        self.merge()
        self.assertEqual(mg.likely(self.db, self.ctx, self.kept)["likely"], [])

    def test_the_check_of_the_data_takes_him_to_the_merge(self):
        from app.reports.item_health import item_health
        a, b = self.item("705", name_ar="زاندوبل 5 مجم 20 قرص", public_price=4000), self.item("706", name_ar="زاندوبل 5ملجرام 20قرص", public_price=4000)
        rows = lambda: {r["item_id"]: (r["merge"], r["text"]) for r in item_health(self.db, self.ctx, key="duplicate_name")["rows"]}      # noqa: E731
        said = "الاسم ده متسجل 2 مرات (705، 706) — ادمجهم أو فرّق الاسم"
        self.assertEqual(rows(), {a: (True, said), b: (True, said)})
        mg.set_on(self.db, self.ctx, {"on": False})
        self.assertEqual(rows(), {a: (False, said), b: (False, said)})                     # the same words: a row he left stays left
        mg.set_on(self.db, self.ctx, {"on": True})
        self.merge(a, b)
        self.assertEqual(rows(), {})

    def test_what_is_not_finished(self):
        with self.db.transaction():
            draft = new_id()
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, status, source_type) VALUES (?,?,?,?,'77','draft','manual')", (draft, self.ctx.org_id, self.ctx.branch_id, self.sup))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty, bonus_qty, match_status) VALUES (?,?,?,1,'x',?,1,0,'confirmed')", (new_id(), draft, self.ctx.org_id, self.gone))
        self.refused("فاتورة شراء لسه مفتوحة رقم 77")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET status='cancelled' WHERE id=?", (draft,))
        count = Counting(self.db).create(self.ctx, title="جرد", scope="full")
        self.refused("جرد مفتوح")
        Counting(self.db).cancel(self.ctx, count)
        self.assertEqual(self.why(), [])

    def test_stock_that_cannot_move_as_it_is(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.b9,))
        self.refused("مخزن المستشفى")
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='pharmacy' WHERE id=?", (self.b9,))
        self.stock(self.gone, None, None, 4, "18")                                         # units of no lot: they have no price of their own
        self.assertEqual(self.why(), [])
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4500})
        self.refused("من غير تشغيلة بسعر 45.00 والتاني بسعر 40.00")
        cat.update_item(self.db, self.ctx, self.gone, {"public_price": 4000})
        run = self.merge()["merge"]
        self.assertEqual(sum(self.lots(self.kept).values()), 23)
        mg.undo(self.db, self.ctx, run)
        self.assertEqual(sum(self.lots(self.gone).values()), 13)

    def test_a_lot_with_no_number_keeps_its_own_price(self):
        """A purchase makes such a lot when its price is another than the card's. On the other card its units would have been sold at that card's price."""
        lot = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO batches (id, org_id, item_id, batch_no, public_price, price_variant) VALUES (?,?,?,'',4500,1)", (lot, self.ctx.org_id, self.gone))
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=2, batch_id=lot, movement_type="purchase", unit_cost=Decimal(18))
        self.refused("من غير تشغيلة بسعر 45.00 والتاني بسعر 40.00")
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=4000 WHERE id=?", (lot,))
        self.assertEqual(self.why(), [])
        with self.db.transaction():                                                        # sold out before the merge, and two of them given back after it
            self.db.execute("UPDATE batches SET public_price=4500 WHERE id=?", (lot,))
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=-2, batch_id=lot, movement_type="sale", unit_cost=Decimal(18))
        run = self.merge()["merge"]
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=2, batch_id=lot, movement_type="sale_return", unit_cost=Decimal(18))
        self.not_brought(run, "بسعر 45.00 والتاني بسعر 40.00")
        self.assertEqual(mg.undo(self.db, self.ctx, run)["stayed"], 0)                     # and taking the merge back is always there

    def not_brought(self, run, words):
        before = {i: self.lots(i) for i in (self.kept, self.gone)}
        with self.assertRaises(Conflict) as e:
            mg.bring(self.db, self.ctx, run)
        self.assertIn(words, str(e.exception))
        self.assertEqual((e.exception.code, {i: self.lots(i) for i in before}), ("merge_refused", before))

    def test_boxes_given_back_after_it_are_asked_what_the_merge_asks(self):
        """Units of no lot, sold at the old price while the card that stayed has a new one; and the hospital's, which became the pharmacy's to sell."""
        run = self.merge()["merge"]
        self.stock(self.gone, None, None, 2, "18")
        cat.update_item(self.db, self.ctx, self.kept, {"public_price": 4500})
        self.not_brought(run, "بسعر 40.00 والتاني بسعر 45.00")
        cat.update_item(self.db, self.ctx, self.kept, {"public_price": 4000})
        lot = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO batches (id, org_id, item_id, batch_no, expiry_date, expiry_precision, owner) VALUES (?,?,?,'H1',?,'day','hospital')", (lot, self.ctx.org_id, self.gone, FAR.isoformat()))
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=2, batch_id=lot, movement_type="sale_return", unit_cost=Decimal(18))
        self.not_brought(run, "مخزن المستشفى")
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.gone, qty_delta=-2, batch_id=lot, movement_type="sale", unit_cost=Decimal(18))
        count = Counting(self.db).create(self.ctx, title="جرد", scope="items", item_ids=[self.kept])
        self.not_brought(run, "جرد مفتوح")
        with self.assertRaises(Conflict) as e:
            mg.undo(self.db, self.ctx, run)
        self.assertIn("جرد مفتوح", str(e.exception))
        Counting(self.db).cancel(self.ctx, count["id"] if isinstance(count, dict) else count)
        cat.update_item(self.db, self.ctx, self.kept, {"status": "inactive"})
        self.not_brought(run, "موقوف")
        cat.update_item(self.db, self.ctx, self.kept, {"status": "active"})
        self.assertEqual(mg.bring(self.db, self.ctx, run), {"units": 2})

    def notice(self, lot):
        """An official notice of one lot; the match of each card's lot with that number."""
        Recalls(self.db).add_notice(self.ctx, title="سحب تشغيلة", items=[{"product_name": "Zanmerge 500mg", "batch_numbers": [lot]}])
        return lambda item: self.db.one("SELECT m.id, m.status FROM recall_matches m JOIN batches b ON b.id=m.batch_id WHERE m.item_id=? AND b.batch_no=?", (item, lot))

    def test_a_lot_under_a_recall_stays_where_it_is(self):
        match, recalls = self.notice("B9"), Recalls(self.db)
        for status in ("pending", "confirmed", "handled"):                                 # handled, and boxes are on the shelf: the till stops them, and on the other card it would not
            if status != "pending":
                recalls.decide(self.ctx, match(self.gone)["id"], status, "تجربة")
            self.refused("تشغيلة مسحوبة")
        recalls.decide(self.ctx, match(self.gone)["id"], "not_ours", "شركة تانية")
        run = self.merge()["merge"]
        self.assertEqual(match(self.kept)["status"], "pending")                            # a new lot on this card: it is asked again
        recalls.decide(self.ctx, match(self.kept)["id"], "confirmed", "تجربة")
        with self.assertRaises(Conflict) as e:
            mg.undo(self.db, self.ctx, run)                                                # on its old card nothing would stop the sale of it
        self.assertIn("تشغيلة مسحوبة", e.exception.message)
        self.assertEqual(sum(self.lots(self.gone).values()), 0)
        recalls.decide(self.ctx, match(self.kept)["id"], "not_ours", "شركة تانية")
        self.assertEqual(mg.undo(self.db, self.ctx, run)["units"], 9)

    def test_boxes_set_aside_for_their_supplier_stay_where_they_are(self):
        aside = lambda item, lot: self.db.execute(      # noqa: E731
            "INSERT INTO expired_register (id, org_id, branch_id, item_id, batch_id, qty_base, expiry_date, box_batch, source, set_aside_by) VALUES (?,?,?,?,?,1,?,'B9','typed',?)",
            (new_id(), self.ctx.org_id, self.ctx.branch_id, item, lot, FARTHER.isoformat(), self.ctx.user_id))
        back = lambda: self.db.execute("UPDATE expired_register SET undone_at='2026-12-24T10:00:00.000Z', undone_by=?", (self.ctx.user_id,))      # noqa: E731
        with self.db.transaction():
            aside(self.gone, self.b9)
        self.refused("مركونة للمورد")
        with self.db.transaction():
            back()
        run = self.merge()["merge"]
        with self.db.transaction():
            aside(self.kept, self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='B9'", (self.kept,))["id"])
        with self.assertRaises(Conflict) as e:
            mg.undo(self.db, self.ctx, run)
        self.assertIn("مركونة للمورد", e.exception.message)
        with self.db.transaction():
            back()
        self.assertEqual(mg.undo(self.db, self.ctx, run)["units"], 9)

    def test_one_merge_at_a_time_through_a_card(self):
        third = self.item("703", name_en="Zanmerge 500mg tab", public_price=4000)
        self.merge()
        self.assertIn("مدموج فيه صنف قبل كده", self.why(third, self.kept)[0])
        self.assertIn("موقوف أو اتدمج قبل كده", self.why(third, self.gone)[0])
        self.merge(self.kept, third)                                                       # two cards into one: that is all right
        self.assertEqual(self.found("703"), [self.kept])

    def test_off_and_who_may_and_a_shelf_that_changed(self):
        with self.assertRaises(Conflict) as e:
            mg.merge(self.db, self.ctx, self.kept, self.gone, 8)                             # the screen said another number
        self.assertEqual(e.exception.code, "merge_changed")
        for gone in ("items.price", "items.write", "inventory.adjust"):                       # named here, not read from RIGHTS: each of the three is needed
            weak = replace(self.ctx, permissions=self.ctx.permissions - {gone})
            for do in (lambda: mg.likely(self.db, weak, self.kept), lambda: mg.look(self.db, weak, self.kept, self.gone), lambda: mg.merge(self.db, weak, self.kept, self.gone, 9), lambda: mg.undo(self.db, weak, "x"), lambda: mg.bring(self.db, weak, "x")):
                with self.assertRaises(Forbidden):
                    do()
        other = self.second_tenant()[1]
        mg.set_on(self.db, other, {"on": True})
        run = self.merge()["merge"]
        for do in (lambda: mg.look(self.db, other, self.kept, self.gone), lambda: mg.undo(self.db, other, run), lambda: mg.bring(self.db, other, run), lambda: mg.look(self.db, self.ctx, self.kept, None)):
            with self.assertRaises(NotFound):
                do()
        mg.undo(self.db, self.ctx, run)
        mg.set_on(self.db, self.ctx, {"on": False})
        before = self.everything()
        for do in (lambda: mg.look(self.db, self.ctx, self.kept, self.gone), lambda: mg.merge(self.db, self.ctx, self.kept, self.gone, 9)):
            with self.assertRaises(Conflict) as e:
                do()
            self.assertEqual(e.exception.code, "merge_off")
        self.assertEqual((self.everything(), card(self.db, self.ctx, self.kept)["may_merge"]), (before, False))
        for bad in (None, {}, {"on": 1}, {"on": "true"}):
            with self.assertRaises(ValidationFailed):
                mg.set_on(self.db, self.ctx, bad)

    def test_a_hidden_card(self):
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.gone,))
        with self.assertRaises(NotFound):
            mg.look(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"}), self.kept, self.gone)

    def test_a_hidden_card_is_not_named_beside_the_other(self):
        """He hides one of the two after the merge: who may not see it reads neither its name nor its code on the card of the other."""
        self.merge()
        other = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        for hidden, opened, where in ((self.kept, self.gone, "merged_into"), (self.gone, self.kept, "merged_here")):
            self.assertTrue(mg.of_card(self.db, other, opened)[where])
            with self.db.transaction():
                self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (hidden,))
            self.assertFalse(mg.of_card(self.db, other, opened)[where], where)
            self.assertTrue(mg.of_card(self.db, self.ctx, opened)[where], where)                                     # he himself reads it
            with self.db.transaction():
                self.db.execute("UPDATE items SET hidden=0 WHERE id=?", (hidden,))


SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, kept, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}, errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.evaluate(async () => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const words = async (l) => (await l.innerText()).replace(/\s+/g, ' ').trim();
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/items/' + kept); await p.reload();
  await p.locator('#altBox').waitFor({ state: 'attached' });
  out.off = await p.locator('#mgQ').count();
  await p.goto(base + '/#/users');
  await p.locator('#mgOn').check();
  if (shot) await p.locator('section.panel:has(#mgOn)').screenshot({ path: shot + '-setting.png' });
  await Promise.all([p.waitForResponse((r) => r.url().endsWith('/item-merge') && r.request().method() === 'PUT'), p.locator('#mgSave').click()]);
  await p.goto(base + '/#/items/' + kept); await p.reload();
  out.likely = await words(p.locator('#mgList [data-other]').first());
  await p.locator('#mgQ').fill('يااا');
  await p.locator('#mgList .muted').waitFor();
  await p.locator('#mgQ').fill('702');
  await p.locator('#mgList [data-other]').first().click();
  await p.locator('#mgGo').waitFor();
  out.look = await words(p.locator('#mgLook'));
  if (shot) await p.locator('#mergeBox').screenshot({ path: shot + '-look.png' });
  await p.locator('#mgGo').click();
  await p.locator('[data-unmerge]').waitFor();
  out.here = await words(p.locator('#mergeBox .row').first());
  out.stock = await words(p.locator('.totals > div').first());
  await p.setViewportSize({ width: 390, height: 844 });
  out.over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (shot) await p.locator('#mergeBox').screenshot({ path: shot + '-390.png' });
  await p.locator('[data-unmerge]').click();
  await p.locator('[data-unmerge]').waitFor({ state: 'detached' });
  out.back = await words(p.locator('.totals > div').first());
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheScreen(Two):
    def test_look_press_and_back(self):
        import os
        mg.set_on(self.db, self.ctx, {"on": False})
        before = self.everything()
        out = run_node(self, SCREEN, "owner", OWNER_PW, self.kept, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual((out["errors"], out["off"]), ([], 0))
        self.assertIn("702", out["likely"])
        self.assertIn("الكود 701 702", out["look"])
        self.assertIn("كود 702", out["here"])
        self.assertEqual((out["stock"].split(" لا يوجد")[0], out["back"].split(" لا يوجد")[0]), ("الرصيد 9 علبة + 1 شريط", "الرصيد 5 علبة"))
        self.assertLessEqual(out["over"], 0)
        self.assertEqual(self.everything(), before)

    def test_the_routes(self):
        for method, url in (("get", f"/api/items/{self.kept}/merge"), ("post", f"/api/items/{self.kept}/merge"), ("post", "/api/item-merges/x/undo"), ("get", "/api/settings/item-merge")):
            self.assertEqual(getattr(self.c, method)(url, headers=H).status_code, 401)
        self.http_login()
        seen = self.c.get(f"/api/items/{self.kept}/merge?with={self.gone}", headers=H).json()
        self.assertEqual((seen["units"], seen["why_not"], seen["barcodes"]), (9, [], 1))
        for body, code in (({"gone": self.gone, "units": 1}, 409), ({"gone": "x", "units": 9}, 404), ({"gone": {"a": 1}}, 404), ([], 422), ({"gone": self.gone, "units": 9}, 200)):
            self.assertEqual(self.c.post(f"/api/items/{self.kept}/merge", json=body, headers=H).status_code, code, body)
        for way in ("undo", "bring"):
            self.assertEqual(self.c.post(f"/api/item-merges/x/{way}", json={}, headers=H).status_code, 404)
        people.add_user(self.db, self.ctx, username="asst", full_name="كريم سامي", password="Assist-Pass-2026", role_code="assistant")
        self.http_login("asst", "Assist-Pass-2026")
        for body in ([], "x", {"gone": self.gone, "units": 9}):                      # who may not is told so before a word of what he sent is read
            self.assertEqual(self.c.post(f"/api/items/{self.kept}/merge", json=body, headers=H).status_code, 403, body)


if __name__ == "__main__":
    unittest.main()
