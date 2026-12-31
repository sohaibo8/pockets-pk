const CACHE = 'pockets-pk-v3';

self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.add('/')));
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    const old = (await caches.keys()).filter(k => k !== CACHE);
    await Promise.all(old.map(k => caches.delete(k)));
    await self.clients.claim();
    // Replacing an older version: reload open pages so the new app shows at once.
    if (old.length) {
      const pages = await self.clients.matchAll({type: 'window'});
      pages.forEach(p => p.navigate(p.url).catch(() => {}));
    }
  })());
});

// Always load the newest app. The saved copy is only for when there is no connection.
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith((async () => {
    try {
      const res = await fetch(e.request);
      if (res.ok && new URL(e.request.url).pathname === '/') {
        const copy = res.clone();
        e.waitUntil(caches.open(CACHE).then(c => c.put('/', copy)));
      }
      return res;
    } catch (err) {
      return (await caches.match('/')) || Response.error();
    }
  })());
});

self.addEventListener('push', e => {
  let msg = {};
  try { msg = e.data.json(); } catch (err) {}
  e.waitUntil(self.registration.showNotification(msg.title || 'Pockets PK', {
    body: msg.body || 'A new transaction needs a pocket.',
    icon: '/icon.png',
    data: {id: msg.id || ''}
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const id = (e.notification.data && e.notification.data.id) || '';
  e.waitUntil((async () => {
    const [page] = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    if (!page) return self.clients.openWindow(id ? '/?pay=' + encodeURIComponent(id) : '/');
    page.postMessage({show: 'payment', id});
    return page.focus();
  })());
});
