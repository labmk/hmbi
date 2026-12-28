import { reactive } from "vue";
// First: `storage.ts`'s module-level migration must run before the read
// below, so a browser upgrading from pre-1.4.0 still finds its saved locale
// under the new key name (docs/architecture.md, "Mounting").
import { LOCALE_KEY } from "./storage";
import en from "./locales/en.json";
import ru from "./locales/ru.json";
import de from "./locales/de.json";

const messages: Record<string, Record<string, string>> = { en, ru, de };

// A person who has never chosen gets the browser's language, not English: the
// sign-in screen is the first thing anybody sees and it is shown before there
// is an account to hold a preference. Storage can throw (private mode).
function initialLocale(): string {
  try {
    const saved = localStorage.getItem(LOCALE_KEY);
    if (saved && saved in messages) return saved;
  } catch {}
  for (const l of navigator.languages || [navigator.language]) {
    const base = (l || "").slice(0, 2).toLowerCase();
    if (base in messages) return base;
  }
  return "en";
}

const state = reactive({ locale: initialLocale() });

export function setLocale(locale: string) {
  if (!(locale in messages)) locale = "en";
  state.locale = locale;
  try {
    localStorage.setItem(LOCALE_KEY, locale);
  } catch {}
  document.documentElement.lang = locale;
}

// Applies the browser-derived default without storing it, so a later change
// of the browser's language is still followed until somebody picks one.
function applyLocale(locale: string) {
  state.locale = locale;
  document.documentElement.lang = locale;
}

export function getLocale() {
  return state.locale;
}

export function t(key: string, params?: Record<string, string | number>): string {
  const map = messages[state.locale] || messages.en;
  let val = map[key] ?? messages.en[key] ?? key;
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      val = val.replaceAll(`{{${k}}}`, String(v));
    }
  }
  return val;
}

export function availableLocales() {
  return Object.keys(messages);
}

applyLocale(state.locale);

export default t;
// A count with its unit: "1 person", "3 people", "5 человек". The forms are
// keys `<key>.one` / `.few` / `.many` / `.other`, chosen by the locale's own
// plural rules - Russian needs three forms and a "(s)" in English reads as a
// form nobody finished. A missing form falls back to `.other`.
export function tn(key: string, n: number): string {
  let form = "other";
  try {
    form = new Intl.PluralRules(state.locale).select(n);
  } catch {}
  const map = messages[state.locale] || messages.en;
  const k = `${key}.${form}`;
  const val = map[k] ?? map[`${key}.other`] ?? messages.en[`${key}.${n === 1 ? "one" : "other"}`] ?? key;
  return val.replaceAll("{{n}}", String(n));
}
