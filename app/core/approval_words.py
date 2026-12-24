"""What an approval opens, in words: the lines the approval box shows to whoever types his PIN.

The box used to show the address of the request (`/api/sales/<id>/complete`), so the owner put his PIN on something he
could not read (the testers' day at the counter, 23/12/2026). The lines are written by the server, from the very request
it refused and from the database, never by the screen (OWASP Transaction Authorization 1.1 and 2.3). The box stands on
the screen of the person who asked, so a line holds only what he may see already or has just typed: a colleague's
invoice is its number, its seller and its time until it is opened. An action that is not listed here gives no line, and
the box names the right that is asked for, as before.

A fact is (label, value) or (label, value, {"item": a name} or {"at": a stored moment}): the screen writes a name and an
hour the way it writes every other one. A fact with nothing in it is left out.
"""
from __future__ import annotations

import re

from ..db import Database
from .clock import local_date_of, local_today
from .messages import msg, translate
from .permissions import Context

SHOWN = 6                                 # goods named one by one; the rest are counted


def describe(db: Database, ctx: Context, method: str, path: str, body, refusal: dict, *, english: bool = False) -> dict:
    """{"facts": [{"label", "value"?, "item"?, "at"?}], "title"?} for the refused request; {} when it has no words here."""
    for pattern, tell in ACTIONS:
        ids = pattern.fullmatch(f"{method} {path}")
        if ids:
            q = _Refused(db, ctx, ids.groupdict(), body if isinstance(body, dict) else {}, refusal, english)
            facts = [{"label": q.words(label), **more, **({} if value in (None, "") else {"value": str(value)})}
                     for label, value, more in ((*fact, {})[:3] for fact in tell(q)) if more or value not in (None, "")]
            return {**({"title": q.words(q.title)} if q.title else {}), "facts": facts} if facts else {}
    return {}


class _Refused:
    """One refused request, and the language of the screen that sent it."""
    title = None

    def __init__(self, db, ctx, ids, body, refusal, english):
        self.db, self.ctx, self.ids, self.body, self.refusal, self.english = db, ctx, ids, body, refusal, english

    def words(self, text: str) -> str:
        """The program's own words in the language of the screen."""
        return self.english and translate(text) or text

    def money(self, v) -> str | None:
        if type(v) is not int:
            return None
        pounds, piasters = divmod(abs(v), 100)
        return f"{'-' if v < 0 else ''}{pounds:,}.{piasters:02d} ج"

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
        seller = s["seller"] if s["created_by"] != self.ctx.user_id else None
        return [(msg("approval.fact_invoice"), s["sale_no"]),
                (msg("approval.fact_seller"), seller),
                (msg("approval.fact_sold_at"), None, {"at": s["completed_at"]})]


def _sum(parts, method: str | None = None) -> int:
    return sum(p["amount"] for p in parts if isinstance(p, dict) and type(p.get("amount")) is int
               and method in (None, p.get("method")))


def _open(q):
    s = q.sale()
    if s and s["created_by"] != q.ctx.user_id:
        q.title = msg("approval.open_colleague")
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
            out.append((msg("approval.fact_goods"), qty_words(int(qty), dict(i)), {"item": i["name_en"] or i["name_ar"]}))
    if out and len(lines) > SHOWN:
        out.append((msg("approval.fact_more"), len(lines) - SHOWN))
    return out


def _return(q):
    """A return, or a return with its replacement: whose invoice, what comes back, what is paid."""
    from ..sales.service import return_window_days
    s = q.sale()
    if not s or not s["completed_at"]:
        return []
    days, age = return_window_days(q.db, q.ctx.org_id), (local_today() - local_date_of(s["completed_at"])).days
    parts = q.body.get("expected_refund_due")                    # an exchange gives back only what is left over
    back = _sum(parts) if isinstance(parts, list) else q.body.get("expected_refund")
    return [*q.whose(s),
            (msg("approval.fact_late"), q.words(msg("approval.late", age=age, days=days)) if age > days else None),
            *_goods(q),
            (msg("approval.fact_new_total"), q.money(q.body.get("expected_new_total"))),
            (msg("approval.fact_refund"), q.money(back)),
            (msg("approval.fact_reason"), q.typed("reason")),
            *_warnings(q)]


