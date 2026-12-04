"""Local owner-only E-Stock rehearsal, with a checkpoint at the completed read."""
from __future__ import annotations

import hashlib
import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from release_bootstrap import ReleaseError, atomic_json, locked

from ..core.errors import Conflict, DomainError, Forbidden, ValidationFailed
from ..core.permissions import Context
from ..db import Database
from . import estock_archive, estock_db

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "estock-db-read.ps1"
WORKING = {"finding", "reading", "rehearsing"}
log = logging.getLogger("pharm.estock_move")
# Free space the rehearsal needs beyond two copies of the program database (export + archive + reports).
SPACE_MARGIN = 1024 ** 3

ERRORS = {
    "ESTOCK: AMBIGUOUS": "اتلاقى أكتر من قاعدة بيانات ممكن تكون إي ستوك. حدّد مع الدعم أنهي قاعدة هي الشغالة.",
    "ESTOCK: NOT FOUND": "مقدرناش نلاقي قاعدة إي ستوك على الجهاز. اتأكد إن خدمة قاعدة البيانات شغالة وإن إي ستوك بيفتح.",
}


def supported() -> bool:
    return sys.platform == "win32"


CANDIDATE = re.compile(r"ESTOCK: CANDIDATE (-1|\d{1,12}) (-1|\d{1,12}) ([^\x00-\x1f]{1,300})")


def read_export(folder: Path, progress, database: str | None = None) -> None:
    """Run the shipped reader and translate only its progress counters for the browser.
    database: the owner's choice when several databases looked like E-Stock (review f10); when the reader
    finds several and cannot tell, it lists them and the owner's choice is raised as DatabaseChoice."""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", str(SCRIPT), "-Guided", "-OutputDirectory", str(folder)]
    if database:
        command += ["-Database", database]
    tables = 0
    error = None
    candidates = []
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          creationflags=subprocess.CREATE_NO_WINDOW,
                          encoding="utf-8", errors="replace") as process:
        for raw in process.stdout:
            line = raw.strip()
            if line == "ESTOCK: FOUND":
                progress("reading", tables)
            elif line == "ESTOCK: TABLE":
                tables += 1
                progress("reading", tables)
            elif line in ERRORS:
                error = ERRORS[line]
            elif m := CANDIDATE.fullmatch(line):
                candidates.append({"name": m[3].strip(), "products": int(m[1]), "sales": int(m[2])})
        code = process.wait()
    if error == ERRORS["ESTOCK: AMBIGUOUS"] and candidates:
        log.warning("E-Stock reader found %d candidate databases", len(candidates))
        raise estock_db.database_choice(candidates, database)
    # A partial read can still produce the owner's report of missing tables.
    expected = {0: "PASS", 4: "PARTIAL"}.get(code)
    result = estock_db.read_summary(folder)["result"]
    if not expected or result != expected or not (folder / "tables" / "manifest.csv").is_file():
        # The reader's own reason stays in its summary.txt on this PC; the log names where to look.
        log.warning("E-Stock reader failed: exit code %s, summary result %s, summary file %s",
                    code, result, folder / "summary.txt")
        raise ValidationFailed((error or "قراية إي ستوك ما كملتش. جرّب تاني بعد ما تتأكد إن إي ستوك شغال.")
                               + " (كود القارئ %s، ولو اتكرر ابعته للدعم)" % code)


def export_fingerprint(folder: Path) -> str:
    """Detect a missing or torn file before reusing an export after restart."""
    summary = estock_db.read_summary(folder)
    if summary["result"] not in estock_db.FINISHED:
        raise estock_db.ExportError("القراية المحفوظة ناقصة. جرّب تقرا إي ستوك من الأول.")
    digest = hashlib.sha256()
    for path in (folder / "summary.txt", folder / "tables" / "manifest.csv"):
        digest.update(estock_db.file_sha256(path))
    digest.update(estock_db.Export(folder).source_sha().encode("ascii"))
    return digest.hexdigest()


def need_free_space(home: Path, db_path: Path) -> None:
    """Refuse before reading when the disk cannot hold the rehearsal copy and the export."""
    home.mkdir(parents=True, exist_ok=True)
    size = db_path.stat().st_size if db_path.is_file() else 0
    need = 2 * size + SPACE_MARGIN
    free = shutil.disk_usage(home).free
    if free < need:
        raise ValidationFailed("المساحة الفاضية على القرص اللي عليه البرنامج %.1f جيجا، والتجربة محتاجة %.1f جيجا "
                               "على الأقل. فضّي مساحة وجرّب تاني." % (free / 1024 ** 3, need / 1024 ** 3))


PHASES = {"finding": "البحث عن إي ستوك", "reading": "قراية إي ستوك", "rehearsing": "تجربة النقل"}


