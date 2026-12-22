"""Purchase helpers shared with the purchases plan (purchase_plan.py): the real discount of a purchase line, the
supplier's official discount, one definition of «آخر مورد», and the old order export.

The smart order screen itself («اقتراح الطلبية», U2-36) is gone. Its web screen was replaced in U4-2, its routes
were removed in review c-purchasing item 4, and smart_order() went with N1 of the full review 15/12/2026: no route
used it any more, and it still named the supplier with the highest discount the best, with no ceiling and no look
at the other suppliers. The purchases plan is the only order screen, and it ranks with the plausibility line.

Discounts: the real discount of a purchase counts the bonus as free units:
    real = 1 - (net price per pack x paid packs) / (public price per pack x (paid + free) packs)
kept in whole basis points (display and ranking only; no money is computed from it).
"""
from __future__ import annotations

import io

from ..core.errors import NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database

HISTORY_DAYS = 365                      # purchases used for last / best supplier
# «آخر مورد» (review c-purchasing 7), one definition for every purchases screen: the latest approved purchase by the
# invoice's own date (the paper the pharmacist reads), the entry time only between invoices of the same day. An old
# invoice typed in today is not the latest purchase. Needs result columns day, approved_at, inv. An invoice without a date
# counts on the day it was approved, the pharmacy's day and not the day in UTC: `undated` u says it (purchase_plan).
PURCHASE_DAY_SQL = "coalesce(nullif(p.invoice_date, ''), u.day)"
LATEST_PURCHASE_FIRST = "day DESC, approved_at DESC, inv DESC"
EXPENSIVE_DEFAULT = 30000               # piasters per pack: 300 EGP (owner's approval line in the order playbook)
MAX_ORDER_LINES = 2000
MAX_PACKS = 100000


def real_discount_bp(public: int | None, net: int | None, qty: int | None, bonus: int | None,
                     shown_bp: int | None) -> int | None:
    """Real discount in basis points with the bonus as free units; the shown discount when the net price is missing."""
    qty, bonus = int(qty or 0), int(bonus or 0)
    if public and public > 0 and net is not None and qty > 0:
        num, den = net * qty * 10000, public * (qty + bonus)
        return 10000 - (2 * num + den) // (2 * den)          # half up, integers only
    if shown_bp is None:
        return None
    if qty > 0 and bonus > 0:                                # shown discount + bonus, no net price on the line
        paid = (10000 - shown_bp) * qty
        return 10000 - (2 * paid + (qty + bonus)) // (2 * (qty + bonus))
    return int(shown_bp)


def _official_bp(sup: dict | None, imported: bool) -> int | None:
    if not sup:
        return None
    v = sup["base_discount_imported_bp"] if imported else sup["base_discount_local_bp"]
    return int(v) if v else None


def order_xlsx(db: Database, ctx: Context, groups: list) -> bytes:
    """The order the owner built, one sheet per supplier (item, code, barcode, boxes): to send or type into the
    supplier's ordering app. Nothing is saved."""
    ctx.require("purchases.read")
    if not isinstance(groups, list) or not groups:
        raise ValidationFailed("الطلبية فاضية")
    from openpyxl import Workbook
    from ..core.numbers import whole_number
    from ..core.xlsx_safe import as_text
    wb = Workbook()
    wb.remove(wb.active)
    n, titles = 0, set()
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("lines"), list):
            raise ValidationFailed("بيانات الطلبية غير صحيحة")
        sid = g.get("supplier_id") or None
        name = "بدون مورد سابق"
        if sid:
            s = db.one("SELECT name FROM suppliers WHERE id=? AND org_id=?", (str(sid), ctx.org_id))
            if not s:
                raise NotFound("المورد غير موجود")
            name = s["name"]
        base = "".join(ch for ch in name if ch not in "[]:*?/\\")[:28] or "مورد"
        title, k = base, 1
        while title.lower() in titles:              # Excel titles ignore case; the counter always moves on
            k += 1
            title = f"{base[:31 - len(str(k)) - 1]}_{k}"
        titles.add(title.lower())
        ws = wb.create_sheet(title)
        ws.sheet_view.rightToLeft = True
        ws.append(["المورد", name])
        ws.append(["الصنف", "الكود", "الباركود", "الكمية (علبة)"])
        for ln in g["lines"]:
            n += 1
            if n > MAX_ORDER_LINES or not isinstance(ln, dict):
                raise ValidationFailed("الطلبية كبيرة أو غير صحيحة")
            try:
                packs = whole_number(ln.get("packs"))
            except (TypeError, ValueError):
                raise ValidationFailed("الكمية لازم رقم صحيح")
            if not 1 <= packs <= MAX_PACKS:
                raise ValidationFailed("الكمية لازم من 1 لـ 100000 علبة")
            it = db.one("SELECT code, name_en, name_ar FROM items WHERE id=? AND org_id=?", (str(ln.get("item_id")), ctx.org_id))
            if not it:
                raise NotFound("الصنف غير موجود")
            bc = db.one("SELECT barcode FROM item_barcodes WHERE org_id=? AND item_id=? LIMIT 1", (ctx.org_id, str(ln["item_id"])))
            ws.append([it["name_en"] or it["name_ar"], it["code"], bc["barcode"] if bc else None, packs])
    as_text(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
