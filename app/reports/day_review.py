"""«مراجعة اليوم» (U2-8): one page for the owner or a manager to check a day end to end: purchases, supplier
returns, sales, sale returns, discounts, credit, money by payment method, and the drawer (expected vs counted
for the shifts closed that day). Read-only, whole piasters."""
from __future__ import annotations

from datetime import date

from ..core.errors import ValidationFailed
from ..core.permissions import Context
from ..db import Database
from ..sales.estock_returns import day_returns


def net_between(db: Database, org_id: str, branch_id: str, lo: str, hi: str) -> int:
    """The `net_sales` of the day review, of what happened between any two moments of a day."""
    a = (org_id, branch_id, lo, hi)
    sold = db.one("SELECT coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=? AND sale_no IS NOT NULL"
                  " AND status IN ('completed','voided') AND completed_at>=? AND completed_at<?", a)["t"]
    voided = db.one("SELECT coalesce(sum(total),0) t FROM sales WHERE org_id=? AND branch_id=? AND status='voided' AND sale_no IS NOT NULL"
                    " AND voided_at>=? AND voided_at<?", a)["t"]
    back = db.one("SELECT coalesce(sum(r.total-coalesce(r.rounding,0)),0) t FROM sale_returns r JOIN sales x ON x.id=r.sale_id AND x.org_id=r.org_id"
                  " WHERE r.org_id=? AND x.branch_id=? AND r.created_at>=? AND r.created_at<?", a)["t"]
    return sold - voided - back - sum(v for x in day_returns(db, *a) for v in x["by_method"].values())


