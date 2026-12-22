// Service Worker (ausgeliefert als /sw.js, damit er für die ganze Anwendung gilt). Er hebt nur die Seite „Keine
// Verbindung“ und ihr Aussehen auf und zeigt sie, wenn ein Seitenaufruf am fehlenden Netz scheitert. Seiten mit Daten
// kommen immer vom Server; nichts davon wird gespeichert.
const VERSION = "__VERSION__";
const CACHE = "ic-offline-" + VERSION;
const PAGE = "/offline";
const FILES = [
  PAGE,
  "/static/css/app.css?v=" + VERSION,
  "/static/js/theme.js?v=" + VERSION,
  "/static/img/favicon.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(PAGE)));
    return;
  }
  const url = new URL(request.url);
  if (url.origin === self.location.origin && FILES.includes(url.pathname + url.search)) {
    event.respondWith(fetch(request).catch(() => caches.match(request)));
  }
});
