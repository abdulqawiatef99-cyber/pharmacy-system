"""Unified search (owner: «مهم جدا جدا جدا», review h6): one box in the top bar finds items, customers,
suppliers, sale / purchase invoices by number and returns to suppliers (by number, or by an item that went
back on one) in one request. Read only. Each group is there only when the person may see it himself
(ctx.can, never an approver's right) and, where the pharmacy's tool gates the screen, the pharmacy has it;
every query filters by org_id and returns at most LIMIT rows. Screens are matched in the browser from its
own permission-gated menu."""
from __future__ import annotations

from ..catalog.normalize import letters_sql, normalize_text, spelling_key, spelling_sql
from ..catalog.search import search as item_search
from ..core import accounts
from ..core.errors import Forbidden
from ..core.numbers import normalize_digits
from ..db import Database

LIMIT = 5
# for someone who may see purchases, every matching item is matched against the returns below, so the item search
# runs wide and the box shows the first LIMIT of them (Codex P2: matching only the five on screen lost a return
# whose item ranked sixth). Without purchases.read nothing reads past the five, so the query stays narrow.
ITEM_MATCH_CAP = 500
def _number(num: str) -> int | None:
    """The query as one of our own numbers (sale, purchase, return), or None when it is not one. ASCII digits
    only: "²" is a digit to str.isdigit but not to int(), and it used to reach int() as a 500."""
    return int(num) if num.isascii() and num.isdigit() and len(num) <= 12 else None


def _has_feature(db: Database, ctx, feature: str) -> bool:
    try:
        accounts.require_feature(db, ctx, feature)
        return True
    except Forbidden:
        return False


