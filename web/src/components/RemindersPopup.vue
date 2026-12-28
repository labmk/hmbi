<script setup lang="ts">
import { formatDateTime as euDateTime } from "../vendor/datetime.js";
import Icon from "./Icon.vue";
import ConfirmDelete from "./ConfirmDelete.vue";
import { BASE } from "../base";
import { ref, computed, onMounted } from "vue";
import t, { getLocale } from "../i18n";

const emit = defineEmits<{ close: [] }>();

const tabs = ["Direct", "Rules"];
const activeTab = ref(tabs[0]);
const loading = ref(false);
const reminders = ref<any[]>([]);
const rules = ref<any[]>([]);
const dueReminders = ref<any[]>([]);
const showCreateReminder = ref(false);
const showCreateRule = ref(false);
const editingReminder = ref<any | null>(null);
const editingRule = ref<any | null>(null);

const reminderForm = ref({
  event_id: null as number | null,
  task_id: null as number | null,
  offset: "-P1D",
  channel: "in_view",
  message_template: "",
});

const ruleForm = ref({
  name: "",
  match_criteria: { title_contains: "", type: "both" },
  offset: "-P1D",
  channel: "telegram",
  message_template: "",
  evaluation_rrule: "FREQ=DAILY",
});

const events = ref<any[]>([]);
const tasks = ref<any[]>([]);
// Labels are built on each render so a language change applies at once.
// "email" is not offered: nothing sends mail since 1.1.0 and the server
// refuses the channel, so the option could only ever produce an error.
const channels = computed(() => [
  { value: "telegram", label: "Telegram" },
  { value: "in_view", label: t("reminders.ch_in_view") },
]);
const offsets = computed(() => [
  { value: "-PT30M", label: t("reminders.off_30m") },
  { value: "-PT1H", label: t("reminders.off_1h") },
  { value: "-PT2H", label: t("reminders.off_2h") },
  { value: "-P1D", label: t("reminders.off_1d") },
  { value: "-P2D", label: t("reminders.off_2d") },
  { value: "-P7D", label: t("reminders.off_1w") },
]);
const frequencies = computed(() => [
  { value: "FREQ=DAILY", label: t("reminders.freq_daily") },
  { value: "FREQ=WEEKLY", label: t("reminders.freq_weekly") },
  { value: "FREQ=MONTHLY", label: t("reminders.freq_monthly") },
]);

async function load() {
  await Promise.all([loadDue(), loadReminders(), loadRules(), loadEventsTasks()]);
}
async function loadDue() {
  try {
    const res = await fetch(BASE + "/api/reminders/due");
    if (res.ok) dueReminders.value = await res.json();
  } catch {}
}
async function loadReminders() {
  try {
    const res = await fetch(BASE + "/api/reminders");
    if (res.ok) reminders.value = await res.json();
  } catch {}
}
async function loadRules() {
  try {
    const res = await fetch(BASE + "/api/reminder-rules");
    if (res.ok) rules.value = await res.json();
  } catch {}
}
async function loadEventsTasks() {
  try {
    const [evRes, tkRes] = await Promise.all([
      fetch(BASE + "/api/events"),
      fetch(BASE + "/api/tasks"),
    ]);
    if (evRes.ok) events.value = await evRes.json();
    if (tkRes.ok) tasks.value = await tkRes.json();
  } catch {}
}

function openCreateReminder() {
  reminderForm.value = { event_id: null, task_id: null, offset: "-P1D", channel: "in_view", message_template: "" };
  editingReminder.value = null;
  showCreateReminder.value = true;
}
function openCreateRule() {
  ruleForm.value = { name: "", match_criteria: { title_contains: "", type: "both" }, offset: "-P1D", channel: "telegram", message_template: "", evaluation_rrule: "FREQ=DAILY" };
  editingRule.value = null;
  showCreateRule.value = true;
}
function editReminder(rem: any) {
  editingReminder.value = rem;
  reminderForm.value = { ...rem };
  showCreateReminder.value = true;
}
function editRule(rule: any) {
  editingRule.value = rule;
  ruleForm.value = { ...rule };
  showCreateRule.value = true;
}
function closeModals() {
  showCreateReminder.value = false;
  showCreateRule.value = false;
  editingReminder.value = null;
  editingRule.value = null;
}

