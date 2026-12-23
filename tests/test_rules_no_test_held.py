"""Rules of the money, the stock and the permissions that no test held (full review of 22/12/2026, area 6).

One small mistake at a time was put into that code, 150 of them chosen at random: 109 were noticed. Of the other 41 most change
nothing anybody can see; these are the ones that mattered. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.procurement import returns
from app.purchasing.service import Purchasing
from app.sales import contracts, customers, service as sales
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.test_api import APICase


class Case(APICase):
    def setUp(self):
        super().setUp()
        self.s, self.p = Sales(self.db), Purchasing(self.db, self.s)
        self.supplier = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        self.later = (local_today() + timedelta(days=400)).isoformat()

    def item(self, name="Synthetic 10TAB", price=10000, packs=20, **more):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": price, "pack_size": 1, **more})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, it, "L1", self.later, public_price=price)
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=packs, batch_id=lot, movement_type="opening", unit_cost=Decimal("50"))
        return it

    def buy(self, **line):
        i = self.p.create_manual(self.ctx, supplier_id=self.supplier)
        self.p.update_header(self.ctx, i, {"invoice_no": f"S-{i[-6:]}"}, None)
        self.p.add_line(self.ctx, i, line, None)
        self.p.update_header(self.ctx, i, {"declared_total": self.p.get(self.ctx, i)["invoice"]["computed_total"]}, None)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        return i


class TestAnApprovedInvoice(Case):
    def test_it_teaches_the_barcode_printed_on_it(self):
        it = self.item()
        self.buy(item_id=it, qty=1, public_price=10000, discount_bp=2000, raw_barcode="6221234567890", batch_no="N1", expiry_date=self.later)
        found = self.db.all("SELECT item_id FROM item_barcodes WHERE org_id=? AND barcode='6221234567890'", (self.ctx.org_id,))
        self.assertEqual([r["item_id"] for r in found], [it])


class TestASale(Case):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 0)

    def test_a_return_of_more_than_the_newest_lot_goes_on_to_the_one_before(self):
        kept = {"old": 5, "new": 2}
        sales._take([{"id": "old", "rid": 1}, {"id": "new", "rid": 2}], kept, 3)
        self.assertEqual(kept, {"old": 4, "new": 0})

    def test_the_contract_of_today_never_touches_a_finished_sale(self):
        kid = contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 1000, "discount_imported_bp": 1000})[0]["id"]
        cust = self.s.create_customer(self.ctx, name="عميل تعاقد", credit_limit=100000)
        contracts.link_customer(self.db, self.ctx, cust, kid)
        sid = self.s.create(self.ctx, cust)
        total = self.s.add_line(self.ctx, sid, self.item(), units=2)["total"]
        self.s.complete(self.ctx, sid, on_credit=total, safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})
        before = [tuple(r) for r in self.db.all("SELECT discount_bp, discount_source, line_total FROM sale_lines WHERE sale_id=?", (sid,))]
        contracts.save(self.db, self.ctx, {"name": "تعاقد", "discount_local_bp": 2000, "discount_imported_bp": 2000}, kid)
        self.assertFalse(self.s._reprice_contract(self.ctx, sid))
        self.assertEqual([tuple(r) for r in self.db.all("SELECT discount_bp, discount_source, line_total FROM sale_lines WHERE sale_id=?", (sid,))], before)

    def test_a_discount_up_to_his_own_limit_is_his_and_not_the_approvers(self):
        it, seller = self.item(), replace(self.ctx, max_discount_bp=1000, approver_id="an-approver", approver_discount_bp=2000)
        sid = self.s.create(self.ctx)
        line = self.s.add_line(self.ctx, sid, it, units=1)["lines"][0]["id"]
        for bp, by in ((1000, None), (1100, "an-approver")):
            with self.subTest(bp=bp):
                self.s.update_line(seller, sid, line, discount_bp=bp)
                self.assertEqual(self.db.one("SELECT discount_approved_by a FROM sale_lines WHERE id=?", (line,))["a"], by)

    def test_a_sale_of_an_older_release_shows_the_prices_it_was_sold_at(self):
        """A pack split over two lots was 2 x 33.33 + 33.33 = 99.99 then, and is 100.00 now: its own page adds up to its own total."""
        it = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 30TAB", "public_price": 10000, "pack_size": 3})
        with self.db.transaction():
            for no, qty in (("A", 2), ("B", 1)):
                lot = inv.get_or_create_batch(self.db, self.ctx, it, no, self.later, public_price=10000)
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=qty, batch_id=lot, movement_type="opening", unit_cost=Decimal("20"))
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, it, packs=1)
        self.s.complete(self.ctx, sid, paid_cash=10000, safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})
        self.assertEqual(sum(p["gross"] for p in self.s.get(self.ctx, sid)["lines"][0]["official_prices"]), 10000)
        with self.db.transaction():
            self.db.execute("UPDATE sale_lines SET line_total=9999 WHERE sale_id=?", (sid,))
        self.assertEqual(sum(p["gross"] for p in self.s.get(self.ctx, sid)["lines"][0]["official_prices"]), 9999)


class TestWhoSeesWhat(Case):
    def test_the_totals_of_the_supplier_returns_for_whoever_pays_or_reads_costs(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO supplier_returns (id, org_id, branch_id, supplier_id, return_no, total, created_by) VALUES ('r1',?,?,?,1,5000,?)",
                            (self.ctx.org_id, self.ctx.branch_id, self.supplier, self.ctx.user_id))
        day = local_today().isoformat()
        for perms, sees in (({"suppliers.pay"}, True), ({"costs.read"}, True), (set(), False)):
            with self.subTest(perms=perms):
                got = returns.listing(self.db, replace(self.ctx, role_code="assistant", permissions=frozenset(perms | {"purchases.read"})), day, day)
                self.assertEqual((got["total"], "total" in got["rows"][0]), (5000 if sees else None, sees))

    def test_only_a_number_two_customers_share_is_listed(self):
        a, b, _ = (self.s.create_customer(self.ctx, name=n, phone=ph) for n, ph in (("أ", "01001234567"), ("ب", None), ("وحده", "01111111111")))
        with self.db.transaction():
            self.db.execute("UPDATE customers SET phone2='201001234567' WHERE id=?", (b,))
        self.assertEqual([(d["phone"], {c["id"] for c in d["customers"]}) for d in customers.phone_doubles(self.db, self.ctx)], [("01001234567", {a, b})])
