"""A supplier's file whose discounts are all 1 or less and that says nowhere whether 0.25 is 25% or a quarter of one per cent (26/12/2026).
It was read as 25% with no word to anybody: a sheet of 0.5 entered the stock at half its cost, and half of its sum was owed to the supplier.
It is still read so, and the invoice asks: nothing of it is approved before a person says which. Invented data."""
import io
import os
import re
import unittest
import zipfile
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from openpyxl import Workbook

from app import config
from app.catalog import service as cat
from app.core.clock import local_today
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.procurement import suppliers
from app.purchasing import entry_settings
from app.purchasing.importers import files
from app.purchasing.importers.table import grid_to_invoice
from app.purchasing.model import DISCOUNT_UNSAID
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase, OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

HEAD = ["الصنف", "الكمية", "سعر الجمهور", "الخصم"]
FAR = (local_today() + timedelta(days=700)).strftime("%m/%Y")
NAMES = ("Zantab 20 tab", "Zancap 20 cap", "Zansyr 60 ml")


def read(head, *rows):
    """[(the discount as it is read, the figure of the file when it is a guess)]"""
    return [(line.discount_pct, line.sources.get(DISCOUNT_UNSAID)) for line in grid_to_invoice([head, *rows]).lines]


def workbook(rows, formats=()):
    wb = Workbook()
    for r in rows:
        wb.active.append(list(r))
    for at, fmt in formats:
        wb.active[at].number_format = fmt
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class TestWhatTheFileSays(unittest.TestCase):
    def test_nothing_in_the_file_says_it(self):
        self.assertEqual(read(HEAD, ["Zantab 20 tab", 10, 100, 0.5], ["Zancap 20 cap", 5, 60, 0.25], ["Zansyr 60 ml", 1, 40, 0]),
                         [(50, "0.5"), (25, "0.25"), (0, None)])
        self.assertEqual(grid_to_invoice([HEAD, ["Zantab 20 tab", 10, 100, 0.5]]).lines[0].confidence["discount_pct"], 0.5)

    def test_a_sign_says_it(self):
        self.assertEqual(read(HEAD, ["Zantab 20 tab", 10, 100, "0.5%"], ["Zancap 20 cap", 5, 60, "1%"]), [(Decimal("0.5"), None), (1, None)])

    def test_the_format_of_an_excel_cell_is_a_sign(self):
        """What he sees in the sheet is 25% and 0.5%, and the file holds 0.25 and 0.005."""
        def sheet(*cells):
            data = workbook([HEAD] + [[n, 10, 100, v] for n, (v, _) in zip(NAMES, cells)], [(f"D{i + 2}", f) for i, (_, f) in enumerate(cells) if f])
            return [(ln.discount_pct, ln.sources.get(DISCOUNT_UNSAID)) for ln in files.extract_structured("excel", data).lines]
        self.assertEqual(sheet((0.25, "0%"), (0.005, "0.0%")), [(25, None), (Decimal("0.5"), None)])
        self.assertEqual(sheet((0.25, "0%"), (30, None)), [(25, None), (30, None)])                    # and beside a plain 30 it is still 25
        self.assertEqual(sheet((0.25, "0%"), (0.3, None)), [(25, None), (30, "0.3")])                  # only the cell that says nothing is asked about
        self.assertEqual(sheet((1, "0%"), (1, None)), [(100, None), (100, "1")])                       # a plain 1 beside it too: all of it, or one per cent
        self.assertEqual(sheet((0.25, "0%"), (0, None), (None, None)), [(25, None), (0, None), (None, None)])
        plain = files.extract_structured("excel", workbook([HEAD, ["Zantab 20 tab", 10, 100, 0.25], ["Zancap 20 cap", 5, 60, 0]], [("D2", "0%")]))
        self.assertNotIn("discount_fraction_converted", plain.warnings)                                # nothing in it was turned from a fraction by a reading of ours
        self.assertEqual(sheet((0.5, '0.0"%"'), (0.25, '0.00\\%')), [(50, "0.5"), (25, "0.25")])       # a sign that is only written beside it scales nothing
        self.assertEqual(sheet((20, "0%"), (0.5, "0.00")), [(20, None), (Decimal("0.5"), None)])

    def test_a_file_that_names_a_style_it_does_not_hold_is_still_read(self):
        with zipfile.ZipFile(io.BytesIO(workbook([HEAD, ["Zantab 20 tab", 10, 100, 0.25]], [("D2", "0%")]))) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        sheet = next(n for n in parts if n.endswith("sheet1.xml"))
        parts[sheet], n = re.subn(rb'(<c r="D2") s="\d+"', rb'\1 s="99"', parts[sheet])
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name, data in parts.items():
                z.writestr(name, data)
        line = files.extract_structured("excel", out.getvalue()).lines[0]
        self.assertEqual((n, line.discount_pct, line.sources[DISCOUNT_UNSAID]), (1, 25, "0.25"))

    def test_its_nets_and_totals_say_it(self):
        for name, half, quarter in (("الاجمالي", 995, 750), ("صافي السعر", 99.5, 75)):
            self.assertEqual(read(HEAD + [name], ["Zantab 20 tab", 10, 100, 0.5, half]), [(Decimal("0.5"), None)], name)
            self.assertEqual(read(HEAD + [name], ["Zantab 20 tab", 10, 100, 0.25, quarter]), [(25, None)], name)

    def test_a_total_before_the_discount_says_nothing(self):
        """It is as near to a quarter of one per cent as to no discount at all: 0.25 was read so, silently, and the boxes entered at their full price."""
        for name, price, gross in (("الاجمالي", 100, 1000), ("صافي السعر", 100, 100), ("الاجمالي", 4, 40)):         # of a cheap box the quarter is one piaster
            self.assertEqual(read(HEAD + [name], ["Zantab 20 tab", 10, price, 0.25, gross]), [(25, "0.25")], (name, price))
        self.assertEqual(read(HEAD + ["صافي السعر"], ["Zantab 20 tab", 10, 100, 0.25, 72]), [(25, "0.25")])          # nor does a net with something else taken off it

    def test_a_net_with_the_tax_in_it_says_nothing(self):
        """12.4% off and 14% on top come back to the price less an eighth of one per cent, by chance: 0.124 was read as that, silently."""
        head = HEAD + ["صافي السعر"]
        self.assertEqual(read(head, ["Zantab 20 tab", 10, 100, 0.124, 99.86]), [(Decimal("12.400"), "0.124")])
        self.assertEqual(read(head, ["Zantab 20 tab", 10, 100, 0.1235, 99.92], ["Zancap 20 cap", 5, 60, 0.2, 54.72], ["Zansyr 60 ml", 1, 40, 0.3, 31.92]),
                         [(Decimal("12.3500"), "0.1235"), (20, "0.2"), (30, "0.3")])
        # one that fits to the piaster by chance, beside one that fits nothing: the figures of this sheet hold something else
        self.assertEqual(read(head, ["Zantab 20 tab", 10, 100, 0.1239, 99.88], ["Zancap 20 cap", 5, 60, 0.2, 54.72]), [(Decimal("12.3900"), "0.1239"), (20, "0.2")])
        # taxed lines beside the others of a sheet of half per cents: more of its lines fit than fit nothing
        self.assertEqual(read(head, ["Zantab 20 tab", 10, 100, 0.5, 99.5], ["Zancap 20 cap", 5, 60, 0.5, 59.7], ["Zansyr 60 ml", 1, 40, 0.5, 45.37]),
                         [(Decimal("0.5"), None)] * 3)

    def test_the_total_under_the_invoice(self):
        rows = [["Zantab 20 tab", 10, 100, 0.25], ["Zancap 20 cap", 5, 60, 0.3]]
        self.assertEqual(read(HEAD, *rows, ["الإجمالي", "", 960, ""]), [(25, None), (30, None)])                     # 750 + 210: it is what they pay
        for foot in (1300, 1296.6, 1100, 480):      # before the discounts; as per cents; with something else in it; of another paper
            self.assertEqual(read(HEAD, *rows, ["الإجمالي", "", foot, ""]), [(25, "0.25"), (30, "0.3")], foot)

    def test_a_line_with_no_discount_is_in_that_total_too(self):
        """Its nought was divided into a number that cannot be added to money, and the whole file was refused with no reason (the reader of #1057)."""
        for none, reads in ((0, 0), (0.0, 0), ("0", 0), (None, None), ("", None), ("-", None)):
            rows = [["Zantab 20 tab", 10, 100, 0.25], ["Zancap 20 cap", 5, 60, none]]
            self.assertEqual(read(HEAD, *rows, ["الإجمالي", "", 1050, ""]), [(25, None), (reads, None)], none)          # 750 + 300
            self.assertEqual(read(HEAD, *rows, ["الإجمالي", "", 1300, ""]), [(25, "0.25"), (reads, None)], none)
        self.assertEqual(read(HEAD, ["Zantab 20 tab", 10, "", 0.25], ["الإجمالي", "", 750, ""]), [(25, "0.25")])       # no price: nothing to add up
        for foot, said in ((996, None), (1000, "0.004")):                                                              # 0.4% off is near to nothing off
            self.assertEqual(read(HEAD, ["Zantab 20 tab", 10, 100, 0.004], ["الإجمالي", "", foot, ""]), [(Decimal("0.4"), said)], foot)


