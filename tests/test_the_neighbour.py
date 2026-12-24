"""What is done for one changes nothing of the other's (24/12/2026). Nearly every test has one supplier, one customer and one item: a question to the
database that lost its «of this supplier» gives the same answer there, and an edit of one item's price that lost its «this item» changes every
item of the pharmacy, and both would have passed. So the same life is lived twice here, once alone in a pharmacy of its own and once beside a
neighbour, in the same day, the same drawer and the same files, with other quantities and prices: each must read the very figures it reads alone,
and of the rows that were there before, none may be different.

A life: two receipts at two prices, a payment and a return to the supplier; a sale on credit under a contract, a return and a payment of the
customer; a count that finds one missing, a damaged unit; the hospital's store. Synthetic data only."""
import json
from dataclasses import replace
from datetime import timedelta

from app import config
from app.catalog import card, service as cat
from app.core.clock import local_today
from app.inventory import adjust, hospital_store, service as inv
from app.inventory.counting import Counting
from app.procurement import returns, suppliers
from app.purchasing.service import Purchasing
from app.sales import contracts, customers
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase

LATER = (local_today() + timedelta(days=700)).isoformat()
# boxes bought and their net price, the public price before and after, strips sold and given back, what is paid, the contract's discount
ONE = {"name": "Aurexin 20TAB", "boxes": 4, "net": 3000, "was": 4000, "now": 4400, "sold": 3, "back": 1, "paid": 5000, "off": 500, "hospital": 6}
TWO = {"name": "Belvotram 40CAP", "boxes": 9, "net": 7100, "was": 9000, "now": 8600, "sold": 7, "back": 2, "paid": 21300, "off": 1200, "hospital": 11}
# the only rows that two lives share: the next number of each kind of paper, and what the pharmacy keeps of itself
SHARED = {"branch_counters", "org_settings", "sessions", "sqlite_sequence"}


