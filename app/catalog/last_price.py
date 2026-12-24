"""Last known price of an item that has run out (owner 15/12/2026): the sale screen shows «آخر سعر: X ج» instead
of «—ج» for an item with no stock, with the date it was last bought or sold when that is known, and the expiry of the last box
of it («ايه رأيكم نضيف كمان اخر تاريخ صلاحية؟», his note of 21/12/2026).

Read only. The price is, in order: the item's own registered public price; else the public price on its last
approved purchase invoice line; else the pack price it last sold at on a completed sale. None of them: no price
(the screen says «مفيش سعر متسجل»). Prices are integer piastres per pack. Every query filters by org_id."""
from __future__ import annotations

from datetime import datetime, timezone

from ..core.clock import paper_day_sql, pharmacy_tz
from ..db import Database

_BOUGHT = ("SELECT p.invoice_date day, p.approved_at at, l.public_price"
           " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
           " WHERE l.org_id=? AND l.item_id=? AND p.status='approved'{price}"
           " ORDER BY " + paper_day_sql("p.invoice_date", "p.approved_at") + " DESC, p.approved_at DESC, p.id DESC,"
           " l.line_no DESC LIMIT 1")
_SOLD = ("SELECT s.completed_at at, a.pack_price FROM sale_allocations a"
         " JOIN sale_lines l ON l.id=a.sale_line_id JOIN sales s ON s.id=l.sale_id AND s.org_id=l.org_id"
         " WHERE l.org_id=? AND l.item_id=? AND s.status='completed' AND a.qty_base > a.returned_qty"
         " AND coalesce(s.stock_owner,'pharmacy')=?{price}"
         " ORDER BY s.completed_at DESC, s.id DESC, a.rowid DESC LIMIT 1")


_BOX = ("SELECT b.expiry_date day FROM stock_movements m JOIN batches b ON b.id=m.batch_id AND b.org_id=m.org_id"
        " WHERE m.org_id=? AND m.item_id=? AND b.expiry_date IS NOT NULL AND coalesce(b.owner,'pharmacy')=? ORDER BY m.rowid DESC LIMIT 1")


def _day(utc_iso: str | None) -> str | None:
    """The pharmacy's own day of a stored UTC moment (a sale at 00:30 Cairo is that day, not the UTC day before)."""
    if not utc_iso:
        return None
    try:
        moment = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
    except ValueError:
        return utc_iso[:10]
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(pharmacy_tz()).date().isoformat()


def last_price(db: Database, org_id: str, item_id: str, public_price: int | None,
               store: str = "pharmacy") -> dict:
    """`store`: whose stock the sale is from (the pharmacy's or the Hikma hospital's, 0055); only its own sales count.
    {"price": piastres per pack or None, "source": "item" | "purchase" | "sale" | None,
    "last_bought": "YYYY-MM-DD" or None, "last_sold": "YYYY-MM-DD" or None, "last_expiry": the date of the last box moved or None}"""
    bought = db.one(_BOUGHT.format(price=""), (org_id, item_id))
    sold = db.one(_SOLD.format(price=""), (org_id, item_id, store))
    out = {"price": None, "source": None,
           "last_bought": (bought["day"] or _day(bought["at"])) if bought else None,
           "last_sold": _day(sold["at"]) if sold else None,
           "last_expiry": (db.one(_BOX, (org_id, item_id, store)) or {"day": None})["day"]}
    if public_price is not None:
        out.update(price=public_price, source="item")
        return out
    # the last line WITH a price: a later line without one does not hide an earlier known price
    for sql, args, col, source in (
            (_BOUGHT.format(price=" AND l.public_price IS NOT NULL"), (org_id, item_id), "public_price", "purchase"),
            (_SOLD.format(price=" AND a.pack_price IS NOT NULL"), (org_id, item_id, store), "pack_price", "sale")):
        r = db.one(sql, args)
        if r and r[col] is not None:
            out.update(price=r[col], source=source)
            break
    return out


def add_last_prices(db: Database, org_id: str, rows: list[dict], store: str = "pharmacy") -> None:
    """Puts `last_price` on every row of a search that is out of stock (stock known and zero, not a service)."""
    for r in rows:
        if r.get("is_service") or r.get("stock_qty") is None or r["stock_qty"] > 0:
            continue
        r["last_price"] = last_price(db, org_id, r["id"], r.get("public_price"), store)
