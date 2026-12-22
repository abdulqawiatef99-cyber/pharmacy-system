"""Two findings from the review of #775 (22/12/2026), both about money a reader must not see or a record that lies.

1. The preview answered `purchases.read` alone, so on an APPROVED invoice a reader without `costs.read` — the
   assistant — was handed the net, the before/after tax and the totals that `get()` deliberately hides from him.
   `get()` itself handed him `unit_tax_milli`, `vat_total` and `vat_undo` while the rest of the cost stayed hidden.
2. After the press the invoice's total was right (44778 → 51047) but the LINE's stored `line_total` stayed 44778:
   the column a supplier return and the content hash read, left saying something the invoice no longer says.
"""
from __future__ import annotations

import json

from app.catalog import service as cat
from app.core import people
from app.core.errors import Conflict, ValidationFailed
from app.purchasing import entry_settings
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

HELPER_PW = "Helper-Pass-2026"
BOX_NET = 22389            # 223.89 the box, in piasters
PAPER_TAX = 6269           # 62.69 the line's tax, from the item's own 14%
NET_TOTAL = 2 * BOX_NET    # 44778
LINE_TOTAL = NET_TOTAL + PAPER_TAX      # 51047


class Case(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد", supplier_type="distributor")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Test 30 tab", "public_price": 55000,
                                                       "vat_bp": 1400})
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})

    def approved_invoice(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        self.p.update_line(self.ctx, iid, self.p.get(self.ctx, iid)["lines"][0]["id"], {"tax_amount": PAPER_TAX},
                           self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        return iid

    def assistant(self):
        """The reader the finding is about: may read and edit purchases, may not see cost."""
        uid = people.add_user(self.db, self.ctx, username="helper", full_name="helper",
                              password=HELPER_PW, role_code="assistant")
        ctx = self.login("helper", HELPER_PW)
        self.assertTrue(ctx.can("purchases.read"))
        self.assertTrue(ctx.can("purchases.edit"))
        self.assertFalse(ctx.can("costs.read"), "the assistant role must not carry costs.read for this test to mean")
        return ctx


class TestThePreviewAndTheDetailHideTheSameMoney(Case):
    COST_LINE = ("discount_bp", "unit_net_price", "tax_amount", "unit_tax_milli", "line_total")
    COST_INVOICE = ("declared_total", "computed_total", "extra_discount", "extra_tax", "avg_discount_bp", "pay",
                    "pay_amount", "vat_total", "vat_undo")
    PLAN = ("net_total", "before", "after", "per_pack_milli")

    def test_the_preview_answers_no_figure_on_an_approved_invoice(self):
        iid = self.approved_invoice()
        actx = self.assistant()
        p = self.p.vat_preview(actx, iid)
        for key in ("total_before", "total_after", "delta"):
            self.assertNotIn(key, p, f"the preview handed a reader without costs.read the invoice's {key}")
        for line in p["lines"]:
            for key in self.PLAN:
                self.assertNotIn(key, line, f"the preview handed him {key} of line {line.get('line_no')}")

    def test_the_detail_hides_the_same_figures_it_hides_today(self):
        iid = self.approved_invoice()
        actx = self.assistant()
        d = self.p.get(actx, iid)
        for key in self.COST_INVOICE:
            self.assertNotIn(key, d["invoice"], f"get() handed him the invoice's {key}")
        for key in self.COST_LINE:
            self.assertNotIn(key, d["lines"][0], f"get() handed him the line's {key}")
        self.assertIn("public_total", d["invoice"], "what he saw before the button stays: the sum of the public prices")

    def test_the_accepted_tax_difference_is_told_without_its_figures(self):
        """Codex, #903: the message said «31.35 مش 14% من صافي السطر (62.69)», and from it the hidden net."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        version = lambda: self.p.get(self.ctx, iid)["invoice"]["version"]                                # noqa: E731
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET, "tax_included": 0,
                                            "tax_amount": 3135, "batch_no": "B1", "expiry_date": "12/2029"}, version())
        line = d["lines"][0]["id"]
        self.assertIn("62.69", next(i["message"] for i in d["issues"] if i["code"] == "line_tax_not_vat_rate"),
                      "whoever may see the cost is told the figures")
        self.p.acknowledge(self.ctx, iid, "line_tax_not_vat_rate", "ورقة المورد كده", line, version())
        self.p.approve(self.ctx, iid, version())
        d = self.p.get(self.assistant(), iid)
        told = [i for i in (*d["issues"], *d["invoice"].get("acknowledged_issues", ())) if "line_tax" in i["code"]]
        self.assertTrue(told, "the accepted difference is still told")
        text = json.dumps(told, ensure_ascii=False)
        for figure in ("31.35", "62.69", "14%", "6269", "3135"):
            self.assertNotIn(figure, text)

    def test_a_draft_still_shows_him_what_he_is_entering(self):
        """The boundary is the approved invoice, as it is today: the person typing a draft sees its prices."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        actx = self.assistant()
        d = self.p.get(actx, iid)
        self.assertEqual(d["lines"][0]["unit_net_price"], BOX_NET)
        p = self.p.vat_preview(actx, iid)
        self.assertEqual([x["after"] for x in p["lines"]], [PAPER_TAX])


class TestTheLineTotalAfterThePress(Case):
    def test_the_press_writes_the_lines_own_total_too(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        before = self.db.one("SELECT line_total FROM purchase_invoice_lines WHERE id=?", (line_id,))["line_total"]
        self.assertEqual(before, NET_TOTAL)
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT line_total, tax_amount FROM purchase_invoice_lines WHERE id=?", (line_id,))
        self.assertEqual(stored["tax_amount"], PAPER_TAX)
        self.assertEqual(stored["line_total"], LINE_TOTAL,
                         "the line's stored total must say what the invoice now says")
        self.assertEqual(d["invoice"]["computed_total"], LINE_TOTAL)

    def test_undo_puts_the_stored_total_back(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT line_total, tax_amount FROM purchase_invoice_lines WHERE id=?", (line_id,))
        self.assertIn(stored["tax_amount"], (0, None))
        self.assertEqual(stored["line_total"], NET_TOTAL, "undo must put the line's own total back too")


class TestUndoOfARecordWrittenBeforeThisPatch(Case):
    def test_an_old_undo_record_gives_the_line_its_total_back(self):
        """A press made by the version before this patch kept no line_total in its record. Undo used to write NULL
        over a line that had a total, leaving it with no total and its tax back (review of #775b, 22/12/2026)."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        old = json.loads(self.db.one("SELECT vat_undo FROM purchase_invoices WHERE id=?", (iid,))["vat_undo"])
        for entry in old["lines"]:
            entry.pop("line_total", None)
        with self.db.transaction():
            self.db.execute("UPDATE purchase_invoices SET vat_undo=? WHERE id=?",
                            (json.dumps(old, ensure_ascii=False), iid))
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT line_total, tax_amount FROM purchase_invoice_lines WHERE id=?", (line_id,))
        self.assertEqual(stored["tax_amount"] or 0, 0, "the tax is back")
        self.assertEqual(stored["line_total"], NET_TOTAL,
                         "an old record must not leave the line with no total at all")


class TestASecondPressKeepsTheRecord(Case):
    def test_a_second_press_does_not_rewrite_the_undo_record(self):
        """The record undo depends on holds what the lines had BEFORE any VAT. A second press used to rewrite it with
        the pressed figures, so undo said it restored while the tax stayed (review of #775b, 22/12/2026)."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        first = self.db.one("SELECT vat_undo, vat_total FROM purchase_invoices WHERE id=?", (iid,))
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        second = self.db.one("SELECT vat_undo, vat_total FROM purchase_invoices WHERE id=?", (iid,))
        self.assertEqual(second["vat_undo"], first["vat_undo"], "the second press rewrote the record undo needs")
        self.assertEqual(second["vat_total"], PAPER_TAX, "the invoice still says VAT was applied")
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT tax_amount, line_total FROM purchase_invoice_lines WHERE id=?", (line_id,))
        self.assertEqual(stored["tax_amount"] or 0, 0, "undo must really take the tax off")
        self.assertEqual(stored["line_total"], NET_TOTAL)


class TestUndoAfterTheNetIsCorrected(Case):
    def test_undo_keeps_the_corrected_net(self):
        """Press 51047, correct the net to 250.00 a box (line 50000 + 6269), undo: the line must go back to 50000,
        not to the total the record kept from before the correction (review of #775b, 22/12/2026)."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.update_line(self.ctx, iid, line_id, {"unit_net_price": 25000},
                           self.p.get(self.ctx, iid)["invoice"]["version"])
        d = self.p.get(self.ctx, iid)
        self.assertEqual(d["lines"][0]["line_total"], 50000 + PAPER_TAX, "the corrected line carries net plus tax")
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT tax_amount, line_total FROM purchase_invoice_lines WHERE id=?", (line_id,))
        self.assertEqual(stored["tax_amount"] or 0, 0)
        self.assertEqual(stored["line_total"], 50000, "undo must follow the corrected net, not the old total")
        d = self.p.get(self.ctx, iid)
        self.assertEqual([i["code"] for i in d["issues"]
                          if i["level"] == "error" and not i["acknowledged"]], [],
                         "and the line must not be left failing its own total check")


class TestThePressMovesATypedTotalByTheTaxOnly(Case):
    """Independent review and Codex on #903: the button worked the line's total out again, so what the paper said was lost."""

    def line(self, **typed):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "batch_no": "B1", "expiry_date": "12/2029", **typed},
                            self.version(iid))
        return iid, d["lines"][0]["id"]

    def version(self, iid):
        return self.p.get(self.ctx, iid)["invoice"]["version"]

    def stored(self, line_id):
        return dict(self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=?", (line_id,)))

    def blocking(self, iid):
        return [i["code"] for i in self.p.get(self.ctx, iid)["issues"] if i["level"] == "error" and not i["acknowledged"]]

    def test_a_quantity_typed_wrong_is_still_refused_after_the_press(self):
        """The paper: 2 boxes, 1,020.94. Typed: 20 boxes. The button made it 10,209.38 and the refusal went away."""
        iid, line_id = self.line(qty=20, unit_net_price=44778, tax_amount=12538, line_total=102094)
        self.assertIn("line_total_mismatch", self.blocking(iid))
        self.p.apply_vat(self.ctx, iid, self.version(iid))
        self.assertEqual(self.stored(line_id)["tax_amount"], 125378)
        self.assertIn("line_total_mismatch", self.blocking(iid))
        with self.assertRaises(Conflict):
            self.p.approve(self.ctx, iid, self.version(iid))
        self.p.undo_vat(self.ctx, iid, self.version(iid))
        after = self.stored(line_id)
        self.assertEqual((after["tax_amount"], after["line_total"]), (12538, 102094))
        self.assertIn("line_total_mismatch", self.blocking(iid))

    def test_a_total_printed_before_tax_is_read_the_same_way(self):
        """The paper prints 895.56 before tax and the person typed one box's tax."""
        iid, line_id = self.line(qty=2, unit_net_price=44778, tax_amount=6269, line_total=89556)
        self.assertEqual(self.p.get(self.ctx, iid)["invoice"]["computed_total"], 89556 + 6269)
        self.p.apply_vat(self.ctx, iid, self.version(iid))
        self.assertEqual(self.p.get(self.ctx, iid)["invoice"]["computed_total"], 89556 + 12538)
        self.assertNotIn("line_total_mismatch", self.blocking(iid))
        self.p.undo_vat(self.ctx, iid, self.version(iid))
        after = self.stored(line_id)
        self.assertEqual((after["tax_amount"], after["line_total"]), (6269, 89556), "the paper's own figure comes back")
        self.assertEqual(self.p.get(self.ctx, iid)["invoice"]["computed_total"], 89556 + 6269)

    def test_a_total_typed_below_its_own_tax_never_goes_negative(self):
        iid, line_id = self.line(qty=4, unit_net_price=84999, tax_included=0)
        self.p.apply_vat(self.ctx, iid, self.version(iid))
        self.p.update_line(self.ctx, iid, line_id, {"line_total": 10000}, self.version(iid))
        self.p.undo_vat(self.ctx, iid, self.version(iid))
        self.assertEqual(self.stored(line_id)["line_total"], 10000)
        self.assertIn("line_total_mismatch", self.blocking(iid))

    def test_undo_leaves_an_empty_tax_empty(self):
        iid, line_id = self.line(qty=2, unit_net_price=BOX_NET, tax_included=0)
        self.p.apply_vat(self.ctx, iid, self.version(iid))
        self.p.undo_vat(self.ctx, iid, self.version(iid))
        self.assertIsNone(self.stored(line_id)["tax_amount"])

    def test_a_net_typed_after_the_press_stays_typed_through_undo(self):
        """550 at 50% is 275; the person corrects the net to 250. Undo called it a worked-out value again."""
        iid, line_id = self.line(qty=2, public_price=55000, discount_bp=5000)
        self.p.apply_vat(self.ctx, iid, self.version(iid))
        self.p.update_line(self.ctx, iid, line_id, {"unit_net_price": 25000}, self.version(iid))
        self.p.undo_vat(self.ctx, iid, self.version(iid))
        after = self.stored(line_id)
        self.assertEqual((after["unit_net_price"], after["line_total"], after["tax_amount"]), (25000, 50000, None))
        self.assertEqual(json.loads(after["field_sources"])["unit_net_price"], "user")
        self.assertEqual(self.blocking(iid), [])

    def test_two_lines_with_two_taxes_share_the_merged_tax(self):
        """One box at 31.35 and one with none: three boxes at that rate owe 47.03, not 94.05."""
        for first, second in ((3135, None), (None, 3135), (3135, 1001)):
            iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
            for tax in (first, second):
                d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 1, "unit_net_price": BOX_NET, "batch_no": "B1",
                                                    "tax_included": 0, "expiry_date": "12/2029",
                                                    **({"tax_amount": tax} if tax else {})}, self.version(iid))
            keep, gone = [x["id"] for x in d["lines"]]
            self.p.merge_lines(self.ctx, iid, keep, gone, self.version(iid))
            total = (first or 0) + (second or 0)
            self.assertEqual((self.stored(keep)["tax_amount"], self.stored(keep)["unit_tax_milli"]), (total, total * 10 // 2))
            self.p.update_line(self.ctx, iid, keep, {"qty": 3}, self.version(iid))
            self.assertEqual(self.stored(keep)["tax_amount"], (total * 3 + 1) // 2, (first, second))


class TestTheRecordCoversEveryPress(Case):
    """The record is merged across presses: a press that covers part of the invoice must not destroy what an earlier
    press recorded for the lines it does not touch (review of #775b, 22/12/2026)."""

    def two_lines(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                            "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        first = d["lines"][0]["id"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 1, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B2", "expiry_date": "12/2029"},
                        self.p.get(self.ctx, iid)["invoice"]["version"])
        return iid, first

    def clean(self, iid):
        rows = self.db.all("SELECT id, qty, tax_amount, unit_tax_milli, line_total"
                           " FROM purchase_invoice_lines WHERE invoice_id=? ORDER BY line_no", (iid,))
        for r in rows:
            self.assertIn(r["tax_amount"], (0, None), f"line {r['id']} still carries tax after undo")
            self.assertIsNone(r["unit_tax_milli"], f"line {r['id']} still carries a per-box figure after undo")
            self.assertEqual(r["line_total"], r["qty"] * BOX_NET, f"line {r['id']} did not get its total back")
        inv = self.db.one("SELECT vat_total, vat_applied_at, vat_undo FROM purchase_invoices WHERE id=?", (iid,))
        self.assertIsNone(inv["vat_total"], "the invoice still says VAT was applied")
        self.assertIsNone(inv["vat_applied_at"])
        self.assertIsNone(inv["vat_undo"])

    def test_press_one_line_then_press_all_then_undo(self):
        iid, first = self.two_lines()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"], line_id=first)
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.clean(iid)

    def test_press_then_hand_edit_the_tax_then_press_again_then_undo(self):
        """Undo goes back to the state before the LAST press: a tax typed by hand comes back to the person, not zero
        (manager and models, 22/12/2026). Press 6269, type 5000 by hand, press again, undo -> 5000 / 25000 / 49778."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                            "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = d["lines"][0]["id"]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.update_line(self.ctx, iid, line_id, {"tax_amount": 5000},
                           self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        stored = self.db.one("SELECT tax_amount, unit_tax_milli, line_total FROM purchase_invoice_lines"
                             " WHERE id=?", (line_id,))
        self.assertEqual(stored["tax_amount"], 5000, "undo must give back the tax the person typed")
        self.assertEqual(stored["unit_tax_milli"], 25000)
        self.assertEqual(stored["line_total"], NET_TOTAL + 5000)
        inv = self.db.one("SELECT vat_total, vat_applied_at, vat_undo FROM purchase_invoices WHERE id=?", (iid,))
        self.assertIsNone(inv["vat_undo"], "the record is cleared after undo")
        self.assertIsNone(inv["vat_total"])
        self.assertIsNone(inv["vat_applied_at"])

    def test_press_then_add_a_line_then_press_again_then_undo(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 1, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B2", "expiry_date": "12/2029"},
                        self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.clean(iid)


class TestALineThatLeavesTheInvoice(Case):
    """A line deleted or merged after the press must leave the VAT record and the total with it, and undo must not
    fall over a line that no longer exists (review of #775b, 22/12/2026)."""

    def two_lines(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                            "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        first = d["lines"][0]["id"]
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 1, "unit_net_price": BOX_NET,
                                            "tax_included": 0, "batch_no": "B2", "expiry_date": "12/2029"},
                            self.p.get(self.ctx, iid)["invoice"]["version"])
        second = [l["id"] for l in d["lines"] if l["id"] != first][0]
        return iid, first, second

    def test_press_then_delete_a_line_then_undo(self):
        iid, first, second = self.two_lines()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.delete_line(self.ctx, iid, second, self.p.get(self.ctx, iid)["invoice"]["version"])
        inv = self.db.one("SELECT vat_total FROM purchase_invoices WHERE id=?", (iid,))
        line = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=?", (first,))
        self.assertEqual(inv["vat_total"], line["tax_amount"],
                         "the invoice carries a VAT total for a line that is gone")
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # must not raise
        line = self.db.one("SELECT tax_amount, line_total FROM purchase_invoice_lines WHERE id=?", (first,))
        self.assertEqual(line["tax_amount"] or 0, 0)
        self.assertEqual(line["line_total"], NET_TOTAL)
        inv = self.db.one("SELECT vat_total, vat_applied_at, vat_undo FROM purchase_invoices WHERE id=?", (iid,))
        self.assertIsNone(inv["vat_total"])
        self.assertIsNone(inv["vat_applied_at"])
        self.assertIsNone(inv["vat_undo"])

    def test_press_then_merge_two_lines_then_undo(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        for _ in ("B1", "B1"):
            d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                                "tax_included": 0, "batch_no": "B1",
                                                "expiry_date": "12/2029"},
                                self.p.get(self.ctx, iid)["invoice"]["version"])
        keep, gone = [l["id"] for l in d["lines"]][:2]
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.merge_lines(self.ctx, iid, keep, gone, self.p.get(self.ctx, iid)["invoice"]["version"])
        inv = self.db.one("SELECT vat_total FROM purchase_invoices WHERE id=?", (iid,))
        line = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=?", (keep,))
        self.assertEqual(inv["vat_total"], line["tax_amount"], "the total still counts the merged-away line")
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # must not raise
        line = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=?", (keep,))
        self.assertEqual(line["tax_amount"] or 0, 0)

    def lines(self, iid):
        return [dict(r) for r in self.db.all("SELECT id, qty, tax_amount, unit_tax_milli, line_total, expiry_date"
                                             " FROM purchase_invoice_lines WHERE invoice_id=? ORDER BY line_no", (iid,))]

    def version(self, iid):
        return self.p.get(self.ctx, iid)["invoice"]["version"]

    def total(self, iid):
        return self.p.get(self.ctx, iid)["invoice"]["computed_total"]

    def test_press_then_split_a_line_then_undo_gives_the_invoice_its_total_back(self):
        """Codex, #903: undo put the original part back only, and the new part kept the written tax."""
        for typed in (None, 1000, 1001):                      # no tax, an even one, and one that does not halve
            iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
            d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET, "tax_included": 0,
                                                "batch_no": "B1", "expiry_date": "12/2029",
                                                **({"tax_amount": typed} if typed else {})}, self.version(iid))
            before = self.total(iid)
            self.p.apply_vat(self.ctx, iid, self.version(iid))
            self.p.split_line(self.ctx, iid, d["lines"][0]["id"], 1, "11/2029", None, self.version(iid))
            inv = self.db.one("SELECT vat_total FROM purchase_invoices WHERE id=?", (iid,))
            self.assertEqual((inv["vat_total"], sum(x["tax_amount"] for x in self.lines(iid))), (PAPER_TAX, PAPER_TAX))
            self.p.undo_vat(self.ctx, iid, self.version(iid))
            after = self.lines(iid)
            self.assertEqual(sum(x["tax_amount"] or 0 for x in after), typed or 0, after)
            self.assertEqual(self.total(iid), before, after)
            self.assertEqual(sorted(x["expiry_date"][:7] for x in after), ["2029-11", "2029-12"], "the split itself stays")

    def test_press_then_merge_lines_that_had_a_tax_then_undo(self):
        """Codex, #903: two lines of 31.35 came back as one line of 31.35."""
        for covered in ("both", "kept", "gone"):
            iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
            for _ in range(2):
                d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                                    "tax_included": 0, "tax_amount": 3135, "batch_no": "B1",
                                                    "expiry_date": "12/2029"}, self.version(iid))
            keep, gone = [x["id"] for x in d["lines"]][:2]
            self.p.apply_vat(self.ctx, iid, self.version(iid), line_id={"both": None, "kept": keep, "gone": gone}[covered])
            self.p.merge_lines(self.ctx, iid, keep, gone, self.version(iid))
            inv = self.db.one("SELECT vat_total FROM purchase_invoices WHERE id=?", (iid,))
            self.assertEqual(inv["vat_total"], self.lines(iid)[0]["tax_amount"], covered)
            self.p.undo_vat(self.ctx, iid, self.version(iid))
            after = self.lines(iid)
            self.assertEqual([(x["qty"], x["tax_amount"]) for x in after], [(4, 6270)], covered)
            self.assertEqual(self.total(iid), 4 * BOX_NET + 6270, covered)

    def test_approval_is_refused_while_the_stored_total_disagrees(self):
        iid, first, second = self.two_lines()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        with self.db.transaction():          # the state the review measured: a total left over a deleted line
            self.db.execute("DELETE FROM purchase_invoice_lines WHERE id=?", (second,))
        with self.assertRaises(Exception) as caught:
            self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(getattr(caught.exception, "code", None), "vat_total_mismatch")

    def test_pressing_again_after_a_deleted_line_repairs_the_total_and_approval_goes_through(self):
        iid, first, second = self.two_lines()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        with self.db.transaction():
            self.db.execute("DELETE FROM purchase_invoice_lines WHERE id=?", (second,))
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # repairs, not refuses
        inv = self.db.one("SELECT vat_total, vat_undo FROM purchase_invoices WHERE id=?", (iid,))
        line = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=?", (first,))
        self.assertEqual(inv["vat_total"], line["tax_amount"])
        self.assertNotIn(second, inv["vat_undo"], "the record still holds a line that is gone")
        self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])

    def test_a_line_the_press_never_covered_does_not_block_approval(self):
        iid, first, second = self.two_lines()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"], line_id=first)
        inv = self.db.one("SELECT vat_total FROM purchase_invoices WHERE id=?", (iid,))
        line = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=?", (first,))
        self.assertEqual(inv["vat_total"], line["tax_amount"])
        self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # the other line owes no VAT


