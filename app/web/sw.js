// Service worker: caches the app shell only. API responses are never cached
// (financial/stock data must always be live; offline writes are a later phase).
const CACHE = "pharm-shell-v68";
const SHELL = ["/", "/static/app.css", "/static/app.js", "/static/scan.js", "/static/barcode-engine.js",
  "/static/vendor/zxing-wasm/share.js", "/static/vendor/zxing-wasm/reader/index.js",
  "/static/vendor/zxing-wasm/reader/zxing_reader.wasm", "/static/i18n-en.js", "/static/manifest.json", "/static/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// The pharmacy's PC answers in milliseconds. A phone that left the shop's Wi-Fi, or a PC whose address changed, gets no
// answer and no refusal either: the browser waits a minute and more in front of a white page. After this long the kept
// copy opens, and the program itself says in words that the PC is out of reach.
const WAIT_MS = 4000;
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;
  // network first, fall back to cached shell. Shell URLs carry ?v=<hash> (#85); offline, any cached copy will do.
  const live = fetch(e.request).then((r) => {
    const copy = r.clone();
    if (r.ok && SHELL.includes(url.pathname)) caches.open(CACHE).then((c) => c.put(url.pathname, copy));
    return r;
  });
  // only a page falls back to the program's page: a picture, a font or a script answered with HTML breaks in silence
  const kept = () => caches.match(e.request, { ignoreSearch: true })
    .then((r) => r || (e.request.mode === "navigate" ? caches.match("/") : undefined));
  e.respondWith(new Promise((done, fail) => {
    const timer = setTimeout(() => kept().then((r) => { if (r) done(r); }), WAIT_MS);      // nothing kept: go on waiting
    live.then((r) => { clearTimeout(timer); done(r); },
      (err) => { clearTimeout(timer); kept().then((r) => (r ? done(r) : fail(err)), () => fail(err)); });
  }));
  e.waitUntil(live.catch(() => {}));            // an answer that came late is still the next opening's copy
});
