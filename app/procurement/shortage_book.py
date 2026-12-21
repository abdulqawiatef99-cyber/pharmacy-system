"""كشكول النواقص: the notebook the staff write in instead of a WhatsApp group.

The owner asked for it on 14/12/2026: «هنضيف عليه شيء زي مجموعة الواتساب، اسمه كشكول النواقص».
Any person with an account writes a message from his own login and adds up to four pictures; every
message carries its author's name and its time. One button turns a message into an item on the shortage
list that already exists (the «أضف إلى النواقص» flag and note): the item is marked short and the message
becomes its note, with the quantity asked for if the person typed one.

On 21/12/2026 the owner asked for it to read like a WhatsApp chat, with an assistant that suggests the item
and the quantity and only suggests (his request in our words), and the agreed plan (plans/shortage-book-chat-agreed-draft-
2026-12-21.md) fixed the shape of the first version:
- a reply, a picture from the camera or from a file, the sender and the time, an unread mark, and a way in
  from the sales screen — all behind one owner switch that is off until he opens it, with this same old
  screen as the way back;
- one message may name several items: every conversion is its own row in `shortage_book_conversions`, and
  the person converts item by item. The assistant may propose a card for each item; it never splits a
  message into records by itself;
- «مطلوب» and «وصل» are manual marks on a conversion (the permission `shortages.convert`). An approved
  purchase invoice that holds the item afterwards shows a hint with its number and the quantity received,
  and the hint is not a mark;
- the states of the full order cycle (requested, partly arrived, arrived, cancelled) live in the same table
  from the same migration, even though this version sets only the first and the third.

Nothing leaves the device: the text sits in `shortage_book_messages`, and each picture is a file under the
program's own upload folder, linked from `shortage_book_images`, served by its id behind the permission.
No WhatsApp, no outside service, nothing paid.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..core import audit
from ..core.clock import local_today
from ..core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ..core.messages import msg
from ..core.permissions import Context
from ..db import Database, new_id
from . import suppliers

MAX_TEXT = 500                       # one message, long enough for a list of items and short enough to read
MAX_IMAGES = 4                       # a picture of the empty shelf and one of the box is usually enough
MAX_IMAGE_BYTES = 8 * 1024 * 1024    # the same ceiling the transfer screenshots use
KINDS = {b"\x89PNG": ("image/png", ".png"), b"\xff\xd8\xff": ("image/jpeg", ".jpg")}

# ------------------------------------------------------------------ the switch (owner only)
# الشكل الجديد (شاشة المحادثة) مغلق من أول يوم، ولا يفتحه إلا المالك من نفس الشاشة — بنفس شكل مفتاح
# «تصفير المنتهي جماعي»: مفتاح في org_settings، فحص على السيرفر في كل مسار جديد، وسطر في سجل العمليات عند
# كل فتح أو إغلاق. الشاشة القديمة تعمل كما هي وهو مغلق، وهي طريق الرجوع (الخطة، البند ١١).
CHAT_KEY = "shortage_chat"
# العلامات التي تعرضها هذه النسخة: «مطلوب» ثم «وصل». والحالتان الباقيتان من دورة الطلب محفوظتان في الجدول
# ولا تُكتبان من هنا بعد (الخطة، البند ١٤).
MARKS = ("requested", "arrived")
LIFECYCLE = ("requested", "partly_arrived", "arrived", "cancelled")
# الانتقالات المسموحة: لا قفز من مطلوب إلى وصل ثم رجوع خطوة، والعلامة تُرفع خطوة واحدة لو ضغط شخص بالخطأ.
MARK_STEPS = {(None, "requested"), (None, "arrived"), ("requested", "arrived"),
              ("requested", None), ("arrived", "requested")}
SUGGEST_KEEP_DAYS = 90               # اقتراح لم يُقبل بعد ٩٠ يومًا يُمسح (الخطة، البند ١٢)
REPLY_PREVIEW = 120


def _now() -> str:
    """وقت التغيير بنفس صيغة بقية البرنامج (UTC بالثواني وأجزائها)، حتى يُقارن بوقت اعتماد فاتورة الشراء."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def chat_enabled(db: Database, org_id: str) -> bool:
    r = db.one("SELECT value FROM org_settings WHERE org_id=? AND key=?", (org_id, CHAT_KEY))
    try:
        return bool(r and json.loads(r["value"]).get("enabled") is True)
    except (ValueError, AttributeError, TypeError):
        return False


def set_chat_enabled(db: Database, ctx: Context, on) -> dict:
    """فتح أو إغلاق الشكل الجديد: المالك وحده، وبصلاحية الإعدادات، وبسطر في سجل العمليات."""
    if not ctx.is_owner:                      # المالك أولًا: لا صندوق موافقة يقدر يفتحه لغيره
        raise Forbidden(msg("shortage_chat.owner_only"), code="owner_only")
    ctx.require("settings.manage")
    if not isinstance(on, bool):
        raise ValidationFailed(msg("shortage_chat.switch_invalid"), code="switch_invalid")
    with db.transaction():
        before = chat_enabled(db, ctx.org_id)
        db.execute("INSERT INTO org_settings (org_id, key, value) VALUES (?,?,?) ON CONFLICT(org_id, key)"
                   " DO UPDATE SET value=excluded.value",
                   (ctx.org_id, CHAT_KEY, json.dumps({"enabled": on})))
        audit.record(db, ctx, "settings.shortage_chat", "organization", ctx.org_id,
                     before={"enabled": before}, after={"enabled": on})
    return {"enabled": on}


