"""M-040: a hidden item stays hidden from staff without «رؤية وبيع الأصناف المخفية» (items.hidden) everywhere,
not only on the item card: the order suggestion, stock health, the purchase plan, the smart order, the shortage
list, the item's movements and branch stock, an offer check, and recording it in a stocktake.

The owner (who holds items.hidden) still sees it on every one of them. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import card, service as cat
from app.core import accounts
from app.core.errors import NotFound
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.procurement import purchase_plan, smart_order, suppliers
from app.procurement.service import Procurement
from app.sales.service import local_today
from tests.helpers import DBTestCase

NAME = "HIDDENDRUG 10mg 10 tab"


class HiddenItemForStaff(DBTestCase):
    def setUp(self):
        super().setUp()
        t = local_today()
        self.iso = lambda d: (t + timedelta(days=d)).isoformat()
        self.i = cat.create_item(self.db, self.ctx, {"name_en": NAME, "pack_size": 1, "public_price": 1000})
        self.shown = cat.create_item(self.db, self.ctx, {"name_en": "SHOWNDRUG 5mg 10 tab", "pack_size": 1,
                                                          "public_price": 1000})
        for item in (self.i, self.shown):
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, self.ctx, item, "N", self.iso(300))
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=5, batch_id=b, movement_type="opening",
                                  unit_cost=Decimal("2"))
                card.set_shortage(self.db, self.ctx, item, True)
        with self.db.transaction():
            self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (self.i,))
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        self.a = self.login("asst", "Assist-Pass-2026")
        self.assertFalse(self.a.can("items.hidden"))
        self.assertTrue(self.ctx.can("items.hidden"))

    def seen(self, value) -> tuple[bool, bool]:
        """(hidden item in it, ordinary item in it)."""
        s = str(value)
        return NAME in s or self.i in s, "SHOWNDRUG" in s

    def both(self, read):
        """Staff: the hidden item is out, the ordinary one stays. Owner: both."""
        self.assertEqual(self.seen(read(self.a)), (False, True))
        self.assertEqual(self.seen(read(self.ctx)), (True, True))

    def test_order_suggestion(self):
        self.both(lambda c: Procurement(self.db).suggest(c, only_needed=False))

    def test_stock_health(self):
        self.both(lambda c: Procurement(self.db).stock_health(c))

    def test_purchase_plan(self):
        self.both(lambda c: purchase_plan.plan(self.db, c, scope="all"))

    def test_smart_order(self):
        self.both(lambda c: smart_order.smart_order(self.db, c, scope="all"))

    def test_shortages(self):
        self.both(lambda c: suppliers.shortages(self.db, c))

    def test_movements_and_branch_stock(self):
        for read in (lambda c: card.movements(self.db, c, self.i, self.iso(-1), self.iso(1)),
                     lambda c: card.branch_stock(self.db, c, self.i)):
            with self.assertRaises(NotFound):
                read(self.a)
            self.assertTrue(self.seen(read(self.ctx))[0])
        self.assertTrue(self.seen(card.branch_stock(self.db, self.a, self.shown))[1])

    def test_offer_check(self):
        with self.assertRaises(NotFound):
            Procurement(self.db).evaluate_offer(self.a, self.i, packs=1, discount_bp=1000)
        Procurement(self.db).evaluate_offer(self.ctx, self.i, packs=1, discount_bp=1000)

    def test_stocktake_record(self):
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i, self.shown])
        with self.assertRaises(NotFound):
            cnt.record(self.a, sid, item_id=self.i, qty=5)
        cnt.record(self.a, sid, item_id=self.shown, qty=5)              # the ordinary item is still counted
        cnt.record(self.ctx, sid, item_id=self.i, qty=5)                # the owner counts the hidden one
