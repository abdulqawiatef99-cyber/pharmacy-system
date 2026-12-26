"""Purchase invoice workflow: import -> review/edit -> approve (posts stock) -> cancel.

Invariants:
- Nothing touches stock, cost or item prices before approve().
- An approved invoice is immutable; corrections are a cancel (reversal) + new invoice.
- Every edit is audited with before/after; the original extraction is kept
  untouched in purchase_invoices.raw_extraction and the source file is kept.
- Concurrent edits are detected with an optimistic version number.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from fractions import Fraction
from functools import lru_cache
from datetime import date
from decimal import Decimal
from pathlib import Path, PurePosixPath

from .. import config as config_mod
from ..catalog import gs1, matching, repack, service as catalog
from ..catalog.normalize import new_card_name, normalize_barcode, normalize_text
from ..core import accounts, audit, notify
from ..core.backup import ORG_FOLDERS
from ..core.clock import paper_day_sql
from ..core.errors import Conflict, DomainError, NotFound, ValidationFailed
from ..core.expiry_rules import LAST_DAY
from ..core.messages import day_read, msg
from ..core.numbers import MAX_SAFE, whole_number
from ..core.permissions import Context
from ..db import Database, new_id
from ..inventory import service as inventory
from . import ai_usage, entry_settings, sanity, validation
from .importers import files
from .model import DISCOUNT_UNSAID, ExtractedInvoice, parse_date, parse_expiry, pct_to_bp, to_piasters

EDITABLE_LINE_FIELDS = {"item_id", "qty", "bonus_qty", "public_price", "discount_bp",
                        "unit_net_price", "tax_amount", "unit_tax_milli", "tax_included", "line_total",
                        "batch_no", "expiry_date", "raw_name", "distributor_margin"}
EDITABLE_HEADER_FIELDS = {"supplier_id", "invoice_no", "invoice_date", "declared_total",
                          "extra_discount", "extra_tax", "notes", "pay_source", "pay_amount", "pay_ref"}
PAY_CREDIT = "credit"          # on the supplier's account (آجل)


@lru_cache(maxsize=4096)
def _daily_rate(daily: float) -> Fraction:
    """What sells in a day, exactly: 13/90, not 0.14444…"""
    return Fraction(daily).limit_denominator(1_000_000)


def _plain(d: Decimal) -> str:
    """0.25 and 25, as a person writes them: 0.2500 and 25.00 are not."""
    text = f"{d:.4f}".rstrip("0").rstrip(".")
    return text or "0"


_KEY_MAP = {"discount_pct": "discount_bp"}


def _db_keys(d: dict) -> dict:
    """Extraction field names -> DB column names, so a later user edit of the
    column clears the matching confidence flag."""
    return {_KEY_MAP.get(k, k): v for k, v in d.items()}


_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def norm_invoice_no(no) -> str:
    """A supplier's invoice number as it is compared: Latin digits, no spaces, upper case. «١٢٣٤٥», «12345»
    and «12345 » are one invoice: the same paper typed twice was two invoices and the supplier was paid twice
    (review 04/12, M-071). The stored number keeps what the person typed; only the comparison is normalized."""
    return re.sub(r"\s+", "", str(no or "").translate(_AR_DIGITS)).upper()


# rows of one purchase list answer; the totals always cover every match (list_with_totals)
LIST_CAP = 5000
# The purchase list's orders (owner request 36). The supplier's invoice number is compared as a number when it
# is all digits (9 before 10, leading zeros ignored, any length); the others come after, as text,
# and an invoice with no number last.
_LIST_DAY = paper_day_sql("pi.invoice_date", "pi.created_at")          # a draft has no approval: the day it was entered
_NO = "trim(coalesce(pi.invoice_no,''))"
_NUM = f"({_NO} <> '' AND {_NO} NOT GLOB '*[^0-9]*')"
_LIST_NO = (f"NOT {_NUM}, {_NO} = '', CASE WHEN {_NUM} THEN length(ltrim({_NO},'0')) END,"
            f" CASE WHEN {_NUM} THEN ltrim({_NO},'0') ELSE {_NO} END")
LIST_ORDERS = {
    "newest": f"{_LIST_DAY} DESC, pi.created_at DESC",
    "date": f"{_LIST_DAY}, {_LIST_NO}, pi.created_at",                # oldest first, like a supplier statement
    "number": f"{_LIST_NO}, {_LIST_DAY}, pi.created_at",
}

# What a purchase price is made of (owner decision F1, 17/11: the price belongs to the owner). Removed from a
# read answer for a person without costs.read, on an invoice that is no longer a draft (review M-039).
# pay_amount is the raw column of pay["amount"]: hiding "pay" alone left the paid-now figure in the answer.
# What the balance beside a purchase line means: the pharmacy's own units that can be sold (not the Hikma
# hospital store's lots, 0039, and not the expired ones, review M-009), and the expired units apart, exactly as the
# item card reads them (app/catalog/card.py). Expects the item aliased `i`; two parameters each: today, branch.
SELLABLE_STOCK_SQL = (f"(SELECT coalesce(sum(CASE WHEN b.expiry_date IS NULL OR {LAST_DAY}>=? THEN sb.qty ELSE 0 END),0)"
                      " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                      " AND b.org_id=sb.org_id WHERE sb.org_id=i.org_id AND sb.branch_id=? AND sb.item_id=i.id"
                      " AND coalesce(b.owner,'pharmacy')='pharmacy')")
EXPIRED_STOCK_SQL = (f"(SELECT coalesce(sum(CASE WHEN b.expiry_date IS NOT NULL AND {LAST_DAY}<? THEN sb.qty ELSE 0 END),0)"
                     " FROM stock_balances sb LEFT JOIN batches b ON b.id=nullif(sb.batch_key,'')"
                     " AND b.org_id=sb.org_id WHERE sb.org_id=i.org_id AND sb.branch_id=? AND sb.item_id=i.id"
                     " AND coalesce(b.owner,'pharmacy')='pharmacy')")

# in a line's field_sources beside its fields' marks: the line tax as it was typed and the quantity it was typed for
# ("6269/2"), kept from the first change of quantity until another tax is typed
TAX_GIVEN = "tax_given"
COST_LINE_FIELDS = ("discount_bp", "unit_net_price", "tax_amount", "unit_tax_milli", "line_total")
# vat_total is the tax the button wrote and vat_undo is the same figures kept for «تراجع»: both are the invoice's
# purchase price in another shape, so they leave with the rest of it (review of #775, 22/12/2026). What this reader saw
# before the button existed stays as it was: the public total is only the sum of the public prices on his screen.
COST_INVOICE_FIELDS = ("declared_total", "computed_total", "extra_discount", "extra_tax", "avg_discount_bp",
                       "pay", "pay_amount", "vat_total", "vat_undo")


def _hide_purchase_cost(inv: dict, lines: list[dict], issues: list[dict]) -> None:
    for line in lines:
        for key in COST_LINE_FIELDS:
            line.pop(key, None)
        if isinstance(line.get("field_sources"), dict):
            line["field_sources"].pop(TAX_GIVEN, None)        # a tax and its quantity: the price at the item's rate
            line["field_sources"].pop(DISCOUNT_UNSAID, None)
    for key in COST_INVOICE_FIELDS:
        inv.pop(key, None)
    # An issue's figures are the same price: a total's declared / computed / difference, a line's expected / actual,
    # a cost per unit, a line's amount (full review 15/12, N6). They leave the issues and what was accepted; the
    # code, the message, the reason, who accepted it and when stay.
    # The two tax messages carry the figures in their words (the tax, the expected tax, one box's share), and the rate
    # beside them gives the net away: they say the same thing without them (Codex, #903).
    for issue in (*issues, *inv.get("acknowledged_issues", ())):
        issue.pop("details", None)
        if issue.get("code") in ("line_tax_not_vat_rate", "line_tax_rounding") and issue.get("message"):
            issue["message"] = validation.MESSAGES[issue["code"]]


class Purchasing:
    def __init__(self, db: Database, settings: config_mod.Settings | None = None,
                 ai_extract=None):
        self.db = db
        self.s = settings or config_mod.load()
        # injectable for tests; default = configured provider (see extractors.py)
        if ai_extract is None:
            from .extractors import from_settings
            provider = from_settings(self.s)
            ai_extract = provider.extract
        self._ai_extract = ai_extract

    # ------------------------------------------------------------ files
    def _store_file(self, ctx: Context, data: bytes, filename: str, mime: str) -> tuple[str, str]:
        sha = hashlib.sha256(data).hexdigest()
        existing = self.db.one("SELECT id FROM source_files WHERE org_id=? AND sha256=?",
                               (ctx.org_id, sha))
        if existing:
            return existing["id"], sha
        ext = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg",
               "image/webp": ".webp", "text/csv": ".csv"}.get(mime, ".xlsx")
        folder = self.s.upload_dir / ctx.org_id            # path never built from user input
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{sha}{ext}"
        if not path.exists():
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        fid = new_id()
        with self.db.transaction():
            self.db.execute("INSERT INTO source_files (id, org_id, sha256, filename, mime_type,"
                            " size_bytes, storage_path, uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
                            (fid, ctx.org_id, sha, Path(filename or "upload").name[:200], mime,
                             len(data), str(path), ctx.user_id))
        return fid, sha

    def get_file(self, ctx: Context, file_id: str) -> tuple[bytes, str, str]:
        """The original of a purchase invoice. Only that: every stored file of the pharmacy used to be served
        here, so `purchases.read` opened another cashier's transfer proof (#324 X14)."""
        ctx.require("purchases.read")
        r = self.db.one("SELECT f.* FROM source_files f WHERE f.id=? AND f.org_id=? AND EXISTS (SELECT 1 FROM"
                        " purchase_invoices pi WHERE pi.org_id=f.org_id AND pi.source_file_id=f.id)",
                        (file_id, ctx.org_id))
        if not r:
            raise NotFound(msg("purchase.file_missing"))
        # the registered path is a record of where the file was written, not where to read it: after a restore
        # into another folder (or on another PC) the old absolute path may still exist, and reading it made a
        # restore look complete with the restored copy missing (#324 X26). Same layout as the backup uses.
        stored = PurePosixPath(str(r["storage_path"]).replace("\\", "/"))
        # one record is shared by every screen that uploaded the same bytes, so its folder can be any of the
        # known ones: a picture sent to the shortage book first and then used as an invoice is still that
        # invoice's original (Codex on #800)
        parent = stored.parent.name
        sub = (parent,) if parent in ORG_FOLDERS and parent != r["org_id"] else ()
        path = self.s.upload_dir.joinpath(r["org_id"], *sub, stored.name)
        if stored.name in ("", ".", "..") or not path.is_file():
            raise NotFound(msg("purchase.file_original_missing"))
        return path.read_bytes(), r["mime_type"], r["filename"]

    # ------------------------------------------------------------ import
    def import_file(self, ctx: Context, data: bytes, filename: str,
                    supplier_id: str | None = None) -> str:
        ctx.require("purchases.create")
        accounts.require_feature(self.db, ctx, "purchasing")
        if not data:
            raise ValidationFailed(msg("purchase.file_empty"))
        if len(data) > self.s.max_upload_bytes:
            raise ValidationFailed(msg("purchase.file_too_large"))
        kind, mime = files.sniff(data, filename)
        if supplier_id:
            catalog.get_supplier(self.db, ctx, supplier_id)

        sha = hashlib.sha256(data).hexdigest()
        dup = self.db.one(
            "SELECT pi.id FROM purchase_invoices pi JOIN source_files f ON f.id=pi.source_file_id"
            " WHERE pi.org_id=? AND f.sha256=? AND pi.status<>'cancelled'", (ctx.org_id, sha))
        if dup:
            raise Conflict(msg("purchase.file_already_invoice"), code="duplicate_file",
                           details={"invoice_id": dup["id"]})

        extracted = files.extract_structured(kind, data)
        # a table file of which nothing was read is no invoice, and nothing of it is kept. A photo or a PDF is never refused
        # for that: the draft shows it beside its lines, for a person to type from
        if kind in ("excel", "csv") and extracted.nothing_read():
            raise ValidationFailed(msg("purchase.file_not_invoice"), code="not_an_invoice")
        usage_row = None
        if extracted is None:   # image or scanned PDF
            accounts.check_usage(self.db, ctx, "ai_extraction")
            t0 = time.monotonic()
            extracted = self._ai_extract(data, mime)      # a failed read is not counted
            # owner 05/12 + reviewer: a paid read is written the moment it succeeds,
            # before anything else that could fail (quota write, file store, draft)
            usage_row = ai_usage.record(self.db, ctx, invoice_id=None, kind=kind,
                                        usage=extracted.usage,
                                        duration_ms=round((time.monotonic() - t0) * 1000))
            accounts.consume_usage(self.db, ctx, "ai_extraction")
        file_id, _ = self._store_file(ctx, data, filename, mime)
        inv_id = self._create_from_extraction(ctx, extracted, kind, file_id, supplier_id)
        if usage_row is not None:
            ai_usage.link_invoice(self.db, ctx.org_id, usage_row, inv_id)
        return inv_id

    def duplicate_of(self, ctx: Context, supplier_id: str | None, invoice_no: str | None,
                     exclude_id: str | None = None) -> str | None:
        """The live invoice already holding this supplier's number, if any (the check update_header makes).
        Compared as one number, not as raw text (M-071)."""
        ctx.require("purchases.create")
        return self._dup_invoice(ctx, supplier_id, invoice_no, exclude_id)

    def _dup_invoice(self, ctx: Context, supplier_id: str | None, invoice_no: str | None,
                     exclude_id: str | None = None) -> str | None:
        """duplicate_of without the permission check: the invoice's own issues are built for readers too."""
        if not supplier_id or not invoice_no:
            return None
        r = self.db.one("SELECT id FROM purchase_invoices WHERE org_id=? AND supplier_id=? AND invoice_no=?"
                        " AND status<>'cancelled' AND id<>?", (ctx.org_id, supplier_id, invoice_no,
                                                               exclude_id or ""))
        if r:
            return r["id"]
        want = norm_invoice_no(invoice_no)
        if not want:
            return None
        rows = self.db.all("SELECT id, invoice_no FROM purchase_invoices WHERE org_id=? AND supplier_id=?"
                           " AND status<>'cancelled' AND id<>?", (ctx.org_id, supplier_id, exclude_id or ""))
        return next((x["id"] for x in rows if norm_invoice_no(x["invoice_no"]) == want), None)

    def create_manual(self, ctx: Context, *, supplier_id: str | None = None) -> str:
        ctx.require("purchases.create")
        from ..sales.service import local_today       # update 1 (owner): the supplier invoice date starts as today
        return self._create_from_extraction(ctx, ExtractedInvoice(method="manual", invoice_date=local_today().isoformat()),
                                            "manual", None, supplier_id)

    def _create_from_extraction(self, ctx: Context, ex: ExtractedInvoice, kind: str,
                                file_id: str | None, supplier_id: str | None) -> str:
        if not ctx.branch_id:
            raise ValidationFailed(msg("purchase.branch_missing"))
        if supplier_id:      # a supplier id typed by the caller: this pharmacy's own, or nothing is created (#324 S5/X11)
            self._own_supplier(ctx, supplier_id)
        # a supplier name read with low confidence is never linked by itself: the invoice's liability would go
        # to whoever it guessed; the person picks the supplier (supplier_missing blocks approval, #324 S24)
        guessed = (ex.header_confidence or {}).get("supplier_name")
        unsure = guessed is not None and guessed < validation.LOW_CONFIDENCE
        supplier_id = supplier_id or (None if unsure else catalog.find_supplier_by_name(self.db, ctx.org_id,
                                                                                        ex.supplier_name))
        if not supplier_id and not unsure:      # no "supplier:" label — try the letterhead text
            for t in ex.header_texts:
                supplier_id = catalog.find_supplier_by_name(self.db, ctx.org_id, t)
                if supplier_id:
                    break
        if supplier_id and ex.invoice_no:
            dup = self.duplicate_of(ctx, supplier_id, ex.invoice_no)
            if dup:
                raise Conflict(msg("purchase.invoice_number_duplicate"),
                               code="duplicate_invoice", details={"invoice_id": dup})
        inv_id = new_id()
        rows = []
        # M-021, the import path only: catalog matching is a read, so every line is resolved before the write
        # transaction is opened and the lock covers just the inserts, the totals and the audit row (needs
        # app/catalog/matching.py confirmed read-only - see the proposal). The other two callers still match
        # inside a write transaction and are out of this patch's scope: _rematch (from update_header) and add_line.
        dup = self._duplicate_file_id(ctx, file_id)   # the same file twice: refuse before the matching work
        if dup:
            raise Conflict(msg("purchase.file_already_invoice"), code="duplicate_file",
                           details={"invoice_id": dup})
        for n, l in enumerate(ex.lines, start=1):
            row = {
                "id": new_id(), "invoice_id": inv_id, "org_id": ctx.org_id, "line_no": n,
                "raw_name": l.raw_name, "raw_code": l.raw_code, "raw_barcode": l.raw_barcode,
                "qty": l.qty, "bonus_qty": l.bonus_qty or 0,
                "public_price": to_piasters(l.public_price),
                "discount_bp": pct_to_bp(l.discount_pct),
                "unit_net_price": to_piasters(l.unit_net_price),
                "tax_amount": to_piasters(l.tax_amount), "line_total": to_piasters(l.line_total),
                "batch_no": l.batch_no, "expiry_date": l.expiry_date,
                "expiry_precision": l.expiry_precision,
                "field_sources": _db_keys(l.sources), "field_confidence": _db_keys(l.confidence),
            }
            whole = l.paper_total()
            if whole is not None:
                priced = {**row, "line_total": whole + (row["tax_amount"] or 0), "field_sources": {**row["field_sources"], "line_total": "inferred"},
                          "field_confidence": {**row["field_confidence"], "line_total": 1.0}}
                if validation.line_amount(priced, draft=True) == priced["line_total"]:      # not where a tax of a few piasters would be read as left out
                    row = priced
            self._apply_match(ctx, row, supplier_id)
            rows.append(row)
        with self.db.transaction():
            # asked again under the write lock: two uploads of one file both passed the check in
            # import_file before either draft existed, and both could be approved (#324 S18)
            dup = self._duplicate_file_id(ctx, file_id)
            if dup:
                raise Conflict(msg("purchase.file_already_invoice"), code="duplicate_file",
                               details={"invoice_id": dup})
            # the program's own serial (0041, owner: shown next to the supplier's invoice number), per branch
            self.db.execute("INSERT INTO branch_counters (org_id, branch_id, kind, next_no) VALUES (?,?,'purchase',1)"
                            " ON CONFLICT(org_id, branch_id, kind) DO NOTHING", (ctx.org_id, ctx.branch_id))
            serial = self.db.one("SELECT next_no FROM branch_counters WHERE org_id=? AND branch_id=? AND kind='purchase'",
                                 (ctx.org_id, ctx.branch_id))["next_no"]
            self.db.execute("UPDATE branch_counters SET next_no=next_no+1 WHERE org_id=? AND branch_id=? AND kind='purchase'",
                            (ctx.org_id, ctx.branch_id))
            self.db.execute(
                "INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, supplier_name_raw,"
                " invoice_no, invoice_date, source_type, source_file_id, extraction_method,"
                " extraction_model, declared_total, extra_discount, extra_tax, raw_extraction,"
                " created_by, serial_no) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (inv_id, ctx.org_id, ctx.branch_id, supplier_id, ex.supplier_name, ex.invoice_no,
                 ex.invoice_date, kind, file_id, ex.method, ex.model, to_piasters(ex.declared_total),
                 to_piasters(ex.extra_discount) or 0, to_piasters(ex.extra_tax) or 0,
                 json.dumps(ex.to_json(), ensure_ascii=False), ctx.user_id, serial))
            for row in rows:
                validation.derive_line(row)
                self._insert_line(row)
            self._refresh_totals(ctx, inv_id)
            audit.record(self.db, ctx, "purchase.import", "purchase_invoice", inv_id,
                         after={"method": ex.method, "lines": len(ex.lines), "file_id": file_id,
                                "warnings": ex.warnings})
        return inv_id

    def _duplicate_file_id(self, ctx: Context, file_id: str | None) -> str | None:
        """The live invoice already made from this source file, if any. One read, no write, so the same
        call is safe both before the write transaction (the early refusal) and inside it (the race guard:
        two uploads of one file pass every read check at once, #324 S18)."""
        if not file_id:
            return None
        row = self.db.one(
            "SELECT pi.id FROM purchase_invoices pi JOIN source_files f ON f.id=pi.source_file_id"
            " WHERE pi.org_id=? AND pi.status<>'cancelled' AND f.sha256=(SELECT sha256 FROM source_files"
            " WHERE id=? AND org_id=?)", (ctx.org_id, file_id, ctx.org_id))
        return row["id"] if row else None

    def _own_supplier(self, ctx: Context, supplier_id: str) -> None:
        if not self.db.one("SELECT 1 FROM suppliers WHERE id=? AND org_id=?", (supplier_id, ctx.org_id)):
            raise NotFound(msg("purchase.supplier_missing"))

    def _apply_match(self, ctx: Context, row: dict, supplier_id: str | None) -> None:
        r = matching.match_line(self.db, ctx.org_id, raw_name=row["raw_name"],
                                raw_code=row.get("raw_code"), raw_barcode=row.get("raw_barcode"),
                                supplier_id=supplier_id)
        row["item_id"] = r.item_id if r.status in ("auto", "suggested") else None
        row["match_method"], row["match_score"] = r.method, r.score
        row["match_status"] = r.status

    def _insert_line(self, row: dict) -> None:
        row = dict(row)
        row["field_sources"] = json.dumps(row["field_sources"])
        row["field_confidence"] = json.dumps(row["field_confidence"])
        cols = ", ".join(row)
        self.db.execute(f"INSERT INTO purchase_invoice_lines ({cols}) VALUES"
                        f" ({', '.join('?' * len(row))})", tuple(row.values()))

    def _refresh_totals(self, ctx: Context, inv_id: str) -> None:
        inv = dict(self.db.one("SELECT * FROM purchase_invoices WHERE id=? AND org_id=?", (inv_id, ctx.org_id)))
        lines = [dict(r) for r in self.db.all(
            "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY line_no",
            (inv_id, ctx.org_id))]
        comp = validation.computed_total(inv, lines)
        if comp is not None and abs(comp) > MAX_SAFE:
            raise ValidationFailed(msg("purchase.invoice_total_over_ceiling"))
        # lines being typed may still lack qty/total: sort without comparing None to int
        h = hashlib.sha256(json.dumps(sorted(
            # the distributor's margin only when there is one: invoices without it keep the hash they had (B3)
            ((normalize_text(l["raw_name"]), l["qty"], l["line_total"], *([l["distributor_margin"]]
              if l.get("distributor_margin") else [])) for l in lines),
            key=lambda t: (t[0], t[1] is None, t[1] or 0, t[2] is None, t[2] or 0, t[3:])),     # margin last (Codex P2 #440)
            default=str).encode()).hexdigest() if lines else None
        self.db.execute("UPDATE purchase_invoices SET computed_total=?, content_hash=? WHERE id=?",
                        (comp, h, inv_id))

    # ------------------------------------------------------------ read
    def receiving_context(self, ctx: Context, inv_id: str) -> Context:
        """Use the branch that receives the invoice's stock for contextual reads."""
        from dataclasses import replace
        ctx.require("purchases.read")
        r = self.db.one("SELECT branch_id FROM purchase_invoices WHERE id=? AND org_id=?", (inv_id, ctx.org_id))
        if not r:
            raise NotFound(msg("purchase.invoice_missing"))
        return replace(ctx, branch_id=r["branch_id"])

    def scan_item(self, ctx: Context, inv_id: str, raw: str) -> dict:
        ctx.require("purchases.edit")
        ctx.require("items.read")
        receiving = self.receiving_context(ctx, inv_id)
        raw = raw.strip()[:100]
        code = gs1.parse(raw)
        barcode = code["gtin"] if code else normalize_barcode(raw) if raw.isdecimal() else None
        if not barcode:
            return {"items": [], "hint": None}
        keys = gs1.gtin_keys(barcode)
        rows = self.db.all(
            f"SELECT DISTINCT i.* FROM item_barcodes b JOIN items i ON i.id=b.item_id AND i.org_id=b.org_id"
            f" WHERE b.org_id=? AND b.barcode IN ({','.join('?' * len(keys))}) AND i.status='active'"
            " AND (i.hidden=0 OR ?)",
            (ctx.org_id, *keys, ctx.can("items.hidden")))
        items = [dict(row) for row in rows]
        if ctx.can("inventory.read"):
            from ..sales.service import local_today
            today = local_today().isoformat()
            for item in items:
                # the same balance the line shows: the pharmacy's sellable units, expired ones named apart
                row = self.db.one("SELECT " + SELLABLE_STOCK_SQL + " stock_qty, " + EXPIRED_STOCK_SQL + " expired_qty"
                                  " FROM items i WHERE i.id=? AND i.org_id=?",
                                  (today, receiving.branch_id, today, receiving.branch_id, item["id"], ctx.org_id))
                item["stock_qty"], item["expired_qty"] = row["stock_qty"], row["expired_qty"]
                item["on_hand_qty"] = row["stock_qty"] + row["expired_qty"]
        return {"items": items, "hint": {"kind": "gs1", **code} if code else None}

    def last_supplier_discount(self, ctx: Context, inv_id: str, item_id: str) -> dict | None:
        """Owner request 23: the discount % this item last came at from this invoice's supplier, as a suggestion
        for the screen. Read only: nothing is written and no line takes it unless the user sends it."""
        ctx.require("purchases.edit")
        ctx.require("costs.read")      # M-039: a discount % off an approved invoice is a purchase price
        inv, _ = self._load(ctx, inv_id)
        if not inv["supplier_id"] or not item_id:
            return None
        r = self.db.one(
            f"SELECT l.discount_bp, p.id invoice_id, p.invoice_no, {paper_day_sql('p.invoice_date', 'p.approved_at')} day"
            " FROM purchase_invoices p JOIN purchase_invoice_lines l ON l.invoice_id=p.id AND l.org_id=p.org_id"
            " WHERE p.org_id=? AND p.supplier_id=? AND p.status='approved' AND p.id<>?"
            " AND l.item_id=? AND l.discount_bp IS NOT NULL AND l.qty>0"
            " ORDER BY day DESC, p.approved_at DESC, p.id DESC, l.line_no DESC LIMIT 1",
            (ctx.org_id, inv["supplier_id"], inv_id, str(item_id)[:100]))
        return {"discount_bp": r["discount_bp"], "invoice_id": r["invoice_id"], "invoice_no": r["invoice_no"],
                "date": r["day"]} if r else None

    def _load(self, ctx: Context, inv_id: str) -> tuple[dict, list[dict]]:
        r = self.db.one("SELECT * FROM purchase_invoices WHERE id=? AND org_id=?",
                        (inv_id, ctx.org_id))
        if not r:
            raise NotFound(msg("purchase.invoice_missing"))
        lines = [dict(x) for x in self.db.all(
            "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY line_no",
            (inv_id, ctx.org_id))]
        return dict(r), lines

    @staticmethod
    def _item_ids(lines: list[dict]) -> str:
        """The items of these lines, each once, as the list that `json_each` reads."""
        return json.dumps(sorted({l["item_id"] for l in lines if l["item_id"]}))

    def issues(self, ctx: Context, inv: dict, lines: list[dict]) -> list[validation.Issue]:
        from ..sales.service import local_today
        # one question for all the lines, not one for each: an open invoice is read at every change
        # (`+org_id`: by the items' own ids; the index of the pharmacy would walk its whole list of items)
        items = {r["id"]: dict(r) for r in self.db.all(
            "SELECT id, public_price, is_drug, pack_size, coalesce(is_service,0) is_service, vat_bp FROM items"
            " WHERE +org_id=? AND id IN (SELECT value FROM json_each(?))", (ctx.org_id, self._item_ids(lines)))}
        dup_no = bool(inv["supplier_id"] and inv["invoice_no"]
                      and self._dup_invoice(ctx, inv["supplier_id"], inv["invoice_no"], exclude_id=inv["id"]))
        dup_content = bool(inv["content_hash"] and self.db.one(
            "SELECT 1 FROM purchase_invoices WHERE org_id=? AND content_hash=? AND status<>'cancelled'"
            " AND id<>? AND coalesce(supplier_id,'')=coalesce(?, '')",
            (ctx.org_id, inv["content_hash"], inv["id"], inv["supplier_id"])))
        out = validation.validate(inv, lines, items=items, today=local_today(),
                                  short_expiry_days=self.s.short_expiry_days,
                                  total_tolerance=self.s.total_tolerance_piasters,
                                  duplicate_no=dup_no, duplicate_content=dup_content,
                                  require_expiry=entry_settings.require_expiry(self.db, ctx.org_id),
                                  # an inclusive line's total may carry its tax only while the VAT button is on:
                                  # with the toggle off approval behaves exactly as it did before the decision
                                  vat_button=entry_settings.vat_button_on(self.db, ctx.org_id))
        if inv["status"] == "draft":
            out = self._ask_of_discounts(lines, out)
        out += self._slow_before_expiry(ctx, inv, lines)
        if inv["supplier_id"] and any((l["bonus_qty"] or 0) > 0 for l in lines):
            # The screen hides bonus for a warehouse supplier (DEV-PUR); a bonus already on a line (supplier switched
            # from a company, or an import) would post free stock nobody can see. Refused until cleared (review P1).
            t = self.db.one("SELECT supplier_type FROM suppliers WHERE id=? AND org_id=?",
                            (inv["supplier_id"], ctx.org_id))
            if t and t["supplier_type"] == "warehouse":
                for l in lines:
                    if (l["bonus_qty"] or 0) > 0:
                        out.append(validation.Issue(
                            "error", "warehouse_bonus",
                            "المورد مخزن ومفيش بونص في فواتير المخازن: البونص مسجّل على السطر ده ومش ظاهر."
                            " غيّر نوع المورد لشركة أو امسح البونص قبل الاعتماد",
                            l["id"], "bonus_qty", {"bonus_qty": l["bonus_qty"]}))
        if inv["status"] == "draft":
            out += sanity.unusual_issues(self.db, inv, lines, items, entry_settings.get(self.db, ctx.org_id))
        return out

    @staticmethod
    def _unsaid_discounts(lines: list[dict]) -> list[tuple[dict, Decimal, bool]]:
        """(line, its discount as the file writes it, does it still wait for a person), where nothing in the file says how that
        figure is read. A discount typed by hand on the line is his own, and is not among them."""
        out = []
        for l in (x for x in lines if DISCOUNT_UNSAID in x["field_sources"]):
            src, conf = json.loads(l["field_sources"]), json.loads(l["field_confidence"])
            if src.get("discount_bp") == "read":
                out.append((l, Decimal(src[DISCOUNT_UNSAID]), conf["discount_bp"] < validation.LOW_CONFIDENCE))
        return out

    def _ask_of_discounts(self, lines: list[dict], issues: list[validation.Issue]) -> list[validation.Issue]:
        """One question for the invoice, before everything else it says, and not a doubtful value on each of its lines. Answered, it
        says what was chosen and offers the other reading: one wrong press is not forty lines to correct."""
        unsaid = self._unsaid_discounts(lines)
        if not unsaid:
            return issues
        waits = {l["id"] for l, _, wait in unsaid if wait}
        line, written, _ = next((u for u in unsaid if u[2]), unsaid[0])
        now = None if waits else "fraction" if line["discount_bp"] == pct_to_bp(written * 100) else "percent"
        ask = validation.Issue(*(("error", "discount_reading", msg("purchase.discount_reading")) if waits else
                                 ("info", "discount_reading", msg("purchase.discount_reading_said"))), None, "discount_bp",
                               {"fraction": _plain(written * 100), "percent": _plain(written), "now": now})
        return [ask, *(i for i in issues if not (i.code == "low_confidence" and i.field == "discount_bp" and i.line_id in waits))]

    def read_discounts_as(self, ctx: Context, inv_id: str, reading: str, version: int | None) -> dict:
        """His answer to that question: `fraction` (0.25 is 25%) or `percent` (0.25 is a quarter of one per cent), for every line
        whose discount nobody typed by hand."""
        ctx.require("purchases.edit")
        if reading not in ("fraction", "percent"):
            raise ValidationFailed(msg("purchase.value_invalid", field="reading"))
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            unsaid = self._unsaid_discounts([dict(r) for r in self.db.all(
                "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY line_no", (inv_id, ctx.org_id))])
            if not unsaid:
                raise Conflict(msg("purchase.discount_reading_none"), code="issue_not_found")
            vat_on = entry_settings.vat_button_on(self.db, ctx.org_id)
            for l, written, _ in unsaid:
                src, conf = json.loads(l["field_sources"]), json.loads(l["field_confidence"])
                bp = pct_to_bp(written * 100 if reading == "fraction" else written)
                # what was worked out from the other reading is worked out again, as after an edit of the line itself
                stale = [k for k in ("unit_net_price", "line_total") if src.get(k) in ("inferred", "allocated")] if bp != l["discount_bp"] else []
                for k in stale:
                    src.pop(k)
                    if conf.get(k, 1.0) >= validation.LOW_CONFIDENCE:        # what the paper holds there was not read: still a question, whatever the discount is
                        conf.pop(k, None)
                conf["discount_bp"] = 1.0
                now = validation.derive_line({**l, **dict.fromkeys(stale), "discount_bp": bp, "field_sources": src, "field_confidence": conf})
                self.db.execute("UPDATE purchase_invoice_lines SET discount_bp=?, unit_net_price=?, line_total=?, field_sources=?,"
                                " field_confidence=? WHERE id=? AND org_id=?",
                                (now["discount_bp"], now["unit_net_price"], now["line_total"], json.dumps(now["field_sources"]),
                                 json.dumps(now["field_confidence"]), l["id"], ctx.org_id))
                if inv.get("vat_undo") and "line_total" in stale:
                    self._vat_record_edit(ctx, inv_id, l["id"], {"discount_bp": bp}, l["qty"], vat_on, True)
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.discount_reading", "purchase_invoice", inv_id,
                         before={"discount_bp": {l["line_no"]: l["discount_bp"] for l, _, _ in unsaid}},
                         after={"reading": reading, "written": {l["line_no"]: _plain(w) for l, w, _ in unsaid}})
        return self.get(ctx, inv_id)

    NEAR_DAYS = 90          # an item is "near expiry" from 3 months before its date (U2-22)

    def _slow_before_expiry(self, ctx: Context, inv: dict, lines: list[dict]) -> list[validation.Issue]:
        """U2-22: from the last 90 days' sales, how much of this line will sell before it gets near its expiry.
        More than that needs a written reason to approve. Items never sold here are left out (a new item would
        always be flagged)."""
        from ..procurement.service import Procurement
        from ..sales.service import local_today
        today = local_today()
        acks = {(a.get("code"), a.get("line_id") or "", json.dumps(a.get("details") or {}, sort_keys=True))
                for a in json.loads(inv.get("acknowledged_issues") or "[]")}
        p, out, by_item = Procurement(self.db, today=today), [], {}
        if inv.get("branch_id") and inv["branch_id"] != ctx.branch_id:      # the branch that receives the goods
            from dataclasses import replace as _replace                       # (Codex P2 on #406)
            ctx = _replace(ctx, branch_id=inv["branch_id"])
        for l in lines:
            if l.get("item_id") and l.get("expiry_date") and l.get("qty") and l["expiry_date"] >= today.isoformat():
                by_item.setdefault(l["item_id"], []).append(l)       # expired lines: refused by "expired" already
        # three questions for the whole invoice, not four per item on every cell edit (M-036)
        ids = list(by_item)
        items = {}
        usage = {}
        shelf = {}
        for k in range(0, len(ids), p.BATCH):
            chunk = ids[k:k + p.BATCH]
            for r in self.db.all("SELECT id, pack_size, is_service FROM items WHERE +org_id=? AND id IN (%s)"
                                 % ",".join("?" * len(chunk)), (ctx.org_id, *chunk)):
                items[r["id"]] = r
        live = [i for i in ids if i in items and not items[i]["is_service"]]
        if live:
            usage = p._usage_many(ctx, live, 90)
            shelf = p._sellable_many(ctx, [i for i in live if usage[i]["daily"] > 0])
        for item_id, group in by_item.items():
            it = items.get(item_id)
            if not it or it["is_service"]:
                continue
            daily = usage[item_id]["daily"]
            if daily <= 0:
                continue
            ahead = max(shelf[item_id][0], 0)       # the shelf sells first, then the lines, earliest expiry first
            for l in sorted(group, key=lambda x: (x["expiry_date"], x.get("line_no") or 0)):
                days = (date.fromisoformat(l["expiry_date"]) - today).days
                qty = (l["qty"] + (l["bonus_qty"] or 0)) * it["pack_size"]
                cap = _daily_rate(daily) * max(0, days - self.NEAR_DAYS)
                will = max(0, int(cap + Fraction(1, 2)) - ahead)             # half up
                ahead += qty
                if will >= qty:
                    continue
                # the match keeps only what the person accepted (this expiry, this quantity): the sales of the day
                # and the date moving on do not undo the acceptance (independent review)
                details = {"item_id": item_id, "expiry": l["expiry_date"], "qty": qty}   # a re-matched item re-asks
                i = validation.Issue("error", "slow_before_expiry",
                                     f"هتبيع حوالي {min(will, qty)} من {qty} وحدة قبل ما يقرب ينتهي (البيع حوالي"
                                     f" {daily * 30:.0f} في الشهر، والصلاحية بعد {days // 30} شهر): اكتب السبب",
                                     l["id"], "expiry_date", details)
                i.acknowledged = ("slow_before_expiry", l["id"], json.dumps(details, sort_keys=True)) in acks
                out.append(i)
        return out

    def _pay_now(self, ctx: Context, inv: dict, net_total: int) -> dict | None:
        """What approval pays now, refused before any write: more than the invoice is impossible (an advance goes
        through the payments screen), a transfer / wallet needs its reference, the person needs the right to pay
        suppliers and to use that money place, and the drawer needs an open shift with the cash in it."""
        plan = self.pay_plan(ctx, inv)
        if plan["source"] == PAY_CREDIT:
            return None
        amount = net_total if plan["amount"] is None else plan["amount"]
        if amount > net_total:
            raise ValidationFailed(msg("purchase.paid_over_total", paid=f"{amount / 100:,.2f}", total=f"{net_total / 100:,.2f}"), code="pay_above_total")
        if amount <= 0:
            return None
        if not inv["supplier_id"]:
            raise ValidationFailed(msg("purchase.pay_supplier_first"))
        from ..procurement import suppliers
        due = suppliers.balance(self.db, ctx.org_id, inv["supplier_id"]) + net_total
        if amount > max(due, 0):     # the supplier already holds money of ours: that credit is used first (review P2)
            raise ValidationFailed(msg("purchase.paid_over_due", due=f"{max(due, 0) / 100:,.2f}"), code="pay_above_due",
                                   details={"due": max(due, 0), "amount": amount})
        ctx.require("suppliers.pay")
        from ..finance import money
        src = money.check_source(self.db, ctx, plan["source"])
        if src == money.DRAWER:
            money.drawer_check(self.db, ctx, amount)       # an open shift, and never below zero
        elif src != money.OUTSIDE and not plan["ref"] and \
                money._account(self.db, ctx, src)["kind"] in ("bank", "wallet"):    # the kind only, no balance (Codex P2)
            raise ValidationFailed(msg("purchase.pay_reference_required"), code="pay_ref_required")
        return {**plan, "amount": amount}

    def pay_plan(self, ctx: Context, inv: dict) -> dict:
        """«طريقة الدفع» as approval will apply it: the chosen source, or the default by supplier type (a warehouse
        is paid cash from the drawer, anyone else on the account); amount None = the whole invoice."""
        src = inv.get("pay_source")
        default = src is None and inv.get("status", "draft") == "draft"
        if src is None and not default:
            src = PAY_CREDIT          # approved before the payment method existed: it went on the account
        if default:
            t = self.db.one("SELECT supplier_type FROM suppliers WHERE id=? AND org_id=?",
                            (inv.get("supplier_id"), ctx.org_id)) if inv.get("supplier_id") else None
            src = "drawer" if t and t["supplier_type"] == "warehouse" else PAY_CREDIT
        return {"source": src, "amount": None if src == PAY_CREDIT else inv.get("pay_amount"),
                "ref": inv.get("pay_ref"), "default": default}

    def _hide_names(self, ctx: Context, lines: list[dict]) -> None:
        """An approved invoice names a hidden item «صنف مخفي» to a person who may not see it, as an order does; the line
        stays. His own draft he typed himself (security review 22/12/2026, A1)."""
        from ..procurement.purchase_plan import HIDDEN_LABEL, _hidden_of
        hidden = _hidden_of(self.db, ctx, [l["item_id"] for l in lines])
        for l in lines:
            if l["item_id"] in hidden:
                l.update(raw_name=HIDDEN_LABEL, raw_code=None, raw_barcode=None)
                if l.get("item"):
                    l["item"] = {**l["item"], "name_en": HIDDEN_LABEL, "name_ar": HIDDEN_LABEL, "code": None, "strength": None,
                                 "dosage_form": None}

    def get(self, ctx: Context, inv_id: str, *, with_candidates: bool = True) -> dict:
        ctx.require("purchases.read")
        inv, lines = self._load(ctx, inv_id)
        if inv["status"] == "draft":
            # A draft saved by a previous version may still have its old cached calculation.
            inv["computed_total"] = validation.computed_total(inv, lines)
        issues = self.issues(ctx, inv, lines)
        from ..sales.service import local_today
        today = local_today().isoformat()
        items = {r["id"]: dict(r) for r in self.db.all(          # one question for all the lines, as in `issues`
            "SELECT id, name_en, name_ar, strength, dosage_form, pack_size, code,"
            " pack_unit_name, base_unit_name, public_price, vat_bp,"
            " " + SELLABLE_STOCK_SQL + " stock_qty, " + EXPIRED_STOCK_SQL + " expired_qty"
            " FROM items i WHERE +org_id=? AND id IN (SELECT value FROM json_each(?))",
            (today, inv["branch_id"], today, inv["branch_id"], ctx.org_id, self._item_ids(lines)))}
        from ..recalls.service import held_back
        held = held_back(self.db, ctx, inv["branch_id"], items)
        for l in lines:
            l["field_sources"] = json.loads(l["field_sources"])
            l["field_confidence"] = json.loads(l["field_confidence"])
            if l["item_id"]:
                item = items.get(l["item_id"])
                l["item"] = {k: v for k, v in item.items() if k not in ("id", "stock_qty", "expired_qty")} if item else None
                if item and ctx.can("inventory.read"):
                    # the balance beside the line is what the pharmacy can sell (review M-009: the pharmacy's own
                    # lots, not expired ones) and never the Hikma hospital store's (0039) - the same figure the item
                    # card and the purchases plan use. The expired units are named apart, so the shelf's total is
                    # still there: a line that said 456 where 240 can be sold sent the pharmacist to buy for a
                    # shelf he does not have.
                    l["stock_qty"], l["expired_qty"] = item["stock_qty"] - held.get(l["item_id"], {"units": 0})["units"], item["expired_qty"]      # nor under a recall
                    l["on_hand_qty"] = item["stock_qty"] + item["expired_qty"]
                else:
                    l["stock_qty"] = l["expired_qty"] = l["on_hand_qty"] = None
            if with_candidates and l["match_status"] in ("suggested", "unmatched"):
                cands = matching.fuzzy_candidates(self.db, ctx.org_id, l["raw_name"], 5)
                if l["item_id"] and l["item"] and (l["match_method"] == "alias" or all(c.item_id != l["item_id"] for c in cands)):
                    # found by its barcode or the supplier's code, and written under another name: shown too, or nobody could say yes to it. And what a
                    # person said of this writing at another price stands first, with the reason beside it
                    cands = [c for c in cands if c.item_id != l["item_id"]]
                    cands.insert(0, matching.Candidate(l["item_id"], l["item"]["name_en"] or l["item"]["name_ar"], matching.paper_score(
                        self.db, ctx.org_id, l["item_id"], l["raw_name"]), [l["match_method"]]))
                l["candidates"] = [c.__dict__ for c in cands]
                l["new_name"] = next(iter(new_card_name(l["raw_name"]).values()))
        inv["acknowledged_issues"] = json.loads(inv["acknowledged_issues"])
        inv.pop("raw_extraction", None)
        inv["pay"] = self.pay_plan(ctx, inv)
        # owner request 22: shown only, never stored and never used in a purchase amount
        inv["public_total"], whole = validation.public_total(lines)
        inv["avg_discount_bp"] = validation.average_discount_bp(inv["public_total"], inv["computed_total"]) \
            if whole else None
        shown = [i.as_dict() for i in issues]
        if inv["status"] != "draft" and not ctx.can("costs.read"):
            # owner decision F1 (17/11): the purchase price is the owner's; an approved invoice is a record, so
            # whoever enters invoices (purchases.edit) still sees a draft's prices, and nobody else sees an
            # approved one (review full-2026-12-04 M-039), its issues included (full review 15/12, N6)
            _hide_purchase_cost(inv, lines, shown)
        if inv["status"] != "draft":
            self._hide_names(ctx, lines)
        if inv["supplier_id"]:
            s = self.db.one("SELECT name, supplier_type FROM suppliers WHERE id=? AND org_id=?",
                            (inv["supplier_id"], ctx.org_id))
            inv["supplier_name"] = s["name"] if s else None
            inv["supplier_type"] = s["supplier_type"] if s else None
        return {"invoice": inv, "lines": lines, "issues": shown,
                "labels": self._labels(ctx, inv_id) if inv["status"] == "approved" else {},
                "entry_order": entry_settings.get(self.db, ctx.org_id)["field_order"],
                "vat_button": entry_settings.vat_button_on(self.db, ctx.org_id),
                "can_approve": inv["status"] == "draft" and not validation.blocking(issues)}

    def _labels(self, ctx: Context, inv_id: str) -> dict[str, dict]:
        """{item: {"boxes", "old", "new"}}, for the labels of an approved invoice: the boxes left of it, and the public price
        that approving it changed, if it did. The first price of an item that had none is no change, as in the price changes
        report. A hidden item is left out for whoever may not see it: its label is not printed for him either."""
        from ..procurement.purchase_plan import _hidden_of
        from ..procurement.returns import boxes_left
        out: dict[str, dict] = {iid: {"boxes": n} for (_, iid), n in boxes_left(self.db, ctx.org_id, [(inv_id, None)]).items()}
        for iid in _hidden_of(self.db, ctx, out):
            del out[iid]
        was: dict[str, dict] = {}
        for r in self.db.all(                      # by the items themselves: never through every purchase line of the pharmacy
                "SELECT item_id, previous_price, public_price FROM item_price_history WHERE org_id=? AND ref_id=?"
                " AND source='purchase_invoice' AND item_id IN (SELECT value FROM json_each(?)) ORDER BY rowid",
                (ctx.org_id, inv_id, json.dumps(list(out)))):
            was.setdefault(r["item_id"], {"old": r["previous_price"]})["new"] = r["public_price"]
        for iid, c in was.items():
            if c["old"] not in (None, c["new"]):
                out[iid].update(c)
        return out

    def _list_where(self, ctx: Context, status, date_from, date_to, supplier_id) -> tuple[str, list, bool]:
        where, params = " WHERE pi.org_id=?", [ctx.org_id]
        if status:
            where += " AND pi.status=?"
            params.append(status)
        if supplier_id:
            where += " AND pi.supplier_id=?"
            params.append(supplier_id)
        dated = False
        if date_from and date_to and status != "draft":      # open drafts always show, whatever their date
            try:
                d1, d2 = date.fromisoformat(date_from), date.fromisoformat(date_to)
            except ValueError:
                raise ValidationFailed(msg("purchase.date_invalid"))
            where += f" AND {_LIST_DAY} BETWEEN ? AND ?"
            params += [d1.isoformat(), d2.isoformat()]
            dated = True
        return where, params, dated

    def list(self, ctx: Context, status: str | None = None, limit: int = 50, date_from: str | None = None,
             date_to: str | None = None, supplier_id: str | None = None, order: str | None = None) -> list[dict]:
        ctx.require("purchases.read")
        if (order or "newest") not in LIST_ORDERS:
            raise ValidationFailed(msg("purchase.order_invalid"))
        where, params, dated = self._list_where(ctx, status, date_from, date_to, supplier_id)
        # owner decision F1 (17/11) / review full-2026-12-04 M-039: the invoice's own money columns are the
        # owner's too, not only the invoice screen's - the list and its totals used to hand them to every
        # purchases.read holder, which is the assistant
        cost = "pi.declared_total, pi.computed_total," if ctx.can("costs.read") else ""
        q = ("SELECT pi.id, pi.serial_no, pi.invoice_no, pi.invoice_date, pi.status, pi.source_type,"
             f" {cost} pi.created_at, pi.approved_at, s.name supplier_name,"
             " (SELECT count(*) FROM purchase_invoice_lines l WHERE l.invoice_id=pi.id) lines"
             " FROM purchase_invoices pi LEFT JOIN suppliers s ON s.id=pi.supplier_id" + where)
        if dated:
            limit = LIST_CAP
        q += f" ORDER BY {LIST_ORDERS[order or 'newest']} LIMIT ?"
        params.append(min(limit, LIST_CAP))
        return [dict(r) for r in self.db.all(q, tuple(params))]

    def list_with_totals(self, ctx: Context, status: str | None = None, date_from: str | None = None,
                         date_to: str | None = None, supplier_id: str | None = None,
                         order: str | None = None) -> dict:
        """The list (up to LIST_CAP rows) and the totals of EVERY matching invoice (QA-29, like #479 for sales):
        the screen added up only the rows it got, so a period past the cap showed a short total silently.
        An approved invoice counts with what was posted (computed), as the screen does."""
        rows = self.list(ctx, status, date_from=date_from, date_to=date_to, supplier_id=supplier_id, order=order)
        where, params, _ = self._list_where(ctx, status, date_from, date_to, supplier_id)
        t = self.db.one(
            "SELECT count(*) n, sum(pi.status='approved') na,"
            " sum(CASE WHEN pi.status='approved' THEN coalesce(pi.computed_total, pi.declared_total, 0) END) total"
            " FROM purchase_invoices pi" + where, tuple(params))
        totals = {"count": t["n"], "approved_count": t["na"] or 0}
        if ctx.can("costs.read"):                 # M-039: the money total of the period, the owner's alone
            totals["approved_total"] = t["total"] or 0
        return {"rows": rows, "totals": totals, "capped": t["n"] > len(rows)}

    # ------------------------------------------------------------ edit
    def _draft_for_update(self, ctx: Context, inv_id: str, version: int | None) -> dict:
        inv = self.db.one("SELECT * FROM purchase_invoices WHERE id=? AND org_id=?",
                          (inv_id, ctx.org_id))
        if not inv:
            raise NotFound(msg("purchase.invoice_missing"))
        if inv["status"] != "draft":
            raise Conflict(msg("purchase.invoice_not_draft"), code="not_draft")
        if version is not None and inv["version"] != version:
            raise Conflict(msg("purchase.stale_version_other_user"), code="stale_version",
                           details={"current_version": inv["version"]})
        return dict(inv)

    def _bump(self, inv_id: str) -> None:
        self.db.execute("UPDATE purchase_invoices SET version=version+1 WHERE id=?", (inv_id,))

    def update_header(self, ctx: Context, inv_id: str, changes: dict, version: int | None) -> dict:
        ctx.require("purchases.edit")
        bad = set(changes) - EDITABLE_HEADER_FIELDS
        if bad:
            raise ValidationFailed(msg("purchase.fields_not_editable", fields=", ".join(sorted(bad))))
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            clean = {}
            for k, v in changes.items():
                if k == "supplier_id" and v:
                    catalog.get_supplier(self.db, ctx, v)
                if k in ("declared_total", "extra_discount", "extra_tax") and v is not None:
                    try:
                        v = whole_number(v)          # piasters: 100.5 or true is refused, never cut
                    except (TypeError, ValueError):
                        raise ValidationFailed(msg("purchase.value_invalid", field=k))
                    if v < 0:
                        raise ValidationFailed(msg("purchase.value_negative"))
                if k in ("extra_discount", "extra_tax") and v is None:
                    v = 0
                if k == "pay_amount" and v is not None:
                    try:
                        v = whole_number(v)
                    except (TypeError, ValueError):
                        raise ValidationFailed(msg("purchase.paid_amount_invalid"))
                    if v < 0:
                        raise ValidationFailed(msg("purchase.paid_amount_negative"))
                if k == "pay_source":
                    v = (str(v).strip() or None) if v is not None else None
                    if v not in (None, PAY_CREDIT, "drawer", "treasury", "outside"):
                        from ..finance import money
                        try:      # an active account of this pharmacy, stored by its id; who may pay is checked at approval
                            v = money.resolve(self.db, ctx, v)
                            money._account(self.db, ctx, v)
                        except NotFound:
                            raise ValidationFailed(msg("purchase.payment_method_missing"), code="unknown_source")
                if k == "pay_ref":
                    v = (str(v or "").strip()[:60]) or None
                if k == "invoice_date" and v:
                    # owner 05/12: the date is typed day/month/year, so it is read the same way as every other date
                    # in the program (parse_date): 26/11/2026 is 26 November, 03/12/2026 is 3 December, and
                    # 11/26/2026 is refused rather than guessed. ISO is still accepted, so nothing else changes.
                    iso = parse_date(v)
                    if not iso:            # the ISO shapes fromisoformat knows are still accepted, exactly as before
                        try:
                            iso = date.fromisoformat(str(v)).isoformat()
                        except (TypeError, ValueError):
                            raise ValidationFailed(msg("purchase.invoice_date_invalid"))
                    d = date.fromisoformat(iso)
                    from ..sales.service import local_today
                    if d > local_today():          # U2-0: a supplier invoice is never dated after today
                        raise ValidationFailed(msg("purchase.invoice_date_future"),
                                               code="invoice_date_future")
                    v = d.isoformat()
                clean[k] = v
            if clean.get("invoice_no"):
                # the unique index only knows the exact text; «12345 » or «١٢٣٤٥» slipped past it (M-071)
                dup = self.duplicate_of(ctx, clean.get("supplier_id", inv["supplier_id"]), clean["invoice_no"],
                                        exclude_id=inv_id)
                if dup:
                    raise Conflict(msg("purchase.invoice_number_duplicate"),
                                   code="duplicate_invoice", details={"invoice_id": dup})
            if clean:
                sets = ", ".join(f"{k}=?" for k in clean)
                try:
                    self.db.execute(f"UPDATE purchase_invoices SET {sets} WHERE id=?",
                                    (*clean.values(), inv_id))
                except sqlite3.IntegrityError as e:
                    raise Conflict(msg("purchase.invoice_number_duplicate"),
                                   code="duplicate_invoice") from e
                after = dict(clean)
                if "supplier_id" in clean and (clean["supplier_id"] or None) != (inv["supplier_id"] or None):
                    rematched = self._rematch(ctx, inv_id, clean["supplier_id"] or None)
                    if rematched:
                        after["rematched"] = rematched
                self._refresh_totals(ctx, inv_id)
                self._bump(inv_id)
                audit.record(self.db, ctx, "purchase.header_edit", "purchase_invoice", inv_id,
                             before={k: inv[k] for k in clean}, after=after)
        return self.get(ctx, inv_id)

    def _rematch(self, ctx: Context, inv_id: str, supplier_id: str | None) -> list[dict]:
        """The supplier was corrected: a line matched through the old supplier's own codes or names is matched
        again as if the invoice had been read under the right one (#324 S19: SKU9 is the 100 mg item at one
        supplier and the 200 mg item at another). A line a person confirmed keeps its item."""
        changed = []
        for l in self.db.all("SELECT id, raw_name, raw_code, raw_barcode, item_id, match_method, match_status"
                             " FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? AND match_status<>'confirmed'"
                             " ORDER BY line_no", (inv_id, ctx.org_id)):
            row = {"raw_name": l["raw_name"], "raw_code": l["raw_code"], "raw_barcode": l["raw_barcode"]}
            self._apply_match(ctx, row, supplier_id)
            if (row["item_id"], row["match_method"], row["match_status"]) == \
                    (l["item_id"], l["match_method"], l["match_status"]):
                continue
            self.db.execute("UPDATE purchase_invoice_lines SET item_id=?, match_method=?, match_score=?, match_status=?"
                            " WHERE id=? AND org_id=?", (row["item_id"], row["match_method"], row["match_score"],
                                                         row["match_status"], l["id"], ctx.org_id))
            changed.append({"line_id": l["id"], "from": l["item_id"], "to": row["item_id"]})
        return changed

    def update_line(self, ctx: Context, inv_id: str, line_id: str, changes: dict,
                    version: int | None) -> dict:
        ctx.require("purchases.edit")
        bad = set(changes) - EDITABLE_LINE_FIELDS - {"confirm_fields"}
        if bad:
            raise ValidationFailed(msg("purchase.fields_not_editable", fields=", ".join(sorted(bad))))
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            line = self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND invoice_id=?"
                               " AND org_id=?", (line_id, inv_id, ctx.org_id))
            if not line:
                raise NotFound(msg("purchase.line_missing"))
            line = dict(line)
            before = {k: line.get(k) for k in changes if k != "confirm_fields"}
            upd: dict = {}
            if inv.get("vat_undo") and {"tax_amount", "unit_tax_milli"} & set(changes):
                line = self._vat_record_typed(ctx, inv_id, line)
                upd = {k: line[k] for k in ("tax_amount", "unit_tax_milli")}
            src, conf = json.loads(line["field_sources"]), json.loads(line["field_confidence"])
            for k, v in changes.items():
                if k == "confirm_fields":
                    # user confirms values as shown (e.g. a low-confidence AI read)
                    for f in v or []:
                        if f in EDITABLE_LINE_FIELDS or f in conf:
                            src[f], conf[f] = "user", 1.0
                    continue
                if k == "item_id":
                    if v:
                        if not self.db.one("SELECT 1 FROM items WHERE id=? AND org_id=?"
                                           " AND status='active'", (v, ctx.org_id)):
                            raise NotFound(msg("purchase.item_missing"))
                        upd.update(item_id=v, match_status="confirmed", match_method=(
                            line["match_method"] if v == line["item_id"] and line["match_method"]
                            else "manual"))
                    else:
                        upd.update(item_id=None, match_status="unmatched", match_method=None)
                elif k in validation.NUMERIC_FIELDS:
                    if v is not None:
                        _, minimum, maximum = validation.NUMERIC_FIELDS[k]
                        if k == "public_price" and isinstance(v, (int, float)) and not isinstance(v, bool) \
                                and v < 0:
                            # before the generic range wording: a negative price says what is wrong (review S1)
                            raise ValidationFailed(catalog.NEGATIVE_PRICE_REFUSED, code="public_price_negative", details={"field": k})
                        try:
                            v = whole_number(v)      # 2.5 boxes or 12.5 piasters is refused, never cut
                        except (TypeError, ValueError):
                            raise ValidationFailed(validation.numeric_message(k), details={"field": k})
                        if k == "public_price" and v == 0:
                            # typed or pasted 0 on the line's public price: say why, in the same words as at approval
                            # (every other bad value keeps the range wording)
                            raise ValidationFailed(validation.MESSAGES["zero_public_price"], code="zero_public_price", details={"field": k})
                        if k == "public_price":
                            catalog.check_public_price(v)      # the same ceiling the item card holds
                        if not minimum <= v <= maximum:
                            raise ValidationFailed(validation.numeric_message(k), details={"field": k})
                    if k in ("bonus_qty", "distributor_margin") and v is None:
                        v = 0
                    upd[k] = v
                elif k == "tax_included":
                    if v is not None and (type(v) is not int or v not in (0, 1)):
                        raise ValidationFailed(msg("purchase.tax_included_invalid"), code="tax_included_invalid")
                    upd[k] = v
                elif k == "expiry_date":
                    if v:
                        iso, prec = parse_expiry(v, compact=True)
                        if not iso:
                            raise ValidationFailed(msg("purchase.expiry_unreadable"), details={"field": k})
                        upd.update(expiry_date=iso, expiry_precision=prec)
                    else:
                        upd.update(expiry_date=None, expiry_precision=None)
                elif k == "batch_no":
                    upd[k] = (str(v).strip().upper() or None) if v else None
                elif k == "raw_name":
                    if not str(v or "").strip():
                        raise ValidationFailed(msg("purchase.item_name_required"))
                    upd[k] = str(v).strip()
                if k != "item_id":
                    src[k], conf[k] = "user", 1.0
                    if k == "expiry_date":
                        src["expiry_date"] = "user"
            # The tax of one pack («ضريبة العلبة», three decimals) and the tax of the whole line are one figure in
            # two units: 31.345 a box on two boxes is 62.69 on the line. Whichever box the person typed in, the other
            # is derived here and nowhere else, so the two never differ by more than a piaster. `tax_amount` stays
            # the line's tax in piasters: every total, ledger entry and unit cost keeps reading it (design §٥).
            qty_now, by_rate = upd.get("qty", line.get("qty")), False
            if {"tax_amount", "unit_tax_milli"} & set(changes):
                src.pop(TAX_GIVEN, None)
            vat_on = entry_settings.vat_button_on(self.db, ctx.org_id)
            if "unit_tax_milli" in changes:
                if not vat_on:
                    # closed = exactly the screen that exists today: no per-box column, and nothing to accept
                    raise ValidationFailed(msg("purchase.vat_button_off"), code="vat_button_off")
                milli = upd.get("unit_tax_milli")
                if milli is not None and qty_now:
                    upd["tax_amount"] = validation.line_tax_piasters(milli, qty_now)
                    src["tax_amount"], conf["tax_amount"] = "user", 1.0
                elif milli is None and "tax_amount" in changes:
                    upd["unit_tax_milli"] = validation.unit_tax_milli_from_line(upd.get("tax_amount"), qty_now)
                    src["unit_tax_milli"] = "inferred"
                elif milli is None:
                    # emptied: the line's tax goes with it, or the invoice keeps paying a tax the screen shows as empty
                    upd["tax_amount"] = None
                    src["tax_amount"], conf["tax_amount"] = "user", 1.0
            elif not vat_on:
                # closed also means the money: the line's tax stays the figure that was typed whatever happens to the
                # quantity, as before the button existed. A per-box figure left from a day the button was open would
                # disagree with it, so it goes (manager's review, 22/12/2026: 62.69 became 94.04 on a closed button)
                if line.get("unit_tax_milli") is not None and ("tax_amount" in changes or "qty" in changes):
                    upd["unit_tax_milli"] = None
            elif "tax_amount" in changes:
                upd["unit_tax_milli"] = validation.unit_tax_milli_from_line(upd.get("tax_amount"), qty_now)
                src["unit_tax_milli"], conf["unit_tax_milli"] = "inferred", 1.0
            elif "qty" in changes and line.get("unit_tax_milli") is not None:
                upd.update(self._tax_at(line, src, qty_now))
                by_rate = bool(qty_now) and src.get("unit_tax_milli") == "rate"
                if qty_now:
                    # the program's own arithmetic: nobody said anything about the figure the reading was not sure of, and
                    # after «تراجع» that figure must ask for him again (independent review of 919)
                    src["tax_amount"] = "user"
            # a user edit of a price/qty invalidates previously *inferred* values
            new_total = "line_total" in changes
            for dep in ("unit_net_price", "discount_bp", "line_total"):
                if dep not in changes and src.get(dep) in ("inferred", "allocated") and \
                        any(k in changes for k in ("public_price", "discount_bp", "unit_net_price",
                                                   "qty", "tax_amount", "unit_tax_milli", "tax_included",
                                                   "distributor_margin")):
                    upd[dep] = None
                    new_total = new_total or dep == "line_total"
                    src.pop(dep, None)
                    if conf.get(dep, 1.0) >= validation.LOW_CONFIDENCE:      # worked out again, and still not what the paper was read to say
                        conf.pop(dep, None)
            if by_rate:
                # the net of this quantity first (a net worked out from the public price has just been cleared above)
                now = validation.derive_line({**line, **upd, "field_sources": {**src}, "field_confidence": {**conf}})
                again = self._vat_plan(ctx, [now])[0]
                upd["tax_amount"], upd["unit_tax_milli"] = (again[0]["after"], again[0]["per_pack_milli"]) if again else (
                    validation.line_tax_piasters(line["unit_tax_milli"], qty_now), line["unit_tax_milli"])
            merged = {**line, **upd, "field_sources": src, "field_confidence": conf}
            validation.derive_line(merged)
            from ..sales.service import local_today
            # the tax of one pack is the line's tax in another unit: what refuses the one refuses the other
            typed = {*changes, *(("tax_amount",) if "unit_tax_milli" in changes else ())}
            for code, field, related in validation.impossible_line(merged, local_today(),
                                                                    tax_only=inv["extra_tax"] > 0, draft=True):
                if related.intersection(typed):
                    raise ValidationFailed(validation.MESSAGES[code], code=code, details={"field": field})      # the box it speaks of
            amount = validation.effective_amount(merged, draft=True)
            if amount is not None and abs(amount) > MAX_SAFE:
                raise ValidationFailed(msg("purchase.line_total_over_ceiling"))
            # which of the two boxes is too large: the one he changed, or the larger of a new line's
            many = "bonus_qty" if (merged["bonus_qty"] or 0) > (merged["qty"] or 0) or "bonus_qty" in changes and "qty" not in changes else "qty"
            if merged["item_id"] and merged["qty"]:
                item = catalog.item_row(self.db, ctx, merged["item_id"])
                if (merged["qty"] + merged["bonus_qty"]) * item["pack_size"] > MAX_SAFE:
                    raise ValidationFailed(msg("purchase.qty_with_bonus_over_ceiling"), details={"field": many})
            if {"qty", "bonus_qty", "item_id"} & set(changes) and (merged["qty"] or 0) + (merged["bonus_qty"] or 0) > 0:
                # the ceiling is the item's total on this invoice, not one line's: 3 x 90,000 is 270,000 boxes,
                # and 2 boxes with a 500,000 bonus is 500,002. A line with no matched item is its own line only:
                # three different unmatched names are not one item (review M2).
                others = self.db.one(
                    "SELECT coalesce(sum(qty + coalesce(bonus_qty,0)),0) s FROM purchase_invoice_lines"
                    " WHERE invoice_id=? AND org_id=? AND id<>? AND item_id=?",
                    (inv_id, ctx.org_id, line_id, merged["item_id"]))["s"] if merged["item_id"] else 0
                total_boxes = others + (merged["qty"] or 0) + (merged["bonus_qty"] or 0)
                if total_boxes > validation.QTY_HARD_MAX:
                    raise ValidationFailed(validation.qty_ceiling_message(total_boxes), code="qty_over_ceiling", details={"field": many})
            for k in ("unit_net_price", "discount_bp", "line_total"):
                upd[k] = merged[k]
            upd["field_sources"] = json.dumps(merged["field_sources"])
            upd["field_confidence"] = json.dumps(merged["field_confidence"])
            sets = ", ".join(f"{k}=?" for k in upd)
            self.db.execute(f"UPDATE purchase_invoice_lines SET {sets} WHERE id=?",
                            (*upd.values(), line_id))
            if inv.get("vat_undo") and (new_total or "qty" in changes):
                self._vat_record_edit(ctx, inv_id, line_id, changes, merged["qty"], vat_on, new_total)
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.line_edit", "purchase_invoice", inv_id,
                         before={"line_id": line_id, **before},
                         after={"line_id": line_id, **{k: changes[k] for k in changes}})
        return self.get(ctx, inv_id)

    @staticmethod
    def _tax_at(line: dict, src: dict, qty: int | None) -> dict:
        """What a changed quantity makes of the line's tax: worked out from the figure that was GIVEN, the box's tax the
        person typed, or the line's tax he typed and the quantity it was typed for (kept in `src`). From a figure already
        rounded, a quantity changed and changed back does not get its money back (Codex on #903: 100 boxes at 172.76,
        then 101, then 100 again, owed 172.80). The button's own tax is worked out by the item's rate, not here."""
        given = src.get("unit_tax_milli")
        if given not in ("rate", "user") and line.get("qty") and line.get("tax_amount") is not None:
            src.setdefault(TAX_GIVEN, f"{line['tax_amount']}/{line['qty']}")              # an emptied box keeps it too
        if not qty or given == "rate" and TAX_GIVEN not in src:
            return {}
        if given != "user" and TAX_GIVEN in src:
            tax, of = (int(x) for x in src[TAX_GIVEN].split("/"))
            return {"tax_amount": validation.half_up_div(tax * qty, of)}
        return {"tax_amount": validation.line_tax_piasters(line["unit_tax_milli"], qty)}

    # ------------------------------------------------------------ the «ضريبة الأصناف» button (design ب.3)
    def _vat_plan(self, ctx: Context, lines: list[dict]) -> tuple[list[dict], list[dict]]:
        """Each line's tax at ITS item's rate over the whole line's net, and the lines it leaves alone.

        Recomputed from the net every time, never added to what is there: pressing the button twice writes the same
        figures, so a line cannot be taxed twice. An item with no rate (the drug exemption is a rate of 0) is
        skipped, not guessed: the program has no general 14% (design §٨).
        """
        rates = {}
        for iid in {l["item_id"] for l in lines if l.get("item_id")}:
            it = self.db.one("SELECT id, vat_bp FROM items WHERE id=? AND org_id=?", (iid, ctx.org_id))
            if it:
                rates[iid] = int(dict(it).get("vat_bp") or 0)
        plan, skipped = [], []
        for l in lines:
            rate = rates.get(l.get("item_id") or "", 0)
            before = l.get("tax_amount") or 0
            if not l.get("item_id"):
                skipped.append({"line_id": l["id"], "line_no": l["line_no"], "why": "unmatched"})
            elif rate <= 0:
                skipped.append({"line_id": l["id"], "line_no": l["line_no"], "why": "no_rate"})
            elif not l.get("qty") or l.get("unit_net_price") is None:
                skipped.append({"line_id": l["id"], "line_no": l["line_no"], "why": "no_net"})
            else:
                # a line whose price already includes the tax keeps the supplier's own total and gets the tax
                # that is inside it, not the rate over the net: manager and models, 22/12/2026 (448.02 at 14% holds 55.02,
                # where 14% of the 447.78 net says 62.69)
                included = l.get("tax_included") == 1
                base = ((l.get("line_total") if l.get("line_total") is not None else l["unit_net_price"] * l["qty"])
                        if included else l["unit_net_price"] * l["qty"])
                after = (validation.tax_inside(base, rate) if included
                         else validation.line_tax_expected(l["unit_net_price"], l["qty"], rate))
                if after is None:
                    skipped.append({"line_id": l["id"], "line_no": l["line_no"], "why": "no_net"})
                    continue
                if included and abs(before - after) <= validation.line_tax_tolerance(l["qty"], after)[0] \
                        and validation.line_total_mismatch({**l, "tax_amount": after}, vat_button=True) \
                        and not validation.line_total_mismatch(l, vat_button=True):
                    after = before          # the paper rounded its tax a piaster the other way, and its line adds up as it is
                plan.append({"line_id": l["id"], "line_no": l["line_no"], "vat_bp": rate,
                             "net_total": l["unit_net_price"] * l["qty"], "before": before, "after": after,
                             "inclusive": included,
                             "per_pack_milli": validation.unit_tax_milli_from_line(after, l["qty"])})
        return plan, skipped

    def vat_preview(self, ctx: Context, inv_id: str) -> dict:
        """What the button would write, before it writes anything: the numbers on the screen before «موافق»."""
        ctx.require("purchases.read")
        inv, lines = self._load(ctx, inv_id)
        plan, skipped = self._vat_plan(ctx, lines)
        total_before, total_after = sum(p["before"] for p in plan), sum(p["after"] for p in plan)
        written = {e.get("line_id") for e in (json.loads(inv.get("vat_undo") or "null") or {}).get("lines") or []}
        due = sum(p["after"] for p in plan if p["line_id"] in written or not p["before"])      # not where he typed a tax
        out = {"enabled": entry_settings.vat_button_on(self.db, ctx.org_id),
               "lines": plan, "skipped": skipped,
               "total_before": total_before, "total_after": total_after, "delta": total_after - total_before,
                # the net changed after the last press: the tax on the lines no longer matches the net it was
                # written on, and the screen says so instead of leaving a stale figure (design §٦)
               "stale": bool(inv.get("vat_applied_at")) and inv.get("vat_total") != due}
        if inv["status"] != "draft" and not ctx.can("costs.read"):
            # the same boundary get() already applies (M-039): an approved invoice is a record, and a preview of it
            # is a purchase price. The button writes drafts only, so a reader without costs.read has nothing to see
            # here — and a preview that answered him with the figures the detail screen hides was the leak.
            for p in plan:
                for key in ("net_total", "before", "after", "per_pack_milli"):
                    p.pop(key, None)
            for key in ("total_before", "total_after", "delta"):
                out.pop(key, None)
        return out

    def apply_vat(self, ctx: Context, inv_id: str, version: int | None, *, line_id: str | None = None) -> dict:
        """Write the tax of the lines from their items' rates. Drafts only, and only when the switch is open."""
        ctx.require("purchases.edit")
        if not entry_settings.vat_button_on(self.db, ctx.org_id):
            raise ValidationFailed(msg("purchase.vat_button_off"), code="vat_button_off")
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            _, lines = self._load(ctx, inv_id)
            plan, _ = self._vat_plan(ctx, lines)
            if line_id:
                plan = [p for p in plan if p["line_id"] == line_id]
            if not plan:
                raise ValidationFailed(msg("purchase.vat_no_rate"),
                                       code="vat_no_rate")
            # a second press writes the same figures, so it must not rewrite the record undo depends on: the first
            # press kept what the lines held BEFORE any VAT, and a second record would keep the pressed figures,
            # leaving undo that says it restored while the tax is still there (review of #775b, 22/12/2026)
            already = {p["line_id"]: p for p in plan}
            held = {r["id"]: dict(r) for r in self.db.all(
                "SELECT id, tax_amount, unit_tax_milli FROM purchase_invoice_lines"
                " WHERE invoice_id=? AND org_id=?", (inv_id, ctx.org_id))}
            if inv.get("vat_undo") and all(
                    (held.get(i) or {}).get("tax_amount") == p["after"]
                    and (held.get(i) or {}).get("unit_tax_milli") == p["per_pack_milli"]
                    for i, p in already.items()):
                # already applied: nothing to write, nothing to record — but the total must still match the
                # lines it covers (a line deleted or merged since the last press leaves it high)
                rec = json.loads(inv.get("vat_undo") or "null")
                if rec:
                    self._vat_record_total(ctx, inv_id, rec)
                return self.get(ctx, inv_id)
            # the record is MERGED, not rewritten: a press that covers only part of the invoice must not destroy
            # what an earlier press recorded for the lines it does not touch (review of #775b, 22/12/2026). A line
            # already in the record keeps its pre-VAT entry: that is the state undo has to go back to.
            prior = json.loads(inv.get("vat_undo") or "null") or {}
            older = {e["line_id"]: dict(e) for e in (prior.get("lines") or [])
                     if isinstance(e, dict) and e.get("line_id")}
            undo = []
            written = 0
            for p in plan:
                row = dict(self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND org_id=?",
                                       (p["line_id"], ctx.org_id)))
                entry = older.pop(p["line_id"], None)
                if entry and p["before"] == p["after"]:
                    # this line already carries exactly what the press would write: the older entry is the truth,
                    # and the press changes nothing on it
                    undo.append(entry)
                    continue
                sources = json.loads(row["field_sources"] or "{}")
                # a line already in the record keeps its entry, whatever became of it since; one whose tax a person typed
                # left the record when he did, so what he typed is what this press writes over and what undo gives back
                undo.append(entry or self._vat_entry(row))
                sources["tax_amount"] = "user"
                sources["unit_tax_milli"] = "rate"
                sources.pop(TAX_GIVEN, None)
                # the line's stored total follows the tax the button wrote: it is the column a supplier return and
                # the content hash read, and leaving it at the pre-press figure made the invoice total right and
                # the line's own record wrong (review of #775, 22/12/2026). An inclusive line does not change: its
                # total already carries the tax (manager and models, 22/12/2026).
                line_total = row["line_total"] if p.get("inclusive") else self._pressed_total(row, p)
                self.db.execute("UPDATE purchase_invoice_lines SET tax_amount=?, unit_tax_milli=?, line_total=?,"
                                " field_sources=? WHERE id=? AND org_id=?",
                                (p["after"], p["per_pack_milli"], line_total, json.dumps(sources),
                                 p["line_id"], ctx.org_id))
                written += p["after"]
            # the record's total is the tax it now covers, read after the merge and after the lines are written:
            # a partial press leaves the other lines' figures in it
            undo.extend(older.values())          # lines this press does not cover keep their entry untouched
            self.db.execute("UPDATE purchase_invoices SET vat_applied_at=datetime('now') WHERE id=? AND org_id=?",
                            (inv_id, ctx.org_id))
            # the record's total is the tax of the lines it covers as they are now, and an entry whose line has
            # left the invoice leaves with it: a press after a delete repairs the state instead of carrying it
            self._vat_record_total(ctx, inv_id, {"lines": undo, "by": ctx.user_id})
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.vat_applied", "purchase_invoice", inv_id,
                         before={"tax": [{"line_id": u["line_id"], "tax_amount": u["tax_amount"]} for u in undo]},
                         after={"tax": [{"line_id": p["line_id"], "tax_amount": p["after"]} for p in plan],
                                "total": written})
        return self.get(ctx, inv_id)

    def _pressed_total(self, row: dict, p: dict) -> int | None:
        """The line's total once the button has written its tax: moved by the tax, with two totals left as typed (both
        from the independent review of #903). The paper's own, refused only because the tax inside it was not written
        yet (510.47 = 447.78 + 62.69). And one that, once moved, would be read as printed before tax (7 boxes typed for
        a paper of 6 at 14%: 600 + 98 beside 700): its refusal would go with no reason written, and the tax be paid twice."""
        typed, moved = row["line_total"], self._total_with_tax(row, p["after"])
        if typed is None or not validation.line_total_mismatch(row):
            return moved
        now = {**row, "tax_amount": p["after"]}
        holds_it = 2 * (typed - p["net_total"]) > p["after"] and not validation.line_total_mismatch(now)
        misread = validation.line_amount({**now, "line_total": moved}, draft=True) != moved
        return typed if holds_it or misread else moved

    @staticmethod
    def _total_with_tax(row: dict, tax: int | None) -> int | None:
        """The line's total when its tax becomes `tax`: what the line pays now, less the tax it carries, plus this one.

        Moved, not worked out again from quantity x net. A printed total that disagrees with them (20 boxes typed for 2)
        must still disagree after the button, or the refusal goes away with no reason written and the supplier is owed
        ten times the paper (independent review of #903). A line with no total of its own gets the usual derivation."""
        if row.get("line_total") is None:
            return validation.derive_line({**row, "tax_amount": tax}).get("line_total")
        moved = validation.line_amount(row, draft=True) - (row.get("tax_amount") or 0) + (tax or 0)
        return moved if moved >= 0 else row["line_total"]      # a typed total below its own tax: left as typed, still refused

    def _vat_record_drop(self, ctx: Context, inv_id: str, gone: str) -> None:
        """A line that no longer exists leaves the VAT record, and vat_total is the tax of the lines that remain:
        an invoice must not carry a total for a line that is gone (review of #775b, 22/12/2026)."""
        rec = self._vat_record(ctx, inv_id)
        if rec is None:
            return
        rec["lines"] = [e for e in rec["lines"] if e.get("line_id") != gone]
        self._vat_record_total(ctx, inv_id, rec)

    # The undo record holds, for each line that carries the button's tax, the line as it would be today if the button
    # had never been pressed: its tax, where that came from, and its total. An edit, a split or a merge after the press
    # is done to both, by the same functions, and undo writes the record back. A total typed or worked out again after
    # the press belongs to the line as it is: the record lets go of its own, and undo takes the tax off the new one. A
    # tax typed after the press takes the line out of the record: the button's tax is not on it any more.
    def _vat_record_typed(self, ctx: Context, inv_id: str, line: dict) -> dict:
        """The line a tax is about to be typed on, without what the button did to it. A total he typed after the press
        stays as he typed it."""
        rec = self._vat_record(ctx, inv_id)
        e = next((e for e in rec["lines"] if e.get("line_id") == line["id"]), None) if rec else None
        if e is None:
            return line
        self._vat_record_drop(ctx, inv_id, line["id"])
        return {**self._vat_undone(line, e), "line_total": e.get("line_total", line["line_total"])}

    def _vat_record_edit(self, ctx: Context, inv_id: str, line_id: str, changes: dict, qty: int | None, vat_on: bool,
                         new_total: bool) -> None:
        rec = self._vat_record(ctx, inv_id)
        e = next((e for e in rec["lines"] if e.get("line_id") == line_id), None) if rec else None
        if e is None:
            return
        if new_total:
            e.pop("line_total", None)
        if "qty" in changes:
            if e.get("unit_tax_milli") is not None:
                src = json.loads(e.get("field_sources") or "{}")
                e.update(self._tax_at(e, src, qty) if vat_on else {"unit_tax_milli": None})     # closed: as it was typed
                if vat_on and qty:
                    src["tax_amount"] = "user"
                e["field_sources"] = json.dumps(src)
            e["qty"] = qty
        self._vat_record_total(ctx, inv_id, rec)

    def _vat_record_split(self, ctx: Context, inv_id: str, whole: dict, new_line: dict) -> None:
        """Called with the row as it was before the split (Codex, #903: undo left the new part's written tax)."""
        rec = self._vat_record(ctx, inv_id)
        at = next((n for n, e in enumerate(rec["lines"]) if e.get("line_id") == whole["id"]), None) if rec else None
        if at is None:
            return
        new, rest = self._split_figures(self._vat_undone(whole, rec["lines"][at]), new_line["qty"])
        rec["lines"][at] = self._vat_entry(rest)
        rec["lines"].append(self._vat_entry({**new, "id": new_line["id"]}))
        self._vat_record_total(ctx, inv_id, rec)

    def _vat_record_merge(self, ctx: Context, inv_id: str, kept: dict, gone: dict) -> None:
        """Called with both rows as they were before the merge. A line the press did not cover counts as it is."""
        rec = self._vat_record(ctx, inv_id)
        entries = {e.get("line_id"): e for e in rec["lines"]} if rec else {}
        if kept["id"] not in entries and gone["id"] not in entries:
            return
        a, b = (self._vat_undone(ln, entries[ln["id"]]) if ln["id"] in entries else ln for ln in (kept, gone))
        one = self._merged_figures(a, b)
        one["unit_tax_milli"] = self._merged_box_tax((a, b), one["tax_amount"], one["qty"])
        sources, other = (json.loads(p["field_sources"] or "{}") for p in (a, b))
        self._merged_tax_mark(sources, other, a["unit_tax_milli"], b["unit_tax_milli"], one["unit_tax_milli"])
        rec["lines"] = [e for e in rec["lines"] if e.get("line_id") not in (kept["id"], gone["id"])] \
            + [self._vat_entry({**one, "field_sources": json.dumps(sources)})]
        self._vat_record_total(ctx, inv_id, rec)

    @staticmethod
    def _vat_entry(line: dict) -> dict:
        return {"line_id": line["id"], **{k: line[k] for k in ("qty", "tax_amount", "unit_tax_milli", "line_total", "field_sources")}}

    def _vat_undone(self, row: dict, e: dict) -> dict:
        """The line as undo leaves it. Only the tax's own sources go back: a net corrected by hand after the press stays
        the person's own (Codex, #903: it came back as a worked-out value and the invoice could not be approved)."""
        sources, was = json.loads(row["field_sources"] or "{}"), json.loads(e.get("field_sources") or "{}")
        for k in ("tax_amount", "unit_tax_milli", TAX_GIVEN):
            sources.pop(k, None)
            if k in was:
                sources[k] = was[k]
        if "line_total" in e:
            total = e["line_total"]
        else:         # an inclusive line keeps the total he typed (manager and models, 22/12/2026); another loses the tax in it
            total = row["line_total"] if row.get("tax_included") == 1 else self._total_with_tax(row, e["tax_amount"])
        return {**row, "tax_amount": e["tax_amount"], "unit_tax_milli": e.get("unit_tax_milli"), "line_total": total,
                "field_sources": json.dumps(sources)}

    @staticmethod
    def _split_figures(a: dict, qty: int) -> tuple[dict, dict]:
        """(the part that leaves, what stays): whole piasters, the new part's share half up and the rest to the original,
        so the two always add up to what the line had and what it PAYS, tax included (independent review: a None share
        dropped the tax from the invoice; Codex P1 on #406: raw total and tax split apart re-read the tax). The
        distributor's margin is per pack and follows each part's quantity (B3)."""
        half_up = lambda v: None if v is None else (2 * v * qty + a["qty"]) // (2 * a["qty"])   # noqa: E731
        pay = validation.line_amount(a, draft=True)
        tax, total = half_up(a["tax_amount"]), None if a["line_total"] is None else half_up(pay)
        new = {**a, "qty": qty, "tax_amount": tax, "line_total": total}
        rest = {**a, "qty": a["qty"] - qty, "tax_amount": None if a["tax_amount"] is None else a["tax_amount"] - tax,
                "line_total": None if a["line_total"] is None else pay - total}
        if a["line_total"] is not None:
            # each part stores the total that makes it pay exactly its share: as printed with tax, or, when the
            # validator would read that one as "before tax", the same share minus its tax
            for part in (new, rest):
                share = part["line_total"]
                part["line_total"] = next((c for c in (share, share - (part["tax_amount"] or 0))
                                           if validation.line_amount({**part, "line_total": c}, draft=True) == share), share)
        return new, rest

    @staticmethod
    def _merged_figures(a: dict, b: dict) -> dict:
        """The quantity, tax and total of the two together. In payable amounts (validation.effective_amount): a total
        printed without tax on one line and with tax on the other must not change what the invoice pays (Codex P1 on
        #406); without the distributor's margin, which is per pack and follows the quantity (B3)."""
        pay_a, pay_b = validation.line_amount(a, draft=True), validation.line_amount(b, draft=True)
        return {**a, "qty": a["qty"] + b["qty"],
                "tax_amount": None if a["tax_amount"] is None and b["tax_amount"] is None else (a["tax_amount"] or 0) + (b["tax_amount"] or 0),
                "line_total": None if a["line_total"] is None and b["line_total"] is None or None in (pay_a, pay_b) else pay_a + pay_b}

    @staticmethod
    def _merged_tax_mark(sources: dict, other: dict, box: int | None, other_box: int | None, merged: int | None) -> None:
        """Where the tax of a line made of two comes from: the figure both were given, else the sum of their taxes."""
        sources.pop(TAX_GIVEN, None)
        mark = sources.get("unit_tax_milli")
        if merged is not None and (mark != other.get("unit_tax_milli") or (mark == "user" and box != other_box)):
            sources["unit_tax_milli"] = "inferred"

    @staticmethod
    def _merged_box_tax(parts, tax: int | None, qty: int) -> int | None:
        """The box's tax on a line made of two: the one they share, or the merged tax over the merged boxes. The kept
        line's own figure would be multiplied by the new quantity at the next edit (Codex, #903: 94.05 for 47.03)."""
        a, b = (p["unit_tax_milli"] if "unit_tax_milli" in p.keys() else None for p in parts)
        return a if a == b else validation.unit_tax_milli_from_line(tax, qty)

    def _vat_record(self, ctx: Context, inv_id: str) -> dict | None:
        """What the button wrote on this invoice and what undo puts back; None when nothing is applied."""
        inv = self.db.one("SELECT vat_undo, vat_applied_at FROM purchase_invoices WHERE id=? AND org_id=?",
                          (inv_id, ctx.org_id))
        rec = json.loads(inv["vat_undo"] or "null") if inv else None
        return rec if inv and inv["vat_applied_at"] and rec and rec.get("lines") else None

    def _vat_record_total(self, ctx: Context, inv_id: str, rec: dict) -> None:
        """Writes the record and the total its lines carry now, dropping entries whose line has gone."""
        covered, amounts = [], []
        for e in rec["lines"]:
            row = self.db.one("SELECT tax_amount FROM purchase_invoice_lines WHERE id=? AND org_id=?",
                              (e["line_id"], ctx.org_id))
            if row is None:
                continue
            covered.append(e)
            amounts.append(row["tax_amount"] or 0)
        rec["lines"] = covered
        if not covered:      # nothing left that the button wrote: the invoice has no VAT applied
            self.db.execute("UPDATE purchase_invoices SET vat_undo=NULL, vat_applied_at=NULL, vat_total=NULL"
                            " WHERE id=? AND org_id=?", (inv_id, ctx.org_id))
            return
        total = sum(amounts)
        rec["total"] = total
        self.db.execute("UPDATE purchase_invoices SET vat_undo=?, vat_total=? WHERE id=? AND org_id=?",
                        (json.dumps(rec, ensure_ascii=False), total, inv_id, ctx.org_id))

    def undo_vat(self, ctx: Context, inv_id: str, version: int | None) -> dict:
        """«تراجع»: put every tax the button wrote back as it was, sources included."""
        ctx.require("purchases.edit")
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            undo = json.loads(inv.get("vat_undo") or "null")
            if not undo or not undo.get("lines"):
                raise Conflict(msg("purchase.nothing_to_undo"), code="nothing_to_undo")
            for u in undo["lines"]:
                got = self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND org_id=?",
                                  (u["line_id"], ctx.org_id))
                if got is None:      # the line was deleted or merged away after the press: nothing to put back
                    continue
                back = self._vat_undone(dict(got), u)
                self.db.execute("UPDATE purchase_invoice_lines SET tax_amount=?, unit_tax_milli=?, line_total=?, field_sources=?"
                                " WHERE id=? AND org_id=?",
                                (*(back[k] for k in ("tax_amount", "unit_tax_milli", "line_total", "field_sources")),
                                 u["line_id"], ctx.org_id))
            self.db.execute("UPDATE purchase_invoices SET vat_undo=NULL, vat_applied_at=NULL, vat_total=NULL"
                            " WHERE id=? AND org_id=?", (inv_id, ctx.org_id))
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.vat_undone", "purchase_invoice", inv_id,
                         before={"total": undo.get("total")}, after=None)
        return self.get(ctx, inv_id)

    def add_line(self, ctx: Context, inv_id: str, data: dict, version: int | None, *, picked: bool = False) -> dict:
        ctx.require("purchases.edit")
        # one transaction for the line and its values: a refused value (2.5 packs) used to leave the blank
        # line and a new version behind an answer that said "refused" (#324 S34)
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            n = self.db.one("SELECT coalesce(max(line_no),0)+1 n FROM purchase_invoice_lines"
                            " WHERE invoice_id=?", (inv_id,))["n"]
            name = str(data.get("raw_name") or "").strip()
            if not name and not data.get("item_id"):
                raise ValidationFailed(msg("purchase.item_name_required"))
            if not name:
                it = catalog.item_row(self.db, ctx, data["item_id"])
                if not it:
                    raise NotFound(msg("purchase.item_missing"))
                name = it["name_en"] or it["name_ar"]
            row = {"id": new_id(), "invoice_id": inv_id, "org_id": ctx.org_id, "line_no": n,
                   "raw_name": name, "raw_code": None, "raw_barcode": data.get("raw_barcode"),
                   "qty": None, "bonus_qty": 0, "public_price": None, "discount_bp": None,
                   "unit_net_price": None, "tax_amount": None, "line_total": None, "distributor_margin": 0,
                   "batch_no": None, "expiry_date": None, "expiry_precision": None,
                   "field_sources": {"raw_name": "user"}, "field_confidence": {"raw_name": 1.0}}
            if picked and data.get("item_id") and not data.get("raw_name"):
                # The picker already chose the item. Other callers still go through supplier alias matching.
                row.update(item_id=None, match_method=None, match_score=None, match_status="unmatched")
            else:
                self._apply_match(ctx, row, inv["supplier_id"])
            self._insert_line(row)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.line_add", "purchase_invoice", inv_id,
                         after={"line_id": row["id"], "raw_name": name})
            rest = {k: v for k, v in data.items() if k in EDITABLE_LINE_FIELDS and k != "raw_name"}
            cur = self.db.one("SELECT version FROM purchase_invoices WHERE id=?", (inv_id,))["version"]
            if rest:
                return self.update_line(ctx, inv_id, row["id"], rest, cur)
        return self.get(ctx, inv_id)

    def delete_line(self, ctx: Context, inv_id: str, line_id: str, version: int | None) -> dict:
        ctx.require("purchases.edit")
        with self.db.transaction():
            self._draft_for_update(ctx, inv_id, version)
            line = self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND invoice_id=?"
                               " AND org_id=?", (line_id, inv_id, ctx.org_id))
            if not line:
                raise NotFound(msg("purchase.line_missing"))
            self.db.execute("DELETE FROM purchase_invoice_lines WHERE id=?", (line_id,))
            self._vat_record_drop(ctx, inv_id, line_id)     # a gone line leaves the VAT record and its total
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.line_delete", "purchase_invoice", inv_id,
                         before=dict(line))
        return self.get(ctx, inv_id)

    def merge_lines(self, ctx: Context, inv_id: str, line_id: str, other_id: str, version: int | None) -> dict:
        """U2-3: two lines of the same item, batch, expiry and prices become one (quantities, bonus, totals and
        tax added). Anything that differs is refused: those are two real lots, not a duplicate."""
        ctx.require("purchases.edit")
        with self.db.transaction():
            self._draft_for_update(ctx, inv_id, version)
            a, b = (self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND invoice_id=? AND org_id=?",
                                (x, inv_id, ctx.org_id)) for x in (line_id, other_id))
            if not a or not b or line_id == other_id:
                raise NotFound(msg("purchase.line_missing"))
            keys = ("item_id", "public_price", "discount_bp", "unit_net_price", "expiry_date", "expiry_precision",
                    "distributor_margin")
            # a value still waiting for a person (low-confidence reading, unconfirmed match) is never merged away
            # (Codex P1 on #406): it is confirmed first
            if a["qty"] is None or b["qty"] is None:
                raise ValidationFailed(msg("purchase.merge_qty_first"), code="not_mergeable")
            for ln in (a, b):
                if ln["tax_included"] is not None and validation.line_total_mismatch(
                        dict(ln), vat_button=entry_settings.vat_button_on(self.db, ctx.org_id)):
                    raise ValidationFailed(msg("purchase.merge_fix_tax"), code="line_total_mismatch")
                src, conf = json.loads(ln["field_sources"] or "{}"), json.loads(ln["field_confidence"] or "{}")
                if ln["match_status"] == "suggested" or any(c < validation.LOW_CONFIDENCE and src.get(f) != "user"
                                                            for f, c in conf.items()):
                    raise ValidationFailed(msg("purchase.merge_needs_review"),
                                           code="not_mergeable")
            if not a["item_id"] or a["tax_included"] != b["tax_included"] or any(a[k] != b[k] for k in keys) or \
                    (a["batch_no"] or "").strip().upper() != (b["batch_no"] or "").strip().upper():
                raise ValidationFailed(msg("purchase.merge_not_identical"),
                                       code="not_mergeable")
            pay_a, pay_b = validation.line_amount(dict(a), draft=True), validation.line_amount(dict(b), draft=True)
            merged = self._merged_figures(dict(a), dict(b))
            tax = merged["tax_amount"]
            if (pay_a is None) != (pay_b is None) or (merged["line_total"] is None and (a["line_total"], b["line_total"]) != (None, None)) \
                    or (pay_a is not None and validation.line_amount(merged, draft=True) != pay_a + pay_b):
                raise ValidationFailed(msg("purchase.merge_changes_total"), code="not_mergeable")
            sources, other = json.loads(a["field_sources"]), json.loads(b["field_sources"] or "{}")
            if a["tax_included"] is not None and merged["line_total"] is not None:
                sources["line_total"] = "allocated"
            box_tax = self._merged_box_tax((a, b), tax, merged["qty"])
            self._merged_tax_mark(sources, other, a["unit_tax_milli"], b["unit_tax_milli"], box_tax)
            self.db.execute("UPDATE purchase_invoice_lines SET qty=?, bonus_qty=?, line_total=?, tax_amount=?, unit_tax_milli=?,"
                            " field_sources=? WHERE id=? AND org_id=?",
                            (merged["qty"], (a["bonus_qty"] or 0) + (b["bonus_qty"] or 0), merged["line_total"], tax,
                             box_tax, json.dumps(sources), line_id, ctx.org_id))
            self.db.execute("DELETE FROM purchase_invoice_lines WHERE id=? AND org_id=?", (other_id, ctx.org_id))
            self._vat_record_merge(ctx, inv_id, dict(a), dict(b))     # the merged-away line's own figures join the kept one's
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.line_merge", "purchase_invoice", inv_id,
                         before={"kept": dict(a), "merged": dict(b)})
        return self.get(ctx, inv_id)

    def split_line(self, ctx: Context, inv_id: str, line_id: str, qty: int, expiry, batch_no: str | None,
                   version: int | None) -> dict:
        """U2-9 «+ صلاحية»: part of a line's paid quantity has another expiry. It becomes its own line (its own lot)
        with the same item and prices; the original keeps the rest. The bonus stays on the original line."""
        ctx.require("purchases.edit")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ValidationFailed(msg("purchase.qty_positive"))
        iso, prec = parse_expiry(expiry, compact=True)
        if not iso:
            raise ValidationFailed(msg("purchase.split_expiry_unreadable"))
        from ..sales.service import local_today
        if date.fromisoformat(iso) < local_today():
            raise ValidationFailed(validation.MESSAGES["expired"], code="expired")
        if validation.expiry_reach(iso, local_today()) == "too_far":
            raise ValidationFailed(validation.MESSAGES["expiry_too_far"], code="expiry_too_far")
        with self.db.transaction():
            self._draft_for_update(ctx, inv_id, version)
            a = self.db.one("SELECT * FROM purchase_invoice_lines WHERE id=? AND invoice_id=? AND org_id=?",
                            (line_id, inv_id, ctx.org_id))
            if not a:
                raise NotFound(msg("purchase.line_missing"))
            if not a["qty"] or qty >= a["qty"]:
                raise ValidationFailed(msg("purchase.split_too_big", qty=a['qty'] or 0), code="split_too_big")
            if iso == a["expiry_date"]:
                raise ValidationFailed(msg("purchase.split_same_expiry"))
            if a["tax_included"] is not None and validation.line_total_mismatch(
                    dict(a), vat_button=entry_settings.vat_button_on(self.db, ctx.org_id)):
                raise ValidationFailed(msg("purchase.split_fix_tax"), code="line_total_mismatch")
            pay = validation.line_amount(dict(a), draft=True)
            new, rest = self._split_figures(dict(a), qty)
            n = self.db.one("SELECT coalesce(max(line_no),0)+1 n FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=?",
                            (inv_id, ctx.org_id))["n"]
            row = {**new, "id": new_id(), "line_no": n, "bonus_qty": 0, "expiry_date": iso, "expiry_precision": prec,
                   "batch_no": (str(batch_no).strip() or None) if batch_no else None,
                   "field_sources": json.loads(a["field_sources"] or "{}"), "field_confidence": json.loads(a["field_confidence"] or "{}")}
            row["field_sources"].update(expiry_date="user", qty="user")
            rest_sources = json.loads(a["field_sources"])
            if a["tax_included"] is not None and a["line_total"] is not None:
                row["field_sources"]["line_total"] = rest_sources["line_total"] = "allocated"
            self._insert_line(row)
            if pay is not None and validation.line_amount(row, draft=True) + validation.line_amount(rest, draft=True) != pay:
                raise ValidationFailed(msg("purchase.split_changes_total"), code="split_changes_total")
            self.db.execute("UPDATE purchase_invoice_lines SET qty=?, line_total=?, tax_amount=?, field_sources=?"
                            " WHERE id=? AND org_id=?",
                            (rest["qty"], rest["line_total"], rest["tax_amount"], json.dumps(rest_sources),
                             line_id, ctx.org_id))
            self._vat_record_split(ctx, inv_id, dict(a), row)
            self._refresh_totals(ctx, inv_id)
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.line_split", "purchase_invoice", inv_id,
                         after={"line_id": line_id, "new_line": row["id"], "qty": qty, "expiry": iso})
        return self.get(ctx, inv_id)

    def create_item_from_line(self, ctx: Context, inv_id: str, line_id: str, item: dict,
                              version: int | None, force: bool = False) -> dict:
        """New product the pharmacy never stocked: create it and link the line."""
        ctx.require("items.write")
        ctx.require("purchases.edit")
        # the item and its link are one step: checked first and saved together, or a stale page (or a person
        # who may not edit the invoice) left a new item in the catalogue linked to nothing (#324 S35)
        with self.db.transaction():
            self._draft_for_update(ctx, inv_id, version)
            inv, lines = self._load(ctx, inv_id)
            line = next((l for l in lines if l["id"] == line_id), None)
            if not line:
                raise NotFound(msg("purchase.line_missing"))
            # one box for the name on that screen, whatever its language: it is kept in the card's box of that language
            data = {**item, **({} if item.get("name_ar") else {"name_en": None, **new_card_name(str(item.get("name_en") or line["raw_name"]))})}
            if ctx.allowed("items.price"):
                data.setdefault("public_price", line["public_price"])
            barcodes = [line["raw_barcode"]] if line["raw_barcode"] else []
            item_id = catalog.create_item(self.db, ctx, data, barcodes=barcodes, force=force,
                                          source="purchase_invoice")
            return self.update_line(ctx, inv_id, line_id, {"item_id": item_id}, version)

    def acknowledge(self, ctx: Context, inv_id: str, code: str, reason: str,
                    line_id: str | None, version: int | None) -> dict:
        """Accept a known discrepancy (e.g. supplier rounding) with a written reason."""
        ctx.require("purchases.approve")
        if code not in validation.ACKNOWLEDGEABLE:
            raise ValidationFailed(msg("purchase.issue_not_overridable"))
        if len((reason or "").strip()) < 5:
            raise ValidationFailed(msg("purchase.issue_reason_required"))
        with self.db.transaction():
            inv = self._draft_for_update(ctx, inv_id, version)
            lines = [dict(r) for r in self.db.all(
                "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY line_no",
                (inv_id, ctx.org_id))]
            now = next((i for i in self.issues(ctx, dict(inv), lines)
                        if i.code == code and (i.line_id or None) == (line_id or None)), None)
            if now is None:
                raise ValidationFailed(msg("purchase.issue_gone"), code="issue_not_found")
            acks = json.loads(inv["acknowledged_issues"])
            # the figures accepted are kept with the reason: the acceptance covers this difference only (#324 S25)
            acks.append({"code": code, "line_id": line_id, "reason": reason.strip(), "details": now.details,
                         "by": ctx.user_id, "at": accounts.iso(accounts.utcnow())})
            self.db.execute("UPDATE purchase_invoices SET acknowledged_issues=? WHERE id=?",
                            (json.dumps(acks, ensure_ascii=False), inv_id))
            self._bump(inv_id)
            audit.record(self.db, ctx, "purchase.issue_ack", "purchase_invoice", inv_id,
                         after=acks[-1])
            if code == "very_short_expiry":
                # owner 03/12/2026: whoever may approve the invoice accepts it with a reason, and the owner and
                # managers are told every time (same transaction: no acceptance without its notification)
                self._notify_very_short_expiry(ctx, inv, lines, line_id, now.details, reason.strip())
            else:
                # owner 14:01: anything illogical that gets through with a written reason tells the owner and the
                # managers, the same way and in the same transaction as the short-expiry acceptance
                self._notify_issue_accepted(ctx, inv, lines, line_id, code, reason.strip())
        return self.get(ctx, inv_id)

    def _notify_very_short_expiry(self, ctx: Context, inv, lines: list[dict], line_id: str | None,
                                  details: dict, reason: str) -> None:
        line = next((l for l in lines if l["id"] == line_id), None) or {}
        item = self.db.one("SELECT name_en, name_ar FROM items WHERE id=? AND org_id=?",
                           (line.get("item_id") or "", ctx.org_id)) if line.get("item_id") else None
        name = (item and (item["name_ar"] or item["name_en"])) or line.get("raw_name") or "صنف"
        supplier = self.db.one("SELECT name FROM suppliers WHERE id=? AND org_id=?",
                               (inv["supplier_id"], ctx.org_id)) if inv["supplier_id"] else None
        body = (f"{name} — صلاحية {day_read(details.get('expiry', ''))}، كمية {details.get('qty', '')}"
                f"{'، المورد ' + supplier['name'] if supplier else ''}. السبب: {reason}")
        notify.emit(self.db, ctx, "very_short_expiry_accepted", "warning",
                    "استلام صنف صلاحيته أقل من 3 شهور", body, "purchase_invoice", inv["id"])

    def _notify_issue_accepted(self, ctx: Context, inv, lines: list[dict], line_id: str | None, code: str,
                               reason: str) -> None:
        line = next((l for l in lines if l["id"] == line_id), None) or {}
        item = self.db.one("SELECT name_en, name_ar FROM items WHERE id=? AND org_id=?",
                           (line.get("item_id") or "", ctx.org_id)) if line.get("item_id") else None
        name = (item and (item["name_ar"] or item["name_en"])) or line.get("raw_name") or "الفاتورة"
        body = f"{name} — {validation.MESSAGES.get(code, code)}. السبب: {reason}"
        notify.emit(self.db, ctx, "purchase_issue_accepted", "warning",
                    "فاتورة شراء: مشكلة اتقبلت بكتابة سبب", body, "purchase_invoice", inv["id"])

    # ------------------------------------------------------------ approve
    def _price_review(self, ctx: Context, lines: list[dict]) -> dict:
        # Purchase approval already applies the last stated public price for an item.
        incoming = {l["item_id"]: l["public_price"] for l in lines
                    if l["item_id"] and l["public_price"] is not None}
        changes = []
        for iid, price in incoming.items():
            item = self.db.one("SELECT public_price, untracked_public_price, name_en, name_ar, pack_size FROM items"
                               " WHERE id=? AND org_id=?", (iid, ctx.org_id))
            if not item or item["public_price"] == price:
                continue
            batches = [dict(r) for r in self.db.all(
                "SELECT sb.batch_key id, b.batch_no, b.expiry_date, b.public_price,"
                " sum(sb.qty) qty FROM stock_balances sb LEFT JOIN batches b"
                " ON b.id=sb.batch_key AND b.org_id=sb.org_id"
                " WHERE sb.org_id=? AND sb.item_id=? AND sb.qty>0 AND coalesce(b.owner,'pharmacy')='pharmacy'"
                " GROUP BY sb.batch_key ORDER BY b.expiry_date IS NULL, b.expiry_date, sb.batch_key",
                (ctx.org_id, iid))]
            for batch in batches:
                if not batch["id"]:
                    batch["public_price"] = item["untracked_public_price"]
            if batches:
                changes.append({"item_id": iid, "name": item["name_en"] or item["name_ar"],
                                "pack_size": item["pack_size"], "old": item["public_price"],
                                "new": price, "batches": batches})
        return {"changes": changes,
                "token": hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()}

    def prices_that_wait(self, ctx: Context, lines: list[dict]) -> list[dict]:
        """The new public prices of this invoice that whoever approves may not set himself: [{item_id, name, old, new}]. He confirmed
        «60.00» with the box in his hand, and it was sold at 56.00 with no word to him (24/12/2026). `old` is None for an item that
        has no price yet: that one is never received without the price right."""
        if ctx.allowed("items.price"):
            return []
        asked = {l["item_id"]: l["public_price"] for l in lines if l["item_id"] and l["public_price"] is not None}
        return [{"item_id": r["id"], "name": r["name_en"] or r["name_ar"], "old": r["public_price"], "new": asked[r["id"]]} for r in self.db.all(
            "SELECT id, name_en, name_ar, public_price FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))"
            " ORDER BY coalesce(name_en, name_ar)", (ctx.org_id, json.dumps(list(asked)))) if r["public_price"] != asked[r["id"]]]

    def price_review_default(self, ctx: Context) -> str:
        ctx.require("purchases.read")
        setting = self.db.one("SELECT value FROM org_settings WHERE org_id=? AND key='purchase_price_default'",
                              (ctx.org_id,))
        return setting["value"] if setting and setting["value"] in ("keep", "all", "per_batch") else "keep"

    def set_price_review_default(self, ctx: Context, value: str) -> str:
        ctx.require("settings.manage")
        if value not in ("keep", "all", "per_batch"):
            raise ValidationFailed(msg("purchase.stock_price_mode_missing"))
        with self.db.transaction():
            previous = self.price_review_default(ctx)
            self.db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'purchase_price_default', ?)"
                            " ON CONFLICT(org_id, key) DO UPDATE SET value=excluded.value", (ctx.org_id, value))
            audit.record(self.db, ctx, "purchase.price_review_default", "organization", ctx.org_id,
                         before={"default": previous}, after={"default": value})
        return value

    def price_review(self, ctx: Context, inv_id: str) -> dict:
        if not ctx.allowed("purchases.approve"):
            ctx.require("purchases.edit")
        inv, lines = self._load(ctx, inv_id)
        review = self._price_review(ctx, lines)
        if inv["status"] == "draft":
            review["waits"] = [w for w in self.prices_that_wait(ctx, lines) if w["old"] is not None]
        if inv["status"] != "draft":                       # as the invoice itself: his own draft he typed himself
            from ..procurement.purchase_plan import HIDDEN_LABEL, _hidden_of
            hidden = _hidden_of(self.db, ctx, [c["item_id"] for c in review["changes"]])
            review["changes"] = [{**c, "name": HIDDEN_LABEL} if c["item_id"] in hidden else c for c in review["changes"]]
        return {**review, "default": self.price_review_default(ctx), "version": inv["version"]}

    def _apply_price_review(self, ctx: Context, review: dict, decisions: dict | None, token: str | None,
                            *, require_review: bool) -> list[dict]:
        changes = review["changes"]
        if require_review and changes and (not isinstance(decisions, dict) or token != review["token"]
                                           or decisions.keys() != {c["item_id"] for c in changes}):
            raise Conflict(msg("purchase.stock_price_review"), code="purchase_price_review")
        recorded = []
        for change in changes:
            choice = (decisions or {}).get(change["item_id"], {"mode": "keep"})
            if not isinstance(choice, dict) or choice.get("mode") not in ("keep", "all", "per_batch"):
                raise ValidationFailed(msg("purchase.stock_price_mode_missing"))
            mode = choice["mode"]
            if mode != "keep":
                ctx.require("items.price")      # #448: repricing stock needs price authority; "keep" does not
            selected = choice.get("batches", []) if mode == "per_batch" else []
            ids = {b["id"] for b in change["batches"]}
            if not isinstance(selected, list) or any(not isinstance(b, str) or b not in ids for b in selected):
                raise ValidationFailed(msg("catalog.stock_price_batches"))
            applied = []
            for batch in change["batches"]:
                old = batch["public_price"] if batch["public_price"] is not None else change["old"]
                update = mode == "all" or batch["id"] in selected
                new = change["new"] if update else old
                if not batch["id"]:
                    self.db.execute("UPDATE items SET untracked_public_price=? WHERE id=? AND org_id=?",
                                    (new, change["item_id"], ctx.org_id))
                elif new != batch["public_price"]:
                    self.db.execute("UPDATE batches SET public_price=? WHERE id=? AND org_id=?",
                                    (new, batch["id"], ctx.org_id))
                applied.append({"id": batch["id"], "qty": batch["qty"], "old": old, "new": new})
            recorded.append({"item_id": change["item_id"], "mode": mode, "batches": applied})
        return recorded

    def _receiving_batch(self, ctx: Context, item_id: str, line: dict, price: int | None, *,
                         force_batch: bool = False) -> str | None:
        batch_no = (line["batch_no"] or "").strip().upper()
        expiry = line["expiry_date"]
        if not batch_no and not expiry and not force_batch:
            return None
        if price is None:
            return inventory.get_or_create_batch(self.db, ctx, item_id, batch_no, expiry, line["expiry_precision"])
        lots = self.db.all(
            "SELECT id, owner, price_variant, public_price FROM batches"
            " WHERE org_id=? AND item_id=? AND batch_no=? AND expiry_date IS ?"
            " ORDER BY price_variant, rowid", (ctx.org_id, item_id, batch_no, expiry))
        for lot in lots:
            if lot["owner"] == "pharmacy" and lot["public_price"] == price:
                return lot["id"]
        # An empty lot can still receive returns at its original official price.
        batch_id = new_id()
        variant = max((lot["price_variant"] for lot in lots), default=-1) + 1
        self.db.execute("INSERT INTO batches (id, org_id, item_id, batch_no, expiry_date, expiry_precision,"
                        " public_price, price_variant) VALUES (?,?,?,?,?,?,?,?)",
                        (batch_id, ctx.org_id, item_id, batch_no, expiry, line["expiry_precision"], price, variant))
        return batch_id

    def approve(self, ctx: Context, inv_id: str, version: int | None, *, price_decisions: dict | None = None,
                price_token: str | None = None, require_price_review: bool = False, with_prices: bool = False) -> dict:
        """`with_prices`: its new public prices are to be applied too, so the price right is asked for (the owner's PIN); without it
        they wait for whoever has it, as before, and he is told."""
        ctx.require("purchases.approve")
        if with_prices:
            ctx.require("items.price")
        outer = self.db.conn.in_transaction
        with self.db.transaction():
            names_before = matching.before_change(self.db, ctx.org_id, outer)
            inv = self._draft_for_update(ctx, inv_id, version)
            ctx.still_as_shown(inv_id, inv["version"])
            if inv["supplier_id"]:      # second line of defence: the liability never goes to another pharmacy's supplier
                self._own_supplier(ctx, inv["supplier_id"])
            lines = [dict(r) for r in self.db.all(
                "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND org_id=? ORDER BY line_no",
                (inv_id, ctx.org_id))]
            priced = [l for l in lines if l["public_price"] is not None]
            for l in priced:      # approval writes items.public_price below: the item card's rule holds here too
                catalog.check_public_price(l["public_price"])
            if inv.get("vat_applied_at"):
                # the button's record must still describe lines the invoice has: a line deleted or merged away after
                # the press leaves vat_total counting a line that is gone, and approving would write that figure into
                # the record (review of #775b, 22/12/2026). A line this press never covered is not a disagreement,
                # and a tax typed by hand takes its line out of the record (_vat_record_typed).
                rec = json.loads(inv.get("vat_undo") or "null") or {}
                recorded = [e.get("line_id") for e in (rec.get("lines") or []) if isinstance(e, dict)]
                live = {l["id"]: (l["tax_amount"] or 0) for l in lines}
                gone = [i for i in recorded if i not in live]
                if gone:
                    on_lines = sum(v for k, v in live.items() if k in recorded)
                    stored = inv.get("vat_total") or 0
                    raise Conflict(msg("purchase.vat_total_mismatch", stored=f"{stored / 100:.2f}",
                                       lines=f"{on_lines / 100:.2f}"), code="vat_total_mismatch",
                                   details={"stored": stored, "on_lines": on_lines, "missing_lines": gone})
            blocking = validation.blocking(self.issues(ctx, inv, lines))
            if blocking:
                raise Conflict(blocking[0].message, code="has_blocking_issues",
                               details={"issues": [i.as_dict() for i in blocking]})
            if inv["invoice_date"]:
                from ..sales.service import local_today
                if date.fromisoformat(inv["invoice_date"]) > local_today():     # U2-0: an import may carry it
                    raise Conflict(msg("purchase.invoice_date_future_approve"),
                                   code="invoice_date_future")
            amounts = [validation.effective_amount(l, draft=True) for l in lines]
            cost_ups: list[str] = []
            price_changes: list[str] = []
            prices_not_applied: dict[str, str] = {}
            if any(a < 0 for a in amounts) or inv["extra_discount"] < 0 or inv["extra_tax"] < 0:
                # second line of defence, as for the total below: never a negative unit cost
                raise Conflict(msg("purchase.negative_amount"), code="negative_amount")
            gross = sum(amounts)
            net_total = gross - inv["extra_discount"] + inv["extra_tax"]
            if net_total < 0:     # never a negative supplier balance or unit cost, whatever validation said
                raise Conflict(msg("purchase.negative_total"),
                               code="negative_total", details={"lines_amount": gross, "total": net_total})
            pay = self._pay_now(ctx, inv, net_total)      # checked before anything is written
            price_review = self._price_review(ctx, lines)
            if require_price_review and (price_token is not None or price_review["changes"]) and (
                    version is None or price_token != price_review["token"]):
                raise Conflict(msg("purchase.price_changed"), code="purchase_price_review")
            reviewed = self._apply_price_review(ctx, price_review, price_decisions, price_token,
                                                require_review=require_price_review)
            moved = 0
            may_price = ctx.allowed("items.price")
            items = {item_id: self.db.one("SELECT pack_size, public_price FROM items WHERE id=? AND org_id=?",
                                          (item_id, ctx.org_id)) for item_id in {l["item_id"] for l in lines}}
            if any(l["public_price"] is not None and items[l["item_id"]]["public_price"] is None for l in lines):
                ctx.require("items.price")
            packs_of = {l["id"]: items[l["item_id"]]["pack_size"] for l in lines}
            units = {l["id"]: (l["qty"] + (l["bonus_qty"] or 0)) * packs_of[l["id"]] for l in lines}
            all_units = sum(units.values())
            older = repack.older_packs(self.db, ctx.org_id, items)        # a pack corrected since the last purchase
            for l, amount in zip(lines, amounts):
                if l["line_total"] is not None and amount != validation.effective_amount(l):
                    # Keep the corrected VAT basis for later invoice returns. Historical approved lines keep
                    # their original basis and can still be credited for what was charged.
                    self.db.execute("UPDATE purchase_invoice_lines SET tax_included=0 WHERE id=? AND org_id=?",
                                    (l["id"], ctx.org_id))
                # read again per line: an earlier line of the same item may have changed its public price
                # (the preloaded row skipped the second change and logged a stale previous price, #336 review)
                item = self.db.one("SELECT * FROM items WHERE id=? AND org_id=?", (l["item_id"], ctx.org_id))
                base_qty = units[l["id"]]                       # bonus is free stock
                unit_cost = validation.allocated_unit_cost(amount, gross, net_total, base_qty, all_units)
                if validation.nothing_left(amount, unit_cost):      # second line of defence, and a piaster shared out over thousands of units
                    raise Conflict(validation.MESSAGES["discount_takes_all"], code="discount_takes_all")
                price = l["public_price"] if may_price else None     # #448: no authority, stated price ignored
                if not may_price and l["public_price"] is not None and item["public_price"] is not None \
                        and l["public_price"] != item["public_price"]:
                    # ...ignored, but never silently: the boxes go on the shelf at the old price while their cost is
                    # the new one, so whoever may change the price is told which items and which figures
                    was, stated = item["public_price"], l["public_price"]      # whole piastres, never through a float
                    prices_not_applied[item["id"]] = (f"{item['name_en'] or item['name_ar']}: "
                                                      f"{was // 100:,}.{was % 100:02d} ← {stated // 100:,}.{stated % 100:02d}")
                # No receipt price (no authority, or a net-price-only line): the boxes go to today's catalog price,
                # never to an older priced lot or an older-priced untracked balance (Codex P1 on #451 + review).
                if price is None and item["public_price"] is not None and self.db.one(
                        "SELECT 1 FROM batches WHERE org_id=? AND item_id=? AND batch_no=? AND expiry_date IS ?"
                        " AND public_price IS NOT NULL LIMIT 1",
                        (ctx.org_id, item["id"], (l["batch_no"] or "").strip().upper(), l["expiry_date"])):
                    # the batch already has priced lots: the boxes join the one at today's price, never an older one
                    price = item["public_price"]
                elif (price is None and item["public_price"] is not None
                      and not (l["batch_no"] or "").strip() and not l["expiry_date"]
                      and item["untracked_public_price"] is not None
                      and item["untracked_public_price"] != item["public_price"]):
                    # Codex P1 on #451: the untracked boxes still carry an older price; new boxes without a batch
                    # or expiry go to their own lot at today's price instead of selling at the old one
                    price = item["public_price"]
                if price is not None and item["public_price"] is not None and price != item["public_price"]:
                    # Legacy lots without an explicit price can receive returns as well as hold old stock.
                    self.db.execute("UPDATE batches SET public_price=? WHERE org_id=? AND item_id=?"
                                    " AND owner='pharmacy' AND public_price IS NULL",
                                    (item["public_price"], ctx.org_id, item["id"]))
                    self.db.execute("UPDATE items SET untracked_public_price=? WHERE org_id=? AND id=?"
                                    " AND untracked_public_price IS NULL AND EXISTS (SELECT 1 FROM stock_balances sb"
                                    " WHERE sb.org_id=items.org_id AND sb.item_id=items.id AND sb.batch_key='')",
                                    (item["public_price"], ctx.org_id, item["id"]))
                batch_id = self._receiving_batch(ctx, item["id"], l, price)
                if batch_id is None and price is not None:
                    untracked = self.db.one("SELECT untracked_public_price FROM items WHERE org_id=? AND id=?",
                                            (ctx.org_id, item["id"]))["untracked_public_price"]
                    if untracked is not None and untracked != price:
                        # New boxes without a batch number or expiry still need their own price group.
                        batch_id = self._receiving_batch(ctx, item["id"], l, price, force_batch=True)
                    elif untracked is None:
                        self.db.execute("UPDATE items SET untracked_public_price=? WHERE id=? AND org_id=?",
                                        (price, item["id"], ctx.org_id))
                # the branch is named so ix_moves_item(org_id, branch_id, item_id) answers from the item's own
                # movements; without it every movement of the pharmacy was read for each line (#253: 4 s a
                # line on 3.5 M movements, and the approval holds every screen while it runs)
                # a cancelled invoice is not "the last price" (review c-purchasing 6): its reversal is another
                # movement type, so its purchase row stays in the ledger
                last = self.db.one("SELECT unit_cost, rowid position FROM stock_movements m WHERE org_id=? AND branch_id=? AND item_id=? AND"
                                   " movement_type='purchase' AND unit_cost IS NOT NULL AND NOT EXISTS (SELECT 1 FROM"
                                   " purchase_invoices pi WHERE pi.id=m.ref_id AND m.ref_type='purchase_invoice'"
                                   " AND pi.status='cancelled') ORDER BY +rowid DESC LIMIT 1",
                                   (ctx.org_id, inv["branch_id"], item["id"]))
                was = repack.cost_now(last, item["pack_size"], older.get(item["id"], [])) if last else 0
                if was > 0 and unit_cost > was * Decimal("1.005"):
                    up_pct = (unit_cost / was - 1) * 100
                    pack_old = was * item["pack_size"]
                    pack_new = unit_cost * item["pack_size"]
                    cost_ups.append(f"{item['name_en'] or item['name_ar']}: {pack_old:.2f} ← {pack_new:.2f}"
                                    f" (+{up_pct:.1f}%)")
                inventory.post_movement(self.db, ctx, item_id=item["id"], qty_delta=base_qty,
                                        movement_type="purchase", batch_id=batch_id,
                                        unit_cost=unit_cost, ref_type="purchase_invoice",
                                        ref_id=inv_id, ref_line_id=l["id"],
                                        branch_id=inv["branch_id"])
                moved += base_qty
                if may_price and l["public_price"] is not None and l["public_price"] != item["public_price"]:
                    self.db.execute("UPDATE items SET public_price=?, updated_at=? WHERE id=? AND org_id=?",
                                    (l["public_price"], accounts.iso(accounts.utcnow()), item["id"], ctx.org_id))
                    catalog.record_price(self.db, ctx, item["id"], l["public_price"],
                                         item["public_price"], "purchase_invoice", inv_id)
                    audit.record(self.db, ctx, "purchase.catalog_price", "item", item["id"],
                                 before={"public_price": item["public_price"]},
                                 after={"public_price": l["public_price"], "invoice_id": inv_id})
                    price_changes.append(f"{item['name_en'] or item['name_ar']}: "
                                         f"{(item['public_price'] or 0) / 100:,.2f} ← {l['public_price'] / 100:,.2f}")
                # learn from human confirmations only
                if l["match_status"] == "confirmed" and inv["supplier_id"]:
                    catalog.add_alias(self.db, ctx, item["id"], l["raw_name"],
                                      supplier_id=inv["supplier_id"], source="learned")
                    if l["raw_code"]:
                        catalog.set_supplier_code(self.db, ctx, inv["supplier_id"], l["raw_code"],
                                                  item["id"])
                if l["raw_barcode"] and l["match_status"] == "confirmed":
                    try:
                        catalog.add_barcode(self.db, ctx, item["id"], l["raw_barcode"])
                    except DomainError:
                        pass   # barcode belongs to another item (or no items.write) -> leave for manual review;
                        # these errors are raised before anything is written, so the invoice stays whole
            now = accounts.iso(accounts.utcnow())
            self.db.execute("UPDATE purchase_invoices SET status='approved', approved_by=?,"
                            " approved_at=?, computed_total=?, version=version+1 WHERE id=?",
                            (ctx.approver_id if not ctx.can("purchases.approve") else ctx.user_id, now, net_total, inv_id))
            audit.record(self.db, ctx, "purchase.approve", "purchase_invoice", inv_id,
                         after={"lines": len(lines), "base_units": moved, "total": net_total,
                                "stock_price_decisions": reviewed})
            if inv["supplier_id"]:      # the supplier's account: we now owe this invoice
                self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note, created_by)"
                                " VALUES (?,?,?,?,'purchase',?,?,?)", (new_id(), ctx.org_id, inv["supplier_id"], net_total,
                                                                       inv_id, f"فاتورة {inv['invoice_no'] or ''}".strip(), ctx.user_id))
                plan = self.pay_plan(ctx, inv)        # what was applied, kept: a later supplier-type change never rewrites it
                self.db.execute("UPDATE purchase_invoices SET pay_source=?, pay_amount=? WHERE id=? AND org_id=?",
                                (plan["source"], pay["amount"] if pay else (0 if plan["source"] != PAY_CREDIT else None),
                                 inv_id, ctx.org_id))
                if pay:     # «طريقة الدفع»: one ordinary supplier payment, in this transaction (the drawer follows)
                    from ..procurement import suppliers
                    suppliers.pay_from(self.db, ctx, inv["supplier_id"], pay["amount"], pay["source"],
                                       note=f"دفع فاتورة {inv['invoice_no'] or ''}".strip(), ref=pay["ref"],
                                       ref_id=inv_id)
            ids = sorted({l["item_id"] for l in lines if l["item_id"]})
            if ids:
                slots = ",".join("?" for _ in ids)
                self.db.execute(f"UPDATE items SET shortage_at=NULL, shortage_by=NULL WHERE org_id=? AND id IN ({slots})",
                                (ctx.org_id, *ids))
                # A newly received or repriced lot can change a draft's quoted line prices even if its total stays equal.
                self.db.execute("UPDATE sales SET version=version+1 WHERE org_id=? AND status='draft'"
                                f" AND EXISTS (SELECT 1 FROM sale_lines l WHERE l.sale_id=sales.id"
                                f" AND l.org_id=sales.org_id AND l.item_id IN ({slots}))", (ctx.org_id, *ids))
            label = inv["invoice_no"] or ""
            if cost_ups:
                notify.emit(self.db, ctx, "cost_increase", "warning",
                            f"سعر شراء زاد في {len(cost_ups)} صنف — فاتورة {label}".strip(),
                            "، ".join(cost_ups[:4]) + (" …" if len(cost_ups) > 4 else ""), "purchase_invoice", inv_id)
            if price_changes:
                notify.emit(self.db, ctx, "price_change", "info",
                            f"تغيّر سعر الجمهور من فاتورة شراء ({len(price_changes)} صنف)",
                            "، ".join(price_changes[:4]) + (" …" if len(price_changes) > 4 else ""),
                            "purchase_invoice", inv_id)
            if prices_not_applied:
                rows = list(prices_not_applied.values())
                notify.emit(self.db, ctx, "price_not_applied", "warning",
                            f"سعر الجمهور في فاتورة الشراء لم يُطبَّق ({len(rows)} صنف) — فاتورة {label}".strip(),
                            "معتمد الفاتورة ليس له صلاحية تحديث سعر الجمهور، فدخلت الأصناف بالسعر المسجل"
                            " (المسجل ← سعر الفاتورة): " + "، ".join(rows[:4]) + (" …" if len(rows) > 4 else ""),
                            "purchase_invoice", inv_id)
            # approval writes prices, never names: the search index stays (review g-speed 1)
            names_after = None if outer else matching._version(self.db, ctx.org_id)
        matching.names_kept(ctx.org_id, names_before, names_after)
        # a recalled batch may arrive after the circular was registered
        try:
            from ..recalls.service import Recalls
            Recalls(self.db).match_new_batches(ctx)
        except Exception:   # alerting must never undo an approved invoice
            import logging
            logging.getLogger("pharm.recalls").exception("recall matching failed")
        return self.get(ctx, inv_id, with_candidates=False)

    def cancel(self, ctx: Context, inv_id: str, reason: str, version: int | None) -> dict:
        if len((reason or "").strip()) < 5:
            raise ValidationFailed(msg("purchase.cancel_reason_required"))
        with self.db.transaction():
            inv = self.db.one("SELECT * FROM purchase_invoices WHERE id=? AND org_id=?",
                              (inv_id, ctx.org_id))
            if not inv:
                raise NotFound(msg("purchase.invoice_missing"))
            if version is not None and inv["version"] != version:
                raise Conflict(msg("purchase.stale_version"), code="stale_version")
            if inv["status"] == "cancelled":
                raise Conflict(msg("purchase.invoice_already_cancelled"))
            reversed_units = returned_units = credited = 0
            if inv["status"] == "approved":
                ctx.require("purchases.cancel")
                moves = self.db.all("SELECT * FROM stock_movements WHERE org_id=? AND ref_type='purchase_invoice'"
                                    " AND ref_id=? AND movement_type='purchase' ORDER BY rowid", (ctx.org_id, inv_id))
                for m in moves:
                    # read again per movement: an earlier line of this invoice may sit on the same lot
                    receipts = self._lot_receipts(ctx, m["branch_id"], m["item_id"], m["batch_id"])
                    me = next(p for p in receipts if p["id"] == m["id"])
                    returned_units += sum(t[0] for t in me["took"])
                    credited += sum(t[1] for t in me["took"])
                    if me["left"] <= 0:           # every unit of this line already went back to the supplier
                        continue
                    # what later deliveries of the same lot brought in is theirs: without this, cancelling took
                    # another supplier's units, or passed although this invoice's own units were sold (#324 S28)
                    theirs = sum(p["on_shelf"] for p in receipts if p["seq"] > me["seq"] and p["ref_id"] != inv_id)
                    have = inventory.batch_qty(self.db, ctx.org_id, m["branch_id"], m["item_id"], m["batch_id"])
                    mine = min(have - theirs, me["on_shelf"])       # nor another delivery's that a customer gave back
                    if mine < me["left"]:
                        raise Conflict(msg("purchase.stock_not_available"), code="insufficient_stock",
                                       details={"item_id": m["item_id"], "available": max(mine, 0),
                                                "requested": me["left"]})
                    inventory.post_movement(self.db, ctx, item_id=m["item_id"],
                                            qty_delta=-me["left"],
                                            movement_type="purchase_reversal",
                                            batch_id=m["batch_id"], unit_cost=Decimal(m["unit_cost"]),
                                            ref_type="purchase_invoice", ref_id=inv_id,
                                            ref_line_id=m["ref_line_id"], branch_id=m["branch_id"],
                                            note=reason)
                    reversed_units += me["left"]
            else:
                ctx.require("purchases.edit")
            self.db.execute("UPDATE purchase_invoices SET status='cancelled', cancelled_by=?,"
                            " cancelled_at=?, cancel_reason=?, version=version+1 WHERE id=?",
                            (ctx.user_id, accounts.iso(accounts.utcnow()), reason.strip(), inv_id))
            if inv["status"] == "approved" and inv["supplier_id"]:
                posted = self.db.one("SELECT coalesce(sum(amount),0) a FROM supplier_ledger WHERE org_id=? AND ref_id=?"
                                     " AND kind='purchase'", (ctx.org_id, inv_id))["a"]
                # the returns already credited for this invoice's units are not credited again: the invoice and
                # its returns together come to zero, whatever value each return was agreed at
                credit = posted - credited
                if credit:        # also when nothing was posted (a free invoice) but a return of it was credited
                    self.db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note,"
                                    " created_by) VALUES (?,?,?,?,'adjustment',?,?,?)",
                                    (new_id(), ctx.org_id, inv["supplier_id"], -credit, inv_id,
                                     f"إلغاء فاتورة {inv['invoice_no'] or ''}".strip(), ctx.user_id))
            audit.record(self.db, ctx, "purchase.cancel", "purchase_invoice", inv_id,
                         before={"status": inv["status"]},
                         after={"reason": reason, "reversed_units": reversed_units,
                                "already_returned_units": returned_units, "already_credited": credited})
        return self.get(ctx, inv_id, with_candidates=False)

    def _lot_receipts(self, ctx: Context, branch_id: str, item_id: str, batch_id: str | None) -> list[dict]:
        return lot_receipts(self.db, ctx, branch_id, item_id, batch_id)


