"""Unified search (owner: «مهم جدا جدا جدا», review h6): one box in the top bar finds items, customers,
suppliers and sale / purchase invoices by number in one request. Read only. Each group is there only when
the person may see it himself (ctx.can, never an approver's right) and the pharmacy has the tool; every
query filters by org_id and returns at most LIMIT rows. Screens are matched in the browser from its own
permission-gated menu."""
from __future__ import annotations

from ..catalog.normalize import spelling_key, spelling_sql
from ..catalog.search import search as item_search
from ..core import accounts
from ..core.errors import Forbidden
from ..db import Database

LIMIT = 5
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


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
    num = q.translate(_DIGITS)
    if ctx.can("items.read"):
        g["items"] = [{"id": r["id"], "name": r.get("name_ar") or r.get("name_en") or "",
                       "sub": r.get("name_en") if r.get("name_ar") else None}
                      for r in item_search(db, ctx, q, LIMIT)["items"][:LIMIT]]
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
        g["suppliers"] = [dict(r) for r in db.all(
            f"SELECT s.id, s.name, s.phone FROM suppliers s WHERE s.org_id=?"
            f" AND (instr(s.name, ?) > 0 OR coalesce(s.phone,'') = ? OR ({cond})) ORDER BY s.name LIMIT ?",
            (ctx.org_id, q, q, *words, LIMIT))]
    if sales_on and ctx.can("sales.read") and num.isdigit() and len(num) <= 12:
        from ..sales.service import Sales
        # the sales screen's own lookup by number: someone without sales.totals sees only his invoices
        g["sales"] = [{k: r[k] for k in ("id", "sale_no", "status", "total", "customer", "completed_at")}
                      for r in Sales(db).list_sales(ctx, sale_no=int(num))[:LIMIT]]
    if _has_feature(db, ctx, "purchasing") and ctx.can("purchases.read"):
        serial = int(num) if num.isdigit() and len(num) <= 12 else None
        g["purchases"] = [dict(r) for r in db.all(
            "SELECT pi.id, pi.serial_no, pi.invoice_no, pi.invoice_date, pi.status, s.name supplier_name"
            " FROM purchase_invoices pi LEFT JOIN suppliers s ON s.id=pi.supplier_id AND s.org_id=pi.org_id"
            " WHERE pi.org_id=? AND (pi.invoice_no=? OR pi.invoice_no=? OR pi.serial_no=?)"
            " ORDER BY pi.created_at DESC LIMIT ?", (ctx.org_id, q, num, serial, LIMIT))]
    return out
