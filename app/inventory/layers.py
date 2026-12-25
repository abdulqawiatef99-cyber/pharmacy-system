"""The cost of the box that left, by layers (owner 23/12/2026; docs/DECISIONS.md ADR-032).

It ships switched off, and off means off: no row is written here and none is read, every figure is the moving average's.

A layer is one arrival of units on one of the pharmacy's own lots, at the cost of its own purchase invoice (or of the old
program's stock row). It is never changed. What leaves a lot takes its units from the lot's layers, the first that arrived
first, and each layer it took from is one row of `cost_takes` with the cost the units left at. What comes back goes to the
layers it had left, the last taken first, as rows below zero.

The stock ledger stays the truth and is never touched: `fill()` makes both tables again from `stock_movements`, by the very
rules (`_move`) that keep them movement by movement. `inventory.service.post_movement` is the only caller that keeps them.

The switch is the owner's alone. Pressed, the layers are filled at once and kept from then on, still unread; they are read
from the first day of the next month, so that no month (and no monthly claim) is costed two ways. Closing waits for the
first day of a month too.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import NamedTuple

from ..core import audit, clock
from ..core.errors import Forbidden, ValidationFailed
from ..core.permissions import Context
from ..db import Database

KEY = "cost_per_lot"
OFF, KEPT, ON = "off", "kept", "on"                       # not written; written and not read yet; read
INVOICE, OLD, ESTIMATE = "invoice", "old", "estimate"     # where a layer's cost is from
COST_Q = Decimal("0.000001")
PACK_FIX = "pack_fix"
MERGE = "item_merge"                                      # two cards of one item made one (catalog/merge_items.py)
_BEGUN = "settings.cost_per_lot_begun"


# ------------------------------------------------------------------------------------------------------------ the switch
def setting(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        v = json.loads(r["value"]) if r else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def state_of(s: dict) -> str:
    if not s.get("from"):
        return OFF
    day = clock.local_today().isoformat()
    if day < s["from"]:
        return KEPT
    return OFF if s.get("until") and day >= s["until"] else ON


def state(db: Database, org_id: str) -> str:
    return state_of(setting(db, org_id))


def on(db: Database, org_id: str) -> bool:
    """Is the cost of a unit its own layer's today, and not the average?"""
    return state(db, org_id) == ON


def next_month(day: date) -> date:
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def status(db: Database, org_id: str) -> dict:
    s = setting(db, org_id)
    return {"state": state_of(s), "from": s.get("from"), "until": s.get("until")}


def choose(db: Database, ctx: Context, wanted: bool) -> dict:
    """The owner's switch. Opening it fills the layers from the ledger now and reads them from the first day of the next
    month; closing it before that day drops the choice, and after it the average comes back on the first day of a month."""
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden("فتح وإغلاق «التكلفة: كل علبة بخصمها» للمالك فقط", code="owner_only")
    if not isinstance(wanted, bool):
        raise ValidationFailed("اختر فتح الميزة أو إغلاقها", code="switch_invalid")
    with db.transaction():
        before = setting(db, ctx.org_id)
        now, first = state_of(before), next_month(clock.local_today()).isoformat()
        after, made = dict(before), None
        if wanted and now == OFF:
            made = fill(db, ctx.org_id)
            after = {"from": first}
        elif wanted:
            after.pop("until", None)
        elif now == KEPT:
            after = {}
        elif now == ON and not before.get("until"):
            after["until"] = first
        if after != before:
            _save(db, ctx.org_id, after)
            audit.record(db, ctx, "settings.cost_per_lot", "organization", ctx.org_id, before=before or None,
                         after={**after, **(made or {})})
    return status(db, ctx.org_id)


def _save(db: Database, org_id: str, value: dict) -> None:
    db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
               " DO UPDATE SET value=excluded.value", (org_id, KEY, json.dumps(value)))


