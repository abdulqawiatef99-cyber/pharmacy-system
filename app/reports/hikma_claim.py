"""U3-3 Hikma claim («مطالبة مستشفى نور الحكمة») for any date range (a half month too), per branch: Shibin and
Mit Khalaf, each a customer of the pharmacy. The rules are the agreed ones (runbook `hikma-monthly-claim.md`):
- the pharmacy's own stock: the hospital pays the real cost + half the margin;
- the hospital's own stock (batches owned by the hospital, migration 0039): the pharmacy takes half the margin;
- the hospital's half of the margin is rounded once, on the claim's total (half up), never per line and never per
  store: the two stores' halves are carried exact and the one rounding is shared out between them (M-109);
- the advance (10,000 a branch, the same on both and fixed - Codex H8) is taken off the period, the next one added;
- an invoice the hospital paid in full at the counter is not charged again: the claim bills the account, and that
  invoice is settled (owner 14/12/2026, «فين طريقة الدفع؟ الفاتورة دي غالباً تبوظلنا المطالبة»). An invoice paid
  only in part is still charged whole, as it always was, and the screen says so by name until its own change lands.
Lines are per item, by value high → low. The period's sales are net of returns through the period end.
Returns made inside the period for sales of an earlier period are taken off on
their own line («يُخصم: مرتجعات عن مطالبات سابقة»), those of the old program's invoices (E-Stock) among them.
The totals are reconciled with the customer's account.
An issued claim (`issue`) is kept, and the same days — or any day overlapping them — are refused until the owner
regenerates it on purpose with a written reason, so an old period's returns are never deducted twice (M-109).
Claims are issued oldest period first, per branch and customer: a claim whose period starts before the last issued
claim of that branch and customer ends is refused, and the message names the skipped period (manager, 8/12/2026).
The route that works — the first claim issued after the gap, regenerated with its period widened from the day after the
claim before the gap, so the whole uncovered stretch is covered and no day of it is left unclaimable — is the guard
review's (P2, 12:53), not the brief's: it is not the last issued claim, because widening that one would swallow the
claims between it and the gap (Codex P2 on #711). A period's reversal of an earlier period's returns is measured from
the end of the claim issued before it, so issuing the periods out of order measured the same units against the wrong
claim and left the later period neither refused nor corrected (Codex P2 on M-109). The message never names a route the
rules refuse: when the widening would run past the three-month limit of one claim, it says so and names no route,
because that regeneration cannot be accepted.

Read only, except `issue`. Owner / anyone with costs.read (the internal copy shows the cost). Money is integer
piastres; cost is summed in Decimal and rounded half up once per figure, and the claim's half-margin is rounded once.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id

KEY = "hikma_claim"
BRANCHES = {"shibin": ("مستشفى نور الحكمة – فرع شبين", 50), "mitkhalaf": ("مستشفى نور الحكمة – فرع ميت خلف", 10)}
DEFAULT_ADVANCE = 1_000_000            # 10,000.00 EGP
_MAX_PERIOD_DAYS = 92                  # one claim covers at most three months (the period check below)


# Full review 15/12/2026 (sales P1-2 and P2-1, plan item 9): the hospital's share of a hospital-store invoice paid at
# the counter, and a wallet transfer marked «الفلوس ماوصلتش». Both change an existing money figure, so the claim reads
# them only once the owner turns this on (OWNER_RULES section 6); off, the claim is what it was and the new line is
# shown as a figure beside it.
COUNTER_FLAG = "counter_store_line"


def _stored(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        st = json.loads(r["value"]) if r else {}
    except ValueError:
        st = {}
    return st if isinstance(st, dict) else {}


def counter_line_on(db: Database, org_id: str) -> bool:
    """Whether the claim carries the counter-paid hospital-store line and reads a wallet transfer as received only."""
    return _stored(db, org_id).get(COUNTER_FLAG) is True


def set_counter_line(db: Database, ctx: Context, on: bool) -> dict:
    """The owner turns the two review fixes on or off. A money rule that changes an issued figure: the owner only."""
    ctx.require("settings.manage")
    if not ctx.is_owner:
        from ..core.errors import Forbidden
        raise Forbidden("تشغيل سطر «حق المستشفى» في المطالبة للمالك فقط", code="owner_only")
    if not isinstance(on, bool):
        raise ValidationFailed("اختار تشغيل أو إيقاف")
    with db.transaction():
        st = _stored(db, ctx.org_id)
        before = {COUNTER_FLAG: st.get(COUNTER_FLAG) is True}
        st[COUNTER_FLAG] = on
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps(st)))
        audit.record(db, ctx, "settings.hikma_claim_counter_line", "organization", ctx.org_id,
                     before=before, after={COUNTER_FLAG: on})
    return {COUNTER_FLAG: on}


def _dmy(d: date) -> str:
    """A day as the owner reads it: 30/11/2026, the same shape as every date on the screens."""
    return f"{d.day:02d}/{d.month:02d}/{d.year}"
OWNERS = ("pharmacy", "hospital")


def _p(d: Decimal) -> int:
    return int(d.quantize(Decimal("1"), ROUND_HALF_UP))


def _total(figures: dict[str, tuple[int, Decimal]]) -> int:
    """The claim's total for these figures (per store: value, exact cost): the pharmacy's stock at its value plus the
    hospital store's margin, minus the hospital's half of both margins — that half carried exact, in half-piastres,
    and rounded once, half up, on the total. M-109: it used to be rounded once per store, so a claim whose two stores
    both had an odd margin carried a piastre more than rounding the total does.

    Codex H7 (10/12/2026): the cost is carried exact and rounded once, on this total. The stores' costs used to be
    rounded to whole piastres first, and a lot whose cost is not a whole piastre (most purchases: 15.769231 a strip)
    moved the half-margin a piastre: 16.99 where the exact figures give 17.00."""
    margins = [Decimal(figures[o][0]) - figures[o][1] for o in OWNERS]
    half = _p(sum(margins, Decimal(0)) / 2)                       # the claim's one rounding of the half (M-109)
    return _p(Decimal(figures["pharmacy"][0]) + figures["hospital"][0] - figures["hospital"][1] - half)


def _split_exact(exact_parts: list[Decimal], total: int) -> list[int]:
    """`total` piastres over the stores' exact parts (their share of the claim before rounding): whole piastres that
    add up to `total` exactly, each store within one piastre of its exact part. The parts are not whole piastres when a
    lot's cost is not (Codex H7), so they are floored from the exact value and the stores with the largest fractions
    take the rest in turn."""
    parts = [int(math.floor(x)) for x in exact_parts]
    rest = total - sum(parts)
    order = sorted(range(len(exact_parts)), key=lambda i: (-(exact_parts[i] - parts[i]), -abs(exact_parts[i]), i))
    for k in range(max(0, rest) if order else 0):
        parts[order[k % len(order)]] += 1
    return parts


def _split_cost(costs: list[Decimal], total: int) -> list[int]:
    """The store's rounded cost over its lines: each line keeps its whole piastres and the lines with the largest
    fractions take the rest, so the lines add up to the store's cost exactly. A line cost rounded on its own made an
    internal sheet whose lines did not add up to its own total."""
    whole = [int(math.floor(c)) for c in costs]      # floor, not truncate: a negative cost must still add up
    rest = total - sum(whole)
    order = sorted(range(len(costs)), key=lambda i: (-(costs[i] - whole[i]), i))
    for k in range(max(0, rest) if order else 0):
        whole[order[k % len(order)]] += 1
    return whole


def _share(total: int, weights: list[int]) -> list[int]:
    """`total` over the weights, whole piastres that add up to `total` exactly, never capped by the weights
    (Codex P1 on #416: rounded unit prices can sum below the recorded refund). Largest remainders get the rest."""
    w = [max(0, x) for x in weights]
    whole = sum(w)
    if not w:
        return []
    if whole <= 0:
        return [total] + [0] * (len(w) - 1)
    base = [total * x // whole for x in w]
    rest = total - sum(base)
    for i in sorted(range(len(w)), key=lambda i: (-(total * w[i] % whole), i))[:rest]:
        base[i] += 1
    return base


def _by_owner(total: int, parts) -> dict[str, tuple[int, Decimal, list]]:
    """Split the exact booked value using the saved prices of the lots for each owner."""
    from ..sales.service import line_gross
    grouped = {owner: [(q, a) for q, a in parts if a["owner"] == owner and q] for owner in OWNERS}
    weights = [line_gross(grouped[owner]) for owner in OWNERS]
    values = _share(total, weights if any(weights) else [sum(q for q, _ in grouped[owner]) for owner in OWNERS])
    return {owner: (v, sum((Decimal(a["unit_cost"] or 0) * q * 100 for q, a in grouped[owner]), Decimal(0)),
                    grouped[owner]) for owner, v in zip(OWNERS, values)}


def _legacy_refund(before, kept) -> int:
    from ..sales.service import alloc_gross, kept_value, line_fixed
    allocs = [a for _, a in before]
    line = allocs[0]
    args = (line["discount_bp"], line["line_total"])
    fixed = line_fixed(line)
    return (kept_value(allocs, {a["id"]: q for q, a in before}, *args, price=alloc_gross, fixed=fixed)
            - kept_value(allocs, {a["id"]: q for q, a in kept}, *args, price=alloc_gross, fixed=fixed))


def _no_cost(unit_cost) -> bool:
    """No cost on record for these units: nothing stored, or a stored zero. The cost is kept as text, and
    "0.000000" (an item moved in without a purchase price, a hospital lot loaded at 0) is not an empty value, so
    it used to pass as a real cost: the line was billed on a full margin with no «من غير تكلفة» warning."""
    try:
        return not unit_cost or Decimal(str(unit_cost)) <= 0
    except ArithmeticError:
        return True


def settings(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        st = json.loads(r["value"]) if r else {}
    except ValueError:
        st = {}
    from ..sales.customers import CODE_SQL
    out = {}
    for k, (title, code) in BRANCHES.items():
        cid = (st.get(k) or {}).get("customer_id")
        if not cid:          # the E-Stock customer code (50 / 10) until the owner picks one
            row = db.one(f"SELECT c.id FROM customers c WHERE c.org_id=? AND {CODE_SQL}=?", (org_id, code))
            cid = row["id"] if row else None
        # Codex H8 (10/12/2026): the advance is the agreed 10,000 a branch, not a setting. A figure an older version
        # saved is not used, so every period is taken off by the same advance the claim adds back.
        out[k] = {"title": title, "customer_id": cid, "advance": DEFAULT_ADVANCE}
    return out


def bills(db: Database, org_id: str) -> bool:
    """Whether this pharmacy bills the hospital, known before its first claim is recorded too: the hospital's store is open, a
    branch's customer was chosen by hand, or a claim is on record. The old program's codes alone (50, 10) say nothing: in
    another pharmacy they are any two customers."""
    from ..inventory import hospital_store
    if hospital_store.enabled(db, org_id) or db.one("SELECT 1 FROM hikma_claims WHERE org_id=? LIMIT 1", (org_id,)):
        return True
    st = _stored(db, org_id)
    return any(isinstance(st.get(k), dict) and st[k].get("customer_id") for k in BRANCHES)


def save_settings(db: Database, ctx: Context, branch: str, customer_id: str | None,
                  advance: int | None = DEFAULT_ADVANCE) -> dict:
    ctx.require("settings.manage")
    if branch not in BRANCHES:
        raise ValidationFailed("الفرع غير معروف")
    if advance is not None and (not isinstance(advance, int) or isinstance(advance, bool)):
        raise ValidationFailed("الدفعة المقدمة غير صحيحة")
    if customer_id is not None and not isinstance(customer_id, str):
        raise ValidationFailed("العميل غير صحيح")
    if customer_id and not db.one("SELECT 1 FROM customers WHERE id=? AND org_id=?", (customer_id, ctx.org_id)):
        raise NotFound("العميل غير موجود")
    # Codex H8 (10/12/2026): the advance is the agreed 10,000 a branch and not a setting. It could be saved as
    # anything (12,000 took 2,000 off the net the rule agrees, and nothing said which periods used which figure).
    if advance is not None and advance != DEFAULT_ADVANCE:
        raise Conflict(msg("hikma.advance_fixed"), code="hikma.advance_fixed",
                       details={"advance": DEFAULT_ADVANCE})
    # Codex H4 (10/12/2026): one customer on both branches puts every invoice to it on both claims, charged twice
    # (80.00 became 160.00 on 45b2034). The other branch's customer is its saved one, or the one it falls back to
    # from the E-Stock code, so both are checked.
    if customer_id:
        for k, v in settings(db, ctx.org_id).items():
            if k != branch and v["customer_id"] == customer_id:
                raise Conflict(msg("hikma.customer_shared", this=BRANCHES[branch][0], branch=BRANCHES[k][0]),
                               code="hikma.customer_shared", details={"branch": k})
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (ctx.org_id, KEY))
    try:
        st = json.loads(r["value"]) if r else {}
    except ValueError:
        st = {}
    before = dict(st)
    st[branch] = {"customer_id": customer_id or None, "advance": DEFAULT_ADVANCE}
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps(st)))
        audit.record(db, ctx, "settings.hikma_claim", "organization", ctx.org_id, before=before, after=st)
    return settings(db, ctx.org_id)


