<script setup lang="ts">
// Search, in place (hmkit design/maui.md, P7): one field over events and tasks, the answers in two
// groups. On a phone the field stands on the keyboard and the answers fill the page; on a wide
// window both open under the bar's field.
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import Icon from "./Icon.vue";
import t, { getLocale } from "../i18n";
import { BASE } from "../base";
import { formatDate, formatDateTime } from "../vendor/datetime.js";

const emit = defineEmits<{ close: [] }>();
const router = useRouter();

const query = ref("");
const results = ref<any[] | null>(null);
const failed = ref(false);
const input = ref<HTMLInputElement | null>(null);
let asked = 0;
let timer = 0;

function typed() {
  window.clearTimeout(timer);
  timer = window.setTimeout(search, 180);
}
async function search() {
  const q = query.value.trim(), mine = ++asked;
  failed.value = false;
  if (!q) { results.value = null; return; }
  try {
    const res = await fetch(`${BASE}/api/search?${new URLSearchParams({ q })}`);
    if (!res.ok) throw new Error(String(res.status));
    const rows = await res.json();
    if (mine === asked) results.value = rows;
  } catch {
    if (mine === asked) { results.value = null; failed.value = true; }
  }
}
const groups = computed(() => (results.value ? [
  { key: "event", name: t("search.events"), rows: results.value.filter((r) => r.type === "event") },
  { key: "task", name: t("nav.tasks"), rows: results.value.filter((r) => r.type === "task") },
].filter((g) => g.rows.length) : []));

function open(item: any) {
  emit("close");
  router.push({ name: item.type === "event" ? "event-edit" : "task-edit", params: { id: item.id } });
}
// Segments and not markup: a title is what somebody typed, and building HTML of it was a stored XSS.
function parts(text: string): { text: string; hit: boolean }[] {
  const words = query.value.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).filter(Boolean);
  if (!words.length) return [{ text, hit: false }];
  const all = new RegExp(`(${words.join("|")})`, "gi");
  return text.split(all).filter(Boolean).map((p, i) => ({ text: p, hit: words.some((w) => new RegExp(`^${w}$`, "i").test(p)), i }));
}
function when(item: any): string {
  const at = item.dtstart || item.due_date;
  if (!at) return t("tasks.no_date");
  return item.all_day ? formatDate(at, getLocale()) : formatDateTime(at, getLocale());
}

// The keyboard covers the page and does not shorten it, and Safari slides the page up under it:
// the panel takes exactly the part that is left in sight.
const lift = ref(0), above = ref(0);
function keyboard() {
  const v = window.visualViewport;
  above.value = v ? Math.max(0, v.offsetTop) : 0;
  lift.value = v ? Math.max(0, window.innerHeight - v.height - v.offsetTop) : 0;
}
onMounted(async () => {
  window.visualViewport?.addEventListener("resize", keyboard);
  window.visualViewport?.addEventListener("scroll", keyboard);
  await nextTick();
  input.value?.focus();
});
onBeforeUnmount(() => {
  window.clearTimeout(timer);
  window.visualViewport?.removeEventListener("resize", keyboard);
  window.visualViewport?.removeEventListener("scroll", keyboard);
});
</script>

<template>
  <div class="find" @click.self="emit('close')" @keydown.esc="emit('close')">
    <div class="find-panel" role="dialog" aria-modal="true" :aria-label="t('search.title')" :style="{ '--lift': lift + 'px', '--above': above + 'px' }">
      <form class="find-field" role="search" @submit.prevent="search">
        <Icon name="search" />
        <input ref="input" v-model="query" type="search" enterkeyhint="search" autocomplete="off" :placeholder="t('search.placeholder')" :aria-label="t('search.title')" @input="typed" />
        <button type="button" class="find-close" :aria-label="t('common.close')" :title="t('common.close')" @click="emit('close')"><Icon name="close" /></button>
      </form>
      <div class="find-body" aria-live="polite">
        <p v-if="failed" class="error">{{ t("common.connection_failed") }}</p>
        <p v-else-if="results && !results.length" class="muted">{{ t("search.no_results") }} <strong>{{ query }}</strong></p>
        <section v-for="g in groups" :key="g.key">
          <h2>{{ g.name }}</h2>
          <button v-for="r in g.rows" :key="r.id" type="button" class="find-row" :class="r.type" @click="open(r)">
            <span class="find-title"><template v-for="(p, i) in parts(r.title)" :key="i"><mark v-if="p.hit">{{ p.text }}</mark><template v-else>{{ p.text }}</template></template></span>
            <small>{{ [when(r), r.location].filter(Boolean).join(", ") }}</small>
          </button>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.find { position: fixed; inset: 0; z-index: 90; }
.find-panel { position: absolute; display: flex; flex-direction: column; background: var(--bg-raised); }
.find-field { flex: none; display: flex; align-items: center; gap: var(--space-2); height: 50px; box-sizing: border-box; padding: 0 3px 0 var(--space-3); border: 1px solid var(--border-strong); border-radius: 25px; background: var(--bg-raised); }
.find-field input[type="search"]:not([hidden]):not([disabled]) { flex: 1; min-width: 0; height: 100%; min-height: 0; padding: 0; border: 0; background: none; -webkit-appearance: none; appearance: none; }
.find-field input::-webkit-search-cancel-button { display: none; }
.find-field:focus-within { border-color: var(--accent); }
.find-close { width: 44px; min-height: 44px; padding: 0; border: 0; border-radius: 22px; background: none; }
.find-body { overflow-y: auto; }
.find-body h2 { margin: var(--space-4) 0 var(--space-2); font-size: var(--text-md); font-weight: 600; }
.find-row { width: 100%; min-height: 52px; display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 1px; padding: var(--space-1) var(--space-3); border: 0; border-left: 3px solid var(--accent); border-radius: 0; background: none; text-align: left; font-weight: 400; }
.find-row + .find-row { margin-top: var(--space-1); }
.find-row.task { border-color: var(--success); }
.find-row:hover { background: var(--bg-hover); }
.find-title { max-width: 100%; overflow-wrap: anywhere; font-weight: 600; }
.find-title mark { background: var(--accent-quiet); color: inherit; border-radius: 2px; }
.find-row small { color: var(--text-muted); font-size: var(--text-sm); }
@media (min-width: 600px) {
  .find-panel { top: calc(8px + var(--safe-t)); right: 14px; width: min(480px, calc(100vw - 28px)); max-height: 80vh; padding: var(--space-3); border: 1px solid var(--border); border-radius: var(--radius-lg); box-shadow: var(--shadow-2); }
}
@media (max-width: 599px) {
  .find-panel { inset: max(calc(61px + var(--safe-t)), var(--above)) 0 0; flex-direction: column-reverse; background: var(--bg); }
  .find-field { margin: var(--space-2) calc(14px + var(--safe-r)) calc(max(var(--lift), var(--safe-b)) + 14px) calc(14px + var(--safe-l)); }
  .find-body { flex: 1; padding: 0 var(--space-4); }
}
</style>
