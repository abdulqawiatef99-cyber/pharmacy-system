"""Remaining tender capacity and integer allocation for an original-tender return."""
from ..core.errors import Conflict
from ..core.messages import msg
from ..finance import money
from .attachments import transfer_state

METHODS = ("card", "transfer", "cash", "credit")
ALLOCATION_POLICIES = ("original_order", "proportional")


def allocation_policy(db, org):
    row = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='refund_allocation'", (org,))
    return row["value"] if row and row["value"] in ALLOCATION_POLICIES else ALLOCATION_POLICIES[0]


RULE_DEFAULTS = {
    "refund_order": list(METHODS),
    "refund_unreviewed_wallet": False,
    "refund_cap_mixed_credit": True,
}


def rule_settings(db, org):
    values = {r["key"]: r["value"] for r in db.all(
        "SELECT key,value FROM org_settings WHERE org_id=?"
        " AND key IN ('refund_order','refund_unreviewed_wallet','refund_cap_mixed_credit')", (org,))}
    order = values.get("refund_order", "").split(",")
    return {
        "refund_order": order if len(order) == len(METHODS) and set(order) == set(METHODS) else list(METHODS),
        "refund_unreviewed_wallet": values.get("refund_unreviewed_wallet") == "1",
        "refund_cap_mixed_credit": values.get("refund_cap_mixed_credit") != "0",
    }


def has_multiple_tenders(db, org, sale):
    if sum(bool(sale[field]) for field in ("paid_cash", "paid_card", "paid_transfer", "on_credit")) > 1:
        return True
    return bool(db.one("SELECT 1 FROM sale_payments WHERE org_id=? AND sale_id=? AND amount>0"
                       " GROUP BY method,channel_id LIMIT 1 OFFSET 1", (org, sale["id"])))


def original_capacity(db, ctx, sale, rounding_left, *, rules, verified_only=False):
    org, sid = ctx.org_id, sale["id"]
    received = {(r["method"], r["channel_id"]): r["amount"] for r in db.all(
        "SELECT method, channel_id, sum(amount) amount FROM sale_payments WHERE org_id=? AND sale_id=?"
        " AND method IN ('card','transfer') GROUP BY method, channel_id ORDER BY min(rowid)", (org, sid))}
    # Sales from before channel-level payments still have the card amount on the invoice.
    card_left = sale["paid_card"] or 0
    for key in [key for key in received if key[0] == "card"]:
        received[key] = min(card_left, received[key])
        card_left -= received[key]
    if card_left:
        received["card", None] = received.get(("card", None), 0) + card_left
    if not sale["paid_transfer"]:
        received = {key: amount for key, amount in received.items() if key[0] != "transfer"}
    received["cash", None] = sale["paid_cash"] or 0
    received["credit", None] = (sale["on_credit"] or 0) if sale["customer_id"] else 0

    used = {(r["refund_method"], r["channel_id"]): r["amount"] for r in db.all(
        "SELECT refund_method, channel_id, sum(total) amount FROM sale_returns WHERE org_id=? AND sale_id=?"
        " GROUP BY refund_method, channel_id", (org, sid))}
    caps = {key: max(0, amount - used.get(key, 0)) for key, amount in received.items()}

    wallets = [key for key in caps if key[0] == "transfer"]
    wallet_history, unknown_history, paid_by_wallet = (
        money.legacy_wallet_refund_reserve(db, ctx, sid) if wallets else ({}, 0, 0))
    # Prefer the channel proved by historical account debits. An unrouted card would have been
    # skipped by the old reversal, even when it was first in the original list of payments.
    used_without_channel = used.get(("card", None), 0)
    tracked = money.legacy_card_channel_debits(db, org, sid) if used_without_channel else {}
    unknown = max(0, used_without_channel - paid_by_wallet)
    for channel, debited in tracked.items():
        key = ("card", channel)
        if channel is not None and key in caps:
            attributed = min(unknown, debited)
            caps[key] = max(0, caps[key] - attributed)
            unknown -= attributed
    if ("card", None) in received:
        caps["card", None] = max(0, received["card", None] - unknown)
        unknown = 0
    card_unknown = unknown
    cash_other = max(0, used.get(("cash", None), 0) - received["cash", None])
    for key in caps:
        if key[0] == "card":
            take = min(caps[key], card_unknown + cash_other)
            caps[key] -= take
            from_card = min(take, card_unknown)
            card_unknown -= from_card
            cash_other -= take - from_card

    if wallets:
        state = transfer_state(db, org, sid, sale["paid_transfer"])
        eligibility = "received" if rules["refund_unreviewed_wallet"] and not verified_only else "verified"
        # A partial review does not identify which fresh wallet was confirmed.
        short = state["fresh_total"] - state[f"fresh_{eligibility}"]
        for key in wallets:
            offset = state["offsets"].get(key[1], {})
            fresh = received[key] - offset.get("total", 0)
            unavailable = min(short, fresh) + offset.get("total", 0) - offset.get(eligibility, 0)
            caps[key] = max(0, caps[key] - unavailable - wallet_history.get(key[1], 0) - unknown_history)
            reserved = min(caps[key], cash_other)
            caps[key] -= reserved
            cash_other -= reserved

    # Keep the unpaid positive rounding available for the return that gives it back.
    caps["cash", None] = max(0, caps["cash", None] - rounding_left)
    return [(key, cap) for method in rules["refund_order"] for key, cap in caps.items() if key[0] == method]



