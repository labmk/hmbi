<script setup lang="ts">
// One row of days without pages. The width shows 1, 3, 5 or 7 of them; a swipe runs over as many
// as it likes and rests on the start of a day; a pinch changes the width of a day under the
// fingers and settles on 1, 3 or 7.
//
// It is one native scroller in both directions, so a swipe has the platform's own feel and speed,
// and the headings (sticky top) and the hours (sticky left) cannot drift from the columns. Every
// place in it is `--cw`, the width of a day, times a number: a pinch writes one property.
// Only the days near the screen are in the document. The scroller is DAYS long; at rest near an
// end it moves its first day (`base`) and its offset together, which shows nothing.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import Icon from "./Icon.vue";
import t from "../i18n";
import {
  addDays, byDay, cards, daysFrom, lanes, numberDay, weekday, when, type Card, type Item, type Lang,
} from "../calendar";
import { calendarPlace } from "../place";

const props = defineProps<{
  start: number; span: number; items: Item[]; now: Date; lang: Lang; movable: (item: Item) => boolean;
}>();
const emit = defineEmits<{
  (e: "seen", first: number, span: number): void;   // the days on screen while they move
  (e: "rest", first: number, span: number): void;   // where it came to a stand
  (e: "month"): void;                               // pinched wider than a week
  (e: "tuck", down: boolean): void;
  (e: "open", item: Item): void;
  (e: "slot", start: Date): void;
  (e: "move", item: Item, start: Date): void;
}>();

const HOUR = 48;
const MIN_H = 18;
const GUTTER = 36;
const DAYS = 801;
const EDGE = 150;          // days left at an end before the scroller is moved on
const LANE = 20;
const ROWS = 4;            // rows of all-day items before "+n"
const STOPS = [1, 3, 7];   // where a pinch settles
const px = (min: number) => (min / 60) * HOUR;
const still = window.matchMedia("(prefers-reduced-motion: reduce)");

const root = ref<HTMLElement | null>(null);
const cols = ref<HTMLElement | null>(null);
const base = ref(props.start - (DAYS >> 1));
const drawn = ref({ from: 0, to: 0 });       // indexes of the days in the document
const seen = ref({ from: props.start, to: props.start + props.span });
const free = ref(false);                     // no snapping: a pinch or a glide holds the place
let span = props.span;                       // days in the width, a fraction while it changes
let cw = 1;

// ---------- Place ----------
const room = () => (root.value as HTMLElement).clientWidth - GUTTER;
const place = () => base.value + (root.value as HTMLElement).scrollLeft / cw;

function draw(first: number) {
  const a = Math.floor(first) - base.value, b = Math.ceil(first + span) - base.value;
  const d = drawn.value;
  if (a - 2 < d.from || b + 2 > d.to) {
    const ahead = Math.ceil(span) + 5;
    drawn.value = { from: Math.max(a - ahead, 0), to: Math.min(b + ahead, DAYS) };
  }
  const from = Math.round(first), to = Math.round(first + span);
  if (from !== seen.value.from || to !== seen.value.to) {
    seen.value = { from, to };
    emit("seen", from, to - from);
  }
}
/** Put day `first` at the left edge with `days` in the width. */
function put(first: number, days: number) {
  const el = root.value as HTMLElement;
  span = days;
  // Whole 64ths of a pixel, a browser's own unit: rounded per day, 400 of them stand 2 px off.
  cw = Math.round((room() / days) * 64) / 64;
  el.style.setProperty("--cw", `${cw}px`);
  el.scrollLeft = (first - base.value) * cw;
  draw(first);
}
/** Move the scroller's own days so that `first` is far from both ends. */
function rebase(first: number, force = false) {
  const i = first - base.value;
  if (!force && i > EDGE && i < DAYS - EDGE) return;
  base.value = Math.round(first) - (DAYS >> 1);
  drawn.value = { from: 0, to: 0 };
}

