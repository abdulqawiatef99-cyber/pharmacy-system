"""«جدول التوزيع»: how the catalogue and the shelf split across dosage forms (owner report). Read only.

One row per dosage form (`items.dosage_form`): how many items, how many units are on the shelf, what the shelf is
worth at cost, what sold in the last 90 days (units, money and the form's share of all sales), what sat still (no
sale in 90 days) and what it is worth, how many lots end before the near-expiry months, and how many items sell
but have no stock. An item with no dosage form is never folded into a form: it gets its own row («بدون شكل
دوائي»), because in a real catalogue it is about a quarter of the items and reading it inside a form would hide
that. Services (delivery, and the like) are not stock and not a drug form, so they are left out.

Definitions, so two people reading the report read the same thing:
- items: the active items, plus an inactive item that still has stock on the shelf (the shelf is the shelf).
- units: base units, the stock ledger's own number, the same one the item card shows.
- sold in the window: completed sales in the last 90 days, net of returns, by the sales report's own money rule;
  a return booked after the window end is put back (`kept_at`), as `_top_items` does. The quantity is in the shelf's
  unit; a part of one (a sachet of a box that the card calls one unit now) stands beside it as it was sold, never rounded.
- dead: stock above zero and no sale in the window.
- missing: sold in the window and stock zero or below.
- near expiry: lots with stock whose expiry is before today + the owner's months (6 by default). A lot that has
  already expired is counted apart (`expired_lots`), not left out of the picture.
- stock value: the shelf at its average cost, added up exactly and rounded once per form, the way the stock
  value panel rounds a section; the items sheet still shows each item rounded, so it can differ from its form's
  row by a piastre or two. An item with no recorded cost (or 0.00) is counted in `no_cost_items` instead of being
  valued at zero without a word (owner 05/12/2026 18:32).
- packs: base units ÷ the item's pack size, summed per form and shown to two decimals (a broken pack is a
  fraction: 25 units of a 12-pack is 2.08 boxes).
- share of sales: rounded so the forms add up to exactly 100%, never 99.99%.

This is the owner's report and it needs `costs.read`: the answer and the file are refused without it, not merely
stripped of their cost columns (review v3).

Nothing here writes, and no customer, patient or invoice number is read: the report is about items and lots.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database
from ..sales.service import (cost_piasters, kept_at, line_fixed, local_day_bounds, local_today,
                             outstanding_value, returns_history)
from .service import _ALLOCATIONS, _RETURNED, _SOLD, expiry_cutoff, units_sold

DAYS = 90
NO_FORM_AR = "بدون شكل دوائي"
NO_FORM_EN = "No dosage form"
TOTAL_AR = "الإجمالي"

# dosage form code -> the word the owner reads. The codes are `app/catalog/normalize.py`'s own.
FORMS_AR = {
    "tab": "أقراص", "eff": "أقراص فوارة", "chew": "أقراص مضغ", "cap": "كبسولات", "lozenge": "أقراص استحلاب",
    "syrup": "شراب", "susp": "معلق", "solution": "محلول", "drops": "نقط", "eyedrops": "قطرة عين",
    "amp": "أمبولات", "vial": "فيالات", "cream": "كريم", "oint": "مرهم", "gel": "جل", "lotion": "لوشن",
    "supp": "لبوس", "sachet": "أكياس", "powder": "بودرة", "spray": "بخاخ", "inhaler": "بخاخ استنشاق",
    "shampoo": "شامبو",
}
FORMS_EN = {
    "tab": "Tablets", "eff": "Effervescent tablets", "chew": "Chewable tablets", "cap": "Capsules",
    "lozenge": "Lozenges", "syrup": "Syrup", "susp": "Suspension", "solution": "Solution", "drops": "Drops",
    "eyedrops": "Eye drops", "amp": "Ampoules", "vial": "Vials", "cream": "Cream", "oint": "Ointment",
    "gel": "Gel", "lotion": "Lotion", "supp": "Suppositories", "sachet": "Sachets", "powder": "Powder",
    "spray": "Spray", "inhaler": "Inhaler", "shampoo": "Shampoo",
}


def form_label(code: str | None, lang: str = "ar") -> str:
    """The word for a dosage form code; an unknown code is shown as it is written, never guessed into a form."""
    if not code:
        return NO_FORM_AR if lang == "ar" else NO_FORM_EN
    return (FORMS_EN if lang == "en" else FORMS_AR).get(code) or code


def _sold_per_item(db: Database, ctx: Context, lo: str, hi: str) -> dict[str, dict]:
    """{item_id: {sold: {pack: units}, revenue}} for the completed sales of the window, net of returns — the same three steps and
    the same money rule as `app.reports.service._top_items`, without its 50-row limit and without the name query
    (the caller already holds every item)."""
    p = (ctx.org_id, ctx.branch_id, lo, hi)
    # the pharmacy's own store, the same filter the shelf has: an invoice sold from the hospital's store moves the
    # hospital's lots, not the pharmacy's, so it is not this report's sales (review P1-3)
    sold_from = _SOLD + " AND coalesce(s.stock_owner,'pharmacy')='pharmacy'"
    out: dict[str, dict] = {}

    def of(item_id: str) -> dict:
        return out.setdefault(item_id, {"sold": {}, "revenue": 0})

    # 1. what was kept: one row per item and the pack it was sold in
    for r in db.all("SELECT l.item_id, a.pack_size, sum(a.qty_base - a.returned_qty) q"
                    + sold_from.format(allocations=_ALLOCATIONS) + " GROUP BY l.item_id, a.pack_size", p):
        of(r["item_id"])["sold"][r["pack_size"]] = r["q"] or 0
    # 2. the money of the invoices nothing was returned from
    legacy = False
    for r in db.all("SELECT l.item_id, sum(l.line_total) revenue, sum(l.line_total IS NULL) no_total"
                    + sold_from.format(allocations="") + f" AND NOT {_RETURNED} GROUP BY l.item_id", p):
        of(r["item_id"])["revenue"] += r["revenue"] or 0
        legacy = legacy or bool(r["no_total"])
    # 3. line by line: the invoices with a return, and the lines from before `line_total` was recorded
    cols = ("l.id line_id, l.sale_id, l.item_id, l.discount_bp, l.discount_amount, l.invoice_share, l.line_total,"
            " a.id, a.rowid rid, a.qty_base, a.returned_qty, a.unit_price, a.pack_price, a.pack_size, a.unit_cost")
    one_by_one = [f" AND {_RETURNED}"] + ([f" AND NOT {_RETURNED} AND l.line_total IS NULL"] if legacy else [])
    lines: dict[str, list[dict]] = {}
    for where in one_by_one:
        for a in db.all(f"SELECT {cols}" + sold_from.format(allocations=_ALLOCATIONS) + where, p):
            lines.setdefault(a["line_id"], []).append(dict(a))
    partial = [allocs for allocs in lines.values()
               if allocs[0]["line_total"] is None or any(a["returned_qty"] for a in allocs)]
    history = returns_history(db, ctx.org_id, {allocs[0]["sale_id"] for allocs in partial}, dated=True)
    end = hi
    for allocs in lines.values():
        l = allocs[0]
        item = of(l["item_id"])
        if l["line_total"] is not None and not any(a["returned_qty"] for a in allocs):
            item["revenue"] += l["line_total"]          # an untouched line of an invoice with a return
            continue
        events = history.get(l["sale_id"], [])
        kept = kept_at(allocs, l["line_id"], events, end)
        for a in allocs:
            restored = kept[a["id"]] - (a["qty_base"] - a["returned_qty"])
            if restored:
                item["sold"][a["pack_size"]] = item["sold"].get(a["pack_size"], 0) + restored
        item["revenue"] += outstanding_value(allocs, kept, l["discount_bp"], l["line_total"], l["line_id"],
                                             [r for r in events if r["returned_at"] < end], fixed=line_fixed(l))
    return out


def _packs(units: int, pack_size) -> Decimal:
    """The shelf in the packs the owner buys and sells: base units ÷ the item's pack size. A pack size of nothing
    (or a bad one) counts as one base unit per pack, so a loose item is still counted."""
    try:
        size = Decimal(str(pack_size or 1))
    except (ArithmeticError, ValueError):
        size = Decimal(1)
    return Decimal(units) / (size if size > 0 else Decimal(1))


def _whole(units: int, parts: dict[int, int]) -> tuple[int, list[list[int]]]:
    """Units sold in the unit of the shelf beside them, never rounded: the whole ones, and what is left over as it was sold, [[12, 24]] for twelve
    sachets of a box of 24 that the card calls one unit now. 24 of those are one unit more."""
    for pack, n in parts.items():
        units += n // pack
    return units, [[n % pack, pack] for pack, n in sorted(parts.items()) if n % pack]


def _shares(rows: list[dict], total: int) -> None:
    """Give each row its share of the whole in basis points, rounded so the rows add up to exactly 10000. Rounding
    each row on its own leaves 99.99% on the screen when three forms split the money evenly (review v2), so the
    last basis points go to the rows with the largest remainder."""
    if total <= 0:
        for r in rows:
            r["sold_bp"] = 0
        return
    exact = [Decimal(r["sold_value"]) * 10000 / total for r in rows]
    bp = [int(x) for x in exact]                     # floor: a share is never negative
    left = 10000 - sum(bp)
    order = sorted(range(len(rows)), key=lambda i: exact[i] - bp[i], reverse=True)
    for i in order[:max(0, left)]:
        bp[i] += 1
    for r, v in zip(rows, bp):
        r["sold_bp"] = v


def _collect(db: Database, ctx: Context, today: date, months: int, days: int) -> dict:
    org, branch = ctx.org_id, ctx.branch_id
    cutoff = expiry_cutoff(today, months)
    first = today - timedelta(days=days - 1)
    lo, hi = local_day_bounds(first)[0], local_day_bounds(today)[1]
    seen_hidden = ctx.can("items.hidden")

    stock = {r["item_id"]: dict(r) for r in db.all(
        "SELECT sb.item_id, sum(sb.qty) qty,"
        f" sum(CASE WHEN sb.qty>0 AND b.expiry_date IS NOT NULL AND {LAST_DAY} < ? THEN 1 ELSE 0 END) expired_lots,"
        f" sum(CASE WHEN sb.qty>0 AND b.expiry_date IS NOT NULL AND {LAST_DAY} >= ? AND b.expiry_date <= ?"
        "     THEN 1 ELSE 0 END) near_lots,"
        " min(CASE WHEN sb.qty>0 THEN b.expiry_date END) nearest"
        " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'') AND b.org_id=sb.org_id"
        " WHERE sb.org_id=? AND sb.branch_id=? AND coalesce(b.owner,'pharmacy')='pharmacy'"
        " GROUP BY sb.item_id",
        (today.isoformat(), today.isoformat(), cutoff.isoformat(), org, branch))}
    items = [dict(r) for r in db.all(
        "SELECT i.id, i.code, i.name_en, i.name_ar, i.dosage_form, i.pack_size, i.base_unit_name, i.public_price,"
        " i.status, coalesce(i.is_service,0) is_service, coalesce(i.hidden,0) hidden FROM items i WHERE i.org_id=?",
        (org,))]
    # a service is not a drug form and not stock; a hidden item is not shown to whoever may not see hidden ones
    items = [i for i in items if not i["is_service"] and (seen_hidden or not i["hidden"])]
    sold = _sold_per_item(db, ctx, lo, hi)
    for i in items:
        if i["id"] in sold:                  # in the units of today's pack, as the shelf beside it is; a part of one stays a part of one
            n, counted_in = units_sold(sold[i["id"]]["sold"], i["pack_size"])
            whole, rest = divmod(n * (i["pack_size"] or 1), counted_in)
            sold[i["id"]].update(any=bool(n), qty=whole, parts={counted_in: rest} if rest else {})
    # an item that is inactive but still on the shelf, or sold in the window with nothing left, stays in: it is in
    # the sales report, and leaving it out here would make the two disagree (review P2-6)
    items = [i for i in items
             if i["status"] == "active" or (stock.get(i["id"], {}).get("qty") or 0) != 0
             or sold.get(i["id"], {}).get("any")]

    cost: dict[str, Decimal] = {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
        "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (org, branch))}

    groups: dict[str | None, dict] = {}
    rows: list[dict] = []

    def group(form: str | None) -> dict:
        return groups.setdefault(form, {
            "form": form, "items": 0, "units": 0, "sold_qty": 0, "parts": {}, "sold_value": 0, "dead_items": 0,
            "near_lots": 0, "expired_lots": 0, "missing_items": 0, "no_cost_items": 0,
            "packs": Decimal(0), "stock_piasters": Decimal(0), "dead_piasters": Decimal(0)})

    for it in items:
        st = stock.get(it["id"], {})
        qty = int(st.get("qty") or 0)
        c = cost.get(it["id"])
        # an item with no cost, or the 0.00 the E-Stock import stores for a zero-cost line, is not valued at zero
        priced = bool(c) and qty > 0
        exact = (c * qty * 100) if priced else Decimal(0)     # piasters, exact: rounded once per form below
        s = sold.get(it["id"], {"any": False, "qty": 0, "parts": {}, "revenue": 0})
        dead = qty > 0 and not s["any"]
        missing = s["any"] and qty <= 0
        g = group(it["dosage_form"] or None)
        g["items"] += 1
        g["units"] += qty
        g["packs"] += _packs(qty, it["pack_size"])
        g["sold_qty"] += s["qty"]
        for pack, n in s["parts"].items():
            g["parts"][pack] = g["parts"].get(pack, 0) + n
        g["sold_value"] += s["revenue"]
        g["dead_items"] += int(dead)
        g["missing_items"] += int(missing)
        g["near_lots"] += int(st.get("near_lots") or 0)
        g["expired_lots"] += int(st.get("expired_lots") or 0)
        g["stock_piasters"] += exact
        g["dead_piasters"] += exact if dead else 0
        g["no_cost_items"] += int(qty > 0 and not priced)
        rows.append({
            "code": it["code"], "name": it["name_ar"] or it["name_en"] or "", "name_en": it["name_en"] or "",
            "form": it["dosage_form"] or None, "units": qty, "packs": _packs(qty, it["pack_size"]),
            "price": it["public_price"],
            "sold_qty": s["qty"], "sold_part": _whole(0, s["parts"])[1], "sold_value": s["revenue"], "dead": dead, "missing": missing,
            "near_lots": int(st.get("near_lots") or 0), "expired_lots": int(st.get("expired_lots") or 0),
            "nearest_expiry": st.get("nearest"),
            "cost": cost_piasters(c * 100) if c else None, "stock_value": cost_piasters(exact),
        })

    total_sold = sum(g["sold_value"] for g in groups.values())
    out_rows, all_parts = [], {}
    for form, g in groups.items():
        for pack, n in g["parts"].items():
            all_parts[pack] = all_parts.get(pack, 0) + n
        sold_qty, sold_part = _whole(g["sold_qty"], g["parts"])
        out_rows.append({
            "form": form, "items": g["items"], "units": g["units"],
            "packs": float(g["packs"].quantize(Decimal("0.01"), ROUND_HALF_UP)),
            "sold_qty": sold_qty, "sold_part": sold_part, "sold_value": g["sold_value"],
            "dead_items": g["dead_items"], "near_lots": g["near_lots"],
            "expired_lots": g["expired_lots"], "missing_items": g["missing_items"],
            "no_cost_items": g["no_cost_items"],
            "stock_value": cost_piasters(g["stock_piasters"]),
            "dead_value": cost_piasters(g["dead_piasters"]),
            "label": form_label(form)})
    # the forms by the money they took, and the items with no form always last, on their own row
    out_rows.sort(key=lambda r: (r["form"] is None, -r["sold_value"], r["label"]))
    _shares(out_rows, total_sold)
    totals = {"items": 0, "units": 0, "packs": 0.0, "sold_qty": 0, "sold_value": 0, "dead_items": 0,
              "near_lots": 0, "expired_lots": 0, "missing_items": 0, "no_cost_items": 0,
              "stock_value": 0, "dead_value": 0}
    for g in out_rows:
        for k in totals:
            totals[k] += g[k]
    totals["packs"] = float(Decimal(str(totals["packs"])).quantize(Decimal("0.01"), ROUND_HALF_UP))
    totals["sold_qty"], totals["sold_part"] = _whole(sum(g["sold_qty"] for g in groups.values()), all_parts)
    totals["sold_bp"] = 10000 if total_sold else 0
    totals["label"] = TOTAL_AR
    rows.sort(key=lambda r: (r["name"], r["code"] or ""))
    return {"rows": out_rows, "totals": totals, "items": rows,
            "from": first.isoformat(), "to": today.isoformat(), "days": days, "months": months,
            "expiry_cutoff": cutoff.isoformat(), "items_checked": len(items)}


def distribution(db: Database, ctx: Context, *, today: date | None = None, months: int | None = None,
                 days: int = DAYS) -> dict:
    """The screen's answer: a row per dosage form and the totals. It is the owner's report, so it needs
    `costs.read` like the file does: without it the whole answer is refused, not just its cost columns
    (review v3)."""
    ctx.require("inventory.read")
    ctx.require("sales.totals")
    ctx.require("costs.read")
    today = today or local_today()
    if months is None:
        from ..core import staff_ui
        months = staff_ui.get(db, ctx.org_id)["expiry_months"]
    d = _collect(db, ctx, today, months, days)
    return {k: d[k] for k in ("from", "to", "days", "months", "expiry_cutoff", "rows", "totals",
                              "items_checked")}


SUMMARY_COLS = {
    "ar": [("الشكل الدوائي", "text", "label"), ("الأصناف", "int", "items"),
           ("الوحدات في المخزون", "int", "units"), ("العلب في المخزون", "num", "packs"),
           ("قيمة المخزون", "money", "stock_value"),
           ("مبيعات ٩٠ يوم — الكمية", "int", "sold_qty"),
           ("مبيعات ٩٠ يوم — القيمة", "money", "sold_value"),
           ("النسبة من المبيعات %", "num", "sold_pct"),
           ("بدون بيع ٩٠ يوم — أصناف", "int", "dead_items"),
           ("بدون بيع ٩٠ يوم — القيمة", "money", "dead_value"),
           ("قرب الانتهاء — تشغيلات", "int", "near_lots"),
           ("منتهية — تشغيلات", "int", "expired_lots"),
           ("نواقص ٩٠ يوم — أصناف", "int", "missing_items")],
    "en": [("Dosage form", "text", "label"), ("Items", "int", "items"),
           ("Units on the shelf", "int", "units"), ("Packs on the shelf", "num", "packs"),
           ("Stock value", "money", "stock_value"),
           ("Sold in 90 days — units", "int", "sold_qty"),
           ("Sold in 90 days — value", "money", "sold_value"),
           ("Share of sales %", "num", "sold_pct"),
           ("No sale in 90 days — items", "int", "dead_items"),
           ("No sale in 90 days — value", "money", "dead_value"),
           ("Near expiry — lots", "int", "near_lots"),
           ("Expired — lots", "int", "expired_lots"),
           ("Short in 90 days — items", "int", "missing_items")],
}
ITEM_COLS = {
    "ar": [("الكود", "text", "code"), ("الصنف", "text", "name"),
           ("الشكل الدوائي", "text", "form"), ("الرصيد (وحدات)", "int", "units"),
           ("الرصيد (علب)", "num", "packs"),
           ("سعر الجمهور", "money", "price"), ("تكلفة الوحدة", "money", "cost"),
           ("قيمة المخزون", "money", "stock_value"), ("مبيعات ٩٠ يوم — الكمية", "int", "sold_qty"),
           ("مبيعات ٩٠ يوم — القيمة", "money", "sold_value"),
           ("قرب الانتهاء — تشغيلات", "int", "near_lots"), ("منتهية — تشغيلات", "int", "expired_lots"),
           ("أقرب صلاحية", "date", "nearest_expiry")],
    "en": [("Code", "text", "code"), ("Item", "text", "name"),
           ("Dosage form", "text", "form"), ("Stock (units)", "int", "units"),
           ("Stock (packs)", "num", "packs"),
           ("Public price", "money", "price"), ("Unit cost", "money", "cost"),
           ("Stock value", "money", "stock_value"), ("Sold in 90 days — units", "int", "sold_qty"),
           ("Sold in 90 days — value", "money", "sold_value"),
           ("Near expiry — lots", "int", "near_lots"), ("Expired — lots", "int", "expired_lots"),
           ("Nearest expiry", "date", "nearest_expiry")],
}
# beside the quantity sold, and only in a file that has one: what was sold of a unit before its card was corrected
PART_COL = {"ar": ("مبيعات ٩٠ يوم — جزء من وحدة", "text", "sold_part"), "en": ("Sold in 90 days — part of a unit", "text", "sold_part")}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _dmy(iso: str | None, lang: str = "ar") -> str:
    """A day as the owner reads it: 07/12/2026 in Arabic (owner 05/12), and a month name in English, because
    07/12/2026 reads as 12 July to an English reader (review P2-4)."""
    if not iso:
        return ""
    d = date.fromisoformat(iso)
    return f"{d.day:02d} {_MONTHS[d.month - 1]} {d.year}" if lang == "en" else f"{d.day:02d}/{d.month:02d}/{d.year}"


def _value(row: dict, key: str, lang: str = "ar"):
    if key == "sold_pct":
        return row["sold_bp"] / 100
    if key == "sold_part":                  # 12/24: twelve of a box of 24
        return " + ".join(f"{n}/{pack}" for n, pack in row["sold_part"])
    if key == "form":
        return form_label(row.get("form"), lang)
    if key == "label":                      # the summary sheet's form column, in the file's own language
        return ("Total" if lang == "en" else TOTAL_AR) if row.get("label") == TOTAL_AR \
            else form_label(row.get("form"), lang)
    if key == "name" and lang == "en" and row.get("name_en"):
        return row["name_en"]
    return row.get(key, "")


def workbook(db: Database, ctx: Context, lang: str = "ar", *, today: date | None = None,
             months: int | None = None, days: int = DAYS) -> bytes:
    """The Excel file: the summary sheet and the items sheet. It is the same report as the screen and needs the
    same permission: without `costs.read` the file is refused, not stripped of its cost columns (review v3).
    An English file is left-to-right, writes its days as 07 Dec 2026 and names the forms in English (review P2-5,
    P2-4)."""
    from .export import xlsx
    ctx.require("inventory.read")
    ctx.require("sales.totals")
    ctx.require("costs.read")
    lang = "en" if lang == "en" else "ar"
    today = today or local_today()
    if months is None:
        from ..core import staff_ui
        months = staff_ui.get(db, ctx.org_id)["expiry_months"]
    d = _collect(db, ctx, today, months, days)
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))

    def sheet(cols, rows, name, total=None):
        day_format = {"format": "dd mmm yyyy"} if lang == "en" else {}
        if any(r["sold_part"] for r in rows):
            at = next(n for n, c in enumerate(cols) if c[2] == "sold_qty") + 1
            cols = [*cols[:at], PART_COL[lang], *cols[at:]]
        return {"name": name, "rtl": lang != "en",
                "columns": [{"label": c[0], "type": c[1], **(day_format if c[1] == "date" else {})}
                            for c in cols],
                "rows": [[_value(r, c[2], lang) for c in cols] for r in rows],
                **({"total": [_value(total, c[2], lang) for c in cols]} if total else {})}

    title = f"{org['name']} — " + ("Distribution table" if lang == "en" else "جدول التوزيع")
    if lang == "en":
        subtitle = (f"{_dmy(d['from'], lang)} to {_dmy(d['to'], lang)}"
                    f" — near expiry before {_dmy(d['expiry_cutoff'], lang)}"
                    " — the pharmacy's own store only")
    else:
        subtitle = (f"من {_dmy(d['from'])} إلى {_dmy(d['to'])} — قرب الانتهاء قبل {_dmy(d['expiry_cutoff'])}"
                    " — مخزن الصيدلية بس")
    return xlsx({
        "title": title, "subtitle": subtitle,
        "sheets": [
            sheet(SUMMARY_COLS[lang], d["rows"], "Summary" if lang == "en" else "الملخص", d["totals"]),
            sheet(ITEM_COLS[lang], d["items"], "Items" if lang == "en" else "الأصناف"),
        ]})
