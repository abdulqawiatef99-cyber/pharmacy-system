"""Item card: everything about one item on one screen, sections (أقسام), shortage mark."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..core import audit, notify
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database, new_id
from .normalize import pack_question, valid_gtin
from ..core.clock import local_month_sql, local_today, paper_day_sql

DEFAULT_CATEGORIES = [            # name, no_return, mark — the owner edits these freely
    ("أدوية", 0, None), ("حقن", 0, "injection"), ("ثلاجة", 1, "fridge"),
    ("عناية واستعمال شخصي", 1, None), ("مستحضرات تجميل", 0, None),
    ("مستلزمات طبية", 0, None), ("ألبان وأغذية أطفال", 0, None),
]
MARKS = (None, "fridge", "injection")


def ensure_default_categories(db: Database) -> int:
    n = 0
    for o in db.all("SELECT id FROM organizations"):
        if db.one("SELECT 1 FROM categories WHERE org_id=? LIMIT 1", (o["id"],)):
            continue
        with db.transaction():
            for i, (name, nr, mark) in enumerate(DEFAULT_CATEGORIES):
                db.execute("INSERT INTO categories (id, org_id, name, no_return, mark, sort) VALUES (?,?,?,?,?,?)",
                           (new_id(), o["id"], name, nr, mark, i))
        n += 1
    return n


# -------------------------------------------------------------------------- sections
def list_categories(db: Database, ctx: Context) -> list[dict]:
    ctx.require("items.read")
    return [dict(r) for r in db.all(
        "SELECT c.*, (SELECT count(*) FROM items i WHERE i.category_id=c.id AND i.status='active') items"
        " FROM categories c WHERE c.org_id=? ORDER BY c.is_active DESC, c.sort, c.name", (ctx.org_id,))]


def save_category(db: Database, ctx: Context, data: dict, cat_id: str | None = None) -> dict:
    ctx.require("items.write")
    name = str(data.get("name", "")).strip()
    mark = data.get("mark") or None
    if mark not in MARKS:
        raise ValidationFailed("العلامة غير صحيحة")
    before = None
    if cat_id:
        before = db.one("SELECT * FROM categories WHERE id=? AND org_id=?", (cat_id, ctx.org_id))
        if not before:
            raise NotFound("القسم غير موجود")
        before = dict(before)
    no_return = int(bool(data.get("no_return"))) if "no_return" in data else (before["no_return"] if before else 0)
    if (before["no_return"] if before else 0) != no_return:
        ctx.require("items.no_return")
    if not name and before:
        name = before["name"]
    if len(name) < 2:
        raise ValidationFailed("اكتب اسم القسم")
    active = int(bool(data.get("is_active", 1)))
    with db.transaction():
        try:
            if before:
                db.execute("UPDATE categories SET name=?, no_return=?, mark=?, is_active=? WHERE id=?",
                           (name, no_return, mark, active, cat_id))
            else:
                cat_id = new_id()
                db.execute("INSERT INTO categories (id, org_id, name, no_return, mark, sort) VALUES"
                           " (?,?,?,?,?, (SELECT coalesce(max(sort),0)+1 FROM categories WHERE org_id=?))",
                           (cat_id, ctx.org_id, name, no_return, mark, ctx.org_id))
        except Exception as e:
            if "UNIQUE" in str(e):
                raise Conflict("يوجد قسم بالاسم نفسه") from e
            raise
        after = {"name": name, "no_return": no_return, "mark": mark, "is_active": active}
        audit.record(db, ctx, "category.save", "category", cat_id, before=before, after=after)
        if (before["no_return"] if before else 0) != no_return:
            notify.emit(db, ctx, "no_return_change", "warning",
                        f"قسم «{name}» أصبح {'لا يُقبل إرجاعه' if no_return else 'يُقبل إرجاعه عاديًا'}", None, "category", cat_id)
    return dict(db.one("SELECT * FROM categories WHERE id=?", (cat_id,)))


def require_category_for_new(db: Database, ctx: Context, cat_id: str) -> dict:
    """The section a new item goes into, checked before the item itself is built: an unknown or closed section
    refuses the whole item (404), and a no-return one is the owner's right (403). Both are the section's answer
    and come before any rule about the item's own fields, so a person who may not put an item in that section
    is told that — not that the price is missing (0059 v6, the pharmacist case)."""
    ctx.require("items.write")
    target = db.one("SELECT * FROM categories WHERE id=? AND org_id=? AND is_active=1", (cat_id, ctx.org_id))
    if not target:
        raise NotFound("القسم غير موجود")
    if target["no_return"]:
        ctx.require("items.no_return")
    return dict(target)


MOVE_MAX = 500          # items moved by one call


def set_category(db: Database, ctx: Context, item_ids: list[str], cat_id: str | None, *, run: str | None = None, undo: bool = False, hand: bool = False) -> int:
    """Put items in a section. Moving an item into or out of a no-return section changes
    what can be returned, so that needs the owner's permission.
    `run`: the sitting this belongs to (suggest_sections.py): the audit row then says where each item was, so that it can go back.
    `undo`: back to where they were, though that section was closed before or since. `hand`: a person chose this section himself.
    A hidden item is nobody's but the owner's."""
    ctx.require("items.write")
    if not isinstance(item_ids, list) or not item_ids or len(item_ids) > MOVE_MAX:
        raise ValidationFailed("اختر الأصناف (حتى 500 مرة واحدة)")
    target = None
    if cat_id:
        target = db.one("SELECT * FROM categories WHERE id=? AND org_id=?" + ("" if undo else " AND is_active=1"), (cat_id, ctx.org_id))
        if not target:
            raise NotFound("القسم غير موجود")
    marks, seen = ",".join("?" * len(item_ids)), "" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0"
    rows = db.all(f"SELECT i.id, i.category_id was, coalesce(c.no_return,0) nr FROM items i LEFT JOIN categories c ON c.id=i.category_id"
                  f" WHERE i.org_id=? AND i.id IN ({marks}){seen}", (ctx.org_id, *item_ids))
    if len(rows) != len(set(item_ids)):
        raise NotFound("يوجد صنف غير موجود")
    new_nr = target["no_return"] if target else 0
    if any(r["nr"] != new_nr for r in rows):
        ctx.require("items.no_return")
    with db.transaction():
        db.execute(f"UPDATE items SET category_id=? WHERE org_id=? AND id IN ({marks})", (cat_id, ctx.org_id, *item_ids))
        audit.record(db, ctx, "item.category", "category", cat_id, after={"items": len(rows)} if run is None else {
            "items": len(rows), "run": run, "moves": [[r["id"], r["was"]] for r in rows], **({"undo": True} if undo else {"hand": True} if hand else {})})
    return len(rows)


def set_shortage(db: Database, ctx: Context, item_id: str, on: bool) -> None:
    ctx.require("items.write")
    with db.transaction():
        n = db.execute("UPDATE items SET shortage_at=?, shortage_by=? WHERE id=? AND org_id=?",
                       ((local_today().isoformat(), ctx.user_id) if on else (None, None)) + (item_id, ctx.org_id)).rowcount
        if not n:
            raise NotFound("الصنف غير موجود")
        audit.record(db, ctx, "item.shortage", "item", item_id, after={"on": bool(on)})


# -------------------------------------------------------------------------- the card
def card(db: Database, ctx: Context, item_id: str, today: date | None = None, *,
         recent_purchases: bool = False) -> dict:
    ctx.require("items.read")
    it = db.one("SELECT i.*, c.name category, c.no_return, c.mark FROM items i LEFT JOIN categories c"
                " ON c.id=i.category_id WHERE i.id=? AND i.org_id=?", (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):
        raise NotFound("الصنف غير موجود")
    out = dict(it)
    out["pack_question"] = pack_question(it["dosage_form"], it["name_en"], it["name_ar"])
    out["barcodes"] = [{"code": b["barcode"], "gtin": valid_gtin(b["barcode"])} for b in db.all(
        "SELECT barcode FROM item_barcodes WHERE org_id=? AND item_id=? ORDER BY barcode", (ctx.org_id, item_id))]
    branch = ctx.branch_id
    if ctx.can("inventory.read") and branch:
        out["batches"] = [dict(r) for r in db.all(
            "SELECT sb.qty, nullif(sb.batch_key,'') batch_id, b.batch_no, b.expiry_date, b.public_price,"
            " coalesce(b.owner,'pharmacy') owner,"
            " (SELECT s.name FROM stock_movements m JOIN purchase_invoices p ON p.id=m.ref_id"
            "  JOIN suppliers s ON s.id=p.supplier_id WHERE m.org_id=sb.org_id AND m.branch_id=sb.branch_id"
            "  AND m.item_id=sb.item_id AND m.batch_id=b.id AND m.movement_type='purchase'"   # the item's moves only (#113)
            "  ORDER BY m.rowid DESC LIMIT 1) supplier"
            " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
            " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND sb.qty<>0"
            " ORDER BY b.expiry_date IS NULL, b.expiry_date", (ctx.org_id, branch, item_id))]
        from ..reports import cost_per_lot
        own = cost_per_lot.of_item(db, ctx, item_id)      # ADR-032: each lot's boxes at their own cost, once that is the way
        if own is not None:
            for b in out["batches"]:
                b["boxes"] = own.get(b["batch_id"] or "", [])
        # what can be sold: not the hospital's lots, not expired ones (review M-009); and what is held in all,
        # expired lots included, so the card's balance agrees with the expiry report
        from ..sales.service import local_today
        q = db.one(
            f"SELECT coalesce(sum(CASE WHEN b.expiry_date IS NULL OR {LAST_DAY}>=? THEN sb.qty ELSE 0 END),0) q,"
            f" coalesce(sum(CASE WHEN b.expiry_date IS NOT NULL AND {LAST_DAY}<? THEN sb.qty ELSE 0 END),0) x"
            " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
            " WHERE sb.org_id=? AND sb.branch_id=? AND sb.item_id=? AND sb.qty<>0"
            " AND coalesce(b.owner,'pharmacy')='pharmacy'",
            (local_today().isoformat(), local_today().isoformat(), ctx.org_id, branch, item_id))
        from ..recalls.service import held_back
        out["recalled_qty"] = held_back(db, ctx, branch, [item_id]).get(item_id, {"units": 0})["units"]
        out["stock_qty"], out["expired_qty"] = q["q"] - out["recalled_qty"], q["x"]
        out["on_hand_qty"] = q["q"] + q["x"]
        # owner 04/12/2026: the Hikma hospital's store shown on its own line, never added to the pharmacy's
        from ..inventory import hospital_store
        out["hospital_qty"] = hospital_store.item_qty(db, ctx, item_id)
    from .service import stock_reprice_on
    if ctx.can("items.price") and stock_reprice_on(db, ctx.org_id):
        # review 06/12/2026 on v5: the batches above are this branch's, but a repricing covers every branch. The
        # person who may change the price is asked about exactly what it would touch, not about this branch alone.
        from .service import stock_price_batches
        out["reprice_stock"] = stock_price_batches(db, ctx, item_id)
    # the plan's own source (demand.monthly): the old program's sales up to the move, the program's own from it, each
    # once. A light bar is a month that only the old program sold in
    from ..procurement import demand
    m = demand.monthly(db, ctx, months=12, today=today, item_id=item_id)
    qty = {mo: c["units"] for mo, c in m["items"].get(item_id, {}).items()}
    own = {mo for mo in m["months"] if m["cutoff"] and mo >= m["cutoff"][:7]}
    # a service is sold without a stock movement: its sales are its sale lines. It may become an ordinary item later, and an
    # item that has moved never becomes a service (update_item): so they are the sales from before its first movement
    moved = db.one("SELECT created_at t FROM stock_movements WHERE org_id=? AND branch_id=? AND item_id=? ORDER BY rowid LIMIT 1",
                   (ctx.org_id, branch, item_id))
    until = moved["t"] if moved else "~"
    if db.one("SELECT 1 FROM sales WHERE org_id=? AND branch_id=? AND status='completed' AND completed_at<? LIMIT 1",
              (ctx.org_id, branch, until)):                        # stocked before the first sale: nothing to look for
        month_of, args, since, end = local_month_sql("s.completed_at", m["months"][0], m["months"][-1])
        for r in db.all(f"SELECT {month_of} ym, sum(a.qty_base - a.returned_qty) q FROM sale_lines l"
                        " CROSS JOIN sales s ON s.id=l.sale_id JOIN sale_allocations a ON a.sale_line_id=l.id"    # by its own lines
                        " WHERE l.item_id=? AND s.org_id=? AND s.branch_id=? AND s.status='completed' AND s.completed_at>=?"
                        " AND s.completed_at<? GROUP BY 1", (*args, item_id, ctx.org_id, branch, since, min(until, end))):
            qty[r["ym"]] = qty.get(r["ym"], 0) + int(r["q"] or 0)
            own.add(r["ym"])
    out["monthly"] = [{"month": mo, "qty": qty.get(mo, 0),
                       "source": None if not qty.get(mo) else "sales" if mo in own else "import"} for mo in m["months"]]
    if ctx.can("costs.read"):     # owner 17/11: purchase price = margin; owner only unless he opens it per person
        sup = db.all(
            "SELECT s.name supplier, s.supplier_type, max(p.invoice_date) last_date, l.discount_bp,"
            " l.unit_net_price + l.distributor_margin unit_net_price, l.public_price"
            " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id JOIN suppliers s ON s.id=p.supplier_id"
            " WHERE l.org_id=? AND l.item_id=? AND p.status='approved' GROUP BY s.id ORDER BY unit_net_price",
            (ctx.org_id, item_id))
        out["suppliers"] = [dict(r) for r in sup]
        if recent_purchases:
            out["recent_purchases"] = [dict(r) for r in db.all(
                f"SELECT s.name supplier, {paper_day_sql('p.invoice_date', 'p.approved_at')} invoice_date, l.qty,"
                " l.unit_net_price + l.distributor_margin unit_net_price"
                " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
                " LEFT JOIN suppliers s ON s.id=p.supplier_id AND s.org_id=l.org_id"
                " WHERE l.org_id=? AND l.item_id=? AND p.status='approved'"
                " ORDER BY invoice_date DESC, p.approved_at DESC, p.id DESC, l.line_no LIMIT 10",
                (ctx.org_id, item_id))]
    if ctx.can("costs.read") and branch:
        c = db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                   (ctx.org_id, branch, item_id))
        if c and c["avg_cost"] is not None and (it["public_price"] or recent_purchases):
            # exact: avg_cost is decimal pounds per unit; float() and round() (half to even) moved a piaster
            pack_cost = Decimal(c["avg_cost"]) * it["pack_size"] * 100
            out["avg_cost_pack"] = int(pack_cost.quantize(Decimal("1"), ROUND_HALF_UP))
            if it["public_price"]:
                out["margin_pct"] = float(((it["public_price"] - pack_cost) / it["public_price"] * 100)
                                          .quantize(Decimal("0.1"), ROUND_HALF_UP)) + 0.0  # never "-0.0%"
    if it["shortage_by"]:
        u = db.one("SELECT full_name FROM users WHERE id=?", (it["shortage_by"],))
        out["shortage_by_name"] = u["full_name"] if u else None
    if not it["is_service"]:
        # owner 15/12/2026: the last known price and when it was last bought / sold (the card shows it when the item
        # has run out or has no price of its own)
        from .last_price import last_price
        out["last_price"] = last_price(db, ctx.org_id, item_id, it["public_price"])
        from .merge_items import of_card
        out.update(of_card(db, ctx, item_id))
    out["price_history"] = [dict(r) for r in db.all(
        "SELECT public_price, previous_price, source, observed_at FROM item_price_history WHERE org_id=? AND item_id=?"
        " ORDER BY observed_at DESC LIMIT 5", (ctx.org_id, item_id))]
    if ctx.can("items.price"):
        # owner 06/12/2026: the last change of the stock price, so the card can offer «رجوع» (audit has the rest).
        # review 07/12/2026 on v9: this one is not behind the switch — a repricing that was done can be taken back at
        # any time, even after the switch is closed.
        last = db.one("SELECT json_extract(after_json,'$.reprice_id') rid, json_extract(after_json,'$.mode') mode,"
                      " (SELECT count(*) FROM json_each(audit_log.after_json,'$.batches') je"
                      "  WHERE coalesce(json_extract(je.value,'$.pinned'),0)=0) n, at FROM audit_log WHERE org_id=?"
                      " AND action='item.stock_reprice' AND entity_id=? ORDER BY seq DESC LIMIT 1",
                      (ctx.org_id, item_id))
        if last and not db.one(
                "SELECT 1 FROM audit_log WHERE org_id=? AND action='item.stock_reprice_revert' AND entity_id=?"
                " AND json_extract(after_json,'$.reprice_id')=?", (ctx.org_id, item_id, last["rid"])):
            out["last_reprice"] = {"reprice_id": last["rid"], "mode": last["mode"], "count": last["n"], "at": last["at"]}
    return out


def remove_barcode(db: Database, ctx: Context, item_id: str, barcode: str, *, note: dict | None = None) -> None:
    ctx.require("items.write")
    with db.transaction():
        n = db.execute("DELETE FROM item_barcodes WHERE org_id=? AND item_id=? AND barcode=?",
                       (ctx.org_id, item_id, barcode)).rowcount
        if not n:
            raise NotFound("الباركود غير مسجل على هذا الصنف")
        audit.record(db, ctx, "item.barcode_remove", "item", item_id, before={"barcode": barcode}, after=note)


MOVE_LABELS = {"purchase": "شراء", "purchase_reversal": "إلغاء شراء", "sale": "بيع", "sale_return": "مرتجع بيع",
               "supplier_return": "مرتجع للمورد", "adjustment": "تسوية / جرد", "opening": "رصيد افتتاحي",
               "transfer_in": "تحويل وارد", "transfer_out": "تحويل صادر", "damage": "تالف / إعدام"}


def _hospital_move(alias: str) -> str:
    """SQL for «this movement belongs to the Hikma hospital's store, not the pharmacy's» (owner 07/12/2026).

    A movement belongs to the hospital when its lot does (batches.owner='hospital', 0039/0045) or when it is the
    hospital's own opening load (ref_type='hospital_opening'). A movement with no lot of its own is the pharmacy's.
    The card's «الرصيد» counts the pharmacy's lots only, so the movement report's balances must count the same ones;
    otherwise the same item reads 5 packs above and 7 packs below."""
    return (f"(coalesce({alias}.ref_type,'')='hospital_opening' OR EXISTS (SELECT 1 FROM batches hb"
            f" WHERE hb.id={alias}.batch_id AND hb.org_id={alias}.org_id AND hb.owner='hospital'))")


def _movement_doc(r: dict, reason_label) -> tuple[str | None, str]:
    """The document behind one movement: its number (رقم الفاتورة) and the statement that belongs in «البيان».

    A movement with no document of its own says nothing in the number column (the screen writes «—») and
    explains itself in the statement: the count's title, the reason of a manual adjustment, the supplier of a
    return. The ledger's own note sometimes only repeats the invoice number (sales post «فاتورة 12»); that
    copy is dropped so the number is not printed twice."""
    mt, rt = r["movement_type"], r["ref_type"] or ""
    note = (r["note"] or "").strip()
    if mt in ("sale", "sale_return") and r["sale_no"] is not None:
        doc = str(r["sale_no"])
        return doc, ("" if note in (f"فاتورة {doc}", f"فاتورة بيع {doc}") else note)
    if mt in ("purchase", "purchase_reversal") and r["invoice_no"] is not None:
        doc = str(r["invoice_no"])
        return doc, (r["supplier"] or ("" if note == f"فاتورة {doc}" else note))
    if rt == "count_session":
        return None, (f"جرد: {r['count_title']}" if r.get("count_title") else "تسوية جرد")
    if rt == "supplier_return":
        return (str(r["supplier_return_no"]) if r.get("supplier_return_no") is not None else None,
                " · ".join(x for x in ("مرتجع مورد", r.get("supplier_return_supplier")) if x))
    if rt in ("import_run", "hospital_opening"):
        return None, "رصيد افتتاحي"
    if rt == "pack_fix":
        return None, " · ".join(x for x in ("تصحيح عبوة", note) if x)
    if rt == "manual_adjust":
        return None, " — ".join(x for x in ((reason_label(r["reason"]) if r.get("reason") else "تسوية"), note) if x)
    if rt == "estock_sale_return":
        return None, note or "مرتجع على فاتورة إي ستوك قديمة"
    return None, note


def movements(db: Database, ctx: Context, item_id: str, date_from: str, date_to: str,
              move_type: str | None = None, *, scope: str = "all") -> dict:
    """Everything that moved this item in a period: balance at the start, each movement with its
    invoice / count and who did it, and the balance at the end (in base units).

    Reads like E-Stock's item movement (owner request و): one signed quantity, the balance before and after
    every movement, the invoice number in its own column, and a movement-type filter. The filter runs after
    every balance is computed, so a filtered row still shows the balance it really left behind; the totals
    follow what is shown, and the closing balance stays the item's balance at the end of the period.

    The hospital's store is shown, never added in (owner 07/12/2026): its movements stay in the list, marked
    «مخزن المستشفى» and carrying the hospital's own running balance, while «رصيد أول المدة» and «الرصيد آخر
    المدة» are the pharmacy's alone — the same number as the card's «الرصيد» — and the hospital's closing
    balance has its own line under the table.

    Which branches it reads (manager 08/12/2026, review P2 on #704): «all» is every branch of the pharmacy — the
    number this report has always shown — and «branch» is this branch alone, the same stock the card's «الرصيد»
    counts. The default stays «all», so no number on an existing install moves. Display only: nothing here writes
    stock or a movement."""
    from ..inventory.adjust import label as reason_label
    from ..sales.service import local_day_bounds
    ctx.require("inventory.read")
    it = db.one("SELECT id, name_en, name_ar, pack_size, base_unit_name, hidden FROM items WHERE id=? AND org_id=?",
                (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):        # review M-040: as the item card
        raise NotFound("الصنف غير موجود")
    it = {k: it[k] for k in ("id", "name_en", "name_ar", "pack_size", "base_unit_name")}
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة")
    if d2 < d1:
        raise ValidationFailed("تاريخ النهاية قبل البداية")
    lo, hi = local_day_bounds(d1)[0], local_day_bounds(d2)[1]
    scope = (scope or "all").strip() or "all"
    if scope not in ("all", "branch"):
        raise ValidationFailed("نطاق التقرير غير معروف")
    # every branch of the pharmacy, spelled out so the (org, branch, item) index is used instead of reading all movements
    branches = "branch_id IN (SELECT id FROM branches WHERE org_id=?)"
    # this branch alone reads the card's own stock (manager 08/12/2026, review P2 on #704). The default is every
    # branch, the number this report has always shown, so the switch never moves a number by itself; an install
    # with no branch at all has nothing to filter and reads every branch.
    if scope == "branch" and ctx.branch_id:
        where, where_p = "m.branch_id=?", (ctx.branch_id,)
    else:
        scope, where, where_p = "all", f"m.{branches}", (ctx.org_id,)
    hospital = _hospital_move("m")
    start = db.one(f"SELECT coalesce(sum(CASE WHEN {hospital} THEN 0 ELSE m.qty_delta END),0) q,"
                   f" coalesce(sum(CASE WHEN {hospital} THEN m.qty_delta ELSE 0 END),0) h"
                   f" FROM stock_movements m WHERE m.org_id=? AND {where} AND m.item_id=? AND m.created_at<?",
                   (ctx.org_id, *where_p, item_id, lo))
    opening, hospital_opening = start["q"], start["h"]
    move_type = (move_type or "").strip() or None
    if move_type and move_type not in MOVE_LABELS:
        raise ValidationFailed("نوع الحركة غير معروف")
    rows = db.all(
        "SELECT m.created_at, m.movement_type, m.qty_delta, m.ref_type, m.ref_id, m.note, m.reason,"
        " b.batch_no, b.expiry_date, b.expiry_precision, u.full_name by_name, s.sale_no, p.invoice_no,"
        " sp.name supplier, cs.title count_title, sr.return_no supplier_return_no,"
        f" sp2.name supplier_return_supplier, {hospital} hospital FROM stock_movements m"
        " LEFT JOIN batches b ON b.id=m.batch_id LEFT JOIN users u ON u.id=m.created_by"
        " LEFT JOIN sales s ON s.id=m.ref_id AND m.movement_type IN ('sale','sale_return')"
        " LEFT JOIN purchase_invoices p ON p.id=m.ref_id AND m.movement_type IN ('purchase','purchase_reversal')"
        " LEFT JOIN suppliers sp ON sp.id=p.supplier_id"
        " LEFT JOIN count_sessions cs ON cs.id=m.ref_id AND m.ref_type='count_session'"
        " LEFT JOIN supplier_returns sr ON sr.id=m.ref_id AND m.ref_type='supplier_return'"
        " LEFT JOIN suppliers sp2 ON sp2.id=sr.supplier_id"
        f" WHERE m.org_id=? AND {where} AND m.item_id=? AND m.created_at>=? AND m.created_at<?"
        " ORDER BY m.created_at, m.rowid",
        (ctx.org_id, *where_p, item_id, lo, hi))
    bal, hbal, out = opening, hospital_opening, []
    for r in rows:
        d = dict(r)
        d.pop("hospital", None)
        if r["hospital"]:
            # the hospital's own store: its own running balance, never the pharmacy's (owner 07/12/2026)
            d["store"] = "hospital"
            d["balance_before"], hbal = hbal, hbal + r["qty_delta"]
            d["balance"] = hbal
        else:
            d["store"] = "pharmacy"
            d["balance_before"] = bal                   # the balance this movement started from
            bal += r["qty_delta"]
            d["balance"] = bal
        d["label"] = MOVE_LABELS.get(r["movement_type"], r["movement_type"])
        d["doc_no"], d["statement"] = _movement_doc(d, reason_label)
        out.append(d)
    counts: dict[str, int] = {}
    for r in out:
        counts[r["movement_type"]] = counts.get(r["movement_type"], 0) + 1
    shown = [r for r in out if not move_type or r["movement_type"] == move_type]
    by = {}
    for r in shown:
        if r["store"] == "hospital":
            continue                     # the pharmacy's totals only; the hospital has its own line below
        by[r["movement_type"]] = by.get(r["movement_type"], 0) + r["qty_delta"]
    here = db.one("SELECT name FROM branches WHERE id=? AND org_id=?", (ctx.branch_id, ctx.org_id)) if ctx.branch_id else None
    return {"item": dict(it), "from": d1.isoformat(), "to": d2.isoformat(), "opening": opening, "closing": bal,
            "rows": shown, "filter": move_type,
            # which branches these numbers read, and what the switch offers (manager 08/12/2026, review P2 on #704)
            "scope": scope, "branch_name": here["name"] if here else None,
            "branches": db.one("SELECT count(*) n FROM branches WHERE org_id=? AND is_active=1", (ctx.org_id,))["n"],
            # the hospital's own store for the same period, so the information is never lost (owner 07/12/2026)
            "hospital": {"opening": hospital_opening, "closing": hbal, "moved": hbal - hospital_opening,
                         "rows": sum(1 for r in out if r["store"] == "hospital")},
            "types": [{"type": k, "label": MOVE_LABELS.get(k, k), "count": n} for k, n in counts.items()],
            "totals": [{"type": k, "label": MOVE_LABELS.get(k, k), "qty": v} for k, v in by.items()]}


def branch_stock(db: Database, ctx: Context, item_id: str) -> dict:
    """F2 on a sale line (part 3, C): the item's sellable stock in every branch of the pharmacy, base units,
    the pharmacy's own batches only (a hospital-owned batch is not ours to sell). One branch today; the same
    answer lists the others when they exist. Every PC of a branch shares its stock."""
    ctx.require("items.read")
    it = db.one("SELECT id, name_en, name_ar, pack_size, hidden FROM items WHERE id=? AND org_id=?", (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):        # review M-040: as the item card
        raise NotFound("الصنف غير موجود")
    it = {k: it[k] for k in ("id", "name_en", "name_ar", "pack_size")}
    own = " AND coalesce(b.owner,'pharmacy')='pharmacy'" if any(
        r["name"] == "owner" for r in db.all("PRAGMA table_info(batches)")) else ""
    rows = db.all(
        "SELECT br.id, br.name, coalesce((SELECT sum(sb.qty) FROM stock_balances sb LEFT JOIN batches b"
        f" ON b.id=nullif(sb.batch_key,'') WHERE sb.org_id=br.org_id AND sb.branch_id=br.id AND sb.item_id=?{own}), 0) qty"
        " FROM branches br WHERE br.org_id=? AND br.is_active=1 ORDER BY br.name", (item_id, ctx.org_id))
    return {"item": dict(it), "branches": [{**dict(r), "here": r["id"] == ctx.branch_id} for r in rows]}
