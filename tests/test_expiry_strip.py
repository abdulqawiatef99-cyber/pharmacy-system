"""Owner request 5/12: the near-expiry strip under the screen, next to the dhikr bar. The owner sets the months;
the strip counts the lots that end before them (expired ones apart and first), names the three nearest, and the
expiry list in the reports follows the same number so the count and the list always agree."""
import json
import shutil
import subprocess
import unittest
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people, staff_ui
from app.core.errors import Forbidden, ValidationFailed
from app.inventory import service as inv
from app.reports import service as rep
from pathlib import Path

from tests.helpers import OWNER_PW, DBTestCase
from tests.test_api import H, APICase

TODAY = date(2026, 12, 5)
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestMonthsWord(unittest.TestCase):
    """The owner's months in Arabic: 1 «شهر», 2 «شهرين», 3 to 10 «شهور», 11 and above «شهر» (review, 5/12)."""

    def run_js(self, expr, numbers):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        lines = [x for x in js.splitlines()
                 if x.startswith(("const monthsWord", "const monthsPhrase", "const lotsWord", "const daysWord"))]
        code = "\n".join(lines) + f"\nconsole.log(JSON.stringify({numbers}.map({expr})));"
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_four_ranges(self):
        self.assertEqual(self.run_js("monthsWord", [1, 2, 3, 15]), ["شهر", "شهرين", "شهور", "شهر"])

    def test_the_months_phrase_has_no_digit_at_two(self):
        self.assertEqual(self.run_js("monthsPhrase", [1, 2, 3, 6, 15]),
                         ["1 شهر", "شهرين", "3 شهور", "6 شهور", "15 شهر"])

    def test_the_lots_in_the_four_ranges(self):
        self.assertEqual(self.run_js("lotsWord", [1, 2, 3, 11]),
                         ["تشغيلة", "تشغيلتين", "3 تشغيلات", "11 تشغيلة"])

    def test_the_days_in_the_four_ranges(self):
        self.assertEqual(self.run_js("daysWord", [1, 2, 3, 11]),
                         ["يوم", "يومين", "3 أيام", "11 يوم"])

    def test_the_strip_sentence_reads_correctly(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const monthsWord")
        end = js.index("function renderAlertBar(")
        code = js[start:end] + """
const t = (expired, near, months) => alertBarText({ expired, near, months, nearest: [{ name_en: "X", days_left: 9 }] });
console.log(JSON.stringify([t(1, 2, 6), t(3, 0, 2), t(0, 1, 1), t(3, 2, 2)]));"""
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertIn("✕ تشغيلة منتهية الصلاحية · تشغيلتين تنتهي خلال 6 شهور", out[0])
        self.assertIn("أقربها X بعد 9 أيام", out[0])
        self.assertEqual(out[1], "✕ 3 تشغيلات منتهية الصلاحية — أقربها X بعد 9 أيام")   # nothing near: no «0» segment
        self.assertIn("خلال شهرين", out[3])            # the window at two, with no digit in front of «شهرين»
        self.assertNotIn("2 شهرين", out[3])
        self.assertTrue(out[2].startswith("⚠ تشغيلة تنتهي خلال 1 شهر"), out[2])

    def test_the_wide_form_drops_the_zero_segment(self):
        """Nothing near and something expired: the wide form drops only the zero window segment and keeps the
        nearest item, the name he pulls off the shelf (owner, 5/12)."""
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const monthsWord")
        end = js.index("function renderAlertBar(")
        code = js[start:end] + """
const t = (expired, near, months, days) => alertBarText({ expired, near, months,
  nearest: [{ name_ar: "ASPOCID 75MG", days_left: days }] });
console.log(JSON.stringify([t(2, 0, 6, -2), t(11, 0, 6, -30), t(1, 2, 6, -7), t(0, 2, 6, 45)]));"""
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out[0], "✕ تشغيلتين منتهية الصلاحية — أقربها ASPOCID 75MG انتهت قبل يومين")
        self.assertEqual(out[1], "✕ 11 تشغيلة منتهية الصلاحية — أقربها ASPOCID 75MG انتهت قبل 30 يوم")
        self.assertEqual(out[2], "✕ تشغيلة منتهية الصلاحية · تشغيلتين تنتهي خلال 6 شهور — أقربها ASPOCID 75MG انتهت قبل 7 أيام")
        self.assertEqual(out[3], "⚠ تشغيلتين تنتهي خلال 6 شهور — أقربها ASPOCID 75MG بعد 45 يوم")

    def test_the_short_form_wording(self):
        """Under 700px: «✕ {lots} منتهية · {lots} خلال {months} — قبل/بعد {n} يوم», the same plurals, no item name."""
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("const monthsWord")
        end = js.index("function renderAlertBar(")
        code = js[start:end] + """
const t = (expired, near, months, days) => alertBarText({ expired, near, months,
  nearest: [{ name_en: "X", days_left: days }] }, true);
console.log(JSON.stringify([t(3, 2, 6, -7), t(0, 3, 6, 45), t(1, 2, 6, -1), t(11, 0, 6, -30), t(0, 1, 2, 12)]));"""
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out[0], "✕ 3 تشغيلات منتهية · تشغيلتين خلال 6 شهور — قبل 7 أيام")
        self.assertEqual(out[1], "⚠ 3 تشغيلات خلال 6 شهور — بعد 45 يوم")
        self.assertEqual(out[2], "✕ تشغيلة منتهية · تشغيلتين خلال 6 شهور — قبل يوم")
        self.assertEqual(out[3], "✕ 11 تشغيلة منتهية — قبل 30 يوم")     # nothing near: no «0» segment
        self.assertEqual(out[4], "⚠ تشغيلة خلال شهرين — بعد 12 يوم")     # the window, with no digit at two


