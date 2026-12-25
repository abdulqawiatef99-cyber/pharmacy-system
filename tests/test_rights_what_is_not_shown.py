"""What a person without a right does not see. The program asks «may he see this?» in 217 places; in 56 of them, on 24/12/2026, no test had
ever asked for somebody who may not: the cost, the drawer's figure, a hidden item's name, the shelf's balance. An edit that lost the question
would have passed every test.

Each is asked twice here, by who has the right and by who has every right but that one. Synthetic data only."""
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import alternatives, service as cat
from app.core import people
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.finance import money
from app.inventory import expired_bulk, hospital_store, service as inv
from app.inventory.counting import Counting
from app.procurement import clearance, demand, returns
from app.reports import deadstock_program, distribution, invoices, owner as owner_reports, service as reports
from app.sales import channels
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.helpers import today
from tests.test_rights_every_door import LATER, Case

HIDDEN = "Synthetic hidden 10TAB"


class Shown(Case):
    """Item pan: ten strips at 15.00 in one lot, two of them sold. A hidden item: five in stock, one sold. One approved purchase invoice."""

    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)
        self.hid = cat.create_item(self.db, self.ctx, {"name_en": HIDDEN, "public_price": 3000}, barcodes=["6221000000017"])
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": "S-1"}, None)
        for item, qty in ((self.pan, 5), (self.hid, 5)):
            self.p.add_line(self.ctx, i, {"item_id": item, "qty": qty, "unit_net_price": 3000 if item == self.pan else 2000, "public_price": 4000 if item == self.pan else 3000,
                                          "tax_amount": 100, "batch_no": "L1", "expiry_date": LATER}, None)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        self.bought = i
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.hid,))
        self.sale = self.sell(self.pan, self.hid)

    def sell(self, *items):
        sid = self.s.create(self.ctx)
        for item in items:
            d = self.s.add_line(self.ctx, sid, item, packs=1)
        return self.s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})

    def names(self, answer) -> bool:
        return HIDDEN in json.dumps(answer, ensure_ascii=False, default=str)


