"""One balance everywhere (24/12/2026). «What can be sold» of an item is the pharmacy's own lots that are not past their last day: so the search,
the item's card, the purchase line and the till read it. Four other places counted for themselves and gave another figure for the same shelf:
the quick-sale buttons and the owner's «خلصوا» list counted the boxes that had expired, the customer's monthly list counted those and the
hospital's store too, and the shelf label took its expiry from them.

One item, a box of ten strips: 3 boxes good, 2 boxes past their date, 4 boxes of the hospital's store. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import alternatives, card, service as cat
from app.db import new_id
from app.inventory import service as inv
from app.printing import service as printing, settings as printer
from app.purchasing.service import Purchasing
from app.recalls.service import Recalls
from app.reports.owner_summary import shift_summary
from app.sales import customers
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.test_api import APICase

GOOD, PAST, HOSPITAL = 30, 20, 40


class TestOneBalance(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sales = Sales(self.db)
        CashDrawer(self.db).open(self.ctx, 0)
        self.day = local_today()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 10TAB", "pack_size": 10, "public_price": 5000})
        self.cust = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit) VALUES (?,?,?,0)", (self.cust, self.ctx.org_id, "عميل تجربة"))
            self.db.execute("UPDATE items SET quick_pin=1 WHERE id=?", (self.item,))
        self.lot("PAST", -1, PAST)
        self.lot("HOSP", 100, HOSPITAL, owner="hospital")
        self.lot("GOOD", 400, GOOD)

    def lot(self, no: str, days: int, units: int, owner: str = "pharmacy"):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, no, (self.day + timedelta(days=days)).isoformat(), public_price=5000)
            self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=units, batch_id=b, movement_type="opening", unit_cost=Decimal("3"))

    def sell(self, units: int):
        sid = self.sales.create(self.ctx, self.cust)
        d = self.sales.add_line(self.ctx, sid, self.item, units=units)
        self.sales.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "ok" for i in range(len(self.sales.safety_check(self.ctx, sid)))})

    def everywhere(self) -> dict:
        """The balance of the item, asked in every place that shows it as what can be sold."""
        self.sup = getattr(self, "sup", None) or cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        p = Purchasing(self.db, self.s)
        i = p.create_manual(self.ctx, supplier_id=self.sup)
        p.add_line(self.ctx, i, {"item_id": self.item, "qty": 1, "unit_net_price": 3000, "public_price": 5000}, None)
        customers.save_refill(self.db, self.ctx, self.cust, self.item, 10, 30)
        return {
            "the till": self.sales._held(self.ctx, self.ctx.branch_id, self.item)[0],
            "the search": self.c.get("/api/items?q=synthetic").json()[0]["stock_qty"],
            "the item's card": card.card(self.db, self.ctx, self.item)["stock_qty"],
            "a purchase line": p.get(self.ctx, i)["lines"][0]["stock_qty"],
            "the similar items": alternatives.rank(self.db, self.ctx, [{"id": self.item}])[0]["stock_qty"],
            "the quick-sale buttons": alternatives.quick_items(self.db, self.ctx)["items"][0]["stock_qty"],
            "the customer's medicines": customers.usual_items(self.db, self.ctx, self.cust)[0]["stock"],
            "the customer's monthly list": customers.profile(self.db, self.ctx, self.cust)["refills"][0]["stock"],
        }

    def test_the_same_figure_in_every_place(self):
        self.sell(10)
        seen = self.everywhere()
        self.assertEqual(seen, dict.fromkeys(seen, GOOD - 10))

    def test_nothing_left_to_sell_is_nothing_everywhere(self):
        """2 boxes past their date and the hospital's 4 are still in the store: neither can be sold to him."""
        self.sell(GOOD)
        seen = self.everywhere()
        self.assertEqual(seen, dict.fromkeys(seen, 0))
        refill = customers.profile(self.db, self.ctx, self.cust)["refills"][0]
        self.assertFalse(refill["in_stock"])

    def test_a_box_on_its_last_day_is_still_sold(self):
        self.sell(GOOD - 5)
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=? WHERE item_id=? AND batch_no='GOOD'", (self.day.isoformat(), self.item))
        seen = self.everywhere()
        self.assertEqual(seen, dict.fromkeys(seen, 5))
        self.assertEqual(self.on_the_label(), self.day.strftime("%m/%y"))
        self.assertEqual(self.ran_out(), [])

    def test_a_lot_under_a_recall_is_not_offered_where_a_press_sells_it(self):
        """The till holds it. The button that sells one box, and the two lists that the sale is filled from, say what the till says."""
        self.sell(10)
        r = Recalls(self.db)
        r.add_notice(self.ctx, title="نشرة تجربة", items=[{"product_name": "Synthetic 10TAB", "batch_numbers": ["GOOD"], "action": "recall"}])
        r.decide(self.ctx, self.db.one("SELECT id FROM recall_matches")["id"], "confirmed", None)
        seen = self.everywhere()
        self.assertEqual({k: seen[k] for k in ("the till", "the quick-sale buttons", "the customer's medicines", "the customer's monthly list")},
                         dict.fromkeys(("the till", "the quick-sale buttons", "the customer's medicines", "the customer's monthly list"), 0))

    def test_what_ran_out_is_in_the_owners_list(self):
        self.sell(GOOD)
        self.assertEqual(self.ran_out(), ["Synthetic 10TAB"])

    def test_what_did_not_run_out_is_not(self):
        self.sell(GOOD - 1)
        self.assertEqual(self.ran_out(), [])

    def test_what_only_the_hospitals_store_sells_never_ran_out_here(self):
        only = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic hospital 10TAB", "pack_size": 10, "public_price": 5000})
        self.item, mine = only, self.item
        self.lot("HOSP", 100, HOSPITAL, owner="hospital")
        lot = self.db.one("SELECT id FROM batches WHERE item_id=?", (only,))["id"]
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=only, qty_delta=-10, batch_id=lot, movement_type="sale")
        self.item = mine
        self.assertEqual(self.ran_out(), [])

    def ran_out(self) -> list[str]:
        shift = self.db.one("SELECT id FROM cash_shifts WHERE status='open'")["id"]
        cash = self.db.one("SELECT coalesce(sum(amount),0) a FROM cash_movements WHERE shift_id=?", (shift,))["a"]
        CashDrawer(self.db).close(self.ctx, counted_cash=cash, note="عدّ تجربة", float_left=0, float_ack=True)
        return shift_summary(self.db, self.ctx, shift)["out_of_stock"]

    def test_the_label_shows_the_expiry_of_a_box_that_can_be_sold(self):
        self.assertEqual(self.on_the_label(), (self.day + timedelta(days=400)).strftime("%m/%y"))
        self.sell(GOOD)
        self.assertEqual(self.on_the_label(), "")

    def on_the_label(self) -> str:
        return printing.label_data(self.db, self.ctx, self.db.one("SELECT * FROM items WHERE id=?", (self.item,)), printer.get(self.db, self.ctx.org_id))["expiry"]
