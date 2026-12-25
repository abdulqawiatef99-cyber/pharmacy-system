// The program's one barcode reader. The camera on the sale screen, the purchase invoice and the stock count all
// read through here, and every code it reads goes to the same place the keyboard scanner's code goes (scan.js's
// onScan): the camera is a second way in, not a second flow.
//
// Two decoders behind one interface:
//   - the browser's own BarcodeDetector, when it exists and can do the formats we need;
//   - otherwise zxing-wasm, kept inside the program in app/web/vendor/zxing-wasm (MIT, its LICENSE beside it) and
//     loaded from this program only. No CDN, no network, works offline.
//
// Three traps this file exists to avoid:
//   1. new BarcodeDetector({formats}) THROWS NotSupportedError when one listed format is unknown to it; it does
//      not skip it. So the detector is only ever given the intersection of what we want and what
//      getSupportedFormats() says it has, and a detector that throws still leaves a working scanner.
//   2. A detector without data_matrix reads nothing from a medicine box and still looks like it works (that was
//      the stock-count bug this replaces). The native detector is used only if it can read data_matrix; if it
//      cannot, the bundled reader does, because that is the code the pharmacy actually needs.
//   3. No path ends with no scanner: absent detector, a detector that throws, a native read that fails at run
//      time, or a native detector that lists nothing usable all end at the bundled reader.
//
//   const stop = await PharmBarcode.watch(video, { onCode: (code, format) => addByCode(code),
//                                                  onUnreadable: () => toast("الكود مش مقروء…", true) });
//   const codes = await PharmBarcode.detectFrame(canvas);        // [{raw, format}]
//   PharmBarcode.plausible("1234567890");                        // {ok: false, reason: "length"}
//
// A classic script like scan.js: index.html loads it before app.js, and it needs no import map.
(() => {
// The formats the shop's own codes use: the five the stock count read before (a box's EAN/UPC, the supplier's
// Code 128, a QR on a leaflet), the DataMatrix on a medicine box, and the two 2D codes a leaflet or a label may
// carry. A scanner's GS1 code is one of these: GS1 DataMatrix arrives as data_matrix, GS1-128 as code_128.
const FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "itf", "codabar",
  "qr_code", "data_matrix", "pdf417", "aztec"];
// zxing-wasm's names for the same formats (its BarcodeFormat list), and back again for the answer.
const TO_ZXING = { ean_13: "EAN13", ean_8: "EAN8", upc_a: "UPCA", upc_e: "UPCE", code_128: "Code128",
  code_39: "Code39", itf: "ITF", codabar: "Codabar", qr_code: "QRCode", data_matrix: "DataMatrix",
  pdf417: "PDF417", aztec: "Aztec" };
const FROM_ZXING = Object.fromEntries(Object.entries(TO_ZXING).map(([ours, theirs]) => [theirs, ours]));

// Where this script was loaded from. The vendored files sit beside it, so a copy of the program under any path
// (the pharmacy PC, a phone on the shop's network, a test) finds its own reader without a hard-coded /static.
const SELF = (typeof document !== "undefined" && document.currentScript && document.currentScript.src) || "";

// A test, or a second deployment, may point the engine somewhere else before the first read.
//   globalThis.PharmBarcodeConfig = { baseUrl, moduleUrl, wasmUrl, BarcodeDetector }
const cfg = () => (typeof globalThis !== "undefined" && globalThis.PharmBarcodeConfig) || {};
const vendorUrl = (path) => {
  const c = cfg();
  if (path.endsWith(".wasm") && c.wasmUrl) return c.wasmUrl;
  if (path.endsWith(".js") && c.moduleUrl) return c.moduleUrl;
  // this program's own address: the script's, or the page's. Never another site's, never a download.
  return new URL(path, c.baseUrl || SELF || (typeof location !== "undefined" ? location.href : "")).href;
};
const nativeDetector = () => cfg().BarcodeDetector || (typeof globalThis !== "undefined" ? globalThis.BarcodeDetector : null);

let chosen = null;            // the promise of {engine, formats}, decided once
let bundled = null;           // the promise of the zxing-wasm module, loaded once
let readerCache = null;       // the detector for one format list
let lastError = null;

// What the native detector can do, as a promise of the usable format list, or null when it is no use to us.
async function nativeFormats(formats) {
  const Native = nativeDetector();
  if (typeof Native !== "function") return null;                 // Firefox, Safari: no BarcodeDetector at all
  let supported;
  try {
    supported = await Native.getSupportedFormats();
  } catch {
    return null;                                                 // a detector that cannot say what it reads is no use
  }
  if (!Array.isArray(supported)) return null;
  const usable = formats.filter((f) => supported.includes(f));
  // trap 2: without data_matrix the pharmacy's own medicine boxes cannot be read, so the bundled reader does it
  if (formats.includes("data_matrix") && !usable.includes("data_matrix")) return null;
  return usable.length ? usable : null;                          // trap 1: never hand it a format it does not have
}

async function choose(formats) {
  const native = await nativeFormats(formats);
  return native ? { engine: "native", formats: native } : { engine: "bundled", formats: [...formats] };
}

// Which decoder reads a code, and with which formats. Decided once; a native reader that fails at run time is
// replaced by the bundled one, so a scan always has somewhere to go.
function plan(formats = FORMATS) {
  if (!chosen) chosen = choose(formats);
  return chosen;
}

async function loadBundled() {
  if (!bundled) {
    bundled = (async () => {
      const mod = await import(vendorUrl("vendor/zxing-wasm/reader/index.js"));
      // the module asks for "zxing_reader.wasm" by name: it is the copy beside this script, never a download
      mod.prepareZXingModule({
        overrides: { locateFile: (path, prefix) => (/\.wasm$/i.test(path)
          ? vendorUrl("vendor/zxing-wasm/reader/zxing_reader.wasm") : prefix + path) },
      });
      return mod;
    })().catch((err) => { bundled = null; throw err; });
  }
  return bundled;
}

// One frame as ImageData. A phone camera hands over a video at its own size: reading it at that size keeps a
// small dense DataMatrix readable, so nothing is scaled down here. `part` = {x, y, w, h} of the source: only what the
// person sees of the picture is read, so a box behind the one in his hand is not sold, and there is less to read.
function frameOf(source, part) {
  if (!source) return null;
  if (typeof ImageData !== "undefined" && source instanceof ImageData) return source;
  const w = source.videoWidth || source.naturalWidth || source.width || 0;
  const h = source.videoHeight || source.naturalHeight || source.height || 0;
  if (!w || !h || typeof document === "undefined") return source;   // already pixels, or nothing to draw on
  const at = part && part.w > 0 && part.h > 0 ? part : { x: 0, y: 0, w, h };
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(at.w); canvas.height = Math.round(at.h);
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(source, at.x, at.y, at.w, at.h, 0, 0, canvas.width, canvas.height);
  return ctx.getImageData(0, 0, canvas.width, canvas.height);
}

// The same picture with its light and its dark turned over. Some boxes print their code white on black, or white on blue: the
// reader inside an Android phone knows none of them, and the bundled one knows the square ones but not the lines.
function turnedOver(frame) {
  if (!frame || !frame.data) return frame;                         // nothing to turn: a stand-in of a test
  const data = frame.data.slice(), dots = new Uint32Array(data.buffer, 0, data.length >> 2);
  for (let i = 0; i < dots.length; i += 1) dots[i] ^= 0x00ffffff;  // red, green and blue; the fourth byte is not a colour
  return typeof ImageData !== "undefined" ? new ImageData(data, frame.width, frame.height)
    : { data, width: frame.width, height: frame.height };
}
// What is believed of a picture turned over: the codes that check themselves. A cut piece of any print reads as an ITF or a
// Codabar now and then, and a picture turned over is one more chance for it.
const ON_DARK = ["ean_13", "upc_a", "code_128", "qr_code", "data_matrix", "aztec"];

// What a code says, the same from both readers: the separator of a GS1 code is one character (the bundled reader writes it
// «<GS>» in a code that does not say it is GS1), and the mark some readers put before the first field is not part of it.
const said = (text) => String(text ?? "").replaceAll("<GS>", "\x1d").replace(/^\x1d+/, "");

// where a code stands in the picture and how long it is (null when the decoder does not say), and how far from the middle:
// a code of no known place counts as the middle
const placed = (points, frame) => {
  const p = (points || []).filter((c) => c && Number.isFinite(c.x) && Number.isFinite(c.y));
  if (!p.length || !frame || !frame.width) return { at: null, off: 0 };
  const x = p.reduce((t, c) => t + c.x, 0) / p.length, y = p.reduce((t, c) => t + c.y, 0) / p.length;
  return { at: { x, y, long: Math.max(...p.map((c) => Math.hypot(c.x - p[0].x, c.y - p[0].y))) },
    off: Math.hypot(x - frame.width / 2, y - frame.height / 2) };
};
const results = (list, frame) => (list || []).filter((r) => r.isValid !== false)
  .map((r) => ({ raw: said(r.text), format: FROM_ZXING[r.format] || r.format, ...placed(r.position && Object.values(r.position), frame) }));
const plain = (codes) => codes.map(({ raw, format }) => ({ raw, format }));

// The reader for one format list: a native detector or the bundled module, created once and reused for every
// frame (a new detector per frame would cost more than the read itself).
async function reader(formats = FORMATS) {
  const key = formats.join(",");
  const p = await plan(formats);
  if (readerCache && readerCache.key === key && readerCache.engine === p.engine) return readerCache;
  if (p.engine === "native") {
    try {
      const Native = nativeDetector();
      readerCache = { key, engine: "native", formats: p.formats, det: new Native({ formats: [...p.formats] }) };
      return readerCache;
    } catch (err) {
      // trap 3: a detector that refuses to be built (NotSupportedError on a format it claimed) leaves us the
      // bundled reader, and the plan is rewritten so nothing tries the native one again
      lastError = err;
      chosen = Promise.resolve({ engine: "bundled", formats: [...formats] });
    }
  }
  readerCache = { key, engine: "bundled", formats: [...formats], mod: await loadBundled() };
  return readerCache;
}

// Reads every code in one frame, and one with nothing in it once more turned over. Never guesses: a frame with no readable
// code answers with an empty list.
const detectFrame = async (source, formats = FORMATS) => {
  const codes = await readFrame(source, formats);
  return plain(codes.length ? codes : await readFrame(source, formats, undefined, true));
};
// the same for one way of reading, with the distance of each code from the middle, the nearest first. onDark: the picture turned over
async function readFrame(source, formats, part, onDark = false) {
  const r = await reader(formats);
  let codes;
  if (r.engine === "native") {
    try {
      const frame = onDark ? turnedOver(frameOf(source, part)) : frameOf(source, part);
      codes = ((await r.det.detect(frame)) || []).map((c) => ({ raw: said(c.rawValue), format: c.format, ...placed(c.cornerPoints, frame) }));
    } catch (err) {
      lastError = err;                                   // trap 3: the native read failed; the bundled one takes over
      chosen = Promise.resolve({ engine: "bundled", formats: [...formats] });
      readerCache = null;
      return readFrame(source, formats, part, onDark);
    }
  } else {
    const input = onDark ? turnedOver(frameOf(source, part)) : frameOf(source, part);
    if (!input) return [];
    codes = results(await r.mod.readBarcodes(input, {
      formats: r.formats.map((f) => TO_ZXING[f]).filter(Boolean), maxNumberOfSymbols: 4 }), input);
  }
  return (onDark ? codes.filter((c) => ON_DARK.includes(c.format)) : codes).sort((a, b) => a.off - b.off);
}

// A still picture (a file, a Blob, the bytes of a PNG): for a one-off read and for the tests. The bundled reader
// decodes the picture itself; the native one takes an ImageBitmap of it.
async function detectImage(source, formats = FORMATS) {
  const r = await reader(formats);
  if (r.engine === "native") {
    const bitmap = typeof Blob !== "undefined" && source instanceof Blob ? await createImageBitmap(source) : source;
    const codes = await r.det.detect(bitmap);
    return (codes || []).map((c) => ({ raw: said(c.rawValue), format: c.format }));
  }
  return plain(results(await r.mod.readBarcodes(source, {
    formats: r.formats.map((f) => TO_ZXING[f]).filter(Boolean), maxNumberOfSymbols: 4 })));
}

// The box a code stands on: a medicine box carries its number twice, in lines (EAN-13) and in the square code (a GS1
// code with the same number inside), and the two are one box. Anything else is itself.
function boxOf(raw) {
  const s = String(raw == null ? "" : raw).trim();
  const gtin = (s.match(/\(01\)(\d{14})/) || s.match(/^(?:\](?:d2|Q3|C1))?01(\d{14})/) || s.match(/^(\d{8,14})$/) || [])[1];
  return gtin ? gtin.replace(/^0+/, "") : s;
}

