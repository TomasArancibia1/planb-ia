// Service worker de Plan B. Guarda solo el shell estático para que la ventana abra aunque el
// servidor esté apagado. Nunca toca /api ni /entrar: chats, claves y estado siempre van al servidor.
// Al cambiar cualquier archivo del shell, sube VERSION: el worker nuevo borra la copia vieja.
const VERSION = 'planb-shell-v4';

const SHELL = [
  '/',
  '/app.css',
  '/app.js',
  '/manifest.webmanifest',
  '/iconos/icono.svg',
  '/iconos/icono-192.png',
  '/iconos/icono-512.png',
  '/iconos/icono-maskable-512.png',
  '/js/adjuntar.js',
  '/js/ajustes.js',
  '/js/api.js',
  '/js/aprobacion.js',
  '/js/arbol.js',
  '/js/buscar.js',
  '/js/chat.js',
  '/js/conectores.js',
  '/js/confirmar.js',
  '/js/diff.js',
  '/js/estado.js',
  '/js/md.js',
  '/js/oauth-cierre.js',
  '/js/onboarding.js',
  '/js/pantallas.js',
  '/js/propios.js',
  '/js/proyecto.js',
  '/js/selector.js',
  '/js/sidebar.js',
  '/js/tema.js',
  '/js/util.js',
];

self.addEventListener('install', (evento) => {
  evento.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    // Un archivo que falle no debe impedir instalar el resto.
    await Promise.all(SHELL.map(async (ruta) => {
      try {
        const resp = await fetch(ruta, { cache: 'reload', credentials: 'omit' });
        if (resp.ok) await cache.put(ruta, resp);
      } catch (e) { /* sin red durante la instalación: se llenará al navegar */ }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (evento) => {
  evento.waitUntil((async () => {
    const nombres = await caches.keys();
    await Promise.all(nombres.filter((n) => n.startsWith('planb-shell-') && n !== VERSION).map((n) => caches.delete(n)));
    await self.clients.claim();
  })());
});

function esShell(url) {
  return url.origin === self.location.origin && !url.pathname.startsWith('/api/') && !url.pathname.startsWith('/entrar')
    && !url.pathname.startsWith('/__');
}

self.addEventListener('fetch', (evento) => {
  const pedido = evento.request;
  if (pedido.method !== 'GET') return;
  const url = new URL(pedido.url);
  if (!esShell(url)) return;

  evento.respondWith((async () => {
    const cache = await caches.open(VERSION);
    try {
      // Red primero: así un archivo nuevo se ve al instante. La copia solo sirve sin servidor.
      const resp = await fetch(pedido);
      if (resp.ok && resp.type === 'basic') {
        const clave = pedido.mode === 'navigate' ? '/' : pedido;
        if (pedido.mode !== 'navigate' || url.pathname === '/') cache.put(clave, resp.clone());
      }
      return resp;
    } catch (e) {
      const guardada = await cache.match(pedido.mode === 'navigate' ? '/' : pedido, { ignoreSearch: true });
      if (guardada) return guardada;
      return new Response('Plan B no responde. Abre Plan B desde su acceso directo.', {
        status: 503,
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      });
    }
  })());
});
