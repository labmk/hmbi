<script setup lang="ts">
// The shared bars of the HM apps (hmkit design/maui.md); every place in them is numbered there.
//   phone  HMC mark, name and context, options, account on top; sections at the bottom left,
//          Search at the bottom right, the corner button (Tools, or the section's one action)
//          above it, Today centred above the sections while today is out of view;
//   wide   the same in one row.
// A page below a section shows Back in the place of the mark and has no sections. What a view puts
// into the bars it says in bars.ts.
import { ref, computed, onMounted, onUnmounted, watch } from "vue";
import { RouterView, RouterLink, useRoute, useRouter } from "vue-router";
import ConnectionLight from "./components/ConnectionLight.vue";
import BackLink from "./components/BackLink.vue";
import BarMenu from "./components/BarMenu.vue";
import UserMenu from "./components/UserMenu.vue";
import SearchPanel from "./components/SearchPanel.vue";
import AddDocument from "./components/AddDocument.vue";
import RemindersPopup from "./components/RemindersPopup.vue";
import VersionBanner from "./components/VersionBanner.vue";
import Icon from "./components/Icon.vue";
import t from "./i18n";
import { BASE } from "./base";
import { bars, tucked, type Choice } from "./bars";
import { calendarPlace } from "./place";
import { reminderItems } from "./reminders";
import { isSignedIn } from "./session";
import { watchVersion } from "./version";

const route = useRoute();
const router = useRouter();

const searching = ref(false);
const adding = ref(false);
const showReminders = ref(false);
const dueCount = ref(0);
const reviewCount = ref(0);
let dueTimer: ReturnType<typeof setInterval> | null = null;

// The bar is drawn for a signed-in page; public pages (sign-in, the wall, About
// for a guest) have their own chrome or none.
const chrome = computed(() => !route.meta.public && isSignedIn());
const back = computed(() => !!route.meta.back);
// Inside a native client its own bars stand around the page (contract §2): only what belongs to
// the page itself is drawn, its options and its corner button.
const native = /\bHMobile\//.test(navigator.userAgent);

const tools = computed<(Choice | null)[]>(() => [
  { key: "event", label: t("calendar.new_event"), act: () => router.push({ name: "event-create" }) },
  { key: "task", label: t("calendar.new_task"), act: () => router.push({ name: "task-create" }) },
  { key: "document", label: t("review.add_title"), act: () => { adding.value = true; } },
  null,
  { key: "reminders", label: dueCount.value ? t("reminders.title_n", { n: dueCount.value }) : t("reminders.title"), act: () => { showReminders.value = true; } },
]);

async function pollDue() {
  if (!isSignedIn()) return;
  try {
    const res = await fetch(BASE + "/api/reminders/due");
    if (res.ok) dueCount.value = reminderItems(await res.json()).length;
  } catch {}
}

async function pollReview() {
  if (!isSignedIn()) return;
  try {
    const res = await fetch(BASE + "/api/proposals/count");
    if (res.ok) { const count = await res.json(); reviewCount.value = count.total ?? count.pending ?? 0; }
  } catch {}
}

function closeReminders() {
  showReminders.value = false;
  pollDue();
}

onMounted(() => {
  watchVersion();
  pollDue();
  pollReview();
  window.addEventListener("hmbi:review-changed", pollReview);
  window.addEventListener("hmbi:add-document", openAdd);
  dueTimer = setInterval(() => {
    pollDue();
    pollReview();
  }, 60000);
});
onUnmounted(() => {
  window.removeEventListener("hmbi:review-changed", pollReview);
  window.removeEventListener("hmbi:add-document", openAdd);
  if (dueTimer) clearInterval(dueTimer);
});

watch(() => route.name, pollReview);
watch(() => route.name, () => { searching.value = false; });
function openAdd() { adding.value = true; }

</script>

