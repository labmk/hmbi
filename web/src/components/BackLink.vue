<script setup lang="ts">
// Back is a real link with an href (hmkit design/webapp.md §7): it works from
// a shared URL with no history, and it lands somewhere predictable - the
// route's meta.back, which is the calendar for every sub-page here.
// Computed, not read once: the component lives in the top bar and survives
// navigation, so a value taken at setup was the first page's forever.
// The calendar target carries its period (place.ts): Back is the place you left.
import { computed } from "vue";
import { RouterLink, useRoute } from "vue-router";
import Icon from "./Icon.vue";
import t from "../i18n";
import { backTarget, place } from "../place";

const route = useRoute();
const target = computed(() => backTarget((route.meta.back as string | undefined) || ""));
const NAME = { calendar: "nav.calendar", tasks: "nav.tasks", review: "nav.review" };
const label = computed(() => t(route.meta.back === "from" ? NAME[place.section] : (route.meta.backLabel as string | undefined) || "nav.calendar"));
</script>

<template>
  <RouterLink v-if="target" :to="target" class="back" :aria-label="t('nav.back_to', { place: label })">
    <Icon name="back" />
    <span class="back-lbl">{{ label }}</span>
  </RouterLink>
</template>

<style scoped>
.back {
  display: inline-flex; align-items: center; gap: var(--space-1);
  min-height: var(--control-h); min-width: var(--control-h); padding: 0 var(--space-2);
  color: var(--text); text-decoration: none; border-radius: var(--radius);
}
.back:hover { background: var(--bg-hover); text-decoration: none; }
/* The word goes first when the bar is short; the arrow and the name are enough. */
@media (max-width: 420px) { .back-lbl { display: none; } }
</style>
