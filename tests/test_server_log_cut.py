"""The server's log is cut once a day while the server writes in it: small afterwards, no gap inside, and the lines that
follow come after the ones that were kept. The handle is given both ways: as the launcher opens it, and as a program finds
it on Windows, with a place of its own and no «append»."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = """
import sys
from pathlib import Path
from app.core import dbhealth
for i in range(3000):
    print(f"INFO: request {i:05d}")
print("last before the cut", file=sys.stderr)
sys.stdout.flush()
dbhealth.trim_log(Path(sys.argv[1]), max_bytes=30_000, keep_bytes=5_000)
for i in range(3000, 3050):
    print(f"INFO: request {i:05d}")
"""


class TestServerLogCut(unittest.TestCase):
    def after(self, flags: int) -> bytes:
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "server.log"
            fd = os.open(log, flags | getattr(os, "O_BINARY", 0))
            try:
                subprocess.run([sys.executable, "-c", SERVER, str(log)], cwd=ROOT, stdout=fd, stderr=subprocess.STDOUT, check=True)
            finally:
                os.close(fd)
            return log.read_bytes()

    def test_the_log_is_small_and_has_no_gap(self):
        for how, flags in (("append", os.O_WRONLY | os.O_CREAT | os.O_APPEND), ("a place of its own", os.O_WRONLY | os.O_CREAT)):
            with self.subTest(how):
                data = self.after(flags)
                self.assertEqual(data.count(b"\\x00"), 0)
                self.assertLess(len(data), 8_000)
                lines = data.decode().split()[-300:]
                kept = [int(x) for x in lines if x.isdigit()]
                self.assertEqual(kept[-50:], list(range(3000, 3050)))
                self.assertEqual(kept[-51], 2999)

    def test_another_log_does_not_move_the_programs_own_output(self):
        with tempfile.TemporaryDirectory() as folder:
            mine, other = Path(folder) / "server.log", Path(folder) / "restore.log"
            other.write_bytes(b"old line\\n" * 5000)
            code = SERVER.replace("sys.argv[1]", "sys.argv[2]")
            with open(mine, "a") as out:
                subprocess.run([sys.executable, "-c", code, str(mine), str(other)], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, check=True)
            self.assertEqual(mine.read_text().count("INFO: request"), 3050)
            self.assertLess(other.stat().st_size, 6_000)


if __name__ == "__main__":
    unittest.main()