async function submitReminder() {
  if (!reminderForm.value.event_id && !reminderForm.value.task_id) {
    alert("Select an event or task");
    return;
  }
  loading.value = true;
  try {
    const url = editingReminder.value ? `${BASE}/api/reminders/${editingReminder.value.id}` : BASE + "/api/reminders";
    const method = editingReminder.value ? "PATCH" : "POST";
    const res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reminderForm.value),
    });
    if (res.ok) {
      closeModals();
      await Promise.all([loadReminders(), loadDue()]);
    } else {
      alert(t("events.save_failed"));
    }
  } catch {
    alert(t("common.connection_failed"));
  } finally {
    loading.value = false;
  }
}

async function submitRule() {
  if (!ruleForm.value.name.trim()) {
    alert("Rule name required");
    return;
  }
  loading.value = true;
  try {
    const url = editingRule.value ? `${BASE}/api/reminder-rules/${editingRule.value.id}` : BASE + "/api/reminder-rules";
    const method = editingRule.value ? "PATCH" : "POST";
    const res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ruleForm.value),
    });
    if (res.ok) {
      closeModals();
      await loadRules();
    } else {
      alert(t("events.save_failed"));
    }
  } catch {
    alert(t("common.connection_failed"));
  } finally {
    loading.value = false;
  }
}