def _prices_here(q, line) -> list:
    """A box of this line: its registered price, and the one it is sold at in this invoice (what the request asks for, or what the
    line has already when it asks for more units of it or is being paid)."""
    listed = {a["pack_price"] if line["price_set"] is None else a["list_price"] for a in line["allocations"]} - {None}
    listed = " / ".join(map(q.money, sorted(listed))) or q.money(line["price_was"])
    here = q.body["price"] if "price" in q.body else line["price_set"]
    return [(msg("approval.fact_price_listed"), listed), (msg("approval.fact_price_here"), listed if here is None else q.money(here))]


def _lot_here(q, sale, line) -> list:
    """The expiry this line is asked to be sold from, and the nearest one, which it would take by itself."""
    from ..sales.service import Sales, expiry_words
    key = q.body["lot"] if "lot" in q.body else line["lot_key"]
    lots = {b["batch_key"]: expiry_words(b["expiry_date"]) for b in Sales(q.db)._sellable(q.ctx, sale["branch_id"], line["item_id"])}
    return [(msg("approval.fact_lot"), lots.get(key) if isinstance(key, str) else None),
            (msg("approval.fact_lot_nearest"), next(iter(lots.values()), None))]


def _chosen_before(q, sale) -> list:
    """At the payment: the lines whose price or expiry he chose under a right he has no longer, each with what it is sold at."""
    right, out = q.refusal.get("permission"), []
    for l in sale["lines"]:
        if right == "sales.price" and l["price_set"] is not None:
            facts = _prices_here(q, l)
        elif right == "sales.pick_lot" and l["lot_key"] is not None:
            facts = _lot_here(q, sale, l)
        else:
            continue
        out += [(*facts[0], {"item": l["item"]["name"]}), facts[1]]
    return out[:2 * SHOWN]


def _complete(q):
    from ..sales.service import Sales
    s, parts = Sales(q.db).get(q.ctx, q.ids["id"]), q.body.get("payments")      # his own open invoice, by the sale's own rule
    who = s.get("customer") or {}
    credit = _sum(parts, "credit") if isinstance(parts, list) else q.body.get("on_credit")
    account = [] if not who or type(credit) is not int or not credit else [
        (msg("approval.fact_credit"), q.money(credit)),
        (msg("approval.fact_owes_now"), q.money(who["balance"])),
        (msg("approval.fact_owes_after"), q.money(who["balance"] + credit)),
        (msg("approval.fact_limit"), q.money(who["credit_limit"]))]
    return [(msg("approval.fact_customer"), who.get("name")),
            (msg("approval.fact_total"), q.money(s["total"])),
            *_chosen_before(q, s), *account, *_warnings(q),
            (msg("approval.fact_reason"), q.typed("cost_reason", "credit_only_reason"))]


def _warnings(q) -> list:
    """The safety warnings the refusal carries, each with the reason he wrote for it."""
    found, why = q.refusal.get("findings"), q.body.get("safety_decisions")
    out = []
    for i, f in enumerate(found if isinstance(found, list) else []):
        if f.get("requires") in ("override", "block"):
            reason = why.get(str(i)) if isinstance(why, dict) else None
            out += [(msg("approval.fact_warning"), f.get("message")),
                    (msg("approval.fact_reason"), reason[:200] if isinstance(reason, str) else None)]
    return out


def _discount(q):
    from ..sales.service import Sales, qty_words
    s = Sales(q.db).get(q.ctx, q.ids["id"])
    line = next((l for l in s["lines"] if l["id"] == q.ids.get("line")), None)
    if line:
        more = q.body.get("qty_base")            # more units under a discount already given: the value below is the old quantity's
        asked = more if type(more) is int and more > 0 else line["qty_base"]
        item, right = (msg("approval.fact_item"), qty_words(asked, line["item"]), {"item": line["item"]["name"]}), q.refusal.get("permission")
        if right == "sales.price":
            return [item, *_prices_here(q, line), (msg("approval.fact_reason"), q.typed("price_note"))]
        if right == "sales.pick_lot":
            return [item, *_lot_here(q, s, line)]
        return [item, (msg("approval.fact_before"), q.money(line["gross"]) if asked == line["qty_base"] else None)]
    return [(msg("approval.fact_customer"), (s.get("customer") or {}).get("name")),
            (msg("approval.fact_before"), q.money(s["subtotal"]))]