let resting = 0;
let touching = 0;
let lastTop = 0;
function scrolled() {
  const el = root.value as HTMLElement;
  if (!free.value) draw(place());
  if (Math.abs(el.scrollTop - lastTop) > 6) {
    if (moved && !held.value) emit("tuck", el.scrollTop > lastTop && el.scrollTop > 8);
    lastTop = el.scrollTop;
    if (moved) calendarPlace.gridY = el.scrollTop - pad.value;
  }
  window.clearTimeout(resting);
  resting = window.setTimeout(rest, 140);
}
async function rest() {
  resting = 0;
  if (free.value || touching || !root.value) return;
  const first = Math.round(place());
  // Between two days the browser is still on its way to one of them.
  if (Math.abs(place() - first) * cw > 1.5) { resting = window.setTimeout(rest, 140); return; }
  settledRows.value = rowsIn(first, first + Math.round(span));
  await makeRoom();
  emit("rest", first, Math.round(span));
  const was = base.value;
  rebase(first);
  if (base.value !== was) {
    free.value = true;
    draw(first);
    await nextTick();
    put(first, span);
    free.value = false;
  }
}

// ---------- Glide: Today, the arrows, the view menu, the end of a pinch ----------
let frame = 0;
function halt() { cancelAnimationFrame(frame); frame = 0; }
async function glide(first: number, days = Math.round(span), ms = 280) {
  halt();
  window.clearTimeout(resting);
  free.value = true;
  let from = place();
  const was = span, far = 1.5 * Math.max(days, was);
  // A far day arrives from its own side; the days between are not run through.
  if (Math.abs(first - from) > 2 * far) {
    from = first + (from < first ? -far : far);
    rebase(from, true);
    draw(from);
    await nextTick();
  }
  await new Promise<void>((done) => {
    if (still.matches || !ms) { put(first, days); done(); return; }
    const t0 = performance.now();
    const step = (at: number) => {
      const k = Math.min(Math.max((at - t0) / ms, 0), 1), e = 1 - (1 - k) ** 3;
      put(from + (first - from) * e, was + (days - was) * e);
      if (k < 1) frame = requestAnimationFrame(step); else done();
    };
    put(from, was);
    frame = requestAnimationFrame(step);
  });
  free.value = false;
  await nextTick();
  await rest();
}
defineExpose({ glide });

// ---------- Pinch ----------
let pinch: { apart: number; span: number; focus: number; wide: number } | null = null;
let queued = 0;
let wheelEnd = 0;

function spread(e: TouchEvent): [number, number] {
  const [a, b] = [e.touches[0], e.touches[1]];
  const box = (root.value as HTMLElement).getBoundingClientRect();
  return [Math.max(Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), 1),
          Math.min(Math.max((a.clientX + b.clientX) / 2 - box.left - GUTTER, 0), room())];
}
function grab(apart: number, x: number) {
  halt();
  drop();
  window.clearTimeout(resting);
  free.value = true;   // also stops a swipe still running
  pinch = { apart, span, focus: place() + x / cw, wide: span };
}
/** Past one day and past a week the width gives way, but less and less. */
const give = (days: number) => (days < 1 ? days ** 0.35 : days > 7 ? 7 * (days / 7) ** 0.35 : days);
function squeeze(apart: number, x: number) {
  if (!pinch) return;
  const p = pinch;
  p.wide = p.span * (p.apart / apart);
  cancelAnimationFrame(queued);
  queued = requestAnimationFrame(() => {
    if (pinch !== p) return;
    const days = give(p.wide);
    put(p.focus - (x / room()) * days, days);
    lastX = x;
  });
}
let lastX = 0;
function release() {
  if (!pinch) return;
  const p = pinch;
  pinch = null;
  cancelAnimationFrame(queued);
  if (p.wide > 10.5) { free.value = false; emit("month"); return; }
  // A pinch that clearly went one way reaches at least the next width that way.
  const near = (days: number) => STOPS.reduce((a, b) => (Math.abs(Math.log(b / days)) < Math.abs(Math.log(a / days)) ? b : a));
  let to = near(p.wide);
  const turned = p.wide / p.span;
  if (turned > 1.18 && to <= p.span) to = STOPS.find((n) => n > p.span) ?? 7;
  if (turned < 0.85 && to >= p.span) to = [...STOPS].reverse().find((n) => n < p.span) ?? 1;
  if (Math.abs(turned - 1) < 0.08) to = Math.round(p.span);
  // The day between the fingers stays on screen.
  const day = Math.floor(p.focus);
  const first = Math.min(Math.max(Math.round(p.focus - (lastX / room()) * to), day - to + 1), day);
  void glide(first, to, 240);
}

