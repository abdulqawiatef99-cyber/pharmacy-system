"""«الليستة والمقارنة»: each supplier's price list next to the others (owner 22/12/2026: «عاوزين نظبط الطلبيات بنظام
الليسته و المقارنة»).

What it adds to the purchases plan: the plan ranks suppliers on what we PAID them last; a list is what a supplier
offers NOW. A list (Excel or CSV) is read, its lines are tied to our items, and the comparison shows every supplier's
real discount for one item side by side with the best one marked, next to the last real purchase.

Read-only for money and stock: it never orders, never sends anything and never changes a price or a balance. What the
person picks goes to the plan's own order list (save_draft), and every step after that is the plan's.

Rules:
- one current list per supplier: a newer one replaces it; an older one is refused.
- the real discount counts a written «10+2» as free boxes (real_discount_bp, the plan's own rule). A bonus written any
  other way is shown as text and never counted.
- when the written discount and the written net price disagree, the lower discount is the one believed.
- a line is tied to an item by the program alone only when match_line() is sure (barcode, a name a person confirmed
  before for this supplier, or an exact name with the same strength, form and pack). Everything else waits for a person,
  and a confirmed name is remembered for the supplier's next list and invoice.
- never the best: a price of 0, a net price above the public price, an expiry under 3 months, a list older than the
  limit chosen on the screen, a discount above the owner's plausibility ceiling while that switch is on (N1) and above 90% always, a public
  price far from ours (_far).
Off until the owner turns it on (new purchase behaviour ships off, OWNER_RULES §6). Discounts need costs.read (#402).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from fractions import Fraction

from ..catalog import matching
from ..catalog.normalize import normalize_barcode, normalize_text
from ..core import audit
from ..core.clock import local_today
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from ..purchasing.importers import files
from ..purchasing.importers.table import _header_field, _SYN
from ..purchasing.model import (normalize_percent_column, parse_decimal, parse_file_expiry, parse_percent, parse_qty_bonus,
                                pct_to_bp, to_piasters)
from . import purchase_plan as pp
from .smart_order import real_discount_bp

SWITCH_KEY = "supplier_lists"
FIELDS = ("raw_name", "raw_barcode", "raw_code", "public_price", "discount_pct", "unit_net_price", "bonus_qty",
          "expiry_date")
MAX_ROWS = 30000                # a full warehouse catalogue is some 10,000 to 15,000 lines
MAX_PRICE = 100_000_000         # piasters: 1,000,000 EGP a box is a slip, not a price
KEEP_LISTS = 3                  # the lines of a supplier's older lists are dropped; the list's own row stays
MATCH_STEP = 150                # lines matched per request: the cashier's own searches run between two steps
AGES = (7, 14, 30, 60)
AGE_DEFAULT = 14                # an estimate: how often each supplier renews his list is not known yet
NEAR_DAYS = 90                  # the same three months the purchase invoice warns at
PAGE, PAGE_MAX = 200, 500
SCOPES = ("needed", "order", "all")
AFTER_DISCOUNT = ("بعد الخصم", "after discount")      # normalized headers that are a net price whatever else they say
OFFICIAL = ("الصيدلي", "pharmac")
SURE_SLIP_BP = 9000             # over 90% is a slip even while the owner's own ceiling is off
AGREE_BP = 50                   # a written net price and a written discount this close (0.5%) are one price, rounded
REVIEW = ("suggested", "unmatched", "auto", "confirmed", "none")


# ------------------------------------------------------------------ the switch and the rights
def enabled(db: Database, org_id: str) -> bool:
    return pp._setting(db, org_id, SWITCH_KEY, {}).get("enabled") is True


def set_enabled(db: Database, ctx: Context, on) -> dict:
    ctx.require("settings.manage")
    if not ctx.is_owner:
        raise Forbidden(msg("suplist.switch_owner_only"), code="owner_only")
    if not isinstance(on, bool):
        raise ValidationFailed(msg("suplist.switch_invalid"), code="switch_invalid")
    with db.transaction():
        before = enabled(db, ctx.org_id)
        pp._put_setting(db, ctx.org_id, SWITCH_KEY, {"enabled": on})
        if before != on:
            audit.record(db, ctx, "settings.supplier_lists", "organization", ctx.org_id,
                         before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


def _open(db: Database, ctx: Context, *, write: bool = False) -> None:
    ctx.require("purchases.read")
    ctx.require("costs.read")
    if write:
        ctx.require("purchases.create")
    if not enabled(db, ctx.org_id):
        raise Conflict(msg("suplist.switched_off"), code="switched_off")


def _supplier(db: Database, ctx: Context, supplier_id) -> dict:
    s = db.one("SELECT id, name, is_active FROM suppliers WHERE id=? AND org_id=?",
               (str(supplier_id or ""), ctx.org_id))
    if not s:
        raise NotFound(msg("suplist.supplier_missing"))
    if not s["is_active"]:
        raise ValidationFailed(msg("suplist.supplier_stopped"))
    return dict(s)


def _list(db: Database, ctx: Context, list_id) -> dict:
    r = db.one("SELECT * FROM supplier_lists WHERE id=? AND org_id=? AND status='current'",
               (str(list_id or ""), ctx.org_id))
    if not r:
        raise NotFound(msg("suplist.list_missing"))
    return dict(r)


# ------------------------------------------------------------------ reading a file
def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):         # Excel keeps a code or a barcode as 622123.0
        v = int(v)
    return " ".join(str(v).split())


def _columns_of(row: list) -> dict[int, str]:
    """{column: field} of a header row: exact names first, so «خصم إضافي» never takes the place of «خصم»."""
    texts = [normalize_text(_text(v)) for v in row]
    out: dict[int, str] = {}
    for exact in (True, False):
        for j, t in enumerate(texts):
            if j in out or not t:
                continue
            f = "unit_net_price" if any(w in t for w in AFTER_DISCOUNT) else _SYN.get(t) if exact else _header_field(t)
            if f in FIELDS and f not in out.values():
                out[j] = f
    if "discount_pct" in out.values():
        # «سعر الصيدلي» next to a discount is the official price before it, not what we would pay: left out, and the
        # person can still choose it on the screen
        out = {j: f for j, f in out.items() if f != "unit_net_price" or not any(w in texts[j] for w in OFFICIAL)}
    return out


def _find_header(rows: list[list]) -> tuple[int, dict[int, str]] | None:
    best = None
    for i, row in enumerate(rows[:40]):
        cols = _columns_of(row)
        fields = set(cols.values())
        if "raw_name" in fields and fields & {"discount_pct", "unit_net_price"} and (
                best is None or len(cols) > len(best[1])):
            best = (i, cols)
    return best


def _spread_header(rows: list[list]) -> tuple[int, dict[int, str], list] | None:
    """The headings of a printed report saved as Excel: on two to four rows one under the other, and some of them a column or two beside what they name
    («سعر الصيدلي», under it «سعر جمهور», under both «اسم الصنف»). Asked only when no single row is the header; a row that holds a number is no heading.
    Answers the last of these rows, the columns, and the headings as one row, each over its own column."""
    best = None
    for i in range(min(len(rows), 40)):
        for k in (2, 3, 4):
            part = rows[i:i + k]
            if len(part) < k or any(_text(c) and parse_decimal(c) is not None for r in part for c in r):
                break
            header = [" ".join(t for r in part if j < len(r) and (t := _text(r[j]))) for j in range(max(map(len, part)))]
            cols, known = _columns_of(header), sum(1 for t in header if t and _header_field(normalize_text(t)))
            fields = set(cols.values())
            if "raw_name" in fields and fields & {"discount_pct", "unit_net_price"} and (best is None or (known, -k) > best[0]):
                best = ((known, -k), i + k - 1, cols, header)
    if best is None:
        return None
    _rank, at, cols, header = best
    number = lambda c: bool(_text(c)) and parse_decimal(c) is not None                                      # noqa: E731
    body = [r for r in rows[at + 1:at + 201] if sum(map(number, r)) > 1]                                     # the lines, and not the names of the stores between them

    def filled(j: int, name: bool) -> int:
        return sum(1 for r in body if j < len(r) and _text(r[j]) and number(r[j]) != name)
    for j, f in sorted(cols.items()):
        beside = [n for n in (j - 1, j + 1, j - 2, j + 2) if n >= 0 and n not in cols and not (n < len(header) and header[n])]
        n = max(beside, key=lambda n: filled(n, f == "raw_name"), default=j)
        if not filled(j, f == "raw_name") and filled(n, f == "raw_name"):
            header += [""] * (n + 1 - len(header))
            header[n], header[j] = header[j], ""
            cols[n] = cols.pop(j)
    return at, cols, header


def _grid(data: bytes, file_name: str) -> list[tuple[str, list[list]]]:
    if not data:
        raise ValidationFailed(msg("suplist.file_empty"))
    kind, _mime = files.sniff(data, file_name)
    if kind == "excel":
        sheets = files.read_excel_sheets(data)
    elif kind == "csv":
        sheets = [("", [r for r in files.read_csv(data) if any(str(c).strip() for c in r)])]
    else:
        raise ValidationFailed(msg("suplist.file_kind"), code="unsupported_file")
    sheets = [(t, r) for t, r in sheets if r]
    if not sheets:
        raise ValidationFailed(msg("suplist.file_empty"))
    return sheets


def _mapping(raw, width: int) -> dict[int, str]:
    """The person's own choice of columns: {"0": "raw_name", ...}. Each field once, a name and a price or a discount."""
    if not isinstance(raw, dict):
        raise ValidationFailed(msg("suplist.columns_invalid"))
    out: dict[int, str] = {}
    for k, f in raw.items():
        if not f:
            continue
        if not str(k).isdigit() or int(k) >= width or f not in FIELDS or f in out.values():
            raise ValidationFailed(msg("suplist.columns_invalid"))
        out[int(k)] = f
    return out


