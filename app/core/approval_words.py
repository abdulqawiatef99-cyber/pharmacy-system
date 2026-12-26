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
from .errors import Conflict, DomainError
from .messages import msg, translate
from .numbers import whole_number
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


def _whole(v) -> int | None:
    """A number of the request the way its address reads it: «٥», " 5" and 5.0 are five there, and so they are here."""
    try:
        return whole_number(v)
    except (TypeError, ValueError):
        return None


class _Refused:
    """One refused request, and the language of the screen that sent it."""
    title = None

    def __init__(self, db, ctx, ids, body, refusal, english):
        self.db, self.ctx, self.ids, self.body, self.refusal, self.english = db, ctx, ids, body, refusal, english

    def words(self, text: str) -> str:
        """The program's own words in the language of the screen."""
        return self.english and translate(text) or text

    def money(self, v) -> str | None:
        if (v := _whole(v)) is None:
            return None
        pounds, piasters = divmod(abs(v), 100)
        return f"{'-' if v < 0 else ''}{pounds:,}.{piasters:02d} ج"

    def typed(self, *names: str) -> str | None:
        """The first of these that he really wrote."""
        return next((v.strip()[:200] for v in map(self.body.get, names) if isinstance(v, str) and v.strip()), None)

    def figure(self, v) -> str:
        """A sum the request is held to; one that says none is told as such, never left out."""
        return self.money(v) or self.words(msg("approval.not_said"))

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
        if i and (n := _whole(qty)) is not None:
            out.append((msg("approval.fact_goods"), qty_words(n, dict(i)), {"item": i["name_en"] or i["name_ar"]}))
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
    back, new = q.body.get("expected_refund"), None               # each address compares its own field with what it finds
    if q.ids["kind"] == "exchange":                              # an exchange gives back only what is left over
        parts, new = q.body.get("expected_refund_due"), q.figure(q.body.get("expected_new_total"))
        back = _sum(parts) if isinstance(parts, list) else None
    return [*q.whose(s),
            (msg("approval.fact_late"), q.words(msg("approval.late", age=age, days=days)) if age > days else None),
            *_goods(q),
            (msg("approval.fact_new_total"), new),
            (msg("approval.fact_refund"), q.figure(back)),
            (msg("approval.fact_reason"), q.typed("reason")),
            *_warnings(q)]


def _as_asked(q, sale, line) -> list:
    """The line the way this request would leave it, for the words alone: the amount, the expiry and the price it asks for, with the
    lots those units would be taken from beside the invoice's other lines of the item. What a chosen lot has not got is a second
    line, at the price the line has already. A request that cannot be carried out keeps the lots of now."""
    from ..sales.service import Sales, store_of, tied_first
    b, sales = q.body, Sales(q.db)
    qty = b["qty_base"] if type(b.get("qty_base")) is int and b["qty_base"] > 0 else line["qty_base"]
    key = b["lot"] if isinstance(b.get("lot"), str) else None if "lot" in b else line["lot_key"]
    item = dict(q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (line["item_id"], q.ctx.org_id)))
    lots = sales._sellable(q.ctx, sale["branch_id"], line["item_id"], store_of(sale))
    mine = [{**line, "qty_base": qty, "lot_key": key, "price_set": b["price"] if "price" in b else line["price_set"]}]
    if key is not None and b.get("rest") is True:
        free = sum(x["qty"] for x in lots if x["batch_key"] == key) - sales._tied_elsewhere(q.ctx, sale["id"], line["item_id"], line["id"]).get(key, 0)
        if 0 < free < qty:
            mine = [{**mine[0], "qty_base": free}, {**line, "id": None, "line_no": 1 << 30, "qty_base": qty - free, "lot_key": None}]
    used, others = {}, [x for x in sale["lines"] if x["item_id"] == line["item_id"] and x["id"] != line["id"]]
    for l in tied_first(sorted([*others, *mine], key=lambda x: x["line_no"])):
        try:
            l["allocations"] = sales._plan(q.ctx, sale, {**l, "price_set": None}, item, used, batches=lots)
        except Conflict:
            pass
    return mine


