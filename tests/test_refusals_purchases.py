"""The refusals of buying that no test had ever seen: 48 of the 151 of the purchase invoice, the return to a supplier and the supplier's
account (counted on 24/12/2026: every test that needs no browser was run, and each line that refuses was looked at).

Each entry here is a person's mistake or a late screen; the server refuses it in the words of the program, with its code, and nothing of
the pharmacy moves: every table is the same before and after. Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from app import config
from app.catalog import service as cat
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.messages import msg
from app.core.numbers import MAX_SAFE
from app.procurement import returns, suppliers
from app.purchasing import validation
from app.purchasing.model import ExtractedInvoice, ExtractedLine
from app.purchasing.service import Purchasing
from app.sales.service import local_today
from tests.helpers import DBTestCase

LATER = (date.today() + timedelta(days=700)).isoformat()
OTHER = (date.today() + timedelta(days=800)).isoformat()


class RefusalCase(DBTestCase):
    """A pharmacy with one supplier and two items; `refused` holds the whole database still around a refusal."""
    maxDiff = None

    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "up"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company")
        self.box = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic 20TAB", "pack_size": 2, "public_price": 4000})
        self.one = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic cream", "pack_size": 1, "public_price": 5000})

    def everything(self) -> dict:
        names = [r["name"] for r in self.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: sorted(repr(tuple(r)) for r in self.db.all(f'SELECT * FROM "{n}"')) for n in names}

    def refused(self, kind, words: str, call, *, code: str | None = None):
        before = self.everything()
        with self.assertRaises(kind) as e:
            call()
        self.assertEqual(e.exception.message, words)
        if code:
            self.assertEqual(e.exception.code, code)
        self.assertEqual(self.everything(), before, "a refusal wrote something")

    def draft(self, *lines, no="S-1", **header) -> str:
        i = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.update_header(self.ctx, i, {"invoice_no": no, **header}, None)
        for line in lines:
            self.p.add_line(self.ctx, i, line, None)
        return i

    def line(self, item=None, **more) -> dict:
        return {"item_id": item or self.box, "qty": 4, "unit_net_price": 3000, "public_price": 4000, "batch_no": "B1", "expiry_date": LATER, **more}

    def lines_of(self, i) -> list[dict]:
        return self.p.get(self.ctx, i)["lines"]

    def approved(self, *lines, no="S-1") -> str:
        i = self.draft(*(lines or (self.line(),)), no=no)
        self.p.approve(self.ctx, i, self.p.get(self.ctx, i)["invoice"]["version"])
        return i


class TestTheInvoice(RefusalCase):
    def test_a_file_that_is_empty_or_too_large(self):
        self.refused(ValidationFailed, msg("purchase.file_empty"), lambda: self.p.import_file(self.ctx, b"", "x.xlsx"))
        small = Purchasing(self.db, replace(self.p.s, max_upload_bytes=10))
        self.refused(ValidationFailed, msg("purchase.file_too_large"), lambda: small.import_file(self.ctx, b"x" * 11, "x.xlsx"))

    def test_nobody_buys_for_no_branch(self):
        self.refused(ValidationFailed, msg("purchase.branch_missing"), lambda: self.p.create_manual(replace(self.ctx, branch_id=None)))

    def test_the_same_file_twice_at_one_moment_is_one_invoice(self):
        """Both uploads look before either is written; the second look, under the write lock, stops the later one."""
        file_id, _ = self.p._store_file(self.ctx, b"a paper", "p.csv", "text/csv")
        paper = ExtractedInvoice(method="excel", lines=[ExtractedLine(raw_name="Synthetic 20TAB", qty=1, unit_net_price=Decimal("30"))])
        self.p._create_from_extraction(self.ctx, paper, "excel", file_id, self.sup)
        look, looks = self.p._duplicate_file_id, []

        def first_look_too_early(ctx, fid):
            looks.append(fid)
            return None if len(looks) == 1 else look(ctx, fid)
        with mock.patch.object(self.p, "_duplicate_file_id", side_effect=first_look_too_early):
            self.refused(Conflict, msg("purchase.file_already_invoice"), code="duplicate_file",
                         call=lambda: self.p._create_from_extraction(self.ctx, paper, "excel", file_id, self.sup))
        self.assertEqual(len(looks), 2)

    def test_the_header(self):
        i = self.draft(self.line())
        for changes, kind, words in (
                ({"extra_discount": -1}, ValidationFailed, msg("purchase.value_negative")),
                ({"extra_tax": -1}, ValidationFailed, msg("purchase.value_negative")),
                ({"declared_total": -1}, ValidationFailed, msg("purchase.value_negative")),
                ({"pay_amount": 10.5}, ValidationFailed, msg("purchase.paid_amount_invalid")),
                ({"pay_amount": True}, ValidationFailed, msg("purchase.paid_amount_invalid")),
                ({"status": "approved"}, ValidationFailed, msg("purchase.fields_not_editable", fields="status"))):
            with self.subTest(changes=changes):
                self.refused(kind, words, lambda: self.p.update_header(self.ctx, i, changes, None))

    def test_a_number_taken_between_the_look_and_the_save(self):
        self.draft(self.line(), no="S-1")
        i = self.draft(self.line(), no="S-2")
        with mock.patch.object(self.p, "duplicate_of", return_value=None):       # the other invoice took it a moment ago
            self.refused(Conflict, msg("purchase.invoice_number_duplicate"), code="duplicate_invoice",
                         call=lambda: self.p.update_header(self.ctx, i, {"invoice_no": "S-1"}, None))

    def test_the_list_of_a_period_that_is_no_period(self):
        for a, b in (("x", "2026-12-24"), ("2026-12-24", "31/12/2026")):
            with self.subTest(a=a, b=b):
                self.refused(ValidationFailed, msg("purchase.date_invalid"), lambda: self.p.list(self.ctx, date_from=a, date_to=b))

    def test_an_invoice_dated_tomorrow_is_not_approved(self):
        """The screen never saves one; a draft of an older release may hold it."""
        i = self.draft(self.line())
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET invoice_date=? WHERE id=?", ((local_today() + timedelta(days=1)).isoformat(), i))
        self.refused(Conflict, msg("purchase.invoice_date_future_approve"), lambda: self.p.approve(self.ctx, i, None), code="invoice_date_future")

    def test_cancelling(self):
        i = self.approved()
        v = self.p.get(self.ctx, i)["invoice"]["version"]
        self.refused(ValidationFailed, msg("purchase.cancel_reason_required"), lambda: self.p.cancel(self.ctx, i, " غلط ", v))
        self.refused(Conflict, msg("purchase.stale_version"), lambda: self.p.cancel(self.ctx, i, "اتسجلت غلط", v - 1), code="stale_version")
        self.p.cancel(self.ctx, i, "اتسجلت غلط", v)
        self.assertEqual(self.db.one("SELECT sum(qty_delta) q FROM stock_movements WHERE ref_id=?", (i,))["q"], 0)
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 0)
        self.refused(Conflict, msg("purchase.invoice_already_cancelled"), lambda: self.p.cancel(self.ctx, i, "اتسجلت غلط", None))


class TestALine(RefusalCase):
    def test_what_is_typed_on_it(self):
        i = self.draft(self.line())
        lid = self.lines_of(i)[0]["id"]
        gone = cat.create_item(self.db, self.ctx, {"name_en": "Synthetic stopped", "public_price": 1000})
        with self.db.transaction():
            self.db.execute("UPDATE items SET status='inactive' WHERE id=?", (gone,))
        _, other = self.second_tenant()
        theirs = cat.create_item(self.db, other, {"name_en": "Synthetic theirs", "public_price": 1000})
        for changes, kind, words, code in (
                ({"line_no": 7}, ValidationFailed, msg("purchase.fields_not_editable", fields="line_no"), None),
                ({"item_id": gone}, NotFound, msg("purchase.item_missing"), None),
                ({"item_id": theirs}, NotFound, msg("purchase.item_missing"), None),
                ({"tax_included": 2}, ValidationFailed, msg("purchase.tax_included_invalid"), "tax_included_invalid"),
                ({"tax_included": True}, ValidationFailed, msg("purchase.tax_included_invalid"), "tax_included_invalid"),
                ({"expiry_date": "13/2027"}, ValidationFailed, msg("purchase.expiry_unreadable"), None),
                ({"raw_name": "  "}, ValidationFailed, msg("purchase.item_name_required"), None),
                ({"unit_net_price": 5 * 10 ** 15}, ValidationFailed, msg("purchase.line_total_over_ceiling"), None)):
            with self.subTest(changes=changes):
                self.refused(kind, words, lambda: self.p.update_line(self.ctx, i, lid, changes, None), code=code)

    def test_more_units_than_a_number_holds(self):
        """5e15 boxes of two are more units than the program can count; the boxes alone still fit."""
        i = self.draft(self.line(qty=1))
        self.refused(ValidationFailed, msg("purchase.qty_with_bonus_over_ceiling"),
                     lambda: self.p.update_line(self.ctx, i, self.lines_of(i)[0]["id"], {"bonus_qty": 5 * 10 ** 15}, None))

    def test_two_lines_that_fit_and_a_total_that_does_not(self):
        i = self.draft(self.line(self.box, qty=1, unit_net_price=None, public_price=None, line_total=MAX_SAFE))
        self.refused(ValidationFailed, msg("purchase.invoice_total_over_ceiling"),
                     lambda: self.p.add_line(self.ctx, i, self.line(self.one, qty=1, unit_net_price=None, public_price=None, line_total=MAX_SAFE), None))

    def test_a_line_of_nothing(self):
        i = self.draft()
        self.refused(ValidationFailed, msg("purchase.item_name_required"), lambda: self.p.add_line(self.ctx, i, {"qty": 1, "raw_name": " "}, None))
        self.refused(NotFound, msg("purchase.item_missing"), lambda: self.p.add_line(self.ctx, i, {"qty": 1, "item_id": "no-such-item"}, None))

    def test_a_line_that_is_not_on_this_invoice(self):
        """A screen left open on another invoice sends that one's line: nothing of either changes."""
        i, j = self.draft(self.line(), no="S-1"), self.draft(self.line(), no="S-2")
        mine, theirs = self.lines_of(i)[0]["id"], self.lines_of(j)[0]["id"]
        for name, call in (("change", lambda: self.p.update_line(self.ctx, i, theirs, {"qty": 9}, None)),
                           ("delete", lambda: self.p.delete_line(self.ctx, i, theirs, None)),
                           ("merge", lambda: self.p.merge_lines(self.ctx, i, mine, theirs, None)),
                           ("merge with itself", lambda: self.p.merge_lines(self.ctx, i, mine, mine, None)),
                           ("split", lambda: self.p.split_line(self.ctx, i, theirs, 1, OTHER, "B2", None)),
                           ("a new item from it", lambda: self.p.create_item_from_line(self.ctx, i, theirs, {"name_en": "Synthetic new"}, None))):
            with self.subTest(name):
                self.refused(NotFound, msg("purchase.line_missing"), call)

    def test_a_part_with_another_expiry(self):
        i = self.draft(self.line())
        lid = self.lines_of(i)[0]["id"]
        past = (local_today() - timedelta(days=1)).isoformat()
        self.refused(ValidationFailed, validation.MESSAGES["expired"], lambda: self.p.split_line(self.ctx, i, lid, 1, past, "B2", None), code="expired")

    def test_a_line_whose_total_does_not_add_up_is_put_right_first(self):
        """Its total says 50.00 more than its quantity and price: cutting it in two, or joining it, would hide that."""
        i = self.draft(self.line(tax_included=0), self.line(tax_included=0))
        a, b = (x["id"] for x in self.lines_of(i))
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoice_lines SET line_total=line_total+5000 WHERE id=?", (a,))
        self.refused(ValidationFailed, msg("purchase.split_fix_tax"), lambda: self.p.split_line(self.ctx, i, a, 1, OTHER, "B2", None), code="line_total_mismatch")
        self.refused(ValidationFailed, msg("purchase.merge_fix_tax"), lambda: self.p.merge_lines(self.ctx, i, a, b, None), code="line_total_mismatch")

    def test_a_problem_that_is_not_there_any_more_is_not_accepted(self):
        i = self.draft(self.line(), declared_total=99999)
        self.refused(ValidationFailed, msg("purchase.issue_gone"), code="issue_not_found",
                     call=lambda: self.p.acknowledge(self.ctx, i, "short_expiry", "سبب مكتوب", self.lines_of(i)[0]["id"], None))


