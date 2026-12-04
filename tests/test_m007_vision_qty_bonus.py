"""M-007: invoice photo import must not raise NameError on a bonus qty like '10+2' or an empty qty."""
from app.purchasing.importers import ai_vision
from tests.helpers import DBTestCase


class TestM007VisionQtyBonus(DBTestCase):
    def _one(self, qty):
        inv = ai_vision.from_json({"invoice_no": "1", "lines": [{"raw_name": "Panadol 500", "qty": qty,
                                                                 "public_price": 10}]}, "m")
        return inv.lines[0]

    def test_vision_bonus_qty_is_split(self):
        line = self._one("10+2")
        self.assertEqual((line.qty, line.bonus_qty), (10, 2))

    def test_vision_missing_qty_does_not_raise(self):
        line = self._one(None)
        self.assertIsNone(line.qty)