def _prices_here(q, lines) -> list:
    """A box of these units: its registered price, and the one it is sold at in this invoice."""
    listed, here = set(), set()
    for l in lines:
        own = {a["list_price"] if a["price_source"] == "changed" else a["pack_price"] for a in l["allocations"]} or {l["price_was"]}
        listed |= own
        here |= own if l["price_set"] is None else {l["price_set"] if type(l["price_set"]) is int else None}
    listed, here = (" / ".join(map(q.money, sorted(prices - {None}))) or None for prices in (listed, here))
    return [(msg("approval.fact_price_listed"), listed), (msg("approval.fact_price_here"), here)]


def _lot_here(q, sale, line, key) -> list:
    """The expiry these units are asked to be sold from, and the nearest one, which they would take by themselves."""
    from ..sales.service import Sales, expiry_words
    sales = Sales(q.db)
    taken = sales._tied_elsewhere(q.ctx, sale["id"], line["item_id"], line["id"])
    lots = {b["batch_key"]: expiry_words(b["expiry_date"]) for b in sales._sellable(q.ctx, sale["branch_id"], line["item_id"])
            if b["qty"] > taken.get(b["batch_key"], 0)}
    return [(msg("approval.fact_lot"), lots.get(key) if isinstance(key, str) else None),
            (msg("approval.fact_lot_nearest"), next(iter(lots.values()), None))]


def _chosen_before(q, sale) -> list:
    """At the payment: the lines whose price or expiry he chose himself under a right he has no longer, each with what it is sold at.
    What somebody else chose on the invoice asks for nothing (`Sales.complete`), and is not told. Read from the invoice alone:
    nothing written in the payment changes them."""
    right, out = q.refusal.get("permission"), []
    for l in sale["lines"]:
        if right == "sales.price" and l["price_set"] is not None and l["price_by"] == q.ctx.user_id:
            facts = _prices_here(q, [l])
        elif right == "sales.pick_lot" and l["lot_key"] is not None and l["lot_by"] == q.ctx.user_id:
            facts = _lot_here(q, sale, l, l["lot_key"])
        else:
            continue
        out.append([(*facts[0], {"item": l["item"]["name"]}), facts[1]])
    return [*(fact for line in out[:SHOWN] for fact in line), (msg("approval.fact_more"), len(out) - SHOWN if len(out) > SHOWN else None)]


def _complete(q):
    from ..sales.service import Sales
    s, parts = Sales(q.db).get(q.ctx, q.ids["id"]), q.body.get("payments")      # his own open invoice, by the sale's own rule
    who = s.get("customer") or {}
    credit = _sum(parts, "credit") if isinstance(parts, list) else _whole(q.body.get("on_credit"))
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
    why = {_whole(k): str(v) for k, v in why.items()} if isinstance(why, dict) else {}
    out = []
    for i, f in enumerate(found if isinstance(found, list) else []):
        if f.get("requires") in ("override", "block"):
            out += [(msg("approval.fact_warning"), f.get("message")),
                    (msg("approval.fact_reason"), why.get(i, "")[:200])]
    return out


def _new_line(q):
    """A line he asks to add, with the expiry he chose for it: none of it stands in the invoice yet."""
    from ..sales.service import Sales, qty_words
    s, b = Sales(q.db).get(q.ctx, q.ids["id"]), q.body
    i = q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (str(b.get("item_id")), q.ctx.org_id))
    if not i or i["hidden"] and not q.ctx.can("items.hidden"):
        return []
    packs, units = (_whole(b.get(k)) or 0 for k in ("packs", "units"))
    amount = qty_words(packs * i["pack_size"] + units, dict(i))
    return [(msg("approval.fact_item"), amount, {"item": i["name_en"] or i["name_ar"]}),
            *(_lot_here(q, s, {"id": None, "item_id": i["id"]}, b.get("lot")) if q.refusal.get("permission") == "sales.pick_lot" else ())]


