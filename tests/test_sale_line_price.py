"""A price changed at the sale, for one line of one invoice (owner 23/12/2026: an item whose new price is not registered yet).

The owner alone until he opens the right. What it was, what it became and who did it stay on the line; below the cost it is
refused as a discount is; above the registered price it is confirmed in words; a discount is counted on the new price; a return
gives back what was paid; the reports show a changed price, not a discount; and the shelf's price is never touched. Synthetic
data only."""
import json
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import accounts, people
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.core.permissions import ROLES_VERSION
from app.inventory import integrity, service as inv
from app.reports import invoices
from tests.test_sales import SalesCase

TODAY = local_today()


class PriceCase(SalesCase):
    def setUp(self):
        super().setUp()
        # a box of three strips at 90.00, bought at 60.00: two lots of one price, and a third at 100.00
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Pending Price 30 tab", "pack_size": 3, "public_price": 9000})
        with self.db.transaction():
            for no, days, price, qty in (("A", 200, 9000, 6), ("B", 400, 9000, 6), ("C", 600, 10000, 6)):
                b = inv.get_or_create_batch(self.db, self.ctx, self.item, no, (TODAY + timedelta(days=days)).isoformat())
                self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (price, b))
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=qty, batch_id=b, movement_type="purchase",
                                  unit_cost=Decimal("20"))
        self.asst = people.add_user(self.db, self.ctx, username="asst", full_name="مساعد", password="Assist-Pass-2026", role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")

    def sale(self, packs=1, ctx=None):
        sid = self.s.create(ctx or self.ctx)
        d = self.s.add_line(ctx or self.ctx, sid, self.item, packs=packs)
        return sid, d["lines"][0]["id"]

    def price(self, sid, lid, price, note=None, ctx=None):
        return self.s.update_line(ctx or self.ctx, sid, lid, price=price, price_note=note)

    def finish(self, sid, **k):
        d = self.s.get(self.ctx, sid)
        f = self.s.safety_check(self.ctx, sid)
        return self.s.complete(self.ctx, sid, paid_cash=d["cash_total"], safety_decisions={i: "تمت المراجعة" for i in range(len(f))}, **k)

    def refused(self, code, fn, *a, **k):
        with self.assertRaises((Conflict, ValidationFailed, Forbidden)) as e:
            fn(*a, **k)
        self.assertEqual(e.exception.code, code, str(e.exception))
        return e.exception

    def shelf(self):
        return (self.db.one("SELECT public_price FROM items WHERE id=?", (self.item,))["public_price"],
                [r["public_price"] for r in self.db.all("SELECT public_price FROM batches WHERE item_id=? ORDER BY expiry_date", (self.item,))])


class TestAChangedPrice(PriceCase):
    def test_change_a_price_then_a_discount_then_return_a_part(self):
        shelf = self.shelf()
        sid, lid = self.sale(2)
        e = self.refused("price_above", self.price, sid, lid, 11000)
        self.assertIn("90.00", str(e))
        self.assertIsNone(self.s.get(self.ctx, sid)["lines"][0]["price_set"])         # refused: nothing changed
        d = self.price(sid, lid, 11000, "سعر جديد من الهيئة")
        l = d["lines"][0]
        self.assertEqual((d["total"], l["price_set"], l["price_was"], l["price_by"], l["price_note"]),
                         (22000, 11000, 9000, self.ctx.user_id, "سعر جديد من الهيئة"))
        d = self.s.update_line(self.ctx, sid, lid, discount_bp=1000)
        self.assertEqual((d["subtotal"], d["discount_total"], d["total"]), (22000, 2200, 19800))      # 10% of the new price
        done = self.finish(sid)
        self.assertEqual(done["total"], 19800)
        # a strip of a box of 110.00 is 36.67: what is given back is what was paid for it, and all the returns add up to the line
        r1 = self.s.return_items(self.ctx, sid, {lid: 1}, refund_method="cash", reason="رجّع شريط")["refund"]
        r2 = self.s.return_items(self.ctx, sid, {lid: 5}, refund_method="cash", reason="رجّع الباقي")["refund"]
        self.assertEqual(r1 + r2, 19800)
        self.assertTrue(3299 <= r1 <= 3301, r1)
        self.assertEqual(self.shelf(), shelf)                                       # the shelf was never repriced
        self.assertEqual(self.trail(sid), [("sale.line_price", {"price": 9000}, 11000, "سعر جديد من الهيئة", self.ctx.user_id)])

    def trail(self, sid):
        return [(r["action"], json.loads(r["before_json"]), json.loads(r["after_json"])["price"], json.loads(r["after_json"])["note"], r["user_id"])
                for r in self.db.all("SELECT * FROM audit_log WHERE entity_id=? AND action='sale.line_price' ORDER BY rowid", (sid,))]

    def test_what_was_sold_keeps_both_prices_and_the_report_calls_it_no_discount(self):
        sid, lid = self.sale(3)                                    # six strips of A and three of B
        self.price(sid, lid, 8500)                                 # lower than registered: no question, it is above the cost
        done = self.finish(sid)
        self.assertEqual((done["total"], done["discount_total"]), (25500, 0))
        rows = self.db.all("SELECT a.qty_base, a.pack_price, a.unit_price, a.list_price FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id"
                           " WHERE l.sale_id=? ORDER BY a.rowid", (sid,))
        self.assertEqual([tuple(r) for r in rows], [(6, 8500, 2833, 9000), (3, 8500, 2833, 9000)])
        day = TODAY.isoformat()
        rep = invoices.report(self.db, self.ctx, date_from=day, date_to=day, with_lines=True)
        self.assertEqual((rep["totals"]["subtotal"], rep["totals"]["item_discount"], rep["totals"]["discounted_n"], rep["totals"]["profit"]),
                         (25500, 0, 0, 25500 - 18000))
        x = rep["rows"][0]["items"][0]
        self.assertEqual((x["price_set"], x["price_was"], x["gross"], x["net"]), (8500, 9000, 25500, 25500))
        after = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE entity_id=? AND action='sale.complete'", (sid,))["after_json"])
        self.assertEqual([(c["was"], c["price"], c["by"]) for c in after["changed_prices"]], [(9000, 8500, self.ctx.user_id)])
        note = self.db.one("SELECT title, body FROM notifications WHERE entity_id=? ORDER BY rowid DESC LIMIT 1", (sid,))
        self.assertIn("سعر تغيّر", note["title"])
        self.assertIn("90.00 ← 85.00", note["body"])
        self.assertTrue(integrity.check(self.db, self.ctx.org_id, "manual")["ok"])

    def test_below_the_cost_is_refused_as_a_discount_is(self):
        sid, lid = self.sale(1)
        e = self.refused("below_cost", self.price, sid, lid, 5999)
        self.assertEqual(e.details["least_price"], 6000)
        self.assertIn("60.00", str(e))
        self.assertEqual(self.s.get(self.ctx, sid)["total"], 9000)
        # with a discount on top of the new price the two are looked at together
        self.price(sid, lid, 7000)
        self.refused("below_cost", self.s.update_line, self.ctx, sid, lid, discount_bp=1500)
        self.s.update_line(self.ctx, sid, lid, discount_bp=1000)
        self.assertEqual(self.finish(sid)["total"], 6300)
        # exactly the cost: the owner's written reason, as with a discount
        sid, lid = self.sale(1)
        self.price(sid, lid, 6000)
        self.refused("at_cost_reason", self.finish, sid)
        self.assertEqual(self.finish(sid, cost_reason="صنف راكد")["total"], 6000)

    def test_a_cost_that_rises_after_the_price_was_typed_is_caught_at_payment(self):
        sid, lid = self.sale(1)
        self.price(sid, lid, 6500)
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='25' WHERE item_id=?", (self.item,))
        self.refused("below_cost_refused", self.finish, sid)

    def test_a_shelf_that_already_loses_is_a_price_and_not_a_discount(self):
        with self.db.transaction():
            self.db.execute("UPDATE item_costs SET avg_cost='40' WHERE item_id=?", (self.item,))          # 120.00 a box, registered at 90.00
        sid, lid = self.sale(1)
        self.refused("below_cost", self.price, sid, lid, 8000)
        self.price(sid, lid, 10000, "السعر الجديد")                                # raised: nearer to the cost, never refused
        self.assertEqual(self.finish(sid)["total"], 10000)

    def test_for_this_line_and_these_units_alone(self):
        sid, lid = self.sale(1, ctx=self.actx)
        self.refused("approval_required", self.price, sid, lid, 8000, ctx=self.actx)
        self.price(sid, lid, 8000)                                                 # the owner changes it on the assistant's invoice
        d = self.s.add_line(self.actx, sid, self.item, packs=1)                    # the same item scanned again: its own line, its own price
        self.assertEqual(sorted((l["price_set"], l["net"]) for l in d["lines"] if l["price_set"]), [(8000, 8000)])
        self.assertEqual([l["net"] for l in d["lines"] if not l["price_set"]], [9000])
        self.assertEqual(self.refused("approval_required", self.s.update_line, self.actx, sid, lid, qty_base=6).details["permission"], "sales.price")
        self.assertEqual(self.s.update_line(self.actx, sid, lid, qty_base=2)["lines"][0]["qty_base"], 2)     # fewer units need nobody
        other, oid = self.sale(1)
        self.assertEqual(self.s.get(self.ctx, other)["lines"][0]["net"], 9000)     # another invoice sells at the registered price

    def test_a_right_taken_away_before_he_pays_is_asked_again(self):
        people.set_exception(self.db, self.ctx, self.asst, "sales.price", "grant")
        actx = self.login("asst", "Assist-Pass-2026")
        sid, lid = self.sale(ctx=actx)
        self.price(sid, lid, 8000, ctx=actx)
        people.set_exception(self.db, self.ctx, self.asst, "sales.price", "deny")
        actx = self.login("asst", "Assist-Pass-2026")
        self.assertEqual(self.refused("approval_required", self.s.complete, actx, sid, paid_cash=8000).details["permission"], "sales.price")
        self.assertEqual(self.finish(sid)["total"], 8000)                # the owner, whose price it is not, may finish it
        sid, lid = self.sale(ctx=actx)
        self.price(sid, lid, 8000)                                       # and a price the owner typed on his invoice is no question to him
        self.assertEqual(self.s.complete(actx, sid, paid_cash=8000)["total"], 8000)

    def test_back_to_the_registered_price(self):
        sid, lid = self.sale(1)
        self.price(sid, lid, 8000)
        for back in (None, 9000):
            self.price(sid, lid, 8000)
            l = self.price(sid, lid, back)["lines"][0]
            self.assertEqual((l["price_set"], l["price_was"], l["price_by"], l["net"]), (None, None, None, 9000), back)
        self.assertEqual([t[2] for t in self.trail(sid)], [8000, 9000, 8000, 9000])
        self.price(sid, lid, None)                                                 # nothing to undo leaves no trace
        self.assertEqual(len(self.trail(sid)), 4)

    def test_a_line_over_two_registered_prices_is_confirmed_above_the_lower_one(self):
        sid, lid = self.sale(5)                                                    # A and B at 90.00, one box of C at 100.00
        self.assertEqual(self.s.get(self.ctx, sid)["total"], 46000)
        self.refused("price_above", self.price, sid, lid, 10000)
        d = self.price(sid, lid, 10000, "نفس السعر للكل")
        self.assertEqual((d["total"], [a["list_price"] for a in d["lines"][0]["allocations"]]), (50000, [9000, 9000, 10000]))

    def test_an_item_with_no_registered_price_is_sold_at_the_typed_one(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "No Price Yet", "pack_size": 1})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, movement_type="opening", unit_cost=Decimal("10"))
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        lid = d["lines"][0]["id"]
        self.assertEqual(d["lines"][0]["problem"], "no_price")
        self.refused("below_cost", self.price, sid, lid, 900)                      # the cost still holds it
        d = self.price(sid, lid, 1500)
        self.assertEqual((d["total"], d["lines"][0].get("problem"), d["lines"][0]["price_was"]), (1500, None, None))
        self.assertEqual(self.finish(sid)["total"], 1500)

    def test_what_is_no_price_is_refused(self):
        sid, lid = self.sale(1)
        for wrong in (0, -5, True, "8000", 80.5, [1], 10 ** 12):
            self.refused("validation_failed", self.price, sid, lid, wrong)
        with self.db.transaction():
            self.db.execute("UPDATE sales SET stock_owner='hospital' WHERE id=?", (sid,))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE item_id=?", (self.item,))
        self.refused("validation_failed", self.price, sid, lid, 8000)

    def test_the_rest_of_a_line_keeps_the_changed_price(self):
        sid, lid = self.sale(3)
        self.price(sid, lid, 8000)
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='B'", (self.item,))["id"]
        d = self.s.update_line(self.ctx, sid, lid, lot=lot, rest=True)
        self.assertEqual(sorted((l["qty_base"], l["price_set"], l["net"]) for l in d["lines"]), [(3, 8000, 8000), (6, 8000, 16000)])
        self.assertEqual(self.finish(sid)["total"], 24000)


