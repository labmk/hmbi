<script setup lang="ts">
// Offer, never take: a reload thrown at somebody halfway through a form is
// worse than a stale page (hmkit design/webapp.md §5b). Stays until used.
import t from "../i18n";
import { versionState } from "../version";

function reload() {
  location.reload();
}
</script>

<template>
  <div v-if="versionState.stale" class="stale" role="status">
    <span>{{ t("version.stale", { version: versionState.current }) }}</span>
    <button type="button" class="btn-primary" @click="reload">{{ t("version.reload") }}</button>
  </div>
</template>

<style scoped>
.stale {
  display: flex; align-items: center; justify-content: space-between; gap: var(--space-3);
  padding: var(--space-2) var(--space-4);
  padding-left: calc(var(--space-4) + var(--safe-l));
  padding-right: calc(var(--space-4) + var(--safe-r));
  background: var(--warning-bg); border-bottom: 1px solid var(--border);
}
.stale span { min-width: 0; }
.stale button { flex: none; }
</style>
