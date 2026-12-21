"""U4-0: bring the device, printing and screen settings back from an older copy of the data.

A clean start (launch-fresh-start.bat) renames the data folder, and every setting kept in the database
(org_settings) went back to its default: the receipt and label printers (the label printed across two labels
again, #100), the logo, the drawer, the card machines and wallets, the screen customization. The owner will
not type them again. This module:
- lists the older copies on this PC: the renamed data folders (data-trial-*, data-*) next to the data folder,
  and the backup files (the backup folder, the owner's off-site folder, D:\\PharmacyPlatform-backups);
- reads ONLY the settings below from the chosen copy (never sales, stock, customers, users or passwords);
- shows them (preview), and applies the groups the owner ticks in ONE transaction with its audit record;
- writes / reads a small carry file, so a future clean start keeps them without asking (carry_out / carry_in).

The client never sends a path: it sends the id of a listed source, and the server lists the sources again.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import audit
from .errors import NotFound, ValidationFailed
from .permissions import Context
from ..db import Database, new_id

# group -> (Arabic name, org_settings keys, checked by default). "cards" is the payment_channels table.
# Never here: users, passwords, PINs (shift_handover_pin), roles, money accounts, business data, update state.
GROUPS = {
    "printing": ("الطباعة: الإيصال والملصقات والدرج والطابعات", ("receipt",), True),
    "logo": ("لوجو الإيصال", ("receipt_logo",), True),
    "cards": ("مكن الفيزا والمحافظ الإلكترونية", (), True),
    "screen": ("تخصيص الشاشة (الشريط العلوي والاختصارات والأعمدة ومفاتيح البيع)", ("ui",), True),
    "cash": ("إعدادات الخزينة والفاتورة (عهدة الخزينة، حد مصروفات المدير، ترتيب الأصناف، أيام المرتجع، التقريب)",
             ("float_target", "manager_expense_limit", "line_order", "return_window_days", "invoice_rounding"), False),
}
CARRY_GROUPS = ("printing", "logo", "cards", "screen")      # what a clean start keeps by itself
CARRY_FILE = "device_settings_carry.json"
# What 0050's branch_main_register trigger calls a new device's first register. A register still carrying this
# name says nothing about which device it is, so it is the one case where the carry file's own device may be
# re-pointed at it; a name the pharmacy chose is a device it knows, and nothing is poured onto it.
DEFAULT_REGISTER_NAME = "الجهاز الرئيسي"
OFFSITE_EXTRA = (Path("D:/PharmacyPlatform-backups"),)
MAX_ZIPS = 20
MAX_VALUE = 2 * 1024 * 1024                                  # one setting value (the logo is far smaller)
_cache: dict[str, tuple[float, dict]] = {}                   # source id -> (mtime, snapshot): a backup is read once


# ------------------------------------------------------------------ sources
def _sid(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]


def _when(p: Path) -> str:
    return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def sources(data_dir: Path, backup_dir: Path, extra_dirs: tuple[Path, ...] = ()) -> list[dict]:
    """Older copies on this PC, newest first: renamed data folders, then backup files."""
    out: list[dict] = []
    here = data_dir.resolve()
    home = data_dir.parent
    try:
        folders = [p for p in home.iterdir() if p.is_dir() and p.name.startswith("data-") and p.resolve() != here
                   and (p / "pharmacy.db").is_file()]
    except OSError:
        folders = []
    for p in folders:
        db = p / "pharmacy.db"
        try:
            out.append({"id": _sid(db), "kind": "folder", "name": p.name, "path": str(db), "when": _when(db)})
        except OSError:
            continue
    zips: dict[Path, Path] = {}
    for d in (backup_dir, *extra_dirs, *OFFSITE_EXTRA):
        try:
            if not d or not d.is_dir():
                continue
            for z in list(d.glob("pharmacy-backup-*.zip")) + list(d.glob("*/pharmacy-backup-*.zip")):
                if z.is_file():
                    zips.setdefault(z.resolve(), z)
        except OSError:
            continue
    dated = []
    for z in zips.values():
        try:
            dated.append((z.stat().st_mtime, z))
        except OSError:
            continue                                     # gone between the listing and now
    for _, z in sorted(dated, key=lambda x: x[0], reverse=True)[:MAX_ZIPS]:
        try:
            out.append({"id": _sid(z), "kind": "backup", "name": z.name, "path": str(z), "when": _when(z)})
        except OSError:
            continue
    out.sort(key=lambda r: r["when"], reverse=True)
    return out


def _find(src_id: str, data_dir: Path, backup_dir: Path, extra_dirs: tuple[Path, ...]) -> dict:
    for r in sources(data_dir, backup_dir, extra_dirs):
        if r["id"] == src_id:
            return r
    raise NotFound("النسخة دي مش موجودة على الجهاز دلوقتي")


# ------------------------------------------------------------------ reading a copy (read-only)
def _read_db(path: Path) -> dict:
    """The settings of the (single) pharmacy in an older database file, opened read-only."""
    from urllib.parse import quote
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except (sqlite3.Error, OSError) as e:
        raise ValidationFailed(f"الملف ده مش قاعدة بيانات البرنامج: {e}") from e
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"organizations", "org_settings"} <= tables:
            raise ValidationFailed("الملف ده مش قاعدة بيانات البرنامج")
        org = con.execute("SELECT id, name FROM organizations ORDER BY created_at LIMIT 1").fetchone() \
            if "created_at" in {r[1] for r in con.execute("PRAGMA table_info(organizations)")} else \
            con.execute("SELECT id, name FROM organizations LIMIT 1").fetchone()
        if not org:
            raise ValidationFailed("النسخة دي فاضية (مفيش صيدلية متسجلة فيها)")
        keys = sorted({k for _, ks, _ in GROUPS.values() for k in ks})
        settings = {r["key"]: r["value"] for r in con.execute(
            f"SELECT key, value FROM org_settings WHERE org_id=? AND key IN ({','.join('?' * len(keys))})",
            (org["id"], *keys)) if r["value"] is not None and len(r["value"]) <= MAX_VALUE}
        channels = []
        if "payment_channels" in tables:
            channels = [{"kind": r["kind"], "name": r["name"], "is_active": int(r["is_active"]), "sort": int(r["sort"])}
                        for r in con.execute("SELECT kind, name, is_active, sort FROM payment_channels WHERE org_id=?"
                                             " ORDER BY kind, sort, name", (org["id"],))
                        if r["kind"] in ("card", "transfer")]
        calibration = []
        if "registers" in tables:               # 0067: the label numbers belong to the device, not to the record
            from ..printing.settings import CALIBRATION_KEYS, DEFAULTS, calibration as cal_of
            cols = {r[1] for r in con.execute("PRAGMA table_info(registers)")}
            have = [k for k in CALIBRATION_KEYS if k in cols]
            if have:
                try:
                    rec = json.loads(settings.get("receipt") or "{}")
                except ValueError:
                    rec = {}
                base = {k: (rec.get(k, DEFAULTS[k]) if isinstance(rec, dict) else DEFAULTS[k])
                        for k in CALIBRATION_KEYS}
                for r in con.execute(f"SELECT id, branch_id, name, {', '.join(have)} FROM registers"
                                     " WHERE org_id=? ORDER BY branch_id, id", (org["id"],)):
                    own = {k: r[k] for k in have if r[k] is not None}     # NULL = this device had none of its own
                    calibration.append({"id": r["id"], "branch_id": r["branch_id"], "name": r["name"],
                                        "values": _clean_calibration({**base, **own})})
        return {"pharmacy": org["name"], "settings": settings, "channels": channels, "calibration": calibration}
    except sqlite3.Error as e:
        raise ValidationFailed(f"تعذّرت قراءة النسخة: {e}") from e
    finally:
        con.close()


def read_source(src: dict) -> dict:
    p = Path(src["path"])
    try:
        mtime = p.stat().st_mtime
    except OSError as e:
        raise NotFound("النسخة دي اتشالت من مكانها") from e
    hit = _cache.get(src["id"])
    if hit and hit[0] == mtime:
        return hit[1]
    if src["kind"] == "folder":
        snap = _read_db(p)
    else:
        from .backup import _extract_db
        try:
            with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(p) as z:
                snap = _read_db(_extract_db(z, tmp))
        except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as e:
            raise ValidationFailed(f"ملف النسخة الاحتياطية تالف أو مش مقروء: {e}") from e
        except Exception as e:                      # lzma.LZMAError and friends
            if isinstance(e, ValidationFailed):
                raise
            raise ValidationFailed(f"ملف النسخة الاحتياطية تالف أو مش مقروء: {e}") from e
    _cache[src["id"]] = (mtime, snap)
    return snap


# ------------------------------------------------------------------ preview / apply
def _current(db: Database, org_id: str) -> dict:
    keys = sorted({k for _, ks, _ in GROUPS.values() for k in ks})
    settings = {r["key"]: r["value"] for r in db.all(
        f"SELECT key, value FROM org_settings WHERE org_id=? AND key IN ({','.join('?' * len(keys))})", (org_id, *keys))}
    channels = [dict(r) for r in db.all("SELECT kind, name, is_active, sort FROM payment_channels WHERE org_id=?"
                                        " ORDER BY kind, sort, name", (org_id,))]
    return {"settings": settings, "channels": channels}


def _jload(v):
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return v


_RECEIPT_WORDS = {"receipt_target": "طابعة الإيصال", "label_target": "طابعة الملصقات", "label_lang": "نوع طابعة الملصقات",
                  "label_size": "مقاس الملصق", "label_rows": "عدد الملصقات في صفحة ويندوز", "label_gap": "المسافة بين الملصقات",
                  "label_shift": "تحريك الطباعة (مم)", "label_flip": "قلب الملصق", "paper": "ورق الإيصال (مم)",
                  "drawer_on_cash": "فتح الدرج مع النقدي", "drawer_timing": "توقيت الدرج", "title": "اسم الصيدلية على الإيصال",
                  "footer": "آخر سطر"}


def _describe(group: str, snap: dict) -> list[str]:
    """Plain lines the owner reads before he confirms."""
    st = snap["settings"]
    if group == "printing":
        if "receipt" not in st:
            return []
        v = _jload(st["receipt"])
        if not isinstance(v, dict):
            return []
        lines = [f"{w}: {v[k]}" for k, w in _RECEIPT_WORDS.items() if k in v and v[k] not in ("", None)]
        return lines or ["إعدادات الإيصال محفوظة (القيم الافتراضية)"]
    if group == "logo":
        return ["فيه لوجو محفوظ"] if st.get("receipt_logo") else []
    if group == "cards":
        return [f"{'فيزا' if c['kind'] == 'card' else 'محفظة'}: {c['name']}{'' if c['is_active'] else ' (موقوف)'}"
                for c in snap["channels"]]
    if group == "screen":
        v = _jload(st.get("ui")) if "ui" in st else None
        if not isinstance(v, dict):
            return []
        out = []
        if v.get("nav_main"):
            out.append("الشريط العلوي: " + "، ".join(map(str, v["nav_main"])))
        if v.get("pos_keys"):
            out.append("مفاتيح البيع المتغيرة: " + "، ".join(f"{k}={x}" for k, x in v["pos_keys"].items()))
        if v.get("columns"):
            out.append("أعمدة مخفية في الجداول")
        return out or ["تخصيص الشاشة محفوظ"]
    if group == "cash":
        words = {"float_target": "عهدة الخزينة", "manager_expense_limit": "حد مصروفات المدير (قرش)",
                 "line_order": "ترتيب الأصناف", "return_window_days": "أيام المرتجع", "invoice_rounding": "التقريب (قرش)"}
        return [f"{w}: {st[k] if k != 'float_target' else 'محفوظة'}" for k, w in words.items() if k in st]
    return []


def preview(db: Database, ctx: Context, src: dict) -> dict:
    ctx.require("settings.manage")
    snap = read_source(src)
    cur = _current(db, ctx.org_id)
    groups = []
    for g, (title, keys, default) in GROUPS.items():
        lines = _describe(g, snap)
        if g == "cards":
            row = lambda c: (c["kind"], c["name"], int(c["is_active"]), int(c["sort"]))       # noqa: E731
            same = sorted(map(row, snap["channels"])) == sorted(map(row, cur["channels"]))
        else:
            same = all(_jload(snap["settings"].get(k)) == _jload(cur["settings"].get(k)) for k in keys)
        if g == "printing":
            dev = _calibration_for(db, ctx.org_id, snap, ctx.branch_id, ctx.register_id)
            if dev is not None:
                here = _register_calibration(db, ctx.org_id, ctx.branch_id, ctx.register_id) or {}
                if any(here.get(k) != v for k, v in dev["values"].items()):
                    lines = lines + [_calibration_line(dev)]
                    same = False
        groups.append({"key": g, "title": title, "lines": lines, "available": bool(lines), "same": same,
                       "default": default and bool(lines) and not same})
    return {"source": {k: src[k] for k in ("id", "kind", "name", "when")}, "pharmacy": snap["pharmacy"],
            "groups": groups,
            "note": "مش هيتنقل أي بيع أو مخزون أو عملاء أو مستخدمين أو كلمات سر. ربط كل ماكينة فيزا بحسابها بيتعمل من الإعدادات."}


def _clean_ui(raw: str) -> str:
    """Keep only the screens this version knows (an older copy could name one that is gone)."""
    from . import ui_settings
    v = _jload(raw)
    if not isinstance(v, dict):
        raise ValidationFailed("تخصيص الشاشة في النسخة دي مش مقروء")
    for k in ("nav_main", "home"):
        if isinstance(v.get(k), list):
            v[k] = [x for x in v[k] if x in ui_settings.SCREENS]
    if isinstance(v.get("shortcuts"), dict):
        v["shortcuts"] = {a: b for a, b in v["shortcuts"].items() if b in ui_settings.SCREENS}
    if isinstance(v.get("pos_keys"), dict):
        v["pos_keys"] = {a: b for a, b in v["pos_keys"].items()
                         if a in ui_settings.POS_KEYS_DEFAULT and b in ui_settings.POS_KEYS_ALLOWED}
    return json.dumps(v, ensure_ascii=False)


def _clean_receipt(raw: str) -> tuple[str, list[str]]:
    """The receipt / label settings of the older copy, field by field through the same checks the settings
    screen uses (printing.settings): a field that fails is dropped (the default stays), never stored as it is
    (a printer target is never a file path). Returns (JSON, dropped fields)."""
    from ..printing import settings as rs
    from ..printing.escpos import RECEIPT_TEMPLATES
    from ..printing.labels import DEFAULT_FIELDS, LANGS
    v = _jload(raw)
    if not isinstance(v, dict):
        raise ValidationFailed("إعدادات الطباعة في النسخة دي مش مقروءة")
    is_int = lambda x: isinstance(x, int) and not isinstance(x, bool)          # noqa: E731
    one_of = lambda *ok: (lambda x: x if x in ok else _bad())                  # noqa: E731
    checks = {
        "receipt_target": lambda x: rs.check_target(x, allow_browser=True), "label_target": rs.check_target,
        "label_size": rs.label_size_ok, "label_shift": rs.label_shift_ok, "label_variant": rs.label_variant_ok,
        "label_flip": rs.label_flip_ok, "label_rows": rs.label_rows_ok,
        "label_a4": lambda x: "%dx%d" % rs.a4_grid(x),
        "paper": one_of(80, 58), "names": one_of("en", "ar", "both"), "label_lang": one_of(*LANGS),
        "label_barcode_source": rs.label_barcode_source_ok, "label_text_lang": one_of("ar", "en"), "label_dpi": one_of(203, 300), "drawer_timing": one_of(*rs.DRAWER_TIMINGS),
        "time_format": one_of("12", "24"), "copies": one_of(1, 2, 3),
        # جزء ج (21/12): the language of the customer's copy, and whether the last line is the owner's own words.
        # Both are his settings; without them a restore put the receipt back to Arabic and let the program's own
        # footer take his line (Codex on release 38). `footer_own` is None on a record written before the flag
        # existed, and None has to survive as None: get() reads it as "not known", and a false there is what
        # swallowed a footer he wrote.
        "receipt_lang": one_of("ar", "en"),
        "footer_own": lambda x: x if x is None or isinstance(x, bool) else _bad(),
        # the receipt template the screen offers (escpos.RECEIPT_TEMPLATES: مفصّل / مختصر / خط كبير): a value the
        # screen cannot offer is not a template this version prints
        "template": one_of(*RECEIPT_TEMPLATES),
        "label_gap": lambda x: x if is_int(x) and 0 <= x <= 10 else _bad(),
        "auto_receipt_min": lambda x: x if is_int(x) and 0 <= x <= 100_000_000 else _bad(),
        "lines": lambda x: [str(s or "").strip()[:60] for s in x[:3]] if isinstance(x, list) else _bad(),
        "label_fields": lambda x: {k: bool(b) for k, b in x.items() if k in DEFAULT_FIELDS} if isinstance(x, dict) else _bad(),
    }
    for k in ("title", "footer", "header"):
        checks[k] = lambda x: str(x or "").strip()[:80]
    for k in ("tax_no", "cr_no"):
        checks[k] = lambda x: str(x or "").strip()[:30]
    for k in ("label_pharmacy", "label_phone", "label_pharmacy_en", "qr_caption", "qr2_caption"):
        checks[k] = lambda x: str(x or "").strip()[:40]
    for k in ("qr_text", "qr2_text", "qr_facebook", "qr_whatsapp", "qr_instapay"):   # 741: the social line comes back too
        checks[k] = lambda x: str(x or "").strip()[:213]
    for k in ("show_cashier", "show_customer", "show_expiry", "show_return_policy", "auto_receipt", "drawer_on_cash",
              "show_item_count", "show_change", "show_item_discount", "show_invoice_discount", "show_rounding"):
        checks[k] = lambda x: x if isinstance(x, bool) else _bad()
    out, dropped = {}, []
    for k, x in v.items():
        if k not in checks:
            continue                                    # a field this version does not know: get() ignores it anyway
        try:
            out[k] = checks[k](x)
        except (ValidationFailed, TypeError, ValueError, AttributeError):
            dropped.append(k)
    if out.get("label_lang") == "driver" and out.get("label_target") and not out["label_target"].startswith("win:"):
        out.pop("label_target")
        dropped.append("label_target")
    return json.dumps(out, ensure_ascii=False), dropped


def _bad():
    raise ValidationFailed("قيمة غير صحيحة")


def _logo_ok(raw: str) -> bool:
    import base64
    import binascii
    try:
        return base64.b64decode(raw, validate=True).startswith(b"\x89PNG\r\n\x1a\n")
    except (binascii.Error, ValueError):
        return False


def _calibration_to_device(db: Database, org_id: str, branch_id: str, register_id: int, value: str) -> str:
    """M-024: the calibration inside a restored record is the numbers of the device it came from, so it lands
    on this device's own row. Returns the record to keep for the pharmacy, with those numbers back at the
    program defaults: a device added later starts there, never at another device's."""
    from ..printing.settings import CALIBRATION_KEYS, DEFAULTS
    try:
        cfg = json.loads(value)
    except ValueError:
        return value
    if not isinstance(cfg, dict):
        return value
    keys = [k for k in CALIBRATION_KEYS if k in cfg]
    if not keys:
        return value
    # a register id is unique per branch (the key is org + branch + id): without the branch the numbers
    # would land on every branch's register with the same id
    db.execute("UPDATE registers SET " + ", ".join(f"{k}=?" for k in keys)
               + " WHERE org_id=? AND branch_id=? AND id=?",
               (*[cfg[k] for k in keys], org_id, branch_id, register_id))
    for k in keys:
        cfg[k] = DEFAULTS[k]
    return json.dumps(cfg, ensure_ascii=False)


