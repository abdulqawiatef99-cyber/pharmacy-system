"""A delivery invoice saved as cash by mistake, corrected to credit on the customer's account (owner 14/12/2026:
«حول النقدي اللي مع المندوب لآجل على حساب العميل»).

The case: a customer who always buys on his account was sold a delivery invoice with the payment left on cash.
The program then says a courier holds the invoice's value and the customer's account does not carry it. None of
the three buttons of an open delivery fixes that: one records cash that never came, one only moves the state,
one puts the goods back on the shelf.

What the correction writes, in one transaction, and what it never writes:
- the invoice's cash part becomes credit (the invoice keeps its number, its date, its lines and its total);
- one `credit_sale` row on the customer's account, tied to the invoice (the hospital claim reads these rows);
- the delivery is closed with nothing left with the courier;
- one row in `delivery_credit_corrections`, an audit row with the written reason, a notification to the owner;
- never a stock movement, never a money-account movement.

The drawer, by the state the delivery was in:
- out / delivered: no cash was ever recorded, so no drawer is touched;
- settled by mistake («وصل المبلغ إلى الخزينة» was pressed, the cash never came), the shift that took that cash
  still OPEN: the same amount is taken back out of that shift, so its expected cash is the truth again;
- settled by mistake, that shift already CLOSED: its figures are final (the database refuses to change them) and
  its count already found the cash missing, so the amount sits in that shift's recorded difference. Nothing is
  written to any drawer: taking it out of today's drawer would make today's drawer wrong by the same amount. The
  correction is recorded against the closed shift, so its report and «دوّر على الفرق» say how much of the
  difference is this invoice.
"""
from __future__ import annotations

from ..core import audit, notify
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from . import cash, registers

PERMISSION = "sales.delivery_to_credit"
REASON_MIN = 5
REASON_MAX = 300


def _egp(piasters: int) -> str:
    """Whole piasters as pounds for a sentence, with no float on the way."""
    sign = "-" if piasters < 0 else ""
    whole, part = divmod(abs(piasters), 100)
    return f"{sign}{whole:,}.{part:02d}"


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def _reason(value) -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    if len(text) < REASON_MIN:
        raise ValidationFailed(msg("delivery_credit.reason_required"), code="reason_required")
    return text[:REASON_MAX]


def _wrong_cash(db: Database, org_id: str, sale_id: str) -> list[dict]:
    """What the drawers hold for this invoice as sale cash, per shift (rows that net to zero are left out)."""
    return [dict(r) for r in db.all(
        "SELECT m.shift_id, sum(m.amount) amount, s.status, s.closed_at, s.difference, s.register_id, s.branch_id"
        " FROM cash_movements m JOIN cash_shifts s ON s.id=m.shift_id AND s.org_id=m.org_id"
        " WHERE m.org_id=? AND m.kind='sale' AND m.ref_id=? GROUP BY m.shift_id HAVING sum(m.amount)<>0",
        (org_id, sale_id))]


def state(db: Database, ctx: Context, sale_id: str) -> dict | None:
    """The correction of this invoice, if one was made (shown on the invoice page)."""
    r = db.one("SELECT c.*, u.full_name by_name FROM delivery_credit_corrections c LEFT JOIN users u ON u.id=c.created_by"
               " WHERE c.sale_id=? AND c.org_id=?", (sale_id, ctx.org_id))
    return dict(r) if r else None


def of_shift(db: Database, org_id: str, shift_id: str) -> list[dict]:
    """Deliveries whose cash was recorded in this shift by mistake and corrected after the shift was closed: the
    part of the shift's recorded difference that is no real shortage."""
    return [dict(r) for r in db.all(
        "SELECT c.sale_id, x.sale_no, c.cash_amount, c.created_at, c.reason FROM delivery_credit_corrections c"
        " JOIN sales x ON x.id=c.sale_id AND x.org_id=c.org_id"
        " WHERE c.org_id=? AND c.shift_id=? AND c.drawer='closed_shift' ORDER BY c.created_at", (org_id, shift_id))]


