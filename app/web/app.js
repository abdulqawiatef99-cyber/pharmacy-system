// Pharmacy platform PWA — no build step, no external libraries.
// All text inserted into HTML goes through esc() to prevent XSS.

const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
let ME = null;

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// One shape for every amount a person reads: 123456 piasters -> "1,234.56" (owner 10/12: the screen said 1234.56,
// the audit and the refusals said 1,234.56, the thermal receipt said 1234.56 - the same number in three shapes).
const thousands = (s) => { const [i, f] = s.split("."); return i.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (f == null ? "" : "." + f); };
const money = (p) => (p == null ? "" : thousands((p / 100).toFixed(2)));
// A type="number" box cannot hold a comma (the browser drops the whole value), so the boxes that start with an
// amount keep the plain digits; what they send back is read by toPiasters, which strips separators.
const moneyInput = (p) => (p == null ? "" : (p / 100).toFixed(2));
// net and total figures: the same digits as money(), with the piastres as their own part (styled by .mny-q)
const moneyParts = (p) => { const t = money(p), i = t.lastIndexOf("."); return t && `<span class="mny-p">${t.slice(0, i)}</span><span class="mny-q">${t.slice(i)}</span>`; };
// the item lists send base_unit_name / pack_unit_name, a sale line's item base_unit / pack_unit (UX-27: both read)
const unitName = (it) => { const u = it.base_unit_name ?? it.base_unit; return !u || u === "unit" ? "وحدة" : u; };
const packName = (it) => { const u = it.pack_unit_name ?? it.pack_unit; return !u || u === "pack" ? "علبة" : u; };
// stock in base units -> "15 علبة + 2 شريط" (the item's own pack and unit names)
const fmtStock = (q, it) => {
  if (q == null) return "";
  if (q === 0) return "0";
  const p = it.pack_size || 1, packs = Math.trunc(q / p), rest = q % p;
  if (p <= 1) return `${q} ${unitName(it)}`;
  return [packs ? `${packs} ${packName(it)}` : "", rest ? `${rest} ${unitName(it)}` : ""].filter(Boolean).join(" + ");
};
// the same reading for a signed quantity: «−77 علبة + 4 شريط» for a shortage, «3 شريط» for a surplus
const fmtStockSigned = (q, it) => `${q < 0 ? "−" : ""}${fmtStock(Math.abs(q), it) || "0"}`;
// Arabic-Indic (٠-٩) and Persian (۰-۹) digits as ASCII, and the one place a number box is allowed to see them:
// a type=number input drops a «١» keystroke and stays EMPTY, so a cashier typing ١٠٠٠٠ opened the shift on 0.
const AR_DIGIT = /[\u0660-\u0669\u06F0-\u06F9]/;
const ASCII_OF = (d) => String(d.codePointAt(0) >= 0x06F0 ? d.codePointAt(0) - 0x06F0 : d.codePointAt(0) - 0x0660);
// ASCII digits, and a separator dropped only where it is really a thousands one: 1,234 / 12,345,678. Any other
// comma stays in the text, so the whole-count checks below refuse it instead of reading «1,5» as 15 (review of v3).
const digits = (v) => String(v ?? "").replace(/[\u0660-\u0669\u06F0-\u06F9]/g, ASCII_OF).replace(/[\u066C\u060C]/g, ",").replace(/(\d{1,3})((?:,\d{3})+)/g, (m, head, rest) => head + rest.replace(/,/g, ""));
// An amount or a percent is read the way a person writes it (Codex P1 on #757): «12,50» is twelve and a half, not
// 1250, «2,5» is two and a half percent, not 25, and «1,234.56» keeps its thousands separators out of the number.
// The separator that comes last is the decimal one; a lone separator with exactly three digits after it is a
// thousands separator (1,234 / 1,234,567), anything else is the decimal point. Arabic digits and «٫» «٬» «،» read too.
function readNumber(v) {
  const s = String(v ?? "").replace(/[\u0660-\u0669\u06F0-\u06F9]/g, ASCII_OF).trim()
    .replace(/[\u066B]/g, ".").replace(/[\u066C\u060C]/g, ",").replace(/[\s\u00A0\u202F]/g, "");
  if (!s) return s;
  const dot = s.lastIndexOf("."), comma = s.lastIndexOf(",");
  if (dot >= 0 && comma >= 0)                      // both: the last one is the decimal point
    return dot > comma ? s.replace(/,/g, "") : s.replace(/\./g, "").replace(/,/g, ".");
  if (comma >= 0) {
    const parts = s.split(","), last = parts[parts.length - 1];
    const grouped = last.length === 3 && parts[0] !== "0" && parts[0].length <= 3
      && parts.slice(1, -1).every((p) => p.length === 3);
    return grouped ? parts.join("") : parts.slice(0, -1).join("") + "." + last;
  }
  return s;
}
// typing, a phone keyboard and a paste all arrive here; a paste carries its text on dataTransfer (e.data is null)
if (typeof document !== "undefined") document.addEventListener("beforeinput", (e) => {
  const t = e.target;
  if (!(t instanceof HTMLInputElement) || t.type !== "number") return;
  const paste = e.inputType === "insertFromPaste";
  const text = e.data ?? (paste ? e.dataTransfer?.getData("text") ?? "" : "");
  // a paste may bring «1,234.56» or «12,50» with it: readNumber turns either into what a number box can hold
  if (!text || !(AR_DIGIT.test(text) || (paste && /[.,\u066B\u066C\u060C]/.test(text)))) return;
  e.preventDefault();
  document.execCommand("insertText", false, paste ? readNumber(text) : digits(text));
}, true);
// UX-27 (owner 26/11): one line carries boxes and strips, "1 علبة + 1 شريط" typed in one go -> base units.
// Each part is a whole number (Arabic digits too, empty = 0); null when a part is not, or nothing is asked.
// + / − on a line: a box when the line is whole boxes, else one strip
const qtyStep = (q, ps) => (ps > 1 && q % ps === 0 ? ps : 1);
function mixedQty(packs, units, ps) {
  const whole = (v) => {
    const t = digits(v).trim();
    return t === "" ? 0 : /^\d{1,6}$/.test(t) ? Number(t) : null;
  };
  const p = whole(packs), u = whole(units);
  if (p == null || u == null) return null;
  const q = p * Math.max(1, ps || 1) + u;
  return q > 0 && Number.isSafeInteger(q) ? q : null;
}
// stocktake (ADR-021): the counted quantity is the same box + unit pair a sale line asks for (UX-27), and a
// typed «0» is a real count («مفيش على الرف»), which is why this is not mixedQty: base units out, whole parts only.
// An EMPTY pair is not a count of zero: it is refused (null), so a stray Enter on the empty form saves nothing
// instead of writing the whole shelf off as a shortage.
function countedQty(packs, units, ps) {
  const whole = (v) => {
    const t = digits(v ?? "").trim();
    return t === "" ? 0 : /^\d{1,6}$/.test(t) ? Number(t) : null;
  };
  if (String(packs ?? "").trim() === "" && String(units ?? "").trim() === "") return null;
  const p = whole(packs), u = whole(units);
  if (p == null || u == null) return null;
  const q = p * Math.max(1, ps || 1) + u;
  return Number.isSafeInteger(q) ? q : null;
}
const toPiasters = (v) => (v === "" || v == null ? null : Math.round(parseFloat(readNumber(v)) * 100));
// exact piasters from the typed text, never rounded: "475.5" -> 47550, "-20" -> -2000; "475.005" or "1e3" -> null
// (Codex P1 on #394: a fraction of a piaster is refused, not rounded)
function exactPiasters(v) {
  const m = /^\s*(-?)(\d+)(?:[.,](\d{1,2}))?\s*$/.exec(readNumber(v));
  if (!m) return null;
  const n = Number(m[2]) * 100 + Number((m[3] || "").padEnd(2, "0"));
  return Number.isSafeInteger(n) ? (m[1] ? -n : n) : null;
}
// a typed whole number; "2.5" goes to the server as typed and is refused there, never cut to 2 by parseInt
const typedWhole = (v) => { const t = digits(v).trim(); if (t === "") return null; const n = Number(t); return Number.isInteger(n) ? n : t; };
const pct = (bp) => (bp == null ? "" : (bp / 100).toString());
// pharmacists type expiry as 629 / 0629 / 6-29 / 6.29 / 6 29: "629" -> "6-29" (month-year)
const normExpiry = (v) => {
  const t = digits(v).trim().replace(/[\s,]+/g, "-");          // «6,29» is June 2029, as «6 29» is
  const m = t.match(/^(\d{1,2})(\d{2}|\d{4})$/);              // 628, 1128, 112028 (U2-2)
  return m && t.length >= 3 ? `${m[1]}-${m[2]}` : t;
};
// ------------------------------------------------------------------ emoji map (design 10/12/2026)
// One meaning, one shape. The ten symbols below are the whole allowed set; everything else is decoration.
// The switch is per person (المظهر واللغة → رموز الحالات) and starts on (owner 10/12/2026: «الإيموجي شغالة من
// الأول، وفيه مفتاح في الإعدادات يقفلها»). Off puts back every text this pass rewrote, so the screen reads as the
// source wrote it; what the patch changed in the source itself (the arrows, the one ⚠ taken out of a regex) stays
// changed either way. On: the four check
// marks become ✓ and the four cross marks ✕, ⚠️ becomes ⚠, and any symbol that is not in the ten is taken out
// of the text — the word beside it always carries the meaning (design §5). A person's own item or customer
// name is theirs: a symbol inside it comes off the screen, and the stored name is not touched.
// The arrows are not touched here: some of them are data direction («69 ← 75», a time range), so each one
// was decided in the source, not stripped from the screen.
const EMOJI_ALLOWED = new Set(["✓", "⚠", "✕", "⛔", "🖨", "🧾", "💰", "🛵", "🔔", "⚡"]);
const EMOJI_SAME = new Map([["✅", "✓"], ["✔", "✓"], ["❌", "✕"], ["✖", "✕"], ["✗", "✕"]]);
const EMOJI_KEEP = new Set(["★", "💬"]);        // ★ = «آخر صنف مُضاف» على سطر الفاتورة، مش «تم»؛ و💬 زر «ملاحظة»
                                                // في الشريط: من غير الرمز الزر بيقصر 10 بكسل وكل الشريط بيتزحزح (owner 10/12)
const EMOJI_DROP = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2139}\u{23F0}\u{2699}\u{FE0F}]/u;
const EMOJI_SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA"]);
const EMOJI = { on: false, obs: null, src: new WeakMap(), attr: new WeakMap() };
function emojiText(s) {
  if (!s) return s;
  let out = "";
  for (const ch of s) {
    const same = EMOJI_SAME.get(ch);
    if (same) out += same;
    else if (EMOJI_ALLOWED.has(ch) || EMOJI_KEEP.has(ch)) out += ch;
    else if (EMOJI_DROP.test(ch)) continue;
    else out += ch;
  }
  return out;
}
// The pass never overwrites the screen's own text: the original of every text node and attribute it touches is kept
// beside it, so the switch going off puts the screen back exactly as the source wrote it (owner 10/12/2026: the 💬 of
// «ملاحظة» was gone for good, and the top bar's buttons had moved 10px — which is what broke the tour on 1024×700).
function emojiSetText(n, v) {
  const src = EMOJI.src.get(n);
  if (src == null || n.nodeValue !== emojiText(src)) EMOJI.src.set(n, n.nodeValue);   // a new text on a reused node
  n.nodeValue = v;
}
function emojiSetAttr(el, a, x) {
  let m = EMOJI.attr.get(el);
  if (!m) { m = {}; EMOJI.attr.set(el, m); }
  if (!(a in m)) m[a] = el.getAttribute(a);
  el.setAttribute(a, x);
}
function emojiRestore(root) {
  if (!root) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    if (n.nodeType === 3) {
      const src = EMOJI.src.get(n);
      if (src != null && n.nodeValue === emojiText(src)) { n.nodeValue = src; EMOJI.src.delete(n); }
      continue;
    }
    const m = EMOJI.attr.get(n);
    if (!m) continue;
    for (const a of Object.keys(m)) if (n.getAttribute(a) === emojiText(m[a])) n.setAttribute(a, m[a]);
    EMOJI.attr.delete(n);
  }
}
function emojiNode(root) {
  if (!EMOJI.on || !root) return;
  const attrs = (el) => {
    for (const a of ["placeholder", "title", "aria-label"]) {
      const v = el.getAttribute?.(a);
      if (v) { const x = emojiText(v); if (x !== v) emojiSetAttr(el, a, x); }
    }
  };
  if (root.nodeType === 3) {
    if (root.parentElement?.closest("[data-raw], .iname-ar")) return;
    const v = emojiText(root.nodeValue); if (v !== root.nodeValue) emojiSetText(root, v);
    return;
  }
  if (root.nodeType !== 1 || root.closest?.("[data-raw], .iname-ar")) return;
  attrs(root);
  if (EMOJI_SKIP.has(root.tagName)) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => {
      if (n.nodeType !== 1) return NodeFilter.FILTER_ACCEPT;
      if (n.hasAttribute("data-raw") || n.classList.contains("iname-ar")) return NodeFilter.FILTER_REJECT;
      if (EMOJI_SKIP.has(n.tagName)) { attrs(n); return NodeFilter.FILTER_REJECT; }
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    if (n.nodeType === 3) { const v = emojiText(n.nodeValue); if (v !== n.nodeValue) emojiSetText(n, v); }
    else attrs(n);
  }
}
function setEmoji(on) {
  EMOJI.on = !!on;
  if (!EMOJI.obs && typeof document !== "undefined" && document.body) {
    EMOJI.obs = new MutationObserver((muts) => {
      if (!EMOJI.on) return;
      for (const m of muts) {
        if (m.type === "characterData") emojiNode(m.target);
        else if (m.type === "attributes") emojiNode(m.target);
        else m.addedNodes.forEach(emojiNode);
      }
    });
    EMOJI.obs.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true,
      attributeFilter: ["placeholder", "title", "aria-label"] });
  }
  if (EMOJI.on) emojiNode(document.body); else emojiRestore(document.body);
}

// ------------------------------------------------------------------ person's screen preferences
const PREFS_DEFAULT = { theme: "light", accent: null, font: "m", lang: "ar", names: "both", help: "on", logout_confirm: "on", density: "compact", emoji: "on" };
const FONT_STEPS = ["s", "m", "l", "xl"];
let PREFS = { ...PREFS_DEFAULT };
try { PREFS = { ...PREFS_DEFAULT, ...JSON.parse(localStorage.getItem("prefs") || "{}") }; } catch { /* storage blocked */ }
function applyPrefs(p) {
  PREFS = { ...PREFS_DEFAULT, ...(p || {}) };
  const h = document.documentElement;
  h.dataset.theme = PREFS.theme; h.dataset.font = PREFS.font; h.dataset.density = PREFS.density;
  h.dataset.emoji = PREFS.emoji === "on" ? "on" : "off";
  setEmoji(PREFS.emoji === "on");
  if (PREFS.accent && PREFS.theme !== "dark") h.style.setProperty("--brand", PREFS.accent);
  else h.style.removeProperty("--brand");
  try { localStorage.setItem("prefs", JSON.stringify(PREFS)); } catch { /* storage blocked */ }
}
applyPrefs(PREFS);

// ------------------------------------------------------------------ English screen (لغة البرنامج)
// The screens are written in Arabic; when a person chooses English, every Arabic text on the page
// (and placeholders / titles) is swapped for its English from /static/i18n-en.js as it appears.
// Whole texts match exactly; inside longer texts only multi-word phrases are swapped, so a
// customer or item name is never "translated". Item names follow the separate names setting.
const I18N = { on: false, map: null, re: null, obs: null };
const AR = /[\u0600-\u06FF]/;
function trString(s) {
  if (!s || !AR.test(s)) return null;
  const t = s.replace(/\s+/g, " ").trim();
  let out = I18N.map.get(t);
  if (out === undefined) {
    out = t;
    for (const [re, rep] of I18N_FULL_TEXT) out = out.replace(re, rep);
    if (I18N.re) out = out.replace(I18N.re, (m) => I18N.map.get(m) ?? m);
    // then each piece between separators, only when the whole piece is a known phrase
    out = out.replace(/[^—·():/،|\n]+/g, (seg) => { const k = seg.trim(); const v = k && I18N.map.get(k); return v ? seg.replace(k, v) : seg; });
    for (const [re, rep] of I18N_PATTERNS) out = out.replace(re, rep);
  }
  if (out == null || out === t) return null;
  const lead = s.match(/^\s*/)[0], trail = s.match(/\s*$/)[0];
  return lead + out + trail;
}
const I18N_BEFORE = { "ملف": "File", "سطر": "Line", "العبوة": "Pack", "ربح": "profit", "كود": "Code", "حركة": "Movements", "اليوم": "Today",
  "رقم": "No.", "فواتير": "Invoices", "طُبع": "Printed", "صرف": "Pay", "شهر": "Month", "إلى": "to", "العميل": "Customer", "رصيده": "Balance",
  "عجز": "Shortage", "زيادة": "Surplus", "لم يُجرد": "Not counted", "سيُصفَّر": "Will be set to zero:", "الإجمالي": "Total",
  "(المُرتجع": "(returned", "(الفرق": "(difference", "(المتوقع": "(expected", "معروض أول": "Showing the first", "يظهر أول": "Showing the first",
  "أُرسل": "Sent", "حد الآجل": "credit limit" };
const I18N_AFTER = { "صورة": "pictures", "اختلاف": "differences", "تعديل": "edits", "جنيه": "EGP", "عجز": "short", "ملصق": "labels",
  "يومًا": "days", "فقط": "only", "والتكلفة": "and the cost" };
// words that come next to numbers ("3 فاتورة", "76.45 ج", "5 يوم") and a few fixed bits
const NUM = "(\\d[\\d.,]*)";
const I18N_FULL_TEXT = [
  [/السعر اتغير من ([\d.,]+) لـ ([\d.,]+): تغيّر سعر الرصيد الحالي \(([^)]*)\) للسعر الجديد؟/g,
    "The price changed from $1 to $2. Reprice the current stock ($3)?"],
  [/سعر الجمهور اتغير من ([\d.,]+) لـ ([\d.,]+)/g, "The public price changed from $1 to $2"],
  [/مبيعات ([\d.,]+) · مرتجع ([\d.,]+)/g, "Sales $1 · Refunds $2"],
  // the count screen's own confirmation: the lot number is a name, not a figure, so a pattern and not a key with 0
  [/تم: الزيادة تتسجل على تشغيلة (\S+) عند اعتماد الجرد/g, "Done: the increase is booked on batch $1 when the count is approved"],
  [/إلغاء (\d+) فاتورة بـ ([\d.,]+) ج · مرتجع نقدي (\d+) بـ ([\d.,]+) ج/g, "$1 voids for $2 EGP · $3 cash refunds for $4 EGP"],
  [/الفواتير ([\d.,]+) إلى ([\d.,]+) من ([\d.,]+)/g, "Invoices $1 to $2 of $3"],
  // the shift opening warning: the numbers are inside the sentence, so a full-text pattern with capture groups
  [/⚠ الشيفت فتح بأكثر من الفكة المتبقية بـ([\d.,]+) ج \(الفكة المتبقية ([\d.,]+) ج\)\. الفرق مسجّل في الأوديت ووصل إشعار للمالك/g,
    "⚠ Shift opened with more than the float left, by $1 EGP (the float left is $2 EGP). The gap is in the audit and the owner was notified"],
  [/⚠ الشيفت فتح بأقل من الفكة المتبقية بـ([\d.,]+) ج \(الفكة المتبقية ([\d.,]+) ج\)\. الفرق مسجّل في الأوديت ووصل إشعار للمالك/g,
    "⚠ Shift opened with less than the float left, by $1 EGP (the float left is $2 EGP). The gap is in the audit and the owner was notified"],
  // the box return's own sentences: numbers inside, so a full-text pattern, never a key written with 0s (review 06/12)
  [/من فاتورة المورد: ([\d.,]+) علبة(?: \+ ([\d.,]+) وحدة)?(?: · العلبة ([\d.,]+) ج)?/g,
    (m, boxes, extra, price) => `From the supplier's invoice: ${boxes} packs${extra ? ` + ${extra} units` : ""}${price ? ` · Pack ${price} EGP` : ""}`],
  [/الكمية ([\d.,]+) وحدة (?:مش|ليست) علبة كاملة \(العلبة ([\d.,]+) وحدة\) — (?:سيبها|اتركها) بالوحدة أو اكتب مضاعف ([\d.,]+)/g,
    (m, qty, ps, mult) => `The quantity ${qty} units is not a whole pack (the pack is ${ps} units) — leave it in units or type a multiple of ${mult}`],
  [/عدد العلب أكبر من (?:اللي|الذي) اشتريته من (?:المورد ده|هذا المورد)؛ الفاضل ([\d.,]+) علبة \(([\d.,]+) وحدة\)/g,
    (m, boxes, units) => `More packs than you bought from this supplier; ${boxes} packs (${units} units) left`],
  // the pack price alone: the static extractor sees the cap line's tail with a 0 in place of the number, so the
  // tail is translated with the number it really carries (a key written with 0s would never match at run time)
  [/^· العلبة ([\d.,]+) ج$/g, (m, price) => `· Pack ${price} EGP`],
  // the unit choice of a box return: «علبة 20» is a pack of 20 units (the number is the item's pack size)
  [/^علبة ([\d.,]+)$/g, (m, n) => `Pack of ${n}`],
  // the count screen's counter («تم جرد 12 من 379»): the numbers are inside the sentence, so a full-text
  // pattern, never a key written with 0s — that key would not match at run time
  [/تم جرد ([\d.,]+) من ([\d.,]+)/g, "Counted $1 of $2"],
  // the count screen's failed read: the reason after the colon is a sentence of its own, so the line is a pattern and
  // the reason is translated by its own key — a key written with 0s never matched the text at run time (review v4)
  [/^تعذر قراءة حالة الجرد:(?: (.+))?$/g, (m, why) => `Could not read the count's state${why ? `: ${trString(why) || why}` : ""}`],
  // the list's own «اعرض أكتر (200 من 379)»: the page's own size inside the sentence, so a full-text pattern too
  [/اعرض أكتر \(([\d.,]+) من ([\d.,]+)\)/g, "Show more ($1 of $2)"],
];
const I18N_PATTERNS = [
  [new RegExp(`${NUM}\\s*فواتير|${NUM}\\s*فاتورة`, "g"), (m, a, b) => `${a || b} invoices`],
  [new RegExp(`(?<![\\u0600-\\u06FF])مرتجع ${NUM}(?![\\u0600-\\u06FF])`, "g"), (m, a) => `Return ${a}`],
  [new RegExp(`${NUM}\\s*(?:يوم|أيام)(?![\\u0600-\\u06FF])`, "g"), "$1 days"],
  [new RegExp(`${NUM}\\s*(?:وحدة|وحدات)(?![\\u0600-\\u06FF])`, "g"), "$1 units"],
  [new RegExp(`${NUM}\\s*(?:علبة|علب)(?![\\u0600-\\u06FF])`, "g"), "$1 packs"],
  [new RegExp(`\\(أقصى خصم لك ${NUM}%\\)`, "g"), "(your maximum discount $1%)"],
  [new RegExp(`${NUM}\\s*(?:صنف|أصناف)(?![\\u0600-\\u06FF])`, "g"), "$1 items"],
  [new RegExp(`· رصيد ${NUM}`, "g"), "· stock $1"],            // a lot's stock on the count line: the number is real
  [new RegExp(`· سعر الجمهور ${NUM}`, "g"), "· public price $1"], // the two lots of one batch number: told apart by price
  [new RegExp(`${NUM}\\s*(?:شهر|شهور)(?![\\u0600-\\u06FF])`, "g"), "$1 months"],
  [new RegExp(`${NUM}\\s*(?:ساعة|ساعات)(?![\\u0600-\\u06FF])`, "g"), "$1 hours"],
  [new RegExp(`${NUM}\\s*دقيقة`, "g"), "$1 min"],
  [new RegExp(`(?<![\\d.,])1\\s*عميل(?![\\u0600-\\u06FF])`, "g"), "1 customer"],      // #291: exactly one, not "1 customers"
  [new RegExp(`${NUM}\\s*(?:عميل|عملاء)(?![\\u0600-\\u06FF])`, "g"), "$1 customers"],
  [new RegExp(`${NUM}\\s*ك\\.ب`, "g"), "$1 KB"], [new RegExp(`${NUM}\\s*ميجا`, "g"), "$1 MB"], [new RegExp(`${NUM}\\s*مم`, "g"), "$1 mm"],
  [new RegExp(`${NUM}\\s*ج(?![\\u0600-\\u06FF])`, "g"), "$1 EGP"], [/(?<![\u0600-\u06FF])ج(?![\u0600-\u06FF])/g, "EGP"],
  [/(?<![\u0600-\u06FF])خصم(?![\u0600-\u06FF])/g, "discount"], [/\(الافتراضي\)/g, "(default)"],
  [/(?<![\u0600-\u06FF])من (\S+) إلى (\S+)/g, "from $1 to $2"], [/(?<![\u0600-\u06FF])يوم (\d+)/g, "day $1"],
  [/(?<![\u0600-\u06FF])بعد (\d+ days)/g, "in $1"],
  [/(?<![\u0600-\u06FF])فاتورة (\d+)/g, "Invoice $1"],
  [/(?<![\u0600-\u06FF])Hello يا /g, "Hello, "],
  [/(\d{1,2}(?::\d\d)?)\s*ص(?![\u0600-\u06FF])/g, "$1 AM"], [/(\d{1,2}(?::\d\d)?)\s*م(?![\u0600-\u06FF])/g, "$1 PM"],
  [/(?<![\u0600-\u06FF])(\d[\d.,]*) من (\d[\d.,]*)/g, "$1 of $2"], [/(?<![\u0600-\u06FF])من (?=\d)/g, "from "],
  // a short word right before or after a number ("ملف 2", "3 صورة"): one table each, so a name is never touched
  [new RegExp(`(?<![\\u0600-\\u06FF])(${Object.keys(I18N_BEFORE).map((k) => k.replace(/[()]/g, "\\$&")).join("|")})(?=\\s*\\d)`, "g"), (m) => I18N_BEFORE[m]],
  [new RegExp(`(\\d[\\d.,]*\\s*)(${Object.keys(I18N_AFTER).join("|")})(?![\\u0600-\\u06FF])`, "g"), (m, n, w) => n + I18N_AFTER[w]],
];
const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "INPUT"]);
function trNode(root) {
  if (!I18N.on || !root) return;
  if (root.nodeType === 3) { const v = trString(root.nodeValue); if (v != null) root.nodeValue = v; return; }
  const attrs = (el) => { for (const a of ["placeholder", "title", "aria-label"]) { const v = el.getAttribute?.(a); if (v) { const x = trString(v); if (x != null) el.setAttribute(a, x); } } };
  if (root.nodeType !== 1 || root.closest?.("[data-raw], .iname-ar")) return;
  attrs(root);
  if (SKIP.has(root.tagName)) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => {
      if (n.nodeType !== 1) return NodeFilter.FILTER_ACCEPT;
      if (n.hasAttribute("data-raw") || n.classList.contains("iname-ar")) return NodeFilter.FILTER_REJECT;
      if (SKIP.has(n.tagName)) { attrs(n); return NodeFilter.FILTER_REJECT; }
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    if (n.nodeType === 3) { const v = trString(n.nodeValue); if (v != null) n.nodeValue = v; } else attrs(n);
  }
}
function loadScript(src) {
  return new Promise((ok, bad) => { const sc = document.createElement("script"); sc.src = src; sc.onload = ok; sc.onerror = bad; document.head.append(sc); });
}
async function setLanguage(lang) {
  const h = document.documentElement;
  I18N.want = lang;                       // the latest choice wins, even if the dictionary is still loading
  if (lang !== "en") {
    if (I18N.on) { I18N.on = false; I18N.obs?.disconnect(); location.reload(); }
    h.lang = "ar"; h.dir = "rtl"; return;
  }
  if (!I18N.map) {
    try { await loadScript(document.querySelector('meta[name="i18n-src"]')?.content || "/static/i18n-en.js"); } catch { toast("ملف اللغة الإنجليزية غير موجود", true); return; }
    if (I18N.want !== "en") return;
    const dict = window.I18N_EN || {};
    I18N.map = new Map(Object.entries(dict));
    for (const [k, v] of Object.entries(dict)) {           // "⚠ نص" also known as "نص"
      const m = k.match(/^([⚠✓✕ℹ⛔✅❗❔]\uFE0F?)\s+(.+)$/u);
      if (m && !I18N.map.has(m[2])) I18N.map.set(m[2], v.replace(/^([⚠✓✕ℹ⛔✅❗❔]\uFE0F?)\s+/u, ""));
    }
    // The emoji pass (design 10/12) rewrites the screen's own text, and it can run before this dictionary is
    // ready or on a node this pass has already translated. So a key written with a symbol the screen no
    // longer shows has to answer for the text as it now reads: «⬇ استخراج ملف Excel» → «استخراج ملف Excel»,
    // «✔ كل الأرصدة مطابقة» → «✓ كل الأرصدة مطابقة». Without this the exact-key lookup misses and Arabic
    // stays on an English screen.
    // (a page that loads this block alone has no emoji pass, so there is nothing to normalise)
    const norm = typeof emojiText === "function" ? (s) => emojiText(s).replace(/\s+/g, " ").trim() : (s) => s;
    for (const [k, v] of Object.entries(dict)) {
      const n = norm(k);
      if (n !== k && !I18N.map.has(n)) I18N.map.set(n, v);
    }
    const multiKeys = new Set(Object.keys(dict).filter((k) => k.includes(" ") && k.length > 4));
    for (const k of [...multiKeys]) { const n = norm(k); if (n !== k) multiKeys.add(n); }   // same reason
    const multi = [...multiKeys].sort((a, b) => b.length - a.length)
      .map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    I18N.re = multi.length ? new RegExp(`(?<![\\u0600-\\u06FF])(?:${multi.join("|")})(?![\\u0600-\\u06FF])`, "g") : null;
  }
  I18N.on = true; h.lang = "en"; h.dir = "ltr";
  trNode(document.body); document.title = trString(document.title) ?? document.title;
  staffUi(true);                      // the strips are counted sentences: they re-render in this language
  document.dispatchEvent(new Event("pharm:lang"));   // a screen carrying the language in a link refreshes it here
  if (!I18N.obs) {
    I18N.obs = new MutationObserver((muts) => {
      if (!I18N.on) return;
      for (const m of muts) {
        if (m.type === "characterData") trNode(m.target);
        else if (m.type === "attributes") trNode(m.target);
        else m.addedNodes.forEach(trNode);
      }
    });
  }
  I18N.obs.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["placeholder", "title", "aria-label"] });
}
if (PREFS.lang === "en") document.addEventListener("DOMContentLoaded", () => setLanguage("en"));
async function savePrefs(changes) {
  const p = await api("/api/me/prefs", { method: "PUT", body: changes });
  if (ME) ME.prefs = p;
  applyPrefs(p);
  if ("lang" in changes || changes.reset) await setLanguage(p.lang);
  return p;
}
document.addEventListener("keydown", (e) => {        // Ctrl + / Ctrl - : font size for this person
  if (!(e.ctrlKey || e.metaKey) || !ME) return;
  const d = e.key === "=" || e.key === "+" ? 1 : e.key === "-" ? -1 : 0;
  if (!d) return;
  e.preventDefault();
  const i = Math.min(FONT_STEPS.length - 1, Math.max(0, FONT_STEPS.indexOf(PREFS.font) + d));
  savePrefs({ font: FONT_STEPS[i] }).catch(() => {});
});
// launch day 21/11: a number field showing 0 / 0.00 is selected on focus, so typing replaces it (typing 1185
// in front of the shift's "0" gave 11850). Every screen, one place.
const isZeroField = (el) => el instanceof HTMLInputElement && !el.readOnly && !el.disabled &&
  (el.type === "number" || /^(numeric|decimal)$/.test(el.inputMode || "")) && el.type !== "password" &&
  el.value.trim() !== "" && Number(el.value) === 0;
let zeroPick = null;
document.addEventListener("focusin", (e) => {
  if (!isZeroField(e.target)) return;
  zeroPick = e.target;
  e.target.select();
});
document.addEventListener("mouseup", (e) => {   // the click that focused it would otherwise drop the selection
  if (zeroPick && e.target === zeroPick) { e.preventDefault(); zeroPick.select(); }
  zeroPick = null;
});
// item names as the person chose: both (English + Arabic under it), English only, Arabic only
// UX-26 (owner 26/11): English letters in capitals on screen; what is stored is not rewritten
function upperEn(t) {
  return String(t ?? "").replace(/[a-z]+/g, (w) => w.toUpperCase());
}
const itemText = (it) => upperEn((PREFS.names === "ar" ? it.name_ar || it.name_en : it.name_en || it.name_ar) || "");
// UX-26 (owner 26/11): each name in its own direction, so an English name reads left to right in Arabic screens
const bidi = (t) => `<bdi>${esc(t)}</bdi>`;
// a direction arrow inside a plain-text string: invisible bidi isolates keep an RTL line from turning the two numbers
// around, and no markup ever reaches esc(), a printout or a sheet — «09/12 10:00 ← 09/12 23:59» is data, not a tag
const isoDir = (t) => `\u2068${t}\u2069`;
const itemHtml = (it) => (PREFS.names === "both" && it.name_en && it.name_ar
  ? `${bidi(upperEn(it.name_en))}<span class="iname-ar">${bidi(it.name_ar)}</span>` : bidi(itemText(it)));
// 0059 (owner 06/12/2026 22:23): «الأكواد المستخدمة المفروض تظهر بلون أخضر». An item is used when it has a
// balance, a sale or a purchase — the server marks it once, at its first stock movement (items.ever_used), so
// the search answers it without reading anything else. Unused codes stay muted, so the green means something.
const usedTitle = "مستخدم: له رصيد أو حركة بيع أو شراء";
const codeHtml = (it) => `<bdi dir="ltr" class="icode${it.ever_used ? " used" : ""}"${it.ever_used ? ` title="${usedTitle}"` : ""}>${esc(it.code || "")}</bdi>`;
const codeCell = (it) => (it.code ? codeHtml(it) : "");
// search: English or Arabic name, code, barcode, pieces, %, wrong keyboard language
async function findItems(q, limit = 8, stock = "", settleAfterNavigation = false) {
  const sale = stock && location.hash === "#/pos" ? SALE?.id : null;
  const r = await api(`/api/items?q=${encodeURIComponent(q)}&limit=${limit}&meta=1${stock ? `&stock=${stock}` : ""}${sale ? `&sale=${encodeURIComponent(sale)}` : ""}`, { settleAfterNavigation });
  return r;
}
const hintHtml = (h) => (!h ? "" : h.kind === "section"
  ? `<p class="badge b-info search-hint">القسم: <bdi>${esc(h.section)}</bdi></p>`
  : h.kind === "section_unknown" ? `<p class="badge b-warn search-hint">⚠ مفيش قسم بالاسم ده. اكتب # وبعدها اسم القسم.</p>`
  : h.kind === "layout"
  ? `<p class="badge b-warn search-hint">⚠ لوحة المفاتيح كانت على اللغة الأخرى — جارٍ البحث عن: <bdi>${esc(h.query)}</bdi></p>`
  : `<p class="badge b-info search-hint">ℹ لا يوجد اسم مطابق تمامًا — هذه أقرب الأصناف</p>`);

const toBp = (v) => (v === "" || v == null ? null : Math.round(parseFloat(readNumber(v)) * 100));
// the server's discount_of: integer basis points, half up, never through a float percentage (#348)
const discountOf = (gross, bp) => (bp ? Math.floor((gross * bp + 5000) / 10000) : 0);

// QA-29: the browser's own field messages are English («Please fill out this field») on Arabic screens. Every
// form check says it in Arabic instead: the field turns red, the first one gets the focus and the message shows.
function fieldMessage(el) {
  const v = el.validity, n = (x) => String(x).replace(/\.0+$/, "");
  if (v.valueMissing) return el.tagName === "SELECT" || el.type === "radio" ? "اختار من القايمة، الخانة دي مطلوبة" : "الخانة دي مطلوبة";
  if (v.badInput) return "اكتب رقم صحيح";
  if (v.rangeUnderflow) return `أقل قيمة مسموحة ${n(el.min)}`;
  if (v.rangeOverflow) return `أكبر قيمة مسموحة ${n(el.max)}`;
  if (v.stepMismatch) return el.step === "1" || !el.step ? "اكتب رقم صحيح من غير كسور" : "الرقم فيه كسور أكتر من المسموح";
  if (v.tooShort) return `أقل عدد حروف ${el.minLength}`;
  if (v.tooLong) return `أقصى عدد حروف ${el.maxLength}`;
  if (v.typeMismatch) return el.type === "email" ? "اكتب بريد إلكتروني صحيح" : "القيمة مش في الشكل الصحيح";
  if (v.patternMismatch) return el.title || "القيمة مش في الشكل الصحيح";
  return el.validationMessage;
}
let FIELD_MSG_AT = 0;
document.addEventListener("invalid", (e) => {
  const el = e.target;
  if (I18N.on || !el.matches?.("input, select, textarea")) return;            // English screens keep the browser's text
  e.preventDefault();                                                            // no English bubble
  const msg = fieldMessage(el);
  el.setAttribute("aria-invalid", "true");
  const had = el.getAttribute("title");
  el.title = msg;
  const clear = () => {
    el.removeAttribute("aria-invalid");
    if (el.title === msg) { if (had == null) el.removeAttribute("title"); else el.title = had; }
  };
  el.addEventListener("input", clear, { once: true });
  el.addEventListener("change", clear, { once: true });
  if (Date.now() - FIELD_MSG_AT < 300) return;                                   // one message per submit: the first field
  FIELD_MSG_AT = Date.now();
  const label = el.closest("label")?.firstChild?.textContent?.trim();
  toast(label ? `${label}: ${msg}` : msg, true);
  // a hidden select behind a search box (supplier picker): the box the person sees gets the focus
  const shown = el.classList.contains("spHide") ? el.parentElement?.querySelector(".spIn") || el : el;
  shown.focus?.();
}, true);

// The one sentence a write says when the approval box it needed was left behind on another screen (approvalLeftScreen
// below). It is a note, not a failure, so toast() keeps it yellow even when a screen's catch asks for a red one.
const APPROVAL_LEFT_SCREEN = "العملية محتاجة موافقة وانت سبت شاشتها، افتحها تاني";

function toast(msg, isError = false, ms = 0) {   // isError: true = red failure, "warn" = yellow note (QA-29)
  const t = $("#toast");
  // That sentence is a note wherever it is shown: the screen whose box was left throws it, and its catch asks for a
  // red toast, but nothing failed there.
  if (msg === APPROVAL_LEFT_SCREEN) isError = "warn";
  t.textContent = msg;
  t.className = isError === "warn" ? "warn" : isError ? "error" : "";
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), ms || (isError ? 7000 : 3000));
}

const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random());

// ------------------------------------------------------------------ on-screen approval
// The owner or a manager types his PIN on this screen; the server checks it once and gives back a
// token for that one action (permission + API path) for 90 seconds, on this screen only (cleared when
// leaving it). The PIN itself is never kept (#137).
let APPROVAL = null;
const approvalHeaders = (action, operation) => {
  if (APPROVAL && APPROVAL.until > Date.now()) return APPROVAL.action === action && APPROVAL.operation === operation ? { "X-Approval": APPROVAL.token } : {};
  APPROVAL = null; return {};
};
window.addEventListener("hashchange", () => { APPROVAL = null; });

// Owner request 31: a new item that looks like one already there. The warning names the existing item; adding it
// anyway is the owner's or a manager's call (items.add_duplicate), anyone else is told so before his PIN is asked.
function confirmSimilarItem(err) {
  const names = (err.details?.duplicates || []).map((x) => x.label || x.name || x.name_en).filter(Boolean).join("، ");
  return ME?.permissions?.includes("items.add_duplicate")
    ? confirm(`يوجد صنف مشابه: ${names}\nهل أنت متأكد أنه صنف مختلف؟`)
    : confirm(`يوجد صنف مشابه: ${names}\nإضافته تاني محتاجة موافقة المالك أو المدير. تكمل؟`);
}
async function askApproval(details, message, method, path, operation) {
  let list = [];
  try { list = (await api("/api/approvers")).approvers; } catch { /* offline */ }
  if (!list.length) {
    toast(`${message}. لا يوجد مالك أو مدير لديه رقم سري للموافقة — يضبط المالك رقمه من صفحة "حسابي"`, true);
    return false;
  }
  let dlg = $("#approveDlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "approveDlg"; document.body.append(dlg); }
  const summary = details?.summary;
  const facts = summary ? [
    summary.amount == null ? null : `المبلغ: ${money(summary.amount)} ج`,
    summary.public_price == null ? null : `السعر: ${money(summary.public_price)} ج`,
    summary.qty == null ? null : `الكمية: ${summary.qty}`,
  ].filter(Boolean) : [];
  dlg.innerHTML = `<form method="dialog" class="approve">
    <h2>يحتاج إلى موافقة</h2>
    <p class="badge b-warn">⚠ ${esc(details?.label || message)}</p>
    <p class="muted">${esc(message)}</p>
    ${summary ? `<p class="small"><bdi>${esc(summary.target)}</bdi>${facts.map((fact) => ` · <span>${esc(fact)}</span>`).join("")}</p>` : ""}
    <label class="f">من سيوافق <select name="who">${list.map((a) => `<option value="${esc(a.id)}">${esc(a.full_name)} — ${esc(a.role_name)}</option>`).join("")}</select></label>
    <label class="f">رقمه السري <input name="pin" type="password" inputmode="numeric" autocomplete="off" maxlength="6" required></label>
    <p class="badge b-err" data-err hidden></p>
    <div class="row mt"><button class="btn" value="ok">موافقة</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div>
  </form>`;
  dlg.showModal();
  dlg.querySelector("[name=pin]").focus();
  return await new Promise((resolve) => {
    const form = dlg.querySelector("form");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (e.submitter?.value === "cancel") { dlg.close(); resolve(false); return; }
      const who = form.who.value, pin = form.pin.value.trim(), err = dlg.querySelector("[data-err]");
      const r = await fetch("/api/approvals/check", { method: "POST", credentials: "same-origin",
        headers: { "X-Requested-With": "pharm", "Content-Type": "application/json", "X-Approver": who, "X-Approver-Pin": pin },
        body: JSON.stringify({ permission: details?.permission || "", method, path, challenge: details?.challenge,
          previous: APPROVAL && APPROVAL.id === who && APPROVAL.action === `${method} ${path}` && APPROVAL.operation === operation && APPROVAL.until > Date.now() ? APPROVAL.token : null }) });
      const d = await r.json().catch(() => ({}));
      const enough = r.ok && d.ok && d.token && (details?.permission !== "discount" || d.discount_limit_bp >= (details.requested_bp || 0));
      if (!enough) {
        err.hidden = false;
        err.textContent = !r.ok ? `✕ ${d?.error?.message || "الرقم السري غير صحيح"}` : "✕ الشخص الذي اخترته لا يملك هذه الصلاحية";
        form.pin.value = ""; form.pin.focus(); return;
      }
      APPROVAL = { id: who, action: `${method} ${path}`, operation, token: d.token, until: Date.now() + Math.max(0, (d.expires_in || 90) - 5) * 1000 };
      dlg.close(); resolve(true);
    });
    dlg.addEventListener("cancel", () => resolve(false), { once: true });
  });
}

const API = { busy: 0, last: 0 };
// set by wireRange() while a period change starts its reads: a GET answered after a newer choice is dropped (#324 R25)
let RANGE_CALL = null;
const RANGE_SEQ = {};
const API_MAX_APPROVALS = 8;                    // more than any action needs; stops a loop
// Money forms: the same POST (path + body) sent again within 4 seconds is a double click or a double
// Enter, so it carries the SAME Idempotency-Key and the server replays or refuses it instead of posting
// twice. Only these routes: repeating a cashier action on purpose (the same item scanned twice) stays two.
const ONCE_MS = 4000, ONCE_SENT = new Map();
// A money form whose every attempt lost its answer has an UNKNOWN outcome: sent again unchanged, however much
// later, it carries the same key, so the server replays it or says it is unconfirmed instead of posting a second
// time. The key is dropped once any answer comes back (#324 M2-10).
const UNSURE = new Map();
const ONCE_PATHS = [/^\/api\/customers\/[^/]+\/payments$/, /^\/api\/expenses$/, /^\/api\/expense-schedules\/[^/]+$/,
  /^\/api\/staff$/, /^\/api\/suppliers\/[^/]+\/pay$/, /^\/api\/cash\/movements$/, /^\/api\/estock\/sales\/[^/]+\/return$/,
  // money accounts (F105/F108): a transfer, the owner's money in or out, a count, an opening fix, a reconciliation
  /^\/api\/money\/transfer$/, /^\/api\/money\/owner$/, /^\/api\/money\/accounts\/[^/]+\/(count|adjust)$/, /^\/api\/reconcile$/,
  // part 3 item 2: an opening balance corrected after the move
  /^\/api\/opening-balances\/(supplier|customer)\/[^/]+$/,
  // part 3 item 6a: a return with its replacement sale
  /^\/api\/sales\/[^/]+\/(exchange|return)$/,
  /^\/api\/purchases\/[^/]+\/approve$/,
  // a return to a supplier (by item or from its invoice): an unanswered save sent again replays (Codex P1 on #396)
  /^\/api\/supplier-returns$/,
  // a hand stock adjustment (Codex audit 10/12/2026 S2): a double press posted +5 twice, so the same press
  // within the same 4 seconds carries the same key and the server replays it instead of posting a second movement
  /^\/api\/items\/[^/]+\/adjust$/,
  // U4-2: an order recorded as sent: an unanswered «اتبعتت» pressed again replays, never a second order (Codex P2 on #433)
  /^\/api\/procurement\/orders$/,
  /^\/api\/items\/[^/]+\/pack-fix$/, /^\/api\/estock\/(pack-review|customer-name-review)\/[^/]+$/];
function onceKey(method, apiPath, bodyText) {
  if (!onceKey.applies(method, apiPath, bodyText)) return null;
  const now = Date.now(), sig = `${method} ${apiPath} ${bodyText}`;
  if (UNSURE.has(sig)) return UNSURE.get(sig);
  for (const [k, v] of ONCE_SENT) if (now - v.at >= ONCE_MS) ONCE_SENT.delete(k);
  const hit = ONCE_SENT.get(sig);
  if (hit) return hit.key;
  const key = newKey();
  ONCE_SENT.set(sig, { key, at: now });
  return key;
}
onceKey.applies = (method, apiPath, bodyText) => method === "POST" && bodyText !== undefined && ONCE_PATHS.some((re) => re.test(apiPath));
let navigation = 0;
const routeHash = () => location.hash || "#/home";
function onThisScreen() {
  const id = navigation, hash = routeHash();
  return () => id === navigation && hash === routeHash();
}

// The screen's identity is its hash plus a count of the real changes of that hash. route() also runs again on the hash
// it is already on (gsGo), and that is the same screen; a person who leaves and comes back is not, even to the same
// hash, so a box left behind must not open on the screen he came back to.
let SCREEN_EPOCH = 0, SCREEN_HASH = routeHash();
function routeRan() {                           // route() calls this first: one bump per real change of the hash
  const hash = routeHash();
  if (hash === SCREEN_HASH) return;
  SCREEN_HASH = hash;
  SCREEN_EPOCH++;
}

// A request that never answers must not hang the screen: the till talks to its own server, so a normal call answers
// in milliseconds. The slow ones do real work on the server (a report over a period, a backup, an import, printing
// on a printer, a purchase plan) and keep a long budget. A restore or an update moves a whole database or package
// through the server and can be gigabytes, so it gets the longest one. The finished-sale panel's device read is
// polled inside its own 60 s budget, so it gives up sooner: an answer that is not here in 10 s is not coming, and
// the panel says so instead of staying on «… جاري تجهيز الإيصال» (Codex P2 on #674, reviewer 07/12).
const API_FAST_MS = 10000, API_TIMEOUT_MS = 30000, API_SLOW_MS = 180000, API_RESTORE_MS = 900000;
const FAST_API = /^\/api\/sales\/[^/]+\/devices$/;
// long work on the server: a report over a period (the daily reports, and a contract's own report), a backup, an
// import, printing, an export, a purchase plan, approving a stock count
const SLOW_API = /^\/api\/(reports|backup|imports|print|export|procurement)(\/|$)|^\/api\/(purchases|hospital-store)\/import$|^\/api\/counts\/[^/]+\/approve$|^\/api\/contracts\/[^/]+\/report$/;
// moving a whole database or package through the server: minutes, and a restore can be gigabytes
const LONG_API = /^\/api\/(setup\/restore|settings\/device-restore\/(preview|apply))$/;
const UPDATE_API = /^\/api\/system\/update$/;            // POST prepares and installs an update; GET is just the status
function apiWait(method, apiPath) {
  if (FAST_API.test(apiPath)) return API_FAST_MS;
  if (LONG_API.test(apiPath) || (UPDATE_API.test(apiPath) && method !== "GET")) return API_RESTORE_MS;
  if (SLOW_API.test(apiPath)) return API_SLOW_MS;
  return API_TIMEOUT_MS;
}
// A call the server never answered. The screen says so and the cashier can press again; a write may have landed, so
// it keeps its Idempotency-Key for the retry, like an unanswered save over a dropped connection (UNSURE).
function apiTimeout(wait, sig, opts) {
  if (sig && opts.headers["Idempotency-Key"]) UNSURE.set(sig, opts.headers["Idempotency-Key"]);
  const err = new Error(`الخادم مبيردّش — الطلب اتلغى بعد ${Math.round(wait / 1000)} ثانية. جرّب تاني`);
  err.code = "timeout";
  return err;
}

// A write whose answer asks for approval after the person left its screen. The box belongs to the screen that asked:
// opened on another one it asks the owner to approve a form nobody is looking at, and approving it would send that
// write again from the screen he is on. The server refused it before running it: the permission check raises the 403
// and a challenge is attached only when nothing was committed, so nothing was written and nothing needs undoing. The
// client just does not ask, and does not send it again. One yellow note instead of a red failure, since nothing failed.
function approvalLeftScreen() {
  toast(APPROVAL_LEFT_SCREEN, "warn");
  // a code of its own, so a screen can tell this from a refusal of the write itself and say nothing more
  const err = new Error(APPROVAL_LEFT_SCREEN);
  err.code = "approval_left_screen";
  return err;
}

// quiet403: a 403 on this call means "nothing to show" and is never turned into an approval box (the strip:
// a person without inventory.read must not be asked for the owner's PIN every ten minutes)
async function api(path, { method = "GET", body, form, settleAfterNavigation = false, quiet403 = false, _approvals = 0, _key = null, _asked = [] } = {}) {
  const apiPath = path.split("?")[0], range = method === "GET" ? RANGE_CALL : null;
  const wait = apiWait(method, apiPath);
  const current = method === "GET" && !settleAfterNavigation ? onThisScreen() : () => true;
  // Where the person was when a write left: the approval box below belongs to that screen (that hash, before any real
  // change of it), never to another screen, and never to one redrawn from the same hash after he left it
  const sentFrom = ["GET", "HEAD"].includes(method) ? null : { hash: routeHash(), epoch: SCREEN_EPOCH };
  let sig = null;
  const opts = { method, headers: { "X-Requested-With": "pharm", "X-UI-Lang": (typeof I18N !== "undefined" && I18N.on) ? "en" : "ar" }, credentials: "same-origin" };
  if (form) opts.body = form;
  else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
    _key = _key || onceKey(method, apiPath, opts.body);
    if (onceKey.applies(method, apiPath, opts.body)) sig = `${method} ${apiPath} ${opts.body}`;
  }
  // A write approval uses the same operation key as the request and its retries.
  if (!["GET", "HEAD"].includes(method) && !path.startsWith("/api/auth/") && !path.startsWith("/api/setup")) opts.headers["Idempotency-Key"] = _key || newKey();
  Object.assign(opts.headers, approvalHeaders(`${method} ${apiPath}`, opts.headers["Idempotency-Key"]));
  let r, data, ctl = null, timer = null;
  API.busy++;                                     // a screen with a request in flight is never reloaded by itself (#153)
  try {
    for (let attempt = 0; ; attempt++) {
      // Leave the abandoned view suspended, including its catch/final render paths.
      if (!current()) return new Promise(() => {});
      ctl = new AbortController();
      timer = setTimeout(() => ctl.abort(), wait);
      try { r = await fetch(path, { ...opts, signal: ctl.signal }); break; }
      catch (netErr) {
        clearTimeout(timer);
        if (!current()) return new Promise(() => {});
        // the server never answered: say so now, not after three tries of the same silence
        if (ctl.signal.aborted) throw apiTimeout(wait, sig, opts);
        if (method === "GET" && attempt >= 1) throw new Error("لا يوجد اتصال بالخادم");
        if (attempt >= 2) {
          if (sig && opts.headers["Idempotency-Key"]) UNSURE.set(sig, opts.headers["Idempotency-Key"]);
          throw new Error("لا يوجد اتصال بالخادم — لم يتأكد حفظ العملية، راجعها قبل التكرار");
        }
        await new Promise((res) => setTimeout(res, 800 * (attempt + 1)));
      }
    }
    // an answer that started and never finished is cut by the same signal
    data = await r.json().catch((e) => { if (ctl.signal.aborted) throw apiTimeout(wait, sig, opts); return {}; });
    if (!current() || (range && RANGE_SEQ[range.id] !== range.seq)) return new Promise(() => {});   // a newer period was chosen
    // an answer came: the outcome is known, unless the server itself says the first attempt is unconfirmed
    if (sig && data?.error?.code !== "idempotency_unconfirmed") UNSURE.delete(sig);
    // An acknowledged partial return can be followed by another of the same quantity.
    if (sig && r.ok && /^\/api\/sales\/[^/]+\/return$/.test(apiPath)) ONCE_SENT.delete(sig);
  } finally { clearTimeout(timer); API.busy--; API.last = Date.now(); }
  // one approval per distinct permission the action needs (a late restricted return of someone else's
  // invoice needs four), each added to the same token; a permission asked twice means it was not granted
  const perm = data?.error?.details?.permission;
  if (!quiet403 && !r.ok && r.status === 403 && data?.error?.code === "approval_required" && _approvals < API_MAX_APPROVALS
      && !_asked.includes(perm) && data.error.details?.challenge) {
    // the person left that screen: no box here, and the write is not sent again from this one
    if (sentFrom && (sentFrom.hash !== routeHash() || sentFrom.epoch !== SCREEN_EPOCH)) throw approvalLeftScreen();
    if (await askApproval(data.error.details, data.error.message, method, apiPath, opts.headers["Idempotency-Key"])) return api(path, { method, body, form, settleAfterNavigation, _approvals: _approvals + 1, _key: opts.headers["Idempotency-Key"], _asked: [..._asked, perm] });
  }
  if (!r.ok && opts.headers["X-Approval"] && ["approval_expired", "approval_mismatch", "approval_used", "approver_invalid"].includes(data?.error?.code)) {
    APPROVAL = null;
    // same Idempotency-Key: if the first attempt did post, the server replays it instead of posting again
    if (_approvals < API_MAX_APPROVALS) return api(path, { method, body, form, settleAfterNavigation, _approvals: _approvals + 1, _key: opts.headers["Idempotency-Key"], _asked: [] });
  }
  if (!r.ok) {
    if (r.status === 401 && !path.startsWith("/api/auth")) { ME = null; resetTopbar(); location.hash = "#/login"; }
    // The server did answer (r.status); only the body was not the error the screen knows how to read.
    // Saying «خطأ في الاتصال» here claimed a connection problem the program never had: a print that failed after a
    // close that had already saved put a red toast next to «تم إغلاق الشيفت» for a request that closed nothing.
    const err = new Error(data?.error?.message || `رد غير مفهوم من البرنامج (كود ${r.status})`);
    // the code is kept so the screen can tell a print that failed from a real refusal (a 404 «المرتجع غير موجود»
    // is not a printer problem); only a body it could not read gets the marker
    err.code = data?.error?.code || "unreadable_response"; err.details = data?.error?.details;
    throw err;
  }
  return data;
}

// One request per press: the button is off while its request runs (a double click or a second Enter does nothing).
async function withBusy(btn, fn) {
  if (btn?.disabled) return;
  if (btn) btn.disabled = true;
  try { return await fn(); } finally { if (btn) btn.disabled = false; }
}

// A hidden frame prints the page (print.js prints on load): no new tab, so a pop-up blocker cannot stop it
// even after an await. The frame stays until the next print, so the print dialog keeps its document.
function printInFrame(url) {
  document.getElementById("printFrame")?.remove();
  const f = document.createElement("iframe");
  f.id = "printFrame";
  f.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0";
  f.src = url;
  document.body.appendChild(f);
}

// Receipt-like papers print from inside the program, straight to the till's receipt printer: no page, no print
// dialog. A page (printInFrame) is only ever a CHOICE: the cashier presses «اطبع في صفحة» in the dialog below, or the
// owner set the receipt printer to "browser" on purpose. Never a silent fallback.
const PRINT_DOCS = {
  receipt: { api: "/api/print/receipt/", page: "/receipt/", sent: "✓ أُرسل الإيصال للطابعة" },
  return: { api: "/api/print/return-receipt/", page: "/return-receipt/", sent: "✓ أُرسل إيصال المرتجع للطابعة" },
  shift: { api: "/api/print/shift-report/", page: "/shift-report/", sent: "✓ أُرسل تقرير الشيفت للطابعة" },
  "supplier-return": { api: "/api/print/supplier-return/", page: "/supplier-return/", sent: "✓ أُرسل إذن المرتجع للطابعة" },
};
async function printDoc(kind, id, { given = 0, modal = false } = {}) {
  const doc = PRINT_DOCS[kind], pageUrl = doc.page + encodeURIComponent(id) + (kind === "receipt" && given ? `?given=${given}` : "");
  try {
    await api(doc.api + encodeURIComponent(id), { method: "POST", body: kind === "receipt" && given ? { given } : {} });
    toast(doc.sent);
    return "printer";
  } catch (er) {
    if (er.code === "no_printer" && er.details?.browser_on_purpose) { printInFrame(pageUrl); return "page"; }   // the owner's choice
    // A print that failed, and a request whose answer could not be read, are both «nothing was printed»: the
    // dialog names the reason and offers the page. Anything else is a real refusal (no such return, no permission)
    // and stays the red toast it always was — a retry button would never work for it.
    if (["no_printer", "print_failed", "unreadable_response"].includes(er.code)) {
      printChoiceDialog({ message: er.message, noPrinter: er.code === "no_printer", pageUrl, modal,
                          retry: () => printDoc(kind, id, { given, modal }) });
      return "asked";
    }
    toast(er.message, true);
    return "error";
  }
}
// The cashier is told why nothing was printed and picks: fix the printer (settings / try again), or print on a page.
function printChoiceDialog({ message, noPrinter, pageUrl, retry, modal = false }) {
  document.getElementById("printChoice")?.remove();
  const d = document.createElement("dialog");
  d.id = "printChoice";
  if (!modal) d.className = "soft";        // nobody pressed print: the screen behind stays usable (a modal swallowed the next press)
  d.innerHTML = `<form method="dialog" class="formgrid"><h2>${noPrinter ? "طابعة الإيصال غير مضبوطة" : "الإيصال لم يُطبع"}</h2>
    <p>${esc(message || "")}</p><p class="muted small">لم تُفتح أي صفحة طباعة. اختر:</p>
    <div class="row">${noPrinter ? `<button class="btn" value="settings">افتح الإعدادات</button>` : `<button class="btn" value="retry">أعد المحاولة</button>`}
      <button class="btn secondary" value="page">اطبع في صفحة</button><button class="btn secondary" value="cancel" formnovalidate>إغلاق</button></div></form>`;
  document.body.append(d);
  d.addEventListener("close", () => {
    const v = d.returnValue;
    d.remove();
    if (v === "settings") location.hash = "#/system";
    else if (v === "retry") retry?.();
    else if (v === "page") printInFrame(pageUrl);
  });
  const was = document.activeElement;
  if (modal) d.showModal(); else { d.show(); if (was && was !== document.body) was.focus?.(); }   // show() moves focus into the card: give it back
  if (modal) d.querySelector("button").focus();   // a card nobody asked for never takes the keyboard (the next scan + Enter would press its button)
}
// Any button with data-print="receipt|return|shift|supplier-return" and data-id prints that paper.
document.addEventListener("click", (e) => {
  const b = e.target.closest?.("[data-print]");
  if (!b || !PRINT_DOCS[b.dataset.print]) return;
  e.preventDefault();
  withBusy(b, () => printDoc(b.dataset.print, b.dataset.id, { modal: true }));   // the person pressed print: ask them squarely
});

// ------------------------------------------------------------------ dhikr ticker, expiry strip and work hours (U3-7)
// The ticker and the near-expiry strip are passive strips at the very bottom (never over a button, hidden in print);
// the layout reserves their height (--dhikr-h, --alertbar-h) so nothing is ever drawn behind them, and the
// work-hours reminder is one toast WARN_MIN minutes before the end of the person's hours. Neither stops work.
let STAFF_UI = null, STAFF_TIMERS = [], STAFF_LOADING = null, WANT_EXPIRY = false;
// the dhikr strip's own motion (owner 10/12): one line every 20 s, sliding down from the top of the strip in 0.6 s.
// It is transform and opacity only, inside the strip's fixed 1.4em box, so the strip keeps its height and nothing
// on the screen moves or scrolls. "off" in localStorage means someone pressed the button on this screen: the strip
// comes back still after a reload, and a second press (which stores "on") brings the motion back for good.
const DHIKR_EVERY = 20000, DHIKR_SLIDE = 600;
const dhikrReducedMotion = () => typeof matchMedia === "function"
  && matchMedia("(prefers-reduced-motion: reduce)").matches;
function dhikrMotionStored() { try { return localStorage.getItem("dhikrMotion"); } catch { return null; } }
function dhikrMotionSet(v) { try { localStorage.setItem("dhikrMotion", v); } catch { /* storage blocked: this screen only */ } }
function staffUiStop() {                 // on sign-out and before every reload of the settings (review P1)
  STAFF_TIMERS.forEach(clearInterval); STAFF_TIMERS = [];
  document.getElementById("dhikrBar")?.remove();
  const strip = document.getElementById("alertBar");
  if (strip) strip.hidden = true;
  document.body.style.removeProperty("--dhikr-h");
  document.body.style.setProperty("--alertbar-h", "0px");
}
// Arabic counts: 1 «شهر», 2 «شهرين», 3 to 10 «شهور», 11 and above «شهر» (the same words the expiry list uses)
const monthsWord = (n) => (n === 1 ? "شهر" : n === 2 ? "شهرين" : n <= 10 ? "شهور" : "شهر");
// «6 شهور», «شهرين» (no digit in front: the word already means two), «1 شهر»
const monthsPhrase = (n) => (n === 2 ? monthsWord(n) : `${n} ${monthsWord(n)}`);
// the lots themselves: 1 «تشغيلة», 2 «تشغيلتين», 3 to 10 «N تشغيلات», 11 and above «N تشغيلة»
const lotsWord = (n) => (n === 1 ? "تشغيلة" : n === 2 ? "تشغيلتين" : n <= 10 ? `${n} تشغيلات` : `${n} تشغيلة`);
// days left or gone: 1 «يوم», 2 «يومين», 3 to 10 «N أيام», 11 and above «N يوم»
const daysWord = (n) => (n === 1 ? "يوم" : n === 2 ? "يومين" : n <= 10 ? `${n} أيام` : `${n} يوم`);
// The shared translator swaps whole texts and multi-word phrases and never touches digits, so a counted sentence
// has to be written in English here, with real plurals: otherwise an English screen shows half Arabic, scrambled
// under dir=ltr. The strip and the report heading know their own numbers, so they say their own sentence.
const isEn = () => typeof I18N !== "undefined" && I18N.on;
const en = (n, one, many) => `${n} ${n === 1 ? one : many}`;
// the expiry report's heading and its export title, in the screen's own language
const expiryHeading = (months, count) => (isEn() ? `Expiry within ${en(months, "month", "months")} (${count})`
  : `الصلاحية خلال ${monthsPhrase(months)} (${count})`);
const expiryTitle = (months) => (isEn() ? `Expiry report (${en(months, "month", "months")})`
  : `تقرير الصلاحية (${monthsPhrase(months)})`);
function alertBarTextEn(a, short = false) {
  const one = a.nearest?.[0], name = one ? (one.name_en || one.name_ar || "") : "";
  const left = one ? Math.abs(one.days_left) : 0, gone = !!one && one.days_left < 0;
  const months = en(a.months, "month", "months"), days = en(left, "day", "days");
  const expired = `${en(a.expired, "lot", "lots")} ${a.expired === 1 ? "has" : "have"} expired`;
  const tail = one ? (gone ? `${days} ago` : `in ${days}`) : "";
  if (short) {                                    // under 700px: the same counts, shortest words, no item name
    const within = a.near ? `${en(a.near, "lot", "lots")} within ${months}` : "";
    const head = a.expired ? (within ? `✕ ${expired} · ${within}` : `✕ ${expired}`) : `⚠ ${within}`;
    return tail ? `${head} — ${tail}` : head;
  }
  const near = a.near ? `${en(a.near, "lot", "lots")} ${a.near === 1 ? "ends" : "end"} within ${months}` : "";
  const head = a.expired ? (near ? `✕ ${expired} · ${near}` : `✕ ${expired}`) : `⚠ ${near}`;
  return one ? `${head} — nearest ${name} ${gone ? `ended ${days} ago` : `ends in ${days}`}` : head;
}
// one calm line: the count first, then the lot to pull off the shelf first (owner: no movement, nothing over a button)
function alertBarText(a, short = false) {
  if (isEn()) return alertBarTextEn(a, short);    // an English screen gets its own sentence, not a translation
  const one = a.nearest?.[0], name = one ? (one.name_ar || one.name_en || "") : "";
  const left = one ? Math.abs(one.days_left) : 0, gone = !!one && one.days_left < 0;
  const window = monthsPhrase(a.months);          // the number he chose, said correctly for every count
  const days = gone ? `قبل ${daysWord(left)}` : `بعد ${daysWord(left)}`;
  // nothing near: no «0 تشغيلات» segment in either form (a zero carries no information and costs the phone its line)
  if (short) {                                    // under 700px: the shortest words that stay true, no item name
    const near = a.near ? `${lotsWord(a.near)} خلال ${window}` : "";
    const head = a.expired ? (near ? `✕ ${lotsWord(a.expired)} منتهية · ${near}` : `✕ ${lotsWord(a.expired)} منتهية`)
                           : `⚠ ${near}`;
    return one ? `${head} — ${days}` : head;
  }
  const tail = one ? ` — أقربها ${name} ${gone ? `انتهت ${days}` : days}` : "";   // the lot to pull first, always
  if (a.expired) {
    const head = a.near ? `✕ ${lotsWord(a.expired)} منتهية الصلاحية · ${lotsWord(a.near)} تنتهي خلال ${window}`
                        : `✕ ${lotsWord(a.expired)} منتهية الصلاحية`;
    return head + tail;
  }
  return `⚠ ${lotsWord(a.near)} تنتهي خلال ${window}` + tail;
}
function renderAlertBar(a) {
  const bar = $("#alertBar");
  if (!bar) return;
  const show = !!(a && a.on && (a.expired || a.near));
  bar.hidden = !show;
  document.body.style.setProperty("--alertbar-h", "0px");
  if (!show) return;                    // zero lots: no bar at all, and its height goes back to the layout
  bar.classList.toggle("err", !!a.expired);
  bar.innerHTML = `<span class="wide">${esc(alertBarText(a))}</span><span class="narrow">${esc(alertBarText(a, true))}</span>`;
  bar.title = alertBarText(a);
  document.body.style.setProperty("--alertbar-h", `${bar.offsetHeight}px`);
}
// minutes left until a shift end «HH:MM» seen from `now` (the end after midnight when it is still ahead)
function shiftEndLeft(now, endHHMM) {
  const [eh, em] = endHHMM.split(":").map(Number), p = cairoParts(now);     // the shift's hours are Cairo's
  let left = (eh * 60 + em) - (p.H * 60 + p.M);
  if (left < -12 * 60) left += 24 * 60;                                      // the end is after midnight
  return left;
}
async function staffUi(force = false) {
  const uid = ME?.user?.id;
  if (!uid || (!force && STAFF_UI?.uid === uid && STAFF_TIMERS.length) || STAFF_LOADING === uid) return;
  STAFF_LOADING = uid;
  let cfg;
  // the strip is read next to the settings, not after them: a slow stock count never delays the screen
  const strip = api("/api/alerts/expiry", { settleAfterNavigation: true, quiet403: true }).catch(() => null);
  // a failed reload keeps the running strip, reminder and refresh (Codex P2 on #421): nothing is stopped before
  try { cfg = { uid, ...(await api("/api/settings/staff-ui", { settleAfterNavigation: true })) }; } catch { STAFF_LOADING = null; return; }
  STAFF_LOADING = null;
  if (ME?.user?.id !== uid) return;      // someone else signed in meanwhile
  staffUiStop();
  STAFF_UI = cfg;
  // the owner's changes reach open sessions within 10 minutes (Codex P2 on #421)
  STAFF_TIMERS.push(setInterval(() => { staffUi(true); }, 600000));
  if (cfg.dhikr.length) {
    const bar = Object.assign(document.createElement("div"), { id: "dhikrBar", className: "dhikr noprint" });
    bar.style.cssText = "position:fixed;left:var(--dhikr-left,0px);right:var(--dhikr-right,0px);bottom:var(--dhikr-bottom,0px);height:1.4em;line-height:1.4em;font-size:.8em;opacity:.75;"
      + "pointer-events:none;overflow:hidden;white-space:nowrap;text-align:center;z-index:1;background:var(--panel,transparent)";
    // the button is the only part of the strip that takes a click: the strip itself stays pointer-events: none, so
    // nothing under it is ever blocked (CSS: .dhikr-stop)
    const stop = Object.assign(document.createElement("button"), { type: "button", className: "dhikr-stop" });
    bar.append(stop);
    let i = 0, current = null, timer = null;
    const paint = (slide) => {                 // the next dhikr, on its own line, over the one that is leaving
      const line = Object.assign(document.createElement("span"), { className: "dhikr-line",
                                                                   textContent: cfg.dhikr[i++ % cfg.dhikr.length] });
      line.setAttribute("aria-hidden", "true");   // read by nobody: the strip is decoration, the button is not
      const old = current;
      bar.insertBefore(line, stop);            // the button stays the last child, so it draws over both lines
      current = line;
      if (!slide || !old) { old?.remove(); return; }
      line.animate([{ transform: "translateY(-100%)", opacity: 0 }, { transform: "translateY(0)", opacity: 1 }],
                   { duration: DHIKR_SLIDE, easing: "ease-out" });
      const out = old.animate([{ transform: "translateY(0)", opacity: 1 }, { transform: "translateY(100%)", opacity: 0 }],
                              { duration: DHIKR_SLIDE, easing: "ease-in" });
      out.finished.then(() => old.remove(), () => old.remove());   // cancelled (a press): it leaves all the same
    };
    const stored = dhikrMotionStored();
    let moving = stored === "on" || (stored !== "off" && !dhikrReducedMotion());   // the person's press wins
    const label = () => (moving ? "إيقاف حركة الذكر" : "تشغيل حركة الذكر");
    const syncStop = () => { stop.textContent = moving ? "⏸" : "▶"; stop.title = label();
      stop.setAttribute("aria-label", label()); };
    const startTicker = () => { if (!moving || timer) return; timer = setInterval(() => paint(true), DHIKR_EVERY);
      STAFF_TIMERS.push(timer); };
    stop.addEventListener("click", () => {
      moving = !moving;
      dhikrMotionSet(moving ? "on" : "off");
      if (moving) { startTicker(); paint(true); }     // a press that brings it back shows it at once
      else {
        clearInterval(timer); timer = null;
        bar.querySelectorAll(".dhikr-line").forEach((el) => {
          el.getAnimations().forEach((a) => a.cancel());
          if (el !== current) el.remove();            // a half-faded line leaves the strip still
        });
      }
      syncStop();
    });
    document.body.append(bar);
    document.body.style.setProperty("--dhikr-h", "1.6em");
    paint(false); syncStop(); startTicker();
  }
  renderAlertBar(await strip);           // above the dhikr bar (CSS: bottom: var(--dhikr-h))
  const h = cfg.hours;
  if (h?.end) {
    const tick = () => {
      const now = new Date(), left = shiftEndLeft(now, h.end), key = `endWarn:${uid}:${h.end}:${new Date(now.getTime() + left * 60000).toDateString()}`;
      if (left > 0 && left <= cfg.warn_min && !sessionStorageGet(key)) {
        sessionStorageSet(key, "1");
        toast(`⏰ شيفتك بيخلص الساعة ${h.end} (فاضل ${Math.ceil(left)} دقيقة): لو هتمشي اقفل الشيفت وسجّل انصرافك`);
      }
    };
    tick(); STAFF_TIMERS.push(setInterval(tick, 60000));
  }
}
function sessionStorageGet(k) { try { return sessionStorage.getItem(k); } catch { return null; } }
function sessionStorageSet(k, v) { try { sessionStorage.setItem(k, v); } catch { /* blocked storage: warn again later */ } }

// ------------------------------------------------------------------ routing
const routes = [
  [/^#\/login$/, viewLogin],
  [/^#\/setup$/, viewSetup],
  [/^#\/purchases$/, async () => { await viewPurchases(); estockPanel("list", "purchase"); }],
  [/^#\/purchases\/([\w-]+)$/, viewInvoice],
  [/^#\/items$/, viewItems],
  [/^#\/items\/([\w-]+)\/edit$/, viewItemEdit],
  [/^#\/items\/([\w-]+)$/, async (id) => { await viewItem(id); estockPanel("item", id); }],
  [/^#\/categories$/, viewCategories],
  [/^#\/groups$/, viewGroups],
  [/^#\/shift$/, viewShift],
  [/^#\/money$/, viewMoney],
  [/^#\/money\/([\w-]+)$/, viewMoneyAccount],
  [/^#\/reconcile$/, viewReconcile],
  [/^#\/exchange$/, viewExchange],
  [/^#\/opening-fix$/, viewOpeningFix],
  [/^#\/suppliers$/, viewSuppliers],
  [/^#\/suppliers\/([\w-]+)$/, async (id) => { await viewSupplier(id); estockPanel("supplier", id); }],
  [/^#\/estock(?:\?.*)?$/, viewEstock],
  [/^#\/estock\/(sale|sale_return|purchase)\/([^/?]+)$/, viewEstockInvoice],
  [/^#\/estock-statement\/(customer|supplier)\/([\w-]+)$/, viewEstockStatement],
  [/^#\/estock-item\/([\w-]+)$/, viewEstockItem],
  [/^#\/shortages$/, viewShortages],
  [/^#\/shortage-book$/, viewShortageBook],
  [/^#\/transfers$/, viewTransfers],
  [/^#\/audit$/, viewAudit],
  [/^#\/supplier-returns\/invoice$/, viewSupplierReturnInvoice],
  [/^#\/supplier-returns(?:\/(new|[\w-]+))?(?:\?.*)?$/, viewSupplierReturns],
  [/^#\/customers$/, viewCustomers],
  [/^#\/expenses$/, viewExpenses],
  [/^#\/home$/, viewHome],
  [/^#\/staff$/, viewStaff],
  [/^#\/attendance$/, viewAttendance],
  [/^#\/feedback$/, viewFeedback],
  [/^#\/reports$/, viewReports],
  [/^#\/owner-reports$/, viewOwnerReports],
  [/^#\/stock-check$/, viewStockCheck],
  [/^#\/profit$/, viewProfit],
  [/^#\/day-review$/, viewDayReview],
  [/^#\/hikma-claim$/, viewHikmaClaim],
  [/^#\/hospital-store$/, viewHospitalStore],
  [/^#\/dispensing-notes$/, viewDispensingNotes],
  [/^#\/item-health$/, viewItemHealth],
  [/^#\/distribution$/, viewDistribution],
  [/^#\/pack-review$/, viewPackReview],
  [/^#\/customer-name-review$/, viewCustomerNameReview],
  [/^#\/customers\/([\w-]+)$/, async (id) => { await viewCustomer(id); estockPanel("customer", id); }],
  [/^#\/import$/, viewImport],
  [/^#\/import\/([\w-]+)$/, viewImportRun],
  [/^#\/estock-move$/, viewEstockMove],
  [/^#\/recalls$/, viewRecalls],
  [/^#\/counts$/, viewCounts],
  [/^#\/procurement$/, viewProcurement],
  [/^#\/deadstock$/, viewDeadstock],
  [/^#\/sales$/, async () => { await viewSales(); estockPanel("list", "sale"); }],
  [/^#\/system$/, viewSystem],
  [/^#\/registers$/, viewRegisters],
  [/^#\/sales\/([\w-]+)$/, viewSale],
  [/^#\/pos$/, viewPos],
  [/^#\/counts\/([\w-]+)$/, viewCountSession],
  [/^#\/users$/, viewUsers],
  [/^#\/users\/([\w-]+)$/, viewUser],
  [/^#\/notifications$/, viewNotifications],
  [/^#\/me$/, viewMe],
  [/^#\/customize$/, viewCustomize],
  [/^#\/setup-printers$/, viewSetupPrinters],
];

// (د) a screen comes back the way it was left: one small memory per screen per person on this PC.
// The server stays the owner of what the screen shows; the memory carries the address, the scroll, the open
// count session and the text still sitting in a box — never an amount, never a new line, never a saved quantity.
const SCREEN_TTL = 12 * 60 * 60 * 1000;
const SCREEN_ROOTS = { purchases: "#/purchases", counts: "#/counts", customers: "#/customers" };
const SCREEN_IN_PLACE = { customers: true };   // the customer list is remembered at its own address, not deeper
const screenMemory = {
  key: (kind) => `screen:${ME?.user?.id || ""}:${kind}`,
  read(kind) {
    try {
      const m = JSON.parse(localStorage.getItem(screenMemory.key(kind)) || "null");
      if (!m || !m.hash || typeof m.savedAt !== "number" || Date.now() - m.savedAt >= SCREEN_TTL) { screenMemory.clear(kind); return null; }
      return m;
    } catch { return null; }
  },
  write(kind, hash, state) {
    if (!ME?.user?.id || !hash) return null;
    const m = { hash, state: state || {}, savedAt: Date.now() };
    try { localStorage.setItem(screenMemory.key(kind), JSON.stringify(m)); } catch { /* full storage: the screen still works */ }
    return m;
  },
  clear(kind) { try { localStorage.removeItem(screenMemory.key(kind)); } catch { /* nothing to clear */ } },
  clearAll() { Object.keys(SCREEN_ROOTS).forEach((kind) => screenMemory.clear(kind)); },
};
let SCREEN_CAPTURE = null;    // set by the open screen: () => ({ kind, hash, state })
let SCREEN_FROM_MENU = null;  // the top menu was clicked, so its root address means «bring that screen back»
let SCREEN_RESTORE = null;    // the memory handed to the screen now being drawn

// the field under the caret is saved by the screen's own save path, so there is still one save path and one version
function flushOpenField() {
  const el = document.activeElement;
  if (!el || !el.dataset || !(el.dataset.h || el.dataset.field)) return false;
  if (el.value === el.defaultValue) return false;
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return true;
}
function saveScreen() {
  const cap = SCREEN_CAPTURE;
  if (!cap || !ME?.user?.id) return;
  let c = null;
  try { c = cap(); } catch { return; }
  if (c?.kind && c.hash) screenMemory.write(c.kind, c.hash, c.state);
}
window.addEventListener("hashchange", () => { if (!ME) return; flushOpenField(); saveScreen(); });
window.addEventListener("pagehide", () => { if (!ME) return; flushOpenField(); saveScreen(); });
document.addEventListener("visibilitychange", () => { if (!ME || !document.hidden) return; flushOpenField(); saveScreen(); });
document.addEventListener("click", (e) => {
  const a = e.target?.closest?.("a[data-nav]");
  SCREEN_FROM_MENU = a && SCREEN_ROOTS[a.dataset.nav] ? a.dataset.nav : null;
});
// scroll of a screen: the page, the invoice lines pane and its summary pane
function screenScroll() {
  return { win: Math.round(window.scrollY || 0), lines: Math.round($(".invoice-lines")?.scrollTop || 0),
    side: Math.round($(".purchase-summary .invoice-side-scroll")?.scrollTop || 0) };
}
function applyScreenScroll(s) {
  if (!s) return;
  const put = () => {
    window.scrollTo(0, s.win || 0);
    const lines = $(".invoice-lines"); if (lines) lines.scrollTop = s.lines || 0;
    const side = $(".purchase-summary .invoice-side-scroll"); if (side) side.scrollTop = s.side || 0;
  };
  requestAnimationFrame(() => requestAnimationFrame(put));
}
function screenRestoreFor(kind, hash) {
  const r = SCREEN_RESTORE;
  if (!r || r.kind !== kind || r.mem.hash !== hash) return null;
  SCREEN_RESTORE = null;
  return r.mem;
}
// the top menu asks the server first: a draft invoice, an open count, the same supplier and the same order left
async function screenStillOpen(kind, mem) {
  const s = mem.state || {};
  if (kind === "customers") return true;                 // the list has nothing on the server to go stale
  try {
    if (kind === "purchases") {
      if (!s.invoiceId) return false;
      const cur = await api(`/api/purchases/${encodeURIComponent(s.invoiceId)}`);
      const inv = cur.invoice || {};
      return inv.status === "draft" && (inv.supplier_id || null) === (s.supplier_id || null)
        && (inv.supplier_type || null) === (s.supplier_type || null)
        && (cur.entry_order || []).join(",") === (s.entry_order || []).join(",");
    }
    if (kind === "counts") {
      if (!s.sessionId) return false;
      const rows = await api("/api/counts");
      return (rows || []).some((r) => r.id === s.sessionId && r.status === "open");
    }
  } catch { return false; }
  return false;
}
// a root address from the top menu brings its screen back; a back link to the list clears that memory
async function screenEnter(hash) {
  const kind = SCREEN_FROM_MENU;
  SCREEN_FROM_MENU = null;
  if (!ME?.user?.id) return false;
  if (kind && SCREEN_ROOTS[kind] === hash) {
    const mem = screenMemory.read(kind);
    if (!mem) return false;
    if (mem.hash === hash) {                    // nothing deeper to bring back: the list screen reads it itself
      if (!SCREEN_IN_PLACE[kind]) { screenMemory.clear(kind); return false; }
      SCREEN_RESTORE = { kind, mem };
      return false;
    }
    if (await screenStillOpen(kind, mem)) {
      SCREEN_RESTORE = { kind, mem };
      location.hash = mem.hash;
      return true;
    }
    screenMemory.clear(kind);       // the server moved on: the list, not a screen that no longer holds
    return false;
  }
  if (hash === "#/purchases" || hash === "#/counts") screenMemory.clear(hash.slice(2));
  return false;
}
// the quick-add boxes of a purchase invoice, in the order they sit on the screen
const QA_FIELDS = ["qaQty", "qaExp", "qaDisc", "qaNet", "qaBonus", "qaBatch", "qaPrice", "qaMargin", "qaTax", "qaTaxMode"];

async function route() {
  if (TAB_BLOCKED) return;                     // a blocked tab on a pharmacy PC (owner 04/12): no screen behind it
  navigation++;
  routeRan();
  const hash = routeHash(), current = onThisScreen();
  SCREEN_CAPTURE = null;                       // the screen that draws next says how it is remembered
  if (!ME && hash !== "#/setup") {
    try { if ((await api("/api/setup")).needed) { location.hash = "#/setup"; return; } } catch { /* offline: fall through */ }
  }
  if (!ME && hash !== "#/login" && hash !== "#/setup") {
    try { ME = await api("/api/me"); } catch { location.hash = "#/login"; return; }
  }
  $("#topbar").hidden = !ME;
  if (ME) {
    if (ME.prefs) { applyPrefs(ME.prefs); if ((ME.prefs.lang === "en") !== I18N.on || (I18N.want && I18N.want !== ME.prefs.lang)) setLanguage(ME.prefs.lang); }
    $("#who").textContent = `${ME.user.full_name} (${ME.role_name || ""}) — ${ME.organization.name}`;
    staffUi();
    $("#navUsers").hidden = !(ME.permissions.includes("users.manage") || ME.permissions.includes("users.permissions"));
    $("#navProfit").hidden = !ME.permissions.includes("costs.read");
    $("#navStaff").hidden = !ME.permissions.includes("payroll.manage");
    $("#navTransfers").hidden = !ME.permissions.includes("sales.totals");
    $("#navAudit").hidden = !ME.permissions.includes("audit.read");
    $("#navSupRet").hidden = !ME.permissions.includes("purchases.read");
    $("#navShortageBook").hidden = !ME.permissions.includes("shortages.book");
    $("#navOwnerRep").hidden = !ME.permissions.includes("sales.totals");
    $("#navCustomize").hidden = !ME.permissions.includes("settings.manage");
    if (!ME.ui) { try { ME.ui = await api("/api/settings/ui"); } catch { ME.ui = null; } }   // login answers without it
    applyNav();
    applyTopbar();
    $("#bell").hidden = !ME.permissions.includes("notifications.read");
    if (ME.notifications_unread === undefined) { ME.notifications_unread = 0; refreshBell(); } else setBell(ME.notifications_unread);
    if (!route.bellTimer) route.bellTimer = setInterval(refreshBell, 60000);
  }
  if (!ME) showStockAlert(null);
  else if (ME.stock_alert !== undefined) { showStockAlert(ME.stock_alert); delete ME.stock_alert; }
  else refreshStockAlert();
  if (ME && !route.alertTimer) route.alertTimer = setInterval(refreshStockAlert, 60000);
  // per signed-in person: after a logout and another login in the same tab, the new person's view is read now
  if (!ME) { showBackupAlert(null); clearInterval(route.backupTimer); route.backupTimer = null; route.backupUser = null; }
  else if (route.backupUser !== ME.user.id) {
    route.backupUser = ME.user.id; clearInterval(route.backupTimer);
    refreshBackupAlert(); route.backupTimer = setInterval(refreshBackupAlert, 300000);
  }
  if (ME && !route.badgeChecked) { route.badgeChecked = true; checkUpdateBadge(); }
  // (د) the top menu brings a screen back the way it was left; a back link to the list opens the list
  if (await screenEnter(hash)) return;
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.classList.toggle("active", hash.startsWith("#/" + a.dataset.nav)));
  $("#navMore")?.classList.toggle("active", !!$("#navMore .menu a.active"));
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (m) {
      try { await fn(...m.slice(1)); } catch (e) { if (current()) toast(e.message, true); }
      if (current()) setTimeout(() => { if (current()) tourAuto(); }, 400);
      return;
    }
  }
  location.hash = "#/home";
}
// the last good automatic backup in the top bar; red under it when the last run failed or it is late (two intervals)
async function refreshBackupAlert() {
  if (!ME?.permissions?.includes("settings.manage") || document.hidden) { if (!ME) showBackupAlert(null); return; }
  try { showBackupAlert(await api("/api/backup/health")); } catch { /* offline: keep what is shown */ }
}
function backupText(h) {
  if (h.failed) return `✕ آخر نسخة احتياطية تلقائية فشلت${h.last_good_at ? ` — آخر نسخة سليمة: ${stamp(h.last_good_at)}` : ""}. افتح «البرنامج والنسخ الاحتياطي».`;
  return `⚠ النسخة الاحتياطية التلقائية متأخرة — آخر نسخة سليمة: ${stamp(h.last_good_at)}. افتح «البرنامج والنسخ الاحتياطي».`;
}
function showBackupAlert(h) {
  const bar = $("#backupAlert"), when = $("#backupWhen");
  if (!bar || !when) return;
  bar.hidden = !(h && h.warn);
  when.hidden = !h || !("ok" in h);
  if (h && "ok" in h) when.textContent = `آخر نسخة احتياطية: ${h.last_good_at ? stamp(h.last_good_at) : "لا توجد بعد"}`;
  if (h && h.warn) bar.textContent = backupText(h);
  // the same warning on «المزيد» and on «البرنامج والنسخ الاحتياطي», so it is seen from any screen
  for (const id of ["#bkBadge", "#bkBadgeSys"]) { const x = $(id); if (x) x.hidden = !(h && h.warn); }
  const bk = $("#bkBadge");
  if (bk) bk.title = h && h.warn ? (h.failed ? "النسخة الاحتياطية فشلت" : "النسخة الاحتياطية متأخرة") : "";
}
// #202: red banner while the last stock integrity check found balances that do not match the stock ledger
async function refreshStockAlert() {
  if (!ME?.permissions?.includes("audit.read") || document.hidden) { if (!ME) showStockAlert(null); return; }
  try { showStockAlert((await api("/api/stock/alert")).alert); } catch { /* offline: keep what is shown */ }
}
function showStockAlert(a) {
  const bar = $("#stockAlert");
  if (!bar) return;
  bar.hidden = !a;
  if (!a) return;
  const n = Object.values(a.counts || {}).reduce((x, y) => x + y, 0);
  bar.textContent = `⚠ تنبيه: أرصدة المخزون لا تطابق حركات المخزون (${n} اختلاف، آخر فحص ${stamp(a.at)}). لم يُصلَّح شيء تلقائيًا — اضغط لفتح «مطابقة الأرصدة».`;
}
// ------------------------------------------------------------------ help, top bar, shortcuts, columns (Task 8)
const SCREENS = {
  pos: ["شاشة البيع", "sales.create"], sales: ["فواتير البيع", "sales.read"], exchange: ["مرتجع واستبدال", "sales.return"], purchases: ["الشراء", "purchases.read"],
  items: ["الأصناف", "items.read"], counts: ["الجرد", "inventory.count"], shift: ["الشيفت والخزينة", "sales.create"],
  customers: ["العملاء والآجل", "sales.read"], reports: ["التقارير", null], "owner-reports": ["تقارير المالك", "sales.totals"],
  expenses: ["المصروفات", "expenses.record"], transfers: ["مراجعة التحويلات", "sales.totals"], profit: ["الربح", "costs.read"], "day-review": ["مراجعة اليوم", "cash.see_expected"], "hikma-claim": ["مطالبة الحكمة", "costs.read"], "hospital-store": ["مخزن مستشفى الحكمة", "inventory.read"], "dispensing-notes": ["ملاحظات الصرف", "settings.manage"], "item-health": ["فحص بيانات الأصناف", "items.price"], "distribution": ["جدول التوزيع", "costs.read"],
  shortages: ["النواقص", "items.read"], "shortage-book": ["كشكول النواقص", "shortages.book"], suppliers: ["الموردون وحساباتهم", "suppliers.read"], "supplier-returns": ["مرتجعات للموردين", "purchases.read"],
  procurement: ["الطلبية", "purchases.read"], deadstock: ["الرواكد", "purchases.read"], recalls: ["تنبيهات السحب", "items.read"],
  import: ["نقل البيانات", "items.import"], users: ["المستخدمون", "users.permissions"], audit: ["سجل العمليات", "audit.read"],
  staff: ["الحضور والرواتب", "payroll.manage"], system: ["البرنامج والنسخ الاحتياطي", null], me: ["المظهر واللغة ورقمي السري", null],
  feedback: ["الشكاوى والمقترحات", null], groups: ["المجموعات العلاجية", "items.read"], notifications: ["الإشعارات", "notifications.read"],
  customize: ["تخصيص الواجهة", "settings.manage"], money: ["الخزينة الرئيسية والحسابات", "cash.see_expected"],
  "pack-review": ["مراجعة العبوات بعد النقل", "items.write"],
  "customer-name-review": ["مراجعة أسماء العملاء بعد النقل", "customers.manage"],
  reconcile: ["مطابقة الأرصدة", "cash.see_expected"], "opening-fix": ["تصحيح الأرصدة بعد النقل", "balances.correct"], estock: ["تاريخ إي ستوك", "sales.read"],
};
const canScreen = (k) => !!SCREENS[k] && (!SCREENS[k][1] || ME.permissions.includes(SCREENS[k][1]));

// Owner 07/12 (ease report, item 19-1): the eight tasks the counter does most, one tap from the home screen. Links
// only — the screen behind each tile owns its own rules, and a tile whose screen this person may not open is not
// drawn at all.
const HOME_TASKS = [["exchange", "مرتجع"], ["hospital-store", "مخزن الحكمة"], ["items", "طباعة باركود"],
  ["items", "تعديل سعر"], ["hikma-claim", "مطالبة"], ["counts", "الجرد"], ["purchases", "شراء"], ["pos", "بيع"]];
const homeTasksHtml = () => {
  const tiles = HOME_TASKS.filter(([k]) => canScreen(k))
    .map(([k, label]) => `<a class="tile" href="#/${k}">${esc(label)}</a>`).join("");
  return tiles ? `<h2 class="mt">المهام</h2><div class="tiles" id="homeTasks">${tiles}</div>` : "";
};
const HELP = {
  "pack-review": ["راجع العبوات المنقولة اللي اسمها فيه عدد والبرنامج مسجلها علبة واحدة.", ["راجع العلبة نفسها، واكتب عدد الوحدات اللي بتتباع وسبب اختيارك."]],
  "customer-name-review": ["راجع أسماء نفس الحساب في إي ستوك وتاريخ البيع.", ["اختار الاسم اللي هيظهر في البرنامج واضغط اعتمد الاسم."]],
  home: ["الصفحة الرئيسية: ملخص اليوم وما يحتاج إلى انتباهك.", ["اضغط على أي تنبيه لفتح الشاشة الخاصة به.", "يسجّل الموظف حضوره وانصرافه من هنا."]],
  pos: ["امسح الباركود أو اكتب أول حروف الصنف، ثم اختر طريقة الدفع وأتمم البيع.", ["Enter يضيف علبة، وShift+Enter يضيف وحدة. F1 البحث، و↑ ↓ تختار صنف من الفاتورة: F2 رصيده في الفروع، F3 كارته، F6 كميته، Delete يشيله. F10 يروح للدفع والمرة التانية يحفظ (وF9 يحفظ على طول)، F4 الإيصال، F11 (أو F8) يفتح الدرج بسبب لمن له صلاحية الخزينة، F7 مرتجع واستبدال، Insert فاتورة جديدة، Ctrl+Tab الفاتورة اللي بعدها، Ctrl+Delete إلغاء الفاتورة.", "الدرج يُفتح تلقائيًا مع أي مبلغ نقدي حتى بدون إيصال (مع الطابعة المباشرة فقط). \"اطبع إيصال آخر فاتورة\" يعيد الطباعة بدون فتح الدرج.", "أسرع بيع: امسح الأصناف، ثم Enter على البحث الفاضي ينقلك لخانة «العميل دفع»، وEnter تاني يتمم البيع بالمبلغ بالضبط (أو اكتب المبلغ اللي دفعه الأول). المسح من أي خانة في الشاشة بيضيف الصنف ومبيكتبش في الخانة.", "البيع السريع صف واحد تحت الفاتورة: بيصغر بعد أول صنف، وزر «افتح ▾» يفتحه. وزر «⬆ فوق الفاتورة» ينقله فوقها على الجهاز ده.", "إذا كان الصنف ناقصًا اضغط \"↔ مثيل / بديل\".", "مسح الصنف نفسه مرة أخرى يزيد كميته في السطر نفسه.", "تحذيرات الأصناف يجب تأكيدها قبل البيع، ويُسجَّل التأكيد باسمك."]],
  sales: ["فواتير البيع: ابحث وصفِّ واطبع، واضغط على أي فاتورة لعرض أصنافها.", ["يمكن اختيار أكثر من نوع فاتورة معًا.", "الرقم القصير يُبحث به كرقم فاتورة، والأطول كرقم هاتف أيضًا.", "اختر فواتير بعلامة ✓ ثم \"🖨 المحدد\" لطباعتها وحدها.", "«إلغاء الفاتورة» يلغي البيعة كأنها ماحصلتش: الأصناف ترجع والنقدي يطلع من الخزينة. في نفس اليوم بس ولو مفيش مرتجع؛ بعد كده استخدم المرتجع."]],
  purchases: ["فواتير الشراء: ارفع ملف الفاتورة أو أدخلها يدويًا، وراجعها ثم اعتمدها.", ["لا يتغير المخزون إلا بعد الاعتماد.", "الخانات المنقطة تحتاج إلى مراجعة قبل الاعتماد."]],
  items: ["الأصناف: ابحث بالاسم العربي أو الإنجليزي أو الكود أو الباركود.", ["حدد أصنافًا بعلامة ✓ لنقلها إلى قسم أو وضع علامة عليها أو تثبيتها في البيع السريع.", "اضغط على الصنف لفتح بطاقته."]],
  "items/1": ["بطاقة الصنف: الرصيد والتشغيلات والأسعار والحركة والمثيل والبديل.", ["التسوية تحتاج إلى سبب، وتظهر في تقرير خسائر المخزون.", "المثيل يظهر عند كتابة المادة الفعالة والتركيز والشكل في تعديل الصنف."]],
  categories: ["الأقسام تنظّم الأصناف وتحدد ما لا يُقبل إرجاعه.", ["\"اقتراح\" يقترح قسمًا للأصناف التي بدون قسم، وأنت من يعتمد."]],
  groups: ["المجموعات العلاجية: أنت من يحدد ما هو بديل لما.", ["أضف مواد فعالة أو أصنافًا بعينها إلى المجموعة.", "البرنامج لا يخمّن أي بديل من تلقاء نفسه."]],
  shift: ["الشيفت والخزينة: افتح الشيفت برصيد البداية، وأغلقه بعدّ النقدية فئةً فئة.", ["لا يظهر المتوقع للموظف إلا بعد الإغلاق.", "أي فرق يحتاج إلى سبب مكتوب."]],
  suppliers: ["الموردون: الحسابات والدفعات وكشف الحساب.", ["اضغط على المورد لعرض كشف حسابه وتسجيل دفعة."]],
  shortages: ["النواقص: ما سُجّل ناقصًا، أو وصل إلى حد الطلب، أو نفد وكان يُباع.", ["تُزال العلامة تلقائيًا عند اعتماد فاتورة شراء الصنف."]],
  "shortage-book": ["كشكول النواقص: ما ينقص على الرف يكتبه الموظف أو يصوّره من حسابه، وكل رسالة باسم صاحبها ووقتها.", ["«حوّل إلى صنف في النواقص» يسجّل الصنف ناقصًا ويكتب نص الرسالة ملاحظةً عليه.", "الصور تُحفظ على جهاز الصيدلية، ولا تُرسل إلى أي مكان."]],
  transfers: ["مراجعة التحويلات: قارن كل تحويل برسائل البنك أو المحفظة.", ["حدد \"وصل المبلغ\" أو \"بها مشكلة\" من الفاتورة."]],
  audit: ["سجل العمليات: كل عملية باسم من قام بها ووقتها، ولا يمكن تعديله.", []],
  "supplier-returns": ["مرتجعات للموردين: تخرج الكمية من المخزون وتُخصم قيمتها من حساب المورد.", ["اطبع الإذن ليوقّعه مندوب المورد."]],
  customers: ["العملاء والآجل: الأرصدة والتحصيل والطلب الشهري والتعاقدات.", ["ربط العميل بتعاقد يطبّق الخصم تلقائيًا في شاشة البيع."]],
  expenses: ["المصروفات: سجّل المصروف واختر مصدره (الخزينة أو خارجها).", ["المصروفات المجدولة تذكّرك قبل موعدها."]],
  staff: ["الحضور والرواتب: الأيام والغياب والسلف والمكافآت.", []],
  attendance: ["حضوري: أيام حضورك وساعاتها.", []],
  feedback: ["الشكاوى والمقترحات: اكتب أي ملاحظة عن البرنامج.", []],
  reports: ["التقارير: المبيعات، وتحذيرات الأصناف، وخسائر المخزون، والصلاحية.", ["كل تقرير له زر Excel وزر طباعة."]],
  "owner-reports": ["تقارير المالك: الموظفون، والعملاء، والخزينة، والمرتجعات، والخصومات، والأسعار.", ["اختر التقرير من الأزرار ثم الفترة."]],
  profit: ["الربح: المبيعات ناقص التكلفة والمصروفات لفترة.", []],
  "hospital-store": ["رصيد مخزن مستشفى الحكمة لوحده، مش من رصيد الصيدلية ولا قيمتها. بيتباع بس على فاتورة «مخزن البيع: مخزن مستشفى الحكمة» لعميل فرع شبين أو ميت خلف.", ["الرصيد بيدخل من ملف hospital-stock.csv بتاع نقل إي ستوك (معاينة الأول)، أو يدوي لأصناف قليلة.", "المالك بيفتح الميزة ويقفلها من هنا."]],
  "hikma-claim": ["مطالبة مستشفى نور الحكمة لأي فترة، لكل فرع لوحده: مخزن الصيدلية (التكلفة + نص الربح) ومخزن المستشفى (نص الربح).", ["ملف «Excel للمستشفى» من غير تكلفة: ده اللي يتبعت.", "«Excel داخلي» فيه التكلفة والربح: للمالك والمحاسب بس."]],
  "dispensing-notes": ["ملاحظات الصرف: تذكير بيظهر للبائع مرة واحدة في الفاتورة لما يكون فيها صنف بالمادة الفعالة دي، ومبيوقفش البيع.", ["الخمس مواد من دليل قرار هيئة الدواء 375 لسنة 2026 شغالة من الأول.", "أي مادة تانية بتبدأ مقفولة «محتاج تأكيد» لحد ما تشغلها."]],
  "item-health": ["فحص بيانات الأصناف: الأخطاء في عدد الوحدات والأسعار والأسماء والصلاحية والرصيد، صنف صنف.", ["البرنامج مبيغيّرش أي شيء لوحده: «صحّح» بيفتح بطاقة الصنف.", "«صحّح العبوة» بيحوّل الرصيد معاه (نفس عدد العلب)."]],
  "distribution": ["جدول التوزيع: كل شكل دوائي في صف — الأصناف والوحدات في المخزون وقيمة المخزون ومبيعات ٩٠ يوم ونصيبها من المبيعات، وبدون بيع ٩٠ يوم وقيمته، وقرب الانتهاء، ونواقص ٩٠ يوم.", ["قراءة فقط: التقرير لا يغيّر أي بيانات.", "الأصناف اللي من غير شكل دوائي ليها صف لوحدها في الآخر.", "المنتهية صلاحيتها بتتعد لوحدها في عمود، مش مع قرب الانتهاء.", "التقرير كله يحتاج صلاحية التكلفة: الشاشة والملف بيترفضوا من غيرها."]],
  "day-review": ["مراجعة اليوم: كل حركة يوم في صفحة واحدة: الشراء ومرتجعه، والبيع ومرتجعه، والخصومات، والآجل، وكل طريقة دفع، والخزينة.", ["اختار التاريخ من فوق.", "المتوقع في الخزينة من الشيفتات اللي اتقفلت في اليوم ده."]],
  import: ["نقل البيانات من برنامج آخر: ارفع الملف، وراجع التقرير، ثم طبّق.", ["لا يُطبَّق شيء قبل موافقتك."]],
  "estock-move": ["جرّب نقل إي ستوك على نسخة من قاعدة البرنامج الجديدة وراجع تقرير المطابقة.", ["افتح الشاشة من الكمبيوتر اللي عليه إي ستوك. لو الجهاز فصل، ارجع للشاشة واضغط «كمّل التجربة»."]],
  recalls: ["تنبيهات السحب: الصق منشور هيئة الدواء وراجع التشغيلات المطابقة.", []],
  counts: ["الجرد: ابدأ جردًا شاملًا أو جزئيًا، وسجّل الكميات، ثم راجع الفروق واعتمد.", ["لكل عجز أو زيادة سبب."]],
  procurement: ["الطلبية: الأصناف المنتظمة اللي هتخلص، والكشكول وطلبات العملاء، مقسمة على الموردين بأعلى خصم حقيقي.", ["اختار المدة: أسبوع (الافتراضي) أو أسبوعين أو شهر؛ الأعمدة التلاتة ظاهرة جنب بعض.", "التنبيهات (غالي، ثلاجة، خصم أقل، مطابقة مش مؤكدة) محتاجة موافقتك قبل الطلب.", "بعد ما تبعت الطلبية بنفسك اضغط «اتبعتت: تابعها»، وبعدين علّم كل صنف: وصل، وصل جزء، أو مش موجود عنده.", "لا يطلب البرنامج ولا يبعت شيئًا من تلقاء نفسه."]],
  deadstock: ["الرواكد: من تقارير البرنامج القديم.", []],
  system: ["البرنامج: التحديث، والنسخ الاحتياطي، وشكل الإيصال، وأجهزة البطاقات.", []],
  registers: ["هذا الجهاز: اعرف الخزينة اللي المتصفح مربوط بيها.", ["المالك أو المدير يقدر يربط خزينة ويضبط طابعاتها من هنا."]],
  users: ["المستخدمون: الأدوار والصلاحيات وحدود الخصم.", []],
  notifications: ["الإشعارات: كل ما حدث ويحتاج إلى علمك.", []],
  me: ["المظهر واللغة ورقمي السري: إعدادات خاصة بك وحدك.", []],
  "setup-printers": ["أول تشغيل: اختار طابعة الإيصال وطابعة الملصقات واطبع تجربة قبل نقل البيانات.", ["لو الصفحة في ويندوز فيها ملصقين فوق بعض اختار 2.", "تقدر تغيّر الطابعات بعدين من «البرنامج والنسخ الاحتياطي»."]],
  customize: ["تخصيص الواجهة لهذه الصيدلية: الشريط العلوي، وأزرار الصفحة الرئيسية، والاختصارات.", ["التغيير يظهر لكل المستخدمين.", "الأعمدة تُضبط من زر \"⚙ الأعمدة\" فوق الجدول."]],
  // update 1 (owner 21/11): every screen explains itself; the screens below had no text
  "purchases/1": ["فاتورة شراء: اختار المورد واكتب رقم فاتورته وتاريخها، ضيف الأصناف، وبعدين اعتمدها.", ["المخزون وحساب المورد بيتغيروا بعد الاعتماد بس.", "المسلسل اللي جنب العنوان رقم الفاتورة في البرنامج، وتاريخ الإدخال بيتسجل لوحده."]],
  money: ["الخزينة الرئيسية والحسابات: رصيد الخزينة الرئيسية وكل محفظة وحساب بنك، وحركتها.", ["اضغط على الحساب علشان تشوف كشفه.", "التحويل بين الحسابات بيتسجل باسمك."]],
  "money/1": ["كشف حساب الخزينة الرئيسية أو المحفظة: كل حركة دخلت أو خرجت بوقتها وسببها.", ["اختار الفترة من فوق، وتقدر تطبع أو تطلّع Excel."]],
  reconcile: ["مطابقة الأرصدة: قارن الرصيد اللي في البرنامج باللي في إيدك فعلًا.", ["أي فرق لازم يتكتب سببه، وبيتسجل باسمك."]],
  exchange: ["مرتجع واستبدال: هات الفاتورة برقمها أو بالصنف أو بالعميل، وحدد اللي راجع واللي هياخده بداله.", ["البرنامج بيحسب الفرق: يا ترجّع فلوس يا تحصّل.", "F7 من شاشة البيع بيفتح الشاشة دي."]],
  "opening-fix": ["تصحيح الأرصدة بعد النقل: لو رصيد مورد أو عميل جه من إي ستوك غلط، صححه هنا.", ["لازم تكتب السبب، والتصحيح بيتسجل تسوية افتتاحية باسمك."]],
  estock: ["تاريخ إي ستوك: الفواتير القديمة اللي اتنقلت من إي ستوك، للاطلاع بس.", ["دوّر برقم الفاتورة أو بالتاريخ."]],
  "estock-statement": ["كشف حساب قديم من إي ستوك للعميل أو المورد، للاطلاع بس.", []],
  "estock-item": ["حركة الصنف القديمة في إي ستوك، للاطلاع بس.", []],
  "stock-check": ["مطابقة المخزون: البرنامج بيقارن أرصدة الأصناف بدفتر الحركات.", ["أي اختلاف بيظهر هنا، ومفيش شيء بيتصلح لوحده."]],
};
const helpKey = () => { const p = (location.hash || "#/home").slice(2).split(/[/?]/); const k = p[1] && HELP[`${p[0]}/1`] && p[1] !== "new" ? `${p[0]}/1` : p[0]; return HELP[k] ? k : null; };
function addHelpLine() {
  if (!ME || PREFS.help === "off" || $("#app .helpline")) return;
  const k = helpKey(), h1 = $("#app h1");
  if (!k || !h1) return;
  h1.insertAdjacentHTML("afterend", `<p class="helpline noprint">ℹ <span>${esc(HELP[k][0])}</span> <button type="button" class="link" data-help>المزيد ؟</button></p>`);
  $("#app [data-help]").addEventListener("click", showHelp);
}
new MutationObserver(addHelpLine).observe(app, { childList: true });
function showHelp() {
  if (!ME) return;
  const k = helpKey(), [line, tips] = HELP[k] || ["", []];
  let dlg = $("#helpDlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "helpDlg"; document.body.append(dlg); }
  const sc = Object.entries(ME.ui?.shortcuts || {}).filter(([, s]) => canScreen(s));
  dlg.innerHTML = `<form method="dialog" class="helpdlg"><h2>مساعدة: ${esc((SCREENS[(k || "").split("/")[0]] || [k ? "" : "هذه الشاشة"])[0] || "هذه الشاشة")}</h2>
    ${line ? `<p>${esc(line)}</p>` : ""}${tips.length ? `<ul>${tips.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
    <h3>الاختصارات</h3><ul class="plain">${sc.map(([n, s]) => `<li><kbd>Alt+${n}</kbd> ${esc(SCREENS[s][0])}</li>`).join("")}<li><kbd>Alt+0</kbd> هذه المساعدة</li></ul>
    <label class="chk mt"><input type="checkbox" id="helpLineTgl" ${PREFS.help === "off" ? "" : "checked"}> إظهار سطر المساعدة أعلى كل شاشة</label>
    <div class="row mt"><button type="button" class="btn secondary" data-tour-dlg="main">جولة في القوائم</button>${tourScreen() ? `<button type="button" class="btn secondary" data-tour-dlg="${tourScreen()}">اشرح الشاشة دي</button>` : ""}
      ${ME.permissions.includes("settings.manage") ? `<a class="btn secondary" href="#/customize">تخصيص الواجهة</a>` : ""}<button class="btn">إغلاق</button></div></form>`;
  dlg.querySelectorAll("[data-tour-dlg]").forEach((b) => b.addEventListener("click", () => { dlg.close(); tourStart(b.dataset.tourDlg); }));
  dlg.querySelector("#helpLineTgl").addEventListener("change", async (e) => {
    try { await savePrefs({ help: e.target.checked ? "on" : "off" }); $("#app .helpline")?.remove(); addHelpLine(); } catch (er) { toast(er.message, true); }
  });
  dlg.querySelector("a")?.addEventListener("click", () => dlg.close());
  dlg.showModal();
}
$("#helpBtn")?.addEventListener("click", showHelp);
document.addEventListener("keydown", (e) => {
  if (!ME || !e.altKey || e.ctrlKey || e.metaKey || !/^Digit\d$/.test(e.code) || $("dialog[open]")) return;
  const n = e.code.slice(5);
  if (n === "0") { e.preventDefault(); showHelp(); return; }
  const s = ME.ui?.shortcuts?.[n];
  if (s && canScreen(s)) { e.preventDefault(); location.hash = `#/${s}`; }
});
// ------------------------------------------------------------------ F36 guided tour (#247) — BEGIN
// First sign-in of every user (after first-run setup too): a bubble with an arrow walks through the top bar,
// then each main screen explains itself the first time it opens. «اشرح الشاشة دي» replays a screen.
// Never blocks a sale: no backdrop, the ring ignores the mouse, and on the sale screen the focus stays in the
// search box (a scan still lands there). Esc closes. "Seen" is kept per pharmacy + user in this browser
// (the server's per-user prefs accept only known keys, and a migration is not worth it for this).
// A step is [selectors, title, text, permission?]; "a|b" means: a if it is on screen, else b.
const TOUR_MORE = "#navMore > summary";
const TOUR = {
  main: [
    [".brand", "الصفحة الرئيسية", "من هنا ترجع للصفحة الرئيسية: ملخص اليوم والتنبيهات اللي محتاجة تتشاف."],
    ["a[data-nav=pos]|" + TOUR_MORE, "شاشة البيع", "هنا بتبيع للعميل: تمسح الباركود أو تكتب اسم الصنف، تختار طريقة الدفع وتقفل الفاتورة.", "sales.create"],
    ["a[data-nav=sales]|" + TOUR_MORE, "فواتير البيع", "كل الفواتير اللي اتباعت: تدور على فاتورة، تطبعها تاني، أو تعمل منها مرتجع.", "sales.read"],
    ["a[data-nav=purchases]|" + TOUR_MORE, "الشراء", "لما بضاعة توصل من المورد: ترفع فاتورته أو تدخلها بإيدك، تراجعها وتعتمدها. المخزون يزيد بعد الاعتماد بس.", "purchases.read"],
    ["a[data-nav=items]|" + TOUR_MORE, "الأصناف", "كل الأصناف: تدور على صنف، تشوف رصيده وصلاحيته، وتعدّل سعره.", "items.read"],
    ["a[data-nav=counts]|" + TOUR_MORE, "الجرد", "لما تعد البضاعة اللي على الرف وتقارنها برصيد البرنامج.", "inventory.count"],
    ["a[data-nav=shift]|" + TOUR_MORE, "الشيفت والخزينة", "أول اليوم تفتح الشيفت بالفلوس اللي في الخزينة، وآخره تقفلها وتعد الفلوس فئة فئة.", "sales.create"],
    ["a[data-nav=reports]|" + TOUR_MORE, "التقارير", "مبيعات اليوم والشهر، والصلاحية، والخسائر. كل تقرير له زر Excel وزر طباعة."],
    ["a[data-nav=system]|" + TOUR_MORE, "البرنامج والنسخ الاحتياطي", "النسخة الاحتياطية بتحفظ بياناتك لو الجهاز باظ، ومن هنا كمان زر تحديث البرنامج.", "settings.manage"],
    [TOUR_MORE, "المزيد", "باقي الشاشات هنا: العملاء والآجل، والمصروفات، والموردين، والطلبية، وغيرهم."],
    ["#helpBtn", "المساعدة", "لو تهت في أي شاشة اضغط هنا (أو Alt+0) تلاقي شرحها واختصاراتها، وتقدر تعيد الجولة دي."],
    ["#fbBtn", "ملاحظة", "لقيت مشكلة أو عندك اقتراح للبرنامج؟ اكتبه من هنا."],
    ["#logout", "خروج", "لما تسيب الجهاز اعمل خروج، عشان محدش يشتغل باسمك."],
  ],
  pos: [
    ["#posQ", "البحث", "امسح الباركود هنا، أو اكتب أول حروف الصنف بالعربي أو الإنجليزي. Enter يضيف علبة، وEnter على البحث الفاضي ينقلك للدفع."],
    ["#posRes [data-add]|#posQ", "علبة ولا شريط؟", "تحت البحث بيظهر زر «علبة» وزر الوحدة (شريط أو قرص). Shift+Enter يضيف وحدة بدل العلبة."],
    ["#posCart", "الفاتورة", "الأصناف اللي اتضافت. + و − يغيّروا الكمية، و✕ يشيل الصنف."],
    ["#posSide .paym|#posSide", "طريقة الدفع", "اختار نقدي أو بطاقة أو تحويل أو آجل (الآجل محتاج عميل). لو العميل دفع بطريقتين اضغط «تقسيم الدفع»."],
    ["#posSide .rcpt", "الإيصال", "علّم هنا لو العميل عايز إيصال مطبوع. F4 بيعمل نفس الشيء."],
    ["#posDone", "إتمام البيع", "لما تخلص اضغط هنا أو Enter في خانة «العميل دفع» أو F10 (أول مرة يروح للدفع، والتانية يحفظ) أو F9: الفاتورة تتسجل والمخزون يتخصم."],
    ["#posKick", "فتح الدرج (F8)", "محتاج تفتح الدرج من غير بيع (فكة مثلًا)؟ اضغط F8 واختار السبب، وده بيتسجل باسمك.", "cash.manage"],
    ["#tabNew", "فاتورة جديدة", "عميل تاني جه وانت لسه ماخلصتش؟ افتح فاتورة جديدة (F2)، والأولى تفضل محفوظة."],
  ],
  purchases: [
    ["#upForm", "قراءة فاتورة المورد", "ارفع ملف الفاتورة (Excel أو PDF أو صورة) والبرنامج يقراها، وانت تراجعها قبل الاعتماد."],
    ["#manForm", "فاتورة بإيدك", "مفيش ملف؟ اختار المورد واكتب رقم فاتورة المورد، وابدأ تدخل الأصناف بإيدك."],
    ["#puRep", "الفواتير", "كل فواتير الشراء. المسودة لسه ماغيّرتش المخزون؛ المعتمدة بس هي اللي زوّدته."],
  ],
  purchase: [
    [".spIn[data-for=supplier_id]", "المورد", "اختار المورد اللي جت منه الفاتورة."],
    ["[data-h=invoice_no]", "رقم فاتورة المورد", "الرقم المطبوع على فاتورة المورد. المسلسل اللي جنب العنوان رقم الفاتورة في البرنامج."],
    ["#addLine", "الأصناف", "ضيف كل صنف بكميته وسعره وتاريخ الصلاحية، والبونص لو فيه."],
    ["#approve", "الاعتماد", "بعد المراجعة اعتمد الفاتورة: ساعتها بس المخزون يزيد وحساب المورد يتسجل."],
  ],
  items: [
    ["#q", "البحث", "دوّر بالاسم العربي أو الإنجليزي أو الكود أو الباركود."],
    ["a[href='#/items/new']", "صنف جديد", "لو صنف مش موجود، ضيفه من هنا بسعره وعدد الوحدات في العلبة.", "items.write"],
    ["#app table|#itemsHint", "بطاقة الصنف", "اضغط على أي صنف تفتح بطاقته: الرصيد والتشغيلات والسعر والحركة."],
  ],
  shift: [
    ["#shOpen", "فتح الشيفت", "اكتب الفلوس اللي في الخزينة دلوقتي وافتح الشيفت. من غيره البيع النقدي واقف."],
    ["#shPay", "مصروف من الخزينة", "لو طلّعت فلوس من الخزينة لمصروف، سجّلها هنا بالسبب عشان الحساب يطابق."],
    ["#shClose", "قفل الشيفت", "آخر الشيفت عد الفلوس فئة فئة واكتب العدد. أي فرق محتاج سبب مكتوب."],
    ["#shHist", "آخر الشيفتات", "الشيفتات اللي فاتت: المتوقع والمعدود والفرق، وتقرير كل شيفت."],
  ],
  reports: [
    ["#rRange", "الفترة", "اختار النهارده أو الأسبوع أو الشهر، أو حدد من تاريخ لتاريخ."],
    ["#rSales", "المبيعات", "إجمالي المبيعات والمرتجع والخصومات، يوم بيوم وحسب الموظف."],
    ["#app [data-xl]", "Excel والطباعة", "كل تقرير ليه زر يطلّعه ملف Excel وزر يطبعه أو يحفظه PDF."],
    ["#app a[href='#/owner-reports']", "تقارير المالك", "تقارير أعمق: الموظفين، والعملاء، والخزينة، والمرتجعات، والأسعار.", "sales.totals"],
  ],
  system: [
    ["#bkBox", "النسخة الاحتياطية", "البرنامج بيعمل نسخة لوحده. تقدر تعمل نسخة دلوقتي، وخلّي نسخة على فلاشة برّه الجهاز."],
    ["#rcBox", "شكل الإيصال", "اسم الصيدلية وهاتفها على الإيصال، ومقاس الورق، والملصقات."],
    ["#chBox", "البطاقات والتحويل", "أجهزة الفيزا والمحافظ اللي بتستلم عليها، عشان تظهر في شاشة البيع."],
    ["#sysBox", "تحديث البرنامج", "زر التحديث بياخد نسخة احتياطية الأول، وبعدين يحدّث من غير ما يلمس بياناتك."],
  ],
};
const TOUR_ANCHOR = { pos: "#app p.keys" };              // screens without a heading: where the replay button goes
const tourScreen = () => {
  const h = location.hash || "#/home";
  if (/^#\/purchases\/[\w-]+$/.test(h)) return "purchase";                // one purchase invoice (update 1)
  const m = h.match(/^#\/([\w-]+)$/); return m && TOUR[m[1]] && m[1] !== "main" ? m[1] : null;
};
const TOUR_MEM = {};                                      // when the browser storage is blocked: seen for this tab only
const tourStoreKey = () => `tour:${ME?.organization?.id || ""}:${ME?.user?.id || ""}`;
function tourSeen() {
  let s = TOUR_MEM[tourStoreKey()] || {};
  try { s = { ...JSON.parse(localStorage.getItem(tourStoreKey()) || "{}"), ...s }; } catch { /* storage blocked */ }
  return s;
}
function tourMark(part) {
  const s = { ...tourSeen(), [part]: 1 };
  TOUR_MEM[tourStoreKey()] = s;
  try { localStorage.setItem(tourStoreKey(), JSON.stringify(s)); } catch { /* storage blocked: kept for this tab */ }
}
const tourVisible = (el) => !!el && el.getClientRects().length > 0 && !el.closest("[hidden]");
function tourTarget(step) {
  for (const sel of step[0].split("|")) { const el = [...document.querySelectorAll(sel)].find(tourVisible); if (el) return el; }
  return null;
}
const tourAllowed = (step) => !step[3] || !!ME?.permissions?.includes(step[3]);
let TOUR_RUN = null;   // { part, steps, i, then }
function tourStart(part, then = null) {
  tourClose(false);
  const steps = (TOUR[part] || []).filter(tourAllowed);
  if (!ME || !steps.some((s) => tourTarget(s))) return false;
  TOUR_RUN = { part, steps, i: -1, then };
  tourGo(1);
  return true;
}
function tourGo(d) {
  const r = TOUR_RUN;
  if (!r) return;
  let i = r.i + d;
  while (i >= 0 && i < r.steps.length && !tourTarget(r.steps[i])) i += d;   // a control not on screen: skip it
  if (i >= r.steps.length) { const then = r.then; tourClose(true); if (then) tourStart(then); return; }
  if (i < 0) return;
  r.i = i;
  tourDraw();
}
function tourClose(markSeen = true) {
  const r = TOUR_RUN;
  TOUR_RUN = null;
  $("#tourBub")?.remove(); $("#tourRing")?.remove();
  if (r && markSeen) tourMark(r.part);
}
function tourSkip() {            // «تخطّي»: no more automatic parts for this person; the buttons still replay them
  if (!TOUR_RUN) return;
  tourClose(true); tourMark("all");
  toast("تقدر تشوف الشرح تاني من زر «اشرح الشاشة دي» أو من «؟»");
}
function tourDraw() {
  const r = TOUR_RUN, step = r.steps[r.i], el = tourTarget(step);
  if (!el) { tourGo(1); return; }
  let bub = $("#tourBub"), ring = $("#tourRing");
  if (!bub) {
    ring = document.createElement("div"); ring.id = "tourRing"; ring.className = "tour-ring noprint";
    bub = document.createElement("div"); bub.id = "tourBub"; bub.className = "tour-bub noprint";
    bub.setAttribute("role", "dialog"); bub.setAttribute("aria-modal", "false"); bub.setAttribute("aria-labelledby", "tourT");
    // QA-29: pressing a tour button never takes the focus from the box being typed in, on any screen
    bub.addEventListener("mousedown", (e) => { if (e.target.closest("button")) e.preventDefault(); });
    bub.addEventListener("click", (e) => {
      const b = e.target.closest("[data-tour-go]");
      if (!b) return;
      if (b.dataset.tourGo === "skip") tourSkip(); else if (b.dataset.tourGo === "close") tourClose(true); else tourGo(+b.dataset.tourGo);
    });
    document.body.append(ring, bub);
  }
  const n = r.steps.filter((s) => tourTarget(s)).length, at = r.steps.slice(0, r.i + 1).filter((s) => tourTarget(s)).length;
  const last = !r.steps.slice(r.i + 1).some((s) => tourTarget(s));
  const more = el.matches(TOUR_MORE) && step[0] !== TOUR_MORE ? "موجودة تحت «المزيد». " : "";
  bub.innerHTML = `<span class="tour-arrow" aria-hidden="true"></span>
    <button type="button" class="link tour-x" data-tour-go="close" title="اقفل الشرح (Esc)" aria-label="اقفل الشرح">✕</button>
    <p class="tour-n muted small">${at} من ${n}</p><h3 id="tourT">${esc(step[1])}</h3><p>${esc(more + step[2])}</p>
    <div class="row tour-btns"><button type="button" class="btn small" data-tour-go="1">${last ? (r.then ? "التالي" : "تمام، فهمت") : "التالي"}</button>
      <button type="button" class="btn small secondary" data-tour-go="-1" ${at > 1 ? "" : "disabled"}>السابق</button>
      <button type="button" class="link" data-tour-go="skip">تخطّي</button></div>`;
  el.scrollIntoView({ block: "nearest", inline: "nearest" });
  tourPlace();
  // QA-29: the tour never takes the focus (it opened while a person typed and Enter pressed «التالي»);
  // the mouse or Esc closes it, and «اشرح الشاشة دي» replays it
}
function tourPlace() {
  const r = TOUR_RUN, bub = $("#tourBub"), ring = $("#tourRing");
  if (!r || !bub) return;
  const el = tourTarget(r.steps[r.i]);
  if (!el) { tourGo(1); return; }
  const t = el.getBoundingClientRect(), W = innerWidth, gap = 12;
  const bar = POS_COMPACT.matches ? $(".pos-bar") : null;
  const H = bar ? bar.getBoundingClientRect().top : innerHeight;
  Object.assign(ring.style, { top: `${t.top - 4}px`, left: `${t.left - 4}px`, width: `${t.width + 8}px`, height: `${t.height + 8}px` });
  const bw = bub.offsetWidth, bh = bub.offsetHeight;
  let left = Math.min(Math.max(8, t.left + t.width / 2 - bw / 2), Math.max(8, W - bw - 8));
  // QA-29: never over the box being typed in or a search box (the sale search, the invoice item search)
  const keep = [document.activeElement, ...document.querySelectorAll("#posQ, #qaQ, #q")]
    .filter((x) => x && x !== document.body && x.matches?.("input, select, textarea") && tourVisible(x)).map((x) => x.getBoundingClientRect());
  // and never over the screen's own Excel / export buttons (owner: a first click on Export landed on the tour): the
  // places are tried in order and the one covering the fewest of them wins, the anchored one first when they tie
  const ctl = [...document.querySelectorAll("#app button, #app a[href], #app [data-xl]")]
    .filter((x) => x !== el && !el.contains(x) && !x.contains(el) && tourVisible(x)
      && (x.hasAttribute("data-xl") || /Excel|تصدير|استخراج|تنزيل/i.test(x.textContent || "")))
    .map((x) => x.getBoundingClientRect()).filter((k) => k.width > 0 && k.height > 0 && k.bottom > 0 && k.top < H && k.right > 0 && k.left < W);
  const hits = (tp, lf, list) => list.filter((k) => !(lf + bw <= k.left || k.right <= lf || tp + bh <= k.top || k.bottom <= tp)).length;
  // the counter's own controls are never covered either: «إتمام البيع» and the payment bar (owner, night 06/12: a
  // press on the button landed on the tour and the sale did not finish)
  const counter = [...document.querySelectorAll("#posDone, .pos-bar, #posConfirm, #posCart")]
    .filter(tourVisible).map((x) => x.getBoundingClientRect()).filter((k) => k.width > 0 && k.height > 0);
  // the top bar's own controls are never under the tour's buttons (owner, 07/12: on a wrapped top bar the tour's ✕
  // sat on «خروج» and a press meant to sign out closed the tour instead — the logout test timed out on the tour):
  // the nav, the search box, «؟», «ملاحظة», the account link and «خروج». What takes a press is a button of the
  // bubble (its body is pointer-events: none), so only the buttons are kept off the bar — the anchored place stays.
  // a link inside the closed «المزيد» menu is in the markup but not on the screen: it is not a control the person
  // can press, and its box must not push the bubble around (it moved 6 of 13 steps on 1366/1280 before this)
  const topctl = [...document.querySelectorAll("#topbar a, #topbar button, #topbar summary, #topbar input")]
    .filter((x) => !el.contains(x) && !x.contains(el) && tourVisible(x)
      && (!x.checkVisibility || x.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })))
    .map((x) => x.getBoundingClientRect()).filter((k) => k.width > 0 && k.height > 0);
  const bb = bub.getBoundingClientRect();
  const btns = [...bub.querySelectorAll("button")].map((x) => x.getBoundingClientRect());
  // a control is in the way when the bubble's button box overlaps it at all: a press anywhere on the control can
  // land on the bubble's ✕ (on 1080x720 the ✕ sat inside «حسابي» while the middle of «حسابي» was clear of it, so
  // measuring the middle said "free" and the press was still refused) — so compare the boxes
  const hitsBtn = (tp, lf, list) => list.some((c) => btns.some((k) =>
    k.left - bb.left + lf < c.right && c.left < k.right - bb.left + lf
    && k.top - bb.top + tp < c.bottom && c.top < k.bottom - bb.top + tp));
  const free = (tp, lf) => hits(tp, lf, keep) === 0 && hits(tp, lf, counter) === 0 && !hitsBtn(tp, lf, topctl);
  const tries = [];
  if (t.bottom + gap + bh <= H - 8) tries.push([t.bottom + gap, "up"]);                    // under the control, arrow up
  if (t.top - gap - bh >= 8) tries.push([t.top - gap - bh, "down"]);                        // over it, arrow down
  // a wrapped top bar (two rows: the bar's controls are beside and under each other): the bubble goes under the
  // whole bar with its arrow up, before it gives up its own control. On the small windows that means the bubble
  // drops below the bar on the early steps too, which is the price of never sitting on a control a person presses
  const head = $("#topbar");                                                                // a wrapped top bar: under the whole bar, arrow up
  const hb = head && tourVisible(head) ? head.getBoundingClientRect().bottom + gap : null;
  if (hb && hb + bh <= H - 8) tries.push([hb, "up"]);
  tries.push([Math.max(8, H - bh - 8), "none"], [8, "none"]);                                // bottom, then top of the window
  const other = left < W / 2 ? Math.max(8, W - bw - 8) : 8;
  const places = [...tries.map(([tp, sd]) => [tp, left, sd]), ...tries.map(([tp]) => [tp, other, "none"])];
  const mid = Math.max(8, Math.round((H - bh) / 2));                                        // and the middle of the window, either side
  places.push([mid, left, "none"], [mid, other, "none"]);
  const ok = places.filter(([tp, lf]) => free(tp, lf));
  // nowhere free (a narrow screen full of controls): the place covering the fewest bar and typing controls wins,
  // never the anchored one by default, so the bubble does not sit on the top bar when it has a choice
  let [top, lf, side] = ok.map((pl) => [hits(pl[0], pl[1], ctl), pl]).sort((x, y) => x[0] - y[0])[0]?.[1]
    || places.map((pl) => [(hitsBtn(pl[0], pl[1], topctl) ? 3 : 0) + hits(pl[0], pl[1], keep) + hits(pl[0], pl[1], counter), pl])
      .sort((x, y) => x[0] - y[0])[0][1];
  left = lf;
  Object.assign(bub.style, { top: `${top}px`, left: `${left}px` });
  bub.dataset.side = side;
  bub.style.setProperty("--ax", `${Math.min(Math.max(16, t.left + t.width / 2 - left), bw - 16)}px`);
}
addEventListener("resize", () => tourPlace());
addEventListener("scroll", () => tourPlace(), true);
addEventListener("hashchange", () => tourClose(false));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && TOUR_RUN && !$("dialog[open]")) { e.preventDefault(); tourClose(true); }
}, true);
// after a screen opens: the top-bar part on a person's first sign-in, then each screen's part once
function tourAuto() {
  if (!ME || TOUR_RUN || $("dialog[open]")) return;
  const seen = tourSeen(), k = tourScreen();
  if (seen.all) return;
  const pending = k && !seen[k] && !(k === "pos" && SALE?.lines?.length) ? k : null;   // never over a sale in progress
  if (!seen.main) tourStart("main", pending);
  else if (pending) tourStart(pending);
}
function addTourBtn() {
  // update 1 (owner 21/11): «اشرح الشاشة دي» on every screen: its guided tour where there is one, else its help
  const k = tourScreen() || helpKey();
  if (!ME || !k || $("#app [data-tour-replay]")) return;
  const at = $(TOUR_ANCHOR[k] || "#app h1") || $("#app h2");
  const html = `<button type="button" class="btn small secondary tourbtn noprint" data-tour-replay="${k}">❓ اشرح الشاشة دي</button>`;
  if (!at) app.insertAdjacentHTML("afterbegin", html);
  else if (TOUR_ANCHOR[k]) at.insertAdjacentHTML("beforeend", " " + html); else at.insertAdjacentHTML("afterend", html);
  const btn = $("#app [data-tour-replay]");
  // sale screen: the button never keeps the focus, so the next scan (and its Enter) lands in the search box
  btn.addEventListener("mousedown", (e) => { if (k === "pos") e.preventDefault(); });
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!(TOUR[k] && tourStart(k))) showHelp();
    if (k === "pos") $("#posQ")?.focus();
  });
}
new MutationObserver(addTourBtn).observe(app, { childList: true });
// ------------------------------------------------------------------ F36 guided tour — END
// top bar: the pharmacy's chosen screens first, in its order; the rest stay under "المزيد"
let NAV_ORDER = null;
// Owner 07/12 (ease report, item 19-2): the Hikma claim is asked for every month, so it gets its own entry in
// «المزيد» at the first level instead of being reachable only from «التقارير». The bar's own links are markup; this is
// where the program decides what sits in the bar and what stays under «المزيد», so the entry is added here — once,
// and only for a person who may open the claim.
// Codex P2 on #694: the entry is looked up in the whole bar, not in «المزيد» alone. Once the person moves it to the
// bar, the menu no longer holds it, and a menu-only lookup made a second one on every navigation — two links, the same
// id twice, and one more each time. And the claim's own screen requires costs.read AND sales.totals
// (app/reports/hikma_claim.py), so the entry is shown on both, like the link on the «التقارير» page.
const NAV_MORE_EXTRA = [["hikma-claim", "مطالبة الحكمة", ["costs.read", "sales.totals"]]];
function applyNav() {
  const nav = $("#topbar nav"), more = $("#navMore"), menu = $("#navMore .menu");
  if (!nav || !more) return;
  for (const [k, label, perms] of NAV_MORE_EXTRA) {
    let a = nav.querySelector(`a[data-nav="${k}"]`);          // the bar as a whole: it may already sit in the bar
    if (!a) {
      a = document.createElement("a");
      a.href = `#/${k}`; a.dataset.nav = k; a.id = `nav${k}`; a.textContent = label;
      menu.append(a);
    }
    a.hidden = !perms.every((p) => ME.permissions.includes(p));
  }
  const all = [...nav.querySelectorAll("a[data-nav]")];
  NAV_ORDER ||= all.map((a) => a.dataset.nav);
  const byKey = Object.fromEntries(all.map((a) => [a.dataset.nav, a]));
  const main = (ME.ui?.nav_main || []).filter((k) => byKey[k]);
  for (const k of main) nav.insertBefore(byKey[k], more);
  for (const k of NAV_ORDER) if (!main.includes(k) && byKey[k]) menu.append(byKey[k]);
}

// «شريط الأزرار»: the bar sits at the top, under the screen, or on one of its sides (owner 10/12). The three new
// places take the bar out of the page's flow, so the page is handed back exactly the room the bar takes: read from
// the bar itself here (--topbar-size) and never typed into the CSS, because a wrapped bar on a narrow window is
// taller than the same bar on 1366. Re-read whenever the bar changes size, and reset on sign-out.
const TOPBAR_POSITIONS = ["top", "bottom", "right", "left"];
function applyTopbar() {
  const pos = ME && TOPBAR_POSITIONS.includes(ME.ui?.topbar) ? ME.ui.topbar : "top";
  document.body.dataset.topbar = pos;
  const bar = $("#topbar");
  const measure = () => {
    // the room the bar takes on the screen's own edges: its height standing on the bottom, its width standing on a
    // side. The CSS never types either number.
    const size = !bar || bar.hidden ? 0 : pos === "bottom" ? bar.offsetHeight : pos === "right" || pos === "left" ? bar.offsetWidth : 0;
    document.body.style.setProperty("--topbar-size", `${size}px`);
  };
  measure();
  requestAnimationFrame(measure);       // the new place has its real height only after the first layout
  if (!applyTopbar.ro && window.ResizeObserver && bar) {
    applyTopbar.ro = new ResizeObserver(measure);
    applyTopbar.ro.observe(bar);
  }
}
// Signing out leaves the login box on screen with no bar at all, so the place and the room it took go with it:
// otherwise the login box kept a 220px gap on the side of the screen for a bar that was not there (P2-2).
function resetTopbar() {
  delete document.body.dataset.topbar;
  document.body.style.removeProperty("--topbar-size");
}
// ------------------------------------------------------------------ h6 unified search (top bar) — START
// Screens are matched here from the screens this person may open (and not hidden in the menu); items, customers,
// suppliers, invoices by number and returns to suppliers come from /api/search in one request, each group only
// when the server lets him see it. Debounced; the newest answer wins. ↑ ↓ move, Enter opens the chosen result,
// Esc closes.
const GS_GROUPS = [["screens", "شاشات"], ["items", "أصناف"], ["customers", "عملاء"], ["suppliers", "موردين"],
  ["sales", "فواتير بيع"], ["purchases", "فواتير شراء"], ["supplier_returns", "مرتجعات للموردين"]];
const GS = { seq: 0, timer: 0, data: {}, at: 0, uid: null };
const gsNorm = (v) => String(v ?? "").toLowerCase().replace(/[ً-ْـ]/g, "")
  .replace(/[أإآٱ]/g, "\u0627").replace(/ى/g, "\u064A").replace(/ة/g, "\u0647").replace(/\s+/g, " ").trim();
function gsScreens(q) {
  const n = gsNorm(q);
  if (!n || !ME) return [];
  return Object.keys(SCREENS)
    .filter((k) => canScreen(k) && !document.querySelector(`#topbar a[data-nav="${k}"][hidden]`))
    .filter((k) => { const ar = SCREENS[k][0], en = I18N.on ? I18N.map?.get(ar) : "";
      return gsNorm(ar).includes(n) || (!!en && en.toLowerCase().includes(n)); })
    .slice(0, 6).map((k) => ({ href: `#/${k}`, label: SCREENS[k][0] }));
}
function gsRows(g, rows) {
  const st = (x) => (x === "voided" || x === "cancelled" ? "ملغاة" : x === "draft" ? "مسودة" : "");
  return (rows || []).map((r) => ({
    items: () => ({ href: `#/items/${r.id}`, label: r.name, sub: r.sub }),
    customers: () => ({ href: `#/customers/${r.id}`, label: r.name, sub: r.phone }),
    suppliers: () => ({ href: `#/suppliers/${r.id}`, label: r.name, sub: r.phone }),
    sales: () => ({ href: `#/sales/${r.id}`, label: `فاتورة ${r.sale_no}`, sub: [r.customer, money(r.total), st(r.status)].filter(Boolean).join(" · ") }),
    purchases: () => ({ href: `#/purchases/${r.id}`, label: `فاتورة ${r.invoice_no || r.serial_no || ""}`,
      sub: [r.supplier_name, r.invoice_date, st(r.status)].filter(Boolean).join(" · ") }),
    supplier_returns: () => ({ href: `#/supplier-returns/${r.id}`, label: `مرتجع ${r.return_no}`,
      sub: [r.supplier, dayOf(r.created_at), r.item, r.lines ? `${r.lines} صنف` : ""].filter(Boolean).join(" · ") }),
  })[g]?.()).filter(Boolean);
}
function gsDraw(q, loading) {
  const box = $("#gsBox");
  if (!box) return;
  if (GS.uid !== (ME?.user?.id ?? null)) { gsReset(); return; }   // results belong to whoever was signed in (Codex P1)
  if (!q.trim()) { gsClose(); return; }
  const groups = GS_GROUPS.map(([g, title]) => [g, title, g === "screens" ? gsScreens(q) : gsRows(g, GS.data[g])])
    .filter(([, , rows]) => rows.length);
  box.innerHTML = groups.map(([g, title, rows]) => `<div class="gs-g" data-g="${g}"><div class="gs-h">${esc(title)}</div>
    ${rows.map((r) => `<a href="${esc(r.href)}" role="option"><b>${esc(r.label)}</b>${r.sub ? ` <span class="muted small">${esc(r.sub)}</span>` : ""}</a>`).join("")}</div>`).join("")
    || `<p class="muted small gs-none">${loading ? "بدوّر…" : "مفيش نتايج"}</p>`;
  // Codex P3: the item match is capped, so a return found by an item past the cap is missing. Say so instead of
  // showing a short list that looks complete.
  if (GS.data?.item_cap_hit) box.insertAdjacentHTML("beforeend",
    `<p class="muted small gs-none">النتايج مختصرة — اكتب حروف أكتر</p>`);
  GS.at = 0; gsMark();
  box.hidden = false;
}
function gsMark() {
  const links = [...document.querySelectorAll("#gsBox a")];
  if (!links.length) return;
  GS.at = (GS.at + links.length) % links.length;
  links.forEach((a, i) => { a.classList.toggle("on", i === GS.at); a.setAttribute("aria-selected", i === GS.at ? "true" : "false"); });
  links[GS.at].scrollIntoView?.({ block: "nearest" });
}
// a sign-out or another person signing in: forget the query, the results and any answer still on its way
function gsReset() {
  GS.seq++; clearTimeout(GS.timer); GS.data = {}; GS.uid = ME?.user?.id ?? null;
  const q = $("#gsQ");
  if (q) q.value = "";
  gsClose();
}
function gsClose() { const box = $("#gsBox"); if (box) { box.hidden = true; box.innerHTML = ""; } }
async function gsAsk(q) {
  const my = ++GS.seq;
  GS.data = {};
  gsDraw(q, true);
  try {
    const r = await api(`/api/search?q=${encodeURIComponent(q.trim())}`, { settleAfterNavigation: true });
    if (my !== GS.seq || $("#gsQ")?.value !== q || GS.uid !== (ME?.user?.id ?? null)) return;   // a newer search, or someone else
    GS.data = r.groups || {};
  } catch { if (my !== GS.seq) return; }
  gsDraw(q, false);
}
function gsMount() {
  const q = $("#gsQ");
  if (!q || q.dataset.on) return;
  q.dataset.on = "1";
  q.addEventListener("input", () => {
    if (GS.uid !== (ME?.user?.id ?? null)) { GS.data = {}; GS.uid = ME?.user?.id ?? null; }   // typed by this person
    clearTimeout(GS.timer); GS.seq++;
    const v = q.value;
    if (!v.trim()) { GS.data = {}; gsClose(); return; }
    GS.data = {}; gsDraw(v, true);                                    // screens show at once
    GS.timer = setTimeout(() => gsAsk(v), 200);
  });
  q.addEventListener("keydown", (e) => {
    const box = $("#gsBox");
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); GS.seq++; clearTimeout(GS.timer); gsClose(); q.blur(); return; }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); e.stopPropagation();
      if (box?.hidden && q.value.trim()) gsDraw(q.value, false); else { GS.at += e.key === "ArrowDown" ? 1 : -1; gsMark(); }
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault(); e.stopPropagation();
      const pick = () => { const a = document.querySelectorAll("#gsBox a")[GS.at]; if (a && !$("#gsBox").hidden) gsGo(a.getAttribute("href")); };
      // Enter before the answer came: ask now and open the first result
      if (!document.querySelector("#gsBox a") && q.value.trim()) { clearTimeout(GS.timer); gsAsk(q.value).then(pick); }
      else pick();
    }
  });
  q.addEventListener("focus", () => { if (q.value.trim()) gsDraw(q.value, false); });
  $("#gsBox")?.addEventListener("mousedown", (e) => e.preventDefault());   // a click keeps the box until it opens
  $("#gsBox")?.addEventListener("click", (e) => { const a = e.target.closest("a"); if (a) { e.preventDefault(); gsGo(a.getAttribute("href")); } });
  document.addEventListener("click", (e) => { if (!e.target.closest?.("#gsWrap")) gsClose(); });
document.addEventListener("click", (e) => {
  const b = e.target.closest?.("[data-lbl-item]");
  if (!b) return;
  e.preventDefault();
  printItemLabel(b.dataset.lblItem);
});
  window.addEventListener("hashchange", () => { if (!ME || GS.uid !== ME.user?.id) gsReset(); });
}
function gsGo(href) {
  const q = $("#gsQ");
  GS.seq++; clearTimeout(GS.timer); gsClose();
  if (q) { q.value = ""; q.blur(); }
  if (location.hash === href) route(); else location.hash = href;
}
gsMount();
// ------------------------------------------------------------------ h6 unified search — END
// columns the pharmacy hid in a big table (by column key, so a missing column never shifts the others)
const COLS = {
  invoices: ["sel", "no", "time", "customer", "seller", "lines", "gross", "item_disc", "cust_disc", "total", "returns", "net", "cash", "card", "transfer", "credit", "profit"],
  items: ["sel", "name", "category", "pack", "price", "stock", "code"],
};
function applyCols(table, key) {
  if (!table) return;
  const hide = new Set((ME.ui?.columns?.[key] || []).map((i) => COLS[key][i]));
  const ths = [...table.querySelectorAll("thead th")];
  const hiddenIdx = new Set(ths.map((th, i) => (hide.has(th.dataset.c) ? i : -1)).filter((i) => i >= 0));
  table.querySelectorAll("tr").forEach((tr) => {
    let col = 0;
    for (const cell of tr.children) {
      const span = +(cell.dataset.span || cell.colSpan || 1);
      cell.dataset.span = span;
      const covered = [...Array(span).keys()].map((j) => col + j), off = covered.filter((c) => hiddenIdx.has(c)).length;
      if (off === span) cell.hidden = true; else { cell.hidden = false; cell.colSpan = span - off; }
      col += span;
    }
  });
}
function colTools(table, key) {
  if (!table || !ME.permissions.includes("settings.manage")) return "";
  return `<details class="cols noprint"><summary class="btn small secondary">⚙ الأعمدة</summary><div class="menu">
    ${[...table.querySelectorAll("thead th[data-c]")].filter((th) => !["sel", "no", "name"].includes(th.dataset.c)).map((th) => {
      const i = COLS[key].indexOf(th.dataset.c), off = (ME.ui?.columns?.[key] || []).includes(i);
      return `<label class="chk"><input type="checkbox" data-ci="${i}" ${off ? "" : "checked"}> ${esc(th.textContent.trim())}</label>`; }).join("")}
    <p class="muted small">يسري على كل المستخدمين في هذه الصيدلية.</p></div></details>`;
}
function wireCols(box, table, key) {
  box.querySelectorAll("[data-ci]").forEach((cb) => cb.addEventListener("change", async () => {
    const off = [...box.querySelectorAll("[data-ci]")].filter((x) => !x.checked).map((x) => +x.dataset.ci);
    try { ME.ui = await api("/api/settings/ui", { method: "PUT", body: { columns: { [key]: off } } }); applyCols(table, key); }
    catch (er) { toast(er.message, true); cb.checked = !cb.checked; }
  }));
}

async function viewCustomize() {
  if (!ME.permissions.includes("settings.manage")) { app.innerHTML = `<section class="panel"><p>هذه الصفحة للمالك فقط.</p></section>`; return; }
  let ui = await api("/api/settings/ui");
  const keys = Object.keys(SCREENS);
  const draw = () => {
    const pick = (field, max, title, note) => `<section class="panel"><h2>${title}</h2><p class="muted">${note}</p>
      <ol class="plain order">${ui[field].map((k, i) => `<li><b>${esc(SCREENS[k]?.[0] || k)}</b> <span class="row">
        <button type="button" class="btn small secondary" data-up="${field}:${i}" ${i ? "" : "disabled"} aria-label="لأعلى">↑</button>
        <button type="button" class="btn small secondary" data-dn="${field}:${i}" ${i < ui[field].length - 1 ? "" : "disabled"} aria-label="لأسفل">↓</button>
        <button type="button" class="btn small danger" data-rm="${field}:${i}" aria-label="إزالة">✕</button></span></li>`).join("")}</ol>
      ${ui[field].length < max ? `<div class="row"><select data-add="${field}"><option value="">أضف شاشة…</option>${keys.filter((k) => !ui[field].includes(k)).map((k) => `<option value="${k}">${esc(SCREENS[k][0])}</option>`).join("")}</select></div>` : `<p class="muted">الحد الأقصى ${max}.</p>`}</section>`;
    app.innerHTML = `<section class="panel"><div class="row between"><div><a href="#/system">البرنامج</a><h1>تخصيص الواجهة</h1></div>
        <button class="btn secondary" id="cuReset">رجوع للافتراضي</button></div>
      <p class="muted">هذه الإعدادات لهذه الصيدلية وتظهر لكل المستخدمين. كل شخص يرى فقط الشاشات المسموحة له.</p></section>
      ${pick("nav_main", 8, "الشريط العلوي", "الشاشات الظاهرة مباشرة في الشريط العلوي بالترتيب. الباقي تحت \"المزيد\".")}
      <section class="panel"><h2>موضع شريط الأزرار</h2>
        <p class="muted">فين يقف الشريط: فوق زي ما هو، أو تحت الشاشة، أو على جنب. الشاشات اللي جواه هي نفسها في أي موضع.</p>
        <div class="formgrid"><label class="f">الموضع<select data-tb>
          ${[["top", "فوق (الافتراضي)"], ["bottom", "تحت الشاشة"], ["right", "على اليمين"], ["left", "على الشمال"]]
            .map(([v, l]) => `<option value="${v}" ${(ui.topbar || "top") === v ? "selected" : ""}>${l}</option>`).join("")}
        </select></label></div></section>
      ${pick("home", 8, "أزرار الصفحة الرئيسية", "الأزرار السريعة في الصفحة الرئيسية بالترتيب.")}
      <section class="panel"><h2>الاختصارات</h2><p class="muted">اضغط Alt مع الرقم من أي مكان للانتقال إلى الشاشة. Alt+0 يفتح المساعدة.</p>
        <div class="formgrid">${"123456789".split("").map((n) => `<label class="f"><kbd>Alt+${n}</kbd><select data-sc="${n}"><option value="">—</option>
          ${keys.map((k) => `<option value="${k}" ${ui.shortcuts[n] === k ? "selected" : ""}>${esc(SCREENS[k][0])}</option>`).join("")}</select></label>`).join("")}</div></section>
      <section class="panel"><div class="row between"><h2>أزرار شاشة البيع</h2><button class="btn small secondary" id="cuPkReset">رجوع للافتراضي</button></div>
        <p class="muted">كل زر لأمر واحد بس. الأسهم وDelete وEsc وF8 (فتح الدرج) وF12 (الباركود) ثابتين.</p>
        <div class="formgrid">${Object.keys(POS_KEY_DEFAULTS).map((a) => `<label class="f">${esc(POS_KEY_NAMES[a])}<select data-pk="${a}">
          ${POS_KEY_CHOICES.map((k) => { const used = Object.keys(POS_KEY_DEFAULTS).find((b) => b !== a && ui.pos_keys[b] === k);
            return `<option value="${k}" ${ui.pos_keys[a] === k ? "selected" : ""}>${k}${used ? ` (${esc(POS_KEY_NAMES[used])})` : ""}</option>`; }).join("")}</select></label>`).join("")}</div></section>
      <section class="panel"><h2>الأعمدة</h2><p class="muted">تُضبط من زر "⚙ الأعمدة" فوق جدول فواتير البيع وجدول الأصناف.</p>
        ${Object.keys(ui.columns).some((t) => ui.columns[t].length) ? `<button class="btn small secondary" id="cuCols">إظهار كل الأعمدة</button>` : `<p class="muted">كل الأعمدة ظاهرة.</p>`}</section>`;
    const save = async (changes) => {
      try { ui = ME.ui = await api("/api/settings/ui", { method: "PUT", body: changes }); applyNav(); applyTopbar(); toast("✓ تم الحفظ"); draw(); }
      catch (er) { toast(er.message, true); }
    };
    const mv = (spec, d) => { const [f, i] = spec.split(":"), a = [...ui[f]], j = +i + d; [a[i], a[j]] = [a[j], a[i]]; save({ [f]: a }); };
    app.querySelectorAll("[data-up]").forEach((b) => b.addEventListener("click", () => mv(b.dataset.up, -1)));
    app.querySelectorAll("[data-dn]").forEach((b) => b.addEventListener("click", () => mv(b.dataset.dn, 1)));
    app.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", () => { const [f, i] = b.dataset.rm.split(":"); save({ [f]: ui[f].filter((_, j) => j !== +i) }); }));
    app.querySelectorAll("[data-add]").forEach((s) => s.addEventListener("change", () => { if (s.value) save({ [s.dataset.add]: [...ui[s.dataset.add], s.value] }); }));
    app.querySelectorAll("[data-sc]").forEach((s) => s.addEventListener("change", () => {
      const sc = { ...ui.shortcuts }; if (s.value) sc[s.dataset.sc] = s.value; else delete sc[s.dataset.sc]; save({ shortcuts: sc });
    }));
    app.querySelectorAll("[data-pk]").forEach((s) => s.addEventListener("change", () => {
      const a = s.dataset.pk, k = s.value, other = Object.keys(POS_KEY_DEFAULTS).find((b) => b !== a && ui.pos_keys[b] === k);
      if (other) { toast("هذا الزر مستخدم لأمر آخر: غيّره من شاشة الأوامر أولًا", true); s.value = ui.pos_keys[a]; return; }
      save({ pos_keys: { [a]: k } });
    }));
    $("#cuPkReset")?.addEventListener("click", (e) => { if (confirmInline(e.target)) save({ pos_keys: {} }); });
    $("#cuCols")?.addEventListener("click", () => save({ columns: Object.fromEntries(Object.keys(ui.columns).map((t) => [t, []])) }));
    app.querySelectorAll("[data-tb]").forEach((s) => s.addEventListener("change", () => save({ topbar: s.value })));
    $("#cuReset").addEventListener("click", (e) => { if (confirmInline(e.target)) save({ reset: true }); });
  };
  draw();
}

window.addEventListener("hashchange", route);
window.addEventListener("hashchange", () => { const m = $("#navMore"); if (m) m.open = false; });
document.addEventListener("click", (e) => { const m = $("#navMore"); if (m?.open && !m.contains(e.target)) m.open = false; });
$("#fbBtn")?.addEventListener("click", (e) => { e.preventDefault(); openFeedback(); });
// the near-expiry strip is a link to the expiry list; already on the reports screen it just goes down to the list
$("#alertBar")?.addEventListener("click", (e) => {
  if (location.hash === "#/reports") { e.preventDefault(); $("#rExpBox")?.scrollIntoView({ block: "center" }); return; }
  WANT_EXPIRY = true;
});
$("#logout").addEventListener("click", async () => {
  if (PREFS.logout_confirm !== "off") {
    const warn = [];
    if (SALE && SALE.status === "draft" && SALE.lines?.length) warn.push("فيه فاتورة بيع مفتوحة لسه ماخلصتش (هتفضل معلقة).");
    try { if (ME?.permissions?.includes("sales.read") && await api("/api/cash/current")) warn.push("الشيفت لسه مفتوح: اقفله لو هتمشي."); } catch { /* no open shift */ }
    if (!confirm(["تخرج من البرنامج؟", ...warn].join("\n"))) return;
  }
  staffUiStop(); STAFF_UI = null;
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  screenMemory.clearAll();          // the next person on this PC starts on a clean list
  ME = null; resetTopbar(); location.hash = "#/login";
});

// ------------------------------------------------------------------ login
// Walk 06/12, defect 2: this screen used to open while a pharmacy was running, with a restore control on it
// that replaces the live database on one wrong press. It asks first now: with a pharmacy in place it refuses
// in one line and sends the owner to the backup screen, which is the only restore path that asks for the word.
function viewSetup() {
  ME = null;                       // a fresh install: any old session in this tab is meaningless
  resetTopbar();
  $("#topbar").hidden = true;
  app.innerHTML = `<section class="panel login"><p class="muted">جارٍ التحقق من حالة البرنامج…</p></section>`;
  api("/api/setup").then((j) => (j.needed ? drawSetup(j) : drawSetupLocked()))
    .catch(() => drawSetupLocked());     // cannot tell: never show a control that replaces data on a guess
}
function drawSetupLocked() {
  app.innerHTML = `<form class="panel login" id="setupLocked">
    <h1>البرنامج مُعَدّ بالفعل</h1>
    <p class="muted">توجد صيدلية على هذا الجهاز، فشاشة أول تشغيل مغلقة. استرجاع نسخة احتياطية أصبح من «البرنامج والنسخ الاحتياطي».</p>
    <p class="row"><a class="btn" href="#/login">تسجيل الدخول</a><a class="btn secondary" href="#/system">البرنامج والنسخ الاحتياطي</a></p>
  </form>`;
}
function drawSetup(status) {
  app.innerHTML = `
  <form class="panel login" id="setupForm">
    <h1>أهلًا بك</h1>
    <p class="muted">هذه أول مرة يعمل فيها البرنامج على هذا الجهاز. أدخل هذه البيانات مرة واحدة فقط.</p>
    <label class="f">اسم الصيدلية <input name="pharmacy" required minlength="2" placeholder="مثال: صيدلية الشفاء"></label><br>
    <label class="f">اسمك <input name="full_name" placeholder="مثال: د. أحمد محمود"></label><br>
    <label class="f">اسم المستخدم (للدخول) <input name="username" required minlength="3" autocomplete="username" value="owner"></label><br>
    <label class="f">كلمة المرور (10 حروف أو أرقام على الأقل) <input name="password" type="password" required minlength="10" autocomplete="new-password"></label><br>
    <label class="f">أعد كتابة كلمة المرور <input name="password2" type="password" required minlength="10" autocomplete="new-password"></label><br>
    <label class="f">تقريب إجمالي الفاتورة (لأقرب) <select name="rounding" required><option value="">— اختار —</option>
      <option value="0">من غير تقريب</option><option value="25">ربع جنيه</option><option value="50">نص جنيه</option><option value="100">جنيه</option></select>
      <span class="muted">الإجمالي في الإيصال بيطلع بعد التقريب، وتقدر تظهر سطر التقريب من إعدادات الإيصال.</span></label><br>
    <button class="btn" type="submit">ابدأ</button>
    <p class="muted">احفظ كلمة المرور في مكان آمن، فبدونها لن تستطيع الدخول.</p>
  </form>
  <form class="panel login" id="restoreForm">
    <h2>أو: هل لديك بيانات سابقة؟</h2>
    <p class="muted">إذا كان البرنامج يعمل من قبل (على هذا الجهاز أو جهاز آخر)، فاختر آخر نسخة احتياطية، وهي ملف يبدأ اسمه بـ pharmacy-backup. ستدخل بنفس اسم المستخدم وكلمة المرور القديمة.</p>
    <input type="file" name="file" accept=".zip" required><br>
    <button class="btn secondary" type="submit">استرجع بياناتي</button>
  </form>`;
  // a restore refused while the window was closed is shown on opening setup too (Codex P2 on #527)
  let lastRestoreFailure = status?.restore_failed?.at;
  if (status?.restore_failed) $("#restoreForm")?.insertAdjacentHTML("afterbegin", `<p class="badge b-err">آخر استرجاع رُفض ولم يتغيّر شيء: ${esc(status.restore_failed.reason_ar || "راجع ملف restore.log")}</p>`);
  // A backup written while a stock difference exists is a real backup (review 03/12, #522): the server answers
  // restore_warnings with the lines to read, and the same file goes again only after the owner confirms.
  const sendRestore = async (fd) => {
    const btn = $("#restoreForm button[type='submit']"); btn.disabled = true; btn.textContent = "جارٍ فحص الملف…";
    const was = lastRestoreFailure;      // read before this restore is sent (Codex P2 on #527)
    $("#restoreWarn")?.remove();
    try {
      await api("/api/setup/restore", { method: "POST", form: fd });
      btn.textContent = "جارٍ الاسترجاع وإعادة التشغيل…";
      const wait = async () => { try { const r = await fetch("/api/setup"); const j = r.ok ? await r.json() : null; if (j && !j.needed) { location.hash = "#/login"; location.reload(); return; }
        if (j?.restore_failed && j.restore_failed.at !== was) { btn.disabled = false; btn.textContent = "استرجع بياناتي"; toast("رفض الاسترجاع ولم يتغيّر شيء: " + (j.restore_failed.reason_ar || "راجع ملف restore.log"), true); return; } } catch { /* restarting */ } setTimeout(wait, 1500); };
      setTimeout(wait, 3000);
    } catch (err) {
      btn.disabled = false; btn.textContent = "استرجع بياناتي";
      if (err.code === "restore_warnings") return warnRestore(err.details?.warnings || [], fd);
      toast(err.message, true);
    }
  };
  const warnRestore = (lines, fd) => {
    const box = document.createElement("div");
    box.id = "restoreWarn"; box.className = "panel"; box.style.marginTop = "10px";
    const head = document.createElement("p");
    head.textContent = "النسخة دي فيها فرق رصيد في المخزون أو سجل مراجعة مكسور. الملف نفسه سليم والبيانات مقروءة، ولو استرجعتها هتدخل زي ما هي.";
    box.appendChild(head);
    if (lines.length) {
      const ul = document.createElement("ul");
      lines.forEach((l) => { const li = document.createElement("li"); li.textContent = l; ul.appendChild(li); });
      box.appendChild(ul);
    }
    const note = document.createElement("p"); note.className = "muted";
    note.textContent = "الأفضل تسأل المطوّر قبل ما تسترجع. لو هتكمل، اضغط زر الاسترجاع تحت.";
    box.appendChild(note);
    const ok = document.createElement("button");
    ok.type = "button"; ok.className = "btn"; ok.textContent = "أعرف — استرجع النسخة زي ما هي";
    ok.addEventListener("click", () => { fd.set("accept_warnings", "1"); sendRestore(fd); });
    box.appendChild(ok);
    $("#restoreForm").appendChild(box);
  };
  $("#restoreForm").addEventListener("submit", (e) => { e.preventDefault(); sendRestore(new FormData(e.target)); });
  $("#setupForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    if (f.get("password") !== f.get("password2")) { toast("كلمتا السر غير متطابقتين", true); return; }
    try {
      const r = await api("/api/setup", { method: "POST", body: Object.fromEntries(["pharmacy", "full_name", "username", "password", "rounding"].map((k) => [k, f.get(k)])) });
      ME = r.me; SETUP_CARRIED = r.carried || null; location.hash = "#/setup-printers";
      toast("البرنامج جاهز. الخطوة التالية: نقل بياناتك من البرنامج القديم");
    } catch (err) {
      if (err.code === "already_setup") { location.hash = "#/login"; return; }
      toast(err.message, true);
    }
  });
}

// U4-0 (c): right after the first-run setup, the receipt and label printers and a test label, before the data move.
// A clean start brought the old settings along (SETUP_CARRIED): then this only confirms them with a test label.
let SETUP_CARRIED = null;
async function viewSetupPrinters() {
  if (!ME) { location.hash = "#/login"; return; }
  const [c, pr] = await Promise.all([api("/api/settings/receipt"), api("/api/print/printers").catch(() => ({ printers: [] }))]);
  const carried = SETUP_CARRIED && SETUP_CARRIED.applied;
  const opts = pr.printers.map((n) => `<option value="win:${esc(n)}">`).join("");
  app.innerHTML = `<section class="panel login"><h1>الطابعات</h1>
    ${carried ? `<p class="badge b-ok">✓ اترجعت إعدادات الطباعة والأجهزة من البيانات القديمة. اطبع ملصق تجربة واتأكد إنه طالع على ملصق واحد.</p>`
      : `<p class="muted">اختار طابعة الإيصال وطابعة الملصقات، واطبع ملصق تجربة. تقدر تغيّرها بعدين من «البرنامج والنسخ الاحتياطي».</p>`}
    <form id="spForm">
      <datalist id="spList"><option value="browser" label="من المتصفح (بدون طباعة مباشرة)">${opts}</datalist>
      <label class="f">طابعة الإيصال والدرج <input name="receipt_target" list="spList" dir="ltr" value="${esc(c.receipt_target || "")}" placeholder="browser"></label>
      <label class="f">طابعة الملصقات (تعريف ويندوز) <input name="label_target" list="spList" dir="ltr" value="${esc(c.label_target || "")}" placeholder="win:Xprinter XP-365B"></label>
      <label class="f">عدد الملصقات في صفحة ويندوز (إذا كانت الصفحة تضم ملصقين فوق بعضهما فاختر 2) <select name="label_rows">${[1, 2, 3, 4].map((n) => `<option value="${n}" ${(c.label_rows || 1) === n ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <div class="row"><button type="button" class="btn secondary" id="spSave">احفظ</button>
        <button type="button" class="btn secondary" id="spLabel">اطبع ملصق تجربة</button>
        <button type="button" class="btn secondary" id="spRcpt">اطبع إيصال تجربة</button></div>
    </form>
    ${carried ? "" : `<p class="muted">كان البرنامج شغال قبل كده؟ ممكن ترجع الإعدادات القديمة كلها من «البرنامج والنسخ الاحتياطي»: «رجّع إعدادات الأجهزة والطباعة من نسخة قديمة».</p>`}
    <div class="row mt"><button type="button" class="btn" id="spNext">كمّل: نقل البيانات من إي ستوك</button>
      <button type="button" class="btn secondary" id="spImport">برنامج تاني أو ملفات إكسيل</button></div></section>`;
  const f = $("#spForm");
  const vals = () => {
    const lt = f.label_target.value.trim();
    return { receipt_target: f.receipt_target.value.trim(), label_target: lt, label_rows: +f.label_rows.value,
             ...(lt.startsWith("win:") ? { label_lang: "driver" } : {}) };
  };
  $("#spSave").addEventListener("click", async () => {
    try { await api("/api/settings/receipt", { method: "PUT", body: vals() }); toast("✓ اتحفظت"); } catch (e) { toast(e.message, true); }
  });
  $("#spLabel").addEventListener("click", async () => {
    const v = vals();
    if (!v.label_target) { toast("اختر طابعة الملصقات أولًا", true); return; }
    try { const r = await api("/api/print/label-test", { method: "POST", body: v }); toast(`أُرسل ${r.labels} ملصق تجربة — لو طلعوا سليمين اضغط «احفظ»`); }
    catch (e) { toast(e.message, true); }
  });
  $("#spRcpt").addEventListener("click", async () => {
    try { await api("/api/print/test", { method: "POST", body: { target: f.receipt_target.value.trim() } }); toast("تم الإرسال للطابعة"); }
    catch (e) { toast(e.message, true); }
  });
  // review f-estock 6: «نقل البيانات» led to the general file import, not the E-Stock move
  $("#spNext").addEventListener("click", () => { location.hash = "#/estock-move"; toast("الخطوة التالية: نقل بياناتك من إي ستوك"); });
  $("#spImport").addEventListener("click", () => { location.hash = "#/import"; toast("الخطوة التالية: استيراد ملفات البرنامج القديم"); });
}

async function viewLogin() {
  $("#topbar").hidden = true;
  let quick = [];
  try { quick = (await api("/api/auth/quick-users")).users; } catch { /* not on the pharmacy PC */ }
  app.innerHTML = `
  ${quick.length ? `<section class="panel login" id="quick">
    <h1>دخول سريع</h1>
    <div class="tiles">${quick.map((u) => `<button type="button" class="tile" data-u="${esc(u.id)}">${esc(u.full_name)}</button>`).join("")}</div>
    <form id="pinForm" hidden class="mt"><label class="f"><span id="pinWho"></span> — الرقم السري
      <input name="pin" type="password" inputmode="numeric" autocomplete="off" maxlength="6" required></label>
      <button class="btn mt" type="submit">دخول</button></form>
  </section>` : ""}
  <form class="panel login" id="loginForm">
    <h1>تسجيل الدخول</h1>
    <label class="f">اسم المستخدم <input name="username" autocomplete="username" required></label><br>
    <label class="f">كلمة المرور <input name="password" type="password" autocomplete="current-password" required></label><br>
    <button class="btn" type="submit">دخول</button>
  </form>`;
  let quickUser = null;
  document.querySelectorAll("[data-u]").forEach((b) => b.addEventListener("click", () => {
    quickUser = b.dataset.u;
    document.querySelectorAll("[data-u]").forEach((x) => x.classList.toggle("on", x === b));
    $("#pinForm").hidden = false; $("#pinWho").textContent = b.textContent;
    $("#pinForm").pin.value = ""; $("#pinForm").pin.focus();
  }));
  $("#pinForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await api("/api/auth/pin", { method: "POST", body: { user_id: quickUser, pin: e.target.pin.value } });
      ME = r.me; location.hash = "#/pos";
    } catch (err) { e.target.pin.value = ""; toast(err.message, true); }
  });
  $("#loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      const r = await api("/api/auth/login", { method: "POST",
        body: { username: f.get("username"), password: f.get("password") } });
      ME = r.me; location.hash = "#/home";
    } catch (err) { toast(err.message, true); }
  });
}

// ------------------------------------------------------------------ purchases list
// update 1 (owner): a time the program recorded, in Cairo time, as "DD/MM/YYYY hh:mm" (12/24 h as the setting)
const cairoWhen = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  const day = new Intl.DateTimeFormat("en-CA", { timeZone: "Africa/Cairo", year: "numeric", month: "2-digit", day: "2-digit" }).format(d);
  const t = d.toLocaleTimeString(LOC(), { timeZone: "Africa/Cairo", hour: "2-digit", minute: "2-digit", hour12: H12() });
  return `${dmy(day)} ${t}`;
};
let PU_SORT = { k: null, desc: true };               // the purchase list's column sort (this tab only)
const STATUS = { draft: ["مسودة", "b-warn"], approved: ["معتمدة", "b-ok"], cancelled: ["ملغاة", "b-err"] };

const PURCHASE_ENTRY_FIELDS = {
  qty: "الكمية", expiry: "الصلاحية", discount: "الخصم / سعر الصيدلي", bonus: "البونص",
  batch: "التشغيلة", public_price: "سعر الجمهور", tax_margin: "هامش الموزع / الضريبة",
};
const PURCHASE_ENTRY_LIMITS = {
  qty_multiple: ["مضاعف الكمية المعتادة", 100],
  qty_min: ["أقل كمية للمراجعة (علبة)", 1000000],
  public_delta_pct: ["فرق السعر عن سعر الجمهور %", 1000],
  last_cost_delta_pct: ["فرق السعر عن آخر تكلفة %", 1000],
};

function purchaseEntrySettingsHtml(setting) {
  return `<details class="panel"><summary>إعدادات إدخال الشراء</summary>
    <form id="puEntrySettings">
      <p>الصنف أول خانة. حرّك باقي الخانات لتغيير ترتيب الإدخال بزر Enter.</p>
      <ol id="puEntryOrder">${setting.field_order.map((field) => `<li data-order-field="${field}">
        <span id="puEntryField-${field}">${PURCHASE_ENTRY_FIELDS[field]}</span>
        <button type="button" class="btn small secondary" data-move="-1" aria-label="قدّم" aria-describedby="puEntryField-${field}">↑</button>
        <button type="button" class="btn small secondary" data-move="1" aria-label="أخّر" aria-describedby="puEntryField-${field}">↓</button>
      </li>`).join("")}</ol>
      <div class="row">${Object.entries(PURCHASE_ENTRY_LIMITS).map(([key, [label, max]]) => `<label class="f">${label}
        <input name="${key}" type="number" min="1" max="${max}" step="1" required autocomplete="off" value="${esc(setting[key])}">
        </label>`).join("")}
        <button class="btn" type="submit">حفظ إعدادات الشراء</button></div>
    </form></details>`;
}

function bindPurchaseEntrySettings() {
  const form = $("#puEntrySettings");
  const list = $("#puEntryOrder", form);
  const updateButtons = () => {
    for (const row of list.children) {
      $('[data-move="-1"]', row).disabled = !row.previousElementSibling;
      $('[data-move="1"]', row).disabled = !row.nextElementSibling;
    }
  };
  updateButtons();
  list.addEventListener("click", (e) => {
    const button = e.target.closest("[data-move]");
    if (!button) return;
    const row = button.closest("li");
    if (button.dataset.move === "-1") row.previousElementSibling?.before(row);
    else row.nextElementSibling?.after(row);
    updateButtons();
    (button.disabled ? $('button:not(:disabled)', row) : button)?.focus();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    withBusy($('button[type="submit"]', form), async () => {
      const changes = { field_order: Array.from(list.children, row => row.dataset.orderField) };
      for (const key of Object.keys(PURCHASE_ENTRY_LIMITS)) changes[key] = form.elements[key].valueAsNumber;
      try {
        await api("/api/settings/purchase-entry", { method: "PUT", body: changes });
        toast("تم حفظ إعدادات الشراء");
      } catch (err) { toast(err.message, true); }
    });
  });
}

async function viewPurchases() {
  const can = (p) => ME.permissions.includes(p);
  const canSetPriceDefault = ME.permissions.includes("settings.manage");
  const [list, suppliers, priceSetting, entrySetting] = await Promise.all([api("/api/purchases"), api("/api/suppliers"),
    canSetPriceDefault ? api("/api/settings/purchase-price") : null,
    canSetPriceDefault ? api("/api/settings/purchase-entry") : null]);
  app.innerHTML = `
  <section class="panel">
    <h1>إدخال فاتورة شراء</h1>
    <form id="upForm" class="row">
      <label class="f">المورد (اختياري — يُتعرَّف عليه من الفاتورة)
        <select name="supplier_id"><option value="">— تلقائي —</option>
          ${suppliers.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}
        </select></label>
      <label class="f">ملف الفاتورة (Excel / CSV / PDF / صورة)
        <input type="file" name="file" required accept=".xlsx,.csv,.pdf,image/*" capture="environment"></label>
      <button class="btn" type="submit">قراءة الفاتورة</button>
    </form>
    <p class="muted">لا يتم تعديل المخزون إلا بعد مراجعة الفاتورة واعتمادها.</p>
    ${priceSetting ? `<label class="f">الاختيار الافتراضي عند تغيّر سعر الجمهور<select id="puPriceDefault">
      ${purchasePriceOptions(priceSetting.default)}</select></label>` : ""}
  </section>
  <section class="panel">
    <h2>أو: فاتورة يدوية</h2>
    <form id="manForm" class="row">
      <label class="f">المورد<select name="supplier_id" required><option value="">— اختر —</option>
        ${suppliers.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}</select></label>
      <label class="f">رقم فاتورة المورد<input name="invoice_no" autocomplete="off" required></label>
      <label class="f">تاريخ فاتورة المورد${dmyField('name="invoice_date"', localDay())}</label>
      <button class="btn" type="submit">ابدأ الفاتورة</button>
    </form>
    <p class="muted">${suppliers.length ? "المورد غير موجود في القائمة؟" : "لا يوجد موردون مسجلون بعد."} اكتب اسمه:
      <input id="newSup" placeholder="اسم المورد"> <button class="btn small secondary" id="addSup" type="button">إضافة مورد</button></p>
  </section>
  ${entrySetting ? purchaseEntrySettingsHtml(entrySetting) : ""}
  <section class="panel" id="puRep">
    <div class="row between"><h2>الفواتير</h2>${reportTools("pur")}</div>
    <div class="row noprint">${rangeBar("puRange", "month")}
      <label class="f">بحث <input id="puQ" autocomplete="off" placeholder="مورد، رقم، مسلسل أو تاريخ"></label>
      <label class="f">المورد <select id="puSup"><option value="">الكل</option>${suppliers.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")}</select></label>
      <label class="f">الحالة <select id="puSt"><option value="">الكل</option>${Object.entries(STATUS).map(([k, [t]]) => `<option value="${k}">${t}</option>`).join("")}</select></label>
      <label class="f">الترتيب <select id="puOrd"><option value="">الأحدث الأول</option><option value="date">بالتاريخ (زي كشف حساب المورد)</option><option value="number">برقم فاتورة المورد</option></select></label></div>
    <div id="puBox"></div>
  </section>`;
  supMetaSet(suppliers);
  ["#upForm [name=supplier_id]", "#manForm [name=supplier_id]", "#puSup"].forEach((q) => supPicker($(q)));
  let savedPriceDefault = priceSetting?.default;
  $("#puPriceDefault")?.addEventListener("change", async (e) => {
    const select = e.currentTarget;
    select.disabled = true;
    try {
      savedPriceDefault = (await api("/api/settings/purchase-price", { method: "PUT", body: { default: select.value } })).default;
      toast("تم حفظ الاختيار الافتراضي");
    } catch (err) { select.value = savedPriceDefault; toast(err.message, true); }
    finally { select.disabled = false; }
  });
  if (entrySetting) bindPurchaseEntrySettings();
  let rows = list, totals = null, capped = false;   // QA-29: totals of every match come from the server
  const puSorted = (xs) => {
    const k = PU_SORT.k; if (!k) return xs;
    const val = (i) => (k === "total" ? amt(i) ?? 0 : k === "serial_no" ? i.serial_no ?? 0 : String(i[k] ?? ""));
    return [...xs].sort((a, b) => { const x = val(a), y = val(b); const c = x < y ? -1 : x > y ? 1 : 0; return PU_SORT.desc ? -c : c; });
  };
  // an approved invoice counts with what was posted to the supplier (computed); a draft shows the paper total
  const amt = (i) => (i.status === "approved" ? i.computed_total ?? i.declared_total : i.declared_total ?? i.computed_total);
  const purchaseQuery = () => ($("#puQ")?.value || "").trim().toLowerCase();
  const visiblePurchases = () => {
    const q = purchaseQuery();
    return puSorted(rows.filter((i) => !q || [i.serial_no, i.supplier_name, i.invoice_no, i.invoice_date, dmy(i.invoice_date), cairoWhen(i.created_at)]
      .some((v) => String(v ?? "").toLowerCase().includes(q))));
  };
  const drawList = () => {
    const shown = visiblePurchases();
    const ok = shown.filter((i) => i.status === "approved");
    const th = (k, t) => `<th class="clickable" data-sk="${k}" title="رتّب">${t}${PU_SORT.k === k ? (PU_SORT.desc ? " ▼" : " ▲") : ""}</th>`;
    $("#puBox").innerHTML = `<div class="tablewrap"><table class="list">
      <thead><tr>${th("serial_no", "مسلسل")}${th("supplier_name", "المورد")}${th("invoice_no", "رقم فاتورة المورد")}${th("invoice_date", "تاريخ فاتورة المورد")}${th("created_at", "تاريخ الإدخال على السيستم")}<th>الأصناف</th>
        ${can("costs.read") ? th("total", "الإجمالي") : ""}<th>الحالة</th><th>المصدر</th></tr></thead>
      <tbody>${shown.map((i) => `<tr><td class="num">${esc(i.serial_no ?? "")}</td>
        <td><a href="#/purchases/${esc(i.id)}">${esc(i.supplier_name || "— غير محدد —")}</a></td>
        <td>${esc(i.invoice_no || "")}</td><td>${esc(dmy(i.invoice_date))}</td><td>${esc(cairoWhen(i.created_at))}</td><td>${i.lines}</td>
        ${can("costs.read") ? `<td>${money(amt(i))}</td>` : ""}
        <td><span class="badge ${STATUS[i.status][1]}">${STATUS[i.status][0]}</span></td>
        <td>${esc(i.source_type)}</td></tr>`).join("") ||
        `<tr><td colspan="9" class="muted">لا توجد فواتير بعد</td></tr>`}</tbody>
    </table></div>${(() => {
      // QA-29: with no text search the line counts every invoice of the period (server), never only the rows shown
      const all = totals && !purchaseQuery(), n = all ? totals.approved_count : ok.length;
      const sum = all ? totals.approved_total : ok.reduce((a, i) => a + (amt(i) || 0), 0);
      // review full-2026-12-04 M-039 follow-up: a user without costs.read sees neither the money column nor the
      // approved-money line, instead of an empty column and «المعتمد: …» with no figure
      return (can("costs.read") && n ? `<p><b>المعتمد: ${n} فاتورة — ${money(sum)} ج</b></p>` : "")
        + (capped ? `<p class="t-warn">⚠ معروض أول ${rows.length} فاتورة من ${totals.count}${all ? "، والإجمالي فوق محسوب على كل الفواتير" : "، والبحث بيدوّر في المعروض بس: ضيّق المدة"}.</p>` : "");
    })()}`;
    $("#puBox").querySelectorAll("[data-sk]").forEach((h) => h.addEventListener("click", () => {
      PU_SORT = { k: h.dataset.sk, desc: PU_SORT.k === h.dataset.sk ? !PU_SORT.desc : true }; drawList();
    }));
    // U4: E-Stock's purchases of the same period under ours; only with all / approved shown, no text search, and a
    // full (uncapped) program list is added up
    if (asked && can("costs.read") && !purchaseQuery() && (!asked.st || asked.st === "approved")) {
      estockPurchasesBelow($("#puBox"), asked.f, asked.t, asked.sup, totals ? totals.approved_total : ok.reduce((a, i) => a + (amt(i) || 0), 0)).catch(() => {});
    } else { ES_PSEQ++; document.querySelector("#esPur")?.remove(); }
  };
  let asked = null, lseq = 0;                          // the request the list answers (not the live controls)
  const loadList = async (f, t) => {
    const qs = new URLSearchParams({ from: f, to: t }); if ($("#puSup").value) qs.set("supplier", $("#puSup").value); if ($("#puSt").value) qs.set("status", $("#puSt").value);
    if ($("#puOrd").value) qs.set("order", $("#puOrd").value);
    const a = { f, t, sup: $("#puSup").value, st: $("#puSt").value }, n = ++lseq;
    qs.set("totals", "1");
    const got = await api(`/api/purchases?${qs}`);
    if (n !== lseq) return;                            // a late answer never replaces a newer choice (review P2)
    rows = got.rows; totals = got.totals; capped = got.capped; asked = a; drawList();
  };
  const getRange = wireRange("puRange", (f, t) => loadList(f, t).catch((e) => toast(e.message, true)));
  ["#puSup", "#puSt"].forEach((id) => $(id).addEventListener("change", () => loadList(...getRange()).catch((e) => toast(e.message, true))));
  $("#puOrd").addEventListener("change", () => { PU_SORT = { k: null, desc: true }; loadList(...getRange()).catch((e) => toast(e.message, true)); });   // request 36: the server's order, not an older column click
  wireTools("pur", () => ({ title: "فواتير الشراء", subtitle: rangeText(asked?.f, asked?.t) + ($("#puSup").value ? ` — ${$("#puSup").selectedOptions[0].text}` : ""), el: $("#puRep"), sheets: [
    { name: "فواتير الشراء", columns: [N("مسلسل"), Tx("المورد"), Tx("رقم فاتورة المورد"), Dt("تاريخ فاتورة المورد"), Mo("تاريخ الإدخال على السيستم"), N("الأصناف"), M("الإجمالي"), Tx("الحالة")],
      rows: visiblePurchases().map((i) => [i.serial_no ?? "", i.supplier_name || "", i.invoice_no || "", i.invoice_date || "", i.created_at, i.lines, amt(i), STATUS[i.status][0]]) }] }));
  $("#puQ").addEventListener("input", drawList);
  $("#addSup").addEventListener("click", async () => {
    const name = $("#newSup").value.trim(); if (!name) return;
    try { await api("/api/suppliers", { method: "POST", body: { name } }); toast("تمت إضافة المورد"); viewPurchases(); }
    catch (err) { toast(err.message, true); }
  });
  $("#manForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target), go = e.target.querySelector("button[type=submit]");
    if (go.disabled) return;
    go.disabled = true;                                 // QA-29: a double click sent two creates
    try {
      const d = await api("/api/purchases", { method: "POST", body: { supplier_id: f.get("supplier_id"),
        invoice_no: f.get("invoice_no"), invoice_date: dmySent($('[name="invoice_date"]', e.target)) } });
      location.hash = `#/purchases/${d.invoice.id}`;
    } catch (err) {
      toast(err.message, true);
      if (err.code === "duplicate_invoice" && err.details?.invoice_id) location.hash = `#/purchases/${err.details.invoice_id}`;
    } finally { go.disabled = false; }
  });
  $("#upForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true; btn.textContent = "جارٍ القراءة…";
    try {
      const d = await api("/api/purchases/import", { method: "POST", form: new FormData(e.target) });
      location.hash = `#/purchases/${d.invoice.id}`;
    } catch (err) {
      toast(err.message, true);
      if (err.details?.invoice_id) location.hash = `#/purchases/${err.details.invoice_id}`;
    } finally { btn.disabled = false; btn.textContent = "قراءة الفاتورة"; }
  });
}

// ------------------------------------------------------------------ invoice review
let CUR = null;

const FIELD_AR = { raw_name: "اسم الصنف", raw_code: "الكود", raw_barcode: "الباركود", qty: "الكمية",
  bonus_qty: "البونص", public_price: "سعر الجمهور", discount_bp: "الخصم", discount_pct: "الخصم",
  unit_net_price: "الصافي", tax_amount: "الضريبة", line_total: "الإجمالي", batch_no: "التشغيلة",
  expiry_date: "الصلاحية", distributor_margin: "هامش الموزع" };
const SRC_LABEL = { read: "مقروء", inferred: "محسوب", ai: "قراءة آلية", user: "أدخله المستخدم", db: "من قاعدة البيانات" };

function fieldInput(line, field, value, { type = "number", step = "0.01", describedBy } = {}) {
  const src = line.field_sources[field];
  const conf = line.field_confidence[field];
  const low = src !== "user" && conf !== undefined && conf < 0.8;
  const cls = [low ? "low" : "", src === "inferred" ? "inferred" : "", src === "ai" ? "ai" : ""].join(" ");
  const title = src ? `${SRC_LABEL[src] || src}${conf !== undefined ? ` — ثقة ${Math.round(conf * 100)}%` : ""}` : "";
  const dis = CUR.invoice.status !== "draft" ? "disabled" : "";
  // net and total: the box is as wide as its number, so the piastres are never cut (owner request 24)
  // (a class per length, not a style attribute: the page's security policy drops inline styles)
  const wide = field === "unit_net_price" || field === "line_total" ? ` mny-in mny-w${Math.min(12, Math.max(6, String(value ?? "").length))}` : "";
  return `<input class="${cls}${wide}" data-line="${esc(line.id)}" data-field="${field}" type="${type}"
    ${type === "number" ? `step="${step}" min="0"` : ""} value="${esc(value)}" title="${esc(title)}"
    autocomplete="off" aria-label="${esc(FIELD_AR[field] || field)}" ${describedBy ? `aria-describedby="${esc(describedBy)}"` : ""} ${dis}>
    ${low && !dis ? `<button class="btn small secondary" data-confirm="${esc(line.id)}" data-cfield="${field}">تأكيد</button>` : ""}`;
}

function itemLabel(it) {
  if (!it) return "";
  return [it.name_en || it.name_ar, it.strength, it.dosage_form].filter(Boolean).join(" · ");
}

function purchasePriceWarning(current, value) {
  const typed = toPiasters(value);
  return current == null || !Number.isSafeInteger(typed) || typed < 0 || typed === current
    ? "" : `سعر الجمهور اتغير من ${money(current)} لـ ${money(typed)}`;
}

function showPurchasePriceWarning(output, current, value) {
  const message = purchasePriceWarning(current, value);
  output.hidden = !message;
  output.textContent = message;
}

const purchaseCardKey = () => {
  const key = posKey("item_card");
  return /^F\d+$/.test(key) ? key : "F2";  // Ctrl+Enter already adds a purchase line
};
const invoicePack = (it) => `${it.pack_unit_name === "pack" ? "علبة" : it.pack_unit_name} · ${it.pack_size} ${unitName(it)}`;
const purchaseItemInfo = (it) => it ? [it.code, invoicePack(it)].filter(Boolean).join(" · ") : "";
function invoiceCardButton(attribute, value, key) {
  return `<button type="button" class="btn small secondary" ${attribute}="${esc(value)}"
    aria-keyshortcuts="${esc(key)}" title="كارت الصنف (${esc(key)})">كارت الصنف</button>`;
}

function lineIssues(lineId) { return CUR.issues.filter((i) => i.line_id === lineId); }

let invoiceChromeObserver;
function sizeInvoiceLayout() {
  if (invoiceChromeObserver) return;
  const header = $("#topbar"), alerts = [$("#staleBar"), $("#stockAlert"), $("#backupAlert")];
  const fit = () => {
    app.style.setProperty("--invoice-header", `${header.offsetHeight}px`);
    app.style.setProperty("--invoice-alerts", `${alerts.reduce((sum, el) => sum + el.offsetHeight, 0)}px`);
  };
  invoiceChromeObserver = new ResizeObserver(fit);
  [header, ...alerts].forEach((el) => invoiceChromeObserver.observe(el));
  fit();
}

let INV_DMY = null;   // the invoice date he typed that is not a date yet, so a re-render cannot quietly put the old one back
function restoreTypedDate(invId) {
  if (!INV_DMY || INV_DMY.id !== invId) return;
  const el = $('[data-h="invoice_date"]');
  if (!el) return;
  el.value = INV_DMY.value;
  el.dataset.iso = INV_DMY.iso || "";
  el.setAttribute("aria-invalid", "true");
  const err = el.closest(".dmyf")?.querySelector(".dmyerr");
  if (err) { err.textContent = INV_DMY.msg; err.hidden = false; }
}

function keepInvoiceScroll(selector) {
  const pane = $(selector), top = pane?.scrollTop ?? 0, left = pane?.scrollLeft ?? 0;
  return () => $(selector)?.scrollTo(left, top);
}

function renderInvoice(keepPicker = true) {
  const { invoice: inv, lines, issues } = CUR;
  const draft = inv.status === "draft";
  const picker = $("#qa");
  const keep = draft && keepPicker && picker?.dataset.invoice === inv.id
    && picker.dataset.order === CUR.entry_order.join(",");
  const errs = issues.filter((i) => i.level === "error" && !i.acknowledged);
  const warns = issues.filter((i) => (i.level === "warning" || i.level === "info") && (!draft || i.code !== "public_price_changed"));
  const lineNo = Object.fromEntries(lines.map((l) => [l.id, l.line_no]));
  const fileUrl = inv.source_file_id ? `/api/files/${encodeURIComponent(inv.source_file_id)}` : null;
  let doc = `<p class="muted">لا يوجد ملف مرفق (إدخال يدوي)</p>`;
  if (fileUrl && inv.source_type === "image") doc = `<img src="${fileUrl}" alt="صورة الفاتورة">`;
  else if (fileUrl && inv.source_type === "pdf") doc = `<iframe src="${fileUrl}" title="ملف الفاتورة"></iframe>`;
  else if (fileUrl) doc = `<p>ملف ${esc(inv.source_type)} — <a href="${fileUrl}">تحميل الملف الأصلي</a></p>`;

  const diff = inv.declared_total != null && inv.computed_total != null ? inv.declared_total - inv.computed_total : null;
  const totalErr = issues.some((i) => i.code === "total_mismatch" && !i.acknowledged);
  const restoreLines = keepInvoiceScroll(`.invoice-lines[data-invoice="${CSS.escape(inv.id)}"]`);
  const restoreSummary = keepInvoiceScroll(`.purchase-summary[data-invoice="${CSS.escape(inv.id)}"] .invoice-side-scroll`);
  app.innerHTML = `
  <div class="invoice-workspace purchase-workspace">
  <div class="invoice-main">
  <nav class="tabs" id="pTabs" aria-label="فواتير الشراء المفتوحة"></nav>
  <section class="panel purchase-header">
    <div class="row between">
      <h1>فاتورة شراء ${inv.serial_no ? `<span class="muted" title="المسلسل في البرنامج">مسلسل ${esc(inv.serial_no)}</span> ` : ""}<span class="badge ${STATUS[inv.status][1]}">${STATUS[inv.status][0]}</span>
        ${inv.extraction_method === "ai_vision" ? `<span class="badge b-ai">قراءة آلية — راجع كل القيم</span>` : ""}</h1>
      <a href="#/purchases">رجوع للفواتير</a>
    </div>
    <div class="row purchase-fields">
      <label class="f">المورد <select data-h="supplier_id" class="spHide" tabindex="-1" ${draft ? "" : "disabled"}>
        <option value="">— اختر —</option></select></label>
      <label class="f">نوع المورد <span class="seg2 small" id="supType"></span></label>
      <label class="f">رقم فاتورة المورد <input data-h="invoice_no" autocomplete="off" value="${esc(inv.invoice_no || "")}" ${draft ? "" : "disabled"}></label>
      <label class="f">تاريخ فاتورة المورد ${dmyField('data-h="invoice_date"', inv.invoice_date, { disabled: !draft })}</label>
      <label class="f">تاريخ الإدخال على السيستم <input id="pinEntered" value="${esc(cairoWhen(inv.created_at))}" readonly disabled></label>
      ${inv.approved_at ? `<label class="f">تاريخ الاعتماد <input id="pinApproved" value="${esc(cairoWhen(inv.approved_at))}" readonly disabled></label>` : ""}
      <label class="f">إجمالي فاتورة المورد (من الورقة) (ج) <input data-h="declared_total" aria-describedby="puDeclaredHint" autocomplete="off" type="number" step="0.01" min="0" value="${moneyInput(inv.declared_total)}" ${draft ? "" : "disabled"}>
        ${diff == null ? "" : diff === 0 ? `<small class="badge b-ok">✓ مطابق تمامًا</small>` : `<small class="badge ${totalErr ? "b-err" : "b-warn"}">الفرق ${money(Math.abs(diff))} ج</small>`}</label>
      <label class="f">خصم إضافي على الفاتورة (ج) <input data-h="extra_discount" autocomplete="off" type="number" step="0.01" value="${moneyInput(inv.extra_discount)}" ${draft ? "" : "disabled"}></label>
      <label class="f">طريقة الدفع <select data-h="pay_source" id="paySrc" ${draft ? "" : "disabled"}></select>
        <small class="muted">${inv.pay?.default ? "الافتراضي حسب نوع المورد" : ""}</small></label>
      ${inv.pay && inv.pay.source !== "credit" ? `<label class="f" title="فاضي = الفاتورة كلها؛ الباقي يفضل على حساب المورد">المدفوع دلوقتي (ج)<input data-h="pay_amount" autocomplete="off" type="number" min="0" step="0.01" class="narrow" value="${inv.pay_amount == null ? "" : moneyInput(inv.pay_amount)}" placeholder="كلها" ${draft ? "" : "disabled"}></label>
        <label class="f">مرجع الدفع (رقم التحويل)<input data-h="pay_ref" autocomplete="off" value="${esc(inv.pay_ref || "")}" ${draft ? "" : "disabled"}></label>` : ""}
    </div>
    <small class="muted" id="puDeclaredHint">اكتب الإجمالي المكتوب في آخر ورقة المورد، والبرنامج يقارنه بمجموع الأصناف</small>
    ${inv.supplier_name_raw && !inv.supplier_id ? `<p class="muted">اسم المورد في الملف: ${esc(inv.supplier_name_raw)}</p>` : ""}
  </section>
  ${draft ? (keep ? `<div id="qaSlot"></div>` : quickAddHtml()) : ""}
  <div class="${fileUrl ? "review" : ""}">
    ${fileUrl ? `<section class="panel doc ${["image","pdf"].includes(inv.source_type) ? "" : "compact"}">${doc}</section>` : ""}
    <section class="panel purchase-lines-panel">
      <div class="legend"><span>الحقول المنقطة: قيمة غير مؤكدة تحتاج إلى مراجعة</span>
        <span>المائل: قيمة محسوبة</span><span>مرّر المؤشر على أي خانة لمعرفة مصدرها</span></div>
      <div class="tablewrap invoice-lines" data-invoice="${esc(inv.id)}" tabindex="0" role="region" aria-label="أصناف فاتورة الشراء"><table class="lines">
        <thead><tr><th>#</th><th>الصنف</th><th>كمية</th><th>الرصيد</th><th data-purchase-bonus ${inv.supplier_type === "warehouse" ? "hidden" : ""}>بونص</th><th>سعر الجمهور</th><th>خصم %</th>
          <th title="هامش ثابت للعلبة زي «4+4» في ورقة الموزع: بيتشال مرتين من سعر الجمهور قبل الخصم ويتزوّد مرة بعده">هامش الموزع</th><th>الصافي</th><th>ضريبة السطر</th><th>الإجمالي</th><th>التشغيلة</th><th>الصلاحية</th><th></th></tr></thead>
        <tbody>${lines.map(renderLine).join("")}</tbody>
      </table></div>
    </section>
  </div>
  </div>
  <aside class="panel invoice-side purchase-summary" data-invoice="${esc(inv.id)}">
    <div class="invoice-side-scroll">
    <div class="totals">
      <div>إجمالي فاتورة المورد<b>${moneyParts(inv.declared_total) || "—"}</b></div>
      <div>الإجمالي المحسوب<b>${moneyParts(inv.computed_total) || "—"}</b></div>
      <div title="مجموع (الكمية × سعر الجمهور) من غير البونص">إجمالي الجمهور<b>${inv.public_total == null ? "—" : moneyParts(inv.public_total)}</b></div>
      <div title="الفرق بين إجمالي الجمهور والإجمالي المحسوب، كنسبة من إجمالي الجمهور">متوسط خصم الفاتورة<b>${inv.avg_discount_bp == null ? "—" : `${(inv.avg_discount_bp / 100).toFixed(2)}%`}</b></div>
      <div class="${diff == null ? "" : diff === 0 ? "t-ok" : totalErr ? "t-err" : "t-warn"}">${diff == null ? "الفرق" : diff === 0 ? "✓ الإجماليان متطابقان" : totalErr ? "✕ الفرق" : "⚠ الفرق (مقبول)"}<b>${diff == null ? "—" : moneyParts(diff)}</b>
        ${totalErr ? `<span>سطر زائد أو سطر ناقص؟ راجع قبل الاعتماد</span>` : ""}</div>
      ${lines.some((l) => l.distributor_margin) ? `<div title="مجموع (الكمية × هامش الموزع)، بيتزوّد على مجموع الأسطر زي آخر ورقة الموزع">هامش الموزع<b>${money(lines.reduce((a, l) => a + (l.qty || 0) * (l.distributor_margin || 0), 0))}</b></div>` : ""}
      <div>عدد الأصناف<b>${lines.length}</b></div>
    </div>
    ${draft ? `<h2 class="mt">${errs.length ? `⛔ ${errs.length} مشكلة يجب حلها قبل الاعتماد` : "✅ لا توجد مشكلات تمنع الاعتماد"}</h2>
    <ul class="issues">
      ${errs.map((i) => `<li class="${i.code.startsWith("unusual_") ? "warn" : "err"}">${i.line_id ? `سطر ${lineNo[i.line_id]}: ` : ""}${esc(i.message)}
        ${i.details?.difference != null ? ` (الفرق ${money(i.details.difference)} ج)` : ""}
        ${i.details?.expected != null ? ` (المتوقع ${money(i.details.expected)})` : ""}
        ${i.code === "low_confidence" && draft ? ` [${esc(FIELD_AR[i.field] || i.field)}] <button class="btn small secondary" data-confirm="${esc(i.line_id)}" data-cfield="${esc(i.field)}">القيمة صحيحة</button>` : ""}
        ${i.code === "unreadable" ? ` [${esc(FIELD_AR[i.field] || i.field)}]` : ""}
        ${(["total_mismatch", "line_total_mismatch", "net_price_mismatch", "short_expiry", "very_short_expiry", "slow_before_expiry"].includes(i.code) || i.code.startsWith("unusual_")) && draft && ME.permissions.includes("purchases.approve")
          ? `<button class="btn small secondary" data-ack="${esc(i.code)}" data-ackline="${esc(i.line_id || "")}">${i.code.startsWith("unusual_") ? "تأكيد القيمة مع ذكر السبب" : "قبول الفرق مع ذكر السبب"}</button>` : ""}</li>`).join("")}
      ${warns.map((i) => `<li class="${i.level === "info" ? "muted" : "warn"}">${i.line_id ? `سطر ${lineNo[i.line_id]}: ` : ""}${esc(i.message)}${i.details?.other_line ? ` (سطر ${lineNo[i.details.other_line]})` : ""}
        ${i.details?.mergeable && draft ? `<button class="btn small secondary" data-merge="${esc(i.details.other_line)}" data-mergewith="${esc(i.line_id)}">دمج السطرين</button>` : ""}
        ${i.code === "public_price_changed" ? ` (${money(i.details.old)} <bdi>←</bdi> ${money(i.details.new)})` : ""}
</li>`).join("")}
    </ul>` : ""}
    </div>
    <div class="row invoice-actions">
      ${draft ? `<button class="btn" id="approve" ${CUR.can_approve && (ME.permissions.includes("purchases.approve") || ME.permissions.includes("purchases.edit")) ? "" : "disabled"}>اعتماد الفاتورة وإضافتها للمخزون</button>
        ${fileUrl ? `<button class="btn secondary" id="addLine">إضافة سطر ناقص من الملف</button>` : ""}` : ""}
      ${inv.status === "approved" ? `<button class="btn secondary" id="invLabels">اطبع ملصقات الفاتورة</button>` : ""}
      ${inv.status !== "cancelled" ? `<button class="btn danger" id="cancelInv">إلغاء الفاتورة</button>` : ""}
    </div>
  </aside>
  </div>`;
  sizeInvoiceLayout();
  restoreLines();
  restoreSummary();
  fillSuppliers(inv.supplier_id, draft);
  fillPaySources(inv);
  restoreTypedDate(inv.id);
  if (keep) $("#qaSlot").replaceWith(picker);
  else if (draft) bindQuickAdd();
  updatePurchaseBonus(inv.supplier_type);
  if (keep) picker.dispatchEvent(new Event("invoice-lines-changed"));
  purchaseTabs(inv.id);
}

// U2-5: labels after approval (or from any approved invoice). Nothing ticked except the items labelled the last
// time they were bought (remembered on this PC); counts editable; Enter never prints; one confirm with the totals.
const LBL_KEY = "lblItems";
const lblRemembered = () => { try { return new Set(JSON.parse(localStorage.getItem(LBL_KEY) || "[]")); } catch { return new Set(); } };
// Owner 07/12 (ease report, item 19-3): one «ملصق» button per item — in the quick-add results of a purchase invoice and
// on every invoice line — printing the count that item was last printed with (1 the first time). The count lives on
// this PC beside the remembered tick above: no endpoint, no setting on the server, nothing to migrate.
const LBL_COUNT_KEY = "lblCounts";
const lblCounts = () => { try { return JSON.parse(localStorage.getItem(LBL_COUNT_KEY) || "{}") || {}; } catch { return {}; } };
const lblCount = (id) => { const n = +lblCounts()[id]; return n > 0 ? Math.min(500, n) : 1; };
// Codex P2 on #695: the number on a «ملصق» button was written once, when the line was drawn, so a count changed
// afterwards from the invoice labels dialog (or from the item card) left the button reading «1» while its press
// printed 30. Every button on the screen is repainted from the stored count wherever that count changes.
const lblPaint = () => {
  for (const b of document.querySelectorAll("[data-lbl-item]")) {
    const n = b.querySelector("b");
    if (n) n.textContent = lblCount(b.dataset.lblItem);
  }
};
const lblSaid = (id, n) => {
  const m = lblCounts(); m[id] = Math.max(1, Math.min(500, parseInt(n, 10) || 1));
  try { localStorage.setItem(LBL_COUNT_KEY, JSON.stringify(m)); } catch { /* this PC only */ }
  lblPaint();                                                 // the buttons follow the number from any place it is set
};
// data-lbl-item, not data-label: the invoice cells already carry data-label for the narrow-screen layout
const labelBtn = (id) => `<button type="button" class="btn small secondary" data-lbl-item="${esc(id)}" title="اطبع ملصق باركود">ملصق <b>${lblCount(id)}</b></button>`;
const printItemLabel = (id) => printLabels([[id, lblCount(id)]]).then(lblPaint).catch((er) => toast(er.message, true));
function purchaseLabels(cur) {
  const seen = new Set(), rows = [];
  for (const l of cur.lines || []) {
    if (!l.item_id || seen.has(l.item_id)) continue;
    seen.add(l.item_id);
    const boxes = (cur.lines || []).filter((x) => x.item_id === l.item_id).reduce((n, x) => n + (x.qty || 0) + (x.bonus_qty || 0), 0);
    rows.push({ id: l.item_id, name: l.item && typeof l.item === "object" ? itemText(l.item) : (l.item || l.raw_name), boxes });
  }
  if (!rows.length) return;
  const mem = lblRemembered(), d = document.createElement("dialog");
  d.innerHTML = `<form method="dialog" class="formgrid"><h2>ملصقات الفاتورة</h2>
    <p class="muted">متعلّم بس الأصناف اللي اتعملها ملصقات آخر مرة اتشرت.</p>
    <div class="row"><button type="button" class="btn small secondary" data-all="1">علّم الكل</button><button type="button" class="btn small secondary" data-all="0">شيل الكل</button></div>
    <table><tbody>${rows.map((r, i) => `<tr><td><label class="chk"><input type="checkbox" data-i="${i}" ${mem.has(r.id) ? "checked" : ""}> ${esc(r.name || "")}</label></td>
      <td><input type="number" min="1" max="500" step="1" class="narrow" data-n="${i}" value="${r.boxes || 1}"></td></tr>`).join("")}</tbody></table>
    <div class="row"><button type="button" class="btn" data-go="1">اطبع</button><button type="button" class="btn secondary" data-go="0">مش دلوقتي</button></div></form>`;
  document.body.append(d);
  d.querySelector("form").addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
  d.addEventListener("close", () => d.remove());
  d.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.all) { d.querySelectorAll("[data-i]").forEach((c) => { c.checked = b.dataset.all === "1"; }); return; }
    if (b.dataset.go === "0") { d.close(); return; }
    if (b.dataset.go !== "1") return;
    const pick = [...d.querySelectorAll("[data-i]")].filter((c) => c.checked)
      .map((c) => ({ id: rows[+c.dataset.i].id, count: Math.max(1, Math.min(500, parseInt(d.querySelector(`[data-n="${c.dataset.i}"]`).value, 10) || 1)) }));
    if (!pick.length) { toast("اختر صنفًا واحدًا على الأقل", true); return; }
    const n = pick.reduce((a, x) => a + x.count, 0);
    // the label printer takes 500 labels a job: say so here, the dialog stays open (Codex P2 on #406)
    if (n > 500) { toast(`أقصى عدد في المرة 500 ملصق؛ المختار ${n}. قلّل العدد أو اطبع على دفعات`, true); return; }
    if (!confirm(`هتطبع ${n} ملصق لـ ${pick.length} صنف؟`)) return;
    const keep = lblRemembered(); rows.forEach((r2) => keep.delete(r2.id)); pick.forEach((x) => keep.add(x.id));
    pick.forEach((x) => lblSaid(x.id, x.count));
    try { localStorage.setItem(LBL_KEY, JSON.stringify([...keep].slice(-5000))); } catch { /* this PC only */ }
    d.close();
    // the program's own label path: label printer, or the browser / A4 page (Codex P2 on #406)
    await printLabels(pick.map((x) => [x.id, x.count]));
  });
  d.showModal();
}

// The picker displays the same order that Enter and Tab use.
function quickAddHtml() {
  const warehouse = CUR.invoice.supplier_type === "warehouse";
  const fields = {
    qty: `<label class="f">كمية (علبة)<input id="qaQty" autocomplete="off" type="number" min="1" step="1" value="1" class="narrow"></label>`,
    expiry: `<label class="f">الصلاحية (شهر/سنة)<input id="qaExp" autocomplete="off" placeholder="1128" class="narrow"><small class="muted" id="qaExpSee"></small></label>`,
    discount: `<label class="f">خصم %<input id="qaDisc" autocomplete="off" type="number" min="0" max="100" step="0.01" class="narrow">
        <button type="button" class="btn small secondary" id="qaLastDisc" tabindex="-1" title="اقتراح بس: اضغط عليه عشان يتكتب في خانة الخصم، وتقدر تعدله" hidden></button></label>
      <label class="f">سعر الصيدلي<input id="qaNet" autocomplete="off" type="number" min="0.01" step="0.01" class="narrow"></label>`,
    bonus: `<label class="f" id="qaBonusField" ${warehouse ? "hidden" : ""}>بونص<input id="qaBonus" ${warehouse ? "disabled" : ""} autocomplete="off" type="number" min="0" step="1" value="0" class="narrow"></label>`,
    batch: `<label class="f">التشغيلة<input id="qaBatch" autocomplete="off" class="narrow"></label>`,
    public_price: `<label class="f">سعر الجمهور<input id="qaPrice" autocomplete="off" type="number" min="0" step="0.01" class="narrow" aria-describedby="qaPriceWarning">
      <small class="badge b-warn" id="qaPriceWarning" role="status" hidden></small></label>`,
    tax_margin: `<label class="f" title="الرقم اللي في ورقة الموزع زي «4+4» (اكتب 4)">هامش الموزع للعلبة<input id="qaMargin" autocomplete="off" type="number" min="0" step="0.01" class="narrow"></label>
      <label class="f">ضريبة السطر<input id="qaTax" autocomplete="off" type="number" min="0" step="0.01" class="narrow"></label>
      <label class="f">معاملة الضريبة<select id="qaTaxMode"><option value="0">مضافة على الصافي</option><option value="1">مشمولة في الصافي</option></select></label>`,
  };
  const order = CUR.entry_order;
  return `<section class="panel" id="qa" data-invoice="${esc(CUR.invoice.id)}" data-order="${esc(order.join(","))}"><h2>إضافة صنف للفاتورة</h2>
    <div class="row">
      <label class="f grow">الصنف (اسم أو كود أو باركود)<input id="qaQ" autocomplete="off" placeholder="اكتب الكود أو امسح الباركود"></label>
      ${invoiceCardButton("data-qa-card", "picked", purchaseCardKey())}
      ${order.map(key => `<div class="row" data-entry-field="${key}" ${key === "bonus" && warehouse ? "hidden" : ""}>${fields[key]}</div>`).join("")}
      <button class="btn" id="qaAdd" type="button">إضافة</button>
    </div>
    <p id="qaErr" class="t-err" role="alert"></p>
    <div id="qaRes" class="cands"></div><div id="qaPicked" class="muted"></div></section>`;
}

const newItemButton = () => (ME.permissions.includes("items.write")
  ? ' <button type="button" class="btn small" data-qa-new title="الصنف غير موجود؟ أضفه من هنا وأكمل الفاتورة">+ صنف جديد</button>' : "");
function bindQuickAdd() {
  const q = $("#qaQ");
  if (!q) return;
  const picker = $("#qa"), price = $("#qaPrice");
  let item = null, entryItemId;
  const warnPrice = () => showPurchasePriceWarning($("#qaPriceWarning", picker), item?.public_price, price.value);
  const showPicked = (it) => {
    $("#qaPicked").textContent = `العبوة ${it.pack_size} ${unitName(it)} · الرصيد الحالي ${fmtStock(it.stock_qty, it) || "0"}`;
    // U2-3: said at once, not after saving: the item is already on the invoice
    const twins = (CUR?.lines || []).filter((l) => l.item_id === it.id);
    if (twins.length) $("#qaPicked").textContent += ` · ⚠ الصنف ده موجود في ${twins.map((l) => `سطر ${l.line_no}${l.expiry_date ? ` (صلاحية ${l.expiry_date.slice(5, 7)}/${l.expiry_date.slice(0, 4)}${l.batch_no ? `، تشغيلة ${l.batch_no}` : "، من غير تشغيلة"})` : ""}`).join("، ")}: لو نفس الصلاحية والتشغيلة زوّد الكمية هناك`;
    warnPrice();
  };
  // owner request 23: the last discount of this item from the same supplier, offered and never typed for the user
  let lastDiscSeq = 0, lastDiscSupplier = null;
  const suggestDiscount = async (it) => {
    const button = $("#qaLastDisc", picker), request = ++lastDiscSeq, supplier = CUR?.invoice.supplier_id || null;
    lastDiscSupplier = supplier;
    button.hidden = true; delete button.dataset.bp;
    if (!it || !supplier) return;
    const last = (await api(`/api/purchases/${picker.dataset.invoice}/last-discount?item=${encodeURIComponent(it.id)}`).catch(() => null))?.last;
    // an answer for another item or for the supplier the invoice had before is dropped (Codex P2 on #585)
    if (request !== lastDiscSeq || !button.isConnected || item?.id !== it.id || !last
      || (CUR?.invoice.supplier_id || null) !== supplier) return;
    button.dataset.bp = last.discount_bp;
    button.textContent = `آخر خصم من نفس المورد: ${pct(last.discount_bp)}%${last.date ? ` (${last.date})` : ""}`;
    button.hidden = false;
  };
  $("#qaLastDisc", picker).addEventListener("click", (e) => {
    const field = $("#qaDisc", picker);
    field.value = pct(+e.currentTarget.dataset.bp);
    $("#qaNet", picker).value = "";       // a typed pharmacist price would win over the discount at save (Codex P2 on #585)
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.focus(); field.select();
  });
  const pick = (it) => {
    if (entryItemId && entryItemId !== it.id) {
      for (const [id, value] of Object.entries({
        qaQty: "1", qaExp: "", qaNet: "", qaBonus: "0", qaBatch: "", qaMargin: "", qaTax: "", qaTaxMode: "0",
      })) $(`#${id}`, picker).value = value;
      $("#qaExpSee", picker).textContent = "";
    }
    entryItemId = it.id;
    item = it;
    picker.dataset.qaItem = it.id;
    $("#qaRes").innerHTML = "";
    q.value = itemText(it);
    price.value = moneyInput(it.public_price);
    showPicked(it);
    suggestDiscount(it);
    entryFields()[0]?.focus();
  };
  const entryFields = () => [...picker.querySelectorAll("[data-entry-field] :is(input, select):enabled")];
  picker.addEventListener("invoice-lines-changed", () => {
    if (item) showPicked(item);
    if ((CUR?.invoice.supplier_id || null) !== lastDiscSupplier) suggestDiscount(item);    // the supplier changed
  });
  picker.addEventListener("invoice-item-saved", ({ detail }) => {
    res = res.map((r) => r.id === detail.id ? { ...r, ...detail } : r);
    res.forEach((r, i) => {
      const button = $(`[data-qa="${i}"]`, picker);
      if (r.id === detail.id && button) button.innerHTML = resultLabel(r);
    });
    if (item?.id !== detail.id) return;
    item = { ...item, ...detail };
    q.value = itemText(item);
    showPicked(item);
  });
  price.addEventListener("input", warnPrice);
  let timer, seq = 0, res = [], resultsFor = "", newFrom = null;
  const resultLabel = (r) => `${r.code ? codeHtml(r) + " " : ""}${itemHtml(r)} <span class="muted">${esc(r.strength_norm || "")} · ${money(r.public_price)} ج</span>`;
  const current = onThisScreen();
  const search = async (v, select, scan) => {
    const request = ++seq;
    if (!v || (!scan && v.length < 2) || !current() || !q.isConnected) return;
    const found = scan ? await api(`/api/purchases/${picker.dataset.invoice}/scan?barcode=${encodeURIComponent(v)}`)
      : await findItems(v);
    if (request !== seq || !q.isConnected || v !== q.value.trim()) return;
    res = found.items;
    resultsFor = scan ? "" : v;
    const code = found.hint?.kind === "gs1" ? found.hint : null;
    const pickResult = (it) => {
      pick(it);
      if (code?.expiry) {
        $("#qaExp").value = code.expiry;
        $("#qaExpSee").textContent = "الصلاحية من الباركود";
      }
      if (code?.batch) $("#qaBatch").value = code.batch;
    };
    if (scan || code) {
      if (res.length === 1) { pickResult(res[0]); return; }
      if (!res.length) {
        // review P1: a GS1 code gives the new item its GTIN (not the raw scan) and the line its expiry and batch
        newFrom = code ? { barcode: code.gtin, expiry: code.expiry, batch: code.batch } : { barcode: v };
        $("#qaRes").innerHTML = '<p class="badge b-warn">الباركود مش مسجل على أي صنف. سجّله من كارت الصنف.</p>' + newItemButton();
        return;
      }
    } else if (res.length === 1 && (/^\d{6,}$/.test(v) || (/^\d{3,5}$/.test(v) && res[0].code === v))) {
      pick(res[0]);
      return;
    } else if (select && res.length && !/^\d+$/.test(v)) {
      pick(res[0]);
      return;
    }
    $("#qaRes").innerHTML = (code ? "" : hintHtml(found.hint)) + (res.map((r, i) => `<span class="row nowrap"><button type="button"
      class="btn small secondary" data-qa="${i}">${resultLabel(r)}</button>${invoiceCardButton("data-qa-card", i, purchaseCardKey())}${labelBtn(r.id)}</span>`).join("") || '<p class="muted">لا توجد نتائج</p>') + newItemButton();
    $("#qaRes").querySelectorAll("[data-qa]").forEach((b) => b.addEventListener("click", () => pickResult(res[+b.dataset.qa])));
  };
  const runSearch = (select, scan = false) => search(q.value.trim(), select, scan)
    .catch((err) => { if (current()) toast(err.message, true); });
  const resetResults = () => {
    item = null; resultsFor = ""; seq++; newFrom = null; clearTimeout(timer); warnPrice();
    delete picker.dataset.qaItem;
    suggestDiscount(null);
    $("#qaRes").innerHTML = ""; $("#qaPicked").textContent = "";
  };
  // (د) the boxes come back after a trip to another screen, as text and by item id; nothing is added by itself
  picker.qaRestore = async (saved) => {
    if (!saved) return;
    // review on PR658: what he typed comes back, the price does not. pick() reads the item as it is now and sets the
    // price from it; a saved price written over that would have him add the line at a price the item no longer has
    const TYPED = ["qaQty", "qaExp", "qaDisc", "qaBonus", "qaBatch"];
    const put = (only) => {
      for (const [id, value] of Object.entries(saved.fields || {})) {
        if (only && !only.includes(id)) continue;
        const el = $(`#${id}`); if (el) el.value = value;
      }
      if (typeof saved.search === "string") q.value = saved.search;
    };
    put(null);
    if (!saved.item_id || !saved.search) return;
    const found = await findItems(saved.search).catch(() => null);
    const it = found?.items?.find((x) => x.id === saved.item_id);
    if (!it || !current()) return;
    pick(it);
    put(TYPED);
  };
  q.addEventListener("input", () => {
    resetResults();
    timer = setTimeout(() => runSearch(false), 250);
  });
  picker.addEventListener("purchase-scan", ({ detail }) => {
    q.focus();
    q.value = detail;
    $("#qaQty").value = "1";
    resetResults();
    runSearch(true, true);
  });
  q.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    if (item) { entryFields()[0]?.focus(); return; }
    clearTimeout(timer);
    const v = q.value.trim();
    if (resultsFor === v && res.length && !/^\d+$/.test(v)) pick(res[0]);
    else runSearch(true);
  });
  const openCard = (trigger) => {
    clearTimeout(timer); seq++;
    const candidate = trigger.dataset.qaCard === "picked" ? item : res[+trigger.dataset.qaCard];
    showInvoiceItemCard(candidate?.id, {
      purchase: picker.dataset.invoice, query: q.value.trim(), onPick: pick, onSaved: refreshPurchaseItem,
    });
  };
  picker.addEventListener("click", (e) => {
    const button = e.target.closest("[data-qa-card]");
    if (button) openCard(button);
    if (e.target.closest("[data-qa-new]")) {                     // UX-28: not found → a new item, then it is picked
      clearTimeout(timer); seq++;
      const from = newFrom;
      showNewItemCard(from ? "" : q.value.trim(), (created) => {
        if (!current() || !q.isConnected) { toast("الصنف اتضاف؛ دوّر عليه تاني عشان تحطه في الفاتورة"); return; }
        pick(created);
        if (from?.expiry) { $("#qaExp").value = from.expiry; $("#qaExpSee").textContent = "الصلاحية من الباركود"; }
        if (from?.batch) $("#qaBatch").value = from.batch;
      }, from?.barcode || null);
    }
  });
  picker.addEventListener("keydown", (e) => {
    if (!purchaseCardShortcut(e)) return;
    e.preventDefault();
    const result = e.target.closest("[data-qa]")?.dataset.qa;
    openCard(e.target.closest("[data-qa-card]") || $(`[data-qa-card="${result ?? "picked"}"]`, picker));
  });
  // QA-29: a box the line cannot do without is marked red next to the row, with what is missing; nothing is added
  const need = (missing) => {
    picker.querySelectorAll("[aria-invalid=true]").forEach((x) => x.removeAttribute("aria-invalid"));
    $("#qaErr", picker).textContent = missing.length ? `ناقص: ${missing.map(([, t]) => t).join("، ")}` : "";
    missing.forEach(([els]) => els.forEach((x) => x.setAttribute("aria-invalid", "true")));
    if (missing.length) missing[0][0].find((x) => !x.disabled)?.focus();
    return missing.length > 0;
  };
  picker.addEventListener("input", (e) => {
    if (e.target.getAttribute("aria-invalid") !== "true") return;
    const pair = { qaDisc: "#qaNet", qaNet: "#qaDisc" }[e.target.id];
    [e.target, pair && $(pair, picker)].forEach((x) => x?.removeAttribute("aria-invalid"));
    if (!picker.querySelector("[aria-invalid=true]")) $("#qaErr", picker).textContent = "";
  });
  const add = async () => {
    if (!item) { need([[[q], "الصنف"]]); return; }
    const bad = entryFields().find(field => field.validity.badInput);
    if (bad) {
      toast(`اكتب رقم صحيح في خانة ${bad.labels[0].firstChild.textContent.trim()}`, true);
      bad.focus();
      return;
    }
    const qty = typedWhole($("#qaQty").value);
    const missing = [];
    if (!(Number(qty) > 0)) missing.push([[$("#qaQty")], "الكمية"]);
    // the cost: the pharmacist's price, or the public price and a discount (0 when there is none)
    if ($("#qaNet").value === "" && ($("#qaDisc").value === "" || $("#qaPrice").value === ""))
      missing.push([[$("#qaDisc"), $("#qaNet")], $("#qaPrice").value === "" ? "سعر الجمهور والخصم، أو سعر الصيدلي" : "الخصم % (اكتب 0 لو مفيش) أو سعر الصيدلي"]);
    if (need(missing)) return;
    const line = { item_id: item.id, qty, bonus_qty: $("#qaBonus").disabled ? 0 : typedWhole($("#qaBonus").value) ?? 0 };
    if ($("#qaPrice").value !== "") line.public_price = CONVERT.public_price($("#qaPrice").value);
    if ($("#qaNet").value !== "") line.unit_net_price = CONVERT.unit_net_price($("#qaNet").value);
    else if ($("#qaDisc").value !== "") line.discount_bp = CONVERT.discount_bp($("#qaDisc").value);
    if ($("#qaMargin").value.trim() !== "") line.distributor_margin = exactPiasters($("#qaMargin").value) ?? $("#qaMargin").value;
    if ($("#qaTax").value !== "" || $("#qaTaxMode").value === "1") {
      line.tax_amount = CONVERT.tax_amount($("#qaTax").value);
      line.tax_included = +$("#qaTaxMode").value;
    }
    if ($("#qaExp").value.trim()) line.expiry_date = normExpiry($("#qaExp").value);
    if ($("#qaBatch").value.trim()) line.batch_no = $("#qaBatch").value.trim();
    const keepDisc = $("#qaDisc").value;
    const button = $("#qaAdd", picker);
    await withBusy(button, async () => {
      await waitForPurchaseSave(picker.dataset.invoice);
      if (!current() || !picker.isConnected) return;
      if (await save(`/api/purchases/${CUR.invoice.id}/lines`, { line, picked: true }, "POST", false)) {
        $("#qaDisc").value = keepDisc;  // same supplier discount usually repeats
        $("#qaQ").focus();
      }
    });
  };
  $("#qaAdd").addEventListener("click", add);
  // U2-1: Enter moves to the next box, the last one adds the line and goes back to the item search; the arrows
  // move between the boxes; U2-2: a number box is selected on focus, so typing replaces it
  picker.querySelectorAll("[data-entry-field] :is(input, select)").forEach((el) => {
    el.addEventListener("focus", () => { try { el.select(); } catch { /* not selectable */ } });
    el.addEventListener("keydown", (e) => {
      const fields = entryFields();
      const i = fields.indexOf(el);
      if (e.key === "Enter") { e.preventDefault(); if (i === fields.length - 1 || e.ctrlKey) add(); else fields[i + 1].focus(); return; }
      const back = e.key === (document.dir === "rtl" ? "ArrowRight" : "ArrowLeft"), fwd = e.key === (document.dir === "rtl" ? "ArrowLeft" : "ArrowRight");
      if ((back || fwd) && (el.type === "number" || el.selectionStart === (back ? 0 : el.value.length))) {
        const j = i + (fwd ? 1 : -1);
        if (j >= 0 && j < fields.length) { e.preventDefault(); fields[j].focus(); }
      }
    });
  });
  $("#qaExp").addEventListener("input", (e) => {
    const m = normExpiry(e.target.value).match(/^(\d{1,2})-(\d{2}|\d{4})$/);
    $("#qaExpSee").textContent = m && +m[1] >= 1 && +m[1] <= 12 ? `${String(+m[1]).padStart(2, "0")}/${m[2].length === 2 ? `20${m[2]}` : m[2]}` : "";
  });
}

// Buffer a keyboard-wedge burst before it can edit the focused control.
// The pharmacy scanner's F12 prefix is definitive. Unprefixed scanners send a fast burst followed by Enter.
const PURCHASE_SCAN_GAP = 55;
// what the scanner branch itself calls a barcode: 8+ digits, or the GS1 / AI shapes it already understands
const isScanBurst = (text) => /^\p{Nd}{8,}$/u.test(text) ||
  /^(?:\](?:d2|Q3|C1)|\(01\)|01\d{14}|https?:\/\/[^/]+\/.*01\/\d{8,14})/i.test(text);
let purchaseKeys, purchaseKeyTimer;
// A date or a clock takes one digit at a time. One buffered character is a keypress and goes in exactly the way a
// typed key does; a burst is a barcode, which does not belong in a date, so it is dropped and the field is left as it
// was (owner 05/12). The buffer itself still runs on every field, so a scan is never skipped.
const ONE_KEY_FIELDS = "input.dmyin, input.tmmin";
function flushPurchaseKeys() {
  clearTimeout(purchaseKeyTimer);
  const keys = purchaseKeys;
  purchaseKeys = null;
  if (!keys || !keys.text || keys.target !== document.activeElement) return;
  const el = keys.target;
  if (el.matches?.(ONE_KEY_FIELDS)) {
    // a scan into a date or a clock: nothing goes in, nothing changes. An F12-prefixed read is definitive even when
    // it is too short to look like a burst, so it never becomes typed digits (owner 05/12)
    if (keys.prefixed || isScanBurst(keys.text)) return;
    const kind = el.classList.contains("dmyin") ? "dmy" : "tm";
    const startOver = typingOver(kind, el.value, el.selectionStart, el.selectionEnd);
    const base = startOver ? "" : el.value;
    const at = startOver ? 0 : (el.selectionStart ?? base.length), end = startOver ? 0 : (el.selectionEnd ?? at);
    const before = base.slice(0, at) + keys.text + base.slice(end);
    const next = kind === "tm" ? tmTyping(before) : dmyTyping(before);
    if (el.value !== next) el.value = next;             // only a real edit touches the field, so it still counts as changed
    if (startOver) el.dataset.iso = "";
    const pos = caretAfter(before, at + keys.text.length, next);
    try { el.setSelectionRange(pos, pos); } catch { /* not a focusable field */ }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    return;
  }
  if (!keys.prefixed && el.matches("input, textarea, [contenteditable=true]")) {
    // Use the browser's edit so selection, input events and undo also work for numeric inputs.
    document.execCommand("insertText", false, keys.text);
  }
}

document.addEventListener("pointerdown", flushPurchaseKeys, true);
document.addEventListener("focusout", flushPurchaseKeys, true);
document.addEventListener("keydown", (e) => {
  const picker = $("#qa");
  if (!picker || !routeHash().startsWith("#/purchases/")) return;
  const capture = () => { e.preventDefault(); e.stopPropagation(); };
  if (e.key === "F12") {
    flushPurchaseKeys();
    purchaseKeys = { target: e.target, prefixed: true, text: "" };
    purchaseKeyTimer = setTimeout(flushPurchaseKeys, 1000);
    capture();
    return;
  }
  if (e.key === "Shift") return;
  const separator = e.ctrlKey && e.key === "]" && purchaseKeys;
  if (e.isComposing || e.repeat || e.altKey || e.metaKey || (e.ctrlKey && !separator)) {
    flushPurchaseKeys();
    return;
  }
  if (e.key === "Enter" && purchaseKeys && (purchaseKeys.prefixed || isScanBurst(purchaseKeys.text))) {
    const barcode = purchaseKeys.text;
    purchaseKeys = null;
    clearTimeout(purchaseKeyTimer);
    capture();
    if (barcode) {
      const send = () => picker.dispatchEvent(new CustomEvent("purchase-scan", { detail: barcode }));
      const dialog = $("dialog[open]");
      if (dialog) dialog.addEventListener("close", () => { if (picker.isConnected) send(); }, { once: true });
      else send();
    }
    return;
  }
  if (e.key.length !== 1 || e.key === " ") {
    flushPurchaseKeys();
    return;
  }
  // Start buffering on a digit or a GS1 introducer. Other text and keyboard shortcuts stay native.
  if (!purchaseKeys && !/^[\p{Nd}(\]hH]$/u.test(e.key)) return;
  purchaseKeys ||= { target: e.target, prefixed: false, text: "" };
  purchaseKeys.text += separator ? "\x1d" : e.key;
  capture();
  clearTimeout(purchaseKeyTimer);
  purchaseKeyTimer = setTimeout(flushPurchaseKeys, purchaseKeys.prefixed ? 1000 : PURCHASE_SCAN_GAP);
}, true);

function renderLine(l) {
  const draft = CUR.invoice.status === "draft";
  const iss = lineIssues(l.id).filter((i) => !draft || i.code !== "public_price_changed");
  const hasErr = iss.some((i) => i.level === "error" && !i.acknowledged);
  let match;
  if (l.item_id && l.match_status !== "suggested") {
    match = `<div><span data-line-item dir="auto">${esc(itemLabel(l.item))}</span> <span class="badge b-ok">${l.match_status === "confirmed" ? "مؤكد" : "تلقائي"}</span></div>
      <div class="muted small" data-line-item-info>${esc(purchaseItemInfo(l.item))}</div>`;
  } else {
    const c = l.candidates || [];
    match = `<div class="cands">${c.length ? `<select data-pick="${esc(l.id)}" ${draft ? "" : "disabled"}>
      <option value="">— اختر الصنف الصحيح —</option>
      ${c.map((x) => `<option value="${esc(x.item_id)}" ${x.item_id === l.item_id ? "selected" : ""}>${esc(x.label)} (${Math.round(x.score * 100)}%)</option>`).join("")}
    </select>` : `<span class="badge b-err">غير موجود</span>`}
    </div>`;
  }
  const warning = draft ? purchasePriceWarning(l.item?.public_price, moneyInput(l.public_price)) : "";
  const warningId = draft ? `puPriceWarning-${l.id}` : undefined;
  return `<tr data-purchase-line="${esc(l.id)}" class="${hasErr ? "has-err" : ""}">
    <td>${l.line_no}</td>
    <td class="name"><div class="raw">${esc(l.raw_name)}</div>${match}
      ${invoiceCardButton("data-purchase-card", l.id, purchaseCardKey())}
      ${iss.length ? `<div class="muted">${iss.map((i) => (i.level === "error" ? "⛔ " : "⚠️ ") + esc(i.message)).join("<br>")}</div>` : ""}</td>
    <td data-label="كمية">${fieldInput(l, "qty", l.qty ?? "", { step: "1" })}</td>
    <td data-label="الرصيد">${l.item && l.stock_qty != null ? esc(fmtStock(l.stock_qty, l.item)) : "—"}</td>
    <td data-label="بونص" data-purchase-bonus ${CUR.invoice.supplier_type === "warehouse" ? "hidden" : ""}>${fieldInput(l, "bonus_qty", l.bonus_qty ?? 0, { step: "1" })}</td>
    <td data-label="سعر الجمهور">${fieldInput(l, "public_price", moneyInput(l.public_price), { describedBy: warningId })}
      ${draft ? `<small class="badge b-warn" id="${esc(warningId)}" data-price-warning role="status" ${warning ? "" : "hidden"}>${esc(warning)}</small>` : ""}</td>
    <td data-label="خصم %">${fieldInput(l, "discount_bp", pct(l.discount_bp))}</td>
    <td data-label="هامش الموزع">${fieldInput(l, "distributor_margin", moneyInput(l.distributor_margin || 0))}</td>
    <td data-label="الصافي">${fieldInput(l, "unit_net_price", moneyInput(l.unit_net_price))}</td>
    <td data-label="ضريبة السطر">${fieldInput(l, "tax_amount", moneyInput(l.tax_amount))}
      <select aria-label="معاملة الضريبة" data-taxmode="${esc(l.id)}" ${draft ? "" : "disabled"}>
        ${l.tax_included == null && (CUR.invoice.source_type !== "manual" || l.tax_amount != null)
          ? '<option value="">تلقائي (حسب إجمالي السطر)</option>' : ""}
        <option value="0">مضافة</option><option value="1" ${l.tax_included ? "selected" : ""}>مشمولة</option>
      </select></td>
    <td data-label="الإجمالي">${fieldInput(l, "line_total", moneyInput(l.line_total))}</td>
    <td data-label="التشغيلة">${fieldInput(l, "batch_no", l.batch_no ?? "", { type: "text" })}</td>
    <td data-label="الصلاحية">${fieldInput(l, "expiry_date", l.expiry_precision === "month" && l.expiry_date
      ? l.expiry_date.slice(5, 7) + "/" + l.expiry_date.slice(0, 4) : l.expiry_date || "", { type: "text" })}</td>
    <td>${l.item_id ? labelBtn(l.item_id) : ""}${draft ? `<button class="btn small secondary" data-del="${esc(l.id)}" aria-label="حذف السطر">حذف</button>
      ${l.item_id && l.qty > 1 ? `<button class="btn small secondary" data-split="${esc(l.id)}" title="جزء من الكمية بصلاحية تانية">+ صلاحية</button>` : ""}` : ""}</td>
  </tr>`;
}

// «طريقة الدفع» (owner 22/11): on the account, cash from the drawer, the treasury, or another money account
async function fillPaySources(inv) {
  const sel = $("#paySrc"); if (!sel) return;
  const opts = [["credit", "آجل (على حساب المورد)"], ["drawer", "نقدي من الخزينة"]];
  if (ME.permissions.includes("cash.see_expected")) {
    try {
      for (const a of await api("/api/money/accounts")) {
        if (a.kind === "drawer" || !a.is_active) continue;
        opts.push([a.kind === "treasury" ? "treasury" : a.id, a.kind === "treasury" ? "من الخزينة الرئيسية" : `${a.kind_label || ""}: ${a.name}`]);
      }
    } catch { /* the list needs the right; the drawer and the account stay */ }
  }
  const cur = inv.pay?.source || "credit";
  if (!opts.some(([v]) => v === cur)) opts.push([cur, "حساب محفوظ"]);
  sel.innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(t)}</option>`).join("");
}

const SUP_TYPE = { company: "شركة", warehouse: "مخزن" };
// UX-28 supplier search: begin
// (owner 26/11) every supplier picker is a search box: Arabic folded like the server's normalize_text (أ/إ/آ → ا,
// ى → ي, ة → ه, ؤ → و, ئ → ي, no tashkeel), English in any case, the phone (Arabic numerals too) or the same keys
// typed on the other keyboard language. An empty box lists the recent suppliers first; a stopped one comes last.
// The letters below are written as \u escapes: they are key maps, not screen text (tests/test_i18n_coverage.py).
const SP_AR = { "\u0623": "\u0627", "\u0625": "\u0627", "\u0622": "\u0627", "\u0671": "\u0627", "\u0649": "\u064a", "\u0629": "\u0647", "\u0624": "\u0648", "\u0626": "\u064a" };
const SP_EN_AR = { q: "\u0636", w: "\u0635", e: "\u062b", r: "\u0642", t: "\u0641", y: "\u063a", u: "\u0639", i: "\u0647", o: "\u062e", p: "\u062d", "[": "\u062c", "]": "\u062f",
  a: "\u0634", s: "\u0633", d: "\u064a", f: "\u0628", g: "\u0644", h: "\u0627", j: "\u062a", k: "\u0646", l: "\u0645", ";": "\u0643", "'": "\u0637", z: "\u0626", x: "\u0621", c: "\u0624",
  v: "\u0631", b: "\u0644\u0627", n: "\u0649", m: "\u0629", ",": "\u0648", ".": "\u0632", "/": "\u0638", "`": "\u0630" };
const SP_AR_EN = Object.fromEntries(Object.entries(SP_EN_AR).filter(([, v]) => v.length === 1).map(([k, v]) => [v, k]));
Object.assign(SP_AR_EN, { "\u0623": "h", "\u0625": "y", "\u0622": "n" });
const spDigits = (s) => String(s ?? "").replace(/[\u0660-\u0669]/g, (d) => "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669".indexOf(d));
const spFold = (s) => spDigits(String(s ?? "").normalize("NFKC")).replace(/[\u0610-\u061a\u064b-\u065f\u0670\u0640]/g, "")
  .replace(/[\u0623\u0625\u0622\u0671\u0649\u0629\u0624\u0626]/g, (c) => SP_AR[c]).toLowerCase().replace(/\s+/g, " ").trim();
function spOtherLayout(q) {
  const s = String(q ?? "").trim();
  const ar = /[\u0600-\u06ff]/.test(s), en = /[a-z]/i.test(s);
  if (ar && !en) return s.replace(/\u0644\u0627/g, "b").split("").map((c) => SP_AR_EN[c] ?? c).join("");
  if (en && !ar) return s.toLowerCase().split("").map((c) => SP_EN_AR[c] ?? c).join("");
  return "";
}
function supRank(list, q) {
  const recent = (a, b) => (!!a.inactive - !!b.inactive) || String(b.last_used || "").localeCompare(String(a.last_used || ""))
    || String(a.name).localeCompare(String(b.name), "ar");
  const typed = spFold(q);
  if (!typed) return [...list].sort(recent);
  const score = (s, query) => {
    const name = spFold(s.name), words = query.split(" ");
    const phone = spDigits(s.phone || "").replace(/\D/g, ""), digits = query.replace(/\D/g, "");
    if (words.every((w) => name.includes(w))) {
      if (name.startsWith(query)) return 0;
      return name.split(" ").some((n) => n.startsWith(words[0])) ? 1 : 2;
    }
    return digits.length >= 3 && digits === query.replace(/[\s-]/g, "") && phone.includes(digits) ? 3 : null;
  };
  const pass = (query) => list.map((s) => [score(s, query), s]).filter((h) => h[0] !== null);
  let hits = pass(typed);
  const alt = hits.length ? "" : spFold(spOtherLayout(q));       // nothing as typed: the same keys on the other layout
  if (alt) hits = pass(alt);
  return hits.sort((a, b) => (!!a[1].inactive - !!b[1].inactive) || a[0] - b[0] || recent(a[1], b[1])).map((h) => h[1]);
}
// UX-28 supplier search: end
// The box sits next to the <select>, which stays underneath (see-through, out of the Tab order) as the value holder:
// forms, `.value`, `selectedOptions` and change handlers work as before. Calling it again on the same select (after its
// options were refilled) only refreshes the shown name. The rows' phone and recency come from SUP_META.
let SUP_META = new Map();
const supMetaSet = (list) => { (list || []).forEach((s) => SUP_META.set(s.id, s)); };
function supPicker(sel) {
  if (!sel) return null;
  if (sel._sp) { sel._sp.sync(); return sel._sp; }
  const wrap = document.createElement("span");
  wrap.className = "sp";
  wrap.innerHTML = `<input class="spIn" type="text" autocomplete="off" spellcheck="false" lang="ar" role="combobox" aria-autocomplete="list" aria-expanded="false"><div class="spList" role="listbox" hidden></div>`;
  sel.after(wrap);
  sel.classList.add("spHide");
  sel.tabIndex = -1;
  sel.setAttribute("aria-hidden", "true");
  const inp = wrap.querySelector(".spIn"), box = wrap.querySelector(".spList");
  inp.dataset.for = sel.dataset.h || sel.id || sel.name || "";
  let rows = [], at = 0, open = false, typed = false;
  const blank = () => [...sel.options].find((o) => o.value === "");
  const entries = () => [...sel.options].filter((o) => o.value !== "").map((o) => {
    const m = SUP_META.get(o.value) || {};
    return { id: o.value, name: o.text, phone: m.phone, last_used: m.last_used, inactive: m.is_active === 0 };
  });
  const sync = () => {
    const o = sel.selectedOptions[0];
    inp.value = o && o.value !== "" ? o.text : "";
    typed = false;                // the box shows the chosen name again: nothing typed
    inp.placeholder = blank()?.text.replace(/^—\s*|\s*—$/g, "") || "اكتب اسم المورد";
    inp.disabled = sel.disabled;
  };
  const close = () => { open = false; box.hidden = true; inp.setAttribute("aria-expanded", "false"); };
  const draw = () => {
    // Codex P2: the query is what was typed since the box got the focus, never inferred from the text matching
    // the chosen name (a retyped name is a search like any other)
    const q = typed ? inp.value : "";
    const b = blank();
    let ranked = supRank(entries(), q).slice(0, 15);
    // Codex P2: with nothing typed the chosen supplier is always listed (first), even when 15 others rank above it
    if (!q.trim() && sel.value && !ranked.some((r) => r.id === sel.value)) {
      const cur = entries().find((r) => r.id === sel.value);
      if (cur) ranked = [cur, ...ranked.slice(0, 14)];
    }
    rows = [...(b && !sel.required && !q.trim() ? [{ id: "", name: b.text }] : []), ...ranked];
    if (at < 0) at = Math.max(0, rows.findIndex((r) => r.id === sel.value));
    at = Math.max(0, Math.min(at, rows.length - 1));
    box.innerHTML = rows.length ? rows.map((r, i) => `<div class="spOpt${i === at ? " on" : ""}${r.inactive ? " muted" : ""}" role="option" data-i="${i}" aria-selected="${i === at}">
      <b>${esc(r.name)}</b>${r.phone ? ` <small dir="ltr">${esc(r.phone)}</small>` : ""}${r.inactive ? " <small>· موقوف</small>" : ""}</div>`).join("")
      : `<div class="spNone muted">مفيش مورد بالاسم ده</div>`;
    box.hidden = false; open = true; inp.setAttribute("aria-expanded", "true");
    box.querySelector(".spOpt.on")?.scrollIntoView?.({ block: "nearest" });
  };
  const pick = (r) => {
    close();
    if (!r) { sync(); return; }
    if (sel.value !== r.id) { sel.value = r.id; sel.dispatchEvent(new Event("change", { bubbles: true })); }
    sync();
  };
  // review P1: the list opens on the supplier already chosen, so Enter with nothing typed keeps it
  let edited = false;          // Enter with nothing typed or moved keeps the chosen supplier, whatever is listed
  inp.addEventListener("focus", () => { inp.select(); at = -1; edited = false; typed = false; draw(); });
  inp.addEventListener("input", () => { at = 0; edited = true; typed = true; draw(); });
  inp.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) { draw(); return; }
      edited = true;
      at = (at + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % Math.max(rows.length, 1); draw();
    } else if (e.key === "Enter") {
      if (!open) return;
      e.preventDefault(); e.stopPropagation();
      if (!edited) { close(); sync(); return; }
      pick(rows[at]);
    } else if (e.key === "Escape") {
      if (open) { e.preventDefault(); e.stopPropagation(); }
      close(); sync();
    }
  });
  box.addEventListener("mousedown", (e) => { e.preventDefault(); const o = e.target.closest(".spOpt"); if (o) pick(rows[+o.dataset.i]); });
  inp.addEventListener("blur", () => { close(); sync(); });
  inp.addEventListener("change", (e) => e.stopPropagation());           // the box itself is never a saved field
  sel.addEventListener("change", sync);
  // review P1: a click on the field's caption focuses the label's select: send it to the box (the select's own
  // type-ahead would pick, and on the invoice header save, a supplier per key)
  sel.addEventListener("focus", () => inp.focus());
  sel.addEventListener("invalid", (e) => {
    e.preventDefault();
    if (sel.form && sel.form.querySelector(":invalid") !== sel) return;     // the browser points at the first one
    toast("اختر المورد", true); inp.focus();
  });
  sel._sp = { sync, input: inp };
  sync();
  return sel._sp;
}
function updatePurchaseBonus(type) {
  const hidden = type === "warehouse";
  const bonus = $("#qaBonus");
  if (bonus) {
    bonus.disabled = hidden;
    $("#qaBonusField").hidden = hidden;
    bonus.closest("[data-entry-field]").hidden = hidden;
    if (hidden) bonus.value = "0";
  }
  for (const cell of app.querySelectorAll("[data-purchase-bonus]")) cell.hidden = hidden;
}

async function fillSuppliers(selected, draft) {
  const sel = $('[data-h="supplier_id"]');
  const list = await api("/api/suppliers");
  if (!sel.isConnected) return;
  supMetaSet(list);
  sel.innerHTML = `<option value="">— اختر —</option>` + list.map((s) =>
    `<option value="${esc(s.id)}" ${s.id === selected ? "selected" : ""}>${esc(s.name)}${SUP_TYPE[s.supplier_type] ? ` (${SUP_TYPE[s.supplier_type]})` : ""}</option>`).join("");
  sel.disabled = !draft;
  supPicker(sel);
  const cur = list.find((x) => x.id === selected), box = $("#supType");
  updatePurchaseBonus(cur?.supplier_type);
  if (!box) return;
  if (!cur) { box.innerHTML = `<span class="muted">اختر المورد</span>`; return; }
  const canEdit = ME.permissions.includes("suppliers.write");
  box.innerHTML = Object.entries(SUP_TYPE).map(([v, t]) => `<button type="button" class="${cur.supplier_type === v ? "on" : ""}" data-st="${v}" ${canEdit ? "" : "disabled"}>${cur.supplier_type === v ? "✓ " : ""}${t}</button>`).join("");
  box.querySelectorAll("[data-st]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/suppliers/${cur.id}`, { method: "PATCH", body: { supplier_type: b.dataset.st } }); fillSuppliers(selected, draft); toast("تم حفظ نوع المورد"); }
    catch (err) { toast(err.message, true); }
  }));
}

async function purchaseTabs(curId) {
  const box = $("#pTabs"); if (!box) return;
  const drafts = (await api("/api/purchases?status=draft")).slice(0, 12);
  box.innerHTML = drafts.map((d) => `<a class="tab ${d.id === curId ? "on" : ""}" href="#/purchases/${esc(d.id)}">${esc(d.supplier_name || "مورد؟")}${d.invoice_no ? ` · ${esc(d.invoice_no)}` : ""}</a>`).join("")
    + `<button class="tab add" id="pNew">+ فاتورة شراء</button>`;
  $("#pNew").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    if (b.disabled) return;
    b.disabled = true;                                  // QA-29: a double click made a second, empty draft
    try { const r = await api("/api/purchases", { method: "POST", body: {} }); location.hash = `#/purchases/${r.invoice.id}`; }
    catch (err) { toast(err.message, true); }
    finally { b.disabled = false; }
  });
}

function purchaseDecimal(value) {
  const text = value.trim().replace(/^(-?)\./, (_, sign) => `${sign}0.`);
  return text === "" ? null : exactPiasters(text) ?? { invalid: value };
}

const CONVERT = {
  public_price: purchaseDecimal, unit_net_price: purchaseDecimal, line_total: purchaseDecimal,
  tax_amount: purchaseDecimal,
  // exact piasters, never a float round: 4.005 goes to the server as typed and is refused there (review P2)
  distributor_margin: (v) => (String(v).trim() === "" ? 0 : exactPiasters(v) ?? String(v)),
  discount_bp: purchaseDecimal, qty: (v) => typedWhole(v),
  bonus_qty: (v) => typedWhole(v) ?? 0, batch_no: (v) => v, expiry_date: (v) => normExpiry(v),
};

// U2-1 / U2-10: keyboard moves inside the purchase line grid. Enter = next box (the last box of a row goes to the
// next row), arrows up/down = same box in the row above/below, left/right = the box beside (RTL aware). The grid
// is redrawn after each saved change, so the box to land on is kept by line and field and focused again after it.
const PG_FIELDS = ["qty", "bonus_qty", "public_price", "discount_bp", "distributor_margin", "unit_net_price", "tax_amount", "line_total", "batch_no", "expiry_date"];
let PG_FOCUS = null, PG_SAVING = 0;
function pgFocus() {
  if (!PG_FOCUS) return;
  const el = app.querySelector(`input[data-line="${CSS.escape(PG_FOCUS.line)}"][data-field="${PG_FOCUS.field}"]`);
  PG_FOCUS = null;
  if (el && !el.disabled) { el.focus(); try { el.select(); } catch { /* not selectable */ } }
}
function purchaseCardShortcut(e) {
  return !e.repeat && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && e.key === purchaseCardKey();
}

function refreshPurchaseItem(item) {
  for (const line of CUR.lines) {
    if (line.item_id !== item.id) continue;
    line.item = item;
    const row = $(`[data-purchase-line="${CSS.escape(line.id)}"]`, app);
    if (!row) continue;
    const label = $("[data-line-item]", row);
    if (label) label.textContent = itemLabel(item);
    const info = $("[data-line-item-info]", row);
    if (info) info.textContent = purchaseItemInfo(item);
    const warning = $("[data-price-warning]", row);
    if (warning) showPurchasePriceWarning(warning, item.public_price, $('[data-field="public_price"]', row).value);
  }
  $("#qa")?.dispatchEvent(new CustomEvent("invoice-item-saved", { detail: item }));
}

function openPurchaseLineCard(row) {
  const line = CUR.lines.find((l) => l.id === row.dataset.purchaseLine);
  const invoice = CUR.invoice;
  const current = onThisScreen();
  const path = `/api/purchases/${invoice.id}/lines/${line.id}`;
  const draft = invoice.status === "draft";
  const active = document.activeElement;
  const activeInput = active.dataset.line && active.dataset.field;
  const restore = async () => {
    await waitForPurchaseSave(invoice.id);
    if (!current()) return;
    return active.isConnected ? active : activeInput
      ? $(`[data-line="${CSS.escape(active.dataset.line)}"][data-field="${activeInput}"]`, app)
      : $(`[data-purchase-card="${CSS.escape(line.id)}"]`, app);
  };
  const update = async (suffix, method, body) => {
    await waitForPurchaseSave(invoice.id);
    if (!current()) return;
    const updated = await api(path + suffix, { method, body: { ...body, version: CUR.invoice.version } });
    if (!current()) return;
    CUR = updated;
    renderInvoice();
  };
  showInvoiceItemCard(line.match_status === "suggested" ? null : line.item_id, {
    purchase: invoice.id,
    query: line.raw_name,
    newName: line.raw_name,
    onPick: draft ? (item) => update("", "PATCH", { changes: { item_id: item.id } }) : null,
    onCreate: draft ? (item, force) => update("/new-item", "POST", { item, force }) : null,
    onSaved: async (item) => {
      await waitForPurchaseSave(invoice.id);
      if (current()) refreshPurchaseItem(item);
    },
    onPriceSaved: async (item) => {
      await waitForPurchaseSave(invoice.id);
      if (current() && item?.id) refreshPurchaseItem(item);
    },
    restore,
  });
}

app.addEventListener("input", (e) => {
  const input = e.target;
  if (input.dataset.field !== "public_price" || !CUR) return;
  const warning = $("[data-price-warning]", input.parentElement);
  const line = CUR.lines.find((l) => l.id === input.dataset.line);
  if (warning) showPurchasePriceWarning(warning, line?.item?.public_price, input.value);
});

function pgTarget(el, key) {
  const rows = [...new Set([...app.querySelectorAll("input[data-line][data-field]")].map((x) => x.dataset.line))];
  const fields = app.querySelector("[data-purchase-bonus]")?.hidden
    ? PG_FIELDS.filter(field => field !== "bonus_qty") : PG_FIELDS;
  const r = rows.indexOf(el.dataset.line), c = fields.indexOf(el.dataset.field);
  if (r < 0 || c < 0) return null;
  const rtl = document.dir === "rtl";
  let [nr, nc] = [r, c];
  if (key === "Enter") { nc = c + 1; if (nc >= fields.length) { nc = 0; nr = r + 1; } }
  else if (key === "ArrowDown") nr = r + 1;
  else if (key === "ArrowUp") nr = r - 1;
  else if (key === (rtl ? "ArrowLeft" : "ArrowRight")) nc = c + 1;
  else if (key === (rtl ? "ArrowRight" : "ArrowLeft")) nc = c - 1;
  if (nr < 0 || nr >= rows.length || nc < 0 || nc >= fields.length) return null;
  return { line: rows[nr], field: fields[nc] };
}
app.addEventListener("focusin", (e) => {       // U2-2 in the grid too: typing replaces the box
  const el = e.target;
  if (CUR && el instanceof HTMLInputElement && el.dataset.field && el.dataset.line) { try { el.select(); } catch { /* not selectable */ } }
});
app.addEventListener("keydown", (e) => {
  const el = e.target;
  const row = el.closest?.("[data-purchase-line]");
  if (row && purchaseCardShortcut(e)) {
    e.preventDefault();
    openPurchaseLineCard(row);
    return;
  }
  if (!CUR || !(el instanceof HTMLInputElement) || !el.dataset.field || !el.dataset.line) return;
  if (!["Enter", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
  const side = e.key === "ArrowLeft" || e.key === "ArrowRight";
  // in a text box the side arrows move the caret until it reaches the edge
  if (side && el.type !== "number" && el.selectionStart !== (e.key === (document.dir === "rtl" ? "ArrowRight" : "ArrowLeft") ? 0 : el.value.length)) return;
  e.preventDefault();                       // never a form submit or a number spin: that was the Enter stall
  if (PG_SAVING) return;                    // one save at a time, for the arrows too (review P2)
  const to = pgTarget(el, e.key);
  if (!to) return;
  PG_FOCUS = to;
  if (el.value !== el.defaultValue) el.blur();  // the change saves, the redraw then lands on the target
  else pgFocus();
});

const purchaseSaves = new Map();
function waitForPurchaseSave(invoiceId) {
  return Promise.allSettled([...purchaseSaves].filter(([, id]) => id === invoiceId).map(([job]) => job));
}
function save(path, body, method = "PATCH", keepPicker = true) {
  const job = savePurchase(path, body, method, keepPicker);
  purchaseSaves.set(job, CUR.invoice.id);
  job.then(() => purchaseSaves.delete(job), () => purchaseSaves.delete(job));
  return job;
}

async function savePurchase(path, body, method, keepPicker) {
  const current = onThisScreen();
  PG_SAVING++;
  try {
    const updated = await api(path, { method, body: { ...body, version: CUR.invoice.version } });
    if (!current() || updated.invoice.version < CUR.invoice.version) return;
    CUR = updated;
    renderInvoice(keepPicker);
    pgFocus();
    return true;
  } catch (e) {
    if (!current()) return;
    toast(e.message, true);
    PG_FOCUS = null;                       // a failed save keeps no pending move (review P2)
    // review v2: a refused quantity stayed in the box while the stored value was the old one, and the panel then
    // said there was nothing to fix. Redraw from the stored invoice: the screen shows what is really saved.
    if (e.code === "stale_version") await viewInvoice(CUR.invoice.id);
    else renderInvoice(false);
  } finally { PG_SAVING--; if (PG_FOCUS && !CUR) PG_FOCUS = null; }
}

// (د) what a draft purchase screen remembers: where it scrolled and the text still sitting in the quick-add boxes.
// The header and the lines always come from the server, and coming back adds nothing to the invoice.
function screenPurchaseMemory(restore) {
  const picker = $("#qa");
  if (CUR.invoice.status !== "draft") { screenMemory.clear("purchases"); return; }   // an approved invoice never comes back
  if (restore) {
    picker?.qaRestore?.(restore.state?.qa);
    applyScreenScroll(restore.state?.scroll);
  }
  SCREEN_CAPTURE = () => {
    if (!CUR) return null;
    const inv = CUR.invoice;
    if (inv.status !== "draft") { screenMemory.clear("purchases"); return null; }
    const fields = {};
    QA_FIELDS.forEach((id) => { const el = $(`#${id}`); if (el) fields[id] = el.value; });
    return { kind: "purchases", hash: `#/purchases/${inv.id}`, state: {
      invoiceId: inv.id, supplier_id: inv.supplier_id || null, supplier_type: inv.supplier_type || null,
      entry_order: [...(CUR.entry_order || [])],
      // the item id is read from the picker on the screen now, not from the one this screen was drawn with:
      // after a redraw the old element still holds the item chosen before it, next to the new item's boxes (owner 06/12)
      qa: { search: $("#qaQ")?.value || "", item_id: $("#qa")?.dataset.qaItem || "", fields },
      scroll: screenScroll(),
    } };
  };
}

async function viewInvoice(id) {
  const updated = await api(`/api/purchases/${encodeURIComponent(id)}`);
  if (CUR?.invoice.id === id && updated.invoice.version < CUR.invoice.version) return;
  CUR = updated;
  const restore = screenRestoreFor("purchases", `#/purchases/${id}`);
  renderInvoice();
  screenPurchaseMemory(restore);
}

app.addEventListener("change", async (e) => {
  const t = e.target;
  if (!CUR) return;
  if ((t.dataset.field || t.dataset.h) && t.validity?.badInput) {
    toast("اكتب قيمة رقمية صحيحة", true);
    return;
  }
  const base = `/api/purchases/${CUR.invoice.id}`;
  if (t.dataset.taxmode) {
    await save(`${base}/lines/${t.dataset.taxmode}`, { changes: { tax_included: t.value === "" ? null : +t.value } });
  } else if (t.dataset.field) {
    const changes = { [t.dataset.field]: CONVERT[t.dataset.field](t.value) };
    if (t.dataset.field === "tax_amount") {
      const mode = t.closest("td").querySelector("[data-taxmode]").value;
      changes.tax_included = mode === "" ? null : +mode;
    }
    await save(`${base}/lines/${t.dataset.line}`, { changes });
  } else if (t.dataset.h) {
    const f = t.dataset.h;
    const v = ["declared_total", "extra_discount"].includes(f) ? purchaseDecimal(t.value)
      : f === "invoice_date" ? dmySent(t)                       // its own ISO, or the text so the server answers him
        : f === "pay_amount" ? (t.value.trim() === "" ? null : exactPiasters(t.value) ?? t.value) : (t.value || null);
    await save(base, { changes: { [f]: v } });
  } else if (t.dataset.pick && t.value) {
    await save(`${base}/lines/${t.dataset.pick}`, { changes: { item_id: t.value } });
  }
});

const PURCHASE_PRICE_MODES = { keep: "خلي التشغيلات الحالية بسعرها", all: "غيّر سعر كل التشغيلات الحالية", per_batch: "اختار لكل تشغيلة" };
const purchasePriceOptions = (selected) => Object.entries(PURCHASE_PRICE_MODES).map(([value, label]) =>
  `<option value="${value}" ${selected === value ? "selected" : ""}>${label}</option>`).join("");
function choosePurchasePrices(review) {
  if (!review.changes.length) return Promise.resolve({});
  const d = document.createElement("dialog");
  d.innerHTML = `<form method="dialog"><h2>سعر الرصيد الحالي</h2>
    ${review.changes.map((c, i) => {
      const item = { pack_size: c.pack_size };
      const stock = fmtStock(c.batches.reduce((n, b) => n + b.qty, 0), item);
      return `<fieldset><legend>${esc(c.name)}</legend>
        <label class="f">السعر اتغير من ${money(c.old)} لـ ${money(c.new)}: تغيّر سعر الرصيد الحالي (${esc(stock)}) للسعر الجديد؟
          <select data-price-item="${i}">${purchasePriceOptions(review.default)}</select>
        </label><div data-price-batches ${review.default === "per_batch" ? "" : "hidden"}>
          ${c.batches.map((b) => `<label class="chk"><input type="checkbox" value="${esc(b.id)}">
            ${esc(b.batch_no || (b.id ? "تشغيلة بدون رقم" : "رصيد من غير تشغيلة"))} · ${esc(b.expiry_date || "—")}
            · ${esc(fmtStock(b.qty, item))} · ${money(b.public_price ?? c.old)} ج</label>`).join("")}
        </div></fieldset>`;
    }).join("")}
    <div class="row"><button type="submit" class="btn" value="approve">تأكيد الأسعار</button>
      <button type="submit" class="btn secondary" value="cancel">رجوع</button></div></form>`;
  const fields = [...d.querySelectorAll("[data-price-item]")];
  for (const select of fields) {
    select.addEventListener("change", () => { select.closest("fieldset").querySelector("[data-price-batches]").hidden = select.value !== "per_batch"; });
  }
  app.appendChild(d);
  return new Promise((resolve) => {
    d.addEventListener("close", () => {
      const decisions = Object.fromEntries(fields.map((select, i) => [review.changes[i].item_id, {
        mode: select.value,
        batches: [...select.closest("fieldset").querySelectorAll("input:checked")].map((b) => b.value),
      }]));
      resolve(d.returnValue === "approve" ? decisions : null);
      d.remove();
    }, { once: true });
    d.showModal();
  });
}

app.addEventListener("mousedown", (e) => {
  if (e.button === 0 && e.target.closest("[data-purchase-card], [data-qa-card]") &&
      document.activeElement.matches("#qa input, table.lines input")) e.preventDefault();
});

app.addEventListener("click", async (e) => {
  const t = e.target.closest("button");
  if (!t || !CUR) return;
  const base = `/api/purchases/${CUR.invoice.id}`;
  if (t.dataset.purchaseCard) {
    openPurchaseLineCard(t.closest("[data-purchase-line]"));
  } else if (t.id === "approve") {
    const pay = CUR.invoice.pay || {}, payNow = pay.source === "credit" ? 0 : pay.amount ?? CUR.invoice.computed_total ?? 0;
    if (!confirm(["اعتماد الفاتورة؟ سيتم إضافة الكميات للمخزون وتحديث التكلفة.",
      payNow ? `هيتدفع للمورد دلوقتي ${money(payNow)} ج: ${$("#paySrc")?.selectedOptions[0]?.textContent || ""}` + (payNow < (CUR.invoice.computed_total || 0) ? "، والباقي على حسابه." : ".")
        : "الفاتورة كلها على حساب المورد (آجل)."].join("\n"))) return;
    const invoice = CUR.invoice;
    // QA-29: approved (or changed) from another tab: this screen reloads and says so, never stays «مسودة»
    const elsewhere = async () => {
      await viewInvoice(invoice.id);
      if (CUR?.invoice?.status === "approved") toast("الفاتورة دي معتمدة بالفعل (اتعتمدت من شاشة تانية)");
      else if (CUR?.invoice?.status === "cancelled") toast("أُلغيت هذه الفاتورة من شاشة أخرى: حدّث الشاشة", true);
      else toast("عُدّلت الفاتورة قبل الاعتماد: حُدّثت، راجعها ثم اعتمدها مرة أخرى", true);
    };
    t.disabled = true;
    try {
      const review = await api(`${base}/approve`);
      if (!t.isConnected || review.version !== invoice.version) {
        if (t.isConnected) await elsewhere().catch((e2) => toast(e2.message, true));
        return;
      }
      const decisions = await choosePurchasePrices(review);
      if (!decisions || !t.isConnected) return;
      const approved = await api(`${base}/approve`, { method: "POST", body: {
        version: review.version, price_token: review.token, price_decisions: decisions,
      } });
      if (!t.isConnected) return;
      CUR = approved;
      renderInvoice();
      toast("تم اعتماد الفاتورة وإضافتها للمخزون");
      purchaseLabels(CUR);
    } catch (err) {
      if (!t.isConnected) return;
      if (["not_draft", "stale_version"].includes(err.code)) { await elsewhere().catch((e2) => toast(e2.message, true)); return; }
      toast(err.message, true);
      if (err.code === "has_blocking_issues") await viewInvoice(invoice.id);
    } finally { t.disabled = false; }
  } else if (t.id === "invLabels") {
    purchaseLabels(CUR);
  } else if (t.id === "cancelInv") {
    const reason = prompt("سبب الإلغاء:");
    if (reason) await save(`${base}/cancel`, { reason }, "POST");
  } else if (t.id === "addLine") {
    const name = prompt("اسم الصنف كما في الفاتورة:");
    if (name) await save(`${base}/lines`, { line: { raw_name: name } }, "POST");
  } else if (t.dataset.confirm) {
    await save(`${base}/lines/${t.dataset.confirm}`, { changes: { confirm_fields: [t.dataset.cfield] } });
  } else if (t.dataset.del) {
    if (confirm("حذف السطر؟")) await save(`${base}/lines/${t.dataset.del}`, {}, "DELETE");
  } else if (t.dataset.split) {
    // U2-9: part of this line has another expiry -> its own lot; the quantity of the line is the sum
    const q = typedWhole(prompt("كام علبة من السطر ده صلاحيتها مختلفة؟") || "");
    if (!(Number(q) > 0)) return;
    const exp = prompt("الصلاحية التانية (مثال 1128 أو 11/2028):");
    if (!exp) return;
    const batch = prompt("التشغيلة (اختياري):") || null;
    await save(`${base}/lines/${t.dataset.split}/split`, { qty: Number(q), expiry_date: normExpiry(exp), batch_no: batch }, "POST");
  } else if (t.dataset.merge) {
    if (confirm("دمج السطرين في سطر واحد؟ الكميات والبونص بيتجمعوا.")) await save(`${base}/lines/${t.dataset.merge}/merge`, { other_line: t.dataset.mergewith }, "POST");
  } else if (t.dataset.ack) {
    const reason = prompt("اكتب سبب قبول الفرق (يُسجَّل باسمك):");
    if (reason) await save(`${base}/acknowledge`, { code: t.dataset.ack, line_id: t.dataset.ackline || null, reason }, "POST");
  }
});

// ------------------------------------------------------------------ items
const MARK = { fridge: ["mk-fridge", "❄ ثلاجة"], injection: ["mk-inj", "💉 حقن"] };
const markChip = (m) => (MARK[m] ? `<span class="chip ${MARK[m][0]}">${MARK[m][1]}</span>` : "");
let CATS = null;
async function loadCats(force = false) {
  if (!CATS || force) CATS = (await api("/api/categories")).categories;
  return CATS;
}
const canW = () => ME.permissions.includes("items.write");
const canFixPack = () => canW() && ME.permissions.includes("inventory.adjust");
// The pack question of an item saved with pack size 1 follows its dosage form, read by the server
// (`pack_question`: tablets/capsules by the strip, sachets by the sachet, any other form is one piece: no question).
const PACK_QUESTIONS = { strips: ["العلبة فيها كام شريط؟", "شريط"], sachets: ["كام كيس في العلبة؟", "كيس"] };
const packAsk = (it) => (it.pack_size === 1 && !it.is_service && PACK_QUESTIONS[it.pack_question] ? it.pack_question : null);
const PACK_REVIEW_TITLE = "مراجعة العبوات بعد النقل";
const NAME_REVIEW_TITLE = "مراجعة أسماء العملاء بعد النقل";

const FORMS = [["tab", "أقراص"], ["cap", "كبسول"], ["eff", "فوار"], ["chew", "أقراص مضغ"], ["lozenge", "استحلاب"], ["syrup", "شراب"],
  ["susp", "معلق"], ["solution", "محلول"], ["drops", "نقط"], ["eyedrops", "قطرة عين"], ["amp", "أمبول / حقن"], ["vial", "فيال"],
  ["cream", "كريم"], ["oint", "مرهم"], ["gel", "جل"], ["lotion", "لوشن"], ["shampoo", "شامبو"], ["supp", "لبوس"],
  ["sachet", "أكياس"], ["powder", "بودرة"], ["spray", "بخاخ"], ["inhaler", "بخاخ استنشاق"]];
const formName = (c) => (FORMS.find((f) => f[0] === c) || [c, c || ""])[1];

// المثيل والبديل: one panel for the cashier and the item card. onAdd(item, packs, units) adds to the sale.
async function altPanel(itemId, box, onAdd = null) {
  box.innerHTML = `<p class="muted">جارٍ البحث…</p>`;
  let r;
  try { r = await api(`/api/items/${itemId}/alternatives`); } catch (er) { box.innerHTML = ""; toast(er.message, true); return; }
  const row = (x) => {
    const can = x.stock_qty > 0 || x.is_service || x.stock_qty == null;
    return `<div class="res ${can ? "" : "out"}"><div class="grow"><b>${itemHtml(x)}</b>
      <div class="muted">${esc(x.strength_norm || "")}${x.dosage_form ? ` · ${esc(formName(x.dosage_form))}` : ""}${x.manufacturer ? ` · ${esc(x.manufacturer)}` : ""}
        ${x.stock_qty != null ? ` · <span>رصيد:</span> <b>${esc(fmtStock(x.stock_qty, x) || "0")}</b>` : ""}</div>
      <div class="row tags">${x.expiry_soon ? `<span class="badge b-warn" title="تنتهي صلاحيته خلال ${Math.round(r.soon_days / 30)} أشهر: يُباع أولًا">⚠ صلاحيته ${esc(x.next_expiry.slice(0, 7))}</span>` : ""}
        ${x.margin_bp != null ? `<span class="badge ${x.margin_bp >= 0 ? "b-ok" : "b-err"}">ربح ${pct(x.margin_bp)}%</span>` : ""}
        ${(x.groups || []).map((g) => `<span class="chip">${esc(g)}</span>`).join("")}</div></div>
      <b class="price">${money(x.public_price)} ج</b>
      ${onAdd && can ? `<button class="btn small" data-aa="${esc(x.id)}" data-k="pack">علبة</button>${x.pack_size > 1 ? `<button class="btn small secondary" data-aa="${esc(x.id)}" data-k="unit">${esc(unitName(x))}</button>` : ""}`
        : onAdd ? `<span class="badge b-err">✕ نفد</span>` : `<a class="btn small secondary" href="#/items/${esc(x.id)}">البطاقة</a>`}</div>`;
  };
  const all = [...r.similar, ...r.other_strength, ...r.alternatives];
  const sec = (title, list, empty) => `<h3 class="mt">${title} <span class="muted">(${list.length})</span></h3>${list.map(row).join("") || `<p class="muted">${empty}</p>`}`;
  box.innerHTML = `<div class="panel alts"><div class="row between"><h2>المثيل والبديل لـ ${bidi(upperEn(r.item.name_en || r.item.name_ar))}</h2>
      <button class="btn small secondary" data-aclose>✕ إغلاق</button></div>
    ${r.missing.includes("ingredient") ? `<p class="badge b-warn">⚠ المادة الفعالة غير مكتوبة في بطاقة هذا الصنف، لذلك لا يمكن العثور على المثيل. ${canW() ? `<a href="#/items/${esc(r.item.id)}/edit">أضِفها</a>` : "اطلب من المدير إضافتها."}</p>` : ""}
    ${r.missing.includes("strength") ? `<p class="badge b-warn">⚠ التركيز غير مكتوب، لذلك يُقارَن المثيل دون تركيز.</p>` : ""}
    <p class="muted"><span>الترتيب: ما له رصيد أولًا، ثم الأقرب انتهاءً للصلاحية، ثم الأغلى</span>${ME.permissions.includes("costs.read") ? "<span>، ثم الأعلى ربحًا</span>" : ""}.</p>
    ${sec("المثيل: نفس المادة والتركيز والشكل", r.similar, r.missing.includes("ingredient") ? "—" : "لا يوجد مثيل مسجل")}
    ${r.other_strength.length ? sec("نفس المادة بتركيز أو شكل آخر", r.other_strength, "") : ""}
    ${sec("البديل: من المجموعات العلاجية", r.alternatives, r.groups.length ? "لا توجد أصناف أخرى في المجموعة" : `هذا الصنف ليس في أي مجموعة علاجية.${ME.permissions.includes("items.groups") ? ` <a href="#/groups">حدد المجموعات</a>` : ""}`)}
    </div>`;
  box.querySelector("[data-aclose]").addEventListener("click", () => { box.innerHTML = ""; });
  box.querySelectorAll("[data-aa]").forEach((b) => b.addEventListener("click", () => {
    const x = all.find((y) => y.id === b.dataset.aa); onAdd(x, b.dataset.k === "pack" ? 1 : 0, b.dataset.k === "unit" ? 1 : 0);
  }));
}

// barcode labels: straight to the label printer when one is set up, else the browser page
let LABEL_CFG = null;
const labelSize = (f) => (f.label_preset.value === "custom" ? `${+f.label_w.value}x${+f.label_h.value}` : f.label_preset.value);
const labelFields = (f) => Object.fromEntries([...f.querySelectorAll("[data-lf]")].map((x) => [x.dataset.lf, x.checked]));
async function printLabels(list) {
  const q = list.map(([id, n]) => `${encodeURIComponent(id)}:${n}`).join(",");
  // QA-29: the page is asked first (check=1 prints and records nothing), so a refusal is said, not lost in the frame
  const page = async () => {
    try { await api(`/labels?items=${q}&check=1`); } catch (er) { toast(er.message, true); return; }
    printInFrame(`/labels?items=${q}`);
  };
  try { LABEL_CFG = await api("/api/settings/receipt"); } catch { LABEL_CFG = { label_lang: "browser" }; }
  const mode = LABEL_CFG.device_label_lang || LABEL_CFG.label_lang;
  if (mode === "browser" || mode === "a4") return page();
  try { const r = await api("/api/print/labels", { method: "POST", body: { items: list.map(([id, n]) => ({ id, count: n })) } }); toast(`✓ أُرسل ${r.labels} ملصق إلى الطابعة`); }
  catch (er) {
    if (er.code === "labels_in_browser") return page();
    toast(er.message, true); if (er.code === "print_failed") page();
  }
}

async function viewItems() {
  const cats = await loadCats(true);
  app.innerHTML = `
  <section class="panel">
    <div class="row between"><h1>الأصناف</h1>
      <div class="row">${canW() ? `<a class="btn" href="#/items/new">+ صنف جديد</a><a class="btn secondary" href="#/categories">الأقسام</a>` : ""}${ME.permissions.includes("settings.manage") ? `<a class="btn secondary" href="#/dispensing-notes">ملاحظات الصرف</a>` : ""}${ME.permissions.includes("items.price") ? `<a class="btn secondary" href="#/item-health">فحص بيانات الأصناف</a>` : ""}
      ${ME.role === "owner" ? `<a class="btn secondary" href="#/pack-review">${PACK_REVIEW_TITLE}</a>` : ""}
      <a class="btn secondary" href="#/groups">المجموعات العلاجية (البدائل)</a>
      <details class="cols"><summary class="btn secondary">المزيد ▾</summary><div class="menu">
        <a class="btn secondary" href="/api/export/items.xlsx">تصدير كل الأصناف Excel</a>
        <span class="muted small">بياخد وقت مع كتالوج كبير (ممكن دقيقة)، والبيع شغال عادي في الوقت ده.</span></div></details></div></div>
    <div class="row"><label class="f grow">بحث بالاسم (عربي أو إنجليزي) أو الكود أو الباركود
      <input id="q" lang="en" placeholder="مثال: panadol أو بنادول أو asp%cid أو 622..." autocomplete="off"></label>
      <label class="f">القسم <select id="qCat"><option value="">كل الأقسام</option><option value="none">بدون قسم</option>
        ${cats.filter((c) => c.is_active).map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${c.items})</option>`).join("")}</select></label></div>
    <p class="muted small">للبحث بالقسم اكتب # وبعدها اسم القسم، مثال: <bdi data-raw>#تلاجة</bdi> أو <bdi data-raw>#برطمان</bdi></p>
    <p class="muted small">الأكواد الخضراء: أصناف مستخدمة (لها رصيد أو حركة بيع أو شراء). الأكواد الرمادية: أصناف لم تُستخدم بعد.</p>
  </section>
  <section class="panel"><div id="itemsHint"></div>
    ${canW() ? `<div class="row bulk" id="bulk" hidden><b id="bulkN"></b> <select id="bulkCat"><option value="">— اختر قسمًا —</option>
      ${cats.filter((c) => c.is_active).map((c) => `<option value="${esc(c.id)}">${esc(c.name)}${c.no_return ? " (لا يُقبل إرجاعه)" : ""}</option>`).join("")}<option value="none">أزِلها من أي قسم</option></select>
      <button class="btn small" id="bulkGo">انقلها إلى القسم</button> <button class="btn small secondary" id="bulkLabels">اطبع ملصقًا لكل صنف</button>
      <button class="btn small secondary" data-flag="rx_required">📋 ضع علامة "بوصفة طبية فقط"</button> <button class="btn small secondary" data-flag="misuse_risk">⚠ ضع علامة "يُساء استخدامه"</button>
      <button class="btn small secondary" data-flag="quick_pin">📌 ثبّتها في البيع السريع</button> <button class="btn small secondary" data-flag="quick_pin" data-off="1">أزِلها من البيع السريع</button></div>` : ""}
    <div class="row end" id="itColsBox"></div>
    <div class="tablewrap"><table id="itTable">
    <thead><tr>${canW() ? `<th data-c="sel"><input type="checkbox" id="selAll" aria-label="اختر الكل"></th>` : ""}<th data-c="name">الاسم</th><th data-c="category">القسم</th><th data-c="pack">العبوة</th><th data-c="price">سعر الجمهور</th><th data-c="stock">الرصيد</th><th data-c="code">الكود</th></tr></thead>
    <tbody id="itemsBody"></tbody></table></div></section>`;
  let rows = [];
  const sel = new Set();
  $("#itColsBox").innerHTML = colTools($("#itTable"), "items"); wireCols($("#itColsBox"), $("#itTable"), "items");
  const bulkUi = () => { if (!$("#bulk")) return; $("#bulk").hidden = !sel.size; $("#bulkN").textContent = `${sel.size} صنف مختار`; };
  let request = 0;   // only the latest search draws: a slower answer to an older word came in last (review g7)
  const load = async () => {
    const n = ++request, cat = $("#qCat").value;
    const r = await api(`/api/items?q=${encodeURIComponent($("#q").value)}&limit=100&meta=1${cat ? `&category=${encodeURIComponent(cat)}` : ""}`);
    if (n !== request) return;
    rows = r.items; sel.clear(); bulkUi();
    $("#itemsHint").innerHTML = hintHtml(r.hint);
    $("#itemsBody").innerHTML = rows.map((it, i) => `<tr class="clickable" data-i="${i}">
      ${canW() ? `<td><input type="checkbox" data-sel="${i}" aria-label="اختر"></td>` : ""}
      <td>${itemHtml(it)}${it.shortage_at ? ` <span class="badge b-warn">⚠ في النواقص</span>` : ""}</td>
      <td>${esc(it.category || "—")} ${markChip(it.mark)}${it.no_return ? ` <span class="chip mk-nr">لا يُقبل إرجاعه</span>` : ""}</td>
      <td>${it.pack_size} ${esc(unitName(it))}</td><td>${money(it.public_price)}</td>
      <td><b>${esc(fmtStock(it.on_hand_qty ?? it.stock_qty, it)) || "0"}</b>${it.expired_qty > 0 ? ` <span class="badge b-err" title="رصيد موجود لكنه منتهي الصلاحية: مش بيت باع ولا بيتحسب في المتاح للبيع">${PREFS.emoji === "on" ? "✕ " : ""}منها ${esc(fmtStock(it.expired_qty, it))} منتهية</span>` : ""}${it.min_stock && it.stock_qty != null && it.stock_qty <= it.min_stock ? ` <span class="badge b-warn">⚠ تحت حد الطلب</span>` : ""}</td>
      <td>${codeCell(it)}</td></tr>`).join("") || `<tr><td colspan="7" class="muted">لا توجد نتائج</td></tr>`;
    applyCols($("#itTable"), "items");
    $("#itemsBody").querySelectorAll("tr.clickable").forEach((tr) => tr.addEventListener("click", (e) => {
      if (e.target.matches("input[type=checkbox]")) return;
      location.hash = `#/items/${rows[+tr.dataset.i].id}`;
    }));
    $("#itemsBody").querySelectorAll("[data-sel]").forEach((cb) => cb.addEventListener("change", () => {
      const id = rows[+cb.dataset.sel].id; cb.checked ? sel.add(id) : sel.delete(id); bulkUi();
    }));
  };
  $("#selAll")?.addEventListener("change", (e) => {
    document.querySelectorAll("[data-sel]").forEach((cb) => { cb.checked = e.target.checked; const id = rows[+cb.dataset.sel].id; cb.checked ? sel.add(id) : sel.delete(id); });
    bulkUi();
  });
  $("#bulkLabels")?.addEventListener("click", () => printLabels([...sel].map((x) => [x, 1])));
  document.querySelectorAll("[data-flag]").forEach((b) => b.addEventListener("click", async () => {
    if (!sel.size) return toast("اختر الأصناف أولًا", true);
    try { const r = await api("/api/items/flags", { method: "POST", body: { item_ids: [...sel], [b.dataset.flag]: !b.dataset.off } }); toast(`✓ تم تعديل ${r.updated} صنف`); load(); }
    catch (err) { toast(err.message, true); }
  }));
  $("#bulkGo")?.addEventListener("click", async () => {
    const v = $("#bulkCat").value; if (!v) return toast("اختر القسم", true);
    try { const r = await api("/api/categories/assign", { method: "POST", body: { item_ids: [...sel], category_id: v === "none" ? null : v } });
      toast(`تم نقل ${r.updated} صنف`); load(); }
    catch (err) { toast(err.message, true); }
  });
  let t;
  $("#q").addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 250); });
  $("#qCat").addEventListener("change", load);
  load();
}

// ------------------------------------------------------------------ one field for the public price
// Owner 06/12/2026 (item 20): the public price changes from the item card, from the sale screen and from the purchase
// screen with one field and one save. The question the purchase invoice asks about the stock already on the shelf
// comes with it, and «كل الرصيد» is what he expects, so it is the default. The permission (items.price) and the audit
// are the server's; no price rule (discount, margin, minimum) is touched here.
// review 06/12/2026 on v7: the same three choices, in the same words, as the purchase dialog
// (PURCHASE_PRICE_MODES), with «all stock» first because it is the owner's default
const QP_MODES = { all: PURCHASE_PRICE_MODES.all, keep: PURCHASE_PRICE_MODES.keep,
                   per_batch: PURCHASE_PRICE_MODES.per_batch };
// review 06/12/2026 on v5: the card shows this branch's batches, but a repricing covers every branch, so the
// question lists what a repricing would touch (c.reprice_stock).
// review 07/12/2026 on v9: no fallback to this branch's batches. While the owner's switch is off the card carries no
// reprice_stock, and the fallback made the screen ask a question the server then dropped: the till kept selling at
// the old price while the card said the new one. The card always carries the list while the switch is on (an empty
// list hides the block), and while it is off nothing asks.
const qpStock = (c) => (c.reprice_stock || []).map((b) => ({ batch_id: b.id || null, batch_no: b.batch_no,
  expiry_date: b.expiry_date, qty: b.qty, public_price: b.public_price }));
// A price saved from the item form or from the procurement price box asks the same question the inline block asks,
// so no screen reprices the stock without being asked and told (review of the first version, 06/12).
function askStockPrice(itemId, newPrice) {
  return api(`/api/items/${encodeURIComponent(itemId)}/card`).then((c) => {
    const stock = qpStock(c);
    if (!stock.length || c.public_price === newPrice) return undefined;
    const pack = { pack_size: c.pack_size };
    const d = document.createElement("dialog");
    d.innerHTML = `<form method="dialog"><h2>سعر الرصيد الحالي</h2>
      <p>السعر اتغير من ${money(c.public_price)} لـ ${money(newPrice)}: الرصيد الموجود (${esc(fmtStock(stock.reduce((n, b) => n + b.qty, 0), c))}) هيتسعّر إزاي؟</p>
      ${newPrice === 0 ? `<p class="err">السعر صفر: الرصيد كله هيتباع بصفر لحد ما تحدد له سعر.</p>` : ""}
      <label class="f"><select data-sp-mode>${Object.entries(QP_MODES).map(([k, t]) => `<option value="${k}">${t}</option>`).join("")}</select></label>
      <div data-sp-batches hidden>${stock.map((b) => `<label class="chk"><input type="checkbox" value="${esc(b.batch_id || "")}">
        ${esc(b.batch_no || (b.batch_id ? "تشغيلة بدون رقم" : "رصيد من غير تشغيلة"))} · ${esc(b.expiry_date || "—")}
        · ${esc(fmtStock(b.qty, pack))} · ${money((b.batch_id ? b.public_price : c.untracked_public_price) ?? c.public_price)} <bdi>←</bdi> ${money(newPrice)} ج</label>`).join("")}</div>
      <div class="row"><button class="btn" value="save">حفظ السعر</button>
        <button class="btn secondary" value="cancel">رجوع</button></div></form>`;
    const mode = $("[data-sp-mode]", d), box = $("[data-sp-batches]", d);
    mode.addEventListener("change", () => { box.hidden = mode.value !== "per_batch"; });
    app.appendChild(d);
    return new Promise((resolve) => {
      d.addEventListener("close", () => {
        const chosen = [...box.querySelectorAll("input:checked")].map((x) => x.value);
        resolve(d.returnValue === "save" ? { mode: mode.value, batches: mode.value === "per_batch" ? chosen : [] } : null);
        d.remove();
      }, { once: true });
      d.showModal();
    });
  });
}

function quickPriceHtml(c) {
  if (c.is_service || !canW() || !ME.permissions.includes("items.price")) return "";
  const last = c.last_reprice;
  return `<form class="row qprice" data-qprice novalidate>
    <label class="f">سعر الجمهور للعبوة (ج)<input name="qp" type="number" step="0.01" min="0" autocomplete="off" value="${c.public_price != null ? moneyInput(c.public_price) : ""}"></label>
    <button class="btn" data-qp-save>حفظ السعر</button>
    <div class="grow" data-qp-stock hidden></div><span class="muted" data-qp-msg role="status"></span>
    ${last ? `<span class="muted small">آخر تعديل غيّر سعر ${last.count} تشغيلة <button type="button" class="btn small secondary" data-qp-undo="${esc(last.reprice_id)}">رجوع</button></span>` : ""}</form>`;
}
function mountQuickPrice(root, c, after) {
  const form = $("[data-qprice]", root);
  if (!form) return;
  const stock = qpStock(c), box = $("[data-qp-stock]", form), msg = $("[data-qp-msg]", form), save = $("[data-qp-save]", form);
  const say = (m, err) => { msg.textContent = m; msg.className = err ? "err" : "muted"; };
  const drawStock = () => {
    const target = exactPiasters(form.qp.value);
    if (!stock.length || target == null || target === c.public_price) { box.hidden = true; box.innerHTML = ""; return; }
    // review 06/12/2026 on v7: a batch row shows where its price goes («69 ← 75»), not the price it sells at now,
    // and the rows follow the field: the chosen mode and the ticks survive a redraw.
    const mode = $("[data-qp-mode]", box)?.value || "all";
    const keep = new Set([...box.querySelectorAll("input:checked")].map((x) => x.value));
    box.hidden = false;
    box.innerHTML = `<label class="f">الرصيد الحالي (${esc(fmtStock(stock.reduce((n, b) => n + b.qty, 0), c))})
        <select data-qp-mode>${Object.entries(QP_MODES).map(([k, t]) => `<option value="${k}" ${k === mode ? "selected" : ""}>${t}</option>`).join("")}</select></label>
      <div data-qp-batches ${mode === "per_batch" ? "" : "hidden"}>${stock.map((b) => `<label class="chk"><input type="checkbox" value="${esc(b.batch_id || "")}" ${keep.has(b.batch_id || "") ? "checked" : ""}>
        ${esc(b.batch_no || (b.batch_id ? "تشغيلة بدون رقم" : "رصيد من غير تشغيلة"))} · ${esc(b.expiry_date || "—")}
        · ${esc(fmtStock(b.qty, c))} · ${money((b.batch_id ? b.public_price : c.untracked_public_price) ?? c.public_price)} <bdi>←</bdi> ${money(target)} ج</label>`).join("")}</div>`;
    $("[data-qp-mode]", box).addEventListener("change", (e) => { $("[data-qp-batches]", box).hidden = e.target.value !== "per_batch"; });
  };
  form.qp.addEventListener("input", drawStock);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (save.disabled) return;
    const text = form.qp.value.trim(), price = exactPiasters(text);
    if (text === "" || price == null || price < 0) { say("اكتب السعر رقم بقرشين بالكتير", true); return; }
    if (price === c.public_price) { say("ده نفس السعر الحالي"); return; }
    if (price === 0 && stock.length && !confirm(`السعر صفر: الرصيد الحالي (${stock.length} تشغيلة) هيتسعّر صفر، والصنف هيتباع بصفر لحد ما تحدد له سعر. تكمل؟`)) return;
    const body = { public_price: price };
    if (stock.length) {
      const mode = $("[data-qp-mode]", box)?.value || "all";
      body.stock_price = { mode, batches: mode === "per_batch" ? [...box.querySelectorAll("input:checked")].map((x) => x.value) : [] };
    }
    save.disabled = true;
    try {
      const saved = await api(`/api/items/${encodeURIComponent(c.id)}`, { method: "PATCH", body });
      const n = (saved.stock_reprice?.changed || []).filter((x) => !x.pinned).length;   // pins are not repriced
      if (saved.warning) { say(saved.warning, true); toast(saved.warning, "warn", 8000); }   // a zero price is told, not silent
      else toast(n ? `اتحفظ السعر · اتغيّر سعر ${n} تشغيلة` : "اتحفظ السعر");
      await after?.(saved);
    } catch (err) { say(err.message, true); }
    finally { save.disabled = false; }
  });
  $("[data-qp-undo]", form)?.addEventListener("click", async (e) => {
    const b = e.currentTarget; b.disabled = true;
    try {
      const r = await api(`/api/items/${encodeURIComponent(c.id)}/price-revert`, { method: "POST", body: { reprice_id: b.dataset.qpUndo } });
      // review 06/12/2026 on v7: the card may have been priced again from another path since; the batches came
      // back but the card did not, and the person has to be told instead of hearing that everything is back.
      const said = r.skipped?.length ? `رجّعنا ${r.restored.length} تشغيلة، و${r.skipped.length} اتغير سعرها بعد كده فاتسابت`
                                     : `رجّعنا السعر القديم لـ ${r.restored.length} تشغيلة`;
      toast(r.card_changed_since ? `${said} · سعر الجمهور اتغير بعده من مسار تاني فمش رجع — راجعه` : said,
            r.card_changed_since ? "warn" : false, r.card_changed_since ? 9000 : 0);
      await after?.(null);
    } catch (err) { say(err.message, true); b.disabled = false; }
  });
}

// ------------------------------------------------------------------ item card
const packs = (q, it) => (it.pack_size > 1 ? fmtStock(q, it) : `${q} ${esc(unitName(it))}`);
async function viewItem(id) {
  if (id === "new") return viewItemEdit(null);
  const c = await api(`/api/items/${id}/card`), cats = await loadCats();
  const low = c.min_stock && c.stock_qty != null && c.stock_qty <= c.min_stock;
  const maxM = Math.max(1, ...c.monthly.map((m) => m.qty));
  const today = isoDay(new Date()), soon = isoDay(new Date(Date.now() + 90 * 864e5));
  const expCls = (d) => (!d ? "b-plain" : d < today ? "b-err" : d < soon ? "b-warn" : "b-ok");
  app.innerHTML = `
  <section class="panel"><div class="row between">
    <div><a href="#/items">الأصناف</a>
      <h1 class="ltr-name">${esc(c.name_en || c.name_ar)}</h1>
      ${c.name_en && c.name_ar ? `<p class="muted">${esc(c.name_ar)}</p>` : ""}
      <div class="row tags">${c.category ? `<span class="chip">${esc(c.category)}</span>` : `<span class="chip">بدون قسم</span>`}${markChip(c.mark)}${c.is_service ? `<span class="badge b-info">🛎 خدمة</span>` : ""}${c.hidden ? `<span class="badge b-warn">🔒 مخفي</span>` : ""}${c.hide_on_receipt ? `<span class="badge">🙈 لا يظهر في الإيصال</span>` : ""}${c.rx_required ? `<span class="badge b-err">📋 بوصفة طبية فقط</span>` : ""}${c.misuse_risk ? `<span class="badge b-warn">⚠ يُساء استخدامه</span>` : ""}${c.sale_note ? `<span class="badge b-info">📝 ${esc(c.sale_note)}</span>` : ""}
        ${c.no_return ? `<span class="chip mk-nr">✕ لا يُقبل إرجاعه ولا استبداله</span>` : ""}
        ${c.manufacturer ? `<span class="chip">${esc(c.manufacturer)}</span>` : ""}${c.code ? `<span class="chip">كود ${esc(c.code)}</span>` : ""}
        ${c.active_ingredient ? `<span class="chip"><bdi dir="ltr">${esc(c.active_ingredient)}</bdi></span>` : ""}${c.strength_norm || c.dosage_form ? `<span class="chip"><bdi dir="ltr">${esc(c.strength_norm || "")}</bdi> ${esc(formName(c.dosage_form))}</span>` : ""}${c.quick_pin ? `<span class="chip">📌 بيع سريع</span>` : ""}
        ${c.shortage_at ? `<span class="badge b-warn">⚠ مسجل ناقصًا منذ ${esc(c.shortage_at)}${c.shortage_by_name ? ` — ${esc(c.shortage_by_name)}` : ""}</span>` : ""}</div></div>
    ${canW() ? `<div class="row"><a class="btn" href="#/items/${esc(id)}/edit">تعديل</a>
      <span class="row"><input id="lbN" type="number" min="1" max="500" value="1" class="narrow" title="عدد الملصقات"><button class="btn secondary" id="lbGo">اطبع ملصق باركود</button></span>
      <button class="btn secondary" id="shortBtn">${c.shortage_at ? "إزالة علامة النقص" : "سجّله ناقصًا"}</button></div>` : ""}
  </div></section>
  <div class="totals">
    <div>الرصيد<b>${c.on_hand_qty != null ? esc(packs(c.on_hand_qty, c)) || "0" : c.stock_qty != null ? esc(packs(c.stock_qty, c)) || "0" : "—"}</b>
      ${c.expired_qty > 0 ? `<span class="badge b-err">منها ${esc(packs(c.expired_qty, c))} منتهية — للبيع ${esc(packs(c.stock_qty, c)) || "0"}</span>` : ""}
      ${low ? `<span class="badge b-warn">⚠ تحت حد الطلب (${esc(packs(c.min_stock, c))})</span>` : c.min_stock ? `<span class="muted">حد الطلب ${esc(packs(c.min_stock, c))}</span>` : `<span class="muted">لا يوجد حد طلب</span>`}</div>
    ${c.hospital_qty ? `<div>مخزن مستشفى الحكمة<b>${esc(packs(c.hospital_qty, c)) || "0"}</b><span class="muted">مش من رصيد الصيدلية</span></div>` : ""}
    <div>سعر الجمهور<b>${money(c.public_price)} ج</b>${c.pack_size > 1 && c.public_price ? `<span class="muted">${esc(unitName(c))}: ${money(Math.round(c.public_price / c.pack_size))} ج</span>` : ""}</div>
    ${c.avg_cost_pack != null ? `<div>متوسط التكلفة<b>${money(c.avg_cost_pack)} ج</b><span class="badge ${c.margin_pct >= 0 ? "b-ok" : "b-err"}">ربح ${c.margin_pct}%</span></div>` : ""}
    <div>المكان<b>${esc(c.location || "—")}</b></div>
  </div>
  ${quickPriceHtml(c) ? `<section class="panel">${quickPriceHtml(c)}</section>` : ""}
  <div class="grid2 mt">
    <section class="panel"><h2>الوحدات والبيع</h2>
      <div class="totals"><div>العبوة<b>${esc(c.pack_unit_name === "pack" ? "علبة" : c.pack_unit_name)}</b></div>
        <div>تُباع بـ<b>${esc(unitName(c))}</b></div><div>العبوة تحتوي على<b>${c.pack_size} ${esc(unitName(c))}</b></div>
        <div>الحد الأقصى<b>${c.max_stock ? esc(packs(c.max_stock, c)) : "—"}</b></div></div>
      ${packAsk(c) && canFixPack() ? `<button type="button" class="btn secondary" id="cardPackFix">${PACK_QUESTIONS[packAsk(c)][0]}</button>` : ""}
      <h2 class="mt">الباركود والكود الدولي</h2>
      <ul class="plain">${c.barcodes.map((b) => `<li><bdi dir="ltr">${esc(b.code)}</bdi> ${b.gtin ? `<span class="badge b-ok">✓ دولي</span>` : ""}</li>`).join("") || `<li class="muted">لا يوجد باركود</li>`}</ul>
      <h2 class="mt">البيع آخر 12 شهر</h2>
      <div class="bars" role="img" aria-label="البيع الشهري">${c.monthly.map((m) => `<div title="${esc(m.month)}: ${m.qty}"><span class="${m.source === "import" ? "imp" : ""}" data-h="${Math.round((m.qty / maxM) * 100)}"></span><small>${esc(m.month.slice(5))}</small></div>`).join("")}</div>
      <p class="muted">${c.monthly.some((m) => m.source === "import") ? "الأعمدة الفاتحة من مبيعات البرنامج القديم." : ""} الأرقام بالـ ${esc(unitName(c))}.</p>
    </section>
    <section class="panel"><h2>التشغيلات والصلاحية</h2>
      ${c.batches ? `<table><thead><tr><th>الصلاحية</th><th>التشغيلة</th><th>الكمية</th><th>السعر</th><th>وردت من</th></tr></thead><tbody>
        ${c.batches.map((b) => `<tr><td><span class="badge ${expCls(b.expiry_date)}">${b.expiry_date && b.expiry_date < today ? "✕ " : b.expiry_date && b.expiry_date < soon ? "⚠ " : ""}${esc(b.expiry_date ? b.expiry_date.slice(0, 7) : "غير مسجلة")}</span></td>
          <td>${esc(b.batch_no || "—")}</td><td>${esc(packs(b.qty, c))}</td><td>${b.public_price != null ? money(b.public_price) : money(c.public_price)}</td><td>${esc(b.supplier || "—")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">لا يوجد رصيد</td></tr>`}</tbody></table>
        <p class="badge b-info mt">ℹ كل تشغيلة بسعرها: إذا زاد السعر، يُباع القديم بسعره حتى ينفد.</p>` : ""}
      ${c.suppliers ? `<h2 class="mt">الموردون وآخر أسعار الشراء</h2><table><thead><tr><th>المورد</th><th>آخر مرة</th><th>الخصم</th><th>سعر الشراء</th></tr></thead><tbody>
        ${c.suppliers.map((sp, i) => `<tr${i === 0 && c.suppliers.length > 1 ? ` class="best"` : ""}><td>${esc(sp.supplier)}${i === 0 && c.suppliers.length > 1 ? ` <span class="badge b-ok">✓ الأرخص</span>` : ""}</td>
          <td>${esc(sp.last_date || "")}</td><td>${sp.discount_bp != null ? pct(sp.discount_bp) + "%" : "—"}</td><td>${money(sp.unit_net_price)}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">لا يوجد شراء مسجل بعد</td></tr>`}</tbody></table>` : ""}
      ${c.price_history?.length ? `<h2 class="mt">آخر تغييرات السعر</h2><ul class="plain">${c.price_history.map((h) => `<li>${esc(dayOf(h.observed_at))}: ${h.previous_price != null ? `${money(h.previous_price)} <bdi>←</bdi> ` : ""}<b>${money(h.public_price)}</b> <span class="muted">${h.source === "manual" ? "يدوي" : h.source === "purchase_invoice" ? "من فاتورة شراء" : h.source === "revert" ? "رجوع" : "استيراد"}</span></li>`).join("")}</ul>` : ""}
    </section></div>
  ${c.is_service ? "" : `<div id="altBox"></div>`}
  ${ME.permissions.includes("inventory.adjust") && c.batches ? `<section class="panel" id="adjBox"><h2>تسوية الرصيد (تصفير، تالف، منتهي، مفقود…)</h2>
    <form id="adjForm" class="row"><label class="f">التشغيلة <select name="b"><option value="">كل التشغيلات (الأقرب صلاحية الأول)</option>${c.batches.filter((b) => b.qty > 0).map((b) => `<option value="${esc(b.batch_id || "")}">${esc(b.batch_no || "بدون تشغيلة")} — ${esc((b.expiry_date || "").slice(0, 7))} — ${esc(packs(b.qty, c))}</option>`).join("")}</select></label>
      <label class="f">العملية <select name="mode"><option value="out">نقص كمية</option><option value="zero">تصفير</option><option value="in">زيادة كمية</option></select></label>
      <label class="f">الكمية (وحدة) <input name="q" type="number" min="1" step="1" class="narrow"></label>
      <label class="f">السبب <select name="why"></select></label><label class="f grow">ملاحظة <input name="note"></label>
      <button class="btn small">سجّل</button>${ME.permissions.includes("purchases.approve") ? ` <a class="btn small secondary" href="#/supplier-returns/new?item=${esc(id)}">مرتجع للمورد</a>` : ""}</form>
    <p class="muted">يُسجَّل المنتهي والتالف "إعدام". تُسجَّل كل تسوية بسببها واسمك، وتظهر في تقرير خسائر المخزون.</p></section>` : ""}
  ${ME.permissions.includes("inventory.read") ? `<section class="panel" id="mvRep"><div class="row between"><h2>حركة الصنف لفترة</h2>${reportTools("mv")}</div>${rangeBar("mvRange")}
    <div class="row noprint"><label class="f grow">نوع الحركة <select id="mvTypeSel"><option value="">كل الأنواع</option></select></label>
      <label class="f grow">الفرع <select id="mvScopeSel"><option value="all">كل الفروع</option><option value="branch">الفرع الحالي</option></select></label></div>
    <div id="mvBox"></div><div id="mvEs"></div></section>` : ""}`;
  document.querySelectorAll(".bars [data-h]").forEach((el) => { el.style.height = `${el.dataset.h}%`; });
  if ($("#altBox")) altPanel(id, $("#altBox"));
  if ($("#adjForm")) {
    const f = $("#adjForm"), R = await stockReasons();
    const sync = () => { const up = f.mode.value === "in"; f.why.innerHTML = reasonOpts(R.adjust, up ? "found" : "expired", up); f.q.disabled = f.mode.value === "zero"; };
    f.mode.addEventListener("change", sync); sync();
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = { batch_id: f.b.value || null, reason: f.why.value, note: f.note.value || null };
      if (f.mode.value === "zero") body.set_to = 0; else body.qty_delta = (f.mode.value === "in" ? 1 : -1) * (+f.q.value || 0);
      if (!confirmInline(f.querySelector("button"))) return;
      // Codex audit 10/12/2026 S2: the button is out of reach while the answer is on its way, so a second press
      // cannot send the same adjustment again (the key above covers the network retry, this covers the finger)
      await withBusy(f.querySelector("button"), async () => {
        try { const r = await api(`/api/items/${id}/adjust`, { method: "POST", body }); toast(`✓ أصبح الرصيد ${r.after} وحدة`); viewItem(id); }
        catch (err) { toast(err.message, true); }
      });
    });
  }
  $("#cardPackFix")?.addEventListener("click", async (e) => {
    const button = e.currentTarget;
    if (await withBusy(button, () => packFix(id, null, packAsk(c))) && button.isConnected) {
      await viewItem(id);
      estockPanel("item", id);
    }
  });
  if ($("#mvRep")) {
    let mv = null, mvType = "", mvScope = "", lastFrom = null, lastTo = null;
    const q = (n) => `${n < 0 ? "−" : ""}${fmtStock(Math.abs(n), { pack_size: c.pack_size, base_unit_name: c.base_unit_name }) || 0}`;
    const expTxt = (r) => (!r.expiry_date ? "" : r.expiry_precision === "month" ? r.expiry_date.slice(0, 7) : r.expiry_date);
    const drawMoves = () => {
      $("#mvBox").innerHTML = `<div class="totals"><div>الرصيد أول المدة<b>${esc(q(mv.opening))}</b></div>
        ${mv.totals.map((x) => `<div>${esc(x.label)}<b>${x.qty < 0 ? "" : "+ "}${esc(q(x.qty))}</b></div>`).join("")}
        <div>الرصيد آخر المدة<b>${esc(q(mv.closing))}</b></div></div>
        <div class="tablewrap mt"><table><thead><tr><th>اليوم والوقت</th><th>الحركة</th><th>رقم الفاتورة</th><th>البيان</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>الرصيد قبل</th><th>الرصيد بعد</th><th>بواسطة</th></tr></thead><tbody>
        ${mv.rows.map((r) => `<tr><td>${esc(dayOf(r.created_at))} ${hhmm(r.created_at)}</td><td>${esc(r.label)}${r.store === "hospital" ? ` <span class="badge b-info">مخزن المستشفى</span>` : ""}</td>
          <td>${r.doc_no ? `<bdi dir="ltr">${esc(r.doc_no)}</bdi>` : `<span class="muted">—</span>`}</td><td>${esc(r.statement || "")}</td>
          <td>${esc(r.batch_no || "")}</td><td>${expTxt(r) ? `<bdi dir="ltr">${esc(expTxt(r))}</bdi>` : ""}</td>
          <td>${r.qty_delta > 0 ? "+" : ""}${esc(q(r.qty_delta))}</td><td>${esc(q(r.balance_before))}</td><td>${esc(q(r.balance))}</td><td>${esc(r.by_name || "")}</td></tr>`).join("")
          || `<tr><td colspan="10" class="muted">لا توجد حركة في هذه الفترة</td></tr>`}</tbody></table></div>
        <p class="mt"><b>رصيد الصنف لحد <bdi dir="ltr">${esc(dmyDay(mv.to))}</bdi>: ${esc(q(mv.closing))}</b></p>
        ${mv.hospital && (mv.hospital.rows || mv.hospital.closing) ? `<p class="mt"><b>مخزن المستشفى: ${esc(q(mv.hospital.closing))}</b><span class="muted"> رصيد مخزن مستشفى الحكمة آخر المدة لوحده، ومش داخل في رصيد الصيدلية فوق. الحركات المعلمة «مخزن المستشفى» ليها رصيدها لوحدها.</span></p>` : ""}
        ${mv.scope === "all" && mv.branches > 1 ? `<p class="muted">التقرير ده بيجمع كل الفروع، والكارت فوق للفرع الحالي. اختار «الفرع الحالي» عشان الأرقام تطابق الكارت.</p>` : ""}
        ${mv.filter ? `<p class="muted">الفلتر بيخفي صفوف بس: الرصيد قبل وبعد محسوبين على كل حركات الفترة.</p>` : ""}`;
    };
    const fillTypes = () => {
      const sel = $("#mvTypeSel");
      if (!sel) return;
      sel.innerHTML = `<option value="">كل الأنواع</option>` + mv.types.map((t) => `<option value="${esc(t.type)}">${esc(t.label)} (${t.count})</option>`).join("");
      sel.value = mv.filter || "";
    };
    // manager 08/12/2026 (review P2 on #704): the card above counts this branch's stock; «الفرع الحالي» reads the
    // report the same way. «كل الفروع» is what the report always showed, so it stays the one the screen opens on.
    const fillScope = () => {
      const sel = $("#mvScopeSel");
      if (!sel) return;
      sel.innerHTML = `<option value="all">كل الفروع</option><option value="branch">الفرع الحالي${mv.branch_name ? ` — ${esc(mv.branch_name)}` : ""}</option>`;
      sel.value = mv.scope || "all";
    };
    // E-Stock's old movements: read only, never mixed into the balances above (owner request و)
    const drawEstock = async () => {
      const box = $("#mvEs");
      if (!box) return;
      box.innerHTML = "";
      if (!(await estockOn()) || !ME.permissions.includes("items.read")) return;
      const kinds = mvType === "sale" ? ["sale"] : mvType === "sale_return" ? ["sale_return"]
        : mvType === "purchase" ? ["purchase"] : ["sale", "sale_return", "purchase"];
      // Codex P2: the newest 500 is cut inside the archive, so the period and the kind must go to the server;
      // filtering a window that was already cut hides an old movement that matches.
      const kindQ = kinds.length === 1 ? `&kind=${kinds[0]}` : "";
      let rows = [];
      try { rows = (await api(`/api/estock/items/${encodeURIComponent(id)}/history?from=${lastFrom}&to=${lastTo}${kindQ}`)).history; } catch { return; }
      if (!box.isConnected || !rows.length) return;
      box.innerHTML = `<h3 class="mt"><span>حركات إي ستوك القديمة (قبل تشغيل البرنامج) — للاطلاع، مش داخلة في الرصيد</span> ${ES_BADGE}</h3>
        <p class="muted">إي ستوك ماسجلش الرصيد قبل وبعد ولا الموظف لكل حركة، فالكمية هنا زي ما هي في إي ستوك.</p>
        <div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>النوع</th><th>رقم الفاتورة</th><th>العميل أو المورد</th><th>الكمية (زي إي ستوك)</th><th>الصلاحية</th></tr></thead><tbody>
        ${rows.map((r) => `<tr class="clickable" data-go="${esc(r.kind)}/${esc(r.estock_id)}"><td>${esc(r.day)} ${ES_BADGE}</td><td>${ES_KIND[r.kind] || esc(r.kind)}</td>
          <td>${esc(r.bill_number || r.estock_id)}</td><td>${esc(r.party || "—")}</td><td class="num">${esc(r.qty ?? "")}</td><td>${esc(r.expiry || "")}</td></tr>`).join("")}</tbody></table></div>`;
      box.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${tr.dataset.go}`; }));
    };
    const loadMoves = async (f, t) => {
      lastFrom = f; lastTo = t;
      mv = await api(`/api/items/${id}/movements?from=${f}&to=${t}${mvType ? `&type=${encodeURIComponent(mvType)}` : ""}${mvScope ? `&scope=${encodeURIComponent(mvScope)}` : ""}`);
      fillTypes(); fillScope(); drawMoves();
      drawEstock().catch(() => {});
    };
    wireRange("mvRange", (f, t) => { loadMoves(f, t).catch((err) => toast(err.message, true)); });
    $("#mvTypeSel")?.addEventListener("change", () => {
      mvType = $("#mvTypeSel").value;
      if (lastFrom) loadMoves(lastFrom, lastTo).catch((err) => toast(err.message, true));
    });
    $("#mvScopeSel")?.addEventListener("change", () => {
      mvScope = $("#mvScopeSel").value;
      if (lastFrom) loadMoves(lastFrom, lastTo).catch((err) => toast(err.message, true));
    });
    wireTools("mv", () => ({ title: `حركة ${c.name_en || c.name_ar}`, subtitle: `${rangeText(mv.from, mv.to)} · ${mv.scope === "branch" ? "الفرع الحالي" : "كل الفروع"}`, el: $("#mvRep"), sheets: [
      { name: "حركة الصنف", columns: [Tx("اليوم والوقت"), Tx("الحركة"), Tx("رقم الفاتورة"), Tx("البيان"), Tx("التشغيلة"), Dt("الصلاحية"), N("الكمية بالوحدة"), N("الرصيد قبل"), N("الرصيد بعد"), Tx("بواسطة")],
        rows: [["", "الرصيد أول المدة", "", "", "", "", null, null, mv.opening, ""], ...mv.rows.map((r) => [`${dayOf(r.created_at)} ${hhmm(r.created_at)}`, r.store === "hospital" ? `${r.label} (مخزن المستشفى)` : r.label,
          r.doc_no || "—", r.statement || "", r.batch_no || "", expTxt(r), r.qty_delta, r.balance_before, r.balance, r.by_name || ""])],
        total: ["", `رصيد الصنف لحد ${dmyDay(mv.to)}`, "", "", "", "", null, null, mv.closing, ""] }] }));
  }
  mountQuickPrice(app, c, () => viewItem(id));
  $("#lbGo")?.addEventListener("click", () => {
    const n = Math.min(500, Math.max(1, +$("#lbN").value || 1));
    lblSaid(id, n);
    printLabels([[id, n]]);
  });
  $("#shortBtn")?.addEventListener("click", async () => {
    try { await api(`/api/items/${id}/shortage`, { method: "POST", body: { on: !c.shortage_at } }); viewItem(id); }
    catch (err) { toast(err.message, true); }
  });
}

function invoiceCardDetails(c) {
  const cost = c.avg_cost_pack;
  return `<h3 class="ltr-name">${esc(itemText(c))}</h3>
    ${c.name_en && c.name_ar ? `<p>${esc(PREFS.names === "ar" ? c.name_en : c.name_ar)}</p>` : ""}
    <dl class="invoice-card-fields">
      <div><dt>الكود الداخلي</dt><dd><bdi>${esc(c.code || "—")}</bdi></dd></div>
      <div><dt>الباركود</dt><dd>${c.barcodes.map((b) => `<bdi dir="ltr">${esc(b.code)}</bdi>`).join("<br>") || "—"}</dd></div>
      <div><dt>العبوة</dt><dd>${esc(invoicePack(c))}</dd></div>
      <div><dt>سعر الجمهور (ج)</dt><dd>${money(c.public_price) || "—"}</dd></div>
      ${c.recent_purchases ? `<div><dt>متوسط التكلفة</dt><dd>${money(cost) || "—"}</dd></div>` : ""}
    </dl>
    ${c.batches ? `<h3>التشغيلات والصلاحية</h3><div class="tablewrap"><table>
      <thead><tr><th>التشغيلة</th><th>الصلاحية</th><th>الرصيد</th><th>سعر الجمهور (ج)</th></tr></thead>
      <tbody>${c.batches.map((b) => `<tr><td>${esc(b.batch_no || (b.batch_id ? "—" : "من غير تشغيلة"))}</td><td>${esc(b.expiry_date || "—")}</td>
        <td>${esc(fmtStock(b.qty, c))}</td><td>${money((b.batch_id ? b.public_price : c.untracked_public_price) ?? c.public_price) || "—"}</td></tr>`).join("") ||
        '<tr><td colspan="4" class="muted">لا يوجد رصيد</td></tr>'}</tbody></table></div>` : ""}
    ${c.recent_purchases ? `<h3>آخر المشتريات</h3><div class="tablewrap"><table>
      <thead><tr><th>المورد</th><th>التاريخ</th><th>الكمية (علبة)</th><th>سعر الشراء (ج)</th></tr></thead>
      <tbody>${c.recent_purchases.map((p) => `<tr><td>${esc(p.supplier || "—")}</td><td>${esc(p.invoice_date || "—")}</td>
        <td>${p.qty}</td><td>${money(p.unit_net_price) || "—"}</td></tr>`).join("") ||
        '<tr><td colspan="4" class="muted">لا يوجد شراء مسجل بعد</td></tr>'}</tbody></table></div>` : ""}`;
}

// UX-28 (owner 23/11, 26/11): a new item from inside the purchase invoice. A short card in place: names, barcode, the
// pack and its small units, the public price and the group. Saved in one step (the group with the item: a refused
// group refuses the whole item); the created item comes back to `onCreated` (the invoice's entry row picks it).
// Codex P2: an abandoned request (the screen changed while the groups were loading) never settles, so the guard
// is cleared on every screen change too
let NEW_ITEM_OPENING = false;
window.addEventListener("hashchange", () => { NEW_ITEM_OPENING = false; });
// `scanned`: the barcode a scan gave (any characters), so it is never read as a name (Codex P2)
async function showNewItemCard(query, onCreated, scanned = null) {
  if ($("dialog[open]") || NEW_ITEM_OPENING) return;        // review P2: a double click opened two cards
  NEW_ITEM_OPENING = true;
  let cats;
  try { cats = await loadCats(true).catch(() => []); } finally { NEW_ITEM_OPENING = false; }
  if ($("dialog[open]")) return;
  const focused = document.activeElement;
  // digits typed on the Arabic keyboard count as digits; a short number (an item code) fills no name (review P2)
  const q = String(query || "").trim().replace(/[٠-٩]/g, (x) => "٠١٢٣٤٥٦٧٨٩".indexOf(x));
  const digits = !!scanned || /^\d+$/.test(q), code = scanned || (digits && q.length >= 6 ? q : ""), latin = /[a-z]/i.test(q);
  const canPrice = ME.permissions.includes("items.price"), canNoReturn = ME.permissions.includes("items.no_return");
  const d = document.createElement("dialog");
  d.className = "invoice-item-card new-item-card";
  d.setAttribute("aria-labelledby", "newItemTitle");
  d.innerHTML = `<form id="niForm"><div class="row between"><h2 id="newItemTitle">صنف جديد</h2>
      <button type="button" class="btn small secondary" data-ni-close>قفل</button></div>
    <p class="err" role="alert" hidden></p>
    <div class="formgrid">
      <label class="f">الاسم بالإنجليزي<input name="name_en" lang="en" data-upper dir="ltr" autocomplete="off" value="${latin && !digits ? esc(upperEn(q)) : ""}"></label>
      <label class="f">الاسم بالعربي<input name="name_ar" lang="ar" autocomplete="off" value="${!latin && !digits ? esc(q) : ""}"></label>
      <label class="f">الباركود<input name="barcode" dir="ltr" inputmode="numeric" autocomplete="off" value="${esc(code)}"></label>
      <label class="f">اسم العبوة<input name="pack_unit_name" autocomplete="off" value="علبة"></label>
      <label class="f">عدد الوحدات الصغيرة في العبوة<input name="pack_size" type="number" min="1" step="1" value="1" required></label>
      <label class="f">اسم الوحدة الصغيرة<input name="base_unit_name" autocomplete="off" placeholder="شريط / أمبول / قرص"></label>
      <label class="f">سعر الجمهور للعبوة (ج)<input name="public_price" type="number" step="0.01" min="0" ${canPrice ? "required" : "disabled"}>
        ${canPrice ? `<span class="muted">مطلوب: اكتبه، أو اختر «بدون سعر» لو سعره بييجي من سطر الفاتورة</span>` : `<span class="muted">السعر للمالك والمدير: محتاج صلاحية تعديل السعر عشان تحفظ صنف جديد</span>`}</label>
      ${canPrice ? `<label class="chk"><input type="checkbox" name="no_price"> 🚫 الصنف بدون سعر جمهور (عينة أو هدية، أو سعره من سطر الفاتورة عند الاعتماد)</label>` : ""}
      <label class="f">القسم<select name="category_id"><option value="">— بدون قسم —</option>${cats.filter((c) => c.is_active && (canNoReturn || !c.no_return))
        .map((c) => `<option value="${esc(c.id)}">${esc(c.name)}${c.no_return ? " (لا يُقبل إرجاعه)" : ""}</option>`).join("")}</select></label>
    </div>
    <div class="row mt"><button class="btn" type="submit">احفظ وحطه في الفاتورة</button></div></form>`;
  const form = $("form", d), error = $("[role=alert]", d);
  const syncNoPrice = () => {
    const box = form.elements.public_price, off = form.elements.no_price?.checked;
    if (!box || !canPrice) return;
    box.disabled = !!off; box.required = !off;
    if (off) box.value = "";
  };
  form.elements.no_price?.addEventListener("change", syncNoPrice);
  syncNoPrice();
  let busy = false;
  const lifecycle = new AbortController();
  const dismiss = () => {
    if (!d.open) return;
    d.close(); d.remove(); lifecycle.abort();
    if (document.activeElement === document.body && focused?.isConnected) focused.focus();
  };
  // Codex P2: leaving the screen closes the card (as showInvoiceItemCard does): no item for an abandoned invoice
  window.addEventListener("hashchange", dismiss, { signal: lifecycle.signal });
  $("[data-ni-close]", d).addEventListener("click", () => { if (!busy) dismiss(); });
  d.addEventListener("cancel", (e) => { e.preventDefault(); if (!busy) dismiss(); });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    const f = form.elements, txt = (n) => f[n].value.trim() || null;
    if (!txt("name_en") && !txt("name_ar")) { error.textContent = "اكتب اسم الصنف (عربي أو إنجليزي)"; error.hidden = false; f.name_en.focus(); return; }
    // an empty field is left out (the item's own defaults: علبة / وحدة), never sent as null
    const item = Object.fromEntries(Object.entries({ name_en: txt("name_en") && upperEn(txt("name_en")), name_ar: txt("name_ar"),
      pack_size: typedWhole(f.pack_size.value) ?? f.pack_size.value, pack_unit_name: txt("pack_unit_name"),
      base_unit_name: txt("base_unit_name") }).filter(([, v]) => v !== null && v !== ""));
    if (canPrice && !f.public_price.disabled && f.public_price.value.trim() !== "") item.public_price = exactPiasters(f.public_price.value) ?? f.public_price.value;
    if (f.no_price?.checked) item.no_price = true;
    const body = { item, barcodes: txt("barcode") ? [txt("barcode")] : [],
      ...(f.category_id.value ? { category_id: f.category_id.value } : {}) };
    busy = true; error.hidden = true;
    try {
      let created;
      try { created = await api("/api/items", { method: "POST", body }); }
      catch (err) {
        if (err.code !== "possible_duplicate") throw err;
        if (!confirmSimilarItem(err)) return;
        created = await api("/api/items", { method: "POST", body: { ...body, force: true } });
      }
      dismiss();
      onCreated?.(created);
      toast("✓ اتضاف الصنف");
      // review v2: a warning toasted before the confirmation is gone the moment it appears
      if (created?.warning) toast(created.warning, "warn", 8000);
    } catch (err) { if (d.open) { error.textContent = err.message; error.hidden = false; } }
    finally { busy = false; }
  });
  document.body.append(d);
  d.showModal();
  (digits || !q ? form.elements.name_en : (latin ? form.elements.name_ar : form.elements.name_en)).focus();
}

function showInvoiceItemCard(id, { purchase, query = "", newName, onPick, onCreate, onSaved, onPriceSaved, restore } = {}) {
  if ($("dialog[open]")) return;
  const focused = document.activeElement, current = onThisScreen();
  const d = document.createElement("dialog");
  d.className = "invoice-item-card";
  d.setAttribute("aria-labelledby", "invoiceCardTitle");
  d.innerHTML = `<div class="row between"><h2 id="invoiceCardTitle">كارت الصنف</h2>
    <button type="button" class="btn small secondary" data-card-close autofocus>قفل</button></div>
    <p class="err" role="alert" hidden></p><div data-card-body></div>`;
  const box = $("[data-card-body]", d), close = $("[data-card-close]", d), error = $("[role=alert]", d);
  const lifecycle = new AbortController();
  let busy = false;
  const showError = (err) => { error.textContent = err.message; error.hidden = false; };
  const run = async (action) => {
    if (busy || !d.open) return;
    busy = true;
    error.hidden = true;
    try { await action(); } catch (err) { if (d.open) showError(err); }
    finally { busy = false; }
  };
  const dismiss = async () => {
    if (!d.open) return;
    d.close();
    lifecycle.abort();
    d.remove();
    if (!current()) return;
    const target = restore ? await restore() : focused;
    if (current() && !$("dialog[open]") &&
        [document.body, focused, target].includes(document.activeElement)) target?.focus({ preventScroll: true });
  };
  const finish = async (callback, ...args) => {
    if (!current() || !d.open) return;
    await callback?.(...args);
    await dismiss();
  };
  close.addEventListener("click", () => { if (!busy) dismiss(); });
  d.addEventListener("cancel", (e) => {
    e.preventDefault();
    if (!busy) dismiss();
  });
  window.addEventListener("hashchange", () => { if (!current()) dismiss(); }, { signal: lifecycle.signal });

  const path = (itemId) => `/api/items/${encodeURIComponent(itemId)}/card?recent_purchases=1${purchase ? `&purchase=${encodeURIComponent(purchase)}` : ""}`;
  const show = async (itemId) => {
    box.innerHTML = '<p role="status">بنعرض كارت الصنف…</p>';
    const item = await api(path(itemId));
    if (!d.open) return;
    box.innerHTML = quickPriceHtml(item) + invoiceCardDetails(item) + (canW() ? '<button type="button" class="btn mt" data-card-edit>تعديل</button>' : "");
    // Codex on #676 (07/12/2026): «رجوع» hands back null, and `item` is the card as it was before the revert — the
    // line kept the price the revert had just taken back. Read the card again, after the change, and hand that on.
    mountQuickPrice(box, item, async (saved) => {
      const after = saved || await api(path(itemId));
      await onPriceSaved?.(after);
      if (d.open) await show(itemId);
    });
    $("[data-card-edit]", box)?.addEventListener("click", () => run(async () => {
      const cats = await loadCats(true);
      if (!d.open) return;
      renderItemEdit(box, itemId, item, cats, { run, onSave: (saved) => finish(onSaved, saved) });
      $("[name=name_en]", box).focus();
    }));
  };
  const newItem = () => {
    box.innerHTML = `<form><h3>صنف جديد</h3>
      <label class="f">اسم الصنف<input name="name_en" lang="en" data-upper dir="ltr" required value="${esc(upperEn(newName))}"></label>
      <label class="f">عدد الوحدات في العبوة<input name="pack_size" type="number" min="1" step="1" value="1" required></label>
      <div class="row"><button class="btn">احفظ</button><button type="button" class="btn secondary" data-card-back>رجوع</button></div></form>`;
    const form = $("form", box);
    form.name_en.focus();
    $("[data-card-back]", box).addEventListener("click", () => { if (!busy) searchForm(); });
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      run(async () => {
        const item = { name_en: form.name_en.value.trim(), pack_size: form.pack_size.valueAsNumber };
        try { await finish(onCreate, item, false); }
        catch (err) {
          if (err.code !== "possible_duplicate") throw err;
          if (confirmSimilarItem(err)) await finish(onCreate, item, true);
        }
      });
    });
  };
  const searchForm = () => {
    box.innerHTML = `<form><label class="f">دَوّر على الصنف بالاسم أو الكود أو الباركود
      <input type="search" autocomplete="off" value="${esc(query)}"></label>
      <div class="row"><button class="btn secondary">بحث</button>
      ${onCreate ? '<button type="button" class="btn secondary" data-card-new>صنف جديد</button>' : ""}</div></form>
      <div data-card-results></div>`;
    const input = $("input", box), results = $("[data-card-results]", box);
    let request = 0, timer;
    const search = async () => {
      clearTimeout(timer);
      const n = ++request, value = input.value.trim();
      if (value.length < 2) return;
      try {
        const { items } = await findItems(value);
        if (!d.open || !input.isConnected || n !== request) return;
        results.innerHTML = items.map((item, i) => `<div class="row between"><span>${itemHtml(item)}</span>
          <button type="button" class="btn small secondary" data-card-result="${i}">${onPick ? (newName === undefined ? "اختار الصنف" : "ربط الصنف") : "كارت الصنف"}</button></div>`).join("") ||
          '<p class="muted">مفيش أصناف مطابقة</p>';
        results.querySelectorAll("[data-card-result]").forEach((button) => button.addEventListener("click", () => {
          const item = items[+button.dataset.cardResult];
          run(() => onPick ? finish(onPick, item) : show(item.id));
        }));
      } catch (err) { if (d.open && input.isConnected && n === request) showError(err); }
    };
    input.addEventListener("input", () => {
      query = input.value;
      request++;
      results.replaceChildren();
      error.hidden = true;
      clearTimeout(timer);
      timer = setTimeout(search, 200);
    });
    $("form", box).addEventListener("submit", (e) => { e.preventDefault(); search(); });
    $("[data-card-new]", box)?.addEventListener("click", () => { if (!busy) newItem(); });
    input.focus();
    search();
  };

  document.body.append(d);
  d.showModal();
  if (id) show(id).catch((err) => { if (d.open) showError(err); });
  else searchForm();
}

async function viewItemEdit(id) {
  if (!canW()) { location.hash = id ? `#/items/${id}` : "#/items"; return; }
  const it = id ? await api(`/api/items/${id}/card`) : { pack_size: 1, base_unit_name: "unit", pack_unit_name: "pack", barcodes: [] };
  const cats = await loadCats(true);
  renderItemEdit(app, id, it, cats);
}

function renderItemEdit(root, id, it, categories, modal = null) {
  const cats = categories.filter((c) => c.is_active || c.id === it.category_id);
  const $ = (s) => root.querySelector(s);
  // 0059 v6: the price is asked of whoever may give it. `|| !id` used to light up the box on a new item for
  // everyone, and the new required-price rule then turned into «a pharmacist cannot save an item at all» (the
  // server refuses their price with items.price). Someone who may not price gets the disabled box and the hint;
  // their item is saved with no price and shows in «فحص بيانات الأصناف» for the owner.
  const canPrice = ME.permissions.includes("items.price");
  // one default for the small unit on every screen (main agent 06/12/2026 22:39: the item card said «شريط», the
  // card inside the invoice saved «وحدة», and the item then read «تُباع بـ وحدة»). Both now show the program's
  // own default, «وحدة», and the person writes «شريط / أمبول / قرص» when the pack has one.
  const unitVal = (v, def) => (v === "unit" ? "" : v === "pack" ? "" : v) || def;
  root.innerHTML = `<form class="panel" id="itemForm">${modal
    ? '<h3>تعديل الصنف</h3>'
    : `<div class="row between"><div><a href="${id ? `#/items/${esc(id)}` : "#/items"}">رجوع</a>
      <h1>${id ? "تعديل صنف" : "صنف جديد"}</h1></div></div>`}
    <div class="formgrid">
      <label class="f">الاسم بالإنجليزي <input name="name_en" lang="en" data-upper dir="ltr" value="${esc(it.name_en || "")}"></label>
      <label class="f">الاسم بالعربي <input name="name_ar" lang="ar" value="${esc(it.name_ar || "")}"></label>
      <label class="f">الشركة <input name="manufacturer" value="${esc(it.manufacturer || "")}"></label>
      <label class="f">المادة الفعالة <input name="active_ingredient" dir="ltr" value="${esc(it.active_ingredient || "")}" placeholder="Amoxicillin + Clavulanic acid">
        <span class="muted">بالإنجليزية كما على العلبة، ومنها يُعثر على المثيل.</span></label>
      <label class="f">التركيز <input name="strength" dir="ltr" value="${esc(it.strength || it.strength_norm || "")}" placeholder="500 mg"></label>
      <label class="f">الشكل <select name="dosage_form"><option value="">—</option>${(it.dosage_form && !FORMS.some((x) => x[0] === it.dosage_form) ? [[it.dosage_form, it.dosage_form], ...FORMS] : FORMS).map(([c, t]) => `<option value="${esc(c)}" ${c === it.dosage_form ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>
      <label class="f">الكود الداخلي <input name="code" lang="en" dir="ltr" value="${esc(it.code || "")}"></label>
      <label class="f">القسم <select name="category_id"><option value="">— بدون قسم —</option>${cats.map((c) => `<option value="${esc(c.id)}" ${c.id === it.category_id ? "selected" : ""}>${esc(c.name)}${c.no_return ? " (لا يُقبل إرجاعه)" : ""}</option>`).join("")}</select></label>
      <label class="f">سعر الجمهور للعبوة (ج) <input name="public_price" id="priceIn" type="number" step="0.01" min="0" value="${it.public_price != null ? moneyInput(it.public_price) : ""}" ${canPrice ? "" : "disabled"}>
        ${canPrice ? "" : `<span class="muted">تحديث السعر للمالك والمدير فقط${id ? "" : " — محتاج صلاحية تعديل السعر عشان تحفظ صنف جديد"}</span>`}</label>
      <label class="chk" id="noPriceRow" ${id || !canPrice ? "hidden" : ""}><input type="checkbox" name="no_price" id="noPriceIn" ${it.no_price ? "checked" : ""}> 🚫 الصنف بدون سعر جمهور (عينة أو هدية، أو يُسعَّر بعدين)</label>
      <label class="f">اسم العبوة <input name="pack_unit_name" value="${esc(unitVal(it.pack_unit_name, "علبة"))}"></label>
      <label class="f">اسم الوحدة الصغيرة <input name="base_unit_name" value="${esc(unitVal(it.base_unit_name, "وحدة"))}" placeholder="شريط / أمبول / قرص"></label>
      <label class="f">عدد الوحدات في العبوة <input name="pack_size" type="number" min="1" step="1" value="${it.pack_size}" ${id && it.stock_qty ? "disabled" : ""}>
        ${id && it.stock_qty ? `<span class="muted">مقفلة لأن للصنف رصيدًا</span>` : ""}
        ${!modal && id && !it.is_service && canFixPack() && (it.pack_size > 1 || packAsk(it)) ? `<button type="button" class="btn small secondary" id="packFixBtn">${packAsk(it) ? PACK_QUESTIONS[packAsk(it)][0] : "تصحيح عدد الوحدات (الرصيد يتحوّل معاه)"}</button>` : ""}</label>
      <label class="f">حد الطلب (بالعبوة) <input name="min_packs" type="number" min="0" step="1" value="${it.min_stock ? Math.round(it.min_stock / it.pack_size) : ""}"></label>
      <label class="f">الحد الأقصى (بالعبوة) <input name="max_packs" type="number" min="0" step="1" value="${it.max_stock ? Math.round(it.max_stock / it.pack_size) : ""}"></label>
      <label class="f">المكان (الرف) <input name="location" value="${esc(it.location || "")}" placeholder="مثال: أقراص — A"></label>
    </div>
    <h2 class="mt">نوع الصنف</h2>
    <div class="row"><label class="chk"><input type="checkbox" name="is_service" ${it.is_service ? "checked" : ""}> 🛎 خدمة (تُباع دون رصيد: توصيل، قياس ضغط، حقن…)</label>
      <label class="chk"><input type="checkbox" name="hide_on_receipt" ${it.hide_on_receipt ? "checked" : ""}> 🙈 لا يظهر اسمه في الإيصال المطبوع</label>
      ${ME.permissions.includes("items.hidden") ? `<label class="chk"><input type="checkbox" name="hidden" ${it.hidden ? "checked" : ""}> 🔒 صنف مخفي (يظهر ويُباع لمن لديه صلاحية "الأصناف المخفية" فقط)</label>` : ""}
      <label class="chk"><input type="checkbox" name="quick_pin" ${it.quick_pin ? "checked" : ""}> 📌 زر ثابت في البيع السريع</label></div>
    <h2 class="mt">تحذير للصيدلي وقت البيع</h2>
    <div class="row"><label class="chk"><input type="checkbox" name="rx_required" ${it.rx_required ? "checked" : ""}> 📋 يُصرف بوصفة طبية فقط (عليه غرامة)</label>
      <label class="chk"><input type="checkbox" name="misuse_risk" ${it.misuse_risk ? "checked" : ""}> ⚠ يُساء استخدامه</label>
      <label class="f grow">ملاحظة تظهر للصيدلي <input name="sale_note" value="${esc(it.sale_note || "")}" placeholder="مثال: اسأل عن الحمل / ممنوع للأطفال تحت سنتين"></label></div>
    <p class="muted">أي علامة هنا تظهر للصيدلي في شاشة البيع ويجب أن يؤكدها قبل البيع، ويُسجَّل التأكيد باسمه (تقرير "تحذيرات الأصناف").</p>
    <h2 class="mt">الباركود والكود الدولي</h2>
    <p class="muted">امسح هنا الباركود أو الكود المربع الموجود على العلبة. يُحفظ الكود المربع بالكود الدولي الذي بداخله.</p>
    <ul class="plain" id="bcList">${(it.barcodes || []).map((b) => `<li><bdi dir="ltr">${esc(b.code)}</bdi> ${b.gtin ? `<span class="badge b-ok">✓ دولي</span>` : ""}
      ${id ? `<button type="button" class="btn small secondary" data-rm="${esc(b.code)}">إزالة</button>` : ""}</li>`).join("")}</ul>
    <div class="row"><input id="bcNew" lang="en" dir="ltr" placeholder="امسح هنا" autocomplete="off"><button type="button" class="btn small secondary" id="bcAdd">أضف</button></div>
    <div class="row mt"><button class="btn">احفظ</button></div></form>`;
  // 0059 (owner 06/12/2026 22:23): «إزاي كارت الصنف يتحفظ من غير إضافة سعر الجمهور؟» — a new item needs a price.
  // The one way out is a choice, not an empty box: the «الصنف بدون سعر» tick (sample, gift, priced later), or a
  // service. Someone who may not set prices at all cannot give one: the tick is theirs already, and the item is
  // saved without a price and shows in «فحص بيانات الأصناف» for the owner.
  const priceIn = $("#priceIn"), noPriceIn = $("#noPriceIn");
  if (priceIn && noPriceIn) {
    const syncNoPrice = () => {
      if (id) return;        // creation only: on an existing item the tick is not shown, and the price box is the
                             // way to price it (review of 0059: a ticked item could never be priced again)
      const off = noPriceIn.checked;
      if (canPrice) { priceIn.disabled = off; priceIn.required = !off; }
      if (off) priceIn.value = "";
    };
    noPriceIn.addEventListener("change", syncNoPrice);
    syncNoPrice();
  }
  const newCodes = new Set(), removedCodes = new Set();
  const perform = modal ? modal.run : async (action) => {
    try { await action(); } catch (err) { toast(err.message, true); }
  };
  const readCode = (raw) => {     // a 2D code -> its GTIN (as the EAN-13 printed on most packs when it starts with 0)
    const m = raw.trim().replace(/^\](d2|Q3|C1)/, "").match(/^(?:\(01\)|01)(\d{14})/) || raw.match(/\/01\/(\d{8,14})/);
    if (!m) return raw.trim();
    const g = m[1].padStart(14, "0");
    return g.startsWith("0") ? g.slice(1) : g;
  };
  $("#bcNew").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("#bcAdd").click(); } });
  const appendCode = (code) => $("#bcList").insertAdjacentHTML("beforeend", `<li><bdi dir="ltr">${esc(code)}</bdi>
    ${id ? `<button type="button" class="btn small secondary" data-rm="${esc(code)}">إزالة</button>` : ""}</li>`);
  $("#bcAdd").addEventListener("click", () => {
    const input = $("#bcNew"), code = readCode(input.value);
    if (!code) return;
    if (id && !modal) perform(async () => {
      await api(`/api/items/${id}/barcode`, { method: "POST", body: { barcode: code } });
      return viewItemEdit(id);
    });
    else {
      if (!$(`[data-rm="${CSS.escape(code)}"]`) && !newCodes.has(code)) {
        if (!removedCodes.delete(code)) newCodes.add(code);
        appendCode(code);
      }
      input.value = "";
    }
  });
  $("#bcList").addEventListener("click", (e) => {
    const button = e.target.closest("[data-rm]");
    if (!button) return;
    const barcode = button.dataset.rm;
    if (modal) {
      if (!newCodes.delete(barcode)) removedCodes.add(barcode);
      button.closest("li").remove();
    } else if (confirmInline(button)) perform(async () => {
      await api(`/api/items/${id}/barcode`, { method: "POST", body: { barcode, remove: true } });
      await viewItemEdit(id);
    });
  });
  $("#packFixBtn")?.addEventListener("click", async (e) => {
    const button = e.currentTarget;
    if (await withBusy(button, () => packFix(id, null, packAsk(it))) && button.isConnected) viewItemEdit(id);
  });
  const form = $("#itemForm");
  const readFields = () => {
    const f = form, v = (n) => f[n] && !f[n].disabled ? f[n].value.trim() : undefined;
    const pack = +(v("pack_size") ?? it.pack_size) || 1;
    const data = { name_en: v("name_en") || null, name_ar: v("name_ar") || null, manufacturer: v("manufacturer") || null,
      active_ingredient: v("active_ingredient") || null, code: v("code") || null, location: v("location") || null,
      strength: v("strength") || null, dosage_form: f.dosage_form.value || null, quick_pin: f.quick_pin.checked,
      pack_unit_name: v("pack_unit_name") || "علبة", base_unit_name: v("base_unit_name") || "وحدة",
      min_stock: v("min_packs") ? +v("min_packs") * pack : 0, max_stock: v("max_packs") ? +v("max_packs") * pack : null,
      rx_required: f.rx_required.checked, misuse_risk: f.misuse_risk.checked, sale_note: v("sale_note") || null,
      is_service: f.is_service.checked, hide_on_receipt: f.hide_on_receipt.checked,
      // 0059: the tick is a creation choice only. Sending it on an edit refused the price that is the repair
      // path, and the server clears the mark by itself when a price is given (catalog.update_item).
      ...(!id && f.no_price ? { no_price: f.no_price.checked } : {}),
      ...(f.hidden ? { hidden: f.hidden.checked } : {}) };
    if (data.is_service && !id && ["شريط", "وحدة"].includes(data.base_unit_name)) { data.base_unit_name = "مرة"; data.pack_unit_name = "خدمة"; }
    if (v("pack_size") !== undefined) data.pack_size = pack;
    if (v("public_price") !== undefined) data.public_price = toPiasters(v("public_price"));
    return data;
  };
  const original = readFields();
  let category = it.category_id || null;
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const data = readFields();
    if (modal) {
      for (const key of Object.keys(data)) if (data[key] === original[key]) delete data[key];
    }
    if (id && data.public_price === it.public_price) delete data.public_price;
    if (id && data.pack_size === it.pack_size) delete data.pack_size;
    if (id && (data.strength || "") === (it.strength || it.strength_norm || "")) delete data.strength;     // untouched: don't rewrite
    if (id && (data.dosage_form || "") === (it.dosage_form || "")) delete data.dosage_form;
    perform(async () => {
      let iid = id, saved = it, warn = "";
      if (id && data.public_price !== undefined && data.public_price !== it.public_price) {
        const choice = await askStockPrice(id, data.public_price);
        if (choice === null) return;                       // «رجوع» in the question: nothing is saved
        if (choice) data.stock_price = choice;
      }
      if (id && (!modal || Object.keys(data).length)) {
        saved = await api(`/api/items/${id}`, { method: "PATCH", body: data });
        if (saved?.warning) warn = saved.warning;
        if (modal) {
          Object.assign(original, data);
          const { barcodes, ...fields } = saved;
          Object.assign(it, fields);
          saved = it;
        }
      } else if (!id) {
        try { const made = await api("/api/items", { method: "POST", body: { item: data, barcodes: [...newCodes] } }); iid = made.id; if (made.warning) warn = made.warning; }
        catch (err) {
          if (err.code !== "possible_duplicate") throw err;
          if (!confirmSimilarItem(err)) return;
          const made = await api("/api/items", { method: "POST", body: { item: data, barcodes: [...newCodes], force: true } }); iid = made.id; if (made.warning) warn = made.warning;
        }
      }
      const cat = form.category_id.value || null;
      if (cat !== category) {
        await api(`/api/items/${iid}/category`, { method: "POST", body: { category_id: cat } });
        category = cat;
      }
      if (modal) {
        const changeBarcode = (barcode, remove) => api(`/api/items/${iid}/barcode`, {
          method: "POST", body: { barcode, remove },
        });
        for (const barcode of newCodes) {
          await changeBarcode(barcode, false);
          newCodes.delete(barcode);
        }
        for (const barcode of removedCodes) {
          await changeBarcode(barcode, true);
          removedCodes.delete(barcode);
        }
      }
      toast("تم الحفظ");
      // review v2: the saved confirmation used to replace the zero-price warning in the same instant; the warning
      // is shown last and stays long enough to read, so a person who saves a zero price has actually been told
      if (warn) toast(warn, "warn", 8000);
      if (modal) {
        Object.assign(it, saved, { category_id: category });
        await modal.onSave(it);
      } else location.hash = `#/items/${iid}`;
    });
  });
}

// ------------------------------------------------------------------ sections (أقسام)
// المجموعات العلاجية: الصاحب بيحدد إيه بديل لإيه (مفيش تخمين)
async function viewGroups() {
  const can = ME.permissions.includes("items.groups");
  const [{ groups }, ing] = await Promise.all([api("/api/therapeutic-groups"), api("/api/ingredients")]);
  app.innerHTML = `<section class="panel"><div class="row between"><div><a href="#/items">الأصناف</a><h1>المجموعات العلاجية (البدائل)</h1></div>
      ${can ? `<button class="btn" id="gNew">+ مجموعة جديدة</button>` : ""}</div>
    <p class="muted">كل مجموعة تضم مواد فعالة أو أصنافًا تعتبرها بدائل لبعضها (مثال: Omeprazole وEsomeprazole وPantoprazole).
      إذا كانت مادة الصنف في مجموعة، يعرض البرنامج بقية أعضائها بدائلَ في شاشة البيع وفي بطاقة الصنف. ولا يخمّن البرنامج أي بديل من تلقاء نفسه.</p>
    ${ing.without_ingredient ? `<p class="badge b-warn">⚠ ${ing.without_ingredient} صنف دواء بلا مادة فعالة مكتوبة، لذلك لن يظهر لها مثيل ولا بديل بالمادة. أضِفها من "تعديل الصنف".</p>` : ""}
    <div id="gForm"></div></section>
  <section class="panel"><div class="tablewrap"><table><thead><tr><th>المجموعة</th><th>المواد والأصناف</th><th>الحالة</th>${can ? "<th></th>" : ""}</tr></thead><tbody>
    ${groups.map((g, i) => `<tr><td><b>${esc(g.name)}</b>${g.note ? `<div class="muted">${esc(g.note)}</div>` : ""}</td>
      <td>${g.members.map((m) => m.kind === "ingredient" ? `<span class="chip"><bdi dir="ltr">${esc(m.label)}</bdi> <span class="muted">(${m.items} صنف)</span></span>`
        : `<span class="chip">📦 ${itemHtml({ name_en: m.name_en, name_ar: m.name_ar })}</span>`).join(" ")}</td>
      <td>${g.is_active ? `<span class="badge b-ok">✓ مفعّلة</span>` : `<span class="badge">متوقفة</span>`}</td>
      ${can ? `<td><button class="btn small secondary" data-ge="${i}">تعديل</button> <button class="btn small danger" data-gd="${esc(g.id)}">حذف</button></td>` : ""}</tr>`).join("")
      || `<tr><td colspan="4" class="muted">لا توجد مجموعات بعد</td></tr>`}</tbody></table></div></section>`;
  const form = (g) => {
    let mem = (g?.members || []).map((m) => ({ kind: m.kind, ref: m.ref, label: m.kind === "ingredient" ? m.label : (m.name_en || m.name_ar) }));
    const draw = () => {
      $("#gForm").innerHTML = `<form class="panel mt" id="gF"><h2>${g ? "تعديل مجموعة" : "مجموعة جديدة"}</h2>
        <div class="formgrid"><label class="f">اسم المجموعة <input name="name" value="${esc(g?.name || "")}" placeholder="مثال: مثبطات مضخة البروتون"></label>
          <label class="f">ملاحظة <input name="note" value="${esc(g?.note || "")}"></label>
          <label class="chk"><input type="checkbox" name="active" ${!g || g.is_active ? "checked" : ""}> مفعّلة</label></div>
        <div class="row mt"><label class="f grow">أضف مادة فعالة <input id="gIng" dir="ltr" list="gIngL" autocomplete="off" placeholder="Omeprazole"></label>
          <datalist id="gIngL">${ing.ingredients.map((x) => `<option value="${esc(x.label)}">${x.items} صنف</option>`).join("")}</datalist>
          <button type="button" class="btn small secondary" id="gIngAdd">أضف المادة</button></div>
        <div class="row"><label class="f grow">أو أضف صنفًا بعينه <input id="gItem" autocomplete="off" placeholder="اسم الصنف"></label></div><div id="gItemRes" class="cands"></div>
        <div class="row tags mt">${mem.map((m, i) => `<span class="chip">${m.kind === "item" ? "📦 " : ""}<bdi dir="ltr">${esc(m.label)}</bdi> <button type="button" class="x" data-mr="${i}" aria-label="إزالة">✕</button></span>`).join("") || `<span class="muted">أضف مادتين أو صنفين على الأقل</span>`}</div>
        <div class="row mt"><button class="btn">احفظ</button> <button type="button" class="btn secondary" id="gCancel">إلغاء</button></div></form>`;
      const f = $("#gF");
      const addIng = () => { const v = $("#gIng").value.trim(); if (!v) return; keep(); mem.push({ kind: "ingredient", label: v }); draw(); $("#gIng").focus(); };
      let vals = null;
      const keep = () => { vals = { name: f.name.value, note: f.note.value, active: f.active.checked }; g = { ...(g || {}), name: vals.name, note: vals.note, is_active: vals.active ? 1 : 0, members: g?.members || [] }; };
      $("#gIngAdd").addEventListener("click", addIng);
      $("#gIng").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addIng(); } });
      $("#gCancel").addEventListener("click", () => { $("#gForm").innerHTML = ""; });
      f.querySelectorAll("[data-mr]").forEach((b) => b.addEventListener("click", () => { keep(); mem.splice(+b.dataset.mr, 1); draw(); }));
      let t;
      $("#gItem").addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(async () => {
        const v = e.target.value.trim(); if (v.length < 2) { $("#gItemRes").innerHTML = ""; return; }
        const r = (await findItems(v, 8)).items;
        $("#gItemRes").innerHTML = r.map((x, i) => `<button type="button" class="btn small secondary" data-gi="${i}">${itemHtml(x)}</button>`).join("") || `<p class="muted">لا توجد نتائج</p>`;
        $("#gItemRes").querySelectorAll("[data-gi]").forEach((b) => b.addEventListener("click", () => {
          const x = r[+b.dataset.gi]; keep(); if (!mem.some((m) => m.kind === "item" && m.ref === x.id)) mem.push({ kind: "item", ref: x.id, label: x.name_en || x.name_ar }); draw(); }));
      }, 250); });
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        const body = { name: f.name.value, note: f.note.value || null, is_active: f.active.checked,
          members: mem.map((m) => (m.kind === "item" ? { kind: "item", ref: m.ref } : { kind: "ingredient", label: m.label })) };
        try { await api(g?.id ? `/api/therapeutic-groups/${g.id}` : "/api/therapeutic-groups", { method: g?.id ? "PUT" : "POST", body }); toast("✓ تم الحفظ"); viewGroups(); }
        catch (err) { toast(err.message, true); }
      });
    };
    draw();
  };
  $("#gNew")?.addEventListener("click", () => form(null));
  document.querySelectorAll("[data-ge]").forEach((b) => b.addEventListener("click", () => form(groups[+b.dataset.ge])));
  document.querySelectorAll("[data-gd]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirmInline(b)) return;
    try { await api(`/api/therapeutic-groups/${b.dataset.gd}`, { method: "DELETE" }); toast("تم الحذف"); viewGroups(); }
    catch (err) { toast(err.message, true); }
  }));
}

async function viewCategories() {
  const cats = await loadCats(true), owner = ME.permissions.includes("items.no_return");
  app.innerHTML = `<section class="panel"><div class="row between"><div><a href="#/items">الأصناف</a><h1>الأقسام</h1></div></div>
    <p class="muted">الأقسام تنظّم الأصناف. القسم الذي "لا يُقبل إرجاعه" لا يستطيع أحد إرجاع أصنافه إلا المالك (أو من منحه المالك هذه الصلاحية). تظهر العلامة بجوار الصنف في الفواتير.</p>
    <table><thead><tr><th>القسم</th><th>عدد الأصناف</th><th>مرتجع</th><th>علامة في الفاتورة</th><th>مفعّل</th><th></th></tr></thead>
    <tbody>${cats.map((c) => `<tr data-id="${esc(c.id)}"><td><input name="name" value="${esc(c.name)}" ${canW() ? "" : "disabled"}></td><td>${c.items}</td>
      <td><select name="no_return" ${owner ? "" : "disabled"}><option value="0" ${!c.no_return ? "selected" : ""}>✓ يُقبل إرجاعه</option><option value="1" ${c.no_return ? "selected" : ""}>✕ لا يُقبل إرجاعه</option></select></td>
      <td><select name="mark" ${canW() ? "" : "disabled"}><option value="">بدون</option><option value="fridge" ${c.mark === "fridge" ? "selected" : ""}>❄ ثلاجة</option><option value="injection" ${c.mark === "injection" ? "selected" : ""}>💉 حقن</option></select></td>
      <td><input type="checkbox" name="is_active" ${c.is_active ? "checked" : ""} ${canW() ? "" : "disabled"}></td>
      <td>${canW() ? `<button class="btn small secondary" data-save>احفظ</button>` : ""}</td></tr>`).join("")}</tbody></table>
    ${owner ? "" : `<p class="muted">تغيير "يُقبل إرجاعه / لا يُقبل إرجاعه" للمالك فقط.</p>`}</section>
    ${canW() ? `<form class="panel row" id="catNew"><label class="f">قسم جديد <input name="name" required></label><button class="btn">أضف</button></form>
    <section class="panel"><h2>توزيع الأصناف التي بدون قسم</h2>
      <p class="muted">يقترح البرنامج قسمًا لكل صنف من كلمات اسمه وشكله الدوائي (مثال: AMP / VIAL = حقن، INSULIN = ثلاجة، SHAMPOO = عناية). <b>هذا اقتراح فقط:</b> راجع كل مجموعة وأزِل العلامة عن الخطأ، ثم "انقلها إلى القسم". ما ليس واضحًا يبقى بدون قسم.</p>
      <button class="btn secondary" id="sugGo">اقتراح</button><div id="sugBox" class="mt"></div></section>` : ""}`;
  document.querySelectorAll("[data-save]").forEach((b) => b.addEventListener("click", async () => {
    const tr = b.closest("tr"), g = (n) => tr.querySelector(`[name=${n}]`);
    try {
      await api(`/api/categories/${tr.dataset.id}`, { method: "PATCH", body: { name: g("name").value, no_return: g("no_return").value === "1",
        mark: g("mark").value || null, is_active: g("is_active").checked } });
      toast("تم الحفظ"); viewCategories();
    } catch (err) { toast(err.message, true); }
  }));
  $("#sugGo")?.addEventListener("click", async () => {
    $("#sugBox").innerHTML = `<p class="muted">جارٍ الحساب…</p>`;
    try {
      const r = await api("/api/categories/suggest");
      $("#sugBox").innerHTML = `${r.groups.map((g, gi) => `<details class="panel" data-g="${gi}"><summary><b>${esc(g.category)}</b> ${markChip(g.mark)} — ${g.count} صنف${g.no_return ? ` <span class="badge b-warn">لا يُقبل إرجاعه</span>` : ""}</summary>
          <p class="row"><label class="chk"><input type="checkbox" data-all="${gi}" checked> اختر الكل</label>
            <button class="btn small" data-apply="${gi}">انقلها إلى القسم</button></p>
          <ul class="plain cols">${g.items.map((it) => `<li><label class="chk"><input type="checkbox" data-it="${gi}" value="${esc(it.id)}" checked> ${itemHtml(it)}</label></li>`).join("")}</ul>
          ${g.count > g.items.length ? `<p class="muted">يظهر أول ${g.items.length} من ${g.count}. إذا كان خيار "اختر الكل" محددًا، ستُنقل البقية معها؛ أزِل علامة "اختر الكل" لنقل المحدد فقط.</p>` : ""}</details>`).join("")
        || `<p class="muted">لا توجد اقتراحات</p>`}<p class="muted">${r.unmatched} صنف غير واضح من اسمه — يبقى بدون قسم (يمكنك توزيعها من شاشة الأصناف باستخدام التصفية).</p>`;
      document.querySelectorAll("[data-all]").forEach((c) => c.addEventListener("change", () => document.querySelectorAll(`[data-it="${c.dataset.all}"]`).forEach((x) => { x.checked = c.checked; })));
      document.querySelectorAll("[data-apply]").forEach((b) => b.addEventListener("click", async () => {
        const gi = b.dataset.apply, g = r.groups[gi], all = document.querySelector(`[data-all="${gi}"]`).checked;
        const off = new Set([...document.querySelectorAll(`[data-it="${gi}"]:not(:checked)`)].map((x) => x.value));
        const ids = all ? g.ids.filter((x) => !off.has(x)) : [...document.querySelectorAll(`[data-it="${gi}"]:checked`)].map((x) => x.value);
        if (!ids.length) { toast("لا توجد أصناف محددة", true); return; }
        b.disabled = true;
        try {
          for (let i = 0; i < ids.length; i += 500) {
            b.textContent = `جارٍ النقل… ${Math.min(i + 500, ids.length)} / ${ids.length}`;
            await api("/api/categories/assign", { method: "POST", body: { item_ids: ids.slice(i, i + 500), category_id: g.category_id } });
          }
          toast(`✓ ${ids.length} صنف نُقلت إلى ${g.category}`); viewCategories();
        } catch (err) { b.disabled = false; b.textContent = "انقلها إلى القسم"; toast(err.message, true); }
      }));
    } catch (err) { $("#sugBox").innerHTML = ""; toast(err.message, true); }
  });
  $("#catNew")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/categories", { method: "POST", body: { name: e.target.name.value } }); viewCategories(); }
    catch (err) { toast(err.message, true); }
  });
}

// ------------------------------------------------------------------ data import
const ISSUE_AR = {
  missing_name: "بدون اسم", invalid_barcode: "باركود غير صحيح", invalid_public_price: "سعر غير صحيح",
  invalid_cost: "تكلفة غير صحيحة", invalid_qty: "كمية غير صحيحة", invalid_expiry: "صلاحية غير مفهومة",
  invalid_pack_size: "عدد وحدات غير صحيح", duplicate_code_in_file: "كود مكرر في الملف",
  duplicate_barcode_in_file: "باركود مكرر في الملف", duplicate_item_in_file: "صنف مكرر في الملف",
  same_item_exists: "الصنف موجود بالفعل", similar_item_exists: "صنف مشابه موجود",
  code_barcode_conflict: "الكود والباركود لصنفين مختلفين", price_missing: "بدون سعر",
  missing_item: "الصنف غير موجود — استورد الأصناف أولًا", missing_qty: "بدون كمية", zero_qty: "رصيد صفر",
  item_has_history: "الصنف له حركات سابقة", no_batch_or_expiry: "بدون تشغيلة/صلاحية (سيُسجَّل بدونها)",
  cost_missing: "بدون تكلفة", matched_by_name_only: "طوبق بالاسم فقط — أكّد",
  price_below_cost: "سعر البيع أقل من التكلفة", party_has_history: "له حركات سابقة — قد يتكرر الرصيد الافتتاحي",
  public_price_impossible: "سعر مستحيل في الملف: لازم يكون صفر أو أكتر وأقل من 1,000,000 جنيه — صحّحه في الملف",
  same_name_exists: "عميل بنفس الاسم موجود", duplicate_in_file: "مكرر في الملف", invalid_phone: "رقم هاتف غير صحيح",
  invalid_balance: "رصيد غير صحيح", invalid_credit_limit: "حد ائتمان غير صحيح",
  unknown_is_imported: "محلي/مستورد غير مفهوم", unknown_is_drug: "دواء/غير دواء غير مفهوم",
  unknown_pack_layout: "عدد الشرائط في العلبة غير معروف — حدده",
};
// QA-007: the choices for a counted item whose file gives no pack layout (never guessed as "whole box")
const packLayoutOptions = (x) => {
  const lay = x.issues.find((i) => i.code === "unknown_pack_layout");
  if (!lay) return "";
  return (lay.suggest || []).filter((n) => n > 1 && n < lay.count).map((n) => `<option value="pack:${n}">${n} شريط × ${lay.count / n}</option>`).join("")
    + `<option value="pack:${lay.count}">بالواحدة: ${lay.count} في العلبة</option><option value="pack:1">علبة كاملة فقط</option><option value="pack:?">عدد آخر في العلبة…</option>`;
};
const ACTION_AR = { create: "إضافة", update: "تحديث", link: "ربط", skip: "تجاهل", review: "مراجعة", error: "خطأ" };

function viewImport() {
  app.innerHTML = `
  <section class="panel">
    <h1>نقل البيانات من برنامج آخر</h1>
    <p class="muted">الخطوات: رفع الملف، ثم تقرير مسبق (بدون أي تعديل)، ثم مراجعة، ثم تطبيق مرة واحدة. الترتيب: الأصناف، ثم الأرصدة الافتتاحية، ثم الموردون، ثم العملاء.</p>
    <p>قوالب جاهزة: <a href="/api/imports/templates/items.xlsx">الأصناف</a> · <a href="/api/imports/templates/opening_stock.xlsx">الأرصدة</a> ·
      <a href="/api/imports/templates/suppliers.xlsx">الموردون</a> · <a href="/api/imports/templates/customers.xlsx">العملاء</a></p>
    <form id="impForm" class="row">
      <label class="f">النوع <select name="kind"><option value="items">الأصناف</option>
        <option value="opening_stock">الأرصدة الافتتاحية</option><option value="suppliers">الموردين وأرصدتهم</option>
        <option value="customers">العملاء وأرصدتهم</option></select></label>
      <label class="f">الكمية في الملف بـ <select name="qty_unit"><option value="pack">العلبة</option>
        <option value="base">الوحدة الصغرى (شريط)</option></select></label>
      <label class="f">البرنامج القديم <select name="source_system"><option value="estock">E-Stock</option>
        <option value="generic">Excel عام</option></select></label>
      <label class="f">الملف (Excel / CSV) <input type="file" name="file" required accept=".xlsx,.csv"></label>
      <button class="btn" type="submit">تحليل الملف</button>
    </form>
    <p class="muted small">ملف كبير (آلاف الأسطر) بياخد دقايق في التحليل، والبيع شغال عادي في الوقت ده.</p>
  </section>`;
  $("#impForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target, go = form.querySelector("button[type=submit]");
    if (go.disabled) return;
    try {
      // QA-29: the file is analysed as a background job: the rest of the program (the sale screen too) keeps
      // working, and this screen shows how far it got
      const fd = new FormData(form); fd.set("background", "1");
      go.disabled = true;
      let job;
      try { ({ job } = await api("/api/imports", { method: "POST", form: fd })); }
      catch (er) { if (er.code === "import_running" && er.details?.job) job = er.details.job; else throw er; }   // follow the running one
      let j, misses = 0;
      for (;;) {
        try { j = await api(`/api/imports/jobs/${encodeURIComponent(job)}`); misses = 0; }
        catch (er) {                                   // a dropped poll never loses the job: try again (review P2)
          if (er.code || ++misses > 30) throw er;     // a server answer (gone, refused) ends it; no answer is retried
          await new Promise((res) => setTimeout(res, 2000)); continue;
        }
        if (j.status !== "running" || !form.isConnected) break;
        go.textContent = j.total ? `بيحلل… ${j.done} من ${j.total} سطر` : "بيقرا الملف…";
        await new Promise((res) => setTimeout(res, 1000));
      }
      if (!form.isConnected) return;
      if (j.status === "failed") throw Object.assign(new Error(j.error.message), { code: j.error.code, details: j.error.details });
      location.hash = `#/import/${j.run_id}`;
    } catch (err) {
      toast(err.message, true);
      if (err.code === "missing_columns") {
        const c = err.details.columns;
        app.insertAdjacentHTML("beforeend", `<section class="panel"><h2>أعمدة ناقصة</h2>
          <p>إلزامي ناقص: <b>${c.missing_required.map(esc).join("، ")}</b></p>
          <p class="muted">أعمدة غير معروفة في الملف: ${c.unmapped_headers.map(esc).join("، ") || "—"}</p></section>`);
      }
      if (err.code === "mapping_required") {
        app.insertAdjacentHTML("beforeend", `<section class="panel"><h2>أول أسطر في الملف</h2><div class="tablewrap"><table>
          ${err.details.preview.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div>
          <p class="muted">أسماء الأعمدة غير معروفة. أرسل هذا الملف إلى المطوّر ليضيف هذه الأسماء.</p></section>`);
      }
    } finally { go.disabled = false; go.textContent = "تحليل الملف"; }
  });
}

async function viewImportRun(id) {
  const r = await api(`/api/imports/${encodeURIComponent(id)}`);
  const c = r.report.counts || {};
  const open = r.status === "analyzed";
  const attention = r.rows.filter((x) => ["review", "error"].includes(x.action));
  app.innerHTML = `
  <section class="panel">
    <div class="row between"><h1>${({ items: "استيراد أصناف", opening_stock: "أرصدة افتتاحية", suppliers: "استيراد موردين", customers: "استيراد عملاء" })[r.kind]} — ${esc(r.filename)}</h1>
      <span class="badge ${open ? "b-warn" : "b-ok"}">${open ? "تقرير مسبق (لم يُطبّق)" : ({ applied: "تم التطبيق", discarded: "ملغاة" }[r.status] || esc(r.status))}</span></div>
    <div class="totals">
      ${Object.entries(ACTION_AR).map(([k, v]) => `<div>${v}<b>${c[k] || 0}</b></div>`).join("")}
      ${r.kind === "opening_stock" ? `<div>إجمالي الكميات في الملف<b>${esc(r.report.source_qty_total)}</b></div>
        <div>قيمة المخزون في الملف<b>${esc(r.report.source_value_total)}</b></div>` : ""}
    </div>
    <h2 class="mt">المشكلات المكتشفة</h2>
    <ul class="issues">${Object.entries(r.report.issues || {}).map(([k, n]) => `<li class="warn">${esc(ISSUE_AR[k] || k)}: ${n}</li>`).join("") || "<li>لا يوجد</li>"}</ul>
    ${r.report.columns ? `<p class="muted">أعمدة مقترح إضافتها: ${r.report.columns.missing_recommended.map(esc).join("، ") || "—"}
      · أعمدة تم تجاهلها: ${r.report.columns.unmapped_headers.map(esc).join("، ") || "—"}${r.report.profile_used ? " · تم استخدام ربط أعمدة محفوظ" : ""}</p>` : ""}
    ${r.report.applied ? `<p class="badge b-ok">تم التطبيق: ${esc(JSON.stringify(r.report.applied))}</p>` : ""}
    ${r.report.reconciliation ? `<p>المطابقة بعد النقل: ${r.report.reconciliation.ok ? "✅ مطابقة" : "⛔ غير مطابقة"}</p>` : ""}
    <div class="row">${open ? `<button class="btn" id="impApply">تطبيق الاستيراد</button>
      <button class="btn secondary" id="impDiscard">إلغاء</button>` : ""}</div>
  </section>
  <section class="panel"><h2>أسطر تحتاج إلى قرار (${attention.length})</h2><div class="tablewrap"><table>
    <thead><tr><th>سطر</th><th>البيانات</th><th>الحالة</th><th>المشكلة</th><th>القرار</th></tr></thead>
    <tbody>${attention.map((x) => `<tr><td>${x.row_no}</td>
      <td>${esc([x.data.code, x.data.name_en || x.data.name_ar, x.data.qty].filter(Boolean).join(" · "))}</td>
      <td>${ACTION_AR[x.action]}</td>
      <td>${x.issues.map((i) => esc(ISSUE_AR[i.code] || i.code) + (i.label ? `: ${esc(i.label)}` : "")).join("<br>")}</td>
      <td>${open ? `<select data-dec="${esc(x.id)}">
        <option value="">${x.decision ? esc(x.decision) : "— اختر —"}</option>
        <option value="skip">تجاهل السطر</option>
        ${packLayoutOptions(x) || (x.action === "review" ? `<option value="create">${r.kind === "items" ? "إضافة كصنف جديد" : "تسجيل الرصيد"}</option>` : "")}
        ${x.target_id && r.kind === "items" ? `<option value="link:${esc(x.target_id)}">ربط بالصنف الموجود</option>` : ""}
      </select>` : esc(x.decision || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">لا يوجد</td></tr>`}</tbody>
  </table></div></section>`;
  app.querySelectorAll("[data-dec]").forEach((s) => s.addEventListener("change", async () => {
    if (!s.value) return;
    let decision = s.value;
    if (decision === "pack:?") {
      const n = prompt("عدد وحدات البيع (الشرائط) في العلبة");
      if (n === null || !/^[0-9]+$/.test(n.trim())) { s.value = ""; return; }
      decision = `pack:${Number(n.trim())}`;
    }
    try { await api(`/api/imports/${id}/decide`, { method: "POST", body: { row_id: s.dataset.dec, decision } }); toast("تم الحفظ"); }
    catch (e) { s.value = ""; toast(e.message, true); }
  }));
  $("#impApply")?.addEventListener("click", async () => {
    if (!confirm("تطبيق الاستيراد؟ العملية تتم مرة واحدة بالكامل أو لا شيء.")) return;
    try { await api(`/api/imports/${id}/apply`, { method: "POST" }); toast("تم الاستيراد بنجاح"); viewImportRun(id); }
    catch (e) { toast(e.message, true); }
  });
  $("#impDiscard")?.addEventListener("click", async () => {
    await api(`/api/imports/${id}/discard`, { method: "POST" }).catch((e) => toast(e.message, true));
    location.hash = "#/import";
  });
}

// ------------------------------------------------------------------ recalls
async function viewRecalls() {
  const alerts = await api("/api/recalls/alerts");
  app.innerHTML = `
  <section class="panel">
    <h1>تنبيهات سحب هيئة الدواء</h1>
    <p class="muted">الصق نص المنشور، وراجع أرقام التشغيلات المقترحة قبل الحفظ. يقارنها البرنامج بالتشغيلات المسجلة لديك من فواتير الشراء، ولا يحرّك المخزون من تلقاء نفسه.</p>
    <form id="rcForm">
      <div class="row">
        <label class="f grow">عنوان المنشور <input name="title" required></label>
        <label class="f">رقم المنشور <input name="notice_no"></label>
        <label class="f"><span>التاريخ</span> ${dmyField('name="notice_date"')}</label>
      </div>
      <label class="f">اسم المستحضر <input name="product_name" required></label>
      <label class="f">نص المنشور (اختياري — لاستخراج التشغيلات) <textarea name="raw_text" rows="3"></textarea></label>
      <div class="row"><button class="btn secondary" type="button" id="rcExtract">استخراج التشغيلات</button></div>
      <label class="f">أرقام التشغيلات (افصل بينها بمسافة أو فاصلة) <input name="batches" required></label>
      <button class="btn" type="submit">حفظ ومطابقة</button>
    </form>
  </section>
  <section class="panel"><h2>تشغيلات مطابقة تحتاج إلى قرار (${alerts.length})</h2><div class="tablewrap"><table>
    <thead><tr><th>الصنف لديك</th><th>التشغيلة</th><th>الكمية في المخزون</th><th>المنشور</th><th>أساس المطابقة</th><th>القرار</th></tr></thead>
    <tbody>${alerts.map((a) => `<tr class="${a.qty_in_stock > 0 ? "has-err" : ""}">
      <td>${esc(a.item_label)}</td><td>${esc(a.batch_no)}</td><td>${a.qty_in_stock}</td>
      <td>${esc(a.title)}${a.notice_no ? ` (${esc(a.notice_no)})` : ""}<div class="raw">${esc(a.product_name)}</div></td>
      <td>${a.match_basis === "batch+name" ? `<span class="badge b-err">${PREFS.emoji === "on" ? "⛔ " : ""}تشغيلة + اسم</span>` : `<span class="badge b-warn">${PREFS.emoji === "on" ? "⚠ " : ""}رقم التشغيلة فقط — تأكد</span>`}</td>
      <td><button class="btn small" data-rc="${esc(a.id)}" data-st="confirmed">مؤكد — سحب الكمية</button>
        <button class="btn small secondary" data-rc="${esc(a.id)}" data-st="not_ours">ليست نفس المستحضر</button></td></tr>`).join("")
      || `<tr><td colspan="6" class="muted">لا توجد تشغيلات مطابقة</td></tr>`}</tbody></table></div></section>`;
  $("#rcExtract").addEventListener("click", async () => {
    const f = $("#rcForm");
    const r = await api("/api/recalls/extract", { method: "POST", body: { text: f.raw_text.value } });
    f.batches.value = r.batches.join(" ");
    toast(r.batches.length ? "راجع الأرقام المقترحة قبل الحفظ" : "لم يتم العثور على أرقام تشغيلات", !r.batches.length);
  });
  $("#rcForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      await api("/api/recalls", { method: "POST", body: { title: f.title.value, notice_no: f.notice_no.value || null,
        notice_date: dmySent(f.notice_date), raw_text: f.raw_text.value || null,
        items: [{ product_name: f.product_name.value, batch_numbers: f.batches.value.split(/[\s,،]+/).filter(Boolean) }] } });
      toast("تم الحفظ والمطابقة"); viewRecalls();
    } catch (err) { toast(err.message, true); }
  });
  app.querySelectorAll("[data-rc]").forEach((b) => b.addEventListener("click", async () => {
    const note = b.dataset.st === "not_ours" ? prompt("سبب أنها ليست نفس المستحضر:") : null;
    if (b.dataset.st === "not_ours" && !note) return;
    try { await api(`/api/recalls/alerts/${b.dataset.rc}`, { method: "POST", body: { status: b.dataset.st, note } }); viewRecalls(); }
    catch (err) { toast(err.message, true); }
  }));
}

// ------------------------------------------------------------------ inventory count
async function viewCounts() {
  const list = await api("/api/counts");
  const canManage = ME.permissions.includes("inventory.adjust");
  app.innerHTML = `
  <section class="panel">
    <h1>الجرد</h1>
    ${canManage ? `<form id="cntForm" class="row">
      <label class="f grow">اسم الجرد <input name="title" required placeholder="مثال: جرد رف A"></label>
      <label class="f">النطاق <select name="scope"><option value="full">شامل</option><option value="category">قسم واحد (جرد جزئي)</option><option value="location">مواقع محددة</option></select></label>
      <label class="f">القسم <select name="cat"><option value="">—</option>${(await loadCats()).map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${c.items})</option>`).join("")}</select></label>
      <label class="f">المواقع (إذا كان النطاق مواقع) <input name="locations" placeholder="A1, A2"></label>
      <button class="btn" type="submit">بدء جرد</button></form>` : ""}
    ${canManage ? `<div class="row mt"><button class="btn secondary" id="cntDaily">جرد يومي صغير (10 أصناف)</button>
      <span class="muted">البرنامج بيختار أصناف قيمتها عالية أو بتتباع كتير أو كان فيها فرق قبل كده. البيع شغال عادي أثناء الجرد: الكمية المتوقعة بتتحسب بعد اللي اتباع.</span></div>
      <div id="cntPick" class="muted small"></div>` : ""}
  </section>
  <section class="panel"><table><thead><tr><th>الجرد</th><th>النطاق</th><th>الحالة</th><th>التاريخ</th></tr></thead>
    <tbody>${list.map((c) => `<tr><td><a href="#/counts/${esc(c.id)}">${esc(c.title)}</a></td><td>${{ full: "شامل", location: "مواقع", items: "أصناف / قسم" }[c.scope] || esc(c.scope)}</td>
      <td>${{ open: "مفتوح", approved: "معتمد", cancelled: "ملغي" }[c.status]}</td><td>${esc(dayOf(c.created_at))}</td></tr>`).join("")
      || `<tr><td colspan="4" class="muted">لا يوجد</td></tr>`}</tbody></table></section>`;
  if (canManage) api("/api/counts/daily-pick").then(({ items }) => {
    if ($("#cntPick")) $("#cntPick").innerHTML = items.length ? `هيتجرد: ${items.map((x) => `${esc(x.label)} (${esc(x.why)})`).join("، ")}` : "مفيش أصناف محتاجة جرد النهارده";
  }).catch(() => {});
  $("#cntDaily")?.addEventListener("click", async () => {
    try { const r = await api("/api/counts", { method: "POST", body: { daily: true } }); location.hash = `#/counts/${r.id}`; }
    catch (err) { toast(err.message, true); }
  });
  $("#cntForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      const r = await api("/api/counts", { method: "POST", body: { title: f.title.value, scope: f.scope.value, category_id: f.cat.value || null,
        locations: f.locations.value.split(/[,،]/).map((x) => x.trim()).filter(Boolean) } });
      location.hash = `#/counts/${r.id}`;
    } catch (err) { toast(err.message, true); }
  });
}

let COUNT_ITEM = null;
let COUNT_SCOPE = null;          // {items, total, counted, remaining, has_more}: the count's list, a page at a time
const COUNT_PAGE = 200;          // rows per page of that list (the server caps it at 500)

async function viewCountSession(id, knownPage = null) {
  const canManage = ME.permissions.includes("inventory.adjust");
  COUNT_ITEM = null; COUNT_SCOPE = null;
  // review closed-report P2-3: a closed count (approved or cancelled) takes no entries, and neither does a count
  // whose state could not be read: the form, «حفظ» and «إلغاء الجرد» are drawn only for a count known to be open.
  // Its own status comes with the first page of its list, the page the list needs anyway, before anything is drawn.
  // Codex P2 on this read: it is an await, so its answer can land after the cashier went to another count. The screen
  // this view was opened for is remembered before the request, and a view that is no longer the one in front draws
  // nothing at all: not its form, not its list, and nothing that would record on the count it left.
  const current = onThisScreen();
  // a page the screen has already read (the read that failed and the second one that answered) is the page it draws
  // from: the same screen is drawn again from that answer, never «حالة الجرد غير معروفة» with a list under it
  let firstPage = knownPage, readError = null;
  if (!firstPage) {
    try { firstPage = await api(`/api/counts/${id}/items?offset=0&limit=${COUNT_PAGE}`); }
    catch (err) { readError = err; }
    if (!current()) return;
  }
  const status = firstPage ? firstPage.status : "";
  const closed = status !== "" && status !== "open";
  const entry = !!firstPage && !closed;          // the entry form belongs to a count known to be open
  // no answer is not «open»: the screen says what went wrong and offers the read again, and draws no form
  const noEntryNote = closed
    ? (status === "approved"
      ? `<p class="badge b-warn">هذا الجرد معتمد ومقفول. الشاشة للعرض فقط، ولا يوجد تسجيل ولا إلغاء.</p>`
      : `<p class="badge b-warn">هذا الجرد ملغي ومقفول. الشاشة للعرض فقط، ولا يوجد تسجيل ولا إلغاء.</p>`)
    : `<p class="badge b-err">تعذر قراءة حالة الجرد: ${esc(readError?.message || "")}</p>
      <p><button class="btn secondary small" id="cntRetry" type="button">إعادة المحاولة</button></p>`;
  app.innerHTML = `
  <section class="panel">
    <div class="row between"><h1>تسجيل الجرد</h1><span class="row">${canManage && entry ? `<button class="btn danger small" id="cntCancel" type="button">إلغاء الجرد</button>` : ""}<a href="#/counts">رجوع</a></span></div>
    ${entry ? `<p class="muted">امسح الباركود بالقارئ أو اكتب الاسم. الكميات بالعلبة والوحدة زي شاشة البيع وللصنف اللي ملوش عبوة بالوحدة.</p>
    <div class="row">
      <label class="f grow">باركود أو اسم الصنف <input id="cntQ" autocomplete="off" autofocus></label>
      ${"BarcodeDetector" in window ? `<button class="btn secondary" id="cntCam" type="button">كاميرا</button>` : ""}
    </div>` : noEntryNote}
    <div class="row between mt">
      <span id="cntProg" class="badge b-info" hidden></span>
      ${entry ? `<button class="btn secondary small" id="cntNext" type="button" hidden>التالي الذي لم يُجرد بعد</button>` : ""}
    </div>
    <video id="cntVideo" playsinline hidden class="scanvideo"></video>
    <div id="cntPick"></div>
    <div id="cntItem" class="mt"></div>
  </section>
  <section class="panel"><h2>أصناف الجرد</h2>
    <div class="cnt-list"><table><thead><tr><th>الصنف</th><th>الموقع</th><th>الحالة</th></tr></thead>
      <tbody id="cntList"><tr><td colspan="3" class="muted">جارٍ التحميل…</td></tr></tbody></table></div>
    <p><button class="btn secondary small" id="cntMore" type="button" hidden></button></p></section>
  ${canManage ? `<section class="panel"><div class="row between"><h2>الفروق</h2>
    <button class="btn secondary" id="cntVar">تحديث الفروق</button></div><div id="cntVarBox" class="muted">اضغط «تحديث الفروق» لعرضها</div></section>` : ""}`;
  $("#cntCancel")?.addEventListener("click", (e) => {
    if (!confirm("إلغاء هذا الجرد؟ الكميات اللي اتسجلت فيه هتتشال من الجرد ومفيش أي رصيد في المخزون هيتغير. مش هينفع ترجعه بعد كده، وتقدر تبدأ جرد جديد.")) return;
    withBusy(e.currentTarget, async () => {
      try { await api(`/api/counts/${id}/cancel`, { method: "POST", body: {} }); toast("تم إلغاء الجرد — ماتغيّرش أي رصيد"); location.hash = "#/counts"; }
      catch (err) { toast(err.message, true); if (err.code === "session_closed") location.hash = "#/counts"; }
    });
  });
  // the state could not be read: the same page again, and the screen draws itself from its answer
  $("#cntRetry")?.addEventListener("click", () => viewCountSession(id));
  const q = $("#cntQ");
  let foundMode = false;           // an item with no balance: counted with a lot and an expiry (inventory.adjust only)
  // «ملوش رصيد» is one state of the line, whether he pressed the button now or the screen came back with it:
  // the batch and the expiry boxes open and «إضافة على السابق» is out of reach
  const enterFound = () => {
    foundMode = true;
    $("#cntAdd").checked = false; $("#cntAdd").disabled = true;
    $("#cntFoundBox").hidden = false; $("#cntBatch").focus();
  };
  const chooseItem = (it) => {
    // review P2-3: no form on a closed count, and none while its state is unknown
    if (!entry) return toast(closed ? "الجرد مقفول: لا يوجد تسجيل فيه" : "حالة الجرد غير معروفة: اضغط «إعادة المحاولة»", true);
    foundMode = false;
    COUNT_ITEM = it;
    const ps = Math.max(1, it.pack_size || 1), mix = ps > 1 && !it.is_service;   // ADR-021: same pair as a sale line
    $("#cntPick").innerHTML = "";
    $("#cntItem").innerHTML = `<div class="panel"><b>${bidi(upperEn(it.name_en || it.name_ar))}</b>
      <div class="muted">${esc(it.strength_norm || "")} ${esc(it.dosage_form || "")} — العبوة ${it.pack_size} ${esc(unitName(it))} — موقع ${esc(it.location || "—")}</div>
      <div class="row mt">${mix
        ? `<label class="f">${esc(packName(it))} <input id="cntQtyP" type="number" min="0" step="1" inputmode="numeric"></label>
           <span class="plus">+</span>
           <label class="f">${esc(unitName(it))} <input id="cntQty" type="number" min="0" step="1" inputmode="numeric"></label>`
        : `<label class="f">الكمية (${esc(unitName(it))}) <input id="cntQty" type="number" min="0" step="1" inputmode="numeric"></label>`}
      <span id="cntMixOut" class="muted small"></span>
      <label class="f">الموقع <input id="cntLoc" value="${esc(it.location || "")}"></label>
      <label class="f"><span>إضافة على السابق</span><input id="cntAdd" type="checkbox"></label>
      <button class="btn" id="cntSave">حفظ</button>
      ${canManage ? `<button class="btn secondary" id="cntFound" type="button">ملوش رصيد؟ سجّله بتشغيلة</button>` : ""}</div>
      <div id="cntFoundBox" class="row mt" hidden><label class="f">رقم التشغيلة <input id="cntBatch" autocomplete="off"></label>
      <label class="f">الصلاحية <input id="cntExp" autocomplete="off" placeholder="1128"></label>
      <p class="muted small grow">هتتسجل زيادة وتتعتمد في تقرير الفروق. لو مفيش تكلفة مسجلة للصنف ده، التكلفة هتفضل «مش معروفة» (مش صفر) ومش هتدخل في الربح.</p></div></div>`;
    // the base units the two boxes add up to, while they are being typed: 30 + 4 shows 604 on the screen too
    const showQty = () => {
      const q = countedQty($("#cntQtyP")?.value, $("#cntQty").value, ps);
      $("#cntMixOut").textContent = q == null ? "" : `= ${q} وحدة`;
    };
    $("#cntQtyP")?.addEventListener("input", showQty);
    $("#cntQty").addEventListener("input", showQty);
    ($("#cntQtyP") || $("#cntQty")).focus();
    $("#cntFound")?.addEventListener("click", enterFound);
    $("#cntExp")?.addEventListener("keydown", (e) => { if (e.key === "Enter") save(false); });
    $("#cntSave").addEventListener("click", () => save(false));
    // Enter on the box count saves when no units were typed, and moves to the units box when some were
    $("#cntQtyP")?.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      if (String($("#cntQty").value).trim() === "") save(false); else $("#cntQty").focus();
    });
    $("#cntQty").addEventListener("keydown", (e) => { if (e.key === "Enter") save(false); });
  };
  // The count's own list and its counter, a page at a time: every item of the scope with what was counted of it,
  // and «تم جرد X من Y» over the whole scope. The counter is a server aggregate and the rows come in pages, so
  // opening the screen on 30,000 items costs what 379 costs (review P2: one answer holding every row was 932 KB
  // and 440 ms of drawing at 3,001 items). The old screen had no list at all above 50 items.
  const setProg = () => {
    const el = $("#cntProg");
    if (el && COUNT_SCOPE) el.textContent = `تم جرد ${COUNT_SCOPE.counted} من ${COUNT_SCOPE.total}`;
  };
  const paintMore = () => {                       // «اعرض أكتر» says how much of the scope is on the page
    const more = $("#cntMore");
    if (!more || !COUNT_SCOPE) return;
    more.hidden = !COUNT_SCOPE.has_more;         // nothing left: the button goes, never «(379 من 379)»
    more.textContent = COUNT_SCOPE.has_more
      ? `اعرض أكتر (${COUNT_SCOPE.items.length} من ${COUNT_SCOPE.total})` : "اعرض أكتر";
  };
  const rowHtml = (it, i) => `<tr class="clickable${it.counted ? " counted" : ""}" data-ci="${i}">
      <td>${itemHtml(it)}</td><td>${esc(it.location || "—")}</td>
      <td>${it.counted ? "تم جرده" : "لم يُجرد"}</td></tr>`;
  const paintRows = (from) => {
    const box = $("#cntList");
    if (!box || !COUNT_SCOPE) return;
    if (!from) box.innerHTML = COUNT_SCOPE.items.length ? ""
      : `<tr><td colspan="3" class="muted">لا توجد أصناف في نطاق هذا الجرد</td></tr>`;
    if (COUNT_SCOPE.items.length) box.insertAdjacentHTML("beforeend",
      COUNT_SCOPE.items.slice(from).map((it, k) => rowHtml(it, from + k)).join(""));
    paintMore();
  };
  const setCounter = (p) => {                     // the counter is the server's, never counted up locally
    if (!COUNT_SCOPE) return;
    COUNT_SCOPE.total = p.total; COUNT_SCOPE.counted = p.counted; COUNT_SCOPE.remaining = p.remaining;
    setProg();
    if ($("#cntProg")) $("#cntProg").hidden = false;
    const next = $("#cntNext");
    if (next) next.hidden = !p.remaining;
  };
  const loadScope = async (more) => {
    const offset = more && COUNT_SCOPE ? COUNT_SCOPE.items.length : 0;
    const had = offset;
    const p = await api(`/api/counts/${id}/items?offset=${offset}&limit=${COUNT_PAGE}`);
    if (more && COUNT_SCOPE) {
      COUNT_SCOPE.items = COUNT_SCOPE.items.concat(p.items);
      COUNT_SCOPE.has_more = p.has_more;      // the last page's own answer turns the button off (review v3)
    } else COUNT_SCOPE = { ...p, items: p.items.slice() };
    setCounter(COUNT_SCOPE);
    paintRows(had);
    return p;                                   // the answer itself, for the screen that has to be drawn again from it
  };
  // after a saved entry: its row if it is on the page, and the counter from the server — so a recount of an item
  // on a page that is not loaded cannot make the counter lie
  const markCounted = (itemId) => {
    if (!COUNT_SCOPE) return;
    const i = COUNT_SCOPE.items.findIndex((x) => x.id === itemId);
    if (i >= 0 && !COUNT_SCOPE.items[i].counted) {
      COUNT_SCOPE.items[i].counted = true;
      const tr = $(`#cntList tr[data-ci="${i}"]`);
      if (tr) { tr.classList.add("counted"); const c = tr.lastElementChild; if (c) c.textContent = "تم جرده"; }
    }
    api(`/api/counts/${id}/items?offset=0&limit=1`).then(setCounter).catch(() => {});
  };
  // the page read above to know the count's state is the one drawn here: the screen asks for it once, not twice
  if (firstPage) { COUNT_SCOPE = { ...firstPage, items: firstPage.items.slice() }; setCounter(COUNT_SCOPE); paintRows(0); }
  // the read the screen could not make answered on its own: the screen is drawn again from that answer, so the line
  // about the count's state, the form and the list are one answer's, and the retry is not the only way out of it
  else loadScope(false).then((p) => { if (p && current()) viewCountSession(id, p); }).catch(() => {
    if ($("#cntList")) $("#cntList").innerHTML = `<tr><td colspan="3" class="muted">تعذر تحميل قائمة الأصناف</td></tr>`;
  });
  // a row picks that item, the same way the search does
  $("#cntList")?.addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-ci]");
    if (!tr || !COUNT_SCOPE) return;
    chooseItem(COUNT_SCOPE.items[+tr.dataset.ci]);
    $("#cntItem")?.scrollIntoView({ block: "nearest" });
  });
  $("#cntMore")?.addEventListener("click", (e) => withBusy(e.currentTarget, async () => {
    try { await loadScope(true); } catch (err) { toast(err.message, true); }
  }));
  // «التالي الذي لم يُجرد بعد»: the first item of the scope with no entry yet, in the list's own order (server)
  $("#cntNext")?.addEventListener("click", (e) => withBusy(e.currentTarget, async () => {
    try {
      const r = await api(`/api/counts/${id}/next`);
      setCounter(r);
      if (!r.item) {                    // someone else counted the rest: the button goes and the rows say so
        loadScope(false).catch(() => {});
        return toast("تم جرد كل الأصناف");
      }
      chooseItem(r.item);
      $("#cntItem")?.scrollIntoView({ block: "nearest" });
    } catch (err) { toast(err.message, true); }
  }));
  // ADR-021: the two boxes are what is typed, the base units are what the stocktake stores (the model is unchanged)
  const typedCount = () => {
    const ps = Math.max(1, COUNT_ITEM?.pack_size || 1);
    return ps > 1 && !COUNT_ITEM?.is_service
      ? countedQty($("#cntQtyP")?.value, $("#cntQty").value, ps) : typedWhole($("#cntQty").value);
  };
  let saving = false;
  const save = async (recount, confirmRepeat = false, reason = "", confirmBig = false) => {
    const qty = typedCount();
    if (qty === null || Number.isNaN(Number(qty)) || Number(qty) < 0) return toast("اكتب كمية صحيحة", true);
    if (saving && !recount && !confirmRepeat) return;      // QA-29: a double click sends one entry
    saving = true;
    const current = onThisScreen();       // the count in front of the cashier now: a POST answers after a move too
    try {
      const r = await api(`/api/counts/${id}/entries`, { method: "POST", body: { item_id: COUNT_ITEM.id, qty,
        location: $("#cntLoc").value, mode: $("#cntAdd").checked ? "add" : "set", recount, confirm_repeat: confirmRepeat,
        reason, confirm_big_difference: confirmBig,
          ...(foundMode ? { batch_no: $("#cntBatch").value, expiry: $("#cntExp").value, mode: "set" } : {}) } });
      // the entry is saved even if the cashier moved to another count meanwhile: the screen in front of him is
      // that count's, so it is left alone and nothing is said here about a save that did land
      if (!current() || !COUNT_ITEM) return;
      // the running total after an «إضافة», not only the number typed, and in boxes + units as it was typed
      toast(`تم: ${COUNT_ITEM.name_en || COUNT_ITEM.name_ar} = ${fmtStock(r.qty ?? qty, COUNT_ITEM) || (r.qty ?? qty)}${foundMode ? ` (${$("#cntBatch").value.trim().toUpperCase()}${$("#cntExp").value.trim() ? ` · ${$("#cntExp").value.trim()}` : ""})` : ""}`);
      if (foundMode && r.no_cost) toast("لا توجد تكلفة مسجلة لهذا الصنف: التكلفة غير معروفة، وليست صفرًا", true);
      markCounted(COUNT_ITEM.id);         // the list row and the «جُرد X من Y» counter follow the saved entry
      $("#cntItem").innerHTML = ""; q.value = ""; q.focus();
    } catch (err) {
      // a failure that lands after the cashier left this count is not his to answer either: no question on another
      // count's screen, and no retry that would post this screen's item and quantity to the count he left
      if (!current() || !COUNT_ITEM) return;
      if (err.code === "already_counted" && confirm(`سبق جرد الصنف بكمية ${err.details.qty}. تسجيل جرد جديد بدلًا منه؟`)) { saving = false; return await save(true); }
      // QA-29: the same +N within 2 s (double click or a double scanner read) is asked, never added silently
      if (err.code === "repeat_add") { saving = false; if (confirm(err.message)) return await save(recount, true); toast("ماتضافش تاني"); return; }
      // a counted figure above 10,000 needs a written reason, and one far from the system's needs a confirmation
      if (err.code === "count_reason_required") { saving = false; const why = prompt(err.message); if (why && why.trim()) return await save(recount, confirmRepeat, why.trim(), confirmBig); toast(err.message, true); return; }
      if (err.code === "count_big_difference") { saving = false; if (confirm(err.message)) return await save(recount, confirmRepeat, reason, true); toast(err.message, true); return; }
      toast(err.message, true);
    } finally { saving = false; }
  };
  const lookup = async () => {
    const v = q.value.trim();
    if (!v) return;
    const found = await findItems(v), res = found.items;
    if (res.length === 1 && !found.hint) return chooseItem(res[0]);
    if (!res.length) return toast("الصنف غير موجود: امسح الباركود مرة أخرى أو ابحث بالاسم", true);
    $("#cntPick").innerHTML = hintHtml(found.hint) + `<div class="cands">${res.map((r, i) => `<button class="btn secondary small" data-pk="${i}">${itemHtml(r)}</button>`).join("")}</div>`;
    $("#cntPick").querySelectorAll("[data-pk]").forEach((b) => b.addEventListener("click", () => chooseItem(res[+b.dataset.pk])));
  };
  q?.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); lookup(); } });
  // (د) the same open session comes back with the item and the numbers still as text; the variances box and
  // «تصفير الرصيد» are never filled in for him, and no quantity is ever saved by coming back
  // Codex P2 on v4: only a screen that can put the line back takes it. A first read that failed draws no form, and
  // taking the memory there threw away the item, the quantity, the place and the lot the cashier had typed, so the
  // draw that answered (the automatic one or «إعادة المحاولة») came back empty. The memory stays where it is until a
  // draw knows the count is open, and that draw takes it once and clears it, as before.
  const restore = entry ? screenRestoreFor("counts", `#/counts/${id}`) : null;
  const applyCount = async (saved) => {
    if (!saved || !entry) return;
    if (saved.search) q.value = saved.search;
    if (saved.item_id) {
      const found = saved.search ? await findItems(saved.search).catch(() => null) : null;
      // an item picked from the count's list or by «التالي» has no search text: it comes back by its own id
      const it = found?.items?.find((x) => x.id === saved.item_id)
        || await api(`/api/items/${encodeURIComponent(saved.item_id)}`).catch(() => null);
      if (it) chooseItem(it);
      // a «ملوش رصيد» line comes back as one: the same batch and the same expiry, not a bare quantity
      if (it && saved.found) { enterFound(); $("#cntBatch").value = saved.batch || ""; $("#cntExp").value = saved.exp || ""; }
    }
    if ($("#cntQty")) $("#cntQty").value = saved.qty || "";
    // the box count comes back too, and the base-unit line is drawn again from the two boxes (ADR-021)
    if ($("#cntQtyP")) { $("#cntQtyP").value = saved.qtyP || ""; $("#cntQtyP").dispatchEvent(new Event("input")); }
    if ($("#cntLoc") && typeof saved.loc === "string") $("#cntLoc").value = saved.loc;
    if ($("#cntAdd")) $("#cntAdd").checked = !!saved.add;
    applyScreenScroll({ win: saved.scroll?.win || 0 });
  };
  applyCount(restore?.state);
  // Codex P3 on v4: a screen that did not learn the count's state (its first read failed) writes nothing back. It
  // draws no form, so what it would save is an empty line over the item, the quantity, the place and the lot the cashier
  // typed, and the menu would then hand him that empty line. The memory stays as it was, for the draw that knows the
  // count is open, which takes it once and clears it.
  SCREEN_CAPTURE = firstPage ? () => ({
    kind: "counts", hash: `#/counts/${id}`, state: {
      sessionId: id, search: q?.value || "", item_id: COUNT_ITEM?.id || "",
      qty: $("#cntQty")?.value || "", qtyP: $("#cntQtyP")?.value || "", loc: $("#cntLoc")?.value ?? "", add: !!$("#cntAdd")?.checked,
      found: foundMode, batch: $("#cntBatch")?.value || "", exp: $("#cntExp")?.value || "",
      scroll: { win: Math.round(window.scrollY || 0) },
    },
  }) : null;
  $("#cntCam")?.addEventListener("click", async () => {
    const video = $("#cntVideo");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      video.srcObject = stream; video.hidden = false; await video.play();
      const det = new BarcodeDetector({ formats: ["ean_13", "ean_8", "upc_a", "code_128", "qr_code"] });
      const tick = async () => {
        if (video.hidden) return;
        const codes = await det.detect(video).catch(() => []);
        if (codes.length) {
          stream.getTracks().forEach((t) => t.stop()); video.hidden = true;
          q.value = codes[0].rawValue; lookup(); return;
        }
        requestAnimationFrame(tick);
      };
      tick();
    } catch { toast("تعذر فتح الكاميرا (تحتاج إلى HTTPS أو تصريح الكاميرا)", true); }
  });
  let zeroNoteTimer = null;
  const showVariances = async () => {
    clearTimeout(zeroNoteTimer);
    try {
      const [v, R] = await Promise.all([api(`/api/counts/${id}/variances`), stockReasons()]);
      // owner 09/12/2026: a closed count keeps its report (it is the record of what was counted), but the lot
      // list of a line and «اعتماد التسويات» belong to an open one: every press on an approved or cancelled
      // count comes back «الجرد مغلق» from the server, so the screen does not offer it
      const isOpen = (v.session || {}).status === "open";
      const box = $("#cntVarBox");
      box.className = "";
      box.innerHTML = `<div class="row between"><h2>تقرير الجرد والفروق</h2>${reportTools("count")}</div><div id="cntPre" class="mt"></div><div class="totals"><div>أصناف مجرودة<b>${v.summary.counted_lines}</b></div>
        <div>عجز (وحدات)<b>${v.summary.shortage_units}</b></div><div>زيادة (وحدات)<b>${v.summary.excess_units}</b></div>
        <div>أصناف لم تُجرد ولها رصيد<b>${v.summary.uncounted_items}</b></div></div>
        <div class="tablewrap"><table><thead><tr><th>الصنف</th><th>الرصيد في البرنامج</th><th>المجرود</th><th>مباع أثناء الجرد</th><th>الفرق</th><th>القيمة</th><th></th></tr></thead>
        <tbody>${v.lines.map((l) => `<tr class="${l.difference && !countSkipped(l) ? "has-err" : ""}"><td>${esc(l.label)}${countLotNote(l)}</td><td>${countQtyCell(l.system_qty, l)}</td>
          <td>${countQtyCell(l.counted, l)}</td><td>${l.moves_after_count}</td><td>${countDiffCell(l)}</td><td>${esc(l.value ?? "")}</td>
          <td>${countLineStatus(l, R, isOpen)}</td></tr>`).join("")}</tbody></table></div>
        <div class="row mt noprint"><label class="f">سبب العجز (الافتراضي لكل الأصناف) <select id="cntWhy"><option value="">اختر السبب</option>${reasonOpts(R.adjust, null, false)}</select></label>
          ${v.summary.uncounted_items ? `<label class="f">الأصناف التي لم تُجرد (${v.summary.uncounted_items}) <select id="cntZero"><option value="">اتركها كما هي</option>${reasonOpts(R.adjust, null, false).replace(/<option value="/g, '<option value="zero:')}</select></label><label class="f">ملاحظة التصفير (5 حروف على الأقل) <input id="cntZeroNote" type="text" maxlength="200"></label>` : ""}
          ${isOpen ? `<button class="btn" id="cntApprove" disabled>اعتماد التسويات</button>` : ""}</div>`;
      wireTools("count", () => ({ title: "تقرير الجرد", subtitle: `عجز ${v.summary.shortage_units} وحدة · زيادة ${v.summary.excess_units} وحدة · لم يُجرد ${v.summary.uncounted_items} صنف`, el: box, sheets: [
        { name: "الجرد", columns: [Tx("الصنف"), Tx("التشغيلة / الصلاحية"), N("الرصيد في البرنامج"), N("المجرود"), N("مباع أثناء الجرد"), N("الفرق"), { label: "القيمة (ج)", type: "num" }, Tx("ملاحظة")],
          rows: v.lines.map((l) => [l.label, countLotText(l), l.system_qty, l.counted, l.moves_after_count, l.difference, l.value ?? "", l.problem || ""]) }] }));
      // (ج) the pre-approval check (owner 08/12/2026): what stops the approval and what leaves the money
      // unclear, one line at a time, before the press. The server lists it and keeps every approval rule; this
      // screen only prints it and keeps the button honest — the same lines that stop the approval stop it here.
      // The reason the approver picks is part of the check, so a change of reason re-runs it.
      let PRE = null;
      const refreshPrecheck = async () => {
        // every check takes the next number, and only the answer to the newest one paints the screen: an answer to an
        // older check (the note as it was a moment ago) that lands later is dropped instead of taking the button over
        const seq = (refreshPrecheck.seq = (refreshPrecheck.seq || 0) + 1);
        const reasons = {};
        box.querySelectorAll("[data-why]").forEach((sel) => { if (sel.value) reasons[sel.dataset.why] = sel.value; });
        const z = $("#cntZero")?.value || "", zero = z.startsWith("zero:");
        const zeroNote = zero ? ($("#cntZeroNote")?.value || "").trim() : "";
        const answer = await api(`/api/counts/${id}/precheck`, { method: "POST", body: { reasons, shortage_reason: $("#cntWhy")?.value || null,
          zero_uncounted: zero, reason: zeroNote || null, zero_reason: zero ? z.slice(5) : null,
          // the report this screen is showing (Codex audit 10/12/2026 S3): a recount recorded after it is a refusal
          lines_confirmation: v.lines_confirmation || null,
          uncounted_item_ids: zero ? v.uncounted_with_stock.map((u) => u.item_id) : undefined } }).catch(() => null);
        if (seq !== refreshPrecheck.seq) return;   // a newer check is already on its way; its answer is the one that counts
        PRE = answer;
        if ($("#cntPre")) $("#cntPre").innerHTML = PRE ? countPrecheckHtml(PRE) : "";
        const btn = $("#cntApprove");
        // a closed count takes no approval either (review P2-2)
        const shut = !!(PRE && PRE.session && PRE.session.status && PRE.session.status !== "open");
        if (btn) btn.disabled = !!(shut || (PRE && PRE.blocking.length));   // a check that failed to load never locks the button
      };
      box.querySelectorAll("[data-why]").forEach((sel) => sel.addEventListener("change", refreshPrecheck));
      $("#cntWhy")?.addEventListener("change", refreshPrecheck);
      $("#cntZero")?.addEventListener("change", refreshPrecheck);
      // the note is typed letter by letter: the check is sent once the typing pauses (300 ms), not on every letter
      $("#cntZeroNote")?.addEventListener("input", () => { clearTimeout(zeroNoteTimer); zeroNoteTimer = setTimeout(refreshPrecheck, 300); });
      refreshPrecheck();
      // the press is drawn only on an open count: a closed report has no button on it, and nothing to listen to
      if ($("#cntApprove")) $("#cntApprove").addEventListener("click", async () => {
        const reasons = {};
        box.querySelectorAll("[data-why]").forEach((sel) => { if (sel.value) reasons[sel.dataset.why] = sel.value; });
        const z = $("#cntZero")?.value || "", zero = z.startsWith("zero:");
        const short = countNeedsReason(v.lines, reasons);
        if (short.length && !$("#cntWhy").value) { toast("اختر سبب العجز (لكل الأصناف أو لكل صنف)", true); $("#cntWhy").focus(); return; }
        let reason = null;
        if (zero) { reason = ($("#cntZeroNote")?.value || "").trim() || prompt(`سيُصفَّر ${v.summary.uncounted_items} صنف لم يُجرد. اكتب ملاحظة (5 حروف على الأقل):`); if (!reason) return; }
        // ADR-021: a large adjustment is shown in money and asked about once, before the one press that posts it
        const big = countLargeAdjustment(v);
        if (big.large && !confirm(countLargeMessage(big, v.summary))) return;
        if (!confirm("اعتماد الجرد وتسجيل التسويات في المخزون؟")) return;
        try {
          await api(`/api/counts/${id}/approve`, { method: "POST", body: { zero_uncounted: zero, reason, reasons, shortage_reason: $("#cntWhy").value || null, zero_reason: zero ? z.slice(5) : null,
            // the report on the screen, not whatever the server holds now (Codex audit 10/12/2026 S3)
            lines_confirmation: v.lines_confirmation || null,
            uncounted_item_ids: zero ? v.uncounted_with_stock.map((u) => u.item_id) : undefined } });
          toast("تم اعتماد الجرد"); location.hash = "#/counts";
        } catch (err) {
          toast(err.message, true);
          if (err.code === "count_problems") refreshPrecheck();
          // the figures in the report moved under him (Codex audit 10/12/2026 S3): read the report again
          if (err.code === "count_changed") showVariances();
        }
      });
      // request (أ) (owner 08/12/2026): the increase of an item-level line is booked on a lot of the same item picked
      // here, on the line itself, and the report comes back with the lot written beside it
      box.querySelectorAll("[data-lotgo]").forEach((btn) => btn.addEventListener("click", async () => {
        const sel = box.querySelector(`select[data-lot="${btn.dataset.lotgo}"]`);
        const batchId = sel?.value || "";
        if (!batchId) { toast("اختر التشغيلة التي عليها الزيادة أولاً", true); sel?.focus(); return; }
        btn.disabled = true;
        try {
          const r = await api(`/api/counts/${id}/lines/batch`, { method: "POST", body: { item_id: btn.dataset.lotgo, batch_id: batchId } });
          toast(`تم: الزيادة تتسجل على تشغيلة ${r.batch_no || ""} عند اعتماد الجرد`);
          await showVariances();
        } catch (err) { btn.disabled = false; toast(err.message, true); }
      }));
    } catch (err) { toast(err.message, true); }
  };
  $("#cntVar")?.addEventListener("click", showVariances);
}

// ------------------------------------------------------------------ stock reasons (أسباب تغيير الرصيد)
let STOCK_REASONS = null;
async function stockReasons() { return (STOCK_REASONS ||= await api("/api/stock/reasons")); }
// options for a reason <select>; up=true shows only reasons that can add stock, false only the ones that remove
function reasonOpts(map, selected, up) {
  return Object.entries(map).filter(([k]) => up == null || (up ? ["found", "entry_error", "other"].includes(k) : k !== "found"))
    .map(([k, t]) => `<option value="${k}" ${k === selected ? "selected" : ""}>${esc(t)}</option>`).join("");
}

// M-011 v3: a line the server skipped is not ours to adjust (a hospital-owned lot). It takes no reason and the
// approval asks for none; the screen says why the line is left alone instead of offering a reason dropdown.
function countSkipped(l) {
  return !!(l && l.skipped);
}
// The problem label of one counted line. A code the screen does not know used to read «رصيد سالب», which is a
// different problem and hid the server's own message (review 04/12, M-046).
function countProblemLabel(problem, message) {
  const known = {
    negative_after_sales: "رصيد سالب",
    mixed_levels: "جرد بالتشغيلة وبدونها معًا",
    adjusted_since_count: "اتعدّل بعد العدّ: أعد عدّه",
    moved_between_counts: "اتباع بين عدّتين: أعد عدّه",
  };
  return known[problem] || message || "مشكلة في السطر";
}
// the lot a differences line is about: «تشغيلة X · 11/2028», and «جديدة» when the books had none of it
function countLotText(l) {
  if (!l.batch_no && !l.expiry_date) return "";
  const e = l.expiry_date ? (l.expiry_precision === "month" ? `${l.expiry_date.slice(5, 7)}/${l.expiry_date.slice(0, 4)}` : l.expiry_date) : "";
  return `${l.batch_no || ""}${e ? ` · ${e}` : ""}`;
}
function countLotNote(l) {
  const t = countLotText(l);
  return t ? `<div class="muted small"><span>تشغيلة</span> <bdi>${esc(t)}</bdi>${l.is_new ? ` <span class="badge b-ok">جديدة</span>` : ""}</div>` : "";
}
// ADR-021: a counted quantity and the difference read in the item's own boxes and units, with the base units under
// them: «28 علبة + 4» beside the bare base-unit figure, so a person sees the box that is missing.
function countQtyCell(q, l) {
  if (q == null) return "";
  const mix = Math.max(1, l.pack_size || 1) > 1;
  return `<bdi>${esc(fmtStock(q, l) || "0")}</bdi>${mix ? `<div class="muted small">${q} وحدة</div>` : ""}`;
}
function countDiffCell(l) {
  const d = l.difference || 0;
  if (!d) return "<bdi>0</bdi>";
  // no cross mark here: this cell is inside #cntVarBox, and that box is what reportTools("count") prints — a symbol on a
  // count report is the defect the design found on the shift report; the row keeps its has-err colour on screen
  const units = `${d > 0 ? "+" : "−"}${Math.abs(d)} وحدة`;
  if (Math.max(1, l.pack_size || 1) <= 1) return `<bdi>${units}</bdi>`;
  return `<bdi>${esc(fmtStockSigned(d, l))}</bdi><div class="muted small">${units}</div>`;
}
// ADR-021 (docs/DECISIONS.md): when a count adjustment is large enough to stop and ask. Two independent tests on
// every line: its money (100 EGP or more) or its shelf (one full pack, or 20 units for an item with no pack) — either
// one opens the question, so a whole box off a cheap fast mover is never waved through for being cheap. Plus the whole
// adjustment at 1,000 EGP. The gate lives in this screen only; the approval path and the server's rules are untouched.
// The first two numbers MUST change together with CHECK_LARGE_LINE_PIASTERS / CHECK_LARGE_UNITS in
// app/inventory/counting.py (the pre-approval check names the same lines) — ADR-021 is the rule itself.
const COUNT_LARGE_LINE = 10000;        // piasters: one line's difference worth 100.00 EGP
const COUNT_LARGE_ALL = 100000;        // piasters: the whole adjustment worth 1,000.00 EGP
const COUNT_LARGE_UNITS = 20;          // base units: one shelf pack, for an item with no pack
function countLargeLines(v) {
  return (v.lines || []).filter((l) => {
    if (countSkipped(l) || !l.difference) return false;
    if (l.value_piasters != null && Math.abs(l.value_piasters) >= COUNT_LARGE_LINE) return true;
    const ps = Math.max(1, l.pack_size || 1);
    return Math.abs(l.difference) >= (ps > 1 ? ps : COUNT_LARGE_UNITS);
  });
}
function countLargeAdjustment(v) {
  const lines = countLargeLines(v);
  const s = v.summary || {};
  const gross = (s.shortage_value_piasters || 0) + (s.excess_value_piasters || 0);
  return { large: lines.length > 0 || gross >= COUNT_LARGE_ALL, lines };
}
// the money of the whole adjustment, summed by the server in piasters; the screen only prints it
function countLargeMessage(big, s) {
  const money = (p) => `${p < 0 ? "−" : ""}${(Math.abs(p) / 100).toFixed(2)} ج`;
  const out = ["الفرق في الجرد كبير:",
    ...big.lines.slice(0, 3).map((l) => `${l.label}: ${fmtStockSigned(l.difference, l)} (${l.difference > 0 ? "+" : "−"}${Math.abs(l.difference)} وحدة)`) ];
  if (big.lines.length > 3) out.push("وفي سطور تانية كمان");
  if (s.adjustment_value_piasters == null) out.push("قيمة التسوية مش ظاهرة: محتاجة صلاحية عرض التكلفة");
  else if (!s.shortage_value_piasters && !s.excess_value_piasters) out.push(`قيمة التسوية كلها: ${money(0)}`);
  else {
    if (s.shortage_value_piasters) out.push(`قيمة العجز: ${money(s.shortage_value_piasters)}`);
    if (s.excess_value_piasters) out.push(`قيمة الزيادة: ${money(s.excess_value_piasters)}`);
    if (s.shortage_value_piasters && s.excess_value_piasters) out.push(`الصافي: ${money(s.adjustment_value_piasters)}`);
  }
  if (s.uncosted_lines) out.push("وفي سطور بدون تكلفة مسجلة مش داخلة في القيمة");
  out.push("اعتماد التسويات هيغيّر رصيد المخزون بالأرقام دي. متأكد؟");
  return out.join("\n");
}
function countLineStatus(l, R, open = true) {
  if (countSkipped(l)) return `<span class="badge b-warn">تشغيلة ملك المستشفى: اتسابت كما هي</span>`;
  // request (أ): an increase on an item with an expired or withdrawn lot is fixed on the line itself
  // owner 09/12/2026 (P2-1): a closed count has nothing left to choose or approve, so the line keeps a neutral
  // badge that says what it is — no list, and no «اختر التشغيلة … واعتمد» instruction to send him looking for one
  if (l.problem === "surplus_requires_batch") {
    return open ? countLotPicker(l) : `<span class="badge">زيادة من غير تشغيلة</span>`;
  }
  if (l.problem) return `<span class="badge b-err" title="${esc(l.problem_message || l.problem)}">${esc(countProblemLabel(l.problem, l.problem_message))}</span>`;
  if (l.surplus_batch && l.difference > 0) {
    // on an open count the badge says when the increase is booked; a closed one has no approval left to wait for
    const picked = open
      ? `<span class="badge b-ok" title="الزيادة تتسجل على التشغيلة عند اعتماد الجرد">الزيادة على التشغيلة المختارة</span>`
      : `<span class="badge b-ok">الزيادة على التشغيلة المختارة</span>`;
    // the same list, still open, on the lot the counter picked: a lot chosen by mistake is changed here and not
    // only by leaving the screen. Without the list (a reloaded screen) the badge alone is drawn, never an empty one.
    return l.batch_choices && open ? `${picked}${countLotPicker(l)}` : picked;
  }
  if (l.difference < 0) return `<select data-why="${esc(l.item_id)}|${esc(l.batch_key || "")}" class="noprint"><option value="">السبب: مثل الافتراضي</option>${reasonOpts(R.adjust, null, false)}</select>`;
  return l.difference > 0 ? "زيادة وُجدت" : "";
}
// request (أ) (owner 08/12/2026): the lot the increase of a counted line is booked on, chosen on the line: the item's
// own lots with the expired and the withdrawn ones marked, so nobody has to find a batch number by hand.
function countLotPicker(l) {
  const chosen = (l.surplus_batch || {}).id || "";       // the lot already picked for this line, if any
  const opts = (l.batch_choices || []).map((b) => {
    const lot = countLotText({ batch_no: b.batch_no, expiry_date: b.expiry_date, expiry_precision: b.expiry_precision });
    const mark = b.recalled ? " · مسحوبة" : b.expired ? " · منتهية" : "";
    // review 715 (P2): two lots of one batch number and one expiry, at two public prices, read the same on the list;
    // where that happens the public price is printed beside the lot, so the counter picks by the price on the box.
    const price = b.same_lot ? ` · سعر الجمهور ${b.public_price == null ? "بدون سعر" : money(b.public_price) + " ج"}` : "";
    return `<option value="${esc(b.id)}"${b.id === chosen ? " selected" : ""}>${esc(lot || "بدون رقم")}${mark}${price} · رصيد ${b.qty}</option>`;
  }).join("");
  return `<div class="row"><select data-lot="${esc(l.item_id)}" class="noprint"><option value="">اختر التشغيلة التي عليها الزيادة</option>${opts}</select>
    <button class="btn small secondary noprint" type="button" data-lotgo="${esc(l.item_id)}">الزيادة على التشغيلة</button></div>
    <div class="muted small">توجد تشغيلة منتهية أو مسحوبة: الزيادة تتسجل على تشغيلة من نفس الصنف</div>`;
}
// the lines that still need a shortage reason before approving: a line the server skipped never does
function countNeedsReason(lines, reasons) {
  return lines.filter((l) => l.difference < 0 && !l.problem && !countSkipped(l) && !reasons[`${l.item_id}|${l.batch_key || ""}`]);
}
// (ج) the pre-approval check's panel: every line that stops the approval, then every note on the money or the
// shelf, each with its own line and where it is fixed. The list comes from the server (Counting.precheck) and
// this only prints it: nothing here decides what blocks — the approval keeps its own rules.
function countPrecheckHtml(p) {
  const s = p.summary || {};
  // review closed-report P2-2: a closed count is not waiting for an approval. The server's own «الجرد مغلق» and the
  // lines the approval refuses are not problems that stop anything, since nothing will be approved, so the panel
  // says the count is closed instead of counting them as «مشكلتين تمنعان الاعتماد» and lists no fixes.
  const status = (p.session || {}).status || "open";
  if (status !== "open") {
    const shut = status === "approved"
      ? `<p class="muted"><b>الجرد ده معتمد ومقفول.</b> مفيش اعتماد تاني عليه، والفحص ده بيخص الجرد المفتوح.</p>`
      : `<p class="muted"><b>الجرد ده ملغي ومقفول.</b> مفيش اعتماد تاني عليه، والفحص ده بيخص الجرد المفتوح.</p>`;
    return `<div class="panel"><h2>فحص ما قبل الاعتماد</h2>${shut}</div>`;
  }
  // Arabic counting on this panel: 1 مشكلة / 2 مشكلتين / 3 مشاكل — the same rule counting.py uses for its refusal
  const plural = (n, one, two, many) => (n === 1 ? one : n === 2 ? two : `${n} ${many}`);
  // one problem, on its own line, with where it is fixed. The server's message already names the item, so the
  // name is not printed a second time; the lot is, because a line is an item AND a lot.
  const one = (i, cls) => `<li class="${cls}">${i.batch_no || i.expiry_date ? `<span class="muted small">تشغيلة <bdi>${esc(countLotText(i))}</bdi> · </span>` : ""}${esc(i.message || countProblemLabel(i.code))}
    <div class="muted small">فين تتحل: ${esc(i.fix)} <span>(${esc(i.fix_where)})</span></div></li>`;
  const head = p.blocking.length
    ? plural(p.blocking.length, "مشكلة واحدة تمنع الاعتماد", "مشكلتين تمنعان الاعتماد", "مشاكل تمنع الاعتماد")
    : "مفيش مشاكل تمنع الاعتماد";
  return `<div class="panel"><h2>فحص ما قبل الاعتماد</h2>
    <p class="${p.blocking.length ? "t-err" : "t-ok"}"><b>${head}</b></p>
    ${p.blocking.length ? `<ul class="issues">${p.blocking.map((i) => one(i, "err")).join("")}</ul>` : ""}
    ${p.warnings.length ? `<h3 class="mt">${plural(p.warnings.length, "ملاحظة واحدة على الفلوس والرصيد", "ملاحظتين على الفلوس والرصيد", "ملاحظات على الفلوس والرصيد")}</h3>
      <ul class="issues">${p.warnings.map((i) => one(i, "warn")).join("")}</ul>` : ""}
    ${s.uncounted_items ? `<p class="muted small">${s.uncounted_items} صنف له رصيد ولسه ماتجردش: هيتساب زي ما هو إلا لو اخترت سبب التصفير.</p>` : ""}
  </div>`;
}

// ------------------------------------------------------------------ program / update
// U4-0: the printing / label / drawer / card machine / screen settings from an older copy of the data
// (a renamed data folder after a clean start, or a backup file). Nothing else is copied.
async function renderDeviceRestore() {
  const box = $("#dvBox");
  if (!box) return;
  let src = [];
  try { src = (await api("/api/settings/device-restore/sources")).sources; } catch (e) { box.innerHTML = `<p class="badge b-err">✕ ${esc(e.message)}</p>`; return; }
  if (!src.length) { box.innerHTML = `<p class="muted">مفيش نسخة قديمة على الجهاز ده (لا فولدر بيانات قديم ولا نسخة احتياطية).</p>`; return; }
  box.innerHTML = `<p class="muted">لو الإعدادات رجعت للأصل (بعد بداية من الصفر مثلًا): اختار النسخة القديمة، والبرنامج يوريك الإعدادات اللي هيرجعها قبل ما يغيّر أي شيء. مفيش أي بيع أو مخزون أو عملاء أو مستخدمين أو كلمات سر بيتنقلوا.</p>
    <label class="f">النسخة القديمة <select id="dvSrc">${src.map((r) => `<option value="${esc(r.id)}">${r.kind === "folder" ? "فولدر بيانات قديم" : "نسخة احتياطية"}: ${esc(r.name)} — ${esc(stamp(r.when))}</option>`).join("")}</select></label>
    <button type="button" class="btn small secondary" id="dvLook">اعرض الإعدادات اللي فيها</button>
    <div id="dvPrev" class="mt"></div>`;
  // the restore always uses the copy that was previewed; another choice clears the preview (Codex P2 on #430)
  $("#dvSrc").addEventListener("change", () => { $("#dvPrev").innerHTML = ""; });
  $("#dvLook").addEventListener("click", async () => {
    const b = $("#dvLook"); b.disabled = true; const out = $("#dvPrev"); out.innerHTML = `<p class="muted">جارٍ قراءة النسخة… (النسخة الاحتياطية الكبيرة بتاخد دقيقة)</p>`;
    try {
      const p = await api("/api/settings/device-restore/preview", { method: "POST", body: { source: $("#dvSrc").value } });
      out.innerHTML = `<p>الصيدلية في النسخة دي: <b>${esc(p.pharmacy)}</b></p>
        ${p.groups.map((g) => `<fieldset class="lblp"><legend><label class="chk"><input type="checkbox" data-dvg="${esc(g.key)}" ${g.default ? "checked" : ""} ${g.available ? "" : "disabled"}> ${esc(g.title)}</label></legend>
          ${!g.available ? `<p class="muted">مش موجودة في النسخة دي</p>` : g.same ? `<p class="muted">زي اللي في البرنامج دلوقتي</p>` : ""}
          ${g.lines.length ? `<ul class="small">${g.lines.map((l) => `<li dir="auto">${esc(l)}</li>`).join("")}</ul>` : ""}</fieldset>`).join("")}
        <p class="muted">${esc(p.note)}</p>
        <button type="button" class="btn" id="dvGo">رجّع الإعدادات المختارة</button>`;
      $("#dvGo").addEventListener("click", async () => {
        const groups = [...out.querySelectorAll("[data-dvg]:checked")].map((x) => x.dataset.dvg);
        if (!groups.length) { toast("اختر الإعدادات التي تريد استرجاعها", true); return; }
        if (!confirm("هترجع الإعدادات المختارة من النسخة القديمة مكان الإعدادات الحالية. متأكد؟")) return;
        const g = $("#dvGo"); g.disabled = true;
        try {
          await api("/api/settings/device-restore/apply", { method: "POST", body: { source: p.source.id, groups } });
          toast("✓ رجعت الإعدادات. اطبع ملصق تجربة واتأكد إنه طالع على ملصق واحد");
          renderReceiptCfg(await api("/api/settings/receipt"));
          renderChannels((await api("/api/payment-channels")).channels);
          if (groups.includes("screen")) { ME.ui = await api("/api/settings/ui"); applyNav(); }   // Codex P2 on #430
          out.innerHTML = `<p class="badge b-ok">✓ رجعت الإعدادات المختارة (متسجلة في سجل العمليات)</p>`;
        } catch (e) { g.disabled = false; toast(e.message, true); }
      });
    } catch (e) { out.innerHTML = `<p class="badge b-err">✕ ${esc(e.message)}</p>`; } finally { b.disabled = false; }
  });
}
async function viewEstockMove() {
  if (!isOwnerMe()) {
    app.innerHTML = `<section class="panel"><h1>نقل من إي ستوك</h1><p>الشاشة دي للمالك بس.</p></section>`;
    return;
  }
  app.innerHTML = `<section class="panel" id="estockMove">
    <h1>نقل من إي ستوك</h1>
    <p>ابدأ من الكمبيوتر اللي عليه إي ستوك. البرنامج هيقرا البيانات ويجرّب النقل على نسخة، وبعدها يعرض تقرير المطابقة.</p>
    <p class="muted">يفضّل توقف التسجيل في إي ستوك وقت القراية عشان التقرير يعكس البيانات في نفس الوقت.</p>
    <p id="estockMoveStatus" role="status"></p>
    <progress aria-label="تقدّم تجربة النقل" hidden></progress>
    <div id="estockMoveChoice" class="row" hidden></div>
    <div class="row"><button class="btn" type="button" hidden></button><a class="btn secondary" href="#/system">ارجع للبرنامج</a></div>
    <pre id="estockMoveReport" dir="rtl" data-raw hidden></pre>
  </section>`;
  const panel = $("#estockMove"), button = panel.querySelector("button"), bar = panel.querySelector("progress");
  const status = $("#estockMoveStatus"), report = $("#estockMoveReport"), choice = $("#estockMoveChoice");
  const path = "/api/estock/move";
  const isCurrent = () => panel.isConnected && location.hash === "#/estock-move";
  let state, lastMessage;

  async function refresh() {
    if (!isCurrent()) return;
    try {
      const next = await api(path);
      if (!isCurrent()) return;
      state = next;
      const labels = {
        idle: "جاهز للبحث عن إي ستوك.",
        finding: "بندور على قاعدة إي ستوك على الجهاز…",
        reading: `لقينا قاعدة إي ستوك. بنقرا البيانات… الجداول اللي اتقرت: ${next.tables}`,
        rehearsing: "القراية خلصت. بنجرّب النقل على نسخة وبنجهّز تقرير المطابقة…",
        interrupted: "التجربة وقفت. اضغط «كمّل التجربة» عشان تتابع.",
        failed: next.message,
        done: next.reconciled ? "التجربة خلصت والمطابقة نجحت. راجع التقرير." : "التجربة خلصت. راجع الملاحظات والفروق في التقرير.",
      };
      const actions = { idle: "ابدأ تجربة النقل", failed: "جرّب تاني", interrupted: "كمّل التجربة", done: "اعمل تجربة جديدة" };
      const working = ["finding", "reading", "rehearsing"].includes(next.phase);
      const message = next.supported ? labels[next.phase] : "تجربة نقل إي ستوك متاحة على ويندوز ١٠ و١١.";
      // review M-065: the reader's own words are a second line, never inside the Arabic sentence
      const detail = next.phase === "failed" && next.reader_detail ? next.reader_detail : "";
      if (lastMessage !== message + detail) {
        status.textContent = message;
        if (detail) {
          const line = document.createElement("span");
          line.className = "muted";
          line.textContent = "تفاصيل من القارئ: ";
          const words = document.createElement("bdi");     // the English run keeps its own direction
          words.dir = "ltr";
          words.textContent = detail;
          line.append(words);
          status.append(line);
        }
        lastMessage = message + detail;
      }
      bar.hidden = !working;
      // review f10: several databases looked like E-Stock; the owner picks one and the read starts again with it
      const choices = next.phase === "failed" && next.supported ? (next.databases || []) : [];
      choice.hidden = !choices.length;
      if (choice.dataset.list !== JSON.stringify(choices)) {
        choice.dataset.list = JSON.stringify(choices);
        choice.replaceChildren(...choices.map((d) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "btn secondary";
          const n = (v) => (v < 0 ? "؟" : v);
          b.textContent = `دي إي ستوك: ${d.name} (أصناف ${n(d.products)}، فواتير بيع ${n(d.sales)})`;
          b.addEventListener("click", () => withBusy(b, () => post({ database: d.name })));
          return b;
        }));
      }
      button.hidden = !next.supported || working || choices.length > 0;
      button.textContent = actions[next.phase] || "";
      report.hidden = next.phase !== "done";
      if (next.report) {
        const content = document.createElement("span");
        content.textContent = next.report;
        report.replaceChildren(content);
      } else report.replaceChildren();
      if (working) setTimeout(refresh, 1000);
    } catch (err) {
      if (!isCurrent()) return;
      status.textContent = err.message;
      lastMessage = undefined;
      // A running job can outlive a brief disconnect or browser reload.
      if (!err.code) setTimeout(refresh, 2000);
      else { bar.hidden = true; button.hidden = true; choice.hidden = true; report.hidden = true; report.textContent = ""; }
    }
  }
  async function post(body) {
    try {
      await api(path, { method: "POST", body });
      await refresh();
    } catch (err) {
      if (isCurrent()) toast(err.message, true);
    }
  }
  button.addEventListener("click", () => withBusy(button, () => post(state.phase === "done" ? { replace_id: state.id } : {})));
  await refresh();
}

async function viewRegisters() {
  const cfg = await api("/api/settings/registers");
  const settings = "/api/settings/registers";
  const current = cfg.current;
  const printerList = (ME.permissions.includes("settings.manage")
    ? (await api("/api/print/printers").catch(() => ({ printers: [] }))).printers : []);
  const registerFields = (r = {}) => `
    <label class="f">اسم الخزينة <input name="name" value="${esc(r.name)}" maxlength="80" required></label>
    <label class="f">طابعة الإيصال والدرج <input name="receipt_printer" dir="ltr" list="registerPrinters" value="${esc(r.receipt_printer)}" placeholder="طابعة البرنامج"></label>
    <label class="f">طابعة الملصقات <input name="label_printer" dir="ltr" list="registerPrinters" value="${esc(r.label_printer)}" placeholder="طابعة البرنامج"></label>
    <label class="f">فتح الدرج من الطابعة <select name="drawer_kick">
      ${r.id === 1 ? `<option value="" ${r.drawer_kick == null ? "selected" : ""}>إعداد البرنامج</option>` : ""}
      <option value="off" ${r.drawer_kick === 0 || !r.id ? "selected" : ""}>متوقف</option>
      <option value="on" ${r.drawer_kick === 1 ? "selected" : ""}>شغّال</option></select></label>
    ${r.id ? `<label class="chk"><input name="active" type="checkbox" ${r.active ? "checked" : ""}> خزينة نشطة</label>` : ""}`;
  app.innerHTML = `<section class="panel narrowpanel"><div class="row between"><h1>هذا الجهاز</h1><a href="#/shift">الشيفت</a></div>
    ${current ? `<p>الخزينة المرتبطة: <b>${esc(current.name)}</b></p>` : `<p class="badge b-warn">${esc(cfg.unbound)}</p>`}
    ${cfg.can_manage ? `<form id="registerBind" class="row"><label class="f">خزينة هذا الجهاز <select name="register_id">
      ${cfg.registers.filter((r) => r.active).map((r) => `<option value="${r.id}" ${r.id === current?.id ? "selected" : ""}>${esc(r.name)}</option>`).join("")}
      </select></label><button class="btn" ${cfg.registers.some((r) => r.active) ? "" : "disabled"}>اربط هذا الجهاز</button></form>
      <p class="muted">اعمل الربط من المتصفح اللي هتبيع منه. لو ربطت نفس الخزينة هنا، المتصفح اللي كان مربوط بيه هيفقد الربط.</p>`
      : `<p class="muted">المالك أو المدير يقدر يربط الخزينة من المتصفح ده.</p>`}</section>
    ${cfg.can_manage ? `<section class="panel"><h2>أدراج الكاشير</h2>
      <datalist id="registerPrinters">${printerList.map((n) => `<option value="win:${esc(n)}"></option>`).join("")}</datalist>
      <p class="muted">لو سيبت الطابعة فاضية هتستخدم طابعة البرنامج. للطابعة المشتركة اكتب اسمها زي ما هو متسجل على ويندوز في الجهاز الرئيسي.</p>
      <p class="muted">فتح الدرج الفرعي من الطابعة يحتاج طابعة مخصصة له.</p>
      ${cfg.registers.map((r) => `<details class="mt"><summary>${esc(r.name)}${r.active ? "" : " — متوقف"}</summary>
        <form class="row" data-register="${r.id}">${registerFields(r)}<button class="btn secondary">احفظ</button></form></details>`).join("")}
      <details class="mt"><summary>أضف خزينة جديدة</summary><form class="row" data-register="">${registerFields()}<button class="btn">أضف</button></form></details></section>
      <section class="panel"><h2>تشغيل جهاز فرعي</h2><ol>
        <li>وصّل الجهازين بنفس الشبكة. من الجهاز الرئيسي فعّل الشبكة من <a href="#/system">البرنامج والنسخ الاحتياطي</a>.</li>
        <li>على الجهاز الفرعي افتح المتصفح واكتب عنوان الجهاز الرئيسي:
          ${cfg.lan_urls.length ? `<ul>${cfg.lan_urls.map((url) => `<li><code dir="ltr">${esc(url)}</code></li>`).join("")}</ul>` : `<p>عنوان الشبكة مش ظاهر. راجع اتصال الجهاز الرئيسي.</p>`}</li>
        <li>لو هتستخدم اسم الجهاز، ضيفه في إعداد العناوين المسموح بها <code dir="ltr">PHARM_ALLOWED_HOSTS</code> على الجهاز الرئيسي وأعد تشغيل البرنامج.
          <p>العناوين المسموح بها: ${cfg.allowed_hosts.length ? `<bdi>${esc(cfg.allowed_hosts.join(", "))}</bdi>` : "مفيش أسماء مضافة"}</p></li>
        <li>سجّل دخول المالك أو المدير من الجهاز الفرعي، افتح «هذا الجهاز» واربطه بخزينته، وبعدها افتح شيفت الخزينة دي.</li>
      </ol></section>` : ""}`;
  $("#registerBind")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    await withBusy(f.querySelector("button"), async () => {
      try {
        await api(settings + "/bind", { method: "POST", body: { register_id: +f.register_id.value } });
        toast("تم ربط الجهاز");
        await viewRegisters();
      } catch (err) { toast(err.message, true); }
    });
  });
  document.querySelectorAll("[data-register]").forEach((form) => form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rid = form.dataset.register;
    const body = { name: form.elements.name.value, receipt_printer: form.receipt_printer.value,
      label_printer: form.label_printer.value, drawer_kick: form.drawer_kick.value ? form.drawer_kick.value === "on" : null };
    if (rid) body.active = form.active.checked;
    await withBusy(form.querySelector("button"), async () => {
      try {
        await api(rid ? settings + "/" + rid : settings, { method: rid ? "PATCH" : "POST", body });
        toast("تم الحفظ");
        await viewRegisters();
      } catch (err) { toast(err.message, true); }
    });
  }));
}

async function viewSystem() {
  if (!ME.permissions.includes("settings.manage")) { app.innerHTML = `<section class="panel"><p>هذه الصفحة للمالك فقط.</p></section>`; return; }
  app.innerHTML = `<section class="panel"><h1>النسخ الاحتياطي</h1><div id="bkBox"><p class="muted">…</p></div></section>
    <section class="panel" id="bkRestorePanel"><h1>استرجاع نسخة احتياطية</h1><div id="bkRestore"><p class="muted">…</p></div></section>
    <section class="panel"><h1>الهاتف المحمول على شبكة الصيدلية</h1><div id="lanBox"></div><p><a href="#/registers">هذا الجهاز — تشغيل جهاز فرعي</a></p></section>
    <section class="panel"><h1>شكل الفاتورة المطبوعة والملصقات</h1><div id="rcBox"></div></section>
    <section class="panel" id="dvPanel"><h1>رجّع إعدادات الأجهزة والطباعة من نسخة قديمة</h1><div id="dvBox"><p class="muted">…</p></div></section>
    <section class="panel"><h1>مساحة البيانات ومدة الاحتفاظ بها</h1><div id="stoBox"><p class="muted">جارٍ الحساب…</p></div></section>
    <section class="panel"><h1>أجهزة البطاقات وطرق التحويل</h1><div id="chBox"></div></section>
    <section class="panel"><h1>البرنامج</h1>
      ${isOwnerMe() ? `<p><a class="btn secondary" href="#/estock-move">نقل من إي ستوك</a></p>` : ""}
      <div id="awBox"></div>
      <div id="sysBox"><p class="muted">جارٍ البحث عن تحديثات…</p></div></section>`;
  renderBackup(await api("/api/backup"));
  renderRestorePanel(await api("/api/backup/restore-result").catch(() => ({})));
  renderChannels((await api("/api/payment-channels")).channels);
  renderReceiptCfg(await api("/api/settings/receipt"));
  renderDeviceRestore();
  renderLan(await api("/api/system/network"));
  renderAppWindow(await api("/api/system/app-window"));
  const st = await api("/api/system/update");
  $("#sysBox").innerHTML = `
    <div class="totals"><div>الإصدار<b>${esc(st.version)}</b></div><div>النسخة المثبتة<b>${st.installed ? esc(st.installed.slice(0, 7)) : "غير معروفة"}</b></div>
      <div>آخر نسخة<b>${esc((st.latest || "—").slice(0, 7))}</b></div>
      <div>قناة التحديث<b>${st.channel === "develop" ? "develop (تجربة)" : st.channel === "main" ? "main (الصيدلية)" : `لا توجد (فرع ${esc(st.candidate || "?")})`}</b></div></div>
    ${st.parties_reactivated && (st.parties_reactivated.customers || st.parties_reactivated.suppliers) ? `<p class="badge b-ok">✓ بعد التحديث رجع يظهر في البحث ${st.parties_reactivated.customers} عميل و${st.parties_reactivated.suppliers} مورد كانوا مستخبيين من نقل إي ستوك</p>` : ""}
    ${updatePanelHtml(st)}`;
  bindSmartUpdate();
  api("/api/system/storage").then((x) => {
    const mb = (n) => `${(n / 1048576).toFixed(n < 10485760 ? 1 : 0)} ميجا`;
    $("#stoBox").innerHTML = `<div class="totals"><div>قاعدة البيانات<b>${mb(x.db)}</b><span>${x.since ? `تحتوي على مبيعات منذ ${esc(x.since)}` : ""}</span></div>
      <div>صور الفواتير والتحويلات<b>${mb(x.uploads)}</b></div><div>النسخ الاحتياطية<b>${mb(x.backups)}</b></div></div>
      <p class="mt"><b>ما لا يُحذف أبدًا:</b> فواتير البيع والشراء، وحسابات العملاء والموردين، والخزينة والمصروفات، وحركة المخزون، وسجل العمليات. يُلزم القانون بحفظ الدفاتر سنوات، وحجمها صغير (تزيد الصيدلية النشطة نحو 20–40 ميجا في السنة).</p>
      <p><b>ما يُنظَّف تلقائيًا كل يوم:</b> الإشعارات الأقدم من ${x.policy.notifications_days} يومًا، وجلسات الدخول المنتهية بعد ${x.policy.sessions_days} يومًا، والنسخ الاحتياطية التلقائية الزائدة (تبقى آخر 10 نسخ + نسخة لكل يوم لمدة أسبوع + نسخة لكل أسبوع لمدة شهر).</p>
      <p class="muted">النسخ الاحتياطية مضغوطة (تشغل نحو عُشر حجم قاعدة البيانات). إذا قلّت المساحة يومًا، يمكن عمل أرشيف مضغوط للسنوات القديمة — وهذا يحتاج إلى قرارك.</p>
      ${(x.raw_copies || []).length ? `<p class="badge b-warn">نسخ خام للطوارئ (مش نسخ احتياطية عادية): ${x.raw_copies.length}</p>
        <ul>${x.raw_copies.map((r) => `<li><b>${esc(r.name)}</b> (${esc(r.folder)}) · ${esc(r.when.slice(0, 10))} · ${mb(r.bytes)}<br><span class="muted">${esc(r.note)}</span></li>`).join("")}</ul>` : ""}
      <p class="muted">عدد الفواتير: ${x.rows.sales} · سطور البيع: ${x.rows.sale_lines} · فواتير الشراء: ${x.rows.purchase_invoices} · حركات المخزون: ${x.rows.stock_movements}</p>`;
  }).catch((e) => { $("#stoBox").innerHTML = `<p class="badge b-err">✕ ${esc(e.message)}</p>`; });
}
function updatePanelHtml(st) {
  const signed = st.smart || {};
  return smartLastHtml(signed) + (smartUpdateHtml(signed) || (signed.error
    ? `<p class="badge b-err">${esc(signed.error)}</p>`
    : signed.enabled ? '<p class="badge b-ok">البرنامج محدّث</p>'
    : '<p class="badge b-warn">مفيش تحديث موقّع متاح للجهاز ده</p>'));
}
function smartLastHtml(u) {
  const res = u.result || {};
  if (u.refused && !u.request) return `<p class="badge b-warn">التحديث ما بدأش والبرنامج ما اتقفلش: ${esc(u.refused.reason || "")}</p>`;
  return res.state === "rolled_back" ? `<p class="badge b-warn">آخر تحديث ما اشتغلش، فالبرنامج رجع لوحده للنسخة اللي قبله وبياناتك زي ما هي.</p>`
    : res.state === "aborted" ? `<p class="badge b-warn">آخر تحديث اتلغى قبل ما يغيّر أي شيء: ${esc(res.reason || "")}</p>` : "";
}
function smartUpdateHtml(u) {
  const last = "";
  if (u.request) {
    return `${last}<p class="badge b-ok">✓ التحديث جاهز ومستني <b>${u.request.when === "after_close" ? "قفل الشيفت" : "أول دقيقة هادية"}</b></p>
      ${u.waiting ? `<p class="muted">مستني: ${esc(u.waiting)}</p>` : ""}
      <p class="muted">البرنامج هيقفل ويفتح لوحده (دقيقة تقريبًا)، ومش هيحصل وانت بتبيع.</p>
      <button class="btn secondary" id="updCancel">ماتحدّثش دلوقتي</button>
      <p class="small muted">هنلغي التحديث اللي مستني. تقدر تحدّث في أي وقت من نفس الزر.</p>`;
  }
  if (!u.enabled || !u.available) return last;
  const notes = (u.notes || []).length ? `<ul>${u.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : `<p class="muted">تحسينات وتصليحات صغيرة.</p>`;
  if (u.needs_installer) return `${last}<p>فيه تحديث محتاج المثبّت الجديد (نسخة بايثون جديدة).</p>${notes}`;
  return `${last}<p><b>فيه تحديث جديد، اللي اتغيّر:</b></p>${notes}
    ${u.database ? `<p class="muted">فيه تعديل على قاعدة البيانات: هيتجرّب الأول على نسخة منها، وبياناتك الأصلية مش بتتلمس إلا لو كل الفحوص نجحت.</p>` : ""}
    <p class="muted">بياخد نسخة احتياطية الأول. لو أي خطوة فشلت، البرنامج بيرجع لوحده للنسخة القديمة.</p>
    <div class="row"><button class="btn" id="updNow">حدّث دلوقتي</button>
      <button class="btn secondary" id="updClose">حدّث بعد قفل الشيفت</button></div>`;
}
function bindSmartUpdate() {
  const schedule = async (when, b) => {
    const label = b.textContent; b.disabled = true; b.textContent = "جارٍ تنزيل التحديث وفحصه… (البرنامج شغال عادي)";
    try {
      await api("/api/system/update", { method: "POST", body: { action: "prepare" } });
      await api("/api/system/update", { method: "POST", body: { action: "schedule", when } });
      viewSystem();
    } catch (e) { b.disabled = false; b.textContent = label; toast(e.message, true); }
  };
  $("#updNow")?.addEventListener("click", (e) => schedule("now", e.target));
  $("#updClose")?.addEventListener("click", (e) => schedule("after_close", e.target));
  $("#updCancel")?.addEventListener("click", async () => {
    try { await api("/api/system/update", { method: "POST", body: { action: "cancel" } }); viewSystem(); } catch (e) { toast(e.message, true); }
  });
}
// owner 04/12/2026: on the pharmacy PCs the program opens in its own window only (a tab shows «افتحه في شباكه»)
function renderAppWindow(w) {
  $("#awBox").innerHTML = `<p>${w.only ? "✓ على أجهزة الصيدلية البرنامج بيفتح في شباكه بس، مش في تاب في المتصفح. الموبايل مش متأثر."
    : "على أجهزة الصيدلية البرنامج ممكن يتفتح في تاب في المتصفح كمان."}</p>
    <button class="btn secondary small" id="awGo">${w.only ? "اسمح بالتاب" : "في شباكه بس"}</button>`;
  $("#awGo").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { renderAppWindow(await api("/api/system/app-window", { method: "PUT", body: { only: !w.only } })); }
    catch (err) { e.target.disabled = false; toast(err.message, true); }
  });
}
function renderLan(n) {
  $("#lanBox").innerHTML = `
    <p>عند تفعيلها، يستطيع أي هاتف متصل بشبكة الصيدلية نفسها فتح البرنامج والبيع أو الجرد، ويُسجَّل كل شيء على البيانات نفسها الموجودة على الكمبيوتر — دون إنترنت ودون خادم.</p>
    <p class="badge ${n.lan ? "b-ok" : "b-plain"}">${n.lan ? "✓ مفعّلة" : "متوقفة (الافتراضي)"}</p>
    ${n.lan && n.addresses.length ? `<p class="mt">افتح المتصفح على الهاتف واكتب:</p>${n.addresses.map((a) => `<p class="lan-url" dir="ltr">${esc(a)}</p>`).join("")}
      <p class="muted">إذا تغيّر عنوان الكمبيوتر (بعد إعادة تشغيل الراوتر) ستجد العنوان الجديد هنا.</p>` : ""}
    <ul class="muted">
      <li>في أول مرة سيسألك ويندوز عن السماح للبرنامج على الشبكة: اختر "Private networks" ثم اضغط Allow.</li>
      <li>اجعل كلمة سر الشبكة قوية، ولا تفعّلها على شبكة مفتوحة للعملاء.</li>
      <li>لن تمسح كاميرا الهاتف الباركود عبر الشبكة (يمنعها المتصفح دون HTTPS)؛ اكتب الاسم أو استخدم قارئ باركود بلوتوث.</li>
      <li>الدخول السريع بالرقم السري على كمبيوتر الصيدلية فقط؛ ويدخل الهاتف باسم المستخدم وكلمة المرور.</li></ul>
    <button class="btn ${n.lan ? "secondary" : ""}" id="lanGo">${n.lan ? "أوقفها" : "فعّلها"}</button>
    ${!n.launcher ? `<p class="muted">يسري التغيير بعد إغلاق البرنامج وفتحه مرة أخرى.</p>` : ""}`;
  $("#lanGo").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const r = await api("/api/system/network", { method: "PUT", body: { lan: !n.lan } });
      if (r.restarting) {
        e.target.textContent = "يعيد البرنامج تشغيل نفسه…";
        const wait = async () => { try { await fetch("/api/health"); location.reload(); } catch { setTimeout(wait, 1500); } };
        setTimeout(wait, 4000);
      } else renderLan(await api("/api/system/network"));
    } catch (err) { e.target.disabled = false; toast(err.message, true); }
  });
}
let RC_LOGO;                         // F27: undefined = keep, "" = remove, data URL = new logo
// shrink a picked logo in the browser (≤ 576×240, white behind transparency) so the upload stays small
function logoDataUrl(file) {
  return new Promise((ok, fail) => {
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      const k = Math.min(1, 576 / img.width, 240 / img.height);
      const cv = document.createElement("canvas");
      cv.width = Math.max(1, Math.round(img.width * k)); cv.height = Math.max(1, Math.round(img.height * k));
      const g = cv.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, cv.width, cv.height);
      g.drawImage(img, 0, 0, cv.width, cv.height); URL.revokeObjectURL(url); ok(cv.toDataURL("image/png"));
    };
    img.onerror = () => { URL.revokeObjectURL(url); fail(new Error("bad image")); };
    img.src = url;
  });
}
// the logo as the thermal printer will print it: grey above 160 → white, else black (same rule as the server)
function printLook(dataUrl) {
  return new Promise((ok) => {
    const img = new Image();
    img.onload = () => {
      const cv = document.createElement("canvas"); cv.width = img.width; cv.height = img.height;
      const g = cv.getContext("2d"); g.drawImage(img, 0, 0);
      const d = g.getImageData(0, 0, cv.width, cv.height), p = d.data;
      for (let i = 0; i < p.length; i += 4) {
        const v = (p[i] * 299 + p[i + 1] * 587 + p[i + 2] * 114) / 1000 > 160 ? 255 : 0;
        p[i] = p[i + 1] = p[i + 2] = v; p[i + 3] = 255;
      }
      g.putImageData(d, 0, 0); ok(cv.toDataURL("image/png"));
    };
    img.onerror = () => ok(dataUrl);
    img.src = dataUrl;
  });
}
async function renderReceiptCfg(c) {
  const order = (await api("/api/settings/sales")).line_order;
  const rcfg = ME.permissions.includes("settings.manage") ? await api("/api/settings/rounding") : { step: 0, manual_limit: 0 };
  const rstep = rcfg.step;
  const pr = await api("/api/print/printers").catch(() => ({ printers: [], shaping: true }));
  const chk = (k, t) => `<label class="chk"><input type="checkbox" name="${k}" ${c[k] ? "checked" : ""}> ${t}</label>`;
  $("#rcBox").innerHTML = `<form id="rcForm" class="formgrid">
    <label class="f">مقاس ورق الإيصال <select name="paper"><option value="80" ${c.paper === 80 ? "selected" : ""}>80 مم (الافتراضي)</option><option value="58" ${c.paper === 58 ? "selected" : ""}>58 مم</option></select></label>
    <label class="f">قالب الإيصال <select name="template">${[["detailed", "مفصّل"], ["compact", "مختصر"], ["large", "خط كبير"]].map(([v, label]) => `<option value="${v}" ${(c.template || "detailed") === v ? "selected" : ""}>${label}</option>`).join("")}</select></label>
    <label class="f">مقدمة الفاتورة (اختياري) <input name="header" value="${esc(c.header || "")}" placeholder="مثال: يوجد خدمة توصيل للمنازل"></label>
    <label class="f">اسم الصيدلية على الفاتورة (فارغ = الاسم المسجل) <input name="title" value="${esc(c.title)}"></label>
    <label class="f">سطر 1 (العنوان) <input name="l0" value="${esc(c.lines[0] || "")}"></label>
    <label class="f">سطر 2 (الهاتف) <input name="l1" value="${esc(c.lines[1] || "")}"></label>
    <label class="f">آخر سطر <input name="footer" value="${esc(c.footer)}"></label>
    <label class="f">رقم التسجيل الضريبي (اختياري) <input name="tax_no" dir="ltr" value="${esc(c.tax_no || "")}"></label>
    <label class="f">رقم السجل التجاري (اختياري) <input name="cr_no" dir="ltr" value="${esc(c.cr_no || "")}"></label>
    <label class="f">شكل الوقت (في كل الشاشات والإيصال) <select name="time_format"><option value="12" ${c.time_format !== "24" ? "selected" : ""}>12 ساعة (10:06 م) — الافتراضي</option><option value="24" ${c.time_format === "24" ? "selected" : ""}>24 ساعة (22:06)</option></select></label>
    <fieldset class="lblp"><legend>الإيصال والدرج عند إتمام البيع</legend>
      <p class="muted">الافتراضي: بدون إيصال، والبائع يختار «🧾 إيصال» (F4) بجانب زر الإتمام. فاتورة التوصيل تطبع إيصالًا واحدًا تلقائيًا.</p>
      ${chk("auto_receipt", "اختيار الإيصال تلقائيًا حسب قيمة الفاتورة")}
      <label class="f">من مبلغ (ج) — صفر = كل الفواتير <input name="auto_receipt_min" type="number" min="0" step="0.01" value="${moneyInput(c.auto_receipt_min || 0)}"></label>
      <label class="f">عدد النسخ (الطباعة المباشرة) <select name="copies">${[1, 2, 3].map((n) => `<option value="${n}" ${c.copies === n ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      ${chk("drawer_on_cash", "افتح الدرج عند تحصيل نقدي (حتى بدون إيصال)")}
      <label class="f">توقيت فتح الدرج مع الإيصال <select name="drawer_timing"><option value="before" ${c.drawer_timing === "before" ? "selected" : ""}>قبل الإيصال</option><option value="with" ${c.drawer_timing === "with" ? "selected" : ""}>مع الإيصال</option><option value="after" ${(c.drawer_timing || "after") === "after" ? "selected" : ""}>بعد الإيصال (الافتراضي)</option></select></label>
      <p class="muted">الدرج يُفتح فقط مع الطابعة المباشرة (ESC/POS). مع «browser» لا يمكن فتح الدرج إطلاقًا، والشاشة تقول ذلك للكاشير.</p></fieldset>
    <label class="f">أسماء الأصناف <select name="names"><option value="en" ${c.names === "en" ? "selected" : ""}>إنجليزي</option><option value="ar" ${c.names === "ar" ? "selected" : ""}>عربي</option><option value="both" ${c.names === "both" ? "selected" : ""}>الاثنان</option></select></label>
    <label class="f">ترتيب الأصناف في الفاتورة (على الشاشة والحفظ والطباعة) <select name="line_order"><option value="alpha" ${order === "alpha" ? "selected" : ""}>أبجدي A→Z (الافتراضي — أسرع في التحضير)</option><option value="entry" ${order === "entry" ? "selected" : ""}>كما أُدخلت</option></select></label>
    <label class="f">تقريب إجمالي الفاتورة (لأقرب) <select name="rounding">${[[0, "من غير تقريب"], [25, "ربع جنيه"], [50, "نص جنيه"], [100, "جنيه"]].map(([v, t]) => `<option value="${v}" ${rstep === v ? "selected" : ""}>${t}</option>`).join("")}</select></label>
    <label class="f">أقصى تقريب يدوي عند الدفع (جنيه) <input name="manual_limit" inputmode="decimal" value="${moneyInput(rcfg.manual_limit)}" autocomplete="off">
      <span class="muted">زر «تقريب يدوي» في الدفع النقدي بيقرّب لأقرب جنيه تحت أو فوق، لحد المبلغ ده بس. صفر = الزر مقفول. الحد الأقصى 5 جنيه.</span></label>
    <fieldset class="lblp"><legend>طابعة الإيصال والدرج</legend>
      <label class="f">الطابعة <input name="receipt_target" list="prnList" dir="ltr" value="${esc(c.receipt_target || "")}" placeholder="${pr.env !== "none" ? esc(pr.env) : "browser"}"></label>
      <datalist id="prnList"><option value="browser" label="من المتصفح (بدون طباعة مباشرة)">${pr.printers.map((n) => `<option value="win:${esc(n)}">`).join("")}</datalist>
      <p class="muted">اختر طابعة الإيصال من القائمة (طابعات ويندوز على هذا الجهاز) أو اكتب tcp:IP:9100 لطابعة شبكة. مع الطباعة المباشرة يُفتح الدرج تلقائيًا مع أي تحصيل نقدي (حسب الإعداد فوق). browser = الإيصال يُطبع من المتصفح والخزينة لا يُفتح.${pr.env !== "none" ? ` فارغ = إعداد الجهاز القديم (${esc(pr.env)}).` : " فارغ = من المتصفح."}</p>
      ${pr.shaping ? "" : `<p><b>⚠ تشكيل الحروف العربية (raqm) غير متاح على هذا الجهاز: سيُطبع الإيصال من المتصفح، ولن يُفتح الدرج إلا إذا اختيرت الطابعة.</b></p>`}
      <div class="row"><button type="button" class="btn small secondary" id="rcTest">اطبع صفحة تجربة</button><button type="button" class="btn small secondary" id="rcKick">افتح الدرج تجربة</button></div></fieldset>
    <fieldset class="lblp"><legend>شكل الملصق</legend>
      <label class="f">الباركود على الملصق <select name="label_barcode_source">
        <option value="internal" ${c.label_barcode_source === "internal" ? "selected" : ""}>كود الصنف</option>
        <option value="international" ${c.label_barcode_source === "international" ? "selected" : ""}>الكود الدولي</option></select></label>
      <label class="f">المقاس <select name="label_preset">${["38x25", "50x30", "58x40"].map((v) => `<option value="${v}" ${c.label_size === v ? "selected" : ""}>${v.replace("x", " × ")} مم</option>`).join("")}<option value="custom" ${["38x25", "50x30", "58x40"].includes(c.label_size) ? "" : "selected"}>مقاس آخر (اكتبه)</option></select></label>
      <div class="row" id="lbCustom"><label class="f">العرض (مم) <input name="label_w" type="number" min="20" max="110" step="0.1" value="${esc(c.label_size.split("x")[0])}"></label>
        <label class="f">الارتفاع (مم) <input name="label_h" type="number" min="10" max="80" step="0.1" value="${esc(c.label_size.split("x")[1])}"></label></div>
      <p class="muted">قِس ملصقًا واحدًا من البكرة (دون المسافة بينه وبين الملصق التالي). تُضبط المسافة بين الملصقات في «طابعة الملصقات» أدناه.</p>
      <div>${[["pharmacy", "اسم الصيدلية"], ["phone", "الهاتف"], ["name", "اسم الصنف"], ["barcode", "الباركود"], ["digits", "أرقام الباركود"], ["code", "كود الصنف الداخلي"], ["expiry", "الصلاحية (أقرب تشغيلة)"], ["price", "السعر"]]
        .map(([k, t]) => `<label class="chk"><input type="checkbox" data-lf="${k}" ${c.label_fields[k] ? "checked" : ""}> ${t}</label>`).join("")}</div>
      <label class="f">اسم الصيدلية على الملصق (فارغ = اسمها في الإيصال) <input name="label_pharmacy" value="${esc(c.label_pharmacy || "")}"></label>
      <label class="f">الهاتف على الملصق (فارغ = سطر الهاتف في الإيصال) <input name="label_phone" dir="ltr" value="${esc(c.label_phone || "")}"></label>
      <label class="f">شبكة ورق A4 (أعمدة × صفوف) <input name="label_a4" dir="ltr" value="${esc(c.label_a4 || "6x24")}" placeholder="6x24"></label>
      <p class="muted">إذا كان المقاس أصغر من الحقول المختارة، يُحذف الهاتف أولًا ثم اسم الصيدلية؛ ولا يصغر الباركود عن الحد المقروء.</p>
      <div class="lbprev"><img id="lbPrev" alt="معاينة الملصق"><p id="lbPrevMsg" class="muted small"></p></div></fieldset>
    <fieldset class="lblp"><legend>طابعة الملصقات</legend>
      <label class="f">النوع <select name="label_lang"><option value="browser" ${c.label_lang === "browser" ? "selected" : ""}>من المتصفح (أي طابعة)</option><option value="a4" ${c.label_lang === "a4" ? "selected" : ""}>من المتصفح على ورق A4 (شبكة)</option>
        <option value="driver" ${c.label_lang === "driver" ? "selected" : ""}>عن طريق تعريف الطابعة في ويندوز (مثل إي ستوك) — الأنسب</option>
        <option value="tspl" ${c.label_lang === "tspl" ? "selected" : ""}>Xprinter / TSC (TSPL)</option><option value="zpl" ${c.label_lang === "zpl" ? "selected" : ""}>Zebra (ZPL)</option></select></label>
      <label class="f">مكان الطابعة <input name="label_target" list="prnList" dir="ltr" value="${esc(c.label_target || "")}" placeholder="win:Xprinter XP-365B  أو  tcp:192.168.1.50:9100"></label>
      <label class="chk lbDrv"><input type="checkbox" name="label_flip" ${c.label_flip ? "checked" : ""}> اقلب الملصق (إذا طُبع مقلوبًا)</label>
      <label class="f">لغة بيانات الملصق <select name="label_text_lang"><option value="en" ${(c.label_text_lang || "en") === "en" ? "selected" : ""}>إنجليزي</option><option value="ar" ${c.label_text_lang === "ar" ? "selected" : ""}>عربي</option></select></label>
      <label class="f">اسم الصيدلية بالإنجليزي (للملصق) <input name="label_pharmacy_en" dir="ltr" maxlength="40" value="${esc(c.label_pharmacy_en || "")}" placeholder="Pharmacy name"></label>
      <label class="f lbDrv">عدد الملصقات في صفحة ويندوز (إذا كانت الصفحة تضم ملصقين فوق بعضهما فاختر 2) <select name="label_rows">${[1, 2, 3, 4].map((n) => `<option value="${n}" ${(c.label_rows || 1) === n ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <p class="muted lbDrv">يطبع البرنامج عن طريق تعريف الطابعة في ويندوز، تمامًا مثل إي ستوك: يُؤخذ مقاس الملصق والمسافة بين الملصقات والاتجاه من «تفضيلات الطباعة» للطابعة في ويندوز (وهي نفسها التي يطبع بها إي ستوك). ولا يُستخدم المقاس أعلاه إلا عند الطباعة من المتصفح.</p>
      <label class="f lbRaw">دقة الطابعة <select name="label_dpi"><option value="203" ${c.label_dpi === 203 ? "selected" : ""}>203 (الأشهر)</option><option value="300" ${c.label_dpi === 300 ? "selected" : ""}>300</option></select></label>
      <label class="f">المسافة بين الملصقات (مم) <input name="label_gap" type="number" min="0" max="10" step="1" value="${c.label_gap ?? 2}"></label>
      <label class="f lbRaw">تحريك الطباعة لأعلى/لأسفل (مم): سالب = لأعلى، موجب = لأسفل <input name="label_shift" type="number" min="-10" max="10" step="0.5" value="${c.label_shift ?? 0}"></label>
      <p class="muted lbRaw">إذا نزلت الطباعة لأسفل أو ظهر ملصق فارغ بين كل ملصقين: اكتب رقمًا سالبًا (ابدأ بـ -2)، واضغط «اطبع 3 ملصقات تجربة»، فتُطبع بالأرقام الظاهرة على الشاشة دون حفظ. عندما تخرج الثلاثة كاملة ومتتالية اضغط «احفظ».</p>
      <label class="f lbRaw">طريقة إرسال الملصق (للتجربة؛ الافتراضي current) <select name="label_variant" dir="ltr">${["current", "tear", "clamp", "tear_clamp", "per_label", "tear_clamp_per_label", "home", "all"]
        .map((v) => `<option value="${v}" ${(c.label_variant || "current") === v ? "selected" : ""}>${v}</option>`).join("")}</select></label>
      <div class="row"><button type="button" class="btn small secondary lbRaw" id="lbCal">معايرة بكرة الملصقات</button>
        <button type="button" class="btn small secondary" id="lbTest">اطبع 3 ملصقات تجربة</button></div>
      <p class="muted">اسم طابعة ويندوز كما يظهر في "الأجهزة والطابعات". عند أي مشكلة في الطباعة المباشرة تُفتح صفحة الطباعة من المتصفح.</p></fieldset>
    <fieldset class="lblp"><legend>اللوجو والأكواد المربعة (QR)</legend>
      <label class="f">صورة اللوجو (PNG أو JPG — الأفضل أبيض وأسود) <input type="file" id="rcLogoFile" accept="image/png,image/jpeg,image/webp"></label>
      <div class="lbprev"><img id="rcLogoPrev" alt="معاينة اللوجو" ${c.has_logo ? `src="/api/settings/receipt/logo?t=${Date.now()}"` : "hidden"}>
        <p class="muted small" id="rcLogoMsg">${c.has_logo ? "" : "لا يوجد لوجو"}</p>
        <button type="button" class="btn small secondary" id="rcLogoDel" ${c.has_logo ? "" : "hidden"}>احذف اللوجو</button></div>
      <p class="muted">في كل كود: اكتب <b>رقم الهاتف المحمول للصيدلية</b> (للواتساب — يحوّله البرنامج تلقائيًا)، أو الصق رابط صفحة الفيسبوك، أو رابط الموقع من خرائط جوجل (مشاركة، نسخ الرابط)، أو رابط الدفع من تطبيق إنستاباي. تُكتب الكلمة التي تحت الكود تلقائيًا حسب الرابط، أو اكتبها بنفسك.</p>
      <label class="f">الكود الأول أسفل الإيصال <input name="qr_text" dir="ltr" maxlength="213" value="${esc(c.qr_text || "")}" placeholder="01xxxxxxxxx"></label>
      <label class="f">الكلمة تحته (فارغ = تلقائي) <input name="qr_caption" maxlength="40" value="${esc(c.qr_caption || "")}" placeholder="اطلب على واتساب"></label>
      <label class="f">كود ثانٍ أسفل الإيصال (اختياري) <input name="qr2_text" dir="ltr" maxlength="213" value="${esc(c.qr2_text || "")}" placeholder="https://maps.app.goo.gl/..."></label>
      <label class="f">الكلمة تحته (فارغ = تلقائي) <input name="qr2_caption" maxlength="40" value="${esc(c.qr2_caption || "")}" placeholder="موقعنا على الخريطة"></label>
      <p class="muted">تطبع الطابعة الحرارية بالأبيض والأسود فقط: يختفي الرمادي الفاتح ويصير الغامق أسود. بعد الحفظ اضغط «اطبع آخر فاتورة كتجربة» وجرّب قراءة الكود بالهاتف.</p></fieldset>
    <div>${chk("show_cashier", "اسم البائع")}${chk("show_customer", "اسم العميل")}${chk("show_expiry", "صلاحية كل صنف")}${chk("show_return_policy", "سياسة المرتجع (والأصناف التي لا يُقبل إرجاعها)")}${chk("show_item_count", "عدد الأصناف")}${chk("show_change", "المدفوع والباقي للعميل (وقت البيع)")}${chk("show_item_discount", "سطر خصم الأصناف")}${chk("show_invoice_discount", "سطر خصم الفاتورة")}${chk("show_rounding", "سطر التقريب")}</div>
    <p class="muted small">لو خبّيت سطر خصم، الإيصال يطبع الأسعار بعد الخصم والإجمالي النهائي بس. اسم البائع = اللي عمل البيعة.</p>
    <fieldset class="lblp lbprev"><legend>معاينة الإيصال</legend>
      <p id="rcPreviewMessage" class="muted" role="status"></p>
      <img id="rcPreview" hidden alt="معاينة الإيصال ببيانات تجريبية">
    </fieldset>
    <div class="row"><button class="btn">احفظ</button><a href="#" id="rcTry">اطبع آخر فاتورة كتجربة</a></div></form>`;
  RC_LOGO = undefined;
  $("#rcLogoFile").addEventListener("change", async (e) => {
    const file = e.target.files[0]; if (!file) return;
    try { RC_LOGO = await logoDataUrl(file); } catch { return toast("تعذر قراءة الصورة", true); }
    $("#rcLogoPrev").src = await printLook(RC_LOGO); $("#rcLogoPrev").hidden = false; $("#rcLogoDel").hidden = false;
    $("#rcLogoMsg").textContent = "هذا شكله على الورق تمامًا (أبيض وأسود). إذا اختفى جزء منه أو صار أسود، فارفع نسخة أبيض وأسود من اللوجو. يُحفظ عند الضغط على «احفظ»";
    previewReceipt();
  });
  $("#rcLogoDel").addEventListener("click", () => {
    RC_LOGO = ""; $("#rcLogoPrev").hidden = true; $("#rcLogoDel").hidden = true; $("#rcLogoFile").value = "";
    $("#rcLogoMsg").textContent = "سيُحذف عند الضغط على «احفظ»";
    previewReceipt();
  });
  const lf = $("#rcForm");
  const showCustom = () => { $("#lbCustom").hidden = lf.label_preset.value !== "custom"; };
  let prevT = null, prevUrl = null;
  const previewCurrent = onThisScreen();
  const appearanceFields = ["title", "header", "footer", "tax_no", "cr_no", "time_format", "names",
    "template", "qr_text", "qr_caption", "qr2_text", "qr2_caption"];
  const appearanceChecks = ["show_cashier", "show_customer", "show_expiry", "show_return_policy",
    "show_item_count", "show_change", "show_item_discount", "show_invoice_discount", "show_rounding"];
  const appearance = () => ({
    paper: +lf.paper.value, lines: [lf.l0.value, lf.l1.value, ...c.lines.slice(2)],
    ...Object.fromEntries(appearanceFields.map((key) => [key, lf.elements[key].value])),
    ...Object.fromEntries(appearanceChecks.map((key) => [key, lf.elements[key].checked])),
    ...(RC_LOGO !== undefined ? { logo: RC_LOGO } : {}),
  });
  const receiptImage = $("#rcPreview"), receiptMessage = $("#rcPreviewMessage");
  let receiptTimer, receiptRequest = 0;
  const previewReceipt = () => {
    clearTimeout(receiptTimer);
    const seq = ++receiptRequest;
    receiptTimer = setTimeout(async () => {
      const current = () => previewCurrent() && lf.isConnected && seq === receiptRequest;
      if (!current()) return;
      try {
        const res = await fetch("/api/settings/receipt", { method: "PUT",
          headers: { "Content-Type": "application/json", "X-Requested-With": "pharm" },
          body: JSON.stringify({ ...appearance(), preview: true }) });
        const result = await res.json();
        if (!res.ok) throw new Error(result.error?.message || "تعذرت المعاينة");
        if (!current()) return;
        receiptImage.src = "data:image/png;base64," + result.png;
        receiptImage.hidden = false;
        receiptMessage.textContent = "بيانات تجريبية";
      } catch (error) {
        if (!current()) return;
        receiptImage.hidden = true;
        receiptMessage.textContent = "تعذرت المعاينة" + (error.message ? " · " + error.message : "");
      }
    }, 300);
  };
  for (const key of ["paper", "l0", "l1", ...appearanceFields, ...appearanceChecks]) {
    lf.elements[key].addEventListener("input", previewReceipt);
  }
  previewReceipt();
  const preview = () => { clearTimeout(prevT); prevT = setTimeout(async () => {
    if (!previewCurrent() || !lf.isConnected) return;
    try {
      const r = await fetch("/api/print/label-preview", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "pharm" },
        body: JSON.stringify({ label_barcode_source: lf.label_barcode_source.value, label_size: labelSize(lf), label_fields: labelFields(lf), label_pharmacy: lf.label_pharmacy.value, label_phone: lf.label_phone.value,
          label_lang: lf.label_lang.value, label_a4: lf.label_a4.value.trim(), label_dpi: +lf.label_dpi.value, label_target: lf.label_target.value.trim(), label_rows: +lf.label_rows.value, label_gap: +lf.label_gap.value || 0, label_text_lang: lf.label_text_lang.value, label_pharmacy_en: lf.label_pharmacy_en.value.trim() }) });
      if (!r.ok) {
        const error = (await r.json()).error?.message || "تعذرت المعاينة";
        if (previewCurrent() && lf.isConnected) { $("#lbPrev").hidden = true; $("#lbPrevMsg").textContent = "⚠ " + error; }
        return;
      }
      const png = await r.blob();
      if (!previewCurrent() || !lf.isConnected) return;
      const dropped = (r.headers.get("X-Label-Dropped") || "").split(",").filter(Boolean);
      if (prevUrl) URL.revokeObjectURL(prevUrl);
      prevUrl = URL.createObjectURL(png);
      $("#lbPrev").src = prevUrl; $("#lbPrev").hidden = false;
      const fromWin = r.headers.get("X-Label-Source") === "windows" ? ` على مقاس ويندوز ${(r.headers.get("X-Label-Size") || "").replace("x", " × ")} مم` : "";
      $("#lbPrevMsg").textContent = dropped.length ? `⚠ المقاس لا يتسع: حُذف ${dropped.map((k) => ({ phone: "الهاتف", pharmacy: "اسم الصيدلية" }[k] || k)).join(" و")}${fromWin}` : `المعاينة بنفس شكل الطباعة المباشرة${fromWin} (بيانات تجربة).`;
    } catch { /* preview only */ }
  }, 300); };
  // #100: through the Windows driver, size, gap and direction come from Windows: the raw-printer fields hide
  const lbMode = () => { const drv = lf.label_lang.value === "driver";
    lf.querySelectorAll(".lbRaw").forEach((x) => { x.hidden = drv; }); lf.querySelectorAll(".lbDrv").forEach((x) => { x.hidden = !drv; }); };
  lbMode(); lf.label_lang.addEventListener("change", lbMode); lf.label_target.addEventListener("change", preview); lf.label_rows.addEventListener("change", preview); lf.label_gap.addEventListener("change", preview); lf.label_text_lang.addEventListener("change", preview); lf.label_pharmacy_en.addEventListener("change", preview);
  showCustom(); preview();
  lf.label_preset.addEventListener("change", () => { if (lf.label_preset.value !== "custom") [lf.label_w.value, lf.label_h.value] = lf.label_preset.value.split("x"); showCustom(); preview(); });
  ["label_w", "label_h", "label_pharmacy", "label_phone", "label_a4", "label_lang", "label_dpi", "label_barcode_source"].forEach((k) => lf[k].addEventListener("change", preview));
  lf.querySelectorAll("[data-lf]").forEach((x) => x.addEventListener("change", preview));
  $("#rcForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try { await api("/api/settings/sales", { method: "PUT", body: { line_order: f.line_order.value } });
      if (f.rounding && +f.rounding.value !== rstep) await api("/api/settings/rounding", { method: "PUT", body: { step: +f.rounding.value } });
      if (f.manual_limit) {
        const ml = exactPiasters(f.manual_limit.value.trim() || "0");
        if (ml == null || ml < 0 || ml > 500) throw new Error("أقصى تقريب يدوي من صفر لـ 5 جنيه");
        if (ml !== rcfg.manual_limit) await api("/api/settings/rounding", { method: "PUT", body: { manual_limit: ml } });
      }
      renderReceiptCfg(await api("/api/settings/receipt", { method: "PUT", body: { ...appearance(), auto_receipt: f.auto_receipt.checked,
      auto_receipt_min: toPiasters(f.auto_receipt_min.value) || 0, copies: +f.copies.value, drawer_on_cash: f.drawer_on_cash.checked, drawer_timing: f.drawer_timing.value,
      label_barcode_source: f.label_barcode_source.value, label_size: labelSize(f), label_fields: labelFields(f), label_pharmacy: f.label_pharmacy.value, label_phone: f.label_phone.value, label_a4: f.label_a4.value.trim(), label_lang: f.label_lang.value, label_target: f.label_target.value.trim(), receipt_target: f.receipt_target.value.trim(),
      label_dpi: +f.label_dpi.value, label_gap: +f.label_gap.value || 0, label_shift: +f.label_shift.value || 0, label_variant: f.label_variant.value, label_flip: f.label_flip.checked, label_rows: +f.label_rows.value, label_text_lang: f.label_text_lang.value, label_pharmacy_en: f.label_pharmacy_en.value.trim() } })); RC_LOGO = undefined; ME.time_format = f.time_format.value; toast("تم الحفظ"); }
    catch (err) { toast(err.message, true); }
  });
  $("#rcTry").addEventListener("click", async (e) => {
    e.preventDefault();
    const last = (await api("/api/sales"))[0];
    if (!last) return toast("لا توجد فواتير اليوم", true);
    printDoc("receipt", last.id);
  });
  $("#lbTest").addEventListener("click", async () => {
    try {
      const r = await api("/api/print/label-test", { method: "POST", body: { label_barcode_source: lf.label_barcode_source.value, label_size: labelSize(lf), label_fields: labelFields(lf), label_lang: lf.label_lang.value,
        label_target: lf.label_target.value.trim(), label_dpi: +lf.label_dpi.value, label_gap: +lf.label_gap.value || 0, label_shift: +lf.label_shift.value || 0,
        label_variant: lf.label_variant.value, label_flip: lf.label_flip.checked, label_rows: +lf.label_rows.value, label_text_lang: lf.label_text_lang.value, label_pharmacy_en: lf.label_pharmacy_en.value.trim() } });
      toast(`أُرسل ${r.labels} ملصق تجربة${r.size ? ` على مقاس ${r.size.replace("x", " × ")} مم` : ""} — إذا خرجت سليمة فاضغط «احفظ»`);
    } catch (err) { toast(err.message, true); }
  });
  $("#lbCal").addEventListener("click", async () => {
    // #100: the printer feeds a few blank labels while its gap sensor learns the roll on the screen
    try {
      await api("/api/print/label-calibrate", { method: "POST", body: { label_size: labelSize(lf), label_lang: lf.label_lang.value,
        label_target: lf.label_target.value.trim(), label_dpi: +lf.label_dpi.value, label_gap: +lf.label_gap.value || 0 } });
      toast("أُرسل أمر المعايرة — ستسحب الطابعة بضعة ملصقات فارغة ثم تتوقف تلقائيًا");
    } catch (err) { toast(err.message, true); }
  });
  $("#rcTest").addEventListener("click", async () => {
    try { await api("/api/print/test", { method: "POST", body: { target: $("#rcForm").receipt_target.value.trim() } }); toast("تم الإرسال للطابعة"); }
    catch (err) { toast(err.message, true); }
  });
  $("#rcKick").addEventListener("click", async () => {
    // the drawer opens on the SAVED printer (the one the cashier will use)
    try { await api("/api/print/drawer", { method: "POST", body: { reason: "تجربة الدرج من صفحة البرنامج" } }); toast("تم إرسال أمر فتح الدرج"); }
    catch (err) { toast(err.message, true); }
  });
}
const CH_GROUP = { card: "فيزا", transfer: "محفظة إلكترونية" };
async function renderChannels(list) {
  CHANNELS = null;
  const accs = await moneyAccounts(true), seeAcc = ME.permissions.includes("cash.see_expected");
  $("#chBox").innerHTML = `<p class="muted">الكاشير بيختار المجموعة (فيزا أو محفظة إلكترونية) وبعدين الطريقة. كل طريقة فلوسها بتنزل في حسابها، وبيتراجع كل حساب لوحده.</p>
    <table><thead><tr><th>المجموعة</th><th>الاسم</th>${seeAcc ? "<th>الفلوس بتنزل في</th>" : ""}<th>مفعّل</th><th></th></tr></thead><tbody>
    ${list.map((c) => `<tr data-id="${esc(c.id)}"><td><select name="kind">${Object.entries(CH_GROUP).map(([k, t]) => `<option value="${k}" ${c.kind === k ? "selected" : ""}>${t}</option>`).join("")}</select></td><td><input name="name" value="${esc(c.name)}"></td>
      ${seeAcc ? `<td><select name="acc"><option value="">— مش محدد —</option>${srcOptions(accs, c.account_id, { drawer: false, outside: false })}</select></td>` : ""}
      <td><input type="checkbox" name="is_active" ${c.is_active ? "checked" : ""}></td><td><button class="btn small secondary" data-chsave>احفظ</button></td></tr>`).join("")}</tbody></table>
    <form class="row mt" id="chNew"><label class="f">المجموعة <select name="kind"><option value="card">فيزا</option><option value="transfer">محفظة إلكترونية</option></select></label>
      <label class="f">الاسم <input name="name" required placeholder="مثال: جهاز البنك الأهلي"></label><button class="btn small">أضف</button></form>`;
  document.querySelectorAll("[data-chsave]").forEach((b) => b.addEventListener("click", async () => {
    const tr = b.closest("tr");
    const body = { name: tr.querySelector("[name=name]").value, is_active: tr.querySelector("[name=is_active]").checked, kind: tr.querySelector("[name=kind]").value };
    if (tr.querySelector("[name=acc]")) body.account_id = tr.querySelector("[name=acc]").value || null;
    try { renderChannels((await api(`/api/payment-channels/${tr.dataset.id}`, { method: "PATCH", body })).channels); toast("تم الحفظ"); }
    catch (err) { toast(err.message, true); }
  }));
  $("#chNew").addEventListener("submit", async (e) => {
    e.preventDefault();
    try { renderChannels((await api("/api/payment-channels", { method: "POST", body: { kind: e.target.kind.value, name: e.target.name.value } })).channels); }
    catch (err) { toast(err.message, true); }
  });
}
const MB = (b) => (b < 1048576 ? `${Math.max(1, Math.round(b / 1024))} ك.ب` : `${(b / 1048576).toFixed(1)} ميجا`);
const BK_INT = [[15, "ربع ساعة"], [30, "نصف ساعة"], [60, "ساعة"], [360, "6 ساعات"]];
const BK_REASON = { schedule: "في موعدها", manual: "يدوي", shift_close: "إغلاق الشيفت", shutdown: "إغلاق البرنامج" };
function renderBackup(b) {
  const c = b.settings, st = b.state, ago = st.last_at ? Math.round((Date.now() - new Date(st.last_at)) / 60000) : null;
  $("#bkBox").innerHTML = `
    ${st.last_ok === false ? `<p class="badge b-err">✕ آخر محاولة فشلت: ${esc(st.last_error || "")}</p>` : ""}
    ${st.last_at ? `<p class="badge b-ok">✓ آخر نسخة من ${ago < 60 ? `${ago} دقيقة` : `${Math.round(ago / 60)} ساعة`} — ${MB(st.last_bytes || 0)} — ${esc(BK_REASON[st.last_reason] || "")}</p>`
      : `<p class="badge b-warn">⚠ لم تُعمل أي نسخة تلقائية بعد</p>`}
    <form id="bkForm" class="bk">
      <div><b>كل كم من الوقت</b><div class="seg" role="radiogroup">${BK_INT.map(([v, t]) => `<label><input type="radio" name="interval_min" value="${v}" ${c.interval_min === v ? "checked" : ""}> ${t}${v === 60 ? " (الافتراضي)" : ""}</label>`).join("")}</div>
        <label class="chk"><input type="checkbox" name="on_shift_close" ${c.on_shift_close ? "checked" : ""}> ونسخة أيضًا عند إغلاق الشيفت</label>
        <p class="muted">إذا لم يحدث أي تغيير منذ آخر نسخة، لا تُعمل نسخة جديدة.</p></div>
      <div><b>عدد النسخ المحفوظة</b>
        <label class="f">آخر <input class="narrow" type="number" name="keep_last" min="1" max="100" value="${c.keep_last}"> نسخ — تُحذف الأقدم تلقائيًا</label>
        <label class="f">+ نسخة من كل يوم لآخر <input class="narrow" type="number" name="keep_daily" min="0" max="60" value="${c.keep_daily}"> يوم</label>
        <label class="f">+ نسخة من كل أسبوع لآخر <input class="narrow" type="number" name="keep_weekly" min="0" max="52" value="${c.keep_weekly}"> أسابيع</label>
        <p class="muted">النسخ اليومية والأسبوعية حتى إذا اكتُشف خطأ بعد أيام، تجد نسخة سابقة له.</p></div>
      <div><b>نسخة خارج الجهاز</b>
        <label class="f">ذاكرة فلاش أو قرص خارجي أو مجلد Google Drive على الجهاز (المسار كامل)
          <input name="offsite_dir" value="${esc(c.offsite_dir)}" placeholder="E:\\نسخ الصيدلية" dir="auto"></label>
        ${!c.offsite_dir ? `<p class="badge b-warn">⚠ لا توجد نسخة خارج الجهاز — إذا تعطل الجهاز ستضيع النسخ معه</p>`
          : b.offsite_stale ? `<p class="badge b-warn">⚠ آخر نسخة خارج الجهاز ${st.offsite_at ? esc(st.offsite_at.slice(0, 10)) : "لا يوجد"}${st.offsite_error ? ` — ${esc(st.offsite_error)}` : ""}</p>`
          : `<p class="badge b-ok">✓ آخر نسخة خارج الجهاز ${esc(stamp(st.offsite_at))}</p>`}</div>
      <div class="row"><button class="btn">احفظ</button><button class="btn secondary" type="button" id="bkNow">اعمل نسخة الآن</button></div>
    </form>
    <details class="mt"><summary>النسخ الموجودة (${b.files.length}) — المساحة ${MB(b.total_bytes)} — المجلد ${esc(b.folder)}</summary>
      <table><tbody>${b.files.map((f) => `<tr><td dir="ltr">${esc(f.name)}</td><td>${MB(f.bytes)}</td><td>${f.auto ? "تلقائي" : "يدوي / قبل تحديث"}</td></tr>`).join("")}</tbody></table></details>`;
  $("#bkForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      renderBackup(await api("/api/backup", { method: "PUT", body: {
        interval_min: +f.querySelector("[name=interval_min]:checked").value, on_shift_close: f.on_shift_close.checked,
        keep_last: +f.keep_last.value, keep_daily: +f.keep_daily.value, keep_weekly: +f.keep_weekly.value,
        offsite_dir: f.offsite_dir.value } }));
      toast("تم الحفظ");
    } catch (err) { toast(err.message, true); }
  });
  $("#bkNow").addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "جارٍ عمل نسخة…";
    try { renderBackup(await api("/api/backup/run", { method: "POST", body: {} })); toast("عُملت النسخة وتم التحقق منها"); }
    catch (err) { e.target.disabled = false; e.target.textContent = "اعمل نسخة الآن"; toast(err.message, true); }
  });
}
// ---------------------------------------------------------------- restore from a backup file (walk 06/12, defect 1)
// The program had no restore anywhere but the first-run screen. Reading a file here is free and changes nothing:
// the server opens the ZIP (never the live database) and answers what is inside it, and the panel shows that
// before the owner types anything. The swap itself happens after the program restarts, when no database
// connection is open: the safety copy of the current data, the staged check and the move are backup.restore's,
// and a step that fails leaves the current database as it was. The file handed over is the one that was shown,
// bound by its sha256.
const BK_WORDS = ["استرجاع", "restore"];   // the typed word in either screen language (Codex P2: English mode
                                          // asked for «Restore» and the button stayed shut)
const bkWordOk = (v) => BK_WORDS.includes(String(v || "").trim().toLowerCase());
const BK_COUNT = [["items", "صنف"], ["sales", "فاتورة بيع"], ["purchase_invoices", "فاتورة شراء"], ["customers", "عميل"]];
function rowCounts(c) {
  if (!c) return "";
  return BK_COUNT.filter(([k]) => c[k] !== undefined).map(([k, t]) => `${c[k]} ${t}`).join(" · ");
}
function renderRestorePanel(s) {
  const box = $("#bkRestore");
  if (!box) return;
  const r = s?.result, f = s?.failure;
  box.innerHTML = `
    ${f ? `<p class="badge b-err">✕ آخر استرجاع رُفض ولم يتغيّر شيء: ${esc(f.reason_ar || "راجع ملف restore.log")}</p>
      <p><button class="btn small secondary" type="button" id="bkResSeen">تمام</button></p>` : ""}
    ${r ? `<p class="badge b-ok">✓ تم الاسترجاع وفتح البيانات: ${esc(rowCounts(r.counts))}${r.last_sale_at ? ` — آخر بيع ${esc(dayDmy(r.last_sale_at))}` : ""}</p>
      <p class="muted">النسخة المسترجعة: ${esc(r.file || "")} — ${esc(dmyStamp(r.at))}${r.pre_restore ? `. بياناتك اللي قبلها محفوظة في ${esc(String(r.pre_restore).split(/[\\/]/).pop())}` : ""}</p>
      <p><button class="btn small secondary" type="button" id="bkResOk">تمام</button></p>` : ""}
    <p class="muted">اختر ملف نسخة احتياطية. الملف يُفحص ويُعرض ما بداخله قبل أي تغيير، وبياناتك الحالية تُحفظ في نسخة قبل الاسترجاع.</p>
    <div class="row"><label class="f">ملف النسخة الاحتياطية <input type="file" id="bkRestoreFile" accept=".zip"></label>
      <button class="btn secondary" type="button" id="bkRestoreCheck">افحص الملف</button></div>
    <div id="bkRestoreOut"></div>`;
  const dismiss = async (which) => {
    try { renderRestorePanel(await api("/api/backup/restore-result", { method: "POST", body: { dismiss: which } })); }
    catch (e) { toast(e.message, true); }
  };
  $("#bkResOk")?.addEventListener("click", () => dismiss("result"));
  $("#bkResSeen")?.addEventListener("click", () => dismiss("failure"));
  $("#bkRestoreFile")?.addEventListener("change", () => { const out = $("#bkRestoreOut"); if (out) out.innerHTML = ""; });
  $("#bkRestoreCheck")?.addEventListener("click", async (e) => {
    const file = $("#bkRestoreFile")?.files?.[0];
    if (!file) { toast("اختر ملف النسخة الاحتياطية أولًا", true); return; }
    const btn = e.target;
    btn.disabled = true; btn.textContent = "جارٍ فحص الملف…";
    try { showRestoreFile(await api("/api/backup/inspect", { method: "POST", form: (() => { const fd = new FormData(); fd.set("file", file); return fd; })() })); }
    catch (err) { toast(err.message, true); }
    finally { btn.disabled = false; btn.textContent = "افحص الملف"; }
  });
}
// what is actually inside the file, then the word. Nothing is sent before both.
function showRestoreFile(info) {
  const out = $("#bkRestoreOut");
  if (!out) return;
  if (!info.ok) {
    out.innerHTML = `<p class="badge b-err">✕ هذا الملف ليس نسخة احتياطية سليمة، ولم يتغير شيء:</p>
      <ul class="notes">${(info.problems_ar || []).map((p) => `<li>${esc(p)}</li>`).join("") || `<li>الملف غير مقروء</li>`}</ul>`;
    return;
  }
  out.innerHTML = `<div class="panel">
    <h2>اللي جوه الملف</h2>
    <div class="totals">
      <div>تاريخ النسخة<b>${esc(dmyStamp(info.created_at) || "غير معروف")}</b></div>
      <div>حجم الملف<b>${esc(MB(info.bytes))}</b></div>
      <div>اسم الصيدلية<b>${esc(info.pharmacy || "غير معروف")}</b></div>
      <div>عدد الأصناف<b>${info.items === null || info.items === undefined ? "غير معروف" : info.items}</b></div>
      <div>آخر بيع<b>${esc(info.last_sale_at ? dayDmy(info.last_sale_at) : "لا يوجد")}</b></div>
    </div>
    ${(info.warnings_ar || []).length ? `<p class="badge b-warn">⚠ النسخة فيها تحذيرات — البيانات مقروءة، لكن دي مش نسخة نظيفة:</p>
      <ul class="notes">${info.warnings_ar.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
    <p class="badge b-warn">⚠ الاسترجاع يستبدل بيانات هذا الجهاز بالتي في الملف. نحفظ بياناتك الحالية في نسخة قبلها، ولو فشلت أي خطوة لا يتغير شيء.</p>
    <label class="f">اكتب كلمة «استرجاع» حتى يُفتح زر الاسترجاع <input id="bkRestoreWord" autocomplete="off" dir="auto"></label>
    <p class="row"><button class="btn danger" type="button" id="bkRestoreGo" disabled>استرجع النسخة</button></p>
  </div>`;
  const word = $("#bkRestoreWord"), go = $("#bkRestoreGo");
  word.addEventListener("input", () => { go.disabled = !bkWordOk(word.value); });
  go.addEventListener("click", async () => {
    go.disabled = true; go.textContent = "جارٍ الاسترجاع…";
    try {
      await api("/api/backup/restore", { method: "POST", body: { token: info.token, confirm: word.value.trim(),
        accept_warnings: (info.warnings_ar || []).length > 0 } });
      toast("بدأ الاسترجاع. البرنامج بيقفل ويفتح لوحده، وبياناتك القديمة محفوظة.");
      await waitForRestart();
    } catch (err) {
      go.disabled = false; go.textContent = "استرجع النسخة";
      toast(err.message, true);
    }
  });
}
// the program closes itself (exit 75) and the launcher starts it again: wait for it to go and come back
async function waitForRestart() {
  let down = false;
  for (let i = 0; i < 120; i++) {
    try { const r = await fetch("/api/health", { cache: "no-store" }); if (r.ok && down) { location.reload(); return; } }
    catch { down = true; }
    await new Promise((ok) => setTimeout(ok, 1000));
  }
  toast("البرنامج لا يزال يغلق. افتح الصفحة مرة أخرى بعد قليل.", true);
}
async function checkUpdateBadge() {
  if (!ME?.permissions?.includes("settings.manage")) { $("#navSystem")?.setAttribute("hidden", ""); return; }
  const user = ME.user.id;
  try {
    const st = await api("/api/system/update", { settleAfterNavigation: true });
    if (ME?.user.id === user) $("#updBadge").hidden = !st.available;
  } catch { /* offline */ }
}

// An open tab keeps its old app.js after an update (#153): compare the shell it was loaded with to the server's.
const BUILD = document.querySelector('meta[name="pharm-build"]')?.content || null;
function screenIdle() {
  // reloading by itself is safe only where nothing typed can be lost: sign-in, home, an empty sale screen,
  // and only while no field holds text the person typed but the screen has not saved yet
  if ($("dialog[open]")) return false;
  if (API.busy || Date.now() - API.last < 3000) return false;     // a scan or a save may still be on its way
  const typed = [...document.querySelectorAll("input, textarea, select")].some((el) =>
    el.type === "checkbox" || el.type === "radio" ? el.checked !== el.defaultChecked
      : el.tagName === "SELECT" ? [...el.options].some((o) => o.selected !== o.defaultSelected)
        : el.value !== el.defaultValue);
  if (typed) return false;
  const h = location.hash || "#/home";
  if (h === "#/login" || h === "#/home") return true;
  return h.startsWith("#/pos") && !(SALE?.lines?.length);
}
async function checkBuild() {
  if (!BUILD || checkBuild.stale) return;
  let h;
  try { h = await (await fetch("/api/health", { cache: "no-store" })).json(); } catch { return; }   // restarting
  if (!h?.web || h.web === BUILD) return;
  if (screenIdle()) { location.reload(); return; }
  checkBuild.stale = true;
  $("#staleBar").hidden = false;
}
if (BUILD) {
  $("#staleBar")?.addEventListener("click", () => location.reload());
  setInterval(checkBuild, 60000);
  window.addEventListener("focus", checkBuild);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) checkBuild(); });
}

// ------------------------------------------------------------------ sales history / returns
const SALE_ST = { completed: "مكتملة", voided: "ملغاة" };
// the pharmacy's own clock for everything a screen shows: the PC's zone never decides what day or time a screen
// says (a sale at 22:30 UTC on 1 November is 00:30 on the 2nd in Cairo, and must read so on a PC set elsewhere)
const TZ = "Africa/Cairo";
const cairoParts = (d = new Date()) => {
  const p = {};
  new Intl.DateTimeFormat("en-GB", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(d).forEach((x) => { p[x.type] = x.value; });
  return { y: +p.year, m: +p.month, d: +p.day, H: +p.hour % 24, M: +p.minute };
};
const cairoIsoDay = (d = new Date()) => {
  const p = cairoParts(d);
  return `${p.y}-${String(p.m).padStart(2, "0")}-${String(p.d).padStart(2, "0")}`;
};
const localDay = (d = new Date()) => cairoIsoDay(d);
// dates and times follow the screen language; in Arabic the digits are Latin (-u-nu-latn), because a time read
// «١٠:٠٦ ص» next to «1,234.56» is the same program in two number systems (owner 10/12). The 12/24 setting is H12()
const LOC = () => (I18N.on ? "en-GB" : "ar-EG-u-nu-latn");
// #206: every time shown follows the pharmacy's setting (12-hour with ص/م by default, or 24-hour); stored values unchanged
const H12 = () => (ME?.time_format ?? "12") !== "24";
const hhmm = (iso) => (iso ? new Date(iso).toLocaleTimeString(LOC(), { timeZone: TZ, hour: "2-digit", minute: "2-digit", hour12: H12() }) : "");
const hourLabel = (h) => (H12() ? `${h % 12 || 12}${h < 12 ? "ص" : "م"}` : String(h));
const dayOf = (iso) => (iso ? isoDay(new Date(iso)) : "");   // local day of a UTC timestamp

// --------------------------------------------------------------- day/month/year: what the person reads and types
// Owner 05/12: what is stored stays ISO (the database, the API, every comparison and every ORDER BY); what he reads
// and types is day/month/year, whatever Windows' regional settings say. The field below replaces <input type="date">,
// whose order comes from the browser's own locale and cannot be set from the page: measured on 05/12, typing
// 03122026 into a lang="en-GB" date input stored 2026-03-12 — 3 December became 12 March with nothing on screen
// saying so. Nothing here parses a date: the field has three fixed parts and hands over its own ISO, and the
// day-first reading of typed text lives in one place, on the server (parse_date / parse_expiry).
const MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];
const WEEK_AR = ["سبت", "أحد", "اثن", "ثلا", "أرب", "خمي", "جمع"];        // the pharmacy's week starts on Saturday
const DMY_BAD = "تاريخ غير صحيح — اكتبه يوم/شهر/سنة، مثال 26/11/2026";
// ISO -> what he reads: "2026-12-03" -> "03/12/2026", "2026-12" -> "12/2026". Display only, never compared.
const dmy = (iso) => {
  const s = String(iso ?? "");
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (m) return `${m[3]}/${m[2]}/${m[1]}`;
  const mo = /^(\d{4})-(\d{2})$/.exec(s);
  return mo ? `${mo[2]}/${mo[1]}` : s;
};
const dayDmy = (iso) => (iso ? dmy(dayOf(iso)) : "");                     // a recorded moment -> its day, day-first
const dmyStamp = (iso) => (iso ? `${dayDmy(iso)} ${hhmm(iso)}` : "");       // the same moment, day-first, with its time
const dmyDay = (v) => (/^\d{4}-\d{2}-\d{2}$/.test(String(v ?? "")) ? dmy(v) : v);   // a plain ISO day as he reads it; a full instant is left alone
const MON3 = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// an English reader reads 07 Dec 2026, not 07/12/2026 (which he takes as 12 July); the Excel file writes the same
// shape, so the screen and the file never disagree (review P2-4)
const enDay = (v) => (/^\d{4}-\d{2}-\d{2}$/.test(String(v ?? ""))
  ? `${String(v).slice(8, 10)} ${MON3[+String(v).slice(5, 7) - 1]} ${String(v).slice(0, 4)}` : v);
const enStamp = (d) => {
  const p = cairoParts(d);                       // the printed moment is the pharmacy's, whatever the PC says
  return `${String(p.d).padStart(2, "0")} ${MON3[p.m - 1]} ${p.y}`
    + ` ${String(p.H).padStart(2, "0")}:${String(p.M).padStart(2, "0")}`;
};
const dmyDays = (y, m) => new Date(y, m, 0).getDate();                   // days in month m (1-12)
// the field's own three parts as ISO: no dialect and no guessing, and a day that does not exist in that month
// (31/02) gives "" so nothing wrong is ever sent
const isoOf = (el) => {
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4}|\d{2})$/.exec(String(el?.value || "").trim());
  if (!m) return "";
  const d = +m[1], mo = +m[2], y = m[3].length === 2 ? 2000 + +m[3] : +m[3];
  if (mo < 1 || mo > 12 || d < 1 || d > dmyDays(y, mo)) return "";
  return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
};
// what a date field sends: its own ISO when it holds a real date, else the text he typed — the server's own message
// answers him, and nothing about the field ever blocks a save
const dmySent = (el) => isoOf(el) || String(el?.value || "").trim() || null;
const setDmy = (el, iso) => {
  if (!el) return;
  if (el.classList.contains("dmyin")) { el.value = dmy(iso); el.dataset.iso = iso || ""; }
  else el.value = iso || "";
};
const isoDmy = (el) => (el?.classList.contains("dmyin") ? isoOf(el) : el?.value || "");
// typing needs no slashes: 26112026 becomes 26/11/2026 as he types; Arabic-Indic digits are digits (#646)
const dmyTyping = (raw) => {
  const pasted = /^\s*(\d{4})-(\d{2})-(\d{2})\s*$/.exec(String(raw ?? ""));   // a date copied out of a sheet or an email
  if (pasted) return `${pasted[3]}/${pasted[2]}/${pasted[1]}`;
  const s = digits(raw);
  if (s.includes("/")) {                       // he typed a separator himself: keep his own parts, cut to length
    const p = s.split("/").map((x) => x.replace(/\D/g, ""));
    const out = ["", "", ""];
    let carry = "";
    for (let i = 0; i < p.length && i < 3; i++) {
      const t = carry + p[i];
      out[i] = t.slice(0, i === 2 ? 4 : 2);
      carry = t.slice(out[i].length);          // 26/112 is 26/11 + a 2 that belongs to the year, not a digit to drop
    }
    if (carry && p.length < 3) out[p.length] = carry.slice(0, 4);
    const used = Math.min(3, Math.max(1, p.length + (carry && p.length < 3 ? 1 : 0)));
    return out.slice(0, used).join("/");
  }
  const d = s.replace(/\D/g, "").slice(0, 8);
  if (d.length <= 2) return d;
  return d.length <= 4 ? `${d.slice(0, 2)}/${d.slice(2)}` : `${d.slice(0, 2)}/${d.slice(2, 4)}/${d.slice(4)}`;
};
// a field that comes up holding the stored value starts again on the first digit he types, like the native one did:
// at the counter nobody selects the old date first
const typingOver = (kind, value, selStart, selEnd) => {
  const full = kind === "tm" ? 4 : 8;
  return digits(value).replace(/\D/g, "").length >= full && selStart === selEnd;
};
// where the caret goes after the field rewrote itself: count the digits before it in the same alphabet he typed in
// (Arabic-Indic digits are not \d, so counting with \d sent the caret back to the first digit — #646's helper does it)
const caretAfter = (before, caret, out) => {
  const n = digits(before.slice(0, caret)).replace(/\D/g, "").length;
  let seen = 0;
  for (let i = 0; i < out.length; i++) {
    if (/[0-9]/.test(out[i])) { seen++; if (seen === n) return i + 1; }
  }
  return out.length;
};
const dmyPad = (v) => {
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{2}|\d{4})$/.exec(String(v || "").trim());
  // a two-digit year is widened to the four digits it will be stored as, so the field shows what he is saving
  return m ? `${m[1].padStart(2, "0")}/${m[2].padStart(2, "0")}/${m[3].length === 2 ? 2000 + +m[3] : m[3]}` : v;
};
// the field itself: three fixed parts in the order he reads them, its own calendar button, and one line under it
// that says what is wrong without ever taking the save away from him
// the same for the clock: 24-hour, typed as digits (1130 -> 11:30), Arabic-Indic digits included. What it sends is
// "HH:MM", unchanged, and the field never decides anything else.
const TM_BAD = "وقت غير صحيح — اكتبه بنظام 24 ساعة، مثال 23:59";
const tmTyping = (raw) => {
  const d = digits(raw).replace(/\D/g, "").slice(0, 4);
  return d.length <= 2 ? d : `${d.slice(0, 2)}:${d.slice(2)}`;
};
const tmOf = (el) => {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(el?.value || "").trim());
  if (!m) return "";
  const h = +m[1], mi = +m[2];
  return h <= 23 && mi <= 59 ? `${String(h).padStart(2, "0")}:${String(mi).padStart(2, "0")}` : "";
};
function tmSettle(el) {
  const iso = tmOf(el), bad = Boolean(el.value.trim()) && !iso;
  el.setAttribute("aria-invalid", bad ? "true" : "false");
  const err = el.closest(".dmyf")?.querySelector(".dmyerr");
  if (err) { err.textContent = bad ? TM_BAD : ""; err.hidden = !bad; }
}
const timeField = (attrs, value) => `<span class="dmyf"><input class="tmmin" ${attrs} inputmode="numeric" autocomplete="off"
  dir="ltr" maxlength="5" placeholder="ساعة:دقيقة" value="${esc(value || "")}"><small class="dmyerr" role="alert" hidden></small></span>`;
const dmyField = (attrs, iso, opts = {}) => `<span class="dmyf"><input class="dmyin" ${attrs} inputmode="numeric" autocomplete="off" dir="ltr"
  maxlength="10" placeholder="يوم/شهر/سنة" value="${esc(dmy(iso))}" data-iso="${esc(iso || "")}"${opts.readonly ? " readonly" : ""}${opts.disabled ? " disabled" : ""}>${opts.calendar === false ? "" : `<button type="button" class="btn small secondary dmycal noprint" aria-label="التقويم" title="التقويم">التقويم</button>`}<small class="dmyerr" role="alert" hidden></small></span>`;
function dmySettle(el) {
  const v = dmyPad(el.value.trim());
  if (v !== el.value) el.value = v;
  const iso = isoOf(el), bad = Boolean(v) && !iso;
  el.dataset.iso = iso;
  el.setAttribute("aria-invalid", bad ? "true" : "false");
  const err = el.closest(".dmyf")?.querySelector(".dmyerr");
  if (err) { err.textContent = bad ? DMY_BAD : ""; err.hidden = !bad; }
}
let DMY_POP = null;
function closeDmyPicker() { if (DMY_POP) { DMY_POP.remove(); DMY_POP = null; } }
// the calendar is a convenience; typing the date is the path that must always work
function openDmyPicker(input) {
  closeDmyPicker();
  const at = isoOf(input) || localDay();
  let y = +at.slice(0, 4), m = +at.slice(5, 7) - 1;
  const pop = document.createElement("div");
  pop.className = "dmypop noprint";
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "التقويم");
  const draw = () => {
    const lead = (new Date(y, m, 1).getDay() + 1) % 7, days = dmyDays(y, m + 1), today = localDay();
    const cells = Array.from({ length: lead }, () => "<span></span>");
    for (let d = 1; d <= days; d++) {
      const iso = `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      cells.push(`<button type="button" data-d="${iso}" class="${iso === today ? "today" : ""}${iso === at ? " sel" : ""}">${d}</button>`);
    }
    pop.innerHTML = `<div class="hd"><button type="button" data-mv="-1" aria-label="الشهر السابق">‹</button>
      <b>${MONTHS_AR[m]} ${y}</b><button type="button" data-mv="1" aria-label="الشهر التالي">›</button></div>
      <div class="wd">${WEEK_AR.map((w) => `<span>${w}</span>`).join("")}</div><div class="grid">${cells.join("")}</div>`;
  };
  draw();
  document.body.append(pop);
  const r = input.getBoundingClientRect();
  pop.style.top = `${Math.max(8, Math.min(window.innerHeight - pop.offsetHeight - 8, r.bottom + 4))}px`;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - pop.offsetWidth - 8, r.left))}px`;
  pop.addEventListener("click", (e) => {
    const mv = e.target.closest("[data-mv]");
    if (mv) { m += +mv.dataset.mv; if (m < 0) { m = 11; y--; } if (m > 11) { m = 0; y++; } draw(); return; }
    const d = e.target.closest("[data-d]");
    if (!d) return;
    setDmy(input, d.dataset.d);
    dmySettle(input);
    closeDmyPicker();
    input.focus();
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
}
if (typeof document !== "undefined") {
  const kindOf = (el) => (el.classList?.contains("dmyin") ? "dmy" : el.classList?.contains("tmmin") ? "tm" : "");
  // what he typed in the invoice date survives a re-render until it is a real date: the stored value coming back
  // over his text, and the line saying why the server refused it, is how a wrong date gets entered silently
  const keepTypedDate = (el, kind) => {
    if (kind !== "dmy" || el.getAttribute("data-h") !== "invoice_date" || !CUR.invoice) return;
    const iso = isoOf(el), bad = !iso && Boolean(el.value.trim());
    if (bad) INV_DMY = { id: CUR.invoice.id, value: el.value, iso, msg: DMY_BAD };
    else if (INV_DMY && INV_DMY.id === CUR.invoice.id) INV_DMY = null;
  };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && DMY_POP) { closeDmyPicker(); return; }
    const el = e.target, kind = kindOf(el);
    if (!kind || e.ctrlKey || e.metaKey || e.altKey) return;
    const ch = e.key;
    if (!(ch.length === 1 && /[0-9\u0660-\u0669\u06F0-\u06F9]/.test(ch))) return;
    if (typingOver(kind, el.value, el.selectionStart, el.selectionEnd)) { el.value = ""; el.dataset.iso = ""; }
  });
  document.addEventListener("input", (e) => {
    const el = e.target, kind = kindOf(el);
    if (!kind) return;
    const before = el.value, caret = el.selectionStart ?? before.length;
    const out = kind === "tm" ? tmTyping(before) : dmyTyping(before);
    if (out !== before) {
      el.value = out;
      const pos = caretAfter(before, caret, out);
      try { el.setSelectionRange(pos, pos); } catch { /* not a focusable field */ }
    }
    if (kind === "dmy") el.dataset.iso = /\d{4}$/.test(el.value) ? isoOf(el) : "";   // a two-digit year is not a year yet
    keepTypedDate(el, kind);
    const err = el.closest(".dmyf")?.querySelector(".dmyerr");
    if (err) { err.hidden = true; err.textContent = ""; }
    el.removeAttribute("aria-invalid");
  });
  const settle = (el) => { const kind = kindOf(el); if (kind === "dmy") dmySettle(el); else if (kind === "tm") tmSettle(el); keepTypedDate(el, kind); };
  // a value the flush wrote itself can leave the browser thinking the field never changed, so the screen's change
  // handler never runs and the edit is lost on blur. Remember the value it had when he arrived, and if nothing
  // announced the edit by the time he leaves, announce it here.
  const TYPED = "input.dmyin, input.tmmin";
  document.addEventListener("focusin", (e) => { if (e.target.matches?.(TYPED)) e.target.dataset.fv = e.target.value; });
  document.addEventListener("change", (e) => { if (e.target.matches?.(TYPED)) e.target.dataset.fv = e.target.value; });
  document.addEventListener("focusout", (e) => {
    const el = e.target;
    if (el.matches?.(TYPED) && el.dataset.fv != null && el.value !== el.dataset.fv) {
      el.dataset.fv = el.value;
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
  document.addEventListener("change", (e) => settle(e.target));
  document.addEventListener("focusout", (e) => settle(e.target));
  document.addEventListener("click", (e) => {
    const b = e.target.closest?.(".dmycal");
    if (b) { openDmyPicker(b.closest(".dmyf").querySelector(".dmyin")); return; }
    if (DMY_POP && !e.target.closest?.(".dmypop")) closeDmyPicker();
  });
}

async function viewSales() {
  if (ME.permissions.includes("sales.totals")) return viewSalesAdvanced();
  return viewSalesSimple();
}

// تقرير فواتير المبيعات المتقدم: فلاتر بالنوع والساعة والصنف، ألوان، إجماليات، تفاصيل تحت الجدول، طباعة مختصر/كامل/المحدد
const INV_TYPES = [["cash", "نقدي"], ["card", "بطاقة"], ["transfer", "تحويل"], ["credit", "آجل"], ["delivery", "توصيل"], ["contract", "تعاقد"],
  ["returned", "عليها مرتجع"], ["discounted", "عليها خصم"], ["voided", "ملغاة"], ["draft", "معلقة (ما زالت مفتوحة)"]];
async function viewSalesAdvanced() {
  const can = (p) => ME.permissions.includes(p);
  const now = new Date();
  const sel = new Set(), types = new Set();
  let R = null, item = null, open = null, loadSeq = 0;
  let marks = [""];     // where each listed page starts: "" = the newest invoice, else the last invoice of the page before
  app.innerHTML = `<section class="panel noprint"><div class="row between"><h1>فواتير البيع</h1><a href="#/owner-reports">تقارير المالك</a></div>
    <div class="row range"><div class="seg2 small">${Object.entries(periodPresets()).map(([k, [t]]) => `<button type="button" data-ip="${k}" class="${k === "today" ? "on" : ""}">${t}</button>`).join("")}</div>
      <label class="f">من ${dmyField('id="iF"', isoDay(now))}${timeField('id="iFh" aria-label="من الساعة"', "00:00")}</label>
      <label class="f">إلى ${dmyField('id="iT"', isoDay(now))}${timeField('id="iTh" aria-label="إلى الساعة"', "23:59")}</label></div>
    <div class="row tags mt" role="group" aria-label="نوع الفاتورة">${INV_TYPES.map(([k, t]) => `<button type="button" class="chip tgl" data-it="${k}" aria-pressed="false">${t}</button>`).join("")}</div>
    <p class="muted small">بدون اختيار = كل الفواتير المكتملة. إذا اخترت أكثر من نوع تظهر الفواتير من أي منها. "ملغاة" و"معلقة" كل منهما بمفردها.</p>
    <div class="row"><label class="f grow">رقم الفاتورة أو اسم العميل أو هاتفه <input id="iQ" autocomplete="off" placeholder="مثال: 125 أو منى أو 0101"></label>
      <label class="f grow">فيها صنف <input id="iItem" autocomplete="off" placeholder="اكتب اسم الصنف"></label>
      <label class="f">الموظف <select id="iUser"><option value="">الكل</option></select></label>
      <button class="btn" id="iGo">اعرض</button></div><div id="iItemRes" class="cands"></div><div id="iItemChip"></div></section>
  <section class="panel" id="iRep"><div id="iBox"><p class="muted">جارٍ التحميل…</p></div></section><div id="iDetail"></div>`;
  const reportBox = $("#iBox");
  // a first load asks the question afresh; another page of the same answer keeps its totals and its moment
  // (`until`), so the pages stay the ones the totals describe and nothing is added up again (#461)
  // Pages are cut by the invoice they follow (`after`), not by a position: a void or a sale at the till between
  // two clicks cannot push an invoice off both pages (Codex P2)
  const load = async (page = 0) => {
    const seq = ++loadSeq, keep = page && R ? R : null;
    if (!keep) marks = [""];
    const current = () => seq === loadSeq && reportBox.isConnected;
    // a clock that cannot be read is refused the way the settle field refuses it, never replaced by 00:00 or 23:59:
    // the list and its totals must describe the window that is on the screen, not another one (owner 05/12)
    if (!keep) {
      const badClock = ["#iFh", "#iTh"].filter((id) => {
        const el = $(id); tmSettle(el); return Boolean(el.value.trim()) && !tmOf(el);
      });
      if (badClock.length) return toast(TM_BAD, true);
    }
    const f = isoDmy($("#iF")) && `${isoDmy($("#iF"))}T${tmOf($("#iFh")) || "00:00"}`;
    const t = isoDmy($("#iT")) && `${isoDmy($("#iT"))}T${tmOf($("#iTh")) || "23:59"}`;
    if (!f || !t) return toast("اختر الفترة", true);
    $("#iBox").innerHTML = `<p class="muted">جارٍ التحميل…</p>`; $("#iDetail").innerHTML = ""; sel.clear(); open = null;
    // another page repeats the question that was answered, not the controls as they stand now
    const qs = keep ? new URLSearchParams(keep.base)
      : new URLSearchParams({ from: f, to: t, types: [...types].join(","), q: $("#iQ").value.trim(), item: item?.id || "", user: $("#iUser").value, lines: "1" });
    const base = new URLSearchParams(qs);       // the same question, for the other pages and for an export
    if (keep) { qs.set("after", marks[page]); qs.set("totals", "0"); qs.set("until", keep.as_of); }
    const asked = keep ? keep.asked : { f, t, q: $("#iQ").value.trim(), user: $("#iUser").value, types: types.size, item: item ? item.id : "" };
    let result;
    try { result = await api(`/api/reports/invoices?${qs}`); }
    catch (er) { if (current()) { reportBox.innerHTML = ""; toast(er.message, true); } return; }
    if (!current()) return;
    R = result;
    if (keep) { R.totals = keep.totals; R.as_of = keep.as_of; }
    R.page = page;
    if (R.next_after) marks[page + 1] = R.next_after;
    R.base = base;
    R.asked = asked;               // the E-Stock side follows the request that was answered, not the live controls (Codex P2)
    if ($("#iUser").options.length === 1) $("#iUser").insertAdjacentHTML("beforeend", R.sellers.map((u) => `<option value="${esc(u.id)}">${esc(u.name)}</option>`).join(""));
    draw();
  };
  const sub = () => `${dayDmy(R.from)} ${hhmm(R.from)} ${isoDir("←")} ${dayDmy(R.to)} ${hhmm(R.to)}`;
  // a file or a printout of a capped list says so, as the screen does (#324 R22)
  const paged = () => R.truncated || R.page > 0;
  const pageText = () => `الفواتير ${R.offset + 1} إلى ${R.offset + R.rows.length} من ${R.total_rows}`;
  const subOut = () => sub() + (paged() ? ` — ${pageText()} — الإجماليات لكل الفترة` : "");
  // every match of the period, page by page in the server's stable order; the totals came with the first answer (#461)
  // The file is its own fresh answer: totals and rows asked together, each page strictly after the last invoice
  // of the one before and nothing newer than the first answer. A void or a return at the till while the pages
  // are read would leave rows that no longer add up to the totals: that is detected and the whole read is
  // done again, so the file never carries a total its rows do not make (Codex P2).
  const allRows = async () => {
    if (!paged()) return { rows: R.rows, totals: R.totals };
    for (let attempt = 0; attempt < 3; attempt++) {
      const rows = []; let first = null;
      for (let after = "", more = true; more;) {
        const qs = new URLSearchParams(R.base);
        if (first) { qs.set("totals", "0"); qs.set("until", first.as_of); qs.set("after", after); }
        const page = await api(`/api/reports/invoices?${qs}`);
        first = first || page;
        rows.push(...page.rows);
        after = page.next_after; more = Boolean(after);
      }
      const done = rows.filter((r) => r.status === "completed"), T = first.totals;
      const sum = (k) => done.reduce((a, r) => a + r[k], 0);
      if (rows.length === T.n && ["total", "returned_total", "net", "paid_cash", "paid_card", "paid_transfer", "on_credit"].every((k) => sum(k) === T[k])
        && (!R.show_cost || done.reduce((a, r) => a + (r.unknown_cost ? 1 : 0), 0) === T.unknown_cost_n)) return { rows, totals: T };
    }
    throw new Error("الفواتير بتتغير دلوقتي على الكاشير؛ جرّب التصدير تاني بعد لحظة");
  };
  const cls = (r) => (r.status === "voided" ? "inv-void" : r.status === "draft" ? "inv-draft" : r.returned_total ? "inv-ret" : r.discount_total ? "inv-disc" : "");
  const draw = () => {
    const T = R.totals, cost = R.show_cost;
    $("#iBox").innerHTML = `<div class="row between"><h2><span>فواتير البيع</span> <span class="muted">${esc(sub())}</span></h2>
      <span class="row noprint"><button class="btn small secondary" id="iXl">⬇ Excel</button><button class="btn small secondary" data-pr="short">🖨 مختصر</button>
        <button class="btn small secondary" data-pr="full">🖨 كامل بالأصناف</button><button class="btn small secondary" data-pr="sel" disabled>🖨 المحدد</button>
        ${can("items.write") ? `<button class="btn small secondary" id="iShort" disabled>📝 أضف أصناف الفواتير المحددة إلى النواقص</button>` : ""}</span></div>
      ${paged() ? `<p class="row noprint"><span class="badge b-info">${pageText()} — <span>الإجماليات لكل فواتير الفترة، وملف Excel فيه كل الفواتير</span></span>
        <button class="btn small secondary" id="iPrev" ${R.page ? "" : "disabled"}>السابق</button><button class="btn small secondary" id="iNext" ${R.truncated ? "" : "disabled"}>التالي</button></p>` : ""}
      <div class="totals"><div>الفواتير<b>${T.n}</b><span>${T.returned_n} <span>عليها مرتجع</span> · ${T.discounted_n} <span>عليها خصم</span></span></div><div>قبل الخصم<b>${money(T.subtotal)}</b></div>
        <div>خصم الأصناف<b>${money(T.item_discount)}</b></div><div>خصم العميل (تعاقد)<b>${money(T.customer_discount)}</b></div><div>بعد الخصم<b>${money(T.total)}</b>${T.delivery_fee ? `<span>منها توصيل ${money(T.delivery_fee)}</span>` : ""}</div>
        <div>المرتجع<b>${money(T.returned_total)}</b></div><div class="t-ok">الصافي<b>${money(T.net)}</b></div><div>النقدي<b>${money(T.paid_cash)}</b></div>
        <div>بطاقة<b>${money(T.paid_card)}</b></div><div>تحويل<b>${money(T.paid_transfer)}</b></div><div>آجل<b>${money(T.on_credit)}</b></div>
        ${cost ? `<div>ربح الأصناف<b>${money(T.profit)}</b>${T.unknown_cost_n ? `<span>${T.unknown_cost_n} فاتورة بها صنف بدون تكلفة</span>` : ""}</div>` : ""}</div>
      <p class="legend noprint"><span class="lg inv-ret">عليها مرتجع</span><span class="lg inv-disc">عليها خصم</span><span class="lg inv-void">ملغاة</span><span class="lg inv-draft">معلقة</span> — <span>اضغط على أي فاتورة لعرض أصنافها أسفل الجدول.</span></p>
      <div class="row end" id="iColsBox"></div>
      <div class="tablewrap mt"><table class="inv" id="iTable"><thead><tr><th class="noprint" data-c="sel"><input type="checkbox" id="iAll" aria-label="اختر الكل"></th><th data-c="no">رقم</th><th data-c="time">الوقت</th><th data-c="customer">العميل</th><th data-c="seller">الموظف</th><th data-c="lines">أصناف</th>
        <th data-c="gross">قبل الخصم</th><th data-c="item_disc">خصم الأصناف</th><th data-c="cust_disc">خصم العميل</th><th data-c="total">بعد الخصم</th><th data-c="returns">المرتجع</th><th data-c="net">الصافي</th><th data-c="cash">نقدي</th><th data-c="card">بطاقة</th><th data-c="transfer">تحويل</th><th data-c="credit">آجل</th>${cost ? `<th data-c="profit">الربح</th>` : ""}</tr></thead><tbody>
        ${R.rows.map((r, i) => `<tr class="clickable ${cls(r)}" data-i="${i}"><td class="noprint"><input type="checkbox" data-s="${i}" aria-label="اختر"></td>
          <td><b>${r.sale_no ?? "—"}</b>${r.kind === "delivery" ? ` <span class="badge b-info" title="توصيل">${PREFS.emoji === "on" ? "توصيل 🛵" : "🛵"}</span>` : ""}${r.contract ? ` <span class="chip" title="تعاقد">🤝 ${esc(r.contract)}</span>` : ""}${r.status === "voided" ? ` <span class="badge b-err">ملغاة</span>` : r.status === "draft" ? ` <span class="badge b-warn">معلقة</span>` : ""}</td>
          <td>${esc(dayDmy(r.completed_at || r.created_at))} ${hhmm(r.completed_at || r.created_at)}</td><td>${esc(r.customer || "—")}</td><td>${esc(r.seller || "")}</td><td>${r.lines}</td>
          <td class="num">${money(r.subtotal)}</td><td class="num">${r.item_discount ? money(r.item_discount) : ""}</td><td class="num">${r.customer_discount ? money(r.customer_discount) : ""}</td>
          <td class="num"><b>${money(r.total)}</b></td><td class="num">${r.returned_total ? money(r.returned_total) : ""}</td><td class="num"><b>${money(r.net)}</b></td>
          <td class="num">${r.paid_cash ? money(r.paid_cash) : ""}</td><td class="num">${r.paid_card ? money(r.paid_card) : ""}</td><td class="num">${r.paid_transfer ? money(r.paid_transfer) : ""}</td><td class="num">${r.on_credit ? money(r.on_credit) : ""}</td>
          ${cost ? `<td class="num">${r.status === "completed" ? `${money(r.profit)}${r.unknown_cost ? " ⚠" : ""}` : ""}</td>` : ""}</tr>`).join("") || `<tr><td colspan="17" class="muted">لا توجد فواتير بهذه التصفية</td></tr>`}</tbody>
        ${R.rows.length ? `<tfoot><tr><td class="noprint"></td><td colspan="5"><b>الإجمالي (${T.n})</b></td><td class="num">${money(T.subtotal)}</td><td class="num">${money(T.item_discount)}</td><td class="num">${money(T.customer_discount)}</td>
          <td class="num"><b>${money(T.total)}</b></td><td class="num">${money(T.returned_total)}</td><td class="num"><b>${money(T.net)}</b></td><td class="num">${money(T.paid_cash)}</td><td class="num">${money(T.paid_card)}</td>
          <td class="num">${money(T.paid_transfer)}</td><td class="num">${money(T.on_credit)}</td>${cost ? `<td class="num"><b>${money(T.profit)}</b></td>` : ""}</tr></tfoot>` : ""}</table></div>
      <p class="muted"><span>الفواتير الملغاة والمعلقة غير داخلة في الإجماليات. الصافي = بعد الخصم ناقص المرتجع.</span> ${cost ? "<span>الربح = صافي الأصناف التي بقيت مع العميل ناقص تكلفتها (دون رسوم التوصيل).</span>" : ""} <span>المرتجع هنا هو ما أُرجع من فواتير هذه الفترة؛ أما تقرير المرتجعات في تقارير المالك فيعرض كل مرتجع بتاريخ إرجاعه.</span></p>`;
    const selUi = () => { document.querySelectorAll("[data-pr=sel], #iShort").forEach((b) => { b.disabled = !sel.size; }); };
    $("#iColsBox").innerHTML = colTools($("#iTable"), "invoices"); wireCols($("#iColsBox"), $("#iTable"), "invoices"); applyCols($("#iTable"), "invoices");
    $("#iBox").querySelectorAll("tr.clickable").forEach((tr) => tr.addEventListener("click", (e) => {
      if (e.target.matches("input")) return;
      $("#iBox").querySelectorAll("tr.open").forEach((x) => x.classList.remove("open")); tr.classList.add("open");
      detail(R.rows[+tr.dataset.i]);
    }));
    $("#iBox").querySelectorAll("[data-s]").forEach((cb) => cb.addEventListener("change", () => { cb.checked ? sel.add(+cb.dataset.s) : sel.delete(+cb.dataset.s); selUi(); }));
    $("#iAll")?.addEventListener("change", (e) => { $("#iBox").querySelectorAll("[data-s]").forEach((cb) => { cb.checked = e.target.checked; cb.checked ? sel.add(+cb.dataset.s) : sel.delete(+cb.dataset.s); }); selUi(); });
    $("#iXl").addEventListener("click", async (e) => {
      const asked = R;
      try {
        const all = await withBusy(e.currentTarget, allRows);
        if (all && asked === R) exportXlsx("فواتير البيع", sub(), sheets(all.rows, all.totals));
      } catch (er) { toast(er.message, true); }
    });
    $("#iPrev")?.addEventListener("click", () => load(R.page - 1));
    $("#iNext")?.addEventListener("click", () => load(R.page + 1));
    // E-Stock has no payment types or sellers here: with those filters on, its rows would not answer the question
    // E-Stock counts whole days: part of a day would add sales outside the window. The program total is the
    // whole period's, whatever page is listed (#461)
    const A = R.asked, fullDays = A.f.slice(11) === "00:00" && A.t.slice(11) === "23:59";
    if (!A.types && !A.user && fullDays) {
      estockSalesBelow($("#iBox"), A.f.slice(0, 10), A.t.slice(0, 10), A.q,
        A.item ? null : T.total, A.item).catch(() => {});
    } else { ES_SEQ++; document.querySelector("#esBelow")?.remove(); }   // a pending answer is dropped too (Codex P2)
    $("#iBox").querySelectorAll("[data-pr]").forEach((b) => b.addEventListener("click", () => printInv(b.dataset.pr)));
    $("#iShort")?.addEventListener("click", async () => {
      const ids = [...new Set([...sel].flatMap((i) => (R.rows[i].items || []).map((x) => x.item_id)))];
      if (!ids.length || !confirmInline($("#iShort"))) return;
      let n = 0;
      for (const id of ids) { try { await api(`/api/items/${id}/shortage`, { method: "POST", body: { on: true } }); n++; } catch { /* keep going */ } }
      toast(`✓ سُجِّل ${n} صنف ناقص`);
    });
  };
  const detail = (r) => {
    open = r;
    $("#iDetail").innerHTML = `<section class="panel" id="iDet"><div class="row between"><h2>فاتورة ${r.sale_no ?? "معلقة"} — ${esc(r.customer || "بدون عميل")}</h2>
      <span class="row noprint">${r.status !== "draft" ? `<a class="btn small secondary" href="#/sales/${esc(r.id)}">افتح الفاتورة</a>` : ""}<button class="btn small secondary" id="iDetClose">✕ إغلاق</button></span></div>
      <p class="muted">${esc(dayDmy(r.completed_at || r.created_at))} ${hhmm(r.completed_at || r.created_at)} · ${esc(r.seller || "")}${r.void_reason ? ` · سبب الإلغاء: ${esc(r.void_reason)}` : ""}</p>
      <div class="tablewrap"><table><thead><tr><th>الصنف</th><th>الكمية</th><th>المُرتجع منها</th><th>سعر الجمهور</th><th>قبل الخصم</th><th>الخصم</th><th>بعد الخصم</th>${can("items.write") ? `<th class="noprint"></th>` : ""}</tr></thead><tbody>
      ${(r.items || []).map((x) => `<tr><td>${itemHtml(x)}</td><td>${esc(fmtStock(x.qty, x))}</td><td>${x.returned ? esc(fmtStock(x.returned, x)) : ""}</td>
        <td>${(x.official_prices || []).map((p) => `${salePriceQty(p, { pack_unit: x.pack_unit_name, base_unit: x.base_unit_name })} × ${money(p.price)}`).join("<br>")}</td>
        <td class="num">${money(x.gross)}</td>
        <td>${money(x.gross - x.net)}${x.invoice_share ? `<div class="muted small">من خصم الفاتورة: ${money(x.invoice_share)}</div>` : ""}</td><td class="num"><b>${money(x.net)}</b></td>
        ${can("items.write") ? `<td class="noprint">${x.name_en === "—" ? "" : `<button class="btn small secondary" data-sh="${esc(x.item_id)}">📝 أضف إلى النواقص</button>`}</td>` : ""}</tr>`).join("")}</tbody></table></div></section>`;
    $("#iDetClose").addEventListener("click", () => { $("#iDetail").innerHTML = ""; });
    $("#iDetail").querySelectorAll("[data-sh]").forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/api/items/${b.dataset.sh}/shortage`, { method: "POST", body: { on: true } }); b.disabled = true; b.textContent = "✓ تمت الإضافة"; }
      catch (er) { toast(er.message, true); }
    }));
    $("#iDet").scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const sheets = (all = R.rows, T = R.totals) => {
    const cost = R.show_cost;
    return [{ name: "الفواتير", columns: [N("رقم"), Mo("الوقت"), Tx("الحالة"), Tx("العميل"), Tx("الموظف"), N("أصناف"), M("قبل الخصم"), M("خصم الأصناف"), M("خصم العميل"), M("بعد الخصم"),
        M("المرتجع"), M("الصافي"), M("نقدي"), M("بطاقة"), M("تحويل"), M("آجل"), ...(cost ? [M("الربح")] : [])],
      rows: all.map((r) => [r.sale_no, r.completed_at || r.created_at, r.status === "voided" ? "ملغاة" : r.status === "draft" ? "معلقة" : r.returned_total ? "عليها مرتجع" : "مكتملة",
        r.customer || "", r.seller || "", r.lines, r.subtotal, r.item_discount, r.customer_discount, r.total, r.returned_total, r.net, r.paid_cash, r.paid_card, r.paid_transfer, r.on_credit, ...(cost ? [r.status === "completed" ? r.profit : null] : [])]),
      total: ["الإجمالي", "", "", "", "", null, T.subtotal, T.item_discount, T.customer_discount, T.total, T.returned_total, T.net, T.paid_cash, T.paid_card, T.paid_transfer, T.on_credit, ...(cost ? [T.profit] : [])] },
    { name: "الأصناف", columns: [N("رقم الفاتورة"), Tx("الصنف"), N("الكمية بالوحدة"), N("المُرتجع منها"), M("قبل الخصم"), Tx("الخصم"), M("بعد الخصم")],
      rows: all.flatMap((r) => (r.items || []).map((x) => [r.sale_no, x.name_en || x.name_ar, x.qty, x.returned, x.gross, x.discount_bp ? `${pct(x.discount_bp)}%` : "", x.net])) }];
  };
  const printInv = (mode) => {
    const rows = mode === "sel" ? [...sel].sort((a, b) => a - b).map((i) => R.rows[i]) : R.rows;
    const box = document.createElement("div");
    if (mode === "full") {
      box.innerHTML = rows.map((r) => `<section class="inv-print"><h3>فاتورة ${r.sale_no ?? "معلقة"} — ${esc(dayDmy(r.completed_at || r.created_at))} ${hhmm(r.completed_at || r.created_at)} — ${esc(r.customer || "بدون عميل")} — ${esc(r.seller || "")}</h3>
        <table><thead><tr><th>الصنف</th><th>الكمية</th><th>المُرتجع</th><th>بعد الخصم</th></tr></thead><tbody>${(r.items || []).map((x) => `<tr><td>${bidi(upperEn(x.name_en || x.name_ar))}</td><td>${esc(fmtStock(x.qty, x))}</td><td>${x.returned ? esc(fmtStock(x.returned, x)) : ""}</td><td class="num">${money(x.net)}</td></tr>`).join("")}</tbody>
        <tfoot><tr><td colspan="3">الإجمالي${r.returned_total ? ` · مرتجع ${money(r.returned_total)} · الصافي ${money(r.net)}` : ""}</td><td class="num"><b>${money(r.total)}</b></td></tr></tfoot></table></section>`).join("");
    } else {
      const copy = $("#iBox").cloneNode(true);
      if (mode === "sel") { const keep = new Set([...sel].map(String)); copy.querySelectorAll("tbody tr[data-i]").forEach((tr) => { if (!keep.has(tr.dataset.i)) tr.remove(); }); copy.querySelector("tfoot")?.remove(); copy.querySelector(".totals")?.remove(); copy.querySelector("#esBelow")?.remove(); }
      box.append(copy);
    }
    printPreview(box, mode === "full" ? "فواتير البيع بالأصناف" : mode === "sel" ? "الفواتير المحددة" : "فواتير البيع", subOut());
  };
  document.querySelectorAll("[data-ip]").forEach((b) => b.addEventListener("click", () => {
    const [, a, z] = periodPresets()[b.dataset.ip];
    document.querySelectorAll("[data-ip]").forEach((x) => x.classList.toggle("on", x === b));
    setDmy($("#iF"), isoDay(a)); setDmy($("#iT"), isoDay(z));
    $("#iFh").value = "00:00"; $("#iTh").value = "23:59"; tmSettle($("#iFh")); tmSettle($("#iTh")); load();
  }));
  ["#iF", "#iT", "#iFh", "#iTh"].forEach((k) => $(k).addEventListener("change", () => document.querySelectorAll("[data-ip]").forEach((x) => x.classList.remove("on"))));
  document.querySelectorAll("[data-it]").forEach((b) => b.addEventListener("click", () => {
    const k = b.dataset.it, solo = ["voided", "draft"];
    if (types.has(k)) types.delete(k);
    else { if (solo.includes(k)) types.clear(); else solo.forEach((x) => types.delete(x)); types.add(k); }
    document.querySelectorAll("[data-it]").forEach((x) => { const on = types.has(x.dataset.it); x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
    load();
  }));
  $("#iGo").addEventListener("click", () => load());
  $("#iQ").addEventListener("keydown", (e) => { if (e.key === "Enter") load(); });
  $("#iUser").addEventListener("change", () => load());
  let tm;
  $("#iItem").addEventListener("input", (e) => { clearTimeout(tm); tm = setTimeout(async () => {
    const v = e.target.value.trim(); if (v.length < 2) { $("#iItemRes").innerHTML = ""; return; }
    const r = (await findItems(v, 8)).items;
    $("#iItemRes").innerHTML = r.map((x, i) => `<button type="button" class="btn small secondary" data-ii="${i}">${itemHtml(x)}</button>`).join("") || `<p class="muted">لا توجد نتائج</p>`;
    $("#iItemRes").querySelectorAll("[data-ii]").forEach((b) => b.addEventListener("click", () => {
      item = r[+b.dataset.ii]; $("#iItemRes").innerHTML = ""; $("#iItem").value = "";
      $("#iItemChip").innerHTML = `<span class="chip"><span>تحتوي على:</span> ${itemHtml(item)} <button type="button" class="x" id="iItemX" aria-label="إزالة">✕</button></span>`;
      $("#iItemX").addEventListener("click", () => { item = null; $("#iItemChip").innerHTML = ""; load(); });
      load();
    }));
  }, 250); });
  load();
}

async function viewSalesSimple() {
  const all = ME.permissions.includes("sales.totals");
  app.innerHTML = `
  <section class="panel"><h1>فواتير البيع</h1>
    ${all ? rangeBar("sRange", "today") : `<div class="row"><label class="f">اليوم${dmyField('id="sDay"', localDay(), { readonly: true, calendar: false })}</label></div>`}
    <div class="row"><label class="f">أو رقم الفاتورة<input id="sNo" inputmode="numeric" placeholder="مثال: 125"></label>
      <button class="btn secondary" id="sGo">عرض</button></div></section>
  <section class="panel" id="sRep"><div class="row between"><h2 id="sTitle"></h2>${reportTools("sales-list")}</div>
    <div class="tablewrap"><table><thead><tr><th>رقم</th><th>اليوم</th><th>الوقت</th><th>العميل</th><th>الأصناف</th>
    <th>الإجمالي</th><th>نقدي/بطاقة/تحويل/آجل</th><th>مرتجع</th><th>الحالة</th></tr></thead><tbody id="sBody"></tbody></table></div><p id="sSum"></p></section>`;
  let rows = [], askedQ = null;                      // the question the rows answer: the title is built from it, not stored
  const subOf = (q) => (q.no ? `فاتورة رقم ${q.no}` : all ? rangeText(q.f, q.t) : `اليوم ${dmy(localDay())}`);
  // the day line on the paper and in the Excel file is the day the rows were asked for, not the day the
  // button was pressed: a list left open past midnight printed yesterday's invoices under today's date (P2)
  const docSub = (q) => (q.no ? `فاتورة رقم ${q.no}` : all ? rangeText(q.f, q.t) : `اليوم ${dmy(q.day || localDay())}`);
  const load = async (f, t) => {
    const no = $("#sNo").value.trim();
    const day = localDay();                          // the day this answer belongs to, kept with the answer
    rows = await api(`/api/sales?${no ? `no=${encodeURIComponent(no)}` : all ? `from=${f}&to=${t}` : `day=${day}`}`);
    askedQ = { no, f, t, day };
    $("#sTitle").innerHTML = no || !all ? esc(subOf(askedQ)) : subSpan(f, t);
    $("#sBody").innerHTML = rows.map((r) => `<tr class="clickable" data-id="${r.id}"><td><b>${r.sale_no ?? ""}</b></td>
      <td>${esc(dayDmy(r.completed_at))}</td><td>${hhmm(r.completed_at)}</td><td>${esc(r.customer || "—")}</td><td>${r.lines}</td><td><b>${money(r.total)}</b></td>
      <td>${money(r.paid_cash)} / ${money(r.paid_card)} / ${money(r.paid_transfer || 0)} / ${money(r.on_credit)}</td><td>${r.returned_total ? money(r.returned_total) : ""}</td>
      <td>${r.status === "voided" ? `<span class="badge b-err">ملغاة</span>` : SALE_ST[r.status]}</td></tr>`).join("")
      || `<tr><td colspan="9" class="muted">لا توجد فواتير</td></tr>`;
    const ok = rows.filter((r) => r.status !== "voided");
    const tot = ok.reduce((a, r) => a + r.total, 0), ret = ok.reduce((a, r) => a + (r.returned_total || 0), 0);
    $("#sSum").innerHTML = rows.length ? `<b>${ok.length} فاتورة — ${money(tot)} ج${ret ? ` · مرتجع ${money(ret)} · الصافي ${money(tot - ret)} ج` : ""}</b>` : "";
    $("#sBody").querySelectorAll("tr.clickable").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/sales/${tr.dataset.id}`; }));
  };
  wireTools("sales-list", () => ({ title: "فواتير البيع", subtitle: askedQ ? docSub(askedQ) : "", el: $("#sRep"), sheets: [
    { name: "الفواتير", columns: [N("رقم"), Mo("الوقت"), Tx("العميل"), N("الأصناف"), M("الإجمالي"), M("نقدي"), M("بطاقة"), M("تحويل"), M("آجل"), M("مرتجع"), Tx("الحالة")],
      rows: rows.map((r) => [r.sale_no, r.completed_at, r.customer || "", r.lines, r.total, r.paid_cash, r.paid_card, r.paid_transfer || 0, r.on_credit, r.returned_total || 0, r.status === "voided" ? "ملغاة" : "مكتملة"]) }] }));
  if (all) {
    const get = wireRange("sRange", (f, t) => { $("#sNo").value = ""; load(f, t).catch((e) => toast(e.message, true)); });
    $("#sGo").addEventListener("click", () => load(...get()).catch((e) => toast(e.message, true)));
  } else {
    $("#sGo").addEventListener("click", () => load().catch((e) => toast(e.message, true)));
    load();
  }
}

// #487: mixed receipts default to the original tender allocation.
function refundDefault(s, exchange = false) {
  const tenders = [s.paid_cash, s.paid_card, s.paid_transfer, s.on_credit].filter((n) => n > 0).length;
  const cards = (s.payments || []).filter((p) => p.method === "card").map((p) => p.channel);
  const wallets = (s.payments || []).filter((p) => p.method === "transfer").map((p) => p.channel_id);
  if (tenders > 1 || new Set(cards).size > 1 || new Set(wallets).size > 1 ||
      (exchange && (s.paid_card || s.paid_transfer))) return "original";
  if (s.on_credit > 0 && !s.paid_cash && s.customer_id) return "credit";
  if (s.paid_card > 0 && !s.paid_cash && !s.on_credit && !s.paid_transfer) return "card";
  if (s.paid_transfer > 0 && !s.paid_cash && !s.on_credit && !s.paid_card) return "transfer";
  return "cash";
}

// #142 (owner, 11/11): cash goes back only for money the sale actually brought in (cash, card or transfer; a
// courier's cash once handed in) minus earlier cash or card refunds; the credit part goes back to the account.
// A wrong choice is shown disabled with the reason; every other choice stays available.
function cashRefundRoom(s) {
  const cashIn = s.kind === "delivery" && s.delivery?.status !== "settled" ? 0 : (s.paid_cash || 0);
  const back = (s.returns || []).filter((r) => ["cash", "card", "transfer"].includes(r.refund_method))
    .reduce((t, r) => t + (r.total || 0), 0);
  return Math.max(0, cashIn + (s.paid_card || 0) + (s.paid_transfer || 0) - back);
}

function refundOptions(s, includeWallet = false, exchange = false) {
  const room = cashRefundRoom(s), left = (s.total || 0) + (s.rounding || 0) - (s.returned_total || 0);
  const cash = !room ? "نقدًا من الخزينة — غير متاح: الفاتورة آجل" : room < left ? `نقدًا من الخزينة (حتى ${money(room)} ج)` : "نقدًا من الخزينة";
  const want = refundDefault(s, exchange);
  const opts = [["cash", cash, !room], ...(want === "original" ? [["original", "حسب وسائل الدفع الأصلية", false]] : []),
    ...(s.paid_card && !exchange ? [["card", "بطاقة", false]] : []),
    ...(includeWallet && s.paid_transfer ? [["transfer", "رجّع للمحفظة الأصلية", false]] : []),
    ...(s.customer_id ? [["credit", "على حساب العميل", false]] : [])];
  const ok = opts.filter((o) => !o[2]);
  const pick = ok.some((o) => o[0] === want) ? want : (ok[0] || opts[0])[0];
  return opts.map(([v, t, off]) => ({ value: v, label: t, disabled: off, selected: v === pick }));
}

const REFUND_METHOD_LABELS = { cash: "نقدي", card: "بطاقة", credit: "على الحساب", transfer: "المحفظة الأصلية" };
// Part 2 of simple returns (owner 04/12/2026): the money goes back the way it was paid, with no list; the list
// appears only when the sale was paid more than one way, and only with the ways that really have room. A wrong
// choice is never shown, not even disabled: when nothing can go back, one plain sentence says why instead.
function refundRow(s, wallets) {
  const plan = s.refund_plan;
  if (!plan) return "";                                   // a server from before this change: no row, no guessing
  if (plan.mode === "none" || plan.mode === "blocked") return `<p class="muted mt" id="rWhy">${esc(plan.note)}</p>`;
  const how = plan.mode === "single" ? `<p class="mt" id="rHow">${plan.note ? esc(plan.note) : `الفلوس ترجع ${esc(plan.label)}`}</p>`
    : `<label class="f">طريقة الاسترداد<select id="rMethod">${(plan.options || []).map((o) =>
        `<option value="${esc(o.value)}" ${o.value === (plan.selected || "original") ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select></label>`;
  const needsWallet = plan.mode === "mixed" || (plan.method === "transfer" && !plan.channel_id);
  const wallet = needsWallet && wallets.length ? `<label id="rWalletChoice" class="f" ${plan.mode === "mixed" ? "hidden" : ""}>المحفظة الأصلية<select id="rWallet">
        ${wallets.map(([id, name]) => `<option value="${esc(id || "")}">${esc(name || "تحويل من غير قناة مسجلة")}</option>`).join("")}
      </select><small class="muted">الرد في حدود التحويل المؤكد وصوله</small></label>` : "";
  return `${plan.mode === "single" ? how : ""}<div class="row mt" id="rRow">${plan.mode === "mixed" ? how : ""}${wallet}
      <label class="f grow">سبب المرتجع<input id="rReason" lang="ar" placeholder="مثال: العميل غيّر رأيه"></label>
      <button class="btn" id="rGo">تسجيل المرتجع</button></div>`;
}

// The one confirmation screen before saving (owner 04/12/2026): the items going back to stock and where the
// money goes, from the server's own figures (a preview that writes nothing). Confirm -> save, back -> nothing.
function confirmReturnScreen(s, lines, q) {
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.id = "rConfirm";
    const byId = new Map((s.lines || []).map((l) => [l.id, l]));
    const items = Object.entries(lines).map(([lid, qty]) => {
      const l = byId.get(lid);
      const qtyText = l ? fmtStock(qty, { pack_size: l.item.pack_size, base_unit_name: l.item.base_unit }) : `${qty}`;
      return `<tr><td>${bidi(upperEn(l?.item?.name || ""))}</td><td class="num">${esc(qtyText)}</td></tr>`;
    }).join("");
    const where = (q.payments || []).length ? refundParts(q.payments) : `${money(q.refund)} ج`;
    d.innerHTML = `<form method="dialog"><h2>تأكيد المرتجع</h2>
      <h3>الأصناف اللي راجعة المخزون</h3><table><tbody>${items}</tbody></table>
      <h3 class="mt">الفلوس رايحة فين</h3><p id="rcWhere">${esc(where)}</p>
      <p><b>إجمالي المرتجع ${money(q.refund)} ج</b></p>
      ${q.change_back ? `<p id="rcChange">+ رجّع له نقدي ${money(q.change_back)} ج باقي كان سايبه رصيد</p>` : ""}
      <div class="row mt"><button class="btn big" value="ok">تأكيد وحفظ</button>
        <button class="btn secondary" value="back">رجوع</button></div></form>`;
    document.body.append(d);
    d.addEventListener("close", () => { const ok = d.returnValue === "ok"; d.remove(); resolve(ok); }, { once: true });
    d.showModal();
  });
}
// what the cashier confirmed, without the preview's temporary return ids: the same body on a retry keeps the same
// Idempotency-Key, so a save whose answer was lost is replayed, never posted twice (Codex P1 on #601)
function moneyParts4Save(parts) {
  return (parts || []).map((p) => ({ method: p.method, channel_id: p.channel_id || null, amount: p.amount }));
}
function refundParts(parts) {
  return parts.map((p) => `${REFUND_METHOD_LABELS[p.method]}${p.channel ? ` · ${p.channel}` : ""} ${money(p.amount)} ج`).join("، ");
}

// ------------------------------------------------------------------ return + replacement in one operation (part 3 item 6a)
// Search the invoice by its number, an item code / barcode, or the customer's phone or name; type the quantities
// coming back; add the replacement items; the three totals (returned, new, net) come from the server before saving.
// Only the net is paid or given back. The returned goods go back to stock as a sale return, never a purchase.
// after an exchange: a receipt the printer did not take (or browser printing) prints in the page, as at checkout
function exchangeDevices(r) {
  const dv = (r && r.devices) || {};
  offerReceiptPage(r.sale_id, dv);
  if (dv.message) toast(dv.message, dv.receipt === "failed");
  return dv.receipt || "none";
}
async function viewExchange() {
  app.innerHTML = `<section class="panel"><h1>مرتجع واستبدال</h1>
    <form class="row" id="exF"><input name="q" class="grow" placeholder="رقم الفاتورة أو كود الصنف أو الباركود أو تليفون العميل أو اسمه" autofocus><button class="btn small">ابحث</button></form>
    <div id="exList" class="mt"></div></section><div id="exSale"></div>`;
  let sale = null, draft = null, findings = [];
  CHANNELS = CHANNELS || (await api("/api/payment-channels")).channels.filter((c) => c.is_active);   // card devices (Codex P2 on #396)
  const H = (t) => `<span class="muted small">${t}</span>`;
  const totals = async () => {
    const lines = {};
    document.querySelectorAll("[data-xr]").forEach((i) => { const v = typedWhole(i.value); if (Number(v) > 0) lines[i.dataset.xr] = v; });
    const box = $("#exTot");
    if (!box) return null;
    if (!Object.keys(lines).length || !draft) { box.innerHTML = H("اكتب كمية المرتجع، وأضف صنف الاستبدال"); return null; }
    try {
      const t = await api(`/api/sales/${sale.id}/exchange`, { method: "POST", body: { preview: true, lines, new_sale_id: draft.id, draft_version: draft.version, refund_method: $("#exRm").value } });
      box.innerHTML = `<div class="totals"><div>قيمة المرتجع<b>${money(t.returned)}</b></div><div>فاتورة الاستبدال<b>${money(t.new_total)}</b></div>
        <div class="${t.net >= 0 ? "" : "t-ok"}">${t.net >= 0 ? "العميل يدفع" : "يرجع للعميل"}<b>${money(Math.abs(t.net))}</b></div></div>
        ${t.refund_due?.length ? `<p>${esc(refundParts(t.refund_due))}</p>` : ""}`;
      return { lines, t };
    } catch (e) { box.innerHTML = `<p class="badge b-err">${esc(e.message)}</p>`; return null; }
  };
  const drawDraft = () => {
    // the replacement changed: decisions typed for the old findings never carry over (Codex P1 on #396)
    findings = []; if ($("#exSafe")) $("#exSafe").innerHTML = "";
    regAlertFresh(draft);            // a regulated replacement item warns the moment it is added, as on the sale screen
    $("#exNew").innerHTML = draft && draft.lines.length ? `<table><tbody>${draft.lines.map((l) => `<tr><td>${bidi(upperEn(l.item.name))}</td><td>${l.qty_base}</td><td class="num">${money(l.net)}</td>
      <td><button class="btn small secondary" data-xdel="${esc(l.id)}">✕</button></td></tr>`).join("")}</tbody></table>` : H("مفيش أصناف استبدال لسه");
    $("#exNew").querySelectorAll("[data-xdel]").forEach((b) => b.addEventListener("click", async () => {
      try { draft = await api(`/api/sales/${draft.id}/lines/${b.dataset.xdel}`, { method: "DELETE" }); drawDraft(); totals(); } catch (e) { toast(e.message, true); }
    }));
  };
  const open = async (id) => {
    sale = (await api(`/api/returns/find?q=${encodeURIComponent($("#exF").q.value)}`)).sales.find((x) => x.id === id);
    const full = await api(`/api/sales/${id}`);
    $("#exSale").innerHTML = `<section class="panel"><div class="row between"><h2>فاتورة ${sale.sale_no} — ${esc(sale.customer || "بدون عميل")}</h2>
      ${sale.in_window ? `<span class="badge b-ok">في مدة المرتجع (المدة: ${sale.window_days})</span>` : `<span class="badge b-warn">⚠ بعد مدة المرتجع (${sale.age_days} يوم) — محتاج موافقة</span>`}</div>
      <table><thead><tr><th>الصنف</th><th>الكود</th><th>اتباع</th><th>اترجع قبل كده</th><th>متاح للمرتجع</th><th>الصافي بعد الخصم</th><th>كمية المرتجع</th></tr></thead><tbody>
      ${sale.lines.map((l) => `<tr><td>${bidi(upperEn(l.name))}</td><td>${esc(l.code || "")}</td><td>${l.sold}</td><td>${l.returned}</td><td>${l.returnable}</td><td class="num">${money(l.net)}</td>
        <td>${l.returnable ? `<input class="narrow" type="number" min="0" max="${l.returnable}" step="1" inputmode="numeric" data-xr="${esc(l.id)}">` : H("اترجع كله")}</td></tr>`).join("")}</tbody></table>
      <div class="row mt"><label class="f">المرتجع يرجع<select id="exRm">${refundOptions(full, false, true).map((o) => `<option value="${o.value}" ${o.selected ? "selected" : ""} ${o.disabled ? "disabled" : ""}>${esc(o.label)}</option>`).join("")}</select></label>
        <label class="f grow">السبب<input id="exWhy" placeholder="مثال: العميل غيّر الصنف"></label></div>
      <h3 class="mt">أصناف الاستبدال</h3><form class="row" id="exAdd"><input name="q" class="grow" placeholder="امسح الباركود أو اكتب الصنف"><input name="n" class="narrow" type="number" min="1" step="1" value="1"><button class="btn small secondary">ضيف</button></form>
      <div id="exNew" class="mt"></div><div id="exTot" class="mt"></div><div id="exSafe" class="mt"></div>
      <div class="row mt"><label class="f">الفرق يتدفع<select id="exPm"><option value="cash">نقدي</option><option value="card">بطاقة</option><option value="transfer">تحويل</option>${sale.customer_id ? `<option value="credit">على حساب العميل</option>` : ""}</select></label>
        <label class="f" id="exChW" hidden>وسيلة الدفع<select id="exCh"></select></label>
        <button class="btn big" id="exGo">سجّل المرتجع والاستبدال</button></div></section>`;
    $("#exPm").addEventListener("change", () => {
      const channels = CHANNELS.filter((c) => c.kind === $("#exPm").value);
      $("#exCh").innerHTML = channels.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
      $("#exChW").hidden = !channels.length;
    });
    draft = null; drawDraft(); totals();
    // safety findings of the replacement items: shown here, decided here, sent with the exchange (Codex P2 on #396)
    const showFindings = (fs) => {
      findings = fs || [];
      $("#exSafe").innerHTML = findings.length ? `<div class="panel"><h3>فحص السلامة الدوائية</h3>${findings.map((f, i) => `<div class="mt"><b>${esc(f.message || f.title || "")}</b>
        ${f.requires === "forbid" ? `<p class="badge b-err">⛔ ممنوع قانونًا: عدّل الفاتورة</p>` : ""}${["override", "block", "acknowledge", "confirm"].includes(f.requires) ? `<input data-xdec="${i}" placeholder="${f.requires === "confirm" ? esc(f.ask || "اكتب بيانات الروشتة") : f.requires === "acknowledge" ? "ملاحظة (اختياري) ثم تأكيد" : "اكتب سبب الاستمرار (يُسجَّل باسمك)"}">` : ""}</div>`).join("")}</div>` : "";
    };
    const decisions = () => {
      const d = {};
      document.querySelectorAll("[data-xdec]").forEach((inp) => {
        const f = findings[+inp.dataset.xdec];
        if (!f) return;
        if (f.requires === "acknowledge") d[inp.dataset.xdec] = inp.value || "تمت المراجعة";
        else if (inp.value.trim()) d[inp.dataset.xdec] = inp.value.trim();
      });
      return d;
    };
    document.querySelectorAll("[data-xr]").forEach((i) => i.addEventListener("input", () => totals()));
    $("#exRm").addEventListener("change", () => totals());
    $("#exAdd").addEventListener("submit", async (e) => {
      e.preventDefault();
      const q = e.target.q.value.trim(), n = typedWhole(e.target.n.value) || 1;
      if (!q) return;
      try {
        const r = await findItems(q, 1), it = (r.items || r)[0];
        if (!it) { toast("الصنف غير موجود: امسح الباركود مرة أخرى أو ابحث بالاسم", true); return; }
        if (!draft) draft = await api("/api/sales", { method: "POST", body: { customer_id: sale.customer_id || null } });
        draft = await api(`/api/sales/${draft.id}/lines`, { method: "POST", body: { item_id: it.id, units: n, client_ref: newKey() } });
        e.target.q.value = ""; drawDraft(); totals();
      } catch (err) { toast(err.message, true); }
    });
    $("#exGo").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget, got = await totals();
      if (!got) { toast("اكتب كمية المرتجع، وأضف صنف الاستبدال", true); return; }
      await withBusy(btn, async () => {
        try {
          const r = await api(`/api/sales/${sale.id}/exchange`, { method: "POST", body: { lines: got.lines, new_sale_id: draft.id,
            refund_method: $("#exRm").value, pay_method: $("#exPm").value, channel_id: $("#exCh").value || null, reason: $("#exWhy").value, version: draft.version, request_id: (draft.request_id ||= newKey()), safety_decisions: decisions(), expected_new_total: got.t.new_total, expected_refund_due: got.t.refund_due, cost_reason: draft.cost_reason || null, receipt: true } });
          exchangeDevices(r);
          toast(r.net >= 0 ? `✓ اتسجل — العميل يدفع ${money(r.net)} ج` : `✓ اتسجل — يرجع للعميل ${refundParts(r.refund_due || got.t.refund_due || [])}`);
          location.hash = `#/sales/${r.sale_id}`;
        } catch (err) {
          if (err.code === "at_cost_reason") {              // U2-33: down to cost only, with a written reason
            const why = (prompt(`${err.message}\n${(err.details?.lines || []).map((l) => l.name).join("، ")}`, "") || "").trim();
            if (why.length >= 3) { draft.cost_reason = why; setTimeout(() => btn.click(), 0); }
            return;
          }
          toast(err.message, true);
          if (err.code === "safety_unresolved") showFindings(err.details?.findings);
          if (["price_changed", "stale_version"].includes(err.code)) {   // the server repriced it: show the new draft
            try { draft = await api(`/api/sales/${draft.id}`); drawDraft(); totals(); } catch { /* the toast says why */ }
          }
        }
      });
    });
  };
  $("#exF").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await api(`/api/returns/find?q=${encodeURIComponent(e.target.q.value)}`);
      $("#exList").innerHTML = r.sales.length ? `<table><thead><tr><th>الفاتورة</th><th>اليوم</th><th>العميل</th><th>الإجمالي</th><th></th></tr></thead><tbody>
        ${r.sales.map((x) => `<tr class="clickable" data-xs="${esc(x.id)}"><td>${x.sale_no}</td><td>${esc(dayOf(x.completed_at))}</td><td>${esc(x.customer || "")}</td><td class="num">${money(x.total)}</td>
          <td>${x.in_window ? "" : `<span class="badge b-warn">بعد المدة</span>`}</td></tr>`).join("")}</tbody></table>` : H("مفيش فواتير بالبحث ده");
      $("#exList").querySelectorAll("[data-xs]").forEach((tr) => tr.addEventListener("click", () => open(tr.dataset.xs).catch((err) => toast(err.message, true))));
    } catch (err) { toast(err.message, true); }
  });
}

// A delivery invoice saved as cash by mistake, corrected to credit on the customer's account (owner 14/12/2026).
// The box is on the invoice page for who holds the permission; the same action is on the open deliveries row.
function deliveryCreditBox(s) {
  const c = s.payment_correction;
  if (c) return `<p class="muted" id="dcDone">تم تصحيح طريقة الدفع من نقدي إلى آجل على حساب العميل (${money(c.credit_amount)} ج) يوم ${esc(dayDmy(c.created_at))} — ${esc(c.by_name || "")} — السبب: ${esc(c.reason)}</p>`;
  if (!(s.kind === "delivery" && s.status === "completed" && s.customer && s.paid_cash > 0 && !(s.returns || []).length
        && ["out", "delivered", "settled"].includes(s.delivery?.status) && ME.permissions.includes("sales.delivery_to_credit"))) return "";
  return `<div class="panel mt" id="dcBox"><h2>تصحيح طريقة الدفع: من نقدي مع مندوب التوصيل إلى آجل</h2>
    <p>يُستخدم عندما يكون العميل عميل آجل والفاتورة حُفظت نقدي بالخطأ. ما سيحدث عند التأكيد:</p><ul>
      <li>يُضاف ${money(s.paid_cash - (s.rounding || 0))} ج إلى حساب العميل ${esc(s.customer.name || "")}، والفاتورة تبقى برقمها وتاريخها.</li>
      <li>المخزون لا يتغير.</li>
      <li>${s.delivery.status === "settled" ? `المبلغ ${money(s.paid_cash)} ج المسجّل في الخزينة بالخطأ: يخرج من متوقع الخزينة إذا كان الشيفت الذي سُجّل فيه مفتوحًا، وإذا كان مغلقًا تبقى أرقامه كما هي ويُكتب في تقريره أن هذا المبلغ من فرقه.` : "الخزينة لا تتغير، والفاتورة تخرج من «فلوس مع المندوب»."}</li>
      <li>يُسجَّل التصحيح باسمك مع السبب، ويصل إشعار إلى المالك.</li></ul>
    <div class="row"><label class="f grow">السبب (خمسة حروف على الأقل)<input id="dcReason" lang="ar" maxlength="300"></label>
    <button class="btn" id="dcGo">حوّل النقدي إلى آجل</button></div></div>`;
}
async function deliveryToCredit(saleId, reason, after) {
  const send = (confirmOver) => api(`/api/sales/${saleId}/delivery/to-credit`, { method: "POST", body: { reason, confirm_over_limit: confirmOver } });
  try {
    let r;
    try { r = await send(false); }
    catch (er) {
      if (er.code !== "credit_limit_confirm" || !confirm(er.message)) throw er;
      r = await send(true);
    }
    toast(`✓ تم التصحيح: أُضيف ${money(r.credit_amount)} ج إلى حساب العميل`
      + (r.drawer === "reversed" ? ` · خرج ${money(r.cash_amount)} ج من متوقع الخزينة` : r.drawer === "closed_shift" ? " · الشيفت مغلق: أرقامه لم تتغير" : ""), false, 12000);
    await after();
  } catch (er) { toast(er.message, true); }
}

async function viewSale(id) {
  const s = await api(`/api/sales/${id}`);
  const can = (p) => ME?.permissions?.includes(p);
  const wallets = [...new Map(s.payments.filter((p) => p.method === "transfer").map((p) => [p.channel_id, p.channel])).entries()];
  const returns = new Map();
  for (const row of s.returns) {
    const id = row.part_of || row.id;
    if (!returns.has(id)) returns.set(id, { ...row, total: 0, parts: [] });
    const entry = returns.get(id);
    entry.total += row.total;
    entry.parts.push({ method: row.refund_method, channel: row.channel, amount: row.total });
  }
  const returnable = (l) => l.allocations.reduce((t, a) => t + a.qty - (a.returned_qty || 0), 0);
  // owner 04/12 (hub #35): a delivery the courier still has is never returned through the refund list
  const courierOut = s.kind === "delivery" && s.delivery?.status === "out";
  // owner 05/12/2026: only cash the courier still carries holds the return back; an invoice paid in full
  // without cash (InstaPay / card / account) is returned here and the server closes the delivery with it
  const courierPending = s.kind === "delivery" && ["out", "delivered"].includes(s.delivery?.status) && (s.delivery?.cash_due || 0) > 0;
  const fq = (q, l) => fmtStock(q, { pack_size: l.item.pack_size, base_unit_name: l.item.base_unit });
  app.innerHTML = `
  <section class="panel"><div class="row between"><h1>فاتورة بيع ${s.sale_no ?? ""} ${s.status === "voided" ? `<span class="badge b-err">ملغاة</span>` : ""}</h1>
    <div class="row"><button type="button" class="btn secondary" data-print="receipt" data-id="${esc(s.id)}">طباعة</button><a href="#/sales">رجوع للفواتير</a></div></div>

    <div class="totals"><div>الإجمالي<b>${moneyParts(s.subtotal)}</b></div><div>الخصم<b>${money(s.discount_total)}</b></div>
      ${s.delivery_fee ? `<div>رسوم التوصيل<b>${money(s.delivery_fee)}</b></div>` : ""}
      <div>المطلوب<b>${moneyParts(s.total + (s.rounding || 0))}</b>${s.rounding ? `<span>تقريب النقدي ${s.rounding > 0 ? "+" : "−"}${money(Math.abs(s.rounding))} (مش مبيعات)</span>` : ""}</div><div>نقدي<b>${money(s.paid_cash)}</b></div>
      <div>بطاقة<b>${money(s.paid_card)}</b></div>${s.paid_transfer ? `<div>تحويل<b>${money(s.paid_transfer)}</b></div>` : ""}<div>آجل<b>${money(s.on_credit)}</b></div><div>مرتجع<b>${money(s.returned_total)}</b></div>
      <div>العميل<b>${esc(s.customer?.name || "—")}</b></div></div>
    ${s.void_reason ? `<p class="muted">سبب الإلغاء: ${esc(s.void_reason)}</p>` : ""}
    ${deliveryCreditBox(s)}</section>
  ${s.returns.length ? `<section class="panel"><h2>المرتجعات</h2><table><thead><tr><th>اليوم</th><th>المبلغ</th><th>رُدّ</th><th>السبب</th><th>سجّله</th><th></th></tr></thead><tbody>
    ${[...returns.values()].map((r) => `<tr><td>${esc(dayDmy(r.created_at))} ${hhmm(r.created_at)}</td><td class="num">${money(r.total)}</td><td>${esc(refundParts(r.parts))}</td>
      <td>${esc(r.reason)}</td><td>${esc(r.by_name || "")}</td><td><button type="button" class="btn small secondary" data-print="return" data-id="${esc(r.id)}">🖨 إيصال المرتجع</button></td></tr>`).join("")}</tbody></table></section>` : ""}
  ${s.paid_transfer || s.attachments.length ? `<section class="panel"><h2>صورة التحويل ${s.paid_transfer > (s.verified_wallet_offset || 0) && !s.attachments.length ? `<span class="badge b-warn">⚠ لا توجد صورة</span>` : ""}</h2>
    <div class="proofs">${s.attachments.map((a) => `<figure>${a.mime_type === "application/pdf" ? `<a href="/api/attachments/${esc(a.id)}" target="_blank">📄 PDF</a>`
      : `<a href="/api/attachments/${esc(a.id)}" target="_blank"><img src="/api/attachments/${esc(a.id)}" alt="صورة التحويل" loading="lazy"></a>`}
      <figcaption><span class="badge ${{ ok: "b-ok", problem: "b-err", pending: "b-warn" }[a.review]}">${{ ok: "✓ تمت مراجعتها", problem: "✕ بها مشكلة", pending: "⚠ بانتظار المراجعة" }[a.review]}</span>
        ${a.review === "ok" && a.confirmed_amount != null ? `<div><span>المبلغ الذي وصل:</span> ${money(a.confirmed_amount)} ج</div>` : ""}${a.review_note ? `<div>${esc(a.review_note)}</div>` : ""}<div class="muted small">${esc(a.by_name || "")}${a.reviewed_name ? ` · راجعها ${esc(a.reviewed_name)}` : ""}</div>
        ${can("sales.totals") && a.review !== "ok" ? `<button class="btn small" data-rvok="${esc(a.id)}">✓ وصل المبلغ</button>
          <button class="btn small secondary" data-rvpart="${esc(a.id)}">وصل جزء منه</button>` : ""}
        ${can("sales.totals") && a.review !== "problem" ? `<button class="btn small secondary" data-rvbad="${esc(a.id)}">✕ بها مشكلة</button>` : ""}</figcaption></figure>`).join("")}</div>
    ${s.status !== "voided" && can("sales.create") ? `<label class="f mt">أضف صورة التحويل <input type="file" id="proofUp" accept="image/*,application/pdf"></label>` : ""}</section>` : ""}
  <section class="panel"><h2>الأصناف</h2><div class="tablewrap"><table><thead><tr><th>الصنف</th><th>الكمية</th><th>سعر الجمهور</th><th>قبل الخصم</th><th>الخصم</th><th>الصافي</th>
    <th>التشغيلات</th>${s.status === "completed" && can("sales.return") && !courierPending ? "<th>كمية المرتجع (بالوحدة)</th>" : ""}</tr></thead><tbody>
    ${s.lines.map((l) => `<tr><td>${bidi(upperEn(l.item.name))}</td>
      <td>${l.official_prices.map((p) => salePriceQty(p, l.item)).join("<br>") || esc(fq(l.qty_base, l))}</td>
      <td class="num">${l.official_prices.map((p) => money(p.price)).join("<br>")}</td>
      <td class="num">${l.official_prices.map((p) => money(p.gross)).join("<br>")}</td>
      <td class="num">${money(l.discount)}${l.invoice_share ? `<div class="muted small">من خصم الفاتورة: ${money(l.invoice_share)}</div>` : ""}</td>
      <td class="num">${money(l.line_total ?? l.net)}</td>
      <td class="muted">${l.allocations.map((a) => `${esc(a.expiry_date ? a.expiry_date.slice(0, 7) : "—")}: ${a.qty}${a.returned_qty ? ` (المُرتجع ${a.returned_qty})` : ""}`).join("، ")}</td>
      ${s.status === "completed" && can("sales.return") && !courierPending ? `<td>${returnable(l) ? `<input type="number" min="0" max="${returnable(l)}" step="1" value="" placeholder="0" inputmode="numeric" data-ret="${l.id}" class="narrow">
        <span class="muted">من ${returnable(l)}</span>` : `<span class="muted">إرجاع الكل</span>`}</td>` : ""}</tr>`).join("")}
    </tbody></table></div>
    ${courierPending ? `<p class="mt courier-wait">${courierOut ? (can("sales.void") ? "الأوردر لسه ماتسلّمش للعميل: لو العميل لغاه والأصناف رجعت الصيدلية، استخدم «العميل لغى الأوردر» تحت." : "الأوردر لسه ماتسلّمش للعميل: لو العميل لغاه، إلغاء الأوردر محتاج صلاحية إلغاء الفواتير، اطلبه من المالك.") : "الأوردر اتسلّم والمبلغ لسه مع المندوب: شاشة البيع، ثم التوصيلات المفتوحة، ثم وصل المبلغ إلى الخزينة، وبعدها المرتجع."}</p>` : ""}
    ${s.status === "completed" && can("sales.return") && !courierPending ? refundRow(s, wallets) : ""}
    ${courierOut && s.status === "completed" && can("sales.void") && !s.returned_total && !(s.returns || []).length ? `<div class="panel mt" id="coBox"><h2>العميل لغى الأوردر</h2>
      <p>اللي هيحصل لما تأكد:</p><ul>
        <li>الأصناف ترجع المخزون: ${s.lines.filter((l) => !l.item.is_service).map((l) => `${bidi(upperEn(l.item.name))} (${esc(fq(l.qty_base, l))})`).join("، ") || "—"}</li>
        <li>الخزينة: مفيش فلوس هتطلع منها${s.delivery?.cash_due ? `، والمندوب مش هيسلّم ${money(s.delivery.cash_due)} ج` : ""}.</li>
        ${(s.paid_card || 0) + (s.transfer_received || 0) ? `<li>رجّع للعميل بإيدك اللي دفعه بطاقة أو تحويل ووصل فعلًا (${money((s.paid_card || 0) + (s.transfer_received || 0))} ج) بنفس الطريقة.</li>` : ""}
        ${s.on_credit ? `<li>يتشال من حساب العميل ${money(s.on_credit)} ج.</li>` : ""}
        <li>الأوردر يتشال من التوصيلات المفتوحة، والفاتورة تبقى «ملغاة» بالسبب.</li></ul>
      <div class="row"><label class="f grow">السبب<input id="coReason" lang="ar" value="العميل لغى الأوردر قبل ما يتسلّم"></label>
      <button class="btn danger" id="coGo">إلغاء الأوردر</button></div></div>` : ""}
    ${!courierOut && s.status === "completed" && can("sales.void") && !s.returned_total && !(s.returns || []).length ? `<div class="row mt"><label class="f grow">إلغاء الفاتورة (في اليوم نفسه فقط) — السبب
      <input id="vReason" lang="ar"></label><button class="btn danger" id="vGo">إلغاء الفاتورة</button>
      <small class="muted void-why">يلغي البيعة كأنها ماحصلتش: الأصناف ترجع والنقدي يطلع من الخزينة. في نفس اليوم بس ولو مفيش مرتجع؛ بعد كده استخدم المرتجع.</small></div>` : ""}
  </section>`;
  // owner 18/11: the field started at 0 and typing 3 gave 30; it starts empty and a click selects what is there
  app.querySelectorAll("[data-ret]").forEach((i) => i.addEventListener("focus", () => i.select()));
  $("#dcGo")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget, reason = ($("#dcReason").value || "").trim();
    if (btn.disabled) return;
    if (reason.length < 5) { toast("اكتب سبب التصحيح في خمسة حروف على الأقل", true); $("#dcReason").focus(); return; }
    btn.disabled = true;
    await deliveryToCredit(s.id, reason, () => viewSale(id));
    btn.disabled = false;
  });
  const showWallet = () => {
    const choice = $("#rWalletChoice");
    // a one-way wallet sale has no list to change: its wallet stays visible (review of part 2, finding 4)
    if (choice) choice.hidden = $("#rMethod") ? $("#rMethod").value !== "transfer" : false;
  };
  $("#rMethod")?.addEventListener("change", showWallet);
  showWallet();
  $("#rGo")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    if (btn.disabled) return;                 // a second click while the first return is saving (#114)
    const lines = {};
    app.querySelectorAll("[data-ret]").forEach((i) => { const v = typedWhole(i.value); if (Number(v) > 0) lines[i.dataset.ret] = v; });
    if (!Object.keys(lines).length) { toast("اكتب كمية المرتجع", true); return; }
    btn.disabled = true;
    try {
      const picked = $("#rMethod")?.value || "auto";             // no list when the sale was paid one way
      // one way paid: the server works out the way and the wallet it already picked (Codex on #599)
      const refund_method = picked;
      const wayIsWallet = refund_method === "transfer" || (refund_method === "auto" && s.refund_plan?.method === "transfer");
      const channel_id = wayIsWallet ? ($("#rWallet")?.value || null) : null;
      const q = await api(`/api/sales/${id}/return`, { method: "POST", body: { preview: true, lines, refund_method, channel_id } });
      if (!(await confirmReturnScreen(s, lines, q))) { btn.disabled = false; return; }
      const r = await api(`/api/sales/${id}/return`, { method: "POST", body: { lines, refund_method, channel_id, reason: $("#rReason").value, expected_refund: q.refund, expected_change_back: q.change_back || 0, expected_payments: moneyParts4Save(q.payments) } });
      toast(`تم تسجيل المرتجع: ${r.refund_payments?.length > 1 ? refundParts(r.refund_payments) : money(r.refund) + " ج"}${r.change_back ? ` + رجّع له نقدي ${money(r.change_back)} ج باقي كان سايبه رصيد (المجموع ${money(r.refund + r.change_back)} ج)` : ""} — اطبع إيصاله من "المرتجعات" أسفل`); viewSale(id);
    } catch (e) { btn.disabled = false; toast(e.message, true); }
  });
  $("#proofUp")?.addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api(`/api/sales/${id}/attachments`, { method: "POST", form: fd }); toast(r.duplicate_of ? `⚠ هذه الصورة نفسها مسجلة مع الفاتورة ${r.duplicate_of}` : "✓ تم حفظ الصورة", !!r.duplicate_of); viewSale(id); }
    catch (err) { toast(err.message, true); }
  });
  app.querySelectorAll("[data-rvok]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/attachments/${b.dataset.rvok}/review`, { method: "POST", body: { ok: true } }); viewSale(id); } catch (err) { toast(err.message, true); }
  }));
  // only part of the transfer arrived: the amount confirmed is what counts as received (#324 M2-01)
  app.querySelectorAll("[data-rvpart]").forEach((b) => b.addEventListener("click", async () => {
    const amount = toPiasters(prompt("كم وصل من التحويل؟ (ج)") || "");
    if (!(amount > 0)) return;
    try { await api(`/api/attachments/${b.dataset.rvpart}/review`, { method: "POST", body: { ok: true, amount } }); viewSale(id); } catch (err) { toast(err.message, true); }
  }));
  app.querySelectorAll("[data-rvbad]").forEach((b) => b.addEventListener("click", async () => {
    const note = prompt("ما المشكلة؟ (مثال: المبلغ لم يصل / المبلغ أقل)"); if (!note) return;
    try { await api(`/api/attachments/${b.dataset.rvbad}/review`, { method: "POST", body: { ok: false, note } }); viewSale(id); } catch (err) { toast(err.message, true); }
  }));
  $("#coGo")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    if (btn.disabled || !confirmInline(btn)) return;
    btn.disabled = true;
    try { await api(`/api/sales/${id}/void`, { method: "POST", body: { reason: $("#coReason").value } }); toast("تم إلغاء الأوردر: الأصناف رجعت المخزون"); viewSale(id); }
    catch (e) { btn.disabled = false; toast(e.message, true); }
  });
  $("#vGo")?.addEventListener("click", async () => {
    if (!confirmInline($("#vGo"))) return;
    try { await api(`/api/sales/${id}/void`, { method: "POST", body: { reason: $("#vReason").value } }).then((v) => { toast(v.change_back ? `تم إلغاء الفاتورة — رجّع للعميل كمان ${money(v.change_back)} ج نقدي (باقي كان سايبه رصيد)` : "تم إلغاء الفاتورة"); }); viewSale(id); }
    catch (e) { toast(e.message, true); }
  });
}
// two-click confirmation without browser dialogs: 10 s to confirm; the confirmed click disarms at once,
// so a third quick click is a new first click (never the same action twice)
function confirmInline(btn, ms = 10000) {
  clearTimeout(btn._confirmT);
  const restore = () => { delete btn.dataset.armed; btn.textContent = btn.dataset.label; };
  if (btn.dataset.armed) { restore(); return true; }
  btn.dataset.armed = "1"; btn.dataset.label = btn.textContent; btn.textContent = "متأكد؟ اضغط مرة أخرى";
  btn._confirmT = setTimeout(restore, ms);
  return false;
}

// ------------------------------------------------------------------ dead stock
async function viewDeadstock() {
  app.innerHTML = `
  <section class="panel">
    <h1>الرواكد</h1>
    <p class="muted">إلى أن ينتقل البيع إلى هذا البرنامج، تكون المبيعات على E-Stock. صدّر هذه التقارير الثلاثة (Excel - Data Only) وارفعها هنا. لا يُحفظ أي شيء.</p>
    <form id="dsForm" class="row">
      <label class="f">1) كميات الأصناف طبقًا لتواريخ الصلاحية<input type="file" name="stock" accept=".xlsx" required></label>
      <label class="f">2) حركة بيع الأصناف — آخر 12 شهر (عدد الأصناف 99999)<input type="file" name="sales" accept=".xlsx" required></label>
      <label class="f">3) فواتير المشتريات بالأصناف — نفس الفترة<input type="file" name="purchases" accept=".xlsx" required></label>
      <label class="f">المخزن<input name="store" value="الصيدلية"></label>
      <div class="row"><button class="btn" type="submit">احسب</button>
        <button class="btn secondary" type="button" id="dsXlsx" disabled>تنزيل Excel</button></div>
    </form>
  </section>
  <div id="dsOut"></div>`;
  const form = $("#dsForm");
  const SEG = { dead: "ديد ستوك", stagnant: "راكد", slow: "بطيء", new: "جديد" };
  const HINT = { dead: "لم يُبع خلال الفترة، وآخر شراء منذ 6 أشهر أو أكثر", stagnant: "لم يُبع، واشتُري منذ 3 إلى 6 أشهر",
    slow: "يُباع، لكن الرصيد يكفي أكثر من سنة", new: "اشتُري في آخر 3 أشهر وما زال يأخذ فرصته" };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#dsOut").innerHTML = `<section class="panel"><p class="muted">جارٍ الحساب…</p></section>`;
    try {
      const r = await api("/api/procurement/deadstock", { method: "POST", form: new FormData(form) });
      $("#dsXlsx").disabled = false;
      const tbl = (rows) => `<div class="tablewrap"><table><thead><tr><th>الصنف</th><th>الرصيد</th><th>التكلفة المحبوسة</th>
        <th>بيع الفترة</th><th>يكفي (شهر)</th><th>أقرب صلاحية</th><th>آخر شراء</th><th>المورد</th></tr></thead><tbody>
        ${rows.map((x) => `<tr><td>${esc(x.name)}<div class="raw">${esc(x.company || "")} · ${esc(x.code)}</div></td><td>${x.qty}</td>
        <td><b>${x.value.toFixed(2)}</b></td><td>${x.sold_in_period || 0}</td><td>${x.months_of_cover ?? "—"}</td>
        <td>${esc(x.nearest_expiry || "غير مسجلة")}</td><td>${esc(x.last_purchase || "قبل الفترة")}</td><td>${esc(x.supplier || x.note || "")}</td></tr>`).join("")}
        </tbody></table></div>`;
      $("#dsOut").innerHTML = `
      <section class="panel"><h2>الملخص — بتاريخ ${esc(r.as_of)} (قيمة المخزون ${r.stock_value.toFixed(2)} ج)</h2>
        <div class="totals">${r.summary.map((s) => `<div>${esc(s.label)}<b>${s.value.toFixed(0)} ج</b><span class="muted">${s.items} صنف · ${s.share}%</span></div>`).join("")}
        <div>أخطاء مشتريات<b>${r.purchase_mistakes.value.toFixed(0)} ج</b><span class="muted">${r.purchase_mistakes.items} صنف اشتُري ولم يُبع</span></div>
        <div>منتهي<b>${r.expiry.expired_value.toFixed(0)} ج</b><span class="muted">وخلال 6 أشهر ${r.expiry.within_6_months_value.toFixed(0)} ج</span></div></div>
        <p class="muted">الموسمي (برد، حساسية، شمس) والأدوية المزمنة غير مستبعدة: راجعها قبل البيع.</p></section>
      ${Object.keys(SEG).map((k) => `<section class="panel"><details ${k === "dead" ? "open" : ""}><summary><b>${SEG[k]}</b> — ${r.segments[k].length} صنف
        <span class="muted">(${HINT[k]})</span></summary>${tbl(r.segments[k])}</details></section>`).join("")}`;
    } catch (err) { $("#dsOut").innerHTML = ""; toast(err.message, true); }
  });
  $("#dsXlsx").addEventListener("click", async () => {
    const res = await fetch("/api/procurement/deadstock?format=xlsx", { method: "POST", body: new FormData(form),
      headers: { "X-Requested-With": "pharm" }, credentials: "same-origin" });
    if (!res.ok) { toast("التنزيل فشل", true); return; }
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "الرواكد.xlsx" });
    document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  });
}

// ------------------------------------------------------------------ Hikma claim (U3-3)
// owner 04/12/2026: the Hikma hospital's own store — on/off (owner), what it holds, and its opening stock
async function viewHospitalStore() {
  const P = ME.permissions;
  app.innerHTML = `<section class="panel"><div class="row between"><h1>مخزن مستشفى الحكمة</h1><a href="#/hikma-claim">مطالبة الحكمة</a></div>
    <p class="muted">رصيد المستشفى مش من رصيد الصيدلية ولا قيمتها. بيتباع بس على فاتورة «مخزن البيع: مخزن مستشفى الحكمة» لعميل فرع شبين أو ميت خلف.</p>
    <div id="hsOn" class="row"></div>
    ${P.includes("inventory.adjust") ? `<details id="hsLoad"><summary>إدخال الرصيد من ملف نقل إي ستوك (hospital-stock.csv)</summary>
      <div class="row mt"><input type="file" id="hsFile" accept=".csv"><button class="btn" id="hsPrev" disabled>اعرض اللي هيتنقل</button><button class="btn" id="hsDo" disabled>دخّل الرصيد</button></div>
      <div id="hsPrevOut"></div></details>
      <details id="hsHand"><summary>إدخال يدوي لأصناف قليلة</summary>
      <div class="row mt"><input id="hsQ" placeholder="دوّر على الصنف" autocomplete="off"><div id="hsQR" class="cands"></div></div>
      <div id="hsForm"></div></details>` : ""}
    <h2>الرصيد دلوقتي</h2><div id="hsOut" class="muted">…</div></section>`;
  const drawOn = async () => {
    const st = await api("/api/settings/hospital-store");
    $("#hsOn").innerHTML = `<b${st.enabled ? "" : ' class="muted"'}>${st.enabled ? "✓ مفتوح: البيع منه متاح" : "مقفول"}</b>${P.includes("settings.manage") ? ` <button class="btn small ${st.enabled ? "secondary" : ""}" id="hsTog">${st.enabled ? "اقفله" : "افتحه"}</button>` : ""}`;
    $("#hsTog")?.addEventListener("click", async () => {
      try { await api("/api/settings/hospital-store", { method: "PUT", body: { enabled: !st.enabled } }); toast("اتحفظ"); drawOn(); }
      catch (er) { toast(er.message, true); }
    });
  };
  const drawStock = async () => {
    const r = await api("/api/hospital-store/stock");
    $("#hsOut").className = "";
    $("#hsOut").innerHTML = r.rows.length ? `<p>${r.lots} تشغيلة · ${r.units} وحدة${r.value != null ? ` · القيمة بالتكلفة ${money(r.value)} ج` : ""}</p>
      <table><thead><tr><th>الصنف</th><th>الكود</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>سعر العلبة</th>${r.value != null ? "<th>القيمة</th>" : ""}</tr></thead><tbody>
      ${r.rows.map((x) => `<tr class="${x.expired ? "has-err" : ""}"><td>${esc(x.name || "")}</td><td>${esc(x.code || "")}</td><td>${esc(x.batch_no || "")}</td><td>${esc(x.expiry_date || "—")}${x.expired ? " ⚠ منتهي" : ""}</td>
        <td class="num">${esc(packs(x.qty, x)) || x.qty}</td><td class="num">${x.pack_price != null ? money(x.pack_price) : "—"}</td>${r.value != null ? `<td class="num">${x.value != null ? money(x.value) : "—"}</td>` : ""}</tr>`).join("")}</tbody></table>`
      : `<p class="muted">مفيش رصيد في مخزن المستشفى</p>`;
  };
  let text = null;
  $("#hsFile")?.addEventListener("change", async (e) => {
    const f = e.target.files[0]; text = f ? await f.text() : null;
    $("#hsPrev").disabled = !text; $("#hsDo").disabled = true; $("#hsPrevOut").innerHTML = "";
  });
  $("#hsPrev")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/hospital-store/import", { method: "POST", body: { text } });
      $("#hsPrevOut").innerHTML = `${r.already_loaded ? `<p class="t-err">⚠ الملف ده اتدخل قبل كده</p>` : ""}
        <p>هيتنقل ${r.lines_count} سطر (${r.units} وحدة، ${esc(r.boxes)} علبة). مش هيتنقل ${r.skipped.length} سطر.</p>
        ${r.skipped.length ? `<table><thead><tr><th>السطر</th><th>الكود</th><th>الصنف</th><th>الكمية</th><th>السبب</th></tr></thead><tbody>${r.skipped.map((x) => `<tr><td>${x.row}</td><td>${esc(x.code || "")}</td><td>${esc(x.name || "")}</td><td>${esc(x.amount || "")}</td><td>${esc(x.reason)}</td></tr>`).join("")}</tbody></table>` : ""}`;
      $("#hsDo").disabled = r.already_loaded || !r.lines_count;
    } catch (er) { toast(er.message, true); }
  });
  $("#hsDo")?.addEventListener("click", async () => {
    $("#hsDo").disabled = true;
    try { const r = await api("/api/hospital-store/import", { method: "POST", body: { text, confirm: true } }); toast(`✓ اتدخل ${r.lines} سطر (${r.units} وحدة)`); drawStock(); }
    catch (er) { toast(er.message, true); }
  });
  $("#hsQ")?.addEventListener("input", async (e) => {
    const v = e.target.value.trim(); if (v.length < 2) { $("#hsQR").innerHTML = ""; return; }
    const its = await api(`/api/items?q=${encodeURIComponent(v)}`);
    $("#hsQR").innerHTML = its.slice(0, 8).map((it) => `<button class="btn small secondary" data-it="${esc(it.id)}" data-pack="${it.pack_size}">${esc(it.name_en || it.name_ar || "")}</button>`).join("");
    $("#hsQR").querySelectorAll("[data-it]").forEach((b) => b.addEventListener("click", () => {
      $("#hsQR").innerHTML = "";
      const ref = `manual-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;   // once per save: a retry is refused
      $("#hsForm").innerHTML = `<form class="row" id="hsF"><b>${esc(b.textContent)}</b>
        <label class="f">الكمية (علبة) <input name="boxes" type="number" min="0" step="1" value="0"></label>
        <label class="f">+ وحدات <input name="units" type="number" min="0" step="1" value="0"></label>
        <label class="f"><span>الصلاحية</span> ${dmyField('name="exp"')}</label>
        <label class="f">التشغيلة <input name="no"></label>
        <label class="f">سعر شراء العلبة (ج) <input name="cost" type="number" min="0" step="0.01" required></label>
        <label class="f">سعر بيع العلبة (ج) <input name="price" type="number" min="0" step="0.01"></label>
        <button class="btn">سجّل</button></form>`;
      $("#hsF").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const f = ev.target, pack = Number(b.dataset.pack) || 1;
        const units = (Number(f.boxes.value) || 0) * pack + (Number(f.units.value) || 0);
        const cost = toPiasters(f.cost.value);
        if (!units || cost == null) { toast("اكتب الكمية وسعر الشراء", true); return; }
        f.querySelector("button").disabled = true;
        try {
          await api("/api/hospital-store/opening", { method: "POST", body: { ref, lines: [{ item_id: b.dataset.it, units, expiry_date: dmySent(f.exp),
            batch_no: f.no.value, pack_cost: cost, pack_price: f.price.value ? toPiasters(f.price.value) : null }] } });
          toast("✓ اتسجل في مخزن المستشفى"); $("#hsForm").innerHTML = ""; drawStock();
        } catch (er) { toast(er.message, true); f.querySelector("button").disabled = false; }
      });
    }));
  });
  await drawOn();
  await drawStock();
}

async function viewHikmaClaim() {
  const day = cairoIsoDay(), first = `${day.slice(0, 7)}-01`;      // the pharmacy's month, not the PC's
  app.innerHTML = `<section class="panel"><h1>مطالبة مستشفى نور الحكمة</h1>
    <div class="row"><label class="f">الفرع <select id="hkB"><option value="shibin">شبين</option><option value="mitkhalaf">ميت خلف</option></select></label>
      <label class="f">من ${dmyField('id="hkF"', first)}</label><label class="f">إلى ${dmyField('id="hkT"', day)}</label>
      <button class="btn" id="hkGo">اعرض</button><button class="btn" id="hkSave" disabled>سجّل المطالبة</button><button class="btn secondary" id="hkXH" disabled>Excel للمستشفى</button><button class="btn secondary" id="hkXI" disabled>Excel داخلي</button></div>
    <p class="muted">مخزن الصيدلية: التكلفة + نص الربح. مخزن المستشفى: نص الربح بس. نصيب المستشفى من الربح بيتقرّب مرة واحدة على الإجمالي. ملف «المستشفى» بس هو اللي يتبعت (من غير تكلفة).</p>
    <p><a class="btn secondary" href="#/hospital-store">مخزن مستشفى الحكمة: الرصيد والإدخال</a></p>
    <details id="hkSet"><summary>عميل كل فرع والدفعة المقدمة</summary><div id="hkSetBox" class="muted">…</div></details>
    <div id="hkOut"></div></section>`;
  let R = null, REGEN = null, WHY = "";
  // review P1: the owner picks each branch's customer (E-Stock codes 50 / 10 are only the default) and the advance
  const drawSet = async () => {
    const st = await api("/api/settings/hikma-claim");
    $("#hkSetBox").className = "";
    $("#hkSetBox").innerHTML = Object.entries(st).map(([k, v]) => `<div class="row" data-b="${esc(k)}"><b>${esc(v.title)}</b>
      <input data-cq placeholder="دوّر على العميل" autocomplete="off"><span data-cn class="muted">${v.customer_id ? "✓ متحدد" : "⚠ مش متحدد"}</span>
      <span class="muted">الدفعة المقدمة ${money(v.advance)} ج — ثابتة على الفرعين</span>
      <button class="btn small" data-save>حفظ</button><div data-cr class="cands"></div></div>`).join("");
    $("#hkSetBox").querySelectorAll("[data-b]").forEach((row) => {
      let cid = st[row.dataset.b].customer_id;
      row.querySelector("[data-cq]").addEventListener("input", async (e) => {
        const v = e.target.value.trim(); if (v.length < 2) return;
        const cs = await api(`/api/customers?q=${encodeURIComponent(v)}`);
        row.querySelector("[data-cr]").innerHTML = cs.slice(0, 8).map((c) => `<button class="btn small secondary" data-c="${esc(c.id)}">${esc(c.name)}</button>`).join("");
        row.querySelectorAll("[data-c]").forEach((b) => b.addEventListener("click", () => { cid = b.dataset.c; row.querySelector("[data-cn]").textContent = `✓ ${b.textContent}`; row.querySelector("[data-cr]").innerHTML = ""; }));
      });
      row.querySelector("[data-save]").addEventListener("click", async () => {
        // Codex H8: the advance is the agreed 10,000 a branch, so the screen saves the customer only
        try { await api("/api/settings/hikma-claim", { method: "PUT", body: { branch: row.dataset.b, customer_id: cid } }); toast("اتحفظ"); }
        catch (er) { toast(er.message, true); }
      });
    });
  };
  $("#hkSet").addEventListener("toggle", () => { if ($("#hkSet").open) drawSet().catch((er) => toast(er.message, true)); });
  const rowsOf = (part) => part.lines.map((l) => `<tr class="${l.below_cost || l.no_cost ? "has-err" : ""}"><td>${esc(l.name || "")}${l.no_cost ? ` <span class="badge b-warn">⚠ من غير تكلفة</span>` : ""}</td><td class="num">${l.qty}</td><td class="num">${money(l.value)}</td><td class="num">${money(l.cost)}</td><td class="num">${money(l.margin)}</td><td class="num">${pct(l.margin_bp)}%</td></tr>`).join("");
  const sec = (title, part, dueLabel) => `<h2>${title}</h2>${part.lines.length ? `<table><thead><tr><th>الصنف</th><th>الكمية</th><th>القيمة</th><th>التكلفة</th><th>الربح</th><th>%</th></tr></thead><tbody>${rowsOf(part)}</tbody>
    <tfoot><tr><th>الإجمالي (${part.lines.length} صنف)</th><th></th><th class="num">${money(part.value)}</th><th class="num">${money(part.cost)}</th><th class="num">${money(part.margin)}</th><th></th></tr></tfoot></table>
    <p>نصيب المستشفى من الربح ${money(part.hospital_half)} · <b>${dueLabel} ${money(part.due)}</b></p>` : `<p class="muted">مفيش</p>`}`;
  // M-109: a period that was issued is not produced again by itself — the returns a claim deducted would be
  // deducted twice. The block is the server's (hikma_claims); the screen asks for the reason and regenerates on
  // purpose, and the reason is kept with the claim.
  const blocked = (er) => {
    const d = er.details || {};
    // P3 on v3: the message named the issued claim's dates while the regeneration writes the form's dates, so it
    // says here that the dates will change.
    const want = [isoDmy($("#hkF")), isoDmy($("#hkT"))];
    const moved = (want[0] && want[1] && (want[0] !== d.from || want[1] !== d.to))
      ? `<p class="muted small">التواريخ هتتغير لـ ${esc(dmy(want[0]))} → ${esc(dmy(want[1]))} بدل ${esc(dmy(d.from || ""))} → ${esc(dmy(d.to || ""))}.</p>` : "";
    $("#hkOut").innerHTML = `<h2>الفترة دي اتسجلت قبل كده</h2>
      <p class="t-warn">مطالبة من ${esc(d.from || "")} إلى ${esc(d.to || "")} بإجمالي ${money(d.total || 0)} ج مسجلة${d.note ? ` — سبب آخر تعديل: ${esc(d.note)}` : ""}. مش هتتولد تاني لوحدها، وكده مرتجعاتها مش هتتخصم مرتين.</p>
      ${moved}
      <label class="f">سبب إعادة التوليد <input id="hkWhy" maxlength="300" value="${esc(WHY)}"></label>
      <p class="t-warn small" id="hkWhyErr" hidden>اكتب سبب إعادة التوليد (٣ حروف على الأقل)</p>
      <button class="btn" id="hkRegen">إعادة توليد المطالبة</button>
      <p class="muted small">إعادة التوليد بتستبدل أرقام المطالبة المسجلة، والسبب بيتسجل في سجل التغييرات.</p>`;
    $("#hkXH").disabled = $("#hkXI").disabled = $("#hkSave").disabled = true;
    $("#hkRegen").addEventListener("click", () => withBusy($("#hkRegen"), async () => {
      WHY = $("#hkWhy").value.trim();
      const short = WHY.length < 3;        // the server asks for three characters: the screen says the same, in place
      $("#hkWhyErr").hidden = !short;
      if (short) return $("#hkWhy").focus();
      try { await load(d.claim_id); toast("المطالبة اتولدت تاني — راجع الأرقام واحفظها"); }
      catch (e2) { toast(e2.message, true); }
    }));
  };
  // Codex P2 on M-109 (the issue order): a claim for a period before the last one issued for the branch is refused,
  // and the message names that claim's period and the period to use instead. It stays on the screen where the
  // figures would be, not in a toast that fades before it is read.
  const refused = (er) => {
    $("#hkOut").innerHTML = `<h2>هذه الفترة أقدم من آخر مطالبة مسجلة</h2><p class="t-warn">${esc(er.message)}</p>`;
    $("#hkXH").disabled = $("#hkXI").disabled = $("#hkSave").disabled = true;
  };
  const load = async (regen = null) => {
    REGEN = regen || null;
    R = await api(`/api/reports/hikma-claim?branch=${$("#hkB").value}&from=${isoDmy($("#hkF"))}&to=${isoDmy($("#hkT"))}`
      + (regen ? `&regen=${encodeURIComponent(regen)}` : ""));
    const a = R.account;
    $("#hkSave").disabled = false;
    $("#hkSave").textContent = R.saved ? "حدّث المطالبة" : "سجّل المطالبة";
    $("#hkOut").innerHTML = `<h2>${esc(R.title)} — ${esc(R.from)} إلى ${esc(R.to)} (${R.invoices} فاتورة)</h2>
      ${R.saved ? `<p class="t-ok">المطالبة مسجلة${R.saved.note ? ` — سبب آخر تعديل: ${esc(R.saved.note)}` : ""}. أي توليد تاني للفترة دي أو لفترة بتشاركها يوم محتاج إعادة توليد بسبب مكتوب.</p>` : ""}
      ${R.no_cost_lines ? `<p class="t-err">⚠ ${R.no_cost_lines} صنف من غير تكلفة متسجلة: التكلفة اتحسبت صفر. راجعها قبل ما تبعت المطالبة.</p>` : ""}
      <p class="muted small">المطالبة صافية من أي مرتجع لحد نهاية الفترة. أول ما تسجلها، توليدها تاني (أو توليد فترة بتشاركها يوم) بيتقفل لحد ما تعيد التوليد بسبب مكتوب — كده مرتجعاتها مش هتتخصم مرتين.</p>
      ${sec("مخزن الصيدلية", R.pharmacy, "المطلوب")}${sec("مخزن مستشفيات الحكمة", R.hospital, "نصيبنا")}
      ${R.previous_returns.rows.length ? `<p class="t-warn">يُخصم: مرتجعات عن مطالبات سابقة (${R.previous_returns.rows.length}): ${money(R.previous_returns.due)}</p>` : ""}
      <div class="totals"><div>إجمالي مستحقات الفترة<b>${money(R.due)}</b></div><div>− الدفعة المقدمة<b>${money(R.advance)}</b></div>
        <div>صافي الفترة<b>${money(R.net)}</b></div><div>+ دفعة الفترة الجاية<b>${money(R.next_advance)}</b></div><div>إجمالي المطلوب<b>${money(R.total)}</b></div></div>
      <p class="${a.matched_bp === 10000 ? "t-ok" : "t-warn"}">مطابقة حساب العميل: الفواتير على الحساب ${money(a.debit)} − مرتجع ${money(a.returns)} = ${money(a.net)} · قيمة المطالبة ${money(R.pharmacy.value + R.hospital.value)} · التطابق ${pct(a.matched_bp)}%${a.paid_not_on_account ? ` · اتدفع نقدي/بطاقة ومش على الحساب ${money(a.paid_not_on_account)}` : ""}</p>`;
    $("#hkXH").disabled = $("#hkXI").disabled = false;
  };
  const sheets = (internal) => {
    const sh = [];
    for (const [k, title] of [["pharmacy", "مخزن الصيدلية"], ["hospital", "مخزن المستشفى"]]) {
      const p = R[k];
      if (!p.lines.length) continue;
      sh.push(internal
        ? { name: title, columns: [Tx("الصنف"), N("الكمية"), M("القيمة"), M("التكلفة"), M("الربح"), Tx("ملاحظة")], rows: p.lines.map((l) => [l.name, l.qty, l.value, l.cost, l.margin, l.no_cost ? "من غير تكلفة" : ""]), total: ["الإجمالي", null, p.value, p.cost, p.margin, ""] }
        : { name: title, columns: [Tx("الصنف"), N("الكمية"), M("الإجمالي")], rows: p.lines.map((l) => [l.name, l.qty, l.value]), total: ["الإجمالي", null, p.value] });
    }
    const sum = [["مخزن الصيدلية: المطلوب", R.pharmacy.due], ["مخزن المستشفى: نصيب الصيدلية", R.hospital.due]];
    if (R.previous_returns.rows.length) sum.push(["يُخصم: مرتجعات عن مطالبات سابقة", -R.previous_returns.due]);
    sum.push(["إجمالي مستحقات الفترة", R.due], ["الدفعة المقدمة", -R.advance], ["صافي الفترة", R.net], ["دفعة الفترة الجاية", R.next_advance], ["إجمالي المطلوب", R.total]);
    sh.push({ name: "الملخص", columns: [Tx("البند"), M("المبلغ")], rows: sum });
    return sh;
  };
  $("#hkGo").addEventListener("click", () => withBusy($("#hkGo"), async () => {
    WHY = "";
    try { await load(); } catch (er) { if (er.code === "claim_issued") return blocked(er); if (er.code === "claim_earlier_than_issued") return refused(er); toast(er.message, true); }
  }));
  $("#hkSave").addEventListener("click", () => withBusy($("#hkSave"), async () => {
    try {
      const r = await api("/api/reports/hikma-claim/issue", { method: "POST", body: {
        branch: $("#hkB").value, from: isoDmy($("#hkF")), to: isoDmy($("#hkT")), note: WHY, regen: REGEN,
        expected: R.fingerprint } });
      R = r.claim; REGEN = r.saved.id;
      toast("✓ المطالبة اتسجلت");
      await load(REGEN);
    } catch (er) { toast(er.message, true); }
  }));
  $("#hkXH").addEventListener("click", () => exportXlsx(`مطالبة ${R.title} ${R.from} - ${R.to}`, `${R.from} إلى ${R.to}`, sheets(false)));
  $("#hkXI").addEventListener("click", () => exportXlsx(`مطالبة داخلي ${R.title} ${R.from} - ${R.to}`, `${R.from} إلى ${R.to} — داخلي، ممنوع يتبعت للمستشفى`, sheets(true)));
  // Owner 07/12 (ease report, item 19-2): the screen opens on the latest period — this month to today, the dates it
  // already showed — so the link in «المزيد» lands on a figure and not on a form waiting for «اعرض».
  // Codex P2 on #694 (v3): this read is a convenience, so it says a refusal on the screen, quietly, instead of a red
  // toast the moment the link is opened — on a pharmacy whose branch customer is not picked yet that was the first
  // thing the person saw. «اعرض» still says it loudly when he asks for the report himself.
  // P2 on v3: on a period already issued this read left a grey line and «سجّل المطالبة» disabled, with no way to
  // regenerate except pressing «اعرض»; it goes through the same block handler as «اعرض» now.
  load().catch((er) => {
    if (er.code === "claim_issued") return blocked(er);
    const o = $("#hkOut"); if (o) o.innerHTML = `<p class="muted">${esc(er.message)}</p>`;
  });
}

// ------------------------------------------------------------------ dispensing notes (U2-21)
async function viewDispensingNotes() {
  const draw = (notes) => {
    app.innerHTML = `<section class="panel"><h1>ملاحظات الصرف</h1>
      <p class="muted">ملاحظة بتظهر للبائع مرة واحدة في الفاتورة لما يكون فيها صنف بالمادة الفعالة دي. مبتوقفش البيع.</p>
      <table><thead><tr><th>المادة الفعالة</th><th>شغالة</th><th>اللي بيظهر (سطر لكل قاعدة)</th><th></th></tr></thead><tbody>
      ${Object.entries(notes).map(([k, v]) => `<tr data-k="${esc(k)}"><td><b>${esc(k)}</b>${v.confirmed ? "" : ` <span class="badge b-warn">محتاج تأكيد</span>`}${v.source ? `<div class="muted small">${esc(v.source)}</div>` : ""}</td>
        <td><input type="checkbox" data-on ${v.enabled ? "checked" : ""}></td>
        <td><textarea data-rules rows="3">${esc((v.rules || []).join("\n"))}</textarea></td>
        <td><button class="btn small" data-save>حفظ</button></td></tr>`).join("")}</tbody></table>
      <div class="row"><input id="dnNew" placeholder="مادة فعالة جديدة (بالإنجليزي)"><button class="btn secondary" id="dnAdd">إضافة (هتبدأ مقفولة)</button></div></section>`;
    document.querySelectorAll("[data-save]").forEach((b) => b.addEventListener("click", async () => {
      const tr = b.closest("tr");
      try {
        draw(await api("/api/settings/dispensing-notes", { method: "PUT", body: { notes: { [tr.dataset.k]: {
          enabled: tr.querySelector("[data-on]").checked, rules: tr.querySelector("[data-rules]").value.split("\n") } } } }));
        toast("اتحفظ");
      } catch (er) { toast(er.message, true); }
    }));
    $("#dnAdd").addEventListener("click", async () => {
      const k = $("#dnNew").value.trim();
      if (!k) return;
      try { draw(await api("/api/settings/dispensing-notes", { method: "PUT", body: { notes: { [k]: { enabled: false } } } })); } catch (er) { toast(er.message, true); }
    });
  };
  draw(await api("/api/settings/dispensing-notes"));
}

// ------------------------------------------------------------------ item data health (U3-1)
// Correcting a wrong pack size of an item with stock: the server converts every lot (boxes stay boxes) and refuses
// an open box, a draft sale or an open count. One in-page form (review h8): the count, the unit name (pack-size-1
// question only) and the reason, with what will change shown inside the form. Nothing changes until the person
// confirms with a reason; Enter submits, Esc cancels. Resolves true when saved and still on the same screen.
function packFix(id, suggest, ask = null) {
  const current = onThisScreen(), back = document.activeElement;
  const strips = !!PACK_QUESTIONS[ask];       // the pack-size-1 question (strips or sachets), see packAsk
  return new Promise((done) => {
    const d = document.createElement("dialog");
    d.innerHTML = `<form method="dialog" class="formgrid"><h2>${esc(strips ? PACK_QUESTIONS[ask][0] : "تصحيح عدد الوحدات (الرصيد يتحوّل معاه)")}</h2>
      <label class="f">${esc(strips ? PACK_QUESTIONS[ask][0] : "عدد الوحدات الصحيح في العلبة:")} <input name="pack" inputmode="numeric" autocomplete="off" value="${esc(suggest ? String(suggest) : "")}"></label>
      ${strips ? `<label class="f">اسم الوحدة اللي بتتباع من العلبة <input name="unit" maxlength="30" autocomplete="off" value="${esc(PACK_QUESTIONS[ask][1])}"></label>` : ""}
      <label class="f">سبب التصحيح (إجباري): <input name="reason" maxlength="200" autocomplete="off" value="العبوة متسجلة غلط"></label>
      <div class="small" data-preview></div>
      <p class="err small" role="status" hidden></p>
      <div class="row"><button class="btn" value="ok">تأكيد</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
    document.body.append(d);
    const f = d.querySelector("form"), box = d.querySelector("[data-preview]"), err = d.querySelector(".err"),
      ok = f.querySelector("[value=ok]"), cancel = f.querySelector("[value=cancel]");
    let p = null, shownFor = null, seq = 0, timer = 0, unitTyped = false, saving = null;
    const fail = (m) => { err.textContent = m; err.hidden = !m; };
    const unitOf = () => (strips ? f.unit.value.trim() || PACK_QUESTIONS[ask][1] : p.unit);
    const draw = () => {
      if (!p) { box.innerHTML = ""; return; }
      const unit = unitOf();
      const lines = [`العبوة هتتغير من ${p.old_pack} لـ ${p.new_pack} ${unit}.`,
        ...p.lots.map((l) => `رصيد ${l.qty} ${isoDir("←")} ${l.new_qty} ${unit} (نفس عدد العلب)`)];
      if (p.not_whole.length) lines.push("⚠ فيه علبة مفتوحة مش هتتحول لوحدات كاملة: اعمل جرد للصنف الأول.");
      if (p.drafts) lines.push(`⚠ الصنف في ${p.drafts} فاتورة بيع مفتوحة: اقفلها الأول.`);
      if (p.counting) lines.push("⚠ الصنف في جرد مفتوح: اعتمده أو الغيه الأول.");
      if (p.open_credit) lines.push(`⚠ فيه ${p.open_credit} فاتورة آجل لعملاء عليهم رصيد اتباع فيها الصنف بالعبوة القديمة: راجع مبالغها مع العملاء (البرنامج مش هيغيّرها).`);
      lines.push("فواتير البيع اللي قبل التصحيح مش هتترجع ولا تتلغي، والتشغيلات القديمة مش هترجع للمورد؛ أي فرق يتعمل بتسوية أو جرد.");
      box.innerHTML = lines.map((l) => `<p>${esc(l)}</p>`).join("");
    };
    // what will change for the typed count (the same server check as before); the latest answer wins
    const preview = async (v) => {
      const n = ++seq;
      box.textContent = "بيحمّل…"; p = null; shownFor = null;
      try {
        const r = await api(`/api/items/${id}/pack-fix?pack=${encodeURIComponent(v)}`);
        if (n !== seq || !d.open) return;
        p = r; shownFor = v;
        if (strips && !unitTyped && p.unit !== "unit") f.unit.value = p.unit;
        draw();
        fail(strips && p.drafts ? "شيل الصنف من الفاتورة المفتوحة، وبعدها صحّح العبوة من نتيجة البحث أو بطاقة الصنف وأضفه تاني." : "");
      } catch (er) { if (n === seq && d.open) { box.textContent = ""; fail(er.message); } }
    };
    f.pack.addEventListener("input", () => {
      clearTimeout(timer); fail("");
      const v = typedWhole(f.pack.value);
      if (Number(v) > 0) timer = setTimeout(() => preview(v), 300); else { seq++; p = null; shownFor = null; draw(); }
    });
    f.unit?.addEventListener("input", () => { unitTyped = true; draw(); });
    f.addEventListener("submit", async (e) => {
      if (e.submitter?.value === "cancel" && !saving) return;
      e.preventDefault();
      if (saving) return;
      const v = typedWhole(f.pack.value);
      if (!(Number(v) > 0)) { fail("اكتب رقم صحيح من غير كسور"); f.pack.focus(); return; }
      if (shownFor !== v) { clearTimeout(timer); await preview(v); return; }   // the first Enter shows what will change
      if (strips && p.drafts) return;
      const unit = unitOf(), reason = f.reason.value.trim();
      if (!unit) { fail("اكتب اسم الوحدة الصغيرة"); return; }
      if (reason.length < 3) { fail("اكتب السبب"); f.reason.focus(); return; }
      const body = { pack_size: Number(v), reason, expected_pack: p.old_pack };
      if (strips) { body.expected_pack = 1; body.base_unit_name = unit; }
      // while the save is on its way the form stays open (Esc and «إلغاء» do nothing): its answer decides the redraw
      ok.disabled = cancel.disabled = true;
      saving = api(`/api/items/${id}/pack-fix`, { method: "POST", body }).then(() => true, (er) => { if (d.isConnected) fail(er.message); else toast(er.message, true); return false; });
      const saved = await saving;
      ok.disabled = cancel.disabled = false;
      if (saved) d.close(); else saving = null;
    });
    d.addEventListener("cancel", (e) => { if (saving) e.preventDefault(); });
    // Resolves only for the screen it was opened on: a screen change that lands as the form closes is never
    // painted over by the caller's redraw of the old screen.
    d.addEventListener("close", async () => {
      clearTimeout(timer); seq++; d.remove();
      const here = (saving ? await saving : false) && current();
      if (here) toast("اتصححت العبوة والرصيد اتحوّل");
      if (back?.isConnected) back.focus();
      done(here);
    });
    d.showModal();
    f.pack.select();
    if (Number(typedWhole(f.pack.value)) > 0) preview(typedWhole(f.pack.value));
  });
}

async function viewPackReview() {
  if (ME.role !== "owner") { app.textContent = "المراجعة دي للمالك فقط"; return; }
  const { items } = await api("/api/estock/pack-review");
  const current = onThisScreen();
  app.innerHTML = `<section class="panel"><a href="#/items">الأصناف</a><h1>${PACK_REVIEW_TITLE}</h1>
    <p class="muted">القائمة مرتبة بقيمة الرصيد بسعر التكلفة. العدد في الاسم يساعدك تلاقي الصنف. راجع العلبة نفسها قبل اعتماد الوحدة اللي بتتباع.</p>
    <div id="packReviewRows">${items.map((it) => `<form class="row" data-item="${esc(it.id)}">
      <div class="grow"><a href="#/items/${esc(it.id)}">${itemHtml(it)}</a> <bdi>${esc(it.code || "")}</bdi>
        <div class="muted">العدد في الاسم: ${it.printed_count} · الرصيد: ${it.stock_qty} · قيمة الرصيد: ${it.stock_value == null ? "التكلفة غير متاحة" : `${money(it.stock_value)} ج`}</div></div>
      <label class="f">عدد الوحدات المباعة في العلبة<input name="size" type="number" min="1" max="10000" step="1" placeholder="1 للعلبة الكاملة" required></label>
      <label class="f">اسم الوحدة الصغيرة<input name="unit" maxlength="30" placeholder="شريط / أمبول / كيس"
        value="${esc(it.base_unit_name === "unit" ? "" : it.base_unit_name)}"></label>
      <label class="f">السبب<input name="reason" minlength="3" maxlength="200" required></label>
      <button class="btn small">اعتمد العبوة</button><span class="t-err small" role="status"></span>
    </form>`).join("")}</div><p id="packReviewEmpty" ${items.length ? "hidden" : ""}>مفيش عبوات محتاجة مراجعة.</p>
    <p class="muted">لو العدد اتغيّر، الرصيد بيتحوّل مع الحفاظ على عدد العلب. مرتجعات الفواتير والتشغيلات القديمة بتحتاج تسوية أو جرد.</p></section>`;
  for (const form of $("#packReviewRows").querySelectorAll("form")) {
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const [button, status] = [form.querySelector("button"), form.querySelector("[role=status]")];
      withBusy(button, async () => {
        const id = form.dataset.item, size = Number(form.elements.size.value);
        const reason = form.elements.reason.value.trim(), unit = form.elements.unit.value.trim();
        status.textContent = "";
        if (size > 1 && !unit) { status.textContent = "اكتب اسم الوحدة الصغيرة"; return; }
        try {
          await api(`/api/estock/pack-review/${id}`, { method: "POST",
            body: { reason, pack_size: size, base_unit_name: unit || null } });
          if (!current() || !form.isConnected) return;
          form.remove();
          $("#packReviewEmpty").hidden = !!$("#packReviewRows").children.length;
          toast("تم اعتماد العبوة");
        } catch (err) { if (current()) status.textContent = err.message; }
      });
    });
  }
}

async function viewCustomerNameReview() {
  if (ME.role !== "owner") { app.textContent = "المراجعة دي للمالك فقط"; return; }
  const { customers } = await api("/api/estock/customer-name-review");
  const current = onThisScreen();
  app.innerHTML = `<section class="panel"><a href="#/customers">العملاء</a><h1>${NAME_REVIEW_TITLE}</h1>
    <div id="nameReviewRows">${customers.map((row) => `<form class="row">
      <div class="grow"><a href="#/customers/${esc(row.customer_id)}">${esc(row.current_name)}</a> <bdi>${esc(row.estock_code || "")}</bdi>
        ${row.name_ar ? `<div>إي ستوك (عربي): <bdi>${esc(row.name_ar)}</bdi></div>` : ""}
        ${row.name_en ? `<div>إي ستوك (إنجليزي): <bdi>${esc(row.name_en)}</bdi></div>` : ""}
        ${row.history.length ? `<div>في فواتير البيع: ${row.history.map((n) => `<bdi>${esc(n)}</bdi>`).join(" · ")}</div>` : ""}</div>
      <label class="f grow">الاسم المعتمد<select name="picked" required>
        <option value="">اختر الاسم</option>${row.options.map((name) =>
          `<option value="${esc(name)}">${esc(name)}${name === row.current_name ? " (الاسم الحالي)" : ""}</option>`).join("")}</select></label>
      <button class="btn small">اعتمد الاسم</button><span class="t-err small" role="status"></span>
    </form>`).join("")}</div><p id="nameReviewEmpty" ${customers.length ? "hidden" : ""}>مفيش أسماء محتاجة مراجعة في الأرشيف المتاح.</p></section>`;
  [...$("#nameReviewRows").querySelectorAll("form")].forEach((form, i) => {
    const row = customers[i];
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const button = form.querySelector("button");
      withBusy(button, async () => {
        try {
          await api(`/api/estock/customer-name-review/${row.customer_id}`, { method: "POST",
            body: { name: form.elements.picked.value, current_name: row.current_name } });
          if (!current() || !form.isConnected) return;
          form.remove();
          $("#nameReviewEmpty").hidden = !!$("#nameReviewRows").children.length;
          toast("تم اعتماد اسم العميل");
        } catch (err) { if (current()) form.querySelector("[role=status]").textContent = err.message; }
      });
    });
  });
}

const IH_KEYS = { pack_vs_name: "العبوة مش زي الاسم", unit_price_split: "سعر الوحدة × العدد ≠ سعر العلبة", no_public_price: "مفيش سعر جمهور",
  price_vs_purchase: "السعر بعيد عن آخر شراء", cost_above_public: "التكلفة أعلى من السعر", duplicate_name: "اسم مكرر",
  barcode_is_other_code: "باركود = كود صنف تاني", stock_no_expiry: "رصيد من غير صلاحية", negative_stock: "رصيد بالسالب" };
async function viewItemHealth() {
  app.innerHTML = `<section class="panel"><div class="row between"><h1>فحص بيانات الأصناف</h1><button class="btn secondary" id="ihRe">افحص تاني</button></div>
    <p class="muted">البرنامج بيدوّر على الأخطاء في بيانات الأصناف ومبيغيّرش أي شيء لوحده. «صحّح» بيفتح بطاقة الصنف وانت اللي بتقرر.</p>
    <div id="ihChips" class="row"></div><div id="ihOut" class="muted">بيفحص…</div></section>`;
  let only = "", limit = 200, seq = 0;  // QA-29: the first 200 rows (of the chosen kind) and the full counts
  const load = async () => {
    const n = ++seq, kind = only;
    const r = await api(`/api/reports/item-health?${new URLSearchParams({ limit: String(limit), ...(kind ? { key: kind } : {}) })}`);
    if (n !== seq || !$("#ihOut")) return;              // a late answer never replaces a newer choice (Codex P2)
    const draw = () => {
      $("#ihChips").innerHTML = `<button class="btn small ${only ? "secondary" : ""}" data-k="">الكل (${r.total ?? r.rows.length})</button>`
        + Object.entries(r.counts).map(([k, n]) => `<button class="btn small ${only === k ? "" : "secondary"}" data-k="${esc(k)}">${esc(IH_KEYS[k] || k)} (${n})</button>`).join("");
      const rows = r.rows.filter((x) => !kind || x.key === kind), all = r.matching ?? rows.length;
      $("#ihOut").className = "";
      $("#ihOut").innerHTML = rows.length ? `<table><thead><tr><th>الصنف</th><th>المشكلة</th><th>التفاصيل</th><th></th></tr></thead><tbody>
        ${rows.map((x) => `<tr><td>${esc(x.name)}${x.code ? ` <span class="muted small">${esc(x.code)}</span>` : ""}</td>
          <td><span class="badge ${x.status === "bad" ? "b-err" : "b-warn"}">${esc(IH_KEYS[x.key] || x.key)}</span></td>
          <td>${esc(x.text)}${x.open_credit ? `<div class="t-warn small">⚠ ${x.open_credit} فاتورة آجل لعملاء عليهم رصيد اتباع فيها بالعبوة دي</div>` : ""}</td>
          <td class="row"><a class="btn small" href="#/items/${esc(x.item_id)}/edit">صحّح</a>${x.key === "pack_vs_name" && ME.permissions.includes("inventory.adjust") && ME.permissions.includes("items.write")
            ? `<button class="btn small secondary" data-fix="${esc(x.item_id)}" data-s="${esc((x.suggest || [])[0] || "")}">صحّح العبوة</button>` : ""}</td></tr>`).join("")}</tbody></table>
        ${all > rows.length ? `<p><button class="btn secondary" id="ihMore">اعرض أكتر (${rows.length} من ${all})</button></p>` : ""}`
        : `<p class="t-ok">مفيش مشاكل${only ? " من النوع ده" : ""} في ${r.items_checked} صنف.</p>`;
      document.querySelectorAll("#ihChips [data-k]").forEach((b) => b.addEventListener("click", () => {
        only = b.dataset.k; limit = 200; load().catch((er) => toast(er.message, true));
      }));
      $("#ihMore")?.addEventListener("click", () => { limit += 200; load().catch((er) => toast(er.message, true)); });
      document.querySelectorAll("#ihOut [data-fix]").forEach((b) => b.addEventListener("click", async () => {
        if (await packFix(b.dataset.fix, b.dataset.s)) load().catch((er) => toast(er.message, true));
      }));
    };
    draw();
  };
  $("#ihRe").addEventListener("click", () => load().catch((er) => toast(er.message, true)));
  load().catch((er) => { $("#ihOut").textContent = er.message; });
}

// ------------------------------------------------------------------ day review (U2-8)
async function viewDayReview() {
  app.innerHTML = `<section class="panel"><div class="row between"><h1>مراجعة اليوم</h1>
    <label class="f">اليوم ${dmyField('id="drDay"')}</label></div><div id="drOut" class="muted">…</div></section>`;
  const load = async () => {
    const v = isoDmy($("#drDay")), r = await api(`/api/reports/day-review${v ? `?day=${encodeURIComponent(v)}` : ""}`);
    if (!v) setDmy($("#drDay"), r.day);
    const row = (t, m) => `<tr><td>${t}</td><td class="num">${m == null ? "—" : money(m)}</td></tr>`, s = r.sales, mth = r.by_method;
    $("#drOut").className = "";
    $("#drOut").innerHTML = `<div class="totals"><div>صافي المبيعات<b>${money(r.net_sales)}</b></div><div>عدد الفواتير<b>${s.n}</b></div>
        <div>الشراء<b>${r.purchases.total == null ? "—" : money(r.purchases.total)}</b></div><div class="${r.drawer.difference ? (r.drawer.difference < 0 ? "t-err" : "t-warn") : "t-ok"}">فرق الخزينة<b>${money(r.drawer.difference)}</b></div></div>
      <div class="grid2"><table><tbody>
        ${row("المبيعات", s.total)}${row("الخصومات", s.discount)}${s.rounding ? row("تقريب النقدي (مش مبيعات ولا خصم)", s.rounding) : ""}${row("المرتجعات", r.returns.total)}
        ${row(`ملغاة النهارده (${s.voided_count})`, s.voided_total)}${row("نقدي (بعد المرتجع والإلغاء)", mth.cash)}${row("بطاقة (بعد المرتجع والإلغاء)", mth.card)}
        ${row("تحويل ومحافظ", mth.transfer)}${row("آجل (بعد المرتجع والإلغاء)", mth.credit)}${row("نقدي توصيل (بيدخل الخزينة لما المندوب يسلّم)", mth.delivery_cash)}${row("تحصيل آجل", r.credit_collected)}</tbody></table>
      <table><tbody>${row(`فواتير شراء معتمدة (${r.purchases.n})`, r.purchases.total)}
        ${r.purchases.by_supplier.map((x) => row(`— ${esc(x.supplier || "")} (${x.n})`, x.total)).join("")}
        ${row(`مرتجع للموردين (${r.supplier_returns.n})`, r.supplier_returns.total)}
        ${row("المتوقع في الخزينة", r.drawer.expected)}${row("المعدود", r.drawer.counted)}</tbody></table></div>
      ${r.drawer.shifts.map((x) => `<p class="muted small">${esc(x.register_name)} — شيفت اتقفل ${esc(stamp(x.closed_at))} — ${esc(x.closed_by || "")}: متوقع ${money(x.expected_cash)}، معدود ${money(x.counted_cash)}، فرق ${money(x.difference)}</p>`).join("")}`;
  };
  $("#drDay").addEventListener("change", () => load().catch((er) => toast(er.message, true)));
  load().catch((er) => { $("#drOut").textContent = er.message; });
}

// ------------------------------------------------------------------ distribution table (جدول التوزيع)
// One row per dosage form: items, units on the shelf, what it is worth, what sold in 90 days and its share, what
// sat still, what ends soon and what sells with nothing on the shelf. Read only. The cost and value columns are
// not drawn at all for a person without costs.read, and the Excel file is built on the server with the same rule.
async function viewDistribution() {
  app.innerHTML = `<section class="panel" id="distRep"><div class="row between noprint"><div><a href="#/reports">التقارير</a><h1>جدول التوزيع</h1></div>
      <span class="row noprint"><a class="btn small secondary" id="distXl" href="#">⬇ استخراج ملف Excel</a><button type="button" class="btn small secondary" id="distPv">🖨 معاينة الطباعة / PDF</button></span></div>
    <p class="muted noprint" id="distSub">جارٍ الحساب…</p><div id="distOut" class="muted">جارٍ الحساب…</div></section>`;
  let data;
  try { data = await api("/api/reports/distribution"); } catch (er) { $("#distOut").textContent = er.message; return; }
  const pct = (bp) => `${(bp / 100).toFixed(1)}%`;
  // an English screen reads its dates, not 07/12 which reads as 12 July there (review P2-4). The line under the
  // title is built from the language that is on when it is drawn, and drawn again when the language arrives
  // after the screen: the dictionary can load later than the first draw, and a line drawn in Arabic and
  // translated afterwards kept 10/09/2026 on an English screen (manager 08/12). The printed page takes the same
  // text at the click, so the screen and the paper never disagree.
  const subEl = $("#distSub");
  const subParts = () => {
    const en = I18N.on, day = en ? enDay : dmyDay;
    return { range: en ? `${day(data.from)} to ${day(data.to)}` : rangeText(data.from, data.to),
      expiry: en ? "Near expiry: lots ending before" : "قرب الانتهاء: تشغيلات صلاحيتها قبل",
      cutoff: day(data.expiry_cutoff),
      store: en ? " — the pharmacy's own store only" : " — مخزن الصيدلية بس" };
  };
  const drawSub = () => {
    if (!subEl || $("#distSub") !== subEl) return;      // another screen is on now: its own line, not this one
    const p = subParts();
    subEl.innerHTML = `<span>${esc(p.range)}</span> — <span>${esc(p.expiry)}</span> <bdi dir="ltr">${esc(p.cutoff)}</bdi><span>${esc(p.store)}</span>`;
  };
  const subText = () => { const p = subParts(); return `${p.range} — ${p.expiry} ${p.cutoff}${p.store}`; };
  document.addEventListener("pharm:lang", drawSub);    // the dictionary landed after this screen was drawn
  drawSub();
  const line = (r, bold) => `<tr>${bold ? "<td><b>" : "<td>"}${esc(r.label)}${bold ? "</b>" : ""}</td><td class="num">${r.items}</td><td class="num">${r.units}</td>
    <td class="num">${r.packs}</td>
    <td class="num">${money(r.stock_value)}</td><td class="num">${r.sold_qty}</td><td class="num">${money(r.sold_value)}</td>
    <td class="num">${pct(r.sold_bp)}</td><td class="num">${r.dead_items}</td><td class="num">${money(r.dead_value)}</td>
    <td class="num">${r.near_lots}${r.expired_lots ? ` <span class="muted small">+${r.expired_lots}</span> <span class="muted small">منتهية</span>` : ""}</td><td class="num">${r.missing_items}</td></tr>`;
  const head = `<tr><th>الشكل الدوائي</th><th>الأصناف</th><th>الوحدات في المخزون</th><th>العلب في المخزون</th><th>قيمة المخزون</th>
    <th>مبيعات ٩٠ يوم — الكمية</th><th>مبيعات ٩٠ يوم — القيمة</th><th>النسبة من المبيعات</th><th>بدون بيع ٩٠ يوم</th><th>بدون بيع ٩٠ يوم — القيمة</th>
    <th>قرب الانتهاء</th><th>نواقص ٩٠ يوم</th></tr>`;
  $("#distOut").className = "";
  $("#distOut").innerHTML = data.rows.length ? `<div class="tablewrap"><table><thead>${head}</thead><tbody>
      ${data.rows.map((r) => line(r, false)).join("")}</tbody><tfoot>${line(data.totals, true)}</tfoot></table></div>`
    : `<p class="muted">لا توجد أصناف في الكتالوج.</p>`;
  const notes = [`قراءة فقط: التقرير لا يغيّر أي بيانات.`, `الوحدات: الوحدة الصغرى للصنف (شريط، قرص، علبة) زي ما هي في المخزون، والعلب = الوحدات ÷ حجم العبوة.`,
    `المبيعات من مخزن الصيدلية بس: فواتير مخزن مستشفى الحكمة مش محسوبة هنا.`,
    `بدون بيع ٩٠ يوم: صنف عليه رصيد وما بيعش منه شيء في ٩٠ يوم، مش زي «الرواكد» في الطلبية اللي ١٢ شهر.`,
    `نواقص ٩٠ يوم: صنف اتباع في الفترة ورصيده صفر أو أقل، مش زي شاشة النواقص اللي ٦٠ يوم.`,
    `قيمة المخزون بتتجمع بالضبط وبتتقرّب مرة واحدة لكل شكل دوائي زي لوحة قيمة المخزون، والعلب كمان بتتقرّب لكل صف، فشيت الأصناف ممكن يفرق قرش أو اتنين عن صف الشكل.`];
  const noCost = data.totals.no_cost_items
    ? `<p class="muted small">${data.totals.no_cost_items} <span>صنف برصيد من غير تكلفة متسجلة — مش محسوبين صفر ولا داخلين في قيمة المخزون.</span></p>` : "";
  $("#distOut").insertAdjacentHTML("beforeend", `<p class="muted small">${notes.map((n) => `<span>${esc(n)}</span>`).join(" ")}</p>${noCost}`);
  const xlFile = () => `/api/reports/distribution.xlsx${I18N.on ? "?lang=en" : ""}`;
  const xl = $("#distXl");
  xl.href = xlFile();                    // right-click and "open in new tab" keep working
  xl.addEventListener("click", () => { xl.href = xlFile(); });   // the link is the screen's language at the click,
  // not at the drawing: a language switched afterwards used to leave an Arabic file behind an English screen
  document.addEventListener("pharm:lang", () => { xl.href = xlFile(); }, { once: true });   // Arabic reloads the page
  $("#distPv").addEventListener("click", () => printPreview($("#distRep"), I18N.on ? "Distribution table" : "جدول التوزيع", subText()));
}

// ------------------------------------------------------------------ procurement
const CLASS_AR = { regular: ["منتظم", "b-ok"], semi: ["شبه منتظم", "b-warn"], irregular: ["متقطع", "b-err"], dead: ["راكد", "b-err"] };
const FLAG_AR = { expensive: "غالي: موافقتك", fridge: "ثلاجة: موافقتك", below_official: "خصم أقل من الرسمي",
  below_last: "خصم أقل من آخر مرة", unsure_match: "المطابقة مش مؤكدة" };
const PR_PERIOD_AR = { 7: "أسبوع", 14: "أسبوعين", 30: "شهر" };
const PR_LINE_AR = { sent: "اتبعتت", arrived: "وصل", partial: "وصل جزء", na: "مش موجود عنده" };
const PR_CHIPS = [["asked", "مطلوبة (كشكول / عميل)"], ["ok", "محتاجة موافقتك"], ["zero", "رصيدها صفر"]];
const prChip = { asked: (r) => r.asked, ok: (r) => r.flags.length > 0, zero: (r) => r.on_hand <= 0 };
const prPct = (bp) => (bp === null || bp === undefined ? "—" : `${(bp / 100).toFixed(2)}%`);
// a whole number of boxes, the whole text (parseInt read "1.9" and "1e2" as 1, Codex P1 on #402)
const prPacks = (v) => { const t = String(v ?? "").trim(); return /^[0-9]{1,6}$/.test(t) && +t >= 1 ? +t : null; };
// kept on this PC per pharmacy and branch until exported or cleared (private window: screen only)
const prKey = (k) => `${k}:${(ME && ME.organization && ME.organization.id) || ""}:${(ME && ME.branch_id) || ""}`;
const prStore = (k) => ({
  get() { try { return JSON.parse(localStorage.getItem(prKey(k)) || "{}") || {}; } catch { return {}; } },
  set(v) { try { localStorage.setItem(prKey(k), JSON.stringify(v)); } catch { /* private window */ } },
});
// the picked list lives on the server (one list for both PCs, and the decision is frozen on it); the browser copy
// is only an offline fallback, and it is pushed up only when the server has never held a list for this branch
const PR_RAW = prStore("purchasePlan"), PR_PRICES = prStore("purchasePlanPrices");
// the same list written by two screens must compare equal: keys in a fixed order, values field by field
const prCanon = (o) => Object.keys(o).sort().map((k) => `${k}:${Object.keys(o[k] || {}).sort().map((f) => `${f}=${o[k][f]}`).join(",")}`).join(";");
let prPush = null, prSaved = null, prSend = null, prDirty = false;
let prGen = 0;                                             // bumped when the person takes the server's list: saves still waiting for the old copy are dropped
let prBase = null;                                         // the rev of the server copy this screen started from
let prStale = null, prStaleCb = null;                      // the refusal shown on the screen while its copy is out of date
const prPut = (v) => {
  prDirty = false;
  // the save carries the rev this screen read, so the server can refuse a copy that is already out of date instead
  // of overwriting the other PC's work without a word (owner, 05/12); no rev yet means nothing to compare against
  // a save made while the one before it is still on its way waits for that answer and takes the rev from it: two
  // saves sent together would carry the same rev and the second would be refused as a stale copy of this very screen
  // (Codex P2 on #634). Whether the earlier one worked or not, the next one goes out afterwards, on whatever rev the screen holds then.
  const earlier = prSend, gen = prGen;
  // a save still waiting behind another one when the person takes the server's list carries the copy they just
  // discarded: it must not go out on the fresh rev and overwrite the list they chose (takeServer bumps prGen)
  const send = () => gen !== prGen ? Promise.resolve({ skipped: true }) : api("/api/procurement/draft", { method: "PUT", body: { lines: v, ...(prBase == null ? {} : { based_on: prBase }) } });
  const p = (earlier ? earlier.catch(() => {}).then(send) : send())
    .then((r) => {                                       // the save answers with the decision state: no reload needed
      if (r && r.skipped) return r;
      if (r && r.rev != null) prBase = r.rev;
      if (prStale) { prStale = null; if (prStaleCb) prStaleCb(); }
      if (prSaved) prSaved(r); return r;
    })
    .catch((e) => {
      if (gen !== prGen) return { skipped: true };       // sent before the person took the server's list: its refusal is about a copy they discarded
      prDirty = true;                                    // not saved: the decision must not run on the server's older copy
      if (e && e.code === "stale_draft") {               // the other PC saved in between: say so, keep the copy, and
        prStale = e.message;                             // leave the way out on the screen until the person takes it
        if (prStaleCb) prStaleCb();
      }
      toast(e.message, true);
      throw e; });
  prSend = p;
  p.catch(() => {}).then(() => { if (prSend === p) prSend = null; });
  return p;
};
const PR_ORDER = {
  get: () => PR_RAW.get(),
  set(v) { PR_RAW.set(v); prDirty = true; clearTimeout(prPush); prPush = setTimeout(() => {
    prPush = null;
    prPut(v).catch(() => {});                  // offline: the browser copy stays and is pushed up when the server answers again
  }, 500); },
  // a decision must freeze what is on the screen, so a save still waiting (or one that failed) is sent and finished first
  async flush() {
    if (prPush) { clearTimeout(prPush); prPush = null; }
    if (prDirty) prPut(PR_RAW.get()).catch(() => {});
    if (prSend) { try { await prSend; } catch { return false; } }
    return !prDirty;
  },
};

async function viewProcurement() {
  app.innerHTML = `
  <section class="panel">
    <h1>أداة المشتريات</h1>
    <p class="muted">المنتظم: اتباع 6 شهور أو أكتر من آخر 12، وشهرين من آخر 3. شبه المنتظم: 4 أو 5 شهور. المتوسط الشهري هو الأكبر بين متوسط آخر 3 شهور وآخر 6.
      الكمية = المتوسط × أيام المدة ÷ 30 − الرصيد − اللي وصل ومش متسجل − اللي متطلب ولسه موصلش. الكشكول وطلبات العملاء داخلين دايمًا. البرنامج ما بيبعتش أي شيء لأي مورد.</p>
    <form id="prForm" class="row">
      <label class="f">المدة <select id="prPeriod"><option value="7">أسبوع</option><option value="14">أسبوعين</option><option value="30">شهر</option></select></label>
      <label class="f">الصنف الغالي من (ج) <input name="expensive_from" type="number" value="300" min="0" step="0.01"></label>
      <label class="f"><input type="checkbox" id="prSupplies"> المستلزمات كمان</label>
      <label class="f"><input type="checkbox" id="prAll"> اعرض المتقطع والمخفي</label>
      <button class="btn" type="submit">احسب</button>
    </form>
    <div class="row" id="prChips">${PR_CHIPS.map(([k, t]) => `<button type="button" class="chip tgl" data-chip="${k}">${t}</button>`).join("")}
      <label class="f">المورد <select id="prSupSel"><option value="">كل الموردين</option></select></label></div>
    <p class="muted" id="prCounts"></p>
  </section>
  <section class="panel"><div class="tablewrap"><table>
    <thead><tr><th>الصنف</th><th>الحالة</th><th>الرصيد</th><th>وصل ومش متسجل</th><th>متطلب</th>
      <th class="prP" data-p="7">أسبوع</th><th class="prP" data-p="14">أسبوعين</th><th class="prP" data-p="30">شهر</th>
      <th>خصم كل مورد (آخر شراء)</th><th>تنبيه</th><th>الكمية (علبة)</th><th>المورد</th><th></th></tr></thead>
    <tbody id="prBody"><tr><td colspan="13" class="muted">جارٍ الحساب…</td></tr></tbody></table></div>
    <div class="row"><button class="btn secondary" type="button" id="prAddAll">ضيف كل الظاهر للطلبية</button></div></section>
  <section class="panel"><h2>الطلبية مقسمة على الموردين</h2>
    <p class="muted">كل صنف عند المورد صاحب أعلى خصم حقيقي (البونص والسعر الصافي محسوبين) من آخر شراء عند كل مورد في آخر سنة. اسم الصنف هو اسمه عند المورد: صحّحه والبرنامج يفتكره للمرة الجاية.</p>
    <div id="prOrder" class="muted">لسه مفيش أصناف في الطلبية.</div>
    <div id="prDecision" class="muted"></div>
    <div class="row">${ME.permissions.includes("purchases.approve") ? `<button class="btn" type="button" id="prApprove">اعتمد الطلبية (قرار الشراء)</button>` : ""}
      <button class="btn" type="button" id="prOrderXlsx">تحميل Excel لكل مورد</button>
      <button class="btn secondary" type="button" id="prOrderClear">امسح الطلبية</button></div>
    <div id="prMsg"></div></section>
  <section class="panel"><h2>متابعة الطلبيات</h2><div id="prTrack" class="muted">…</div></section>
  <section class="panel"><h2>اسأل عليها</h2><div id="prAsk" class="muted">…</div></section>
  <section class="panel"><h2>أسماء وعبوات محتاجة مراجعة</h2><div id="prCheck" class="muted">…</div></section>
  <section class="panel"><h2>أسعار محتاجة تحديث</h2>
    <p class="muted">لو سعر الجمهور عند المورد اتغيّر، اضغط «السعر اتغيّر؟» جنب الصنف واكتب السعر الجديد، واتأكد من العبوة قبل التحديث.</p>
    <div id="prPrices" class="muted">مفيش.</div></section>
  <section class="panel"><h2>صحة المخزون</h2><div id="prHealth" class="muted">…</div></section>
  <section class="panel"><h2>رفع مبيعات شهر من البرنامج القديم</h2>
    <p class="muted">المطابقة بالكود أو الباركود فقط. الأصناف غير المتطابقة تظهر في تقرير ولا تُخمَّن.</p>
    <form id="consForm" class="row">
      <label class="f">من ${dmyField('name="period_start"')}</label>
      <label class="f">إلى ${dmyField('name="period_end"')}</label>
      <label class="f">الكمية بـ <select name="qty_unit"><option value="pack">العلبة</option><option value="base">الوحدة</option></select></label>
      <label class="f">الملف <input type="file" name="file" required accept=".xlsx,.csv"></label>
      <button class="btn secondary" type="submit">تجربة بدون حفظ</button>
    </form><div id="consRes"></div></section>`;
  const st = { rows: [], chips: new Set(), sup: "", period: "7", sups: {}, all: [], qty: {}, pick: {} };
  const params = () => new URLSearchParams({ expensive_from: $("#prForm").expensive_from.value || "300",
    ...($("#prAll").checked ? { scope: "all" } : {}), ...($("#prSupplies").checked ? { supplies: "1" } : {}) }).toString();
  // the owner's choice: picked now, else the one saved in the order on this PC, else the recommendation (Codex P2)
  const supOf = (r) => { const o = st.order || {}; return st.pick[r.item_id] ?? (o[r.item_id] ? (o[r.item_id].supplier_id || "") : (r.best ? r.best.supplier_id : "")); };
  const visible = () => st.rows.filter((r) => (r.qty[st.period] > 0 || r.asked || !r.shown)
    && [...st.chips].every((c) => prChip[c](r)) && (!st.sup || supOf(r) === st.sup));
  const sideCell = (r) => r.suppliers.length ? r.suppliers.map((s) => `<div class="${s.supplier_id === supOf(r) ? "" : "muted"}">${s.supplier_id === supOf(r) ? "<b>" : ""}${esc(s.supplier || "—")}: ${prPct(s.discount_bp)}${s.prev_bp !== null && s.prev_bp !== undefined ? ` (قبلها ${prPct(s.prev_bp)})` : ""}${s.active ? "" : " · موقوف"}${s.supplier_id === supOf(r) ? "</b>" : ""}</div>`).join("") : "—";
  const supSel = (r) => `<select class="prSup" data-id="${esc(r.item_id)}"><option value="">بدون مورد</option>${st.all.map((s) => `<option value="${esc(s.id)}" ${s.id === supOf(r) ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select>`;
  const draw = () => {
    st.order = PR_ORDER.get();
    const v = visible(), order = st.order;
    document.querySelectorAll(".prP").forEach((th) => th.classList.toggle("on", th.dataset.p === st.period));
    $("#prBody").innerHTML = v.map((r) => `<tr class="${r.shown ? "" : "muted"}"><td>${esc(r.label)}${r.asked ? ` <span class="badge b-warn">مطلوب</span>` : ""}${r.supply ? ` <span class="badge">مستلزمات</span>` : ""}
      <div class="muted">${r.reasons.map(esc).join("<br>")}</div>
      <button type="button" class="chip tgl prPrice" data-id="${esc(r.item_id)}">السعر اتغيّر؟</button></td>
      <td><span class="badge ${CLASS_AR[r.class][1]}">${CLASS_AR[r.class][0]}</span></td>
      <td>${r.on_hand}</td><td>${r.arrived || "—"}</td><td>${r.on_order || "—"}</td>
      ${["7", "14", "30"].map((p) => `<td class="${p === st.period ? "on" : "muted"}">${r.qty[p]}</td>`).join("")}
      <td>${sideCell(r)}</td>
      <td>${r.flags.map((f) => `<span class="badge b-warn">${FLAG_AR[f]}</span>`).join(" ")}</td>
      <td><input type="number" min="1" step="1" class="prQty" data-id="${esc(r.item_id)}" value="${order[r.item_id] ? order[r.item_id].packs : (st.qty[r.item_id] ?? r.qty[st.period])}" style="width:5em;min-width:0"></td>
      <td>${supSel(r)}</td>
      <td><button type="button" class="btn small ${order[r.item_id] ? "secondary" : ""} prAdd" data-id="${esc(r.item_id)}">${order[r.item_id] ? "في الطلبية ✓" : "ضيف للطلبية"}</button></td></tr>`).join("")
      || `<tr><td colspan="13" class="muted">مفيش أصناف ناقصة للمدة دي (جرّب مدة أطول، أو ارفع مبيعات شهر من تحت لو مفيش بيانات بيع)</td></tr>`;
    document.querySelectorAll("#prChips [data-chip]").forEach((b) => b.classList.toggle("on", st.chips.has(b.dataset.chip)));
    document.querySelectorAll("#prBody .prSup").forEach(supPicker);
    drawOrder(); drawPrices(); refreshCost().catch(() => {});
  };
  const groups = () => {
    const g = {};
    Object.entries(PR_ORDER.get()).forEach(([id, ln]) => { (g[ln.supplier_id || ""] = g[ln.supplier_id || ""] || []).push({ item_id: id, ...ln }); });
    return g;
  };
  const supName = (sid) => (sid ? (st.sups[sid] || "مورد") : "بدون مورد سابق");
  const drawDecision = () => {
    const a = st.approved, box = $("#prDecision"); if (!box) return;
    box.className = a ? "" : "muted";
    box.innerHTML = a ? `<b>القرار معتمد</b> — ${a.lines.length} صنف، ${a.total_packs} علبة، بواسطة ${esc(a.by_name || "—")} في ${esc(stamp(a.at))}${a.changed_since_approval ? ` <span class="badge b-warn">الطلبية اتغيرت بعد الاعتماد</span>` : ""}`
      : "الطلبية لسه ما اتعتمدتش. الاعتماد بيسجل مين وافق وإمتى، وأي تعديل بعده بيبان — تقدر ترجع في القرار.";
  };
  // the way out of a refused save: the person presses it, and only then does the screen take the server's newer list.
  // Nothing is reloaded on its own, and the local copy stays untouched until the press.
  const takeServer = async () => {
    const d = await api("/api/procurement/draft").catch(() => null);
    if (!d) { toast("مش قادر أجيب نسخة السيرفر دلوقتي", true); return; }
    if (prPush) { clearTimeout(prPush); prPush = null; }   // a save still waiting would carry the old copy up again
    prGen++;                                               // and so would one queued behind a save still on its way
    PR_RAW.set(d.lines && typeof d.lines === "object" ? d.lines : {});
    st.approved = d.approved || null;
    prBase = d.rev ?? null; prDirty = false; prStale = null;
    toast("المعروض دلوقتي نسخة السيرفر، والتعديلات اللي كانت على الشاشة دي اتشالت");
    draw();
  };
  prStaleCb = () => { if ($("#prOrder")) drawOrder(); };
  const drawOrder = () => {
    const g = groups(), ks = Object.keys(g);
    $("#prOrder").className = ks.length ? "" : "muted";
    $("#prOrder").innerHTML = (prStale ? `<div class="row" id="prStale"><span class="badge b-warn">${esc(prStale)}</span>
      <button type="button" class="btn small" id="prTakeServer">اعرض نسخة السيرفر</button></div>` : "")
      + (ks.length ? ks.map((sid) => `<div class="prGroup" data-sid="${esc(sid)}"><h3>${esc(supName(sid))} — ${g[sid].length} صنف</h3>
      <ul>${g[sid].map((l) => `<li>${esc(l.label)} × <b>${l.packs}</b> علبة
        ${sid ? `<label class="f">اسمه عند المورد <input class="prName" data-id="${esc(l.item_id)}" value="${esc(l.supplier_name || "")}" placeholder="${esc(l.label)}"></label>` : ""}
        <button type="button" class="chip tgl prDel" data-id="${esc(l.item_id)}">شيل</button></li>`).join("")}</ul>
      <div class="row">${sid ? `<button type="button" class="btn small secondary prMsgBtn">نص الرسالة (للنسخ)</button>
        <button type="button" class="btn small prSent">اتبعتت: تابعها</button>` : `<span class="muted">اختار مورد للأصناف دي من الجدول.</span>`}</div></div>`).join("")
      : "لسه مفيش أصناف في الطلبية.");
    $("#prTakeServer")?.addEventListener("click", () => { takeServer(); });
    drawDecision();
  };
  const drawPrices = () => {
    const p = PR_PRICES.get(), ks = Object.keys(p);
    $("#prPrices").className = ks.length ? "" : "muted";
    $("#prPrices").innerHTML = ks.length ? `<ul>${ks.map((id) => `<li>${esc(p[id].label)}: ${money(p[id].old)} <bdi>←</bdi> <b>${money(p[id].price)}</b> ج
      <button type="button" class="btn small prPriceSave" data-id="${esc(id)}">حدّث السعر</button>
      <button type="button" class="chip tgl prPriceDel" data-id="${esc(id)}">شيل</button></li>`).join("")}</ul>` : "مفيش.";
  };
  const add = (r, quiet) => {
    const o = PR_ORDER.get(), inp = $(`.prQty[data-id="${CSS.escape(r.item_id)}"]`);
    const packs = prPacks(inp ? inp.value : r.qty[st.period]);
    if (!packs) { if (!quiet) toast("اكتب الكمية (علبة واحدة على الأقل)", true); return; }
    const sid = supOf(r) || null;
    o[r.item_id] = { label: r.label, packs, supplier_id: sid, supplier_name: null };
    PR_ORDER.set(o);
  };
  const lines = (sid) => (groups()[sid] || []).map((l) => ({ item_id: l.item_id, packs: l.packs }));
  // what the split costs, and what taking the cheaper supplier would have saved (costs.read only). The money is
  // written next to each supplier's group and each line after the list is drawn, so the list itself stays as it is
  const refreshCost = async () => {
    document.querySelectorAll(".prCost, .prCheap").forEach((x) => { x.textContent = ""; });
    const g = groups(), ks = Object.keys(g), box = $("#prOrder");
    let tot = $("#prTotal");
    if (!tot && box) { tot = Object.assign(document.createElement("div"), { id: "prTotal", className: "muted" }); box.after(tot); }
    if (tot) tot.textContent = "";
    if (!ks.length || !box) return;
    let r;
    try { r = await api("/api/procurement/order-cost", { method: "POST", body: { groups: ks.map((sid) => ({ supplier_id: sid || null, lines: lines(sid) })) } }); }
    catch { return; }                      // no costs.read: the split stays without money, as before
    const byS = Object.fromEntries(r.groups.map((x) => [x.supplier_id || "", x]));
    box.querySelectorAll(".prGroup").forEach((el) => {
      const x = byS[el.dataset.sid]; if (!x) return;
      const span = Object.assign(document.createElement("span"), { className: "prCost" });
      span.textContent = x.unknown && !x.cost ? "التكلفة مش معروفة (مفيش شراء سابق)"
        : `التكلفة التقديرية ${money(x.cost)} ج${x.unknown ? ` + ${x.unknown} صنف بدون سعر معروف` : ""}`;
      el.querySelector("h3").append(" — ", span);
    });
    r.groups.forEach((x) => x.items.forEach((it) => {
      const li = [...box.querySelectorAll(".prGroup li")].find((l) => l.querySelector(`.prDel[data-id="${CSS.escape(it.item_id)}"]`));
      if (!li) return;
      if (it.date) {
        const when = Object.assign(document.createElement("span"), { className: "prCheap muted" });
        when.textContent = ` · بسعر شراء ${it.date}`;
        li.append(when);
      }
      if (!it.cheaper) return;
      const span = Object.assign(document.createElement("span"), { className: "prCheap" });
      span.textContent = ` · أرخص عند ${it.cheaper.supplier || "مورد تاني"} بـ ${money(it.cheaper.diff)} ج${it.cheaper.date ? ` (سعر ${it.cheaper.date})` : ""}`;
      li.append(span);
    }));
    if (tot) tot.innerHTML = `<b>${esc(`إجمالي الطلبية التقديري: ${money(r.total)} ج`)}</b>${r.unknown ? ` · ${esc(`${r.unknown} سطر بدون سعر معروف`)} ${esc("(مش داخل في الإجمالي)")}` : ""}
      <span class="muted">الأسعار بسعر الشراء آخر مرة لكل مورد في آخر سنة، ومش تغيير لسعر ولا طلب.</span>`;
  };
  const drawTrack = async () => {
    const out = await api("/api/procurement/orders");
    const open = out.orders.filter((o) => o.status !== "done" && o.status !== "arrived").concat(out.orders.filter((o) => o.status === "arrived").slice(0, 5));
    $("#prTrack").className = open.length ? "" : "muted";
    $("#prTrack").innerHTML = open.length ? open.map((o) => `<div><h3>${esc(o.supplier)} · ${esc(String(o.created_at).slice(0, 10))} — وصل ${o.received} · لسه ${o.missing}</h3><ul>
      ${o.lines.map((l) => `<li>${esc(l.label)} × ${l.packs} — <b>${PR_LINE_AR[l.status]}${l.status === "partial" ? ` ${l.got}/${l.packs}` : ""}</b>
        ${["arrived", "partial", "na", "sent"].filter((s) => s !== l.status || s === "partial").map((s) => `<button type="button" class="chip tgl prLine" data-o="${esc(o.id)}" data-i="${esc(l.item_id)}" data-s="${s}" data-n="${l.packs}">${PR_LINE_AR[s]}</button>`).join(" ")}</li>`).join("")}</ul></div>`).join("")
      : "مفيش طلبيات مفتوحة. بعد ما تبعت طلبية لمورد اضغط «اتبعتت: تابعها».";
  };
  const load = async () => {
    // a save still waiting must reach the server before its copy is read back. When it does not get through, the copy
    // on this screen is the only one holding those edits, so the merge below keeps it instead of replacing it
    const saved = await PR_ORDER.flush();
    const [out] = await Promise.all([api(`/api/procurement/plan?${params()}`),
      ME.permissions.includes("suppliers.read") ? api("/api/suppliers").then(supMetaSet).catch(() => {}) : null]);  // recency for the pickers
    st.rows = out.rows;
    // one list for every PC: the server copy wins. A list saved and then cleared on another PC is a saved empty
    // list, not a missing one (Codex P2: the other PC's older copy used to push it back up); only a list the server
    // has never held for this branch is pushed up from this browser.
    const draft = await api("/api/procurement/draft").catch(() => null);
    if (draft) {
      st.approved = draft.approved || null;
      const local = PR_RAW.get();
      if (!saved) {
        // the save did not reach the server: the edits on this screen are the only copy of them, so the server's older
        // list does not replace them (Codex P2 on #625). The next save still sends them up.
        st.order = local;
        toast("لا يمكن حفظ الطلبية على السيرفر الآن؛ الطلبية المعروضة ما زالت على الجهاز كما هي", true);
      }
      else if (draft.lines && Object.keys(draft.lines).length) {
        if (Object.keys(local).length && prCanon(local) !== prCanon(draft.lines))
          toast("توجد طلبية على السيرفر مختلفة عن التي على هذا الجهاز؛ المعروض هو ما على السيرفر", true);
        PR_RAW.set(draft.lines); st.order = draft.lines; prBase = draft.rev ?? null;
      }
      else if (draft.updated_at) {
        // updated_at with no lines means it was saved and emptied: the empty list is the decision, so an older
        // copy on this PC is dropped instead of being sent back
        if (Object.keys(local).length) toast("أُزيلت الطلبية من جهاز آخر؛ المعروض هو ما على السيرفر (فارغ)", true);
        PR_RAW.set({}); st.order = {}; prBase = draft.rev ?? null;
      }
      else {
        // the server never held a list for this branch (rev 0, no updated_at): rev 0 is the copy this screen starts from,
        // empty or not, so its first save names it and cannot overwrite what another PC saves in between (Codex P2 on #634)
        prBase = draft.rev ?? null;
        if (Object.keys(local).length) {        // this PC holds a list the server never had: it goes up
          // the normal save path, so it names rev 0 too: two PCs holding a list on first open cannot overwrite each
          // other, and the one that loses gets the usual refusal and the way out on the screen
          prPut(local).catch(() => {});
        }
      }
    }
    st.all = out.all_suppliers;
    st.sups = Object.fromEntries(out.all_suppliers.map((s) => [s.id, s.name]));
    $("#prSupSel").innerHTML = `<option value="">كل الموردين</option>${out.all_suppliers.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}`;
    if (st.sup && !st.sups[st.sup]) st.sup = "";
    $("#prSupSel").value = st.sup;
    supPicker($("#prSupSel"));
    const c = out.counts;
    $("#prCounts").textContent = `منتظم ${c.regular} · شبه منتظم ${c.semi} · متقطع ${c.irregular} · مخفي من العرض الأساسي ${c.hidden}`;
    $("#prAsk").className = out.ask_about.length ? "" : "muted";
    $("#prAsk").innerHTML = out.ask_about.length ? `<ul>${out.ask_about.map((a) => `<li>${esc(a.label)} — ${a.why === "no_supplier" ? "مفيش مورد اشترينا منه في آخر سنة"
      : a.why === "na" ? `مش موجود عند ${esc(a.supplier || "")} (${a.missing_packs} علبة)`
      : a.why === "old_sent" ? `طلبية ${esc(a.supplier || "")} من ${esc(a.since || "")} لسه «اتبعتت» (${a.missing_packs} علبة)؛ عدّى أسبوعين فمش محسوبة في الطريق. علّم عليها أو اسأل المورد`
      : `ناقص ${a.missing_packs} علبة من ${esc(a.supplier || "")}`}</li>`).join("")}</ul>` : "مفيش.";
    $("#prCheck").className = out.check_names.length ? "" : "muted";
    $("#prCheck").innerHTML = out.check_names.length ? `<ul>${out.check_names.map((c) => `<li>${esc(c.label)} — اسمه في آخر فاتورة: «${esc(c.raw_name)}» · العبوة ${c.pack_size}</li>`).join("")}</ul>` : "مفيش.";
    draw();
  };
  $("#prPeriod").addEventListener("change", (e) => { st.period = e.target.value; st.qty = {}; draw(); });
  $("#prChips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-chip]"); if (!b) return;
    st.chips.has(b.dataset.chip) ? st.chips.delete(b.dataset.chip) : st.chips.add(b.dataset.chip); draw();
  });
  $("#prSupSel").addEventListener("change", (e) => { st.sup = e.target.value; draw(); });
  $("#prBody").addEventListener("click", (e) => {
    const pb = e.target.closest(".prPrice");
    if (pb) {
      const r = st.rows.find((x) => x.item_id === pb.dataset.id); if (!r) return;
      const t = (prompt(`سعر الجمهور الجديد لـ ${r.label} (ج)؟ السعر الحالي ${money(r.public_price)}`) || "").trim();
      if (!t) return;
      if (!/^[0-9]{1,7}(\.[0-9]{1,2})?$/.test(t)) { toast("اكتب السعر رقم بقرشين بالكتير", true); return; }
      const p = PR_PRICES.get(); p[r.item_id] = { label: r.label, old: r.public_price, price: toPiasters(t) }; PR_PRICES.set(p); drawPrices(); return;
    }
    const b = e.target.closest(".prAdd"); if (!b) return;
    const r = st.rows.find((x) => x.item_id === b.dataset.id); if (!r) return;
    const o = PR_ORDER.get();
    if (o[r.item_id]) { delete o[r.item_id]; PR_ORDER.set(o); } else add(r);
    draw();
  });
  $("#prBody").addEventListener("change", (e) => {
    const s = e.target.closest(".prSup");
    if (s) {
      st.pick[s.dataset.id] = s.value;
      const o = PR_ORDER.get();
      if (o[s.dataset.id]) { o[s.dataset.id].supplier_id = s.value || null; o[s.dataset.id].supplier_name = null; PR_ORDER.set(o); }
      draw(); return;
    }
    const i = e.target.closest(".prQty"); if (!i) return;
    const o = PR_ORDER.get(), n = prPacks(i.value);
    st.qty[i.dataset.id] = i.value;
    if (!n) { toast("اكتب الكمية رقم صحيح (علبة واحدة على الأقل)", true); return; }
    if (o[i.dataset.id]) { o[i.dataset.id].packs = n; PR_ORDER.set(o); drawOrder(); refreshCost().catch(() => {}); }
  });
  $("#prAddAll").addEventListener("click", () => { visible().filter((r) => r.shown).forEach((r) => add(r, true)); draw(); });
  $("#prOrder").addEventListener("change", async (e) => {
    const i = e.target.closest(".prName"); if (!i) return;
    const sid = i.closest(".prGroup").dataset.sid, name = i.value.trim();
    if (!name) return;
    try {
      await api("/api/procurement/supplier-name", { method: "POST", body: { supplier_id: sid, item_id: i.dataset.id, name } });
      const o = PR_ORDER.get(); if (o[i.dataset.id]) { o[i.dataset.id].supplier_name = name; PR_ORDER.set(o); }
      toast("اتحفظ اسمه عند المورد");
    } catch (er) { toast(er.message, true); }
  });
  $("#prOrder").addEventListener("click", async (e) => {
    const d = e.target.closest(".prDel");
    if (d) { const o = PR_ORDER.get(); delete o[d.dataset.id]; PR_ORDER.set(o); draw(); return; }
    const g = e.target.closest(".prGroup"); if (!g) return;
    const sid = g.dataset.sid;
    if (e.target.closest(".prMsgBtn")) {
      try {
        const r = await api("/api/procurement/message", { method: "POST", body: { supplier_id: sid, lines: lines(sid) } });
        $("#prMsg").innerHTML = `<h3>نص الرسالة لـ ${esc(supName(sid))} (البرنامج ما بيبعتهاش: انسخها وابعتها بنفسك)</h3>
          <textarea id="prMsgText" rows="10" style="width:100%">${esc(r.text)}</textarea>
          <button type="button" class="btn small" id="prMsgCopy">انسخ</button>`;
        $("#prMsgCopy").addEventListener("click", () => { $("#prMsgText").select(); try { navigator.clipboard.writeText($("#prMsgText").value); } catch { /* old browser */ } toast("اتنسخت"); });
      } catch (er) { toast(er.message, true); }
      return;
    }
    const sentBtn = e.target.closest(".prSent");
    if (sentBtn) {
      if (sentBtn.disabled) return;
      if (!confirm(`سجّل إن طلبية ${supName(sid)} اتبعتت؟ (البرنامج ما بيبعتش أي شيء؛ ده تسجيل للمتابعة بس)`)) return;
      sentBtn.disabled = true;               // one press at a time; a retry reuses the same key (ONCE_PATHS)
      try {
        const rec = await api("/api/procurement/orders", { method: "POST", body: { supplier_id: sid, lines: lines(sid) } });
        const o = PR_ORDER.get(); Object.keys(o).forEach((k) => { if ((o[k].supplier_id || "") === sid) delete o[k]; }); PR_ORDER.set(o);
        toast(rec && rec.already_recorded ? "الطلبية دي متسجلة من شوية؛ ما اتسجلتش تاني" : "اتسجلت للمتابعة"); await load(); drawTrack().catch(() => {});
      } catch (er) { toast(er.message, true); } finally { sentBtn.disabled = false; }
    }
  });
  $("#prTrack").addEventListener("click", async (e) => {
    const b = e.target.closest(".prLine"); if (!b) return;
    if (b.dataset.s === "partial") {          // a delivery: how many boxes came this time; two deliveries add up
      const t = (prompt(`وصل كام علبة في الدفعة دي؟ (المطلوب ${b.dataset.n})`) || "").trim();
      if (!t) return;
      b.disabled = true;                       // one delivery per press, even on a slow connection
      try {
        await api(`/api/procurement/orders/${encodeURIComponent(b.dataset.o)}/line/receipt`, { method: "POST", body: { item_id: b.dataset.i, packs: t, key: newKey() } });
        await drawTrack(); load().catch(() => {});
      } catch (er) { toast(er.message, true); }
      finally { b.disabled = false; }
      return;
    }
    const body = { item_id: b.dataset.i, status: b.dataset.s };
    try { await api(`/api/procurement/orders/${encodeURIComponent(b.dataset.o)}/line`, { method: "POST", body }); await drawTrack(); load().catch(() => {}); }
    catch (er) { toast(er.message, true); }
  });
  $("#prPrices").addEventListener("click", async (e) => {
    const p = PR_PRICES.get(), d = e.target.closest(".prPriceDel"), s = e.target.closest(".prPriceSave");
    if (d) { delete p[d.dataset.id]; PR_PRICES.set(p); drawPrices(); return; }
    if (!s) return;
    try {
      const row = p[s.dataset.id];
      const choice = await askStockPrice(s.dataset.id, row.price);
      if (choice === null) return;
      const body = { public_price: row.price, ...(choice ? { stock_price: choice } : {}) };
      const saved = await api(`/api/items/${encodeURIComponent(s.dataset.id)}`, { method: "PATCH", body });
      delete p[s.dataset.id]; PR_PRICES.set(p);
      toast(saved?.warning || "اتحدّث السعر", saved?.warning ? "warn" : false, saved?.warning ? 8000 : 0); load().catch(() => {});
    } catch (er) { toast(er.message, true); }
  });
  $("#prOrderClear").addEventListener("click", () => { PR_ORDER.set({}); $("#prMsg").innerHTML = ""; draw(); });
  prSaved = (r) => { st.approved = (r && r.approved) || null; drawDecision(); };   // the save answers with the decision
  $("#prApprove")?.addEventListener("click", async () => {
    const b = $("#prApprove"); if (b.disabled) return;
    if (!Object.keys(PR_ORDER.get()).length) { toast("الطلبية فاضية", true); return; }
    if (!confirm("اعتماد الطلبية يسجل مين وافق وإمتى على الأصناف والكميات دي. البرنامج ما بيبعتهاش ولا بيشتري أي صنف. تكمل؟")) return;
    b.disabled = true;
    try {
      // the decision is on what is on the screen: a list still waiting in the 500 ms save has to land first
      if (!(await PR_ORDER.flush())) { toast("مش قادر أحفظ الطلبية على السيرفر دلوقتي؛ الاعتماد محتاج آخر نسخة", true); return; }
      const r = await api("/api/procurement/draft/approve", { method: "POST" });
      st.approved = r.approved || null;
      toast(r.already_approved ? "الطلبية دي معتمدة من قبل؛ ما اتسجلتش تاني" : "اتعتمدت");
      draw();
    } catch (er) { toast(er.message, true); } finally { b.disabled = false; }
  });
  $("#prOrderXlsx").addEventListener("click", async () => {
    const g = groups();
    const body = { groups: Object.keys(g).map((sid) => ({ supplier_id: sid || null, lines: lines(sid) })) };
    if (!body.groups.length) { toast("الطلبية فاضية", true); return; }
    const res = await fetch("/api/procurement/plan.xlsx", { method: "POST", body: JSON.stringify(body), credentials: "same-origin",
      headers: { "X-Requested-With": "pharm", "Content-Type": "application/json", "Idempotency-Key": newKey() } });
    if (!res.ok) {
      let msg = "التنزيل فشل"; try { msg = (await res.json()).error.message || msg; } catch { /* not JSON */ }
      toast(msg, true); return;
    }
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "الطلبية.xlsx" });
    document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  });
  $("#prForm").addEventListener("submit", (e) => { e.preventDefault(); load().catch((er) => toast(er.message, true)); });
  load().catch((er) => toast(er.message, true));
  drawTrack().catch(() => { $("#prTrack").textContent = "—"; });
  // QA-29: the first 200 of each list and the full counts; «اعرض أكتر» asks for 200 more
  let hLimit = 200;
  const more = (shown, all) => (all > shown ? ` <button class="btn small secondary" data-hmore>اعرض أكتر (${shown} من ${all})</button>` : "");
  const loadHealth = () => api(`/api/procurement/health?limit=${hLimit}`).then((h) => {
    const c = h.counts || {};
    $("#prHealth").className = "";
    $("#prHealth").innerHTML = `
      <h3>قرب انتهاء الصلاحية (${c.near_expiry ?? h.near_expiry.length})${more(h.near_expiry.length, c.near_expiry)}</h3>
      <div class="tablewrap"><table><thead><tr><th>الصنف</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>المتوقع بيعه</th><th>معرض للانتهاء</th><th>الإجراء</th></tr></thead>
      <tbody>${h.near_expiry.map((e) => `<tr class="${e.units_at_risk ? "has-err" : ""}"><td>${esc(e.label)}</td><td>${esc(e.batch_no)}</td><td>${esc(e.expiry_date)}</td>
        <td>${e.qty}</td><td>${e.expected_to_sell}</td><td>${e.units_at_risk}</td><td>${esc(e.action)}</td></tr>`).join("") || `<tr><td colspan="7" class="muted">لا يوجد</td></tr>`}</tbody></table></div>
      <h3>راكد (${c.slow_movers ?? h.slow_movers.length})${more(h.slow_movers.length, c.slow_movers)}</h3><p>${h.slow_movers.map((x) => `${esc(x.label)} (${x.on_hand})`).join("، ") || "لا يوجد"}</p>
      <h3>مخزون زائد (${c.overstock ?? h.overstock.length})${more(h.overstock.length, c.overstock)}</h3><p>${h.overstock.map((x) => `${esc(x.label)} (${x.days_of_cover} يوم)`).join("، ") || "لا يوجد"}</p>`;
    $("#prHealth").querySelectorAll("[data-hmore]").forEach((btn) => btn.addEventListener("click", () => {
      hLimit += 200; btn.disabled = true; loadHealth().catch((er) => toast(er.message, true));
    }));
  });
  loadHealth().catch(() => {});
  $("#consForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    for (const k of ["period_start", "period_end"]) fd.set(k, dmySent(e.target[k]) || "");
    try {
      const r = await api("/api/procurement/consumption", { method: "POST", form: fd });
      $("#consRes").innerHTML = `<p>أسطر متطابقة: <b>${r.matched_rows}</b> — إجمالي ${r.total_base_units} وحدة — غير متطابقة: <b>${r.unmatched.length}</b> — مشكلات: ${r.problems.length}</p>
        ${r.unmatched.length ? `<p class="muted">غير متطابقة: ${r.unmatched.slice(0, 30).map((u) => esc(u.name || u.code)).join("، ")}</p>` : ""}
        <button class="btn" id="consApply">حفظ المبيعات</button>`;
      $("#consApply").addEventListener("click", async () => {
        fd.set("apply", "1");
        try { await api("/api/procurement/consumption", { method: "POST", form: fd }); toast("تم الحفظ"); load(); }
        catch (er) { toast(er.message, true); }
      });
    } catch (er) { toast(er.message, true); }
  });
}

// ------------------------------------------------------------------ POS
const SEV = {
  critical: ["⛔ حرجة", "b-err"], high: ["❗ مرتفعة", "b-err"], moderate: ["⚠️ متوسطة", "b-warn"],
  low: ["ℹ️ منخفضة", "b-warn"], info: ["ℹ️ معلومة", "b-ok"], insufficient: ["❔ لا توجد بيانات كافية", "b-ai"],
};
// emoji map: with the switch on only «حرجة» keeps a symbol (⛔); the rest are a word and a colour.
const SEV_WORD = { critical: "⛔ حرجة", high: "مرتفعة", moderate: "متوسطة", low: "منخفضة",
  info: "معلومة", insufficient: "لا توجد بيانات كافية" };
const sevLabel = (k) => (PREFS.emoji === "on" ? (SEV_WORD[k] || (SEV[k] || SEV.info)[0]) : (SEV[k] || SEV.info)[0]);
let SALE = null;
let CHANNELS = null;
const POS_COMPACT = matchMedia("(max-width: 1000px), (max-height: 650px)");
POS_COMPACT.addEventListener("change", () => {
  const tools = $("#posTools");
  if (tools) {
    tools.open = !POS_COMPACT.matches;
    syncQuick();
  }
});
const POS = { rcpt: {}, saving: null, adding: new Map(), completing: false };
// The payment of an open invoice (method, wallet/card channel, split and its parts) is kept WITH that invoice, by its id,
// so moving to another invoice and back finds it as it was left (owner at the machine: a credit invoice came back
// as cash). POS.method & co. read and write the open invoice's own entry; a new invoice starts as cash.
const POS_PAY = new Map();
const newPay = () => ({ method: "cash", channel: null, split: false, parts: [] });
// With no open invoice (SALE is null: while a draft is being fetched, or right after a sale) there is no entry to
// keep: reads give a cash default and writes land on a throwaway object, never on a shared entry.
const posPay = () => {
  if (!SALE?.id) return newPay();
  if (!POS_PAY.has(SALE.id)) POS_PAY.set(SALE.id, newPay());
  return POS_PAY.get(SALE.id);
};
// The entry lives only as long as its invoice is open: freed on completion, cancel/delete, and by viewPos for any
// invoice that is no longer in the list of open drafts (closed or completed elsewhere).
const posPayFree = (id) => { POS_PAY.delete(id); };
const posPayPrune = (open) => { for (const id of [...POS_PAY.keys()]) if (!open.has(id)) POS_PAY.delete(id); };
for (const f of ["method", "channel", "split", "parts"]) Object.defineProperty(POS, f, { get: () => posPay()[f], set: (v) => { posPay()[f] = v; }, enumerable: true });
// #81: no receipt unless the cashier asks (F4) or the owner's amount rule picks one. An explicit choice wins
// over the rule for that sale only (POS.rcpt is keyed by sale id, so the next sale starts fresh).
// A delivery sale always prints one receipt on completion.
function receiptWanted(sale, cfg, override) {
  if (sale.kind === "delivery") return true;
  if (override === true || override === false) return override;
  return !!(cfg && cfg.auto_receipt && sale.total >= (cfg.auto_receipt_min || 0));
}
let RCFG = null;                      // receipt settings, read once per POS visit
const lastSale = () => { try { return JSON.parse(sessionStorage.getItem("posLast") || "null"); } catch { return null; } };
// owner's design 19/11: the kind first («فيزا», «محفظة إلكترونية»), then which one; each one lands in its own account
const METHODS = [["cash", "نقدي"], ["card", "فيزا"], ["transfer", "محفظة إلكترونية"], ["credit", "آجل"]];
// screenshot of the transfer, saved with the invoice for the owner to check (optional)
const proofInput = (s) => `<label class="f mt proof">📎 صورة التحويل ${(s.attachments || []).length ? `<span class="badge b-ok">✓ ${(s.attachments || []).length} صورة</span>` : `<span class="muted">(اختياري — للمراجعة)</span>`}
  <input type="file" id="posProof" accept="image/*,application/pdf"></label>`;
// a line's quantity in the item's own names: «2 علبة», «3 شريط», «1 علبة + 1 شريط» (UX-27: one rule with the stock)
const qtyText = (q, it) => esc(it.pack_size > 1 ? fmtStock(q, it) : `${q} ${unitName(it)}`);

// launch day 21/11: the price shown is the price of the unit the line is sold in (1 box of a 3-strip item showed
// the strip's 32.00 while the total was the box's); a line of boxes + strips shows both
function salePriceQty(p, it) {
  const label = p.pack ? (it.pack_unit && it.pack_unit !== "pack" ? it.pack_unit : "علبة")
    : unitName({ base_unit_name: it.base_unit });
  return `${p.qty} ${esc(label)}`;
}
function linePrice(l) {
  const prices = l.official_prices || [];
  return prices.length === 1 ? money(prices[0].price) :
    prices.map((p) => `${salePriceQty(p, l.item)} × ${money(p.price)}`).join("<br>");
}
async function openDraft(id) {
  SALE = id ? await api(`/api/sales/${id}`) : await api("/api/sales", { method: "POST", body: {} });
  POS.details = false;                           // the payment is not reset: it stays with the invoice (POS_PAY)
}

async function viewPos(afterCheckout = false, doneId = null) {
  QUICK = null;      // stock may have changed since the last visit (a purchase approved): no stale "نفد" (11/01; «ناقص» = not in the market, update 1)
  // U4-24 (owner 23/11: no lag going back to the sale screen): back from another screen, or on another invoice tab,
  // the screen is drawn at once from what it kept (the invoices, the open invoice, the settings), and checked
  // with the server right after; anything changed meanwhile (another PC, the settings) is drawn again.
  if (!afterCheckout && POS.tabs && POS.tabsUser === ME.user.id && CHANNELS && SALE?.status === "draft") {
    if (!POS.tabs.some((d) => d.id === SALE.id)) POS.tabs.push({ id: SALE.id, kind: SALE.kind, lines: SALE.lines.length });
    drawPos(POS.tabs);
    posRevalidate(SALE.id);
    return;
  }
  CHANNELS = CHANNELS || (await api("/api/payment-channels")).channels.filter((c) => c.is_active);
  if (!afterCheckout) {
    // Another PC may have changed the settings since this screen was opened.
    [RCFG, ME.ui] = await Promise.all([
      api("/api/settings/receipt").catch(() => RCFG), api("/api/settings/ui").catch(() => ME.ui),
    ]);
  }
  // after a sale that was the only open invoice, the next empty one is asked for together with the list
  // (one wait instead of two)
  const alone = afterCheckout && doneId && POS.tabsUser === ME.user.id && POS.tabs?.length === 1 && POS.tabs[0].id === doneId;
  const [tabs, fresh] = await Promise.all([api("/api/sales/drafts").then((r) => r.drafts),
    alone && !SALE ? api("/api/sales", { method: "POST", body: {} }) : null]);
  if (fresh) { SALE = fresh; POS.method = "cash"; POS.channel = null; POS.split = false; POS.parts = []; }
  if (!SALE || SALE.status !== "draft" || !tabs.some((d) => d.id === SALE.id)) {
    if (!(fresh && SALE?.id === fresh.id)) await openDraft(tabs.at(-1)?.id);
    if (!tabs.some((d) => d.id === SALE.id)) tabs.push({ id: SALE.id, kind: SALE.kind, lines: SALE.lines.length });
  }
  POS.tabs = tabs; POS.tabsUser = ME.user.id;
  posPayPrune(new Set(tabs.map((d) => d.id)));
  drawPos(tabs);
}

// U4-24: the kept screen is checked with the server; only a real difference draws it again. A redraw never
// takes text the cashier is typing: then only the invoice and the payment side are drawn.
async function posRevalidate(sid) {
  const current = onThisScreen(), version = SALE.version;
  let got;
  try {
    got = await Promise.all([api("/api/settings/receipt"), api("/api/settings/ui"),
      api("/api/sales/drafts").then((r) => r.drafts), api(`/api/sales/${sid}`)]);
  } catch { return; }                       // offline: what is shown stays; every change is checked by the server
  if (!current() || SALE?.id !== sid) return;
  const [rcfg, ui, tabs, sale] = got;
  const key = (list) => JSON.stringify(list.map((d) => [d.id, d.kind, d.lines]));
  const sameTabs = key(tabs) === key(POS.tabs || []);
  const sameSettings = JSON.stringify(rcfg) === JSON.stringify(RCFG) && JSON.stringify(ui) === JSON.stringify(ME.ui);
  RCFG = rcfg; ME.ui = ui; POS.tabs = tabs;
  if (sale.status !== "draft" || !tabs.some((d) => d.id === sid)) { SALE = null; return viewPos(); }  // closed elsewhere
  // a save still running (not one that finished long ago: POS.saving keeps its settled promise, Codex P2 on #470)
  const saving = POS.saving && await new Promise((resolve) => {
    let settled = false;
    POS.saving.then(() => { settled = true; }, () => { settled = true; });
    setTimeout(() => resolve(!settled), 0);
  });
  if (!current() || SALE?.id !== sid) return;
  const busy = saving || pendingPosAdds(sid).length || SALE.version !== version;
  const newer = !busy && sale.version !== SALE.version;
  const custBefore = SALE.customer?.id ?? null;
  if (newer) SALE = sale;
  if (sameTabs && sameSettings && !newer) return;
  const q = $("#posQ"), typing = (q && q.value) || $("#payGiven")?.value || (document.activeElement && document.activeElement !== q &&
    document.activeElement !== document.body && app.contains(document.activeElement));     // a typed tender too (Codex P2)
  if (busy || typing) {                      // only a changed invoice is drawn, and the box being typed in keeps its text
    if (newer) keepTyping(() => { renderCart(); renderSide(); }, custBefore);
    return;
  }
  drawPos(tabs);
}
// the focused box (an amount, a discount, the customer search) is found again after a redraw, with its text and caret
function keepTyping(draw, custBefore) {
  const a = document.activeElement;
  const attr = a && [...a.attributes].find((x) => x.name.startsWith("data-") && x.name !== "data-tour");
  const sel = a?.id ? `#${CSS.escape(a.id)}` : attr ? `[${attr.name}="${CSS.escape(attr.value)}"]` : null;
  const typed = a && "value" in a ? a.value : null;
  // a discount keeps its unit with its amount (Codex P1 on #470): the pound and percent boxes are separate fields
  // (data-damt / data-disc), so the focused one is the unit
  let caret = null;
  try { caret = [a.selectionStart, a.selectionEnd]; } catch { /* number boxes have no caret */ }
  const given = $("#payGiven")?.value || "";      // the tender is not saved on blur: kept even when not focused (Codex P2)
  const keep = $("#keepChange")?.checked;      // with it, «خليها رصيد للعميل», for the same customer only (Codex P2)
  draw();
  const g = $("#payGiven");
  if (g && given && g !== a && !g.value) { g.value = given; g.dispatchEvent(new Event("input", { bubbles: true })); }
  const k = $("#keepChange");
  if (k && keep && custBefore !== undefined && (SALE?.customer?.id ?? null) === custBefore && !k.checked) { k.checked = true; k.dispatchEvent(new Event("change", { bubbles: true })); }
  const b = sel && app.querySelector(sel);
  if (!b || typed == null) return;
  const drawn = b.value;
  if (b.value !== typed) { b.value = typed; b.dispatchEvent(new Event("input", { bubbles: true })); }
  b.focus();
  // the browser takes the text put back as the box's starting value, so leaving it would save nothing: the box
  // reports its change itself when it is left with something other than what the server has
  if (typed !== drawn) {
    let changed = false;
    b.addEventListener("change", () => { changed = true; }, { once: true });
    b.addEventListener("blur", () => { if (!changed && b.value !== drawn) b.dispatchEvent(new Event("change", { bubbles: true })); }, { once: true });
  }
  try { if (caret?.[0] != null) b.setSelectionRange(...caret); } catch { /* not selectable */ }
}

function drawPos(tabs) {
  app.innerHTML = `
  <div class="pos invoice-workspace">
    <section class="pos-main invoice-main">
      <div class="pos-work">
        <nav class="tabs" aria-label="الفواتير المفتوحة">${tabs.map((d, i) => `<button class="tab ${d.id === SALE.id ? "on" : ""}" data-tab="${esc(d.id)}" data-n="${i + 1}">
      فاتورة ${i + 1}${d.kind === "delivery" ? " · توصيل" : ""} · ${d.lines ? `${d.lines} صنف` : "فارغة"}
      <span class="x" data-close="${esc(d.id)}" title="أغلق هذه الفاتورة" aria-label="إغلاق">✕</span></button>`).join("")}
    <button class="tab add" id="tabNew" title="فاتورة جديدة (${esc(posKey("new_sale"))})">+ فاتورة <kbd>${esc(posKey("new_sale"))}</kbd></button></nav>
      <div class="pos-entry">
      <label class="f"><span class="pos-search-label">امسح الباركود أو الكود المربع، أو اكتب أول حروف الصنف</span>
        <span class="pos-search-compact">صنف أو باركود</span>
        <input id="posQ" lang="en" class="big" autocomplete="off" autofocus></label>
      <label class="small muted"><input type="checkbox" id="posAll" ${posShowAll() ? "checked" : ""}> اعرض كمان الأصناف اللي رصيدها صفر</label>
      <div id="posRes" class="results"></div>
      </div>
      ${quickAbove() ? `<div id="posQuick"></div>` : ""}
      <section class="panel" id="posCart"></section>
      </div>
      <div id="posSafety"></div>
      ${quickAbove() ? "" : `<div id="posQuick"></div>`}
      <details id="posTools" ${POS_COMPACT.matches ? "" : "open"}>
        <summary>روابط البيع</summary>
        <div class="pos-tools-content">
      <p class="keys"><kbd>Enter</kbd> يضيف علبة · <kbd>Shift+Enter</kbd> يضيف وحدة · <kbd>Alt+Enter</kbd> علبة + شريط مع بعض · <kbd>Enter</kbd> على البحث الفاضي: للدفع، و<kbd>Enter</kbd> تاني: إتمام البيع · ${posKeysHtml()}</p>
          <p class="muted mt">${ME.permissions.includes("sales.totals") ? `<a href="#" id="posSummary">ملخص اليوم</a> · ` : ""}<a href="#" id="posShift">الخزينة</a> · <a href="#" id="posDeliv">التوصيلات المفتوحة</a>${lastSale() ? ` · <a href="#" id="posLast">🧾 اطبع إيصال آخر فاتورة (رقم ${esc(lastSale().no)})</a>` : ""}${ME.permissions.includes("cash.manage") ? ` · <a href="#" id="posKick">فتح الدرج (F8)</a>` : ""}</p><div id="posSum"></div>
        </div>
      </details>
    </section>
    <aside class="pos-side invoice-side panel" id="posSide"></aside>
  </div>`;
  sizeInvoiceLayout();
  renderCart(); renderSide();                    // renderCart draws the quick row too (syncQuick)
  document.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", async (e) => {
    if (e.target.dataset.close) return;
    await openDraft(b.dataset.tab); viewPos();
  }));
  document.querySelectorAll("[data-close]").forEach((x) => x.addEventListener("click", async (e) => {
    e.stopPropagation();
    const d = (POS.tabs || tabs).find((t) => t.id === x.dataset.close);
    const n = x.dataset.close === SALE?.id ? SALE.lines.length : d?.lines;     // the open invoice: its real count
    if ((n || n == null) && !confirm("هذه الفاتورة بها أصناف. هل تغلقها دون بيع؟")) return;
    try {
      await api(`/api/sales/${x.dataset.close}/discard`, { method: "POST", body: {} });
      posPayFree(x.dataset.close);
      if (POS.tabs) POS.tabs = POS.tabs.filter((t) => t.id !== x.dataset.close);
      if (SALE.id === x.dataset.close) SALE = null;
      viewPos();
    }
    catch (er) { toast(er.message, true); }
  }));
  $("#tabNew").addEventListener("click", newTab);
  const q = $("#posQ");
  q.value = "";                                   // update 1: never the old text after a reload
  $("#posAll").addEventListener("change", (e) => {
    try { localStorage.setItem("posAll", e.target.checked ? "1" : "0"); } catch { /* per-viewer only */ }
    if (q.value.trim()) search(false, true).catch(() => {});
    q.focus();
  });
  let res = [], liveSeq = 0, liveT = null;
  // live = while typing: only lists results, never adds; a live answer that arrives after newer typing or an Enter
  // is dropped. A search submitted with Enter (a scan) always completes: rapid scans must all reach the sale.
  const search = async (unit, live = false, given = null) => {
    const v = given ?? q.value.trim(); if (!v) return;
    const mine = live ? ++liveSeq : null, saleId = SALE.id;
    const isScan = /^\d{3,}$/.test(v) || /^01\d{14}/.test(v);
    const short = /^\d{3,5}$/.test(v), current = onThisScreen();
    // update 1 (owner): items with stock first; typed names leave out the ones with no stock unless «اعرض كمان»
    const found = await findItems(v, 8, isScan || posShowAll() ? "first" : "only", true);
    if (!current()) return;
    if (SALE?.id !== saleId || (live && mine !== liveSeq)) return;
    res = found.items;
    const scanned = /^\d{6,}$/.test(v) || found.hint?.kind === "gs1";
    const sellable = (r) => r.is_service || r.stock_qty == null || r.stock_qty > 0;     // out of stock: show it, with its similar items
    const exactShort = !short || res[0]?.code === v || res[0]?.code === `E${v}`;
    if (!live && res.length === 1 && sellable(res[0]) && exactShort && (scanned || !found.hint)) {
      const [packs, units, partial] = scanAddQty(res[0], unit);
      return addItem(res[0], packs, units, given != null, partial ? `مفيش علبة كاملة، اتنزل ${unitName(res[0])}` : "");
    }
    $("#posRes").innerHTML = (found.hint?.kind === "gs1" && !res.length
      ? `<p class="badge b-warn">⚠ هذا الكود المربع غير مسجل على أي صنف. افتح بطاقة الصنف وامسحه في خانة الباركود.</p>` : hintHtml(found.hint))
      + res.map((r, i) => `<div class="res ${r.stock_qty ? "" : "out"}"><div class="grow"><b>${itemHtml(r)}</b> ${markChip(r.mark)}
        <div class="muted">${esc(r.strength_norm || "")} · ${r.pack_size} ${esc(unitName(r))} في العلبة · ${r.location ? `${esc(r.location)} · ` : ""}رصيد: <b>${esc(fmtStock(r.stock_qty, r) || "0")}</b>${r.nearest_expiry ? ` · أقرب صلاحية <b>${esc(r.nearest_expiry.slice(5, 7))}/${esc(r.nearest_expiry.slice(0, 4))}</b>` : ""}</div></div>
        <div><b class="price">${money(r.next_pack_price ?? r.next_unit_price) || "—"} ج</b>
          ${r.pack_size > 1 && r.next_unit_price != null && r.next_pack_price != null ? `<div class="muted small">${money(r.next_unit_price)} ج / ${esc(unitName(r))}</div>` : ""}
          ${r.price_stock?.length > 1 ? `<div class="muted small">${r.price_stock.map((p) => `${money(p.price) || "بدون سعر"} ج · ${esc(fmtStock(p.qty, r))}`).join(" / ")}</div>` : ""}</div>
        ${r.is_service || r.available_qty >= r.pack_size ? `<button class="btn small" data-add="${i}" data-kind="pack">علبة${i === 0 ? " ↵" : ""}</button>` : ""}
        ${r.pack_size > 1 && !r.is_service && r.available_qty > 0 ? `<button class="btn small secondary" data-add="${i}" data-kind="unit">${esc(unitName(r))}</button>
          <button class="btn small secondary" data-mix="${i}" title="علبة وشريط مع بعض (Alt+Enter)">${esc(packName(r))} + ${esc(unitName(r))}</button>` : ""}
        ${!r.is_service && !r.available_qty ? `<span class="badge b-err">✕ نفد</span>` : ""}
        ${packAsk(r) && canFixPack() ? `<button class="btn small secondary" data-search-pack="${i}">${PACK_QUESTIONS[packAsk(r)][0]}</button>` : ""}
        ${r.is_service ? "" : `<button class="btn small ${r.stock_qty ? "secondary" : ""}" data-alt="${i}" title="المثيل والبديل">↔ مثيل / بديل</button>`}</div>`).join("")
      + (found.hidden_no_stock ? `<p class="muted small">${found.hidden_no_stock} صنف رصيده صفر مش ظاهر — <a href="#" id="posShowZero">اعرضهم</a></p>` : "")
      || `<p class="muted">لا توجد نتائج</p>`;
    $("#posShowZero")?.addEventListener("click", (e) => { e.preventDefault(); $("#posAll").checked = true; $("#posAll").dispatchEvent(new Event("change")); });
    $("#posRes").querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () =>
      addItem(res[+b.dataset.add], b.dataset.kind === "pack" ? 1 : 0, b.dataset.kind === "unit" ? 1 : 0)));
    $("#posRes").querySelectorAll("[data-mix]").forEach((b) => b.addEventListener("click", () => addMixed(res[+b.dataset.mix])));
    $("#posRes").querySelectorAll("[data-search-pack]").forEach((button) => button.addEventListener("click", async () => {
      const item = res[+button.dataset.searchPack];
      if (await withBusy(button, () => packFix(item.id, null, packAsk(item))) && q.isConnected) await search(false, true);
    }));
    $("#posRes").querySelectorAll("[data-alt]").forEach((b) => b.addEventListener("click", () => altPanel(res[+b.dataset.alt].id, $("#posRes"), addItem)));
    if (live) q.dataset.searched = v;                                   // Enter now adds the first result shown
    if (!live && (isScan || scanned)) return false;       // an unresolved scan needs the cashier's attention
  };
  q.addEventListener("input", () => {
    clearTimeout(liveT);
    liveSeq++;                                                          // any suggestion still on its way is for other text
    const v = q.value.trim();
    if (v.length < 2 || /^\d+$/.test(v)) {                             // digits: a barcode scanner's Enter follows
      $("#posRes").innerHTML = ""; delete q.dataset.searched; return;
    }
    liveT = setTimeout(() => search(false, true).catch(() => {}), 250);
  });
  let lastEnter = -Infinity;
  q.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.ctrlKey) return;          // Ctrl+Enter is a sale-screen key (U2-19), not a search
    e.preventDefault();
    const prevEnter = lastEnter; lastEnter = e.timeStamp;
    clearTimeout(liveT); liveSeq++;
    const first = $("#posRes [data-add]");
    if (first && !/^\d{3,5}$/.test(q.value.trim()) && q.value.trim() === q.dataset.searched) {           // second Enter on the same text: add the first result
      const r = res[+first.dataset.add];
      if (r && e.altKey && r.pack_size > 1 && !r.is_service) { addMixed(r); return; }       // UX-27: boxes + strips
      if (r) addItem(r, e.shiftKey ? 0 : 1, e.shiftKey ? 1 : 0); return;
    }
    const v = q.value.trim();
    // U4-17: Enter on the empty search line goes to the payment («العميل دفع», or the done button);
    // Enter there finishes the sale. Scan, Enter, Enter = sold at the exact amount.
    // Not on a held key, nor on the second Enter of a scanner that sends two (CR+LF) right after the code.
    if (!v) {
      if (e.repeat || e.timeStamp - prevEnter < 150 || e.timeStamp - (POS.scanAt || -Infinity) < 150) return;
      if (SALE?.lines.length || pendingPosAdds(SALE?.id).length) ($("#payGiven:not([disabled])") || $("#posDone:not([disabled])"))?.focus();
      return;
    }
    if (/^\d{3,}$/.test(v) || /^01\d{14}/.test(v)) {                  // a scan: free the field at once for the next one
      q.value = ""; delete q.dataset.searched;
      trackPosAdd(search(e.shiftKey, false, v));
      return;
    }
    q.dataset.searched = v;
    trackPosAdd(search(e.shiftKey));
  });
  POS.scan = (code) => {
    if (!q.isConnected || !SALE) return;
    // a discount or amount typed in the focused field is saved first (its change event), then the item is added
    const at = document.activeElement;
    if (at && at !== q && at.matches?.("input, select, textarea")) at.blur();
    trackPosAdd(Promise.resolve(POS.saving).then(() => search(false, false, code)).then((r) => {
      // a code nobody has: show it in the search box with the results, so the cashier sees what was read
      if (r === false && q.isConnected && !q.value) { q.value = code; q.focus(); q.select(); }
      return r;
    }));
  };
  bindPosExtras();
}


const posShowAll = () => { try { return localStorage.getItem("posAll") === "1"; } catch { return false; } };
// a page restored from the browser's back/forward cache keeps typed text: search boxes start empty (update 1)
window.addEventListener("pageshow", (e) => {
  if (!e.persisted) return;
  ["#posQ", "#q"].forEach((sel) => { const el = $(sel); if (el) el.value = ""; });
  const r = $("#posRes"); if (r) r.innerHTML = "";
});
// أزرار البيع السريع: اللي الصاحب ثبّتها، وبعدها الأكتر بيعًا آخر 30 يوم
let QUICK = null;
// owner 2/12: the quick sale under the invoice (as before) or above it, a setting of this PC
const quickAbove = () => { try { return localStorage.getItem("posQuickPos") === "above"; } catch { return false; } };
const quickOpen = () => { try { return localStorage.getItem("posQuick") !== "0"; } catch { return true; } };
// U4-17 (owner 17/11): one compact sideways row under the invoice. Open while the invoice is empty, shrunk to its
// title after the first item; its button opens or shrinks it for this invoice. On an empty invoice the button is
// also remembered on this PC, as the old «إخفاء» was.
const quickWide = () => {
  const mine = SALE && POS.quickWide?.[SALE.id];
  return mine ?? (!POS_COMPACT.matches && !(SALE?.lines.length) && quickOpen());
};
function syncQuick() {
  const box = $("#posQuick");
  if (box && box.dataset.wide !== String(quickWide())) renderQuick();
}
async function renderQuick() {
  const box = $("#posQuick"); if (!box) return;
  const open = quickWide();
  box.dataset.wide = String(open);
  if (open && !QUICK) { try { QUICK = await api("/api/pos/quick"); } catch { QUICK = { items: [] }; } }
  if (!$("#posQuick") || box.dataset.wide !== String(open) || quickWide() !== open) return;   // a newer state draws itself
  const list = QUICK?.items || [];
  box.innerHTML = `<section class="panel qsale ${open ? "" : "shrunk"}"><div class="row between"><h2>⚡ البيع السريع</h2>
      <span class="row">${open ? `<button class="btn small secondary" id="qkPos" title="مكان البيع السريع على الجهاز ده">${quickAbove() ? (PREFS.emoji === "on" ? "تحت الفاتورة" : "⬇ تحت الفاتورة") : (PREFS.emoji === "on" ? "فوق الفاتورة" : "⬆ فوق الفاتورة")}</button><button class="btn small secondary" id="qkRef" title="حدّث">↻</button>` : ""}<button class="btn small secondary" id="qkTgl" aria-expanded="${open}"><span>${open ? "صغّر ▴" : "افتح ▾"}</span><span>البيع السريع</span></button></span></div>
    ${open ? `<div class="quick-content">${(list.length || (QUICK?.services || []).length ? `<div class="qgrid qrow">${list.map((x, i) => {
      const can = x.is_service || x.stock_qty == null || x.stock_qty > 0;
      return `<button class="qbtn ${can ? "" : "out"}" data-q="${i}" ${can ? "" : "disabled"} title="${esc(x.name_en || x.name_ar)}">
        ${x.pinned ? `<span class="pin" aria-label="مثبّت">📌</span>` : ""}<b class="qn">${bidi(upperEn(x.name_en || x.name_ar))}</b><span class="qp">${money(x.public_price)} ج</span>${x.stock_qty != null && !x.is_service ? `<span class="qs muted small">${esc(fmtStock(x.stock_qty, x) || "0")}</span>` : ""}${can ? "" : `<span class="badge b-err">نفد</span>`}</button>`; }).join("")}${(QUICK?.services || []).map((x, i) => `<button class="qbtn svc" data-svc="${i}" title="${esc(x.name_ar || x.name_en)}">
        <b class="qn">🛎 ${esc(x.name_ar || x.name_en)}</b><span class="qp">${x.public_price != null ? `${money(x.public_price)} ج` : "بدون سعر"}</span></button>`).join("")}</div>
      <p class="muted small">كل ضغطة تضيف علبة واحدة (أو مرة واحدة للخدمة). ${canW() ? `ثبّت أي صنف هنا من "تعديل الصنف" أو من شاشة الأصناف.` : ""}</p>`
      : `<p class="muted">لم تُبع أصناف بعد في آخر ${QUICK?.days || 14} يومًا.${canW() ? ` ثبّت الأصناف التي تريدها من "تعديل الصنف".` : ""}</p>`)}</div>` : ""}
    ${open && canW() && (QUICK?.suggested_services || []).length ? `<p class="muted small">🛎 خدمات مقترحة تعملها من شاشة الأصناف (علّم «خدمة» وحط السعر): ${QUICK.suggested_services.map((x) => `<span class="chip">${esc(x)}</span>`).join(" ")}</p>` : ""}</section>`;
  $("#qkTgl").addEventListener("click", () => {
    if (!SALE) return;
    (POS.quickWide ||= {})[SALE.id] = !open;
    if (!SALE.lines.length) { try { localStorage.setItem("posQuick", open ? "0" : "1"); } catch { /* per-viewer only */ } }
    renderQuick();
  });
  $("#qkRef")?.addEventListener("click", () => { QUICK = null; renderQuick(); });
  $("#qkPos")?.addEventListener("click", () => {
    const up = !quickAbove();
    try { localStorage.setItem("posQuickPos", up ? "above" : "below"); } catch { /* per-viewer only */ }
    if (up) $("#posCart").before(box); else $("#posSafety").after(box);
    renderQuick();
  });
  box.querySelectorAll("[data-svc]").forEach((b) => b.addEventListener("click", () => addItem(QUICK.services[+b.dataset.svc], 0, 1)));
  box.querySelectorAll("[data-q]").forEach((b) => b.addEventListener("click", () => {
    const x = list[+b.dataset.q]; addItem(x, x.is_service || x.pack_size === 1 ? 0 : 1, x.is_service || x.pack_size === 1 ? 1 : 0);
  }));
}

async function newTab() {
  try { await openDraft(null); viewPos(); } catch (er) { toast(er.message, true); }
}
// U4-22: a scan while the focus is in any other field of the sale screen (discount, customer, payment, a button)
// adds the item and never types into that field. The search box reads scans itself; dialogs keep their keys
// (the item card's barcode field is scanned on purpose).
const posScanStop = globalThis.PharmScan?.installScanDetector({
  active: () => location.hash.startsWith("#/pos") && !!POS.scan && !POS.completing && !document.querySelector("dialog[open]"),
  skip: (el) => el?.id === "posQ",
  onScan: (code, el, at) => { POS.scanAt = at; POS.scan(code); },
});
document.addEventListener("keydown", (e) => {
  // The pharmacy scanner (HH360) sends F12 with each barcode (#81): never open the browser's tools, and on the
  // sales screen move to the search box so the code lands there wherever the focus was. Capture phase: first.
  if (e.key === "F12") {
    e.preventDefault();
    if (location.hash.startsWith("#/pos") && !$("dialog[open]")) $("#posQ")?.focus();
  }
}, true);
// Part 3 (owner C): selling by keyboard only. Fixed defaults in this table; changing them from Settings comes later
// (the same table, so nothing else moves). F1 on the empty line searches, F2/F3/F6/Delete act on the chosen line
// (↑ ↓ choose it), F10 goes to the payment first and saves on the second press, F11 opens the drawer.
// U2-19: the keys come from «تخصيص الواجهة» (ME.ui.pos_keys, the server checks conflicts); these are the defaults.
const POS_KEY_DEFAULTS = { search: "F1", branch_stock: "F2", item_card: "F3", receipt: "F4", qty: "F6", exchange: "F7",
  done: "F9", pay: "F10", drawer: "F11", new_sale: "Insert", next_tab: "Ctrl+Tab", cancel_sale: "Ctrl+Delete" };
const POS_KEY_NAMES = { search: "بحث عن صنف", branch_stock: "رصيد الصنف في الفروع", item_card: "كارت الصنف", receipt: "إيصال",
  qty: "الكمية", exchange: "مرتجع واستبدال", done: "إتمام البيع", pay: "الدفع ثم الحفظ", drawer: "فتح الدرج",
  new_sale: "فاتورة جديدة", next_tab: "الفاتورة اللي بعدها", cancel_sale: "إلغاء الفاتورة" };
// never a key used while typing (Home/End/PageUp/PageDown, the number pad without NumLock) or Ctrl+Insert (copy)
const POS_KEY_CHOICES = ["F1", "F2", "F3", "F4", "F6", "F7", "F9", "F10", "F11", "Insert", "Ctrl+Tab", "Ctrl+Delete", "Ctrl+Enter"];
const posKey = (a) => ME?.ui?.pos_keys?.[a] || POS_KEY_DEFAULTS[a];
const posAction = (k) => Object.keys(POS_KEY_DEFAULTS).find((a) => posKey(a) === k);
const POS_KEYS_ORDER = ["search", "↑ ↓", "branch_stock", "item_card", "qty", "Delete", "receipt", "pay", "drawer", "exchange",
  "new_sale", "next_tab", "cancel_sale", "Esc"];
let POS_SEL = -1;                 // the chosen cart line; -1 = the empty search line
function posKeysHtml() {
  const fixed = { "↑ ↓": "اختار صنف", Delete: "شيل الصنف", Esc: "رجوع للبحث" };
  return POS_KEYS_ORDER.filter((a) => a !== "drawer" || ME.permissions.includes("cash.manage"))
    .map((a) => fixed[a] ? `<kbd>${esc(a)}</kbd> ${esc(fixed[a])}` : `<kbd>${esc(posKey(a))}</kbd> ${esc(POS_KEY_NAMES[a])}`).join(" · ");
}
function posMark() {
  const rows = [...document.querySelectorAll("#posCart tbody tr")].filter((r) => !r.querySelector("td[colspan]"));
  if (POS_SEL >= rows.length) POS_SEL = rows.length - 1;
  rows.forEach((r, i) => r.classList.toggle("sel", i === POS_SEL));
  if (POS_SEL >= 0) revealCartRow(rows[POS_SEL]);
}
function revealCartRow(row) {
  if (!row) return;
  const pane = $("#posCart .invoice-lines"), header = row.closest("table").tHead;
  const top = header.rows[0].cells[0].getBoundingClientRect().bottom;
  const bottom = pane.getBoundingClientRect().top + pane.clientHeight;
  const bounds = row.getBoundingClientRect();
  if (bounds.top < top) pane.scrollTop += bounds.top - top;
  else if (bounds.bottom > bottom) pane.scrollTop += bounds.bottom - bottom;
}
function posLine() {
  if (!SALE || !SALE.lines.length) return null;
  const rows = [...document.querySelectorAll("#posCart tbody tr")];
  const id = rows[POS_SEL]?.querySelector("[data-rm]")?.dataset.rm;
  return SALE.lines.find((l) => l.id === id) || (POS_SEL < 0 ? SALE.lines[SALE.lines.length - 1] : null);
}
function posInvoiceCard(line) {
  const sid = SALE.id, active = document.activeElement;
  const attr = ["data-pos-card", "data-disc", "data-damt", "data-qp", "data-qu", "data-plus", "data-minus", "data-rm"]
    .find((name) => active.hasAttribute(name));
  showInvoiceItemCard(line.item_id, {
    onPriceSaved: async () => { if (SALE?.id === sid) { SALE = await api(`/api/sales/${sid}`); renderCart(); renderSide(); } },
    restore: async () => {
      await POS.saving;
      await Promise.allSettled(pendingPosAdds(sid));
      if (SALE?.id !== sid) return;
      if (active.isConnected) return active;
      return (attr && $(`#posCart [${attr}="${CSS.escape(active.getAttribute(attr))}"]`)) || $("#posQ");
    },
  });
}
async function posBranchStock(l) {
  const r = await api(`/api/items/${l.item_id || l.item.id}/branch-stock`);
  const d = document.createElement("dialog");
  d.innerHTML = `<form method="dialog"><h2>${esc(itemText(r.item))}</h2><table><tbody>${r.branches.map((b) => `<tr><td>${esc(b.name)}${b.here ? " (هنا)" : ""}</td>
    <td class="num"><b>${esc(fmtStock(b.qty, { pack_size: r.item.pack_size }))}</b></td></tr>`).join("")}</tbody></table>
    <p class="muted small">كل أجهزة الفرع بتشوف نفس الرصيد.</p><button class="btn">تمام</button></form>`;
  document.body.appendChild(d); d.addEventListener("close", () => { d.remove(); $("#posQ")?.focus(); }); d.showModal();
}
document.addEventListener("keydown", async (e) => {
  if (!location.hash.startsWith("#/pos") || $("dialog[open]")) return;
  const k = (e.ctrlKey ? "Ctrl+" : "") + e.key, typing = e.target.matches?.("input, select, textarea") && e.target.id !== "posQ";
  const go = (fn) => { e.preventDefault(); Promise.resolve().then(fn).catch((er) => toast(er.message, true)); };
  const act = posAction(k);
  // a finish key pressed while the last press is still working is kept (POS.again), not swallowed: the refusal's
  // reload used to eat it and the sale never completed
  if (POS.completing) { if (act) e.preventDefault(); if (act === "done" && !e.repeat) POS.again = { id: SALE?.id, version: SALE?.version, total: SALE?.total }; return; }
  if (act === "search") return go(() => { POS_SEL = -1; posMark(); $("#posQ")?.focus(); $("#posQ")?.select(); });
  if (act === "item_card") {
    const id = e.target.closest?.("#posCart tr")?.querySelector("[data-rm]")?.dataset.rm;
    const line = SALE?.lines.find((l) => l.id === id) || posLine();
    return go(() => line ? posInvoiceCard(line) : toast("لا يوجد صنف في الفاتورة", true));
  }
  if (act === "branch_stock" || act === "qty") {
    const l = posLine();
    if (!l) return go(() => toast("لا يوجد صنف في الفاتورة", true));
    if (act === "branch_stock") return go(() => posBranchStock(l));
    return go(async () => {
      const r = await qtyDialog(l.item, l.qty_base);
      if (r && r.qty !== l.qty_base) await patchLine(l.id, { qty_base: r.qty });
    });
  }
  if (act === "receipt") return go(() => $("#posRcpt")?.click());
  const finish = () => {
    if (e.repeat) return;
    const confirmButton = $("#posConfirm");
    if (confirmButton) confirmButton.click();
    else complete();
  };
  if (act === "done") return go(finish);
  if (act === "pay") return go(() => {
    if ($("#posSide")?.contains(document.activeElement)) { finish(); return; }
    const target = POS_COMPACT.matches ? $("#payGiven:not([disabled]), .pos-tender [data-ch]") :
      $("#posSide select, #posSide input:not([type=hidden]), #posSide button");
    (target || $("#posDone"))?.focus();
  });
  if ((act === "drawer" || k === "F8") && ME.permissions.includes("cash.manage")) return go(() => drawerDialog());
  if (act === "exchange") return go(() => { location.hash = "#/exchange"; });
  if (act === "new_sale") return go(() => newTab());
  if (act === "next_tab") return go(() => {
    const tabs = [...document.querySelectorAll("[data-tab]")], i = tabs.findIndex((t) => t.classList.contains("on"));
    if (tabs.length > 1) tabs[(i + 1) % tabs.length].click();
  });
  if (act === "cancel_sale") return go(() => document.querySelector(`[data-close="${SALE?.id}"]`)?.click());
  if (typing) return;
  const q = $("#posQ"), onEmptySearch = !q || document.activeElement !== q || !q.value;
  if ((k === "ArrowUp" || k === "ArrowDown") && onEmptySearch && SALE?.lines.length) {
    return go(() => {
      const n = SALE.lines.length;
      POS_SEL = k === "ArrowUp" ? (POS_SEL < 0 ? n - 1 : Math.max(0, POS_SEL - 1)) : (POS_SEL < 0 || POS_SEL >= n - 1 ? -1 : POS_SEL + 1);
      posMark(); if (POS_SEL < 0) q?.focus(); else q?.blur();
    });
  }
  if (k === "Delete" && POS_SEL >= 0) return go(() => document.querySelectorAll("#posCart tbody tr")[POS_SEL]?.querySelector("[data-rm]")?.click());
  if (k === "Escape" && POS_SEL >= 0) return go(() => { POS_SEL = -1; posMark(); q?.focus(); });
});

// Manual drawer opening (#81): cash.manage (checked by the server too), a reason, recorded with the shift.
function drawerDialog() {
  const d = document.createElement("dialog");
  d.innerHTML = `<form method="dialog" class="formgrid"><h2>فتح الدرج بدون بيع</h2>
    <label class="f">السبب <select name="reason"><option value="change">فكة</option><option value="cash_check">مراجعة النقدية</option><option value="other">أخرى</option></select></label>
    <label class="f">التوضيح <input name="note" maxlength="200" placeholder="مطلوب مع «أخرى»" autocomplete="off"></label>
    <p class="muted small">يُسجَّل باسمك مع الشيفت والوقت والنتيجة. الطابعة لا تؤكد فتح الدرج فعليًا: المسجَّل هو «أمر فتح».</p>
    <div class="row"><button class="btn" value="ok">إرسال أمر الفتح</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
  document.body.append(d);
  const f = d.querySelector("form");
  f.reason.addEventListener("change", () => { f.note.required = f.reason.value === "other"; });
  d.addEventListener("close", async () => {
    const ok = d.returnValue === "ok", body = { reason: f.reason.value, note: f.note.value.trim() };
    d.remove(); $("#posQ")?.focus();
    if (!ok) return;
    try { await api("/api/print/drawer", { method: "POST", body }); toast("✓ أُرسل أمر فتح الدرج للطابعة"); }
    catch (er) { toast(er.message, true); }
  });
  d.showModal();
  f.reason.focus();
}

// UX-27: the quantity in boxes and strips together («1 علبة + 1 شريط»). Resolves { packs, units, qty } or null.
// An item sold by the unit only asks for one number. The stock shown is a guide; the server decides.
function qtyDialog(it, qty = 0, title = "الكمية", avail = null) {
  const ps = Math.max(1, it.pack_size || 1), mix = ps > 1 && !it.is_service;
  return new Promise((done) => {
    const d = document.createElement("dialog");
    d.innerHTML = `<form method="dialog" class="formgrid qtydlg"><h2>${esc(title)}: ${itemHtml(it)}</h2>
      <div class="row">${mix ? `<label class="f">${esc(packName(it))} <input name="p" inputmode="numeric" autocomplete="off" value="${Math.floor(qty / ps)}"></label>
        <span class="plus">+</span>` : ""}
        <label class="f">${esc(unitName(it))} <input name="u" inputmode="numeric" autocomplete="off" value="${mix ? qty % ps : qty}"></label></div>
      ${avail != null ? `<p class="muted small">المتاح: <b>${esc(fmtStock(avail, it) || "0")}</b></p>` : ""}
      <p class="err small" hidden></p>
      <div class="row"><button class="btn" value="ok">تمام</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
    document.body.append(d);
    const f = d.querySelector("form"), err = d.querySelector(".err");
    let out = null;
    f.addEventListener("submit", (e) => {
      if (e.submitter?.value === "cancel") return;
      const q = mixedQty(mix ? f.p.value : 0, f.u.value, ps);
      if (q == null) { e.preventDefault(); err.hidden = false; err.textContent = "اكتب أرقام صحيحة (صفر أو أكتر)، والمجموع أكبر من صفر"; return; }
      if (avail != null && q > avail) { e.preventDefault(); err.hidden = false; err.textContent = `أكتر من المتاح (${fmtStock(avail, it) || "0"})`; return; }
      out = { qty: q, packs: Math.floor(q / ps), units: q % ps };
      if (!mix) out = { qty: q, packs: 0, units: q };
    });
    d.addEventListener("close", () => { d.remove(); done(out); $("#posQ")?.focus(); });
    d.showModal();
    (mix ? f.p : f.u).select();
  });
}

function pendingPosAdds(sid) {
  return [...POS.adding].filter(([, saleId]) => saleId === sid).map(([work]) => work);
}

function trackPosAdd(work) {
  const sid = SALE.id;
  const pending = work.catch((er) => {
    if (SALE?.id === sid) { toast(er.message, true); POS.addFail = er.message; }   // kept for the finish press (D1)
    return false;
  }).finally(() => {
    POS.adding.delete(pending);
    if (SALE?.id === sid && $("#posDone") && !SALE.lines.length && !pendingPosAdds(sid).length) {
      $("#posDone").disabled = true;
    }
  });
  POS.adding.set(pending, sid);
  if ($("#posDone")) $("#posDone").disabled = false;
  return pending;
}

// UX-26 (owner 26/11): a scan of an item with no full box left but some strips/units adds one unit
// instead of being refused. [packs, units, partial]; with nothing left it stays a box and the server refuses.
function scanAddQty(r, unit) {
  if (unit) return [0, 1, false];
  if (r.is_service || r.pack_size <= 1 || r.available_qty == null || r.available_qty >= r.pack_size || r.available_qty <= 0)
    return [1, 0, false];
  return [0, 1, true];
}

// scanned = the field was already freed for the next scan: clearing it now would cut a barcode being typed
// note = a line for the cashier once the add succeeded (UX-26: a unit instead of a box), shown with any warning
// UX-27: boxes and strips of one item in one add (one line, one request)
async function addMixed(item) {
  const want = (item.pack_size || 1) + 1, avail = item.available_qty ?? null;
  const r = await qtyDialog(item, avail != null ? Math.max(1, Math.min(want, avail)) : want, "علبة + شريط", avail);
  if (r) return addItem(item, r.packs, r.units);
}

function addItem(item, packs, units, scanned = false, note = "") {
  return trackPosAdd(addPosLine(item, packs, units, scanned, note));
}

async function addPosLine(item, packs, units, scanned, note = "") {
  const sid = SALE.id;
  const update = await api(`/api/sales/${sid}/lines`, { method: "POST", body: { item_id: item.id, packs, units, client_ref: newKey() } });
  if (SALE?.id !== sid || !$("#posCart") || update.version < SALE.version) return;
  SALE = update;
  saleDoneClose();                        // the previous sale's panel goes; this invoice is a new one
  const added = SALE.lines.find((l) => l.item_id === item.id);
  if (added && (added.item.rx_required || added.item.misuse_risk || added.item.sale_note))
    toast([added.item.rx_required && "📋 بوصفة طبية فقط", added.item.misuse_risk && "⚠ يُساء استخدامه", added.item.sale_note && `📝 ${added.item.sale_note}`, note].filter(Boolean).join(" · "), true);
  else if (note) toast(note);          // Codex P2 on #478: never replaces a dispensing warning
  $("#posRes").innerHTML = "";
  if (!scanned) { $("#posQ").value = ""; delete $("#posQ").dataset.searched; }
  $("#posQ").focus();
  renderCart(); renderSide();
  if (added) revealCartRow($(`#posCart [data-rm="${CSS.escape(added.id)}"]`)?.closest("tr"));
}

// UX-27 PR2 (owner 26/11): a discount is typed in EGP or in percent, in two fields side by side; the screen
// remembers the last one each person used on this PC (the owner discounts in EGP). Per viewer only.
const DISC_MODES = ["egp", "pct"];
function discMode() {
  try { const m = localStorage.getItem(`discMode:${ME?.user?.id || ""}`); return DISC_MODES.includes(m) ? m : "pct"; }
  catch { return "pct"; }
}
function setDiscMode(m) {
  try { if (DISC_MODES.includes(m)) localStorage.setItem(`discMode:${ME?.user?.id || ""}`, m); } catch { /* per-viewer only */ }
}
// a typed number as the screen reads it: Arabic digits, the Arabic decimal mark ٫ and «ز» (the "." key on the Arabic
// keyboard) become a plain number; a trailing % or ج is the field's own sign (review of UX-27 PR2)
const discText = (v) => readNumber(String(v ?? "").replace(/\s*(%|ج|جنيه)\s*$/, ""))
  .replace(/[٫ز]/g, ".");
// what the other field shows while one is typed: the percent an EGP amount is of `gross`, or the EGP a percent
// takes (the server's half-up discount_of). "" when the typed text is not a valid discount or there is no price.
function discOther(mode, text, gross) {
  const v = discText(text);
  if (v === "" || !(gross > 0)) return "";
  const n = exactPiasters(v);                    // EGP -> piasters; percent -> basis points (same 2-decimal rule)
  if (n == null || n < 0) return "";
  if (mode === "egp") return n > gross ? "" : pct(Math.round((n * 10000) / gross));
  return n > 10000 ? "" : money(discountOf(gross, n));
}
// the body a typed discount sends: EGP exact to the piastre, percent exact to 0.01%; null when invalid
function discBody(mode, text) {
  const v = discText(text), n = v === "" ? 0 : exactPiasters(v);
  if (n == null || n < 0 || (mode === "pct" && n > 10000)) return null;
  return mode === "egp" ? { discount_amount: n } : { discount_bp: n };
}
// a typed discount: "5" / "5%" = percent, "3ج" / "3 ج" / "3egp" = EGP (update 1); a bare number follows the
// person's last mode (UX-27); null when not a number
function discAsk(v, mode = "pct") {
  const t = String(v ?? "").trim();
  if (!t) return null;
  const egp = /(ج|جنيه|egp)\s*$/i.test(t) || (mode === "egp" && !/%\s*$/.test(t)), num = t.replace(/(ج|جنيه|egp|%)\s*$/i, "").trim();
  if (egp) { const p = exactPiasters(num); return p == null || p < 0 ? (toast("مبلغ الخصم غير صحيح", true), null) : { discount_amount: p }; }
  const bp = exactPiasters(num);              // exact to 0.01%, never rounded (review of UX-27 PR2)
  return bp == null || bp < 0 || bp > 10000 ? (toast("نسبة الخصم غير صحيحة", true), null) : { discount_bp: bp };
}

async function patchLine(lineId, body) {
  POS.saving = (async () => {            // complete() waits for it (a discount typed, then F9); false = not saved
    try {
      const sid = SALE.id, update = await api(`/api/sales/${sid}/lines/${lineId}`, { method: "PATCH", body });
      if (SALE?.id !== sid || update.version < SALE.version) return true;       // a newer change already shown
      SALE = update; renderCart(); renderSide(); return true;
    }
    catch (er) { toast(er.message, true); renderCart(); return false; }     // the controls show what is saved
  })();
  return POS.saving;
}

// the two discount fields of a line, the person's last mode first; each shows what is saved
function discFields(l) {
  const amt = l.discount_amount ? money(l.discount_amount) : l.discount_bp ? money(discountOf(l.gross, l.discount_bp)) : "";
  const per = l.discount_bp ? pct(l.discount_bp) : l.discount_amount ? discOther("egp", money(l.discount_amount), l.gross) : "";
  const most = ME.role === "owner" ? "" : ` (أقصى خصم لك ${pct(ME.max_discount_bp)}%)`;
  const f = {
    egp: `<label class="dfield"><input class="narrow" data-damt="${esc(l.id)}" inputmode="decimal" lang="en" value="${esc(amt)}" placeholder="0" autocomplete="off" aria-label="الخصم بالجنيه" title="${esc("الخصم بالجنيه" + most)}"> ج</label>`,
    pct: `<label class="dfield"><input class="narrow" data-disc="${esc(l.id)}" inputmode="decimal" lang="en" value="${esc(per)}" placeholder="0" autocomplete="off" aria-label="الخصم بالنسبة" title="${esc("الخصم بالنسبة" + most)}"> %</label>`,
  };
  const m = discMode();
  return `<span class="row nowrap disc2">${f[m]}${f[m === "egp" ? "pct" : "egp"]}</span>`;
}

// Codex on #490: a box/strip number being typed on one line survives a redraw caused by another line's save;
// kept only while that line's saved quantity is still the one the fields were drawn from
function keepTypedQty() {
  const cart = $("#posCart"), active = document.activeElement, kept = [];
  cart?.querySelectorAll("[data-qline]").forEach((box) => box.querySelectorAll("input").forEach((inp) => {
    if (inp.value !== inp.defaultValue || inp === active)
      kept.push({ line: box.dataset.qline, was: box.dataset.was, key: inp.hasAttribute("data-qp") ? "qp" : "qu",
                  value: inp.value, focus: inp === active, at: inp.selectionStart });
  }));
  return () => kept.forEach((k) => {
    const box = $(`[data-qline="${CSS.escape(k.line)}"]`, $("#posCart"));
    if (!box || box.dataset.was !== k.was) return;
    const inp = box.querySelector(`[data-${k.key}]`);
    inp.value = k.value;
    if (k.focus) { inp.focus(); try { inp.setSelectionRange(k.at, k.at); } catch { /* not a text field */ } }
  });
}

// the discount sits ON the name line (review on PR657: with a two-line name it was pushed to the bottom of the row
// and cut by the cart pane at 390x650). The lots stay on the line below: a clipped batch is acceptable, a clipped
// discount is not
function lineDiscount(l) {
  if (l.line_discount == null || !(l.discount > 0)) return "";
  return `<span class="line-note line-disc"><span>خصم</span> <bdi>${money(l.line_discount)}</bdi> <span>ج</span> <bdi>(${pct(l.line_discount_bp)}%)</bdi>${l.invoice_share ? ` <span>+ نصيبه من خصم الفاتورة</span> <bdi>${money(l.invoice_share)}</bdi>` : ""}</span>`;
}

// owner 10/12/2026 (the inspectors' test purchase): an item with a legal dispensing rule opens a full-screen red
// warning the cashier must close himself; the second warning comes on saving (renderFindings, reg_* findings)
// the red warning once per ingredient per invoice, for the sale screen and the exchange screen (Codex P2 on #789)
function regAlertFresh(s) {
  const dn = (s && s.dispensing_notes) || [];
  if (!s) return dn;
  POS.dnSeen ||= {};
  const seen = (POS.dnSeen[s.id] ||= new Set());
  const fresh = dn.filter((n) => !seen.has(n.ingredient));
  fresh.forEach((n) => seen.add(n.ingredient));
  if (fresh.length) regAlert(fresh);
  return dn;
}

function regAlert(notes) {
  let dlg = $("#regDlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "regDlg"; dlg.className = "reg-dlg"; document.body.append(dlg); }
  if (dlg.open) dlg.close();
  dlg.innerHTML = `<form method="dialog">
    <h2>⛔ تحذير: صنف ليه شروط صرف قانونية</h2>
    ${notes.map((n) => `<div class="reg-note"><h3><bdi>${esc(n.item || n.ingredient)}</bdi>${n.group ? ` — ${esc(n.group)}` : ""}</h3>
      ${n.injectable_banned ? `<p class="reg-ban">حقن: ممنوع صرفها من الصيدلية، تُصرف عن طريق منشأة طبية مرخصة بس</p>` : ""}
      <ul>${n.rules.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
      ${n.source ? `<p class="small">المرجع: ${esc(n.source)}</p>` : ""}</div>`).join("")}
    <p><b>قبل الحفظ هيتطلب منك تكتب بيانات الروشتة أو المريض.</b></p>
    <button class="btn danger" value="ok" autofocus>فهمت</button></form>`;
  dlg.showModal();
  dlg.querySelector("button").focus();
}

function renderCart(findings = null) {
  const s = SALE, canDisc = ME.max_discount_bp > 0 || ME.role === "owner";
  const restoreTyped = keepTypedQty();
  const restoreLines = keepInvoiceScroll("#posCart .invoice-lines");
  $("#posSafety").innerHTML = "";
  refreshTabLabel();
  const lastNo = Math.max(0, ...s.lines.map((l) => l.line_no));
  // U2-21: dispensing notes, shown once per invoice (a toast the first time) and kept as one line above the items
  const dn = regAlertFresh(s);       // owner 10/12/2026: the first warning, the moment the item enters the invoice
  POS.redrawing = true;              // the old fields leave the page: their focusout is not the cashier leaving them
  try { $("#posCart").innerHTML = `
    ${dn.length ? `<div class="badge b-err dnotes reg-strip" role="alert">${dn.map((n) => `⛔ <b>${esc(n.item || n.ingredient)}</b>${n.group ? ` (${esc(n.group)})` : ""}: ${esc(n.injectable_banned ? "حقن ممنوع صرفها من الصيدلية" : n.rules.join(" · "))}${n.source ? ` <span class="small">(${esc(n.source)})</span>` : ""}`).join("<br>")}</div>` : ""}
    ${s.lines.length > 1 ? `<p class="muted small">${s.line_order === "entry" ? "الأصناف بترتيب إدخالها" : "الأصناف مرتبة أبجديًا A→Z (أسرع في التحضير)"} — آخر صنف مُضاف عليه علامة ★ ورقم كل صنف هو ترتيب إدخاله</p>` : ""}
    <div class="tablewrap invoice-lines" tabindex="0" role="region" aria-label="أصناف فاتورة البيع"><table class="cart">
      <thead><tr><th>الصنف</th><th>الكمية</th><th>السعر</th><th>الصلاحية</th><th>خصم</th><th>الإجمالي</th><th><span class="sr">حذف</span></th></tr></thead>
      <tbody>${s.lines.map((l) => `<tr class="${l.problem ? "has-err" : ""} ${l.item.mark ? `m-${l.item.mark}` : ""} ${l.line_no === lastNo && s.lines.length > 1 ? "just-added" : ""}">
        <td><span class="lno" title="ترتيب الإدخال">${l.line_no === lastNo && s.lines.length > 1 ? "★" : ""}${l.line_no}</span> <span class="name-line">${lineDiscount(l)}<b>${itemHtml({ name_en: l.item.name_en, name_ar: l.item.name_ar })}</b></span> ${markChip(l.item.mark)}
          ${l.item.is_service ? `<span class="badge b-info">🛎 خدمة</span>` : ""}${l.item.hide_on_receipt ? `<span class="badge" title="لن يظهر اسمه في الإيصال">🙈</span>` : ""}${l.item.rx_required ? `<span class="badge b-err" title="يُصرف بوصفة طبية فقط">📋 وصفة طبية</span>` : ""}${l.item.misuse_risk ? `<span class="badge b-warn" title="يُساء استخدامه">⚠ سوء استخدام</span>` : ""}${l.item.sale_note ? `<span class="badge b-info" title="${esc(l.item.sale_note)}">📝 ${esc(l.item.sale_note.slice(0, 30))}</span>` : ""}
          ${l.problem ? `<span class="badge b-err">✕ ${l.problem === "no_price" ? "بدون سعر" : "الكمية غير متاحة"}</span>` : ""}
          ${invoiceCardButton("data-pos-card", l.id, posKey("item_card"))}
          ${l.item.stock != null ? `<div class="muted small">الرصيد: ${esc(fmtStock(l.item.stock, l.item))}</div>` : ""}
          <div class="line-notes">${l.item.batches?.length ? `<div class="muted small line-note"><span>التشغيلات:</span> ${l.item.batches.slice(0, 4).map((b) => `<span class="badge ${b.sells ? "b-ok" : ""}"><bdi>${esc((b.expiry_date || "—").slice(5, 7) ? `${b.expiry_date.slice(5, 7)}/${b.expiry_date.slice(0, 4)}` : "—")}</bdi> × <bdi>${esc(fmtStock(b.qty, l.item))}</bdi></span>`).join("")}${l.item.batches.length > 4 ? ` <bdi>+${l.item.batches.length - 4}</bdi>` : ""}</div>` : ""}</div>
          ${l.other_open_qty ? `<div class="badge b-info small" role="note">موجود في فاتورة مفتوحة تانية: ${esc(fmtStock(l.other_open_qty, l.item))}</div>` : ""}</td>
        <td><div class="qty"><button class="btn small secondary" data-minus="${esc(l.id)}" aria-label="نقص">−</button>
          <b>${qtyText(l.qty_base, l.item)}</b><button class="btn small secondary" data-plus="${esc(l.id)}" aria-label="زيادة">+</button></div>
          ${l.item.pack_size > 1 && !l.item.is_service ? `<div class="qty mix" data-qline="${esc(l.id)}" data-was="${l.qty_base}">
            <input class="qn" data-qp="${esc(l.id)}" inputmode="numeric" autocomplete="off" value="${Math.floor(l.qty_base / l.item.pack_size)}" aria-label="${esc(packName(l.item))}"> <span>${esc(packName(l.item))}</span> +
            <input class="qn" data-qu="${esc(l.id)}" inputmode="numeric" autocomplete="off" value="${l.qty_base % l.item.pack_size}" aria-label="${esc(unitName(l.item))}"> <span>${esc(unitName(l.item))}</span></div>` : ""}
          ${packAsk(l.item) && canFixPack()
            ? `<button type="button" class="btn small secondary" data-cart-pack="${esc(l.id)}">${PACK_QUESTIONS[packAsk(l.item)][0]}</button>` : ""}</td>
        <td class="num">${linePrice(l)}</td>
        <td>${l.allocations.map((a) => `<span class="badge ${l.near_expiry ? "b-warn" : "b-ok"}">${l.near_expiry ? "⚠ " : ""}${esc((a.expiry_date || "—").slice(0, 7))}</span>`).join(" ")}</td>
        <td>${l.discount_source === "contract" ? `<span class="chip" title="خصم التعاقد">🤝 ${pct(l.discount_bp)}%</span>` : canDisc ? discFields(l)
          : l.discount_amount ? `${money(l.discount_amount)} ج` : l.discount_bp ? `${pct(l.discount_bp)}%` : `<button class="btn small secondary" data-askdisc="${esc(l.id)}">خصم</button>`}${l.invoice_share ? `<div class="muted small" title="نصيبه من الخصم على الفاتورة">+ ${money(l.invoice_share)}</div>` : ""}</td>
        <td class="num"><b>${money(l.net)}</b></td>
        <td><button class="btn small danger" data-rm="${esc(l.id)}" aria-label="إزالة الصنف">✕</button></td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">امسح أول صنف</td></tr>`}</tbody>
    </table></div>`;
  } finally { POS.redrawing = false; }
  restoreLines();
  restoreTyped();
  posMark();
  syncQuick();
  const line = (id) => s.lines.find((l) => l.id === id);
  $("#posCart").querySelectorAll("[data-pos-card]").forEach((button) => button.addEventListener("click", () =>
    posInvoiceCard(line(button.dataset.posCard))));
  $("#posCart").querySelectorAll("[data-cart-pack]").forEach((button) => button.addEventListener("click", () =>
    withBusy(button, () => packFix(line(button.dataset.cartPack).item_id, null, packAsk(line(button.dataset.cartPack).item)))));
  const step = (l, q = l.qty_base) => qtyStep(q, l.item.pack_size);
  // UX-27: boxes and strips of one line in two fields; saved once the cashier leaves the pair (or Enter), so typing
  // the box then Tab to the strip is one change. The server re-checks the stock and refuses beyond it.
  $("#posCart").querySelectorAll("[data-qline]").forEach((box) => {
    const l = line(box.dataset.qline);
    const save = (back) => {
      const q = mixedQty(box.querySelector("[data-qp]").value, box.querySelector("[data-qu]").value, l.item.pack_size);
      if (q == null) { POS.saving = Promise.resolve(false); toast("الكمية غير صحيحة: اكتب عدد العلب وعدد الشرايط أرقام صحيحة", true); renderCart(); }
      else if (q !== l.qty_base) patchLine(l.id, { qty_base: q }).then(() => back && $("#posQ")?.focus());
      else if (back) $("#posQ")?.focus();
    };
    box.addEventListener("focusout", (e) => { if (!POS.redrawing && !box.contains(e.relatedTarget) && box.isConnected) save(false); });
    box.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("focus", () => inp.select());
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); inp.blur(); $("#posQ")?.focus(); } });
    });
  });
  // UX-27 review: a quantity typed in the line's fields and not saved yet is the base for + / −
  const typedQty = (l) => {
    const box = $(`[data-qline="${CSS.escape(l.id)}"]`, $("#posCart"));
    return (box && mixedQty(box.querySelector("[data-qp]").value, box.querySelector("[data-qu]").value, l.item.pack_size)) || l.qty_base;
  };
  $("#posCart").querySelectorAll("[data-plus]").forEach((b) => b.addEventListener("click", () => { const l = line(b.dataset.plus); const q = typedQty(l); patchLine(l.id, { qty_base: q + step(l, q) }); }));
  $("#posCart").querySelectorAll("[data-minus]").forEach((b) => b.addEventListener("click", async () => {
    const l = line(b.dataset.minus), q = typedQty(l), n = q - step(l, q);     // Codex on #490: the typed quantity's step
    if (n <= 0) { SALE = await api(`/api/sales/${SALE.id}/lines/${l.id}`, { method: "DELETE" }); renderCart(); renderSide(); }
    else patchLine(l.id, { qty_base: n });
  }));
  // UX-27 PR2: typing in one field fills the other; the typed one is what is saved (and remembered)
  const sendDisc = (id, mode, text) => {
    const body = discBody(mode, text);
    if (!body) { POS.saving = Promise.resolve(false); return toast(mode === "egp" ? "مبلغ الخصم غير صحيح" : "نسبة الخصم غير صحيحة", true); }
    return patchLine(id, body).then((ok) => { if (ok) setDiscMode(mode); return ok; });
  };
  [["damt", "egp", "disc"], ["disc", "pct", "damt"]].forEach(([key, mode, other]) => {
    $("#posCart").querySelectorAll(`[data-${key}]`).forEach((inp) => {
      const id = inp.dataset[key], l = line(id), twin = () => $(`[data-${other}="${CSS.escape(id)}"]`, $("#posCart"));
      inp.addEventListener("input", () => { if (twin()) twin().value = discOther(mode, inp.value, l.gross); });
      inp.addEventListener("change", () => sendDisc(id, mode, inp.value));
    });
  });
  $("#posCart").querySelectorAll("[data-askdisc]").forEach((b) => b.addEventListener("click", () => {
    const m = discMode();
    const v = discAsk(prompt(m === "egp" ? "الخصم بالجنيه (مثال 3)، أو نسبة (مثال 5%):" : "الخصم: نسبة (مثال 5) أو مبلغ بالجنيه (مثال 3ج):"), m);
    if (v) patchLine(b.dataset.askdisc, v).then((ok) => { if (ok) setDiscMode(v.discount_amount != null ? "egp" : "pct"); });
  }));
  $("#posCart").querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", async () => {
    SALE = await api(`/api/sales/${SALE.id}/lines/${b.dataset.rm}`, { method: "DELETE" }); renderCart(); renderSide();
  }));
  if (findings) { app.inert = false; renderFindings(findings); }
}

function chanOptions(kind, sel) {
  const list = CHANNELS.filter((c) => c.kind === kind);
  return list.length ? `<select data-ch>${list.map((c) => `<option value="${esc(c.id)}" ${c.id === sel ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select>` : "";
}

// U3-6: the chosen customer's usual items (last 6 months), one click adds his usual quantity
const usualShown = () => { try { return localStorage.getItem("posUsual") !== "0"; } catch { return true; } };
async function posUsual() {
  const box = $("#posUsual"), cid = SALE?.customer_id;
  // M-030: this read needs customers.manage. Without it the answer is 403 approval_required, which the screen turns
  // into an owner-PIN dialog nobody on this till can give, so the request is not made and the panel stays empty
  if (!box || !cid || !ME.permissions.includes("customers.manage")) return;
  const sale = SALE.id;
  // one request per customer and invoice, even while renderSide runs again before it answers (review of #419)
  if (POS.usual?.cid !== cid || POS.usual?.sale !== sale) {
    POS.usual = { cid, sale, items: api(`/api/customers/${cid}/usual`).then((r) => r.items) };
  }
  const mine = POS.usual;
  let all;
  try { all = await mine.items; } catch { if (POS.usual === mine) POS.usual = null; return; }
  if (SALE?.customer_id !== cid || SALE?.id !== sale || !$("#posUsual")) return;
  const items = all.slice(0, 8), show = usualShown();
  // owner 2/12: a button shows and hides them; shown at first, and the choice is remembered on this PC
  $("#posUsual").innerHTML = items.length ? `<p class="muted small">أدويته المعتادة (آخر 6 شهور): <button class="btn small secondary" id="usualTgl" type="button" aria-expanded="${show}">${show ? "اخفيها ▴" : "اظهرها ▾"}</button></p>${!show ? "" : items.map((x, i) =>
    `<button class="btn small secondary" data-usual="${i}" ${x.in_stock ? "" : "disabled title=\"مش متوفر\""}>＋ ${bidi(upperEn(x.name_en || x.name_ar || ""))}
      <span class="muted">${esc(fmtStock(x.last_qty || 1, x))}${x.in_stock && x.add_qty < (x.last_qty || 1) ? ` · المتاح ${esc(fmtStock(x.add_qty, x))}` : ""}${x.refill_days_left != null ? ` · ميعاده ${x.refill_days_left <= 0 ? "دلوقتي" : `بعد ${x.refill_days_left} يوم`}` : ""}</span></button>`).join("")}` : "";
  $("#usualTgl")?.addEventListener("click", () => {
    try { localStorage.setItem("posUsual", show ? "0" : "1"); } catch { /* per-viewer only */ }
    posUsual();
  });
  $("#posUsual").querySelectorAll("[data-usual]").forEach((b) => b.addEventListener("click", () => {
    const x = items[+b.dataset.usual], q = x.add_qty || x.last_qty || 1, ps = x.pack_size || 1;   // no more than in stock
    addItem({ ...x, id: x.item_id }, q % ps === 0 ? q / ps : 0, q % ps === 0 ? 0 : q);
  }));
}
// the invoice discount, the same two fields; its percent is of the lines after their own discounts (the server's base)
const invDiscBase = (s) => s.lines.reduce((a, l) => a + Math.max(0, l.net + (l.invoice_share || 0)), 0);
function invDiscFields(s) {
  const base = invDiscBase(s), share = s.lines.reduce((a, l) => a + (l.invoice_share || 0), 0);
  const amt = s.invoice_discount_amount ? money(s.invoice_discount_amount) : s.invoice_discount_bp ? money(share) : "";
  const per = s.invoice_discount_bp ? pct(s.invoice_discount_bp) : s.invoice_discount_amount ? discOther("egp", money(s.invoice_discount_amount), base) : "";
  const f = {
    egp: `<label class="dfield"><input id="posInvAmt" class="narrow" inputmode="decimal" lang="en" value="${esc(amt)}" placeholder="0" autocomplete="off" aria-label="خصم الفاتورة بالجنيه"> ج</label>`,
    pct: `<label class="dfield"><input id="posInvDisc" class="narrow" inputmode="decimal" lang="en" value="${esc(per)}" placeholder="0" autocomplete="off" aria-label="خصم الفاتورة بالنسبة"> %</label>`,
  };
  const m = discMode();
  return `<div class="row nowrap mt disc2" id="posInvDiscRow"><span class="f">خصم على الفاتورة</span>${f[m]}${f[m === "egp" ? "pct" : "egp"]}</div>`;
}

function renderSide() {
  const s = SALE, d = s.delivery || {};
  if (!POS.split) POS.parts = [];
  const remaining = dueNow(s) - POS.parts.reduce((a, p) => a + (p.amount || 0), 0);
  const rnd = dueNow(s) - s.total;                       // U2-14: the cash rounding of this payment
  const restoreSide = keepInvoiceScroll(POS_COMPACT.matches ? "#posDetails" : "#posSide .invoice-side-scroll");
  $("#posSide").innerHTML = `
    <div class="invoice-side-scroll">
    <section class="pos-customer">
      <div class="seg2" role="radiogroup" aria-label="نوع الفاتورة">
        <button class="${s.kind !== "delivery" ? "on" : ""}" data-kind="store">${s.kind !== "delivery" ? "✓ " : ""}في الصيدلية</button>
        <button class="${s.kind === "delivery" ? "on" : ""}" data-kind="delivery">${s.kind === "delivery" ? "✓ " : ""}توصيل للمنزل</button></div>
      ${s.hospital_store_on || s.stock_owner === "hospital" ? `<label class="f mt">مخزن البيع <select id="posStore" ${s.lines.length ? "disabled" : ""} title="${s.lines.length ? "امسح الأصناف الأول عشان تغيّر المخزن" : ""}">
        <option value="pharmacy" ${s.stock_owner !== "hospital" ? "selected" : ""}>الصيدلية</option>
        <option value="hospital:shibin" ${s.stock_owner === "hospital" && s.hikma_branch === "shibin" ? "selected" : ""}>مخزن مستشفى الحكمة – شبين</option>
        <option value="hospital:mitkhalaf" ${s.stock_owner === "hospital" && s.hikma_branch === "mitkhalaf" ? "selected" : ""}>مخزن مستشفى الحكمة – ميت خلف</option>
        ${s.stock_owner === "hospital" && !s.hikma_branch ? `<option value="hospital:" selected>مخزن مستشفى الحكمة (اختار الفرع)</option>` : ""}</select></label>
        ${s.stock_owner === "hospital" ? `<p class="badge b-warn">البيع من مخزن المستشفى، على حساب المستشفى</p>` : ""}` : ""}
      <label class="f mt">العميل ${s.kind === "delivery" ? "" : "(اختياري)"}
        <input id="posCust" placeholder="الاسم أو الموبايل أو الكود" value="${s.customer ? esc(s.customer.name) : ""}" autocomplete="off"></label>
      <div id="posCustRes" class="cands"></div>
    </section>
    <div class="pos-details ${POS.details ? "on" : ""}" id="posDetails">
    <section class="panel pos-invoice-details">
      ${s.customer ? `<p class="muted">رصيده ${money(s.customer.balance)} / حد الآجل ${money(s.customer.credit_limit)} <a href="#" id="custClear">إزالة العميل</a></p>
        ${s.customer.balance < 0 && s.lines.length && s.kind !== "delivery" ? `<p><button class="btn small" id="useCredit" type="button">💰 له رصيد ${money(-s.customer.balance)} ج — استخدمه في الفاتورة</button></p>` : ""}
        ${s.contract ? `<p><span class="chip">🤝 تعاقد ${esc(s.contract.name)}: محلي ${pct(s.contract.discount_local_bp)}% / مستورد ${pct(s.contract.discount_imported_bp)}%</span></p>` : ""}
        <div id="posUsual" class="usual"></div>` : `<p><a href="#" id="posCustNew">+ عميل جديد</a></p>`}
      ${s.kind === "delivery" ? `<div class="deliv">
        <label class="f">العنوان <input data-dl="address" value="${esc(d.address || "")}" autocomplete="off"></label>
        <label class="f">الهاتف <input data-dl="phone" inputmode="tel" value="${esc(d.phone || "")}" autocomplete="off"></label>
        <label class="f">مندوب التوصيل <input data-dl="courier" value="${esc(d.courier || "")}" autocomplete="off"></label>
        <label class="f">رسوم التوصيل (ج) <input data-dl="fee" type="number" min="0" step="0.5" value="${s.delivery_fee ? moneyInput(s.delivery_fee) : ""}" autocomplete="off"></label></div>` : ""}
      <div class="sum"><span>الإجمالي</span><b>${moneyParts(s.subtotal)}</b></div>
      ${s.lines.length ? invDiscFields(s) : ""}
      ${s.discount_total ? `<div class="sum ok"><span>خصم</span><b>${money(s.discount_total)}</b></div>` : ""}
      ${s.delivery_fee ? `<div class="sum"><span>رسوم التوصيل</span><b>${money(s.delivery_fee)}</b></div>` : ""}
      ${rnd ? `<div class="sum"><span>${posManual(s) != null ? "تقريب يدوي" : "تقريب النقدي"}</span><b>${rnd > 0 ? "+" : "−"}${money(Math.abs(rnd))}</b></div>` : ""}
      ${!POS.split && POS.method === "cash" && s.lines.length && manualRoundChoices(s.total, s.manual_rounding_limit).length ? `<div class="row mround"><span class="muted small">تقريب يدوي:</span>
        ${manualRoundChoices(s.total, s.manual_rounding_limit).map((d) => `<button type="button" class="btn small secondary ${posManual(s) === d ? "on" : ""}" data-mround="${d}">${money(s.total + d)} ج</button>`).join("")}
        ${posManual(s) != null ? `<button type="button" class="btn small secondary" data-mround="off">رجّع التقريب العادي</button>` : ""}</div>` : ""}
    </section>
    <section class="pos-advanced">
      ${POS.split ? `<h2>تقسيم الدفع</h2>${POS.parts.map((p, i) => `<div class="row part">
          <select data-pm="${i}">${METHODS.map(([m, t]) => `<option value="${m}" ${p.method === m ? "selected" : ""}>${t}</option>`).join("")}</select>
          ${["card", "transfer"].includes(p.method) ? chanOptions(p.method, p.channel_id).replace("data-ch", `data-pc="${i}"`) : ""}
          <input class="narrow" type="number" step="0.01" min="0" data-pa="${i}" value="${moneyInput(p.amount)}" autocomplete="off">
          <button class="btn small secondary" data-prm="${i}" aria-label="إزالة">✕</button></div>`).join("")}
        ${POS.parts.some((p) => p.method === "transfer") ? proofInput(s) : ""}
        <button class="btn small secondary" id="partAdd">+ طريقة دفع</button>
        <p class="badge ${remaining === 0 ? "b-ok" : "b-warn"} mt">${remaining === 0 ? "✓ الدفع كامل" : `⚠ المتبقي ${money(remaining)}`}</p>
        <p><a href="#" id="splitOff">رجوع لطريقة دفع واحدة</a></p>`
      : `${POS.method === "transfer" ? proofInput(s) : ""}
        ${POS.method === "cash" ? `
          ${s.customer ? `<label class="f" id="keepBox" hidden><input type="checkbox" id="keepChange"> خليها رصيد للعميل (الباقي يتسجل له في حسابه)</label>` : ""}
          <div id="noChange" hidden><button class="btn small secondary" id="noChangeBtn" type="button">🪙 مفيش فكة</button>
            <span class="muted small" id="noChangeHint" hidden>آخر تقفيل مفيهوش جنيهات فكة</span><div id="noChangeRes"></div></div>` : ""}
        <p><a href="#" id="splitOn">تقسيم الدفع (جزء نقدًا وجزء فيزا أو محفظة)</a></p>`}
      <div class="row rcpt">
        <label class="chk" title="${s.kind === "delivery" ? "التوصيل يطبع إيصالًا واحدًا تلقائيًا" : `اطبع إيصال لهذا البيع (${esc(posKey("receipt"))})`}"><input type="checkbox" id="posRcpt" ${receiptWanted(s, RCFG, POS.rcpt[s.id]) ? "checked" : ""} ${s.kind === "delivery" ? "disabled" : ""}> 🧾 إيصال <kbd>${esc(posKey("receipt"))}</kbd></label>
        ${s.kind !== "delivery" && POS.rcpt[s.id] == null && RCFG?.auto_receipt ? `<span class="muted small">تلقائي من ${money(RCFG.auto_receipt_min)} ج</span>` : ""}</div>
    </section>
    </div>
    </div>
    <div class="pos-bar">
      <div class="sum due"><span>المطلوب</span><b>${moneyParts(dueNow(s))}</b></div>
      <div class="paym">${METHODS.map(([m, t]) => `<button class="${!POS.split && POS.method === m ? "on" : ""}" data-m="${m}" ${POS.split ? "disabled" : m === "credit" && !s.customer ? "disabled title=\"اختر العميل أولًا\"" : ""}>${t}</button>`).join("")}</div>
      <div class="pos-tender">
        ${!POS.split && ["card", "transfer"].includes(POS.method) ? `<label class="f mt">${POS.method === "card" ? "فيزا عن طريق" : "أي محفظة"} ${chanOptions(POS.method, POS.channel)}</label>` : ""}
        ${(!POS.split && POS.method === "cash") || (POS.split && cashDueNow(s) > 0) ? `<label class="f mt">${POS.split ? "العميل دفع كاش" : "العميل دفع"} <input id="payGiven" type="number" step="0.01" min="0" class="big" placeholder="${money(cashDueNow(s))}" ${s.lines.length ? "" : 'disabled title="ضيف صنف الأول"'} autocomplete="off"></label>
          <div class="sum ok" id="changeBox" hidden><span>الباقي للعميل</span><b id="changeV"></b></div>` : ""}
      </div>
      <button type="button" class="btn small secondary" id="posDetailsToggle" aria-controls="posDetails" aria-expanded="${!!POS.details}">تفاصيل الفاتورة</button>
      <div class="invoice-actions">
        <button class="btn big" id="posDone" aria-keyshortcuts="${esc(posKey("done"))}" ${s.lines.length || pendingPosAdds(s.id).length ? "" : "disabled"}>إتمام البيع <kbd>${esc(posKey("done"))}</kbd></button>
      </div>
    </div>`;
  restoreSide();
  $("#posDetailsToggle").addEventListener("click", (e) => {
    POS.details = $("#posDetails").classList.toggle("on");
    e.currentTarget.setAttribute("aria-expanded", POS.details);
  });
  $("#posProof")?.addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api(`/api/sales/${SALE.id}/attachments`, { method: "POST", form: fd }); SALE.attachments = r.attachments;
      toast(r.duplicate_of ? `⚠ هذه الصورة نفسها مسجلة مع الفاتورة ${r.duplicate_of}` : "✓ تم حفظ صورة التحويل مع الفاتورة", !!r.duplicate_of); renderSide(); }
    catch (err) { toast(err.message, true); }
  });
  // U2-10 (owner: the screen froze on customer → «توصيل للمنزل»): one change at a time (the buttons are off while
  // it saves, so a second click cannot race the first), the chosen customer's phone and address fill the delivery,
  // and any error is shown instead of leaving the screen waiting
  const fillFromCustomer = async () => {
    const fill = {};
    if (SALE.kind === "delivery" && SALE.customer?.phone && !SALE.delivery?.phone) fill.phone = SALE.customer.phone;
    if (SALE.kind === "delivery" && SALE.customer?.address1 && !SALE.delivery?.address) fill.address = SALE.customer.address1;
    if (Object.keys(fill).length) SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { delivery: fill } });
  };
  document.querySelectorAll("#posSide [data-kind]").forEach((b) => b.addEventListener("click", async () => {
    if (POS.kindBusy || (b.dataset.kind === "delivery") === (SALE.kind === "delivery")) return;
    POS.kindBusy = true;
    document.querySelectorAll("#posSide [data-kind]").forEach((x) => { x.disabled = true; });
    try { SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { kind: b.dataset.kind } }); await fillFromCustomer(); }
    catch (er) { toast(er.message, true); }
    finally {
      if (POS_COMPACT.matches && SALE.kind === "delivery") POS.details = true;
      POS.kindBusy = false; renderSide(); refreshTabLabel();
    }
  }));
  // owner 04/12/2026: the store this invoice sells from (before its first item)
  $("#posStore")?.addEventListener("change", async (e) => {
    const [owner, branch] = e.target.value.split(":");
    e.target.disabled = true;
    try { SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { stock_owner: owner, ...(branch ? { hikma_branch: branch } : {}) } }); toast(owner === "hospital" ? "✓ الفاتورة دي من مخزن المستشفى" : "✓ الفاتورة دي من مخزن الصيدلية"); }
    catch (er) { toast(er.message, true); }
    renderSide();
  });
  document.querySelectorAll("[data-dl]").forEach((inp) => inp.addEventListener("change", async () => {
    const k = inp.dataset.dl, v = k === "fee" ? toPiasters(inp.value) || 0 : inp.value;
    POS.saving = (async () => {        // complete() waits for it: F9 typed in the address field (11/01)
      try { SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { delivery: { [k]: v } } }); if (k === "fee") renderSide(); return true; }
      catch (er) { toast(er.message, true); return false; }
    })();
    await POS.saving;
  }));
  $("#posCust").addEventListener("input", async (e) => {
    const v = e.target.value.trim(); if (v.length < 2) { $("#posCustRes").innerHTML = ""; return; }
    const cs = await api(`/api/customers?q=${encodeURIComponent(v)}`);
    $("#posCustRes").innerHTML = cs.map((c) => `<button class="btn small secondary" data-cust="${esc(c.id)}">${esc(c.name)}${c.name_alt ? ` / ${esc(c.name_alt)}` : ""}${c.phone ? ` — ${esc(c.phone)}` : ""}${c.estock_code != null ? ` <span class="muted">كود ${esc(c.estock_code)}</span>` : ""}</button>`).join("") || `<p class="muted">لا يوجد عميل بهذا الاسم</p>`;
    $("#posCustRes").querySelectorAll("[data-cust]").forEach((b) => b.addEventListener("click", async () => {
      try { SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { customer_id: b.dataset.cust } }); await fillFromCustomer(); }
      catch (er) { toast(er.message, true); }
      renderSide();
    }));
  });
  $("#custClear")?.addEventListener("click", async (e) => { e.preventDefault(); SALE = await api(`/api/sales/${SALE.id}`, { method: "PATCH", body: { customer_id: null } }); if (POS.method === "credit") POS.method = "cash"; renderSide(); });
  $("#posCustNew")?.addEventListener("click", (e) => { e.preventDefault(); newCustomerDialog(); });
  $("#posSide").querySelectorAll("[data-mround]").forEach((b) => b.addEventListener("click", () => {
    POS.manual ||= {};
    if (b.dataset.mround === "off") delete POS.manual[SALE.id];
    else POS.manual[SALE.id] = { total: SALE.total, d: +b.dataset.mround };
    const given = $("#payGiven")?.value || "";       // Codex on #492: the tender typed before stays, its change recalculated
    renderSide();
    const g = $("#payGiven");
    if (g && given) { g.value = given; g.dispatchEvent(new Event("input")); }
    g?.focus();
  }));
  const invDisc = async (mode) => {     // one discount on the whole invoice, spread over the lines (update 1)
    const typed = discBody(mode, $(mode === "egp" ? "#posInvAmt" : "#posInvDisc").value);
    if (!typed) {
      POS.saving = Promise.resolve(false);          // an invalid discount stops F9 too (Codex #400)
      return toast("الخصم غير صحيح", true);
    }
    const body = mode === "egp" ? { amount: typed.discount_amount } : { bp: typed.discount_bp };
    POS.saving = (async () => {          // complete() waits for it; false = not saved, the sale waits (Codex #400)
      try { SALE = await api(`/api/sales/${SALE.id}/invoice-discount`, { method: "PUT", body }); renderCart(); renderSide(); return true; }
      catch (er) { toast(er.message, true); renderSide(); return false; }
    })();
    if (await POS.saving) setDiscMode(mode);
  };
  [["#posInvAmt", "egp", "#posInvDisc"], ["#posInvDisc", "pct", "#posInvAmt"]].forEach(([sel, mode, other]) => {
    const inp = $(sel); if (!inp) return;
    inp.addEventListener("input", () => { if ($(other)) $(other).value = discOther(mode, inp.value, invDiscBase(SALE)); });
    inp.addEventListener("change", () => invDisc(mode));
  });
  document.querySelectorAll("[data-m]").forEach((b) => b.addEventListener("click", () => {
    POS.method = b.dataset.m; POS.channel = CHANNELS.find((c) => c.kind === POS.method)?.id || null; renderSide();
  }));
  $("#posSide [data-ch]")?.addEventListener("change", (e) => { POS.channel = e.target.value; });
  $("#payGiven")?.addEventListener("keydown", (e) => {      // U4-17: Enter here finishes the sale, like F9
    if (e.key !== "Enter" || e.ctrlKey) return;
    e.preventDefault();
    if (e.repeat || e.timeStamp - (POS.scanAt || -Infinity) < 150) return;
    if (e.target.validity?.badInput) {                       // «50..» reads as empty: never the exact amount
      toast("المبلغ الذي دفعه العميل ليس رقمًا صحيحًا: صحّحه أو امسحه", true);
      e.target.select();
      return;
    }
    const confirmButton = $("#posConfirm");
    if (confirmButton) confirmButton.focus();
    else complete();
  });
  $("#payGiven")?.addEventListener("input", (e) => {
    const g = toPiasters(e.target.value), ch = g - cashDueNow(s);          // a split payment: the cash part only
    $("#changeBox").hidden = !(g >= cashDueNow(s)); $("#changeV").textContent = money(ch);
    if ($("#keepBox")) $("#keepBox").hidden = !(g > cashDueNow(s) && g - cashDueNow(s) <= 5000);   // real change only (50 EGP)
    $("#noChange").hidden = !(ch > 0);
    $("#noChangeRes").innerHTML = "";
    if (!$("#noChange").hidden && !POS.noCoinsAsked) {          // the hint: from the last close, once per invoice
      POS.noCoinsAsked = true;
      api(`/api/sales/change-fill?change=0`).then((r) => { POS.noCoins = r.no_pound_coins; if ($("#noChangeHint")) $("#noChangeHint").hidden = !r.no_pound_coins; }).catch(() => {});
    } else if ($("#noChangeHint")) $("#noChangeHint").hidden = !POS.noCoins;
  });
  $("#noChangeBtn")?.addEventListener("click", async () => {       // U2-20: an item instead of the coins
    const given = toPiasters($("#payGiven").value), ch = given - dueNow(SALE);
    if (!(ch > 0)) return;
    try {
      const r = await api(`/api/sales/change-fill?change=${ch}&sale=${encodeURIComponent(SALE.id)}`);
      $("#noChangeRes").innerHTML = `${r.items.length ? `<p class="muted small">أصناف بسعر يناسب الباقي (${money(ch)} ج):</p>${r.items.map((it) => `<button class="btn small secondary" type="button" data-cf="${esc(it.id)}">${esc(it.name)} — ${money(it.price)} ج</button>`).join(" ")}` : `<p class="muted small">مفيش صنف متاح بسعر يناسب الباقي</p>`}`;
      $("#noChangeRes").querySelectorAll("[data-cf]").forEach((x) => x.addEventListener("click", () => {
        const it = r.items.find((i) => i.id === x.dataset.cf);
        if (!it) return;
        addItem({ id: it.id }, 1, 0).then(() => {      // the customer's money stays typed: the new change shows
          const g = $("#payGiven"); if (g) { g.value = moneyInput(given); g.dispatchEvent(new Event("input")); }
        });
      }));
    } catch (er) { toast(er.message, true); }
  });
  // manager 22/11: the customer's credit (a change he left) in one click, never more than his balance or the invoice;
  // the rest is cash, so the drawer expects only the cash really paid
  $("#useCredit")?.addEventListener("click", () => {
    const use = Math.min(-s.customer.balance, s.total), rest = s.total - use;
    POS.split = true;
    POS.parts = [{ method: "credit", amount: use }, ...(rest > 0 ? [{ method: "cash", amount: rest + roundNear(rest, s.rounding_step || 0) }] : [])];
    renderSide();
  });
  $("#splitOn")?.addEventListener("click", (e) => { e.preventDefault(); POS.split = true; POS.parts = [{ method: "cash", amount: s.total + roundNear(s.total, s.rounding_step || 0) }]; renderSide(); });
  $("#splitOff")?.addEventListener("click", (e) => { e.preventDefault(); POS.split = false; renderSide(); });
  $("#partAdd")?.addEventListener("click", () => { POS.parts.push({ method: "card", channel_id: CHANNELS.find((c) => c.kind === "card")?.id, amount: Math.max(0, remaining) }); renderSide(); });
  document.querySelectorAll("[data-pm]").forEach((x) => x.addEventListener("change", () => { const p = POS.parts[+x.dataset.pm]; p.method = x.value; p.channel_id = CHANNELS.find((c) => c.kind === x.value)?.id || null; renderSide(); }));
  document.querySelectorAll("[data-pc]").forEach((x) => x.addEventListener("change", () => { POS.parts[+x.dataset.pc].channel_id = x.value; }));
  document.querySelectorAll("[data-pa]").forEach((x) => x.addEventListener("change", () => { POS.parts[+x.dataset.pa].amount = toPiasters(x.value) || 0; renderSide(); }));
  document.querySelectorAll("[data-prm]").forEach((x) => x.addEventListener("click", () => { POS.parts.splice(+x.dataset.prm, 1); renderSide(); }));
  $("#posRcpt").addEventListener("click", (e) => {
    if (s.kind === "delivery") { e.preventDefault(); return; }
    POS.rcpt[s.id] = e.target.checked;              // an explicit choice for this sale, kept when the total changes
    e.target.closest(".rcpt").querySelector(".muted")?.remove();
  });
  $("#posDone").addEventListener("keydown", (e) => {          // a held Enter (key repeat) never presses it (U4-17 review)
    if ((e.key === "Enter" || e.key === " ") && (e.repeat || e.timeStamp - (POS.scanAt || -Infinity) < 150)) e.preventDefault();
  });
  $("#posDone").addEventListener("click", () => {
    const confirmButton = $("#posConfirm");
    if (confirmButton) confirmButton.focus();
    else complete();
  });
  posUsual();
}

// A real form instead of two prompt() boxes (device test 11/01): what was typed in the customer search
// fills the name or the phone, a refusal (a phone already used) stays on the form, and one click saves once.
function newCustomerDialog() {
  const typed = ($("#posCust")?.value || "").trim(), isPhone = /^[+\d\s-]{5,}$/.test(typed);
  const saleId = SALE.id;                          // the invoice this form belongs to, even if the save is slow
  const d = document.createElement("dialog"); d.id = "custNewDlg";
  d.innerHTML = `<form method="dialog" class="formgrid"><h2>عميل جديد</h2>
    <label class="f">اسم العميل <input name="name" lang="ar" maxlength="120" required autocomplete="off" value="${isPhone ? "" : esc(typed)}"></label>
    <label class="f">الموبايل (اختياري) <input name="phone" inputmode="tel" maxlength="20" autocomplete="off" value="${isPhone ? esc(typed) : ""}"></label>
    <label class="f">رقم تاني (اختياري) <input name="phone2" inputmode="tel" maxlength="20" autocomplete="off"></label>
    <label class="f">العنوان (اختياري) <input name="address1" lang="ar" maxlength="200" autocomplete="off" value="${esc(SALE?.kind === "delivery" ? SALE.delivery?.address || "" : "")}"></label>
    <p class="badge b-err" data-err hidden></p>
    <div class="row"><button class="btn" value="ok">حفظ واختيار العميل</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
  document.body.append(d);
  const f = d.querySelector("form"), err = d.querySelector("[data-err]"), ok = f.querySelector("[value=ok]");
  const [nameIn, phoneIn, addrIn, phone2In] = ["name", "phone", "address1", "phone2"].map((n) => f.elements.namedItem(n));
  const done = () => { d.close(); d.remove(); $("#posQ")?.focus(); };
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (ok.disabled) return;                          // saving: no second save, and no closing mid-save
    if (ev.submitter?.value === "cancel") { done(); return; }
    const body = { name: nameIn.value.trim(), phone: phoneIn.value.trim() || null, credit_limit: 0 };
    if (addrIn?.value.trim()) body.address1 = addrIn.value.trim();
    if (phone2In?.value.trim()) body.phone2 = phone2In.value.trim();
    if (!body.name) { nameIn.focus(); return; }
    ok.disabled = true;
    try {
      const c = await api("/api/customers", { method: "POST", body });
      SALE = await api(`/api/sales/${saleId}`, { method: "PATCH", body: { customer_id: c.id } });
      const fill = {};                                // like choosing an existing customer: fill only what is empty
      if (SALE.kind === "delivery" && body.phone && !SALE.delivery?.phone) fill.phone = body.phone;
      if (SALE.kind === "delivery" && body.address1 && !SALE.delivery?.address) fill.address = body.address1;
      if (Object.keys(fill).length) SALE = await api(`/api/sales/${saleId}`, { method: "PATCH", body: { delivery: fill } });
      done(); renderSide();
    } catch (er) { err.hidden = false; err.textContent = `✕ ${er.message}`; ok.disabled = false; }
  });
  d.addEventListener("cancel", (ev) => { ev.preventDefault(); if (!ok.disabled) done(); });
  d.showModal();
  (isPhone || !typed ? nameIn : phoneIn).focus();
}

function refreshTabLabel() {
  const t = document.querySelector(`.tab.on`);
  const kept = SALE && POS.tabs?.find((d) => d.id === SALE.id);
  if (kept) { kept.lines = SALE.lines.length; kept.kind = SALE.kind; }    // U4-24: the kept list stays true
  if (!t || !SALE) return;
  const n = (t.dataset.n ||= (t.firstChild.textContent.match(/\d+/) || ["1"])[0]);
  t.firstChild.textContent = `\n      فاتورة ${n}${SALE.kind === "delivery" ? " · توصيل" : ""} · ${SALE.lines.length ? `${SALE.lines.length} صنف` : "فارغة"}\n      `;
  if (I18N.on) trNode(t);
}

function renderFindings(findings) {
  const needs = (f) => ["override", "block", "acknowledge", "confirm"].includes(f.requires);
  const legal = findings.some((f) => f.code?.startsWith("reg_"));
  $("#posSafety").innerHTML = `<div class="panel mt ${legal ? "reg-gate" : ""}"><h2>${legal ? "⛔ تحذير قانوني قبل الحفظ: أصناف ليها شروط صرف" : "فحص السلامة الدوائية"}</h2>
    ${findings.map((f, i) => `<div class="mt ${f.code?.startsWith("reg_") ? "reg-item" : ""}"><span class="badge ${SEV[f.severity][1]}">${{ item_rx: "📋 بوصفة طبية فقط", item_misuse: "⚠ يُساء استخدامه", item_note: "📝 ملاحظة", item_recall_pending: "⚠ منشور سحب لم يُراجَع", reg_rx: "📋 بروشتة بس", reg_patient: "🪪 بيانات المريض", reg_quantity: "⛔ الكمية أكبر من المسموح", reg_repeat: "⛔ اتصرفله قريب", reg_injectable: "⛔ ممنوع من الصيدلية" }[f.code] || sevLabel(f.severity)}</span> ${esc(f.message)}
      ${f.requires === "forbid" ? `<p class="badge b-err">⛔ ممنوع قانونًا: عدّل الفاتورة، مفيش تأكيد يعدّيها</p>` : ""}
      ${f.source ? `<div class="muted">المرجع: ${esc(f.source.name)} ${esc(f.source.version)} ${esc(f.source.ref || "")}</div>` : ""}
      ${f.basis === "heuristic" ? `<div class="muted">تنبيه مبني على تشابه الأسماء</div>` : ""}
      ${needs(f) ? `<input class="mt" data-dec="${i}" placeholder="${f.requires === "confirm" ? esc(f.ask || "اكتب بيانات الروشتة") : f.requires === "acknowledge" ? "ملاحظة (اختياري) ثم تأكيد" : "اكتب سبب الاستمرار (يُسجَّل باسمك)"}" ${f.requires === "confirm" ? "required minlength=\"3\"" : ""} autocomplete="off">` : ""}</div>`).join("") || "<p>لا توجد تنبيهات</p>"}
    <button class="btn mt" id="posConfirm">تأكيد وإتمام البيع</button></div>`;
  $("#posConfirm").addEventListener("click", () => complete(findings));
  // الكاشير الرئيسي `desktop-gqgl6uf` 17/11 (S1): the panel opens under the cart; on a short window «إتمام البيع» seemed to do nothing.
  // Bring it into view and put the cursor where the cashier must act (first reason box, else the confirm button).
  $("#posSafety").scrollIntoView({ block: "center" });
  ($("#posSafety [data-dec]") || $("#posConfirm")).focus({ preventScroll: true });
}

// U2-14 (owner 22/11): card, wallet, transfer and credit are exact; only what is left for cash is rounded to the
// nearest step (ties up), as the server does
function roundNear(v, st) {
  if (!st || v <= 0) return 0;
  const r = v % st, d = 2 * r >= st ? st - r : -r;
  return v + d > 0 ? d : 0;                              // never rounds the cash part away
}
function cashRoundingOf(s, parts) {
  if (!parts.some((p) => p.method === "cash")) return 0;  // no cash, no rounding: card and credit are exact
  const nonCash = parts.filter((p) => p.method !== "cash").reduce((t, p) => t + (p.amount || 0), 0);
  return roundNear(s.total - nonCash, s.rounding_step || 0);
}
// UX-27 PR3 (owner 26/11, final): the cashier's own rounding of a single cash payment to the whole pound below or
// above, within the owner's small limit; the server checks it again. [] when off or nothing to round.
function manualRoundChoices(total, limit) {
  if (!(limit > 0) || !(total > 0)) return [];
  const down = Math.floor(total / 100) * 100 - total, up = Math.ceil(total / 100) * 100 - total;
  return [down, up].filter((d, i, a) => d !== 0 && Math.abs(d) <= limit && total + d > 0 && a.indexOf(d) === i);
}
// the chosen manual rounding, only while the invoice total is the one it was chosen for (a line changed: gone)
function posManual(s) {
  const m = POS.manual?.[s.id];
  return m && m.total === s.total && !POS.split && POS.method === "cash" && manualRoundChoices(s.total, s.manual_rounding_limit).includes(m.d) ? m.d : null;
}
// what the customer is asked for with the chosen payment (a single cash payment: the rounded total)
function dueNow(s) {
  if (POS.split) return s.total + cashRoundingOf(s, POS.parts);
  const manual = posManual(s);
  if (manual != null) return s.total + manual;
  return POS.method === "cash" ? s.total + roundNear(s.total, s.rounding_step || 0) : s.total;
}
// what the customer hands over in cash: the whole invoice for one cash payment, the cash part of a split payment
// (the card part never becomes change — the panel said «مفيش» for every split sale, manager/Codex 06/12)
function cashDueNow(s) {
  return POS.split ? POS.parts.filter((p) => p.method === "cash").reduce((t, p) => t + (p.amount || 0), 0) : dueNow(s);
}
function currentPayments() {
  if (POS.split) return POS.parts.filter((p) => p.amount > 0).map((p) => ({ method: p.method, amount: p.amount, channel_id: p.channel_id || null }));
  return [{ method: POS.method, amount: dueNow(SALE), channel_id: ["card", "transfer"].includes(POS.method) ? ($("#posSide [data-ch]")?.value || POS.channel) : null }];
}

// a discount still being typed (line or invoice): saved before completion like a delivery field (Codex #400)
const isDiscField = (el) => !!(el?.dataset?.disc || el?.dataset?.damt || el?.id === "posInvDisc" || el?.id === "posInvAmt");
async function complete(findings = null) {
  if (!SALE || !$("#posDone")) return;
  // A press while the last one is still working is kept, not thrown away. A refusal reloads the invoice and the
  // cashier's second press used to land inside that reload and vanish: the sale then never completed, and the
  // screen looked like a button that stopped working (manager, 06/12).
  if (POS.completing) { POS.again = { id: SALE?.id, version: SALE?.version, total: SALE?.total }; return; }
  POS.completing = true;
  POS.again = false;
  // Only a completion the server itself refused (or that failed on the way) may be pressed again for the cashier.
  // Every other way out of this press (an item that was not added, an edit that was not saved, a customer to
  // choose, a finding to answer) asks the cashier to look first, so the waiting press is dropped there (Codex P1
  // #674, rounds 3 and 4): a list of the paths that may replay, not of the ones that may not.
  POS.againOk = false;
  const btn = $("#posDone");
  // a second press sees that it is working: a button that looks dead is what the owner pressed twice (night 06/12)
  if (btn) { btn.disabled = true; btn.setAttribute("aria-busy", "true"); }
  const sid = SALE.id;
  try {
    // A delivery field or discount still being typed must dispatch its change before the till is frozen.
    posScanStop?.flush?.();                       // typing held back by the scan detector goes back first
    const active = document.activeElement;
    if (active?.dataset?.dl || active?.dataset?.pa || active?.closest?.("[data-qline]") || isDiscField(active)) active.blur();
    app.inert = true;
    // A barcode can be resolving while the cart is still empty. Wait for work started before F9.
    const added = await Promise.all(pendingPosAdds(sid));
    // a scan that never reached the invoice used to end the press with nothing on screen at all
    if (added.includes(false)) {          // the reason the scan gave stays in the sentence (D1)
      const why = String(POS.addFail || "صنف لم يُضف للفاتورة").replace(/[\s.،,]+$/u, "");   // a reason with its own full stop
      POS.addFail = null;
      POS.again = false;                  // the invoice is not what the cashier pressed on: a fresh press, never a replay (Codex P1 #674)
      toast(`لم يتم البيع — ${why}. راجع الفاتورة واضغط تاني`, true);
      return;
    }
    if (SALE?.id !== sid || !SALE.lines.length || !$("#posDone")) { POS.again = false; return; }
    while (await finishSale(findings, sid)) { /* retry with the reason the cashier entered */ }
  } catch (er) { toast(er.message, true); }
  finally {
    app.inert = false;
    POS.completing = false;
    const b = $("#posDone");                       // the same button, unless the screen was redrawn meanwhile
    if (b && b === btn) { b.disabled = SALE ? !(SALE.lines.length || pendingPosAdds(SALE.id).length) : false; b.removeAttribute("aria-busy"); }
    if (!document.activeElement?.closest(".pos") && !$("dialog[open]")) $("#posQ")?.focus();
    // the press that waited: honoured only if the server still has the invoice the cashier pressed on. The copy on
    // the screen can be the one from before the refusal (the reload after it failed, or never ran), and replaying
    // onto it sent the old total and left the cashier on «المدفوع لا يساوي المطلوب» with no way forward (reviewer,
    // 06/12). So the invoice is read again here, and a read that fails is never replayed.
    if (POS.again && !POS.againOk) POS.again = false;
    if (POS.again) {
      const waited = POS.again; POS.again = false;
      // the press belongs to the invoice it was made on: once that invoice is sold (or the screen moved to another
      // draft) it is dropped, never replayed onto the next invoice — that sold a second draft unasked (Codex P1 #674)
      if (SALE && $("#posDone") && waited.id != null && SALE.id === waited.id) {
        let now = null;
        try { now = await api(`/api/sales/${waited.id}`); } catch { now = null; }
        if (SALE?.id !== waited.id) { /* the cashier moved to another invoice while the invoice was being read */ }
        else if (!now) toast("راجع الفاتورة واضغط إتمام البيع تاني", true);
        else if (now.id !== waited.id || now.status !== "draft") { /* already sold or another invoice: nothing to replay */ }
        else if (now.version !== waited.version || now.total !== waited.total) {   // a price move does not bump the version
          SALE = now; renderCart(); renderSide();      // the new total on the screen, so the next press sells it
          toast("الفاتورة اتغيرت — راجع الإجمالي واضغط إتمام البيع تاني", true);
        } else setTimeout(() => {          // checked again when it runs: the screen must still be on that same invoice
          if (SALE?.id === waited.id && SALE.version === waited.version && SALE.total === waited.total && !POS.completing) complete();
        }, 0);
      }
    }
  }
}

async function finishSale(findings, sid) {
  app.inert = true;
  const saved = await POS.saving;
  if (SALE?.id !== sid || !$("#posDone")) return;
  if (saved === false) { POS.saving = null; return; }   // a field not saved: no sale at the old total (Codex #400)
  // The customer box is a search field: a name typed there and not chosen from the list changes nothing. The
  // invoice (its credit, its contract discount) would go to the customer chosen before while the screen shows
  // another name, so the sale waits until the box and the invoice say the same customer.
  const custBox = $("#posCust"), bare = (v) => String(v ?? "").replace(/\s+/g, "");
  if (SALE.customer && custBox && bare(custBox.value) !== bare(SALE.customer.name)) {
    toast(`الفاتورة مسجلة على العميل «${SALE.customer.name}» والمكتوب في خانة العميل غيره. اختر العميل من القائمة أو اضغط «إزالة العميل»، ثم أتمم البيع`, true);
    app.inert = false;
    custBox.focus();
    return;
  }
  const payments = currentPayments();
  if (!findings) {
    const r = await api(`/api/sales/${sid}/check`, { method: "POST", body: {} });
    if (SALE?.id !== sid || !$("#posDone")) return;
    const blocking = r.findings.filter((f) => ["override", "block", "acknowledge", "confirm", "forbid"].includes(f.requires));
    // launch day 21/11 (owner): only a real risk stops the sale; «no data» notes (no active ingredient, no
    // interaction list) and look-alike hints never ask for a click
    if (blocking.length || r.findings.some((f) => f.code === "item_recall_pending")) {   // a recall: always shown
      renderCart(r.findings); return;
    }
    findings = r.findings;
  }
  const decisions = {};
  let missing = null;
  document.querySelectorAll("input[data-dec]").forEach((inp) => {
    const f = findings[+inp.dataset.dec];
    if (!f) return;
    if (f.requires === "acknowledge") decisions[inp.dataset.dec] = inp.value || "تمت المراجعة";
    else if (inp.value.trim()) decisions[inp.dataset.dec] = inp.value.trim();
    else if (f.requires === "confirm") missing ||= inp;
  });
  if (findings.some((f) => f.requires === "forbid")) {          // the law's limit: say it here, no round trip
    toast("⛔ في الفاتورة صنف ممنوع بهذه الكمية أو قبل مرور المدة القانونية. عدّل الفاتورة أولًا", true);
    app.inert = false; return;
  }
  if (missing) {               // owner 10/12/2026: the prescription / patient is typed, never skipped
    toast(`⛔ ${missing.placeholder}`, true);
    app.inert = false; missing.focus(); return;
  }
  // F27: what the customer handed over — printed with the change due, never stored
  const gv = toPiasters($("#payGiven")?.value), given = Number.isFinite(gv) && gv > 0 ? gv : 0;
  // a typed amount below the cash part is a short tender, not a full payment (#324 M2-03)
  const cashPart = payments.filter((p) => p.method === "cash").reduce((t, p) => t + (p.amount || 0), 0);
  if (given && given < cashPart) {
    toast(`المبلغ الذي دفعه العميل أقل من المطلوب نقدًا. صحّح المبلغ أو قسّم الدفع (${money(given)} / ${money(cashPart)})`, true);
    app.inert = false;
    $("#payGiven")?.focus();
    return;
  }
  SALE.request_id = SALE.request_id || newKey();
  // «خليها رصيد للعميل»: the change he leaves is his credit, so no receipt says it is still due (Codex P2 on #424)
  const keepIt = !!$("#keepChange")?.checked && given > cashPart, shown = keepIt ? cashPart : given;
  // read before the request: completing the sale frees the payment choice, and with it the split parts
  const changeDue = POS.split ? cashPart : dueNow(SALE);   // the change is the cash part's: 60 card + 50 cash on 100 hands back 10
  try {
    const done = await api(`/api/sales/${sid}/complete`, { method: "POST",
      body: { payments, safety_decisions: decisions, version: SALE.version, request_id: SALE.request_id, cash_given: given, keep_change: keepIt,
              ...(posManual(SALE) != null ? { manual_rounding: posManual(SALE) } : {}),
              cost_reason: SALE.cost_reason || null, receipt: receiptWanted(SALE, RCFG, POS.rcpt[sid]), defer_devices: true } });
    delete POS.rcpt[sid]; POS.noCoinsAsked = false; posPayFree(sid);
    // what the panel keeps: read before the invoice is cleared from the screen
    // the change on the panel is the cash part's: 100 paid 60 card + 50 cash hands back 10, not 50 - 100
    const summary = { id: done.id, no: done.sale_no, total: SALE.total, given: shown, due: changeDue };
    try { sessionStorage.setItem("posLast", JSON.stringify({ id: done.id, no: done.sale_no })); } catch { /* this tab only */ }
    toast(`✓ تم البيع — فاتورة رقم ${done.sale_no}${done.kind === "delivery" ? (done.delivery?.cash_due ? ` (توصيل: ${money(done.delivery.cash_due)} ج نقدي مع مندوب التوصيل حتى يسلّمها)` : " (توصيل: مدفوعة من غير نقدي، مفيش فلوس مع المندوب)") : ""}`);
    if (SALE?.id === sid) SALE = null;
    try {
      if (location.hash.startsWith("#/pos")) await viewPos(true, sid);
    } catch {
      // the sale is saved; a screen that did not redraw must not be reported as a failed sale
      toast("تم البيع، لكن الشاشة لم تتحدث — افتح شاشة البيع من جديد", "warn", 8000);
    } finally {
      showSaleDone(summary);          // after the redraw, so it sits on the screen the cashier is looking at
      app.inert = false;
      $("#posQ")?.focus();
      // a device read that failed or timed out is not «… جاري تجهيز الإيصال»: the panel says the answer is missing
      showCheckoutDevices(done, shown).catch(() => {
        saleDoneReceipt("مفيش معلومات عن الطباعة — اضغط «اطبع الإيصال» لو العميل عايزه", done.id);
        checkoutDeviceNotice(done, "unknown", "unknown");
      });
    }
  } catch (er) {
    POS.againOk = er.code !== "safety_unresolved";   // the completion itself was refused: the waiting press may replay
    toast(er.message, true);
    app.inert = false;
    if (SALE?.id !== sid || !$("#posDone")) return;
    if (er.code === "safety_unresolved") renderCart(er.details.findings);
    if (er.code === "not_draft") { SALE = null; viewPos(); }
    // the invoice on the server is not the one on the screen (a price, a contract discount or the stock
    // moved, or it was edited elsewhere): show it again, the amount due included, before the next F9.
    // The side panel was left as it was, so the sale could complete at a total the cashier never saw.
    if (["price_changed", "payment_mismatch", "stale_version"].includes(er.code)) {
      try {
        const was = SALE.total;
        SALE = await api(`/api/sales/${SALE.id}`); renderCart(); renderSide();
        if (er.code === "payment_mismatch" && SALE.total !== was) toast("تغيّر إجمالي الفاتورة، راجع الإجمالي الجديد ثم أتمم البيع", true);
      } catch { /* the message is already shown */ }
    }
    if (er.code === "no_open_shift") $("#posShift").click();
    if (er.code === "at_cost_reason") {        // U2-33: down to cost only, by the owner or a manager, with a reason
      const why = (prompt(`${er.message}\n${(er.details?.lines || []).map((l) => l.name).join("، ")}`, "") || "").trim();
      if (why.length >= 3) { SALE.cost_reason = why; return true; }
    }
  }
}

// ------------------------------------------------------------------ the finished sale, kept on the screen
// Owner (night 06/12): «إتمام البيع» sometimes closed the screen with no confirmation and no receipt. A saved sale
// now ends on a panel that stays until the cashier moves on: the invoice number, the total, the change and what
// the printer and the drawer actually answered, with the receipt one press away. The toast alone lasts three
// seconds and the screen redraws to a new empty invoice, which is what looked like a close with nothing in it.
function saleDoneClose() { $("#saleDone")?.remove(); }
function saleDoneReceipt(text, saleId) {
  const at = $("#saleDoneRcpt"), box = at?.closest("#saleDone");
  if (!at) return;
  if (saleId && box && box.dataset.sale !== saleId) return;   // a late answer for another sale never lands here (D2)
  at.textContent = text;
}
function showSaleDone(sale) {
  saleDoneClose();
  const box = document.createElement("div");
  box.id = "saleDone"; box.className = "panel sale-done noprint"; box.dataset.sale = sale.id;
  box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite");
  const change = sale.given > 0 && sale.due != null ? sale.given - sale.due : 0;
  box.innerHTML = `<p class="sale-done-t">✓ تم البيع — فاتورة رقم <b>${esc(sale.no)}</b></p>
    <p class="muted small">الإجمالي ${money(sale.total)} ج${sale.given > 0 ? ` · دفع ${money(sale.given)} ج` : ""}${change > 0 ? ` · الباقي ${money(change)} ج` : ""}</p>
    <p class="small" id="saleDoneRcpt">… جاري تجهيز الإيصال</p>
    <div class="row"><button type="button" class="btn" id="saleDonePrint">🧾 اطبع الإيصال</button>
      <button type="button" class="btn secondary" id="saleDoneNew">فاتورة جديدة</button>
      <button type="button" class="link" id="saleDoneX">إغلاق</button></div>`;
  const at = $("#posCart") || $("#app");
  if (at) at.parentNode.insertBefore(box, at); else document.body.append(box);
  // printing v2: the receipt goes to the printer; a page is only the dialog's choice, never opened here
  $("#saleDonePrint").addEventListener("click", () => printDoc("receipt", sale.id, { given: sale.given }));
  $("#saleDoneNew").addEventListener("click", () => { saleDoneClose(); $("#posQ")?.focus(); });
  $("#saleDoneX").addEventListener("click", saleDoneClose);
  return box;
}
// what the panel says about the receipt: the printer's own answer, never a guess. "browser" is only the owner's
// own choice when the server says so: with no printer set up the answer is "browser" too, and a green tick there
// would tell the cashier the receipt went somewhere when nothing opened (reviewer, 06/12)
function receiptLine(receipt, drawer, browserOnPurpose) {
  const r = receipt === "sent" ? "✓ الإيصال اتبعت للطابعة"
    : receipt === "browser" ? (browserOnPurpose ? "✓ الإيصال فتح للطباعة من المتصفح" : "⚠ الطابعة غير مضبوطة — اضغط «اطبع الإيصال»")
    : receipt === "failed" ? "⚠ الإيصال لم يُطبع — اضغط «اطبع الإيصال»" : "مفيش إيصال مطلوب لهذه الفاتورة — تقدر تطبعه من هنا";
  const d = drawer === "sent" ? " · الدرج اتفتح" : drawer === "failed" ? " · افتح الدرج بـ F8 أو بالمفتاح" : "";
  return r + d;
}

const checkoutPrinted = new Set();
// The sale's receipt did not go to a printer (none set, or the printer refused): once per sale, ask instead of
// opening a page. "browser" chosen on purpose in the settings is the owner's own choice, so that one prints the page.
function offerReceiptPage(saleId, dv, given = 0) {
  if (!(dv?.receipt === "browser" || dv?.receipt === "failed") || checkoutPrinted.has(saleId)) return;
  if (checkoutPrinted.size >= 512) checkoutPrinted.delete(checkoutPrinted.values().next().value);
  checkoutPrinted.add(saleId);
  const pageUrl = `/receipt/${saleId}${given ? `?given=${given}` : ""}`;
  if (dv.receipt === "browser" && dv.browser_on_purpose) { printInFrame(pageUrl); return; }
  printChoiceDialog({ message: dv.message, noPrinter: dv.receipt === "browser", pageUrl, retry: () => printDoc("receipt", saleId, { given }) });
}
async function showCheckoutDevices(sale, given) {
  let dv = sale.devices;
  if (sale.devices_pending) {
    const end = Date.now() + 60000;
    try {
      while (!dv && Date.now() < end) {
        ({ devices: dv } = await api(`/api/sales/${sale.id}/devices`));
        if (!dv) await new Promise((resolve) => setTimeout(resolve, 300));
      }
    } catch { dv = null; }        // a device read that failed is an answer we do not have: the line below says so,
                                  // instead of leaving «… جاري تجهيز الإيصال» on the panel for good (Codex P2 #674)
  }
  // no device answer at all used to end here with nothing said — and after a 60 s poll that never got one it fell
  // through to «مفيش إيصال مطلوب», telling a cashier who asked for a receipt that he never asked (D5)
  if (!dv) {                       // say what is missing for the receipt, and still report the drawer's own result
    saleDoneReceipt("مفيش معلومات عن الطباعة — اضغط «اطبع الإيصال» لو العميل عايزه", sale.id);
    checkoutDeviceNotice(sale, "unknown", "unknown");
    return;
  }
  offerReceiptPage(sale.id, dv, given);          // printing v2's path: ask instead of opening a page
  saleDoneReceipt(receiptLine(dv?.receipt, dv?.drawer, dv?.browser_on_purpose), sale.id);
  checkoutDeviceNotice(sale, dv?.receipt || "unknown", dv?.drawer || "unknown", dv?.message);
}

function checkoutDeviceNotice(sale, receipt, drawer, message) {
  // every caller of this runs with the panel already on screen (showSaleDone comes first), so a drawer line gated
  // on the panel being absent is dead code — and it was the only warning that the drawer would not open (D4)
  const warn = [];
  if (receipt === "failed") warn.push(`⚠ الإيصال لم يُطبع مباشرة: ${message || ""} — لم تُفتح صفحة طباعة، فاطبع الفاتورة من المتصفح أو أعد من «اطبع إيصال آخر فاتورة»`);
  if (drawer === "failed") warn.push("⚠ أمر فتح الدرج لم يصل للطابعة — افتحه يدويًا (F8) أو بالمفتاح");
  if (drawer === "unsupported") warn.push("⚠ الطباعة من المتصفح لا تفتح الدرج — افتحه يدويًا أو اختر طابعة مباشرة من «البرنامج والنسخ الاحتياطي» ثم «طابعة الإيصال والدرج»");
  if (receipt === "unknown" || drawer === "unknown") warn.push("حفظ البيع تم، لكن نتيجة أمر الطباعة أو فتح الدرج غير متاحة");
  // QA-29: the sale IS saved: say that first; a printer or drawer problem is a yellow note, not a red failure
  if (warn.length) toast(`✓ اتحفظ البيع — فاتورة ${sale.sale_no}
${warn.join("\n")}`, "warn", 15000);
  else if (receipt === "sent" || drawer === "sent") toast(`فاتورة ${sale.sale_no}`
    + (receipt === "sent" ? " · أُرسل الإيصال للطابعة" : "") + (drawer === "sent" ? " · أُرسل أمر فتح الدرج" : ""));
}

// The open deliveries screen: the cash with the courier, and the paid ones on the road. One renderer for every way in
// (the sales screen's link and the shift screen's «كاش مع المندوب» line), so it is the same screen and never a copy
// (owner 10/12: he could not find the courier's invoices).
async function openDeliveries(host) {
    const can = (p) => ME.permissions.includes(p);      // its own check: the shift screen calls it too (Codex P2 on #757)
    const ds = (await api("/api/deliveries")).deliveries;
    const ST = { out: ["b-warn", "⚠ خرجت"], delivered: ["b-info", "ℹ تم التسليم — المبلغ لم يصل بعد"] };
    // B2 (owner 22/11): the courier carries CASH only. A delivery paid without cash is never in his hand-in list:
    // it is shown apart, on the road, closed with one press (nothing enters the drawer)
    const cashRows = ds.filter((d) => d.cash_due > 0), noCash = ds.filter((d) => !(d.cash_due > 0));
    const who = (d) => `<td><a href="#/sales/${esc(d.sale_id)}">${d.sale_no}</a></td><td>${esc(d.customer || "")} ${esc(d.address || "")} ${esc(d.phone || "")}</td><td>${esc(d.courier || "—")}</td>`;
    $(host).innerHTML = `<section class="panel"><h2>التوصيلات المفتوحة: فلوس مع المندوب</h2><table id="dlvCash"><thead><tr><th>فاتورة</th><th>العميل / العنوان</th><th>مندوب التوصيل</th><th>المبلغ معه</th><th>الحالة</th><th></th></tr></thead><tbody>
      ${cashRows.map((d) => `<tr>${who(d)}<td class="num">${money(d.cash_due)}</td><td><span class="badge ${ST[d.status][0]}">${ST[d.status][1]}</span></td>
        <td>${d.status === "out" ? `<button class="btn small secondary" data-dst="delivered" data-id="${esc(d.sale_id)}">تم التسليم</button>
          ${can("sales.void") ? `<a class="btn small secondary" href="#/sales/${esc(d.sale_id)}">العميل لغى الأوردر</a>` : ""}` : ""}
          <button class="btn small" data-dst="settled" data-id="${esc(d.sale_id)}">وصل المبلغ إلى الخزينة</button>
          ${can("sales.delivery_to_credit") && d.customer ? `<a class="btn small secondary" href="#/sales/${esc(d.sale_id)}">عميل آجل — حوّلها إلى حسابه</a>` : ""}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">مفيش فلوس مع المندوب</td></tr>`}</tbody></table>
      ${noCash.length ? `<h2 class="mt">في الطريق، مدفوعة من غير نقدي (مفيش فلوس مع المندوب)</h2><table id="dlvNoCash"><thead><tr><th>فاتورة</th><th>العميل / العنوان</th><th>مندوب التوصيل</th><th></th></tr></thead><tbody>
      ${noCash.map((d) => `<tr>${who(d)}<td><button class="btn small" data-dst="settled" data-id="${esc(d.sale_id)}">اتسلّمت — اقفلها</button>
        ${d.status === "out" && can("sales.void") ? `<a class="btn small secondary" href="#/sales/${esc(d.sale_id)}">العميل لغى الأوردر</a>` : ""}</td></tr>`).join("")}</tbody></table>` : ""}</section>`;
    document.querySelectorAll("[data-dst]").forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/api/sales/${b.dataset.id}/delivery`, { method: "POST", body: { status: b.dataset.dst } }); toast("تم التسجيل"); await openDeliveries(host); }
      catch (er) { toast(er.message, true); }
    }));
}

function bindPosExtras() {
  const can = (p) => ME.permissions.includes(p);
  $("#posShift").addEventListener("click", (e) => { e.preventDefault(); location.hash = "#/shift"; });
  $("#posKick")?.addEventListener("click", (e) => { e.preventDefault(); drawerDialog(); });
  // reprint the last sale of THIS tab (this till); never opens the drawer; one request at a time
  $("#posLast")?.addEventListener("click", async (e) => {
    e.preventDefault();
    const a = e.currentTarget, last = lastSale();
    if (!last || a.dataset.busy) return;
    a.dataset.busy = "1";
    try { await printDoc("receipt", last.id); }
    finally { delete a.dataset.busy; }
  });
  $("#posDeliv").addEventListener("click", async (e) => {
    e.preventDefault();
    await openDeliveries("#posSum");
  });

  $("#posSummary")?.addEventListener("click", async (e) => {
    e.preventDefault();
    const s = await api("/api/sales/summary");
    $("#posSum").innerHTML = `<div class="totals"><div>فواتير<b>${s.n}</b></div><div>مبيعات<b>${money(s.total)}</b></div>
      <div>نقدي<b>${money(s.cash)}</b></div><div>بطاقة<b>${money(s.card)}</b></div><div>تحويل<b>${money(s.transfer || 0)}</b></div><div>آجل<b>${money(s.credit)}</b></div>
      <div>مرتجع<b>${money(s.returns)}</b></div>${s.gross_profit_egp != null ? `<div>مجمل الربح<b>${esc(s.gross_profit_egp)}</b></div>` : ""}</div>`;
  });
}

// ------------------------------------------------------------------ shift: open, count the drawer, close, report
const DENOMS = [20000, 10000, 5000, 2000, 1000, 500, 100, 50, 25];
const denomLabel = (d) => (d >= 100 ? `${d / 100} جنيه` : d === 50 ? "نصف جنيه" : "ربع جنيه");
// Part 3 item 4: the day's checks at shift close (backup, stock, open drafts, transfers, expenses, returns,
// alerts) and the PC check (disk, database, clock, Windows). Read only; worst first.
const HEALTH_ICON = { ok: "✓", warn: "⚠", bad: "✕" }, HEALTH_BADGE = { ok: "b-ok", warn: "b-warn", bad: "b-err" };
async function dayHealth(el) {
  const r = await api("/api/health/day");
  const rows = (list) => list.map((c) => `<tr><td><span class="badge ${HEALTH_BADGE[c.status]}">${HEALTH_ICON[c.status]}</span></td><td><b>${esc(c.title)}</b></td><td>${esc(c.text)}</td></tr>`).join("");
  const bad = [...r.day, ...r.pc].filter((c) => c.status !== "ok").length;
  el.innerHTML = `<div class="row between"><h2>صحة اليوم والجهاز</h2><span class="badge ${bad ? "b-warn" : "b-ok"}">${bad ? `⚠ ${bad} محتاجين نظرة` : "✓ كله تمام"}</span></div>
    <table><tbody>${rows(r.day)}</tbody></table><h3 class="mt">الجهاز</h3><table><tbody>${rows(r.pc)}</tbody></table>`;
}
// U2-29: where a drawer difference usually comes from (the shift history, open or not)
function wireHunt() {
  $("#shHist")?.addEventListener("click", async (e) => {
    const sm = e.target.closest(".shSum");        // U3-8: the owner's summary, ready to copy (nothing is sent)
    if (sm) {
      try {
        const r = await api(`/api/cash/shifts/${sm.dataset.id}/owner-summary`);
        const ev = [
          ...r.voids.map((x) => ({ ...x, kind: "إلغاء" })),
          ...r.cash_refunds.map((x) => ({ ...x, kind: "مرتجع نقدي" })),
          ...(r.refund_payments || []).filter((x) => x.method !== "cash").map((x) => ({
            ...x, at: x.created_at, kind: REFUND_METHOD_LABELS[x.method] + (x.channel ? ` · ${x.channel}` : ""),
          })),
        ];
        $("#shHuntOut").innerHTML = `<section class="panel"><h3>ملخص للمالك</h3><textarea id="shSumT" rows="${Math.min(24, 10 + ev.length)}" readonly>${esc(r.text)}</textarea>
          <div class="row"><button class="btn" id="shSumCopy">انسخ</button><span class="muted">البرنامج مبيبعتش أي شيء: انسخه وابعته بنفسك.</span></div>
          <h4>الإلغاء والمرتجعات في الشيفت</h4>${ev.length ? `<div class="tablewrap"><table id="shSumEv"><thead><tr><th>النوع</th><th>الفاتورة</th><th>المبلغ</th><th>الوقت</th><th>مين</th><th>باعها</th><th>السبب</th></tr></thead><tbody>
          ${ev.map((x) => `<tr><td><span class="badge ${x.kind === "إلغاء" ? "b-err" : "b-warn"}">${esc(x.kind)}</span></td><td>${x.sale_id ? `<a href="#/sales/${esc(x.sale_id)}">${esc(x.sale_no)}</a>` : esc(x.sale_no)}</td>
            <td class="num">${money(x.amount)}</td><td>${esc(stamp(x.at))}</td><td>${esc(x.by || "")}</td><td>${esc(x.sold_by || "")}</td><td>${esc(x.reason || "")}</td></tr>`).join("")}</tbody></table></div>`
          : `<p class="muted">مفيش إلغاء ولا مرتجعات في الشيفت ده</p>`}
          <p><b>إجمالي اليوم ${esc(r.day_date)} (كل الشيفتات):</b> إلغاء ${r.day.voids} فاتورة بـ ${money(r.day.voids_total)} ج · مرتجع نقدي ${r.day.cash_refunds} بـ ${money(r.day.cash_refunds_total)} ج</p></section>`;
        $("#shSumCopy").addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(r.text); toast("اتنسخ"); } catch { $("#shSumT").select(); document.execCommand("copy"); toast("اتنسخ"); }
        });
      } catch (er) { toast(er.message, true); }
      return;
    }
    const b = e.target.closest(".shHunt"); if (!b) return;
    try {
      const h = await api(`/api/cash/shifts/${b.dataset.id}/hunt`), row = (x) => `<li>فاتورة ${x.sale_no}: الإجمالي ${money(x.total)}، نقدي ${money(x.paid_cash)}</li>`;
      $("#shHuntOut").innerHTML = `<section class="panel"><h3>دوّر على الفرق (${money(h.difference || 0)} ج)</h3><ul>${h.hints.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        ${h.fractions.length ? `<h4>فواتير فيها قروش (${money(h.fractions_piasters)} ج قروش)</h4><ul>${h.fractions.slice(0, 50).map(row).join("")}</ul>` : ""}
        ${h.noncash_drawer_open.length ? `<h4>دفع غير نقدي والدرج اتفتح</h4><ul>${h.noncash_drawer_open.map(row).join("")}</ul>` : ""}
        ${h.mismatch.length ? `<h4>النقدي مش زي اللي دخل الخزينة</h4><ul>${h.mismatch.map(row).join("")}</ul>` : ""}
        ${h.edited_after_payment.length ? `<h4>اتعدلت بعد الدفع</h4><ul>${h.edited_after_payment.map(row).join("")}</ul>` : ""}
        ${h.manual_openings.length ? `<h4>فتح الدرج من غير بيع</h4><ul>${h.manual_openings.map((m) => `<li>${esc(stamp(m.at))} ${esc(m.by_name || "")} — ${esc(m.reason || "")}</li>`).join("")}</ul>` : ""}
        ${h.movements.length ? `<h4>مرتجعات وإلغاء وصرف وإيداع</h4><ul>${h.movements.map((m) => `<li>${esc(stamp(m.created_at))} ${esc(m.by_name || "")}: ${money(m.amount)} ${esc(m.note || "")}</li>`).join("")}</ul>` : ""}</section>`;
    } catch (err) { toast(err.message, true); }
  });
}

async function viewShift(opts = {}) {
  let sh = null, unbound = "";
  try { sh = await api(opts.shift ? `/api/cash/shifts/${encodeURIComponent(opts.shift)}` : "/api/cash/current"); }
  catch (err) {
    if (err.code === "device_unbound") unbound = err.message;
    else if (err.code !== "not_found") throw err;
  }
  const seeAll = ME.permissions.includes("cash.see_expected"), keeps = ME.permissions.includes("cash.manage");
  const management = ["owner", "manager"].includes(ME.role);
  const shiftList = seeAll && (!unbound || management) ? await api("/api/cash/shifts") : { shifts: [] };
  const recent = shiftList.shifts;
  const accs = await moneyAccounts(true), drawer = accs.find((a) => a.id === "drawer");
  const lastFloat = opts.float ?? drawer?.balance;
  const deviceLink = `<a href="#/registers">هذا الجهاز</a>`;
  const totals = shiftList.drawer_totals?.registers?.length > 1
    ? `<div class="totals"><div>إجمالي الأدراج<b>${money(shiftList.drawer_totals.balance)} ج</b></div>
      ${shiftList.drawer_totals.registers.map((r) => `<div>${esc(r.register_name)}<b>${money(r.balance)} ج</b></div>`).join("")}</div>` : "";
  const hist = recent.length ? `<section class="panel" id="shHist"><div class="row between"><h2>آخر الشيفتات</h2>${reportTools("shifts")}</div>${totals}<table><thead><tr><th>الخزينة</th><th>من</th><th>إلى</th><th>أغلقها</th><th>المتوقع</th><th>المعدود</th><th>النتيجة</th><th></th></tr></thead><tbody>
    ${recent.map((r) => `<tr><td>${esc(r.register_name)}</td><td>${esc(stamp(r.opened_at))}</td><td>${r.closed_at ? esc(stamp(r.closed_at)) : `<span class="badge b-info">مفتوح</span>`}</td>
      <td>${esc(r.closed_by_name || "")}</td><td class="num">${r.status === "closed" ? money(r.expected_cash) : ""}</td><td class="num">${r.status === "closed" ? money(r.counted_cash) : ""}</td>
      <td>${r.status !== "closed" ? "" : !r.difference ? `<span class="badge b-ok">✓ مطابق</span>` : r.difference < 0 ? `<span class="badge b-err">✕ عجز ${money(-r.difference)}</span>` : `<span class="badge b-warn">⚠ زيادة ${money(r.difference)}</span>`}</td>
      <td>${r.status === "closed" ? `<button type="button" class="btn small secondary" data-print="shift" data-id="${esc(r.id)}">التقرير</button>${r.difference ? ` <button type="button" class="btn small secondary shHunt" data-id="${esc(r.id)}">دوّر على الفرق</button>` : ""} <button type="button" class="btn small secondary shSum" data-id="${esc(r.id)}">ملخص للمالك</button>` : management && !unbound && r.id !== sh?.id ? `<button type="button" class="btn small secondary" data-count-shift="${esc(r.id)}">عدّ الخزينة</button>` : ""}</td></tr>`).join("")}</tbody></table><div id="shHuntOut"></div></section>` : "";
  if (unbound) {
    app.innerHTML = `<section class="panel narrowpanel"><h1>الشيفت</h1><p class="badge b-warn">${esc(unbound)}</p><p>${deviceLink}</p></section>${hist}`;
    wireHist();
    wireHunt();
    return;
  }
  if (!sh) {
    // Owner 10/12: with no shift open the courier's invoices were only findable from the sales screen, and the shift
    // summary refuses while no shift is open (no_open_shift) — so the count comes straight from /api/deliveries.
    // The same line and the same screen the open shift shows, so the money is checked before the shift opens.
    let held = [];
    try { held = ((await api("/api/deliveries")).deliveries || []).filter((d) => d.cash_due > 0); } catch { held = []; }
    const heldWord = held.length === 1 ? "فاتورة" : held.length === 2 ? "فاتورتين" : held.length <= 10 ? "فواتير" : "فاتورة";
    const heldMoney = seeAll && held.length ? ` <span class="muted">(${money(held.reduce((t, d) => t + d.cash_due, 0))} ج)</span>` : "";
    const courierNoShift = `<p class="noprint" id="shDelivLine">${held.length
      ? `<a href="#" id="shDeliv"><span>كاش مع المندوب لكل الأدراج</span> — ${held.length === 2 ? "" : held.length + " "}${heldWord}</a>${heldMoney}`
      : `<span class="muted">مفيش كاش مع المندوب</span>`}</p><div id="shDelivBox"></div>`;
    app.innerHTML = `<section class="panel narrowpanel"><div class="row between"><h1>الشيفت</h1>${deviceLink}</div>${drawer?.register_name ? `<p>${esc(drawer.register_name)}</p>` : ""}${seeAll ? `<p class="noprint"><a href="#/money">الخزينة الرئيسية والحسابات</a></p>` : ""}<p class="badge b-warn">⚠ لا يوجد شيفت مفتوح — البيع النقدي متوقف</p>
      ${courierNoShift}
      <form id="shOpen" class="row mt"><label class="f">النقدية في الخزينة الآن (ج) <input name="v" type="number" step="0.25" min="0" value="${lastFloat != null ? moneyInput(lastFloat) : "0"}" class="big"></label>
      <button class="btn">افتح الشيفت</button></form></section>${hist}`;
    wireHist();
    wireHunt();
    $("#shDeliv")?.addEventListener("click", async (e) => { e.preventDefault(); await openDeliveries("#shDelivBox"); });
    $("#shOpen").addEventListener("submit", async (e) => {
      e.preventDefault();
      const openBody = { opening_cash: toPiasters(e.target.v.value) || 0 };
      const opened = (r) => {
        const w = r.opening_warning;
        if (w) {
          const d = money(Math.abs(w.difference)), f = money(w.float_left);
          toast(w.difference < 0
            ? `⚠ الشيفت فتح بأقل من الفكة المتبقية بـ${d} ج (الفكة المتبقية ${f} ج). الفرق مسجّل في الأوديت ووصل إشعار للمالك`
            : `⚠ الشيفت فتح بأكثر من الفكة المتبقية بـ${d} ج (الفكة المتبقية ${f} ج). الفرق مسجّل في الأوديت ووصل إشعار للمالك`, "warn", 8000);
        }
        else toast("✓ تم فتح الشيفت");
        viewShift();
      };
      try { opened(await api("/api/cash/open", { method: "POST", body: openBody })); }
      catch (err) {
        if (err.code === "deliveries_unchecked_open") {
          await openWithDeliveryOverride(openBody, err.details, err.message, opened);
          return;
        }
        toast(err.message, true);
      }    });
    return;
  }
  const k = sh.cash_by_kind || {};
  const moneyLink = seeAll ? `<p class="noprint"><a href="#/money">الخزينة الرئيسية والحسابات</a></p>` : "";
  // owner 10/12: the courier's invoices were only findable from the sales screen. The shift says how many invoices
  // carry cash and opens the same screen; with none it says so and stays plain text.
  const nCourier = sh.with_courier_count || 0;
  const courierWord = nCourier === 1 ? "فاتورة" : nCourier === 2 ? "فاتورتين" : nCourier <= 10 ? "فواتير" : "فاتورة";
  // the amount only when the summary carries it (a blind shift's summary has no with_courier at all), and the words
  // sit in their own span so the English screen translates them instead of a sentence with the numbers baked in
  const courierMoney = !sh.blind && sh.with_courier ? ` <span class="muted">(${money(sh.with_courier)} ج)</span>` : "";
  const courierLine = `<p class="noprint" id="shDelivLine">${nCourier
    ? `<a href="#" id="shDeliv"><span>كاش مع المندوب لكل الأدراج</span> — ${nCourier === 2 ? "" : nCourier + " "}${courierWord}</a>${courierMoney}`
    : `<span class="muted">مفيش كاش مع المندوب</span>`}</p><div id="shDelivBox"></div>`;
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الشيفت المفتوح — ${esc(sh.register_name)}</h1><span class="muted">من ${esc(stamp(sh.opened_at))}</span>${deviceLink}</div>${moneyLink}
    ${sh.blind ? `<p class="badge b-info">ℹ عُدّ النقدية في الخزينة فئةً فئة واكتب العدد. تظهر النتيجة بعد الإغلاق.</p>`
    : `<div class="totals"><div>البداية<b>${money(sh.opening_cash)}</b></div><div>مبيعات نقدي<b>${money(k.sale || 0)}</b></div>
      <div>مرتجع وإلغاء<b>${money((k.refund || 0) + (k.void || 0))}</b></div><div>تحصيل آجل<b>${money(k.customer_payment || 0)}</b></div>
      <div>مصروفات<b>${money(k.payout || 0)}</b></div>${sh.rounding_total ? `<div>منها تقريب النقدي<b>${money(sh.rounding_total)}</b></div>` : ""}<div>المتوقع في الخزينة<b>${money(sh.expected_cash)}</b></div>
      ${(sh.by_channel || []).map((c) => `<div>${c.method === "card" ? "بطاقة" : "تحويل"} — ${esc(c.channel)}
        <b>${money(c.amount - (c.refunded || 0))}</b>${c.refunded ? `<span>مبيعات ${money(c.amount)} · مرتجع ${money(c.refunded)}</span>` : ""}</div>`).join("")}
      ${sh.with_courier ? `<div>مع مندوب التوصيل لكل الأدراج<b>${money(sh.with_courier)}</b><span class="badge b-warn">⚠ لم تُسلَّم بعد</span></div>` : ""}</div>`}
    ${courierLine}
    ${sh.refund_payments?.length ? `<details class="mt"><summary>تفاصيل مبالغ المرتجعات</summary>
      <ul>${sh.refund_payments.map((p) => `<li>${p.kind === "estock_return" ? esc(p.note) : `فاتورة ${esc(p.sale_no)}`} — ${esc(refundParts([p]))}${p.kind === "kept_change_back" ? " (باقي كان سايبه رصيد ورجع له)" : ""}</li>`).join("")}</ul></details>` : ""}
    ${keeps && !opts.shift ? `<form id="shPay" class="row mt"><label class="f">مصروف من الخزينة (ج) <input name="a" type="number" step="0.25" min="0"></label>
      <label class="f grow">السبب <input name="n"></label><button class="btn secondary small">سجّل</button></form>` : ""}
  </section>
  ${ME.permissions.includes("cash.close") ? `<section class="panel" id="shHealth"><h2>صحة اليوم والجهاز</h2><p class="muted">بيتحسب…</p></section>` : ""}
  ${ME.permissions.includes("cash.close") ? `<form class="panel" id="shClose"><h2>إغلاق الشيفت — عدّ الخزينة</h2><p>${esc(sh.register_name)}</p>
    <table class="denoms"><thead><tr><th>الفئة</th><th>العدد</th><th>المبلغ</th></tr></thead><tbody>
    ${DENOMS.map((d) => `<tr><td>${denomLabel(d)}</td><td><input type="number" min="0" step="1" inputmode="numeric" data-d="${d}" class="narrow"></td><td class="num" id="dt${d}">0.00</td></tr>`).join("")}</tbody>
    <tfoot><tr><th>الإجمالي المعدود</th><th></th><th class="num big" id="dTotal">0.00</th></tr></tfoot></table>
    <label class="f mt">ملاحظة (اختياري) <input name="note"></label>
    <fieldset class="mt"><legend>الفلوس بعد التقفيل</legend>
      <label class="chk"><input type="checkbox" name="ho" ${keeps ? "" : "checked"}> ${keeps ? "هسلّم الفلوس لحد تاني (هيكتب الرقم السري بتاعه)" : "سلّم النقدية لمدير أو للمالك (هيكتب الرقم السري بتاعه)"}</label>
      <div class="row" id="shMove" ${keeps ? "" : ""}><label class="f">الفكة اللي هتفضل في الخزينة للشيفت الجاي (ج) <input name="fl" type="number" step="0.25" min="0" value="${moneyInput(sh.opening_cash)}"></label>
      ${accs.length ? `<label class="f">الباقي يتحول إلى <select name="to">${srcOptions(accs, "treasury", { drawer: false, outside: false })}</select></label>` : ""}</div>
      <p class="muted small">${keeps ? "لو مش هتسلّم لحد، الفلوس بتتحول باسمك." : "لو محدش استلم، الفلوس كلها بتفضل في الخزينة للشيفت الجاي."}</p>
      <div id="shSplit" class="muted small"></div></fieldset>
    <button class="btn big">إغلاق الشيفت وطباعة التقرير</button></form>` : ""}
  ${keeps ? `<details class="panel" id="shTarget"><summary><b>الفكة اللي تفضل في الخزينة (لكل فئة)</b></summary>
    <p class="muted">عند التقفيل البرنامج بيقولك تسيب إيه من كل فئة وتحوّل الباقي للخزينة الرئيسية.</p>
    <form class="row" id="shTargetF">${[["10000", "فئة 100"], ["5000", "فئة 50"], ["2000", "فئة 20"], ["1000", "فئة 10"], ["500", "فئة 5"], ["coins", "عملات (جنيه وأقل)"]]
      .map(([k, t]) => `<label class="f">${t} (ج) <input type="number" min="0" step="0.25" data-t="${k}" class="narrow"></label>`).join("")}
      <span id="shTargetSum" class="muted"></span><button class="btn secondary">احفظ</button></form></details>` : ""}
  ${hist}`;
  const recalc = () => {
    let t = 0;
    document.querySelectorAll("[data-d]").forEach((inp) => { const v = (+inp.value || 0) * +inp.dataset.d; t += v; $(`#dt${inp.dataset.d}`).textContent = money(v); });
    $("#dTotal").textContent = money(t);
    splitSoon();
  };
  // U2-30: which notes stay for the next shift and which go to the treasury, by the owner's target
  let splitT = null, lastSplit = null, splitSeq = 0;
  const splitSoon = () => { clearTimeout(splitT); lastSplit = null; splitSeq++; splitT = setTimeout(showSplit, 250); };
  async function showSplit() {
    const out = $("#shSplit"); if (!out) return;
    const den = {};
    document.querySelectorAll("[data-d]").forEach((inp) => { if (+inp.value) den[inp.dataset.d] = +inp.value; });
    if (!Object.keys(den).length) { out.innerHTML = ""; return; }
    const fc = $("#shClose");
    if (!keeps && fc?.ho && !fc.ho.checked) {       // nobody receives it: the close keeps everything in the drawer
      out.innerHTML = "<b>كل الفلوس هتفضل في الخزينة للشيفت الجاي</b> (محدش استلم)"; return;
    }
    try {
      const f0 = $("#shClose"), own = f0?.fl?.dataset.touched ? toPiasters(f0.fl.value) : null;
      // QA-31: an emptied box closes with the server's default float (the opening cash, or less): preview that one
      const emptied = !!f0?.fl?.dataset.touched && own == null;
      const seq = ++splitSeq;
      const sp = await api("/api/cash/float-preview", { method: "POST", body: { denominations: den, shift_id: sh.id,
        ...(own != null ? { float_left: own } : emptied ? { empty_float: true } : {}) } });
      if (seq !== splitSeq) return;                  // an older answer after an edit: the newer one decides
      lastSplit = sp;
      const lbl = (d) => `${+d / 100 >= 1 ? +d / 100 : `${+d} قرش`}`;
      const list = (o) => Object.entries(o).sort((a, b) => b[0] - a[0]).map(([d, n]) => `${lbl(d)} × ${n}`).join("، ") || "—";
      out.innerHTML = sp.exact === false ? `<b>سيب في الخزينة:</b> ${money(sp.float_left)} ج — مفيش فئات بتعمل المبلغ ده بالضبط، عدّها بإيدك<br><b>حوّل للخزينة الرئيسية:</b> ${money(sp.to_treasury)} ج`
        : `<b>سيب في الخزينة:</b> ${list(sp.keep)} = ${money(sp.float_left)} ج<br><b>حوّل للخزينة الرئيسية:</b> ${list(sp.move)} = ${money(sp.to_treasury)} ج${sp.short ? `<br>⚠ الفكة ناقصة ${money(sp.short)} ج عن المطلوب` : ""}`;
      if (sp.wanted != null && sp.float_left < sp.wanted)
        out.innerHTML += `<br>⚠ الفئات اللي عدّيتها ما تعملش فكة ${money(sp.wanted)} ج بالضبط، فهيفضل في الخزينة ${money(sp.float_left)} ج بس`;
      const f = $("#shClose"); if (f && f.fl && !f.fl.dataset.touched) f.fl.value = moneyInput(sp.float_left);
    } catch { out.innerHTML = ""; }
  }
  $("#shClose")?.fl?.addEventListener("input", (e) => { e.target.dataset.touched = "1"; splitSoon(); });
  $("#shClose")?.ho?.addEventListener("change", splitSoon);
  if ($("#shTargetF")) {
    const tf = $("#shTargetF"), sum = () => { let t = 0; tf.querySelectorAll("[data-t]").forEach((i) => { t += toPiasters(i.value) || 0; }); $("#shTargetSum").textContent = `الإجمالي ${money(t)} ج`; };
    api("/api/cash/float-target").then((t) => { tf.querySelectorAll("[data-t]").forEach((i) => { i.value = moneyInput(t[i.dataset.t] || 0); }); sum(); }).catch(() => {});
    tf.addEventListener("input", sum);
    tf.addEventListener("submit", async (e) => {
      e.preventDefault();
      const target = {}; tf.querySelectorAll("[data-t]").forEach((i) => { target[i.dataset.t] = toPiasters(i.value) || 0; });
      try { await api("/api/cash/float-target", { method: "POST", body: { target } }); toast("✓ اتحفظت"); splitSoon(); }
      catch (err) { toast(err.message, true); }
    });
  }
  $("#shDeliv")?.addEventListener("click", async (e) => { e.preventDefault(); await openDeliveries("#shDelivBox"); });

  wireHunt();
  document.querySelectorAll("[data-d]").forEach((inp) => inp.addEventListener("input", recalc));
  wireHist();
  if ($("#shHealth")) dayHealth($("#shHealth")).catch(() => { $("#shHealth").remove(); });
  function wireHist() {
    document.querySelectorAll("[data-count-shift]").forEach((b) => b.addEventListener("click", () => {
      viewShift({ shift: b.dataset.countShift }).catch((err) => toast(err.message, true));
    }));
    if (recent.length) wireTools("shifts", () => ({ title: "آخر الشيفتات", subtitle: "", el: $("#shHist"), sheets: [
    { name: "الشيفتات", columns: [Tx("الخزينة"), Tx("من"), Tx("إلى"), Tx("أغلقها"), M("المتوقع"), M("المعدود"), M("الفرق"), Tx("ملاحظة")],
      rows: recent.map((r) => [r.register_name, stamp(r.opened_at), r.closed_at ? stamp(r.closed_at) : "مفتوح", r.closed_by_name || "",
        r.expected_cash, r.counted_cash, r.difference, r.close_note || ""]) }] })); }
  $("#shPay")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/cash/movements", { method: "POST", body: { kind: "payout", amount: toPiasters(e.target.a.value), note: e.target.n.value } }); toast("تم التسجيل"); viewShift(); }
    catch (err) { toast(err.message, true); }
  });
  $("#shClose")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const den = {};
    document.querySelectorAll("[data-d]").forEach((inp) => { if (+inp.value) den[inp.dataset.d] = +inp.value; });
    if (!Object.keys(den).length && !confirm("لم تكتب أي فئة — أي أن الخزينة فارغة. هل تتابع؟")) return;
    if ((keeps || e.target.ho.checked) && Object.keys(den).length) {     // QA-31: say what stays and what moves before saving
      const countKey = () => JSON.stringify([...document.querySelectorAll("[data-d]")].map((i) => +i.value || 0))
        + `|${e.target.fl?.value}|${e.target.ho?.checked}`;
      const key = countKey();
      clearTimeout(splitT); if (!lastSplit) await showSplit();
      // Codex P2: a count edited while the preview loaded is never saved with the old numbers
      if (countKey() !== key) { toast("تغيّر العدد أثناء التأكيد: راجع الأرقام واضغط «إغلاق الشيفت» مرة أخرى", true); return; }
      if (lastSplit && !confirm(`هيفضل في الخزينة ${money(lastSplit.float_left)} ج، ويتحوّل للخزينة الرئيسية ${money(lastSplit.to_treasury)} ج. تكمّل التقفيل؟`)) return;
    }
    const f = e.target;
    // The owner's rule (07/12): the confirmation is its own question, asked before the close is sent, and a note
    // already written for another reason never stands in for it. The preview answers whether the float comes up
    // short, so the dialog opens first — and a cashier who says no sends nothing at all.
    let floatAck = false;
    if (Object.keys(den).length) {
      const own = (keeps || f.ho.checked) ? toPiasters(f.fl.value) : null;
      const pv = await api("/api/cash/float-preview", { method: "POST", body: { denominations: den, shift_id: sh.id,
        ...(own != null ? { float_left: own } : {}) } }).catch(() => null);
      if (pv && pv.short > 0) {
        const why = await askFloatReason({ short: pv.short, target: pv.target }, f.note.value || "");
        if (!why) return;                                   // no confirmation: no close
        f.note.value = why;
        floatAck = true;
      }
    }
    const showClosed = (r) => {
      const d = r.difference, moved = r.float_left != null ? r.counted_cash - r.float_left : null;
      app.innerHTML = `<section class="panel narrowpanel"><h1>تم إغلاق الشيفت</h1><p>${esc(r.register_name || sh.register_name)}</p>
        <p class="result ${!d ? "b-ok" : d < 0 ? "b-err" : "b-warn"}">${!d ? "✓ الخزينة مطابقة (مفيش فرق)" : d < 0 ? `✕ عجز ${money(-d)} ج` : `⚠ زيادة ${money(d)} ج`}</p>
        <div class="totals"><div>المتوقع<b>${money(r.expected_cash)}</b></div><div>المعدود<b>${money(r.counted_cash)}</b></div>
          ${moved != null ? `<div>اتحوّل من الخزينة<b>${money(moved)}</b></div><div>الفكة للشيفت الجاي<b>${money(r.float_left)}</b></div>` : ""}</div>
        ${r.float_short ? `<p class="result b-warn">⚠ الفكة للشيفت الجاي ناقصة ${money(r.float_short)} ج — المطلوب ${money(r.float_target)} ج، واتسجلت على الشيفت</p>` : ""}
        <div class="row mt"><button type="button" class="btn" data-print="shift" data-id="${esc(r.id)}">اطبع التقرير</button><button type="button" class="btn secondary" id="shNew">افتح شيفت جديدًا</button></div></section>`;
      // U2-26: the link pointed at this same screen and did nothing; open the new-shift form with the kept float
      $("#shNew").addEventListener("click", () => viewShift(opts.shift ? {} : { float: r.float_left ?? undefined }));
      printDoc("shift", r.id);                       // straight to the receipt printer; a dialog only if it cannot
    };
    const body = { shift_id: sh.id, denominations: den, note: f.note.value || null };
    if (floatAck) body.float_ack = true;
    if (keeps || f.ho.checked) Object.assign(body, { float_left: toPiasters(f.fl.value) ?? null, to_account: f.to?.value || null, handover: f.ho.checked });
    const sendClose = async (b) => showClosed(await api("/api/cash/close", { method: "POST", body: b }));
    try {
      await sendClose(body);
    } catch (err) {
      // Owner 10/12: the courier's cash refused the close. The owner or a manager may still close over it with a
      // written reason and his PIN, and the box takes both; the same close then goes again. Leaving the box at any
      // point writes nothing, so the drawer stays as it is and the shift stays open.
      if (err.code === "deliveries_unsettled") {
        await closeWithDeliveryOverride(body, err.details, err.message, showClosed);
        return;
      }
      // A close that leaves the next shift short of the float asks twice, and the owner's rule (07/12) is that the
      // confirmation and the reason are two things: the note the cashier already wrote for another reason (a
      // counting difference, say) never stands in for the confirmation. float_short_needs_ack is the confirmation
      // and it keeps that note; float_short_needs_reason is the words, when there are none. Either way the SAME
      // close goes again with both. Nothing was saved on the refused attempt (no status, no money), so the retry is
      // the first close, not a second one.
      if (err.code === "float_short_needs_ack" || err.code === "float_short_needs_reason") {
        const why = await askFloatReason(err.details, err.code === "float_short_needs_ack" ? body.note : "");
        if (!why) return;
        try { await sendClose({ ...body, note: why, float_ack: true }); } catch (again) { toast(again.message, true); }
        return;
      }
      toast(err.code === "difference_note_required" ? `${err.message} (الفرق ${money(err.details.difference)})` : err.message, true);
      if (err.code === "difference_note_required") f.note.focus();
    }
  });
}

// Owner 10/12: the close was refused because the courier still holds delivery cash (409 deliveries_unsettled). The
// exception is the owner's or the manager's — a written reason and his PIN — so one box takes both. Three steps, in
// this order, because the approval is bound to the exact body the server refused (method, path, key, bytes):
//   1. the same close with the reason in its note and a new key -> the same 409, and it now hands the challenge
//   2. /api/approvals/check with that challenge and his PIN     -> a token for this one action, 90 seconds
//   3. the same body, the same key, plus X-Approval             -> closed, audited, the owner told
// The reason has to be in the body BEFORE the PIN is checked: added afterwards it would come back approval_mismatch,
// which is why the box asks for both at once. Nothing is written before step 3, so leaving the box at any point
// leaves the shift open and the drawer untouched.
async function closeWithDeliveryOverride(body, details, refusal, showClosed) {
  let list = [];
  try { list = (await api("/api/approvers")).approvers; } catch { /* offline */ }
  if (!list.length) {
    toast("لا يوجد مالك أو مدير لديه رقم سري للموافقة — يضبط المالك رقمه من صفحة حسابي", true);
    return false;
  }
  let dlg = $("#delivWhy");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "delivWhy"; document.body.append(dlg); }
  const n = details?.count || 0;
  const cash = ME.permissions.includes("cash.see_expected") && details?.amount != null
    ? `<p class="small"><b>المبلغ مع المندوب</b> <span>${money(details.amount)} ج</span></p>` : "";
  dlg.innerHTML = `<form method="dialog" class="approve">
    <h2>تقفيل الشيفت وفيه كاش مع المندوب</h2>
    <p class="badge b-warn">⚠ ${esc(refusal)}</p>
    <p class="small"><b>عدد الفواتير</b> <span>${n}</span></p>${cash}
    <p class="muted small">الاستثناء بيتسجل باسم اللي وافق وسببه، وبيوصل إشعار للمالك، والشيفت بيفضل مفتوح لو ألغيت</p>
    <label class="f">سبب الإغلاق <input name="why" minlength="3" maxlength="120" required></label>
    <label class="f">من سيوافق <select name="who">${list.map((a) => `<option value="${esc(a.id)}">${esc(a.full_name)} — ${esc(a.role_name)}</option>`).join("")}</select></label>
    <label class="f">رقمه السري <input name="pin" type="password" inputmode="numeric" autocomplete="off" maxlength="6" required></label>
    <p class="badge b-err" data-err hidden></p>
    <div class="row mt"><button class="btn" value="ok">اعتماد وتقفيل الشيفت</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div>
  </form>`;
  dlg.showModal();
  dlg.querySelector("[name=why]").focus();
  return await new Promise((resolve) => {
    const form = dlg.querySelector("form");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const err = dlg.querySelector("[data-err]");
      const say = (text) => { err.hidden = false; err.textContent = `✕ ${text}`; };
      if (e.submitter?.value === "cancel") { dlg.close(); resolve(false); return; }
      let why = form.why.value.trim();
      const who = form.who.value, pin = form.pin.value.trim();
      if (why.length < 3) { say("اكتب سبب الإغلاق (٣ حروف على الأقل)"); form.why.focus(); return; }
      let stopped = false;
      const floatAgain = async (e) => {
        if (e.code !== "float_short_needs_ack" && e.code !== "float_short_needs_reason") return false;
        const short = await askFloatReason(e.details, why);
        if (!short) { stopped = true; say(e.message); return true; }
        why = short;
        return true;
      };
      const payload = { ...body, note: why };
      let key = newKey();
      for (let pass = 0; pass < 2; pass++) {
        if (pass) { payload.note = why; payload.float_ack = true; key = newKey(); }
        let challenge = null;
        try {
          showClosed(await api("/api/cash/close", { method: "POST", body: payload, _key: key }));
          dlg.close(); resolve(true); return;
        } catch (e1) {
          if (await floatAgain(e1)) { if (stopped) return; continue; }
          if (e1.code !== "deliveries_unsettled" || !e1.details?.challenge) { say(e1.message); return; }
          challenge = e1.details.challenge;
        }
        const r = await fetch("/api/approvals/check", { method: "POST", credentials: "same-origin",
          headers: { "X-Requested-With": "pharm", "Content-Type": "application/json", "X-Approver": who, "X-Approver-Pin": pin },
          body: JSON.stringify({ permission: details?.permission || "cash.close", method: "POST", path: "/api/cash/close", challenge }) });
        const d = await r.json().catch(() => ({}));
        if (!(r.ok && d.ok && d.token)) {
          say(!r.ok ? (d?.error?.message || "الرقم السري غير صحيح") : "الشخص الذي اخترته لا يملك هذه الصلاحية");
          form.pin.value = ""; form.pin.focus(); return;
        }
        APPROVAL = { id: who, action: "POST /api/cash/close", operation: key, token: d.token, until: Date.now() + Math.max(0, (d.expires_in || 90) - 5) * 1000 };
        try {
          const out = await api("/api/cash/close", { method: "POST", body: payload, _key: key });
          APPROVAL = null; dlg.close(); showClosed(out); resolve(true); return;
        } catch (e3) {
          APPROVAL = null;
          if (await floatAgain(e3)) { if (stopped) return; continue; }
          say(e3.message); return;
        }
      }
      say("مقدرناش نكمل: الفكة الناقصة وفواتير المندوب محتاجين إقرارين — راجع الفكة في الشاشة وأعد المحاولة");
    });
    dlg.addEventListener("cancel", () => resolve(false), { once: true });
  });
}

// Owner 10/12: the open is refused over a delivery the courier never marked «تم التسليم» (409
// deliveries_unchecked_open), and a guard with no way out shuts the shop: the only way left is to record a hand-over
// that never happened. The same exception the close has — the owner's or the manager's PIN and a written reason, an
// audit row and a notice — on the same three steps, because the approval is bound to the exact body.
async function openWithDeliveryOverride(body, details, refusal, opened) {
  let list = [];
  try { list = (await api("/api/approvers")).approvers; } catch { /* offline */ }
  if (!list.length) {
    toast("لا يوجد مالك أو مدير لديه رقم سري للموافقة — يضبط المالك رقمه من صفحة حسابي", true);
    return false;
  }
  let dlg = $("#openWhy");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "openWhy"; document.body.append(dlg); }
  dlg.innerHTML = `<form method="dialog" class="approve">
    <h2>فتح الشيفت وفواتير توصيل لسه ما اتسلمتش</h2>
    <p class="badge b-warn">⚠ ${esc(refusal)}</p>
    <p class="small"><b>عدد الفواتير</b> <span>${details?.count || 0}</span></p>
    <p class="muted small">الاستثناء بيتسجل باسم اللي وافق وسببه، وبيوصل إشعار للمالك، والشيفت بيفضل مقفول لو ألغيت</p>
    <label class="f">سبب الفتح <input name="why" minlength="3" maxlength="120" required></label>
    <label class="f">من سيوافق <select name="who">${list.map((a) => `<option value="${esc(a.id)}">${esc(a.full_name)} — ${esc(a.role_name)}</option>`).join("")}</select></label>
    <label class="f">رقمه السري <input name="pin" type="password" inputmode="numeric" autocomplete="off" maxlength="6" required></label>
    <p class="badge b-err" data-err hidden></p>
    <div class="row mt"><button class="btn" value="ok">اعتماد وفتح الشيفت</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div>
  </form>`;
  dlg.showModal();
  dlg.querySelector("[name=why]").focus();
  return await new Promise((resolve) => {
    const form = dlg.querySelector("form");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const err = dlg.querySelector("[data-err]");
      const say = (text) => { err.hidden = false; err.textContent = `✕ ${text}`; };
      if (e.submitter?.value === "cancel") { dlg.close(); resolve(false); return; }
      const why = form.why.value.trim(), who = form.who.value, pin = form.pin.value.trim();
      if (why.length < 3) { say("اكتب سبب الفتح (٣ حروف على الأقل)"); form.why.focus(); return; }
      const payload = { ...body, note: why }, key = newKey();
      let challenge = null;
      try {
        opened(await api("/api/cash/open", { method: "POST", body: payload, _key: key }));
        dlg.close(); resolve(true); return;
      } catch (e1) {
        if (e1.code !== "deliveries_unchecked_open" || !e1.details?.challenge) { say(e1.message); return; }
        challenge = e1.details.challenge;
      }
      const r = await fetch("/api/approvals/check", { method: "POST", credentials: "same-origin",
        headers: { "X-Requested-With": "pharm", "Content-Type": "application/json", "X-Approver": who, "X-Approver-Pin": pin },
        body: JSON.stringify({ permission: details?.permission || "cash.close", method: "POST", path: "/api/cash/open", challenge }) });
      const d = await r.json().catch(() => ({}));
      if (!(r.ok && d.ok && d.token)) {
        say(!r.ok ? (d?.error?.message || "الرقم السري غير صحيح") : "الشخص الذي اخترته لا يملك هذه الصلاحية");
        form.pin.value = ""; form.pin.focus(); return;
      }
      APPROVAL = { id: who, action: "POST /api/cash/open", operation: key, token: d.token, until: Date.now() + Math.max(0, (d.expires_in || 90) - 5) * 1000 };
      try {
        const out = await api("/api/cash/open", { method: "POST", body: payload, _key: key });
        APPROVAL = null; dlg.close(); opened(out); resolve(true);
      } catch (e3) { APPROVAL = null; say(e3.message); }
    });
    dlg.addEventListener("cancel", () => resolve(false), { once: true });
  });
}

// The float for the next shift came up short of the owner's target: the close asks once for the confirmation and
// once for the reason (three characters at least, the same rule a cash movement's reason has). `given` is the note
// the cashier already wrote: it is shown, kept, and sent back as the reason, so the confirmation never quietly
// replaces words that were already there. The caller sends the same close again with the answer, so the reason
// lands on the shift, the report and the paper.
function askFloatReason(details, given) {
  let dlg = $("#floatWhy");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "floatWhy"; document.body.append(dlg); }
  dlg.returnValue = "";
  const kept = (given || "").trim();
  dlg.innerHTML = `<form method="dialog" class="approve"><h2>${kept ? "تأكيد الفكة الناقصة" : "الفكة للشيفت الجاي ناقصة"}</h2>
    <p class="muted">الناقص ${money(details.short)} ج · المطلوب ${money(details.target)} ج</p>
    <label>${kept ? "سبب النقص — زي ما كتبته" : "سبب النقص"}<input name="why" minlength="3" maxlength="120" required></label>
    <p class="muted" data-err>اكتب 3 حروف على الأقل</p>
    <div class="row"><button class="btn" value="ok">${kept ? "أكّد وكمّل التقفيل" : "متابعة التقفيل"}</button>
      <button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
  if (kept) dlg.querySelector("[name=why]").value = kept;
  dlg.showModal();
  dlg.querySelector("[name=why]").focus();
  return new Promise((done) => {
    dlg.addEventListener("close", function once() {
      dlg.removeEventListener("close", once);
      const why = (dlg.querySelector("[name=why]").value || "").trim();
      done(dlg.returnValue === "ok" && why.length >= 3 ? why : "");
    });
  });
}

// ------------------------------------------------------------------ money accounts (F105): where the money is
let MONEY = null;                                   // {accounts, kinds, movement_kinds}, read once per screen
async function moneyAccounts(force = false) {
  if (!ME.permissions.includes("cash.see_expected")) return [];
  if (!MONEY || force) MONEY = await api("/api/money/accounts");
  return MONEY.accounts;
}
const isOwnerMe = () => ME.role === "owner";
// a payout source: the drawer, a money account (with its balance), or outside the program's accounts
function srcOptions(accs, sel, { drawer = true, outside = true, ownerOutside = false } = {}) {
  const o = [];
  if (sel === "treasury") sel = (accs.find((a) => a.kind === "treasury") || {}).id || (drawer ? "drawer" : sel);
  if (drawer) o.push(`<option value="drawer" ${sel === "drawer" ? "selected" : ""}>من خزينة الشيفت</option>`);
  for (const a of accs) {
    if (a.id === "drawer" || !a.is_active) continue;
    o.push(`<option value="${esc(a.id)}" ${sel === a.id ? "selected" : ""}>${esc(a.name)} — ${money(a.balance)} ج</option>`);
  }
  if (outside && (!ownerOutside || isOwnerMe())) {
    o.push(`<option value="outside" ${sel === "outside" ? "selected" : ""}>${isOwnerMe() ? "من خارج حسابات البرنامج (من جيبي)" : "من جيبي (ينتظر موافقة المالك)"}</option>`);
  }
  return o.join("");
}
const srcName = (e) => e.account || (e.paid_from === "drawer" ? "خزينة الشيفت" : "من خارج الحسابات");
const MV_SIGN = (a) => (a < 0 ? `<span class="err">− ${money(-a)}</span>` : `<span class="ok">+ ${money(a)}</span>`);

async function viewMoney() {
  const accs = await moneyAccounts(true), owner = isOwnerMe(), canM = ME.permissions.includes("cash.manage");
  const drawers = MONEY.drawer_totals?.registers;
  const total = accs.reduce((x, a) => x + (a.id === "drawer" && drawers ? MONEY.drawer_totals.balance : a.balance || 0), 0);
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الخزينة الرئيسية والحسابات</h1><a href="#/reconcile">مطابقة أرصدة الموردين والعملاء</a>${ME.permissions.includes("balances.correct") ? ` · <a href="#/opening-fix">تصحيح الأرصدة بعد النقل</a>` : ""}</div>
    <div class="totals"><div>كل الفلوس في البرنامج<b>${money(total)} ج</b><span>عدد الأماكن: ${accs.length}</span></div></div>
    <table><thead><tr><th>المكان</th><th>النوع</th><th>الرصيد</th><th></th></tr></thead><tbody>
    ${accs.map((a) => `<tr><td><b>${esc(drawers?.length > 1 ? a.register_name || a.name : a.name)}</b>${a.is_active ? "" : ` <span class="badge b-plain">موقوف</span>`}${a.allow_negative ? ` <span class="chip">مسموح بالسالب</span>` : ""}</td>
      <td>${a.id === "drawer" ? (a.shift_open ? "الشيفت مفتوح" : "الفكة من آخر شيفت") : esc(a.kind_label || "")}</td>
      <td class="num"><b>${money(a.balance)}</b></td>
      <td class="row">${a.id === "drawer" ? `<a href="#/shift">الشيفت</a>` : `<a class="btn small secondary" href="#/money/${esc(a.id)}">كشف الحساب</a>
        ${canM && a.is_active ? `<button class="btn small secondary" data-count="${esc(a.id)}" data-name="${esc(a.name)}" data-bal="${a.balance}">جرد الحساب</button>` : ""}`}</td></tr>`).join("")}</tbody></table>
    ${drawers?.length > 1 ? `<div class="totals"><div>إجمالي الأدراج<b>${money(MONEY.drawer_totals.balance)} ج</b></div>
      ${drawers.map((r) => `<div>${esc(r.register_name)}<b>${money(r.balance)} ج</b></div>`).join("")}</div>` : ""}
    <div id="mCount"></div></section>
  ${canM ? `<div class="grid2"><form class="panel" id="mTr"><h2>تحويل بين الحسابات</h2>
      <label class="f">من <select name="from">${srcOptions(accs, "drawer", { outside: false })}</select></label>
      <label class="f">إلى <select name="to">${srcOptions(accs, "treasury", { outside: false })}</select></label>
      <label class="f">المبلغ (ج) <input name="a" type="number" step="0.01" min="0" required></label>
      <label class="f">ملاحظة <input name="n" placeholder="مثال: توريد من الخزينة للخزينة الرئيسية"></label><button class="btn mt">حوّل</button></form>
    <form class="panel" id="mOwn"><h2>مسحوبات وإيداع المالك</h2>
      <div class="seg2 small"><button type="button" class="on" data-ok="owner_withdrawal">✓ مسحوبات</button><button type="button" data-ok="owner_deposit">إيداع</button></div>
      <label class="f mt">الحساب <select name="acc">${srcOptions(accs, "treasury", { outside: false })}</select></label>
      <label class="f">المبلغ (ج) <input name="a" type="number" step="0.01" min="0" required></label>
      <label class="f">ملاحظة <input name="n"></label><button class="btn mt">سجّل</button>
      <p class="muted">المسحوبات والإيداع ليست مصروفات: لا تدخل في حساب الربح.</p></form></div>` : ""}
  ${owner ? `<form class="panel row" id="mNew"><h2 class="grow">حساب جديد</h2>
      <label class="f">الاسم <input name="name" required placeholder="مثال: اتصالات كاش"></label>
      <label class="f">النوع <select name="kind">${Object.entries(MONEY.kinds).filter(([k]) => k !== "treasury").map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("")}</select></label>
      <button class="btn small">أضف</button></form>` : ""}
  <section class="panel" id="mSum"><div class="row between"><h2>الفلوس راحت فين</h2>${reportTools("msum")}</div>
    <div class="row noprint">${rangeBar("mRange", "month")}<div class="seg2 small" id="mBy"><button type="button" class="on" data-by="day">✓ يومي</button><button type="button" data-by="month">شهري</button></div></div>
    <div id="mSumBox"></div></section>`;
  let ok = "owner_withdrawal", by = "day", sum = null, range = null;
  document.querySelectorAll("[data-ok]").forEach((b) => b.addEventListener("click", () => {
    ok = b.dataset.ok;
    document.querySelectorAll("[data-ok]").forEach((x) => { x.classList.toggle("on", x === b); x.textContent = (x === b ? "✓ " : "") + (x.dataset.ok === "owner_withdrawal" ? "مسحوبات" : "إيداع"); });
  }));
  document.querySelectorAll("[data-count]").forEach((b) => b.addEventListener("click", () => {
    $("#mCount").innerHTML = `<form class="panel mt" id="mCountF"><h2>جرد: ${esc(b.dataset.name)}</h2>
      <p class="muted">اكتب المبلغ الحقيقي (المعدود في الخزينة الرئيسية، أو رصيد البنك أو المحفظة). — رصيد البرنامج: ${money(+b.dataset.bal)} ج</p>
      <div class="row"><label class="f">المبلغ الحقيقي (ج) <input name="c" type="number" step="0.01" required></label>
      <label class="f grow">سبب الفرق (لازم لو فيه فرق) <input name="r"></label><button class="btn">سجّل الجرد</button></div></form>`;
    $("#mCountF").addEventListener("submit", async (e) => {
      e.preventDefault();
      await withBusy(e.target.querySelector("button"), async () => {
        try {
          const r = await api(`/api/money/accounts/${b.dataset.count}/count`, { method: "POST", body: { counted: toPiasters(e.target.c.value), reason: e.target.r.value || null } });
          toast(!r.difference ? "✓ الحساب مطابق" : r.against_old_program ? `✓ فرق عن البرنامج القديم: ${money(r.difference)} ج` : `✓ تم تسجيل الفرق: ${money(r.difference)} ج`);
          viewMoney();
        } catch (err) { toast(err.message, true); if (err.code === "reason_required") e.target.r.focus(); }
      });
    });
  }));
  $("#mTr")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    await withBusy(f.querySelector("button"), async () => {
      try { await api("/api/money/transfer", { method: "POST", body: { from: f.from.value, to: f.to.value, amount: toPiasters(f.a.value), note: f.n.value || null } }); toast("✓ تم التحويل"); viewMoney(); }
      catch (err) { toast(err.message, true); }
    });
  });
  $("#mOwn")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    await withBusy(f.querySelector("button:not([type=button])"), async () => {
      try { await api("/api/money/owner", { method: "POST", body: { account: f.acc.value, kind: ok, amount: toPiasters(f.a.value), note: f.n.value || null } }); toast("✓ تم التسجيل"); viewMoney(); }
      catch (err) { toast(err.message, true); }
    });
  });
  $("#mNew")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/money/accounts", { method: "POST", body: { name: e.target.name.value, kind: e.target.kind.value } }); toast("✓ تمت الإضافة"); viewMoney(); }
    catch (err) { toast(err.message, true); }
  });
  const load = async () => {
    sum = await api(`/api/money/summary?from=${range[0]}&to=${range[1]}&by=${by}`);
    $("#mSumBox").innerHTML = `<p><b>${subSpan(sum.from, sum.to)}</b> — الدخل: ${money(sum.total_in)} ج · الخرج: ${money(sum.total_out)} ج</p>
      ${sum.periods.map((p) => `<div class="panel sub"><div class="row between"><h3>${esc(p.period)}</h3><span>الدخل: <b class="ok">${money(p.in)}</b> · الخرج: <b>${money(p.out)}</b> · الصافي: <b>${money(p.net)}</b></span></div>
        <table><thead><tr><th>البيان</th><th>دخل</th><th>خرج</th></tr></thead><tbody>
        ${p.by_kind.map((k) => `<tr class="${k.flow ? "" : "muted"}"><td>${esc(k.label)}${k.flow ? "" : " <small>(بين أماكن الصيدلية أو رصيد قديم، مش دخل ولا مصروف)</small>"}</td><td class="num">${k.in ? money(k.in) : ""}</td><td class="num">${k.out ? money(k.out) : ""}</td></tr>`).join("")}</tbody></table>
        <p class="muted small">${p.by_place.map((x) => `${esc(x.place)}: +${money(x.in)} / −${money(x.out)}`).join(" · ")}</p></div>`).join("") || `<p class="muted">لا توجد حركة في هذه الفترة</p>`}`;
  };
  const get = wireRange("mRange", (f, t) => { range = [f, t]; load().catch((e) => toast(e.message, true)); });
  range = get();
  document.querySelectorAll("[data-by]").forEach((b) => b.addEventListener("click", () => {
    by = b.dataset.by;
    document.querySelectorAll("[data-by]").forEach((x) => { x.classList.toggle("on", x === b); x.textContent = (x === b ? "✓ " : "") + (x.dataset.by === "day" ? "يومي" : "شهري"); });
    load().catch((e) => toast(e.message, true));
  }));
  wireTools("msum", () => ({ title: "الفلوس راحت فين", subtitle: rangeText(sum.from, sum.to), el: $("#mSum"), sheets: [
    { name: "الملخص", columns: [Tx("الفترة"), Tx("البيان"), M("دخل"), M("خرج")],
      rows: sum.periods.flatMap((p) => p.by_kind.map((k) => [p.period, k.label, k.in, k.out])) }] }));
}

async function viewMoneyAccount(id) {
  const owner = isOwnerMe();
  app.innerHTML = `<section class="panel"><a href="#/money">الخزينة الرئيسية والحسابات</a><div id="maHead"></div></section>
    <section class="panel" id="maRep"><div class="row between"><h2>كشف الحساب</h2>${reportTools("mast")}</div>${rangeBar("maRange", "month")}<div id="maBox"></div></section>`;
  let st = null;
  const head = (a) => {
    $("#maHead").innerHTML = `<div class="row between"><h1>${esc(a.name)}</h1><span>${a.is_active ? "" : `<span class="badge b-plain">موقوف</span>`}</span></div>
      ${owner && a.id !== "treasury" ? `<form class="row" id="maEdit"><label class="f">الاسم <input name="name" value="${esc(a.name)}"></label>
        <label class="chk"><input type="checkbox" name="neg" ${a.allow_negative ? "checked" : ""}> مسموح بالسالب</label>
        ${a.kind !== "treasury" ? `<label class="chk"><input type="checkbox" name="act" ${a.is_active ? "checked" : ""}> مفعّل</label>` : ""}
        <button class="btn small secondary">احفظ</button></form>` : ""}
      ${owner ? `<form class="row mt" id="maAdj"><label class="f">الرصيد الصحيح (ج) <input name="v" type="number" step="0.01" required></label>
        <label class="f grow">السبب <input name="r" required placeholder="مثال: رقم البرنامج القديم كان غلط"></label>
        <button class="btn small secondary">تسوية الرصيد بدون جرد</button></form>` : ""}`;
    $("#maEdit")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = e.target, body = { name: f.name.value, allow_negative: f.neg.checked };
      if (f.act) body.is_active = f.act.checked;
      try { await api(`/api/money/accounts/${id}`, { method: "PATCH", body }); toast("تم الحفظ"); viewMoneyAccount(id); } catch (err) { toast(err.message, true); }
    });
    $("#maAdj")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!confirmInline(e.target.querySelector("button"))) return;
      try { const r = await api(`/api/money/accounts/${id}/adjust`, { method: "POST", body: { correct_balance: toPiasters(e.target.v.value), reason: e.target.r.value } });
        toast(`✓ الفرق: ${money(r.difference)} ج`); viewMoneyAccount(id); } catch (err) { toast(err.message, true); }
    });
  };
  wireRange("maRange", async (f, t) => {
    try {
      st = await api(`/api/money/accounts/${id}/statement?from=${f}&to=${t}`);
      head(st.account);
      $("#maBox").innerHTML = `<div class="totals"><div>الرصيد أول الفترة<b>${money(st.opening)}</b></div><div class="t-ok">دخل<b>${money(st.total_in)}</b></div>
        <div>خرج<b>${money(st.total_out)}</b></div><div>الرصيد آخر الفترة<b>${money(st.closing)}</b></div></div>
        <div class="tablewrap mt"><table><thead><tr><th>التاريخ</th><th>البيان</th><th>المبلغ</th><th>الرصيد</th><th>بواسطة</th></tr></thead><tbody>
        ${st.lines.map((l) => `<tr><td>${esc(stamp(l.created_at))}</td><td>${esc(l.kind_label)}${l.note ? ` <small class="muted">${esc(l.note)}</small>` : ""}</td>
          <td class="num">${MV_SIGN(l.amount)}</td><td class="num">${money(l.balance)}</td><td>${esc(l.by_name || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">لا توجد حركة في هذه الفترة</td></tr>`}</tbody></table></div>`;
    } catch (err) { toast(err.message, true); }
  });
  wireTools("mast", () => ({ title: `كشف حساب ${st.account.name}`, subtitle: rangeText(st.from, st.to), el: $("#maRep"), sheets: [
    { name: "كشف الحساب", columns: [Tx("التاريخ"), Tx("البيان"), Tx("ملاحظة"), M("المبلغ"), M("الرصيد")],
      rows: [["", "الرصيد أول الفترة", "", null, st.opening], ...st.lines.map((l) => [stamp(l.created_at), l.kind_label, l.note || "", l.amount, l.balance])] }] }));
}

// ------------------------------------------------------------------ balance reconciliation (F108)
const PARTY_T = { supplier: "مورد", customer: "عميل" };
async function viewReconcile() {
  app.innerHTML = `<section class="panel"><h1>مطابقة الأرصدة</h1>
    <p class="muted">اكتب الرصيد اللي في كشف حساب المورد أو العميل. البرنامج يبيّن الفرق، وتسجّله بنوعه. الصفحة دي برضه بتتكتب فيها أرصدة أول المدة وقت التشغيل.</p>
    <form class="row" id="rcF"><div class="seg2 small" id="rcP"><button type="button" class="on" data-p="">✓ الكل</button><button type="button" data-p="supplier">الموردين</button><button type="button" data-p="customer">العملاء</button></div>
      <input name="q" class="grow" placeholder="ابحث بالاسم"><button class="btn small secondary">ابحث</button></form>
    <div id="rcBox" class="mt"></div></section>`;
  let party = "", types = {};
  const load = async () => {
    const r = await api(`/api/reconcile/parties?party=${party}&q=${encodeURIComponent($("#rcF").q.value)}`);
    types = r.types;
    $("#rcBox").innerHTML = `<div class="tablewrap"><table><thead><tr><th>الاسم</th><th>رصيد البرنامج</th><th>رصيد الكشف (ج)</th><th>الفرق</th><th>نوع الفرق</th><th>ملاحظة</th><th></th><th>آخر مطابقة</th></tr></thead><tbody>
      ${r.parties.map((p) => `<tr data-party="${p.party}" data-id="${esc(p.id)}" data-bal="${p.balance}"><td><b>${esc(p.name)}</b> <span class="chip">${PARTY_T[p.party]}</span></td>
        <td class="num">${money(p.balance)}</td><td><input class="narrow" type="number" step="0.01" data-st></td><td class="num" data-diff></td>
        <td><select data-type><option value="">—</option>${Object.entries(types).filter(([k]) => !(k === "early_discount" && p.party !== "supplier") && !(k === "claim_discount" && p.party !== "customer")).map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("")}</select></td>
        <td><input data-note></td><td><button class="btn small" data-save>احفظ</button></td>
        <td class="muted small">${p.last ? `${esc(dayOf(p.last.at))}${p.last.difference ? ` · الفرق: ${money(p.last.difference)}` : " · مطابق"}` : ""}</td></tr>`).join("") || `<tr><td colspan="8" class="muted">لا يوجد</td></tr>`}</tbody></table></div>`;
    $("#rcBox").querySelectorAll("[data-st]").forEach((inp) => inp.addEventListener("input", () => {
      const tr = inp.closest("tr"), v = toPiasters(inp.value);
      tr.querySelector("[data-diff]").textContent = v == null ? "" : money(v - +tr.dataset.bal);
    }));
    $("#rcBox").querySelectorAll("[data-save]").forEach((b) => b.addEventListener("click", async () => {
      const tr = b.closest("tr"), st = toPiasters(tr.querySelector("[data-st]").value);
      if (st == null) { tr.querySelector("[data-st]").focus(); toast("اكتب رصيد الكشف", true); return; }
      await withBusy(b, async () => {
        try {
          const r2 = await api("/api/reconcile", { method: "POST", body: { party: tr.dataset.party, party_id: tr.dataset.id, statement_balance: st,
            program_balance: +tr.dataset.bal, adj_type: tr.querySelector("[data-type]").value || null, note: tr.querySelector("[data-note]").value || null } });
          toast(r2.difference ? `✓ اتسجل الفرق: ${money(r2.difference)} ج` : "✓ مطابق");
          tr.dataset.bal = r2.balance; tr.children[1].textContent = money(r2.balance); tr.querySelector("[data-diff]").textContent = "";
        } catch (err) {
          toast(err.message, true);
          if (err.code === "type_required") tr.querySelector("[data-type]").focus();
          if (err.code === "reason_required") tr.querySelector("[data-note]").focus();
          if (err.code === "balance_changed") load();
        }
      });
    }));
  };
  document.querySelectorAll("#rcP [data-p]").forEach((b) => b.addEventListener("click", () => {
    party = b.dataset.p;
    document.querySelectorAll("#rcP [data-p]").forEach((x) => { x.classList.toggle("on", x === b); x.textContent = (x === b ? "✓ " : "") + { "": "الكل", supplier: "الموردين", customer: "العملاء" }[x.dataset.p]; });
    load().catch((e) => toast(e.message, true));
  }));
  $("#rcF").addEventListener("submit", (e) => { e.preventDefault(); load().catch((err) => toast(err.message, true)); });
  await load();
}

// ------------------------------------------------------------------ balance correction after the move (part 3 item 2)
// Owner/manager (balances.correct): the opening balance of a moved supplier or customer is corrected with a written
// reason. The difference is an opening adjustment (never a payment), in the audit log and the reconciliation history.
async function viewOpeningFix() {
  app.innerHTML = `<section class="panel"><h1>تصحيح الأرصدة بعد النقل</h1>
    <p class="muted">الرصيد الافتتاحي لكل مورد أو عميل اتنقل من إي ستوك. لو الرقم غلط اكتب الصحيح وسبب التصحيح؛ الفرق بيتسجل تسوية افتتاحية (مش دفع ولا مصروف) وبيظهر في سجل العمليات وفي كشف الحساب.</p>
    <form class="row" id="ofF"><div class="seg2 small" id="ofK"><button type="button" class="on" data-k="supplier">✓ الموردين</button><button type="button" data-k="customer">العملاء</button></div>
      <input name="q" class="grow" placeholder="ابحث بالاسم أو كود إي ستوك"><button class="btn small secondary">ابحث</button></form>
    <div id="ofBox" class="mt"></div></section>`;
  let kind = "supplier";
  const load = async () => {
    const r = await api(`/api/opening-balances/${kind}?q=${encodeURIComponent($("#ofF").q.value)}`);
    $("#ofBox").innerHTML = `<div class="tablewrap"><table><thead><tr><th>الاسم</th><th>كود إي ستوك</th><th>رصيد إي ستوك</th><th>الافتتاحي الحالي</th><th>الرصيد النهارده</th><th>الصحيح (ج)</th><th>سبب التصحيح</th><th></th><th>تصحيحات</th></tr></thead><tbody>
      ${r.parties.map((p) => `<tr data-id="${esc(p.party_id)}" data-open="${p.opening}" data-rev="${p.corrections || 0}"><td><b>${esc(p.name)}</b></td><td>${esc(p.estock_code || "")}</td>
        <td class="num">${money(p.estock_opening)}</td><td class="num" data-o>${money(p.opening)}</td><td class="num" data-now>${money(p.balance_now)}</td>
        <td><input class="narrow" inputmode="decimal" data-amt></td><td><input data-why placeholder="مثلًا: كشف حساب المورد"></td>
        <td><button class="btn small" data-save>صحّح</button></td><td class="num" data-n>${p.corrections || ""}</td></tr>`).join("") || `<tr><td colspan="9" class="muted">مفيش أرصدة منقولة</td></tr>`}</tbody></table></div>
      <p class="muted small">+ للمورد = علينا له، + للعميل = عليه لنا.</p>`;
    $("#ofBox").querySelectorAll("[data-save]").forEach((b) => b.addEventListener("click", async () => {
      const tr = b.closest("tr"), amt = exactPiasters(tr.querySelector("[data-amt]").value), why = tr.querySelector("[data-why]").value.trim();
      if (amt == null) { tr.querySelector("[data-amt]").focus(); toast("اكتب الرصيد الصحيح بالجنيه (قرشين بعد العلامة بالكتير)", true); return; }
      if (why.length < 3) { tr.querySelector("[data-why]").focus(); toast("اكتب سبب التصحيح", true); return; }
      await withBusy(b, async () => {
        try {
          const r2 = await api(`/api/opening-balances/${kind}/${encodeURIComponent(tr.dataset.id)}`, { method: "POST", body: { amount: amt, seen_opening: +tr.dataset.open, seen_revision: +tr.dataset.rev, reason: why } });
          toast(`✓ اتصحح: الفرق ${money(r2.opening - +tr.dataset.open)} ج`);
          tr.dataset.open = r2.opening; tr.querySelector("[data-o]").textContent = money(r2.opening); tr.querySelector("[data-now]").textContent = money(r2.balance_now);
          tr.dataset.rev = r2.corrections; tr.querySelector("[data-n]").textContent = r2.corrections; tr.querySelector("[data-amt]").value = ""; tr.querySelector("[data-why]").value = "";
        } catch (err) {
          toast(err.message, true);
          if (err.code === "balance_changed") load();
        }
      });
    }));
  };
  document.querySelectorAll("#ofK [data-k]").forEach((b) => b.addEventListener("click", () => {
    kind = b.dataset.k;
    document.querySelectorAll("#ofK [data-k]").forEach((x) => { x.classList.toggle("on", x === b); x.textContent = (x === b ? "✓ " : "") + { supplier: "الموردين", customer: "العملاء" }[x.dataset.k]; });
    load().catch((e) => toast(e.message, true));
  }));
  $("#ofF").addEventListener("submit", (e) => { e.preventDefault(); load().catch((err) => toast(err.message, true)); });
  await load();
}

// ------------------------------------------------------------------ E-Stock history (read only) and old-invoice returns
// Owner 18/11: the old invoices are usable inside the program, not converted. Every row says it is E-Stock history.
let ESTOCK_ON = null;
async function estockOn() {
  if (ESTOCK_ON === null) { try { ESTOCK_ON = (await api("/api/estock/available")).available; } catch { ESTOCK_ON = false; } }
  return ESTOCK_ON;
}
const ES_KIND = { sale: "مبيعات", sale_return: "مرتجعات", purchase: "مشتريات" };
const ES_BADGE = `<span class="badge b-info">من إي ستوك</span>`;
const esMoney = (v) => (v == null ? "" : esc(v));          // E-Stock's amounts come as EGP text, shown as they are
function hashQuery() {
  const i = location.hash.indexOf("?");
  return new URLSearchParams(i < 0 ? "" : location.hash.slice(i + 1));
}

async function viewEstock() {
  if (!(await estockOn())) { app.innerHTML = `<section class="panel"><h1>تاريخ إي ستوك</h1><p class="muted">مفيش تاريخ إي ستوك في البرنامج ده (النقل ماتعملش).</p></section>`; return; }
  const qp = hashQuery(), can = (p) => ME.permissions.includes(p);
  const kinds = Object.keys(ES_KIND).filter((k) => can(k === "purchase" ? "purchases.read" : "sales.totals"));
  let kind = kinds.includes(qp.get("kind")) ? qp.get("kind") : kinds[0];
  if (!kind) { app.innerHTML = `<section class="panel"><h1>تاريخ إي ستوك</h1><p class="muted">مش مسموح لك تشوف الفواتير القديمة.</p></section>`; return; }
  const party = qp.get("party") || "", item = qp.get("item") || "";
  app.innerHTML = `<section class="panel"><div class="row between"><h1>تاريخ إي ستوك</h1>${ES_BADGE}</div>
    <p class="muted">فواتير البرنامج القديم كما هي، للبحث والفتح والمرتجع. مبالغها لا تدخل في حسابات البرنامج.</p>
    <div class="seg2 small" id="esK">${kinds.map((k) => `<button type="button" data-k="${k}" class="${k === kind ? "on" : ""}">${k === kind ? "✓ " : ""}${ES_KIND[k]}</button>`).join("")}</div>
    <form class="row mt" id="esF"><label class="f">رقم الفاتورة <input name="q"></label>
      <label class="f">من ${dmyField('name="from"')}</label><label class="f">إلى ${dmyField('name="to"')}</label>
      <label class="f" id="esTicket">رقم التذكرة <input name="ticket"></label><button class="btn small">ابحث</button></form>
    ${party || item ? `<p class="muted">${party ? "الفواتير دي لعميل أو مورد واحد" : "الفواتير دي لصنف واحد"} — <a href="#/estock?kind=${kind}">اعرض الكل</a></p>` : ""}
    <div id="esBox" class="mt"></div></section>`;
  const f = $("#esF");
  const load = async () => {
    $("#esTicket").hidden = kind !== "sale";
    const p = new URLSearchParams({ kind });
    for (const k of ["q"]) if (f[k].value) p.set(k, f[k].value);
    for (const k of ["from", "to"]) { const iso = isoDmy(f[k]); if (iso) p.set(k, iso); }
    if (kind === "sale" && f.ticket.value) p.set("ticket", f.ticket.value);
    if (party) p.set("party", party);
    if (item) p.set("item", item);
    const rows = (await api(`/api/estock/invoices?${p}`)).invoices;
    $("#esBox").innerHTML = `<div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>الرقم</th><th>${kind === "purchase" ? "المورد" : "العميل"}</th><th>الإجمالي</th>${kind === "purchase" ? "" : "<th>نقدي</th><th>فيزا ومحفظة</th>"}${kind === "sale" ? "<th>التذكرة</th>" : ""}<th></th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="clickable" data-go="${esc(r.estock_id)}"><td>${esc(r.day)}</td><td>${esc(r.bill_number || r.estock_id)}</td><td>${esc(r.party || "—")}</td>
        <td class="num">${esMoney(r.total)}</td>${kind === "purchase" ? "" : `<td class="num">${esMoney(r.cash)}</td><td class="num">${esMoney(r.network)}</td>`}
        ${kind === "sale" ? `<td>${esc([r.ticket_name, r.ticket_no].filter(Boolean).join(" "))}</td>` : ""}<td>${ES_BADGE}</td></tr>`).join("")
        || `<tr><td colspan="8" class="muted">مفيش فواتير بالبحث ده</td></tr>`}</tbody></table></div>
      ${rows.length >= 200 ? `<p class="muted">معروض أول 200 — ضيّق البحث بالتاريخ أو الرقم.</p>` : ""}`;
    $("#esBox").querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${kind}/${tr.dataset.go}`; }));
  };
  document.querySelectorAll("#esK [data-k]").forEach((b) => b.addEventListener("click", () => {
    kind = b.dataset.k;
    document.querySelectorAll("#esK [data-k]").forEach((x) => { x.classList.toggle("on", x === b); x.textContent = (x === b ? "✓ " : "") + ES_KIND[x.dataset.k]; });
    load().catch((e) => toast(e.message, true));
  }));
  f.addEventListener("submit", (e) => { e.preventDefault(); load().catch((err) => toast(err.message, true)); });
  await load();
}

async function viewEstockInvoice(kind, id) {
  const inv = await api(`/api/estock/invoices/${kind}/${id}`), canRet = ME.permissions.includes("sales.return");
  const cost = inv.lines.some((l) => "cost" in l);
  app.innerHTML = `<section class="panel"><a href="#/estock?kind=${kind}">تاريخ إي ستوك</a>
    <div class="row between"><h1>فاتورة قديمة: ${ES_KIND[kind]} — رقم ${esc(inv.bill_number || inv.estock_id)}</h1>${ES_BADGE}</div>
    <div class="totals"><div>التاريخ<b>${esc(inv.day)}</b></div><div>${kind === "purchase" ? "المورد" : "العميل"}<b>${esc(inv.party || "—")}</b></div>
      <div>الإجمالي<b>${esMoney(inv.total)}</b></div>${kind === "purchase" ? "" : `<div>نقدي<b>${esMoney(inv.cash)}</b></div><div>فيزا ومحفظة<b>${esMoney(inv.network)}</b></div>`}
      ${inv.ticket_no || inv.ticket_name ? `<div>التذكرة<b>${esc([inv.ticket_name, inv.ticket_no].filter(Boolean).join(" "))}</b></div>` : ""}</div>
    <div class="tablewrap mt"><table><thead><tr><th>الصنف</th><th>الكمية</th><th>المرتجع منها</th><th>السعر</th><th>الخصم</th><th>الإجمالي</th>${cost ? "<th>التكلفة</th>" : ""}<th>الصلاحية</th></tr></thead><tbody>
    ${inv.lines.map((l) => `<tr><td>${l.item_id ? `<a href="#/items/${esc(l.item_id)}">${esc(l.item)}</a>` : `<span class="badge b-warn">⚠ صنف مش مربوط</span>`}</td>
      <td class="num">${esc(l.qty ?? "")}</td><td class="num">${esc(l.returned ?? "")}</td><td class="num">${esMoney(l.price)}</td><td class="num">${esMoney(l.discount)}</td>
      <td class="num">${esMoney(l.total)}</td>${cost ? `<td class="num">${esMoney(l.cost)}</td>` : ""}<td>${esc(l.expiry || "")}</td></tr>`).join("")}</tbody></table></div>
    <p class="muted">الكميات بوحدات إي ستوك زي ما هي. فاتورة من البرنامج القديم: مبالغها لا تدخل في حسابات البرنامج.</p>
    ${kind === "sale" && canRet ? `<button class="btn mt" id="esRet">مرتجع من فاتورة إي ستوك قديمة</button>` : ""}
    <div id="esRetBox"></div></section>`;
  $("#esRet")?.addEventListener("click", () => estockReturnForm(id).catch((e) => toast(e.message, true)));
}

async function estockReturnForm(id) {
  const lines = (await api(`/api/estock/sales/${id}/return-lines`)).lines;
  $("#esRet").hidden = true;
  $("#esRetBox").innerHTML = `<form class="panel mt" id="esRetF"><h2>مرتجع من فاتورة إي ستوك قديمة</h2>
    <p class="muted">الفلوس بترجع بنفس الطريقة اللي اتدفعت بيها وبحد أقصى اللي اتدفع فعلًا: الآجل يقل من حساب العميل الأول، وبعدين النقدي من الخزينة، وبعدين الفيزا والمحفظة.</p>
    <table><thead><tr><th>الصنف</th><th>المباع (وحدة)</th><th>رجع قبل كده</th><th>المرتجع الآن (وحدة)</th></tr></thead><tbody>
    ${lines.map((l) => { const left = (l.sold_units ?? 0) - l.returned_units; return `<tr><td>${esc(l.item || "—")}</td><td class="num">${l.sold_units ?? "—"}</td><td class="num">${l.returned_units}</td>
      <td>${l.item_id && l.sold_units != null && left > 0 ? `<input class="narrow" type="number" min="0" max="${left}" step="1" data-line="${esc(l.line_key)}" value="0">` : `<span class="muted">—</span>`}</td></tr>`; }).join("")}</tbody></table>
    <label class="f mt">سبب المرتجع <input name="reason" required></label>
    <div class="row mt"><button class="btn">سجّل المرتجع</button><button type="button" class="btn secondary" id="esRetNo">إلغاء</button></div></form>`;
  $("#esRetNo").addEventListener("click", () => { $("#esRetBox").innerHTML = ""; $("#esRet").hidden = false; });
  $("#esRetF").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, body = { lines: {}, reason: f.reason.value };
    f.querySelectorAll("[data-line]").forEach((inp) => { if (+inp.value > 0) body.lines[inp.dataset.line] = +inp.value; });
    if (!Object.keys(body.lines).length) { toast("اختر الكمية المرتجعة", true); return; }
    await withBusy(f.querySelector("button:not([type=button])"), async () => {
      try {
        const r = await api(`/api/estock/sales/${id}/return`, { method: "POST", body });
        const p = r.parts;
        $("#esRetBox").innerHTML = "";             // gone at once: a second press cannot send it again (#358 Codex P1)
        toast(`✓ اتسجل المرتجع: ${money(r.refund)} ج · من الحساب: ${money(p.account)} ج · نقدي: ${money(p.cash)} ج · فيزا ومحفظة: ${money(p.card)} ج`);
        await viewEstockInvoice("sale", id);
      } catch (err) { toast(err.message, true); }
    });
  });
}

async function viewEstockStatement(kind, id) {
  const st = await api(`/api/estock/statement/${kind}/${id}`);
  const items = kind === "customer" ? (await api(`/api/estock/customers/${id}/items`)).items : [];
  const back = kind === "customer" ? `#/customers/${id}` : `#/suppliers/${id}`;
  app.innerHTML = `<section class="panel"><a href="${back}">${kind === "customer" ? "العميل" : "المورد"}</a>
    <div class="row between"><h1>كشف الحساب القديم</h1>${ES_BADGE}</div>
    <p class="muted">كشف الحساب زي ما كان في إي ستوك قبل سطر رصيد أول المدة في البرنامج.</p>
    <div class="totals"><div>آخر رصيد في إي ستوك<b>${esMoney(st.estock_last_total) || "—"}</b></div>
      <div>رصيد أول المدة في البرنامج<b>${money(st.program_opening_total)}</b></div></div>
    <div class="tablewrap mt"><table><thead><tr><th>التاريخ</th><th>النوع</th><th>له</th><th>عليه</th><th>الرصيد</th><th>ملاحظات</th><th></th></tr></thead><tbody>
    ${st.lines.map((l) => `<tr><td>${esc(l.day)}</td><td>${esc(l.type || "")}</td><td class="num">${esMoney(l.for_him)}</td><td class="num">${esMoney(l.for_me)}</td>
      <td class="num">${esMoney(l.total)}</td><td>${esc(l.notes || "")}</td><td>${ES_BADGE}</td></tr>`).join("") || `<tr><td colspan="7" class="muted">مفيش حركات قديمة</td></tr>`}</tbody></table></div>
    ${kind === "customer" ? `<h2 class="mt">اشترى إيه في إي ستوك</h2><table><thead><tr><th>الصنف</th><th>الكمية</th><th>عدد الفواتير</th><th>أول مرة</th><th>آخر مرة</th></tr></thead><tbody>
      ${items.map((i) => `<tr><td>${i.item_id ? `<a href="#/items/${esc(i.item_id)}">${esc(i.item)}</a>` : "—"}</td><td class="num">${esc(i.qty)}</td><td class="num">${i.invoices}</td><td>${esc(i.first_day)}</td><td>${esc(i.last_day)}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">مفيش</td></tr>`}</tbody></table>` : ""}
    <p class="mt"><a href="#/estock?kind=${kind === "customer" ? "sale" : "purchase"}&party=${esc(id)}">فواتيره القديمة في إي ستوك</a></p></section>`;
}

async function viewEstockItem(id) {
  const rows = (await api(`/api/estock/items/${id}/history`)).history, cost = rows.some((r) => "cost" in r);
  app.innerHTML = `<section class="panel"><a href="#/items/${esc(id)}">الصنف</a><div class="row between"><h1>حركة الصنف في إي ستوك</h1>${ES_BADGE}</div>
    <div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>النوع</th><th>الفاتورة</th><th>العميل أو المورد</th><th>الكمية</th><th>السعر</th>${cost ? "<th>التكلفة</th>" : ""}<th>الصلاحية</th></tr></thead><tbody>
    ${rows.map((r) => `<tr class="clickable" data-go="${esc(r.kind)}/${esc(r.estock_id)}"><td>${esc(r.day)}</td><td>${ES_KIND[r.kind]}</td><td>${esc(r.bill_number || r.estock_id)}</td><td>${esc(r.party || "—")}</td>
      <td class="num">${esc(r.qty ?? "")}</td><td class="num">${esMoney(r.price)}</td>${cost ? `<td class="num">${esMoney(r.cost)}</td>` : ""}<td>${esc(r.expiry || "")}</td></tr>`).join("")
      || `<tr><td colspan="8" class="muted">مفيش حركة قديمة للصنف ده</td></tr>`}</tbody></table></div></section>`;
  app.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${tr.dataset.go}`; }));
}

// a small «تاريخ إي ستوك» panel at the end of a customer, supplier or item page (only when there is history)
async function estockPanel(kind, id) {
  if (!id || id === "new" || !(await estockOn())) return;
  const can = (p) => ME.permissions.includes(p), links = [];
  if (kind === "list") {                    // the sales and purchases lists: the way into the old invoices
    if (can(id === "purchase" ? "purchases.read" : "sales.totals")) links.push(`<a class="btn small secondary" href="#/estock?kind=${id}">فواتير إي ستوك القديمة</a>`);
  } else if (kind === "customer") {
    if (can("sales.totals")) links.push(`<a class="btn small secondary" href="#/estock?kind=sale&party=${esc(id)}">فواتيره القديمة</a>`);
    if (can("sales.read")) links.push(`<a class="btn small secondary" href="#/estock-statement/customer/${esc(id)}">كشف حسابه القديم واللي اشتراه</a>`);
  } else if (kind === "supplier") {
    if (can("purchases.read")) links.push(`<a class="btn small secondary" href="#/estock?kind=purchase&party=${esc(id)}">مشترياته القديمة</a>`);
    if (can("suppliers.read")) links.push(`<a class="btn small secondary" href="#/estock-statement/supplier/${esc(id)}">كشف حسابه القديم</a>`);
  } else if (kind === "item" && can("items.read")) {
    links.push(`<a class="btn small secondary" href="#/estock-item/${esc(id)}">حركته في إي ستوك</a>`);
  }
  if (!links.length || !app.isConnected) return;
  const sec = document.createElement("section");
  sec.className = "panel"; sec.id = "esPanel";
  sec.innerHTML = `<div class="row between"><h2>تاريخ إي ستوك</h2>${ES_BADGE}</div><div class="row">${links.join("")}</div><div id="esInline" class="mt"></div>`;
  app.appendChild(sec);
  // U4 (owner 17:39): the history shows right here, as if the program had run for years; read only, never posted
  try {
    let rows = null;
    if (kind === "customer" && can("sales.totals")) rows = (await api(`/api/estock/invoices?kind=sale&party=${encodeURIComponent(id)}&limit=30`)).invoices;
    else if (kind === "supplier" && can("purchases.read")) rows = (await api(`/api/estock/invoices?kind=purchase&party=${encodeURIComponent(id)}&limit=30`)).invoices;
    if (rows && rows.length && sec.isConnected) {
      $("#esInline").innerHTML = `<p class="muted">آخر ${rows.length} فاتورة من إي ستوك (للاطلاع، مش داخلة في أرصدة البرنامج)</p>
        <div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>الفاتورة</th><th>الإجمالي</th><th>نقدي</th></tr></thead><tbody>
        ${rows.map((r) => `<tr class="clickable" data-go="${esc(r.kind)}/${esc(r.estock_id)}"><td>${esc(r.day)} ${ES_BADGE}</td><td>${esc(r.bill_number || r.estock_id)}</td>
          <td class="num">${esMoney(r.total)}</td><td class="num">${esMoney(r.cash)}</td></tr>`).join("")}</tbody></table></div>`;
    }
    if (kind === "item" && can("items.read")) {
      const h = (await api(`/api/estock/items/${encodeURIComponent(id)}/history`)).history.slice(0, 30);
      if (h.length && sec.isConnected) {
        $("#esInline").innerHTML = `<p class="muted">آخر ${h.length} حركة من إي ستوك (للاطلاع، مش داخلة في رصيد البرنامج)</p>
          <div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>النوع</th><th>الفاتورة</th><th>العميل أو المورد</th><th>الكمية</th><th>السعر</th></tr></thead><tbody>
          ${h.map((r) => `<tr class="clickable" data-go="${esc(r.kind)}/${esc(r.estock_id)}"><td>${esc(r.day)} ${ES_BADGE}</td><td>${ES_KIND[r.kind]}</td><td>${esc(r.bill_number || r.estock_id)}</td>
            <td>${esc(r.party || "—")}</td><td class="num">${esc(r.qty ?? "")}</td><td class="num">${esMoney(r.price)}</td></tr>`).join("")}</tbody></table></div>`;
      }
    }
    if (kind === "customer" && can("sales.read")) {          // U4: his medicines from E-Stock, right on his page
      // its own try: a failed read here never hides the invoices drawn above (review P2)
      const all = await api(`/api/estock/customers/${encodeURIComponent(id)}/items`).then((r) => r.items).catch(() => []);
      const its = all.slice(0, 30);
      if (its.length && sec.isConnected) {
        const d = document.createElement("div");
        d.id = "esItems"; d.className = "mt";
        d.innerHTML = `<h3>أدويته في إي ستوك ${ES_BADGE}</h3>${all.length > 30 ? `<p class="muted">ظاهر أكتر 30 صنف بس؛ الباقي في «كشف حسابه القديم واللي اشتراه».</p>` : ""}<div class="tablewrap"><table><thead><tr><th>الصنف</th><th>الكمية</th><th>عدد الفواتير</th><th>أول مرة</th><th>آخر مرة</th></tr></thead><tbody>
          ${its.map((i) => `<tr><td>${i.item_id ? `<a href="#/items/${esc(i.item_id)}">${esc(i.item || "")}</a>` : `<span class="muted">صنف إي ستوك ${esc(i.estock_product_id || "")}</span>`}</td><td class="num">${esc(i.qty)}</td><td class="num">${i.invoices}</td><td>${esc(i.first_day)}</td><td>${esc(i.last_day)}</td></tr>`).join("")}</tbody></table></div>`;
        sec.appendChild(d);
      }
    }
    sec.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${tr.dataset.go}`; }));
  } catch { /* the links above still lead to the history */ }
}

// E-Stock amounts come as EGP text ("12.50"): exact piasters for sums, never a float (null when not a number)
const esP = (v) => {
  const m = /^(-?)(\d+)(?:\.(\d{1,2})\d*)?$/.exec(String(v ?? "").trim());
  return m ? (m[1] ? -1 : 1) * (Number(m[2]) * 100 + Number((m[3] || "0").padEnd(2, "0"))) : null;
};

// the sales list: the same period's E-Stock invoices right under the program's own, with both totals and the sum
let ES_SEQ = 0;
async function estockSalesBelow(box, f, t, q, ours, itemId) {
  const seq = ++ES_SEQ;                                // a late answer never lands under a newer search (U4 review)
  document.querySelector("#esBelow")?.remove();
  if (!(await estockOn()) || !ME.permissions.includes("sales.totals") || !box.isConnected) return;
  const p = new URLSearchParams({ kind: "sale", from: f, to: t, limit: "500" });
  if (/^\d+$/.test(q || "")) p.set("q", q);
  else if (q) return;                                  // a name search is the program's own (E-Stock keeps no names here)
  if (itemId) p.set("item", itemId);
  const [rows, per] = await Promise.all([api(`/api/estock/invoices?${p}`).then((r) => r.invoices),
    q || itemId ? Promise.resolve(null) : api(`/api/estock/period?${new URLSearchParams({ from: f, to: t, by: "month" })}`)]);
  if (!rows.length || !box.isConnected || seq !== ES_SEQ) return;
  // both sides on the same basis: sales of the period before returns (the program's returns follow their invoice,
  // E-Stock's follow their own date, so the two nets would not add up)
  const T = per ? per.total : null, sales = T ? esP(T.sales || "0") : null;
  const bad = T ? (T.sales_unreadable || 0) : 0;
  const sec = document.createElement("div");
  sec.id = "esBelow"; sec.className = "mt";
  sec.innerHTML = `<div class="row between"><h2>فواتير إي ستوك في نفس الفترة</h2>${ES_BADGE}</div>
    ${T ? `<p><b>${T.sales_count || 0} فاتورة — ${esMoney(T.sales || "0.00")} ج</b>${T.returns ? ` · <span>مرتجعات بتاريخها في الفترة</span> ${esMoney(T.returns)}` : ""}
      ${ours !== null && sales !== null && !bad ? ` · <b>مبيعات الفترة قبل المرتجع، البرنامج + إي ستوك: ${money(ours + sales)} ج</b>` : ""}</p>
      ${bad ? `<p class="badge b-warn">⚠ ${bad} فاتورة إي ستوك إجماليها مش مقروء: محسوبة في العدد ومش في المبلغ</p>` : ""}` : ""}
    <p class="muted"><span>أرقام إي ستوك زي ما هي، للاطلاع: مش داخلة في الخزينة ولا الأرصدة ولا تقارير البرنامج.</span> ${rows.length >= 500 ? "<span>ظاهر أول 500 فاتورة بس.</span>" : ""}</p>
    <div class="tablewrap"><table><thead><tr><th>الفاتورة</th><th>التاريخ</th><th>العميل</th><th>الإجمالي</th><th>نقدي</th><th>شبكة</th></tr></thead><tbody>
    ${rows.map((r) => `<tr class="clickable" data-go="sale/${esc(r.estock_id)}"><td><b>${esc(r.bill_number || r.estock_id)}</b> ${ES_BADGE}</td><td>${esc(r.day)}</td>
      <td>${esc(r.party || "—")}</td><td class="num"><b>${esMoney(r.total)}</b></td><td class="num">${esMoney(r.cash)}</td><td class="num">${esMoney(r.network)}</td></tr>`).join("")}</tbody></table></div>`;
  box.appendChild(sec);
  sec.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${tr.dataset.go}`; }));
}

// U4 history step 2: the sales report and the purchases list show E-Stock's figures of the same period under the
// program's own, tagged, read only; added to ours only in one labelled line, on the same basis, when nothing is unreadable
let ES_RSEQ = 0, ES_REP = null;
async function estockReportBelow(box, f, t, ours) {
  const seq = ++ES_RSEQ;                               // a late answer never lands under a newer period
  ES_REP = null; document.querySelector("#esRep")?.remove();
  if (!(await estockOn()) || !ME.permissions.includes("sales.totals") || !box.isConnected) return;
  const by = (Date.parse(t) - Date.parse(f)) / 864e5 + 1 <= 62 ? "day" : "month";   // inclusive days
  const per = await api(`/api/estock/period?${new URLSearchParams({ from: f, to: t, by })}`);
  if (!box.isConnected || seq !== ES_RSEQ || !per.rows.length) return;
  // any unreadable E-Stock total, or no sales table at all, and nothing is added up (review P2)
  const T = per.total, buy = "purchases" in T, sales = "sales" in T ? esP(T.sales) : null;
  const bad = (T.sales_unreadable || 0) + (T.returns_unreadable || 0) + (T.purchases_unreadable || 0);
  const warn = (n) => (n ? ` <span class="badge b-warn" title="إجماليها مش مقروء">⚠ ${n}</span>` : "");
  const sec = document.createElement("div");
  sec.id = "esRep"; sec.className = "mt";
  sec.innerHTML = `<div class="row between"><h2>إي ستوك في نفس الفترة (${by === "day" ? "يوم بيوم" : "شهر بشهر"})</h2>${ES_BADGE}</div>
    ${ours != null && sales !== null && !bad ? `<p><b>مبيعات الفترة قبل المرتجع، البرنامج + إي ستوك: ${money(ours + sales)} ج</b></p>` : ""}
    ${bad ? `<p class="badge b-warn">⚠ ${bad} فاتورة إي ستوك إجماليها مش مقروء: محسوبة في العدد ومش في المبلغ، ومفيش جمع مع البرنامج</p>` : ""}
    <div class="tablewrap"><table><thead><tr><th>${by === "day" ? "اليوم" : "الشهر"}</th><th>فواتير</th><th>المبيعات</th><th>المرتجع بتاريخه</th>${buy ? "<th>المشتريات</th>" : ""}</tr></thead><tbody>
    ${per.rows.map((r) => `<tr><td>${esc(r.period)} ${ES_BADGE}</td><td class="num">${r.sales_count || 0}</td><td class="num">${esMoney(r.sales || "0.00")}${warn(r.sales_unreadable)}</td>
      <td class="num">${esMoney(r.returns || "0.00")}${warn(r.returns_unreadable)}</td>${buy ? `<td class="num">${esMoney(r.purchases || "0.00")}${warn(r.purchases_unreadable)}</td>` : ""}</tr>`).join("")}</tbody>
    <tfoot><tr><th>الإجمالي</th><th class="num">${T.sales_count || 0}</th><th class="num">${esMoney(T.sales || "0.00")}</th><th class="num">${esMoney(T.returns || "0.00")}</th>${buy ? `<th class="num">${esMoney(T.purchases || "0.00")}</th>` : ""}</tr></tfoot></table></div>
    <p class="muted"><span>أرقام إي ستوك زي ما هي، للاطلاع: مش داخلة في الخزينة ولا الأرصدة ولا أرقام البرنامج فوق.</span> <span>مرتجع إي ستوك محسوب بتاريخ رجوعه، وربح إي ستوك مش محسوب هنا.</span></p>`;
  box.appendChild(sec);
  ES_REP = { f, t, by, per };
}
const estockRepSheet = (f, t) => {                     // the E-Stock sheet of the sales report's Excel, text as it is
  const E = ES_REP; if (!E || E.f !== f || E.t !== t) return [];
  const buy = "purchases" in E.per.total;
  // an unreadable total is counted, never hidden: the file says the amount is incomplete (Codex P2 on #437)
  const bad = (r) => (r.sales_unreadable || 0) + (r.returns_unreadable || 0) + (r.purchases_unreadable || 0);
  return [{ name: "إي ستوك", columns: [Tx(E.by === "day" ? "اليوم" : "الشهر"), N("فواتير"), Tx("المبيعات (إي ستوك)"), Tx("المرتجع بتاريخه"), ...(buy ? [Tx("المشتريات")] : []), N("فواتير إجماليها مش مقروء (المبلغ ناقص)")],
    rows: E.per.rows.map((r) => [r.period, r.sales_count || 0, r.sales || "0.00", r.returns || "0.00", ...(buy ? [r.purchases || "0.00"] : []), bad(r)]),
    total: ["الإجمالي", E.per.total.sales_count || 0, E.per.total.sales || "0.00", E.per.total.returns || "0.00", ...(buy ? [E.per.total.purchases || "0.00"] : []), bad(E.per.total)] }];
};

let ES_PSEQ = 0;
let ES_PKEY = "";
async function estockPurchasesBelow(box, f, t, supplier, ours) {
  const key = [f, t, supplier, ours].join("|"), cur = document.querySelector("#esPur");
  if (cur && cur.isConnected && key === ES_PKEY && box.contains(cur)) return;   // a sort or a cleared search: same answer
  const seq = ++ES_PSEQ;
  ES_PKEY = key; cur?.remove();
  if (!(await estockOn()) || !ME.permissions.includes("purchases.read") || !box.isConnected) return;
  const p = new URLSearchParams({ kind: "purchase", from: f, to: t, limit: "500" }), q = new URLSearchParams({ from: f, to: t, by: "month" });
  if (supplier) { p.set("party", supplier); q.set("supplier", supplier); }
  const [rows, per] = await Promise.all([api(`/api/estock/invoices?${p}`).then((r) => r.invoices),
    // the period total needs sales.totals for the whole pharmacy; one supplier's total needs purchases.read only
    supplier || ME.permissions.includes("sales.totals") ? api(`/api/estock/period?${q}`) : Promise.resolve(null)]);
  if (!rows.length || !box.isConnected || seq !== ES_PSEQ) return;
  const T = per ? per.total : null, bad = T ? (T.purchases_unreadable || 0) : 0, es = T && T.purchases != null ? esP(T.purchases) : null;
  const sec = document.createElement("div");
  sec.id = "esPur"; sec.className = "mt";
  sec.innerHTML = `<div class="row between"><h2>مشتريات إي ستوك في نفس الفترة</h2>${ES_BADGE}</div>
    ${T ? `<p><b>${T.purchases_count || 0} فاتورة — ${esMoney(T.purchases || "0.00")} ج</b>
      ${ours != null && es !== null && !bad ? ` · <b>مشتريات الفترة، المعتمد في البرنامج + إي ستوك: ${money(ours + es)} ج</b> <span class="muted">(إي ستوك بتاريخ الإدخال)</span>` : ""}</p>
      ${bad ? `<p class="badge b-warn">⚠ ${bad} فاتورة إي ستوك إجماليها مش مقروء: محسوبة في العدد ومش في المبلغ</p>` : ""}` : ""}
    <p class="muted"><span>فواتير إي ستوك بتاريخ إدخالها فيه، للاطلاع: مش داخلة في المخزون ولا حساب المورد ولا الخزينة (الأرصدة جت مرة واحدة وقت النقل).</span> ${rows.length >= 500 ? "<span>ظاهر أول 500 فاتورة بس.</span>" : ""}</p>
    <div class="tablewrap"><table><thead><tr><th>الفاتورة</th><th>التاريخ</th><th>المورد</th><th>الإجمالي</th></tr></thead><tbody>
    ${rows.map((r) => `<tr class="clickable" data-go="purchase/${esc(r.estock_id)}"><td><b>${esc(r.bill_number || r.estock_id)}</b> ${ES_BADGE}</td><td>${esc(r.day)}</td>
      <td>${esc(r.party || "—")}</td><td class="num"><b>${esMoney(r.total)}</b></td></tr>`).join("")}</tbody></table></div>`;
  box.appendChild(sec);
  sec.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/estock/${tr.dataset.go}`; }));
}

// ------------------------------------------------------------------ suppliers and their accounts
const PAY_M = { drawer: "نقدًا من الخزينة", cash: "نقدًا من خارج الخزينة", bank: "تحويل بنكي", cheque: "شيك", wallet: "إنستاباي / محفظة" };
const LEDGER_KIND = { opening: "رصيد أول المدة", purchase: "فاتورة شراء", payment: "دفعة", return: "مرتجع", adjustment: "تسوية / إلغاء", discount: "خصم" };
async function viewSuppliers() {
  const list = (await api("/api/suppliers/all")).suppliers, showBal = list.length && "balance" in list[0];
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الموردون</h1>
    ${ME.permissions.includes("suppliers.write") ? `<form id="supNew" class="row"><input name="name" lang="ar" placeholder="اسم المورد" required>
      <select name="t"><option value="company">شركة</option><option value="warehouse" selected>مخزن</option></select><button class="btn small">أضف موردًا</button></form>` : ""}</div>
    <label class="f">افتح حساب مورد (للدفع أو كشف الحساب) <select id="supGo"><option value="">اكتب اسم المورد أو تليفونه</option>${list.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")}</select></label>
    <table><thead><tr><th>المورد</th><th>النوع</th><th>آخر فاتورة</th>${showBal ? "<th>مستحق له علينا</th>" : ""}</tr></thead><tbody>
    ${list.map((x) => `<tr class="clickable" data-go="${esc(x.id)}"><td><b>${esc(x.name)}</b>${x.is_active ? "" : ` <span class="badge b-plain">موقوف</span>`}</td>
      <td>${SUP_TYPE[x.supplier_type] ? `<span class="chip">${SUP_TYPE[x.supplier_type]}</span>` : `<span class="badge b-warn">⚠ حدد النوع</span>`}</td>
      <td>${esc(x.last_invoice || "—")}</td>${showBal ? `<td class="num">${x.balance > 0 ? `<b>${money(x.balance)}</b>` : x.balance < 0 ? `<span class="ok">مستحق لنا عنده ${money(-x.balance)}</span>` : "—"}</td>` : ""}</tr>`).join("")
      || `<tr><td colspan="4" class="muted">لا يوجد موردون</td></tr>`}</tbody></table>
    <p class="muted">نوع المورد (شركة أو مخزن) يؤثر في الضرائب، ويُحفظ مع كل فاتورة شراء.</p>
    ${ME.permissions.includes("cash.see_expected") ? `<p><a href="#/reconcile">مطابقة أرصدة الموردين والعملاء</a></p>` : ""}</section>
  ${showBal ? `<section class="panel" id="stRep"><div class="row between"><h2>مطالبات الموردين (تقفيل الحسابات)</h2>${reportTools("stall")}</div>
    <div class="row noprint">${rangeBar("stRange", "last")}<label class="f">النوع <select id="stType"><option value="">الكل</option>${Object.entries(SUP_TYPE).map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select></label></div>
    <div id="stBox"></div></section>` : ""}`;
  document.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/suppliers/${tr.dataset.go}`; }));
  supMetaSet(list.map((x) => ({ ...x, last_used: x.last_used ?? x.last_invoice }))); supPicker($("#supGo"));
  $("#supGo").addEventListener("change", (e) => { if (e.target.value) location.hash = `#/suppliers/${e.target.value}`; });
  if (showBal) {
    let st = null;
    const load = async (f, t) => {
      st = await api(`/api/suppliers/statements?from=${f}&to=${t}${$("#stType").value ? `&type=${$("#stType").value}` : ""}`);
      const T = st.totals;
      $("#stBox").innerHTML = `<p><b>${subSpan(st.from, st.to)}</b></p><div class="tablewrap"><table><thead><tr><th>المورد</th><th>النوع</th><th>رصيد أول المدة</th><th>مسحوبات (${T.invoices} فاتورة)</th><th>مرتجع</th><th>المدفوع</th><th>تسويات</th><th>رصيد آخر المدة</th></tr></thead><tbody>
        ${st.rows.map((r) => `<tr class="clickable" data-sgo="${esc(r.supplier_id)}"><td><b>${esc(r.name)}</b></td><td>${esc(SUP_TYPE[r.type] || "—")}</td><td class="num">${money(r.opening)}</td>
          <td class="num">${money(r.purchases)} <small class="muted">(${r.invoices})</small></td><td class="num">${money(r.returns)}</td><td class="num ok">${money(r.payments)}</td>
          <td class="num">${r.adjustments ? money(r.adjustments) : ""}</td><td class="num"><b>${money(r.closing)}</b></td></tr>`).join("") || `<tr><td colspan="8" class="muted">لا توجد حركة في هذه الفترة</td></tr>`}</tbody>
        ${st.rows.length ? `<tfoot><tr><th>الإجمالي</th><th></th><th class="num">${money(T.opening)}</th><th class="num">${money(T.purchases)}</th><th class="num">${money(T.returns)}</th><th class="num">${money(T.payments)}</th><th class="num">${money(T.adjustments)}</th><th class="num">${money(T.closing)}</th></tr></tfoot>` : ""}</table></div>
        <p class="muted">اضغط على المورد لعرض كشف حسابه بالتفصيل وطريقة كل دفعة. تُحسب فواتير الشراء بتاريخ الفاتورة.</p>`;
      document.querySelectorAll("[data-sgo]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/suppliers/${tr.dataset.sgo}`; }));
    };
    const get = wireRange("stRange", (f, t) => load(f, t).catch((e) => toast(e.message, true)));
    $("#stType").addEventListener("change", () => load(...get()).catch((e) => toast(e.message, true)));
    wireTools("stall", () => ({ title: "مطالبات الموردين", subtitle: rangeText(st.from, st.to) + ($("#stType").value ? ` — ${SUP_TYPE[$("#stType").value]}` : ""), el: $("#stRep"), sheets: [
      { name: "المطالبات", columns: [Tx("المورد"), Tx("النوع"), M("رصيد أول المدة"), N("عدد الفواتير"), M("مسحوبات"), M("مرتجع"), M("المدفوع"), M("تسويات"), M("رصيد آخر المدة")],
        rows: st.rows.map((r) => [r.name, SUP_TYPE[r.type] || "", r.opening, r.invoices, r.purchases, r.returns, r.payments, r.adjustments, r.closing]),
        total: ["الإجمالي", "", st.totals.opening, st.totals.invoices, st.totals.purchases, st.totals.returns, st.totals.payments, st.totals.adjustments, st.totals.closing] }] }));
  }
  $("#supNew")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/suppliers", { method: "POST", body: { name: e.target.name.value, supplier_type: e.target.t.value } }); viewSuppliers(); }
    catch (err) { toast(err.message, true); }
  });
}

async function viewSupplier(id) {
  const [a, accs] = await Promise.all([api(`/api/suppliers/${id}`), moneyAccounts(true)]), canW = ME.permissions.includes("suppliers.write"), canPay = ME.permissions.includes("suppliers.pay");
  app.innerHTML = `<section class="panel"><a href="#/suppliers">الموردون</a>
    <div class="row between"><h1>${esc(a.name)}</h1>
      <span class="seg2 small" id="supType">${Object.entries(SUP_TYPE).map(([v, t]) => `<button type="button" class="${a.supplier_type === v ? "on" : ""}" data-st="${v}" ${canW ? "" : "disabled"}>${a.supplier_type === v ? "✓ " : ""}${t}</button>`).join("")}</span></div>
    <div class="row"><label class="f">الهاتف <input id="supPhone" value="${esc(a.phone || "")}" ${canW ? "" : "disabled"}></label>
      <label class="f grow">شروط الدفع <input id="supTerms" value="${esc(a.payment_terms || "")}" placeholder="مثال: آجل 30 يومًا" ${canW ? "" : "disabled"}></label>
      ${canW ? `<button class="btn small secondary" id="supSave">احفظ</button>` : ""}</div></section>
  ${a.balance != null ? `<div class="totals"><div class="${a.balance > 0 ? "t-warn" : "t-ok"}">${a.balance > 0 ? "مستحق له علينا" : a.balance < 0 ? "مستحق لنا عنده" : "✓ لا يوجد حساب"}<b>${money(Math.abs(a.balance))} ج</b></div></div>` : ""}
  ${canPay ? `<form class="panel" id="supPay"><h2>تسجيل دفعة للمورد</h2><div class="formgrid">
    <label class="f">اتدفع من <select name="src">${srcOptions(accs, "treasury", { ownerOutside: true })}</select></label>
    <label class="f">المبلغ المدفوع (ج) <input name="a" type="number" step="0.01" min="0" required></label>
    <label class="f">خصم تعجيل الدفع <select name="dm"><option value="">مفيش</option><option value="amt">مبلغ</option><option value="pct">نسبة من المبلغ المسدد</option></select></label>
    <label class="f" id="supDisc" hidden><span id="supDiscL">الخصم (ج)</span> <input name="d" type="number" step="0.01" min="0"></label>
    <label class="chk"><input type="checkbox" name="chq"> بشيك</label>
    <label class="f">رقم الشيك / التحويل <input name="r" placeholder="مطلوب للشيك"></label>
    <label class="f grow">ملاحظة <input name="n"></label></div>
    <p class="muted" id="supPayHint"></p><button class="btn">سجّل الدفعة</button></form>` : ""}
  ${a.balance != null ? `<section class="panel" id="ssRep"><div class="row between"><h2>كشف حساب لفترة (للتقفيل مع المورد)</h2>${reportTools("sst")}</div>${rangeBar("ssRange", "last")}<div id="ssBox"></div></section>` : ""}
  <div class="grid2">
    <section class="panel"><h2>الفواتير</h2><table><thead><tr><th>الرقم</th><th>التاريخ</th><th>الحالة</th><th>الإجمالي</th></tr></thead><tbody>
      ${a.invoices.map((i) => `<tr class="clickable" data-inv="${esc(i.id)}"><td>${esc(i.invoice_no || "—")}</td><td>${esc(i.invoice_date || "")}</td>
        <td><span class="badge ${STATUS[i.status][1]}">${STATUS[i.status][0]}</span></td><td class="num">${money(i.computed_total ?? i.declared_total)}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">لا توجد فواتير</td></tr>`}</tbody></table></section>
    ${a.ledger ? `<section class="panel"><h2>الحساب</h2><table><thead><tr><th>التاريخ</th><th>البيان</th><th>المبلغ</th><th>بواسطة</th></tr></thead><tbody>
      ${a.ledger.map((l) => `<tr><td>${esc(dayOf(l.created_at))}</td><td>${esc(LEDGER_KIND[l.kind] || l.kind)}${l.note ? ` — ${esc(l.note)}` : ""}</td>
        <td class="num ${l.amount < 0 ? "ok" : ""}">${l.amount < 0 ? "− " : "+ "}${money(Math.abs(l.amount))}</td><td>${esc(l.by_name || "")}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">لا توجد حركات</td></tr>`}</tbody></table></section>` : ""}
  </div>`;
  document.querySelectorAll("[data-inv]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/purchases/${tr.dataset.inv}`; }));
  const sp = $("#supPay");
  const hint = () => {
    const pct = sp.dm.value === "pct", a = toPiasters(sp.a.value) || 0, d = sp.d.value;
    $("#supDisc").hidden = !sp.dm.value;
    $("#supDiscL").textContent = pct ? "النسبة %" : "الخصم (ج)";
    if (!sp.dm.value || !a || !d) { $("#supPayHint").textContent = ""; return; }
    const disc = pct ? discountOf(a, toBp(d)) : toPiasters(d);
    const [paid, off] = pct ? [a - disc, a] : [a, a + disc];
    $("#supPayHint").textContent = `المدفوع: ${money(paid)} ج · الخصم: ${money(disc)} ج · يقل من حساب المورد: ${money(off)} ج`;
  };
  sp?.querySelectorAll("input, select").forEach((x) => x.addEventListener("input", hint));
  document.querySelectorAll("[data-st]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/suppliers/${id}`, { method: "PATCH", body: { supplier_type: b.dataset.st } }); viewSupplier(id); } catch (err) { toast(err.message, true); }
  }));
  $("#supSave")?.addEventListener("click", async () => {
    try { await api(`/api/suppliers/${id}`, { method: "PATCH", body: { phone: $("#supPhone").value, payment_terms: $("#supTerms").value } }); toast("تم الحفظ"); } catch (err) { toast(err.message, true); }
  });
  $("#supPay")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, body = { source: f.src.value, method: f.chq.checked ? "cheque" : "", ref: f.r.value || null, note: f.n.value || null };
    // percent: the amount typed is what is cleared from the supplier's balance; the program works out the discount
    if (f.dm.value === "pct") Object.assign(body, { settle: toPiasters(f.a.value), discount_bp: toBp(f.d.value) || 0 });
    else Object.assign(body, { amount: toPiasters(f.a.value), discount: f.dm.value === "amt" ? toPiasters(f.d.value) || 0 : 0 });
    await withBusy(f.querySelector("button:not([type=button])"), async () => {
      try { const r = await api(`/api/suppliers/${id}/pay`, { method: "POST", body });
        toast(r.discount ? `✓ اتدفع: ${money(r.paid)} ج · الخصم: ${money(r.discount)} ج` : "✓ تم تسجيل الدفعة"); viewSupplier(id); }
      catch (err) { toast(err.message, true); }
    });
  });
  if (a.balance == null) return;
  let st = null;
  wireRange("ssRange", async (f, t) => {
    try {
      st = await api(`/api/suppliers/${id}/statement?from=${f}&to=${t}`);
      $("#ssBox").innerHTML = `<div class="totals"><div>رصيد أول المدة<b>${money(st.opening)}</b></div><div>مسحوبات<b>${money(st.purchases)}</b><span>${st.invoices} فاتورة</span></div>
        <div>مرتجع<b>${money(st.returns)}</b></div>${st.adjustments ? `<div>تسويات / إلغاء<b>${money(st.adjustments)}</b></div>` : ""}<div class="t-ok">المدفوع<b>${money(st.payments)}</b><span>${st.by_method.map((m) => `${esc(m.label)} ${money(m.amount)}`).join(" · ")}</span></div>
        <div class="${st.closing > 0 ? "t-warn" : "t-ok"}">رصيد آخر المدة<b>${money(st.closing)}</b><span>${st.closing > 0 ? "مستحق له علينا" : st.closing < 0 ? "مستحق لنا عنده" : "خالص"}</span></div></div>
        <div class="tablewrap mt"><table><thead><tr><th>التاريخ</th><th>البيان</th><th>عليه (مسحوبات)</th><th>له (دفع/مرتجع)</th><th>الرصيد</th></tr></thead><tbody>
        <tr><td>${esc(st.from)}</td><td>رصيد أول المدة</td><td></td><td></td><td class="num"><b>${money(st.opening)}</b></td></tr>
        ${st.lines.map((l) => `<tr><td>${esc(l.day)}</td><td>${esc(LEDGER_KIND[l.kind] || l.kind)}${l.invoice_no ? ` رقم ${esc(l.invoice_no)}` : ""}${l.pay_method ? ` — ${esc(PAY_M[l.pay_method] || l.pay_method)}` : ""}${l.pay_ref ? ` ${esc(l.pay_ref)}` : ""}${l.note && !["payment", "purchase"].includes(l.kind) ? ` <small class="muted">${esc(l.note)}</small>` : ""}</td>
          <td class="num">${l.amount > 0 ? money(l.amount) : ""}</td><td class="num ok">${l.amount < 0 ? money(-l.amount) : ""}</td><td class="num">${money(l.balance)}</td></tr>`).join("")}</tbody></table></div>`;
    } catch (err) { toast(err.message, true); }
  });
  wireTools("sst", () => ({ title: `كشف حساب ${a.name}`, subtitle: rangeText(st.from, st.to), el: $("#ssRep"), sheets: [
    { name: "كشف الحساب", columns: [Dt("التاريخ"), Tx("البيان"), Tx("رقم الفاتورة"), Tx("طريقة الدفع"), Tx("رقم الشيك/التحويل"), M("عليه"), M("له"), M("الرصيد")],
      rows: [[st.from, "رصيد أول المدة", "", "", "", null, null, st.opening], ...st.lines.map((l) => [l.day, LEDGER_KIND[l.kind] || l.kind, l.invoice_no || "", l.pay_method ? PAY_M[l.pay_method] || l.pay_method : "", l.pay_ref || "",
        l.amount > 0 ? l.amount : null, l.amount < 0 ? -l.amount : null, l.balance])],
      total: ["", "رصيد آخر المدة", "", "", "", st.lines.reduce((x, l) => x + Math.max(0, l.amount), 0), st.lines.reduce((x, l) => x + Math.max(0, -l.amount), 0), st.closing] },
    { name: "طرق الدفع", columns: [Tx("الطريقة"), M("المبلغ")], rows: st.by_method.map((m) => [m.label, m.amount]) }] }));
}

// ------------------------------------------------------------------ returns to suppliers (مرتجعات للموردين)
// supplier-return proposals: each answer is for the supplier (and the line's batch) asked about; one that comes back
// after the supplier or the batch changed is dropped, so an older supplier's price never lands on the line (#368).
// A proposal is only shown: the return sends a value only when the person typed it, and the server prices the
// others at this supplier's own purchase price. A failed ask clears the old figure instead of keeping it.
const SR = { gen: 0, busy: false };
async function srPropose(l, supplier) {
  if (l.typed) return;                                       // a typed value is the person's, never replaced
  const gen = SR.gen, ask = (l.ask = (l.ask || 0) + 1);
  let v = null;
  try {
    v = (await api(`/api/supplier-returns/suggest?item=${l.item.id}&batch=${l.batch_id || ""}&supplier=${encodeURIComponent(supplier || "")}`)).unit_value;
  } catch { /* unknown here: the server prices it */ }
  if (gen === SR.gen && ask === l.ask && !l.typed) l.unit_value = v;   // typed meanwhile: the person's value stays
}
// A box is whole (review 06/12): switching a typed 7 units to boxes is refused, never rounded up. Rounding up
// sent 20 units to the shelf and credited 32.00 for an 11.20 return in the reviewer's browser case. So the
// person keeps the units and sees why, instead of a quantity changing under their hand.
function srUnitQty(qty, from, to, ps) {
  if (to === from) return qty;
  if (to === "unit") return qty * ps;
  return qty % ps === 0 ? qty / ps : null;          // null = not a whole box: the switch is refused
}
// Owner 05/12/2026 7:53 PM: the return is counted in the supplier's box, from the invoice that delivered it, and
// never more boxes than were bought from that supplier. The cap is the server's own figures, shown before saving.
// The answer belongs to the supplier and the batch it was asked about: a response that comes back after either
// changed, or after a newer ask on the same line, is dropped — success or failure alike — so one supplier's price
// and limit are never read for another (Codex P2 on #675, the rule srPropose() already follows).
async function srCap(l, byBox = ME.permissions.includes("purchases.return_by_box")) {
  if (!byBox) { l.cap = null; l.capSup = null; return; }        // locked: the screen asks for no cap at all
  const sup = $("#srSup")?.value, batch = l.batch_id || "";
  if (!sup) { l.cap = null; l.capSup = null; return; }
  const gen = SR.gen, ask = (l.capAsk = (l.capAsk || 0) + 1);
  l.cap = null; l.capSup = null;                               // nothing of the old supplier or batch is read meanwhile
  let cap = null;
  try {
    cap = await api(`/api/supplier-returns/cap?supplier=${encodeURIComponent(sup)}&item=${encodeURIComponent(l.item.id)}&batch=${encodeURIComponent(batch)}`);
  } catch { cap = null; }
  if (gen !== SR.gen || ask !== l.capAsk || $("#srSup")?.value !== sup || (l.batch_id || "") !== batch) return;
  l.cap = cap; l.capSup = cap ? sup : null;
}
// Part 3 item 6b: a purchase return from its invoice. Supplier + invoice number load the lines with paid and bonus
// units; paid units are credited at the net invoice price plus their tax, bonus units go back on their own line at 0;
// settlement on the supplier's account; a line that came with bonus goes back whole (owner #310) unless the person
// may return part of it and writes why.
async function viewSupplierReturnInvoice() {
  const [sups, R] = await Promise.all([api("/api/suppliers"), stockReasons()]);
  const money_ = ME.permissions.includes("suppliers.pay") || ME.permissions.includes("costs.read");
  app.innerHTML = `<section class="panel"><a href="#/supplier-returns">المرتجعات</a><h1>مرتجع من فاتورة شراء</h1>
    <form class="row" id="siF"><label class="f">المورد <select name="sup" required><option value="">— اختر —</option>${sups.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")}</select></label>
      <label class="f">رقم الفاتورة <input name="no" required></label><button class="btn small">هات الفاتورة</button></form>
    <div class="row mt"><label class="f grow">مش فاكر الرقم؟ ابحث بالصنف (اختياري) <input id="siQ" placeholder="اسم أو باركود" autocomplete="off"></label><span id="siItem"></span></div>
    <div id="siRes" class="cands"></div><div id="siList"></div><div id="siBox" class="mt"></div></section>`;
  supMetaSet(sups); supPicker($("#siF [name=sup]"));
  // review h7: the person has the item but not the invoice number: the supplier's approved invoices, newest
  // first, with whether the item is on each; a click loads that invoice by its id.
  let pickItem = null, listGen = 0;
  const listInvoices = async () => {
    const sup = $("#siF [name=sup]").value, gen = ++listGen;
    if (!sup) { $("#siList").innerHTML = ""; return; }
    let rows;
    try { rows = await api(`/api/supplier-returns/invoices?supplier=${encodeURIComponent(sup)}&item=${encodeURIComponent(pickItem?.id || "")}`); }
    catch (err) { if (gen === listGen) toast(err.message, true); return; }
    if (gen !== listGen) return;
    $("#siList").innerHTML = rows.length ? `<h2>فواتير المورد</h2><div class="tablewrap"><table><thead><tr><th>رقم الفاتورة</th><th>التاريخ</th>${money_ ? "<th>الإجمالي</th>" : ""}${pickItem ? "<th>الصنف عليها؟</th>" : ""}<th></th></tr></thead><tbody>
      ${rows.map((r) => `<tr><td>${esc(r.invoice_no || r.serial_no || "")}</td><td>${esc(r.invoice_date || (r.approved_at || "").slice(0, 10))}</td>${money_ ? `<td class="num">${money(r.total || 0)}</td>` : ""}${pickItem ? `<td>${r.has_item ? `<span class="chip">عليها</span>` : "—"}</td>` : ""}
        <td><button type="button" class="btn small secondary" data-si-pick="${esc(r.id)}">افتحها</button></td></tr>`).join("")}</tbody></table></div>`
      : `<p class="muted">مفيش فواتير شراء معتمدة للمورد ده</p>`;
    $("#siList").querySelectorAll("[data-si-pick]").forEach((b) => b.addEventListener("click", () => load(`id=${encodeURIComponent(b.dataset.siPick)}`)));
  };
  $("#siF [name=sup]").addEventListener("change", () => { $("#siBox").innerHTML = ""; listInvoices(); });
  let qt;
  $("#siQ").addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(async () => {
    const v = $("#siQ").value.trim(); if (v.length < 2) { $("#siRes").innerHTML = ""; return; }
    const r = await findItems(v, 8);
    $("#siRes").innerHTML = r.items.map((it) => `<button type="button" class="btn small secondary" data-si-item="${esc(it.id)}">${itemHtml(it)}</button>`).join("") || `<p class="muted">لا يوجد</p>`;
    $("#siRes").querySelectorAll("[data-si-item]").forEach((x) => x.addEventListener("click", () => {
      pickItem = r.items.find((it) => it.id === x.dataset.siItem);
      $("#siRes").innerHTML = ""; $("#siQ").value = "";
      $("#siItem").innerHTML = `<span class="chip">${itemHtml(pickItem)}</span> <button type="button" class="btn small secondary" id="siItemX">شيل الصنف</button>`;
      $("#siItemX").addEventListener("click", () => { pickItem = null; $("#siItem").innerHTML = ""; listInvoices(); });
      listInvoices();
    }));
  }, 250); });
  $("#siF").addEventListener("submit", (e) => { e.preventDefault(); load(`no=${encodeURIComponent(e.target.no.value.trim())}`); });
  const load = async (q) => {
    const sup = $("#siF [name=sup]").value;
    if (!sup) { toast("اختر المورد", true); return; }
    try {
      const d = await api(`/api/supplier-returns/invoice?supplier=${encodeURIComponent(sup)}&${q}`);
      $("#siBox").innerHTML = `<p>فاتورة ${esc(d.invoice_no)} — ${esc(d.invoice_date || "")}</p><div class="tablewrap"><table><thead><tr><th>الصنف</th><th>التشغيلة</th><th>المدفوع (وحدة)</th><th>البونص (وحدة)</th><th>اترجع قبل كده</th>${money_ ? "<th>صافي العلبة</th><th>الضريبة</th>" : ""}<th>الموجود</th><th>يرجع مدفوع</th><th>يرجع بونص</th><th>السبب</th></tr></thead><tbody>
        ${d.lines.map((l) => `<tr data-pl="${esc(l.id)}"><td>${esc(l.name)}${l.bonus_units ? ` <span class="chip">عليه بونص: بيرجع كله</span>` : ""}</td><td>${esc(l.batch_no || "")}</td><td>${l.paid_units}</td><td>${l.bonus_units}</td><td>${l.paid_returned + l.bonus_returned}</td>
          ${money_ ? `<td class="num">${money(l.unit_net_price || 0)}</td><td class="num">${money(l.tax_amount || 0)}</td>` : ""}<td>${l.on_hand}</td>
          <td><input class="narrow" type="number" min="0" max="${l.paid_units - l.paid_returned}" step="1" data-pu value="${l.bonus_units ? l.paid_units - l.paid_returned : ""}"></td>
          <td><input class="narrow" type="number" min="0" max="${l.bonus_units - l.bonus_returned}" step="1" data-bu value="${l.bonus_units ? l.bonus_units - l.bonus_returned : ""}" ${l.bonus_units ? "" : "disabled"}></td>
          <td><select data-rs>${Object.entries(R.supplier_return).map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("")}</select></td></tr>`).join("")}</tbody></table></div>
        <div class="row mt"><label class="f">رقم إشعار المورد <input id="siCn"></label><label class="f grow">ملاحظة <input id="siNote"></label></div>
        <label class="f mt">سبب المرتجع الجزئي من سطر عليه بونص (لو فيه) <input id="siWhy"></label>
        <p class="muted">التسوية: على حساب المورد. المدفوع بسعر الفاتورة الصافي ومعاه الضريبة، والبونص بيرجع لوحده بصفر.</p>
        <button class="btn" id="siGo">سجّل المرتجع واطبع الإذن</button>`;
      $("#siGo").addEventListener("click", async (ev) => {
        const lines = [...document.querySelectorAll("[data-pl]")].map((tr) => ({ purchase_line_id: tr.dataset.pl,
          paid_units: +typedWhole(tr.querySelector("[data-pu]").value) || 0, bonus_units: +typedWhole(tr.querySelector("[data-bu]").value) || 0,
          reason: tr.querySelector("[data-rs]").value })).filter((l) => l.paid_units || l.bonus_units);
        if (!lines.length) { toast("اكتب كمية المرتجع", true); return; }
        await withBusy(ev.currentTarget, async () => {
          try {
            const r = await api("/api/supplier-returns", { method: "POST", body: { supplier_id: sup, invoice_id: d.invoice_id, lines,
              credit_note_no: $("#siCn").value || null, note: $("#siNote").value || null, partial_bonus_reason: $("#siWhy").value || null } });
            toast(`✓ مرتجع رقم ${r.return_no}`);
            location.hash = `#/supplier-returns/${r.id}`;
          } catch (err) { toast(err.message, true); if (err.code === "bonus_line_whole") $("#siWhy").focus(); }
        });
      });
    } catch (err) { toast(err.message, true); }
  };
}

async function viewSupplierReturns(arg) {
  if (arg && arg !== "new") return viewSupplierReturn(arg);
  SR.gen++; SR.busy = false;                                   // a new screen: nothing asked before counts
  const canNew = ME.permissions.includes("purchases.approve"), money_ = ME.permissions.includes("suppliers.pay") || ME.permissions.includes("costs.read");
  const byBox = ME.permissions.includes("purchases.return_by_box");   // owner rule 06/12: off for every role but his
  const [sups, R] = await Promise.all([api("/api/suppliers"), stockReasons()]);
  app.innerHTML = `${canNew ? `<section class="panel" id="srNew"><div class="row between"><h1>مرتجع جديد للمورد</h1><a class="btn secondary" href="#/supplier-returns/invoice">مرتجع من فاتورة شراء</a></div>
      <div class="row"><label class="f">المورد <select id="srSup"><option value="">— اختر —</option>${sups.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")}</select></label>
        <label class="f grow">الصنف <input id="srQ" placeholder="اسم أو باركود" autocomplete="off"></label></div>
      <div id="srRes" class="cands"></div>
      <div class="tablewrap"><table><thead><tr><th>الصنف</th><th>التشغيلة</th><th>الكمية (وحدة)</th><th>السبب</th>${money_ ? "<th>قيمة الوحدة (ج)</th>" : ""}<th></th></tr></thead><tbody id="srLines"></tbody></table></div>
      <div class="row mt"><label class="f grow">ملاحظة (اسم المندوب، أو سبب قيمة أعلى من التكلفة) <input id="srNote"></label><b id="srTot"></b><button class="btn" id="srGo">سجّل المرتجع واطبع الإذن</button></div>
      <p class="muted">${byBox ? "الكمية بالعلبة زي ما اشتريتها من المورد، ومن فاتورة الشراء بتاعته وبنفس خصمها؛ ومينفعش ترجع علب أكتر من اللي اشتريته منه. تخرج الكمية من المخزون، وتُخصم قيمتها من حساب المورد. القيمة المقترحة هي سعر شراء هذه التشغيلة، ويمكنك تغييرها إذا كان المورد سيحسبها بسعر آخر." : "تخرج الكمية من المخزون، وتُخصم قيمتها من حساب المورد. القيمة المقترحة هي سعر شراء هذه التشغيلة، ويمكنك تغييرها إذا كان المورد سيحسبها بسعر آخر."}</p></section>` : ""}
    <section class="panel" id="srRep"><div class="row between"><h2>المرتجعات للموردين</h2>${reportTools("sr")}</div>${rangeBar("srRange")}<div id="srBox"></div></section>`;
  supMetaSet(sups); supPicker($("#srSup"));
  // ---- new return
  const lines = [];
  const draw = () => {
    if (!$("#srLines")) return;
    // a redraw while a value field is focused (an answer arriving) puts the focus back, so typing goes on there
    const focused = document.activeElement?.dataset?.sv;
    $("#srLines").innerHTML = lines.map((l, i) => `<tr><td>${itemHtml(l.item)}</td>
      <td><select data-sb="${i}">${l.batches.map((b) => `<option value="${esc(b.batch_id || "")}" ${b.batch_id === l.batch_id ? "selected" : ""}>${esc(b.batch_no || "بدون تشغيلة")} — ${esc((b.expiry_date || "").slice(0, 7))} — متاح ${b.qty}</option>`).join("")}</select></td>
      <td><input class="narrow" type="number" min="1" step="1" data-sq="${i}" value="${l.qty}">${byBox ? `
        <select data-su="${i}" aria-label="الوحدة">${(l.item.pack_size || 1) > 1 ? `<option value="box" ${l.unit === "box" ? "selected" : ""}>علبة ${l.item.pack_size}</option>` : ""}<option value="unit" ${l.unit === "unit" ? "selected" : ""}>وحدة</option></select>
        ${l.cap && l.cap.bought_units ? `<div class="muted small">من فاتورة المورد: ${l.cap.left_boxes} علبة${l.cap.left_extra_units ? ` + ${l.cap.left_extra_units} وحدة` : ""}${money_ ? ` · العلبة ${money(l.cap.box_value)} ج` : ""}</div>` : ""}` : ""}</td>
      <td><select data-sw="${i}">${Object.entries(R.supplier_return).map(([k, t]) => `<option value="${k}" ${k === l.reason ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></td>
      ${money_ ? `<td><input class="narrow" type="number" min="0" step="0.01" data-sv="${i}" value="${l.unit_value == null ? "" : moneyInput(l.unit_value)}" placeholder="بسعر الشراء"></td>` : ""}
      <td><button class="btn small danger" data-sx="${i}" aria-label="إزالة">✕</button></td></tr>`).join("") || `<tr><td colspan="6" class="muted">ابحث عن الصنف وأضفه</td></tr>`;
    if (focused != null) { const x = $(`#srLines [data-sv="${focused}"]`); if (x) x.focus(); }
    const qtyBase = (l) => (l.unit === "box" ? l.qty * (l.item.pack_size || 1) : l.qty);
    if ($("#srTot")) $("#srTot").textContent = money_ && lines.length ? `الإجمالي: ${money(lines.reduce((a, l) => a + qtyBase(l) * (l.unit_value || 0), 0))} ج` : "";
    const val = async (l) => { await Promise.all([srPropose(l, $("#srSup")?.value), srCap(l)]); draw(); };
    document.querySelectorAll("[data-sb]").forEach((x) => x.addEventListener("change", () => { const l = lines[x.dataset.sb]; l.batch_id = x.value || null; val(l); }));
    document.querySelectorAll("[data-sq]").forEach((x) => x.addEventListener("change", () => {
      const l = lines[x.dataset.sq], v = +x.value;
      if (!Number.isInteger(v) || v < 1) { toast("الكمية لازم تكون عدد صحيح", true); draw(); return; }
      l.qty = v; draw();
    }));
    document.querySelectorAll("[data-su]").forEach((x) => x.addEventListener("change", () => {
      const l = lines[x.dataset.su], ps = l.item.pack_size || 1, next = srUnitQty(l.qty, l.unit, x.value, ps);
      if (next == null) {                       // 7 units is not a box: nothing changes, and the screen says so
        toast(`الكمية ${l.qty} وحدة ليست علبة كاملة (العلبة ${ps} وحدة) — اتركها بالوحدة أو اكتب مضاعف ${ps}`, true);
        draw();
        return;
      }
      l.qty = next; l.unit = x.value; draw();
    }));
    document.querySelectorAll("[data-sw]").forEach((x) => x.addEventListener("change", () => { lines[x.dataset.sw].reason = x.value; }));
    // each keystroke is the person's value at once: an answer arriving while the field is still focused never
    // replaces it, whatever the browser does with the field it redraws (#368)
    document.querySelectorAll("[data-sv]").forEach((x) => x.addEventListener("input", () => {
      const l = lines[x.dataset.sv];
      if (x.value.trim() === "") return;
      l.unit_value = toPiasters(x.value) || 0; l.typed = true;
    }));
    document.querySelectorAll("[data-sv]").forEach((x) => x.addEventListener("change", () => {
      const l = lines[x.dataset.sv];
      if (x.value.trim() === "") { l.typed = false; val(l); return; }     // emptied: back to the purchase price
      l.unit_value = toPiasters(x.value) || 0; l.typed = true; draw();
    }));
    document.querySelectorAll("[data-sx]").forEach((x) => x.addEventListener("click", () => { lines.splice(+x.dataset.sx, 1); draw(); }));
  };
  const addItem = async (itemId) => {
    const c = await api(`/api/items/${itemId}/card`);
    const batches = (c.batches || []).filter((b) => b.qty > 0);
    if (!batches.length) { toast("هذا الصنف ليس له رصيد", true); return; }
    const b = batches[0], ps = c.pack_size || 1;
    const l = { item: c, batches, batch_id: b.batch_id || null, unit: byBox && ps > 1 && b.qty >= ps ? "box" : "unit",
      qty: byBox && ps > 1 && b.qty >= ps ? 1 : Math.min(b.qty, ps),
      reason: (b.expiry_date || "9") < isoDay(new Date()) ? "expired" : "near_expiry", unit_value: 0 };
    lines.push(l); draw();
    await Promise.all([srPropose(l, $("#srSup")?.value), srCap(l)]);
    draw();
  };
  // the proposed value is that supplier's price: another supplier, every line asked again (#324 S30)
  $("#srSup")?.addEventListener("change", async () => {
    const gen = ++SR.gen;
    SR.busy = true; $("#srGo").disabled = true;               // the return waits for the new supplier's prices
    await Promise.all(lines.map((l) => Promise.all([srPropose(l, $("#srSup").value), srCap(l)])));
    if (gen !== SR.gen) return;                                // a newer change is still asking
    SR.busy = false; $("#srGo").disabled = false;
    draw();
  });
  if ($("#srQ")) {
    let t;
    $("#srQ").addEventListener("input", () => { clearTimeout(t); t = setTimeout(async () => {
      const v = $("#srQ").value.trim(); if (v.length < 2) { $("#srRes").innerHTML = ""; return; }
      const r = await findItems(v, 8);
      $("#srRes").innerHTML = r.items.map((it) => `<button class="btn small secondary" data-pick="${esc(it.id)}">${itemHtml(it)}</button>`).join("") || `<p class="muted">لا يوجد</p>`;
      document.querySelectorAll("[data-pick]").forEach((x) => x.addEventListener("click", () => { $("#srRes").innerHTML = ""; $("#srQ").value = ""; addItem(x.dataset.pick).catch((e) => toast(e.message, true)); }));
    }, 250); });
    $("#srGo").addEventListener("click", async () => {
      if (SR.busy) return;
      if (!$("#srSup").value) { toast("اختر المورد", true); return; }
      if (!lines.length) { toast("أضف صنفًا واحدًا على الأقل", true); return; }
      const over = byBox && lines.find((l) => l.unit === "box" && l.cap && l.capSup === $("#srSup").value && l.cap.bought_units && l.qty * (l.item.pack_size || 1) > l.cap.left_units);
      if (over) { toast(`عدد العلب أكبر من الذي اشتريته من هذا المورد؛ الفاضل ${over.cap.left_boxes} علبة (${over.cap.left_units} وحدة)`, true); return; }
      try {
        const r = await api("/api/supplier-returns", { method: "POST", body: { supplier_id: $("#srSup").value, note: $("#srNote").value || null,
          lines: lines.map((l) => ({ item_id: l.item.id, batch_id: l.batch_id, reason: l.reason,
            ...(byBox && l.unit === "box" ? { qty_packs: l.qty } : { qty_base: l.qty }),
            ...(money_ && l.typed ? { unit_value: l.unit_value } : {}) })) } });
        toast(`✓ مرتجع رقم ${r.return_no} تم التسجيل`);
        printDoc("supplier-return", r.id);            // the return is saved: the slip goes to the printer (or asks)
        location.hash = "#/supplier-returns";
      } catch (err) { toast(err.message, true); if (err.code === "reason_required") $("#srNote")?.focus(); }
    });
    const pre = new URLSearchParams(location.hash.split("?")[1] || "").get("item");
    if (pre) addItem(pre).catch((e) => toast(e.message, true));
    draw();
  }
  // ---- list
  let data = null;
  wireRange("srRange", async (f, t) => {
    try {
      data = await api(`/api/supplier-returns?from=${f}&to=${t}`);
      $("#srBox").innerHTML = `<div class="tablewrap"><table><thead><tr><th>رقم</th><th>اليوم</th><th>المورد</th><th>أصناف</th>${data.total != null ? "<th>القيمة</th>" : ""}<th>سجّله</th><th></th></tr></thead><tbody>
        ${data.rows.map((r) => `<tr><td><b>${r.return_no}</b></td><td>${esc(dayOf(r.created_at))}</td><td>${esc(r.supplier)}</td><td>${r.lines}</td>${data.total != null ? `<td class="num">${money(r.total)}</td>` : ""}
          <td>${esc(r.by_name || "")}</td><td><a href="#/supplier-returns/${esc(r.id)}">افتح</a> · <button type="button" class="btn small secondary" data-print="supplier-return" data-id="${esc(r.id)}">🖨 الإذن</button></td></tr>`).join("") || `<tr><td colspan="7" class="muted">لا توجد مرتجعات في هذه الفترة</td></tr>`}</tbody></table></div>
        ${data.total != null && data.rows.length ? `<p><b>الإجمالي: ${money(data.total)} ج</b></p>` : ""}`;
    } catch (err) { toast(err.message, true); }
  });
  wireTools("sr", () => ({ title: "المرتجعات للموردين", subtitle: rangeText(data.from, data.to), el: $("#srRep"), sheets: [
    { name: "المرتجعات", columns: [N("رقم"), Dt("اليوم"), Tx("المورد"), N("أصناف"), ...(data.total != null ? [M("القيمة")] : []), Tx("سجّله"), Tx("ملاحظة")],
      rows: data.rows.map((r) => [r.return_no, dayOf(r.created_at), r.supplier, r.lines, ...(data.total != null ? [r.total] : []), r.by_name || "", r.note || ""]) }] }));
}
async function viewSupplierReturn(id) {
  const r = await api(`/api/supplier-returns/${id}`);
  app.innerHTML = `<section class="panel"><a href="#/supplier-returns">المرتجعات</a><div class="row between"><h1>مرتجع رقم ${r.return_no} — ${esc(r.supplier)}</h1>
    <button type="button" class="btn secondary" data-print="supplier-return" data-id="${esc(r.id)}">🖨 اطبع الإذن</button></div>
    <p class="muted">${esc(dayOf(r.created_at))} ${hhmm(r.created_at)} · سجّله ${esc(r.by_name || "")}${r.note ? ` · ${esc(r.note)}` : ""}</p>
    ${r.credit_note_no ? `<p>إشعار المورد: <b>${esc(r.credit_note_no)}</b></p>` : ""}
    <table><thead><tr><th>الصنف</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>السبب</th>${r.total != null ? `<th>قيمة الوحدة</th>${r.tax_total ? "<th>الضريبة</th>" : ""}<th>القيمة</th>` : ""}</tr></thead><tbody>
    ${r.lines.map((l) => `<tr><td>${itemHtml(l)}</td><td>${esc(l.batch_no || "")}</td><td>${esc((l.expiry_date || "").slice(0, 7))}</td><td>${esc(fmtStock(l.qty_base, l))}${l.is_bonus ? ` <span class="chip">بونص</span>` : ""}</td><td>${esc(l.reason_label)}</td>
      ${r.total != null ? `<td class="num">${money(l.unit_value)}</td>${r.tax_total ? `<td class="num">${money(l.tax_value || 0)}</td>` : ""}<td class="num">${money(l.unit_value * l.qty_base + (l.tax_value || 0))}</td>` : ""}</tr>`).join("")}</tbody></table>
    ${r.total != null ? `<p><b>الإجمالي المخصوم من حساب المورد: ${money(r.total)} ج</b></p>` : ""}</section>`;
}

// ------------------------------------------------------------------ transfers review (مراجعة التحويلات)
const TR_ST = { missing: ["b-warn", "⚠ لا توجد صورة"], pending: ["b-info", "ℹ بانتظار المراجعة"], ok: ["b-ok", "✓ تمت مراجعتها"], problem: ["b-err", "✕ بها مشكلة"], voided: ["b-plain", "ملغاة"] };
async function viewTransfers() {
  app.innerHTML = `<section class="panel" id="trRep"><div class="row between"><h1>مراجعة التحويلات (إنستاباي / فودافون كاش)</h1>${reportTools("tr")}</div>
    ${rangeBar("trRange", "week")}<div id="trBox"></div>
    <p class="muted noprint">قارن كل سطر برسائل البنك أو المحفظة، وافتح الفاتورة وحدد "وصل المبلغ" أو "بها مشكلة". يرفع البائع الصورة من شاشة البيع أو من الفاتورة.</p></section>`;
  let t = null;
  wireRange("trRange", async (f, to) => {
    try {
      t = await api(`/api/reports/transfers?from=${f}&to=${to}`);
      const T = t.totals;
      $("#trBox").innerHTML = `<div class="totals"><div>إجمالي التحويلات<b>${money(T.all)}</b></div><div class="t-ok">تمت مراجعتها<b>${money(T.ok)}</b></div>
        <div>بانتظار المراجعة<b>${money(T.pending)}</b></div><div class="${T.missing ? "t-warn" : ""}">بدون صورة<b>${money(T.missing)}</b></div><div class="${T.problem ? "t-err" : ""}">بها مشكلة<b>${money(T.problem)}</b></div></div>
        <div class="tablewrap mt"><table><thead><tr><th>الفاتورة</th><th>اليوم والوقت</th><th>المحفظة</th><th>مبلغ التحويل</th><th>البائع</th><th>الحالة</th></tr></thead><tbody>
        ${t.rows.map((r) => `<tr class="clickable" data-sale="${esc(r.id)}"><td><b>${r.sale_no}</b></td><td>${esc(dayOf(r.completed_at))} ${hhmm(r.completed_at)}</td><td>${esc(r.channel || "—")}</td>
          <td class="num"><b>${money(r.paid_transfer)}</b></td><td>${esc(r.cashier || "")}</td><td><span class="badge ${TR_ST[r.state][0]}">${TR_ST[r.state][1]}</span></td></tr>`).join("") || `<tr><td colspan="6" class="muted">لا توجد تحويلات في هذه الفترة</td></tr>`}</tbody></table></div>`;
      document.querySelectorAll("[data-sale]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/sales/${tr.dataset.sale}`; }));
    } catch (err) { toast(err.message, true); }
  });
  wireTools("tr", () => ({ title: "مراجعة التحويلات", subtitle: rangeText(t.from, t.to), el: $("#trRep"), sheets: [
    { name: "التحويلات", columns: [N("الفاتورة"), Tx("اليوم والوقت"), Tx("المحفظة"), M("مبلغ التحويل"), Tx("البائع"), Tx("الحالة")],
      rows: t.rows.map((r) => [r.sale_no, `${dayOf(r.completed_at)} ${hhmm(r.completed_at)}`, r.channel || "", r.paid_transfer, r.cashier || "", TR_ST[r.state][1].replace(/^[⚠ℹ✓✕] /, "")]),
      total: ["الإجمالي", "", "", t.totals.all, "", ""] }] }));
}

// ------------------------------------------------------------------ activity log (سجل العمليات)
function auditDetail(j) {
  if (!j) return "";
  try {
    const o = JSON.parse(j);
    return Object.entries(o).filter(([k]) => !["approved_by"].includes(k)).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ").slice(0, 160);
  } catch { return ""; }
}
async function viewAudit() {
  app.innerHTML = `<section class="panel" id="auRep"><div class="row between"><h1>سجل العمليات</h1>${reportTools("audit")}</div>
    <p class="muted noprint">تُسجَّل هنا كل عملية في البرنامج باسم من قام بها ووقتها، ولا يستطيع أحد تعديلها أو حذفها.</p>
    <div class="row noprint">${rangeBar("auRange", "today")}<label class="f">النوع <select id="auG"><option value="">الكل</option></select></label>
      <label class="f">الشخص <select id="auU"><option value="">الكل</option></select></label></div><div id="auBox"></div></section>`;
  let data = null;
  const draw = () => {
    const u = $("#auU").value, rows = data.rows.filter((r) => !u || r.user_name === u);
    $("#auBox").innerHTML = `${data.truncated ? `<p class="badge b-warn">⚠ أول 5000 عملية فقط — قلّل الفترة</p>` : ""}<div class="tablewrap"><table><thead><tr><th>الوقت</th><th>بواسطة</th><th>العملية</th><th>التفاصيل</th></tr></thead><tbody>
      ${rows.map((r) => `<tr><td>${esc(dayOf(r.at))} ${hhmm(r.at)}</td><td>${esc(r.user_name || "—")}</td><td>${esc(r.label)}${r.after_json?.includes("approved_by") ? ` <span class="badge b-info">بموافقة</span>` : ""}</td>
        <td class="muted small" data-raw>${esc(auditDetail(r.after_json))}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">لا توجد عمليات</td></tr>`}</tbody></table></div>`;
    return rows;
  };
  const load = async (f, t) => {
    data = await api(`/api/audit?from=${f}&to=${t}${$("#auG").value ? `&group=${$("#auG").value}` : ""}`);
    if ($("#auG").options.length === 1) $("#auG").insertAdjacentHTML("beforeend", Object.entries(data.groups).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join(""));
    const cur = $("#auU").value, names = [...new Set(data.rows.map((r) => r.user_name).filter(Boolean))];
    $("#auU").innerHTML = `<option value="">الكل</option>${names.map((n) => `<option ${n === cur ? "selected" : ""}>${esc(n)}</option>`).join("")}`;
    draw();
  };
  const get = wireRange("auRange", (f, t) => load(f, t).catch((e) => toast(e.message, true)));
  $("#auG").addEventListener("change", () => load(...get()).catch((e) => toast(e.message, true)));
  $("#auU").addEventListener("change", draw);
  wireTools("audit", () => { const rows = draw(); return { title: "سجل العمليات", subtitle: rangeText(data.from, data.to), el: $("#auRep"), sheets: [
    { name: "العمليات", columns: [Tx("الوقت"), Tx("بواسطة"), Tx("العملية"), Tx("التفاصيل")],
      rows: rows.map((r) => [`${dayOf(r.at)} ${hhmm(r.at)}`, r.user_name || "", r.label, auditDetail(r.after_json)]) }] }; });
}

// ------------------------------------------------------------------ shortages (النواقص)
const SH_REASON = { marked: ["b-warn", "⚠ مسجل ناقصًا"], below_min: ["b-warn", "⚠ تحت حد الطلب"], sold_out: ["b-err", "✕ نفد وكان يُباع"] };
const shPct = (bp) => `${(bp / 100).toFixed(2).replace(/\.?0+$/, "")}%`;
async function viewShortages() {
  const items = (await api("/api/shortages")).items;
  const it = (r) => ({ pack_size: r.pack_size, base_unit_name: r.base_unit_name });
  app.innerHTML = `<section class="panel" id="shRep"><div class="row between"><h1>النواقص (${items.length})</h1><div class="row">${ME.permissions.includes("shortages.book") ? `<a class="btn secondary" href="#/shortage-book">كشكول النواقص</a>` : ""}${reportTools("short")}</div></div>
    <p class="muted">أصناف سجّلها أحد ناقصة، أو وصلت إلى حد الطلب، أو نفدت وكانت تُباع في آخر 60 يومًا. تُزال العلامة تلقائيًا عند اعتماد فاتورة شراء الصنف.</p>
    <div class="tablewrap"><table><thead><tr><th>الصنف</th><th>السبب</th><th>الرصيد</th><th>حد الطلب</th><th>المبيع في 60 يومًا</th><th>المقترح</th><th>سعر الجمهور</th><th>آخر مورد</th><th>خصم آخر مرة</th><th>سعر الصيدلي آخر مرة</th><th>ملاحظة النواقص</th></tr></thead><tbody>
    ${items.map((r) => `<tr class="clickable" data-go="${esc(r.id)}"><td>${itemHtml(r)}</td><td>${r.reasons.map((x) => `<span class="badge ${SH_REASON[x][0]}">${SH_REASON[x][1]}</span>`).join(" ")}</td>
      <td>${esc(fmtStock(r.stock, it(r)) || "0")}</td><td>${r.min_stock ? esc(fmtStock(r.min_stock, it(r))) : "—"}</td><td>${esc(fmtStock(r.sold_60d, it(r)) || "0")}</td>
      <td><b>${r.suggest_base ? esc(fmtStock(r.suggest_base, it(r))) : "—"}</b></td><td>${r.public_price != null ? esc(money(r.public_price)) : "—"}</td><td>${esc(r.last_supplier || "—")}${r.last_date ? `<div class="muted small">${esc(r.last_date)}</div>` : ""}</td>
      <td>${r.last_discount_bp != null ? esc(shPct(r.last_discount_bp)) : "—"}</td><td>${r.last_net_price != null ? esc(money(r.last_net_price)) : "—"}</td>
      <td>${r.note || r.asked_qty ? `${esc(r.note || "")}${r.asked_qty ? `${r.note ? " · " : ""}<span class="shAsked">مطلوب</span> ${r.asked_qty}` : ""}${r.note_by_name ? ` <span class="muted small">(${esc(r.note_by_name)})</span>` : ""}` : "—"}
        ${ME.permissions.includes("items.write") ? `<button type="button" class="chip tgl shNote" data-id="${esc(r.id)}">اكتب</button>` : ""}</td></tr>`).join("") || `<tr><td colspan="11" class="muted">✓ لا توجد نواقص</td></tr>`}</tbody></table></div></section>`;
  document.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", (e) => {
    if (e.target.closest(".shNote")) return;                    // the note button is not a row link
    location.hash = `#/items/${tr.dataset.go}`;
  }));
  // what is written on the shortage: a note and the quantity asked for, kept with the item
  document.querySelectorAll(".shNote").forEach((b) => b.addEventListener("click", async () => {
    const r = items.find((x) => x.id === b.dataset.id); if (!r) return;
    const note = prompt(`ملاحظة على ${r.name_en || r.name_ar} (فاضية = مسح)`, r.note || "");
    if (note === null) return;
    const qty = prompt("الكمية المطلوبة (علب)؟ سيبه فاضي لو مش محدد", r.asked_qty || "");
    if (qty === null) return;
    try { await api(`/api/items/${encodeURIComponent(r.id)}/shortage-note`, { method: "POST", body: { note, qty: qty || null } }); viewShortages(); }
    catch (er) { toast(er.message, true); }
  }));
  wireTools("short", () => ({ title: "النواقص", subtitle: isoDay(new Date()), el: $("#shRep"), sheets: [
    { name: "النواقص", columns: [Tx("الصنف"), Tx("السبب"), Tx("الرصيد"), Tx("حد الطلب"), Tx("المبيع في 60 يومًا"), Tx("المقترح"), N("المقترح بالوحدة"), M("سعر الجمهور"), Tx("آخر مورد"), Tx("تاريخ آخر شراء"), { label: "خصم آخر مرة %", type: "num" }, M("سعر الصيدلي آخر مرة"), Tx("ملاحظة النواقص"), N("الكمية المطلوبة")],
      rows: items.map((r) => [r.name_en || r.name_ar, r.reasons.map((x) => SH_REASON[x][1].replace(/^[⚠✕] /, "")).join("، "), fmtStock(r.stock, it(r)) || "0",
        r.min_stock ? fmtStock(r.min_stock, it(r)) : "", fmtStock(r.sold_60d, it(r)) || "0", r.suggest_base ? fmtStock(r.suggest_base, it(r)) : "", r.suggest_base || "", r.public_price ?? "", r.last_supplier || "", r.last_date || "",
        r.last_discount_bp != null ? r.last_discount_bp / 100 : "", r.last_net_price ?? "", r.note || "", r.asked_qty ?? ""]) }] }));
}

// ------------------------------------------------------------------ كشكول النواقص (the shortage book)
// The owner, 14/12/2026: «هنضيف عليه شيء زي مجموعة الواتساب، اسمه كشكول النواقص». A message from any account,
// with its author and its time and up to four pictures, and one button that turns it into an item on the
// shortage list that already exists: the item is marked short and the message becomes its note. Nothing is sent
// anywhere: the text is in the program's database and the pictures are files on the pharmacy's own PC.
const sbkItemName = (m) => (PREFS.names === "both" && m.item_name_en && m.item_name_ar
  ? `${m.item_name_ar} / ${m.item_name_en}` : (m.item_name_ar || m.item_name_en || ""));
async function viewShortageBook() {
  const r = await api("/api/shortage-book?limit=500"), msgs = r.items || [];
  const canConv = ME.permissions.includes("shortages.convert");
  app.innerHTML = `<section class="panel" id="sbk">
    <div class="row between"><h1>كشكول النواقص (${msgs.length})</h1><a class="btn secondary" href="#/shortages">شاشة النواقص</a></div>
    <p class="muted">كل ما ينقص على الرف: اكتبه أو صوّره. كل رسالة باسم صاحبها ووقتها، والصور تُحفظ على جهاز الصيدلية ولا تُرسل إلى أي مكان.</p>
    ${msgs.length >= 500 ? `<p class="muted small">يظهر هنا آخر ٥٠٠ رسالة، والأقدم منها لا يظهر في الشاشة.</p>` : ""}
    <ul class="notes sbk-list">${msgs.map((m) => `<li data-msg="${esc(m.id)}"><div class="grow">
      <div><b>${esc(m.by_name || "")}</b> <span class="muted">· ${esc(stamp(m.created_at))}</span>
        ${m.converted_item_id ? `<span class="badge b-ok">✓ في النواقص <bdi>${esc(sbkItemName(m))}</bdi></span>` : ""}</div>
      ${m.body ? `<div class="sbk-text">${esc(m.body)}</div>` : ""}
      ${(m.images || []).length ? `<div class="proofs">${m.images.map((im) => `<figure><a href="/api/shortage-book/images/${esc(im.id)}" target="_blank"><img src="/api/shortage-book/images/${esc(im.id)}" alt="صورة في كشكول النواقص" loading="lazy"></a></figure>`).join("")}</div>` : ""}
      ${canConv && !m.converted_item_id ? `<button type="button" class="btn small secondary sbk-conv" data-id="${esc(m.id)}">حوّل إلى صنف في النواقص</button>` : ""}
    </div></li>`).join("") || `<li class="muted">لا توجد رسائل بعد: أول رسالة تكتبها تظهر هنا.</li>`}</ul></section>
  <form class="panel" id="sbkForm"><h2>رسالة جديدة</h2>
    <label class="f mt">الرسالة <textarea name="text" rows="3" maxlength="500" placeholder="مثال: أموكسيسيلين 500 خلص من الرف"></textarea></label>
    <label class="f mt">صور (حتى 4) <input type="file" name="image" accept="image/png,image/jpeg,image/webp" multiple></label>
    <div class="row mt"><button class="btn" type="submit">إرسال</button><span id="sbkState" class="muted"></span></div></form>`;
  const fileIn = $("#sbkForm input[type=file]");
  fileIn.addEventListener("change", () => {
    const n = (fileIn.files || []).length;
    $("#sbkState").textContent = n ? `${n} صورة مختارة` : "";
  });
  $("#sbkForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const files = [...(e.target.image.files || [])];
    if (!e.target.text.value.trim() && !files.length) { toast("اكتب الرسالة أو أضف صورة", true); return; }
    if (files.length > 4) { toast("أقصى عدد صور في الرسالة الواحدة 4", true); return; }
    const fd = new FormData();
    fd.append("text", e.target.text.value);
    files.forEach((f) => fd.append("image", f, f.name));
    const btn = e.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try { await api("/api/shortage-book", { method: "POST", form: fd }); toast("✓ تم إرسال الرسالة"); viewShortageBook(); }
    catch (err) { toast(err.message, true); btn.disabled = false; }
  });
  document.querySelectorAll(".sbk-conv").forEach((b) => b.addEventListener("click", () => sbkConvert(b.dataset.id)));
}
// one message -> one item on the shortage list: pick the item, and the quantity asked for if it is known
function sbkConvert(messageId) {
  const dlg = document.createElement("dialog");
  dlg.className = "approve";
  dlg.innerHTML = `<form method="dialog"><h2>حوّل الرسالة إلى صنف في النواقص</h2>
    <label class="f mt">الصنف <input id="sbkQ" autocomplete="off" placeholder="اسم الصنف أو الباركود"></label>
    <div id="sbkRes" class="sbk-res"></div>
    <label class="f mt">الكمية المطلوبة (علب) — اختياري <input id="sbkQty" inputmode="numeric"></label>
    <p class="muted">يُسجَّل الصنف ناقصًا، ويُكتب نص الرسالة ملاحظةً عليه في شاشة النواقص. لو الرسالة أطول من ٢٠٠ حرف، الملاحظة تأخذ أول ٢٠٠ حرف، والنص كامل يبقى في الكشكول.</p>
    <div class="row mt"><button class="btn" value="ok" id="sbkGo" disabled>حوّل</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
  document.body.append(dlg);
  dlg.showModal();
  dlg.addEventListener("close", () => dlg.remove(), { once: true });
  let picked = null, seq = 0, timer = null;
  const box = dlg.querySelector("#sbkRes");
  const search = async () => {
    const q = dlg.querySelector("#sbkQ").value.trim(), mine = ++seq;
    if (!q) { box.innerHTML = ""; return; }
    try {
      const res = await api(`/api/items?q=${encodeURIComponent(q)}&limit=20`);
      if (mine !== seq) return;
      const found = Array.isArray(res) ? res : (res.items || []);   // the items search answers with a list
      box.innerHTML = found.map((it) => `<button type="button" class="chip sbk-pick" data-id="${esc(it.id)}">${esc(it.name_ar || it.name_en || "")}${it.name_en && it.name_ar ? ` <span class="muted">${esc(it.name_en)}</span>` : ""}</button>`).join("")
        || `<p class="muted">لا يوجد صنف بهذا الاسم</p>`;
      box.querySelectorAll(".sbk-pick").forEach((b) => b.addEventListener("click", () => {
        box.querySelectorAll(".sbk-pick").forEach((x) => x.classList.remove("on"));
        b.classList.add("on");
        picked = b.dataset.id;
        dlg.querySelector("#sbkGo").disabled = false;
      }));
    } catch (err) { if (mine === seq) toast(err.message, true); }
  };
  dlg.querySelector("#sbkQ").addEventListener("input", () => {
    // a pick belongs to the search it came from: changing the words clears it, so the button never converts to an
    // item the person is no longer looking at (Codex on the merged patch, 14/12)
    picked = null;
    dlg.querySelector("#sbkGo").disabled = true;
    box.querySelectorAll(".sbk-pick").forEach((x) => x.classList.remove("on"));
    clearTimeout(timer); timer = setTimeout(search, 250);
  });
  dlg.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (e.submitter?.value === "cancel") { dlg.close(); return; }
    if (!picked) return;
    const btn = dlg.querySelector("#sbkGo");
    btn.disabled = true;
    try {
      await api(`/api/shortage-book/${encodeURIComponent(messageId)}/convert`,
        { method: "POST", body: { item_id: picked, qty: dlg.querySelector("#sbkQty").value || null } });
      dlg.close(); toast("✓ أُضيف إلى النواقص"); viewShortageBook();
    } catch (err) { toast(err.message, true); btn.disabled = false; }
  });
}

// ------------------------------------------------------------------ customers
const CL_KIND = { credit_sale: "فاتورة آجل", payment: "دفعة", return: "مرتجع", void: "إلغاء", opening: "رصيد أول المدة", adjustment: "تسوية", discount: "خصم مطالبة" };
async function viewCustomers(filter = "") {
  const canM = ME.permissions.includes("customers.manage");
  app.innerHTML = `<section class="panel" id="cuRep"><div class="row between"><h1>العملاء</h1>${ME.role === "owner" ? `<a class="btn secondary" href="#/customer-name-review">${NAME_REVIEW_TITLE}</a>` : ""}${reportTools("cust")}</div>
    <div class="row"><input id="cuQ" class="grow" placeholder="الاسم أو الموبايل أو الكود" autocomplete="off">
      <div class="seg2 small" id="cuF"><button data-f="" class="${!filter ? "on" : ""}">الكل</button><button data-f="debt" class="${filter === "debt" ? "on" : ""}">عليهم مستحقات</button><button data-f="credit" class="${filter === "credit" ? "on" : ""}">لهم رصيد</button><button data-f="refill" class="${filter === "refill" ? "on" : ""}">اقترب موعد طلبهم الشهري</button></div></div>
    <label class="f small">الترتيب <select id="cuSort"><option value="code">بالكود</option><option value="name">بالاسم</option><option value="balance" ${filter === "credit" ? "selected" : ""}>بالرصيد (الأكبر أولًا)</option></select></label>
    <table class="mt"><thead><tr><th>الكود</th><th>العميل</th><th>الهاتف</th><th>الرصيد</th><th>الطلب الشهري</th></tr></thead><tbody id="cuBody"></tbody></table><p id="cuSum"></p></section>
  ${canM ? `<section class="panel" id="cuDup" hidden></section>` : ""}
  ${ME.permissions.includes("contracts.manage") || ME.permissions.includes("sales.totals") ? `<section class="panel" id="ktBox"></section>` : ""}
  ${canM ? `<form class="panel row" id="cuNew"><h2 class="grow">عميل جديد</h2><label class="f">الاسم بالعربي <input name="name" lang="ar" required></label>
    <label class="f">اسم آخر (بالإنجليزية أو اسم الزوجة) <input name="name_alt"></label>
    <label class="f">الهاتف <input name="phone" inputmode="tel"></label><label class="f">هاتف 2 <input name="phone2" inputmode="tel"></label>
    <label class="f">العنوان <input name="address1" lang="ar"></label><label class="f">حد الآجل (ج) <input name="lim" type="number" min="0" value="0" class="narrow"></label>
    <button class="btn">أضف</button></form>` : ""}`;
  const today = isoDay(new Date());
  let cur = { list: [], f: "" };
  const load = async () => {
    const f = $("#cuF .on").dataset.f;
    const list = (await api(`/api/customers/all?q=${encodeURIComponent($("#cuQ").value)}${f ? `&only=${f}` : ""}&sort=${$("#cuSort").value}`)).customers;
    const debt = list.reduce((a, c) => a + Math.max(0, c.balance), 0), owed = list.reduce((a, c) => a + Math.max(0, -c.balance), 0), nOwed = list.filter((c) => c.balance < 0).length;
    $("#cuSum").innerHTML = `<b>${list.length} عميل${debt ? ` — عليهم ${money(debt)} ج` : ""}${owed ? ` — ${nOwed > 1 ? "لهم" : "له"} <bdi>${money(owed)}</bdi> ج` : ""}</b>${list.length >= 300 ? ` <span class="muted">(أول 300 — ابحث بالاسم عن الباقي)</span>` : ""}`;
    cur = { list, f };
    $("#cuBody").innerHTML = list.map((c) => `<tr class="clickable" data-go="${esc(c.id)}"><td class="num">${esc(c.estock_code ?? "")}</td><td><b>${esc(c.name)}</b>${c.name_alt ? `<div class="muted small">${esc(c.name_alt)}</div>` : ""}</td><td dir="ltr">${[c.phone, c.phone2, c.phone3].filter(Boolean).map(esc).join("<br>")}</td>
      <td>${c.balance > 0 ? `<span class="badge b-err">✕ ${money(c.balance)}</span>` : c.balance < 0 ? `<span class="badge b-warn">له <bdi>${money(-c.balance)}</bdi></span>` : `<span class="ok">✓ لا يوجد</span>`}</td>
      <td>${c.next_refill ? `<span class="badge ${c.next_refill <= today ? "b-err" : "b-warn"}">${c.next_refill <= today ? "✕ فات موعده" : "⚠"} ${esc(c.next_refill)}</span>` : "—"}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted">لا يوجد عملاء</td></tr>`;
    document.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/customers/${tr.dataset.go}`; }));

  };
  if ($("#ktBox")) renderContracts();
  // one number saved in two forms (010… and +20 10…) before the program kept one form (#324 M2-20)
  if ($("#cuDup")) api("/api/customers/phone-doubles").then((r) => {
    if (!r.doubles.length || !$("#cuDup")) return;
    $("#cuDup").innerHTML = `<h2>⚠ رقم واحد مسجل لأكثر من عميل</h2><p class="muted">الرقم نفسه مكتوب بصيغتين مختلفتين. راجع العملاء واترك الرقم لعميل واحد حتى لا يكون للمشتري الواحد حسابان آجلان.</p>
      <table><thead><tr><th>الرقم</th><th>العملاء</th></tr></thead><tbody>${r.doubles.map((d) => `<tr><td dir="ltr">${esc(d.phone)}</td>
      <td>${d.customers.map((c) => `<a href="#/customers/${esc(c.id)}">${esc(c.name)}</a>`).join("، ")}</td></tr>`).join("")}</tbody></table>`;
    $("#cuDup").hidden = false;
  }).catch(() => { /* the list stays without the notice */ });
  let t; $("#cuQ").addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 250); });
  let AUTO_SORT = filter === "credit" && $("#cuSort").value === "balance";
  $("#cuSort").addEventListener("change", () => { AUTO_SORT = false; load(); });
  const FT = { "": "كل العملاء", debt: "العملاء الذين عليهم مستحقات", credit: "العملاء الذين لهم رصيد", refill: "اقترب موعد طلبهم الشهري" };
  wireTools("cust", () => { const { list, f } = cur; return { title: "تقرير العملاء", subtitle: FT[f] + ($("#cuQ").value ? ` — بحث: ${$("#cuQ").value}` : ""), el: $("#cuRep"), sheets: [
    { name: "العملاء", columns: [Tx("الاسم"), Tx("اسم آخر"), Tx("هاتف"), Tx("هاتف 2"), Tx("هاتف 3"), Tx("العنوان"), Tx("العنوان 2"), M("عليه"), M("حد الآجل"), Dt("الطلب الشهري"), Tx("واتساب"), M("له")],
      rows: list.map((c) => [c.name, c.name_alt || "", c.phone || "", c.phone2 || "", c.phone3 || "", c.address1 || "", c.address2 || "", Math.max(0, c.balance), c.credit_limit, c.next_refill || "", c.whatsapp_ok ? "موافق" : "", Math.max(0, -c.balance)]) }] }; });
  document.querySelectorAll("#cuF [data-f]").forEach((b) => b.addEventListener("click", () => { document.querySelectorAll("#cuF button").forEach((x) => x.classList.toggle("on", x === b));
    // «لهم رصيد» opens biggest-first (#291); leaving it puts back the order that was only set for it
    if (b.dataset.f === "credit") { if ($("#cuSort").value === "code") { $("#cuSort").value = "balance"; AUTO_SORT = true; } } else if (AUTO_SORT) { $("#cuSort").value = "code"; AUTO_SORT = false; }
    load(); }));
  $("#cuNew")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { const r = await api("/api/customers", { method: "POST", body: { name: e.target.name.value, name_alt: e.target.name_alt.value || null, phone: e.target.phone.value || null, phone2: e.target.phone2.value || null, address1: e.target.address1.value || null, credit_limit: toPiasters(e.target.lim.value) || 0 } }); location.hash = `#/customers/${r.id}`; }
    catch (err) { toast(err.message, true); }
  });
  // (د) the list comes back with the same search, the same filter and the same order, then asks the server
  // also when he comes back from a customer's card: the list keeps its own search, filter and order
  const restore = screenRestoreFor("customers", "#/customers") || { state: screenMemory.read("customers")?.state };
  if (restore?.state) {
    const s = restore.state;
    if (typeof s.q === "string") $("#cuQ").value = s.q;
    if (typeof s.only === "string") document.querySelectorAll("#cuF button").forEach((b) => b.classList.toggle("on", b.dataset.f === s.only));
    if (s.sort && $("#cuSort").querySelector(`option[value="${CSS.escape(s.sort)}"]`)) $("#cuSort").value = s.sort;
    AUTO_SORT = s.only === "credit" && $("#cuSort").value === "balance";
    applyScreenScroll({ win: s.scroll?.win || 0 });
  }
  SCREEN_CAPTURE = () => ({ kind: "customers", hash: "#/customers", state: {
    q: $("#cuQ")?.value || "", only: $("#cuF .on")?.dataset.f || "", sort: $("#cuSort")?.value || "code",
    scroll: { win: Math.round(window.scrollY || 0) },
  } });
  load();
}

// contracts (التعاقدات): agreed discount for a company's / union's members
async function renderContracts(edit = null) {
  const box = $("#ktBox"); if (!box) return;
  const list = (await api("/api/contracts")).contracts, canK = ME.permissions.includes("contracts.manage"), e = edit ? list.find((x) => x.id === edit) : null;
  box.innerHTML = `<div class="row between"><h2>التعاقدات</h2></div>
    <p class="muted">شركة أو نقابة أو نادٍ له خصم متفق عليه: نسبة للمحلي ونسبة للمستورد. اربط العميل بالتعاقد من ملفه، ويُطبَّق الخصم تلقائيًا في شاشة البيع (ولا ينزل السعر عن التكلفة دون موافقة المالك).</p>
    <table><thead><tr><th>الجهة</th><th>خصم المحلي</th><th>خصم المستورد</th><th>عملاء</th><th></th></tr></thead><tbody>
    ${list.map((x) => `<tr class="${x.is_active ? "" : "muted"}"><td><b>${esc(x.name)}</b>${x.note ? `<div class="muted small">${esc(x.note)}</div>` : ""}${x.is_active ? "" : " <span class='badge b-plain'>موقوف</span>"}</td>
      <td>${pct(x.discount_local_bp)}%</td><td>${pct(x.discount_imported_bp)}%</td><td>${x.customers}</td>
      <td class="row">${ME.permissions.includes("sales.totals") ? `<button class="btn small secondary" data-ktrep="${esc(x.id)}">فواتيرهم</button>` : ""}${canK ? `<button class="btn small secondary" data-ktedit="${esc(x.id)}">تعديل</button>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted">لا توجد تعاقدات</td></tr>`}</tbody></table>
    ${canK ? `<form id="ktForm" class="row mt"><label class="f grow">اسم الجهة <input name="n" required value="${esc(e?.name || "")}" placeholder="مثال: نقابة المهندسين"></label>
      <label class="f">خصم المحلي % <input class="narrow" name="l" type="number" min="0" max="50" step="0.5" value="${e ? pct(e.discount_local_bp) : ""}"></label>
      <label class="f">خصم المستورد % <input class="narrow" name="i" type="number" min="0" max="50" step="0.5" value="${e ? pct(e.discount_imported_bp) : ""}"></label>
      <label class="f grow">ملاحظة <input name="note" value="${esc(e?.note || "")}"></label>
      ${e ? `<label class="chk"><input type="checkbox" name="act" ${e.is_active ? "checked" : ""}> مفعّل</label>` : ""}
      <button class="btn small">${e ? "احفظ التعديل" : "أضف تعاقد"}</button>${e ? `<button type="button" class="btn small secondary" id="ktCancel">إلغاء</button>` : ""}</form>` : ""}
    <div id="ktRep" class="mt"></div>`;
  $("#ktForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault(); const f = ev.target;
    const body = { name: f.n.value, discount_local_bp: toBp(f.l.value) ?? 0, discount_imported_bp: toBp(f.i.value) ?? 0, note: f.note.value || null };
    if (e) body.is_active = f.act.checked;
    try { await api(`/api/contracts${e ? `/${e.id}` : ""}`, { method: "POST", body }); toast("تم الحفظ"); renderContracts(); } catch (err) { toast(err.message, true); }
  });
  $("#ktCancel")?.addEventListener("click", () => renderContracts());
  box.querySelectorAll("[data-ktedit]").forEach((b) => b.addEventListener("click", () => renderContracts(b.dataset.ktedit)));
  box.querySelectorAll("[data-ktrep]").forEach((b) => b.addEventListener("click", () => {
    const x = list.find((y) => y.id === b.dataset.ktrep);
    $("#ktRep").innerHTML = `<section class="panel" id="ktRepBox"><div class="row between"><h3>فواتير ${esc(x.name)}</h3>${reportTools("kt")}</div>${rangeBar("ktRange", "last")}<div id="ktRepOut"></div></section>`;
    let r = null;
    wireRange("ktRange", async (f, t) => {
      try {
        r = await api(`/api/contracts/${x.id}/report?from=${f}&to=${t}`);
        $("#ktRepOut").innerHTML = `<div class="totals"><div>الفواتير<b>${r.rows.length}</b></div><div>الإجمالي<b>${money(r.totals.total)}</b></div><div>الخصم<b>${money(r.totals.discount_total)}</b></div><div>آجل<b>${money(r.totals.on_credit)}</b></div><div>مرتجع<b>${money(r.totals.returned_total)}</b></div></div>
          <table class="mt"><thead><tr><th>الفاتورة</th><th>اليوم</th><th>العميل</th><th>الإجمالي</th><th>الخصم</th><th>آجل</th></tr></thead><tbody>
          ${r.rows.map((y) => `<tr class="clickable" data-sale="${esc(y.id)}"><td>${y.sale_no}</td><td>${esc(dayOf(y.completed_at))}</td><td>${esc(y.customer)}</td><td class="num">${money(y.total)}</td><td class="num">${money(y.discount_total)}</td><td class="num">${money(y.on_credit)}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">لا توجد فواتير</td></tr>`}</tbody></table>`;
        document.querySelectorAll("#ktRepOut [data-sale]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/sales/${tr.dataset.sale}`; }));
      } catch (err) { toast(err.message, true); }
    });
    wireTools("kt", () => ({ title: `فواتير تعاقد ${x.name}`, subtitle: rangeText(r.from, r.to), el: $("#ktRepBox"), sheets: [
      { name: "الفواتير", columns: [N("الفاتورة"), Dt("اليوم"), Tx("العميل"), M("الإجمالي"), M("الخصم"), M("آجل"), M("مرتجع")],
        rows: r.rows.map((y) => [y.sale_no, dayOf(y.completed_at), y.customer, y.total, y.discount_total, y.on_credit, y.returned_total]),
        total: ["الإجمالي", "", "", r.totals.total, r.totals.discount_total, r.totals.on_credit, r.totals.returned_total] }] }));
  }));
}

async function viewCustomer(id) {
  const c = await api(`/api/customers/${id}`), canM = ME.permissions.includes("customers.manage");
  // the payment methods list needs the sale permission: without it the collection is still offered, with no method
  // choice (#348 Codex P2), and nothing asks for an approval PIN just to open the customer
  const chans = canM && c.balance > 0 && ME.permissions.includes("sales.create")
    ? (await api("/api/payment-channels")).channels.filter((x) => x.is_active) : [];
  const it = (r) => ({ pack_size: r.pack_size, base_unit_name: r.base_unit_name });
  app.innerHTML = `<section class="panel"><a href="#/customers">العملاء</a><div class="row between"><h1>${esc(c.name)}</h1>
      ${ME.permissions.includes("sales.create") ? `<button class="btn" id="cuSale">فاتورة له</button>` : ""}</div>
    <div class="formgrid"><label class="f">الاسم بالعربي <input id="cName" value="${esc(c.name)}" ${canM ? "" : "disabled"}></label>
      <label class="f">اسم آخر (بالإنجليزية أو اسم الزوجة) <input id="cName2" value="${esc(c.name_alt || "")}" ${canM ? "" : "disabled"}></label>
      <label class="f">الهاتف <input id="cPhone" value="${esc(c.phone || "")}" inputmode="tel" ${canM ? "" : "disabled"}></label>
      <label class="f">هاتف 2 <input id="cPhone2" value="${esc(c.phone2 || "")}" inputmode="tel" ${canM ? "" : "disabled"}></label>
      <label class="f">هاتف 3 <input id="cPhone3" value="${esc(c.phone3 || "")}" inputmode="tel" ${canM ? "" : "disabled"}></label>
      <label class="f">العنوان 1 <input id="cAddr1" value="${esc(c.address1 || "")}" ${canM ? "" : "disabled"}></label>
      <label class="f">العنوان 2 (اختياري) <input id="cAddr2" value="${esc(c.address2 || "")}" ${canM ? "" : "disabled"}></label>
      <label class="f">حد الآجل (ج) <input id="cLim" type="number" min="0" value="${moneyInput(c.credit_limit)}" ${canM ? "" : "disabled"}></label>
      <label class="f">ملاحظات <input id="cNotes" value="${esc(c.notes || "")}" ${canM ? "" : "disabled"}></label></div>
    <label class="chk mt"><input type="checkbox" id="cWa" ${c.whatsapp_ok ? "checked" : ""} ${canM ? "" : "disabled"}> يوافق على تلقي رسائل واتساب منا (تذكير الطلب الشهري)</label>
    <div class="row mt" id="cKt">${c.contract ? `<span class="chip">🤝 تعاقد: ${esc(c.contract.name)} — محلي ${pct(c.contract.discount_local_bp)}% / مستورد ${pct(c.contract.discount_imported_bp)}%</span>` : `<span class="muted">ليس على تعاقد</span>`}
      ${ME.permissions.includes("contracts.manage") ? `<select id="cKtSel"><option value="">— بدون تعاقد —</option></select><button class="btn small secondary" id="cKtSave">اربط</button>` : ""}</div>
    ${canM ? `<button class="btn small secondary mt" id="cSave">احفظ</button>` : ""}</section>
  <div class="totals"><div class="${c.balance > 0 ? "t-err" : "t-ok"}">${c.balance > 0 ? "✕ عليه" : c.balance < 0 ? "له" : "✓ لا شيء عليه"}<b>${money(Math.abs(c.balance))} ج</b><span>الحد المسموح ${money(c.credit_limit)} ج</span></div>
    <div class="${c.whatsapp_ok ? "t-ok" : ""}">${c.whatsapp_ok ? "✓ موافق على واتساب" : "لا يوافق على الرسائل"}<b>${esc(c.phone || "—")}</b></div></div>
  ${canM && c.balance > 0 ? `<form class="panel row" id="cPay"><h2 class="grow">تحصيل من الحساب</h2><label class="f">المبلغ (ج) <input name="a" type="number" step="0.01" min="0" required></label>
    <label class="f">المصدر <select name="m"><option value="cash">نقدًا في الخزينة</option><option value="card">فيزا</option><option value="transfer">محفظة إلكترونية</option></select></label>
    <label class="f" id="cPayCh" hidden>عن طريق <select name="ch"></select></label><button class="btn">سجّل</button></form>` : ""}
  <div class="grid2">
    <section class="panel" id="cUsual"><h2>أدوية العميل</h2><p class="muted">بيتحمل…</p></section>
    <section class="panel"><div class="row between"><h2>الطلب الشهري</h2>${c.refills.length && ME.permissions.includes("sales.create") ? `<span class="row"><button class="btn small" id="cPrep">جهّز الطلب في شاشة البيع</button>${c.whatsapp_ok && c.wa.length && canM ? `<button class="btn small secondary" id="cWaSend">📲 ذكّره عبر واتساب</button>` : ""}</span>` : ""}</div>
      ${c.reminded_at ? `<p class="muted small">آخر تذكير أُرسل: ${esc(dayOf(c.reminded_at))}</p>` : ""}
      <table><thead><tr><th>الصنف</th><th>الكمية</th><th>كل</th><th>ميعاده</th><th>متوفر لدينا؟</th><th></th></tr></thead><tbody>
      ${c.refills.map((r) => `<tr><td>${itemHtml(r)}</td><td>${esc(fmtStock(r.qty_base, it(r)))}</td><td>${r.every_days} يوم</td>
        <td><span class="badge ${r.days_left < 0 ? "b-err" : r.days_left <= 5 ? "b-warn" : "b-ok"}">${r.days_left < 0 ? `✕ متأخر ${-r.days_left} يوم` : r.days_left <= 5 ? `⚠ بعد ${r.days_left} يوم` : `✓ ${esc(r.due)}`}</span></td>
        <td>${r.in_stock ? `<span class="ok">✓ موجود</span>` : `<span class="badge b-warn">⚠ غير كافٍ — اطلب</span>`}</td>
        <td>${canM ? `<button class="btn small secondary" data-rrm="${esc(r.item_id)}">إزالة</button>` : ""}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">لا يوجد طلب شهري</td></tr>`}</tbody></table>
      ${c.suggest_refills.length && canM ? `<p class="badge b-info mt">ℹ اشترى هذه الأصناف في 3 أشهر أو أكثر — غالبًا علاج شهري:</p>
        <ul class="plain">${c.suggest_refills.map((r) => `<li>${itemHtml(r)} (${r.months} شهور) <button class="btn small secondary" data-radd="${esc(r.item_id)}" data-rq="${r.qty_base}">أضفه إلى الطلب الشهري</button></li>`).join("")}</ul>` : ""}
      ${canM ? `<form class="row mt" id="rAdd"><input id="rQ" class="grow" placeholder="أضف صنفًا إلى الطلب الشهري (اسم أو باركود)" autocomplete="off">
        <input id="rQty" type="number" min="1" value="1" class="narrow" title="الكمية بالعلبة"><select id="rEvery"><option value="30">كل شهر</option><option value="15">كل 15 يومًا</option><option value="60">كل شهرين</option></select>
        <button class="btn small">أضف</button></form><div id="rRes" class="cands"></div>` : ""}
      <p class="muted">البرنامج يقترح وأنت تؤكد. لا تُرسل أي رسالة تلقائيًا: زر واتساب يفتح المحادثة والرسالة جاهزة، وأنت من يضغط إرسال. ولا تحتوي الرسالة على اسم الدواء.</p></section>
    <section class="panel"><h2>الحساب</h2><table><thead><tr><th>التاريخ</th><th>البيان</th><th>المبلغ</th></tr></thead><tbody>
      ${!c.ledger ? `<tr><td colspan="3" class="muted">حساب العميل بيظهر لمسؤول العملاء بس</td></tr>` : c.ledger.map((l) => `<tr><td>${esc(dayOf(l.created_at))}</td><td>${esc(CL_KIND[l.kind] || l.kind)}${l.note ? ` — ${esc(l.note)}` : ""}</td>
        <td class="num ${l.amount < 0 ? "ok" : ""}">${l.amount < 0 ? "− " : "+ "}${money(Math.abs(l.amount))}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">لا توجد حركات</td></tr>`}</tbody></table>
      <h2 class="mt">آخر الفواتير</h2><ul class="plain">${c.sales.map((x) => `<li><a href="#/sales/${esc(x.id)}">فاتورة ${x.sale_no}</a> — ${money(x.total)} ج — ${esc(dayOf(x.completed_at))}</li>`).join("") || `<li class="muted">لا يوجد</li>`}</ul></section>
  </div>`;
  $("#cSave")?.addEventListener("click", async () => {
    try { await api(`/api/customers/${id}`, { method: "PATCH", body: { name: $("#cName").value, name_alt: $("#cName2").value || null, phone: $("#cPhone").value || null, phone2: $("#cPhone2").value || null, phone3: $("#cPhone3").value || null, address1: $("#cAddr1").value || null, address2: $("#cAddr2").value || null, notes: $("#cNotes").value || null, credit_limit: toPiasters($("#cLim").value) || 0, whatsapp_ok: $("#cWa").checked } }); toast("تم الحفظ"); viewCustomer(id); }
    catch (err) { toast(err.message, true); }
  });
  const cp = $("#cPay");
  cp?.m.addEventListener("change", () => {
    const list = chans.filter((x) => x.kind === cp.m.value);
    $("#cPayCh").hidden = cp.m.value === "cash" || !list.length;
    cp.ch.innerHTML = list.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("");
  });
  $("#cPay")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    await withBusy(f.querySelector("button:not([type=button])"), async () => {
      try { await api(`/api/customers/${id}/payments`, { method: "POST", body: { amount: toPiasters(f.a.value), method: f.m.value, channel_id: f.ch?.value || null } }); toast("✓ تم التسجيل"); viewCustomer(id); }
      catch (err) { toast(err.message, true); }
    });
  });
  // openDraft, not a bare SALE: the payment choice (credit, a split) left on another open invoice must not
  // become this invoice's payment
  const toPos = async (sid) => { await openDraft(sid); location.hash = "#/pos"; };
  $("#cuSale")?.addEventListener("click", async () => {
    try { const d = await api("/api/sales", { method: "POST", body: { customer_id: id } }); await toPos(d.id); } catch (err) { toast(err.message, true); }
  });
  if ($("#cKtSel")) {
    api("/api/contracts").then((r) => { $("#cKtSel").insertAdjacentHTML("beforeend", r.contracts.filter((x) => x.is_active).map((x) => `<option value="${esc(x.id)}" ${c.contract?.id === x.id ? "selected" : ""}>${esc(x.name)}</option>`).join("")); });
    $("#cKtSave").addEventListener("click", async () => {
      try { await api(`/api/customers/${id}/contract`, { method: "POST", body: { contract_id: $("#cKtSel").value || null } }); toast("تم الحفظ"); viewCustomer(id); } catch (err) { toast(err.message, true); }
    });
  }
  $("#cWaSend")?.addEventListener("click", async () => {
    const w = window.open("", "_blank");
    try { const r = await api(`/api/customers/${id}/refills`, { method: "POST", body: { whatsapp: true } }); if (w) { w.opener = null; w.location = r.url; } else location.href = r.url; }
    catch (err) { w?.close(); toast(err.message, true); }
  });
  const usualBox = $("#cUsual");            // this customer's own panel (Codex P2 on #419: a late answer for A never fills B)
  // M-030: the same read needs customers.manage, and without it the 403 would open an owner-PIN dialog nobody on
  // this page can give. The panel is left out; the rest of the page is unchanged.
  if (!ME.permissions.includes("customers.manage")) usualBox?.remove();
  else api(`/api/customers/${id}/usual`).then(({ items }) => {       // U3-6 «أدوية العميل»: last 6 months
    if (!usualBox?.isConnected) return;
    usualBox.innerHTML = `<h2>أدوية العميل <span class="muted small">(آخر 6 شهور)</span></h2>${items.length ? `<table><thead><tr><th>الصنف</th><th>مرات الشراء</th><th>آخر مرة</th><th>الكمية المعتادة</th><th>ميعاد الطلب الشهري</th><th>متوفر؟</th></tr></thead><tbody>
      ${items.map((x) => `<tr><td>${itemHtml(x)}</td><td class="num">${x.times}</td><td>${esc(dayOf(x.last_at))}</td><td>${esc(fmtStock(x.last_qty || 1, x))}</td>
        <td>${x.refill_due ? `${esc(x.refill_due)}${x.refill_days_left <= 0 ? ` <span class="badge b-warn">جه ميعاده</span>` : ""}` : "—"}</td><td>${x.in_stock ? "✓" : `<span class="badge b-err">لا</span>`}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">مفيش مشتريات في آخر 6 شهور</p>`}`;
  }).catch(() => { if (usualBox?.isConnected) usualBox.remove(); });
  $("#cPrep")?.addEventListener("click", async () => {
    try { const r = await api(`/api/customers/${id}/refills`, { method: "POST", body: { prepare: true } }); await toPos(r.sale_id); } catch (err) { toast(err.message, true); }
  });
  document.querySelectorAll("[data-rrm]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirmInline(b)) return;
    try { await api(`/api/customers/${id}/refills`, { method: "POST", body: { remove: true, item_id: b.dataset.rrm } }); viewCustomer(id); } catch (err) { toast(err.message, true); }
  }));
  document.querySelectorAll("[data-radd]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/customers/${id}/refills`, { method: "POST", body: { item_id: b.dataset.radd, qty_base: +b.dataset.rq, every_days: 30 } }); viewCustomer(id); } catch (err) { toast(err.message, true); }
  }));
  let picked = null;
  $("#rQ")?.addEventListener("input", async (e) => {
    picked = null;
    const v = e.target.value.trim(); if (v.length < 2) return;
    const f = await findItems(v, 6);
    $("#rRes").innerHTML = hintHtml(f.hint) + f.items.map((r, i) => `<button type="button" class="btn small secondary" data-rp="${i}">${itemHtml(r)}</button>`).join("");
    $("#rRes").querySelectorAll("[data-rp]").forEach((b) => b.addEventListener("click", () => { picked = f.items[+b.dataset.rp]; $("#rQ").value = itemText(picked); $("#rRes").innerHTML = ""; }));
  });
  $("#rAdd")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!picked) return toast("اختر الصنف من القائمة", true);
    try { await api(`/api/customers/${id}/refills`, { method: "POST", body: { item_id: picked.id, qty_base: (+$("#rQty").value || 1) * picked.pack_size, every_days: +$("#rEvery").value } }); viewCustomer(id); }
    catch (err) { toast(err.message, true); }
  });
}

// ------------------------------------------------------------------ expenses
const EX_ST = { pending: ["b-warn", "⚠ بانتظار الموافقة"], approved: ["b-ok", "✓ معتمد"], rejected: ["b-err", "✕ مرفوض"] };
async function viewExpenses(period) {
  const pr = periodPresets().month, [pf, pt] = period || [isoDay(pr[1]), isoDay(pr[2])];
  const [r, accs] = await Promise.all([api(`/api/expenses?from=${pf}&to=${pt}`), moneyAccounts(true)]), canA = ME.permissions.includes("expenses.approve");
  const pending = r.expenses.filter((e) => e.status === "pending");
  app.innerHTML = `<form class="panel" id="exNew"><h1>تسجيل مصروف</h1>
    <div class="formgrid"><label class="f">البند <select name="cat">${r.categories.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("")}</select></label>
      <label class="f">المبلغ (ج) <input name="a" type="number" step="0.25" min="0" required></label>
      <label class="f">اتدفع من <select name="from">${srcOptions(accs, "drawer")}</select></label>
      <label class="f"><span>التاريخ</span> ${dmyField('name="d"', isoDay(new Date()))}</label>
      <label class="f">ملاحظة <input name="n" placeholder="مثال: أكياس + بكرة إيصالات"></label></div>
    <button class="btn mt">سجّل</button>
    <p class="muted">${ME.role === "owner" ? "مصروفاتك تُعتمد مباشرة." : `ينتظر المصروف موافقة ${canA ? "المالك إذا كان أكبر من " + money(r.manager_limit) + " ج" : "المدير أو المالك"} قبل احتسابه.`}</p></form>
  ${canA && pending.length ? `<section class="panel"><h2>⚠ بانتظار موافقتك (${pending.length})</h2>${exTable(pending, true)}</section>` : ""}
  ${canA ? `<section class="panel" id="scBox"></section>` : ""}
  <section class="panel" id="exRep"><div class="row between"><h2>المصروفات — ${subSpan(pf, pt)}</h2>${reportTools("exp")}</div>
    <div class="row between noprint"><div id="exRangeBox"></div>${ME.permissions.includes("costs.read") ? `<a href="#/profit">تقرير الربح</a>` : ""}</div>
    ${exTable(r.expenses, false)}
    <p><b>الإجمالي المعتمد: ${money(r.totals ? r.totals.approved : r.expenses.filter((e) => e.status === "approved").reduce((a, e) => a + e.amount, 0))} ج</b></p>
    ${canA ? `<form class="row mt" id="exCat"><input name="n" placeholder="بند جديد" required><button class="btn small secondary">أضف بند</button></form>` : ""}</section>`;
  if (canA) renderSchedules(r.categories, null, accs);
  $("#exRangeBox").innerHTML = rangeBar("exRange");
  setDmy($("#exRange [data-rf]"), pf); setDmy($("#exRange [data-rt]"), pt);
  $("#exRange").querySelectorAll("[data-rp]").forEach((x) => x.classList.toggle("on", false));
  let first = true;
  wireRange("exRange", (f, t) => { if (first) { first = false; return; } viewExpenses([f, t]); });
  wireTools("exp", () => ({ title: "المصروفات", subtitle: rangeText(pf, pt), el: $("#exRep"), sheets: [
    { name: "المصروفات", columns: [Dt("التاريخ"), Tx("البند"), Tx("ملاحظة"), M("المبلغ"), Tx("المصدر"), Tx("سجّله"), Tx("الحالة")],
      rows: r.expenses.map((e) => [e.spent_on, e.category, e.note || "", e.amount, srcName(e), e.by_name || "", EX_ST[e.status][1]]) }] }));
  $("#exNew").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    await withBusy(f.querySelector("button:not([type=button])"), async () => {
      try { const x = await api("/api/expenses", { method: "POST", body: { category_id: f.cat.value, amount: toPiasters(f.a.value), paid_from: f.from.value, spent_on: dmySent(f.d), note: f.n.value || null } });
        toast(x.status === "approved" ? "✓ سُجّل واعتُمد" : "سُجّل — بانتظار الموافقة"); viewExpenses(); }
      catch (err) { toast(err.message, true); }
    });
  });
  $("#exCat")?.addEventListener("submit", async (e) => { e.preventDefault(); try { await api("/api/expenses", { method: "POST", body: { new_category: e.target.n.value } }); viewExpenses(); } catch (err) { toast(err.message, true); } });
  document.querySelectorAll("[data-exok]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/expenses/${b.dataset.exok}/decide`, { method: "POST", body: { approve: true } }); viewExpenses(); } catch (err) { toast(err.message, true); }
  }));
  document.querySelectorAll("[data-exno]").forEach((b) => b.addEventListener("click", async () => {
    const reason = prompt("سبب الرفض:"); if (!reason) return;
    try { await api(`/api/expenses/${b.dataset.exno}/decide`, { method: "POST", body: { approve: false, reason } }); viewExpenses(); } catch (err) { toast(err.message, true); }
  }));
}
const EVERY_T = { 1: "كل شهر", 2: "كل شهرين", 3: "كل 3 أشهر", 6: "كل 6 أشهر", 12: "كل سنة" };
const SC_ST = { late: ["b-err", "✕ فات موعده"], soon: ["b-warn", "⚠ اقترب"], later: ["b-ok", "✓"] };
async function renderSchedules(cats, edit = null, accs = null) {
  accs = accs || await moneyAccounts();
  const list = (await api("/api/expense-schedules")).schedules, box = $("#scBox");
  if (!box) return;
  const e = edit ? list.find((x) => x.id === edit) : null, v = (k, d = "") => esc(e ? e[k] ?? d : d);
  box.innerHTML = `<h2>المصروفات المجدولة (الإيجار، الكهرباء، الإنترنت…)</h2>
    <p class="muted">يصلك تذكير قبل موعد كل بند بعدد الأيام الذي تختاره، ويستمر التذكير حتى يُسجَّل. ويخضع التسجيل لقواعد الموافقة والخزينة نفسها.</p>
    <div class="tablewrap"><table><thead><tr><th>البند</th><th>المبلغ</th><th>الموعد</th><th>التذكير قبلها</th><th>القادم</th><th></th></tr></thead><tbody>
    ${list.map((x) => `<tr class="${x.is_active ? "" : "muted"}"><td><b>${esc(x.name)}</b><div class="muted small">${esc(x.category)}${x.note ? ` · ${esc(x.note)}` : ""}</div></td>
      <td class="num">${x.amount ? money(x.amount) : "<span class='muted'>متغير</span>"}</td><td>يوم ${x.day_of_month} · ${EVERY_T[x.every_months]}</td><td>${x.remind_days} يوم</td>
      <td>${!x.is_active ? "موقوف" : x.next ? `<span class="badge ${SC_ST[x.next.state][0]}">${SC_ST[x.next.state][1]} ${esc(x.next.due)}</span>` : "—"}${x.last_paid ? `<div class="muted small">آخر مرة: ${esc(x.last_paid)}</div>` : ""}</td>
      <td class="row">${x.is_active && x.next ? `${x.amount ? "" : `<input class="narrow" type="number" min="0" step="0.01" placeholder="المبلغ" data-scamt="${esc(x.id)}">`}
        <button class="btn small" data-scpay="${esc(x.id)}" data-p="${esc(x.next.period)}">سجّل الدفع</button><button class="btn small secondary" data-scskip="${esc(x.id)}" data-p="${esc(x.next.period)}">ليس هذه المرة</button>` : ""}
        <button class="btn small secondary" data-scedit="${esc(x.id)}">تعديل</button></td></tr>`).join("") || `<tr><td colspan="6" class="muted">لا توجد بنود مجدولة بعد</td></tr>`}</tbody></table></div>
    <form id="scForm" class="mt"><h3>${e ? `تعديل: ${esc(e.name)}` : "بند مجدول جديد"}</h3><div class="formgrid">
      <label class="f">الاسم <input name="name" required value="${v("name")}" placeholder="مثال: إيجار الصيدلية"></label>
      <label class="f">بند المصروف <select name="cat">${cats.map((c) => `<option value="${esc(c.id)}" ${e && e.category_id === c.id ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></label>
      <label class="f">المبلغ (ج) — اتركه فارغًا إذا كان متغيرًا <input name="a" type="number" min="0" step="0.01" value="${e && e.amount ? moneyInput(e.amount) : ""}"></label>
      <label class="f">يوم الاستحقاق في الشهر <input name="day" type="number" min="1" max="31" required value="${v("day_of_month", 1)}"></label>
      <label class="f">يتكرر <select name="every">${Object.entries(EVERY_T).map(([k, t]) => `<option value="${k}" ${e && e.every_months === +k ? "selected" : ""}>${t}</option>`).join("")}</select></label>
      <label class="f">ذكّرني قبله بكم يوم <input name="rd" type="number" min="0" max="60" required value="${v("remind_days", 3)}"></label>
      <label class="f">يتدفع من <select name="from">${srcOptions(accs, e ? e.account_id || e.paid_from : "treasury")}</select></label>
      <label class="f">أول شهر <input name="start" type="month" value="${v("start_month", isoDay(new Date()).slice(0, 7))}"></label>
      <label class="f">ملاحظة <input name="note" value="${v("note")}"></label></div>
      ${e ? `<label class="chk"><input type="checkbox" name="active" ${e.is_active ? "checked" : ""}> مفعّل</label>` : ""}
      <div class="row mt"><button class="btn">${e ? "احفظ التعديل" : "أضف"}</button>${e ? `<button type="button" class="btn secondary" id="scCancel">إلغاء</button>` : ""}</div></form>`;
  $("#scForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.target, body = { name: f.name.value, category_id: f.cat.value, amount: f.a.value ? toPiasters(f.a.value) : null, day_of_month: +f.day.value,
      every_months: +f.every.value, remind_days: +f.rd.value, paid_from: f.from.value, start_month: f.start.value, note: f.note.value || null };
    if (e) body.is_active = f.active.checked;
    try { await api(`/api/expense-schedules${e ? `/${e.id}` : ""}`, { method: "POST", body }); toast("تم الحفظ"); renderSchedules(cats, null, accs); }
    catch (err) { toast(err.message, true); }
  });
  $("#scCancel")?.addEventListener("click", () => renderSchedules(cats, null, accs));
  box.querySelectorAll("[data-scedit]").forEach((b) => b.addEventListener("click", () => { renderSchedules(cats, b.dataset.scedit, accs).then(() => $("#scForm").scrollIntoView()); }));
  box.querySelectorAll("[data-scpay]").forEach((b) => b.addEventListener("click", async () => {
    const amt = box.querySelector(`[data-scamt="${b.dataset.scpay}"]`);
    if (amt && !amt.value) { amt.focus(); toast("اكتب المبلغ هذه المرة", true); return; }
    await withBusy(b, async () => {
      const shown = list.find((x) => x.id === b.dataset.scpay)?.amount ?? null;      // the amount this screen showed (M2-11)
      try { const x = await api(`/api/expense-schedules/${b.dataset.scpay}`, { method: "POST", body: { action: "pay", period: b.dataset.p, amount: amt ? toPiasters(amt.value) : null, expected_amount: amt ? null : shown } });
        toast(x.status === "approved" ? "✓ سُجّل واعتُمد" : "سُجّل — بانتظار الموافقة"); viewExpenses(); }
      catch (err) { toast(err.message, true); }
    });
  }));
  box.querySelectorAll("[data-scskip]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirmInline(b)) return;
    try { await api(`/api/expense-schedules/${b.dataset.scskip}`, { method: "POST", body: { action: "skip", period: b.dataset.p } }); renderSchedules(cats, null, accs); }
    catch (err) { toast(err.message, true); }
  }));
}
function exTable(list, actions) {
  return `<table><thead><tr><th>التاريخ</th><th>البند</th><th>المبلغ</th><th>المصدر</th><th>سجّله</th><th>الحالة</th>${actions ? "<th></th>" : ""}</tr></thead><tbody>
    ${list.map((e) => `<tr><td>${esc(e.spent_on)}</td><td>${esc(e.category)}${e.note ? `<div class="muted">${esc(e.note)}</div>` : ""}</td><td class="num">${money(e.amount)}</td>
      <td>${esc(srcName(e))}</td><td>${esc(e.by_name || "")}</td>
      <td><span class="badge ${EX_ST[e.status][0]}">${EX_ST[e.status][1]}</span>${e.reject_reason ? `<div class="muted">${esc(e.reject_reason)}</div>` : ""}</td>
      ${actions ? `<td><button class="btn small" data-exok="${esc(e.id)}">اعتمد</button> <button class="btn small secondary" data-exno="${esc(e.id)}">ارفض</button></td>` : ""}</tr>`).join("")
      || `<tr><td colspan="7" class="muted">لا توجد مصروفات</td></tr>`}</tbody></table>`;
}

// ------------------------------------------------------------------ profit (owner)
async function viewProfit() {
  app.innerHTML = `<section class="panel"><h1>الربح</h1>${rangeBar("prRange")}</section><div id="prBox"></div>`;
  wireRange("prRange", async (f, t) => {
    try {
      const r = await api(`/api/reports/profit?from=${f}&to=${t}`);
      $("#prBox").innerHTML = `<section class="panel" id="prRep"><div class="row between"><h2>${subSpan(r.from, r.to)}</h2>${reportTools("profit")}</div><div class="totals">
        <div>المبيعات (بعد المرتجع)<b>${money(r.revenue)}</b><span>${r.invoices} فاتورة · خصومات ${money(r.discount)}${r.claim_discounts ? ` · خصم المطالبات: ${money(r.claim_discounts)}` : ""}</span></div>
        <div>تكلفة البضاعة المباعة<b>${money(r.cost)}</b></div>
        <div class="${r.gross_profit >= 0 ? "t-ok" : "t-err"}">مجمل الربح<b>${money(r.gross_profit)}</b>${r.gross_margin_pct != null ? `<span>${r.gross_margin_pct}%</span>` : ""}</div>
        <div>المصروفات المعتمدة<b>${money(r.expenses_total)}</b></div>
        ${r.supplier_discounts ? `<div class="t-ok">خصومات مكتسبة من الموردين<b>${money(r.supplier_discounts)}</b></div>` : ""}
        ${r.cash_rounding ? `<div>تقريب النقدي (مش مبيعات ولا ربح)<b>${money(r.cash_rounding)}</b></div>` : ""}
        <div class="${r.net_profit >= 0 ? "t-ok" : "t-err"}">${r.net_profit >= 0 ? "✓ صافي الربح" : "✕ صافي خسارة"}<b>${money(Math.abs(r.net_profit))}</b></div></div>
        ${r.pending_expenses.n ? `<p class="badge b-warn mt">⚠ يوجد ${r.pending_expenses.n} مصروف (${money(r.pending_expenses.a)} ج) بانتظار الموافقة وغير محتسب — <a href="#/expenses">راجعها</a></p>` : ""}
        ${r.unknown_cost_lines ? `<p class="badge b-warn mt">⚠ ${r.unknown_cost_lines} سطر بيع بدون تكلفة مسجلة — قد يكون الربح الحقيقي أقل</p>` : ""}
        ${r.delivery_fees ? `<p class="muted">رسوم توصيل: ${money(r.delivery_fees)} ج (محسوبة في مجمل الربح)</p>` : ""}
        <h2 class="mt">المصروفات حسب البند</h2><table><tbody>${r.expenses.map((e) => `<tr><td>${esc(e.category)}</td><td class="num">${money(e.amount)}</td></tr>`).join("") || `<tr><td class="muted">لا يوجد</td></tr>`}</tbody></table>
        <p class="muted">الرواتب المصروفة من شاشة الرواتب تُسجَّل هنا مصروفًا "رواتب وأجور".</p></section>`;
      wireTools("profit", () => ({ title: "تقرير الربح", subtitle: rangeText(r.from, r.to), el: $("#prRep"), sheets: [
        { name: "الملخص", columns: [Tx("البيان"), M("المبلغ")], rows: [["المبيعات بعد المرتجع", r.revenue], ["الخصومات", r.discount], ["تكلفة البضاعة", r.cost],
          ["مجمل الربح", r.gross_profit], ["المصروفات المعتمدة", r.expenses_total], ["خصومات مكتسبة من الموردين", r.supplier_discounts || 0],
          ["خصم المطالبات", r.claim_discounts || 0], ["صافي الربح", r.net_profit], ["رسوم التوصيل", r.delivery_fees || 0]] },
        { name: "المصروفات", columns: [Tx("البند"), M("المبلغ")], rows: r.expenses.map((e) => [e.category, e.amount]), total: ["الإجمالي", r.expenses_total] }] }));
    } catch (err) { $("#prBox").innerHTML = `<p class="badge b-err">✕ ${esc(err.message)}</p>`; }
  });
}

// ------------------------------------------------------------------ home
// The home backup card (walk 06/12, defect 3). It used to say «✓ آخر نسخة احتياطية» while every copy sat on the
// same PC as the database. Green now means what it says: a verified backup that is off this device and inside a
// sane age. Anything else is amber or red, with one line naming what is missing and a way to the backup screen.
const BK_CARD = {
  no_offsite: "لا توجد نسخة خارج الجهاز — لو تعطّل الجهاز ضاعت النسخة معه",
  offsite_stale: "النسخة خارج الجهاز قديمة أو الفلاشة مش متوصلة",
  offsite_error: "آخر نسخة خارج الجهاز فشلت",
  failed: "آخر نسخة احتياطية فشلت",
  never: "لم تُعمل أي نسخة احتياطية بعد",
  stale: "النسخة الاحتياطية التلقائية متأخرة",
  file_missing: "ملف آخر نسخة احتياطية غير موجود على الجهاز",
  low_disk: "مساحة القرص قليلة للنسخ",
  scheduler_dead: "النسخ التلقائي متوقف",
  scheduler_stuck: "نسخة احتياطية بدأت ولم تنتهِ",
  incomplete: "النسخة ناقصها ملفات فواتير",
};
function backupCard(b) {
  if (!b) return "";
  const lines = (b.reasons || []).map((r) => BK_CARD[r]).filter(Boolean);
  const cls = b.green ? "t-ok" : b.level === "error" ? "t-err" : "t-warn";
  const head = b.green ? "✓ نسخة احتياطية سليمة خارج الجهاز" : "⚠ النسخة الاحتياطية ناقصة";
  const when = b.green ? dmyStamp(b.offsite_at || b.last_backup_at) : (b.last_backup_at ? dmyStamp(b.last_backup_at) : "—");
  const said = b.green ? "" : `${esc(lines.join(" · ") || "افتح «البرنامج والنسخ الاحتياطي»")} · `;
  return `<div class="${cls}" id="bkCard">${head}<b>${esc(when)}</b><span>${said}<a href="#/system">افتح «البرنامج والنسخ الاحتياطي»</a></span></div>`;
}
async function viewHome() {
  const [h, att] = await Promise.all([api("/api/home"), api("/api/attendance")]);
  const lvl = { error: ["b-err", "✕"], warning: ["b-warn", "⚠"], info: ["b-info", "ℹ"] };
  setTimeout(() => $("#attBtn")?.addEventListener("click", async () => {
    try { await api("/api/attendance", { method: "POST", body: { action: att.open ? "out" : "in" } }); toast(att.open ? "✓ تم تسجيل الانصراف" : "✓ تم تسجيل الحضور"); viewHome(); }
    catch (err) { toast(err.message, true); }
  }), 0);
  const can = (p) => ME.permissions.includes(p);
  const diff = h.sales && h.sales_week_ago ? Math.round((h.sales.total - h.sales_week_ago) / h.sales_week_ago * 100) : null;
  setTimeout(() => $("#homeResOk")?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await api("/api/backup/restore-result", { method: "POST", body: { dismiss: "result" } }); viewHome(); }
    catch (err) { e.target.disabled = false; toast(err.message, true); }
  }), 0);
  app.innerHTML = `<section class="panel"><h1>السلام عليكم يا ${esc(ME.user.full_name)}</h1>
    <div class="quick">
      ${(ME.ui?.home || []).filter(canScreen).map((k, i) => `<a class="btn ${i === 0 ? "big" : "secondary"}" href="#/${k}">${esc(SCREENS[k][0])}</a>`).join("")}
      ${ME.role !== "owner" ? `<button class="btn ${att.open ? "danger" : ""}" id="attBtn">${att.open ? "سجّل انصراف" : "سجّل حضور"}</button>
        <span class="muted">${att.open ? `حاضر من ${esc(hhmm(att.open.check_in))}` : ""} · <a href="#/attendance">حضوري هذا الشهر (${att.days_this_month} يوم)</a></span>` : ""}</div>${homeTasksHtml()}</section>
  <div class="totals">
    ${h.sales ? `<div>مبيعات اليوم<b>${money(h.sales.taken ?? h.sales.total)}</b><span>${h.sales.n} فاتورة${h.sales.rounding ? ` · قبل التقريب ${money(h.sales.total)}` : ""}${diff != null ? ` · ${diff >= 0 ? "▲" : "▼"} ${Math.abs(diff)}% عن اليوم نفسه من الأسبوع الماضي` : ""}</span></div>` : ""}
    <div>فواتيرك اليوم<b>${h.mine.n}</b><span>${money(h.mine.t)} ج</span></div>
    <div class="${h.shift_open ? "t-ok" : "t-warn"}">${h.shift_open ? "✓ الشيفت مفتوح" : "⚠ الشيفت مغلق"}<b>${h.shift_open ? "شغّال" : "افتحه"}</b></div>
    ${backupCard(h.backup)}
  </div>
  ${h.restore_result ? `<section class="panel mt"><p class="badge b-ok">✓ تم استرجاع نسخة احتياطية وفتح البيانات: ${esc(rowCounts(h.restore_result.counts))}${h.restore_result.last_sale_at ? ` — آخر بيع ${esc(dayDmy(h.restore_result.last_sale_at))}` : ""}</p>
    <p class="muted">النسخة: ${esc(h.restore_result.file || "")} — ${esc(dmyStamp(h.restore_result.at))}${h.restore_result.pre_restore ? `. بياناتك اللي قبلها محفوظة في ${esc(String(h.restore_result.pre_restore).split(/[\\/]/).pop())}` : ""}</p>
    <p class="row"><a class="btn small secondary" href="#/system">البرنامج والنسخ الاحتياطي</a><button class="btn small secondary" id="homeResOk" type="button">تمام</button></p></section>` : ""}
  <section class="panel mt"><h2>يحتاج إلى انتباهك</h2>
    <ul class="notes">${h.alerts.map((a) => `<li><span class="badge ${lvl[a.level][0]}">${lvl[a.level][1]}</span><div>${esc(a.text)} ${a.link ? `<a href="${a.link}">افتح</a>` : ""}</div></li>`).join("")
      || `<li><span class="badge b-ok">✓</span><div>كل شيء سليم</div></li>`}</ul>
    ${h.notifications_unread ? `<p class="mt"><a href="#/notifications">🔔 ${h.notifications_unread} إشعار جديد</a></p>` : ""}</section>`;
}

// ------------------------------------------------------------------ reports
// ------------------------------------------------------------------ periods, Excel export, print preview
const isoDay = (d) => cairoIsoDay(d);
// the pharmacy's calendar day (Cairo), whatever the device clock's zone; days are counted on the calendar, never as
// 24 hours, so the night the clocks go back has a yesterday (#324 R24). Noon local keeps isoDay() on that date.
function cairoDay() {
  try {
    const [y, m, d] = new Intl.DateTimeFormat("en-CA", { timeZone: "Africa/Cairo", year: "numeric", month: "2-digit", day: "2-digit" })
      .format(new Date()).split("-").map(Number);
    return [y, m - 1, d];
  } catch { const n = new Date(); return [n.getFullYear(), n.getMonth(), n.getDate()]; }
}
function periodPresets() {
  const [y, m, d] = cairoDay(), at = (yy, mm, dd) => new Date(yy, mm, dd, 12), now = at(y, m, d);
  return {
    today: ["اليوم", now, now], yesterday: ["أمس", at(y, m, d - 1), at(y, m, d - 1)],
    week: ["آخر 7 أيام", at(y, m, d - 6), now], month: ["هذا الشهر", at(y, m, 1), now],
    last: ["الشهر الماضي", at(y, m - 1, 1), at(y, m, 0)], year: ["هذه السنة", at(y, 0, 1), now],
  };
}
// a "from — to" bar with quick choices; onChange(from, to) runs on every change
function rangeBar(id, preset = "month") {
  const p = periodPresets(), [, a, z] = p[preset];
  const field = (attr, iso) => dmyField(attr, iso);      // every range is day/month/year, like every other date field
  return `<div class="row range noprint" id="${id}"><div class="seg2 small">${Object.entries(p).map(([k, [t]]) => `<button type="button" data-rp="${k}" class="${k === preset ? "on" : ""}">${t}</button>`).join("")}</div>
    <label class="f">من ${field("data-rf", isoDay(a))}</label><label class="f">إلى ${field("data-rt", isoDay(z))}</label>
    <button type="button" class="btn small secondary" data-rgo>اعرض</button></div>`;
}
function wireRange(id, onChange) {
  const box = $(`#${id}`), f = box.querySelector("[data-rf]"), t = box.querySelector("[data-rt]");
  // each choice is numbered; the reads it starts carry the number, and an answer for an older choice is dropped (#324 R25)
  const go = () => {
    const from = isoDmy(f), to = isoDmy(t);
    if (!(from && to)) return;
    const seq = (RANGE_SEQ[id] = (RANGE_SEQ[id] || 0) + 1);
    RANGE_CALL = { id, seq };
    try { onChange(from, to); } finally { RANGE_CALL = null; }
  };
  box.querySelectorAll("[data-rp]").forEach((b) => b.addEventListener("click", () => {
    const [, a, z] = periodPresets()[b.dataset.rp];
    box.querySelectorAll("[data-rp]").forEach((x) => x.classList.toggle("on", x === b));
    setDmy(f, isoDay(a)); setDmy(t, isoDay(z)); go();
  }));
  box.querySelector("[data-rgo]").addEventListener("click", () => { box.querySelectorAll("[data-rp]").forEach((x) => x.classList.remove("on")); go(); });
  go();
  return () => [isoDmy(f), isoDmy(t)];
}
// two buttons for any report: Excel file and print preview (the print dialog also saves PDF)
function reportTools(key) {
  return `<span class="row noprint"><button type="button" class="btn small secondary" data-xl="${key}">⬇ استخراج ملف Excel</button>
    <button type="button" class="btn small secondary" data-pv="${key}">🖨 معاينة الطباعة / PDF</button></span>`;
}
// sheets: [{name, columns: [{label, type: text|money|int|num|date}], rows: [[...]], total?: [...]}]
async function exportXlsx(filename, subtitle, sheets) {
  if (I18N.on) {                                   // English screen -> English file headings
    const T = (x) => (typeof x === "string" ? trString(x) ?? x : x);
    filename = T(filename); subtitle = T(subtitle);
    sheets = sheets.map((sh) => ({ ...sh, name: T(sh.name), columns: sh.columns.map((c) => ({ ...c, label: T(c.label) })),
      rows: sh.rows.map((r) => r.map(T)), total: sh.total?.map(T) }));
  }
  try {
    const r = await fetch("/api/export/xlsx", { method: "POST", credentials: "same-origin",
      headers: { "X-Requested-With": "pharm", "Content-Type": "application/json" },
      body: JSON.stringify({ filename, title: `${ME.organization.name} — ${filename}`, subtitle, sheets }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({})))?.error?.message || "فشل التصدير");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await r.blob()); a.download = `${filename.replace(/[\\/:*?"<>|]/g, " ")}.xlsx`;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  } catch (err) { toast(err.message, true); }
}
// prints only `el` (a copy) with a header: pharmacy, report, period, who and when
function printPreview(el, title, subtitle = "") {
  let area = $("#printArea");
  if (!area) { area = document.createElement("div"); area.id = "printArea"; document.body.append(area); }
  const now = I18N.on ? enStamp(new Date())
    : new Date().toLocaleString(LOC(), { timeZone: TZ, dateStyle: "medium", timeStyle: "short", hour12: H12() });
  area.dir = I18N.on ? "ltr" : "rtl";       // a printed page in English reads left to right, with an English date
  area.innerHTML = `<header class="print-head"><b>${esc(ME.organization.name)}</b><h1>${esc(title)}</h1>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}
    <small>${I18N.on ? "Printed" : "طُبع"} ${esc(now)} — ${esc(ME.user.full_name)}</small></header>`;
  const copy = el.cloneNode(true);
  copy.querySelectorAll(".noprint, button, input[type=checkbox], form").forEach((x) => x.remove());
  area.append(copy);
  document.body.classList.add("printing");
  const done = () => { document.body.classList.remove("printing"); area.innerHTML = ""; window.removeEventListener("afterprint", done); };
  window.addEventListener("afterprint", done);
  window.print();
}
// wire both buttons of a reportTools(key): spec() returns {title, subtitle, el, sheets}
function wireTools(key, spec) {
  const get = () => { try { return spec(); } catch { toast("انتظر حتى يكتمل تحميل التقرير", true); return null; } };
  document.querySelectorAll(`[data-xl="${key}"]`).forEach((b) => b.addEventListener("click", () => { const s = get(); if (s) exportXlsx(s.title, s.subtitle, s.sheets); }));
  document.querySelectorAll(`[data-pv="${key}"]`).forEach((b) => b.addEventListener("click", () => { const s = get(); if (s) printPreview(s.el, s.title, s.subtitle); }));
}
const M = (label) => ({ label, type: "money" }), N = (label) => ({ label, type: "int" }), Tx = (label) => ({ label }), Dt = (label) => ({ label, type: "date" }),
  Mo = (label) => ({ label, type: "moment" });   // a recorded moment: the export writes it, the row sends the stored value
// a report's period line in the language on screen at this moment: «من 01/12/2026 إلى 05/12/2026» or
// "01 Dec 2026 to 05 Dec 2026". Every header, printed page and Excel file takes it from here at the moment it is
// used, never stored: a line kept from an earlier draw keeps the earlier language (manager 08/12).
const rangeText = (f, t, en = isEn()) => (!f && !t ? "" : en ? (f === t ? enDay(f) : `${enDay(f)} to ${enDay(t)}`) : (f === t ? `يوم ${dmyDay(f)}` : `من ${dmyDay(f)} إلى ${dmyDay(t)}`));
// a period line written into the page: the span carries the two days, so the line is built again in the language
// that landed after the draw (setLanguage sends pharm:lang) - a line drawn in Arabic and translated afterwards
// kept 10/09/2026 on an English page
const subSpan = (f, t) => (f && t ? `<span data-sub="${esc(f)}|${esc(t)}">${esc(rangeText(f, t))}</span>` : "");
function refreshSubs(root = document) {
  root.querySelectorAll("[data-sub]").forEach((el) => { const [f, t] = el.dataset.sub.split("|"); el.textContent = rangeText(f, t); });
}
document.addEventListener("pharm:lang", () => refreshSubs());

// ------------------------------------------------------------------ owner reports (من تاريخ لتاريخ)
const Pc = (label) => ({ label, type: "num" });
const pctTxt = (bp) => (bp == null ? "—" : `${(bp / 100).toFixed(1)}%`);
const stamp = (iso) => (iso ? `${dayOf(iso)} ${hhmm(iso)}` : "");
const itq = (r) => ({ pack_size: r.pack_size, base_unit_name: r.base_unit_name });
const SALES_SPLIT_TITLE = "المبيعات حسب نوع البيع";
function salesSplitSheet(r) {
  const metrics = [
    ["invoices", N("عدد الفواتير")], ["net_sales", M("صافي المبيعات")],
    ["average_invoice", M("متوسط الفاتورة")], ["cash", M("نقدي")], ["card", M("بطاقة")],
    ["transfer", M("تحويل")], ["credit", M("آجل")],
  ];
  if ("gross_profit" in r.total) {
    metrics.push(["gross_profit", M("الربح الإجمالي")], ["unknown_cost_lines", N("أسطر بلا تكلفة")]);
  }
  const row = (label, values) => [label, ...metrics.map(([key]) => values[key])];
  return {
    name: SALES_SPLIT_TITLE, columns: [Tx("نوع البيع"), ...metrics.map(([, column]) => column)],
    rows: [row("توصيل", r.delivery), row("داخل الصيدلية", r.in_pharmacy)],
    total: row("الإجمالي", r.total),
  };
}
const OWNER_REPORTS = [
  { key: "staff", title: "أداء الموظفين", perm: "sales.totals",
    html: (r) => `<div class="tablewrap"><table><thead><tr><th>الموظف</th><th>الفواتير</th><th>المبيعات</th><th>متوسط الفاتورة</th><th>أصناف/فاتورة</th>
      <th>الخصم</th><th>نسبة الخصم</th><th>مرتجعات سجّلها</th><th>مرتجعات من فواتيره</th><th>فواتير ألغاها</th><th>شيفتات أغلقها</th>${r.see_cash ? "<th>فرق الخزينة</th>" : ""}
      <th>تحذيرات أكّدها</th><th>تجاوز سلامة</th><th>ساعات الحضور</th><th>مبيعات/ساعة</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td><b>${esc(x.name)}</b> <span class="muted">${esc(x.role || "")}</span></td><td>${x.n}</td><td class="num"><b>${money(x.total)}</b></td>
        <td class="num">${money(x.avg)}</td><td>${x.items_per_sale}</td><td class="num">${money(x.discount)}</td><td>${pctTxt(x.discount_bp)}</td>
        <td class="num">${x.returns_n ? `${x.returns_n} · ${money(x.returns)}` : "—"}</td><td class="num">${x.returned_on_his ? money(x.returned_on_his) : "—"}</td>
        <td class="num">${x.voids_n ? `${x.voids_n} · ${money(x.voids)}` : "—"}</td><td>${x.shifts || "—"}</td>
        ${r.see_cash ? `<td class="num">${x.difference ? `<span class="badge ${x.difference < 0 ? "b-err" : "b-warn"}">${money(x.difference)}</span>${x.short_n ? ` <span class="muted">(${x.short_n} عجز)</span>` : ""}` : "—"}</td>` : ""}
        <td>${x.warnings || "—"}</td><td>${x.overrides || "—"}</td><td>${x.hours ?? "—"}</td><td class="num">${x.per_hour != null ? money(x.per_hour) : "—"}</td></tr>`).join("")
        || `<tr><td colspan="16" class="muted">لا يوجد عمل في هذه الفترة</td></tr>`}</tbody></table></div>
      <p class="muted">"مرتجعات من فواتيره" = ما أُرجع من فواتير باعها هو (أيًّا كان من سجّل الإرجاع). ساعات الحضور من شاشة الحضور. الفرق السالب = عجز في الخزينة.</p>`,
    sheets: (r) => [{ name: "أداء الموظفين", columns: [Tx("الموظف"), N("الفواتير"), M("المبيعات"), M("متوسط الفاتورة"), Pc("أصناف/فاتورة"), M("الخصم"), Pc("نسبة الخصم %"),
      N("مرتجعات سجّلها"), M("قيمتها"), M("مرتجعات من فواتيره"), N("فواتير ألغاها"), M("قيمتها"), N("شيفتات أغلقها"), ...(r.see_cash ? [M("فرق الخزينة")] : []), N("تحذيرات أكّدها"), N("تجاوز سلامة"), Pc("ساعات الحضور")],
      rows: r.rows.map((x) => [x.name, x.n, x.total, x.avg, x.items_per_sale, x.discount, x.discount_bp / 100, x.returns_n, x.returns, x.returned_on_his, x.voids_n, x.voids, x.shifts, ...(r.see_cash ? [x.difference] : []), x.warnings, x.overrides, x.hours]) }] },
  { key: "sales-split", title: SALES_SPLIT_TITLE, perm: "sales.totals",
    html: (r) => {
      const sheet = salesSplitSheet(r);
      const cells = ([label, ...values]) => `<th scope="row">${esc(label)}</th>` + values.map((value, i) =>
        `<td class="num">${sheet.columns[i + 1].type === "money" ? money(value) : value}</td>`).join("");
      return `<div class="tablewrap"><table><thead><tr>${sheet.columns.map(({ label }) => `<th scope="col">${esc(label)}</th>`).join("")}</tr></thead>
        <tbody>${sheet.rows.map((row) => `<tr>${cells(row)}</tr>`).join("")}</tbody>
        <tfoot><tr>${cells(sheet.total)}</tr></tfoot></table></div>`;
    },
    sheets: (r) => [salesSplitSheet(r)] },
  { key: "customers", title: "مبيعات العملاء", perm: "sales.totals",
    html: (r) => `<div class="totals"><div>عملاء اشتروا<b>${r.totals.customers}</b></div><div>صافي المبيعات<b>${money(r.totals.net)}</b></div>
      <div>بدون عميل<b>${money(r.walk_in ? r.walk_in.total - r.walk_in.returns : 0)}</b><span>${r.walk_in ? `${r.walk_in.n} فاتورة` : ""}</span></div><div>آجل في الفترة<b>${money(r.totals.credit)}</b></div></div>
      <div class="tablewrap mt"><table><thead><tr><th>العميل</th><th>الفواتير</th><th>قبل الخصم</th><th>الخصم</th><th>المرتجع</th><th>الصافي</th><th>متوسط الفاتورة</th><th>آجل</th><th>آخر شراء</th><th>رصيده الآن</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td><a href="#/customers/${esc(x.customer_id)}">${esc(x.name)}</a> <span class="muted">${esc(x.phone || "")}</span></td><td>${x.n}</td><td class="num">${money(x.gross)}</td>
        <td class="num">${money(x.discount)}</td><td class="num">${money(x.returns)}</td><td class="num"><b>${money(x.net)}</b></td><td class="num">${money(x.avg)}</td>
        <td class="num">${money(x.credit)}</td><td>${esc(dayOf(x.last_at))}</td><td class="num">${x.balance ? `<span class="badge b-warn">${money(x.balance)}</span>` : "0.00"}</td></tr>`).join("")
        || `<tr><td colspan="10" class="muted">لا توجد فواتير على عملاء في هذه الفترة</td></tr>`}</tbody></table></div>`,
    sheets: (r) => [{ name: "مبيعات العملاء", columns: [Tx("العميل"), Tx("الهاتف"), N("الفواتير"), M("قبل الخصم"), M("الخصم"), M("المرتجع"), M("الصافي"), M("آجل"), Dt("آخر شراء"), M("رصيده الآن")],
      rows: [...r.rows.map((x) => [x.name, x.phone || "", x.n, x.gross, x.discount, x.returns, x.net, x.credit, dayOf(x.last_at), x.balance]),
        ...(r.walk_in ? [["بدون عميل", "", r.walk_in.n, r.walk_in.gross, r.walk_in.discount, r.walk_in.returns, r.walk_in.net, 0, "", null]] : [])],
      total: ["الإجمالي", "", r.totals.n, r.totals.gross, r.totals.discount, r.totals.returns, r.totals.net, r.totals.credit, "", null] }] },
  { key: "shifts", title: "إغلاقات الخزينة", perm: "cash.see_expected",
    html: (r) => `<div class="totals"><div>شيفتات أُغلقت<b>${r.totals.n}</b></div><div class="${r.totals.short ? "t-err" : ""}">العجز<b>${money(r.totals.short)}</b><span>${r.totals.short_n} <span>شيفت</span></span></div>
      <div>الزيادة<b>${money(r.totals.over)}</b><span>${r.totals.over_n} <span>شيفت</span></span></div><div>الصافي<b>${money(r.totals.net)}</b></div></div>
      <div class="tablewrap mt"><table><thead><tr><th>الخزينة</th><th>فُتحت</th><th>أُغلقت</th><th>فتحها</th><th>أغلقها</th><th>البداية</th><th>فواتير</th><th>بيع نقدي</th><th>مرتجع/إلغاء</th><th>مصروف من الخزينة</th><th>المتوقع</th><th>المعدود</th><th>الفرق</th><th>السبب</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td>${esc(x.register_name)}</td><td>${esc(stamp(x.opened_at))}</td><td>${esc(stamp(x.closed_at))}</td><td>${esc(x.opened_by_name || "")}</td><td>${esc(x.closed_by_name || "")}</td>
        <td class="num">${money(x.opening_cash)}</td><td>${x.sales_n}</td><td class="num">${money(x.cash_sales)}</td><td class="num">${money(x.refunds)}</td><td class="num">${money(x.payouts)}</td>
        <td class="num">${money(x.expected_cash)}</td><td class="num">${money(x.counted_cash)}</td>
        <td class="num">${x.difference ? `<span class="badge ${x.difference < 0 ? "b-err" : "b-warn"}">${money(x.difference)}</span>` : `<span class="badge b-ok">✓ مطابق</span>`}</td><td>${esc(x.close_note || "")}</td></tr>`).join("")
        || `<tr><td colspan="14" class="muted">لا توجد شيفتات أُغلقت في هذه الفترة</td></tr>`}</tbody></table></div>`,
    sheets: (r) => [{ name: "إغلاقات الخزينة", columns: [Tx("الخزينة"), Tx("فُتحت"), Tx("أُغلقت"), Tx("فتحها"), Tx("أغلقها"), M("البداية"), N("فواتير"), M("بيع نقدي"), M("مرتجع/إلغاء"), M("مصروف من الخزينة"), M("المتوقع"), M("المعدود"), M("الفرق"), Tx("السبب")],
      rows: r.rows.map((x) => [x.register_name, stamp(x.opened_at), stamp(x.closed_at), x.opened_by_name || "", x.closed_by_name || "", x.opening_cash, x.sales_n, x.cash_sales, x.refunds, x.payouts, x.expected_cash, x.counted_cash, x.difference, x.close_note || ""]),
      total: ["الإجمالي", "", "", "", "", null, null, null, null, null, null, null, r.totals.net, ""] }] },
  { key: "returns", title: "المرتجعات", perm: "sales.totals",
    html: (r) => `<div class="totals"><div>المرتجعات<b>${money(r.totals.total)}</b><span>${r.totals.n} <span>مرة</span></span></div><div>من المبيعات<b>${pctTxt(r.totals.pct_bp)}</b></div>
      ${Object.entries(r.totals.by_method).map(([m, v]) => `<div>${esc({ cash: "نقدي", card: "بطاقة", credit: "على الحساب", transfer: "المحفظة الأصلية" }[m] || m)}<b>${money(v)}</b></div>`).join("")}
      <div class="${r.totals.late_n ? "t-err" : ""}">بعد مدة المرتجع<b>${r.totals.late_n}</b><span><span>المدة</span> ${r.window_days} <span>يوم</span></span></div><div>فاتورة شخص آخر<b>${r.totals.other_n}</b></div></div>
      <div class="tablewrap mt"><table><thead><tr><th>الوقت</th><th>الفاتورة</th><th>العميل</th><th>الأصناف</th><th>المبلغ</th><th>طريقة الاسترداد</th><th>السبب</th><th>سجّل الإرجاع</th><th>باعه</th><th></th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td>${esc(stamp(x.at))}</td><td><a href="#/sales/${esc(x.sale_id)}">${x.sale_no}</a></td><td>${esc(x.customer || "—")}</td>
        <td>${x.items.map((i) => `${itemHtml(i)} × ${esc(fmtStock(i.qty, itq(i)))}`).join("<br>")}</td><td class="num"><b>${money(x.total)}</b></td><td>${esc(x.method_label)}</td><td>${esc(x.reason)}</td>
        <td>${esc(x.by_name || "")}</td><td>${esc(x.sold_by_name || "")}</td><td>${x.late ? `<span class="badge b-err">بعد ${x.age_days} يوم</span>` : ""}${x.other_seller ? ` <span class="badge b-warn">فاتورة شخص آخر</span>` : ""}</td></tr>`).join("")
        || `<tr><td colspan="10" class="muted">✓ لا توجد مرتجعات في هذه الفترة</td></tr>`}</tbody></table></div>
      <p class="muted">كل مرتجع بتاريخ إرجاعه، حتى لو كانت الفاتورة من فترة سابقة.</p>`,
    sheets: (r) => [{ name: "المرتجعات", columns: [Tx("الوقت"), N("الفاتورة"), Tx("العميل"), Tx("الأصناف"), M("المبلغ"), Tx("طريقة الاسترداد"), Tx("السبب"), Tx("سجّل الإرجاع"), Tx("باعه"), N("بعد كم يوم")],
      rows: r.rows.map((x) => [stamp(x.at), x.sale_no, x.customer || "", x.items.map((i) => `${i.name_en || i.name_ar} × ${i.qty}`).join(" / "), x.total, x.method_label, x.reason, x.by_name || "", x.sold_by_name || "", x.age_days]),
      total: ["الإجمالي", null, "", "", r.totals.total, "", "", "", "", null] }] },
  { key: "discounts", title: "الخصومات", perm: "sales.totals",
    html: (r) => `<div class="totals"><div>نسبة الخصم من المبيعات<b>${pctTxt(r.totals.discount_bp)}</b></div><div>الخصم<b>${money(r.totals.discount)}</b></div>
      <div>قبل الخصم<b>${money(r.totals.gross)}</b></div><div>فواتير عليها خصم<b>${r.totals.n_disc}</b><span><span>من أصل</span> ${r.totals.n}</span></div></div>
      <div class="grid2 mt"><section class="panel"><h2>من منح الخصم</h2><table><thead><tr><th></th><th>أسطر</th><th>قبل الخصم</th><th>الخصم</th><th>النسبة</th><th>بموافقة</th></tr></thead><tbody>
        ${r.by_who.map((g) => `<tr><td>${esc(g.name)}</td><td>${g.lines}</td><td class="num">${money(g.gross)}</td><td class="num"><b>${money(g.discount)}</b></td><td>${pctTxt(g.discount_bp)}</td><td>${g.approved_lines || "—"}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">لا يوجد</td></tr>`}</tbody></table></section>
      <section class="panel"><h2>يوم بيوم</h2><table><thead><tr><th>اليوم</th><th>فواتير</th><th>قبل الخصم</th><th>الخصم</th><th>النسبة</th></tr></thead><tbody>
        ${r.daily.map((d) => `<tr><td>${esc(d.day)}</td><td>${d.n}</td><td class="num">${money(d.gross)}</td><td class="num">${money(d.discount)}</td><td>${pctTxt(d.discount_bp)}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">لا يوجد</td></tr>`}</tbody></table></section></div>
      <h2 class="mt">الفواتير التي عليها خصم (الأكبر الأول)</h2><div class="tablewrap"><table><thead><tr><th>الفاتورة</th><th>الوقت</th><th>العميل</th><th>باعها</th><th>قبل الخصم</th><th>الخصم</th><th>النسبة</th><th>الصافي</th></tr></thead><tbody>
        ${r.rows.map((x) => `<tr><td><a href="#/sales/${esc(x.id)}">${x.sale_no}</a></td><td>${esc(stamp(x.completed_at))}</td><td>${esc(x.customer || "—")}</td><td>${esc(x.by_name || "")}</td>
          <td class="num">${money(x.gross)}</td><td class="num"><b>${money(x.discount)}</b></td><td>${pctTxt(x.discount_bp)}</td><td class="num">${money(x.total)}</td></tr>`).join("") || `<tr><td colspan="8" class="muted">لا يوجد</td></tr>`}</tbody></table></div>`,
    sheets: (r) => [
      { name: "من منح الخصم", columns: [Tx(""), N("أسطر"), M("قبل الخصم"), M("الخصم"), Pc("النسبة %"), N("بموافقة")], rows: r.by_who.map((g) => [g.name, g.lines, g.gross, g.discount, g.discount_bp / 100, g.approved_lines]) },
      { name: "يوم بيوم", columns: [Dt("اليوم"), N("فواتير"), M("قبل الخصم"), M("الخصم"), Pc("النسبة %")], rows: r.daily.map((d) => [d.day, d.n, d.gross, d.discount, d.discount_bp / 100]),
        total: ["الإجمالي", r.totals.n, r.totals.gross, r.totals.discount, r.totals.discount_bp / 100] },
      { name: "الفواتير", columns: [N("الفاتورة"), Tx("الوقت"), Tx("العميل"), Tx("باعها"), M("قبل الخصم"), M("الخصم"), Pc("النسبة %"), M("الصافي")],
        rows: r.rows.map((x) => [x.sale_no, stamp(x.completed_at), x.customer || "", x.by_name || "", x.gross, x.discount, x.discount_bp / 100, x.total]) }] },
  { key: "prices", title: "تغيير الأسعار", perm: "sales.totals",
    html: (r) => `<div class="totals"><div>تغييرات<b>${r.totals.n}</b><span>${r.totals.items} صنف</span></div><div>زيادة<b>${r.totals.up}</b></div><div>نقص<b>${r.totals.down}</b></div></div>
      <div class="tablewrap mt"><table><thead><tr><th>الوقت</th><th>الصنف</th><th>القديم</th><th>الجديد</th><th>التغيير</th><th>المصدر</th><th>بواسطة</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td>${esc(stamp(x.at))}</td><td><a href="#/items/${esc(x.item_id)}">${itemHtml(x)}</a></td><td class="num">${money(x.old)}</td><td class="num"><b>${money(x.new)}</b></td>
        <td><span class="badge ${x.change > 0 ? "b-warn" : "b-ok"}">${x.change > 0 ? "▲" : "▼"} ${pctTxt(Math.abs(x.change_bp))}</span></td>
        <td>${esc(x.source_label)}${x.invoice_no ? ` — فاتورة ${esc(x.invoice_no)} ${esc(x.supplier || "")}` : ""}</td><td>${esc(x.by_name || "—")}</td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">لا يوجد تغيير أسعار في هذه الفترة</td></tr>`}</tbody></table></div>
      <p class="muted">سعر الجمهور للعبوة. التغييرات السابقة لهذا التحديث غير مسجل من قام بها.</p>`,
    sheets: (r) => [{ name: "تغيير الأسعار", columns: [Tx("الوقت"), Tx("الصنف"), M("القديم"), M("الجديد"), Pc("التغيير %"), Tx("المصدر"), Tx("بواسطة")],
      rows: r.rows.map((x) => [stamp(x.at), x.name_en || x.name_ar, x.old, x.new, x.change_bp / 100, `${x.source_label}${x.invoice_no ? ` — فاتورة ${x.invoice_no} ${x.supplier || ""}` : ""}`, x.by_name || ""]) }] },
  { key: "units", title: "تغيير وحدات البيع", perm: "sales.totals",
    html: (r) => `<div class="tablewrap"><table><thead><tr><th>الوقت</th><th>الصنف</th><th>ما تغيّر</th><th>بواسطة</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td>${esc(stamp(x.at))}</td><td><a href="#/items/${esc(x.item_id)}">${itemHtml(x)}</a></td>
        <td>${x.changes.map((c) => `${esc(c.label)}: <bdi>${esc(c.before ?? "—")}</bdi> <bdi>←</bdi> <b><bdi>${esc(c.after ?? "—")}</bdi></b>`).join("<br>")}</td><td>${esc(x.by_name || "")}</td></tr>`).join("")
        || `<tr><td colspan="4" class="muted">لا يوجد تغيير في وحدات البيع في هذه الفترة</td></tr>`}</tbody></table></div>`,
    sheets: (r) => [{ name: "تغيير الوحدات", columns: [Tx("الوقت"), Tx("الصنف"), Tx("ما تغيّر"), Tx("بواسطة")],
      rows: r.rows.map((x) => [stamp(x.at), x.name_en || x.name_ar, x.changes.map((c) => `${c.label}: ${c.before ?? "—"} إلى ${c.after ?? "—"}`).join(" / "), x.by_name || ""]) }] },
  { key: "unsold", title: "أصناف لم تُبع", perm: "sales.totals",
    html: (r) => `<div class="totals"><div>أصناف لها رصيد ولم تُبع<b>${r.totals.n}</b></div>${r.totals.cost_value != null ? `<div>قيمتها بالتكلفة<b>${money(r.totals.cost_value)}</b>${r.totals.unknown_cost ? `<span>${r.totals.unknown_cost} بدون تكلفة</span>` : ""}</div>` : ""}
      <div>قيمتها بسعر الجمهور<b>${money(r.totals.price_value)}</b></div></div>
      <div class="tablewrap mt"><table><thead><tr><th>الصنف</th><th>القسم</th><th>الرصيد</th>${r.totals.cost_value != null ? "<th>بالتكلفة</th>" : ""}<th>بسعر الجمهور</th><th>أقرب صلاحية</th><th>آخر بيع (أي وقت)</th><th>آخر دخول</th></tr></thead><tbody>
      ${r.rows.map((x) => `<tr><td><a href="#/items/${esc(x.item_id)}">${itemHtml(x)}</a></td><td>${esc(x.category || "—")}</td><td>${esc(fmtStock(x.qty, itq(x)))}</td>
        ${r.totals.cost_value != null ? `<td class="num">${x.cost_value != null ? money(x.cost_value) : "—"}</td>` : ""}<td class="num">${money(x.price_value)}</td>
        <td>${esc((x.expiry || "—").slice(0, 7))}</td><td>${x.last_sold ? esc(dayOf(x.last_sold)) : `<span class="badge b-warn">لم يُبع مطلقًا</span>`}</td><td>${esc(dayOf(x.last_in) || "—")}</td></tr>`).join("")
        || `<tr><td colspan="8" class="muted">✓ كل الأصناف التي لها رصيد بيعت في هذه الفترة</td></tr>`}</tbody></table></div>
      <p class="muted">الأصناف التي لها رصيد الآن ولم يُبع منها شيء في الفترة. الأعلى قيمة أولًا.</p>`,
    sheets: (r) => [{ name: "لم تُبع", columns: [Tx("الصنف"), Tx("القسم"), N("الرصيد بالوحدة"), ...(r.totals.cost_value != null ? [M("بالتكلفة")] : []), M("بسعر الجمهور"), Dt("أقرب صلاحية"), Dt("آخر بيع"), Dt("آخر دخول")],
      rows: r.rows.map((x) => [x.name_en || x.name_ar, x.category || "", x.qty, ...(r.totals.cost_value != null ? [x.cost_value] : []), x.price_value, x.expiry || "", dayOf(x.last_sold) || "", dayOf(x.last_in) || ""]),
      total: ["الإجمالي", "", null, ...(r.totals.cost_value != null ? [r.totals.cost_value] : []), r.totals.price_value, "", "", ""] }] },
];

// #202 «مطابقة الأرصدة»: every balance recomputed from the stock ledger, now; nothing is changed by this screen
const STOCK_KINDS = {
  batches: ["رصيد تشغيلة لا يساوي مجموع حركاتها", (r) => [r.batch_no || "بدون تشغيلة", r.ledger_qty ?? "لا توجد حركات", r.balance_qty ?? "لا يوجد رصيد"]],
  items: ["رصيد صنف لا يساوي مجموع حركاته", (r) => ["", r.ledger_qty, r.balance_qty]],
  negative: ["رصيد بالسالب", (r) => [r.batch_no || "بدون تشغيلة", "", r.qty]],
  foreign_batch: ["حركة على تشغيلة صنف آخر", (r) => [r.batch_no || "", "", ""]],
  sales: ["فاتورة بيع حركتها لا تساوي الفاتورة", (r) => [`فاتورة ${r.sale_no}`, r.moved, r.expected]],
};
const CHECK_REASONS = { startup: "تشغيل البرنامج", backup: "بعد النسخة الاحتياطية", manual: "من هذا التقرير" };
async function viewStockCheck() {
  if (!ME.permissions.includes("audit.read")) { app.innerHTML = `<section class="panel"><p>هذا التقرير للمالك والمدير.</p></section>`; return; }
  app.innerHTML = `<section class="panel"><div class="row between"><div><a href="#/reports">التقارير</a><h1>مطابقة الأرصدة</h1></div>
    <span class="row noprint"><button type="button" class="btn" id="scRun">افحص الآن</button><button type="button" class="btn small secondary" id="scPrint">🖨 طباعة</button></span></div>
    <p class="muted">يحسب البرنامج رصيد كل صنف وكل تشغيلة من جديد من سجل حركات المخزون ويقارنه بالرصيد المعروض. يجري هذا الفحص تلقائيًا عند تشغيل البرنامج وبعد كل نسخة احتياطية. ولا يغيّر هذا التقرير أي رصيد.</p>
    <div id="scBox"><p class="muted">جارٍ الفحص…</p></div></section>`;
  const load = async () => {
    $("#scBox").innerHTML = `<p class="muted">جارٍ الفحص…</p>`;
    const r = await api("/api/reports/stock-check", { method: "POST", body: {} });
    const n = Object.values(r.counts).reduce((a, b) => a + b, 0);
    const when = (x) => stamp(x);                       // local day + the 12/24-hour setting (#206)
    let html = `<div class="totals"><div>الحالة<b><span class="badge ${r.ok ? "b-ok" : "b-err"}">${r.ok ? "✔ كل الأرصدة مطابقة" : `✖ ${n} اختلاف`}</span></b></div>
      <div>أصناف تم فحصها<b>${r.items_checked}</b></div><div>حركات مخزون<b>${r.movements}</b></div><div>وقت الفحص<b>${esc(when(r.checked_at))}</b></div></div>`;
    if (!r.ok) {
      html += `<p class="mt"><b>لم يُصلَّح أي رصيد تلقائيًا.</b> اطبع هذا التقرير واتبع الخطوات في «ماذا أفعل عند ظهور اختلاف» أدناه.</p>`;
      for (const [k, [title, cols]] of Object.entries(STOCK_KINDS)) {
        if (!r.counts[k]) continue;
        const ack = k === "sales" && ME.permissions.includes("settings.manage");
        html += `<h2 class="mt">${title} (${r.counts[k]})</h2><table><thead><tr><th>الصنف</th><th>الكود</th><th>التشغيلة / الفاتورة</th><th>${k === "sales" ? "خرج من المخزون" : "حسب الحركات"}</th><th>${k === "sales" ? "حسب الفاتورة" : "المعروض"}</th>${ack ? "<th class=\"noprint\">بعد الجرد</th>" : ""}</tr></thead><tbody>
          ${r[k].map((x) => { const [a, b, c] = cols(x); return `<tr class="has-err"><td>${esc(x.name || x.item_id)}</td><td>${esc(x.code || "")}</td><td>${esc(a)}</td><td>${esc(b)}</td><td>${esc(c)}</td>${ack ? `<td class="noprint"><input data-ackn="${esc(x.sale_id)}|${esc(x.item_id)}" placeholder="ملاحظة: جرد الصنف بتاريخ…" maxlength="300"> <button type="button" class="btn small" data-ack="${esc(x.sale_id)}|${esc(x.item_id)}" data-moved="${x.moved}" data-expected="${x.expected}">تمت المراجعة</button></td>` : ""}</tr>`; }).join("")}</tbody></table>
          ${ack ? `<p class="muted noprint">فاتورة البيع التي تختلف حركتها عن الفاتورة تبقى مختلفة في السجل دائمًا. صحّح الرف بجرد الصنف أولًا، ثم اضغط «تمت المراجعة» مع ملاحظة: يختفي هذا السطر وحده، ويعود إذا تغيّرت أرقامه.</p>` : ""}
          ${r.counts[k] > r[k].length ? `<p class="muted">معروض أول ${r[k].length} فقط.</p>` : ""}`;
      }
      html += `<section class="panel mt"><h2>ماذا أفعل عند ظهور اختلاف</h2><ol>
        <li>لا تعدّل أي رصيد يدويًا ولا تحذف البرنامج. سجل الحركات هو الأصل، وهو محفوظ.</li>
        <li>اطبع هذا التقرير وأرسله إلى الدعم، ومعه آخر نسخة احتياطية سليمة.</li>
        ${r.counts.batches ? `<li>تستمر النسخ الاحتياطية، ويُسجَّل الاختلاف كملاحظة مع كل نسخة حتى يُحل. والنسخ القديمة السليمة موجودة.</li>` : `<li>النسخ الاحتياطية تعمل كالمعتاد، لأن هذا الاختلاف ليس في أرصدة التشغيلات.</li>`}
        <li>يجري الإصلاح بأمر مسجّل من الدعم بعد مراجعة السبب، ثم افتح التقرير مرة أخرى: يجب أن يظهر «كل الأرصدة مطابقة».</li></ol></section>`;
    }
    if (r.history.length) {
      html += `<h2 class="mt">آخر الفحوص التي وجدت اختلافًا أو عادت سليمة</h2><table><thead><tr><th>الوقت</th><th>النتيجة</th><th>الفحص</th><th>بواسطة</th></tr></thead><tbody>
        ${r.history.map((h) => `<tr${h.ok || h.ack ? "" : ` class="has-err"`}><td>${esc(when(h.at))}</td><td>${h.ack ? `مراجعة فاتورة ${esc(h.sale_no)}: ${esc(h.note)}` : h.ok ? "مطابقة" : `${Object.values(h.counts || {}).reduce((a, b) => a + b, 0)} اختلاف`}</td><td>${h.ack ? "" : esc(CHECK_REASONS[h.reason] || h.reason || "")}</td><td>${esc(h.who)}</td></tr>`).join("")}</tbody></table>`;
    }
    $("#scBox").innerHTML = html;
    $("#scBox").querySelectorAll("[data-ack]").forEach((btn) => btn.addEventListener("click", async () => {
      const [sale_id, item_id] = btn.dataset.ack.split("|");
      const note = $("#scBox").querySelector(`[data-ackn="${CSS.escape(btn.dataset.ack)}"]`).value;
      btn.disabled = true;
      try { await api("/api/reports/stock-check/ack", { method: "POST", body: { sale_id, item_id, note, moved: Number(btn.dataset.moved), expected: Number(btn.dataset.expected) } }); await load(); }
      catch (e) { btn.disabled = false; toast(e.message, true); }
    }));
    refreshStockAlert();
  };
  $("#scRun").onclick = () => load().catch((e) => toast(e.message, true));
  $("#scPrint").onclick = () => window.print();
  await load();
}
async function viewOwnerReports() {
  const list = OWNER_REPORTS.filter((x) => ME.permissions.includes(x.perm));
  if (!list.length) { app.innerHTML = `<section class="panel"><p>هذه التقارير للمالك والمدير.</p></section>`; return; }
  let cur = (() => { try { return localStorage.getItem("ownerRep"); } catch { return null; } })();
  if (!list.some((x) => x.key === cur)) cur = list[0].key;
  app.innerHTML = `<section class="panel"><div class="row between"><div><a href="#/reports">التقارير</a><h1>تقارير المالك</h1></div>${reportTools("own")}</div>
    <nav class="seg2 wrap noprint" aria-label="التقرير">${list.map((x) => `<button type="button" data-or="${x.key}" class="${x.key === cur ? "on" : ""}">${x.title}</button>`).join("")}</nav>
    ${rangeBar("orRange")}</section><section class="panel" id="orBox"></section>`;
  let R = null, F = null, T = null;
  const load = async () => {
    if (!F) return;
    const rep = list.find((x) => x.key === cur);
    $("#orBox").innerHTML = `<p class="muted">جارٍ التحميل…</p>`; R = null;
    try {
      const r = await api(`/api/reports/owner/${cur}?from=${F}&to=${T}`);
      if (rep.key !== cur) return;
      R = r;
      $("#orBox").innerHTML = `<h2><span>${rep.title}</span> — <span>${subSpan(r.from, r.to)}</span></h2>${r.truncated ? `<p class="badge b-warn">⚠ أول 5000 سطر فقط — قلّل الفترة</p>` : ""}${rep.html(r)}`;
    } catch (err) { $("#orBox").innerHTML = ""; toast(err.message, true); }
  };
  document.querySelectorAll("[data-or]").forEach((b) => b.addEventListener("click", () => {
    cur = b.dataset.or; try { localStorage.setItem("ownerRep", cur); } catch { /* per-viewer only */ }
    document.querySelectorAll("[data-or]").forEach((x) => x.classList.toggle("on", x === b)); load();
  }));
  wireRange("orRange", (f, t) => { F = f; T = t; load(); });
  wireTools("own", () => { const rep = list.find((x) => x.key === cur); if (!R) throw new Error("loading");
    return { title: rep.title, subtitle: rangeText(R.from, R.to), el: $("#orBox"), sheets: rep.sheets(R) }; });
}

async function viewReports() {
  const can = (p) => ME.permissions.includes(p);
  app.innerHTML = `<section class="panel"><div class="row between"><h1>التقارير</h1><span class="row">${ME.permissions.includes("sales.totals") ? `<a class="btn" href="#/owner-reports">تقارير المالك: الموظفون، العملاء، الخزينة، المرتجعات، الخصومات، الأسعار…</a>` : ""}${ME.permissions.includes("cash.see_expected") && ME.permissions.includes("sales.totals") ? `<a class="btn secondary" href="#/day-review">مراجعة اليوم</a>` : ""}${ME.permissions.includes("costs.read") && ME.permissions.includes("sales.totals") ? `<a class="btn secondary" href="#/hikma-claim">مطالبة الحكمة</a>` : ""}${ME.permissions.includes("inventory.read") ? `<a class="btn secondary" href="#/hospital-store">مخزن مستشفى الحكمة</a>` : ""}${ME.permissions.includes("items.price") ? `<a class="btn secondary" href="#/item-health">فحص بيانات الأصناف</a>` : ""}${ME.permissions.includes("costs.read") && ME.permissions.includes("inventory.read") ? `<a class="btn secondary" href="#/distribution">جدول التوزيع</a>` : ""}${ME.permissions.includes("costs.read") ? `<a href="#/profit">تقرير الربح</a>` : ""}</span></div>
    ${can("sales.totals") ? rangeBar("rRange") : `<p class="muted">تقارير المبيعات للمدير والمالك.</p>`}
    <p class="muted noprint">تقارير أخرى: ${can("audit.read") ? `<a href="#/stock-check">مطابقة الأرصدة</a> · ` : ""}<a href="#/customers">العملاء</a> · <a href="#/sales">فواتير البيع</a> · <a href="#/expenses">المصروفات</a> · <a href="#/suppliers">مطالبات الموردين</a> · <a href="#/transfers">مراجعة التحويلات</a> · <a href="#/supplier-returns">مرتجعات للموردين</a> · <a href="#/counts">الجرد</a> · <a href="#/deadstock">الرواكد</a> · <a href="#/shortages">النواقص</a></p></section>
  <div id="rSales"></div>${can("sales.totals") ? `<section class="panel mt" id="rWarn"><div class="row between"><h2>تحذيرات الأصناف المؤكدة وقت البيع</h2>${reportTools("warn")}</div>${rangeBar("warnRange", "week")}<div id="warnBox"></div></section>` : ""}${can("costs.read") ? `<section class="panel mt" id="rLoss"><div class="row between"><h2>خسائر المخزون (منتهي، تالف، مفقود، تسويات الجرد) والمرتجع للموردين</h2>${reportTools("loss")}</div>${rangeBar("lossRange")}<div id="lossBox"></div></section>` : ""}<div id="rStock"></div>`;
  const it = (r) => ({ pack_size: r.pack_size, base_unit_name: r.base_unit_name });
  const sales = async (f, t) => {
    const r = await api(`/api/reports/sales?from=${f}&to=${t}`);
    const maxH = Math.max(1, ...r.by_hour.map((x) => x.total));
    $("#rSales").innerHTML = `<section class="panel" id="rSalesBox"><div class="row between"><h2>المبيعات — ${subSpan(r.from, r.to)}</h2>${reportTools("sales")}</div>
    <div class="totals"><div>الفواتير<b>${r.totals.n}</b></div><div>المبيعات<b>${money(r.totals.total)}</b></div>
      <div>المرتجع<b>${money(r.totals.returns)}</b></div><div>الخصومات<b>${money(r.totals.discount)}</b></div>${r.totals.rounding ? `<div>تقريب النقدي (مش مبيعات)<b>${money(r.totals.rounding)}</b></div>` : ""}</div>
    <div class="grid2 mt"><section class="panel"><h2>يوم بيوم</h2>
      <table><thead><tr><th>اليوم</th><th>فواتير</th><th>الإجمالي</th><th>نقدي</th><th>بطاقة</th><th>تحويل</th><th>آجل</th><th>مرتجع</th><th>تقريب النقدي</th></tr></thead><tbody>
      ${r.daily.map((d) => `<tr><td>${esc(d.day)}</td><td>${d.n}</td><td class="num"><b>${money(d.total)}</b></td><td class="num">${money(d.cash)}</td><td class="num">${money(d.card)}</td><td class="num">${money(d.transfer)}</td><td class="num">${money(d.credit)}</td><td class="num">${money(d.returns)}</td><td class="num">${money(d.rounding || 0)}</td></tr>`).join("") || `<tr><td colspan="9" class="muted">لا يوجد</td></tr>`}</tbody></table></section>
    <section class="panel"><h2>حسب الموظف</h2><table><tbody>${r.by_user.map((u) => `<tr><td>${esc(u.name)}</td><td>${u.n} فاتورة</td><td class="num">${money(u.total)}</td><td class="num">${u.discount ? `خصم ${money(u.discount)}` : ""}</td></tr>`).join("") || `<tr><td class="muted">لا يوجد</td></tr>`}</tbody></table>
      <h2 class="mt">ساعات العمل</h2><div class="hbars">${Array.from({ length: 24 }, (_, h) => { const x = r.by_hour.find((y) => y.hour === h); return `<div title="${hourLabel(h)} — ${x ? x.n : 0} فاتورة"><span data-h="${Math.round(((x?.total || 0) / maxH) * 100)}"></span><small>${hourLabel(h)}</small></div>`; }).join("")}</div></section></div>
    <section class="panel mt"><h2>أكثر الأصناف مبيعًا</h2><table><thead><tr><th>الصنف</th><th>الكمية</th><th>المبيعات</th>${can("costs.read") ? "<th>الربح</th>" : ""}</tr></thead><tbody>
      ${r.top_items.map((x) => `<tr><td>${itemHtml(x)}</td><td>${esc(fmtStock(x.qty, it(x)))}</td><td class="num">${money(x.revenue)}</td>${can("costs.read") ? `<td class="num">${x.profit != null ? money(x.profit) : "—"}</td>` : ""}</tr>`).join("") || `<tr><td colspan="4" class="muted">لا يوجد</td></tr>`}</tbody></table></section></section>`;
    document.querySelectorAll(".hbars [data-h]").forEach((el) => { el.style.height = `${el.dataset.h}%`; });
    estockReportBelow($("#rSalesBox"), r.from, r.to, r.totals.total).catch(() => {});   // U4: same basis, before returns
    wireTools("sales", () => ({ title: "تقرير المبيعات", subtitle: rangeText(r.from, r.to), el: $("#rSalesBox"), sheets: [
      { name: "يوم بيوم", columns: [Dt("اليوم"), N("فواتير"), M("الإجمالي"), M("نقدي"), M("بطاقة"), M("تحويل"), M("آجل"), M("مرتجع"), M("تقريب النقدي")],
        rows: r.daily.map((d) => [d.day, d.n, d.total, d.cash, d.card, d.transfer, d.credit, d.returns, d.rounding || 0]),
        total: ["الإجمالي", r.totals.n, r.totals.total, null, null, null, null, r.totals.returns, r.totals.rounding || 0] },
      { name: "حسب الموظف", columns: [Tx("الموظف"), N("فواتير"), M("الإجمالي"), M("الخصم")], rows: r.by_user.map((u) => [u.name, u.n, u.total, u.discount || 0]) },
      { name: "أكثر الأصناف", columns: [Tx("الصنف"), N("الكمية بالوحدة"), M("المبيعات"), ...(can("costs.read") ? [M("الربح")] : [])],
        rows: r.top_items.map((x) => [x.name_en || x.name_ar, x.qty, x.revenue, ...(can("costs.read") ? [x.profit] : [])]) },
      ...estockRepSheet(r.from, r.to)] }));
  };
  if (can("sales.totals")) wireRange("rRange", (f, t) => sales(f, t).catch((e) => toast(e.message, true)));
  if (can("sales.totals")) {
    let W = null;
    const WL = { item_rx: "📋 بوصفة طبية فقط", item_misuse: "⚠ يُساء استخدامه", item_note: "📝 ملاحظة" };
    wireRange("warnRange", async (f, t) => {
      try {
        W = await api(`/api/reports/item-warnings?from=${f}&to=${t}`);
        $("#warnBox").innerHTML = `<div class="totals">${Object.entries(WL).map(([k, v]) => `<div>${v}<b>${W.counts[k] || 0}</b></div>`).join("")}</div>
          <div class="tablewrap mt"><table><thead><tr><th>الوقت</th><th>التحذير</th><th>الصيدلي</th><th>ما كتبه</th><th>الفاتورة</th></tr></thead><tbody>
          ${W.rows.map((r) => `<tr><td>${esc(dayOf(r.at))} ${hhmm(r.at)}</td><td><span class="badge">${WL[r.finding_code]}</span> ${esc(r.message)}</td><td>${esc(r.by_name || "")}</td><td>${esc(r.reason || "")}</td>
            <td>${r.sale_no ? `<a href="#/sales/${esc(r.sale_id)}">${r.sale_no}</a>` : r.status === "draft" ? "ما زالت مفتوحة" : "—"}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">لا يوجد</td></tr>`}</tbody></table></div>`;
      } catch (err) { toast(err.message, true); }
    });
    wireTools("warn", () => ({ title: "تحذيرات الأصناف", subtitle: rangeText(W.from, W.to), el: $("#rWarn"), sheets: [
      { name: "التحذيرات", columns: [Tx("الوقت"), Tx("النوع"), Tx("التحذير"), Tx("الصيدلي"), Tx("ما كتبه"), N("الفاتورة")],
        rows: W.rows.map((r) => [`${dayOf(r.at)} ${hhmm(r.at)}`, WL[r.finding_code].slice(2), r.message, r.by_name || "", r.reason || "", r.sale_no]) }] }));
  }
  if (can("costs.read")) {
    let L = null;
    wireRange("lossRange", async (f, t) => {
      try {
        L = await api(`/api/reports/losses?from=${f}&to=${t}`);
        const it = (r) => ({ pack_size: r.pack_size, base_unit_name: r.base_unit_name });
        $("#lossBox").innerHTML = `<div class="totals"><div class="${L.total < 0 ? "t-err" : "t-ok"}">صافي الخسارة بالتكلفة<b>${money(-L.total)}</b></div>
          ${L.groups.map((g) => `<div>${esc(g.label)}<b>${money(-g.value)}</b><span>${g.qty_out ? `<span>صادر</span> ${g.qty_out} وحدة` : ""}${g.qty_in ? ` · <span>وارد</span> ${g.qty_in}` : ""}${g.unknown_cost ? ` · ${g.unknown_cost} بدون تكلفة` : ""}</span></div>`).join("")}</div>
          <div class="tablewrap mt"><table><thead><tr><th>اليوم</th><th>الصنف</th><th>التشغيلة</th><th>السبب</th><th>الكمية</th><th>القيمة</th><th>بواسطة</th></tr></thead><tbody>
          ${L.rows.map((r) => `<tr><td>${esc(dayOf(r.created_at))}</td><td>${itemHtml(r)}</td><td>${esc(r.batch_no || "")}${r.expiry_date ? ` <span class="muted">${esc(r.expiry_date.slice(0, 7))}</span>` : ""}</td>
            <td>${esc(r.reason_label)}${r.supplier ? ` — ${esc(r.supplier)}` : ""}</td><td>${r.qty_delta > 0 ? "+" : "−"}${esc(fmtStock(Math.abs(r.qty_delta), it(r)))}</td><td class="num">${r.value != null ? money(-r.value) : "—"}</td><td>${esc(r.by_name || "")}</td></tr>`).join("")
            || `<tr><td colspan="7" class="muted">✓ لا توجد خسائر في هذه الفترة</td></tr>`}</tbody></table></div>
          <p class="muted">القيمة بمتوسط التكلفة وقت التسوية. المرتجع للمورد ليس خسارة (تُخصم قيمته من حسابه)، ويظهر هنا لاكتمال الصورة.</p>`;
      } catch (err) { toast(err.message, true); }
    });
    wireTools("loss", () => ({ title: "خسائر المخزون", subtitle: rangeText(L.from, L.to), el: $("#rLoss"), sheets: [
      { name: "الملخص", columns: [Tx("السبب"), N("صادر (وحدة)"), N("وارد (وحدة)"), M("القيمة بالتكلفة")], rows: L.groups.map((g) => [g.label, g.qty_out, g.qty_in, -g.value]), total: ["صافي الخسارة", null, null, -L.total] },
      { name: "التفاصيل", columns: [Dt("اليوم"), Tx("الصنف"), Tx("التشغيلة"), Dt("الصلاحية"), Tx("السبب"), Tx("المورد"), N("الكمية بالوحدة"), M("القيمة"), Tx("بواسطة"), Tx("ملاحظة")],
        rows: L.rows.map((r) => [dayOf(r.created_at), r.name_en || r.name_ar, r.batch_no || "", r.expiry_date || "", r.reason_label, r.supplier || "", r.qty_delta, r.value != null ? -r.value : null, r.by_name || "", r.note || ""]) }] }));
  }
  if (can("inventory.read")) {
    const s = await api("/api/reports/stock");
    // the two lists are cut at 500 rows each, and the file must say so too, not only the screen (M-044)
    const cutText = { expired: "قايمة المنتهي مقطوعة: أول ٥٠٠ فقط",
                      near_expiry: "قايمة قريب الانتهاء مقطوعة: أول ٥٠٠ فقط" };
    const cutNotes = (s.expiry_cut || []).map((c) => cutText[c]).filter(Boolean);
    $("#rStock").innerHTML = `${s.value_by_category ? `<section class="panel mt" id="rValBox"><div class="row between"><h2>قيمة المخزون</h2>${reportTools("value")}</div><div class="totals"><div>بالتكلفة<b>${money(s.value_cost)}</b></div><div>بسعر الجمهور<b>${money(s.value_retail)}</b></div>${s.value_no_cost_items ? `<div class="t-warn">بدون تكلفة<b>${s.value_no_cost_items} صنف</b><span>قيمة البيع الواقفة عليهم ${money(s.value_no_cost_retail)}</span><span>الربح المتوقع بدونهم ${money(s.value_profit_expected)}</span></div>` : ""}</div>
      <table class="mt"><thead><tr><th>القسم</th><th>أصناف</th><th>بالتكلفة</th><th>بسعر الجمهور</th></tr></thead><tbody>${s.value_by_category.map((c) => `<tr><td>${esc(c.category)}</td><td>${c.items}</td><td class="num">${money(c.cost)}</td><td class="num">${money(c.retail)}</td></tr>`).join("")}</tbody></table></section>` : ""}
    <section class="panel mt" id="rExpBox"><div class="row between"><h2>${expiryHeading(s.expiry_months, s.expiring.length)}</h2>${reportTools("expiry")}</div>
      <table><thead><tr><th>الصنف</th><th>التشغيلة</th><th>الصلاحية</th><th>الكمية</th><th>القيمة (جمهور)</th></tr></thead><tbody>
      ${s.expiring.map((e) => `<tr class="clickable" data-go="${esc(e.item_id)}"><td>${itemHtml(e)}</td><td>${esc(e.batch_no || "—")}</td>
        <td><span class="badge ${e.days_left < 0 ? "b-err" : e.days_left <= 30 ? "b-warn" : "b-info"}">${e.days_left < 0 ? "✕ انتهت" : e.days_left <= 30 ? "⚠" : "ℹ"} ${esc(e.expiry_date.slice(0, 7))} (${e.days_left} يوم)</span></td>
        <td>${esc(fmtStock(e.qty, it(e)))}</td><td class="num">${money(e.value)}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">✓ لا يوجد</td></tr>`}</tbody></table>
      ${cutNotes.map((t) => `<p class="badge b-warn">${t}</p>`).join("")}
      <p class="muted">ابدأ ببيع الأقرب، أو أرجعه للمورد قبل انتهائه إذا كان يقبل المرتجع.</p></section>`;
    document.querySelectorAll("#rStock [data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/items/${tr.dataset.go}`; }));
    // the bottom strip opens this screen: go straight to the expiry list it was counting
    if (WANT_EXPIRY) { WANT_EXPIRY = false; $("#rExpBox")?.scrollIntoView({ block: "center" }); }
    const today = isoDay(new Date());
    wireTools("expiry", () => ({ title: expiryTitle(s.expiry_months), subtitle: `إلى ${today}`, el: $("#rExpBox"), sheets: [
      { name: "الصلاحية", columns: [Tx("الصنف"), Tx("التشغيلة"), Dt("الصلاحية"), N("باقي (يوم)"), N("الكمية بالوحدة"), Tx("الكمية"), M("القيمة (جمهور)")],
        rows: s.expiring.map((e) => [e.name_en || e.name_ar, e.batch_no || "", e.expiry_date, e.days_left, e.qty, fmtStock(e.qty, it(e)), e.value]) },
      // the sheet holds the first 500 of a cut list: the file itself says so (M-044)
      ...(cutNotes.length ? [{ name: "ملاحظة", columns: [Tx("ملاحظة")], rows: cutNotes.map((t) => [t]) }] : [])] }));
    if (s.value_by_category) wireTools("value", () => ({ title: "قيمة المخزون", subtitle: today, el: $("#rValBox"), sheets: [
      { name: "قيمة المخزون", columns: [Tx("القسم"), N("أصناف"), M("بالتكلفة"), M("بسعر الجمهور")],
        // the two lines the screen says under this table, in the same shape as the rows above it: the costless
        // items keep their count and the public-price value standing on them, and the expected profit is the
        // priced part alone (owner 05/12/2026 18:32)
        rows: [...s.value_by_category.map((c) => [c.category, c.items, c.cost, c.retail]),
          ["أصناف من غير تكلفة — قيمة البيع", s.value_no_cost_items, null, s.value_no_cost_retail],
          ["الربح المتوقع", null, null, s.value_profit_expected]],
        total: ["الإجمالي", null, s.value_cost, s.value_retail] }] }));
  }
}

// ------------------------------------------------------------------ complaints and suggestions
const FB_KIND = { suggestion: "💡 اقتراح", complaint: "😕 شكوى", bug: "🐞 مشكلة في البرنامج" };
const FB_ST = { new: ["b-warn", "جديدة"], seen: ["b-info", "شوهدت"], done: ["b-ok", "✓ نُفّذت"] };
function openFeedback() {
  let dlg = $("#fbDlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "fbDlg"; document.body.append(dlg); }
  const screen = location.hash;
  dlg.innerHTML = `<form method="dialog" class="approve"><h2>ملاحظة على البرنامج</h2>
    <div class="seg">${Object.entries(FB_KIND).map(([k, t], i) => `<label><input type="radio" name="k" value="${k}" ${i === 0 ? "checked" : ""}> ${t}</label>`).join("")}</div>
    <label class="f mt">اكتب ما تريد <textarea name="t" rows="5" required minlength="5"></textarea></label>
    <p class="muted">تُسجَّل معها الشاشة التي كنت فيها. تُحفظ الملاحظات على الجهاز ويقرؤها المالك، وتُراجَع في جلسة التطوير.</p>
    <div class="row mt"><button class="btn" value="ok">إرسال</button><button class="btn secondary" value="cancel" formnovalidate>إلغاء</button></div></form>`;
  dlg.showModal();
  dlg.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (e.submitter?.value === "cancel") { dlg.close(); return; }
    try { await api("/api/feedback", { method: "POST", body: { kind: e.target.k.value, text: e.target.t.value, screen } }); dlg.close(); toast("✓ تم التسجيل — شكرًا"); }
    catch (err) { toast(err.message, true); }
  });
}
async function viewFeedback() {
  const items = (await api("/api/feedback")).items, owner = ME.permissions.includes("users.manage");
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الشكاوى والمقترحات</h1>
      <div class="row"><button class="btn" id="fbNew">+ ملاحظة جديدة</button>${owner && items.length ? `<button class="btn secondary" id="fbDl">نزّلها (لإرسالها إلى التطوير)</button>` : ""}</div></div>
    <ul class="notes">${items.map((f) => `<li><span class="badge ${FB_ST[f.status][0]}">${FB_ST[f.status][1]}</span><div class="grow"><b>${FB_KIND[f.kind]}</b> — ${esc(f.by_name || "")} · ${esc(stamp(f.created_at))}${f.screen ? ` · <span class="muted">${esc(f.screen)}</span>` : ""}
      <div>${esc(f.text)}</div>${f.reply ? `<div class="muted">الرد: ${esc(f.reply)}</div>` : ""}</div>
      ${owner ? `<select data-fb="${esc(f.id)}">${Object.entries(FB_ST).map(([k, [, t]]) => `<option value="${k}" ${f.status === k ? "selected" : ""}>${t}</option>`).join("")}</select>` : ""}</li>`).join("")
      || `<li class="muted">لا توجد ملاحظات بعد</li>`}</ul></section>`;
  $("#fbNew").addEventListener("click", () => { openFeedback(); $("#fbDlg").addEventListener("close", () => viewFeedback(), { once: true }); });
  document.querySelectorAll("[data-fb]").forEach((sel) => sel.addEventListener("change", async () => {
    try { await api("/api/feedback", { method: "POST", body: { id: sel.dataset.fb, status: sel.value } }); toast("تم الحفظ"); } catch (err) { toast(err.message, true); }
  }));
  $("#fbDl")?.addEventListener("click", () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(items.map((f) => ({ kind: f.kind, text: f.text, screen: f.screen, by: f.by_name, at: f.created_at, status: f.status })), null, 1)], { type: "application/json" }));
    a.download = `ملاحظات-البرنامج-${isoDay(new Date())}.json`; a.click();
  });
}

// ------------------------------------------------------------------ attendance and payroll
const tm = (iso) => (iso ? hhmm(iso) : "—");
async function viewAttendance() {
  const a = await api("/api/attendance");
  app.innerHTML = `<section class="panel narrowpanel"><h1>حضوري هذا الشهر</h1><p>${a.days_this_month} يوم</p>
    <table><thead><tr><th>اليوم</th><th>حضور</th><th>انصراف</th><th>المصدر</th></tr></thead><tbody>
    ${a.rows.map((r) => `<tr><td>${esc(r.day)}</td><td>${tm(r.check_in)}</td><td>${tm(r.check_out)}</td><td>${r.source === "phone" ? "هاتف" : r.source === "owner" ? "تعديل المالك" : "الكمبيوتر"}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">لا يوجد</td></tr>`}</tbody></table></section>`;
}
async function viewStaff(month) {
  month = month || isoDay(new Date()).slice(0, 7);
  const [r, accs] = await Promise.all([api(`/api/staff?month=${month}`), moneyAccounts(true)]);
  const post = (body, btn) => withBusy(btn, async () => { try { await api("/api/staff", { method: "POST", body: { month, ...body } }); toast("تم الحفظ"); viewStaff(month); } catch (err) { toast(err.message, true); } });
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الحضور والرواتب</h1><span class="row"><label class="f">الشهر <input type="month" id="stM" value="${month}"></label>${reportTools("pay")}</span></div>
    <p class="muted">الراتب = الأساسي − الغياب (الأساسي ÷ أيام العمل × الأيام الناقصة) − السلف + المكافأة − الخصم. تراجع كل راتب وتعتمده، ويُسجَّل الصرف مصروفًا "رواتب وأجور".</p></section>
  ${r.people.map((p) => { const pr = p.payroll, sg = p.suggested; return `<section class="panel staff" data-u="${esc(p.id)}">
    <div class="row between"><h2>${esc(p.full_name)} <span class="chip">${esc(p.role_name)}</span></h2>
      ${pr ? `<span class="badge ${pr.status === "paid" ? "b-ok" : "b-info"}">${pr.status === "paid" ? "✓ صُرف" : "✓ معتمد — لم يُصرف بعد"}: ${money(pr.net)} ج</span>` : ""}</div>
    <div class="row"><label class="f">الراتب الأساسي (ج) <input class="narrow" data-f="sal" type="number" min="0" value="${moneyInput(p.monthly_salary)}"></label>
      <label class="f">أيام العمل في الشهر <input class="narrow" data-f="wd" type="number" min="1" max="31" value="${p.work_days}"></label>
      <button class="btn small secondary" data-a="pay_settings">احفظ</button></div>
    <div class="totals mt"><div>حضر<b>${p.days_present} يوم</b><span>${p.hours} ساعة</span></div><div>غياب<b>${sg.missing_days} يوم</b><span>− ${money(sg.absence_deduction)}</span></div>
      <div>سلف الشهر<b>${money(p.advances)}</b></div><div class="t-ok">المقترح<b>${money(sg.net)}</b></div></div>
    ${pr?.status === "paid" ? "" : `<div class="row mt"><label class="f">مكافأة (ج) <input class="narrow" data-f="bonus" type="number" min="0" value="${pr ? moneyInput(pr.bonus) : ""}"></label>
      <label class="f">خصم (ج) <input class="narrow" data-f="ded" type="number" min="0" value="${pr ? moneyInput(pr.deduction) : ""}"></label>
      <label class="f grow">ملاحظة <input data-f="note" value="${esc(pr?.note || "")}"></label><button class="btn small" data-a="approve">اعتمد الراتب</button>
      ${pr ? `<select data-f="from">${srcOptions(accs, "treasury", { ownerOutside: true })}</select><button class="btn small" data-a="pay">صرف ${money(pr.net)} ج</button>` : ""}</div>`}
    <details class="mt"><summary>سلفة / تعديل حضور / تفاصيل الأيام (${p.attendance.length})</summary>
      <div class="row mt"><label class="f">سلفة (ج) <input class="narrow" data-f="adv" type="number" min="0"></label><select data-f="advfrom">${srcOptions(accs, "drawer", { ownerOutside: true })}</select>
        <button class="btn small secondary" data-a="advance">سجّل السلفة</button></div>
      <div class="row mt"><label class="f">اليوم ${dmyField('data-f="day"')}</label><label class="f">حضور <input type="time" data-f="in" value="10:00"></label>
        <label class="f">انصراف <input type="time" data-f="out" value="18:00"></label><label class="f grow">السبب <input data-f="why" placeholder="مثال: نسي التسجيل"></label><button class="btn small secondary" data-a="fix">سجّل اليوم</button></div>
      <table class="mt"><tbody>${p.attendance.map((x) => `<tr><td>${esc(x.day)}</td><td>${tm(x.check_in)} <bdi>←</bdi> ${tm(x.check_out)}</td><td>${x.source === "owner" ? `<span class="badge b-warn">⚠ تعديل: ${esc(x.note || "")}</span>` : x.source === "phone" ? "هاتف" : "الكمبيوتر"}</td></tr>`).join("") || `<tr><td class="muted">لا يوجد</td></tr>`}</tbody></table></details>
  </section>`; }).join("") || `<section class="panel"><p class="muted">لا يوجد موظفون — أضفهم من «المستخدمون».</p></section>`}`;
  $("#stM").addEventListener("change", (e) => viewStaff(e.target.value));
  wireTools("pay", () => ({ title: "الحضور والرواتب", subtitle: `شهر ${month}`, el: app, sheets: [
    { name: "الرواتب", columns: [Tx("الموظف"), Tx("النوع"), M("الأساسي"), N("أيام العمل"), N("حضر (يوم)"), { label: "ساعات", type: "num" }, N("غياب (يوم)"), M("خصم الغياب"), M("السلف"), M("المكافأة"), M("الخصم"), M("الصافي"), Tx("الحالة")],
      rows: r.people.map((p) => [p.full_name, p.role_name, p.monthly_salary, p.work_days, p.days_present, p.hours, p.suggested.missing_days, p.suggested.absence_deduction, p.advances,
        p.payroll?.bonus || 0, p.payroll?.deduction || 0, p.payroll ? p.payroll.net : p.suggested.net, p.payroll ? (p.payroll.status === "paid" ? "صُرف" : "معتمد") : "مقترح"]) },
    { name: "الحضور", columns: [Tx("الموظف"), Dt("اليوم"), Tx("حضور"), Tx("انصراف"), Tx("ملاحظة")],
      rows: r.people.flatMap((p) => p.attendance.map((x) => [p.full_name, x.day, tm(x.check_in), tm(x.check_out), x.source === "owner" ? `تعديل: ${x.note || ""}` : ""])) }] }));
  document.querySelectorAll(".staff [data-a]").forEach((b) => b.addEventListener("click", () => {
    const box = b.closest(".staff"), el = (n) => box.querySelector(`[data-f="${n}"]`), f = (n) => el(n)?.value, uid = box.dataset.u, a = b.dataset.a;
    if (a === "pay_settings") post({ action: a, user_id: uid, monthly_salary: toPiasters(f("sal")) || 0, work_days: +f("wd") || 26 }, b);
    if (a === "approve") post({ action: a, user_id: uid, bonus: toPiasters(f("bonus")) || 0, deduction: toPiasters(f("ded")) || 0, note: f("note") || null }, b);
    if (a === "pay" && confirmInline(b)) post({ action: a, user_id: uid, paid_from: f("from"), expected_net: r.people.find((x) => x.id === uid)?.payroll?.net ?? null }, b);
    if (a === "advance") post({ action: a, user_id: uid, amount: toPiasters(f("adv")) || 0, paid_from: f("advfrom"), note: "سلفة" }, b);
    if (a === "fix") post({ action: a, user_id: uid, day: dmySent(el("day")), check_in: f("in"), check_out: f("out") || null, note: f("why") }, b);
  }));
}

// ------------------------------------------------------------------ notifications (owner + managers)
function setBell(n) {
  const b = $("#bellN"); if (!b) return;
  b.hidden = !n; b.textContent = n > 99 ? "99+" : String(n);
}
async function refreshBell() {
  if (!ME?.permissions?.includes("notifications.read") || document.hidden) return;
  try { setBell((await api("/api/notifications?unread=1&limit=1")).unread); } catch { /* offline */ }
}
const NSEV = { error: ["b-err", "✕"], warning: ["b-warn", "⚠"], info: ["b-info", "ℹ"] };
async function viewNotifications() {
  const r = await api("/api/notifications?limit=100");
  const t = r.today;          // UX-28: today's voids and cash refunds over every shift (owner / manager)
  app.innerHTML = `<section class="panel"><div class="row between"><h1>الإشعارات</h1>
    <button class="btn small secondary" id="nRead" ${r.unread ? "" : "disabled"}>تعليم الكل كمقروء</button></div>
    ${t ? `<p id="nToday" class="${t.voids || t.cash_refunds ? "" : "muted"}"><b>النهاردة:</b> إلغاء ${t.voids} فاتورة بـ ${money(t.voids_total)} ج · مرتجع نقدي ${t.cash_refunds} بـ ${money(t.cash_refunds_total)} ج</p>` : ""}
    <ul class="notes">${r.items.map((n) => {
      const [cls, ic] = NSEV[n.severity] || NSEV.info;
      return `<li class="${n.seen ? "" : "new"}"><span class="badge ${cls}">${ic}</span>
        <div><b>${esc(n.title)}</b>${n.body ? `<div>${esc(n.body)}</div>` : ""}
        <div class="muted">${esc(n.actor || "")}${n.approver ? ` · بموافقة ${esc(n.approver)}` : ""} · ${esc(stamp(n.created_at))}
        ${n.entity_type === "sale" ? ` · <a href="#/sales/${esc(n.entity_id)}">الفاتورة</a>` : ""}
        ${n.entity_type === "purchase_invoice" ? ` · <a href="#/purchases/${esc(n.entity_id)}">الفاتورة</a>` : ""}
        ${n.entity_type === "item" ? ` · <a href="#/items/${esc(n.entity_id)}">بطاقة الصنف</a>` : ""}
        ${n.entity_type === "report" ? ` · <a href="#/reports">التقارير</a>` : ""}
        ${n.entity_type === "expense_schedule" || n.entity_type === "expense" ? ` · <a href="#/expenses">المصروفات</a>` : ""}</div></div></li>`;
    }).join("") || `<li class="muted">لا توجد إشعارات</li>`}</ul></section>`;
  $("#nRead").addEventListener("click", async () => {
    const x = await api("/api/notifications/read", { method: "POST", body: {} });
    setBell(x.unread); viewNotifications();
  });
}

// ------------------------------------------------------------------ my account: appearance + PIN
const ACCENTS = [["#0F5E54", "أخضر بترولي (الافتراضي)"], ["#1F4E8C", "أزرق"], ["#5B3E96", "بنفسجي"], ["#7A4B21", "بني"], ["#9F1D48", "نبيتي"]];
function contrastWhite(hex) {
  const ch = (v) => { const c = v / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const [r, g, b] = [1, 3, 5].map((k) => parseInt(hex.slice(k, k + 2), 16));
  return 1.05 / (0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b) + 0.05);
}
function viewMe() {
  const p = PREFS, cur = (p.accent || "#0F5E54").toUpperCase();
  const radio = (name, v, label, extra = "") => `<label><input type="radio" name="${name}" value="${v}" ${p[name] === v ? "checked" : ""} ${extra}> ${label}</label>`;
  app.innerHTML = `<section class="panel narrowpanel"><div class="row between"><h1>المظهر واللغة</h1>
      <button class="btn small secondary" id="prReset">↺ أعد كل شيء إلى الافتراضي</button></div>
    <p class="muted">هذه الإعدادات خاصة بك وحدك، وتُحفظ على حسابك. الافتراضي هو الأريح للعمل طوال اليوم.</p>
    <h2 class="mt">الألوان</h2>
    <div class="themes">
      <label><span class="swatch sw-light"><i></i><i></i></span><span><input type="radio" name="theme" value="light" ${p.theme === "light" ? "checked" : ""}> فاتح دافئ (الافتراضي)</span></label>
      <label><span class="swatch sw-dark"><i></i><i></i></span><span><input type="radio" name="theme" value="dark" ${p.theme === "dark" ? "checked" : ""}> ليلي</span></label>
      <label><span class="swatch sw-contrast"><i></i><i></i></span><span><input type="radio" name="theme" value="contrast" ${p.theme === "contrast" ? "checked" : ""}> تباين عالي</span></label>
    </div>
    <h2 class="mt">لون البرنامج</h2>
    <div class="accents">${ACCENTS.map(([c, n]) => `<button type="button" class="acc-${c.slice(1).toLowerCase()} ${cur === c ? "on" : ""}" data-acc="${c}" title="${n}" aria-label="${n}"></button>`).join("")}
      <label class="f">لون آخر <input type="color" id="accPick" value="${cur.toLowerCase()}"></label></div>
    <p class="badge b-info mt">ℹ ألوان التنبيه ثابتة: أحمر = خطأ، أخضر = سليم، برتقالي = تنبيه، أزرق = معلومة.</p>
    <h2 class="mt">حجم الخط</h2>
    <div class="seg">${radio("font", "s", "صغير")}${radio("font", "m", "عادي (الافتراضي)")}${radio("font", "l", "كبير")}${radio("font", "xl", "كبير جدًا")}</div>
    <p class="muted">اختصار: Ctrl و + أو Ctrl و −</p>
    <h2 class="mt">كثافة الصفوف</h2>
    <div class="seg">${radio("density", "comfortable", "مريح")}${radio("density", "compact", "مضغوط")}</div>
    <h2 class="mt">رموز الحالات</h2>
    <div class="seg">${radio("emoji", "off", "مقفولة")}${radio("emoji", "on", "مفتوحة (الافتراضي)")}</div>
    <p class="muted small">مفتوحة: رمز الحالة جنب الكلمة، والكلمة تفضل موجودة دايماً. مقفولة: زي ما هي دلوقتي.</p>
    <h2 class="mt">أسماء الأصناف</h2>
    <div class="seg">${radio("names", "both", "الاثنان (الافتراضي)")}${radio("names", "en", "إنجليزي فقط")}${radio("names", "ar", "عربي فقط")}</div>
    <h2 class="mt">تأكيد الخروج</h2>
    <div class="seg">${radio("logout_confirm", "on", "اسألني قبل الخروج (الافتراضي)")}${radio("logout_confirm", "off", "اخرج على طول")}</div>
    <h2 class="mt">لغة البرنامج</h2>
    <div class="seg">${radio("lang", "ar", "العربية (الافتراضي)")}${radio("lang", "en", "English")}</div>
      <p class="muted small">English يغيّر نصوص الشاشات. أسماء الأصناف تتبع اختيار "أسماء الأصناف". إذا بقيت كلمة بالعربية، أرسلها من 💬 ملاحظة.</p>
  </section>
  <section class="panel narrowpanel"><h1>الرقم السري</h1>
    <p>${esc(ME.user.full_name)} — <span class="badge b-info">${esc(ME.role_name || "")}</span>
    <span class="badge ${ME.has_pin ? "b-ok" : "b-warn"}">${ME.has_pin ? "✓ لديك رقم سري" : "⚠ ليس لديك رقم سري بعد"}</span></p>
    <p class="muted">الرقم السري (4 لـ 6 أرقام) للدخول السريع على جهاز الصيدلية${["owner", "manager"].includes(ME.role) ? "، وللموافقة على شاشة شخص آخر" : ""}.</p>
    <form id="pinSet" class="row">
      <label class="f">كلمة المرور الحالية <input name="password" type="password" autocomplete="current-password" required></label>
      <label class="f">الرقم السري الجديد <input name="pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off" required></label>
      <button class="btn">احفظ</button></form></section>
  <section class="panel narrowpanel"><h1>كلمة المرور</h1>
    <p class="muted">لتغيير كلمة المرور اكتب الحالية ثم الجديدة. باقي الأجهزة المفتوحة بحسابك تخرج، وهذا الجهاز يفضل داخل.</p>
    <form id="pwSet" class="row">
      <label class="f">كلمة المرور الحالية <input name="current" type="password" autocomplete="current-password" required></label>
      <label class="f">كلمة المرور الجديدة <input name="password" type="password" autocomplete="new-password" required></label>
      <label class="f">أعد كتابة الجديدة <input name="again" type="password" autocomplete="new-password" required></label>
      <button class="btn">غيّر كلمة المرور</button></form></section>`;
  const save = async (ch) => { try { await savePrefs(ch); if ("emoji" in ch) { location.reload(); return; } viewMe(); } catch (err) { toast(err.message, true); viewMe(); } };
  document.querySelectorAll("input[type=radio][name]").forEach((r) => r.addEventListener("change", () => save({ [r.name]: r.value })));
  document.querySelectorAll("[data-acc]").forEach((b) => b.addEventListener("click", () => save({ accent: b.dataset.acc === "#0F5E54" ? null : b.dataset.acc })));
  $("#accPick").addEventListener("change", (e) => {
    const c = e.target.value.toUpperCase(), cr = contrastWhite(c);
    if (cr < 4.5) { toast(`هذا اللون فاتح: لن يُقرأ النص الأبيض عليه (التباين ${cr.toFixed(1)} والمطلوب 4.5). اختر لونًا أغمق`, true); e.target.value = cur.toLowerCase(); return; }
    save({ accent: c });
  });
  $("#prReset").addEventListener("click", (e) => { if (confirmInline(e.target)) save({ reset: true }); });
  $("#pinSet").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/me/pin", { method: "POST", body: { password: e.target.password.value, pin: e.target.pin.value } });
      ME = await api("/api/me"); toast("تم حفظ الرقم السري"); viewMe();
    } catch (err) { toast(err.message, true); }
  });
  $("#pwSet").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    if (f.password.value !== f.again.value) { toast("كلمتا المرور الجديدتان غير متطابقتين", true); return; }
    try {
      await api("/api/me/password", { method: "POST", body: { current_password: f.current.value, password: f.password.value } });
      toast("تم تغيير كلمة المرور"); viewMe();
    } catch (err) { toast(err.message, true); }
  });
}

// ------------------------------------------------------------------ users & permissions (owner)
const ROLE_CLS = { owner: "b-brand", manager: "b-ok", pharmacist: "b-info", assistant: "b-plain" };
const pctOf = (bp) => (bp == null ? "" : String(bp / 100));
// idea 132: what each role does and what it starts with; the server sends the text and the real defaults
function roleGuidePanel(guide) {
  if (!guide?.roles?.length) return "";
  return `<section class="panel" id="roleGuide"><h2>شغل كل نوع وصلاحياته الافتراضية</h2>
    <p class="muted">${esc(guide.note)}</p>
    ${guide.roles.map((r) => `<details class="mt"><summary><span class="badge ${ROLE_CLS[r.code] || ""}">${esc(r.name)}</span> <b>${esc(r.title)}</b> <span class="muted small">${r.count} / ${r.total}</span></summary>
      <p>${esc(r.description)}</p>
      ${r.groups.map((g) => `<div class="mt"><b>${esc(g.title)}</b><ul>${g.permissions.map((p) => `<li>${esc(p.label)}</li>`).join("")}</ul></div>`).join("")}</details>`).join("")}</section>`;
}
async function viewUsers() {
  // part 3 A: the manager (users.permissions) opens the page to switch staff permissions; the rest stays the owner's
  if (!ME.permissions.includes("users.manage") && !ME.permissions.includes("users.permissions")) { app.innerHTML = `<section class="panel"><p>هذه الصفحة للمالك فقط.</p></section>`; return; }
  const [{ users, roles, guide }, sales] = await Promise.all([api("/api/users"), api("/api/settings/sales")]);
  // U3-7: the dhikr strip (on for all, off for some) and each employee's hours (a reminder before the end)
  if (ME.permissions.includes("users.manage")) api("/api/settings/staff-ui?all=1").then((su) => {
    const box = $("#suPanel"); if (!box) return;
    box.innerHTML = `<h2>الشريطين ومواعيد الشغل</h2>
      <label class="f"><input type="checkbox" id="suOn" ${su.dhikr_on ? "checked" : ""}> شريط ذِكر صغير تحت الشاشة (مبيغطيش أي زر ومبيوقفش البيع)</label>
      <label class="f"><input type="checkbox" id="suAlerts" ${su.alerts_on ? "checked" : ""}> شريط تحذيرات الصلاحية تحت الشاشة (مبيغطيش أي زر ومبيوقفش البيع)</label>
      <label class="f">ينبّه قبل كام شهر <input class="narrow" type="number" id="suMonths" min="1" max="24" step="1" value="${su.expiry_months}"> شهر</label>
      <table><thead><tr><th>الموظف</th><th>الذِكر</th><th>من</th><th>لحد</th></tr></thead><tbody>${users.filter((u) => u.role !== "owner").map((u) => `<tr data-u="${esc(u.id)}"><td>${esc(u.full_name)}</td>
        <td><input type="checkbox" data-dk ${su.dhikr_off_users.includes(u.id) ? "" : "checked"}></td>
        <td><input type="time" data-st value="${esc(su.hours[u.id]?.start || "")}"></td><td><input type="time" data-en value="${esc(su.hours[u.id]?.end || "")}"></td></tr>`).join("")}</tbody></table>
      <p class="muted">قبل آخر الميعاد بربع ساعة البرنامج بيفكّر الموظف يقفل الشيفت ويسجل انصرافه. تذكير بس.</p><button class="btn" id="suSave">حفظ</button>`;
    $("#suSave").addEventListener("click", async () => {
      const rows = [...box.querySelectorAll("tr[data-u]")], hours = {};
      const months = Number($("#suMonths").value);
      if (!Number.isInteger(months) || months < 1 || months > 24) { toast("عدد الشهور من 1 إلى 24", true); return; }
      let half = false;
      rows.forEach((tr) => { const st = tr.querySelector("[data-st]").value, en = tr.querySelector("[data-en]").value; half ||= !!st !== !!en; hours[tr.dataset.u] = st && en ? { start: st, end: en } : null; });
      if (half) { toast("اكتب الميعادين (من ولحد) أو سيبهم فاضيين", true); return; }
      try {
        await api("/api/settings/staff-ui", { method: "PUT", body: { dhikr_on: $("#suOn").checked,
          alerts_on: $("#suAlerts").checked, expiry_months: months, hours,
          dhikr_off_users: rows.filter((tr) => !tr.querySelector("[data-dk]").checked).map((tr) => tr.dataset.u) } });
        STAFF_UI = null; staffUiStop(); staffUi(); toast("اتحفظ");
      } catch (er) { toast(er.message, true); }
    });
  }).catch(() => {});
  app.innerHTML = `<section class="panel"><div class="row between"><h1>المستخدمون</h1></div>
    <table><thead><tr><th>الاسم</th><th>النوع</th><th>الحالة</th><th>رقم سري</th><th>تعديلات على الافتراضي</th></tr></thead>
    <tbody>${users.map((u) => `<tr class="clickable" data-go="${esc(u.id)}"><td><b>${esc(u.full_name)}</b><div class="muted">${esc(u.username)}</div></td>
      <td><span class="badge ${ROLE_CLS[u.role] || ""}">${esc(u.role_name)}</span></td>
      <td>${u.active ? `<span class="badge b-ok">✓ مفعّل</span>` : `<span class="badge b-err">✕ موقوف</span>`}</td>
      <td>${u.has_pin ? "✓" : `<span class="badge b-warn">⚠ لا يوجد</span>`}</td>
      <td>${u.role === "owner" ? "كل الصلاحيات" : u.changes ? `${u.changes} تعديل` : "على الافتراضي"}</td></tr>`).join("")}</tbody></table></section>
  ${ME.permissions.includes("users.manage") ? `<section class="panel" id="suPanel"><h2>الشريطين ومواعيد الشغل</h2><p class="muted">بيتحمل…</p></section>` : ""}
  <section class="panel"><h2>مستخدم جديد</h2>
    <form id="uNew" class="row">
      <label class="f">الاسم <input name="full_name" required></label>
      <label class="f">اسم الدخول <input name="username" required minlength="3" autocomplete="off"></label>
      <label class="f">كلمة المرور (10 على الأقل) <input name="password" type="password" required minlength="10" autocomplete="new-password"></label>
      <label class="f">الرقم السري (اختياري) <input name="pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off"></label>
      <label class="f">النوع <select name="role">${roles.filter((r) => r.code !== "owner").map((r) => `<option value="${r.code}" ${r.code === "assistant" ? "selected" : ""}>${esc(r.name)}</option>`).join("")}</select></label>
      <button class="btn">أضف</button></form></section>
  ${roleGuidePanel(guide)}
  <section class="panel"><h2>حدود الخصم لكل نوع</h2>
    <p class="muted">الافتراضي: لا خصم لأحد غير المالك. ومهما كان الحد، لا يستطيع أحد غير المالك أن يخصم حتى ينزل السعر عن التكلفة.</p>
    <div class="row">${roles.filter((r) => r.code !== "owner").map((r) => `<label class="f">${esc(r.name)} — أقصى خصم %
      <span class="row"><input class="narrow" type="number" min="0" max="100" step="0.5" value="${pctOf(r.max_discount_bp)}" data-rdisc="${r.code}">
      <button class="btn small secondary" data-rsave="${r.code}">احفظ</button></span></label>`).join("")}</div></section>
  <section class="panel"><h2>مدة المرتجع</h2>
    <form id="retWin" class="row"><label class="f">عدد الأيام <input class="narrow" type="number" min="0" max="365" name="days" value="${sales.return_window_days}"></label>
    <button class="btn small secondary">احفظ</button></form>
    <p class="muted">بعد هذه المدة يحتاج المرتجع إلى المالك (أو من منحه المالك هذه الصلاحية "مرتجع بعد مدة المرتجع").</p></section>
  ${ME.permissions.includes("settings.manage") ? `<section class="panel"><h2>سعر الجمهور والرصيد الموجود</h2>
    <label class="chk"><input type="checkbox" id="spOn"> تطبيق السعر الجديد على الرصيد الموجود (مقفول افتراضيًا)</label>
    <p class="muted">لما يكون مقفول، تغيير سعر الجمهور بيغيّر سعر الكارت بس، ومن غير سؤال عن الرصيد.</p>
    <button class="btn small secondary" id="spSave">احفظ</button></section>` : ""}
  ${ME.user.role === "owner" ? `<section class="panel"><h2>قواعد رد المدفوعات</h2>
    <form id="refundRules">
      <label class="f">توزيع مرتجع الدفع المختلط<select name="allocation">
        <option value="original_order" ${sales.refund_allocation === "original_order" ? "selected" : ""}>حسب الأولوية</option>
        <option value="proportional" ${sales.refund_allocation === "proportional" ? "selected" : ""}>بنسبة المبلغ المتبقي في كل وسيلة</option>
      </select></label>
      <fieldset class="mt"><legend>ترتيب رد وسائل الدفع</legend><div class="row">
        ${sales.refund_order.map((method, i) => `<label class="f">الأولوية ${i + 1}<select name="tender">
          ${Object.entries(REFUND_METHOD_LABELS).map(([key, label]) => `<option value="${key}" ${method === key ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select></label>`).join("")}</div></fieldset>
      <label class="chk mt"><input type="checkbox" name="unreviewed" ${sales.refund_unreviewed_wallet ? "checked" : ""}> السماح برد تحويل المحفظة قبل مراجعته</label>
      <label class="chk mt"><input type="checkbox" name="capCredit" ${sales.refund_cap_mixed_credit ? "checked" : ""}> حدّ الرد على حساب العميل في الدفع المختلط هو الجزء الآجل</label>
      <button class="btn small secondary mt">احفظ</button>
    </form></section>` : ""}`;
  document.querySelectorAll("[data-go]").forEach((tr) => tr.addEventListener("click", () => { location.hash = `#/users/${tr.dataset.go}`; }));
  $("#uNew").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    if (!f.pin) delete f.pin;
    try { const r = await api("/api/users", { method: "POST", body: f }); toast("تمت الإضافة"); location.hash = `#/users/${r.user.id}`; }
    catch (err) { toast(err.message, true); }
  });
  document.querySelectorAll("[data-rsave]").forEach((b) => b.addEventListener("click", async () => {
    const v = document.querySelector(`[data-rdisc="${b.dataset.rsave}"]`).value;
    try { await api(`/api/roles/${b.dataset.rsave}/discount`, { method: "POST", body: { max_discount_bp: toBp(v) ?? 0 } }); toast("تم الحفظ"); }
    catch (err) { toast(err.message, true); }
  }));
  const spOn = $("#spOn");
  if (spOn) {
    api("/api/settings/stock-price").then((v) => { spOn.checked = !!v.stock_reprice; }).catch(() => {});
    $("#spSave").addEventListener("click", async () => {
      // review 07/12/2026 on v9: switching it off leaves the batches it already priced where they are, and «رجوع»
      // stays possible, but the person flipping it must be told, not discover it from the shelf.
      // review on v10: the number is read here, when it is about to be closed, not when the page was opened.
      if (!spOn.checked) {
        const v = await api("/api/settings/stock-price").catch(() => null);
        const repriced = v ? v.repriced_items || 0 : 0;
        if (repriced && !confirm(`فيه ${repriced} صنف اتغيّر رصيدهم بالميزة دي. القفل بيوقف السؤال الجديد بس، والرجوع هيفضل ممكن من الكارت. تقفل؟`)) return;
      }
      try { await api("/api/settings/stock-price", { method: "PUT", body: { stock_reprice: spOn.checked } }); toast("تم الحفظ"); }
      catch (er) { toast(er.message, true); }
    });
  }
  $("#retWin").addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/settings/sales", { method: "PUT", body: { return_window_days: +e.target.days.value } }); toast("تم الحفظ"); }
    catch (err) { toast(err.message, true); }
  });
  const refundRules = $("#refundRules");
  if (refundRules) {
    const tenders = [...refundRules.querySelectorAll('[name="tender"]')];
    let order = tenders.map((select) => select.value);
    tenders.forEach((select, i) => select.addEventListener("change", () => {
      const other = order.indexOf(select.value);
      tenders[other].value = order[i];
      order = tenders.map((input) => input.value);
    }));
    refundRules.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fields = e.target.elements;
      try {
        await api("/api/settings/sales", { method: "PUT", body: {
          refund_allocation: fields.allocation.value, refund_order: order,
          refund_unreviewed_wallet: fields.unreviewed.checked, refund_cap_mixed_credit: fields.capCredit.checked,
        } });
        toast("تم الحفظ");
      } catch (err) { toast(err.message, true); }
    });
  }
}

async function viewUser(id) {
  if (!ME.permissions.includes("users.manage") && !ME.permissions.includes("users.permissions")) { location.hash = "#/users"; return; }
  const [m, { roles }] = await Promise.all([api(`/api/users/${id}`), api("/api/users")]);
  const u = m.user, owner = u.role === "owner", mine = String(u.id) === String(ME.user.id);
  // #131: changing one's own sign-in needs the current password (an open session alone is not enough)
  const cur = mine ? `<label class="f">كلمة المرور الحالية <input name="current" type="password" autocomplete="current-password" required></label>` : "";
  const roleName = Object.fromEntries(roles.map((r) => [r.code, r.name]));
  const cell = (v) => (v ? `<span class="ok">✓ مسموح</span>` : `<span class="muted">✕ ممنوع</span>`);
  const pick = (it) => {
    if (owner) return `<span class="ok">✓ مسموح</span>`;
    if (it.code === "users.manage" || (!ME.permissions.includes("users.manage") && it.code === "users.permissions")) return `<span class="muted">للمالك فقط</span>`;
    const def = it.roles[u.role];
    return `<select data-perm="${it.code}" class="${it.exception === "grant" ? "ex-grant" : it.exception === "deny" ? "ex-deny" : ""}">
      <option value="default" ${!it.exception ? "selected" : ""}>${def ? "✓ مسموح" : "✕ ممنوع"} (الافتراضي)</option>
      ${def ? `<option value="deny" ${it.exception === "deny" ? "selected" : ""}>✕ ممنوعة عنه</option>`
            : `<option value="grant" ${it.exception === "grant" ? "selected" : ""}>✓ مسموحة له</option>`}
    </select>`;
  };
  app.innerHTML = `<section class="panel"><div class="row between">
      <div><a href="#/users">المستخدمون</a><h1>${esc(u.full_name)} <span class="badge ${ROLE_CLS[u.role] || ""}">${esc(u.role_name)}</span></h1>
      <p class="muted">${owner ? "للمالك كل الصلاحيات، ولا يستطيع أحد منعه من شيء." : "صلاحياته مأخوذة من نوعه. أي تعديل هنا يخصه وحده."}</p></div>
      ${owner ? "" : `<button class="btn secondary" id="uReset">↺ أعده إلى الافتراضي</button>`}</div>
    ${owner ? "" : `<div class="row">
      <label class="f">النوع <select id="uRole">${roles.filter((r) => r.code !== "owner").map((r) => `<option value="${r.code}" ${r.code === u.role ? "selected" : ""}>${esc(r.name)}</option>`).join("")}</select></label>
      <label class="f">أقصى خصم % (فارغ = حد نوعه ${pctOf(m.role_discount_bp[u.role])}%)
        <span class="row"><input id="uDisc" class="narrow" type="number" min="0" max="100" step="0.5" value="${pctOf(m.max_discount_bp)}">
        <button class="btn small secondary" id="uDiscSave">احفظ</button></span></label>
      <button class="btn small ${u.active ? "danger" : ""}" id="uActive">${u.active ? "إيقاف المستخدم" : "تشغيل المستخدم"}</button></div>`}
    <div class="row mt">
      <form id="uPin" class="row">${cur}<label class="f">رقم سري جديد <input name="pin" type="password" inputmode="numeric" maxlength="6" autocomplete="off" required></label><button class="btn small secondary">احفظ الرقم</button></form>
      ${owner ? "" : `<form id="uPw" class="row">${cur}<label class="f">كلمة مرور جديدة <input name="password" type="password" minlength="10" autocomplete="new-password" required></label><button class="btn small secondary">غيّر كلمة المرور</button></form>`}
    </div></section>
  <section class="panel tablewrap"><h2>الصلاحيات</h2>
    <div class="legend"><span class="badge b-info">✓ مسموحة له = مسموحة لهذا الشخص فقط</span><span class="badge b-err">✕ ممنوعة عنه = ممنوعة عليه وحده</span><span>الباقي = افتراضي نوعه</span></div>
    <table class="perms"><thead><tr><th>الصلاحية</th>${["owner", "manager", "pharmacist", "assistant"].map((c) => `<th>${esc(roleName[c] || c)}</th>`).join("")}<th>${esc(u.full_name)}</th></tr></thead>
    <tbody>${m.groups.map((g) => `<tr class="grp"><td colspan="6">${esc(g.title)}</td></tr>` + g.items.map((it) => `<tr class="${it.exception ? "ex" : ""}">
      <td>${esc(it.label)}</td>${["owner", "manager", "pharmacist", "assistant"].map((c) => `<td>${cell(it.roles[c])}</td>`).join("")}
      <td>${pick(it)}</td></tr>`).join("")).join("")}</tbody></table></section>`;
  const post = async (action, body) => {
    try { await api(`/api/users/${id}/${action}`, { method: "POST", body }); toast("تم الحفظ"); viewUser(id); }
    catch (err) { toast(err.message, true); }
  };
  document.querySelectorAll("[data-perm]").forEach((sel) => sel.addEventListener("change", () =>
    post("permission", { permission: sel.dataset.perm, mode: sel.value })));
  $("#uReset")?.addEventListener("click", (e) => { if (confirmInline(e.target)) post("reset", {}); });
  $("#uRole")?.addEventListener("change", (e) => post("role", { role: e.target.value }));
  $("#uDiscSave")?.addEventListener("click", () => post("discount", { max_discount_bp: toBp($("#uDisc").value) }));
  $("#uActive")?.addEventListener("click", (e) => { if (confirmInline(e.target)) post("active", { active: !u.active }); });
  $("#uPin").addEventListener("submit", (e) => { e.preventDefault(); post("pin", { pin: e.target.pin.value, ...(mine ? { current_password: e.target.current.value } : {}) }); });
  $("#uPw")?.addEventListener("submit", (e) => { e.preventDefault(); post("password", { password: e.target.password.value, ...(mine ? { current_password: e.target.current.value } : {}) }); });
}

// UX-26 (owner 26/11): the keyboard follows the field. A field marked lang="ar" asks the PC for the Arabic layout,
// lang="en" (barcode, English name, codes, item search) for the English one. Fire-and-forget and debounced: it never
// waits, never shows an error, and turns itself off when the PC cannot switch (404 / not supported).
function keyboardSwitcher(send, delay = 120) {
  let timer = null, last = null, off = false, busy = false, want = null;
  const fire = (lang) => {
    if (off) return;
    if (busy) { want = lang; return; }                // one request at a time; the newest wish (even = last) goes after it
    if (lang === last) return;
    last = lang; busy = true; want = null;
    Promise.resolve().then(() => send("/api/system/keyboard-layout", {
      method: "POST", credentials: "same-origin",
      ...(typeof AbortSignal !== "undefined" && AbortSignal.timeout ? { signal: AbortSignal.timeout(1500) } : {}),
      headers: { "X-Requested-With": "pharm", "Content-Type": "application/json" },     // no Idempotency-Key: no DB write
      body: JSON.stringify({ lang }),
    })).then((r) => { if (r && [404, 405, 501].includes(r.status)) off = true; else if (!r?.ok) last = null; })
      .catch(() => { last = null; })
      .finally(() => { busy = false; const next = want; want = null; if (next) fire(next); });
  };
  return (lang) => {
    if (off || (lang !== "ar" && lang !== "en")) return;
    clearTimeout(timer);
    timer = setTimeout(() => fire(lang), delay);
  };
}
const KB_SWITCH = keyboardSwitcher((url, opts) => fetch(url, opts));
document.addEventListener("focusin", (e) => {
  const el = e.target;
  if (el?.matches?.("input:not([type=checkbox]):not([type=radio]):not([type=number]), textarea")) KB_SWITCH(el.getAttribute("lang"));
});
// English-name fields write capitals as they are typed (data-upper); the cursor stays where it was
document.addEventListener("input", (e) => {
  const el = e.target;
  if (!el?.matches?.("input[data-upper]") || e.isComposing) return;
  const up = upperEn(el.value);
  if (up === el.value) return;
  const a = el.selectionStart, b = el.selectionEnd;
  el.value = up;
  try { el.setSelectionRange(a, b); } catch { /* not a text field */ }
});

// owner 04/12/2026: on the pharmacy PCs the program opens in its own window only, never in a browser tab
// («امنعه ع الكومبيوتر»). The window is the browser's --app mode (display-mode: standalone); a phone on the
// pharmacy Wi-Fi reaches another address and is never blocked. The owner can turn it off (البرنامج والنسخ).
var TAB_BLOCKED = false;   // var: route() can read it whenever it runs
const IS_THIS_PC = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
const IN_A_TAB = typeof matchMedia === "function" && matchMedia("(display-mode: browser)").matches;
function tabBlocked() {
  TAB_BLOCKED = true;
  app.innerHTML = `<section class="panel app-window-only"><h1>البرنامج بيفتح في شباكه بس</h1>
    <p>على أجهزة الصيدلية البرنامج مايتفتحش في تاب في المتصفح. افتحه في شباكه:</p>
    <div class="row mt"><button class="btn big" id="awOpen">افتح البرنامج</button></div>
    <p class="muted small mt" id="awWhy">أو من أيقونة «منصة الصيدلية» على سطح المكتب.</p></section>`;
  $("#awOpen").addEventListener("click", async (ev) => {
    ev.currentTarget.disabled = true;
    let ok = false;
    try {
      const r = await fetch("/api/system/open-window", { method: "POST", credentials: "same-origin",
        headers: { "X-Requested-With": "pharm", "Content-Type": "application/json" }, body: "{}" });
      ok = r.ok;
    } catch { /* the program is restarting */ }
    if (ok) { $("#awWhy").textContent = "اتفتح الشباك. تقدر تقفل التاب ده."; setTimeout(() => window.close(), 1500); return; }
    // never a dead end: when the window cannot start here, this tab works as before
    $("#awWhy").textContent = "الشباك مافتحش على الجهاز ده، فالبرنامج هيكمّل هنا.";
    setTimeout(() => { TAB_BLOCKED = false; if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {}); route(); }, 1200);
  });
}
async function start() {
  if (IS_THIS_PC && IN_A_TAB) {
    let only = false;
    try { only = (await (await fetch("/api/health", { credentials: "same-origin" })).json()).app_window_only === true; }
    catch { /* no answer: never block on a guess */ }
    if (only) { tabBlocked(); return; }
  }
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  route();
}
start();
