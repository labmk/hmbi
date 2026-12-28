<script setup lang="ts">
// About (hmkit design/webapp.md §7c): public, because "what is this and which
// version" is worth answering when signing in is the thing that is broken.
// The version is read live from /api/version, no-store; installed there is no
// address bar, so this screen is the only place the number exists.
import { computed, onMounted } from "vue";
import Icon from "../components/Icon.vue";
import mark from "../assets/icon-180.png";
import t from "../i18n";
import { isSignedIn } from "../session";
import { fetchVersion, isInstalled, versionState } from "../version";
import { BASE } from "../base";

const SOURCE = "https://github.com/labmk/hmbi";
// A real <a href> (hmkit design/webapp.md §7c "real href Back link"), not a
// <router-link> — so it needs its own BASE, unlike router-internal navigation.
// Each branch concatenates BASE directly (never `BASE + (a ? b : c)`):
// mount-check's static scanner only recognises `IDENT + "literal"` as
// prefixed, and a literal one ternary-branch away from the `+` reads as a
// bare, unprefixed URL (hmkit tools/mount-check, "root-relative URL").
// Signed out, the calendar is the way to HMC's sign-in, which brings the person back to it.
const back = computed(() => BASE + "/");
const mode = computed(() => t(isInstalled() ? "about.installed" : "about.browser"));

onMounted(fetchVersion);
</script>

<template>
  <div class="about">
    <a :href="back" class="back">
      <Icon name="back" />
      <span>{{ t(isSignedIn() ? "nav.calendar" : "login.sign_in") }}</span>
    </a>

    <header class="card head">
      <img :src="mark" alt="" width="64" height="64" />
      <h1 class="wordmark">HMbi</h1>
      <p class="muted">{{ t("app.tagline") }}</p>
      <p class="ver">
        {{ t("about.version") }} <span class="num">{{ versionState.current || "…" }}</span>
        · {{ mode }}
      </p>
    </header>

    <section>
      <h2>{{ t("about.description") }}</h2>
      <p>{{ t("about.description_text") }}</p>
    </section>

    <section>
      <h2>{{ t("about.how") }}</h2>
      <ul>
        <li>{{ t("about.feature_calendar") }}</li>
        <li>{{ t("about.feature_llm") }}</li>
        <li>{{ t("about.feature_reminders") }}</li>
        <li>{{ t("about.feature_search") }}</li>
        <li>{{ t("about.feature_wall") }}</li>
      </ul>
    </section>

    <section>
      <h2>{{ t("admin.source_dropins") }}</h2>
      <p>{{ versionState.sourceDropinsAllowed === null ? t("common.error") : versionState.sourceDropinsAllowed ? t("admin.dropins_on") : t("admin.dropins_off") }}</p>
    </section>

    <section>
      <h2>{{ t("about.license") }}</h2>
      <p>{{ t("about.license_text") }}</p>
      <p>{{ t("about.data_text") }}</p>
      <p><a :href="SOURCE" rel="noopener">{{ t("about.source") }}</a></p>
    </section>
  </div>
</template>

<style scoped>
.about {
  max-width: 600px; margin: 0 auto;
  padding: calc(var(--space-3) + var(--safe-t)) var(--space-4) var(--space-5);
  display: flex; flex-direction: column; gap: var(--space-5);
}
.back {
  align-self: flex-start; display: inline-flex; align-items: center; gap: var(--space-1);
  min-height: var(--control-h); padding: 0 var(--space-2); color: var(--text);
}
.head { text-align: center; padding: var(--space-5); }
.head img { border-radius: 14px; }
.head h1 { margin: var(--space-2) 0 var(--space-1); }
.ver { margin: var(--space-2) 0 0; }
.muted { color: var(--text-muted); margin: 0; }
h2 { margin: 0 0 var(--space-2); font-size: var(--text-lg); }
section p { margin: 0 0 var(--space-2); color: var(--text-muted); }
ul { margin: 0; padding-left: var(--space-5); color: var(--text-muted); }
li { margin: var(--space-1) 0; }
</style>
