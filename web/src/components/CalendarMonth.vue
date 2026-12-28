<script setup lang="ts">
// A Monday-first month, HMobile's. With items: titles as bands across the days they last, as many
// rows as fit and "+n" beside the date for the rest; an item opens itself, a date opens its day,
// and a held date starts an event. Without (the year): the dates alone, a day with something on
// it bold and underlined, so it survives without colour.
import { computed, onBeforeUnmount, ref } from "vue";
import { arrange, hhmm, monthWeeks, when, WEEKDAYS, type Item, type Lang } from "../calendar";

const props = defineProps<{
  date: Date; now: Date; lang: Lang; selected: string; items?: Item[]; rows?: number;
  busy?: Set<string>; reminders?: Set<string>;
}>();
const emit = defineEmits<{
  (e: "day", date: Date): void; (e: "open", item: Item): void; (e: "create", date: Date): void;
}>();

const weeks = computed(() => monthWeeks(props.date, props.now, props.lang)
  .map((days) => arrange(days, props.items ?? [], props.rows ?? 0)));

// Held long enough, the date is marked and its release starts the event: a form opened under the
// finger would take the release as a tap of its own.
const HOLD = 400;
const held = ref("");
let timer = 0;
let from = { x: 0, y: 0 };
let done = false;
function down(e: PointerEvent, key: string) {
  drop();
  done = false;
  if (e.button !== 0) return;
  from = { x: e.clientX, y: e.clientY };
  timer = window.setTimeout(() => { held.value = key; navigator.vibrate?.(10); }, HOLD);
}
function move(e: PointerEvent) { if (Math.hypot(e.clientX - from.x, e.clientY - from.y) > 8) drop(); }
function up(date: Date) {
  done = !!held.value;
  drop();
  if (done) emit("create", date);
}
function released(e: TouchEvent) { if (done) e.preventDefault(); }
function drop() { window.clearTimeout(timer); held.value = ""; }
function pick(date: Date) { if (!done) emit("day", date); done = false; }
onBeforeUnmount(drop);
</script>

<template>
  <div class="mo" :class="{ full: items }">
    <div class="mo-week mo-names">
      <span v-for="w in WEEKDAYS[lang]" :key="w">{{ w }}</span>
    </div>
    <div v-for="(week, r) in weeks" :key="r" class="mo-row">
      <div class="mo-week">
        <template v-for="(d, c) in week.days" :key="c">
          <span v-if="!d"></span>
          <button
            v-else type="button" class="mo-day" :class="{ held: held === d.key }" :aria-label="d.label" :aria-current="d.today ? 'date' : undefined"
            @pointerdown="down($event, d.key)" @pointermove="move" @pointerup="up(d.date)" @pointercancel="drop" @pointerleave="drop"
            @touchend="released" @contextmenu.prevent @click="pick(d.date)"
          >
            <span class="mo-num" :class="{ today: d.today, picked: d.key === selected, busy: busy?.has(d.key) }">{{ d.date.getDate() }}</span>
            <span v-if="week.hidden[c]" class="mo-more">+{{ week.hidden[c] }}</span>
            <i v-if="reminders?.has(d.key)" class="mo-dot"></i>
          </button>
        </template>
      </div>
      <div v-for="(row, i) in week.rows" :key="i" class="mo-week mo-bands">
        <button
          v-for="b in row" :key="b.item.id" type="button" class="mo-band"
          :class="[b.item.kind, { filled: b.item.allDay || b.item.first !== b.item.last }]"
          :style="{ gridArea: `1 / ${b.col + 1} / 2 / span ${b.span}` }"
          :aria-label="[b.item.title, when(b.item)].filter(Boolean).join(', ')" :title="b.item.title" @click="emit('open', b.item)"
        >
          <span v-if="!b.item.allDay && b.item.first === b.item.last && b.item.start" class="mo-time">{{ hhmm(b.item.start) }}</span>
          <span class="mo-title">{{ b.item.title }}</span>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mo { background: var(--bg-raised); }
.mo-week { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); }
.mo-names span { padding-bottom: var(--space-1); text-align: center; font-size: var(--text-xs); font-weight: 600; text-transform: uppercase; color: var(--text-muted); }
.full .mo-row { border-top: 1px solid var(--border); padding-bottom: 2px; }
.mo-day { position: relative; min-width: 0; min-height: 44px; margin: 0; padding: 2px 0 0; display: flex; flex-direction: column; align-items: center; justify-content: flex-start; gap: 0; background: none; border: 0; border-radius: 0; color: var(--text); font: inherit; cursor: pointer; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
.mo-day:hover { background: var(--bg-hover); }
.mo-day.held { background: var(--accent-quiet); }
.mo-num { min-width: 28px; padding: 2px 4px; border: 1px solid transparent; border-radius: 999px; font-size: var(--text-md); font-weight: 500; line-height: 1.3; font-variant-numeric: tabular-nums; }
.mo-num.today, .mo-num.picked { font-weight: 700; color: var(--accent-text); }
.mo-num.picked { background: var(--accent-quiet); }
.mo-num.today { border-color: var(--accent-text); }
.mo-num.busy { font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.mo-more { font-size: 11px; line-height: 1.1; color: var(--text-muted); }
.mo-dot { position: absolute; right: 4px; top: 6px; width: 7px; height: 7px; border-radius: 50%; background: var(--danger); }
.mo-band { min-width: 0; min-height: 26px; margin: 1px; padding: 2px 4px; display: flex; gap: var(--space-1); justify-content: flex-start; align-items: baseline; overflow: hidden; background: var(--bg-sunken); border: 0; border-radius: 4px; color: var(--text); font-size: var(--text-xs); line-height: 1.3; text-align: left; cursor: pointer; }
.mo-band.filled { background: var(--accent-quiet); }
.mo-band.task { box-shadow: inset 2px 0 var(--success); }
.mo-band:hover { filter: brightness(.96); }
.mo-time { flex: none; color: var(--text-muted); }
.mo-title { min-width: 0; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
/* A narrow column stacks the time over the title, and a band is a finger tall. */
@media (max-width: 640px) {
  .mo-band { min-height: 42px; flex-direction: column; justify-content: center; align-items: stretch; gap: 0; padding: 2px 3px; }
}
</style>