class TestThePriceOfWhatIsOnTheShelf(RefusalCase):
    """An invoice at a new public price asks about the boxes already on the shelf; the answer is refused when it is not an answer."""

    def setUp(self):
        super().setUp()
        self.approved(no="S-1")
        self.new = self.draft(self.line(public_price=4400, batch_no="B2"), no="S-2")
        self.review = self.p.price_review(self.ctx, self.new)
        self.lot = self.review["changes"][0]["batches"][0]["id"]

    def approve(self, decisions, token=None, version="now"):
        v = self.p.get(self.ctx, self.new)["invoice"]["version"] if version == "now" else version
        return self.p.approve(self.ctx, self.new, v, price_decisions=decisions, price_token=token or self.review["token"], require_price_review=True)

    def test_an_answer_that_is_no_answer(self):
        for decisions, kind, words, code in (
                (None, Conflict, msg("purchase.stock_price_review"), "purchase_price_review"),
                ({}, Conflict, msg("purchase.stock_price_review"), "purchase_price_review"),
                ({self.box: {"mode": "some"}}, ValidationFailed, msg("purchase.stock_price_mode_missing"), None),
                ({self.box: "all"}, ValidationFailed, msg("purchase.stock_price_mode_missing"), None),
                ({self.box: {"mode": "per_batch", "batches": ["another-lot"]}}, ValidationFailed, msg("catalog.stock_price_batches"), None),
                ({self.box: {"mode": "per_batch", "batches": self.lot}}, ValidationFailed, msg("catalog.stock_price_batches"), None)):
            with self.subTest(decisions=decisions):
                self.refused(kind, words, lambda: self.approve(decisions), code=code)

    def test_an_answer_to_figures_that_changed(self):
        keep = {self.box: {"mode": "keep"}}
        self.refused(Conflict, msg("purchase.price_changed"), lambda: self.approve(keep, token="of-another-page"), code="purchase_price_review")
        self.refused(Conflict, msg("purchase.price_changed"), lambda: self.approve(keep, version=None), code="purchase_price_review")
        self.approve(keep)
        self.assertEqual(self.db.one("SELECT public_price FROM batches WHERE id=?", (self.lot,))["public_price"], 4000)

    def test_the_usual_answer_is_one_of_three(self):
        self.refused(ValidationFailed, msg("purchase.stock_price_mode_missing"), lambda: self.p.set_price_review_default(self.ctx, "ask"))
        self.assertEqual(self.p.price_review_default(self.ctx), "keep")