def _void(q):
    s = q.sale()
    seen = s and (s["created_by"] == q.ctx.user_id or q.ctx.can("sales.totals"))
    return [*q.whose(s),
            (msg("approval.fact_total"), q.money(s["total"]) if seen else None),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _old_return(q):
    from ..sales import estock_returns
    chosen, out = q.body.get("lines"), []
    for l in estock_returns.invoice_lines(q.db, q.ctx, q.ids["id"]) if isinstance(chosen, dict) else ():
        n = str(chosen.get(str(l["line_key"]), ""))
        if n.isdecimal() and int(n) and len(out) < SHOWN:
            out.append((msg("approval.fact_goods"), f"{int(n)} وحدة", {"item": l["item"]}))
    return [(msg("approval.fact_old_invoice"), q.ids["id"]), *out,
            (msg("approval.fact_reason"), q.typed("reason"))]


def _payment(q):
    c = q.db.one("SELECT name FROM customers WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    return [(msg("approval.fact_customer"), c["name"] if c and q.ctx.can("sales.read") else None),
            (msg("approval.fact_amount"), q.money(q.body.get("amount")))]


def _handover(q):
    if type(q.refusal.get("amount")) is not int or q.refusal.get("permission") != "cash.manage":
        return []                                                # the courier's cash has a box and words of its own
    who = q.db.one("SELECT full_name FROM users WHERE id=?", (q.ctx.user_id,))
    return [(msg("approval.fact_amount"), q.money(q.refusal["amount"])),
            (msg("approval.fact_from"), who["full_name"] if who else None)]


def _drawer(q):
    return [(msg("approval.fact_amount"), q.money(q.body.get("amount"))),
            (msg("approval.fact_reason"), q.typed("note"))]


def _purchase(q):
    from ..purchasing.validation import computed_total
    p = q.db.one("SELECT p.*, s.name supplier FROM purchase_invoices p LEFT JOIN suppliers s ON s.id=p.supplier_id"
                 " AND s.org_id=p.org_id WHERE p.id=? AND p.org_id=?", (q.ids["id"], q.ctx.org_id))
    if not p or p["status"] != "draft" or not q.ctx.can("purchases.read"):     # a draft's total is read by who enters it (M-039)
        return []
    lines = [dict(l) for l in q.db.all("SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=?",
                                       (p["id"], q.ctx.org_id))]
    total = p["declared_total"] if p["declared_total"] is not None else computed_total(dict(p), lines)
    return [(msg("approval.fact_supplier"), p["supplier"]),
            (msg("approval.fact_invoice"), p["invoice_no"]),
            (msg("approval.fact_count"), len(lines)),
            (msg("approval.fact_total"), q.money(total))]


def _item(q):
    from ..sales.service import qty_words
    i = q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    if not i or not q.ctx.can("items.read") or i["hidden"] and not q.ctx.can("items.hidden"):
        return []
    new, moved = q.body.get("public_price"), q.body.get("qty_delta")
    return [(msg("approval.fact_item"), None, {"item": i["name_en"] or i["name_ar"]}),
            (msg("approval.fact_price_now"), q.money(i["public_price"]) if type(new) is int else None),
            (msg("approval.fact_price_new"), q.money(new)),
            (msg("approval.fact_change"),
             f"{'-' if moved < 0 else '+'} {qty_words(abs(moved), dict(i))}" if type(moved) is int and moved else None),
            (msg("approval.fact_reason"), q.typed("note", "reason"))]


def _new_item(q):
    name = q.typed("name_en", "name_ar")
    return [(msg("approval.fact_item"), None, {"item": name} if name else {}),
            (msg("approval.fact_price_new"), q.money(q.body.get("public_price")))]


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