def begin(db: Database, org_id: str, set_average) -> None:
    """The first movement of the first month. `item_costs.avg_cost` becomes the mean of the boxes on the shelf, each at its
    own cost, for every item at once: from here on whoever multiplies a quantity by it has what the layers say. The step
    the shelf's worth takes that day is written in the audit, and in no month's profit."""
    moved, items = {"average": Decimal(0), "layers": Decimal(0)}, 0
    old = {(r["branch_id"], r["item_id"]): Decimal(r["avg_cost"]) for r in db.all(
        "SELECT branch_id, item_id, avg_cost FROM item_costs WHERE org_id=?", (org_id,))}
    shelf: dict[tuple[str, str], list] = {}
    for r in db.all("SELECT branch_id, item_id, qty_left, unit_cost FROM cost_layers WHERE org_id=? AND qty_left>0"
                    " AND unit_cost IS NOT NULL", (org_id,)):
        e = shelf.setdefault((r["branch_id"], r["item_id"]), [0, Decimal(0)])
        e[0] += r["qty_left"]
        e[1] += Decimal(r["unit_cost"]) * r["qty_left"]
    for (branch, item), (units, value) in shelf.items():
        items += 1
        moved["layers"] += value
        moved["average"] += old.get((branch, item), Decimal(0)) * units
        set_average(branch, item, value / units)
    day, last = clock.local_today().isoformat(), db.one(
        "SELECT id FROM stock_movements WHERE org_id=? ORDER BY rowid DESC LIMIT 1", (org_id,))
    _save(db, org_id, {**setting(db, org_id), "begun": day})
    audit.record(db, Context(user_id="system", org_id=org_id, branch_id=None), _BEGUN, "organization", org_id,
                 after={"day": day, "items": items, "last_movement": last and last["id"], **{k: str(v) for k, v in moved.items()}})


def first_day(db: Database, org_id: str) -> dict | None:
    """What the change of way moved the shelf by, in no month's profit (EGP, exact), so that every piaster has a place: `step` on
    the first day, and `back` since then, by the boxes of older invoices that came back: the profit gets back the average they
    were charged, the shelf their own cost. None before the first day."""
    r = db.one("SELECT after_json FROM audit_log WHERE org_id=? AND action=? ORDER BY seq DESC LIMIT 1", (org_id, _BEGUN))
    if not r:
        return None
    said, back = json.loads(r["after_json"]), Decimal(0)
    for t in db.all("SELECT t.qty, t.unit_cost own, m.unit_cost charged FROM stock_movements m JOIN cost_takes t ON t.movement_id=m.id"
                    " WHERE m.org_id=? AND m.movement_type='sale_return' AND m.unit_cost IS NOT NULL AND t.unit_cost IS NOT NULL"
                    " AND m.rowid>coalesce((SELECT rowid FROM stock_movements WHERE id=?),0)", (org_id, said["last_movement"])):
        back += (Decimal(t["own"]) - Decimal(t["charged"])) * -t["qty"]
    return {"day": said["day"], "step": Decimal(said["layers"]) - Decimal(said["average"]), "back": back}


# ------------------------------------------------------------------------------------------------------------- the rules
class Move(NamedTuple):
    qty: int
    kind: str
    ref_type: str
    ref_id: str | None
    line: str | None            # the sale's line, for a return
    bought_on: str | None       # the purchase line a cancel or a return to the supplier names
    cost: Decimal | None        # the cost the movement carries
    average: Decimal | None     # the item's average at that moment: what units with no cost of their own leave at
    each: tuple = ()            # a sale read again, whose units did not all leave at one cost: [(units, EGP a unit)] in their order

    def leaves_at(self, gone: int) -> Decimal | None:
        """What a unit with no cost of its own left at, when `gone` units of this movement went before it."""
        for n, cost in self.each:
            if gone < n:
                return cost
            gone -= n
        return self.average


class Layer:
    __slots__ = ("id", "movement", "qty", "left", "cost", "basis")

    def __init__(self, qty: int, left: int, cost: Decimal | None, basis: str, id: int | None = None,
                 movement: str | None = None):
        self.id, self.movement, self.qty, self.left, self.cost, self.basis = id, movement, qty, left, cost, basis


class Take(NamedTuple):
    layer: Layer
    qty: int                    # units that left the layer; below zero: came back to it
    cost: Decimal | None
    estimated: bool


class _Lot:
    """One lot as the rules see it. What a movement makes and takes is gathered in `made` and `took`."""

    def __init__(self):
        self.made: list[Layer] = []
        self.took: list[Take] = []

    def open(self) -> list[Layer]:
        raise NotImplementedError

    def named(self, m: Move) -> list[Layer]:
        """The open layer of the purchase line this movement names."""
        raise NotImplementedError

    def out_of(self, m: Move) -> list[Take]:
        """What the sale this movement brings back still has out, the last taken first."""
        raise NotImplementedError

    def last_cost(self) -> Decimal | None:
        """The newest cost known on this lot, of a layer that is still open or not."""
        raise NotImplementedError

    def add(self, qty: int, cost: Decimal | None, basis: str) -> Layer:
        layer = Layer(qty, qty, _q(cost), basis if cost is not None else ESTIMATE)
        self.made.append(layer)
        return layer

    def take(self, layer: Layer, qty: int, m: Move) -> None:
        cost = layer.cost if layer.cost is not None else _q(m.leaves_at(sum(t.qty for t in self.took)))
        layer.left -= qty
        self.took.append(Take(layer, qty, cost, layer.basis == ESTIMATE))

    def back(self, t: Take, qty: int) -> None:
        t.layer.left += qty
        self.took.append(Take(t.layer, -qty, t.cost, t.estimated))


