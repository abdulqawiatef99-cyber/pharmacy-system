"""The expired go back to the supplier (request 112; decision 715 of 2026): the list with the days, the register, the request, and the
supplier's receipt, which is the only step that moves stock and money. Invented data only."""
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from app.catalog import service as cat
from app.core import accounts
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.dataimport.estock_archive import NAME
from app.inventory import expired_bulk, service as inv
from app.procurement import expired_papers, expired_returns as er
from tests.test_cost_layers import Case
from tests.test_procurement_estock_quotes import archive

TODAY = local_today()
HERE = {"name": "صيدلية <تجربة>", "lines": ["شارع <التجربة>", ""]}


class Expired(Case):
    ON = True

    def setUp(self):
        super().setUp()
        rules = patch.dict(er.RULES, starts="2020-01-01")          # the decision in force, whatever today is
        rules.start(), self.addCleanup(rules.stop)
        self.archive_file = Path(self.db.path).parent / NAME
        if self.ON:
            er.set_enabled(self.db, self.ctx, True)

    def expire(self, item, lot="L1", days=5):
        """The lot ended `days` ago."""
        day = (TODAY - timedelta(days=days)).isoformat()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=?, expiry_precision='day' WHERE item_id=? AND batch_no=?", (day, item, lot))
        return self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no=?", (item, lot))["id"]

    def opening(self, item, units, lot="1-12", days=5):
        """Units that came with the move: no invoice of this program brought them."""
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, lot, (TODAY - timedelta(days=days)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=units, batch_id=b, movement_type="opening", unit_cost=Decimal("50"))
        return b

    def board(self, ctx=None):
        return er.board(self.db, ctx or self.ctx)

    def line(self, w, **more):
        return {"batch_id": w["batch_id"], "qty_base": w["qty"], "line_id": w["line_id"], "box_batch": w["box_batch"] or "MK77", **more}

    def apart(self, *more, ctx=None):
        return er.set_aside(self.db, ctx or self.ctx, [self.line(w, **(more[0] if more else {})) for w in self.board()["waiting"]])["rows"]

    def refused(self, code, fn, *a, **k):
        with self.assertRaises((Conflict, ValidationFailed, Forbidden, NotFound)) as e:
            fn(*a, **k)
        if code:
            self.assertEqual(e.exception.code, code, str(e.exception))
        return e.exception

    def balance(self, item):
        return self.db.one("SELECT coalesce(sum(qty),0) q FROM stock_balances WHERE item_id=?", (item,))["q"]

    def owed(self, supplier):
        return self.db.one("SELECT coalesce(sum(amount),0) a FROM supplier_ledger WHERE supplier_id=?", (supplier,))["a"]