def _header_key(row: list) -> list[str]:
    return [normalize_text(_text(v)) for v in row]


def _remembered(db: Database, ctx: Context, supplier_id: str, header: list) -> dict[int, str] | None:
    """The columns a person approved on this supplier's last list, when this file has the same header."""
    r = db.one("SELECT columns FROM supplier_lists WHERE org_id=? AND supplier_id=? ORDER BY created_at DESC, rowid DESC"
               " LIMIT 1", (ctx.org_id, supplier_id))
    try:
        v = json.loads(r["columns"]) if r else {}
        if v.get("header") == _header_key(header):
            return _mapping(v.get("map"), len(header))
    except (TypeError, ValueError, AttributeError, ValidationFailed):
        pass
    return None


def _piasters(v) -> int | None:
    """A price cell in piasters; a number past any price (1e30 in a damaged cell) is held at one step over the limit,
    so it is refused as a price instead of stopping the whole file."""
    d = parse_decimal(v)
    return None if d is None else to_piasters(d) if abs(d) <= MAX_PRICE else MAX_PRICE + 1


def _line(cells: dict, disc) -> dict | None:
    """One line of the list, or None when it is no offer (a title, a letter heading, an empty price)."""
    name = _text(cells.get("raw_name"))[:200]
    norm = normalize_text(name)
    if not norm or not any(ch.isalpha() for ch in norm):
        return None
    public, net = _piasters(cells.get("public_price")), _piasters(cells.get("unit_net_price"))
    shown = pct_to_bp(disc)
    if shown is None and net is None:
        return None
    qty, bonus, note, split = 0, 0, None, False
    raw_bonus = _text(cells.get("bonus_qty"))
    if raw_bonus and raw_bonus not in ("0", "-", "—"):
        offer = parse_qty_bonus(raw_bonus)
        if offer and offer[1] <= offer[0]:   # more free than paid is no offer anyone makes: shown, not counted
            qty, bonus = offer
        else:
            note = raw_bonus[:40]              # «2» or «هدية»: two free for how many is not written, so not counted
    problem = None
    if public is not None and not 0 < public <= MAX_PRICE:      # written and impossible, unlike not written at all
        problem, public = "price", None
    if net is not None and not 0 <= net <= MAX_PRICE:
        problem, net = "price", None
    if net == 0 or shown == 10000:
        problem = "zero_price"
    elif problem is None and public and net is not None and net > public:
        problem = "above_public"
    if public:
        from_net = real_discount_bp(public, net, 1, 0, None) if net is not None else None
        if from_net is None or shown is None:
            flat = shown if from_net is None else from_net
        elif abs(from_net - shown) <= AGREE_BP:
            flat = shown
        else:                                           # they disagree: the lower one is believed, and counted
            flat, split = min(from_net, shown), True
        if flat is not None and (net is None or split):       # the net price that goes with it
            net = public - pp._half_up(Fraction(public * flat, 10000))
    else:
        flat = shown
    real = None if flat is None else real_discount_bp(None, None, qty or 1, bonus, flat)
    expiry, _precision = parse_file_expiry(cells.get("expiry_date"))
    code = _text(cells.get("raw_barcode"))
    return {"raw_name": name, "name_norm": norm, "raw_code": _text(cells.get("raw_code"))[:60] or None,
            "raw_barcode": normalize_barcode(code), "public_price": public, "net_price": net, "shown_bp": shown,
            "real_bp": real, "offer_qty": qty, "offer_bonus": bonus, "offer_note": note, "expiry_date": expiry,
            "problem": problem, "split": split}


