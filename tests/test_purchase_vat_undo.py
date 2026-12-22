"""«تراجع» after «ضريبة الأصناف» = as if the button had never been pressed (independent review of 903, 22/12/2026).

Every case is done twice, on two invoices with the same lines and the same steps, one of them pressed first and undone
at the end: quantities changed, lines split and merged, the switch closed in the middle. The lines, the money due and
the refusals must be the same at the end, and still be the same when the quantities change again after the undo."""
from __future__ import annotations

import random

from app.core.errors import DomainError
from app.purchasing import entry_settings, validation
from tests.test_purchase_vat_leaks_and_line_total import BOX_NET, Case

FOUR_TAX = 12538           # 125.38, the tax of four boxes at 14%
PAPER = {"qty": 2, "line_total": 51047}                                       # the paper's total, its tax not written


class Twice(Case):
    def start(self, *lines):
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": True})
        self.pair = [self.p.create_manual(self.ctx, supplier_id=self.sup) for _ in range(2)]
        self.ids = [[self.do(iid, self.p.add_line, {"item_id": self.item, "unit_net_price": BOX_NET, "batch_no": "B1",
                                                   "expiry_date": "12/2029", **f})["lines"][-1]["id"] for f in lines]
                    for iid in self.pair]

    def do(self, iid, action, *args, **more):
        return action(self.ctx, iid, *args, self.p.get(self.ctx, iid)["invoice"]["version"], **more)

    def press(self, line=None):
        self.do(self.pair[1], self.p.apply_vat, line_id=None if line is None else self.ids[1][line])

    def undo(self):
        self.do(self.pair[1], self.p.undo_vat)

    def switch(self, on):
        entry_settings.save_vat_button(self.db, self.ctx, {"vat_button": on})

    def each(self, step):
        """The same step on both invoices; the refusal of each, if any."""
        said = []
        for iid, ids in zip(self.pair, self.ids):
            try:
                step(iid, ids)
                said.append(None)
            except DomainError as e:
                said.append(e.code)
        return said

    def edit(self, line, **changes):
        return self.each(lambda iid, ids: self.do(iid, self.p.update_line, ids[line], changes))

    def split(self, line, qty):
        def step(iid, ids):
            ids.append(self.do(iid, self.p.split_line, ids[line], qty, "11/2029", "B2")["lines"][-1]["id"])
        return self.each(step)

    def merge(self, kept, gone):
        def step(iid, ids):
            for n in (kept, gone):
                self.do(iid, self.p.update_line, ids[n], {"expiry_date": "12/2029", "batch_no": "B1"})
            self.do(iid, self.p.merge_lines, ids[kept], ids[gone])
            ids.pop(gone)
        return self.each(step)

    def figures(self, n):
        d = self.p.get(self.ctx, self.pair[n])
        rows = [self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=?", (i,)) for i in self.ids[n]]
        return {"lines": [(r["qty"], r["tax_amount"], r["unit_tax_milli"], validation.line_amount(dict(r), draft=True)) for r in rows],
                "due": d["invoice"]["computed_total"],
                "refused": sorted({i["code"] for i in d["issues"] if i["level"] == "error"})}

    def same(self, after=(100, 1)):
        never, undone = self.figures(0), self.figures(1)
        self.assertEqual(undone, never)
        for qty in after:
            for n in range(len(self.ids[0])):
                self.edit(n, qty=qty)
            self.assertEqual(self.figures(1), self.figures(0), f"{qty} boxes typed after the undo")
        return never


class TestUndoIsAsIfNeverPressed(Twice):
    def test_a_total_typed_after_the_press_then_a_merge_and_a_split(self):
        for gone, kept in ((1, 0), (0, 1)):
            with self.subTest(kept=kept):
                self.start({"qty": 4}, {"qty": 4, "tax_amount": FOUR_TAX})
                self.press(1)
                self.edit(1, line_total=102094)
                self.merge(kept, gone)
                self.undo()
                self.assertEqual(self.same()["due"], 191650)             # it was posted at 2,041.88
        self.start({"qty": 4, "tax_amount": FOUR_TAX})
        self.press()
        self.edit(0, line_total=102094)
        self.split(0, 1)
        self.undo()
        self.assertEqual([tax for _, tax, *_ in self.same()["lines"]], [FOUR_TAX - 3135, 3135])

    def test_a_merge_does_not_lose_the_refusal_of_a_paper_total(self):
        for lines in (({"qty": 4}, PAPER), (PAPER, {"qty": 4})):
            for then_split in (False, True):
                with self.subTest(lines=lines, then_split=then_split):
                    self.start(*lines)
                    self.press()
                    self.merge(0, 1)
                    if then_split:
                        self.split(0, 1)
                    self.undo()
                    got = self.same()
                    self.assertEqual((got["due"], got["refused"]), (140603, ["line_total_mismatch"]))    # it passed at 1,343.34

    def test_a_quantity_changed_while_the_button_was_open_keeps_its_tax_when_it_closes(self):
        for last in (6, 8):                       # and a change after it closed leaves the tax as it was typed
            with self.subTest(last=last):
                self.start({"qty": 4, "tax_amount": FOUR_TAX})
                self.press()
                self.edit(0, qty=6)
                self.switch(False)
                if last != 6:
                    self.edit(0, qty=last)
                self.undo()
                self.assertEqual(self.same()["lines"][0][:2], (last, 18807))

    def test_the_typed_tax_comes_back_to_the_piaster(self):
        self.start({"qty": 100, "unit_net_price": 1234, "tax_amount": 17276})
        self.press()
        self.edit(0, qty=3)
        self.undo()
        self.same(after=(100,))
        self.assertEqual(self.figures(1)["lines"][0][1], 17276)

    def test_a_line_whose_quantity_was_emptied_has_no_total(self):
        self.start({"qty": 1, "tax_amount": 3135})
        self.press()
        self.edit(0, qty=None)
        self.undo()
        self.assertIsNone(self.same()["due"])

    def test_steps_in_any_order(self):
        """Sixty random invoices of one to three lines, one to six steps each, the same ones on every run."""
        rnd, compared = random.Random(903), 0
        taxes = (None, None, 3135, 6269, FOUR_TAX, 999)
        for n in range(60):
            qty = lambda: rnd.choice((1, 2, 3, 4, 7, 12))                       # noqa: E731
            lines = [{k: v for k, v in (("qty", qty()), ("tax_amount", rnd.choice(taxes)),
                                        ("line_total", rnd.choice((None, None, 44778, 51047, 89556)))) if v is not None}
                     for _ in range(rnd.randint(1, 3))]
            at = rnd.randint(0, 2)
            self.start(*lines)
            done, on, fair = [], True, True
            for i in range(at + rnd.randint(1, 4)):
                k, many = rnd.random(), len(self.ids[0])
                if i == at:
                    try:
                        self.press()
                    except DomainError:           # every quantity is empty: there is nothing to press
                        fair = False
                        break
                if k < .35:
                    step = ("edit", rnd.randrange(many), rnd.choice((1, 2, 5, 9, None)))
                    said = self.edit(step[1], qty=step[2])
                elif k < .45:
                    step = ("net", rnd.randrange(many), rnd.choice((BOX_NET, 10000)))
                    said = self.edit(step[1], unit_net_price=step[2])
                elif k < .65:
                    step = ("split", rnd.randrange(many), rnd.choice((1, 2)))
                    said = self.split(*step[1:])
                elif k < .93 and many > 1:
                    step = ("merge", *rnd.sample(range(many), 2))
                    said = self.merge(*step[1:])
                elif i >= at:
                    on = not on
                    step, said = ("switch", on), [None, None]
                    self.switch(on)
                else:
                    continue
                done.append(step)
                if said[0] != said[1]:            # a line the tax made right may be split, and its twin may not
                    fair = False
                    break
            if fair:
                with self.subTest(lines=lines, pressed_before_step=at, steps=done):
                    self.undo()
                    self.same(after=(5,))
                    compared += 1
        self.assertGreater(compared, 45)
