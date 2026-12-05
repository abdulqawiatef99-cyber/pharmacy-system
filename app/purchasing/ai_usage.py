"""قياس وتسجيل تكلفة قراءة فواتير المورد بالذكاء الاصطناعي — بند 10 (المالك 05/12 02:09):
«تكلفة كل فاتورة تتقاس وتتكتب».

كل قراءة ناجحة لصورة أو PDF ممسوح تُكتب في جدول ai_usage_log بنموذجها وتوكنزها وتكلفتها
التقديرية (جدول الأسعار في extractors.py، وتاريخ مراجعته مكتوب هناك) — التكلفة محفوظة
كعدد صحيح بالميكرو-دولار (1e-6 دولار) لا ككسر عشري، فجمعها دقيق مهما كتر عدد القراءات.
الملفات المنظمة (Excel / CSV / PDF نصي) بتتقار محليًا وببلاش فلا تُسجَّل، والقراءة الفاشلة لا تُسجَّل
ولا تُحتسب من الحد الشهري (سلوك import_file القائم).

المالك يراجع التكلفة بـ:  python manage.py ai-usage --list
"""
from __future__ import annotations

import logging

from ..core.accounts import iso, utcnow
from ..core.permissions import Context
from ..db import Database, new_id
from . import extractors

log = logging.getLogger("pharm.ai_usage")

FEATURE = "ai_extraction"


def record(db: Database, ctx: Context, *, invoice_id: str | None, kind: str, usage: dict,
           duration_ms: int | None) -> str:
    """One row per successful AI read, written the moment the read succeeds — a paid read
    is always written, even when a later step (file store, draft creation, duplicate
    refusal) fails. invoice_id stays NULL until link_invoice backfills it (NULL = the
    draft never existed). Tolerates a partial usage dict (a fake or older provider):
    whatever came back is stored, and the cost stays NULL when the model is unpriced or
    the token counts are missing. Returns the row id."""
    model = usage.get("model")
    in_tok = usage.get("input_tokens")
    out_tok = usage.get("output_tokens")
    cost = None
    if model and isinstance(in_tok, int) and isinstance(out_tok, int):
        cost = extractors.estimate_cost_micros(model, in_tok, out_tok)
    row_id = new_id()
    with db.transaction():
        db.execute(
            "INSERT INTO ai_usage_log (id, org_id, invoice_id, feature, provider, model, kind,"
            " input_tokens, output_tokens, cost_micros, duration_ms, created_at, created_by)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row_id, ctx.org_id, invoice_id, FEATURE, "anthropic", model, kind,
             in_tok if isinstance(in_tok, int) else None,
             out_tok if isinstance(out_tok, int) else None,
             cost, duration_ms, iso(utcnow()), ctx.user_id))
    return row_id


def link_invoice(db: Database, org_id: str, row_id: str, invoice_id: str) -> None:
    """Backfill the draft invoice id once it exists (see record). Best-effort: the draft
    is already created, so a failed backfill leaves invoice_id NULL and must never fail
    the request (a retry would hit the duplicate-invoice refusal).

    Both sides are bound to org_id (reviewer on PR 626: the match was the row id alone).
    Invoice numbers repeat between pharmacies in the same file — two organisations can each
    hold an AI-77 — so an unbound link writes one pharmacy's cost row onto another's
    invoice and nothing on screen looks wrong. A row or invoice from another organisation
    matches nothing and the row keeps its invoice_id."""
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE ai_usage_log SET invoice_id=? WHERE id=? AND org_id=?"
                " AND EXISTS (SELECT 1 FROM purchase_invoices WHERE id=? AND org_id=?)",
                (invoice_id, row_id, org_id, invoice_id, org_id))
            if cur.rowcount != 1:
                log.warning("ai_usage_log backfill skipped: row %s / invoice %s not in org %s",
                            row_id, invoice_id, org_id)
    except Exception:
        log.exception("ai_usage_log backfill failed for invoice %s", invoice_id)


def summary(db: Database, org_id: str, *, recent: int = 20) -> dict:
    """The owner's cost answer: this month's reads and estimated cost, the all-time totals,
    and the latest per-invoice rows. Costs are integer micro-dollars, so the sums are exact;
    reads of unpriced models count but their cost stays unknown (NULL), so a sum of NULL
    means «not known», not «free»."""
    period = utcnow().strftime("%Y-%m")
    month = db.one(
        "SELECT count(*) n, coalesce(sum(input_tokens),0) in_tok,"
        " coalesce(sum(output_tokens),0) out_tok, sum(cost_micros) cost_micros,"
        " sum(cost_micros IS NULL) unpriced"
        " FROM ai_usage_log WHERE org_id=? AND substr(created_at,1,7)=?", (org_id, period))
    total = db.one(
        "SELECT count(*) n, coalesce(sum(input_tokens),0) in_tok,"
        " coalesce(sum(output_tokens),0) out_tok, sum(cost_micros) cost_micros,"
        " sum(cost_micros IS NULL) unpriced"
        " FROM ai_usage_log WHERE org_id=?", (org_id,))
    rows = db.all(
        "SELECT invoice_id, model, kind, input_tokens, output_tokens, cost_micros, duration_ms,"
        " created_at FROM ai_usage_log WHERE org_id=? ORDER BY created_at DESC LIMIT ?",
        (org_id, recent))
    return {"period": period, "month": dict(month), "total": dict(total),
            "recent": [dict(r) for r in rows]}
