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

An item whose old card knew one unit only has 1 in that column on every line, a strip's and a box's alike: there the
column says nothing. Once the program's card says how many units the box has (its pack corrected, or decided at the
move), `cards_now` lets the line's own price say which of the two was sold: prices only rise, so a unit was never sold
for more than it costs today, and a line above that sold the box, at an older price or with a discount.

What came back is written in a unit of its own (24 sachets sold, the whole box returned as 1): `invoice` is the one
place that reads the lines of an invoice with their returns, for the order's demand, a return and a contract's claim.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from typing import NamedTuple

PER_BOX, SMALLEST = "per_box", "smallest"      # what sale_unit_change counts
CLEAR = Decimal("1.16")   # said plainly: at this unit the price or the cost makes a whole box's, 16% more or less,
APART = Decimal("1.5")    # and at any other unit of the item both are at least half as far off again
DISCOUNTED = Decimal(2)   # a return's price beside its own sale's: the same day's price, down to half of it
VOTES, SHARE = 20, 0.9    # clear lines needed before the column is believed, and the share that must agree
PROOF = 5                 # lines of whole boxes, and of smaller units, that must agree: a column that always says the
                          # same thing fits one of the two whatever the number of its lines
SAMPLE = 5000             # the newest lines: the nearest to the item card's present price

COLUMNS = ("product_id", "amount", "sale_unit_change", "sell_price", "buy_price",      # what `invoice` reads of a line
           "back_amount", "back_unit_change", "back_price")                            # (a return: the first, these three)


def as_text(amount: Fraction, places: int = 2) -> str:
    """An amount for a person to read: 3, 0.5, 1.33."""
    text = f"{(Decimal(amount.numerator) / amount.denominator).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP):f}"
    return text.rstrip("0").rstrip(".")


class Line(NamedTuple):
    """One line of an old invoice, in boxes."""
    per_box: int          # how many of the unit it was sold in make one box
    known: bool           # the archive says so; otherwise it is the nearest guess, good for a sum and not for a refund
    sold: Fraction
    back: Fraction        # what the line itself says came back
    more: Fraction        # what the return documents hold beyond that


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


def _nearest(units: tuple[int, ...], box: Decimal, cost: Decimal, price: Decimal, paid: Decimal,
             clear: Decimal = CLEAR) -> tuple[int, bool]:
    """(the unit whose price and cost come nearest to a whole box's, whether they say it plainly). Two witnesses, as
    a line may be sold at cost or before a price rise: the better one leads, the other breaks a tie."""
    far = []
    for n in units:
        off = sorted(max(whole, of_box) / min(whole, of_box)              # how many times too much or too little
                     for whole, of_box in ((price * n, box), (paid * n, cost)) if whole > 0 and of_box > 0)
        if off:
            far.append((off[0], off[-1], n))
    if not far:
        return 1, False
    best = min(far, key=lambda x: (x[0] ** 4 * x[1], x[2]))
    return best[2], best[0] <= clear and all(x[0] >= APART * best[0] for x in far if x is not best)