def _methods_sentence(sale, limits, rules):
    """The four payment methods in the pharmacy's refund_order, each with its label and what is left on it.
    A method that took money and holds none now is said so: "wallet 0.00 (not approved yet)" is a different
    fact from "the wallet took nothing", and the cashier needs the second half of it."""
    from .service import egp
    paid = {"cash": sale["paid_cash"] or 0, "card": sale["paid_card"] or 0,
            "transfer": sale["paid_transfer"] or 0,
            "credit": (sale["on_credit"] or 0) if sale["customer_id"] else 0}
    parts = []
    for method in rules["refund_order"]:
        if method not in limits:
            continue
        amount = egp(limits[method])
        # a method that took money and holds none now is said so, not printed as a bare zero
        pending = not limits[method] and bool(paid.get(method))
        if method == "card":
            part = (msg("sale.method_card_pending").format(amount=amount) if pending
                    else msg("sale.method_card").format(amount=amount))
        elif method == "transfer":
            part = (msg("sale.method_transfer_pending").format(amount=amount) if pending
                    else msg("sale.method_transfer").format(amount=amount))
        elif method == "cash":
            part = (msg("sale.method_cash_pending").format(amount=amount) if pending
                    else msg("sale.method_cash").format(amount=amount))
        else:
            part = (msg("sale.method_credit_pending").format(amount=amount) if pending
                    else msg("sale.method_credit").format(amount=amount))
        parts.append(part)
    return msg("sale.list_separator").join(parts)


def allocate(db, ctx, sale, amount, rounding, rounding_left, *, rules, only=None):
    from .service import egp
    caps = original_capacity(db, ctx, sale, rounding_left, rules=rules)
    if only:
        caps = [(key, cap) for key, cap in caps if key[0] == only]
    total = sum(cap for _, cap in caps)
    if amount > total:
        limits = {method: sum(cap for (m, _), cap in caps if m == method) for method in METHODS}
        raise Conflict(msg("sale.refund_original_limit").format(
                           total=egp(total), methods=_methods_sentence(sale, limits, rules)),
                       code="refund_original_limit", details={"refund": amount, **{
                           f"max_{method}": cap for method, cap in limits.items()}})
    # A positive cash rounding belongs to cash even if another tender would otherwise take it.
    fixed_cash = min(max(0, rounding), dict(caps).get(("cash", None), 0))
    left = amount - fixed_cash
    caps = [(key, cap - fixed_cash if key == ("cash", None) else cap) for key, cap in caps]
    shares = [0] * len(caps)
    if left and allocation_policy(db, ctx.org_id) == "proportional":
        basis = total - fixed_cash
        parts = [divmod(left * cap, basis) for _, cap in caps]
        shares = [whole for whole, _ in parts]
        order = sorted(range(len(caps)), key=lambda i: -parts[i][1])
        for i in order[:left - sum(shares)]:
            shares[i] += 1
    else:
        for i, (_, cap) in enumerate(caps):
            shares[i] = min(cap, left)
            left -= shares[i]
    return [{"method": method, "channel_id": channel, "amount": share + (fixed_cash if method == "cash" else 0)}
            for ((method, channel), _), share in zip(caps, shares)
            if share or (method == "cash" and rounding > 0)]


