"""The other receipt-like papers, printed straight to the receipt printer from inside the program:
the return slip, the shift (closing) report and the supplier-return slip.

Same road as a sale receipt (service.print_receipt): the rows are laid out as one bitmap by escpos.render_receipt
(Arabic shaping needs it) and sent with the till's own printer. No page, no print dialog. There is no
silent fallback: with no printer the caller gets PrintFailed(no_printer) and the screen asks what to do.
The HTML pages (/return-receipt, /shift-report, /supplier-return) stay: the screen prints one of them only
when the cashier chooses so."""
from __future__ import annotations

import logging

from ..core import accounts, audit
from ..core.permissions import Context
from ..db import Database
from . import escpos
from .service import PrintFailed, failure_text, require_destination

log = logging.getLogger("pharm.print")

Rows = list[escpos.ReceiptRow]
_amount = escpos._receipt_amount
# A shift that stays open for days carries hundreds of آجل invoices and drawer openings, one line each, and
# the paper grows past what a receipt printer can be given (owner, 7 Dec: the report of a shift open since
# 22/11 printed symbols until the power was cut). The first lines are printed one by one and the rest are
# counted on one line; the totals above them still cover every line, so no money figure changes.
CREDIT_LINES = 25
DRAWER_LINES = 20


def _width(cfg: dict) -> int:
    return escpos.DOTS_58MM if cfg.get("paper") == 58 else escpos.DOTS_80MM


def _org(db: Database, ctx: Context) -> str:
    return db.one("SELECT name FROM organizations WHERE id=?", (ctx.org_id,))["name"]


def _when(cfg: dict, iso: str | None) -> str:
    from . import settings as rs
    return rs.fmt_when(accounts.parse_iso(iso).astimezone(), cfg["time_format"]) if iso else "—"


def _rest(items: list | None, limit: int, what: str) -> Rows:
    """One line counting the detail lines left off the paper, or nothing when they all fit."""
    extra = len(items or []) - limit
    return [("detail", f"و {extra} {what} أخرى (الكشف كامل على الشاشة)", "")] if extra > 0 else []


def _name(it: dict, cfg: dict) -> str:
    if it.get("hide_on_receipt"):
        return "—"
    key = "name_ar" if cfg.get("names") == "ar" else "name_en"
    return escpos.upper_en(it.get(key) or it["name"])


# ------------------------------------------------------------------ the rows of each paper
def return_rows(org: str, x: dict, cfg: dict) -> Rows:
    """Return slip: what came back, how much, how it was refunded, who and why (as the /return-receipt page)."""
    r, sale = x["return"], x["sale"]
    MET = {"cash": "نقدًا من الخزينة", "card": "بالبطاقة", "credit": "على حساب العميل", "transfer": "إلى المحفظة الأصلية"}
    exchange = x["exchange"]
    parts = exchange["refund_due"] if exchange else x["refund_payments"]
    total_back = exchange["settled"]["refund"] if exchange else r["total"]
    sold = accounts.parse_iso(sale["completed_at"]).astimezone().strftime("%d/%m/%Y")
    out: Rows = [("title", cfg.get("title") or org, "")]
    out.extend(("center", ln, "") for ln in cfg.get("lines") or () if ln)
    if cfg.get("header"):
        out.append(("center", cfg["header"], ""))
    out.extend([("rule", "", ""), ("total", "إيصال مرتجع", ""),
                ("small", f"فاتورة رقم {sale['sale_no']}", ""),
                ("small", f"بيعت {sold}", _when(cfg, r["created_at"])),
                ("small", f"سجّله: {r['by_name'] or ''}", "")])
    if sale.get("customer"):
        out.append(("small", f"العميل: {sale['customer']['name']}", ""))
    out.append(("rule", "", ""))
    for line in x["lines"]:
        item = line["item"]
        unit = item["base_unit"] if item.get("base_unit") not in (None, "unit") else "وحدة"
        out.append(("row", _name(item, cfg), f"{line['returned_now']} {unit}"))
    out.append(("rule", "", ""))
    if exchange:
        out.append(("row", "قيمة الأصناف المرتجعة في الاستبدال", _amount(r["total"])))
    out.append(("total", "المبلغ المرتجع", _amount(total_back)))
    for p in parts:
        out.append(("row", MET.get(p["method"], "") + (f" · {p['channel']}" if p.get("channel") else ""), _amount(p["amount"])))
    out.extend([("small", f"السبب: {r['reason']}", ""), ("rule", "", ""), ("small", "توقيع العميل: ................", "")])
    return out


