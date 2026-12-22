"""«أصناف خلصت ووقف بيعها»: what the purchases plan forgets because it ran out.

The plan knows an item by what it sold lately. An item with an empty shelf stops selling, so it stops being regular
and leaves the list exactly when it is needed. With the owner's switch on (off until he turns it on, OWNER_RULES §6)
the plan's answer carries these items in a list of their own, "sold_out". A suggestion only: nothing enters the order
until a person adds the row, and with the switch off the plan's answer has nothing of this in it.

In the list: nothing to sell on the shelf, nothing arriving, nothing on order, left out by the plan's own rule, and
- it sold this month, or
- it is regular by the plan's own rule (classify) once the months it was not on the shelf are left out. An item that
  stood there and nobody bought really stopped, and stays out.

How a month without a sale is read (_on_shelf, _there):
- the program's own days, from its first sale on, are known day by day from stock_movements: the pharmacy's own lots,
  each until its expiry date, as the plan counts stock. On the shelf most of the month's days: a month of 0. Not on
  the shelf most of them: the month does not count.
- the days before (the E-Stock archive) are known only when it is certain: what the program's first sale found on the
  shelf had been there since the item's last purchase line in the archive, because nothing came in between.
- every other month is not known. After the last month with a sale it does not count; before it, it counts as 0. It
  never says that the item stopped.

The boxes: the average of the months that count, never under the plan's own average (the months before a new item was
first bought are zeros that only pull the first one down), for the chosen days, one box at least. The month we are in
shows an item and is never part of its average: it is not over.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from fractions import Fraction

from ..core import audit
from ..core.clock import local_day_bounds, pharmacy_tz
from ..core.errors import Forbidden, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database
from ..inventory.service import PHARMACY_OWNED
from . import purchase_plan as pp

KEY = "purchase_sold_out"                # {"enabled": bool} in org_settings, no database change
MONTHS_SOLD = 6                          # the plan's own count for a regular item
# a lot under a confirmed recall is no stock to sell, as in the plan (service.NOT_COVER, there for stock_balances)
NOT_RECALLED = (" AND NOT EXISTS (SELECT 1 FROM recall_matches rm WHERE rm.org_id=b.org_id AND rm.batch_id=b.id"
                " AND rm.status='confirmed')")


# ------------------------------------------------------------------ the owner's switch
def enabled(db: Database, org_id: str) -> bool:
    return pp._setting(db, org_id, KEY, {}).get("enabled") is True


def set_enabled(db: Database, ctx: Context, on) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden(msg("soldout.owner_only"), code="owner_only")
    if not isinstance(on, bool):
        raise ValidationFailed(msg("soldout.choice_invalid"), code="switch_invalid")
    with db.transaction():
        before = enabled(db, ctx.org_id)
        pp._put_setting(db, ctx.org_id, KEY, {"enabled": on})
        if before != on:
            audit.record(db, ctx, "settings.purchase_sold_out", "organization", ctx.org_id,
                         before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


# ------------------------------------------------------------------ what stood on the shelf, and when
def _ordinal(day) -> int | None:
    try:
        return date.fromisoformat(str(day)[:10]).toordinal()
    except ValueError:
        return None


def _on_shelf(db: Database, ctx: Context, asked: dict[str, int], cut: str | None, last: dict, today: date) -> dict:
    """{item: (known from, [(first day, the day after the last), ...], the day it ran out or None)}, days as ordinals:
    the days the item is known to have had something to sell, from the day `asked` gives for it on. `cut`: the program's
    first sale (demand.cutoff), nothing is known without it. `last`: each item's latest purchase, as the plan reads it."""
    if not cut or not asked:
        return {}
    start, now, tz, wall = _ordinal(cut), today.toordinal(), pharmacy_tz(), datetime.fromisoformat(cut)
    asked = {iid: max(day, start) for iid, day in asked.items()}
    times = {d: local_day_bounds(date.fromordinal(d))[0] for d in set(asked.values())}
    if start in times:                                       # that day begins with the first sale, and what it found
        times[start] = f"{(wall.replace(tzinfo=tz) if tz else wall.astimezone()).astimezone(timezone.utc):%Y-%m-%dT%H:%M:%S}"
    # The ledger only grows, so its row numbers follow its time: from the last sale before a day on, an item's movements
    # are found in its own index without reading the ones before, and today's balance less these is what that day began with.
    marks = {start: 0} | {r["d"]: r["n"] or 0 for r in db.all(
        "SELECT CAST(e.key AS INTEGER) d, (SELECT rowid FROM stock_movements WHERE org_id=? AND branch_id=? AND"
        " movement_type='sale' AND created_at<e.value ORDER BY created_at DESC LIMIT 1) n FROM json_each(?) e",
        (ctx.org_id, ctx.branch_id, json.dumps({d: t for d, t in times.items() if d != start})))}
    ids = json.dumps(list(asked))
    # when each lot can no longer be sold; a hospital's lot and one under a confirmed recall are no stock to sell at all
    ends: dict[str, int] = {r["id"]: (_ordinal(r["expiry_date"]) or now) + 1 if r["expiry_date"] else now + 1
                            for r in db.all("SELECT b.id, b.expiry_date FROM batches b WHERE b.org_id=? AND b.item_id IN"
                                            " (SELECT value FROM json_each(?))" + PHARMACY_OWNED + NOT_RECALLED,
                                            (ctx.org_id, ids))} | {"": now + 1}
    lots: dict[str, dict[str, int]] = {iid: {} for iid in asked}
    for r in db.all("SELECT item_id, batch_key lot, qty FROM stock_balances WHERE org_id=? AND branch_id=? AND qty<>0"
                    " AND item_id IN (SELECT value FROM json_each(?))", (ctx.org_id, ctx.branch_id, ids)):
        if r["lot"] in ends:
            lots[r["item_id"]][r["lot"]] = r["qty"]
    moves: dict[str, list] = {iid: [] for iid in asked}
    for iid, lot, at, q in db.all(
            "SELECT m.item_id, coalesce(m.batch_id,''), m.created_at, m.qty_delta FROM json_each(?) j CROSS JOIN"
            " stock_movements m WHERE m.org_id=? AND m.branch_id=? AND m.item_id=json_extract(j.value,'$[0]')"
            " AND m.rowid>json_extract(j.value,'$[1]')",
            (json.dumps([(iid, marks[d]) for iid, d in asked.items()]), ctx.org_id, ctx.branch_id)):
        if lot in ends:
            lots[iid][lot] = lots[iid].get(lot, 0) - q
            moves[iid].append((at, lot, q))
    out = {}
    for iid, first in asked.items():
        held, events = lots[iid], []
        for at, lot, q in moves[iid]:
            if at < times[first]:
                held[lot] += q
            else:
                events.append((min(max(datetime.fromisoformat(at).astimezone(tz).toordinal(), first), now), 1, lot, q))
        events += [(ends[lot], 0, lot, 0) for lot in held if first < ends[lot] <= now]        # its date passes
        dead = {lot for lot in held if ends[lot] <= first}
        have = sum(q for lot, q in held.items() if lot not in dead)
        spans, since, known = [], first, first
        # before the first sale: what it found had stood there since the last purchase line of the archive
        buy = last.get(iid)
        came = _ordinal(buy["date"]) if first == start and buy and buy["source"] == "estock" else None
        if came is not None and came < start and sum(held.values()) > 0:
            known, until = came, max(min(ends[lot], start) for lot, q in held.items() if q > 0)
            if until > came:
                spans.append((came, until))
        for day, kind, lot, q in sorted(events, key=lambda e: e[:2]):      # stable: the movements of a day keep their order
            was = have
            if kind:
                held[lot] += q
                have += 0 if lot in dead else q
            else:
                dead.add(lot)
                have -= held[lot]
            if was <= 0 < have:                              # back on the day it ran out: one stretch, no day twice
                since = spans.pop()[0] if spans and spans[-1][1] > day else day
            elif have <= 0 < was:
                spans.append((since, day + kind))            # sold to the last one: that day still counts
        if have > 0:
            spans.append((since, now + 1))
        out[iid] = (known, spans, spans[-1][1] - 1 if spans and have <= 0 else None)
    return out


