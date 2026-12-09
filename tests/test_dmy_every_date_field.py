"""Every date field on every screen is day/month/year, and the server reads what it is handed (#owner 09/12/2026).

The owner picked «من 01/11/2026» و«إلى 30/11/2026» on the Hikma claim screen and the program answered «الفترة من يوم
لـ 3 شهور»: the screen still had a native `<input type="date">`, whose part order follows the browser's own locale, so
1 November reached the server as 2026-01-11 and the period became 323 days. The fix is the date-dmy pattern everywhere
(dmyField on the screen, ISO on the wire, day-first reading of typed text in one place on the server:
app/core/days.py over app/purchasing/model.py::parse_expiry), and a refusal that names the two days it understood.
Synthetic data only."""
import io
import os
import unittest
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core.days import BAD_DAY, read_day, read_day_required
from app.core.errors import Conflict, ValidationFailed
from app.core import people
from app.finance import expenses
from app.finance import payroll
from app.inventory import hospital_store, service as inv
from app.reports import hikma_claim
from app.recalls.service import Recalls
from app.db import new_id
from tests.helpers import DBTestCase
from tests.test_sales import SalesCase

T = date.today()
APP_JS = os.path.join(os.path.dirname(__file__), "..", "app", "web", "app.js")


class TestOneReaderForADay(unittest.TestCase):
    """The server's single day reader: ISO from the field, or the text a person typed, day first."""

    def test_iso_from_the_field(self):
        self.assertEqual(read_day("2026-11-01"), "2026-11-01")

    def test_typed_day_first(self):
        self.assertEqual(read_day("01/11/2026"), "2026-11-01")          # 1 November, not 11 January
        self.assertEqual(read_day("1/11/2026"), "2026-11-01")
        self.assertEqual(read_day("01-11-2026"), "2026-11-01")
        self.assertEqual(read_day("٠١/١١/٢٠٢٦"), "2026-11-01")          # Arabic-Indic digits

    def test_a_month_is_not_a_day(self):
        with self.assertRaises(ValidationFailed) as e:
            read_day("11/2026")
        self.assertEqual(e.exception.message, BAD_DAY)

    def test_a_day_that_does_not_exist_is_refused(self):
        with self.assertRaises(ValidationFailed) as e:
            read_day("31/02/2026")
        self.assertEqual(e.exception.message, BAD_DAY)

    def test_nothing_is_none_unless_it_is_required(self):
        self.assertIsNone(read_day(""))
        self.assertIsNone(read_day(None))
        with self.assertRaises(ValidationFailed):
            read_day_required("")

    def test_an_empty_required_field_says_it_is_missing_not_wrong(self):
        with self.assertRaises(ValidationFailed) as e:
            read_day_required("", required_message="تاريخ بداية الفترة مطلوب")
        self.assertEqual(e.exception.message, "تاريخ بداية الفترة مطلوب")


class TestEveryDateFieldIsDayMonthYear(unittest.TestCase):
    """No screen may keep a native date input: its order comes from the browser and cannot be set from the page."""

    def test_no_native_date_input_is_left(self):
        src = io.open(APP_JS, encoding="utf-8").read()
        left = [ln for ln in src.splitlines() if 'type="date"' in ln and not ln.lstrip().startswith("//")]
        self.assertEqual(left, [])

    def test_a_range_is_filled_through_the_field_not_a_raw_iso_value(self):
        src = io.open(APP_JS, encoding="utf-8").read()
        self.assertNotIn('[data-rf]").value', src)          # a raw ISO in a day/month/year field cannot be read back
        self.assertNotIn('[data-rt]").value', src)
        self.assertIn('setDmy($("#exRange [data-rf]"), pf)', src)

    def test_the_report_range_defaults_to_the_dmy_field(self):
        src = io.open(APP_JS, encoding="utf-8").read()
        start = src.index("function rangeBar(")
        head = src[start:start + 600]
        self.assertIn("dmyField(attr, iso)", head)
        self.assertNotIn("dayFirst", head.split("\n")[0])