def to_credit(db: Database, ctx: Context, sale_id: str, reason, *, confirm_over_limit: bool = False) -> dict:
    """Correct a delivery invoice from cash to credit on its customer's account. Returns what was done."""
    ctx.require(PERMISSION)
    reason = _reason(reason)
    if not isinstance(confirm_over_limit, bool):
        raise ValidationFailed(msg("delivery_credit.confirm_invalid"))
    with db.transaction():
        s = db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sale_id, ctx.org_id))
        if not s or (ctx.branch_id and s["branch_id"] != ctx.branch_id):
            raise NotFound(msg("sale.invoice_not_found"))
        s = dict(s)
        if db.one("SELECT 1 FROM delivery_credit_corrections WHERE sale_id=? AND org_id=?", (sale_id, ctx.org_id)):
            raise Conflict(msg("delivery_credit.already_done"), code="already_corrected")
        if s["status"] != "completed":
            raise Conflict(msg("delivery_credit.not_completed"), code="not_completed")
        if s["kind"] != "delivery":
            raise Conflict(msg("delivery_credit.not_delivery"), code="not_delivery")
        d = db.one("SELECT * FROM sale_deliveries WHERE sale_id=? AND org_id=?", (sale_id, ctx.org_id))
        if not d or d["status"] not in ("out", "delivered", "settled"):
            raise Conflict(msg("delivery_credit.not_delivery"), code="not_delivery")
        cash_amount = s["paid_cash"]
        if cash_amount <= 0:
            raise Conflict(msg("delivery_credit.no_cash"), code="no_cash_part")
        if not s["customer_id"]:
            raise Conflict(msg("delivery_credit.no_customer"), code="customer_required")
        customer = db.one("SELECT id, name, credit_limit FROM customers WHERE id=? AND org_id=?",
                          (s["customer_id"], ctx.org_id))
        if not customer:
            raise Conflict(msg("delivery_credit.no_customer"), code="customer_required")
        if db.one("SELECT 1 FROM sale_returns WHERE sale_id=? AND org_id=?", (sale_id, ctx.org_id)):
            raise Conflict(msg("delivery_credit.has_return"), code="has_return")
        rows = [dict(r) for r in db.all("SELECT id, amount, exchange_offset FROM sale_payments WHERE sale_id=?"
                                        " AND org_id=? AND method='cash'", (sale_id, ctx.org_id))]
        # one plain cash part, exactly as the invoice says it: anything else is not this mistake
        if len(rows) != 1 or rows[0]["amount"] != cash_amount or rows[0]["exchange_offset"]:
            raise Conflict(msg("delivery_credit.needs_review"), code="needs_review")
        rounding = s["rounding"] or 0
        credit_amount = cash_amount - rounding          # credit is exact: the cash rounding leaves with the cash
        if credit_amount <= 0:
            raise Conflict(msg("delivery_credit.needs_review"), code="needs_review")
        held = _wrong_cash(db, ctx.org_id, sale_id)
        before = d["status"]
        drawer, shift_id, shift_row = "none", None, None
        if before in ("out", "delivered"):
            # the courier still "has" it: the delivery's cash and the invoice's must agree, and no drawer holds any
            if d["cash_due"] != cash_amount or held:
                raise Conflict(msg("delivery_credit.needs_review"), code="needs_review")
        else:
            # settled: exactly this cash, in exactly one shift
            if len(held) != 1 or held[0]["amount"] != cash_amount or d["cash_due"] != cash_amount:
                raise Conflict(msg("delivery_credit.needs_review"), code="needs_review")
            shift_row = held[0]
            shift_id = shift_row["shift_id"]
            drawer = "reversed" if shift_row["status"] == "open" else "closed_shift"
        balance = int(db.one("SELECT coalesce(sum(amount),0) b FROM customer_ledger WHERE org_id=? AND customer_id=?",
                             (ctx.org_id, customer["id"]))["b"])
        over = balance + credit_amount > customer["credit_limit"]
        if over and not confirm_over_limit:
            raise Conflict(msg("delivery_credit.over_limit").format(
                balance=_egp(balance), amount=_egp(credit_amount), limit=_egp(customer["credit_limit"])),
                code="credit_limit_confirm",
                details={"balance": balance, "amount": credit_amount, "limit": customer["credit_limit"]})
        now = _now()
        label = msg("delivery_credit.ledger_note").format(no=s["sale_no"], reason=reason)
        if drawer == "reversed":
            # the drawer rule every drawer write follows: a browser not bound to a till touches no drawer
            registers.require_current(db, ctx, s["branch_id"])
            db.execute("INSERT INTO cash_movements (id, org_id, shift_id, amount, kind, ref_id, note, created_by)"
                       " VALUES (?,?,?,?, 'sale', ?, ?, ?)",
                       (new_id(), ctx.org_id, shift_id, -cash_amount, sale_id,
                        msg("delivery_credit.drawer_note").format(no=s["sale_no"], reason=reason), ctx.user_id))
        sale_shift = s["shift_id"]
        if not sale_shift:
            # sold while no shift was open and never joined one: a credit sale in no shift is in no shift report.
            # It joins the open shift, the way closing a cashless delivery does; with none open it waits for one
            sale_shift = cash.open_shift_id(db, ctx, s["branch_id"]) or cash.require_open_shift(db, ctx, s["branch_id"])
            db.execute("UPDATE sales SET shift_id=? WHERE id=? AND org_id=? AND shift_id IS NULL",
                       (sale_shift, sale_id, ctx.org_id))
        db.execute("UPDATE sales SET paid_cash=0, on_credit=on_credit+?, rounding=0, version=version+1"
                   " WHERE id=? AND org_id=?", (credit_amount, sale_id, ctx.org_id))
        db.execute("UPDATE sale_payments SET method='credit', amount=?, channel_id=NULL WHERE id=? AND org_id=?",
                   (credit_amount, rows[0]["id"], ctx.org_id))
        db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id, note, created_by)"
                   " VALUES (?,?,?,?, 'credit_sale', ?, ?, ?)",
                   (new_id(), ctx.org_id, customer["id"], credit_amount, sale_id, label, ctx.user_id))
        db.execute("UPDATE sale_deliveries SET status='settled', cash_due=0, settled_at=coalesce(settled_at, ?),"
                   " settled_by=coalesce(settled_by, ?), delivered_at=coalesce(delivered_at, ?)"
                   " WHERE sale_id=? AND org_id=?", (now, ctx.user_id, now, sale_id, ctx.org_id))
        db.execute("INSERT INTO delivery_credit_corrections (sale_id, org_id, customer_id, cash_amount, credit_amount,"
                   " rounding, state_before, drawer, shift_id, over_limit, reason, created_by, approved_by, created_at)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sale_id, ctx.org_id, customer["id"], cash_amount, credit_amount, rounding, before, drawer,
                    shift_id, 1 if over else 0, reason, ctx.user_id, ctx.approver_id, now))
        audit.record(db, ctx, "delivery.to_credit", "sale", sale_id,
                     before={"paid_cash": cash_amount, "on_credit": s["on_credit"], "rounding": rounding,
                             "delivery": before, "cash_due": d["cash_due"]},
                     after={"paid_cash": 0, "on_credit": s["on_credit"] + credit_amount, "rounding": 0,
                            "delivery": "settled", "cash_due": 0, "customer_id": customer["id"],
                            "balance_before": balance, "balance_after": balance + credit_amount,
                            "credit_limit": customer["credit_limit"], "over_limit": over,
                            "drawer": drawer, "shift_id": shift_id, "reason": reason})
        if drawer == "closed_shift":
            audit.record(db, ctx, "cash.difference_explained", "cash_shift", shift_id,
                         after={"sale_id": sale_id, "sale_no": s["sale_no"], "amount": cash_amount,
                                "difference": shift_row["difference"], "reason": reason})
        body = msg("delivery_credit.notify_body").format(amount=_egp(credit_amount), reason=reason)
        if drawer == "reversed":
            body += " " + msg("delivery_credit.notify_reversed").format(amount=_egp(cash_amount))
        elif drawer == "closed_shift":
            body += " " + msg("delivery_credit.notify_closed").format(amount=_egp(cash_amount))
        if over:
            body += " " + msg("delivery_credit.notify_over_limit").format(
                balance=_egp(balance + credit_amount), limit=_egp(customer["credit_limit"]))
        notify.emit(db, ctx, "delivery_to_credit", "warning",
                    msg("delivery_credit.notify_title").format(no=s["sale_no"]), body, "sale", sale_id)
    return {"sale_id": sale_id, "sale_no": s["sale_no"], "customer_id": customer["id"],
            "cash_amount": cash_amount, "credit_amount": credit_amount, "state_before": before, "drawer": drawer,
            "shift_id": shift_id, "over_limit": over, "balance": balance + credit_amount}
