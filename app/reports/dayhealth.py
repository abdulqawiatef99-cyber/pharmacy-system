"""Day health at shift close (part 3 item 4, idea 28) and the PC health check (idea 30). Read only.

One list of plain checks, each {key, status ok|warn|bad, title, text}, worst first, so the person closing the
shift sees in one look whether the day is clean: today's backup, the stock check, drafts left open, transfers
without a proof, expenses waiting, returns and voids of the day, errors the program raised today. Money figures
appear only for someone who may see them (`sales.totals`); counts are enough for everyone else.

The PC check: free disk where the data lives, the database file and its write-ahead log, a quick SQLite check,
the clock (never behind the newest record), and Windows 10 64-bit or newer (the embedded Python's minimum).
Nothing here writes, so it can run at any time and from any screen.
"""
from __future__ import annotations

import platform
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from ..core import dbhealth
from ..core.messages import moment_read
from ..core.permissions import Context
from ..db import Database
from ..sales.estock_returns import day_returns

GB = 1024 ** 3
DISK_WARN, DISK_BAD = 5 * GB, 1 * GB
ORDER = {"bad": 0, "warn": 1, "ok": 2}


def _c(key: str, status: str, title: str, text: str, **extra) -> dict:
    return {"key": key, "status": status, "title": title, "text": text, **extra}


def _egp(p: int) -> str:
    """Whole piasters as EGP text, integers only (no float on the way, Codex P1 on #395)."""
    sign, p = ("-", -p) if p < 0 else ("", p)
    return f"{sign}{p // 100:,}.{p % 100:02d}"


def _bounds(day: date) -> tuple[str, str]:
    from ..sales.service import local_day_bounds
    return local_day_bounds(day)