_CAL_WORDS = {"label_gap": "المسافة بين الملصقات", "label_shift": "تحريك الطباعة (مم)",
              "label_rows": "الملصقات في صفحة ويندوز", "label_dpi": "دقة الطابعة", "label_flip": "قلب الملصق",
              "label_variant": "طريقة إرسال الملصق"}


def _clean_calibration(values) -> dict:
    """The device numbers of an older copy, through the same checks the settings screen uses: a value that
    fails is dropped (the device keeps what it has), never written as it comes."""
    from ..printing import settings as rs
    if not isinstance(values, dict):
        return {}
    out: dict = {}
    checks = {
        "label_gap": lambda x: x if isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 10 else _bad(),
        "label_shift": rs.label_shift_ok,
        "label_rows": rs.label_rows_ok,
        "label_dpi": lambda x: x if x in (203, 300) and not isinstance(x, bool) else _bad(),
        "label_flip": lambda x: rs.label_flip_ok(bool(x) if isinstance(x, int) and not isinstance(x, bool) else x),
        "label_variant": rs.label_variant_ok,
    }
    for k, check in checks.items():
        if k not in values:
            continue
        try:
            out[k] = check(values[k])
        except (ValidationFailed, TypeError, ValueError):
            continue
    return out


def _register_calibration(db: Database, org_id: str, branch_id: str | None,
                          register_id: int | None) -> dict | None:
    """The numbers this device prints with now: its own row, else the pharmacy's record, else the defaults."""
    from ..printing.settings import CALIBRATION_KEYS, DEFAULTS, calibration as cal_of
    if register_id is None or not branch_id:
        return None
    row = db.one("SELECT " + ", ".join(CALIBRATION_KEYS) + " FROM registers"
                 " WHERE org_id=? AND branch_id=? AND id=?", (org_id, branch_id, register_id))
    if row is None:
        return None
    base = DEFAULTS
    rec = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org_id,))
    if rec:
        try:
            cfg = json.loads(rec["value"])
        except ValueError:
            cfg = None
        if isinstance(cfg, dict):          # a device with no numbers of its own printed with the record's
            base = {k: cfg.get(k, DEFAULTS[k]) for k in CALIBRATION_KEYS}
    return cal_of(row, base)


