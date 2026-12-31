self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", () => {
  // Network passthrough: satisfies PWA installability & Web Share Target without caching API responses.
});

function isSafeLocalUrl(u) {
  return (
    typeof u === "string" &&
    u.startsWith("/") &&
    !u.startsWith("//") &&
    !u.includes("\\")
  );
}

self.addEventListener("push", (event) => {
  let title = "JobWatch BD";
  let body = "";
  let url = "/#inbox";
  if (event.data) {
    try {
      const data = event.data.json();
      if (data && typeof data === "object") {
        if (typeof data.title === "string" && data.title.trim()) {
          title = data.title.trim();
        }
        if (typeof data.body === "string") {
          body = data.body.slice(0, 220);
        }
        if (isSafeLocalUrl(data.url)) {
          url = data.url;
        }
      }
    } catch {
      body = event.data.text().slice(0, 220);
    }
  }
  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      icon: "/brand.svg",
      data: { url },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const rawUrl =
    event.notification.data && typeof event.notification.data.url === "string"
      ? event.notification.data.url
      : "/#inbox";
  const targetUrl = isSafeLocalUrl(rawUrl) ? rawUrl : "/#inbox";
  event.waitUntil(
    (async () => {
      const tabs = await self.clients.matchAll({
        type: "window",
        includeUncontrolled: true,
      });
      if (tabs.length) {
        await tabs[0].focus();
        tabs[0].postMessage(
          targetUrl === "/#inbox" ? "inbox" : { type: "navigate", url: targetUrl },
        );
      } else {
        await self.clients.openWindow(targetUrl);
      }
    })(),
  );
});