def search(db: Database, ctx, q: str) -> dict:
    q = str(q or "").strip()[:100]
    if not any(ctx.can(p) for p in ("items.read", "sales.read", "suppliers.read", "purchases.read")):
        # nothing here he may see: refused, like every other data route (the screens still match in the browser)
        raise Forbidden("ليس لديك صلاحية البحث في البيانات", code="forbidden")
    out: dict = {"q": q, "groups": {}}
    if not q:
        return out
    g = out["groups"]
    num = normalize_digits(q)        # one digit table on the server (app/core/numbers.py), not a copy
    matched_items: list = []
    if ctx.can("items.read"):
        # the wide match exists only for the returns block below: without purchases.read nothing reads past the
        # five on screen, so the box keeps the plain LIMIT query it always ran (this screen is the one the owner
        # complained about for speed, and it runs on every keystroke)
        wide = ctx.can("purchases.read")
        matched_items = item_search(db, ctx, q, ITEM_MATCH_CAP if wide else LIMIT)["items"]
        if wide:
            out["item_cap_hit"] = len(matched_items) >= ITEM_MATCH_CAP         # the box says so, not silently
        g["items"] = [{"id": r["id"], "name": r.get("name_ar") or r.get("name_en") or "",
                       "sub": r.get("name_en") if r.get("name_ar") else None}
                      for r in matched_items[:LIMIT]]
    sales_on = _has_feature(db, ctx, "sales")
    if sales_on and ctx.can("sales.read"):           # the customers screen asks for the same right
        from ..sales import customers as cu
        where, wp, rank, rp = cu.search_clause(q)
        g["customers"] = [dict(r) for r in db.all(
            f"SELECT c.id, c.name, c.phone FROM customers c WHERE c.org_id=? AND ({where})"
            f" ORDER BY {rank}, c.name LIMIT ?", (ctx.org_id, *wp, *rp, LIMIT))]
    if ctx.can("suppliers.read"):
        words = spelling_key(q).split()
        cond = " AND ".join([f"instr({spelling_sql('s.name')}, ?) > 0"] * len(words)) or "0"
        # whom he named first (each word typed begins a word of the name), then who only holds those letters: by the alphabet alone
        # Enter opened another supplier, and past LIMIT of them the one he named was not in the box at all
        typed = normalize_text(q).split()
        named = " AND ".join([f"instr(' '||{letters_sql('s.name')}, ?) > 0"] * len(typed)) or "0"
        g["suppliers"] = [dict(r) for r in db.all(
            f"SELECT s.id, s.name, s.phone FROM suppliers s WHERE s.org_id=?"
            f" AND (instr(s.name, ?) > 0 OR coalesce(s.phone,'') = ? OR ({cond})) ORDER BY ({named}) DESC, s.name LIMIT ?",
            (ctx.org_id, q, q, *words, *[" " + w for w in typed], LIMIT))]
    number = _number(num)
    if sales_on and ctx.can("sales.read") and number is not None:
        from ..sales.service import Sales
        # the sales screen's own lookup by number: someone without sales.totals sees only his invoices
        g["sales"] = [{k: r[k] for k in ("id", "sale_no", "status", "total", "customer", "completed_at")}
                      for r in Sales(db).list_sales(ctx, sale_no=number)[:LIMIT]]
    if _has_feature(db, ctx, "purchasing") and ctx.can("purchases.read"):
        g["purchases"] = [dict(r) for r in db.all(
            "SELECT pi.id, pi.serial_no, pi.invoice_no, pi.invoice_date, pi.status, s.name supplier_name"
            " FROM purchase_invoices pi LEFT JOIN suppliers s ON s.id=pi.supplier_id AND s.org_id=pi.org_id"
            " WHERE pi.org_id=? AND (pi.invoice_no=? OR pi.invoice_no=? OR pi.serial_no=?)"
            " ORDER BY pi.created_at DESC LIMIT ?", (ctx.org_id, q, num, number, LIMIT))]
    if ctx.can("purchases.read"):
        # Idea 43: the returns to suppliers are found too, by their number or by an item that went back on one.
        # The item ids are the ones this same query just found, so one query finds the item and the returns that
        # took it (the group is absent without items.read: no item names to match, the number still works).
        # No permission on the purchasing tool: its screen and route are not behind one either, so the box shows
        # exactly the returns the person can open. No value on the row: a return's money is for who may see
        # costs, and a search box is not the place to hand it to anyone else.
        conds, params = [], []
        if number is not None:
            conds.append("r.return_no=?")
            params.append(number)
        ids = [i["id"] for i in matched_items]
        if ids:
            # r.id IN (...) lets SQLite run the lines lookup once and then the returns; a correlated EXISTS is
            # planned as a scan of the lines table per return, which was 10.5 s at 10,000 returns (Codex P1)
            conds.append("r.id IN (SELECT l.return_id FROM supplier_return_lines l"
                         f" WHERE l.item_id IN ({','.join('?' * len(ids))}))")
            params.extend(ids)
        if conds:
            rows = [dict(r) for r in db.all(
                "SELECT r.id, r.return_no, r.created_at, s.name supplier,"
                " (SELECT count(*) FROM supplier_return_lines l2 WHERE l2.return_id=r.id) lines"
                " FROM supplier_returns r LEFT JOIN suppliers s ON s.id=r.supplier_id AND s.org_id=r.org_id"
                f" WHERE r.org_id=? AND ({' OR '.join(conds)}) ORDER BY r.created_at DESC, r.id DESC LIMIT ?",
                (ctx.org_id, *params, LIMIT))]
            if ids and rows:
                # why this return is here when the item that matched it is not one of the five on screen (P3):
                # the name of the matching item, one row per return
                back = {r["return_id"]: r["item"] for r in db.all(
                    "SELECT l.return_id, coalesce(i.name_ar, i.name_en) item FROM supplier_return_lines l"
                    " JOIN supplier_returns h ON h.id=l.return_id"
                    " JOIN items i ON i.id=l.item_id AND i.org_id=h.org_id"
                    f" WHERE h.org_id=? AND l.return_id IN ({','.join('?' * len(rows))})"
                    f" AND l.item_id IN ({','.join('?' * len(ids))}) ORDER BY l.return_id, l.id",
                    (ctx.org_id, *[r["id"] for r in rows], *ids))}
                for r in rows:
                    r["item"] = back.get(r["id"])
            g["supplier_returns"] = rows
    return out
