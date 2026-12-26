"""Catalog: items, suppliers, barcodes, aliases, supplier codes, price history."""
from __future__ import annotations

import json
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
        raise ValidationFailed(PRICE_CEILING_MESSAGE, code="public_price_over_ceiling", details={"field": "public_price"})
    if price < 0:
        raise ValidationFailed(NEGATIVE_PRICE_REFUSED, code="public_price_negative", details={"field": "public_price"})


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

    def near(c) -> bool:
        if c.reasons == ["price_differs"]:                            # one name, with another price written in it
            return c.score >= DUPLICATE_SCORE * 0.94 - 0.0001
        return c.score >= DUPLICATE_SCORE and not c.reasons
    return [{"item_id": c.item_id, "label": c.label, "score": c.score, "reasons": c.reasons}
            for c in cands if c.item_id != exclude_id and near(c)][:limit]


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
    if d.get("hidden"):
        ctx.require("items.hidden")          # as on an item that is there: it was saved, and answered «غير موجود» to him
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
    if not r or (r["hidden"] and not ctx.can("items.hidden")):          # as the item's card
        raise NotFound(msg("catalog.item_not_found"))
    item = dict(r)
    item["pack_question"] = pack_question(item["dosage_form"], item["name_en"], item["name_ar"])
    item["barcodes"] = [b["barcode"] for b in db.all(
        "SELECT barcode FROM item_barcodes WHERE org_id=? AND item_id=?", (ctx.org_id, item_id))]
    return item


def read_from_names(item: dict) -> dict:
    """The columns an item's names, strength, form and pack decide: what the search and the doubles read."""
    name = item.get("name_en") or item.get("name_ar")
    p = parse_name(name)
    key = dedupe_key(name, item.get("strength"), item.get("dosage_form"), item["pack_size"], item.get("manufacturer"))
    if "|dup:" in (item.get("dedupe_key") or ""):
        key += item["dedupe_key"][item["dedupe_key"].index("|dup:"):]
    return {"name_norm": p.norm, "strength_norm": strength_norm(item.get("strength")) or p.strength, "dedupe_key": key}


