"""U3-8 the owner's summary of a closed shift, as plain text ready to copy (sending stays manual: the program sends
nothing). Sales, cash, card / transfer, credit, returns, the drawer difference and the items that ran out.
Owner / manager (cash.see_expected). Read only; every figure comes from the shift report itself.
UX-28 (owner 26/11, theft visibility): each void and each cash refund of the shift is listed (who, when, invoice,
amount, reason), with the day's total over every shift of the branch."""
from __future__ import annotations

from ..core.errors import Conflict
from ..core.expiry_rules import LAST_DAY
from ..core.permissions import Context
from ..db import Database
from ..core.clock import local_today, pharmacy_tz
from ..inventory.service import PHARMACY_OWNED
from ..sales.estock_returns import day_returns


def _egp(p: int | None) -> str:
    p = p or 0
    sign, p = ("-", -p) if p < 0 else ("", p)
    return f"{sign}{p // 100:,}.{p % 100:02d}"


def _local(utc_iso: str | None, time_format: str) -> str:
    """The PC's local time of a stored stamp, in the pharmacy's own 12 / 24 h setting (as the shift report)."""
    from ..core import accounts
    from ..printing import settings as rs
    if not utc_iso:
        return ""
    return rs.fmt_when(accounts.parse_iso(utc_iso).astimezone(pharmacy_tz()), time_format)


def _voids_of(db: Database, s) -> list[dict]:
    from ..sales.cash import shift_void_filters

    cols = ("SELECT x.id, x.sale_no, x.total, x.paid_cash, x.voided_at, x.void_reason, v.full_name voided_by_name,"
            " c.full_name sold_by_name FROM sales x LEFT JOIN users v ON v.id=x.voided_by"
            " LEFT JOIN users c ON c.id=x.created_by")
    rows = [dict(r) for where, args in shift_void_filters(s) for r in db.all(f"{cols} WHERE {where}", args)]
    return sorted(rows, key=lambda r: r["voided_at"] or "")


def _cash_refunds_of(db: Database, s) -> list[dict]:
    """Cash refunds paid from this shift's drawer (found through their drawer movement, as the shift report), those of the old
    program's invoices among them."""
    paid = {m["ref_id"] for m in db.all("SELECT ref_id FROM cash_movements WHERE shift_id=? AND org_id=? AND kind='refund'",
                                        (s["id"], s["org_id"]))}
    old = [{"id": x["return_id"], "sale_id": None, "sale_no": f"إي ستوك {x['sales_id']}", "total": x["by_method"]["cash"],
            "created_at": x["at"], "reason": x["reason"], "by_name": x["by_name"], "sold_by_name": None}
           for x in day_returns(db, s["org_id"], s["branch_id"], s["opened_at"], s["closed_at"] or "9999-12-31")
           if x["return_id"] in paid]
    return sorted(old + [dict(r) for r in db.all(
        "SELECT coalesce(r.part_of,r.id) id, r.sale_id, x.sale_no, r.total, r.created_at, r.reason, u.full_name by_name, c.full_name sold_by_name"
        " FROM sale_returns r JOIN cash_movements m ON m.ref_id=r.id AND m.kind='refund' AND m.org_id=r.org_id"
        " JOIN sales x ON x.id=r.sale_id AND x.org_id=r.org_id LEFT JOIN users u ON u.id=r.created_by"
        " LEFT JOIN users c ON c.id=x.created_by WHERE m.shift_id=? AND m.org_id=? ORDER BY r.created_at",
        (s["id"], s["org_id"]))], key=lambda r: r["created_at"])


def tab_losses_of(db: Database, s) -> list[dict]:
    """SEC8: per employee, the sale tabs closed with items and the items taken off a tab during this shift
    (audit rows on the shift, read through the entity index)."""
    rows = db.all(
        "SELECT a.user_id, u.full_name, a.action, count(*) n, coalesce(sum(json_extract(a.after_json,'$.value')),0) v"
        " FROM audit_log a LEFT JOIN memberships m ON m.user_id=a.user_id AND m.org_id=a.org_id"
        " LEFT JOIN users u ON u.id=m.user_id WHERE a.org_id=? AND a.entity_type='cash_shift'"
        " AND a.entity_id=? AND a.action IN ('sale.tab_discarded','sale.line_removed','sale.line_reduced') GROUP BY a.user_id, a.action",
        (s["org_id"], s["id"]))
    out: dict = {}
    for r in rows:
        e = out.setdefault(r["user_id"], {"user_id": r["user_id"], "by": r["full_name"] or "",
                                          "discarded": 0, "discarded_value": 0, "removed": 0, "removed_value": 0})
        key = "discarded" if r["action"] == "sale.tab_discarded" else "removed"     # a lowered quantity counts as removed
        e[key] += int(r["n"])
        e[key + "_value"] += int(r["v"])
    return sorted(out.values(), key=lambda e: -(e["discarded_value"] + e["removed_value"]))


