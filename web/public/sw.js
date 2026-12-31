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
