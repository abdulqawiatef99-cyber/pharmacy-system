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
// SURE_PAUSE: the same for this detector, which knows a scanner by its pace and not by three keys alone.
// Loaded as a classic script before app.js.
(() => {
const SCAN_GAP_MS = 35;
const SCAN_MIN_LENGTH = 3;
const SCAN_SHORT_GAP_MS = 12;      // codes shorter than SCAN_LONG_LENGTH: a hand cannot keep this pace
const SCAN_LONG_LENGTH = 8;
const SCAN_PAUSE_MS = 300;
const SCAN_SURE_PAUSE_MS = 1000;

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
  gap = SCAN_GAP_MS, shortGap = SCAN_SHORT_GAP_MS, longLength = SCAN_LONG_LENGTH, minLength = SCAN_MIN_LENGTH, pause = SCAN_SURE_PAUSE_MS,
  setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  let buf = "", last = -Infinity, up = -Infinity, worst = 0, quick = 0, apart = 0, stops = 0, snap = null, head = null, holding = false, watching = false, timer = null, scanEnd = -Infinity;
  const reset = () => { buf = ""; worst = quick = apart = stops = 0; holding = watching = false; snap = head = null; if (timer) clearTimer(timer); timer = null; };
  const flush = () => { if (holding) giveBack(snap, buf); reset(); };
  const swallow = (e) => { e.preventDefault(); e.stopImmediatePropagation?.(); };
  // a long code (product barcode, GS1) may come at the normal scanner pace; a short one (the shop's 3-5 digit
  // labels) only at a pace no hand reaches, so an amount rolled fast on the number pad stays an amount
  const isScan = (code = buf, slowest = worst) => code.length >= minLength && slowest <= (code.length >= longLength ? gap : shortGap);
  // beyond doubt: three keys at a pace no hand keeps, or a long code at a scanner's. Zeros alone prove nothing: a keyboard's «000» key sends them at once, and
  // the amount it ends («5000») would be held back for as long as a scanner is waited for
  const sure = () => (quick >= 2 && apart && worst <= shortGap) || (buf.length >= longLength && worst <= gap);
  // a stop inside the code: a long one once it is a scanner's beyond doubt, three times at the most (a hand that rolled three keys goes on with a stop at each); before that one
  // short one, while nothing that came was slower than a scanner
  const goesOn = (ms) => ms <= gap || (sure() ? stops < 3 && ms <= pause : !stops && worst <= shortGap && ms <= gap * 3);
  // the Enter that ends it. A short code has one stop at the most, the one before its Enter counted, and one of three characters none: a hand's Enter comes a moment after its figures too
  const ends = (ms) => (buf.length >= longLength ? ms <= pause : ms <= gap ? !stops || (stops < 2 && quick > 1) : !stops && buf.length > minLength && ms <= gap * 3);
  const took = (ms, key) => { if (ms <= gap) { worst = Math.max(worst, ms); quick += 1; if (key !== "0" || !buf.endsWith("0")) apart += 1; } else stops += 1; };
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
  // A stop too long for a code that is not beyond doubt yet, in the box that reads its own scans: what came before it at a scanner's pace is kept in mind (head). When a box of the program
  // opened in that stop, or in what came after it, the rest was read by itself: «044» of «70044», and that can be another item's own code. With its first part it is the whole code.
  // Figures alone: letters before a code are a name that a hand was typing. And figures that a hand typed are no part of it: «7», then the label «0044», was read as «70044», another
  // item's own code (26/12/2026). A hand holds its key down for longer than a scanner takes for a whole key, and has let it go before the code comes; a scanner that stops while its key
  // is down goes on as soon as it lets it go. Where nobody heard the key let go: figures that stand one by one, with a stop before and after each, are a hand's
  const byHand = (now) => (up >= last ? up - last > gap && now - up > gap : !quick && (buf.length > 1 || !!head?.alone));
  const before = (now) => {
    if (!watching || now - last > pause || !/^\d+$/.test(buf)) return null;
    if (byHand(now)) return { buf: "", alone: !quick };
    return { buf: (head?.buf || "") + buf, snap: head?.buf ? head.snap : snap, worst: Math.max(worst, head?.worst || 0), alone: !quick };
  };
  const arm = () => { if (timer) clearTimer(timer); timer = setTimer(() => { timer = null; flush(); }, sure() ? pause : gap * 3); };

  function keydown(e) {
    const now = e.timeStamp ?? Date.now(), el = e.target, since = now - last, fast = since <= gap;
    // A code goes on to its end, though a box of the program opens over the screen in the middle of it. The legal warning of one box opened in the middle of the next one's code: its
    // Enter closed the warning unread, or what was left of the code was another item's own («0044») and that medicine went on the bill, with no word (25/12/2026)
    const rest = !!buf && (e.key === "Enter" ? ends(since) : goesOn(since));
    if ((!active() && !(rest && (holding || watching))) || e.isComposing) { flush(); return; }
    if (watching && rest && el !== snap.el && !(el && skip(el))) {      // the figures that stand in the box he was scanning in are the first of it
      restore(snap); if (snap.kind === "text") snap.el.dispatchEvent(new Event("input", { bubbles: true }));
      watching = false; holding = true;
    }
    // while a scan is held it keeps going even if the focus moves (an added item focuses the search box), and the
    // modifier a scanner sends for the GS1 separator (Ctrl+], Alt codes) does not end it
    if (holding && rest) {
      if (e.key === "Enter") {
        took(since);
        const all = head?.buf && isScan(head.buf + buf, Math.max(worst, head.worst)) ? head.buf + buf : buf;
        if (all !== buf || isScan()) {
          const end = buf, first = all !== buf ? head.snap : null;
          swallow(e); restore(snap); if (first) { restore(first); first.el.dispatchEvent(new Event("input", { bubbles: true })); }
          reset(); last = -Infinity; scanEnd = now;
          onScan(all, el, now, end);         // end: what came after the stop. Figures of a hand and then a whole code are not one: the screen judges (scanOf)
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
      took(since, e.key); buf += e.key; last = now; swallow(e); arm();
      return;
    }
    if (el && skip(el)) {                    // it reads its own scans: what is typed there is watched, and nothing of it is held
      const beside = /^(Control|Alt|Shift|AltGraph)$/.test(e.key || "") || ((e.ctrlKey || e.altKey) && e.key?.length === 1), on = watching && rest && snap.el === el;
      if (e.key?.length !== 1 || beside || e.metaKey || e.repeat) { if (on && beside) last = now; else if (!beside) { flush(); last = -Infinity; } return; }
      if (on) took(since, e.key); else { const first = snap?.el === el ? before(now) : null; flush(); watching = true; snap = snapshot(el); head = first; }
      buf += e.key; last = now;
      return;
    }
    if (e.ctrlKey || e.altKey || e.metaKey || e.repeat) { flush(); last = -Infinity; return; }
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
      took(since, e.key); buf += e.key; last = now; swallow(e);
    } else if (buf && !holding && goesOn(since) && snap?.el === el && untouched()) {
      took(since, e.key); buf += e.key; last = now;               // the first key, a stop, and the second: both are in the field as usual, and leave it if the rest comes as a scanner's
    } else {
      const first = before(now);
      flush();
      buf = e.key; last = now; snap = snapshot(el); head = first;      // a list box chooses by its first letter as usual (Codex P2)
    }
    arm();                                  // a burst that stops without Enter is someone typing fast: give it back
  }
  const keyup = (e) => { if (buf && e.key === buf.at(-1)) up = e.timeStamp ?? Date.now(); };
  // a click elsewhere, the focus leaving, or the screen about to save: held typing goes back now (Codex P1 on #462), and what was watched in the search is at its end:
  // the first key he typed in the box he had clicked went to the search
  const release = () => { if (holding) { flush(); last = -Infinity; } else if (watching) reset(); };
  return { keydown, keyup, reset, release, get pending() { return buf; } };
}

function installScanDetector(opts, target = window) {
  const d = createScanDetector(opts);
  const h = (e) => d.keydown(e), u = (e) => d.keyup(e), r = () => d.release();
  target.addEventListener("keyup", u, true);
  target.addEventListener("keydown", h, true);          // capture: before any field or screen key handler
  // pointerdown comes before the field's blur and change: the click saves the whole text
  // (no focusout: the screen itself moves the focus to the search box while a scan is coming in, Codex P2 on #462;
  // a person leaving a field does it by a key or a click, and the screen calls flush before it saves)
  target.addEventListener("pointerdown", r, true);
  const stop = () => {
    target.removeEventListener("keydown", h, true);
    target.removeEventListener("keyup", u, true);
    target.removeEventListener("pointerdown", r, true);
    d.reset();
  };
  stop.flush = r;                                       // the screen calls it before it saves
  return stop;
}

// A box that reads its own scans (the search of the sale, of the exchange): the code that came behind what a hand had typed there. «7» left in the search and the label «0044» stood as
// «70044», another item's own code, and that medicine went on the bill with no word (26/12/2026). A hand holds its key down for longer than a scanner takes for a whole key, and has let it
// go before the code comes: what stands there then is his. A scanner's own stop inside a code is not that, and the code stays whole. `kept` outlives the box, which is drawn again
function codeBehind(el, kept = {}) {
  el.addEventListener("keydown", (e) => {
    if (e.key?.length !== 1 || e.ctrlKey || e.altKey || e.metaKey) return;
    const { at = -Infinity, up = -Infinity, his = "", worst = 0 } = kept, now = e.timeStamp, there = el.value.slice(0, el.selectionStart), byHand = up - at > SCAN_GAP_MS && now - up > SCAN_GAP_MS;
    if (byHand || !there || !there.startsWith(his)) Object.assign(kept, { his: byHand && el.selectionEnd === el.value.length ? there : "", worst: 0 });
    else if (now - at <= SCAN_GAP_MS) kept.worst = Math.max(worst, now - at);
    Object.assign(kept, { at: now, key: e.key });
  }, true);
  el.addEventListener("keyup", (e) => { if (e.key === kept.key) kept.up = e.timeStamp; }, true);
  // what stands in the box when Enter comes, without what is his, if the rest came at a scanner's pace, its Enter too (as isScan has it): a number that a hand ends quickly is his whole.
  // Zeros alone prove nothing here either: «5» and a keyboard's «000» key are 5000
  return (all, enter) => {
    const his = (kept.his || "").trimStart(), code = his && all.startsWith(his) ? all.slice(his.length) : all, slowest = Math.max(kept.worst || 0, enter.timeStamp - kept.at);
    return code.length >= SCAN_MIN_LENGTH && /[^0]/.test(code) && slowest <= (code.length >= SCAN_LONG_LENGTH ? SCAN_GAP_MS : SCAN_SHORT_GAP_MS) ? code : all;
  };
}

// a classic script (the screen's CSP allows no inline import map): app.js reads it from here
globalThis.PharmScan = { SCAN_GAP_MS, SCAN_SHORT_GAP_MS, SCAN_LONG_LENGTH, SCAN_MIN_LENGTH, SCAN_PAUSE_MS, SCAN_SURE_PAUSE_MS, createScanDetector, installScanDetector, codeBehind };
})();