def _discount(q):
    from ..sales.service import Sales, qty_words
    s = Sales(q.db).get(q.ctx, q.ids["id"])
    line = next((l for l in s["lines"] if l["id"] == q.ids.get("line")), None)
    if line:
        more = q.body.get("qty_base")            # more units under a discount already given: the value below is the old quantity's
        asked = more if type(more) is int and more > 0 else line["qty_base"]
        item, right = (msg("approval.fact_item"), qty_words(asked, line["item"]), {"item": line["item"]["name"]}), q.refusal.get("permission")
        if right == "sales.price":
            return [item, *_prices_here(q, _as_asked(q, s, line)), (msg("approval.fact_reason"), q.typed("price_note"))]
        if right == "sales.pick_lot":
            return [item, *_lot_here(q, s, line, q.body.get("lot"))]
        return [item, (msg("approval.fact_before"), q.money(line["gross"]) if asked == line["qty_base"] else None)]
    return [(msg("approval.fact_customer"), (s.get("customer") or {}).get("name")),
            (msg("approval.fact_before"), q.money(s["subtotal"]))]


def _void(q):
    s = q.sale()
    seen = s and q.ctx.can("sales.read") and (s["created_by"] == q.ctx.user_id or q.ctx.can("sales.totals"))
    return [*q.whose(s),
            (msg("approval.fact_total"), q.money(s["total"]) if seen else None),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _old_return(q):
    from ..sales import estock_returns
    chosen, out = q.body.get("lines"), []
    for l in estock_returns.invoice_lines(q.db, q.ctx, q.ids["id"]) if isinstance(chosen, dict) else ():
        if n := _whole(chosen.get(str(l["line_key"]))):
            out.append((msg("approval.fact_goods"), f"{n} وحدة", {"item": l["item"]}))
    return [(msg("approval.fact_old_invoice"), q.ids["id"]), *out[:SHOWN],
            (msg("approval.fact_more"), len(out) - SHOWN if len(out) > SHOWN else None),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _payment(q):
    from ..finance.money import TREASURY_NAME
    c = q.db.one("SELECT name FROM customers WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    return [(msg("approval.fact_customer"), c["name"] if c and q.ctx.can("sales.read") else None),
            (msg("approval.fact_amount"), q.figure(q.body.get("amount"))),
            (msg("approval.fact_to_place"), q.words(TREASURY_NAME) if q.body.get("place") == "treasury" else None)]      # cash that is not for the drawer


def _handover(q):
    if type(q.refusal.get("amount")) is not int or q.refusal.get("permission") != "cash.manage":
        return []                                                # the courier's cash has a box and words of its own
    who = q.db.one("SELECT full_name FROM users WHERE id=?", (q.ctx.user_id,))
    return [(msg("approval.fact_amount"), q.money(q.refusal["amount"])),
            (msg("approval.fact_from"), who["full_name"] if who else None)]


def _drawer(q):
    way = msg("approval.fact_paid_in") if q.body.get("kind") == "deposit" else msg("approval.fact_paid_out")
    return [(way, q.figure(q.body.get("amount"))),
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
    prices = []
    if q.refusal.get("permission") == "items.price":                 # what this PIN opens is the new prices: each is said
        from ..purchasing.service import Purchasing
        new = Purchasing(q.db).prices_that_wait(q.ctx, lines)
        prices = [f for n in new[:SHOWN] for f in ((msg("approval.fact_item"), None, {"item": n["name"]}),
                                                   (msg("approval.fact_price_now"), q.money(n["old"])), (msg("approval.fact_price_new"), q.money(n["new"])))]
        if len(new) > SHOWN:
            prices.append((msg("approval.fact_more"), len(new) - SHOWN))
    return [(msg("approval.fact_supplier"), p["supplier"]),
            (msg("approval.fact_invoice"), p["invoice_no"]),
            (msg("approval.fact_count"), len(lines)),
            (msg("approval.fact_total"), q.money(total)), *prices]


def _item(q):
    from ..sales.service import qty_words
    i = q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (q.ids["id"], q.ctx.org_id))
    if not i or not q.ctx.can("items.read") or i["hidden"] and not q.ctx.can("items.hidden"):
        return []
    new, moved, left = (_whole(q.body.get(k)) for k in ("public_price", "qty_delta", "set_to"))
    change = f"{'-' if moved < 0 else '+'} {qty_words(abs(moved), dict(i))}" if moved else None
    if left is not None:                                             # the balance itself is written: it stands before any difference
        change = q.words(msg("approval.stock_becomes", qty=qty_words(left, dict(i))))
    return [(msg("approval.fact_item"), None, {"item": i["name_en"] or i["name_ar"]}),
            (msg("approval.fact_price_now"), q.money(i["public_price"]) if new is not None else None),
            (msg("approval.fact_price_new"), q.money(new)),
            (msg("approval.fact_change"), change),
            (msg("approval.fact_reason"), q.typed("note", "reason"))]


def _new_item(q):
    name = q.typed("name_en", "name_ar")
    return [(msg("approval.fact_item"), None, {"item": name} if name else {}),
            (msg("approval.fact_price_new"), q.money(q.body.get("public_price")))]


def _place(q, source) -> str:
    """The money place he chose, by the name its own list gives it. Whoever never saw that list knows no account's id."""
    from ..finance import money
    source = str(source or "")
    if source in (money.OUTSIDE, money.DRAWER):
        return q.words(money.source_label(q.db, q.ctx, source))
    try:
        return money.source_label(q.db, q.ctx, money.resolve(q.db, q.ctx, source))
    except DomainError:                                              # a standard one nobody has used yet, or none at all
        return q.words(money.STANDARD_ACCOUNTS[source][1] if source in money.STANDARD_ACCOUNTS else msg("approval.not_said"))


def _named(q, table: str, ref) -> str | None:
    """A supplier or a customer, by the id he sent."""
    r = q.db.one(f"SELECT name FROM {'suppliers' if table == 'suppliers' else 'customers'} WHERE id=? AND org_id=?", (str(ref or ""), q.ctx.org_id))
    return r["name"] if r and q.ctx.can("purchases.read" if table == "suppliers" else "sales.read") else None


def _supplier_pay(q):
    from ..finance import money, reconcile
    b, source = q.body, q.body.get("source")
    paid, cut = _whole(b.get("amount")), _whole(b.get("discount") or 0)
    if b.get("discount_bp") not in (None, ""):                       # a percent of what is settled: the money is what is left of it
        try:
            paid, cut = reconcile.split_payment(settle=_whole(b.get("settle")), percent_bp=_whole(b["discount_bp"]))
        except DomainError:
            paid = cut = None
    elif source in (None, "") and b.get("discount") in (None, "", 0) and b.get("method") in (None, "", "drawer"):      # an older screen
        source = money.DRAWER
    return [(msg("approval.fact_supplier"), _named(q, "suppliers", q.ids["id"])),
            (msg("approval.fact_amount"), q.figure(paid)),
            (msg("approval.fact_cut"), q.money(cut) if cut else None),
            (msg("approval.fact_from_place"), _place(q, source or money.OUTSIDE)),
            (msg("approval.fact_reason"), q.typed("note", "ref"))]


def _transfer(q):
    return [(msg("approval.fact_amount"), q.figure(q.body.get("amount"))),
            (msg("approval.fact_from_place"), _place(q, q.body.get("from"))),
            (msg("approval.fact_to_place"), _place(q, q.body.get("to"))),
            (msg("approval.fact_reason"), q.typed("note"))]


def _owner_money(q):
    from ..finance.money import KINDS
    kind = q.body.get("kind")
    q.title = KINDS[kind] if kind in ("owner_withdrawal", "owner_deposit") else None
    return [(msg("approval.fact_amount"), q.figure(q.body.get("amount"))),
            (msg("approval.fact_to_place") if kind == "owner_deposit" else msg("approval.fact_from_place"), _place(q, q.body.get("account"))),
            (msg("approval.fact_reason"), q.typed("note"))]


def _balance(q):
    """An account whose balance is written by hand: counted, or corrected."""
    left = q.body.get("counted" if q.ids["kind"] == "count" else "correct_balance")
    return [(msg("approval.fact_place"), _place(q, q.ids["id"])),
            (msg("approval.fact_balance"), q.figure(left)),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _to_credit(q):
    s = q.sale()
    seen = s and q.ctx.can("sales.read") and (s["created_by"] == q.ctx.user_id or q.ctx.can("sales.totals"))
    return [*q.whose(s),
            (msg("approval.fact_customer"), _named(q, "customers", s["customer_id"]) if seen else None),
            # exact, as delivery_credit.to_credit writes it: the cash rounding leaves with the cash
            (msg("approval.fact_credit"), q.money(s["paid_cash"] - (s["rounding"] or 0)) if seen else None),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _out_of_stock(q, find, moves=lambda l: True) -> list:
    """Goods that leave the stock, line by line (`find`: a line's item and its units): the first by name; the rest are counted, and so is
    one he may not see. `moves`: does this line take anything at all."""
    from ..sales.service import qty_words
    lines, out, rest = q.body.get("lines"), [], 0
    for l in lines if isinstance(lines, list) else ():
        if not isinstance(l, dict) or not moves(l):
            continue
        i, n = find(l) if len(out) < SHOWN else (None, None)
        if i and n and (not i["hidden"] or q.ctx.can("items.hidden")):
            out.append((msg("approval.fact_goods_out"), qty_words(n, dict(i)), {"item": i["name_en"] or i["name_ar"]}))
        else:
            rest += 1
    return [*out, (msg("approval.fact_more"), rest or None)]


def _supplier_return(q):
    units = lambda l: (_whole(l.get("paid_units")) or 0) + (_whole(l.get("bonus_units")) or 0)      # noqa: E731

    def by_hand(l):
        i, packs = q.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (str(l.get("item_id") or ""), q.ctx.org_id)), _whole(l.get("qty_packs"))
        return i, packs * i["pack_size"] if i and packs is not None else _whole(l.get("qty_base"))

    def of_invoice(l):
        return q.db.one("SELECT i.* FROM purchase_invoice_lines p JOIN items i ON i.id=p.item_id AND i.org_id=p.org_id WHERE p.id=? AND p.invoice_id=?"
                        " AND p.org_id=?", (str(l.get("purchase_line_id") or ""), str(q.body["invoice_id"]), q.ctx.org_id)), units(l)
    return [(msg("approval.fact_supplier"), _named(q, "suppliers", q.body.get("supplier_id"))),
            *(_out_of_stock(q, of_invoice, units) if q.body.get("invoice_id") else _out_of_stock(q, by_hand)),
            (msg("approval.fact_reason"), q.typed("note"))]


def _expired_out(q):
    def lot(l):
        return q.db.one("SELECT i.* FROM batches b JOIN items i ON i.id=b.item_id AND i.org_id=b.org_id WHERE b.id=? AND b.org_id=?",
                        (str(l.get("batch_id") or ""), q.ctx.org_id)), _whole(l.get("qty"))
    return [*_out_of_stock(q, lot), (msg("approval.fact_reason"), q.typed("reason"))]


def _new_expiry(q):
    """The date of a lot is written anew: goods that could not be sold can be, or the other way."""
    from ..purchasing.model import parse_expiry
    from ..sales.service import expiry_words
    b = q.db.one("SELECT b.batch_no, b.expiry_date, i.name_en, i.name_ar, i.hidden FROM batches b JOIN items i ON i.id=b.item_id AND i.org_id=b.org_id"
                 " WHERE b.id=? AND b.item_id=? AND b.org_id=?", (q.ids["batch"], q.ids["id"], q.ctx.org_id))
    if not b or not q.ctx.can("inventory.read") or b["hidden"] and not q.ctx.can("items.hidden"):
        return []
    new = parse_expiry(str(q.body.get("expiry") or "").strip(), compact=True)[0]
    return [(msg("approval.fact_item"), b["batch_no"], {"item": b["name_en"] or b["name_ar"]}),
            (msg("approval.fact_expiry_now"), expiry_words(b["expiry_date"])),
            (msg("approval.fact_expiry_new"), expiry_words(new) if new else q.words(msg("approval.not_said"))),
            (msg("approval.fact_reason"), q.typed("reason"))]


def _customer(q):
    """A customer's own page: his name, and the limit of what he may owe when it is written."""
    cid, new = q.ids.get("id"), _whole(q.body.get("credit_limit"))
    c = q.db.one("SELECT name, credit_limit FROM customers WHERE id=? AND org_id=?", (cid, q.ctx.org_id)) if cid and q.ctx.can("sales.read") else None
    return [(msg("approval.fact_customer"), c["name"] if c else None if cid else q.typed("name")),
            (msg("approval.fact_limit"), q.money(c["credit_limit"]) if c and new is not None else None),
            (msg("approval.fact_limit_new"), q.money(new))]


def _purchase_out(q):
    """An approved purchase is cancelled: its goods leave the stock and its sum the supplier's account."""
    p = q.db.one("SELECT p.*, s.name supplier FROM purchase_invoices p LEFT JOIN suppliers s ON s.id=p.supplier_id AND s.org_id=p.org_id"
                 " WHERE p.id=? AND p.org_id=?", (q.ids["id"], q.ctx.org_id))
    if not p or not q.ctx.can("purchases.read"):
        return []
    n = q.db.one("SELECT count(*) n FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=?", (p["id"], q.ctx.org_id))["n"]
    return [(msg("approval.fact_supplier"), p["supplier"]), (msg("approval.fact_invoice"), p["invoice_no"]),
            (msg("approval.fact_count"), n), (msg("approval.fact_reason"), q.typed("reason"))]


_ID = r"(?P<id>[^/]+)"
ACTIONS = [(re.compile(p), f) for p, f in (
    (rf"(?:GET /api/sales|POST /api/print/receipt)/{_ID}", _open),
    (rf"POST /api/sales/{_ID}/(?P<kind>return|exchange)", _return),
    (rf"POST /api/sales/{_ID}/complete", _complete),
    (rf"POST /api/sales/{_ID}/lines", _new_line),
    (rf"(?:POST|PATCH|PUT) /api/sales/{_ID}/(?:lines|invoice-discount)(?:/(?P<line>[^/]+))?", _discount),
    (rf"POST /api/sales/{_ID}/void", _void),
    (rf"POST /api/estock/sales/{_ID}/return", _old_return),
    (rf"POST /api/customers/{_ID}/payments", _payment),
    (r"POST /api/cash/close", _handover),
    (r"POST /api/cash/movements", _drawer),
    (rf"POST /api/purchases/{_ID}/approve", _purchase),
    (r"POST /api/items", _new_item),
    (rf"(?:PATCH|POST) /api/items/{_ID}(?:/adjust)?", _item),
    (rf"POST /api/items/{_ID}/batches/(?P<batch>[^/]+)/expiry", _new_expiry),
    (rf"POST /api/suppliers/{_ID}/pay", _supplier_pay),
    (r"POST /api/money/transfer", _transfer),
    (r"POST /api/money/owner", _owner_money),
    (rf"POST /api/money/accounts/{_ID}/(?P<kind>count|adjust)", _balance),
    (rf"POST /api/sales/{_ID}/delivery/to-credit", _to_credit),
    (r"POST /api/supplier-returns", _supplier_return),
    (r"POST /api/stock/expired-bulk-zero", _expired_out),
    (rf"(?:POST /api/customers|PATCH /api/customers/{_ID})", _customer),
    (rf"POST /api/purchases/{_ID}/cancel", _purchase_out),
)]