def _counter_paid(db: Database, org: str, sale_ids: list[str], then: dict[str, str] | None = None,
                  received_only: bool | set[str] = False) -> dict[str, dict]:
    """What was paid at the counter for each of these invoices, and how (owner 14/12/2026: «فين طريقة الدفع؟»).

    The claim bills the hospital's account. An invoice paid in full at the till is already settled, so it is not in
    the claim at all. Before this, every completed invoice of the branch's customer was charged whole, so a cash
    invoice was taken from the hospital twice — once at the counter and once in the claim.

    `paid` is capped at what the invoice asked for (`total` plus its cash rounding), so a rounded-up cash payment
    reads as the invoice paid, not more. `settled` is the one test the claim uses: something was paid at the
    counter and it covers the whole of what the invoice asked for.

    `then` (Codex P1 on 807): invoice → the moment an issued claim read it. A delivery invoice saved as cash and
    corrected to credit AFTER that moment (`delivery_credit_corrections`) was cash when the claim read it, so it is
    answered as it stood then - its cash and its rounding put back - and not as it stands today. Without this, an
    invoice a claim left out as paid, corrected to credit afterwards, looked as if that claim had charged it, and
    its later return came off a claim that never asked for it.

    `received_only` (full review 15/12/2026, P2-1): a wallet transfer counts for what came in - the amount a reviewer
    confirmed when the transfer was marked short or «الفلوس ماوصلتش», the whole transfer while nobody has reviewed it
    (`transfer_state(...)["received"]`, the figure the refunds use). A transfer that never arrived used to settle the
    invoice, so the claim left it out and the money was neither received nor billed. A transfer not reviewed yet is
    not taken as missing: billing it again would charge the hospital twice the day it is confirmed. True or False
    reads every invoice that way; a set reads only the invoices in it that way (F1: each invoice as the issued claim
    that read it did, see `_read_by_claim_at`)."""
    out: dict[str, dict] = {}
    ids = [s for s in sale_ids if s]
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        undo = {}
        if then:
            undo = {c["sale_id"]: c for c in db.all(
                f"SELECT sale_id, cash_amount, rounding, created_at FROM delivery_credit_corrections WHERE org_id=?"
                f" AND sale_id IN ({','.join('?' * len(part))})", (org, *part))
                if then.get(c["sale_id"]) and c["created_at"] >= then[c["sale_id"]]}
        rows = db.all(f"SELECT id, sale_no, completed_at, coalesce(total,0) total, coalesce(rounding,0) rounding,"
                      f" coalesce(paid_cash,0) cash, coalesce(paid_card,0) card, coalesce(paid_transfer,0) transfer"
                      f" FROM sales WHERE org_id=? AND id IN ({','.join('?' * len(part))})", (org, *part))
        for r in rows:
            r = dict(r)
            if r["id"] in undo:               # as the claim saw it: still cash, with the rounding the cash carried
                r["cash"] = (r["cash"] or 0) + undo[r["id"]]["cash_amount"]
                r["rounding"] = undo[r["id"]]["rounding"] or 0
            wallet_in = r["id"] in received_only if isinstance(received_only, set) else received_only is True
            if wallet_in and r["transfer"]:
                r["transfer"] = min(r["transfer"], _transfer_received(db, org, r["id"], r["transfer"],
                                                                      (then or {}).get(r["id"])))
            paid = (r["cash"] or 0) + (r["card"] or 0) + (r["transfer"] or 0)
            due = (r["total"] or 0) + (r["rounding"] or 0)
            paid = (min(paid, due) if due > 0 else paid) if paid > 0 else 0
            out[r["id"]] = {"paid": paid, "total": r["total"], "rounding": r["rounding"] or 0,
                            "due": due, "settled": bool(paid > 0 and paid >= due),
                            "sale_no": r["sale_no"], "completed_at": r["completed_at"],
                            "cash": r["cash"] or 0, "card": r["card"] or 0, "transfer": r["transfer"] or 0}
    return out


def _transfer_received(db: Database, org: str, sale_id: str, transfer: int, at: str | None) -> int:
    """What came in of this invoice's wallet transfer: today, or as an issued claim saw it at `at`. A review written
    after that moment did not exist for that claim (independent review of item 9, P1): a transfer marked «ماوصلتش»
    after the claim left the invoice out as settled must not make the claim look as if it had charged it, or the
    invoice's later return would come off a claim that never asked for it - the same reason `then` exists."""
    from ..sales.attachments import _transfer_state, transfer_state
    if not at:
        return transfer_state(db, org, sale_id, transfer)["received"]
    rows = [{"review": r["review"] if r["reviewed_at"] and r["reviewed_at"] <= at else "pending",
             "confirmed_amount": r["confirmed_amount"] if r["reviewed_at"] and r["reviewed_at"] <= at else None}
            for r in db.all("SELECT review, confirmed_amount, reviewed_at, created_at FROM sale_attachments"
                            " WHERE org_id=? AND sale_id=?", (org, sale_id)) if (r["created_at"] or "") <= at]
    return _transfer_state(db, org, sale_id, transfer, {}, rows)["received"]


def _tender(info: dict) -> str:
    """How the invoice was paid at the counter, as the claim screen says it beside the amount: «نقدي · بطاقة»."""
    names = (("cash", "نقدي"), ("card", "بطاقة"), ("transfer", "محفظة"))
    return " · ".join(t for k, t in names if info.get(k))


def _lines(db: Database, org: str, sale_ids: list[str], end: str, unpaid=None) -> list[dict]:
    """The claim's lines for these invoices. `unpaid(sale_ids)` answers what was paid at the counter for each of
    them (see `_counter_paid`): an invoice settled at the till is left out whole, every other invoice is read
    exactly as before."""
    from ..sales.service import _rule_as_sold, kept_at, line_fixed, outstanding_value, returns_history
    if not sale_ids:
        return []
    hist = returns_history(db, org, sale_ids, dated=True)
    out = []
    for k in range(0, len(sale_ids), 500):
        part = sale_ids[k:k + 500]
        settled = {sid for sid, p in (unpaid(part) if unpaid else {}).items() if p.get("settled")}
        lines = db.all(f"SELECT l.*, coalesce(i.name_en, i.name_ar) name, i.code FROM sale_lines l JOIN items i ON i.id=l.item_id"
                       f" WHERE l.org_id=? AND l.sale_id IN ({','.join('?' * len(part))})", (org, *part))
        for l in lines:
            if l["sale_id"] in settled:
                continue
            allocs = [dict(a) for a in db.all(
                "SELECT a.rowid rid, a.*, coalesce(b.owner,'pharmacy') owner FROM sale_allocations a LEFT JOIN batches b"
                " ON b.id=a.batch_id AND b.org_id=? WHERE a.sale_line_id=?", (org, l["id"]))]
            if not allocs:
                continue
            events = hist.get(l["sale_id"], [])
            kept = kept_at(allocs, l["id"], events, end)
            if not any(kept.values()):
                continue
            fx = {"fixed": line_fixed(l)} if line_fixed(l) else {}
            history = [r for r in events if r["returned_at"] < end]
            value = outstanding_value(allocs, kept, l["discount_bp"], l["line_total"], l["id"], history, **fx)
            parts = [(kept[a["id"]], a) for a in allocs]
            priced = _rule_as_sold(allocs, l["discount_bp"], l["line_total"], line_fixed(l))
            for owner, (v, cost, owned) in _by_owner(value, parts).items():
                if not owned:
                    continue
                # gross: before the line's discount, as the sale priced it (two strips of a box of three at 10.00 are 6.66, never 6.67)
                sold: dict = {}                                       # units by the pack the card had when they were sold
                for q, a in owned:
                    sold[a["pack_size"]] = sold.get(a["pack_size"], 0) + q
                out.append({"item_id": l["item_id"], "name": l["name"], "code": l["code"], "owner": owner,
                            "sold": sold, "prices": {a["pack_price"] for _, a in owned}, "discounted": bool(l["discount_bp"] or line_fixed(l)),
                            "value": v, "gross": priced(owned), "cost": cost,
                            "no_cost": any(_no_cost(a["unit_cost"]) for _, a in owned)})
    return out


def _of_item(rows: dict, key, x: dict) -> None:
    """Add one line of an invoice to its item's row of the claim."""
    g = rows.setdefault(key, {**x, "sold": {}, "prices": set(), "discounted": False, "value": 0, "gross": 0, "cost": Decimal(0),
                              "no_cost": False})
    for pack, q in x["sold"].items():
        g["sold"][pack] = g["sold"].get(pack, 0) + q
    g["prices"] |= x["prices"]
    for k in ("value", "gross", "cost"):
        g[k] += x[k]
    for k in ("discounted", "no_cost"):
        g[k] = g[k] or x[k]


def _count(db: Database, org: str, rows: list[dict]) -> None:
    """How many of each item, in the units of the pack its card has today, as every report of what was sold counts
    (`units_sold`): three boxes sold while the card said «box of 1» are three boxes once it says 24, and not three sachets.
    An item's rows, in either store, are counted in one unit, whose box `pack_size` says; `price` is the price of that box when
    all of the row was sold at one."""
    from .service import units_sold
    ids = json.dumps(sorted({r["item_id"] for r in rows}))
    pack = {i["id"]: i["pack_size"] or 1 for i in db.all(
        "SELECT id, pack_size FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))", (org, ids))}
    for r in rows:
        pack[r["item_id"]] = math.lcm(pack.get(r["item_id"], 1), units_sold(r["sold"], pack.get(r["item_id"], 1))[1])
    for r in rows:
        r["qty"], r["pack_size"] = units_sold(r.pop("sold"), pack[r["item_id"]])
        prices = r.pop("prices")
        r["price"] = prices.pop() if len(prices) == 1 else None