def _there(spans: list, known: int | None, first: int, end: int) -> bool | None:
    """Was the item on the shelf in the month [first, end)? True or False when that is known of most of its days."""
    had = sum(max(min(b, end) - max(a, first), 0) for a, b in spans)
    if 2 * had > end - first:
        return True
    empty = end - max(first, known) - had if known is not None else 0
    return False if 2 * empty > end - first else None


# ------------------------------------------------------------------ the list
def worth_a_look(units: list[int], this_month: int) -> bool:
    return this_month > 0 or sum(1 for u in units if u > 0) >= MONTHS_SOLD


def pick(db: Database, ctx: Context, found: list, *, months: list[str], cut: str | None, last: dict,
         today: date) -> list[tuple]:
    """`found`: [(item, pack, its 12 months, units sold this month, expired units, units on hand)] of the items with an
    empty shelf that pass worth_a_look(). Answers those that belong in the list, each as one of the plan's own rows in
    the making (plan(): `needed`) with what this list says about it at the end."""
    edges = [_ordinal(f"{mo}-01") for mo in months] + [today.replace(day=1).toordinal()]
    asked = {}
    for it, _pack, units, this_month, *_ in found:           # from its first month without a sale on, or from its last
        empty = units.index(0) if 0 in units else 12         # sale's month if that is earlier: that sale may have emptied it
        asked[it["id"]] = edges[min(empty, 12 if this_month else max(k for k, u in enumerate(units) if u > 0))]
    shelf = _on_shelf(db, ctx, asked, cut, last, today)
    out = []
    for it, pack, units, this_month, expired, on_hand in found:
        known, spans, ran_out = shelf.get(it["id"], (None, [], None))
        there = [u > 0 or _there(spans, known, edges[k], edges[k + 1]) for k, u in enumerate(units)]
        if not this_month and pp.classify([u for u, t in zip(units, there) if t]) != "regular":
            continue
        end = max((k for k, u in enumerate(units) if u > 0), default=-1)
        counted = [u for k, u in enumerate(units) if there[k] or (there[k] is None and k < end)]
        mean, plain = Fraction(sum(counted), len(counted) or 1), pp.monthly_avg(units)
        avg = max(mean, plain)
        qty = {str(n): max(pp.packs_for(avg, n, stock=0, arrived=0, on_order=0, pack=pack), 1) for n in pp.PERIODS}
        why = [msg("soldout.this_month", qty=this_month)] if this_month else []
        if end >= 0:
            why.append(msg("soldout.months", months=sum(1 for u in units if u > 0)))
        boxes = f"{float(avg) / pack:.1f}"
        why.append(msg("soldout.no_average") if not avg else msg("soldout.average", avg=boxes, months=len(counted))
                   if mean >= plain else msg("soldout.plan_average", avg=boxes))
        fact = {"name_en": it["name_en"], "name_ar": it["name_ar"], "month_units": this_month,
                "last_month": f"{today:%Y-%m}" if this_month else months[end], "months_counted": len(counted),
                "out_on": date.fromordinal(ran_out).isoformat() if ran_out else None,
                "out_before": date.fromordinal(known).isoformat() if known and not spans else None}
        out.append((it, pack, False, units, pp.classify(units), avg, expired, on_hand, 0, 0, qty, False, False,
                    {"reasons": why, "row": fact}))
    return out