class TestTheList(Expired):
    def test_each_unit_stands_under_the_invoice_that_brought_it(self):
        it = self.item("Zan Expired Tab")
        first, second = self.buy(it, 3, 8000), self.buy(it, 4, 7000, supplier=self.sup2)      # one lot of two suppliers
        self.sell(it, 2)                                                                       # the oldest units leave first
        b = self.expire(it)
        rows = [(w["supplier"], w["qty"], w["invoice_id"], w["invoice_no"], w["box_batch"], w["days_left"], w["batch_id"]) for w in self.board()["waiting"]]
        self.assertEqual(rows, [("مورد تجربة أ", 1, first, "T1", "L1", 10, b), ("مورد تجربة ب", 4, second, "T2", "L1", 10, b)])
        self.assertEqual(self.board()["waiting"][0]["due"], (TODAY + timedelta(days=10)).isoformat())

    def test_what_can_still_be_asked_in_time_comes_first(self):
        for name, days in (("Zan A", 40), ("Zan B", 2), ("Zan C", 16), ("Zan D", 14)):
            it = self.item(name)
            self.buy(it, 1, 8000)
            self.expire(it, days=days)
        self.assertEqual([(w["name_en"], w["days_left"]) for w in self.board()["waiting"]], [("Zan D", 1), ("Zan B", 13), ("Zan C", -1), ("Zan A", -25)])

    def test_what_is_older_than_the_decision_has_no_day_and_stands_last(self):
        for name, days in (("Zan Old", 3), ("Zan New", 2), ("Zan Older", 9)):
            it = self.item(name)
            self.buy(it, 1, 8000)
            self.expire(it, days=days)
        with patch.dict(er.RULES, starts=(TODAY + timedelta(days=13)).isoformat()):
            self.assertEqual([(w["name_en"], w["before_decision"]) for w in self.board()["waiting"]], [("Zan New", False), ("Zan Old", True), ("Zan Older", True)])

    def test_what_is_good_what_is_the_hospitals_and_what_has_no_stock_is_not_there(self):
        good, sold, theirs = self.item("Zan Good"), self.item("Zan Sold"), self.item("Zan Theirs")
        self.buy(good, 2, 8000), self.buy(sold, 1, 8000), self.buy(theirs, 1, 8000)
        self.sell(sold, 1)
        self.expire(sold)
        b = self.expire(theirs)
        with self.db.transaction():
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (b,))
        self.assertEqual(self.board()["waiting"], [])

    def test_this_month_and_the_next_are_said_before_they_end(self):
        it, far = self.item("Zan Soon"), self.item("Zan Far")
        self.buy(it, 2, 8000), self.buy(far, 2, 8000)
        self.expire(it, days=-3), self.expire(far, days=-200)
        self.assertEqual([(c["name_en"], c["qty"]) for c in self.board()["coming"]], [("Zan Soon", 2)])

    def test_stock_of_the_move_is_offered_the_old_programs_purchases(self):
        it = self.item("Zan Moved")
        self.opening(it, 6)
        month = (TODAY - timedelta(days=5)).isoformat()[:7]
        with closing(archive(self.archive_file, self.ctx.org_id)) as con, con:
            con.execute("ALTER TABLE e_Purchase_header ADD COLUMN bill_number TEXT")
            con.execute("ALTER TABLE e_Purchase_details ADD COLUMN exp_date TEXT")
            con.execute("INSERT INTO map_items VALUES ('901', ?)", (it,))
            con.execute("INSERT INTO map_suppliers VALUES ('84', ?), ('85', ?)", (self.sup, self.sup2))
            for no, vendor, day, exp in (("1", "84", "2026-01-10", month + "-01"), ("2", "85", "2026-06-02", "2029-01-01"), ("3", "85", "2026-02-01", month + "-01"), ("4", "99", "2026-07-01", month + "-01")):
                con.execute("INSERT INTO e_Purchase_header (purchase_id, vendor_id, bill_date, bill_number) VALUES (?,?,?,?)", (no, vendor, day + " 10:00:00", "B" + no))
                con.execute("INSERT INTO e_Purchase_details (details_id, purchase_id, product_id, amount, exp_date) VALUES (?,?,'901','2',?)", (no, no, exp + "T00:00:00"))
        [w] = self.board()["waiting"]
        self.assertEqual((w["qty"], w["supplier_id"], w["box_batch"]), (6, None, ""), "the counter of the old program is not the maker's number")
        self.assertEqual([(o["supplier"], o["invoice_no"], o["invoice_date"], o["same_expiry"]) for o in w["offers"]],
                         [("مورد تجربة ب", "B3", "2026-02-01", True), ("مورد تجربة أ", "B1", "2026-01-10", True), ("مورد تجربة ب", "B2", "2026-06-02", False)])

    def test_the_share_of_the_month(self):
        it = self.item("Zan Share")
        self.buy(it, 10, 8000)
        self.expire(it)
        [s] = self.board()["share"]
        self.assertEqual((s["supplier"], s["bought"], s["share"], s["used"]), ("مورد تجربة أ", 80000, 2400, 0))