def payments(db, org, return_id):
    """The rows of a receipt, including those of a historical single-tender return."""
    return [dict(r) for r in db.all(
        "SELECT r.id, r.refund_method method, r.total amount, r.channel_id, c.name channel FROM ("
        " SELECT rowid position, * FROM sale_returns WHERE id=? AND org_id=?"
        " UNION ALL SELECT rowid position, * FROM sale_returns WHERE part_of=? AND org_id=?) r"
        " LEFT JOIN payment_channels c ON c.id=r.channel_id AND c.org_id=r.org_id"
        " ORDER BY r.position", (return_id, org, return_id, org))]


def exchange_parts(parts, replacement_total):
    """Allocate the replacement offset in refund order and expose only the outstanding payout."""
    left = replacement_total
    for part in parts:
        offset = min(left, part["amount"])
        left -= offset
        yield part, offset


def exchange_due(parts, replacement_total):
    return [{"method": p["method"], "channel_id": p["channel_id"], "channel": p["channel"],
             "amount": p["amount"] - offset}
            for p, offset in exchange_parts(parts, replacement_total) if p["amount"] > offset]


# ------------------------------------------------------------------ part 2 of simple returns (owner 04/12/2026)
REFUND_WAYS = {"cash": "نقدًا من الخزينة", "card": "على البطاقة", "transfer": "للمحفظة الأصلية",
               "credit": "على حساب العميل"}


def _transfer_unconfirmed(db, ctx, sale, rules=None):
    """Money paid by wallet that nobody has confirmed arrived yet: it can fund no refund. Where the owner lets an
    unreviewed transfer go back, only one marked as never come holds it."""
    state = transfer_state(db, ctx.org_id, sale["id"], sale["paid_transfer"])
    return state["received" if rules and rules["refund_unreviewed_wallet"] else "verified"] < (sale["paid_transfer"] or 0)


def all_ways_room(db, ctx, sale, *, rules):
    """What may still go back on an invoice paid in more than one way, all the ways together, when a part of it was a
    transfer that has not arrived: what really came in and what he owes on it, less every return of it. Each way has its
    own limit, and one way does not know what another gave: 40.00 on his account, then 20.00 from the drawer, where 20.00
    came in and he owed 20.00 (independent review of 923).
    None when it all arrived (all the returns together are never more than the invoice), and while the owner's two switches
    are as they were made: then each way's own limit is enough, and nothing changes."""
    if rules["refund_cap_mixed_credit"] and not rules["refund_unreviewed_wallet"]:
        return None
    if not _transfer_unconfirmed(db, ctx, sale, rules) or not has_multiple_tenders(db, ctx.org_id, sale):
        return None
    state = transfer_state(db, ctx.org_id, sale["id"], sale["paid_transfer"])
    came = state["received" if rules["refund_unreviewed_wallet"] else "verified"]
    back = db.one("SELECT coalesce(sum(total), 0) t FROM sale_returns WHERE sale_id=? AND org_id=?", (sale["id"], ctx.org_id))["t"]
    return max(0, (sale["paid_cash"] or 0) + (sale["paid_card"] or 0) + came + (sale["on_credit"] or 0) - back)


