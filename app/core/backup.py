"""Backup and restore of a pharmacy node.

A backup is ONE zip file containing:
  pharmacy.db.xz consistent snapshot made with SQLite's online backup API, xz-compressed
                (format 2; format 1 backups stored pharmacy.db and are still readable)
                (safe while the program runs — never copy the .db file by hand:
                recent changes may still sit in the -wal file)
  uploads/...   the original invoice files (needed for audits)
  estock-archive.sqlite.xz  the read-only E-Stock history next to the database, when there is one (F91)
  manifest.json counts + sha256 of the snapshot, for verification

Restore refuses a backup that fails verification, always keeps the current
database first (a pre-restore backup, or a raw copy of the file when the current
database is itself damaged), and verifies the result afterwards.
The server must be stopped during restore.
"""
from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..db import Database


def integrity_problems(db: Database) -> list[str]:
    return file_problems(db) + logical_problems(db)


def blocking(info: dict) -> list[str]:
    """The problems of verify_archive() that make a written backup unusable as a backup (all but warnings)."""
    warned = set(info.get("warnings") or [])
    return [p for p in info["problems"] if p not in warned]


def warnings_of(info: dict) -> list[str]:
    """The problems of verify_archive() that are only warnings (a stock balance difference, a broken audit
    chain): the file is intact and the data is readable, but a figure does not match its own ledger."""
    warned = set(info.get("warnings") or [])
    return [p for p in info["problems"] if p in warned]


_STOCK_WARNING = re.compile(r"^(?P<org>.+): (?P<n>\d+) stock balance differences$")
_CHAIN_WARNING = re.compile(r"^audit chain broken at seq (?P<seq>\d+) \((?P<problem>.+)\)$")


def warnings_ar(problems: list[str]) -> list[str]:
    """The warnings in the words the owner reads on the first-run restore screen (the manifest keeps the
    English lines: they are what the update check compares, never text for the screen)."""
    out = []
    for p in problems:
        m = _STOCK_WARNING.match(p)
        if m:
            out.append(f"{m['org']}: {m['n']} صنف رصيده في المخزون مش مطابق لحركته")
            continue
        m = _CHAIN_WARNING.match(p)
        if m:
            out.append(f"سجل المراجعة مكسور عند السطر {m['seq']} ({m['problem']})")
            continue
        out.append(p)
    return out


# the English a restore writes into its log and its manifest is not text for the screen: the owner reads one
# Arabic sentence he can act on, and the technical word stays in the log for support (M-064)
_PROBLEM_AR = (
    # the E-Stock archive is one part of the backup: it is not the database and the backup itself may be fine
    ("e-stock archive checksum does not match", "أرشيف إي ستوك جوه النسخة بصمته مش مطابقة، فالجزء ده ممكن يكون اتغيّر أو تلف"),
    ("e-stock archive unreadable", "أرشيف إي ستوك جوه النسخة مش مقروء، فالجزء ده تالف والنسخة نفسها ممكن تكون سليمة"),
    ("e-stock archive is missing", "أرشيف إي ستوك مش موجود جوه النسخة الاحتياطية"),
    ("duplicate members in backup archive", "النسخة فيها أكتر من جزء بنفس الاسم، فمينفعش تتسترجع زي ما هي"),
    ("invalid attachment path", "ملف مرفق جوه النسخة مساره غير صحيح"),
    ("unknown attachment layout", "ملف مرفق جوه النسخة شكله مش معروف للبرنامج"),
    # the screen has no "allow missing attachments" option: telling the owner to use it sends him to an action
    # he cannot take from where he stands, so the sentence says what he can do (M-064 review)
    ("missing original attachment", "ملف مرفق ناقص من النسخة، والنسخة دي مش هتتسترجع من الشاشة دي. ابعت logs/restore.log للدعم"),
    ("attachment size mismatch", "حجم ملف مرفق جوه النسخة مش مطابق"),
    ("attachment checksum mismatch", "بصمة ملف مرفق جوه النسخة مش مطابقة"),
    ("not a readable backup file", "الملف مش مقروء، ممكن يكون تلف أو مش نسخة احتياطية"),
    ("badzipfile", "الملف مش مقروء، ممكن يكون تلف أو مش نسخة احتياطية"),
    ("not a pharmacy backup", "الملف مش نسخة احتياطية للبرنامج (مفيش جواه قاعدة بيانات ولا بيان)"),
    ("checksum does not match", "بصمة قاعدة البيانات مش مطابقة للبيان، فالملف ممكن يكون اتغيّر أو تلف"),
    ("record counts differ", "عدد السجلات جوه الملف مش مطابق للبيان"),
    ("newer version", "النسخة دي مكتوبة بإصدار أحدث من البرنامج المثبت، فحدّث البرنامج الأول"),
    ("corrupt member in zip", "الملف جواه جزء تالف"),
    ("sqlite integrity_check", "قاعدة البيانات جوه الملف فيها تلف (فحص السلامة فشل)"),
    ("foreign key violations", "قاعدة البيانات جوه الملف فيها روابط مكسورة بين الجداول"),
    ("database unreadable", "قاعدة البيانات جوه الملف مش مقروءة"),
    ("unreadable", "الملف مش مقروء، ممكن يكون تلف أو مش نسخة احتياطية"),
)
PROBLEM_UNKNOWN_AR = "الملف اترفض لسبب مش معروف للبرنامج، ابعته للدعم مع ملف logs/restore.log"


_ARABIC = re.compile(r"[\u0600-\u06ff]")


def problem_ar(text: str) -> str:
    """One problem line from a backup check, in the words the owner reads. A line the program already wrote in
    Arabic (the restore raises some itself: no disk space, attachments too large) is shown as it is - replacing a
    good Arabic reason with «send it to support» made the message worse (M-064 review)."""
    low = (text or "").lower()
    for needle, ar in _PROBLEM_AR:
        if needle in low:
            return ar
    if _ARABIC.search(text or ""):
        return text.strip()
    return PROBLEM_UNKNOWN_AR


def problems_ar(problems: list[str]) -> list[str]:
    """The blocking problems of a refused backup, in Arabic and without repeats."""
    out = []
    for p in problems:
        ar = problem_ar(p)
        if ar not in out:
            out.append(ar)
    return out


_LAUNCHER_REFUSED = "RESTORE REFUSED:"          # manage.py prints its own refusal line with this prefix


def restore_reason_ar(reason: str | None, code: int | str | None = None) -> str:
    """The launcher's refused-restore reason as one sentence for the first-run screen, with the exit code kept
    for support. A cause the program has words for becomes one Arabic sentence. A cause it does not know is kept
    as the restore run recorded it, without the launcher's own prefix: «سبب مش معروف» in its place hid the only
    line that said what happened (owner, 05/12), and the detail stays in logs/restore.log."""
    text = f" ({code})" if code not in (None, "") else ""
    raw = (reason or "").strip()
    if raw.startswith(_LAUNCHER_REFUSED):
        raw = raw[len(_LAUNCHER_REFUSED):].strip()
    if not raw:
        return "شوف ملف logs/restore.log" + text
    ar = problem_ar(raw)
    if ar == PROBLEM_UNKNOWN_AR:            # not a cause the program has words for: show what the run recorded
        return raw + "؛ التفاصيل في logs/restore.log" + text
    # the launcher keeps only the last refused line, and that line can join several causes: say where the rest is
    more = "؛ التفاصيل في logs/restore.log" if ";" in raw else ""
    return ar + more + text


