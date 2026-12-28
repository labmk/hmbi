// The calendar page's own rules: which day an item belongs to, how a week, a month and a year are
// laid out, and where an item stands in the time grid. They follow HMobile's native calendar, so a
// person meets the same calendar on the phone and here. Pure: no Vue, no fetch.

import { formatWith } from "./vendor/datetime.js";

const DAY = 24 * 60;

export type Lang = "en" | "de" | "ru";

export const WEEKDAYS: Record<Lang, string[]> = {
  en: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
  de: ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"],
  ru: ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"],
};
export const WEEK_WORD: Record<Lang, string> = { en: "Week", de: "KW", ru: "Неделя" };
export const MONTHS: Record<Lang, string[]> = {
  en: ["January", "February", "March", "April", "May", "June", "July", "August",
       "September", "October", "November", "December"],
  de: ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
       "September", "Oktober", "November", "Dezember"],
  ru: ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
       "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"],
};

export function wallLang(lang: string): Lang {
  return lang in WEEKDAYS ? (lang as Lang) : "en";
}

// ---- dates (local calendar days; a Date here is always a local midnight) ----

const pad2 = (n: number) => String(n).padStart(2, "0");

export function dayKey(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
export function midnight(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}
export function addDays(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
}
export function fromKey(key: string): Date {
  const [y, m, d] = key.split("-").map(Number);
  return new Date(y, m - 1, d);
}
/** Monday = 0. */
export function weekday(d: Date): number {
  return (d.getDay() + 6) % 7;
}
/** Days as whole numbers: a place in the feed is then arithmetic, with no clock change in it. */
export const dayNumber = (d: Date) => Math.round(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86400000);
export function numberDay(n: number): Date {
  const u = new Date(n * 86400000);
  return new Date(u.getUTCFullYear(), u.getUTCMonth(), u.getUTCDate());
}
export const hhmm = (d: Date) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
const dm = (d: Date) => `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)}`;

/** Monday of the week the display shows: this week on Mon-Fri, next from Saturday. */
export function weekMonday(now: Date): Date {
  let d = midnight(now);
  if (weekday(d) >= 5) d = addDays(d, 7 - weekday(d));
  return addDays(d, -weekday(d));
}

/** First date of a day span: the work week (5) is weekMonday, 7 the ISO week, 1 and 3 start there. */
export function daysStart(day: Date, days: number): Date {
  const d = midnight(day);
  if (days === 5) return weekMonday(d);
  if (days === 7) return addDays(d, -weekday(d));
  return d;
}

/** The days on screen in words: "Tuesday, 2 March", "2 – 4 March", "1 – 7 March · Week 9". */
export function spanWords(first: Date, n: number, locale: string, lang: Lang): string {
  if (n <= 1) return formatWith(first, locale, { weekday: "long", day: "numeric", month: "long" });
  const last = addDays(first, n - 1);
  const one = first.getMonth() === last.getMonth();
  const say = (d: Date, month: "long" | "short") => formatWith(d, locale, { day: "numeric", month });
  const span = one ? `${first.getDate()}${lang === "de" ? "." : ""} – ${say(last, "long")}` : `${say(first, "short")} – ${say(last, "short")}`;
  return weekday(first) === 0 && n >= 5 ? `${span} · ${WEEK_WORD[lang]} ${isoWeek(first)}` : span;
}

function isoWeek(d: Date): number {
  // The week holding that week's Thursday, counted from the year's first one.
  const thu = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 3 - weekday(d));
  const yday = Math.round((thu.getTime() - new Date(thu.getFullYear(), 0, 1).getTime()) / 86400000);
  return 1 + Math.floor(yday / 7);
}

// ---- items ------------------------------------------------------------------

/** One event occurrence or one task, on the days it touches. */
export interface Item {
  id: string;
  title: string;
  location: string;
  kind: "event" | "task";
  allDay: boolean;
  first: string;          // YYYY-MM-DD, the first and the last day it touches
  last: string;
  start: Date | null;     // timed items
  end: Date | null;       // null when unknown
  data: any;              // the source row, for opening it
  reminders?: number;     // reminders due for it
}

/** The last day a timed item touches: one that ends at midnight ended the day before. */
export function lastDay(start: Date, end: Date | null): string {
  return dayKey(end && end > start ? new Date(end.getTime() - 1) : start);
}

const minutes = (d: Date) => d.getHours() * 60 + d.getMinutes();

/** The minutes of `day` a timed item covers. Without an end an event is an hour long and a task,
 *  a moment, half an hour. */
export function clockSpan(it: Item, day: string): [number, number] {
  const start = it.first < day ? 0 : minutes(it.start as Date);
  if (it.last > day) return [start, DAY];
  if (!it.end || it.end <= (it.start as Date)) return [start, Math.min(start + (it.kind === "task" ? 30 : 60), DAY)];
  return [start, minutes(it.end) || DAY];
}

/** "08:00–09:30", "14.12.–16.12.", or "" for one whole day. */
export function when(it: Item): string {
  if (it.first !== it.last) return `${dm(fromKey(it.first))}.–${dm(fromKey(it.last))}.`;
  if (it.allDay || !it.start) return "";
  return it.end && it.end > it.start ? `${hhmm(it.start)}–${hhmm(it.end)}` : hhmm(it.start);
}