class TestAReturnToTheSupplier(RefusalCase):
    def setUp(self):
        super().setUp()
        self.i = self.approved(self.line(self.box), self.line(self.one, batch_no="C1"))
        self.got = {x["item_id"]: x for x in returns.from_invoice(self.db, self.ctx, self.sup, "S-1")["lines"]}

    def back(self, line, *, supplier=None, **more):
        return lambda: returns.create_from_invoice(self.db, self.ctx, supplier or self.sup, self.i,
                                                   [{"purchase_line_id": line, "paid_units": 1, "reason": "damaged", **more}])

    def test_from_its_invoice(self):
        cream = self.got[self.one]["id"]
        self.refused(NotFound, msg("purchase.supplier_missing"), self.back(cream, supplier="nobody"))
        self.refused(NotFound, msg("returns.line_not_in_invoice"), self.back("another-line"))
        for bad in (1.5, "1", True, -1):
            with self.subTest(units=bad):
                self.refused(ValidationFailed, msg("inventory.qty_invalid"), self.back(cream, paid_units=bad))
                self.refused(ValidationFailed, msg("inventory.qty_invalid"), self.back(cream, bonus_units=bad))
        for lines in ([], None, {"purchase_line_id": cream}, [{"purchase_line_id": cream}] * (returns.MAX_LINES + 1)):
            with self.subTest(lines=type(lines).__name__):
                self.refused(ValidationFailed, "أضف الأصناف المرتجعة",
                             lambda: returns.create_from_invoice(self.db, self.ctx, self.sup, self.i, lines))

    def test_from_its_invoice_when_the_shelf_does_not_hold_it(self):
        """The invoice still allows four; the shelf of this branch was written down to none behind it."""
        line = self.got[self.one]
        with self.db.transaction():
            self.db.execute("UPDATE stock_balances SET qty=0 WHERE item_id=?", (self.one,))
        self.refused(Conflict, msg("returns.insufficient_stock", name=line["name"]), self.back(line["id"]), code="insufficient_stock")

    def test_by_item_and_lot(self):
        good = {"item_id": self.one, "batch_id": self.got[self.one]["batch_id"], "qty_base": 1, "reason": "damaged"}
        self.refused(ValidationFailed, "بيانات الصنف المرتجع غير صحيحة", lambda: returns.create(self.db, self.ctx, self.sup, ["one"]))
        self.refused(ValidationFailed, msg("api.body_invalid"), lambda: returns.create(self.db, self.ctx, self.sup, [{**good, "zero_reason": 5}]))


class TestTheSuppliersAccount(RefusalCase):
    def test_a_payment(self):
        self.approved()
        self.refused(ValidationFailed, "اختر طريقة الدفع", lambda: suppliers.pay(self.db, self.ctx, self.sup, 1000, "gold"))
        self.refused(NotFound, "المورد غير موجود", lambda: suppliers.pay(self.db, self.ctx, "nobody", 1000, "cash"))

    def test_a_statement(self):
        day = local_today().isoformat()
        self.refused(NotFound, "المورد غير موجود", lambda: suppliers.statement(self.db, self.ctx, "nobody", day, day))
        self.refused(ValidationFailed, "النوع غير صحيح", lambda: suppliers.statements(self.db, self.ctx, day, day, "friend"))

    def test_a_note_of_shortages_is_words(self):
        self.refused(ValidationFailed, "الملاحظة لازم تكون نص", lambda: suppliers.save_shortage_note(self.db, self.ctx, self.box, 5, None))
