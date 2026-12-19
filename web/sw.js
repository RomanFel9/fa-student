// Файл создаётся сборкой (ui/build.py). Править его здесь
// бесполезно: при следующей сборке он будет перезаписан.
const CACHE = 'fa-student-83d23ee0b82e';
const ASSETS = ['/', '/index.html', '/manifest.json'];

self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);

  // API и ruz.fa.ru — только сеть, без кэша
  if (url.hostname === 'ruz.fa.ru' || url.pathname.startsWith('/api/')) return;

  const isPage = e.request.mode === 'navigate'
              || url.pathname === '/'
              || url.pathname.endsWith('.html');

  if (isPage) {
    // Сначала сеть: иначе обновление приложения человек увидит
    // только со второго открытия, а до тех пор будет уверен,
    // что ничего не изменилось
    e.respondWith(
      fetch(e.request).then(r => {
        if (r.ok) {
          const clone = r.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
        }
        return r;
      }).catch(() => caches.match(e.request).then(c => c || caches.match('/index.html')))
    );
    return;
  }

  // Остальное — из кэша с обновлением в фоне
  e.respondWith(
    caches.match(e.request).then(cached => {
      const net = fetch(e.request).then(r => {
        if (r.ok) {
          const clone = r.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
        }
        return r;
      });
      return cached || net;
    })
  );
});
