"""U4-22: the shared scan detector (app/web/scan.js) tells a scanner's burst from a person's typing by key timing.
A scan from any field reaches onScan and leaves the field as it was; a person's typing is never taken."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "app" / "web"

HARNESS = r"""
require(process.argv[1]);
const { createScanDetector } = globalThis.PharmScan;
class Field {
  constructor(value = "", type = "text") { this.tagName = "INPUT"; this.type = type; this.value = value; this.isConnected = true;
    this.selectionStart = value.length; this.selectionEnd = value.length; this.events = []; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  setRangeText(t, s, e) { this.value = this.value.slice(0, s) + t + this.value.slice(e); this.selectionStart = this.selectionEnd = s + t.length; }
  dispatchEvent(ev) { this.events.push(ev.type); }
}
globalThis.Event = class { constructor(type) { this.type = type; } };
const timers = [];
const run = (keys, field, opts = {}) => {
  const scans = [], passed = [], valueAtKey = {}, waits = [];
  const d = createScanDetector({ onScan: (c) => scans.push(c), setTimer: (f, ms) => { timers.push(f); waits.push(ms); return timers.length; },
    clearTimer: (id) => { timers[id - 1] = null; }, ...opts });
  for (const [key, t, extra = {}] of keys) {
    let prevented = false;
    const target = extra.target || field;
    const e = { key, timeStamp: t, target, ctrlKey: !!extra.ctrl, repeat: !!extra.repeat,
      preventDefault() { prevented = true; }, stopImmediatePropagation() {} };
    d.keydown(e);
    if (!prevented && key.length > 1) valueAtKey[key] = target.value;
    if (!prevented) { passed.push(key); if (key.length === 1 && !extra.ctrl) target.setRangeText(key, target.selectionStart, target.selectionEnd); }
  }
  timers.splice(0).forEach((f) => f && f());           // let any pending "burst ended" timer fire
  return { scans, passed, value: field.value, events: field.events, valueAtKey, waited: waits.at(-1) };
};
const burst = (code, start = 1000, step = 5) => [...[...code].map((c, i) => [c, start + i * step]), ["Enter", start + code.length * step]];
const typed = (text, start = 1000, step = 150) => [...[...text].map((c, i) => [c, start + i * step]), ["Enter", start + text.length * step]];
// Codex P1 on #462: a mouse click (pointerdown) or the focus leaving gives held typing back at once
const viaInstall = (() => {
  const L = {}, target = { addEventListener: (t, f) => { (L[t] ||= []).push(f); }, removeEventListener() {} };
  const f = new Field("x");
  const stop = PharmScan.installScanDetector({ onScan: () => {}, setTimer: () => 1, clearTimer: () => {} }, target);
  for (const [key, t] of [["a", 1000], ["b", 1005]]) {
    let prevented = false;
    L.keydown.forEach((h) => h({ key, timeStamp: t, target: f, preventDefault() { prevented = true; }, stopImmediatePropagation() {} }));
    if (!prevented) f.setRangeText(key, f.selectionStart, f.selectionEnd);
  }
  const held = f.value;
  (L.pointerdown || []).forEach((h) => h({ target: {} }));
  const afterClick = f.value;
  L.keydown.forEach((h) => h({ key: "c", timeStamp: 2000, target: f, preventDefault() {}, stopImmediatePropagation() {} }));
  f.setRangeText("c", f.selectionStart, f.selectionEnd);
  L.keydown.forEach((h) => h({ key: "d", timeStamp: 2004, target: f, preventDefault() {}, stopImmediatePropagation() {} }));
  const held2 = f.value;
  // Codex P2 on #462: the focus moving by script (an added item focuses the search box) does not end a scan
  (L.focusout || []).forEach((h) => h({ target: f }));
  const afterBlur = f.value;
  L.keydown.forEach((h) => h({ key: "e", timeStamp: 2008, target: {}, preventDefault() {}, stopImmediatePropagation() {} }));
  const held3 = f.value;
  stop.flush?.();
  return { held, afterClick, held2, afterBlur, held3, afterFlush: f.value };
})();
// text that reaches the field without a key event (an on-screen keyboard, an input method) is never taken back
const insertedBetween = (() => {
  const f = new Field("شارع");
  const d = createScanDetector({ onScan: () => {}, setTimer: () => 1, clearTimer: () => {} });
  const key = (k, t) => { let prevented = false; d.keydown({ key: k, timeStamp: t, target: f, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (!prevented) f.setRangeText(k, f.selectionStart, f.selectionEnd); };
  key(" ", 1000);
  f.setRangeText("التجربة", f.selectionStart, f.selectionEnd);   // no keydown for these
  key(" ", 1004); key("7", 1008);
  d.release();
  return f.value;
})();
// Codex P2 on #462: a scan over a selected amount in a number box (the browser shows no selection there)
const overSelected = (() => {
  const f = new Field("5", "number"); f.selectionStart = f.selectionEnd = null;
  f.setSelectionRange = () => {}; f.setRangeText = () => { throw new Error("number box"); };
  const scans = [];
  const d = createScanDetector({ onScan: (c) => scans.push(c), setTimer: () => 1, clearTimer: () => {} });
  [..."6221043010366"].forEach((k, i) => { let prevented = false;
    d.keydown({ key: k, timeStamp: 1000 + i * 4, target: f, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (!prevented) f.value = i === 0 ? k : f.value + k; });       // the first key replaces the selected «5»
  d.keydown({ key: "Enter", timeStamp: 1060, target: f, preventDefault() {}, stopImmediatePropagation() {} });
  return { scans, value: f.value };
})();
// Codex P2 on #462 (8d714e0): a person replacing a selected amount fast gets the replacement back, not appended
const replacedFast = (() => {
  const f = new Field("5", "number"); f.selectionStart = f.selectionEnd = null;
  f.setSelectionRange = () => {}; f.setRangeText = () => { throw new Error("number box"); };
  let fire = null;
  const d = createScanDetector({ onScan: () => {}, setTimer: (fn) => { fire = fn; return 1; }, clearTimer: () => {} });
  [["1", 1000], ["5", 1025]].forEach(([k, t], i) => { let prevented = false;
    d.keydown({ key: k, timeStamp: t, target: f, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (!prevented) f.value = i === 0 ? k : f.value + k; });
  fire?.();                                                       // the pause: the burst was a person
  return f.value;
})();
// Codex P2 on #462 (d8d3e13): the caret before or inside an amount in a number box
const numberBox = (value, keys, place, gapMs, enter) => {
  const f = new Field(value, "number"); f.selectionStart = f.selectionEnd = null;
  f.setSelectionRange = () => {}; f.setRangeText = () => { throw new Error("number box"); };
  let fire = null; const scans = [];
  const d = createScanDetector({ onScan: (c) => scans.push(c), setTimer: (fn) => { fire = fn; return 1; }, clearTimer: () => {} });
  let at = place;
  [...keys].forEach((k, i) => { let prevented = false;
    d.keydown({ key: k, timeStamp: 1000 + i * gapMs, target: f, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (!prevented) { f.value = f.value.slice(0, at) + k + f.value.slice(at); at += 1; } });
  if (enter) d.keydown({ key: "Enter", timeStamp: 1000 + keys.length * gapMs, target: f, preventDefault() {}, stopImmediatePropagation() {} });
  else fire?.();
  return { scans, value: f.value };
};
const caretBefore = numberBox("5", "6221043010366", 0, 4, true);
const caretInside = numberBox("15", "6221043010366", 1, 4, true);
const typedBefore = numberBox("5", "12", 0, 25, false);
// Codex P2 on #462 (e0bfcad): a list box keeps its own first-letter choice; a scan puts the old option back
const listBox = (keys, gapMs, enter) => {
  const sel = { tagName: "SELECT", selectedIndex: 0, isConnected: true, events: [], dispatchEvent(ev) { this.events.push(ev.type); } };
  const scans = []; let fire = null;
  const d = createScanDetector({ onScan: (c) => scans.push(c), setTimer: (fn) => { fire = fn; return 1; }, clearTimer: () => {} });
  const passed = [];
  [...keys].forEach((k, i) => { let prevented = false;
    d.keydown({ key: k, timeStamp: 1000 + i * gapMs, target: sel, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (!prevented) { passed.push(k); sel.selectedIndex = 2; sel.events.push("change"); } });   // type-ahead moved it
  if (enter) d.keydown({ key: "Enter", timeStamp: 1000 + keys.length * gapMs, target: sel, preventDefault() {}, stopImmediatePropagation() {} });
  else fire?.();
  return { scans, passed, index: sel.selectedIndex, events: sel.events };
};
const listTyped = listBox("ف", 0, false);
const listScanned = listBox("6221043010366", 4, true);
const out = { viaInstall, insertedBetween, overSelected, replacedFast, caretBefore, caretInside, typedBefore, listTyped, listScanned,
  scanInDiscount: run(burst("6223001234567"), new Field("5")),
  scanShortCode: run(burst("1234"), new Field("")),
  personTyping: run(typed("100"), new Field("")),
  fastPairThenSlow: run([["1", 1000], ["0", 1020], ["0", 1300], ["Enter", 1500]], new Field("")),
  fastButNoEnter: run([["4", 1000], ["5", 1005], ["6", 1010]], new Field("ab")),
  tooShort: run([["4", 1000], ["5", 1005], ["Enter", 1010]], new Field("")),
  skipped: run(burst("6223001234567"), new Field(""), { skip: () => true }),
  numpadRoll: run([["1", 1000], ["5", 1028], ["0", 1055], ["Enter", 1080]], new Field("")),
  focusMoves: (() => { const q = new Field(""); q.id = "posQ"; const f = new Field("");
    const keys = [...burst("6221043010366")].map(([k, t], i) => [k, t, i >= 4 ? { target: q } : {}]);
    return run(keys, f, { skip: (el) => el.id === "posQ" }); })(),
  gs1Separator: run([..."0106221043010359"].map((c, i) => [c, 1000 + i * 4]).concat([["Control", 1066], ["]", 1067, { ctrl: true }],
    ..."10ABC".split("").map((c, i) => [c, 1070 + i * 4]), ["Enter", 1092]]), new Field("5", "number")),
  keyRepeat: run([["1", 1000], ["1", 1033, { repeat: true }], ["1", 1066, { repeat: true }], ["Enter", 1090]], new Field("")),
  fastThenF9: run([["a", 1000], ["b", 1005], ["c", 1010], ["F9", 1015]], new Field("x")),
  inactive: run(burst("6223001234567"), new Field(""), { active: () => false }),
};
// one stop inside a code, before each of its keys and before Enter: at a wired scanner's pace, and at a slow one's
const stopped = (code, step, stop, value = "5") => [...code, "Enter"].map((_, cut) => cut).slice(1).map((cut) => {
  const keys = burst(code, 1000, step).map(([k, t], i) => [k, i >= cut ? t - step + stop : t]);
  const o = run(keys, new Field(value)); return [o.scans.join("+"), o.value, o.passed.includes("Enter")]; });
Object.assign(out, { stopLong: stopped("6220000000044", 6, 60), stopShort: stopped("70044", 6, 60), stopLonger: stopped("6220000000044", 6, 250), stopSlow: stopped("6220000000044", 20, 60),
  stopShortLonger: stopped("70044", 6, 250), stopLongest: stopped("6220000000044", 6, 900), stopShortLongest: stopped("70044", 6, 900), stopTwice: run([..."6220000000044"].map((c, i) => [c, 1000 + i * 6 + (i >= 4 ? 90 : 0) + (i >= 9 ? 120 : 0)]).concat([["Enter", 1288]]), new Field("5")),
  // a person: at 90 ms a key, a pair that rolled off two fingers in the middle, and Enter; three at once, and Enter a moment later
  personQuick: run(typed("1500", 1000, 90), new Field("")), personPair: run([["1", 1000], ["5", 1090], ["0", 1100], ["0", 1190], ["Enter", 1280]], new Field("")),
  personName: run([["م", 1000], ["ح", 1080], ["م", 1090], ["د", 1170], ["ي", 1250], ["ن", 1330], [" ", 1410]], new Field("")), personRoll: run([["1", 1000], ["5", 1028], ["0", 1055], ["Enter", 1140]], new Field("")),
  // two pairs rolled off two fingers in one number; a slower pair, and a key a moment later, which is in the field at once
  // a keyboard's «000» key sends three zeros at once: by itself, after a figure (how long after, and how long until Enter), and with no Enter
  zeros: [60, 90, 200].flatMap((after) => [20, 40, 60, 100, 200].map((enter) => { const o = run([["5", 1000], ["0", 1000 + after], ["0", 1001 + after], ["0", 1003 + after], ["Enter", 1003 + after + enter]], new Field("")); return [o.scans.join("+"), o.value, o.passed.includes("Enter")]; })),
  zerosAlone: run([["0", 1000], ["0", 1001], ["0", 1003]], new Field("5")), noEnter: run([["1", 1000], ["0", 1005], ["0", 1010]], new Field("5")),
  stopThree: run([..."6220000000044"].map((c, i) => [c, 1000 + i * 6 + [4, 7, 10].filter((at) => i >= at).length * 100]).concat([["Enter", 1378]]), new Field("5")),
  // three keys rolled at once, and the rest at a hand's pace; and three figures, then Enter a moment later
  personStart: run([["1", 1000], ["2", 1009], ["3", 1018], ["4", 1130], ["5", 1250], ["Enter", 1330]], new Field("")), personThree: run([["1", 1000], ["2", 1009], ["3", 1018], ["Enter", 1078]], new Field("")),
  personStartEnd: run([["1", 1000], ["2", 1009], ["3", 1018], ["4", 1130], ["5", 1250], ["Enter", 1259]], new Field("")), personPairEnd: run([["3", 1000], ["1", 1010], ["2", 1100], ["Enter", 1110]], new Field("")),
  personPhone: run([["0", 1000], ["1", 1009], ["0", 1018], ..."12345678".split("").map((c, i) => [c, 1130 + i * 110]), ["Enter", 2010]], new Field("")),
  personPairs: run([["1", 1000], ["5", 1090], ["0", 1100], ["0", 1190], ["7", 1200], ["Enter", 1290]], new Field("")), personRollOn: run([["1", 1000], ["5", 1028], ["0", 1100], ["Enter", 1250]], new Field("")) });
// the search reads its own scans; a box of the program opens over the screen before the key at `cut` (Enter is the last one), and the screen is not active behind it unless it is the legal warning
const opens = (keys, cut, { behind = true, value = "", other = "", click = -1 } = {}) => {
  const q = new Field(value), over = new Field(""), scans = []; q.id = "posQ"; over.id = other; let open = false, passed = [];
  const d = createScanDetector({ onScan: (c, el, at, end) => scans.push(end === c ? c : `${c} (${end})`), active: () => behind || !open, skip: (el) => /Q$/.test(el.id), setTimer: (f) => { timers.push(f); return timers.length; }, clearTimer: (id) => { timers[id - 1] = null; } });
  let down = [];                                      // the keys that will be let go, each at its time (`held`: how long it is down; without it nobody hears it let go)
  keys.forEach(([key, t, extra = {}], i) => { down = down.filter(([k, at]) => at > t || d.keyup?.({ key: k, timeStamp: at })); if (extra.held != null) down.push([key, t + extra.held]);
    if (i === cut) open = true; if (i === click) d.release(); const target = open ? over : q; let prevented = false;
    d.keydown({ key, timeStamp: t, target, ctrlKey: !!extra.ctrl, repeat: !!extra.repeat, preventDefault() { prevented = true; }, stopImmediatePropagation() {} });
    if (prevented) return; if (key.length === 1 && !extra.ctrl) target.setRangeText(key, target.selectionStart, target.selectionEnd); if (target === over) passed.push(key); });
  timers.splice(0).forEach((f) => f && f());
  opens.typed = over.value;                            // what stands in the box that opened
  return [scans.join("+"), q.value, passed.join(""), q.events.includes("input")];
};
const BOX = burst("6220000000044", 1000, 6), hand = typed("alph", 100).slice(0, -1);
Object.assign(out, { opensLegal: BOX.map((_, i) => i).slice(1).map((cut) => opens(BOX, cut)), opensOther: [1, 2, 4, 5].map((cut) => opens(burst("70044", 1000, 6), cut, { behind: false })),
  opensAfterName: opens([...hand, ...BOX], 13), opensNever: opens(BOX, 99), opensPerson: opens([...hand, ["Enter", 700]], 2),
  // the separator of a square code; the cursor goes to the other search, which reads its own; a key that is held down
  opensSquare: opens([..."0106221043010359"].map((c, i) => [c, 1000 + i * 4]).concat([["Control", 1066], ["]", 1067, { ctrl: true }], ..."10ABC".split("").map((c, i) => [c, 1070 + i * 4]), ["Enter", 1092]]), 20),
  opensRoll: opens([["1", 1000], ["5", 1028], ["0", 1036], ["Enter", 1044]], 2), opensOwn: opens(BOX, 9, { other: "exQ" }), opensHeld: opens([["1", 1000], ...Array.from({ length: 11 }, (_, i) => ["1", 1033 + i * 33, { repeat: true }]), ["Enter", 1390]], 10),
  // a key held down in the search, then a number typed in the box that has opened: it stays there. A quick hand in the search, a click in another box, and a key there: the same
  opensHeldThen: opens([["1", 1000], ...Array.from({ length: 11 }, (_, i) => ["1", 1033 + i * 33, { repeat: true }]), ["5", 1700], ["6", 1900]], 12),
  opensClicked: opens([["1", 1000], ["2", 1010], ["3", 1020], ["7", 1500], ["8", 1700]], 3, { click: 3 }) });
// a stop too long before the code is known for a scanner's, and a box that opens in the stop or in what comes after it: a barcode at 20 ms a key that stops after its second to seventh figure
// (every place of the box from there to the Enter), the shop's own label, and the same with no box at all, where the search reads it
const halted = (code, at, step, ms = 200) => { const keys = [...code].map((c, i) => [c, 1000 + i * step + (i >= at ? ms : 0)]); return [...keys, ["Enter", keys.at(-1)[1] + step]]; };
Object.assign(out, { haltsLong: [2, 3, 4, 5, 6, 7].flatMap((at) => BOX.map((_, i) => i).slice(at).map((cut) => [at, cut, ...opens(halted("6220000000044", at, 20), cut)])),
  haltsShort: [2, 3, 4, 5].map((cut) => opens(halted("70044", 2, 6), cut)), haltsFirst: opens(halted("70044", 1, 6), 2), haltsLone: opens([["7", 1000], ["0", 1006], ["0", 1206], ["4", 1406], ["4", 1412], ["Enter", 1418]], 4), haltsNoBox: opens(halted("6220000000044", 6, 20), 99),
  // figures of a hand, then a whole code: the screen is told where the code begins; and a hand's own figures on both sides of the box are nobody's code
  haltsHand: opens([["1", 1000], ["5", 1030], ...halted("6220000000044", 99, 6).map(([k, t]) => [k, t + 500])], 6), haltsTwoHands: [...opens([["1", 1000], ["5", 1030], ["3", 1700], ["0", 1730], ["Enter", 1900]], 2), opens.typed],
  haltsLate: opens(halted("70044", 2, 6, 1200), 3), haltsTwice: opens(halted("6220000000044", 2, 20).map(([k, t], i) => [k, t + (i >= 4 ? 300 : 0)]), 7),
  // letters, or figures at a hand's pace, right before a scan: the code is the code, and they stay where he typed them
  haltsName: opens([...[..."pana"].map((c, i) => [c, 1000 + i * 25]), ...burst("6220000000044", 1500, 6)], 9), haltsHandShort: opens([["1", 1000], ["5", 1030], ...burst("70044", 1500, 6)], 4) });
// figures of a hand right before the shop's own label: one by one, and nobody hears a key let go; held as a hand holds a key (one, two, a pair rolled at a scanner's pace); before a barcode;
// before a label that stops at its first figures. And a scanner that stops after each of its first two, or while a key is down
const held = (keys, ms) => keys.map(([k, t]) => [k, t, { held: ms }]), two = [["1", 1000], ["2", 1200]], label = held(burst("70044", 1500, 6), 1), late = (at) => held(halted("70044", at, 6).map(([k, t]) => [k, t + 500]), 1);
Object.assign(out, { handOneByOne: [opens([...two, ...burst("70044", 1500, 6)], 4), opens([...two, ["3", 1400], ...burst("70044", 1700, 6)], 5), opens([["1", 1000], ["2", 1090], ...burst("70044", 1390, 6)], 4)],
  handHeld: [[["1", 1000]], two, [["1", 1000], ["5", 1010]]].map((keys) => opens([...held(keys, 80), ...label], keys.length + 2)), handOther: opens([["7", 1000, { held: 80 }], ...held(burst("0044", 1300, 6), 1)], 3),
  handStillOn: opens([["1", 1000, { held: 210 }], ["2", 1200, { held: 400 }], ...label], 4), handBarcode: opens([...held(two, 80), ...held(burst("6220000000044", 1500, 6), 1)], 6),
  handThenStop: [1, 2].flatMap((at) => [two, [["1", 1000], ["5", 1030]]].map((keys) => opens([...held(keys, 80), ...late(at)], 2 + at + 1))),
  haltsEach: opens(held([["7", 1000], ["0", 1200], ["0", 1400], ["4", 1406], ["4", 1412], ["Enter", 1418]], 1), 3), haltsDown: opens([["7", 1000, { held: 204 }], ...held([["0", 1206], ["0", 1212], ["4", 1218], ["4", 1224], ["Enter", 1230]], 1)], 2) });
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "Node not available")
class TestScanDetector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([shutil.which("node"), "-e", "(async () => {" + HARNESS + "})()", str(WEB / "scan.js")],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        cls.out = json.loads(r.stdout.strip().splitlines()[-1])

    def test_scan_from_another_field_never_types_into_it(self):
        o = self.out["scanInDiscount"]
        self.assertEqual(o["scans"], ["6223001234567"])
        self.assertEqual(o["value"], "5")                       # the discount typed before is untouched
        self.assertEqual(o["passed"], ["6"])                    # only the first key reached the field, and was taken back

    def test_short_shop_label_code_is_a_scan(self):
        self.assertEqual(self.out["scanShortCode"]["scans"], ["1234"])
        self.assertEqual(self.out["scanShortCode"]["value"], "")

    def test_person_typing_is_never_taken(self):
        o = self.out["personTyping"]
        self.assertEqual(o["scans"], [])
        self.assertEqual(o["value"], "100")
        self.assertIn("Enter", o["passed"])                     # the person's Enter acts in the field

    def test_a_fast_pair_inside_typing_is_given_back(self):
        o = self.out["fastPairThenSlow"]
        self.assertEqual(o["scans"], [])
        self.assertEqual(o["value"], "100")
        self.assertIn("Enter", o["passed"])

    def test_fast_burst_without_enter_is_given_back(self):
        o = self.out["fastButNoEnter"]
        self.assertEqual(o["scans"], [])
        self.assertEqual(o["value"], "ab456")
        self.assertIn("input", o["events"])                     # listeners see the text that came back

    def test_two_fast_keys_are_not_a_code(self):
        o = self.out["tooShort"]
        self.assertEqual(o["scans"], [])
        self.assertEqual(o["value"], "45")
        self.assertIn("Enter", o["passed"])

    def test_a_fast_numpad_amount_is_never_a_shop_code(self):
        o = self.out["numpadRoll"]                              # review P1: 28 ms rolls on the numpad
        self.assertEqual(o["scans"], [])
        self.assertEqual(o["value"], "150")
        self.assertIn("Enter", o["passed"])

    def test_focus_moving_to_the_search_mid_scan_keeps_the_whole_code(self):
        o = self.out["focusMoves"]
        self.assertEqual(o["scans"], ["6221043010366"])

    def test_gs1_group_separator_does_not_break_the_scan(self):
        o = self.out["gs1Separator"]
        self.assertEqual(len(o["scans"]), 1)
        self.assertTrue(o["scans"][0].startswith("0106221043010359"))
        self.assertEqual(o["value"], "5")                       # the discount box is untouched

    def test_a_held_key_repeating_is_not_a_scan(self):
        o = self.out["keyRepeat"]
        self.assertEqual(o["scans"], [])
        self.assertIn("Enter", o["passed"])

    def test_a_function_key_gives_the_held_text_back_before_it_acts(self):
        o = self.out["fastThenF9"]                              # F9 saves the field's value: it must be all there
        self.assertEqual(o["scans"], [])
        self.assertIn("F9", o["passed"])
        self.assertEqual(o["valueAtKey"]["F9"], "xabc")

    def test_a_click_blur_or_checkout_gives_held_typing_back_at_once(self):
        o = self.out["viaInstall"]
        self.assertEqual((o["held"], o["afterClick"]), ("x", "xab"))      # pointerdown: before the field blurs
        self.assertEqual((o["held2"], o["afterBlur"]), ("xab", "xab"))    # focus moved by script: still held
        self.assertEqual((o["held3"], o["afterFlush"]), ("xab", "xabcde"))  # the sale screen asks before checkout

    def test_scan_over_a_selected_amount_keeps_the_amount_and_the_whole_code(self):
        o = self.out["overSelected"]
        self.assertEqual(o["scans"], ["6221043010366"])
        self.assertEqual(o["value"], "5")

    def test_a_fast_replacement_of_a_selected_amount_is_given_back_as_typed(self):
        self.assertEqual(self.out["replacedFast"], "15")

    def test_scan_with_the_caret_before_or_inside_an_amount(self):
        for case in ("caretBefore", "caretInside"):
            o = self.out[case]
            self.assertEqual(o["scans"], ["6221043010366"], case)
        self.assertEqual(self.out["caretBefore"]["value"], "5")
        self.assertEqual(self.out["caretInside"]["value"], "15")
        self.assertEqual(self.out["typedBefore"]["value"], "125")   # a person's fast typing replayed where it went

    def test_list_box_keeps_its_first_letter_choice_and_a_scan_puts_it_back(self):
        t, sc = self.out["listTyped"], self.out["listScanned"]
        self.assertEqual((t["passed"], t["index"]), (["ف"], 2))      # a person's letter chooses as usual
        self.assertEqual(sc["scans"], ["6221043010366"])
        self.assertEqual(sc["index"], 0)                             # the option chosen before the scan
        self.assertEqual(sc["events"][-1], "change")                 # and the screen is told it is back

    def test_text_inserted_without_keys_is_never_taken(self):
        self.assertEqual(self.out["insertedBetween"], "شارع التجربة 7")

    def test_a_stop_inside_a_code_leaves_it_whole(self):
        """25/12/2026: what came after the stop was read by itself, and «0044» is another item's own code: another medicine went on the bill, with no word."""
        whole, short = ["6220000000044", "5", False], ["70044", "5", False]
        self.assertEqual(self.out["stopLong"], [whole] * 13)
        self.assertEqual(self.out["stopShort"], [short] * 5)
        self.assertEqual((self.out["stopTwice"]["scans"], self.out["stopThree"]["scans"]), (["6220000000044"], ["6220000000044"]))
        # a longer one: whole once three keys have come. Before that the first keys stay in the field, and the rest is a code of nobody's, for it is eleven or twelve digits
        self.assertEqual([o[0] for o in self.out["stopLonger"]], ["220000000044", "20000000044"] + ["6220000000044"] * 11)
        # and however long it is, up to a second (the independent review, 25/12/2026: at 0.4 s it was another medicine again)
        self.assertEqual([o[0] for o in self.out["stopLongest"]], ["220000000044", "20000000044"] + ["6220000000044"] * 11)
        # a short one is waited for less at its Enter: a person's Enter comes a moment after his figures
        for longer in ("stopShortLonger", "stopShortLongest"):
            self.assertEqual(self.out[longer][2:], [short, short, ["", "570044", True]], longer)
        # a slow scanner: known for one at its eighth key. Before that nothing short is ever read out of it
        self.assertEqual([o[0] for o in self.out["stopSlow"]][7:], ["6220000000044"] * 6)
        self.assertTrue(all(len(o[0]) == 0 or len(o[0]) >= 8 for o in self.out["stopSlow"]), self.out["stopSlow"])

    def test_a_person_is_not_a_scanner_that_stops(self):
        for case, value in (("personQuick", "1500"), ("personPair", "1500"), ("personRoll", "150"), ("personPairs", "15007"), ("personRollOn", "150"), ("personName", "محمدين "),
                            ("personStart", "12345"), ("personThree", "123"), ("personStartEnd", "12345"), ("personPairEnd", "312"), ("personPhone", "01012345678")):
            with self.subTest(case):
                o = self.out[case]
                self.assertEqual((o["scans"], o["value"]), ([], value))
                if case != "personName":
                    self.assertIn("Enter", o["passed"])
        self.assertEqual(self.out["personRollOn"]["passed"], ["1", "0", "Enter"])

    def test_a_key_that_sends_three_zeros_is_an_amount(self):
        """«5», the «000» key and Enter a moment later: «000» was taken for a code, and 5 was left where he had typed 5000 (the independent review, 25/12/2026)."""
        self.assertEqual(self.out["zeros"], [["", "5000", True]] * 15)
        # and he sees the zeros at once: only what a machine sent is waited for
        self.assertEqual([(self.out[k]["scans"], self.out[k]["value"], self.out[k]["waited"]) for k in ("zerosAlone", "noEnter")], [([], "5000", 105), ([], "5100", 1000)])

    def test_a_box_that_opens_in_the_middle_of_a_code_leaves_it_whole(self):
        """25/12/2026: the legal warning of one box opened in the middle of the next one's code, typed in the search. Enter closed it unread, and what was left of the code was another item's."""
        self.assertEqual(self.out["opensLegal"], [["6220000000044", "", "", True]] * 13)           # and the search is told that its box is as it was
        self.assertEqual(self.out["opensOther"], [["70044", "", "", True]] * 4)
        self.assertEqual(self.out["opensAfterName"], ["6220000000044", "alph", "", True])          # the letters he had typed there stay
        self.assertEqual(self.out["opensSquare"], ["010622104301035910ABC", "", "", True])
        self.assertEqual(self.out["opensNever"], ["", "6220000000044", "", False])                 # the search reads its own scan, as before, and so does the other one
        self.assertEqual(self.out["opensOwn"], ["", "622000000", "0044Enter", False])
        self.assertEqual(self.out["opensPerson"], ["", "al", "phEnter", False])                    # a hand's keys are where they fell, and a key that is held down is a hand's
        self.assertEqual((self.out["opensRoll"], self.out["opensHeld"][0]), (["", "150", "Enter", True], ""))
        self.assertEqual((self.out["opensHeldThen"], self.out["opensClicked"]), (["", "1" * 12, "56", False], ["", "123", "78", False]))

    def test_a_box_that_opens_in_a_code_with_an_early_stop_leaves_it_whole(self):
        """A slow scanner that stops at its first figures, and the legal warning opens: «0044», what came after the stop, was read by itself, or the code's Enter closed the warning unread."""
        for at, cut, scans, value, passed, _ in self.out["haltsLong"]:
            with self.subTest(at=at, cut=cut):
                self.assertEqual((scans, value, passed), (f"6220000000044 ({'6220000000044'[at:]})", "", "6220000000044"[at] if cut == at else ""))      # the first key after the stop is the warning's, which does nothing with it
        self.assertEqual(self.out["haltsShort"], [["70044 (044)", "", "0", True]] + [["70044 (044)", "", "", True]] * 3)
        self.assertEqual(self.out["haltsFirst"], ["70044 (0044)", "", "", True])                   # one figure alone, and nobody heard its key let go: it may be the scanner's
        self.assertEqual(self.out["haltsLone"], ["70044 (44)", "", "", True])                      # nor is one that stands alone behind a scanner's quick pair a hand's
        self.assertEqual(self.out["haltsNoBox"], ["", "6220000000044", "", False])                 # the search reads what stands in it, as before
        self.assertEqual(self.out["haltsHand"], ["156220000000044 (6220000000044)", "", "", True])
        self.assertEqual(self.out["haltsTwoHands"], ["", "15", "3Enter", False, "30"])
        self.assertEqual(self.out["haltsLate"], ["044", "70", "", True])                           # longer than a scanner is waited for: as before
        self.assertEqual(self.out["haltsTwice"], ["6220000000044 (000000044)", "", "", True])
        self.assertEqual((self.out["haltsName"], self.out["haltsHandShort"]), (["6220000000044", "pana", "", True], ["70044", "15", "", True]))

    def test_what_a_hand_typed_before_a_label_is_no_part_of_it(self):
        """26/12/2026: «7» in the search, the label «0044» scanned, and the legal warning opened in it: read as «70044», another item's own code. Or «1270044», which nobody has."""
        read = lambda figures: ["70044", figures, "", True]
        self.assertEqual(self.out["handOneByOne"], [read("12"), read("123"), read("12")])
        self.assertEqual(self.out["handHeld"], [read("1"), read("12"), read("15")])
        self.assertEqual((self.out["handOther"], self.out["handStillOn"], self.out["handBarcode"]), (["0044", "7", "", True], read("12"), ["6220000000044", "12", "", True]))
        # and the scanner's own stop inside the label is still a stop inside it
        self.assertEqual(self.out["handThenStop"], [[f"70044 ({end})", figures, "", True] for end in ("0044", "044") for figures in ("12", "15")])
        self.assertEqual((self.out["haltsEach"], self.out["haltsDown"]), (["70044 (044)", "", "", True], ["70044 (0044)", "", "", True]))

    def test_skipped_field_and_inactive_screen_are_left_alone(self):
        for case in ("skipped", "inactive"):
            o = self.out[case]
            self.assertEqual(o["scans"], [], case)
            self.assertEqual(o["value"], "6223001234567", case)
