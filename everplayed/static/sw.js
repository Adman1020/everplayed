// Lets the installed app open when the server can't be reached. The newest version is always fetched first, and the
// saved copy is only a fallback. History and sign-ins (/api) are never saved here.
const CACHE = "everplayed-shell";
const SHELL = ["/", "/static/app.js", "/static/style.css", "/static/icon.svg"];

self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", e => {
  const { pathname, origin } = new URL(e.request.url);
  if (e.request.method !== "GET" || origin !== location.origin || !SHELL.includes(pathname)) return;
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const fresh = await fetch(e.request);
      // A sign-in page from a proxy in front isn't Everplayed.
      if (fresh.ok && !fresh.redirected) await cache.put(pathname, fresh.clone());
      return fresh;
    } catch (error) {
      const saved = await cache.match(pathname);
      if (saved) return saved;
      throw error;
    }
  })());
});