def _q(cost: Decimal | None) -> Decimal | None:
    return None if cost is None else cost.quantize(COST_Q, ROUND_HALF_UP)


def _move(lot: _Lot, m: Move) -> None:
    """One stock movement on one lot. The one place where a rule of the cost is written."""
    n = m.qty
    if m.ref_type == PACK_FIX:
        _repack(lot, m)
        return
    if n > 0:
        if m.kind == "sale_return" and m.ref_type in ("sale", "sale_void"):
            for t in lot.out_of(m):
                k = min(n, t.qty)
                lot.back(t, k)
                n -= k
                if not n:
                    return
            lot.add(n, m.cost if m.cost is not None else lot.last_cost(), ESTIMATE)       # units no layer knows of
        elif m.kind == "purchase":
            lot.add(n, m.cost, INVOICE)
        elif m.kind == "opening" or m.ref_type == "estock_sale_return":                    # the old program's own price
            lot.add(n, m.cost, OLD)
        elif m.ref_type == MERGE:                                  # from the item's other card, arrival by arrival (`parts`), each as it was
            lot.add(n, m.cost, m.line or ESTIMATE)
        else:                                                                             # found on the shelf
            last = lot.last_cost()
            lot.add(n, last if last is not None else m.cost, ESTIMATE)
        return
    n = -n
    for layer in [*lot.named(m), *lot.open()]:
        k = min(n, layer.left)
        if k > 0:
            lot.take(layer, k, m)
            n -= k
        if not n:
            return
    # never on a sound database: the lot holds more units than its layers. A sale is not stopped for it: `problems()` says it
    last = lot.last_cost()
    lot.take(lot.add(n, last if last is not None else m.average, ESTIMATE), n, m)


def _repack(lot: _Lot, m: Move) -> None:
    """A corrected pack: the same boxes counted in other units. Every open layer is closed and opened again in the new
    units, its worth kept; a new unit made of the ends of two layers costs what its two parts cost."""
    old = lot.open()
    before = sum(l.left for l in old)
    after = before + m.qty
    if before <= 0 or after <= 0:
        return
    need = Fraction(before, after)                       # old units in one new unit
    held: list[tuple[Fraction, Layer]] = []              # parts of a new unit that is not whole yet

    def flush():
        known = [(q, l) for q, l in held if l.cost is not None]
        worth = sum((Fraction(l.cost) * q for q, l in known), Fraction(0))
        units = sum((q for q, _ in known), Fraction(0))
        basis = {l.basis for _, l in held}
        lot.add(1, _exact(worth / units * need) if units else None, basis.pop() if len(basis) == 1 else ESTIMATE)
        held.clear()

    for l in old:
        left = Fraction(l.left)
        lot.take(l, l.left, m)
        if held:
            part = min(left, need - sum(q for q, _ in held))
            held.append((part, l))
            left -= part
            if sum(q for q, _ in held) == need:
                flush()
        whole = left // need
        if whole:
            lot.add(int(whole), _exact(Fraction(l.cost) * need) if l.cost is not None else None, l.basis)
            left -= whole * need
        if left:
            held.append((left, l))


def _exact(v: Fraction) -> Decimal:
    return (Decimal(v.numerator) / v.denominator).quantize(COST_Q, ROUND_HALF_UP)