def _parse(db: Database, ctx: Context, supplier_id: str, data: bytes, file_name: str, *, mapping=None,
           sheet: str | None = None) -> dict:
    sheets = _grid(data, file_name)
    rows = next((r for t, r in sheets if t == sheet), None) if sheet else sheets[0][1]
    if rows is None:
        raise ValidationFailed(msg("suplist.sheet_missing"))
    found, spread = _find_header(rows), None
    # no header row found: the person names the columns, and the first row counts as a line like the others
    at, cols = found if found else (-1, _columns_of(rows[0]))
    header, source = rows[max(at, 0)], "read" if found else "none"
    if not found and (spread := _spread_header(rows)):
        (at, cols, header), source = spread, "read"
    if mapping is not None:
        cols, source = _mapping(mapping, max(len(r) for r in rows[:200])), "chosen"
    elif (kept := _remembered(db, ctx, supplier_id, header)) is not None:
        cols, source = kept, "remembered"
    if len(rows) - at - 1 > MAX_ROWS:
        raise ValidationFailed(msg("suplist.too_many_rows", limit=MAX_ROWS))
    fields = set(cols.values())
    ready = "raw_name" in fields and bool(fields & {"discount_pct", "unit_net_price"})
    lines: list[dict] = []
    skipped = 0
    if ready:
        body = [{f: (r[j] if j < len(r) else None) for j, f in cols.items()} for r in rows[at + 1:]]
        raw = [b.get("discount_pct") for b in body]
        signed = any("%" in str(v) or "٪" in str(v) for v in raw if v is not None)
        discs = [parse_percent(v) for v in raw]          # over 100 or unreadable is no discount, never a guess
        if not signed:
            discs, _converted = normalize_percent_column(discs)       # a column of 0.25 is a column of 25%
        for b, d in zip(body, discs, strict=True):
            ln = _line(b, d)
            if ln is None:
                skipped += any(_text(v) for v in b.values())
            else:
                lines.append(ln)
    texts = _header_key(header)
    return {"lines": lines, "skipped": skipped, "columns": cols, "source": source, "ready": ready, "header": header,
            "discount_columns": sum(1 for t in texts if _header_field(t) == "discount_pct"),
            "sheets": [t for t, _ in sheets if t], "sheet": sheet or sheets[0][0],
            # under such headings the first rows are the names of the branch and the store: five lines of the list itself
            "sample": [[_text(c)[:60] for c in r] for r in ([r for r in rows[at + 1:] if all(j < len(r) and _text(r[j]) for j in spread[1])] if spread else rows[at + 1:])[:5]]}


