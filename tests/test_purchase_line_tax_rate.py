"""A purchase line's VAT is the tax of the WHOLE line, while its net price is one pack's.

A distributor's invoice of 09/12/2026: the paper has one line, a pack of two boxes,
qty 1 at 447.77 net and 62.69 tax = 510.46. The line was entered in the program's own unit (the box), so qty 2 at
223.89 each, and the tax typed was one box's share (31.35). Nothing objected: the line paid 447.78 + 31.35 =
479.13 instead of 510.46, the supplier's account was short 31.33 and the item's cost was understated by the same.
The program already knew the rate — items.vat_bp — and never read it.

The guard compares the line's tax with the item's own rate over the line's whole net. Synthetic data only.
"""
import unittest

from app.catalog import service as cat
from app.purchasing import entry_settings, validation
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

PAPER_NET = 44777          # 447.77 the pack's net on the paper
PAPER_TAX = 6269           # 62.69 its tax
PAPER_TOTAL = 51046        # 510.46
BOX_NET = 22389            # 223.885 the box, in whole piasters
BOX_TAX = 3135             # 31.345 one box's share, as it was typed


class LineTaxCase(DBTestCase):
    def setUp(self):
        super().setUp()
        # ADR-028's guard belongs to the «ضريبة الأصناف» button: with it closed the refusals are exactly the ones
        # that existed before the button (review of 775, 22/12/2026), so these tests open it
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        self.p = Purchasing(self.db)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد الاختبار", supplier_type="distributor")
        self.energy = cat.create_item(self.db, self.ctx, {"name_en": "Test Energy 30 tab",
                                                           "public_price": 55000, "vat_bp": 1400})

    def invoice(self, item, line):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {**line, "item_id": item, "batch_no": "B1",
                                            "expiry_date": "12/2029"}, v)
        return iid, d

    def codes(self, d, level="error"):
        return [i["code"] for i in d["issues"] if i["level"] == level and not i["acknowledged"]]


class TestTheRecordedInvoice(LineTaxCase):
    """The line as it stands on the invoice of 09/12/2026."""

    def test_the_recorded_line_pays_479_13_and_is_now_refused(self):
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET,
                                             "tax_amount": BOX_TAX, "tax_included": 0})
        line = d["lines"][0]
        # what the program booked that night: 2 x 223.89 + 31.35, no complaint from any check
        self.assertEqual(validation.line_amount(dict(line)), 47913)
        self.assertEqual(d["invoice"]["computed_total"], 47913)
        # and what it must say now: the tax of one box on a line of two
        self.assertIn("line_tax_not_vat_rate", self.codes(d))
        issue = next(i for i in d["issues"] if i["code"] == "line_tax_not_vat_rate")
        self.assertEqual((issue["details"]["expected"], issue["details"]["actual"]), (PAPER_TAX, BOX_TAX))
        self.assertEqual(issue["details"]["per_unit"], 3134)          # 14% of one box, 31.34
        self.assertIn("62.69", issue["message"])
        self.assertIn("الكمية 2", issue["message"])

    def test_approval_is_refused_with_the_expected_tax_in_the_message(self):
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET,
                                             "tax_amount": BOX_TAX, "tax_included": 0})
        with self.assertRaises(Exception) as caught:
            self.p.approve(self.ctx, iid, d["invoice"]["version"])
        self.assertEqual(getattr(caught.exception, "code", None), "has_blocking_issues")
        self.assertIn("62.69", str(caught.exception))
        # nothing was posted: the invoice is still a draft and the supplier owes nothing
        after = self.p.get(self.ctx, iid)
        self.assertEqual(after["invoice"]["status"], "draft")
        self.assertEqual(self.db.one("SELECT count(*) n FROM supplier_ledger WHERE org_id=?",
                                     (self.ctx.org_id,))["n"], 0)

    def test_the_papers_line_as_one_pack_is_exactly_510_46(self):
        """The figure on the paper, reachable only as one line of one unit (or with a 3-decimal net)."""
        iid, d = self.invoice(self.energy, {"qty": 1, "unit_net_price": PAPER_NET,
                                             "tax_amount": PAPER_TAX, "tax_included": 0})
        self.assertEqual(d["invoice"]["computed_total"], PAPER_TOTAL)
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))

    def test_two_boxes_at_223_89_pay_510_47_not_510_46(self):
        """Whole piastres cannot hold 223.885: the box is 223.89 and the line is one piastre over the paper.
        That one piastre is the 3-decimal net the owner asked for on 09/12, not this rule's business."""
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET,
                                             "tax_amount": PAPER_TAX, "tax_included": 0})
        self.assertEqual(d["invoice"]["computed_total"], 51047)
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))


