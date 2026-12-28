<script setup lang="ts">
// The calendar: Day, 3 days, Work week and Week are one feed of days at different widths
// (CalendarFeed.vue); Month turns page by page and Year scrolls. The bars around it are App.vue's.
import { ref, onMounted, onBeforeUnmount, computed, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import CalendarFeed from "../components/CalendarFeed.vue";
import CalendarPager from "../components/CalendarPager.vue";
import CalendarMonth from "../components/CalendarMonth.vue";
import CalendarYear from "../components/CalendarYear.vue";
import Icon from "../components/Icon.vue";
import { tucked, useBars } from "../bars";
import { calendarPlace } from "../place";
import { outdate, pieces, piecesFor, readPiece } from "../occurrences";
import t, { getLocale } from "../i18n";
import { CALENDAR_MODE_KEY } from "../storage";
import { BASE } from "../base";
import { reminderItems } from "../reminders";
import { formatWith } from "../vendor/datetime.js";
import {
  addDays, dayKey, dayNumber, daysStart, fromKey, hhmm, lastDay, midnight, numberDay, on, spanWords, wallLang,
  weekday, type Item,
} from "../calendar";

type Mode = "day" | "days3" | "workweek" | "week" | "month" | "year";
const MODES: Mode[] = ["day", "days3", "workweek", "week", "month", "year"];
// Each key written out, so the catalogue check finds it.
const MODE_KEY: Record<Mode, string> = {
  day: "calendar.view_day", days3: "calendar.view_days3", workweek: "calendar.view_workweek",
  week: "calendar.view_week", month: "calendar.view_month", year: "calendar.view_year",
};
const SPAN: Partial<Record<Mode, number>> = { day: 1, days3: 3, workweek: 5, week: 7 };
const SPAN_MODE: Record<number, Mode> = { 1: "day", 3: "days3", 5: "workweek", 7: "week" };

const router = useRouter();
const tasks = ref<any[]>([]);
const dueReminders = ref<any[]>([]);
const now = ref(new Date());

const route = useRoute();
function storedMode(): Mode | null {
  try {
    const m = localStorage.getItem(CALENDAR_MODE_KEY) as Mode | null;
    return m && MODES.includes(m) ? m : null;
  } catch { return null; }
}
function dayFromQuery(v: unknown): Date | null {
  const m = typeof v === "string" && /^(\d{4})-(\d{2})-(\d{2})$/.exec(v);
  return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
}
// The URL wins over the stored mode: it is the place Back returns to. A phone opens with three
// days, the widest view that still reads the names; a view somebody chose is kept.
const qMode = route.query.mode as Mode;
const mode = ref<Mode>(MODES.includes(qMode) ? qMode : (storedMode() || (window.innerWidth < 600 ? "days3" : "week")));
const span = computed(() => SPAN[mode.value] ?? 0);

// `d` is a day of the period: a week opens on its Monday. `at` is the first day itself, for a feed
// that was swiped to rest in the middle of a week.
const exact = dayFromQuery(route.query.at);
const asked = dayFromQuery(route.query.d) || midnight(new Date());
const anchorDate = ref(exact && span.value ? exact : span.value ? daysStart(asked, span.value) : exact || asked);

watch(mode, (m) => { try { localStorage.setItem(CALENDAR_MODE_KEY, m); } catch {} });
// Mirror the period into the URL (replace, not push: moving through days is not history).
watch([mode, anchorDate], () => {
  const a = anchorDate.value;
  const whole = !span.value || dayKey(daysStart(a, span.value)) === dayKey(a);
  const query: Record<string, string> = { mode: mode.value, [whole ? "d" : "at"]: dayKey(a) };
  calendarPlace.path = router.resolve({ name: "calendar", query }).fullPath;
  if (route.query.mode !== query.mode || route.query.d !== query.d || route.query.at !== query.at) router.replace({ query });
}, { immediate: true });

// ---------- Period ----------
const lang = computed(() => wallLang(getLocale()));
const feed = ref<InstanceType<typeof CalendarFeed> | null>(null);
// The days on screen, while they move; the anchor follows when they rest.
const seen = ref({ first: dayNumber(anchorDate.value), span: span.value });

/** The anchor `by` months on, on the same day or the month's last. */
function addMonths(d: Date, by: number): Date {
  const last = new Date(d.getFullYear(), d.getMonth() + by + 1, 0).getDate();
  return new Date(d.getFullYear(), d.getMonth() + by, Math.min(d.getDate(), last));
}
const anchorAt = (at: number) => (at ? addMonths(anchorDate.value, mode.value === "year" ? at * 12 : at) : anchorDate.value);
/** First and last day on screen. */
function period(d: Date): [Date, Date] {
  const y = d.getFullYear(), m = d.getMonth();
  if (mode.value === "year") return [new Date(y, 0, 1), new Date(y, 11, 31)];
  if (mode.value === "month") return [new Date(y, m, 1), new Date(y, m + 1, 0)];
  return [d, addDays(d, span.value - 1)];
}
const pageKey = (at: number) => `${mode.value}|${dayKey(period(anchorAt(at))[0])}`;
const pages = computed(() => ({ prev: pageKey(-1), current: pageKey(0), next: pageKey(1) }));
const title = computed(() => {
  const a = anchorDate.value;
  if (mode.value === "year") return String(a.getFullYear());
  if (mode.value === "month") return formatWith(a, getLocale(), { month: "long", year: "numeric" });
  return spanWords(numberDay(seen.value.first), seen.value.span, getLocale(), lang.value);
});
const todayShown = computed(() => {
  const today = dayNumber(now.value);
  if (span.value) return today >= seen.value.first && today < seen.value.first + seen.value.span;
  const [first, last] = period(anchorDate.value).map(dayNumber);
  return today >= first && today <= last;
});

// ---------- Data ----------
const failed = ref(false);
const settled = ref(false);  // the shown period has been read, or could not be
const AHEAD = 45;            // days read on both sides of the screen

const wanted = computed(() => {
  if (!span.value) { const [a, b] = period(anchorDate.value); return piecesFor(addDays(a, -1), addDays(b, 1)); }
  return piecesFor(numberDay(seen.value.first - 1), numberDay(seen.value.first + seen.value.span));
});
const ahead = computed(() => {
  if (mode.value === "year") return [];
  if (mode.value === "month") return piecesFor(period(anchorAt(-1))[0], period(anchorAt(1))[1]);
  return piecesFor(numberDay(seen.value.first - AHEAD), numberDay(seen.value.first + AHEAD));
});
async function loadEvents() {
  const keys = wanted.value;
  settled.value = false;
  const ok = (await Promise.all(keys.map(readPiece))).every(Boolean);
  if (keys.join() !== wanted.value.join()) return;
  failed.value = !ok;
  settled.value = true;
  for (const key of ahead.value) void readPiece(key);
}
/** Read again, keeping what is drawn until the answer is here. */
function refresh() {
  outdate();
  return loadEvents();
}
async function load() {
  await Promise.all([
    refresh(),
    fetch(BASE + "/api/tasks").then(async (r) => { if (r.ok) tasks.value = await r.json(); }).catch(() => {}),
    fetch(BASE + "/api/reminders/due").then(async (r) => { if (r.ok) dueReminders.value = reminderItems(await r.json()); }).catch(() => {}),
  ]);
}

function fromOccurrence(o: any): Item {
  const start = new Date(o.start), end = o.end ? new Date(o.end) : null;
  // An all-day occurrence is its own zone's days; a timed one the viewer's.
  const first = o.all_day ? o.start_local.slice(0, 10) : dayKey(start);
  return {
    id: `event-${o.event_id}-${o.start}`, title: o.title, location: o.location ?? "", kind: "event",
    allDay: !!o.all_day, first, last: o.all_day ? o.last_day ?? first : lastDay(start, end),
    start: o.all_day ? null : start, end: o.all_day ? null : end, data: o,
  };
}
// A task is a moment on the viewer's day; one due at midnight has no time of day and sits with
// the all-day items.
function fromTask(tk: any): Item {
  const due = new Date(tk.due_date);
  const allDay = due.getHours() === 0 && due.getMinutes() === 0;
  return {
    id: `task-${tk.id}`, title: tk.title, location: "", kind: "task", allDay,
    first: dayKey(due), last: dayKey(due), start: allDay ? null : due, end: null, data: tk,
  };
}
// An event a move has just put elsewhere, drawn there until the server's rows say so.
const moved = ref<Record<string, Item>>({});
const items = computed<Item[]>(() => {
  const out = new Map<string, Item>();
  // An item that runs across a piece's edge comes back from both.
  for (const p of Object.values(pieces.value)) for (const o of p.rows) {
    const it = fromOccurrence(o);
    out.set(it.id, moved.value[it.id] ?? it);
  }
  for (const tk of tasks.value) if (tk.due_date) { const it = fromTask(tk); out.set(it.id, it); }
  const due = dueReminders.value;
  return [...out.values()].map((it) => {
    const n = due.filter((r: any) => (it.kind === "task" ? r.task_id === it.data.id : r.event_id === it.data.event_id)).length;
    return n ? { ...it, reminders: n } : it;
  });
});
const busy = computed(() => {
  const year = anchorDate.value.getFullYear();
  const days = new Set<string>();
  for (const it of items.value) {
    let key = it.first < `${year}-01-01` ? `${year}-01-01` : it.first;
    for (; key <= it.last && key <= `${year}-12-31`; key = dayKey(addDays(fromKey(key), 1))) days.add(key);
  }
  return days;
});
const reminderDays = computed(() => new Set<string>(
  dueReminders.value.filter((r: any) => r.trigger_at).map((r: any) => dayKey(new Date(r.trigger_at)))));

// ---------- Navigation ----------
const yearDay = ref<Date | null>(null);
const jump = ref(0);  // asks the year to scroll to the anchor's month
function onSeen(first: number, days: number) { seen.value = { first, span: days }; }
function onRest(first: number, days: number) {
  seen.value = { first, span: days };
  if (dayNumber(anchorDate.value) !== first) anchorDate.value = numberDay(first);
  if (SPAN_MODE[days] && mode.value !== SPAN_MODE[days]) mode.value = SPAN_MODE[days];
}
function turn(dir: 1 | -1) { yearDay.value = null; anchorDate.value = anchorAt(dir); }
/** The arrows: the next or the previous days, a week always from its Monday. */
function step(dir: 1 | -1) {
  if (!span.value) { turn(dir); return; }
  const first = seen.value.first, n = span.value;
  if (n < 5) { void feed.value?.glide(first + dir * n); return; }
  const day = weekday(numberDay(first));
  void feed.value?.glide(first - day + (dir > 0 ? 7 : day ? 0 : -7));
}
function today() {
  now.value = new Date();
  yearDay.value = null;
  const first = span.value ? daysStart(now.value, span.value) : midnight(now.value);
  if (span.value && feed.value) void feed.value.glide(dayNumber(first));
  else { anchorDate.value = first; jump.value++; }
}
/** Another width keeps the days: today when it is on screen, else the first one shown. */
function show(m: Mode) {
  const from = todayShown.value ? midnight(now.value) : span.value ? numberDay(seen.value.first) : anchorDate.value;
  const days = SPAN[m];
  if (days && span.value && feed.value) { void feed.value.glide(dayNumber(daysStart(from, days)), days); return; }
  anchorDate.value = days ? daysStart(from, days) : from;
  seen.value = { first: dayNumber(anchorDate.value), span: days ?? 0 };
  mode.value = m;
}
function pinched(dir: 1 | -1) {
  if (mode.value === "month") show(dir > 0 ? "year" : "week");
  else if (dir < 0) show("month");
}
function openDay(date: Date) {
  anchorDate.value = date;
  seen.value = { first: dayNumber(date), span: 1 };
  mode.value = "day";
}
function pickYearDay(date: Date | null) {
  yearDay.value = date;
  if (date) anchorDate.value = date;
}
watch(mode, () => { yearDay.value = null; });

const online = ref(navigator.onLine);
useBars(() => ({
  context: failed.value || !online.value ? t("calendar.offline_at", { place: title.value }) : title.value,
  options: MODES.map((m) => ({ key: m, label: t(MODE_KEY[m]), on: mode.value === m, act: () => show(m) })),
  main: todayShown.value ? undefined : { label: t("calendar.today"), act: today },
  step: { prev: () => step(-1), next: () => step(1) },
}));

// How many items a month's day names: what fits the window, two at least.
const size = ref({ w: window.innerWidth, h: window.innerHeight });
const resized = () => { size.value = { w: window.innerWidth, h: window.innerHeight }; };
const wired = () => { online.value = navigator.onLine; if (online.value) void load(); };
function monthRows(d: Date): number {
  const [first, last] = period(d);
  const weeks = Math.ceil((((first.getDay() + 6) % 7) + last.getDate()) / 7);
  const row = (size.value.h - 180) / weeks - 48;
  return Math.min(Math.max(Math.floor(row / (size.value.w <= 640 ? 44 : 28)), 2), 6);
}

// ---------- Create and move ----------
const moveError = ref("");
const saving = ref(false);
function newEvent(start?: Date) {
  router.push({ name: "event-create", query: start ? { start: `${dayKey(start)}T${hhmm(start)}` } : {} });
}
const newOn = (d: Date) => newEvent(new Date(d.getFullYear(), d.getMonth(), d.getDate(), 9));
// One date of a series is not a row of its own, so a series is moved in its form.
const movable = (it: Item) => it.kind === "event" && !it.allDay && !it.data.recurring && !saving.value;

function rfc3339(d: Date): string {
  const off = -d.getTimezoneOffset(), a = Math.abs(off), two = (n: number) => String(n).padStart(2, "0");
  return `${dayKey(d)}T${hhmm(d)}:${two(d.getSeconds())}${off < 0 ? "-" : "+"}${two(Math.floor(a / 60))}:${two(a % 60)}`;
}
async function moveEvent(it: Item, start: Date) {
  const end = it.end ? new Date(it.end.getTime() + start.getTime() - (it.start as Date).getTime()) : null;
  moveError.value = "";
  saving.value = true;
  moved.value = { [it.id]: { ...it, start, end, first: dayKey(start), last: lastDay(start, end) } };
  try {
    const res = await fetch(`${BASE}/api/hm/items/event/${it.data.event_id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(end ? { start: rfc3339(start), end: rfc3339(end) } : { start: rfc3339(start) }),
    });
    if (res.ok) await refresh();
    else {
      const detail = (await res.json().catch(() => null))?.detail;
      moveError.value = typeof detail === "string" ? detail : t("events.save_failed");
    }
  } catch {
    moveError.value = t("events.save_failed");
  } finally {
    moved.value = {};
    saving.value = false;
  }
}

function openItem(it: Item) {
  if (it.kind === "task") router.push({ name: "task-edit", params: { id: it.data.id } });
  else router.push({ name: "event-edit", params: { id: it.data.event_id } });
}

// ---------- The list beside the calendar, on a wide window ----------
// Each item once, on its first day on screen.
const groups = computed(() => {
  const [first, last] = span.value
    ? [dayKey(numberDay(seen.value.first)), dayKey(numberDay(seen.value.first + seen.value.span - 1))]
    : period(anchorDate.value).map(dayKey);
  const out = new Map<string, Item[]>();
  for (const it of items.value) {
    if (it.last < first || it.first > last) continue;
    const key = it.first < first ? first : it.first;
    out.set(key, [...(out.get(key) ?? []), it]);
  }
  return [...out].sort((a, b) => a[0].localeCompare(b[0])).map(([day, list]) => ({ day, items: on(list, day) }));
});
const formatDay = (key: string) => formatWith(fromKey(key), getLocale(), { weekday: "long", month: "long", day: "numeric" });
const beside = computed(() => size.value.w >= 1100 && mode.value !== "year");

let clock = 0;
onMounted(async () => {
  window.addEventListener("resize", resized);
  window.addEventListener("online", wired);
  window.addEventListener("offline", wired);
  clock = window.setInterval(() => { now.value = new Date(); }, 60000);
  await load();
});
watch(() => [...wanted.value, ...ahead.value].join(), () => void loadEvents());
onBeforeUnmount(() => {
  window.removeEventListener("resize", resized);
  window.removeEventListener("online", wired);
  window.removeEventListener("offline", wired);
  window.clearInterval(clock);
});
function tuck(e: Event) {
  const y = (e.currentTarget as HTMLElement).scrollTop;
  if (Math.abs(y - lastY) > 6) { tucked.value = y > lastY && y > 8; lastY = y; }
}
let lastY = 0;
</script>

<template>
  <div class="cal" :class="{ beside }">
    <div class="cal-main">
      <p v-if="moveError" class="cal-error" role="alert">{{ moveError }}
        <button type="button" class="btn-quiet" :aria-label="t('common.close')" @click="moveError = ''"><Icon name="close" /></button></p>
      <Transition name="cal-swap">
        <CalendarFeed
          v-if="span" key="feed" ref="feed" class="cal-page" :start="dayNumber(anchorDate)" :span="span" :items="items" :now="now" :lang="lang" :movable="movable"
          @seen="onSeen" @rest="onRest" @month="show('month')" @tuck="tucked = $event" @open="openItem" @slot="newEvent" @move="moveEvent"
        />
        <div v-else :key="mode" class="cal-page cal-pages" @scroll.passive.capture="tuck">
          <CalendarPager :class="{ fixed: mode === 'year' }" :pages="pages" :slides="mode === 'month'" :blocked="false" @step="turn" @zoom="pinched" v-slot="{ at }">
            <CalendarMonth
              v-if="mode === 'month'" :date="anchorAt(at)" :now="now" :lang="lang" :selected="dayKey(anchorAt(at))"
              :items="items" :rows="monthRows(anchorAt(at))" :reminders="reminderDays"
              @day="openDay" @open="openItem" @create="newOn"
            />
            <CalendarYear
              v-else :date="anchorAt(at)" :now="now" :lang="lang" :items="items" :busy="busy" :day="yearDay" :jump="jump"
              @day="pickYearDay" @open="openItem" @create="newOn"
            />
          </CalendarPager>
        </div>
      </Transition>
    </div>

    <aside v-if="beside" class="cal-list" :aria-label="t('calendar.upcoming')">
      <p v-if="settled && !failed && !groups.length" class="muted">{{ t("calendar.no_items") }}</p>
      <section v-for="g in groups" :key="g.day">
        <h2>{{ formatDay(g.day) }}</h2>
        <button v-for="it in g.items" :key="it.id" type="button" class="cal-row" :class="it.kind" @click="openItem(it)">
          <span class="cal-time">{{ it.start ? hhmm(it.start) : t("events.all_day") }}</span>
          <span class="cal-name">{{ it.title }}</span>
          <Icon v-if="it.reminders" name="reminder" :size="16" :title="t('reminders.title_n', { n: it.reminders })" />
        </button>
      </section>
    </aside>
  </div>
</template>

<style scoped>
/* The calendar fills what the header leaves and scrolls inside, under the floating bars. */
.cal { height: calc(100dvh - var(--bar-h)); display: grid; grid-template-columns: minmax(0, 1fr); }
.cal.beside { grid-template-columns: minmax(0, 1fr) 320px; }
.cal-main { position: relative; min-height: 0; overflow: hidden; }
.cal-page { position: absolute; inset: 0; }
.cal-page:deep(.fd-body) { --under: var(--foot-h); }
.cal-pages { overflow-y: auto; padding-bottom: var(--foot-h); background: var(--bg-raised); }
.cal-pages .fixed { height: calc(100dvh - var(--bar-h)); }
.cal-pages:has(.fixed) { overflow: hidden; padding-bottom: 0; }
.cal-swap-enter-active, .cal-swap-leave-active { transition: opacity .2s ease, transform .2s ease; }
.cal-swap-enter-from { opacity: 0; transform: scale(.985); }
.cal-swap-leave-to { opacity: 0; transform: scale(1.015); }
@media (prefers-reduced-motion: reduce) { .cal-swap-enter-active, .cal-swap-leave-active { transition: none; } }
/* Over the calendar, not above it: a message must not push the hours under a finger. */
.cal-error { position: absolute; z-index: 6; top: 64px; left: 50%; transform: translateX(-50%); width: max-content; max-width: calc(100% - 32px); margin: 0; padding: 0 0 0 var(--space-3); display: flex; align-items: center; gap: var(--space-2); border: 1px solid var(--danger); border-radius: var(--radius); background: var(--bg-raised); color: var(--danger); font-size: var(--text-sm); }
.cal-error button { border: 0; }

.cal-list { overflow-y: auto; border-left: 1px solid var(--border); padding: 0 var(--space-4) var(--space-5); }
.cal-list h2 { margin: var(--space-5) 0 var(--space-2); font-size: var(--text-md); font-weight: 600; }
.cal-row { width: 100%; min-height: 44px; display: flex; align-items: center; justify-content: flex-start; gap: var(--space-2); padding: 0 var(--space-2); border: 0; border-left: 3px solid var(--accent); border-radius: 0; background: none; text-align: left; font-weight: 400; }
.cal-row + .cal-row { margin-top: var(--space-1); }
.cal-row.task { border-color: var(--success); }
.cal-row:hover { background: var(--bg-hover); }
.cal-time { flex: none; min-width: 52px; color: var(--text-muted); font-size: var(--text-sm); font-variant-numeric: tabular-nums; }
.cal-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
