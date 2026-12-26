"""Rules of buying that no test held (24/12/2026). One small mistake at a time was put into the purchase invoice, the return to a supplier
and the supplier's account, and every test that runs that line was asked: these are the mistakes that nobody noticed and that matter.

The heaviest two stand in the program and stood in no test: a line of an approved invoice is never cut in two, and a page left open never
writes over a colleague's work. Synthetic data only."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from app.catalog import service as cat
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import msg
from app.finance import money
from app.inventory import service as inv
from app.procurement import returns, suppliers
from app.purchasing import entry_settings, validation
from app.purchasing.model import ExtractedInvoice, ExtractedLine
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
    ("the discount of its file is explained", lambda t, i, a, b, v: t.p.read_discounts_as(t.ctx, i, "percent", v), "purchase.discount_reading"),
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
        if what == "the discount of its file is explained":
            with self.db.transaction():
                self.db.execute("UPDATE purchase_invoice_lines SET field_sources=json_set(field_sources, '$.discount_bp', 'read', '$.discount_unsaid', '0.2'),"
                                " field_confidence=json_set(field_confidence, '$.discount_bp', 0.5) WHERE id=?", (a,))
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

    def test_what_stops_the_approval(self):
        """What a file or a hand may leave on a line, and the word the screen gives it. None of them is a warning."""
        for n, (code, how) in enumerate((
                ("qty_missing", lambda i, a: self.p.update_line(self.ctx, i, a, {"qty": None}, None)),
                ("unmatched", lambda i, a: self.p.update_line(self.ctx, i, a, {"item_id": None}, None)),
                ("negative_amount", lambda i, a: self.write("discount_bp=-1", a)),
                ("negative_amount", lambda i, a: self.write("discount_bp=10001", a)),
                ("bonus_invalid", lambda i, a: self.write("bonus_qty=-1", a)),
                ("unreadable", lambda i, a: self.write("""field_confidence='{"qty": 0.0}', field_sources='{"qty": "read"}'""", a)),
                ("low_confidence", lambda i, a: self.write("""field_confidence='{"qty": 0.79}', field_sources='{"qty": "read"}'""", a)))):
            i, a, _, _ = self.ready("a line", f"S-{n}")
            with self.subTest(code, n=n):
                self.assertNotIn(code, [x["code"] for x in self.p.get(self.ctx, i)["issues"]])
                how(i, a)
                got = self.p.get(self.ctx, i)
                self.assertIn(("error", code, a), [(x["level"], x["code"], x["line_id"]) for x in got["issues"]])
                self.assertFalse(got["can_approve"])

    def write(self, change: str, line: str):
        with self.db.transaction():
            self.db.execute(f"UPDATE purchase_invoice_lines SET {change} WHERE id=?", (line,))

    def test_a_second_invoice_with_the_same_number_is_not_approved(self):
        """Two drafts of an older release: the number of the one is the number of the other, written with Arabic digits."""
        self.draft(self.line(), no="501")
        i = self.draft(self.line(), no="S-9")
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_no='٥٠١ ' WHERE id=?", (i,))
        self.assertIn(("error", "duplicate_invoice"), [(x["level"], x["code"]) for x in self.p.get(self.ctx, i)["issues"]])
        self.refused(Conflict, validation.MESSAGES["duplicate_invoice"], lambda: self.p.approve(self.ctx, i, None), code="has_blocking_issues")

    def test_the_tax_says_which_lines_it_leaves(self):
        i = self.draft(self.line(), self.line(self.one), {"raw_name": "صنف من غير بطاقة", "qty": 1, "unit_net_price": 100},
                       self.line(unit_net_price=None, public_price=None, batch_no="B2"))
        plan = self.p.vat_preview(self.ctx, i)
        self.assertEqual([p["line_no"] for p in plan["lines"]], [1])
        self.assertEqual([(s["line_no"], s["why"]) for s in plan["skipped"]], [(2, "no_rate"), (3, "unmatched"), (4, "no_net")])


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

    def test_the_boxes_with_no_lot_are_asked_about_too(self):
        """Eight strips that came with no lot and no date, at 40.00 a box: the page shows them at their own price, and «all» moves them."""
        self.approved(self.line(batch_no=None, expiry_date=None), no="S-1")
        i = self.draft(self.line(public_price=4400, batch_no="B2"), no="S-2")
        review = self.p.price_review(self.ctx, i)
        self.assertEqual([(b["id"], b["public_price"], b["qty"]) for b in review["changes"][0]["batches"]], [("", 4000, 8)])
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"], price_token=review["token"], require_price_review=True,
                       price_decisions={self.box: {"mode": "all"}})
        self.assertEqual(self.db.one("SELECT untracked_public_price p FROM items WHERE id=?", (self.box,))["p"], 4400)

    def test_the_usual_answer_is_kept(self):
        mark = self.db.one("SELECT max(rowid) n FROM audit_log")["n"]
        self.assertEqual(self.p.set_price_review_default(self.ctx, "all"), "all")
        self.assertEqual(self.p.price_review_default(self.ctx), "all")
        said = self.db.one("SELECT action, before_json, after_json FROM audit_log WHERE rowid>?", (mark,))
        self.assertEqual((said["action"], json.loads(said["before_json"]), json.loads(said["after_json"])),
                         ("purchase.price_review_default", {"default": "keep"}, {"default": "all"}))

    def test_a_suppliers_own_code_is_learned(self):
        """His paper calls the item by his code. Once a person said which item it is and approved, the next paper with that code finds it, and a
        person still looks when the name on the paper is not the item's name."""
        def paper(no, name):
            return self.p._create_from_extraction(self.ctx, ExtractedInvoice(method="excel", invoice_no=no, invoice_date=local_today().isoformat(), lines=[
                ExtractedLine(raw_name=name, raw_code="IBS-77", qty=1, unit_net_price=Decimal("30"), batch_no="B1", expiry_date=LATER)]), "excel", None, self.sup)
        i = paper("S-1", "SOMETHING UNREADABLE")
        line = self.lines_of(i)[0]
        self.assertIsNone(line["item_id"])
        self.p.update_line(self.ctx, i, line["id"], {"item_id": self.box}, None)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        for no, name, status in (("S-2", "ANOTHER WAY OF WRITING IT", "suggested"), ("S-3", "Synthetic 20 TABLETS", "auto")):
            with self.subTest(name):
                line = self.lines_of(paper(no, name))[0]
                self.assertEqual((line["item_id"], line["match_method"], line["match_status"]), (self.box, "supplier_code", status))

    def test_the_owner_is_told_which_item_and_whose(self):
        """An item of less than three months is received with a reason: the notice names the item, its quantity and the supplier."""
        near = (local_today() + timedelta(days=60)).isoformat()
        cat.update_item(self.db, self.ctx, self.box, {"name_ar": "صنف تجربة"})
        i = self.draft(self.line(expiry_date=near, qty=3, raw_name="SYN 20 T"))
        self.p.acknowledge(self.ctx, i, "very_short_expiry", "المورد هيرجّعها", self.lines_of(i)[0]["id"], None)
        note = self.db.one("SELECT body FROM notifications WHERE kind='very_short_expiry_accepted'")["body"]
        for part in ("صنف تجربة", "كمية 3", "المورد مورد تجربة", "السبب: المورد هيرجّعها"):
            self.assertIn(part, note)

    def test_nothing_is_paid_when_nothing_was_to_be_paid(self):
        i = self.draft(self.line(), pay_source="treasury", pay_amount=0)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 12000)
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_ledger WHERE kind='payment'"))

    def test_more_than_the_invoice_is_never_paid_with_it(self):
        """120.00 of goods and 120.01 to pay: an advance has its own screen."""
        i = self.draft(self.line(), pay_source="treasury", pay_amount=12001)
        v = self.p.get(self.ctx, i)["invoice"]["version"]
        self.refused(ValidationFailed, msg("purchase.paid_over_total", paid="120.01", total="120.00"), lambda: self.p.approve(self.ctx, i, v), code="pay_above_total")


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
        told = [(n["severity"], n["body"]) for n in self.db.all("SELECT severity, body FROM notifications WHERE kind='supplier_return' ORDER BY rowid")]
        self.assertEqual(told, [("warning", "من فاتورة S-1 · مرتجع جزئي من سطر عليه بونص: المورد وافق على نصها"), ("info", "من فاتورة S-1")])

    def test_a_value_above_the_cost_is_in_the_record(self):
        """Opening stock with no invoice behind it, given back at 60.00 a box where it cost 20.00: it passes with the right and a note, and the
        record says which item, at what value and what the bound was."""
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, self.one, "C1", LATER, public_price=5000)
            inv.post_movement(self.db, self.ctx, item_id=self.one, qty_delta=4, batch_id=lot, movement_type="opening", unit_cost=Decimal("20"))
        r = returns.create(self.db, self.ctx, self.sup, [{"item_id": self.one, "batch_id": lot, "qty_base": 1, "unit_value": 6000, "reason": "damaged"}],
                           note="اتفاق مع المورد", explicit_unit_values=True)
        kept = json.loads(self.db.one("SELECT after_json FROM audit_log WHERE action='supplier.return' AND entity_id=?", (r["id"],))["after_json"])
        self.assertEqual([(x["item_id"], x["unit_value"], x["cap"]) for x in kept["over_cost"]], [(self.one, 6000, 2000)])

    def test_what_cost_nothing_goes_back_for_nothing(self):
        """A gift that came at no cost is given back at zero with no question; what was paid for is not."""
        with self.db.transaction():
            for n, cost in (("GIFT", "0"), ("PAID", "20")):
                lot = inv.get_or_create_batch(self.db, self.ctx, self.one if n == "PAID" else self.gift(), n, LATER, public_price=5000)
                inv.post_movement(self.db, self.ctx, item_id=self.db.one("SELECT item_id FROM batches WHERE id=?", (lot,))["item_id"], qty_delta=2,
                                  batch_id=lot, movement_type="opening", unit_cost=Decimal(cost))
        lots = {r["batch_no"]: r for r in self.db.all("SELECT id, item_id, batch_no FROM batches")}
        back = lambda n: returns.create(self.db, self.ctx, self.sup, [{"item_id": lots[n]["item_id"], "batch_id": lots[n]["id"], "qty_base": 1, "unit_value": 0,   # noqa: E731
                                                                      "reason": "damaged"}], explicit_unit_values=True)
        self.assertEqual(back("GIFT")["total"], 0)
        with self.assertRaises(ValidationFailed) as e:
            back("PAID")
        self.assertEqual((e.exception.code, e.exception.details["worth"]), ("zero_reason_required", 2000))

    def gift(self):
        return cat.create_item(self.db, self.ctx, {"name_en": "Synthetic gift", "pack_size": 1, "public_price": 5000})

    def test_the_paper_of_an_old_return_in_strips(self):
        """Five strips of a box of two, from before a return was by the box: two boxes and one strip, and each figure stands for what it says."""
        line = {"item_id": "x", "name_en": "Synthetic 20TAB", "pack_size": 2, "unit_value": 1500, "tax_value": 0}
        got = [returns.slip_lines([{**line, "qty_base": q}])[0] for q in (5, 4, 1)]
        self.assertEqual([(x["qty_text"], x["value"], x["box_price"], x["price_per"]) for x in got],
                         [("2 علبة + 1 وحدة", 7500, 1500, "وحدة"), ("2 علبة", 6000, 3000, "علبة"), ("1 وحدة", 1500, 1500, "وحدة")])


