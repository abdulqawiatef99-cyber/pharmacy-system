"""U3-1 «فحص بيانات الأصناف»: item data health report (owner / manager). Read only.

Each row is one item with one problem: what is wrong, in plain Arabic, and what the program thinks the right value
might be. Nothing is changed here: a ready correction waits for a press (app/catalog/item_fixes.py, which finds the names, the
strengths and the prices too), «صحّح» opens the item card, and the person decides.

Checks (the most sold item first; worst first where they sold the same):
- pack_vs_name: the count written in the name (e.g. «21TAB») does not fit the pack size. Real case: RANXAPIN 10MG
  21TAB with a pack of 6 strips; 21 tablets cannot be 6 equal strips, the real box is 3 strips of 7.
- sold_in_parts: the card says «box of 1» and the old program sold it by the strip or the sachet (estock_parts), most
  often sold first. The order counts each of them as a box, and the program cannot sell one, until its pack is corrected.
- unit_price_split: the box price does not divide by the units in it, so units sold one by one add up to a different
  total than the box (strip price × strips ≠ box price).
- no_public_price: public price 0 or missing (not a service) — the person's own «بدون سعر» tick too, marked
  as such, so the owner's list is the whole list (owner 07/12/2026).
- no_unit: the item has stock and its small unit is still the program's generic «وحدة» — a strip, an ampoule or a
  tablet was never written, so every quantity and price on it is read in the wrong unit.
- price_vs_purchase: public price far (> 25%) from the public price on the last approved purchase invoice.
- cost_above_public: average cost of a box above its public price (only for someone who may see costs).
- duplicate_name: two or more active items with the same normalized name, however it is spaced or its units spelled.
- barcode_is_other_code: an item's barcode is another item's internal code (a scan may pick the wrong item).
- stock_no_expiry: stock on hand with no expiry date (not a service).
- negative_stock: the balance is below zero.

Every query filters by org_id. Money is integer piastres; the cost check compares in Decimal, never float.
"""
from __future__ import annotations

from decimal import Decimal
from functools import lru_cache

from ..catalog import item_fixes, merge_items
from ..catalog.normalize import pack_question, parse_name
from ..core.permissions import Context
from ..dataimport.estock_parts import sold_in_parts
from ..dataimport.migration_review import WHOLE_PACK
from ..db import Database

ORDER = {"bad": 0, "warn": 1}
# base-unit names that mean "one tablet / capsule": the pack size must equal the count in the name
_PIECE_UNITS = {"قرص", "اقراص", "أقراص", "كبسولة", "كبسوله", "كبسولات", "tab", "tablet", "tabs", "cap", "capsule", "caps"}
_STRIP_UNITS = {"شريط", "شرائط", "strip", "strips"}
_COUNTED_FORMS = {"tab", "cap", "chew", "eff", "lozenge", "supp", "amp", "vial", "sachet"}
PRICE_GAP_BP = 2500          # 25%


def _egp(p: int | None) -> str:
    if p is None:
        return "—"
    sign, p = ("-", -p) if p < 0 else ("", p)
    return f"{sign}{p // 100:,}.{p % 100:02d}"