class TestTheRightReachesAPharmacyThatIsOpenAlready(PriceCase):
    def test_the_owner_of_an_existing_pharmacy_gets_it_with_the_update(self):
        # the built-in roles are written in the database once for each version of the list: a right added without a new
        # version would never reach the owner of a pharmacy that is open already
        old = [p for p in json.loads(self.db.one("SELECT permissions FROM roles WHERE org_id=? AND code='owner'", (self.ctx.org_id,))["permissions"])
               if p not in ("sales.price", "sales.pick_lot")]
        with self.db.transaction():
            self.db.execute("UPDATE roles SET permissions=? WHERE org_id=? AND code='owner'", (json.dumps(old), self.ctx.org_id))
            self.db.execute("UPDATE org_settings SET value='2026-12-22-staff-messages' WHERE org_id=? AND key='roles_version'", (self.ctx.org_id,))
        self.assertNotEqual(ROLES_VERSION, "2026-12-22-staff-messages")
        self.assertEqual(accounts.sync_system_roles(self.db), 1)
        from tests.helpers import OWNER_PW
        ctx = self.login("owner", OWNER_PW)
        self.assertTrue(ctx.can("sales.price") and ctx.can("sales.pick_lot"))
        self.assertFalse(self.login("asst", "Assist-Pass-2026").can("sales.price"))


if __name__ == "__main__":
    unittest.main()
