"""U4-1: what each item sold, month by month, from BOTH the E-Stock sales archive and the program's own sales.

The smart order counted only the program's sales (since the move, 21/11 18:04) and the manual monthly upload
(consumption_history), so right after the move it suggested almost nothing: the years of E-Stock sales sat
unread in the archive (estock_archive.py, read-only). Rules:
- archive lines: E-Stock's `amount` counts the unit that was SOLD (a strip line is 1 at the strip's price, not one
  box); estock_units turns it into boxes, and base units = boxes x the program item's pack size. The program item
  is found through the archive's map (the move's own result), else by the E-Stock product code = the program item
  code (the rule the move used);
- returns are netted per sale and item: the lines' own back_amount, plus whatever the return documents
  (Back_Sales_details) for that sale hold beyond it, in the sale's month, never below zero (no double count);
- one event per invoice: an item on one invoice is one sale, whatever the quantity;
- the cut-off: the archive counts only BEFORE the program's first sale, the program only from it, so a sale is
  never counted twice; the manual monthly upload counts only for months the archive does not cover;
- the program's sales and returns of a hospital-owned lot (batches.owner='hospital', 0039) are the hospital
  store's, not the pharmacy's demand (review 15/12 N5), as that stock is not the pharmacy's cover. The archive is
  read as it is: whether E-Stock kept the hospital store's sales apart is not known from here.
Quantities are forecast figures for the order screen (never stock or money): month totals are rounded half up
to whole base units once, at the end.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path

from ..core.permissions import Context
from ..db import Database
from ..core.clock import local_today
from ..core.clock import pharmacy_tz
from ..inventory.service import PHARMACY_OWNED
from .service import OWN_LOT

_lock = threading.Lock()
_cache: dict[tuple, dict] = {}            # (archive path, mtime, org, branch, cut-off) -> archive months


def _whole(v: Fraction) -> int:
    """Base units, rounded half up once at the end; never below zero."""
    return max(int(v + Fraction(1, 2)), 0) if v > 0 else 0


def _id(v) -> str:
    s = str(v or "").strip()
    return s[:-2] if s.endswith(".0") else s


def _month(at) -> str | None:
    s = str(at or "").strip()
    return s[:7] if len(s) >= 7 and s[4] == "-" else None


def _local(utc_iso: str) -> str:
    """The program stores UTC ('...Z'); E-Stock wrote the PC's local time. Compared as local text."""
    dt = datetime.fromisoformat(utc_iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(pharmacy_tz()).replace(tzinfo=None).isoformat(timespec="seconds")


def cutoff(db: Database, ctx: Context) -> str | None:
    """The program's first sale on this branch, local time: the archive counts before it, the program from it."""
    r = db.one("SELECT min(created_at) t FROM stock_movements WHERE org_id=? AND branch_id=? AND movement_type='sale'",
               (ctx.org_id, ctx.branch_id))
    return _local(r["t"]) if r and r["t"] else None


def _program_items(db: Database, org_id: str) -> tuple[dict[str, int], dict[str, str]]:
    pack, by_code = {}, {}
    for r in db.all("SELECT id, code, pack_size FROM items WHERE org_id=?", (org_id,)):
        pack[r["id"]] = max(int(r["pack_size"] or 1), 1)
        if r["code"]:
            by_code.setdefault(str(r["code"]).strip(), r["id"])
    return pack, by_code


def _archive_months(db: Database, ctx: Context, cut: str | None, lo: str | None = None) -> dict:
    """{"items": {item_id: {month: [boxes Fraction, invoice ids set]}}, "first": first local day, "units": how the
    sold unit was read} or {} without archive."""
    from ..dataimport import estock_history as eh
    p = eh.archive_path(db)
    if not p:
        return {}
    from ..dataimport import estock_archive
    if estock_archive.owner_org(p) != ctx.org_id:
        return {}                                          # another pharmacy's archive: nothing (#345)
    if not _archive_branch_ok(db, ctx):
        return {}                                          # E-Stock's history belongs to the branch it moved into
    # What the read depends on is the items' ids and codes, not their prices: a price edit keeps the read.
    sig = hash(tuple((r["id"], r["code"]) for r in db.all("SELECT id, code FROM items WHERE org_id=? ORDER BY id", (ctx.org_id,))))
    key = (str(p), Path(p).stat().st_mtime, ctx.org_id, ctx.branch_id, cut, lo, sig)
    with _lock:
        if key in _cache:
            return _cache[key]
    with closing(estock_archive.open_for(p, ctx.org_id)) as con:
        con.row_factory = sqlite3.Row
        a = eh._Arch(con)
        out = _read_archive(db, ctx, a, cut, lo)
    with _lock:
        if len(_cache) > 8:
            _cache.clear()                                 # a few windows of one archive: no growth
        _cache[key] = out
    return out


def _archive_branch_ok(db: Database, ctx: Context) -> bool:
    """The archive has no branch of its own: it is the history of the branch the E-Stock move ran on (its
    import runs). Without a run on record, only a single-branch pharmacy reads it."""
    r = db.one("SELECT branch_id FROM import_runs WHERE org_id=? AND source_system='estock_db' AND status='applied'"
               " ORDER BY created_at DESC LIMIT 1", (ctx.org_id,))
    if r:
        return r["branch_id"] == ctx.branch_id
    r = db.one("SELECT count(*) n, min(id) id FROM branches WHERE org_id=?", (ctx.org_id,))
    return r["n"] == 1 and r["id"] == ctx.branch_id


def _read_archive(db: Database, ctx: Context, a, cut: str | None, lo: str | None = None) -> dict:
    from ..dataimport.estock_units import SoldUnits
    lt, extra, xp = a.lines()
    if not (a.has("Sales_header") and a.has(lt)):
        return {}
    sold = SoldUnits(a)
    emap = a.map("items")
    _, by_code = _program_items(db, ctx.org_id)
    codes: dict[str, str] = {}
    if a.has("Products"):
        for r in a.rows(f'SELECT {a.col("Products", "product_id")} pid, {a.col("Products", "product_code")} code'
                        f' FROM "e_Products"'):
            if r["pid"] is not None and r["code"]:
                codes[str(r["pid"]).strip()] = str(r["code"]).strip()

    def item_of(pid) -> str | None:
        pid = _id(pid)
        return emap.get(pid) or by_code.get(codes.get(pid, "\0"))

    raw = a.col("Sales_header", "insert_date", "h")
    at = f'replace({raw}, " ", "T")'
    conds, params = [], []
    if cut:
        conds.append(f"{at} < ?")
        params.append(cut)
    if lo:
        # the plain day filter can use the archive's insert_date index (a space or a T after the day both sort
        # after the bare day); the exact comparison follows it
        conds += [f"{raw} >= ?", f"{at} >= ?"]
        params += [lo[:10], lo]
    where = " WHERE " + (" AND ".join(conds) or "1=1")
    rows = a.rows(f'SELECT {a.col(lt, "product_id", "l")} pid, {a.col("Sales_header", "sales_id", "h")} sid, {at} at,'
                  f' {a.col(lt, "amount", "l")} amt, {a.col(lt, "back_amount", "l")} back,'
                  f' {a.col(lt, "sale_unit_change", "l")} f, {a.col(lt, "sell_price", "l")} sp,'
                  f' {a.col(lt, "buy_price", "l")} bp, {a.col(lt, "back_unit_change", "l")} bf'
                  f' FROM "e_Sales_header" h JOIN "e_{lt}" l ON {a.col(lt, "sales_id", "l")}={a.col("Sales_header", "sales_id", "h")}'
                  f'{where}{extra}', (*params, *xp))
    # returns: per sale and item, the larger of the lines' own back_amount and the return documents for that sale
    # (estock_returns.py does the same, #346): counted once, in the sale's month, never below zero
    docs: dict[tuple[str, str], list] = {}
    bt = "Back_Sales_details"
    if a.has(bt) and a.col(bt, "sales_id") != "NULL":
        for r in a.rows(f'SELECT {a.col(bt, "sales_id")} sid, {a.col(bt, "product_id")} pid,'
                        f' coalesce({a.col(bt, "back_amount")}, {a.col(bt, "amount")}) q,'
                        f' {a.col(bt, "back_unit_change")} f FROM "e_{bt}"'):
            docs.setdefault((_id(r["sid"]), _id(r["pid"])), []).append(r)
    items: dict[str, dict[str, list]] = {}
    first = None

    def add(iid: str, m: str, sid, net) -> None:
        cell = items.setdefault(iid, {}).setdefault(m, [Fraction(0), set()])
        if net > 0:
            cell[0] += net
            cell[1].add(str(sid))

    # every quantity in boxes from here on: a box and a strip of the same item are never added as they are
    held: dict[tuple[str, str], list] = {}         # the lines of a sale that has a return document: netted together
    for r in rows:
        m, iid = _month(r["at"]), item_of(r["pid"])
        if not m or not iid:
            continue
        first = min(first, r["at"][:10]) if first else r["at"][:10]
        n = sold.per_box(r["pid"], r["f"], r["sp"], r["bp"])[0]
        amt = sold.boxes(r["amt"], n)
        back = sold.back_boxes(r["back"], r["pid"], r["bf"], n) if r["back"] else 0
        k = (_id(r["sid"]), _id(r["pid"]))
        if k in docs:
            held.setdefault(k, []).append((iid, m, r["sid"], amt, back, n))
        else:
            add(iid, m, r["sid"], amt - min(back, amt) if back else amt)
    for k, lines in held.items():
        # a document first covers what the lines' own back_amount already says (estock_returns._invoice): only the
        # rest of it is spread over the item's lines, so the same return is never taken twice
        said = sum(sold.back_boxes(d["q"], d["pid"], d["f"], lines[0][5]) for d in docs[k])
        rest = max(said - sum(back for *_, back, _ in lines), 0)
        for iid, m, sid, amt, back, _ in lines:
            own = min(back, amt)
            more = min(rest, amt - own)
            rest -= more
            add(iid, m, sid, amt - own - more)
    return {"items": items, "first": first, "units": sold.said()}


def monthly(db: Database, ctx: Context, *, months: int = 12, today: date | None = None) -> dict:
    """Per item, the last `months` calendar months (this month included, oldest first):
    {"months": ["2025-12", ...], "items": {item_id: {month: {"units": int, "events": int}}}, "cutoff", "archive_from"}.
    Sources: archive before the cut-off, the program's own sales (net of returns) from it, the manual monthly
    upload only for months before the archive starts."""
    ctx.require("purchases.read")
    today = today or local_today()
    ms = []
    y, m = today.year, today.month
    for _ in range(months):
        ms.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    ms.reverse()
    keep = set(ms)
    pack, _ = _program_items(db, ctx.org_id)
    cut = cutoff(db, ctx)
    arch = _archive_months(db, ctx, cut, lo=f"{ms[0]}-01T00:00:00")
    acc: dict[str, dict[str, list]] = {}               # item -> month -> [units Fraction, events int]
    for iid, per in (arch.get("items") or {}).items():
        if iid not in pack:
            continue
        for mo, (boxes, sids) in per.items():
            if mo in keep:
                c = acc.setdefault(iid, {}).setdefault(mo, [Fraction(0), 0])
                c[0] += boxes * pack[iid]
                c[1] += len(sids)
    # review g-speed 3: the program's own sales are summed per item and calendar month inside the database (each
    # local month turned into its UTC bounds) instead of reading every movement of the year into Python.
    # Review 15/12 N5: of the pharmacy's own lots only (and movements with no lot), never a hospital lot's.
    bounds = [_utc(f"{mo}-01T00:00:00") for mo in ms] + [_utc(_next_month(ms[-1]) + "-01T00:00:00")]
    month_of = "CASE " + " ".join("WHEN m.created_at >= ? THEN ?" for _ in ms) + " END"
    month_args = [a for i in range(len(ms) - 1, -1, -1) for a in (bounds[i], ms[i])]     # newest edge first
    for r in db.all(
            "WITH w AS MATERIALIZED (SELECT m.item_id, m.ref_id, m.movement_type, m.qty_delta,"
            f" {month_of} mo FROM stock_movements m" + OWN_LOT +
            " WHERE m.org_id=? AND +m.branch_id=? AND m.movement_type IN ('sale','sale_return') AND m.created_at >= ?"
            " AND m.created_at < ?" + PHARMACY_OWNED + ")"
            " SELECT item_id, mo, -sum(qty_delta) units,"
            " count(DISTINCT CASE WHEN movement_type='sale' THEN ref_id END) events FROM w GROUP BY item_id, mo",
            (*month_args, ctx.org_id, ctx.branch_id, bounds[0], bounds[-1])):
        c = acc.setdefault(r["item_id"], {}).setdefault(r["mo"], [Fraction(0), 0])
        c[0] += int(r["units"])
        c[1] += int(r["events"])
    first = arch.get("first")
    for r in db.all("SELECT item_id, period_start, period_end, qty_base FROM consumption_history WHERE org_id=?"
                    " AND branch_id=?", (ctx.org_id, ctx.branch_id)):
        mo = str(r["period_start"])[:7]
        if mo not in keep or str(r["period_end"])[:7] != mo:
            continue                                     # whole calendar months only (the upload is monthly)
        if first and str(r["period_end"]) >= first:
            continue                                     # the archive covers it: never both
        if cut and _local_day(cut) <= str(r["period_end"]):
            continue                                     # the program's own sales cover it
        c = acc.setdefault(r["item_id"], {}).setdefault(mo, [Fraction(0), 0])
        c[0] += int(r["qty_base"])
        c[1] += max(1, -(-int(r["qty_base"]) // pack.get(r["item_id"], 1))) if int(r["qty_base"]) > 0 else 0
    items = {iid: {mo: {"units": _whole(c[0]), "events": int(c[1])} for mo, c in per.items()} for iid, per in acc.items()}
    return {"months": ms, "items": items, "cutoff": cut, "archive_from": first, "estock_units": arch.get("units")}


def _next_month(mo: str) -> str:
    y, m = int(mo[:4]), int(mo[5:7])
    return f"{y + (m == 12):04d}-{m % 12 + 1:02d}"


def _local_day(local_iso: str) -> str:
    return local_iso[:10]


def _utc(local_iso: str) -> str:
    """Local wall time -> the program's UTC text, for comparing with created_at."""
    dt = datetime.fromisoformat(local_iso).astimezone(pharmacy_tz()).astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def archive_window(db: Database, ctx: Context, start_local: str) -> tuple[dict[str, tuple[int, int]], str | None]:
    """For the smart order's window: ({item_id: (base units net, invoices)}, first archived day in the window) of
    the archive from start_local (local time) up to the cut-off. ({}, None) without an archive."""
    ctx.require("purchases.read")
    arch = _archive_months(db, ctx, cutoff(db, ctx), lo=start_local)
    if not arch:
        return {}, None
    pack, _ = _program_items(db, ctx.org_id)
    out = {}
    for iid, per in arch["items"].items():
        if iid not in pack:
            continue
        boxes = sum((c[0] for c in per.values()), Fraction(0))
        sids = set().union(*(c[1] for c in per.values()))
        out[iid] = (_whole(boxes * pack[iid]), len(sids))
    return out, arch.get("first")
