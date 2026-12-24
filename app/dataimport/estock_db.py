"""Full move from the E-Stock SQL Server database (F91), from the CSV export of estock-db-read.bat.

Runs on the pharmacy PC only; real data never leaves it. Steps (each one atomic, resumable by its
import_runs row): items -> suppliers -> customers -> opening stock -> owner-confirmed balance
adjustments; the history goes to a separate read-only archive (estock_archive.py).

Nothing is decided silently. Every value E-Stock holds that cannot be true (negative cost, broken unit
conversions, a fraction of a piaster in a balance, ...) is a data-quality row: E-Stock value and what was
done with it. A value that cannot be moved without a person's decision is a *blocking* row, and the
reconciliation fails while any is left.

Rules (each recorded in the report):
- pack size = units of the smallest unit E-Stock defines for the item (product_unit1_3 when unit 3 is
  set, else product_unit1_2 when unit 2 is set, else 1), both read as "per unit 1" (the column names);
  the stock fractions must fit it (E-Stock drift up to 0.15 unit is rounded and listed), else the item
  needs a decision in --packs;
- the live stock table (Product_Amount or Branches_Product_Amount, per branch) is the one whose rows
  E-Stock touched after the latest sales; when that is not clear the run stops and asks for
  --stock-source, it never picks one;
- a negative stock row (E-Stock sold more than it had of that expiry) is netted against the item's other
  rows, earliest expiry first, so the item total stays E-Stock's; an item whose total is negative starts at 0;
- balances: customer_current_money (+ = the customer owes us) and vendor_current_money (+ = we owe the
  supplier) are the opening balances; with --confirm the owner's confirmed amount wins and the
  difference is an opening *adjustment* ledger row, never a payment or an expense.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from ..catalog import matching, service as catalog
from ..catalog.normalize import normalize_text
from ..core import audit
from ..core.errors import Conflict, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from ..inventory import service as inventory
from ..purchasing.model import printed_month

SOURCE = "estock_db"
COST_Q = Decimal("0.000001")
DRIFT = Decimal("0.15")          # E-Stock rounding drift on split items, in base units (as estock_job)
NOISE = Decimal("0.000001")      # float noise of the export (G17), in base units
HALF_PIASTER = Decimal("0.005")
MAX_REAL_LIMIT = Decimal("1000000")       # a credit limit above 1,000,000 EGP is not a real limit
NO_LIMIT = 999999999999900                # E-Stock's own "no limit" figure (9,999,999,999,999 EGP) in piastres
BARCODE_COLS = ("product_int_code", "product_int_code1", "product_int_code2", "product_int_code3",
                "product_int_code4")
STOCK_TABLES = ("Product_Amount", "Branches_Product_Amount")
HISTORY_TABLES = ("Sales_header", "Branches_sales_details", "Back_sales_header", "Back_Sales_details",
                  "Purchase_header", "Purchase_details", "Branches_purchase_details", "Gedo_customers",
                  "Gedo_Vendors", "Shortcoming", "Cash_disk_close")
DEFAULT_STORE = "الصيدلية"
# History rows with values no pharmacy can have (a read taken while E-Stock writes, 19/11 15:34): quarantined
# in the archive (q_<table>), never planned, summed, returned or reported as money.
# (Shortcoming is not checked: E-Stock keeps barcodes in its product_id, listed for the owner as they are)
SANITY_TABLES = tuple(t for t in HISTORY_TABLES if t != "Shortcoming") + ("Sales_details", "Gedo_Financial")
ID_MAX = Decimal(2) ** 53                      # beyond this an id is not a counter any more
# history tables whose rows have an id: an exact second copy of a row is set apart (q_<table>) with this reason, so
# every reader of the archive sees the row once (Codex on #385); E-Stock's own copy is kept there as it was
HISTORY_KEYS = {"sales_details": ("sales_id", "details_id"), "sales_header": ("sales_id",),
                "gedo_financial": ("gf_id",), "gedo_customers": ("gc_id",), "gedo_vendors": ("gv_id",)}
COPY_REASON = "نسخة مكررة بالظبط من سطر تاني بنفس الرقم"
# one id with different rows: none of them is known to be the right one, so all are set apart (kept for review),
# out of every report, claim and return (Codex on #385)
CONFLICT_REASON = "رقم مكرر ببيانات مختلفة"
QTY_MAX = Decimal(1_000_000)                   # units or packs on one line
MONEY_MAX = Decimal(1_000_000_000)             # pounds on one line or one invoice
_MONEY_WORDS = ("price", "money", "total", "disc", "cash", "net", "value", "for_me", "for_him", "balance")


def _has_rule(col: str) -> bool:
    c = col.strip().lower()
    return (c.endswith("_date") or c == "date" or c == "id" or c.endswith("_id") or c in ("amount", "back_amount",
            "sale_unit_change") or c.endswith("_amount") or any(w in c for w in _MONEY_WORDS))


def implausible(col: str, raw: str) -> str | None:
    """Why this cell is impossible, or None. Only clear impossibilities: a value that merely looks odd is
    left to the planner's own checks."""
    v = (raw or "").strip()
    if not v:
        return None
    c = col.strip().lower()
    if c.endswith("_date") or c == "date":
        year = v[:4]
        if not year.isdigit():
            return None
        lo, hi = (1899, 2200) if c.startswith("exp") else (1900, 2100)
        return None if lo <= int(year) <= hi else f"{c}={v[:10]}"
    d = dec(v)
    if d is None:
        return None
    if c == "id" or c.endswith("_id"):
        return None if (d == d.to_integral_value() and -1 <= d <= ID_MAX) else f"{c}={v}"
    if c in ("amount", "back_amount", "sale_unit_change") or c.endswith("_amount"):
        return None if abs(d) <= QTY_MAX else f"{c}={v}"
    if any(w in c for w in _MONEY_WORDS):
        return None if abs(d) <= MONEY_MAX else f"{c}={v}"
    return None


def _inside(folder: Path, rel: str) -> Path:
    """The file a manifest row names must stay inside its own run folder (review full-2026-12-04 M-128): the
    manifest is written by the reader but read back as data, so a `file` of `..\\..\\something.csv` or an
    absolute path must not make the import read anything outside the export."""
    root = folder.resolve()
    path = (root / rel.replace("\\", "/")).resolve()
    if path != root and root not in path.parents:
        raise ExportError(f"ملف في التصدير خارج مجلد القراية: {rel}")
    return path


class ExportError(ValidationFailed):
    pass


class ManifestError(ExportError):
    """manifest.csv not in the reader's shape (another reader version). The message names no path or data,
    so the rehearsal screen can show it as is."""


MANIFEST_COLUMNS = ("table", "file")


# ---------------------------------------------------------------- reading the export
csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


FINISHED = ("PASS", "PARTIAL")                      # RESULT of a read that ran to its end


# A driver's message is not ours to predict: a SQL client can print the connection string, password included,
# and the screen sits at the counter while the log line goes to support. Only the value disappears (M-065).
# A quoted value is swallowed whole (.NET quotes one that holds ; or ") and an unquoted one runs to the next
# semicolon or quote, spaces included: the value with a space inside is emitted unquoted (review of M-065 v4).
MASK_SECRETS = re.compile(r"(?i)\b(password|pwd)\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^;'\"]*)")


def mask_secrets(text: str | None) -> str:
    """The reader's own words with any password value in them replaced by ***: the sentence stays useful, the
    secret does not travel. summary.txt keeps the raw line - it is the reader's own file, not ours to rewrite."""
    return MASK_SECRETS.sub(r"\1=***", text or "")


def read_summary(run: Path) -> dict:
    """What estock-db-read.ps1 says about one run (summary.txt): its result, the reader's own reason for a
    failed read, whether it was a retry of another run or a partial read (-Only), and the tables it could not
    read ("db.schema.table", lower case; a table whose counts alone failed is still exported and is not
    listed)."""
    out = {"name": run.name, "result": None, "retry_of": None, "only": False, "failed": [], "reason": ""}
    f = run / "summary.txt"
    if not f.is_file():
        return out
    in_list = False
    in_reason = False
    for line in f.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if line.startswith("retry of run "):
            out["retry_of"] = line[len("retry of run "):].split(":", 1)[0].strip()
        elif line.startswith("only: "):
            out["only"] = True
        if line.startswith("RESULT: "):
            out["result"] = line[8:].split(" ", 1)[0]
            in_list = line.startswith("RESULT: PARTIAL")
            in_reason = out["result"] == "FAIL"
            if in_reason:                     # the reader's own words for a failed read (M-065)
                out["reason"] = line[8:][4:].lstrip(" -\u2013\u2014:")
            continue
        if in_reason:                         # a PowerShell message that wrapped over several lines
            if not line.strip():
                in_reason = False
            else:
                out["reason"] = (out["reason"] + " " + line.strip()).strip()
                continue
        if not in_list:
            continue
        if not line.startswith("   "):
            in_list = False
            continue
        e = line.strip()
        if " / " not in e:
            continue                              # an instance that could not sign in
        e = e.split(" / ", 1)[1]
        if e.endswith(" (stats)"):
            continue
        out["failed"].append(e.lower())           # "db.schema.table", or "db (why)" for a whole database
    out["reason"] = mask_secrets(out["reason"])   # masked where it is read, so every consumer gets masked text
    return out


