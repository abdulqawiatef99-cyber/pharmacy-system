"""How the cashier receipt looks (owner sets it once)."""
from __future__ import annotations

import json
import logging
import re

from ..core import audit
from ..core.errors import ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database
from . import logo, qr, qrlinks

log = logging.getLogger("pharm.print.settings")

DEFAULTS = {"paper": 80, "template": "detailed", "title": "", "lines": ["", ""], "footer": "شكرًا لزيارتكم — ألف سلامة",
            "names": "en", "show_cashier": True, "show_customer": True, "show_expiry": False,
            "show_return_policy": True, "label_size": "38x25",
            "label_lang": "browser", "label_barcode_source": "internal", "label_target": "", "label_dpi": 203, "label_gap": 2,
            "label_shift": 0,         # #100: move the label print up (negative) or down (positive), mm
            "label_variant": "current",   # #100: how the TSPL job is built (labels.VARIANTS); saved after a device test
            "label_flip": False,          # #100: driver labels turned 180° (a driver set to print upside down)
            "label_rows": 1,              # #100: labels on one driver page, top to bottom (the pharmacy's 38x25 page = 2)
            "receipt_target": "",
            # #81: no receipt unless the cashier asks or the amount rule picks one; the drawer opens on cash
            # independently of the receipt (direct ESC/POS printers only).
            "auto_receipt": False, "auto_receipt_min": 0, "drawer_on_cash": True, "drawer_timing": "after",
            "time_format": "12", "header": "", "tax_no": "", "cr_no": "", "copies": 1,
            # جزء ج (21/12): the words printed on the customer's copy — "ar" (the default, what the counter prints
            # today) or "en". Not the cashier's screen language: the customer reads the paper, so it is set here once.
            "receipt_lang": "ar",
            # F27: QR code text (a link / WhatsApp), item count and the change due on the receipt.
            # The logo itself lives under its own key (logo.py); get() reports has_logo.
            # qr2 = an optional second code at the bottom (e.g. the location); captions blank = from the link
            "qr_text": "", "qr_caption": "", "qr2_text": "", "qr2_caption": "", "show_item_count": True, "show_change": True,
            # owner 09/12, manager 09/12 (741): the pharmacy's WhatsApp code at the bottom (qrlinks.social_qr)
            # and, under it, one written line each for Facebook and InstaPay (qrlinks.social_note); empty = not printed
            "qr_facebook": "", "qr_whatsapp": "", "qr_instapay": "",
            # #84: which fields go on a label, and the label's own pharmacy name / phone (blank = the receipt's)
            "label_fields": {}, "label_pharmacy": "", "label_phone": "", "label_a4": "6x24",
            # #100 (owner, 12/11): the label's words in English (default) or Arabic; the English pharmacy name
            "label_text_lang": "en", "label_pharmacy_en": "",
            # UX-26 (owner 26/11): discount lines can be hidden (the lines then show net amounts); the rounding line
            # is hidden unless asked for (the total printed is the final amount)
            "show_item_discount": True, "show_invoice_discount": True, "show_rounding": False}
_KEEP = object()
LABEL_SIZES = ("38x25", "50x30", "58x40")
# M-024: the numbers that belong to the printing device itself, not to the pharmacy
CALIBRATION_KEYS = ("label_gap", "label_shift", "label_rows", "label_dpi", "label_flip", "label_variant")
DRAWER_TIMINGS = ("before", "with", "after")


def fmt_when(dt, time_format: str = "12") -> str:
    """Date and time on a receipt: 12-hour with ص/م (the default) or 24-hour, the day day/month/year (owner 05/12)."""
    if time_format == "24":
        return dt.strftime("%d/%m/%Y %H:%M")
    h = dt.hour % 12 or 12
    return f"{dt:%d/%m/%Y} {h}:{dt:%M} {'ص' if dt.hour < 12 else 'م'}"


