"""#291: a customer the pharmacy owes (negative ledger balance, e.g. a cash sale then a return «على حساب العميل»)
must show «له X», not «لا شيء عليه 0.00»: on the customer page, in the list and in the export; a «لهم رصيد» filter finds him.
The «عليهم مستحقات» (debt) filter keeps meaning customers who owe. The display checks are SOURCE-LEVEL checks on
app/web/app.js (the same style as test_customer_search_update1.py), not a browser run."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from app.sales import customers as cu
from tests.helpers import DBTestCase

WEB = Path(__file__).resolve().parent.parent / "app" / "web"
JS = (WEB / "app.js").read_text(encoding="utf-8")
EN = (WEB / "i18n-en.js").read_text(encoding="utf-8")


def ledger(db, ctx, cid, name, amount):
    with db.transaction():
        db.execute("INSERT INTO customers (id, org_id, name) VALUES (?,?,?)", (cid, ctx.org_id, name))
        if amount:
            db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind) VALUES (?,?,?,?,?)",
                       (cid + "-l", ctx.org_id, cid, amount, "adjustment"))


class Filter(DBTestCase):
    def test_credit_filter_finds_only_the_customer_the_pharmacy_owes(self):
        ledger(self.db, self.ctx, "owes", "عميل مدين", 5000)
        ledger(self.db, self.ctx, "owed", "عميل له رصيد", -3000)
        ledger(self.db, self.ctx, "zero", "عميل صفر", 0)
        ids = lambda only: [c["id"] for c in cu.listing(self.db, self.ctx, only=only)]
        self.assertEqual(ids("credit"), ["owed"])
        self.assertEqual(ids("debt"), ["owes"])                 # unchanged: debt means they owe us

    def test_credit_sorted_by_balance_puts_the_biggest_amount_we_owe_first(self):   # fix 1
        ledger(self.db, self.ctx, "small", "أ", -3000)
        ledger(self.db, self.ctx, "big", "ب", -50000)
        ledger(self.db, self.ctx, "mid", "ج", -10000)
        self.assertEqual([c["id"] for c in cu.listing(self.db, self.ctx, only="credit", sort="balance")], ["big", "mid", "small"])
        self.assertEqual([c["id"] for c in cu.listing(self.db, self.ctx, only="credit")], ["big", "mid", "small"])   # default
        ledger(self.db, self.ctx, "d1", "د", 100)
        ledger(self.db, self.ctx, "d2", "هـ", 900)
        self.assertEqual([c["id"] for c in cu.listing(self.db, self.ctx, only="debt")], ["d2", "d1"])   # debt order unchanged


class Display(DBTestCase):
    def test_page_list_and_export_show_what_we_owe(self):
        self.assertNotIn("money(Math.max(0, c.balance))", JS)   # the page clamp that hid the negative balance
        self.assertRegex(JS, r"c\.balance < 0[^\n]*له")           # page / list say «له»
        self.assertIn('data-f="credit"', JS)                    # the filter button
        for ar in ("لهم رصيد", "العملاء الذين لهم رصيد"):
            self.assertIn(f'"{ar}":', EN)

    def test_header_export_and_footer(self):
        self.assertIn("<th>الهاتف</th><th>الرصيد</th><th>الطلب الشهري</th>", JS)        # fix 2: neutral header
        row = JS[JS.index("rows: list.map((c) => [c.name, c.name_alt"):]
        row = row[:row.index("]) }")]
        self.assertTrue(row.endswith('c.whatsapp_ok ? "موافق" : "", Math.max(0, -c.balance)'), row[-120:])   # fix 3: «له» is appended last
        self.assertIn('Tx("واتساب"), M("له")]', JS)
        self.assertIn('Math.max(0, c.balance), c.credit_limit, c.next_refill', JS)        # عليه / حد الآجل keep their columns
        self.assertIn('nOwed = list.filter((c) => c.balance < 0).length', JS)       # v4: plural by owed rows, not list size
        self.assertIn("owed = list.reduce((a, c) => a + Math.max(0, -c.balance), 0)", JS)   # fix 4: total we owe
        self.assertIn('${owed ? ` — ${nOwed > 1 ? "لهم" : "له"} <bdi>${money(owed)}</bdi> ج` : ""}', JS)   # v3: plural

    def test_credit_filter_opens_biggest_first(self):                      # v3, source-level (not a browser run)
        self.assertIn('<option value="balance" ${filter === "credit" ? "selected" : ""}>', JS)   # opened on the credit filter
        self.assertIn('if (b.dataset.f === "credit") { if ($("#cuSort").value === "code") { $("#cuSort").value = "balance"; AUTO_SORT = true; }', JS)
        self.assertIn('else if (AUTO_SORT) { $("#cuSort").value = "code"; AUTO_SORT = false; }', JS)   # leaving it restores the order
        self.assertIn('$("#cuSort").addEventListener("change", () => { AUTO_SORT = false; load(); });', JS)   # a manual pick sticks


@unittest.skipUnless(shutil.which("node"), "Node not available")
class EnglishMode(unittest.TestCase):
    """The app's own trString() on the exact text nodes the customers screen renders (fix 5)."""
    def test_badge_footer_filter_and_header_read_english(self):
        root = WEB.parent.parent
        texts = ["1 عميل", "3 عميل", "11 عميل", "21 عميل", "✓ بعد التحديث رجع يظهر في البحث 1 عميل و2 مورد كانوا مستخبيين من نقل إي ستوك", "✓ بعد التحديث رجع يظهر في البحث 3 عميل و1 مورد كانوا مستخبيين من نقل إي ستوك", "له ", " — له ", " — لهم ", " ج", "لهم رصيد", "العملاء الذين لهم رصيد", "الرصيد"]
        r = subprocess.run([shutil.which("node"), str(root / "tests" / "i291_tr.js"), str(root), json.dumps(texts)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        got = json.loads(r.stdout)
        self.assertEqual(got["له "].strip(), "We owe")                        # the list badge «له <bdi>30.00</bdi>»
        self.assertEqual(got[" — له "].strip(" —"), "We owe")                # the footer
        self.assertEqual((got["1 عميل"], got["3 عميل"], got["11 عميل"], got["21 عميل"]),
                         ("1 customer", "3 customers", "11 customers", "21 customers"))   # v4: singular, plurals unchanged
        one = got["✓ بعد التحديث رجع يظهر في البحث 1 عميل و2 مورد كانوا مستخبيين من نقل إي ستوك"]   # the other screen using the pattern
        three = got["✓ بعد التحديث رجع يظهر في البحث 3 عميل و1 مورد كانوا مستخبيين من نقل إي ستوك"]   # (update screen, parties_reactivated)
        self.assertIn("1 customer ", one)
        self.assertNotIn("1 customers", one)
        self.assertIn("3 customers ", three)
        self.assertEqual(got[" — لهم "].strip(" —"), "We owe them")           # v3: the plural footer
        self.assertEqual(got[" ج"].strip(), "EGP")
        self.assertEqual(got["لهم رصيد"], "We owe them")
        self.assertEqual(got["الرصيد"], "Balance")
        # and the badge markup really is «له» text then the amount in its own element
        self.assertIn('<span class="badge b-warn">له <bdi>${money(-c.balance)}</bdi></span>', JS)
