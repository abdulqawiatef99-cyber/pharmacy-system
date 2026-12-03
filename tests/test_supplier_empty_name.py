"""Review c-purchasing 16: an empty name in a supplier edit was ignored silently. Synthetic data only."""
from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.procurement import suppliers as sup
from tests.helpers import DBTestCase


class TestSupplierEmptyName(DBTestCase):
    def test_an_empty_name_is_refused_and_nothing_changes(self):
        sid = cat.create_supplier(self.db, self.ctx, name="مورد تجربة")
        for blank in ("", "   ", None):
            with self.assertRaises(ValidationFailed):
                sup.update(self.db, self.ctx, sid, {"name": blank, "phone": "0100"})
        row = self.db.one("SELECT name, phone FROM suppliers WHERE id=?", (sid,))
        self.assertEqual((row["name"], row["phone"]), ("مورد تجربة", None))
        sup.update(self.db, self.ctx, sid, {"name": "مورد تجربة 2"})
        self.assertEqual(self.db.one("SELECT name FROM suppliers WHERE id=?", (sid,))["name"], "مورد تجربة 2")
