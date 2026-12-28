<script setup lang="ts">
// Deleting asks where it was asked for (hmkit design/maui.md, B8): the button turns into the
// question and its two answers. A second look at the same spot, in the page's own language.
import { nextTick, ref } from "vue";
import t from "../i18n";

defineProps<{ question: string; disabled?: boolean; verb?: string }>();
const emit = defineEmits<{ (e: "confirm"): void }>();
const asking = ref(false);
const no = ref<HTMLButtonElement | null>(null);
async function ask() { asking.value = true; await nextTick(); no.value?.focus(); }
function yes() { asking.value = false; emit("confirm"); }
</script>

<template>
  <span v-if="asking" class="ask" role="alertdialog" :aria-label="question" @keydown.esc="asking = false">
    <span class="ask-text">{{ question }}</span>
    <button type="button" class="btn btn-danger" @click="yes">{{ verb ?? t("common.delete") }}</button>
    <button ref="no" type="button" class="btn" @click="asking = false">{{ t("common.cancel") }}</button>
  </span>
  <button v-else type="button" class="btn btn-danger" :disabled="disabled" @click="ask">{{ verb ?? t("common.delete") }}</button>
</template>

<style scoped>
.ask { flex: 1 1 100%; display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); padding: var(--space-2) var(--space-3); border: 1px solid var(--danger); border-radius: var(--radius); }
.ask-text { flex: 1 1 10rem; font-weight: 600; }
</style>
