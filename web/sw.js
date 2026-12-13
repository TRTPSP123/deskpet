/* 小桌 PWA Service Worker：缓存应用外壳，离线时仍能打开界面。
   对话数据永远以本地服务为准，不缓存到 SW，保证记忆只存家里电脑。 */
const CACHE = "deskpet-shell-v39";
const ASSETS = [
  '/mobile.css',
  "/",
  "/app.css?v=20261201open2",
  "/app.js?v=20261201open2",
  "/onboarding.js?v=20261119onboard3",
  "/manifest.json",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // 只缓存静态外壳，API 请求始终走网络
  if (url.pathname.startsWith("/api/")) {
    return;
  }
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