function touchStart(e: TouchEvent) {
  touching = e.touches.length;
  if (e.touches.length === 2) {
    e.preventDefault();
    const [apart, x] = spread(e);
    lastX = x;
    grab(apart, x);
  }
}
function touchMove(e: TouchEvent) {
  if (held.value) { e.preventDefault(); return; }
  if (!pinch || e.touches.length < 2) { if (pinch) e.preventDefault(); return; }
  if (e.cancelable) e.preventDefault();
  squeeze(...spread(e));
}
function touchEnd(e: TouchEvent) {
  touching = e.touches.length;
  // The form is open before the browser makes a tap of the release: that tap would land on it.
  if (swallow && e.cancelable) e.preventDefault();
  if (pinch && e.touches.length < 2) { release(); return; }
  if (!touching && !free.value) { window.clearTimeout(resting); resting = window.setTimeout(rest, 140); }
}
// A trackpad's pinch: a wheel with Control in Chromium and Firefox, gesture events in Safari.
function wheel(e: WheelEvent) {
  if (!e.ctrlKey) return;
  e.preventDefault();
  const x = e.clientX - (root.value as HTMLElement).getBoundingClientRect().left - GUTTER;
  if (!pinch) { lastX = x; grab(1, x); }
  const p = pinch as unknown as { span: number; wide: number };
  squeeze(p.span / (p.wide * Math.exp(Math.max(-40, Math.min(40, e.deltaY)) * 0.01)), x);
  window.clearTimeout(wheelEnd);
  wheelEnd = window.setTimeout(release, 160);
}
function gesture(e: Event) {
  e.preventDefault();
  if (touching) return;
  const g = e as Event & { scale: number; clientX: number };
  const x = g.clientX - (root.value as HTMLElement).getBoundingClientRect().left - GUTTER;
  if (e.type === "gesturestart") { lastX = x; grab(1, x); }
  else if (e.type === "gesturechange") squeeze(g.scale, x);
  else release();
}

// ---------- What is drawn ----------
const indexed = computed(() => byDay(props.items.filter((it) => !it.allDay)));
// A column's cards are worked out once per reading of the items: a swipe only adds columns.
let laid = new Map<string, Card[]>();
watch(indexed, () => { laid = new Map(); }, { flush: "sync" });
function cardsOf(key: string): Card[] {
  const list = indexed.value.get(key) ?? [];
  let have = laid.get(key);
  if (!have) laid.set(key, have = cards(list, key));
  return have;
}
const days = computed(() => {
  const { from, to } = drawn.value;
  return daysFrom(numberDay(base.value + from), Math.max(to - from, 0), props.now, props.lang)
    .map((d, i) => ({ ...d, i: from + i, day: weekday(d.date) }));
});
const nowMinutes = computed(() => props.now.getHours() * 60 + props.now.getMinutes());