class TestEnglishStrip(unittest.TestCase):
    """English screens: the strip and the report heading are written in English with real plurals, not left for the
    shared translator (which swaps whole texts and phrases and never touches digits)."""

    def run_js(self, body, en=True):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        code = js[js.index("const monthsWord"):js.index("function renderAlertBar(")]
        code += f"\nglobalThis.I18N = {{ on: {str(en).lower()} }};\n" + body
        r = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_english_sentences(self):
        out = self.run_js("""
const t = (expired, near, months, days) => [alertBarText({ expired, near, months,
  nearest: [{ name_ar: "ASPOCID 75MG", days_left: days }] }),
  alertBarText({ expired, near, months, nearest: [{ name_ar: "ASPOCID 75MG", days_left: days }] }, true)];
console.log(JSON.stringify([t(1, 3, 6, -7), t(2, 3, 6, -7), t(3, 3, 6, -7), t(11, 3, 6, -7),
                            t(1, 0, 6, -7), t(2, 0, 6, -7), t(3, 0, 6, -7), t(11, 0, 6, -7),
                            t(0, 1, 1, 45), t(0, 2, 2, 45)]));""")
        self.assertEqual(out[0][0], "✕ 1 lot has expired · 3 lots end within 6 months — nearest ASPOCID 75MG ended 7 days ago")
        self.assertEqual(out[0][1], "✕ 1 lot has expired · 3 lots within 6 months — 7 days ago")
        self.assertEqual(out[1][0], "✕ 2 lots have expired · 3 lots end within 6 months — nearest ASPOCID 75MG ended 7 days ago")
        self.assertEqual(out[3][0], "✕ 11 lots have expired · 3 lots end within 6 months — nearest ASPOCID 75MG ended 7 days ago")
        self.assertEqual(out[5][1], "✕ 2 lots have expired — 7 days ago")
        self.assertEqual(out[7][0], "✕ 11 lots have expired — nearest ASPOCID 75MG ended 7 days ago")
        self.assertEqual(out[8][0], "⚠ 1 lot ends within 1 month — nearest ASPOCID 75MG ends in 45 days")   # 1 month, not 1 months
        self.assertEqual(out[8][1], "⚠ 1 lot within 1 month — in 45 days")
        self.assertEqual(out[9][0], "⚠ 2 lots end within 2 months — nearest ASPOCID 75MG ends in 45 days")
        for pair in out:                                   # nothing Arabic left to scramble under dir=ltr
            for text in pair:
                self.assertNotRegex(text, "[\u0600-\u06FF]", text)

    def test_the_heading_in_both_languages(self):
        """The expiry report heading: «1 month» at one, and the two-month case in English instead of «شهرين»."""
        en = self.run_js('console.log(JSON.stringify([expiryHeading(1, 2), expiryHeading(2, 0), expiryHeading(6, 3),'
                         ' expiryTitle(1), expiryTitle(2)]));')
        self.assertEqual(en, ["Expiry within 1 month (2)", "Expiry within 2 months (0)",
                              "Expiry within 6 months (3)", "Expiry report (1 month)", "Expiry report (2 months)"])
        ar = self.run_js('console.log(JSON.stringify([expiryHeading(1, 2), expiryHeading(2, 0), expiryHeading(6, 3),'
                         ' expiryTitle(2)]));', en=False)
        self.assertEqual(ar, ["الصلاحية خلال 1 شهر (2)", "الصلاحية خلال شهرين (0)",
                              "الصلاحية خلال 6 شهور (3)", "تقرير الصلاحية (شهرين)"])


