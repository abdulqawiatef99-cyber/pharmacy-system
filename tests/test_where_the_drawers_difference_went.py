"""«الفلوس راحت فين» and what the drawer's count found missing.

The report lists every movement of the drawer and the accounts, and the difference a count of the main treasury found. The
difference found when a shift is counted was nowhere in it: the shortage left the drawer, and the period's in and out did
not come to the money that is there. Invented figures."""
from app.finance import money
from tests.helpers import today
from tests.test_money_accounts import MoneyCase


class TestTheDrawersDifference(MoneyCase):
    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 10000)                 # the first shift: money that was there before the program, not income
        self.start = 10000
        self.sell(units=2)                            # 40.00

    def report(self, by="day"):
        return money.summary(self.db, self.m, today(), today(), by=by)["periods"][0]

    def kinds(self):
        return {k["kind"]: (k["in"], k["out"], k["flow"]) for k in self.report()["by_kind"]}

    def there(self):
        """All the money there is now: the drawer, the treasury, the bank."""
        return money.drawer_balance(self.db, self.ctx)["balance"] + self.bal(self.t) + self.bal(self.bank)

    def test_a_shortage_and_an_overage_are_in_it_and_the_period_comes_to_the_money_there(self):
        self.close_shift(counted=13500, float_left=10000, note="ناقص خمسة")
        self.assertEqual(self.kinds()["shift_difference"], (0, 500, True))
        self.assertEqual(self.start + self.report()["net"], self.there())
        self.cd.open(self.ctx, 10000)
        self.close_shift(counted=10025, float_left=10000, note="زيادة ربع")
        self.assertEqual(self.kinds()["shift_difference"], (25, 500, True))
        self.assertEqual(self.start + self.report()["net"], self.there())
        drawer = {p["place"]: (p["in"], p["out"]) for p in self.report()["by_place"]}[money.DRAWER_NAME]
        self.assertEqual(drawer, (4025, 500))
        self.assertEqual(self.report(by="month")["net"], self.report()["net"])

    def test_what_was_left_and_not_found_at_the_next_opening(self):
        self.close_shift(counted=14000, float_left=10000)
        self.assertNotIn("shift_difference", self.kinds())           # it balanced: no empty line
        self.cd.open(self.ctx, 9700)
        self.assertEqual(self.kinds()["shift_difference"], (0, 300, True))
        self.assertEqual(self.start + self.report()["net"], self.there())