class TestTheRegister(Expired):
    def test_written_once_and_no_stock_moves(self):
        it = self.item("Zan Register")
        self.buy(it, 3, 8000)
        self.expire(it)
        [w] = self.board()["waiting"]
        er.set_aside(self.db, self.ctx, [self.line(w, qty_base=2)])
        self.assertEqual([x["qty"] for x in self.board()["waiting"]], [1])
        self.assertIn("سُجّلت", str(self.refused("expired_lot_changed", er.set_aside, self.db, self.ctx, [self.line(w)])))          # the same screen pressed again
        [row] = self.board()["register"]
        self.assertEqual((row["qty_base"], row["box_batch"], row["supplier"], row["invoice_no"], row["source"], row["balance"]), (2, "L1", "مورد تجربة أ", "T1", "program", 3))
        self.assertEqual(self.balance(it), 3)
        self.assertEqual(self.db.one("SELECT count(*) n FROM audit_log WHERE action='expired.set_aside'")["n"], 1)
        er.undo(self.db, self.ctx, row["id"])
        self.assertEqual(([x["qty"] for x in self.board()["waiting"]], self.board()["register"]), ([3], []))
        self.refused(None, er.undo, self.db, self.ctx, row["id"])

    def test_the_makers_number_is_asked_and_a_supplier_may_be_named_by_hand(self):
        it = self.item("Zan Hand")
        self.opening(it, 4)
        [w] = self.board()["waiting"]
        self.refused("box_batch_required", er.set_aside, self.db, self.ctx, [self.line(w, box_batch=" ")])
        for bad in ({"qty_base": 0}, {"qty_base": True}, {"qty_base": 2.5}, {"qty_base": 5}, {"supplier_id": "x"}, {"invoice_date": "31/12"}):
            self.refused(None, er.set_aside, self.db, self.ctx, [self.line(w, **bad)])
        self.refused(None, er.set_aside, self.db, self.ctx, [])
        self.refused(None, er.set_aside, self.db, self.ctx, "x")
        self.assertEqual(self.board()["register"], [])
        er.set_aside(self.db, self.ctx, [self.line(w, qty_base=1, supplier_id=self.sup, invoice_no="B1", invoice_date="2026-01-10", source="archive"), self.line(w, qty_base=3)])
        self.assertEqual([(r["qty_base"], r["supplier"], r["invoice_no"], r["invoice_date"], r["source"]) for r in self.board()["register"]],
                         [(1, "مورد تجربة أ", "B1", "2026-01-10", "archive"), (3, None, None, None, "typed")])

    def test_what_waits_for_a_supplier_is_not_zeroed_with_the_rest(self):
        it, other = self.item("Zan Kept"), self.item("Zan Free")
        self.buy(it, 2, 8000), self.buy(other, 1, 8000)
        b, _ = self.expire(it), self.expire(other)
        expired_bulk.set_enabled(self.db, self.ctx, True)
        self.assertEqual(len(expired_bulk.candidates(self.db, self.ctx)["lots"]), 2)
        [w] = [w for w in self.board()["waiting"] if w["batch_id"] == b]
        er.set_aside(self.db, self.ctx, [self.line(w)])
        left = expired_bulk.candidates(self.db, self.ctx)
        self.assertEqual(([x["name_en"] for x in left["lots"]], left["kept"]), (["Zan Free"], 1))
        self.refused("lot_kept_for_supplier", expired_bulk.preview, self.db, self.ctx, [{"batch_id": b, "qty": 2}], "منتهي ومعدود")