def _calibration_for(db: Database, org_id: str, snap: dict, branch_id: str | None,
                     register_id: int | None) -> dict | None:
    """M-024: the older copy's row for THIS device. The copy is a backup of this same database, so the branch
    and the register id are the same; a copy written by another installation falls back to the same name on
    the same branch, and never to another device's numbers (the review finding on branches)."""
    rows = snap.get("calibration") or []
    if register_id is None or not branch_id:
        return None
    for r in rows:
        if r["branch_id"] == branch_id and r["id"] == register_id:
            return r
    me = db.one("SELECT name FROM registers WHERE org_id=? AND branch_id=? AND id=?",
                (org_id, branch_id, register_id))
    name = ((me["name"] or "").strip().casefold() if me else "")
    if not name:
        return None
    for r in rows:
        if r["branch_id"] == branch_id and (r["name"] or "").strip().casefold() == name:
            return r
    return None


def _write_calibration(db: Database, org_id: str, branch_id: str, register_id: int, values) -> dict:
    """Write one device's numbers to its own row. Returns what was written, for the audit record."""
    from ..printing.settings import CALIBRATION_KEYS
    clean = _clean_calibration(values)
    keys = [k for k in CALIBRATION_KEYS if k in clean]
    if not keys:
        return {}
    db.execute("UPDATE registers SET " + ", ".join(f"{k}=?" for k in keys)
               + " WHERE org_id=? AND branch_id=? AND id=?",
               (*[clean[k] for k in keys], org_id, branch_id, register_id))
    return {k: clean[k] for k in keys}


