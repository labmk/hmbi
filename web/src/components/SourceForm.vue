<script setup lang="ts">
// One source plugin's form, drawn from its descriptor (hmbi#54,
// hmbi/api/sources.py): a new source needs no screen of its own. CalDAV keeps
// its own panel (CalendarSources.vue); this draws every other source.
import ConfirmDelete from "./ConfirmDelete.vue";
import { ref, computed, watch } from "vue";
import { BASE } from "../base";
import t, { getLocale } from "../i18n";
import { aiErrorText, aiStatusText, moduleText } from "../sourceText";
import { formatDateTime } from "../vendor/datetime.js";
import ConcernsPicker from "./ConcernsPicker.vue";

const props = defineProps<{ view: any }>();
const emit = defineEmits<{ (e: "changed"): void }>();
const form = ref<Record<string, any>>({});
const busy = ref(false);
const msg = ref("");
const err = ref("");

const src = computed(() => props.view.source);
const path = computed(() => BASE + "/api/sources/" + encodeURIComponent(src.value.id));

function text(d: Record<string, string> | undefined): string {
  if (!d) return "";
  return d[getLocale()] || d.en || "";
}

function reset() {
  const out: Record<string, any> = {
    sync_enabled: props.view.configured ? props.view.sync_enabled : true,
    ai_enabled: !!props.view.ai_enabled,
    concerns: [...(props.view.concerns || [])],
  };
  for (const f of src.value.settings) {
    out[f.key] = f.type === "secret" ? "" : f.type === "bool" ? !!props.view.values[f.key] : props.view.values[f.key] || "";
  }
  form.value = out;
}
watch(() => props.view, reset, { immediate: true });

async function call(method: string, url: string, body?: unknown) {
  err.value = "";
  msg.value = "";
  busy.value = true;
  try {
    const res = await fetch(url, {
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
  for (const f of src.value.settings) if (f.type === "secret" && !form.value[f.key]) body[f.key] = null; // keep it
  if (await call("PUT", path.value + "/config", body)) {
    msg.value = t("settings.saved");
    emit("changed");
  }
}

async function syncNow() {
  const d = await call("POST", path.value + "/sync");
  if (d) {
    if (d.ok) msg.value = t("caldav.synced", { created: d.created, updated: d.updated, deleted: d.deleted });
    else err.value = d.error;
  }
  emit("changed");
}

async function remove() {
  if (await call("DELETE", path.value + "/config")) emit("changed");
}
</script>

<template>
  <div>
    <p class="muted">{{ text(src.description) }}</p>
    <div v-if="err" class="error">{{ err }}</div>
    <p v-if="view.last_sync" class="muted">
      {{ t("settings.caldav_last_sync") }}: {{ formatDateTime(view.last_sync, getLocale()) }}
      <span v-if="view.last_sync_status === 'ok'">· {{ t("sources.sync_success") }}</span>
      <span v-if="view.last_sync_status === 'error'" class="error-inline">· {{ view.last_sync_error }}</span>
    </p>
    <p v-for="module in view.unavailable_modules || []" :key="module" class="muted" role="status">
      {{ moduleText(module) }}: {{ t(src.id === "schulmanager" ? "sources.module_not_enabled" : "sources.module_unavailable") }}
    </p>
    <p v-for="module in view.module_errors || []" :key="'e-' + module" class="muted" role="status">
      {{ moduleText(module) }}: {{ t("sources.module_error") }}
    </p>
    <p v-if="(src.messages || src.lands === 'review') && view.configured">
      <router-link to="/review">{{ t("review.open_with_count", { count: view.review_count || 0 }) }}</router-link>
    </p>
    <form @submit.prevent="save">
      <template v-for="f in src.settings" :key="f.key">
        <label v-if="f.type === 'bool'" class="checkbox-label">
          <input type="checkbox" v-model="form[f.key]" />
          <span>{{ text(f.label) }}</span>
        </label>
        <div v-else class="form-group">
          <label :for="src.id + '-' + f.key">{{ text(f.label) }}</label>
          <input :id="src.id + '-' + f.key" v-model="form[f.key]" autocomplete="off"
                 :type="f.type === 'secret' ? 'password' : f.type === 'url' ? 'url' : 'text'"
                 :inputmode="f.type === 'url' ? 'url' : undefined"
                 :required="f.required && !(f.type === 'secret' && view.values[f.key + '_set'])"
                 :placeholder="f.type === 'secret' && view.values[f.key + '_set'] ? t('caldav.password_kept') : ''" />
          <p v-if="f.help" class="muted">{{ text(f.help) }}</p>
        </div>
      </template>
      <ConcernsPicker v-model="form.concerns" :id-prefix="src.id" />
      <label class="checkbox-label">
        <input type="checkbox" v-model="form.sync_enabled" />
        <span>{{ t("sources.sync_enabled") }}</span>
      </label>
      <div v-if="src.messages" class="subsec source-ai">
        <label class="checkbox-label" :for="src.id + '-ai'">
          <input :id="src.id + '-ai'" type="checkbox" v-model="form.ai_enabled" />
          <span>{{ t("sources.ai_enabled") }}</span>
        </label>
        <p class="muted">{{ t("sources.ai_hint") }}</p>
        <p class="muted">
          {{ t("sources.ai_provider") }}:
          <span v-if="view.ai_provider?.provider">{{ view.ai_provider.provider }} · {{ view.ai_provider.model || '—' }}</span>
          <span v-else>{{ t("sources.ai_provider_unavailable") }}</span>
          <span v-if="view.ai_provider?.held"> · {{ t("sources.ai_managed") }}</span>
        </p>
        <p v-if="view.ai_provider?.state === 'blocked'" class="error-inline">{{ t("sources.ai_provider_blocked") }}</p>
        <p class="muted" role="status">
          {{ t("sources.ai_processing") }}: {{ aiStatusText(view.ai_status) }}
          <span v-if="view.ai_error"> · {{ aiErrorText(view.ai_error) }}</span>
        </p>
        <p v-if="view.ai_processed_at" class="muted">
          {{ t("sources.ai_last_processed") }}: {{ formatDateTime(view.ai_processed_at, getLocale()) }}
        </p>
      </div>
      <div class="btn-row">
        <button type="submit" class="btn-primary" :disabled="busy">{{ t("common.save") }}</button>
        <button v-if="view.configured" type="button" class="btn" :disabled="busy" @click="syncNow">
          {{ busy ? t("settings.caldav_connecting") : t("settings.caldav_sync_now") }}
        </button>
        <ConfirmDelete v-if="view.configured" :question="t('sources.remove_confirm')" :verb="t('sources.remove')" :disabled="busy" @confirm="remove" />
        <span v-if="msg" class="saved">{{ msg }}</span>
      </div>
    </form>
  </div>
</template>

<style scoped>
.error-inline { color: var(--danger); }
.source-ai { margin: var(--space-4) 0; }
.source-ai p { overflow-wrap: anywhere; }
</style>
