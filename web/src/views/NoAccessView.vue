<script setup lang="ts">
import t from "../i18n";
import mark from "../assets/icon-180.png";

// A courtesy link: a person HMC has not given hmbi sees nothing else.
const SOURCE = "https://github.com/labmk/hmbi";
</script>

<template>
  <div class="login-page">
    <div class="login-form card">
      <img :src="mark" alt="" width="56" height="56" class="login-mark" />
      <h1 class="wordmark">HMbi</h1>
      <p class="subtitle">{{ t("app.tagline") }}</p>
      <div class="error" role="alert">{{ t("login.no_grant") }}</div>
      <a class="btn btn-primary wide" href="/_hmc/">{{ t("login.open_hmc") }}</a>
      <p class="foot">
        <router-link to="/about">{{ t("nav.about") }}</router-link>
        · <a :href="SOURCE" rel="noopener">{{ t("about.source") }}</a>
        · MIT
      </p>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh; display: flex; align-items: center; justify-content: center;
  padding: calc(var(--space-5) + var(--safe-t)) var(--space-4) calc(var(--space-5) + var(--safe-b));
}
.login-form { width: 100%; max-width: 360px; padding: var(--space-5); }
.login-mark { display: block; border-radius: 12px; margin-bottom: var(--space-3); }
.login-form h1 { margin: 0 0 var(--space-1); }
.subtitle { margin: 0 0 var(--space-5); color: var(--text-muted); }
.error {
  margin-bottom: var(--space-4); padding: var(--space-2) var(--space-3);
  background: var(--danger-bg); color: var(--danger); border-radius: var(--radius);
}
.wide { width: 100%; }
.foot { margin: var(--space-5) 0 0; font-size: var(--text-sm); color: var(--text-faint); text-align: center; }
</style>