def strip_suggestions(count: int) -> list[int]:
    """Strip counts that split `count` tablets into equal strips of 5..15 (the usual sizes), fewest strips first."""
    return [s for s in range(1, count + 1) if count % s == 0 and 5 <= count // s <= 15]


def pack_problem(name: str, pack_size: int, base_unit: str | None) -> dict | None:
    """The pack check alone (also used by the item card when the pack is being corrected).
    Review g-speed 2: parsing 30,000 names was most of the report's 2 s on every open or filter change; the answer
    depends only on these three values, so it is kept (bounded) and a copy is handed out."""
    r = _pack_problem(name or "", int(pack_size or 1), base_unit)
    return None if r is None else {**r, "suggest": list(r["suggest"])}


@lru_cache(maxsize=1 << 16)
def _pack_problem(name: str, pack_size: int, base_unit: str | None) -> dict | None:
    p = parse_name(name)
    if not p.pack_count or p.form not in _COUNTED_FORMS or p.pack_count < 2:
        return None
    n, ps, unit = p.pack_count, max(1, int(pack_size or 1)), (base_unit or "").strip().lower()
    if unit in _PIECE_UNITS:
        if ps != n:
            return {"count": n, "suggest": [n], "text": f"الاسم مكتوب فيه {n} والعبوة متسجلة {ps} {base_unit} — المفروض {n}"}
        return None
    if ps == 1:
        return None                          # sold as a whole box only: nothing to split
    if ps > n or n % ps:
        sug = strip_suggestions(n)
        hint = (" — غالبًا " + " أو ".join(f"{s} شريط × {n // s}" for s in sug[:3])) if sug else ""
        return {"count": n, "suggest": sug,
                "text": f"الاسم مكتوب فيه {n} ومتسجلة العلبة {ps} {base_unit or 'وحدة'}: {n} مايتقسمش على {ps} بالتساوي{hint}"}
    if unit in _STRIP_UNITS and ps == n:
        return {"count": n, "suggest": strip_suggestions(n),
                "text": f"العلبة متسجلة {ps} شريط، ده نفس عدد الأقراص في الاسم ({n}) — اتأكد إن الوحدة شريط مش قرص"}
    return None


def _row(it, key: str, status: str, text: str, **extra) -> dict:
    return {"item_id": it["id"], "name": it["name_en"] or it["name_ar"] or "", "code": it["code"],
            "key": key, "status": status, "text": text, **extra}


def item_health(db: Database, ctx: Context, *, key: str | None = None, limit: int | None = None) -> dict:
    ctx.require("items.price")              # owner and manager by default (U3-1)
    org = ctx.org_id
    costs = ctx.can("costs.read")
    items = db.all(
        "SELECT i.id, i.code, i.name_en, i.name_ar, i.name_norm, i.dosage_form, i.pack_size, i.base_unit_name, i.public_price,"
        " i.is_service, coalesce(i.no_price,0) no_price, coalesce(sb.q,0) stock, coalesce(sb.no_exp,0) no_exp"
        " FROM items i LEFT JOIN (SELECT s.item_id, sum(s.qty) q,"
        "   sum(CASE WHEN s.qty>0 AND (s.batch_key='' OR b.expiry_date IS NULL) THEN s.qty ELSE 0 END) no_exp"
        "   FROM stock_balances s LEFT JOIN batches b ON b.id=nullif(s.batch_key,'') AND b.org_id=s.org_id"
        "   WHERE s.org_id=? GROUP BY s.item_id) sb ON sb.item_id=i.id"
        " WHERE i.org_id=? AND i.status='active'"
        + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0"),     # Codex P1: as the item card
        (org, org))
    last_pub = {r["item_id"]: r["public_price"] for r in db.all(       # one pass (review P2: no per-line subquery)
        "SELECT item_id, public_price FROM (SELECT l.item_id, l.public_price, row_number() OVER"
        " (PARTITION BY l.item_id ORDER BY p.approved_at DESC, l.line_no DESC) rn"
        " FROM purchase_invoice_lines l JOIN purchase_invoices p ON p.id=l.invoice_id AND p.org_id=l.org_id"
        " WHERE l.org_id=? AND p.status='approved' AND l.item_id IS NOT NULL AND l.public_price>0) WHERE rn=1", (org,))}
    avg = {}
    if costs:
        avg = {r["item_id"]: Decimal(r["avg_cost"]) for r in db.all(
            "SELECT item_id, avg_cost FROM item_costs WHERE org_id=? AND branch_id=?", (org, ctx.branch_id))}
    dup_names: dict[str, list] = {}
    for it in items:
        dup_names.setdefault(item_fixes.one_name(it["name_en"] or it["name_ar"] or ""), []).append(it)
    codes = {r["code"]: r["id"] for r in items if r["code"]}
    by_id = {r["id"]: r for r in items}
    may_merge = merge_items.on(db, org)           # two cards made one from the item's own card (ships switched off)
    bc_rows = db.all("SELECT barcode, item_id FROM item_barcodes WHERE org_id=?", (org,))
    out: list[dict] = []
    credit: dict[str, int] | None = None              # review g8: one grouped query, only once a pack problem shows
    parts = sold_in_parts(db, ctx, {i["id"] for i in items if (i["pack_size"] or 1) <= 1 and not i["is_service"]} - {
        r["entity_id"] for r in db.all("SELECT entity_id FROM audit_log WHERE org_id=? AND action=?", (org, WHOLE_PACK))})
    for it in items:
        ps, pub, svc = max(1, it["pack_size"] or 1), it["public_price"], bool(it["is_service"])
        pk, part = pack_problem(it["name_en"] or it["name_ar"] or "", ps, it["base_unit_name"]), parts.get(it["id"])
        if credit is None and (part or pk and not svc):
            credit = open_credit_by_item(db, ctx)
        if part:
            out.append(_row(it, "sold_in_parts", "bad", f"الكارت بيقول العلبة 1، واتباع {part['times']} مرة في إي ستوك بـ"
                            f" {_egp(part['price'])} والعلبة بـ {_egp(part['box'])}: غالبًا جزء من {part['part']}."
                            " عدّ اللي جوه العلبة وصحّح العبوة", suggest=[part["part"]], pack_size=ps, times=part["times"],
                            ask=pack_question(it["dosage_form"], it["name_en"], it["name_ar"]) or "strips",
                            open_credit=credit.get(it["id"], 0)))
        if pk and not svc:
            out.append(_row(it, "pack_vs_name", "bad", pk["text"], suggest=pk["suggest"], pack_size=ps,
                            open_credit=credit.get(it["id"], 0)))
        if not svc and ps > 1 and pub and pub % ps:
            unit = pub // ps + (1 if (pub % ps) * 2 >= ps else 0)       # half up, the way a unit is priced
            out.append(_row(it, "unit_price_split", "warn",
                            f"سعر العلبة {_egp(pub)} مايتقسمش على {ps}: الوحدة بتتباع {_egp(unit)} و{ps} وحدات = {_egp(unit * ps)}"))
        if not svc and not pub:
            # 0059 v9 (owner 07/12/2026): the list is every item with no public price — the «بدون سعر» mark too,
            # said in the row so the owner sees it is his own choice and not a mistake. The count stays.
            out.append(_row(it, "no_public_price", "bad" if it["stock"] > 0 else "warn",
                            "سعر الجمهور صفر أو مش متسجل" + (" وعليه رصيد" if it["stock"] > 0 else "")
                            + (" (معلَّم «بدون سعر»)" if it["no_price"] else "")))
        lp = last_pub.get(it["id"])
        if pub and lp and abs(pub - lp) * 10000 > PRICE_GAP_BP * lp:
            out.append(_row(it, "price_vs_purchase", "warn",
                            f"سعر الجمهور {_egp(pub)} بعيد عن سعر آخر فاتورة شراء {_egp(lp)}"))
        if costs and pub and it["id"] in avg:
            box_cost = avg[it["id"]] * ps * 100                          # EGP per base unit -> piastres per box
            if box_cost > pub:
                out.append(_row(it, "cost_above_public", "bad",
                                f"تكلفة العلبة ({_egp(int(box_cost))}) أعلى من سعر الجمهور ({_egp(pub)})"))
        if it["stock"] < 0:
            out.append(_row(it, "negative_stock", "bad", f"الرصيد بالسالب ({it['stock']} {it['base_unit_name']}) — اعمل جرد للصنف"))
        # the item card saves the Arabic «وحدة» when the box is left as it is, the database default is 'unit':
        # both are the same generic unit, and both must be caught (review of 0059)
        if not svc and it["stock"] > 0 and str(it["base_unit_name"] or "unit").strip() in ("unit", "", "وحدة"):
            out.append(_row(it, "no_unit", "warn",
                            "الوحدة الصغرى مش مكتوبة (مسجّلة «وحدة» العامة) وعليه رصيد — اكتب شريط أو أمبول أو قرص من بطاقة الصنف"))
        if not svc and it["no_exp"] > 0:
            out.append(_row(it, "stock_no_expiry", "warn", f"{it['no_exp']} {it['base_unit_name']} في المخزون من غير تاريخ صلاحية"))
    for norm, group in dup_names.items():
        if len(group) > 1:
            names = "، ".join(filter(None, (g["code"] or g["name_en"] for g in group)))
            for g in group:
                out.append(_row(g, "duplicate_name", "warn", f"الاسم ده متسجل {len(group)} مرات{f' ({names})' if names else ''} — ادمجهم أو فرّق الاسم", merge=may_merge))
    for b in bc_rows:
        other = codes.get(b["barcode"])
        if other and other != b["item_id"]:
            it = by_id.get(b["item_id"])
            if it:
                out.append(_row(it, "barcode_is_other_code", "warn",
                                f"الباركود {b['barcode']} هو نفسه كود صنف تاني — المسح ممكن يجيب الصنف الغلط", barcode=b["barcode"]))
    out.sort(key=lambda r: (ORDER[r["status"]], r["key"], -r.get("times", 0), r["name"]))
    # the ready corrections, what they find beside the checks above, and the most sold item first (owner 23/12/2026)
    out, spaced, left = item_fixes.whole(db, ctx, out, by_id)
    counts: dict[str, int] = {}
    for r in out:
        counts[r["key"]] = counts.get(r["key"], 0) + 1
    # QA-29: the screen gets the first `limit` rows (of one kind with `key`) and the full counts, not every row
    total = len(out)
    if key:
        out = [r for r in out if r["key"] == key]
    shown = len(out)
    if limit is not None:
        out = out[:limit]
    return {"rows": out, "counts": counts, "total": total, "matching": shown, "items_checked": len(items),
            "costs": costs, "spaces": spaced, "fixed": item_fixes._fix_rows(db, ctx), "left": left[:200],
            "no_price_by_choice": sum(1 for it in items if it["no_price"] and not it["public_price"]
                                      and not it["is_service"])}


def open_credit_by_item(db: Database, ctx: Context) -> dict[str, int]:
    """open_credit_sales (below) for every item at once: {item_id: count}, items with none left out. Review g8: the
    item health report asked once per item with a pack problem, each with a balance subquery per invoice."""
    return {r["item_id"]: r["n"] for r in db.all(
        "SELECT l.item_id, count(DISTINCT s.id) n FROM sales s JOIN sale_lines l ON l.sale_id=s.id AND l.org_id=s.org_id"
        " JOIN (SELECT customer_id FROM customer_ledger WHERE org_id=? GROUP BY customer_id HAVING sum(amount)>0) owe"
        "   ON owe.customer_id=s.customer_id"
        " WHERE s.org_id=? AND s.status='completed' AND s.on_credit>0 AND s.customer_id IS NOT NULL"
        " GROUP BY l.item_id", (ctx.org_id, ctx.org_id))}


def open_credit_sales(db: Database, ctx: Context, item_id: str) -> int:
    """Completed credit invoices selling this item whose customer still has a balance (U3-1: warn before a pack fix).
    The customer's balance is not split per invoice, so an invoice already paid by a customer who owes for another
    one is counted too: the screen says «لعملاء عليهم رصيد», never «unpaid»."""
    return db.one(
        "SELECT count(DISTINCT s.id) n FROM sales s JOIN sale_lines l ON l.sale_id=s.id AND l.org_id=s.org_id"
        " WHERE s.org_id=? AND l.item_id=? AND s.status='completed' AND s.on_credit>0 AND s.customer_id IS NOT NULL"
        " AND (SELECT coalesce(sum(amount),0) FROM customer_ledger c WHERE c.org_id=s.org_id"
        "      AND c.customer_id=s.customer_id) > 0", (ctx.org_id, item_id))["n"]