def _nothing_left(db, ctx, sale, method=None, rules=None):
    """No room to give anything back. Two different reasons, two different sentences: a wallet nobody confirmed
    is not the same as money that already went back (review of part 2, finding 3)."""
    if sale["paid_transfer"] and method in (None, "transfer") and _transfer_unconfirmed(db, ctx, sale, rules):
        return {"mode": "blocked", "method": None, "channel_id": None, "options": [], "label": "",
                "note": "التحويل لسه ماتأكدش وصوله — راجع صورة التحويل أو خلّي المالك أو المدير يأكدها، وبعدها المرتجع"}
    return {"mode": "none", "method": method, "channel_id": None, "options": [], "label": "",
            "note": "الفلوس اللي اتدفعت في الفاتورة دي رجعت خلاص"}


def _items_left(db, ctx, sale):
    """Some quantity of this invoice can still come back to stock, even when no money is left to give back
    (a free or fully discounted item after the paid ones were returned: Codex on #599)."""
    return bool(db.one(
        "SELECT 1 FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id WHERE l.sale_id=?"
        " AND l.org_id=? AND a.qty_base > a.returned_qty LIMIT 1", (sale["id"], ctx.org_id)))


def _stock_only(db, ctx, sale, method, rules=None):
    """No money left, items left: the return still goes through for the stock, at zero value, the plain way."""
    blocked = _nothing_left(db, ctx, sale, method, rules)
    if blocked["mode"] == "blocked" or not _items_left(db, ctx, sale):
        return blocked
    return {"mode": "single", "method": method, "channel_id": None, "options": [],
            "label": REFUND_WAYS[method], "note": "مفيش فلوس هترجع: الأصناف بس ترجع المخزون"}


def delivery_waits_for_cash(d) -> bool:
    """A delivery invoice holds a return back only while the courier still carries cash for it (owner
    05/12/2026). One paid in full without cash - card, wallet or the customer's account, cash_due 0 - has
    nothing to hand in: the return goes through at once and closes the delivery itself."""
    if not d:
        return True
    if d["status"] == "settled":
        return False
    return d["status"] not in ("out", "delivered") or (d["cash_due"] or 0) > 0


DELIVERY_CASH_STEPS = msg("path.delivery_cash_steps")      # one wording, in the catalog: the English carries the English path

# a cashless delivery return closes the delivery itself, so the sale has to land in a shift (its card / wallet
# amount is counted on the shift it belongs to, and on no shift at all when it has none) - review P2
DELIVERY_SHIFT_NOTE = ("فاتورة التوصيل دي اتباعت من غير شيفت مفتوح — افتح شيفت من شاشة الخزينة الأول عشان "
                       "مبلغ الكارت أو المحفظة يظهر في تقرير الشيفت، وبعدها أجرِ المرتجع")


def delivery_needs_shift(db, ctx, sale, d) -> bool:
    """A delivery paid in full without cash is closed by its return, and that close joins the sale to the open
    shift - the one place its card / wallet amount is counted. With no shift open it would join nothing and
    reach no report ever, so the return waits for one, the way «وصل المبلغ إلى الخزينة» refuses (review P2).
    A sale that already belongs to a shift (even a closed one) needs no new shift: it is counted there."""
    if not d or d["status"] == "settled" or sale["shift_id"]:
        return False
    from . import cash
    return cash.open_shift_id(db, ctx, sale["branch_id"]) is None


