"""An old E-Stock invoice is looked up by the database, not by reading the archive whole (invented data).

On an archive of the pharmacy's size (27,000 invoices, 52,000 lines) opening one old invoice for a return read every row of
four tables into the program: seven seconds, and as long again to save it. The rows found must be the ones found before."""
import sqlite3
import unittest
from unittest import mock

from app.sales import estock_returns as er
from tests import test_estock_quarantine as quarantine
from tests.test_estock_db_import import Base
from tests.test_estock_sold_unit import BOX, archive, sale

ODD = ("7", "7.0", " 7 ", "07", "7e0", "70E-1", "+7", "٧", "7\t", "7\u00a0", "7.5", "-7", "77", "0", "", None, "abc", "7abc", "Infinity", "NaN", "1e999")


def as_before(con, t, where):
    """The lookup as it was: every row read, then compared."""
    c = er._cols(con, t)
    rows = [{k.lower(): r[k] for k in r.keys()} for r in con.execute(f'SELECT * FROM "e_{t}"')]
    return [d for d in rows if all(er._ident(d.get(k)) == v for k, v in where.items() if k in c)]


class TestTheRowsFound(unittest.TestCase):
    def test_they_are_the_same_whatever_is_written_in_the_archive(self):
        for kind in ("TEXT", "INTEGER", "REAL", ""):
            con = sqlite3.connect(":memory:")
            con.row_factory = sqlite3.Row
            con.execute(f'CREATE TABLE "e_Sales_header" (Sales_ID {kind}, n TEXT)')
            con.executemany('INSERT INTO "e_Sales_header" VALUES (?,?)', [(v, str(n)) for n, v in enumerate((*ODD, 7, 7.0, 2 ** 53 + 1, b"7"))])
            for asked in (*(v for v in ODD if v is not None), "9007199254740993", "8"):
                for where in ({"sales_id": asked}, {"sales_id": asked, "n": "3"}, {"sales_id": asked, "not_there": "1"}, {}):
                    self.assertEqual(er._rows(con, "Sales_header", where), as_before(con, "Sales_header", where), (kind, where))
            self.assertGreater(len(er._rows(con, "Sales_header", {"sales_id": "7"})), 5, kind)
            con.close()


class TestTheWholeInvoice(Base):
    def test_only_its_own_rows_are_read(self):
        t = archive()
        for n in range(1, 301):
            sale(t, 2000 + n, 11, 1, BOX, "90.0000", small=30)
        self.assertTrue(self.run_import(tables=t)["ok"])
        seen = []
        real = er._ident
        with mock.patch.object(er, "_ident", side_effect=lambda v: seen.append(v) or real(v)):
            lines = er.invoice_lines(self.db, self.ctx, "2007")
        self.assertEqual([(l["sold_units"], l["net"]) for l in lines], [(30, 9000)])
        self.assertLess(len(seen), 60, "300 other invoices were compared one by one")


class TestWithAReturnNobodyCanRead(Base):
    """One quarantined return with no readable invoice number, as the pharmacy's own archive has (tests/test_estock_quarantine.py)."""
    world = quarantine.TestAReturnWithNoReadableInvoiceNumber.world

    def test_no_table_is_read_whole_for_it(self):
        self.world({})
        read, real = [], er._rows
        with mock.patch.object(er, "_rows", side_effect=lambda con, t, where: read.append((t, dict(where))) or real(con, t, where)):
            self.assertEqual(len(er.invoice_lines(self.db, self.ctx, "3")), 1)
        self.assertTrue(read)
        self.assertEqual([t for t, where in read if not where], [])


if __name__ == "__main__":
    unittest.main()
