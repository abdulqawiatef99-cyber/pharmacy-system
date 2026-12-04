"""Night 05/12 P4: الوارد — a delivery is recorded on the order line (how many boxes, when), two deliveries add
up, more than was ordered is refused, and the order says what arrived and what the supplier still owes.
Owner's spec for the purchases tool (docs/specs/04 §2: «تسمح بتجميع احتياجات...» and the state machine
مسودة/معتمد/مرسل/مستلم in FUTURE_REQUIREMENTS F9). Records only: stock still moves through the approved invoice.
Synthetic data."""
from app.catalog import service as cat
from tests.test_api import APICase, H


class ReceiptCase(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()
        self.sup = self.db.one("SELECT id FROM suppliers WHERE org_id=?", (self.ctx.org_id,))["id"]
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Insulin pen", "public_price": 20000})
        r = self.c.post("/api/procurement/orders", json={"supplier_id": self.sup,
                                                         "lines": [{"item_id": self.item, "packs": 10}]}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.order = r.json()["id"]

    def receipt(self, packs, item=None, order=None, key=None):
        body = {"item_id": item or self.item, "packs": packs}
        if key:
            body["key"] = key
        return self.c.post(f"/api/procurement/orders/{order or self.order}/line/receipt",
                           json=body, headers=H)

    def line(self, order=None):
        rows = self.c.get("/api/procurement/orders").json()["orders"]
        o = next(x for x in rows if x["id"] == (order or self.order))
        return o, o["lines"][0]


class TestReceipts(ReceiptCase):
    def test_two_deliveries_add_up_and_the_line_closes_when_it_is_all_in(self):
        r = self.receipt(3)
        self.assertEqual(r.status_code, 200, r.text)
        o, ln = self.line()
        self.assertEqual((ln["status"], ln["got"]), ("partial", 3))
        self.assertEqual(len(ln["receipts"]), 1)
        self.assertEqual(ln["receipts"][0]["packs"], 3)
        self.assertEqual((o["received"], o["missing"]), (3, 7))

        self.assertEqual(self.receipt(4).status_code, 200)
        o, ln = self.line()
        self.assertEqual((ln["status"], ln["got"]), ("partial", 7))
        self.assertEqual((o["received"], o["missing"]), (7, 3))

        self.assertEqual(self.receipt(3).status_code, 200)
        o, ln = self.line()
        self.assertEqual((ln["status"], ln["got"]), ("arrived", 10))
        self.assertEqual((o["received"], o["missing"]), (10, 0))
        self.assertEqual(o["status"], "arrived")

    def test_more_than_was_ordered_is_refused(self):
        self.receipt(8)
        r = self.receipt(3)
        self.assertEqual(r.status_code, 422)
        _o, ln = self.line()
        self.assertEqual(ln["got"], 8)                     # nothing swallowed
        self.assertEqual(len(ln["receipts"]), 1)

    def test_a_line_the_supplier_did_not_have_takes_no_receipt(self):
        self.assertEqual(self.c.post(f"/api/procurement/orders/{self.order}/line",
                                     json={"item_id": self.item, "status": "na"}, headers=H).status_code, 200)
        self.assertEqual(self.receipt(1).status_code, 422)
        o, ln = self.line()
        self.assertEqual(o["missing"], 0)                  # he does not owe what he did not have
        self.assertEqual(ln["status"], "na")

    def test_bad_input(self):
        self.assertEqual(self.receipt(0).status_code, 422)
        self.assertEqual(self.receipt("2.5").status_code, 422)
        self.assertEqual(self.receipt(1, item="nope").status_code, 404)
        self.assertEqual(self.receipt(1, order="nope").status_code, 404)

    def test_every_delivery_is_audited(self):
        self.receipt(2)
        self.receipt(5)
        rows = [dict(r) for r in self.db.all(
            "SELECT after_json FROM audit_log WHERE action='purchase_order.receipt' ORDER BY seq")]
        self.assertEqual(len(rows), 2)
        self.assertIn('"packs": 2', rows[0]["after_json"])
        self.assertIn('"got": 7', rows[1]["after_json"])

    def test_a_marked_arrived_line_still_shows_what_it_received(self):
        self.c.post(f"/api/procurement/orders/{self.order}/line",
                    json={"item_id": self.item, "status": "arrived"}, headers=H)
        o, ln = self.line()
        self.assertEqual(ln["got"], 10)
        self.assertEqual((o["received"], o["missing"]), (10, 0))

    def test_the_same_submit_twice_is_one_delivery(self):
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)
        self.assertEqual(self.receipt(3, key="k1").status_code, 200)     # a retried submit, not a second delivery
        _o, ln = self.line()
        self.assertEqual(ln["got"], 3)
        self.assertEqual(len(ln["receipts"]), 1)
        self.assertEqual(self.receipt(3, key="k2").status_code, 200)     # a real second delivery still counts
        _o, ln = self.line()
        self.assertEqual(ln["got"], 6)
        self.assertEqual(len(ln["receipts"]), 2)

    def test_resetting_a_line_drops_the_deliveries_it_had(self):
        self.receipt(4)
        r = self.c.post(f"/api/procurement/orders/{self.order}/line",
                        json={"item_id": self.item, "status": "sent"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        o, ln = self.line()
        self.assertEqual(ln["got"], 0)
        self.assertNotIn("receipts", ln)                  # the header and the line can no longer disagree
        self.assertEqual((o["received"], o["missing"]), (0, 10))