# ------------------------------------------------------------------------------------------------- movement by movement
class _Stored(_Lot):
    """A lot read from the tables, only as far as the movement needs."""

    def __init__(self, db: Database, org_id: str, branch_id: str, item_id: str, batch_key: str):
        super().__init__()
        self.db, self.key, self._seen = db, (org_id, branch_id, item_id, batch_key), {}

    def _layer(self, r) -> Layer:
        if r["id"] not in self._seen:
            self._seen[r["id"]] = Layer(r["qty"], r["qty_left"], _dec(r["unit_cost"]), r["basis"], r["id"])
        return self._seen[r["id"]]

    def open(self):
        return [self._layer(r) for r in self.db.all(
            "SELECT id, qty, qty_left, unit_cost, basis FROM cost_layers WHERE org_id=? AND branch_id=? AND item_id=?"
            " AND batch_key=? AND qty_left>0 ORDER BY id", self.key)]

    def named(self, m):
        if m.ref_type == MERGE:                          # taken back: what this very merge had brought, before the lot's own
            return [self._layer(r) for r in self.db.all(
                "SELECT l.id, l.qty, l.qty_left, l.unit_cost, l.basis FROM stock_movements s JOIN cost_layers l ON l.movement_id=s.id"
                " WHERE s.ref_type=? AND s.ref_id=? AND l.org_id=? AND l.branch_id=? AND l.item_id=? AND l.batch_key=? AND l.qty_left>0"
                " ORDER BY l.id", (MERGE, m.ref_id, *self.key))]
        if m.kind not in ("purchase_reversal", "supplier_return") or not m.bought_on:
            return []
        return [self._layer(r) for r in self.db.all(
            "SELECT l.id, l.qty, l.qty_left, l.unit_cost, l.basis FROM purchase_invoice_lines p JOIN stock_movements s"
            " ON s.ref_type='purchase_invoice' AND s.ref_id=p.invoice_id AND s.ref_line_id=p.id AND s.movement_type='purchase'"
            " JOIN cost_layers l ON l.movement_id=s.id WHERE p.id=? AND l.org_id=? AND l.branch_id=? AND l.item_id=?"
            " AND l.batch_key=? AND l.qty_left>0 ORDER BY l.id", (m.bought_on, *self.key))]

    def out_of(self, m):
        org, branch, item, batch = self.key
        return [Take(self._layer(r), r["still"], _dec(r["left_at"]), bool(r["estimated"])) for r in self.db.all(
            "SELECT l.id, l.qty, l.qty_left, l.unit_cost, l.basis, t.unit_cost left_at, t.estimated, sum(t.qty) still"
            " FROM stock_movements s JOIN cost_takes t ON t.movement_id=s.id JOIN cost_layers l ON l.id=t.layer_id"
            " WHERE s.ref_type IN ('sale','sale_void') AND s.ref_id=? AND s.org_id=? AND s.branch_id=? AND s.item_id=?"
            " AND coalesce(s.batch_id,'')=? AND (? IS NULL OR s.ref_line_id=?)"
            # a layer closed by a corrected pack counted other units: nothing goes back to it
            " AND NOT EXISTS (SELECT 1 FROM cost_takes c JOIN stock_movements f ON f.id=c.movement_id WHERE c.layer_id=l.id"
            "   AND f.ref_type='pack_fix')"
            " GROUP BY l.id, t.unit_cost, t.estimated HAVING sum(t.qty)>0 ORDER BY min(t.id) DESC",
            (m.ref_id, org, branch, item, batch, m.line, m.line))]

    def last_cost(self):
        r = self.db.one("SELECT unit_cost FROM cost_layers WHERE org_id=? AND branch_id=? AND item_id=? AND batch_key=?"
                        " AND unit_cost IS NOT NULL ORDER BY id DESC LIMIT 1", self.key)
        return _dec(r["unit_cost"]) if r else None

    # ---- for post_movement: worked out before the ledger row is written, saved after it
    def unit_cost(self) -> Decimal | None:
        """What a unit of the movement cost, on the whole; None when a part of it is not known."""
        rows = [(t.qty, t.cost) for t in self.took if t.qty > 0] or [(l.qty, l.cost) for l in self.made]
        if not rows or any(c is None for _, c in rows):
            return None
        return sum((c * q for q, c in rows), Decimal(0)) / sum(q for q, _ in rows)

    def save(self, movement_id: str) -> None:
        for l in self.made:
            l.id = self.db.execute(
                "INSERT INTO cost_layers (org_id, branch_id, item_id, batch_key, movement_id, qty, unit_cost, basis, qty_left)"
                " VALUES (?,?,?,?,?,?,?,?,?)", (*self.key, movement_id, l.qty, _text(l.cost), l.basis, l.qty)).lastrowid
        for t in self.took:
            self.db.execute("INSERT INTO cost_takes (org_id, layer_id, movement_id, qty, unit_cost, estimated)"
                            " VALUES (?,?,?,?,?,?)", (self.key[0], t.layer.id, movement_id, t.qty, _text(t.cost), int(t.estimated)))
            self.db.execute("UPDATE cost_layers SET qty_left=qty_left-? WHERE id=? AND org_id=?", (t.qty, t.layer.id, self.key[0]))