RESTORE_ACCEPTED = "pending_restore.accept_warnings.json"     # written by the first-run screen, read by the restore
# where a restore request is written first: a name the launcher never runs. It becomes `pending_restore.zip`
# only after the request itself is committed (Codex audit 2026-12-10, U5)
RESTORE_STAGING = "pending_restore.staged"
# A file the backup screen read, waiting for the owner's typed word. v1 kept it at one fixed name, so an
# upload in another tab replaced the bytes this screen had already shown while the restore was checking the
# token (Codex P1-1: check-then-use on one path). The sha256 is part of the name now: a second upload writes
# its own file, and a restore asks for the file its own token names.
RESTORE_CANDIDATE_LEGACY = "restore-candidate.zip"
RESTORE_CANDIDATE_PREFIX = "restore-candidate-"
RESTORE_CANDIDATE_SUFFIX = ".zip"
RESTORE_CANDIDATE_PART = "restore-candidate-upload.part"
RESTORE_CANDIDATE_KEEP = 3600.0        # a candidate this young survives an inspect: another tab may be on it
RESTORE_RESULT = "restore-result.json"           # written by `manage.py restore` once it reopened and verified the data
RESTORE_WORDS = ("استرجاع", "restore")         # the typed confirmation, in either screen language


def owner_accepted(archive: Path, data_dir: Path) -> bool:
    """True when the first-run screen recorded the owner's confirmation for this very file (its sha256).
    Read by `manage.py restore`, which the smart update keeps current: the installed launcher stays the one
    from the last installer (docs/SMART_UPDATE.md), so the confirmation cannot depend on it (Codex P1 on
    #591). The marker covers one restore only and is removed once read, matching or not."""
    marker = Path(data_dir) / RESTORE_ACCEPTED
    if not marker.exists():
        return False
    try:
        want = str(json.loads(marker.read_text(encoding="utf-8")).get("sha256") or "")
        return len(want) == 64 and Path(archive).is_file() and archive_sha256(Path(archive)) == want
    except (OSError, ValueError, AttributeError):
        return False
    finally:
        marker.unlink(missing_ok=True)


def archive_sha256(archive: Path) -> str:
    """The sha256 of the backup file itself: the owner's confirmation on the first-run screen is bound to it,
    so a different file put in its place afterwards cannot ride on that confirmation."""
    return _sha256(Path(archive))


def is_restore_token(token: str) -> bool:
    """A confirmation token is the file's own sha256, in the shape the screen hands back."""
    return len(token) == 64 and all(c in "0123456789abcdef" for c in token)


def restore_candidate_path(data_dir, token: str) -> Path:
    """The candidate file a token stands for: the sha256 is part of the name, so no other upload can write to the
    path a restore will read, and the bytes at that path are the bytes the owner read (Codex P1-1)."""
    return Path(data_dir) / f"{RESTORE_CANDIDATE_PREFIX}{token}{RESTORE_CANDIDATE_SUFFIX}"


def restore_upload_path(data_dir) -> Path:
    """The part file of ONE request: a name of its own, never a name shared with another upload. v2 wrote every
    upload into one fixed part file, so two inspects at once (two tabs, a retry) wrote the same path: the first
    request hashed bytes the second one had just put there and moved them under the first token, and the second
    request then found no file at all (Codex P1 on v2). The random name keeps the move into the candidate a
    rename on the same disk."""
    return Path(data_dir) / f"{RESTORE_CANDIDATE_PART}.{uuid.uuid4().hex}"


def clear_restore_candidates(data_dir, *, keep_newer_than: float = 0.0) -> int:
    """Delete read-but-not-restored candidates: all of them at start-up, and after a new inspect only the ones
    older than `keep_newer_than` seconds (a second tab that read its own file can still restore it). A candidate
    is a whole copy of a pharmacy database, and one left behind when the owner read a file and did not go on is
    a copy nobody needs on the disk (independent review 07/12, note 1)."""
    folder = Path(data_dir)
    if not folder.is_dir():
        return 0
    now, removed = time.time(), 0
    for p in [folder / RESTORE_CANDIDATE_LEGACY,
              folder / RESTORE_STAGING,     # a restore request that died before its audit row: never runnable
              *folder.glob(f"{RESTORE_CANDIDATE_PART}*"),          # a part file of a request that never finished
              *folder.glob(f"{RESTORE_CANDIDATE_PREFIX}*{RESTORE_CANDIDATE_SUFFIX}")]:
        try:
            if keep_newer_than and p.is_file() and now - p.stat().st_mtime < keep_newer_than:
                continue
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def file_problems(db: Database) -> list[str]:
    """A damaged database file: no backup is written from it and no backup with it is restored."""
    problems = []
    r = db.one("PRAGMA integrity_check")[0]
    if r != "ok":
        problems.append(f"sqlite integrity_check: {r}")
    if db.all("PRAGMA foreign_key_check"):
        problems.append("foreign key violations")
    return problems


def logical_details(db: Database) -> dict:
    """Every differing stock row (pharmacy, branch, item, lot, ledger, balance) and every audit chain problem:
    what an update must leave exactly as it found it (Codex P1 on #522: the count alone hid a changed figure)."""
    from ..inventory import service as inventory
    from . import audit
    stock = sorted((org["id"], d["branch_id"], d["item_id"], d["batch_key"], d["ledger_qty"], d["balance_qty"])
                   for org in db.all("SELECT id FROM organizations") for d in inventory.verify_balances(db, org["id"]))
    chain = []
    for p in audit.verify_chain(db):
        # the row itself, not only its number and the kind of break: an update that edits an already broken
        # row again must not pass as "the same old problem" (Codex P1 on #522)
        row = db.one("SELECT * FROM audit_log WHERE seq=?", (p.get("seq"),)) if p.get("seq") is not None else None
        digest = hashlib.sha256(repr(sorted(dict(row).items())).encode()).hexdigest() if row else None
        chain.append({**dict(p), "row_sha256": digest})
    return {"stock": stock, "audit": chain}


def logical_problems(db: Database, *, recent_audit: bool = False) -> list[str]:
    """Stock balances that differ from the ledger, a broken audit chain. They are reported (the stock check
    after every backup run alerts the owner), never a reason to stop backing up or updating: one difference
    used to stop every backup and with it the update that could fix it (review e-backup 1)."""
    from ..inventory import service as inventory
    from . import audit
    problems = []
    for org in db.all("SELECT id, name FROM organizations"):
        diffs = inventory.verify_balances(db, org["id"])
        if diffs:
            problems.append(f"{org['name']}: {len(diffs)} stock balance differences")
    # recent_audit: only the audit rows added since this process last walked the whole chain clean (M-061); the
    # hourly backup's check. A restore, an update and the update's before/after comparison walk it all.
    chain = audit.verify_chain_recent(db) if recent_audit else audit.verify_chain(db)
    if chain:
        problems.append(f"audit chain broken at seq {chain[0]['seq']} ({chain[0]['problem']})")
    return problems


def _display(db: Database) -> dict:
    """What the owner reads about a backup before anything is replaced: the pharmacy name inside it, how many
    items it holds and when the last completed sale was. Read from the snapshot in the file, never from the
    live database; a value that cannot be read is None, never an exception."""
    out = {"pharmacy": None, "items": None, "last_sale_at": None}
    try:
        row = db.one("SELECT id, name FROM organizations ORDER BY id LIMIT 1")
        if row is None:
            return out
        org = row["id"]
        out["pharmacy"] = row["name"]
        # one pharmacy's name and one pharmacy's figures (Codex P1-2): a file that holds more than one pharmacy
        # showed the first name and counted every pharmacy's items and last sale, so the screen described a
        # pharmacy that does not exist. AGENTS.md: every query over pharmacy data filters by org_id.
        out["items"] = db.one("SELECT count(*) c FROM items WHERE org_id=?", (org,))["c"]
        # the last COMPLETED sale, and nothing else: a draft or a voided invoice is not a sale that happened, so
        # falling back to any invoice's created_at put a date on the screen for a pharmacy that had not sold
        # anything yet (Codex P2 on v2). No completed sale is an empty answer, never a date that reads like one
        row = db.one("SELECT max(completed_at) m FROM sales WHERE org_id=? AND status='completed'", (org,))
        out["last_sale_at"] = row["m"] if row else None
    except sqlite3.Error:
        pass
    return out