def update_item(db: Database, ctx: Context, item_id: str, changes: dict, stock_price: dict | None = None,
                *, require_answer: bool = False, note: dict | None = None) -> dict:
    """`note`: what the audit row says besides the values (a correction of item_fixes.py, or its way back)."""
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
    if d.get("status") == "active" and before["status"] != "active":
        from .merge_items import pairs
        if item_id in pairs(db, ctx.org_id):         # its code and its units are on the other card: only taking the merge back wakes it
            raise Conflict(msg("catalog.merged_item"), code="merged_item")
    if d.get("is_service") and not before.get("is_service") and db.one(
            "SELECT 1 FROM stock_movements WHERE org_id=? AND item_id=? LIMIT 1", (ctx.org_id, item_id)):
        # a service sells with no batch, expiry, recall hold or stock movement, and its past sales would be
        # reversed without stock (#324 S17 / X10)
        raise Conflict(msg("catalog.has_stock"), code="service_has_stock")
    if stock_reprice_on(db, ctx.org_id) and "public_price" in d and stock_price is None and require_answer \
            and stock_price_batches(db, ctx, item_id):
        # review 06/12/2026 on v6: the screen's PATCH says what happens to the shelf. It is asked for here, after
        # items.price and after the price itself was validated, so a person without items.price is refused 403 and
        # a bad price gets its own message, never this one. The same price sent as text is not a change (the line
        # above drops it), so it asks nothing. The check stands outside the price branch on purpose: a patch that
        # adds to that branch then does not collide with this one.
        raise ValidationFailed(msg("catalog.stock_price_required"), code="stock_price_required")
    merged = {**before, **d}
    name = merged.get("name_en") or merged.get("name_ar")
    if not name:
        raise ValidationFailed(msg("catalog.item_name_required"))
    if any(k in d for k in ("name_en", "name_ar", "strength", "dosage_form", "pack_size",
                            "manufacturer")):
        d.update(read_from_names(merged))
    if "name_ar" in d:
        d["name_ar_norm"] = normalize_text(d.get("name_ar")) or None
    d["updated_at"] = _now()
    sets = ", ".join(f"{k}=?" for k in d)
    outer = db.conn.in_transaction
    reprice = None
    with db.transaction():
        seen = matching.before_change(db, ctx.org_id, outer)
        try:
            db.execute(f"UPDATE items SET {sets} WHERE id=? AND org_id=?",
                       (*d.values(), item_id, ctx.org_id))
        except sqlite3.IntegrityError as e:
            raise Conflict(msg("catalog.item_duplicate_on_edit")) from e
        if "public_price" in d and d["public_price"] != before.get("public_price"):
            if d["public_price"] is not None:            # the history keeps prices; «no price» is in the audit row
                record_price(db, ctx, item_id, d["public_price"], before.get("public_price"), "manual")
            if stock_price is not None and stock_reprice_on(db, ctx.org_id):
                reprice = _reprice_stock(db, ctx, item_id, before.get("public_price"), d["public_price"], stock_price)
            old = before.get("public_price")
            notify.emit(db, ctx, "price_change", "warning",
                        f"تحديث سعر الجمهور: {merged.get('name_en') or merged.get('name_ar')}",
                        f"{(old or 0) / 100:,.2f} ← {(d['public_price'] or 0) / 100:,.2f} ج", "item", item_id)
        audit.record(db, ctx, "item.update", "item", item_id,
                     before={k: before.get(k) for k in d if k != "updated_at"},
                     after={**{k: v for k, v in d.items() if k != "updated_at"}, **(note or {}),
                            **({"reprice_id": reprice["reprice_id"]} if note and reprice else {})})
    matching.item_changed(db, ctx.org_id, item_id, seen)
    saved = get_item(db, ctx, item_id)
    if reprice is not None:
        saved["stock_reprice"] = reprice
    elif "public_price" in d and d["public_price"] != before.get("public_price"):
        # review 14/12/2026 F1 (owner: «تعديل السعر من كارت الصنف مبيتطبقش على الرصيد الحالي»): with the owner's
        # switch off, or from a caller that never asked the shelf question, only the card price moved. The answer
        # used to be a bare "saved", which reads as "applied". It now says how much stock still sells at another
        # price. Nothing is repriced here: this is a notice, not a price rule.
        left = stock_price_left(db, ctx, item_id, d["public_price"])
        if left:
            saved["stock_price_left"] = left
            saved["warning"] = stock_price_left_warning(d["public_price"], left, stock_reprice_on(db, ctx.org_id))
    return saved


def stock_price_left(db: Database, ctx: Context, item_id: str, card_price: int | None) -> dict | None:
    """The pharmacy's own stock of an item that sells at a price of its own, different from `card_price`: how many
    batches, how many base units, and at which prices. None when all the stock follows the card."""
    rows = [b for b in stock_price_batches(db, ctx, item_id)
            if b["public_price"] is not None and b["public_price"] != card_price]
    if not rows:
        return None
    return {"batches": len(rows), "qty": sum(int(b["qty"]) for b in rows),
            "prices": sorted({int(b["public_price"]) for b in rows})}


def _egp(piasters: int | None) -> str:
    p = int(piasters or 0)
    return f"{p // 100:,}.{p % 100:02d}"


def stock_price_left_warning(card_price: int | None, left: dict, switch_on: bool) -> str:
    # the sentence comes from the catalog (ar/en) so the English screen reads it in English (review of #792)
    prices = "، ".join(_egp(p) for p in left["prices"][:3]) + (" …" if len(left["prices"]) > 3 else "")
    price, n = _egp(card_price), left["batches"]
    if n == 1 and switch_on:
        return msg("catalog.stock_price_left_one", price=price, prices=prices)
    if n == 1:
        return msg("catalog.stock_price_left_one_off", price=price, prices=prices)
    if switch_on:
        return msg("catalog.stock_price_left_many", price=price, n=n, prices=prices)
    return msg("catalog.stock_price_left_many_off", price=price, n=n, prices=prices)