INCLUSIVE_TOTAL = 44802      # the supplier's own printed line total, 448.02 for two boxes, tax inside it
INSIDE_NET = 39300           # 196.50 a box: the net the inclusive figure implies (44802 - 5502)
INSIDE_TAX = 5502            # the 55.02 of VAT that figure already holds
WRONG_TAX = 6269             # the figure the old press wrote; it must never appear again


class TestAQuantityChangedAndChangedBack(Case):
    """Codex on 903: 100 boxes at 12.34 hold 172.76 of tax, 1.728 a box once rounded. 101 boxes and 100 again must owe
    172.76, not 172.80: the tax is worked out from the figure that was given, never from its rounded share."""

    def invoice(self, **line):
        self.iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        d = self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "batch_no": "B1", "expiry_date": "12/2029",
                                                 "tax_included": 0, **line}, self.version())
        self.line = d["lines"][0]["id"]

    def version(self):
        return self.p.get(self.ctx, self.iid)["invoice"]["version"]

    def edit(self, **changes):
        self.p.update_line(self.ctx, self.iid, self.line, changes, self.version())
        return self.now()

    def now(self):
        d = self.p.get(self.ctx, self.iid)
        l = next(x for x in d["lines"] if x["id"] == self.line)
        return l["tax_amount"], l["unit_tax_milli"], d["invoice"]["computed_total"]

    def test_after_the_button(self):
        self.invoice(qty=100, unit_net_price=1234)
        self.p.apply_vat(self.ctx, self.iid, self.version())
        pressed = self.now()
        self.assertEqual(pressed, (17276, 1728, 123400 + 17276))
        self.assertEqual(self.edit(qty=101)[0], 17449)              # 14% of 1246.34, not 101 x 1.728 = 174.53
        self.assertEqual(self.edit(qty=1)[0], 173)
        self.assertEqual(self.edit(qty=100), pressed)
        self.p.undo_vat(self.ctx, self.iid, self.version())
        self.assertEqual(self.now(), (None, None, 123400))

    def test_after_the_button_on_a_net_worked_out_from_the_discount(self):
        self.invoice(qty=100, public_price=1543, discount_bp=2000)          # 12.344 a box, 12.34 net
        self.p.apply_vat(self.ctx, self.iid, self.version())
        pressed = self.now()
        self.assertEqual(self.edit(qty=7)[0], 1209)                          # 14% of 86.38
        self.assertEqual(self.edit(qty=100), pressed)

    def test_an_item_whose_rate_was_taken_away_keeps_the_box_figure(self):
        self.invoice(qty=100, unit_net_price=1234)
        self.p.apply_vat(self.ctx, self.iid, self.version())
        with self.db.transaction():
            self.db.execute("UPDATE items SET vat_bp=0 WHERE id=?", (self.item,))
        self.assertEqual(self.edit(qty=10)[:2], (1728, 1728))

    def test_after_the_lines_tax_was_typed(self):
        self.invoice(qty=100, unit_net_price=1234, tax_amount=17276)
        self.edit(tax_amount=17276)
        typed = self.now()
        self.assertEqual(self.edit(qty=1)[0], 173)
        self.assertEqual(self.edit(qty=3)[0], 518)                           # three hundredths of 172.76
        self.assertEqual(self.edit(qty=100), typed)
        self.assertEqual(self.edit(tax_amount=10000)[0], 10000)              # another tax typed starts again
        self.assertEqual(self.edit(qty=50)[0], 5000)

    def test_after_the_boxs_tax_was_typed(self):
        self.invoice(qty=2, unit_net_price=BOX_NET)
        typed = self.edit(unit_tax_milli=31345)
        self.assertEqual(typed[0], PAPER_TAX)
        self.assertEqual(self.edit(qty=7)[0], 21942)                          # 7 x 31.345 = 219.415
        self.assertEqual(self.edit(qty=2), typed)

    def test_an_emptied_quantity_does_not_lose_the_tax(self):
        self.invoice(qty=100, unit_net_price=1234)
        for given in ({"tax_amount": 17276}, {"unit_tax_milli": 1728}, None):
            with self.subTest(given):
                self.p.apply_vat(self.ctx, self.iid, self.version()) if given is None else self.edit(**given)
                was = self.now()
                self.edit(qty=None)
                self.assertEqual(self.edit(qty=100), was)

    def test_the_kept_figure_is_hidden_with_the_rest_of_the_cost(self):
        """It is a tax and a quantity: at 14% it says the price the invoice hides from a reader without costs.read."""
        self.invoice(qty=3, unit_net_price=BOX_NET)
        self.edit(tax_amount=9403)
        self.edit(qty=2)
        self.edit(tax_amount=PAPER_TAX - 1)
        self.edit(qty=3)
        self.edit(qty=2)
        self.assertIn("tax_given", self.p.get(self.ctx, self.iid)["lines"][0]["field_sources"])
        self.p.approve(self.ctx, self.iid, self.version())
        self.assertNotIn("tax_given", json.dumps(self.p.get(self.assistant(), self.iid)))

    def test_two_lines_made_one_after_the_press_go_back_to_their_own_tax(self):
        self.invoice(qty=2, unit_net_price=BOX_NET)
        self.edit(tax_amount=PAPER_TAX)
        self.edit(qty=3)
        self.edit(qty=2)                                                        # the kept figure is 62.69 for 2
        d = self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "batch_no": "B1", "expiry_date": "12/2029", "qty": 2,
                                                 "tax_included": 0, "unit_net_price": BOX_NET, "tax_amount": 1000}, self.version())
        other = next(x["id"] for x in d["lines"] if x["id"] != self.line)
        self.p.apply_vat(self.ctx, self.iid, self.version())
        self.p.merge_lines(self.ctx, self.iid, self.line, other, self.version())
        self.p.undo_vat(self.ctx, self.iid, self.version())
        self.assertEqual(self.now()[0], PAPER_TAX + 1000)
        self.assertEqual(self.edit(qty=5)[0], 9086)                             # (62.69 + 10.00) / 4 x 5, not 62.69 / 2 x 5

    def test_undo_then_the_quantity_put_back(self):
        self.invoice(qty=2, unit_net_price=BOX_NET)
        typed = self.edit(tax_amount=PAPER_TAX)
        self.p.apply_vat(self.ctx, self.iid, self.version())
        self.edit(qty=4)
        self.p.undo_vat(self.ctx, self.iid, self.version())
        self.assertEqual(self.now()[0], 2 * PAPER_TAX)
        self.assertEqual(self.edit(qty=2), typed)

    def test_two_lines_made_one(self):
        self.invoice(qty=60, unit_net_price=1234)
        self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "batch_no": "B1", "expiry_date": "12/2029", "qty": 40,
                                             "tax_included": 0, "unit_net_price": 1234}, self.version())
        self.p.apply_vat(self.ctx, self.iid, self.version())
        other = next(x["id"] for x in self.p.get(self.ctx, self.iid)["lines"] if x["id"] != self.line)
        self.p.merge_lines(self.ctx, self.iid, self.line, other, self.version())
        self.assertEqual(self.now()[0], 10366 + 6910)
        self.assertEqual(self.edit(qty=101)[0], 17449)                        # still the rate's, on the new quantity
        self.assertEqual(self.edit(qty=100)[0], 17276)


