"""Choosing the expiry at the sale (owner 23/12/2026): three boxes on the shelf, 2027, 2028 and 2029, and he sells the 2028 one.

A line may be tied to one lot. A tied line never takes from another lot in silence; it takes its units before the automatic
ones of the same item, in the preview and in the posting alike; its price is the chosen lot's; an expired, recalled or
hospital lot can never be chosen; more than the lot has goes on a second line only when he says so; the square code on the box
ties the line by itself; and passing over the nearest expiry is written in the item's movement and in the audit. The right is
the owner's alone until he opens it for a person. Synthetic data only."""
import json
import threading
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import card, service as cat
from app.core import accounts, people
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.db import Database
from app.inventory import service as inv
from app.sales.service import Sales
from tests.helpers import OWNER_PW
from tests.test_sales import SalesCase

TODAY = local_today()


class LotCase(SalesCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Three Lots 20 tab", "pack_size": 2, "public_price": 10000})
        self.days = {n: date(TODAY.year + n, 6, 30).isoformat() for n in (1, 2, 3)}
        self.lot = {}
        with self.db.transaction():
            for n, price in ((1, 10000), (2, 11000), (3, 12000)):
                self.lot[n] = inv.get_or_create_batch(self.db, self.ctx, self.item, f"L{n}", self.days[n])
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, self.lot[n]))
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=2, batch_id=self.lot[n],
                                  movement_type="purchase", unit_cost=Decimal("20"))
        self.asst = people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password="Assist-Pass-2026", role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")

    def sale(self, *adds, ctx=None):
        """An open invoice with these additions of the item: (packs, lot or None)."""
        ctx = ctx or self.ctx
        sid = self.s.create(ctx)
        for packs, lot in adds:
            d = self.s.add_line(ctx, sid, self.item, packs=packs, lot=self.lot[lot] if lot else None)
        return sid, d

    def takes(self, d):
        """[(the lot, base units)] of each line, in the order they were written."""
        back = {v: k for k, v in self.lot.items()}
        return [[(back[a["batch_id"]], a["qty"]) for a in l["allocations"]] for l in sorted(d["lines"], key=lambda l: l["line_no"])]

    def finish(self, sid, ctx=None):
        ctx = ctx or self.ctx
        d = self.s.get(ctx, sid)
        f = self.s.safety_check(ctx, sid)
        return self.s.complete(ctx, sid, paid_cash=d["cash_total"], safety_decisions={i: "تمت المراجعة" for i in range(len(f))})

    def left(self):
        return {n: inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.item, b) for n, b in self.lot.items()}

    def refused(self, code, fn, *a, **k):
        with self.assertRaises((Conflict, ValidationFailed, Forbidden)) as e:
            fn(*a, **k)
        self.assertEqual(e.exception.code, code, str(e.exception))
        return e.exception


