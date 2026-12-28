<script setup lang="ts">
import { ref, watch } from "vue";
import { BASE } from "../base";
import t, { getLocale } from "../i18n";
import { formatDateTime } from "../vendor/datetime.js";
import { aiErrorText } from "../sourceText";

export interface ReviewMessage {
  config_id: number;
  message_id: string;
  revision: string;
  source: string;
  title: string;
  date: string | null;
  timezone: string;
  reason: string | null;
  body: string;
  person_text: string;
  body_unavailable: boolean;
  can_retry: boolean;
  can_generate: boolean;
  ai_provider: { provider: string | null; model: string | null; state: string };
}
const props = defineProps<{ message: ReviewMessage }>();
const emit = defineEmits<{ (e: "changed"): void; (e: "upload"): void }>();
const draft = ref("");
const editing = ref(false);
const busy = ref(false);
const error = ref("");
const notice = ref("");
watch(() => props.message, m => { draft.value = m.person_text; }, { immediate: true });

async function action(name: string, body?: Record<string, unknown>) {
  error.value = "";
  notice.value = "";
  busy.value = true;
  try {
    const m = props.message;
    const url = `${BASE}/api/source-messages/${m.config_id}/${encodeURIComponent(m.message_id)}/${name}`;
    const res = await fetch(url, {
      method: name === "text" ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision: m.revision, ...body }),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      const key = typeof data?.detail === "string" && data.detail.startsWith("review.") ? data.detail : "common.error";
      error.value = t(key);
      if (res.status === 409 && key === "review.message_changed") emit("changed");
      return;
    }
    if (name === "generate") notice.value = t(data.duplicate ? "review.already_generated" : "review.generated", { count: data.count || 0 });
    if (name === "text") { notice.value = t("settings.saved"); editing.value = false; }
    emit("changed");
  } catch { error.value = t("common.connection_failed"); }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="card message-card" :data-message="message.message_id">
    <h2>{{ message.title }}</h2>
    <p class="muted">{{ message.source }}<template v-if="message.date"> · {{ formatDateTime(message.date, getLocale()) }}</template></p>
    <p v-if="message.reason">{{ aiErrorText(message.reason) }}</p>
    <p v-if="message.body_unavailable" class="muted">{{ t("review.body_unavailable") }}</p>
    <blockquote v-if="message.body" class="evidence">{{ message.body }}</blockquote>
    <template v-if="message.person_text">
      <h3>{{ t("review.person_evidence") }}</h3>
      <blockquote class="evidence">{{ message.person_text }}</blockquote>
    </template>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="saved" role="status">{{ notice }}</p>
    <div class="btn-row">
      <button v-if="message.can_retry" class="btn" :disabled="busy" @click="action('retry')">{{ t("review.retry_detail") }}</button>
      <button class="btn" :disabled="busy" @click="editing = !editing">{{ t("review.paste_text") }}</button>
      <button class="btn" :disabled="busy" @click="emit('upload')">{{ t("review.upload_original") }}</button>
      <button class="btn" :disabled="busy" @click="action('dismiss')">{{ t("review.dismiss") }}</button>
    </div>
    <form v-if="editing" @submit.prevent="action('text', { text: draft })">
      <label :for="'person-' + message.config_id + '-' + message.message_id">{{ t("review.person_evidence") }}</label>
      <textarea :id="'person-' + message.config_id + '-' + message.message_id" v-model="draft" rows="5" maxlength="15000"></textarea>
      <p class="muted">{{ t("review.person_evidence_hint") }}</p>
      <button class="btn" :disabled="busy" type="submit">{{ t("review.save_text") }}</button>
    </form>
    <p class="muted">{{ t("review.generate_consent", { provider: message.ai_provider.provider || '—', model: message.ai_provider.model || '—' }) }}</p>
    <p v-if="message.ai_provider.state !== 'ready'" class="error" role="status">{{ t("review.model_unavailable") }}</p>
    <button class="btn" :disabled="busy || !message.can_generate || message.ai_provider.state !== 'ready'" @click="action('generate')">{{ t("review.generate_proposals") }}</button>
  </section>
</template>

<style scoped>
.message-card { padding: var(--space-4); display: flex; flex-direction: column; gap: var(--space-3); min-width: 0; overflow-wrap: anywhere; }
h2, h3, p { margin: 0; }
h2 { font-size: var(--text-lg); }
h3 { font-size: var(--text-md); }
.muted { color: var(--text-faint); font-size: var(--text-sm); }
.btn-row { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.evidence { margin: 0; padding: var(--space-3); border-left: 3px solid var(--border); white-space: pre-wrap; overflow-wrap: anywhere; }
form { display: flex; flex-direction: column; gap: var(--space-2); }
textarea { width: 100%; min-width: 0; box-sizing: border-box; font: inherit; font-size: var(--text-md); padding: var(--space-3); color: var(--text); background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius); }
.error { color: var(--danger); }
.saved { color: var(--success); }
</style>