/** What touches `day`, all-day items first, then by start. */
export function on(items: Item[], day: string): Item[] {
  return items.filter((it) => it.first <= day && it.last >= day).sort((a, b) =>
    Number(b.allDay) - Number(a.allDay) || (a.start?.getTime() ?? 0) - (b.start?.getTime() ?? 0)
    || a.title.localeCompare(b.title));
}

// ---- the time grid ------------------------------------------------------------

export interface Day { date: Date; key: string; weekday: string; label: string; today: boolean }

/** `n` days from `first`. */
export function daysFrom(first: Date, n: number, now: Date, lang: Lang): Day[] {
  const today = dayKey(now);
  return Array.from({ length: n }, (_, i) => {
    const date = addDays(first, i);
    const key = dayKey(date);
    return { date, key, weekday: WEEKDAYS[lang][weekday(date)], today: key === today,
             label: `${WEEKDAYS[lang][weekday(date)]} ${dm(date)}.${date.getFullYear()}` };
  });
}

export interface Card { item: Item; from: number; to: number; lane: number; lanes: number }

/** The timed items of `day`, overlapping ones side by side. */
export function cards(items: Item[], day: string): Card[] {
  const out: Card[] = [];
  let cluster: Card[] = [];
  let ends: number[] = [];
  let clusterEnd = -1;
  const flush = () => {
    for (const c of cluster) out.push({ ...c, lanes: ends.length });
    cluster = []; ends = [];
  };
  const spans = on(items, day).filter((it) => !it.allDay)
    .map((item) => { const [from, to] = clockSpan(item, day); return { item, from, to: Math.max(to, from + 1) }; })
    .sort((a, b) => a.from - b.from || b.to - a.to);
  for (const s of spans) {
    if (s.from >= clusterEnd) flush();
    let lane = ends.findIndex((e) => e <= s.from);
    if (lane === -1) lane = ends.length;
    ends[lane] = s.to;
    cluster.push({ ...s, lane, lanes: 1 });
    clusterEnd = Math.max(clusterEnd, s.to);
  }
  flush();
  return out;
}

// ---- the feed of days ---------------------------------------------------------

/** The items of each day, so that a column asks for its own and not for all of them. */
export function byDay(items: Item[]): Map<string, Item[]> {
  const out = new Map<string, Item[]>();
  for (const it of items) {
    for (let key = it.first; key <= it.last; key = dayKey(addDays(fromKey(key), 1))) {
      const list = out.get(key);
      if (list) list.push(it); else out.set(key, [it]);
    }
  }
  return out;
}

export interface Lane { item: Item; lane: number; first: number; last: number }

/** All-day items as bands over their days, each in the topmost row free on its first day. A band
 *  keeps its row over its whole length, so it stands still while the days move under it. */
export function lanes(items: Item[]): Lane[] {
  const ends: number[] = [];
  return items.filter((it) => it.allDay)
    .map((item) => ({ item, lane: 0, first: dayNumber(fromKey(item.first)), last: dayNumber(fromKey(item.last)) }))
    .sort((a, b) => a.first - b.first || b.last - a.last || a.item.title.localeCompare(b.item.title))
    .map((b) => {
      let lane = ends.findIndex((e) => e < b.first);
      if (lane < 0) lane = ends.length;
      ends[lane] = b.last;
      return { ...b, lane };
    });
}

// ---- month and year -------------------------------------------------------------

export interface Band { item: Item; col: number; span: number }
export interface Week { days: (Day | null)[]; rows: Band[][]; hidden: number[] }

/** The Monday-first weeks of the month of `anchor`; a day of another month is null. */
export function monthWeeks(anchor: Date, now: Date, lang: Lang): (Day | null)[][] {
  const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const n = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0).getDate();
  const slots: (Day | null)[] = [...Array(weekday(first)).fill(null), ...daysFrom(first, n, now, lang)];
  while (slots.length % 7) slots.push(null);
  return Array.from({ length: slots.length / 7 }, (_, r) => slots.slice(r * 7, r * 7 + 7));
}

/** A week's items as bands in at most `max` rows. Items of several days are placed first, so one
 *  keeps its row across the week; `hidden` counts, per day, what did not fit. */
export function arrange(days: (Day | null)[], items: Item[], max: number): Week {
  const rows: Band[][] = Array.from({ length: max }, () => []);
  const hidden = days.map(() => 0);
  const order = [...items].sort((a, b) =>
    Number(a.first === a.last) - Number(b.first === b.last) || Number(b.allDay) - Number(a.allDay)
    || a.first.localeCompare(b.first) || (a.start?.getTime() ?? 0) - (b.start?.getTime() ?? 0)
    || a.title.localeCompare(b.title));
  for (const item of order) {
    const cols = days.flatMap((d, i) => (d && item.first <= d.key && item.last >= d.key ? [i] : []));
    if (!cols.length) continue;
    const band = { item, col: cols[0], span: cols.length };
    const row = rows.find((r) => r.every((b) => b.col + b.span <= band.col || b.col >= band.col + band.span));
    if (row) row.push(band);
    else for (const c of cols) hidden[c]++;
  }
  return { days, rows: rows.filter((r) => r.length), hidden };
}