def read_file(db: Database, ctx: Context, *, supplier_id, data: bytes, file_name: str, mapping=None,
              sheet=None) -> dict:
    """What the file says, before anything is kept: the columns found, five rows, and how many lines carry a price."""
    _open(db, ctx, write=True)
    sup = _supplier(db, ctx, supplier_id)
    p = _parse(db, ctx, sup["id"], data, file_name, mapping=mapping, sheet=sheet)
    return {"ready": p["ready"], "columns": {str(j): f for j, f in sorted(p["columns"].items())}, "source": p["source"],
            "header": [_text(h)[:60] for h in p["header"]], "sample": p["sample"], "sheets": p["sheets"],
            "sheet": p["sheet"], "lines": len(p["lines"]), "skipped": p["skipped"],
            "problems": sum(1 for x in p["lines"] if x["problem"]), "split": sum(1 for x in p["lines"] if x["split"]),
            "discount_columns": p["discount_columns"],
            "first": p["lines"][:5]}


def save(db: Database, ctx: Context, *, supplier_id, data: bytes, file_name: str, list_date: str, mapping=None,
         sheet=None, today: date | None = None) -> dict:
    """Keep the list as this supplier's current one. The same file for the same day again answers the list already
    kept. Lines a person said are not ours stay so on the next list; everything else is matched in match_next()."""
    _open(db, ctx, write=True)
    sup = _supplier(db, ctx, supplier_id)
    today = today or local_today()
    try:
        day = date.fromisoformat(str(list_date or ""))
    except ValueError:
        raise ValidationFailed(msg("suplist.date_invalid")) from None
    if day > today:
        raise ValidationFailed(msg("suplist.date_future"))
    p = _parse(db, ctx, sup["id"], data, file_name, mapping=mapping, sheet=sheet)
    if not p["ready"]:
        raise ValidationFailed(msg("suplist.columns_needed"))
    if not p["lines"]:
        raise ValidationFailed(msg("suplist.no_lines"))
    columns = {"header": _header_key(p["header"]), "map": {str(j): f for j, f in sorted(p["columns"].items())}}
    sha = hashlib.sha256(data + f"|{p['sheet']}|{json.dumps(columns['map'])}".encode()).hexdigest()
    lid = new_id()
    with db.transaction():
        old = db.one("SELECT id, list_date, file_sha256 FROM supplier_lists WHERE org_id=? AND supplier_id=?"
                     " AND status='current'", (ctx.org_id, sup["id"]))
        if old and old["file_sha256"] == sha and old["list_date"] == day.isoformat():
            return {"id": old["id"], "already_saved": True, "lines": len(p["lines"])}
        if old and old["list_date"] > day.isoformat():
            raise Conflict(msg("suplist.newer_exists", date=_dmy(old["list_date"])), code="newer_list")
        not_ours = {r["name_norm"] for r in db.all(
            "SELECT DISTINCT name_norm FROM supplier_list_lines WHERE org_id=? AND list_id=? AND match_status='none'",
            (ctx.org_id, old["id"]))} if old else set()
        db.execute("UPDATE supplier_lists SET status='replaced' WHERE org_id=? AND supplier_id=? AND status='current'",
                   (ctx.org_id, sup["id"]))
        db.execute("INSERT INTO supplier_lists (id, org_id, supplier_id, list_date, file_name, file_sha256, columns,"
                   " line_count, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                   (lid, ctx.org_id, sup["id"], day.isoformat(), str(file_name or "")[:200], sha,
                    json.dumps(columns, ensure_ascii=False), len(p["lines"]), ctx.user_id))
        for n, x in enumerate(p["lines"], 1):
            db.execute("INSERT INTO supplier_list_lines (id, org_id, list_id, line_no, raw_name, name_norm, raw_code,"
                       " raw_barcode, public_price, net_price, shown_bp, real_bp, offer_qty, offer_bonus, offer_note,"
                       " expiry_date, problem, match_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (new_id(), ctx.org_id, lid, n, x["raw_name"], x["name_norm"], x["raw_code"], x["raw_barcode"],
                        x["public_price"], x["net_price"], x["shown_bp"], x["real_bp"], x["offer_qty"],
                        x["offer_bonus"], x["offer_note"], x["expiry_date"], x["problem"],
                        "none" if x["name_norm"] in not_ours else "new"))
        db.execute("DELETE FROM supplier_list_lines WHERE org_id=? AND list_id IN (SELECT id FROM supplier_lists"
                   " WHERE org_id=? AND supplier_id=? ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
                   (ctx.org_id, ctx.org_id, sup["id"], KEEP_LISTS))
        audit.record(db, ctx, "supplier_list.save", "supplier_list", lid,
                     before={"list_id": old["id"], "list_date": old["list_date"]} if old else None,
                     after={"supplier_id": sup["id"], "list_date": day.isoformat(), "lines": len(p["lines"])})
    return {"id": lid, "already_saved": False, "lines": len(p["lines"])}