def day_checks(db: Database, ctx: Context, *, backup: dict | None = None, day: date | None = None) -> list[dict]:
    """The checks of one day (default today). backup: the server's backup health (None when not known)."""
    ctx.require("cash.close")
    from ..sales.service import local_today
    day = day or local_today()
    lo, hi = _bounds(day)
    org = ctx.org_id
    money_ok = ctx.can("sales.totals")
    out: list[dict] = []
    if backup is not None:
        if backup.get("failed"):
            out.append(_c("backup", "bad", "النسخة الاحتياطية", "آخر نسخة احتياطية فشلت — بلّغ المالك قبل ما تقفل الجهاز"))
        elif backup.get("late") or not backup.get("last_good_at"):
            out.append(_c("backup", "warn", "النسخة الاحتياطية", "مفيش نسخة احتياطية جديدة من بدري — خليه يعمل نسخة من «البرنامج والنسخ الاحتياطي»"))
        else:
            out.append(_c("backup", "ok", "النسخة الاحتياطية", f"آخر نسخة سليمة {moment_read(backup['last_good_at'])}"))
    from ..inventory import integrity
    st = integrity.last_state(db, org)
    if st and st.get("alert"):
        out.append(_c("stock", "bad", "مطابقة المخزون", "فيه فرق في أرصدة المخزون — افتح «صحة المخزون» وبلّغ المالك"))
    else:
        out.append(_c("stock", "ok", "مطابقة المخزون", "أرصدة المخزون مطابقة" if st else "لسه ما اتعملش فحص للمخزون النهارده"))
    drafts = db.one("SELECT count(*) n FROM sales s WHERE s.org_id=? AND s.status='draft'"
                    " AND EXISTS (SELECT 1 FROM sale_lines l WHERE l.sale_id=s.id)", (org,))["n"]
    out.append(_c("drafts", "warn" if drafts else "ok", "فواتير مفتوحة",
                  f"{drafts} فاتورة فيها أصناف ولسه ما اتقفلتش — اتممها أو احذفها" if drafts else "مفيش فواتير مفتوحة"))
    # #243: cash still with a delivery courier (out / delivered, not yet settled) of this branch. Warn, never block:
    # a courier can legitimately still be out at shift change. Blind-count cashiers see it too (count; the amount
    # only for who may see totals).
    cour = db.one("SELECT count(*) n, coalesce(sum(d.cash_due),0) t FROM sale_deliveries d JOIN sales s ON s.id=d.sale_id"
                  " AND s.org_id=d.org_id WHERE d.org_id=? AND s.branch_id=? AND d.status IN ('out','delivered')"
                  " AND d.cash_due>0", (org, ctx.branch_id))
    out.append(_c("couriers", "warn" if cour["n"] else "ok", "كاش مع المندوب",
                  (f"{cour['n']} فاتورة توصيل كاشها لسه مع المندوب" + (f" ({_egp(cour['t'])} ج)" if money_ok else "")
                   + " — استلمه منه قبل ما تقفل الشيفت")
                  if cour["n"] else "مفيش كاش مع مندوب توصيل"))
    nproof = db.one("SELECT count(*) n FROM sales s WHERE s.org_id=? AND s.status='completed' AND s.paid_transfer>0"
                    " AND s.completed_at>=? AND s.completed_at<? AND NOT EXISTS (SELECT 1 FROM sale_attachments a"
                    " WHERE a.sale_id=s.id)", (org, lo, hi))["n"]
    out.append(_c("transfers", "warn" if nproof else "ok", "صور التحويلات",
                  f"{nproof} فاتورة تحويل النهارده من غير صورة التحويل" if nproof else "كل تحويلات النهارده ليها صورة"))
    exp = db.one("SELECT count(*) n, coalesce(sum(amount),0) t FROM expenses WHERE org_id=? AND status='pending'", (org,))
    out.append(_c("expenses", "warn" if exp["n"] else "ok", "مصروفات مستنية الموافقة",
                  (f"{exp['n']} مصروف مستني موافقة المالك أو المدير" + (f" ({_egp(exp['t'])} ج)" if money_ok else ""))
                  if exp["n"] else "مفيش مصروفات مستنية"))
    ret = dict(db.one("SELECT count(DISTINCT coalesce(part_of,id)) n, coalesce(sum(total),0) t FROM sale_returns WHERE org_id=? AND created_at>=?"
                      " AND created_at<?", (org, lo, hi)))
    old = day_returns(db, org, ctx.branch_id, lo, hi)      # of the old program's invoices
    ret = {"n": ret["n"] + len(old), "t": ret["t"] + sum(x["refund"] for x in old)}
    voids = db.one("SELECT count(*) n FROM audit_log WHERE org_id=? AND action='sale.void' AND at>=? AND at<?",
                   (org, lo, hi))["n"]
    text = f"{ret['n']} مرتجع" + (f" بـ {_egp(ret['t'])} ج" if money_ok and ret["n"] else "") + f" و{voids} فاتورة ملغاة النهارده"
    out.append(_c("returns", "warn" if voids else "ok", "المرتجع والإلغاء", text))
    errs = db.one("SELECT count(*) n FROM notifications WHERE org_id=? AND severity='error' AND created_at>=?"
                  " AND created_at<?", (org, lo, hi))["n"]
    out.append(_c("alerts", "warn" if errs else "ok", "تنبيهات مهمة",
                  f"{errs} تنبيه مهم النهارده — شوفهم في «الإشعارات»" if errs else "مفيش تنبيهات مهمة النهارده"))
    return sorted(out, key=lambda c: ORDER[c["status"]])


def _windows_ok(system: str, release: str, machine: str, bits64: bool) -> tuple[bool, str]:
    if system != "Windows":
        return True, f"{system} {release}"
    try:
        major = int(release.split(".")[0])
    except ValueError:
        major = 0
    ok = major >= 10 and bits64
    return ok, f"Windows {release} {'64-bit' if bits64 else '32-bit'}"


def _backup_disk(db: Database, backup_dir: Path, disk) -> list[dict]:
    from ..core import backup_location
    out = []
    probe = backup_location._existing(backup_dir)
    try:
        free = disk(str(probe)).free
        st = "bad" if free < DISK_BAD else "warn" if free < DISK_WARN else "ok"
        out.append(_c("backup_disk", st, "مساحة قرص النسخ", f"فاضي {free / GB:.1f} جيجا مكان النسخ الاحتياطي"
                      + (" — قليل، فضّي مساحة أو غيّر مكان النسخ" if st != "ok" else ""), free_bytes=free))
    except OSError:
        out.append(_c("backup_disk", "warn", "مساحة قرص النسخ", "مش قادر أعرف المساحة الفاضية مكان النسخ"))
    same = backup_location.same_disk(backup_dir, Path(db.path).parent) if str(db.path) != ":memory:" else None
    if same:
        out.append(_c("backup_place", "warn", "مكان النسخ الاحتياطي",
                      "النسخ على نفس قرص البيانات — لو القرص اتفرمط أو باظ تضيع الاتنين. غيّر مكان النسخ من شاشة"
                      " النسخ الاحتياطي لقرص تاني زي D:"))
    elif same is False:
        out.append(_c("backup_place", "ok", "مكان النسخ الاحتياطي", "النسخ على قرص غير قرص البيانات"))
    return out


