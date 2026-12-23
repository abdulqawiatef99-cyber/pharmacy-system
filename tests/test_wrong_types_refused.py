"""A field that holds another kind of thing than its route reads is refused in words, never a failure of the program (issue
223); true is no quantity (issue 283); the price box emptied on the item's screen says what to do."""
import json

from app.catalog import service as cat
from app.core.messages import msg
from tests.test_api import APICase, H

LIST, OBJECT, NUMBER = [1, "a"], {"a": 1}, 7


class TestWrongTypes(APICase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def send(self, method, path, body):
        return self.c.request(method, path, headers={**H, "Content-Type": "application/json"}, content=json.dumps(body))

    def test_each_route_says_so(self):
        item = f"/api/items/{self.pan}"
        for method, path, body in (
                ("POST", "/api/items", {"item": NUMBER}), ("POST", "/api/items", {"item": {"name_en": NUMBER, "public_price": 100}}),
                ("POST", "/api/items", {"item": {"name_en": LIST, "public_price": 100}}), ("POST", "/api/items", {"item": {"name_en": "New 1mg 2 tab", "public_price": 100, "base_unit_name": OBJECT}}),
                ("POST", "/api/items", {"item": {"name_en": "New 1mg 2 tab", "public_price": 100}, "barcodes": NUMBER}),
                ("PATCH", item, {"name_en": OBJECT}), ("PATCH", item, {"name_ar": NUMBER}), ("PATCH", item, {"location": LIST}),
                ("POST", "/api/suppliers", {"name": NUMBER}), ("POST", "/api/suppliers", {"name": "شركة تجربة", "supplier_type": LIST}),
                ("POST", "/api/categories/assign", {"item_ids": [OBJECT]}), ("POST", "/api/counts", {"title": "جرد", "scope": "items", "item_ids": NUMBER}),
                ("POST", "/api/counts", {"title": "جرد", "scope": "items", "item_ids": [LIST]}), ("POST", "/api/cash/close", {"shift_id": "x", "to_account": OBJECT}),
                ("POST", "/api/payment-channels", {"name": "محفظة تجربة", "kind": "transfer", "account_id": LIST}),
                ("POST", "/api/recalls", {"title": "سحب", "items": NUMBER}), ("POST", "/api/recalls", {"title": "سحب", "items": ["Panadol"]}),
                ("POST", "/api/recalls", {"title": "سحب", "items": [{"product_name": "Panadol", "batch_numbers": NUMBER}]}),
                ("POST", "/api/feedback", {"kind": "bug", "text": "ملاحظة تجربة", "screen": NUMBER}), ("POST", "/api/feedback", {"id": "x", "status": "seen", "reply": OBJECT}),
                ("POST", "/api/safety/check", {"lines": NUMBER}), ("PUT", f"{item}/ingredients", {"ingredients": NUMBER}),
                ("PUT", f"{item}/ingredients", {"ingredients": [{"name": "Paracetamol", "strength": LIST}]}),
                ("POST", "/api/therapeutic-groups", {"name": "مسكنات", "members": [NUMBER]}), ("POST", "/api/print/labels", {"items": OBJECT}),
                ("PUT", "/api/settings/ui", {"nav_main": [LIST]}), ("PUT", "/api/settings/ui", {"shortcuts": {"1": LIST}}),
                ("POST", "/api/reconcile", {"party": "supplier", "party_id": "x", "statement_balance": 1, "program_balance": 0, "adj_type": LIST}),
                ("POST", "/api/settings/device-restore/apply", {"source": "x", "groups": [OBJECT]}),
                ("POST", "/api/reports/hikma-claim/issue", {"branch": "x", "from": "2026-11-01", "to": "2026-11-30", "regen": LIST}),
                ("POST", "/api/export/xlsx", {"filename": "x", "sheets": [NUMBER]}), ("POST", "/api/export/xlsx", {"filename": "x", "sheets": [{"columns": ["a"], "rows": [[1]]}]}),
                ("POST", "/api/export/xlsx", {"filename": "x", "sheets": [{"columns": [{"label": "a"}], "rows": NUMBER}]}), ("POST", "/api/export/xlsx", {"filename": "\ud83d", "sheets": []})):
            with self.subTest(path=path, body=str(body)[:90]):
                r = self.send(method, path, body)
                self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]), (422, "wrong_shape", msg("api.body_invalid")))

    def test_what_is_no_number_is_refused_at_the_door(self):
        for word in ("NaN", "Infinity", "-Infinity"):
            r = self.c.patch(f"/api/items/{self.pan}", headers={**H, "Content-Type": "application/json"}, content='{"public_price": %s}' % word)
            self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("api.body_invalid")), word)

    def test_a_number_too_long_and_a_day_off_the_calendar(self):
        self.assertEqual(self.send("PUT", "/api/settings/rounding", {"step": "50"}).json()["step"], 50)
        for step in ("9" * 5000, "0" * 20 + "25"):                          # refused whole: cut, the second one would be 0
            self.assertEqual(self.send("PUT", "/api/settings/rounding", {"step": step}).json()["error"]["message"], msg("rounding.mode_invalid"))
        self.assertEqual(self.c.get("/api/settings/rounding", headers=H).json()["step"], 50)
        r = self.send("POST", "/api/reports/hikma-claim/issue", {"branch": "x", "from": "2026-11-01", "to": "9999-12-31"})
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("api.address_unreadable")))

    def test_what_is_missing_is_named(self):
        self.assertEqual(self.send("POST", "/api/suppliers", {}).json()["error"]["message"], msg("catalog.supplier_name_required"))
        r = self.send("POST", "/api/sales", {"customer_id": ""})            # no customer, as when the field is not sent
        self.assertEqual((r.status_code, r.json()["customer_id"]), (201, None))

    def test_a_price_is_changed_and_never_erased(self):
        path = f"/api/items/{self.pan}"
        r = self.send("PATCH", path, {"public_price": None, "location": "A1"})
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (422, msg("catalog.price_not_erased")))
        kept = cat.get_item(self.db, self.ctx, self.pan)
        self.assertEqual((kept["public_price"], kept["location"]), (4000, None))
        bare = cat.create_item(self.db, self.ctx, {"name_en": "Sample 5mg 2 tab", "no_price": True})
        self.assertEqual(self.send("PATCH", f"/api/items/{bare}", {"public_price": None, "location": "A1"}).status_code, 200)

    def test_true_is_no_quantity(self):
        cust = self.send("POST", "/api/customers", {"name": "عميل تجربة"}).json()["id"]
        path, body = f"/api/customers/{cust}/refills", {"item_id": self.pan, "qty_base": 2, "every_days": 30}
        self.assertEqual(self.send("POST", path, body).status_code, 200)
        for wrong in ({"qty_base": True}, {"every_days": True}, {"qty_base": 2.5}):
            self.assertEqual(self.send("POST", path, {**body, **wrong}).status_code, 422, wrong)