def _reset_record_calibration(db: Database, org_id: str) -> None:
    """The pharmacy's record goes back to the program defaults once the numbers have landed on the device:
    a device added later starts there, never at another device's numbers."""
    from ..printing.settings import CALIBRATION_KEYS, DEFAULTS
    row = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org_id,))
    if row is None:
        return
    try:
        cfg = json.loads(row["value"])
    except ValueError:
        return
    if not isinstance(cfg, dict):
        return
    for k in CALIBRATION_KEYS:
        cfg[k] = DEFAULTS[k]
    db.execute("UPDATE org_settings SET value=? WHERE org_id=? AND key='receipt'",
               (json.dumps(cfg, ensure_ascii=False), org_id))


def _calibration_line(dev: dict) -> str:
    vals = dev["values"]
    return (f"ملصقات هذا الجهاز ({dev['name']}): "
            + "، ".join(f"{_CAL_WORDS[k]}: {vals[k]}" for k in _CAL_WORDS if k in vals))


def _apply(db: Database, org_id: str, snap: dict, groups: list[str], register_id: int | None = None,
           branch_id: str | None = None) -> dict:
    """Write the chosen groups (caller holds the transaction). Returns what changed, for the audit record.
    `register_id` (with its `branch_id`) is the device doing the restore: the label calibration goes there (M-024)."""
    changed: dict = {}
    for g in groups:
        if g == "cards":
            have = {(r["kind"], r["name"]): r for r in db.all(
                "SELECT id, kind, name, is_active, sort FROM payment_channels WHERE org_id=?", (org_id,))}
            added, updated = [], []
            for c in snap["channels"]:
                k = (c["kind"], c["name"])
                if k in have:
                    if (have[k]["is_active"], have[k]["sort"]) != (c["is_active"], c["sort"]):
                        db.execute("UPDATE payment_channels SET is_active=?, sort=? WHERE id=? AND org_id=?",
                                   (c["is_active"], c["sort"], have[k]["id"], org_id))
                        updated.append(c["name"])
                else:
                    db.execute("INSERT INTO payment_channels (id, org_id, kind, name, is_active, sort) VALUES (?,?,?,?,?,?)",
                               (new_id(), org_id, c["kind"], c["name"], c["is_active"], c["sort"]))
                    added.append(c["name"])
            # a default the old copy did not have (renamed or deleted there) is stopped, unless a sale used it
            old = {(c["kind"], c["name"]) for c in snap["channels"]}
            if old:
                for k, r in have.items():
                    if k not in old and r["is_active"] and not db.one(
                            "SELECT 1 FROM sale_payments WHERE org_id=? AND channel_id=? LIMIT 1", (org_id, r["id"])):
                        db.execute("UPDATE payment_channels SET is_active=0 WHERE id=? AND org_id=?", (r["id"], org_id))
                        updated.append(r["name"])
            if added or updated:
                changed["cards"] = {"added": added, "updated": updated}
            continue
        for key in GROUPS[g][1]:
            if key not in snap["settings"]:
                continue
            val = snap["settings"][key]
            if key == "ui":
                val = _clean_ui(val)
            elif key == "receipt":
                val, dropped = _clean_receipt(val)
                if dropped:
                    changed["receipt_dropped"] = dropped
                if register_id is not None and branch_id is not None \
                        and _calibration_for(db, org_id, snap, branch_id, register_id) is None:
                    # a copy from before 0067 keeps the numbers in the record; after 0067 they are the
                    # device's own row, handled once the group's settings are written
                    val = _calibration_to_device(db, org_id, branch_id, register_id, val)
            elif key in _CASH_KEYS:
                # review full-2026-12-04 M-130: the money settings of an old copy are validated here, with the
                # same rules the screens use, instead of being copied as they come
                val, why = _clean_cash(key, val)
                if why:
                    changed.setdefault("cash_dropped", []).append({key: why})
                    continue
            elif key == "receipt_logo" and not _logo_ok(val):
                changed["receipt_logo_dropped"] = True
                continue
            before = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, key))
            if before and before["value"] == val:
                continue
            db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                       " DO UPDATE SET value=excluded.value", (org_id, key, val))
            changed[key] = ("لوجو" if key == "receipt_logo" else
                            {"before": _jload(before["value"]) if before else None, "after": _jload(val)})
        if g == "printing" and register_id is not None and branch_id is not None:
            row = _calibration_for(db, org_id, snap, branch_id, register_id)
            if row is not None:
                wrote = _write_calibration(db, org_id, branch_id, register_id, row["values"])
                if wrote:
                    changed["label_calibration"] = wrote
                    _reset_record_calibration(db, org_id)
    return changed