class TestTheRequest(Expired):
    def setUp(self):
        super().setUp()
        self.it, self.two = self.item("Zan One", pack=2), self.item("Zan Two")
        self.buy(self.it, 3, 8000), self.buy(self.two, 2, 5000)
        self.expire(self.it), self.expire(self.two, days=6)
        self.rows = {self.db.one("SELECT item_id FROM expired_register WHERE id=?", (r,))["item_id"]: r for r in self.apart()}

    def ask(self, *rows, **more):
        return er.ask(self.db, self.ctx, more.pop("supplier", self.sup), list(rows) or list(self.rows.values()), **more)

    def take(self, q, taken, *, no="R-9", day=None, value=None):
        return er.received(self.db, self.ctx, q["id"], (day or TODAY).isoformat(), no,
                           [{"id": self.rows[i], "taken": n, **({"box_value": value} if value is not None else {})} for i, n in taken.items()])

    def test_one_number_one_supplier_and_the_days_from_its_day(self):
        q = self.ask(requested_on=(TODAY - timedelta(days=4)).isoformat())
        self.assertEqual(q["request_no"], 1)
        [r] = self.board()["requests"]
        self.assertEqual((r["request_no"], r["days_left"], len(r["rows"]), r["closed"]), (1, 11, 2, False))
        self.assertEqual(self.board()["register"], [])
        self.refused("expired_row_asked", self.ask)
        self.refused("expired_row_asked", er.undo, self.db, self.ctx, self.rows[self.it])
        self.assertEqual(self.balance(self.it), 6)

    def test_what_is_refused(self):
        self.refused(None, self.ask, requested_on=(TODAY + timedelta(days=1)).isoformat())
        self.refused("expired_row_asked", self.ask, supplier=self.sup2)
        self.refused(None, self.ask, supplier="x")
        self.refused(None, er.ask, self.db, self.ctx, self.sup, [])
        self.assertEqual(self.board()["requests"], [])
        self.assertEqual(self.ask()["request_no"], 1, "a refused request used no number")

    def test_cancelled_goes_back_to_the_register_and_its_number_is_gone(self):
        q = self.ask()
        er.cancel(self.db, self.ctx, q["id"])
        self.assertEqual((len(self.board()["register"]), self.board()["requests"]), (2, []))
        self.assertEqual(self.ask()["request_no"], 2)
        self.refused(None, er.cancel, self.db, self.ctx, q["id"])

    def test_his_receipt_takes_them_out_at_the_price_of_his_own_invoice(self):
        before = self.owed(self.sup)
        done = self.take(self.ask(), {self.it: 6, self.two: 2})
        self.assertEqual((self.balance(self.it), self.balance(self.two)), (0, 0))
        self.assertEqual(self.owed(self.sup) - before, -(3 * 8000 + 2 * 5000))
        self.assertEqual([r["reason"] for r in self.db.all("SELECT DISTINCT reason FROM supplier_return_lines WHERE return_id=?", (done["return_id"],))], ["expired"])
        [r] = self.board()["requests"]
        self.assertEqual((r["closed"], r["receipt_no"], r["return_no"]), (True, "R-9", 1))
        self.assertEqual((self.board()["waiting"], self.board()["share"][0]["used"]), ([], 34000))
        self.refused("expired_request_closed", self.take, {"id": r["id"]}, {self.it: 6, self.two: 2})

    def test_he_took_a_part_at_his_own_value_and_the_rest_is_on_the_list_again(self):
        before = self.owed(self.sup)
        self.take(self.ask(), {self.it: 4, self.two: 0}, value=3000)
        self.assertEqual((self.balance(self.it), self.balance(self.two), self.owed(self.sup) - before), (2, 2, -6000))
        self.assertEqual([(w["name_en"], w["qty"]) for w in self.board()["waiting"]], [("Zan Two", 2), ("Zan One", 2)])

    def test_he_took_nothing(self):
        done = self.take(self.ask(), {self.it: 0, self.two: 0}, no="")
        self.assertEqual((done["return_id"], self.balance(self.it), len(self.board()["waiting"])), (None, 6, 2))

    def test_a_receipt_that_cannot_be_right_changes_nothing(self):
        q = self.ask(requested_on=(TODAY - timedelta(days=2)).isoformat())
        for bad in (dict(taken={self.it: 7, self.two: 2}), dict(taken={self.it: 6}), dict(taken={self.it: 6, self.two: 2}, no=" "), dict(taken={self.it: True, self.two: 2}),
                    dict(taken={self.it: 6, self.two: 2}, day=TODAY - timedelta(days=3)), dict(taken={self.it: 6, self.two: 2}, day=TODAY + timedelta(days=1))):
            self.refused(None, self.take, q, **bad)
        self.refused("return_whole_box", self.take, q, {self.it: 5, self.two: 2})                 # a strip goes to no supplier (the owner's rule of 05/12 and 15/12)
        self.assertEqual((self.balance(self.it), self.balance(self.two), self.board()["requests"][0]["closed"]), (6, 2, False))
        self.assertIsNone(self.db.one("SELECT 1 FROM supplier_returns"))
        self.assertIsNone(self.db.one("SELECT 1 FROM expired_register WHERE taken_base IS NOT NULL"))

    def test_a_letter_for_the_supplier_who_is_late(self):
        q = self.ask(requested_on=(TODAY - timedelta(days=16)).isoformat())
        paper = er.paper(self.db, self.ctx, q["id"])
        self.assertEqual(paper["days_left"], -1)
        page = expired_papers.reminder_page(HERE, paper, TODAY.isoformat())
        for words in ("صيدلية &lt;تجربة&gt;", "تذكير بالطلب رقم 1", "مورد تجربة أ", "715 لسنة 2026", "Zan One", "Zan Two", "T1"):
            self.assertIn(words, page)

    def test_what_was_written_off_since_is_said_on_its_row(self):
        self.assertEqual([r["short"] for r in self.board()["register"]], [False, False])
        q = self.ask(self.rows[self.it])
        for item, batch in ((self.it, None), (self.two, None)):
            batch = self.db.one("SELECT id FROM batches WHERE item_id=?", (item,))["id"]
            with self.db.transaction():
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-1, batch_id=batch, movement_type="damage")
        self.assertEqual(([r["short"] for r in self.board()["register"]], [r["short"] for r in self.board()["requests"][0]["rows"]]), ([True], [True]))
        self.refused(None, self.take, q, {self.it: 6})
        self.assertFalse(self.board()["requests"][0]["closed"])

    def test_the_papers(self):
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.it,))
        q = self.ask()
        page = expired_papers.request_page(HERE, er.paper(self.db, self.ctx, q["id"]))
        for words in ("صيدلية &lt;تجربة&gt;", "شارع &lt;التجربة&gt;</p>", "طلب استلام أدوية منتهية الصلاحية رقم 1", "مورد تجربة أ", "715 لسنة 2026", "Zan One", "T1", "T2", "هيئة الدواء المصرية", "2 وحدة"):
            self.assertIn(words, page)
        self.assertEqual(page.count('class="doc'), 2, "the notice stands on a sheet of its own")
        self.take(q, {self.it: 6, self.two: 2})
        day = TODAY.isoformat()
        rows = er.register(self.db, self.ctx, day, day)
        self.assertEqual([(r["name_en"], r["request_no"], r["receipt_no"], r["day"]) for r in rows], [(n, 1, "R-9", day) for n in ("Zan Two", "Zan One")])
        self.assertIn("سجل الأدوية منتهية الصلاحية", expired_papers.register_page(HERE, rows, day, day))
        self.assertEqual(er.register(self.db, self.ctx, "2020-01-01", "2020-01-31"), [])