class TestTheButtonNeverHidesARefusalOrBreaksARightTotal(Case):
    """Independent review of 903, 22/12/2026: on a line with no word on its tax (every imported line, and a line typed
    with the tax box empty) the button could make a wrong total look right, and turn the paper's own total wrong."""

    def typed(self, total, *, qty, net, version=None, **line):
        self.iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "qty": qty, "unit_net_price": net, "batch_no": "B1",
                                             "expiry_date": "12/2029", **line}, self.version())
        self.line = self.p.get(self.ctx, self.iid)["lines"][0]["id"]
        if total is not None:
            self.edit(line_total=total)

    def version(self):
        return self.p.get(self.ctx, self.iid)["invoice"]["version"]

    def edit(self, line=None, **changes):
        self.p.update_line(self.ctx, self.iid, line or self.line, changes, self.version())

    def now(self):
        """(total, tax, due, whether the total is refused)"""
        d = self.p.get(self.ctx, self.iid)
        l = next(x for x in d["lines"] if x["id"] == self.line)
        refused = any(i["code"] == "line_total_mismatch" for i in d["issues"] if i["level"] == "error")
        return l["line_total"], l["tax_amount"], d["invoice"]["computed_total"], refused

    def press(self):
        self.p.apply_vat(self.ctx, self.iid, self.version())

    def undo(self):
        self.p.undo_vat(self.ctx, self.iid, self.version())

    def test_seven_typed_for_a_paper_of_six_stays_refused(self):
        """600.00 for six, seven typed: 600 + 98 sits beside 700 and was read as printed before tax, 796.00 owed."""
        for qty, total in ((7, 60000), (14, 120000), (50, 430000)):
            with self.subTest(qty):
                self.typed(total, qty=qty, net=10000)
                before = self.now()
                self.assertTrue(before[3])
                self.press()
                self.assertEqual(self.now(), (total, qty * 1400, total, True))
                with self.assertRaises(Conflict):
                    self.p.approve(self.ctx, self.iid, self.version())
                self.undo()
                self.assertEqual(self.now(), before)

    def test_the_papers_own_total_is_right_once_its_tax_is_written(self):
        """The invoice the button was made for: 510.47 printed, the tax box empty or holding one box's tax."""
        for line in ({}, {"tax_included": 0}, {"tax_amount": 3135, "tax_included": 0}, {"tax_amount": 3135}):
            with self.subTest(line):
                self.typed(LINE_TOTAL, qty=2, net=BOX_NET, **line)
                before = self.now()
                self.assertTrue(before[3])
                self.press()
                self.assertEqual(self.now(), (LINE_TOTAL, PAPER_TAX, LINE_TOTAL, False))
                self.undo()
                self.assertEqual(self.now(), before)
                self.press()
                self.p.approve(self.ctx, self.iid, self.version())
                owed = self.db.one("SELECT sum(amount) a FROM supplier_ledger WHERE ref_id=?", (self.iid,))["a"]
                self.assertEqual(owed, LINE_TOTAL)

    def test_undo_gives_back_a_typed_total_whatever_was_edited_since(self):
        for change in ({"qty": 4}, {"tax_included": 1}):
            with self.subTest(change):
                self.typed(NET_TOTAL, qty=2, net=BOX_NET, tax_included=0)
                self.press()
                self.assertEqual(self.now()[0], LINE_TOTAL)
                self.edit(**change)
                self.undo()
                self.assertEqual(self.now()[:2], (NET_TOTAL, None))
        # a tax typed since is his, not the button's: the total he typed is back at once, and there is nothing to undo
        for change, tax in (({"tax_amount": 6270}, 6270), ({"tax_amount": None}, None), ({"unit_tax_milli": None}, None)):
            with self.subTest(change):
                self.typed(NET_TOTAL, qty=2, net=BOX_NET, tax_included=0)
                self.press()
                self.edit(**change)
                self.assertEqual(self.now()[:2], (NET_TOTAL, tax))
                self.assertIsNone(self.p.get(self.ctx, self.iid)["invoice"]["vat_applied_at"])

    def test_an_inclusive_line_rounded_a_piaster_up_still_adds_up(self):
        """The supplier wrote 62.70 inside 510.48; the button's 62.69 made a right line wrong."""
        self.typed(51048, qty=2, net=BOX_NET, tax_included=1, tax_amount=6270)
        before = self.now()
        self.assertFalse(before[3])
        self.press()
        self.assertEqual(self.now(), before)

    def test_a_total_typed_after_the_press_is_his_own(self):
        self.typed(NET_TOTAL, qty=2, net=BOX_NET, tax_included=0)
        self.press()
        self.edit(line_total=60000)                      # another paper: undo takes the tax it carries off it
        self.undo()
        self.assertEqual(self.now()[:2], (60000 - PAPER_TAX, None))

    def test_a_quantity_changed_after_the_press_takes_the_old_tax_with_it(self):
        self.typed(None, qty=1, net=BOX_NET, tax_included=0, tax_amount=3000)
        self.press()
        self.edit(qty=5)
        self.assertEqual(self.now()[1], 15672)            # 14% of 1,119.45
        self.undo()
        self.assertEqual(self.now()[:2], (5 * BOX_NET + 15000, 15000))
        self.assertEqual(self.p.get(self.ctx, self.iid)["lines"][0]["unit_tax_milli"], 30000)

    def test_press_merge_press_undo_takes_the_tax_off(self):
        """31.34 and 31.34 make 62.68 where the button says 62.69: the second press is no figure to go back to."""
        self.typed(None, qty=1, net=BOX_NET, tax_included=0)
        self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "qty": 1, "unit_net_price": BOX_NET, "batch_no": "B1",
                                             "expiry_date": "12/2029", "tax_included": 0}, self.version())
        self.press()
        other = next(x["id"] for x in self.p.get(self.ctx, self.iid)["lines"] if x["id"] != self.line)
        self.p.merge_lines(self.ctx, self.iid, self.line, other, self.version())
        self.press()
        self.assertEqual(self.now()[1], PAPER_TAX)
        self.undo()
        self.assertEqual(self.now()[:3], (NET_TOTAL, None, NET_TOTAL))

    def test_a_total_printed_before_tax_survives_a_press_a_merge_and_undo(self):
        """Two lines with their tax typed, one total printed with it and one before it."""
        self.typed(30640, qty=1, net=27505, tax_amount=3135)
        self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "qty": 1, "unit_net_price": 27505, "batch_no": "B1",
                                             "expiry_date": "12/2029", "tax_amount": 3851, "line_total": 27505}, self.version())
        due = self.now()[2]
        self.assertEqual(due, 30640 + 27505 + 3851)
        self.press()
        other = next(x["id"] for x in self.p.get(self.ctx, self.iid)["lines"] if x["id"] != self.line)
        self.p.merge_lines(self.ctx, self.iid, self.line, other, self.version())
        self.undo()
        self.assertEqual(self.now()[2], due)