class Case(DBTestCase):
    head, rows = ["Item", "Qty", "Public Price", "Discount", "Exp"], [(NAMES[0], 10, 100, 0.25), (NAMES[1], 5, 60, 0.5)]

    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="Alpha")
        self.items = {n: cat.create_item(self.db, self.ctx, {"name_en": n, "pack_size": 1, "public_price": price * 100, "is_drug": 1, "vat_bp": 1400})
                      for n, price in zip(NAMES, (100, 60, 40))}
        self.inv = self.imported()

    def imported(self, *above):
        iid = self.p.import_file(self.ctx, workbook([*above, self.head] + [[*r, FAR] for r in self.rows]), "a.xlsx", self.sup)
        d = self.p.get(self.ctx, iid)
        for ln in d["lines"]:
            d = self.p.update_line(self.ctx, iid, ln["id"], {"item_id": self.items[ln["raw_name"]]}, d["invoice"]["version"])
        self.p.update_header(self.ctx, iid, {"invoice_no": f"A-{iid[-6:]}", "invoice_date": local_today().isoformat()}, None)
        return iid

    def get(self):
        return self.p.get(self.ctx, self.inv)

    def asked(self):
        return [(i["level"], i["details"]) for i in self.get()["issues"] if i["code"] == "discount_reading"]

    def answer(self, reading, version=None, ctx=None):
        return self.p.read_discounts_as(ctx or self.ctx, self.inv, reading, version)

    def figures(self):
        return [(ln["discount_bp"], ln["unit_net_price"], ln["line_total"]) for ln in self.get()["lines"]]


