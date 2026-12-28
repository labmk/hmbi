<script setup lang="ts">
import Icon from "../components/Icon.vue";
import { ref, onMounted, onUnmounted, computed } from "vue";
import { BASE } from "../base";
import { reminderItems } from "../reminders";
import { WEEK_START, formatDateTime as euDateTime, formatWith } from "../vendor/datetime.js";
import { t, getLocale } from "../i18n";
import { useRoute } from "vue-router";

const route = useRoute();
const view = route.params.view as "calendar" | "timeline" | "school" | "reminders";
const events = ref<any[]>([]);
const tasks = ref<any[]>([]);
const dueReminders = ref<any[]>([]);
const loading = ref(false);

// The week and month walls list occurrences, so a weekly lesson shows on
// every week and not only its first; the timeline lists the event rows.
function eventsUrl(): string {
  if (view === "timeline") return BASE + "/api/events";
  const [from, to] = view === "school" ? [weekStart, weekEnd]
    : [monthStart, new Date(now.getFullYear(), now.getMonth() + 1, 1)];
  const key = (d: Date) => [d.getFullYear(), String(d.getMonth() + 1).padStart(2, "0"),
    String(d.getDate()).padStart(2, "0")].join("-") + "T00:00";
  return `${BASE}/api/occurrences?from=${key(from)}&to=${key(to)}`;
}

async function load() {
  loading.value = true;
  try {
    const [evRes, tkRes, remRes] = await Promise.all([
      fetch(eventsUrl()),
      fetch(BASE + "/api/tasks"),
      fetch(BASE + "/api/reminders/due"),
    ]);
    if (evRes.ok) events.value = (await evRes.json()).map((e: any) =>
      e.event_id ? { ...e, id: e.event_id, dtstart: e.start, dtend: e.end } : e);
    if (tkRes.ok) tasks.value = await tkRes.json();
    if (remRes.ok) dueReminders.value = reminderItems(await remRes.json());
  } finally {
    loading.value = false;
  }
}

const now = new Date();
const weekStart = new Date(now);
weekStart.setDate(now.getDate() - ((now.getDay() - WEEK_START + 7) % 7));
weekStart.setHours(0, 0, 0, 0);
const weekEnd = new Date(weekStart);
weekEnd.setDate(weekStart.getDate() + 7);

const monthStart = new Date(now.getFullYear(), now.getMonth(), 1);
const monthEnd = new Date(now.getFullYear(), now.getMonth() + 1, 0);

function filterByDate(items: any[], dateField: string, start: Date, end: Date) {
  return items.filter(item => {
    if (!item[dateField]) return false;
    const dt = new Date(item[dateField]);
    return dt >= start && dt <= end;
  });
}

const filteredEvents = computed(() => {
  if (view === "timeline") return filterByDate(events.value, "dtstart", new Date(0), new Date(8640000000000000));
  if (view === "school") return filterByDate(events.value, "dtstart", weekStart, weekEnd);
  if (view === "reminders") return [];
  return filterByDate(events.value, "dtstart", monthStart, monthEnd);
});

const filteredTasks = computed(() => {
  if (view === "timeline") return filterByDate(tasks.value, "due_date", new Date(0), new Date(8640000000000000));
  if (view === "school") return filterByDate(tasks.value, "due_date", weekStart, weekEnd);
  if (view === "reminders") return [];
  return filterByDate(tasks.value, "due_date", monthStart, monthEnd);
});

const filteredReminders = computed(() => {
  if (view === "reminders") return dueReminders.value;
  return [];
});


function formatDateTime(str: string) {
  if (!str) return "";
  try {
    const dt = new Date(str);
    return euDateTime(dt, getLocale());
  } catch {
    return str;
  }
}

// The wall is a kiosk screen and was designed dark. Pin the kit's dark theme
// while it is shown and give the previous choice back on the way out, so a
// visit to the wall does not repaint the rest of the app.
let prevTheme: string | undefined;
onMounted(() => {
  prevTheme = document.documentElement.dataset.theme;
  document.documentElement.dataset.theme = "dark";
  load();
});
onUnmounted(() => {
  if (prevTheme === undefined) delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = prevTheme;
});

