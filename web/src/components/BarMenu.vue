<script setup lang="ts">
// A button of the bars and the menu behind it. The menu opens at its button (hmkit
// design/maui.md, B8): downwards from the header, upwards from the corner of a phone.
import { nextTick, onMounted, onUnmounted, ref } from "vue";
import Icon from "./Icon.vue";
import type { Choice } from "../bars";

defineProps<{ icon: string; label: string; items: (Choice | null)[]; up?: boolean }>();
const open = ref(false);
const root = ref<HTMLElement | null>(null);

async function toggle() {
  open.value = !open.value;
  if (!open.value) return;
  await nextTick();
  (root.value?.querySelector<HTMLElement>('[aria-checked="true"]') ?? root.value?.querySelector<HTMLElement>(".menu button"))?.focus();
}
function pick(c: Choice) { open.value = false; c.act(); }
function outside(e: Event) { if (open.value && !root.value?.contains(e.target as Node)) open.value = false; }
function key(e: KeyboardEvent) {
  if (!open.value) return;
  if (e.key === "Escape") { open.value = false; root.value?.querySelector<HTMLElement>("button")?.focus(); }
  const dir = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
  if (!dir) return;
  e.preventDefault();
  const all = [...(root.value?.querySelectorAll<HTMLElement>(".menu button") ?? [])];
  all[(all.indexOf(document.activeElement as HTMLElement) + dir + all.length) % all.length]?.focus();
}
onMounted(() => { document.addEventListener("pointerdown", outside); document.addEventListener("keydown", key); });
onUnmounted(() => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", key); });
</script>

<template>
  <div ref="root" class="barmenu">
    <button type="button" class="cell" :aria-label="label" :title="label" aria-haspopup="menu" :aria-expanded="open" @click="toggle"><Icon :name="icon" /></button>
    <div v-if="open" class="menu" :class="{ up }" role="menu" :aria-label="label">
      <template v-for="(c, i) in items" :key="c?.key ?? i">
        <hr v-if="!c" />
        <button v-else type="button" :role="c.on === undefined ? 'menuitem' : 'menuitemradio'" :aria-checked="c.on" @click="pick(c)">
          <span>{{ c.label }}</span><Icon v-if="c.on" name="check" :size="18" />
        </button>
      </template>
    </div>
  </div>
</template>

<style scoped>
.barmenu { position: relative; flex: none; }
.menu { position: absolute; z-index: 100; top: calc(100% + var(--space-1)); right: 0; min-width: 220px; max-width: calc(100vw - 28px); max-height: 70vh; overflow-y: auto; padding: var(--space-1) 0; background: var(--bg-raised); border: 1px solid var(--border); border-radius: var(--radius-lg); box-shadow: var(--shadow-2); }
.menu button { width: 100%; min-height: 44px; display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); padding: 0 var(--space-4); border: 0; border-radius: 0; background: none; font-weight: 500; text-align: left; }
.menu button:hover, .menu button:focus-visible { background: var(--bg-hover); }
.menu hr { margin: var(--space-1) 0; border: 0; border-top: 1px solid var(--border); }
@media (max-width: 599px) { .menu.up { top: auto; bottom: calc(100% + var(--space-2)); } }
</style>