class TestTheChosenLot(LotCase):
    def test_the_middle_box_of_three_at_its_own_price(self):
        sid, d = self.sale((1, None))
        self.assertEqual((self.takes(d), d["total"]), ([[(1, 2)]], 10000))
        lid = d["lines"][0]["id"]
        lots = self.s.lots(self.ctx, sid, lid)["lots"]
        self.assertEqual([(l["expiry_date"], l["qty"], l["price"], l["nearest"], l["chosen"]) for l in lots],
                         [(self.days[1], 2, 10000, True, False), (self.days[2], 2, 11000, False, False), (self.days[3], 2, 12000, False, False)])
        d = self.s.update_line(self.ctx, sid, lid, lot=self.lot[2])
        self.assertEqual((self.takes(d), d["total"]), ([[(2, 2)]], 11000))
        done = self.finish(sid)
        self.assertEqual((done["total"], self.left()), (11000, {1: 2, 2: 0, 3: 2}))
        # the item's movement and the audit both say that a nearer expiry was passed over, and who chose
        days = (TODAY.isoformat(), TODAY.isoformat())
        said = [r["statement"] for r in card.movements(self.db, self.ctx, self.item, *days)["rows"] if r["movement_type"] == "sale"]
        self.assertEqual(said, [f"بيع من صلاحية 06/{TODAY.year + 2} باختيار {self.owner_name()}، وكان الأقرب 06/{TODAY.year + 1}"])
        row = self.db.one("SELECT after_json FROM audit_log WHERE action='sale.lot_chosen' AND entity_id=?", (sid,))
        after = json.loads(row["after_json"])
        self.assertEqual((after["batch_id"], after["nearest_batch_id"], after["qty"], after["chosen_by"]),
                         (self.lot[2], self.lot[1], 2, self.ctx.user_id))

    def owner_name(self):
        return self.db.one("SELECT full_name FROM users WHERE id=?", (self.ctx.user_id,))["full_name"]

    def test_the_nearest_is_not_passed_over_when_it_is_chosen_or_sold_too(self):
        self.finish(self.sale((1, 1))[0])
        self.finish(self.sale((1, None), (1, 3))[0])            # the automatic line takes the nearest of the two left
        self.assertEqual(self.left(), {1: 0, 2: 0, 3: 0})
        self.assertIsNone(self.db.one("SELECT 1 FROM audit_log WHERE action='sale.lot_chosen'"))

    def test_two_chosen_boxes_the_later_one_first_leave_nothing_nearer(self):
        self.finish(self.sale((1, 2), (1, 1))[0])                 # the nearest is on the next line, chosen too (Codex on 976)
        self.assertEqual(self.left(), {1: 0, 2: 0, 3: 2})
        self.assertIsNone(self.db.one("SELECT 1 FROM audit_log WHERE action='sale.lot_chosen'"))

    def test_a_strip_of_the_nearest_that_stays_is_still_said(self):
        sid, _ = self.sale((1, 2))
        self.s.add_line(self.ctx, sid, self.item, units=1, lot=self.lot[1])
        self.finish(sid)
        self.assertEqual(self.left(), {1: 1, 2: 0, 3: 2})
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='sale.lot_chosen' AND entity_id=?", (sid,))["n"], 1)

    def test_a_tied_line_and_an_automatic_one_of_the_same_item(self):
        # the automatic line was written first and would take 2027 and 2028: the tied one takes its box first
        sid, d = self.sale((2, None), (1, 2))
        self.assertEqual(self.takes(d), [[(1, 2), (3, 2)], [(2, 2)]])
        total = d["total"]
        self.assertEqual(total, 10000 + 12000 + 11000)
        self.finish(sid)                                          # the posting agrees with the preview, or it is refused
        sold = self.db.all("SELECT l.line_no, a.batch_id, a.qty_base, a.pack_price FROM sale_allocations a JOIN sale_lines l"
                           " ON l.id=a.sale_line_id WHERE l.sale_id=? ORDER BY l.line_no, a.rowid", (sid,))
        self.assertEqual([tuple(r) for r in sold], [(1, self.lot[1], 2, 10000), (1, self.lot[3], 2, 12000), (2, self.lot[2], 2, 11000)])

    def test_a_plain_scan_never_joins_a_tied_line_and_the_same_lot_does(self):
        sid, d = self.sale((1, 3), (1, None))
        self.assertEqual(self.takes(d), [[(3, 2)], [(1, 2)]])
        d = self.s.add_line(self.ctx, sid, self.item, units=1)
        self.assertEqual(self.takes(d), [[(3, 2)], [(1, 2), (2, 1)]])
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.item, units=1, lot=self.lot[2])
        d = self.s.add_line(self.ctx, sid, self.item, units=1, lot=self.lot[2])
        self.assertEqual((self.takes(d), d["total"]), ([[(2, 2)]], 11000))          # one box, at the box's price

    def test_more_than_the_lot_is_refused_and_the_rest_goes_on_a_second_line_only_when_he_says(self):
        sid, d = self.sale((1, 2))
        lid = d["lines"][0]["id"]
        e = self.refused("lot_short", self.s.update_line, self.ctx, sid, lid, qty_base=5)
        self.assertEqual((e.details["free"], e.details["rest"]), (2, 3))
        self.assertIn("1 علبة", str(e))
        self.assertEqual(self.takes(self.s.get(self.ctx, sid)), [[(2, 2)]])          # nothing changed
        self.refused("lot_short", self.s.add_line, self.ctx, sid, self.item, packs=1, lot=self.lot[2])
        d = self.s.update_line(self.ctx, sid, lid, qty_base=5, rest=True)
        self.assertEqual(self.takes(d), [[(2, 2)], [(1, 2), (3, 1)]])
        self.assertEqual(sum(l["qty_base"] for l in d["lines"]), 5)
        # the whole shelf is still the ceiling
        self.refused("insufficient_stock", self.s.update_line, self.ctx, sid, lid, qty_base=9, rest=True)

    def test_the_rest_keeps_the_discount_to_the_piaster(self):
        sid, d = self.sale((3, None))
        lid = d["lines"][0]["id"]
        d = self.s.update_line(self.ctx, sid, lid, discount_amount=1001)
        d = self.s.update_line(self.ctx, sid, lid, lot=self.lot[2], rest=True)
        self.assertEqual(self.takes(d), [[(2, 2)], [(1, 2), (3, 2)]])
        self.assertEqual((d["discount_total"], d["total"]), (1001, 33000 - 1001))
        self.assertEqual([l["discount"] for l in sorted(d["lines"], key=lambda l: l["line_no"])], [334, 667])
        self.assertEqual(self.finish(sid)["total"], 33000 - 1001)

    def test_back_to_the_nearest(self):
        sid, d = self.sale((1, 3))
        d = self.s.update_line(self.ctx, sid, d["lines"][0]["id"], lot=None)
        self.assertEqual((self.takes(d), d["lines"][0]["lot_key"]), ([[(1, 2)]], None))

    def test_a_fixed_discount_bigger_than_the_box_he_moves_to_is_refused(self):
        """Codex on 970: the choice of a cheaper box kept a discount of 110 on a line of 100, and the invoice showed zero. Stock that
        cost nothing, so that no other guard stands in the way."""
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='0' WHERE item_id=?", (self.item,))
        sid, d = self.sale((1, 3))
        lid = d["lines"][0]["id"]
        self.s.update_line(self.ctx, sid, lid, discount_amount=11000)
        self.refused("discount_exceeds_value", self.s.update_line, self.ctx, sid, lid, lot=self.lot[1])
        d = self.s.get(self.ctx, sid)
        self.assertEqual((self.takes(d), d["total"]), ([[(3, 2)]], 1000))           # nothing changed
        self.assertEqual(self.s.update_line(self.ctx, sid, lid, lot=self.lot[2])["total"], 0)      # 110 off a box of 110 is what he typed
        # another line of the item, moved to a cheaper box by the choice on this one
        sid, d = self.sale((1, 1), (1, None))
        tied, auto = (l["id"] for l in sorted(d["lines"], key=lambda l: l["line_no"]))
        self.s.update_line(self.ctx, sid, auto, discount_amount=10500)               # it leaves from 2028, at 110
        for do in (lambda: self.s.update_line(self.ctx, sid, tied, lot=self.lot[3]), lambda: self.s.remove_line(self.ctx, sid, tied)):
            self.assertIn("Three Lots", str(self.refused("discount_exceeds_value", do)))
        self.assertEqual(self.takes(self.s.get(self.ctx, sid)), [[(1, 2)], [(2, 2)]])

    def test_a_box_scanned_beside_a_discount_does_not_move_it_to_a_cheaper_one(self):
        """Codex on 970, again: the line is automatic, and the new line takes the box it stood on."""
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='0' WHERE item_id=?", (self.item,))
            self.db.execute("UPDATE batches SET public_price=12000 WHERE id=?", (self.lot[1],))      # the nearest is the dearest: 120, then 110
        sid, d = self.sale((1, None))
        lid = d["lines"][0]["id"]
        self.s.update_line(self.ctx, sid, lid, discount_amount=11500)
        for how in ({"lot": self.lot[1]}, {"box": {"expiry": self.days[1], "batch": "L1"}}):
            self.refused("discount_exceeds_value", self.s.add_line, self.ctx, sid, self.item, packs=1, **how)
        self.assertEqual(len(self.s.get(self.ctx, sid)["lines"]), 1)
        # another till sells that very box meanwhile: the invoice is not finished at a discount cut to fit, and he may still change it
        self.finish(self.sale((1, 1))[0])
        d = self.s.get(self.ctx, sid)
        self.assertEqual((self.takes(d), d["total"]), ([[(2, 2)]], 0))
        self.refused("discount_exceeds_value", self.finish, sid)
        self.assertEqual(self.s.add_line(self.ctx, sid, self.item, packs=1, lot=self.lot[3])["total"], 12000)      # the state is not this change's doing
        self.assertEqual(self.s.update_line(self.ctx, sid, lid, discount_amount=1000)["total"], 10000 + 12000)

    def test_the_price_told_before_the_next_scan_counts_the_tied_lines_first(self):
        sid, _ = self.sale((1, 1))
        it = dict(self.db.one("SELECT * FROM items WHERE id=?", (self.item,)))
        self.s.quote_items(self.ctx, sid, [it])
        self.assertEqual((it["next_pack_price"], it["available_qty"]), (11000, 4))       # 2027 is taken: the next box is 2028
        self.assertEqual(self.s.add_line(self.ctx, sid, self.item, packs=1)["total"], 21000)

    def test_the_price_told_before_the_next_scan_keeps_a_price_typed_for_another_line(self):
        sid, d = self.sale((1, None), (1, 2))                      # 2027 at 100, then a second line
        other = max(d["lines"], key=lambda l: l["line_no"])["id"]
        self.s.update_line(self.ctx, sid, other, price=11500, price_note="اتفاق")
        d = self.s.update_line(self.ctx, sid, other, lot=None)     # its box is no longer chosen, its price stays
        self.assertEqual((self.takes(d), d["total"]), ([[(1, 2)], [(2, 2)]], 21500))
        it = dict(self.db.one("SELECT * FROM items WHERE id=?", (self.item,)))
        self.s.quote_items(self.ctx, sid, [it])
        # the first line takes 2028 now and the second one 2029, still at its 115: the invoice grows by 110 (Codex on 978)
        self.assertEqual((it["next_pack_price"], self.s.add_line(self.ctx, sid, self.item, packs=1)["total"]), (11000, 32500))

    def test_the_return_goes_back_to_the_same_lot_and_gives_what_was_paid(self):
        sid, d = self.sale((1, 3))
        d = self.finish(sid)
        r = self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجّع شريط")
        self.assertEqual((r["refund"], self.left()), (6000, {1: 2, 2: 2, 3: 1}))
        self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: 1}, refund_method="cash", reason="رجّع الباقي")
        self.assertEqual(self.left(), {1: 2, 2: 2, 3: 2})


