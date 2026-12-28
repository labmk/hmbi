<script setup lang="ts">
import { ref, onMounted } from "vue";
import { backTarget } from "../place";
import { BASE } from "../base";
import { readDays, showDays } from "../days";
import { useRouter, useRoute } from "vue-router";
import t from "../i18n";
import ConfirmDelete from "../components/ConfirmDelete.vue";
import RepeatPicker from "../components/RepeatPicker.vue";
import EuropeanDateTime from "../components/EuropeanDateTime.vue";

const router = useRouter();
const route = useRoute();

const form = ref({
  title: "",
  description: "",
  due_date: "",
  rrule: "",
  exdates: "",
});

const loading = ref(false);
const error = ref("");
const success = ref(false);
const editing = ref(false);
let taskId: number | null = null;

async function load() {
  const id = route.params.id;
  if (!id) return;

  editing.value = true;
  taskId = parseInt(id as string);

  try {
    const res = await fetch(`${BASE}/api/tasks`);
    if (res.ok) {
      const tasks = await res.json();
      const task = tasks.find((t: any) => t.id === taskId);
      if (task) {
        form.value = {
          title: task.title || "",
          description: task.description || "",
          // The wall clock, not the instant: the write reads a naive value as local time,
          // so prefilling the UTC field moved an untouched time by the zone's offset (hmbi#124).
          due_date: task.due_local ? task.due_local.slice(0, 16) : "",
          rrule: task.rrule || "",
          exdates: showDays(task.skipped),
        };
      }
    }
  } catch {
    error.value = t("tasks.load_failed");
  }
}

async function submit() {
  if (!form.value.title.trim()) {
    error.value = t("tasks.title_required");
    return;
  }

  error.value = "";
  success.value = false;
  loading.value = true;

  try {
    const payload = {
      title: form.value.title,
      description: form.value.description || null,
      due_date: form.value.due_date || null,
      rrule: form.value.rrule || null,
      exdates: readDays(form.value.exdates),
    };

    const url = editing.value ? `${BASE}/api/tasks/${taskId}` : BASE + "/api/tasks";
    const method = editing.value ? "PUT" : "POST";

    const res = await fetch(url, {
      method,
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    if (res.ok) {
      success.value = true;
      setTimeout(() => router.push(backTarget("from")), 1000);
    } else {
      const data = await res.json();
      error.value = data.detail || t("tasks.save_failed");
    }
  } catch {
    error.value = t("common.connection_failed");
  } finally {
    loading.value = false;
  }
}

// A recurring item says that every repeat goes.
async function remove() {
  error.value = "";
  loading.value = true;
  try {
    const res = await fetch(`${BASE}/api/tasks/${taskId}`, { method: "DELETE" });
    if (res.ok) router.push(backTarget("from"));
    else error.value = t("tasks.delete_failed");
  } catch {
    error.value = t("common.connection_failed");
  } finally {
    loading.value = false;
  }
}

function cancel() {
  router.push(backTarget("from"));
}

onMounted(load);
</script>

<template>
  <div class="form-page">
    <header class="form-header">
      <h1>{{ editing ? t("tasks.edit_title") : t("tasks.new_title") }}</h1>
    </header>

    <form @submit.prevent="submit" class="card task-form">
      <div v-if="error" class="error">{{ error }}</div>
      <div v-if="success" class="success">{{ t("tasks.saved") }}</div>

      <div class="form-group">
        <label>{{ t("tasks.title") }} <span class="required">*</span></label>
        <input v-model="form.title" type="text" required />
      </div>

      <div class="form-group">
        <label>{{ t("tasks.description") }}</label>
        <textarea v-model="form.description" rows="3"></textarea>
      </div>

      <div class="form-group">
        <label>{{ t("tasks.due_date") }}</label>
        <EuropeanDateTime v-model="form.due_date" :label="t('tasks.due_date')" />
      </div>

      <RepeatPicker v-model="form.rrule" />
      <!-- Dates to skip belong to a task that repeats; shown also when it already holds a value. -->
      <div v-if="form.rrule || form.exdates" class="form-group">
        <label>{{ t("tasks.exdates") }} · {{ t("common.one_per_line") }}</label>
        <textarea v-model="form.exdates" rows="2" placeholder="31.01.2027" />
      </div>

      <div class="form-actions">
        <ConfirmDelete v-if="editing" class="delete-btn" :question="t(form.rrule ? 'tasks.delete_series_confirm' : 'tasks.delete_confirm')" :disabled="loading" @confirm="remove" />
        <button type="button" @click="cancel" class="btn">{{ t("common.cancel") }}</button>
        <button type="submit" :disabled="loading" class="btn-primary">
          {{ loading ? t("common.saving") : (editing ? t("tasks.update") : t("tasks.create")) }}
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.form-page { padding: var(--space-5) 0; max-width: 600px; margin: 0 auto; }
/* No Cancel up here: the bar's Back and the one beside Create already leave the form. */
.form-header { margin-bottom: var(--space-5); }
.form-header h1 { margin: 0; font-size: 1.5rem; }
.task-form { display: flex; flex-direction: column; gap: var(--space-5); padding: var(--space-5); }
.form-group { display: flex; flex-direction: column; gap: var(--space-1); }
.form-group label { font-size: var(--text-sm); font-weight: 500; }
.required { color: var(--danger); }
input, textarea { padding: var(--space-2) var(--space-3); border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); color: var(--text); font-size: var(--text-md); }
input:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-quiet); }
.form-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--space-3); margin-top: var(--space-2); }
/* The destructive verb stands apart from Save/Cancel (hmkit blocks/ui.md). */
.delete-btn { margin-right: auto; }
.error { padding: var(--space-2) var(--space-3); background: var(--danger-bg); color: var(--danger); border-radius: var(--radius); font-size: var(--text-sm); }
.success { padding: var(--space-2) var(--space-3); background: var(--success-bg); color: var(--success); border-radius: var(--radius); font-size: var(--text-sm); }
</style>
