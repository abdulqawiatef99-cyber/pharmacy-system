"""The Hikma hospital's own store (owner 04/12/2026, «مخزن مستشفى الحكمة»).

The hospital's stock lives in the program as batches owned by the hospital (migration 0039, owner='hospital'):
never the pharmacy's stock, value or average cost. This module:
- turns the feature on and off (it moves money and stock, so it comes in closed: the owner opens it in Settings);
- loads the hospital's opening stock, from E-Stock's hospital-stock.csv (written by the E-Stock move on the
  pharmacy PC) or typed by hand for a few items; each load posts once (its reference is refused a second time),
  and the count and value of what was read must equal what was posted;
- lists what the hospital's store holds now (by value, high → low).
Selling from it: an invoice set to the hospital's store (sales.stock_owner, 0055) on a Hikma branch customer.

Money is integer piastres; quantities are integer base units; a cost per base unit is a Decimal string.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from ..core import audit
from ..core.days import read_day_required
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database, new_id
from . import service as inventory
from ..core.clock import local_today

KEY = "hospital_store"
REF_TYPE = "hospital_opening"
# E-Stock's hospital-stock.csv header (app/dataimport/estock_db.py, write_reports)
CSV_COLUMNS = ["المخزن", "رقم إي ستوك", "الكود", "الصنف", "الكمية (علبة)", "الصلاحية", "سعر الشراء", "سعر البيع", "القيمة"]
MAX_ROWS = 20000


def _has_owner(db: Database) -> bool:
    return any(r["name"] == "owner" for r in db.all("PRAGMA table_info(batches)"))


def enabled(db: Database, org_id: str) -> bool:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, KEY))
    try:
        return bool(r and json.loads(r["value"]).get("enabled"))
    except (ValueError, AttributeError):
        return False


def set_enabled(db: Database, ctx: Context, on: bool) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:                 # a store that moves money: the owner opens and closes it, nobody else
        from ..core.errors import Forbidden
        raise Forbidden("فتح وقفل مخزن المستشفى للمالك بس")
    if not isinstance(on, bool):
        raise ValidationFailed("اختار تشغيل أو إيقاف")
    if on and not _has_owner(db):
        raise Conflict("قاعدة البيانات محتاجة تحديث الأول", code="needs_update")
    before = enabled(db, ctx.org_id)
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, KEY, json.dumps({"enabled": on})))
        audit.record(db, ctx, "settings.hospital_store", "organization", ctx.org_id,
                     before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


def require_enabled(db: Database, ctx: Context) -> None:
    if not enabled(db, ctx.org_id):
        raise Conflict("مخزن مستشفى الحكمة مقفول. افتحه من الإعدادات الأول", code="hospital_store_off")


# ------------------------------------------------------------------ what it holds
def stock(db: Database, ctx: Context) -> dict:
    """Every hospital lot with stock in this branch, by value at its own cost, high → low. Value and cost only
    for costs.read."""
    ctx.require("inventory.read")
    if not ctx.branch_id:
        raise ValidationFailed("لا يوجد فرع محدد")
    if not _has_owner(db):
        return {"enabled": False, "rows": [], "units": 0, "value": None, "lots": 0}
    today = local_today().isoformat()
    rows = []
    for r in db.all(
            "SELECT sb.item_id, sb.qty, b.id batch_id, b.batch_no, b.expiry_date, b.public_price, " + LAST_DAY + " last_day,"
            " i.code, coalesce(i.name_en, i.name_ar) name, i.pack_size, i.public_price item_price,"
            " (SELECT m.unit_cost FROM stock_movements m WHERE m.org_id=sb.org_id AND m.batch_id=b.id"
            "  AND m.qty_delta>0 AND m.unit_cost IS NOT NULL ORDER BY m.rowid DESC LIMIT 1) unit_cost"
            " FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key AND b.org_id=sb.org_id"
            " JOIN items i ON i.id=sb.item_id AND i.org_id=sb.org_id"
            " WHERE sb.org_id=? AND sb.branch_id=? AND sb.qty<>0 AND b.owner='hospital'",
            (ctx.org_id, ctx.branch_id)):
        cost = Decimal(r["unit_cost"]) * r["qty"] * 100 if r["unit_cost"] is not None else None
        rows.append({"item_id": r["item_id"], "code": r["code"], "name": r["name"], "qty": r["qty"],
                     "pack_size": r["pack_size"], "batch_no": r["batch_no"], "expiry_date": r["expiry_date"],
                     "expired": bool(r["last_day"] and r["last_day"] < today),
                     "pack_price": r["public_price"] if r["public_price"] is not None else r["item_price"],
                     "_cost": cost})
    rows.sort(key=lambda x: (-(x["_cost"] or 0), x["name"] or ""))
    show = ctx.can("costs.read")
    total = Decimal(0)
    for x in rows:
        c = x.pop("_cost")
        total += c or 0
        if show:
            x["value"] = int(c.quantize(Decimal("1"), ROUND_HALF_UP)) if c is not None else None
    return {"enabled": enabled(db, ctx.org_id), "rows": rows, "lots": len(rows), "units": sum(x["qty"] for x in rows),
            "value": int(total.quantize(Decimal("1"), ROUND_HALF_UP)) if show else None}


def item_qty(db: Database, ctx: Context, item_id: str) -> int:
    """Units of the item in the hospital's store (any expiry), this branch."""
    if not ctx.branch_id or not _has_owner(db):
        return 0
    return int(db.one("SELECT coalesce(sum(sb.qty),0) q FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key"
                      " AND b.org_id=sb.org_id WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND b.owner='hospital'",
                      (ctx.org_id, ctx.branch_id, item_id))["q"])


