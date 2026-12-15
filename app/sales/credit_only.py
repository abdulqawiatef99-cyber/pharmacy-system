"""A customer marked «آجل فقط» (owner 14/12/2026): he always buys on his account.

The case this closes: a hospital customer's delivery invoice was saved as cash with the courier, because the sale
screen starts every invoice on cash and nothing tied the customer to credit. With the mark:
- the sale screen puts his invoice on credit by itself;
- the server refuses any other fresh payment (cash, card, wallet) with one sentence that says what to do;
- the rare real exception passes only with the permission below (the owner and a manager by default, or their
  PIN on the till) and a written reason, and the owner is told every time;
- his credit sale needs no `sales.credit` from the seller: the mark is the owner's standing decision for that
  customer, as a contract is. The credit limit still applies.
The mark is off for every customer until the owner or a manager sets it.
"""
from __future__ import annotations

from ..core.errors import Conflict
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database

PERMISSION = "customers.credit_only"
REASON_MIN = 5
REASON_MAX = 300


def is_marked(db: Database, org_id: str, customer_id: str | None) -> bool:
    if not customer_id:
        return False
    r = db.one("SELECT credit_only FROM customers WHERE id=? AND org_id=?", (customer_id, org_id))
    return bool(r and r["credit_only"])


def check(db: Database, ctx: Context, customer_id: str | None, fresh_payments: list[dict], reason) -> dict | None:
    """Refuse a fresh payment that is not credit for a credit-only customer. Returns None when there is nothing
    to refuse, or the accepted exception {"amount", "reason"} for the audit row and the owner's notification.
    Called before anything is written, and again under the posting lock."""
    other = sum(p["amount"] for p in fresh_payments if p["method"] != "credit")
    if not other or not is_marked(db, ctx.org_id, customer_id):
        return None
    text = " ".join(reason.split()) if isinstance(reason, str) else ""
    if len(text) < REASON_MIN:
        raise Conflict(msg("credit_only.refused"), code="credit_only_customer",
                       details={"amount": other, "permission": PERMISSION})
    ctx.require(PERMISSION)        # the holder himself, or the owner's / a manager's PIN on this request
    return {"amount": other, "reason": text[:REASON_MAX]}