class TestWhoMay(Expired):
    ON = False

    def test_closed_it_is_read_and_nothing_is_written(self):
        it = self.item("Zan Closed")
        self.buy(it, 1, 8000)
        self.expire(it)
        [w] = self.board()["waiting"]
        self.assertFalse(self.board()["enabled"])
        for fn, args in ((er.set_aside, ([self.line(w)],)), (er.undo, ("x",)), (er.ask, (self.sup, ["x"])), (er.cancel, ("x",)), (er.received, ("x", TODAY.isoformat(), "1", []))):
            self.refused("expired_returns_off", fn, self.db, self.ctx, *args)
        self.refused("owner_only", er.set_enabled, self.db, replace(self.ctx, role_code="manager"), True)
        self.refused("switch_invalid", er.set_enabled, self.db, self.ctx, "yes")

    def test_an_assistant_puts_apart_and_does_not_ask_nor_receive(self):
        er.set_enabled(self.db, self.ctx, True)
        it = self.item("Zan Helper")
        self.buy(it, 1, 8000)
        self.expire(it)
        accounts.add_user(self.db, self.ctx, username="helper", full_name="Helper", password="Helper-Pass-2026", role_code="assistant")
        low = accounts.resolve_session(self.db, accounts.login(self.db, "helper", "Helper-Pass-2026")["token"])
        [w] = self.board(low)["waiting"]
        self.assertEqual(self.board(low)["share"], [], "what was bought from a supplier is not his to see")
        [mine] = er.set_aside(self.db, low, [self.line(w)])["rows"]
        self.refused(None, er.ask, self.db, low, self.sup, [mine])
        er.undo(self.db, low, mine)
        [his] = er.set_aside(self.db, self.ctx, [self.line(w)])["rows"]
        self.refused(None, er.undo, self.db, low, his)
        self.refused(None, er.board, self.db, replace(low, permissions=low.permissions - {"purchases.read"}))

    def test_another_branch_and_another_pharmacy_see_none_of_it(self):
        er.set_enabled(self.db, self.ctx, True)
        it = self.item("Zan Mine")
        self.buy(it, 1, 8000)
        self.expire(it)
        rows = self.apart()
        q = er.ask(self.db, self.ctx, self.sup, rows)
        for other in (replace(self.ctx, branch_id="other"), replace(self.ctx, org_id="other")):
            b = er.board(self.db, other)
            self.assertEqual((b["waiting"], b["register"], b["requests"]), ([], [], []))
            self.refused(None, er.paper, self.db, other, q["id"])
            self.assertEqual(er.register(self.db, other, "2020-01-01", TODAY.isoformat()), [])
