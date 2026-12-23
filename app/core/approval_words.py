"""What an approval opens, in words: the lines the approval box shows to whoever types his PIN.

The box used to show the address of the request (`/api/sales/<id>/complete`), so the owner put his PIN on something he
could not read (the testers' day at the counter, 23/12/2026). The lines are written by the server, from the very request
it refused and from the database, never by the screen (OWASP Transaction Authorization 1.1 and 2.3). The box stands on
the screen of the person who asked, so a line holds only what he may see already or has just typed: a colleague's
invoice is its number, its seller and its time until it is opened. An action that is not listed here gives no line, and
the box names the right that is asked for, as before.
"""
from __future__ import annotations

import re

from ..db import Database
from .clock import local_date_of, local_today
from .messages import msg, msg_en
from .permissions import Context

SHOWN = 6                                 # goods named one by one; the rest are counted
KINDS = {"fact_sold_at": "at", "fact_goods": "item", "fact_item": "item"}


def describe(db: Database, ctx: Context, method: str, path: str, body, refusal: dict, *, english: bool = False) -> dict:
    """{"facts": [{"label", "value"}], "title"?: str} for the refused request, or {} when it has no words here. An item's
    name goes as "item" and a stored moment as "at": the screen writes them the way it writes every name and hour."""
    for pattern, tell in ACTIONS:
        ids = pattern.fullmatch(f"{method} {path}")
        if ids:
            q = _Refused(db, ctx, ids.groupdict(), body if isinstance(body, dict) else {}, refusal, english)
            facts = [{"label": q.say(f"approval.{key}"), KINDS.get(key, "value"): v if isinstance(v, str) else str(v), **more}
                     for key, v, more in ((*f, {})[:3] for f in tell(q)) if v not in (None, "")]
            return {**({"title": q.say(q.title)} if q.title else {}), "facts": facts} if facts else {}
    return {}


class _Refused:
    """One refused request, and the language of the screen that sent it."""
    title = None

    def __init__(self, db, ctx, ids, body, refusal, english):
        self.db, self.ctx, self.ids, self.body, self.refusal = db, ctx, ids, body, refusal
        self.say, self.pound = (msg_en, "EGP") if english else (msg, "ج")

    def money(self, v) -> str | None:
        if type(v) is not int:
            return None
        pounds, piasters = divmod(abs(v), 100)
        return f"{'-' if v < 0 else ''}{pounds:,}.{piasters:02d} {self.pound}"

    def typed(self, *names: str) -> str | None:
        """The first of these that he really wrote."""
        return next((v.strip()[:200] for v in map(self.body.get, names) if isinstance(v, str) and v.strip()), None)

    def sale(self):
        return self.db.one("SELECT s.*, u.full_name seller FROM sales s LEFT JOIN users u ON u.id=s.created_by"
                           " WHERE s.id=? AND s.org_id=?", (self.ids["id"], self.ctx.org_id))

    def whose(self, s) -> list:
        """An invoice the way the searches show a colleague's: its number, who sold it and when, nothing more."""
        if not s or not s["completed_at"] or not self.ctx.can("sales.read"):
            return []
        return [("fact_invoice", s["sale_no"]), ("fact_seller", s["seller"] if s["created_by"] != self.ctx.user_id else None),
                ("fact_sold_at", s["completed_at"])]


def _open(q):
    s = q.sale()
    if s and s["created_by"] != q.ctx.user_id:
        q.title = "approval.open_colleague"
    return q.whose(s)


def _goods(q) -> list:
    """The items of the lines he chose, by the ids he sent: whoever never opened the invoice knows none of them."""
    from ..sales.service import qty_words
    lines, out = q.body.get("lines"), []
    if not isinstance(lines, dict):
        return out
    for line_id, qty in list(lines.items())[:SHOWN]:
        i = q.db.one("SELECT i.name_en, i.name_ar, i.pack_size, i.base_unit_name, i.pack_unit_name FROM sale_lines l"
                     " JOIN items i ON i.id=l.item_id WHERE l.id=? AND l.sale_id=? AND l.org_id=?",
                     (line_id, q.ids["id"], q.ctx.org_id))
        if i and str(qty).isdecimal():
            out.append(("fact_goods", i["name_en"] or i["name_ar"], {"value": qty_words(int(qty), dict(i))}))
    return out + ([("fact_more", len(lines) - SHOWN)] if out and len(lines) > SHOWN else [])


def _return(q):
    from ..sales.service import return_window_days
    s, body = q.sale(), q.body
    if not s or not s["completed_at"]:
        return []
    days, age = return_window_days(q.db, q.ctx.org_id), (local_today() - local_date_of(s["completed_at"])).days
    parts = body.get("expected_refund_due")                      # an exchange gives back only what is left over
    back = _sum(parts) if isinstance(parts, list) else body.get("expected_refund")
    return [*q.whose(s), ("fact_late", q.say("approval.late", age=age, days=days) if age > days else None), *_goods(q),
            ("fact_new_total", q.money(body.get("expected_new_total"))), ("fact_refund", q.money(back)),
            ("fact_reason", q.typed("reason")), *_warnings(q)]


def _sum(parts, method: str | None = None) -> int:
    return sum(p["amount"] for p in parts if isinstance(p, dict) and type(p.get("amount")) is int
               and method in (None, p.get("method")))


