"""Transfer proof: the screenshot of an InstaPay / Vodafone Cash transfer saved with the sale,
so the owner or a manager can check that the money really arrived."""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from ..core import audit, notify
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id

MAX_BYTES = 8 * 1024 * 1024
KINDS = {b"\x89PNG": ("image/png", ".png"), b"\xff\xd8\xff": ("image/jpeg", ".jpg"), b"%PDF": ("application/pdf", ".pdf")}


def _sniff(data: bytes) -> tuple[str, str]:
    for magic, v in KINDS.items():
        if data.startswith(magic):
            return v
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ValidationFailed(msg("attach.file_type"))


def _sale(db: Database, ctx: Context, sale_id: str) -> dict:
    from .service import Sales
    s = db.one("SELECT * FROM sales WHERE id=? AND org_id=?", (sale_id, ctx.org_id))
    if not s:
        raise NotFound(msg("sale.invoice_not_found"))
    Sales._may_view(ctx, dict(s))
    return dict(s)


def attach(db: Database, upload_dir: Path, ctx: Context, sale_id: str, data: bytes, filename: str = "",
           note: str | None = None) -> dict:
    ctx.require("sales.create")
    s = _sale(db, ctx, sale_id)              # who may see the invoice
    from .service import Sales
    Sales._may_edit(ctx, s)                  # ... and who may write on it: its own seller, or sales.totals
    if s["status"] == "voided":
        raise Conflict(msg("sale.invoice_void"))
    if not data:
        raise ValidationFailed(msg("attach.empty_file"))
    if len(data) > MAX_BYTES:
        raise ValidationFailed(msg("attach.too_big"))
    mime, ext = _sniff(data)
    sha = hashlib.sha256(data).hexdigest()
    folder = upload_dir / ctx.org_id / "transfers"          # path never built from user input
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sha}{ext}"
    if not path.exists():
        tmp = path.with_suffix(ext + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    aid, fid = new_id(), new_id()
    # the duplicate checks, the save and the alert in one write: two tills saving the same screenshot at the
    # same moment cannot both find nothing (#324 M2-24)
    with db.transaction():
        if db.one("SELECT 1 FROM sale_attachments a JOIN source_files f ON f.id=a.file_id WHERE a.sale_id=? AND f.sha256=?"
                  " AND a.org_id=?", (sale_id, sha, ctx.org_id)):
            raise Conflict(msg("attach.already_attached"))
        other = db.one("SELECT s.id, s.sale_no FROM sale_attachments a JOIN source_files f ON f.id=a.file_id"
                       " JOIN sales s ON s.id=a.sale_id WHERE a.org_id=? AND f.sha256=? AND a.sale_id<>?"
                       " ORDER BY s.sale_no IS NULL, a.created_at LIMIT 1", (ctx.org_id, sha, sale_id))
        db.execute("INSERT INTO source_files (id, org_id, sha256, filename, mime_type, size_bytes, storage_path, uploaded_by)"
                   " VALUES (?,?,?,?,?,?,?,?)", (fid, ctx.org_id, sha, Path(filename or "transfer").name[:200], mime,
                                                len(data), str(path), ctx.user_id))
        db.execute("INSERT INTO sale_attachments (id, org_id, sale_id, file_id, kind, note, created_by) VALUES (?,?,?,?,?,?,?)",
                   (aid, ctx.org_id, sale_id, fid, "transfer", (note or "").strip()[:200] or None, ctx.user_id))
        audit.record(db, ctx, "sale.attach", "sale", sale_id, after={"file": fid, "size": len(data)})
        if other:   # the same screenshot used for two invoices; one still open has no number yet
            name = lambda no: str(no) if no else "لم تكتمل بعد"  # noqa: E731
            notify.emit(db, ctx, "transfer_duplicate", "error",
                        f"صورة التحويل نفسها سُجّلت مع فاتورتين ({name(other['sale_no'])} و{name(s['sale_no'])})",
                        "راجع التحويل: قد يكون المبلغ نفسه محسوبًا مرتين", "sale", sale_id)
    return {"attachments": listing(db, ctx, sale_id),
            "duplicate_of": (other["sale_no"] or "(لم تكتمل بعد)") if other else None,
            "duplicate_sale_id": other["id"] if other else None}


def listing(db: Database, ctx: Context, sale_id: str) -> list[dict]:
    return [dict(r) for r in db.all(
        "SELECT a.id, a.kind, a.note, a.review, a.review_note, a.confirmed_amount, a.reviewed_at, a.created_at, f.mime_type, f.size_bytes,"
        " u.full_name by_name, r.full_name reviewed_name FROM sale_attachments a JOIN source_files f ON f.id=a.file_id"
        " LEFT JOIN users u ON u.id=a.created_by LEFT JOIN users r ON r.id=a.reviewed_by"
        " WHERE a.org_id=? AND a.sale_id=? ORDER BY a.created_at", (ctx.org_id, sale_id))]


def file(db: Database, upload_dir: Path, ctx: Context, att_id: str) -> tuple[bytes, str]:
    ctx.require("sales.read")
    r = db.one("SELECT a.sale_id, f.storage_path, f.mime_type, f.org_id FROM sale_attachments a JOIN source_files f"
               " ON f.id=a.file_id WHERE a.id=? AND a.org_id=?", (att_id, ctx.org_id))
    if not r:
        raise NotFound(msg("attach.not_found"))
    _sale(db, ctx, r["sale_id"])
    # only the current upload folder, by the file's own name: a path saved elsewhere is never read (#324 X26)
    p = upload_dir / r["org_id"] / "transfers" / Path(r["storage_path"]).name
    if not p.exists():
        raise NotFound(msg("attach.file_missing"))
    return p.read_bytes(), r["mime_type"]


def review(db: Database, ctx: Context, att_id: str, ok: bool, note: str | None = None,
           amount: int | None = None) -> dict:
    """ok with `amount`: this proof shows only that much of the sale's transfer arrived (#324 M2-01). The rest
    is then not counted as received: it funds no refund and shows as a problem in the transfers report."""
    ctx.require("sales.totals")
    r = db.one("SELECT * FROM sale_attachments WHERE id=? AND org_id=?", (att_id, ctx.org_id))
    if not r:
        raise NotFound(msg("attach.not_found"))
    note = (note or "").strip()[:200] or None
    if not ok and not note:
        raise ValidationFailed(msg("attach.problem_required"))
    sale = db.one("SELECT sale_no, paid_transfer FROM sales WHERE id=? AND org_id=?", (r["sale_id"], ctx.org_id))
    if amount is not None:
        if not ok or isinstance(amount, bool) or not isinstance(amount, int) or not 0 < amount <= (sale["paid_transfer"] or 0):
            raise ValidationFailed(msg("attach.amount_invalid"))
    with db.transaction():
        db.execute("UPDATE sale_attachments SET review=?, review_note=?, confirmed_amount=?, reviewed_by=?,"
                   " reviewed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                   ("ok" if ok else "problem", note, amount if ok else None, ctx.user_id, att_id))
        audit.record(db, ctx, "sale.transfer_review", "sale", r["sale_id"], before={"review": r["review"]},
                     after={"review": "ok" if ok else "problem", "note": note, "amount": amount})
        got = transfer_state(db, ctx.org_id, r["sale_id"], sale["paid_transfer"] or 0)
        # the routed account keeps only what was confirmed to have come (Codex on #381)
        from ..finance import money
        money.settle_transfer_review(db, ctx, r["sale_id"], got["fresh_received"])
        if not ok:
            notify.emit(db, ctx, "transfer_problem", "error", f"مشكلة في تحويل فاتورة {sale['sale_no']} ({sale['paid_transfer'] / 100:,.2f} ج)",
                        note, "sale", r["sale_id"])
        elif got["state"] == "problem":     # a part confirmed and nothing else waiting: the rest did not come
            notify.emit(db, ctx, "transfer_problem", "error",
                        f"وصل {got['verified'] / 100:,.2f} ج فقط من تحويل فاتورة {sale['sale_no']}"
                        f" ({sale['paid_transfer'] / 100:,.2f} ج)", note, "sale", r["sale_id"])
    return dict(db.one("SELECT * FROM sale_attachments WHERE id=?", (att_id,)))


def transfer_state(db: Database, org_id: str, sale_id: str, paid_transfer: int) -> dict:
    """A replacement proof covers fresh transfers. Wallet offsets follow their original proof."""
    return _transfer_state(db, org_id, sale_id, paid_transfer, {})


def _transfer_state(db, org, sale_id, paid_transfer, known, rows=None):
    if sale_id in known:
        return known[sale_id]
    offsets = db.all("SELECT id,channel_id,exchange_offset,verified_exchange_offset,wallet_source_sale,wallet_source_verified"
                     " FROM sale_payments WHERE org_id=? AND sale_id=? AND method='transfer' AND exchange_offset>0",
                     (org, sale_id))
    fresh_total = paid_transfer - sum(p["exchange_offset"] for p in offsets)
    if rows is None:
        rows = db.all("SELECT review,confirmed_amount FROM sale_attachments WHERE org_id=? AND sale_id=?",
                      (org, sale_id))
    fresh = _state(rows, fresh_total)
    by_channel, by_payment = {}, {}
    carried_problem = False
    for p in offsets:
        amount = p["exchange_offset"]
        verified = received = 0
        if p["wallet_source_sale"]:
            source_id = p["wallet_source_sale"]
            source_total = db.one("SELECT paid_transfer FROM sales WHERE org_id=? AND id=?", (org, source_id))
            if source_total:
                original = _transfer_state(db, org, source_id, source_total[0], known)
                # A smaller approval cannot identify which of several earlier offsets it still covers.
                if original["verified"] == source_total[0]:
                    verified = amount
                elif original["verified"] >= p["wallet_source_verified"]:
                    verified = p["verified_exchange_offset"]
                received = amount if original["received"] == source_total[0] else verified
        if received < amount:
            carried_problem = True
        by_payment[p["id"]] = {"total": amount, "verified": verified, "received": received}
        channel = by_channel.setdefault(p["channel_id"], {"total": 0, "verified": 0, "received": 0})
        for key, value in (("total", amount), ("verified", verified), ("received", received)):
            channel[key] += value
    verified = fresh["verified"] + sum(p["verified"] for p in by_channel.values())
    received = fresh["received"] + sum(p["received"] for p in by_channel.values())
    if paid_transfer and verified == paid_transfer:
        state = "ok"
    elif carried_problem:
        state = "problem"
    else:
        state = "pending" if offsets and fresh["state"] == "ok" else fresh["state"]
    result = {"verified": verified, "received": received, "state": state, "offsets": by_channel,
              "offsets_by_payment": by_payment,
              "fresh_total": fresh_total, "fresh_verified": fresh["verified"], "fresh_received": fresh["received"]}
    known[sale_id] = result
    return result


def _state(rows, paid_transfer: int) -> dict:
    verified = min(paid_transfer, sum((r["confirmed_amount"] if r["confirmed_amount"] is not None else paid_transfer)
                                      for r in rows if r["review"] == "ok"))
    problem = any(r["review"] == "problem" for r in rows)
    pending = any(r["review"] == "pending" for r in rows)
    partial = any(r["review"] == "ok" and r["confirmed_amount"] is not None for r in rows) and verified < paid_transfer
    if verified >= paid_transfer and rows:
        state = "ok"
    elif not rows:
        state = "missing"
    elif problem or (partial and not pending):
        state = "problem"
    else:
        state = "pending"
    # a reviewer's partial confirmation or problem sets the cap; a new proof still waiting never lifts it (#342)
    short = problem or partial
    return {"verified": verified, "received": verified if short else paid_transfer, "state": state}


def transfers(db: Database, ctx: Context, date_from: str, date_to: str) -> dict:
    """Every sale paid (partly) by transfer in the period, with its proof and review state."""
    from .service import local_day_bounds
    ctx.require("sales.totals")
    try:
        d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed(msg("sale.period_required"))
    rows = [dict(r) for r in db.all(
        "SELECT s.id, s.sale_no, s.completed_at, s.paid_transfer, s.total, s.status, u.full_name cashier,"
        " (SELECT group_concat(DISTINCT c.name) FROM sale_payments p JOIN payment_channels c ON c.id=p.channel_id"
        "   WHERE p.sale_id=s.id AND p.method='transfer') channel,"
        " (SELECT coalesce(sum(p.exchange_offset),0) FROM sale_payments p WHERE p.sale_id=s.id"
        "   AND p.org_id=s.org_id AND p.method='transfer') exchange_offset,"
        " (SELECT count(*) FROM sale_attachments a WHERE a.org_id=s.org_id AND a.sale_id=s.id) proofs,"   # #324 B8
        " (SELECT CASE WHEN sum(a.review='problem') THEN 'problem' WHEN sum(a.review='pending') THEN 'pending'"
        "   WHEN count(*) THEN 'ok' END FROM sale_attachments a WHERE a.org_id=s.org_id AND a.sale_id=s.id) review"
        " FROM sales s LEFT JOIN users u ON u.id=s.created_by WHERE s.org_id=? AND s.paid_transfer>0 AND s.status<>'draft'"
        " AND s.completed_at>=? AND s.completed_at<? ORDER BY s.completed_at DESC",
        (ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]))]
    # the confirmed amounts of the period's proofs in one read (#324 M2-01): "ok" counts what was confirmed, the rest
    # of a sale's transfer counts under its state
    proofs: dict[str, list] = {}
    for p in db.all("SELECT a.sale_id, a.review, a.confirmed_amount FROM sale_attachments a JOIN sales s ON s.id=a.sale_id"
                    " WHERE a.org_id=? AND s.org_id=? AND s.paid_transfer>0 AND s.completed_at>=? AND s.completed_at<?",
                    (ctx.org_id, ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1])):
        proofs.setdefault(p["sale_id"], []).append(p)
    known = {}
    for r in rows:
        own_proofs = proofs.get(r["id"], [])
        if r.pop("exchange_offset"):
            st = _transfer_state(db, ctx.org_id, r["id"], r["paid_transfer"], known, own_proofs)
        else:
            st = _state(own_proofs, r["paid_transfer"])
        r["verified"] = st["verified"]
        r["state"] = "voided" if r["status"] == "voided" else st["state"]
    live = [r for r in rows if r["state"] != "voided"]
    rest = lambda st: sum(r["paid_transfer"] - r["verified"] for r in live if r["state"] == st)  # noqa: E731
    return {"from": d1.isoformat(), "to": d2.isoformat(), "rows": rows,
            "totals": {"all": sum(r["paid_transfer"] for r in live), "missing": rest("missing"),
                       "pending": rest("pending"), "ok": sum(r["verified"] for r in live), "problem": rest("problem")}}
