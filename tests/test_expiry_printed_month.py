"""A box printed 01/2027 is sold to the end of January (invented data only).

A person who types 01/2027 stores 31/01/2027. The same month from a FILE arrives as its first day (E-Stock kept every printed
month so, and an Excel cell that shows «Jan-27» holds 01/01/2027), and was stored as that day: the sale refused a good box from
2 January, and the expired list and its zeroing took it for expired a month early."""
import io
import shutil
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest import mock

from openpyxl import Workbook

from app.catalog import service as cat
from app.core import audit
from app.core.errors import Conflict
from app.dataimport import estock_db
from app.dataimport.service import DataImport
from app.db import MIGRATIONS_DIR, Database, new_id
from app.inventory import adjust, expired_bulk
from app.inventory import service as inv
from app.purchasing.importers import ai_vision
from app.purchasing.model import parse_expiry, parse_file_expiry, printed_month
from app.purchasing.service import Purchasing
from app.reports.expiry import expiry_list
from app.reports.service import stock_report
from app.sales import estock_returns
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import DBTestCase
from tests.test_estock_db_import import Base, base_tables
from tests.test_estock_returns import tables as sold_tables

JANUARY, FEBRUARY = date(2027, 1, 5), date(2027, 2, 1)
MIGRATION = "0086_expiry_printed_month"


def sell(case, item, today, units=1):
    """"sold", or the code it was refused with."""
    s = Sales(case.db, today=today)
    sid = s.create(case.ctx, None)
    try:
        s.add_line(case.ctx, sid, item, units=units)
    except Conflict as e:
        return e.code
    return "sold"


class TestTheRule(DBTestCase):
    def test_the_first_day_in_a_file_is_the_month(self):
        for raw, want in (("01/01/2027", ("2027-01-31", "month")), ("2027-01-01", ("2027-01-31", "month")),
                          ("1/2/2028", ("2028-02-29", "month")), (datetime(2026, 12, 1), ("2026-12-31", "month")),
                          (date(2027, 4, 1), ("2027-04-30", "month")), (46388, ("2027-01-31", "month")),      # Excel's 01/01/2027
                          ("01/2027", ("2027-01-31", "month")), ("15/01/2027", ("2027-01-15", "day")),
                          ("31/01/2027", ("2027-01-31", "day")), ("", (None, None)), ("abc", (None, None))):
            self.assertEqual(parse_file_expiry(raw), want, raw)
        self.assertEqual(printed_month(None, "day")[0], None)

    def test_a_day_a_person_typed_stays_as_he_typed_it(self):
        self.assertEqual(parse_expiry("01/01/2027"), ("2027-01-01", "day"))
        it = cat.create_item(self.db, self.ctx, {"name_en": "Typed Tab", "public_price": 1000})
        p = Purchasing(self.db)
        got = p.add_line(self.ctx, p.create_manual(self.ctx), {"item_id": it, "qty": 1, "expiry_date": "01/03/2028"}, None)["lines"][0]
        self.assertEqual((got["expiry_date"], got["expiry_precision"]), ("2028-03-01", "day"))
        adjust.adjust(self.db, self.ctx, it, qty_delta=2, reason="found", new_batch={"batch_no": "A", "expiry": "01/03/2028"}, note="لقيناها")
        self.assertEqual(tuple(self.db.one("SELECT expiry_date, expiry_precision FROM batches WHERE item_id=?", (it,))), ("2028-03-01", "day"))