const open = ref(false);     // all rows of all-day items
const bands = computed(() => lanes(props.items));
const cap = computed(() => (open.value ? 99 : ROWS));
function rowsIn(from: number, to: number): number {
  let n = 0;
  for (const b of bands.value) if (b.first < to && b.last >= from) n = Math.max(n, b.lane + 1);
  return n;
}
// The rows grow while days with more of them come in and shrink only at rest, so the hours do not
// move up and down under a swipe.
const settledRows = ref(0);
const rows = computed(() => Math.min(Math.max(rowsIn(seen.value.from, seen.value.to), settledRows.value), cap.value));
watch(bands, () => { settledRows.value = rowsIn(seen.value.from, seen.value.to); }, { immediate: true });
// The rows lie over the hours while they grow, and the hours get room for them only at rest, the
// offset moved by the same amount: an hour stays where it is under the finger. The first reading
// after opening moves nothing, so that 8:00 stands under the rows.
const strip = computed(() => (rows.value ? rows.value * LANE + 4 : 0));
const pad = ref(0);
let moved = false;   // somebody has scrolled the hours
async function makeRoom() {
  await nextTick();
  const by = strip.value - pad.value, el = root.value;
  if (!by || !el) return;
  pad.value = strip.value;
  await nextTick();
  el.scrollTop = moved ? el.scrollTop + by : calendarPlace.gridY ?? 8 * HOUR;
  lastTop = el.scrollTop;
}
const touched = () => { moved = true; };
watch(strip, () => { if (!touching && !free.value && !resting) void makeRoom(); });
const shownBands = computed(() => {
  const a = base.value + drawn.value.from, z = base.value + drawn.value.to;
  return bands.value.filter((b) => b.first < z && b.last >= a).map((b) => {
    const from = Math.max(b.first - base.value, 0), to = Math.min(b.last + 1 - base.value, DAYS);
    return { ...b, style: { left: `calc(var(--cw) * ${from} + 1px)`, width: `calc(var(--cw) * ${to - from} - 3px)`, top: `${b.lane * LANE}px` } };
  });
});
// A day with more rows than are shown says how many are not, in the last one.
const folded = computed(() => {
  if (open.value) return new Map<number, number>();
  const count = new Map<number, number>();
  for (const b of shownBands.value) for (let n = b.first; n <= b.last; n++) count.set(n, Math.max(count.get(n) ?? 0, b.lane + 1));
  const out = new Map<number, number>();
  for (const [n, top] of count) if (top > ROWS) {
    out.set(n, shownBands.value.filter((b) => b.lane >= ROWS - 1 && b.first <= n && b.last >= n).length);
  }
  return out;
});
const hiddenBand = (b: { lane: number; first: number; last: number }) => {
  if (open.value || b.lane < ROWS - 1) return false;
  if (b.lane >= ROWS) return true;
  for (let n = b.first; n <= b.last; n++) if (folded.value.has(n)) return true;
  return false;
};

function cardStyle(c: Card) {
  return {
    top: px(c.from) + "px", height: Math.max(MIN_H, px(c.to - c.from) - 1) + "px",
    left: `calc(${(c.lane / c.lanes) * 100}% + 1px)`, width: `calc(${100 / c.lanes}% - 2px)`,
  };
}
const label = (it: Item) => [it.title, when(it), it.location,
  it.reminders ? t("reminders.title_n", { n: it.reminders }) : "",
  it.data.human_edited ? t("calendar.human_edited") : ""].filter(Boolean).join(", ");

// ---------- Hold and drag ----------
// Holding an empty time (or dragging, with a mouse) lifts a block that follows in quarter hours;
// letting go starts an event there. Holding or dragging a movable event moves it, at its length.
const HOLD = 400;     // ms
interface Press { id: number; x: number; y: number; day: number; minute: number; item: Item | null; mouse: boolean }
const held = ref<{ day: number; minute: number; item: Item | null } | null>(null);
let press: Press | null = null;
let timer = 0;
let turn = 0;
let swallow = false;  // the click that follows a finished hold
let finger = { clientX: 0, clientY: 0 };

