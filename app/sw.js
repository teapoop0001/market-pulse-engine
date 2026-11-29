// Market Pulse offline support: the app shell is cached; the news feed is always fetched fresh when online and the
// last copy is used when offline. Bump VERSION when app files change.
const VERSION = "mp-shell-23";
const SHELL = ["./", "index.html", "app.css", "app.js", "manifest.webmanifest", "icon.svg", "bg-candles.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== VERSION && k !== "mp-feed").map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.endsWith("/data/feed.json")) {            // network first, last copy when offline
    e.respondWith(fetch(e.request).then((r) => {
      const copy = r.clone();
      caches.open("mp-feed").then((c) => c.put("data/feed.json", copy));
      return r;
    }).catch(() => caches.open("mp-feed").then((c) => c.match("data/feed.json"))));
    return;
  }
  e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request)));
});
