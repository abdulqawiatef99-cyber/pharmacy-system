"""The one barcode reader (app/web/barcode-engine.js): the browser's own detector when it can do the job, the
bundled zxing-wasm copy when it cannot, and a working scan path in every case.

The reader is what the camera on the sale screen, the purchase invoice and the stock count go through. Three ways
it could leave the pharmacy without a scanner, each pinned here:
- new BarcodeDetector({formats}) throws NotSupportedError on ONE format it does not know, so the detector is only
  ever handed the formats getSupportedFormats() lists (a fake detector records what it was given);
- a detector without data_matrix reads nothing from a medicine box, so the bundled reader is used instead;
- a detector that throws while being built still ends at the bundled reader.
The bundled reader is not a stub: it decodes the DataMatrix sample drawn below, through the vendored
zxing_reader.wasm, so "chosen" is proven to mean "reads".
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import needs_browser

WEB = Path(__file__).resolve().parent.parent / "app" / "web"
# A made-up medicine box code, (01)06223456789013(17)270531(10)AB1234, one character per square. The test draws the
# picture itself: scripts/check_secrets.py keeps pictures out of the repository, and this needs no exception to it.
MEDICINE_BOX = """
#.#.#.#.#.#.#.#.#.
##.....###.#.....#
#...#....#...#.#..
#.###..#...#...###
###.#.....#..###..
#.####.###..###..#
##.#..###.##.##.#.
##.#.#.##...#.##.#
#...#.#.#..###.#..
##..###.....#.#..#
#..#...#...#####..
#####.#.#..#.#####
####..##.#....#.#.
#.##.##.####.#.#.#
###..#....##.####.
##.#.#..#.##...#.#
#.#..##.#....#.##.
##################
""".split()


def draw_medicine_box(path: Path) -> None:
    from PIL import Image
    side, quiet = 8, 5                       # pixels per square, white squares around (the reader needs a white edge)
    n = len(MEDICINE_BOX) + 2 * quiet
    im = Image.new("L", (n, n), 255)
    for y, row in enumerate(MEDICINE_BOX):
        for x, square in enumerate(row):
            if square == "#":
                im.putpixel((x + quiet, y + quiet), 0)
    im.resize((n * side, n * side), Image.Resampling.NEAREST).save(path)


def draw_on_dark(folder: Path) -> None:
    """The four codes the shop meets, each printed light on dark: white on black, and white on the blue of an insulin's box. As the
    camera hands them over: the dots of a picture, four bytes each."""
    from PIL import Image
    from app.core import qr
    from app.printing import barcode as bc
    box = [[c == "#" for c in row] for row in MEDICINE_BOX]
    codes = {"data_matrix": box, "qr_code": [[bool(c) for c in row] for row in qr.matrix("(01)06223456789013(17)270531")],
             "ean_13": [[c == "1" for c in bc.ean13_modules("6223456789013")]] * 40, "code_128": [[c == "1" for c in bc.code128_modules("4321")]] * 40}
    sizes = {}
    for name, rows in codes.items():
        for ground, colour in (("black", (12, 12, 12)), ("blue", (20, 60, 150))):
            side, quiet = 6, 12
            w, h = len(rows[0]) + 2 * quiet, len(rows) + 2 * quiet
            im = Image.new("RGB", (w, h), colour)
            for y, row in enumerate(rows):
                for x, dark in enumerate(row):
                    if dark:
                        im.putpixel((x + quiet, y + quiet), (245, 245, 245))
            im = im.resize((w * side, h * side), Image.Resampling.NEAREST).convert("RGBA")
            (folder / f"{name}-{ground}").write_bytes(im.tobytes())
            sizes[f"{name}-{ground}"] = im.size
    (folder / "sizes.json").write_text(json.dumps(sizes), encoding="utf-8")


HARNESS = r"""
const fs = require("node:fs");
const { fileURLToPath } = require("node:url");
const ENGINE = process.argv[1], WEB = process.argv[2], PNG = process.argv[3];
// the vendored wasm is fetched by URL exactly as the browser fetches it; here the URL is a file one
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, opts) => {
  const u = String(url);
  if (u.startsWith("file://")) {
    return new Response(fs.readFileSync(fileURLToPath(u)), { status: 200, headers: { "content-type": "application/wasm" } });
  }
  return realFetch(url, opts);
};
require(ENGINE);
const baseUrl = new URL("file://" + WEB + "/").href;
const png = () => new Blob([fs.readFileSync(PNG)], { type: "image/png" });
// a stand-in for the browser's detector: it answers only for the formats it was told it has, and it throws on a
// format it does not have, the way Chrome's does
const makeFake = (supported, { throwOnConstruct = false, throwOnList = false } = {}) => {
  class Fake {
    static seen = null;
    static getSupportedFormats() { if (throwOnList) throw new Error("not supported here"); return supported; }
    constructor(opts) {
      Fake.seen = (opts && opts.formats) || null;
      const unknown = (Fake.seen || []).filter((f) => !supported.includes(f));
      if (unknown.length || throwOnConstruct) throw new Error("NotSupportedError: " + (unknown[0] || "refused"));
    }
    async detect() { return [{ rawValue: "6223001234567", format: "ean_13" }]; }
  }
  return Fake;
};
const setDetector = (D) => {
  globalThis.PharmBarcodeConfig = { baseUrl, BarcodeDetector: D };
  globalThis.PharmBarcode.reset();
};
const out = {};
(async () => {
  const WANT = PharmBarcode.FORMATS;
  // 1) the detector has everything: it is used, handed exactly the formats we want, and reads
  const FakeAll = makeFake(WANT);
  setDetector(FakeAll);
  const planAll = await PharmBarcode.plan();
  const codesAll = await PharmBarcode.detectImage({ width: 8, height: 8 });
  out.nativeAll = { engine: planAll.engine, formats: planAll.formats, seen: FakeAll.seen, codes: codesAll };

  // 2) the detector has the five formats the stock count used before, and not data_matrix: the bundled reader
  //    takes over and the medicine box reads
  const five = ["ean_13", "ean_8", "upc_a", "code_128", "qr_code"];
  const FakeFive = makeFake(five);
  setDetector(FakeFive);
  const planFive = await PharmBarcode.plan();
  const codesFive = await PharmBarcode.detectImage(png());
  out.nativeFive = { engine: planFive.engine, seen: FakeFive.seen, codes: codesFive };

  // 3) the detector lists everything and then refuses to be built (NotSupportedError on construction): the scan
  //    still happens, through the bundled reader
  const FakeThrows = makeFake(WANT, { throwOnConstruct: true });
  setDetector(FakeThrows);
  const planBefore = await PharmBarcode.plan();
  const codesThrows = await PharmBarcode.detectImage(png());
  const planAfter = await PharmBarcode.plan();
  out.nativeThrows = { before: planBefore.engine, after: planAfter.engine, codes: codesThrows,
    error: String((PharmBarcode.lastError && PharmBarcode.lastError.message) || "") };

  // 4) a detector that cannot even say what it reads
  const FakeMute = makeFake(WANT, { throwOnList: true });
  setDetector(FakeMute);
  const codesMute = await PharmBarcode.detectImage(png());
  out.nativeMute = { engine: (await PharmBarcode.plan()).engine, codes: codesMute };

  // 5) no BarcodeDetector at all (Firefox, Safari): the bundled reader reads the medicine box
  setDetector(null);
  const planNone = await PharmBarcode.plan();
  const codesNone = await PharmBarcode.detectImage(png());
  out.noNative = { engine: planNone.engine, formats: planNone.formats, codes: codesNone };

  // 6) a detector with data_matrix but not every format: it is used, and only with what it has (the intersection),
  //    so it is never handed a format it would throw on
  const partial = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "itf", "qr_code", "data_matrix"];
  const FakePartial = makeFake(partial);
  setDetector(FakePartial);
  const planPartial = await PharmBarcode.plan();
  await PharmBarcode.detectImage({ width: 8, height: 8 });
  out.nativePartial = { engine: planPartial.engine, formats: planPartial.formats, seen: FakePartial.seen };

  // 6b) codes printed light on dark, through the bundled reader and as the camera hands a picture over
  setDetector(null);
  out.onDark = {};
  const DARK = process.argv[4] + "/";
  for (const [name, [width, height]] of Object.entries(JSON.parse(fs.readFileSync(DARK + "sizes.json", "utf8")))) {
    out.onDark[name] = await PharmBarcode.detectFrame({ width, height, data: new Uint8ClampedArray(fs.readFileSync(DARK + name)) });
  }

  // 7) a code that is not a code: never searched for
  out.plausible = {
    ean13: PharmBarcode.plausible("6223001234567"),
    upc: PharmBarcode.plausible("012345678905"),
    ean8: PharmBarcode.plausible("12345678"),
    gtin14: PharmBarcode.plausible("06223456789013"),
    tenDigits: PharmBarcode.plausible("1234567890"),
    gs1: PharmBarcode.plausible("(01)06223456789013(17)270531(10)AB1234"),
    ownLabel: PharmBarcode.plausible("a1b2c3d4e5f6"),
    shopLabel: PharmBarcode.plausible("4321", "code_128"),
    shortItf: PharmBarcode.plausible("4321", "itf"),
    empty: PharmBarcode.plausible("  "),
  };
  console.log(JSON.stringify(out));
})().catch((err) => { console.error(err && err.stack || err); process.exit(1); });
"""


@needs_browser
class TestBarcodeEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            picture = Path(tmp) / "medicine_box.png"
            draw_medicine_box(picture)
            draw_on_dark(Path(tmp))
            r = subprocess.run([shutil.which("node"), "-e", HARNESS, str(WEB / "barcode-engine.js"), str(WEB),
                                str(picture), tmp], capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr
        cls.out = json.loads(r.stdout.strip().splitlines()[-1])

    def test_a_detector_that_has_every_format_is_used_and_gets_only_formats_it_has(self):
        o = self.out["nativeAll"]
        self.assertEqual(o["engine"], "native")
        self.assertEqual(o["codes"][0]["raw"], "6223001234567")
        self.assertEqual(o["formats"], o["seen"])                 # handed exactly the list it answered for
        self.assertTrue(o["formats"])

    def test_a_detector_without_data_matrix_leaves_the_medicine_box_to_the_bundled_reader(self):
        o = self.out["nativeFive"]
        self.assertEqual(o["engine"], "bundled")
        self.assertIsNone(o["seen"])                              # it is never even built: five formats are not enough
        self.assertEqual(o["codes"][0]["format"], "data_matrix")
        self.assertIn("06223456789013", o["codes"][0]["raw"])

    def test_a_detector_that_throws_on_construction_still_scans(self):
        o = self.out["nativeThrows"]
        self.assertEqual(o["before"], "native")
        self.assertEqual(o["after"], "bundled")                   # the plan is rewritten: nothing tries it again
        self.assertEqual(o["codes"][0]["format"], "data_matrix")
        self.assertIn("NotSupportedError", o["error"])

    def test_a_detector_that_cannot_list_its_formats_falls_back(self):
        o = self.out["nativeMute"]
        self.assertEqual(o["engine"], "bundled")
        self.assertEqual(o["codes"][0]["format"], "data_matrix")

    def test_no_detector_at_all_reads_the_medicine_box_through_the_bundled_copy(self):
        o = self.out["noNative"]
        self.assertEqual(o["engine"], "bundled")
        self.assertEqual(o["codes"], [{"raw": "(01)06223456789013(17)270531(10)AB1234", "format": "data_matrix"}])
        # the five formats the stock count read before are still asked for
        for kept in ("ean_13", "ean_8", "upc_a", "code_128", "qr_code"):
            self.assertIn(kept, o["formats"])

    def test_a_partial_detector_is_used_with_the_intersection_only(self):
        o = self.out["nativePartial"]
        self.assertEqual(o["engine"], "native")
        self.assertEqual(o["seen"], o["formats"])
        self.assertNotIn("aztec", o["formats"])
        self.assertIn("data_matrix", o["formats"])

    def test_a_code_printed_light_on_dark_is_read(self):
        """White on black, and white on blue: the square ones, and the lines, which the reader alone does not read so."""
        says = {"data_matrix": "(01)06223456789013(17)270531(10)AB1234", "qr_code": "(01)06223456789013(17)270531",
                "ean_13": "6223456789013", "code_128": "4321"}
        self.assertEqual(len(self.out["onDark"]), 8)
        for name, codes in self.out["onDark"].items():
            kind = name.rsplit("-", 1)[0]
            with self.subTest(name=name):
                self.assertEqual(codes, [{"raw": says[kind], "format": kind}])

    def test_a_half_read_code_is_never_taken_for_a_barcode(self):
        p = self.out["plausible"]
        for good in ("ean13", "upc", "ean8", "gtin14", "gs1", "ownLabel"):
            self.assertTrue(p[good]["ok"], good)
        self.assertEqual(p["tenDigits"], {"ok": False, "reason": "length"})
        self.assertEqual(p["empty"], {"ok": False, "reason": "empty"})

    def test_the_programs_own_short_label_is_read_and_a_cut_number_is_not(self):
        """The label carries the item code (4321) as Code 128, which checks itself. ITF does not: a piece of a long
        code reads as a short one there, and could be another item's code."""
        p = self.out["plausible"]
        self.assertEqual(p["shopLabel"], {"ok": True})
        self.assertEqual(p["shortItf"], {"ok": False, "reason": "length"})