class TestTheFigures(Shown):
    def test_what_a_supplier_was_paid(self):
        """Who gives goods back sees how many; at what price is for who reads costs or pays the suppliers."""
        line = returns.from_invoice(self.db, self.ctx, self.sup, "S-1")["lines"][0]
        r = returns.create_from_invoice(self.db, self.ctx, self.sup, self.bought, [{"purchase_line_id": line["id"], "paid_units": 2, "reason": "damaged"}])
        prices = {"unit_net_price", "tax_amount", "line_total", "amount", "invoice_adjustment"}
        for off, sees in (((), True), (("costs.read",), True), (("suppliers.pay",), True), (("costs.read", "suppliers.pay"), False)):
            c = self.without(*off)
            with self.subTest(without=off):
                for x in returns.from_invoice(self.db, c, self.sup, "S-1")["lines"]:
                    self.assertEqual(prices & x.keys(), prices if sees else set())
                    self.assertIn("paid_units", x)
                back = returns.get(self.db, c, r["id"])
                self.assertEqual({"total", "tax_total"} & back.keys(), {"total", "tax_total"} if sees else set())
                for x in back["lines"]:
                    self.assertEqual({"unit_value", "tax_value"} & x.keys(), {"unit_value", "tax_value"} if sees else set())
                self.assertEqual(["total" in x for x in returns.invoices_for(self.db, c, self.sup)], [sees])

    def test_what_a_count_is_worth(self):
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد")
        cnt.record(self.ctx, sid, item_id=self.pan, qty=6)
        for off, sees in (((), True), (("costs.read",), False)):
            c = self.without(*off)
            with self.subTest(without=off):
                got, check = cnt.variances(c, sid), cnt.precheck(c, sid)
                self.assertEqual((got["lines"][0]["difference"], got["lines"][0]["value"], got["lines"][0]["value_piasters"]),
                                 (-2, "-30.20", -3020) if sees else (-2, None, None))
                self.assertEqual([got["summary"][k] for k in ("shortage_value_piasters", "adjustment_value_piasters")], [3020, -3020] if sees else [None, None])
                self.assertEqual((check["summary"]["values_visible"], "values_hidden" in [w["code"] for w in check["warnings"]]), (sees, not sees))

    def test_what_the_expired_cost(self):
        expired_bulk.set_enabled(self.db, self.ctx, True)
        old = (local_today() - timedelta(days=30)).isoformat()
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "OLD", old)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=2, batch_id=lot, movement_type="opening", unit_cost=Decimal("15.50"))
        lines = [{"batch_id": lot, "qty": 2}]
        self.assertEqual(expired_bulk.preview(self.db, self.ctx, lines, "منتهي ومعدود")["value_cost"], 3036)
        hidden = expired_bulk.preview(self.db, self.without("costs.read"), lines, "منتهي ومعدود")
        self.assertEqual((hidden["with_cost"], "value_cost" in hidden, "no_cost_lots" in hidden, hidden["units"]), (False, False, False, 2))

    def test_what_the_hospitals_goods_cost(self):
        hospital_store.set_enabled(self.db, self.ctx, True)
        hospital_store.post_opening(self.db, self.ctx, [{"item_id": self.pan, "units": 6, "expiry_date": LATER, "batch_no": "H1", "unit_cost": "12"}], "manual-of-this-test")
        got = hospital_store.stock(self.db, self.ctx)
        self.assertEqual((got["value"], got["rows"][0]["value"]), (7200, 7200))
        got = hospital_store.stock(self.db, self.without("costs.read"))
        self.assertEqual((got["value"], "value" in got["rows"][0], got["units"]), (None, False, 6))

    def test_what_does_not_sell_is_worth(self):
        for off, sees in (((), True), (("costs.read",), False)):
            got = deadstock_program.report(self.db, self.without(*off))
            self.assertEqual((got["show_cost"], "value_cost" in got), (sees, sees))

    def test_the_lowest_price_a_line_may_have(self):
        """A price below the cost is refused to both; only who reads costs is told where the cost stands."""
        sid = self.s.create(self.ctx)
        line = self.s.add_line(self.ctx, sid, self.pan, packs=1)["lines"][0]["id"]
        for off, sees in (((), True), (("costs.read",), False)):
            with self.subTest(without=off), self.assertRaises(ValidationFailed) as e:
                self.s.update_line(self.without(*off), sid, line, price=1000)
            self.assertEqual((e.exception.code, "least_price" in e.exception.details), ("below_cost", sees))

    def test_what_the_drawer_holds(self):
        """An amount bigger than the drawer is refused to both; only who may know the drawer's figure is told what is in it."""
        for off, sees in (((), True), (("cash.see_expected",), False)):
            with self.subTest(without=off), self.assertRaises(Conflict) as e:
                money.drawer_check(self.db, self.without(*off), 10 ** 6)
            self.assertEqual((e.exception.code, "balance" in e.exception.details), ("drawer_negative", sees))

    def test_where_a_card_is_paid_into(self):
        channels.save(self.db, self.ctx, {"name": "بنك تجربة", "kind": "card"})
        self.assertTrue(all("account" in x for x in channels.listing(self.db, self.ctx)))
        rows = channels.listing(self.db, self.without("cash.see_expected"))
        self.assertTrue(rows and not any("account" in x for x in rows))

    def test_how_a_colleague_closed_and_how_long_he_stayed(self):
        day = today()
        with self.db.transaction():
            self.db.execute("INSERT INTO attendance (id, org_id, user_id, day, check_in, check_out) VALUES ('a1',?,?,?,?,?)",
                            (self.ctx.org_id, self.ctx.user_id, day, f"{day}T09:00:00", f"{day}T17:00:00"))
        figures = {"difference", "short_n", "small"}
        for off, cash, hours in (((), True, 8.0), (("cash.see_expected",), False, 8.0), (("payroll.manage",), True, 8.0), (("payroll.manage", "users.manage"), True, None)):
            with self.subTest(without=off):
                got = owner_reports.staff_performance(self.db, self.without(*off), day, day)
                self.assertEqual((figures & got["rows"][0].keys(), got["see_cash"], got["rows"][0]["hours"]), (figures if cash else set(), cash, hours))


