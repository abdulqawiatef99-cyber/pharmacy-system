"""Rules of buying that no test held (24/12/2026). One small mistake at a time was put into the purchase invoice, the return to a supplier
and the supplier's account, and every test that runs that line was asked: these are the mistakes that nobody noticed and that matter.

The heaviest: a line of an approved invoice could have been cut in two, and a page left open could have written over a colleague's work.
Synthetic data only."""
import json
from datetime import timedelta
from unittest import mock

from app.catalog import service as cat
from app.core.errors import Conflict
from app.core.messages import msg
from app.finance import money
from app.inventory import service as inv
from app.procurement import returns, suppliers
from app.purchasing import entry_settings, validation
from app.sales.service import local_today
from tests.test_refusals_purchases import LATER, OTHER, RefusalCase

WHY = "سبب مكتوب"

# every way a draft is changed: (name, how, what the audit calls it); a and b are two lines that may be joined, v the version the page has
EDITS = [
    ("the header", lambda t, i, a, b, v: t.p.update_header(t.ctx, i, {"extra_discount": 100}, v), "purchase.header_edit"),
    ("a line", lambda t, i, a, b, v: t.p.update_line(t.ctx, i, a, {"qty": 6}, v), "purchase.line_edit"),
    ("a new line", lambda t, i, a, b, v: t.p.add_line(t.ctx, i, t.line(t.one), v), "purchase.line_add"),
    ("a line is taken out", lambda t, i, a, b, v: t.p.delete_line(t.ctx, i, a, v), "purchase.line_delete"),
    ("two lines are joined", lambda t, i, a, b, v: t.p.merge_lines(t.ctx, i, a, b, v), "purchase.line_merge"),
    ("a line is cut in two", lambda t, i, a, b, v: t.p.split_line(t.ctx, i, a, 1, OTHER, "B9", v), "purchase.line_split"),
    ("a new item from a line", lambda t, i, a, b, v: t.p.create_item_from_line(t.ctx, i, a, {"name_en": "Synthetic new 10TAB"}, v), "purchase.line_edit"),
    ("a problem is accepted", lambda t, i, a, b, v: t.p.acknowledge(t.ctx, i, "total_mismatch", WHY, None, v), "purchase.issue_ack"),
    ("the tax of the items", lambda t, i, a, b, v: t.p.apply_vat(t.ctx, i, v), "purchase.vat_applied"),
    ("the tax is taken back", lambda t, i, a, b, v: t.p.undo_vat(t.ctx, i, v), "purchase.vat_undone"),
]


class TestADraftAndWhatFollowsEachChange(RefusalCase):
    def setUp(self):
        super().setUp()
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        with self.db.transaction():
            self.db.execute("UPDATE items SET vat_bp=1400 WHERE id=?", (self.box,))

    def ready(self, what: str, no: str):
        i = self.draft(self.line(), self.line(), no=no, declared_total=99900)
        if what == "the tax is taken back":
            self.p.apply_vat(self.ctx, i, None)
        a, b = (x["id"] for x in self.lines_of(i)[:2])
        return i, a, b, self.p.get(self.ctx, i)["invoice"]["version"]

    def test_what_is_approved_is_never_changed(self):
        for n, (what, change, _) in enumerate(EDITS):
            i, a, b, v = self.ready(what, f"S-{n}")
            with self.db.transaction():
                self.db.execute("UPDATE purchase_invoices SET status='approved' WHERE id=?", (i,))
            with self.subTest(what):
                self.refused(Conflict, msg("purchase.invoice_not_draft"), lambda: change(self, i, a, b, v), code="not_draft")

    def test_a_page_that_is_behind_is_told_so(self):
        for n, (what, change, _) in enumerate(EDITS):
            i, a, b, v = self.ready(what, f"S-{n}")
            with self.subTest(what):
                self.refused(Conflict, msg("purchase.stale_version_other_user"), lambda: change(self, i, a, b, v - 1), code="stale_version")

    def test_each_change_moves_the_version_the_total_and_the_record(self):
        """The version, or a colleague's open page would write over it; the invoice's total, for the lists and the money read it from the
        invoice and not from its lines; and one line in the record with who did it."""
        for n, (what, change, called) in enumerate(EDITS):
            i, a, b, v = self.ready(what, f"S-{n}")
            mark = self.db.one("SELECT max(rowid) n FROM audit_log")["n"]
            change(self, i, a, b, v)
            now = dict(self.db.one("SELECT * FROM purchase_invoices WHERE id=?", (i,)))
            lines = [dict(r) for r in self.db.all("SELECT * FROM purchase_invoice_lines WHERE invoice_id=?", (i,))]
            said = self.db.all("SELECT action, user_id FROM audit_log WHERE rowid>? AND entity_id=?", (mark, i))
            with self.subTest(what):
                self.assertGreater(now["version"], v)
                self.assertEqual(now["computed_total"], validation.computed_total(now, lines))
                self.assertIn((called, self.ctx.user_id), [tuple(r) for r in said])

    def test_an_expiry_typed_by_mistake_can_be_emptied(self):
        i, a, _, _ = self.ready("a line", "S-1")
        line = self.p.update_line(self.ctx, i, a, {"expiry_date": None}, None)["lines"][0]
        self.assertEqual((line["expiry_date"], line["expiry_precision"]), (None, None))

    def test_a_line_with_no_quantity_stops_the_approval(self):
        i, a, _, _ = self.ready("a line", "S-1")
        got = self.p.update_line(self.ctx, i, a, {"qty": None}, None)
        self.assertIn(("error", "qty_missing", a), [(x["level"], x["code"], x["line_id"]) for x in got["issues"]])
        self.assertFalse(got["can_approve"])


