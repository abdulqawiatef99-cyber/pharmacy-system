"""Where this PC keeps its backups (owner 15/12/2026: nothing of the program's on C, Windows is reinstalled by
formatting C; the backups go on D).

The folder is chosen on the backup screen and kept in a small file in the data folder (`backup_location.json`),
not in the database: it belongs to this PC (another PC restoring a backup may have no D:), and a restore must not
roll it back. `config.Settings.backup_path` reads it on every use, so every user of the backups folder (the
automatic and manual backups, the backup before a smart update, the list on the screen, retention, the free-space
check, the copy to the flash drive, the device-settings and raw-copy scans) follows the new folder at once, with no
restart. PHARM_BACKUP_DIR, when set, still wins over the choice.

Changing the folder never deletes anything: every file in the current folder is copied to the new one, each copy is
read back and compared by sha256, and the switch happens only when every copy matched. The old files stay where
they were; the screen says how many there are, how big, and where, so the owner can remove them himself.
"""
from __future__ import annotations

import json
import ntpath
import os
import re
import secrets
import shutil
from datetime import datetime
from pathlib import Path

FILE = "backup_location.json"
SKIP_SUFFIXES = (".part", ".tmp")            # a half-written file is not a backup; never copied
MARGIN = 256 * 1024 ** 2                     # left free on the new disk after the copy
PROGRAM_ROOT = Path(__file__).resolve().parents[2]
# The program's own files in a backups folder: only these are copied and counted (a folder the owner also keeps
# other files in, or a drive root, never gets those copied or scanned). Files: every backup, the plain copy before a
# database update, the E-Stock history copies, the launcher's restore files. Folders: the copies before a restore,
# the damaged database a restore set aside, and the copies the fresh-start tool kept (Codex P2 on #821).
OWN_FILES = re.compile(r"^(pharmacy-backup-.*\.zip|pre-migrate-UNVERIFIED-.*\.db|estock-archive-.*\.sqlite"
                       r"|restored-.*\.zip|restore-FAILED-.*\.zip|restore-applied-.*\.zip)$")
OWN_DIRS = re.compile(r"^(pre-restore|RAW-damaged-database-.*|fresh-start-.*)$")   # fresh-start: the launch-night tool


def default_dir(data_dir: Path) -> Path:
    """The folder the program always used: next to the data folder (installed: %LOCALAPPDATA%\\PharmacyPlatform)."""
    return Path(data_dir).parent / "backups"


