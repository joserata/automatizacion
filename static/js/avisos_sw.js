/*
 * Service worker de las notificaciones de escritorio.
 *
 * Solo muestra las notificaciones y atiende el clic: no guarda caché ni
 * intercepta peticiones. Mostrar las notificaciones desde aquí funciona en
 * más navegadores (Chrome/Edge en Android exigen hacerlo así) y, al hacer
 * clic, lleva a una pestaña del sistema ya abierta en lugar de abrir otra.
 */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("notificationclick", function (evento) {
    evento.notification.close();
    var url = (evento.notification.data && evento.notification.data.url) || "/";
    var destino = new URL(url, self.location.origin).href;

    evento.waitUntil(
        self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (pestanas) {
            var propias = pestanas.filter(function (p) { return p.url.indexOf(self.location.origin) === 0; });
            if (propias.length) {
                var pestana = propias[0];
                // La página hace la navegación (este worker no la controla).
                pestana.postMessage({ tipo: "sges-abrir", url: destino });
                return pestana.focus();
            }
            return self.clients.openWindow(destino);
        })
    );
});
