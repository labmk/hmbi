// Browser storage key names, one source of truth (hmkit contract/spec.md §2
// rule 3, docs/architecture.md, "Mounting"): every name a mounted app writes to
// the shared origin must carry "<app>:" so one app's storage can be told
// apart from another's — `hmkit/tools/mount-check` greps shipped JS for
// exactly that prefix on every `localStorage`/`sessionStorage` call.
//
// The prefix is the install's name (contract 2.23 §2 rule 8): `migrateStorage` only drops the
// pre-1.4.0 "hmbi_..." names, run as a side effect of importing this module.

// `__HMBI_NAME__` is the install's name, substituted when the bundle is served (base.ts NAME).
export const SIGNED_IN_KEY = "__HMBI_NAME__:signed_in";
export const ROLE_KEY = "__HMBI_NAME__:role";
export const NAME_KEY = "__HMBI_NAME__:name";
export const LOCALE_KEY = "__HMBI_NAME__:locale";
export const CALENDAR_MODE_KEY = "__HMBI_NAME__:calendar_mode";

// The pre-1.4.0 names, dropped once: their values were carried forward by 1.4.0 to 3.14.0, and a
// copy into an install's names would hand one install's values to every other on the origin.
const DROP_ONLY: string[] = ["hmbi_token", "hmbi_signed_in", "hmbi_role", "hmbi_name",
  "hmbi_locale", "hmbi_calendar_mode"];

let migrated = false;

export function migrateStorage(): void {
  if (migrated) return;
  migrated = true;
  try {
    for (const oldKey of DROP_ONLY) localStorage.removeItem(oldKey);
  } catch {
    // Storage can throw (private browsing, quota, disabled) — nothing to
    // migrate into is nothing to migrate.
  }
}

migrateStorage();