def lot_receipts(db: Database, ctx: Context, branch_id: str, item_id: str, batch_id: str | None, *,
                 unmatched_credit: dict[str, int] | None = None) -> list[dict]:
    """Every receipt of one lot in ledger order, with what is still its own: `left` = received, minus what
    its cancellation reversed, minus what went back to its supplier; `on_shelf` = those units still on the
    shelf, after the units that left it since (a sale, damage, a count adjustment, a transfer) are taken oldest
    receipt first, the way the shelf empties; `took` = those returns as (units, piasters credited for them,
    tax included). A return made from an invoice
    (part 3 item 6b) names its purchase line and is taken from that receipt first; a return by item and lot is
    taken from that supplier's receipts of the lot, oldest first (Codex P1 x2 on #396); one that says its goods came
    with no invoice (`no_invoice`) is taken from what no invoice brought. If requested, record
    excess credit from legacy returns that exhausted a known supplier's receipts before taking all their units.

    The sales part is Codex audit 10/12/2026 P1: a receipt whose units were all sold still counted as fully
    returnable, so a return took the units another supplier delivered off the shelf and credited the first
    supplier's account for them. A lot is one number on the shelf, but each unit on it belongs to the receipt
    that brought it, and the oldest units are the ones that leave first.

    What a customer gives back, or a cancelled sale, is no delivery: its units go back to the receipts that very sale
    took them from, the last taken first, as their cost does (`inventory/layers.py`). Read as a delivery of nobody's,
    one box sold and given back kept its purchase from being cancelled, and from going back to its supplier whole."""
    receipts: list[dict] = []
    invoiced_suppliers = set()
    by_line: dict[str, dict] = {}
    shelf: list[dict] = []          # the receipts whose units are still on the shelf, oldest first
    sold: dict[str, list[list]] = {}            # what each sale took: [its line, the receipt, the units still with the customer]
    for r in db.all(
            "SELECT m.rowid seq, m.id, m.qty_delta, m.movement_type, m.ref_type, m.ref_id, m.ref_line_id,"
            " pi.supplier_id bought_from, sr.supplier_id returned_to, sl.unit_value,"
            " coalesce(sl.tax_value, 0) tax_value, sl.purchase_line_id, sl.no_invoice, pi.status invoice_status"
            " FROM stock_movements m"
            " LEFT JOIN purchase_invoices pi ON m.ref_type='purchase_invoice' AND pi.id=m.ref_id AND pi.org_id=m.org_id"
            " LEFT JOIN supplier_returns sr ON m.movement_type='supplier_return' AND sr.id=m.ref_id AND sr.org_id=m.org_id"
            " LEFT JOIN supplier_return_lines sl ON m.movement_type='supplier_return' AND sl.id=m.ref_line_id"
            " WHERE m.org_id=? AND m.branch_id=? AND m.item_id=? AND m.batch_id IS ?"
            " AND m.qty_delta<>0 AND coalesce(m.ref_type,'')<>'pack_fix' ORDER BY m.rowid",
            (ctx.org_id, branch_id, item_id, batch_id)):
        came = r["qty_delta"]
        if came > 0 and r["movement_type"] == "sale_return" and r["ref_type"] in ("sale", "sale_void"):
            for t in reversed(sold.get(r["ref_id"], ())):
                line, p, out = t
                # never more than is still this receipt's: what its supplier took back meanwhile is not returned to him twice
                n = min(came, out, p["left"] - p["on_shelf"]) if r["ref_line_id"] in (None, line) else 0
                if n > 0:
                    p["on_shelf"], t[2], came = p["on_shelf"] + n, out - n, came - n
                    if not any(x is p for x in shelf):
                        shelf.append(p)
                        shelf.sort(key=lambda x: x["seq"])
            if not came:
                continue                                    # what no receipt can take back stands below, as goods no invoice brought
        if came > 0:
            p = {"seq": r["seq"], "id": r["id"], "ref_id": r["ref_id"] if r["ref_type"] == "purchase_invoice" else None,
                 "supplier_id": r["bought_from"], "line_id": r["ref_line_id"],
                 "invoice_status": r["invoice_status"], "left": came, "took": [],
                 # the units of this receipt still on the shelf: `left` minus whatever has left the shelf since
                 # (a sale, damage, a count adjustment), oldest receipt first. Only these may go back to the
                 # supplier — `left` answers «how much of this receipt was never returned» (Codex 10/12/2026 P1)
                 "on_shelf": came}
            receipts.append(p)
            shelf.append(p)
            if p["ref_id"] and p["line_id"]:
                by_line[p["line_id"]] = p
                invoiced_suppliers.add(p["supplier_id"])
        elif r["movement_type"] == "purchase_reversal":
            p = by_line.get(r["ref_line_id"])
            if p:
                p["left"] = max(p["left"] + r["qty_delta"], 0)
                p["on_shelf"] = max(p["on_shelf"] + r["qty_delta"], 0)
        elif r["returned_to"] and not r["no_invoice"]:
            n, tax = -r["qty_delta"], r["tax_value"]
            named = by_line.get(r["purchase_line_id"])
            for p in ([named] if named else []) + receipts:
                if n <= 0:
                    break
                if p["supplier_id"] == r["returned_to"] and p["left"] > 0:
                    t = min(n, p["left"])
                    p["left"] -= t
                    p["on_shelf"] = max(p["on_shelf"] - t, 0)      # it left the shelf with the return
                    p["took"].append((t, t * (r["unit_value"] or 0) + tax, r["purchase_line_id"]))
                    tax = 0                   # the row's tax is credited once, with its first units
                    n -= t
            if n > 0 and unmatched_credit is not None and r["returned_to"] in invoiced_suppliers:
                supplier = r["returned_to"]
                unmatched_credit[supplier] = unmatched_credit.get(supplier, 0) + n * (r["unit_value"] or 0) + tax
        else:
            # units that left the lot without naming a receipt: a sale, damage, a count adjustment, a transfer.
            # The oldest units on the shelf are the ones that go (Codex audit 10/12/2026 P1), so `left` answers
            # «what does this receipt still own on the shelf», which is the only quantity a supplier may take back.
            gone = -r["qty_delta"]
            for p in shelf if r["no_invoice"] else ():        # a return of goods no invoice brought names those: the invoices keep theirs
                if not (p["ref_id"] and p["line_id"]):
                    take = min(gone, p["on_shelf"])
                    p["on_shelf"] -= take
                    gone -= take
            while gone > 0 and shelf:
                p = shelf[0]
                if p["on_shelf"] <= 0:
                    shelf.pop(0)
                    continue
                take = min(gone, p["on_shelf"])
                p["on_shelf"] -= take
                gone -= take
                if r["movement_type"] == "sale":
                    sold.setdefault(r["ref_id"], []).append([r["ref_line_id"], p, take])
    return receipts