function at(e: { clientX: number; clientY: number }): { day: number; y: number } {
  const box = (cols.value as HTMLElement).getBoundingClientRect();
  return { day: base.value + Math.floor((e.clientX - box.left) / cw), y: e.clientY - box.top };
}
const quarter = (min: number) => Math.round(min / 15) * 15;

function follow(e: { clientX: number; clientY: number }) {
  if (!press) return;
  finger = { clientX: e.clientX, clientY: e.clientY };
  const { day, y } = at(e);
  if (press.item) {
    const from = press.minute + quarter(((e.clientY - press.y) / HOUR) * 60);
    held.value = { day, minute: Math.min(Math.max(from, 0), 23 * 60 + 45), item: press.item };
    lean();
  } else {
    // The block's top stands half an hour above the finger, so the finger does not cover its time.
    // The day stays the one first held, as on the phone.
    held.value = { day: press.day, minute: Math.min(Math.max(quarter((y / HOUR) * 60 - 30), 0), 23 * 60), item: null };
  }
}
/** An event held at the side brings in the next day, and the next after a while. */
function lean() {
  const box = (root.value as HTMLElement).getBoundingClientRect();
  const dir = finger.clientX > box.right - 24 ? 1 : finger.clientX < box.left + GUTTER + 14 ? -1 : 0;
  if (!dir) { window.clearTimeout(turn); turn = 0; return; }
  if (turn) return;
  turn = window.setTimeout(async () => {
    if (!held.value) { turn = 0; return; }
    await glide(Math.round(place()) + dir);
    turn = 0;
    if (held.value) follow(finger);
  }, 550);
}
function lift(e: { clientX: number; clientY: number }) {
  if (!press || held.value) return;
  window.clearTimeout(timer);
  follow(e);
  cols.value?.setPointerCapture(press.id);
  if (!press.mouse) navigator.vibrate?.(10);
}
function down(e: PointerEvent) {
  swallow = false;
  if (held.value || press) { drop(); return; }
  if (e.button !== 0 || free.value) return;
  const el = (e.target as HTMLElement).closest<HTMLElement>("[data-item]");
  const { day } = at(e);
  const card = el ? props.items.find((it) => it.id === el.dataset.item) : undefined;
  if (el && (!card || !props.movable(card))) return;
  const start = card?.start;
  press = { id: e.pointerId, x: e.clientX, y: e.clientY, day, item: card ?? null, mouse: e.pointerType === "mouse",
            minute: start ? start.getHours() * 60 + start.getMinutes() : 0 };
  timer = window.setTimeout(() => { if (press) lift({ clientX: press.x, clientY: press.y }); }, HOLD);
}
function move(e: PointerEvent) {
  if (!press || e.pointerId !== press.id) return;
  if (held.value) { follow(e); return; }
  const far = Math.hypot(e.clientX - press.x, e.clientY - press.y);
  if (press.mouse && far > 4) lift(e);
  else if (far > 8) drop();
}
function up(e: PointerEvent) {
  if (!press || e.pointerId !== press.id) return;
  const p = press, h = held.value;
  drop();
  if (!h) return;
  swallow = true;
  const far = Math.hypot(e.clientX - p.x, e.clientY - p.y);
  if (!p.item) emit("slot", clock(numberDay(h.day), h.minute));
  else if ((far >= 12 || h.day !== p.day) && (h.day !== p.day || h.minute !== p.minute)) {
    // Counted from the day it was taken in: an event past midnight is drawn on two.
    emit("move", p.item, clock(addDays(p.item.start as Date, h.day - p.day), h.minute));
  }
}
const clock = (d: Date, min: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate(), Math.floor(min / 60), min % 60);