def fmt_month(iso) -> str:
    """An expiry month the way a person reads it: 2027-05 -> 05/2027 (owner 05/12)."""
    s = str(iso or "")
    return f"{s[5:7]}/{s[:4]}" if len(s) >= 7 and s[4] == "-" else s


DEFAULT_FOOTER = DEFAULTS["footer"]           # the sentence the program ships as the last line


def footer_for(cfg: dict, lang: str) -> str:
    """The last line of the receipt, in the language the customer's copy is set to.

    A footer the owner typed is his own words: it prints exactly as he wrote it, on an Arabic receipt and on an
    English one. Only a footer the program shipped follows the receipt's language. A record written before the
    flag existed has no `footer_own`, and absence is not evidence that the words are ours: when the stored line is
    anything other than the shipped sentence, it is treated as his and left alone."""
    footer = cfg.get("footer") or ""
    if lang != "en":
        return footer
    own = cfg.get("footer_own")
    if own is None:
        own = bool(footer.strip()) and footer.strip() != DEFAULT_FOOTER
    if own and footer.strip():
        return footer
    return "Thank you for your visit — get well soon"


def get(db: Database, org_id: str) -> dict:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key='receipt'", (org_id,))
    try:
        stored = json.loads(r["value"]) if r else {}
    except ValueError:
        stored = {}
    out = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
    from .escpos import RECEIPT_TEMPLATES
    if out["template"] not in RECEIPT_TEMPLATES:
        out["template"] = DEFAULTS["template"]
    from .labels import DEFAULT_FIELDS
    out["label_fields"] = {**DEFAULT_FIELDS, **{k: bool(v) for k, v in (out["label_fields"] or {}).items() if k in DEFAULT_FIELDS}}
    out["has_logo"] = bool(db.one("SELECT 1 FROM org_settings WHERE org_id=? AND key=?", (org_id, logo.KEY)))
    # whether the last line is the owner's own words: set the first time he changes it, and kept from then on, so a
    # footer he typed prints as typed in whatever language, and only an untouched one follows the receipt's language.
    # None (not False) when the record predates the flag: a pharmacy that set its footer before this update has no
    # flag, and reading that as "not his" is how an English receipt swallowed a footer he wrote (Codex on #876).
    out["footer_own"] = stored.get("footer_own")
    return out


def calibration(register=None, defaults: dict | None = None) -> dict:
    """M-024: the label calibration of one device (a registers row): its own numbers, else the pharmacy's
    record, else the program defaults. A device never inherits another device's numbers."""
    base = {k: (defaults or DEFAULTS)[k] for k in CALIBRATION_KEYS}
    if register is None:
        return base
    return {k: (register[k] if register[k] is not None else base[k]) for k in CALIBRATION_KEYS}


def save_calibration(db: Database, ctx: Context, values: dict) -> dict:
    """M-024: write the calibration to the device that is saving (the caller holds the transaction).
    Returns what the device had before, for the audit record."""
    keys = [k for k in CALIBRATION_KEYS if k in values]
    if not keys or ctx.register_id is None or not ctx.branch_id:
        return {}
    row = db.one("SELECT " + ", ".join(keys) + " FROM registers WHERE org_id=? AND branch_id=? AND id=?",
                 (ctx.org_id, ctx.branch_id, ctx.register_id))
    db.execute("UPDATE registers SET " + ", ".join(f"{k}=?" for k in keys)
               + " WHERE org_id=? AND branch_id=? AND id=?",
               (*[values[k] for k in keys], ctx.org_id, ctx.branch_id, ctx.register_id))
    before = {k: (row[k] if row is not None else None) for k in keys}
    if any(before[k] != values[k] for k in keys):
        # M-024: the owner has just set this machine's label numbers by hand. The printing screen's line about a
        # carried device that landed nowhere has been dealt with, so it goes — otherwise it stays until the next
        # clean start and reads as "still missing" on a machine that prints fine.
        from ..core import device_settings
        device_settings.clear_skipped(device_settings.data_dir_for(db))
    return before