class TestAHiddenItem(Shown):
    """The owner hides an item from his people: no list, no report and no scan gives its name away."""

    def test_its_name(self):
        cnt = Counting(self.db)
        with self.db.transaction():
            self.db.execute("UPDATE items SET location='رف 1' WHERE id IN (?,?)", (self.pan, self.hid))
        full, place, some = (cnt.create(self.ctx, title="جرد", scope=s, locations=["رف 1"] if s == "location" else None,
                                        item_ids=[self.pan, self.hid] if s == "items" else None) for s in ("full", "location", "items"))
        for sid in (full, place, some):
            cnt.record(self.ctx, sid, item_id=self.pan, qty=8)          # so that the hidden one is the next
        for what, ask in (
                ("the list of a full count", lambda c: cnt.progress(c, full)), ("the list of a place", lambda c: cnt.progress(c, place)),
                ("the list of a chosen count", lambda c: cnt.progress(c, some)),
                ("the next to count", lambda c: [cnt.next_uncounted(c, s) for s in (full, place, some)]),
                ("a scan on a purchase invoice", lambda c: self.p.scan_item(c, self.draft(), "6221000000017")),
                ("the lots for an offer", lambda c: clearance._lots(self.db, c, local_today())),
                ("the report of the invoices", lambda c: invoices.report(self.db, c, date_from=f"{today()}T00:00", date_to=f"{today()}T23:59", with_lines=True)),
                ("the quick list of the counter", lambda c: alternatives.quick_items(self.db, c))):
            with self.subTest(what):
                self.assertTrue(self.names(ask(self.ctx)), "who may see it does not")
                self.assertFalse(self.names(ask(self.without("items.hidden"))), "it was named")

    def draft(self):
        return self.p.create_manual(self.ctx, supplier_id=self.sup)

    def test_it_is_not_counted_either(self):
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.pan, self.hid])
        self.assertEqual([cnt.progress(c, sid)["total"] for c in (self.ctx, self.without("items.hidden"))], [2, 1])
        self.assertEqual([distribution.distribution(self.db, c)["totals"]["items"] for c in (self.ctx, self.without("items.hidden"))], [2, 1])

    def test_it_is_not_offered(self):
        """Not its lots, and not its name in the words of a refusal: five boxes asked of the four that stand there."""
        blind, five = self.without("items.hidden"), [{"item_id": self.hid, "batch": self.lot_of(self.hid), "packs": 5, "discount_bp": 1000}]
        self.assertEqual(len(clearance.item_lines(self.db, self.ctx, self.hid)["rows"]), 1)
        with self.assertRaises(NotFound):
            clearance.item_lines(self.db, blind, self.hid)
        with self.assertRaises(ValidationFailed) as e:
            clearance.price(self.db, self.ctx, five)
        self.assertIn(HIDDEN, e.exception.message)
        with self.assertRaises(NotFound) as e:
            clearance.price(self.db, blind, five)
        self.assertNotIn(HIDDEN, e.exception.message)

    def lot_of(self, item):
        return self.db.one("SELECT id FROM batches WHERE item_id=?", (item,))["id"]


class TestTheShelf(Shown):
    def test_the_balance(self):
        """Who may not read the stock buys and sells, and is not told what the shelf holds."""
        blind, draft, sale = self.without("inventory.read"), self.p.create_manual(self.ctx, supplier_id=self.sup), self.s.create(self.ctx)
        self.p.add_line(self.ctx, draft, {"item_id": self.pan, "qty": 1, "unit_net_price": 3000, "batch_no": "L1", "expiry_date": LATER}, None)
        self.s.add_line(self.ctx, sale, self.pan, packs=1)
        cat.add_barcode(self.db, self.ctx, self.pan, "6221000000024")
        for what, ask, shows in (
                ("a purchase invoice", lambda c: self.p.get(c, draft)["lines"][0]["stock_qty"], 8),
                ("a scan on it", lambda c: self.p.scan_item(c, draft, "6221000000024")["items"][0].get("stock_qty"), 8),
                ("an open sale", lambda c: self.s.get(c, sale)["lines"][0]["item"].get("stock"), 8),
                ("the quick list of the counter", lambda c: {x["id"]: x.get("stock_qty") for x in alternatives.quick_items(self.db, c)["items"]}[self.pan], 8)):
            with self.subTest(what):
                self.assertEqual((ask(self.ctx), ask(blind)), (shows, None))

    def test_the_expired_on_the_first_screen(self):
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.pan, "OLD", (local_today() - timedelta(days=30)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=2, batch_id=lot, movement_type="opening")
        told = ["انتهت صلاحيتها" in " ".join(a["text"] for a in reports.home(self.db, c)["alerts"]) for c in (self.ctx, self.without("inventory.read"))]
        self.assertEqual(told, [True, False])

    def test_what_sells_is_the_buyers_knowledge(self):
        self.assertEqual(demand.sold_on(self.db, self.ctx)[self.pan], 1)
        self.assertEqual(demand.sold_on(self.db, self.without("purchases.read")), {})


class TestAColleaguesInvoice(Shown):
    def test_its_one_line_is_for_who_reads_invoices(self):
        """Another person's invoice is found by its number as one line, who and when; who may not read invoices finds nothing."""
        uid = people.add_user(self.db, self.ctx, username="colleague", full_name="زميل", password="Staff-Pass-2026", role_code="assistant")
        def ask(*off):
            return self.s._colleague_stub(replace(self.without(*off), user_id=uid), self.sale["id"])
        self.assertEqual(ask("sales.totals")["sale_no"], self.sale["sale_no"])
        self.assertIsNone(ask("sales.totals", "sales.read"))
