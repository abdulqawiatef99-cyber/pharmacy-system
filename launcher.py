"""Desktop launcher (no black window): run with pythonw.exe from the installed folder.

- Data lives outside the program folder: %LOCALAPPDATA%\\PharmacyPlatform (data\\, backups\\, logs\\),
  so installing a new version or updating can never touch it.
- One instance only: if the program is already running, just open the browser.
- The server runs as a child process; exit code 75 means "restart me" (after an in-app update).
"""
from __future__ import annotations

import hashlib
import os
import json
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_bootstrap as releases

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("PHARM_PORT", "8000"))
URL = f"http://127.0.0.1:{PORT}/"
RESTART = 75


def home() -> Path:
    base = os.environ.get("PHARM_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "PharmacyPlatform"
    return Path.home() / ".local" / "share" / "pharmacy-platform"


def lan_enabled(h: Path) -> bool:
    """The owner turns on "mobiles on the pharmacy Wi-Fi" from the program page (data\\network.json)."""
    import json
    try:
        return bool(json.loads((h / "data" / "network.json").read_text(encoding="utf-8")).get("lan"))
    except (OSError, ValueError):
        return False


def running() -> bool:
    try:
        with urllib.request.urlopen(URL + "api/health", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def app_browser(env=os.environ, exists=os.path.exists) -> str | None:
    """U3-4: Edge (always on Windows 10/11) or Chrome, to open the program in its own window (no tabs, no address
    bar, the program's own icon from its manifest). None = use the default browser as before."""
    if os.name != "nt" or env.get("PHARM_APP_WINDOW") == "0":
        return None
    roots = [env.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA") if env.get(k)]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for root in roots:
            exe = os.path.join(root, rel)
            if exists(exe):
                return exe
    return None


def app_command(exe: str, url: str, profile: Path) -> list[str]:
    """One window of its own: --app (no tabs: Ctrl+Tab and F11 reach the program, F11 is full screen), a profile of
    its own so a second click goes to the same browser process and the pharmacy's normal browsing is untouched."""
    return [exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate"]


def open_program(url: str = None) -> None:
    url = url or URL
    exe = app_browser()
    if exe:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(app_command(exe, url, home() / "app-window"), close_fds=True, creationflags=flags,
                             cwd=str(home()))       # never the program folder: uninstall can remove it
            return
        except OSError:
            pass                                   # the browser could not start: the default browser instead
    webbrowser.open(url)


def open_when_ready(timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if running():
            open_program(URL)
            return
        time.sleep(0.5)


def healthy_boot(boot_id: str) -> bool:
    try:
        with urllib.request.urlopen(URL + "api/health", timeout=2) as response:
            value = json.loads(response.read())
            return response.status == 200 and value.get("ok") is True and value.get("boot_id") == boot_id
    except (OSError, ValueError, AttributeError):
        return False


def candidate_ready(process, boot_id: str, timeout: float = 60) -> bool:
    """Startup smoke check only, not clinical or financial acceptance."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if process.poll() is not None:
            return False
        if healthy_boot(boot_id):
            return process.poll() is None
        time.sleep(0.25)
    return False


def notify(h: Path, text: str) -> None:
    """M-020: the launcher runs with pythonw (no console), so a start that cannot finish used to end with nothing on
    the screen. Say it in a message box (windowless Windows run) or on stderr (console run); never raise."""
    full = f"{text}\n\nالتفاصيل في: {h / 'logs'}"
    try:
        if os.name == "nt" and sys.stdout is None:          # pythonw: no console to print to
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, full, "برنامج الصيدلية", 0x10)     # MB_ICONERROR
        elif sys.stderr is not None:
            print(full, file=sys.stderr)
    except Exception:
        pass


MSG_UPDATE = "البرنامج لم يفتح: تعذّر إكمال التحديث السابق. ستُعاد المحاولة تلقائياً في المرة القادمة. بياناتك سليمة."
MSG_ROLLBACK = "البرنامج لم يفتح: تعذّر الرجوع إلى النسخة السابقة بعد فشل التحديث. ستُعاد المحاولة في المرة القادمة. بياناتك سليمة."
MSG_DAMAGED = "البرنامج لم يفتح: ملفات النسخة المثبتة تالفة أو محذوفة (ربما بسبب برنامج الحماية). بياناتك سليمة. اتصل بالدعم أو أعد تثبيت البرنامج."
MSG_SERVER = "البرنامج توقف ولم يفتح (رمز الخطأ {code}). قد يكون برنامج آخر يستخدم نفس المنفذ. أعد تشغيل الكمبيوتر أو اتصل بالدعم."


def _log_update(h: Path, text: str) -> None:
    with open(h / "logs" / "update.log", "a", encoding="utf-8") as log:
        log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def _selected_program(code_home: Path) -> Path:
    if (ROOT / "build_info.json").is_file():
        return releases.verified_program(ROOT, code_home)
    return releases.current_root(ROOT, code_home)


def settle(code_home: Path, h: Path, env: dict, flags: int, attempts: int = 3) -> bool:
    """Smart update (docs/SMART_UPDATE.md): finish or undo a swap left by a power cut, run a prepared apply once
    if the program asked for it, swap the checked copy in. Nothing here migrates. False = do not start."""
    for attempt in range(attempts):
        try:
            releases.resume_journal(code_home)
            if (code_home / "apply-go.json").exists():
                releases.run_apply(code_home, _selected_program(code_home), env, h / "logs", flags)
                releases.resume_journal(code_home)
            if releases.settled(code_home):
                return True
            error = "journal not settled"
        except (releases.ReleaseError, OSError) as exc:
            error = str(exc)
        (code_home / "apply-go.json").unlink(missing_ok=True)
        _log_update(h, f"Update journal could not be completed (attempt {attempt + 1}): {error}")
        time.sleep(2 * (attempt + 1))        # a Windows file lock (antivirus) usually clears in seconds
    _log_update(h, "Program not started; it retries on the next start. Data and the previous copy are kept.")
    return False


def recover(code_home: Path, h: Path, selected_id, attempts: int = 3) -> bool:
    for attempt in range(attempts):
        try:
            releases.recover_failed_start(code_home, selected_id)
            return True
        except (releases.ReleaseError, OSError) as exc:
            _log_update(h, f"Rollback could not be completed (attempt {attempt + 1}): {exc}")
            time.sleep(2 * (attempt + 1))
    _log_update(h, "Program not started; the rollback is retried on the next start.")
    return False


RESTORE_FAILED = "restore_failed.json"
RESTORE_REFUSED_PREFIX = "RESTORE REFUSED:"      # the prefix app/core/backup.restore_reason_ar strips
MSG_RESTORE_NOT_RUN = "تعذّر تشغيل الاسترجاع (ربما برنامج الحماية أو ملف ناقص). لم يتغيّر شيء في بياناتك."
MSG_RESTORE_FILES = "الاسترجاع اترفض ومفيش شيء اتغير في بياناتك، لكن تعذّر نقل ملف الاسترجاع (المجلد للقراءة فقط أو مقفول). الملف باقٍ مكانه. التفاصيل في logs/restore.log."
MSG_RESTORE_REFUSED_NO_MARKER = "الاسترجاع اترفض ومفيش شيء اتغير في بياناتك. الملف اتحفظ باسم restore-FAILED في مجلد backups، لكن تعذّر حفظ السبب لعرضه في الشاشة. السبب في logs/restore.log."
MSG_RESTORE_BLOCKED_REASON = ("ملف الاسترجاع ده اتعالج قبل كده وفضل مكانه، فلم يتم تشغيله تاني عشان ما يمسحش شغلك الجديد. "
                              "تقدر تنقل الملف أو تغيّر اسمه أو تحذفه، أو (لو الشاشة دي لسه ظاهرة) تختاره تاني من هنا وتأكّد.")
MSG_RESTORE_BLOCKED = ("ملف الاسترجاع ده اتعالج قبل كده وفضل مكانه، فلم يتم تشغيله تاني عشان ما يمسحش شغلك الجديد. "
                       "بياناتك زي ما هي. تقدر تنقل الملف أو تغيّر اسمه أو تحذفه، "
                       "أو لو شاشة «استرجع بياناتي» لسه ظاهرة اختاره تاني منها وأكّد. الملف:\n\n{path}")
MSG_RESTORE_SET_ASIDE_REASON = "ملف الاسترجاع اتحط على جنب عشان ما يتكررش، وبياناتك زي ما هي."
MSG_RESTORE_SET_ASIDE = ("الاسترجاع لم يتم، وملف الاسترجاع اتحط على جنب (مفيش حاجة اتحذفت) عشان ما يتكررش. "
                         "بياناتك زي ما هي. لو عايز تسترجع الملف ده، ولو شاشة «استرجع بياناتي» لسه ظاهرة، اختاره تاني منها وأكّد. "
                         "الملف:\n\n{path}")
MSG_RESTORE_HOLD = ("البرنامج لم يفتح عشان ملف الاسترجاع مش مضمون إنه ميتكررش: تعذّر نقله أو تسجيله أو قراءة سجله. "
                    "لو اتفتح البرنامج ممكن يتكرر الاسترجاع فوق شغلك. انقل الملف أو غيّر اسمه (من غير ما تحذفه) "
                    "وبعدها افتح البرنامج. الملف:\n\n{path}")
MSG_RESTORE_APPLIED_NOT_ARCHIVED = ("تم الاسترجاع وبياناتك اتبدلت بالنسخة المسترجعة، لكن تعذّر حفظ ملف الاسترجاع في مجلد backups، "
                                    "فاتحفظ باسم جديد في مجلد data ومش هيتكرر الاسترجاع. الملف:\n\n{path}")
MSG_RESTORE_APPLIED_FILE_STUCK = ("تم الاسترجاع وبياناتك اتبدلت بالنسخة المسترجعة، لكن ملف الاسترجاع لسه مكانه وتعذّر نقله. "
                                  "الاسترجاع مش هيتكرر لوحده: البرنامج سجّل إن الملف ده اتعالج وهيرفض يشغّله تاني، "
                                  "وهيظهر لك تنبيه عند كل تشغيل لحد ما تنقل الملف أو تغيّر اسمه (مش لازم تحذفه). "
                                  "تقدر تعمل كده والبرنامج شغال لأن الملف بيتقرأ وقت التشغيل بس. الملف:\n\n{path}")
RESTORE_ACCEPTED = "pending_restore.accept_warnings.json"      # same name as app/core/backup.RESTORE_ACCEPTED


def _accepted_by_owner(pending: Path, marker: Path) -> bool:
    """The first-run screen writes this only after the owner read a backup's warnings (a stock difference) and
    confirmed. It holds the sha256 of the file he confirmed, so a different file put in its place afterwards
    cannot ride on that confirmation: the marker then does not apply and the restore is refused as before."""
    try:
        want = str(json.loads(marker.read_text(encoding="utf-8")).get("sha256") or "")
        if len(want) != 64:
            return False
        h = hashlib.sha256()
        with open(pending, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest() == want
    except (OSError, ValueError, AttributeError):
        return False


RESTORE_LEDGER = "restore_ledger.json"
RESTORE_HOLD = "hold"         # run_pending_restore result: the start must not go on (see _main)


def _file_sha256(path: Path) -> str | None:
    try:
        d = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                d.update(chunk)
        return d.hexdigest()
    except OSError:
        return None


def _ledger_files(h: Path) -> list[Path]:
    return [h / "data" / RESTORE_LEDGER, h / "logs" / RESTORE_LEDGER]      # a second copy if data\\ is read-only


def _ledger_parse(f: Path):
    """The sha256s in one ledger copy; None when the copy exists but cannot be trusted; "missing" when absent."""
    try:
        text = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):                 # ValueError includes UnicodeDecodeError: bad bytes are "unreadable"
        return None
    try:
        shas = json.loads(text)["sha256"]
        # a list of 64-character hex strings and nothing else: any other shape is not a ledger (F1)
        if not isinstance(shas, list) or not all(
                isinstance(x, str) and len(x) == 64 and set(x) <= set("0123456789abcdef") for x in shas):
            raise ValueError("not a ledger")
        return set(shas)
    except (ValueError, KeyError, TypeError):
        return None


def _ledger_read(h: Path) -> tuple[set[str], bool]:
    """(handled sha256s, unreadable). The sha256 of restore files that were already handled (refused or applied)
    and are still sitting under the name pending_restore.zip because they could not be moved. Content, not name
    or time: a different file put in its place is a new request and runs.
    A copy that exists but cannot be read or parsed (a crash cut the write, antivirus holds it, bytes that are not
    text) makes the answer "unreadable": a ledger that cannot be read is not a ledger that says nothing is
    blocked (F1)."""
    seen: set[str] = set()
    bad = False
    for f in _ledger_files(h):
        got = _ledger_parse(f)
        if got == "missing":
            continue
        if got is None:
            bad = True
        else:
            seen.update(got)
    return seen, bad


def _keep_corrupt_ledgers(h: Path) -> bool:
    """Before a ledger is cleared, keep a copy of every copy that could not be trusted: nothing is lost, nothing is
    deleted. False when a copy could not be kept (the ledger is then left as it is)."""
    for f in _ledger_files(h):
        if _ledger_parse(f) is None:
            try:
                shutil.copy2(f, f.with_name(f"{f.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"))
            except OSError:
                return False
    return True


def _atomic_write(path: Path, text: str) -> None:
    """Temp file in the same folder, then os.replace: a crash leaves the old content or the new one, never half."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _ledger_write(h: Path, shas: set[str]) -> bool:
    """True when at least one copy was written (atomically). Overwrites, never deletes a restore file."""
    ok = False
    for f in _ledger_files(h):
        try:
            _atomic_write(f, json.dumps({"sha256": sorted(shas)}))
            ok = True
        except OSError:
            pass
    return ok


def _pending_state(path: Path) -> str:
    """"absent" only when the system says so for certain (file not found). Any other error (a deny ACL, an
    antivirus handle) is "unknown": pathlib's exists() turns those into False, and that wiped the ledger (F2)."""
    try:
        os.stat(path)
        return "present"
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unknown"


def _consume_acceptance(marker: Path, sha: str | None) -> bool:
    """Make the owner's one-time confirmation unusable BEFORE the restore runs. Remove it; if it cannot be removed,
    overwrite it with a record that confirms nothing; True only when the marker no longer confirms this file."""
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        marker.stat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    try:
        marker.write_text(json.dumps({"consumed": sha}), encoding="utf-8")
    except OSError:
        return False
    return not _accepted_by_owner(marker.with_name("pending_restore.zip"), marker)


def run_pending_restore(program: Path, h: Path, env: dict, flags: int) -> bool | None:
    """A restore asked from the first-run screen. A refused restore used to be renamed "restored-..." and the
    program opened on the empty setup screen with the reason only in logs/restore.log (review e-backup 2): now
    the file is kept as "restore-FAILED-..." and the reason is left for the first-run screen to show."""
    pending = h / "data" / "pending_restore.zip"
    state = _pending_state(pending)
    if state == "absent":
        handled, bad = _ledger_read(h)
        if handled or bad:
            if bad and not _keep_corrupt_ledgers(h):
                return None                       # a copy that cannot be kept is not overwritten
            _ledger_write(h, set())               # the file is certainly gone: forget it (the same bytes again are a new request)
        return None
    if state == "unknown":
        # cannot tell whether the file is there: keep the ledger, run nothing, say so, and do not open (F2)
        try:
            (h / "logs").mkdir(parents=True, exist_ok=True)
            with open(h / "logs" / "restore.log", "a", encoding="utf-8") as log:
                log.write("pending_restore.zip could not be checked; nothing was run and the ledger was kept.\n")
        except OSError:
            pass
        notify(h, MSG_RESTORE_HOLD.format(path=pending))
        return RESTORE_HOLD
    (h / "logs").mkdir(parents=True, exist_ok=True)
    (h / "backups").mkdir(parents=True, exist_ok=True)

    def log_line(text: str) -> None:
        try:
            with open(h / "logs" / "restore.log", "a", encoding="utf-8") as log:
                log.write(text if text.endswith("\n") else text + "\n")
        except OSError:
            pass                                # a log that cannot be written must not stop the start

    marker = h / "data" / RESTORE_ACCEPTED
    sha = _file_sha256(pending)
    handled, ledger_bad = _ledger_read(h)
    accepted = _accepted_by_owner(pending, marker)
    if sha is not None and sha in handled and not accepted:
        # This very file was already refused (or applied) and could not be moved away. Running it again could
        # overwrite what was entered since, so it is not executed. Nothing is deleted or moved here. It runs again
        # only after the owner's fresh confirmation (sha-bound, written by the first-run screen for every
        # accepted upload), or once the file is moved, renamed or deleted by the owner.
        log_line("pending_restore.zip was already handled and is still in place; it was NOT run again.")
        try:                                    # what the first-run screen shows, so the route out survives a dismissed box
            (h / "data" / RESTORE_FAILED).write_text(json.dumps(
                {"at": time.strftime('%Y%m%d-%H%M%S'), "file": pending.name, "code": None,
                 "reason": f"{RESTORE_REFUSED_PREFIX} {MSG_RESTORE_BLOCKED_REASON}"}, ensure_ascii=False),
                encoding="utf-8")
        except OSError as exc:
            log_line(f"The first-run notice could not be written: {exc}")
        notify(h, MSG_RESTORE_BLOCKED.format(path=pending))
        return False
    if not accepted and (sha is None or ledger_bad):
        # not in any readable ledger copy, and we cannot know it was not handled before: it does not run
        why = "its content could not be read" if sha is None else "the ledger could not be read"
        log_line(f"pending_restore.zip was NOT run: {why}.")
        notify(h, MSG_RESTORE_HOLD.format(path=pending))
        return RESTORE_HOLD
    if accepted and not _consume_acceptance(marker, sha):
        # manage.py never reads this marker, it only passes --accept-warnings; a marker that stays after the run
        # would let the same file run again at the next start, over the work entered since. So: no run, no open.
        log_line(f"pending_restore.zip was NOT run: the owner's confirmation {RESTORE_ACCEPTED} could not be consumed.")
        notify(h, MSG_RESTORE_HOLD.format(path=pending))
        return RESTORE_HOLD
    # F4: record the file BEFORE the restore runs, so a crash anywhere after this point (the child finished, the
    # move, the record) can never leave a handled file unrecorded. If it cannot be recorded, nothing runs: a
    # restore that cannot be kept from repeating does not start. Cost: after a crash mid-restore the same file
    # needs one more confirmation (the notice says how).
    recorded = sha is not None and _ledger_write(h, handled | {sha})
    if not recorded:
        log_line("pending_restore.zip could not be recorded first (#265); trying to set it aside.")
        aside = pending.with_name("pending_restore.blocked.zip")
        n = 0
        aside_state = _pending_state(aside)
        while aside_state == "present":                # never overwrite an earlier set-aside file, even one from this second
            n += 1
            aside = pending.with_name(f"pending_restore.blocked-{time.strftime('%Y%m%d-%H%M%S')}-{n}.zip")
            aside_state = _pending_state(aside)
        if aside_state != "absent":                    # a name we cannot read is never touched: hold, do not spin
            log_line(f"pending_restore.zip was NOT run: the name {aside.name} could not be checked.")
            notify(h, MSG_RESTORE_HOLD.format(path=pending))
            return RESTORE_HOLD
        try:
            pending.replace(aside)                      # the same move the notice asks for by hand: nothing can repeat
        except OSError as exc:
            log_line(f"pending_restore.zip could not be set aside either: {exc}")
            notify(h, MSG_RESTORE_HOLD.format(path=pending))
            return RESTORE_HOLD
        log_line(f"The restore did NOT run; the file was set aside as {aside.name}.")
        try:                                    # what the first-run screen shows, so a dismissed box is not a lost message
            (h / "data" / RESTORE_FAILED).write_text(json.dumps(
                {"at": time.strftime('%Y%m%d-%H%M%S'), "file": aside.name, "code": None,
                 "reason": f"{RESTORE_REFUSED_PREFIX} {MSG_RESTORE_SET_ASIDE_REASON}"}, ensure_ascii=False),
                encoding="utf-8")
        except OSError as exc:
            log_line(f"The first-run notice could not be written: {exc}")
        notify(h, MSG_RESTORE_SET_ASIDE.format(path=aside))
        return False
    args = [sys.executable, str(program / "manage.py"), "restore", str(pending), "--yes",
            "--pre-dir", str(h / "backups" / "pre-restore")]
    if accepted:
        args.append("--accept-warnings")       # the owner saw the stock difference on the screen and said yes
    try:
        r = subprocess.run(args, cwd=h, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           creationflags=flags)
    except OSError as exc:                      # the restore could not even start: still a failed restore (#265)
        # the owner reads this line on the first-run screen: Arabic only; the English detail goes to restore.log
        r = subprocess.CompletedProcess(args, 1, stdout=(f"(detail: {exc})\n"
                                                        f"{RESTORE_REFUSED_PREFIX} {MSG_RESTORE_NOT_RUN}").encode("utf-8"))
    finally:
        try:
            marker.unlink(missing_ok=True)      # one confirmation covers one file, never a later one
        except OSError as exc:                  # a locked data\\ must not end the start with no message (#265)
            # the confirmation is bound to this file's sha256: if it stays, the same file is accepted again
            # at the next start without asking the owner. So the detail goes to the log.
            log_line(f"The owner's confirmation file {RESTORE_ACCEPTED} could not be removed: {exc}")
    out = (r.stdout or b"").decode("utf-8", "replace")
    stamp = time.strftime('%Y%m%d-%H%M%S')
    marker = h / "data" / RESTORE_FAILED

    def clear_failure_marker() -> None:
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass

    log_line(out)

    def forget() -> None:
        """The file was moved away: its entry has done its job. Best effort; a leftover entry only blocks the same
        bytes until the owner confirms them again or a start sees the file certainly gone."""
        _ledger_write(h, handled)

    if r.returncode == 0:
        # The restore ran and the data WAS replaced. The pending file must not survive: the next start would
        # restore the same backup again over whatever was entered since.
        try:
            pending.replace(h / "backups" / f"restored-{stamp}.zip")
            forget()
        except OSError as exc:
            log_line(f"Restore applied, but its file could not be archived in backups ({stamp}): {exc}")
            # restore-applied-*.zip is the backup that WAS applied, kept (nothing is deleted) under a name the
            # launcher never reads: it only ever reads the exact name pending_restore.zip, so this copy is inert.
            applied = pending.with_name(f"restore-applied-{stamp}.zip")
            try:
                pending.replace(applied)
                forget()
                notify(h, MSG_RESTORE_APPLIED_NOT_ARCHIVED.format(path=applied))
            except OSError as exc2:
                log_line(f"Restore applied, and pending_restore.zip could not be renamed either: {exc2}")
                notify(h, MSG_RESTORE_APPLIED_FILE_STUCK.format(path=pending))      # recorded before the run: it will not run again
        clear_failure_marker()
        return True
    kept = h / "backups" / f"restore-FAILED-{stamp}.zip"
    moved = True
    try:
        pending.replace(kept)
        forget()
    except OSError as exc:
        moved = False
        log_line(f"Refused restore: its file could not be renamed ({stamp}): {exc}")
        # It stays under the name the launcher reads; its content is already in the ledger (recorded before the run).
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    reason = next((x for x in reversed(lines) if "REFUSED" in x or "Error" in x), lines[-1] if lines else "")
    try:
        marker.write_text(json.dumps({"at": stamp, "file": (kept if moved else pending).name, "code": r.returncode,
                                      "reason": reason[:500]}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log_line(f"Refused restore: the first-run marker could not be written ({stamp}): {exc}")
        notify(h, MSG_RESTORE_REFUSED_NO_MARKER if moved else MSG_RESTORE_FILES)
        return False
    if not moved:
        notify(h, MSG_RESTORE_FILES)
    return False


def main() -> int:
    if running():
        open_program(URL)
        return 0
    h = home()
    lock = releases.stage0_lock(releases.code_home(h / "data"))
    try:
        lock.__enter__()
    except releases.ReleaseError:            # another launcher is starting the program (or updating it)
        open_when_ready(timeout=600)
        return 0
    try:
        return _main(h)
    finally:
        lock.__exit__(None, None, None)


def _main(h: Path) -> int:
    for d in ("data", "backups", "logs"):
        (h / d).mkdir(parents=True, exist_ok=True)
    # PHARM_BOOTSTRAP: what this launcher can apply (docs/SMART_UPDATE.md §1); an older launcher sets none
    env = {**os.environ, "PHARM_DATA_DIR": str(h / "data"), "PYTHONUTF8": "1", "PHARM_LAUNCHER": "1",
           "PHARM_BOOTSTRAP": str(releases.BOOTSTRAP), "PHARM_INSTALL_ROOT": str(ROOT),
           "PYTHONPATH": str(ROOT)}
    env.pop("PHARM_RELEASE_CANDIDATE", None)
    env.pop("PHARM_DEPS_DIR", None)
    flags = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
    first = True
    code_home = releases.code_home(h / "data")
    build = releases.adopt_installer(ROOT, code_home)        # a new PharmacySetup.exe was just installed
    if build:
        (h / "data" / "installed_version.json").write_text(json.dumps({**build, "source": "installer"}),
                                                           encoding="utf-8")
    releases.write_capability(code_home)                    # stage 1 may now offer database updates
    while True:
        # Smart update (docs/SMART_UPDATE.md): finish or undo a swap left by a power cut, then run a prepared
        # apply once if the program asked for it, then swap the checked copy in. Nothing here migrates.
        if not settle(code_home, h, env, flags):
            notify(h, MSG_UPDATE)
            return 1                         # never start a program over an unsettled swap (Codex P1, #386)
        state = releases.read_state(code_home)
        selected_id = (state.get("active") or {}).get("id")
        try:
            program = _selected_program(code_home)
        except releases.ReleaseError:
            if not state.get("pending"):
                # a confirmed release failed verification (#267): say so instead of ending with no window.
                # No rollback and no other build is chosen here; that fallback is the owner's decision.
                _log_update(h, f"Selected release {selected_id} failed verification; program not started. Nothing was changed.")
                notify(h, MSG_DAMAGED)
                return 1
            if not recover(code_home, h, selected_id):
                notify(h, MSG_ROLLBACK)
                return 1
            continue
        if run_pending_restore(program, h, env, flags) == RESTORE_HOLD:
            return 1                         # the restore file cannot be kept from running again: do not open
        with open(h / "logs" / "server.log", "a", encoding="utf-8") as log:
            host = "0.0.0.0" if lan_enabled(h) else "127.0.0.1"
            boot_id = secrets.token_hex(16)
            p = subprocess.Popen([sys.executable, str(program / "manage.py"), "serve", "--port", str(PORT), "--host", host],
                                 cwd=h, env={**env, "PHARM_BOOT_ID": boot_id}, stdout=log,
                                 stderr=subprocess.STDOUT, creationflags=flags)
            if state.get("pending"):
                if not candidate_ready(p, boot_id):
                    if p.poll() is None:
                        p.terminate()
                        try:
                            p.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait(timeout=10)
                    if not recover(code_home, h, selected_id):
                        notify(h, MSG_ROLLBACK)
                        return 1
                    log.write("Candidate startup failed; previous complete code (and database) selected.\n")
                    continue
                releases.confirm(code_home, selected_id)
                releases.finish_journal(code_home, selected_id)
            if first:
                threading.Thread(target=open_when_ready, daemon=True).start()
                first = False
            code = p.wait()
        if code != RESTART:
            if code != 0:
                notify(h, MSG_SERVER.format(code=code))
            return code


if __name__ == "__main__":
    sys.exit(main())
