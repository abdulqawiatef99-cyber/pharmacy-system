"""Cash drawer shifts.

Every cash amount that enters or leaves the drawer is a row in cash_movements
(append-only) inside the same transaction as the sale / refund / payment that
caused it. Closing a shift compares the counted cash with
opening + sum(movements); the difference is recorded, never hidden.
Card and credit amounts never touch the drawer.
"""
from __future__ import annotations

from ..core import audit, notify
import json

from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.numbers import whole_number
from ..core.permissions import Context
from ..db import Database, new_id
from . import registers


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def _register_shift(db: Database, ctx: Context, register_id: int) -> str | None:
    row = db.one("SELECT id FROM cash_shifts WHERE org_id=? AND branch_id=? AND register_id=? AND status='open'",
                 (ctx.org_id, ctx.branch_id, register_id))
    return row["id"] if row else None


def open_shift_id(db: Database, ctx: Context, branch_id: str | None = None) -> str | None:
    register = registers.current(db, ctx, branch_id)
    return _register_shift(db, ctx, register["id"]) if register else None


def shift_cash_lines(db: Database, s) -> tuple[dict, dict]:
    """The shift's cash by kind and the display split of its `sale` cash, from ONE statement, so both come from the
    same snapshot: a courier's hand-in recorded between two reads (the screen is read while sales keep writing)
    cannot land in one figure and not the other (review blocker on P1-2).

    Review of 15/12/2026 (P1-2): `sale` cash is what the store sold over the counter plus what couriers handed in
    for delivery invoices; of the latter, the part from invoices that are not of this shift (its own shift is another
    one, or it was completed before this shift opened: the same test as P1-1 and the hunt screen). Read from the
    `cash_movements` rows `_expected` sums, so store_cash_sales + delivery_in == by_kind['sale'] by construction and
    the expected cash is not touched."""
    rows = db.all(
        "SELECT m.kind, CASE WHEN m.kind='sale' AND x.kind='delivery' THEN m.ref_id END dref,"
        " x.shift_id sold_shift, x.completed_at, sum(m.amount) amount FROM cash_movements m"
        " LEFT JOIN sales x ON x.id=m.ref_id AND x.org_id=m.org_id AND m.kind='sale'"
        " WHERE m.shift_id=? AND m.org_id=?"
        " GROUP BY m.kind, dref, CASE WHEN m.kind='sale' AND x.kind='delivery' THEN x.shift_id END,"
        " CASE WHEN m.kind='sale' AND x.kind='delivery' THEN x.completed_at END",
        (s["id"], s["org_id"]))
    by_kind: dict = {}
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + r["amount"]
    held = [r for r in rows if r["dref"] and r["amount"]]
    old = [r for r in held if r["sold_shift"] != s["id"] or (r["completed_at"] or "") < (s["opened_at"] or "")]
    delivery_in = sum(r["amount"] for r in rows if r["dref"])
    return by_kind, {"store_cash_sales": by_kind.get("sale", 0) - delivery_in, "delivery_in": delivery_in,
                     "delivery_in_count": len(held), "delivery_in_old": sum(r["amount"] for r in old),
                     "delivery_in_old_count": len(old)}


def courier_cash(db: Database, org_id: str, branch_id: str) -> tuple[int, int]:
    """The delivery invoices whose cash is still with the courier: how many, and how much (piasters).

    The one place this is counted. The shift screen shows it and the close refuses on it, so the number the
    cashier reads is the number that blocks him (owner 10/12: no close before the courier's invoices are checked
    and taken). Cash only: a card / wallet delivery (cash_due 0) carries nothing for the drawer, and its own
    button closes it. By branch, like the figure on the screen: an invoice of another branch is not this till's.
    """
    row = db.one("SELECT count(*) n, coalesce(sum(d.cash_due),0) t FROM sale_deliveries d JOIN sales s"
                 " ON s.id=d.sale_id AND s.org_id=d.org_id"
                 " WHERE d.org_id=? AND s.branch_id=? AND d.status IN ('out','delivered') AND d.cash_due>0",
                 (org_id, branch_id))
    return row["n"], row["t"]


def deliveries_not_checked(db: Database, org_id: str, branch_id: str) -> int:
    """Delivery invoices that went out and nobody recorded «تم التسليم» on yet, cash or not.

    The open guard's count. An order still on the road has not been checked, and it is cleared with no shift at
    all («تم التسليم» or «العميل لغى الأوردر»), so the shift opens as soon as it is. A delivered invoice whose
    cash has not come in is NOT counted here on purpose: taking that money needs an open shift, so blocking the
    open on it would leave the drawer shut for good.
    """
    return db.one("SELECT count(*) n FROM sale_deliveries d JOIN sales s ON s.id=d.sale_id AND s.org_id=d.org_id"
                  " WHERE d.org_id=? AND s.branch_id=? AND d.status='out'", (org_id, branch_id))["n"]


def require_open_shift(db: Database, ctx: Context, branch_id: str | None = None) -> str:
    register = registers.require_current(db, ctx, branch_id)
    sid = _register_shift(db, ctx, register["id"])
    if not sid:
        raise Conflict(msg("cash.no_open_shift"), code="no_open_shift")
    return sid


def _shift_row(db: Database, ctx: Context, sid: str):
    return db.one("SELECT s.*, r.name register_name FROM cash_shifts s JOIN registers r"
                  " ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
                  " WHERE s.id=? AND s.org_id=?", (sid, ctx.org_id))


def _report_access(db: Database, ctx: Context, s) -> None:
    if registers.can_manage(ctx) or (s["status"] == "closed" and s["closed_by"] == ctx.user_id):
        return
    register = registers.current(db, ctx, s["branch_id"])
    if not register or register["id"] != s["register_id"]:
        raise Forbidden(msg("cash.other_register_shift"), code="other_register_shift")