function drop() {
  window.clearTimeout(timer);
  window.clearTimeout(turn);
  turn = 0;
  press = null;
  held.value = null;
}
function clicked(e: MouseEvent) {
  if (swallow) { swallow = false; e.stopPropagation(); e.preventDefault(); }
}
// A finger held on the page asks the browser for its menu; here it lifts a block.
function menu(e: Event) { if (press || held.value) e.preventDefault(); }
function key(e: KeyboardEvent) { if (e.key === "Escape") drop(); }

const two = (n: number) => String(n).padStart(2, "0");
const heldLabel = computed(() => {
  if (!held.value) return "";
  const time = `${two(Math.floor(held.value.minute / 60))}:${two(held.value.minute % 60)}`;
  return held.value.item ? `${time} ${held.value.item.title}` : time;
});
const heldStyle = computed(() => {
  if (!held.value) return {};
  const { day, minute, item } = held.value;
  const long = item?.end ? (item.end.getTime() - (item.start as Date).getTime()) / 60000 : 60;
  return {
    top: px(minute) + "px", height: Math.max(MIN_H, px(Math.min(long, 1440 - minute))) + "px",
    left: `calc(var(--cw) * ${day - base.value} + 1px)`,
  };
});

// ---------- Life ----------
let sizes: ResizeObserver | null = null;
let width = 0;
onMounted(async () => {
  const el = root.value as HTMLElement;
  free.value = true;
  width = room();
  draw(props.start);
  await nextTick();
  put(props.start, props.span);
  el.scrollTop = lastTop = calendarPlace.gridY ?? 8 * HOUR;
  await nextTick();
  free.value = false;
  // Not passive: a held block and a pinch must stop the scroll that would start under the finger.
  el.addEventListener("touchstart", touchStart, { passive: false });
  el.addEventListener("touchmove", touchMove, { passive: false });
  el.addEventListener("touchend", touchEnd, { passive: false });
  el.addEventListener("touchcancel", touchEnd, { passive: false });
  el.addEventListener("wheel", wheel, { passive: false });
  for (const g of ["gesturestart", "gesturechange", "gestureend"]) el.addEventListener(g, gesture, { passive: false });
  for (const e of ["pointerdown", "wheel", "keydown"]) el.addEventListener(e, touched, { passive: true, once: true });
  window.addEventListener("keydown", key);
  sizes = new ResizeObserver(() => {
    if (!root.value || room() === width || free.value) return;
    const first = seen.value.from;
    width = room();
    put(first, Math.round(span));
  });
  sizes.observe(el);
});
onBeforeUnmount(() => {
  halt();
  drop();
  cancelAnimationFrame(queued);
  window.clearTimeout(resting);
  window.clearTimeout(wheelEnd);
  sizes?.disconnect();
  window.removeEventListener("keydown", key);
});
defineOptions({ name: "CalendarFeed" });
</script>