def read(data_dir: Path) -> dict:
    try:
        raw = json.loads((Path(data_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def chosen(data_dir: Path) -> Path | None:
    """The folder chosen on the screen, or None (not chosen, or the file is unreadable or edited by hand into
    something that is not a full local path: then the old default is used, never the current folder)."""
    d = read(data_dir).get("folder")
    if not isinstance(d, str) or not d.strip():
        return None
    p = Path(d.strip())
    if not p.is_absolute() or d.strip().startswith(("\\\\", "//")):
        return None
    return p


def resolve(data_dir: Path, env_dir: Path | None, fallback: Path | None = None) -> Path:
    """PHARM_BACKUP_DIR first, then the folder chosen on the screen, then `fallback` (default: next to the data)."""
    if env_dir:
        return Path(env_dir)
    return chosen(data_dir) or (Path(fallback) if fallback else default_dir(data_dir))


def _inside(a: Path, b: Path) -> bool:
    """a is b or inside b (both resolved)."""
    try:
        a.relative_to(b)
        return True
    except ValueError:
        return False


def _drive_type(p: Path) -> int | None:
    """Windows' drive type for the folder's drive (4 = network), None elsewhere or when unknown."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        root = os.path.splitdrive(str(p))[0] + "\\"
        return int(ctypes.windll.kernel32.GetDriveTypeW(root))
    except Exception:
        return None


def _existing(p: Path) -> Path:
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def disk_present(p: Path) -> bool:
    """The folder's drive is there (D: may be unplugged or have another letter after a change of disks)."""
    return Path(Path(p).anchor or "/").exists()


def same_disk(a: Path, b: Path) -> bool | None:
    """Are the two folders on one disk? None when it cannot be told."""
    try:
        return _existing(Path(a)).stat().st_dev == _existing(Path(b)).stat().st_dev
    except OSError:
        return None


CLOUD_ENV = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
# The folder names the sync clients use on Windows. A part of the path that is exactly one of these is a sync
# folder; the prefixes cover the folders the clients name after themselves («OneDrive - Pharmacy», «MEGAsync»).
CLOUD_NAMES = ("onedrive", "dropbox", "google drive", "googledrive", "my drive", "shared drives",
               "icloud drive", "iclouddrive", "mega", "pcloud", "nextcloud", "box", "box sync", "syncthing")
CLOUD_PREFIXES = ("onedrive", "megasync", "pcloud", "nextcloud", "syncthing")


def _name_synced(path) -> bool:
    """One part of the path is a known sync client's folder (a longer name like «DropboxNotes» is not). Split on
    both separators, so a Windows path or a UNC target is read the same way on any machine."""
    for part in re.split(r"[\\/]+", str(path)):
        low = part.strip().casefold()
        if low in CLOUD_NAMES or any(low.startswith(x) for x in CLOUD_PREFIXES):
            return True
    return False


def _drive_target(p: Path) -> str | None:
    """The network path a mapped drive letter points at (Windows' WNetGetConnection), or None. A letter says
    nothing about what it leads to: Z: mapped to a share holding a Dropbox folder looks like a plain local disk
    to resolve(), so the target is looked up (review 848 P2-1). Only network mappings can be looked up this way;
    a letter mapped to a local path cannot, and stays unchecked."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        drive = os.path.splitdrive(str(p))[0]
        if not drive:
            return None
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(len(buf))
        if ctypes.windll.mpr.WNetGetConnectionW(ctypes.c_wchar_p(drive), buf, ctypes.byref(size)) != 0:
            return None
        return buf.value or None
    except Exception:
        return None


def drive_unchecked(p: Path) -> bool:
    """True when the folder is on a mapped network drive whose target Windows would not tell us, so the folder was
    not checked at all (review 848 v2, P2-2). A plain local disk is not this case: there is nothing to resolve, and
    the path itself was checked."""
    try:
        if os.name != "nt":
            return False
        if not ntpath.splitdrive(str(p))[0]:
            return False
        if _drive_type(p) != 4:              # DRIVE_REMOTE: a letter mapped to a share, the only case worth a lookup
            return False
        return _drive_target(p) is None
    except Exception:
        return False


def cloud_synced(path: Path, env=None) -> bool:
    """A folder that a known sync program copies to the internet: OneDrive (and the folders Windows 10/11 quietly
    move into it), Dropbox, Google Drive including its «Shared drives», iCloud Drive, Mega/MEGAsync, pCloud,
    Nextcloud, Box and Syncthing, plus a mapped drive letter whose network target is one of those. Every backup
    holds customers' and patients' names and numbers and the password and PIN hashes, and the owner's rule is that
    real data never leaves the pharmacy's PC (full review 15/12, ops P2-3).

    Known clients only: a client with no entry here is not recognised, and the screen says so (the line under the
    off-device field, and drive_unchecked() for a mapped letter Windows would not resolve). health() names a folder
    it does recognise instead of blocking an old one."""
    env = os.environ if env is None else env
    p = Path(path)
    for k in CLOUD_ENV:
        root = str(env.get(k) or "").strip()
        if root:
            try:
                if _inside(p, Path(root)):
                    return True
            except (OSError, ValueError):
                pass
    if _name_synced(p):
        return True
    target = _drive_target(p)
    return bool(target) and _name_synced(Path(target))


def validate(text: str, *, data_dir: Path, current: Path, offsite: str | None) -> Path:
    """The folder the owner typed, checked like the flash-drive folder, plus: not the data folder, not the
    flash-drive folder, not inside the program, and actually writable (a test file is written and removed).
    Made when missing. Raises ValidationFailed with an Arabic message."""
    from .errors import ValidationFailed
    d = str(text or "").strip()
    if not d:
        raise ValidationFailed("اكتب مكان النسخ كاملًا، مثلًا D:\\PharmacyBackups")
    if d.startswith(("\\\\", "//")):
        raise ValidationFailed("مسار شبكة (\\\\server\\share) مرفوض لمكان النسخ؛ اختر قرصًا على الجهاز نفسه زي D:")
    p = Path(d)
    if not p.is_absolute():
        raise ValidationFailed("اكتب المسار كاملًا، مثلًا D:\\PharmacyBackups")
    if _drive_type(p) == 4:
        raise ValidationFailed("القرص ده قرص شبكة؛ اختر قرصًا على الجهاز نفسه زي D:")
    target, data = p.resolve(), Path(data_dir).resolve()
    if str(target).startswith(("\\\\", "//")) or _drive_type(target) == 4:
        # a junction or a link on D: that leads to another machine's share
        raise ValidationFailed("الفولدر ده بيوصل لجهاز تاني على الشبكة؛ اختر فولدر على قرص الجهاز نفسه زي D:")
    if target.parent == target:
        raise ValidationFailed("اختر فولدر جوه القرص مش القرص كله، مثلًا D:\\PharmacyBackups")
    cur = Path(current).resolve()
    # the folder already in use, and the default folder next to the data, are never refused for syncing: saving the
    # same place again must keep working, and if Windows moved «Documents» into OneDrive the default is the only way
    # back — refusing it traps the owner with no way to save. health() names either one on the screen instead
    # (review 848 P1-2 and P2).
    default = default_dir(data_dir).resolve()
    if target not in (cur, default) and (cloud_synced(p) or cloud_synced(target)):
        from .messages import msg
        raise ValidationFailed(msg("backup.cloud_folder"), code="backup_cloud_folder")
    if _inside(target, data) or _inside(data, target):
        raise ValidationFailed("ده فولدر بيانات البرنامج أو فيه؛ اختر فولدر تاني للنسخ زي D:\\PharmacyBackups")
    if offsite:
        off = Path(offsite).resolve()
        if _inside(target, off) or _inside(off, target):
            raise ValidationFailed("ده فولدر النسخة اللي بره الجهاز (الفلاشة)؛ مكان النسخ على الجهاز لازم يكون غيره")
    if _inside(target, PROGRAM_ROOT):
        raise ValidationFailed("ده جوه فولدر البرنامج نفسه؛ اختر فولدر تاني للنسخ زي D:\\PharmacyBackups")
    if target != cur and (_inside(target, cur) or _inside(cur, target)):
        raise ValidationFailed("الفولدر الجديد جوه فولدر النسخ الحالي أو العكس؛ اختر فولدر منفصل")
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".pharmacy-write-test-{secrets.token_hex(4)}"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as e:
        raise ValidationFailed(f"مش قادر أكتب في الفولدر ده ({e.__class__.__name__})؛ اختر فولدر تاني أو قرص تاني")
    return target


class Unreadable(OSError):
    """The backups folder (or a part of it) could not be listed: a move must not treat it as empty."""


def files_in(folder: Path, *, strict: bool = False) -> list[Path]:
    """The program's own finished files in the folder (backups, pre-restore copies, raw copies), never a .part
    file and never anything else the folder holds: only the top level and the program's own sub-folders are read.
    strict: a folder or sub-folder that exists but cannot be read raises Unreadable instead of being skipped, so a
    move never switches with backups left behind unseen (Codex P2 on #821)."""
    folder = Path(folder)
    out: list[Path] = []

    def fail(e):
        if strict:
            raise Unreadable(str(e))
    try:
        entries = list(folder.iterdir()) if folder.exists() else []
    except OSError as e:
        fail(e)
        return []
    for e in entries:
        try:
            if e.is_symlink():
                continue
            if e.is_file() and OWN_FILES.match(e.name):
                out.append(e)
            elif e.is_dir() and OWN_DIRS.match(e.name):
                out += [f for f in e.rglob("*") if f.is_file() and not f.is_symlink()
                        and not f.name.endswith(SKIP_SUFFIXES)]
                if strict:
                    for d in [e, *(x for x in e.rglob("*") if x.is_dir())]:
                        list(d.iterdir())           # rglob skips a folder it cannot open: open each one here
        except OSError as err:
            fail(err)
            continue
    return sorted(out)


def usage(folder: Path) -> dict:
    files = files_in(folder)
    total = 0
    for f in files:
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return {"folder": str(folder), "count": len(files), "bytes": total}


def copy_all(src: Path, dst: Path, sha256) -> dict:
    """Copy every file of `src` into `dst` (same sub-folders), each read back and compared by sha256.
    A file already in `dst` with the same bytes counts as copied; one with other bytes stops everything (nothing
    is overwritten). Raises ValidationFailed (Arabic) on the first problem: the caller then does not switch."""
    from .errors import ValidationFailed
    src, dst = Path(src), Path(dst)
    try:
        files = files_in(src, strict=True)
    except Unreadable as e:
        raise ValidationFailed(f"مش قادر أقرا فولدر النسخ الحالي كله ({e.__class__.__name__})؛ لم يتغير شيء، "
                               "عشان مفيش نسخة تفضل وراك من غير ما تتنسخ")
    todo, already = [], 0
    for f in files:
        out = dst / f.relative_to(src)
        if out.exists():
            if out.is_file() and out.stat().st_size == f.stat().st_size and sha256(out) == sha256(f):
                already += 1
                continue
            raise ValidationFailed(f"في الفولدر الجديد ملف بنفس اسم نسخة موجودة ومحتواه مختلف ({f.name})؛ "
                                   "لم يتغير شيء. اختر فولدر فاضي")
        todo.append((f, out))
    need = sum(f.stat().st_size for f, _ in todo)
    try:
        free = shutil.disk_usage(dst).free
    except OSError:
        free = None
    if free is not None and free < need + MARGIN:
        mb = 1024 ** 2
        raise ValidationFailed(f"المساحة الفاضية في الفولدر الجديد {free // mb:,} ميجا والنسخ محتاجة حوالي "
                               f"{(need + MARGIN) // mb:,} ميجا؛ لم يتغير شيء")
    copied, nbytes = 0, 0
    for f, out in todo:
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        try:
            shutil.copy2(f, part)                     # keeps the file's time: the list on the screen sorts by it
            if sha256(part) != sha256(f):
                raise ValidationFailed(f"النسخة الجديدة من {f.name} مش مطابقة للأصل؛ لم يتغير شيء. جرّب قرص تاني")
            part.replace(out)
        except OSError as e:
            raise ValidationFailed(f"نسخ {f.name} للفولدر الجديد فشل ({e.__class__.__name__})؛ لم يتغير شيء")
        finally:
            part.unlink(missing_ok=True)
        copied += 1
        nbytes += out.stat().st_size
    return {"copied": copied, "already": already, "bytes": nbytes, "files": len(files)}


def save(data_dir: Path, folder: Path, previous: Path) -> dict:
    """Write the choice (atomic replace). `previous` folders are remembered so the screen can keep saying that
    old backups are still there; the current folder is never in that list."""
    old = read(data_dir)
    prev = [p for p in old.get("previous", []) if isinstance(p, str)] if isinstance(old.get("previous"), list) else []
    if str(previous) not in prev:
        prev.append(str(previous))
    prev = [p for p in prev if Path(p).resolve() != Path(folder).resolve()][-10:]
    data = {"folder": str(folder), "set_at": datetime.now().isoformat(timespec="seconds"), "previous": prev}
    path = Path(data_dir) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return data


def old_folders(data_dir: Path, current: Path) -> list[dict]:
    """The folders backups were kept in before, that still hold files: count, size and place for the screen."""
    out = []
    cur = Path(current).resolve()
    for p in read(data_dir).get("previous", []) or []:
        if not isinstance(p, str) or Path(p).resolve() == cur:
            continue
        u = usage(Path(p))
        if u["count"]:
            out.append(u)
    return out
