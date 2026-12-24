"""U3-1: correcting a wrong pack size on an item that already has stock (e.g. RANXAPIN 21TAB entered as 6 strips,
really 3).

Stock is kept in base units counted with the old pack size, so changing the number alone would mis-state every
balance and every unit price. A correction therefore converts, in one transaction, with its audit row:
- every lot's balance: new = old × new_pack / old_pack (the boxes on the shelf stay the same boxes). If a lot holds
  a part of a box that does not convert to whole units, the correction is refused: count that item first;
- the average cost per base unit (× old / new), so the cost of a box does not change;
- min / max stock (base units), half up;
- the pack size itself.
Each balance change is an append-only 'adjustment' movement (ref_type 'pack_fix') with the reason.

Refused while the item is on an unfinished sale or in an open stock count (both hold base units of the old size).
After it, a return or void of a sale completed before the correction, or the cancel of a purchase approved before
it, would put back old-size units; `inventory.service.post_movement` refuses those (`guard_reversal`).
What the ledger wrote before it stays as it was written, in the older pack's units: whoever adds up past sales takes the
difference from `sold_before`, and whoever compares with a past cost asks `cost_now` (the order asked for a twenty-fourth
of what had been sold, and the next purchase at the same price was stopped as a strange one).
Open credit invoices that sold the item are only counted and shown (U3-1): their money does not change.
"""
from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction

from ..core import audit
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database
from ..inventory import service as inv

ACTION = "item.pack_corrected"
# in the select list of a reader of past figures (its parameter: the pharmacy): was any pack ever corrected? Nearly always none,
# and then nothing else is asked
ANY_SQL = f"(SELECT count(*) FROM audit_log WHERE org_id=? AND action='{ACTION}')"


def _half_up_scale(q: int, num: int, den: int) -> int:
    return (2 * q * num + den) // (2 * den)