def _hospital_at(db: Database, org: str, sale_ids: list[str], end: str) -> tuple[int, Decimal, list[dict]]:
    """The hospital-store part of these invoices as it stood at `end` (net of the returns before it): value, exact
    cost, and the lines per item. The same reading the claim makes of any invoice (`_lines`), the hospital's lots only."""
    value, cost, lines = 0, Decimal(0), {}
    for x in _lines(db, org, sorted(set(sale_ids)), end):
        if x["owner"] != "hospital":
            continue
        value += x["value"]
        cost += x["cost"]
        _of_item(lines, x["item_id"], x)
    return value, cost, list(lines.values())


def _hospital_right(value: int, cost: Decimal) -> int:
    """What the hospital is owed for its own goods the pharmacy was paid for at the counter: their cost and its half of
    the margin, (value + cost) / 2, rounded once, half up (the claim's own rounding of the hospital's half). 40.00
    sold, 24.00 cost: 32.00. It is not value less a half margin rounded on its own: on an odd margin the two differ by a
    piastre (40.01 sold, 24.00 cost: 32.01 here, 32.00 that way), and the claim rounds once (reviewer P2)."""
    return _p((Decimal(value) + cost) / 2) if value or cost else 0


def _counter_spans(db: Database, org: str, branch: str, customer_id: str | None) -> list[dict]:
    """The issued claims that carried the counter-paid hospital-store line (`_line_of`: their snapshot says so): only
    those charged it, so only their invoices' later returns and voids reverse it. A claim issued while the line was
    off carried nothing for those invoices, and a return of one of them puts nothing back (H6's own reason).

    Each with its days (`b` to `e`), when it was issued or last regenerated (`issued_at`), and its own put-back window
    as its snapshot kept it (F2): `from`, where it started ("" when no claim before it carried the line, so it put
    nothing back), and `to`, where it ended. None for a snapshot written before they were kept."""
    from ..sales.service import local_day_bounds
    out = []
    for c in db.all("SELECT id, date_from, date_to, snapshot, coalesce(updated_at, created_at) issued_at"
                    " FROM hikma_claims WHERE org_id=? AND branch=?"
                    " AND (customer_id=? OR customer_id IS NULL)", (org, branch, customer_id)):
        line = _line_of(c["snapshot"])
        if line is not None:
            out.append({"id": c["id"], "b": local_day_bounds(date.fromisoformat(c["date_from"]))[0],
                        "e": local_day_bounds(date.fromisoformat(c["date_to"]))[1], "issued_at": c["issued_at"] or "",
                        **{k: line[k] if isinstance(line.get(k), str) else None for k in ("from", "to")}})
    return out


def saved_claim(db: Database, org: str, branch: str, date_from: str, date_to: str, customer_id: str | None,
                exclude: str | None = None) -> dict | None:
    """The claim already issued for this branch and customer that shares a day with the period, if any. Two issued
    claims of one branch and customer never overlap, so a return that one of them deducted can never be deducted by a
    second one.

    The customer filter is the guard's and the measurement's own (P3 on v11): a branch whose customer was changed
    kept the old customer's claims in the overlap check, so the new customer's claim for the same days was refused as
    `claim_issued` naming a row that is not its own.

    `exclude` leaves one row out: the claim a regeneration is correcting is not the claim in its own way, and every
    other row of the branch and customer is, so a correction cannot widen its days over a second issued claim (P1 on
    v3)."""
    sql = ("SELECT * FROM hikma_claims WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)"
           " AND date_from<=? AND date_to>=?")
    args: list = [org, branch, customer_id, date_to, date_from]
    if exclude:
        sql += " AND id<>?"
        args.append(exclude)
    return db.one(sql + " ORDER BY date_from, created_at LIMIT 1", tuple(args))


def previous_issued(db: Database, org: str, branch: str, customer_id: str | None, before: str) -> dict | None:
    """The claim issued for this customer whose period ends last before `before`: the claim that ends just before the
    uncovered stretch a refused period belongs to. P3 on v11: a request for only part of that stretch (15-28 February
    with March issued) must be widened from the day after this claim's end, not from the requested start, or the days
    between them belong to no claim and can never be claimed."""
    row = db.one("SELECT * FROM hikma_claims WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)"
                 " AND date_to<? ORDER BY date_to DESC, date_from DESC, created_at DESC LIMIT 1",
                 (org, branch, customer_id, before))
    return dict(row) if row else None


def uncovered_gap(db: Database, org: str, branch: str, customer_id: str | None, first_day: date,
                  exclude: str | None = None) -> dict | None:
    """The days between the claim issued before this period and the period's first day, when there are any, and
    how many of the customer's completed invoices fall in them. Those invoices are in no claim, and once this period
    is issued no new claim can reach them (a period before the last issued one is refused): they are billed only if
    somebody notices and widens a claim by hand. `exclude` leaves out the claim a regeneration is correcting."""
    from ..sales.service import local_day_bounds
    sql = ("SELECT date_to FROM hikma_claims WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)"
           " AND date_to<?")
    args: list = [org, branch, customer_id, first_day.isoformat()]
    if exclude:
        sql += " AND id<>?"
        args.append(exclude)
    prev = db.one(sql + " ORDER BY date_to DESC LIMIT 1", tuple(args))
    if not prev:
        return None
    start, end = date.fromisoformat(prev["date_to"]) + timedelta(days=1), first_day - timedelta(days=1)
    if start > end:
        return None
    lo, hi = local_day_bounds(start)[0], local_day_bounds(end)[1]
    n = db.one("SELECT count(*) n FROM sales WHERE org_id=? AND customer_id=? AND status='completed'"
               " AND completed_at>=? AND completed_at<?", (org, customer_id, lo, hi))["n"]
    # Codex H2 (10/12/2026): the gap was measured by its invoices alone, so a gap that held only returns went
    # through - the return was in no claim, and no later claim could reach those days either (a period before the
    # last issued one is refused), so the credit the hospital was owed for it was lost. Everything claimable
    # counts: the invoices, the returns of earlier invoices, and an invoice voided in the gap.
    back = db.one("SELECT count(*) n FROM sale_returns r JOIN sales s ON s.id=r.sale_id AND s.org_id=r.org_id"
                  " WHERE r.org_id=? AND s.customer_id=? AND r.created_at>=? AND r.created_at<?"
                  " AND s.completed_at<?", (org, customer_id, lo, hi, lo))["n"]
    voids = db.one("SELECT count(*) n FROM sales WHERE org_id=? AND customer_id=? AND status='voided'"
                   " AND voided_at>=? AND voided_at<? AND completed_at<?", (org, customer_id, lo, hi, lo))["n"]
    from ..sales.estock_returns import claim_returns
    return {"from": start.isoformat(), "to": end.isoformat(), "invoices": int(n),
            "returns": int(back) + int(voids) + len(claim_returns(db, org, customer_id, lo, hi))}


def last_issued(db: Database, org: str, branch: str, customer_id: str | None) -> dict | None:
    """The claim the branch issued last for this customer: the one whose period ends latest. Manager, 8/12/2026: a
    claim for a period earlier than this one is refused, so a branch's periods are issued oldest first.

    The customer filter is `_measured_from`'s own: a branch whose customer was changed measures nothing against the
    old customer's claims, so the old customer's last period is not an order the new customer's periods come after.
    Without it, a branch switched from customer A to B refused B's February because A had a March claim, though B
    had no claim at all for the reversal to be measured against (P2 on v9)."""
    row = db.one("SELECT * FROM hikma_claims WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)"
                 " ORDER BY date_to DESC, date_from DESC, created_at DESC LIMIT 1", (org, branch, customer_id))
    return dict(row) if row else None


def first_after(db: Database, org: str, branch: str, customer_id: str | None, after: str) -> dict | None:
    """The first claim the branch issued for this customer after `after`: the one whose period starts earliest among
    those that start after it. Codex P2 on #711: this is the claim the refusal points at, not the last issued one -
    widening the last one back over a skipped period would swallow every claim between it and the gap, and those are
    already issued. Widening this one gives a single claim for the gap and itself, with the later claims untouched."""
    row = db.one("SELECT * FROM hikma_claims WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)"
                 " AND date_from>? ORDER BY date_from, created_at LIMIT 1", (org, branch, customer_id, after))
    return dict(row) if row else None


def _measured_from(db: Database, org: str, branch: str, customer_id: str | None, upto: str,
                   exclude: str | None = None) -> str | None:
    """The moment this customer's returns were last measured at: the end of the latest issued claim of the same
    branch and customer whose period ends at or before this one's. A return that fell inside a period already issued
    was reversed by that claim, so the next claim has to measure its reversal from where that one stopped, not from
    the end of the original claim again - measuring it again from there reverses those units a second time, a piastre
    at a time (P1 on v5).

    The customer filter is `_reversal_groups`'s own: the branch can carry claims of two Hikma customers (the branch's
    customer was changed and changed back), and one customer's claim is not a measurement of the other's returns -
    letting it be one moved the other's reversal by a piastre (P2 on v6).

    `exclude` leaves out the claim a regeneration is correcting: its own old days are not a measurement that has to
    be kept."""
    from ..sales.service import local_day_bounds
    best = None
    for r in db.all("SELECT id, date_to FROM hikma_claims WHERE org_id=? AND branch=?"
                    " AND (customer_id=? OR customer_id IS NULL)", (org, branch, customer_id)):
        if exclude and r["id"] == exclude:
            continue
        end = local_day_bounds(date.fromisoformat(r["date_to"]))[1]
        if end <= upto and (best is None or end > best):
            best = end
    return best


def _reversal_groups(db: Database, org: str, branch: str, customer_id: str | None, sales: list[str],
                     before: str, measured: str | None = None) -> list[tuple[list[str], str, list[str]]]:
    """The invoices these returns belong to, grouped by the claim that carried them: each group is that claim's own
    invoices and the moment its reversal is measured at, so the reversal is measured on the whole claim it was
    issued in (P2 on v4). Returns from invoices no claim carried (sold before the first one was issued) stay in one
    group of their own, measured to the start of the period, the way they were.

    `measured` (P1 on v5) is the last moment an issued claim of this branch already reversed returns at: a group is
    measured from there when that is later than the claim's own end, so the units one claim already reversed are not
    reversed again by the next one.

    Every group is (the invoices to measure, the moment to measure them at, the returned ones among them)."""
    from ..sales.service import local_day_bounds
    if not sales:
        return []
    marks = ",".join("?" * len(sales))
    # P2 on v5: an invoice belongs to the claim in whose days it was completed, and a claim's days are the pharmacy's
    # local days (Africa/Cairo) while `completed_at` is stored in UTC. Matching the two by their date strings read the
    # UTC day, so an invoice completed at 00:30 local on the claim's first day was stored on the UTC day before it and
    # fell outside the claim that had charged it.
    stamps = {r["id"]: r["completed_at"] or "" for r in db.all(
        f"SELECT id, completed_at FROM sales WHERE org_id=? AND id IN ({marks})", (org, *sales))}
    claims = [dict(r) for r in db.all(
        "SELECT date_from, date_to, coalesce(updated_at, created_at) issued_at FROM hikma_claims"
        " WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL) ORDER BY date_from",
        (org, branch, customer_id))]
    groups: list[tuple[list[str], str, list[str]]] = []
    left = list(sales)
    for c in claims:
        lo = local_day_bounds(date.fromisoformat(c["date_from"]))[0]
        hi = local_day_bounds(date.fromisoformat(c["date_to"]))[1]
        mine = [s for s in left if lo <= stamps.get(s, "") < hi]
        if not mine:
            continue
        # the claim carried every invoice of the period, not only the ones that were returned later - and an invoice
        # voided after the claim was issued was charged by it too (Codex H1, review P2: leaving the voided invoice
        # out of "before" measured the reversal on a claim that never had it, and the piastre of the half landed on
        # the wrong side - 34.76 where the voided invoice's own due is 34.77). A sale voided before its claim was
        # issued was never in that claim's figures, so it stays out.
        carried = [r["id"] for r in db.all(
            "SELECT id FROM sales WHERE org_id=? AND customer_id=? AND (status='completed'"
            " OR (status='voided' AND coalesce(voided_at,'')>=?)) AND completed_at>=? AND completed_at<?",
            (org, customer_id, c["issued_at"] or "", lo, hi))]
        groups.append((carried, max(hi, measured or ""), mine))
        left = [s for s in left if s not in mine]
    if left:
        groups.append((left, max(before, measured or ""), left))
    return groups