class TestWhatAnApprovalLeavesBehind(RefusalCase):
    def test_the_boxes_whose_price_changed_are_in_the_record(self):
        """Which boxes on the shelf took the new price, how many, from what and to what: the only place it can be read afterwards."""
        self.approved(no="S-1")
        i = self.draft(self.line(public_price=4400, batch_no="B2"), no="S-2")
        review = self.p.price_review(self.ctx, i)
        lot = review["changes"][0]["batches"][0]["id"]
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"], price_token=review["token"], require_price_review=True,
                       price_decisions={self.box: {"mode": "all"}})
        kept = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='purchase.approve' AND entity_id=?", (i,))["after_json"])
        self.assertEqual(kept["stock_price_decisions"], [{"item_id": self.box, "mode": "all", "batches": [{"id": lot, "qty": 8, "old": 4000, "new": 4400}]}])

    def test_the_owner_is_told_which_item_and_whose(self):
        """An item of less than three months is received with a reason: the notice names the item, its quantity and the supplier."""
        near = (local_today() + timedelta(days=60)).isoformat()
        i = self.draft(self.line(expiry_date=near, qty=3))
        self.p.acknowledge(self.ctx, i, "very_short_expiry", "المورد هيرجّعها", self.lines_of(i)[0]["id"], None)
        note = self.db.one("SELECT body FROM notifications WHERE kind='very_short_expiry_accepted'")["body"]
        for part in ("Synthetic 20TAB", "كمية 3", "المورد مورد تجربة", "السبب: المورد هيرجّعها"):
            self.assertIn(part, note)

    def test_nothing_is_paid_when_nothing_was_to_be_paid(self):
        i = self.draft(self.line(), pay_source="treasury", pay_amount=0)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 12000)
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_ledger WHERE kind='payment'"))