def plan(db, ctx, sale, *, rules, rounding_left=None):
    """How the money goes back on this invoice, as the return screen shows it (owner 04/12/2026, part 2 of
    simple returns: «الفلوس ترجع بنفس طريقة الدفع من غير قايمة، والقايمة تظهر بس لو الدفع مختلط، والاختيار
    الغلط مايظهرش خالص»).

    one way paid   -> that way, no list at all («single»)
    more than one  -> a list of the ways that really have room, the original tenders first («mixed»)
    nothing can go back, or the delivery is not settled -> one plain sentence, no choice («none» / «blocked»)
    """
    if rounding_left is None:                 # the return itself reserves the pending rounding on the cash part
        rounding_left = max(0, sale["rounding"] or 0)
    if sale["kind"] == "delivery":
        d = db.one("SELECT status, cash_due FROM sale_deliveries WHERE sale_id=? AND org_id=?",
                   (sale["id"], ctx.org_id))
        if delivery_waits_for_cash(d):
            return {"mode": "blocked", "method": None, "channel_id": None, "options": [], "label": "",
                    "note": msg("sale.delivery_not_settled_note").format(steps=DELIVERY_CASH_STEPS)}
        if delivery_needs_shift(db, ctx, sale, d):
            return {"mode": "blocked", "method": None, "channel_id": None, "options": [], "label": "",
                    "note": DELIVERY_SHIFT_NOTE}
    ways = [m for m, paid in (("cash", sale["paid_cash"] or 0), ("card", sale["paid_card"] or 0),
                              ("transfer", sale["paid_transfer"] or 0),
                              ("credit", (sale["on_credit"] or 0) if sale["customer_id"] else 0)) if paid]
    if not ways:
        if _items_left(db, ctx, sale):     # a free invoice: its items still go back to stock at zero (Codex on #601)
            return {"mode": "single", "method": "cash", "channel_id": None, "options": [],
                    "label": REFUND_WAYS["cash"], "note": "مفيش فلوس هترجع: الأصناف بس ترجع المخزون"}
        return {"mode": "none", "method": None, "channel_id": None, "options": [], "label": "",
                "note": "الفاتورة دي مافيهاش فلوس اتدفعت، فمفيش فلوس ترجع"}
    caps = dict(original_capacity(db, ctx, sale, rounding_left, rules=rules))
    left = all_ways_room(db, ctx, sale, rules=rules)
    room = {m: sum(cap for (mm, _), cap in caps.items() if mm == m) for m in ways}
    if left is not None:                      # a way with room of its own is not offered when nothing may go back at all
        room = {m: min(v, left) for m, v in room.items()}
    if len(ways) == 1:
        method = ways[0]
        if room[method] <= 0:
            return _stock_only(db, ctx, sale, method, rules)
        channel = None
        if method == "transfer":              # only a wallet refund takes a channel; a card machine is not one
            open_channels = [c for (mm, c), cap in caps.items() if mm == "transfer" and cap > 0]
            if len(open_channels) > 1:        # two wallets: keep the split over both, or one the cashier picks
                return {"mode": "mixed", "method": None, "channel_id": None, "selected": "original",
                        "options": [{"value": "original", "label": "حسب وسائل الدفع الأصلية"},
                                    {"value": "transfer", "label": REFUND_WAYS["transfer"]}],
                        "label": "حسب وسائل الدفع الأصلية", "note": ""}   # Codex on #601
            channel = open_channels[0] if open_channels else None
        return {"mode": "single", "method": method, "channel_id": channel, "options": [],
                "label": REFUND_WAYS[method], "note": ""}
    options = [{"value": "original", "label": "حسب وسائل الدفع الأصلية"}]
    options += [{"value": m, "label": REFUND_WAYS[m]} for m in ways if room[m] > 0]
    if (len(options) > 1 and sale["customer_id"] and not rules["refund_cap_mixed_credit"] and room.get("credit", 0) <= 0
            and not _transfer_unconfirmed(db, ctx, sale, rules)):    # the owner took the account's limit off: any part that came
        options.append({"value": "credit", "label": REFUND_WAYS["credit"]})
    if len(options) == 1:          # no way left to give anything back: no choice worth showing
        return _stock_only(db, ctx, sale, ways[0], rules)
    return {"mode": "mixed", "method": None, "channel_id": None, "options": options, "selected": "original",
            "label": "حسب وسائل الدفع الأصلية", "note": ""}


def method_for(plan_value):
    """The refund_method the server records for a plan: the single way, or the original tenders for a mixed one."""
    if plan_value["mode"] == "single":
        return plan_value["method"], plan_value["channel_id"]
    if plan_value["mode"] == "mixed":
        return "original", None
    return None, None
