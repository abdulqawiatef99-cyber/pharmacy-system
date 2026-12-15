"""كشكول النواقص: the notebook the staff write in instead of a WhatsApp group.

The owner asked for it on 14/12/2026: «هنضيف عليه شيء زي مجموعة الواتساب، اسمه كشكول النواقص».
Any person with an account writes a message from his own login and adds up to four pictures; every
message carries its author's name and its time. One button turns a message into an item on the shortage
list that already exists (the «أضف إلى النواقص» flag and note): the item is marked short and the message
becomes its note, with the quantity asked for if the person typed one.

Nothing leaves the device: the text sits in `shortage_book_messages`, and each picture is a file under the
program's own upload folder, linked from `shortage_book_images`. No WhatsApp, no outside service, nothing paid.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..core import audit
from ..core.clock import local_today
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.permissions import Context
from ..db import Database, new_id
from . import suppliers

MAX_TEXT = 500                       # one message, long enough for a list of items and short enough to read
MAX_IMAGES = 4                       # a picture of the empty shelf and one of the box is usually enough
MAX_IMAGE_BYTES = 8 * 1024 * 1024    # the same ceiling the transfer screenshots use
KINDS = {b"\x89PNG": ("image/png", ".png"), b"\xff\xd8\xff": ("image/jpeg", ".jpg")}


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


def _one(db: Database, org_id: str, message_id: str) -> dict | None:
    r = db.one("SELECT m.id, m.body, m.created_at, m.converted_item_id, m.converted_at,"
               " m.converted_by, u.full_name by_name, cu.full_name converted_by_name,"
               " i.name_ar item_name_ar, i.name_en item_name_en"
               " FROM shortage_book_messages m LEFT JOIN users u ON u.id=m.user_id"
               " LEFT JOIN users cu ON cu.id=m.converted_by"
               " LEFT JOIN items i ON i.id=m.converted_item_id AND i.org_id=m.org_id"
               " WHERE m.id=? AND m.org_id=?", (message_id, org_id))
    if r is None:
        return None
    d = dict(r)
    d["images"] = _images(db, org_id, [message_id]).get(message_id, [])
    return d


def post(db: Database, upload_dir: Path, ctx: Context, text, images=()) -> dict:
    """One message: what the person wrote and the pictures he sent with it. Either of them is enough."""
    ctx.require("shortages.book")
    if text is not None and not isinstance(text, str):
        raise ValidationFailed("الرسالة يجب أن تكون نصًا")
    body = (text or "").strip()
    if len(body) > MAX_TEXT:
        raise ValidationFailed(f"الرسالة أطول من {MAX_TEXT} حرف")
    prepared = _prepared(images)
    if not body and not prepared:
        raise ValidationFailed("اكتب الرسالة أو أضف صورة")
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
        db.execute("INSERT INTO shortage_book_messages (id, org_id, user_id, body) VALUES (?,?,?,?)",
                   (mid, ctx.org_id, ctx.user_id, body))
        for pos, (sha, filename, mime, size, path) in enumerate(files):
            fid = new_id()
            db.execute("INSERT INTO source_files (id, org_id, sha256, filename, mime_type, size_bytes,"
                       " storage_path, uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
                       (fid, ctx.org_id, sha, filename, mime, size, str(path), ctx.user_id))
            db.execute("INSERT INTO shortage_book_images (id, org_id, message_id, file_id, position)"
                       " VALUES (?,?,?,?,?)", (new_id(), ctx.org_id, mid, fid, pos))
        audit.record(db, ctx, "shortage_book.post", "shortage_book", mid,
                     after={"chars": len(body), "images": len(files)})
    return _one(db, ctx.org_id, mid)


def listing(db: Database, ctx: Context, limit: int = 200) -> list[dict]:
    """The newest messages, oldest first (a chat reads downwards). Each one with its author, its time and its
    pictures; a message that became an item says which item, so the button is not offered twice."""
    ctx.require("shortages.book")
    rows = list(db.all("SELECT m.id, m.body, m.created_at, m.converted_item_id, m.converted_at,"
                       " m.converted_by, u.full_name by_name, cu.full_name converted_by_name,"
                       " i.name_ar item_name_ar, i.name_en item_name_en"
                       " FROM shortage_book_messages m LEFT JOIN users u ON u.id=m.user_id"
                       " LEFT JOIN users cu ON cu.id=m.converted_by"
                       " LEFT JOIN items i ON i.id=m.converted_item_id AND i.org_id=m.org_id"
                       " WHERE m.org_id=? ORDER BY m.created_at DESC, m.id DESC LIMIT ?",
                       (ctx.org_id, max(1, int(limit)))))
    rows.reverse()
    imgs = _images(db, ctx.org_id, [r["id"] for r in rows])
    out = []
    for r in rows:
        d = dict(r)
        d["images"] = imgs.get(d["id"], [])
        out.append(d)
    return out


def image(db: Database, upload_dir: Path, ctx: Context, image_id: str) -> tuple[bytes, str]:
    """One picture, for the screen. Only from this pharmacy's own shortage-book folder, by the file's name."""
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


def convert(db: Database, ctx: Context, message_id: str, item_id: str, qty=None) -> dict:
    """Turn one message into an item on the shortage list: the item is marked short, and what the person wrote
    becomes the note written next to it, with the quantity asked for. One message becomes one item once."""
    ctx.require("shortages.convert")
    # the read, the checks and every write are one transaction: two taps on the same message at the same moment
    # (a double click, two cashiers) can never mark two items short, and the second one is refused, not merged
    with db.transaction():
        m = db.one("SELECT * FROM shortage_book_messages WHERE id=? AND org_id=?", (message_id, ctx.org_id))
        if m is None:
            raise NotFound("الرسالة غير موجودة")
        if m["converted_item_id"]:
            raise Conflict("هذه الرسالة حُوِّلت إلى صنف بالفعل")
        # the same rows the shortage list and the order plan read (suppliers.shortages, purchase_plan): an archived
        # item or a service would take the flag and the note and never show on any screen
        it = db.one("SELECT id, name_ar, name_en, hidden FROM items WHERE id=? AND org_id=?"
                    " AND status='active' AND coalesce(is_service,0)=0", (item_id, ctx.org_id))
        if not it or (it["hidden"] and not ctx.can("items.hidden")):  # as the shortage list: a hidden item is not seen
            raise NotFound("الصنف غير موجود")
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
        taken = db.execute("UPDATE shortage_book_messages SET converted_item_id=?, converted_at=?, converted_by=?"
                           " WHERE id=? AND org_id=? AND converted_item_id IS NULL",
                           (item_id, local_today().isoformat(), ctx.user_id, message_id, ctx.org_id)).rowcount
        if not taken:               # someone else claimed it between the read and the write: the whole change rolls back
            raise Conflict("هذه الرسالة حُوِّلت إلى صنف بالفعل")
        audit.record(db, ctx, "shortage_book.convert", "shortage_book", message_id,
                     after={"item": item_id, "note": bool(note), "qty": (saved or {}).get("qty")})
    return {"message": _one(db, ctx.org_id, message_id), "item_id": item_id, "note": saved}
