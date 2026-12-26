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
from functools import cache
from pathlib import Path
from types import SimpleNamespace

from ..catalog import merge_items, repack
from ..core.permissions import Context
from ..db import Database
from ..core.clock import local_month_sql, local_today, pharmacy_tz
from ..inventory.service import PHARMACY_OWNED
from .service import OWN_LOT

_lock = threading.Lock()
_cache: dict[tuple, dict] = {}            # (archive path, mtime, org, branch, cut-off) -> archive months
_reading: dict[tuple, str | None] = {}    # (archive path, mtime) -> how its column counts the units (SoldUnits.reading)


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
    # What the read depends on is the items' ids, codes and packs, not their prices: a price edit keeps the read.
    sig = hash(tuple((r["id"], r["code"], r["pack_size"]) for r in db.all(
        "SELECT id, code, pack_size FROM items WHERE org_id=? ORDER BY id", (ctx.org_id,))))
    key = (str(p), Path(p).stat().st_mtime, ctx.org_id, ctx.branch_id, cut, lo, sig)
    with _lock:
        if key in _cache:
            return _cache[key]
    with closing(estock_archive.open_for(p, ctx.org_id)) as con:
        con.row_factory = sqlite3.Row
        a = eh._Arch(con)
        out = _read_archive(db, ctx, a, cut, lo)
        if out:
            out["first"] = _begins(db, ctx, a, cut, lo)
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


def _old_lines(a, cut: str | None, lo: str | None) -> tuple[str, str, tuple]:
    """The old program's sale lines from `lo` on and before `cut`: (when the invoice h of a line l was made, the query from
    its FROM on, its values)."""
    lt, extra, xp = a.lines()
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
    return at, (f' FROM "e_Sales_header" h JOIN "e_{lt}" l ON {a.col(lt, "sales_id", "l")}={a.col("Sales_header", "sales_id", "h")}'
                f' WHERE {" AND ".join(conds) or "1=1"}{extra}'), (*params, *xp)


def _begins(db: Database, ctx: Context, a, cut: str | None, lo: str | None) -> str | None:
    """Where the archive begins, for the plan and for an item's card: the day of its first line, in the time asked for,
    whose item the program knows. The monthly upload counts only for the months before that day."""
    at, of_lines, params = _old_lines(a, cut, lo)
    known = _known(db, ctx, a)
    with closing(a.con.execute(f'SELECT {at} at, {a.col(a.lines()[0], "product_id", "l")} pid{of_lines}'
                               f' ORDER BY {a.col("Sales_header", "insert_date", "h")}', params)) as rows:
        return next((r["at"][:10] for r in rows if _month(r["at"]) and known(r["pid"])), None)


def _known(db: Database, ctx: Context, a):
    """Answers for an item id of the old program: is it one of ours? As _read_archive() finds it, by the move's own map,
    else by the code; asked once for an id, not for each of its lines."""
    mapped = "map_items" in a.tables
    code = (f'SELECT trim({a.col("Products", "product_code")}) c FROM "e_Products" WHERE {a.col("Products", "product_id")}=?'
            if a.has("Products") else None)

    @cache
    def known(pid) -> bool:
        pid = _id(pid)
        return bool(mapped and a.rows('SELECT 1 FROM "map_items" WHERE estock_id=?', (pid,))
                    or code and any(r["c"] and db.one("SELECT 1 FROM items WHERE org_id=? AND code=?", (ctx.org_id, r["c"]))
                                    for r in a.rows(code, (pid,))))
    return known


