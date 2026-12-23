"""The tax of ONE pack, typed with three decimals, and the invoice-level «ضريبة الأصناف» button.

The shape of the 09/12/2026 defect, on synthetic figures: a pack of two boxes at 447.77 net and 62.69 tax. The
program's unit is the box, so the line is 2 × 223.89, and the tax of the pack is 31.345 a box. Whole piastres cannot hold 223.885 or 31.345, so the pack's tax is stored in milli-piastres (a piastre is 10
milli) and the line's tax stays in piasters, with one conversion between them.

The owner's two words decisions of 10/12/2026 (1:48) are checked here too: the button is called «ضريبة الأصناف»
Arabic and "VAT on the items" in English, and it is for whoever may edit a purchase invoice (`purchases.edit`),
not a new permission and not everyone.

Synthetic data only.
"""
import unittest
from pathlib import Path

from app.catalog import service as cat
from app.core import people
from app.core.errors import Forbidden
from app.purchasing import entry_settings, validation
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "app" / "web" / "app.js"
I18N = ROOT / "app" / "web" / "i18n-en.js"
HELPER_PW = "Helper-Pass-2026"

BOX_NET = 22389            # 223.885 the box, in whole piasters
BOX_MILLI = 31345          # 31.345 the box's tax, in milli-piastres
PAPER_TAX = 6269           # 62.69 the line's tax on the paper


class TestTheConversions(unittest.TestCase):
    def test_one_packs_tax_over_the_line(self):
        self.assertEqual(validation.line_tax_piasters(BOX_MILLI, 2), PAPER_TAX)   # 31.345 x 2 = 62.69
        self.assertEqual(validation.line_tax_piasters(BOX_MILLI, 1), 3135)        # 31.345 rounds to 31.35
        self.assertEqual(validation.unit_tax_milli_from_line(PAPER_TAX, 2), BOX_MILLI)
        self.assertEqual(validation.unit_tax_milli_from_line(3135, 1), 31350)
        self.assertEqual(validation.line_tax_piasters(None, 2), None)
        self.assertEqual(validation.line_tax_piasters(BOX_MILLI, None), None)
        self.assertEqual(validation.line_tax_piasters(0, 3), 0)

    def test_the_round_trip_never_moves_the_line(self):
        for milli, qty in ((BOX_MILLI, 2), (BOX_MILLI, 1), (5000, 7), (1, 3), (0, 5)):
            line = validation.line_tax_piasters(milli, qty)
            back = validation.unit_tax_milli_from_line(line, qty)
            self.assertEqual(validation.line_tax_piasters(back, qty), line)


class TestTheToleranceBands(unittest.TestCase):
    def test_half_a_piastre_a_pack_is_rounding(self):
        # 40 boxes at 223.89 = 8955.60 net, 14% = 1253.78; 1253.75 is three piastres off, inside 40 / 2
        line = {"tax_amount": 125375, "unit_net_price": BOX_NET, "qty": 40}
        self.assertIsNone(validation.line_tax_mismatch(line, {"vat_bp": 1400}))

    def test_between_rounding_and_the_rate_is_a_warning(self):
        # 28 piastres off: outside half a piastre a box (20), inside 0.5% of 125378 (626)
        line = {"tax_amount": 125350, "unit_net_price": BOX_NET, "qty": 40}
        bad = validation.line_tax_mismatch(line, {"vat_bp": 1400})
        self.assertEqual(bad["level"], "warning")
        self.assertEqual(bad["difference"], -28)

    def test_one_boxes_tax_on_a_line_of_two_is_an_error(self):
        line = {"tax_amount": 3135, "unit_net_price": BOX_NET, "qty": 2}
        bad = validation.line_tax_mismatch(line, {"vat_bp": 1400})
        self.assertEqual((bad["level"], bad["expected"], bad["per_unit"]), ("error", PAPER_TAX, 3134))


class PerPackCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db)
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد الاختبار", supplier_type="distributor")
        self.energy = cat.create_item(self.db, self.ctx, {"name_en": "Test Energy 30 tab",
                                                          "public_price": 55000, "vat_bp": 1400})

    def invoice(self, item=None, qty=2, net=BOX_NET):
        iid = self.p.create_manual(self.ctx, supplier_id=self.sup)
        v = self.p.get(self.ctx, iid)["invoice"]["version"]
        d = self.p.add_line(self.ctx, iid, {"item_id": item or self.energy, "qty": qty, "unit_net_price": net,
                                            "tax_included": 0, "batch_no": "B1", "expiry_date": "12/2029"}, v)
        return iid, d

    def edit(self, iid, line_id, changes):
        return self.p.update_line(self.ctx, iid, line_id, changes,
                                  self.p.get(self.ctx, iid)["invoice"]["version"])

    def errors(self, d):
        return [i["code"] for i in d["issues"] if i["level"] == "error" and not i["acknowledged"]]

    def open_switch(self):
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})