class TestTheHikmaClaimPeriod(SalesCase):
    def setUp(self):
        super().setUp()
        cust = new_id()                   # E-Stock customer code 50 = the Shibin branch by default
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))

    def claim(self, date_from, date_to):
        return hikma_claim.claim(self.db, self.ctx, "shibin", date_from, date_to)

    def test_an_iso_period_is_read(self):
        self.claim("2026-11-01", "2026-11-30")          # 29 days: inside the limit, nothing raised

    def test_a_period_over_the_limit_names_both_days_it_understood(self):
        with self.assertRaises(ValidationFailed) as e:
            self.claim("2026-01-11", "2026-11-30")      # what the old screen sent for 1 November
        self.assertIn("11/01/2026", e.exception.message)
        self.assertIn("30/11/2026", e.exception.message)
        self.assertIn("3 شهور", e.exception.message)

    def test_the_limit_is_still_ninety_two_days(self):
        start = date(2026, 11, 1)
        self.claim(start.isoformat(), (start + timedelta(days=92)).isoformat())      # exactly the limit
        with self.assertRaises(ValidationFailed):
            self.claim(start.isoformat(), (start + timedelta(days=93)).isoformat())

    def test_a_reversed_period_names_both_days(self):
        with self.assertRaises(ValidationFailed) as e:
            self.claim("2026-11-30", "2026-11-01")
        self.assertIn("30/11/2026", e.exception.message)
        self.assertIn("01/11/2026", e.exception.message)


class TestTheScreensThatSendTypedText(DBTestCase):
    """The five places where a day can arrive as text: it is read day-first, and stored ISO."""

    def test_an_expense_day_typed_day_first(self):
        cat_id = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO expense_categories (id, org_id, name, sort) VALUES (?,?,?,1)",
                            (cat_id, self.ctx.org_id, "نثريات"))
        e = expenses.record(self.db, self.ctx, category_id=cat_id, amount=1000, paid_from="outside",
                            note="تجربة", spent_on="01/11/2026")
        row = self.db.one("SELECT spent_on FROM expenses WHERE id=?", (e["id"],))
        self.assertEqual(row["spent_on"], "2026-11-01")

    def test_a_hospital_lot_expiry_typed_day_first(self):
        item = cat.create_item(self.db, self.ctx, {"name_en": "Cream", "pack_size": 1, "public_price": 1000})
        hospital_store.set_enabled(self.db, self.ctx, True)
        hospital_store.post_opening(self.db, self.ctx, ref="HK-OPEN-1", lines=[{
            "item_id": item, "units": 2, "batch_no": "HK-1", "expiry_date": "01/11/2027", "pack_cost": 500}])
        row = self.db.one("SELECT expiry_date FROM batches WHERE org_id=? AND owner='hospital'", (self.ctx.org_id,))
        self.assertEqual(row["expiry_date"], "2027-11-01")

    def test_an_attendance_day_typed_day_first(self):
        uid = people.add_user(self.db, self.ctx, username="cash2", full_name="cash2", password="Pass-2026-x",
                              role_code="assistant")
        payroll.fix_attendance(self.db, self.ctx, uid, "01/11/2026", "10:00", "18:00", "نسي التسجيل")
        row = self.db.one("SELECT day FROM attendance WHERE org_id=? AND user_id=?", (self.ctx.org_id, uid))
        self.assertEqual(row["day"], "2026-11-01")

    def test_a_notice_date_typed_day_first(self):
        Recalls(self.db).add_notice(self.ctx, title="سحب", items=[{"product_name": "Panadol 500mg",
                                                                   "batch_numbers": ["X1"]}],
                                    notice_date="01/11/2026")
        row = self.db.one("SELECT notice_date FROM regulatory_notices WHERE org_id=?", (self.ctx.org_id,))
        self.assertEqual(row["notice_date"], "2026-11-01")
