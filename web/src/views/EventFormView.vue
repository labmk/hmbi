<script setup lang="ts">
import { ref, onMounted } from "vue";
import { backTarget } from "../place";
import { BASE } from "../base";
import { readDays, showDays } from "../days";
import { dayKey, hhmm } from "../calendar";
import { useRouter, useRoute } from "vue-router";
import t from "../i18n";
import EuropeanDateTime from "../components/EuropeanDateTime.vue";
import ConfirmDelete from "../components/ConfirmDelete.vue";
import RepeatPicker from "../components/RepeatPicker.vue";

const router = useRouter();
const route = useRoute();

// The zone the person is sitting in is the default, and every zone the browser
// knows is a search behind More. The form offered three, with Europe/Berlin
// preselected: one household's address in a product.
// Then it listed all of them as a select, which put ~420 options of words on a
// form whose journey is "put this in the calendar" (hmbi#102, operator rule
// 2026-11-29): a zone is changed rarely, so it is typed and found, not read.
// An event keeps its own zone when edited, listed or not.
const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const known: string[] = (Intl as any).supportedValuesOf?.("timeZone") ?? [];
const zones = [...new Set([HERE, "UTC", ...known].filter(Boolean))];

const form = ref({
  title: "",
  description: "",
  dtstart: "",
  dtend: "",
  timezone: HERE,
  rrule: "",
  exdates: "",
  rdates: "",
  all_day: false,
  category: "", // "", lesson or closing (hmbi/lessons.py)
  location: "",
});

const loading = ref(false);
const error = ref("");
const success = ref(false);
const editing = ref(false);
// More holds what is rarely changed. It opens by itself when something in it differs from the
// default, so a stored zone or a stored skip date is never hidden behind a closed fold.
const more = ref(false);
let eventId: number | null = null;
let ownZone = HERE; // the zone an edited event arrived with: kept even if the browser does not list it


async function load() {
  const id = route.params.id;
  if (!id) {
    // A time held in the calendar (CalendarView's newEvent) starts the form an hour long.
    const at = typeof route.query.start === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(route.query.start)
      ? new Date(route.query.start) : null;
    if (at && !isNaN(at.getTime())) {
      form.value.dtstart = `${dayKey(at)}T${hhmm(at)}`;
      const end = new Date(at.getTime() + 3600000);
      form.value.dtend = `${dayKey(end)}T${hhmm(end)}`;
    }
    return;
  }

  editing.value = true;
  eventId = parseInt(id as string);

  try {
    const res = await fetch(BASE + "/api/events");
    if (res.ok) {
      const events = await res.json();
      const event = events.find((e: any) => e.id === eventId);
      if (event) {
        form.value = {
          title: event.title || "",
          description: event.description || "",
          // The wall clock, not the instant: the write reads a naive value as local time,
          // so prefilling the UTC field moved an untouched time by the zone's offset (hmbi#124).
          dtstart: event.start_local ? event.start_local.slice(0, 16) : "",
          dtend: event.end_local ? event.end_local.slice(0, 16) : "",
          timezone: event.timezone || HERE,
          rrule: event.rrule || "",
          exdates: showDays(event.skipped),
          rdates: showDays(event.extra),
          all_day: event.all_day || false,
          category: event.lesson ? "lesson" : event.closing ? "closing" : "",
          location: event.location || "",
        };
        ownZone = form.value.timezone;
        more.value = form.value.timezone !== HERE || !!form.value.description || !!form.value.exdates || !!form.value.rdates;
      }
    }
  } catch (e) {
    error.value = t("events.load_failed");
  }
}