def _counts(db: Database) -> dict:
    tables = ["organizations", "items", "stock_movements", "purchase_invoices", "sales", "audit_log",
              "customers", "suppliers", "source_files"]
    return {t: db.one(f"SELECT count(*) c FROM {t}")["c"] for t in tables}


# Settings kept in small files in the data folder, not in the database (review e-backup 5): the backup records
# their non-secret values (never a key or a token) only so a restore can tell the owner which ones did NOT come
# back with it and must be set again on this PC. They are never applied from a backup.
DEVICE_FILES = {"backup_settings.json": ("interval_min", "keep_last", "keep_daily", "keep_weekly", "on_shift_close",
                                         "offsite_dir", "offsite_keep_last", "offsite_keep_daily",
                                         "offsite_keep_weekly"),
                "network.json": ("lan",)}
XZ_PRESET = 1          # measured on a real pharmacy: 102 MB -> ~14 MB in ~4 s
ESTOCK_ARCHIVE = "estock-archive.sqlite"     # owner data next to the database: it goes into every backup
ARCHIVE_MEMBER = ESTOCK_ARCHIVE + ".xz"


def _estock_archive_of(db_path) -> Path | None:
    if str(db_path) == ":memory:":
        return None
    p = Path(db_path).parent / ESTOCK_ARCHIVE
    return p if p.is_file() else None


def _archive_xz(archive: Path, tmp: str) -> tuple[Path, str, int]:
    """The compressed archive for a backup. It never changes after the move, so the .xz is made once and
    kept next to it (checked by the archive's sha256 each time), not recompressed every hour."""
    sha = _sha256(archive)
    cache, mark = archive.with_name(ARCHIVE_MEMBER), archive.with_name(ARCHIVE_MEMBER + ".sha256")
    try:
        if cache.is_file() and mark.is_file() and mark.read_text(encoding="ascii").strip() == sha:
            return cache, sha, archive.stat().st_size
    except OSError:
        pass
    out = Path(tmp) / ARCHIVE_MEMBER
    with open(archive, "rb") as src, lzma.open(out, "wb", preset=XZ_PRESET) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    try:                                   # the cache is only a speed-up: a read-only folder does not stop a backup
        shutil.copy2(out, cache.with_suffix(".part"))
        cache.with_suffix(".part").replace(cache)
        mark.write_text(sha, encoding="ascii")
    except OSError:
        pass
    return out, sha, archive.stat().st_size


def _extract_archive(z: zipfile.ZipFile, tmp: str) -> Path:
    target = Path(tmp) / ESTOCK_ARCHIVE
    with z.open(ARCHIVE_MEMBER) as member, lzma.open(member) as src, open(target, "wb") as out:
        n = 0
        while chunk := src.read(1 << 20):
            n += len(chunk)
            if n > MAX_DB_BYTES:
                raise RuntimeError("E-Stock archive larger than the limit; not extracted")
            out.write(chunk)
    return target


def _archive_problems(z: zipfile.ZipFile, manifest: dict, tmp: str) -> list[str]:
    want = manifest.get("estock_archive")
    if not want:
        return []
    if ARCHIVE_MEMBER not in z.namelist():
        return ["the E-Stock archive is missing from the backup"]
    try:
        got = _extract_archive(z, tmp)
    except (lzma.LZMAError, RuntimeError) as e:
        return [f"E-Stock archive unreadable: {e}"]
    if _sha256(got) != want.get("sha256"):
        return ["E-Stock archive checksum does not match the manifest"]
    return []


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


MAX_DB_BYTES = 8 * 1024 ** 3     # far above one pharmacy's database; a bigger expansion is refused (#324 X18)
MAX_UPLOADS_BYTES = 16 * 1024 ** 3   # all attachments of one backup, unpacked: far above a pharmacy's invoices (e9)
SPACE_MARGIN = 64 * 1024 ** 2        # left free on every disk after a restore's files are written


def space_shortfall(needs: list[tuple[Path, int]], margin: int = SPACE_MARGIN) -> str | None:
    """A short Arabic refusal when a disk has no room for what is about to be written there, else None.
    needs: (folder, bytes) pairs; folders on one disk are added together. A disk that cannot be measured is
    not refused here: the write itself then fails and is reported (review e9)."""
    disks: dict[int, list[int]] = {}
    for folder, n in needs:
        p = Path(folder)
        while not p.exists() and p.parent != p:
            p = p.parent
        try:
            dev, free = p.stat().st_dev, int(shutil.disk_usage(p).free)
        except (OSError, ValueError):
            continue
        disks.setdefault(dev, [free, 0])[1] += max(0, int(n))
    for free, need in disks.values():
        if free < need + margin:
            mb = 1024 ** 2
            return (f"المساحة الفاضية على القرص {free // mb:,} ميجا والمطلوب حوالي {(need + margin) // mb:,} ميجا")
    return None


def _same_file(z: zipfile.ZipFile, member: zipfile.ZipInfo, path: Path) -> bool:
    """True when path already holds exactly this archive member (same size and sha256): the same test the
    copy below uses to leave a file alone, so a damaged file of the same size still counts as a write."""
    try:
        if not (path.is_file() and path.stat().st_size == member.file_size):
            return False
        h = hashlib.sha256()
        with z.open(member) as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        return h.hexdigest() == _sha256(path)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
        return False


def _extract_db(z: zipfile.ZipFile, tmp: str) -> Path:
    """Write the database of a backup (either format) to tmp/pharmacy.db, never more than MAX_DB_BYTES
    (a small archive could otherwise expand until the disk is full)."""
    names = set(z.namelist())
    target = Path(tmp) / "pharmacy.db"
    with (z.open("pharmacy.db.xz") if "pharmacy.db.xz" in names else z.open("pharmacy.db")) as member, \
            (lzma.open(member) if "pharmacy.db.xz" in names else member) as src, open(target, "wb") as out:
        n = 0
        while chunk := src.read(1 << 20):
            n += len(chunk)
            if n > MAX_DB_BYTES:
                raise RuntimeError("backup database larger than the limit; not extracted")
            out.write(chunk)
    return target


# The folders a registered original can live in under its pharmacy's own folder: a transfer screenshot, and a
# picture sent to the shortage book (14/12/2026). A folder that is not named here is not a known layout, and a
# backup carrying it is refused rather than guessed at.
ORG_FOLDERS = ("transfers", "shortage-book")


def _member_of(row: dict) -> str | None:
    """The archive member of a registered original (the layout _attachment_checks accepts), or None."""
    org = str(row["org_id"])
    stored = PurePosixPath(str(row["storage_path"]).replace("\\", "/"))
    if not org or org in (".", "..") or "/" in org or "\\" in org or stored.name in ("", ".", ".."):
        return None
    if stored.parent.name == org:
        return f"uploads/{org}/{stored.name}"
    if stored.parent.name in ORG_FOLDERS and stored.parent.parent.name == org:
        return f"uploads/{org}/{stored.parent.name}/{stored.name}"
    return None


def _attachment_checks(db: Database, z: zipfile.ZipFile) -> list[tuple[dict, str | None]]:
    """(source row, problem or None) for every registered original, legacy ZIPs included.

    Stored paths are metadata only: never open an old machine's absolute path.
    Every writer uses org/name or org/<folder>/name beneath the upload root (ORG_FOLDERS).
    """
    out = []
    for row in db.all("SELECT id, org_id, filename, storage_path, size_bytes, sha256 FROM source_files"):
        row = dict(row)
        org = str(row["org_id"])
        stored = PurePosixPath(str(row["storage_path"]).replace("\\", "/"))
        parent = stored.parent
        if (not org or org in (".", "..") or "/" in org or "\\" in org
                or stored.name in ("", ".", "..")):
            out.append((row, f"invalid attachment path for source {row['id']}"))
            continue
        if parent.name == org:
            member = f"uploads/{org}/{stored.name}"
        elif parent.name in ORG_FOLDERS and parent.parent.name == org:
            member = f"uploads/{org}/{parent.name}/{stored.name}"
        else:
            out.append((row, f"unknown attachment layout for source {row['id']}"))
            continue
        try:
            info = z.getinfo(member)
        except KeyError:
            out.append((row, f"missing original attachment for source {row['id']}"))
            continue
        if info.is_dir() or info.file_size != row["size_bytes"]:
            out.append((row, f"attachment size mismatch for source {row['id']}"))
            continue
        digest = hashlib.sha256()
        with z.open(info) as src:
            while chunk := src.read(1 << 20):
                digest.update(chunk)
        out.append((row, None if digest.hexdigest() == row["sha256"]
                    else f"attachment checksum mismatch for source {row['id']}"))
    return out