STOCK_REPRICE_KEY = "stock_reprice"


def stock_reprice_on(db: Database, org_id: str) -> bool:
    """Owner 07/12/2026: moving the new public price onto the stock already on the shelf is money, so the whole
    question is off until he turns it on after trying it. Off = the program's behaviour before it, exactly: a price
    change moves the card price and nothing else, and no screen asks about the shelf."""
    row = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, STOCK_REPRICE_KEY))
    return bool(row) and row["value"] == "1"


def stock_reprice_setting(db: Database, org_id: str) -> dict:
    # review 07/12/2026 on v9: the settings screen warns with this before it is switched off — the batches already
    # repriced stay where they are, and «رجوع» stays possible
    repriced = db.one(
        "SELECT count(DISTINCT entity_id) n FROM (SELECT entity_id, json_extract(after_json,'$.reprice_id') rid"
        "  FROM audit_log"
        "  WHERE org_id=? AND action='item.stock_reprice' ORDER BY seq DESC) t WHERE NOT EXISTS ("
        "  SELECT 1 FROM audit_log r WHERE r.org_id=? AND r.action='item.stock_reprice_revert'"
        "  AND r.entity_id=t.entity_id AND json_extract(r.after_json,'$.reprice_id')=t.rid)", (org_id, org_id))
    return {"stock_reprice": stock_reprice_on(db, org_id), "repriced_items": repriced["n"] if repriced else 0}


def save_stock_reprice(db: Database, ctx: Context, body: dict) -> dict:
    ctx.require("settings.manage")
    # review 07/12/2026 on v9: bool("0") is True — the switch reads what it means, and nothing else opens it
    raw = body.get("stock_reprice")
    on = raw is True or raw == 1 or (isinstance(raw, str) and raw.strip().lower() in ("1", "true", "on"))
    before = stock_reprice_on(db, ctx.org_id)
    with db.transaction():
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, ?, ?)"
                   " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value",
                   (ctx.org_id, STOCK_REPRICE_KEY, "1" if on else "0"))
        audit.record(db, ctx, "settings.stock_reprice", "organization", ctx.org_id,
                     before={"stock_reprice": before}, after={"stock_reprice": on})
    return stock_reprice_setting(db, ctx.org_id)


STOCK_PRICE_MODES = ("keep", "all", "per_batch")


def stock_price_batches(db: Database, ctx: Context, item_id: str) -> list[dict]:
    """The pharmacy's own stock of an item, one row per batch (id '' = stock with no batch), with the price each
    row sells at today (None = it follows the card price). The same rows the purchase-invoice question shows."""
    item = db.one("SELECT untracked_public_price FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    rows = [dict(r) for r in db.all(
        "SELECT sb.batch_key id, b.batch_no, b.expiry_date, b.public_price, sum(sb.qty) qty FROM stock_balances sb"
        " LEFT JOIN batches b ON b.id=sb.batch_key AND b.org_id=sb.org_id"
        " WHERE sb.org_id=? AND sb.item_id=? AND sb.qty>0 AND coalesce(b.owner,'pharmacy')='pharmacy'"
        " GROUP BY sb.batch_key ORDER BY b.expiry_date IS NULL, b.expiry_date, sb.batch_key",
        (ctx.org_id, item_id))]
    for r in rows:
        if not r["id"]:
            r["public_price"] = item["untracked_public_price"] if item else None
    return rows