class SoldUnits:
    """The archive's own answer, read once: `per_box` finds a line's unit, `boxes` turns its amount into boxes."""

    def __init__(self, a, *, only: set[str] | None = None):
        """a: estock_history._Arch. only: the products needed (a return of one invoice), None for all."""
        self.items: dict[str, tuple[tuple[int, ...], Decimal, Decimal]] = {}
        self.reading: str | None = None
        self.clear = self.agree = 0
        self._one_unit: set[str] = set()                     # cards_now(): items whose column says 1 whatever was sold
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
        said, seen = defaultdict(int), {False: 0, True: 0}       # by: is it a small unit?
        for r in votes:
            it, f = self.items.get(ident(r["pid"])), _factor(r["f"])
            if not it or not f or len(it[0]) == 1:
                continue
            n, plain = _nearest(*it, number(r["sp"]), number(r["bp"]))
            if not plain:
                continue
            self.clear += 1
            seen[n > 1] += 1
            for reading, agrees in ((PER_BOX, f == n), (SMALLEST, f * n == it[0][-1])):
                said[reading, n > 1] += agrees
        for reading in (PER_BOX, SMALLEST):
            if self.clear >= VOTES and all(said[reading, small] >= max(PROOF, SHARE * seen[small]) for small in seen):
                self.reading, self.agree = reading, said[reading, False] + said[reading, True]

    def cards_now(self, pack_of) -> None:
        """`pack_of(product)`: the pack the program's card has today. It is asked for the items the old card knew as one unit."""
        for pid, (units, box, cost) in self.items.items():
            if units == (1,) and (pack := pack_of(pid)) > 1:
                self.items[pid] = (1, pack), box, cost
                self._one_unit.add(pid)

    def _column(self, pid: str, factor) -> int | None:
        f = _factor(factor)
        return None if f == 1 and pid in self._one_unit else f

    def per_box(self, pid, factor, price, paid) -> tuple[int, bool]:
        """(how many of the sold unit make one box, whether that is known rather than the nearest guess)."""
        key = (pid, factor, price, paid)
        if key not in self._known:
            self._known[key] = self._per_box(*key)
        return self._known[key]

    def _per_box(self, pid, factor, price, paid) -> tuple[int, bool]:
        units, box, cost = self.items.get(ident(pid), ((1,), Decimal(0), Decimal(0)))
        f = self._column(ident(pid), factor)
        if f is None and ident(pid) in self._one_unit:
            return self._unit_or_box(units[-1], box, cost, number(price), number(paid))
        if f and self.reading == PER_BOX:
            # a unit the card does not have is the line's best word, and known only when the price agrees (Codex on 913)
            return f, f in units or _nearest((f,), box, cost, number(price), number(paid))[1]
        n, plain = _nearest(units, box, cost, number(price), number(paid)) if len(units) > 1 else (1, True)
        if f and self.reading == SMALLEST and units[-1] % f == 0 and units[-1] // f in units:
            # counted on the item's card as it is today: a price that plainly says another unit means it has changed since
            return units[-1] // f, units[-1] // f == n or not plain
        return n, plain

    @staticmethod
    def _unit_or_box(pack: int, box: Decimal, cost: Decimal, price: Decimal, paid: Decimal) -> tuple[int, bool]:
        """cards_now(): (today's unit when the line's price is no more than one costs today, else the box's 1; whether that is
        known). The cost on the line, when there is one, must be nearer a unit's cost than a whole box's: a box sold at a
        fraction of its price still cost a box. Known: a unit by both its price and its cost, or a price plainly a unit's; a box
        when its price or its cost is nearer a whole box's than a half's. A strip of 10 on a card that counts tablets is neither."""
        by_price = price * pack <= CLEAR * box if price > 0 and box > 0 else None
        by_cost = paid * paid * pack <= cost * cost if paid > 0 and cost > 0 else None
        if by_price is not False and by_cost is not False and (by_price or by_cost):
            return pack, bool(by_price) and (bool(by_cost) or box <= CLEAR * price * pack)
        return 1, (by_price is not None and 2 * price * price > box * box) or (by_cost is not None and 2 * paid * paid > cost * cost)

    def boxes(self, amount, per_box: int) -> Fraction:
        key = (amount, per_box)
        if key not in self._boxes:
            self._boxes[key] = Fraction(number(amount)) / per_box
        return self._boxes[key]

    def invoice(self, lines: list, docs: list) -> list[Line]:
        """The lines of one invoice (E-Stock's column names) with what came back. The return documents name the
        product, not the line: what they hold beyond the lines' own back_amount is spread over that product's lines
        in order, once (#346 review), never on each line."""
        sold = [self.per_box(ident(r["product_id"]), r["sale_unit_change"], r["sell_price"], r["buy_price"]) for r in lines]
        boxes = [self.boxes(r["amount"], n) for r, (n, _) in zip(lines, sold)]
        of: dict[str, list] = defaultdict(list)
        for i, r in enumerate(lines):
            of[ident(r["product_id"])].append(i)
        back = [self._back(r, r, n, boxes[i], (1, number(r["back_amount"]))) for i, (r, (n, _)) in enumerate(zip(lines, sold))]
        more, sure = [Fraction(0)] * len(lines), [known for _, known in back]
        for pid, at in of.items():
            dearest = max(at, key=lambda i: number(lines[i]["sell_price"]) * sold[i][0])         # a free box says no price
            whole = sum(boxes[i] for i in at)
            said = [self._back(d, lines[dearest], sold[dearest][0], whole, (number(d["back_amount"]),))
                    for d in docs if ident(d["product_id"]) == pid]
            rest = sum(q for q, _ in said) - sum(back[i][0] for i in at)
            for i in at:
                more[i] = max(Fraction(0), min(rest, boxes[i] - back[i][0]))
                rest -= more[i]
                sure[i] = sure[i] and all(known for _, known in said)
        return [Line(n, known and sure[i], boxes[i], back[i][0], more[i]) for i, (n, known) in enumerate(sold)]

    def _back(self, r, line, sold_in: int, sold: Fraction, per: tuple) -> tuple[Fraction, bool]:
        """(the boxes that came back, whether their unit is known). The return's own column says the unit, when its money
        does not contradict it; else it is the unit that gives back no more than was sold, at the price it was sold at;
        else the sale's, as a guess.
        per: how many units its back_price may be for. A document keeps the money of all that came back (each of the 21 of
        more than one, of 134 read from the pharmacy's history on 22/12/2026: 2 strips at 23.00 are 46.00); what the
        column holds on a sale line is not checked yet."""
        if number(r["back_amount"]) <= 0:
            return Fraction(0), True
        amount, pid = r["back_amount"], ident(line["product_id"])
        n, known = self.per_box(pid, r["back_unit_change"], None, None) if self.reading and self._column(pid, r["back_unit_change"]) \
            else (sold_in, False)
        units = {*self.items.get(pid, ((1,),))[0], sold_in, n}                # n: a unit the card may have lost since
        fit = tuple(u for u in sorted(units) if self.boxes(amount, u) <= sold)
        price, whole = number(r["back_price"]), number(line["sell_price"]) * sold_in
        told = {u for u, plain in (_nearest(fit, whole, Decimal(0), price / q, Decimal(0), DISCOUNTED) for q in per) if plain} \
            if fit and price > 0 and whole > 0 else set()
        if known:                                          # written, unless the money plainly says another unit
            return self.boxes(amount, n), n in fit and (not told or n in told)
        for only in (told, fit):
            if len(only) == 1:
                return self.boxes(amount, *only), True
        return self.boxes(amount, n), False

    def said(self) -> dict:
        """For the plan's own answer: which reading the archive gave, on how many clear lines."""
        return {"reading": self.reading or "price", "clear": self.clear, "agree": self.agree}