<template>
  <div ref="root" class="fd" :class="{ free }" :style="{ '--days': DAYS }" tabindex="0" :aria-label="t('nav.calendar')" role="region" @scroll.passive="scrolled">
    <div class="fd-head">
      <div class="fd-corner"><i :style="{ height: strip + 'px' }"></i></div>
      <div class="fd-row">
        <div v-for="d in days" :key="d.key" class="fd-dayhead" :style="{ left: `calc(var(--cw) * ${d.i})` }" :aria-label="d.label" :aria-current="d.today ? 'date' : undefined">
          <span class="fd-weekday">{{ d.weekday }}</span>
          <span class="fd-num" :class="{ today: d.today }">{{ d.date.getDate() }}</span>
        </div>
      </div>
      <div class="fd-allday" :style="{ height: strip + 'px' }">
        <button
          v-for="b in shownBands" v-show="!hiddenBand(b)" :key="b.item.id" type="button" class="fd-band" :class="b.item.kind" :style="b.style"
          :aria-label="label(b.item)" :title="label(b.item)" @click="emit('open', b.item)"
        ><span>{{ b.item.title }}</span></button>
        <button
          v-for="[n, count] in folded" :key="n" type="button" class="fd-more" :aria-label="t('calendar.more_n', { n: count })"
          :style="{ left: `calc(var(--cw) * ${n - base} + 1px)`, top: (ROWS - 1) * LANE + 'px' }" @click="open = true"
        >+{{ count }}</button>
      </div>
    </div>
    <div class="fd-body" :style="{ paddingTop: pad + 'px' }">
      <div class="fd-gutter" aria-hidden="true">
        <div v-for="h in 24" :key="h" class="fd-hour">{{ two(h - 1) }}</div>
      </div>
      <!-- What a swipe comes to rest on: one mark per day of the scroller, always the same ones. -->
      <div v-show="!free" class="fd-stops" aria-hidden="true"><i v-for="n in DAYS" :key="n"></i></div>
      <div
        ref="cols" class="fd-cols" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="drop"
        @click.capture="clicked" @contextmenu="menu"
      >
        <div v-for="d in days" :key="d.key" v-memo="[d.key, d.i, d.today && nowMinutes, items, held?.item?.id, lang]" class="fd-col" :class="{ rest: d.day > 4, monday: d.day === 0 }" :data-day="d.key" :style="{ left: `calc(var(--cw) * ${d.i})` }">
          <button
            v-for="c in cardsOf(d.key)" :key="c.item.id" type="button" class="fd-card" :data-item="c.item.id"
            :class="[c.item.kind, { lifted: held?.item?.id === c.item.id }]"
            :style="cardStyle(c)" :aria-label="label(c.item)" :title="label(c.item)" @click="emit('open', c.item)"
          >
            <span class="fd-title" :class="{ one: c.to - c.from < 45 || c.lanes > 1 }"><Icon v-if="c.item.reminders" name="reminder" :size="12" />{{ c.item.title }}</span>
            <span v-if="c.item.location" class="fd-where">{{ c.item.location }}</span>
          </button>
          <i v-if="d.today" class="fd-now" :style="{ top: px(nowMinutes) + 'px' }"></i>
        </div>
        <div v-if="held" class="fd-held" :style="heldStyle">{{ heldLabel }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.fd { --gutter: 36px; --cw: 100px; position: relative; height: 100%; overflow: auto; overscroll-behavior: contain; overflow-anchor: none; background: var(--bg-raised);
  scroll-snap-type: x mandatory; scroll-padding-left: var(--gutter); scrollbar-width: none; touch-action: pan-x pan-y; outline-offset: -2px; }
.fd::-webkit-scrollbar { display: none; }
.fd.free { scroll-snap-type: none; }
.fd-head, .fd-body { width: calc(var(--cw) * var(--days) + var(--gutter)); }
.fd-head { position: sticky; top: 0; z-index: 4; display: grid; grid-template-columns: var(--gutter) minmax(0, 1fr); height: 56px; background: var(--bg-raised); }
.fd-corner { position: sticky; left: 0; z-index: 2; height: 56px; background: var(--bg-raised); }
.fd-corner i { position: absolute; top: 100%; left: 0; width: 100%; box-sizing: content-box; background: var(--bg-raised); border-bottom: 1px solid var(--border-strong); transition: height .18s ease-out; }
.fd-row { position: relative; height: 56px; }
.fd-dayhead { position: absolute; top: 4px; width: var(--cw); display: flex; flex-direction: column; align-items: center; gap: 1px; }
.fd-weekday { font-size: var(--text-xs); color: var(--text-muted); }
.fd-num { min-width: 30px; padding: 1px 5px; border-radius: 999px; font-size: 17px; font-weight: 600; line-height: 28px; text-align: center; font-variant-numeric: tabular-nums; }
.fd-num.today { background: var(--accent); color: var(--accent-ink); }
.fd-allday { position: absolute; top: 100%; left: var(--gutter); right: 0; overflow: clip; background: var(--bg-raised); border-bottom: 1px solid var(--border-strong); transition: height .18s ease-out; }
.fd-band, .fd-more { position: absolute; min-height: 0; height: 18px; margin: 0; padding: 0 4px; border: 0; border-radius: 4px; font-size: var(--text-xs); line-height: 18px; text-align: left; justify-content: flex-start; color: var(--text); cursor: pointer; }
/* clip and not hidden: hidden makes the band a scroller of its own, and the name could not stay in
   sight while a long band runs out at the left. */
.fd-band { display: block; overflow: clip; font-weight: 600; background: var(--accent-quiet); border-left: 3px solid var(--accent); }
.fd-band.task { border-color: var(--success); background: var(--bg-sunken); }
.fd-band > span { position: sticky; left: calc(var(--gutter) + 4px); display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fd-more { width: calc(var(--cw) - 3px); background: none; color: var(--text-muted); font-weight: 600; }
.fd-body { position: relative; box-sizing: content-box; height: calc(48px * 24 + var(--under, 0px)); }
.fd-gutter { position: sticky; left: 0; z-index: 3; width: var(--gutter); height: 100%; background: var(--bg-raised); }
.fd-hour { height: 48px; padding-right: 5px; text-align: right; font-size: var(--text-xs); line-height: 14px; color: var(--text-muted); font-variant-numeric: tabular-nums; }
/* As tall as the hours: a browser rests only on marks that are in sight. */
.fd-stops { position: absolute; inset: 0 0 0 var(--gutter); display: flex; pointer-events: none; }
.fd-stops i { flex: 1 1 0; min-width: 0; scroll-snap-align: none start; }
.fd-cols { position: absolute; bottom: var(--under, 0px); left: var(--gutter); right: 0; height: calc(48px * 24); user-select: none; -webkit-user-select: none; -webkit-touch-callout: none;
  background: linear-gradient(var(--border), var(--border)) 0 0 / 100% 1px repeat-x, repeating-linear-gradient(transparent 0 47px, var(--border) 47px 48px); }
.fd-col { position: absolute; top: 0; bottom: 0; width: var(--cw); box-sizing: border-box; border-left: 1px solid var(--border); }
.fd-col.monday { border-left-color: var(--border-strong); }
.fd-col.rest { background: color-mix(in srgb, var(--bg-sunken) 55%, transparent); }
/* min-height: 0 on the buttons: the global control height (44 px) would stretch a half-hour item
   over the next one; an item's height is its length. */
.fd-card { position: absolute; min-height: 0; box-sizing: border-box; margin: 0; padding: 1px 2px 1px 4px; display: flex; flex-direction: column; align-items: stretch; justify-content: flex-start; gap: 0; overflow: hidden; text-align: left; color: var(--text); background: var(--accent-quiet); border: 0; border-left: 3px solid var(--accent); border-radius: 4px; font-size: var(--text-xs); line-height: 1.25; cursor: pointer; }
.fd-card.task { border-color: var(--success); background: var(--bg-sunken); }
.fd-card:hover, .fd-band:hover { filter: brightness(.96); }
.fd-card.lifted { opacity: .35; }
.fd-title { flex: none; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; font-weight: 600; hyphens: auto; text-overflow: ellipsis; }
.fd-title.one { display: block; white-space: nowrap; }
.fd-title :deep(svg) { display: inline-block; vertical-align: -2px; margin-right: 2px; }
.fd-where { display: block; color: var(--text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fd-now { position: absolute; left: 0; right: 0; height: 2px; background: var(--accent); pointer-events: none; }
.fd-held { position: absolute; z-index: 3; width: calc(var(--cw) - 2px); box-sizing: border-box; padding: 3px; overflow: hidden; border-radius: 4px; background: var(--accent); color: var(--accent-ink); font-size: var(--text-xs); font-weight: 600; pointer-events: none; }
@media (prefers-reduced-motion: reduce) { .fd-allday, .fd-corner i { transition: none; } }
</style>