class TestTheInvoiceAsks(Case):
    def test_it_is_asked_once_and_not_approved_before(self):
        d = self.get()
        self.assertEqual(self.asked(), [("error", {"fraction": "25", "percent": "0.25", "now": None})])
        self.assertEqual([i["code"] for i in d["issues"] if i["level"] == "error"], ["discount_reading"])          # and not once more for each line
        self.assertFalse(d["can_approve"])
        self.assertEqual(self.figures(), [(2500, 7500, 75000), (5000, 3000, 15000)])                                # the guess stands as it stood
        with self.assertRaises(Conflict) as e:
            self.p.approve(self.ctx, self.inv, d["invoice"]["version"])
        self.assertEqual(e.exception.code, "has_blocking_issues")
        self.assertIsNone(self.db.one("SELECT 1 FROM stock_movements"))

    def test_a_quarter_is_twenty_five_per_cent(self):
        d = self.answer("fraction", self.get()["invoice"]["version"])
        self.assertEqual((self.figures(), d["invoice"]["computed_total"], d["can_approve"]), ([(2500, 7500, 75000), (5000, 3000, 15000)], 90000, True))
        self.p.approve(self.ctx, self.inv, d["invoice"]["version"])
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 90000)
        self.assertEqual([r[0] for r in self.db.all("SELECT unit_cost FROM stock_movements ORDER BY rowid")], ["75.000000", "30.000000"])

    def test_a_quarter_is_a_quarter_of_one_per_cent(self):
        d = self.answer("percent")
        self.assertEqual((self.figures(), d["invoice"]["computed_total"], d["can_approve"]), ([(25, 9975, 99750), (50, 5970, 29850)], 129600, True))
        self.p.approve(self.ctx, self.inv, d["invoice"]["version"])
        self.assertEqual(suppliers.balance(self.db, self.ctx.org_id, self.sup), 129600)
        self.assertEqual([r[0] for r in self.db.all("SELECT unit_cost FROM stock_movements ORDER BY rowid")], ["99.750000", "59.700000"])
        after = self.db.one("SELECT before_json, after_json FROM audit_log WHERE action='purchase.discount_reading'")
        self.assertIn('"reading": "percent"', after["after_json"])
        self.assertIn("5000", after["before_json"])

    def test_a_wrong_press_is_taken_back_by_one(self):
        self.answer("percent")
        self.assertEqual(self.asked(), [("info", {"fraction": "25", "percent": "0.25", "now": "percent"})])
        d = self.answer("fraction")
        self.assertEqual((self.figures(), self.asked()[0][1]["now"], d["can_approve"]), ([(2500, 7500, 75000), (5000, 3000, 15000)], "fraction", True))
        self.assertEqual(self.answer("fraction")["invoice"]["computed_total"], 90000)                                # and the same press twice is one
        self.p.approve(self.ctx, self.inv, None)
        self.assertEqual(self.asked(), [])
        with self.assertRaises(Conflict):
            self.answer("percent")                                                                                  # an approved invoice is a record

    def test_what_he_typed_on_a_line_stays_his(self):
        first = self.get()["lines"][0]
        self.p.update_line(self.ctx, self.inv, first["id"], {"discount_bp": 2000}, None)
        self.assertEqual(self.asked()[0][1]["fraction"], "50")                                                      # the question speaks of a line that still waits
        self.answer("percent")
        self.assertEqual([f[0] for f in self.figures()], [2000, 50])
        self.p.update_line(self.ctx, self.inv, self.get()["lines"][1]["id"], {"discount_bp": 5000}, None)
        self.assertEqual(self.asked(), [])                                                                          # every line is his now
        with self.assertRaises(Conflict):
            self.answer("percent")

    def test_the_two_parts_of_a_split_line_are_answered_together(self):
        first = self.get()["lines"][0]
        self.p.split_line(self.ctx, self.inv, first["id"], 4, "0131", None, None)
        d = self.answer("percent")
        self.assertEqual([ln["discount_bp"] for ln in d["lines"]], [25, 50, 25])
        self.assertEqual(d["invoice"]["computed_total"], 129600)

    def test_a_net_that_he_typed_is_not_worked_out_again(self):
        first = self.get()["lines"][0]
        self.p.update_line(self.ctx, self.inv, first["id"], {"unit_net_price": 7600}, None)
        self.answer("percent")
        self.assertEqual(self.figures(), [(25, 7600, 76000), (50, 5970, 29850)])

    def test_a_net_that_stands_on_the_paper_is_not_worked_out_again(self):
        """91.00 fits neither reading, and it is what the supplier asks for: his answer moves the per cent that is shown, and nothing that is paid."""
        self.head, self.rows = [*HEAD, "صافي السعر", "الصلاحية"], [["Zantab 20 tab", 10, 100, 0.25, 91]]
        self.inv = self.imported()
        for reading, bp in (("percent", 25), ("fraction", 2500), ("percent", 25)):
            self.assertEqual((self.answer(reading)["invoice"]["computed_total"], self.figures()), (91000, [(bp, 9100, 91000)]), reading)

    def test_a_figure_that_nobody_could_read_is_asked_about_after_the_answer_too(self):
        """The other reading works the net price out again, and what stands on the paper in its place was read by nobody still (Codex, 26/12/2026)."""
        for name, field, typed in (("صافي السعر", "unit_net_price", 9975), ("الاجمالي", "line_total", 99750)):
            self.head, self.rows = [*HEAD, name, "الصلاحية"], [["Zantab 20 tab", 10, 100, 0.25, "1O.50"]]
            self.inv = self.imported()
            self.assertEqual([(i["code"], i["field"]) for i in self.get()["issues"] if i["level"] == "error"], [("discount_reading", "discount_bp"), ("low_confidence", field)], name)      # and before it: the question hides no other doubt of its line
            for reading in ("percent", "fraction", "percent"):
                d = self.answer(reading)
                self.assertEqual([(i["code"], i["field"]) for i in d["issues"] if i["level"] == "error"], [("low_confidence", field)], (name, reading))
            d = self.p.update_line(self.ctx, self.inv, d["lines"][0]["id"], {field: typed}, None)                    # he looks at the paper and types it
            self.assertEqual(([i["code"] for i in d["issues"] if i["level"] == "error"], d["can_approve"]), ([], True))
            self.assertEqual(self.answer("fraction")["lines"][0][field], typed)                                    # and it is his: no answer moves it

    def test_after_the_tax_of_the_items(self):
        """The button wrote its tax on the guess: the other reading keeps that tax as an edit of the discount does, and «undo» takes it away whole."""
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        self.p.apply_vat(self.ctx, self.inv, None)
        self.answer("percent")
        by_hand = self.imported(["the same lines, corrected one by one"])
        self.p.apply_vat(self.ctx, by_hand, None)
        for ln, bp in zip(self.p.get(self.ctx, by_hand)["lines"], (25, 50)):
            self.p.update_line(self.ctx, by_hand, ln["id"], {"discount_bp": bp}, None)
        def money(iid):
            d = self.p.get(self.ctx, iid)
            return [(ln["discount_bp"], ln["unit_net_price"], ln["tax_amount"], ln["line_total"]) for ln in d["lines"]], d["invoice"]["computed_total"]
        self.assertEqual(money(self.inv), money(by_hand))
        self.p.undo_vat(self.ctx, self.inv, None)
        self.assertEqual(self.figures(), [(25, 9975, 99750), (50, 5970, 29850)])

    def test_who_may_answer_and_which_invoice(self):
        v = self.get()["invoice"]["version"]
        with self.assertRaises(Conflict) as e:
            self.answer("percent", v - 1)
        self.assertEqual(e.exception.code, "stale_version")
        with self.assertRaises(ValidationFailed):
            self.answer("half")
        with self.assertRaises(Forbidden):
            self.answer("percent", ctx=replace(self.ctx, role_code="assistant", permissions=frozenset(self.ctx.permissions - {"purchases.edit"})))
        _, other = self.second_tenant()
        with self.assertRaises(NotFound):
            self.answer("percent", ctx=other)
        self.assertEqual((self.figures()[0][0], self.asked()[0][0]), (2500, "error"))

    def test_an_approved_invoice_does_not_tell_the_discount_of_the_file(self):
        d = self.answer("fraction")
        self.p.approve(self.ctx, self.inv, d["invoice"]["version"])
        seen = self.p.get(replace(self.ctx, permissions=frozenset(self.ctx.permissions - {"costs.read"})), self.inv)
        self.assertTrue(all(DISCOUNT_UNSAID not in ln["field_sources"] and "discount_bp" not in ln for ln in seen["lines"]))


SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, invoice, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  await p.setViewportSize({ width: 1366, height: 768 });
  const ask = p.locator('.purchase-summary li', { has: p.locator('[data-reading]') });
  const state = async () => ({ kind: await ask.getAttribute('class'), says: (await ask.innerText()).replace(/\s+/g, ' ').trim(), discounts: await p.locator('.lines input[data-field="discount_bp"]').evaluateAll((x) => x.map((i) => i.value)),
    confirm: await p.locator('[data-confirm]').count(), approve: await p.locator('#approve').isEnabled() });
  const over = p.locator('.reading-ask'), inSight = () => over.evaluate((x) => { const whole = (e) => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth
    && [r.top + 1, (r.top + r.bottom) / 2, r.bottom - 1].every((y) => e.contains(document.elementFromPoint((r.left + r.right) / 2, y))); }; return [x, ...x.querySelectorAll('[data-reading]')].every(whole); });
  const opened = async () => { await p.goto('about:blank'); await p.goto(base + '/#/purchases/' + invoice); await ask.waitFor({ state: 'attached' }); await p.waitForTimeout(300); return [await over.count(), await inSight(), await over.locator('[data-reading]').count()]; };
  const onPhone = [];
  for (const [w, h] of [[390, 844], [360, 800]]) { await p.setViewportSize({ width: w, height: h }); onPhone.push(await opened()); if (shot) await p.screenshot({ path: `${shot}-asks-${w}.png` }); }
  await p.setViewportSize({ width: 1366, height: 768 });
  const out = { onPhone, over: await opened(), asked: await state() };
  if (shot) await p.screenshot({ path: shot + '-asks-1366.png' });
  const answered = (n) => p.waitForFunction((v) => document.querySelector('.lines input[data-field="discount_bp"]')?.value === v, n);
  await over.locator('[data-reading="percent"]').click(); await answered('0.25'); out.percent = await state(); out.gone = await over.count();
  if (shot) await p.screenshot({ path: shot + '-answered-1366.png' });
  await p.locator('[data-reading="fraction"]').click(); await answered('25'); out.fraction = await state();
  await p.setViewportSize({ width: 390, height: 844 });
  await ask.scrollIntoViewIfNeeded(); if (shot) await p.screenshot({ path: shot + '-390.png' });
  out.phone = await p.locator('[data-reading]').evaluateAll((x) => x.map((b) => { const r = b.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.height >= 32; }));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestOnTheScreen(APICase):
    def test_two_buttons_answer_it_and_one_takes_it_back(self):
        service = Purchasing(self.db, self.s)
        for n in NAMES[:2]:
            cat.create_item(self.db, self.ctx, {"name_en": n, "public_price": 10000}, force=True)
        sup = cat.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        inv = service.import_file(self.ctx, workbook([Case.head] + [[*r, FAR] for r in Case.rows]), "a.xlsx", sup)
        for ln in service.get(self.ctx, inv)["lines"]:
            if ln["match_status"] != "auto":
                service.update_line(self.ctx, inv, ln["id"], {"item_id": ln["item_id"]}, None)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, inv, os.environ.get("PHARM_SHOTS", ""))
        self.assertEqual((out["asked"]["kind"], out["asked"]["discounts"], out["asked"]["approve"], out["asked"]["confirm"]), ("err", ["25", "50"], False, 0))
        self.assertRegex(out["asked"]["says"], r"بدون علامة %.*واختر الخصم الصحيح الخصم 25% الخصم 0\.25%$")
        self.assertEqual((out["percent"]["kind"], out["percent"]["discounts"], out["percent"]["approve"]), ("muted", ["0.25", "0.5"], True))
        self.assertEqual((out["over"], out["gone"], out["onPhone"]), ([1, True, 2], 0, [[1, True, 2]] * 2))          # over the lines, in sight without a scroll; under the title on a phone
        self.assertRegex(out["percent"]["says"], r": 0\.25% غيّرها إلى 25%$")
        self.assertEqual((out["fraction"]["discounts"], out["fraction"]["approve"], out["phone"]), (["25", "50"], True, [True]))

    def test_over_http(self):
        self.http_login()
        data = workbook([Case.head] + [[*r, FAR] for r in Case.rows])
        r = self.c.post("/api/purchases/import", files={"file": ("a.xlsx", data)}, headers={"X-Requested-With": "pharm"})
        d = r.json()
        url = f"/api/purchases/{d['invoice']['id']}/discount-reading"
        self.assertNotEqual(self.c.post(url, json={"reading": "percent"}).status_code, 200)                         # another site's page sends no header
        r = self.c.post(url, json={"reading": "percent", "version": d["invoice"]["version"]}, headers={"X-Requested-With": "pharm"})
        self.assertEqual((r.status_code, [ln["discount_bp"] for ln in r.json()["lines"]]), (200, [25, 50]), r.text)
        self.assertEqual(self.c.post(url, json={"reading": "x"}, headers={"X-Requested-With": "pharm"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
