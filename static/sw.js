const CACHE = 'pockets-pk-v4';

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

// Load the newest app, but when the server is asleep or there is no connection, open the saved copy.
const PATIENCE = 1500;  // milliseconds
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith((async () => {
    const isApp = new URL(e.request.url).pathname === '/';
    const newest = fetch(e.request).then(async res => {
      if (!isApp) return res;
      // Render can answer with its own "waking up" page. Never keep or show that one.
      if (!res.ok || !(await res.clone().text()).includes('<title>Pockets PK</title>')) throw new Error('not the app');
      await (await caches.open(CACHE)).put('/', res.clone());
      return res;
    });
    e.waitUntil(newest.catch(() => {}));
    const saved = isApp && await caches.match('/');
    if (!saved) return newest.catch(() => fetch(e.request));
    const late = new Promise(done => setTimeout(done, PATIENCE, saved));
    return Promise.race([newest.catch(() => saved), late]);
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