def _require_chat(db: Database, ctx: Context) -> None:
    """كل مسار جديد في الشاشة يمر من هنا: الصلاحية، ثم المفتاح على السيرفر — لا يكفي أن يخفي الزر."""
    ctx.require("shortages.book")
    if not chat_enabled(db, ctx.org_id):
        raise Conflict(msg("shortage_chat.off"), code="shortage_chat_off")


def _sniff(data: bytes) -> tuple[str, str]:
    """A picture by its own bytes, never by the name the phone gave the file."""
    for magic, v in KINDS.items():
        if data.startswith(magic):
            return v
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ValidationFailed("الملف ليس صورة: اختر صورة PNG أو JPG أو WEBP")


def _prepared(images) -> list[tuple[bytes, str, str, str]]:
    """The pictures of one message, checked before anything is written: count, size and type."""
    images = list(images or ())
    if len(images) > MAX_IMAGES:
        raise ValidationFailed(f"أقصى عدد صور في الرسالة الواحدة {MAX_IMAGES}")
    out = []
    for data, filename in images:
        if not data:
            raise ValidationFailed("الصورة فارغة")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValidationFailed("الصورة أكبر من 8 ميجابايت")
        mime, ext = _sniff(data)
        out.append((data, Path(filename or "صورة").name[:200], mime, ext))
    return out


