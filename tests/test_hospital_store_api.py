"""Owner 04/12/2026: the Hikma hospital's store through the screen's routes (synthetic data only)."""
from tests.test_owner_plan_priority_1_2 import PlanCase


class TestHospitalStoreAPI(PlanCase):
    def test_open_load_search_and_sell(self):
        self.assertEqual(self.call("GET", "/api/settings/hospital-store"), {"enabled": False})
        line = {"item_id": self.pan, "units": 4, "expiry_date": self.expiry, "batch_no": "A", "pack_cost": 2400,
                "pack_price": 3000}
        self.call("POST", "/api/hospital-store/opening", 409, json={"lines": [line], "ref": "manual-api-0001"})
        self.call("PUT", "/api/settings/hospital-store", json={"enabled": True})
        r = self.call("POST", "/api/hospital-store/opening", json={"lines": [line], "ref": "manual-api-0001"})
        self.assertEqual((r["lines"], r["units"], r["cost"]), (1, 4, 4800))
        self.call("POST", "/api/hospital-store/opening", 409, json={"lines": [line], "ref": "manual-api-0001"})
        self.call("POST", "/api/hospital-store/opening", 422, json={"lines": [{**line, "units": 0}], "ref": "manual-api-0002"})
        st = self.call("GET", "/api/hospital-store/stock")
        self.assertEqual((st["units"], st["lots"]), (4, 1))
        self.call("POST", "/api/hospital-store/import", 422, json={"text": "a,b\n1,2\n"})
        # a pharmacy invoice: the search shows the pharmacy's 20 only; a hospital invoice: the hospital's 4
        cust = self.call("POST", "/api/customers", 201, json={"name": "مستشفى تجربة"})["id"]
        # Codex H8 (10/12/2026): the advance is the agreed 10,000 a branch, not a setting - this sent 0 to keep the
        # net simple, and the screen now saves the customer only
        self.call("PUT", "/api/settings/hikma-claim", json={"branch": "shibin", "customer_id": cust})
        sid = self.call("POST", "/api/sales", 201, json={})["id"]
        q = self.call("GET", f"/api/items?q=Panadol&sale={sid}")
        self.assertEqual(next(x for x in q if x["id"] == self.pan)["stock_qty"], 20)
        d = self.call("PATCH", f"/api/sales/{sid}", json={"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.assertEqual((d["stock_owner"], d["customer_id"], d["hikma_branch"]), ("hospital", cust, "shibin"))
        q = self.call("GET", f"/api/items?q=Panadol&sale={sid}")
        self.assertEqual(next(x for x in q if x["id"] == self.pan)["stock_qty"], 4)
        self.call("POST", f"/api/sales/{sid}/lines", 409, json={"item_id": self.pan, "units": 5})
        d = self.call("POST", f"/api/sales/{sid}/lines", json={"item_id": self.pan, "units": 2})
        self.assertEqual(d["lines"][0]["allocations"][0]["batch_no"], "HK-A")
        card = self.call("GET", f"/api/items/{self.pan}/card")
        self.assertEqual((card["stock_qty"], card["hospital_qty"]), (20, 4))
