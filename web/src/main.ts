import { createApp } from "vue";
import { createPinia } from "pinia";
import router from "./router";
import App from "./App.vue";
import t from "./i18n";
import "./styles/main.css";
// <hm-bar>: app switcher, and the ONLY thing that renews hm_access (15 min)
// under HMC. Standalone it hides itself (hmkit ui/hm-bar.js).
import "./vendor/hm-bar.css";
import "./vendor/hm-bar.js";
import { isSignedIn, toHmcLogin } from "./session";
import { BASE, NAME } from "./base";
import { loadTheme } from "./theme";

// The credential is HMC's HttpOnly `hm_access` cookie, which the JS never touches, so every
// same-origin /api/ call needs two things the browser does not add on its own:
// `credentials: "same-origin"` (fetch defaults to "same-origin" already for same-origin
// requests in modern browsers, but is set explicitly here since that default is easy to get
// wrong) and the `X-Requested-With: <install name>` header every unsafe request is rejected without
// (403) — it is the CSRF gate, proving the request came from this app's own
// JS and not a form on some other origin riding the cookie.
const nativeFetch = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const req = input instanceof Request ? input : null;
  const url = req ? req.url : typeof input === "string" ? input : input.toString();
  // Parsed, not prefix-matched: "//host/api/" starts with "/" and is another origin.
  let sameOrigin = false;
  try { sameOrigin = new URL(url, location.href).origin === location.origin; } catch {}

  if (sameOrigin && url.includes(BASE + "/api/")) {
    const headers = new Headers(init?.headers ?? req?.headers);
    headers.set("X-Requested-With", NAME);
    init = { ...init, headers, credentials: init?.credentials ?? "same-origin" };
  }

  const res = await nativeFetch(input, init);

  // A token the server no longer accepts (it lives 15 minutes and <hm-bar> renews it; a phone
  // that slept past it gets 401 on every call). Without this the app kept showing empty screens
  // instead of HMC's sign-in (hmbi#8), which returns the person to this page.
  if (res.status === 401 && sameOrigin && url.includes(BASE + "/api/") && isSignedIn()) {
    toHmcLogin();
  }
  return res;
};

// The pre-1.0.0 localStorage token cleanup lives in storage.ts's
// `migrateStorage` now (imported transitively through ./session), run once
// at that module's load — nothing left to do here.

const app = createApp(App);
app.config.globalProperties.$t = t;
app.use(createPinia());
app.use(router);
app.mount("#app");
loadTheme();
// The cached shell (hmkit design/webapp.md §4). Served from /sw.js, not
// /static/sw.js, so its scope is the whole app. `?sw=off` is the escape hatch:
// it tells an installed worker to drop its caches and unregister, because a bad
// worker lives on the family's phones where a redeploy cannot reach it.
if ("serviceWorker" in navigator) {
  if (new URLSearchParams(location.search).get("sw") === "off") {
    navigator.serviceWorker.getRegistrations().then((regs) => {
      for (const r of regs) {
        r.active?.postMessage("hmbi-sw-uninstall");
        r.unregister();
      }
    });
  } else {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register(BASE + "/sw.js", { scope: BASE + "/" }).catch(() => {});
    });
  }
}
