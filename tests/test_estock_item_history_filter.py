"""Item movement report (و): the E-Stock section must filter the whole archive, not the newest 500 rows.

Codex P2 on #666: the screen asked for the newest 500 E-Stock movements and filtered that window afterwards,
so a movement older than those 500 never reached the period or the type filter. The archive here holds 521
sales of one item in November 2026 plus one purchase of it in October 2026 and one return in October, so the
purchase and the return sit outside the newest 500. Synthetic data only.
"""
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from starlette.testclient import TestClient

from app import config
from app.api.app import create_app
from app.core.errors import ValidationFailed
from app.dataimport import estock_archive, estock_db
from app.dataimport import estock_history as h
from app.purchasing.service import Purchasing
from tests.helpers import OWNER_PW
from tests.test_api import H
from tests.test_estock_db_import import Base, base_tables

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"
ITEM = "100"                       # Testamol 500 Tab (E-Stock product 1)
NEWEST = 500


def tables_with_many_sales():
    """The base synthetic export, with 521 sales of product 1 dated after the October purchase and return."""
    t = base_tables()
    t["Sales_header"] = [{"sales_id": "1", "store_id": "1", "customer_id": "1", "total_bill_net": "54.0000",
                          "insert_date": "2026-11-18T11:00:00.000", "ticket_name": "", "ticket_id": "",
                          "ticket_num": ""}]
    t["Branches_sales_details"] = [{"branch_id": "3", "details_id": "1", "sales_id": "1", "product_id": "1",
                                    "amount": "1", "sale_unit_change": "3", "sale_unit": "1",
                                    "sell_price": "30.0000", "insert_date": "2026-11-18T11:00:00.000"}]
    for i in range(520):                         # one invoice each, a minute apart, all newer than October
        sid, when = str(1000 + i), f"2026-11-19T{i // 60:02d}:{i % 60:02d}:00.000"
        t["Sales_header"].append({"sales_id": sid, "store_id": "1", "customer_id": "1",
                                  "total_bill_net": "30.0000", "insert_date": when, "ticket_name": "",
                                  "ticket_id": "", "ticket_num": ""})
        t["Branches_sales_details"].append({"branch_id": "3", "details_id": str(1000 + i), "sales_id": sid,
                                            "product_id": "1", "amount": "1", "sale_unit_change": "3",
                                            "sale_unit": "1", "sell_price": "30.0000", "insert_date": when})
    t["Back_sales_header"] = [{"back_sales_id": "1", "sales_id": "1", "customer_id": "1",
                               "total_bill_net": "30.0000", "insert_date": "2026-10-15T12:00:00.000",
                               "bill_number": "R-1"}]
    t["Purchase_header"] = [{"purchase_id": "1", "vendor_id": "1", "total_bill": "500.0000",
                             "bill_date": "2026-10-01T09:00:00.000", "insert_date": "2026-10-01T09:00:00.000",
                             "bill_number": "P-77"}]
    return t


def archive_rows(archive: Path, table: str, where: str = "") -> int:
    """A count straight from the archive file, independent of anything the program computes."""
    with sqlite3.connect(f"file:{archive}?mode=ro", uri=True) as con:
        return con.execute(f'SELECT count(*) FROM "e_{table}" {where}').fetchone()[0]


class TestFilterReachesPastTheWindow(Base):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.run_import(tables=tables_with_many_sales())["ok"])
        self.item_id = self.item(ITEM)["id"]

    def test_unfiltered_still_returns_the_same_newest_500(self):
        rows = h.item_history(self.db, self.ctx, self.item_id)
        self.assertEqual(len(rows), NEWEST)
        self.assertEqual({r["estock_id"] for r in rows}, {str(1000 + i) for i in range(20, 520)})
        self.assertEqual({r["kind"] for r in rows}, {"sale"})
        self.assertEqual([r["estock_id"] for r in rows],
                         sorted((r["estock_id"] for r in rows), key=lambda s: -int(s)))

    def test_the_type_and_period_filter_reach_a_movement_older_than_the_500(self):
        archive = self.tmp / estock_archive.NAME
        self.assertEqual(archive_rows(archive, "Purchase_details", "WHERE product_id='1'"), 1)
        rows = h.item_history(self.db, self.ctx, self.item_id, kind="purchase",
                              date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual([(r["kind"], r["bill_number"]) for r in rows], [("purchase", "P-77")])
        self.assertEqual(len(rows), archive_rows(archive, "Purchase_details", "WHERE product_id='1'"))

    def test_a_period_alone_also_reaches_back(self):
        rows = h.item_history(self.db, self.ctx, self.item_id, date_from="2026-10-01", date_to="2026-10-31")
        self.assertEqual({r["kind"] for r in rows}, {"purchase", "sale_return"})
        self.assertEqual({r["day"] for r in rows}, {"2026-10-01", "2026-10-15"})

    def test_a_filter_that_matches_nothing_returns_nothing(self):
        self.assertEqual(h.item_history(self.db, self.ctx, self.item_id, date_from="2026-01-01",
                                        date_to="2026-01-31"), [])

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(ValidationFailed):
            h.item_history(self.db, self.ctx, self.item_id, kind="nonsense")


class TestHistoryRoute(Base):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.run_import(tables=tables_with_many_sales())["ok"])
        self.item_id = self.item(ITEM)["id"]
        self.s = replace(config.load(), upload_dir=self.tmp / "up", anthropic_api_key=None, data_dir=self.tmp,
                         backup_dir=self.tmp / "backups")
        self.app = create_app(self.db, self.s, Purchasing(self.db, self.s))
        self.c = TestClient(self.app)
        r = self.c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PW}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_route_passes_the_filter_to_the_archive(self):
        r = self.c.get(f"/api/estock/items/{self.item_id}/history?from=2026-10-01&to=2026-10-31&kind=purchase",
                       headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(x["kind"], x["bill_number"]) for x in r.json()["history"]], [("purchase", "P-77")])

    def test_without_a_filter_the_route_answers_as_before(self):
        rows = self.c.get(f"/api/estock/items/{self.item_id}/history", headers=H).json()["history"]
        self.assertEqual(len(rows), NEWEST)
        self.assertEqual({x["kind"] for x in rows}, {"sale"})


class TestScreenSendsTheFilter(unittest.TestCase):
    def test_app_js_asks_for_the_period_and_the_kind_instead_of_filtering_the_window(self):
        js = APP_JS.read_text(encoding="utf-8")
        self.assertIn("/history?from=${lastFrom}&to=${lastTo}", js)
        self.assertIn("&kind=${kinds[0]}", js)
        self.assertNotIn('rows.filter((r) => kinds.includes(r.kind) && r.day && r.day >= lastFrom', js)
