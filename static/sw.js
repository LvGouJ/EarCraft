"use strict";
const CACHE = "earcraft-shell-v1";
const SHELL = ["/", "/index.html", "/styles.css", "/app.js", "/l0_svgs.js", "/favicon.svg", "/manifest.webmanifest"];
self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
});
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys
    .filter((key) => key.startsWith("earcraft-shell-") && key !== CACHE)
    .map((key) => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || request.headers.has("Range") ||
      url.origin !== self.location.origin || url.pathname.startsWith("/api/") ||
      url.pathname.startsWith("/media/") || !SHELL.includes(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await fetch(request);
      if (response.status === 200 && response.type !== "opaque") {
        try { await cache.put(request, response.clone()); } catch { /* 存储已满时仍返回网络页面。 */ }
      } else if (response.status >= 500) {
        const cached = await cache.match(request);
        if (cached) return cached;
      }
      return response;
    } catch (error) {
      const cached = await cache.match(request);
      if (cached) return cached;
      throw error;
    }
  })());
});