# The per-file messages of _attachment_checks. Only these are "attachment problems": the database part of
# the archive is good and one registered original is missing or differs. Everything else is a hard problem.
ATTACHMENT_PROBLEM = re.compile(r"^(?:invalid attachment path|unknown attachment layout|missing original attachment"
                                r"|attachment size mismatch|attachment checksum mismatch) for source (\S+)$")


def attachment_source(problem: str) -> str | None:
    """The source_files id an attachment problem is about, or None for any other problem."""
    m = ATTACHMENT_PROBLEM.match(problem)
    return m.group(1) if m else None


def split_problems(problems: list[str]) -> tuple[list[str], list[str]]:
    """(hard problems, attachment problems)."""
    return ([p for p in problems if not attachment_source(p)], [p for p in problems if attachment_source(p)])


def attachment_names(db: Database, problems: list[str]) -> dict[str, list[str]]:
    """Per pharmacy, the names its owner knows (as uploaded) for the attachments these problems are about."""
    names: dict[str, list[str]] = {}
    for sid in filter(None, map(attachment_source, problems)):
        row = db.one("SELECT org_id, filename FROM source_files WHERE id=?", (sid,))
        if row:
            names.setdefault(row["org_id"], []).append(row["filename"] or sid)
    return names


def _attachment_problems(db: Database, z: zipfile.ZipFile) -> list[str]:
    names = z.namelist()
    if len(names) != len(set(names)):
        return ["duplicate members in backup archive"]
    if len(names) != len({n.casefold() for n in names}):
        # on Windows both names are one file: the checked copy could be overwritten by the other (#324 X15)
        return ["duplicate members (differing only in letter case) in backup archive"]
    return [p for _, p in _attachment_checks(db, z) if p]


SNAPSHOT_STEP_PAGES = 2048        # pages copied per step: 8 MB at the usual 4 KB page


def snapshot(db: Database, dest: Path, *, pages: int = SNAPSHOT_STEP_PAGES, on_step=None) -> None:
    """A consistent copy of the live database for a backup, written so that nobody waits for it.

    Measured on a 1 GB database (scale.py, medium, one year): the one-step copy ended with a single flush of
    the whole file, and a sale committed at that moment waited about a second for the disk (#304, F59). Here
    the copy is made `pages` at a time and each step is flushed by itself, so no flush is big.
    - One read snapshot is held for the whole copy. A stepped SQLite backup otherwise starts again from the
      first page every time another connection writes, and would never finish in a working pharmacy; under
      the snapshot it sees the database as it was at the start and sales simply go on.
    - The copy is a temporary file that is checked (integrity_check, sha256) right after it is written, so it
      has no journal and no forced syncs of its own; the per-step flush only keeps dirty data small.
    `on_step(remaining, total)` is called after each step (tests)."""
    src = db.conn
    if src.in_transaction:            # the caller's own transaction or read snapshot: one step, as before
        db.backup_to(dest)
        return
    target = sqlite3.connect(str(dest))
    fd = None
    try:
        target.execute("PRAGMA journal_mode = OFF")
        target.execute("PRAGMA synchronous = OFF")

        def step(status, remaining, total):
            nonlocal fd
            try:
                if fd is None:
                    fd = os.open(str(dest), os.O_RDWR | getattr(os, "O_BINARY", 0))
                os.fsync(fd)
            except OSError:           # a file system that cannot flush on demand: the copy is still good
                pass
            if on_step:
                on_step(remaining, total)

        src.execute("BEGIN")
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()      # the read snapshot starts here
        src.backup(target, pages=pages, progress=step)
    finally:
        if src.in_transaction:
            src.execute("ROLLBACK")
        target.close()
        if fd is not None:
            try:
                os.fsync(fd)
            except OSError:
                pass
            os.close(fd)


def _clean_setting(key: str, v):
    """A value read from a settings file or from a backup's manifest (not covered by its checksum): only the
    plain types each setting has, else None (= not known)."""
    if key in ("on_shift_close", "lan"):
        return v if isinstance(v, bool) else None
    if key == "offsite_dir":
        return v.strip()[:260] if isinstance(v, str) else None
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100_000 else None