def _dec(text) -> Decimal | None:
    return None if text is None else Decimal(text)


def _text(cost: Decimal | None) -> str | None:
    return None if cost is None else str(cost)


def prepare(db: Database, org_id: str, branch_id: str, item_id: str, batch_id: str | None, *, qty: int, kind: str,
            ref_type: str | None, ref_id: str | None, line: str | None, cost: Decimal | None) -> _Stored:
    """What this movement does to the layers of its lot, worked out before it is written."""
    avg = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?", (org_id, branch_id, item_id))
    bought_on = line if kind == "purchase_reversal" else None
    if kind == "supplier_return" and line:
        r = db.one("SELECT l.purchase_line_id FROM supplier_return_lines l JOIN supplier_returns s ON s.id=l.return_id"
                   " WHERE l.id=? AND s.org_id=?", (line, org_id))
        bought_on = r["purchase_line_id"] if r else None
    lot = _Stored(db, org_id, branch_id, item_id, batch_id or "")
    _move(lot, Move(qty, kind, ref_type or "", ref_id, line, bought_on, cost, _dec(avg["avg_cost"]) if avg else None))
    return lot


def parts(db: Database, org_id: str, branch_id: str, item_id: str, batch_id: str | None, qty: int, run: str) -> list[tuple[int, Decimal | None, str]]:
    """The arrivals that `qty` units of a lot would leave from, if the merge `run` moved them now: [(units, EGP a unit, where the cost is from)].
    Each is moved by a movement of its own, so it is on the other card what it was on this one. Nothing is written."""
    lot = prepare(db, org_id, branch_id, item_id, batch_id, qty=-qty, kind="transfer_out", ref_type=MERGE, ref_id=run, line=None, cost=None)
    return [(t.qty, t.layer.cost, t.layer.basis) for t in lot.took]


def would_be(db: Database, org_id: str, branch_id: str, item_id: str, parts: list[tuple[str | None, int]],
             average: Decimal) -> Decimal | None:
    """What these units ([(lot, units)], below zero when they leave) would be worth, EGP, exact and with their sign, if they left the
    lots now or were found on them: by the rule itself, and nothing is written."""
    total = Decimal(0)
    for batch_id, qty in parts:
        lot = prepare(db, org_id, branch_id, item_id, batch_id, qty=qty, kind="adjustment", ref_type=None, ref_id=None, line=None,
                      cost=average)
        part = worth([(t.qty, t.cost) for t in lot.took] or [(l.qty, l.cost) for l in lot.made])
        if part is None:
            return None
        total += part if qty > 0 else -part
    return total


# --------------------------------------------------------------------------------------------------- from the ledger alone
class _Replayed(_Lot):
    """A lot worked out in memory from its first movement on."""

    def __init__(self):
        super().__init__()
        self.layers: list[Layer] = []
        self._first = 0                                  # every layer before it is empty
        self._out: dict[str, list[list]] = {}            # sale -> [line, layer, units still out, cost, estimated]
        self._line: dict[str, Layer] = {}
        self._merged: dict[str, list[Layer]] = {}        # merge -> what it brought here

    def open(self):
        while self._first < len(self.layers) and not self.layers[self._first].left:
            self._first += 1
        return [l for l in self.layers[self._first:] if l.left]

    def named(self, m):
        if m.ref_type == MERGE:
            return [l for l in self._merged.get(m.ref_id, ()) if l.left]
        l = self._line.get(m.bought_on) if m.kind in ("purchase_reversal", "supplier_return") else None
        return [l] if l is not None and l.left else []

    def out_of(self, m):
        return [Take(o[1], o[2], o[3], o[4]) for o in reversed(self._out.get(m.ref_id, ()))
                if o[2] and (m.line is None or o[0] == m.line)]

    def last_cost(self):
        return next((l.cost for l in reversed(self.layers) if l.cost is not None), None)

    def add(self, qty, cost, basis):
        layer = super().add(qty, cost, basis)
        self.layers.append(layer)
        return layer

    def back(self, t, qty):
        super().back(t, qty)
        self._first = 0

    def move(self, m: Move) -> tuple[list[Layer], list[Take]]:
        self.made, self.took = [], []
        _move(self, m)
        if m.ref_type == PACK_FIX:                       # what was taken before it counted other units
            self._out, self._line = {}, {}
        if m.kind == "purchase" and m.line:
            self._line[m.line] = self.made[0]
        if m.ref_type == MERGE and m.qty > 0:
            self._merged.setdefault(m.ref_id, []).extend(self.made)
        if m.ref_type in ("sale", "sale_void"):
            for t in self.took:
                rows = self._out.setdefault(m.ref_id, [])
                if t.qty > 0:
                    rows.append([m.line, t.layer, t.qty, t.cost, t.estimated])
                    continue
                n = -t.qty
                for o in reversed(rows):
                    if o[1] is t.layer and (m.line is None or o[0] == m.line):
                        k = min(n, o[2])
                        o[2] -= k
                        n -= k
        return self.made, self.took