def preview(db: Database, ctx: Context, item_id: str, new_pack: int) -> dict:
    """What a correction would do, without doing it."""
    ctx.require("items.write")
    ctx.require("inventory.adjust")
    it = db.one("SELECT id, pack_size, base_unit_name, min_stock, max_stock, is_service, hidden FROM items"
                " WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):
        raise NotFound("الصنف غير موجود")
    if not isinstance(new_pack, int) or isinstance(new_pack, bool) or not 1 <= new_pack <= 10000:
        raise ValidationFailed("عدد الوحدات في العبوة لازم يكون رقم صحيح من 1 لـ 10000")
    old = it["pack_size"]
    if new_pack == old:
        raise ValidationFailed("ده نفس عدد الوحدات الحالي")
    lots = db.all("SELECT branch_id, batch_key, qty FROM stock_balances WHERE org_id=? AND item_id=? AND qty<>0",
                  (ctx.org_id, item_id))
    bad = [dict(l) for l in lots if (l["qty"] * new_pack) % old]
    from ..reports.item_health import open_credit_sales
    return {"item_id": item_id, "old_pack": old, "new_pack": new_pack, "unit": it["base_unit_name"],
            "lots": [{**dict(l), "new_qty": l["qty"] * new_pack // old} for l in lots if not (l["qty"] * new_pack) % old],
            "not_whole": bad,
            "drafts": db.one("SELECT count(DISTINCT s.id) n FROM sales s JOIN sale_lines l ON l.sale_id=s.id"
                             " WHERE s.org_id=? AND l.org_id=? AND l.item_id=? AND s.status='draft'",
                             (ctx.org_id, ctx.org_id, item_id))["n"],
            "counting": db.one("SELECT count(DISTINCT c.id) n FROM count_sessions c JOIN count_entries e ON e.session_id=c.id"
                               " WHERE c.org_id=? AND e.org_id=? AND e.item_id=? AND c.status='open'",
                               (ctx.org_id, ctx.org_id, item_id))["n"],
            "open_credit": open_credit_sales(db, ctx, item_id)}


def correct_pack(db: Database, ctx: Context, item_id: str, new_pack: int, reason: str,
                 *, expected_pack: int | None = None, base_unit_name: str | None = None) -> dict:
    reason = reason.strip()[:200] if isinstance(reason, str) else ""
    if len(reason) < 3:
        raise ValidationFailed("اكتب سبب التصحيح")
    if base_unit_name is not None:
        if not isinstance(base_unit_name, str) or not 1 <= len(base_unit_name.strip()) <= 30:
            raise ValidationFailed("اكتب اسم الوحدة الصغيرة (من 1 لـ 30 حرف)")
        base_unit_name = base_unit_name.strip()
    with db.transaction():
        if expected_pack is not None:
            ctx.require("items.write")
            ctx.require("inventory.adjust")
            item = db.one("SELECT pack_size, hidden, is_service FROM items WHERE org_id=? AND id=?",
                          (ctx.org_id, item_id))
            if not item or (item["hidden"] and not ctx.can("items.hidden")):
                raise NotFound("الصنف غير موجود")
            if type(expected_pack) is not int or item["pack_size"] != expected_pack or item["is_service"]:
                raise Conflict("بيانات العبوة اتغيرت؛ افتح الصنف من جديد", code="stale_pack")
        p = preview(db, ctx, item_id, new_pack)
        if p["drafts"]:
            raise Conflict("الصنف موجود في فاتورة بيع لسه ما اتقفلتش: اقفلها أو احذف السطر الأول", code="pack_in_draft")
        if p["counting"]:
            raise Conflict("الصنف في جرد مفتوح: اعتمد الجرد أو الغيه الأول", code="pack_in_count")
        # Codex on #620: a hospital lot keeps its own cost per unit; a pack fix would re-cost it at the pharmacy's
        # average. Refused while the hospital's store holds the item (rare; its stock is moved or sold first)
        if any(r["name"] == "owner" for r in db.all("PRAGMA table_info(batches)")) and db.one(
                "SELECT 1 FROM stock_balances sb JOIN batches b ON b.id=sb.batch_key AND b.org_id=sb.org_id"
                " WHERE sb.org_id=? AND sb.item_id=? AND sb.qty<>0 AND b.owner='hospital' LIMIT 1", (ctx.org_id, item_id)):
            raise Conflict("الصنف ليه رصيد في مخزن مستشفى الحكمة: تصحيح العبوة بعد ما رصيد المستشفى منه يخلص",
                           code="pack_hospital_stock")
        if any(l["qty"] < 0 for l in p["lots"]):
            raise Conflict("فيه رصيد بالسالب على الصنف ده: اعمل جرد للصنف الأول وبعدين صحّح العبوة", code="pack_negative")
        if p["not_whole"]:
            raise Conflict("فيه رصيد مايتحولش لوحدات كاملة بالعبوة الجديدة (علبة مفتوحة): اعمل جرد للصنف الأول وبعدين صحّح العبوة",
                           code="pack_not_whole", details={"lots": p["not_whole"]})
        old = p["old_pack"]
        # the ledger position before the correction: receipts are ordered by it, never by timestamps of different
        # precision (Codex P2 on #420)
        seq = db.one("SELECT coalesce(max(rowid),0) s FROM stock_movements WHERE org_id=?", (ctx.org_id,))["s"]
        for l in p["lots"]:
            delta = l["new_qty"] - l["qty"]
            if delta:
                cost = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                              (ctx.org_id, l["branch_id"], item_id))
                inv.post_movement(db, ctx, item_id=item_id, qty_delta=delta, movement_type="adjustment",
                                  batch_id=l["batch_key"] or None, branch_id=l["branch_id"],
                                  unit_cost=Decimal(cost["avg_cost"]) if cost else None, ref_type="pack_fix",
                                  ref_id=item_id, note=f"تصحيح العبوة {old} ← {new_pack}: {reason}",
                                  reason="entry_error")
        inv.rescale_avg_cost(db, ctx.org_id, item_id, old, new_pack)
        it = db.one("SELECT min_stock, max_stock FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
        mn = _half_up_scale(it["min_stock"] or 0, new_pack, old)
        mx = None if it["max_stock"] is None else _half_up_scale(it["max_stock"], new_pack, old)
        # the item's identity includes its pack size (Codex P2 on #420): recomputed, keeping a deliberate duplicate suffix
        from .normalize import dedupe_key
        row = db.one("SELECT name_en, name_ar, strength, dosage_form, manufacturer, dedupe_key FROM items WHERE id=? AND org_id=?",
                     (item_id, ctx.org_id))
        key = dedupe_key(row["name_en"] or row["name_ar"], row["strength"], row["dosage_form"], new_pack, row["manufacturer"])
        if "|dup:" in (row["dedupe_key"] or ""):
            key += row["dedupe_key"][row["dedupe_key"].index("|dup:"):]
        if db.one("SELECT 1 FROM items WHERE org_id=? AND dedupe_key=? AND id<>?", (ctx.org_id, key, item_id)):
            raise Conflict("فيه صنف تاني بنفس الاسم والعبوة الجديدة: ادمجهم الأول أو فرّق الاسم", code="pack_duplicate")
        new_unit = base_unit_name or p["unit"]
        db.execute("UPDATE items SET pack_size=?, base_unit_name=?, min_stock=?, max_stock=?, dedupe_key=?,"
                   " updated_at=? WHERE id=? AND org_id=?",
                   (new_pack, new_unit, mn, mx, key, inv._now(), item_id, ctx.org_id))
        audit.record(db, ctx, ACTION, "item", item_id, {"pack_size": old, "base_unit_name": p["unit"]},
                     {"pack_size": new_pack, "base_unit_name": new_unit, "reason": reason, "lots": len(p["lots"]), "open_credit": p["open_credit"],
                      "ledger_seq": seq})
    return {**p, "done": True}


def corrected_at(db: Database, org_id: str, item_id: str) -> str | None:
    r = db.one("SELECT max(at) a FROM audit_log WHERE org_id=? AND entity_type='item' AND entity_id=? AND action=?",
               (org_id, item_id, ACTION))
    return r["a"] if r else None


def corrected_seq(db: Database, org_id: str, item_id: str) -> int:
    """The ledger position (stock_movements rowid) just before the latest correction of this item."""
    r = db.one("SELECT after_json FROM audit_log WHERE org_id=? AND entity_type='item' AND entity_id=? AND action=?"
               " ORDER BY at DESC, rowid DESC LIMIT 1", (org_id, item_id, ACTION))
    try:
        return int(json.loads(r["after_json"]).get("ledger_seq") or 0) if r else 0
    except (TypeError, ValueError):
        return 0


def cost_now(movement, pack: int, older: list[tuple[int, int, str]]) -> Decimal:
    """The unit cost of a past movement (its `unit_cost` and its rowid as `position`) for one unit of today's `pack`: the box
    bought at 227.52 before it was corrected to 24 sachets cost 9.48 a sachet. `older`: the item's own from older_packs()."""
    cost = Decimal(movement["unit_cost"])
    then = next((was for upto, was, _ in older if movement["position"] <= upto), pack)
    return cost if then == pack else cost * then / pack


def older_packs(db: Database, org_id: str, item_ids=None) -> dict[str, list[tuple[int, int, str]]]:
    """{item: [(ledger position just before a correction, the pack until then, when), ...]}, oldest first."""
    ids = None if item_ids is None else json.dumps(list(item_ids))
    out: dict[str, list[tuple[int, int, str]]] = {}
    for r in db.all("SELECT entity_id, before_json, after_json, at FROM audit_log WHERE org_id=? AND action=?"
                    " AND (? IS NULL OR entity_id IN (SELECT value FROM json_each(?))) ORDER BY at, rowid", (org_id, ACTION, ids, ids)):
        try:
            out.setdefault(r["entity_id"], []).append(
                (int(json.loads(r["after_json"])["ledger_seq"]), max(1, int(json.loads(r["before_json"])["pack_size"])), r["at"]))
        except (TypeError, ValueError, KeyError):       # a record that does not say where it stands moves nothing
            continue
    return out


def _packs(db: Database, org_id: str, item_ids) -> dict[str, int]:
    return {r["id"]: max(1, int(r["pack_size"] or 1)) for r in db.all(
        "SELECT id, pack_size FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))", (org_id, json.dumps(list(item_ids))))}


def _micro(at: str) -> str:
    """A time as text, to the microsecond: the database's own default writes three digits, the audit six."""
    return at.rstrip("Z").ljust(26, "0")


def uploaded_now(db: Database, org_id: str, rows) -> list[dict]:
    """Months of sales uploaded for the forecast (rows of consumption_history: `item_id`, `qty_base`, `created_at`, ANY_SQL as
    `corrected`), each in the units of the pack its item has today. What was uploaded stays as it was written and is converted here, exact:
    a figure rounded at the correction was gone for good (one unit of a box of 24 became no box; Codex on 941)."""
    rows = [dict(r) for r in rows]
    older = older_packs(db, org_id, {r["item_id"] for r in rows}) if rows and rows[0]["corrected"] else {}
    now = _packs(db, org_id, older) if older else {}
    for r in rows:
        then = next((was for _, was, at in older.get(r["item_id"], ()) if _micro(r["created_at"]) < _micro(at)), None)
        if then and r["item_id"] in now:
            r["qty_base"] = Fraction(r["qty_base"] * now[r["item_id"]], then)
    return rows


def sold_before(db: Database, ctx: Context, since: str, until: str | None = None, *, item_ids=None, part: str = "''",
                part_args=(), own_lots: str = "") -> dict[tuple[str, str], Fraction]:
    """What to add to the units sold from `since` (up to `until`) to have them in the units of today's pack: ten boxes sold
    while the card said «box of 1» are 240 sachets once it says 24, so 230 more than the ledger's 10. Net of returns, by item
    and by `part` (an SQL expression on the movement m: its month); `own_lots`: a condition on its lot b. Only corrected items
    are in the answer, and nothing of the ledger is changed."""
    older = older_packs(db, ctx.org_id, item_ids)
    if not older:
        return {}
    now = _packs(db, ctx.org_id, older)
    spans = [(iid, start, upto, pack) for iid, steps in older.items() if iid in now
             for start, (upto, pack, _) in zip([0, *(upto for upto, _, _ in steps)], steps) if pack != now[iid]]
    out: dict[tuple[str, str], Fraction] = {}
    for r in db.all(
            f"SELECT m.item_id i, {part} p, json_extract(j.value,'$[3]') pack, -sum(m.qty_delta) units FROM json_each(?) j"
            " CROSS JOIN stock_movements m LEFT JOIN batches b ON b.id=m.batch_id WHERE m.org_id=? AND m.branch_id=?"
            " AND m.item_id=json_extract(j.value,'$[0]') AND m.rowid>json_extract(j.value,'$[1]')"
            " AND m.rowid<=json_extract(j.value,'$[2]') AND m.movement_type IN ('sale','sale_return') AND m.created_at>=?"
            " AND (? IS NULL OR m.created_at<?)" + own_lots + " GROUP BY m.item_id, p, pack",
            (*part_args, json.dumps(spans), ctx.org_id, ctx.branch_id, since, until, until)):
        key = (r["i"], r["p"])
        out[key] = out.get(key, Fraction(0)) + int(r["units"]) * (Fraction(now[r["i"]], r["pack"]) - 1)
    return out


def _received_before(db: Database, org_id: str, item_id: str, batch_id: str | None) -> bool:
    return bool(db.one("SELECT 1 FROM stock_movements WHERE org_id=? AND item_id=? AND coalesce(batch_id,'')=?"
                       " AND qty_delta>0 AND coalesce(ref_type,'')<>'pack_fix' AND rowid<=? LIMIT 1",
                       (org_id, item_id, batch_id or "", corrected_seq(db, org_id, item_id))))


def lot_before_correction(db: Database, org_id: str, item_id: str, batch_id: str | None) -> bool:
    """Was this lot received before the item's latest pack correction? Its receipts then count in units of the old size, so nothing
    of it goes back to a supplier (`guard_reversal` refuses that at the ledger): whoever offers such a return says so first."""
    return bool(corrected_at(db, org_id, item_id)) and _received_before(db, org_id, item_id, batch_id)


def guard_reversal(db: Database, org_id: str, item_id: str, movement_type: str, ref_type: str | None,
                   ref_id: str | None, batch_id: str | None = None) -> None:
    """After a pack correction, refuses what would count in old-size units:
    - a return or void of a sale completed before it (its allocations are old units), an E-Stock return (its
      earlier program returns are old units);
    - a supplier return or a purchase cancel touching a lot that was received before it (the lot's receipts that
      limit those are old units; U3-1 review P1). A lot received after the correction is fine."""
    if movement_type not in ("sale_return", "purchase_reversal", "supplier_return"):
        return
    fixed = corrected_at(db, org_id, item_id)
    if not fixed:
        return
    msg = ("عدد الوحدات في عبوة الصنف ده اتصحح بعد العملية دي، فكمياتها القديمة مش هترجع صح."
           " رجّع الكمية بتسوية مخزون أو بجرد للصنف")
    if movement_type == "sale_return":
        if ref_type == "estock_sale_return":
            raise Conflict(msg, code="pack_corrected_after")
        if ref_type in ("sale", "sale_void") and ref_id:
            doc = db.one("SELECT completed_at d FROM sales WHERE id=? AND org_id=?", (ref_id, org_id))
            if doc and doc["d"] and doc["d"] < fixed:
                raise Conflict(msg, code="pack_corrected_after")
        return
    if _received_before(db, org_id, item_id, batch_id):
        raise Conflict("التشغيلة دي اتستلمت قبل تصحيح عدد الوحدات في العبوة، فمينفعش ترجع للمورد أو تتلغي فاتورتها"
                       " بالكميات القديمة. اعملها بتسوية مخزون", code="pack_corrected_after")
