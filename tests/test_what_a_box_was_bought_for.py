"""What a supplier is asked to give back for a box is what he himself was paid for that box, on an invoice that still stands. The conditions of
that question were taken out one at a time on 24/12/2026 (of this supplier's invoice, that is approved, of this item, of this branch…) and no
test that was asked noticed. One lot here was bought from two suppliers at two prices, once more on an invoice that was cancelled, and in
another branch; a second item stands beside it. Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app import config
from app.catalog import service as cat
from app.core.clock import local_today
from app.inventory import service as inv
from app.procurement import returns, suppliers
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

LATER = (local_today() + timedelta(days=700)).isoformat()


class TestWhatABoxWasBoughtFor(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "up"))
        self.first, self.second, self.third = (cat.create_supplier(self.db, self.ctx, name=n, supplier_type="company") for n in ("مورد أول", "مورد تاني", "مورد تالت"))
        self.item, self.beside = (cat.create_item(self.db, self.ctx, {"name_en": n, "pack_size": 2, "public_price": 6000}) for n in ("Aurexin 20TAB", "Belvotram 40CAP"))
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES ('br2', ?, 'فرع تاني')", (self.ctx.org_id,))
        self.no = 0
        self.buy(self.first, 3000)                       # 15.00 a strip
        self.buy(self.second, 2600)                      # 13.00
        self.buy(self.first, 800, item=self.beside)

    def buy(self, supplier, net, item=None, ctx=None, day=None) -> str:
        self.no += 1
        ctx = ctx or self.ctx
        i = self.p.create_manual(ctx, supplier_id=supplier)
        self.p.update_header(ctx, i, {"invoice_no": str(self.no), **({"invoice_date": day} if day else {})}, None)
        self.p.add_line(ctx, i, {"item_id": item or self.item, "qty": 3, "unit_net_price": net, "public_price": 6000, "batch_no": "L1", "expiry_date": LATER}, None)
        self.p.approve(ctx, i, self.p.get(ctx, i)["invoice"]["version"])
        return i

    def cancel(self, i):
        self.p.cancel(self.ctx, i, "فاتورة مكررة", self.p.get(self.ctx, i)["invoice"]["version"])

    def asked(self) -> tuple:
        """What a strip of the lot is worth to the first supplier, to the second, to one who never sold it, and before one is chosen."""
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='L1'", (self.item,))["id"]
        return tuple(returns.suggest_value(self.db, self.ctx, self.item, lot, s) for s in (self.first, self.second, self.third, None))

    def test_each_supplier_his_own_price(self):
        """Who never sold it, and nobody, are asked the lowest that was paid: never more than somebody got."""
        self.assertEqual(self.asked(), (1500, 1300, 1300, 1300))

    def test_an_invoice_that_was_cancelled_says_nothing(self):
        for net in (4400, 1000):                         # dearer than the one that stands, and cheaper than any
            self.cancel(self.buy(self.first, net))
        self.assertEqual(self.asked(), (1500, 1300, 1300, 1300))

    def test_the_last_that_stands(self):
        self.buy(self.first, 3400)
        self.assertEqual(self.asked(), (1700, 1300, 1300, 1300))

    def test_another_branch_and_what_was_not_bought(self):
        """Another branch bought it for less. Strips found on the shelf, and a strip that came back from a customer, have a cost and no supplier."""
        self.buy(self.first, 600, ctx=replace(self.ctx, branch_id="br2"))
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='L1'", (self.item,))["id"]
        with self.db.transaction():
            for kind in ("adjustment", "sale_return"):
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=1, batch_id=lot, movement_type=kind, unit_cost=Decimal("2"))
        self.assertEqual(self.asked(), (1500, 1300, 1300, 1300))

    def test_a_supplier_in_the_list(self):
        """His last invoice is the last that stands, not a draft of tomorrow nor a cancelled one, and not his neighbour's."""
        days = [(local_today() - timedelta(days=d)).isoformat() for d in (9, 5, 2)]
        self.buy(self.third, 3000, day=days[0])
        self.cancel(self.buy(self.third, 3000, day=days[1]))
        self.p.update_header(self.ctx, self.p.create_manual(self.ctx, supplier_id=self.third), {"invoice_no": "77", "invoice_date": days[2]}, None)
        self.assertEqual({r["name"]: r["last_invoice"] for r in suppliers.listing(self.db, self.ctx)}["مورد تالت"], days[0])

    def test_the_returns_of_a_day(self):
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='L1'", (self.item,))["id"]
        today, before = local_today().isoformat(), (local_today() - timedelta(days=3)).isoformat()
        for units in (2, 4):
            returns.create(self.db, self.ctx, self.first, [{"item_id": self.item, "batch_id": lot, "qty_base": units, "reason": "damaged"}])
        with self.db.transaction():
            self.db.execute("UPDATE supplier_returns SET created_at=? WHERE return_no=1", (f"{before}T10:00:00.000Z",))
        for days, totals in (((today, today), [6000]), ((before, before), [3000]), ((before, today), [6000, 3000])):
            with self.subTest(days):
                self.assertEqual([r["total"] for r in returns.listing(self.db, self.ctx, *days)["rows"]], totals)