def lot_cost(db: Database, org_id: str, batch_id: str | None) -> str | None:
    """The cost per base unit a hospital lot came in at (its latest receipt with a cost); None if not a hospital
    lot. A sale of the hospital's stock records this, never the pharmacy's average cost (the claim's margin)."""
    if not batch_id:
        return None
    b = db.one("SELECT owner FROM batches WHERE id=? AND org_id=?", (batch_id, org_id))
    if not b or b["owner"] != "hospital":
        return None
    r = db.one("SELECT unit_cost FROM stock_movements WHERE org_id=? AND batch_id=? AND qty_delta>0"
               " AND unit_cost IS NOT NULL ORDER BY rowid DESC LIMIT 1", (org_id, batch_id))
    return r["unit_cost"] if r else None


# ------------------------------------------------------------------ opening stock
def _check(db: Database, ctx: Context, lines: list, ref: str) -> list[dict]:
    """Every line valid, or nothing posts: (item, units, expiry, batch_no, unit_cost, pack price)."""
    if not isinstance(lines, list) or not lines:
        raise ValidationFailed("مفيش أصناف")
    if len(lines) > MAX_ROWS:
        raise ValidationFailed(f"أكتر من {MAX_ROWS} سطر")
    if not isinstance(ref, str) or not 8 <= len(ref) <= 80:
        raise ValidationFailed("مرجع الإدخال غير صحيح")
    out = []
    for n, x in enumerate(lines, 1):
        if not isinstance(x, dict):
            raise ValidationFailed(f"سطر {n}: غير صحيح")
        item = db.one("SELECT id, pack_size, is_service FROM items WHERE id=? AND org_id=?",
                      (x.get("item_id"), ctx.org_id))
        if not item:
            raise NotFound(f"سطر {n}: الصنف غير موجود")
        if item["is_service"]:
            raise ValidationFailed(f"سطر {n}: خدمة مالهاش مخزون")
        units = x.get("units")
        if isinstance(units, bool) or not isinstance(units, int) or not 0 < units <= 10 ** 7:
            raise ValidationFailed(f"سطر {n}: الكمية لازم تكون عدد صحيح أكبر من صفر")
        exp = read_day_required(x.get("expiry_date"), message=f"سطر {n}: تاريخ الصلاحية مطلوب وصحيح")
        pack_cost = x.get("pack_cost")
        if pack_cost is not None:       # the screen: a box's purchase price in piastres, split exactly here
            if isinstance(pack_cost, bool) or not isinstance(pack_cost, int) or pack_cost < 0:
                raise ValidationFailed(f"سطر {n}: سعر الشراء غير صحيح")
            cost = Decimal(pack_cost) / 100 / item["pack_size"]
        else:
            try:
                cost = Decimal(str(x.get("unit_cost")))
            except InvalidOperation:
                raise ValidationFailed(f"سطر {n}: تكلفة الوحدة مش رقم")
        if not cost.is_finite() or cost < 0:
            raise ValidationFailed(f"سطر {n}: تكلفة الوحدة مش صحيحة")
        price = x.get("pack_price")
        if price is not None and (isinstance(price, bool) or not isinstance(price, int) or price <= 0):
            raise ValidationFailed(f"سطر {n}: سعر البيع غير صحيح")
        no = str(x.get("batch_no") or "").strip().upper()[:40]
        out.append({"item_id": item["id"], "units": units, "expiry_date": exp, "batch_no": f"HK-{no or exp}",
                    "unit_cost": cost.quantize(inventory.COST_Q, ROUND_HALF_UP), "pack_price": price,
                    "ref_line": str(x.get("ref_line") or n)[:40]})
    return out