_CASH_KEYS = ("float_target", "manager_expense_limit", "line_order", "return_window_days", "invoice_rounding")


def _clean_cash(key: str, val):
    """One money setting from a restored copy, checked with the rules the screen enforces. Returns
    (value, None) when it is usable and (None, reason) when it has to be dropped."""
    import json as _json
    if key == "float_target":
        from ..sales.shift_tools import KEYS as FLOAT_KEYS, MAX_TOTAL
        from .numbers import whole_number
        try:
            v = _json.loads(val) if isinstance(val, str) else val
        except ValueError:
            return None, "عهدة الخزينة مش JSON صحيح"
        if not isinstance(v, dict) or set(v) - set(FLOAT_KEYS):
            return None, "عهدة الخزينة فيها فئات غير معروفة"
        clean = {}
        for k in FLOAT_KEYS:
            try:
                # Codex P1 on #630: the same whole_number check as the screen, so 30000.9 or -0.5 is refused,
                # never cut to 30000 or 0
                amount = whole_number(v.get(k, 0) or 0)
            except (TypeError, ValueError):
                return None, "عهدة الخزينة فيها مبلغ مش رقم صحيح بالقرش"
            step = 25 if k == "coins" else int(k)
            if amount < 0 or amount % step:
                return None, "عهدة الخزينة فيها مبلغ مش من مضاعفات الفئة"
            clean[k] = amount
        if sum(clean.values()) > MAX_TOTAL:
            return None, "عهدة الخزينة أكبر من الحد"
        return _json.dumps(clean), None
    if key == "manager_expense_limit":
        try:
            v = int(str(val).strip())
        except (TypeError, ValueError):
            return None, "حد مصروفات المدير مش رقم"
        if v < 0:
            return None, "حد مصروفات المدير بالسالب"
        return str(v), None
    if key == "line_order":
        from ..sales.service import LINE_ORDERS
        return (val, None) if val in LINE_ORDERS else (None, "ترتيب الأصناف غير معروف")
    if key == "return_window_days":
        try:
            v = int(str(val).strip())
        except (TypeError, ValueError):
            return None, "مدة المرتجع مش رقم"
        return (str(v), None) if 0 <= v <= 365 else (None, "مدة المرتجع خارج 0 إلى 365 يومًا")
    if key == "invoice_rounding":
        from ..sales.rounding import STEPS
        try:
            v = int(str(val).strip())
        except (TypeError, ValueError):
            return None, "التقريب مش رقم"
        return (str(v), None) if v in STEPS else (None, "التقريب مش من الخطوات المسموحة")
    return val, None


