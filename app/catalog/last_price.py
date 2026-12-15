"""Last known price of an item that has run out (owner 15/12/2026): the sale screen shows «آخر سعر: X ج» instead
of «—ج» for an item with no stock, with the date it was last bought or sold when that is known.

Read only. The price is, in order: the item's own registered public price; else the public price on its last
approved purchase invoice line; else the pack price it last sold at on a completed sale. None of them: no price
(the screen says «مفيش سعر متسجل»). Prices are integer piastres per pack. Every query filters by org_id."""
from __future__ import annotations

from ..db import Database

_BOUGHT = ("SELECT coalesce(p.invoice_date, substr(p.approved_at,1,10)) d, l.public_price"
           " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
           " WHERE l.org_id=? AND l.item_id=? AND p.status='approved'{price}"
           " ORDER BY d DESC, p.approved_at DESC, p.id DESC, l.line_no DESC LIMIT 1")
_SOLD = ("SELECT substr(s.completed_at,1,10) d, a.pack_price FROM sale_allocations a"
         " JOIN sale_lines l ON l.id=a.sale_line_id JOIN sales s ON s.id=l.sale_id AND s.org_id=l.org_id"
         " WHERE l.org_id=? AND l.item_id=? AND s.status='completed'{price}"
         " ORDER BY s.completed_at DESC, s.id DESC, a.rowid DESC LIMIT 1")


def last_price(db: Database, org_id: str, item_id: str, public_price: int | None) -> dict:
    """{"price": piastres per pack or None, "source": "item" | "purchase" | "sale" | None,
    "last_bought": "YYYY-MM-DD" or None, "last_sold": "YYYY-MM-DD" or None}"""
    bought = db.one(_BOUGHT.format(price=""), (org_id, item_id))
    sold = db.one(_SOLD.format(price=""), (org_id, item_id))
    out = {"price": None, "source": None,
           "last_bought": bought["d"] if bought else None, "last_sold": sold["d"] if sold else None}
    if public_price is not None:
        out.update(price=public_price, source="item")
        return out
    # the last line WITH a price: a later line without one does not hide an earlier known price
    for sql, col, source in ((_BOUGHT.format(price=" AND l.public_price IS NOT NULL"), "public_price", "purchase"),
                             (_SOLD.format(price=" AND a.pack_price IS NOT NULL"), "pack_price", "sale")):
        r = db.one(sql, (org_id, item_id))
        if r and r[col] is not None:
            out.update(price=r[col], source=source)
            break
    return out


def add_last_prices(db: Database, org_id: str, rows: list[dict]) -> None:
    """Puts `last_price` on every row of a search that is out of stock (stock known and zero, not a service)."""
    for r in rows:
        if r.get("is_service") or r.get("stock_qty") is None or r["stock_qty"] > 0:
            continue
        r["last_price"] = last_price(db, org_id, r["id"], r.get("public_price"))