async function deleteReminder(id: number) {
  try {
    const res = await fetch(`${BASE}/api/reminders/${id}`, { method: "DELETE" });
    if (res.ok) await Promise.all([loadReminders(), loadDue()]);
  } catch {}
}
async function deleteRule(id: number) {
  try {
    const res = await fetch(`${BASE}/api/reminder-rules/${id}`, { method: "DELETE" });
    if (res.ok) await loadRules();
  } catch {}
}
async function toggleRule(rule: any) {
  try {
    await fetch(`${BASE}/api/reminder-rules/${rule.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !rule.enabled }),
    });
    await loadRules();
  } catch {}
}

function formatTime(str: string) {
  if (!str) return "";
  try {
    return euDateTime(str, getLocale());
  } catch {
    return str;
  }
}

onMounted(load);
</script>

<template>
  <div class="popup-overlay" @click.self="emit('close')">
    <div class="popup-panel" role="dialog" :aria-label="t('reminders.title')">
      <div class="popup-header">
        <h2>{{ t("reminders.title") }}</h2>
        <button class="popup-close" @click="emit('close')" :aria-label="t('common.close')" :title="t('common.close')"><Icon name="close" /></button>
      </div>

      <div class="popup-body">
        <div v-if="dueReminders.length" class="due-banner">
          <h3><Icon name="warning" :size="18" /> {{ t("reminders.due_soon") }}</h3>
          <ul>
            <li v-for="d in dueReminders" :key="d.id">
              <strong>{{ d.title || d.name }}</strong> — {{ d.message }} ({{ formatTime(d.trigger_at) }})
            </li>
          </ul>
        </div>

        <nav class="reminder-tabs">
          <button :class="{ active: activeTab === 'Direct' }" @click="activeTab = 'Direct'">{{ t("reminders.direct") }}</button>
          <button :class="{ active: activeTab === 'Rules' }" @click="activeTab = 'Rules'">{{ t("reminders.rules") }}</button>
        </nav>

        <div v-if="activeTab === 'Direct'">
          <button @click="openCreateReminder" class="btn-primary btn-full">{{ t("reminders.new_reminder") }}</button>
          <div v-if="reminders.length === 0" class="state-msg muted">{{ t("reminders.empty_direct") }}</div>
          <div v-else class="item-list">
            <div v-for="r in reminders" :key="r.id" class="item-row">
              <div class="item-info">
                <span v-if="r.event_id">Event #{{ r.event_id }}</span>
                <span v-else-if="r.task_id">Task #{{ r.task_id }}</span>
                <span class="badge">{{ r.channel }}</span>
              </div>
              <div class="item-actions">
                <button @click="editReminder(r)" class="btn">{{ t("common.edit") }}</button>
                <ConfirmDelete :question="t('reminders.delete_confirm')" @confirm="deleteReminder(r.id)" />
              </div>
            </div>
          </div>
        </div>

        <div v-else-if="activeTab === 'Rules'">
          <button @click="openCreateRule" class="btn-primary btn-full">{{ t("reminders.new_rule") }}</button>
          <div v-if="rules.length === 0" class="state-msg muted">{{ t("reminders.empty_rules") }}</div>
          <div v-else class="item-list">
            <div v-for="rule in rules" :key="rule.id" class="item-row">
              <div class="item-info">
                <strong>{{ rule.name }}</strong>
                <span class="badge" :class="rule.enabled ? 'enabled' : 'disabled'">{{ rule.enabled ? t("reminders.enabled") : t("reminders.disabled") }}</span>
              </div>
              <div class="item-actions">
                <button @click="toggleRule(rule)" class="btn">{{ rule.enabled ? t("reminders.disable") : t("reminders.enable") }}</button>
                <button @click="editRule(rule)" class="btn">{{ t("common.edit") }}</button>
                <ConfirmDelete :question="t('reminders.delete_rule_confirm')" @confirm="deleteRule(rule.id)" />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div v-if="showCreateReminder" class="modal-overlay" @click.self="closeModals">
    <div class="modal">
      <h2>{{ editingReminder ? t("common.edit") : t("reminders.new_reminder") }}</h2>
      <form @submit.prevent="submitReminder">
        <div class="form-row">
          <div class="form-group">
            <label>{{ t("reminders.event") }}</label>
            <select v-model="reminderForm.event_id">
              <option :value="null">--</option>
              <option v-for="e in events" :key="e.id" :value="e.id">{{ e.title }}</option>
            </select>
          </div>
          <div class="form-group">
            <label>{{ t("reminders.task") }}</label>
            <select v-model="reminderForm.task_id">
              <option :value="null">--</option>
              <option v-for="tsk in tasks" :key="tsk.id" :value="tsk.id">{{ tsk.title }}</option>
            </select>
          </div>
        </div>
        <div class="form-group">
          <label>{{ t("reminders.offset") }}</label>
          <select v-model="reminderForm.offset">
            <option v-for="o in offsets" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
        </div>
        <div class="form-group">
          <label>{{ t("reminders.channel") }}</label>
          <select v-model="reminderForm.channel">
            <option v-for="c in channels" :key="c.value" :value="c.value">{{ c.label }}</option>
          </select>
        </div>
        <div class="form-group">
          <label>{{ t("reminders.message") }}</label>
          <input v-model="reminderForm.message_template" type="text" />
        </div>
        <div class="modal-actions">
          <button type="button" @click="closeModals" class="btn">{{ t("common.cancel") }}</button>
          <button type="submit" :disabled="loading" class="btn-primary">{{ t("common.save") }}</button>
        </div>
      </form>
    </div>
  </div>

  <div v-if="showCreateRule" class="modal-overlay" @click.self="closeModals">
    <div class="modal" style="max-width: 560px;">
      <h2>{{ editingRule ? t("common.edit") : t("reminders.new_rule") }}</h2>
      <form @submit.prevent="submitRule">
        <div class="form-group">
          <label>{{ t("reminders.rule_name") }}</label>
          <input v-model="ruleForm.name" type="text" required />
        </div>
        <div class="form-row">
          <div class="form-group">
            <label>{{ t("reminders.title_contains") }}</label>
            <input v-model="ruleForm.match_criteria.title_contains" type="text" />
          </div>
          <div class="form-group">
            <label>{{ t("reminders.type") }}</label>
            <select v-model="ruleForm.match_criteria.type">
              <option value="both">{{ t("reminders.both") }}</option>
              <option value="event">{{ t("reminders.event") }}</option>
              <option value="task">{{ t("reminders.task") }}</option>
            </select>
          </div>
        </div>
        <div class="form-row">
          <div class="form-group">
            <label>{{ t("reminders.offset") }}</label>
            <select v-model="ruleForm.offset">
              <option v-for="o in offsets" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </div>
          <div class="form-group">
            <label>{{ t("reminders.channel") }}</label>
            <select v-model="ruleForm.channel">
              <option v-for="c in channels" :key="c.value" :value="c.value">{{ c.label }}</option>
            </select>
          </div>
        </div>
        <div class="form-group">
          <label>{{ t("reminders.evaluation") }}</label>
          <select v-model="ruleForm.evaluation_rrule">
            <option v-for="f in frequencies" :key="f.value" :value="f.value">{{ f.label }}</option>
          </select>
        </div>
        <div class="modal-actions">
          <button type="button" @click="closeModals" class="btn">{{ t("common.cancel") }}</button>
          <button type="submit" :disabled="loading" class="btn-primary">{{ t("common.save") }}</button>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.popup-overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.4); z-index: 300; display: flex; align-items: flex-start; justify-content: center; padding: 4rem var(--space-4) var(--space-4); }
.popup-panel { background: var(--bg-raised); border: 1px solid var(--border); border-radius: var(--radius-lg); width: 100%; max-width: 560px; max-height: 80vh; display: flex; flex-direction: column; box-shadow: 0 12px 32px rgba(0,0,0,0.35); animation: popup-in 0.15s ease; }
@keyframes popup-in { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: translateY(0); } }
.popup-header { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4); border-bottom: 1px solid var(--border); }
.popup-header h2 { margin: 0; font-size: var(--text-md); }
.popup-close { background: none; border: none; color: var(--text-faint); font-size: var(--text-md); cursor: pointer; padding: var(--space-2); border-radius: var(--radius); line-height: 1; }
.popup-close:hover { color: var(--text); background: var(--bg-hover); }
.popup-body { overflow-y: auto; padding: var(--space-4); }
.due-banner { background: var(--warning-bg); border: 1px solid var(--warning); border-radius: var(--radius-lg); padding: var(--space-3); margin-bottom: var(--space-4); }
.due-banner h3 { margin: 0 0 var(--space-2); font-size: var(--text-sm); color: var(--warning); }
.due-banner ul { margin: 0; padding-left: var(--space-4); font-size: var(--text-sm); }
.reminder-tabs { display: flex; gap: var(--space-1); margin-bottom: var(--space-3); border-bottom: 1px solid var(--border); padding-bottom: var(--space-1); }
.reminder-tabs button { padding: var(--space-2) var(--space-3); border: none; background: transparent; color: var(--text-faint); font-size: var(--text-sm); font-weight: 500; cursor: pointer; border-radius: var(--radius) var(--radius) 0 0; }
.reminder-tabs button.active { color: var(--accent-text); border-bottom: 2px solid var(--accent); }
.state-msg { padding: var(--space-5); text-align: center; color: var(--text-faint); }
.item-list { display: flex; flex-direction: column; gap: var(--space-2); margin-top: var(--space-3); }
.item-row { display: flex; justify-content: space-between; align-items: center; padding: var(--space-2) var(--space-2); background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius); gap: var(--space-2); flex-wrap: wrap; }
.item-info { display: flex; align-items: center; gap: var(--space-2); font-size: var(--text-sm); }
.item-actions { display: flex; gap: var(--space-1); }
.badge { padding: 0.1rem var(--space-2); border-radius: 9999px; font-size: var(--text-xs); font-weight: 600; background: var(--text-faint); color: var(--text); }
.badge.enabled { background: var(--success-bg); color: var(--success); }
.badge.disabled { background: var(--text-faint); color: var(--text); }
.modal-overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.5); display: flex; align-items: center; justify-content: center; z-index: 400; padding: var(--space-4); }
.modal { background: var(--bg-raised); border: 1px solid var(--border); border-radius: var(--radius-lg); padding: var(--space-5); width: 100%; max-width: 480px; max-height: 90vh; overflow-y: auto; }
.modal h2 { margin: 0 0 var(--space-4); font-size: var(--text-md); }
.form-group { display: flex; flex-direction: column; gap: var(--space-1); margin-bottom: var(--space-3); }
.form-group label { font-size: var(--text-sm); font-weight: 500; }
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-3); }
input, select { padding: var(--space-2) var(--space-3); border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); color: var(--text); font-size: var(--text-md); }
.modal-actions { display: flex; justify-content: flex-end; gap: var(--space-2); margin-top: var(--space-4); }
@media (max-width: 480px) { .form-row { grid-template-columns: 1fr; } }
</style>