// Of the codes of one number in sight (the nearest the middle first), the one to take: the square one printed beside the
// lines, which knows the expiry and the batch too. Two boxes of one item may stand side by side with two expiries: when two
// codes of a kind are seen, or the square one is farther than such a print is, the code in the middle speaks for itself.
function ofOneBox(codes) {
  const squares = codes.filter((c) => c.format === "data_matrix"), lines = codes.filter((c) => c.format !== "data_matrix");
  if (squares.length !== 1 || lines.length > 1) return codes[0];
  const [s] = squares, [l] = lines;
  return l && l.at && s.at && Math.hypot(l.at.x - s.at.x, l.at.y - s.at.y) > 1.5 * l.at.long ? codes[0] : s;
}

// Is this what a code should look like, before anything is searched for it? A number is a barcode only at a
// length barcodes have (8 EAN-8, 12 UPC-A, 13 EAN-13, 14 GTIN-14); anything else is a half-read code, and
// searching for it would put a wrong item in front of the cashier. A GS1 code and the shop's own letters-and-
// digits labels are taken as they are. The program's own label carries the item code, often 3 to 5 digits, as
// Code 128: that symbol has a check character of its own, so a short number read from it was read whole.
const CODE_LENGTHS = [8, 12, 13, 14];
function plausible(raw, format = "") {
  const s = String(raw == null ? "" : raw).trim();
  if (!s) return { ok: false, reason: "empty" };
  if (/\(\d{2}\)/.test(s) || /^01\d{14}/.test(s)) return { ok: true };     // GS1 element string, bracketed or not
  if (format === "code_128") return { ok: true };
  if (/^\d+$/.test(s)) return CODE_LENGTHS.includes(s.length) ? { ok: true } : { ok: false, reason: "length" };
  return { ok: true };                                                    // the shop's own labels carry letters
}

