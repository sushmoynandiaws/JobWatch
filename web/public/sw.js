self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", () => {
  // Network passthrough: satisfies PWA installability & Web Share Target without caching API responses.
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    (async () => {
      const tabs = await self.clients.matchAll({
        type: "window",
        includeUncontrolled: true,
      });
      if (tabs.length) {
        await tabs[0].focus();
        tabs[0].postMessage("inbox");
      } else await self.clients.openWindow("/#inbox");
    })(),
  );
});