class TestASuppliersCard(RefusalCase):
    def test_what_is_changed_on_it(self):
        suppliers.update(self.db, self.ctx, self.sup, {"phone": "0100", "supplier_type": "warehouse", "is_active": False})
        self.assertEqual(tuple(self.db.one("SELECT name, phone, supplier_type, is_active FROM suppliers WHERE id=?", (self.sup,))), ("مورد تجربة", "0100", "warehouse", 0))
        self.refused(NotFound, "المورد غير موجود", lambda: suppliers.update(self.db, self.ctx, "nobody", {"phone": "1"}))
        self.refused(NotFound, "المورد غير موجود", lambda: suppliers.account(self.db, self.ctx, "nobody"))

    def test_a_period_shows_every_invoice_of_it(self):
        """The list opens on the last fifty; a period that is asked for shows all of its invoices."""
        for n in range(52):
            self.p.create_manual(self.ctx, supplier_id=self.sup)
        day = local_today().isoformat()
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET status='approved', approved_at=created_at")
        self.assertEqual([len(self.p.list(self.ctx)), len(self.p.list(self.ctx, date_from=day, date_to=day))], [50, 52])


class TestHowASupplierWasPaid(RefusalCase):
    def test_the_way_is_written_as_it_was(self):
        """A cheque stays a cheque from whatever place it is drawn; a bank's money is a transfer; the drawer is the drawer."""
        self.approved(self.line(qty=100))
        with self.db.transaction():
            for kind in ("bank", "wallet"):
                money.create_account(self.db, self.ctx, f"حساب {kind}", kind, allow_negative=True)
        place = {r["kind"]: r["id"] for r in self.db.all("SELECT id, kind FROM money_accounts WHERE org_id=?", (self.ctx.org_id,))}
        for n, (source, asked, ref, written) in enumerate(((None, "", None, "cash"), (None, "cheque", "77", "cheque"), (None, "bank", None, "cash"),
                                                           (place["bank"], "", None, "bank"), (place["wallet"], "", None, "wallet"), (place["bank"], "cheque", "78", "cheque"))):
            with self.subTest(source=source and "account", asked=asked):
                lid = suppliers.pay_from(self.db, self.ctx, self.sup, 1000 + n, source, method=asked, ref=ref)      # the same sum twice in a day is asked about
                self.assertEqual(tuple(self.db.one("SELECT pay_method, pay_ref, amount FROM supplier_ledger WHERE id=?", (lid,))), (written, ref, -1000 - n))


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