class TestTheBoxTaxOnTheLine(PerPackCase):
    def setUp(self):
        super().setUp()
        # the per-box column is part of the button: while it is closed the program refuses the figure, as the
        # screen before it did (review of 775, 22/12/2026)
        self.open_switch()

    def test_typing_the_boxes_tax_writes_the_lines_tax(self):
        iid, d = self.invoice()
        line = d["lines"][0]
        self.assertEqual(line["unit_tax_milli"], None)          # nothing typed yet: an old line's behaviour
        d = self.edit(iid, line["id"], {"unit_tax_milli": BOX_MILLI})
        line = d["lines"][0]
        self.assertEqual(line["unit_tax_milli"], BOX_MILLI)
        self.assertEqual(line["tax_amount"], PAPER_TAX)
        # 2 x 223.89 + 62.69: one piastre over the paper, which is the 3-decimal net (design §أ), not this rule
        self.assertEqual(d["invoice"]["computed_total"], 51047)
        self.assertNotIn("line_tax_not_vat_rate", self.errors(d))

    def test_changing_the_quantity_keeps_the_boxes_tax(self):
        iid, d = self.invoice()
        d = self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": BOX_MILLI})
        d = self.edit(iid, d["lines"][0]["id"], {"qty": 1})
        self.assertEqual(d["lines"][0]["unit_tax_milli"], BOX_MILLI)
        self.assertEqual(d["lines"][0]["tax_amount"], 3135)      # one box: 31.345 rounds to 31.35
        self.assertEqual(d["invoice"]["computed_total"], 25524)

    def test_typing_the_lines_tax_gives_the_box_its_share(self):
        iid, d = self.invoice()
        d = self.edit(iid, d["lines"][0]["id"], {"tax_amount": PAPER_TAX})
        self.assertEqual(d["lines"][0]["unit_tax_milli"], BOX_MILLI)
        self.assertEqual(d["lines"][0]["tax_amount"], PAPER_TAX)

    def test_clearing_the_box_tax_clears_the_lines_tax(self):
        """One figure in two units: an empty box beside a line that still pays 62.69 hid a tax (independent review, #903)."""
        iid, d = self.invoice()
        d = self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": BOX_MILLI})
        d = self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": None})
        self.assertEqual((d["lines"][0]["unit_tax_milli"], d["lines"][0]["tax_amount"]), (None, None))
        self.assertEqual(d["invoice"]["computed_total"], 44778)
        # an empty box beside a typed line tax in one request: the typed figure is the answer
        d = self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": None, "tax_amount": PAPER_TAX})
        self.assertEqual((d["lines"][0]["unit_tax_milli"], d["lines"][0]["tax_amount"]), (BOX_MILLI, PAPER_TAX))

    def test_a_fourth_decimal_is_refused_not_rounded(self):
        iid, d = self.invoice()
        with self.assertRaises(Exception):
            self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": "31345.5"})


