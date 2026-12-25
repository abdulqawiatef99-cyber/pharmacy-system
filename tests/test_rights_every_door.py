"""Every door asks for its own right. The program demands a right in 489 places; in 98 of them, on 24/12/2026, no test had ever seen it
refuse: an edit that lost the check would have passed all 7,272 tests that need no browser. Among them taking back a sale, closing the
shift, a salary, an advance, cancelling an approved purchase and the owner's own switches.

Each door is tried here by a person who holds every right of the program but the one it asks for. He is refused by the name of that right,
and not one row of the pharmacy is different. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from starlette.testclient import TestClient

from app.catalog import card, item_fixes, repack, service as cat
from app.core import data_home, device_settings, expiry_rules, people
from app.core.errors import Forbidden
from app.core.permissions import PASSWORD_SESSION_PERMISSIONS, PERMISSIONS
from app.dataimport import estock_db, estock_history, opening_balances
from app.finance import expenses, money, payroll, reconcile, schedules
from app.inventory import expired_bulk, hospital_store, service as inv
from app.inventory.counting import Counting
from app.printing import service as printing, settings as receipt_settings
from app.procurement import clearance, purchase_plan, returns, shortage_book, smart_order, supplier_lists, suppliers
from app.procurement.service import Procurement, import_consumption
from app.purchasing.service import Purchasing
from app.recalls.service import Recalls
from app.reports import day_review, hikma_claim, owner as owner_reports
from app.safety.engine import SafetyEngine
from app.sales import attachments, contracts, customers, estock_returns
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.refusals import Refusals
from tests.test_api import APICase, H
from tests.test_estock_returns import _Base as OldInvoice

X = "no-such-id"
NO_PLAN = SimpleNamespace(blocking=[], items=[{"public_price": 100}], stock=[])
DAY = local_today().isoformat()
LATER = (local_today() + timedelta(days=400)).isoformat()

# (the right, what is being done, how): a place that is not there is enough, for the right is asked before anything is looked up
DOORS = [
    # the counter
    ("sales.return", "taking back a sale", lambda t, c: t.s.return_items(c, X, {X: 1}, refund_method="cash", reason="مرتجع")),
    ("sales.return", "an exchange, what comes back", lambda t, c: t.s.exchange(c, X, {X: 1}, X, refund_method="cash", reason="تغيير")),
    ("sales.create", "an exchange, what goes out", lambda t, c: t.s.exchange(c, X, {X: 1}, X, refund_method="cash", reason="تغيير")),
    ("sales.return", "taking back an invoice of the old program", lambda t, c: estock_returns.return_items(t.db, c, "1", {"1": 1}, reason="مرتجع", key="k" * 12)),
    ("sales.create", "the price of an item for an open invoice", lambda t, c: t.s.quote_items(c, X, [])),
    ("sales.create", "the proof of a transfer", lambda t, c: attachments.attach(t.db, t.tmp, c, X, b"x")),
    ("sales.create", "the ticket of a contract sale", lambda t, c: contracts.set_ticket(t.db, c, X, {})),
    ("customers.manage", "a customer pays what he owes", lambda t, c: t.s.customer_payment(c, X, 100)),
    ("cash.manage", "a customer's cash into the main treasury", lambda t, c: t.s.customer_payment(c, X, 100, place="treasury")),
    ("cash.see_expected", "the same, by who may not see it", lambda t, c: t.s.customer_payment(c, X, 100, place="treasury")),
    ("customers.manage", "a customer's monthly medicine is taken off", lambda t, c: customers.remove_refill(t.db, c, X, X)),
    ("customers.manage", "a reminder to a customer", lambda t, c: customers.whatsapp_reminder(t.db, c, X)),
    ("sales.create", "opening the shift", lambda t, c: CashDrawer(t.db).open(c, 0)),
    ("cash.close", "closing the shift", lambda t, c: CashDrawer(t.db).close(c, 0)),
    # the money
    ("cash.close", "the drawer's money moved at the close", lambda t, c: money.shift_close_transfer(t.db, c, X)),
    ("cash.see_expected", "what the drawer should hold", lambda t, c: money.drawer_totals(t.db, c)),
    ("cash.see_expected", "the money places", lambda t, c: money.listing(t.db, c)),
    ("cash.see_expected", "the opening figures", lambda t, c: money.check_openings(t.db, c, {})),
    ("cash.see_expected", "counting a money place", lambda t, c: money.count(t.db, c, X, 100)),
    ("payroll.manage", "a salary", lambda t, c: payroll.set_pay(t.db, c, X, 100000, 26)),
    ("payroll.manage", "an advance", lambda t, c: payroll.add_advance(t.db, c, X, 1000, DAY[:7], None, "outside")),
    ("payroll.manage", "the hours of a day", lambda t, c: payroll.fix_attendance(t.db, c, X, DAY, "09:00", None, "سبب")),
    ("payroll.manage", "paying the month", lambda t, c: payroll.pay(t.db, c, X, DAY[:7], "outside")),
    ("expenses.record", "the kinds of expenses", lambda t, c: expenses.categories(t.db, c)),
    ("expenses.approve", "a new kind of expense", lambda t, c: expenses.add_category(t.db, c, "بند")),
    ("expenses.record", "the sum of expenses", lambda t, c: expenses.totals(t.db, c)),
    ("expenses.approve", "a monthly expense is skipped", lambda t, c: schedules.skip(t.db, c, X, DAY[:7])),
    ("suppliers.pay", "a supplier's balance is corrected", lambda t, c: reconcile.post_adjustment(t.db, c, "supplier", X, 100, "correction")),
    ("customers.manage", "a customer's balance is corrected", lambda t, c: reconcile.post_adjustment(t.db, c, "customer", X, 100, "correction")),
    ("balances.correct", "an opening balance is corrected",
     lambda t, c: opening_balances.correct(t.db, c, "supplier", X, 100, seen_opening=0, reason="سبب مكتوب", seen_revision=0)),
    # buying
    ("purchases.create", "a supplier's file", lambda t, c: t.p.import_file(c, b"x", "x.csv")),
    ("purchases.create", "an invoice by hand", lambda t, c: t.p.create_manual(c)),
    ("purchases.create", "a supplier's price list", lambda t, c: supplier_lists._open(t.db, c, write=True)),
    ("purchases.read", "the branch that receives", lambda t, c: t.p.receiving_context(c, X)),
    ("purchases.read", "the order's file", lambda t, c: smart_order.order_xlsx(t.db, c, [])),
    ("items.read", "a scan on an invoice", lambda t, c: t.p.scan_item(c, X, "6221000000017")),
    ("purchases.edit", "a part with another expiry", lambda t, c: t.p.split_line(c, X, X, 1, LATER, None, None)),
    ("purchases.approve", "how much may go back to a supplier", lambda t, c: returns.cap_for(t.db, c, X, X, None)),
    ("purchases.approve", "an invoice to return from", lambda t, c: returns.from_invoice(t.db, c, X, "1")),
    ("purchases.approve", "a return from its invoice", lambda t, c: returns.create_from_invoice(t.db, c, X, X, [])),
    ("suppliers.pay", "paying a supplier", lambda t, c: suppliers.pay_from(t.db, c, X, 100, None)),
    ("suppliers.read", "a supplier's page", lambda t, c: cat.get_supplier(t.db, c, X)),
    ("items.import", "the months used, by hand", lambda t, c: Procurement(t.db).record_consumption(c, X, DAY, DAY, 1)),
    ("items.import", "the months used, from a file", lambda t, c: import_consumption(t.db, c, b"", "x.csv", period_start=DAY, period_end=DAY)),
    # the stock
    ("inventory.count", "a count's entry", lambda t, c: Counting(t.db).record(c, X, item_id=X, qty=1)),
    ("inventory.read", "an item's lots", lambda t, c: inv.stock_for_item(t.db, c, X)),
    ("inventory.read", "the expired, to be zeroed together", lambda t, c: expired_bulk.candidates(t.db, c)),
    ("inventory.read", "an item's lots for an offer", lambda t, c: clearance.item_lines(t.db, c, X)),
    ("inventory.read", "what does not sell", lambda t, c: owner_reports.unsold_items(t.db, c, DAY, DAY)),
    ("inventory.read", "a recalled lot on the shelf", lambda t, c: Recalls(t.db).match(c, X)),
    ("shortages.book", "the shortage book's new messages", lambda t, c: shortage_book.unread(t.db, c)),
    # the items
    ("items.write", "the section of a new item", lambda t, c: card.require_category_for_new(t.db, c, X)),
    ("items.write", "an item is marked short", lambda t, c: card.set_shortage(t.db, c, X, True)),
    ("items.write", "a barcode is taken off", lambda t, c: card.remove_barcode(t.db, c, X, "1")),
    ("items.write", "a barcode is added", lambda t, c: cat.add_barcode(t.db, c, X, "1")),
    ("items.write", "a pack is corrected", lambda t, c: repack.correct_pack(t.db, c, X, 2, "سبب", expected_pack=1)),
    ("inventory.adjust", "a pack is corrected, its stock", lambda t, c: repack.correct_pack(t.db, c, X, 2, "سبب", expected_pack=1)),
    ("items.price", "a price finding is left as it is", lambda t, c: item_fixes.leave(t.db, c, X, "k", "t", True)),
    ("items.write", "a finding is left as it is", lambda t, c: item_fixes.leave(t.db, c, X, "k", "t", True)),
    ("items.price", "the boxes on the shelf take the new price", lambda t, c: cat._reprice_stock(t.db, c, X, 1000, 1200, {"mode": "all"})),
    ("items.price", "the shelf's price is taken back", lambda t, c: cat.revert_stock_reprice(t.db, c, X, X)),
    ("settings.manage", "what a new price asks", lambda t, c: cat.save_stock_reprice(t.db, c, {})),
    ("items.hidden", "an item is hidden", lambda t, c: cat.update_item(t.db, c, t.pan, {"hidden": True})),
    ("safety.approve", "an item's active ingredients", lambda t, c: SafetyEngine(t.db).verify_item_ingredients(c, X)),
    ("safety.read", "the safety check", lambda t, c: SafetyEngine(t.db).check(c, [])),
    # what only the figures' owners read
    ("sales.totals", "the hospital's claim", lambda t, c: hikma_claim.claim(t.db, c, "shibin", DAY, DAY)),
    ("sales.totals", "recording the hospital's claim", lambda t, c: hikma_claim.issue(t.db, c, "shibin", DAY, DAY)),
    ("sales.totals", "a contract's claim", lambda t, c: contracts.claim(t.db, c, X, DAY, DAY)),
    ("cash.see_expected", "the review of a day", lambda t, c: day_review.day_review(t.db, c)),
    # the people and the program
    ("users.manage", "a person's rights go back to his role", lambda t, c: people.reset_to_role(t.db, c, X)),
    ("users.manage", "a person is stopped", lambda t, c: people.set_active(t.db, c, X, False)),
    ("users.manage", "a person's password", lambda t, c: people.reset_password(t.db, c, X, "Another-Pass-2026")),
    ("settings.manage", "a device's settings", lambda t, c: device_settings.restore(t.db, c, {}, [])),
    ("settings.manage", "the receipt's settings", lambda t, c: receipt_settings.save(t.db, c, {})),
    ("settings.manage", "the receipt's picture", lambda t, c: printing.receipt_preview(t.db, c, {}, None)),
    # the old program's archive, and its way in
    ("sales.read", "an old customer's account", lambda t, c: estock_history.statement(t.db, c, "customer", X)),
    ("suppliers.read", "an old supplier's account", lambda t, c: estock_history.statement(t.db, c, "supplier", X)),
    ("items.read", "the old shortages", lambda t, c: estock_history.shortages(t.db, c)),
    *[(right, f"the old program is brought in ({right})", lambda t, c: estock_db.apply_plan(t.db, c, NO_PLAN, None))
      for right in ("items.import", "items.write", "inventory.adjust", "suppliers.write", "customers.manage", "items.price")],
]


class Case(Refusals, APICase):
    def setUp(self):
        super().setUp()
        self.s, self.p = Sales(self.db), Purchasing(self.db)

    def without(self, *rights):
        """A manager who was given every right of the program but these."""
        return replace(self.ctx, role_code="manager", permissions=frozenset(PERMISSIONS) - set(rights))

    def closed(self, right: str, call):
        before = self.everything()
        with self.assertRaises(Forbidden) as e:
            call(self.without(right))
        self.assertEqual(e.exception.details.get("permission"), right)
        self.assertEqual(e.exception.code, "password_sign_in_required" if right in PASSWORD_SESSION_PERMISSIONS else "approval_required")
        after = self.everything()
        self.assertEqual([n for n in before if before[n] != after[n]], [], "a closed door let something through")


class TestEveryDoor(Case):
    def test_each_is_closed_without_its_right(self):
        for right, what, call in DOORS:
            with self.subTest(what, right=right):
                self.closed(right, lambda c: call(self, c))


class TestDoorsThatOpenOnSomethingReal(Case):
    """These ask for the right only once they know what is in front of them."""

    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        self.new = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic with no price"})

    def draft(self, item, no, price=4000):
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": no}, None)
        self.p.add_line(self.ctx, i, {"item_id": item, "qty": 2, "unit_net_price": 3000, "public_price": price, "batch_no": no, "expiry_date": LATER}, None)
        return i

    def approve(self, ctx, i, mode=None):
        review = self.p.price_review(self.ctx, i)
        return self.p.approve(ctx, i, self.p.get(self.ctx, i)["invoice"]["version"], price_token=review["token"], require_price_review=True,
                              price_decisions={c["item_id"]: {"mode": mode} for c in review["changes"]})

    def test_an_invoice_that_is_cancelled(self):
        """His own draft with the right to enter; what was approved and stands on the shelf with a right of its own."""
        i = self.draft(self.pan, "S-1")
        self.closed("purchases.edit", lambda c: self.p.cancel(c, i, "سبب مكتوب", None))
        self.approve(self.ctx, i)
        self.closed("purchases.cancel", lambda c: self.p.cancel(c, i, "سبب مكتوب", None))
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.pan)["total_qty"], 4)

    def test_an_invoice_that_writes_a_price(self):
        """The first price an item ever has, and the price of the boxes that stand on the shelf already."""
        first = self.draft(self.new, "S-1")
        self.closed("items.price", lambda c: self.approve(c, first))
        self.approve(self.ctx, self.draft(self.pan, "S-2"))
        dearer = self.draft(self.pan, "S-3", price=4400)
        self.closed("items.price", lambda c: self.approve(c, dearer, "all"))
        self.approve(self.without("items.price"), dearer, "keep")           # leaving them as they are asks for nothing
        self.assertEqual(cat.get_item(self.db, self.ctx, self.pan)["public_price"], 4000)

    def sold(self, by=None):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "L1", LATER, public_price=4000)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=4, batch_id=lot, movement_type="opening", unit_cost=Decimal("15"))
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, self.pan, packs=1)
        d = self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})
        if by:
            with self.db.transaction():
                self.db.execute("UPDATE sales SET created_by=? WHERE id=?", (by, sid))
        return sid, {d["lines"][0]["id"]: 1}

    def test_an_exchange_of_what_a_colleague_sold(self):
        colleague = people.add_user(self.db, self.ctx, username="colleague", full_name="زميل", password="Staff-Pass-2026", role_code="assistant")
        sid, lines = self.sold(by=colleague)
        new = self.s.create(self.ctx)
        self.closed("sales.return_others", lambda c: self.s.exchange(c, sid, lines, new, refund_method="cash", reason="تغيير"))

    def test_a_receipt_that_opens_the_drawer(self):
        sid, _ = self.sold()
        self.closed("sales.create", lambda c: printing.print_receipt(self.db, c, sid, open_drawer=True, target="none"))


class TestAnOldInvoiceComesBackLate(Refusals, OldInvoice):
    def test_after_the_days_of_a_return(self):
        """An invoice of the old program from longer ago than the days a return is taken in: the right to a late return is asked for it too."""
        may = replace(self.ctx, role_code="pharmacist", permissions=frozenset(PERMISSIONS) - {"sales.return_late"})
        before = self.everything()
        with self.assertRaises(Forbidden) as e:
            self.ret({"2": 7}, ctx=may)
        self.assertEqual(e.exception.details["permission"], "sales.return_late")
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.ret({"2": 7})["refund"], 3500)


class TestWhatIsTheOwnersAlone(Case):
    """A manager may be given every right in the table, and still these are not his."""

    def test_the_switches_of_money_and_stock(self):
        for what, call in (("a box that shows a month only", lambda c: expiry_rules.set_month_only(self.db, c, True)),
                           ("the hospital's store", lambda c: hospital_store.set_enabled(self.db, c, True)),
                           ("the hospital's line in the claim", lambda c: hikma_claim.set_counter_line(self.db, c, True)),
                           ("a whole box is always kept", lambda c: purchase_plan.set_keep_box(self.db, c, enabled=True)),
                           ("the suppliers' lists", lambda c: supplier_lists.set_enabled(self.db, c, True)),
                           ("the messages of the shortage book", lambda c: shortage_book.set_chat_enabled(self.db, c, True)),
                           ("which PC holds the pharmacy", lambda c: data_home.confirm(self.db, c))):
            with self.subTest(what):
                before = self.everything()
                with self.assertRaises(Forbidden) as e:
                    call(self.without())
                self.assertNotIn("permission", e.exception.details)          # no box to type a PIN in: nobody lends this
                self.assertEqual(self.everything(), before)

    def test_his_password_and_his_pin(self):
        for what, call in (("password", lambda c: people.reset_password(self.db, c, self.ctx.user_id, "Another-Pass-2026")),
                           ("pin", lambda c: people.set_pin(self.db, c, self.ctx.user_id, "7391"))):
            with self.subTest(what):
                before = self.everything()
                with self.assertRaises(Forbidden) as e:
                    call(replace(self.without(), user_id="somebody-else"))
                self.assertEqual(e.exception.code, "owner_locked")
                self.assertEqual(self.everything(), before)


class TestAtTheAddress(Case):
    """Rights that are asked by the address itself, by a person who signed in with his password."""

    def setUp(self):
        super().setUp()
        self.uid = people.add_user(self.db, self.ctx, username="mgr", full_name="مدير", password="Manager-Pass-2026", role_code="manager")
        for right in PERMISSIONS:
            if right != "users.manage":          # the one right that is never given
                people.set_exception(self.db, self.ctx, self.uid, right, "grant")
        self.m = TestClient(self.app)
        self.http_login("mgr", "Manager-Pass-2026", client=self.m)

    def ask(self, method, path, **more):
        return self.m.request(method, path, headers=H, **more)

    def test_each_is_closed_without_its_right(self):
        file = {"file": ("x.csv", b"name\nx\n", "text/csv")}
        for right, method, path, more in (
                ("sales.read", "POST", "/api/cash/movements", {"json": {"amount": 100, "kind": "expense", "note": "x"}}),
                ("sales.totals", "GET", "/api/settings/hikma-claim", {}),
                ("sales.totals", "GET", "/api/settings/hikma-claim/counter-line", {}),
                ("items.read", "GET", f"/labels?items={self.pan}:1", {}),
                ("items.import", "POST", "/api/imports", {"files": file, "data": {"background": "1"}}),
                ("costs.read", "POST", "/api/procurement/deadstock", {"files": file})):
            with self.subTest(path, right=right):
                people.set_exception(self.db, self.ctx, self.uid, right, "deny")
                r = self.ask(method, path, **more)
                people.set_exception(self.db, self.ctx, self.uid, right, "grant")
                self.assertEqual(r.status_code, 403, r.text)
                self.assertEqual(r.json()["error"]["details"]["permission"], right)
        r = self.ask("GET", "/api/settings/staff-ui?all=1")                  # the strips of everybody: who manages the people
        self.assertEqual((r.status_code, r.json()["error"]["details"]["permission"]), (403, "users.manage"))

    def test_the_rules_of_a_refund_are_the_owners(self):
        self.assertEqual(self.ask("GET", "/api/settings/sales").status_code, 200)
        for change in ({"refund_allocation": "sale"}, {"refund_order": ["cash", "card", "transfer", "credit"]}):
            with self.subTest(change=change):
                before = self.everything()
                r = self.ask("PUT", "/api/settings/sales", json=change)
                self.assertEqual((r.status_code, r.json()["error"]["message"]), (403, "إعدادات رد المدفوعات للمالك فقط"))
                after = self.everything()
                self.assertEqual([n for n in before if before[n] != after[n] and n != "sessions"], [])
