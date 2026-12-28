<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import t, { getLocale, setLocale } from "../i18n";
import { aiStatusText } from "../sourceText";
import { BASE } from "../base";
import { isSignedIn } from "../session";
import CalendarSources from "../components/CalendarSources.vue";
import SourceForm from "../components/SourceForm.vue";

const language = ref("en");
const saved = ref(false);

const languages = [
  { code: "en", name: "English" },
  { code: "de", name: "Deutsch" },
  { code: "ru", name: "Русский" },
];

// The profile is HMC's (hmbi#109): name and email come from its People, shown here and edited there.
const profile = ref({ display_name: "", username: "", email: "", display_key_env: "" });

const caldavConfigured = ref(false);
// Source plugins other than CalDAV, each drawn from its descriptor (hmbi#54).
const plugins = ref<any[]>([]);
const connectedCount = computed(() => Number(caldavConfigured.value)
  + plugins.value.filter((p) => p.configured).length);
async function loadSources() {
  const res = await fetch(BASE + "/api/sources").catch(() => null);
  if (res?.ok) plugins.value = (await res.json()).sources.filter((p: any) => p.source.id !== "caldav");
}
const aiAttention = computed(() => plugins.value.filter((p) =>
  p.source.messages && ["review", "error", "blocked"].includes(p.ai_status)).length);
function sourceName(p: any): string {
  return p.source.name[getLocale()] || p.source.name.en;
}
const languageName = computed(() => languages.find((l) => l.code === language.value)?.name || language.value);
async function load() {
  if (!isSignedIn()) return;

  try {
    const res = await fetch(BASE + "/api/settings/language");
    if (res.ok) { const d = await res.json(); language.value = d.language || "en"; setLocale(language.value); }
  } catch {}

  try {
    const res = await fetch(BASE + "/api/auth/me");
    if (res.ok) {
      const d = await res.json();
      profile.value = { display_name: d.display_name || "", username: d.username || "", email: d.email || "",
        display_key_env: d.display_key_env || "" };
    }
  } catch {}

  await loadSources();
}

async function saveLanguage() {
  saved.value = false;
  const res = await fetch(BASE + "/api/settings/language", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language: language.value }),
  });
  if (res.ok) {
    saved.value = true;
    setLocale(language.value);
  }
}

onMounted(load);
</script>

<template>
  <div class="view">
    <h1>{{ t("account.title") }}</h1>

    <!-- The first line is HMC's account page (hmkit blocks/ui.md, "Behind the account button"): the
         name, passkeys and passphrase are HMC's (hmbi#109), so this page only points at them. -->
    <p class="hmc-account"><a href="/_hmc/account">{{ t("account.hmc_link") }}</a></p>

    <!-- Folds in the kit order (hmkit ui/settings.html): profile, language,
         security and your data, connected services, then what is HMbi's own.
         Every summary says what is inside, so the folded page reads alone. -->

    <details class="foldsec">
      <summary>{{ t("settings.profile") }} <span class="fold-sub">{{ profile.display_name }}</span></summary>
      <div class="fold-body">
        <!-- Identity is HMC's (hmbi#109): shown, never edited here. -->
        <dl class="profile">
          <dt>{{ t("settings.display_name") }}</dt><dd>{{ profile.display_name }}</dd>
          <dt>{{ t("settings.username") }}</dt><dd>{{ profile.username }}</dd>
          <dt v-if="profile.email">{{ t("settings.email") }}</dt><dd v-if="profile.email">{{ profile.email }}</dd>
        </dl>
      </div>
    </details>

    <details class="foldsec">
      <summary>{{ t("settings.language") }} <span class="fold-sub">{{ languageName }}</span></summary>
      <div class="fold-body">
        <select v-model="language" @change="saveLanguage" :aria-label="t('settings.language')">
          <option v-for="l in languages" :key="l.code" :value="l.code">{{ l.name }}</option>
        </select>
        <span v-if="saved" class="saved">{{ t("settings.saved") }}</span>
      </div>
    </details>

    <details class="foldsec">
      <summary>{{ t("settings.security_data") }}</summary>
      <div class="fold-body">
        <details class="folditem">
          <summary>{{ t("ics.section") }}</summary>
          <div class="fold-body"><CalendarSources part="ics" /></div>
        </details>
        <!-- Display keys are HMC pod secrets (hmbi/auth.py display_user): an admin sets one in
             HMC, so this page mints and lists none and only says where, and under which name. -->
        <p class="muted">{{ t("settings.display_keys_in_hmc") }} <code>{{ profile.display_key_env }}</code></p>
      </div>
    </details>

    <details class="foldsec">
      <summary>{{ t("settings.connected") }} <span class="fold-sub">{{ t("sources.connected_count", { count: connectedCount }) }}<template v-if="aiAttention"> · {{ t("sources.ai_attention_count", { count: aiAttention }) }}</template></span></summary>
      <div class="fold-body">
        <details class="folditem">
          <summary>
            {{ t("settings.caldav_section") }}
            <span class="fold-sub">{{ caldavConfigured ? t("settings.state_linked") : t("settings.state_not_linked") }}</span>
          </summary>
          <div class="fold-body"><CalendarSources part="caldav" @configured="(v) => (caldavConfigured = v)" /></div>
        </details>
        <details v-for="p in plugins" :key="p.source.id" class="folditem">
          <summary>
            {{ sourceName(p) }}
            <span class="fold-sub">{{ p.source.messages ? aiStatusText(p.ai_status)
              : p.configured ? t("settings.state_linked") : t("settings.state_not_linked") }}</span>
          </summary>
          <div class="fold-body"><SourceForm :view="p" @changed="loadSources" /></div>
        </details>
      </div>
    </details>

  </div>
</template>

<style scoped>
.view { max-width: 640px; }
.saved { margin-left: var(--space-3); }
.profile { display: grid; grid-template-columns: max-content 1fr; gap: var(--space-1) var(--space-4); margin: 0 0 var(--space-3); }
.profile dt { color: var(--text-muted); }
.profile dd { margin: 0; }
code { font-family: var(--font-mono); font-size: var(--text-sm); }
</style>
