"""A capability is a column this server has, not a migration number (review 22/12/2026).

The screen for «ضريبة العلبة» decided support by comparing the migration number, and drew a field the server
silently dropped: ten boxes at 14 each were stored as 14. These tests keep the list honest against the schema, and
keep a field the server does not have out of it.
"""
from __future__ import annotations

from app.core import capabilities as caps
from tests.test_api import APICase


class TestTheCapabilityList(APICase):
    def test_every_name_points_at_a_column_the_migrations_create(self):
        for name, (table, column) in caps.FIELDS.items():
            with self.subTest(name=name):
                cols = {r["name"] for r in self.db.all(f"PRAGMA table_info({table})")}
                self.assertTrue(cols, f"{table} is not a table in the migrated schema")
                self.assertIn(column, cols, f"{name} claims {table}.{column}, which the schema does not have")

    def test_the_tax_of_one_box_is_offered_with_its_column(self):
        """The column arrived with 0066, so its name arrives with it."""
        self.assertEqual(caps.FIELDS["purchase_unit_tax_milli"], ("purchase_invoice_lines", "unit_tax_milli"))

    def test_a_field_the_server_does_not_store_is_not_offered(self):
        """The net with three decimals is not in this tree, so no screen may be told it is."""
        self.assertNotIn("purchase_unit_net_price_milli", caps.names())
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(purchase_invoice_lines)")}
        self.assertNotIn("unit_net_price_milli", cols, "if the column arrives, the capability must arrive with it")

    def test_the_health_screen_reads_the_same_list(self):
        r = self.c.get("/api/health")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["capabilities"], caps.names())
