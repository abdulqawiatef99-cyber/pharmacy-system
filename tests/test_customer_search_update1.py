"""Update 1 (owner 21/11 20:10): «د محمد الشربيني» (E-Stock code 335) was not found. The customer search now matches
the E-Stock code exactly (ranked first), drops titles (د/ د. دكتور), normalises Arabic and takes the words in any
order, in POS and on the customers screen; stopped customers show under «عملاء موقوفين» with «رجّعه نشط».
Wording: a zero-stock badge says «نفد» («ناقص» = not in the market), the shortage list says «في النواقص»."""
from pathlib import Path

from app.sales import customers as cu
from tests.helpers import DBTestCase
from tests.test_api import H, APICase

JS = (Path(__file__).resolve().parent.parent / "app" / "web" / "app.js").read_text(encoding="utf-8")


def add(db, ctx, cid, name, notes=None, active=1):
    with db.transaction():
        db.execute("INSERT INTO customers (id, org_id, name, notes, is_active) VALUES (?,?,?,?,?)",
                   (cid, ctx.org_id, name, notes, active))


class Search(DBTestCase):
    def setUp(self):
        super().setUp()
        add(self.db, self.ctx, "c335", "د/ محمد الشربينى", "كود إي ستوك: 335")
        add(self.db, self.ctx, "c3350", "أحمد سعيد", "كود إي ستوك: 3350؛ رقم: 012")
        add(self.db, self.ctx, "cx", "محمد 335 علي")                         # 335 inside a name: after the code
        add(self.db, self.ctx, "off", "د. هالة الشربيني", "كود إي ستوك: 900", active=0)

    def ids(self, q, only=None):
        return [c["id"] for c in cu.listing(self.db, self.ctx, q, only)]

    def test_the_owners_cases(self):
        for q in ("د محمد الشربيني", "محمد الشربيني", "الشربيني محمد", "دكتور محمد الشربينى", "د. محمد الشربينى",
                  "محمد  الشربينى"):
            self.assertIn("c335", self.ids(q), q)
        self.assertEqual(self.ids("335")[0], "c335")                          # the code first
        self.assertIn("cx", self.ids("335"))
        self.assertEqual(self.ids("3350")[0], "c3350")
        self.assertNotIn("c3350", self.ids("335"))                           # exact code, not a prefix
        self.assertEqual(self.ids("٣٣٥")[0], "c335")                          # Arabic-Indic digits (review)
        self.assertNotEqual(self.ids("3%")[:1], ["c3350"])                   # % and _ are not wildcards (review)
        self.assertNotIn("c335", self.ids("33_"))

    def test_the_letters_as_typed_come_before_a_name_spelled_near_it(self):
        for n, name in enumerate(("محمد جمعة", "محمد سعيد", "محمد فتحي", "محمود جمعة", "د. محمود علي", "أ. محمود سامي", "حسن محمود", "أحمد جمعه", "إيمان محمد", "ايمن محمد")):
            add(self.db, self.ctx, f"n{n}", name)
        names = {r["id"]: r["name"] for r in cu.listing(self.db, self.ctx, "")}
        got = [names[i] for i in self.ids("محمود")]
        self.assertEqual(set(got[:2]), {"محمود جمعة", "د. محمود علي"})
        self.assertEqual(set(got[2:4]), {"أ. محمود سامي", "حسن محمود"})
        self.assertTrue(all("محمد" in x for x in got[4:]) and len(got) >= 9, got)            # the near ones are still found, after
        self.assertEqual([names[i] for i in self.ids("محمود جمعه")][:2], ["محمود جمعة", "محمد جمعة"])       # ه typed for ة
        self.assertEqual([names[i] for i in self.ids("احمد جمعة")][0], "أحمد جمعه")
        self.assertEqual([names[i] for i in self.ids("ايمان")][0], "إيمان محمد")
        self.assertEqual([names[i] for i in self.ids("محمد جمعة")][0], "محمد جمعة")

    def test_nobody_is_hidden(self):
        # owner 21/11 20:34 / 20:59: «الشربيني» and his mobile found nothing: E-Stock flags never hide a customer
        self.assertIn("off", self.ids("الشربيني"))

    def test_order_code_then_name_start_then_rest_and_sorts(self):
        add(self.db, self.ctx, "a1", "أحمد الشربيني", "كود إي ستوك: 12")
        add(self.db, self.ctx, "m2", "محمد سامي", "كود إي ستوك: 7")
        found = self.ids("محمد")                                               # names starting with it (title allowed)
        self.assertEqual(set(found[:3]), {"c335", "m2", "cx"})
        self.assertEqual(found[:2], ["m2", "c335"])                            # among them: by E-Stock code
        self.assertIn("a1", self.ids("الشربيني"))
        self.assertEqual(self.ids("12")[0], "a1")                              # the exact code first
        codes = [c["estock_code"] for c in cu.listing(self.db, self.ctx, "")]  # default: by E-Stock code
        known = [x for x in codes if x is not None]
        self.assertEqual(known, sorted(known))
        self.assertEqual(codes[-1:], [None])                                   # no code: last
        names = [c["name"] for c in cu.listing(self.db, self.ctx, "", sort="name")]
        self.assertEqual(names, sorted(names))