class TestAnImpossibleTaxIsRefusedInBothBoxes(Case):
    """Codex on 903: the tax of one box is the line's tax in another unit, so what refuses the one refuses the other.
    A line of 2 boxes whose printed total of 200.00 already holds its tax cannot hold a tax of 300.00."""

    def setUp(self):
        super().setUp()
        self.iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        self.p.add_line(self.ctx, self.iid, {"item_id": self.item, "qty": 2, "line_total": 20000, "tax_included": 1,
                                             "batch_no": "B1", "expiry_date": "12/2029"}, self.version())
        self.line = self.p.get(self.ctx, self.iid)["lines"][0]["id"]

    def version(self):
        return self.p.get(self.ctx, self.iid)["invoice"]["version"]

    def test_the_line_tax_and_the_box_tax_are_refused_alike(self):
        for change in ({"tax_amount": 30000}, {"unit_tax_milli": 150000}):
            with self.subTest(change), self.assertRaises(ValidationFailed) as e:
                self.p.update_line(self.ctx, self.iid, self.line, change, self.version())
            self.assertEqual(e.exception.code, "tax_above_total")
        l = self.p.get(self.ctx, self.iid)["lines"][0]
        self.assertEqual((l["tax_amount"], l["unit_tax_milli"]), (None, None), "a refused tax was saved")

    def test_a_possible_box_tax_is_saved_and_an_emptied_one_too(self):
        self.p.update_line(self.ctx, self.iid, self.line, {"unit_tax_milli": 12280}, self.version())
        self.assertEqual(self.p.get(self.ctx, self.iid)["lines"][0]["tax_amount"], 2456)
        self.p.update_line(self.ctx, self.iid, self.line, {"unit_tax_milli": None}, self.version())
        self.assertIsNone(self.p.get(self.ctx, self.iid)["lines"][0]["tax_amount"])