<template>
  <div class="app" :class="{ chrome, native, below: back }">
    <header v-if="chrome" class="bar" :class="{ tucked }">
      <!-- <hm-bar> (first in index.html's body) puts its HMC button here. Below a section Back
           stands in its place; the holder stays, or the button would get a row of its own. -->
      <span v-show="!back" class="home" data-hm-bar-slot="cell"></span>
      <BackLink v-if="back && !native" />
      <div v-if="!native" class="name">
        <b>HMBI</b>
        <span aria-live="polite">{{ bars.context }}</span>
      </div>

      <nav v-if="!back && !native" class="sections" :aria-label="t('nav.views')">
        <RouterLink :to="calendarPlace.path" :class="{ on: route.name === 'calendar' }" :aria-current="route.name === 'calendar' ? 'page' : undefined">{{ t("nav.calendar") }}</RouterLink>
        <RouterLink to="/tasks" :class="{ on: route.name === 'tasks' }" :aria-current="route.name === 'tasks' ? 'page' : undefined">{{ t("nav.tasks") }}</RouterLink>
        <RouterLink to="/review" :class="{ on: route.name === 'review' }" :aria-current="route.name === 'review' ? 'page' : undefined"
                    :aria-label="t('nav.review_n', { n: reviewCount })">{{ t("nav.review") }}<i v-if="reviewCount">{{ reviewCount }}</i></RouterLink>
      </nav>
      <div v-if="bars.step" class="steps">
        <button type="button" class="cell" :aria-label="t('calendar.prev')" :title="t('calendar.prev')" @click="bars.step.prev"><Icon name="prev" /></button>
        <button type="button" class="cell" :aria-label="t('calendar.next')" :title="t('calendar.next')" @click="bars.step.next"><Icon name="next" /></button>
      </div>
      <button v-if="bars.main" type="button" class="cell main" @click="bars.main.act">{{ bars.main.label }}</button>
      <span class="gap"></span>

      <button v-if="!back && !native" type="button" class="cell search-open" :aria-label="t('search.title')" :title="t('search.title')" @click="searching = true"><Icon name="search" /><span class="word">{{ t("search.title") }}</span></button>
      <BarMenu v-if="bars.options" class="options" icon="options" :label="t('nav.options')" :items="bars.options" />
      <template v-if="!back">
        <button v-if="bars.add" type="button" class="cell corner" :aria-label="bars.add.label" :title="bars.add.label" @click="bars.add.act"><Icon name="add" /></button>
        <BarMenu v-else-if="!native" class="corner" icon="tools" :label="t('nav.tools')" :items="tools" up />
      </template>
      <UserMenu v-if="!native" />
    </header>
    <VersionBanner />

    <main class="app-main" :class="{ full: route.name === 'calendar' }">
      <RouterView />
    </main>

    <!-- Signed out there is no bar, and a bad link is just as worth knowing
         about on the sign-in screen. The wall is a kiosk and shows nothing. -->
    <ConnectionLight v-if="!chrome && route.name !== 'wall'" class="corner-net" />

    <SearchPanel v-if="searching" @close="searching = false" />
    <AddDocument v-if="adding" @close="adding = false" />
    <RemindersPopup v-if="showReminders" @close="closeReminders" />
  </div>
</template>

<style scoped>
.app { --bar-h: calc(61px + var(--safe-t)); --foot-h: 0px; min-height: 100dvh; display: flex; flex-direction: column; }
.bar {
  position: sticky; top: 0; z-index: 40; box-sizing: border-box; height: var(--bar-h);
  display: flex; align-items: center; gap: var(--space-2);
  padding: var(--safe-t) calc(14px + var(--safe-r)) 0 calc(14px + var(--safe-l));
  background: var(--bg); border-bottom: 1px solid var(--border);
}
/* The HMC button is <hm-bar>'s and the menus hold their own: neither carries this scope. */
.cell, .bar :deep(.cell), .bar :deep(.account), .bar :deep(.back), .home :deep(.hm-bar__home) {
  flex: none; box-sizing: border-box; min-width: 44px; height: 44px; min-height: 44px; padding: 0;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid var(--border); border-radius: 22px; background: var(--bg-raised); color: var(--text); text-decoration: none;
}
.cell:hover, .bar :deep(.cell:hover) { background: var(--bg-hover); }
.home :deep(.hm-bar__home) { font: 800 13px var(--font-mono); letter-spacing: -.5px; }
.bar :deep(.back-lbl) { display: none; }
.name { min-width: 0; display: flex; flex-direction: column; line-height: 1.2; }
/* One size in every app and state (hmkit MAUI P2). */
.name b { font-size: 20px; line-height: 24px; letter-spacing: -.2px; }
.name span { min-height: 17px; font-size: var(--text-sm); color: var(--text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-variant-numeric: tabular-nums; }
.gap { flex: 1; }
.sections { flex: none; display: flex; padding: 3px; border: 1px solid var(--border); border-radius: 25px; background: var(--bg-raised); }
.sections a { min-height: 42px; display: inline-flex; align-items: center; gap: 5px; padding: 0 12px; border-radius: 21px; color: var(--text); font-weight: 650; text-decoration: none; white-space: nowrap; }
.sections a.on { background: color-mix(in srgb, var(--text) 14%, transparent); }
.sections i { font-style: normal; font-weight: 700; color: var(--text-muted); }
.steps { display: flex; gap: var(--space-2); }
.bar .main { padding: 0 var(--space-4); font-weight: 650; }
.corner-net {
  position: fixed; z-index: 60;
  bottom: calc(var(--space-3) + var(--safe-b)); right: calc(var(--space-3) + var(--safe-r));
}
.app-main {
  flex: 1; width: 100%; max-width: 1200px; margin: 0 auto; box-sizing: border-box; position: relative;
  padding: 0 calc(var(--space-4) + var(--safe-r)) calc(var(--space-5) + var(--foot-h) + var(--safe-b)) calc(var(--space-4) + var(--safe-l));
}
.app-main.full { max-width: none; padding: 0 var(--safe-r) 0 var(--safe-l); }

@media (min-width: 600px) {
  .bar .search-open { padding: 0 var(--space-4) 0 var(--space-3); gap: var(--space-2); color: var(--text-muted); }
  .name { margin-right: var(--space-3); }
  /* Long days must not move the sections under the mouse. */
  .name span { width: 230px; }
}
@media (min-width: 600px) and (max-width: 1099px) {
  .name { flex: 1 1 0; } .name span { width: auto; } .gap { display: none; }
  .bar .search-open { padding: 0; } .search-open .word { display: none; }
}
@media (min-width: 1100px) { .bar .search-open { width: 200px; justify-content: flex-start; } }

@media (max-width: 599px) {
  .chrome:not(.below):not(.native) { --foot-h: calc(128px + var(--safe-b)); }
  .name { flex: 1 1 0; }
  .gap, .search-open .word { display: none; }
  /* The arrows are for a mouse; a finger swipes. A screen reader still finds them. */
  .steps { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .app:not(.native) .sections, .app:not(.native) .search-open, .app:not(.native) .corner, .app:not(.native) .main { position: fixed; z-index: 41; box-shadow: var(--shadow-1); transition: transform .22s ease, opacity .22s ease, visibility .22s; }
  .sections { left: calc(14px + var(--safe-l)); bottom: calc(14px + var(--safe-b)); height: 50px; box-sizing: border-box; }
  .sections a { padding: 0 11px; font-size: 15px; }
  .search-open { right: calc(14px + var(--safe-r)); bottom: calc(14px + var(--safe-b)); width: 50px; height: 50px; border-radius: 25px; }
  .app:not(.native) .corner { right: calc(14px + var(--safe-r)); bottom: calc(72px + var(--safe-b)); border-radius: 25px; }
  .app:not(.native) .corner.cell, .app:not(.native) .corner :deep(.cell) { width: 50px; height: 50px; border-radius: 25px; }
  .app:not(.native) .main { left: 50%; bottom: calc(75px + var(--safe-b)); transform: translateX(-50%); }
  .app:not(.native) .tucked .sections, .app:not(.native) .tucked .corner { transform: translateY(calc(140px + var(--safe-b))); opacity: 0; visibility: hidden; }
}
@media (max-width: 599px) and (prefers-reduced-motion: reduce) { .sections, .corner { transition: none !important; } }
@media (max-width: 359px) { .sections a { padding: 0 8px; font-size: var(--text-sm); } }
.native .bar { height: 56px; --bar-h: 56px; }
</style>