def day_review(db: Database, ctx: Context, day: str | None = None) -> dict:
    ctx.require("sales.totals")
    ctx.require("cash.see_expected")
    from ..sales.service import local_day_bounds, local_today
    try:
        d = date.fromisoformat(day) if day else local_today()
    except ValueError:
        raise ValidationFailed("التاريخ غير صحيح")
    lo, hi = local_day_bounds(d)
    o, b = ctx.org_id, ctx.branch_id
    # the day's sales stay the day's even if voided later (a closed day never changes); a void is taken out on the
    # day it happened, by payment method, as returns are (independent review P1). A delivery's cash reaches the
    # drawer when the courier hands it in, so it is shown on its own.
    s = dict(db.one(
        "SELECT count(*) n, count(*) - coalesce(sum(status='voided' AND voided_at<?),0) standing, coalesce(sum(total),0) total, coalesce(sum(discount_total),0) discount,"
        " coalesce(sum(rounding),0) rounding,"          # U2-14: cash rounding, on its own (not sales, not discount)
        " coalesce(sum(CASE WHEN kind='delivery' THEN 0 ELSE paid_cash END),0) cash,"
        " coalesce(sum(CASE WHEN kind='delivery' THEN paid_cash ELSE 0 END),0) delivery_cash,"
        " coalesce(sum(paid_card),0) card, coalesce(sum(paid_transfer),0) transfer,"
        " coalesce(sum(on_credit),0) credit FROM sales WHERE org_id=? AND branch_id=? AND sale_no IS NOT NULL"
        " AND status IN ('completed','voided') AND completed_at>=? AND completed_at<?", (hi, o, b, lo, hi)))
    # `standing`: the day's own invoices that stood when it ended. One of the day before that is cancelled today is in `voids` and in the net, and in no number of today's
    voids = db.one("SELECT count(*) n, coalesce(sum(total),0) t, coalesce(sum(rounding),0) rd,"
                   " coalesce(sum(CASE WHEN kind='delivery' THEN 0 ELSE paid_cash END),0) cash,"
                   " coalesce(sum(CASE WHEN kind='delivery' THEN paid_cash ELSE 0 END),0) delivery_cash,"
                   " coalesce(sum(paid_card),0) card, coalesce(sum(paid_transfer),0) transfer,"
                   " coalesce(sum(on_credit),0) credit FROM sales WHERE org_id=? AND branch_id=?"
                   " AND status='voided' AND sale_no IS NOT NULL AND voided_at>=? AND voided_at<?", (o, b, lo, hi))
    rets = {r["m"]: {"count": r["n"], "total": r["t"], "rounding": r["rd"]} for r in db.all(
        "SELECT r.refund_method m, count(DISTINCT coalesce(r.part_of,r.id)) n, coalesce(sum(r.total),0) t, coalesce(sum(r.rounding),0) rd"
        " FROM sale_returns r JOIN sales x ON x.id=r.sale_id AND x.org_id=r.org_id"
        " WHERE r.org_id=? AND x.branch_id=? AND r.created_at>=? AND r.created_at<? GROUP BY 1", (o, b, lo, hi))}
    for x in day_returns(db, o, b, lo, hi):                # of the old program's invoices: the drawer paid them the same day
        for way, amount in x["by_method"].items():
            m = rets.setdefault(way, {"count": 0, "total": 0, "rounding": 0})
            m["count"] += 1
            m["total"] += amount
    pur = dict(db.one(
        "SELECT count(*) n, coalesce(sum(computed_total),0) total FROM purchase_invoices WHERE org_id=? AND branch_id=?"
        " AND status='approved' AND approved_at>=? AND approved_at<?", (o, b, lo, hi)))
    pur["by_supplier"] = [dict(r) for r in db.all(
        "SELECT coalesce(sp.name, p.supplier_name_raw, '') supplier, count(*) n, coalesce(sum(p.computed_total),0) total"
        " FROM purchase_invoices p LEFT JOIN suppliers sp ON sp.id=p.supplier_id WHERE p.org_id=? AND p.branch_id=?"
        " AND p.status='approved' AND p.approved_at>=? AND p.approved_at<? GROUP BY 1 ORDER BY 3 DESC", (o, b, lo, hi))]
    sret = dict(db.one("SELECT count(*) n, coalesce(sum(total),0) total FROM supplier_returns WHERE org_id=? AND"
                       " branch_id=? AND created_at>=? AND created_at<?", (o, b, lo, hi)))
    # a shift belongs to the day it opened (one closed at 00:30 holds the evening's sales)
    shifts = [dict(r) for r in db.all(
        "SELECT s.id, s.opened_at, s.closed_at, s.expected_cash, s.counted_cash, s.difference, u.full_name closed_by,"
        " r.name register_name FROM cash_shifts s LEFT JOIN users u ON u.id=s.closed_by"
        " JOIN registers r ON r.org_id=s.org_id AND r.branch_id=s.branch_id AND r.id=s.register_id"
        " WHERE s.org_id=? AND s.branch_id=?"
        " AND s.status='closed' AND s.opened_at>=? AND s.opened_at<? ORDER BY s.opened_at", (o, b, lo, hi))]
    collected = db.one("SELECT coalesce(-sum(amount),0) t FROM customer_ledger WHERE org_id=? AND kind='payment'"
                       " AND created_at>=? AND created_at<?", (o, lo, hi))["t"]
    refunded = sum(v["total"] for v in rets.values())
    rets_rounding = sum(v["rounding"] for v in rets.values())
    # U2-14: the day's cash rounding, less the voids' and what the day's returns gave back (review P2)
    s["rounding"] = s["rounding"] - voids["rd"] - rets_rounding
    ret = lambda m: rets.get(m, {}).get("total", 0)        # noqa: E731
    if not (ctx.can("costs.read") or ctx.can("suppliers.pay")):
        # purchase and supplier-return values are the owner's (as in procurement/returns.py and the item card):
        # counts stay, money goes (Codex P1 on #407)
        pur = {"n": pur["n"], "by_supplier": [{"supplier": x["supplier"], "n": x["n"]} for x in pur["by_supplier"]]}
        sret = {"n": sret["n"]}
    return {
        "day": d.isoformat(),
        "sales": {**s, "voided_count": voids["n"], "voided_total": voids["t"]},
        "returns": {"by_method": rets, "total": refunded},
        # the money refunded carries the rounding a return gave back: net sales take line values (review P1)
        "net_sales": s["total"] - (refunded - rets_rounding) - voids["t"],
        "by_method": {"cash": s["cash"] - ret("cash") - voids["cash"], "card": s["card"] - ret("card") - voids["card"],
                      "transfer": s["transfer"] - ret("transfer") - voids["transfer"], "credit": s["credit"] - ret("credit") - voids["credit"],
                      "delivery_cash": s["delivery_cash"] - voids["delivery_cash"]},
        "credit_collected": collected,
        "purchases": pur, "supplier_returns": sret,
        "drawer": {"shifts": shifts, "expected": sum(x["expected_cash"] or 0 for x in shifts),
                   "counted": sum(x["counted_cash"] or 0 for x in shifts),
                   "difference": sum(x["difference"] or 0 for x in shifts)},
    }