def post_opening(db: Database, ctx: Context, lines: list, ref: str, note: str = "") -> dict:
    """The hospital's opening stock: each line a hospital-owned lot («HK-» batch number, so it is never one of the
    pharmacy's lots), posted as an opening movement at its own cost, never into the pharmacy's average cost.
    All lines or none; the same `ref` twice is refused (a retried or double-clicked load)."""
    ctx.require("inventory.adjust")
    require_enabled(db, ctx)
    if not ctx.branch_id:
        raise ValidationFailed("لا يوجد فرع محدد")
    ok = _check(db, ctx, lines, ref)
    units = 0
    value = Decimal(0)
    with db.transaction():
        if db.one("SELECT 1 FROM stock_movements WHERE org_id=? AND ref_type=? AND ref_id=? LIMIT 1",
                  (ctx.org_id, REF_TYPE, ref)):
            raise Conflict("الرصيد ده اتدخل قبل كده", code="already_loaded")
        for x in ok:
            # the hospital's own lot: asked for as the hospital's, or a second load of the same number and
            # expiry would create a new lot instead of finding the one the first load made (M-045 review)
            bid = inventory.get_or_create_batch(db, ctx, x["item_id"], x["batch_no"], x["expiry_date"], "day",
                                                owner="hospital")
            b = db.one("SELECT owner, public_price FROM batches WHERE id=? AND org_id=?", (bid, ctx.org_id))
            if b["owner"] != "hospital":
                taken = db.one("SELECT 1 FROM stock_movements WHERE org_id=? AND batch_id=? LIMIT 1", (ctx.org_id, bid))
                if taken:            # an «HK-» lot of the pharmacy's own: never turned into the hospital's
                    raise Conflict(f"التشغيلة {x['batch_no']} بتاعة الصيدلية", code="pharmacy_lot")
                db.execute("UPDATE batches SET owner='hospital' WHERE id=? AND org_id=?", (bid, ctx.org_id))
            # one lot, one cost and one price (Codex on #620): the same lot again at another cost or price is refused,
            # never folded in silently (its cost is what a sale and the claim take)
            had = lot_cost(db, ctx.org_id, bid) if b["owner"] == "hospital" else None
            if had is not None and Decimal(had) != x["unit_cost"]:
                raise Conflict(f"التشغيلة {x['batch_no']} متسجلة بتكلفة تانية. اكتب رقم تشغيلة مختلف", code="lot_cost_differs")
            if x["pack_price"] is not None and b["public_price"] is not None and b["public_price"] != x["pack_price"]:
                raise Conflict(f"التشغيلة {x['batch_no']} متسجلة بسعر بيع تاني. اكتب رقم تشغيلة مختلف", code="lot_price_differs")
            if x["pack_price"] is not None and b["public_price"] is None:
                db.execute("UPDATE batches SET public_price=? WHERE id=? AND org_id=?", (x["pack_price"], bid, ctx.org_id))
            inventory.post_movement(db, ctx, item_id=x["item_id"], qty_delta=x["units"], movement_type="opening",
                                    batch_id=bid, unit_cost=x["unit_cost"], ref_type=REF_TYPE, ref_id=ref,
                                    ref_line_id=x["ref_line"],
                                    note=("رصيد افتتاحي لمخزن مستشفى الحكمة " + (note or "")).strip()[:200])
            units += x["units"]
            value += x["unit_cost"] * x["units"]
        posted = db.one("SELECT count(*) n, coalesce(sum(qty_delta),0) q FROM stock_movements WHERE org_id=?"
                        " AND ref_type=? AND ref_id=?", (ctx.org_id, REF_TYPE, ref))
        if posted["n"] != len(ok) or posted["q"] != units:       # count and total before = after, or nothing stays
            raise Conflict("عدد أو مجموع الرصيد اللي اتسجل مش مطابق للي اتقرا، ومااتسجلش أي رصيد", code="mismatch")
        audit.record(db, ctx, "hospital_store.opening", "stock_movements", ref, after={
            "lines": len(ok), "units": units, "cost_piastres": int((value * 100).quantize(Decimal("1"), ROUND_HALF_UP)),
            "note": note[:200] if note else None})
    return {"lines": len(ok), "units": units, "cost": int((value * 100).quantize(Decimal("1"), ROUND_HALF_UP)),
            "ref": ref}