class Pharmacy(DBTestCase):
    def setUp(self):
        super().setUp()
        self.s, self.cnt = Sales(self.db), Counting(self.db)
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "up"))
        self.day = local_today().isoformat()
        self.opens()

    def opens(self):
        CashDrawer(self.db).open(self.ctx, 100000)
        hospital_store.set_enabled(self.db, self.ctx, True)

    def receive(self, x, w, no, **line):
        i = self.p.create_manual(self.ctx, supplier_id=x["sup"])
        self.p.update_header(self.ctx, i, {"invoice_no": no}, None)
        self.p.add_line(self.ctx, i, {"item_id": x["item"], "qty": w["boxes"], "unit_net_price": w["net"], **line}, None)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        return i

    def live(self, w) -> dict:
        x = {"sup": cat.create_supplier(self.db, self.ctx, name=f"مورد {w['name']}", supplier_type="company"),
             "item": cat.create_item(self.db, self.ctx, {"name_en": w["name"], "pack_size": 2, "public_price": w["was"]}),
             "cust": self.s.create_customer(self.ctx, name=f"عميل {w['name']}")}
        with self.db.transaction():
            self.db.execute("UPDATE customers SET credit_limit=10000000 WHERE id=?", (x["cust"],))
        contracts.save(self.db, self.ctx, {"name": f"تعاقد {w['name']}", "discount_local_bp": w["off"], "discount_imported_bp": w["off"]})
        x["contract"] = self.db.one("SELECT id FROM contracts WHERE org_id=? AND name=?", (self.ctx.org_id, f"تعاقد {w['name']}"))["id"]
        contracts.link_customer(self.db, self.ctx, x["cust"], x["contract"])
        x["first"] = self.receive(x, w, "1")                                             # with no lot and no date, as some papers are
        x["second"] = self.receive(x, w, "2", public_price=w["now"], batch_no="L2", expiry_date=LATER)
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='L2'", (x["item"],))["id"]
        suppliers.pay(self.db, self.ctx, x["sup"], w["paid"], "drawer")
        line = returns.from_invoice(self.db, self.ctx, x["sup"], "2")["lines"][0]
        returns.create_from_invoice(self.db, self.ctx, x["sup"], x["second"], [{"purchase_line_id": line["id"], "paid_units": 2, "reason": "damaged"}])
        sid = self.s.create(self.ctx, x["cust"])
        d = self.s.add_line(self.ctx, sid, x["item"], units=w["sold"])
        d = self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions={i: "ok" for i in range(len(self.s.safety_check(self.ctx, sid)))})
        self.s.return_items(self.ctx, sid, {d["lines"][0]["id"]: w["back"]}, refund_method="credit", reason="مرتجع")
        self.s.customer_payment(self.ctx, x["cust"], 700)
        x["sale"] = sid
        c = self.cnt.create(self.ctx, title=w["name"], scope="full")
        have = next(b["qty"] for b in inv.stock_for_item(self.db, self.ctx, x["item"])["batches"] if b["batch_key"] == lot)
        self.cnt.record(self.ctx, c, item_id=x["item"], qty=have - 1, batch_id=lot)
        self.cnt.approve(self.ctx, c, shortage_reason="lost")
        adjust.adjust(self.db, self.ctx, x["item"], qty_delta=-1, batch_id=lot, reason="damaged")
        hospital_store.post_opening(self.db, self.ctx, [{"item_id": x["item"], "units": w["hospital"], "expiry_date": LATER, "batch_no": "H1", "unit_cost": "9.25",
                                                         "pack_price": None}], hospital_store.new_ref())
        return x

    def reads(self, x) -> dict:
        """Every figure that the pages of this supplier, item, customer and contract show; what two moments of one thousandth of a second
        may stand in either order is put in one."""
        db, ctx, day = self.db, self.ctx, self.day
        own = lambda rows, key, value: [r for r in rows if r[key] == value]      # noqa: E731
        account, st = suppliers.account(db, ctx, x["sup"]), suppliers.statement(db, ctx, x["sup"], day, day)
        back, item = returns.listing(db, ctx, day, day, x["sup"]), card.card(db, ctx, x["item"])
        who, claim, loss = customers.profile(db, ctx, x["cust"]), contracts.claim(db, ctx, x["contract"], day, day), adjust.loss_report(db, ctx, day, day)
        paper, sale = [self.p.get(ctx, i) for i in (x["first"], x["second"])], self.s.get(ctx, x["sale"])
        lot = db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='L2'", (x["item"],))["id"]
        return json.loads(json.dumps({
            "the supplier in the list": [(r["balance"], r["last_invoice"]) for r in own(suppliers.listing(db, ctx), "id", x["sup"])],
            "his account": [account["balance"], sorted((r["amount"], r["kind"]) for r in account["ledger"]), sorted((r["invoice_no"], r["status"], r["computed_total"]) for r in account["invoices"])],
            "his statement": [st[k] for k in ("opening", "closing", "purchases", "returns", "payments", "adjustments", "invoices", "by_method")],
            "his returns": [back["total"], [r["lines"] for r in back["rows"]]],
            "what may go back to him": {k: v for k, v in returns.cap_for(db, ctx, x["sup"], x["item"], lot).items() if isinstance(v, int)},
            "his invoices": [[p["invoice"]["computed_total"], [(l["qty"], l["unit_net_price"], l["public_price"], l["stock_qty"]) for l in p["lines"]]] for p in paper],
            "the item": [item[k] for k in ("public_price", "stock_qty", "expired_qty", "hospital_qty", "avg_cost_pack")] + [
                [(b["batch_no"], b["qty"], b["public_price"]) for b in item["batches"]],
                dict(db.one("SELECT public_price, untracked_public_price FROM items WHERE id=?", (x["item"],)))],
            "its cost": inv.stock_for_item(db, ctx, x["item"])["avg_cost"],
            "the customer": [who["balance"], sorted((r["amount"], r["kind"]) for r in who["ledger"]), sorted((r["total"], r["status"]) for r in who["sales"])],
            "the sale": [sale["total"], [(l["qty_base"], l["discount_bp"], l["line_total"]) for l in sale["lines"]]],
            "the contract": [list(claim["totals"].values()), [(r["qty"], r["sale"]) for r in claim["lines"]], [r["customers"] for r in own(contracts.listing(db, ctx), "id", x["contract"])]],
            "what was lost": sorted((r["movement_type"], r["qty_delta"], r["value"]) for r in own(loss["rows"], "item_id", x["item"])),
        }, default=str))

    def rows(self) -> dict:
        names = [r["name"] for r in self.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: {r["rowid_"]: tuple(r) for r in self.db.all(f'SELECT rowid rowid_, * FROM "{n}"')} for n in names if n not in SHARED and
                "WITHOUT ROWID" not in self.db.one("SELECT sql FROM sqlite_master WHERE name=?", (n,))["sql"].upper()}


def alone(w) -> dict:
    p = Pharmacy()
    p.setUp()
    try:
        return p.reads(p.live(w))
    finally:
        p.tearDown()


class TestTheNeighbour(Pharmacy):
    maxDiff = None

    def test_each_reads_what_he_reads_alone(self):
        first, second = self.live(ONE), self.live(TWO)
        for who, w, x in (("the first", ONE, first), ("the second", TWO, second)):
            here, there = self.reads(x), alone(w)
            for page in there:
                with self.subTest(who, page=page):
                    self.assertEqual(here[page], there[page])

    def test_no_row_of_the_first_is_different_after_the_second(self):
        self.live(ONE)
        before = self.rows()
        self.live(TWO)
        self.untouched(before)

    def test_another_pharmacy_in_the_same_file(self):
        """The same names and the same figures, in a pharmacy of another owner: each reads his own once, and no row of the first is different."""
        first, mine = self.live(ONE), self.ctx
        before, seen = self.rows(), self.reads(first)
        _, self.ctx = self.second_tenant()
        self.opens()
        second = self.live(ONE)
        self.assertEqual(self.reads(second), seen)
        self.untouched(before)
        self.ctx = mine
        self.assertEqual(self.reads(first), seen)

    def untouched(self, before):
        after = self.rows()
        for table, rows in before.items():
            changed = [(r, after[table].get(i)) for i, r in rows.items() if after[table].get(i) != r]
            with self.subTest(table):
                self.assertEqual(changed[:2], [])
