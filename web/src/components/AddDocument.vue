<script setup lang="ts">
// Add from a document: the corner button of Review, a row of Tools in the calendar. What the
// reader finds waits on Review; a calendar file goes in directly.
import { onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import Icon from "./Icon.vue";
import t from "../i18n";
import { BASE } from "../base";

const emit = defineEmits<{ close: [] }>();
const route = useRoute();
const router = useRouter();

const providers = ref<{ name: string; hosted: boolean }[]>([]);
const hostedAllowed = ref(true);
const selected = ref("");
const loaded = ref(false);
// HMC's Models holds the reader for the household (hmbi/purposes.py)
const heldBy = ref<{ backend: string; model: string | null } | null>(null);
const readingOff = ref(false);
const file = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const done = ref("");
const error = ref("");

onMounted(async () => {
  try {
    const res = await fetch(BASE + "/api/ingest/providers");
    if (res.ok) {
      const d = await res.json();
      providers.value = d.options || [];
      hostedAllowed.value = !!d.hosted_allowed;
      selected.value = d.default || providers.value[0]?.name || "";
      heldBy.value = d.held || null;
      readingOff.value = !!d.off;
    }
  } catch {
  } finally {
    loaded.value = true;
  }
});
const name = (p: { name: string; hosted: boolean }) => (p.hosted ? t("review.provider_hosted", { name: p.name }) : p.name);

async function send(e: Event) {
  const input = e.target as HTMLInputElement;
  const picked = input.files?.[0];
  if (!picked) return;
  uploading.value = true;
  error.value = done.value = "";
  const body = new FormData();
  body.append("file", picked);
  if (selected.value) body.append("provider", selected.value);
  try {
    const res = await fetch(`${BASE}/api/upload/${picked.type.startsWith("image/") ? "photo" : "document"}`, { method: "POST", body });
    const d = await res.json().catch(() => null);
    if (!res.ok) error.value = d?.detail || t("common.error");
    // `model` is set when the model could not be asked: never "0 found" (1.1.0)
    else if (d?.model === "off") error.value = t("review.reading_off");
    else if (d?.model) error.value = t("review.model_unavailable");
    else done.value = t("review.upload_added", { count: d?.count ?? d?.results?.length ?? 0 });
    if (res.ok) window.dispatchEvent(new Event("hmbi:review-changed"));
  } catch {
    error.value = t("common.connection_failed");
  } finally {
    uploading.value = false;
    if (file.value) file.value.value = "";
  }
}
function review() { emit("close"); if (route.name !== "review") router.push({ name: "review" }); }
</script>

<template>
  <div class="sheet" @click.self="emit('close')" @keydown.esc="emit('close')">
    <div class="sheet-panel" role="dialog" aria-modal="true" :aria-label="t('review.add_title')">
      <header><h2>{{ t("review.add_title") }}</h2>
        <button type="button" class="sheet-close" :aria-label="t('common.close')" :title="t('common.close')" @click="emit('close')"><Icon name="close" /></button></header>
      <p v-if="loaded && !hostedAllowed" class="muted">{{ t("review.hosted_disabled_hint") }}</p>
      <p v-if="readingOff" class="muted">{{ t("review.reading_off") }}</p>
      <p v-else-if="heldBy" class="muted">{{ t("review.held_hint", { backend: heldBy.backend, model: heldBy.model || "" }) }}</p>
      <div v-if="providers.length > 1" class="field">
        <label for="add-provider">{{ t("settings.provider_select") }}</label>
        <select id="add-provider" v-model="selected"><option v-for="p in providers" :key="p.name" :value="p.name">{{ name(p) }}</option></select>
      </div>
      <input ref="file" type="file" hidden accept=".pdf,.ics,.ical,.txt,.md,.jpg,.jpeg,.png,image/*" @change="send" />
      <p v-if="done" class="saved" role="status">{{ done }}</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div class="btn-row">
        <button type="button" :class="done ? 'btn' : 'btn-primary'" :disabled="uploading" :aria-busy="uploading" @click="file?.click()">{{ uploading ? t("settings.upload_processing") : t("review.choose_file") }}</button>
        <button v-if="done" type="button" class="btn-primary" @click="review">{{ t("nav.review") }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sheet { position: fixed; inset: 0; z-index: 90; display: flex; align-items: center; justify-content: center; padding: var(--space-4); background: rgba(0, 0, 0, .4); }
.sheet-panel { width: min(480px, 100%); box-sizing: border-box; padding: var(--space-4); background: var(--bg-raised); border-radius: var(--radius-lg); box-shadow: var(--shadow-2); }
header { display: flex; align-items: center; justify-content: space-between; }
h2 { margin: 0; font-size: var(--text-lg); }
.sheet-close { width: 44px; min-height: 44px; padding: 0; border: 0; background: none; }
@media (max-width: 599px) { .sheet { align-items: flex-end; padding: 0; } .sheet-panel { border-radius: var(--radius-lg) var(--radius-lg) 0 0; padding-bottom: calc(var(--space-5) + var(--safe-b)); } }
</style>