def _read_archive(db: Database, ctx: Context, a, cut: str | None, lo: str | None = None, sold=None) -> dict:
    from ..dataimport.estock_units import COLUMNS, SoldUnits, number
    lt = a.lines()[0]
    if not (a.has("Sales_header") and a.has(lt)):
        return {}
    sold = sold or SoldUnits(a)                            # given when only one item is in sight (_one_item_archive)
    emap = a.map("items")
    pack, by_code = _program_items(db, ctx.org_id)
    codes: dict[str, str] = {}
    if a.has("Products"):
        for r in a.rows(f'SELECT {a.col("Products", "product_id")} pid, {a.col("Products", "product_code")} code'
                        f' FROM "e_Products"'):
            if r["pid"] is not None and r["code"]:
                codes[str(r["pid"]).strip()] = str(r["code"]).strip()

    def item_of(pid) -> str | None:
        pid = _id(pid)
        return emap.get(pid) or by_code.get(codes.get(pid, "\0"))

    sold.cards_now(lambda pid: pack.get(item_of(pid), 1))      # a strip sold on a card that said «box of 1», corrected since
    at, of_lines, params = _old_lines(a, cut, lo)
    rows = a.rows(f'SELECT l.rowid line, {a.col("Sales_header", "sales_id", "h")} sid, {at} at,'
                  f' {", ".join(a.col(lt, c, "l") + " " + c for c in COLUMNS)}{of_lines}', params)
    # returns: per sale and item, the larger of the lines' own back_amount and the return documents for that sale
    # (estock_returns.py does the same, #346): counted once, in the sale's month, never below zero
    docs: dict[tuple[str, str], list] = {}
    bt = "Back_Sales_details"
    if a.has(bt) and a.col(bt, "sales_id") != "NULL":
        for r in a.rows(f'SELECT {a.col(bt, "sales_id")} sid, {a.col(bt, "product_id")} product_id,'
                        f' coalesce({a.col(bt, "back_amount")}, {a.col(bt, "amount")}) back_amount,'
                        f' {a.col(bt, "back_unit_change")} back_unit_change, {a.col(bt, "back_price")} back_price'
                        f' FROM "e_{bt}"'):
            docs.setdefault((_id(r["sid"]), _id(r["product_id"])), []).append(r)
    items: dict[str, dict[str, list]] = {}

    def add(iid: str, m: str, sid, net) -> None:
        cell = items.setdefault(iid, {}).setdefault(m, [Fraction(0), set()])
        if net > 0:
            cell[0] += net
            cell[1].add(str(sid))

    # every quantity in boxes from here on: a box and a strip of the same item are never added as they are
    held: dict[tuple[str, str], list] = {}         # lines with something that came back: `invoice` nets them, together
    came_back = cache(lambda v: number(v) > 0)     # the archive keeps a value as text, and the text "0" is not empty
    for r in rows:
        m, iid = _month(r["at"]), item_of(r["product_id"])
        if not m or not iid:
            continue
        k = (_id(r["sid"]), _id(r["product_id"]))
        if k in docs or came_back(r["back_amount"]):
            held.setdefault(k, []).append((iid, m, r))
        else:
            add(iid, m, r["sid"], sold.boxes(r["amount"], sold.per_box(r["product_id"], r["sale_unit_change"], r["sell_price"],
                                                                       r["buy_price"])[0]))
    for k, lines in held.items():
        lines.sort(key=lambda x: x[2]["line"])     # as they were typed: the first line says what a paper with no unit gives back
        for (iid, m, r), line in zip(lines, sold.invoice([r for *_, r in lines], docs.get(k, []))):
            add(iid, m, r["sid"], line.sold - line.back - line.more)
    return {"items": items, "units": sold.said()}


