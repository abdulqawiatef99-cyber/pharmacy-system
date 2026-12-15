"""M-040: a hidden item stays hidden from staff without «رؤية وبيع الأصناف المخفية» (items.hidden) everywhere,
not only on the item card: the order suggestion, stock health, the purchase plan, the smart order, the shortage
list, the item's movements and branch stock, an offer check, and recording it in a stocktake.

The owner (who holds items.hidden) still sees it on every one of them. Synthetic data only."""
import json
from datetime import timedelta
from decimal import Decimal

from app.catalog import card, service as cat
from app.core import accounts
from app.core.errors import NotFound
from app.inventory import service as inv
from app.inventory.counting import Counting
from dataclasses import replace

from app.procurement import purchase_plan, smart_order, suppliers
from app.procurement.service import Procurement
from app.sales.service import local_today
from tests.helpers import DBTestCase

NAME = "HIDDENDRUG 10mg 10 tab"


class _HiddenItemCase(DBTestCase):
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



class HiddenItemForStaff(_HiddenItemCase):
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


class HiddenItemOnTheOrderScreen(_HiddenItemCase):
    """Independent review of #779 (P2-1): the order screen itself (saved list, decision, recorded orders) masks a
    hidden item's name for staff and keeps its line, so a list saved back from their screen loses nothing."""
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")

    def lines(self, view):
        return {k: v["label"] for k, v in view["lines"].items()}

    def test_the_saved_list_and_its_decision(self):
        purchase_plan.save_draft(self.db, self.ctx, {self.i: {"packs": 2}, self.shown: {"packs": 1}})
        purchase_plan.approve_draft(self.db, self.ctx)
        staff = purchase_plan.get_draft(self.db, self.a)
        self.assertEqual(self.lines(staff), {self.i: purchase_plan.HIDDEN_LABEL, self.shown: "SHOWNDRUG 5mg 10 tab"})
        self.assertEqual({ln["item_id"]: ln["label"] for ln in staff["approved"]["lines"]},
                         {self.i: purchase_plan.HIDDEN_LABEL, self.shown: "SHOWNDRUG 5mg 10 tab"})
        self.assertNotIn(NAME, str(staff))
        self.assertFalse(staff["changed_since_approval"])
        owner = purchase_plan.get_draft(self.db, self.ctx)
        self.assertEqual(self.lines(owner)[self.i], NAME)
        self.assertIn(NAME, str(owner["approved"]))

    def test_the_name_at_the_supplier_is_masked_too_and_kept(self):
        # Codex P2 on #779: the item's name at the supplier is a name of the item as well
        purchase_plan.save_draft(self.db, self.ctx, {self.i: {"packs": 2, "supplier_name": "HIDDEN DRUG TAB"}})
        purchase_plan.approve_draft(self.db, self.ctx)
        staff = purchase_plan.get_draft(self.db, self.a)
        self.assertNotIn("HIDDEN DRUG TAB", json.dumps(staff, ensure_ascii=False))
        purchase_plan.save_draft(self.db, self.a, staff["lines"], based_on=staff["rev"])      # sent back as shown
        self.assertEqual(purchase_plan.get_draft(self.db, self.ctx)["lines"][self.i]["supplier_name"], "HIDDEN DRUG TAB")

    def test_staff_save_keeps_the_hidden_line_but_cannot_add_one(self):
        purchase_plan.save_draft(self.db, self.ctx, {self.i: {"packs": 2}})
        rev = purchase_plan.get_draft(self.db, self.a)["rev"]
        # the staff screen sends the list back as it got it, plus an ordinary item
        purchase_plan.save_draft(self.db, self.a, {self.i: {"packs": 2}, self.shown: {"packs": 3}}, based_on=rev)
        owner = purchase_plan.get_draft(self.db, self.ctx)
        self.assertEqual(self.lines(owner), {self.i: NAME, self.shown: "SHOWNDRUG 5mg 10 tab"})
        # a hidden item that was not on the list cannot be put on it by staff
        purchase_plan.save_draft(self.db, self.ctx, {self.shown: {"packs": 1}})
        with self.assertRaises(NotFound):
            purchase_plan.save_draft(self.db, self.a, {self.shown: {"packs": 1}, self.i: {"packs": 1}})
        self.assertEqual(list(purchase_plan.get_draft(self.db, self.ctx)["lines"]), [self.shown])

    def test_recorded_orders_and_their_deliveries(self):
        o = purchase_plan.create_order(self.db, self.ctx, supplier_id=self.sup,
                                       lines=[{"item_id": self.i, "packs": 2}, {"item_id": self.shown, "packs": 1}])
        self.assertIn(NAME, str(o))
        staff = purchase_plan.list_orders(self.db, self.a)
        self.assertEqual({ln["item_id"]: ln["label"] for ln in staff[0]["lines"]},
                         {self.i: purchase_plan.HIDDEN_LABEL, self.shown: "SHOWNDRUG 5mg 10 tab"})
        for r in (purchase_plan.set_line(self.db, self.a, o["id"], self.i, status="arrived"),
                  purchase_plan.add_receipt(self.db, self.a, o["id"], self.shown, packs=1)):
            self.assertNotIn(NAME, str(r))
        self.assertIn(NAME, str(purchase_plan.list_orders(self.db, self.ctx)))

    def test_supplier_costs_shortage_note_and_count_report(self):
        costs = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertFalse(costs.can("items.hidden"))
        with self.assertRaises(NotFound):
            Procurement(self.db).supplier_costs(costs, self.i)
        Procurement(self.db).supplier_costs(self.ctx, self.i)
        with self.assertRaises(NotFound):                               # items.write without items.hidden
            suppliers.set_shortage_note(self.db, costs, self.i, "اطلب ٢")
        suppliers.set_shortage_note(self.db, self.ctx, self.i, "اطلب ٢")
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد", scope="items", item_ids=[self.i, self.shown])
        cnt.record(self.ctx, sid, item_id=self.i, qty=4)                # the owner counts the hidden item
        staff_view = str(cnt.variances(replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"}), sid))
        self.assertNotIn(NAME, staff_view)
        self.assertIn(purchase_plan.HIDDEN_LABEL, staff_view)
        self.assertIn(NAME, str(cnt.variances(self.ctx, sid)))


class HiddenItemInTheSupplierMessageAndExcel(_HiddenItemCase):
    """Re-review of #779 (P2): the supplier message and the order's Excel file are built on the server from the item
    ids, so the masking on the order screen did not reach them: staff pressing either got the real name back."""
    def setUp(self):
        super().setUp()
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        self.order = [{"item_id": self.i, "packs": 2}, {"item_id": self.shown, "packs": 1}]

    def cells(self, ctx) -> list[str]:
        from io import BytesIO
        from openpyxl import load_workbook
        wb = load_workbook(BytesIO(purchase_plan.order_xlsx(self.db, ctx, [{"supplier_id": self.sup, "lines": self.order}])))
        return [str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]

    def test_the_message(self):
        staff = purchase_plan.message_draft(self.db, self.a, self.sup, self.order)
        self.assertNotIn("HIDDENDRUG", staff)
        self.assertIn(f"{purchase_plan.HIDDEN_LABEL} × 2 علبة", staff)       # the line stays, so nothing is lost
        self.assertIn("SHOWNDRUG 5mg 10 tab × 1 علبة", staff)
        self.assertIn(f"{NAME} × 2 علبة", purchase_plan.message_draft(self.db, self.ctx, self.sup, self.order))

    def test_the_excel_file(self):
        staff = self.cells(self.a)
        self.assertFalse([v for v in staff if "HIDDENDRUG" in v])
        self.assertIn(purchase_plan.HIDDEN_LABEL, staff)
        self.assertIn("SHOWNDRUG 5mg 10 tab", staff)
        self.assertIn(NAME, self.cells(self.ctx))

    def test_the_name_at_the_supplier_too(self):
        purchase_plan.remember_name(self.db, self.ctx, self.sup, self.i, "HIDDEN DRUG TAB")
        self.assertNotIn("HIDDEN DRUG TAB", purchase_plan.message_draft(self.db, self.a, self.sup, self.order))
        self.assertNotIn("HIDDEN DRUG TAB", self.cells(self.a))
        self.assertIn("HIDDEN DRUG TAB", purchase_plan.message_draft(self.db, self.ctx, self.sup, self.order))