# a pharmacy's own movements, lot by lot, each lot in the order it lived. `charged`: the cost a sale's line was written with
_LEDGER = (
    "SELECT m.id, m.branch_id, m.item_id, coalesce(m.batch_id,'') batch_key, m.qty_delta, m.unit_cost, m.movement_type kind,"
    " m.ref_type, m.ref_id, m.ref_line_id line, m.created_at,"
    " CASE m.movement_type WHEN 'supplier_return' THEN (SELECT s.purchase_line_id FROM supplier_return_lines s"
    "   WHERE s.id=m.ref_line_id) WHEN 'purchase_reversal' THEN m.ref_line_id END bought_on,"
    " CASE WHEN m.movement_type='sale' THEN (SELECT a.unit_cost FROM sale_allocations a WHERE a.sale_line_id=m.ref_line_id"
    "   AND a.batch_id IS m.batch_id ORDER BY a.rowid DESC LIMIT 1) ELSE m.unit_cost END charged"
    " FROM stock_movements m LEFT JOIN batches b ON b.id=m.batch_id WHERE m.org_id=? AND coalesce(b.owner,'pharmacy')='pharmacy'"
    "{only} ORDER BY m.branch_id, m.item_id, coalesce(m.batch_id,''), m.rowid")


def _uneven(db: Database, org_id: str) -> dict[tuple[str, str], tuple]:
    """{(a sale's line, lot): [(units, EGP a unit)]} where the line's units of the lot were written at more than one cost."""
    out: dict[tuple[str, str], list] = {}
    for r in db.all("SELECT a.sale_line_id line, coalesce(a.batch_id,'') lot, a.qty_base, a.unit_cost FROM (SELECT x.sale_line_id, x.batch_id"
                    " FROM sale_lines l CROSS JOIN sale_allocations x ON x.sale_line_id=l.id WHERE l.org_id=? GROUP BY x.sale_line_id, x.batch_id"
                    " HAVING count(*)>1) many JOIN sale_allocations a ON a.sale_line_id=many.sale_line_id AND a.batch_id IS many.batch_id"
                    " ORDER BY a.rowid", (org_id,)):
        out.setdefault((r["line"], r["lot"]), []).append((r["qty_base"], _dec(r["unit_cost"])))
    return {k: tuple(v) for k, v in out.items()}


def replay(db: Database, org_id: str, branch_id: str | None = None):
    """(ledger row, the lot, the layers it made, what it took, the EGP it was written at) for every movement of the pharmacy's own
    lots, from the ledger alone: nothing is written, and the two tables are not read. The last is above zero for what left and
    below it for what came back, and None when a part of it has no cost."""
    only, args = (" AND m.branch_id=?", (org_id, branch_id)) if branch_id else ("", (org_id,))
    key, lot, uneven = None, None, _uneven(db, org_id)
    for r in db.conn.execute(_LEDGER.format(only=only), args):
        if (r["branch_id"], r["item_id"], r["batch_key"]) != key:
            key, lot = (r["branch_id"], r["item_id"], r["batch_key"]), _Replayed()
        charged, each = _dec(r["charged"]), uneven.get((r["line"], r["batch_key"]), ()) if r["kind"] == "sale" else ()
        if sum(n for n, _ in each) != -r["qty_delta"]:
            each = ()
        made, took = lot.move(Move(r["qty_delta"], r["kind"], r["ref_type"] or "", r["ref_id"], r["line"], r["bought_on"],
                                   _dec(r["unit_cost"]), charged, each))
        yield r, lot, made, took, worth(each) if each else None if charged is None else -charged * r["qty_delta"]


