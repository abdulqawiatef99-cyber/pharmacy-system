"""The camera path of the one barcode reader: PharmBarcode.watch() reads a playing video frame after frame.

What the shop needs from it: the first code read is handed over once and the reading stops; a camera that sees no
code stops by itself at the time limit and says so; a frame that cannot be read says so once; and a screen that
closes the camera hears nothing more. Every case also proves that no frame is read after the end.
A made-up detector stands in for the browser's (Codex P1 on #885).
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "app" / "web"

HARNESS = r"""
require(process.argv[1]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const video = { width: 8, height: 8 };                       // no document in node: the frame is handed over as it is
let frames = 0;
// answer(n) is what frame number n shows: a list of codes, or an exception
const use = (answer, extra = {}) => {
  frames = 0;
  class Fake {
    static getSupportedFormats() { return PharmBarcode.FORMATS; }
    async detect() { frames += 1; return answer(frames); }
  }
  globalThis.PharmBarcodeConfig = { baseUrl: "file:///nowhere/", BarcodeDetector: Fake, ...extra };
  PharmBarcode.reset();
};
const run = async (opts, wait, act) => {
  const calls = [];
  const w = await PharmBarcode.watch(video, { everyMs: 5,
    onCode: (code, format) => calls.push(["code", code, format]),
    onUnreadable: () => calls.push(["unreadable"]),
    onError: () => calls.push(["error"]), ...opts });
  if (act) await act(w);
  await sleep(wait);
  const at = frames;
  await sleep(80);
  return { calls, stopped: w.stopped, frames: at, later: frames - at };
};
const CODE = [{ rawValue: "6223001234567", format: "ean_13" }];
(async () => {
  const out = {};
  use((n) => (n < 3 ? [] : CODE));                           // two empty frames, then the code in every frame
  out.reads = await run({ timeoutMs: 200 }, 250);            // past the time limit too: it must not fire after a read
  use(() => []);
  out.nothing = await run({ timeoutMs: 60 }, 120);
  // the browser's detector fails while reading, and the bundled reader cannot be loaded either
  use(() => { throw new Error("frame"); }, { moduleUrl: "file:///nowhere/missing.js" });
  out.fails = await run({ timeoutMs: 400 }, 450);
  use(() => []);
  out.closed = await run({ timeoutMs: 100 }, 150, async (w) => { await sleep(20); w.stop(); });
  // the screen closes the camera while a frame is still being read, and that frame does hold a code
  use(async () => { await sleep(40); return CODE; });
  out.closedMidFrame = await run({ timeoutMs: 200 }, 250, async (w) => { await sleep(10); w.stop(); });
  // the time limit passes while a frame is still being read, and that reading then fails
  use(async () => { await sleep(60); throw new Error("late"); }, { moduleUrl: "file:///nowhere/missing.js" });
  out.failsLate = await run({ timeoutMs: 20 }, 250);
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheCameraReadsUntilTheFirstCode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run(["node", "-e", HARNESS, str(WEB / "barcode-engine.js")], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr)
        cls.out = json.loads(r.stdout)

    def ended(self, case, calls):
        got = self.out[case]
        self.assertEqual(got["calls"], calls)
        self.assertTrue(got["stopped"])
        self.assertEqual(got["later"], 0, "a frame was read after the end")
        return got

    def test_the_first_code_is_handed_over_once_and_the_reading_stops(self):
        got = self.ended("reads", [["code", "6223001234567", "ean_13"]])
        self.assertEqual(got["frames"], 3)

    def test_no_code_by_the_time_limit_stops_and_says_so_once(self):
        self.assertGreater(self.ended("nothing", [["unreadable"]])["frames"], 1)

    def test_a_reader_that_fails_says_so_once_and_the_time_limit_stays_quiet(self):
        self.ended("fails", [["error"]])

    def test_a_reading_that_fails_after_the_time_limit_is_not_a_second_message(self):
        self.ended("failsLate", [["unreadable"]])

    def test_closing_the_camera_ends_it_in_silence(self):
        self.ended("closed", [])

    def test_a_code_read_after_the_camera_was_closed_is_dropped(self):
        self.ended("closedMidFrame", [])


if __name__ == "__main__":
    unittest.main()