def slip_figures(db: Database, ctx: Context, shift_id: str) -> dict:
    """«إيصال تسليم الخزينة» — what the cashier who hands the drawer over keeps (owner 14/12/2026).

    One reader rule for both papers that show it: the /shift-slip page and the same slip printed on the receipt
    printer (printing/documents.slip_rows). What it may say is fixed here once — what he counted, the float he
    left and what he is handing in. No expected cash, no difference, no breakdown, so a cashier who may not see
    the drawer's figures cannot read them on the short paper either."""
    ctx.require("cash.close")
    ctx.require("sales.read")        # as CashDrawer.report: a revoked read is not bypassed by the shorter paper
    s = db.one("SELECT s.*, u.full_name closed_by_name, o.full_name opened_by_name, r.name register_name"
               " FROM cash_shifts s LEFT JOIN users u ON u.id=s.closed_by"
               " LEFT JOIN users o ON o.id=s.opened_by"
               " LEFT JOIN registers r ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
               " WHERE s.id=? AND s.org_id=?", (shift_id, ctx.org_id))
    if not s:
        raise NotFound(msg("cash.shift_not_found"))
    # the same door as the full report: a manager, the one who closed this shift, or this shift's own register
    # (review of 15/12/2026: the slip must not open another branch's or another till's shift by id)
    _report_access(db, ctx, s)
    # the slip is the closer's paper: a colleague at the same till who may not see the drawer's figures does not
    # read another person's count (ChatGPT review of #818) — the same rule as the full report
    if not (ctx.can("cash.see_expected") or (s["status"] == "closed" and s["closed_by"] == ctx.user_id)):
        raise Forbidden(msg("cash.shift_report_owner"), code="forbidden")
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
    return {**dict(s), "org": org}


def _pounds(piasters: int) -> str:
    """Integer piasters as pounds for a sentence, with no float on the way: 500001 -> 5,000.01"""
    return f"{piasters // 100:,}.{piasters % 100:02d}"


def _deliveries_held_msg(ctx: Context, count: int, amount: int) -> str:
    """The close refusal in the words of whoever reads it: a cashier who may not see the drawer's figures is told
    how many invoices and never how much, the rule redact_summary already follows on the same screen."""
    if ctx.can("cash.see_expected"):
        return msg("cash.deliveries_unsettled", count=count, amount=_pounds(amount))
    return msg("cash.deliveries_unsettled_blind", count=count)


def _delivery_override(ctx: Context) -> str | None:
    """Who authorized a close over the courier's cash (owner 10/12): the owner or a manager who typed his PIN on
    this request, the program's own shape for a rare real exception (docs/OWNER_RULES.md §7: a PIN from the owner
    or the manager, a written reason, and the row in the audit log). Never the note on its own: the note is also
    the float's and the counting difference's reason, so a note written for one of those must not open this guard
    by accident. None for everyone else, so a cashier cannot pass with a reason alone."""
    if ctx.approver_id and "cash.close" in ctx.approver_permissions:
        return ctx.approver_id
    return None


def record(db: Database, ctx: Context, amount: int, kind: str, ref_id: str | None = None,
           note: str | None = None, branch_id: str | None = None, *,
           exchange_sale_id: str | None = None) -> str | None:
    """Call inside the business transaction. amount 0 is a no-op. The money goes to the caller's own open drawer, also a
    courier's for a sale of an older shift: a closed shift is never touched."""
    if amount == 0:
        return None
    shift = require_open_shift(db, ctx, branch_id)
    offset = 0
    if amount < 0 and exchange_sale_id is not None:
        offset = db.one("SELECT coalesce(sum(amount),0) FROM cash_movements"
                        " WHERE org_id=? AND shift_id=? AND kind='sale' AND ref_id=?",
                        (ctx.org_id, shift, exchange_sale_id))[0]
    if amount + offset < 0:
        from ..finance import money
        money.drawer_check(db, ctx, -amount, branch_id)
    db.execute("INSERT INTO cash_movements (id, org_id, shift_id, amount, kind, ref_id, note, created_by)"
               " VALUES (?,?,?,?,?,?,?,?)", (new_id(), ctx.org_id, shift, amount, kind, ref_id, note, ctx.user_id))
    return shift


def sale_counted_on_shift(closed_at: str) -> str:
    """SQL predicate (sale alias x). A void on another drawer leaves this drawer's sale intact."""
    return ("(x.status='completed' OR (x.status='voided' AND x.sale_no IS NOT NULL"
            f" AND (x.voided_at>={closed_at} OR (x.void_register_recorded=1 AND x.void_shift_id IS NOT x.shift_id))))")


def _sales_of(s) -> tuple[str, tuple]:
    """A closed shift keeps its sales even if they were voided later."""
    close = "?" if s["status"] == "closed" else "NULL"
    args = (s["id"], s["closed_at"]) if close == "?" else (s["id"],)
    return f"x.shift_id=? AND {sale_counted_on_shift(close)}", args


def _channels_of(db: Database, where: str, args: tuple, refunds: list[dict]) -> list[dict]:
    channels = [dict(r) for r in db.all(
        "SELECT p.method, p.channel_id, coalesce(c.name,'') channel, sum(p.amount) amount FROM sale_payments p"
        " JOIN sales x ON x.id=p.sale_id LEFT JOIN payment_channels c ON c.id=p.channel_id AND c.org_id=p.org_id"
        f" WHERE {where} AND p.org_id=x.org_id AND p.method IN ('card','transfer') GROUP BY 1,2,3", args)]
    by_id = {(r["method"], r.pop("channel_id")): r for r in channels}
    for r in refunds:
        method = r["method"]
        if method not in ("card", "transfer") or (method == "card" and r["channel_id"] is None):
            continue
        key = (method, r["channel_id"])
        if key not in by_id:
            by_id[key] = {"method": method, "channel": r["channel"], "amount": 0}
            channels.append(by_id[key])
        row = by_id[key]
        row["refunded"] = row.get("refunded", 0) + r["amount"]
    return channels