class PosSearchApi(APICase):
    def test_pos_box_finds_by_code_and_title(self):
        add(self.db, self.ctx, "c335", "د/ محمد الشربينى", "كود إي ستوك: 335")
        self.http_login()
        for q in ("335", "د محمد الشربيني"):
            r = self.c.get(f"/api/customers?q={q}", headers=H)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()[0]["id"], "c335", q)
        add(self.db, self.ctx, "hid", "عميل مخفي تجربة", "كود إي ستوك: 77", active=0)
        r = self.c.get("/api/customers?q=77", headers=H).json()
        self.assertEqual(r[0]["id"], "hid")                                  # shown in POS too


class Screens(DBTestCase):
    def test_wording_and_placeholders(self):
        self.assertEqual(JS.count('placeholder="الاسم أو الموبايل أو الكود"'), 2)
        self.assertNotIn('data-f="inactive"', JS)                          # owner: no «موقوف/نشط» wording
        self.assertNotIn("محذوف في إي ستوك", JS)                         # owner 20:59: nothing is deleted there
        self.assertIn('<select id="cuSort"><option value="code">', JS)
        self.assertNotIn('<span class="badge b-err">✕ ناقص</span>', JS)
        self.assertNotIn('<span class="badge b-err">ناقص</span>', JS)
        self.assertIn('<span class="badge b-warn">⚠ في النواقص</span>', JS)


class OneTimeRepair(DBTestCase):
    """Customers / suppliers the move created with is_active=0 come back, once, audited and counted."""

    def setUp(self):
        super().setUp()
        br = self.db.one("SELECT id FROM branches")["id"]
        with self.db.transaction():
            for run, kind in (("rc", "customers"), ("rs", "suppliers")):
                self.db.execute("INSERT INTO import_runs (id, org_id, branch_id, kind, source_system, filename, file_sha256,"
                                " mapping, options, status) VALUES (?,?,?,?, 'estock_db', 'x', ?, '{}', '{}', 'applied')",
                                (run, self.ctx.org_id, br, kind, run))
            self.db.execute("INSERT INTO customers (id, org_id, name, notes, is_active) VALUES ('m1', ?, 'د/ محمد الشربينى',"
                            " 'كود إي ستوك: 335', 0)", (self.ctx.org_id,))
            self.db.execute("INSERT INTO customers (id, org_id, name, is_active) VALUES ('own', ?, 'عميل البرنامج', 0)",
                            (self.ctx.org_id,))                              # not from the move: left alone
            self.db.execute("INSERT INTO suppliers (id, org_id, name, name_norm, is_active) VALUES ('s1', ?, 'مورد', 'mwrd', 0)",
                            (self.ctx.org_id,))
            for n, (run, tid) in enumerate((("rc", "m1"), ("rs", "s1"))):
                self.db.execute("INSERT INTO import_rows (id, run_id, row_no, raw, data, action, target_id)"
                                " VALUES (?,?,?,'{}','{}','create',?)", (f"ir{n}", run, n + 1, tid))

    def test_reactivated_once_audited_and_counted(self):
        from app.dataimport import estock_party_fix as fix
        self.assertEqual(fix.run(self.db), {self.ctx.org_id: 2})
        act = {r["id"]: r["is_active"] for r in self.db.all("SELECT id, is_active FROM customers")}
        self.assertEqual((act["m1"], act["own"]), (1, 0))
        self.assertEqual(self.db.one("SELECT is_active FROM suppliers WHERE id='s1'")[0], 1)
        self.assertEqual(fix.result(self.db, self.ctx.org_id), {"customers": 1, "suppliers": 1})
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='estock.parties_reactivated'"))
        with self.db.transaction():
            self.db.execute("UPDATE customers SET is_active=0 WHERE id='m1'")
        self.assertEqual(fix.run(self.db), {})                               # once only: a later choice is kept


class Speed(DBTestCase):
    def test_search_stays_fast_on_a_real_size_database(self):
        import time
        from app.catalog import search
        rows = [(f"i{n}", self.ctx.org_id, f"T{n}", f"testitem {n} tab", f"testitem {n} tab", f"صنف تجربة {n} أقراص",
                 f"صنف تجربه {n} اقراص", f"k{n}") for n in range(30000)]
        cust = [(f"c{n}", self.ctx.org_id, f"عميل تجربة {n}", f"كود إي ستوك: {n}") for n in range(5000)]
        with self.db.transaction():
            self.db.conn.executemany("INSERT INTO items (id, org_id, code, name_en, name_norm, name_ar, name_ar_norm, dedupe_key)"
                                     " VALUES (?,?,?,?,?,?,?,?)", rows)
            self.db.conn.executemany("INSERT INTO customers (id, org_id, name, notes) VALUES (?,?,?,?)", cust)
        from app.catalog import matching
        t = time.perf_counter(); matching.prewarm(self.db); cold = time.perf_counter() - t   # at start, in the background
        worst = 0.0
        for q in ("T29999", "صنف تيجربة 29999", "testitem 12345", "بيكتول"):
            t = time.perf_counter(); search.search(self.db, self.ctx, q, 8); worst = max(worst, time.perf_counter() - t)
        for q in ("4999", "عميل تجربه 4321", "تيجربة"):
            t = time.perf_counter(); cu.listing(self.db, self.ctx, q); worst = max(worst, time.perf_counter() - t)
        self.assertLess(worst, 1.0, f"slowest search {worst * 1000:.0f} ms")
        print(f"\nslowest search on 30,000 items / 5,000 customers: {worst * 1000:.0f} ms (index build at start {cold:.1f} s)")