class TestWhatTheGuardLeavesAlone(LineTaxCase):
    def test_a_line_at_the_items_own_rate_passes(self):
        # the paper's magnesium line: 256.14 net, 35.86 tax (14%)
        mag = cat.create_item(self.db, self.ctx, {"name_en": "Magnesium 30 tab", "public_price": 32000, "vat_bp": 1400})
        iid, d = self.invoice(mag, {"qty": 1, "unit_net_price": 25614, "tax_amount": 3586, "tax_included": 0})
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))

    def test_rounding_is_not_a_mismatch(self):
        # 3 x 33.33 at 14% = 13.9986 -> 14.00: a piastre of rounding never trips the rule
        item = cat.create_item(self.db, self.ctx, {"name_en": "Zinc 30 tab", "public_price": 4000, "vat_bp": 1400})
        iid, d = self.invoice(item, {"qty": 3, "unit_net_price": 3333, "tax_amount": 1400, "tax_included": 0})
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))

    def test_an_item_with_no_rate_is_left_alone(self):
        plain = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 24 tab", "public_price": 5600})
        iid, d = self.invoice(plain, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": BOX_TAX,
                                      "tax_included": 0})
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))

    def test_no_tax_on_the_lines_is_left_alone(self):
        """An invoice-level extra_tax is a legitimate way to have no tax on the lines."""
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": 0,
                                             "tax_included": 0})
        self.assertNotIn("line_tax_not_vat_rate", self.codes(d))

    def test_a_taxed_line_with_tax_included_is_checked_too(self):
        """Tax inside the total is the same money: 2 x 223.89 + 62.69 = 510.47 with the tax already in it."""
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": BOX_TAX,
                                             "tax_included": 1})
        self.assertIn("line_tax_not_vat_rate", self.codes(d))


class TestTheReasonPath(LineTaxCase):
    def test_a_written_reason_lets_it_through(self):
        """A real invoice that disagrees with the item's rate (a partly taxed line) is not refused forever:
        the approver accepts it in writing, as with every other money difference."""
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": BOX_TAX,
                                             "tax_included": 0})
        line = d["lines"][0]
        self.p.acknowledge(self.ctx, iid, "line_tax_not_vat_rate", "المورد حسب الضريبة على علبة واحدة",
                           line["id"], d["invoice"]["version"])
        approved = self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(approved["invoice"]["status"], "approved")
        self.assertEqual(approved["invoice"]["computed_total"], 47913)

    def test_a_changed_tax_needs_a_new_reason(self):
        """The acceptance covers the figure it accepted: a different tax asks again (#324 S25)."""
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": BOX_TAX,
                                             "tax_included": 0})
        line = d["lines"][0]
        self.p.acknowledge(self.ctx, iid, "line_tax_not_vat_rate", "المورد حسب الضريبة على علبة واحدة",
                           line["id"], d["invoice"]["version"])
        d = self.p.update_line(self.ctx, iid, line["id"], {"tax_amount": 4000},
                               self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertIn("line_tax_not_vat_rate", self.codes(d))


class TestTheRateOnTheItem(LineTaxCase):
    def test_the_card_keeps_the_rate(self):
        cat.update_item(self.db, self.ctx, self.energy, {"vat_bp": 500})
        self.assertEqual(cat.get_item(self.db, self.ctx, self.energy)["vat_bp"], 500)

    def test_the_rate_reaches_the_validation(self):
        """Purchasing.issues hands the item's rate to the rules: without it the guard is blind."""
        cat.update_item(self.db, self.ctx, self.energy, {"vat_bp": 500})
        iid, d = self.invoice(self.energy, {"qty": 2, "unit_net_price": BOX_NET, "tax_amount": BOX_TAX,
                                             "tax_included": 0})
        issue = next(i for i in d["issues"] if i["code"] == "line_tax_not_vat_rate")
        self.assertEqual(issue["details"]["vat_bp"], 500)          # 5% of 447.78 = 22.39, not 31.35
        self.assertEqual(issue["details"]["expected"], 2239)


class TestTheRulesThemselves(unittest.TestCase):
    def test_expected_tax_is_the_whole_line_rounded_once(self):
        self.assertEqual(validation.line_tax_expected(22389, 2, 1400), 6269)      # 447.78 x 14%
        self.assertEqual(validation.line_tax_expected(44777, 1, 1400), 6269)      # 447.77 x 14%
        self.assertEqual(validation.line_tax_expected(25614, 1, 1400), 3586)      # the paper's magnesium line
        self.assertEqual(validation.line_tax_expected(22389, 2, 0), None)         # no rate, nothing to say
        self.assertEqual(validation.line_tax_expected(None, 2, 1400), None)

    def test_one_box_of_two_is_a_mismatch_and_one_box_of_one_is_not(self):
        box = {"tax_amount": BOX_TAX, "unit_net_price": BOX_NET, "qty": 1}
        self.assertIsNone(validation.line_tax_mismatch(box, {"vat_bp": 1400}))     # qty 1: same basis
        two = {**box, "qty": 2}
        self.assertEqual(validation.line_tax_mismatch(two, {"vat_bp": 1400})["expected"], 6269)
        self.assertIsNone(validation.line_tax_mismatch(two, {"vat_bp": None}))
        self.assertIsNone(validation.line_tax_mismatch({**two, "tax_amount": None}, {"vat_bp": 1400}))
