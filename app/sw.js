// Market Pulse offline support. The app's own files load fresh from the network whenever it answers within a few seconds
// (so a new version shows on the very next open, with no reload mid-animation); the saved copy is used when offline or
// slow. The news feed works the same way. Bump VERSION when app files change.
const VERSION = "mp-shell-139";
const GAMES = "mp-games";            // Wickline and the tax calculator: kept so they open instantly and offline
const SHELL = ["./", "index.html", "app.css", "app.js", "manifest.webmanifest", "icon.svg", "bg-candles.svg"];
const WAIT_MS = 3500;

self.addEventListener("install", (e) => {
  // the games are big (Moneyline is about 1.5 MB): download the new copy now, with the update, so the next time the game
  // opens it is already the new version (before, a slow phone kept opening the old saved copy)
  const games = caches.open(GAMES).then((c) => Promise.all(["wickline/", "taxes/index.html"].map((u) =>
    fetch(new Request(u, { cache: "reload" })).then((r) => r && r.ok && c.put(new URL(u, self.registration.scope).href, r)).catch(() => null))));
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL.map((u) => new Request(u, { cache: "reload" }))))
    .then(() => games).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => {
    const old = keys.filter((k) => k !== VERSION && k !== "mp-feed" && k !== GAMES);
    return Promise.all(old.map((k) => caches.delete(k))).then(() => self.clients.claim()).then(() => {
      // first install: nothing to refresh. The reload waits until activation has finished (a reload during it deadlocks)
      if (old.some((k) => k.indexOf("mp-shell-") === 0)) setTimeout(refreshOpenApps, 300);
    });
  }));
});
function refreshOpenApps() {
  self.clients.matchAll({ type: "window" }).then((cs) => cs.forEach((c) => {
    const p = new URL(c.url).pathname;
    if (/\/market-pulse\/(index\.html)?$/.test(p) && c.frameType !== "nested") c.navigate(c.url).catch(() => null);
  }));
}

// network first with a time limit; a good answer also refreshes the saved copy
function fresh(request, cacheName, cacheKey) {
  // "no-cache": always ask the server (a quick unchanged/changed check), never reuse a possibly stale HTTP-cache copy
  const net = fetch(request.url, { cache: "no-cache", credentials: "same-origin" }).then((r) => {
    if (r && r.ok) { const copy = r.clone(); caches.open(cacheName).then((c) => c.put(cacheKey || request, copy)); }
    return r;
  });
  const saved = () => caches.open(cacheName).then((c) => c.match(cacheKey || request, { ignoreSearch: true }));
  const slow = new Promise((resolve) => setTimeout(resolve, WAIT_MS)).then(saved);
  return Promise.race([net.catch(saved), slow.then((hit) => hit || net)]).then((r) => r || net);
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.indexOf("/wickline-music/") >= 0) return;       // Wickline soundtrack: stream straight from the network (range requests)
  if (url.pathname.endsWith("/data/feed.json")) { e.respondWith(fresh(e.request, "mp-feed", "data/feed.json")); return; }
  if (/\/market-pulse\/(wickline|taxes)\//.test(url.pathname) && (e.request.mode === "navigate" || /\.(html?)?$|\/$/.test(url.pathname))) {
    e.respondWith(fresh(e.request, GAMES)); return;      // quick check for a new version (tiny if unchanged), saved copy when offline or slow
  }
  const path = url.pathname.replace(/^.*\/market-pulse\//, "").replace(/^\//, "");
  if (e.request.mode === "navigate" || SHELL.indexOf(path) >= 0 || path === "") { e.respondWith(fresh(e.request, VERSION)); return; }
  e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request)));
});
