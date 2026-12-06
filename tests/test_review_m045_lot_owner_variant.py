"""Review full-2026-12-04, M-045 (P2): get_or_create_batch matched a lot on item, number and expiry only, so a
returned unit could land in a hospital lot - which the sale screen never sells from, so it vanished with no error
- and a lot with several price variants always resolved to variant 0. The lookup now keeps to the owner it is
asked for and, when the caller knows the price, to the variant carrying that price. Fails on 3670561."""
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.core.permissions import Context
from app.db import MIGRATIONS_DIR, Database, new_id
from app.inventory import service as inv
from tests.helpers import DBTestCase


class TestLotOwnerAndVariant(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "location": "A1"})

    def test_a_returned_unit_does_not_vanish_into_the_hospital_lot(self):
        # This is the guard, and it runs on plain develop too: it uses only the calls develop has, sets the lot
        # owner the way the hospital import does (raw SQL), and then does what the E-Stock return does - the same
        # get_or_create_batch call for the same number and expiry. On develop that call hands back the hospital
        # lot, the returned unit is posted there, and the shelf the sale screen reads stays empty: the assertion
        # is the failure, not a TypeError from a keyword develop does not know (M-045 review).
        with self.db.transaction():
            hospital = inv.get_or_create_batch(self.db, self.ctx, self.item, "B1", "2028-01-31")
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (hospital,))
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=3, batch_id=hospital,
                              movement_type="opening", unit_cost=Decimal("2"))
        with self.db.transaction():
            back = inv.get_or_create_batch(self.db, self.ctx, self.item, "B1", "2028-01-31")
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=2, batch_id=back,
                              movement_type="sale_return", unit_cost=Decimal("2"))
        self.assertEqual(self.db.one("SELECT owner FROM batches WHERE id=?", (hospital,))["owner"], "hospital")
        self.assertNotEqual(back, hospital, "المرتجع دخل لوت المستشفى بدل لوت الصيدلية")
        self.assertEqual(self.db.one("SELECT owner FROM batches WHERE id=?", (back,))["owner"], "pharmacy")
        # the returned units are on the shelf the sale screen reads: the pharmacy's own stock, not the hospital's
        pharmacy = self.db.one(
            "SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
            " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=?" + inv.PHARMACY_OWNED,
            (self.ctx.org_id, self.ctx.branch_id, self.item))["q"]
        self.assertEqual(pharmacy, 2, f"المرتجع دخل لوت المستشفى والبيع اترفض: الكمية المتاحة للبيع {pharmacy}")

    def test_a_hospital_call_keeps_using_its_own_lot(self):
        # exercises the new owner= argument, so it cannot run on develop by design; the guard above is the test
        # that must catch a regression.
        with self.db.transaction():
            first = inv.get_or_create_batch(self.db, self.ctx, self.item, "H9", "2028-06-30", owner="hospital")
            again = inv.get_or_create_batch(self.db, self.ctx, self.item, "H9", "2028-06-30", owner="hospital")
        self.assertEqual(first, again)                       # no duplicate hospital lot on a re-run

    def test_the_price_variant_that_carries_the_price_is_the_one_used(self):
        with self.db.transaction():
            cheap = inv.get_or_create_batch(self.db, self.ctx, self.item, "V1", "2027-12-31")
            self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (1000, cheap))
            dear = inv.get_or_create_batch(self.db, self.ctx, self.item, "V1", "2027-12-31", public_price=1500)
            self.assertNotEqual(dear, cheap)                 # a new variant, not variant 0
            self.db.execute("UPDATE batches SET public_price=? WHERE id=?", (1500, dear))
        self.assertEqual(inv.get_or_create_batch(self.db, self.ctx, self.item, "V1", "2027-12-31",
                                                 public_price=1500), dear)
        self.assertEqual(inv.get_or_create_batch(self.db, self.ctx, self.item, "V1", "2027-12-31",
                                                 public_price=1000), cheap)


class TestAnOldDatabase(unittest.TestCase):
    """The E-Stock import runs on a database that is still at an older schema and only upgrades after it, so
    get_or_create_batch has to work before 0045 created price_variant. The launch-candidate upgrade died here
    with «no such column: price_variant» (tests/test_upgrade_0036_to_candidate.py), which is the real flow for a
    pharmacy upgrading from an old database, not only a test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pharm-0044-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        old = self.tmp / "migrations-0044"
        old.mkdir()
        for f in MIGRATIONS_DIR.glob("*.sql"):
            if f.name[:4] <= "0044":
                shutil.copy2(f, old / f.name)
        self.db = Database(self.tmp / "pharmacy.db")
        self.db.migrate(old)
        org = accounts.create_organization(self.db, name="صيدلية تجريبية", owner_username="owner",
                                           owner_full_name="Owner", owner_password="Staff-Pass-2026")
        access = accounts.effective_access(self.db, org["org_id"], org["owner_user_id"])
        self.ctx = Context(user_id=org["owner_user_id"], org_id=org["org_id"], branch_id=org["branch_id"], **access)
        self.item = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO items (id, org_id, name_norm, dedupe_key) VALUES (?,?,?,?)",
                            (self.item, self.ctx.org_id, "panadol", "panadol"))

    def test_the_schema_is_really_before_0045(self):
        cols = [r["name"] for r in self.db.all("PRAGMA table_info(batches)")]
        self.assertIn("owner", cols)                    # 0039 is there
        self.assertNotIn("price_variant", cols)         # 0045 is not

    def test_a_lot_is_created_and_found_before_0045(self):
        with self.db.transaction():
            first = inv.get_or_create_batch(self.db, self.ctx, self.item, "B1", "2028-01-31")
        self.assertIsNotNone(first)
        self.assertEqual(self.db.one("SELECT owner FROM batches WHERE id=?", (first,))["owner"], "pharmacy")
        self.assertEqual(inv.get_or_create_batch(self.db, self.ctx, self.item, "B1", "2028-01-31"), first)


class TestTheOrdering(DBTestCase):
    def setUp(self):
        super().setUp()
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500mg 24 tab", "location": "A1"})

    def test_without_a_known_price_the_lowest_variant_is_the_one_used(self):
        with self.db.transaction():
            cheap = inv.get_or_create_batch(self.db, self.ctx, self.item, "O1", "2027-06-30", public_price=1000)
            dear = inv.get_or_create_batch(self.db, self.ctx, self.item, "O1", "2027-06-30", public_price=2000)
            self.assertNotEqual(cheap, dear)
        # no price to go by: price_variant then rowid decides, so the first variant of the lot
        self.assertEqual(inv.get_or_create_batch(self.db, self.ctx, self.item, "O1", "2027-06-30"), cheap)
        self.assertEqual(self.db.one("SELECT price_variant FROM batches WHERE id=?", (cheap,))["price_variant"], 0)


if __name__ == "__main__":
    unittest.main()