class TestExpiryCutoff(unittest.TestCase):
    def test_calendar_months_clamped_to_the_month_end(self):
        self.assertEqual(rep.expiry_cutoff(TODAY, 6), date(2027, 6, 5))
        self.assertEqual(rep.expiry_cutoff(TODAY, 24), date(2028, 12, 5))
        self.assertEqual(rep.expiry_cutoff(date(2026, 1, 31), 1), date(2026, 2, 28))     # 31 Feb does not exist
        self.assertEqual(rep.expiry_cutoff(date(2028, 1, 31), 1), date(2028, 2, 29))     # leap year
        self.assertEqual(rep.expiry_cutoff(date(2026, 11, 30), 1), date(2026, 12, 30))


class StripBase(DBTestCase):
    def stock(self, item, batch_no, expiry, qty=1):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, batch_no, expiry)
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("1"))

    def item(self, name, hidden=0):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 100})
        if hidden:
            with self.db.transaction():
                self.db.execute("UPDATE items SET hidden=1 WHERE id=?", (it,))
        return it

    def days(self, n):
        return (TODAY + timedelta(days=n)).isoformat()


class TestExpiryStrip(StripBase):
    def test_counts_expired_apart_and_the_near_ones(self):
        a, b = self.item("ASPOCID 75MG"), self.item("PANADOL 500MG")
        self.stock(a, "E1", self.days(-20))
        self.stock(b, "E2", self.days(-1))
        self.stock(a, "N1", self.days(10))
        self.stock(b, "N2", self.days(40))
        self.stock(a, "F1", self.days(200))                  # outside six months: never counted
        s = rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)
        self.assertEqual((s["on"], s["expired"], s["near"]), (True, 2, 2))
        self.assertEqual(s["cutoff"], "2027-06-05")

    def test_the_owner_months_move_the_window(self):
        a = self.item("ASPOCID 75MG")
        self.stock(a, "N1", self.days(10))
        self.stock(a, "N2", self.days(40))
        self.assertEqual(rep.expiry_strip(self.db, self.ctx, 1, today=TODAY)["near"], 1)
        self.assertEqual(rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)["near"], 2)

    def test_nearest_three_by_expiry_expired_first(self):
        for n, (name, d) in enumerate([("OLD", -30), ("SOON", 5), ("MID", 60), ("FAR", 150)]):
            self.stock(self.item(name), f"B{n}", self.days(d))
        s = rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)
        self.assertEqual([x["name_en"] for x in s["nearest"]], ["OLD", "SOON", "MID"])
        self.assertEqual(s["nearest"][0]["days_left"], -30)

    def test_one_line_per_item_at_its_earliest_lot(self):
        a = self.item("ASPOCID 75MG")
        self.stock(a, "L1", self.days(50))
        self.stock(a, "L2", self.days(20))
        s = rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)
        self.assertEqual([(x["name_en"], x["days_left"]) for x in s["nearest"]], [("ASPOCID 75MG", 20)])

    def test_nothing_to_warn_about_is_an_empty_answer_not_a_bar(self):
        self.stock(self.item("FAR"), "F1", self.days(300))
        s = rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)
        self.assertEqual((s["expired"], s["near"], s["nearest"]), (0, 0, []))

    def test_a_hidden_item_is_not_counted_for_whoever_cannot_see_it(self):
        hidden = self.item("HIDDEN", hidden=1)
        self.stock(hidden, "H1", self.days(5))
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"items.hidden"})
        self.assertEqual(rep.expiry_strip(self.db, blind, 6, today=TODAY)["near"], 0)
        self.assertEqual(rep.expiry_strip(self.db, self.ctx, 6, today=TODAY)["near"], 1)   # the owner sees it

    def test_another_pharmacy_counts_nothing(self):
        self.stock(self.item("ASPOCID 75MG"), "N1", self.days(10))
        _, other = self.second_tenant()
        self.assertEqual(rep.expiry_strip(self.db, other, 6, today=TODAY)["near"], 0)

    def test_the_count_never_crosses_branches(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO branches (id, org_id, name) VALUES (?,?,?)",
                            ("br2", self.ctx.org_id, "فرع تاني"))
        other = replace(self.ctx, branch_id="br2")
        mine, theirs = self.item("MINE"), self.item("THEIRS")
        self.stock(mine, "M1", self.days(10))
        for n in range(2):
            with self.db.transaction():
                b = inv.get_or_create_batch(self.db, other, theirs, f"T{n}", self.days(5 + n))
                inv.post_movement(self.db, other, item_id=theirs, qty_delta=3, batch_id=b,
                                  movement_type="purchase", unit_cost=Decimal("1"))
        here, there = rep.expiry_strip(self.db, self.ctx, 6, today=TODAY), rep.expiry_strip(self.db, other, 6, today=TODAY)
        self.assertEqual((here["near"], [x["name_en"] for x in here["nearest"]]), (1, ["MINE"]))
        self.assertEqual((there["near"], [x["name_en"] for x in there["nearest"]]), (2, ["THEIRS"]))

    def test_no_stock_permission_no_strip(self):
        self.stock(self.item("ASPOCID 75MG"), "N1", self.days(10))
        blind = replace(self.ctx, permissions=self.ctx.permissions - {"inventory.read"})
        s = rep.expiry_strip(self.db, blind, 6, today=TODAY)
        self.assertFalse(s["on"])
        self.assertEqual((s["expired"], s["near"]), (0, 0))

    def test_the_expiry_list_follows_the_same_months(self):
        self.stock(self.item("ASPOCID 75MG"), "N1", self.days(10))
        self.stock(self.item("PANADOL 500MG"), "N2", self.days(40))
        staff_ui.save(self.db, self.ctx, {"expiry_months": 1})
        s = rep.stock_report(self.db, self.ctx, today=TODAY)
        self.assertEqual(s["expiry_months"], 1)
        self.assertEqual([e["batch_no"] for e in s["expiring"]], ["N1"])
        staff_ui.save(self.db, self.ctx, {"expiry_months": 6})
        self.assertEqual(len(rep.stock_report(self.db, self.ctx, today=TODAY)["expiring"]), 2)