def pc_checks(db: Database, data_dir: Path, *, org_id: str, now: datetime | None = None, disk=shutil.disk_usage,
              system: tuple[str, str, str] | None = None, backup_dir: Path | None = None) -> list[dict]:
    """The PC the program runs on. disk / system are injectable for tests. The clock is compared with this
    pharmacy's own newest record only (Codex P1 on #395). With `backup_dir`: the free space where the backups are
    written, and a warning when they sit on the database's own disk (owner 15/12/2026: the backups on D, not C)."""
    out: list[dict] = []
    try:
        free = disk(str(data_dir)).free
        st = "bad" if free < DISK_BAD else "warn" if free < DISK_WARN else "ok"
        out.append(_c("disk", st, "مساحة الهارد", f"فاضي {free / GB:.1f} جيجا مكان البيانات"
                      + (" — قليل، فضّي مساحة" if st != "ok" else ""), free_bytes=free))
    except OSError:
        out.append(_c("disk", "warn", "مساحة الهارد", "مش قادر أعرف المساحة الفاضية"))
    if backup_dir is not None:
        out.extend(_backup_disk(db, Path(backup_dir), disk))
    rep = dbhealth.report(db)
    wal_big = rep["wal_bytes"] > dbhealth.WAL_LIMIT_BYTES
    out.append(_c("db", "warn" if wal_big else "ok", "ملف البيانات",
                  f"حجمه {rep['db_bytes'] / 1024 ** 2:.1f} ميجا" + (" — ملف السجل كبر، البرنامج بيصغره لوحده بالليل" if wal_big else ""),
                  db_bytes=rep["db_bytes"], wal_bytes=rep["wal_bytes"]))
    # No full-file scan here (M-014): PRAGMA quick_check read the whole database on every open of this screen.
    # The full integrity_check already runs on every backup snapshot (core/backup.py); this is a cheap read test.
    try:
        qc = "ok" if db.conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] >= 0 else "bad"
    except Exception:
        qc = "bad"
    out.append(_c("sqlite", "ok" if qc == "ok" else "bad", "سلامة قاعدة البيانات",
                  "بتتقرا سليم (الفحص الكامل بيتعمل مع كل نسخة احتياطية)" if qc == "ok"
                  else "فيها مشكلة — متقفلش البرنامج وبلّغ المالك فورًا"))
    now = now or datetime.now(timezone.utc)
    # same answer as max(at): the newest row of this pharmacy, found from the end of the time index (M-053)
    row = db.one("SELECT at a FROM audit_log INDEXED BY ix_audit_at WHERE org_id=? ORDER BY at DESC LIMIT 1", (org_id,))
    last = row["a"] if row else None
    behind = False
    if last:
        try:
            behind = datetime.fromisoformat(last.replace("Z", "+00:00")) > now
        except ValueError:
            behind = False
    out.append(_c("clock", "bad" if behind else "ok", "ساعة الجهاز",
                  "ساعة الجهاز متأخرة عن آخر عملية متسجلة — ظبط التاريخ والساعة" if behind else "مظبوطة"))
    sysname, release, machine = system or (platform.system(), platform.release(), platform.machine())
    ok, label = _windows_ok(sysname, release, machine, sys.maxsize > 2 ** 32 if system is None else machine.endswith("64"))
    out.append(_c("windows", "ok" if ok else "bad", "نسخة الويندوز",
                  label + ("" if ok else " — البرنامج محتاج Windows 10 64-bit أو أحدث")))
    return sorted(out, key=lambda c: ORDER[c["status"]])
