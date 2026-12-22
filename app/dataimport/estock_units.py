"""Which unit an E-Stock sale line was sold in.

A sale line's `amount` counts the unit that was SOLD, at that unit's price: three sachets of a 24-sachet box are
amount 3 at 12.00, not three boxes. The order's demand read the amount as boxes, so every strip sold on E-Stock
counted as a whole box (checked on the pharmacy's own history, 22/12/2026: 4,904 of 8,085 lines were small units,
and the demand came out twice what had been bought in the same months). Stock and purchase amounts are in boxes.

So: boxes = amount / how many of the sold unit make one box (1 for a box, 24 for that sachet).

The line keeps that number in `sale_unit_change`, but nothing in E-Stock says which way it counts: sold units in a
box, or smallest units in the sold unit. The archive answers it itself. The price tells the unit plainly on most
lines (a strip costs a strip); the reading of the column that agrees with those lines is used for all of them. If
neither reading agrees, or an archive has too few such lines to say, each line's own price decides.
"""
from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from fractions import Fraction

PER_BOX, SMALLEST = "per_box", "smallest"      # what sale_unit_change counts
CLEAR = 0.15              # said plainly: the price or the cost is within about 15% of a whole box's at this unit,
APART = 0.40              # and at any other unit of the item both are at least half as far off again
VOTES, SHARE = 20, 0.9    # clear lines needed before the column is believed, and the share that must agree
SAMPLE = 5000             # the newest lines: the nearest to the item card's present price


def number(v) -> Decimal:
    try:
        d = Decimal(str(v).strip()) if v not in (None, "") else Decimal(0)
    except InvalidOperation:
        return Decimal(0)
    return d if d.is_finite() else Decimal(0)


def ident(v) -> str:
    """E-Stock ids as ids: 1 = 1.0."""
    s = str(v or "").strip()
    d = number(s)
    return str(int(d)) if d and d == d.to_integral_value() else s


def _factor(v) -> int | None:
    d = number(v)
    return int(d) if d >= 1 and d == d.to_integral_value() else None


def _nearest(units: tuple[int, ...], box: Decimal, cost: Decimal, price: Decimal, paid: Decimal) -> tuple[int, bool]:
    """(the unit whose price and cost come nearest to a whole box's, whether they say it plainly). Two witnesses, as
    a line may be sold at cost or before a price rise: the better one leads, the other breaks a tie."""
    far = []
    for n in units:
        gaps = [abs(math.log(float(of_line) * n / float(of_box)))
                for of_line, of_box in ((price, box), (paid, cost)) if of_line > 0 and of_box > 0]
        if gaps:
            far.append((min(gaps), max(gaps), n))
    if not far:
        return 1, False
    best = min(far, key=lambda x: (x[0] + x[1] / 4, x[2]))
    return best[2], best[0] <= CLEAR and all(x[0] - best[0] >= APART for x in far if x is not best)


class SoldUnits:
    """The archive's own answer, read once: `per_box` finds a line's unit, `boxes` turns its amount into boxes."""

    def __init__(self, a, *, only: set[str] | None = None):
        """a: estock_history._Arch. only: the products needed (a return of one invoice), None for all."""
        self.items: dict[str, tuple[tuple[int, ...], Decimal, Decimal]] = {}
        self.reading: str | None = None
        self.clear = self.agree = 0
        self._known: dict[tuple, tuple[int, bool]] = {}      # an archive repeats itself: one item, one price,
        self._boxes: dict[tuple, Fraction] = {}              # one amount, on thousands of lines
        if not a.has("Products"):
            return
        c = lambda n: a.col("Products", n)   # noqa: E731 - a missing column reads NULL
        table, extra, params = a.lines()
        votes = []
        if a.has(table) and a.col(table, "sale_unit_change", "l") != "NULL":
            ln = lambda n: a.col(table, n, "l")   # noqa: E731
            votes = a.rows(f'SELECT {ln("product_id")} pid, {ln("sale_unit_change")} f, {ln("sell_price")} sp,'
                           f' {ln("buy_price")} bp FROM "e_{table}" l WHERE {ln("sale_unit_change")} IS NOT NULL{extra}'
                           f' ORDER BY l.rowid DESC LIMIT {SAMPLE}', params)
        need = None if only is None else {ident(p) for p in only} | {ident(r["pid"]) for r in votes}
        for r in a.rows(f'SELECT {c("product_id")} pid, {c("product_unit1_2")} f2, {c("product_unit1_3")} f3,'
                        f' {c("sell_price")} sp, {c("buy_price")} bp FROM "e_Products"'):
            pid = ident(r["pid"])
            if need is None or pid in need:
                self.items[pid] = (tuple(sorted({1, *(f for f in (_factor(r["f2"]), _factor(r["f3"])) if f)})),
                                   number(r["sp"]), number(r["bp"]))
        self._read_column(votes)

    def _read_column(self, votes) -> None:
        said = {PER_BOX: 0, SMALLEST: 0}
        for r in votes:
            it, f = self.items.get(ident(r["pid"])), _factor(r["f"])
            if not it or not f or len(it[0]) == 1:
                continue
            n, plain = _nearest(*it, number(r["sp"]), number(r["bp"]))
            if not plain:
                continue
            self.clear += 1
            said[PER_BOX] += f == n
            said[SMALLEST] += f * n == it[0][-1]
        best = max(said, key=said.get)
        if self.clear >= VOTES and said[best] >= SHARE * self.clear and said[PER_BOX] != said[SMALLEST]:
            self.reading, self.agree = best, said[best]

    def per_box(self, pid, factor, price, paid) -> tuple[int, bool]:
        """(how many of the sold unit make one box, whether that is known rather than the nearest guess)."""
        key = (pid, factor, price, paid)
        if key not in self._known:
            self._known[key] = self._per_box(*key)
        return self._known[key]

    def _per_box(self, pid, factor, price, paid) -> tuple[int, bool]:
        units, box, cost = self.items.get(ident(pid), ((1,), Decimal(0), Decimal(0)))
        f = _factor(factor)
        if f and self.reading == PER_BOX:
            return f, True
        if f and self.reading == SMALLEST and units[-1] % f == 0:
            return units[-1] // f, True
        if len(units) == 1:
            return 1, True
        return _nearest(units, box, cost, number(price), number(paid))

    def boxes(self, amount, per_box: int) -> Fraction:
        key = (amount, per_box)
        if key not in self._boxes:
            self._boxes[key] = Fraction(number(amount)) / per_box
        return self._boxes[key]

    def back_boxes(self, amount, pid, factor, per_box: int) -> Fraction:
        """What came back, in boxes: in the unit the return was written in (`back_unit_change`) when the column can
        be read, else in the unit its sale line was sold in."""
        if self.reading and _factor(factor):
            n, known = self.per_box(pid, factor, None, None)
            per_box = n if known else per_box
        return self.boxes(amount, per_box)

    def said(self) -> dict:
        """For the plan's own answer: which reading the archive gave, on how many clear lines."""
        return {"reading": self.reading or "price", "clear": self.clear, "agree": self.agree}