def _groups(chosen) -> list[str]:
    if not isinstance(chosen, list) or not chosen or any(g not in GROUPS for g in chosen):
        raise ValidationFailed("اختار الإعدادات اللي عايز ترجعها")
    return list(dict.fromkeys(chosen))


def restore(db: Database, ctx: Context, src: dict, chosen) -> dict:
    ctx.require("settings.manage")
    groups = _groups(chosen)
    snap = read_source(src)
    with db.transaction():
        changed = _apply(db, ctx.org_id, snap, groups, ctx.register_id, ctx.branch_id)
        audit.record(db, ctx, "settings.restore_devices", "organization", ctx.org_id,
                     after={"source": src["name"], "kind": src["kind"], "groups": groups, "changed": changed})
    return {"groups": groups, "changed": sorted(changed)}


# ------------------------------------------------------------------ clean start carry-over
def _carried_registers(db: Database, org_id: str) -> list[dict]:
    """Every device that ever set a number of its own, with the numbers it prints with (its own, else the
    pharmacy's record). A device that never set one is not carried: it already prints with the record."""
    from ..printing.settings import CALIBRATION_KEYS, DEFAULTS

    rec = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org_id,))
    try:
        cfg = json.loads(rec["value"]) if rec else {}
    except ValueError:
        cfg = {}
    base = {k: (cfg.get(k, DEFAULTS[k]) if isinstance(cfg, dict) else DEFAULTS[k]) for k in CALIBRATION_KEYS}
    out = []
    for row in db.all("SELECT * FROM registers WHERE org_id=? ORDER BY branch_id, id", (org_id,)):
        own = {k: row[k] for k in CALIBRATION_KEYS if row[k] is not None}
        if not own:
            continue
        values = _clean_calibration({**base, **own})
        if values:
            out.append({"id": row["id"], "branch_id": row["branch_id"], "name": row["name"], "values": values})
    return out


