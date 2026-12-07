"""Catalog: items, suppliers, barcodes, aliases, supplier codes, price history."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..core import audit, notify
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.numbers import whole_number
from ..core.permissions import PERMISSIONS, Context
from ..db import Database, new_id, row_to_dict
from . import matching
from .normalize import (dedupe_key, ingredient_key, normalize_barcode, normalize_form, normalize_text,
                        pack_question, parse_name, strength_norm, valid_gtin)

ITEM_FIELDS = ("code", "name_en", "name_ar", "active_ingredient", "strength", "dosage_form",
               "manufacturer", "is_drug", "is_imported", "vat_bp", "pack_size",
               "base_unit_name", "pack_unit_name", "public_price", "min_stock", "max_stock", "location",
               "status", "rx_required", "misuse_risk", "sale_note", "is_service", "hide_on_receipt", "hidden", "quick_pin",
               "no_price")
DUPLICATE_SCORE = 0.93
ADD_DUPLICATE = "items.add_duplicate"

# The field names the item form uses, so a refused number names a field the person can see.
FIELD_NAMES = {"vat_bp": "الضريبة", "pack_size": "عدد الوحدات في العبوة", "public_price": "السعر",
               "min_stock": "أقل رصيد", "max_stock": "أكبر رصيد"}


# ---------------------------------------------------------------- suppliers
def create_supplier(db: Database, ctx: Context, *, name: str, supplier_type: str = "other",
                    base_discount_local_bp: int | None = None,
                    base_discount_imported_bp: int | None = None,
                    payment_terms: str | None = None, phone: str | None = None) -> str:
    ctx.require("suppliers.write")
    name = (name or "").strip()
    if not name:
        raise ValidationFailed(msg("catalog.supplier_name_required"))
    for v in (base_discount_local_bp, base_discount_imported_bp):
        if v is not None and not 0 <= v <= 10000:
            raise ValidationFailed(msg("catalog.supplier_discount_invalid"))
    sid = new_id()
    with db.transaction():
        try:
            db.execute("INSERT INTO suppliers (id, org_id, name, name_norm, supplier_type,"
                       " base_discount_local_bp, base_discount_imported_bp, payment_terms, phone)"
                       " VALUES (?,?,?,?,?,?,?,?,?)",
                       (sid, ctx.org_id, name, normalize_text(name), supplier_type,
                        base_discount_local_bp, base_discount_imported_bp, payment_terms, phone))
        except sqlite3.IntegrityError as e:
            if "UNIQUE" in str(e):
                raise Conflict(msg("catalog.supplier_exists")) from e
            raise ValidationFailed(msg("catalog.supplier_invalid_data")) from e
        audit.record(db, ctx, "supplier.create", "supplier", sid, after={"name": name})
    return sid


def list_suppliers(db: Database, ctx: Context) -> list[dict]:
    ctx.require("suppliers.read")
    # last_used (UX-28): the newest purchase invoice of the supplier that was not cancelled, so the pickers list
    # recent suppliers first. One grouped read of the org's invoices (review P1: a per-supplier subquery scanned
    # them once per supplier, and the invoice screen asks for this list after every save).
    return [dict(r) for r in db.all(
        "SELECT s.*, u.last_used FROM suppliers s LEFT JOIN (SELECT supplier_id, max(created_at) last_used"
        " FROM purchase_invoices WHERE org_id=? AND status<>'cancelled' AND supplier_id IS NOT NULL"
        " GROUP BY supplier_id) u ON u.supplier_id=s.id WHERE s.org_id=? ORDER BY s.name", (ctx.org_id, ctx.org_id))]


def get_supplier(db: Database, ctx: Context, supplier_id: str) -> dict:
    ctx.require("suppliers.read")
    r = db.one("SELECT * FROM suppliers WHERE id=? AND org_id=?", (supplier_id, ctx.org_id))
    if not r:
        raise NotFound(msg("catalog.supplier_not_found"))
    return dict(r)


def find_supplier_by_name(db: Database, org_id: str, raw: str | None) -> str | None:
    if not raw:
        return None
    norm = normalize_text(raw)
    r = db.one("SELECT id FROM suppliers WHERE org_id=? AND name_norm=?", (org_id, norm))
    if r:
        return r["id"]
    # contained name (e.g. 'شركة ابن سينا فارما' contains 'ابن سينا')
    for s in db.all("SELECT id, name_norm FROM suppliers WHERE org_id=? AND is_active=1", (org_id,)):
        if len(s["name_norm"]) >= 4 and s["name_norm"] in norm:
            return s["id"]
    return None


# -------------------------------------------------------------------- items
PRICE_MAX = 100_000_000          # piasters: 1,000,000 EGP is the highest public price of one item
PRICE_CEILING_MESSAGE = "سعر الجمهور أكبر من 1,000,000 جنيه ومش مقبول. راجع السعر (ممكن يكون فيه صفر زيادة)"
ZERO_PRICE_WARNING = "السعر صفر: الصنف هيتباع بسعر صفر لحد ما تحدد له سعر"

# 0059 (owner 06/12/2026 22:23): «إنشاء صنف جديد: إزاي كارت الصنف يتحفظ من غير سعر الجمهور؟». A new item is
# refused without a public price, unless the price is deliberately not the person's to give:
# - a service (delivery, blood pressure) may be priced or not;
# - «الصنف بدون سعر»: the person ticked it (sample, gift, priced later) — an explicit choice, stored in
#   items.no_price, not an empty box;
# - a machine path: the E-Stock import carries the item as it is, and an item created from a purchase invoice
#   takes its price from the invoice line when that invoice is approved (purchasing._price_review).
# The old behaviour (any item saved with no price at all) is what he asked to stop.
PRICE_OPTIONAL_SOURCES = frozenset({"import", "purchase_invoice"})


NEGATIVE_PRICE_REFUSED = "سعر الجمهور لا يكون بالسالب. صحّح السعر"


def check_public_price(price) -> None:
    """Every writer of a public price goes through here: the item card, the new item, and a purchase invoice's
    approval (which writes items.public_price). An impossible price is refused, never stored: above the ceiling or
    negative. Zero is accepted exactly as before (owner 14:35: items with no price, samples); the card and the
    new-item screen warn with ZERO_PRICE_WARNING."""
    if price is None:
        return
    if price > PRICE_MAX:
        raise ValidationFailed(PRICE_CEILING_MESSAGE, code="public_price_over_ceiling")
    if price < 0:
        raise ValidationFailed(NEGATIVE_PRICE_REFUSED, code="public_price_negative")


def _clean_item(data: dict) -> dict:
    out = {k: data.get(k) for k in ITEM_FIELDS if k in data}
    for k in ("code", "name_en", "name_ar", "active_ingredient", "strength", "manufacturer",
              "location"):
        if k in out and isinstance(out[k], str):
            out[k] = out[k].strip() or None
    if "code" in out and out["code"] is not None:
        out["code"] = str(out["code"]).strip()
    if "dosage_form" in out and out["dosage_form"]:
        out["dosage_form"] = normalize_form(out["dosage_form"]) or str(out["dosage_form"]).lower()
    for k in ("vat_bp", "pack_size", "public_price", "min_stock", "max_stock"):
        if k in out and out[k] is not None:
            try:
                out[k] = whole_number(out[k])
            except (TypeError, ValueError):
                raise ValidationFailed(msg("catalog.field_invalid", field=FIELD_NAMES.get(k, k)))
    for k in ("rx_required", "misuse_risk", "is_service", "hide_on_receipt", "hidden", "quick_pin",
              "no_price"):
        if k in out:
            out[k] = int(bool(out[k]))
    if "active_ingredient" in out:
        out["ingredient_key"] = ingredient_key(out["active_ingredient"])
    if "sale_note" in out:
        out["sale_note"] = (str(out["sale_note"] or "").strip()[:200]) or None
    if out.get("pack_size") is not None and out["pack_size"] < 1:
        raise ValidationFailed(msg("catalog.pack_size_invalid"))
    if out.get("public_price") is not None and out["public_price"] < 0:
        raise ValidationFailed(msg("catalog.price_negative"))
    check_public_price(out.get("public_price"))
    return out


def find_duplicates(db: Database, ctx: Context, name: str, *, exclude_id: str | None = None,
                    limit: int = 3) -> list[dict]:
    cands = matching.fuzzy_candidates(db, ctx.org_id, name, limit + 1)
    return [{"item_id": c.item_id, "label": c.label, "score": c.score, "reasons": c.reasons}
            for c in cands if c.score >= DUPLICATE_SCORE and not c.reasons
            and c.item_id != exclude_id][:limit]


def create_item(db: Database, ctx: Context, data: dict, *, barcodes: list[str] | None = None,
                force: bool = False, source: str = "manual",
                dedupe_suffix: str | None = None, price_required: bool = False) -> str:
    """Creates an item. Refuses near-duplicates (same name after normalization,
    including Arabic/English spelling) unless force=True.

    price_required (0059, owner 06/12/2026 22:23): the person's screen passes True, and a new item is then
    refused without a public price. The exception is deliberate and named, never an empty box: a service, the
    person's own «الصنف بدون سعر» tick (items.no_price), or a source whose price arrives with its document
    (the E-Stock import, a purchase invoice line approved later). Callers that build an item from another
    document — the import and the purchase line — keep their own rule and leave it False.

    The price is required of every role (owner 07/12/2026): a person without `items.price` is refused with
    `catalog.price_permission_required` — the right they are missing — never saved with no price. The only
    exceptions stay the two named ones: a service, and a source whose price arrives with its document."""
    ctx.require("items.write")
    d = _clean_item(data)
    name = d.get("name_en") or d.get("name_ar")
    if not name:
        raise ValidationFailed(msg("catalog.item_name_required"))
    # 0059 v7 (the reviewer's rule «أي شرط سعر جديد مينفعش يسبق فحص الصلاحية»): the duplicate answer is a
    # permission — «may this person add a look-alike at all» — so it is settled before the price rule, and a
    # pharmacist is told about the duplicate right, not about a price he cannot give.
    if not force:
        dups = find_duplicates(db, ctx, name)
        if dups:
            raise Conflict(msg("catalog.possible_duplicate"), code="possible_duplicate",
                           details={"duplicates": dups})
    elif source != "import" and not ctx.allowed(ADD_DUPLICATE):
        # owner request 31: a person adds a look-alike item "anyway" only with the owner's or a manager's
        # word (his own right, or an approver's PIN). Imports are not a person typing a name.
        dups = find_duplicates(db, ctx, name)
        if dups:
            names = "، ".join(d["label"] for d in dups)
            raise Forbidden(msg("catalog.duplicate_needs_approval").format(names=names),
                            code="approval_required",
                            details={"permission": ADD_DUPLICATE, "label": PERMISSIONS[ADD_DUPLICATE],
                                     "duplicates": dups})
    if d.get("public_price") is not None:
        ctx.require("items.price")
    if d.get("no_price"):
        # 0059 v9 (owner 07/12/2026): «الصنف بدون سعر» is the price right — the tick is a way to save an item with
        # no public price, so whoever may not price gets the same refusal as when they type a price.
        ctx.require("items.price")
    if d.get("no_price") and d.get("public_price") is not None:
        raise ValidationFailed(msg("catalog.no_price_with_price"), code="no_price_with_price")
    if price_required and d.get("public_price") is None and not d.get("is_service") \
            and not d.get("no_price") and source not in PRICE_OPTIONAL_SOURCES:
        if not ctx.allowed("items.price"):
            # Owner 07/12/2026: the price is required of every role, the pharmacist included. Someone who may
            # not price is refused with the right they are missing, not told to fill a box they cannot use.
            raise Forbidden(msg("catalog.price_permission_required"), code="price_permission_required",
                            details={"permission": "items.price", "label": PERMISSIONS["items.price"]})
        raise ValidationFailed(msg("catalog.price_required"), code="price_required")
    parsed = parse_name(name)
    d.setdefault("pack_size", 1)
    d["strength_norm"] = strength_norm(d.get("strength")) or parsed.strength
    d["dosage_form"] = d.get("dosage_form") or parsed.form
    d["name_norm"] = parsed.norm
    d["name_ar_norm"] = normalize_text(d.get("name_ar")) or None
    d["dedupe_key"] = dedupe_key(name, d.get("strength"), d.get("dosage_form"), d["pack_size"],
                                 d.get("manufacturer"))
    if dedupe_suffix:
        # a duplicate the user chose to keep (e.g. two E-Stock codes for one product):
        # stored as a separate item, visibly tagged so it can be merged later
        if not force:
            raise ValidationFailed("dedupe_suffix requires force")
        d["dedupe_key"] += f"|dup:{dedupe_suffix}"
    item_id = new_id()
    d["id"], d["org_id"] = item_id, ctx.org_id
    cols = ", ".join(d)
    outer = db.conn.in_transaction
    with db.transaction():
        seen = matching.before_change(db, ctx.org_id, outer)
        try:
            db.execute(f"INSERT INTO items ({cols}) VALUES ({', '.join('?' * len(d))})",
                       tuple(d.values()))
        except sqlite3.IntegrityError as e:
            detail = str(e)
            if "dedupe_key" in detail:
                raise Conflict(msg("catalog.item_exists"), code="duplicate_item") from e
            if "code" in detail:
                raise Conflict(msg("catalog.code_used"), code="duplicate_code") from e
            raise ValidationFailed(msg("catalog.invalid_data")) from e
        for bc in barcodes or []:
            add_barcode(db, ctx, item_id, bc)
        if d.get("public_price") is not None:
            db.execute("INSERT INTO item_price_history (id, org_id, item_id, public_price, source, changed_by)"
                       " VALUES (?,?,?,?,?,?)", (new_id(), ctx.org_id, item_id, d["public_price"], source, ctx.user_id))
        audit.record(db, ctx, "item.create", "item", item_id, after=d)
    matching.item_changed(db, ctx.org_id, item_id, seen)
    return item_id


def get_item(db: Database, ctx: Context, item_id: str) -> dict:
    ctx.require("items.read")
    r = db.one("SELECT * FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not r:
        raise NotFound(msg("catalog.item_not_found"))
    item = dict(r)
    item["pack_question"] = pack_question(item["dosage_form"], item["name_en"], item["name_ar"])
    item["barcodes"] = [b["barcode"] for b in db.all(
        "SELECT barcode FROM item_barcodes WHERE org_id=? AND item_id=?", (ctx.org_id, item_id))]
    return item


def update_item(db: Database, ctx: Context, item_id: str, changes: dict) -> dict:
    ctx.require("items.write")
    before = get_item(db, ctx, item_id)
    d = _clean_item(changes)
    if not d:
        return before
    if "pack_size" in d and d["pack_size"] != before["pack_size"] and db.one(
            "SELECT 1 FROM stock_movements WHERE org_id=? AND item_id=? LIMIT 1", (ctx.org_id, item_id)):
        # stock is stored in base units computed with the old pack size; changing it
        # silently would mis-state quantities and unit prices
        raise Conflict(msg("catalog.pack_size_locked"), code="pack_size_locked")
    if "public_price" in d:
        if d["public_price"] == before.get("public_price"):
            del d["public_price"]
        else:
            ctx.require("items.price")
    if d.get("no_price"):
        ctx.require("items.price")     # 0059 v9: the tick is the price right, on an edit too
    if d.get("no_price") and (d["public_price"] if "public_price" in d else before.get("public_price")) is not None:
        # 0059: the same refusal as a new item — «بدون سعر» and a price never stand together, and it is said,
        # not dropped in silence (review of 0059)
        raise ValidationFailed(msg("catalog.no_price_with_price"), code="no_price_with_price")
    if d.get("public_price") is not None:
        d["no_price"] = 0            # a price given later clears the deliberate «no price» mark
    if not d:
        return before
    if "hidden" in d and bool(d["hidden"]) != bool(before.get("hidden")):
        ctx.require("items.hidden")          # hiding or showing an item is the hidden-items right (#324 X12)
    if d.get("is_service") and not before.get("is_service") and db.one(
            "SELECT 1 FROM stock_movements WHERE org_id=? AND item_id=? LIMIT 1", (ctx.org_id, item_id)):
        # a service sells with no batch, expiry, recall hold or stock movement, and its past sales would be
        # reversed without stock (#324 S17 / X10)
        raise Conflict(msg("catalog.has_stock"), code="service_has_stock")
    merged = {**before, **d}
    name = merged.get("name_en") or merged.get("name_ar")
    if not name:
        raise ValidationFailed(msg("catalog.item_name_required"))
    if any(k in d for k in ("name_en", "name_ar", "strength", "dosage_form", "pack_size",
                            "manufacturer")):
        p = parse_name(name)
        d["name_norm"] = p.norm
        d["strength_norm"] = strength_norm(merged.get("strength")) or p.strength
        d["dedupe_key"] = dedupe_key(name, merged.get("strength"), merged.get("dosage_form"),
                                     merged["pack_size"], merged.get("manufacturer"))
        if "|dup:" in (before.get("dedupe_key") or ""):
            d["dedupe_key"] += before["dedupe_key"][before["dedupe_key"].index("|dup:"):]
    if "name_ar" in d:
        d["name_ar_norm"] = normalize_text(d.get("name_ar")) or None
    d["updated_at"] = _now()
    sets = ", ".join(f"{k}=?" for k in d)
    outer = db.conn.in_transaction
    with db.transaction():
        seen = matching.before_change(db, ctx.org_id, outer)
        try:
            db.execute(f"UPDATE items SET {sets} WHERE id=? AND org_id=?",
                       (*d.values(), item_id, ctx.org_id))
        except sqlite3.IntegrityError as e:
            raise Conflict(msg("catalog.item_duplicate_on_edit")) from e
        if "public_price" in d and d["public_price"] != before.get("public_price"):
            record_price(db, ctx, item_id, d["public_price"], before.get("public_price"), "manual")
            old = before.get("public_price")
            notify.emit(db, ctx, "price_change", "warning",
                        f"تحديث سعر الجمهور: {merged.get('name_en') or merged.get('name_ar')}",
                        f"{(old or 0) / 100:,.2f} ← {(d['public_price'] or 0) / 100:,.2f} ج", "item", item_id)
        audit.record(db, ctx, "item.update", "item", item_id,
                     before={k: before.get(k) for k in d if k != "updated_at"},
                     after={k: v for k, v in d.items() if k != "updated_at"})
    matching.item_changed(db, ctx.org_id, item_id, seen)
    return get_item(db, ctx, item_id)


def record_price(db: Database, ctx: Context, item_id: str, new_price: int, old_price: int | None,
                 source: str, ref_id: str | None = None) -> None:
    db.execute("INSERT INTO item_price_history (id, org_id, item_id, public_price, previous_price,"
               " source, ref_id, changed_by) VALUES (?,?,?,?,?,?,?,?)",
               (new_id(), ctx.org_id, item_id, new_price, old_price, source, ref_id, ctx.user_id))


def add_barcode(db: Database, ctx: Context, item_id: str, barcode: str) -> str:
    ctx.require("items.write")
    bc = normalize_barcode(barcode)
    if not bc or len(bc) < 6:
        raise ValidationFailed(msg("catalog.barcode_invalid"))
    with db.transaction():
        if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)):
            raise NotFound(msg("catalog.item_not_found"))
        existing = db.one("SELECT item_id FROM item_barcodes WHERE org_id=? AND barcode=?",
                          (ctx.org_id, bc))
        if existing:
            if existing["item_id"] == item_id:
                return bc
            raise Conflict(msg("catalog.barcode_taken"), code="barcode_taken",
                           details={"item_id": existing["item_id"]})
        db.execute("INSERT INTO item_barcodes (org_id, barcode, item_id) VALUES (?,?,?)",
                   (ctx.org_id, bc, item_id))
        audit.record(db, ctx, "item.barcode_add", "item", item_id,
                     after={"barcode": bc, "gtin_valid": valid_gtin(bc)})
    return bc


def add_alias(db: Database, ctx: Context, item_id: str, raw: str, *, supplier_id: str | None = None,
              source: str = "manual", remap_needs_catalogue_right: bool = False) -> None:
    norm = normalize_text(raw)
    if not norm:
        return
    with db.transaction():
        existing = db.one("SELECT item_id FROM item_aliases WHERE org_id=? AND supplier_key=?"
                          " AND alias_norm=?", (ctx.org_id, supplier_id or "", norm))
        if existing:
            if existing["item_id"] != item_id:
                # re-pointing a spelling that already means another item sends every later invoice line to
                # this item, so the purchase screen alone must not be enough for it (review full-2026-12-04, M-041)
                if remap_needs_catalogue_right:
                    ctx.require("items.write")
                # a human re-mapped this spelling: newest confirmation wins, audited
                db.execute("UPDATE item_aliases SET item_id=?, source=?, created_by=? WHERE org_id=?"
                           " AND supplier_key=? AND alias_norm=?",
                           (item_id, source, ctx.user_id, ctx.org_id, supplier_id or "", norm))
                audit.record(db, ctx, "item.alias_remap", "item", item_id,
                             before={"item_id": existing["item_id"]}, after={"alias": raw})
            return
        db.execute("INSERT INTO item_aliases (id, org_id, item_id, supplier_key, alias_norm,"
                   " alias_raw, source, created_by) VALUES (?,?,?,?,?,?,?,?)",
                   (new_id(), ctx.org_id, item_id, supplier_id or "", norm, raw, source, ctx.user_id))


def set_supplier_code(db: Database, ctx: Context, supplier_id: str, code: str, item_id: str) -> None:
    code = str(code).strip()
    if not code:
        return
    with db.transaction():
        db.execute("INSERT INTO supplier_item_codes (org_id, supplier_id, code, item_id)"
                   " VALUES (?,?,?,?) ON CONFLICT(org_id, supplier_id, code)"
                   " DO UPDATE SET item_id=excluded.item_id",
                   (ctx.org_id, supplier_id, code, item_id))


def search_items(db: Database, ctx: Context, q: str, limit: int = 20) -> list[dict]:
    from .search import search
    return search(db, ctx, q, limit)["items"]


def _now() -> str:
    from ..core.accounts import iso, utcnow
    return iso(utcnow())


def item_row(db: Database, ctx: Context, item_id: str) -> dict[str, Any] | None:
    return row_to_dict(db.one("SELECT * FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)))