def label_barcode_source_ok(value) -> str:
    from .labels import BARCODE_SOURCES
    if value not in BARCODE_SOURCES:
        raise ValidationFailed(msg("print.label_barcode_source_invalid"))
    return value


def label_size_ok(size) -> str:
    from .escpos import PrinterError
    from .labels import parse_size
    try:
        w, h = parse_size(size)
    except PrinterError as e:
        log.exception("label size refused: %r", size)
        raise ValidationFailed(msg("print.label_size_invalid")) from e
    return f"{w:g}x{h:g}"


def label_shift_ok(value) -> float:
    """#100: the vertical shift of the label print in mm (positive = lower), one decimal, within ±10 mm."""
    from .labels import SHIFT_MM
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) > SHIFT_MM:
        raise ValidationFailed(msg("print.label_shift_invalid").format(limit=f"{SHIFT_MM:g}"))
    return round(float(value), 1) + 0.0


def label_variant_ok(value) -> str:
    """#100: one of the named TSPL job variants (labels.VARIANTS)."""
    from .labels import VARIANTS
    if not isinstance(value, str) or value not in VARIANTS:
        raise ValidationFailed(msg("print.label_variant_invalid"))
    return value


def a4_grid(value) -> tuple[int, int]:
    """'6x24' = 6 columns x 24 rows of labels on one A4 sheet."""
    m = re.fullmatch(r"(\d{1,2})x(\d{1,2})", str(value or ""))
    c, r = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    if not (1 <= c <= 8 and 1 <= r <= 40):
        raise ValidationFailed(msg("print.label_a4_grid_invalid"))
    return c, r


def label_identity(db: Database, org_id: str, cfg: dict) -> tuple[str, str]:
    """Pharmacy name and phone on labels: the label's own values, else the receipt's title and phone line
    (line 2), else the registered name. Nothing invented."""
    name = cfg["label_pharmacy"] or cfg["title"]
    if cfg.get("label_text_lang", "en") == "en" and cfg.get("label_pharmacy_en"):
        name = cfg["label_pharmacy_en"]
    if not name:
        r = db.one("SELECT name FROM organizations WHERE id=?", (org_id,))
        name = r["name"] if r else ""
    lines = cfg["lines"] or []
    return name, cfg["label_phone"] or (lines[1] if len(lines) > 1 else "")


def label_price(piasters: int, cfg: dict) -> str:
    """The price on a label in the label's language: "40.00 EGP" or "40.00 ج"."""
    return f"{piasters / 100:,.2f} " + ("ج" if cfg.get("label_text_lang", "en") == "ar" else "EGP")


