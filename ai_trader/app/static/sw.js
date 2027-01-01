// Service worker: caches the app shell so the app opens instantly and installs
// as a home-screen app. API data is never cached (always live).
const CACHE = "ai-desk-v26";
const SHELL = ["/", "/static/app.css", "/static/app.js", "/manifest.webmanifest",
  "/static/hq.js", "/static/hq3d.js", "/static/city3d.js", "/static/chart3d.js", "/static/academy.js", "/static/battle.js", "/static/kalshi.js", "/static/analysts.js", "/static/system.js", "/static/desk.js", "/static/theme.js", "/static/vendor/three.js",
  "/static/icons/icon-192.png", "/static/icons/icon-512.png", "/static/icons/apple-touch-icon.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  // Network first so updates show up; fall back to the cached shell offline.
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
        return res;
      })
      .catch(() => caches.match(e.request).then((r) => r || caches.match("/")))
  );
});
