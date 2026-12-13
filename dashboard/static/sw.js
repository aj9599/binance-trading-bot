// Service worker: only active over HTTPS (browsers ignore it on plain http://NAS-IP).
// Network first for everything. If the bot cannot be reached, the last page and the last
// status are shown instead, with a note "Bot nicht erreichbar, letzter Stand: ...".
const CACHE = "bot-v1";
const KEEP = ["/", "/api/status"];

self.addEventListener("install", e => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !KEEP.includes(url.pathname)) return;
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const r = await fetch(e.request);
      if (r.ok) {
        const copy = r.clone(), headers = new Headers(copy.headers);
        headers.set("X-Saved-At", String(Date.now() / 1000));
        await cache.put(url.pathname, new Response(await copy.blob(), { status: 200, headers }));
      }
      return r;
    } catch (err) {
      const old = await cache.match(url.pathname);
      if (!old) throw err;
      const headers = new Headers(old.headers);
      headers.set("X-Offline", "1");
      return new Response(await old.blob(), { status: 200, headers });
    }
  })());
});
