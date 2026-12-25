// U4-22: one shared barcode-scan detector for the sale screen (and later the purchase screen).
// A keyboard-wedge scanner types a whole code in a burst (a few ms between keys) and ends with Enter.
// A person cannot keep that pace, so the gap between keys tells the two apart. When a burst is found
// while the focus is in some other field (discount, customer, payment, a button), the characters are
// taken back out of that field, its Enter never acts there, and the code goes to onScan instead.
// A short fast burst that ends without Enter, or with too few characters, is given back to the field.
//
//   const stop = PharmScan.installScanDetector({ active: () => onSaleScreen, onScan: (code) => addByCode(code),
//                                      skip: (el) => el.id === "posQ" });
//
// Timings are in ms. GAP: the longest pause between two keys of a long code (8+ characters). A shorter code
// (the shop's own labels carry 3-5 digit item codes) must come at SHORT_GAP, faster than any hand. MIN: the
// shortest code. PAUSE: the longest stop inside a code that is a scanner's beyond doubt (a wireless one, a busy line): what
// came after the stop used to be read by itself, and the end of a code («0044») can be another item's own code (25/12/2026).
// Loaded as a classic script before app.js.
(() => {
const SCAN_GAP_MS = 35;
const SCAN_MIN_LENGTH = 3;
const SCAN_SHORT_GAP_MS = 12;      // codes shorter than SCAN_LONG_LENGTH: a hand cannot keep this pace
const SCAN_LONG_LENGTH = 8;
const SCAN_PAUSE_MS = 300;

const isText = (el) => !!el && (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" &&
  !["checkbox", "radio", "button", "submit", "reset", "file", "range", "color"].includes((el.type || "text").toLowerCase())));

function snapshot(el) {
  if (!el) return null;
  if (isText(el)) {
    let start = null, end = null;
    try { start = el.selectionStart; end = el.selectionEnd; } catch { /* number inputs have no selection */ }
    return { el, kind: "text", value: el.value, start, end };
  }
  if (el.tagName === "SELECT") return { el, kind: "select", index: el.selectedIndex };
  return { el, kind: "none" };
}

function restore(snap) {
  if (!snap) return;
  if (snap.kind === "text" && snap.el.value !== snap.value) {
    snap.el.value = snap.value;
    try { if (snap.start != null) snap.el.setSelectionRange(snap.start, snap.end); } catch { /* not selectable */ }
  } else if (snap.kind === "select" && snap.el.selectedIndex !== snap.index) {
    snap.el.selectedIndex = snap.index;                 // the first letter chose another option: tell the screen
    snap.el.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

// puts characters that were held back into the field, as if they had been typed there
function giveBack(snap, text) {
  if (!snap || !text || snap.kind !== "text" || !snap.el.isConnected) return;
  const el = snap.el;
  try {
    const s = el.selectionStart ?? el.value.length, e = el.selectionEnd ?? s;
    el.setRangeText(text, s, e, "end");
  } catch {                                             // a number box: no caret there, so the place found before
    const v = snap.value ?? el.value, [i, j] = snap.place || [v.length, v.length];
    el.value = v.slice(0, i) + text + v.slice(j);
  }
  el.dispatchEvent(new Event("input", { bubbles: true }));
  if (typeof document === "undefined") return;
  // text put back by a script may not count as typed for the browser's own change event: make sure the field
  // reports its change once when it loses the focus, or now if it already lost it
  if (document.activeElement !== el) { el.dispatchEvent(new Event("change", { bubbles: true })); return; }
  let changed = false;
  el.addEventListener("change", () => { changed = true; }, { once: true });
  el.addEventListener("blur", () => { if (!changed) el.dispatchEvent(new Event("change", { bubbles: true })); }, { once: true });
}

function createScanDetector({ active = () => true, onScan, skip = () => false,
  gap = SCAN_GAP_MS, shortGap = SCAN_SHORT_GAP_MS, longLength = SCAN_LONG_LENGTH, minLength = SCAN_MIN_LENGTH, pause = SCAN_PAUSE_MS,
  setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  let buf = "", last = -Infinity, worst = 0, quick = 0, stops = 0, snap = null, holding = false, timer = null, scanEnd = -Infinity;
  const reset = () => { buf = ""; worst = quick = stops = 0; holding = false; snap = null; if (timer) clearTimer(timer); timer = null; };
  const flush = () => { if (holding) giveBack(snap, buf); reset(); };
  const swallow = (e) => { e.preventDefault(); e.stopImmediatePropagation?.(); };
  // a long code (product barcode, GS1) may come at the normal scanner pace; a short one (the shop's 3-5 digit
  // labels) only at a pace no hand reaches, so an amount rolled fast on the number pad stays an amount
  // beyond doubt: three keys at a pace no hand keeps, or a long code at a scanner's
  const sure = () => (quick >= 2 && worst <= shortGap) || (buf.length >= longLength && worst <= gap);
  const isScan = () => buf.length >= minLength && (stops ? sure() : worst <= (buf.length >= longLength ? gap : shortGap));
  // a stop inside the code: a long one once it is a scanner's beyond doubt; before that one short one, while nothing that came was slower than a scanner
  const goesOn = (ms, enter) => ms <= gap || (sure() ? ms <= (enter && buf.length < longLength ? gap * 3 : pause) : !stops && worst <= shortGap && ms <= gap * 3);
  const took = (ms) => { if (ms <= gap) { worst = Math.max(worst, ms); quick += 1; } else stops += 1; };
  const untouched = () => {
    if (snap?.kind !== "text") return true;
    const at = snap.start ?? snap.value.length, to = snap.end ?? at;
    if (snap.start != null) return snap.el.value === snap.value.slice(0, at) + buf + snap.value.slice(to);
    // a number box shows no caret: find where its first key went (appended, before or inside the amount, or over a
    // selected part of it), so a scan is still seen and a person's typing is replayed in the same place
    // (Codex P2 on #462)
    const v = snap.value, now = snap.el.value;
    for (let i = v.length; i >= 0; i--) {
      for (let j = i; j <= v.length; j++) {
        if (v.slice(0, i) + buf + v.slice(j) === now) { snap.place = [i, j]; return true; }
      }
    }
    return false;
  };
  const arm = () => { if (timer) clearTimer(timer); timer = setTimer(() => { timer = null; flush(); }, sure() ? pause : gap * 3); };

  function keydown(e) {
    const now = e.timeStamp ?? Date.now(), el = e.target, since = now - last, fast = since <= gap;
    if (!active() || e.isComposing) { flush(); return; }
    // while a scan is held it keeps going even if the focus moves (an added item focuses the search box), and the
    // modifier a scanner sends for the GS1 separator (Ctrl+], Alt codes) does not end it
    if (holding && goesOn(since, e.key === "Enter")) {
      if (e.key === "Enter") {
        took(since);
        if (isScan()) {
          const code = buf;
          swallow(e); restore(snap); reset(); last = -Infinity; scanEnd = now;
          onScan(code, el, now);
          return;
        }
        flush(); last = -Infinity;          // not a scan after all: the characters go back, and Enter acts as usual
        return;
      }
      if (/^(Control|Alt|Shift|AltGraph)$/.test(e.key || "") || ((e.ctrlKey || e.altKey) && e.key?.length === 1)) {
        swallow(e); last = now; arm(); return;
      }
      // any other key (F9, Tab, an arrow, Backspace) is a person's: the held text goes back before it acts
      if (e.metaKey || e.key == null || e.key.length !== 1) { flush(); last = -Infinity; return; }
      if (e.repeat || (snap?.kind === "text" && snap.el.value !== snap.value)) { flush(); last = -Infinity; return; }
      took(since); buf += e.key; last = now; swallow(e); arm();
      return;
    }
    if (e.ctrlKey || e.altKey || e.metaKey || e.repeat || (el && skip(el))) { flush(); last = -Infinity; return; }
    if (e.key === "Enter" && now - scanEnd < 150) { swallow(e); return; }   // the LF of a scanner sending CR+LF
    if (e.key === "Enter") { flush(); last = -Infinity; return; }      // a person's Enter: it acts in the field as usual
    if (e.key == null || e.key.length !== 1) {              // Shift (scanners send it for capitals), F12, arrows
      if (!/^(Control|Alt|Shift|AltGraph)$/.test(e.key || "")) { flush(); last = -Infinity; }
      return;
    }
    // only when the field holds exactly what the first key typed: text that came in some other way (an on-screen
    // keyboard, an input method) is never taken back, and this key starts afresh
    if (buf && fast && snap?.el === el && untouched()) {
      holding = true;
      restore(snap);                        // the first character already landed: take it back, and tell the field
      if (snap?.kind === "text") snap.el.dispatchEvent(new Event("input", { bubbles: true }));
      took(since); buf += e.key; last = now; swallow(e);
    } else if (buf && !holding && goesOn(since) && snap?.el === el && untouched()) {
      took(since); buf += e.key; last = now;               // the first key, a stop, and the second: both are in the field as usual, and leave it if the rest comes as a scanner's
    } else {
      flush();
      buf = e.key; last = now; snap = snapshot(el);      // a list box chooses by its first letter as usual (Codex P2)
    }
    arm();                                  // a burst that stops without Enter is someone typing fast: give it back
  }
  // a click elsewhere, the focus leaving, or the screen about to save: held typing goes back now (Codex P1 on #462)
  const release = () => { if (holding) { flush(); last = -Infinity; } };
  return { keydown, reset, release, get pending() { return buf; } };
}

function installScanDetector(opts, target = window) {
  const d = createScanDetector(opts);
  const h = (e) => d.keydown(e), r = () => d.release();
  target.addEventListener("keydown", h, true);          // capture: before any field or screen key handler
  // pointerdown comes before the field's blur and change: the click saves the whole text
  // (no focusout: the screen itself moves the focus to the search box while a scan is coming in, Codex P2 on #462;
  // a person leaving a field does it by a key or a click, and the screen calls flush before it saves)
  target.addEventListener("pointerdown", r, true);
  const stop = () => {
    target.removeEventListener("keydown", h, true);
    target.removeEventListener("pointerdown", r, true);
    d.reset();
  };
  stop.flush = r;                                       // the screen calls it before it saves
  return stop;
}

// a classic script (the screen's CSP allows no inline import map): app.js reads it from here
globalThis.PharmScan = { SCAN_GAP_MS, SCAN_SHORT_GAP_MS, SCAN_LONG_LENGTH, SCAN_MIN_LENGTH, SCAN_PAUSE_MS, createScanDetector, installScanDetector };
})();