def read_estock_csv(db: Database, ctx: Context, text: str) -> dict:
    """E-Stock's hospital-stock.csv → the lines post_opening takes, and what cannot move (each with its reason).
    Nothing is written. The file's own hash is the load's reference, so the same file never loads twice."""
    ctx.require("inventory.adjust")
    if not isinstance(text, str) or not text.strip():
        raise ValidationFailed("الملف فاضي")
    if len(text) > 20_000_000:
        raise ValidationFailed("الملف كبير جدًا")
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if not rows or [c.strip() for c in rows[0]] != CSV_COLUMNS:
        raise ValidationFailed("ده مش ملف رصيد مخزن المستشفى من نقل إي ستوك (hospital-stock.csv)")
    lines, skipped = [], []
    total_boxes = Decimal(0)
    for n, r in enumerate(rows[1:], 2):
        if not any(c.strip() for c in r):
            continue
        if len(r) < len(CSV_COLUMNS):
            skipped.append({"row": n, "reason": "سطر ناقص"})
            continue
        store, pa_id, code, name, amount, expiry, buy, sell = (c.strip() for c in r[:8])
        why = None
        item = db.one("SELECT id, pack_size FROM items WHERE org_id=? AND code=? AND status='active'",
                      (ctx.org_id, code)) if code else None
        try:
            amt = Decimal(amount)
            bp = Decimal(buy) if buy else None
            sp = Decimal(sell) if sell else None
        except InvalidOperation:
            amt = bp = sp = None
            why = "كمية أو سعر مش رقم"
        if why is None and not item:
            why = "الصنف مش موجود في البرنامج"
        elif why is None and (amt is None or amt <= 0):
            why = "الكمية صفر أو أقل"
        units = None
        if why is None:
            exact = amt * item["pack_size"]
            units = int(exact.to_integral_value(ROUND_HALF_UP))
            if units <= 0 or abs(exact - units) > Decimal("0.0006") * max(item["pack_size"], 1):
                why = f"الكمية مش عدد صحيح من الوحدات (العبوة {item['pack_size']})"
        exp = None
        if why is None:
            try:
                exp = date.fromisoformat(expiry).isoformat()
            except ValueError:
                why = "من غير تاريخ صلاحية"
        if why is None and (bp is None or bp < 0):
            why = "من غير سعر شراء"
        if why:
            skipped.append({"row": n, "code": code, "name": name, "amount": amount, "reason": why})
            continue
        total_boxes += amt
        lines.append({"item_id": item["id"], "units": units, "expiry_date": exp,
                      "batch_no": f"{store}-{pa_id}" if pa_id else "",
                      "unit_cost": str((bp / item["pack_size"]).quantize(inventory.COST_Q, ROUND_HALF_UP)),
                      "pack_price": int((sp * 100).quantize(Decimal("1"), ROUND_HALF_UP)) if sp and sp > 0 else None,
                      "ref_line": pa_id or str(n), "code": code, "name": name})
    ref = "csv-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]
    loaded = bool(db.one("SELECT 1 FROM stock_movements WHERE org_id=? AND ref_type=? AND ref_id=? LIMIT 1",
                         (ctx.org_id, REF_TYPE, ref)))
    return {"ref": ref, "already_loaded": loaded, "lines": lines, "skipped": skipped,
            "units": sum(x["units"] for x in lines), "boxes": str(total_boxes)}


def load_estock_csv(db: Database, ctx: Context, text: str, confirm: bool = False) -> dict:
    """Preview (confirm False) or post (confirm True) the hospital-stock.csv lines that can move."""
    got = read_estock_csv(db, ctx, text)
    if not confirm:
        got["lines_count"] = len(got["lines"])
        got["sample"] = got.pop("lines")[:50]
        return got
    require_enabled(db, ctx)
    if not got["lines"]:
        raise ValidationFailed("مفيش ولا سطر ينفع يتنقل")
    res = post_opening(db, ctx, [{k: x[k] for k in ("item_id", "units", "expiry_date", "batch_no", "unit_cost",
                                                    "pack_price", "ref_line")} for x in got["lines"]],
                       got["ref"], note="من hospital-stock.csv")
    return {**res, "skipped": got["skipped"]}


def new_ref() -> str:
    return "manual-" + new_id()