class TestTheDoorsThatReadAFile(DBTestCase):
    def sheet(self, *rows):
        wb, out = Workbook(), io.BytesIO()
        for r in rows:
            wb.active.append(list(r))
        wb.save(out)
        return out.getvalue()

    def test_a_suppliers_sheet_and_a_csv(self):
        head = ["الصنف", "الكمية", "سعر الجمهور", "الخصم", "الصلاحية"]
        xlsx = self.sheet(head, ["Zantab 20 tab", 2, 100, 20, datetime(2028, 1, 1)], ["Zancap 20 cap", 2, 100, 20, "15/01/2028"])
        csv = ",".join(head) + "\nZantab 20 tab,2,100,20,01/01/2028\nZancap 20 cap,2,100,20,15/01/2028\n"
        for name, data in (("a.xlsx", xlsx), ("a.csv", csv.encode("utf-8-sig"))):
            inv_id = Purchasing(self.db).import_file(self.ctx, data, name)
            self.assertEqual([tuple(r) for r in self.db.all(
                "SELECT expiry_date, expiry_precision FROM purchase_invoice_lines WHERE invoice_id=? ORDER BY line_no", (inv_id,))],
                [("2028-01-31", "month"), ("2028-01-15", "day")], name)

    def test_a_picture_and_an_opening_stock_file(self):
        line = ai_vision.from_json({"lines": [{"raw_name": "Zantab", "expiry": "01/01/2028"}]}, None).lines[0]
        self.assertEqual((line.expiry_date, line.expiry_precision), ("2028-01-31", "month"))
        it = cat.create_item(self.db, self.ctx, {"name_en": "Zantab 20 tab", "code": "101", "public_price": 1000})
        di = DataImport(self.db)
        di.apply(self.ctx, di.analyze(self.ctx, self.sheet(["كود", "الصنف", "الرصيد", "التكلفة", "التشغيلة", "الصلاحية"],
                                                           ["101", "Zantab", 5, 7, "P1", datetime(2028, 1, 1)]), "s.xlsx", kind="opening_stock"))
        self.assertEqual(tuple(self.db.one("SELECT expiry_date, expiry_precision FROM batches WHERE item_id=?", (it,))), ("2028-01-31", "month"))


class TestTheMove(Base):
    def test_the_old_programs_boxes_are_sold_to_the_end_of_their_month(self):
        with mock.patch.object(estock_db, "HOSPITAL_BATCHES", True):
            res = self.run_import()
        self.assertTrue(res["ok"], res["reconciliation"]["mismatches"])
        it = self.item("102")["id"]                                     # 01/01/2027 in E-Stock, the pharmacy's lot and the hospital's
        self.assertEqual({tuple(r) for r in self.db.all("SELECT expiry_date, expiry_precision, owner FROM batches WHERE item_id=?", (it,))},
                         {("2027-01-31", "month", "pharmacy"), ("2027-01-31", "month", "hospital")})
        CashDrawer(self.db).open(self.ctx, 0)
        self.assertEqual((sell(self, it, JANUARY), sell(self, it, date(2027, 1, 31))), ("sold", "sold"))
        self.assertNotEqual(sell(self, it, FEBRUARY), "sold")


class Before(Base):
    """A pharmacy that moved before 0086: its lots carry the first day of the month, day precision."""

    def setUp(self):
        super().setUp()
        self.db.close()
        old = Path(tempfile.mkdtemp(dir=self.tmp))
        for f in MIGRATIONS_DIR.glob("*.sql"):
            if f.stem != MIGRATION:
                shutil.copy2(f, old / f.name)
        from app.core import accounts
        from tests.helpers import OWNER_PW
        self.db = Database(self.tmp / "before.db")
        self.db.migrate(old)
        accounts.create_organization(self.db, name="صيدلية الاختبار", owner_username="owner", owner_full_name="Owner", owner_password=OWNER_PW)
        self.ctx = self.login("owner", OWNER_PW)
        as_before = lambda iso, precision: (iso, precision if iso else None)      # noqa: E731
        with mock.patch("app.dataimport.estock_db.printed_month", as_before):
            res = self.run_import(tables=self.tables())
        self.assertTrue(res["ok"], res["reconciliation"]["mismatches"])
        CashDrawer(self.db).open(self.ctx, 5000)

    def tables(self):
        return sold_tables()

    def lots(self, code):
        return {(r["batch_no"], r["owner"]): (r["expiry_date"], r["expiry_precision"]) for r in self.db.all(
            "SELECT batch_no, owner, expiry_date, expiry_precision FROM batches WHERE item_id=?", (self.item(code)["id"],))}

    def books(self):
        """Every quantity, cost and piaster the update must leave alone."""
        q = lambda sql: [tuple(r) for r in self.db.all(sql)]           # noqa: E731
        return {"ledger": q("SELECT id, item_id, batch_id, qty_delta, unit_cost, created_at FROM stock_movements ORDER BY rowid"),
                "shelf": q("SELECT item_id, batch_key, qty FROM stock_balances ORDER BY 1, 2"), "costs": q("SELECT * FROM item_costs ORDER BY 1, 2, 3"),
                "cash": q("SELECT * FROM cash_movements ORDER BY rowid"), "customers": q("SELECT customer_id, sum(amount) FROM customer_ledger GROUP BY 1"),
                "suppliers": q("SELECT supplier_id, sum(amount) FROM supplier_ledger GROUP BY 1"),
                "prices": q("SELECT id, batch_no, public_price, price_variant, owner FROM batches ORDER BY id")}

    def value(self, today):
        r = stock_report(self.db, self.ctx, today=today, months=6)
        return {k: v for k, v in r.items() if k not in ("expiring", "expiry_cut", "expiring_truncated")}