// Literal keys, never a key built from the view name: those are invisible to
// test_every_used_key_exists, and the key prune dropped these once (hmbi#18).
const TITLES: Record<string, string> = {
  calendar: "wall.title_calendar",
  timeline: "wall.title_timeline",
  school: "wall.title_school",
  reminders: "wall.title_reminders",
};
const viewTitle = computed(() => t(TITLES[view] || "wall.title"));

const formattedDate = computed(() => {
  return formatWith(new Date(), getLocale(), { weekday: "long", year: "numeric", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit" });
});
</script>

<template>
  <div class="wall-view" :class="view">
    <header class="wall-header">
      <h1>{{ viewTitle }}</h1>
      <p class="wall-date">{{ formattedDate }}</p>
    </header>

    <div v-if="loading" class="loading">{{ t("common.loading") }}</div>
    <div v-else class="wall-content">
      <section v-if="view !== 'reminders'" class="card wall-section">
        <h2><Icon name="event" /> {{ t("wall.upcoming_events") }}</h2>
        <div v-if="filteredEvents.length" class="wall-list">
          <div v-for="e in filteredEvents.slice(0, 15)" :key="e.id + '-' + e.dtstart" class="wall-item">
            <span class="wall-item-time">{{ formatDateTime(e.dtstart) }}</span>
            <span class="wall-item-title">{{ e.title }}</span>
          </div>
        </div>
        <div v-else class="wall-empty">{{ t("wall.no_events") }}</div>
      </section>

      <section v-if="view !== 'reminders'" class="card wall-section">
        <h2><Icon name="check" /> {{ t("wall.pending_tasks") }}</h2>
        <div v-if="filteredTasks.length" class="wall-list">
          <div v-for="t in filteredTasks.slice(0, 15)" :key="t.id" class="wall-item">
            <span class="wall-item-time">{{ formatDateTime(t.due_date) }}</span>
            <span class="wall-item-title">{{ t.title }}</span>
          </div>
        </div>
        <div v-else class="wall-empty">{{ t("wall.no_tasks") }}</div>
      </section>

      <section class="card wall-section">
        <h2><Icon name="reminder" /> {{ t("wall.due_reminders") }}</h2>
        <div v-if="filteredReminders.length" class="wall-list">
          <div v-for="r in filteredReminders.slice(0, 15)" :key="r.id" class="wall-item">
            <span class="wall-item-time reminder-dot"></span>
            <span class="wall-item-title">{{ r.message_template || t("wall.reminder") }}</span>
          </div>
        </div>
        <div v-else class="wall-empty">{{ t("wall.no_reminders") }}</div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.wall-view {
  font-family: var(--font-ui);
  background: var(--bg);
  color: var(--text);
  padding: 2rem;
  min-height: 100vh;
}
.wall-header {
  margin-bottom: 2rem;
  text-align: center;
}
.wall-header h1 {
  font-size: 2.5rem;
  margin: 0 0 var(--space-2);
  color: var(--text);
}
.wall-date {
  color: var(--text-faint);
  font-size: var(--text-md);
}
.wall-content {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: var(--space-5);
  max-width: 1200px;
  margin: 0 auto;
}
.wall-section {
  padding: var(--space-5);
}
.wall-section h2 {
  color: var(--text);
  margin: 0 0 var(--space-4);
  font-size: 1.5rem;
}
.wall-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.wall-item {
  display: flex;
  justify-content: space-between;
  padding: var(--space-3);
  border-bottom: 1px solid var(--border);
}
.wall-item:last-child {
  border-bottom: none;
}
.wall-item-time {
  font-weight: 600;
  color: var(--accent-text);
  white-space: nowrap;
  margin-right: var(--space-4);
  font-size: var(--text-md);
}
.wall-item-time.reminder-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--accent);
  margin-right: var(--space-3);
  animation: pulse 2s infinite;
  flex-shrink: 0;
  margin-top: var(--space-1);
}
@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.5; }
}
.wall-item-title {
  font-weight: 500;
  font-size: var(--text-md);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wall-empty {
  color: var(--text-faint);
  text-align: center;
  padding: 2rem;
}
.loading {
  text-align: center;
  padding: 4rem;
  color: var(--text-faint);
}
</style>