def day_totals(db: Database, ctx: Context, day=None, branch_id: str | None = None) -> dict:
    """Voids and cash refunds of one local day (default today) in the branch, over every shift."""
    ctx.require("cash.see_expected")
    from ..sales.service import local_day_bounds, local_today
    lo, hi = local_day_bounds(day or local_today())
    branch = branch_id or ctx.branch_id
    # by the day it was cancelled, whatever day it was sold: an order the courier brings back is cancelled on any day (owner 04/12), and it was in no
    # day's total. The index of 0090 holds the numbered ones only (review P2: discarded draft tabs are 'voided' too and grow forever)
    v = db.one("SELECT count(*) n, coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=?"
               " AND status='voided' AND sale_no IS NOT NULL AND voided_at>=? AND voided_at<?", (ctx.org_id, branch, lo, hi))
    # from the shifts open during the day to their refund movements (shift index), never every movement ever
    # (review P1: cash_movements has no index on ref_id)
    r = db.one("SELECT count(*) n, coalesce(sum(r.total),0) t FROM cash_shifts h"
               " JOIN cash_movements m ON m.shift_id=h.id AND m.kind='refund' AND m.org_id=h.org_id"
               " JOIN sale_returns r ON r.id=m.ref_id AND r.org_id=h.org_id"
               " WHERE h.org_id=? AND h.branch_id=? AND h.opened_at<? AND (h.closed_at IS NULL OR h.closed_at>=?)"
               " AND r.created_at>=? AND r.created_at<?", (ctx.org_id, branch, hi, lo, lo, hi))
    old = [x["by_method"]["cash"] for x in day_returns(db, ctx.org_id, branch, lo, hi) if x["by_method"].get("cash")]
    return {"voids": v["n"], "voids_total": v["t"], "cash_refunds": r["n"] + len(old), "cash_refunds_total": r["t"] + sum(old)}