class TestAnInclusivePriceKeepsItsOwnTax(Case):
    """Manager and models, 22/12/2026: on a line whose price includes the tax, the tax is the one inside that figure, the line
    itself does not change, and the invoice total stays the supplier's own sum to the piaster."""

    def inclusive_invoice(self):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": 19650,
                                            "tax_included": 1, "line_total": INCLUSIVE_TOTAL,
                                            "batch_no": "B1", "expiry_date": "12/2029"}, v)
        return iid, d["lines"][0]["id"]

    def test_the_press_takes_the_tax_inside_the_inclusive_price(self):
        from app.purchasing import validation
        self.assertEqual(INSIDE_NET + INSIDE_TAX, INCLUSIVE_TOTAL, "the three figures must be consistent")
        self.assertEqual(validation.tax_inside(INCLUSIVE_TOTAL, 1400), INSIDE_TAX)
        self.assertNotEqual(INSIDE_TAX, WRONG_TAX)

        iid, line_id = self.inclusive_invoice()
        d = self.p.get(self.ctx, iid)
        self.assertEqual(d["lines"][0]["line_total"], INCLUSIVE_TOTAL, "the sheet's own total, before the press")
        self.assertEqual(d["lines"][0]["unit_net_price"] * 2, INSIDE_NET)
        self.assertEqual(self.p.vat_preview(self.ctx, iid)["lines"][0]["after"], INSIDE_TAX)

        d = self.p.apply_vat(self.ctx, iid, d["invoice"]["version"])
        line = d["lines"][0]
        self.assertEqual(line["tax_amount"], INSIDE_TAX)
        self.assertEqual(line["line_total"], INCLUSIVE_TOTAL, "the line itself must not change")
        self.assertEqual(line["unit_net_price"] * line["qty"], INSIDE_NET)
        self.assertNotEqual(line["tax_amount"], WRONG_TAX, "6269 is the figure this decision removes")
        inv = self.db.one("SELECT vat_total, computed_total FROM purchase_invoices WHERE id=?", (iid,))
        self.assertEqual(inv["vat_total"], INSIDE_TAX)
        self.assertEqual(inv["computed_total"], INCLUSIVE_TOTAL,
                         "the invoice total must stay the supplier's own sum to the piaster")

        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # second press
        self.assertEqual(d["lines"][0]["tax_amount"], INSIDE_TAX)
        self.assertEqual(d["lines"][0]["line_total"], INCLUSIVE_TOTAL)

        self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # both checks agree
        row = self.db.one("SELECT tax_amount, unit_tax_milli, line_total FROM purchase_invoice_lines WHERE id=?",
                          (line_id,))
        self.assertEqual((row["tax_amount"], row["line_total"]), (INSIDE_TAX, INCLUSIVE_TOTAL))
        self.assertEqual(row["unit_tax_milli"] * 2 // 10, INSIDE_TAX, "the per-box figure adds up to the line's tax")

    def test_the_relaxation_is_for_inclusive_lines_only(self):
        """A line that carries its tax OUTSIDE its total must still show that tax in the total (review, 22/12/2026)."""
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        self.p.add_line(self.ctx, iid, {"item_id": self.item, "qty": 2, "unit_net_price": BOX_NET,
                                        "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        line_id = self.p.get(self.ctx, iid)["lines"][0]["id"]
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        with self.db.transaction():      # the leak the review measured: tax on the line, total without it
            self.db.execute("UPDATE purchase_invoice_lines SET tax_amount=?, line_total=? WHERE id=?",
                            (PAPER_TAX, NET_TOTAL, line_id))
        with self.assertRaises(Exception) as caught:
            self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        issues = (getattr(caught.exception, "details", None) or {}).get("issues") or []
        codes = {i.get("code") for i in issues}
        self.assertIn("line_total_mismatch", codes,
                      "a non-inclusive line whose total omits its own tax must still be refused")

    def test_the_approval_relaxation_is_behind_the_toggle(self):
        """The manager's decision ships locked: with the VAT button off, approval behaves exactly as before."""
        iid, line_id = self.inclusive_invoice()
        with self.db.transaction():      # the supplier's own figures, written without the press
            self.db.execute("UPDATE purchase_invoice_lines SET tax_amount=?, unit_tax_milli=? WHERE id=?",
                            (INSIDE_TAX, 27510, line_id))
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": False})
        with self.assertRaises(Exception) as caught:
            self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        issues = (getattr(caught.exception, "details", None) or {}).get("issues") or []
        self.assertIn("line_total_mismatch", {i.get("code") for i in issues},
                      "with the toggle off the inclusive total carrying its tax must be refused, as before")
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])   # and accepted with it on

    def test_undo_puts_the_inclusive_line_back_without_moving_its_total(self):
        iid, line_id = self.inclusive_invoice()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        row = self.db.one("SELECT tax_amount, unit_tax_milli, line_total FROM purchase_invoice_lines WHERE id=?",
                          (line_id,))
        self.assertIn(row["tax_amount"], (None, 0))
        self.assertIsNone(row["unit_tax_milli"])
        self.assertEqual(row["line_total"], INCLUSIVE_TOTAL, "undo must not move the supplier's own total")
        inv = self.db.one("SELECT vat_total, vat_applied_at, vat_undo, computed_total FROM purchase_invoices"
                          " WHERE id=?", (iid,))
        self.assertIsNone(inv["vat_total"])
        self.assertIsNone(inv["vat_applied_at"])
        self.assertIsNone(inv["vat_undo"])
        self.assertEqual(inv["computed_total"], INCLUSIVE_TOTAL)