def shift_rows(org: str, r: dict, cfg: dict) -> Rows:
    """Closing report (as the /shift-report page): sales, cash, counted money, difference, drawer, signatures."""
    from ..sales.cash import DENOMINATIONS
    t = lambda iso: _when(cfg, iso)  # noqa: E731
    m = _amount
    k = r["cash_by_kind"]
    diff = r["difference"]
    out: Rows = [("title", org, ""), ("center", f"تقرير إغلاق الشيفت — {r['register_name']}", ""),
                 ("small", f"من {t(r['opened_at'])} ({r['opened_by_name'] or ''})", ""),
                 ("small", f"إلى {t(r['closed_at'])} ({r['closed_by_name'] or ''})", "")]
    if r.get("closed_at"):
        mins = int((accounts.parse_iso(r["closed_at"]) - accounts.parse_iso(r["opened_at"])).total_seconds() // 60)
        out.append(("small", f"مدة الشيفت: {mins // 60} ساعة و{mins % 60} دقيقة", ""))
    out.extend([("rule", "", ""), ("row", "عدد الفواتير", str(r["sales_count"])), ("row", "إجمالي المبيعات", m(r["sales_total"]))])
    for label, key, count in (("الخصومات", "discount_total", None), ("مرتجعات", "returns_total", "returns_count"),
                              ("منها مرتجع على البطاقة", "card_refunds", None), ("منها مرتجع للمحفظة", "transfer_refunds", None),
                              ("منها مرتجع على حساب العميل", "credit_refunds", None)):
        if r.get(key):
            out.append(("row", f"{label} ({r[count]})" if count else label, m(r[key])))
    if r["voided_count"]:
        out.append(("row", "فواتير ملغاة", str(r["voided_count"])))
    out.append(("rule", "", ""))
    split = r.get("delivery_in_count")        # review of 15/12: courier hand-ins apart from the store's cash sales
    sale_rows = ((("مبيعات الصيدلية النقدية", r["store_cash_sales"]), ("فلوس توصيل استلمتها", r["delivery_in"]))
                 if split else (("مبيعات نقدي", k.get("sale", 0)),))
    for label, v in (("رصيد البداية", r["opening_cash"]), *sale_rows,
                     ("تحصيل من العملاء", k.get("customer_payment", 0)), ("مرتجع نقدي", k.get("refund", 0)),
                     ("إلغاء فواتير", k.get("void", 0)), ("مصروفات من الخزينة", k.get("payout", 0)),
                     ("إيداع", k.get("deposit", 0)), ("منها تقريب النقدي (مش مبيعات)", r.get("rounding_total", 0))):
        if v or label == "رصيد البداية":
            out.append(("row", label, m(v)))
            if label == "فلوس توصيل استلمتها" and r.get("delivery_in_old_count"):
                # no brackets: the receipt font draws them as boxes. The count stays, the amount sits in the amount column
                out.append(("row", f"منها من شيفتات قديمة، عدد {r['delivery_in_old_count']}", m(r["delivery_in_old"])))
    out.append(("total", "المتوقع في الخزينة", m(r["expected_cash"])))
    den = r["counted_detail"] or {}
    dens = [(d, den[str(d)]) for d in DENOMINATIONS if den.get(str(d))]
    if dens:
        out.append(("rule", "", ""))
        out.extend(("row", f"{d / 100:g} × {n}", m(d * n)) for d, n in dens)
    if r["counted_cash"] is not None:             # a shift still open has not been counted (the print answered 500)
        out.append(("total", "المعدود", m(r["counted_cash"])))
    if r["status"] == "closed":
        out.append(("total", "مطابق" if not diff else ("عجز" if diff < 0 else "زيادة"), m(abs(diff or 0))))
        # as its page says it: a courier's cash recorded by mistake and corrected to credit after the close is no real shortage
        out.extend(("row", f"من الفرق: مبلغ توصيل الفاتورة {c['sale_no']} سُجّل بالخطأ ثم صُحّح إلى آجل", m(c["cash_amount"]))
                   for c in r.get("delivery_corrections") or [])
    if r["by_channel"]:
        out.append(("rule", "", ""))
        for c in r["by_channel"]:
            out.append(("row", f"{'بطاقة' if c['method'] == 'card' else 'تحويل'} — {c['channel']}", m(c["amount"] - c.get("refunded", 0))))
            if c.get("refunded"):
                out.append(("row", "مرتجع على نفس المحفظة", m(c["refunded"])))
    if r["credit_total"]:
        out.append(("row", "آجل", m(r["credit_total"])))
        credit = r.get("credit_sales") or []
        out.extend(("row", f"آجل فاتورة {c['sale_no']} — {c['customer'] or 'بدون اسم'}", m(c["on_credit"]))
                   for c in credit[:CREDIT_LINES])
        out.extend(_rest(credit, CREDIT_LINES, "فاتورة آجلة"))
    disc = r.get("discount_by_user") or []
    if disc:
        out.append(("rule", "", ""))
        out.extend(("row", f"خصم {d['name'] or ''} ({d['n']} فاتورة)", m(d["total"])) for d in disc)
    fl = r.get("float_left")
    if r["status"] == "closed" and fl is not None:
        out.extend([("rule", "", ""), ("row", "الفكة المتروكة في الخزينة", m(fl))])
        keep = (r.get("float_split") or {}).get("keep") or {}
        out.extend(("row", f"{int(d) / 100:g} × {n}", m(int(d) * n)) for d, n in sorted(keep.items(), key=lambda kv: -int(kv[0])))
        out.append(("row", "المحوَّل إلى الخزينة الرئيسية", m((r["counted_cash"] or 0) - fl)))
        if r.get("float_short"):
            out.append(("row", "الفكة للشيفت الجاي ناقصة", m(r["float_short"])))
            if r.get("float_target"):
                out.append(("row", "الفكة المطلوبة للشيفت الجاي", m(r["float_target"])))
            if r.get("float_reason"):
                out.append(("row", "سبب النقص", r["float_reason"]))
    if r.get("close_note"):
        out.append(("small", f"ملاحظة: {r['close_note']}", ""))
    out.extend([("rule", "", ""), ("row", "فتح الدرج مع البيع النقدي", str(r["drawer_auto_count"])),
                ("row", "فتح الدرج من غير بيع", str(r["drawer_manual_count"]))])
    for d in r["drawer_manual"][:DRAWER_LINES]:
        why = f"{t(d['at'])} {d.get('by') or ''} — {d.get('reason') or ''}" + (f" : {d['note']}" if d.get("note") else "")
        out.append(("detail", why + (" (فشل)" if d.get("outcome") == "failed" else ""), ""))
    out.extend(_rest(r["drawer_manual"], DRAWER_LINES, "مرة فتح للخزينة بدون بيع"))
    out.extend([("rule", "", ""), ("small", "توقيع الكاشير: ..................", ""),
                ("small", "توقيع المستلم: ..................", "")])
    return out


def slip_rows(org: str, r: dict, cfg: dict) -> Rows:
    """Hand-over slip (as the /shift-slip page): what the closer counted, the float he left and what he hands in.

    The owner printed this slip from its page and got a sheet of «؟»: the page goes through the browser's print
    dialog and the receipt printer's Windows driver cannot draw Arabic, while every other paper here is drawn as
    one bitmap and sent straight to the printer (owner 20/12/2026). The same facts, the same reader rule
    (sales.cash.slip_figures), no expected cash, no difference, no breakdown."""
    out: Rows = [("title", org, ""), ("center", f"إيصال تسليم خزينة — {r['register_name'] or ''}", ""),
                 ("small", f"من {_when(cfg, r['opened_at'])} ({r['opened_by_name'] or ''})", ""),
                 ("small", f"إلى {_when(cfg, r['closed_at'])} ({r['closed_by_name'] or ''})", ""),
                 ("rule", "", ""), ("row", "رصيد البداية (الفكة)", _amount(r["opening_cash"] or 0))]
    if r["counted_cash"] is None:
        out.append(("row", "الشيفت ما زال مفتوحًا: اطبع الإيصال بعد إغلاقه", ""))
    else:
        out.append(("row", "ما عُدّ في الخزينة", _amount(r["counted_cash"])))
        if r["float_left"] is not None:
            out.extend([("row", "الفكة المتروكة للشيفت التالي", _amount(r["float_left"])),
                        ("total", "المبلغ المسلَّم", _amount(r["counted_cash"] - r["float_left"]))])
    out.extend([("rule", "", ""), ("small", "الاسم والتوقيع: ................", ""),
                ("small", "هذا إيصال التسليم فقط. تفاصيل الشيفت الكاملة للمالك والمدير.", "")])
    return out


def supplier_return_rows(org: str, r: dict, cfg: dict) -> Rows:
    """Supplier-return slip, narrow for the roll (the A4 /supplier-return page carries the same facts)."""
    show = "total" in r
    out: Rows = [("title", org, ""), ("total", f"إذن مرتجع للمورد رقم {r['return_no']}", ""),
                 ("small", f"المورد: {r['supplier']}", _when(cfg, r["created_at"])),
                 ("small", f"سجّله: {r['by_name'] or ''}", "")]
    if r.get("credit_note_no"):
        out.append(("small", f"إشعار المورد: {r['credit_note_no']}", ""))
    out.append(("rule", "", ""))
    from . import settings as rs
    from ..procurement.returns import slip_lines
    for l in slip_lines(r["lines"]):            # owner 15/12/2026: in the supplier's boxes
        qty = f"{l['qty_text']}{' (بونص)' if l['is_bonus'] else ''}"
        out.append(("row", escpos.upper_en(l["name"]), qty))
        bits = [f"تشغيلة {l['batch_no']}" if l.get("batch_no") else "", f"صلاحية {rs.fmt_month(l['expiry_date'])}" if l.get("expiry_date") else "",
                l.get("reason_label") or ""]
        out.append(("detail", " · ".join(b for b in bits if b), ""))
        if show:
            out.append(("detail", f"سعر ال{l['price_per']} {_amount(l['box_price'])}", _amount(l["value"])))
    if show:
        out.extend([("rule", "", ""), ("total", "الإجمالي", _amount(r["total"]))])
    if r.get("note"):
        out.append(("small", f"ملاحظة: {r['note']}", ""))
    out.extend([("rule", "", ""), ("small", "توقيع الصيدلية: ................", ""),
                ("small", "توقيع مندوب المورد: ................", "")])
    return out


# ------------------------------------------------------------------ sending
def _send(db: Database, ctx: Context, rows: Rows, cfg: dict, action: str, entity: str, entity_id: str) -> dict:
    dest = require_destination(db, ctx)
    try:
        img = escpos.render_receipt(rows, _width(cfg), template=cfg.get("template", "detailed"))
        escpos.send(dest, escpos.receipt_job(img))
    except escpos.PrinterError as e:
        with db.transaction():
            audit.record(db, ctx, action, entity, entity_id, after={"outcome": "not_printed", "error": str(e)[:200]})
        # the same helper the sale receipt uses: one place decides what a failed print says, in the screen's
        # language — a document path used to put the exception's own English text on an Arabic screen
        raise PrintFailed(failure_text(e, str(e))) from e
    with db.transaction():
        audit.record(db, ctx, action, entity, entity_id, after={"outcome": "sent"})
    return {"ok": True}


def print_return_receipt(db: Database, ctx: Context, return_id: str) -> dict:
    from . import settings as rs
    from ..sales.service import Sales
    x = Sales(db).return_receipt(ctx, return_id)           # checks the permission, the organisation, the id
    cfg = rs.get(db, ctx.org_id)
    return _send(db, ctx, return_rows(_org(db, ctx), x, cfg), cfg, "print.return_receipt", "sale_return", x["return"]["id"])


def print_shift_report(db: Database, ctx: Context, shift_id: str) -> dict:
    from . import settings as rs
    from ..sales.cash import CashDrawer
    r = CashDrawer(db).report(ctx, shift_id)               # same access rule as the page (own shift, or manager)
    cfg = rs.get(db, ctx.org_id)
    return _send(db, ctx, shift_rows(_org(db, ctx), r, cfg), cfg, "print.shift_report", "shift", shift_id)


def print_shift_slip(db: Database, ctx: Context, shift_id: str) -> dict:
    """The short hand-over slip, on the receipt printer: the same paper the page shows, drawn as a bitmap."""
    from . import settings as rs
    from ..sales import cash
    r = cash.slip_figures(db, ctx, shift_id)               # permission, the till's door, the closer's own count
    cfg = rs.get(db, ctx.org_id)
    return _send(db, ctx, slip_rows(r["org"], r, cfg), cfg, "print.shift_slip", "shift", shift_id)


def print_supplier_return(db: Database, ctx: Context, return_id: str) -> dict:
    from . import settings as rs
    from ..procurement import returns
    r = returns.get(db, ctx, return_id, on_paper=True)
    cfg = rs.get(db, ctx.org_id)
    return _send(db, ctx, supplier_return_rows(_org(db, ctx), r, cfg), cfg, "print.supplier_return", "supplier_return", return_id)