def _voided_elsewhere(db: Database, s) -> int:
    """U2-14 (Codex P2 on #415): the cash rounding of sales of an earlier shift voided in this one. Their cash left
    this drawer here, so their rounding leaves this shift's figure too; the earlier shift keeps its report."""
    # once per sale (Codex P2 on #424): a void can move cash twice (its own cash and a kept change given back)
    # from the shift's few void movements to their sales by id (CROSS JOIN keeps that order; no sales scan)
    return db.one("SELECT coalesce(sum(x.rounding),0) r FROM (SELECT DISTINCT m.ref_id sid FROM cash_movements m"
                  " WHERE m.shift_id=? AND m.org_id=? AND m.kind='void') v CROSS JOIN sales x ON x.id=v.sid"
                  " WHERE x.org_id=? AND (x.shift_id IS NULL OR x.shift_id<>?)",
                  (s["id"], s["org_id"], s["org_id"], s["id"]))["r"]


def _return_rows(db: Database, s) -> list[dict]:
    """Cash follows drawer movements. Only pre-attribution returns use the main shift's time window."""
    return [dict(r) for r in db.all(
        " WITH in_shift AS ("
        " SELECT r.* FROM cash_movements m JOIN sale_returns r ON r.id=m.ref_id AND r.org_id=m.org_id"
        " WHERE m.shift_id=? AND m.org_id=? AND m.kind='refund'"
        " UNION ALL"
        " SELECT r.* FROM sale_returns r WHERE r.org_id=? AND r.acting_shift_id=?"
        " AND (r.refund_method<>'cash' OR r.total=0)"
        " UNION ALL"
        " SELECT r.* FROM sale_returns r JOIN sales x ON x.id=r.sale_id AND x.org_id=r.org_id"
        " WHERE ?=1 AND r.org_id=? AND r.register_recorded=0 AND x.branch_id=?"
        " AND r.created_at>=? AND r.created_at<=? AND (r.refund_method<>'cash' OR r.total=0))"
        " SELECT r.id, coalesce(r.part_of,r.id) return_id, r.sale_id, x.sale_no, r.created_at,"
        " r.refund_method method, r.total amount, r.rounding, r.channel_id, coalesce(c.name,'') channel,"
        " r.reason, u.full_name by, sold.full_name sold_by FROM in_shift r"
        " JOIN sales x ON x.id=r.sale_id AND x.org_id=r.org_id"
        " LEFT JOIN users u ON u.id=r.created_by LEFT JOIN users sold ON sold.id=x.created_by"
        " LEFT JOIN payment_channels c ON c.id=r.channel_id AND c.org_id=r.org_id"
        " ORDER BY r.created_at,r.id", (s["id"], s["org_id"], s["org_id"], s["id"], s["register_id"],
                                       s["org_id"], s["branch_id"], s["opened_at"], s["closed_at"] or "9999-12-31"))]


def _other_refund_rows(db: Database, s) -> list[dict]:
    """Cash refunds of this drawer with no sale_returns row (review a-money 5): an old E-Stock invoice's return
    (ref: its return id) and the kept change the return that emptied an invoice gave back (ref: the sale; it
    belongs to that return, so it is not one more return). Shown as their own lines; amounts as in the drawer."""
    rows = db.all(
        "SELECT m.id, m.ref_id, -m.amount amount, m.note, m.created_at, u.full_name by, x.id sale_id, x.sale_no,"
        " sold.full_name sold_by, (SELECT coalesce(r.part_of,r.id) FROM sale_returns r WHERE r.org_id=m.org_id"
        " AND r.sale_id=x.id ORDER BY r.rowid DESC LIMIT 1) back_of FROM cash_movements m"
        " LEFT JOIN sales x ON x.id=m.ref_id AND x.org_id=m.org_id"
        " LEFT JOIN users u ON u.id=m.created_by LEFT JOIN users sold ON sold.id=x.created_by"
        " WHERE m.shift_id=? AND m.org_id=? AND m.kind='refund'"
        " AND NOT EXISTS (SELECT 1 FROM sale_returns r WHERE r.id=m.ref_id AND r.org_id=m.org_id)"
        " ORDER BY m.created_at, m.id", (s["id"], s["org_id"]))
    return [{"id": r["id"], "return_id": r["back_of"] or r["ref_id"] or r["id"], "sale_id": r["sale_id"],
             "sale_no": r["sale_no"], "created_at": r["created_at"], "method": "cash", "amount": r["amount"],
             "rounding": 0, "channel_id": None, "channel": "", "reason": r["note"], "by": r["by"],
             "sold_by": r["sold_by"], "kind": "kept_change_back" if r["sale_id"] else "estock_return",
             "note": r["note"]} for r in rows]


def _refund_rows(db: Database, s) -> list[dict]:
    rows = _return_rows(db, s) + _other_refund_rows(db, s)
    return sorted(rows, key=lambda r: (r["created_at"], r["id"]))


def _returns_of(rows: list[dict]) -> dict:
    by = {m: {"count": 0, "total": 0, "rounding": 0} for m in ("cash", "card", "credit", "transfer")}
    seen = set()
    for row in rows:
        method = row["method"]
        group = (row["return_id"], method)
        by[method]["count"] += group not in seen
        by[method]["total"] += row["amount"]
        by[method]["rounding"] += row["rounding"]
        seen.add(group)
    return by


def shift_void_filters(s) -> list[tuple[str, tuple]]:
    """The shift that acted on each void, with existing attribution for pre-register records."""
    filters = [("x.org_id=? AND x.void_shift_id=?", (s["org_id"], s["id"]))]
    if s["register_id"] == 1:
        from .service import _local_date, local_day_bounds

        close = s["closed_at"] or "9999-12-31"
        day0 = local_day_bounds(_local_date(s["opened_at"]))[0]
        filters.extend([
            ("+x.org_id=? AND x.shift_id=? AND x.void_register_recorded=0 AND x.voided_at<?",
             (s["org_id"], s["id"], close)),
            ("x.org_id=? AND x.branch_id=? AND x.completed_at>=? AND x.completed_at<?"
             " AND (x.shift_id IS NULL OR x.shift_id<>?) AND x.void_register_recorded=0"
             " AND x.voided_at>=? AND x.voided_at<?",
             (s["org_id"], s["branch_id"], day0, close, s["id"], s["opened_at"], close)),
        ])
    return [(f"{where} AND x.status='voided' AND x.sale_no IS NOT NULL", args) for where, args in filters]