def _reprice_stock(db: Database, ctx: Context, item_id: str, old_card: int | None, new_card: int,
                   choice: dict) -> dict:
    """Owner 06/12/2026: a changed public price asks the purchase-invoice question about the stock already on the
    shelf. keep = every batch stays at the price it sells at today; all = every batch of the pharmacy's stock goes
    to the new price; per_batch = only the chosen ones. Runs inside update_item's transaction, so a batch can never
    change without its audit row. Each batch whose selling price changes gets its own audit row, and one summary
    row (`reprice_id`) lets `revert_stock_reprice` put the old prices back. Price rules are not touched."""
    mode = choice.get("mode") if isinstance(choice, dict) else None
    if mode not in STOCK_PRICE_MODES:
        raise ValidationFailed(msg("catalog.stock_price_mode"))
    ctx.require("items.price")
    batches = stock_price_batches(db, ctx, item_id)
    ids = {b["id"] for b in batches}
    chosen = choice.get("batches") or []
    if mode != "per_batch":
        chosen = []
    if not isinstance(chosen, list) or any(not isinstance(b, str) or b not in ids for b in chosen):
        raise ValidationFailed(msg("catalog.stock_price_batches"))
    reprice_id = new_id()
    changed = []
    for b in batches:
        old = b["public_price"] if b["public_price"] is not None else old_card
        new = new_card if (mode == "all" or b["id"] in chosen) else old
        if not b["id"]:
            if new != b["public_price"]:
                db.execute("UPDATE items SET untracked_public_price=? WHERE id=? AND org_id=?",
                           (new, item_id, ctx.org_id))
        elif new != b["public_price"]:
            db.execute("UPDATE batches SET public_price=? WHERE id=? AND org_id=?", (new, b["id"], ctx.org_id))
        if new != old or new != b["public_price"]:
            # review 06/12/2026 on v5: «keep» on a batch that followed the card price (stored NULL) writes the old
            # card price into it. The selling price did not move, but the stored one did: it is recorded here, so it
            # has its own audit row and «رجوع» can put the NULL back.
            changed.append({"batch_id": b["id"], "batch_no": b["batch_no"], "expiry_date": b["expiry_date"],
                            "qty": b["qty"], "old": old, "new": new, "stored_old": b["public_price"],
                            "pinned": new == old})
    for c in changed:
        audit.record(db, ctx, "batch.price_change", "batch" if c["batch_id"] else "item",
                     c["batch_id"] or item_id,
                     before={"price": c["old"], "item_id": item_id, "batch_no": c["batch_no"]},
                     after={"price": c["new"], "reprice_id": reprice_id, "mode": mode})
    audit.record(db, ctx, "item.stock_reprice", "item", item_id,
                 before={"card": old_card},
                 after={"reprice_id": reprice_id, "mode": mode, "card": new_card, "batches": changed})
    return {"reprice_id": reprice_id, "mode": mode, "changed": changed}