class TestTheBundledCopyIsInsideTheProgram(unittest.TestCase):
    """No CDN and no download: the reader and its licence ship with the program."""

    def test_the_library_and_its_licence_are_in_the_program(self):
        vendor = WEB / "vendor" / "zxing-wasm"
        self.assertTrue((vendor / "LICENSE").is_file())
        self.assertIn("MIT License", (vendor / "LICENSE").read_text(encoding="utf-8"))
        self.assertTrue((vendor / "reader" / "index.js").is_file())
        wasm = vendor / "reader" / "zxing_reader.wasm"
        self.assertTrue(wasm.is_file())
        self.assertGreater(wasm.stat().st_size, 500_000)           # the real reader build, not a stub
        self.assertIn("zxing_reader.wasm", (vendor / "reader" / "index.js").read_text(encoding="utf-8"))

    def test_the_engine_never_loads_anything_from_the_internet(self):
        js = (WEB / "barcode-engine.js").read_text(encoding="utf-8")
        # not one absolute address in the reader: every file it loads is resolved beside the script itself
        self.assertNotIn("http://", js)
        self.assertNotIn("https://", js)
        self.assertIn("vendor/zxing-wasm/reader/index.js", js)
        self.assertIn("vendor/zxing-wasm/reader/zxing_reader.wasm", js)
        # the one way in: a dynamic import of the vendored module, from this program's own address
        self.assertEqual(js.count("import("), 1)