def carry_out(db: Database, out: Path) -> dict:
    """manage.py export-device-settings: launch-fresh-start.bat writes this before it renames the data folder."""
    org = db.one("SELECT id, name FROM organizations LIMIT 1")
    if not org:
        raise ValidationFailed("no pharmacy in this database")
    cur = _current(db, org["id"])
    keys = {k for g in CARRY_GROUPS for k in GROUPS[g][1]}
    main = db.one("SELECT branch_id, id, name FROM registers WHERE org_id=? ORDER BY branch_id, id LIMIT 1", (org["id"],))
    data = {"format": 1, "pharmacy": org["name"], "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "settings": {k: v for k, v in cur["settings"].items() if k in keys},
            "channels": [{k: c[k] for k in ("kind", "name", "is_active", "sort")} for c in cur["channels"]]}
    if main is not None:                      # M-024: the numbers this device prints with go with them
        device = _register_calibration(db, org["id"], main["branch_id"], main["id"])
        if device:
            data["calibration"] = device
        # ... and every other device that has numbers of its own, each named: a pharmacy can print from two
        # tills, and a file that silently carries "the first one" loses the second till's numbers
        data["calibration_id"] = {"branch_id": main["branch_id"], "id": main["id"]}
        data["registers"] = _carried_registers(db, org["id"])
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    return {"keys": sorted(data["settings"]), "channels": len(data["channels"])}


SKIPPED_FILE = "carry-skipped.json"


def _write_skipped(data_dir: Path, carried, here: set) -> None:
    """A device in the carry file that has no row on this machine: written where the screens read it, because a
    label printed with numbers nobody chose must not be the only way the pharmacy finds out."""
    left = [{"id": r.get("id"), "name": r.get("name")} for r in carried
            if (r.get("branch_id"), r.get("id")) not in here]
    f = Path(data_dir) / SKIPPED_FILE
    try:
        if left:
            f.write_text(json.dumps(left, ensure_ascii=False), encoding="utf-8")
        else:
            f.unlink(missing_ok=True)
    except OSError:
        pass


def data_dir_for(db: Database) -> Path:
    """The data folder the carry files live in. Not the database file's folder: PHARM_DB_PATH may point anywhere,
    and a warning that silently never appears is the same silence this whole change is about."""
    try:
        from .. import config
        return Path(config.load().data_dir)
    except Exception:                        # a test or a tool that built the db by hand: the db's own folder
        return Path(db.path).parent