def revert_stock_reprice(db: Database, ctx: Context, item_id: str, reprice_id: str) -> dict:
    """Puts back the prices one stock repricing changed. A batch whose price was changed again since is left
    alone and reported; the card price goes back only if it still is the one that change set."""
    ctx.require("items.price")
    if not db.one("SELECT 1 FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id)):
        raise NotFound(msg("catalog.item_not_found"))
    row = db.one("SELECT before_json, after_json FROM audit_log WHERE org_id=? AND action='item.stock_reprice' AND entity_id=?"
                 " AND json_extract(after_json,'$.reprice_id')=?", (ctx.org_id, item_id, reprice_id))
    if not row:
        raise NotFound(msg("catalog.reprice_not_found"))
    latest = db.one("SELECT json_extract(after_json,'$.reprice_id') rid FROM audit_log"
                    " WHERE org_id=? AND action='item.stock_reprice' AND entity_id=? ORDER BY seq DESC LIMIT 1",
                    (ctx.org_id, item_id))
    if not latest or latest["rid"] != reprice_id:
        # review 06/12/2026 on v5: taking back an older change put the shelf and the card at two prices. Only the
        # newest change is still the one in force, so only it can be undone.
        raise Conflict(msg("catalog.reprice_not_latest"), code="reprice_not_latest")
    if db.one("SELECT 1 FROM audit_log WHERE org_id=? AND action='item.stock_reprice_revert' AND entity_id=?"
              " AND json_extract(after_json,'$.reprice_id')=?", (ctx.org_id, item_id, reprice_id)):
        raise Conflict(msg("catalog.reprice_already_reverted"), code="already_reverted")
    data = json.loads(row["after_json"])
    old_card = json.loads(row["before_json"]).get("card")
    card = db.one("SELECT public_price FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))["public_price"]
    card_back = data.get("card") is not None and card == data["card"] and old_card != card
    card_after = old_card if card_back else card      # the card the shelf reads once this revert is done
    restored, skipped = [], []
    with db.transaction():
        for c in data["batches"]:
            if c["batch_id"]:
                cur = db.one("SELECT public_price FROM batches WHERE id=? AND org_id=?", (c["batch_id"], ctx.org_id))
                cur_price = cur["public_price"] if cur else None
            else:
                row_item = db.one("SELECT untracked_public_price p FROM items WHERE id=? AND org_id=?",
                                  (item_id, ctx.org_id))
                if not row_item:                 # the item was removed since: a refusal, not a crash
                    raise NotFound(msg("catalog.item_not_found"))
                cur_price = row_item["p"]
            if cur_price != c["new"]:
                skipped.append(c)
                continue
            # Codex on #676 (07/12/2026): a batch that followed the card price stores NULL, and this revert is the
            # only writer that can put a NULL back. NULL is right only while the card still is the price the batch
            # followed; if another path has priced the card since (an approved purchase invoice, an import, the
            # card's own field), NULL would make the shelf sell at the new card price — the run said it went back to
            # 69.00 while the sale read 80.00. So the price it actually sold at is written, not the NULL.
            stored = c["stored_old"]
            if stored is None and c["old"] is not None and card_after != c["old"]:
                stored = c["old"]
            if c["batch_id"]:
                db.execute("UPDATE batches SET public_price=? WHERE id=? AND org_id=?",
                           (stored, c["batch_id"], ctx.org_id))
            else:
                db.execute("UPDATE items SET untracked_public_price=? WHERE id=? AND org_id=?",
                           (stored, item_id, ctx.org_id))
            audit.record(db, ctx, "batch.price_change", "batch" if c["batch_id"] else "item",
                         c["batch_id"] or item_id,
                         before={"price": c["new"], "item_id": item_id, "batch_no": c["batch_no"]},
                         after={"price": c["old"], "reverted": reprice_id})
            restored.append(c)
        # review 06/12/2026 on v7: the card may have been priced again since by another path (an approved purchase
        # invoice, an import). The batches still go back, but the card does not: the answer says so, so the screen
        # can say it too instead of telling the person everything came back.
        card_changed_since = data.get("card") is not None and card != data["card"] and card != old_card
        if card_back:
            db.execute("UPDATE items SET public_price=?, updated_at=? WHERE id=? AND org_id=?",
                       (old_card, _now(), item_id, ctx.org_id))
            if old_card is not None:        # the price history needs a price; the audit row below has the rest
                record_price(db, ctx, item_id, old_card, card, "revert", reprice_id)
            audit.record(db, ctx, "item.update", "item", item_id, before={"public_price": card},
                         after={"public_price": old_card, "reverted": reprice_id})
            card_back = True
        audit.record(db, ctx, "item.stock_reprice_revert", "item", item_id,
                     before=None, after={"reprice_id": reprice_id, "restored": len(restored), "skipped": len(skipped),
                           "card_restored": card_back})
    return {"restored": restored, "skipped": skipped, "card_restored": card_back,
            "card_changed_since": card_changed_since}


def record_price(db: Database, ctx: Context, item_id: str, new_price: int, old_price: int | None,
                 source: str, ref_id: str | None = None) -> None:
    db.execute("INSERT INTO item_price_history (id, org_id, item_id, public_price, previous_price,"
               " source, ref_id, changed_by) VALUES (?,?,?,?,?,?,?,?)",
               (new_id(), ctx.org_id, item_id, new_price, old_price, source, ref_id, ctx.user_id))


def add_barcode(db: Database, ctx: Context, item_id: str, barcode: str, *, note: dict | None = None) -> str:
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
                     after={"barcode": bc, "gtin_valid": valid_gtin(bc), **(note or {})})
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