def monthly(db: Database, ctx: Context, *, months: int = 12, today: date | None = None,
            item_id: str | None = None) -> dict:
    """Per item, the last `months` calendar months (this month included, oldest first):
    {"months": ["2025-12", ...], "items": {item_id: {month: {"units": int, "events": int}}}, "cutoff", "archive_from"}.
    Sources: archive before the cut-off, the program's own sales (net of returns) from it, the manual monthly
    upload only for months before the archive starts.
    With `item_id`, that item alone, for its card (items.read, as the card itself): the same rules and the same
    figures, asked for one item so the card opens at once ("archive_from" only if a month was uploaded for it)."""
    ctx.require("purchases.read" if item_id is None else "items.read")
    today = today or local_today()
    ms = []
    y, m = today.year, today.month
    for _ in range(months):
        ms.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    ms.reverse()
    keep = set(ms)
    one, only, at, lo = "", (), "m.created_at", f"{ms[0]}-01T00:00:00"
    cut = cutoff(db, ctx)
    if item_id is None:
        pack, _ = _program_items(db, ctx.org_id)
        arch = _archive_months(db, ctx, cut, lo=lo)
    else:
        one, only, at = "{}item_id=? AND ", (item_id,), "+m.created_at"       # +: by the item's index, not by the date's
        pack = {r["id"]: max(int(r["pack_size"] or 1), 1) for r in db.all(
            "SELECT id, pack_size FROM items WHERE org_id=? AND id=?", (ctx.org_id, item_id))}
        try:
            arch = _one_item_archive(db, ctx, item_id, cut, lo)
        except (sqlite3.Error, OSError):                 # a damaged archive never stops a card from opening
            arch = {}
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
    month_of, month_args, since, until = local_month_sql("m.created_at", ms[0], ms[-1])
    for r in db.all(
            "WITH w AS MATERIALIZED (SELECT m.item_id, m.ref_id, m.movement_type, m.qty_delta,"
            f" {month_of} mo FROM stock_movements m" + OWN_LOT +
            f" WHERE {one.format('m.')}m.org_id=? AND +m.branch_id=? AND m.movement_type IN ('sale','sale_return')"
            f" AND {at} >= ? AND {at} < ?" + PHARMACY_OWNED + ")"
            " SELECT item_id, mo, -sum(qty_delta) units,"
            " count(DISTINCT CASE WHEN movement_type='sale' THEN ref_id END) events FROM w GROUP BY item_id, mo",
            (*month_args, *only, ctx.org_id, ctx.branch_id, since, until)):
        c = acc.setdefault(r["item_id"], {}).setdefault(r["mo"], [Fraction(0), 0])
        c[0] += int(r["units"])
        c[1] += int(r["events"])
    for (iid, mo), more in repack.sold_before(db, ctx, since, until, item_ids=None if item_id is None else [item_id],
                                              part=month_of, part_args=month_args, own_lots=PHARMACY_OWNED).items():
        acc[iid][mo][0] += more                              # sold before its pack was corrected: in today's units
    first = arch.get("first")
    for r in repack.uploaded_now(db, ctx.org_id, db.all(
            f"SELECT item_id, period_start, period_end, qty_base, created_at, {repack.ANY_SQL} corrected FROM consumption_history WHERE "
            + one.format("") + "org_id=? AND branch_id=?", (ctx.org_id, *only, ctx.org_id, ctx.branch_id))):
        mo = str(r["period_start"])[:7]
        if mo not in keep or str(r["period_end"])[:7] != mo:
            continue                                     # whole calendar months only (the upload is monthly)
        if first and str(r["period_end"]) >= first:
            continue                                     # the archive covers it: never both
        if cut and _local_day(cut) <= str(r["period_end"]):
            continue                                     # the program's own sales cover it
        c = acc.setdefault(r["item_id"], {}).setdefault(mo, [Fraction(0), 0])
        c[0] += r["qty_base"]
        c[1] += max(1, -(-r["qty_base"] // pack.get(r["item_id"], 1))) if r["qty_base"] > 0 else 0
    for gone, kept in merge_items.pairs(db, ctx.org_id).items():      # two cards made one: what the old card sold is the item's own demand
        if item_id == kept:
            old = monthly(db, ctx, months=months, today=today, item_id=gone)["items"].get(gone, {})
            per = {mo: [Fraction(c["units"]), c["events"]] for mo, c in old.items()}
            share = Fraction(pack[kept], (db.one("SELECT pack_size p FROM items WHERE id=? AND org_id=?", (gone, ctx.org_id))["p"] or 1))
        elif item_id is None:
            per, share = acc.pop(gone, {}), Fraction(pack[kept], pack[gone])
        else:
            continue
        for mo, c in per.items():
            k = acc.setdefault(kept, {}).setdefault(mo, [Fraction(0), 0])
            k[0] += c[0] * share
            k[1] += c[1]
    items = {iid: {mo: {"units": _whole(c[0]), "events": int(c[1])} for mo, c in per.items()} for iid, per in acc.items()}
    return {"months": ms, "items": items, "cutoff": cut, "archive_from": first, "estock_units": arch.get("units")}


def sold_on(db: Database, ctx: Context, months: int = 6) -> dict[str, int]:
    """{item: on how many invoices it was sold in the last `months`}, the old program's and this one's: which item comes first
    in a list a person works through. {} for whoever may not see the pharmacy's demand."""
    if not ctx.can("purchases.read"):
        return {}
    return {iid: sum(m["events"] for m in per.values()) for iid, per in monthly(db, ctx, months=months)["items"].items()}


def _one_item_archive(db: Database, ctx: Context, item_id: str, cut: str | None, lo: str) -> dict:
    """_archive_months() for one item, without reading the whole archive: a card is opened at the counter. The reader is
    _read_archive() itself, so an old sale line never counts one way on the card and another way in the plan. It is given
    the archive as if this item were alone in it: temporary copies of its rows, seen by this read-only connection only,
    under the names of the archive's own tables (a temporary name comes first)."""
    from ..dataimport import estock_archive
    from ..dataimport import estock_history as eh
    from ..dataimport.estock_units import SoldUnits
    item = db.one("SELECT * FROM items WHERE org_id=? AND id=?", (ctx.org_id, item_id))
    p = eh.archive_path(db)
    if not item or not p or estock_archive.owner_org(p) != ctx.org_id or not _archive_branch_ok(db, ctx):
        return {}
    with closing(estock_archive.open_for(p, ctx.org_id)) as con:
        con.row_factory = sqlite3.Row
        a = eh._Arch(con)
        lines = a.lines()                                  # which table holds the lines: asked while all are in sight
        a.lines = lambda: lines
        if not (a.has("Sales_header") and a.has(lines[0])):
            return {}
        key = (str(p), Path(p).stat().st_mtime)
        if key not in _reading:                            # all its lines say how it counts the units, not this item's: once
            _reading[key] = SoldUnits(a, only=set()).reading
        # the archive's own beginning, not this item's; only a month uploaded for the item needs it
        first = _begins(db, ctx, a, cut, lo) if db.one(
            "SELECT 1 FROM consumption_history WHERE org_id=? AND branch_id=? AND item_id=?",
            (ctx.org_id, ctx.branch_id, item_id)) else None

        def only(table: str, column: str, among: str) -> None:
            con.execute(f'CREATE TEMP TABLE "{table}" AS SELECT * FROM main."{table}" WHERE {column} IN (SELECT {among})'
                        ' ORDER BY rowid')                 # in the archive's own order
        # this item's ids in the old program, the way _read_archive() knows them: the move's own map, else the code
        con.execute("CREATE TEMP TABLE one_item (pid TEXT PRIMARY KEY)")
        if "map_items" in a.tables:
            con.execute('INSERT INTO one_item SELECT estock_id FROM "map_items" WHERE program_id=?', (item_id,))
        if item["code"] and a.has("Products"):
            con.execute(f'INSERT OR IGNORE INTO one_item SELECT trim({a.col("Products", "product_id")}) FROM "e_Products"'
                        f' WHERE trim({a.col("Products", "product_code")})=?', (str(item["code"]).strip(),))
        con.execute("INSERT OR IGNORE INTO one_item SELECT pid || '.0' FROM one_item")    # an id exported as a number
        if "map_items" in a.tables:
            only("map_items", "estock_id", "pid FROM one_item")
        for t in ("Products", lines[0], "Back_Sales_details"):
            if a.has(t):
                only(f"e_{t}", a.col(t, "product_id"), "pid FROM one_item")
        only("e_Sales_header", a.col("Sales_header", "sales_id"), f'{a.col(lines[0], "sales_id")} FROM temp."e_{lines[0]}"')
        con.execute("CREATE TEMP TABLE items (" + ", ".join(f'"{k}"' for k in item.keys()) + ")")
        con.execute("INSERT INTO items VALUES (" + ",".join("?" * len(item.keys())) + ")", tuple(item))
        sold = SoldUnits(a)                                # this item's own units and prices
        sold.reading = _reading[key]
        out = _read_archive(SimpleNamespace(all=a.rows), ctx, a, cut, lo, sold)
    return {"items": out.get("items", {}), "first": first}


def _local_day(local_iso: str) -> str:
    return local_iso[:10]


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