class TestExpirySettings(DBTestCase):
    def test_on_by_default_at_six_months(self):
        v = staff_ui.get(self.db, self.ctx.org_id)
        self.assertTrue(v["alerts_on"])
        self.assertEqual(v["expiry_months"], 6)

    def test_months_are_one_to_twenty_four(self):
        for bad in (0, 25, -1, 1.5, "6", True):
            with self.assertRaises(ValidationFailed, msg=bad):
                staff_ui.save(self.db, self.ctx, {"expiry_months": bad})
        for ok in (1, 2, 6, 24):
            self.assertEqual(staff_ui.save(self.db, self.ctx, {"expiry_months": ok})["expiry_months"], ok)

    def test_an_old_row_without_the_new_keys_still_works(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                            " DO UPDATE SET value=excluded.value",
                            (self.ctx.org_id, "staff_ui", '{"dhikr_on": true, "hours": {}}'))
        v = staff_ui.get(self.db, self.ctx.org_id)
        self.assertEqual((v["alerts_on"], v["expiry_months"], v["dhikr_on"]), (True, 6, True))

    def test_only_the_owner_sets_it(self):
        people.add_user(self.db, self.ctx, username="emp2", full_name="موظف", password="Staff-Pass-2026",
                        role_code="assistant")
        emp = self.login("emp2", "Staff-Pass-2026")
        with self.assertRaises(Forbidden):
            staff_ui.save(self.db, emp, {"expiry_months": 2})