def _images(db: Database, org_id: str, message_ids: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if not message_ids:
        return out
    slots = ",".join("?" * len(message_ids))
    for r in db.all(f"SELECT si.id, si.message_id, f.mime_type FROM shortage_book_images si"
                    f" JOIN source_files f ON f.id=si.file_id"
                    f" WHERE si.org_id=? AND si.message_id IN ({slots}) ORDER BY si.position, si.id",
                    (org_id, *message_ids)):
        out.setdefault(r["message_id"], []).append({"id": r["id"], "mime_type": r["mime_type"]})
    return out


_COLUMNS = ("SELECT m.id, m.body, m.created_at, m.user_id, m.converted_item_id, m.converted_at,"
            " m.converted_by, m.reply_to_id, u.full_name by_name, cu.full_name converted_by_name,"
            " i.name_ar item_name_ar, i.name_en item_name_en"
            " FROM shortage_book_messages m LEFT JOIN users u ON u.id=m.user_id"
            " LEFT JOIN users cu ON cu.id=m.converted_by"
            # اسم الصنف المحوَّل: الشاشة القديمة تقرأه من هنا، وهي ما يراه الجميع والمفتاح مقفول
            " LEFT JOIN items i ON i.id=m.converted_item_id AND i.org_id=m.org_id")


def _conversions(db: Database, org_id: str, message_ids: list[str]) -> dict[str, list[dict]]:
    """تحويلات الرسائل المعروضة: صنف صنف، بمن حوّله ومتى، وبعلامته ووقتها."""
    out: dict[str, list[dict]] = {}
    if not message_ids:
        return out
    slots = ",".join("?" * len(message_ids))
    for r in db.all("SELECT c.id, c.message_id, c.item_id, c.qty, c.status, c.created_at, c.created_by,"
                    " c.status_at, c.status_by, u.full_name created_by_name, i.name_ar, i.name_en"
                    " FROM shortage_book_conversions c"
                    " LEFT JOIN users u ON u.id=c.created_by"
                    " LEFT JOIN items i ON i.id=c.item_id AND i.org_id=c.org_id"
                    f" WHERE c.org_id=? AND c.message_id IN ({slots}) ORDER BY c.rowid",
                    (org_id, *message_ids)):
        out.setdefault(r["message_id"], []).append(dict(r))
    return out


def _invoice_hints(db: Database, org_id: str, conversions: list[dict]) -> dict[str, dict]:
    """فاتورة شراء معتمدة بعد علامة «مطلوب» فيها هذا الصنف: رقمها والكمية التي دخلت بها. تلميح يُقرأ بجانب
    العلامة، وليس علامة: الفاتورة قد تنزل ناقصة أو تُرجَع أو تُلغى (الخطة، البند ٣). قراءة فقط."""
    out: dict[str, dict] = {}
    for c in conversions:
        if c.get("status") != "requested" or not c.get("status_at"):
            continue
        r = db.one("SELECT pi.id, pi.invoice_no, pi.approved_at,"
                   " sum(coalesce(l.qty, 0) + coalesce(l.bonus_qty, 0)) qty"
                   " FROM purchase_invoices pi JOIN purchase_invoice_lines l ON l.invoice_id=pi.id"
                   " WHERE pi.org_id=? AND pi.status='approved' AND l.org_id=pi.org_id AND l.item_id=?"
                   " AND pi.approved_at>=? GROUP BY pi.id ORDER BY pi.approved_at, pi.id LIMIT 1",
                   (org_id, c["item_id"], c["status_at"]))
        if r:
            out[c["id"]] = {"invoice_id": r["id"], "invoice_no": r["invoice_no"], "qty": int(r["qty"] or 0),
                            "approved_at": r["approved_at"]}
    return out


def _replies(db: Database, org_id: str, rows: list[dict]) -> dict[str, dict]:
    """الرسائل التي رُدَّ عليها: صاحبها وأول ١٢٠ حرفًا، أو «صورة» لو كانت صورًا بلا كلام."""
    ids = sorted({r["reply_to_id"] for r in rows if r.get("reply_to_id")})
    out: dict[str, dict] = {}
    if not ids:
        return out
    slots = ",".join("?" * len(ids))
    pics = {r["message_id"] for r in db.all(
        f"SELECT DISTINCT message_id FROM shortage_book_images WHERE org_id=? AND message_id IN ({slots})",
        (org_id, *ids))}
    for r in db.all(f"SELECT m.id, m.body, u.full_name by_name FROM shortage_book_messages m"
                    f" LEFT JOIN users u ON u.id=m.user_id WHERE m.org_id=? AND m.id IN ({slots})",
                    (org_id, *ids)):
        body = (r["body"] or "").strip()
        out[r["id"]] = {"id": r["id"], "by_name": r["by_name"],
                        "preview": body[:REPLY_PREVIEW] if body else ("image" if r["id"] in pics else "")}
    return out


def _suggestions(db: Database, org_id: str, message_ids: list[str]) -> dict[str, list[dict]]:
    """مفصولة بقرار 22/12/2026 — محفوظة كما هي حتى يعود المساعد بقاعدة المطابقة التامة."""
    """الاقتراح المنتظر فقط: ما قبله شخص أو رفضه لا يُعرض مرة أخرى."""
    if not message_ids:
        return {}
    slots = ",".join("?" * len(message_ids))
    out: dict[str, list[dict]] = {}
    for r in db.all("SELECT s.id, s.message_id, s.item_id, s.qty, s.score, s.created_at,"
                    " i.name_ar, i.name_en, i.pack_size, i.base_unit_name"
                    " FROM shortage_assist_suggestions s LEFT JOIN items i ON i.id=s.item_id"
                    f" WHERE s.org_id=? AND s.outcome='pending' AND s.message_id IN ({slots})"
                    " ORDER BY s.created_at, s.rowid", (org_id, *message_ids)):
        d = dict(r)
        d["reason"] = "exact" if d["score"] >= 1000 else ("prefix" if d["score"] >= 850 else "match")
        out.setdefault(d["message_id"], []).append(d)
    return out


def _one(db: Database, org_id: str, message_id: str) -> dict | None:
    r = db.one(_COLUMNS + " WHERE m.id=? AND m.org_id=?", (message_id, org_id))
    if r is None:
        return None
    d = dict(r)
    d["images"] = _images(db, org_id, [message_id]).get(message_id, [])
    d["conversions"] = _conversions(db, org_id, [message_id]).get(message_id, [])
    return d


def _decorate(db: Database, org_id: str, rows: list[dict]) -> list[dict]:
    """شكل شاشة المحادثة: الردّ والتحويلات وعلاماتها وتلميح فاتورة الشراء والاقتراح، لكل الرسائل بدفعة واحدة."""
    if not rows:
        return rows
    ids = [r["id"] for r in rows]
    convs = _conversions(db, org_id, ids)
    hints = _invoice_hints(db, org_id, [c for cs in convs.values() for c in cs])
    replies = _replies(db, org_id, rows)
    for r in rows:
        r["reply_to"] = replies.get(r.get("reply_to_id") or "")
        r["conversions"] = convs.get(r["id"], [])
        for c in r["conversions"]:
            c["invoice_hint"] = hints.get(c["id"])
        r["suggestions"] = []              # المساعد مفصول (قرار 22/12): لا كارت يُعرض
    return rows


def _record_suggestions(db: Database, ctx: Context, message_id: str, text: str) -> None:
    """المساعد المحلي: يقرأ النص، ويحفظ سطوره هو فقط. لا يمسّ صنفًا ولا مخزونًا ولا ملاحظة.
    مفصولة بقرار 22/12/2026: لا تُنادى من أي مكان، والاستيراد صار داخل الدالة حتى تبقى الوحدة غير مستوردة."""
    from . import shortage_assist  # noqa: F401  — الاستيراد هنا وحده، فلا تُحمَّل الوحدة ما دام المساعد مفصولًا
    found = shortage_assist.suggest(db, ctx, text)
    if not found:
        return                            # غير متأكد: لا كارت ولا صف
    with db.transaction():
        for s in found:
            db.execute("INSERT INTO shortage_assist_suggestions (id, org_id, message_id, source, item_id, qty,"
                       " score, candidates_json, outcome) VALUES (?,?,?,?,?,?,?,?,'pending')",
                       (new_id(), ctx.org_id, message_id, "local", s["item_id"], s["qty"], s["score"],
                        json.dumps(s["candidates"][:shortage_assist.MAX_CANDIDATES], ensure_ascii=False)))


def prune_suggestions(db: Database, org_id: str) -> int:
    """مفصولة بقرار 22/12/2026 — لا تُنادى، ومحفوظة حتى يعود المساعد."""
    """الاقتراحات التي لم تُقبل وتجاوزت ٩٠ يومًا: تُمسح، فالجدول يكبر مع كل رسالة ولا أحد يمسحه (الخطة، ١٢).
    المقبول يبقى: هو الدليل على ما فعله المساعد. تُنادى مع كتابة رسالة، فالسطر الذي يُمسح قديم جدًا."""
    cut = (datetime.now(timezone.utc) - timedelta(days=SUGGEST_KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with db.transaction():
        return db.execute("DELETE FROM shortage_assist_suggestions WHERE org_id=? AND outcome<>'accepted'"
                          " AND created_at<?", (org_id, cut)).rowcount


def post(db: Database, upload_dir: Path, ctx: Context, text, images=(), reply_to=None) -> dict:
    """One message: what the person wrote and the pictures he sent with it. Either of them is enough.
    `reply_to` is the message being answered — same pharmacy only, and only while the new screen is open."""
    ctx.require("shortages.book")
    if text is not None and not isinstance(text, str):
        raise ValidationFailed("الرسالة يجب أن تكون نصًا")
    body = (text or "").strip()
    if len(body) > MAX_TEXT:
        raise ValidationFailed(f"الرسالة أطول من {MAX_TEXT} حرف")
    prepared = _prepared(images)
    if not body and not prepared:
        raise ValidationFailed("اكتب الرسالة أو أضف صورة")
    chat = chat_enabled(db, ctx.org_id)
    parent = None
    if reply_to not in (None, ""):
        _require_chat(db, ctx)               # الردّ من الشاشة الجديدة: لا يُكتب في مفتاح مغلق
        parent = db.one("SELECT id FROM shortage_book_messages WHERE id=? AND org_id=?",
                        (str(reply_to), ctx.org_id))
        if parent is None:
            raise NotFound(msg("shortage_chat.reply_missing"))
    # the files land first, outside the transaction, exactly like a transfer screenshot: a name taken from the
    # picture's own checksum, and a folder the program builds, never one a phone's file name could reach
    folder = upload_dir / ctx.org_id / "shortage-book"
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for data, filename, mime, ext in prepared:
        sha = hashlib.sha256(data).hexdigest()
        path = folder / f"{sha}{ext}"
        if not path.exists():
            tmp = path.with_suffix(ext + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        files.append((sha, filename, mime, len(data), path))
    mid = new_id()
    with db.transaction():
        db.execute("INSERT INTO shortage_book_messages (id, org_id, user_id, body, reply_to_id)"
                   " VALUES (?,?,?,?,?)", (mid, ctx.org_id, ctx.user_id, body, parent["id"] if parent else None))
        for pos, (sha, filename, mime, size, path) in enumerate(files):
            fid = new_id()
            db.execute("INSERT INTO source_files (id, org_id, sha256, filename, mime_type, size_bytes,"
                       " storage_path, uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
                       (fid, ctx.org_id, sha, filename, mime, size, str(path), ctx.user_id))
            db.execute("INSERT INTO shortage_book_images (id, org_id, message_id, file_id, position)"
                       " VALUES (?,?,?,?,?)", (new_id(), ctx.org_id, mid, fid, pos))
        audit.record(db, ctx, "shortage_book.post", "shortage_book", mid,
                     after={"chars": len(body), "images": len(files),
                            "reply_to": parent["id"] if parent else None})
    # المساعد مفصول بقرار 22/12/2026: لا يُنادى هنا ولا في أي مسار. الكشكول يعمل بلا اقتراح واحد:
    # الشخص يكتب الصنف أو يختاره، والكشكول يسجّل ما اختاره هو. يعود المساعد لما يحقق قاعدة المطابقة التامة.
    m = _one(db, ctx.org_id, mid)
    return _decorate(db, ctx.org_id, [m])[0] if chat else m


def listing(db: Database, ctx: Context, limit: int = 200, after: str | None = None,
            chat: bool = False, before: str | None = None) -> list[dict]:
    """The newest messages, oldest first (a chat reads downwards). Each one with its author, its time and its
    pictures; a message that became an item says which item, so the button is not offered twice.

    `after` asks only for what came after one message the screen already shows (the ten-second refresh);
    `before` asks for the page just above one the screen already shows (the «رسايل أقدم» button);
    the two are one cursor, not two: a call with both is refused rather than letting `after` win and
    leaving the caller believing he paged backwards;
    `chat` adds the conversation fields — the quoted reply, the conversions with their marks, the invoice
    hint and the assistant's cards — and is only ever set while the owner's switch is open."""
    ctx.require("shortages.book")
    if after and before:      # مؤشر واحد: لو قبل الاثنين لصمت `before` وقرأ المُنادي صفحة إلى الأمام
        raise ValidationFailed(msg("shortage_chat.one_cursor"), code="one_cursor")
    where, params = ["m.org_id=?"], [ctx.org_id]
    # `after`: من المؤشر إلى الأمام، تصاعديًا. الأقدم أولًا بعد المؤشر، فما زاد عن الصفحة ينتظر الدورة القادمة
    # ولا يُقفز فوقه (بالترتيب التنازلي كان الجلب يأخذ أحدث ٥٠ ويترك الأقدم في الطريق إلى الأبد). والترتيب
    # بـrowid: ترتيب الإدخال، لا ساعة قد ترجع خطوة ولا معرّفًا لا يتبع الإدخال.
    order = " ORDER BY m.rowid ASC LIMIT ?" if after else " ORDER BY m.rowid DESC LIMIT ?"
    if after or before:
        anchor = db.one("SELECT rowid FROM shortage_book_messages WHERE id=? AND org_id=?",
                        (str(after or before), ctx.org_id))
        if anchor is None:
            raise NotFound(msg("shortage_chat.message_missing"))
        # before: أحدث صفحة قبل المؤشر، ثم تُقلب فتُقرأ من الأقدم إلى الأحدث كما تقرأ الشاشة
        where.append("m.rowid>?" if after else "m.rowid<?")
        params += [anchor["rowid"]]
    rows = list(db.all(_COLUMNS + " WHERE " + " AND ".join(where) + order,
                       (*params, max(1, int(limit)))))
    if not after:
        rows.reverse()
    imgs = _images(db, ctx.org_id, [r["id"] for r in rows])
    out = []
    for r in rows:
        d = dict(r)
        d["images"] = imgs.get(d["id"], [])
        out.append(d)
    return _decorate(db, ctx.org_id, out) if chat else out


def image(db: Database, upload_dir: Path, ctx: Context, image_id: str) -> tuple[bytes, str]:
    """One picture, for the screen. Only from this pharmacy's own shortage-book folder, by the file's name,
    and only for a person who may open the book: the id is the way in, never a path."""
    ctx.require("shortages.book")
    r = db.one("SELECT f.storage_path, f.mime_type, f.org_id FROM shortage_book_images si"
               " JOIN source_files f ON f.id=si.file_id WHERE si.id=? AND si.org_id=?",
               (image_id, ctx.org_id))
    if not r:
        raise NotFound("الصورة غير موجودة")
    p = upload_dir / r["org_id"] / "shortage-book" / Path(r["storage_path"]).name
    if not p.exists():
        raise NotFound("الصورة غير موجودة")
    return p.read_bytes(), r["mime_type"]


_NOTE_SEPARATOR = " · "


def _merge_note(had: dict, text: str) -> tuple[str, list]:
    old = (had.get("note") or "").strip()
    parts = had.get("_book_parts")
    # Legacy and manual notes are one part, even if a person typed the separator inside them.
    if not (isinstance(parts, list) and all(
        isinstance(p, list) and len(p) == 2 and isinstance(p[0], str) and p[0]
        and (p[1] is None or isinstance(p[1], str)) for p in parts
    ) and _NOTE_SEPARATOR.join(p[0] for p in parts) == old):
        parts = [[old, old]] if old else []
    if not text or any(original == text for _, original in parts):
        return old, parts

    latest = text[:suppliers.NOTE_MAX].rstrip()
    room = suppliers.NOTE_MAX - len(latest) - len(_NOTE_SEPARATOR)
    kept = []
    for shown, original in parts:
        if room <= 0:
            break
        if len(shown) <= room:
            kept.append([shown, original])
            room -= len(shown) + len(_NOTE_SEPARATOR)
        else:
            prefix = shown[:room].rstrip()
            if prefix:
                kept.append([prefix, None])  # a fragment is not proof of an exact earlier entry
            break
    kept.append([latest, text])  # retain exact identity even for new messages longer than the preview
    return _NOTE_SEPARATOR.join(shown for shown, _ in kept), kept


def _open_order(db: Database, ctx: Context, item_id: str) -> bool:
    """هل الصنف في طلبية لم تُستلم كلها؟ الطلبية محفوظة في إعدادات الصيدلية (purchase_plan)، والفرع هو فرع
    من يسأل. قراءة فقط، وبلا صلاحية الشراء: التحويل لا يحتاجها."""
    from . import purchase_plan
    for o in purchase_plan._load(db, ctx.org_id):     # noqa: SLF001 — نفس الحزمة، والقراءة فقط
        if o.get("branch_id") != ctx.branch_id:
            continue
        for ln in o.get("lines", []):
            if not isinstance(ln, dict) or ln.get("item_id") != item_id or ln.get("status") == "na":
                continue
            if int(ln.get("got") or 0) < int(ln.get("packs") or 0):
                return True
    return False


def convert_check(db: Database, ctx: Context, message_id: str, item_id: str) -> dict:
    """قبل التحويل: هل الصنف ناقص في القائمة بالفعل، أو في طلبية لم تكتمل؟ الشاشة تقول ذلك وتعرض «أضف
    ملاحظتي». الفحص على السيرفر، والتحويل نفسه يمرّ بنفس الفحص ويُخبر بما وجده (الخطة، البند ٤)."""
    _require_chat(db, ctx)
    ctx.require("shortages.convert")
    m = db.one("SELECT id FROM shortage_book_messages WHERE id=? AND org_id=?", (message_id, ctx.org_id))
    if m is None:
        raise NotFound(msg("shortage_chat.message_missing"))
    it = db.one("SELECT id, name_ar, name_en, shortage_at, hidden FROM items WHERE id=? AND org_id=?"
                " AND status='active' AND coalesce(is_service,0)=0", (item_id, ctx.org_id))
    if not it or (it["hidden"] and not ctx.can("items.hidden")):
        raise NotFound("الصنف غير موجود")
    had = suppliers._notes(db, ctx.org_id).get(item_id) or {}
    return {"item_id": item_id, "name_ar": it["name_ar"], "name_en": it["name_en"],
            "already_short": bool(it["shortage_at"]), "open_order": _open_order(db, ctx, item_id),
            "note": had.get("note"), "qty": had.get("qty")}


def convert(db: Database, ctx: Context, message_id: str, item_id: str, qty=None) -> dict:
    """Turn one message into an item on the shortage list: the item is marked short, and what the person wrote
    becomes the note written next to it, with the quantity asked for.

    One message may become several items (the owner's plan, 21/12/2026): every conversion is its own row, so
    «خلص أموكسيسيلين وبنادول» converts both, each with its own mark. The same item from the same message is
    still refused once — that is a double tap, not a second request."""
    ctx.require("shortages.convert")
    warnings: list[str] = []
    # the read, the checks and every write are one transaction: two taps on the same message at the same moment
    # (a double click, two cashiers) can never mark two items short, and the second one is refused, not merged
    with db.transaction():
        m = db.one("SELECT * FROM shortage_book_messages WHERE id=? AND org_id=?", (message_id, ctx.org_id))
        if m is None:
            raise NotFound("الرسالة غير موجودة")
        # the same rows the shortage list and the order plan read (suppliers.shortages, purchase_plan): an archived
        # item or a service would take the flag and the note and never show on any screen
        it = db.one("SELECT id, name_ar, name_en, hidden, shortage_at FROM items WHERE id=? AND org_id=?"
                    " AND status='active' AND coalesce(is_service,0)=0", (item_id, ctx.org_id))
        if not it or (it["hidden"] and not ctx.can("items.hidden")):  # as the shortage list: a hidden item is not seen
            raise NotFound("الصنف غير موجود")
        if db.one("SELECT 1 FROM shortage_book_conversions WHERE org_id=? AND message_id=? AND item_id=?",
                  (ctx.org_id, message_id, item_id)):
            raise Conflict(msg("shortage_chat.converted_already"))
        # والمفتاح مقفول، الشاشة القديمة عقدها: رسالة واحدة = صنف واحد، وهو ما كان يضمنه العمود الواحد
        # (converted_item_id) قبل هذا التحديث. والرفض هنا عن الرسالة لا عن الصنف: الصنف الثاني لم يُحوَّل
        # بعد، فالنص يقول ذلك ويدل على شاشة المحادثة. التحويل صنفًا صنفًا للمفتاح المفتوح وحده.
        if m["converted_item_id"] and not chat_enabled(db, ctx.org_id):
            raise Conflict(msg("shortage_chat.message_converted"))
        if it["shortage_at"]:
            warnings.append(msg("shortage_chat.already_short"))
        if _open_order(db, ctx, item_id):
            warnings.append(msg("shortage_chat.in_open_order"))
        # The item may already have a note and quantity. Keep these on picture-only transfers, keep an existing
        # quantity unless explicitly changed, and use the most recent text for the limited note preview.
        had = suppliers._notes(db, ctx.org_id).get(item_id) or {}
        note, parts = _merge_note(had, (m["body"] or "").strip())
        if (qty is None or (isinstance(qty, str) and not qty.strip())) and had.get("qty"):
            qty = had["qty"]
        n = db.execute("UPDATE items SET shortage_by=CASE WHEN shortage_at IS NULL THEN ? ELSE shortage_by END,"
                       " shortage_at=coalesce(shortage_at, ?) WHERE id=? AND org_id=?",
                       (ctx.user_id, local_today().isoformat(), item_id, ctx.org_id)).rowcount
        if not n:
            raise NotFound("الصنف غير موجود")
        audit.record(db, ctx, "item.shortage", "item", item_id, after={"on": True, "book_message": message_id})
        saved = suppliers.save_shortage_note(db, ctx, item_id, note or None, qty, book_parts=parts)
        # the child row is the record that this message asked for this item; the old column keeps the first one
        # only, so the classic screen (and anything else reading it) still says «حوّلت»
        db.execute("INSERT INTO shortage_book_conversions (id, org_id, message_id, item_id, qty, created_by)"
                   " VALUES (?,?,?,?,?,?)",
                   (new_id(), ctx.org_id, message_id, item_id, (saved or {}).get("qty"), ctx.user_id))
        db.execute("UPDATE shortage_book_messages SET converted_item_id=coalesce(converted_item_id, ?),"
                   " converted_at=coalesce(converted_at, ?), converted_by=coalesce(converted_by, ?)"
                   " WHERE id=? AND org_id=?",
                   (item_id, local_today().isoformat(), ctx.user_id, message_id, ctx.org_id))
        audit.record(db, ctx, "shortage_book.convert", "shortage_book", message_id,
                     after={"item": item_id, "note": bool(note), "qty": (saved or {}).get("qty"),
                            "warnings": warnings})
    return {"message": _decorate(db, ctx.org_id, [_one(db, ctx.org_id, message_id)])[0],
            "item_id": item_id, "note": saved, "warnings": warnings}


# ------------------------------------------------------------------ the conversation screen
# كل ما تحت هذا السطر يخصّ الشكل الجديد، وكل دالة فيه تبدأ بـ _require_chat: المفتاح يُفحص على السيرفر،
# ولا يكفي أن تخفيه الشاشة. الشاشة القديمة لا تستدعي شيئًا من هنا.
def _mark_label(status: str | None) -> str:
    """اسم العلامة كما تقرأه الشاشة، من القاموس، حتى يُترجم داخل نص الرفض في الوضع الإنجليزي."""
    if status == "requested":
        return msg("shortage_chat.mark_requested")
    if status == "arrived":
        return msg("shortage_chat.mark_arrived")
    return msg("shortage_chat.mark_none")


def states(db: Database, ctx: Context, message_ids) -> list[dict]:
    """حالة الرسائل التي على الشاشة الآن: للاستعلام الدوري، فلا تُعاد قراءة الكشكول كله."""
    _require_chat(db, ctx)
    ids = [str(i) for i in (message_ids or []) if i][:100]
    if not ids:
        return []
    slots = ",".join("?" * len(ids))
    rows = [dict(r) for r in db.all(_COLUMNS + f" WHERE m.org_id=? AND m.id IN ({slots})", (ctx.org_id, *ids))]
    imgs = _images(db, ctx.org_id, ids)
    for d in rows:
        d["images"] = imgs.get(d["id"], [])
    return _decorate(db, ctx.org_id, rows)


def mark(db: Database, ctx: Context, message_id: str, conversion_id: str, status) -> dict:
    """علامة الطلب على صنف محوَّل: «مطلوب» ثم «وصل»، وخطوة واحدة في كل اتجاه. قرار شراء، فبصلاحية التحويل
    نفسها، ومكتوب في سجل العمليات. فاتورة الشراء لا تعلّم شيئًا من هنا."""
    _require_chat(db, ctx)
    ctx.require("shortages.convert")
    if status in ("", "none"):
        status = None
    if status is not None and status not in LIFECYCLE:
        raise ValidationFailed(msg("shortage_chat.mark_invalid"))
    if status in LIFECYCLE and status not in MARKS:
        raise ValidationFailed(msg("shortage_chat.mark_later"))
    with db.transaction():
        c = db.one("SELECT id, status FROM shortage_book_conversions WHERE id=? AND message_id=? AND org_id=?",
                   (conversion_id, message_id, ctx.org_id))
        if c is None:
            raise NotFound(msg("shortage_chat.conversion_missing"))
        current = c["status"]
        if status != current:
            if (current, status) not in MARK_STEPS:
                raise Conflict(msg("shortage_chat.mark_step", current=_mark_label(current),
                                   next=_mark_label(status)), code="mark_step")
            db.execute("UPDATE shortage_book_conversions SET status=?, status_by=?, status_at=?"
                       " WHERE id=? AND org_id=?", (status, ctx.user_id if status else None,
                                                    _now() if status else None, conversion_id, ctx.org_id))
            audit.record(db, ctx, "shortage_book.mark", "shortage_book", message_id,
                         before={"conversion": conversion_id, "status": current},
                         after={"conversion": conversion_id, "status": status})
    return {"message": _decorate(db, ctx.org_id, [_one(db, ctx.org_id, message_id)])[0], "status": status}


def seen(db: Database, ctx: Context, message_id: str) -> dict:
    """آخر رسالة رآها هذا الشخص: بها يُحسب عدّاد ما لم يُقرأ، ولكل شخص عدّاده."""
    _require_chat(db, ctx)
    m = db.one("SELECT rowid, created_at FROM shortage_book_messages WHERE id=? AND org_id=?",
               (message_id, ctx.org_id))
    if m is None:
        raise NotFound(msg("shortage_chat.message_missing"))
    with db.transaction():
        had = db.one("SELECT last_seen_at, last_seen_id FROM shortage_book_reads WHERE org_id=? AND user_id=?",
                     (ctx.org_id, ctx.user_id))
        # المقارنة بـrowid (ترتيب الإدخال) لا بالوقت والمعرّف: رسالتان في نفس المللي ثانية ترتيب معرّفهما
        # عشوائي، فكان فتح رسالة قديمة يرجّع العدّاد لوراء
        anchor = None if had is None or not had["last_seen_id"] else db.one(
            "SELECT rowid FROM shortage_book_messages WHERE id=? AND org_id=?",
            (had["last_seen_id"], ctx.org_id))
        newer = had is None or not had["last_seen_at"] or anchor is None or m["rowid"] > anchor["rowid"]
        if newer:                          # العدّاد لا يرجع لوراء لو فتح شخص رسالة قديمة
            db.execute("INSERT INTO shortage_book_reads (org_id, user_id, last_seen_id, last_seen_at, updated_at)"
                       " VALUES (?,?,?,?,?) ON CONFLICT(org_id, user_id) DO UPDATE SET"
                       " last_seen_id=excluded.last_seen_id, last_seen_at=excluded.last_seen_at,"
                       " updated_at=excluded.updated_at",
                       (ctx.org_id, ctx.user_id, message_id, m["created_at"], _now()))
    return {"unread": unread(db, ctx)}


def unread(db: Database, ctx: Context) -> int:
    """ما لم يقرأه هذا الشخص: رسائل غيره الأحدث من آخر رسالة رآها."""
    ctx.require("shortages.book")
    if not chat_enabled(db, ctx.org_id):
        return 0
    had = db.one("SELECT last_seen_at, last_seen_id FROM shortage_book_reads WHERE org_id=? AND user_id=?",
                 (ctx.org_id, ctx.user_id))
    base = "SELECT count(*) c FROM shortage_book_messages WHERE org_id=? AND coalesce(user_id,'')<>?"
    if had is None or not had["last_seen_at"]:
        return int(db.one(base, (ctx.org_id, ctx.user_id))["c"])
    # المقارنة بـrowid (ترتيب الإدخال): رسالتان في نفس المللي ثانية ترتيب معرّفهما عشوائي، فكان العدّاد
    # يقرأ الجديدة كأنها قديمة ويسقط رسالة لم تُقرأ
    anchor = db.one("SELECT rowid FROM shortage_book_messages WHERE id=? AND org_id=?",
                    (had["last_seen_id"] or "", ctx.org_id))
    if anchor is None:
        return int(db.one(base, (ctx.org_id, ctx.user_id))["c"])
    return int(db.one(base + " AND rowid>?", (ctx.org_id, ctx.user_id, anchor["rowid"]))["c"])


def suggestion_decide(db: Database, ctx: Context, message_id: str, suggestion_id: str, decision) -> dict:
    """مفصولة بقرار 22/12/2026: لا مسار يصل إليها، ومحفوظة حتى يعود المساعد."""
    """قبول الاقتراح = التحويل نفسه بيد صاحب الصلاحية (convert)، ورفضه سطر فقط. المساعد لا يكتب."""
    _require_chat(db, ctx)
    if decision not in ("accepted", "rejected"):
        raise ValidationFailed(msg("shortage_chat.decision_invalid"))
    ctx.require("shortages.convert" if decision == "accepted" else "shortages.book")
    with db.transaction():
        s = db.one("SELECT id, item_id, qty FROM shortage_assist_suggestions WHERE id=? AND message_id=?"
                   " AND org_id=? AND outcome='pending'", (suggestion_id, message_id, ctx.org_id))
        if s is None:
            raise NotFound(msg("shortage_chat.suggestion_missing"))
        if decision == "accepted":
            convert(db, ctx, message_id, s["item_id"], s["qty"])      # نفس المسار المحاسَب، لا كتابة جديدة
        db.execute("UPDATE shortage_assist_suggestions SET outcome=?, decided_by=?, decided_at=? WHERE id=?",
                   (decision, ctx.user_id, _now(), suggestion_id))
        audit.record(db, ctx, "shortage_book.suggestion", "shortage_book", message_id,
                     after={"suggestion": suggestion_id, "decision": decision,
                            "item": s["item_id"], "qty": s["qty"]})
    return {"message": _decorate(db, ctx.org_id, [_one(db, ctx.org_id, message_id)])[0], "outcome": decision}


def chat_state(db: Database, ctx: Context) -> dict:
    """ما تحتاجه الشاشة قبل أن ترسم: هل المفتاح مفتوح، وهل هذا الشخص يفتحه، وكم رسالة لم يقرأها."""
    ctx.require("shortages.book")
    on = chat_enabled(db, ctx.org_id)
    return {"enabled": on, "owner": ctx.is_owner, "can_convert": ctx.can("shortages.convert"),
            "unread": unread(db, ctx) if on else 0}
