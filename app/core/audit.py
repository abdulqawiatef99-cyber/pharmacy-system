from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from ..db import Database, new_id
from .permissions import Context

# Keys never written to the audit trail, at any depth.
SECRET_KEYS = {"password", "password_hash", "token", "token_hash", "api_key", "secret",
               "anthropic_api_key", "authorization"}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if str(k).lower() in SECRET_KEYS else _scrub(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(_scrub(value), ensure_ascii=False, default=str, sort_keys=True)


def _now() -> str:
    from .accounts import iso, utcnow
    return iso(utcnow())


def _row_hash(prev: str, fields: tuple) -> str:
    payload = json.dumps([prev, *fields], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record(db: Database, ctx: Context | None, action: str, entity_type: str | None = None,
           entity_id: str | None = None, before: Any = None, after: Any = None,
           *, org_id: str | None = None, user_id: str | None = None) -> None:
    """Append an audit entry. Must be called inside the same transaction as the
    change it describes, so a change can never exist without its audit row.
    Each row is chained to the previous one (sha256) for tamper evidence."""
    approver = getattr(ctx, "approver_id", None) if ctx is not None else None
    if approver:
        after = ({"approved_by": approver} if after is None else
                 {**after, "approved_by": approver} if isinstance(after, dict) else
                 {"value": after, "approved_by": approver})
    last = db.one("SELECT seq, row_hash FROM audit_log WHERE seq IS NOT NULL ORDER BY seq DESC LIMIT 1")
    seq = (last["seq"] + 1) if last else 1
    prev = last["row_hash"] if last else "GENESIS"
    rid = new_id()
    fields = (rid, org_id or (ctx.org_id if ctx else None), user_id or (ctx.user_id if ctx else None),
              action, entity_type, entity_id, _dump(before), _dump(after),
              ctx.ip if ctx else None, _now(), seq)
    db.execute(
        "INSERT INTO audit_log (id, org_id, user_id, action, entity_type, entity_id,"
        " before_json, after_json, ip, at, seq, prev_hash, row_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (*fields, prev, _row_hash(prev, fields)))


def head(db: Database) -> dict | None:
    """The newest chained row (seq + row_hash), or None for an empty log. Every backup records it, so a later
    run can tell that rows the backup held are gone from the end of the chain (docs/SECURITY.md, #229):
    verify_chain() alone cannot see rows deleted from the end, because nothing after them remains to break."""
    row = db.one("SELECT seq, row_hash FROM audit_log WHERE seq IS NOT NULL ORDER BY seq DESC LIMIT 1")
    return {"seq": int(row["seq"]), "hash": row["row_hash"]} if row else None


CHAIN_BLOCK = 2000


def _blocks(cur):
    while True:
        rows = cur.fetchmany(CHAIN_BLOCK)
        if not rows:
            return
        yield from rows


def _fields(r) -> tuple:
    return (r["id"], r["org_id"], r["user_id"], r["action"], r["entity_type"], r["entity_id"],
            r["before_json"], r["after_json"], r["ip"], r["at"], r["seq"])


def verify_chain(db: Database, *, after: dict | None = None) -> list[dict]:
    """Returns problems found in the audit chain (empty list = intact). `after` ({"seq", "hash"}, a row already
    verified) checks only the rows that follow it, chained to that row's hash."""
    problems = []
    prev = after["hash"] if after else "GENESIS"
    expected_seq = after["seq"] + 1 if after else 1
    # read a block at a time: the whole log in memory was 100 MB of rows for one year of a medium pharmacy,
    # on every backup, and grows with every year kept (the log is never trimmed)
    # the full walk reads every chained row, whatever its number: a seq moved below 1 by a hand edit must still be
    # walked (and break the chain), never skipped by the lower bound the tail check needs (Codex P2 on #780)
    cur = db.conn.execute("SELECT * FROM audit_log WHERE seq IS NOT NULL AND seq>? ORDER BY seq", (after["seq"],)) \
        if after else db.conn.execute("SELECT * FROM audit_log WHERE seq IS NOT NULL ORDER BY seq")
    for r in _blocks(cur):
        if r["seq"] != expected_seq:
            problems.append({"seq": expected_seq, "problem": "missing_row"})
            expected_seq = r["seq"]
        if r["prev_hash"] != prev:
            problems.append({"seq": r["seq"], "problem": "broken_link"})
        if _row_hash(r["prev_hash"], _fields(r)) != r["row_hash"]:
            problems.append({"seq": r["seq"], "problem": "row_modified"})
        prev = r["row_hash"]
        expected_seq += 1
    return problems


# M-061: the hourly backup re-read the whole log (never trimmed: tens of millions of rows in ten years) on the disk
# the till sells from. A clean full walk leaves a checkpoint in this process's memory only (never in the database,
# where whoever edits a row could edit it too): the newest row it verified. Later checks walk only the rows after it,
# once that row is still there with the same hash, and a full walk runs again at least once a day, so an old row
# edited without rewriting the hashes after it is still found within a day. An edit that rewrites the hashes after
# it changes the checkpoint row's hash and sends the check back to a full walk at once.
FULL_WALK_EVERY = 24 * 3600
_checkpoint: dict = {}
_checkpoint_lock = threading.Lock()


def full_walk_due(*, clock=time.monotonic) -> bool:
    """True when the next verify_chain_recent() walks the whole chain: never walked clean yet, or a day since."""
    with _checkpoint_lock:
        full_at = _checkpoint.get("full_at")
        return full_at is None or clock() - full_at >= FULL_WALK_EVERY


def verify_chain_recent(db: Database, *, clock=time.monotonic) -> list[dict]:
    """verify_chain(), reading only the rows added since the last clean full walk of this process (see above)."""
    with _checkpoint_lock:
        cp, full_at = _checkpoint.get("row"), _checkpoint.get("full_at")
        if cp and full_at is not None and clock() - full_at < FULL_WALK_EVERY:
            r = db.one("SELECT * FROM audit_log WHERE seq=?", (cp["seq"],))
            if r and r["row_hash"] == cp["hash"] and _row_hash(r["prev_hash"], _fields(r)) == r["row_hash"]:
                problems = verify_chain(db, after=cp)
                if not problems:
                    _checkpoint["row"] = head(db) or cp
                return problems
        problems = verify_chain(db)
        newest = head(db)
        if problems or not newest:
            _checkpoint.clear()                  # a broken chain is walked in full every time until it is clean
        else:
            _checkpoint.update(row=newest, full_at=clock())
        return problems


ACTION_LABELS = {
    "attendance.fix": "تعديل حضور", "batch.price_change": "تعديل سعر تشغيلة/رصيد", "auth.login_failed": "دخول فشل", "auth.pin_failed": "رقم سري خاطئ",
    "auth.approval_closed": "توقف الموافقة بالرقم السري",
    "backup.settings": "إعدادات النسخ الاحتياطي", "backup.local_dir": "مكان النسخ الاحتياطي على الجهاز", "cash.drawer_auto": "فتح الدرج مع البيع", "cash.drawer_open": "فتح الدرج بدون بيع", "cash.shift_close": "إغلاق شيفت",
    "cash.shift_open": "فتح شيفت", "cash.change_count": "عدّ الفكة", "cash.change_count_days": "ميعاد عدّ الفكة", "category.save": "حفظ قسم", "count.approve": "اعتماد جرد", "count.cancel": "إلغاء جرد",
    "count.create": "بدء جرد", "customer.create": "عميل جديد", "customer.payment": "تحصيل من عميل",
    "customer.refill_remove": "إزالة من الطلب الشهري", "customer.refill_save": "طلب شهري", "customer.update": "تعديل عميل",
    "customer.whatsapp_reminder": "تذكير واتساب", "customer.contract": "ربط عميل بتعاقد",
    "contract.create": "تعاقد جديد", "contract.update": "تعديل تعاقد", "entitlement.set": "تفعيل خاصية", "expense.approve": "قرار مصروف",
    "expired.set_aside": "تسجيل منتهٍ معزول", "expired.undo": "إلغاء سطر من سجل المنتهي", "expired.request": "طلب مرتجع منتهٍ",
    "expired.request_cancel": "إلغاء طلب مرتجع منتهٍ", "expired.received": "استلام الشركة للمنتهي", "settings.expired_returns": "رجوع المنتهي للشركات",
    "expense.record": "تسجيل مصروف", "expense_schedule.create": "بند مصروف مجدول", "expense_schedule.skip": "تخطي مصروف مجدول",
    "expense_schedule.update": "تعديل مصروف مجدول", "import.analyze": "تحليل ملف استيراد", "import.apply": "تطبيق استيراد",
    "import.decide": "قرار في الاستيراد", "import.discard": "إلغاء استيراد", "item.alias_remap": "ربط اسم صنف",
    "item.merge": "دمج صنفين", "item.merge_undo": "رجوع في دمج صنفين", "settings.item_merge": "فتح/قفل دمج الأصناف",
    "item.names_spaced": "ضبط كتابة أسماء الأصناف", "item.check_left": "ملاحظة فحص اتسابت زي ما هي", "item.barcode_add": "إضافة باركود", "item.barcode_remove": "إزالة باركود", "item.category": "تغيير قسم صنف",
    "item.create": "صنف جديد", "shortage_book.post": "كتابة في كشكول النواقص", "staff_msg.post": "رسالة أو مهمة لموظف", "staff_msg.state": "تغيير حالة مهمة", "shortage_book.convert": "تحويل رسالة إلى صنف ناقص", "shortage_book.mark": "علامة مطلوب/وصل على صنف في الكشكول", "shortage_book.suggestion": "قرار في اقتراح مساعد الكشكول", "settings.shortage_chat": "فتح/إغلاق كشكول النواقص بالشكل الجديد", "item.stock_reprice": "إعادة تسعير الرصيد", "item.stock_reprice_revert": "رجوع عن إعادة تسعير الرصيد", "item.flags": "علامات أصناف", "item.shortage": "علامة ناقص", "item.update": "تعديل صنف", "org.create": "إنشاء الصيدلية",
    "payment_channel.save": "جهاز / محفظة", "payroll.advance": "سلفة", "payroll.approve": "اعتماد مرتب", "payroll.pay": "صرف مرتب",
    "payroll.set_pay": "إعداد مرتب", "print.labels": "طباعة ملصقات", "print.receipt": "طباعة إيصال", "print.test": "تجربة طابعة",
    "procurement.consumption_import": "رفع مبيعات للطلبية", "procurement.offer_eval": "تقييم عرض", "purchase.approve": "اعتماد فاتورة شراء",
    "purchase.cancel": "إلغاء فاتورة شراء", "purchase.header_edit": "تعديل رأس فاتورة شراء", "purchase.import": "رفع فاتورة شراء", "purchase.discount_reading": "تحديد قراءة الخصم في فاتورة شراء",
    "purchase.issue_ack": "قبول فرق في فاتورة شراء", "purchase.line_add": "إضافة سطر شراء", "purchase.line_delete": "حذف سطر شراء",
    "purchase.line_edit": "تعديل سطر شراء", "recall.decide": "قرار سحب", "recall.matched": "مطابقة سحب", "recall.notice_add": "منشور سحب",
    "role.discount_limit": "حد خصم نوع", "roles.sync": "تحديث الأدوار", "safety.ingredients_set": "مواد فعالة",
    "safety.ingredients_verify": "اعتماد مواد فعالة", "safety.rule_approve": "اعتماد قاعدة سلامة", "safety.rule_create": "قاعدة سلامة",
    "safety.rule_disable": "تعطيل قاعدة سلامة", "safety.source_add": "مصدر سلامة", "sale.attach": "صورة تحويل",
    "sale.complete": "بيع", "sale.line_price": "تغيير سعر داخل فاتورة بيع", "sale.lot_chosen": "اختيار صلاحية غير الأقرب في فاتورة بيع", "sale.return": "مرتجع", "sale.transfer_review": "مراجعة تحويل", "sale.void": "إلغاء فاتورة بيع",
    "settings.line_order": "ترتيب الفاتورة", "settings.receipt": "شكل الإيصال", "settings.return_window": "مدة المرتجع", "settings.ui": "تخصيص الواجهة",
    "therapeutic_group.create": "مجموعة بدائل جديدة", "therapeutic_group.update": "تعديل مجموعة بدائل",
    "therapeutic_group.delete": "حذف مجموعة بدائل",
    "supplier.create": "مورد جديد", "supplier.return": "مرتجع للمورد", "stock.adjust": "تسوية رصيد", "supplier.payment": "دفعة لمورد", "supplier.update": "تعديل مورد", "system.network": "الهاتف على الشبكة",
    "system.migrate_without_backup": "تحديث قاعدة البيانات من غير نسخة احتياطية",
    "system.update": "تحديث البرنامج", "user.active": "إيقاف/تشغيل مستخدم", "user.create": "مستخدم جديد",
    "user.discount_limit": "حد خصم شخص", "user.password_change": "تغيير كلمة المرور", "user.password_reset": "إعادة تعيين كلمة المرور",
    "user.permission": "صلاحية شخص", "user.pin_set": "رقم سري", "user.reset_permissions": "رجوع الصلاحيات للافتراضي", "user.role": "تغيير النوع",
}
GROUPS = {"sale": "البيع", "purchase": "الشراء", "cash": "الشيفت والخزينة", "user": "المستخدمون", "settings": "الإعدادات",
          "item": "الأصناف", "expense": "المصروفات", "supplier": "الموردون", "customer": "العملاء", "count": "الجرد",
          "payroll": "الرواتب", "auth": "الدخول", "stock": "تسويات المخزون",
          "batch": "الرصيد والتشغيلات", "shortage_book": "كشكول النواقص", "staff_msg": "الرسائل والمهام"}


def listing(db: Database, ctx: Context, date_from: str, date_to: str, user_id: str | None = None,
            group: str | None = None) -> dict:
    """Who did what, for the owner (audit.read). Read-only; the log itself can never change."""
    from datetime import date as _d

    from ..core.errors import ValidationFailed
    from ..sales.service import local_day_bounds
    ctx.require("audit.read")
    try:
        d1, d2 = _d.fromisoformat(date_from), _d.fromisoformat(date_to)
    except (TypeError, ValueError):
        raise ValidationFailed("اختر الفترة")
    q = ("SELECT a.at, a.action, a.entity_type, a.entity_id, a.before_json, a.after_json, a.ip,"
         " u.full_name user_name, u.username account"
         " FROM audit_log a LEFT JOIN users u ON u.id=a.user_id WHERE a.org_id=? AND a.at>=? AND a.at<?")
    p: list = [ctx.org_id, local_day_bounds(d1)[0], local_day_bounds(d2)[1]]
    if user_id:
        q += " AND a.user_id=?"
        p.append(user_id)
    if group:
        if group not in GROUPS:
            raise ValidationFailed("نوع غير معروف")
        q += " AND (a.action LIKE ? ESCAPE '\\' OR a.action LIKE ? ESCAPE '\\')"
        p += [group + ".%", group + "\\_%"]
    q += " ORDER BY a.at DESC LIMIT 5000"
    rows = []
    for r in db.all(q, tuple(p)):
        d = dict(r)
        d["label"] = ACTION_LABELS.get(d["action"], d["action"])
        rows.append(d)
    # truncated is counted on the RAW rows, before the per-minute grouping folds them: a run of 20 000 attempts
    # becomes a few hundred lines, and counting after the fold would tell the owner the list is complete when
    # the query itself stopped at 5000 (SD-04).
    raw_count = len(rows)
    rows = _one_line_per_minute(rows)
    rows = _with_real_counts(db, ctx, rows, d1, d2, user_id=user_id, group=group)
    return {"from": d1.isoformat(), "to": d2.isoformat(), "rows": rows, "groups": GROUPS,
            "truncated": raw_count >= 5000}


def _one_line_per_minute(rows: list[dict]) -> list[dict]:
    """A failed sign-in is one line per (account, address, minute) with how many tries it was, instead of a line
    per try: a guessing run used to fill the owner's screen with identical rows and hide everything else (SD-04).
    The stored rows are untouched - the chain is append-only - this is the reading the owner is shown."""
    out: list[dict] = []
    seen: dict[tuple, dict] = {}
    for d in rows:
        if d["action"] != "auth.login_failed":
            out.append(d)
            continue
        key = (d.get("entity_id"), d.get("ip"), (d.get("at") or "")[:16])
        if key in seen:
            seen[key]["attempts"] += 1
            continue
        d["attempts"] = 1
        d["attempts_from"] = "log"          # counted from the log's own rows, not from the counter
        seen[key] = d
        out.append(d)
    return out


COUNTER_ONLY_LIMIT = 200      # the most counter-only lines a screen adds: a guesser's minute holds one per account
COUNTER_CHUNK = 300           # keys per statement: 300 x 3 + 3 fixed values = 903 bound parameters, inside the
                              # 999 a SQLite older than 3.32 allows; the newer 32 766 is not certain elsewhere


def _with_real_counts(db: Database, ctx: Context, rows: list[dict], d1, d2, *,
                      user_id: str | None = None, group: str | None = None) -> list[dict]:
    """The number of tries comes from `login_attempts`, not from counting the log (SD-04b): an attempt the ceiling
    refuses writes no log row, so counting the log showed 10 tries where 12 were made. A minute that exists only
    in the counter - every attempt refused, none checked - gets a line of its own, or the owner sees nothing.
    Matching is by (address, account, minute) - the account being the username, not the display name - so two
    accounts tried from one address in the same minute keep their own counts. Only the caller's pharmacy is read:
    another pharmacy's attempts, and attempts on a name that belongs to no pharmacy, never reach this screen.

    A row added from the counter alone has to obey the filters the log query obeyed: it is a sign-in row, so a
    group filter other than the sign-in group hides it, and a user filter hides it too - the counter knows an
    account name, never a user id. Its `at` is written in the log's own shape (UTC, `...Z`) so the screen reads
    the same instant it reads for every other row, and `attempts_from` says whether the number came from the
    log's rows ("log") or from the counter ("counter").

    The counter is read twice, and both reads are bounded by what the screen asked for instead of by the whole
    day (v6): the keys the screen's own rows carry, read by (address, account, minute) - the log query already
    stopped at 5000 rows, so this is at most that many keys - and the minutes whose attempts were all refused,
    which exist nowhere else. That second read is capped at COUNTER_ONLY_LIMIT *added* lines, newest minutes
    first: a guesser's minute holds one line per account, and adding all of them would fill the screen the log
    query was cut down to protect (SD-04). The cap counts only the lines it adds - a minute already on the screen
    keeps its own line and does not use up the room, or a screen full of matched lines would push every older
    refusal-only minute out of it. Minutes past the cap are not added as lines; the log's own rows still show, and
    their number says it came from the log. Nothing a line shows is cut: a line's counts are the counter's own.
    """
    from ..sales.service import local_day_bounds
    if not ctx.org_id:
        return rows
    start, end = local_day_bounds(d1)[0][:16], local_day_bounds(d2)[1][:16]
    keys: list[tuple[str, str, str]] = []
    pairs: list[tuple[str, str]] = []
    for d in rows:
        if d["action"] != "auth.login_failed":
            continue
        ip = d.get("ip") or ""
        minute = (d.get("at") or "")[:16]
        account = (d.get("account") or "").lower()
        keys.append((ip, account, minute))
        if not account:
            pairs.append((ip, minute))
    counts: dict[tuple[str, str, str], dict] = {}
    for i in range(0, len(keys), COUNTER_CHUNK):
        chunk = keys[i:i + COUNTER_CHUNK]
        for r in db.all(
                "SELECT ip, account, minute, failed, refused FROM login_attempts"
                " WHERE org_id = ? AND minute >= ? AND minute < ?"
                " AND (ip, account, minute) IN (VALUES " + ",".join(["(?,?,?)"] * len(chunk)) + ")",
                (ctx.org_id, start, end, *[v for k in chunk for v in k])):
            counts[(r["ip"], r["account"], r["minute"])] = {"failed": r["failed"] or 0, "refused": r["refused"] or 0}
    # a row with no account can only be matched through the address, and only when the counter holds exactly one
    # account for that address and minute - two accounts would be guessed, and guessing is what the owner's rule
    # forbids - so those pairs are read for every account they hold
    for i in range(0, len(pairs), COUNTER_CHUNK):
        chunk = pairs[i:i + COUNTER_CHUNK]
        for r in db.all(
                "SELECT ip, account, minute, failed, refused FROM login_attempts"
                " WHERE org_id = ? AND minute >= ? AND minute < ?"
                " AND (ip, minute) IN (VALUES " + ",".join(["(?,?)"] * len(chunk)) + ")",
                (ctx.org_id, start, end, *[v for k in chunk for v in k])):
            counts[(r["ip"], r["account"], r["minute"])] = {"failed": r["failed"] or 0, "refused": r["refused"] or 0}
    by_address: dict[tuple, list] = {}
    for (ip, account, minute), c in counts.items():
        by_address.setdefault((ip, minute), []).append((account, c))
    out: list[dict] = []
    seen: set[tuple] = set()
    for d in rows:
        if d["action"] == "auth.login_failed":
            ip, minute = d.get("ip") or "", (d.get("at") or "")[:16]
            account = (d.get("account") or "").lower()
            key = (ip, account, minute)
            c = counts.get(key)
            if c is None and not account:
                only = by_address.get((ip, minute)) or []
                if len(only) == 1:
                    account, c = only[0]
                    key = (ip, account, minute)
                    d["account"] = account
            if c:
                d["attempts"], d["refused"] = c["failed"], c["refused"]
                d["attempts_from"] = "counter"
                seen.add(key)
        out.append(d)
    if not user_id and not (group and group != "auth"):
        # one probe first: a day with nothing refused - the usual day - must not pay for the sort below, and a day
        # that has a refusal answers this probe on its first row
        if db.one("SELECT 1 FROM login_attempts WHERE org_id = ? AND minute >= ? AND minute < ? AND refused > 0"
                  " LIMIT 1", (ctx.org_id, start, end)) is not None:
            # the cap counts the lines this read adds, not the rows it walks: a minute already on the screen (its
            # number came from the counter on the line above) must not use up the room and push an older
            # refusal-only minute out of the screen. At most len(seen) of the newest rows can be on the screen, so
            # reading COUNTER_ONLY_LIMIT + len(seen) of them is always enough for a full cap of new lines.
            room = COUNTER_ONLY_LIMIT
            for r in db.all(
                    "SELECT ip, account, minute, failed, refused FROM login_attempts"
                    " WHERE org_id = ? AND minute >= ? AND minute < ? AND refused > 0"
                    " ORDER BY minute DESC LIMIT ?",
                    (ctx.org_id, start, end, COUNTER_ONLY_LIMIT + len(seen))):
                if (r["ip"], r["account"], r["minute"]) in seen:
                    continue
                out.append({"at": r["minute"] + ":00.000Z", "account": r["account"], "org_id": ctx.org_id,
                            "action": "auth.login_failed", "attempts_from": "counter",
                            "label": ACTION_LABELS.get("auth.login_failed", "auth.login_failed"),
                            "entity_type": "user", "entity_id": None, "before_json": None, "after_json": None,
                            "ip": r["ip"], "user_name": None,
                            "attempts": r["failed"] or 0, "refused": r["refused"] or 0})
                room -= 1
                if not room:
                    break
    out.sort(key=lambda d: (d.get("at") or ""), reverse=True)
    return out