class TestExpiryStripRoute(APICase, StripBase):
    def setUp(self):
        super().setUp()
        self.http_login()

    def days(self, n):
        return (rep.local_today() + timedelta(days=n)).isoformat()

    def test_the_strip_route_answers_the_counts(self):
        a = self.item("ASPOCID 75MG")
        self.stock(a, "E1", self.days(-3))
        self.stock(a, "N1", self.days(10))
        r = self.c.get("/api/alerts/expiry", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["on"], j["months"], j["expired"], j["near"]), (True, 6, 1, 1))
        self.assertEqual(j["nearest"][0]["name_en"], "ASPOCID 75MG")

    def test_the_switch_and_the_months_reach_the_route(self):
        self.stock(self.item("ASPOCID 75MG"), "N1", self.days(40))
        r = self.c.put("/api/settings/staff-ui", json={"expiry_months": 1, "alerts_on": True}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get("/api/alerts/expiry", headers=H).json()["near"], 0)
        self.c.put("/api/settings/staff-ui", json={"expiry_months": 6}, headers=H)
        self.assertEqual(self.c.get("/api/alerts/expiry", headers=H).json()["near"], 1)
        self.c.put("/api/settings/staff-ui", json={"alerts_on": False}, headers=H)
        j = self.c.get("/api/alerts/expiry", headers=H).json()
        self.assertEqual((j["on"], j["near"]), (False, 0))

    def test_bad_months_are_refused_over_http(self):
        r = self.c.put("/api/settings/staff-ui", json={"expiry_months": 25}, headers=H)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["error"]["code"], "validation_failed")

    def test_a_person_with_no_permissions_gets_nothing(self):
        uid = people.add_user(self.db, self.ctx, username="blind1", full_name="بدون صلاحيات",
                              password="Blind-Pass-2026", role_code="assistant")
        people.set_exception(self.db, self.ctx, uid, "inventory.read", "deny")
        from starlette.testclient import TestClient
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        from app import config
        s = replace(config.load(), upload_dir=self.tmp / "up3", anthropic_api_key=None, data_dir=self.tmp,
                    backup_dir=self.tmp / "backups3")
        c = TestClient(create_app(self.db, s, Purchasing(self.db, s)))
        self.http_login("blind1", "Blind-Pass-2026", client=c)
        r = c.get("/api/alerts/expiry", headers=H)
        self.assertEqual(r.status_code, 403, r.text)          # nothing about stock or expiry leaves the server
        self.assertEqual(r.json()["error"]["details"]["permission"], "inventory.read")

    def test_the_route_needs_a_login(self):
        from starlette.testclient import TestClient
        from app.api.app import create_app
        from app.purchasing.service import Purchasing
        from app import config
        s = replace(config.load(), upload_dir=self.tmp / "up2", anthropic_api_key=None, data_dir=self.tmp,
                    backup_dir=self.tmp / "backups2")
        fresh = TestClient(create_app(self.db, s, Purchasing(self.db, s)))
        self.assertEqual(fresh.get("/api/alerts/expiry", headers=H).status_code, 401)