def _line_of(snapshot) -> dict | None:
    """The counter line an issued claim's snapshot kept, if that claim carried it (it was issued with the switch on):
    `issue` writes `counter_store` into the snapshot only then. None for any other claim, older ones included."""
    try:
        snap = json.loads(snapshot or "{}")
    except (TypeError, ValueError):
        return None
    line = snap.get("counter_store") if isinstance(snap, dict) else None
    return line if isinstance(line, dict) and line.get("applied") is True else None


def _read_by_claim_at(db: Database, org: str, branch: str, customer_id: str | None, sale_ids,
                      exclude: str | None = None) -> dict[str, tuple[str, bool, frozenset | None]]:
    """Invoice → when the issued claim that holds its day last read it (its issue, or its last regeneration), whether
    that claim carried the counter line (`_line_of`: it then read a wallet transfer for what came in, and otherwise as
    paid in full - builder's check of item 9, F1), and the invoices that claim left out as paid at the counter, as its
    snapshot kept them (`counter_store.settled`; None for a claim that kept no such list). Invoices no issued claim
    holds are not in the answer. `exclude`: the claim being regenerated now."""
    from ..sales.service import local_day_bounds
    ids = sorted({s for s in sale_ids if s})
    if not ids:
        return {}
    spans = []
    for c in db.all("SELECT id, date_from, date_to, snapshot, coalesce(updated_at, created_at) at FROM hikma_claims"
                    " WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)",
                    (org, branch, customer_id)):
        if c["id"] == exclude:
            continue
        line = _line_of(c["snapshot"])
        kept = line.get("settled") if line is not None else None
        spans.append((local_day_bounds(date.fromisoformat(c["date_from"]))[0],
                      local_day_bounds(date.fromisoformat(c["date_to"]))[1], c["at"], line is not None,
                      frozenset(kept) if isinstance(kept, list) else None))
    out: dict[str, tuple[str, bool, frozenset | None]] = {}
    if not spans:
        return out
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in db.all(f"SELECT id, completed_at FROM sales WHERE org_id=? AND id IN ({','.join('?' * len(part))})",
                        (org, *part)):
            at = [(a, line, kept) for lo, hi, a, line, kept in spans if lo <= r["completed_at"] < hi and a]
            if at:
                out[r["id"]] = max(at, key=lambda x: x[0])     # the latest read, and how that claim read the invoice
    return out


def _carried_by_claim(db: Database, org: str, branch: str, customer_id: str | None, sale_ids,
                      skip=frozenset()) -> set[str]:
    """The sales among `sale_ids` whose day falls inside a claim this branch issued for this customer: the invoices a
    claim actually charged.

    Codex H6 (10/12/2026): the reversal of an earlier period's returns fell back to the returned invoice itself when no
    claim had carried it (sold before the first claim was ever issued, or in a period nobody claimed). Nothing was
    charged for that invoice, so the credit came off against nothing - the hospital was refunded the goods once at the
    counter and again on the claim (17.39 EGP on the audit's example).

    `skip`: invoices the claim does not charge at all because they were paid in full at the counter (owner
    14/12/2026). A return of one of those reverses nothing, for H6's own reason."""
    from ..sales.service import local_day_bounds
    ids = sorted(set(sale_ids) - set(skip))
    if not ids:
        return set()
    spans = [(local_day_bounds(date.fromisoformat(c["date_from"]))[0],
              local_day_bounds(date.fromisoformat(c["date_to"]))[1])
             for c in db.all("SELECT date_from, date_to FROM hikma_claims WHERE org_id=? AND branch=?"
                             " AND (customer_id=? OR customer_id IS NULL)", (org, branch, customer_id))]
    if not spans:
        return set()
    out: set[str] = set()
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in db.all(f"SELECT id, completed_at FROM sales WHERE org_id=? AND id IN ({','.join('?' * len(part))})",
                        (org, *part)):
            if any(lo <= r["completed_at"] < hi for lo, hi in spans):
                out.add(r["id"])
    return out


def _voided_after_their_claim(db: Database, org: str, branch: str, customer_id: str | None, lo: str,
                             hi: str) -> list[dict]:
    """The invoices this customer completed before the period and voided inside it, that a claim issued before the
    void had carried.

    Codex H1 (10/12/2026): `void` puts the units back and reverses the money, but it writes no `sale_returns` row,
    so the reversal of an earlier period's activity never saw it and an invoice the hospital was charged for stayed
    charged for ever. A void is a reversal event in the period it happened, the way a return is.

    Only an invoice a claim already charged is reversed. A void that came before its invoice's claim was issued left
    that invoice out of the claim's figures already (a voided sale is not one of a period's completed invoices), so
    reversing it here would take off money the hospital was never charged."""
    from ..sales.service import local_day_bounds
    claims = [dict(r) for r in db.all(
        "SELECT date_from, date_to, coalesce(updated_at, created_at) issued_at FROM hikma_claims"
        " WHERE org_id=? AND branch=? AND (customer_id=? OR customer_id IS NULL)", (org, branch, customer_id))]
    out = []
    for r in db.all("SELECT s.id sid, s.sale_no, s.completed_at, s.voided_at FROM sales s"
                    " WHERE s.org_id=? AND s.customer_id=? AND s.status='voided'"
                    " AND s.completed_at<? AND s.voided_at>=? AND s.voided_at<? ORDER BY s.voided_at, s.sale_no",
                    (org, customer_id, lo, lo, hi)):
        for c in claims:
            start = local_day_bounds(date.fromisoformat(c["date_from"]))[0]
            end = local_day_bounds(date.fromisoformat(c["date_to"]))[1]
            if start <= r["completed_at"] < end and (c["issued_at"] or "") < r["voided_at"]:
                out.append(dict(r))
                break
    return out