// Watches a playing <video> until the first code, then stops by itself. The screen owns the stream: it opens the
// camera, and closes it when this stop() is called. Nothing here keeps trying for ever: with no code by
// timeoutMs the reader stops and says so, so a camera that cannot see the code never freezes the screen.
//   many: one box after another without stopping. A box held before the camera is one box however long it is held: its
//   code is taken again only after the camera has been without it for againMs. A box that stood beside it (on the counter
//   behind, when the hand shakes) waits too: it is taken when the one before it has been away that long and it is the one
//   in the middle. The time limit starts again at each code.
//   held: the code read just before this reading began: the same box, still before the camera, is not a new one.
//   A code printed white on a dark box: of three pictures with nothing in them the third is read turned over, and a code found that
//   way goes on being read that way. Never while a box he has just sold may still be in his hand (againMs): it is read as it was, for a
//   picture spent on the other way is a moment without it, and a box missed for long enough is sold twice.
//   A box held from the reading before is looked for both ways until it is seen: white on dark, it would be missed the same way.
//   part: () => {x, y, w, h}, what the person sees of the picture.
async function watch(video, { onCode, onUnreadable, onError, timeoutMs = 10000, formats = FORMATS, everyMs = 150,
  many = false, againMs = 1200, held = null, part } = {}) {
  let stopped = false, timer = null, deadline = null, onDark = false, empty = 0;
  const seen = new Map(), beside = new Set();            // the boxes handed over, and when each was seen last; those that only stood beside one
  let unmet = held ? boxOf(held) : null, looks = 0;       // the held box until this reading has seen it: how it is printed is not known yet
  if (held) seen.set(unmet, Date.now());
  const stop = () => {
    if (stopped) return;
    stopped = true;
    if (timer) clearTimeout(timer);
    if (deadline) clearTimeout(deadline);
    timer = deadline = null;
  };
  const fail = (err) => { lastError = err; stop(); if (onError) onError(err); };
  const limit = () => {
    if (deadline) clearTimeout(deadline);
    deadline = setTimeout(() => { if (!stopped) { stop(); if (onUnreadable) onUnreadable(); } }, timeoutMs);
  };
  limit();
  const tick = async () => {
    if (stopped) return;
    try {
      const codes = await readFrame(video, formats, part && part(), onDark);
      if (stopped) return;
      const now = Date.now();
      if (unmet) {                                          // it is not away before it was looked for both ways, however slow the phone is
        if (looks < 3) seen.set(unmet, now);
        looks += 1;
        if (codes.some((c) => boxOf(c.raw) === unmet)) unmet = null;
      }
      const here = (box) => now - (seen.get(box) ?? -Infinity) < againMs;
      if (!codes.length) { if (!(many && [...seen.keys()].some((box) => box !== unmet && here(box)))) { empty += 1; onDark = empty % 3 === 2; } } else {
        empty = 0;
        const mine = boxOf(codes[0].raw), code = ofOneBox(codes.filter((c) => boxOf(c.raw) === mine));      // the box nearest the middle
        const again = many && (here(mine) || (beside.has(mine) && [...seen.keys()].some(here)));
        for (const box of new Set(codes.map((c) => boxOf(c.raw)))) {
          if (here(box) || (box === mine && !again)) { seen.set(box, now); beside.delete(box); } else { seen.delete(box); beside.add(box); }
        }
        if (!again) {
          if (many) limit(); else stop();
          try { navigator.vibrate?.(30); } catch { /* a phone that does not vibrate still reads the code */ }
          if (onCode) onCode(code.raw, code.format);
        }
        if (!many) return;
      }
    } catch (err) {
      if (!stopped) fail(err);        // the reading already ended (time limit, or the screen closed): it was told once
      return;
    }
    if (!stopped) timer = setTimeout(tick, everyMs);
  };
  timer = setTimeout(tick, 0);
  return { stop, get engine() { return readerCache ? readerCache.engine : null; }, get stopped() { return stopped; } };
}

// The whole engine, as the screens and the tests see it.
globalThis.PharmBarcode = { FORMATS, CODE_LENGTHS, plan, detectFrame, detectImage, plausible, boxOf, watch,
  get lastError() { return lastError; },
  // a test (or a reload after an update) starts from a clean sheet: nothing is decided or loaded yet
  reset() { chosen = null; bundled = null; readerCache = null; lastError = null; } };
})();
