"""Cashier / sales.

Rules:
- Stock leaves FEFO (earliest expiry first). Expired batches are never sold.
- Price = the public price printed on the batch being sold (Egyptian law: old
  stock keeps its old price), divided by pack size for partial packs. If a batch
  has no recorded price, the item's current public price is used and the line
  is flagged in the receipt data.
- A sale cannot complete until the safety engine findings are resolved
  (acknowledged / overridden with reason by an authorized user).
- Credit sales need a customer with enough remaining credit limit.
- Completed sales are immutable: corrections are returns (partial) or void
  (same day, permission sales.void) — both post reversing stock movements.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..catalog.normalize import pack_question
from ..core import audit, notify, people
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import msg
from ..core.permissions import PERMISSIONS, Context
from ..db import Database, new_id
from ..inventory import layers, service as inventory
from ..recalls.service import norm_batch
from ..safety.engine import Finding, SafetyEngine
from . import cash, registers

NEAR_EXPIRY_DAYS = 30
KEEP_CHANGE_MAX = 5000            # «خليها رصيد للعميل»: 50 EGP at most, real change only
# 0055 (owner 04/12/2026): the store an invoice takes its stock from. 'hospital' = the Hikma hospital's own store
# (batches.owner='hospital', 0039), sold on the hospital's invoices only; chosen per invoice before its first line.
STORES = ("pharmacy", "hospital")


def store_of(sale) -> str:
    """The invoice's store: 'pharmacy' unless it was set to the hospital's (a database before 0055 has none)."""
    try:
        return sale["stock_owner"] or "pharmacy"
    except (KeyError, IndexError):
        return "pharmacy"


DEFAULT_RETURN_DAYS = 14         # owner 21/11 10:17: «مدة المرتجع 14 يوم»; Settings can change it


@contextmanager
def _void_drawer_message(ctx: Context, already_out: int):
    """A void refused for an empty drawer says what to do next (QA-31, #500 follow-up): same code and details."""
    try:
        yield
    except Conflict as e:
        if getattr(e, "code", None) != "drawer_negative":
            raise
        details = dict(e.details)
        owed = already_out + int(details.get("amount") or 0)
        message = msg("sale.drawer_short").format(owed=egp(owed))
        if "balance" in details:
            message = msg("sale.drawer_short_balance").format(
                owed=egp(owed), balance=egp(max(0, details["balance"] + already_out)))
        raise Conflict(message, code="drawer_negative", details=details) from None


def egp(piasters: int) -> str:
    whole, part = divmod(abs(piasters), 100)          # whole numbers all the way: a very large sum was read one piaster off
    return f"{'-' if piasters < 0 else ''}{whole:,}.{part:02d}"


def return_window_days(db: Database, org_id: str) -> int:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='return_window_days'", (org_id,))
    try:
        return max(0, int(r["value"])) if r else DEFAULT_RETURN_DAYS
    except ValueError:
        return DEFAULT_RETURN_DAYS


def lot_of(line) -> str | None:
    """The one lot a line is tied to: a batch's id, or '' for the stock with no lot; None = the nearest expiry by itself
    (an item asked about before it has a line, too)."""
    return line["lot_key"] if "lot_key" in line.keys() else None


def price_asked(line) -> int | None:
    """The price of a box typed for this line alone (piasters); None = the registered price of each lot."""
    return line["price_set"] if "price_set" in line.keys() else None


def price_cut(allocs: list[dict], gross: int) -> int:
    """What a changed price takes off the registered prices of these units: 0 when it was raised. A lot with no registered price
    has nothing to be compared with, so the whole price is the person's: the cost guard then looks at all of it."""
    if any(a["list_price"] is None for a in allocs):
        return 10 ** 12
    return max(0, line_gross((a["qty"], {**a, "pack_price": a["list_price"], "unit_price": unit_price(a["list_price"], a["pack_size"])})
                             for a in allocs) - gross)


IMPOSSIBLE = Decimal("Infinity")          # a discount that no cost could bear


def _discount_past_line(l: dict) -> ValidationFailed:
    return ValidationFailed(msg("sale.discount_past_line", name=l["item"]["name"], discount=egp(l["discount_amount"]), gross=egp(l["gross"])),
                            code="discount_exceeds_value", details={"line_id": l["id"], "line_no": l["line_no"]})


def tied_first(lines: list) -> list:
    """The lines in the order they take their units: one tied to a lot before the automatic ones of the same item, in the
    preview and in the posting alike (owner 23/12/2026); the rest as they were."""
    return sorted(lines, key=lambda l: lot_of(l) is None)


def expiry_words(day: str | None) -> str:
    """A lot by its date, as the box and the screens write it: «06/2028»."""
    return f"{day[5:7]}/{day[:4]}" if day else msg("sale.lot_no_date")


LINE_ORDERS = ("alpha", "entry")


def line_order(db: Database, org_id: str) -> str:
    """How invoice lines are shown, saved for reprint and printed: alphabetical (default: the
    pharmacist collects A, then B... in one walk along the shelves) or as they were entered."""
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='line_order'", (org_id,))
    return r["value"] if r and r["value"] in LINE_ORDERS else "alpha"


def sort_lines(lines: list[dict], order: str, names: str = "en") -> list[dict]:
    if order != "alpha":
        return sorted(lines, key=lambda l: l["line_no"])

    def key(l):
        it = l["item"]
        n = (it.get("name_ar") if names == "ar" else it.get("name_en")) or it.get("name") or ""
        return (n.strip().casefold(), l["line_no"])
    return sorted(lines, key=key)


def equivalent_bp(discount: int, gross: int) -> int:
    """A fixed discount as a percent of `gross` in basis points, rounded UP (a limit is never passed by rounding)."""
    if discount <= 0:
        return 0
    if gross <= 0:
        return 10000
    return min(10000, -(-discount * 10000 // gross))


def discount_denied(db: Database, ctx: Context, discount_bp: int, label: str | None = None) -> Forbidden:
    """Names only who can really approve this rate: a manager is not named when his own limit does not cover it."""
    manager = any(a["role_code"] != "owner" for a in
                  people.approvers(db, ctx, permission="discount", discount_bp=discount_bp))
    return Forbidden(msg("sale.discount_limit" if manager else "sale.discount_limit_owner").format(
                         limit=f"{ctx.discount_limit_bp / 100:g}", asked=f"{discount_bp / 100:g}"),
                     code="approval_required",
                     details={"permission": "discount", "label": label or f"خصم {discount_bp / 100:g}%",
                              "requested_bp": discount_bp, "limit_bp": ctx.discount_limit_bp})


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def _settles_into_another_drawer(db: Database, d, receiving: str | None) -> bool:
    """Whether a courier's hand-in lands on a drawer that did not sell the invoice: the shift that receives the cash is
    not the sale's own shift (the sale's shift is closed, or the cash is handed in at another till), or the sale
    completed before the receiving drawer opened — a delivery sold yesterday and settled today. Both are the state guard v3 forces the cashier into, so
    the confirmation names the sale's date and amount instead of letting the money slip into today's drawer
    silently (review of 15/12/2026, P1-1). Same shift, same drawer, no question."""
    if not receiving:
        return False
    if d["shift_id"] != receiving:
        return True
    opened = db.one("SELECT opened_at FROM cash_shifts WHERE id=? AND org_id=?", (receiving, d["org_id"]))
    if not opened or not opened["opened_at"] or not d["completed_at"]:
        return False
    from ..core.accounts import parse_iso
    try:
        return parse_iso(d["completed_at"]) < parse_iso(opened["opened_at"])
    except ValueError:
        return str(d["completed_at"]) < str(opened["opened_at"])


# UX-28: the refund method in the owner's notification title (a cash refund is the one to watch)
_REFUND_WORD = {"cash": "نقدي ", "card": "على البطاقة ", "transfer": "تحويل ", "credit": "على الحساب "}


# The pharmacy's own clock, written down instead of inherited from the PC (owner 10/12): one day, Africa/Cairo,
# for "today", for every day boundary and for the date of every stored timestamp. app/core/clock.py holds it.
from ..core.clock import PHARMACY_TZ, local_date_of as _local_date, local_day_bounds, local_today


def item_warnings(db: Database, item_ids: list[str], *, org_id: str | None = None,
                  branch_id: str | None = None) -> list[Finding]:
    """The owner's own marks on items: the pharmacist must confirm each one before the sale
    completes, and the confirmation is logged with his name (safety_events).
    With org_id (and the branch being sold from): also a notice, which does not stop the sale, for an item
    with stock in a batch named in a recall notice nobody has decided yet (recall_matches 'pending')."""
    out = []
    for iid in dict.fromkeys(item_ids):
        it = db.one("SELECT id, name_en, name_ar, rx_required, misuse_risk, sale_note FROM items WHERE id=?", (iid,))
        if not it:
            continue
        name = it["name_en"] or it["name_ar"]
        if org_id:
            pend = [r["batch_no"] for r in db.all(
                "SELECT DISTINCT b.batch_no FROM recall_matches m JOIN batches b ON b.id=m.batch_id"
                " JOIN stock_balances sb ON sb.org_id=m.org_id AND sb.item_id=m.item_id AND sb.batch_key=m.batch_id"
                " WHERE m.org_id=? AND m.item_id=? AND m.status='pending' AND sb.qty>0 AND (? IS NULL OR sb.branch_id=?)"
                " AND NOT EXISTS (SELECT 1 FROM recall_matches c WHERE c.org_id=m.org_id AND c.batch_id=m.batch_id"
                "                 AND c.status='confirmed') ORDER BY b.batch_no", (org_id, iid, branch_id, branch_id))]
            if pend:
                out.append(Finding(code="item_recall_pending", severity="high", item_ids=[iid], requires="none", basis="owner",
                                   message=f"{name}: تشغيلة {'، '.join(pend)} عليها منشور سحب لم يُراجَع بعد."
                                           " راجع تنبيهات السحب قبل صرفها."))
        if it["rx_required"]:
            out.append(Finding(code="item_rx", severity="high", item_ids=[iid], requires="acknowledge", basis="owner",
                               message=f"{name}: يُصرف بوصفة طبية فقط (عليه غرامة إذا صُرف دون وصفة طبية). تأكد من الوصفة الطبية."))
        if it["misuse_risk"]:
            out.append(Finding(code="item_misuse", severity="moderate", item_ids=[iid], requires="acknowledge", basis="owner",
                               message=f"{name}: صنف يُساء استخدامه. تأكد إن المريض محتاجه فعلًا ومن الكمية."))
        if it["sale_note"]:
            out.append(Finding(code="item_note", severity="info", item_ids=[iid], requires="acknowledge", basis="owner",
                               message=f"{name}: {it['sale_note']}"))
    return out


def warnings_report(db: Database, ctx: Context, date_from: str, date_to: str) -> dict:
    """Who confirmed which item warning on which sale (owner / manager)."""
    ctx.require("sales.totals")
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed(msg("sale.period_required"))
    rows = [dict(r) for r in db.all(
        "SELECT e.at, e.finding_code, e.message, e.reason, u.full_name by_name, s.id sale_id, s.sale_no, s.status"
        " FROM safety_events e LEFT JOIN users u ON u.id=e.user_id LEFT JOIN sales s ON s.id=e.context_id"
        " WHERE e.org_id=? AND e.finding_code IN ('item_rx','item_misuse','item_note') AND e.decision='acknowledged'"
        " AND e.at>=? AND e.at<? ORDER BY e.at DESC", (ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]))]
    by = {}
    for r in rows:
        by[r["finding_code"]] = by.get(r["finding_code"], 0) + 1
    return {"from": d1.isoformat(), "to": d2.isoformat(), "rows": rows, "counts": by}


def alloc_gross(qty: int, a: dict) -> int:
    """Price of `qty` units of one allocation: whole packs at the pack price, the rest at the unit
    price. So 3 units of a 100.00 pack of 3 cost exactly 100.00, not 3 x 33.33."""
    ps, pp = a.get("pack_size") or 1, a.get("pack_price")
    if pp is None or ps <= 1:
        return a["unit_price"] * qty
    return (qty // ps) * pp + (qty % ps) * a["unit_price"]


def _kept_gross(qty: int, a: dict) -> int:
    """`alloc_gross` for valuing kept units on a return: the loose units of a pack are never worth more
    than the whole pack. A unit price rounded up (a pack of 100 at 10.50 -> 0.11) made 99 loose units
    (10.89) worth more than a pack, so the return that broke the pack booked a negative refund (#324 M1).
    Unchanged wherever (pack_size - 1) loose units cost no more than a pack."""
    ps, pp = a.get("pack_size") or 1, a.get("pack_price")
    if pp is None or ps <= 1:
        return a["unit_price"] * qty
    return (qty // ps) * pp + min((qty % ps) * a["unit_price"], pp)


def line_gross(parts, price=alloc_gross) -> int:
    """Price of a line from its (qty, allocation) parts. Allocations with the same price (a pack
    split over two batches by FEFO) are priced as one quantity, so a whole pack is still exactly
    the pack price; parts at different batch prices are priced each at its own."""
    groups: dict[tuple, list] = {}
    for qty, a in parts:
        g = groups.setdefault((a["unit_price"], a.get("pack_price"), a.get("pack_size") or 1), [0, a])
        g[0] += qty
    return sum(price(q, a) for q, a in groups.values())


def discount_of(gross: int, bp: int) -> int:
    """Discount in piasters, rounded half up (the same everywhere: screen, sale, return)."""
    return int((Decimal(gross) * bp / 10000).quantize(Decimal("1"), ROUND_HALF_UP)) if bp else 0


def own_discount(lines: list[dict]) -> int:
    """The discount the pharmacy gives on this invoice (held to the person's limit): every line's own discount
    except a contract's, plus the invoice discount's share on EVERY line, contract lines too (review of update 1)."""
    return sum((l["discount"] if l.get("discount_source") != "contract" else 0)
               + (l.get("invoice_share") or 0 if l.get("discount_source") == "contract" else 0) for l in lines)


def invoice_discount_shares(s: dict, lines: list[dict]) -> int:
    """The invoice discount (EGP, or % of the lines after their own discounts) over the lines by their net,
    largest remainder; each line's `invoice_share`, `discount` and `net` updated. Returns the discount added."""
    nets = [max(0, l["net"]) for l in lines]
    base = sum(nets)
    want = s.get("invoice_discount_amount") or discount_of(base, s.get("invoice_discount_bp") or 0)
    shares = spread(min(want, base), nets)
    for l, sh in zip(lines, shares):
        l["invoice_share"] = sh
        l["discount"] += sh
        l["net"] -= sh
    return sum(shares)


def prorate(fixed: int, gross: int, full_gross: int) -> int:
    """The part of a line's fixed discount (piasters) on `gross` of its `full_gross`, half up; the whole line
    takes exactly `fixed` (update 1: fixed EGP discounts and the invoice discount's share)."""
    if not fixed or gross >= full_gross or full_gross <= 0:
        return fixed if gross >= full_gross else 0
    return int((Decimal(fixed) * gross / full_gross).quantize(Decimal("1"), ROUND_HALF_UP))


def line_fixed(l) -> int:
    """A line's fixed discount: its own (EGP) + its share of the invoice discount (0 on sales before 0041)."""
    keys = l.keys() if hasattr(l, "keys") else ()
    return (l["discount_amount"] if "discount_amount" in keys else 0) + \
        (l["invoice_share"] if "invoice_share" in keys else 0)


def spread(total: int, amounts: list[int]) -> list[int]:
    """`total` piasters over the lines by their amounts, integers that add up to `total` exactly: floor shares,
    the leftover to the largest remainders (the purchase invoice's rule, procurement.returns._spread), never
    more on a line than its amount."""
    n, whole = len(amounts), sum(max(0, a) for a in amounts)
    if not n or total <= 0 or whole <= 0:
        return [0] * n
    total = min(total, whole)
    base = [total * max(0, a) // whole for a in amounts]
    rest = total - sum(base)
    for i in sorted(range(n), key=lambda i: (-(total * max(0, amounts[i]) % whole), i)):
        if not rest:
            break
        if base[i] < amounts[i]:
            base[i] += 1
            rest -= 1
    return base


def _per_batch_gross(parts, price=alloc_gross) -> int:
    """How the release before 0.4 priced a line: each batch on its own (a pack split over two batches
    by FEFO came to 2 x 33.33 + 33.33 = 99.99). Only for reading sales it recorded (#72)."""
    return sum(price(q, a) for q, a in parts)


def _rule_as_sold(allocs: list[dict], bp: int, line_total: int | None, fixed: int = 0):
    """The pricing rule that produced this line's recorded total, so returns and reports of a sale
    use the money it was actually sold for; the current rule when the record says nothing.
    `fixed` = the line's fixed discount (`line_fixed`, 0 before 0041)."""
    if line_total is not None:
        for rule in (line_gross, _per_batch_gross):
            g = rule((a["qty_base"], a) for a in allocs)
            if g - discount_of(g, bp) - fixed == line_total:
                return rule
    return line_gross


def line_gross_as_sold(allocs: list[dict], bp: int, line_total: int | None, fixed: int = 0) -> int:
    """Gross of a whole line under the rule it was sold with."""
    return _rule_as_sold(allocs, bp, line_total, fixed)((a["qty_base"], a) for a in allocs)


def official_prices(allocs: list[dict], *, per_batch: bool = False) -> list[dict]:
    """Split allocations into sold pack and loose quantities at the saved public prices."""
    groups = {}
    for i, a in enumerate(allocs):
        price = a.get("unit_price")
        if price is None:
            continue
        key = (price, a.get("pack_price"), a.get("pack_size") or 1, i if per_batch else None)
        groups[key] = groups.get(key, 0) + a.get("qty", a.get("qty_base", 0))
    rows = {}
    for (unit, pack, size, _), qty in groups.items():
        boxes, loose = divmod(qty, size) if pack is not None and size > 1 else (0, qty)
        for is_pack, count, price in ((True, boxes, pack), (False, loose, unit)):
            if count:
                key = (is_pack, price)
                rows[key] = rows.get(key, 0) + count
    return [{"pack": pack, "qty": qty, "price": price, "gross": qty * price}
            for (pack, price), qty in rows.items()]


def kept_value(allocs: list[dict], kept: dict, bp: int, line_total: int | None = None,
               price=_kept_gross, fixed: int = 0) -> int:
    """Net value of the units of a line the customer still keeps (after discount), priced the way the
    line was sold. With the recorded total: the whole line is worth exactly that and never more, so
    all the returns of a line add up to what was paid for it, not a piaster more or less.
    `price=alloc_gross` is the rule before #324 M1, only to replay returns booked with it."""
    rule = _rule_as_sold(allocs, bp, line_total, fixed)
    g = rule(((kept[a["id"]], a) for a in allocs), price=price)
    value = g - discount_of(g, bp)
    if fixed:                                   # the fixed part follows the kept share of the line's gross
        value -= prorate(fixed, g, rule(((a["qty_base"], a) for a in allocs), price=price))
    if line_total is None:
        return value
    if all(kept[a["id"]] == a["qty_base"] for a in allocs):
        return line_total
    return min(value, line_total)


def _take(allocs: list[dict], kept: dict, qty: int) -> None:
    """Remove `qty` returned units from `kept` in the order a return takes them: newest allocation first
    (by `rid`, the allocation's rowid, when the caller read it; else in the order given)."""
    if all("rid" in a for a in allocs):
        allocs = sorted(allocs, key=lambda a: a["rid"], reverse=True)
    for a in allocs:
        t = min(kept[a["id"]], qty)
        kept[a["id"]] -= t
        qty -= t
        if not qty:
            break


def returns_history(db: Database, org_id: str, sale_ids, *, dated: bool = False) -> dict[str, list[dict]]:
    """The `sale.return` audit rows of these sales, oldest first, as {sale_id: [after, ...]}: what each return
    took from which line (and, since #324 M1, what it refunded per line). Few queries, on the audit index."""
    ids, out = sorted(set(sale_ids)), {}
    booking = ", coalesce(r.created_at, a.at) returned_at" if dated else ""
    join = (" LEFT JOIN sale_returns r ON r.org_id=a.org_id AND r.sale_id=a.entity_id"
            " AND r.id=json_extract(a.after_json, '$.return_id')") if dated else ""
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in db.all(f"SELECT a.entity_id, a.after_json{booking} FROM audit_log a{join}"
                        " WHERE a.org_id=? AND a.entity_type='sale'"
                        f" AND a.entity_id IN ({','.join('?' * len(part))}) AND a.action='sale.return'"
                        " ORDER BY a.entity_id, a.at, a.rowid", (org_id, *part)):
            after = json.loads(r["after_json"] or "{}")
            if dated:
                after["returned_at"] = r["returned_at"]
            out.setdefault(r["entity_id"], []).append(after)
    return out


def kept_at(allocs: list[dict], line_id: str, history: list[dict], end: str) -> dict[str, int]:
    """Units still kept just before end. Undo later returns in reverse allocation order."""
    kept = {a["id"]: a["qty_base"] - a["returned_qty"] for a in allocs}
    later_qty = sum(int((r.get("lines") or {}).get(line_id) or 0) for r in history if r["returned_at"] >= end)
    if later_qty:
        for a in sorted(allocs, key=lambda a: a["rid"]):
            restored = min(later_qty, a["returned_qty"])
            kept[a["id"]] += restored
            later_qty -= restored
            if not later_qty:
                break
    return kept


# The original invoice supplies the branch. The return supplies the date and the refunded amount.
RETURN_ACTIVITY = (
    " FROM sale_returns r JOIN sales s ON s.id=r.sale_id AND s.org_id=r.org_id"
    " WHERE r.org_id=? AND s.branch_id=? AND r.created_at>=? AND r.created_at<?"
)


def day_refunds(db: Database, org: str, branch: str, start: str, end: str) -> dict:
    """What was refunded in the period, by the day of the return: this program's invoices, and the old program's."""
    from .estock_returns import day_returns
    r = dict(db.one("SELECT coalesce(sum(r.total),0) total, coalesce(sum(r.rounding),0) rounding" + RETURN_ACTIVITY,
                    (org, branch, start, end)))
    r["total"] += sum(x["refund"] for x in day_returns(db, org, branch, start, end))
    return r


def day_return_cost(db: Database, org: str, branch: str, start: str, end: str) -> tuple[Decimal, int]:
    from .estock_returns import day_returns
    ids = [r["sale_id"] for r in db.all("SELECT DISTINCT r.sale_id" + RETURN_ACTIVITY, (org, branch, start, end))]
    history = returns_history(db, org, ids, dated=True)
    cost, unknown = Decimal(0), 0
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        lines = {}
        for a in db.all(
                "SELECT a.id, a.rowid rid, a.qty_base, a.returned_qty, a.unit_cost, l.id lid, l.sale_id, s.completed_at"
                " FROM sale_lines l JOIN sales s ON s.id=l.sale_id AND s.org_id=l.org_id"
                " JOIN sale_allocations a ON a.sale_line_id=l.id"
                f" WHERE l.org_id=? AND l.sale_id IN ({','.join('?' * len(part))})", (org, *part)):
            lines.setdefault((a["lid"], a["sale_id"], a["completed_at"]), []).append(dict(a))
        for (lid, sid, sold_at), allocs in lines.items():
            events = history.get(sid, [])
            before, after = kept_at(allocs, lid, events, start), kept_at(allocs, lid, events, end)
            for a in allocs:
                n = before[a["id"]] - after[a["id"]]
                if n and not inventory.no_cost(a["unit_cost"]):
                    cost += Decimal(a["unit_cost"]) * n
                elif n and sold_at < start:
                    unknown += 1      # same-day sales already count these allocations
    for x in day_returns(db, org, branch, start, end):
        cost += x["cost"]
        unknown += x["unknown"]
    return cost, unknown


def cancelled_later(db: Database, org: str, branch: str, start: str, end: str) -> list[dict]:
    """An order the courier brought back is the one invoice cancelled after its own day (owner 04/12). Its day was read and closed with it, in
    the shift and in the day's review, so it stays there, and leaves with every figure it holds on the day it was cancelled, as a return does.
    One row for each of its two days that falls in the period: `at`, and `sign` 1 or -1 of every figure, so the days add up to their month. The invoice
    itself (`one`, and its `lines`) is taken off only where it was counted: the number of a day on which an order of the day before comes back is of the
    invoices made in it, never one less than what stands and never below none. `cost` in EGP, and `unknown`: its lines with none."""
    of_a_day = ("SELECT s.id, s.subtotal, s.total, s.delivery_fee, s.discount_total, s.rounding, s.paid_cash, s.paid_card, s.paid_transfer, s.on_credit, s.created_by,"
                " u.full_name by_name, s.completed_at, s.voided_at FROM sales s LEFT JOIN users u ON u.id=s.created_by"
                " WHERE s.org_id=? AND s.branch_id=? AND s.status='voided' AND s.sale_no IS NOT NULL AND s.voided_at IS NOT NULL AND ")
    p, out = (org, branch, start, end), []
    for r in db.all(f"{of_a_day}s.completed_at>=? AND s.completed_at<? UNION {of_a_day}s.voided_at>=? AND s.voided_at<?", p + p):
        if _local_date(r["completed_at"]) == _local_date(r["voided_at"]):
            continue
        took = db.all("SELECT l.id line, a.unit_cost, a.qty_base FROM sale_lines l JOIN sale_allocations a ON a.sale_line_id=l.id WHERE l.org_id=? AND l.sale_id=?", (org, r["id"]))
        of = {**r, "lines": len({a["line"] for a in took}), "cost": sum((Decimal(a["unit_cost"]) * a["qty_base"] for a in took if a["unit_cost"] is not None), Decimal(0)),
              "unknown": sum(inventory.no_cost(a["unit_cost"]) for a in took), "one": 1}
        uncounted = {"one": 0, "lines": 0} if r["completed_at"] < start else {}
        out += [{**of, "at": at, "sign": sign, **more} for at, sign, more in ((r["completed_at"], 1, {}), (r["voided_at"], -1, uncounted)) if start <= at < end]
    return out


def of_an_earlier_day(late: list[dict], start: str) -> dict:
    """Of `cancelled_later`, what leaves this period and was sold before it: how many and how much, for the line that says why the figure is less."""
    back = [x for x in late if x["sign"] < 0 and x["completed_at"] < start]
    return {"n": len(back), "total": sum(x["total"] for x in back)}


def outstanding_value(allocs: list[dict], kept: dict, bp: int, line_total: int | None, line_id: str,
                      history: list[dict], fixed: int = 0) -> int:
    """What is still paid for the kept units of a line: its recorded total minus the refunds already booked
    for it. The one reference for returns and reports, so they never disagree (#331): a return booked under
    the rule before #324 M1 valued kept units differently, and `kept_value` alone no longer matches it.
    Without a recorded total, or a history that does not explain the units returned: `kept_value`."""
    if line_total is None:
        return kept_value(allocs, kept, bp, None, fixed=fixed)
    if all(kept[a["id"]] == a["qty_base"] for a in allocs):
        return line_total
    replay = {a["id"]: a["qty_base"] for a in allocs}
    refunded = 0
    for after in history:
        qty = int((after.get("lines") or {}).get(line_id) or 0)
        if not qty:
            continue
        if line_id in (after.get("line_refunds") or {}):
            refunded += int(after["line_refunds"][line_id])
            _take(allocs, replay, qty)
        else:                                   # booked before per-line refunds were stored: replay its rule
            old = kept_value(allocs, replay, bp, line_total, price=alloc_gross, fixed=fixed)
            _take(allocs, replay, qty)
            refunded += old - kept_value(allocs, replay, bp, line_total, price=alloc_gross, fixed=fixed)
    if replay != {a["id"]: kept[a["id"]] for a in allocs}:
        return kept_value(allocs, kept, bp, line_total, fixed=fixed)
    return max(0, line_total - refunded)


def unit_price(pack_price: int, pack_size: int) -> int:
    """Piasters per base unit, rounded half-up."""
    return int((Decimal(pack_price) / pack_size).quantize(Decimal("1"), ROUND_HALF_UP))


def retail_value(qty: int, pack_price: int, pack_size: int) -> int:
    """What `qty` base units sell for at the shelf price: the sale's own rule (whole packs at the pack
    price, the rest at `unit_price`), so a report shows the money a sale would take, not a new rounding."""
    ps = max(1, pack_size or 1)
    return alloc_gross(qty, {"unit_price": unit_price(pack_price, ps), "pack_price": pack_price, "pack_size": ps})


def _named(lines: list[dict]) -> str:
    """The items of some lines in a sentence: three names at the most."""
    names = list(dict.fromkeys(f"«{l['item']['name']}»" for l in lines))
    return "، ".join(names[:3]) + ("…" if len(names) > 3 else "")


def qty_words(qty: int, item: dict) -> str:
    """Base units in the item's own words, the screen's rule (`fmtStock`): «3 علبة + 2 شريط», «2 شريط», «0»."""
    ps = max(1, item.get("pack_size") or 1)
    unit = item.get("base_unit_name") or "unit"
    unit = "وحدة" if unit == "unit" else unit
    if qty == 0:
        return "0"
    if ps <= 1:
        return f"{qty} {unit}"
    pack = item.get("pack_unit_name") or "pack"
    pack = "علبة" if pack == "pack" else pack
    whole, rest = divmod(qty, ps)
    return " + ".join(x for x in (f"{whole} {pack}" if whole else "", f"{rest} {unit}" if rest else "") if x)


def _piasters(worth: Decimal | None) -> Decimal | None:
    """Pounds as piasters, still exact."""
    return None if worth is None else worth * 100


def cost_piasters(cost: Decimal) -> int:
    """An exact cost in piasters (from the decimal average cost) as whole piasters, half up: the rule
    the sale already uses for a line's cost (below-cost warning)."""
    return int(cost.to_integral_value(ROUND_HALF_UP))



def _parts_key(parts) -> list:
    """The confirmed money parts of a return, compared by way, wallet and amount (order-free)."""
    try:
        return sorted((str(p.get("method")), p.get("channel_id") or "", int(p.get("amount") or 0)) for p in parts or [])
    except (AttributeError, TypeError, ValueError):
        raise ValidationFailed(msg("sale.return_parts_invalid")) from None

class Sales:
    def __init__(self, db: Database, today: date | None = None):
        self.db = db
        self.today = today or local_today()      # the pharmacy's day, not the PC's (app/core/clock.py)
        self.safety = SafetyEngine(db)

    # ------------------------------------------------------------ customers
    def create_customer(self, ctx: Context, *, name: str, phone: str | None = None,
                        credit_limit: int = 0, notes: str | None = None, **more) -> str:
        from . import customers as cu
        ctx.require("customers.manage")
        if not name.strip():
            raise ValidationFailed(msg("customer.name_required"))
        if credit_limit < 0:
            raise ValidationFailed(msg("sale.credit_limit_negative"))
        d = {"name": name.strip(), "phone": cu.clean_phone(phone), "notes": notes or None}
        for k in ("name_alt", "address1", "address2"):
            d[k] = str(more.get(k) or "").strip() or None
        for k in ("phone2", "phone3"):
            d[k] = cu.clean_phone(more.get(k))
        cid = new_id()
        with self.db.transaction():
            cu.check_phones(self.db, ctx.org_id, [d[k] for k in ("phone", "phone2", "phone3") if d[k]])
            self.db.execute(f"INSERT INTO customers (id, org_id, credit_limit, {', '.join(d)}) VALUES (?,?,?{',?' * len(d)})",
                            (cid, ctx.org_id, credit_limit, *d.values()))
            audit.record(self.db, ctx, "customer.create", "customer", cid,
                         after={"name": name, "credit_limit": credit_limit})
        return cid

    def _needs_credit_permission(self, ctx: Context, sale: dict, fresh_credit: int, all_credit: int) -> bool:
        """New debt needs sales.credit; spending what the customer paid ahead (a negative balance, kept change)
        does not (Codex P2 on #790). The balance after posting counts every credit the sale posts, an exchange's
        offset of its own refund too (Codex P1 on #790). Asked again under the posting lock."""
        if not fresh_credit or sale.get("contract_id") or ctx.can("sales.credit"):
            return False
        from . import credit_only
        if credit_only.is_marked(self.db, ctx.org_id, sale.get("customer_id")):
            return False        # «آجل فقط» is the owner's standing decision for this customer, like a contract
        cust = sale.get("customer_id")
        return not cust or self.balance(ctx, cust) + all_credit > 0

    def balance(self, ctx: Context, customer_id: str) -> int:
        return int(self.db.one("SELECT coalesce(sum(amount),0) b FROM customer_ledger WHERE org_id=?"
                               " AND customer_id=?", (ctx.org_id, customer_id))["b"])

    COLLECTION_METHODS = {"cash": "نقدًا", "card": "بطاقة", "transfer": "محفظة إلكترونية"}

    def customer_payment(self, ctx: Context, customer_id: str, amount: int, note: str | None = None,
                         method: str = "cash", channel_id: str | None = None, place: str | None = None) -> int:
        """What a customer pays of his account; returns what is left on it. `place`, where the cash is: 'drawer' (or nothing said) is the
        open drawer, 'treasury' the main treasury (owner's request, 25/12/2026). Money that never was in the drawer asks for no
        shift and moves none; it is taken by whoever may move the treasury's money and see it."""
        from ..finance import money
        ctx.require("customers.manage")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValidationFailed(msg("sale.amount_positive"))
        # a place is said of cash alone: a card's or a wallet's money goes to the account its channel is tied to
        if method not in self.COLLECTION_METHODS or place not in ((None, "", money.DRAWER, "treasury") if method == "cash" else (None, "")):
            raise ValidationFailed(msg("sale.payment_method"))
        into_treasury = place == "treasury"
        if into_treasury:
            ctx.require("cash.manage")
            ctx.require("cash.see_expected")
        with self.db.transaction():
            who = self.db.one("SELECT name FROM customers WHERE id=? AND org_id=?", (customer_id, ctx.org_id))
            if not who:
                raise NotFound(msg("sale.customer_not_found"))
            # under the write lock: two screens together cannot collect more than the customer owes
            owed = self.balance(ctx, customer_id)
            if amount > owed:
                raise ValidationFailed(
                    msg("sale.collect_over_due").format(due=egp(owed)) if owed > 0
                    else msg("sale.collect_nothing_due"),
                    code="over_collection", details={"balance": owed, "amount": amount})
            ch = None
            if method != "cash" and channel_id:
                ch = self.db.one("SELECT id, name FROM payment_channels WHERE id=? AND org_id=? AND kind=?",
                                 (channel_id, ctx.org_id, method))
                if not ch:
                    raise ValidationFailed(msg("sale.payment_channel_missing"))
            treasury = money.treasury_id(self.db, ctx) if into_treasury else None
            if method == "cash" and not treasury:
                cash.record(self.db, ctx, amount, "customer_payment", customer_id, note)
            # how it was paid stays with the row (no column for it): a card collection has no drawer movement. The treasury by the words of the
            # list it was chosen from: whoever opens the customer's page reads them, and the name the owner gave his account is his
            said = (str(note).strip() if note else "")[:200]
            how = (self.COLLECTION_METHODS[method] + (f" ({ch['name']})" if ch else "") + (f" في {money.TREASURY_NAME}" if treasury else "")
                   + (f" — {said}" if said else ""))
            lid = new_id()
            self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, note,"
                            " created_by) VALUES (?,?,?,?, 'payment', ?, ?)",
                            (lid, ctx.org_id, customer_id, -amount, how, ctx.user_id))
            if method != "cash":                      # card / wallet money lands in its own account (F105)
                money.receive(self.db, ctx, method, ch["id"] if ch else None, amount, "customer_payment",
                              ref_type="customer_ledger", ref_id=lid, note=how)
            elif treasury:                            # its statement says who paid
                money.collect(self.db, ctx, treasury, amount, ref_id=lid, note=who["name"] + (f" — {said}" if said else ""))
            audit.record(self.db, ctx, "customer.payment", "customer", customer_id,
                         after={"amount": amount, "method": method, **({"place": "treasury"} if treasury else {})})
        return self.balance(ctx, customer_id)

    # ------------------------------------------------------------ draft
    def create(self, ctx: Context, customer_id: str | None = None) -> str:
        ctx.require("sales.create")
        if not ctx.branch_id:
            raise ValidationFailed(msg("sale.branch_required"))
        if customer_id and not self.db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?",
                                           (customer_id, ctx.org_id)):
            raise NotFound(msg("sale.customer_not_found"))
        sid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO sales (id, org_id, branch_id, customer_id, created_by)"
                            " VALUES (?,?,?,?,?)", (sid, ctx.org_id, ctx.branch_id, customer_id, ctx.user_id))
        return sid

    def _draft(self, ctx: Context, sid: str) -> dict:
        s = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
        if not s:
            raise NotFound(msg("sale.invoice_not_found"))
        if s["status"] != "draft":
            raise Conflict(msg("sale.invoice_closed"), code="not_draft")
        # before any write: an open invoice is changed by its own seller, or by someone with sales.totals (a
        # supervisor taking the till over). sales.return_others does not open someone else's draft (Codex audit 4).
        self._may_edit(ctx, dict(s))
        ctx.still_as_shown(sid, s["version"])
        return dict(s)

    def _stock_rows(self, ctx: Context, branch_id: str, item_id: str, owner: str = "pharmacy") -> list[dict]:
        """Batches with stock, FEFO, each marked `expired` and `recalled` (a recall the pharmacy confirmed
        for this batch: status 'confirmed'; 'pending' and 'not_ours' do not hold the stock, and 'handled'
        holds only units of the lot that came in after it was handled: the same recalled lot received again
        by any way, a purchase, a return or a count, #324 S1). Compared at the ledger's millisecond precision,
        a receipt in the same millisecond as the decision counts as after it (the safe side). A batch owned
        by the hospital (0039: E-Stock's store 2, owner 19/11) is never the pharmacy's to sell: left out. `owner`
        'hospital' (0055, owner 04/12/2026): an invoice of the Hikma hospital's store takes its lots only."""
        return self._stock_many(ctx, branch_id, [item_id], owner)[item_id]

    def _stock_many(self, ctx: Context, branch_id: str, item_ids, owner: str = "pharmacy") -> dict[str, list[dict]]:
        """`_stock_rows` of many items in one question: {item: the same rows, in the same order}."""
        if owner not in STORES:
            raise ValidationFailed(msg("sale.warehouse_unknown"))
        if not hasattr(self, "_owner_sql"):      # 0039 present? (a database before it has no batch owner)
            columns = {r["name"] for r in self.db.all("PRAGMA table_info(batches)")}
            self._owner_sql = " AND coalesce(b.owner,'pharmacy')=?" if "owner" in columns else ""
            self._batch_order = ", b.created_at, b.price_variant, sb.batch_key" if "price_variant" in columns else ""
        recalled_lot = (
            " AND m.batch_id IN (SELECT rb.id FROM batches rb WHERE rb.org_id=sb.org_id AND rb.item_id=sb.item_id"
            " AND rb.batch_no=b.batch_no AND rb.expiry_date IS b.expiry_date"
            " AND (rb.id=b.id OR b.batch_no<>''))"
            if self._batch_order else " AND m.batch_id=sb.batch_key"
        )
        rows = self.db.all(
            "SELECT sb.item_id, sb.batch_key, sb.qty, b.batch_no, b.expiry_date, b.public_price, " + LAST_DAY + " last_day,"
            " EXISTS (SELECT 1 FROM recall_matches m WHERE m.org_id=sb.org_id AND m.item_id=sb.item_id"
            + recalled_lot + " AND (m.status='confirmed' OR (m.status='handled' AND EXISTS ("
            "              SELECT 1 FROM stock_movements sm WHERE sm.org_id=sb.org_id AND sm.branch_id=sb.branch_id"
            "              AND sm.item_id=sb.item_id AND sm.batch_id=sb.batch_key"
            "              AND sm.qty_delta>0 AND sm.created_at >= strftime('%Y-%m-%dT%H:%M:%fZ', m.decided_at))))) recalled"
            " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id"
            " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id IN (SELECT value FROM json_each(?)) AND sb.qty > 0"
            + self._owner_sql + " ORDER BY b.expiry_date IS NULL, b.expiry_date" + self._batch_order,
            (ctx.org_id, branch_id, json.dumps(list(item_ids)), *((owner,) if self._owner_sql else ())))
        out: dict[str, list[dict]] = {i: [] for i in item_ids}
        if owner != "pharmacy" and not self._owner_sql:
            return out                           # no hospital lots before 0039
        today = self.today.isoformat()
        for r in map(dict, rows):
            last = r.pop("last_day")
            out[r.pop("item_id")].append({**r, "expired": bool(last and last < today)})
        return out

    def _sellable(self, ctx: Context, branch_id: str, item_id: str, owner: str = "pharmacy") -> list[dict]:
        """Batches with stock, FEFO; expired and recalled ones excluded (counted separately)."""
        return [r for r in self._stock_rows(ctx, branch_id, item_id, owner) if not r["expired"] and not r["recalled"]]

    def _held(self, ctx: Context, branch_id: str, item_id: str, owner: str = "pharmacy") -> tuple[int, int, int]:
        """(sellable, expired, recalled) base units; a batch both expired and recalled counts as expired."""
        rows = self._stock_rows(ctx, branch_id, item_id, owner)
        expired = sum(r["qty"] for r in rows if r["expired"])
        recalled = sum(r["qty"] for r in rows if r["recalled"] and not r["expired"])
        return sum(r["qty"] for r in rows) - expired - recalled, expired, recalled

    @staticmethod
    def _short(sellable: int, expired: int, recalled: int, item: dict | None = None) -> Conflict:
        # UX-27: in the item's boxes and strips («10 علبة + 1 شريط»), as the screen shows the stock
        words = (lambda q: qty_words(q, item)) if item else (lambda q: f"{q} وحدة")
        note = msg("sale.stock_available").format(qty=words(sellable))
        if expired:
            note += msg("sale.stock_expired").format(qty=words(expired))
        if recalled:
            note += msg("sale.stock_recalled").format(qty=words(recalled))
        return Conflict(note, code="insufficient_stock",
                        details={"available": sellable, "expired": expired, **({"recalled": recalled} if recalled else {})})

    # ------------------------------------------------------------ the lot of a line (owner 23/12/2026)
    def _tied_elsewhere(self, ctx: Context, sid: str, item_id: str, line_id: str | None) -> dict[str, int]:
        """{lot: the units the OTHER tied lines of this invoice take of it}."""
        return {r["lot_key"]: r["q"] for r in self.db.all(
            "SELECT lot_key, sum(qty_base) q FROM sale_lines WHERE org_id=? AND sale_id=? AND item_id=? AND lot_key IS NOT NULL"
            " AND id IS NOT ? GROUP BY lot_key", (ctx.org_id, sid, item_id, line_id))}

    def _lot_state(self, ctx: Context, s: dict, item_id: str, key: str) -> dict:
        """One lot as it stands now: {key, expiry_date, batch_no, qty, state}; state 'ok', 'expired', 'recalled' or 'gone'
        (nothing left of it, or a lot that is not this pharmacy's to sell)."""
        for r in self._stock_rows(ctx, s["branch_id"], item_id, store_of(s)):
            if r["batch_key"] == key:
                return {"key": key, "expiry_date": r["expiry_date"], "batch_no": r["batch_no"], "qty": r["qty"],
                        "state": "expired" if r["expired"] else "recalled" if r["recalled"] else "ok"}
        b = self.db.one("SELECT batch_no, expiry_date FROM batches WHERE id=? AND org_id=? AND item_id=?",
                        (key, ctx.org_id, item_id)) if key else None
        return {"key": key, "expiry_date": b["expiry_date"] if b else None, "batch_no": b["batch_no"] if b else None,
                "qty": 0, "state": "gone"}

    @staticmethod
    def _lot_refusal(lot: dict, item: dict, free: int, need: int) -> Conflict:
        """Why a line tied to this lot cannot have `need` units: never another lot in silence."""
        day = expiry_words(lot["expiry_date"])
        details = {"lot": lot["key"], "state": lot["state"], "free": free, "rest": need - free}
        if lot["state"] == "expired":
            return Conflict(msg("sale.lot_expired", day=day), code="lot_unavailable", details=details)
        if lot["state"] == "recalled":
            return Conflict(msg("sale.lot_recalled", day=day), code="lot_unavailable", details=details)
        if free <= 0:
            return Conflict(msg("sale.lot_gone", day=day), code="lot_unavailable", details=details)
        return Conflict(msg("sale.lot_short", day=day, free=qty_words(free, item)), code="lot_short", details=details)

    def _lot_open(self, s: dict, item) -> None:
        if item["is_service"]:
            raise ValidationFailed(msg("sale.lot_service"))
        if store_of(s) == "hospital":            # its lots have a cost of their own, and the claim reads it
            raise ValidationFailed(msg("sale.lot_hospital"))

    def lots(self, ctx: Context, sid: str, line_id: str) -> dict:
        """The lots one line of an open invoice may be sold from, the nearest expiry first: what is free of each for this line
        and its price. An expired or recalled lot and the hospital's are never among them."""
        ctx.require("sales.pick_lot")
        s = self._draft(ctx, sid)
        l = self.db.one("SELECT * FROM sale_lines WHERE id=? AND sale_id=? AND org_id=?", (line_id, sid, ctx.org_id))
        if not l:
            raise NotFound(msg("sale.line_not_found"))
        item = dict(self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (l["item_id"], ctx.org_id)))
        self._lot_open(s, item)
        taken = self._tied_elsewhere(ctx, sid, l["item_id"], line_id)
        rows = [{"key": b["batch_key"], "expiry_date": b["expiry_date"], "batch_no": b["batch_no"],
                 "qty": b["qty"] - taken.get(b["batch_key"], 0), "price": self._pack_price(b, item)}
                for b in self._sellable(ctx, s["branch_id"], l["item_id"])]
        rows = [r for r in rows if r["qty"] > 0]
        for i, r in enumerate(rows):
            r["nearest"], r["chosen"] = i == 0, r["key"] == l["lot_key"]
        return {"line_id": line_id, "qty_base": l["qty_base"], "lot": l["lot_key"], "lots": rows}

    def _box_recalled(self, ctx: Context, s: dict, item_id: str, batch: str) -> bool:
        """Is the batch printed on the box in his hand recalled, whatever the count says is left of it? A shelf can still hold a
        box that the program has already sold or returned. A recall closed as handled lets go only of what is counted here now."""
        here = [r["recalled"] for r in self._stock_rows(ctx, s["branch_id"], item_id, store_of(s)) if norm_batch(r["batch_no"] or "") == batch]
        states = {r["status"] for r in self.db.all(
            "SELECT DISTINCT m.status, b.batch_no FROM recall_matches m JOIN batches b ON b.id=m.batch_id AND b.org_id=m.org_id"
            " WHERE m.org_id=? AND m.item_id=? AND m.status IN ('confirmed','handled')", (ctx.org_id, item_id))
            if norm_batch(r["batch_no"] or "") == batch}
        return any(here) or "confirmed" in states or ("handled" in states and not here)

    def _box_lot(self, ctx: Context, s: dict, item, box: dict, units: int) -> tuple[str | None, str | None]:
        """The lot of the very box in his hand, read from the square code on it (expiry and batch): (its key, or None for the
        nearest as ever; what to say about it). An expired box, or one of a recalled batch, is refused for everyone, also when the
        code says only its batch. Two prices of one lot are asked about. A batch that could be read two ways (`guessed`) is enough
        to refuse a recalled box and settles no lot."""
        day, batch = box.get("expiry"), norm_batch(box.get("batch") or "")
        try:
            day = date.fromisoformat(day).isoformat() if day else None
        except (TypeError, ValueError):
            day = None
        if day and day < self.today.isoformat():
            raise Conflict(msg("sale.box_expired", day=expiry_words(day)), code="box_expired", details={"expiry": day})
        if batch and self._box_recalled(ctx, s, item["id"], batch):
            raise Conflict(msg("sale.box_recalled", batch=str(box["batch"]).strip()), code="box_recalled")
        if box.get("guessed"):
            batch = ""
        if not day or item["is_service"] or store_of(s) == "hospital" or not ctx.can("sales.pick_lot"):
            return None, None
        taken = self._tied_elsewhere(ctx, s["id"], item["id"], None)
        fits = [b for b in self._sellable(ctx, s["branch_id"], item["id"])
                if (b["expiry_date"] or "")[:7] == day[:7] and b["qty"] - taken.get(b["batch_key"], 0) >= units]
        # the number on the box settles it when the program holds it; a lot that came from the old program carries that
        # program's own counter instead, so a different number is no proof of another lot
        fits = [b for b in fits if batch and norm_batch(b["batch_no"] or "") == batch] or fits
        if not fits:
            return None, msg("sale.box_not_in_stock", day=expiry_words(day))
        prices = {self._pack_price(b, dict(item)) for b in fits}
        if len(prices) > 1:
            raise Conflict(msg("sale.box_two_prices", day=expiry_words(day)), code="lot_choose", details={"lots": [
                {"key": b["batch_key"], "expiry_date": b["expiry_date"], "batch_no": b["batch_no"], "price": self._pack_price(b, dict(item)),
                 "qty": b["qty"] - taken.get(b["batch_key"], 0), "nearest": False, "chosen": False} for b in fits]})
        return fits[0]["batch_key"], None

    def _tie(self, ctx: Context, s: dict, l, item, key: str | None, qty: int, rest: bool) -> int:
        """Tie line `l` to lot `key` (None = back to the nearest) for `qty` units, under the caller's write lock. More than the lot
        has: refused, or, by his choice (`rest`), the remainder goes on a second, automatic line. The units the line keeps."""
        if key is None:
            self.db.execute("UPDATE sale_lines SET lot_key=NULL, lot_by=NULL WHERE id=? AND org_id=?", (l["id"], ctx.org_id))
            return qty
        if not isinstance(key, str):
            raise ValidationFailed(msg("sale.lot_unknown"))
        lot = self._lot_state(ctx, s, l["item_id"], key)
        free = lot["qty"] - self._tied_elsewhere(ctx, s["id"], l["item_id"], l["id"]).get(key, 0) if lot["state"] == "ok" else 0
        if qty > free and not (rest and free > 0):
            raise self._lot_refusal(lot, dict(item), free, qty)
        if key != l["lot_key"]:
            self.db.execute("UPDATE sale_lines SET lot_key=?, lot_by=? WHERE id=? AND org_id=?", (key, ctx.approver_id or ctx.user_id, l["id"], ctx.org_id))
        if qty <= free:
            return qty
        n = self.db.one("SELECT max(line_no)+1 n FROM sale_lines WHERE sale_id=? AND org_id=?", (s["id"], ctx.org_id))["n"]
        kept = prorate(l["discount_amount"], free, qty)             # an EGP discount follows the units, to the piaster
        self.db.execute("INSERT INTO sale_lines (id, sale_id, org_id, line_no, item_id, qty_base, discount_bp, discount_amount,"
                        " discount_source, discount_by, discount_approved_by, discount_approved_bp, price_set, price_was, price_by,"
                        " price_note, partial_pack)"
                        " SELECT ?, sale_id, org_id, ?, item_id, ?, discount_bp, ?, discount_source, discount_by,"
                        " discount_approved_by, discount_approved_bp, price_set, price_was, price_by, price_note, ? FROM sale_lines"
                        " WHERE id=? AND org_id=?",
                        (new_id(), n, qty - free, l["discount_amount"] - kept, 1 if (qty - free) % item["pack_size"] else 0, l["id"], ctx.org_id))
        self.db.execute("UPDATE sale_lines SET discount_amount=? WHERE id=? AND org_id=?", (kept, l["id"], ctx.org_id))
        return free

    def add_line(self, ctx: Context, sid: str, item_id: str, *, packs: int = 0, units: int = 0,
                 discount_bp: int = 0, client_ref: str | None = None, lot: str | None = None,
                 box: dict | None = None) -> dict:
        """client_ref: id generated by the cashier screen per scan; a retried or
        double-clicked request with the same ref does not add a second line.
        lot: sold from this lot only. box: what the square code on the box says of itself ({'expiry', 'batch', 'guessed'}), which ties the
        line to its lot by itself."""
        ctx.require("sales.create")
        if client_ref and (',' in client_ref or len(client_ref) > 64):
            raise ValidationFailed(msg("sale.client_ref_invalid"))
        if packs < 0 or units < 0 or packs + units == 0:
            raise ValidationFailed(msg("sale.qty_invalid"))
        if discount_bp:
            if not 0 < discount_bp <= 10000:
                raise ValidationFailed(msg("sale.discount_pct_invalid"))
            if discount_bp > ctx.discount_limit_bp:
                raise discount_denied(self.db, ctx, discount_bp)
        with self.db.transaction():
            # M-001 v2: the repeat check runs inside the write transaction (it holds the write lock), so two
            # requests with the same client_ref arriving together can never both add the line
            if client_ref and self.db.one("SELECT 1 FROM sale_lines WHERE sale_id=? AND org_id=?"
                                          " AND instr(',' || client_ref || ',', ?) > 0",
                                          (sid, ctx.org_id, f",{client_ref},")):
                return self.get(ctx, sid)
            s = self._draft(ctx, sid)
            losses = self._discount_losses(ctx, sid)
            item = self.db.one("SELECT * FROM items WHERE id=? AND org_id=? AND status='active'",
                               (item_id, ctx.org_id))
            if not item:
                raise NotFound(msg("sale.item_not_found"))
            if item["hidden"] and not ctx.allowed("items.hidden"):
                raise NotFound(msg("sale.item_not_found"))
            qty = packs * item["pack_size"] + units
            already = self.db.one("SELECT coalesce(sum(qty_base),0) q FROM sale_lines WHERE sale_id=?"
                                  " AND item_id=?", (sid, item_id))["q"]
            said = None
            if lot is None and isinstance(box, dict):
                lot, said = self._box_lot(ctx, s, item, box, qty)
            elif lot is not None:
                ctx.require("sales.pick_lot")
                self._lot_open(s, item)
            sellable, expired, recalled = (10 ** 9, 0, 0) if item["is_service"] else self._held(ctx, s["branch_id"], item_id, store_of(s))
            if already + qty > sellable:
                raise self._short(sellable, expired, recalled, dict(item))
            if store_of(s) == "hospital" and not item["is_service"]:      # its lots must have a cost (review F3)
                self._plan(ctx, s, {"item_id": item_id, "qty_base": already + qty}, dict(item))
            # the same item again (scanned twice, quick button tapped twice) goes on its line, so whole
            # packs are priced as packs and not as loose units on separate lines
            # only into a line with the same discount (final review P2-3): units scanned without a discount never
            # take a discount someone typed (or approved) for the line before. A contract line takes them: the
            # contract's discount is the customer's on every unit and is set again below.
            # and only into a line of the same lot: a plain scan never joins a line tied to one (owner 23/12/2026), nor one whose
            # price was changed: that price is for that line's units alone
            same = self.db.one("SELECT * FROM sale_lines WHERE org_id=? AND sale_id=? AND item_id=? AND lot_key IS ? AND price_set IS NULL"
                               " AND ((discount_bp=? AND coalesce(discount_source, '')<>'contract')"
                               "      OR (?=0 AND discount_source='contract'))"
                               " ORDER BY line_no DESC LIMIT 1", (ctx.org_id, sid, item_id, lot, discount_bp, discount_bp))
            if same:
                total = same["qty_base"] + qty
                if lot is not None:
                    self._tie(ctx, s, same, item, lot, total, False)
                refs = ",".join(filter(None, [*(same["client_ref"] or "").split(",")[-19:], client_ref])) or None
                self.db.execute("UPDATE sale_lines SET qty_base=?, partial_pack=?, client_ref=? WHERE id=?",
                                (total, 1 if total % item["pack_size"] else 0, refs, same["id"]))
                if s["customer_id"]:
                    from . import contracts
                    contracts.apply(self.db, sid)
                self.db.execute("UPDATE sales SET version=version+1 WHERE id=?", (sid,))
                out = self._check_below_cost(ctx, sid, losses)       # a cheaper batch can take the line under cost
                return {**out, "said": said} if said else out
            n = self.db.one("SELECT coalesce(max(line_no),0)+1 n FROM sale_lines WHERE sale_id=?", (sid,))["n"]
            partial, line_id = 1 if units % item["pack_size"] else 0, new_id()
            self.db.execute("INSERT INTO sale_lines (id, sale_id, org_id, line_no, item_id, qty_base,"
                            " discount_bp, partial_pack, client_ref, discount_by, discount_approved_by)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (line_id, sid, ctx.org_id, n, item_id, qty, discount_bp, partial,
                             client_ref, ctx.user_id if discount_bp else None,
                             ctx.approver_id if discount_bp and ctx.discount_limit_bp > ctx.max_discount_bp
                             else None))
            if lot is not None:
                self._tie(ctx, s, self.db.one("SELECT * FROM sale_lines WHERE id=? AND org_id=?", (line_id, ctx.org_id)), item, lot, qty, False)
            if s["customer_id"]:
                from . import contracts
                contracts.apply(self.db, sid)
            self.db.execute("UPDATE sales SET version=version+1 WHERE id=?", (sid,))
            out = self._check_below_cost(ctx, sid, losses)
            return {**out, "said": said} if said else out

    def remove_line(self, ctx: Context, sid: str, line_id: str) -> dict:
        ctx.require("sales.create")
        with self.db.transaction():
            s = self._draft(ctx, sid)
            losses = self._discount_losses(ctx, sid)
            gone = self._tab_value(ctx, sid, line_id)
            n = self.db.execute("DELETE FROM sale_lines WHERE id=? AND sale_id=?", (line_id, sid)).rowcount
            if not n:
                raise NotFound(msg("sale.line_not_found"))
            self._audit_tab_loss(ctx, s, "sale.line_removed", gone)       # SEC8: a removed item leaves a trace
            # the same invoice discount is a bigger share of a smaller invoice: an approval given before no longer
            # counts; completion asks again when it passes the limit (review of update 1)
            self.db.execute("UPDATE sales SET version=version+1, invoice_discount_approved_by=NULL,"
                            " invoice_discount_approved_bp=NULL WHERE id=?", (sid,))
            return self._check_below_cost(ctx, sid, losses)     # the invoice discount now sits on fewer lines

    # ------------------------------------------------------------ pricing preview
    @staticmethod
    def _pack_price(batch: dict, item: dict) -> int | None:
        price = batch["public_price"] if batch["batch_key"] else item.get("untracked_public_price")
        return item["public_price"] if price is None else price

    def _plan(self, ctx: Context, s: dict, line: dict, item: dict, used: dict | None = None,
              *, batches: list[dict] | None = None) -> list[dict]:
        """`used` (preview of a draft): units the earlier lines of this invoice already take from each batch,
        so a second line of the same item is priced from the batch it will really leave from. At completion
        the earlier lines have already left the stock, so nothing is passed. A line tied to a lot takes from it alone:
        the callers plan the tied lines first (`tied_first`)."""
        need, lot, asked = line["qty_base"], lot_of(line), price_asked(line)
        if item.get("is_service"):          # sold without stock: one allocation, no batch, no movement
            pp = item["public_price"] if asked is None else asked
            return [{"batch_id": None, "batch_no": None, "expiry_date": None, "qty": need,
                     "unit_price": unit_price(pp, item["pack_size"]) if pp is not None else None,
                     "pack_price": pp, "pack_size": item["pack_size"], "price_source": "item" if asked is None else "changed",
                     "list_price": None if asked is None else item["public_price"]}]
        plan = []
        for b in batches if batches is not None else self._sellable(ctx, s["branch_id"], line["item_id"], store_of(s)):
            if need == 0:
                break
            if lot is not None and b["batch_key"] != lot:
                continue
            free = b["qty"] - (used.get((line["item_id"], b["batch_key"]), 0) if used is not None else 0)
            take = min(need, free)
            if take <= 0:
                continue
            if used is not None:
                used[(line["item_id"], b["batch_key"])] = used.get((line["item_id"], b["batch_key"]), 0) + take
            if store_of(s) == "hospital":
                from ..inventory.hospital_store import lot_cost
                if lot_cost(self.db, ctx.org_id, b["batch_key"] or None) is None:     # review F3/F4 on #620
                    raise Conflict(msg("sale.hospital_batch_no_cost"),
                                   code="hospital_lot_no_cost")
            registered = self._pack_price(b, item)
            pack_price = registered if asked is None else asked          # a price typed for this line alone
            plan.append({"batch_id": b["batch_key"] or None, "batch_no": b["batch_no"],
                         "expiry_date": b["expiry_date"], "qty": take,
                         "unit_price": unit_price(pack_price, item["pack_size"]) if pack_price is not None else None,
                         "pack_price": pack_price, "pack_size": item["pack_size"],
                         "price_source": "changed" if asked is not None else "batch" if b["public_price"] is not None else "item",
                         "list_price": None if asked is None else registered})
            need -= take
        if need and lot is not None:
            raise self._lot_refusal(self._lot_state(ctx, s, line["item_id"], lot), item, line["qty_base"] - need, line["qty_base"])
        if need:
            raise Conflict(msg("sale.stock_gone"), code="insufficient_stock")
        return plan

    def quote_items(self, ctx: Context, sid: str, items: list[dict]) -> None:
        """Quote the next POS add and show which public prices are on the sellable shelf."""
        ctx.require("sales.create")
        sale = self._draft(ctx, sid)
        draft_lines = {}
        for r in self.db.all("SELECT item_id, qty_base, discount_bp, discount_source, lot_key, price_set FROM sale_lines"
                             " WHERE org_id=? AND sale_id=? ORDER BY line_no", (ctx.org_id, sid)):
            draft_lines.setdefault(r["item_id"], []).append(dict(r))
        for item in items:
            iid, size, public = item["id"], item["pack_size"], item["public_price"]
            if item["is_service"]:
                item.update(next_pack_price=public, next_unit_price=unit_price(public, size) if public is not None else None,
                            price_stock=[], available_qty=None)
                continue
            batches = self._sellable(ctx, sale["branch_id"], iid, store_of(sale))
            prices = {}
            for batch in batches:
                price = self._pack_price(batch, item)
                prices[price] = prices.get(price, 0) + batch["qty"]
            lines = draft_lines.get(iid, [])
            target = next((i for i in reversed(range(len(lines))) if lines[i]["lot_key"] is None and lines[i]["price_set"] is None and
                           (not lines[i]["discount_bp"] or lines[i]["discount_source"] == "contract")), len(lines))
            quantities = [l["qty_base"] for l in lines] + [0]
            order = sorted(range(len(quantities)), key=lambda i: i == len(lines) or lines[i]["lot_key"] is None)     # tied first
            available = max(0, sum(prices.values()) - sum(quantities))

            def gross(add):
                used, total = {}, 0
                for i in order:
                    qty = quantities[i] + (add if i == target else 0)
                    if not qty:
                        continue
                    try:                         # each line with its own lot and its own price: a price typed for it does not move with the lots
                        plan = self._plan(ctx, sale, {**(lines[i] if i < len(lines) else {}), "item_id": iid, "qty_base": qty}, item, used, batches=batches)
                    except Conflict:             # a tied line whose lot has gone takes nothing: its own row says so
                        continue
                    if any(a["unit_price"] is None for a in plan):
                        return None
                    total += line_gross((a["qty"], a) for a in plan)
                return total

            base = gross(0) if sum(quantities) <= sum(prices.values()) else None

            def quote(qty):
                after = gross(qty) if base is not None and available >= qty else None
                return after - base if after is not None else None

            item.update(next_pack_price=quote(size), next_unit_price=quote(1), available_qty=available,
                        stock_qty=sum(prices.values()),
                        price_stock=[{"price": price, "qty": qty} for price, qty in prices.items()])

    def get(self, ctx: Context, sid: str) -> dict:
        ctx.require("sales.read")
        s = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
        if not s:
            raise NotFound(msg("sale.invoice_not_found"))
        s = dict(s)
        self._may_view(ctx, s)
        if s["status"] != "draft":               # who sold it, and at which drawer: an odd invoice begins with this question (the owner's day, 23/12/2026)
            s["sold_by"] = (self.db.one("SELECT full_name FROM users WHERE id=?", (s["created_by"],)) or {"full_name": None})["full_name"]
            s["sold_at"] = (self.db.one("SELECT r.name FROM cash_shifts h JOIN registers r ON r.id=h.register_id AND r.org_id=h.org_id WHERE h.id=? AND h.org_id=?",
                                        (s.get("shift_id"), ctx.org_id)) or {"name": None})["name"]
        lines = []
        subtotal = discount = 0
        used: dict = {}
        elsewhere: dict = {}     # note only: units of each item held in the branch's OTHER open invoices; no reservation
        rows = self.db.all("SELECT * FROM sale_lines WHERE sale_id=? ORDER BY line_no", (sid,))
        # each table is asked once for all the lines, not again for each line: an open invoice is read at every change
        # (`+org_id`: by the items' own ids; the index of the pharmacy would walk its whole list of items)
        items = {r["id"]: r for r in self.db.all("SELECT * FROM items WHERE +org_id=? AND id IN (SELECT item_id"
                                                 " FROM sale_lines WHERE sale_id=?)", (ctx.org_id, sid))}
        cats = {r["id"]: r for r in self.db.all("SELECT id, name, mark, no_return FROM categories WHERE org_id=?",
                                                (ctx.org_id,))} if rows else {}
        shelf: dict = {}         # what can be sold of each item, for an open invoice
        if s["status"] == "draft" and rows:
            elsewhere = {r["item_id"]: r["q"] for r in self.db.all(
                "SELECT l.item_id, sum(l.qty_base) q FROM sales o JOIN sale_lines l ON l.sale_id=o.id AND l.org_id=o.org_id"
                " WHERE o.org_id=? AND o.branch_id=? AND o.status='draft' AND o.id<>? GROUP BY l.item_id",
                (ctx.org_id, s["branch_id"], sid))}
            goods = [i for i, it in items.items() if not it["is_service"]]
            shelf = {i: [r for r in lots if not r["expired"] and not r["recalled"]]
                     for i, lots in (self._stock_many(ctx, s["branch_id"], goods, store_of(s)) if goods else {}).items()}
        plans: dict = {}         # an open invoice's lines, each with the lots it takes: the tied ones first
        for l in tied_first(rows) if s["status"] == "draft" else ():
            try:
                plans[l["id"]] = self._plan(ctx, s, l, dict(items[l["item_id"]]), used, batches=shelf.get(l["item_id"]))
            except Conflict as e:
                plans[l["id"]] = e
        for l in rows:
            l = dict(l)
            item = dict(items[l["item_id"]])
            if elsewhere.get(l["item_id"]):
                l["other_open_qty"] = elsewhere[l["item_id"]]
            cat = cats.get(item.get("category_id"))
            l["item"] = {"name": item["name_en"] or item["name_ar"], "name_en": item["name_en"],
                         "name_ar": item["name_ar"], "strength": item["strength_norm"],
                         "form": item["dosage_form"], "pack_size": item["pack_size"],
                         "pack_question": pack_question(item["dosage_form"], item["name_en"], item["name_ar"]),
                         "base_unit": item["base_unit_name"], "pack_unit": item["pack_unit_name"],
                         "active_ingredient": item["active_ingredient"],
                         "rx_required": bool(item.get("rx_required")), "misuse_risk": bool(item.get("misuse_risk")),
                         "sale_note": item.get("sale_note"), "is_service": bool(item.get("is_service")),
                         "hide_on_receipt": bool(item.get("hide_on_receipt")),
                         "mark": cat["mark"] if cat else None, "no_return": bool(cat["no_return"]) if cat else False}
            if s["status"] == "draft" and not item["is_service"] and ctx.can("inventory.read"):
                # U2-12: what the shelf holds now (sellable units), shown plain on the line
                l["item"]["stock"] = sum(r["qty"] for r in shelf[l["item_id"]])
            if s["status"] == "draft":
                plan = plans[l["id"]]
                if isinstance(plan, Conflict):
                    plan, l["problem"] = [], "insufficient_stock"
                # boxes of it that stand on the shelf at another price than this line's: the one in his hand may be one of them
                here = {a["pack_price"] if l["price_set"] is None else a["list_price"] for a in plan}
                others: dict = {}
                for r in shelf.get(l["item_id"], ()) if plan and not item["is_service"] else ():
                    price = self._pack_price(r, item)
                    if price is not None and price not in here:
                        others[price] = others.get(price, 0) + r["qty"]
                if others:
                    size, stock = item["pack_size"], ctx.can("inventory.read")      # how much stands there is for whoever may read the stock; the price is on the box
                    l["other_prices"] = [{"price": p, **({"qty": q} if stock else {}), **({"unit": unit_price(p, size)} if size > 1 else {})} for p, q in others.items()]
                if l["lot_key"] is not None:           # what stands of the lot he chose, for the line's own words
                    l["lot"] = self._lot_state(ctx, s, l["item_id"], l["lot_key"])
                    if l.get("problem"):
                        l["problem"] = "lot"
            else:
                plan = [dict(a) for a in self.db.all(
                    "SELECT a.*, b.batch_no, b.expiry_date FROM sale_allocations a LEFT JOIN batches b"
                    " ON b.id=a.batch_id WHERE a.sale_line_id=?", (l["id"],))]
                for a in plan:
                    a["qty"] = a.pop("qty_base")
                    if not ctx.can("costs.read"):
                        a.pop("unit_cost", None)     # the average cost is not the cashier's to see (#324 X13)
            l["allocations"] = plan
            if (s["status"] == "draft" and ctx.can("costs.read") and not item["is_service"]
                    and l["item"].get("stock", 0) > item["pack_size"]):
                # the lots behind the balance, nearest expiry first, when there is more than one pack: costs.read
                # only (the cashier's screen is unchanged); `sells` marks the lots this line takes from
                taking = {a.get("batch_id") for a in plan}
                l["item"]["batches"] = [{"expiry_date": r["expiry_date"], "qty": r["qty"], "sells": (r["batch_key"] or None) in taking}
                                        for r in shelf[l["item_id"]]]
            if any(a.get("unit_price") is None for a in plan):
                l["problem"] = "no_price"
            priced = [a for a in plan if a.get("unit_price") is not None]
            per_batch = False
            if s["status"] != "draft":
                per_batch = _rule_as_sold([{**a, "qty_base": a["qty"]} for a in priced],
                                          l["discount_bp"], l["line_total"], line_fixed(l)) is _per_batch_gross
            l["official_prices"] = official_prices(priced, per_batch=per_batch)
            gross = sum(p["gross"] for p in l["official_prices"])
            disc = discount_of(gross, l["discount_bp"])
            if s["status"] == "draft":
                disc += min(l["discount_amount"], gross - disc)      # a fixed EGP discount, never past the line
                l["invoice_share"] = 0                               # set below, over the whole invoice
            else:
                disc += line_fixed(l)
            l["gross"], l["discount"], l["net"] = gross, disc, gross - disc
            if l["price_set"] is not None:           # changed for this line alone: what it was, what it became, and who did it
                if s["status"] == "draft":
                    l["price_cut"] = price_cut(priced, gross) if priced else 0
                who = self.db.one("SELECT full_name FROM users WHERE id=?", (l["price_by"],)) if l["price_by"] else None
                l["price_by_name"] = who["full_name"] if who else None
            if any(a.get("expiry_date") and (date.fromisoformat(a["expiry_date"]) - self.today).days
                   < NEAR_EXPIRY_DAYS for a in plan):
                l["near_expiry"] = True
            if s["status"] == "draft" and any((a.get("expiry_date") or "")[:7] == self.today.isoformat()[:7] for a in plan):
                l["last_month"] = True       # still sold (owner 23/12/2026), and most customers take the printed month for expired
            subtotal += gross
            discount += disc
            lines.append(l)
        if s["status"] == "draft":
            add = invoice_discount_shares(s, lines)
            discount += add
            if ctx.can("costs.read"):     # what the screen shows for the line, so it does no discount math itself
                for l in lines:
                    l["line_discount"] = l["discount"] - l["invoice_share"]
                    l["line_discount_bp"] = equivalent_bp(l["line_discount"], l["gross"])
            if ctx.is_owner:
                # owner 20/12/2026: «إظهار للمالك نسبة خصم الأصناف و سعر الشراء او التكلفة». Each line carries what
                # it costs him and what it leaves, so the margin is in front of him on the invoice he is writing.
                # OWNER ONLY — not a permission another account can be granted: no other role reads the cost here.
                # Read-only figures for the screen: no price, stock or money rule moves.
                self._owner_line_costs(ctx, s, lines, shelf, items)
        from ..printing import settings as ps
        s["line_order"] = line_order(self.db, ctx.org_id)
        s["lines"] = sort_lines(lines, s["line_order"], ps.get(self.db, ctx.org_id).get("names", "en"))
        if s["status"] == "draft":
            s["subtotal"], s["discount_total"] = subtotal, discount
            s["total"] = subtotal - discount + (s["delivery_fee"] or 0)
            # U2-14 (owner 22/11): only the CASH part is rounded, at payment; the total stays exact. The screen
            # gets the step and what a cash-only payment would be
            from .rounding import nearest, step
            s["rounding"] = 0
            s["rounding_step"] = step(self.db, ctx.org_id)
            r = nearest(s["total"], s["rounding_step"])
            s["cash_rounding"] = r if s["total"] + r > 0 else 0            # never rounded away to nothing
            s["cash_total"] = s["total"] + s["cash_rounding"]
            from .rounding import manual_limit
            s["manual_rounding_limit"] = manual_limit(self.db, ctx.org_id)      # UX-27: the payment's round button
        d = self.db.one("SELECT * FROM sale_deliveries WHERE sale_id=?", (sid,))
        s["delivery"] = dict(d) if d else None
        if d:        # a delivery saved as cash by mistake and corrected to credit (delivery_credit.py)
            from . import delivery_credit
            s["payment_correction"] = delivery_credit.state(self.db, ctx, sid)
        from .attachments import listing as att_listing, transfer_state
        s["attachments"] = att_listing(self.db, ctx, sid)
        # Codex P1 on #597: what came in by transfer, which is all that can go back
        s["transfer_received"] = transfer_state(self.db, ctx.org_id, sid, s["paid_transfer"])["received"] \
            if s["paid_transfer"] else 0
        s["verified_wallet_offset"] = sum(
            p["verified"] for p in transfer_state(self.db, ctx.org_id, sid, s["paid_transfer"])["offsets"].values()
        ) if s["paid_transfer"] else 0
        s["returns"] = [dict(r) for r in self.db.all(
            "SELECT r.id, r.part_of, r.total, r.refund_method, r.channel_id, c.name channel, r.reason, r.created_at,"
            " u.full_name by_name FROM sale_returns r LEFT JOIN users u ON u.id=r.created_by"
            " LEFT JOIN payment_channels c ON c.id=r.channel_id AND c.org_id=r.org_id"
            " WHERE r.sale_id=? AND r.org_id=? ORDER BY r.created_at,r.rowid", (sid, ctx.org_id))]
        if s["status"] == "draft":           # U2-21: a reminder once per invoice, never blocking
            from ..safety import dispensing
            s["dispensing_notes"] = dispensing.for_items(self.db, ctx.org_id, [l["item"] for l in lines])
        s["payments"] = [dict(r) for r in self.db.all(
            "SELECT p.method, p.amount, p.channel_id, c.name channel FROM sale_payments p LEFT JOIN payment_channels c"
            " ON c.id=p.channel_id AND c.org_id=p.org_id WHERE p.sale_id=? AND p.org_id=? ORDER BY p.rowid",
            (sid, ctx.org_id))]
        for payment in s["payments"]:
            if payment["method"] != "transfer":
                payment.pop("channel_id")
        if s["status"] == "completed":
            # part 2 of simple returns (owner 04/12/2026): the screen is told how the money goes back, so it
            # shows no list when the sale was paid one way and no wrong choice at all
            from . import refunds as _refunds
            s["refund_plan"] = _refunds.plan(self.db, ctx, s, rules=_refunds.rule_settings(self.db, ctx.org_id))
        if s["customer_id"]:
            from .customers import CODE_SQL
            c = self.db.one(f"SELECT c.id, c.name, c.name_alt, c.phone, c.address1, c.credit_limit, c.credit_only, {CODE_SQL} estock_code"
                            " FROM customers c WHERE c.id=?", (s["customer_id"],))
            s["customer"] = {**dict(c), "balance": self.balance(ctx, c["id"])}
            if s["status"] == "completed" and s.get("on_credit"):
                # U2-23: the balance before / after this invoice, printed only while nothing else moved his account
                # since it (review P1: a reprint after a payment or a return would print wrong figures)
                # this sale's own rows: its credit and the change kept as credit (both written at completion); any
                # other row after it (a payment, a return, kept change given back) means his account moved (#423 P1)
                own = "coalesce(ref_id,'')=? AND kind IN ('credit_sale','payment')"
                later = self.db.one(f"SELECT 1 FROM customer_ledger WHERE org_id=? AND customer_id=? AND created_at>?"
                                    f" AND NOT ({own}) LIMIT 1", (ctx.org_id, c["id"], s["completed_at"], sid))
                if not later:
                    mine = self.db.one(f"SELECT coalesce(sum(amount),0) a FROM customer_ledger WHERE org_id=? AND"
                                       f" customer_id=? AND {own}", (ctx.org_id, c["id"], sid))["a"]
                    s["customer"]["balance_before"] = s["customer"]["balance"] - mine
        if s.get("contract_id"):
            k = self.db.one("SELECT id, name, discount_local_bp, discount_imported_bp FROM contracts WHERE id=?", (s["contract_id"],))
            s["contract"] = dict(k) if k else None
        # 0055 (owner 04/12/2026): the store this invoice sells from; the hospital's choice is on screen only
        # while the owner has the feature open, and the Hikma branch the customer is
        s["stock_owner"] = store_of(s)
        # Owner 14/12/2026: the screen has to say this is a Hikma branch's invoice before anything is paid, because
        # the claim bills the branch's account and money taken at the counter is not in it (a cash invoice was paid
        # once at the till and charged again on the claim). So the branch is told on every invoice, not only while
        # the hospital store is open.
        from ..reports import hikma_claim
        s["hikma_branch"] = next((k for k, v in hikma_claim.settings(self.db, ctx.org_id).items()
                                  if v["customer_id"] and v["customer_id"] == s.get("customer_id")),
                                 None) if s.get("customer_id") else None
        if s["status"] == "draft" or s["stock_owner"] == "hospital":
            from ..inventory import hospital_store
            s["hospital_store_on"] = hospital_store.enabled(self.db, ctx.org_id)
        return s

    @staticmethod
    def _may_view(ctx: Context, s: dict) -> None:
        """An employee sees his own invoices; other people's need sales.totals (or an
        approver, e.g. to return someone else's invoice)."""
        if s["created_by"] != ctx.user_id and not ctx.can("sales.totals"):
            ctx.require("sales.return_others")

    @staticmethod
    def _may_edit(ctx: Context, s: dict) -> None:
        """Who may change an open invoice: its own seller, or someone with sales.totals (a supervisor taking the
        till over, with his PIN where the screen asks for one). sales.return_others is the right to return an
        invoice someone else sold; it never opened that person's draft (Codex audit 4 P1-4)."""
        if s["created_by"] == ctx.user_id or ctx.allowed("sales.totals"):
            return
        raise Forbidden(msg("sale.invoice_open_by_other"), code="approval_required",
                        details={"permission": "sales.totals", "label": PERMISSIONS["sales.totals"]})

    # ------------------------------------------------------------ safety + complete
    def safety_check(self, ctx: Context, sid: str) -> list[Finding]:
        s = self.get(ctx, sid)
        found = self.safety.check(ctx, [{"item_id": l["item_id"], "base_qty": l["qty_base"],
                                         "partial_pack": bool(l["partial_pack"])} for l in s["lines"]],
                                  context_type="sale", context_id=sid)
        from ..safety import dispensing
        # the law's dispensing rules first (owner 10/12/2026: the inspectors' test purchase), then the owner's marks
        reg = dispensing.findings(self.db, ctx.org_id, [
            {"item": dict(self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (l["item_id"], ctx.org_id))),
             "qty_base": l["qty_base"]} for l in s["lines"]], customer_id=s.get("customer_id"))
        return reg + item_warnings(self.db, [l["item_id"] for l in s["lines"]], org_id=ctx.org_id,
                                   branch_id=s["branch_id"]) + found

    def complete(self, ctx: Context, sid: str, *, paid_cash: int = 0, paid_card: int = 0,
                 on_credit: int = 0, safety_decisions: dict[int, str] | None = None,
                 version: int | None = None, request_id: str | None = None,
                 confirm_below_cost: bool = False, payments: list[dict] | None = None,
                 cost_reason: str | None = None, round_cash: bool = True, change_to_credit: int = 0,
                 manual_rounding: int | None = None, _offsets: list[dict] | None = None,
                 credit_only_reason: str | None = None) -> dict:
        """request_id: generated once per 'complete' click. Retrying with the same
        id after a lost response returns the completed sale instead of failing,
        and can never complete it twice."""
        ctx.require("sales.create")
        if request_id:
            done = self.db.one("SELECT status, complete_request_id FROM sales WHERE id=? AND org_id=?",
                               (sid, ctx.org_id))
            if done and done["status"] == "completed" and done["complete_request_id"] == request_id:
                out = self.get(ctx, sid)
                out["replayed"] = True
                return out
        # the caller may see this invoice (_may_view) before anything is written to it, but only its own seller
        # (or someone with sales.totals) may post it (Codex audit 4 P1-4)
        self._may_edit(ctx, self.get(ctx, sid))
        if self._reprice_contract(ctx, sid):
            # a contract stopped, changed or unlinked since the draft was priced: the draft now carries
            # today's terms and the cashier confirms the new total, as with any price that moved
            raise Conflict(msg("sale.contract_discount_changed"),
                           code="price_changed", details={"reason": "contract"})
        if payments is None:          # older screens: three amounts
            payments = [{"method": m, "amount": a} for m, a in
                        (("cash", paid_cash), ("card", paid_card), ("credit", on_credit)) if a]
            if min(paid_cash, paid_card, on_credit) < 0:
                raise ValidationFailed(msg("sale.payment_negative"))
        offsets = [{**p, "exchange_offset": p["amount"]} for p in (_offsets or [])]
        fresh_payments = self._check_payments(ctx, payments)
        fresh_credit = sum(p["amount"] for p in fresh_payments if p["method"] == "credit")
        payments = [*offsets, *fresh_payments]
        paid_cash = sum(p["amount"] for p in payments if p["method"] == "cash")
        paid_card = sum(p["amount"] for p in payments if p["method"] == "card")
        paid_transfer = sum(p["amount"] for p in payments if p["method"] == "transfer")
        on_credit = sum(p["amount"] for p in payments if p["method"] == "credit")
        preview = self.get(ctx, sid)
        # a customer marked «آجل فقط»: any other fresh payment is refused, or accepted by the owner / a manager
        # with a written reason (credit_only.py)
        from . import credit_only
        credit_only.check(self.db, ctx, preview["customer_id"], fresh_payments, credit_only_reason)
        if self._needs_credit_permission(ctx, preview, fresh_credit, on_credit):
            # owner 29/11: selling on credit is a permission of its own, per user (review a-money 3); a contract
            # customer's sale is the contract's claim, not the cashier's credit decision
            ctx.require("sales.credit")
        delivery = preview["kind"] == "delivery"
        if preview["status"] != "draft":
            raise Conflict(msg("sale.invoice_closed"), code="not_draft")
        if version is not None and preview["version"] != version:
            raise Conflict(msg("sale.invoice_changed"), code="stale_version")
        if not preview["lines"]:
            raise ValidationFailed(msg("sale.cart_empty"))
        # fixed discounts against the limit once more: a line removed or shortened after the discount was typed
        # makes the same EGP a bigger share (update 1); an approval given for it still counts
        for l in preview["lines"]:
            fixed = l["discount"] - l["invoice_share"] - discount_of(l["gross"], l["discount_bp"])
            bp = equivalent_bp(fixed, l["gross"])
            # an approval covers the share it was given for: a lower price later makes it a bigger one (Codex #400)
            approved = l.get("discount_approved_bp") if l["discount_approved_by"] else None
            if fixed and bp > ctx.discount_limit_bp and (approved is None or bp > approved):
                raise discount_denied(self.db, ctx, bp, label=f"خصم {egp(fixed)} ج على الصنف")
            # Codex audit 4 (P1-3): the line's own percentage is rechecked here too. A cashier typed it while his
            # limit allowed it, the owner took the right away, and checkout still posted it; only an approval
            # recorded for that rate lets it through now. A contract's discount is the customer's agreement.
            if l["discount_bp"] and l.get("discount_source") != "contract" \
                    and l["discount_bp"] > ctx.discount_limit_bp:
                # discount_approved_bp is written for a fixed discount's share; a percent line's own rate is it
                approved_rate = l["discount_approved_bp"] if l.get("discount_approved_bp") is not None \
                    else l["discount_bp"]
                if not l["discount_approved_by"] or l["discount_bp"] > approved_rate:
                    raise discount_denied(self.db, ctx, l["discount_bp"])
        if any(l["lot_key"] is not None and l["lot_by"] == ctx.user_id for l in preview["lines"]):
            ctx.require("sales.pick_lot")       # the right may have been taken away since he chose, as with a discount
        if any(l["price_set"] is not None and l["price_by"] == ctx.user_id for l in preview["lines"]):
            ctx.require("sales.price")          # the same of a price he typed (security review 23/12/2026)
        if preview["invoice_discount_amount"]:
            # U2-0: a line removed after the invoice discount was typed can leave it bigger than the invoice;
            # completing would swallow the items silently (independent review on U2-0)
            left = preview["subtotal"] - sum(l["discount"] - l["invoice_share"] for l in preview["lines"])
            if preview["invoice_discount_amount"] > left:
                raise ValidationFailed(msg("sale.invoice_discount_over_value").format(discount=egp(preview["invoice_discount_amount"]), left=egp(left)), code="discount_exceeds_value")
        if preview["invoice_discount_amount"] or preview["invoice_discount_bp"]:
            own = own_discount(preview["lines"])
            bp = equivalent_bp(own, preview["subtotal"])
            # an approval covers the share it was given for, not a bigger one made later (Codex on #400)
            approved = preview["invoice_discount_approved_bp"] if preview["invoice_discount_approved_by"] else None
            if bp > ctx.discount_limit_bp and (approved is None or bp > approved):
                raise discount_denied(self.db, ctx, bp, label=f"خصم {egp(own)} ج على الفاتورة")
        bad = [l for l in preview["lines"] if l.get("problem")]
        if bad:
            # 0059: an item with no public price has its own sentence, so the cashier is told what to do about it.
            # v6: the key is written out at its call site — msg() never takes a key built at run time.
            if all(l["problem"] == "no_price" for l in bad):
                raise Conflict(msg("sale.lines_no_price"), code="line_problems",
                               details={"lines": [{"line_no": l["line_no"], "problem": l["problem"]} for l in bad]})
            if all(l["problem"] == "lot" for l in bad):
                raise Conflict(msg("sale.lines_lot", name=bad[0]["item"]["name"], day=expiry_words(bad[0]["lot"]["expiry_date"])),
                               code="line_problems",
                               details={"lines": [{"line_no": l["line_no"], "problem": l["problem"]} for l in bad]})
            raise Conflict(msg("sale.lines_unavailable", names=_named(bad)), code="line_problems",
                           details={"lines": [{"line_no": l["line_no"], "problem": l["problem"]} for l in bad]})
        past = next((l for l in preview["lines"] if l["discount_amount"] > l["gross"]), None)
        if past:                              # another till took the dearer box since it was typed: never cut to fit in silence
            raise _discount_past_line(past)
        # every store sale belongs to a shift, card, transfer or credit too: a sale with no shift appears in no
        # shift report, so its card and credit amounts escaped the close (final review P2-2)
        if not delivery:
            cash.require_open_shift(self.db, ctx, preview["branch_id"])
        if delivery and not (preview["delivery"] and (preview["delivery"]["address"] or preview["delivery"]["phone"])):
            raise ValidationFailed(msg("sale.delivery_details"), code="delivery_details")
        # U2-14 (owner 22/11): card, wallet, transfer and credit are exact; only what is left for cash is rounded
        from .rounding import nearest, step
        cash_due = preview["total"] - paid_card - paid_transfer - on_credit
        # an exchange settles exactly: a return is never rounded (owner 22/11)
        rounding = nearest(cash_due, step(self.db, ctx.org_id)) if cash_due > 0 and paid_cash > 0 and round_cash else 0
        if cash_due + rounding <= 0:          # review P2: no cash part rounded away (a card a little short)
            rounding = 0
        if manual_rounding is not None:       # UX-27: the cashier's round button, in place of the automatic step
            from .rounding import check_manual, manual_limit
            # one cash payment only, as the screen offers it (review P2): a split, a card or credit part is exact
            if not round_cash or not paid_cash or paid_card or paid_transfer or on_credit:
                raise ValidationFailed(msg("sale.manual_rounding_cash_only"), code="manual_rounding_no_cash")
            rounding = check_manual(manual_rounding, cash_due, manual_limit(self.db, ctx.org_id))
        if cash_due < 0:                      # the card, the transfer or the credit alone is more than the invoice
            raise ValidationFailed(msg("sale.payment_over_total").format(total=egp(preview["total"])),
                                   code="payment_mismatch",
                                   details={"total": preview["total"], "cash_due": 0,
                                            "rounding": rounding, "cash_required": 0})
        if paid_cash != cash_due + rounding:
            raise ValidationFailed(msg("sale.payment_total_mismatch").format(
                cash=egp(paid_cash), required=egp(cash_due + rounding)), code="payment_mismatch",
                                   details={"total": preview["total"], "cash_due": max(0, cash_due),
                                            "rounding": rounding, "cash_required": max(0, cash_due) + rounding})
        # «خليها رصيد للعميل» (U2-20 follow-up): the change the customer leaves, kept as his credit. The cash stays in
        # the drawer and his account is credited, in the same transaction as the sale
        if isinstance(change_to_credit, bool) or not isinstance(change_to_credit, int) or change_to_credit < 0:
            raise ValidationFailed(msg("sale.change_invalid"))
        if change_to_credit:
            if not preview["customer_id"]:
                raise ValidationFailed(msg("sale.keep_change_customer"), code="customer_required")
            if not paid_cash or delivery:
                raise ValidationFailed(msg("sale.keep_change_cash_only"))
            # a real person only (owner 22/11): not the pharmacy's own account (E-Stock customer 1) and not a
            # contract customer (Hikma and the others), whose account is the contract's claim
            who = self.db.one("SELECT c.name, c.notes, c.contract_id, o.name org FROM customers c JOIN organizations o"
                              " ON o.id=c.org_id WHERE c.id=? AND c.org_id=?", (preview["customer_id"], ctx.org_id))
            if who["contract_id"] or preview.get("contract_id"):
                raise ValidationFailed(msg("sale.keep_change_contract"), code="keep_change_contract")
            import re
            if (who["name"] or "").strip() == (who["org"] or "").strip() or re.search(
                    r"(^|؛ )كود إي ستوك: 1(؛|$)", who["notes"] or ""):
                raise ValidationFailed(msg("sale.keep_change_house"), code="keep_change_house")
            # only real change (review P1, OWNER_RULES): less than the cash paid and at most 50 EGP. Anything more
            # is an advance payment, which goes through the customer's account by the owner / a manager
            if change_to_credit > KEEP_CHANGE_MAX or change_to_credit >= paid_cash:
                raise ValidationFailed(msg("sale.keep_change_too_big").format(limit=egp(KEEP_CHANGE_MAX)), code="keep_change_too_big")
        if on_credit and not preview["customer_id"]:
            raise ValidationFailed(msg("sale.credit_needs_customer"), code="customer_required")
        if fresh_credit:
            c = preview["customer"]
            if c["balance"] + on_credit > c["credit_limit"]:
                raise Conflict(msg("sale.credit_limit"), code="credit_limit",
                               details={"balance": c["balance"], "limit": c["credit_limit"]})
        findings = self.safety_check(ctx, sid)
        from ..safety import dispensing
        dispensing.check_answers(self.db, ctx.org_id, findings, safety_decisions or {}, sid)
        if not self.safety.resolve(ctx, findings, safety_decisions or {}, context_type="sale",
                                   context_id=sid):
            self.safety.refuse(ctx, findings, safety_decisions)
        with self.db.transaction():
            s = self._draft(ctx, sid)
            if s["version"] != preview["version"]:
                raise Conflict(msg("sale.invoice_changed"), code="stale_version")
            # the week rule again under the write lock: two cashiers at once cannot both pass it (Codex P1 #776)
            dispensing.check_answers(self.db, ctx.org_id, findings, safety_decisions or {}, sid,
                                     customer_id=s["customer_id"])
            dispensing.record_patients(self.db, ctx, findings, safety_decisions or {}, sid)
            self._hospital_customer_check(ctx, s)
            # again under the posting lock: the mark may have been set since the check above
            credit_only_override = credit_only.check(self.db, ctx, s["customer_id"], fresh_payments,
                                                     credit_only_reason)
            # the contract terms again under the posting lock: a rate changed after the check above would
            # otherwise post at the old price (#324 M2-08)
            if self._reprice_contract(ctx, sid):
                raise Conflict(msg("sale.contract_discount_changed"),
                               code="price_changed", details={"reason": "contract"})
            if self._needs_credit_permission(ctx, s, fresh_credit, on_credit):   # the prepaid balance, under the lock
                ctx.require("sales.credit")
            if fresh_credit:         # #143: again inside the write lock, so two cashiers cannot pass it together
                c = self.db.one("SELECT credit_limit FROM customers WHERE id=? AND org_id=?",
                                (s["customer_id"], ctx.org_id))
                bal = self.balance(ctx, s["customer_id"])
                if not c or bal + on_credit > c["credit_limit"]:
                    raise Conflict(msg("sale.credit_limit"), code="credit_limit",
                                   details={"balance": bal, "limit": c["credit_limit"] if c else 0})
            total = subtotal = discount = 0
            below_cost, at_cost = [], []
            hospital = store_of(s) == "hospital"
            per_lot = not hospital and layers.on(self.db, ctx.org_id)      # each box at its own cost (ADR-032), once opened
            if hospital:
                from ..inventory.hospital_store import lot_cost as hospital_lot_cost
            leaving = tied_first(preview["lines"])
            for n, l in enumerate(leaving):
                item = dict(self.db.one("SELECT * FROM items WHERE id=?", (l["item_id"],)))
                if item["hidden"]:
                    # Codex audit 4 (P1-5): the hidden right is rechecked here, inside the posting transaction. A
                    # line scanned while the item was visible was still sold after it was hidden and the right
                    # taken away; an approver who holds items.hidden still passes it, as when the line is added.
                    ctx.require("items.hidden")
                plan = self._plan(ctx, s, l, item)          # re-plan inside the transaction
                passed = self._passed_over(ctx, s, l, leaving[n + 1:])      # his choice left a nearer expiry on the shelf
                cost_row = self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=?"
                                       " AND item_id=?", (ctx.org_id, s["branch_id"], l["item_id"]))
                for a in plan:
                    if not item["is_service"]:
                        inventory.post_movement(self.db, ctx, item_id=l["item_id"], qty_delta=-a["qty"],
                                                batch_id=a["batch_id"], movement_type="sale",
                                                unit_cost=None, ref_type="sale", ref_id=sid,
                                                ref_line_id=l["id"], branch_id=s["branch_id"], note=passed)
                    self.db.execute("INSERT INTO sale_allocations (id, sale_line_id, batch_id, qty_base,"
                                    " unit_price, unit_cost, pack_price, pack_size, list_price) VALUES (?,?,?,?,?,?,?,?,?)",
                                    (new_id(), l["id"], a["batch_id"], a["qty"], a["unit_price"],
                                     (hospital_lot_cost(self.db, ctx.org_id, a["batch_id"]) if hospital else None)
                                     or (cost_row["avg_cost"] if cost_row else None), a["pack_price"], a["pack_size"], a["list_price"]))
                gross = line_gross((a["qty"], a) for a in plan)
                left_at = self._at_own_cost(ctx, sid, l["id"]) if per_lot and not item["is_service"] else []
                disc = discount_of(gross, l["discount_bp"])
                fixed_part = min(l["discount_amount"], gross - disc)     # stored as applied: line_fixed adds up
                disc += fixed_part + l["invoice_share"]
                net = gross - disc
                # each line against the one the cashier confirmed: two price changes that cancel out keep the
                # total but not the lines (#324 M2-07)
                if (gross, disc) != (l["gross"], l["discount"]):
                    raise Conflict(msg("sale.price_changed"), code="price_changed")
                subtotal += gross
                discount += disc
                line_cost = (self._hospital_cost(ctx, plan) if hospital else
                             _piasters(layers.worth(left_at)) if per_lot else
                             Decimal(cost_row["avg_cost"]) * l["qty_base"] * 100      # avg_cost is EGP per base unit
                             if cost_row and cost_row["avg_cost"] is not None else None)
                cut = price_cut(plan, gross) if l["price_set"] is not None else 0      # a price lowered for the line is held as a discount is
                if (disc or cut) and line_cost is not None:
                    cost = line_cost
                    if Decimal(net) < cost:
                        below_cost.append({"line_no": l["line_no"], "name": l["item"]["name"],
                                           "net": net, "cost": cost_piasters(cost)})
                    elif Decimal(net) - cost < 1 and (l.get("discount_source") != "contract" or l["invoice_share"] > 0 or cut):
                        # the pharmacy's own discount takes it to its cost exactly (U2-33); a contract alone is the
                        # agreement, but an invoice discount on top of it is the pharmacy's (Codex P1 on #414)
                        at_cost.append({"line_no": l["line_no"], "name": l["item"]["name"], "net": net})
                self.db.execute("UPDATE sale_lines SET line_total=?, discount_amount=?, invoice_share=? WHERE id=?",
                                (net, fixed_part, l["invoice_share"], l["id"]))
                total += net
            if below_cost:
                # U2-33, update 3 (owner: «امنعه أساساً»): refused for everyone, the owner included
                raise Conflict(msg("sale.discount_below_cost"),
                               code="below_cost_refused",
                               details={"lines": [{"line_no": b["line_no"], "name": b["name"]} for b in below_cost]})
            cost_reason = str(cost_reason or "").strip()[:200] or None
            if at_cost:
                # down to cost only, by the owner or a manager, with a written reason (U2-33)
                ctx.require("sales.below_cost")
                if not cost_reason or len(cost_reason) < 3:
                    raise Conflict(msg("sale.discount_at_cost_reason"), code="at_cost_reason",
                                   details={"lines": [{"line_no": b["line_no"], "name": b["name"]} for b in at_cost]})
            total += s["delivery_fee"] or 0
            if total != preview["total"]:
                raise Conflict(msg("sale.price_changed"), code="price_changed")
            no = self._next_no(ctx, s["branch_id"], "sale")
            if delivery:              # the courier carries the cash until he hands it in
                # B2: a delivery paid by card / InstaPay / wallet / credit has cash_due 0: the goods are on the road
                # (still 'out', so a return waits and the sale joins a shift when it is closed), but the courier hands
                # in nothing; the screen lists it apart from the cash to hand in
                shift = cash.open_shift_id(self.db, ctx, s["branch_id"])
                self.db.execute("UPDATE sale_deliveries SET status='out', cash_due=?, out_at=? WHERE sale_id=?",
                                (paid_cash, _now(), sid))
            else:
                shift = cash.record(self.db, ctx, paid_cash, "sale", sid, branch_id=s["branch_id"]) \
                    or cash.require_open_shift(self.db, ctx, s["branch_id"])   # again inside the write lock
            self.db.execute("UPDATE sales SET shift_id=? WHERE id=?", (shift, sid))
            from ..finance import money
            for p in payments:
                carried = "source_account" in p
                verified = p.get("verified_exchange_offset", 0)
                payment_id = new_id()
                self.db.execute("INSERT INTO sale_payments (id, org_id, sale_id, method, channel_id, amount,"
                                " exchange_offset, verified_exchange_offset, wallet_source_sale, wallet_source_verified)"
                                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (payment_id, ctx.org_id, sid, p["method"], p["channel_id"], p["amount"],
                                 p.get("exchange_offset", 0), verified, p.get("wallet_source_sale"),
                                 p.get("wallet_source_verified", 0)))
                if carried:
                    money.carry_sale_payment(self.db, ctx, p["method"], p["channel_id"], p["amount"],
                                             p["source_account"], sid, payment_id, note=f"استبدال فاتورة {no}")
                elif p["method"] in money.METHODS:
                    money.receive(self.db, ctx, p["method"], p["channel_id"], p["amount"], "sale",
                                  ref_type="sale", ref_id=sid, note=f"فاتورة {no}")
            self.db.execute("UPDATE sales SET status='completed', sale_no=?, subtotal=?, discount_total=?,"
                            " total=?, rounding=?, paid_cash=?, paid_card=?, paid_transfer=?, on_credit=?, completed_at=?,"
                            " complete_request_id=?, version=version+1 WHERE id=?",
                            (no, subtotal, discount, total, rounding, paid_cash,
                             paid_card, paid_transfer, on_credit, _now(), request_id, sid))
            if paid_transfer:   # a proof already reviewed on the draft counts now the transfer is on its account (#348)
                from .attachments import transfer_state
                money.settle_transfer_review(self.db, ctx, sid,
                                             transfer_state(self.db, ctx.org_id, sid, paid_transfer)["fresh_received"])
            if on_credit:
                self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id,"
                                " created_by) VALUES (?,?,?,?, 'credit_sale', ?, ?)",
                                (new_id(), ctx.org_id, s["customer_id"], on_credit, sid, ctx.user_id))
            if change_to_credit:
                cash.record(self.db, ctx, change_to_credit, "customer_payment", s["customer_id"],
                            f"باقي فاتورة {no} اتساب رصيد للعميل", branch_id=s["branch_id"])
                self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id, note,"
                                " created_by) VALUES (?,?,?,?, 'payment', ?, ?, ?)",
                                (new_id(), ctx.org_id, s["customer_id"], -change_to_credit, sid,
                                 f"باقي فاتورة {no} اتساب رصيد", ctx.user_id))
            audit.record(self.db, ctx, "sale.complete", "sale", sid,
                         after={"no": no, "total": total, "rounding": rounding or None, "cash": paid_cash, "card": paid_card,
                                "manual_rounding": True if manual_rounding is not None else None,
                                "change_to_credit": change_to_credit or None,
                                "transfer": paid_transfer, "credit": on_credit, "kind": s["kind"],
                                "at_cost": at_cost or None, "cost_reason": cost_reason if at_cost else None,
                                "changed_prices": [{"line_no": l["line_no"], "name": l["item"]["name"], "was": l["price_was"], "price": l["price_set"],
                                                    "by": l["price_by"]} for l in preview["lines"] if l["price_set"] is not None] or None})
            changed = [l for l in preview["lines"] if l["price_set"] is not None]
            if changed:                 # told apart from a discount, in the same place the owner reads the discounts
                notify.emit(self.db, ctx, "discount", "warning", msg("sale.line_price_notice", no=no),
                            "، ".join(f"{l['item']['name']}: {egp(l['price_was']) if l['price_was'] is not None else '—'} ← {egp(l['price_set'])} ج"
                                      + (f" ({l['price_by_name']})" if l["price_by_name"] else "") for l in changed[:4]), "sale", sid)
            if credit_only_override:
                audit.record(self.db, ctx, "sale.credit_only_override", "sale", sid,
                             after={"no": no, "customer_id": s["customer_id"], **credit_only_override})
                notify.emit(self.db, ctx, "credit_only_override", "warning",
                            msg("credit_only.notify_title").format(no=no),
                            msg("credit_only.notify_body").format(amount=egp(credit_only_override["amount"]),
                                                                  reason=credit_only_override["reason"]),
                            "sale", sid)
            from . import customers as _cust
            _cust.mark_refilled(self.db, sid)
            disc_lines = [l for l in preview["lines"] if (l["discount_bp"] or l["discount_amount"])
                          and l.get("discount_source") != "contract"]
            inv_disc = sum(l["invoice_share"] for l in preview["lines"])
            if disc_lines or inv_disc:
                names = "، ".join(f"{l['item']['name']} " + (f"{l['discount_bp'] / 100:g}%" if l["discount_bp"]
                                  else f"{egp(l['discount_amount'])} ج") for l in disc_lines[:4])
                if inv_disc:
                    names = "، ".join(x for x in (names, f"خصم على الفاتورة {egp(inv_disc)} ج") if x)
                notify.emit(self.db, ctx, "discount", "warning",
                            f"خصم {egp(preview['discount_total'])} ج — فاتورة {no}", names, "sale", sid)
            if at_cost:
                notify.emit(self.db, ctx, "below_cost", "warning", f"بيع بسعر التكلفة — فاتورة {no}",
                            "، ".join(f"{b['name']}: {egp(b['net'])}" for b in at_cost[:4]) + f" — السبب: {cost_reason}",
                            "sale", sid)
        return self.get(ctx, sid)

    def _passed_over(self, ctx: Context, s: dict, l: dict, after: list) -> str | None:
        """A line sold from a lot he chose while one that expires sooner stays on the shelf: written in the audit, and the words
        for the item's movement. What the lines that leave after it (`after`) take of the nearer lot does not stay, tied to it or
        not; what left before it is out of the shelf already. Called before the line's own units leave."""
        if l["lot_key"] is None:
            return None
        lots = self._sellable(ctx, s["branch_id"], l["item_id"])
        own = next((b for b in lots if b["batch_key"] == l["lot_key"]), None)
        taken = {}
        for o in after:
            for a in o["allocations"] if o["item_id"] == l["item_id"] else ():
                taken[a["batch_id"] or ""] = taken.get(a["batch_id"] or "", 0) + a["qty"]
        near = next((b for b in lots if own and b["expiry_date"] and (not own["expiry_date"] or b["expiry_date"] < own["expiry_date"])
                     and b["qty"] > taken.get(b["batch_key"], 0)), None)
        if not near:
            return None
        who = self.db.one("SELECT full_name FROM users WHERE id=?", (l["lot_by"],)) if l["lot_by"] else None
        audit.record(self.db, ctx, "sale.lot_chosen", "sale", s["id"], after={
            "line_no": l["line_no"], "item_id": l["item_id"], "name": l["item"]["name"], "qty": l["qty_base"],
            "batch_id": own["batch_key"], "expiry": own["expiry_date"], "nearest_batch_id": near["batch_key"],
            "nearest_expiry": near["expiry_date"], "chosen_by": l["lot_by"]})
        return msg("sale.lot_passed_over", day=expiry_words(own["expiry_date"]), nearest=expiry_words(near["expiry_date"]),
                   who=who["full_name"] if who else "")

    def _reprice_contract(self, ctx: Context, sid: str) -> bool:
        """Put the customer's contract terms of this moment on a draft (saved); True when a line's discount
        changed, so the total the cashier saw is no longer the total."""
        from . import contracts
        q = ("SELECT l.id, l.discount_bp, l.discount_source FROM sale_lines l JOIN sales s ON s.id=l.sale_id"
             " WHERE l.sale_id=? AND s.org_id=? ORDER BY l.line_no")

        def state():
            head = self.db.one("SELECT contract_id FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
            return head["contract_id"], [tuple(r) for r in self.db.all(q, (sid, ctx.org_id))]

        with self.db.transaction():
            s = self.db.one("SELECT status FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
            if not s or s["status"] != "draft":
                return False                      # the checks below answer for a missing or finished sale
            before = state()
            contracts.apply(self.db, sid)
            if state() == before:
                return False
            if state()[1] != before[1]:           # the header alone (contract tag) is not a new price
                self.db.execute("UPDATE sales SET version=version+1 WHERE id=? AND org_id=?", (sid, ctx.org_id))
            audit.record(self.db, ctx, "sale.contract_repriced", "sale", sid,
                         before={"contract": before[0], "lines": [[bp, src] for _, bp, src in before[1]]},
                         after={"contract": state()[0], "lines": [[bp, src] for _, bp, src in state()[1]]})
            return state()[1] != before[1]

    def _next_no(self, ctx: Context, branch_id: str, kind: str) -> int:
        self.db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,?,?,1)"
                        " ON CONFLICT(org_id, branch_id, kind) DO NOTHING", (ctx.org_id, branch_id, kind))
        n = self.db.one("SELECT next_no FROM branch_counters WHERE org_id=? AND branch_id=? AND kind=?",
                        (ctx.org_id, branch_id, kind))["next_no"]
        self.db.execute("UPDATE branch_counters SET next_no=next_no+1 WHERE org_id=? AND branch_id=? AND kind=?",
                        (ctx.org_id, branch_id, kind))
        return n

    # ------------------------------------------------------------ payments
    def _check_payments(self, ctx: Context, payments) -> list[dict]:
        # an empty list is a sale worth nothing (100% discount, #324 M11): the total check below still refuses
        # it for any sale that costs something
        if not isinstance(payments, list) or len(payments) > 6:
            raise ValidationFailed(msg("sale.payment_method"))
        channels = {r["id"]: dict(r) for r in self.db.all(
            "SELECT * FROM payment_channels WHERE org_id=? AND is_active=1", (ctx.org_id,))}
        out = []
        for p in payments:
            if not isinstance(p, dict):
                raise ValidationFailed(msg("sale.payment_method"))
            m, amount, ch = p.get("method"), p.get("amount"), p.get("channel_id") or None
            # true is not 1 piaster (#324 M2-19)
            if m not in ("cash", "card", "transfer", "credit") or isinstance(amount, bool) \
                    or not isinstance(amount, int) or amount < 0:
                raise ValidationFailed(msg("sale.payment_method"))
            if amount == 0:
                continue
            if m in ("card", "transfer"):
                kinds = [c for c in channels.values() if c["kind"] == m]
                if kinds and (ch not in channels or channels[ch]["kind"] != m):
                    raise ValidationFailed(
                        msg("sale.channel_card_required" if m == "card" else "sale.channel_wallet_required"),
                        code="channel_required", details={"method": m})
                if not kinds:
                    ch = None
            else:
                ch = None
            out.append({"method": m, "amount": amount, "channel_id": ch})
        return out

    # ------------------------------------------------------------ open invoices (tabs) and details
    def list_drafts(self, ctx: Context) -> list[dict]:
        ctx.require("sales.create")
        out = []
        for r in self.db.all("SELECT * FROM sales WHERE org_id=? AND branch_id=? AND"
                             " status='draft' AND created_by=? ORDER BY created_at", (ctx.org_id, ctx.branch_id,
                                                                                    ctx.user_id)):
            n = self.db.one("SELECT count(*) c FROM sale_lines WHERE sale_id=?", (r["id"],))["c"]
            # blank: nothing of any customer is on it yet, so it may serve the next one
            out.append({"id": r["id"], "kind": r["kind"], "created_at": r["created_at"], "lines": n,
                        "blank": not n and r["kind"] != "delivery" and not r["customer_id"] and store_of(dict(r)) != "hospital"})
        return out

    def _tab_value(self, ctx: Context, sid: str, line_id: str | None = None) -> dict:
        """What an open tab (or one line of it) holds, priced as the screen shows it: lines, units, value."""
        rows = self.db.all("SELECT id, qty_base FROM sale_lines WHERE sale_id=? AND org_id=?" + (" AND id=?" if line_id else ""),
                           (sid, ctx.org_id, line_id) if line_id else (sid, ctx.org_id))
        out = {"items": len(rows), "units": sum(r["qty_base"] for r in rows), "value": 0}
        if rows:
            # an internal read for the audit value only: a seller without sales.read still leaves the priced trace
            from dataclasses import replace
            d = self.get(replace(ctx, permissions=frozenset(ctx.permissions) | {"sales.read", "sales.return_others"}), sid)
            out["value"] = next((l["net"] for l in d["lines"] if l["id"] == line_id), 0) if line_id \
                else d["total"] - (d.get("delivery_fee") or 0)
        return out

    def _audit_tab_loss(self, ctx: Context, s, action: str, v: dict, reason: str | None = None) -> None:
        """SEC8: a tab closed with items, or an item taken off it, is audited on the open shift of this drawer
        (else on the sale), so the owner's shift summary counts it per employee. Inside the caller's transaction."""
        if not v["items"]:
            return
        shift = cash.open_shift_id(self.db, ctx, s["branch_id"])
        if not shift:      # a phone or counter PC with no drawer: the branch's open shift, the main drawer first
            row = self.db.one("SELECT id FROM cash_shifts WHERE org_id=? AND branch_id=? AND status='open'"
                              " ORDER BY register_id LIMIT 1", (ctx.org_id, s["branch_id"]))
            shift = row["id"] if row else None
        after = {"sale_id": s["id"], "items": v["items"], "units": v["units"], "value": v["value"]}
        if reason:
            after["reason"] = reason
        audit.record(self.db, ctx, action, "cash_shift" if shift else "sale", shift or s["id"], after=after)
        if action == "sale.tab_discarded":
            who = self.db.one("SELECT u.full_name FROM users u JOIN memberships m ON m.user_id=u.id AND m.org_id=?"
                              " WHERE u.id=?", (ctx.org_id, ctx.user_id))
            notify.emit(self.db, ctx, "tab_discarded", "warning",
                        f"تبويب بيع اتقفل وفيه {v['items']} صنف بـ {egp(v['value'])} ج",
                        f"قفله {who['full_name'] if who else ''}" + registers.alert_suffix(self.db, ctx, s["branch_id"]),
                        "sale", s["id"])

    def discard(self, ctx: Context, sid: str) -> None:
        """Close an open invoice tab: only a draft, and only by whoever opened it."""
        ctx.require("sales.create")
        with self.db.transaction():
            s = self._draft(ctx, sid)
            if s["created_by"] != ctx.user_id:
                raise Forbidden(msg("sale.invoice_open_by_other"))
            self._audit_tab_loss(ctx, s, "sale.tab_discarded", self._tab_value(ctx, sid))   # SEC8
            self.db.execute("UPDATE sales SET status='voided', voided_by=?, voided_at=?, void_reason=? WHERE id=?",
                            (ctx.user_id, _now(), "تبويب أُغلق قبل البيع", sid))
            self.db.execute("UPDATE sale_deliveries SET status='cancelled' WHERE sale_id=?", (sid,))

    def _set_store(self, ctx: Context, s: dict, owner, branch) -> None:
        """0055 (owner 04/12/2026): the invoice's store, before its first line. The hospital's store needs the
        feature on and a Hikma branch: its customer becomes the invoice's customer (the claim is per customer)."""
        from ..inventory import hospital_store
        from ..reports import hikma_claim
        if owner not in STORES:
            raise ValidationFailed(msg("sale.warehouse_unknown"))
        if owner == store_of(s):
            if owner == "pharmacy" or not branch:
                return
        if self.db.one("SELECT 1 FROM sale_lines WHERE sale_id=? AND org_id=? LIMIT 1", (s["id"], ctx.org_id)):
            raise Conflict(msg("sale.warehouse_change_with_items"), code="store_has_lines")
        if owner == "hospital":
            hospital_store.require_enabled(self.db, ctx)
            st = hikma_claim.settings(self.db, ctx.org_id)
            if branch not in st:
                raise ValidationFailed(msg("sale.hospital_branch_choose"))
            cid = st[branch]["customer_id"]
            if not cid:
                raise ValidationFailed(msg("sale.hospital_branch_no_customer"),
                                       code="no_customer")
            self.db.execute("UPDATE sales SET customer_id=? WHERE id=? AND org_id=?", (cid, s["id"], ctx.org_id))
        self.db.execute("UPDATE sales SET stock_owner=? WHERE id=? AND org_id=?", (owner, s["id"], ctx.org_id))
        audit.record(self.db, ctx, "sale.store", "sale", s["id"], before={"stock_owner": store_of(s)},
                     after={"stock_owner": owner, "hikma_branch": branch if owner == "hospital" else None})

    def _hospital_customer_check(self, ctx: Context, s: dict) -> None:
        """An invoice of the hospital's store is sold to a Hikma branch only (owner 04/12/2026): the claim takes
        the hospital's half from those customers' invoices; sold to anyone else, it would never be claimed."""
        if store_of(s) != "hospital":
            return
        from ..inventory import hospital_store
        from ..reports import hikma_claim
        hospital_store.require_enabled(self.db, ctx)
        ids = {v["customer_id"] for v in hikma_claim.settings(self.db, ctx.org_id).values() if v["customer_id"]}
        if s["customer_id"] not in ids:
            raise Conflict(msg("sale.hospital_customer_required"),
                           code="hospital_customer")

    def set_details(self, ctx: Context, sid: str, data: dict) -> dict:
        """On an open invoice: customer, store/delivery, delivery address/phone/courier/fee."""
        ctx.require("sales.create")
        with self.db.transaction():
            s = self._draft(ctx, sid)
            losses = self._discount_losses(ctx, sid) if "customer_id" in data else None
            if "customer_id" in data:
                cid = data["customer_id"] or None
                if cid and not self.db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?", (cid, ctx.org_id)):
                    raise NotFound(msg("sale.customer_not_found"))
                self.db.execute("UPDATE sales SET customer_id=? WHERE id=?", (cid, sid))
                from . import contracts
                contracts.apply(self.db, sid)
            if "stock_owner" in data:
                self._set_store(ctx, s, data["stock_owner"], data.get("hikma_branch"))
            if "kind" in data:
                if data["kind"] not in ("store", "delivery"):
                    raise ValidationFailed(msg("sale.invoice_type_invalid"))
                self.db.execute("UPDATE sales SET kind=? WHERE id=?", (data["kind"], sid))
                if data["kind"] == "delivery":
                    self.db.execute("INSERT OR IGNORE INTO sale_deliveries (sale_id, org_id) VALUES (?,?)",
                                    (sid, ctx.org_id))
                else:
                    # back to a store sale: its delivery draft goes with it, so nothing later (void, the courier
                    # lists) can mistake this sale for a delivery whose cash never reached the drawer
                    self.db.execute("UPDATE sales SET delivery_fee=0 WHERE id=?", (sid,))
                    self.db.execute("DELETE FROM sale_deliveries WHERE sale_id=? AND org_id=? AND status='draft'",
                                    (sid, ctx.org_id))
            d = data.get("delivery")
            if isinstance(d, dict):
                kind = self.db.one("SELECT kind FROM sales WHERE id=?", (sid,))["kind"]
                if kind != "delivery":
                    raise ValidationFailed(msg("sale.not_a_delivery"))
                fee = d.get("fee", None)
                if fee is not None:
                    if isinstance(fee, bool) or not isinstance(fee, int) or not 0 <= fee <= 100000:   # #324 M2-19
                        raise ValidationFailed(msg("sale.delivery_fee_invalid"))
                    self.db.execute("UPDATE sales SET delivery_fee=? WHERE id=?", (fee, sid))
                for k in ("address", "phone", "courier"):
                    if k in d:
                        self.db.execute(f"UPDATE sale_deliveries SET {k}=? WHERE sale_id=?",
                                        ((str(d[k] or "").strip()[:200] or None), sid))
            self.db.execute("UPDATE sales SET version=version+1 WHERE id=?", (sid,))
            draft = self._check_below_cost(ctx, sid, losses)
        return draft or self.get(ctx, sid)

    def update_line(self, ctx: Context, sid: str, line_id: str, *, qty_base: int | None = None,
                    discount_bp: int | None = None, discount_amount: int | None = None,
                    lot: str | None | bool = False, rest: bool = False,
                    price: int | None | bool = False, price_note: str | None = None) -> dict:
        """`discount_amount`: a fixed discount in piasters (update 1); a line has either a percent or an amount.
        `lot`: sell the line from this lot alone (None: from the nearest again; False: not asked). `rest`: what the lot does not
        have goes on a second line, by his choice; without it a quantity past the lot is refused.
        `price`: the price of a box for this line alone (None: the registered one again; False: not asked)."""
        ctx.require("sales.create")
        with self.db.transaction():
            s = self._draft(ctx, sid)
            l = self.db.one("SELECT * FROM sale_lines WHERE id=? AND sale_id=?", (line_id, sid))
            if not l:
                raise NotFound(msg("sale.line_not_found"))
            losses = self._discount_losses(ctx, sid)
            cut = None
            if qty_base is not None:
                if not isinstance(qty_base, int) or isinstance(qty_base, bool) or qty_base <= 0:      # true is not 1 unit
                    raise ValidationFailed(msg("sale.qty_invalid"))
                if qty_base < l["qty_base"]:          # SEC8 review: a lowered quantity is audited like a removed line
                    cut = self._tab_value(ctx, sid, line_id)
                # more units at a typed discount is a bigger discount: the person changing the quantity must be
                # allowed that rate (or bring an approver), as when it was typed (final review P2-3)
                if qty_base > l["qty_base"] and discount_bp is None and l["discount_bp"] \
                        and l["discount_source"] != "contract":
                    if l["discount_bp"] > ctx.discount_limit_bp:
                        raise discount_denied(self.db, ctx, l["discount_bp"])
                    if l["discount_bp"] > ctx.max_discount_bp:
                        self.db.execute("UPDATE sale_lines SET discount_approved_by=? WHERE id=?",
                                        (ctx.approver_id, line_id))
                if qty_base > l["qty_base"] and l["price_set"] is not None:      # the same of a price: it was given for these units
                    ctx.require("sales.price")
                others = self.db.one("SELECT coalesce(sum(qty_base),0) q FROM sale_lines WHERE sale_id=? AND"
                                     " item_id=? AND id<>?", (sid, l["item_id"], line_id))["q"]
                svc = self.db.one("SELECT is_service FROM items WHERE id=?", (l["item_id"],))["is_service"]
                sellable, expired, recalled = (10 ** 9, 0, 0) if svc else self._held(ctx, s["branch_id"], l["item_id"], store_of(s))
                item = self.db.one("SELECT pack_size, base_unit_name, pack_unit_name FROM items WHERE id=?",
                                   (l["item_id"],))
                if others + qty_base > sellable:
                    raise self._short(sellable, expired, recalled, dict(item))
                keeps = self._tie(ctx, s, l, item, l["lot_key"], qty_base, rest) if lot is False and l["lot_key"] is not None else qty_base
                self.db.execute("UPDATE sale_lines SET qty_base=?, partial_pack=? WHERE id=?",
                                (keeps, 1 if keeps % item["pack_size"] else 0, line_id))
            if lot is not False:
                item = self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (l["item_id"], ctx.org_id))
                if lot is not None:
                    ctx.require("sales.pick_lot")
                    self._lot_open(s, item)
                wanted = qty_base if qty_base is not None else l["qty_base"]
                keeps = self._tie(ctx, s, l, item, lot, wanted, rest)
                self.db.execute("UPDATE sale_lines SET qty_base=?, partial_pack=? WHERE id=? AND org_id=?",
                                (keeps, 1 if keeps % item["pack_size"] else 0, line_id, ctx.org_id))
            if price is not False:
                self._set_price(ctx, s, line_id, price, price_note)
            if discount_bp is not None:
                if not isinstance(discount_bp, int) or isinstance(discount_bp, bool) or not 0 <= discount_bp <= 10000:
                    raise ValidationFailed(msg("sale.discount_pct_invalid"))
                if discount_bp > ctx.discount_limit_bp:
                    raise discount_denied(self.db, ctx, discount_bp)
                self.db.execute("UPDATE sale_lines SET discount_bp=?, discount_amount=0, discount_source=NULL,"
                                " discount_by=?, discount_approved_by=? WHERE id=?",
                                (discount_bp, ctx.user_id if discount_bp else None,
                                 ctx.approver_id if discount_bp and discount_bp > ctx.max_discount_bp else None, line_id))
            if discount_amount is not None:
                if isinstance(discount_amount, bool) or not isinstance(discount_amount, int) or discount_amount < 0:
                    raise ValidationFailed(msg("sale.discount_amount_invalid"))
                self.db.execute("UPDATE sale_lines SET discount_amount=?, discount_bp=0, discount_source=NULL,"
                                " discount_by=?, discount_approved_by=NULL, discount_approved_bp=NULL WHERE id=?",
                                (discount_amount, ctx.user_id if discount_amount else None, line_id))
            self.db.execute("UPDATE sales SET version=version+1 WHERE id=?", (sid,))
            if cut is not None:
                left = self._tab_value(ctx, sid, line_id)
                self._audit_tab_loss(ctx, s, "sale.line_reduced", {"items": 1, "units": l["qty_base"] - qty_base,
                                                                   "value": max(0, cut["value"] - left["value"])})
            changed = discount_amount or qty_base is not None or price is not False or lot is not False
            self._check_fixed_discounts(ctx, sid, line_id if changed else None)
            return self._check_below_cost(ctx, sid, losses)

    def _set_price(self, ctx: Context, s: dict, line_id: str, price: int | None, note: str | None) -> None:
        """The price of a box for this line of this invoice alone (owner 23/12/2026: an item whose new price is not registered yet).
        The shelf is never repriced from here. Above a registered price of the units he sells it is confirmed in words; below the
        cost it is refused by the caller, as a discount is. What it was, what it became and who did it stay on the line."""
        ctx.require("sales.price")
        l = next(x for x in self.get(ctx, s["id"])["lines"] if x["id"] == line_id)
        shelf = [a["pack_price"] if l["price_set"] is None else a["list_price"] for a in l["allocations"]]
        was = min((p for p in shelf if p is not None), default=None)
        before = l["price_set"] if l["price_set"] is not None else was
        if price is not None:
            if isinstance(price, bool) or not isinstance(price, int) or not 0 < price <= 10 ** 9:
                raise ValidationFailed(msg("sale.line_price_invalid"))
            if store_of(s) == "hospital":            # the claim is counted from the registered price
                raise ValidationFailed(msg("sale.line_price_hospital"))
            if shelf and set(shelf) == {price}:      # the registered price itself is no change
                price = None
        note = str(note or "").strip()[:200] or None
        if price is not None and price == l["price_set"]:
            return
        if price is None:
            self.db.execute("UPDATE sale_lines SET price_set=NULL, price_was=NULL, price_by=NULL, price_note=NULL WHERE id=? AND org_id=?", (line_id, ctx.org_id))
            if l["price_set"] is None:
                return
        else:
            if was is not None and price > was and len(note or "") < 3:
                raise Conflict(msg("sale.line_price_above", price=egp(price), was=egp(was)), code="price_above",
                               details={"price": price, "was": was})
            self.db.execute("UPDATE sale_lines SET price_set=?, price_was=?, price_by=?, price_note=? WHERE id=? AND org_id=?",
                            (price, was, ctx.approver_id or ctx.user_id, note, line_id, ctx.org_id))
        audit.record(self.db, ctx, "sale.line_price", "sale", s["id"], before={"price": before},
                     after={"price": price if price is not None else was, "line_no": l["line_no"], "item_id": l["item_id"], "name": l["item"]["name"],
                            "qty": l["qty_base"], "note": note, "approved_by": ctx.approver_id})

    def _discounted(self, ctx: Context, sid: str) -> bool:
        """Is there any discount on this open invoice: a line's own, a contract's, or one on the whole of it? A price changed
        for one line is held to the cost the same way, so it is asked about here too."""
        return self.db.one(
            "SELECT 1 FROM sales WHERE org_id=? AND id=? AND (invoice_discount_bp<>0 OR invoice_discount_amount<>0)"
            " UNION ALL SELECT 1 FROM sale_lines WHERE org_id=? AND sale_id=? AND (discount_bp<>0 OR discount_amount<>0"
            "  OR price_set IS NOT NULL)"
            " LIMIT 1", (ctx.org_id, sid, ctx.org_id, sid)) is not None

    def _discount_losses(self, ctx: Context, sid: str, draft: dict | None = None) -> dict | None:
        """U2-33: per line, how much of the pharmacy's own discount goes under the cost (exact Decimal piasters, the
        rule payment uses). A line priced under cost with no discount loses nothing here (that is a price, not a
        discount); a contract's own discount is the customer's agreement and is left to payment. None = this
        person may sell under cost (`sales.below_cost`, or the owner's approval), nothing to check.
        Update 3 (owner: «امنعه أساساً»): nobody passes, the owner included; None is no longer returned.
        `draft`: the invoice, when the caller has just read it. An invoice with no discount on it is not read at all."""
        if draft is None:
            if not self._discounted(ctx, sid):
                return {}
            draft = self.get(ctx, sid)
        out = {}
        cut = [l for l in draft["lines"] if l["discount"] > 0 or l.get("price_cut")]
        costs = self._avg_costs(ctx, draft["branch_id"], cut) if cut and store_of(draft) != "hospital" else {}
        own = (self._own_costs(ctx, draft, draft["lines"]) or (None,))[0] if cut else None
        for l in cut:
            # update 3 (review P1): a contract's discount counts too, so it is refused when the customer or the item
            # is added, not only at payment where nothing the cashier types could clear it
            disc = l["discount"] + (l.get("price_cut") or 0)          # a price lowered for the line is given away like a discount
            if l["discount_amount"] > l["gross"]:   # its box is another now, and a cheaper one: impossible, whatever the cost
                out[l["id"]] = (IMPOSSIBLE, l, disc)
                continue
            if store_of(draft) == "hospital":       # the hospital's lots at their own cost (Codex on #620)
                cost = self._hospital_cost(ctx, l.get("allocations") or [])
                if cost is None:
                    continue
            elif own is not None:                   # the boxes this line would take, each at its own cost (ADR-032)
                cost = _piasters(layers.worth([x for _, rows in own[l["id"]] for x in rows]))
                if cost is None:
                    continue
            else:
                if costs.get(l["item_id"]) is None:
                    continue
                cost = Decimal(costs[l["item_id"]]) * l["qty_base"] * 100
            loss = min(Decimal(disc), cost - l["net"])
            if loss > 0:
                out[l["id"]] = (loss, l, disc)
        return out

    def _avg_costs(self, ctx: Context, branch_id: str, lines: list) -> dict[str, str]:
        """{item: its average cost in this branch, EGP a base unit}, for the items of these lines."""
        return {r["item_id"]: r["avg_cost"] for r in self.db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id IN"
            " (SELECT value FROM json_each(?))",
            (ctx.org_id, branch_id, json.dumps([l["item_id"] for l in lines])))}

    def _at_own_cost(self, ctx: Context, sale_id: str, line_id: str) -> list[tuple[int, str | None]]:
        """The allocations this line has just written, as one row for each cost its units left at (ADR-032): the lots stay in their
        order and every other column as it was. The reports, the claim and the return read these rows. Returns [(units, EGP a
        unit)] of the line."""
        rows = [dict(r) for r in self.db.all("SELECT a.* FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id"
                                             " WHERE a.sale_line_id=? AND l.org_id=? AND l.sale_id=? ORDER BY a.rowid", (line_id, ctx.org_id, sale_id))]
        moved = {r["batch_id"]: layers.left_at(self.db, ctx.org_id, r["id"]) for r in self.db.all(
            "SELECT id, batch_id FROM stock_movements WHERE org_id=? AND ref_type='sale' AND ref_id=? AND ref_line_id=?",
            (ctx.org_id, sale_id, line_id))}
        own = [{**row, "qty_base": qty, "unit_cost": cost} for row in rows
               for qty, cost in moved.get(row["batch_id"]) or [(row["qty_base"], row["unit_cost"])]]
        for n, row in enumerate(own):
            if n < len(rows):                          # over the rows written, first: a return takes the newest row before the others
                row["id"] = rows[n]["id"]
                self.db.execute(f"UPDATE sale_allocations SET {', '.join(f'{c}=:{c}' for c in row)} WHERE id=:id AND sale_line_id IN"
                                " (SELECT id FROM sale_lines WHERE org_id=:_org AND sale_id=:_sale)", {**row, "_org": ctx.org_id, "_sale": sale_id})
            else:
                row["id"] = new_id()
                self.db.execute(f"INSERT INTO sale_allocations ({', '.join(row)}) VALUES ({', '.join(f':{c}' for c in row)})", row)
        return [(row["qty_base"], row["unit_cost"]) for row in own]

    def _own_costs(self, ctx: Context, s: dict, lines: list) -> tuple[dict[str, list], dict] | None:
        """({line: [(its allocation, [(units, EGP a unit)])]} this open invoice would take from the lots' own layers, those
        layers); None while the cost is the average (ADR-032). The lines are walked as `_plan` hands the lots out, in the order they
        were entered (one tied to a lot of its own first): a second line of the same item takes what the first one leaves."""
        if store_of(s) == "hospital" or not layers.on(self.db, ctx.org_id):
            return None
        ahead: dict[tuple, int] = {}
        wants, of = [], []
        for l in sorted(lines, key=lambda l: (l.get("lot_key") is None, l["line_no"])):
            for a in l.get("allocations") or []:
                lot = (l["item_id"], a.get("batch_id") or "")
                wants.append((*lot, ahead.get(lot, 0), a["qty"]))
                of.append((l["id"], a))
                ahead[lot] = ahead.get(lot, 0) + a["qty"]
        out: dict[str, list] = {l["id"]: [] for l in lines}
        shelf = layers.open_layers(self.db, ctx.org_id, s["branch_id"], [l["item_id"] for l in lines])
        for (line_id, a), rows in zip(of, layers.quote(shelf, wants, self._avg_costs(ctx, s["branch_id"], lines))):
            out[line_id].append((a, rows))
        return out, shelf

    def _owner_line_costs(self, ctx: Context, s: dict, lines: list, sellable: dict, items: dict) -> None:
        """What each line costs and leaves, for the owner's own sale invoice (owner 20/12/2026).

        Integer piasters, the same cost the below-cost guard and the profit report use: the branch's average cost of
        the units (`item_costs.avg_cost` is EGP per base unit), the boxes' own cost once that is the way (ADR-032), or the
        hospital lots' own cost on a hospital-store invoice. None where the cost is not known — the screen says
        «من غير تكلفة» rather than a made-up figure."""
        from ..reports import cost_per_lot
        hospital = store_of(s) == "hospital"
        costs = {} if hospital else self._avg_costs(ctx, s["branch_id"], lines)
        own, shelf = self._own_costs(ctx, s, lines) or (None, {})

        def box(qty, cost, price, size):
            pack = Decimal(cost) * (size or 1) * 100
            return {"qty": qty, "cost_pack": cost_piasters(pack), "discount_bp": cost_per_lot.discount_bp(pack, price)}
        for l in lines:
            if hospital:
                cost = self._hospital_cost(ctx, l.get("allocations") or [])
                l["cost"], l["cost_unit"] = (cost_piasters(cost) if cost is not None else None), None
            elif own is not None:                # one cost for a unit is said only when every unit has the same one
                rows = [x for _, part in own[l["id"]] for x in part]
                cost, each = _piasters(layers.worth(rows)), {c for _, c in rows}
                l["cost"] = cost_piasters(cost) if cost is not None else None
                l["cost_unit"] = cost_piasters(Decimal(each.pop()) * 100) if cost is not None and len(each) == 1 else None
                l["cost_lots"] = [box(q, c, a.get("pack_price"), a.get("pack_size"))
                                  for a, part in own[l["id"]] for q, c in part if c is not None]
                # beside each lot of the balance, what is on it: the lots of `get` and these are one list in one order
                for lot, r in zip(l["item"].get("batches") or (), sellable.get(l["item_id"], ())):
                    lot["boxes"] = [box(q, c, self._pack_price(r, dict(items[l["item_id"]])), l["item"]["pack_size"])
                                    for q, c in shelf.get((l["item_id"], r["batch_key"]), ()) if c is not None]
            else:
                c = costs.get(l["item_id"])
                unit = Decimal(c) * 100 if c is not None else None
                l["cost_unit"] = cost_piasters(unit) if unit is not None else None
                l["cost"] = cost_piasters(unit * l["qty_base"]) if unit is not None else None
            l["margin"] = l["net"] - l["cost"] if l["cost"] is not None else None

    def _hospital_cost(self, ctx: Context, allocations: list) -> Decimal | None:
        """Exact piasters: the hospital lots' own cost of these allocations; None when any has no cost (unknown)."""
        from ..inventory.hospital_store import lot_cost
        total = Decimal(0)
        for a in allocations:
            c = lot_cost(self.db, ctx.org_id, a.get("batch_id"))
            if c is None:
                return None
            total += Decimal(c) * a["qty"] * 100
        return total if allocations else None

    def _check_below_cost(self, ctx: Context, sid: str, before: dict | None) -> dict | None:
        """Refused when a change makes any line's discount go further under cost than it was (U2-33): typed, not
        only at payment. A line already approved under cost does not block other edits, and making it smaller is
        fine. The same of a fixed discount that this change leaves bigger than its line: a box chosen on one line, or a line
        taken off, moves the item's other lines to other boxes. The cost is never shown to someone without costs.read. Returns the invoice it read, after the change
        and inside its transaction: the caller's answer, so it is not read a second time."""
        if before is None:
            return None
        draft = self.get(ctx, sid)
        for lid, (loss, l, disc) in (self._discount_losses(ctx, sid, draft) or {}).items():
            if loss <= (before.get(lid) or (0,))[0]:
                continue
            name = l["item"]["name"]
            if loss == IMPOSSIBLE:
                raise _discount_past_line(l)
            if l.get("price_cut") and not l["discount"]:
                least = None
                if ctx.can("costs.read"):              # the lowest price of a box that does not go under the cost
                    pack, cost = l["item"]["pack_size"], Decimal(l["net"]) + loss
                    least = max(1, int(cost * pack / l["qty_base"]))
                    while alloc_gross(l["qty_base"], {"pack_price": least, "unit_price": unit_price(least, pack), "pack_size": pack}) < cost:
                        least += 1
                raise ValidationFailed(msg("sale.line_price_below_cost", name=name)
                                       + (msg("sale.line_price_least", price=egp(least)) if least else ""),
                                       code="below_cost", details={"line_id": lid, **({"least_price": least} if least else {})})
            note = msg("sale.line_below_cost_contract" if l.get("discount_source") == "contract"
                       else "sale.line_below_cost").format(name=name)
            details = {"label": msg("sale.below_cost_label").format(name=name), "line_id": lid}
            if ctx.can("costs.read"):
                import math
                most = max(0, l["discount"] - math.ceil(loss))          # the discount on this line that stays at cost
                note += msg("sale.line_below_cost_max").format(amount=egp(most))
                details["max_discount"] = most
            raise ValidationFailed(note, code="below_cost", details=details)
        return draft

    def _check_fixed_discounts(self, ctx: Context, sid: str, line_id: str | None) -> None:
        """A fixed discount is held to the same limit as a percent: its share of the line's price (and the invoice
        discount with the lines' own discounts, of the invoice) may not pass the person's limit, or the approver's.
        Checked after the change, inside the same transaction, so a refusal rolls it back."""
        if not self._discounted(ctx, sid):
            return
        draft = self.get(ctx, sid)
        for l in draft["lines"]:
            if l["id"] != line_id or not l["discount_amount"]:
                continue
            if l["discount_amount"] > l["gross"]:     # U2-0: a discount bigger than the line is impossible, not a warning
                raise ValidationFailed(msg("sale.item_discount_exceeds",
                                           discount=egp(l['discount_amount']), gross=egp(l['gross'])),
                                       code="discount_exceeds_value")
            fixed = l["discount"] - l["invoice_share"] - discount_of(l["gross"], l["discount_bp"])
            bp = equivalent_bp(fixed, l["gross"])
            if bp > ctx.discount_limit_bp:
                raise discount_denied(self.db, ctx, bp, label=f"خصم {egp(fixed)} ج على الصنف")
            if bp > ctx.max_discount_bp:
                self.db.execute("UPDATE sale_lines SET discount_approved_by=?, discount_approved_bp=? WHERE id=?",
                                (ctx.approver_id, bp, l["id"]))
        if draft.get("invoice_discount_amount"):
            left = draft["subtotal"] - sum(l["discount"] - l["invoice_share"] for l in draft["lines"])
            if draft["invoice_discount_amount"] > left:     # U2-0: more than what is left to pay is impossible
                raise ValidationFailed(msg("sale.invoice_discount_exceeds",
                                           discount=egp(draft['invoice_discount_amount']), left=egp(left)),
                                       code="discount_exceeds_value")
        if draft.get("invoice_discount_amount") or draft.get("invoice_discount_bp"):
            own = own_discount(draft["lines"])
            bp = equivalent_bp(own, draft["subtotal"])
            if bp > ctx.discount_limit_bp:
                raise discount_denied(self.db, ctx, bp, label=f"خصم {egp(own)} ج على الفاتورة")
            if bp > ctx.max_discount_bp and ctx.approver_id:
                self.db.execute("UPDATE sales SET invoice_discount_approved_by=?, invoice_discount_approved_bp=? WHERE id=?",
                                (ctx.approver_id, bp, sid))

    def set_invoice_discount(self, ctx: Context, sid: str, *, amount: int | None = None,
                             bp: int | None = None) -> dict:
        """One discount on the whole invoice, EGP (piasters) or percent, after the lines' own discounts; spread over
        the lines by the largest-remainder rule (`invoice_discount_shares`). 0 / 0 removes it."""
        ctx.require("sales.create")
        for v, note in ((amount, msg("sale.discount_amount_invalid")), (bp, msg("sale.discount_pct_invalid"))):
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                raise ValidationFailed(note)
        if bp is not None and bp > 10000:
            raise ValidationFailed(msg("sale.discount_pct_invalid"))
        if amount and bp:
            raise ValidationFailed(msg("sale.discount_both"))
        amount, bp = amount or 0, bp or 0
        with self.db.transaction():
            s = self._draft(ctx, sid)
            losses = self._discount_losses(ctx, sid)
            before = {"amount": s["invoice_discount_amount"], "bp": s["invoice_discount_bp"]}
            self.db.execute("UPDATE sales SET invoice_discount_amount=?, invoice_discount_bp=?, invoice_discount_by=?,"
                            " invoice_discount_approved_by=NULL, invoice_discount_approved_bp=NULL, version=version+1 WHERE id=?",
                            (amount, bp, ctx.user_id if amount or bp else None, sid))
            self._check_fixed_discounts(ctx, sid, None)
            draft = self._check_below_cost(ctx, sid, losses)
            audit.record(self.db, ctx, "sale.invoice_discount", "sale", sid, before=before,
                         after={"amount": amount, "bp": bp, "approved_by": ctx.approver_id})
        return draft

    # ------------------------------------------------------------ home delivery
    def delivery_status(self, ctx: Context, sid: str, status: str, *, confirm_old: bool = False,
                        confirm_shift: str | None = None) -> dict:
        """out -> delivered -> settled. 'settled' = the courier handed the cash: it enters the drawer now.

        Review of 15/12/2026 (P1-1): an invoice from an older shift or day asks first, with its sale date and
        amount, before its cash is added to the drawer that is open now — «وصل المبلغ» is the only cheap exit
        for those invoices and the close waits on them, so it is exactly where a wrong drawer picks up money.
        confirm_old is the cashier's yes, sent back after the screen showed him the date and the amount.
        confirm_shift is the drawer that question named. The yes is for THAT drawer and only that one: inside the
        posting transaction it is compared with the receiving shift resolved now, and any explicit mismatch asks again
        with the current drawer and writes nothing — including when the money would have landed on the selling till's
        own drawer, because the till can be rebound to another register between the question and the yes. The client
        never chooses the drawer; it only says which one it saw."""
        ctx.require("sales.create")
        if status not in ("delivered", "settled"):
            raise ValidationFailed(msg("sale.delivery_state_invalid"))
        with self.db.transaction():
            d = self.db.one("SELECT d.*, s.status sale_status, s.branch_id, s.sale_no, s.shift_id, s.created_by,"
                            " s.completed_at"
                            " FROM sale_deliveries d"
                            " JOIN sales s ON s.id=d.sale_id WHERE d.sale_id=? AND d.org_id=?", (sid, ctx.org_id))
            if not d or d["sale_status"] != "completed":
                raise NotFound(msg("sale.delivery_not_found"))
            order = ["out", "delivered", "settled"]
            if d["status"] not in order or order.index(status) <= order.index(d["status"]):
                raise Conflict(msg("sale.delivery_state_taken"), code="delivery_state")
            if status == "settled":
                if not d["shift_id"]:
                    # B2 review P1: a sale in no shift yet joins the open one; with none open (a 0-cash delivery
                    # records nothing) its card / wallet / credit amount would belong to no shift ever
                    cash.require_open_shift(self.db, ctx, d["branch_id"])
                # Only a hand-in that carries cash picks a drawer: a cashless delivery records nothing, so it must not
                # be refused for want of an open shift it never needed (it settled with no cash row before this patch)
                if d["cash_due"] > 0:
                    # review of 15/12/2026 (P1-3): the hand-in counts toward the drawer that RECEIVES the cash, so
                    # the drawer the question names is the caller's own open shift, never the selling register's
                    receiving = cash.require_open_shift(self.db, ctx, d["branch_id"])
                    # a yes counts only for the drawer it names; a yes naming another drawer always asks again, even
                    # when the receiving drawer is the sale's own (the till may have been rebound to another register
                    # after the question was shown). A fresh click carries no name and keeps its one-step path; the
                    # route never sends confirm_old without the name, so a bare yes cannot arrive from a screen.
                    stale = confirm_old and confirm_shift is not None and confirm_shift != receiving
                    if stale or (not confirm_old and _settles_into_another_drawer(self.db, d, receiving)):
                        # registers are keyed (org_id, branch_id, id): the join takes all three, so two branches
                        # that each have a register 2 can never name each other's drawer
                        drawer = self.db.one("SELECT r.name FROM cash_shifts s JOIN registers r"
                                             " ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
                                             " WHERE s.id=? AND s.org_id=?", (receiving, ctx.org_id))
                        # the second question says the drawer changed: the same lead-in twice reads as a repeat
                        text = (msg("sale.old_delivery_drawer_changed", sale_no=d["sale_no"], amount=egp(d["cash_due"]))
                                if stale else
                                msg("sale.old_delivery_confirm", sale_no=d["sale_no"], amount=egp(d["cash_due"])))
                        raise Conflict(
                            text,
                            code="old_delivery_confirm",
                            details={"sale_no": d["sale_no"], "sale_date": d["completed_at"],
                                     "amount": d["cash_due"], "shift_id": receiving,
                                     "register_name": drawer["name"] if drawer else None})
                shift = cash.record(self.db, ctx, d["cash_due"], "sale", sid, f"تسليم مبلغ توصيل الفاتورة {d['sale_no']}",
                                    branch_id=d["branch_id"]) \
                    or cash.open_shift_id(self.db, ctx, d["branch_id"])
                # completed while no shift was open: it belongs to the shift its cash came into (#324 M9)
                if shift:
                    self.db.execute("UPDATE sales SET shift_id=? WHERE id=? AND org_id=? AND shift_id IS NULL",
                                    (shift, sid, ctx.org_id))
                self.db.execute("UPDATE sale_deliveries SET status='settled', settled_at=?, settled_by=?,"
                                " delivered_at=coalesce(delivered_at, ?) WHERE sale_id=?",
                                (_now(), ctx.user_id, _now(), sid))
            else:
                self.db.execute("UPDATE sale_deliveries SET status='delivered', delivered_at=? WHERE sale_id=?",
                                (_now(), sid))
            # review full-2026-12-04 M-028, re-cut to keep the rule review #324 M3 set (any sales.create holder may
            # settle another cashier's delivery): the settlement is no longer silent. The audit row names who
            # settled and whose sale it was, and the owner is told when the two are not the same person, so the
            # cash the courier handed can be accounted for after the fact.
            by_another = bool(d["created_by"] and d["created_by"] != ctx.user_id)
            audit.record(self.db, ctx, f"delivery.{status}", "sale", sid,
                         after={"cash": d["cash_due"], "settled_by": ctx.user_id,
                                "sale_created_by": d["created_by"], "settled_by_another": by_another})
            if status == "settled" and by_another:
                notify.emit(self.db, ctx, "delivery", "warning",
                            f"تسليم فلوس توصيل فاتورة {d['sale_no']} — {egp(d['cash_due'])} ج",
                            "سلّمها موظف غير اللي باع الفاتورة؛ راجع الخزينة قبل ما تقفل الشيفت.", "sale", sid)
        # committed: a cashier who may settle but not open another cashier's invoice still gets a success,
        # else the 403 released the retry key and the retry answered delivery_state (#324 M3)
        try:
            return self.get(ctx, sid)
        except Forbidden:
            return {"id": sid, "sale_no": d["sale_no"], "delivery": {"status": status}}

    def _close_cashless_delivery(self, ctx: Context, sid: str, d) -> None:
        """A delivery paid in full without cash (cash_due 0) closes with the return itself (owner 05/12/2026):
        the customer is handing the goods back, so the order arrived and the courier carries nothing to hand
        in. No cash moves, but the sale still has to land in a shift: a shift report counts the card / wallet
        amount of the sales that belong to it, and a sale belonging to no shift is counted nowhere. So it joins
        the open shift the way «وصل المبلغ إلى الخزينة» does, and with none open it waits for one exactly like
        that path refuses (review P2)."""
        shift = d["shift_id"] or cash.open_shift_id(self.db, ctx, d["branch_id"])
        if not shift:
            cash.require_open_shift(self.db, ctx, d["branch_id"])     # raises no_open_shift: nothing written
        at = _now()
        self.db.execute("UPDATE sale_deliveries SET status='settled', settled_at=?, settled_by=?,"
                        " delivered_at=coalesce(delivered_at, ?) WHERE sale_id=? AND org_id=?",
                        (at, ctx.user_id, at, sid, ctx.org_id))
        if not d["shift_id"]:
            self.db.execute("UPDATE sales SET shift_id=? WHERE id=? AND org_id=? AND shift_id IS NULL",
                            (shift, sid, ctx.org_id))
        audit.record(self.db, ctx, "delivery.settled", "sale", sid,
                     before={"status": d["status"], "cash_due": d["cash_due"]},
                     after={"status": "settled", "cash": 0, "closed_by": "return"})

    def open_deliveries(self, ctx: Context) -> list[dict]:
        ctx.require("sales.create")
        return [dict(r) for r in self.db.all(
            "SELECT d.*, s.sale_no, s.total, s.completed_at, c.name customer FROM sale_deliveries d JOIN sales s"
            " ON s.id=d.sale_id LEFT JOIN customers c ON c.id=s.customer_id WHERE d.org_id=? AND s.branch_id=?"
            " AND d.status IN ('out','delivered') ORDER BY s.completed_at", (ctx.org_id, ctx.branch_id))]

    # ------------------------------------------------------------ returns / void
    def refund_method_for(self, ctx: Context, sid: str, channel_id: str | None = None
                          ) -> tuple[str | None, str | None]:
        """The way the money goes back on this invoice, worked out here instead of on the screen (part 2 of
        simple returns): one way paid -> that way; mixed -> the original tenders; nothing -> the plain reason."""
        from . import refunds
        s = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
        if not s:
            raise NotFound(msg("sale.invoice_not_found"))
        p = refunds.plan(self.db, ctx, s, rules=refunds.rule_settings(self.db, ctx.org_id))
        method, channel = refunds.method_for(p)
        if method is None:
            raise Conflict(p["note"] or msg("sale.refund_no_method"), code="refund_no_method")
        # a wallet the cashier picked is never thrown away (review of part 2, finding 4); and a channel only
        # means anything for a wallet refund (finding 1)
        return method, ((channel or channel_id) if method == "transfer" else None)

    def return_items(self, ctx: Context, sid: str, lines: dict[str, int], *, refund_method: str,
                     reason: str, give_back_change: bool = True, channel_id: str | None = None,
                     _exchange: bool = False, _preview: bool = False, _exchange_sale_id: str | None = None,
                     expected_refund: int | None = None, expected_change_back: int | None = None,
                     expected_payments: list | None = None) -> dict:
        """lines: {sale_line_id: base_units_returned}. Stock goes back to the
        same batches it left from (latest-taken first)."""
        ctx.require("sales.return")
        if refund_method in ("", "auto"):
            # the one confirmation screen sends no choice when the sale was paid one way (part 2)
            refund_method, channel_id = self.refund_method_for(ctx, sid, channel_id)
        if refund_method not in ("cash", "card", "credit", "transfer", "original"):
            raise ValidationFailed(msg("sale.refund_method_invalid"))
        if channel_id is not None and (refund_method != "transfer" or not isinstance(channel_id, str)):
            raise ValidationFailed(msg("sale.refund_wallet_original"))
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise ValidationFailed(msg("sale.return_reason"))
        if not isinstance(lines, dict) or not lines:      # a return of nothing is not a return
            raise ValidationFailed(msg("sale.return_items"), code="empty_return")
        with self.db.transaction():
            s = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
            if not s:
                raise NotFound(msg("sale.invoice_not_found"))
            if s["status"] != "completed":
                raise Conflict(msg("sale.return_only_completed"))
            if s["created_by"] != ctx.user_id:
                ctx.require("sales.return_others")
            days = return_window_days(self.db, ctx.org_id)
            age = (self.today - _local_date(s["completed_at"])).days
            if age > days:
                ctx.require("sales.return_late")
            if refund_method == "credit" and not s["customer_id"]:
                raise ValidationFailed(msg("sale.refund_account_needs_customer"))
            if s["kind"] == "delivery":
                # the courier may still hold the money (or bring the goods back): a return before the settlement
                # would refund, restock or reduce a debt for a sale whose outcome is not known yet
                # (owner 05/12/2026: only while he really holds CASH - an invoice paid in full without cash has
                # nothing to hand in, so its return goes through and closes the delivery here)
                from . import refunds
                d = self.db.one("SELECT d.status, d.cash_due, s.shift_id, s.branch_id FROM sale_deliveries d"
                                " JOIN sales s ON s.id=d.sale_id WHERE d.sale_id=? AND d.org_id=?",
                                (sid, ctx.org_id))
                if refunds.delivery_waits_for_cash(d):
                    raise Conflict(msg("sale.delivery_not_settled").format(steps=refunds.DELIVERY_CASH_STEPS),
                                   code="delivery_not_settled")
                if d["status"] != "settled":
                    self._close_cashless_delivery(ctx, sid, d)
            refund = 0
            line_refunds: dict[str, int] = {}
            history: list[dict] | None = None
            restricted: list[str] = []
            for line_id, qty in lines.items():
                if not isinstance(qty, int) or qty <= 0:
                    raise ValidationFailed(msg("sale.return_qty_invalid"))
                l = self.db.one("SELECT * FROM sale_lines WHERE id=? AND sale_id=?", (line_id, sid))
                if not l:
                    raise NotFound(msg("sale.line_not_in_invoice"))
                nr = self.db.one("SELECT c.name, i.name_en, i.name_ar FROM items i JOIN categories c ON c.id=i.category_id"
                                 " WHERE i.id=? AND c.no_return=1", (l["item_id"],))
                if nr:
                    restricted.append(f"{nr['name_en'] or nr['name_ar']} ({nr['name']})")
                    if not ctx.allowed("sales.return_restricted"):
                        raise Forbidden(msg("sale.return_restricted").format(section=nr["name"]),
                                        code="approval_required",
                                        details={"permission": "sales.return_restricted",
                                                 "label": f"مرتجع صنف من قسم «{nr['name']}»"})
                allocs = [dict(a) for a in self.db.all(
                    "SELECT *, rowid rid FROM sale_allocations WHERE sale_line_id=? ORDER BY rowid DESC", (line_id,))]
                is_service = bool(self.db.one("SELECT is_service FROM items WHERE id=?", (l["item_id"],))["is_service"])
                remaining_returnable = sum(a["qty_base"] - a["returned_qty"] for a in allocs)
                if qty > remaining_returnable:
                    raise Conflict(msg("sale.return_max_qty").format(qty=remaining_returnable), code="return_exceeds")
                left = qty
                kept = {a["id"]: a["qty_base"] - a["returned_qty"] for a in allocs}
                fx = {"fixed": line_fixed(l)} if line_fixed(l) else {}     # sales before 0041: the call as before
                before = kept_value(allocs, kept, l["discount_bp"], l["line_total"], **fx)
                if history is None:
                    history = returns_history(self.db, ctx.org_id, [sid]).get(sid, [])
                rest = outstanding_value(allocs, kept, l["discount_bp"], l["line_total"], line_id, history, **fx)
                for a in allocs:
                    can = a["qty_base"] - a["returned_qty"]
                    take = min(can, left)
                    if take <= 0:
                        continue
                    if not is_service:
                        # the units go back at the cost they left with (the sale's own allocation), so the shelf
                        # cost is reweighed the way a purchase reweighs it (owner 05/12/2026); a line whose cost was
                        # never known passes None and changes nothing
                        inventory.post_movement(self.db, ctx, item_id=l["item_id"], qty_delta=take,
                                                batch_id=a["batch_id"], movement_type="sale_return",
                                                unit_cost=(Decimal(a["unit_cost"])
                                                           if a["unit_cost"] is not None else None),
                                                ref_type="sale", ref_id=sid, ref_line_id=line_id,
                                                branch_id=s["branch_id"], note=reason)
                    self.db.execute("UPDATE sale_allocations SET returned_qty=returned_qty+? WHERE id=?",
                                    (take, a["id"]))
                    kept[a["id"]] -= take
                    left -= take
                    if left == 0:
                        break
                # refund = what the kept units were worth before minus after: all the returns of a
                # line add up to exactly what was paid for it, never a piaster more or less
                r = before - kept_value(allocs, kept, l["discount_bp"], l["line_total"], **fx)
                if l["line_total"] is not None:
                    # reconciled with what this line still holds (outstanding_value, the reports' figure too):
                    # never more than the line in all, never negative, and the return that empties the line
                    # settles it exactly
                    r = rest if not any(kept.values()) else max(0, min(r, rest))
                line_refunds[line_id] = r
                refund += r
            # U2-14: the return that empties the invoice gives its rounding back (up or down), so the customer gets
            # exactly what he paid in all and nobody gains by a return; a partial return is never rounded
            # (review P1) with a rounding down, the lines are worth more than was paid: no return, alone or added up,
            # may give back more than the invoice took for its items (total - delivery fee); the emptying one settles
            # exactly what is left of it
            emptied = not self.db.one(
                "SELECT 1 FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id WHERE l.sale_id=?"
                " AND l.org_id=? AND a.qty_base > a.returned_qty LIMIT 1", (sid, ctx.org_id))
            rounding_back = 0
            if s["rounding"]:
                # the invoice took for its items: the exact total plus its cash rounding, less the delivery fee
                paid_back = self.db.one("SELECT coalesce(sum(total),0) t FROM sale_returns WHERE sale_id=? AND org_id=?",
                                        (sid, ctx.org_id))["t"]
                left = max(0, s["total"] + s["rounding"] - (s["delivery_fee"] or 0) - paid_back)
                new = left if emptied else min(refund, left)
                rounding_back, refund = new - refund, new
            if expected_refund is not None and refund != expected_refund:
                # what the confirmation screen showed is what gets saved: anything else is read again (part 2)
                raise Conflict(msg("sale.refund_changed_amount").format(before=egp(expected_refund), after=egp(refund)), code="refund_changed",
                               details={"expected": expected_refund, "refund": refund})
            from ..finance import money
            from . import refunds

            rules = refunds.rule_settings(self.db, ctx.org_id)
            cash_override = False
            if refund_method in ("cash", "card", "transfer"):
                # a refund to the card follows the same cap: money never received cannot go back to a card either
                # #142 (owner's rule, 11/11): cash can be paid back only for money the shop actually received
                # on this sale (cash, card or transfer; a courier's cash only once it was handed in), minus what
                # was already paid back in cash or to the card. The part sold on the customer's account goes
                # back to the account, so a debt can never turn into cash out of the drawer.
                # (a delivery sale reaches here only once settled, so its courier cash is in the drawer)
                received = (s["paid_cash"] or 0) + (s["paid_card"] or 0) + (s["paid_transfer"] or 0)
                # a transfer the owner or a manager marked "not received" is money the shop never got: it funds no
                # refund, in cash or to a card (#324 M2-01)
                # ... and only the part confirmed when a reviewer approved part of it (#324 M2-01)
                unreceived = False
                if s["paid_transfer"]:
                    from .attachments import transfer_state
                    state = transfer_state(self.db, ctx.org_id, sid, s["paid_transfer"])
                    eligible = state["received"] if rules["refund_unreviewed_wallet"] else state["verified"]
                    unreceived = eligible < s["paid_transfer"]
                    received -= s["paid_transfer"] - eligible
                done = {r["refund_method"]: r["t"] for r in self.db.all(
                    "SELECT refund_method, coalesce(sum(total), 0) t FROM sale_returns WHERE sale_id=? AND org_id=?"
                    " AND refund_method IN ('cash', 'card', 'transfer') GROUP BY refund_method", (sid, ctx.org_id))}
                refunded = sum(done.values())
                can = max(0, received - refunded)
                # U2-0 (owner 21/11): a refund goes back by the way the money came in, never above what that way
                # brought on this invoice. Back to a card / wallet: only money that came by card or transfer.
                # Cash for an invoice paid by card is a rare real exception: owner or manager, with the reason.
                by_cash = (s["paid_cash"] or 0) - done.get("cash", 0)
                if refund_method in ("card", "transfer"):
                    capacity = dict(refunds.original_capacity(self.db, ctx, s, 0, rules=rules))
                    by_card = sum(room for (method, _), room in capacity.items() if method == "card")
                if refund_method == "transfer":
                    channels = [ch for method, ch in capacity if method == "transfer"]
                    if channel_id is None and len(channels) == 1:
                        channel_id = channels[0]
                    if channel_id not in channels:
                        raise Conflict(msg("sale.refund_wallet_paid_with"), code="refund_wallet_channel")
                    room = min(can, capacity["transfer", channel_id])
                    if refund > room:
                        raise Conflict(msg("sale.refund_wallet_room").format(room=egp(room)),
                                       code="refund_exceeds_method", details={"max_transfer": room, "refund": refund})
                if refund_method == "card" and max(0, by_card) < refund <= can:
                    raise Conflict(msg("sale.refund_card_amount").format(max=egp(max(0, min(by_card, can)))),
                                   code="refund_exceeds_method", details={"max_card": max(0, min(by_card, can)), "refund": refund})
                # also inside an exchange: the replacement would record this money as cash-paid, and its own return
                # could then pay it out in cash (Codex P1 on #403), so card money never turns into cash without
                # the owner's or a manager's approval
                if refund_method == "cash" and refund > max(0, by_cash) and refund <= can:
                    cash_override = True
                    permission = "sales.refund_other_method"
                    if _preview:
                        ctx.require(permission)
                    elif not ctx.approver_id or permission not in ctx.approver_permissions:
                        raise Forbidden(msg("sale.cash_override_needs_approval"),
                                        code="approval_required", details={"permission": permission})
                if refund > can:
                    how = "نقدًا" if refund_method == "cash" else "على البطاقة"
                    if unreceived:
                        raise Conflict(msg("sale.refund_transfer_unconfirmed").format(how=how, can=egp(can)),
                                       code="cash_refund_exceeds_paid",
                                       details={"max_cash": can, "refund": refund, "transfer_not_received": True})
                    raise Conflict(msg("sale.credit_part_not_cash", how=how, can=egp(can)),
                                   code="cash_refund_exceeds_paid", details={"max_cash": can, "refund": refund})
            if refund_method == "credit" and rules["refund_cap_mixed_credit"] and refunds.has_multiple_tenders(self.db, ctx.org_id, s):
                limit = dict(refunds.original_capacity(self.db, ctx, s, 0, rules=rules))["credit", None]
                if refund > limit:
                    raise Conflict(msg("sale.refund_credit_room").format(limit=egp(limit)), code="refund_exceeds_method",
                                   details={"max_credit": limit, "refund": refund})

            if refund_method in ("original", "card"):
                payments = refunds.allocate(self.db, ctx, s, refund, rounding_back,
                                             0 if emptied else max(0, s["rounding"]),
                                             rules=rules, only="card" if refund_method == "card" else None)
                # A zero-value return still needs an event and its stock history.
                if not payments:
                    method = "cash" if refund_method == "original" else refund_method
                    if refund_method == "original" and rounding_back < 0:
                        method = next((m for m, paid in (("card", s["paid_card"]), ("transfer", s["paid_transfer"]),
                                                        ("credit", s["on_credit"])) if paid), method)
                    payments = [{"method": method, "channel_id": None, "amount": 0}]
            else:
                payments = [{"method": refund_method, "channel_id": channel_id, "amount": refund}]
            # each way's own limit has spoken by now, with its own words; this one is over all of them together
            all_ways = refunds.all_ways_room(self.db, ctx, s, rules=rules)
            if all_ways is not None and refund > all_ways:
                raise Conflict(msg("sale.refund_over_arrived").format(limit=egp(all_ways)), code="refund_exceeds_method",
                               details={"max_refund": all_ways, "refund": refund})

            names = {c["id"]: c["name"] for c in self.db.all(
                "SELECT id, name FROM payment_channels WHERE org_id=?", (ctx.org_id,))}
            for p in payments:
                p["channel"] = names.get(p["channel_id"])
            if rounding_back and refund_method == "original":
                # Keep rounding with cash when present. Otherwise the first tender anchors the audit.
                primary = next((p for p in payments if p["method"] == "cash"), payments[0])
            else:
                primary = payments[0]
            verified_wallet = {}
            if rules["refund_unreviewed_wallet"] and any(p["method"] == "transfer" for p in payments):
                verified_wallet = dict(refunds.original_capacity(self.db, ctx, s, 0, rules=rules, verified_only=True))
            rid, created_at = new_id(), _now()
            if refund_method == "cash" or any(p["method"] == "cash" and p["amount"] for p in payments):
                acting_shift = cash.require_open_shift(self.db, ctx, s["branch_id"])
            else:
                acting_shift = self._acting_shift(ctx, s)
            electronic, verified_parts = {}, {}
            for part in (primary, *(p for p in payments if p is not primary)):
                pay_id = rid if part is primary else new_id()
                method, channel, amount = part["method"], part["channel_id"], part["amount"]
                part["id"] = pay_id
                self.db.execute("INSERT INTO sale_returns (id, org_id, sale_id, total, rounding, refund_method, reason,"
                                " created_by, created_at, channel_id, part_of, acting_shift_id, register_recorded)"
                                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (pay_id, ctx.org_id, sid, amount, rounding_back if part is primary else 0,
                                 method, reason.strip(), ctx.user_id, created_at, channel,
                                 None if part is primary else rid, acting_shift, int(acting_shift is not None)))
                if method == "credit" and amount:
                    self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id,"
                                    " created_by) VALUES (?,?,?,?, 'return', ?, ?)",
                                    (new_id(), ctx.org_id, s["customer_id"], -amount, pay_id, ctx.user_id))
                if method == "cash":
                    if not (_exchange or _preview):
                        cash.record(self.db, ctx, -amount, "refund", pay_id, reason, branch_id=s["branch_id"])
                if method in money.METHODS and amount:
                    note = f"مرتجع فاتورة {s['sale_no']}"
                    confirmed = None
                    if method == "transfer":
                        confirmed = min(amount, verified_wallet.get((method, channel), 0)) if (
                            rules["refund_unreviewed_wallet"]) else amount
                        verified_parts[pay_id] = confirmed
                    electronic[pay_id] = money.refund_tender(self.db, ctx, sid, method, channel, amount,
                                                            return_id=pay_id, note=note, deferred=_exchange,
                                                            verified_amount=confirmed)
            # The sale stores the unrounded value of the returned items.
            self.db.execute("UPDATE sales SET returned_total=returned_total+? WHERE id=? AND org_id=?",
                            (refund - rounding_back, sid, ctx.org_id))
            change_back = 0
            if give_back_change and emptied and (refund_method == "cash" or
                                                 (refund_method == "original" and s["paid_cash"])):
                change_back = self._give_back_kept_change(
                    ctx, s, f"مرتجع فاتورة {s['sale_no']}: الباقي اللي اتساب رصيد رجع نقدي", kind="return")
            if expected_change_back is not None and change_back != expected_change_back:
                # the kept change handed back in cash is money too: it is confirmed on the same screen (part 2)
                raise Conflict(msg("sale.change_changed").format(before=egp(expected_change_back), after=egp(change_back)), code="refund_changed",
                               details={"expected_change_back": expected_change_back, "change_back": change_back})
            if expected_payments is not None and _parts_key(payments) != _parts_key(expected_payments):
                # where the money goes is what the cashier confirmed, not only how much (Codex on #601): another
                # return on the same invoice in between can move the same total to another way
                raise Conflict(msg("sale.refund_method_changed"), code="refund_changed",
                               details={"expected_payments": expected_payments, "refund_payments": payments})
            wallet_parts = electronic.get(rid, [])
            audit.record(self.db, ctx, "sale.return", "sale", sid,
                         after={"return_id": rid, "refund": refund, "method": refund_method, "lines": lines,
                                "line_refunds": line_refunds, "rounding": rounding_back or None,
                                **({"refund_payments": payments} if refund_method == "original" else {}),
                                **({"exchange_sale_id": _exchange_sale_id} if _exchange_sale_id else {}),
                                **({"cash_override": True, "reason": reason.strip()} if cash_override else {}),
                                **({"channel_id": channel_id, "wallet_account_id": wallet_parts[0][0] if wallet_parts else None}
                                   if refund_method == "transfer" else {}),
                                **({"card_only": True} if any(p["method"] == "card" for p in payments) else {})})
            notify.emit(self.db, ctx, "return", "error" if restricted else "warning"
                        if age > days or s["created_by"] != ctx.user_id else "info",
                        f"مرتجع {_REFUND_WORD.get(refund_method, '')}{egp(refund)} ج — فاتورة {s['sale_no']}",
                        f"السبب: {reason.strip()}" + (f" · بعد {age} يوم" if age > days else "")
                        + (" · الفاتورة باعها شخص آخر" if s["created_by"] != ctx.user_id else "")
                        + (f" · ⚠ أصناف لا يُقبل إرجاعها: {'، '.join(restricted)}" if restricted else "")
                        + registers.alert_suffix(self.db, ctx, s["branch_id"]), "sale", sid)
        # Codex P1: the kept change paid back with it, shown to the cashier on its own (not goods value)
        result = {"return_id": rid, "refund": refund, "change_back": change_back, "refund_payments": payments}
        if _exchange:
            result["_electronic"] = electronic
            result["_verified_wallet"] = verified_parts
        return result

    def find_for_return(self, ctx: Context, q: str, limit: int = 20) -> list[dict]:
        """Completed sales to return from, by invoice number, item code or barcode, or customer phone or name
        (part 3 item 6a). Newest first; each line says sold / already returned / still returnable and its net
        after the discount, and each sale whether it is inside the return window. Only sales the person may see."""
        ctx.require("sales.return")
        term = (q or "").strip()
        if not term:
            return []
        ids: list[str] = []
        args_base = (ctx.org_id,)
        by_number: set[str] = set()
        if term.isdigit() and len(term) <= 9:
            ids += [r["id"] for r in self.db.all("SELECT id FROM sales WHERE org_id=? AND status='completed' AND sale_no=?"
                                                 " ORDER BY completed_at DESC LIMIT ?", (*args_base, int(term), limit))]
            by_number = set(ids)
        # M-022: both lookups start from the item or the customer (a handful of rows, by index) and only then
        # read the sales; they used to start from every completed sale of the pharmacy and read every line of each
        # (two sales completed at the same instant keep a fixed order: newest time, then highest id, so a limit never hides one by chance)
        ids += [r["id"] for r in self.db.all(
            "SELECT s.id FROM sale_lines l JOIN sales s ON s.id=l.sale_id WHERE s.org_id=? AND s.status='completed'"
            " AND l.item_id IN (SELECT id FROM items WHERE org_id=? AND code=? UNION"
            " SELECT item_id FROM item_barcodes WHERE org_id=? AND barcode=?)"
            " GROUP BY s.id ORDER BY s.completed_at DESC, s.id DESC LIMIT ?", (ctx.org_id, ctx.org_id, term, ctx.org_id, term, limit))]
        ids += [r["id"] for r in self.db.all(
            "SELECT s.id FROM sales s WHERE s.org_id=? AND s.status='completed' AND s.customer_id IN"
            " (SELECT id FROM customers WHERE org_id=? AND (phone=? OR name LIKE ?))"
            " ORDER BY s.completed_at DESC, s.id DESC LIMIT ?",
            (ctx.org_id, ctx.org_id, term, f"%{term}%" if len(term) >= 3 else term, limit))]
        days = return_window_days(self.db, ctx.org_id)
        out, seen = [], set()
        for sid in ids:
            if sid in seen or len(out) >= limit:
                continue
            seen.add(sid)
            try:
                sale = self.get(ctx, sid)
            except Forbidden:
                # UI P1-1 (full review 15/12): a colleague's invoice is not silently missing any more. The person
                # learns it exists and who sold it — never its items or amounts — and opens it with an approval.
                # only for the number he was handed: an item code or a customer's phone does not list who sold
                # to whom (review of item 8)
                stub = self._colleague_stub(ctx, sid) if sid in by_number else None
                if stub:
                    out.append(stub)
                continue
            age = (self.today - _local_date(sale["completed_at"])).days
            lines = []
            for l in sale["lines"]:
                sold = sum(a["qty"] for a in l["allocations"])
                back = sum(a.get("returned_qty") or 0 for a in l["allocations"])
                lines.append({"id": l["id"], "item_id": l["item_id"], "name": l["item"]["name"],
                              "code": l["item"].get("code"), "sold": sold, "returned": back,
                              "returnable": sold - back, "net": l["net"], "discount_bp": l["discount_bp"]})
            out.append({"id": sid, "sale_no": sale["sale_no"], "completed_at": sale["completed_at"], "total": sale["total"],
                        "customer": (sale.get("customer") or {}).get("name"), "customer_id": sale["customer_id"],
                        "paid_cash": sale["paid_cash"], "on_credit": sale["on_credit"], "paid_card": sale["paid_card"],
                        "age_days": age, "in_window": age <= days, "window_days": days, "lines": lines})
        return out

    def _colleague_stub(self, ctx: Context, sid: str) -> dict | None:
        """One line for an invoice another person sold that this person may not open (UI P1-1): its number,
        time and seller only. No items, no amounts, no customer. Only for a person who can read his own
        invoices, so nothing new is shown to anyone who could not search at all."""
        if not ctx.can("sales.read"):
            return None
        r = self.db.one("SELECT s.id, s.sale_no, s.status, s.completed_at, s.created_by, u.full_name seller FROM sales s"
                        " LEFT JOIN users u ON u.id=s.created_by WHERE s.id=? AND s.org_id=? AND s.branch_id IS ?",
                        (sid, ctx.org_id, ctx.branch_id))
        if not r or r["created_by"] == ctx.user_id:
            return None
        return {"id": r["id"], "sale_no": r["sale_no"], "status": r["status"], "completed_at": r["completed_at"],
                "seller": r["seller"], "other_seller": True}

    # ------------------------------------------------------------ part 3 item 6a: return + replacement in one go
    def return_quote(self, ctx: Context, sid: str, lines: dict[str, int], *, refund_method: str,
                     channel_id: str | None = None) -> dict:
        """What the one confirmation screen shows before saving (owner 04/12/2026, part 2 of simple returns):
        the items going back to stock and where the money goes, worked out by running the whole return and
        rolling it back, so nothing is written and the figures are the real ones."""
        if self.db.conn.in_transaction:
            raise RuntimeError("return_quote runs only at the top level")

        class _Undo(Exception):
            pass
        try:
            with self.db.transaction():
                r = self.return_items(ctx, sid, lines, refund_method=refund_method, reason="معاينة المرتجع",
                                      channel_id=channel_id, _preview=True)
                raise _Undo(r)
        except _Undo as u:
            done = u.args[0]
            return {"lines": lines, "refund": done["refund"], "payments": done["refund_payments"],
                    "change_back": done.get("change_back", 0)}

    def return_value(self, ctx: Context, sid: str, lines: dict[str, int], *, refund_method: str,
                     new_sid: str | None = None, channel_id: str | None = None, quote: bool = False
                     ) -> int | tuple[int, int] | dict:
        """What a return would pay back, after the discount and every return rule, WITHOUT writing anything:
        the return runs inside a transaction that is rolled back (part 3 item 6a, the three totals). With
        new_sid, also the replacement's total read in the same simulation, after the returned units are back in
        stock, as the real exchange prices it (Codex P1 on #397). Returns R, or (R, N) with new_sid."""
        if self.db.conn.in_transaction:
            raise RuntimeError("return_value runs only at the top level")

        from .refunds import exchange_due

        class _Undo(Exception):
            pass
        try:
            with self.db.transaction():
                r = self.return_items(ctx, sid, lines, refund_method=refund_method, reason="معاينة المرتجع",
                                      give_back_change=False, channel_id=channel_id, _preview=True,
                                      _exchange=new_sid is not None)
                new_total = self.get(ctx, new_sid)["total"] if new_sid else 0
                if quote:
                    raise _Undo({"returned": r["refund"], "new_total": new_total, "net": new_total - r["refund"],
                                 "refund_due": exchange_due(r["refund_payments"], new_total)})
                raise _Undo(r["refund"] if new_sid is None else (r["refund"], new_total))
        except _Undo as u:
            return u.args[0]

    def exchange(self, ctx: Context, sid: str, lines: dict[str, int], new_sid: str, *, refund_method: str,
                 pay_method: str = "cash", reason: str, channel_id: str | None = None, version: int | None = None,
                 request_id: str | None = None, safety_decisions: dict[int, str] | None = None,
                 confirm_below_cost: bool = False, expected_new_total: int | None = None,
                 cost_reason: str | None = None, refund_channel_id: str | None = None,
                 expected_refund_due: list | None = None, credit_only_reason: str | None = None) -> dict:
        """A sale return and its replacement sale as ONE operation (one transaction: both or neither).

        The returned value R follows every rule of `return_items` (window, who sold it, no-return sections, the
        cash cap of #142) and goes back by `refund_method`. The new sale N is then paid first from that same
        place up to R, so the two cancel out, and only the net is settled: N > R -> the customer pays N - R by
        `pay_method`; N < R -> he gets R - N back by `refund_method`. The returned goods go back to stock as a
        sale return (never a purchase). Returns {"returned": R, "new_total": N, "net": N - R, ...}."""
        from ..finance import money
        from .refunds import exchange_due, exchange_parts

        ctx.require("sales.return")
        ctx.require("sales.create")
        if pay_method not in ("cash", "card", "transfer", "credit") or refund_method not in (
                "cash", "credit", "card", "transfer", "original"):
            raise ValidationFailed(msg("sale.payment_method"))
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise ValidationFailed(msg("sale.exchange_reason_required"))
        reason = f"استبدال: {reason.strip()}"
        if sid == new_sid:
            raise ValidationFailed(msg("sale.exchange_new_invoice"))
        if request_id:
            done = self.db.one("SELECT status, complete_request_id FROM sales WHERE id=? AND org_id=?",
                               (new_sid, ctx.org_id))
            if done and done["status"] == "completed" and done["complete_request_id"] == request_id:
                a = self.db.one("SELECT after_json FROM audit_log WHERE org_id=? AND entity_type='sale' AND entity_id=?"
                                " AND action='sale.exchange'", (ctx.org_id, new_sid))
                return {**json.loads(a["after_json"]), "sale": self.get(ctx, new_sid), "replayed": True}
        with self.db.transaction():
            orig = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
            if not orig:
                raise NotFound(msg("sale.invoice_not_found"))
            if orig["status"] != "completed":
                raise Conflict(msg("sale.return_only_completed"))
            if orig["created_by"] != ctx.user_id:
                ctx.require("sales.return_others")
            new = self._draft(ctx, new_sid)
            if new["branch_id"] != orig["branch_id"]:
                raise ValidationFailed(msg("sale.exchange_same_branch"), code="exchange_branch")
            if new["kind"] == "delivery":
                raise ValidationFailed(msg("sale.exchange_pharmacy_only"), code="exchange_delivery")
            if orig["customer_id"] and new["customer_id"] and orig["customer_id"] != new["customer_id"]:
                raise ValidationFailed(msg("sale.exchange_same_customer"), code="customer_mismatch")
            if orig["customer_id"] and not new["customer_id"]:
                self.db.execute("UPDATE sales SET customer_id=? WHERE id=? AND org_id=?",
                                (orig["customer_id"], new_sid, ctx.org_id))
                audit.record(self.db, ctx, "sale.details", "sale", new_sid,
                             after={"customer_id": orig["customer_id"], "for": "exchange", "original_sale_id": sid})
            # A changed contract price is kept for the cashier to confirm; a failed settlement rolls the draft back.
            repriced = self._reprice_contract(ctx, new_sid)
            if not repriced:
                # an exchange never pays out the kept change: it stays his credit (Codex P1 on #424)
                ret = self.return_items(ctx, sid, lines, refund_method=refund_method, give_back_change=False,
                                        reason=reason, channel_id=refund_channel_id, _exchange=True, _exchange_sale_id=new_sid)
                r_value = ret["refund"]
                n_total = self.get(ctx, new_sid)["total"]
                if expected_new_total is not None and n_total != expected_new_total:   # not what the screen showed
                    raise Conflict(msg("sale.exchange_total_changed"), code="price_changed",
                                   details={"new_total": n_total})
                refund_due = exchange_due(ret["refund_payments"], n_total)
                if expected_refund_due is not None and refund_due != expected_refund_due:
                    raise Conflict(msg("sale.exchange_split_changed"), code="refund_changed",
                                   details={"refund_due": refund_due})
                cash_back = sum(p["amount"] for p in refund_due if p["method"] == "cash")
                from .attachments import transfer_state
                wallet_verified = (transfer_state(self.db, ctx.org_id, sid, orig["paid_transfer"])["verified"]
                                   if orig["paid_transfer"] else 0)
                offsets = []
                for part, take in exchange_parts(ret["refund_payments"], n_total):
                    method, channel = part["method"], part["channel_id"]
                    if take:
                        self.db.execute("UPDATE sale_returns SET exchange_offset=? WHERE org_id=? AND id=?",
                                        (take, ctx.org_id, part["id"]))
                    if method in money.METHODS:
                        remaining = take
                        verified_left = ret["_verified_wallet"].get(part["id"], 0)
                        for account, posted in ret["_electronic"].get(part["id"], []):
                            kept = min(remaining, posted)
                            money.post_tender_refund(self.db, ctx, sid, method, channel, account, posted,
                                                     return_id=part["id"], note=reason, offset=kept)
                            if kept:
                                verified = min(kept, verified_left)
                                offsets.append({"method": method, "channel_id": channel, "amount": kept,
                                                "source_account": account, "verified_exchange_offset": verified,
                                                **({"wallet_source_sale": sid, "wallet_source_verified": wallet_verified}
                                                   if method == "transfer" else {})})
                                verified_left -= verified
                                remaining -= kept
                    elif take:
                        offsets.append({"method": method, "channel_id": None, "amount": take})
                if cash_back:
                    money.drawer_check(self.db, ctx, cash_back, orig["branch_id"])
                extra = max(0, n_total - r_value)
                payments = [{"method": pay_method, "amount": extra, "channel_id": channel_id}] if extra else []
                sale = self.complete(ctx, new_sid, payments=payments, version=version, request_id=request_id,
                                     safety_decisions=safety_decisions, confirm_below_cost=confirm_below_cost,
                                     cost_reason=cost_reason, round_cash=False, _offsets=offsets,
                                     credit_only_reason=credit_only_reason)
                for part in ret["refund_payments"]:
                    if part["method"] == "cash":
                        # The replacement posted its cash offset in this transaction.
                        cash.record(self.db, ctx, -part["amount"], "refund", part["id"], reason,
                                    branch_id=orig["branch_id"], exchange_sale_id=new_sid)
                out = {"return_id": ret["return_id"], "original_sale_id": sid, "sale_id": new_sid,
                       "returned": r_value, "new_total": n_total, "net": n_total - r_value,
                       "refund_method": refund_method, "pay_method": pay_method, "refund_due": refund_due,
                       "cash_delta": (extra if pay_method == "cash" else 0) - cash_back,
                       "settled": {"pay": extra, "refund": max(0, r_value - n_total)}}
                audit.record(self.db, ctx, "sale.exchange", "sale", new_sid, after=out)
        if repriced:
            raise Conflict(msg("sale.contract_discount_changed_exchange"), code="price_changed",
                           details={"reason": "contract"})
        return {**out, "sale": sale}

    def return_receipt(self, ctx: Context, rid: str) -> dict:
        """One return with its items, for the printed return slip."""
        from dataclasses import replace

        from .refunds import payments

        root = self.db.one("SELECT coalesce(part_of,id) id FROM sale_returns WHERE id=? AND org_id=?",
                           (rid, ctx.org_id))
        if not root:
            raise NotFound(msg("sale.return_not_found"))
        rid = root["id"]
        r = dict(self.db.one("SELECT r.*, u.full_name by_name FROM sale_returns r LEFT JOIN users u ON u.id=r.created_by"
                             " WHERE r.id=? AND r.org_id=?", (rid, ctx.org_id)))
        # whoever recorded the return gives the customer its paper, whoever sold the invoice
        sale = self.get(replace(ctx, approver_permissions=ctx.approver_permissions | {"sales.return_others"})
                        if r["created_by"] == ctx.user_id else ctx, r["sale_id"])
        parts = payments(self.db, ctx.org_id, rid)
        r["total"] = sum(p["amount"] for p in parts)
        r["channel"] = parts[0]["channel"]
        a = self.db.one("SELECT after_json FROM audit_log WHERE org_id=? AND entity_type='sale' AND entity_id=?"
                        " AND action='sale.return' AND json_extract(after_json, '$.return_id')=?",
                        (ctx.org_id, r["sale_id"], rid))      # org_id first: the audit index, not a scan of the whole log
        event = json.loads(a["after_json"]) if a else {}
        qty = event.get("lines", {})
        lines = [{**l, "returned_now": int(qty[l["id"]])} for l in sale["lines"] if l["id"] in qty]
        replacement = event.get("exchange_sale_id")
        exchange = self.db.one("SELECT after_json FROM audit_log WHERE org_id=? AND entity_type='sale' AND entity_id=?"
                               " AND action='sale.exchange'", (ctx.org_id, replacement)) if replacement else None
        return {"return": r, "sale": sale, "lines": lines, "refund_payments": parts,
                "exchange": json.loads(exchange["after_json"]) if exchange else None}

    def void(self, ctx: Context, sid: str, reason: str) -> dict:
        ctx.require("sales.void")
        if len((reason or "").strip()) < 5:
            raise ValidationFailed(msg("sale.void_reason_required"))
        with self.db.transaction():
            s = self.db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sid, ctx.org_id))
            if not s:
                raise NotFound(msg("sale.invoice_not_found"))
            if s["status"] == "draft":
                self._audit_tab_loss(ctx, s, "sale.tab_discarded", self._tab_value(ctx, sid), reason)   # SEC8
                self.db.execute("UPDATE sales SET status='voided', voided_by=?, voided_at=?, void_reason=?"
                                " WHERE id=?", (ctx.user_id, _now(), reason, sid))
                return self.get(ctx, sid)
            if s["status"] != "completed":
                raise Conflict(msg("sale.already_void"))
            # owner 04/12 (hub #35): a delivery order the customer cancelled before it was delivered («out»: the goods
            # are back in the pharmacy, no money came in) is cancelled on any day; every other sale same day only
            courier_out = s["kind"] == "delivery" and (self.db.one(
                "SELECT status FROM sale_deliveries WHERE sale_id=? AND org_id=?", (sid, ctx.org_id)) or {"status": None})["status"] == "out"
            lo, hi = local_day_bounds(local_today())
            if not courier_out and not lo <= s["completed_at"] < hi:
                raise Forbidden(msg("sale.void_same_day"), code="void_too_late")
            # any return, not only one that refunded money: a line sold for nothing (100% discount) returns
            # with a refund of 0, and voiding after it would put the same units on the shelf a second time
            if s["returned_total"] or self.db.one("SELECT 1 FROM sale_returns WHERE sale_id=? AND org_id=?",
                                                  (sid, ctx.org_id)):
                raise Conflict(msg("sale.void_has_returns"))
            for a in self.db.all("SELECT a.*, l.item_id FROM sale_allocations a JOIN sale_lines l"
                                 " ON l.id=a.sale_line_id JOIN items i ON i.id=l.item_id WHERE l.sale_id=? AND i.is_service=0",
                                 (sid,)):
                # a void puts the units back exactly as a return does, at the cost they left with
                inventory.post_movement(self.db, ctx, item_id=a["item_id"], qty_delta=a["qty_base"],
                                        batch_id=a["batch_id"], movement_type="sale_return",
                                        unit_cost=(Decimal(a["unit_cost"])
                                                   if a["unit_cost"] is not None else None),
                                        ref_type="sale_void", ref_id=sid, branch_id=s["branch_id"], note=reason)
            # the courier branch only for a delivery sale: a store sale may still carry a delivery draft row
            # (made delivery, then back to store), and its cash IS in the drawer and must leave it on void
            dl = self.db.one("SELECT status FROM sale_deliveries WHERE sale_id=? AND org_id=?",
                             (sid, ctx.org_id)) if s["kind"] == "delivery" else None
            if dl and dl["status"] != "settled":     # the courier still holds the cash: nothing leaves the drawer
                self.db.execute("UPDATE sale_deliveries SET status='cancelled' WHERE sale_id=? AND org_id=?",
                                (sid, ctx.org_id))
            else:
                with _void_drawer_message(ctx, 0):
                    cash.record(self.db, ctx, -s["paid_cash"], "void", sid, reason, branch_id=s["branch_id"])
            from ..finance import money
            money.reverse_sale(self.db, ctx, sid, ref_type="sale_void", note=f"إلغاء فاتورة {s['sale_no']}")
            if s["on_credit"]:
                self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id,"
                                " created_by) VALUES (?,?,?,?, 'void', ?, ?)",
                                (new_id(), ctx.org_id, s["customer_id"], -s["on_credit"], sid, ctx.user_id))
            with _void_drawer_message(ctx, s["paid_cash"] if not dl or dl["status"] == "settled" else 0):
                change_back = self._give_back_kept_change(ctx, s, f"إلغاء فاتورة {s['sale_no']}: الباقي اللي اتساب رصيد رجع نقدي")
            acting_shift = self._acting_shift(ctx, s)
            self.db.execute("UPDATE sales SET status='voided', voided_by=?, voided_at=?, void_reason=?,"
                            " void_shift_id=?, void_register_recorded=?, version=version+1 WHERE id=?",
                            (ctx.user_id, _now(), reason, acting_shift, int(acting_shift is not None), sid))
            after = {"reason": reason}
            if courier_out:          # review A S1: a courier cancel is findable later, with what must go back by hand
                from .attachments import transfer_state
                after.update(courier_cancel=True, delivery_status="out", sale_day=_local_date(s["completed_at"]).isoformat(),
                             give_back_card=s["paid_card"] or 0,
                             give_back_transfer=transfer_state(self.db, ctx.org_id, sid, s["paid_transfer"])["received"]
                             if s["paid_transfer"] else 0)
            audit.record(self.db, ctx, "sale.void", "sale", sid, after=after)
            notify.emit(self.db, ctx, "void", "error", f"إلغاء فاتورة {s['sale_no']} — {egp(s['total'])} ج",
                        f"السبب: {reason.strip()}" + registers.alert_suffix(self.db, ctx, s["branch_id"]), "sale", sid)
        # Codex P1: the kept change paid back with the void, shown to the cashier on its own
        return {**self.get(ctx, sid), "change_back": change_back}

    def _acting_shift(self, ctx: Context, sale) -> str | None:
        """Attribute a void or non-cash refund to the acting shift, then the sale's still-open shift."""
        current = cash.open_shift_id(self.db, ctx, sale["branch_id"])
        if current:
            return current
        scope = (ctx.org_id, sale["branch_id"])
        if sale["shift_id"]:
            original = self.db.one("SELECT id FROM cash_shifts WHERE org_id=? AND branch_id=? AND id=? AND status='open'",
                                   (*scope, sale["shift_id"]))
            if original:
                return original["id"]
        # The existing time-window attribution covers MAIN. If only a secondary shift is open,
        # record its ID explicitly so the event appears there without attributing it twice.
        active = self.db.all("SELECT id, register_id FROM cash_shifts WHERE org_id=? AND branch_id=? AND status='open'"
                             " ORDER BY register_id LIMIT 2", scope)
        if len(active) == 1 and active[0]["register_id"] != 1:
            return active[0]["id"]
        return None

    def kept_change(self, ctx: Context, sid: str) -> int:
        """The change of this sale left as the customer's credit and not yet given back (0 if none)."""
        # from the sale's own audit rows (append-only): what completion kept, less what was given back
        r = self.db.one("SELECT coalesce(sum(CASE action WHEN 'sale.complete' THEN json_extract(after_json,'$.change_to_credit')"
                        " ELSE -json_extract(after_json,'$.amount') END),0) k FROM audit_log WHERE org_id=?"
                        " AND entity_type='sale' AND entity_id=? AND action IN ('sale.complete','sale.kept_change_back')",
                        (ctx.org_id, sid))
        return int(r["k"] or 0)

    def _give_back_kept_change(self, ctx: Context, s, note: str, kind: str = "void") -> int:
        """Inside the caller's transaction: the kept change of sale `s` leaves the drawer in cash and his credit
        goes with it (owner 22/11: a void, or the return that empties the invoice, reverses it)."""
        kept = self.kept_change(ctx, s["id"]) if s["customer_id"] else 0
        # review P1: only the credit he still holds goes back; what he already spent at a later sale stays spent
        # (else he would have it twice: the goods and the cash)
        kept = min(kept, max(0, -self.balance(ctx, s["customer_id"]))) if kept > 0 else 0
        if kept <= 0:
            return 0
        cash.record(self.db, ctx, -kept, "void" if kind == "void" else "refund", s["id"], note, branch_id=s["branch_id"])
        self.db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id, note, created_by)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (new_id(), ctx.org_id, s["customer_id"], kept, kind, s["id"], note, ctx.user_id))
        audit.record(self.db, ctx, "sale.kept_change_back", "sale", s["id"], after={"amount": kept, "note": note})
        return kept

    # ------------------------------------------------------------ reports
    def list_sales(self, ctx: Context, *, day: str | None = None, sale_no: int | None = None,
                   limit: int = 200, date_from: str | None = None, date_to: str | None = None,
                   with_colleagues: bool = False) -> list[dict]:
        """Completed/voided invoices of one local day (default today), newest first;
        or one invoice by its number. `with_colleagues` (the «فواتير البيع» screen only): a number another person
        sold comes back as a colleague line (UI P1-1); every other caller keeps the old row shape."""
        ctx.require("sales.read")
        q = ("SELECT s.id, s.sale_no, s.status, s.total, s.paid_cash, s.paid_card, s.paid_transfer, s.on_credit,"
             " s.returned_total, s.completed_at, s.voided_at, c.name customer,"
             " (SELECT count(*) FROM sale_lines l WHERE l.sale_id=s.id) lines"
             " FROM sales s LEFT JOIN customers c ON c.id=s.customer_id"
             " WHERE s.org_id=? AND s.branch_id=? AND s.status IN ('completed','voided')")   # = not draft; IN uses the index
        params: list = [ctx.org_id, ctx.branch_id]
        mine_only = not ctx.can("sales.totals")
        if mine_only and not (sale_no is not None and ctx.allowed("sales.return_others")):
            q += " AND s.created_by=?"
            params.append(ctx.user_id)
        if sale_no is not None:
            q += " AND s.sale_no=?"
            params.append(sale_no)
        elif date_from and date_to:
            if mine_only:
                raise Forbidden(msg("sale.totals_managers_only"), code="forbidden",
                                details={"permission": "sales.totals"})
            try:
                d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
            except ValueError:
                raise ValidationFailed(msg("sale.date_invalid"))
            if d2 < d1:
                raise ValidationFailed(msg("money.period_invalid"))
            q += " AND s.completed_at>=? AND s.completed_at<?"
            params += [local_day_bounds(d1)[0], local_day_bounds(d2)[1]]
            limit = 5000
        else:
            d = date.fromisoformat(day) if day else local_today()
            if mine_only and d != local_today():
                raise Forbidden(msg("sale.totals_managers_only"), code="forbidden",
                                details={"permission": "sales.totals"})
            lo, hi = local_day_bounds(d)
            q += " AND s.completed_at>=? AND s.completed_at<?"
            params += [lo, hi]
            # the same ceiling the date range has: a day is listed whole. At 200 a busy till's list (and the total
            # the screen adds up from it, and the printed copy) stopped at the 200th invoice and said nothing
            # (review part أ, 21/12/2026: 205 invoices read as 200)
            limit = 5000
        q += " ORDER BY s.completed_at DESC LIMIT ?"
        params.append(min(limit, 5000))
        rows = [dict(r) for r in self.db.all(q, tuple(params))]
        if with_colleagues and sale_no is not None and mine_only and not ctx.allowed("sales.return_others"):
            # UI P1-1: the number someone else sold is told, not hidden (number, time and seller only)
            for r in self.db.all("SELECT id FROM sales WHERE org_id=? AND branch_id=? AND status IN ('completed','voided')"
                                 " AND sale_no=? AND created_by<>? ORDER BY completed_at DESC LIMIT 20",
                                 (ctx.org_id, ctx.branch_id, sale_no, ctx.user_id)):
                stub = self._colleague_stub(ctx, r["id"])
                if stub:
                    rows.append(stub)
        return rows

    def day_summary(self, ctx: Context, day: str | None = None) -> dict:
        ctx.require("sales.read")
        if not ctx.can("sales.totals"):
            raise Forbidden(msg("sale.totals_managers_only"), code="forbidden",
                            details={"permission": "sales.totals"})
        d = date.fromisoformat(day) if day else local_today()
        lo, hi = local_day_bounds(d)
        p = (ctx.org_id, ctx.branch_id, lo, hi)
        with self.db.read_snapshot():
            return self._day_summary(ctx, d, p)

    def _day_summary(self, ctx: Context, day: date, p: tuple) -> dict:
        r = self.db.one("SELECT count(*) n, coalesce(sum(total),0) total, coalesce(sum(paid_cash),0) cash,"
                        " coalesce(sum(paid_card),0) card, coalesce(sum(paid_transfer),0) transfer,"
                        " coalesce(sum(on_credit),0) credit, coalesce(sum(rounding),0) rounding"
                        " FROM sales WHERE org_id=? AND branch_id=?"
                        " AND status='completed' AND completed_at>=? AND completed_at<?", p)
        refunds = day_refunds(self.db, *p)
        out, late = dict(r), cancelled_later(self.db, *p)
        for x in late:
            for k, of in (("n", "one"), ("total", "total"), ("cash", "paid_cash"), ("card", "paid_card"), ("transfer", "paid_transfer"), ("credit", "on_credit"), ("rounding", "rounding")):
                out[k] += x["sign"] * x[of]
        out["day"], out["cancelled_later"] = day.isoformat(), of_an_earlier_day(late, p[2])
        out["refund_total"] = refunds["total"]
        out["returns"] = refunds["total"] - refunds["rounding"]
        out["rounding"] -= refunds["rounding"]
        if ctx.can("costs.read"):
            refunded_cost, unknown = day_return_cost(self.db, *p)
            cost = sum((x["sign"] * x["cost"] for x in late), -refunded_cost)
            unknown += sum(x["unknown"] for x in late if x["sign"] > 0)
            for a in self.db.all(
                    "SELECT a.unit_cost, sum(a.qty_base) q, count(*) n FROM sale_allocations a"
                    " JOIN sale_lines l ON l.id=a.sale_line_id JOIN sales s ON s.id=l.sale_id AND s.org_id=l.org_id"
                    " WHERE s.org_id=? AND s.branch_id=? AND s.status='completed'"
                    " AND s.completed_at>=? AND s.completed_at<? GROUP BY a.unit_cost", p):
                if inventory.no_cost(a["unit_cost"]):
                    unknown += a["n"]
                else:
                    cost += Decimal(a["unit_cost"]) * a["q"]
            cost = cost.quantize(Decimal("0.01"), ROUND_HALF_UP)        # rounded once: cost + profit = net
            out["cost_egp"] = str(cost)
            out["gross_profit_egp"] = str(Decimal(out["total"] - out["returns"]) / 100 - cost)
            out["unknown_cost_lines"] = unknown
        return out
