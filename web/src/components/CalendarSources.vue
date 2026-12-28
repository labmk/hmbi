<script setup lang="ts">
import ConfirmDelete from "./ConfirmDelete.vue";
import { formatDateTime as euDateTime } from "../vendor/datetime.js";
// A person's calendar sources: one CalDAV account (read-only) and the .ics
// file import/export. Both existed as API routes with no form until 1.1.0.
import { ref, onMounted } from "vue";
import { BASE } from "../base";
import t, { getLocale } from "../i18n";
import { handOver } from "../handover";
import ConcernsPicker from "./ConcernsPicker.vue";

// One component, two folds of Settings: the CalDAV account sits under
// "Connected services", the calendar file under "Security and your data".
const props = defineProps<{ part: "caldav" | "ics" }>();
const emit = defineEmits<{ (e: "configured", v: boolean): void }>();
const cal = ref<any>(null);
const form = ref({ url: "", username: "", password: "", calendar_name: "", sync_enabled: true,
                   concerns: [] as string[] });
const busy = ref(false);
const msg = ref("");
const err = ref("");

const icsInput = ref<HTMLInputElement | null>(null);
const icsMsg = ref("");
const icsErr = ref("");

async function load() {
  const res = await fetch(BASE + "/api/caldav/config");
  if (!res.ok) return;
  cal.value = await res.json();
  emit("configured", !!cal.value.configured);
  form.value = {
    url: cal.value.url || "",
    username: cal.value.username || "",
    password: "",
    calendar_name: cal.value.calendar_name || "",
    sync_enabled: cal.value.configured ? cal.value.sync_enabled : true,
    concerns: [...(cal.value.concerns || [])],
  };
}

async function call(method: string, path: string, body?: unknown) {
  err.value = "";
  msg.value = "";
  busy.value = true;
  try {
    const res = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const d = await res.json().catch(() => null);
    if (!res.ok) {
      err.value = d?.detail || t("common.error");
      return null;
    }
    return d;
  } catch {
    err.value = t("common.connection_failed");
    return null;
  } finally {
    busy.value = false;
  }
}

async function save() {
  const body: Record<string, unknown> = { ...form.value };
  if (!form.value.password) body.password = null; // keep the stored one
  if (await call("PUT", BASE + "/api/caldav/config", body)) {
    msg.value = t("settings.saved");
    await load();
  }
}

async function syncNow() {
  const d = await call("POST", BASE + "/api/caldav/sync");
  if (d) {
    if (d.ok) msg.value = t("caldav.synced", { created: d.created, updated: d.updated, deleted: d.deleted });
    else err.value = d.error;
  }
  await load();
}

async function remove() {
  if (await call("DELETE", BASE + "/api/caldav/config")) await load();
}

// Fetched and handed over, not <a href download>: installed, a link is a
// one-way trip out of the app (hmkit design/webapp.md §7, hmbi#18).
async function exportIcs() {
  icsMsg.value = "";
  const res = await fetch(BASE + "/api/ical/export");
  if (!res.ok) { icsMsg.value = t("common.error"); return; }
  await handOver(await res.blob(), "hmbi-calendar.ics");
}
async function importIcs() {
  icsMsg.value = "";
  icsErr.value = "";
  const file = icsInput.value?.files?.[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await fetch(BASE + "/api/ical/import", { method: "POST", body: fd });
    const d = await res.json().catch(() => null);
    if (res.ok) icsMsg.value = t("ics.imported", { created: d.created, updated: d.updated, kept: d.kept });
    else icsErr.value = d?.detail || t("common.error");
  } catch {
    icsErr.value = t("common.connection_failed");
  } finally {
    if (icsInput.value) icsInput.value.value = "";
  }
}

onMounted(() => {
  if (props.part === "caldav") load();
});
</script>

<template>
  <div v-if="part === 'caldav'">
    <p class="muted">{{ t("settings.caldav_note") }}</p>
    <div v-if="err" class="error">{{ err }}</div>
    <p v-if="cal?.last_sync" class="muted">
      {{ t("settings.caldav_last_sync") }}: {{ euDateTime(cal.last_sync, getLocale()) }}
      <span v-if="cal.last_sync_status === 'error'" class="error-inline">· {{ cal.last_sync_error }}</span>
    </p>
    <form @submit.prevent="save">
      <div class="form-group">
        <label>{{ t("caldav.url") }}</label>
        <input v-model="form.url" type="url" inputmode="url" autocomplete="off" />
      </div>
      <div class="form-group">
        <label>{{ t("caldav.username") }}</label>
        <input v-model="form.username" type="text" autocomplete="username" />
      </div>
      <div class="form-group">
        <label>{{ t("caldav.password") }}</label>
        <input v-model="form.password" type="password" autocomplete="new-password"
               :placeholder="cal?.password_set ? t('caldav.password_kept') : ''" />
      </div>
      <div class="form-group">
        <label>{{ t("caldav.calendar_name") }}</label>
        <input v-model="form.calendar_name" type="text" :placeholder="t('caldav.calendar_first')" />
      </div>
      <ConcernsPicker v-model="form.concerns" id-prefix="caldav" />
      <label class="checkbox-label">
        <input type="checkbox" v-model="form.sync_enabled" />
        <span>{{ t("caldav.sync_enabled") }}</span>
      </label>
      <div class="btn-row">
        <button type="submit" class="btn-primary" :disabled="busy">{{ t("common.save") }}</button>
        <button v-if="cal?.configured" type="button" class="btn" :disabled="busy" @click="syncNow">
          {{ busy ? t("settings.caldav_connecting") : t("settings.caldav_sync_now") }}
        </button>
        <ConfirmDelete v-if="cal?.configured" :question="t('caldav.remove_confirm')" :verb="t('caldav.remove')" :disabled="busy" @confirm="remove" />
        <span v-if="msg" class="saved">{{ msg }}</span>
      </div>
    </form>
  </div>

  <div v-else>
    <p class="muted">{{ t("ics.note") }}</p>
    <div v-if="icsErr" class="error">{{ icsErr }}</div>
    <div class="btn-row">
      <label class="btn">
        {{ t("ics.import") }}
        <input ref="icsInput" type="file" accept=".ics,.ical,text/calendar" hidden @change="importIcs" />
      </label>
      <button type="button" class="btn" @click="exportIcs">{{ t("ics.export") }}</button>
      <span v-if="icsMsg" class="saved">{{ icsMsg }}</span>
    </div>
  </div>
</template>

<style scoped>

.error-inline { color: var(--danger); }
</style>
