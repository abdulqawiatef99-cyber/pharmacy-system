"""Full review 15/12, purchasing N6 (plan item 10): an approved purchase invoice showed its cost through its issues to
a person without costs.read. The figures of a difference (a total's declared / computed / difference, a line's
expected / actual, a cost per unit, a line's amount) are the purchase price the invoice screen already hides from
that person (review M-039). On an invoice that is no longer a draft they leave every issue and every accepted
difference; the code, the message, the reason, who accepted it and when stay. A draft keeps them for whoever enters
it, and the owner (costs.read) keeps them everywhere. The same answer also carried the raw «paid now» amount, the
figure M-039 already hid under «pay». Synthetic data only."""
from datetime import timedelta

from starlette.testclient import TestClient

from app.catalog import service as catalog
from app.core import people
from app.purchasing.service import Purchasing
from app.sales.cash import CashDrawer
from app.sales.service import local_today
from tests.test_api import APICase

PW = "Staff-Pass-2026"
REASON = "تقريب المورد تجربة"
MONEY_KEYS = {"declared", "computed", "difference", "expected", "actual", "cost", "amount"}


def keys(value) -> set[str]:
    """Every key anywhere inside an answer."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys(v)}
    return set()


class TestApprovedPurchaseIssuesHideCost(APICase):
    def setUp(self):
        super().setUp()
        self.purch = Purchasing(self.db, self.s)
        self.company = catalog.create_supplier(self.db, self.ctx, name="Synthetic Company", supplier_type="company")
        self.brufen = catalog.create_item(self.db, self.ctx, {"name_en": "Synthetic Brufen 400mg 20 tab",
                                                              "pack_size": 1, "public_price": 5000})
        people.add_user(self.db, self.ctx, username="asst1", full_name="مساعد", password=PW, role_code="assistant")
        self.staff = self.login("asst1", PW)
        self.assertFalse(self.staff.can("costs.read"))
        self.expiry = (local_today() + timedelta(days=700)).isoformat()

    def draft(self, no, lines, **head):
        inv = self.purch.create_manual(self.ctx, supplier_id=self.company)
        self.purch.update_header(self.ctx, inv, {"invoice_no": no, **head}, None)
        for line in lines:
            self.purch.add_line(self.ctx, inv, {"expiry_date": self.expiry, **line}, None)
        return inv

    def with_differences(self) -> str:
        """A draft with every difference that carries money, each accepted with a written reason: the printed total
        99.99 against 49.00 of lines; a line total typed as 45.00 for 1 x 40.00; a line at 95% off, its pack at 2.00
        against a public price of 40.00 and 1.00 a unit against the branch's last cost of 15.00."""
        first = self.draft("SYN-L0", [{"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 2500}])
        self.purch.approve(self.ctx, first, None)                  # the last cost: 30.00 a pack of 2 = 15.00 a unit
        inv = self.draft("SYN-L1", [{"item_id": self.pan, "qty": 2, "public_price": 4000, "discount_bp": 9500},
                                    {"item_id": self.brufen, "qty": 1, "public_price": 5000, "discount_bp": 2000,
                                     "line_total": 4500}], declared_total=9999)
        for issue in self.purch.get(self.ctx, inv)["issues"]:
            if issue["level"] == "error" and not issue["acknowledged"]:
                self.purch.acknowledge(self.ctx, inv, issue["code"], REASON, issue["line_id"], None)
        accepted = {a["code"] for a in self.purch.get(self.ctx, inv)["invoice"]["acknowledged_issues"]}
        self.assertEqual(accepted, {"total_mismatch", "line_total_mismatch", "unusual_public_price",
                                    "unusual_last_cost"})
        return inv

    def approved(self) -> str:
        inv = self.with_differences()
        self.purch.approve(self.ctx, inv, None)
        return inv

    # ---- the finding: the assistant read the cost through the issues of an approved invoice
    def test_staff_does_not_read_cost_through_issues(self):
        got = self.purch.get(self.staff, self.approved())
        self.assertTrue(got["issues"] and got["invoice"]["acknowledged_issues"])
        self.assertFalse([i for i in got["issues"] if "details" in i])
        self.assertFalse([a for a in got["invoice"]["acknowledged_issues"] if "details" in a])
        self.assertFalse(MONEY_KEYS & keys(got["issues"]) | MONEY_KEYS & keys(got["invoice"]["acknowledged_issues"]))

    def test_the_owner_still_sees_the_figures(self):
        got = self.purch.get(self.ctx, self.approved())
        total = next(i for i in got["issues"] if i["code"] == "total_mismatch")
        self.assertEqual(total["details"], {"declared": 9999, "computed": 4900, "difference": 5099})
        self.assertTrue(total["acknowledged"])
        accepted = {a["code"]: a["details"] for a in got["invoice"]["acknowledged_issues"]}
        self.assertEqual(accepted["total_mismatch"], {"declared": 9999, "computed": 4900, "difference": 5099})
        self.assertEqual(accepted["line_total_mismatch"], {"expected": 4000, "actual": 4500})
        self.assertEqual(accepted["unusual_public_price"]["amount"], 400)
        self.assertEqual(accepted["unusual_last_cost"]["cost"], "1.000000")

    def test_the_reason_who_and_when_stay_for_the_assistant(self):
        inv = self.approved()
        owner, staff = self.purch.get(self.ctx, inv), self.purch.get(self.staff, inv)
        for a in staff["invoice"]["acknowledged_issues"]:
            self.assertEqual(set(a), {"code", "line_id", "reason", "by", "at"})
            self.assertEqual((a["reason"], a["by"]), (REASON, self.ctx.user_id))
            self.assertTrue(a["at"])
        # nothing but the figures goes: the same issues, messages and acceptances as the owner's
        self.assertEqual([{k: v for k, v in a.items() if k != "details"}
                          for a in owner["invoice"]["acknowledged_issues"]], staff["invoice"]["acknowledged_issues"])
        self.assertEqual([{k: v for k, v in i.items() if k != "details"} for i in owner["issues"]], staff["issues"])
        total = next(i for i in staff["issues"] if i["code"] == "total_mismatch")
        self.assertTrue(total["acknowledged"])
        self.assertEqual(total["message"], "إجمالي الفاتورة المطبوع لا يساوي مجموع الأصناف")

    def test_a_draft_keeps_the_figures_for_whoever_enters_it(self):
        got = self.purch.get(self.staff, self.with_differences())     # still a draft: the entry screen's «الفرق»
        total = next(i for i in got["issues"] if i["code"] == "total_mismatch")
        self.assertEqual(total["details"]["difference"], 5099)
        self.assertTrue(all("details" in a for a in got["invoice"]["acknowledged_issues"]))

    def test_a_cancelled_invoice_hides_them_too(self):
        inv = self.approved()
        self.purch.cancel(self.ctx, inv, "إلغاء تجربة بعد الاعتماد", None)
        got = self.purch.get(self.staff, inv)
        self.assertEqual(got["invoice"]["status"], "cancelled")
        self.assertFalse([x for x in got["issues"] + got["invoice"]["acknowledged_issues"] if "details" in x])

    def test_the_invoice_page_answer_carries_no_figure_for_the_assistant(self):
        inv = self.approved()
        staff = TestClient(self.app)
        self.http_login("asst1", PW, client=staff)
        r = staff.get(f"/api/purchases/{inv}")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(MONEY_KEYS & (keys(body["issues"]) | keys(body["invoice"]["acknowledged_issues"])), set())
        self.assertTrue(body["invoice"]["acknowledged_issues"])

    def test_the_amount_paid_now_is_hidden_like_the_payment(self):
        CashDrawer(self.db).open(self.ctx, 20000)
        inv = self.draft("SYN-P1", [{"item_id": self.brufen, "qty": 2, "public_price": 5000, "discount_bp": 2000}],
                         pay_source="drawer", pay_amount=3000)       # 30.00 of 80.00 paid now from the drawer
        self.purch.approve(self.ctx, inv, None)
        staff = self.purch.get(self.staff, inv)["invoice"]
        self.assertNotIn("pay", staff)
        self.assertNotIn("pay_amount", staff)
        self.assertEqual(self.purch.get(self.ctx, inv)["invoice"]["pay_amount"], 3000)     # the owner keeps it
