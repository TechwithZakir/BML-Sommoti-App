// No offline access (policy): the service worker only makes the app installable and shows push alerts.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("fetch", () => {});
self.addEventListener("push", (e) => {
  const d = e.data ? e.data.json() : { title: "Sommoti", body: "An item is waiting for you" };
  e.waitUntil(self.registration.showNotification(d.title, { body: d.body, icon: "/assets/sommoti/images/sommoti-logo-192.png", data: { url: "/approve" } }));
});
self.addEventListener("notificationclick", (e) => { e.notification.close(); e.waitUntil(clients.openWindow("/approve")); });