async function submit() {
  if (!form.value.title.trim()) {
    error.value = t("events.title_required");
    return;
  }

  // A typed zone that is not one the browser knows would be refused by the server later; say so
  // here, at the field, while the person is looking at it. Only when the browser lists zones.
  if (known.length && form.value.timezone !== ownZone && !zones.includes(form.value.timezone)) {
    more.value = true;
    error.value = t("events.timezone_unknown");
    return;
  }

  error.value = "";
  success.value = false;
  loading.value = true;

  try {
    const payload = {
      title: form.value.title,
      description: form.value.description || null,
      dtstart: form.value.dtstart,
      dtend: form.value.dtend || null,
      timezone: form.value.timezone,
      rrule: (form.value.category !== "closing" && form.value.rrule) || null,
      exdates: readDays(form.value.exdates),
      rdates: readDays(form.value.rdates),
      all_day: form.value.all_day,
      lesson: form.value.category === "lesson",
      closing: form.value.category === "closing",
      location: form.value.location || null,
    };

    const url = editing.value ? `${BASE}/api/events/${eventId}` : BASE + "/api/events";
    const method = editing.value ? "PUT" : "POST";

    const res = await fetch(url, {
      method,
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    if (res.ok) {
      success.value = true;
      setTimeout(() => router.push(backTarget("from")), 1000);
    } else {
      const data = await res.json();
      error.value = data.detail || t("events.save_failed");
    }
  } catch {
    error.value = t("common.connection_failed");
  } finally {
    loading.value = false;
  }
}

// A recurring item says that every repeat goes.
async function remove() {
  error.value = "";
  loading.value = true;
  try {
    const res = await fetch(`${BASE}/api/events/${eventId}`, { method: "DELETE" });
    if (res.ok) router.push(backTarget("from"));
    else error.value = t("events.delete_failed");
  } catch {
    error.value = t("common.connection_failed");
  } finally {
    loading.value = false;
  }
}

function cancel() {
  router.push(backTarget("from"));
}

onMounted(load);
</script>

<template>
  <div class="form-page">
    <header class="form-header">
      <h1>{{ editing ? t("events.edit_title") : t("events.new_title") }}</h1>
    </header>

    <form @submit.prevent="submit" class="card event-form">
      <div v-if="error" class="error">{{ error }}</div>
      <div v-if="success" class="success">{{ t("events.saved") }}</div>

      <div class="form-group">
        <label>{{ t("events.title") }} <span class="required">*</span></label>
        <input v-model="form.title" type="text" required />
      </div>

      <div class="form-row">
        <div class="form-group">
          <label>{{ t("events.start") }} <span class="required">*</span></label>
          <EuropeanDateTime v-model="form.dtstart" :label="t('events.start')" required />
        </div>
        <div class="form-group">
          <label>{{ t("events.end") }}</label>
          <EuropeanDateTime v-model="form.dtend" :label="t('events.end')" />
        </div>
      </div>

      <label class="checkbox-label">
        <input type="checkbox" v-model="form.all_day" />
        <span>{{ t("events.all_day") }}</span>
      </label>

      <div class="form-group">
        <label for="event-category">{{ t("events.category") }}</label>
        <select id="event-category" v-model="form.category">
          <option value="">{{ t("events.category_none") }}</option>
          <option value="lesson">{{ t("events.lesson") }}</option>
          <option value="closing">{{ t("events.closing") }}</option>
        </select>
      </div>

      <div class="form-group">
        <label>{{ t("events.location") }}</label>
        <input v-model="form.location" type="text" />
      </div>

      <RepeatPicker v-if="form.category !== 'closing'" v-model="form.rrule" />

      <!-- The rarely changed: the zone (the person's own unless typed otherwise), the notes, and,
           for something that repeats, its skipped and extra dates. Closed, none of it is read or
           counted (tools/ui_check.py --words). -->
      <details class="foldsec" :open="more" @toggle="more = ($event.target as HTMLDetailsElement).open">
        <summary>{{ t("common.more") }} <span class="fold-sub">{{ form.timezone }}</span></summary>
        <div class="fold-body more-body">
          <div class="form-group">
            <label for="event-zone">{{ t("events.timezone") }}</label>
            <input id="event-zone" v-model="form.timezone" type="text" list="event-zones" autocomplete="off"
                   autocapitalize="off" spellcheck="false" />
            <datalist id="event-zones">
              <option v-for="z in zones" :key="z" :value="z"></option>
            </datalist>
          </div>
          <div class="form-group">
            <label>{{ t("events.description") }}</label>
            <textarea v-model="form.description" rows="3"></textarea>
          </div>
          <!-- Shown also when either already holds a value, so stored dates are never hidden. -->
          <template v-if="form.rrule || form.exdates || form.rdates">
            <div class="form-group">
              <label>{{ t("events.exdates") }} · {{ t("common.one_per_line") }}</label>
              <textarea v-model="form.exdates" rows="2" placeholder="31.01.2027" />
            </div>
            <div class="form-group">
              <label>{{ t("events.rdates") }} · {{ t("common.one_per_line") }}</label>
              <textarea v-model="form.rdates" rows="2" placeholder="31.01.2027" />
            </div>
          </template>
        </div>
      </details>

      <div class="form-actions">
        <ConfirmDelete v-if="editing" class="delete-btn" :question="t(form.rrule ? 'events.delete_series_confirm' : 'events.delete_confirm')" :disabled="loading" @confirm="remove" />
        <button type="button" @click="cancel" class="btn">{{ t("common.cancel") }}</button>
        <button type="submit" :disabled="loading" class="btn-primary">
          {{ loading ? t("common.saving") : (editing ? t("events.update") : t("events.create")) }}
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.form-page { padding: var(--space-5) 0; max-width: 720px; margin: 0 auto; }
/* No Cancel up here: the bar's Back and the one beside Create already leave the form. */
.form-header { margin-bottom: var(--space-5); }
.form-header h1 { margin: 0; font-size: 1.5rem; }
.event-form { display: flex; flex-direction: column; gap: var(--space-5); padding: var(--space-5); }
.form-group { display: flex; flex-direction: column; gap: var(--space-1); }
/* minmax(0,1fr), not 1fr: a 1fr track's minimum is its content, and a
   datetime-local input's intrinsic width pushed the form 271px past a 320px
   screen (hmbi#18). One column where two do not fit. */
.form-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-4); }
.form-row input, .form-row select { min-width: 0; max-width: 100%; }
@media (max-width: 480px) { .form-row { grid-template-columns: minmax(0, 1fr); } }
.form-group label { font-size: var(--text-sm); font-weight: 500; }
.required { color: var(--danger); }
input, select, textarea { padding: var(--space-2) var(--space-3); border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); color: var(--text); font-size: var(--text-md); }
input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-quiet); }
.checkbox-label { display: flex; align-items: center; gap: var(--space-2); cursor: pointer; font-weight: 400; }
.checkbox-label input { width: 1.1rem; height: 1.1rem; accent-color: var(--accent); }
.more-body { display: flex; flex-direction: column; gap: var(--space-4); }
.form-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--space-3); margin-top: var(--space-2); }
/* The destructive verb stands apart from Save/Cancel (hmkit blocks/ui.md). */
.delete-btn { margin-right: auto; }
.error { padding: var(--space-2) var(--space-3); background: var(--danger-bg); color: var(--danger); border-radius: var(--radius); font-size: var(--text-sm); }
.success { padding: var(--space-2) var(--space-3); background: var(--success-bg); color: var(--success); border-radius: var(--radius); font-size: var(--text-sm); }
</style>
