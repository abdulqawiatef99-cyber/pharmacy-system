"""Review 14/12/2026, F1 (owner: a price edit from the item card is not applied to the current stock).
The owner's switch `stock_reprice` (07/12/2026) is off until he turns it on, so a price edit moves the card price
only and the batches keep the price they were received at. That rule is not changed here. What changes: the save
no longer answers with a bare "saved". It says how much stock still sells at another price, so the person is not
left thinking the new price is on the shelf. Synthetic data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from tests.test_api import APICase, H


class Base(APICase):
    def gate(self, on: bool):
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'stock_reprice', ?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, "1" if on else "0"))

    NAMES = ("Synthetic Alpha Syrup", "Synthetic Beta Cream", "Synthetic Gamma Drops")

    def make(self, lots=(("B1", 400, 5000), ("B2", 700, 5000)), owner="pharmacy"):
        self.made = getattr(self, "made", 0) + 1
        it = cat.create_item(self.db, self.ctx, {"name_en": self.NAMES[self.made - 1], "pack_size": 3,
                                                 "public_price": 5000})
        self.batches = {}
        with self.db.transaction():
            for bn, days, price in lots:
                bt = inv.get_or_create_batch(self.db, self.ctx, it, bn,
                                             (date.today() + timedelta(days=days)).isoformat())
                self.db.execute("UPDATE batches SET public_price=?, owner=? WHERE id=?", (price, owner, bt))
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=9, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("10"))
                self.batches[bn] = bt
        return it

    def patch(self, it, body):
        self.http_login()
        r = self.c.patch(f"/api/items/{it}", headers=H, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def lot_prices(self, it):
        return {r["batch_no"]: r["public_price"] for r in self.db.all(
            "SELECT batch_no, public_price FROM batches WHERE item_id=?", (it,))}

    def sale_line_total(self, it):
        self.http_login()
        self.c.post("/api/cash/open", headers=H, json={"opening_cash": 0})
        s = self.c.post("/api/sales", headers=H, json={}).json()
        return self.c.post(f"/api/sales/{s['id']}/lines", headers=H, json={"item_id": it, "packs": 1}).json()["total"]


class TestSwitchOff(Base):
    def test_the_save_says_the_stock_still_sells_at_the_old_price(self):
        it = self.make()
        out = self.patch(it, {"public_price": 6000})
        self.assertEqual(out["public_price"], 6000)
        self.assertEqual(out["stock_price_left"], {"batches": 2, "qty": 18, "prices": [5000]})
        self.assertIn("60.00", out["warning"])
        self.assertIn("50.00", out["warning"])
        self.assertIn("2 تشغيلة", out["warning"])
        self.assertIn("الإعدادات", out["warning"])           # where the owner's switch is

    def test_the_rule_itself_did_not_move(self):
        """Still the owner's rule of 07/12: with the switch off nothing on the shelf is repriced."""
        it = self.make()
        self.patch(it, {"public_price": 6000})
        self.assertEqual(self.lot_prices(it), {"B1": 5000, "B2": 5000})
        self.assertEqual(self.sale_line_total(it), 5000)
        self.assertEqual(self.db.all("SELECT 1 FROM audit_log WHERE action='batch.price_change'"), [])

    def test_the_english_screen_reads_the_notice_in_english(self):
        """Independent review of #792 (P2): the sentence was built in Arabic on the server and reached the English
        screen as it was."""
        it = self.make()
        self.http_login()
        r = self.c.patch(f"/api/items/{it}", headers={**H, "X-UI-Lang": "en"}, json={"public_price": 6000})
        w = r.json()["warning"]
        self.assertIn("60.00", w)
        self.assertIn("2 lots", w)
        self.assertIn("50.00", w)
        self.assertIn("Settings", w)
        self.assertFalse(any("\u0600" <= ch <= "\u06ff" for ch in w.replace("«", "").replace("»", "")), w)

    def test_one_lot_is_said_as_one_and_each_old_price_is_named(self):
        it = self.make(lots=(("B1", 400, 5000),))
        self.assertIn("تشغيلة واحدة", self.patch(it, {"public_price": 6000})["warning"])
        it2 = self.make(lots=(("C1", 400, 4500), ("C2", 500, 5000)))
        out = self.patch(it2, {"public_price": 6000})
        self.assertEqual(out["stock_price_left"]["prices"], [4500, 5000])
        self.assertIn("45.00", out["warning"])
        self.assertIn("50.00", out["warning"])

    def test_no_notice_when_the_stock_follows_the_card(self):
        it = self.make()
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=NULL WHERE item_id=?", (it,))
        out = self.patch(it, {"public_price": 6000})
        self.assertNotIn("warning", out)
        self.assertNotIn("stock_price_left", out)
        self.assertEqual(self.sale_line_total(it), 6000)

    def test_no_notice_when_a_lot_already_carries_the_new_price(self):
        it = self.make(lots=(("B1", 400, 6000),))
        self.assertNotIn("warning", self.patch(it, {"public_price": 6000}))

    def test_no_notice_without_stock_or_for_an_emptied_lot(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic Omega Spray", "pack_size": 1,
                                                 "public_price": 5000})
        self.assertNotIn("warning", self.patch(it, {"public_price": 6000}))
        it2 = self.make(lots=(("B1", 400, 5000),))
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it2, qty_delta=-9, batch_id=self.batches["B1"],
                              movement_type="adjustment", unit_cost=Decimal("10"))
        self.assertNotIn("warning", self.patch(it2, {"public_price": 6000}))

    def test_hospital_stock_is_not_ours_to_count(self):
        it = self.make(owner="hospital")
        self.assertNotIn("warning", self.patch(it, {"public_price": 6000}))

    def test_an_edit_that_does_not_touch_the_price_says_nothing(self):
        it = self.make()
        self.assertNotIn("warning", self.patch(it, {"name_en": "Synthetic Delta Gel"}))
        self.assertNotIn("warning", self.patch(it, {"public_price": 5000}))      # the same price is no change


class TestSwitchOn(Base):
    def setUp(self):
        super().setUp()
        self.gate(True)

    def test_an_answered_question_needs_no_notice(self):
        it = self.make()
        out = self.patch(it, {"public_price": 6000, "stock_price": {"mode": "all"}})
        self.assertNotIn("warning", out)
        self.assertNotIn("stock_price_left", out)
        self.assertEqual(self.lot_prices(it), {"B1": 6000, "B2": 6000})
        it2 = self.make(lots=(("K1", 400, 5000),))
        out = self.patch(it2, {"public_price": 6000, "stock_price": {"mode": "keep", "batches": []}})
        self.assertNotIn("warning", out)                    # «keep» was the person's own choice

    def test_a_caller_that_never_asked_is_told_without_the_settings_hint(self):
        it = self.make()
        out = cat.update_item(self.db, self.ctx, it, {"public_price": 6000})
        self.assertEqual(out["stock_price_left"]["batches"], 2)
        self.assertNotIn("الإعدادات", out["warning"])


if __name__ == "__main__":
    import unittest
    unittest.main()