class TestTheUpdate(Before):
    def test_only_the_dates_move(self):
        it = self.item("102")["id"]
        self.assertNotEqual(sell(self, it, JANUARY), "sold")                   # the fault: refused on 5 January
        self.assertEqual({r["item_id"] for r in expiry_list(self.db, self.ctx, "expired", today=JANUARY, months=6)["rows"]} & {it}, {it})
        books, value = self.books(), self.value(date(2026, 12, 23))
        self.assertEqual(self.db.migrate(), [MIGRATION])
        self.assertEqual((self.books(), self.value(date(2026, 12, 23))), (books, value))
        self.assertEqual((inv.verify_balances(self.db, self.ctx.org_id), audit.verify_chain(self.db)), ([], []))
        self.assertEqual(set(self.lots("102").values()), {("2027-01-31", "month")})
        self.assertEqual(sell(self, it, JANUARY), "sold")
        self.assertNotEqual(sell(self, it, FEBRUARY), "sold")
        self.assertEqual({r["item_id"] for r in expiry_list(self.db, self.ctx, "expired", today=JANUARY, months=6)["rows"]} & {it}, set())
        self.assertIn(it, {r["item_id"] for r in expiry_list(self.db, self.ctx, "expired", today=FEBRUARY, months=6)["rows"]})

    def test_the_zeroing_of_expired_lots_leaves_a_good_box(self):
        self.db.migrate()
        expired_bulk.set_enabled(self.db, self.ctx, True)
        for today, there in ((JANUARY, False), (FEBRUARY, True)):
            with mock.patch.object(expired_bulk, "_today", return_value=today):
                self.assertEqual(self.item("102")["id"] in {r["item_id"] for r in expired_bulk.candidates(self.db, self.ctx)["lots"]}, there)

    def test_an_old_invoices_box_comes_back_to_its_own_lot(self):
        self.db.migrate()
        lots = self.db.one("SELECT count(*) n FROM batches")["n"]
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND owner='pharmacy'", (self.item("102")["id"],))
        with self.db.transaction():                                           # E-Stock's own number of the lot on that invoice
            self.db.execute("UPDATE batches SET batch_no='1-12' WHERE id=?", (lot["id"],))
        estock_returns.return_items(self.db, self.ctx, "1", {"2": 7}, reason="مرتجع عميل", key="k")
        m = self.db.one("SELECT batch_id, qty_delta, unit_cost FROM stock_movements WHERE ref_type='estock_sale_return'")
        self.assertEqual(tuple(m), (lot["id"], 7, "10.000000"))
        self.assertEqual(self.db.one("SELECT count(*) n FROM batches")["n"], lots)

    def test_one_audit_row_for_a_lot_and_the_way_back(self):
        before = {r["id"]: tuple(r) for r in self.db.all("SELECT id, expiry_date, expiry_precision FROM batches")}
        self.db.migrate()
        moved = {r["id"] for r in self.db.all("SELECT id, expiry_date, expiry_precision FROM batches") if tuple(r) != before[r["id"]]}
        rows = self.db.all("SELECT * FROM audit_log WHERE action='batch.expiry_correct'")
        self.assertEqual((len(rows), {r["entity_id"] for r in rows}, {r["org_id"] for r in rows}), (len(moved), moved, {self.ctx.org_id}))
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        shown = audit.listing(self.db, self.ctx, "2020-01-01", "2099-01-01", group="batch")
        self.assertEqual(len([r for r in shown["rows"] if r["action"] == "batch.expiry_correct"]), len(rows))
        back = (MIGRATIONS_DIR / f"{MIGRATION}.sql").read_text(encoding="utf-8")
        back = "\n".join(l[2:] for l in back.splitlines() if l.startswith("--   "))
        with self.db.transaction():
            self.db.execute(back)
        self.assertEqual({r["id"]: tuple(r) for r in self.db.all("SELECT id, expiry_date, expiry_precision FROM batches")}, before)


