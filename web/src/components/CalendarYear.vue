<script setup lang="ts">
// The year, HMobile's: twelve whole months to scroll through, one under another on a phone and
// side by side where there is room. A tapped date shows its day in the lower third.
import { nextTick, onMounted, ref, watch } from "vue";
import t from "../i18n";
import Icon from "./Icon.vue";
import CalendarMonth from "./CalendarMonth.vue";
import { MONTHS, dayKey, daysFrom, on, when, type Item, type Lang } from "../calendar";

const props = defineProps<{ date: Date; now: Date; lang: Lang; items: Item[]; busy: Set<string>; day: Date | null; jump: number }>();
const emit = defineEmits<{
  (e: "day", date: Date | null): void; (e: "open", item: Item): void; (e: "create", date: Date): void;
}>();

const list = ref<HTMLElement | null>(null);
async function show() {
  await nextTick();
  const el = list.value?.querySelectorAll<HTMLElement>(".yr-month")[props.date.getMonth()];
  if (list.value && el) list.value.scrollTop = el.offsetTop - 12;
}
onMounted(show);
watch(() => [props.jump, props.date.getFullYear()], show);
</script>

<template>
  <div class="yr">
    <div ref="list" class="yr-list">
      <section v-for="(name, m) in MONTHS[lang]" :key="m" class="yr-month">
        <h3>{{ name }}</h3>
        <CalendarMonth
          :date="new Date(date.getFullYear(), m, 1)" :now="now" :lang="lang" :busy="busy"
          :selected="day ? dayKey(day) : ''" @day="emit('day', $event)" @create="emit('create', $event)"
        />
      </section>
    </div>
    <section v-if="day" class="yr-day">
      <header>
        <h3>{{ daysFrom(day, 1, now, lang)[0].label }}</h3>
        <button type="button" class="yr-close" :aria-label="t('common.close')" :title="t('common.close')" @click="emit('day', null)"><Icon name="close" /></button>
      </header>
      <div class="yr-items">
        <p v-if="!on(items, dayKey(day)).length">{{ t("calendar.no_items") }}</p>
        <button v-for="it in on(items, dayKey(day))" :key="it.id" type="button" class="yr-item" :class="it.kind" @click="emit('open', it)">
          <span>{{ it.title }}</span>
          <small>{{ when(it) || t("events.all_day") }}</small>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.yr { height: 100%; display: flex; flex-direction: column; background: var(--bg-raised); }
.yr-list { position: relative; flex: 1; min-height: 0; overflow-y: auto; padding: var(--space-3); display: grid; grid-template-columns: repeat(auto-fill, minmax(min(300px, 100%), 1fr)); gap: var(--space-5); align-content: start; }
.yr-month h3 { margin: 0 0 var(--space-2); text-align: center; font-size: var(--text-md); font-weight: 600; }
.yr-day { flex: 0 0 33.4%; min-height: 0; display: flex; flex-direction: column; border-top: 1px solid var(--border-strong); }
.yr-day header { display: flex; align-items: center; justify-content: space-between; padding-left: var(--space-3); }
.yr-day h3 { margin: 0; font-size: var(--text-md); font-weight: 600; }
.yr-close { width: 44px; min-height: 44px; padding: 0; display: inline-flex; align-items: center; justify-content: center; background: none; border: 0; color: var(--text); cursor: pointer; }
.yr-items { flex: 1; min-height: 0; overflow-y: auto; }
.yr-items p { margin: 0; padding: var(--space-2) var(--space-3); color: var(--text-muted); font-size: var(--text-sm); }
.yr-item { width: 100%; min-height: 44px; margin: 0; padding: var(--space-1) var(--space-3); display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 2px; background: none; border: 0; border-radius: 0; color: var(--text); font-size: var(--text-md); text-align: left; cursor: pointer; }
.yr-item.task { box-shadow: inset 3px 0 var(--success); }
.yr-item:hover { background: var(--bg-hover); }
.yr-item small { color: var(--text-muted); font-size: var(--text-sm); }
</style>
