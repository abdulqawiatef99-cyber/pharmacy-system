"""Corrupt-looking rows in a read taken while E-Stock runs (cashier PC 19/11 15:34, Sales_details read with
NOLOCK: sales_id -7.4e18, product_id -1.57e19, amount -1.7e212, sell_price 7.66e14, disc_money -3.0e14,
exp_date 8009-02-07, update_date 0247-05-12). They are never imported as money: they go to their own table in
the archive, out of every history read, return and report, with a clear owner line. Synthetic values only."""
import sqlite3
from contextlib import closing
from pathlib import Path

from app.dataimport import estock_archive, estock_db, estock_history
from tests.test_estock_db_import import Base, base_tables

GOOD = {"details_id": "1", "sales_id": "1", "product_id": "1", "amount": "1", "sale_unit_change": "3",
        "sell_price": "30.0000", "total_sell": "30.0000", "disc_money": "0", "exp_date": "2027-05-01T00:00:00",
        "insert_date": "2026-11-18T11:00:00.000", "update_date": "2026-11-18T11:00:00.000"}
BAD = [dict(GOOD, details_id="2", sales_id="-7.4e18"),
       dict(GOOD, details_id="3", product_id="-1.57e19"),
       dict(GOOD, details_id="4", amount="-1.7e212"),
       dict(GOOD, details_id="5", sell_price="7.66e14", total_sell=""),
       dict(GOOD, details_id="6", disc_money="-3.0e14"),
       dict(GOOD, details_id="7", exp_date="8009-02-07T00:00:00"),
       dict(GOOD, details_id="8", update_date="0247-05-12T00:00:00"),
       dict(GOOD, details_id="-9223372036854775000")]


def tables():
    t = base_tables()
    t["Sales_details"] = [GOOD] + BAD
    return t