def remove(db: Database, ctx: Context, list_id) -> dict:
    """Take a supplier's list out of the comparison (a wrong file). Its record and lines stay."""
    _open(db, ctx, write=True)
    with db.transaction():
        lst = _list(db, ctx, list_id)
        db.execute("UPDATE supplier_lists SET status='removed' WHERE id=? AND org_id=?", (lst["id"], ctx.org_id))
        audit.record(db, ctx, "supplier_list.remove", "supplier_list", lst["id"],
                     before={"supplier_id": lst["supplier_id"], "list_date": lst["list_date"]}, after=None)
    return {"ok": True}


# ------------------------------------------------------------------ tying lines to items
def match_next(db: Database, ctx: Context, list_id, *, limit: int = MATCH_STEP) -> dict:
    """The next `limit` lines nobody looked at yet. The screen asks again until none is left: a list of 10,000 lines
    never holds the cashier's searches for its whole length, and closing the page loses nothing."""
    _open(db, ctx, write=True)
    lst = _list(db, ctx, list_id)
    rows = db.all("SELECT id, raw_name, name_norm, raw_code, raw_barcode FROM supplier_list_lines WHERE org_id=?"
                  " AND list_id=? AND match_status='new' ORDER BY line_no LIMIT ?",
                  (ctx.org_id, lst["id"], max(1, min(limit, 500))))
    # what a person confirmed for this supplier comes before a barcode or a code: a wrong barcode in the supplier's
    # file, corrected once, must not come back with his next list
    said = {a["alias_norm"]: a["item_id"] for a in db.all(
        "SELECT a.alias_norm, a.item_id FROM item_aliases a JOIN items i ON i.id=a.item_id WHERE a.org_id=?"
        " AND a.supplier_key=? AND a.source='manual' AND i.status='active' AND a.alias_norm IN"
        " (SELECT value FROM json_each(?))",
        (ctx.org_id, lst["supplier_id"], json.dumps([r["name_norm"] for r in rows])))}
    done = []
    for r in rows:
        if r["name_norm"] in said:
            done.append(("auto", "alias", 1.0, said[r["name_norm"]], r["id"], ctx.org_id))
            continue
        m = matching.match_line(db, ctx.org_id, raw_name=r["raw_name"], raw_code=r["raw_code"],
                                raw_barcode=r["raw_barcode"], supplier_id=lst["supplier_id"])
        done.append((m.status, m.method, m.score, m.item_id, r["id"], ctx.org_id))
    with db.transaction():
        for x in done:                       # still 'new': a person may have decided the line in between
            db.execute("UPDATE supplier_list_lines SET match_status=?, match_method=?, match_score=?, item_id=?"
                       " WHERE id=? AND org_id=? AND match_status='new'", x)
    return {"matched": len(done), **_counts(db, ctx, lst["id"])}


