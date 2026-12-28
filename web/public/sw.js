/* HMbi service worker: the APP SHELL offline, and deliberately nothing more.
 *
 * What this buys: opening the installed app with no signal shows HMbi saying
 * it is offline, instead of Safari's error page (hmkit design/webapp.md §4,
 * the cached-shell floor every app has). Pattern taken from hmtree.
 *
 * WHAT IT NEVER CACHES: anything under BASE + /api. Events, tasks, reminders
 * and review proposals are one family's personal data, per user, and a
 * calendar that is quietly stale is a missed appointment. Cached responses
 * would sit on every phone that ever opened the app, surviving sign-out,
 * keyed by URL so a shared iPad hands one person the other's day.
 *
 * NO PRECACHE LIST. Vite content-hashes everything under BASE + /static/assets,
 * so it is cached on sight and never revalidated; the document is
 * network-first, so a deploy lands the moment there is a connection.
 *
 * BASE is substituted by the server (`served_bytes` in hmbi/mount.py) from
 * the SAME "/__HMBI_BASE__" placeholder every other asset carries — "" at
 * "/", "/hmbi" mounted (docs/architecture.md, "Mounting"). Cache names carry the
 * install's name as the "<app>:" prefix a shared origin requires (hmkit contract/spec.md §2
 * rule 3, rule 8), substituted from "__HMBI_NAME__" the same way; `activate()` only ever deletes
 * a name with that prefix that is not current — never every cache, since mounted the origin is
 * everybody's.
 *
 * The version below is substituted by the server (`service_worker()` in
 * hmbi/main.py) from the VERSION file in the image, so a release always renames
 * the caches and activate() deleting the old names is the migration. A test
 * reads the SERVED file and fails if either placeholder reaches a browser. */
const BASE = '/__HMBI_BASE__'
const VERSION = '__VERSION__'
const NAME = '__HMBI_NAME__'
const SHELL = `${NAME}:shell-${VERSION}`
const ASSETS = `${NAME}:assets-${VERSION}`
const KEEP = [SHELL, ASSETS]
// `hmbi-` is the pre-1.4.0 shape, only ever the standalone install's.
const OWN_CACHE = new RegExp('^' + NAME + (NAME === 'hmbi' ? '[-:]' : ':'))

const INDEX = BASE + '/'
const OFFLINE = BASE + '/offline'
// Unhashed files, installed and then refreshed on sight. The page links the
// BASE + /static/ copies (Vite prefixes its base); the root copies are what
// the manifest names and what installs made before 1.2.0 ask for - until
// 1.2.0 each of those answered with index.html.
const ROOT_FILES = [BASE + '/favicon.svg', BASE + '/manifest.webmanifest', BASE + '/icon-192.png', BASE + '/icon-512.png']
const STATIC_PREFIX = BASE + '/static/'
const SHELL_FILES = [STATIC_PREFIX + 'favicon.svg', STATIC_PREFIX + 'manifest.webmanifest', ...ROOT_FILES]

self.addEventListener('install', (e) => {
  e.waitUntil((async () => {
    const c = await caches.open(SHELL)
    // One at a time, not addAll: addAll is atomic, and one 404 (an icon renamed
    // between builds) would throw away the whole install, silently.
    for (const url of [INDEX, OFFLINE, ...SHELL_FILES]) {
      try { await c.add(new Request(url, { cache: 'reload' })) } catch { /* keep going */ }
    }
    await self.skipWaiting()
  })())
})

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) {
      // A shared origin is everybody's: only ever touch a name that is
      // recognisably this app's own, current or not.
      if (OWN_CACHE.test(k) && !KEEP.includes(k)) await caches.delete(k)
    }
    await self.clients.claim()
  })())
})

// Sign-out drops everything the worker holds ("sign out" means the app
// forgets, even though none of it is personal); uninstall is the escape hatch
// for a bad worker, which lives on the family's phones, not on the server.
self.addEventListener('message', (e) => {
  if (e.data === 'hmbi-sw-signout' || e.data === 'hmbi-sw-uninstall') {
    e.waitUntil((async () => {
      for (const k of await caches.keys()) {
        if (OWN_CACHE.test(k)) await caches.delete(k)
      }
      if (e.data === 'hmbi-sw-uninstall') await self.registration.unregister()
    })())
  }
})

const bypass = (url) =>
  url.pathname.startsWith(BASE + '/api/') ||   // personal data, and the health probe
  url.pathname === BASE + '/metrics' ||
  url.pathname === BASE + '/sw.js'

/* A NETWORK THAT DROPS PACKETS NEVER REJECTS: fetch() simply never settles, so
 * without a deadline every catch below is dead code and the screen stays blank
 * (hmkit design/webapp.md §5). AbortController, not Promise.race, so the hung
 * request is cancelled and fetch rejects into the one failure path. */
const NAV_DEADLINE = 6000
const ASSET_DEADLINE = 8000

function fetchWithin(req, ms) {
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), ms)
  return fetch(req, { signal: ctl.signal }).finally(() => clearTimeout(timer))
}

// Never rethrow: every path resolves to a Response, ending at the offline page.
async function offlinePage() {
  return (await caches.match(OFFLINE, { cacheName: SHELL })) ||
    new Response('HMbi is offline. Reload when you have a connection.',
      { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } })
}

self.addEventListener('fetch', (e) => {
  const req = e.request
  if (req.method !== 'GET') return
  const url = new URL(req.url)
  if (url.origin !== self.location.origin) return
  if (bypass(url)) return
  if (req.headers.has('range')) return

  if (req.mode === 'navigate') {
    e.respondWith((async () => {
      try {
        const fresh = await fetchWithin(req, NAV_DEADLINE)
        if (fresh && fresh.ok) {
          const c = await caches.open(SHELL)
          c.put(INDEX, fresh.clone())
        }
        return fresh
      } catch {
        return (await caches.match(INDEX, { cacheName: SHELL })) || offlinePage()
      }
    })())
    return
  }

  if (url.pathname.startsWith(STATIC_PREFIX + 'assets/')) {
    e.respondWith((async () => {
      const hit = await caches.match(req, { cacheName: ASSETS })
      if (hit) return hit
      try {
        const res = await fetchWithin(req, ASSET_DEADLINE)
        if (res && res.ok && res.type === 'basic') {
          const c = await caches.open(ASSETS)
          c.put(req, res.clone())
        }
        return res
      } catch {
        return Response.error()
      }
    })())
    return
  }

  // Icons and the manifest: unhashed, so serve the copy we have and refresh it.
  if (url.pathname.startsWith(STATIC_PREFIX) || ROOT_FILES.includes(url.pathname)) {
    e.respondWith((async () => {
      const c = await caches.open(SHELL)
      const hit = await c.match(req)
      const net = fetchWithin(req, ASSET_DEADLINE).then((res) => {
        if (res && res.ok && res.type === 'basic') c.put(req, res.clone())
        return res
      }).catch(() => null)
      return hit || (await net) || Response.error()
    })())
  }
})