def label_rows_ok(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 4:
        raise ValidationFailed(msg("print.label_rows_invalid"))
    return value


def label_flip_ok(value) -> bool:
    if not isinstance(value, bool):
        raise ValidationFailed(msg("print.label_flip_invalid"))
    return value


def check_target(value, example: str = "win:POS-80C", allow_browser: bool = False) -> str:
    """A printer typed or picked on the screen: only a network printer or a Windows printer name,
    never a file path (the server would write wherever it was told). "browser" (receipt only) means
    browser printing on purpose, even where PHARM_PRINTER is set."""
    t = str(value or "").strip()
    if allow_browser and t == "browser":
        return t
    if t and not re.fullmatch(r"tcp:[A-Za-z0-9.\-]{1,64}:\d{2,5}|win:[^\x00-\x1f]{1,80}", t):
        raise ValidationFailed(msg("print.target_invalid").format(example=example))
    return t


def save(db: Database, ctx: Context, data: dict) -> dict:
    ctx.require("settings.manage")
    cur = get(db, ctx.org_id)
    cur.pop("has_logo")
    new = dict(cur)
    if "paper" in data:
        if data["paper"] not in (80, 58):
            raise ValidationFailed(msg("print.paper_invalid"))
        new["paper"] = data["paper"]
    if "template" in data:
        from .escpos import RECEIPT_TEMPLATES
        if data["template"] not in RECEIPT_TEMPLATES:
            raise ValidationFailed(msg("print.template_invalid"))
        new["template"] = data["template"]
    if "names" in data:
        if data["names"] not in ("en", "ar", "both"):
            raise ValidationFailed(msg("print.names_language_invalid"))
        new["names"] = data["names"]
    if "label_barcode_source" in data:
        new["label_barcode_source"] = label_barcode_source_ok(data["label_barcode_source"])
    if "label_size" in data:
        new["label_size"] = label_size_ok(data["label_size"])       # a preset or the owner's own W x H (#84)
    if "label_fields" in data:
        from .labels import DEFAULT_FIELDS
        if not isinstance(data["label_fields"], dict) or set(data["label_fields"]) - set(DEFAULT_FIELDS):
            raise ValidationFailed(msg("print.label_fields_invalid"))
        new["label_fields"] = {**cur["label_fields"], **{k: bool(v) for k, v in data["label_fields"].items()}}
    for k in ("label_pharmacy", "label_phone", "label_pharmacy_en"):
        if k in data:
            new[k] = str(data[k] or "").strip()[:40]
    if "label_text_lang" in data:
        if data["label_text_lang"] not in ("ar", "en"):
            raise ValidationFailed(msg("print.label_text_lang_invalid"))
        new["label_text_lang"] = data["label_text_lang"]
    if "label_a4" in data:
        c, r = a4_grid(data["label_a4"])
        new["label_a4"] = f"{c}x{r}"
    if "label_lang" in data:
        from .labels import LANGS
        if data["label_lang"] not in LANGS:
            raise ValidationFailed(msg("print.label_printer_kind_invalid"))
        new["label_lang"] = data["label_lang"]
    for k, example in (("label_target", "win:Xprinter XP-365B"), ("receipt_target", "win:POS-80C")):
        if k in data:
            new[k] = check_target(data[k], example, allow_browser=k == "receipt_target")
    if new["label_lang"] == "driver" and new["label_target"] and not new["label_target"].startswith("win:"):
        # #100: the Windows driver prints only to a Windows printer (a network address has no driver here)
        raise ValidationFailed(msg("print.driver_needs_windows_printer"))
    if "label_dpi" in data:
        if data["label_dpi"] not in (203, 300):
            raise ValidationFailed(msg("print.label_dpi_invalid"))
        new["label_dpi"] = data["label_dpi"]
    if "label_gap" in data:
        if not isinstance(data["label_gap"], int) or not 0 <= data["label_gap"] <= 10:
            raise ValidationFailed(msg("print.label_gap_invalid"))
        new["label_gap"] = data["label_gap"]
    if "label_shift" in data:
        new["label_shift"] = label_shift_ok(data["label_shift"])
    if "label_variant" in data:
        new["label_variant"] = label_variant_ok(data["label_variant"])
    if "label_flip" in data:
        new["label_flip"] = label_flip_ok(data["label_flip"])
    if "label_rows" in data:
        new["label_rows"] = label_rows_ok(data["label_rows"])
    for k in ("title", "footer", "header"):
        if k in data:
            value = str(data[k] or "").strip()[:80]
            if k == "footer" and value != cur["footer"]:
                new["footer_own"] = True          # his line from now on, even if he types it back to the default
            new[k] = value
    for k in ("tax_no", "cr_no"):
        if k in data:
            new[k] = str(data[k] or "").strip()[:30]
    if "auto_receipt_min" in data:
        v = data["auto_receipt_min"]
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 100_000_000:
            raise ValidationFailed(msg("print.auto_receipt_min_invalid"))
        new["auto_receipt_min"] = v
    if "drawer_timing" in data:
        if data["drawer_timing"] not in DRAWER_TIMINGS:
            raise ValidationFailed(msg("print.drawer_timing_invalid"))
        new["drawer_timing"] = data["drawer_timing"]
    if "time_format" in data:
        if data["time_format"] not in ("12", "24"):
            raise ValidationFailed(msg("print.time_format_invalid"))
        new["time_format"] = data["time_format"]
    if "receipt_lang" in data:
        if data["receipt_lang"] not in ("ar", "en"):
            raise ValidationFailed(msg("print.receipt_lang_invalid"))
        new["receipt_lang"] = data["receipt_lang"]
    if "copies" in data:
        if data["copies"] not in (1, 2, 3):
            raise ValidationFailed(msg("print.copies_invalid"))
        new["copies"] = data["copies"]
    if "lines" in data:
        if not isinstance(data["lines"], list):
            raise ValidationFailed(msg("print.lines_invalid"))
        new["lines"] = [str(x or "").strip()[:60] for x in data["lines"][:3]]
    for k in ("qr_text", "qr2_text") + qrlinks.SOCIAL_KEYS:
        if k in data:
            # a mobile number becomes its WhatsApp link
            t = qrlinks.social_link(k, data[k]) if k in qrlinks.SOCIAL_KEYS else qrlinks.normalize(data[k])
            if t:
                try:
                    qr.encode(t)
                except qr.QRTooLong as e:
                    log.exception("qr text too long: %d bytes", len(str(data[k]).encode("utf-8")))
                    raise ValidationFailed(msg("print.qr_too_long").format(
                        limit=qr.capacity(qr.MAX_VERSION), half=qr.capacity(qr.MAX_VERSION) // 2))
            new[k] = t
    for k in ("qr_caption", "qr2_caption"):
        if k in data:
            new[k] = str(data[k] or "").strip()[:40]
    png = _KEEP
    if "logo" in data:              # data URL from the settings page; "" / null removes the logo
        png = logo.clean(data["logo"]) if data["logo"] else None
    for k in ("show_cashier", "show_customer", "show_expiry", "show_return_policy", "auto_receipt", "drawer_on_cash",
              "show_item_count", "show_change", "show_item_discount", "show_invoice_discount", "show_rounding"):
        if k in data:
            new[k] = bool(data[k])
    device = {k: new[k] for k in CALIBRATION_KEYS if k in data}
    on_device = bool(device) and ctx.register_id is not None
    if on_device:
        for k in device:            # the pharmacy's record keeps the defaults a device without its own reads
            new[k] = cur[k]
    if data.get("preview") is True:
        from .service import receipt_preview
        preview_logo = logo.get_png(db, ctx.org_id) if png is _KEEP else png
        # M-023: the screen picks which receipt state to preview (cash, delivery, credit, void)
        return {"png": receipt_preview(db, ctx, new, preview_logo, sample=str(data.get("sample") or "store"))}
    with db.transaction():
        if on_device:               # M-024: the calibration stays with the device that saved it
            before = save_calibration(db, ctx, device)
            if any(before.get(k) != device[k] for k in device):   # a save that changed nothing leaves no audit row
                audit.record(db, ctx, "settings.label_calibration", "register", str(ctx.register_id),
                             before=before, after=device)
        if png is not _KEEP:
            audit.record(db, ctx, "settings.receipt_logo", "organization", ctx.org_id,
                         after=logo.store(db, ctx.org_id, png))
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?, 'receipt', ?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value", (ctx.org_id, json.dumps(new, ensure_ascii=False)))
        if set(data) != {"logo"}:          # a logo-only upload leaves the settings record alone
            audit.record(db, ctx, "settings.receipt", "organization", ctx.org_id, before=cur, after=new)
    out = get(db, ctx.org_id)
    if ctx.register_id is not None:        # M-024: the screen gets back what this device prints with
        from ..sales import registers
        row = registers.current(db, ctx)
        if row is not None:
            out.update(calibration(row, out))
    return out