class TestWhatCanNeverBeChosen(LotCase):
    def test_a_box_of_a_recalled_batch_is_refused_by_its_own_code(self):
        self.recall(self.lot[2])
        for ctx in (self.ctx, self.actx):
            sid = self.s.create(ctx)
            e = self.refused("box_recalled", self.s.add_line, ctx, sid, self.item, packs=1, box={"expiry": self.days[2], "batch": " l2 "})
            self.assertIn("l2", str(e))
            self.assertEqual(self.takes(self.s.add_line(ctx, sid, self.item, packs=1, box={"expiry": self.days[1], "batch": "L1"})), [[(1, 2)]])
            self.s.discard(ctx, sid)

    def test_the_batch_alone_is_enough_to_refuse_a_recalled_box(self):
        """Codex on 970: a code may carry the batch and no expiry, and one read without its separators may be read two ways."""
        self.recall(self.lot[2])
        for ctx in (self.ctx, self.actx):
            sid = self.s.create(ctx)
            for box in ({"batch": "L2"}, {"expiry": None, "batch": "l-2", "guessed": False}, {"expiry": None, "batch": "L2", "guessed": True},
                        {"expiry": self.days[2], "batch": "L2", "guessed": True}):
                self.refused("box_recalled", self.s.add_line, ctx, sid, self.item, packs=1, box=box)
            self.assertEqual(self.s.get(ctx, sid)["lines"], [])
            self.assertEqual(self.takes(self.s.add_line(ctx, sid, self.item, packs=1, box={"batch": "L1"})), [[(1, 2)]])      # another batch sells as before
            self.s.discard(ctx, sid)

    def test_a_recalled_box_is_refused_though_the_count_says_none_is_left(self):
        """The second reader, on 970: the program had sold the last of the batch, and a box of it was still on the shelf."""
        box = lambda batch: dict(packs=1, box={"expiry": self.days[2], "batch": batch})
        self.recall(self.lot[2])

        def state(status):
            with self.db.transaction():
                self.db.execute("UPDATE recall_matches SET status=? WHERE org_id=?", (status, self.ctx.org_id))

        sid = self.s.create(self.ctx)
        state("handled")                        # closed, and two are still counted here: as on any line, they may be sold
        self.assertEqual(self.takes(self.s.add_line(self.ctx, sid, self.item, **box("L2"))), [[(2, 2)]])
        self.s.discard(self.ctx, sid)
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=-2, batch_id=self.lot[2], movement_type="adjustment")
        sid = self.s.create(self.ctx)
        for status in ("confirmed", "handled"):
            state(status)
            for written in ("L2", " l-2 ", "L.2"):          # the ways one batch is printed and typed
                self.refused("box_recalled", self.s.add_line, self.ctx, sid, self.item, **box(written))
        for status in ("pending", "not_ours"):              # nobody confirmed it, or somebody said it is not this one
            state(status)
            d = self.s.add_line(self.ctx, sid, self.item, **box("L2"))
            self.assertIn("said", d)
        self.assertEqual(self.takes(d), [[(1, 2), (3, 2)]])

    def test_a_lot_that_has_expired_is_recalled_or_is_another_items(self):
        sid, d = self.sale((1, None))
        lid = d["lines"][0]["id"]
        with self.db.transaction():
            old = inv.get_or_create_batch(self.db, self.ctx, self.item, "OLD", (TODAY - timedelta(days=1)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=4, batch_id=old, movement_type="purchase", unit_cost=Decimal("20"))
        self.assertNotIn(old, [l["key"] for l in self.s.lots(self.ctx, sid, lid)["lots"]])
        e = self.refused("lot_unavailable", self.s.update_line, self.ctx, sid, lid, lot=old)
        self.assertEqual(e.details["state"], "expired")
        self.recall(self.lot[2])
        self.assertNotIn(self.lot[2], [l["key"] for l in self.s.lots(self.ctx, sid, lid)["lots"]])
        self.assertEqual(self.refused("lot_unavailable", self.s.update_line, self.ctx, sid, lid, lot=self.lot[2]).details["state"], "recalled")
        other = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='NEW'", (self.pan,))["id"]
        self.assertEqual(self.refused("lot_unavailable", self.s.update_line, self.ctx, sid, lid, lot=other).details["state"], "gone")
        for wrong in (7, ["x"], {"k": 1}, True):
            self.refused("validation_failed", self.s.update_line, self.ctx, sid, lid, lot=wrong)
        self.assertEqual(self.takes(self.s.get(self.ctx, sid)), [[(1, 2)]])

    def recall(self, batch):
        from app.db import new_id
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis,"
                            " qty_in_stock, status) VALUES (?,?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, "x", self.item, batch, "batch_only", 2, "confirmed"))
        self.db.conn.execute("PRAGMA foreign_keys=ON")

    def test_the_hospitals_lots_are_never_the_pharmacys_to_choose(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (self.lot[3],))
        sid, d = self.sale((1, None))
        lid = d["lines"][0]["id"]
        self.assertEqual([l["key"] for l in self.s.lots(self.ctx, sid, lid)["lots"]], [self.lot[1], self.lot[2]])
        self.refused("lot_unavailable", self.s.update_line, self.ctx, sid, lid, lot=self.lot[3])
        self.refused("lot_unavailable", self.s.add_line, self.ctx, sid, self.item, packs=1, lot=self.lot[3])

    def test_a_draft_opened_again_the_day_after_its_lot_expired(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=? WHERE id=?", (TODAY.isoformat(), self.lot[1]))      # its last day is today
        sid, d = self.sale((1, 1))
        self.assertEqual(self.takes(d), [[(1, 2)]])
        tomorrow = self.s = Sales(self.db, today=TODAY + timedelta(days=1))
        d = tomorrow.get(self.ctx, sid)
        l = d["lines"][0]
        self.assertEqual((l["problem"], l["lot"]["state"], l["allocations"]), ("lot", "expired", []))
        e = self.refused("line_problems", tomorrow.complete, self.ctx, sid, paid_cash=10000)
        self.assertIn("Three Lots", str(e))
        d = tomorrow.update_line(self.ctx, sid, l["id"], lot=self.lot[2])
        self.assertEqual((self.takes(d), d["total"]), ([[(2, 2)]], 11000))
        self.assertEqual(self.finish(sid)["status"], "completed")

    def test_the_right_is_the_owners_until_he_opens_it(self):
        sid, d = self.sale((1, None), ctx=self.actx)
        lid = d["lines"][0]["id"]
        for fn, a, k in ((self.s.lots, (sid, lid), {}), (self.s.update_line, (sid, lid), {"lot": self.lot[2]}),
                         (self.s.add_line, (sid, self.item), {"packs": 1, "lot": self.lot[2]})):
            e = self.refused("approval_required", fn, self.actx, *a, **k)
            self.assertEqual(e.details["permission"], "sales.pick_lot")
        people.set_exception(self.db, self.ctx, self.asst, "sales.pick_lot", "grant")
        actx = self.login("asst", "Assist-Pass-2026")
        d = self.s.update_line(actx, sid, lid, lot=self.lot[2])
        self.assertEqual(self.takes(d), [[(2, 2)]])
        # taken away again before he pays: asked again, as a discount is
        people.set_exception(self.db, self.ctx, self.asst, "sales.pick_lot", "deny")
        actx = self.login("asst", "Assist-Pass-2026")
        self.refused("approval_required", self.s.complete, actx, sid, paid_cash=11000)
        self.s.update_line(actx, sid, lid, lot=None)                    # back to the nearest needs no right
        self.assertEqual(self.finish(sid, actx)["total"], 10000)


class TestTheSquareCodeOnTheBox(LotCase):
    def box(self, n, batch=None):
        return {"kind": "gs1", "expiry": self.days[n], "batch": batch or f"L{n}"}

    def test_the_box_in_his_hand_ties_the_line_by_itself(self):
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.item, packs=1, box=self.box(2))
        self.assertEqual((self.takes(d), d["lines"][0]["lot_key"], d.get("said")), ([[(2, 2)]], self.lot[2], None))
        # the lot has no more of it by the books: sold from the nearest, and said in words
        d = self.s.add_line(self.ctx, sid, self.item, packs=1, box=self.box(2))
        self.assertEqual(self.takes(d), [[(2, 2)], [(1, 2)]])
        self.assertIn(f"06/{TODAY.year + 2}", d["said"])

    def test_the_month_is_enough_when_the_lot_carries_the_old_programs_number(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET batch_no='1-12', expiry_date=? WHERE id=?", (f"{TODAY.year + 3}-06-01", self.lot[3]))
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.item, packs=1, box=self.box(3, "AB77"))
        self.assertEqual(self.takes(d), [[(3, 2)]])

    def test_two_prices_of_one_lot_are_asked_about(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=?, batch_no='L2', price_variant=1 WHERE id=?", (self.days[2], self.lot[3]))
        sid = self.s.create(self.ctx)
        e = self.refused("lot_choose", self.s.add_line, self.ctx, sid, self.item, packs=1, box=self.box(2))
        self.assertEqual(sorted((l["key"], l["price"]) for l in e.details["lots"]), sorted([(self.lot[2], 11000), (self.lot[3], 12000)]))
        self.assertEqual(self.s.get(self.ctx, sid)["lines"], [])
        self.assertEqual(self.s.add_line(self.ctx, sid, self.item, packs=1, lot=self.lot[3])["total"], 12000)

    def test_a_batch_read_two_ways_settles_no_lot(self):
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=? WHERE id=?", (self.days[2], self.lot[3]))      # two lots of one month, 110 and 120
        sid = self.s.create(self.ctx)
        self.refused("lot_choose", self.s.add_line, self.ctx, sid, self.item, packs=1, box={**self.box(2, "L3"), "guessed": True})
        self.assertEqual(self.takes(self.s.add_line(self.ctx, sid, self.item, packs=1, box=self.box(2, "L3"))), [[(3, 2)]])

    def test_an_expired_box_is_refused_for_everyone(self):
        for ctx in (self.ctx, self.actx):
            sid = self.s.create(ctx)
            gone = (TODAY - timedelta(days=40)).isoformat()
            self.refused("box_expired", self.s.add_line, ctx, sid, self.item, packs=1, box={"expiry": gone, "batch": "L1"})
            self.assertEqual(self.s.get(ctx, sid)["lines"], [])

    def test_a_person_without_the_right_sells_as_before(self):
        sid = self.s.create(self.actx)
        d = self.s.add_line(self.actx, sid, self.item, packs=1, box=self.box(3))
        self.assertEqual((self.takes(d), d["lines"][0]["lot_key"]), ([[(1, 2)]], None))

    def test_a_code_that_cannot_be_read_changes_nothing(self):
        for box in ({}, {"expiry": None}, {"expiry": "2028-13-40"}, {"expiry": 5, "batch": ["x"]}, {"batch": {"a": 1}, "guessed": "x"}, "x", 7):
            sid = self.s.create(self.ctx)
            self.assertEqual(self.takes(self.s.add_line(self.ctx, sid, self.item, packs=1, box=box)), [[(1, 2)]], box)


class TestTwoCashiersOneBox(LotCase):
    def test_one_gets_the_last_box_of_the_lot_and_the_other_is_told(self):
        mine, his = self.sale((1, 2))[0], self.sale((1, 2))[0]
        done, start = {}, threading.Barrier(2)

        def pay(sid):
            db = Database(self.db.path)
            s = Sales(db)
            f = s.safety_check(self.ctx, sid)
            start.wait(10)
            try:
                done[sid] = s.complete(self.ctx, sid, paid_cash=11000, safety_decisions={i: "ok" for i in range(len(f))})["status"]
            except Conflict as e:
                done[sid] = (e.code, str(e))
        threads = [threading.Thread(target=pay, args=(sid,)) for sid in (mine, his)]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        self.assertEqual(sorted(x if isinstance(x, str) else x[0] for x in done.values())[0], "completed", done)
        told = next(x for x in done.values() if x != "completed")
        self.assertIn(told[0], ("lot_unavailable", "line_problems"), told)
        self.assertIn(f"06/{TODAY.year + 2}", told[1])
        self.assertEqual(self.left(), {1: 2, 2: 0, 3: 2})            # never a box of another lot in its place


class TestTheRightReachesAPharmacyThatIsOpenAlready(LotCase):
    def test_the_owner_of_an_existing_pharmacy_gets_it_with_the_update(self):
        # the built-in roles are written in the database once for each version of the list: a right added without a new
        # version would never reach the owner of a pharmacy that is open already
        rights = json.loads(self.db.one("SELECT permissions FROM roles WHERE org_id=? AND code='owner'", (self.ctx.org_id,))["permissions"])
        self.assertIn("sales.pick_lot", rights)
        with self.db.transaction():
            self.db.execute("UPDATE roles SET permissions=? WHERE org_id=? AND code='owner'",
                            (json.dumps([p for p in rights if p != "sales.pick_lot"]), self.ctx.org_id))
            self.db.execute("UPDATE org_settings SET value='2026-12-22-staff-messages' WHERE org_id=? AND key='roles_version'", (self.ctx.org_id,))
        self.assertEqual(accounts.sync_system_roles(self.db), 1)
        self.assertTrue(self.login("owner", OWNER_PW).can("sales.pick_lot"))


if __name__ == "__main__":
    unittest.main()