def _counts(db: Database, ctx: Context, list_id: str) -> dict:
    n = {r["s"]: r["n"] for r in db.all("SELECT match_status s, count(*) n FROM supplier_list_lines WHERE org_id=?"
                                        " AND list_id=? GROUP BY match_status", (ctx.org_id, list_id))}
    return {"left": n.get("new", 0), "tied": n.get("auto", 0) + n.get("confirmed", 0),
            "suggested": n.get("suggested", 0), "unmatched": n.get("unmatched", 0), "none": n.get("none", 0)}


def _dmy(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"


def overview(db: Database, ctx: Context, *, today: date | None = None) -> dict:
    """The switch and each supplier's current list. Answers while the switch is off, so the screen can say so."""
    ctx.require("purchases.read")
    ctx.require("costs.read")
    on = enabled(db, ctx.org_id)
    out = {"enabled": on, "can_switch": bool(ctx.is_owner and ctx.can("settings.manage")),
           "can_edit": ctx.can("purchases.create"), "ages": list(AGES), "age_default": AGE_DEFAULT, "lists": []}
    if not on:
        return out
    day = today or local_today()
    out["suppliers"] = [dict(r) for r in db.all("SELECT id, name FROM suppliers WHERE org_id=? AND is_active=1"
                                                " ORDER BY name", (ctx.org_id,))]
    for r in db.all("SELECT l.id, l.supplier_id, s.name supplier, l.list_date, l.file_name, l.line_count, l.created_at"
                    " FROM supplier_lists l JOIN suppliers s ON s.id=l.supplier_id WHERE l.org_id=?"
                    " AND l.status='current' ORDER BY s.name", (ctx.org_id,)):
        out["lists"].append({**dict(r), "age_days": (day - date.fromisoformat(r["list_date"])).days,
                             **_counts(db, ctx, r["id"])})
    return out


def lines(db: Database, ctx: Context, list_id, *, state: str = "suggested", offset: int = 0, limit: int = 30,
          q: str = "") -> dict:
    """The lines of a list in one state, with the closest items for the ones a person must decide."""
    _open(db, ctx)
    lst = _list(db, ctx, list_id)
    if state not in REVIEW:
        raise ValidationFailed(msg("suplist.state_invalid"))
    where, args = "x.org_id=? AND x.list_id=? AND x.match_status=?", [ctx.org_id, lst["id"], state]
    if (t := normalize_text(q)):
        where += " AND instr(x.name_norm, ?) > 0"
        args.append(t)
    total = db.one(f"SELECT count(*) n FROM supplier_list_lines x WHERE {where}", args)["n"]
    # the surest guess first: the quickest to confirm, and the ones worth a look at the end
    rows = [dict(r) for r in db.all(
        "SELECT x.id, x.line_no, x.raw_name, x.raw_code, x.raw_barcode, x.public_price, x.real_bp, x.problem,"
        " x.match_status, x.match_method, x.item_id, coalesce(i.name_en, i.name_ar) label, i.public_price item_price"
        f" FROM supplier_list_lines x LEFT JOIN items i ON i.id=x.item_id WHERE {where}"
        " ORDER BY x.match_score DESC, x.line_no LIMIT ? OFFSET ?",
        (*args, max(1, min(limit, 100)), max(0, offset)))]
    ids = set()
    for r in rows:
        if state in ("suggested", "unmatched"):
            m = matching.match_line(db, ctx.org_id, raw_name=r["raw_name"], raw_code=r["raw_code"],
                                    raw_barcode=r["raw_barcode"], supplier_id=lst["supplier_id"])
            r["candidates"] = [{"item_id": c.item_id, "label": c.label, "score": round(c.score, 2)}
                               for c in m.candidates]
            ids |= {c.item_id for c in m.candidates}
        ids |= {r["item_id"]} - {None}
    hidden = pp._hidden_of(db, ctx, ids)
    price = {r["id"]: r["public_price"] for r in db.all(
        "SELECT id, public_price FROM items WHERE org_id=? AND id IN (SELECT value FROM json_each(?))",
        (ctx.org_id, json.dumps(sorted(ids))))}
    for r in rows:
        if "candidates" in r:
            r["candidates"] = [{**c, "public_price": price.get(c["item_id"])} for c in r["candidates"]
                               if c["item_id"] not in hidden]
        if r["item_id"] in hidden:
            r["label"], r["item_price"] = pp.HIDDEN_LABEL, None
    return {"list": {"id": lst["id"], "supplier_id": lst["supplier_id"], "list_date": lst["list_date"]},
            "rows": rows, "total": total, **_counts(db, ctx, lst["id"])}


def decide(db: Database, ctx: Context, list_id, line_id, *, item_id=None, none: bool = False) -> dict:
    """A person says which item a line is, or that it is nothing we sell. The name is remembered for this supplier
    (the plan's remember_name, so his next list and his next invoice know it) and every line of this list with the
    same name follows."""
    _open(db, ctx, write=True)
    if bool(item_id) == bool(none):
        raise ValidationFailed(msg("suplist.pick_item"))
    with db.transaction():
        lst = _list(db, ctx, list_id)
        ln = db.one("SELECT * FROM supplier_list_lines WHERE id=? AND list_id=? AND org_id=?",
                    (str(line_id or ""), lst["id"], ctx.org_id))
        if not ln:
            raise NotFound(msg("suplist.line_missing"))
        if none:
            state, method, iid = "none", None, None
        else:
            iid = str(item_id)
            if (not db.one("SELECT 1 FROM items WHERE id=? AND org_id=? AND status='active'", (iid, ctx.org_id))
                    or pp._hidden_of(db, ctx, [iid])):
                raise NotFound(msg("purchase.item_missing"))
            pp.remember_name(db, ctx, lst["supplier_id"], iid, ln["raw_name"])
            state, method = "confirmed", "manual"
        n = db.execute("UPDATE supplier_list_lines SET match_status=?, match_method=?, item_id=? WHERE org_id=?"
                       " AND list_id=? AND name_norm=?", (state, method, iid, ctx.org_id, lst["id"],
                                                          ln["name_norm"])).rowcount
        audit.record(db, ctx, "supplier_list.match", "supplier_list", lst["id"],
                     before={"status": ln["match_status"], "item_id": ln["item_id"]},
                     after={"status": state, "item_id": iid, "name": ln["raw_name"], "lines": n})
    return {"lines": n, **_counts(db, ctx, lst["id"])}


# ------------------------------------------------------------------ the comparison
def _box(ln) -> int | None:
    """The price of one delivered box in piasters, the free boxes spread over it (shown only, never added up)."""
    if ln["net_price"] is None:
        return None
    q = ln["offer_qty"] or 1
    return pp._half_up(Fraction(ln["net_price"] * q, q + ln["offer_bonus"]))


def _far(listed: int | None, ours: int | None) -> bool:
    """The list's public price is over 1.5 times ours, or under two thirds of it: another pack or another item, not a
    price that went up. The discounts of two such boxes cannot be compared."""
    return bool(listed and ours) and (listed * 2 > ours * 3 or listed * 3 < ours * 2)


def _why_not(ln, *, old: bool, near: str, ceiling: int | None) -> str | None:
    """Why this price is shown and never recommended; None = it can be the best."""
    if ln["problem"]:
        return ln["problem"]
    if ln["real_bp"] is None:
        return "no_discount"
    if ln["real_bp"] > (SURE_SLIP_BP if ceiling is None else min(ceiling, SURE_SLIP_BP)):
        return "implausible"
    if _far(ln["public_price"], ln["item_price"]):
        return "price_far"
    if ln["expiry_date"] and ln["expiry_date"] < near:
        return "near_expiry"
    return "old_list" if old else None


def compare(db: Database, ctx: Context, *, scope: str = "needed", period: int = pp.PERIOD_DEFAULT,
            max_age: int = AGE_DEFAULT, q: str = "", offset: int = 0, limit: int = PAGE,
            today: date | None = None) -> dict:
    """One row per item: every supplier's current offer, the best one, and the best REAL discount we last bought at.

    needed = what the purchases plan says is short (its quantities, its rules); order = what is already on the order
    list; all = every item any current list offers. An item no list offers stays on the first two, with no best."""
    _open(db, ctx)
    if scope not in SCOPES or period not in pp.PERIODS or max_age not in AGES:
        raise ValidationFailed(msg("suplist.compare_invalid"))
    day = today or local_today()
    near = (day + timedelta(days=NEAR_DAYS)).isoformat()
    lists = [dict(r) for r in db.all(
        "SELECT l.id, l.supplier_id, s.name supplier, l.list_date FROM supplier_lists l JOIN suppliers s"
        " ON s.id=l.supplier_id WHERE l.org_id=? AND l.status='current' AND s.is_active=1 ORDER BY s.name",
        (ctx.org_id,))]
    for x in lists:
        x["age_days"] = (day - date.fromisoformat(x["list_date"])).days
        x["old"] = x["age_days"] > max_age
        x.update(_counts(db, ctx, x["id"]))
    by_list = {x["id"]: x for x in lists}

    draft = pp._draft_of(db, ctx.org_id, ctx.branch_id).get("lines")
    draft = draft if isinstance(draft, dict) else {}
    qty: dict[str, int] = {}
    last: dict[str, dict] = {}
    order: list[str] | None = None
    if scope == "needed":
        plan = pp.plan(db, ctx, today=today)
        order = []
        for r in plan["rows"]:
            if r["qty"][str(period)] > 0 or r["asked"]:
                order.append(r["item_id"])
                qty[r["item_id"]] = r["qty"][str(period)]
                if r["best"] and r["best"]["discount_bp"] is not None:
                    last[r["item_id"]] = {"supplier_id": r["best"]["supplier_id"], "supplier": r["best"]["supplier"],
                                          "bp": r["best"]["discount_bp"], "date": r["best"]["date"]}
    elif scope == "order":
        order = list(draft)
    for iid, ln in draft.items():
        if isinstance(ln, dict) and ln.get("packs"):
            qty[iid] = int(ln["packs"])

    ceiling = pp.discount_ceiling(db, ctx.org_id)
    offers: dict[str, dict[str, dict]] = {}
    for ln in db.all("SELECT x.*, i.public_price item_price FROM supplier_list_lines x JOIN supplier_lists l"
                     " ON l.id=x.list_id JOIN items i ON i.id=x.item_id WHERE x.org_id=?"
                     " AND l.org_id=? AND l.status='current' AND x.match_status IN ('auto','confirmed')"
                     " ORDER BY x.line_no", (ctx.org_id, ctx.org_id)):
        lst = by_list.get(ln["list_id"])
        if lst is None:                              # a stopped supplier
            continue
        o = {"line_id": ln["id"], "name": ln["raw_name"], "bp": ln["real_bp"], "shown_bp": ln["shown_bp"],
             "box": _box(ln), "public_price": ln["public_price"], "expiry_date": ln["expiry_date"],
             "offer": f"{ln['offer_qty']}+{ln['offer_bonus']}" if ln["offer_bonus"] else None, "note": ln["offer_note"],
             "why_not": _why_not(ln, old=lst["old"], near=near, ceiling=ceiling), "more": 0}
        side = offers.setdefault(ln["item_id"], {})
        had = side.get(lst["supplier_id"])
        if had is None:
            side[lst["supplier_id"]] = o
        else:                                        # the same item twice on one list: the better offer stands for it
            side[lst["supplier_id"]] = {**min(had, o, key=_rank), "more": had["more"] + 1}

    ids = order if order is not None else list(offers)
    hidden = pp._hidden_of(db, ctx, ids)
    items = {r["id"]: r for r in db.all(
        "SELECT id, code, coalesce(name_en, name_ar) label, name_en, name_ar, public_price FROM items WHERE org_id=?"
        " AND status='active' AND id IN (SELECT value FROM json_each(?))", (ctx.org_id, json.dumps(ids)))}
    ids = [i for i in ids if i in items and i not in hidden]
    if order is None:
        ids.sort(key=lambda i: (items[i]["label"] or "", i))
    if (t := normalize_text(q)):
        ids = [i for i in ids if t in normalize_text(f"{items[i]['name_en'] or ''} {items[i]['name_ar'] or ''}"
                                                     f" {items[i]['code'] or ''}")]
    names = {x["supplier_id"]: x["supplier"] for x in lists}
    rows, wins = [], {}
    for iid in ids:
        side = offers.get(iid, {})
        good = sorted(((_rank(o), names[s], s) for s, o in side.items() if not o["why_not"]))
        best = good[0][2] if good else None
        if best:
            wins[best] = wins.get(best, 0) + 1
        bought = last.get(iid)
        if bought and best and bought["bp"] <= side[best]["bp"]:
            bought = None                            # the list is at least as good: nothing to say about the past
        rows.append({"item_id": iid, "code": items[iid]["code"], "label": items[iid]["label"],
                     "public_price": items[iid]["public_price"], "packs": qty.get(iid) or 1,
                     "in_order": (draft.get(iid) or {}).get("supplier_id") or "" if iid in draft else None,
                     "offers": side, "best": best, "better_bought": bought})
    limit, offset = max(1, min(int(limit), PAGE_MAX)), max(0, int(offset))
    return {"lists": [{**x, "best_for": wins.get(x["supplier_id"], 0)} for x in lists], "total": len(rows),
            "with_offer": sum(1 for r in rows if r["best"]), "offset": offset, "rows": rows[offset:offset + limit]}


def _rank(o: dict) -> tuple:
    """Usable first, then the highest real discount, then the cheaper box."""
    return (bool(o["why_not"]), -(o["bp"] if o["bp"] is not None else -1),
            o["box"] if o["box"] is not None else 1 << 60)
