import { BASE } from "./base";

// The instance theme (hm/theme). "auto" removes the attribute so tokens.css
// follows the device's colour scheme; light and dark pin it. Any other value
// must not be written: tokens.css answers only these two.
export function applyTheme(t: string): void {
  const el = document.documentElement;
  if (t === "light" || t === "dark") el.dataset.theme = t;
  else delete el.dataset.theme;
}

// HMC's theme rides on /api/auth/me, so a page that is already signed in takes it at start;
// session.ts applies it on the first probe of one that is not.
export async function loadTheme(): Promise<void> {
  try {
    const res = await fetch(BASE + "/api/auth/me");
    if (res.ok) applyTheme((await res.json()).theme);
  } catch {}
}