def shift_summary(db: Database, ctx: Context, shift_id: str) -> dict:
    ctx.require("cash.see_expected")
    from ..sales.cash import CashDrawer, difference_word
    r = CashDrawer(db).report(ctx, shift_id)
    if r["status"] != "closed":
        raise Conflict("الملخص بيطلع بعد قفل الشيفت", code="shift_open")
    org = db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]
    from ..printing import settings as rs
    tf = rs.get(db, ctx.org_id)["time_format"]
    k = r["cash_by_kind"] or {}
    cash_sales = k.get("sale", 0)
    cash_back = -(k.get("refund", 0) + k.get("void", 0))          # review P2: what left the drawer for returns / voids
    diff = r["difference"] or 0
    # out of stock now and sold in the last 30 days: what to order first. Boxes past their last day and the hospital's store are
    # nothing to sell here, and what that store sold is no sale of the pharmacy's
    out = db.all(
        "SELECT coalesce(i.name_en, i.name_ar) n FROM items i WHERE i.org_id=? AND i.status='active'"
        " AND coalesce(i.is_service,0)=0" + ("" if ctx.can("items.hidden") else " AND coalesce(i.hidden,0)=0") +
        " AND coalesce((SELECT sum(sb.qty) FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
        "   WHERE sb.org_id=i.org_id AND sb.item_id=i.id AND sb.branch_id=?" + PHARMACY_OWNED +
        "   AND (b.expiry_date IS NULL OR " + LAST_DAY + ">=?)),0) <= 0"
        " AND i.id IN (SELECT m.item_id FROM stock_movements m LEFT JOIN batches b ON b.id=m.batch_id WHERE m.org_id=? AND m.movement_type='sale'"
        "   AND m.branch_id=? AND m.created_at >= strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 days')" + PHARMACY_OWNED + " GROUP BY m.item_id)"
        " ORDER BY n LIMIT 15", (ctx.org_id, r["branch_id"], local_today().isoformat(), ctx.org_id, r["branch_id"]))
    lines = [
        f"ملخص شيفت {org} — {r['register_name']}",
        f"من {_local(r['opened_at'], tf)} لـ {_local(r['closed_at'], tf)} — قفله {r.get('closed_by_name') or ''}",
        f"المبيعات: {_egp(r['sales_total'])} ج ({r['sales_count']} فاتورة)",
        f"نقدي: {_egp(cash_sales)} ج" + (f" (رجع منه {_egp(cash_back)} ج مرتجع وإلغاء)" if cash_back else "") + f" · بطاقة: {_egp(r['card_total'])} ج · تحويل: {_egp(r['transfer_total'])} ج",
        f"آجل: {_egp(r['credit_total'])} ج",
        f"المرتجع: {_egp(r['returns_total'])} ج ({r['returns_count']}) · الملغي: {r['voided_count']} فاتورة",
        f"الخصومات: {_egp(r['discount_total'])} ج",
        f"المتوقع في الخزينة: {_egp(r['expected_cash'])} ج · المعدود: {_egp(r['counted_cash'])} ج · "
        + difference_word(diff) + (f" {_egp(abs(diff))} ج" if diff else ""),
    ]
    shift = db.one("SELECT * FROM cash_shifts WHERE id=? AND org_id=?", (shift_id, ctx.org_id))
    voids = [{"sale_id": v["id"], "sale_no": v["sale_no"], "amount": v["total"], "cash": v["paid_cash"],
              "at": v["voided_at"], "by": v["voided_by_name"], "sold_by": v["sold_by_name"], "reason": v["void_reason"]}
             for v in _voids_of(db, shift)]
    refunds = [{"return_id": x["id"], "sale_id": x["sale_id"], "sale_no": x["sale_no"], "amount": x["total"], "at": x["created_at"],
                "by": x["by_name"], "sold_by": x["sold_by_name"], "reason": x["reason"]} for x in _cash_refunds_of(db, shift)]
    from ..sales.service import _local_date
    the_day = _local_date(shift["opened_at"])
    day = day_totals(db, ctx, the_day, shift["branch_id"])

    def who(e):
        return (e["by"] or "") + (f" (باعها {e['sold_by']})" if e["sold_by"] and e["sold_by"] != e["by"] else "")
    if not (voids or refunds):
        lines.append("مفيش إلغاء ولا مرتجع نقدي في الشيفت ده")
    for e in voids:
        lines.append(f"• إلغاء فاتورة {e['sale_no']} — {_egp(e['amount'])} ج — {_local(e['at'], tf)} — {who(e)}"
                     f" — السبب: {(e['reason'] or '').strip()}")
    for e in refunds:
        lines.append(f"• مرتجع نقدي فاتورة {e['sale_no']} — {_egp(e['amount'])} ج — {_local(e['at'], tf)} — {who(e)}"
                     f" — السبب: {(e['reason'] or '').strip()}")
    labels = {"card": "بطاقة", "transfer": "محفظة", "credit": "على حساب العميل"}
    for p in r["refund_payments"]:
        if p["method"] in labels:
            channel = f" · {p['channel']}" if p["channel"] else ""
            lines.append(f"• مرتجع فاتورة {p['sale_no']} — {labels[p['method']]}{channel} — {_egp(p['amount'])} ج")
    losses = tab_losses_of(db, shift)
    for e in losses:
        parts = []
        if e["discarded"]:
            parts.append(f"تبويبات اتقفلت بأصناف {e['discarded']} بـ {_egp(e['discarded_value'])} ج")
        if e["removed"]:
            parts.append(f"أصناف اتشالت أو اتقلّلت من الفاتورة {e['removed']} بـ {_egp(e['removed_value'])} ج")
        lines.append(f"• {e['by']}: " + " · ".join(parts))
    lines.append(f"إجمالي اليوم {the_day:%d/%m/%Y} (كل الشيفتات): إلغاء {day['voids']} فاتورة بـ {_egp(day['voids_total'])} ج · "
                 f"مرتجع نقدي {day['cash_refunds']} بـ {_egp(day['cash_refunds_total'])} ج")
    if out:
        lines.append("خلصوا (اتباعوا آخر 30 يوم): " + "، ".join(x["n"] for x in out))
    else:
        lines.append("مفيش أصناف خلصت من اللي بيتباع")
    return {"text": "\n".join(lines), "difference": diff, "out_of_stock": [x["n"] for x in out],
            "voids": voids, "cash_refunds": refunds, "refund_payments": r["refund_payments"],
            "tab_losses": losses, "day": day, "day_date": the_day.isoformat(), "register_name": r["register_name"]}