def resolve_runs(root: Path) -> tuple[list[Path], list[str]]:
    """The newest full read under estock-db-read/ and the retry runs made for it (estock-db-read-one.bat),
    oldest first, and the tables still not read after them all."""
    runs = sorted((d for d in Path(root).iterdir() if d.is_dir() and (d / "summary.txt").is_file()),
                  key=lambda d: d.name)
    info = {d.name: read_summary(d) for d in runs}
    # a read that failed or never wrote its RESULT line is not a complete read (#345): never the base
    full = [d for d in runs if not info[d.name]["retry_of"] and not info[d.name]["only"]
            and info[d.name]["result"] in FINISHED and (d / "tables" / "manifest.csv").is_file()]
    if not full:
        raise ExportError(f"مفيش قراية كاملة لإي ستوك في {root}: شغّل estock-db-read.bat الأول")
    base = full[-1]
    chain, names = [base], {base.name}
    for d in runs:
        if d.name > base.name and info[d.name]["retry_of"] in names:
            names.add(d.name)
            if info[d.name]["result"] in FINISHED:       # a failed retry is ancestry only, never an input
                chain.append(d)
    missing = set(info[base.name]["failed"])
    for d in chain[1:]:
        man = d / "tables" / "manifest.csv"
        if man.is_file():
            with open(man, encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    r = {k.strip().lower(): (v or "").strip() for k, v in r.items()}
                    missing.discard(f"{r.get('database', '')}.{r.get('schema', '')}.{r.get('table', '')}".lower())
    # a retry that exported nothing has a summary and no manifest: kept for the ancestry, not as an input (#345)
    dirs = [d if (d / "manifest.csv").is_file() else d / "tables" for d in chain]
    return [d for d in dirs if (d / "manifest.csv").is_file()], sorted(missing)


class DatabaseChoice(ValidationFailed):
    """More than one SQL Server database looks like E-Stock and none could be picked (review f10). Not an
    ExportError on purpose: the move screen shows this reason as is (not «إي ستوك مش شغال») and lets the owner
    choose; details["databases"] lists the choices as {"name": "instance/database", "products", "sales"}
    (row counts; -1 when the reader could not count them)."""


def database_choice(listed: list[dict], database: str | None = None) -> DatabaseChoice:
    """The same reason from the reader's discovery (estock_move) and from an export with several databases."""
    n = lambda v: "؟" if v is None or v < 0 else str(v)
    return DatabaseChoice(
        ("قاعدة إي ستوك اللي اتختارت (%s) مش لاقيينها. " % database if database else
         "اتلاقى أكتر من قاعدة بيانات فيها جداول إي ستوك ومش واضح أنهي واحدة الشغالة. ")
        + "القواعد اللي اتلاقت: " + "، ".join(f"{x['name']} (أصناف {n(x['products'])}، فواتير بيع {n(x['sales'])})"
                                             for x in listed)
        + ". اختار قاعدة إي ستوك الشغالة.",
        code="estock_database_choice", details={"databases": listed})


def _table_rows(manifest_rows: list[dict], tables: tuple[str, ...]) -> int:
    """Rows of these tables in one database, as the reader counted them in manifest.csv (0 when not counted)."""
    latest: dict[str, dict] = {}                 # a table read again in a retry run counts once, its latest read
    for r in manifest_rows:
        key = r.get("table", "").lower()
        if key in tables and (key not in latest or r.get("_n", 0) > latest[key].get("_n", 0)):
            latest[key] = r
    return sum(int(r["rows"]) for r in latest.values() if r.get("rows", "").isdigit())


class Row(Mapping):
    """One exported row, read only: the file's own list of cells plus the table's shared column index, so a
    table is held once (a dict per row cost ~2 KB at E-Stock's width: 700 MB at its full size, 19/11 scale run).
    Behaves as the dict it replaced: r.get("col"), r["col"], "col" in r, dict(r), r.items()."""
    __slots__ = ("_i", "_v")

    def __init__(self, index: dict[str, int], values: list[str]):
        self._i, self._v = index, values

    def __getitem__(self, k: str) -> str:
        i = self._i[k]
        if i >= len(self._v):                  # a short line: the missing cells are absent, as zip() left them
            raise KeyError(k)
        return self._v[i]

    def __iter__(self):
        n = len(self._v)
        return (k for k, i in self._i.items() if i < n)

    def __len__(self) -> int:
        n = len(self._v)
        return sum(1 for i in self._i.values() if i < n)

    def __repr__(self) -> str:
        return f"Row({dict(self)!r})"


def _latest_table_row(manifest_rows: list[dict], table: str) -> dict | None:
    """The latest read of this table in the manifest (a retry run replaces the first read, as _table_rows
    counts it), or None when the reader never wrote a row for it."""
    latest = None
    for r in manifest_rows:
        if r.get("table", "").lower() == table and (latest is None or r.get("_n", 0) > latest.get("_n", 0)):
            latest = r
    return latest


def _table_rows_or_unknown(manifest_rows: list[dict], tables: tuple[str, ...]) -> int:
    """_table_rows, but -1 when the count is unknown: the table has no manifest row, or its latest read has
    no count — shown to the owner as «؟», never treated as 0 (night-0312 review, item 5)."""
    for t in tables:
        r = _latest_table_row(manifest_rows, t)
        if r is None or not r.get("rows", "").isdigit():
            return -1
    return _table_rows(manifest_rows, tables)


class Export:
    """manifest.csv + one CSV per table (estock-db-read.ps1): UTF-8 with BOM, a header row, every cell
    text; NULL is empty, dates are SQL Server style 126, byte[] is b64:...

    `folder` is one read (the folder with tables/manifest.csv), or estock-db-read/ itself: then the newest
    full read is taken together with the retry runs made for it, a table read again replacing the first copy;
    tables still not read are in `missing` (and block the move)."""

    def __init__(self, folder: Path, database: str | None = None):
        folder = Path(folder)
        unfinished = None
        cands = [folder / "manifest.csv", folder / "tables" / "manifest.csv"]
        man = next((p for p in cands if p.is_file()), None)
        if man:
            dirs = [man.parent]
            run = man.parent.parent if man.parent.name == "tables" else man.parent
            sm = read_summary(run)
            missing = sm["failed"]
            if (run / "summary.txt").is_file() and sm["result"] not in FINISHED:
                unfinished = f"{run.name} (القراية مخلصتش: {sm['result'] or 'من غير نتيجة'})"   # a whole read (#345)
        elif folder.is_dir() and any((d / "summary.txt").is_file() for d in folder.iterdir() if d.is_dir()):
            dirs, missing = resolve_runs(folder)
        else:
            raise ExportError(f"manifest.csv مش موجود في {folder} (ولا في tables جواه)")
        self.runs = [(d.parent.name if d.name == "tables" else d.name) for d in dirs]
        self.tables_dir = dirs[0]
        rows = []
        for n, d in enumerate(dirs):
            with open(d / "manifest.csv", encoding="utf-8-sig", newline="") as f:
                rd = csv.DictReader(f)
                head = [(k or "").strip().lower() for k in rd.fieldnames or []]
                lack = [c for c in MANIFEST_COLUMNS if c not in head]
                if lack:
                    raise ManifestError("ملف manifest.csv من قارئ إي ستوك ناقص فيه عمود " + " و".join(lack)
                                        + ": نسخة القارئ غالبًا مختلفة عن البرنامج.")
                for r in rd:
                    if None in r:
                        raise ManifestError(f"السطر {rd.line_num} في manifest.csv فيه خانات أكتر من العناوين:"
                                            " نسخة القارئ غالبًا مختلفة عن البرنامج.")
                    r = {k.strip().lower(): (v or "").strip() for k, v in r.items()}
                    r["_dir"], r["_n"] = d, n
                    rows.append(r)
        groups: dict[tuple, list] = defaultdict(list)
        for r in rows:
            groups[(r.get("instance", ""), r.get("database", ""))].append(r)
        want = (database or "stock").lower()
        pick = [g for g in groups if want in (g[1].lower(), f"{g[0]}/{g[1]}".lower())]
        found = [g for g, t in groups.items() if any(x.get("table", "").lower() == "products" for x in t)]
        if not pick and not database:
            pick = found
            # review f10: several databases with E-Stock's tables (a test copy, an old year): the only one with
            # sales is the live one; with sales in two or more (or none) the owner chooses
            sold = [g for g in pick if _table_rows(groups[g], ("sales_header",))]
            # night-0312 review, item 5: a database whose Sales_header the reader could not read (no manifest
            # row, or a count it could not take) may be the live one; it is never ruled out silently — the
            # owner chooses. The same rule the reader itself follows ($unknown in estock-db-read.ps1).
            unread = []
            for g in pick:
                r = _latest_table_row(groups[g], "sales_header")   # latest read wins, as _table_rows counts
                if r is None or not r.get("rows", "").isdigit():
                    unread.append(g)
            if len(pick) > 1 and len(sold) == 1 and not unread:
                pick = sold
        if len(pick) != 1 and (database or len(found) > 1):
            listed = [{"name": f"{i}/{d}", "products": _table_rows(groups[(i, d)], ("products",)),
                       "sales": _table_rows_or_unknown(groups[(i, d)], ("sales_header",))}
                      for i, d in (found or groups)]
            raise database_choice(listed, database)
        if len(pick) != 1:
            raise ExportError("مش واضح أنهي قاعدة بيانات هي إي ستوك: "
                              + ", ".join(f"{i}/{d}" for i, d in groups) + " (استخدم --database)")
        self.instance, self.database = pick[0]
        self.tables: dict[str, dict] = {}
        # the dbo copy first; among runs, the latest read of a table wins (a retry replaces the first try)
        for r in sorted(groups[pick[0]], key=lambda r: (r.get("schema", "").lower() != "dbo", -r["_n"])):
            key = r["table"].lower()
            if key in self.tables:
                continue
            self.tables[key] = {"name": r["table"], "schema": r.get("schema", ""),
                                "rows": int(r["rows"]) if r.get("rows", "").isdigit() else None,
                                "path": _inside(r["_dir"], r["file"])}
        db = self.database.lower()
        self.missing = [m for m in missing if m.split(".", 1)[0].split(" (", 1)[0] == db]
        if unfinished:
            self.missing.append(unfinished)
        self._cache: dict[str, list[dict]] = {}
        self._quarantine: dict[str, dict[int, str]] = {}
        self._raw: dict[str, tuple[list[str], list[list[str]]]] = {}
        self._digest: dict[Path, bytes] = {}   # one read per table file however many fingerprints use it

    def has(self, name: str) -> bool:
        return name.lower() in self.tables

    def raw(self, name: str) -> tuple[list[str], list[list[str]]]:
        """Header + rows exactly as in the file (for the archive)."""
        key = name.lower()
        if key not in self._raw:
            t = self.tables.get(key)
            if not t:
                raise ExportError(f"الجدول {name} مش في التصدير")
            if not t["path"].is_file():
                raise ExportError(f"ملف الجدول {name} مش موجود: {t['path']}")
            with open(t["path"], encoding="utf-8-sig", newline="") as f:
                rd = csv.reader(f)
                head = next(rd, [])
                # most cells repeat ("0", "1", "0.0000", a date, a store id): one shared copy of each short value
                same: dict[str, str] = {}
                keep = same.setdefault
                self._raw[key] = (head, [[keep(v, v) if len(v) < 24 else v for v in r] for r in rd])
        return self._raw[key]

    def quarantined(self, name: str) -> dict[int, str]:
        """{row index: why} for the rows of a history table with impossible values (see implausible())."""
        key = name.lower()
        if key not in self._quarantine:
            out: dict[int, str] = {}
            if key in self.tables and key in {t.lower() for t in SANITY_TABLES}:
                head, data = self.raw(name)
                cols = [(i, h) for i, h in enumerate(head) if _has_rule(h)]     # once per table, not per cell
                for n, r in enumerate(data):
                    why = [w for w in (implausible(h, r[i]) for i, h in cols if i < len(r)) if w]
                    if why:
                        out[n] = "؛ ".join(why)
                low = [h.strip().lower() for h in head]
                kc = HISTORY_KEYS.get(key)
                if kc and all(c in low for c in kc):
                    at = [low.index(c) for c in kc]
                    seen: dict[tuple, list] = {}
                    for n, r in enumerate(data):
                        if n in out:
                            continue
                        k = tuple(ident(r[i]) if i < len(r) else "" for i in at)
                        if all(k):
                            seen.setdefault(k, []).append(n)
                    for ns in seen.values():
                        if len(ns) < 2:
                            continue
                        distinct = {tuple(data[n]) for n in ns}
                        if len(distinct) > 1:
                            for n in ns:
                                out[n] = CONFLICT_REASON
                        else:
                            for n in ns[1:]:
                                out[n] = COPY_REASON
            self._quarantine[key] = out
        return self._quarantine[key]

    def quarantined_ids(self, name: str, col: str) -> tuple[set[str], bool]:
        """The ids in `col` of a table's quarantined rows, and whether any of them is unreadable."""
        q = self.quarantined(name)
        if not q:
            return set(), False
        head, data = self.raw(name)
        low = [h.strip().lower() for h in head]
        if col not in low:
            return set(), True
        i = low.index(col)
        ids, unknown = set(), False
        for n in q:
            v = data[n][i] if i < len(data[n]) else ""
            if implausible(col, v) or not v.strip():
                unknown = True
            else:
                ids.add(ident(v))
        return ids, unknown

    def rows(self, name: str) -> list[dict]:
        """Rows as dicts with lower-case column names (E-Stock mixes PV_id / pv_id); a history row with
        impossible values is left out (it stays in the archive's quarantine table)."""
        key = name.lower()
        if key not in self._cache:
            if key not in self.tables:
                self._cache[key] = []
            else:
                head, data = self.raw(name)
                index: dict[str, int] = {}
                for i, h in enumerate(head):
                    index[h.strip().lower()] = i               # a repeated name: the last one, as dict(zip()) did
                q = self.quarantined(name)
                self._cache[key] = [Row(index, r) for n, r in enumerate(data) if n not in q]
        return self._cache[key]

    def sha(self, *names: str) -> str:
        h = hashlib.sha256()
        for n in names:
            t = self.tables.get(n.lower())
            h.update(n.lower().encode())
            if t and t["path"].is_file():
                if t["path"] not in self._digest:
                    self._digest[t["path"]] = file_sha256(t["path"])
                h.update(self._digest[t["path"]])
        return h.hexdigest()

    def source_sha(self) -> str:
        return self.sha(*sorted(t["name"] for t in self.tables.values()))


def file_sha256(path: Path, chunk: int = 1024 ** 2) -> bytes:
    """sha256(path.read_bytes()).digest(), read in chunks: a table file of hundreds of MB never sits in memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.digest()


def dec(v) -> Decimal | None:
    s = str(v or "").strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def piasters(d: Decimal) -> int:
    """Rounded to the piaster: only for comparisons and for values listed in data-quality as rounded."""
    return int((d * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def exact_piasters(d: Decimal) -> int | None:
    """Money that is posted must already be whole piasters: 120.005 is None (a person decides), never 12001."""
    q = d * 100
    return int(q) if q == q.to_integral_value() else None


def iso_day(v) -> str | None:
    s = str(v or "").strip()[:10]
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


_TRUE = {"1", "true", "t", "y", "yes", "نعم"}
_FALSE = {"0", "false", "f", "n", "no", "لا", ""}


def flag(v) -> bool | None:
    s = str(v or "").strip().lower()
    return True if s in _TRUE else False if s in _FALSE else None


def party_flags(r: dict) -> dict:
    """E-Stock's raw active / deleted values of a Customer or Vendor row, kept in the import row only. The owner
    (21/11 20:59): E-Stock has no stopped, cancelled or deleted customer or supplier, and none was ever deleted. The
    old rule made a party inactive whenever `active` was empty, NULL or missing (flag() reads those as False) or
    `deleted` was '1' (normal on live rows), so live customers were hidden. A party never takes a state from them."""
    return {"active": r.get("active"), "deleted": r.get("deleted")}


def product_inactive(r: dict) -> bool:
    """Products: on the pharmacy's live E-Stock (launch day 21/11) `deleted` is '1' on 30,269 of the 30,508 rows
    with active='1', so deleted='1' does NOT mean deleted. (active, deleted) counts: (1,1)=30269, (0,1)=225,
    (0,0)=14. Rule (manager 21/11): inactive = active is '0' OR deleted is '0'; anything else stays active."""
    def no(v) -> bool:                           # an empty cell is unknown, not '0'
        return str(v or "").strip() != "" and flag(v) is False
    return no(r.get("active")) or no(r.get("deleted"))


def ident(v) -> str:
    """E-Stock ids are decimal(18,0): '123' and '123.0' are the same id."""
    s = str(v or "").strip()
    d = dec(s)
    return str(int(d)) if d is not None and d == d.to_integral_value() else s


def egp(d: Decimal | int | None) -> str:
    return "" if d is None else str(Decimal(d).quantize(Decimal("0.01"), ROUND_HALF_UP))


# ---------------------------------------------------------------- the plan (no database)
@dataclass
class Plan:
    items: list[dict] = field(default_factory=list)
    stock: list[dict] = field(default_factory=list)
    suppliers: list[dict] = field(default_factory=list)
    customers: list[dict] = field(default_factory=list)
    dq: list[dict] = field(default_factory=list)
    per_item: dict = field(default_factory=dict)      # product_id -> raw / listed / planned totals
    stock_source: dict = field(default_factory=dict)
    parked: list = field(default_factory=list)
    confirm_rows: dict = field(default_factory=dict)
    employees: list = field(default_factory=list)
    hospital: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)

    def issue(self, table, eid, code, fld, value, action, *, value_egp=None, block=False, kind="fixed"):
        self.dq.append({"table": table, "estock_id": eid, "code": code, "field": fld, "estock_value": str(value),
                        "action": action, "value_egp": egp(value_egp) if value_egp is not None else "",
                        "severity": "block" if block else kind})

    @property
    def blocking(self) -> list[dict]:
        return [d for d in self.dq if d["severity"] == "block"]


CLASS_MEANINGS = {"cash": "كاش", "credit": "آجل", "consignment": "تحت التصريف"}
CLASS_WORDS = {"cash": "cash", "كاش": "cash", "نقدي": "cash", "credit": "credit", "آجل": "credit", "اجل": "credit",
               "consignment": "consignment", "تحت التصريف": "consignment"}
# what the program does with each answer (manager 20/11 00:25: plain words, before the owner chooses)
CLASS_EFFECT = {
    "cash": "كاش = اتدفعت وقتها: الفواتير تاريخ في الأرشيف بس، ومفيش رصيد مورد ولا مخزون بيتغيّر.",
    "credit": "آجل = على حساب المورد: رصيد المورد اللي بيتنقل هو رصيده في إي ستوك (فيه الفواتير دي)، والفواتير تاريخ في الأرشيف.",
    "consignment": ("تحت التصريف = بضاعة المورد عندك لحد ما تتباع: البرنامج لسه مابيفرّقهاش عن بضاعتك، فرصيدها بيتنقل في"
                    " مخزونك زي إي ستوك ورصيد المورد زي إي ستوك؛ واتعلّمت كده في التقرير."),
}


# owner 20/11 00:50: E-Stock's purchase screen offers كاش / آجل / تحت التصريف in that order (2,941 / 55 / 1 fit)
OWNER_CLASSES = {"1": "cash", "2": "credit", "3": "consignment"}


def decision_json(path: Path | None) -> Path | None:
    """The decision file holding the class answers: packs.json itself, or the packs.json next to a chosen
    packs.xlsx (the bat passes the workbook when both exist; Codex #384)."""
    if not path:
        return None
    path = Path(path)
    j = path if path.suffix.lower() == ".json" else path.with_suffix(".json")
    return j if j.exists() else None


def read_classes(path: Path | None) -> dict[str, str]:
    """The owner's answers for Purchase_header.class, in the same decision file as the packs:
    packs.json = {"packs": {"<code>": n}, "classes": {"1": "كاش", "2": "آجل", "3": "تحت التصريف"}}."""
    path = decision_json(path)
    if not path:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for k, v in (raw.get("classes") or {}).items() if isinstance(raw, dict) else ():
        meaning = CLASS_WORDS.get(str(v or "").strip().lower()) or CLASS_WORDS.get(str(v or "").strip())
        if not meaning:
            raise ValidationFailed(f"معنى غير معروف لنوع فواتير الشراء {k}: {v} (كاش أو آجل أو تحت التصريف)")
        out[str(k).strip()] = meaning
    return out


def read_duplicates(path: Path | None) -> dict[str, int]:
    """The owner's choice for a stock number E-Stock holds twice with different cells (manager 20/11 15:15),
    in the same decision file: packs.json = {"duplicates": {"<pa_id>": 1 | 2}} (the row, as numbered in the report)."""
    path = decision_json(path)
    if not path:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for k, v in (raw.get("duplicates") or {}).items() if isinstance(raw, dict) else ():
        try:
            n = int(str(v).strip())
        except ValueError:
            n = 0
        if n < 1:
            raise ValidationFailed(f"اختيار مش مفهوم للتشغيلة المكررة {k}: {v} (رقم السطر: 1 أو 2)")
        out[ident(k)] = n
    return out


def build_plan(ex: Export, *, packs: dict[str, int] | None = None, stock_source: str | None = None,
               stores: list[str] | None = None, confirm: dict | None = None, round_piastres: bool = True,
               classes: dict[str, str] | None = None, duplicates: dict[str, int] | None = None) -> Plan:
    p = Plan(confirm_rows=(confirm or {}).get("rows", {}), rules={"stores": stores or [DEFAULT_STORE], "stock_source": stock_source, "round_piastres": round_piastres,
                    "classes": dict(classes or {}), "duplicates": dict(duplicates or {}),
                    "packs_overrides": len(packs or {}), "confirm_rows": len((confirm or {}).get("rows", {}))})
    for t in ("Products", "Customer", "Vendor"):
        if not ex.has(t):
            raise ExportError(f"الجدول {t} مش في التصدير؛ شغّل estock-db-read.bat تاني")
    for m in ex.missing:        # a table E-Stock did not give: the move would not be complete
        p.issue("export", "", "", "table not read", m,
                "الجدول ماتقراش من إي ستوك: estock-db-import.bat بيعيد قرايته لوحده (أو estock-db-read-one.bat)",
                block=True)
    _plan_items(ex, p, packs or {})
    _plan_stock(ex, p, stock_source, stores or [DEFAULT_STORE])
    _settle_cancelled_items(p)
    _plan_parties(ex, p, confirm or {})
    _plan_last_activity(ex, p)
    _plan_history_checks(ex, p)
    _plan_money_info(ex, p)
    _plan_quarantine(ex, p)
    _plan_snapshot(ex, p)
    return p


def _plan_items(ex: Export, p: Plan, packs: dict[str, int]) -> None:
    companies = {ident(r.get("company_id")): (r.get("co_name_ar") or r.get("co_name_en") or "").strip()
                 for r in ex.rows("Companys")}
    prods = sorted(ex.rows("Products"), key=lambda r: (dec(r.get("product_id")) or 0))
    units = {ident(r.get("unit_id")): (r.get("unit_name_ar") or r.get("unit_name_en") or "").strip()
             for r in ex.rows("Product_units")}
    groups = {ident(r.get("group_id")): (r.get("group_name_ar") or r.get("group_name_en") or "").strip()
              for r in ex.rows("Product_groups")}
    real_codes = defaultdict(list)
    for r in prods:
        c = (r.get("product_code") or "").strip()
        if c:
            real_codes[c].append(ident(r.get("product_id")))
    taken_bc: dict[str, str] = {}
    used_codes: set[str] = set()
    for r in prods:
        pid = ident(r.get("product_id"))
        code = (r.get("product_code") or "").strip()
        if not code or len(real_codes[code]) > 1 and real_codes[code][0] != pid:
            new = f"E{pid}"
            while new in real_codes or new in used_codes:
                new += "x"
            p.issue("Products", pid, code, "product_code", code or "(فاضي)",
                    f"{'كود مكرر' if code else 'من غير كود'}: الكود في البرنامج {new}")
            code = new
        used_codes.add(code)
        name_en = (r.get("product_name_en") or "").strip() or None
        name_ar = (r.get("product_name_ar") or "").strip() or None
        if not name_en and not name_ar:
            name_ar = f"صنف بدون اسم {code}"
            p.issue("Products", pid, code, "product_name", "(فاضي)", f"الاسم في البرنامج: {name_ar}")
        it = {"product_id": pid, "code": code, "name_en": name_en, "name_ar": name_ar,
              "active_ingredient": (r.get("product_scientific_name") or "").strip() or None,
              "manufacturer": companies.get(ident(r.get("company_id"))) or None, "barcodes": []}
        drug = flag(r.get("product_drug"))
        if drug is None:
            p.issue("Products", pid, code, "product_drug", r.get("product_drug"), "دواء/غير دواء: غير معروف",
                    kind="info")
        it["is_drug"] = None if drug is None else int(drug)
        it["inactive"] = product_inactive(r)
        price = dec(r.get("sell_price"))
        if price is None or price <= 0:
            p.issue("Products", pid, code, "sell_price", r.get("sell_price") or "(فاضي)",
                    "سعر الجمهور اتساب فاضي (يتحدد من شاشة الصنف أو أول فاتورة شراء)", kind="info" if price == 0 else "fixed")
            it["public_price"] = None
            if price is not None and price < 0:
                it["impossible_price"] = str(price)
        elif piasters(price) > catalog.PRICE_MAX:
            p.issue("Products", pid, code, "sell_price", r.get("sell_price"),
                    "سعر الجمهور أكبر من 1,000,000 جنيه: اتساب فاضي والصنف ورصيده اتنقلوا", kind="fixed")
            it["public_price"] = None
            it["impossible_price"] = str(price)
        else:
            it["public_price"] = piasters(price)
            if exact_piasters(price) is None:
                p.issue("Products", pid, code, "sell_price", r.get("sell_price"),
                        f"كسر قرش في السعر: اتقرّب لـ {egp(Decimal(it['public_price']) / 100)}"
                        f" (الفرق {Decimal(it['public_price']) / 100 - price})", value_egp=Decimal(it['public_price']) / 100 - price)
        for col in ("product_disc1", "product_disc2"):
            d = dec(r.get(col))
            if d is not None and not 0 <= d <= 100:
                p.issue("Products", pid, code, col, r.get(col), "خصم مستحيل: ما اتنقلش (البرنامج مابينقلش خصم الصنف)")
        for col in ("buy_price", "unit2_sell_price", "unit3_sell_price", "sell_clause", "unit2_sell_price_clause",
                    "unit3_sell_price_clause"):
            d = dec(r.get(col))
            if d is not None and d < 0:
                p.issue("Products", pid, code, col, r.get(col), "قيمة بالسالب: ما اتنقلتش (التكلفة من جدول الرصيد)")
        for col in BARCODE_COLS:
            raw = (r.get(col) or "").strip()
            if not raw:
                continue
            bc = raw[:-2] if raw.endswith(".0") else raw
            if not bc.isdigit() or not 6 <= len(bc) <= 14:
                p.issue("Products", pid, code, col, raw, "مش باركود (لازم 6 لـ 14 رقم): ما اتضافش")
                continue
            if bc in taken_bc:
                if taken_bc[bc] != pid:
                    p.issue("Products", pid, code, col, raw, f"الباركود متسجل لصنف تاني (E-Stock {taken_bc[bc]}): اتساب للأول")
                continue
            taken_bc[bc] = pid
            it["barcodes"].append(bc)
        first = len(p.dq)
        it["pack_size"], it["pack_unknown"] = _pack_of(r, p, pid, code)
        # the person's pack decision first: the unit names below follow the decided pack (#345 review)
        if code in packs:
            for d in p.dq[first:]:          # the person's decision settles the broken conversion
                if d["severity"] == "block":
                    d["severity"], d["action"] = "fixed", d["action"] + f" ← اتحدد من ملف القرار: {packs[code]}"
            if packs[code] != it["pack_size"] or it["pack_unknown"]:
                p.issue("Products", pid, code, "pack_size", it["pack_size"],
                        f"عدد الوحدات من ملف القرار: {packs[code]}", kind="fixed")
            it["pack_size"], it["pack_unknown"], it["pack_decided"] = packs[code], False, True
        # what the program has a column for, and the rest kept per item (item-extras.csv + the import row)
        u1, u2, u3 = (units.get(ident(r.get(f"product_unit{n}")), "") for n in (1, 2, 3))
        small = u3 if it["pack_size"] > 1 and dec(r.get("product_unit1_3")) == it["pack_size"] else \
            u2 if it["pack_size"] > 1 else u1
        if u1 and any(ch.isalpha() for ch in u1):       # a unit named "6" is not a name (listed with the masters)
            it["pack_unit_name"] = u1[:30]
        if small and any(ch.isalpha() for ch in small):
            it["base_unit_name"] = small[:30]
        it["has_expire"] = flag(r.get("product_has_expire")) if (r.get("product_has_expire") or "").strip() else None
        it["extras"] = {k: v for k, v in {
            "notes": (r.get("notes") or "").strip(), "has_expire": r.get("product_has_expire"),
            "fast_code": (r.get("product_fast_code") or "").strip(),
            "group": groups.get(ident(r.get("group_id")), ident(r.get("group_id"))),
            "buy_number": r.get("product_buy_number"), "big_number": r.get("product_big_number"),
            "small_number": r.get("product_small_number"),
            "units": " / ".join(f"{n}={x}" for n, x in (("1", u1), ("2", u2), ("3", u3)) if x),
            "unit1_2": r.get("product_unit1_2"), "unit1_3": r.get("product_unit1_3"),
            "sale_unit": r.get("product_sale_unit"), "unit1_sale": r.get("product_unit1_sale"),
            "unit2_sell_price": r.get("unit2_sell_price"), "unit3_sell_price": r.get("unit3_sell_price"),
            "sell_clause": r.get("sell_clause"), "unit2_sell_price_clause": r.get("unit2_sell_price_clause"),
            "unit3_sell_price_clause": r.get("unit3_sell_price_clause"),
            "allow_disc": r.get("product_allow_disc"), "max_disc": r.get("product_max_disc"),
            "disc1": r.get("product_disc1"), "disc2": r.get("product_disc2"), "minus": r.get("product_minus"),
            "made": r.get("product_made"), "site_id": r.get("site_id"), "pd_id": r.get("pd_id"),
            "print_barcode": r.get("product_print_barcode"), "no_print_name": r.get("no_print_name"),
            "amount_zero": r.get("amount_zero")}.items() if v not in (None, "", "0", "0.0000")}
        p.items.append(it)


def _pack_of(r: dict, p: Plan, pid: str, code: str) -> tuple[int, bool]:
    factors = {}
    for n in ("2", "3"):
        unit = ident(r.get(f"product_unit{n}"))
        raw = r.get(f"product_unit1_{n}")
        f = dec(raw)
        if unit in ("", "0") and (f is None or f in (0, 1)):
            continue
        if f is None or f < 1 or f != f.to_integral_value():
            p.issue("Products", pid, code, f"product_unit1_{n}", raw or "(فاضي)",
                    "معامل الوحدة مش رقم صحيح موجب: عدد الوحدات محتاج قرار (--packs)", block=True)
            return 1, True
        factors[n] = int(f)
    f2, f3 = factors.get("2"), factors.get("3")
    if f2 and f3 and f3 > 1 and f2 > 1 and f3 % f2:
        p.issue("Products", pid, code, "product_unit1_3", f"{f3} (الوحدة 2: {f2})",
                "معامل الوحدة الصغرى مش مضاعف للوسطى: عدد الوحدات محتاج قرار (--packs)", block=True)
        return f3, True
    return (f3 if f3 and f3 > 1 else f2 if f2 and f2 > 1 else 1), False


def _settle_cancelled_items(p: Plan) -> None:
    """Owner 20/11 00:50: an item cancelled in E-Stock whose units are unclear moves stopped as E-Stock has it,
    listed as doubtful, when it has no stock (nothing to count, nothing priced). With stock it still stops."""
    stocked = {r["product_id"] for r in p.stock}
    stock_codes = {d["code"] for d in p.dq if d["table"] in ("Product_Amount", "Branches_Product_Amount", "stock")}
    for it in p.items:
        if not (it.get("inactive") and it.get("pack_unknown") and not it.get("pack_decided")):
            continue
        if it["product_id"] in stocked or it["code"] in stock_codes:
            continue
        for d in p.dq:
            if d["table"] == "Products" and d["estock_id"] == it["product_id"] and d["severity"] == "block" \
                    and d["field"].startswith("product_unit1_"):
                d["severity"] = "review"
                d["action"] = (f"صنف ملغي في إي ستوك ومفيش عليه رصيد، وعدد وحداته مش واضح: اتنقل متوقف زي ما هو"
                               f" بعبوة {it['pack_size']} (صنف مشكوك فيه؛ لو رجّعته اكتب عدد الوحدات في packs.json)")
                d["doubtful"] = True
        it["pack_unknown"] = False


def _variants(rows: list, cols: tuple[str, ...]) -> dict[tuple, list]:
    """Rows sharing a key, exact copies counted once, in file order: {key: [distinct rows]} for keys with a copy
    or a variant. An empty key part (no id) is not a key."""
    seen: dict[tuple, list] = {}
    copies: dict[tuple, int] = defaultdict(int)
    for r in rows:
        k = tuple(ident(r.get(c)) for c in cols)
        if not all(k):
            continue
        got = seen.setdefault(k, [])
        if any(tuple(x._v) == tuple(r._v) for x in got):
            copies[k] += 1
        else:
            got.append(r)
    return {k: v for k, v in seen.items() if len(v) > 1 or copies[k]}, copies


def _owner_duplicate_choice(rows: list, p: Plan) -> list:
    """A stock number E-Stock holds with different cells: the row the owner chose (packs.json duplicates). A choice
    this read does not fit (the number is once now, or there is no such row) stops the move: no row is left out
    on an old answer (Codex on #385). Exact copies were already counted once (_stock_groups)."""
    pick = p.rules.get("duplicates") or {}
    if not pick:
        return rows
    count: dict[str, int] = defaultdict(int)
    for r in rows:
        count[ident(r.get("pa_id"))] += 1
    use = {}
    for k, n in sorted(pick.items()):
        if count.get(k, 0) < 2 or n > count[k]:
            p.issue("Product_Amount", k, "", "duplicates", f"{k}: السطر {n} (في القراية دي {count.get(k, 0)} سطر)",
                    "اختيار التشغيلة المكررة في packs.json مش مطابق للقراية دي: امسحه أو صحّحه", block=True)
        else:
            use[k] = n
    seen: dict[str, int] = defaultdict(int)
    out = []
    for r in rows:
        k = ident(r.get("pa_id"))
        if k in use:
            seen[k] += 1
            if seen[k] != use[k]:
                continue
        out.append(r)
    return out


def _store_ids(ex: Export, stores: list[str]) -> tuple[set[str], list[dict]]:
    allst = [{"id": ident(r.get("store_id")), "name": (r.get("store_name_ar") or r.get("store_name_en") or "").strip()}
             for r in ex.rows("Stores")]
    want = {normalize_text(s).replace(" ", "") for s in stores}
    ids = {s["id"] for s in allst if normalize_text(s["name"]).replace(" ", "") in want or s["id"] in stores}
    return ids, allst


def _plan_stock(ex: Export, p: Plan, source: str | None, stores: list[str]) -> None:
    store_ids, allst = _store_ids(ex, stores)
    p.stock_source["stores"] = allst
    if not store_ids:
        raise ExportError("المخزن المطلوب مش موجود في إي ستوك. المخازن: " + "، ".join(f"{s['id']} {s['name']}" for s in allst))
    p.stock_source["chosen_stores"] = sorted(store_ids)
    groups = _stock_groups(ex)
    p.stock_source["candidates"] = [{k: v for k, v in g.items() if k != "rows"} for g in groups.values()]
    if source:
        key = source if ":" in source else None
        hits = [g for g in groups.values() if g["key"] == source or (not key and g["table"].lower() == source.lower())]
        if len(hits) != 1:
            raise ExportError(f"--stock-source {source} مش واحد من: " + ", ".join(groups))
        chosen, why = hits[0], "من --stock-source"
    elif len([g for g in groups.values() if g["table"].lower() == "product_amount"]) == 1:
        # the local stock table is preferred (manager 22:15); the branch mirror must say the same
        chosen = next(g for g in groups.values() if g["table"].lower() == "product_amount")
        why = "Product_Amount: جدول رصيد الصيدلية نفسها" + _mirror_check(ex, p, chosen, groups)
    else:
        ranked = sorted(groups.values(), key=lambda g: (g["fresh_hits"], g["last_change"]), reverse=True)
        best = ranked[0] if ranked else None
        second = ranked[1]["fresh_hits"] if len(ranked) > 1 else 0
        if not best or not best["checked"] or best["fresh_hits"] * 2 < best["checked"] or second * 2 > best["fresh_hits"]:
            p.stock_source["decision"] = None
            p.issue("stock", "", "", "stock_source", "; ".join(
                f"{g['key']}: {g['fresh_hits']}/{g['checked']}" for g in ranked),
                "مش واضح أنهي جدول رصيد هو الشغال: اختار بـ --stock-source بعد ما تقارن الإجماليات بتقرير إي ستوك",
                block=True)
            return
        chosen, why = best, (f"اتغيّر بعد آخر مبيعات في {best['fresh_hits']} من {best['checked']} صنف اتباع "
                             f"(التاني: {second})")
    p.stock_source["decision"] = {"key": chosen["key"], "why": why}
    items = {it["product_id"]: it for it in p.items}
    by_item: dict[str, list[dict]] = defaultdict(list)
    others: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
    chosen_rows = _owner_duplicate_choice(chosen["rows"], p)
    for r in chosen_rows:
        if ident(r.get("store_id")) not in store_ids:
            o = others[ident(r.get("store_id"))]
            o[0] += 1
            o[1] += (dec(r.get("amount")) or 0) * (dec(r.get("buy_price")) or 0)
            h = {"store_id": ident(r.get("store_id")), "pa_id": ident(r.get("pa_id")),
                 "product_id": ident(r.get("product_id")), "amount": r.get("amount"),
                 "expiry": iso_day(r.get("exp_date")), "buy_price": r.get("buy_price"),
                 "sell_price": r.get("sell_price"),
                 "value": egp((dec(r.get("amount")) or 0) * (dec(r.get("buy_price")) or 0)),
                 "batch_no": (f"{ident(r.get('store_id'))}-{ident(r.get('counter_id'))}"
                              if ident(r.get("counter_id")) else f"{ident(r.get('store_id'))}-{ident(r.get('pa_id'))}"),
                 "raw": {"vendor_id": ident(r.get("vendor_id")) or None, "tax_price": r.get("tax_price") or None,
                         "counter_id": ident(r.get("counter_id")) or None}}
            _plan_hospital_row(p, items.get(h["product_id"]), h, chosen["table"])
            p.hospital.append(h)
            continue
        by_item[ident(r.get("product_id"))].append(r)
    names = {s["id"]: s["name"] for s in allst}
    for sid, (n, v) in sorted(others.items()):
        # owner 19/11: the hospital's own stock (the pharmacy takes half the margin on it). It moves, but never
        # into the pharmacy's own stock or value: it needs a hospital-owned mark on its batches (a migration,
        # its own PR, installer only) and the sale side keeping it for Hikma invoices. Until then: listed in full.
        p.issue(chosen["table"], sid, names.get(sid, ""), "store_id", f"{n} سطر",
                f"مخزن «{names.get(sid, sid)}» ملك المستشفى: مش داخل مخزون الصيدلية ولا قيمته؛ كل أصنافه وكمياتها"
                " وصلاحيتها وقيمتها في hospital-stock.csv، وبيتنقل بعلامة «ملك المستشفى» في PR لوحده",
                value_egp=v, kind="review")
    for pid, rows in sorted(by_item.items(), key=lambda kv: (dec(kv[0]) or 0)):
        it = items.get(pid)
        tot = {"raw_units": Decimal(0), "raw_cost": Decimal(0), "listed_units": Decimal(0),
               "listed_cost": Decimal(0), "planned_units": 0, "planned_cost": Decimal(0),
               "code": it["code"] if it else pid, "name": (it["name_en"] or it["name_ar"]) if it else ""}
        p.per_item[pid] = tot
        if not it:
            v = sum((dec(r.get("amount")) or 0) * (dec(r.get("buy_price")) or 0) for r in rows)
            tot["raw_cost"] += v
            p.issue(chosen["table"], pid, pid, "product_id", pid, "رصيد لصنف مش موجود في جدول الأصناف", value_egp=v,
                    block=True)
            continue
        pack = it["pack_size"]
        pos, neg = [], []
        for r in rows:
            amt, bp = dec(r.get("amount")), dec(r.get("buy_price"))
            eid = ident(r.get("pa_id") or r.get("branch_pa_id"))
            if amt is None:
                p.issue(chosen["table"], eid, it["code"], "amount", r.get("amount"), "كمية مش رقم", block=True)
                continue
            if amt == 0:
                continue
            exact = amt * pack
            tot["raw_units"] += exact
            tot["raw_cost"] += amt * (bp or 0)
            exp = iso_day(r.get("exp_date"))
            if r.get("exp_date") and (not exp or not 2000 <= int(exp[:4]) <= 2100):
                p.issue(chosen["table"], eid, it["code"], "exp_date", r.get("exp_date"),
                        "تاريخ صلاحية مستحيل: اتنقل من غير صلاحية", kind="fixed")
                exp = None
            unit_cost = None
            if bp is not None and bp >= 0:
                unit_cost = (bp / pack).quantize(COST_Q, ROUND_HALF_UP)
            else:
                p.issue(chosen["table"], eid, it["code"], "buy_price", r.get("buy_price") or "(فاضي)",
                        "تكلفة بالسالب أو فاضية: اتنقل من غير تكلفة", value_egp=amt * (bp or 0))
                tot["listed_cost"] -= amt * (bp or 0)
            sp = dec(r.get("sell_price"))
            row = {"eid": eid, "product_id": pid, "exact": exact, "expiry": exp, "unit_cost": unit_cost,
                   "amount": amt, "bp": bp,
                   # one program batch per E-Stock batch: its store-counter key (manager 22:15)
                   "batch_no": (f"{ident(r.get('store_id'))}-{ident(r.get('counter_id'))}"
                                if ident(r.get("counter_id")) else None),
                   "batch_price": piasters(sp) if sp is not None and sp > 0 else None,
                   "raw": {"vendor_id": ident(r.get("vendor_id")) or None, "tax_price": r.get("tax_price") or None,
                           "counter_id": ident(r.get("counter_id")) or None, "store_id": ident(r.get("store_id")),
                           "sell_price": r.get("sell_price") or None, "buy_price": r.get("buy_price") or None}}
            if sp is not None and sp > 0 and exact_piasters(sp) is None:
                p.issue(chosen["table"], eid, it["code"], "sell_price", r.get("sell_price"),
                        f"كسر قرش في سعر التشغيلة: اتقرّب لـ {egp(Decimal(row['batch_price']) / 100)}")
            if not exp and amt > 0:      # owner 18/11: a drug without expiry is reviewed; a non-drug needs none
                if it.get("has_expire") is False:
                    p.issue(chosen["table"], eid, it["code"], "expiry", "(فاضي)",
                            "الصنف في إي ستوك من غير صلاحية (product_has_expire): عادي", kind="info")
                elif it["is_drug"] == 0:
                    p.issue(chosen["table"], eid, it["code"], "expiry", "(فاضي)", "صنف مش دواء: عادي من غير صلاحية",
                            kind="info")
                else:
                    p.issue(chosen["table"], eid, it["code"], "expiry", "(فاضي)",
                            "دواء من غير صلاحية: راجعه" if it["is_drug"] else "مش معروف دواء ولا لا ومن غير صلاحية: راجعه",
                            value_egp=amt * (bp or 0), kind="review")
            (neg if amt < 0 else pos).append(row)
        for row in pos:
            whole = row["exact"].to_integral_value(ROUND_HALF_UP)
            diff = row["exact"] - whole
            tol = max(Decimal("0.0006") * pack, DRIFT) if pack > 1 else Decimal("0.0006")
            if abs(diff) > tol:
                p.issue(chosen["table"], row["eid"], it["code"], "amount", row["amount"],
                        f"الكمية مش عدد صحيح من الوحدات (العبوة {pack}): عدد الوحدات محتاج قرار (--packs)",
                        value_egp=row["amount"] * (row["bp"] or 0), block=True)
                row["units"] = 0
            else:
                row["units"] = int(whole)
                if abs(diff) > NOISE:
                    what = "أقل من نص وحدة: ما اتنقلش" if whole == 0 else f"اتقرّب لـ {int(whole)} وحدة (فرق تقريب إي ستوك)"
                    p.issue(chosen["table"], row["eid"], it["code"], "amount", row["amount"], what,
                            value_egp=-diff * (row["unit_cost"] or 0))
                    tot["listed_units"] -= diff
                    if row["unit_cost"] is not None:
                        tot["listed_cost"] -= diff * row["bp"] / pack
        tol = max(Decimal("0.0006") * pack, DRIFT) if pack > 1 else Decimal("0.0006")
        for row in neg:
            whole = (-row["exact"]).to_integral_value(ROUND_HALF_UP)
            if abs(-row["exact"] - whole) > tol:      # the same rule as a positive row: never round a deficit
                p.issue(chosen["table"], row["eid"], it["code"], "amount", row["amount"],
                        f"رصيد بالسالب مش عدد صحيح من الوحدات (العبوة {pack}): عدد الوحدات محتاج قرار (--packs)",
                        value_egp=row["amount"] * (row["bp"] or 0), block=True)
                continue
            owe = int(whole)
            tot["listed_units"] -= row["exact"]
            if row["unit_cost"] is not None:
                tot["listed_cost"] -= row["amount"] * row["bp"]
            took = []
            for other in sorted(pos, key=lambda x: (x["expiry"] or "9999", x["eid"])):
                if not owe:
                    break
                n = min(owe, other["units"])
                if n:
                    other["units"] -= n
                    owe -= n
                    took.append(n)
                    tot["listed_units"] -= n
                    if other["unit_cost"] is not None:     # at the unrounded source cost (#339 review)
                        tot["listed_cost"] -= n * other["bp"] / pack
            what = "رصيد بالسالب: اتخصم من تشغيلات الصنف التانية (الأقرب صلاحية الأول)"
            if owe:
                what = "رصيد الصنف كله بالسالب: الصنف بيبدأ بصفر (يتعدّ في الجرد)"
            p.issue(chosen["table"], row["eid"], it["code"], "amount", row["amount"], what,
                    value_egp=row["amount"] * (row["bp"] or 0))
        for row in pos:
            if row["units"] > 0:
                p.stock.append(row)
                tot["planned_units"] += row["units"]
                tot["planned_cost"] += row["units"] * (row["unit_cost"] or 0)
    _unit_evidence(ex, p)


def _plan_hospital_row(p: Plan, it: dict | None, h: dict, table: str) -> None:
    """A row of the hospital's own store: whole base units at a cost per base unit, as the pharmacy's rows; one
    that cannot be (an unknown item, a fraction, nothing or less) stays listed in hospital-stock.csv only."""
    h["units"] = h["unit_cost"] = None
    amt, bp = dec(h["amount"]), dec(h["buy_price"])
    if not it or amt is None or amt <= 0:
        return
    pack = it["pack_size"]
    exact = amt * pack
    whole = exact.to_integral_value(ROUND_HALF_UP)
    tol = max(Decimal("0.0006") * pack, DRIFT) if pack > 1 else Decimal("0.0006")
    if whole <= 0 or abs(exact - whole) > tol:
        p.issue(table, h["pa_id"], it["code"], "amount", h["amount"],
                f"كمية في مخزن المستشفى مش عدد صحيح من الوحدات (العبوة {pack}): اتسابت في hospital-stock.csv بس",
                kind="review")
        return
    h["units"] = int(whole)
    h["unit_cost"] = (bp / pack).quantize(COST_Q, ROUND_HALF_UP) if bp is not None and bp >= 0 else None


def local_branch(ex: Export) -> str | None:
    """This pharmacy's branch in E-Stock (co_inf.branch_id). The Branches_* tables also hold the other
    pharmacy's rows, with ids that overlap the local ones (manager 22:15)."""
    for r in ex.rows("co_inf"):
        b = ident(r.get("branch_id"))
        if b:
            return b
    return None


def sales_lines(ex: Export) -> list[dict]:
    """The local sales lines: Sales_details when it was read, else the Branches_ mirror of this branch only."""
    if ex.has("Sales_details") and ex.raw("Sales_details")[1]:    # read, even if quarantine set every line apart
        return ex.rows("Sales_details")
    b = local_branch(ex)
    return [r for r in ex.rows("Branches_sales_details") if b is None or ident(r.get("branch_id")) == b]


RETURN_GUARDED = {"sales_header", "sales_details", "branches_sales_details", "back_sales_header", "back_sales_details"}


def _plan_quarantine(ex: Export, p: Plan) -> None:
    for t in SANITY_TABLES:
        if not ex.has(t):
            continue
        name = ex.tables[t.lower()]["name"]
        q = ex.quarantined(t)
        copies = sum(1 for v in q.values() if v == COPY_REASON)
        clash = sum(1 for v in q.values() if v == CONFLICT_REASON)
        bad = {n: v for n, v in q.items() if v not in (COPY_REASON, CONFLICT_REASON)}
        if clash:
            p.issue(name, "", "", "same id, other cells", f"{clash} سطر",
                    "رقم موجود أكتر من مرة في تاريخ إي ستوك ببيانات مختلفة (مكرر): السطور اتحفظت لوحدها في الأرشيف"
                    f" (q_{name}) ومش داخلة في أي تقرير ولا مطالبة"
                    + ("؛ والمرتجع على الفواتير دي موقوف لحد ما تراجعها" if t.lower() in RETURN_GUARDED else ""),
                    kind="review")
        if copies:
            p.issue(name, "", "", "exact copy", f"{copies} سطر",
                    "سطر موجود مرتين في تاريخ إي ستوك نفسه بنفس الرقم ونفس البيانات بالضبط: اتحسب مرة واحدة"
                    f" (النسخة التانية محفوظة لوحدها في الأرشيف q_{name})", kind="info")
        if bad:
            sample = "؛ ".join(sorted({w.split("=")[0] + "=" + w.split("=", 1)[1][:20] for v in bad.values()
                                       for w in v.split("؛ ") if "=" in w})[:5])
            p.issue(name, "", "", "impossible values", f"{len(bad)} سطر؛ مثلًا {sample}",
                    "OWNER: سطور بقيم مستحيلة في إي ستوك نفسه (أرقام بايظة في الجدول): اتحفظت لوحدها في الأرشيف"
                    f" (q_{name}) ومش داخلة في أي حساب ولا مرتجع ولا تقرير"
                    + ("؛ والمرتجع على الفواتير دي موقوف لحد ما تراجعها" if t.lower() in RETURN_GUARDED else ""),
                    kind="review")


SNAPSHOT_KEYS = (("Product_Amount", ("pa_id",)), ("Products", ("product_id",)), ("Customer", ("customer_id",)),
                 ("Vendor", ("vendor_id",)), ("Sales_header", ("sales_id",)), ("Gedo_Financial", ("gf_id",)),
                 ("Gedo_customers", ("gc_id",)), ("Gedo_Vendors", ("gv_id",)),
                 # Sales_details numbers its lines inside each invoice (1, 2, 3 ...): the line is invoice + number
                 ("Sales_details", ("sales_id", "details_id")))
MASTER_TABLES = {"products", "customer", "vendor"}


def _stock_row_words(r) -> str:
    return (f"كمية {r.get('amount')}، صلاحية {iso_day(r.get('exp_date')) or '-'}، تكلفة {dec(r.get('buy_price'))},"
            f" مخزن {ident(r.get('store_id'))}").replace(",", "،", 1)


def _plan_snapshot(ex: Export, p: Plan) -> None:
    """One key, more than one row (manager 20/11 15:15: E-Stock was closed, so these are inside E-Stock): an
    exact copy counts once and is listed; different rows with one stock number stop the move with both rows
    shown and the owner chooses one in packs.json; a master id with different rows stops; history rows with
    one id are kept as E-Stock has them and listed."""
    items = {it["product_id"]: it for it in p.items}
    pick = p.rules.get("duplicates") or {}
    for table, cols in SNAPSHOT_KEYS:
        rows = ex.rows(table)
        if not rows or any(c not in rows[0] for c in cols):
            continue
        fld = "+".join(cols)
        groups, copies = _variants(rows, cols)
        same = [k for k in groups if len(groups[k]) == 1]
        if same and table.lower() in MASTER_TABLES:     # a second copy would make a second item or party: stop
            p.issue(table, ", ".join("/".join(k) for k in same[:10]), "", fld, f"{len(same)} رقم مكرر",
                    "الرقم ده موجود مرتين في إي ستوك نفسه (مكرر): محتاج مراجعة قبل النقل", block=True)
        elif same:
            p.issue(table, ", ".join("/".join(k) for k in same[:10]), "", fld,
                    f"{sum(copies[k] for k in same)} نسخة زيادة",
                    "سطر موجود مرتين في إي ستوك نفسه بنفس الرقم ونفس البيانات بالضبط: اتحسب مرة واحدة"
                    " (الأرشيف فيه السطور زي إي ستوك)", kind="info")
        diff = [k for k in groups if len(groups[k]) > 1]
        if not diff:
            continue
        if table == "Product_Amount":
            for k in diff:
                vs = groups[k]
                it = items.get(ident(vs[0].get("product_id")), {})
                worth = max(abs((dec(r.get("amount")) or 0) * (dec(r.get("buy_price")) or 0)) for r in vs)
                shown = "؛ ".join(f"السطر {n}: {_stock_row_words(r)}" for n, r in enumerate(vs, start=1))
                if k[0] in pick and pick[k[0]] <= len(vs):
                    p.issue(table, k[0], it.get("code", ""), fld, shown,
                            f"رقم التشغيلة موجود {len(vs)} مرة في إي ستوك ببيانات مختلفة: اتاخد السطر {pick[k[0]]} من قرارك",
                            value_egp=worth, kind="fixed")
                else:
                    p.issue(table, k[0], it.get("code", ""), fld, shown,
                            f"رقم التشغيلة موجود {len(vs)} مرة في إي ستوك نفسه ببيانات مختلفة (مكرر)",
                            value_egp=worth, block=True)
        elif table.lower() in MASTER_TABLES:
            p.issue(table, ", ".join("/".join(k) for k in diff[:10]), "", fld, f"{len(diff)} رقم مكرر",
                    "الرقم ده موجود أكتر من مرة في إي ستوك نفسه ببيانات مختلفة (مكرر): محتاج مراجعة قبل النقل",
                    block=True)
        else:
            p.issue(table, ", ".join("/".join(k) for k in diff[:10]), "", fld, f"{len(diff)} رقم مكرر",
                    "رقم موجود أكتر من مرة في تاريخ إي ستوك ببيانات مختلفة (مكرر): السطور اتحفظت في الأرشيف زي ما هي",
                    kind="review")
    ends = {}
    for table in ("Sales_header", "Sales_details", "Branches_sales_details", "Gedo_Financial", "Gedo_customers",
                  "Gedo_Vendors", "Purchase_header"):
        dates = [r.get("insert_date") or "" for r in ex.rows(table) if r.get("insert_date")]
        if dates:
            ends[table] = max(dates)[:16]
    p.checks["snapshot_ends"] = ends
    if len(set(ends.values())) > 1:
        p.issue("export", "", "", "insert_date", "، ".join(f"{t} {v}" for t, v in sorted(ends.items())),
                "آخر حركة متسجلة في كل جدول (للعلم): كل جدول بيخلص عند آخر عملية اتسجلت فيه (آخر بيع، آخر دفعة،"
                " آخر شراء)، فطبيعي يختلفوا", kind="info")
    gf_head = [dec(r.get("gf_id")) for r in ex.rows("Sales_header") if dec(r.get("gf_id"))]
    gf_led = [dec(r.get("gf_id")) for r in ex.rows("Gedo_Financial") if dec(r.get("gf_id"))]
    if gf_head and gf_led and max(gf_head) > max(gf_led):
        p.issue("Sales_header", "", "", "gf_id", f"{max(gf_head)} > {max(gf_led)}",
                "فواتير أحدث من دفتر الفلوس في نفس القراية: النقل الحقيقي يتقرا وإي ستوك مقفول", kind="review")


def _mirror_check(ex: Export, p: Plan, chosen: dict, groups: dict) -> str:
    """Product_Amount against this branch's Branches_Product_Amount rows: same items, expiries and amounts?"""
    b = local_branch(ex)
    mirror = next((g for g in groups.values() if g["table"].lower() == "branches_product_amount"
                   and g["branch_id"] == b), None)
    if not mirror:
        p.stock_source["mirror_check"] = {"branch": b, "result": "no mirror rows for this branch"}
        return f" (مفيش نسخة للفرع {b} في Branches_Product_Amount للمقارنة)"
    key = lambda r: (ident(r.get("product_id")), ident(r.get("store_id")), iso_day(r.get("exp_date")) or "",   # noqa: E731
                     str(dec(r.get("amount")) or 0), str(dec(r.get("buy_price")) or 0))
    a, m = sorted(map(key, chosen["rows"])), sorted(map(key, mirror["rows"]))
    same = a == m
    p.stock_source["mirror_check"] = {"branch": b, "mirror": mirror["key"], "rows": len(a), "mirror_rows": len(m),
                                      "equal": same}
    if not same:
        diff = len(set(a) ^ set(m))
        p.issue("stock", "", "", "mirror", f"{len(a)} / {len(m)} سطر، {diff} مختلف",
                "Product_Amount مش زي نسخة الفرع في Branches_Product_Amount: اتنقل Product_Amount، راجع الفرق",
                kind="review")
    return f"؛ مطابق لنسخة الفرع {b}" if same else f"؛ مختلف عن نسخة الفرع {b} (في التقرير)"


def _stock_groups(ex: Export) -> dict[str, dict]:
    """Each (table, branch) holding stock, with how fresh it is: of the items in the latest sales lines,
    how many have a stock row this group changed at or after that sale."""
    sales = sorted((r for r in sales_lines(ex) if r.get("insert_date")),
                   key=lambda r: r["insert_date"], reverse=True)[:300]
    last_sold: dict[str, str] = {}
    for r in sales:
        last_sold.setdefault(ident(r.get("product_id")), r["insert_date"])
    groups: dict[str, dict] = {}
    for t in STOCK_TABLES:
        if not ex.has(t):
            continue
        copies = set()
        for r in ex.rows(t):
            same = (ident(r.get("branch_id")), ident(r.get("pa_id")), tuple(r._v))
            if same[1] and same in copies:            # the same row twice inside E-Stock: counted once (15:15)
                continue
            copies.add(same)
            key = f"{ex.tables[t.lower()]['name']}:{ident(r.get('branch_id'))}"
            g = groups.setdefault(key, {"key": key, "table": ex.tables[t.lower()]["name"],
                                        "branch_id": ident(r.get("branch_id")), "rows": [], "touch": {},
                                        "units_packs": Decimal(0), "cost": Decimal(0), "last_change": ""})
            g["rows"].append(r)
            amt, bp = dec(r.get("amount")) or 0, dec(r.get("buy_price")) or 0
            g["units_packs"] += amt
            g["cost"] += amt * bp
            ch = max(r.get("update_date") or "", r.get("insert_date") or "")
            pid = ident(r.get("product_id"))
            g["touch"][pid] = max(g["touch"].get(pid, ""), ch)
            g["last_change"] = max(g["last_change"], ch)
    for g in groups.values():
        g["checked"] = len(last_sold)
        g["fresh_hits"] = sum(1 for pid, at in last_sold.items() if g["touch"].get(pid, "") >= at)
        g["row_count"] = len(g["rows"])
        g["units_packs"], g["cost"] = str(g["units_packs"]), egp(g["cost"])
        del g["touch"]
    return groups


def _unit_evidence(ex: Export, p: Plan) -> None:
    """The sales lines say how many base units a sold unit had (sale_unit_change). A factor that does not
    divide the pack size disagrees with the rule: listed for a look, it does not stop the move."""
    items = {it["product_id"]: it for it in p.items}
    seen = set()
    for r in sales_lines(ex):
        pid, f = ident(r.get("product_id")), dec(r.get("sale_unit_change"))
        it = items.get(pid)
        if not it or f is None or f <= 1 or f != f.to_integral_value() or (pid, f) in seen:
            continue
        seen.add((pid, f))
        if it["pack_size"] % int(f):
            p.issue("Branches_sales_details", pid, it["code"], "sale_unit_change", f,
                    f"معامل البيع مش بيقسم عدد الوحدات ({it['pack_size']}): راجع كارت الصنف", kind="info")


def _phones(raw: list[str]) -> tuple[list[str], list[str]]:
    from ..sales.customers import clean_phone
    ok, bad = [], []
    for v in raw:
        for part in re.split(r"[/,;]| {2,}", v or ""):
            part = part.strip()
            if not part:
                continue
            try:
                ph = clean_phone(part)
            except ValidationFailed:
                bad.append(part)
                continue
            if ph and len(ph) == 10 and ph[0] == "1":
                ph = "0" + ph
            if ph and len(ph) >= 7 and ph not in ok:
                ok.append(ph)
            elif ph and len(ph) < 7:
                bad.append(part)
    return ok, bad


def _plan_parties(ex: Export, p: Plan, confirm: dict) -> None:
    crows = confirm.get("rows", {})
    used_phones: dict[str, str] = {}
    for r in sorted(ex.rows("Customer"), key=lambda r: (dec(r.get("customer_id")) or 0)):
        cid = ident(r.get("customer_id"))
        code = (r.get("customer_code") or "").strip()
        name = (r.get("customer_name_ar") or "").strip() or (r.get("customer_name_en") or "").strip()
        if not name:
            name = f"عميل {code or cid}"
            p.issue("Customer", cid, code, "customer_name", "(فاضي)", f"الاسم في البرنامج: {name}")
        alt = (r.get("customer_name_en") or "").strip() if (r.get("customer_name_ar") or "").strip() else ""
        phones, bad = _phones([r.get("mobile"), r.get("tel")])
        notes = [f"كود إي ستوك: {code or cid}"]
        for ph in list(phones):
            if ph in used_phones:
                p.issue("Customer", cid, code, "mobile/tel", ph, f"الرقم متسجل لعميل تاني (E-Stock {used_phones[ph]}): اتكتب في الملاحظات")
                notes.append(f"رقم مكرر: {ph}")
                phones.remove(ph)
        for b in bad:
            p.issue("Customer", cid, code, "mobile/tel", b, "رقم مش صحيح: اتكتب في الملاحظات")
            notes.append(f"رقم: {b}")
        for ph in phones[3:]:
            notes.append(f"رقم: {ph}")
        phones = phones[:3]
        for ph in phones:
            used_phones[ph] = cid
        for col, label in (("job_id", "الوظيفة"), ("customer_house_no", "رقم البيت"),
                           ("customer_insurance_code", "كود التأمين"), ("contract_id", "تعاقد إي ستوك"),
                           ("customer_pay_type", "طريقة الدفع في إي ستوك"), ("sales_man", "المندوب"),
                           ("sell_price_buy", "البيع بسعر الشراء"), ("customer_disc_local", "خصم محلي"),
                           ("customer_disc_import", "خصم مستورد"), ("customer_class_id", "الفئة"),
                           ("sale_class_id", "فئة البيع"), ("area_id", "المنطقة"), ("customer_major", "رئيسي"),
                           ("customer_start_money", "رصيد أول المدة في إي ستوك"), ("start_work_date", "بداية التعامل")):
            v = (r.get(col) or "").strip()
            if v and v != "0":
                notes.append(f"{label}: {v}")
        if flag(r.get("sell_price_buy")):
            p.issue("Customer", cid, code, "sell_price_buy", r.get("sell_price_buy"),
                    "العميل ده بيشتري بسعر الشراء في إي ستوك: اتكتب في الملاحظات، البرنامج مابيطبقهوش لوحده",
                    kind="review")
        bal_raw = dec(r.get("customer_current_money"))
        if r.get("customer_current_money") and bal_raw is None:
            p.issue("Customer", cid, code, "customer_current_money", r.get("customer_current_money"), "رصيد مش رقم", block=True)
        bal = _balance_piastres(p, "Customer", cid, code, "customer_current_money", r.get("customer_current_money"),
                                bal_raw)
        lim_raw = dec(r.get("customer_max_money"))
        limit = 0
        if lim_raw is not None and lim_raw > 0:
            # as E-Stock has it (manager 22:35): above 1,000,000 E-Stock means "no limit"; the program has no
            # "no limit" (credit_limit is a number, 0 = no credit at all), so the same figure keeps the same
            # meaning; never 0, which would refuse every credit sale from day 1
            limit = piasters(lim_raw)
            if lim_raw > MAX_REAL_LIMIT:
                p.issue("Customer", cid, code, "customer_max_money", r.get("customer_max_money"),
                        "من غير حد في إي ستوك: اتنقل زي ما هو (نفس المعنى في البرنامج)", kind="info")
            if exact_piasters(lim_raw) is None:
                p.issue("Customer", cid, code, "customer_max_money", r.get("customer_max_money"),
                        f"كسر قرش في حد الآجل: اتقرّب لـ {egp(Decimal(limit) / 100)} (الفرق {Decimal(limit) / 100 - lim_raw})")
            if limit > 2 ** 62:
                p.issue("Customer", cid, code, "customer_max_money", r.get("customer_max_money"),
                        "حد آجل أكبر من اللي البرنامج يشيله: محتاج قرار", block=True)
                limit = 0
        elif lim_raw is not None and lim_raw < 0:
            p.issue("Customer", cid, code, "customer_max_money", r.get("customer_max_money"),
                    "حد آجل بالسالب: اتحط صفر (مفيش آجل) لحد ما يتكتب في «حد الآجل المؤكد» أو شاشة العميل")
        if limit == 0 and (bal_raw or 0) > 0 and not (lim_raw is not None and lim_raw < 0):
            # 0 in E-Stock did not stop this customer buying on credit: keep that behaviour = no limit (owner 19/11)
            limit = NO_LIMIT
            p.issue("Customer", cid, code, "customer_max_money", r.get("customer_max_money") or "(فاضي)",
                    "حد الآجل صفر في إي ستوك وكان بيشتري آجل: اتنقل «من غير حد» زي إي ستوك", value_egp=bal_raw,
                    kind="info")
        c = crows.get(("customer", cid), {})
        p.customers.append(_party(p, "customer", cid, code, name, bal, c, limit=limit, alt=alt or None,
                                  estock_limit=(r.get("customer_max_money") or "").strip(),
                                  phones=phones, notes="؛ ".join(notes),
                                  address=(r.get("address") or "").strip() or None,
                                  inactive=False, flags=party_flags(r)))     # never from E-Stock's flags (owner 21/11)
    names: dict[str, str] = {}
    for r in sorted(ex.rows("Vendor"), key=lambda r: (dec(r.get("vendor_id")) or 0)):
        vid = ident(r.get("vendor_id"))
        code = (r.get("vendor_code") or "").strip()
        name = (r.get("vendor_name_ar") or "").strip() or (r.get("vendor_name_en") or "").strip() or f"مورد {code or vid}"
        if normalize_text(name) in names:
            new = f"{name} ({code or vid})"
            p.issue("Vendor", vid, code, "vendor_name", name, f"نفس اسم مورد تاني (E-Stock {names[normalize_text(name)]}): اتسمى {new}")
            name = new
        names[normalize_text(name)] = vid
        phones, bad = _phones([r.get("mobile"), r.get("tel")])
        contacts = []
        for col in ("emp_tel", "emp_area_manegar", "emp_deliv", "emp_get_money"):
            v, det = (r.get(col) or "").strip(), (r.get(col + "_details") or "").strip()
            if v or det:
                contacts.append(f"{col}: {v} {det}".strip())
        for col in ("address", "company_code", "ven_notes", "ven_return", "vendor_max_money", "vendor_start_money"):
            if (r.get(col) or "").strip():
                contacts.append(f"{col}: {r[col].strip()}")
        bal_raw = dec(r.get("vendor_current_money"))
        if r.get("vendor_current_money") and bal_raw is None:
            p.issue("Vendor", vid, code, "vendor_current_money", r.get("vendor_current_money"), "رصيد مش رقم", block=True)
        vbal = _balance_piastres(p, "Vendor", vid, code, "vendor_current_money", r.get("vendor_current_money"), bal_raw)
        c = crows.get(("supplier", vid), {})
        p.suppliers.append(_party(p, "supplier", vid, code, name, vbal, c,
                                  phone=" / ".join(phones + bad) or None, contacts=contacts,
                                  inactive=False, flags=party_flags(r)))
    _balance_sign_check(ex, p)


def _balance_piastres(p: Plan, table, eid, code, fld, raw, d: Decimal | None) -> int:
    """A balance with a fraction of a piaster (e.g. 675,493.171). Owner 19/11: rounded half up to the piaster,
    one data-quality line per value with its difference, the totals in the reconciliation;
    --no-round-piastres blocks instead. Never rounded silently."""
    if d is None:
        return 0
    exact = exact_piasters(d)
    if exact is not None:
        return exact
    rounded = piasters(d)
    diff = Decimal(rounded) / 100 - d
    if p.rules.get("round_piastres"):
        # owner 19/11: half up to the piaster, one line per value, the totals in the reconciliation
        p.issue(table, eid, code, fld, raw, f"كسر قرش: اتقرّب لـ {egp(Decimal(rounded) / 100)} (الفرق {diff})",
                value_egp=diff)
        r = p.checks.setdefault("rounding", {}).setdefault(table, {"values": 0, "difference": Decimal(0)})
        r["values"] += 1
        r["difference"] += diff
    else:
        p.issue(table, eid, code, fld, raw, f"كسر قرش (الفرق لو اتقرّب {diff}): قرار المالك في التقريب، أو"
                " --round-piastres، أو الرصيد المؤكد", value_egp=diff, block=True)
    return rounded


BRANCH_ACCOUNT_ID = "Gedo_branches"
BRANCH_ACCOUNT_NAME = "الصيدلية التانية (حساب الفروع في إي ستوك)"
INTERNAL_CUSTOMERS = ("الصيدلية",)       # the pharmacy's own consumption (tissues, alcohol, supplies; owner 19/11)
INTERNAL_MARK = " (حساب داخلي)"
# owner 19/11: supplier «جرد» is a real supplier account for occasional sources (another pharmacy, a customer,
# a one-time warehouse), not stocktaking; shown so nobody reads it as a stock count
RENAMED_SUPPLIERS = {"جرد": "مصادر متفرقة (جرد)"}


def _key(name: str) -> str:
    return normalize_text(name or "").replace(" ", "")


def _internal(kind: str, name: str) -> bool:
    return kind == "customer" and _key(name) in {_key(n) for n in INTERNAL_CUSTOMERS}


def _party(p: Plan, kind: str, eid: str, code: str, name: str, bal: int, conf: dict, **more) -> dict:
    d = {"kind": kind, "estock_id": eid, "code": code, "name": name, "estock_balance": bal,
         "balance": bal, "adjustment": 0, "internal": _internal(kind, name), **more}
    if d["internal"]:
        # the pharmacy's own consumption: moved as it is, marked, out of the real customer totals (owner 19/11)
        d["name"] = name + INTERNAL_MARK
        d["notes"] = "استهلاك الصيدلية الداخلي (حساب داخلي في إي ستوك)؛ " + (d.get("notes") or "")
        p.issue("Customer", eid, code, "internal", name,
                "استهلاك الصيدلية الداخلي: اتنقل زي ما هو برصيده وتاريخه، متعلّم «حساب داخلي» وبره إجمالي العملاء",
                value_egp=Decimal(bal) / 100, kind="info")
    renamed = RENAMED_SUPPLIERS.get(next((k for k in RENAMED_SUPPLIERS if _key(k) == _key(name)), None)) \
        if kind == "supplier" else None
    if renamed:
        d["name"] = renamed
        p.issue("Vendor", eid, code, "vendor_name", name,
                f"مورد حقيقي لمصادر متفرقة: اتنقل عادي برصيده وتاريخه باسم «{renamed}» (الاسم القديم في الأرشيف)",
                value_egp=Decimal(bal) / 100, kind="info")
    if conf and conf.get("seen") != bal:
        p.issue("Customer" if kind == "customer" else "Vendor", eid, code, "confirmed balance",
                f"وقت التأكيد {egp(Decimal(conf.get('seen') or 0) / 100)}، دلوقتي {egp(Decimal(bal) / 100)}",
                "الرصيد في إي ستوك اتغيّر بعد ما المالك أكده: محتاج تأكيد جديد على الملف الجديد",
                value_egp=Decimal(abs(bal - (conf.get("seen") or 0))) / 100, block=True)
        conf = {}
    if conf.get("balance") is not None:
        d["balance"] = conf["balance"]
        d["adjustment"] = conf["balance"] - bal
        if d["adjustment"]:
            p.issue("Customer" if kind == "customer" else "Vendor", eid, code, "confirmed balance",
                    egp(Decimal(bal) / 100), f"المالك أكد {egp(Decimal(conf['balance']) / 100)}: الفرق تسوية افتتاحية",
                    value_egp=Decimal(d["adjustment"]) / 100, kind="info")
    if kind == "customer" and conf.get("limit") is not None:
        d["limit"] = conf["limit"]
    if d.get("inactive") and d["balance"]:
        d["inactive"] = False
        p.issue("Customer" if kind == "customer" else "Vendor", eid, code, "deleted/active", "محذوف",
                "محذوف في إي ستوك وعليه رصيد: اتنقل نشط عشان الرصيد يبان", kind="info")
    return d


def _balance_sign_check(ex: Export, p: Plan) -> None:
    """Statement lines vs the balance. E-Stock keeps a charge as + in one column and a payment as - in the
    other (summary.txt ranges), so a party's statement is sum(for_him + for_me); its last running `total` is
    compared too. Counted for the balance and for its negation: only when MOST parties match the negated
    value would every balance be posted the wrong way round, and only then the run stops (manager 22:15)."""
    out = {}
    for kind, table, idcol, parties, pfx in (("customers", "Gedo_customers", "customer_id", p.customers, "gc"),
                                             ("suppliers", "Gedo_Vendors", "vendor_id", p.suppliers, "gv")):
        sums: dict[str, Decimal] = defaultdict(Decimal)
        last: dict[str, tuple] = {}
        for r in ex.rows(table):
            k = ident(r.get(idcol))
            sums[k] += (dec(r.get(f"{pfx}_for_him")) or 0) + (dec(r.get(f"{pfx}_for_me")) or 0)
            order = (r.get("insert_date") or "", dec(r.get(f"{pfx}_id")) or 0)
            if dec(r.get("total")) is not None and (k not in last or order >= last[k][0]):
                last[k] = (order, dec(r.get("total")))
        same = opposite = by_total = checked = 0
        for d in parties:
            if not d["estock_balance"] or d["estock_id"] not in sums:
                continue
            checked += 1
            s = piasters(sums[d["estock_id"]])
            t = piasters(last[d["estock_id"]][1]) if d["estock_id"] in last else None
            same += s == d["estock_balance"]
            by_total += t == d["estock_balance"]
            opposite += (s == -d["estock_balance"] or t == -d["estock_balance"]) and not (
                s == d["estock_balance"] or t == d["estock_balance"])
        out[kind] = {"checked": checked, "statement_matches": same, "last_total_matches": by_total,
                     "statement_matches_negated": opposite, "rule": "sum(for_him + for_me); last total"}
        if checked and opposite * 2 > checked:
            p.issue(table, "", "", "balance sign", f"{opposite} من {checked} بالعكس",
                    "أغلب كشوف الحساب بتقول إن إشارة الرصيد بالعكس: محتاج مراجعة قبل النقل", block=True)
    p.checks["balance_sign"] = out


def _plan_last_activity(ex: Export, p: Plan) -> None:
    """For the owner's settlement of old accounts: each party's last invoice (purchase for a supplier, sale for a
    customer) and last payment (a statement line with a minus: E-Stock keeps a payment as - in one column)."""
    def latest(rows, idcol, datecols, keep=lambda r: True):
        out: dict[str, str] = {}
        for r in rows:
            if not keep(r):
                continue
            k = ident(r.get(idcol))
            d = next((iso_day(r.get(c)) for c in datecols if iso_day(r.get(c))), None)
            if k and d and d > out.get(k, ""):
                out[k] = d
        return out

    def paid(pfx):
        return lambda r: any((dec(r.get(f"{pfx}_{c}")) or 0) < 0 for c in ("for_him", "for_me"))
    inv = {"supplier": latest(ex.rows("Purchase_header"), "vendor_id", ("bill_date", "insert_date")),
           "customer": latest(ex.rows("Sales_header"), "customer_id", ("insert_date",))}
    pay = {"supplier": latest(ex.rows("Gedo_Vendors"), "vendor_id", ("insert_date",), paid("gv")),
           "customer": latest(ex.rows("Gedo_customers"), "customer_id", ("insert_date",), paid("gc"))}
    for d in p.suppliers + p.customers:
        d["last_invoice"] = inv[d["kind"]].get(d["estock_id"])
        d["last_payment"] = pay[d["kind"]].get(d["estock_id"])


def _plan_history_checks(ex: Export, p: Plan) -> None:
    items = {it["product_id"] for it in p.items}
    for r in ex.rows("Shortcoming"):
        pid = ident(r.get("product_id"))
        if pid and pid not in items:
            p.issue("Shortcoming", ident(r.get("id")), pid, "product_id", pid,
                    "النواقص: الصنف مش موجود (غالبًا باركود اتكتب مكان الكود): اتحفظ في الأرشيف زي ما هو", kind="info")
    for r in ex.rows("Sales_header"):
        v = dec(r.get("total_bill_net"))
        if v is not None and v < 0:
            p.issue("Sales_header", ident(r.get("sales_id")), "", "total_bill_net", r.get("total_bill_net"),
                    "فاتورة صافيها بالسالب: اتحفظت في الأرشيف زي ما هي", value_egp=v, kind="info")
    # ids the history points to that E-Stock's own lists do not have (manager 22:15: 9 customers, 2 vendors)
    for kind, master, key, users in (("customer", "Customer", "customer_id",
                                      ("Sales_header", "Back_sales_header", "Gedo_customers")),
                                     ("vendor", "Vendor", "vendor_id", ("Purchase_header", "Gedo_Vendors"))):
        known = {ident(r.get(key)) for r in ex.rows(master)}
        missing: dict[str, int] = defaultdict(int)
        for t in users:
            for r in ex.rows(t):
                k = ident(r.get(key))
                if k and k != "0" and k not in known:
                    missing[k] += 1
        if missing:
            p.issue(master, ", ".join(sorted(missing, key=lambda x: dec(x) or 0)), "", key,
                    f"{len(missing)} رقم، {sum(missing.values())} سطر",
                    f"التاريخ فيه {kind} مش موجود في قايمة إي ستوك: السطور اتحفظت في الأرشيف زي ما هي",
                    kind="review")
    # a purchase invoice with no lines (left parked in E-Stock): a draft purchase in the program (owner 19/11)
    with_lines = {ident(r.get("purchase_id")) for r in ex.rows("Purchase_details")}
    # a quarantined line still says the invoice had lines (Codex on #380): never a new draft from unknown contents;
    # a quarantined line whose invoice id is unreadable could be any invoice: then no draft at all
    q_ids, q_unknown = ex.quarantined_ids("Purchase_details", "purchase_id")
    with_lines |= q_ids
    sup_ids = {d["estock_id"] for d in p.suppliers}
    for r in ex.rows("Purchase_header"):
        if q_unknown:
            break
        if ident(r.get("purchase_id")) not in with_lines:
            v = dec(r.get("total_bill")) or 0
            day = iso_day(r.get("bill_date")) or iso_day(r.get("insert_date"))
            vid = ident(r.get("vendor_id"))
            ok = vid in sup_ids and exact_piasters(v) is not None and v >= 0
            p.parked.append({"estock_id": ident(r.get("purchase_id")), "vendor_id": vid, "day": day,
                             "bill_number": (r.get("bill_number") or "").strip(), "total": piasters(v), "ok": ok})
            p.issue("Purchase_header", ident(r.get("purchase_id")), (r.get("bill_number") or "").strip(), "purchase",
                    f"{day or ''} {egp(v)}",
                    "فاتورة شراء متعلقة في إي ستوك (من غير سطور): اتنقلت مسودة شراء، مابتأثرش على المخزون ولا الرصيد"
                    if ok else "OWNER: فاتورة شراء متعلقة ومورّدها مش في قايمة الموردين: سطر في التقرير بس",
                    value_egp=v, kind="info" if ok else "review")
    # the running balance with the other pharmacy (Gedo_branches): its own account, last balance (owner 19/11)
    gb = ex.rows("Gedo_branches")
    if gb:
        last = max(gb, key=lambda r: (r.get("insert_date") or "", dec(next((v for k, v in r.items() if k.endswith("_id")), "0")) or 0))
        tot = dec(last.get("total"))
        bal = _balance_piastres(p, "Gedo_branches", "last", "", "total", last.get("total"), tot)
        p.suppliers.append(_party(p, "supplier", BRANCH_ACCOUNT_ID, "", BRANCH_ACCOUNT_NAME, bal,
                                  p.confirm_rows.get(("supplier", BRANCH_ACCOUNT_ID), {}),
                                  phone=None, contacts=[f"Gedo_branches: {len(gb)} سطر، آخرها {(last.get('insert_date') or '')[:10]}"],
                                  inactive=False))
        p.issue("Gedo_branches", "", "", "total", f"{(last.get('insert_date') or '')[:10]} {egp(tot) if tot is not None else '?'}",
                f"حساب الصيدلية التانية ({len(gb)} سطر): حساب مورد لوحده بآخر رصيد ({egp(Decimal(bal) / 100)}، + يعني"
                " علينا ليهم زي باقي الموردين)؛ التاريخ في الأرشيف. لو الإشارة بالعكس يتصحح من تأكيد الأرصدة",
                value_egp=tot, kind="review")
    # E-Stock staff: they move as stopped users with their names (their link to old invoices), no passwords
    emp = next((t for t in ex.tables.values() if t["name"].lower() in ("employee", "employees", "emp")), None)
    if emp:
        rows = ex.rows(emp["name"])
        cols = list(rows[0]) if rows else []
        idc = next((c for c in cols if c.endswith("_id") or c == "id"), cols[0] if cols else None)
        namec = next((c for c in cols if "name" in c), None)
        for r in rows:
            if idc and namec and (r.get(namec) or "").strip():
                p.employees.append({"estock_id": ident(r.get(idc)), "name": r[namec].strip()[:80]})
    # the biggest sales lines and lines that cancel each other (a big line and its reversal)
    vals = []
    for r in sales_lines(ex):
        v = dec(r.get("total_sell"))
        if v is None:
            v = (dec(r.get("amount")) or 0) * (dec(r.get("sell_price")) or 0)
        vals.append((v, ident(r.get("sales_id")), ident(r.get("product_id"))))
    by_value = defaultdict(list)
    for v, sid, pid in vals:
        by_value[v].append((sid, pid))
    for v, sid, pid in sorted(vals, key=lambda x: -abs(x[0]))[:3]:
        if abs(v) >= 10000:
            rev = by_value.get(-v)
            p.issue("sales lines", sid, pid, "line value", egp(v),
                    "سطر بيع كبير (تاريخ في الأرشيف بس)" + (f" وليه سطر عكسه (فاتورة {rev[0][0]})" if rev else ""), value_egp=v,
                    kind="review")
    # purchases paid cash / on account / on consignment (تحت التصريف): how Purchase_header.class splits them.
    # Which value is consignment is E-Stock's code: every value is listed with its invoices and value, and
    # consignment stock must not silently become owned stock or a normal payable (manager 22:45)
    classes: dict[str, list] = defaultdict(lambda: [0, Decimal(0), Decimal(0), set()])
    for r in ex.rows("Purchase_header"):
        c = (r.get("class") or "").strip() or "(فاضي)"
        x = classes[c]
        x[0] += 1
        x[1] += dec(r.get("total_bill")) or 0
        after = dec(r.get("total_after_back"))            # 0 = fully returned, not "missing" (#345 review)
        x[2] += after if after is not None else (dec(r.get("total_bill")) or 0)
        x[3].add(ident(r.get("vendor_id")))
    p.checks["purchase_classes"] = {c: {"invoices": n, "total_bill": egp(t), "after_returns": egp(a), "vendors": len(v)}
                                    for c, (n, t, a, v) in sorted(classes.items())}
    answered = {**OWNER_CLASSES, **(p.rules.get("classes") or {})}
    for c, (n, t, a, v) in sorted(classes.items()):
        meaning = answered.get(c)
        if meaning:
            p.checks["purchase_classes"][c]["meaning"] = meaning
            p.issue("Purchase_header", "", "", "class", c,
                    f"{n} فاتورة شراء بقيمة {egp(t)} من {len(v)} مورد: قرار المالك «{CLASS_MEANINGS[meaning]}» ← "
                    + CLASS_EFFECT[meaning], value_egp=a, kind="fixed")
        else:
            p.issue("Purchase_header", "", "", "class", c,
                    f"OWNER: {n} فاتورة شراء بقيمة {egp(t)} (بعد المرتجع {egp(a)}) من {len(v)} مورد: كاش ولا آجل ولا تحت"
                    " التصريف؟", value_egp=a, kind="review")
    # master rows whose name has no letter (units "6", "15", "16"; the money place "0000"): kept as they are
    for table, idc, cols in (("Product_units", "unit_id", ("unit_name_ar", "unit_name_en")),
                             ("Product_groups", "group_id", ("group_name_ar", "group_name_en")),
                             ("Companys", "company_id", ("co_name_ar", "co_name_en")),
                             ("Stores", "store_id", ("store_name_ar", "store_name_en"))):
        for r in ex.rows(table):
            name = next(((r.get(c) or "").strip() for c in cols if (r.get(c) or "").strip()), "")
            if not any(ch.isalpha() for ch in name):
                p.issue(table, ident(r.get(idc)), name, "name", name or "(فاضي)",
                        "اسم مش حقيقي: اتحفظ زي ما هو في الأرشيف، مش مستخدم كاسم في البرنامج", kind="review")
    from .estock_archive import secret_columns
    for c in secret_columns(ex):
        p.issue("archive", "", "", c, "(كلمة سر)", "مش محتاجينها في البرنامج: ما اتنسختش", kind="info")
    # tickets and bill numbers counted after trimming (E-Stock stores them as padded char fields)
    tk = bills = 0
    for r in ex.rows("Sales_header"):
        tk += any((r.get(c) or "").strip() for c in ("ticket_name", "ticket_id", "ticket_num"))
        bills += bool((r.get("bill_number") or "").strip())
    p.checks["tickets"] = {"invoices": len(ex.rows("Sales_header")), "with_ticket_after_trim": tk,
                           "with_bill_number_after_trim": bills}
    heads = {ident(r.get("sales_id")) for r in ex.rows("Sales_header")}
    orphan = sum(1 for r in ex.rows("Branches_sales_details") if ident(r.get("sales_id")) not in heads)
    p.checks["sales_lines_without_header"] = orphan


MONEY_TABLES = re.compile(r"gedo_fin|financ|fcs|cash|khazn|treasur|safe|bank|network|wallet|visa|insta|vodaf|mahfaz", re.I)
_NOT_MONEY_COL = re.compile(r"(^|_)(id|uid|code|no|num|number|flag|type|class|date|time|year|month|day)s?$", re.I)
_MONEY_HINT = ("money", "cash", "total", "for_", "value", "balance", "trans", "amount", "price")
_NAME_COL = re.compile(r"name", re.I)


def _money_cols(rows: list[dict]) -> list[str]:
    out = []
    for col in (rows[0].keys() if rows else []):
        if _NOT_MONEY_COL.search(col):
            continue
        vals = [r.get(col) for r in rows if (r.get(col) or "").strip()]
        nums = [dec(v) for v in vals]
        if vals and all(n is not None for n in nums) and (
                any(n != n.to_integral_value() for n in nums) or any(k in col.lower() for k in _MONEY_HINT)):
            out.append(col)
    return out


def _id_cols(rows: list[dict]) -> list[str]:
    """Columns that look like an account key (a treasury, a cash box, a network): *_id with few values."""
    out = []
    cols = list(rows[0].keys()) if rows else []
    for col in cols[1:]:                      # the first column is the row's own key (gf_id, cdc_id, ...)
        if not col.lower().endswith("_id") or col.lower().endswith("uid"):
            continue
        vals = {(r.get(col) or "").strip() for r in rows} - {""}
        if 1 <= len(vals) <= 30:
            out.append(col)
    return out


def _names_of(ex: Export, key: str) -> dict[str, str]:
    """Names for an id column (fcs_id, network_id, ...) from any table that has that column and a name column."""
    best = None
    for t in ex.tables.values():
        rows = ex.rows(t["name"])
        if not rows or key not in rows[0] or len(rows) > 500:
            continue
        ids = [ident(r.get(key)) for r in rows]
        name = next((c for c in rows[0] if _NAME_COL.search(c)), None)
        if not name or len(set(ids)) != len(ids):         # a lookup table: one row per id
            continue
        rank = (list(rows[0]).index(key) != 0, len(rows))
        if best is None or rank < best[0]:
            best = (rank, {i: (r.get(name) or "").strip() for i, r in zip(ids, rows)})
    return best[1] if best else {}


_ROLE_AR = {"drawer": "درج كاشير", "treasury": "خزنة", "bank": "بنك", "wallet": "محفظة/شبكة", "junk": "اسم غريب",
            "other": "حساب فلوس"}


def _depot_role(name: str) -> str:
    """What a Cash_depots row is, from its name as E-Stock shows it («النقدية المتاحة»): only a label for the
    report and the account mapping; every row moves either way."""
    n = normalize_text(name or "")
    if not n.strip() or not any(ch.isalpha() for ch in n):
        return "junk"
    if "نقطه بيع" in n or "نقطة بيع" in name:
        return "drawer"
    if "خزين" in n or "خزن" in n:
        return "treasury"
    if "بنك" in n:
        return "bank"
    if any(w in n for w in ("انستا", "فودافون", "اتصالات", "امان", "فيزا", "اورنج", "محفظ", "insta", "vodafone")):
        return "wallet"
    return "other"


def _plan_money_info(ex: Export, p: Plan) -> None:
    """Owner 18/11 22:05: E-Stock's treasury balance becomes the opening of the program's main treasury and
    the InstaPay / Vodafone Cash balances the openings of their own accounts (F105 builds them). E-Stock's
    schema for them is not known in advance, so every table that can hold them is shown with its source
    table and column, summed in total and per account key (a *_id column with few values), plus how shift
    closes transfer into a treasury (Cash_disk_close.cdc_trans_value by cdc_fcs_id) and the sales paid by
    network / wallet (Sales_header.network_money by network_id, returns subtracted). Nothing is posted until
    F105's service exists, and nothing is dropped: each non-zero figure is a 'review' row in data quality."""
    out = {"note": "pending: posted once by F105's opening service (source estock); nothing dropped",
           "tables": [], "shift_transfers": [], "last_shift_close": [], "sales_by_network": []}
    for t in sorted(ex.tables.values(), key=lambda t: t["name"].lower()):
        if not MONEY_TABLES.search(t["name"]):
            continue
        rows = ex.rows(t["name"])
        money, keys = _money_cols(rows), _id_cols(rows)
        entry = {"table": t["name"], "rows": len(rows), "columns": list(rows[0].keys()) if rows else [],
                 "sums": {c: egp(sum(dec(r.get(c)) or 0 for r in rows)) for c in money}, "by": {}}
        for k in keys:
            names = _names_of(ex, k)
            groups: dict[str, dict] = {}
            for r in rows:
                g = groups.setdefault(ident(r.get(k)) or "?", {c: Decimal(0) for c in money})
                for c in money:
                    g[c] += dec(r.get(c)) or 0
            entry["by"][k] = [{"id": gid, "name": names.get(gid, ""), **{c: egp(v) for c, v in g.items()}}
                              for gid, g in sorted(groups.items())]
        out["tables"].append(entry)
    trans: dict[str, Decimal] = defaultdict(Decimal)
    closes: dict[str, dict] = {}
    for r in ex.rows("Cash_disk_close"):
        trans[ident(r.get("cdc_fcs_id")) or "?"] += dec(r.get("cdc_trans_value")) or 0
        k = ident(r.get("cdc_cash_id")) or "?"
        if (r.get("insert_date") or "") >= closes.get(k, {}).get("insert_date", ""):
            closes[k] = r
    fcs = _names_of(ex, "fcs_id") or _names_of(ex, "cdc_fcs_id")
    for k, v in sorted(trans.items()):
        out["shift_transfers"].append({"source": "Cash_disk_close.cdc_trans_value by cdc_fcs_id", "fcs_id": k,
                                       "name": fcs.get(k, ""), "total": egp(v)})
    for k, r in sorted(closes.items()):
        out["last_shift_close"].append({"source": "Cash_disk_close", "cash_id": k, "at": r.get("insert_date") or "",
                                        "system_cash": egp(dec(r.get("cdc_curr_cash"))),
                                        "counted_cash": egp(dec(r.get("cdc_act_cash")))})
    nets = _names_of(ex, "network_id")
    tot: dict[str, Decimal] = defaultdict(Decimal)
    for table, sign in (("Sales_header", 1), ("Back_sales_header", -1)):
        for r in ex.rows(table):
            v = dec(r.get("network_money"))
            if v:
                tot[ident(r.get("network_id")) or "?"] += sign * v
    for k, v in sorted(tot.items()):
        out["sales_by_network"].append({"source": "Sales_header.network_money - Back_sales_header.network_money",
                                        "network_id": k, "name": nets.get(k, ""), "total": egp(v)})
    # E-Stock's money places (treasuries, wallets, banks): Cash_depots, one row each (manager 22:15)
    depots = []
    rows = ex.rows("Cash_depots")
    if rows:
        cols = list(rows[0])
        pick = lambda *keys: next((c for c in cols if any(k in c.lower() for k in keys)), None)   # noqa: E731
        idc, namec, classc = cols[0], pick("name"), pick("class", "type")
        balc = pick("balance", "current", "money", "total")
        closes = {}
        for c in ex.rows("Cash_disk_close"):
            k = ident(c.get("cdc_cash_id"))
            if (c.get("insert_date") or "") >= closes.get(k, ""):
                closes[k] = c.get("insert_date") or ""
        for r in rows:
            bal = dec(r.get(balc)) if balc else None
            name = (r.get(namec) or "").strip() if namec else ""
            role = _depot_role(name)
            d = {"source": "Cash_depots", "estock_id": ident(r.get(idc)), "name": name, "role": role,
                 "class": (r.get(classc) or "").strip() if classc else "",
                 "balance": egp(bal) if bal is not None else None, "balance_column": balc,
                 "exact_piastres": bal is not None and exact_piasters(bal) is not None, "_bal": bal,
                 "_raw": r.get(balc) if balc else None}
            if role == "drawer":
                d["last_close"] = closes.get(d["estock_id"]) or None
            depots.append(d)
        # owner 19/11: what each depot becomes (F105 / #342 posts it; nothing here posts money)
        used = [d for d in depots if d["role"] == "drawer" and d.get("last_close")]
        for d in depots:
            bal, name, raw_bal = d.pop("_bal"), d["name"], d.pop("_raw", None)
            if d["role"] == "junk":
                d["action"] = "no_account"          # «0000»: almost nothing; its history stays in the archive
                if bal:
                    p.issue("Cash_depots", d["estock_id"], name, balc or "balance", d["balance"],
                            f"OWNER: «{name}» مالوش حساب في البرنامج (قرار المالك) وفيه رصيد {d['balance']}",
                            value_egp=bal, kind="review")
                else:
                    p.issue("Cash_depots", d["estock_id"], name, balc or "balance", d["balance"] or "0",
                            f"«{name}» مالوش حساب في البرنامج (قرار المالك)؛ رصيده صفر وتاريخه في الأرشيف", kind="info")
                continue
            if d["role"] == "drawer" and len(used) == 1 and d is used[0]:
                d["action"] = "first_shift_opening"  # the shift drawer: not an account
                p.issue("Cash_depots", d["estock_id"], name, "last_close", d.get("last_close") or "",
                        f"«{name}» درج الشيفت: مش حساب؛ ليلة النقل يتقفل شيفت إي ستوك الأول ورصيده ({d['balance']})"
                        " يبقى نقدية أول شيفت في البرنامج", value_egp=bal, kind="review")
                continue
            if d["role"] == "drawer" and len(used) != 1:
                p.issue("Cash_depots", d["estock_id"], name, "last_close", ", ".join(x["estock_id"] for x in used) or "-",
                        "OWNER: مش واضح أنهي درج هو درج الشيفت (اتقفل فيه شيفتات)", value_egp=bal, kind="review")
            d["action"] = "account_stopped" if "موقوف" in name else "account"
            if d["role"] == "treasury":
                d["reference_only"] = True      # owner 20/11 00:50: not real cash; the account starts at zero
                d["piasters"] = 0               # the account is made, no opening is posted
                p.issue("Cash_depots", d["estock_id"], name, balc or "balance", d["balance"] or "?",
                        f"«{name}» (خزنة): رصيدها في إي ستوك {d['balance']} ج مرجع بس — قرار المالك: مش فلوس حقيقية"
                        " (مدفوعات الموردين والمخازن اتسجلت منها، والإيداعات والإيجار والمرتبات ما اتسجلتش)؛"
                        " حسابها في البرنامج بيبدأ بصفر، ودرج أول شيفت = اللي المالك يعدّه ليلة النقل",
                        kind="info")
                continue
            # what the account opens with: a fraction of a piaster is rounded half up and listed (owner 19/11),
            # or stops the move with --no-round-piastres; never rounded silently (Codex on #381)
            d["piasters"] = _balance_piastres(p, "Cash_depots", d["estock_id"], name, balc or "balance",
                                              raw_bal, bal) if bal is not None else None    # unknown: never a zero
            p.issue("Cash_depots", d["estock_id"], name, balc or "balance", d["balance"] or "?",
                    f"«{name}» ({_ROLE_AR[d['role']]}): حساب لوحده برصيده وتاريخه"
                    + ("، متوقف" if d["action"] == "account_stopped" else "") + " بخدمة F105 (لسه ما اتنقلش)",
                    value_egp=bal, kind="review")
    out["cash_depots"] = depots
    p.checks["money_info"] = out
    for t in out["tables"]:
        if t["table"].lower() == "cash_depots":      # one line per depot below, not its column total
            continue
        for col, v in t["sums"].items():
            if Decimal(v):
                p.issue(t["table"], "", "", col, v, "رصيد فلوس محتمل (خزنة أو محفظة): لسه ما اتنقلش، مستني خدمة"
                        " حسابات الفلوس (F105) والمالك يأكد أنهي رقم", value_egp=Decimal(v), kind="review")
    for n in out["sales_by_network"]:
        p.issue("Sales_header", n["network_id"], n["name"], "network_money", n["total"],
                "مبيعات على شبكة/محفظة (للمطابقة مع رصيد المحفظة): مستني F105", value_egp=Decimal(n["total"]),
                kind="info")


# ---------------------------------------------------------------- the owner's confirmation sheet
SHEET_HEAD = ["النوع", "رقم إي ستوك", "كود إي ستوك", "الاسم", "رصيد إي ستوك", "الرصيد المؤكد",
              "حد الآجل في إي ستوك", "حد الآجل المؤكد", "آخر فاتورة", "آخر دفعة"]
_KIND_AR = {"supplier": "مورد", "customer": "عميل"}


def write_openings(plan: Plan, path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "الأرصدة"
    ws.sheet_view.rightToLeft = True
    ws.append(SHEET_HEAD)
    rows = [d for d in plan.suppliers + plan.customers]
    rows.sort(key=lambda d: (-d["estock_balance"], d["kind"], d["name"]))
    for d in rows:
        ws.append([_KIND_AR[d["kind"]], d["estock_id"], d["code"], d["name"], d["estock_balance"] / 100, None,
                   d.get("estock_limit") if d["kind"] == "customer" else None, None,
                   d.get("last_invoice"), d.get("last_payment")])
    for col, w in zip("ABCDEFGHIJ", (8, 12, 12, 36, 16, 16, 18, 18, 14, 14)):
        ws.column_dimensions[col].width = w
    from ..core.xlsx_safe import as_text
    as_text(wb)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def read_confirm(path: Path) -> dict:
    from ..purchasing.importers import files
    sheets = files.read_excel_sheets(Path(path).read_bytes())
    rows = sheets[0][1] if sheets else []
    head = [str(c or "").strip() for c in (rows[0] if rows else [])]
    try:
        ik, ii, ie, ib, il = (head.index(h) for h in ("النوع", "رقم إي ستوك", "رصيد إي ستوك", "الرصيد المؤكد",
                                                      "حد الآجل المؤكد"))
    except ValueError:
        raise ValidationFailed("ملف التأكيد لازم يكون نفس ملف openings-to-confirm.xlsx (الأعمدة ناقصة)")
    kinds = {v: k for k, v in _KIND_AR.items()}
    out: dict = {}
    for n, r in enumerate(rows[1:], start=2):
        r = list(r) + [None] * len(head)
        kind = kinds.get(str(r[ik] or "").strip())
        if not kind:
            continue
        eid = ident(r[ii])
        got = {}
        for key, j in (("balance", ib), ("limit", il)):
            v = r[j]
            if v in (None, ""):
                continue
            d = dec(str(v).replace(",", ""))
            if d is None or (key == "limit" and d < 0) or exact_piasters(d) is None:
                raise ValidationFailed(f"ملف التأكيد سطر {n}: قيمة مش صحيحة «{v}» (جنيه وقروش بس)")
            got[key] = exact_piasters(d)
        if got:      # the E-Stock balance the owner saw: a later change makes the confirmation stale
            d = dec(str(r[ie] if r[ie] is not None else "").replace(",", ""))
            if d is None or exact_piasters(d) is None:
                raise ValidationFailed(f"ملف التأكيد سطر {n}: خانة «رصيد إي ستوك» فاضية أو مش رقم")
            got["seen"] = exact_piasters(d)
        if (kind, eid) in out:
            raise ValidationFailed(f"ملف التأكيد سطر {n}: {eid} مكرر")
        out[(kind, eid)] = got
    return {"rows": out, "sha": hashlib.sha256(Path(path).read_bytes()).hexdigest()}


# ---------------------------------------------------------------- applying
# Codex on #381: inventory adjustments, counts and the average cost do not tell the hospital's batches from the
# pharmacy's yet, so for launch the hospital's own store stays out of operational stock (listed in full in
# hospital-stock.csv, as before). 0039 and the sale guard are in place; switch on when those paths filter by owner.
HOSPITAL_BATCHES = False


def _has_money(db: Database) -> bool:
    """The candidate schema (0038, money accounts) and its service: E-Stock's money places become accounts."""
    try:
        from ..finance import money  # noqa: F401
    except ImportError:
        return False
    return bool(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='money_accounts'"))


def _has_batch_owner(db: Database) -> bool:
    """0039: batches carry who owns them, so the hospital's own stock can move as hospital-owned batches."""
    return any(r["name"] == "owner" for r in db.all("PRAGMA table_info(batches)"))


# The Arabic noun the owner reads for each table a refusal can name; the table name itself is English (M-064d).
TABLE_AR = {"items": "الأصناف", "customers": "العملاء", "suppliers": "الموردين",
            "cash_movements": "حركات الخزنة", "purchase_invoices": "فواتير الشراء", "expenses": "المصروفات"}
# Every refusal here ends with the same next step: the transfer goes into a new, empty database, and support can
# be asked before anything is done.
NEXT_STEP = ("اللي تعمله: خد نسخة احتياطية من القاعدة اللي عندك، وابدأ النقل على قاعدة جديدة فاضية "
             "(زي ليلة الإطلاق)؛ ولو مش واضح، ابعت الرسالة دي للدعم.")


def _refused(reason: str) -> str:
    """A refusal the owner reads: what the database holds, the rule, and what he can do next (M-064d)."""
    return reason.rstrip(". ") + ". " + NEXT_STEP


def refusal(db: Database, ctx: Context, export_sha: str | None) -> str | None:
    """Only into a new database (launch night), or the same export again (resume after a failure).
    export_sha None: the export is not read yet (before the rehearsal reads it), so only the database is checked;
    the run itself checks again with the export's real fingerprint."""
    # An empty draft is what opening the sale screen leaves behind; it holds no sale and does not block.
    if db.one("SELECT 1 FROM sales s WHERE s.org_id=? AND NOT (s.status='draft' AND NOT EXISTS"
              " (SELECT 1 FROM sale_lines l WHERE l.sale_id=s.id)) LIMIT 1", (ctx.org_id,)):
        return _refused("قاعدة البيانات فيها فواتير بيع: النقل من إي ستوك يكون على قاعدة جديدة بس."
                        " مفيش أي شيء اتكتب")
    ours = "(SELECT id FROM import_runs WHERE org_id=? AND source_system='estock_db' AND status='applied')"
    if db.one("SELECT 1 FROM stock_movements WHERE org_id=? AND NOT (coalesce(ref_type,'')='import_run' AND"
              f" ref_id IN {ours}) LIMIT 1", (ctx.org_id, ctx.org_id)):
        return _refused("قاعدة البيانات فيها حركات مخزون: النقل من إي ستوك يكون على قاعدة جديدة بس."
                        " مفيش أي شيء اتكتب")
    for table, what in (("customer_ledger", "حركات في حسابات العملاء"), ("supplier_ledger", "حركات في حسابات الموردين")):
        if db.one(f"SELECT 1 FROM {table} WHERE org_id=? AND coalesce(ref_id,'') NOT IN {ours} LIMIT 1",
                  (ctx.org_id, ctx.org_id)):
            return _refused(f"قاعدة البيانات فيها {what} مش من النقل ده: مفيش أي شيء اتكتب")
    if db.one("SELECT 1 FROM audit_log WHERE org_id=? AND action='estock.opening_confirm' LIMIT 1", (ctx.org_id,)):
        # the owner confirmed balances in the program (even with no difference, #339 review): the import is closed
        return _refused("الأرصدة الافتتاحية اتأكدت من البرنامج: النقل من إي ستوك اتقفل. مفيش أي شيء اتكتب")
    for table in ("cash_movements", "purchase_invoices", "expenses"):
        mine = (f" AND id NOT IN (SELECT target_id FROM import_rows WHERE target_id IS NOT NULL AND run_id IN {ours})"
                if table == "purchase_invoices" else "")
        if db.one(f"SELECT 1 FROM {table} WHERE org_id=?{mine} LIMIT 1",
                  (ctx.org_id, ctx.org_id) if mine else (ctx.org_id,)):
            return _refused(f"قاعدة البيانات فيها {TABLE_AR[table]} مش من النقل ده: النقل من إي ستوك يكون"
                            " على قاعدة جديدة بس. مفيش أي شيء اتكتب")
    if _has_money(db) and db.one("SELECT 1 FROM money_movements WHERE org_id=? AND NOT (kind='opening' AND"
                                 " coalesce(ref_id,'') LIKE 'Cash_depots:%') LIMIT 1", (ctx.org_id,)):
        return _refused("قاعدة البيانات فيها حركات في حسابات الفلوس مش من النقل ده: النقل من إي ستوك يكون"
                        " على قاعدة جديدة بس. مفيش أي شيء اتكتب")
    for table in ("items", "customers", "suppliers"):
        if db.one(f"SELECT 1 FROM {table} t WHERE t.org_id=? AND t.id NOT IN (SELECT target_id FROM import_rows"
                  f" WHERE target_id IS NOT NULL AND run_id IN {ours}) LIMIT 1", (ctx.org_id, ctx.org_id)):
            return _refused(f"قاعدة البيانات فيها بيانات ({TABLE_AR[table]}) مش من النقل ده: النقل من إي ستوك"
                            " يكون على قاعدة جديدة بس. مفيش أي شيء اتكتب")
    for r in db.all("SELECT options FROM import_runs WHERE org_id=? AND source_system='estock_db' AND status='applied'",
                    (ctx.org_id,)):
        o = json.loads(r["options"] or "{}")
        if export_sha is not None and o.get("export_sha") and o["export_sha"] != export_sha:
            return _refused("قاعدة البيانات فيها نقل من تصدير تاني لإي ستوك؛ نفس التصدير بس ينفع يكمّل."
                            " مفيش أي شيء اتكتب")
    return None


def _step(db: Database, ctx: Context, kind: str, step: str, sha: str, export_sha: str, label: str, fn) -> tuple[str, bool]:
    done = db.one("SELECT id FROM import_runs WHERE org_id=? AND kind=? AND file_sha256=? AND status='applied'",
                  (ctx.org_id, kind, sha))
    if done:
        return done["id"], True
    for r in db.all("SELECT options FROM import_runs WHERE org_id=? AND kind=? AND source_system=? AND status='applied'",
                    (ctx.org_id, kind, SOURCE)):
        if json.loads(r["options"] or "{}").get("step") == step:
            raise Conflict(f"خطوة {step} اتطبقت قبل كده ببيانات مختلفة؛ مفيش أي شيء اتكتب", code="estock_db_step_differs")
    run_id = new_id()
    with db.transaction():
        db.execute("INSERT INTO import_runs (id, org_id, branch_id, kind, source_system, filename, file_sha256,"
                   " mapping, options, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (run_id, ctx.org_id, ctx.branch_id, kind, SOURCE, label[:200], sha, "{}",
                    json.dumps({"step": step, "export_sha": export_sha}), ctx.user_id))
        rows, report = fn(run_id)
        for n, (raw, target) in enumerate(rows, start=1):
            db.execute("INSERT INTO import_rows (id, run_id, row_no, raw, data, action, target_id) VALUES (?,?,?,?,?,?,?)",
                       (new_id(), run_id, n, json.dumps(raw, ensure_ascii=False, default=str), "{}", "create", target))
        from ..core.accounts import iso, utcnow
        db.execute("UPDATE import_runs SET status='applied', applied_by=?, applied_at=?, report=? WHERE id=?",
                   (ctx.user_id, iso(utcnow()), json.dumps(report, ensure_ascii=False, default=str), run_id))
        audit.record(db, ctx, "import.apply", "import_run", run_id, after={"source": SOURCE, "step": step, **report})
    return run_id, False


def _map(db: Database, run_id: str, key: str) -> dict[str, str]:
    return {json.loads(r["raw"])[key]: r["target_id"] for r in
            db.all("SELECT raw, target_id FROM import_rows WHERE run_id=?", (run_id,))}


def apply_plan(db: Database, ctx: Context, plan: Plan, ex: Export, *, packs_sha: str = "", confirm_sha: str = "") -> dict:
    ctx.require("items.import")
    ctx.require("items.write")
    ctx.require("inventory.adjust")
    ctx.require("suppliers.write")
    ctx.require("customers.manage")
    if plan.blocking:
        raise ValidationFailed(f"فيه {len(plan.blocking)} مشكلة محتاجة قرار قبل النقل (data-quality)", code="blocking")
    if any(item.get("public_price") is not None for item in plan.items) or any(
            batch.get("batch_price") is not None for batch in plan.stock):
        ctx.require("items.price")
    esha = ex.source_sha()
    why = refusal(db, ctx, esha)
    if why:
        raise Conflict(why, code="estock_db_refused")
    label = f"estock-db {ex.instance}/{ex.database}"
    runs, resumed = {}, []

    def H(*parts):
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    # 1) items
    items_sha = H("items", ex.sha("Products", "Companys"), packs_sha)

    def do_items(run_id):
        rows, refused = [], []
        for it in plan.items:
            f = {k: it[k] for k in ("code", "name_en", "name_ar", "active_ingredient", "manufacturer", "is_drug",
                                     "pack_size", "public_price", "pack_unit_name", "base_unit_name")
                 if it.get(k) is not None}
            if it.get("impossible_price") is not None:
                # nothing is skipped in a migration: the item and its stock transfer, the price is stored empty,
                # and the impossible value is recorded for the reconciliation report
                refused.append({"code": it["code"], "value": it["impossible_price"]})
            if it["inactive"]:
                f["status"] = "inactive"
            try:
                iid = catalog.create_item(db, ctx, f, force=True, source="import")
            except Conflict as e:
                if e.code != "duplicate_item":
                    raise
                iid = catalog.create_item(db, ctx, f, force=True, source="import", dedupe_suffix=it["code"])
            for bc in it["barcodes"]:
                catalog.add_barcode(db, ctx, iid, bc)
            rows.append(({"product_id": it["product_id"], "code": it["code"], "extras": it.get("extras", {})}, iid))
        return rows, {"items": len(rows), "barcodes": sum(len(i["barcodes"]) for i in plan.items),
                      "refused_price": refused}
    runs["items"], r = _step(db, ctx, "items", "items", items_sha, esha, label, do_items)
    resumed += ["items"] if r else []
    matching.invalidate(ctx.org_id)
    item_map = _map(db, runs["items"], "product_id")

    # 2) suppliers, 3) customers: E-Stock balances as the opening
    def do_parties(kind):
        def fn(run_id):
            rows, total = [], 0
            for d in (plan.suppliers if kind == "supplier" else plan.customers):
                if kind == "supplier":
                    pid = catalog.create_supplier(db, ctx, name=d["name"], phone=d.get("phone"))
                    if d["estock_balance"]:
                        db.execute("INSERT INTO supplier_ledger (id, org_id, supplier_id, amount, kind, ref_id, note,"
                                   " created_by) VALUES (?,?,?,?, 'opening', ?, 'رصيد افتتاحي من إي ستوك', ?)",
                                   (new_id(), ctx.org_id, pid, d["estock_balance"], run_id, ctx.user_id))
                else:
                    from ..sales.service import Sales
                    ph = d["phones"] + [None, None, None]
                    pid = Sales(db).create_customer(ctx, name=d["name"], phone=ph[0], phone2=ph[1], phone3=ph[2],
                                                    credit_limit=d["limit"], notes=d["notes"], name_alt=d["alt"],
                                                    address1=d["address"])
                    if d["estock_balance"]:
                        db.execute("INSERT INTO customer_ledger (id, org_id, customer_id, amount, kind, ref_id, note,"
                                   " created_by) VALUES (?,?,?,?, 'adjustment', ?, 'رصيد افتتاحي من إي ستوك', ?)",
                                   (new_id(), ctx.org_id, pid, d["estock_balance"], run_id, ctx.user_id))
                total += d["estock_balance"]
                # owner 21/11: a party is never hidden for E-Stock's flags; their raw values stay in the import row
                rows.append(({"estock_id": d["estock_id"], "code": d["code"], "estock_flags": d.get("flags") or {}}, pid))
            return rows, {"parties": len(rows), "balance_total": total}
        return fn
    runs["suppliers"], r = _step(db, ctx, "suppliers", "suppliers", H("suppliers", ex.sha("Vendor")), esha, label,
                                 do_parties("supplier"))
    resumed += ["suppliers"] if r else []
    runs["customers"], r = _step(db, ctx, "customers", "customers", H("customers", ex.sha("Customer")), esha, label,
                                 do_parties("customer"))
    resumed += ["customers"] if r else []

    # 3b) E-Stock staff as stopped users (no password is ever copied; a random one nobody knows)
    if plan.employees:
        def do_employees(run_id):
            import secrets
            from ..core import people
            rows = []
            for e in plan.employees:
                uid = people.add_user(db, ctx, username=f"estock-{e['estock_id']}", full_name=e["name"],
                                      password=secrets.token_urlsafe(24) + "aA1!", role_code="assistant")
                people.set_active(db, ctx, uid, False)
                rows.append(({"estock_id": e["estock_id"], "name": e["name"]}, uid))
            return rows, {"employees": len(rows)}
        runs["employees"], r = _step(db, ctx, "customers", "employees", H("employees", ex.sha(*(
            [t["name"] for t in ex.tables.values() if t["name"].lower() in ("employee", "employees", "emp")]))), esha,
            label, do_employees)
        resumed += ["employees"] if r else []

    # 3c) parked purchase invoices as drafts
    if any(x["ok"] for x in plan.parked):
        sup_map = _map(db, runs["suppliers"], "estock_id")

        def do_parked(run_id):
            from ..purchasing.service import Purchasing
            pur, rows = Purchasing(db), []
            for x in plan.parked:
                if not x["ok"]:
                    continue
                iid = pur.create_manual(ctx, supplier_id=sup_map[x["vendor_id"]])
                v = pur.get(ctx, iid)["invoice"]["version"]
                pur.update_header(ctx, iid, {"invoice_no": x["bill_number"] or f"E-Stock {x['estock_id']}",
                                             "invoice_date": x["day"], "declared_total": x["total"],
                                             "notes": f"فاتورة متعلقة من إي ستوك رقم {x['estock_id']}"}, v)
                rows.append(({"estock_id": x["estock_id"]}, iid))
            return rows, {"drafts": len(rows)}
        runs["parked"], r = _step(db, ctx, "suppliers", "parked_purchases", H("parked", ex.sha("Purchase_header")),
                                  esha, label, do_parked)
        resumed += ["parked"] if r else []

    # 4) opening stock
    src = plan.stock_source["decision"]["key"]
    stock_sha = H("stock", ex.sha(src.split(":")[0]), src, ",".join(plan.stock_source["chosen_stores"]), items_sha)

    def do_stock(run_id):
        rows, units = [], 0
        for s in plan.stock:
            iid = item_map[s["product_id"]]
            bid = inventory.get_or_create_batch(db, ctx, iid, s.get("batch_no"), *printed_month(s["expiry"], "day"))
            if bid and s.get("batch_price") is not None:     # the legal price printed on this batch
                db.execute("UPDATE batches SET public_price=? WHERE id=? AND org_id=? AND public_price IS NULL",
                           (s["batch_price"], bid, ctx.org_id))
            inventory.post_movement(db, ctx, item_id=iid, qty_delta=s["units"], movement_type="opening", batch_id=bid,
                                    unit_cost=s["unit_cost"], ref_type="import_run", ref_id=run_id,
                                    ref_line_id=s["eid"], note="رصيد افتتاحي من إي ستوك")
            units += s["units"]
            rows.append(({"pa_id": s["eid"], "product_id": s["product_id"], **s.get("raw", {})}, iid))
        return rows, {"stock_rows": len(rows), "units": units, "source": src}
    runs["stock"], r = _step(db, ctx, "opening_stock", "stock", stock_sha, esha, label, do_stock)
    resumed += ["stock"] if r else []
    if not r:
        try:
            from ..recalls.service import Recalls
            Recalls(db).match_new_batches(ctx)
        except Exception:   # alerting must never undo an applied import
            import logging
            logging.getLogger("pharm.recalls").exception("recall matching failed")

    # 4b) the hospital's own store (owner 19/11): hospital-owned batches, never the pharmacy's stock (0039)
    hosp = [h for h in plan.hospital if h.get("units")]
    if hosp and HOSPITAL_BATCHES and _has_batch_owner(db):
        def do_hospital(run_id):
            rows, units = [], 0
            for h in hosp:
                iid = item_map[h["product_id"]]
                bid = inventory.get_or_create_batch(db, ctx, iid, h["batch_no"], *printed_month(h["expiry"], "day"),
                                                    owner="hospital")
                db.execute("UPDATE batches SET owner='hospital' WHERE id=? AND org_id=?", (bid, ctx.org_id))
                inventory.post_movement(db, ctx, item_id=iid, qty_delta=h["units"], movement_type="opening",
                                        batch_id=bid, unit_cost=h["unit_cost"], ref_type="import_run", ref_id=run_id,
                                        ref_line_id=h["pa_id"], note="رصيد افتتاحي من إي ستوك: ملك المستشفى")
                units += h["units"]
                rows.append(({"pa_id": h["pa_id"], "product_id": h["product_id"], "store_id": h["store_id"],
                              "owner": "hospital", **h.get("raw", {})}, iid))
            return rows, {"hospital_rows": len(rows), "units": units}
        runs["hospital"], r = _step(db, ctx, "opening_stock", "hospital_stock",
                                    H("hospital", ex.sha(src.split(":")[0]), items_sha), esha, label, do_hospital)
        resumed += ["hospital"] if r else []

    # 4c) E-Stock's money places (owner 19/11, F105): each account place becomes an account with its opening
    depots = [d for d in (plan.checks.get("money_info") or {}).get("cash_depots", [])
              if d.get("action") in ("account", "account_stopped")]
    if depots and _has_money(db):
        from ..finance import money

        def do_money(run_id):
            rows, total, treasury = [], 0, False
            for d in depots:
                role = d.get("role")
                kind = {"treasury": "treasury", "bank": "bank", "wallet": "wallet"}.get(role, "other")
                if kind == "treasury":
                    kind, treasury = ("other", True) if treasury else ("treasury", True)   # one main treasury
                aid = money.ensure_account(db, ctx, kind=kind, name=d["name"], source_ref=f"estock:{d['estock_id']}",
                                           is_active=d["action"] != "account_stopped")
                if d.get("reference_only"):               # the treasury: E-Stock's figure is a reference only
                    rows.append(({"estock_id": d["estock_id"], "name": d["name"], "piasters": 0,
                                  "reference_only": True}, aid))
                    continue
                if d.get("piasters") is None:            # run() blocks this before anything is written
                    raise ValidationFailed(f"رصيد «{d['name']}» مش مقروء", code="blocking")
                money.post_opening(db, ctx, f"estock:{d['estock_id']}", d["piasters"], source="estock",
                                   source_ref=f"Cash_depots:{d['estock_id']}", note=f"«{d['name']}» في إي ستوك")
                total += d["piasters"]
                rows.append(({"estock_id": d["estock_id"], "name": d["name"], "piasters": d["piasters"]}, aid))
            return rows, {"accounts": len(rows), "opening_total": total}
        runs["money"], r = _step(db, ctx, "customers", "money", H("money", ex.sha("Cash_depots")), esha, label, do_money)
        resumed += ["money"] if r else []

    # 5) the owner's confirmed balances: difference = opening adjustment
    adj = [d for d in plan.suppliers + plan.customers if d["adjustment"] or (d["kind"] == "customer" and confirm_sha)]
    if confirm_sha:
        sup_map, cus_map = _map(db, runs["suppliers"], "estock_id"), _map(db, runs["customers"], "estock_id")

        def do_confirm(kind):
            def fn(run_id):
                rows, total = [], 0
                for d in adj:
                    if d["kind"] != kind:
                        continue
                    pid = (sup_map if kind == "supplier" else cus_map)[d["estock_id"]]
                    if kind == "customer":
                        cur = db.one("SELECT credit_limit FROM customers WHERE id=? AND org_id=?",
                                     (pid, ctx.org_id))["credit_limit"]
                        if d["limit"] != cur:
                            db.execute("UPDATE customers SET credit_limit=? WHERE id=? AND org_id=?", (d["limit"], pid, ctx.org_id))
                            audit.record(db, ctx, "customer.update", "customer", pid, before={"credit_limit": cur},
                                         after={"credit_limit": d["limit"]})
                    if d["adjustment"]:
                        table = "supplier_ledger" if kind == "supplier" else "customer_ledger"
                        col = "supplier_id" if kind == "supplier" else "customer_id"
                        db.execute(f"INSERT INTO {table} (id, org_id, {col}, amount, kind, ref_id, note, created_by)"
                                   " VALUES (?,?,?,?, 'adjustment', ?, 'تسوية افتتاحية: الرصيد اللي أكده المالك', ?)",
                                   (new_id(), ctx.org_id, pid, d["adjustment"], run_id, ctx.user_id))
                        total += d["adjustment"]
                    rows.append(({"estock_id": d["estock_id"], "adjustment": d["adjustment"]}, pid))
                return rows, {"adjusted": sum(1 for d in adj if d["kind"] == kind and d["adjustment"]),
                              "adjustment_total": total}
            return fn
        runs["confirm_suppliers"], r = _step(db, ctx, "suppliers", "confirm", H("confirm-s", confirm_sha, runs["suppliers"]),
                                             esha, label, do_confirm("supplier"))
        resumed += ["confirm_suppliers"] if r else []
        runs["confirm_customers"], r = _step(db, ctx, "customers", "confirm", H("confirm-c", confirm_sha, runs["customers"]),
                                             esha, label, do_confirm("customer"))
        resumed += ["confirm_customers"] if r else []
    return {"runs": runs, "resumed": resumed}


# ---------------------------------------------------------------- reconciliation
def _refused_prices(db: Database, ctx: Context, run_id) -> list:
    """The impossible prices an items run recorded (item code and value), read for this organisation only."""
    if not run_id:
        return []
    row = db.one("SELECT report FROM import_runs WHERE id=? AND org_id=?", (run_id, ctx.org_id))
    return json.loads((dict(row).get("report") if row else None) or "{}").get("refused_price") or []


def reconcile(db: Database, ctx: Context, plan: Plan, runs: dict, ex: Export, archive_counts: dict | None) -> dict:
    out: dict = {"mismatches": []}
    mm = out["mismatches"]
    item_map = _map(db, runs["items"], "product_id")
    prog: dict[str, list] = defaultdict(lambda: [0, Decimal(0)])
    for r in db.all("SELECT item_id, qty_delta, unit_cost FROM stock_movements WHERE org_id=? AND ref_type='import_run'"
                    " AND ref_id=?", (ctx.org_id, runs["stock"])):
        prog[r["item_id"]][0] += r["qty_delta"]
        prog[r["item_id"]][1] += r["qty_delta"] * (Decimal(r["unit_cost"]) if r["unit_cost"] else 0)
    tot = {k: Decimal(0) for k in ("raw_units", "raw_cost", "planned_cost", "program_cost", "listed_cost")}
    tot["planned_units"] = tot["program_units"] = 0
    seen_items = set()
    for pid, t in plan.per_item.items():
        iid = item_map.get(pid)
        seen_items.add(iid)
        pu, pc = prog.get(iid, (0, Decimal(0))) if iid else (0, Decimal(0))
        for k in ("raw_units", "raw_cost", "planned_cost", "listed_cost"):
            tot[k] += t[k]
        tot["planned_units"] += t["planned_units"]
        tot["program_units"] += pu
        tot["program_cost"] += pc
        why = []
        if pu != t["planned_units"] or abs(pc - t["planned_cost"]) >= HALF_PIASTER:
            why.append(f"البرنامج {pu} وحدة / {egp(pc)} ج، المفروض {t['planned_units']} / {egp(t['planned_cost'])}")
        # the program keeps the cost per base unit to 6 decimals: at most half a millionth per unit can differ
        tol = HALF_PIASTER + t["planned_units"] * COST_Q / 2
        if abs(t["raw_units"] + t["listed_units"] - t["planned_units"]) > NOISE * 10 or \
                abs(t["raw_cost"] + t["listed_cost"] - t["planned_cost"]) >= tol:
            why.append(f"إي ستوك {t['raw_units'].normalize()} وحدة / {egp(t['raw_cost'])} ج والفرق مش متسجل في التقرير")
        if why:
            per = (t["planned_cost"] / t["planned_units"]) if t["planned_units"] else \
                (t["raw_cost"] / t["raw_units"] if t["raw_units"] else Decimal(0))
            value = abs(pc - t["planned_cost"]) + abs(t["raw_cost"] + t["listed_cost"] - t["planned_cost"]) + \
                (abs(pu - t["planned_units"]) + abs(t["raw_units"] + t["listed_units"] - t["planned_units"])) * abs(per)
            mm.append({"what": "stock", "code": t["code"], "name": t["name"], "detail": "؛ ".join(why), "value": value})
    for iid, (pu, pc) in prog.items():
        if iid not in seen_items:
            mm.append({"what": "stock", "code": iid, "name": "", "detail": f"رصيد في البرنامج مش في إي ستوك: {pu}",
                       "value": abs(pc)})
    out["stock"] = {"items_with_stock": len(plan.per_item), "rows_posted": len(plan.stock),
                    "estock_units": str(tot["raw_units"].normalize()), "estock_cost": egp(tot["raw_cost"]),
                    "planned_units": tot["planned_units"], "planned_cost": egp(tot["planned_cost"]),
                    "program_units": tot["program_units"], "program_cost": egp(tot["program_cost"]),
                    "cost_difference_listed_in_data_quality": egp(tot["listed_cost"]),
                    "cost_difference_from_unit_cost_rounding": egp(tot["planned_cost"] - tot["raw_cost"] - tot["listed_cost"])}
    if inventory.verify_balances(db, ctx.org_id):
        mm.append({"what": "stock", "code": "", "name": "", "detail": "أرصدة المخزن مش مطابقة لدفتر الحركات", "value": Decimal(0)})
    n_items = db.one("SELECT count(*) n FROM items WHERE org_id=?", (ctx.org_id,))["n"]
    refused_price = _refused_prices(db, ctx, runs.get("items"))
    for bad in refused_price:      # the item itself transferred with its stock; only its price is left empty
        mm.append({"what": "items", "code": str(bad.get("code") or ""), "name": "",
                   "detail": f"سعر مستحيل في إي ستوك: {bad.get('value')}. الصنف والرصيد اتنقلوا والسعر اتساب فاضي",
                   "value": Decimal(0)})
    if n_items != len(plan.items) or len(item_map) != len(plan.items):
        mm.append({"what": "items", "code": "", "name": "", "detail": f"الأصناف {n_items}، إي ستوك {len(plan.items)}", "value": Decimal(0)})
    # active counts too (launch day 21/11: a wrong deleted/active reading made almost every item inactive while
    # the total still matched)
    n_active = db.one("SELECT count(*) n FROM items WHERE org_id=? AND status='active'", (ctx.org_id,))["n"]
    e_active = sum(not it["inactive"] for it in plan.items)
    if n_active != e_active:
        mm.append({"what": "items", "code": "", "name": "",
                   "detail": f"الأصناف الشغالة {n_active}، إي ستوك {e_active}", "value": Decimal(0)})
    out["items"] = {"estock": len(plan.items), "program": n_items, "estock_active": e_active, "program_active": n_active}
    for kind, table, ltable, col, parties in (("suppliers", "suppliers", "supplier_ledger", "supplier_id", plan.suppliers),
                                             ("customers", "customers", "customer_ledger", "customer_id", plan.customers)):
        n = db.one(f"SELECT count(*) n FROM {table} WHERE org_id=?", (ctx.org_id,))["n"]
        bal = {r["k"]: r["b"] for r in db.all(f"SELECT {col} k, sum(amount) b FROM {ltable} WHERE org_id=? GROUP BY {col}",
                                               (ctx.org_id,))}
        m = _map(db, runs[kind], "estock_id")
        for d in parties:
            got = bal.get(m.get(d["estock_id"]), 0)
            if got != d["balance"]:
                mm.append({"what": kind, "code": d["code"], "name": d["name"],
                           "detail": f"الرصيد في البرنامج {egp(Decimal(got) / 100)}، المفروض {egp(Decimal(d['balance']) / 100)}",
                           "value": abs(Decimal(got - d["balance"]) / 100)})
        if n != len(parties):
            mm.append({"what": kind, "code": "", "name": "", "detail": f"العدد {n}، إي ستوك {len(parties)}", "value": Decimal(0)})
        internal = [d for d in parties if d.get("internal")]
        out[kind + "_internal"] = [{"name": d["name"], "estock_id": d["estock_id"],
                                    "balance": egp(Decimal(d["balance"]) / 100)} for d in internal]
        out[kind] = {"estock": len(parties), "program": n,
                     "internal_accounts": len(internal),
                     "internal_balance_total": egp(Decimal(sum(d["balance"] for d in internal)) / 100),
                     "real_balance_total": egp(Decimal(sum(d["balance"] for d in parties if not d.get("internal"))) / 100),
                     "estock_balance_total": egp(Decimal(sum(d["estock_balance"] for d in parties)) / 100),
                     "confirmed_balance_total": egp(Decimal(sum(d["balance"] for d in parties)) / 100),
                     "opening_adjustment_total": egp(Decimal(sum(d["adjustment"] for d in parties)) / 100),
                     "program_balance_total": egp(Decimal(sum(bal.values())) / 100)}
    if runs.get("money"):
        bad = 0
        for raw, aid in ((json.loads(r["raw"]), r["target_id"]) for r in
                         db.all("SELECT raw, target_id FROM import_rows WHERE run_id=?", (runs["money"],))):
            got = db.one("SELECT coalesce(sum(amount),0) b FROM money_movements WHERE org_id=? AND account_id=?",
                         (ctx.org_id, aid))["b"]
            if got != raw["piasters"]:
                bad += 1
                mm.append({"what": "money", "code": raw["estock_id"], "name": raw["name"],
                           "detail": f"الحساب في البرنامج {egp(Decimal(got) / 100)}، إي ستوك {egp(Decimal(raw['piasters']) / 100)}",
                           "value": abs(Decimal(got - raw["piasters"]) / 100)})
        n = db.one("SELECT count(*) n FROM import_rows WHERE run_id=?", (runs["money"],))["n"]
        tot = db.one("SELECT coalesce(sum(m.amount),0) b FROM money_movements m JOIN import_rows i ON i.target_id="
                     "m.account_id AND i.run_id=? WHERE m.org_id=?", (runs["money"], ctx.org_id))["b"]
        out["money"] = {"accounts": n, "mismatches": bad, "program_total": egp(Decimal(tot) / 100)}
    if runs.get("hospital"):
        want = {h["pa_id"]: h for h in plan.hospital if h.get("units")}
        got = {r["ref_line_id"]: r["q"] for r in db.all(
            "SELECT ref_line_id, sum(qty_delta) q FROM stock_movements WHERE org_id=? AND ref_type='import_run'"
            " AND ref_id=? GROUP BY ref_line_id", (ctx.org_id, runs["hospital"]))}
        bad = [k for k, h in want.items() if got.get(k) != h["units"]] + [k for k in got if k not in want]
        for k in bad:
            mm.append({"what": "hospital", "code": k, "name": "", "value": Decimal(0),
                       "detail": f"مخزن المستشفى: البرنامج {got.get(k)}، المفروض {want[k]['units'] if k in want else 0}"})
        out["hospital"] = {"rows": len(want), "units": sum(h["units"] for h in want.values()), "mismatches": len(bad),
                           "cost": egp(sum(h["units"] * (h["unit_cost"] or 0) for h in want.values()))}
    counts = {}
    for t in ex.tables.values():
        _, rows = ex.raw(t["name"])
        c = {"manifest": t["rows"], "csv": len(rows), "archive": (archive_counts or {}).get(t["name"]),
             "quarantined": len(ex.quarantined(t["name"]))}
        counts[t["name"]] = c
        if (t["rows"] is not None and c["csv"] != t["rows"]) or (archive_counts is not None and c["archive"] != c["csv"]):
            mm.append({"what": "history", "code": t["name"], "name": "", "value": Decimal(0),
                       "detail": f"عدد الصفوف: التصدير {t['rows']}، الملف {c['csv']}، الأرشيف {c['archive']}"})
    out["history"] = {k: counts[ex.tables[k.lower()]["name"]] for k in HISTORY_TABLES if ex.has(k)}
    out["history_quarantined"] = {n: c["quarantined"] for n, c in counts.items() if c["quarantined"]}
    out["tables"] = len(counts)
    for b in plan.blocking:
        mm.append({"what": "data-quality", "code": b["code"], "name": b["field"], "detail": b["action"],
                   "value": abs(Decimal(b["value_egp"] or 0))})
    mm.sort(key=lambda x: x["value"], reverse=True)
    for x in mm:
        x["value"] = egp(x["value"])
    out["ok"] = not mm
    return out


# E-Stock settings seen on its screens (manager's tour 18/11 22:45) and what the program has for each:
# listed in the report, never applied by the move (returns and printing are the owner's rules).
ESTOCK_SETTINGS = (       # (E-Stock's setting, what the program has, recommended value) - none applied
    ("مرتجع البيع خلال 7 أيام", "فيه إعداد (return_window_days، الافتراضي 14)", "المقترح: 14 (قرار المالك 21/11)"),
    ("منع بيع المنتهي", "البرنامج أصلًا مابيبيعش تشغيلة منتهية", "المقترح: زي ما هو"),
    ("تنبيه لو فيه صلاحية أقرب", "مفيش إعداد: البرنامج بيبيع الأقرب صلاحية الأول لوحده", "المقترح: مش محتاج"),
    ("شريط الصلاحية 6 شهور", "إعداد تشغيل (PHARM_SHORT_EXPIRY_DAYS=180)", "المقترح: 180 يوم زي ما هو"),
    ("مفيش إيصال تحت 20 جنيه", "مفيش إعداد", "المقترح: 20 جنيه لما الإعداد يتعمل"),
    ("يسأل قبل كل طباعة", "مفيش إعداد", "المقترح: لا (الطباعة بزر)"),
    ("نص أول وآخر الإيصال", "فيه (إعداد الإيصال)", "المقترح: نفس نص إي ستوك، يتنقل من شاشته"),
    ("شكل الليبل", "مفيش إعداد", "المقترح: نفس مقاس ليبل إي ستوك لما الإعداد يتعمل"),
)


# ---------------------------------------------------------------- reports
CSV_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


# a cell that is nothing but a number: the reports hold these as strings (egp() returns "-45.50"), and a cost
# or loss column must stay a number Excel can sum, so a plain number is never escaped (M-068 review)
CSV_NUMBER = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?")


def csv_text(value):
    """Text from E-Stock lands in the owner's Excel. A cell that starts with = + - @ (or a tab / carriage
    return) is read as a formula there, and docs/SECURITY.md requires the guard for every export, so such a
    text cell is written as text - unless the whole cell is a plain number, which is a value, not a formula."""
    if not isinstance(value, str) or not value.startswith(CSV_TRIGGERS):
        return value
    return value if CSV_NUMBER.fullmatch(value) else "'" + value


class _SafeWriter:
    """csv.writer with the spreadsheet guard applied to every cell of a row."""

    def __init__(self, f) -> None:
        self._w = csv.writer(f)

    def writerow(self, row) -> None:
        self._w.writerow([csv_text(v) for v in row])


def write_reports(out_dir: Path, plan: Plan, rec: dict, extra: dict, *, rehearsal: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {"data_quality": out_dir / "data-quality.csv", "reconciliation": out_dir / "reconciliation.txt",
             "json": out_dir / "report.json", "openings": out_dir / "openings-to-confirm.xlsx",
             "supplier_contacts": out_dir / "supplier-contacts.csv", "item_extras": out_dir / "item-extras.csv",
             "hospital_stock": out_dir / "hospital-stock.csv", "owner": out_dir / "owner-report.txt"}
    order = {"block": 0, "review": 1, "fixed": 2, "info": 3}
    with open(paths["data_quality"], "w", encoding="utf-8-sig", newline="") as f:
        w = _SafeWriter(f)
        w.writerow(["الخطورة", "الجدول", "رقم إي ستوك", "الكود", "الخانة", "قيمة إي ستوك", "اللي اتعمل", "القيمة ج"])
        for d in sorted(plan.dq, key=lambda d: (order[d["severity"]], -abs(Decimal(d["value_egp"] or 0)))):
            w.writerow([{"block": "يوقف النقل", "review": "للمراجعة", "fixed": "اتصلح", "info": "للعلم"}[d["severity"]], d["table"],
                        d["estock_id"], d["code"], d["field"], d["estock_value"], d["action"], d["value_egp"]])
    with open(paths["supplier_contacts"], "w", encoding="utf-8-sig", newline="") as f:
        w = _SafeWriter(f)
        w.writerow(["رقم إي ستوك", "الكود", "المورد", "التليفون", "المندوبين والملاحظات"])
        for d in plan.suppliers:
            w.writerow([d["estock_id"], d["code"], d["name"], d.get("phone") or "", " | ".join(d.get("contacts") or [])])
    write_openings(plan, paths["openings"])
    items_by_id = {it["product_id"]: it for it in plan.items}
    with open(paths["hospital_stock"], "w", encoding="utf-8-sig", newline="") as f:
        w = _SafeWriter(f)          # the hospital's own stock (store 2): never in the pharmacy's stock or value
        w.writerow(["المخزن", "رقم إي ستوك", "الكود", "الصنف", "الكمية (علبة)", "الصلاحية", "سعر الشراء", "سعر البيع", "القيمة"])
        for h in plan.hospital:
            it = items_by_id.get(h["product_id"], {})
            w.writerow([h["store_id"], h["pa_id"], it.get("code", h["product_id"]), it.get("name_en") or it.get("name_ar") or "",
                        h["amount"], h["expiry"] or "", h["buy_price"], h["sell_price"], h["value"]])
    keys = sorted({k for it in plan.items for k in it.get("extras", {})})
    with open(paths["item_extras"], "w", encoding="utf-8-sig", newline="") as f:
        w = _SafeWriter(f)          # what has no item column in the program yet (manager 22:15): kept, listed
        w.writerow(["رقم إي ستوك", "الكود", "الصنف", *keys])
        for it in plan.items:
            if it.get("extras"):
                w.writerow([it["product_id"], it["code"], it["name_en"] or it["name_ar"],
                            *[it["extras"].get(k, "") for k in keys]])
    lines = ["مطابقة نقل إي ستوك — " + ("OK" if rec["ok"] else "FAILED"), ""]
    internal = [d for d in plan.suppliers + plan.customers if d.get("internal")]
    if internal:
        lines.append("حسابات داخلية (استهلاك الصيدلية؛ اتنقلت زي ما هي، بره إجمالي العملاء الحقيقيين):")
        lines += [f"  عميل {d['estock_id']} «{d['name']}»: {egp(Decimal(d['balance']) / 100)}" for d in internal]
        lines.append("")
    sd = plan.stock_source.get("decision") or {}
    lines.append(f"جدول الرصيد الشغال: {sd.get('key', 'مش متحدد')} ({sd.get('why', '')})")
    for c in plan.stock_source.get("candidates", []):
        lines.append(f"  {c['key']}: {c['row_count']} سطر، {c['units_packs']} علبة، {c['cost']} ج، "
                     f"آخر تغيير {c['last_change']}، اتغيّر بعد البيع {c['fresh_hits']}/{c['checked']}")
    lines.append("المخازن: " + "، ".join(f"{s['id']} {s['name']}" + (" (اتنقل)" if s["id"] in plan.stock_source.get(
        "chosen_stores", []) else " (ما اتنقلش)") for s in plan.stock_source.get("stores", [])))
    for k, label in (("items", "الأصناف"), ("stock", "الرصيد"), ("suppliers", "الموردين"), ("customers", "العملاء")):
        if k in rec:
            lines.append(f"{label}: " + "، ".join(f"{a}={b}" for a, b in rec[k].items()))
    lines.append("التاريخ (عدد الصفوف): " + "، ".join(f"{k}={v['csv']}" for k, v in rec.get("history", {}).items()))
    lines.append(f"جودة البيانات: {len(plan.dq)} سطر ({len(plan.blocking)} يوقف النقل) في {paths['data_quality'].name}")
    rnd = plan.checks.get("rounding") or {}
    if rnd:
        lines.append("تقريب كسور القرش (نص لفوق، سطر لكل قيمة في جودة البيانات): " + "، ".join(
            f"{t}: {v['values']} قيمة، الفرق {v['difference']}" for t, v in sorted(rnd.items())))
    lines.append("التذاكر بعد شيل المسافات: " + json.dumps(plan.checks.get("tickets", {}), ensure_ascii=False))
    lines.append("إشارة الأرصدة من كشف الحساب: " + json.dumps(plan.checks.get("balance_sign", {}), ensure_ascii=False))
    exp = [d for d in plan.dq if d["field"] == "expiry"]
    lines.append(f"من غير صلاحية: دواء أو مش معروف {sum(d['severity'] == 'review' for d in exp)} (للمراجعة)، "
                 f"مش دواء {sum(d['severity'] == 'info' for d in exp)} (عادي)")
    mi = plan.checks.get("money_info") or {}
    lines.append("MONEY OPENING: PENDING — خزنة إي ستوك والمحافظ بتتنقل كأرصدة افتتاحية لما خدمة F105 تخلص؛"
                 " لحد دلوقتي مكتوبة هنا بمصدرها ومفيش شيء اتساب:")
    for t in mi.get("tables", []):
        lines.append(f"  {t['table']}: {t['rows']} سطر" + ("، " + "، ".join(f"{a}={b}" for a, b in t["sums"].items())
                                                         if t["sums"] else "") + f" (الأعمدة: {', '.join(t['columns'])})")
        for k, groups in t.get("by", {}).items():
            for g in groups:
                lines.append(f"    {k}={g['id']} {g['name']}: " + "، ".join(f"{c}={v}" for c, v in g.items()
                                                                           if c not in ("id", "name")))
    for d in mi.get("cash_depots", []):
        lines.append(f"  Cash_depots {d['estock_id']} «{d['name']}» ({_ROLE_AR.get(d.get('role'), '')}, class {d['class']}):"
                     f" {d['balance']} — {d.get('action')}" + (f"، آخر قفل {d['last_close']}" if d.get("last_close") else ""))
    for c in mi.get("shift_transfers", []):
        lines.append(f"  تحويل قفل الشيفت للخزنة ({c['source']}) خزنة {c['fcs_id']} {c['name']}: {c['total']}")
    for c in mi.get("last_shift_close", []):
        lines.append(f"  آخر قفل خزنة ({c['source']}، خزنة {c['cash_id']}، {c['at']}): البرنامج {c['system_cash']}، "
                     f"المعدود {c['counted_cash']}")
    for n in mi.get("sales_by_network", []):
        lines.append(f"  {n['source']} شبكة {n['network_id']} {n['name']}: {n['total']}")
    lines.append("فواتير الشراء حسب class (كاش / آجل / تحت التصريف — مستني المالك يقول أنهي رقم إيه): "
                 + json.dumps(plan.checks.get("purchase_classes", {}), ensure_ascii=False))
    lines.append("إعدادات إي ستوك (من جولة الشاشات 18/11) وحالها في البرنامج:")
    lines += [f"  {a}: {b} — {c}" for a, b, c in ESTOCK_SETTINGS]
    for k, v in extra.items():
        lines.append(f"{k}: {v}")
    if rec["mismatches"]:
        lines += ["", f"عدم مطابقة ({len(rec['mismatches'])})، الأكبر قيمة الأول:"]
        lines += [f"  [{m['what']}] {m['code']} {m['name']}: {m['detail']} ({m['value']} ج)" for m in rec["mismatches"]]
    paths["reconciliation"].write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    from . import estock_owner_report
    estock_owner_report.write(paths["owner"], plan, rec, rehearsal=rehearsal)
    paths["json"].write_text(json.dumps({"reconciliation": rec, "stock_source": {k: v for k, v in plan.stock_source.items()},
                                         "checks": plan.checks, "rules": plan.rules, "extra": extra,
                                         "data_quality_rows": len(plan.dq)}, ensure_ascii=False, indent=1, default=str),
                             encoding="utf-8")
    return {k: str(v) for k, v in paths.items()}


# ---------------------------------------------------------------- one run
def run(db: Database, ctx: Context, *, export_dir: Path, out_dir: Path, archive_path: Path, write_archive: bool,
        confirm_file: Path | None = None, packs_file: Path | None = None, stock_source: str | None = None,
        stores: list[str] | None = None, database: str | None = None, round_piastres: bool = True,
        scratch_dir: Path | None = None, rehearsal: bool = False) -> dict:
    """Plan, apply into `db` (the copy on a dry run), build the archive, reconcile, write the reports.
    `write_archive` False = the archive is built in a temp file only to count it (dry run)."""
    import tempfile
    from . import estock_archive
    from .estock_job import read_packs
    ex = Export(export_dir, database)
    packs = read_packs(Path(packs_file)) if packs_file else {}
    side = decision_json(Path(packs_file)) if packs_file else None
    if side and side != Path(packs_file):            # packs.xlsx chosen: packs.json next to it counts as well
        for code, n in read_packs(side).items():
            if packs.get(code, n) != n:
                raise ValidationFailed(f"عدد الوحدات للكود {code} مختلف بين packs.xlsx ({packs[code]}) و packs.json ({n})")
            packs[code] = n
    classes = read_classes(Path(packs_file)) if packs_file else {}
    duplicates = read_duplicates(Path(packs_file)) if packs_file else {}
    confirm = read_confirm(Path(confirm_file)) if confirm_file else {}
    plan = build_plan(ex, packs=packs, stock_source=stock_source, stores=stores, confirm=confirm,
                      round_piastres=round_piastres, classes=classes, duplicates=duplicates)
    why = refusal(db, ctx, ex.source_sha())
    if why:
        raise Conflict(why, code="estock_db_refused")
    if _has_money(db):        # the money step will post these openings: an unknown balance is never a zero opening
        for d in (plan.checks.get("money_info") or {}).get("cash_depots", []):
            if d.get("action") in ("account", "account_stopped") and d.get("piasters") is None:
                plan.issue("Cash_depots", d["estock_id"], d["name"], d.get("balance_column") or "balance",
                           d.get("balance") or "(مش مقروء)",
                           "رصيد مكان الفلوس ده مش مقروء من إي ستوك: الرصيد الافتتاحي لحسابه محتاج قرار قبل النقل",
                           block=True)
    if write_archive and archive_path.exists() and (estock_archive.source_sha(archive_path) != ex.source_sha()
                                                    or estock_archive.owner_org(archive_path) != ctx.org_id):
        raise Conflict(f"فيه أرشيف إي ستوك من تصدير تاني: {archive_path}. مفيش أي شيء اتكتب", code="estock_db_refused")
    extra = {"export": f"{ex.instance}/{ex.database}", "export_sha": ex.source_sha()[:16],
             "confirm_file": str(confirm_file or ""), "packs_file": str(packs_file or "")}
    if plan.blocking:
        rec = {"ok": False, "mismatches": [], "history": {}}
        for b in plan.blocking:
            rec["mismatches"].append({"what": "data-quality", "code": b["code"], "name": b["field"],
                                      "detail": b["action"], "value": abs(Decimal(b["value_egp"] or 0))})
        rec["mismatches"].sort(key=lambda x: x["value"], reverse=True)
        for x in rec["mismatches"]:
            x["value"] = egp(x["value"])
        extra["applied"] = "لا: فيه مشاكل محتاجة قرار"
        return {"ok": False, "applied": False,
                "reports": write_reports(out_dir, plan, rec, extra, rehearsal=rehearsal), "reconciliation": rec,
                "plan": plan}
    sha = lambda f: hashlib.sha256(Path(f).read_bytes()).hexdigest() if f else ""
    res = apply_plan(db, ctx, plan, ex, packs_sha=sha(packs_file), confirm_sha=confirm.get("sha", ""))
    maps = {"items": _map(db, res["runs"]["items"], "product_id"),
            "customers": _map(db, res["runs"]["customers"], "estock_id"),
            "suppliers": _map(db, res["runs"]["suppliers"], "estock_id")}
    if write_archive:
        counts = estock_archive.build(ex, archive_path, maps, org_id=ctx.org_id)
        extra["archive"] = str(archive_path)
    else:
        with tempfile.TemporaryDirectory(dir=scratch_dir) as tmp:
            counts = estock_archive.build(ex, Path(tmp) / estock_archive.NAME, maps, keep=False, org_id=ctx.org_id)
        extra["archive"] = "(تجربة: اتبنى واتعد ومش محفوظ)"
    if res["resumed"]:
        extra["resumed_steps"] = ", ".join(res["resumed"])
    rec = reconcile(db, ctx, plan, res["runs"], ex, counts)
    return {"ok": rec["ok"], "applied": True, "reports": write_reports(out_dir, plan, rec, extra, rehearsal=rehearsal),
            "reconciliation": rec, "plan": plan, "runs": res["runs"]}
