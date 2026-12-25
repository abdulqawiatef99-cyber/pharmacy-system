"""«ارفعها من الرف» is said of what still stands there (the owner's second day, 24/12/2026). A lot put apart for its supplier keeps its balance until he
takes it: the first screen and the day's notice told him to take off the shelf the three lots he had just put in the register. Invented data only."""
from datetime import timedelta

from app.core import daily
from app.procurement import expired_returns as er
from app.reports import service as reports
from tests.test_expired_returns import TODAY, Expired


class TestOffTheShelf(Expired):
    def setUp(self):
        super().setUp()
        self.one, self.two = self.item("Zan One"), self.item("Zan Two")
        self.buy(self.one, 3, 8000), self.buy(self.two, 2, 5000)
        self.expire(self.one), self.expire(self.two)

    def said(self):
        """The lots that the first screen says to take off the shelf."""
        return [int(a["text"].split()[0]) for a in reports.home(self.db, self.ctx)["alerts"] if "ارفعها من الرف" in a["text"]]

    def test_the_first_screen(self):
        self.assertEqual(self.said(), [2])
        first, second = self.board()["waiting"]
        er.set_aside(self.db, self.ctx, [self.line(first, qty_base=1)])                   # one box of the lot is apart, the others stand there
        self.assertEqual(self.said(), [2])
        rows = self.apart()
        self.assertEqual(self.said(), [])
        self.assertNotIn("خلال 30 يومًا", " ".join(a["text"] for a in reports.home(self.db, self.ctx)["alerts"]))      # nor do they become «ends within 30 days»
        self.assertEqual(reports.expiry_strip(self.db, self.ctx, 6)["expired"], 2)         # the strip and the list it opens still hold every expired lot
        er.undo(self.db, self.ctx, rows[0])
        self.assertEqual(self.said(), [1])

    def test_the_notice_of_the_day(self):
        self.apart()
        daily.run(self.db, TODAY)
        self.assertEqual(self.db.one("SELECT count(*) n FROM notifications WHERE kind='expired_stock'")["n"], 0)
        third = self.item("Zan Three")
        self.buy(third, 1, 4000)
        self.expire(third)
        daily.run(self.db, TODAY + timedelta(days=1))
        self.assertEqual([r["title"].split()[0] for r in self.db.all("SELECT title FROM notifications WHERE kind='expired_stock'")], ["1"])


del Expired                                                                                # its own tests run in their own file


if __name__ == "__main__":
    import unittest
    unittest.main()