class TestAReturn(RefusalCase):
    def test_each_has_its_own_number(self):
        """Three returns by the two ways there are: 1, 2 and 3. The supplier's representative signs the number."""
        i = self.approved(self.line(self.one))
        line = returns.from_invoice(self.db, self.ctx, self.sup, "S-1")["lines"][0]
        one = [{"purchase_line_id": line["id"], "paid_units": 1, "reason": "damaged"}]
        first = returns.create_from_invoice(self.db, self.ctx, self.sup, i, one)
        second = returns.create_from_invoice(self.db, self.ctx, self.sup, i, one)
        third = returns.create(self.db, self.ctx, self.sup, [{"item_id": self.one, "batch_id": line["batch_id"], "qty_base": 1, "reason": "damaged"}])
        self.assertEqual([r["return_no"] for r in (first, second, third)], [1, 2, 3])

    def test_a_part_of_a_bonus_line_says_why_on_the_paper(self):
        i = self.approved(self.line(self.one, qty=4, bonus_qty=1))
        line = returns.from_invoice(self.db, self.ctx, self.sup, "S-1")["lines"][0]
        part = [{"purchase_line_id": line["id"], "paid_units": 2, "bonus_units": 0, "reason": "damaged"}]
        r = returns.create_from_invoice(self.db, self.ctx, self.sup, i, part, partial_bonus_reason="المورد وافق على نصها", note="اتسلّم للمندوب")
        self.assertEqual(r["note"], "اتسلّم للمندوب — مرتجع جزئي من سطر عليه بونص: المورد وافق على نصها")
        whole = returns.create_from_invoice(self.db, self.ctx, self.sup, i, [{**part[0], "bonus_units": 1}], note="الباقي")
        self.assertEqual(whole["note"], "الباقي")

    def test_a_value_above_the_cost_is_in_the_record(self):
        """Opening stock with no invoice behind it, given back at 60.00 a box where it cost 20.00: it passes with the right and a note, and the
        record says which item, at what value and what the bound was."""
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.one, "C1", LATER, public_price=5000)
            inv.post_movement(self.db, self.ctx, item_id=self.one, qty_delta=4, batch_id=lot, movement_type="opening", unit_cost=inv.Decimal("20"))
        r = returns.create(self.db, self.ctx, self.sup, [{"item_id": self.one, "batch_id": lot, "qty_base": 1, "unit_value": 6000, "reason": "damaged"}],
                           note="اتفاق مع المورد", explicit_unit_values=True)
        kept = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='supplier.return' AND entity_id=?", (r["id"],))["after_json"])
        self.assertEqual([(x["item_id"], x["unit_value"], x["cap"]) for x in kept["over_cost"]], [(self.one, 6000, 2000)])


class TestHowASupplierWasPaid(RefusalCase):
    def test_the_way_is_written_as_it_was(self):
        """A cheque stays a cheque from whatever place it is drawn; a bank's money is a transfer; the drawer is the drawer."""
        self.approved(self.line(qty=100))
        with self.db.transaction():
            for kind in ("bank", "wallet"):
                money.create_account(self.db, self.ctx, f"حساب {kind}", kind, allow_negative=True)
        place = {r["kind"]: r["id"] for r in self.db.all("SELECT id, kind FROM money_accounts WHERE org_id=?", (self.ctx.org_id,))}
        for source, asked, ref, written in ((None, "", None, "cash"), (None, "cheque", "77", "cheque"), (None, "bank", None, "cash"),
                                            (place["bank"], "", None, "bank"), (place["wallet"], "", None, "wallet"), (place["bank"], "cheque", "78", "cheque")):
            with self.subTest(source=source and "account", asked=asked):
                lid = suppliers.pay_from(self.db, self.ctx, self.sup, 1000, source, method=asked, ref=ref)
                self.assertEqual(tuple(self.db.one("SELECT pay_method, pay_ref, amount FROM supplier_ledger WHERE id=?", (lid,))), (written, ref, -1000))


class TestASuggestion(RefusalCase):
    def test_the_last_discount_needs_a_supplier_and_an_item(self):
        self.approved(self.line(unit_net_price=None, discount_bp=2500))
        i = self.p.create_manual(self.ctx)
        self.assertIsNone(self.p.last_supplier_discount(self.ctx, i, self.box))
        self.p.update_header(self.ctx, i, {"supplier_id": self.sup}, None)
        self.assertIsNone(self.p.last_supplier_discount(self.ctx, i, ""))
        self.assertEqual(self.p.last_supplier_discount(self.ctx, i, self.box)["discount_bp"], 2500)


class TestAnApprovalIsWholeOrNothing(RefusalCase):
    def test_a_fault_in_its_last_step_leaves_nothing(self):
        """The stock, the account and the state are one step: a fault while the payment is written takes the boxes back off the shelf too."""
        i = self.draft(self.line(), pay_source="treasury", pay_amount=1000)
        before = self.everything()
        with mock.patch.object(suppliers, "pay_from", side_effect=RuntimeError("the disk is full")), self.assertRaises(RuntimeError):
            self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        self.assertEqual(self.everything(), before)
