<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import t, { getLocale } from "../i18n";
import { formatDate } from "../vendor/datetime.js";
import { mountDatePicker, typeInto, typeTime } from "../vendor/date-picker.js";
import Icon from "./Icon.vue";

// dateOnly: a day without a clock ("YYYY-MM-DD"), the schedule card's from/until.
const props = defineProps<{ modelValue: string | null; label: string; required?: boolean; dateOnly?: boolean }>();
const emit = defineEmits<{ (e: "update:modelValue", value: string): void }>();
const root = ref<HTMLElement | null>(null);
const display = ref<HTMLInputElement | null>(null);
const wire = ref<HTMLInputElement | null>(null);
const clock = ref<HTMLInputElement | null>(null);

function update() {
  if (!display.value || !wire.value) return;
  if (props.dateOnly) {
    const day = wire.value.value;
    if (!display.value.value.trim()) emit("update:modelValue", "");
    else if (day && display.value.checkValidity()) emit("update:modelValue", day);
    return;
  }
  if (!clock.value) return;
  const day = wire.value.value, time = clock.value.value.trim();
  const validTime = /^([01]\d|2[0-3]):[0-5]\d$/.test(time);
  const empty = !display.value.value.trim() && !time;
  const needsTime = !!day || !!props.required;
  clock.value.setCustomValidity((time && !validTime) || (needsTime && !time) ? t("datetime.invalid_time") : "");
  // The picker validates the date itself. A time without a date is incomplete.
  if (!display.value.value.trim()) display.value.setCustomValidity(time ? t("datetime.invalid_date") : "");
  if (empty && !props.required) emit("update:modelValue", "");
  else if (day && validTime && display.value.checkValidity()) emit("update:modelValue", `${day}T${time}`);
}

function refresh() {
  if (!display.value) return;
  const value = props.modelValue || "";
  const date = value.slice(0, 10), time = value.slice(11, 16);
  // Keep partially typed text when our own valid update comes back through v-model.
  if (wire.value?.value === date && (props.dateOnly || clock.value?.value.trim() === time)) return;
  display.value.value = date ? formatDate(date + "T12:00:00", getLocale()) : "";
  if (clock.value) clock.value.value = time;
  display.value.dispatchEvent(new Event("input", { bubbles: true }));
}

onMounted(() => {
  if (!root.value) return;
  mountDatePicker(root.value, { lang: getLocale, invalid: t("datetime.invalid_date") });
  if (clock.value) typeInto(clock.value, typeTime);
  root.value.addEventListener("input", update);
  root.value.addEventListener("click", event => {
    if ((event.target as Element).closest("[data-day]")) update();
  });
  refresh();
});
watch(() => props.modelValue, refresh);
</script>

<template>
  <div ref="root" class="eu-datetime">
    <div class="date-picker">
      <input ref="display" data-date-display type="text" inputmode="numeric" placeholder="DD.MM.YYYY"
        :aria-label="label + ', ' + t('datetime.date')" :required="required" autocomplete="off" />
      <input ref="wire" type="hidden" />
      <button type="button" class="btn" data-date-toggle aria-expanded="false"
        :aria-label="t('datetime.calendar')"><Icon name="event" /></button>
      <div class="date-calendar" data-date-calendar hidden></div>
    </div>
    <input v-if="!dateOnly" ref="clock" class="clock" type="text" inputmode="numeric" placeholder="HH:mm"
      :aria-label="label + ', ' + t('datetime.time')" :required="required" autocomplete="off" />
  </div>
</template>

<style>
.eu-datetime { display: flex; flex-wrap: wrap; gap: var(--space-2); min-width: 0; }
.eu-datetime .date-picker { flex: 1 1 12rem; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-2); min-width: 0; }
.eu-datetime .date-picker > input[type="text"] { width: 100%; min-width: 0; }
.eu-datetime .clock { flex: 1 1 6rem; width: 6rem; min-width: 0; }
.eu-datetime .date-calendar { grid-column: 1 / -1; border: 1px solid var(--border); border-radius: var(--radius); padding: var(--space-2); }
.eu-datetime .date-calendar[hidden] { display: none; }
.eu-datetime .date-calendar-nav { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); }
.eu-datetime .date-calendar-nav strong { text-align: center; }
.eu-datetime .date-weekdays, .eu-datetime .date-days { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); }
.eu-datetime .date-weekdays span { text-align: center; color: var(--text-muted); padding-block: var(--space-2); }
.eu-datetime .date-days .btn { min-width: 0; padding-inline: 0; min-height: 44px; }
.eu-datetime .date-days .btn[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-quiet); }
</style>
