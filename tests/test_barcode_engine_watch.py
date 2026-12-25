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

from tests.helpers import needs_node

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
    async detect(frame) { frames += 1; return answer(frames, frame); }
  }
  globalThis.PharmBarcodeConfig = { baseUrl: "file:///nowhere/", BarcodeDetector: Fake, ...extra };
  PharmBarcode.reset();
};
const run = async (opts, wait, act, sight = video) => {
  const calls = [];
  const w = await PharmBarcode.watch(sight, { everyMs: 5,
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
  // one box after another (owner 23/12/2026): what each frame shows, one frame each 5 ms
  const at = (rawValue, format = "ean_13", x = 4) => ({ rawValue, format, cornerPoints: [{ x, y: 4 }] });
  const A = at("6223001234567"), B = at("6223007654321"), GS1 = at("010622300123456717290331" + "10B1", "data_matrix");
  const many = { many: true, againMs: 60, timeoutMs: 150 };
  // where frames are counted and not milliseconds the clock goes by the frames: on a busy machine two of them stood 60 ms apart, and one box was two
  const realNow = Date.now, byFrames = async (fn) => { const t0 = realNow(); Date.now = () => t0 + frames * 5; try { return await fn(); } finally { Date.now = realNow; } };
  use((n) => (n <= 30 ? [A] : []));                          // held for 30 frames: one box
  out.held = await byFrames(() => run(many, 400));
  let left = 0;                                              // taken away for 90 ms, then shown again: two boxes
  use((n) => { if (n <= 5) { left = Date.now(); return [A]; } const t = Date.now() - left; return t > 90 && t < 120 ? [A] : []; });
  out.twice = await run({ ...many, timeoutMs: 300 }, 900);
  use((n) => (n <= 5 ? [A] : n <= 10 ? [GS1, A] : n <= 15 ? [GS1] : n <= 20 ? [B] : []));     // the two codes of one box, then another
  // the cases that count frames: the clock of Windows ticks every 16 ms and not every 5, so they get time and are closed by hand
  const slow = { ...many, timeoutMs: 5000 }, closedAfter = (ms) => async (w) => { await sleep(ms); w.stop(); };
  out.sameBox = await byFrames(() => run(slow, 0, closedAfter(600)));
  use((n) => (n % 2 ? [at("1111111111116"), at("2222222222222", "ean_13", 0)] : [at("1111111111116", "ean_13", 0), at("2222222222222")]));
  out.shaking = await run(many, 60, async (w) => { await sleep(60); w.stop(); });      // two boxes in sight, the middle moves between them
  // the box behind the one he sold is the next one he holds up, and it never left the picture (the second reader, on 967)
  let away = 0;
  const shows = (now, then) => { away = 0; return (n) => { if (n <= 5) return now; away ||= Date.now(); return then(Date.now() - away); }; };
  use(shows([A, at("6223007654321", "ean_13", 0)], () => [B]));
  out.behind = await run(slow, 0, closedAfter(500));
  // the same for a second box of an item sold before: it came into the picture beside the one after it
  use(shows([A], (t) => (t < 100 ? [] : t < 200 ? [B, at("6223001234567", "ean_13", 0)] : [A])));
  out.secondOfAnItem = await run(slow, 0, closedAfter(700));
  use((n) => (n <= 12 ? [A] : [B]));                         // the reading begins again with the box of before still in his hand
  out.stillHeld = await run({ ...slow, held: GS1.rawValue }, 0, closedAfter(500));
  use(() => [A, GS1]);
  out.square = await run({ timeoutMs: 200 }, 60);
  // two boxes of one item side by side may be of two expiries: the square code of the one beside is not this one's
  const quad = (code, x, w, h) => ({ ...code, cornerPoints: [[-w, -h], [w, -h], [w, h], [-w, h]].map(([a, b]) => ({ x: 4 + x + a / 2, y: 4 + b / 2 })) });
  const lines = (x) => quad(A, x, 200, 100), square = (x) => quad(GS1, x, 70, 70);
  out.whose = {};
  for (const [name, codes] of Object.entries({ beside: [lines(0), square(180)], far: [lines(0), square(400)], twoSquares: [lines(0), square(180), square(-190)],
    twoLines: [lines(0), square(180), lines(260)], middle: [square(0), lines(400)] })) { use(() => codes); out.whose[name] = (await run({ timeoutMs: 200 }, 60)).calls.map((c) => c[2]); }
  // a code printed white on a dark box, before a detector that, like the one inside an Android phone, reads dark on light only
  const sight = (colour) => ({ width: 8, height: 8, data: new Uint8ClampedArray(256).fill(colour) }), light = (f) => f.data[0] > 128;
  use((n, f) => (light(f) ? CODE : []));
  out.onDark = await run({ timeoutMs: 400 }, 200, null, sight(0));
  use((n, f) => (n <= 30 && light(f) ? [A] : []));                    // held for 27 frames: one box, read the same way all along
  out.onDarkHeld = await byFrames(() => run(slow, 0, closedAfter(500), sight(0)));
  const ways = [];                                                    // a box just sold, and the camera loses it for a moment
  use((n, f) => { ways.push([n, light(f)]); return n <= 5 ? [A] : []; });
  await byFrames(() => run(slow, 0, closedAfter(500), sight(255)));    // 60 ms are 12 frames here
  out.lost = { while: ways.filter(([n]) => n <= 16).every(([, l]) => l), after: ways.filter(([n]) => n > 20).some(([, l]) => !l) };
  use((n, f) => (light(f) ? [] : [at("12345670", "itf"), at("6223001", "codabar")]));      // a cut piece of a print, in the picture turned over
  out.notBelieved = await run({ timeoutMs: 100 }, 150, null, sight(255));
  // the lines of a box, then its square code as a phone hands it over, with the mark before the first field and the separator inside
  const MARKED = at("\x1d010622300123456710B1\x1d17290331", "data_matrix");
  use((n) => (n <= 5 ? [A] : n <= 12 ? [MARKED] : []));
  out.marked = await byFrames(() => run(slow, 0, closedAfter(400)));
  use(() => [MARKED]);
  out.markedAlone = await run({ timeoutMs: 200 }, 60);
  out.boxOf = ["6223001234567", "(01)06223001234567(17)290331", "]d20106223001234567", "0106223001234567", "ITEM-12", ""].map(PharmBarcode.boxOf);
  // the camera's card starts again with the box of before still in the picture: the clock goes by the frames
  const again = { ...slow, held: A.rawValue }, slowly = async (ms, fn) => { const t0 = realNow(); Date.now = () => t0 + frames * ms; try { return await fn(); } finally { Date.now = realNow; } };
  use((n, f) => (n <= 60 && light(f) ? [A] : []));
  out.darkHeld = await byFrames(() => run(again, 0, closedAfter(700), sight(0)));         // white on dark, never away
  use((n, f) => (n <= 60 && light(f) ? [A] : []));
  out.lightHeld = await byFrames(() => run(again, 0, closedAfter(700), sight(255)));      // the ordinary print, the same
  use((n, f) => (n <= 30 && light(f) ? [A] : []));                                        // a slow phone: two frames take longer than half of againMs
  out.darkHeldSlow = await slowly(25, () => run(again, 0, closedAfter(500), sight(0)));
  use((n, f) => (n > 40 && n <= 60 && light(f) ? [A] : []));                              // taken away first, then shown: a second box
  out.darkHeldThenAnother = await byFrames(() => run(again, 0, closedAfter(700), sight(0)));
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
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

    def test_a_box_held_before_the_camera_is_one_box(self):
        self.assertEqual(self.out["held"]["calls"][0], ["code", "6223001234567", "ean_13"])
        self.assertEqual([c[0] for c in self.out["held"]["calls"]], ["code", "unreadable"], "one box, then the time limit")

    def test_the_same_code_after_the_box_was_taken_away_is_a_second_box(self):
        self.assertEqual([c[0] for c in self.out["twice"]["calls"]], ["code", "code", "unreadable"])

    def test_the_two_codes_of_one_box_are_one_box(self):
        self.assertEqual([c[1] for c in self.out["sameBox"]["calls"] if c[0] == "code"], ["6223001234567", "6223007654321"])
        self.assertEqual(self.out["boxOf"], ["6223001234567"] * 4 + ["ITEM-12", ""])

    def test_of_two_boxes_in_sight_the_second_is_not_taken_when_the_hand_shakes(self):
        self.assertEqual(len(self.out["shaking"]["calls"]), 1, self.out["shaking"])

    def test_a_box_that_stood_behind_is_taken_when_the_one_before_it_is_gone(self):
        codes = lambda case: [c[1] for c in self.out[case]["calls"] if c[0] == "code"]
        self.assertEqual(codes("behind"), ["6223001234567", "6223007654321"])
        self.assertEqual(codes("secondOfAnItem"), ["6223001234567", "6223007654321", "6223001234567"])

    def test_the_box_of_before_is_not_a_new_one_when_the_reading_begins_again(self):
        self.assertEqual([c[1] for c in self.out["stillHeld"]["calls"] if c[0] == "code"], ["6223007654321"])

    def test_of_the_two_codes_of_a_box_the_square_one_is_taken(self):
        self.assertEqual(self.out["square"]["calls"][0][2], "data_matrix")

    def test_the_square_code_of_the_box_beside_is_not_taken_for_this_one(self):
        self.assertEqual(self.out["whose"], {"beside": ["data_matrix"], "far": ["ean_13"], "twoSquares": ["ean_13"], "twoLines": ["ean_13"],
                                             "middle": ["data_matrix"]})

    def test_a_code_printed_white_on_a_dark_box_is_read(self):
        """The owner, 24/12/2026: does the camera read this one too, white on black? The reader inside an Android phone does not:
        the third picture is handed to it turned over."""
        got = self.ended("onDark", [["code", "6223001234567", "ean_13"]])
        self.assertEqual(got["frames"], 3)

    def test_a_dark_box_held_before_the_camera_is_one_box(self):
        self.assertEqual(self.out["onDarkHeld"]["calls"], [["code", "6223001234567", "ean_13"]])

    def test_a_box_he_has_just_sold_is_never_lost_to_the_other_way(self):
        """A picture spent on the other way is a moment without the box in his hand, and a box missed for long enough is sold twice."""
        self.assertEqual(self.out["lost"], {"while": True, "after": True})

    def test_a_dark_box_still_there_when_the_camera_starts_again_is_not_sold_twice(self):
        """Codex's P1 on 1003: the reading that began with a box held looked for it dark on light only, missed it for againMs, and took it again."""
        codes = lambda name: [c for c in self.out[name]["calls"] if c[0] == "code"]      # noqa: E731
        self.assertEqual((codes("darkHeld"), codes("lightHeld"), codes("darkHeldSlow")), ([], [], []))
        self.assertEqual(len(codes("darkHeldThenAnother")), 1)

    def test_a_cut_piece_of_a_print_is_not_believed_in_a_picture_turned_over(self):
        self.ended("notBelieved", [["unreadable"]])

    def test_the_mark_before_a_square_code_does_not_make_it_another_box(self):
        self.assertEqual(self.out["marked"]["calls"], [["code", "6223001234567", "ean_13"]])
        self.assertEqual(self.out["markedAlone"]["calls"], [["code", "010622300123456710B1\x1d17290331", "data_matrix"]])


if __name__ == "__main__":
    unittest.main()