def device_settings(data_dir: Path) -> dict:
    """The non-secret settings kept in files in the data folder, each with its default when not set."""
    from .autobackup import DEFAULTS
    out = {}
    for name, keys in DEVICE_FILES.items():
        try:
            raw = json.loads((Path(data_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        for k in keys:
            v = _clean_setting(k, raw.get(k))
            out[k] = v if v is not None else (False if k == "lan" else DEFAULTS[k])
    return out


NOTE_BODY = 500          # notify.emit keeps this much of a body


def _short(path: str) -> str:
    """A long folder path, shortened in the middle so a line always fits one notification."""
    return path if len(path) <= 120 else path[:50] + "…" + path[-50:]


def _bodies(lines: list[str]) -> list[str]:
    """The lines packed into notification bodies of at most NOTE_BODY characters, never cutting a line
    (Codex P2 on #553: one joined body lost the later lines)."""
    out: list[str] = []
    for line in lines:
        if out and len(out[-1]) + 1 + len(line) <= NOTE_BODY:
            out[-1] += " " + line
        else:
            out.append(line)
    return out


def _yes_no(v: bool) -> str:
    return "شغّال" if v else "مقفول"


_SETTING_LINES = {
    "offsite_dir": ("النسخ للفلاشة أو المجلد الخارجي", lambda v: f"على «{_short(v)}»" if v else "مقفول",
                    "اضبطه تاني من الإعدادات ← النسخ الاحتياطي"),
    "interval_min": ("فترة النسخ التلقائي", lambda v: f"كل {v} دقيقة", "من الإعدادات ← النسخ الاحتياطي"),
    "keep_last": ("عدد آخر النسخ المحفوظة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "keep_daily": ("نسخ الأيام المحفوظة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "keep_weekly": ("نسخ الأسابيع المحفوظة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "offsite_keep_last": ("عدد آخر النسخ على الفلاشة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "offsite_keep_daily": ("نسخ الأيام على الفلاشة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "offsite_keep_weekly": ("نسخ الأسابيع على الفلاشة", str, "من الإعدادات ← النسخ الاحتياطي"),
    "on_shift_close": ("نسخة مع قفل الشيفت", _yes_no, "من الإعدادات ← النسخ الاحتياطي"),
    "lan": ("موبايلات على واي فاي الصيدلية", _yes_no, "من صفحة البرنامج لو محتاجها"),
}


def not_carried(manifest: dict, data_dir: Path) -> list[str]:
    """Arabic lines for the owner: the settings kept on the PC (outside the database) whose value in the backup
    differs from this PC's. They are NOT restored; empty when nothing differs."""
    saved = manifest.get("device_settings")
    if not isinstance(saved, dict):
        return ["النسخة دي ما بتسجلش إعدادات الجهاز، فما رجعتش معاها: النسخ للفلاشة أو المجلد الخارجي، وفترة النسخ"
                " وعدد النسخ المحفوظة، وموبايلات على واي فاي الصيدلية. راجعها من الإعدادات."]
    here = device_settings(data_dir)
    lines = []
    for k, (title, show, where) in _SETTING_LINES.items():
        v = _clean_setting(k, saved.get(k))
        if v is None or v == here[k]:
            continue
        lines.append(f"{title}: كان {show(v)} في النسخة، ودلوقتي {show(here[k])} على الجهاز ده. {where}.")
    return lines


BACKUP_FILE = re.compile(r"^pharmacy-backup-\d{8}-\d{6}(-\d+)?(-auto)?\.zip$")
ANCHOR_READ = 20          # newest backups opened at most to find a manifest with an anchor


def newest_manifest_file(dest_dir: Path) -> Path | None:
    """The newest backup file by the time it was written, not by its name: two backups in the same second are
    named `...-auto.zip` and `...-1-auto.zip`, and sorting the names as text puts the `-1-` one first, so the
    comparison would read an older anchor (review of the anchor patch)."""
    try:
        files = [p for p in dest_dir.glob("pharmacy-backup-*.zip") if p.is_file() and BACKUP_FILE.match(p.name)]
        stamped = [(p.stat().st_mtime, p.name, p) for p in files]
    except OSError:
        return None
    return max(stamped)[2] if stamped else None


def newest_manifest(dest_dir: Path) -> dict | None:
    """The manifest of the newest complete backup in `dest_dir`, or None. Never raises: a folder that is gone,
    a half file, an old format are all just "no previous backup to compare with". Candidates are tried newest
    first by the time they were written, so a torn or half-written newest file falls back to the one before."""
    try:
        files = [p for p in dest_dir.glob("pharmacy-backup-*.zip") if p.is_file() and BACKUP_FILE.match(p.name)]
        files = [p for _t, _n, p in sorted(((p.stat().st_mtime, p.name, p) for p in files), reverse=True)]
    except OSError:
        return None
    for p in files[:ANCHOR_READ]:
        try:
            with zipfile.ZipFile(p) as z:
                if "manifest.json" in z.namelist():
                    m = json.loads(z.read("manifest.json"))
                    if isinstance(m, dict):
                        return m
        except (OSError, ValueError, EOFError, zipfile.BadZipFile):
            continue
    return None


def audit_anchor_mismatch(db: Database, dest_dir: Path) -> dict | None:
    """The row the newest backup recorded that the live audit chain no longer holds (seq / expected / found).
    verify_chain() only checks the rows still there: deleting the newest rows leaves a chain that is still
    valid from GENESIS, which is the one hole it cannot see (#229). The backup's manifest is the anchor outside
    the database. Limit, stated in docs/SECURITY.md: someone who also rewrites the backups is not caught."""
    newest = newest_manifest_file(dest_dir)
    marker = Path(str(getattr(db, "path", ""))).parent / AUDIT_RESTORE_MARKER
    if newest is not None and marker.is_file():
        try:
            if marker.stat().st_mtime >= newest.stat().st_mtime:
                # a restore put an older database in place on purpose (the owner rolling back): the anchor
                # belongs to a chain that was longer, and comparing against it would tell him his audit trail
                # lost rows on the day he restored a backup to be safe. The next backup writes the new head.
                return None
        except OSError:
            pass
    anchor = (newest_manifest(dest_dir) or {}).get("audit_head")
    if not isinstance(anchor, dict):
        return None
    try:
        seq, want = int(anchor.get("seq")), str(anchor.get("hash") or "")
    except (TypeError, ValueError):
        return None
    if seq < 1 or len(want) != 64:
        return None
    row = db.one("SELECT row_hash FROM audit_log WHERE seq=?", (seq,))
    if row is not None and row["row_hash"] == want:
        return None
    return {"seq": seq, "expected": want, "found": (row["row_hash"] if row else None)}


def audit_anchor_message(m: dict) -> str:
    """The owner's line for audit_anchor_mismatch(), in the words he reads on a notification."""
    seq = m.get("seq")
    if m.get("found") is None:
        return (f"سجل العمليات فقد سطورًا كانت موجودة في آخر نسخة احتياطية (تسلسل {seq}). البرنامج لا يمسح سطور"
                " السجل، فالتغيير جاء من خارج البرنامج. راجع من فتح قاعدة البيانات.")
    return (f"سطر في سجل العمليات اتغير بعد آخر نسخة احتياطية (تسلسل {seq}). راجع من فتح قاعدة البيانات.")


def create(db: Database, upload_dir: Path, dest_dir: Path, *, tag: str = "",
           audit_anchor_missing: dict | None = None) -> Path:
    """tag 'auto' marks scheduled backups: only those are ever deleted by retention."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = dest_dir / f"pharmacy-backup-{stamp}{'-' + tag if tag else ''}.zip"
    n = 1
    while out.exists():
        out = dest_dir / f"pharmacy-backup-{stamp}-{n}{'-' + tag if tag else ''}.zip"
        n += 1
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "pharmacy.db"
        snapshot(db, snap)
        check = Database(snap)
        try:
            from . import audit
            problems = file_problems(check)
            warnings = logical_problems(check, recent_audit=True) if not problems else []
            counts = _counts(check)
            head = audit.head(check)
        finally:
            check.close()
        if problems:
            raise RuntimeError("the live database failed verification; backup NOT written: " + "; ".join(problems))
        manifest = {"created_at": datetime.now().isoformat(timespec="seconds"), "counts": counts,
                    "db_sha256": _sha256(snap), "db_bytes": snap.stat().st_size, "format": 2,
                    "audit_head": head}
        # SA-05 (full review 15/12): which PC wrote it, so the restore screen can say «made on another PC»
        from . import data_home
        if data_home.this_pc():
            manifest["device"] = data_home.this_pc()
        if warnings:
            manifest["warnings"] = warnings
        if audit_anchor_missing:
            # the previous backup held a row this chain no longer has: keep that fact inside the new backup,
            # so pruning the old file does not erase the evidence with it (#229)
            manifest["audit_anchor_missing"] = audit_anchor_missing
        if str(db.path) != ":memory:":
            manifest["device_settings"] = device_settings(Path(db.path).parent)
        arch = _estock_archive_of(db.path)
        arch_xz = None
        if arch:
            arch_xz, arch_sha, arch_bytes = _archive_xz(arch, tmp)
            manifest["estock_archive"] = {"sha256": arch_sha, "bytes": arch_bytes}
        xz = Path(tmp) / "pharmacy.db.xz"
        with open(snap, "rb") as src, lzma.open(xz, "wb", preset=XZ_PRESET) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        part = out.with_suffix(".zip.part")
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(xz, "pharmacy.db.xz", compress_type=zipfile.ZIP_STORED)
                if arch_xz:
                    z.write(arch_xz, ARCHIVE_MEMBER, compress_type=zipfile.ZIP_STORED)
                if upload_dir.exists():
                    for f in sorted(upload_dir.rglob("*")):
                        if f.is_file() and not f.name.endswith(".part"):
                            z.write(f, "uploads/" + f.relative_to(upload_dir).as_posix())
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            part.replace(out)
        except BaseException:                       # disk full, locked file, Ctrl+C: no half file left behind
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return out


UNREADABLE = "not a readable backup file (cut off while copying, or not a ZIP)"


def verify_archive(archive: Path) -> dict:
    """Open a backup in a temp folder and check everything. Returns the manifest
    plus 'problems' (empty = good). A file that is not a ZIP at all (a copy cut off on a USB stick) is a
    problem like any other, never an exception."""
    try:
        return _verify_archive(archive)
    except (zipfile.BadZipFile, EOFError, json.JSONDecodeError, KeyError) as e:
        return {"problems": [f"{UNREADABLE}: {type(e).__name__}"]}


def _verify_archive(archive: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(archive) as z:
        bad = z.testzip()
        if bad:
            return {"problems": [f"corrupt member in zip: {bad}"]}
        names = set(z.namelist())
        if "manifest.json" not in names or not names & {"pharmacy.db", "pharmacy.db.xz"}:
            return {"problems": ["not a pharmacy backup (missing pharmacy.db or manifest.json)"]}
        manifest = json.loads(z.read("manifest.json"))
        try:
            snap = _extract_db(z, tmp)
        except lzma.LZMAError as e:
            return {"problems": [f"database unreadable: {e}"]}
        problems = []
        if _sha256(snap) != manifest.get("db_sha256"):
            problems.append("database checksum does not match the manifest")
        problems += _archive_problems(z, manifest, tmp)
        try:
            db = Database(snap)
            try:
                newer = db.unknown_migrations()
                if newer:
                    problems.append("this backup was written by a newer version of the program (unknown database"
                                    " update: " + ", ".join(newer) + "); install the newer program to restore it")
                problems += file_problems(db)
                # listed with the problems (a restore still refuses them: a re-sealed backup could carry edited
                # stock or audit rows) and also as warnings: the pre-update backup is kept with them
                manifest["warnings"] = logical_problems(db)
                problems += manifest["warnings"]
                problems += _attachment_problems(db, z)
                if _counts(db) != manifest.get("counts"):
                    problems.append("record counts differ from the manifest")
                manifest["display"] = _display(db)      # the restore screen: what is inside, before anything moves
            finally:
                db.close()
        except sqlite3.DatabaseError as e:
            problems.append(f"database unreadable: {e}")
        manifest["problems"] = problems
        manifest["files"] = len([n for n in names if n.startswith("uploads/")])
        return manifest


def inspect_file(archive: Path) -> dict:
    """What the restore screen shows before the owner confirms: the backup's own date, its size on disk, the
    pharmacy name and the item count inside it, and the last sale. It reads the ZIP only (the snapshot is
    unpacked in a temporary folder that is deleted afterwards) and never touches the live database, so a wrong
    file costs nothing. `ok` means the restore would accept it (with the warnings shown, if any)."""
    archive = Path(archive)
    out = {"bytes": 0, "created_at": None, "pharmacy": None, "items": None, "last_sale_at": None,
           "counts": None, "problems": [], "warnings": [], "ok": False, "device": None, "other_device": None}
    try:
        out["bytes"] = archive.stat().st_size
    except OSError:
        pass
    info = verify_archive(archive)
    out["problems"] = list(info.get("problems") or [])
    out["warnings"] = list(info.get("warnings") or [])
    out["counts"] = info.get("counts")
    out["created_at"] = info.get("created_at")
    shown = info.get("display") or {}
    for key in ("pharmacy", "items", "last_sale_at"):
        out[key] = shown.get(key)
    out["ok"] = not blocking(info)
    # SA-05: a backup written on another PC is told, never refused (a new PC after a disk failure is the normal
    # case). An old backup without the name says nothing.
    from . import data_home
    made_on = str(info.get("device") or "").strip()
    out["device"] = made_on or None
    here = data_home.this_pc()
    out["other_device"] = made_on if made_on and here and not data_home.same_pc(made_on, here) else None
    return out


def _attachments_left_message(left: list[Path]) -> str:
    names = "، ".join(str(p) for p in left[:10])
    more = f" و{len(left) - 10} غيرها" if len(left) > 10 else ""
    return ("تعذّر إرجاع ملفات الفواتير التالية إلى مكانها بعد فشل الاسترجاع: "
            f"{names}{more}. البيانات كما كانت قبل الاسترجاع، وهذه الملفات تحتاج مراجعة يدوية.")


def _undo_attachments(installed: list[tuple[Path, Path | None]], upload_dir: Path) -> list[Path]:
    """Put the live attachments folder back after a restore that did not reach its end: the files this restore
    added are removed, and a live file it had replaced gets its own bytes back. Content-addressed names make
    this exact: a file that was already there with the same bytes was never touched.

    Returns the files that could NOT be put back, and never swallows a failure: a file left in the owner's
    folder is his to see, not ours to hide (Codex audit 2026-12-10, U7 v2). Only files inside `upload_dir` are
    ever touched; anything else is reported untouched."""
    root = Path(upload_dir).resolve()
    left: list[Path] = []
    for target, saved in reversed(installed):
        try:
            if root not in Path(target).resolve().parents:
                left.append(target)              # outside the uploads folder: never deleted, only reported
                continue
            if saved is None:
                target.unlink(missing_ok=True)
            else:
                saved.replace(target)
        except OSError:
            left.append(target)
    return left


def _raw_copy(db_path: Path, dest_dir: Path) -> Path:
    """Safety copy of a live database that cannot be backed up the normal way (it fails verification or
    is not a readable database): the file and its -wal/-shm, byte for byte, in their own folder.
    NOT a verified backup: it is the damaged data as it was, kept for repair by hand."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = dest_dir / f"RAW-damaged-database-{stamp}"
    n = 1
    while folder.exists():
        folder = dest_dir / f"RAW-damaged-database-{stamp}-{n}"
        n += 1
    folder.mkdir(parents=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db_path) + suffix)
        if src.exists():
            shutil.copy2(src, folder / src.name)
            if src.stat().st_size != (folder / src.name).stat().st_size:
                raise OSError(f"raw copy of {src.name} is incomplete")
    return folder


RESTORE_JOURNAL = "restore-in-progress.json"     # next to the database while a restore moves files
AUDIT_RESTORE_MARKER = "audit-restore-marker.json"   # written when a restore lands: an older head is on purpose
OLD_SIDE = ".before-restore"
JOURNAL_READ_TRIES = 10


def _write_journal(db_path: Path, journal: dict) -> None:
    path = db_path.parent / RESTORE_JOURNAL
    part = path.with_name(RESTORE_JOURNAL + ".part")
    with open(part, "w", encoding="utf-8") as f:
        json.dump(journal, f)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    part.replace(path)


def _force_unlink(path: Path) -> None:
    if path.exists():
        path.chmod(0o644)                       # Windows refuses to delete a read-only file
        path.unlink()


def _undo_restore(db_path: Path, journal: dict) -> None:
    """Back to the original set. Only valid while the staged database has NOT replaced the live one."""
    folder = db_path.parent
    live_arch = folder / ESTOCK_ARCHIVE
    aside = folder / Path(journal["archive_aside"]).name if journal.get("archive_aside") else None
    if aside is not None and aside.exists():             # the live history was moved aside: it goes back
        _force_unlink(live_arch)                         # the backup's history, if it already took the place
        aside.replace(live_arch)
    elif aside is None and journal.get("archive_new"):   # there was no history before: the new one goes
        _force_unlink(live_arch)
    if aside is not None and journal.get("archive_readonly") and live_arch.exists():
        live_arch.chmod(0o444)
    # only the side files THIS restore moved (its own name, from the journal): a leftover that an earlier,
    # finished restore could not delete belongs to another database and must never come back (Codex P1)
    mark = Path(str(journal.get("side_mark") or "")).name
    for suffix in ("-wal", "-shm"):
        old = Path(str(db_path) + suffix + mark)
        if mark.startswith(OLD_SIDE) and old.exists():
            old.replace(Path(str(db_path) + suffix))
    live_arch.with_suffix(".part").unlink(missing_ok=True)
    (folder / RESTORE_JOURNAL).unlink(missing_ok=True)
    staged = folder / Path(journal["staged"]).name
    for suffix in ("", "-wal", "-shm"):
        Path(str(staged) + suffix).unlink(missing_ok=True)


def _restore_done(db_path: Path, journal: dict) -> None:
    """The restored database is in place: drop what belonged to the old one. Best effort: the restore is
    finished whatever happens here, and a leftover that Windows will not delete right now (antivirus, the
    indexer) is harmless: the side files are renamed out of SQLite's sight, the compressed-history cache is
    checked by sha256 before every use, and a journal without a staged database only means "finished"."""
    folder = db_path.parent
    names = [RESTORE_JOURNAL] + [f.name for suffix in ("-wal", "-shm")       # this restore's and any older leftover
                                 for f in folder.glob(db_path.name + suffix + OLD_SIDE + "*")]
    if journal.get("archive_aside") or journal.get("archive_new"):
        names += [ARCHIVE_MEMBER, ARCHIVE_MEMBER + ".sha256"]
    for name in names:
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:      # the restored chain is shorter than the anchor outside it: say so, so the next backup re-anchors
        (folder / AUDIT_RESTORE_MARKER).write_text(json.dumps({"restored_at": datetime.now().isoformat(timespec="seconds")}),
                                                   encoding="utf-8")
    except OSError:
        pass


def finish_interrupted_restore(db_path: Path) -> str | None:
    """Settle a restore that was cut (power, kill) between its file moves. Called before the database is
    opened. Returns 'rolled_back' (original set again), 'completed' (restored set) or None (nothing to do).

    The staged database is moved over the live one in one atomic step, last: while the staged file is still
    there the live database is the original, so everything goes back; once it is gone the restore finished."""
    db_path = Path(db_path)
    path = db_path.parent / RESTORE_JOURNAL
    if str(db_path) == ":memory:" or not path.is_file():
        return None
    text = None
    for attempt in range(JOURNAL_READ_TRIES):   # Windows: antivirus may hold the file for a moment
        try:
            text = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return None
        except OSError as e:
            if attempt == JOURNAL_READ_TRIES - 1:
                # a journal that is there but cannot be read may describe a half-moved set: never open it
                raise RuntimeError(f"an interrupted restore cannot be settled: {RESTORE_JOURNAL} is held by"
                                   f" another program ({e}). Close what uses the data folder and start again") from e
            time.sleep(0.3)
    try:
        journal = json.loads(text)
        if not isinstance(journal, dict) or journal.get("db") != db_path.name or not journal.get("staged"):
            raise ValueError("not this database's restore journal")
    except ValueError:
        return None                             # written whole or not at all (.part + rename): not ours
    if (db_path.parent / Path(journal["staged"]).name).exists():
        _undo_restore(db_path, journal)
        return "rolled_back"
    _restore_done(db_path, journal)
    return "completed"


def restore(archive: Path, db_path: Path, upload_dir: Path, pre_restore_dir: Path, *,
            allow_missing_attachments: bool = False, accept_warnings: bool = False) -> dict:
    """Server must be stopped. Returns {'pre_restore_backup', 'pre_restore_kind', 'pre_restore_error',
    'missing_attachments', 'manifest', 'not_carried'}. not_carried: Arabic lines naming the settings kept on
    the PC (not in the database) whose value in the backup differs from this PC's; the owner also gets them
    as a notification in the restored data.

    The current data is always kept first. pre_restore_kind says how: 'verified_backup' (a normal backup
    ZIP), or 'raw_copy' when the current database fails verification or cannot be read at all, which is
    exactly when a restore is needed: then pre_restore_backup is a folder with the raw database file(s)
    and pre_restore_error says why. None when there was no database. If no safety copy can be made,
    nothing is restored.

    An archive whose registered attachments are missing or differ is refused, unless
    allow_missing_attachments: then the database and the files that are there are restored and
    missing_attachments lists the rest ({'source_id', 'filename', 'problem'}). Any other problem
    (database, checksum, counts) is always refused."""
    finish_interrupted_restore(db_path)             # an earlier restore that was cut: settle it first
    if str(db_path) != ":memory:" and (Path(db_path).parent / RESTORE_JOURNAL).exists():
        # an old journal read together with this restore's staged files would undo the wrong restore
        raise RuntimeError(f"the journal of an earlier restore ({RESTORE_JOURNAL}) cannot be removed (a program"
                           " is holding it); nothing restored. Close what uses the data folder and repeat")
    info = verify_archive(archive)
    # accept_warnings: a backup written with stock differences / a broken audit chain (its warnings) is
    # restored only when someone says so explicitly; by default it is refused like any problem
    hard, soft = split_problems(blocking(info) if accept_warnings else info["problems"])
    if hard or (soft and not allow_missing_attachments):
        raise RuntimeError("backup failed verification, nothing restored: " + "; ".join(info["problems"]))
    with zipfile.ZipFile(archive) as z:
        # the attachments are unpacked with no other limit: their declared sizes (zipfile never writes more)
        ups = [i for i in z.infolist() if i.filename.startswith("uploads/") and not i.is_dir()]
        up_bytes = sum(i.file_size for i in ups)
        # the attachments folder only gets the files it does not already hold: they are named by their sha256,
        # so one with the same content is left alone below and takes no room (Codex P2 on #562)
        up_new = sum(i.file_size for i in ups if not _same_file(z, i, upload_dir / i.filename[len("uploads/"):]))
    if up_bytes > MAX_UPLOADS_BYTES:
        raise RuntimeError(f"ملفات الفواتير في النسخة أكبر من {MAX_UPLOADS_BYTES // 1024 ** 3} جيجا؛"
                           " لم يُسترجع شيء")
    pre, pre_kind, pre_error = None, None, None
    if db_path.exists():
        # raw copy first: merely opening a damaged database lets SQLite discard its -wal file
        raw = _raw_copy(db_path, pre_restore_dir)
        try:
            live = Database(db_path)
            try:
                pre = create(live, upload_dir, pre_restore_dir)
            finally:
                live.close()
        except (RuntimeError, sqlite3.Error) as e:      # damaged live data must not block its own repair
            pre, pre_kind, pre_error = raw, "raw_copy", str(e)
        else:
            # the safety copy is read back before a single file of the live set moves: a backup that only
            # claims to hold the old data protects nothing, so a torn write refuses the restore (F2)
            try:
                hard, _soft = split_problems(quick_check(pre))
            except Exception as e:                      # noqa: BLE001 - an unreadable file is a problem, not a crash
                hard, _soft = [f"the safety copy cannot be read back: {e}"], []
            if hard:
                Path(pre).unlink(missing_ok=True)       # a damaged backup must not sit there looking usable
                raise RuntimeError("the safety copy of the current data does not verify, nothing restored"
                                   f" (the bytes as they were are kept in {raw}): " + "; ".join(hard[:3]))
            pre_kind = "verified_backup"
            shutil.rmtree(raw, ignore_errors=True)      # the verified backup replaces it
    bad = {attachment_source(p) for p in soft}
    # room for everything written below, checked before the first file (after the safety copy above, which
    # takes its own room): a full disk half way left thousands of files in TEMP and a failed restore (e9)
    db_bytes = int(info.get("db_bytes") or 0)
    arch_bytes = int((info.get("estock_archive") or {}).get("bytes") or 0)
    short = space_shortfall([(Path(tempfile.gettempdir()), db_bytes + up_bytes + arch_bytes),
                             (db_path.parent, db_bytes + arch_bytes), (upload_dir, up_new)])
    if short:
        raise RuntimeError(f"مفيش مساحة كفاية للاسترجاع: {short}. لم يُسترجع شيء"
                           + (f"؛ البيانات الحالية محفوظة في {pre}" if pre else ""))
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(archive) as z:
        # 1) the database is staged next to the live one and checked there; the live one is untouched so far
        src = Database(_extract_db(z, tmp))
        try:
            skip = {_member_of(dict(r)) for r in src.all("SELECT id, org_id, storage_path FROM source_files")
                    if r["id"] in bad}
        finally:
            src.close()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        staged = db_path.with_suffix(".restoring")
        staged.unlink(missing_ok=True)
        src = Database(Path(tmp) / "pharmacy.db")
        try:
            src.backup_to(staged)
        finally:
            src.close()
        restored = Database(staged)
        try:
            try:
                # the restored copy must be one this program can actually start on: the database updates it needs
                # are applied here, on the copy, so a backup written by another version (or one whose data fails
                # an update) is refused before the live data moves (Codex audit 2026-12-10, U3)
                restored.migrate()
            except Exception as e:      # noqa: BLE001 - any refusal is a refusal, nothing has moved yet
                raise RuntimeError("the restored database cannot start on this version of the program ("
                                   f"{e}) — nothing replaced; previous data kept in {pre}") from e
            problems = file_problems(restored) if accept_warnings else integrity_problems(restored)
            if problems:
                raise RuntimeError("restored database failed verification: " + "; ".join(problems)
                                   + f" — nothing replaced; previous data kept in {pre}")
            # sessions saved in the backup (taken before a logout or a password change) would sign in
            # again: everyone signs in anew after a restore (#324 X17)
            # the settings kept on the PC are not in the backup: the owner is told which ones differ (e-backup 5)
            todo = not_carried(info, Path(db_path).parent)
            with restored.transaction():
                restored.execute("UPDATE sessions SET revoked_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                                 " WHERE revoked_at IS NULL")
                if todo:
                    from . import notify
                    from .permissions import Context
                    bodies = _bodies(todo)
                    for o in restored.all("SELECT id FROM organizations"):
                        for i, text in enumerate(bodies, 1):
                            notify.emit(restored, Context(user_id="system", org_id=o["id"], branch_id=None),
                                        "restore_settings", "warning", "إعدادات الجهاز ما رجعتش مع النسخة، اضبطها تاني"
                                        + (f" ({i} من {len(bodies)})" if len(bodies) > 1 else ""), text)
            restored.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")    # into the file that is moved below
            missing = []
            for p in soft:
                row = restored.one("SELECT filename FROM source_files WHERE id=?", (attachment_source(p),))
                missing.append({"source_id": attachment_source(p), "filename": row["filename"] if row else None,
                                "problem": p})
        except BaseException:
            restored.close()
            staged.unlink(missing_ok=True)
            raise
        restored.close()
        for suffix in ("-wal", "-shm"):
            Path(str(staged) + suffix).unlink(missing_ok=True)
        # 2) attachments before the database: a copy that fails (locked file, full disk) leaves the live
        # database as it was, never a restored database without its files (#324 X16). A file that failed
        # its checksum is never installed, even when missing ones are allowed (#324 X15).
        installed: list[tuple[Path, Path | None]] = []      # what this restore put in the live folder
        try:
            for name in z.namelist():
                if name.startswith("uploads/") and ".." not in name.split("/") and name not in skip:
                    z.extract(name, tmp)
            up_src = Path(tmp) / "uploads"
            if up_src.exists():
                for f in up_src.rglob("*"):
                    if f.is_file():
                        target = upload_dir / f.relative_to(up_src)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        # files are named by their sha256: an identical one is left alone, and a new one
                        # arrives whole or not at all (a copy cut by a full disk never truncates a good file)
                        if target.is_file() and target.stat().st_size == f.stat().st_size \
                                and _sha256(target) == _sha256(f):
                            continue
                        saved = None
                        if target.is_file():     # other bytes under a live name: kept aside, put back on failure
                            saved = Path(tmp) / "replaced" / f.relative_to(up_src)
                            saved.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(target, saved)
                        part = target.with_name(target.name + ".part")
                        try:
                            shutil.copy2(f, part)
                            part.replace(target)
                        except BaseException:
                            part.unlink(missing_ok=True)
                            raise
                        installed.append((target, saved))
        except BaseException as e:
            staged.unlink(missing_ok=True)
            left = _undo_attachments(installed, upload_dir)
            if left:                             # a file that stayed behind is named, never hidden
                raise RuntimeError(_attachments_left_message(left)) from e
            raise
        # 3) the E-Stock history and the database change places together. Everything is staged first; the
        # moves are journaled, so a failure (or a power cut: finish_interrupted_restore at the next start)
        # leaves the original database with its own history, or the whole restored set, never a mix (#461).
        # A history the backup does not have is kept aside, renamed, never deleted.
        live_arch = db_path.parent / ESTOCK_ARCHIVE
        arch_part = live_arch.with_suffix(".part")
        try:
            arch_new = _extract_archive(z, tmp) if info.get("estock_archive") else None
            same = bool(arch_new and live_arch.exists() and _sha256(live_arch) == _sha256(arch_new))
            arch_part.unlink(missing_ok=True)
            if arch_new and not same:
                shutil.copy2(arch_new, arch_part)
        except BaseException as e:
            # the attachments were already installed above: a restore that stops here must take them back out,
            # or the live folder keeps files its database does not know (Codex audit 2026-12-10, U7 v2)
            arch_part.unlink(missing_ok=True)
            staged.unlink(missing_ok=True)
            left = _undo_attachments(installed, upload_dir)
            if left:
                raise RuntimeError(_attachments_left_message(left)) from e
            raise
        try:
            aside = None
            if live_arch.exists() and not same:
                stamp, n = f"estock-archive-replaced-{datetime.now():%Y%m%d-%H%M%S}", 1
                aside = live_arch.with_name(stamp + ".sqlite")
                while aside.exists():                       # never over an earlier kept history
                    aside = live_arch.with_name(f"{stamp}-{n}.sqlite")
                    n += 1
            side_mark = f"{OLD_SIDE}-{datetime.now():%Y%m%d-%H%M%S}"
            n = 1
            while any(Path(str(db_path) + suffix + side_mark).exists() for suffix in ("-wal", "-shm")):
                side_mark, n = f"{OLD_SIDE}-{datetime.now():%Y%m%d-%H%M%S}-{n}", n + 1
            journal = {"db": db_path.name, "staged": staged.name, "archive_aside": aside.name if aside else None,
                       "side_mark": side_mark,
                       "archive_new": arch_part.exists(),
                       "archive_readonly": bool(aside and not live_arch.stat().st_mode & 0o200)}
            _write_journal(db_path, journal)
        except BaseException as e:                      # nothing moved yet: only the staged files go
            for f in (arch_part, staged, db_path.parent / (RESTORE_JOURNAL + ".part")):
                f.unlink(missing_ok=True)
            left = _undo_attachments(installed, upload_dir)   # the invoice files went in before this step (U7 v2)
            if left:
                raise RuntimeError(_attachments_left_message(left)) from e
            raise
        try:
            if aside:
                live_arch.chmod(0o644)
                live_arch.replace(aside)
            if arch_part.exists():
                arch_part.replace(live_arch)
                live_arch.chmod(0o444)
            for suffix in ("-wal", "-shm"):             # the old database's own side files, out of SQLite's sight
                side = Path(str(db_path) + suffix)
                if side.exists():
                    side.replace(Path(str(side) + side_mark))
            staged.replace(db_path)
        except BaseException as e:
            _undo_restore(db_path, journal)
            # the live database is the old one again, so the backup's invoice files must go too: a folder that no
            # longer matches its database is worse than a restore that plainly failed (Codex audit 2026-12-10, U7)
            left = _undo_attachments(installed, upload_dir)
            if left:
                raise RuntimeError(_attachments_left_message(left)) from e
            raise
        _restore_done(db_path, journal)
    return {"pre_restore_backup": str(pre) if pre else None, "pre_restore_kind": pre_kind,
            "pre_restore_error": pre_error, "missing_attachments": missing, "manifest": info,
            "not_carried": todo}


def quick_check(archive: Path) -> list[str]:
    """Check ZIP CRCs, snapshot checksum and registered originals after writing."""
    try:
        return _quick_check(archive)
    except (zipfile.BadZipFile, EOFError, json.JSONDecodeError, KeyError, lzma.LZMAError) as e:
        return [f"{UNREADABLE}: {type(e).__name__}"]


def _quick_check(archive: Path) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(archive) as z:
        bad = z.testzip()
        if bad:
            return [f"corrupt member in zip: {bad}"]
        manifest = json.loads(z.read("manifest.json"))
        snap = _extract_db(z, tmp)
        if _sha256(snap) != manifest.get("db_sha256"):
            return ["database checksum does not match the manifest"]
        arch = _archive_problems(z, manifest, tmp)
        if arch:
            return arch
        db = Database(snap)
        try:
            return _attachment_problems(db, z)
        except sqlite3.DatabaseError as e:
            return [f"database unreadable: {e}"]
        finally:
            db.close()