def fill(db: Database, org_id: str) -> dict:
    """Empty the two tables for this pharmacy and make them again from the ledger, inside the caller's transaction."""
    # what units with no cost of their own were charged while the layers were read: written nowhere else
    charged: dict[str, list] = {}
    for r in db.all("SELECT t.movement_id, t.unit_cost FROM cost_layers l JOIN cost_takes t ON t.layer_id=l.id"
                    " WHERE l.org_id=? AND l.unit_cost IS NULL AND t.qty>0 ORDER BY t.id", (org_id,)):
        charged.setdefault(r["movement_id"], []).append(r["unit_cost"])
    db.execute("DELETE FROM cost_takes WHERE org_id=?", (org_id,))
    db.execute("DELETE FROM cost_layers WHERE org_id=?", (org_id,))
    lid = db.one("SELECT coalesce(max(id),0) n FROM cost_layers")["n"]
    layers, takes = [], []
    counts = {"layers": 0, "estimated_layers": 0, "movements": 0}
    for r, _, made, took, _ in replay(db, org_id):
        counts["movements"] += 1
        for l in made:
            lid += 1
            l.id = lid
            counts["layers"] += 1
            counts["estimated_layers"] += l.basis == ESTIMATE
            layers.append((l, r["branch_id"], r["item_id"], r["batch_key"], r["id"]))
        was = iter(charged.get(r["id"], ()))
        for t in took:
            cost = next(was, _text(t.cost)) if t.layer.cost is None and t.qty > 0 else _text(t.cost)
            takes.append((org_id, t.layer.id, r["id"], t.qty, cost, int(t.estimated)))
    db.conn.executemany("INSERT INTO cost_layers (id, org_id, branch_id, item_id, batch_key, movement_id, qty, unit_cost, basis,"
                        " qty_left) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        ((l.id, org_id, b, i, k, mid, l.qty, _text(l.cost), l.basis, l.left) for l, b, i, k, mid in layers))
    db.conn.executemany("INSERT INTO cost_takes (org_id, layer_id, movement_id, qty, unit_cost, estimated) VALUES (?,?,?,?,?,?)",
                        takes)
    return counts


# ------------------------------------------------------------------------------------------------------------- reading them
def mean(db: Database, org_id: str, branch_id: str, item_id: str) -> Decimal | None:
    """The average of the units on the shelf, each at its own cost; None when no unit on the shelf has one."""
    units, worth = 0, Decimal(0)
    for r in db.all("SELECT qty_left, unit_cost FROM cost_layers WHERE org_id=? AND branch_id=? AND item_id=? AND qty_left>0"
                    " AND unit_cost IS NOT NULL", (org_id, branch_id, item_id)):
        units += r["qty_left"]
        worth += Decimal(r["unit_cost"]) * r["qty_left"]
    return worth / units if units else None


def left_at(db: Database, org_id: str, movement_id: str) -> list[tuple[int, str | None]]:
    """[(units, EGP a unit)] a movement took, in the order it took them; layers of one cost that follow each other are one row."""
    out: list[list] = []
    for r in db.all("SELECT qty, unit_cost FROM cost_takes WHERE org_id=? AND movement_id=? AND qty>0 ORDER BY id", (org_id, movement_id)):
        if out and out[-1][1] == r["unit_cost"]:
            out[-1][0] += r["qty"]
        else:
            out.append([r["qty"], r["unit_cost"]])
    return [(q, c) for q, c in out]


def several(db: Database, org_id: str, movement_ids: list[str]) -> dict[str, Decimal]:
    """{movement: EGP, exact} for those of these movements that took from more than one cost while the layers were read. A
    movement carries one cost a unit, the mean to six decimals; a movement from before that day carries the average it was
    booked at and is not in the answer."""
    ids = json.dumps(movement_ids)
    if not movement_ids or not db.one("SELECT 1 FROM cost_layers WHERE org_id=? LIMIT 1", (org_id,)):
        return {}
    rows: dict[str, list] = {}
    for r in db.all("SELECT t.movement_id, t.qty, t.unit_cost, m.unit_cost booked FROM json_each(?) j CROSS JOIN cost_takes t"
                    " ON t.movement_id=j.value JOIN stock_movements m ON m.id=t.movement_id WHERE t.org_id=? AND t.qty>0"
                    " ORDER BY t.id", (ids, org_id)):
        rows.setdefault(r["movement_id"], [r["booked"]]).append((r["qty"], r["unit_cost"]))
    out = {}
    for mid, (booked, *took) in rows.items():
        value = worth(took)
        if booked is not None and value is not None and len({c for _, c in took}) > 1 \
                and _q(value / sum(q for q, _ in took)) == Decimal(booked):
            out[mid] = value
    return out


def worth(rows) -> Decimal | None:
    """EGP, exact, of [(units, EGP a unit)]; None when nothing left or the cost of a part is not known."""
    if not rows or any(c is None for _, c in rows):
        return None
    return sum((Decimal(c) * q for q, c in rows), Decimal(0))


def open_layers(db: Database, org_id: str, branch_id: str, item_ids) -> dict[tuple[str, str], list[tuple[int, str | None]]]:
    """{(item, lot): [(units left, EGP a unit)]} of these items, the first to leave first."""
    shelf: dict[tuple[str, str], list] = {}
    for r in db.all("SELECT item_id, batch_key, qty_left, unit_cost FROM cost_layers WHERE org_id=? AND branch_id=?"
                    " AND item_id IN (SELECT value FROM json_each(?)) AND qty_left>0 ORDER BY id",
                    (org_id, branch_id, json.dumps(sorted(set(item_ids))))):
        shelf.setdefault((r["item_id"], r["batch_key"]), []).append((r["qty_left"], r["unit_cost"]))
    return shelf


def quote(shelf: dict[tuple[str, str], list], wants: list[tuple[str, str, int, int]],
          averages: dict[str, str]) -> list[list[tuple[int, str | None]]]:
    """What units would leave at if they left now, from `open_layers`: for each (item, lot, units that leave the lot before
    these, units), its [(units, EGP a unit)] in the order they would go."""
    out = []
    for item, batch, skip, need in wants:
        rows: list[list] = []
        for left, cost in [*shelf.get((item, batch), ()), (skip + need, None)]:       # beyond the layers: the average
            k = max(0, left - skip)
            skip = max(0, skip - left)
            k = min(k, need)
            if not k:
                continue
            need -= k
            cost = cost if cost is not None else averages.get(item)
            if rows and rows[-1][1] == cost:
                rows[-1][0] += k
            else:
                rows.append([k, cost])
            if not need:
                break
        out.append([(q, c) for q, c in rows])
    return out


class Shelf:
    """What each lot on a branch's shelf is worth at its own cost (EGP, exact). Only for when the switch is on."""

    def __init__(self, db: Database, org_id: str, branch_id: str):
        self._average = {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (org_id, branch_id))}
        self._lots: dict[tuple[str, str], list] = {}     # [units with a cost, their worth, units with none]
        for r in db.all("SELECT item_id, batch_key, qty_left, unit_cost FROM cost_layers WHERE org_id=? AND branch_id=?"
                        " AND qty_left>0", (org_id, branch_id)):
            e = self._lots.setdefault((r["item_id"], r["batch_key"]), [0, Decimal(0), 0])
            if r["unit_cost"] is None:
                e[2] += r["qty_left"]
            else:
                e[0] += r["qty_left"]
                e[1] += Decimal(r["unit_cost"]) * r["qty_left"]

    def worth(self, item_id: str, batch_key: str | None, qty: int) -> Decimal | None:
        """`qty`: the lot's units on the shelf. None when a part of them has no cost and the item has no average."""
        average = self._average.get(item_id)
        known, value, unknown = self._lots.get((item_id, batch_key or ""), (0, Decimal(0), qty))
        if unknown:
            if average is None:
                return None
            value += average * unknown
        units = known + unknown
        return value if units == qty else value * qty / units