class TestTheButton(PerPackCase):
    def open_switch(self):
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})

    def test_a_closed_button_leaves_a_typed_tax_alone(self):
        """Closed means the money too: the tax of the line stays as it was typed when the quantity changes, exactly as
        before the button existed. With the button open the box's share follows the quantity."""
        iid, d = self.invoice()
        line = d["lines"][0]["id"]
        d = self.edit(iid, line, {"tax_amount": PAPER_TAX})
        self.assertIsNone(d["lines"][0]["unit_tax_milli"])
        d = self.edit(iid, line, {"qty": 3})
        self.assertEqual(d["lines"][0]["tax_amount"], PAPER_TAX)
        self.assertEqual(d["invoice"]["computed_total"], 3 * BOX_NET + PAPER_TAX)
        self.open_switch()
        d = self.edit(iid, line, {"tax_amount": 9000})
        self.assertEqual(d["lines"][0]["unit_tax_milli"], 30000)
        d = self.edit(iid, line, {"qty": 2})
        self.assertEqual(d["lines"][0]["tax_amount"], 6000)
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": False})
        d = self.edit(iid, line, {"qty": 5})                    # closed again: the tax stays, the box figure goes
        self.assertEqual((d["lines"][0]["tax_amount"], d["lines"][0]["unit_tax_milli"]), (6000, None))

    def test_the_box_tax_is_refused_while_the_button_is_closed(self):
        iid, d = self.invoice()
        with self.assertRaises(Exception) as caught:
            self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": BOX_MILLI})
        self.assertEqual(getattr(caught.exception, "code", None), "vat_button_off")
        line = self.p.get(self.ctx, iid)["lines"][0]
        self.assertIsNone(line["unit_tax_milli"])
        self.assertEqual(line["tax_amount"] or 0, 0, "a closed button must not let the per-box figure write a tax")
        self.open_switch()
        d = self.edit(iid, d["lines"][0]["id"], {"unit_tax_milli": BOX_MILLI})   # and it is accepted once open
        self.assertEqual(d["lines"][0]["tax_amount"], PAPER_TAX)

    def test_the_rate_check_is_silent_while_the_button_is_closed(self):
        iid, d = self.invoice()
        line_id = d["lines"][0]["id"]
        self.open_switch()
        d = self.edit(iid, line_id, {"tax_amount": 5000})      # not 14% of the line: ADR-028's error
        self.assertIn("line_tax_not_vat_rate", self.errors(d))
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": False})
        d = self.p.get(self.ctx, iid)
        self.assertNotIn("line_tax_not_vat_rate", self.errors(d),
                         "with the button closed the refusals are exactly the ones that existed before it")

    def test_the_box_tax_is_drawn_only_while_the_button_is_open(self):
        source = APP_JS.read_text(encoding="utf-8")
        # 23/12: a field of the chosen line's strip, with its word beside it, not a column with a header
        self.assertIn('${CUR.vat_button ? `<div class="f" data-rest title="ضريبة العلبة', source,
                      "the per-box field must be behind the button, as entry_settings.py promises")
        self.assertEqual(source.count('fieldInput(l, "unit_tax_milli"'), 1, "and it is drawn nowhere else")
        self.assertIn("${CUR.vat_button ? '<button type=\"button\" class=\"btn small secondary\" id=\"qaVat\"", source,
                      "quick add's «ضريبة الصنف» belongs to the same switch")

    def test_it_is_closed_until_the_owner_opens_it(self):
        iid, d = self.invoice()
        with self.assertRaises(Exception) as caught:
            self.p.apply_vat(self.ctx, iid, d["invoice"]["version"])
        self.assertEqual(getattr(caught.exception, "code", None), "vat_button_off")
        self.assertEqual(self.p.get(self.ctx, iid)["lines"][0]["tax_amount"] or 0, 0)

    def test_the_preview_writes_nothing(self):
        self.open_switch()
        iid, d = self.invoice()
        p = self.p.vat_preview(self.ctx, iid)
        self.assertEqual([x["after"] for x in p["lines"]], [PAPER_TAX])
        self.assertEqual([x["per_pack_milli"] for x in p["lines"]], [BOX_MILLI])
        self.assertEqual((p["total_before"], p["total_after"], p["delta"]), (0, PAPER_TAX, PAPER_TAX))
        self.assertEqual(self.p.get(self.ctx, iid)["lines"][0]["tax_amount"] or 0, 0)

    def test_it_writes_the_items_own_rate_and_a_second_press_changes_nothing(self):
        self.open_switch()
        iid, d = self.invoice()
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(d["lines"][0]["tax_amount"], PAPER_TAX)
        self.assertEqual(d["lines"][0]["unit_tax_milli"], BOX_MILLI)
        self.assertEqual(d["invoice"]["vat_total"], PAPER_TAX)
        first = d["invoice"]["computed_total"]
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(d["invoice"]["computed_total"], first)      # recomputed, never added
        self.assertEqual(d["invoice"]["vat_total"], PAPER_TAX)

    def test_the_badge_when_the_net_moves_after_the_press(self):
        self.open_switch()
        iid, d = self.invoice()
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertFalse(self.p.vat_preview(self.ctx, iid)["stale"])
        self.edit(iid, d["lines"][0]["id"], {"unit_net_price": 30000})
        self.assertTrue(self.p.vat_preview(self.ctx, iid)["stale"])
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertFalse(self.p.vat_preview(self.ctx, iid)["stale"])
        self.p.add_line(self.ctx, iid, {"item_id": self.energy, "qty": 1, "unit_net_price": BOX_NET},      # and it has no tax yet
                        self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertTrue(self.p.vat_preview(self.ctx, iid)["stale"])

    def test_undo_puts_every_tax_back(self):
        self.open_switch()
        iid, d = self.invoice()
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        d = self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(d["lines"][0]["tax_amount"] or 0, 0)
        self.assertEqual(d["lines"][0]["unit_tax_milli"], None)
        self.assertIsNone(d["invoice"]["vat_applied_at"])
        with self.assertRaises(Exception) as caught:
            self.p.undo_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(getattr(caught.exception, "code", None), "nothing_to_undo")

    def test_an_item_with_no_rate_is_skipped_not_guessed(self):
        self.open_switch()
        panadol = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 24 tab", "public_price": 5600})
        iid, d = self.invoice(item=panadol)
        p = self.p.vat_preview(self.ctx, iid)
        self.assertEqual(p["lines"], [])
        self.assertEqual([s["why"] for s in p["skipped"]], ["no_rate"])
        with self.assertRaises(Exception) as caught:
            self.p.apply_vat(self.ctx, iid, d["invoice"]["version"])
        self.assertEqual(getattr(caught.exception, "code", None), "vat_no_rate")

    def test_a_five_percent_item_gets_five_percent(self):
        self.open_switch()
        cat.update_item(self.db, self.ctx, self.energy, {"vat_bp": 500})
        iid, d = self.invoice()
        d = self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(d["lines"][0]["tax_amount"], 2239)         # 5% of 447.78

    def test_an_approved_invoice_is_not_touched(self):
        self.open_switch()
        iid, d = self.invoice()
        line = d["lines"][0]
        self.edit(iid, line["id"], {"tax_amount": PAPER_TAX})
        d = self.p.approve(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        self.assertEqual(d["invoice"]["status"], "approved")
        with self.assertRaises(Exception) as caught:
            self.p.apply_vat(self.ctx, iid, None)
        self.assertEqual(getattr(caught.exception, "code", None), "not_draft")


class TestWhoMayPressIt(PerPackCase):
    """Owner 10/12/2026 (1:48): whoever may edit a purchase invoice presses it, `purchases.edit` and nothing
    else. The press is audited under the person's own name, so no second permission is asked for it."""

    def setUp(self):
        super().setUp()
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})

    def presser(self, *, may_edit):
        # the assistant role carries purchases.edit (app/core/permissions.py, _EMPLOYEE)
        uid = people.add_user(self.db, self.ctx, username="helper", full_name="helper",
                              password=HELPER_PW, role_code="assistant")
        if not may_edit:
            people.set_exception(self.db, self.ctx, uid, "purchases.edit", "deny")
        return self.login("helper", HELPER_PW)

    def test_the_invoice_editors_right_is_enough(self):
        iid, _ = self.invoice()
        sctx = self.presser(may_edit=True)
        self.assertTrue(sctx.can("purchases.edit"))
        self.assertFalse(sctx.can("purchases.approve"))       # the press needs no approving right
        d = self.p.apply_vat(sctx, iid, self.p.get(sctx, iid)["invoice"]["version"])
        self.assertEqual(d["lines"][0]["tax_amount"], PAPER_TAX)

    def test_without_purchases_edit_the_press_is_refused_and_writes_nothing(self):
        iid, _ = self.invoice()
        sctx = self.presser(may_edit=False)
        self.assertFalse(sctx.can("purchases.edit"))
        with self.assertRaises(Forbidden):
            self.p.apply_vat(sctx, iid, self.p.get(sctx, iid)["invoice"]["version"])
        self.assertEqual(self.p.get(self.ctx, iid)["lines"][0]["tax_amount"] or 0, 0)

    def test_without_purchases_edit_the_undo_is_refused_too(self):
        iid, _ = self.invoice()
        self.p.apply_vat(self.ctx, iid, self.p.get(self.ctx, iid)["invoice"]["version"])
        sctx = self.presser(may_edit=False)
        with self.assertRaises(Forbidden):
            self.p.undo_vat(sctx, iid, self.p.get(sctx, iid)["invoice"]["version"])
        self.assertEqual(self.p.get(self.ctx, iid)["lines"][0]["tax_amount"], PAPER_TAX)   # still written


