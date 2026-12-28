<script setup lang="ts">
// Whom a connection concerns (contract 2.1 household, hmkit blocks/accounts.md): every household
// person HMC holds, children who never sign in included, the person connecting ticked when nothing
// is stored yet. What the connection reads is tagged with them (hmbi/sources `tag`).
import { onMounted, ref, watch } from "vue";
import { BASE } from "../base";
import t from "../i18n";

const props = defineProps<{ modelValue: string[]; idPrefix: string }>();
const emit = defineEmits<{ (e: "update:modelValue", v: string[]): void }>();
const people = ref<{ handle: string; display: string; sign_in: boolean }[]>([]);
const me = ref("");

onMounted(async () => {
  const res = await fetch(BASE + "/api/sources/household");
  if (!res.ok) return;
  const d = await res.json();
  people.value = d.household || [];
  me.value = d.me || "";
  if (!props.modelValue.length && me.value) emit("update:modelValue", [me.value]);
});
watch(() => props.modelValue, (v) => {
  if (!v.length && me.value) emit("update:modelValue", [me.value]);
});

function toggle(handle: string, on: boolean) {
  const v = props.modelValue.filter((h) => h !== handle);
  emit("update:modelValue", on ? [...v, handle] : v);
}
</script>

<template>
  <fieldset v-if="people.length > 1" class="concerns">
    <legend>{{ t("sources.concerns") }}</legend>
    <label v-for="p in people" :key="p.handle" class="checkbox-label" :for="idPrefix + '-c-' + p.handle">
      <input :id="idPrefix + '-c-' + p.handle" type="checkbox" :checked="modelValue.includes(p.handle)"
             @change="toggle(p.handle, ($event.target as HTMLInputElement).checked)" />
      <span>{{ p.display }}<template v-if="!p.sign_in"> · {{ t("sources.concerns_child") }}</template></span>
    </label>
    <p class="muted">{{ t("sources.concerns_hint") }}</p>
  </fieldset>
</template>

<style scoped>
.concerns { border: 0; padding: 0; margin: var(--space-4) 0; }
.concerns legend { padding: 0; margin-bottom: var(--space-2); }
</style>
