<script setup lang="ts">
// One period on screen, the next one a swipe away, as HMobile's calendar moves: a sideways drag
// carries the neighbour in beside the current page, a pinch changes the scale by one view. The
// browser keeps vertical scrolling (touch-action), so a drag is this component's only when it is
// sideways. With reduced motion, or in a view that does not slide, the same drag only steps.
import { computed, onBeforeUnmount, ref } from "vue";

const props = defineProps<{ pages: { prev: string; current: string; next: string }; slides: boolean; blocked: boolean }>();
const emit = defineEmits<{ (e: "step", dir: 1 | -1): void; (e: "zoom", dir: 1 | -1): void }>();

const EDGE = 24;      // the browser's own back swipe starts here
const COMMIT = 55;    // px a drag travels to turn the page
const SETTLE = 220;   // ms

const root = ref<HTMLElement | null>(null);
const offset = ref(0);
const dir = ref<1 | -1 | 0>(0);
const settling = ref(false);
const pointers = new Map<number, { x: number; y: number }>();
let start: { id: number; x: number; y: number } | null = null;
let swiping = false;
let pinch = 0;
let timer = 0;

const still = window.matchMedia("(prefers-reduced-motion: reduce)");
const shown = computed(() => {
  const out = [{ key: props.pages.current, at: 0 as 0 | 1 | -1 }];
  if (dir.value) out.push({ key: dir.value > 0 ? props.pages.next : props.pages.prev, at: dir.value });
  return out;
});

function spread(): number {
  const [a, b] = [...pointers.values()];
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function down(e: PointerEvent) {
  if (e.pointerType === "mouse" || settling.value) return;
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (pointers.size === 2) { back(); pinch = spread(); start = null; return; }
  start = pointers.size === 1 && e.clientX > EDGE ? { id: e.pointerId, x: e.clientX, y: e.clientY } : null;
}

function move(e: PointerEvent) {
  if (!pointers.has(e.pointerId)) return;
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (!start || start.id !== e.pointerId || props.blocked) return;
  const dx = e.clientX - start.x, dy = e.clientY - start.y;
  if (!swiping) {
    if (Math.abs(dx) < 10 || Math.abs(dx) < 1.5 * Math.abs(dy)) return;
    swiping = true;
    root.value?.setPointerCapture(e.pointerId);
  }
  if (!props.slides || still.matches) return;
  dir.value = dx < 0 ? 1 : -1;
  offset.value = dx;
}

function up(e: PointerEvent) {
  const pinched = pointers.size === 2 && pinch ? spread() / pinch : 0;
  pointers.delete(e.pointerId);
  if (pinched) {
    pinch = 0;
    if (pinched > 1.25) emit("zoom", -1);
    else if (pinched < 0.8) emit("zoom", 1);
    return;
  }
  if (!swiping || !start) { start = null; return; }
  const dx = e.clientX - start.x, to = dx < 0 ? 1 : -1;
  const turns = Math.abs(dx) >= COMMIT;
  swiping = false;
  start = null;
  if (!dir.value) { if (turns) emit("step", to); return; }
  settling.value = true;
  offset.value = turns ? -to * (root.value?.clientWidth ?? 0) : 0;
  timer = window.setTimeout(() => { if (turns) emit("step", to); rest(); }, SETTLE);
}

function rest() { settling.value = false; offset.value = 0; dir.value = 0; }
function back() { swiping = false; start = null; if (!settling.value) rest(); }
function cancel(e: PointerEvent) { pointers.delete(e.pointerId); pinch = 0; back(); }

onBeforeUnmount(() => window.clearTimeout(timer));
</script>

<template>
  <div ref="root" class="pager" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel">
    <div
      v-for="p in shown" :key="p.key" class="pager-page" :class="{ beside: p.at, settling }"
      :inert="p.at !== 0"
      :style="dir ? { transform: `translateX(calc(${p.at * 100}% + ${offset}px))` } : undefined"
    >
      <slot :at="p.at" :active="p.at === 0" />
    </div>
  </div>
</template>

<style scoped>
.pager { position: relative; overflow: hidden; }
.pager, .pager :deep(*) { touch-action: pan-y; }
.pager-page { height: 100%; }
.pager-page.beside { position: absolute; inset: 0; }
.pager-page.settling { transition: transform .22s ease-out; }
</style>
