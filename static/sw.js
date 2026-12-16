const CACHE = 'miobra-static-v4';
const ARCHIVOS = new Set([
    '/static/css/style.css',
    '/static/manifest.json',
    '/static/logo.png',
    '/static/icon-192.png',
    '/static/icon-512.png',
    '/static/icon_contratista.png',
    '/static/icon_trabajador.png',
    '/static/favicon.ico',
]);

self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE)
            .then(cache => cache.addAll([...ARCHIVOS]))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys()
            .then(keys => Promise.all(
                keys
                    .filter(key => (
                        key === 'planilla-v1'
                        || (key.startsWith('miobra-static-') && key !== CACHE)
                    ))
                    .map(key => caches.delete(key))
            ))
            .then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', event => {
    const requestUrl = new URL(event.request.url);
    if (
        event.request.method !== 'GET'
        || requestUrl.origin !== self.location.origin
        || !ARCHIVOS.has(requestUrl.pathname)
    ) {
        return;
    }

    event.respondWith((async () => {
        const cache = await caches.open(CACHE);
        try {
            const response = await fetch(event.request);
            if (response.ok) await cache.put(event.request, response.clone());
            return response;
        } catch (error) {
            const cachedResponse = await cache.match(event.request);
            if (cachedResponse) return cachedResponse;
            throw error;
        }
    })());
});

self.addEventListener('notificationclick', event => {
    event.notification.close();
    const url = new URL(event.notification.data.url, self.location.origin);
    if (url.origin !== self.location.origin) return;

    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({
            type: 'window',
            includeUncontrolled: true
        });
        for (const client of windows) {
            if ('focus' in client) {
                await client.focus();
                if ('navigate' in client) await client.navigate(url.href);
                return;
            }
        }
        await self.clients.openWindow(url.href);
    })());
});