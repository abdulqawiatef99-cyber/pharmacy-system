"""Independent review of the 03/12 night merges, item 4 (#569/#519 gap): the hand stock adjustment
(app/inventory/adjust.py) never touches hospital-owned lots. Before the fix, a shortage with no lot took
the earliest-expiring lot even when it was the hospital's, an «expired» write-off took the hospital's
expired lot and the loss report charged the pharmacy for it, «zero the item» zeroed the hospital's lots
too, and a typed figure compared with pharmacy + hospital stock together."""
import unittest
from decimal import Decimal

from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import adjust, service as inv
from tests.helpers import DBTestCase


class AdjustHospitalCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Mixed Owner 10 amp"})
        with self.db.transaction():
            self.hospexp = inv.get_or_create_batch(self.db, self.ctx, self.item, "HOSPEXP", "2025-06-30")
            self.hosp = inv.get_or_create_batch(self.db, self.ctx, self.item, "HOSP", "2027-06-30")
            self.ph = inv.get_or_create_batch(self.db, self.ctx, self.item, "PH", "2028-01-31")
            for batch in (self.hospexp, self.hosp, self.ph):
                inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=10, batch_id=batch,
                                  movement_type="opening", unit_cost=Decimal("2"))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id IN (?,?)", (self.hospexp, self.hosp))

    def lots(self):
        return {b["batch_no"]: b["qty"] for b in inv.stock_for_item(self.db, self.ctx, self.item)["batches"]}

    def test_shortage_without_lot_takes_pharmacy_stock_only(self):
        # review scenario 2: -3 «lost» with no lot chose HOSPEXP (earliest expiry) and left it at 7
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=-3, reason="lost")
        self.assertEqual((r["before"], r["after"]), (10, 7))          # the pharmacy's shelf, not 30 -> 27
        self.assertEqual(self.lots(), {"HOSPEXP": 10, "HOSP": 10, "PH": 7})
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_expired_writeoff_never_touches_the_hospital_expired_lot(self):
        # review scenario 3: the only expired lot is the hospital's, so the pharmacy has nothing expired
        with self.assertRaises(Conflict) as refused:
            adjust.adjust(self.db, self.ctx, self.item, qty_delta=-4, reason="expired")
        self.assertEqual(refused.exception.code, "expired_exceeds_expired_stock")
        self.assertEqual(self.lots(), {"HOSPEXP": 10, "HOSP": 10, "PH": 10})
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_zero_the_item_zeroes_pharmacy_stock_only(self):
        # review scenario 4: «zero the item» zeroed the hospital's two lots with ours
        r = adjust.adjust(self.db, self.ctx, self.item, set_to=0, reason="damaged")
        self.assertEqual((r["before"], r["after"]), (10, 0))
        self.assertFalse(self.lots().get("PH"))
        self.assertEqual((self.lots()["HOSPEXP"], self.lots()["HOSP"]), (10, 10))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_hospital_lot_cannot_be_adjusted_directly(self):
        movements = self.db.one("SELECT count(*) c FROM stock_movements")["c"]
        with self.assertRaises(Conflict) as refused:
            adjust.adjust(self.db, self.ctx, self.item, qty_delta=-2, batch_id=self.hosp, reason="lost")
        self.assertEqual(refused.exception.code, "hospital_batch")
        self.assertEqual(self.db.one("SELECT count(*) c FROM stock_movements")["c"], movements)
        self.assertEqual(self.lots()["HOSP"], 10)

    def test_set_to_compares_with_the_pharmacy_shelf_only(self):
        # the pharmacist counts his own shelf (10); typing that figure must change nothing, not remove 20
        with self.assertRaises(ValidationFailed):
            adjust.adjust(self.db, self.ctx, self.item, set_to=10, reason="other", note="عدّ الرف")
        r = adjust.adjust(self.db, self.ctx, self.item, set_to=12, reason="found")
        self.assertEqual((r["before"], r["after"]), (10, 12))
        self.assertEqual((self.lots()["HOSPEXP"], self.lots()["HOSP"]), (10, 10))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])

    def test_surplus_without_lot_not_blocked_by_a_hospital_expired_lot(self):
        # #461's guard forces a surplus onto the real lot while the pharmacy has an expired/recalled one;
        # the hospital's expired lot is not sellable stock of ours and must not block the entry
        r = adjust.adjust(self.db, self.ctx, self.item, qty_delta=5, reason="found")
        self.assertEqual((r["before"], r["after"]), (10, 15))
        self.assertEqual((self.lots()["HOSPEXP"], self.lots()["HOSP"]), (10, 10))
        self.assertEqual(inv.verify_balances(self.db, self.ctx.org_id), [])


if __name__ == "__main__":
    unittest.main()
