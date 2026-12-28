// Session state for the UI only. The credential is HMC's HttpOnly `hm_access` cookie, which the
// browser cannot read and must not try to: `hmbi:signed_in` is a plain hint the router and the
// components use to decide what to render before the first API round trip.
// It carries NO credential — the cookie is the credential, and the server is
// the only authority on whether a request is actually authenticated. A stale
// or forged flag here gets the user nothing more than a screen that then
// 401s and sends the browser to HMC's sign-in.

import { SIGNED_IN_KEY, ROLE_KEY, NAME_KEY } from "./storage";
import { BASE } from "./base";
import { applyTheme } from "./theme";

export function isSignedIn(): boolean {
  try {
    return localStorage.getItem(SIGNED_IN_KEY) === "1";
  } catch {
    // Storage can throw (private browsing, quota, disabled) — treat as signed out.
    return false;
  }
}

export function markSignedIn(user: { role?: string; display_name?: string }): void {
  try {
    localStorage.setItem(SIGNED_IN_KEY, "1");
    if (user.role) localStorage.setItem(ROLE_KEY, user.role);
    if (user.display_name) localStorage.setItem(NAME_KEY, user.display_name);
  } catch {}
}

export function clearSignedIn(): void {
  try {
    localStorage.removeItem(SIGNED_IN_KEY);
    localStorage.removeItem(ROLE_KEY);
    localStorage.removeItem(NAME_KEY);
  } catch {}
}

export type Probe = "ok" | "regrant" | "forbidden" | "none";

// HMC signs people in (hmbi#109): a person arrives carrying only HMC's `hm_access` cookie, which
// this code cannot read, so the server is the authority and is asked. 403 is "signed in to HMC,
// no grant here" (auth.py get_current_user), not "sign in again". Signed in, the answer also
// carries HMC's theme, which is applied here: the page shows nothing signed out, so it needs no
// public route of its own.
export async function probeSession(): Promise<Probe> {
  try {
    const res = await fetch(BASE + "/api/auth/me");
    if (res.ok) {
      const me = await res.json();
      markSignedIn(me);
      applyTheme(me.theme);
      return "ok";
    }
    if (res.status !== 403) return "none";
    // A grant newer than the session: the server dropped hm_access and set the one-shot marker,
    // so one more pass through HMC's sign-in picks it up (hmkit governance.md, hmkit#540).
    const body = await res.json().catch(() => ({}));
    return body.regrant ? "regrant" : "forbidden";
  } catch {
    return "none";
  }
}

// Where HMC's sign-in sends the browser back to: the full same-origin path of `here` (BASE + the
// route), because `next` is read by HMC, not by this app's router. /_hmc/ is the one root-relative
// prefix a mounted app may use (contract/spec.md §2).
export function hmcLoginUrl(here: string): string {
  return "/_hmc/login?next=" + encodeURIComponent(here);
}

export function toHmcLogin(): void {
  clearSignedIn();
  location.assign(hmcLoginUrl(location.pathname + location.search));
}