class TestTheButtonsWords(unittest.TestCase):
    """Owner 10/12/2026 (1:48): the button's name is «ضريبة الأصناف», that exact Arabic, with an English key.
    The design had called it «ضريبة الأصناف الخاضعة»; the owner's shorter name is the one on the screen."""

    def setUp(self):
        self.js = APP_JS.read_text(encoding="utf-8")
        self.en = I18N.read_text(encoding="utf-8")

    def around(self, back=400, forward=300):
        at = self.js.index('id="vatApply"')
        return self.js[at - back:at], self.js[at:at + forward]

    def test_the_button_is_named_vat_on_the_items(self):
        _, after = self.around()
        self.assertIn(">ضريبة الأصناف</button>", after)

    def test_the_designs_longer_name_is_not_on_it(self):
        _, after = self.around()
        self.assertNotIn("ضريبة الأصناف الخاضعة", after)

    def test_both_arabic_texts_have_an_english_key(self):
        self.assertIn('"ضريبة الأصناف": "VAT on the items",', self.en)
        self.assertIn('"تراجع عن ضريبة الأصناف": "Undo the items\' VAT",', self.en)

    def test_the_button_is_rendered_only_for_purchases_edit(self):
        before, after = self.around()
        self.assertIn('ME.permissions.includes("purchases.edit")', before)
        self.assertIn("CUR.vat_button", before)               # and only when the owner opened the switch
        self.assertIn("draft", before)                        # a draft only, never an approved invoice

    def test_the_undo_button_has_the_same_right(self):
        at = self.js.index('id="vatUndo"')
        self.assertIn('ME.permissions.includes("purchases.edit")', self.js[at - 400:at])