def handover_pin_on(db: Database, org_id: str) -> bool:
    """Owner setting: the person who receives the shift's cash confirms with his PIN (default on)."""
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='shift_handover_pin'", (org_id,))
    return not r or r["value"] not in ("0", "false", "off")


# Egyptian notes and coins, in piasters
DENOMINATIONS = [20000, 10000, 5000, 2000, 1000, 500, 100, 50, 25]
# The most one drawer entry can be: 1,000,000 EGP, the ceiling a public price (catalog.service.PRICE_MAX) and the
# cash a customer hands over already have. No drawer holds more, so a bigger number is a typing accident (a
# barcode read into the amount box opened a shift with 6,221,234,567,890.00 EGP) and is refused.
DRAWER_MAX = 100_000_000
# Owner 27/11: a difference under a quarter of a pound at the close is passed over (#299). No coin makes such an amount: a strip or a
# return leaves odd piasters in what the drawer should hold. So no reason is asked, nobody is alerted and no list calls it a
# shortage; it is still recorded to the piaster, written on the shift's paper, and added up in the closings of the month.
SMALL_DIFFERENCE = 25


def small_difference(diff: int | None) -> bool:
    return 0 < abs(diff or 0) < SMALL_DIFFERENCE


def difference_word(diff: int | None) -> str:
    """What the count came to, in the words of the shift's paper, its page and the owner's summary."""
    if small_difference(diff):
        return "مطابق، قروش ناقصة" if diff < 0 else "مطابق، قروش زيادة"
    return "مطابق" if not diff else "عجز" if diff < 0 else "زيادة"


def _too_large() -> ValidationFailed:
    return ValidationFailed(msg("cash.amount_too_large").format(limit=f"{DRAWER_MAX // 100:,}"),
                            code="amount_too_large", details={"limit": DRAWER_MAX})


def count_total(detail: dict) -> tuple[int, dict]:
    """{"20000": 3, "100": 7, ...} -> (total piasters, cleaned detail)."""
    if not isinstance(detail, dict):
        raise ValidationFailed(msg("cash.denoms_invalid"))
    clean = {}
    for k, v in detail.items():
        try:
            d, n = int(k), whole_number(v or 0)      # 2.5 notes is refused, never counted as 2
        except (TypeError, ValueError):
            raise ValidationFailed(msg("cash.denoms_invalid"))
        if d not in DENOMINATIONS or n < 0 or n > 100000:
            raise ValidationFailed(msg("cash.denoms_invalid"))
        if n:
            clean[str(d)] = n
    return sum(int(k) * n for k, n in clean.items()), clean


def redact_summary(ctx: Context, summary: dict) -> dict:
    """Apply current blind-count visibility to a fresh or cached summary."""
    if ctx.can("cash.see_expected"):
        return summary
    out = dict(summary)
    for key in ("expected_cash", "cash_by_kind", "difference", "card_total", "credit_total", "transfer_total",
                "by_channel", "card_refunds", "credit_refunds", "transfer_refunds", "rounding_total", "refund_payments",
                # the cash in the courier's hand is drawer money too (review of the shift line, 10/12): a blind
                # shift keeps the count of invoices, never the amount
                "with_courier", "store_cash_sales", "delivery_in", "delivery_in_old"):
        out.pop(key, None)
    out["blind"] = True
    return out