def failure_message(exc: BaseException, phase: str) -> str:
    """The real reason in plain words, with the error type so support can tell the cases apart."""
    full = isinstance(exc, OSError) and exc.errno == errno.ENOSPC or (
        isinstance(exc, sqlite3.OperationalError) and "full" in str(exc).lower())
    if full:
        why = "المساحة الفاضية على القرص خلصت"
    elif isinstance(exc, MemoryError):
        why = "ذاكرة الجهاز (الرام) ما كفتش لبيانات إي ستوك. اقفل البرامج التانية وجرّب تاني"
    elif isinstance(exc, PermissionError):
        why = "البرنامج ممنوع يكتب في فولدر البيانات (صلاحيات ويندوز أو برنامج حماية)"
    else:
        why = "حصل خطأ مش متوقع"
    return "التجربة وقفت أثناء %s: %s. كود الخطأ: %s. جرّب تاني، ولو اتكرر ابعت للدعم الكود ده." % (
        PHASES.get(phase, phase), why, type(exc).__name__)


class EstockMove:
    def __init__(self, db: Database, data_dir: Path):
        self.db = db
        self.root = data_dir / "estock-move"
        self._guard = threading.Lock()
        self._active: tuple[str, str] | None = None
        self._progress = ("finding", 0)

    def _home(self, ctx: Context) -> Path:
        if not ctx.is_owner:
            raise Forbidden("تجربة نقل إي ستوك للمالك بس.")
        ctx.require("settings.manage")
        return self.root / ctx.org_id

    @staticmethod
    def _state(home: Path) -> dict:
        path = home / "state.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"phase": "idle", "tables": 0}
        except (ValueError, UnicodeError):
            state = None
        if (not isinstance(state, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(state.get("id")))
                or state.get("phase") not in WORKING | {"done", "failed"}):
            # Codex P2 on #452: an unreadable checkpoint must not block the screen for good. Set it aside
            # (kept for diagnosis) and start from idle: the next read is a fresh export, never the old one.
            path.replace(path.with_name(f"state.json.bad-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"))
            return {"phase": "idle", "tables": 0}
        return state

    @staticmethod
    def _completed_report(home: Path, state: dict) -> str | None:
        if state["phase"] != "done":
            return None
        path = home / state["id"] / "preview" / "owner-report.txt"
        try:
            if path.stat().st_size == state["report_size"]:
                return path.read_text(encoding="utf-8-sig")
        except (FileNotFoundError, UnicodeError):
            pass
        return None

    def status(self, ctx: Context) -> dict:
        home = self._home(ctx)
        with self._guard:
            state = self._state(home)
            phase = state["phase"]
            if self._active == (ctx.org_id, state.get("id")) and phase in WORKING:
                state["phase"], state["tables"] = self._progress
            elif phase in WORKING:
                state["phase"] = "interrupted"
        if state["phase"] == "done":
            # A completed report may have been lost on power failure. The export checkpoint can still be used.
            state["report"] = self._completed_report(home, state)
            if state["report"] is None:
                state["phase"] = "interrupted"
        return {**{k: v for k, v in state.items() if k not in {"fingerprint", "report_size"}}, "supported": supported()}

    def start(self, ctx: Context, *, replace_id: str | None = None, database: str | None = None) -> None:
        """database: the owner's choice when several databases looked like E-Stock (review f10), one of the
        names the failed attempt listed; it is kept for the next attempts."""
        home = self._home(ctx)
        if database is not None and (not isinstance(database, str) or not database.strip()):
            raise ValidationFailed("اختار قاعدة إي ستوك من القايمة.")
        if not supported():
            raise ValidationFailed("تجربة نقل إي ستوك متاحة على ويندوز ١٠ و١١.")
        with self._guard:
            if self._active:
                if self._active[0] == ctx.org_id:
                    return
                raise Conflict("فيه تجربة نقل إي ستوك شغالة على الجهاز. جرّب بعد ما تخلص.")
            lock = locked(self.root, name="move.lock")
            try:
                lock.__enter__()
            except ReleaseError:
                raise Conflict("فيه تجربة نقل إي ستوك شغالة على الجهاز. جرّب بعد ما تخلص.") from None
            try:
                previous = self._state(home)
                complete = self._completed_report(home, previous) is not None
                if complete and replace_id != previous["id"]:
                    return
                # The source belongs to the machine. An owner in a second organization cannot
                # use a fresh rehearsal to read the same source under their own tenant.
                if self.db.one("SELECT count(*) n FROM organizations")["n"] != 1:
                    raise Conflict("تجربة نقل إي ستوك متاحة على جهاز فيه صيدلية واحدة بس.")
                # The export is not read yet: only the database is checked here (an earlier real move of the
                # same export must not lock the rehearsal); the run checks again with the export's fingerprint.
                why = estock_db.refusal(self.db, ctx, None)
                if why:
                    raise Conflict(why, code="estock_db_refused")
                # A failed rehearsal keeps its fingerprint only when the read itself was complete (see _run),
                # so «جرّب تاني» does not read E-Stock again after a memory or disk failure.
                resume = previous["phase"] in {"rehearsing", "done", "failed"} and not complete
                fingerprint = previous.get("fingerprint") if resume else None
                run_id = previous["id"] if fingerprint else uuid4().hex
                phase = "rehearsing" if fingerprint else "finding"
                tables = previous["tables"] if fingerprint else 0
                if database is not None and database not in {d.get("name") for d in previous.get("databases") or []}:
                    raise ValidationFailed("القاعدة دي مش من القواعد اللي اتلاقت. اختار من القايمة.")
                database = database or previous.get("database")
                atomic_json(home / "state.json", {"id": run_id, "phase": phase, "tables": tables,
                                                 "fingerprint": fingerprint, "database": database})
                self._active = (ctx.org_id, run_id)
                self._progress = (phase, tables)
                try:
                    worker = threading.Thread(target=self._run, args=(ctx, home, run_id, fingerprint, lock, database),
                                              name="estock-move", daemon=True)
                    worker.start()
                except BaseException:
                    self._active = None
                    raise
                lock = None  # the worker owns the filesystem lock until the job ends
            finally:
                if lock is not None:
                    lock.__exit__(None, None, None)

    def _run(self, ctx, home, run_id, fingerprint, lock, database=None) -> None:
        work = home / run_id
        export = work / "export"
        preview = work / "preview"
        scratch = preview / "scratch"

        def progress(phase, tables):
            with self._guard:
                self._progress = (phase, tables)

        def checkpoint(phase, **detail):
            with self._guard:
                tables = self._progress[1]
                atomic_json(home / "state.json", {"id": run_id, "phase": phase, "tables": tables,
                                                 "fingerprint": fingerprint, "database": database, **detail})
                self._progress = (phase, tables)

        try:
            for old in home.iterdir():
                if old != work and re.fullmatch(r"[0-9a-f]{32}", old.name):
                    shutil.rmtree(old, ignore_errors=True)
            need_free_space(home, Path(self.db.path))
            if not fingerprint:
                # Each attempt has its own export directory. A leftover reader after a server restart
                # cannot overwrite the new read or make an interrupted export look complete.
                work.mkdir(parents=True, exist_ok=True)
                try:
                    if database:        # the reader exports the chosen database only
                        read_export(export, progress, database)
                    else:
                        read_export(export, progress)
                    fingerprint = export_fingerprint(export)
                except estock_db.DatabaseChoice as exc:
                    # review f10: several databases look like E-Stock (from the reader, or in the export); the
                    # screen lists them for the owner to choose (not «اتأكد إن إي ستوك شغال»). The next attempt
                    # reads again and passes the choice to the reader.
                    checkpoint("failed", message=exc.message, databases=exc.details["databases"])
                    return
            else:
                try:
                    intact = export_fingerprint(export) == fingerprint
                except (OSError, ValueError, DomainError):
                    intact = False
                if not intact:
                    raise ValidationFailed("القراية المحفوظة ناقصة. اضغط «جرّب تاني» عشان تقرا إي ستوك من الأول.")
                shutil.rmtree(preview, ignore_errors=True)
            checkpoint("rehearsing")
            scratch.mkdir(parents=True)
            copy_path = scratch / "copy.db"
            with closing(Database(self.db.path)) as source:
                source.backup_to(copy_path)
            with closing(Database(copy_path)) as copy:
                result = estock_db.run(copy, ctx, export_dir=export, out_dir=preview,
                                       archive_path=scratch / estock_archive.NAME, write_archive=False,
                                       scratch_dir=scratch, rehearsal=True)
            shutil.rmtree(scratch)
            report_path = Path(result["reports"]["owner"])
            with report_path.open("rb+") as report:
                os.fsync(report.fileno())
            checkpoint("done", reconciled=result["ok"], report_size=report_path.stat().st_size)
        except estock_db.ManifestError as exc:
            checkpoint("failed", fingerprint=None,
                       message=exc.message + " اضغط «جرّب تاني»، ولو اتكرر ابعت الرسالة دي للدعم.")
        except estock_db.ExportError:
            checkpoint("failed", fingerprint=None,
                       message="قراية الجداول المطلوبة ما كملتش. اتأكد إن إي ستوك شغال واضغط «جرّب تاني».")
        except DomainError as exc:
            checkpoint("failed", fingerprint=None, message=exc.message)
        except Exception as exc:
            # Exceptions from SQL, disk or the importer can include source data and paths: the screen and
            # the log get the error type, the phase and the code lines only, never the exception text.
            phase = self._progress[0]
            where = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}"
                                for f in reversed(traceback.extract_tb(exc.__traceback__)[-6:]))
            log.error("E-Stock rehearsal failed in phase %s: %s at %s", phase, type(exc).__name__, where)
            # The checked export stays for «جرّب تاني» (fingerprint kept): a memory or disk failure in the
            # rehearsal does not mean the read was wrong.
            checkpoint("failed", message=failure_message(exc, phase))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            with self._guard:
                try:
                    lock.__exit__(None, None, None)
                finally:
                    self._active = None