def issue(db: Database, ctx: Context, branch: str, date_from: str, date_to: str, note: str = "",
          regen: str | None = None, expected: str = "") -> dict:
    """Record the claim as issued for the branch and the period, with the figures it showed.

    From then on `claim` refuses those days, and any day that overlaps them, so regenerating an old period cannot
    deduct its returns a second time by accident. The one way through is this function with `regen` = the issued
    claim's id and the reason in `note`: a correction the owner writes down, which replaces the issued figures and
    leaves both sets in the audit log. That is the explicit procedure behind the screen's old warning."""
    ctx.require("costs.read")
    ctx.require("sales.totals")
    ctx.require("settings.manage")           # recording a claim is a write, not a report read
    # Codex H5 (10/12/2026): the figures stop at the end of the period's last day, so a claim recorded while that
    # day is still running leaves everything sold afterwards out of a claim nobody regenerates (80.00 on 45b2034).
    # Only recording is refused; the screen still shows a period that is still open.
    try:
        last_day = date.fromisoformat(date_to)
    except (TypeError, ValueError):
        last_day = None                      # `claim` below refuses a period it cannot read
    if last_day is not None:
        from ..core.accounts import iso, utcnow
        from ..sales.service import local_day_bounds
        if local_day_bounds(last_day)[1] > iso(utcnow()):
            raise Conflict(msg("hikma.claim_period_open", to=last_day.isoformat()), code="claim_period_open",
                           details={"to": last_day.isoformat()})
    note = str(note or "").strip()[:300]
    with db.transaction():
        # The figures are read and the fingerprint checked inside the write transaction, the one that takes the write
        # lock (BEGIN IMMEDIATE), not before it: a sale or a return that landed between the calculation and the save
        # used to be left out of a claim recorded with the fingerprint of a moment that had already passed, so the
        # row kept figures the screen never showed (P2 on v7). Inside the transaction nothing can post between the two.
        # The refusals keep the order they had: what the claim itself refuses, then the reason, then the fingerprint.
        r = claim(db, ctx, branch, date_from, date_to, regen=regen)
        if regen and len(note) < 3:          # a reason, not a keystroke
            raise ValidationFailed(msg("hikma.claim_regen_reason"))
        if not expected:
            raise ValidationFailed(msg("hikma.claim_fingerprint"))
        if expected != r["fingerprint"]:
            raise Conflict(msg("hikma.claim_changed", now=f"{r['total'] / 100:,.2f}"), code="claim_changed",
                           details={"fingerprint": r["fingerprint"], "total": r["total"]})
        gap = r.get("gap")
        if gap and (gap["invoices"] or gap.get("returns")):
            # days with the hospital's invoices, returns or voids left between the claim before and this one:
            # refused, with the day to start from, instead of recording a claim that leaves them billed by nobody
            # Codex H2 (10/12/2026): a gap holding only returns (or a void) is refused too, each case with its own
            # text; the key is written out at every call site (tests/test_rejection_messages.py)
            if not gap.get("returns"):
                raise Conflict(msg("hikma.claim_gap", count=gap["invoices"], start=gap["from"], end=gap["to"],
                                   first_day=gap["from"]), code="claim_gap", details=gap)
            if gap["invoices"]:
                raise Conflict(msg("hikma.claim_gap_both", count=gap["invoices"], returns=gap.get("returns", 0),
                                   start=gap["from"], end=gap["to"], first_day=gap["from"]),
                               code="claim_gap", details=gap)
            raise Conflict(msg("hikma.claim_gap_returns", count=gap.get("returns", 0), start=gap["from"],
                               end=gap["to"], first_day=gap["from"]), code="claim_gap", details=gap)
        snap = json.dumps({"pharmacy": {k: r["pharmacy"][k] for k in ("value", "cost", "margin", "due")},
                           "hospital": {k: r["hospital"][k] for k in ("value", "cost", "margin", "due")},
                           "previous_returns": {"value": r["previous_returns"]["value"],
                                                "due": r["previous_returns"]["due"],
                                                "reversed": r["previous_returns"]["reversed"]}}
                          | ({"counter_store": {k: r["counter_store"][k] for k in ("applied", "value", "cost", "due",
                                                                                     "back", "from", "to",
                                                                                     "settled")}}
                             if r["counter_store"]["applied"] else {}), ensure_ascii=False)
        figures = (r["customer_id"], r["total"], r["due"], r["previous_returns"]["due"], r["advance"], r["net"],
                   r["invoices"], note or None, snap)
        if regen:
            before = db.one("SELECT * FROM hikma_claims WHERE id=? AND org_id=?", (regen, ctx.org_id))
            if not before:
                raise NotFound(msg("hikma.claim_not_found"))
            other = saved_claim(db, ctx.org_id, branch, r["from"], r["to"], r["customer_id"],
                                exclude=regen)   # issued meanwhile?
            if other:
                raise Conflict(msg("hikma.claim_regen_overlap", start=other["date_from"], end=other["date_to"]),
                               code="claim_regen_overlap",
                               details={"claim_id": other["id"], "from": other["date_from"],
                                        "to": other["date_to"], "total": other["total"], "note": other["note"]})
            db.execute("UPDATE hikma_claims SET branch=?, date_from=?, date_to=?, customer_id=?, total=?, due=?,"
                       " previous_returns=?, advance=?, net=?, invoices=?, note=?, snapshot=?, updated_by=?,"
                       " updated_at=? WHERE id=? AND org_id=?",
                       (branch, r["from"], r["to"], *figures, ctx.user_id, _stamp(), regen, ctx.org_id))
            audit.record(db, ctx, "hikma_claim.correct", "hikma_claim", regen,
                         before=_row_figures(before),
                         after=_audit_figures(r, note))
            row = dict(db.one("SELECT * FROM hikma_claims WHERE id=? AND org_id=?", (regen, ctx.org_id)))
        else:
            # two screens at once: one of them wins
            again = saved_claim(db, ctx.org_id, branch, r["from"], r["to"], r["customer_id"])
            if again:
                raise Conflict(msg("hikma.claim_issued", start=again["date_from"], end=again["date_to"],
                                   total=f"{again['total'] / 100:,.2f}"), code="claim_issued",
                               details={"claim_id": again["id"], "from": again["date_from"], "to": again["date_to"],
                                        "total": again["total"], "note": again["note"]})
            rid = new_id()
            db.execute("INSERT INTO hikma_claims (id, org_id, branch, date_from, date_to, customer_id, total, due,"
                       " previous_returns, advance, net, invoices, note, snapshot, created_by, created_at)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (rid, ctx.org_id, branch, r["from"], r["to"], *figures, ctx.user_id, _stamp()))
            audit.record(db, ctx, "hikma_claim.issue", "hikma_claim", rid,
                         after=_audit_figures(r, note) | {"branch": branch})
            row = dict(db.one("SELECT * FROM hikma_claims WHERE id=? AND org_id=?", (rid, ctx.org_id)))
    return {"claim": r, "saved": row}


def _fingerprint(r: dict) -> str:
    """A short, stable hash of the claim's money figures: the screen sends back the one it showed, and `issue`
    refuses to record figures the owner never saw (a sale or a return can land between showing and saving)."""
    body = json.dumps({k: r[k] for k in ("from", "to", "due", "net", "total", "advance", "invoices")}
                      | {"pharmacy": [r["pharmacy"][k] for k in ("value", "cost", "margin", "due", "hospital_half")],
                         "hospital": [r["hospital"][k] for k in ("value", "cost", "margin", "due", "hospital_half")],
                         "previous_returns": [r["previous_returns"][k] for k in ("value", "cost", "due")]}
                      | ({"counter_store": [r["counter_store"][k] for k in ("value", "cost", "due", "back")]}
                         if (r.get("counter_store") or {}).get("applied") else {}),
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _audit_figures(r: dict, note) -> dict:
    """What the audit row keeps of a claim: every figure the owner was shown, so a correction can be read back
    without the row it replaced."""
    return {"from": r["from"], "to": r["to"], "due": r["due"], "advance": r["advance"], "net": r["net"],
            "total": r["total"], "previous_returns": r["previous_returns"]["due"],
            "pharmacy": {k: r["pharmacy"][k] for k in ("value", "cost", "margin", "due")},
            "hospital": {k: r["hospital"][k] for k in ("value", "cost", "margin", "due")}, "note": note or None} \
        | ({"counter_store": {k: r["counter_store"][k] for k in ("value", "cost", "due", "back")}}
           if (r.get("counter_store") or {}).get("applied") else {})


def _row_figures(row) -> dict:
    """The figures an issued row kept, in the same shape `_audit_figures` writes (the two stores come from its
    snapshot: the columns carry the totals only)."""
    try:
        snap = json.loads(row["snapshot"] or "{}")
    except ValueError:
        snap = {}
    line = _line_of(row["snapshot"])     # the counter line the row carried, as `_audit_figures` writes it (reviewer P2)
    return {"from": row["date_from"], "to": row["date_to"], "due": row["due"], "advance": row["advance"],
            "net": row["net"], "total": row["total"], "previous_returns": row["previous_returns"],
            "pharmacy": snap.get("pharmacy"), "hospital": snap.get("hospital"), "note": row["note"]} \
        | ({"counter_store": {k: line.get(k) for k in ("value", "cost", "due", "back")}} if line else {})


def _is_recorded(row, now: dict) -> bool:
    """The recorded claim says these figures, every one it kept: its total alone is reached by other invoices too."""
    return row["invoices"] == now["invoices"] and _row_figures(row) == _audit_figures(now, row["note"])


def _stamp() -> str:
    """The claim's own moment, written as a cancel's and a return's are, to the microsecond: they are compared as text, and
    «…42.323Z» reads as later than «…42.323903Z»."""
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def claim(db: Database, ctx: Context, branch: str, date_from: str, date_to: str, regen: str | None = None) -> dict:
    ctx.require("costs.read")
    ctx.require("sales.totals")
    from ..sales.service import local_day_bounds
    if branch not in BRANCHES:
        raise ValidationFailed("الفرع غير معروف")
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة")
    if d2 < d1:
        raise ValidationFailed(f"الفترة من {_dmy(d1)} لـ {_dmy(d2)}: تاريخ البداية بعد تاريخ النهاية. اقلب التاريخين")
    if (d2 - d1).days > _MAX_PERIOD_DAYS:
        raise ValidationFailed(f"الفترة من {_dmy(d1)} لـ {_dmy(d2)} أطول من الحد الأقصى: المطالبة الواحدة من يوم"
                               f" لـ 3 شهور ({_MAX_PERIOD_DAYS} يوم). قلّل الفترة")
    org = ctx.org_id
    st_all = settings(db, org)
    st = st_all[branch]
    cid = st["customer_id"]      # read before the overlap checks: they are scoped by it, like the guard (P3 on v11)
    if cid:
        # Codex H4 (10/12/2026): a pair saved before the setting refused it must not keep double-charging - the same
        # invoice would be carried by both branches' claims. Which branch to change is the owner's call.
        shared = [k for k, v in st_all.items() if k != branch and v["customer_id"] == cid]
        if shared:
            raise Conflict(msg("hikma.customer_shared", this=BRANCHES[branch][0], branch=BRANCHES[shared[0]][0]),
                           code="hikma.customer_shared", details={"branch": shared[0]})
    # M-109: a period that shares a day with a claim already issued for this branch and customer is not produced again
    # by itself: its returns were deducted by the issued claim, and producing it again would deduct them a second time.
    # The one way through is the owner's explicit regeneration (`regen` = the issued claim's id, with a written reason).
    issued = saved_claim(db, org, branch, d1.isoformat(), d2.isoformat(), cid)
    if regen and (not issued or issued["id"] != regen):
        # A regeneration names the claim it corrects: the one issued for these very days of this branch. Anything
        # else would write one period's figures into another period's row (M1 on v1), so it is refused here rather
        # than trusted by the caller.
        named = db.one("SELECT * FROM hikma_claims WHERE id=? AND org_id=?", (regen, org))
        if named is None:
            raise NotFound(msg("hikma.claim_not_found"))
        if issued and issued["id"] != regen:
            raise Conflict(msg("hikma.claim_issued", start=issued["date_from"], end=issued["date_to"],
                               total=f"{issued['total'] / 100:,.2f}"), code="claim_issued",
                           details={"claim_id": issued["id"], "from": issued["date_from"], "to": issued["date_to"],
                                    "total": issued["total"], "note": issued["note"]})
        raise Conflict(msg("hikma.claim_regen_other", start=named["date_from"], end=named["date_to"]),
                       code="claim_regen_other",
                       details={"claim_id": named["id"], "from": named["date_from"], "to": named["date_to"]})
    if issued and issued["id"] != regen:
        raise Conflict(msg("hikma.claim_issued", start=issued["date_from"], end=issued["date_to"],
                           total=f"{issued['total'] / 100:,.2f}"), code="claim_issued",
                       details={"claim_id": issued["id"], "from": issued["date_from"], "to": issued["date_to"],
                                "total": issued["total"], "note": issued["note"]})
    if regen:
        # P1 on v3: the regeneration wrote the form's dates onto its row without looking at the branch's other issued
        # claims, so a claim could be widened over a second one and the days they shared could deduct a return
        # twice. The row being corrected is left out of the check; any other row the new days touch refuses it.
        other = saved_claim(db, org, branch, d1.isoformat(), d2.isoformat(), cid, exclude=regen)
        if other:
            raise Conflict(msg("hikma.claim_regen_overlap", start=other["date_from"], end=other["date_to"]),
                           code="claim_regen_overlap",
                           details={"claim_id": other["id"], "from": other["date_from"], "to": other["date_to"],
                                    "total": other["total"], "note": other["note"]})
        # Codex H3 (10/12/2026): the regeneration wrote the form's own dates onto the row, so a period narrower than
        # the issued one dropped the days it did not cover - and a return dated in them was then reversed by no claim
        # at all (the row that took it off lost them), while no later claim can reach them: a period before the last
        # issued one is refused. A correction keeps the claim's days or widens them, never narrows them.
        row = db.one("SELECT date_from, date_to FROM hikma_claims WHERE id=? AND org_id=?", (regen, org))
        if row and (d1.isoformat() > row["date_from"] or d2.isoformat() < row["date_to"]):
            raise Conflict(msg("hikma.claim_regen_narrower", start=row["date_from"], end=row["date_to"]),
                           code="claim_regen_narrower",
                           details={"claim_id": regen, "from": row["date_from"], "to": row["date_to"]})
    if not cid:
        raise ValidationFailed("اختار عميل الفرع ده الأول (مفيش عميل بكود إي ستوك المتفق عليه)", code="no_customer")
    if not regen:
        # Manager 08/12/2026: issuing a claim for a period earlier than the last issued claim of the branch and
        # customer is refused. A period's reversal of an earlier period's returns is measured from the end of the
        # claim issued before it (`_measured_from`), so a period issued out of order measured its reversal against a
        # claim the missing period's own reversal was not yet taken off: February issued after March reversed the
        # same January units from the January claim again, and the two claims took 34.76 of a 36.24 claim that should
        # have left 1.47, so the hospital was left owing a piastre it was never charged (Codex P2 on M-109).
        #
        # The message names the skipped period and the route that really works: the first claim issued after the gap,
        # regenerated with its own period widened back over the skipped one (`saved_claim` still finds the row being
        # corrected, and any other issued row the new days would touch refuses it), so the owner is not sent to a
        # period that cannot exist. It is not the last issued claim: widening that one would swallow the claims
        # between it and the gap, which are already issued (Codex P2 on #711). Correcting an issued claim's own days
        # (`regen`) is not a new period and is not refused here.
        last = last_issued(db, org, branch, cid)
        if last and d1.isoformat() < last["date_to"]:
            # One always exists here: `last` ends after d1 and shares no day with the request (that is refused
            # above), so it starts after d1; `last` is the fallback that keeps the refusal itself unchanged.
            named = first_after(db, org, branch, cid, d1.isoformat()) or last
            # The widening starts the day after the claim that ends just before the gap, not at the requested start:
            # a request for part of the gap (15-28 February, with March issued) widened from the 15th would leave
            # 1-14 February in no claim, and no later request can cover them (P3 on v11). With no claim before the
            # gap, the requested start is the first day of it.
            prev = previous_issued(db, org, branch, cid, d1.isoformat())
            widen_from = (date.fromisoformat(prev["date_to"]) + timedelta(days=1)).isoformat() if prev \
                else d1.isoformat()
            # A regeneration is a claim too, and one claim covers at most `_MAX_PERIOD_DAYS` days, so a widening that
            # starts before the named claim's end minus the limit cannot be accepted. The message must never name a
            # route the rules refuse: saying it would send the owner to a screen that can only refuse him again. The
            # earliest start a widening of `named` can have is that day; the days before it cannot be covered by any
            # claim at all, because every new period starts before the last issued one ends (Codex P2 at :481 on #711).
            earliest = (date.fromisoformat(named["date_to"]) - timedelta(days=_MAX_PERIOD_DAYS)).isoformat()
            if widen_from < earliest:
                raise Conflict(msg("hikma.claim_earlier_than_issued_too_long", asked_start=d1.isoformat(),
                                   asked_end=d2.isoformat(), start=named["date_from"], end=named["date_to"],
                                   widen_from=widen_from, earliest=earliest),
                               code="claim_earlier_than_issued",
                               details={"claim_id": named["id"], "from": named["date_from"], "to": named["date_to"],
                                        "total": named["total"], "note": named["note"], "widen_from": widen_from,
                                        "earliest_start": earliest, "widen_too_long": True})
            raise Conflict(msg("hikma.claim_earlier_than_issued", asked_start=d1.isoformat(),
                               asked_end=d2.isoformat(), start=named["date_from"], end=named["date_to"],
                               widen_from=widen_from),
                           code="claim_earlier_than_issued",
                           details={"claim_id": named["id"], "from": named["date_from"], "to": named["date_to"],
                                    "total": named["total"], "note": named["note"], "widen_from": widen_from})
    lo, hi = local_day_bounds(d1)[0], local_day_bounds(d2)[1]
    sales = [r["id"] for r in db.all("SELECT id FROM sales WHERE org_id=? AND customer_id=? AND status='completed'"
                                     " AND completed_at>=? AND completed_at<?", (org, cid, lo, hi))]
    # Owner 14/12/2026: «فين طريقة الدفع؟ الفاتورة دي غالباً تبوظلنا المطالبة». The claim bills the account, and an
    # invoice paid in full at the counter was already paid — charging it again took the money from the hospital
    # twice. What each invoice had paid at the counter is read once per batch (see `_counter_paid`).
    paid_cache: dict[str, dict] = {}
    on = counter_line_on(db, org)            # the review fixes of item 9, off until the owner turns them on

    def unpaid(ids: list[str]) -> dict[str, dict]:
        missing = [s for s in ids if s not in paid_cache]
        if missing:
            found = _counter_paid(db, org, missing, received_only=on)
            for s in missing:
                paid_cache[s] = found.get(s) or {"paid": 0, "rounding": 0, "settled": False}
        return {s: paid_cache[s] for s in ids}

    # Codex P1 on 807: the reversal below asks a different question - not «is this invoice paid today» but «was it
    # paid when the earlier claim read it». A delivery corrected from cash to credit after that claim was issued was
    # left out of it, so its return reverses nothing until that claim is regenerated.
    then_cache: dict[str, dict] = {}

    def unpaid_then(ids: list[str]) -> dict[str, dict]:
        missing = [s for s in ids if s not in then_cache]
        if missing:
            read = _read_by_claim_at(db, org, branch, cid, missing, exclude=regen)
            # Instinct's reviewers on dc36ff45 (P1): a claim that carried the line kept the invoices it left out as
            # paid at the counter (`counter_store.settled`), and an invoice of that claim is answered from that list.
            # Rebuilt from the rows instead, a transfer proof reviewed again after the claim (`attachments.review`
            # rewrites its row in place) answered for the claim a reading it never made, and the return of an invoice
            # the claim had charged was taken off nobody (17.39 on their probe). The list also answers a wallet paid
            # from another invoice's transfer as the claim read it.
            recorded = {s: s in read[s][2] for s in missing if s in read and read[s][2] is not None}
            rest = [s for s in missing if s not in recorded]
            # F1 (builder's check of item 9): an invoice an issued claim read is read the way that claim read it. Its
            # wallet transfer counts for what came in only if that claim carried the line (issued with the switch
            # on); today's switch decides only for an invoice no claim has read. By today's switch, a claim issued off
            # that left a «ماوصلتش» invoice out had that invoice's later return taken off a claim that never charged
            # it, and one issued on lost the return of an invoice it did charge.
            found = _counter_paid(db, org, rest, {s: read[s][0] for s in rest if s in read},
                                  received_only={s for s in rest if (read[s][1] if s in read else on)}) if rest else {}
            for s in missing:
                then_cache[s] = ({"settled": recorded[s], "recorded": True} if s in recorded
                                 else found.get(s) or {"paid": 0, "rounding": 0, "settled": False})
        return {s: then_cache[s] for s in ids}

    rows: dict[tuple, dict] = {}
    for x in _lines(db, org, sales, hi, unpaid):
        _of_item(rows, (x["owner"], x["item_id"]), x)
    # The period's invoices as the screen lists them, each with how it was paid and what was paid at the counter, so
    # the claim can be checked against the hospital's own paper invoice by invoice. `paid_cache` holds the period's
    # invoices only at this point (the reversal below reads earlier ones). `paid_at_counter` is the money of the
    # invoices the claim left out; `part_paid_at_counter` is counter money on invoices the claim still charges whole.
    unpaid(sales)
    invoice_rows = sorted(({"id": s, "sale_no": v["sale_no"], "completed_at": v["completed_at"],
                            "total": v["total"], "due": v["due"], "paid": v["paid"], "settled": v["settled"],
                            "tender": _tender(v)}
                           for s, v in paid_cache.items() if v.get("sale_no")),
                          key=lambda r: (r["completed_at"] or "", r["sale_no"] or 0))
    paid_total = sum(r["paid"] for r in invoice_rows if r["settled"])
    part_paid_total = sum(r["paid"] for r in invoice_rows if r["paid"] and not r["settled"])
    out = {}
    exact: dict[str, Decimal] = {}
    for owner in OWNERS:
        ls = sorted((r for (o, _), r in rows.items() if o == owner), key=lambda r: (-r["value"], r["name"] or ""))
        value = sum(r["value"] for r in ls)
        cost_exact = sum((r["cost"] for r in ls), Decimal(0))       # carried exact to the claim's one rounding (H7)
        cost = _p(cost_exact)                                       # what the screen shows for the store
        margin = value - cost
        for r, line_cost in zip(ls, _split_cost([r["cost"] for r in ls], cost)):
            r["cost"] = line_cost
            r["margin"] = r["value"] - line_cost
            r["margin_bp"] = (r["margin"] * 10000 // r["value"]) if r["value"] else 0
            r["below_cost"] = r["value"] <= r["cost"]
        out[owner] = {"lines": ls, "value": value, "cost": cost, "margin": margin, "hospital_half": 0, "due": 0}
        exact[owner] = value - cost_exact                           # the store's margin as it really is (H7)
    # returns made inside the period for sales of an earlier period: their due comes off, each unit by the rule of
    # the lot it came from (review P1): pharmacy lot = cost + half the margin, hospital lot = half the margin.
    # The units of a return are the line's newest lots first, the way the return took them (_take).
    back_rows = []
    pv = {owner: [0, Decimal(0)] for owner in OWNERS}
    period = [dict(r) for r in db.all(
        "SELECT coalesce(r.part_of,r.id) id, sum(r.total-r.rounding) total, r.created_at,"
        " s.id sid, s.sale_no, s.completed_at FROM sale_returns r"
        " JOIN sales s ON s.id=r.sale_id AND s.org_id=r.org_id WHERE r.org_id=? AND s.customer_id=?"
        " AND r.created_at>=? AND r.created_at<? AND s.completed_at<?"
        " GROUP BY coalesce(r.part_of,r.id), r.created_at, s.id", (org, cid, lo, hi, lo))]
    # Codex H6 (10/12/2026): only the invoices an issued claim carried are reversed. A return of an invoice no claim
    # carried credits nothing: it was never charged, so the credit would come off against nothing.
    # Owner 14/12/2026: an invoice settled at the counter carries nothing on the claim, so its returns and its void
    # reverse nothing here.
    paid_sales = {s for s, p in unpaid_then(sorted({r["sid"] for r in period})).items() if p.get("settled")}
    carried = _carried_by_claim(db, org, branch, cid, {r["sid"] for r in period}, skip=paid_sales)
    period = [r for r in period if r["sid"] in carried]
    in_period = {r["id"]: r for r in period}
    # each sale's returns are replayed oldest first, from before the period too, so a lot taken by an earlier return
    # is never taken again (Codex P1 on #416); only the returns inside the period are counted
    from ..sales.service import line_fixed, line_gross, outstanding_value, returns_history
    # H1: the invoices voided inside this period, of sales an earlier claim had carried, are reversal events of this
    # period the way returns are. They are replayed and measured with the returns below.
    voids = _voided_after_their_claim(db, org, branch, cid, lo, hi)
    paid_voids = {s for s, p in unpaid_then(sorted({v["sid"] for v in voids})).items() if p.get("settled")}
    paid_sales |= paid_voids
    voids = [v for v in voids if v["sid"] not in paid_sales]
    prior_sales = sorted({r["sid"] for r in period} | {v["sid"] for v in voids})
    hist = returns_history(db, org, prior_sales, dated=True)
    replay = []
    line_balances: dict[str, int] = {}
    for sid in prior_sales:
        consumed: dict = {}
        totals = {x["id"]: x["total"] for x in db.all(
            "SELECT coalesce(part_of,id) id, sum(total-rounding) total FROM sale_returns"
            " WHERE org_id=? AND sale_id=? GROUP BY 1", (org, sid))}
        for after in hist.get(sid, []):
            if after["returned_at"] < hi:
                replay.append((sid, after, consumed, totals.get(after.get("return_id"), 0)))
    taken_by_sale: dict[str, dict[str, list]] = {}
    for sid, after, consumed, ret_total in replay:
        r = in_period.get(after.get("return_id"))
        lines, refunds = after.get("lines") or {}, after.get("line_refunds") or {}
        per_line = []
        for lid, q in lines.items():
            q = int(q)
            al = [dict(x) for x in db.all(
                        "SELECT a.rowid rid, a.id, a.qty_base, a.unit_cost, a.unit_price, a.pack_price, a.pack_size,"
                        " l.line_total, l.discount_bp, l.discount_amount, l.invoice_share,"
                        " coalesce(b.owner,'pharmacy') owner"
                        " FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id AND l.org_id=? LEFT JOIN batches b"
                        " ON b.id=a.batch_id AND b.org_id=l.org_id WHERE a.sale_line_id=? ORDER BY a.rowid DESC", (org, lid))]
            left, takes, before, kept = q, [], [], []
            for x in al:
                remaining = x["qty_base"] - consumed.get(x["rid"], 0)
                t = min(left, remaining)
                before.append((remaining, x))
                kept.append((remaining - t, x))
                if t > 0:
                    takes.append((t, x))
                    consumed[x["rid"]] = consumed.get(x["rid"], 0) + t
                    left -= t
            if takes:
                per_line.append((lid, takes, before, kept))
        if refunds:
            values = [int(refunds.get(lid, 0)) for lid, *_ in per_line]
        else:
            # Older audit entries have no line amounts. Replay their original discount rule
            # when it reconciles to the recorded refund, or allocate its exact total by value.
            values = [_legacy_refund(before, kept) for _, _, before, kept in per_line]
            if sum(values) != ret_total or any(v < 0 for v in values):
                weights = [line_gross(takes) for _, takes, _, _ in per_line]
                values = _share(ret_total, weights)
        for (lid, takes, before, kept), line_v in zip(per_line, values):
            booked = _by_owner(line_v, takes)
            line_total = takes[0][1]["line_total"]
            if line_total is not None:
                previous = line_balances.get(lid, line_total)
                line_balances[lid] = max(0, previous - line_v)
                if line_v <= previous and r is not None:
                    # Round each owner's share of the line balance, then take the difference. Separately
                    # splitting each partial refund can assign the same discount piastre to two owners.
                    opening, closing = _by_owner(previous, before), _by_owner(line_balances[lid], kept)
                    booked = {owner: (opening[owner][0] - closing[owner][0], cost, parts)
                              for owner, (_, cost, parts) in booked.items()}
            if r is not None:
                for owner, (v, cost, _) in booked.items():
                    pv[owner][0] += v
                    pv[owner][1] += cost
                    one = taken_by_sale.setdefault(sid, {}).setdefault(owner, [0, Decimal(0)])
                    one[0] += v
                    one[1] += cost
        if r is not None:
            back_rows.append({"sale_no": r["sale_no"], "sold_at": r["completed_at"], "returned_at": r["created_at"], "value": r["total"]})
    # H1: a void reverses the whole invoice the way the claim valued it - each lot by its owner's rule - and it is
    # measured on the claim that carried the invoice, with the returns, so the two stores' halves come off exactly
    # what that claim charged for those units.
    for v in voids:
        one = taken_by_sale.setdefault(v["sid"], {})
        line_value = 0
        for l in db.all("SELECT id, line_total, discount_bp FROM sale_lines WHERE org_id=? AND sale_id=?",
                        (org, v["sid"])):
            allocs = [dict(x) for x in db.all(
                "SELECT a.rowid rid, a.id, a.qty_base, a.unit_cost, a.unit_price, a.pack_price, a.pack_size,"
                " l.line_total, l.discount_bp, l.discount_amount, l.invoice_share, coalesce(b.owner,'pharmacy') owner"
                " FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id AND l.org_id=? LEFT JOIN batches b"
                " ON b.id=a.batch_id AND b.org_id=l.org_id WHERE a.sale_line_id=? ORDER BY a.rowid DESC", (org, l["id"]))]
            if not allocs:
                continue
            fx = {"fixed": line_fixed(l)} if line_fixed(l) else {}
            value = outstanding_value(allocs, {a["id"]: a["qty_base"] for a in allocs}, l["discount_bp"],
                                      l["line_total"], l["id"], [], **fx)
            line_value += value
            for owner, (val, cost, _) in _by_owner(value, [(a["qty_base"], a) for a in allocs]).items():
                one.setdefault(owner, [0, Decimal(0)])
                one[owner][0] += val
                one[owner][1] += cost
                pv[owner][0] += val
                pv[owner][1] += cost
        in_period["void:" + v["sid"]] = {"id": "void:" + v["sid"], "total": line_value,
                                          "created_at": v["voided_at"], "sid": v["sid"],
                                          "sale_no": v["sale_no"], "completed_at": v["completed_at"]}
        back_rows.append({"sale_no": v["sale_no"], "sold_at": v["completed_at"],
                          "returned_at": v["voided_at"], "value": line_value})
    # Review of 23/12/2026: an invoice of the old program was claimed by hand, before this program kept any claim, and a return
    # of it is written in its own record, not in `sale_returns`. What came off the account in this period comes off here
    # too, each by the rule of the store it was sold from.
    from ..sales.estock_returns import claim_returns
    old_rows = claim_returns(db, org, cid, lo, hi)
    old = {owner: [0, Decimal(0)] for owner in OWNERS}
    for x in old_rows:
        for part in (old, pv):
            part[x["owner"]][0] += x["value"]
            part[x["owner"]][1] += x["cost"]
        in_period[x["return_id"]] = x
        back_rows.append({"sale_no": x["sales_id"], "sold_at": None, "returned_at": x["returned_at"], "value": x["value"]})
    back_v = sum(v for v, _ in pv.values())
    back_c = _p(sum((c for _, c in pv.values()), Decimal(0)))
    back = back_rows
    # The earlier period's returns come off as the difference between the claim's total before them and after them,
    # each side rounded once (M-109). That reverses the liability the earlier claim carried for those units exactly;
    # rounding the returns on their own would deduct a piastre the earlier claim never took.
    # The units of a return were carried by the claim that included their invoice, and that claim rounded the
    # hospital's half once on its whole total. The reversal is measured the same way: that whole claim as it stood at
    # the end of its period, then the same claim with the returned units taken out, each side rounded once, and the
    # difference deducted. Measured on the returned invoice alone, the claim's one rounding could land on another
    # piastre and the reversal would not be the exact negative of what that claim charged for those units (P2 on v4):
    # the earlier claim less this reversal has to be that claim without them, to the piastre.
    # A claim's reversal starts where the last issued claim's stopped (`_measured_from`): the units a claim already
    # reversed came off that claim's due, and measuring the next reversal from the claim's own end again would take
    # them off a second time (P1 on v5).
    back_due = 0
    measured = _measured_from(db, org, branch, cid, hi, exclude=regen)
    for group_sales, start, returned in _reversal_groups(db, org, branch, cid, prior_sales, lo, measured):
        opening = {owner: [0, Decimal(0)] for owner in OWNERS}
        for row in _lines(db, org, group_sales, start, unpaid_then):
            opening[row["owner"]][0] += row["value"]
            opening[row["owner"]][1] += row["cost"]
        taken = {owner: [0, Decimal(0)] for owner in OWNERS}
        for sid in returned:
            for owner, (v, cost) in taken_by_sale.get(sid, {}).items():
                taken[owner][0] += v
                taken[owner][1] += cost
        # H7: the costs are carried exact on both sides of the reversal and each side is rounded once, on its total
        before = {owner: (value, cost) for owner, (value, cost) in opening.items()}
        after = {owner: (before[owner][0] - taken[owner][0], opening[owner][1] - taken[owner][1])
                 for owner in OWNERS}
        back_due += _total(before) - _total(after)
    if old_rows:
        # no claim of ours carried those invoices, so the reversal is measured on this one: its own total before those goods
        # and after them, each side rounded once, which is one rounding on what is left to pay (M-109)
        full = {owner: (out[owner]["value"], out[owner]["value"] - exact[owner]) for owner in OWNERS}
        back_due += _total(full) - _total({o: (full[o][0] - old[o][0], full[o][1] - old[o][1]) for o in OWNERS})
    # The two stores' halves are carried exact and the claim's total is rounded once; the rounded half is then shared
    # out between the stores by largest remainder, so each store is within a piastre of its exact half and the two
    # dues add up to that one total (M-109).
    # Codex H7 (10/12/2026): the half is rounded once on the claim's total, from the stores' exact margins, and each
    # store's due is its own share of that rounded half - so a cost that is not a whole piastre no longer moves the
    # half a piastre before the total is rounded.
    half = _p(sum((exact[o] for o in OWNERS), Decimal(0)) / 2)
    total_due = _p(Decimal(out["pharmacy"]["value"]) + out["hospital"]["value"]
                   - (Decimal(out["hospital"]["value"]) - exact["hospital"]) - half)
    dues = _split_exact([Decimal(out["pharmacy"]["value"]) - exact["pharmacy"] / 2, exact["hospital"] / 2],
                        total_due)
    for owner, due in zip(OWNERS, dues):
        out[owner]["due"] = due
        out[owner]["hospital_half"] = (out[owner]["value"] if owner == "pharmacy" else out[owner]["margin"]) - due
    due = out["pharmacy"]["due"] + out["hospital"]["due"] - back_due
    # Full review 15/12/2026, P1-2 (recommendation «ب», no rule change): a hospital-store invoice paid in full at the
    # counter is out of the claim (#807), and the pharmacy holds the hospital's cost and its half of the margin. The
    # claim says so on its own line, negative. Its later returns and voids put back what they take off, measured
    # the way every reversal is: the line as the claim that carried it stood, less the same line after them.
    settled_now = sorted(s for s in sales if paid_cache.get(s, {}).get("settled"))
    c_value, c_cost, c_lines = _hospital_at(db, org, settled_now, hi)
    counter_due = _hospital_right(c_value, c_cost)
    counter_back = 0
    counter_from = counter_to = ""   # this claim's own put-back window, kept in its snapshot (F2)
    if on:
        # Measured like every reversal (M-109): the line as the claim that carried it charged it - all of that claim's
        # counter-paid hospital invoices, rounded once - less the same line without the returns and voids since,
        # rounded once. The start is where the claims before it that carried the line stopped putting back, not the
        # last claim of any kind: a claim issued while the switch was off put nothing back, so its days' returns are
        # still owed here (independent review of item 9, P2).
        #
        # F2 (builder's check of item 9): every claim that carries the line keeps its own window (`from`, `to`), so
        # the windows of the carrying claims follow one another and no day is put back twice; a day a regeneration
        # left uncovered shows in «قارن» of the claim that holds it. This claim starts where the earlier carrying
        # claims' windows reached, as they are stored now (a claim regenerated off reaches nowhere, so the next one
        # takes its days back), and stops where a later carrying claim's window began: that claim already put back
        # what moved from there on (independent review, P2). Round 2 stopped the whole window as soon as any later
        # claim carried the line, so in plain use - A, then B putting back 16.00, then C - a fresh read of B (its
        # regeneration, or «قارن») lost B's 16.00; and a start read from the earlier claims' ends alone let a claim
        # read again lose what it had put back once an earlier claim was regenerated on inside its window (Codex P2
        # on 6c01c2f1). A snapshot written before the window was kept reads `to` as its claim's own end, and `from`
        # as where the carrying claims before it, as they are stored, reached; "" means none did, so that claim put
        # nothing back and stops nothing.
        spans = _counter_spans(db, org, branch, cid)
        mine = [sp for sp in spans if sp["id"] != regen]

        def reached(sp: dict) -> str:
            return sp["to"] if sp["to"] is not None else sp["e"]

        def began(sp: dict) -> str:
            if sp["from"] is not None:
                return sp["from"]
            return max((reached(t) for t in spans if t["id"] != sp["id"] and t["e"] <= sp["b"]), default="")

        counter_from = max((reached(sp) for sp in mine if sp["e"] <= lo), default="")
        end = min([hi] + [began(sp) for sp in mine if sp["e"] > hi and began(sp)])
        counter_to = end
        for sp in sorted(mine, key=lambda x: (x["b"], x["e"])):
            b, e, issued_at = sp["b"], sp["e"], sp["issued_at"]
            start = max(e, counter_from)
            if start >= end:
                continue
            moved = db.one("SELECT 1 FROM sales s WHERE s.org_id=? AND s.customer_id=? AND s.completed_at>=?"
                           " AND s.completed_at<? AND ((s.status='voided' AND s.voided_at>=? AND s.voided_at<?)"
                           " OR EXISTS (SELECT 1 FROM sale_returns r WHERE r.org_id=s.org_id AND r.sale_id=s.id"
                           " AND r.created_at>=? AND r.created_at<?)) LIMIT 1",
                           (org, cid, b, e, start, end, start, end))
            if not moved:
                continue
            group = [dict(r) for r in db.all(
                "SELECT id, status, coalesce(voided_at,'') voided_at FROM sales WHERE org_id=? AND customer_id=?"
                " AND status IN ('completed','voided') AND completed_at>=? AND completed_at<?", (org, cid, b, e))]
            settled_then = unpaid_then([g["id"] for g in group])
            # Codex H1's rule: an invoice voided before the claim was issued was never in that claim, so it is not
            # put back either (independent review of item 9, P1).
            group = [g for g in group if settled_then.get(g["id"], {}).get("settled")
                     and not (g["status"] == "voided" and g["voided_at"] < issued_at)]
            before = [g["id"] for g in group if not (g["status"] == "voided" and g["voided_at"] < start)]
            after = [g["id"] for g in group if not (g["status"] == "voided" and g["voided_at"] < end)]
            v0, c0, _ = _hospital_at(db, org, before, start)
            v1, c1, _ = _hospital_at(db, org, after, end)
            counter_back += _hospital_right(v0, c0) - _hospital_right(v1, c1)
    if on:
        due = due - counter_due + counter_back
    for line, line_cost in zip(c_lines, _split_cost([l["cost"] for l in c_lines], _p(c_cost))):
        line["cost"] = line_cost
    _count(db, org, [*out["pharmacy"]["lines"], *out["hospital"]["lines"], *c_lines])
    counter_store = {"applied": on, "value": c_value, "cost": _p(c_cost), "due": counter_due,
                     "back": counter_back if on else 0, "from": counter_from, "to": counter_to,
                     "settled": settled_now if on else [],
                     "invoices": sum(1 for s in settled_now if _hospital_at(db, org, [s], hi)[0]) if c_value else 0,
                     "lines": sorted(c_lines, key=lambda r: (-r["value"], r["name"] or ""))}
    adv = st["advance"]
    # The customer's account for the period's own invoices, including refunds posted through the period end.
    # Cash and card payments are shown separately from the customer account.
    acct = {"debit": 0, "back": 0}
    paid = 0
    for k in range(0, len(sales), 500):
        part = sales[k:k + 500]
        q = ",".join("?" * len(part))
        row = db.one(f"SELECT coalesce(sum(CASE WHEN kind='credit_sale' THEN amount END),0) debit,"
                     f" coalesce(sum(CASE WHEN kind='void' THEN amount END),0) back FROM customer_ledger"
                     f" WHERE org_id=? AND customer_id=? AND ref_id IN ({q})", (org, cid, *part))
        ret = db.one(f"SELECT coalesce(sum(l.amount),0) t FROM customer_ledger l JOIN sale_returns r ON r.id=l.ref_id"
                     f" AND r.org_id=l.org_id WHERE l.org_id=? AND l.customer_id=? AND l.kind='return'"
                     f" AND r.created_at<? AND r.sale_id IN ({q})", (org, cid, hi, *part))
        cashrow = db.one(f"SELECT coalesce(sum(paid_cash+paid_card+paid_transfer),0) p FROM sales WHERE org_id=? AND id IN ({q})",
                         (org, *part))
        acct["debit"] += row["debit"]
        acct["back"] += row["back"] + ret["t"]
        paid += cashrow["p"]
    sold = out["pharmacy"]["value"] + out["hospital"]["value"]
    account_net = acct["debit"] + acct["back"]
    no_cost = sum(1 for o in ("pharmacy", "hospital") for l in out[o]["lines"] if l.get("no_cost"))
    no_cost += sum(1 for x in old_rows if x["no_cost"])
    if on:                       # the counter line is the claim's too: its items with no cost are warned the same way
        no_cost += sum(1 for l in counter_store["lines"] if l.get("no_cost"))
    now = {"from": d1.isoformat(), "to": d2.isoformat(), "due": due, "net": due - adv, "total": due, "advance": adv,
           "invoices": len(sales), "pharmacy": out["pharmacy"], "hospital": out["hospital"],
           "previous_returns": {"value": back_v, "cost": back_c, "due": back_due}, "counter_store": counter_store}
    return {"branch": branch, "title": st["title"], "customer_id": cid, "from": d1.isoformat(), "to": d2.isoformat(),
            "pharmacy": out["pharmacy"], "hospital": out["hospital"],
            "previous_returns": {"rows": back, "value": back_v, "cost": back_c, "due": back_due,
                                 "by_owner": {owner: pv[owner][0] for owner in OWNERS},
                                 "reversed": sorted(in_period)},
            "saved": {k: issued[k] for k in ("id", "date_from", "date_to", "total", "note", "created_at")}
            | {"same": _is_recorded(issued, now)} if issued else None,
            "fingerprint": _fingerprint(now),
            "counter_store": counter_store,
            "due": due, "advance": adv, "net": due - adv, "next_advance": adv, "total": due - adv + adv,
            "invoices": len(sales), "no_cost_lines": no_cost,
            "invoices_list": invoice_rows, "paid_at_counter": paid_total, "part_paid_at_counter": part_paid_total,
            "payments": [{"amount": -r["amount"], "note": r["note"], "at": r["created_at"]}
                         for r in db.all("SELECT amount, note, created_at FROM customer_ledger WHERE org_id=?"
                                         " AND customer_id=? AND kind='payment' AND created_at>=? AND created_at<?"
                                         " ORDER BY created_at", (org, cid, lo, hi))],
            "gap": uncovered_gap(db, org, branch, cid, d1, exclude=regen),
            "account": {"debit": acct["debit"], "returns": -acct["back"], "net": account_net, "paid_not_on_account": paid,
                        "matched_bp": (min(sold, account_net) * 10000 // max(sold, account_net)) if max(sold, account_net) > 0 else 10000}}


def _row_figures_agree(row) -> bool:
    """Whether an issued row's own figures describe a claim the program could have written: the total is the
    period's due (both were written from the same figure), the net is the total less the advance, and the two
    stores the snapshot kept add up to that due. A row that fails this is reported without a fresh read: its own
    figures already disagree, whatever the days read today."""
    if row["total"] != row["due"] or row["net"] != row["total"] - row["advance"]:
        return False
    try:
        snap = json.loads(row["snapshot"] or "{}")
    except ValueError:
        return False
    stores = [snap.get(o) for o in OWNERS]
    if not all(isinstance(x, dict) and "due" in x for x in stores):
        return True                  # an older row whose snapshot did not carry the two stores: nothing to check
    back = (snap.get("previous_returns") or {}).get("due") or 0
    counter = snap.get("counter_store") or {}
    line = (counter.get("due") or 0) - (counter.get("back") or 0) if counter.get("applied") else 0
    return stores[0]["due"] + stores[1]["due"] - back - line == row["due"]


def issued_claims(db: Database, ctx: Context, branch: str, date_from: str | None = None,
                  date_to: str | None = None) -> dict:
    """The claims this branch issued, and — when a period is given — the issued claim that covers it beside a fresh
    read of that claim's own days.

    Review of 15/12/2026 (Instinct, item 2): a claim recorded before an invoice paid in full at the counter
    stopped being charged keeps the figures of the old rule, and its returns reverse nothing until it is regenerated.
    The screen says so from the figures themselves: the stored total against the same days read today, so a claim
    that is still right says nothing and an old one names its own difference.

    Read only, and every guard stays where it is: `claim` still refuses a period already issued, `issue` still asks
    for the regeneration id, the written reason and the fingerprint, and the fresh read here is the read a
    regeneration itself makes (`claim(..., regen=<the issued row>)`). Nothing is written, audited or re-issued; the
    row's own figures are checked first, so a row whose total, due or snapshot disagree is named without any read.

    The fresh read is the claim's own stored days, never the days typed on the screen: the stored total was written
    for those days, and a wider or narrower period would compare two different claims. A row of another customer
    (the branch's customer was changed) or one the read cannot reproduce is reported as not comparable rather than
    compared against something else."""
    ctx.require("costs.read")
    ctx.require("sales.totals")
    if branch not in BRANCHES:
        raise ValidationFailed("الفرع غير معروف")
    org = ctx.org_id
    cid = settings(db, org)[branch]["customer_id"]
    rows = [dict(r) for r in db.all(
        "SELECT id, customer_id, date_from, date_to, total, due, previous_returns, advance, net, invoices, note,"
        " snapshot, created_at, updated_at FROM hikma_claims WHERE org_id=? AND branch=?"
        " ORDER BY date_from, created_at", (org, branch))]
    out = {"branch": branch, "customer_id": cid, "claims": [
        {"id": r["id"], "customer_id": r["customer_id"], "from": r["date_from"], "to": r["date_to"],
         "total": r["total"], "net": r["net"], "advance": r["advance"],
         "previous_returns": r["previous_returns"], "invoices": r["invoices"], "note": r["note"],
         "issued_at": r["created_at"], "corrected_at": r["updated_at"], "figures_agree": _row_figures_agree(r)}
        for r in rows], "compare": None}
    if not date_from or not date_to:
        return out
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        return out
    if d2 < d1 or (d2 - d1).days > _MAX_PERIOD_DAYS:
        return out                 # `claim` itself refuses these, with its own words; a read adds no refusal
    row = saved_claim(db, org, branch, d1.isoformat(), d2.isoformat(), cid)
    if row is None:
        return out
    stored = {"total": row["total"], "due": row["due"], "net": row["net"], "advance": row["advance"],
              "previous_returns": row["previous_returns"], "invoices": row["invoices"]}
    cmp = {"claim_id": row["id"], "from": row["date_from"], "to": row["date_to"], "note": row["note"],
           "issued_at": row["created_at"], "corrected_at": row["updated_at"], "stored": stored,
           "figures_agree": _row_figures_agree(row), "fresh": None, "delta": None, "fields": [],
           "changed": False, "comparable": False, "why": None}
    out["compare"] = cmp
    if row["customer_id"] != cid:
        # the branch's customer was changed after this claim was issued: a regeneration would write today's customer
        # onto the row, so the claim's own days are not read against a different customer's invoices
        cmp["why"] = "customer_changed"
        return out
    try:
        fresh = claim(db, ctx, branch, row["date_from"], row["date_to"], regen=row["id"])
    except (Conflict, ValidationFailed, NotFound) as exc:
        cmp["why"] = getattr(exc, "code", None) or "not_readable"
        return out
    fresh_figures = {"total": fresh["total"], "due": fresh["due"], "net": fresh["net"],
                     "advance": fresh["advance"], "previous_returns": fresh["previous_returns"]["due"],
                     "invoices": fresh["invoices"]}
    cmp["fresh"] = fresh_figures
    cmp["delta"] = fresh_figures["total"] - stored["total"]
    cmp["fields"] = [k for k in stored if stored[k] != fresh_figures[k]]
    cmp["changed"] = fresh_figures["total"] != stored["total"]
    cmp["comparable"] = True
    return out
