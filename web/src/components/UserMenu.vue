<script setup lang="ts">
// The account button, far right and nothing after it (hmkit blocks/ui.md,
// "Behind the account button"). Behind it: Account, About, App settings (admins), Reload, Sign
// out, so the menu is the same in every app. Account is hmbi's own page (the language, the calendar
// feed, the connected sources), whose first line links to HMC's account page; the separate HMC
// entry and Settings are gone. hmbi's administration is HMC's menu (hmbi/api/menu.py).
// Words, no glyphs: a menu is a column and has room for the name of the thing.
//
// The items are built when the menu OPENS, from a fresh /api/auth/me: a role
// can change under a live session, and a menu rendered once at sign-in goes on
// naming the old one.
import { ref, onMounted, onUnmounted, nextTick } from "vue";
import { useRouter } from "vue-router";
import Icon from "./Icon.vue";
import t from "../i18n";
import { isSignedIn, clearSignedIn } from "../session";
import { BASE } from "../base";

const router = useRouter();
const isOpen = ref(false);
const user = ref<{ display_name?: string; role?: string } | null>(null);
const root = ref<HTMLElement | null>(null);

async function loadUser() {
  if (!isSignedIn()) return;
  try {
    const res = await fetch(BASE + "/api/auth/me");
    if (res.ok) user.value = await res.json();
  } catch {}
}

async function toggleMenu() {
  isOpen.value = !isOpen.value;
  if (isOpen.value) {
    loadUser();
    await nextTick();
    root.value?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }
}

function go(path: string) {
  isOpen.value = false;
  router.push(path);
}

// Installed there is no address bar and no reload button, so the one way to
// pick up a new shell is a control (hmkit design/webapp.md §5b, "Reload is a
// CONTROL, never a gesture").
function reload() {
  location.reload();
}

// Sign-out is HMC's (hmbi#109): a real form posts to its logout, which clears both cookies and
// answers with its own page. The worker drops its caches first, since the app forgets with it.
function signOut() {
  navigator.serviceWorker?.controller?.postMessage("hmbi-sw-signout");
  clearSignedIn();
}

function onDocClick(e: MouseEvent) {
  if (isOpen.value && root.value && !root.value.contains(e.target as Node)) isOpen.value = false;
}
function onKey(e: KeyboardEvent) {
  if (e.key === "Escape" && isOpen.value) {
    isOpen.value = false;
    root.value?.querySelector<HTMLElement>(".account")?.focus();
  }
}

onMounted(() => {
  loadUser();
  document.addEventListener("click", onDocClick);
  document.addEventListener("keydown", onKey);
});
onUnmounted(() => {
  document.removeEventListener("click", onDocClick);
  document.removeEventListener("keydown", onKey);
});
</script>

<template>
  <div class="user-menu" ref="root">
    <button
      type="button" class="account" @click="toggleMenu"
      aria-haspopup="menu" :aria-expanded="isOpen"
      :aria-label="t('nav.account')" :title="user?.display_name || t('nav.account')"
    >
      <Icon name="account" />
    </button>

    <div class="dropdown" v-if="isOpen" role="menu">
      <div class="dropdown-header">
        <span class="user-name">{{ user?.display_name || t("user.loading") }}</span>
        <span class="user-role" v-if="user?.role">{{ t(user.role === "admin" ? "admin.admin" : "admin.user") }}</span>
      </div>
      <button type="button" class="item" role="menuitem" @click="go('/account')">{{ t("nav.account") }}</button>
      <button type="button" class="item" role="menuitem" @click="go('/about')">{{ t("nav.about") }}</button>
      <!-- HMC's page for hmbi (Settings > Apps > hmbi), for its admins only: HMC refuses it to
           anyone else (hmkit 7.04.0 blocks/ui.md). -->
      <a v-if="user?.role === 'admin'" class="item" role="menuitem" href="/_hmc/registry/hmbi">{{ t("nav.app_settings") }}</a>
      <button type="button" class="item" role="menuitem" @click="reload">{{ t("version.reload") }}</button>
      <form method="post" action="/_hmc/logout" class="signout" @submit="signOut">
        <button type="submit" class="item danger" role="menuitem">{{ t("nav.sign_out") }}</button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.user-menu { position: relative; }
.account {
  width: var(--control-h); padding: 0; border: 0; background: transparent;
  border-radius: 50%; color: var(--text);
}
.account:hover { background: var(--bg-hover); }
.dropdown {
  position: absolute; top: calc(100% + var(--space-1)); right: 0; min-width: 220px;
  background: var(--bg-raised); border: 1px solid var(--border); border-radius: var(--radius-lg);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.3); overflow: hidden; z-index: 100;
}
.dropdown-header { padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--border); }
.user-name { display: block; font-weight: 600; }
.user-role { font-size: var(--text-xs); color: var(--text-muted); }
.item {
  display: flex; align-items: center; min-height: 44px; color: inherit; text-decoration: none;
  width: 100%; justify-content: flex-start; border: 0; border-radius: 0;
  background: transparent; font-weight: 500; padding: 0 var(--space-4);
}
.item:hover:not(:disabled) { background: var(--bg-hover); }
.signout { border-top: 1px solid var(--border); }
.item.danger { color: var(--danger); }
</style>