class TestWhatTheUpdateLeaves(Before):
    def test_a_day_a_person_put_right_on_a_moved_lot_stays(self):
        it = self.item("102")["id"]
        lot = self.db.one("SELECT id FROM batches WHERE item_id=? AND owner='pharmacy'", (it,))["id"]
        adjust.correct_expiry(self.db, self.ctx, it, lot, expiry="01/04/2027", reason="المكتوب على العلبة 1/4/2027")
        books = self.books()
        self.db.migrate()
        self.assertEqual(tuple(self.db.one("SELECT expiry_date, expiry_precision FROM batches WHERE id=?", (lot,))), ("2027-04-01", "day"))
        rows = self.db.all("SELECT after_json FROM audit_log WHERE action='batch.expiry_correct' AND entity_id=?", (lot,))
        self.assertEqual((len(rows), "0086" in rows[0]["after_json"]), (1, False))               # his own row, and no other
        self.assertEqual(self.books(), books)

    def test_other_dates_other_doors_and_a_lot_that_is_there_already(self):
        it, kept = self.item("101")["id"], {}
        with self.db.transaction():
            for no, day, precision, ref, kind in (("TYPED", "2028-03-01", "day", "purchase_invoice", "purchase"),
                                                  ("MID", "2028-03-15", "day", "import_run", "opening"),
                                                  ("MONTH", "2028-03-31", "month", "import_run", "opening"),
                                                  ("TWICE", "2028-03-01", "day", "import_run", "opening"),
                                                  ("TWICE", "2028-03-31", "month", "purchase_invoice", "purchase"),
                                                  ("OLD", "2026-11-01", "day", "import_run", "opening")):
                b = inv.get_or_create_batch(self.db, self.ctx, it, no, day, precision)
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=1, batch_id=b, movement_type=kind, unit_cost=Decimal("5"),
                                  ref_type=ref, ref_id=new_id())
                kept[no, day] = b
        self.db.migrate()
        now = {k: tuple(self.db.one("SELECT expiry_date, expiry_precision FROM batches WHERE id=?", (b,))) for k, b in kept.items()}
        self.assertEqual(now, {("TYPED", "2028-03-01"): ("2028-03-01", "day"), ("MID", "2028-03-15"): ("2028-03-15", "day"),
                               ("MONTH", "2028-03-31"): ("2028-03-31", "month"), ("TWICE", "2028-03-01"): ("2028-03-01", "day"),
                               ("TWICE", "2028-03-31"): ("2028-03-31", "month"), ("OLD", "2026-11-01"): ("2026-11-30", "month")})

    def test_a_lot_at_two_prices_moves_whole(self):
        it = self.item("101")["id"]
        with self.db.transaction():
            for price in (1000, 1200):
                b = inv.get_or_create_batch(self.db, self.ctx, it, "SAME", "2028-03-01", "day", public_price=price)
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=1, batch_id=b, movement_type="opening", ref_type="import_run", ref_id="r")
        self.db.migrate()
        self.assertEqual([tuple(r) for r in self.db.all("SELECT expiry_date, public_price FROM batches WHERE batch_no='SAME' ORDER BY public_price")],
                         [("2028-03-31", 1000), ("2028-03-31", 1200)])

    def tables(self):
        return base_tables()