class TestQuarantine(Base):
    def test_impossible_rows_are_found_with_their_reason(self):
        ex = estock_db.Export(self.export(tables()))
        q = ex.quarantined("Sales_details")
        self.assertEqual(len(q), len(BAD))
        self.assertNotIn(0, q)                                     # the good line stays
        reasons = " ".join(q.values())
        for col in ("sales_id", "product_id", "amount", "sell_price", "disc_money", "exp_date", "update_date",
                    "details_id"):
            self.assertIn(col, reasons)
        self.assertEqual([r["details_id"] for r in ex.rows("Sales_details")], ["1"])   # the plan never sees them

    def test_the_move_runs_and_they_never_become_money(self):
        res = self.run_import(tables=tables())
        self.assertTrue(res["ok"], res["reconciliation"]["mismatches"])
        self.assertNotIn("7660", " ".join(d["estock_value"] for d in res["plan"].dq if d["field"] == "line value"))
        h = res["reconciliation"]["history_quarantined"]
        self.assertEqual(h["Sales_details"], len(BAD))
        with closing(sqlite3.connect(self.tmp / estock_archive.NAME)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM "e_Sales_details"').fetchone()[0], 1)
            self.assertEqual(con.execute('SELECT count(*) FROM "q_Sales_details"').fetchone()[0], len(BAD))
            self.assertTrue(con.execute('SELECT _reason FROM "q_Sales_details" LIMIT 1').fetchone()[0])
        lines = estock_history.invoice(self.db, self.ctx, "sale", "1")["lines"]
        self.assertEqual(len(lines), 1)                            # the old invoice shows the good line only

    def test_the_owner_reads_one_plain_line_per_table(self):
        res = self.run_import(tables=tables())
        owner = Path(res["reports"]["owner"]).read_text(encoding="utf-8-sig")
        sec = owner[owner.index("١. محتاج قرارك"):owner.index("٢. المطابقة")]
        self.assertIn("قيم مستحيلة", sec)
        self.assertIn("Sales_details", sec)
        self.assertIn("8 سطر", sec)
        self.assertIn("إي ستوك مقفول", sec)
        q = [d for d in res["plan"].dq if d["field"] == "impossible values"]
        self.assertEqual([d["value_egp"] for d in q], [""])          # no value: it is not money

    def test_a_clean_export_quarantines_nothing(self):
        res = self.run_import()
        self.assertEqual(res["reconciliation"]["history_quarantined"], {})


class TestCodexReview380(Base):
    """Codex on #380 @da19e69 (each failed before the fix)."""

    def test_p1_an_invoice_whose_return_history_is_quarantined_cannot_be_refunded(self):
        from app.core.errors import Conflict
        from app.sales import estock_returns as er
        from app.sales.cash import CashDrawer
        t = base_tables()
        t["Back_Sales_details"][0]["update_date"] = "0247-05-12T00:00:00"        # its prior return is unknown now
        self.assertTrue(self.run_import(tables=t)["ok"])
        CashDrawer(self.db).open(self.ctx, 0)
        with self.assertRaises(Conflict) as e:
            er.return_items(self.db, self.ctx, "1", {"1": 1}, reason="مرتجع عميل", key="k1")
        self.assertEqual(e.exception.code, "estock_history_quarantined")
        self.assertFalse(self.db.one("SELECT 1 FROM cash_movements WHERE kind='refund'"))

    def test_p2_an_archive_built_before_quarantine_is_rebuilt_not_reused(self):
        from app.dataimport import estock_archive
        folder = self.export(tables())
        ex = estock_db.Export(folder)
        path = self.tmp / "old.sqlite"
        estock_archive.build(ex, path, {}, org_id=self.ctx.org_id)
        import os
        os.chmod(path, 0o644)
        with closing(sqlite3.connect(path)) as con, con:                     # what the old version left
            con.execute("UPDATE meta SET value='1' WHERE key='format'")
            con.execute('DROP TABLE "q_Sales_details"')
            con.execute('INSERT INTO "e_Sales_details" ("details_id") VALUES (\'2\')')
        estock_archive.build(estock_db.Export(folder), path, {}, org_id=self.ctx.org_id)
        with closing(sqlite3.connect(path)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM "e_Sales_details"').fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='format'").fetchone()[0],
                             estock_archive.FORMAT)


class TestAReturnWithNoReadableInvoiceNumber(Base):
    """It could be any invoice's, so it had refused every old invoice in the pharmacy (40 of 40 tried on the live PC,
    22/12/2026). It holds the ones it can belong to, by what the row still says, and a sale's row holds nobody else's."""

    def world(self, loose=None, first_back="0", **more):
        """Invoice 2 is a box of product 1, invoice 3 a strip of product 3, both sold on 5 November. `first_back`: what the
        sold line of invoice 1 says came back (its return document is there anyway)."""
        t = base_tables()
        line = t["Branches_sales_details"][0]
        line["back_amount"] = first_back
        at = "2026-11-05T12:00:00"
        t["Sales_header"] = [t["Sales_header"][0]] + [
            {**t["Sales_header"][0], "sales_id": s, "total_bill_net": n, "bill_cash": n, "customer_id": "0", "insert_date": at}
            for s, n in (("2", "30.0000"), ("3", "70.0000"))]
        t["Branches_sales_details"] += [
            {**line, "details_id": "5", "sales_id": "2", "insert_date": at, "back_amount": "0"},
            {**line, "details_id": "6", "sales_id": "3", "product_id": "3", "sale_unit_change": "2", "sale_unit": "2",
             "sell_price": "70.0000", "insert_date": at, "back_amount": "0"}]
        if loose is not None:
            t["Back_Sales_details"].append({"back_sales_id": "2", "sales_id": "-7.4e18", "product_id": "1", "back_amount": "1",
                                            "back_price": "30.0000", **loose})
        for name, rows in more.items():
            t[name] = [*t[name], *rows]
        self.assertTrue(self.run_import(tables=t)["ok"])

    def held(self):
        from app.core.errors import Conflict
        from app.sales import estock_returns as er
        out = []
        for sid in ("1", "2", "3"):
            try:
                er.invoice_lines(self.db, self.ctx, sid)
            except Conflict as e:
                self.assertEqual(e.code, "estock_history_quarantined")
                out.append(sid)
        return out

    def test_it_holds_the_invoices_of_its_product_and_the_others_are_refunded(self):
        from app.sales import estock_returns as er
        from app.sales.cash import CashDrawer
        self.world({})
        self.assertEqual(self.held(), ["1", "2"])
        CashDrawer(self.db).open(self.ctx, 10000)
        done = er.return_items(self.db, self.ctx, "3", {"6": 7}, reason="مرتجع عميل", key="k3")
        self.assertEqual(done["refund"], 7000)

    def test_its_other_half_names_the_invoice(self):
        self.world({}, Back_sales_header=[{"back_sales_id": "2", "sales_id": "1", "customer_id": "1", "total_bill_net": "30.0000"}])
        self.assertEqual(self.held(), ["1"])

    def test_the_head_of_a_return_is_named_by_its_lines(self):
        self.world({"sales_id": "2"}, Back_sales_header=[{"back_sales_id": "2", "sales_id": "-7.4e18", "customer_id": "1",
                                                          "total_bill_net": "30.0000"}])
        self.assertEqual(self.held(), ["2"])

    def test_a_return_older_than_the_sale_is_not_of_it(self):
        for day, held in (("2026-11-04T10:00:00", False), ("2026-11-05T10:00:00", True), ("0247-05-12T10:00:00", True)):
            with self.subTest(day):
                self.setUp()
                self.world({"insert_date": day})
                self.assertEqual("2" in self.held(), held)

    def test_a_day_that_is_no_day_frees_nobody(self):
        """Codex on 922: a damaged day reads as text before any other, and says nothing of what came before what."""
        for day in ("2026-00-00T00:00:00", "2026-02-30T10:00:00", "2026-1105 T10:00", "2026-W44-1"):
            with self.subTest(day):
                self.setUp()
                self.world({"insert_date": day})
                self.assertEqual(self.held(), ["1", "2"])

    def test_an_invoice_whose_own_day_is_damaged_is_not_freed_by_it(self):
        self.world({"insert_date": "2026-11-04T10:00:00"}, Branches_sales_details=[
            {**base_tables()["Branches_sales_details"][0], "details_id": "7", "sales_id": "4", "back_amount": "0"}],
            Sales_header=[{**base_tables()["Sales_header"][0], "sales_id": "4", "customer_id": "0", "insert_date": "2026-99-99T12:00:00"}])
        from app.core.errors import Conflict
        from app.sales import estock_returns as er
        with self.assertRaises(Conflict) as e:
            er.invoice_lines(self.db, self.ctx, "4")
        self.assertEqual(e.exception.code, "estock_history_quarantined")

    def test_a_row_that_says_nothing_holds_them_all(self):
        for loose in ({"product_id": "-3.1e20"}, {"product_id": "99999"}, {"product_id": "-3.1e20", "back_sales_id": "-1e30"}):
            with self.subTest(loose):
                self.setUp()
                self.world(loose)
                self.assertEqual(self.held(), ["1", "2", "3"])

    def test_a_sale_row_with_no_number_holds_nobody_else(self):
        line = {"branch_id": "3", "details_id": "9", "sales_id": "-7.4e18", "product_id": "1", "amount": "1"}
        self.world(None, Branches_sales_details=[line], Sales_header=[{"sales_id": "-7.4e18", "store_id": "1", "customer_id": "1"}])
        self.assertEqual(self.held(), [])

    def test_a_product_with_no_readable_number_frees_nobody(self):
        """The old list of items is not cleaned at the move: a damaged number there is not the number of a damaged return."""
        for number in ("-7.4e18", "0", ""):
            with self.subTest(number):
                self.setUp()
                self.world({"product_id": "-3.1e20"}, Products=[{**base_tables()["Products"][0], "product_id": number}])
                self.assertEqual(self.held(), ["1", "2", "3"])

    def test_a_document_of_another_product_names_nobody(self):
        """The row says product 1; document 9 is a return of invoice 3, which holds product 3 only: one of the two is wrong."""
        self.world({"back_sales_id": "9"}, Back_sales_header=[{"back_sales_id": "9", "sales_id": "3", "customer_id": "0", "total_bill_net": "70.0000"}])
        self.assertEqual(self.held(), ["1", "2"])

    def test_a_day_years_before_the_first_sale_frees_nobody(self):
        for day, more in (("2003-01-01T00:00:00", {}), ("1900-01-01T00:00:00", {"Sales_header": [       # the old «no day»
                {"sales_id": "50", "store_id": "1", "customer_id": "0", "total_bill_net": "1.0000", "insert_date": "1900-01-01T00:00:00"}]})):
            with self.subTest(day):
                self.setUp()
                self.world({"insert_date": day}, **more)
                self.assertEqual(self.held(), ["1", "2"])

    def test_where_the_old_program_marks_the_sold_line_the_lines_with_no_mark_are_free(self):
        """Twenty readable returns, each with a mark on its sold line: then the unreadable one marked its line too. Invoice 1
        has a mark: how much of it is the unreadable one's is not known, so it is held."""
        for on_the_lines, held in ((20, ["1"]), (19, ["1", "2"])):
            with self.subTest(on_the_lines):
                self.setUp()
                at = "2026-11-05T12:00:00"
                heads = [{"sales_id": str(n), "store_id": "1", "customer_id": "0", "total_bill_net": "30.0000", "insert_date": at}
                         for n in range(100, 120)]
                lines = [{"branch_id": "3", "details_id": str(n), "sales_id": str(n), "product_id": "1", "amount": "1",
                          "sale_unit_change": "1", "sale_unit": "1", "sell_price": "30.0000", "insert_date": at,
                          "back_amount": "1" if n < 100 + on_the_lines else "0"} for n in range(100, 120)]
                docs = [{"back_sales_id": str(n), "sales_id": str(n), "product_id": "1", "back_amount": "1", "back_price": "30.0000"}
                        for n in range(100, 120)]
                self.world({}, first_back="1", Sales_header=heads, Branches_sales_details=lines, Back_Sales_details=docs)
                self.assertEqual(self.held(), held)
                # the head of the return is the damaged row, and its lines name invoice 2: the money given back is not known
                self.setUp()
                self.world({"sales_id": "2"}, first_back="1", Sales_header=heads, Branches_sales_details=lines, Back_Sales_details=docs,
                           Back_sales_header=[{"back_sales_id": "2", "sales_id": "-7.4e18", "customer_id": "0", "total_bill_net": "30.0000"}])
                self.assertIn("2", self.held())


class TestCodexReview380b(Base):
    """Codex on #380 @45096b1 (each failed before the fix)."""

    def test_p2_a_purchase_whose_lines_were_quarantined_is_not_a_parked_draft(self):
        t = base_tables()
        t["Purchase_details"][0]["update_date"] = "0247-05-12T00:00:00"
        res = self.run_import(tables=t)
        self.assertTrue(res["ok"], res["reconciliation"]["mismatches"])
        self.assertEqual(res["plan"].parked, [])
        self.assertFalse(self.db.one("SELECT 1 FROM purchase_invoices"))

    def test_p2_the_old_archive_survives_a_failed_rebuild(self):
        import os
        from unittest import mock
        from app.dataimport import estock_archive
        folder = self.export(tables())
        path = self.tmp / "old.sqlite"
        estock_archive.build(estock_db.Export(folder), path, {}, org_id=self.ctx.org_id)
        os.chmod(path, 0o644)
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("UPDATE meta SET value='1' WHERE key='format'")
        before = path.read_bytes()
        real = sqlite3.connect
        with mock.patch.object(estock_archive.sqlite3, "connect",
                               side_effect=lambda p, *a, **k: (_ for _ in ()).throw(OSError("disk"))
                               if str(p).endswith(".part") else real(p, *a, **k)):
            with self.assertRaises(OSError):
                estock_archive.build(estock_db.Export(folder), path, {}, org_id=self.ctx.org_id)
        self.assertTrue(path.exists())
        self.assertEqual(path.read_bytes(), before)


class TestCodexReview381Branch(Base):
    """Codex on #381: a quarantined row of ANOTHER branch's mirror never blocks this pharmacy's returns."""

    def _tables(self, bad_sid):
        t = base_tables()
        t["co_inf"] = [{"branch_id": "3", "co_name": "x"}]
        t["Back_Sales_details"], t["Back_sales_header"] = [], []
        t["Branches_sales_details"].append({"branch_id": "1", "details_id": "77", "sales_id": bad_sid,
                                            "product_id": "1", "amount": "1", "update_date": "0247-05-12T00:00:00"})
        return t

    def test_p2_another_branchs_quarantined_line_does_not_block_a_local_invoice(self):
        from app.sales import estock_returns as er
        self.assertTrue(self.run_import(tables=self._tables("1"))["ok"])
        self.assertTrue(er.invoice_lines(self.db, self.ctx, "1"))       # not estock_history_quarantined

    def test_p2_another_branchs_unreadable_invoice_id_does_not_block_every_return(self):
        from app.sales import estock_returns as er
        self.assertTrue(self.run_import(tables=self._tables("-7.4e18"))["ok"])
        self.assertTrue(er.invoice_lines(self.db, self.ctx, "1"))


class TestCodexReview383(Base):
    """Codex on #383 @9c6ef8d: an impossible branch id is not 'another branch' (failed before the fix)."""

    def test_p2_an_impossible_branch_id_keeps_the_hold(self):
        from app.core.errors import Conflict
        from app.sales import estock_returns as er
        for bad in ("-7.4e18", "9007199254740993"):
            with self.subTest(bad=bad):
                t = base_tables()
                t["co_inf"] = [{"branch_id": "3", "co_name": "x"}]
                t["Back_Sales_details"], t["Back_sales_header"] = [], []
                t["Branches_sales_details"].append({"branch_id": bad, "details_id": "77", "sales_id": "1",
                                                    "product_id": "1", "amount": "1"})
                self.db.close()
                from tests.helpers import DBTestCase
                DBTestCase.setUp(self)
                self.assertTrue(self.run_import(tables=t)["ok"])
                with self.assertRaises(Conflict):
                    er.invoice_lines(self.db, self.ctx, "1")