def _complete(q):
    from ..sales.service import Sales
    s, body = Sales(q.db).get(q.ctx, q.ids["id"]), q.body        # his own open invoice, by the sale's own rule
    who, parts = s.get("customer") or {}, body.get("payments")
    credit = _sum(parts, "credit") if isinstance(parts, list) else body.get("on_credit")
    out = [("fact_customer", who.get("name")), ("fact_total", q.money(s["total"]))]
    if who and type(credit) is int and credit:
        out += [("fact_credit", q.money(credit)), ("fact_owes_now", q.money(who["balance"])),
                ("fact_owes_after", q.money(who["balance"] + credit)), ("fact_limit", q.money(who["credit_limit"]))]
    return out + _warnings(q) + [("fact_reason", q.typed("cost_reason", "credit_only_reason"))]


def _warnings(q) -> list:
    """The safety warnings the refusal carries, each with the reason he wrote for it."""
    found, why = q.refusal.get("findings"), q.body.get("safety_decisions")
    out = []
    for i, f in enumerate(found if isinstance(found, list) else []):
        if f.get("requires") in ("override", "block"):
            reason = why.get(str(i)) if isinstance(why, dict) else None
            out += [("fact_warning", f.get("message")), ("fact_reason", reason[:200] if isinstance(reason, str) else None)]
    return out


def _discount(q):
    from ..sales.service import Sales
    s = Sales(q.db).get(q.ctx, q.ids["id"])
    line = next((l for l in s["lines"] if l["id"] == q.ids.get("line")), None)
    if line:
        return [("fact_item", line["item"]["name"]), ("fact_before", q.money(line["gross"]))]
    return [("fact_customer", (s.get("customer") or {}).get("name")), ("fact_before", q.money(s["subtotal"]))]


def _void(q):
    s = q.sale()
    seen = s and (s["created_by"] == q.ctx.user_id or q.ctx.can("sales.totals"))
    return [*q.whose(s), ("fact_total", q.money(s["total"]) if seen else None), ("fact_reason", q.typed("reason"))]


def _old_return(q):
    from ..sales import estock_returns
    chosen, out = q.body.get("lines"), []
    for l in estock_returns.invoice_lines(q.db, q.ctx, q.ids["id"]) if isinstance(chosen, dict) else ():
        n = str(chosen.get(str(l["line_key"]), ""))
        if n.isdecimal() and int(n) and len(out) < SHOWN:
            out.append(("fact_goods", l["item"], {"value": f"{int(n)} وحدة"}))
    return [("fact_old_invoice", q.ids["id"]), *out, ("fact_reason", q.typed("reason"))]


def _payment(q):
    c = q.db.one("SELECT name FROM customers WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    return [("fact_customer", c["name"] if c and q.ctx.can("sales.read") else None),
            ("fact_amount", q.money(q.body.get("amount")))]


def _handover(q):
    if type(q.refusal.get("amount")) is not int or q.refusal.get("permission") != "cash.manage":
        return []                                                # the courier's cash has a box and words of its own
    who = q.db.one("SELECT full_name FROM users WHERE id=?", (q.ctx.user_id,))
    return [("fact_amount", q.money(q.refusal["amount"])), ("fact_from", who["full_name"] if who else None)]


def _drawer(q):
    return [("fact_amount", q.money(q.body.get("amount"))), ("fact_reason", q.typed("note"))]


def _purchase(q):
    from ..purchasing.validation import computed_total
    p = q.db.one("SELECT p.*, s.name supplier FROM purchase_invoices p LEFT JOIN suppliers s ON s.id=p.supplier_id"
                 " AND s.org_id=p.org_id WHERE p.id=? AND p.org_id=?", (q.ids["id"], q.ctx.org_id))
    if not p or p["status"] != "draft" or not q.ctx.can("purchases.read"):     # a draft's total is read by who enters it (M-039)
        return []
    lines = [dict(l) for l in q.db.all("SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=?",
                                       (p["id"], q.ctx.org_id))]
    total = p["declared_total"] if p["declared_total"] is not None else computed_total(dict(p), lines)
    return [("fact_supplier", p["supplier"]), ("fact_invoice", p["invoice_no"]), ("fact_count", len(lines)),
            ("fact_total", q.money(total))]


def _item(q):
    from ..sales.service import qty_words
    i = q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    if not i or not q.ctx.can("items.read") or i["hidden"] and not q.ctx.can("items.hidden"):
        return []
    new, moved = q.body.get("public_price"), q.body.get("qty_delta")
    return [("fact_item", i["name_en"] or i["name_ar"]), ("fact_price_now", q.money(i["public_price"]) if type(new) is int else None),
            ("fact_price_new", q.money(new)),
            ("fact_change", f"{'-' if moved < 0 else '+'} {qty_words(abs(moved), dict(i))}" if type(moved) is int and moved else None),
            ("fact_reason", q.typed("note", "reason"))]


def _new_item(q):
    return [("fact_item", q.typed("name_en", "name_ar")), ("fact_price_new", q.money(q.body.get("public_price")))]


_ID = r"(?P<id>[^/]+)"
ACTIONS = [(re.compile(p), f) for p, f in (
    (rf"(?:GET /api/sales|POST /api/print/receipt)/{_ID}", _open),
    (rf"POST /api/sales/{_ID}/(?:return|exchange)", _return),
    (rf"POST /api/sales/{_ID}/complete", _complete),
    (rf"(?:POST|PATCH|PUT) /api/sales/{_ID}/(?:lines|invoice-discount)(?:/(?P<line>[^/]+))?", _discount),
    (rf"POST /api/sales/{_ID}/void", _void),
    (rf"POST /api/estock/sales/{_ID}/return", _old_return),
    (rf"POST /api/customers/{_ID}/payments", _payment),
    (r"POST /api/cash/close", _handover),
    (r"POST /api/cash/movements", _drawer),
    (rf"POST /api/purchases/{_ID}/approve", _purchase),
    (r"POST /api/items", _new_item),
    (rf"(?:PATCH|POST) /api/items/{_ID}(?:/adjust)?", _item),
)]