def clear_skipped(data_dir: Path) -> bool:
    """The owner has set this machine's label numbers: the file's devices are no longer 'unplaced', they were
    dealt with by hand. Called from the settings save that changed a calibration value."""
    try:
        (Path(data_dir) / SKIPPED_FILE).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def skipped_devices(data_dir: Path) -> list[dict]:
    """The devices a carry file brought that this machine has no drawer for ([] when there are none)."""
    try:
        data = json.loads((Path(data_dir) / SKIPPED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _write_carried_devices(db: Database, org_id: str, snap: dict, main: dict | None) -> list[dict]:
    """Every carried device this machine really has gets its own numbers. _apply has already written the device
    doing the restore; this writes the others (Codex P2 on #884: the file named every device and only the restoring
    one was written, so a second till on the same drawer printed with the record's defaults)."""
    wrote: list[dict] = []                 # a register id is only unique inside its branch, so both are kept
    here = {(r["branch_id"], r["id"]) for r in db.all(
        "SELECT branch_id, id FROM registers WHERE org_id=?", (org_id,))}
    for r in snap.get("calibration") or []:
        key = (r.get("branch_id"), r.get("id"))
        if key not in here or (main is not None and key == (main["branch_id"], main["id"])):
            continue
        got = _write_calibration(db, org_id, key[0], key[1], r.get("values") or {})
        if got:
            wrote.append({"branch_id": key[0], "id": key[1], "values": got})
    return wrote


def carry_in(db: Database, data_dir: Path, org_id: str, user_id: str | None) -> dict | None:
    """Called once, right after the first-run setup created the pharmacy: apply the carry file of a clean start
    (if there is one) and rename it, so it is never applied twice. A bad file is left aside, never fatal."""
    f = data_dir / CARRY_FILE
    if not f.is_file():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != 1:
            raise ValueError("unknown format")
        keys = {k for g in CARRY_GROUPS for k in GROUPS[g][1]}
        snap = {"settings": {k: v for k, v in (data.get("settings") or {}).items()
                             if k in keys and isinstance(v, str) and len(v) <= MAX_VALUE},
                "channels": [c for c in (data.get("channels") or []) if isinstance(c, dict)
                             and c.get("kind") in ("card", "transfer") and isinstance(c.get("name"), str) and c["name"].strip()]}
        for c in snap["channels"]:
            c["is_active"], c["sort"] = int(bool(c.get("is_active", 1))), int(c.get("sort") or 0)
        main = db.one("SELECT branch_id, id, name FROM registers WHERE org_id=? ORDER BY branch_id, id LIMIT 1",
                      (org_id,))
        carried = [r for r in (data.get("registers") or [])
                   if isinstance(r, dict) and isinstance(r.get("values"), dict)]
        if carried:                           # every device in the file, matched to this machine by branch and id
            # the single `calibration` entry is the device the file was written on, and it is what a person
            # hand-edits: it replaces that device's numbers in the list, with anything the screen would refuse
            # dropped (that device then keeps the pharmacy's record for the number)
            cal = _clean_calibration(data.get("calibration"))
            src = data.get("calibration_id") if isinstance(data.get("calibration_id"), dict) else None
            for r in carried:
                if src and r.get("branch_id") == src.get("branch_id") and r.get("id") == src.get("id"):
                    r["values"] = cal
            # the machine that starts now has its own branch id: the entry that belongs to the device this file
            # was written on is re-pointed at it, so _calibration_for finds it. The other entries keep their own
            # ids and land only if this machine really has that device.
            if main is not None:
                here_ids = {(r["branch_id"], r["id"]) for r in db.all(
                    "SELECT branch_id, id FROM registers WHERE org_id=?", (org_id,))}
                matched = any((r.get("branch_id"), r.get("id")) in here_ids for r in carried)
                for r in carried:
                    same_name = (r.get("name") or "").strip().casefold() == (main["name"] or "").strip().casefold()
                    same_src = bool(src) and r.get("branch_id") == src.get("branch_id") and r.get("id") == src.get("id")
                    # the same device means the same name (a machine that kept only another till must not have
                    # the first till's numbers poured onto it). A clean start mints a NEW branch id and leaves the
                    # register on the default name, so a single register that matched nothing AND still carries
                    # that default name is the fresh install of the device the file came from. A register the
                    # pharmacy named («كاشير الوحيد») is a device it chose: the file's numbers do not land on it
                    # even when it is the only one there, and the screen says they landed nowhere.
                    default_name = (main["name"] or "").strip().casefold() == DEFAULT_REGISTER_NAME.casefold()
                    single_and_unmatched = len(here_ids) == 1 and not matched and default_name
                    if (same_name and (same_src or not src)) or (single_and_unmatched and same_src):
                        r["branch_id"], r["id"] = main["branch_id"], main["id"]
                        break
            snap["calibration"] = carried
        else:
            cal = _clean_calibration(data.get("calibration"))
            if main is not None and cal:      # a file written by the build that carried only the main device
                snap["calibration"] = [{"id": main["id"], "branch_id": main["branch_id"], "name": main["name"],
                                        "values": cal}]
        with db.transaction():
            changed = _apply(db, org_id, snap, list(CARRY_GROUPS),
                             main["id"] if main else None, main["branch_id"] if main else None)
            # Codex P2 on #884: the file names every device, and _apply writes only the one doing the restore. The
            # rest of them land here, each on its own row, or nowhere — a till that printed with the record's
            # defaults while the file held its numbers is the silence this whole change is about.
            others = _write_carried_devices(db, org_id, snap, main)
            if others:
                changed["label_calibration_devices"] = others
                _reset_record_calibration(db, org_id)
            here = {(r["branch_id"], r["id"]) for r in db.all(
                "SELECT branch_id, id FROM registers WHERE org_id=?", (org_id,))}
            want = [(r.get("branch_id"), r.get("id")) for r in (snap.get("calibration") or [])]
            # The audit names only the registers that really got numbers. A carried entry whose values are empty
            # (an old-format file) writes nothing — _write_calibration returns {} — so naming it would be the same
            # lie in miniature as the P2 itself: the record saying something happened that did not.
            carried_ids = ([main["id"]] if main is not None and changed.get("label_calibration") else []) \
                + [d["id"] for d in others]
            skipped_ids = [i for b, i in want if (b, i) not in here]
            _write_skipped(data_dir, snap.get("calibration") or [], here)
            audit.record(db, None, "settings.restore_devices", "organization", org_id,
                         after={"source": CARRY_FILE, "kind": "clean_start", "groups": list(CARRY_GROUPS),
                                "changed": changed,
                                # a device that landed nowhere must not read as a clean success (M-024)
                                "registers_carried": carried_ids, "registers_skipped": skipped_ids},
                         org_id=org_id, user_id=user_id)
    except (OSError, ValueError, TypeError, ValidationFailed) as e:
        try:
            f.replace(f.with_suffix(".bad"))
        except OSError:
            pass
        return {"applied": False, "error": str(e)}
    f.replace(f.with_suffix(".applied"))
    return {"applied": True, "changed": sorted(changed)}
