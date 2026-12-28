<script setup lang="ts">
// How often something repeats, as a choice in words. The form used to ask for
// an RFC 5545 rule in a text field ("FREQ=WEEKLY;BYDAY=MO"), which is the
// storage format and not a question a person can answer. The six everyday
// answers are options; anything else (a rule from an imported calendar, or
// one typed here) is "Custom" and shows the rule itself, so no stored rule is
// ever lost or rewritten by opening the form.
import { computed, ref, watch } from "vue";
import t from "../i18n";

const props = defineProps<{ modelValue: string }>();
const emit = defineEmits<{ (e: "update:modelValue", v: string): void }>();

const PRESETS: [string, string][] = [
  ["", "repeat.none"],
  ["FREQ=DAILY", "repeat.daily"],
  ["FREQ=WEEKLY", "repeat.weekly"],
  ["FREQ=WEEKLY;INTERVAL=2", "repeat.biweekly"],
  ["FREQ=MONTHLY", "repeat.monthly"],
  ["FREQ=YEARLY", "repeat.yearly"],
];
const CUSTOM = "custom";
const norm = (v: string) => (v || "").trim().toUpperCase().replace(/^RRULE:/, "");
const isPreset = (v: string) => PRESETS.some(([rule]) => rule === norm(v));

// Custom stays chosen while the field is being typed in, even when what is
// typed happens to equal a preset or is empty for a moment.
const custom = ref(!isPreset(props.modelValue));
watch(() => props.modelValue, (v) => { if (!isPreset(v)) custom.value = true; });

const choice = computed({
  get: () => (custom.value ? CUSTOM : norm(props.modelValue)),
  set: (v: string) => {
    custom.value = v === CUSTOM;
    if (v !== CUSTOM) emit("update:modelValue", v);
  },
});
</script>

<template>
  <div class="form-group">
    <label for="repeat-choice">{{ t("repeat.label") }}</label>
    <select id="repeat-choice" v-model="choice">
      <option v-for="[rule, key] in PRESETS" :key="key" :value="rule">{{ t(key) }}</option>
      <option :value="CUSTOM">{{ t("repeat.custom") }}</option>
    </select>
  </div>
  <div v-if="custom" class="form-group">
    <label for="repeat-rule">{{ t("repeat.rule") }}</label>
    <input id="repeat-rule" type="text" :value="modelValue" placeholder="FREQ=WEEKLY;BYDAY=MO,WE,FR"
           @input="emit('update:modelValue', ($event.target as HTMLInputElement).value)" />
    <p class="hint">{{ t("repeat.rule_hint") }}</p>
  </div>
</template>

<style scoped>
/* The forms' own rules, repeated: a scoped style in the view does not reach
   inside a child component, and the picker rendered with the browser's label
   size and no gap below it. */
.form-group { display: flex; flex-direction: column; gap: var(--space-1); margin-bottom: var(--space-3); }
.form-group label { font-size: var(--text-sm); font-weight: 500; }
input, select { padding: var(--space-2) var(--space-3); border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); color: var(--text); font-size: var(--text-md); min-width: 0; max-width: 100%; }
input:focus, select:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-quiet); }
.hint { margin: var(--space-1) 0 0; font-size: var(--text-sm); color: var(--text-faint); overflow-wrap: anywhere; }
</style>
