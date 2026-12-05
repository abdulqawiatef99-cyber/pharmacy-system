"""Review full-2026-12-04 M-130: restoring the "cash" settings group from another PC's backup copied the money
limits as they came. Each one is now checked with the rules the screens enforce; a bad value is dropped and
reported instead of being written. Synthetic snapshot only."""
from app.core import device_settings
from tests.test_api import APICase


class TestRestoredMoneySettingsAreChecked(APICase):
    def apply(self, settings: dict) -> dict:
        with self.db.transaction():
            return device_settings._apply(self.db, self.ctx.org_id, {"settings": settings, "channels": []},
                                          ["cash"])

    def stored(self, key: str):
        r = self.db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (self.ctx.org_id, key))
        return r["value"] if r else None

    def test_a_wild_float_and_a_bad_rounding_are_dropped_not_copied(self):
        changed = self.apply({"float_target": '{"10000": 999999999}', "invoice_rounding": "17",
                              "return_window_days": "400", "line_order": "backwards",
                              "manager_expense_limit": "abc"})
        self.assertEqual(self.stored("float_target"), None)
        self.assertEqual(self.stored("invoice_rounding"), None)
        self.assertEqual(self.stored("return_window_days"), None)
        self.assertEqual(self.stored("line_order"), None)
        self.assertEqual(self.stored("manager_expense_limit"), None)
        dropped = {list(d)[0] for d in changed["cash_dropped"]}
        self.assertEqual(dropped, {"float_target", "invoice_rounding", "return_window_days", "line_order",
                                   "manager_expense_limit"})

    def test_good_values_are_still_restored(self):
        self.apply({"float_target": '{"10000": 30000, "coins": 5000}', "invoice_rounding": "25",
                    "return_window_days": "14", "line_order": "entry", "manager_expense_limit": "50000"})
        self.assertEqual(self.stored("invoice_rounding"), "25")
        self.assertEqual(self.stored("return_window_days"), "14")
        self.assertEqual(self.stored("line_order"), "entry")
        self.assertEqual(self.stored("manager_expense_limit"), "50000")
        self.assertIn("10000", self.stored("float_target"))

    def test_a_fractional_or_negative_fraction_float_is_refused_and_the_old_one_kept(self):
        # Codex P1 on #630: a fraction of a piastre was cut off (30000.9 -> 30000, -0.5 -> 0) instead of refused
        self.apply({"float_target": '{"10000": 20000}'})
        before = self.stored("float_target")
        for bad in ('{"10000": 30000.9}', '{"coins": -0.5}', '{"10000": true}'):
            changed = self.apply({"float_target": bad})
            self.assertEqual(self.stored("float_target"), before, bad)
            self.assertEqual({list(d)[0] for d in changed.get("cash_dropped", [])}, {"float_target"}, bad)
