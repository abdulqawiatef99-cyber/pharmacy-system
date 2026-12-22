"""Where the two speed tests work, and what the disk did meanwhile.

GitHub's disk now and then holds one small write for up to a third of a second. Measured on 22/12/2026, 692 runs on six of its machines:
in each of the five that had a step of 100 ms or more, a write to another file, which has nothing to do with the program, was held too,
for 53 to 325 ms, and the processor kept nobody waiting. The program waits for the disk on purpose, so that a sale is saved before the
next one; in a bad minute of that disk a step passes its 300 ms with nothing wrong in the program (red three times in two days).

What is tested is the program's own time. So where there is a folder in memory (Linux) the tests work there, and every step over its
limit is a failure, at once. Elsewhere (Windows) the disk is measured beside them, and only a run during which the disk itself was seen
holding a write is taken again.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

MEMORY = Path("/dev/shm")
HELD_MS = 100          # a write of 4 KB is a few ms; from here on it is the disk
TRIES = 4


def folder() -> tempfile.TemporaryDirectory:
    room = MEMORY.is_dir() and os.access(MEMORY, os.W_OK) and shutil.disk_usage(MEMORY).free > 1_000_000_000
    return tempfile.TemporaryDirectory(dir=MEMORY if room else None)


class Disk:
    """Writes 4 KB to a file of its own twenty times a second; `longest` is the longest it was held, in ms."""

    def __init__(self, where: Path):
        self.path, self.longest, self._stop = Path(where) / "disk-probe", 0.0, threading.Event()

    def __enter__(self) -> "Disk":
        self._thread = threading.Thread(target=self._write, daemon=True)
        self._thread.start()
        return self

    def _write(self):
        with open(self.path, "wb", buffering=0) as f:
            while True:
                began = time.perf_counter()
                f.write(bytes(4096))
                os.fsync(f.fileno())
                self.longest = max(self.longest, (time.perf_counter() - began) * 1000)
                if self._stop.wait(0.05):
                    return

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()
        self.path.unlink()


def within_limits(case, where: Path, run):
    """`run(n)` measures once and gives (data, text): each size's verdict must be ALL PASS. It is measured again for one reason only."""
    for n in range(1, TRIES + 1):
        with Disk(where) as disk:
            got = run(n)
        over = [x for x in got[0]["summary"] if not x.endswith(": ALL PASS")]
        if not over:
            return got
        if disk.longest < HELD_MS or not all(re.search(r": \d+ SLOW\b", x) for x in over):
            case.fail(f"{over} (the disk held a small write for {disk.longest:.0f} ms at most)")
        print(f"measured again: {over}, while the disk itself held a small write for {disk.longest:.0f} ms", file=sys.stderr, flush=True)
    case.fail(f"over the limits in each of {TRIES} runs, the disk holding a small write in every one of them: {over}")
