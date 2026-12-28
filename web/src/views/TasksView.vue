<script setup lang="ts">
// Tasks, a section of its own: open ones by when they are due, the ones without a date as well,
// which the calendar cannot show. The circle settles a task; Done holds them, latest first.
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import Icon from "../components/Icon.vue";
import t, { getLocale } from "../i18n";
import { BASE } from "../base";
import { addDays, dayKey, hhmm, midnight, weekday } from "../calendar";
import { formatWith } from "../vendor/datetime.js";
import { kept, type Task } from "../tasks";
import { tucked, useBars } from "../bars";

const router = useRouter();
const failed = ref(false);
const busy = ref<number | null>(null);
const rows = computed(() => (kept.done ? kept.closed : kept.open));

async function load() {
  const done = kept.done;
  try {
    const res = await fetch(`${BASE}/api/tasks${done ? "?completed=true" : ""}`);
    if (!res.ok) throw new Error(String(res.status));
    const list = await res.json();
    if (done) kept.closed = list; else kept.open = list;
    failed.value = false;
  } catch { failed.value = true; }
}
onMounted(load);
watch(() => kept.done, load);

async function toggle(task: Task) {
  busy.value = task.id;
  try {
    const res = await fetch(`${BASE}/api/tasks/${task.id}/toggle`, { method: "POST" });
    if (!res.ok) throw new Error(String(res.status));
    const now = await res.json();
    // One that repeats is not finished: it stays, due at its next date.
    if (!task.completed && !now.completed) return void await load();
    const drop = (list: Task[] | null) => list?.filter((x) => x.id !== task.id) ?? null;
    if (kept.done) kept.closed = drop(kept.closed); else kept.open = drop(kept.open);
    failed.value = false;
  } catch { failed.value = true; } finally { busy.value = null; }
}

const groups = computed(() => {
  const list = rows.value ?? [];
  const byName = [...list].sort((a, b) => a.title.localeCompare(b.title));
  if (kept.done) return [{ key: "done", name: "", rows: list }];
  if (kept.byName) return [{ key: "name", name: "", rows: byName }];
  const today = midnight(new Date());
  const tomorrow = addDays(today, 1), next = addDays(today, 7 - weekday(today));
  const at = (x: Task) => new Date(x.due_date as string);
  const dated = list.filter((x) => x.due_date).sort((a, b) => at(a).getTime() - at(b).getTime());
  return [
    { key: "late", name: t("tasks.overdue"), rows: dated.filter((x) => at(x) < today) },
    { key: "today", name: t("calendar.today"), rows: dated.filter((x) => at(x) >= today && at(x) < tomorrow) },
    { key: "week", name: t("tasks.this_week"), rows: dated.filter((x) => at(x) >= tomorrow && at(x) < next) },
    { key: "later", name: t("tasks.later"), rows: dated.filter((x) => at(x) >= tomorrow && at(x) >= next) },
    { key: "none", name: t("tasks.no_date"), rows: byName.filter((x) => !x.due_date) },
  ].filter((g) => g.rows.length);
});
function due(task: Task): string {
  if (!task.due_date) return "";
  const d = new Date(task.due_date);
  const time = hhmm(d) === "00:00" ? "" : hhmm(d);
  if (dayKey(d) === dayKey(new Date())) return time;
  return [formatWith(d, getLocale(), { weekday: "short", day: "numeric", month: "long" }), time].filter(Boolean).join(", ");
}

const add = () => { void router.push({ name: "task-create" }); };
useBars(() => ({
  context: rows.value ? t(kept.done ? "tasks.n_done" : "tasks.n_open", { count: rows.value.length }) : "",
  options: [
    { key: "open", label: t("tasks.show_open"), on: !kept.done, act: () => { kept.done = false; } },
    { key: "done", label: t("tasks.show_done"), on: kept.done, act: () => { kept.done = true; } },
    ...(kept.done ? [] : [null,
      { key: "date", label: t("tasks.by_date"), on: !kept.byName, act: () => { kept.byName = false; } },
      { key: "name", label: t("tasks.by_name"), on: kept.byName, act: () => { kept.byName = true; } }]),
  ],
  add: { label: t("calendar.new_task"), act: add },
}));
tucked.value = false;
</script>

<template>
  <div class="view">
    <p v-if="failed" class="error" role="alert">{{ t("common.connection_failed") }} <button type="button" class="btn" @click="load">{{ t("common.retry") }}</button></p>
    <div v-if="!rows && !failed" class="wait" aria-hidden="true"><i v-for="n in 5" :key="n"></i></div>
    <div v-else-if="rows && !rows.length" class="empty">
      <p>{{ t(kept.done ? "tasks.empty_done" : "tasks.empty") }}</p>
      <button v-if="!kept.done" type="button" class="btn-primary" @click="add">{{ t("calendar.new_task") }}</button>
    </div>
    <section v-for="g in groups" :key="g.key">
      <h2 v-if="g.name">{{ g.name }}</h2>
      <ul>
        <li v-for="x in g.rows" :key="x.id">
          <button type="button" class="tick" :class="{ on: x.completed }" :disabled="busy === x.id" role="checkbox" :aria-checked="x.completed"
                  :aria-label="t(x.completed ? 'tasks.reopen' : 'tasks.complete', { title: x.title })" @click="toggle(x)"><i><Icon v-if="x.completed" name="check" :size="16" /></i></button>
          <button type="button" class="task" @click="router.push({ name: 'task-edit', params: { id: x.id } })">
            <span>{{ x.title }}</span><small v-if="due(x)">{{ due(x) }}</small>
          </button>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.view { max-width: 760px; padding: var(--space-4) 0; }
h2 { margin: var(--space-5) 0 var(--space-2); font-size: var(--text-lg); font-weight: 600; }
section:first-of-type h2 { margin-top: 0; }
ul { list-style: none; margin: 0; padding: 0; background: var(--bg-raised); border: 1px solid var(--border); border-radius: var(--radius-lg); overflow: hidden; }
li { display: flex; align-items: stretch; }
li + li { border-top: 1px solid var(--border); }
.tick { flex: none; width: 52px; min-height: 52px; padding: 0; border: 0; border-radius: 0; background: none; }
.tick i { box-sizing: border-box; width: 24px; height: 24px; display: inline-flex; align-items: center; justify-content: center; border: 2px solid var(--text-faint); border-radius: 50%; }
.tick.on i { border-color: var(--success); color: var(--success); }
.task { flex: 1; min-width: 0; min-height: 52px; display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 1px; padding: var(--space-2) var(--space-3) var(--space-2) 0; border: 0; border-radius: 0; background: none; text-align: left; font-weight: 500; }
.task span { overflow-wrap: anywhere; }
.task small { color: var(--text-muted); font-size: var(--text-sm); font-weight: 400; }
.empty { padding: 20vh 0 0; text-align: center; color: var(--text-muted); }
.wait i { display: block; height: 52px; margin-bottom: var(--space-2); border-radius: var(--radius); background: var(--bg-sunken); }
</style>
