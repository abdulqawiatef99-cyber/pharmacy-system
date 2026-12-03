"""Review c-purchasing item 4: the old «اقتراح الطلبية» API is gone; the purchase plan replaces it.

The old screen (smart_order) read only the program's purchase lines, so an item bought before the move (E-Stock
archive only) showed «بدون مورد سابق» there while the plan screen (purchase_plan) found its supplier. The web
screen stopped calling it in U4-2; its two routes were still served and gave a second, different answer."""
from pathlib import Path

from tests.test_owner_plan_priority_1_2 import PlanCase

APP_JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "app.js").read_text(encoding="utf-8")


class TestOldOrderRouteGone(PlanCase):
    def test_old_smart_order_routes_are_not_served(self):
        self.call("GET", "/api/procurement/smart?scope=all", 404)
        self.call("POST", "/api/procurement/order.xlsx", 404,
                  json={"groups": [{"supplier_id": None, "lines": [{"item_id": self.pan, "packs": 2}]}]})

    def test_the_plan_screen_still_serves_the_order(self):
        self.assertIn("rows", self.call("GET", "/api/procurement/plan?scope=all"))
        self.call("POST", "/api/procurement/plan.xlsx", 422, json={"groups": []})
        self.assertIn("/api/procurement/plan", APP_JS)
        self.assertNotIn("/api/procurement/smart", APP_JS)
        self.assertNotIn("/api/procurement/order.xlsx", APP_JS)


if __name__ == "__main__":
    import unittest
    unittest.main()