# --------------------------------------------------------------------------------------------------------------- the check
def problems(db: Database, org_id: str) -> list[str]:
    """For `manage.py verify`: where the layers do not say what the ledger says. Empty while the switch is off, when nothing
    keeps them."""
    if state(db, org_id) == OFF:
        return []
    out = [f"cost layers of item {r['item_id']} lot {r['batch_key'] or '-'}: {r['layered']} units, balance {r['balance']}"
           for r in db.all(
               "SELECT item_id, batch_key, sum(l) layered, sum(q) balance FROM (SELECT branch_id, item_id, batch_key, qty_left l, 0 q"
               " FROM cost_layers WHERE org_id=? AND qty_left>0 UNION ALL SELECT sb.branch_id, sb.item_id, sb.batch_key, 0, sb.qty"
               " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') WHERE sb.org_id=?"
               " AND coalesce(b.owner,'pharmacy')='pharmacy') GROUP BY branch_id, item_id, batch_key HAVING sum(l)<>sum(q)",
               (org_id, org_id))]
    out += [f"cost layer {r['id']}: {r['qty_left']} units left, {r['qty'] - r['took']} by what was taken from it"
            for r in db.all("SELECT l.id, l.qty, l.qty_left, coalesce((SELECT sum(t.qty) FROM cost_takes t WHERE t.layer_id=l.id),0)"
                            " took FROM cost_layers l WHERE l.org_id=?", (org_id,)) if r["qty"] - r["took"] != r["qty_left"]]
    return out
