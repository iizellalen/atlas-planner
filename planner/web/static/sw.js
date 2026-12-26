/* Atlas service worker — makes the app installable and gives a friendly
   "can't reach your Mac" page when the phone is offline.

   Strategy:
   - static files (css, js, icons): cache first (they rarely change; bump VERSION)
   - pages: always ask the Mac first (your plan must be fresh); if that fails,
     show /offline. Pages are never cached, so private data is not stored on the phone.
*/
const VERSION = "plannner-v24";
const STATIC = ["/static/app.css?v=31", "/static/htmx.min.js", "/static/icons/icon-192.png", "/offline"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(STATIC)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return; // forms always go to the Mac
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
    return;
  }
  if (req.mode === "navigate" || req.headers.get("HX-Request")) {
    event.respondWith(fetch(req).catch(() => caches.match("/offline")));
  }
});