class CashDrawer:
    def __init__(self, db: Database):
        self.db = db

    def opening_warning(self, ctx: Context, opening_cash: int) -> dict | None:
        """review a-money 1 (soft): the float the last closed shift of this drawer left, when the typed opening
        balance differs from it. Nothing is refused: the shift still opens, the gap is audited, the owner is
        notified and the screen warns. None when there is no closed shift before or the two figures agree."""
        ctx.require("sales.create")            # the same right open() asks for: the last float is cash information
        register = registers.require_current(self.db, ctx)
        last = self.db.one("SELECT float_left, counted_cash FROM cash_shifts WHERE org_id=? AND branch_id=?"
                           " AND register_id=? AND status='closed' ORDER BY closed_at DESC LIMIT 1",
                           (ctx.org_id, ctx.branch_id, register["id"]))
        if last is None:
            return None
        left = last["float_left"] if last["float_left"] is not None else (last["counted_cash"] or 0)
        if opening_cash == left:
            return None
        return {"float_left": left, "opening_cash": opening_cash, "difference": opening_cash - left}

    def open(self, ctx: Context, opening_cash: int, note: str | None = None) -> str:
        ctx.require("sales.create")
        if isinstance(opening_cash, bool) or not isinstance(opening_cash, int) or opening_cash < 0:
            raise ValidationFailed(msg("cash.opening_invalid"))      # true is not 1 piaster
        if opening_cash > DRAWER_MAX:
            raise _too_large()
        with self.db.transaction():
            register = registers.require_current(self.db, ctx)
            if _register_shift(self.db, ctx, register["id"]):
                raise Conflict(msg("cash.shift_already_open"), code="shift_already_open")
            # Owner 10/12: no shift opens before every delivery that went out has been checked («تم التسليم») or
            # cancelled, cash or not. An invoice that is delivered and still waiting for its cash is not here on
            # purpose: taking that money needs an open shift, and blocking the open on it would lock the drawer.
            #
            # The same escape the close has, because a guard with no way out shuts the shop: one delivery the
            # courier never marked (a card one, or yesterday evening's) refuses every open, and the only way left
            # is to record a hand-over that never happened. The owner or a manager passes it with his PIN on this
            # request and a written reason; the row is audited and the owner is told.
            unchecked = deliveries_not_checked(self.db, ctx.org_id, ctx.branch_id)
            override = None
            if unchecked:
                override = _delivery_override(ctx)
                if override is None:
                    raise Conflict(msg("cash.deliveries_unchecked_open", count=unchecked),
                                   code="deliveries_unchecked_open",
                                   details={"count": unchecked, "permission": "cash.close"})
                if len((note or "").strip()) < 3:
                    raise Conflict(msg("cash.deliveries_unchecked_open_reason"),
                                   code="deliveries_unchecked_open_reason", details={"count": unchecked})
            warn = self.opening_warning(ctx, opening_cash)
            sid = new_id()
            self.db.execute("INSERT INTO cash_shifts (id, org_id, branch_id, register_id, opening_cash, opened_by, opened_at)"
                            " VALUES (?,?,?,?,?,?,?)", (sid, ctx.org_id, ctx.branch_id, register["id"], opening_cash,
                                                        ctx.user_id, _now()))
            after = {"opening_cash": opening_cash}
            if warn:
                after.update({"float_left": warn["float_left"], "difference": warn["difference"]})
            audit.record(self.db, ctx, "cash.shift_open", "cash_shift", sid, after=after)
            if override:      # the open went through over deliveries nobody checked: named, reasoned, and told
                audit.record(self.db, ctx, "cash.delivery_override_open", "cash_shift", sid,
                             after={"count": unchecked, "reason": (note or "").strip(),
                                    "authorized_by": override, "self_approved": override == ctx.user_id})
                notify.emit(self.db, ctx, "cash_delivery_override", "warning",
                            f"فتح شيفت وفيه {unchecked} فاتورة توصيل تسليمها لم يُسجَّل",
                            f"السبب: {(note or '').strip()}", "cash_shift", sid)
            if warn:      # the gap used to vanish into the new shift's "expected"; now the owner hears about it
                notify.emit(self.db, ctx, "cash.opening_difference", "warning",
                            f"شيفت فتح {'بأكثر من' if warn['difference'] > 0 else 'بأقل من'} الفكة المتبقية"
                            f" بـ{abs(warn['difference']) / 100:,.2f} ج",
                            f"الفكة اللي الشيفت السابق سابها {warn['float_left'] / 100:,.2f} ج، ورصيد البداية المكتوب "
                            f"{opening_cash / 100:,.2f} ج. الفرق {warn['difference'] / 100:,.2f} ج مسجّل في الأوديت.",
                            "cash_shift", sid)
        return sid

    def summary(self, ctx: Context, shift_id: str | None = None) -> dict:
        ctx.require("sales.read")
        if shift_id is None:
            registers.require_current(self.db, ctx)
            shift_id = open_shift_id(self.db, ctx)
        if not shift_id:
            raise NotFound(msg("cash.no_open_shift"))
        s = _shift_row(self.db, ctx, shift_id)
        if not s:
            raise NotFound(msg("cash.shift_not_found"))
        _report_access(self.db, ctx, s)
        moves = self._moves(shift_id)            # before the figures: what comes in between is then asked about at the close, never missed
        by_kind, split = shift_cash_lines(self.db, s)
        where, args = _sales_of(s)
        card = self.db.one("SELECT coalesce(sum(paid_card),0) c, coalesce(sum(paid_transfer),0) t, coalesce(sum(rounding),0) rd,"
                           f" coalesce(sum(on_credit),0) cr, count(*) n FROM sales x WHERE {where}", args)
        refund_payments = _refund_rows(self.db, s)
        by_channel = _channels_of(self.db, where, args, refund_payments)
        rets = _returns_of(refund_payments)
        # from the deliveries still with a courier (few), not from every sale of the branch (#113). The same
        # function the close refuses on: the number shown is the number that blocks (owner 10/12).
        courier_count, with_courier = courier_cash(self.db, ctx.org_id, s["branch_id"])
        expected = s["opening_cash"] + sum(by_kind.values())
        out = {**dict(s), "moves": moves, "cash_by_kind": by_kind, "expected_cash": expected if s["status"] == "open"
               else s["expected_cash"], "card_total": card["c"], "transfer_total": card["t"], "credit_total": card["cr"],
               # U2-14: the shift's cash rounding, less what its returns gave back (review P2)
               "rounding_total": card["rd"] - sum(r.pop("rounding") for r in rets.values()) - _voided_elsewhere(self.db, s),
               "sales_count": card["n"], "by_channel": by_channel, "with_courier": with_courier,
               # the shift screen says «كاش مع المندوب — N فاتورة» and links to the open deliveries (owner 10/12)
               "with_courier_count": courier_count,
               **split,
               "card_refunds": rets["card"]["total"], "credit_refunds": rets["credit"]["total"],
               "transfer_refunds": rets["transfer"]["total"], "refund_payments": refund_payments}
        return redact_summary(ctx, out)

    def _moves(self, shift_id: str) -> int:
        """How many times money moved in this shift's drawer: it only grows, and it says no amount."""
        return self.db.one("SELECT count(*) n FROM cash_movements WHERE shift_id=?", (shift_id,))["n"]

    def _expected(self, shift_id: str) -> int:
        s = self.db.one("SELECT opening_cash FROM cash_shifts WHERE id=?", (shift_id,))
        m = self.db.one("SELECT coalesce(sum(amount),0) t FROM cash_movements WHERE shift_id=?", (shift_id,))
        return s["opening_cash"] + m["t"]

    def movement(self, ctx: Context, amount: int, kind: str, note: str) -> None:
        """Payout (مصروف من الخزينة) or deposit by an authorized user, with a reason."""
        ctx.require("cash.manage")
        if kind not in ("payout", "deposit") or type(amount) is not int or amount <= 0:
            raise ValidationFailed(msg("cash.movement_invalid"))
        if amount > DRAWER_MAX:
            raise _too_large()
        if len((note or "").strip()) < 3:
            raise ValidationFailed(msg("cash.movement_reason_required"))
        with self.db.transaction():
            shift = record(self.db, ctx, -amount if kind == "payout" else amount, kind, note=note.strip())
            audit.record(self.db, ctx, f"cash.{kind}", "cash_shift", shift, after={"amount": amount, "note": note})
            if kind == "deposit":
                # review full-2026-12-04 M-016 (soft form, like the opening-balance gap): a deposit names no
                # account the money came from, so the drawer grows while nothing else shrinks. Nothing is
                # refused here (whether it should be is the owner's decision); it is no longer silent: the
                # notification is written in this transaction, so the deposit cannot exist without it.
                notify.emit(self.db, ctx, "cash.deposit", "warning",
                            f"إيداع في الخزينة {_pounds(amount)} ج من غير حساب مقابل",
                            f"السبب المكتوب: {note.strip()}. المبلغ دخل الخزينة ولم يخرج من أي حساب آخر؛"
                            " راجعه مع من سجّله.", "cash_shift", shift)

    def _for_close(self, ctx: Context, shift_id: str | None):
        register = registers.require_current(self.db, ctx)
        if shift_id is None:
            return _shift_row(self.db, ctx, require_open_shift(self.db, ctx))
        shift = _shift_row(self.db, ctx, shift_id)
        if shift and shift["branch_id"] == ctx.branch_id:
            if shift["register_id"] != register["id"] and not registers.can_manage(ctx):
                raise Forbidden(msg("cash.close_other_register"), code="other_register_shift")
            if shift["status"] == "open":
                return shift
        raise Conflict(msg("cash.shift_changed"), code="shift_changed")

    def close(self, ctx: Context, counted_cash: int | None = None, note: str | None = None,
              denominations: dict | None = None, shift_id: str | None = None, *, float_left: int | None = None,
              to_account: str | None = None, handover: bool | None = None,
              float_ack: bool | None = None, moves_seen: int | None = None) -> dict:
        """Close the open shift. Like E-Stock's «تقفيل درج الكاشير»: the counted cash minus the float left for
        the next shift (default: this shift's opening cash) moves to a money account (default the main
        treasury) in the same transaction (F105). When the money is handed to another person, he confirms
        with his own PIN (the approval on this request); the closer keeps it only if he may manage cash.
        shift_id: the shift the count screen showed. A count made for a shift another till has closed since
        never closes the next one (#324 M2-06). moves_seen: `moves` of the summary that screen showed (an older
        screen sends none): a sale from another device while he counted went into his difference, on his name."""
        ctx.require("cash.close")
        detail = None
        if denominations is not None:
            counted_cash, detail = count_total(denominations)
        if isinstance(counted_cash, bool) or not isinstance(counted_cash, int) or counted_cash < 0:
            raise ValidationFailed(msg("cash.counted_invalid"))
        if counted_cash > DRAWER_MAX:
            raise _too_large()
        from ..finance import money
        from . import shift_tools
        with self.db.transaction():
            shift = self._for_close(ctx, shift_id)
            sid = shift["id"]
            if moves_seen is not None and moves_seen != self._moves(sid):
                # asked whether there is a difference or not: a cashier who may not see one learns nothing from it
                raise Conflict(msg("cash.moved_while_counting"), code="shift_moved")
            # Owner 10/12: no close before the courier's cash is taken. The same count the shift screen shows, so
            # the number read on it is the number that blocks. Refused here, before any write (no status, no
            # movement, no audit, no transfer), and the retry key is released like any refusal, so the same close
            # goes through once the money is in. The owner or a manager may still close with his PIN and a written
            # reason (the invoice of yesterday that is delivered and will never be settled otherwise); the reason
            # is the note the close already carries, and the row is audited and the owner is told.
            held, held_amount = courier_cash(self.db, ctx.org_id, shift["branch_id"])
            override = None
            if held:
                override = _delivery_override(ctx)
                if override is None:
                    raise Conflict(_deliveries_held_msg(ctx, held, held_amount), code="deliveries_unsettled",
                                   # the amount is the drawer's figure: a cashier who may not see it gets the count
                                   # and no number, the same rule redact_summary keeps on the same screen
                                   details={"count": held,
                                            "amount": held_amount if ctx.can("cash.see_expected") else None,
                                            "permission": "cash.close"})
                if len((note or "").strip()) < 3:
                    raise Conflict(msg("cash.deliveries_override_reason"), code="deliveries_override_reason",
                                   details={"count": held,
                                            "amount": held_amount if ctx.can("cash.see_expected") else None})
            if float_left is None and handover is None and not ctx.can("cash.manage"):
                left = counted_cash          # nobody received it: everything stays in the drawer for the next shift
            else:
                left = min(shift["opening_cash"], counted_cash) if float_left is None else float_left
            if not isinstance(left, int) or isinstance(left, bool) or left < 0:
                raise ValidationFailed(msg("cash.float_invalid"))
            if left > counted_cash:
                raise ValidationFailed(msg("cash.float_too_large"), code="float_too_large",
                                       details={"counted": counted_cash, "float_left": left})
            split = None
            if detail and float_left is None and left:
                # nobody typed a float: the default (the opening cash) becomes what the notes can make (review of #500)
                left = shift_tools.default_float(detail, left, counted_cash)
            if detail:
                split = shift_tools.split_for(detail, shift_tools.get_target(self.db, ctx.org_id), left)
                if split.get("exact") is False:
                    raise ValidationFailed(msg("cash.denoms_float_mismatch"),
                                           code="float_split_impossible", details={"float_left": left})
            # The owner's float target is what the next shift needs to give change, and it is measured against the
            # float that was ACTUALLY left — after the notes decided it, never before: the count above may not be
            # able to make the opening float, and the close then leaves less than the closer typed (an invented
            # example, not a real shift: the notes counted could not make the opening float, the gap was read off the
            # earlier number, so a shortfall was recorded as 0 and the owner heard nothing). A close that
            # leaves less is not silently accepted: the gap is named on the shift, in the closing report and in the
            # owner's notifications. Money is unchanged: what moves to the treasury is still the counted cash less
            # the float actually left.
            wanted_float = sum(shift_tools.get_target(self.db, ctx.org_id).values())
            float_short = max(0, wanted_float - left)
            receiver = self._receiver(ctx, counted_cash - left, handover)
            expected = self._expected(sid)
            diff = counted_cash - expected
            told = diff and not small_difference(diff)
            if told and ctx.can("cash.see_expected") and len((note or "").strip()) < 3:
                raise ValidationFailed(msg("cash.difference_note_required"), code="difference_note_required",
                                       details={"expected": expected, "difference": diff})
            # A close that leaves the next shift short does not pass on its own either: the owner's rule is a
            # confirmation AND a written reason, so the reason is what lets the close through — three characters at
            # least, the rule a cash movement's reason already has — and float_ack only records that the warning was
            # seen. A difference is asked about first (it is about the money counted), then the float. Nothing has
            # changed yet at either point (no status, no money), so the same close is sent again with the reason.
            # The owner's rule (07/12): the confirmation and the reason are two things, and a note already written
            # for another reason (a counting difference, say) is no substitute for the confirmation. A close that
            # leaves the next shift short asks first, whatever the note says; the words come after it. Neither one
            # changes anything on its own: both refusals land before the status, the money or the audit row.
            float_reason = (note or "").strip()
            if float_short and not float_ack:
                raise Conflict(msg("cash.float_short_needs_ack"), code="float_short_needs_ack",
                               details={"short": float_short, "target": wanted_float})
            if float_short and len(float_reason) < 3:
                raise Conflict(msg("cash.float_short_needs_reason"), code="float_short_needs_reason",
                               details={"short": float_short, "target": wanted_float})
            self.db.execute("UPDATE cash_shifts SET status='closed', expected_cash=?, counted_cash=?, difference=?,"
                            " close_note=?, closed_by=?, closed_at=?, counted_detail=? WHERE id=?",
                            (expected, counted_cash, diff, note, ctx.user_id, _now(),
                             json.dumps(detail) if detail else None, sid))
            audit.record(self.db, ctx, "cash.shift_close", "cash_shift", sid,
                         after={"expected": expected, "counted": counted_cash, "difference": diff})
            if override:
                audit.record(self.db, ctx, "cash.delivery_override", "cash_shift", sid,
                             after={"count": held, "amount": held_amount, "reason": (note or "").strip(),
                                    "authorized_by": override, "self_approved": override == ctx.user_id})
                notify.emit(self.db, ctx, "cash_delivery_override", "warning",
                            f"تقفيل شيفت وفيه {held} فاتورة توصيل نقديتها لم تُستلم",
                            f"المبلغ {_pounds(held_amount)} ج · السبب: {(note or '').strip()}",
                            "cash_shift", sid)
            money.shift_close_transfer(self.db, ctx, sid, left, to_account=to_account, received_by=receiver)
            if split is not None:
                audit.record(self.db, ctx, "cash.float_split", "cash_shift", sid,
                             after={"keep": split["keep"], "move": split["move"], "float_left": left})
            if float_short:
                audit.record(self.db, ctx, "cash.float_short", "cash_shift", sid,
                             after={"short": float_short, "target": wanted_float, "float_left": left,
                                    "counted": counted_cash, "reason": float_reason,
                                    "ack": bool(float_ack)})
            if float_short:
                notify.emit(self.db, ctx, "cash_float_short", "warning",
                            f"الفكة ناقصة {float_short / 100:,.2f} ج عن المطلوب",
                            f"إغلاق الشيفت: فضل في الخزينة {left / 100:,.2f} ج والمطلوب {wanted_float / 100:,.2f} ج"
                            + (f" · {note.strip()}" if (note or "").strip() else ""), "cash_shift", sid)
            if told:
                who = self.db.one("SELECT full_name FROM users WHERE id=?", (ctx.user_id,))["full_name"]
                notify.emit(self.db, ctx, "cash_difference", "error" if diff < 0 else "warning",
                            f"{'عجز' if diff < 0 else 'زيادة'} في الخزينة {abs(diff) / 100:,.2f} ج",
                            f"إغلاق الشيفت: {who} · الخزينة: {shift['register_name']}" + (f" · {note.strip()}" if (note or "").strip() else ""),
                            "cash_shift", sid)
        from ..core import autobackup
        autobackup.trigger("shift_close")
        return self.close_result(ctx, sid)

    def _receiver(self, ctx: Context, moved: int, handover: bool | None) -> str:
        """Who takes the cash moved out at close. The closer keeps it only with cash.manage; anyone else hands
        it over, and the receiver types his own PIN (owner setting 'shift_handover_pin', on by default). A
        cashier who closes with no float and no hand-over leaves all the cash in the drawer (nothing moves)."""
        if moved <= 0:
            return ctx.user_id
        if handover is None:
            handover = not ctx.can("cash.manage")      # a float given by a cashier means the cash is handed over
        if not handover:
            if not ctx.can("cash.manage"):
                raise ValidationFailed(msg("cash.handover_required"), code="handover_required")
            return ctx.user_id
        if not handover_pin_on(self.db, ctx.org_id):
            return ctx.approver_id or ctx.user_id
        if not ctx.approver_id or ctx.approver_id == ctx.user_id or "cash.manage" not in ctx.approver_permissions:
            raise Forbidden(msg("cash.handover_pin"), code="approval_required",
                            details={"permission": "cash.manage", "label": "استلام نقدية الشيفت", "amount": moved})
        return ctx.approver_id

    def close_result(self, ctx: Context, shift_id: str) -> dict:
        """What the closer is shown after the close, by his permissions now: the full report with
        sales.read, else only his count against the drawer. Never a refusal after the close committed
        (it released the retry key, and the retry closed the next shift, #324 M5); also the answer to a
        replayed close, so a stored report never outlives a revoked permission (#324 M4)."""
        ctx.require("cash.close")
        if ctx.can("sales.read"):
            return self.report(ctx, shift_id)
        s = self.db.one("SELECT id, status, expected_cash, counted_cash, difference, closed_by, float_left FROM cash_shifts"
                        " WHERE id=? AND org_id=?", (shift_id, ctx.org_id))
        if not s or s["status"] != "closed" or s["closed_by"] != ctx.user_id:
            raise NotFound(msg("cash.shift_not_found"))
        from . import shift_tools
        return {**{k: s[k] for k in ("id", "status", "expected_cash", "counted_cash", "difference", "float_left")},
                "float_short": shift_tools.float_short(self.db, ctx.org_id, shift_id),
                "float_target": shift_tools.float_target(self.db, ctx.org_id, shift_id),
                "float_reason": shift_tools.float_reason(self.db, ctx.org_id, shift_id)}

    def report(self, ctx: Context, shift_id: str) -> dict:
        """Closing report. The person who closed sees the result (shortage / surplus) only after
        his count is saved; the owner and managers see every shift."""
        ctx.require("sales.read")
        s = _shift_row(self.db, ctx, shift_id)
        if not s:
            raise NotFound(msg("cash.shift_not_found"))
        _report_access(self.db, ctx, s)
        own_closed = s["status"] == "closed" and s["closed_by"] == ctx.user_id
        if not (ctx.can("cash.see_expected") or own_closed):
            raise Forbidden(msg("cash.shift_report_owner"), code="forbidden")
        full = {**dict(s), "moves": self._moves(shift_id)}
        k, split = shift_cash_lines(self.db, s)
        where, args = _sales_of(s)
        sales = self.db.one("SELECT count(*) n, coalesce(sum(total),0) total, coalesce(sum(paid_card),0) card,"
                            " coalesce(sum(paid_transfer),0) transfer, coalesce(sum(on_credit),0) credit,"
                            f" coalesce(sum(discount_total),0) discount, coalesce(sum(rounding),0) rounding FROM sales x WHERE {where}", args)
        voided = sum(self.db.one(f"SELECT count(*) n FROM sales x WHERE {clause}", args)["n"]
                     for clause, args in shift_void_filters(s))
        refund_payments = _refund_rows(self.db, s)
        rets = _returns_of(refund_payments)
        by_channel = _channels_of(self.db, where, args, refund_payments)
        names = {u["id"]: u["full_name"] for u in self.db.all(
            "SELECT id, full_name FROM users WHERE id IN (?,?)", (s["opened_by"], s["closed_by"] or ""))}
        # drawer-open commands (#81): manual ones with their reason, apart from the automatic checkout pulses.
        # A command sent is not proof the drawer physically opened (the printer cannot report it).
        manual = [{"at": r["at"], "by": r["full_name"], **json.loads(r["after_json"] or "{}")} for r in self.db.all(
            "SELECT a.at, a.after_json, u.full_name FROM audit_log a LEFT JOIN users u ON u.id=a.user_id"
            " WHERE a.org_id=? AND a.action='cash.drawer_open' AND a.entity_type='cash_shift' AND a.entity_id=?"
            " ORDER BY a.at", (ctx.org_id, shift_id))]
        # from the shift's sales to their audit rows, not from every sale's audit rows in the log (#113)
        auto = self.db.one("SELECT count(*) n FROM sales x CROSS JOIN audit_log a ON a.org_id=x.org_id"
                           " AND a.entity_type='sale' AND a.entity_id=x.id"
                           " WHERE +x.org_id=? AND x.shift_id=? AND a.action='cash.drawer_auto'"   # +: shift index
                           " AND json_extract(a.after_json, '$.outcome')='sent'", (ctx.org_id, shift_id))["n"]
        expected = s["expected_cash"] if s["status"] == "closed" else s["opening_cash"] + sum(k.values())   # the same rows as `k`
        full.update(cash_by_kind=k, sales_count=sales["n"], sales_total=sales["total"], card_total=sales["card"],
                    transfer_total=sales["transfer"], credit_total=sales["credit"], discount_total=sales["discount"],
                    rounding_total=sales["rounding"] - sum(r.pop("rounding") for r in rets.values())
                    - _voided_elsewhere(self.db, s),
                    voided_count=voided, returns_count=len({p["return_id"] for p in refund_payments}),
                    returns_total=sum(r["total"] for r in rets.values()), returns_by_method=rets,
                    card_refunds=rets["card"]["total"], credit_refunds=rets["credit"]["total"],
                    transfer_refunds=rets["transfer"]["total"], by_channel=by_channel, refund_payments=refund_payments,
                    expected_cash=expected, opened_by_name=names.get(s["opened_by"]),
                    closed_by_name=names.get(s["closed_by"]),
                    counted_detail=json.loads(s["counted_detail"]) if s["counted_detail"] else None,
                    drawer_manual=manual, drawer_manual_count=len(manual), drawer_auto_count=auto,
                    **split)
        from . import shift_tools
        full.update(shift_tools.report_extras(self.db, ctx, dict(s)))
        return full

    def recent(self, ctx: Context, limit: int = 30, register_id: int | None = None, closing: str | None = None) -> list[dict]:
        """The last shifts, the newest first; and the one that is asked for by its id (the door of a notice), however old it is."""
        ctx.require("cash.see_expected")
        if not registers.can_manage(ctx):
            register_id = registers.require_current(self.db, ctx)["id"]
        read = ("SELECT s.id, s.status, s.opened_at, s.closed_at, s.opening_cash, s.expected_cash, s.counted_cash,"
                " s.difference, s.close_note, u.full_name closed_by_name, s.register_id, r.name register_name"
                " FROM cash_shifts s LEFT JOIN users u ON u.id=s.closed_by JOIN registers r"
                " ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
                " WHERE s.org_id=? AND s.branch_id=?" + (" AND s.register_id=?" if register_id is not None else ""))
        mine = (ctx.org_id, ctx.branch_id) + ((register_id,) if register_id is not None else ())
        rows = [dict(r) for r in self.db.all(read + " ORDER BY s.opened_at DESC LIMIT ?", mine + (min(limit, 200),))]
        if closing and all(r["id"] != closing for r in rows):
            rows += [dict(r) for r in self.db.all(read + " AND s.id=?", mine + (closing,))]
        return rows
