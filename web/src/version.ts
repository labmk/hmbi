// The running server's version, and whether this page is older than it
// (hmkit design/webapp.md §5b). The page records the version it LOADED with,
// once, and compares every later answer against that - not against the last
// answer, or two deploys a minute apart make the banner flicker.
//
// Read from /api/version and never from the document: iOS keeps the <head> an
// installed app was installed with, so a version baked into the page is the
// install day's forever.
import { reactive } from "vue";
import { BASE } from "./base";

export const versionState = reactive({
  loaded: "" as string,   // what this page started with
  current: "" as string,  // what the server says now
  stale: false,
  sourceDropinsAllowed: null as boolean | null,
});

export async function fetchVersion(): Promise<string> {
  try {
    const res = await fetch(BASE + "/api/version", { cache: "no-store" });
    if (!res.ok) return "";
    const body = await res.json();
    const v = String(body.version || "");
    versionState.sourceDropinsAllowed = typeof body.source_dropins_allowed === "boolean"
      ? body.source_dropins_allowed : null;
    if (!v) return "";
    if (!versionState.loaded) versionState.loaded = v;
    versionState.current = v;
    versionState.stale = v !== versionState.loaded;
    return v;
  } catch {
    return "";
  }
}

const HALF_HOUR = 30 * 60 * 1000;

// Three triggers: coming back to the app (the one that matters - a phone app
// is pocketed, not closed), a slow timer for the desktop tab that never loses
// visibility, and a new service worker taking over.
export function watchVersion(): void {
  fetchVersion();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") fetchVersion();
  });
  setInterval(fetchVersion, HALF_HOUR);
  navigator.serviceWorker?.addEventListener("controllerchange", fetchVersion);
}

export function isInstalled(): boolean {
  return (
    matchMedia("(display-mode: standalone)").matches ||
    (navigator as unknown as { standalone?: boolean }).standalone === true
  );
}
