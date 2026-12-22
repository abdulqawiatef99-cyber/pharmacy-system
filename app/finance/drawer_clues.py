"""«دوّر على الفرق»: what the size of the difference itself says (owner note 21, 22/12/2026: the till never matches).

The hunt lists what is unusual in a shift (piasters, manual openings, edited invoices). On made-up shifts it had
nothing to say about the everyday causes: a card invoice written as cash, a sale rung up while the drawer was being
counted, two tills over one drawer, an opening balance typed wrong, one note miscounted. Each of them leaves its
own amount behind, so the difference is compared with those amounts and the ones that fit are named.

A clue is a place to look first, never a verdict, and the screen says so. Read only: no count, no expected cash and
no movement is changed here.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..core.clock import STAMP
from ..core.permissions import Context
from ..db import Database
from ..sales import registers
from ..sales.cash import DENOMINATIONS, _sales_of

COUNTING = timedelta(minutes=15)       # an invoice this close to the close may have been sold during the count
OTHER_TILL = timedelta(hours=12)
CLOSE_ENOUGH = 100                     # two tills over one drawer: opposite differences, within one pound
SHOWN = 5
# one note missed or counted twice, or read as its neighbour (a 50 as a 20 leaves 30)
ONE_NOTE = {d: (d, None) for d in DENOMINATIONS if d >= 500} | {3000: (5000, 2000)}


def _shift_time(at: str, by: timedelta) -> str:
    return (datetime.strptime(at, STAMP) + by).strftime(STAMP)


def find(db: Database, ctx: Context, shift_id: str) -> list[dict]:
    """The clues of one closed shift, the strongest first; [] when it matched, is open, or nothing fits. The caller
    (the hunt) has already checked who may read this shift."""
    s = db.one("SELECT * FROM cash_shifts WHERE id=? AND org_id=?", (shift_id, ctx.org_id))
    if s is None or not s["difference"]:
        return []
    diff, amount = s["difference"], abs(s["difference"])
    where, args = _sales_of(s)
    sales = [dict(r) for r in db.all(
        "SELECT x.id, x.sale_no, x.completed_at, x.paid_cash, x.paid_card+x.paid_transfer+x.on_credit other FROM sales x"
        f" WHERE +x.org_id=? AND {where} AND x.kind<>'delivery' ORDER BY x.completed_at DESC, x.sale_no DESC",
        (ctx.org_id, *args))]

    def of(rows):
        return [{k: r[k] for k in ("id", "sale_no", "completed_at")} for r in rows[:SHOWN]]

    out: list[dict] = []
    if diff < 0:
        # the last cash invoices before the close, added one by one until they make the shortage
        total, taken = 0, []
        for r in (r for r in sales if r["paid_cash"] and r["completed_at"] >= _shift_time(s["closed_at"], -COUNTING)):
            total += r["paid_cash"]
            taken.append(r)
            if total >= amount:
                break
        if total == amount:
            out.append({"kind": "while_counting", "sales": of(taken)})
        same = [r for r in sales if r["paid_cash"] == amount]
        if same:
            out.append({"kind": "cash_was_not", "sales": of(same)})
    else:
        same = [r for r in sales if r["other"] == amount]
        if same:
            out.append({"kind": "other_was_cash", "sales": of(same)})
    if registers.can_manage(ctx):              # another till's figures are for the owner and the manager
        for r in db.all("SELECT c.id, c.difference, c.closed_at, r.name register_name FROM cash_shifts c JOIN registers r"
                        " ON r.org_id=c.org_id AND r.branch_id=c.branch_id AND r.id=c.register_id"
                        " WHERE c.org_id=? AND c.branch_id=? AND c.register_id<>? AND c.status='closed'"
                        " AND c.closed_at BETWEEN ? AND ? AND c.difference * ? < 0 AND abs(c.difference + ?) <= ?"
                        " ORDER BY abs(c.difference + ?), c.closed_at DESC LIMIT 1",
                        (ctx.org_id, s["branch_id"], s["register_id"], _shift_time(s["closed_at"], -OTHER_TILL),
                         _shift_time(s["closed_at"], OTHER_TILL), diff, diff, CLOSE_ENOUGH, diff)):
            out.append({"kind": "other_till", "register_name": r["register_name"], "difference": r["difference"]})
    last = db.one("SELECT float_left, counted_cash FROM cash_shifts WHERE org_id=? AND branch_id=? AND register_id=?"
                  " AND status='closed' AND closed_at<=? ORDER BY closed_at DESC LIMIT 1",
                  (ctx.org_id, s["branch_id"], s["register_id"], s["opened_at"]))
    if last:
        left = last["float_left"] if last["float_left"] is not None else (last["counted_cash"] or 0)
        if s["opening_cash"] - left == -diff:
            out.append({"kind": "opening", "opening_cash": s["opening_cash"], "float_left": left})
    if amount in ONE_NOTE:
        note, read_as = ONE_NOTE[amount]
        out.append({"kind": "one_note", "note": note, "read_as": read_as})
    if diff < 0 and not db.one("SELECT 1 FROM cash_movements WHERE org_id=? AND shift_id=? AND kind='payout' LIMIT 1",
                               (ctx.org_id, shift_id)):
        out.append({"kind": "no_payout"})
    return out
