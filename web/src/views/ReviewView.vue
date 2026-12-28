<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from "vue";
import { BASE } from "../base";
import t, { getLocale } from "../i18n";
import { formatDate, formatDateTime, formatWith } from "../vendor/datetime.js";
import SourceMessageCard, { type ReviewMessage } from "../components/SourceMessageCard.vue";
import { actionText, reasonText } from "../sourceText";
import ConfirmDelete from "../components/ConfirmDelete.vue";
import { reviewKept as kept } from "../reviewPlace";
import { useBars } from "../bars";
import EuropeanDateTime from "../components/EuropeanDateTime.vue";

interface SourceChange {
  action: "create" | "update" | "cancel";
  target: string | null;
  patch: Record<string, string | boolean | null>;
  uncertainties: string[];
}
interface Evidence { quote: string; part_id: string; start: number; end: number }
interface SourceOperation {
  id: number;
  action: "create" | "update" | "cancel";
  event_id: number | null;
  evidence: Evidence[];
  before: Record<string, any> | null;
  after: Record<string, any> | null;
  applied_at: string;
  undone_at: string | null;
}
interface Proposal {
  source_operation_id: number | null;
  source_change: SourceChange | null;
  evidence: Evidence[];
  id: number;
  kind: "event" | "task";
  status: string;
  item: {
    title: string;
    description: string | null;
    location: string | null;
    dtstart: string | null;
    dtend: string | null;
    timezone: string | null;
    due_date: string | null;
    uid?: string | null;
    rrule: string | null;
    all_day: boolean;
    closing?: boolean;
    confidence: number | null;
    reason?: string | null;
    manual_review?: boolean;
  };
  provider: string;
  hosted: boolean;
  model: string;
  source_type: string | null;
  source_ref: string | null;
  created_at: string;
  event_id: number | null;
  task_id: number | null;
}

const pending = ref<Proposal[]>([]);
const messages = ref<ReviewMessage[]>([]);
const messagesError = ref("");
const pendingLoading = ref(true);
const pendingFailed = ref(false);
const editing = ref<Record<number, boolean>>({});       // proposals opened to their form
const openSchedule = ref<Record<string, boolean>>({});
const cardErrors = ref<Record<number, string>>({});
const cardBusy = ref<Record<number, boolean>>({});

const decided = ref<Proposal[]>([]);
const history = ref<SourceOperation[]>([]);
const historyError = ref("");
const undoBusy = ref<number | null>(null);

function fieldLabel(key: string): string {
  const keys: Record<string, string> = { title: "events.title", description: "events.description",
    location: "events.location", dtstart: "events.start", dtend: "events.end",
    timezone: "events.timezone", all_day: "events.all_day" };
  return t(keys[key] || "review.source_change");
}
function fieldValue(value: string | boolean | null, key?: string, zone?: string | null): string {
  if (value === null) return "—";
  if (typeof value === "boolean") return t(value ? "review.value_yes" : "review.value_no");
  if ((key === "dtstart" || key === "dtend") && Number.isFinite(Date.parse(value))) {
    return formatWith(value, getLocale(), { timeZone: zone || undefined, day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  return value;
}

/** A closing from a source: whole days, its end the day after the last one (hmbi/lessons.py `days`). */
function wholeDays(p: Proposal): boolean {
  return p.kind === "event" && !!p.item.closing && p.item.all_day && !!p.item.uid && !!p.item.dtstart;
}
function span(p: Proposal): string {
  const first = p.item.dtstart!.slice(0, 10);
  const last = p.item.dtend ? addDays(p.item.dtend.slice(0, 10), -1) : first;
  const show = (day: string) => formatDate(day, getLocale());
  return last > first ? `${show(first)} – ${show(last)}` : show(first);
}

function reviewChanged() { window.dispatchEvent(new Event("hmbi:review-changed")); }
async function loadMessages() {
  messagesError.value = "";
  try {
    const res = await fetch(BASE + "/api/source-messages");
    if (!res.ok) { messagesError.value = t("common.error"); return; }
    messages.value = await res.json();
  } catch { messagesError.value = t("common.connection_failed"); }
}
async function refreshReview() {
  await Promise.all([loadMessages(), loadPending(), loadDecided()]);
  reviewChanged();
}
function uploadOriginal() { window.dispatchEvent(new Event("hmbi:add-document")); }
async function loadHistory() {
  try {
    const res = await fetch(BASE + "/api/source-operations");
    if (!res.ok) { historyError.value = t("common.error"); return; }
    history.value = await res.json();
  } catch { historyError.value = t("common.connection_failed"); }
}
function isLatest(op: SourceOperation): boolean {
  return !history.value.some((other) => other.event_id === op.event_id
    && (other.applied_at > op.applied_at || (other.applied_at === op.applied_at && other.id > op.id)));
}
async function undo(op: SourceOperation) {
  undoBusy.value = op.id;
  historyError.value = "";
  try {
    const res = await fetch(`${BASE}/api/source-operations/${op.id}/undo`, { method: "POST" });
    if (res.ok) await loadHistory();
    else historyError.value = t(res.status === 409 ? "review.undo_conflict" : "common.error");
  } catch { historyError.value = t("common.connection_failed"); }
  finally { undoBusy.value = null; }
}

function normalize(p: Proposal): Proposal {
  if (p.source_operation_id) return p;
  return {
    ...p,
    item: {
      ...p.item,
      dtstart: p.item.dtstart ? p.item.dtstart.slice(0, 16) : "",
      dtend: p.item.dtend ? p.item.dtend.slice(0, 16) : "",
      due_date: p.item.due_date ? p.item.due_date.slice(0, 16) : "",
    },
  };
}

async function loadPending() {
  pendingLoading.value = true;
  try {
    const res = await fetch(BASE + "/api/proposals?status=pending");
    pendingFailed.value = !res.ok;
    if (res.ok) pending.value = (await res.json()).map(normalize);
  } catch {
    pendingFailed.value = true;
  } finally {
    pendingLoading.value = false;
  }
}

async function loadDecided() {
  try {
    const [accRes, rejRes] = await Promise.all([
      fetch(BASE + "/api/proposals?status=accepted"),
      fetch(BASE + "/api/proposals?status=rejected"),
    ]);
    const acc = accRes.ok ? await accRes.json() : [];
    const rej = rejRes.ok ? await rejRes.json() : [];
    decided.value = [...acc, ...rej].filter((p: Proposal) => !p.source_operation_id || p.status === "rejected")
      .sort((a: Proposal, b: Proposal) => (b.created_at || "").localeCompare(a.created_at || ""))
      .slice(0, 10);
  } catch {}
}

async function accept(p: Proposal, event?: Event) {
  const card = (event?.currentTarget as Element | undefined)?.closest(".proposal-card");
  for (const input of card?.querySelectorAll("input") || []) {
    if (!input.reportValidity()) return;
  }
  cardErrors.value[p.id] = "";
  cardBusy.value[p.id] = true;
  // Times are local wall clocks in the proposal's zone; the server makes the
  // instant. Sending the zone is what keeps 18:00 at 18:00 (1.1.0).
  const body: Record<string, unknown> = {
    title: p.item.title,
    description: p.item.description || null,
    timezone: p.item.timezone || null,
  };
  if (p.kind === "event") {
    body.dtstart = p.item.dtstart || null;
    body.dtend = p.item.dtend || null;
    body.location = p.item.location || null;
    body.all_day = p.item.all_day;
  } else {
    body.due_date = p.item.due_date || null;
  }
  try {
    const res = await fetch(`${BASE}/api/proposals/${p.id}/accept`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: p.source_operation_id ? undefined : JSON.stringify(body),
    });
    if (res.ok) {
      pending.value = pending.value.filter((x) => x.id !== p.id);
      loadDecided();
      loadHistory();
      reviewChanged();
    } else {
      const b = await res.json().catch(() => null);
      cardErrors.value[p.id] = b?.detail || t("common.error");
    }
  } catch {
    cardErrors.value[p.id] = t("common.connection_failed");
  } finally {
    cardBusy.value[p.id] = false;
  }
}

// ---------------------------------------------------------------- schedules
// Weekly events read from one document (a timetable) are one decision: when it
// starts and until when, or with no end. Each row is still its own proposal
// and its own event once accepted; the card only sets the rule and the first
// date for all of them.

const WEEKDAYS = ["SU", "MO", "TU", "WE", "TH", "FR", "SA"];
interface ScheduleState { from: string; until: string; skip: Record<number, boolean>; busy: boolean; error: string }
const scheduleState = ref<Record<string, ScheduleState>>({});

function weekly(p: Proposal): boolean {
  return p.kind === "event" && !p.source_change && !!p.item.dtstart && /FREQ=WEEKLY/i.test(p.item.rrule || "");
}
function weekday(p: Proposal): number {
  return new Date(p.item.dtstart!.slice(0, 10) + "T12:00:00Z").getUTCDay();
}
const schedules = computed(() => {
  const groups = new Map<string, Proposal[]>();
  for (const p of pending.value) {
    if (!weekly(p)) continue;
    const key = `${p.source_type || ""}|${p.source_ref || ""}`;
    groups.set(key, [...(groups.get(key) || []), p]);
  }
  const out: { key: string; ref: string | null; rows: Proposal[] }[] = [];
  for (const [key, rows] of groups) {
    if (rows.length < 2) continue;
    rows.sort((a, b) => ((weekday(a) + 6) % 7) - ((weekday(b) + 6) % 7)
      || a.item.dtstart!.slice(11).localeCompare(b.item.dtstart!.slice(11)));
    if (!scheduleState.value[key]) {
      const first = rows.map((r) => r.item.dtstart!.slice(0, 10)).sort()[0];
      scheduleState.value[key] = { from: first, until: "", skip: {}, busy: false, error: "" };
    }
    out.push({ key, ref: rows[0].source_ref, rows });
  }
  return out;
});
const singles = computed(() => {
  const grouped = new Set(schedules.value.flatMap((g) => g.rows.map((r) => r.id)));
  return pending.value.filter((p) => !grouped.has(p.id));
});

function dayName(p: Proposal): string {
  return formatWith(p.item.dtstart!.slice(0, 10) + "T12:00:00Z", getLocale(), { weekday: "short", timeZone: "UTC" });
}
function hours(p: Proposal): string {
  const end = p.item.dtend ? "–" + p.item.dtend.slice(11, 16) : "";
  return p.item.dtstart!.slice(11, 16) + end;
}
function addDays(day: string, n: number): string {
  const d = new Date(day + "T12:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
/** The row moved to its first weekday on or after `from`, the rule ending on
 *  `until` (inclusive, the event's own clock) or not at all. */
function scheduled(p: Proposal, from: string, until: string) {
  const start = p.item.dtstart!, day = start.slice(0, 10);
  const shift = (weekday(p) - new Date(from + "T12:00:00Z").getUTCDay() + 7) % 7;
  const newDay = addDays(from, shift);
  const delta = Math.round((Date.parse(newDay) - Date.parse(day)) / 86400000);
  const move = (v: string | null) => v ? addDays(v.slice(0, 10), delta) + v.slice(10) : null;
  const parts = (p.item.rrule || "FREQ=WEEKLY").split(";").filter((x) => x && !/^(UNTIL|COUNT)=/i.test(x));
  if (!parts.some((x) => /^BYDAY=/i.test(x))) parts.push("BYDAY=" + WEEKDAYS[weekday(p)]);
  if (until) parts.push("UNTIL=" + until.replace(/-/g, "") + "T235959");
  return { dtstart: move(start), dtend: move(p.item.dtend), rrule: parts.join(";") };
}

async function decide(p: Proposal, verb: "accept" | "reject", body?: Record<string, unknown>): Promise<string> {
  const res = await fetch(`${BASE}/api/proposals/${p.id}/${verb}`, {
    method: "POST",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.ok || res.status === 409) return "";
  const b = await res.json().catch(() => null);
  return `${p.item.title}: ${b?.detail || t("common.error")}`;
}
async function decideSchedule(g: { key: string; rows: Proposal[] }, take: boolean) {
  const st = scheduleState.value[g.key];
  st.error = "";
  if (take && st.until && st.until < st.from) { st.error = t("review.schedule_until_before"); return; }
  st.busy = true;
  const errors: string[] = [];
  const done = new Set<number>();
  try {
    for (const p of g.rows) {
      const keep = take && !st.skip[p.id];
      const err = keep
        ? await decide(p, "accept", { title: p.item.title, description: p.item.description || null,
            location: p.item.location || null, timezone: p.item.timezone || null, all_day: p.item.all_day,
            ...scheduled(p, st.from, st.until) })
        : await decide(p, "reject");
      if (err) errors.push(err); else done.add(p.id);
    }
  } catch {
    errors.push(t("common.connection_failed"));
  } finally {
    st.busy = false;
    st.error = errors.join(" · ");
    pending.value = pending.value.filter((x) => !done.has(x.id));
    loadDecided();
    reviewChanged();
  }
}

async function reject(p: Proposal) {
  cardErrors.value[p.id] = "";
  cardBusy.value[p.id] = true;
  try {
    const res = await fetch(`${BASE}/api/proposals/${p.id}/reject`, { method: "POST" });
    if (res.ok) {
      pending.value = pending.value.filter((x) => x.id !== p.id);
      loadDecided();
      reviewChanged();
    } else {
      const b = await res.json().catch(() => null);
      cardErrors.value[p.id] = b?.detail || t("common.error");
    }
  } catch {
    cardErrors.value[p.id] = t("common.connection_failed");
  } finally {
    cardBusy.value[p.id] = false;
  }
}

// the backend stores confidence as 0-100 (ExtractionResult), not 0-1
function confidencePct(c: number | null): string {
  return c === null || c === undefined ? "" : `${Math.round(c)}%`;
}

// ---------------------------------------------------------------- the sections of Review
interface Doc { id: number; title: string; created?: string; original?: { path: string } }
const docs = ref<Doc[] | null>(null);
const docsFailed = ref(false);
async function loadDocs() {
  try {
    const res = await fetch(`${BASE}/api/hm/items/document?limit=200`);
    if (!res.ok) throw new Error(String(res.status));
    docs.value = (await res.json()).items;
    docsFailed.value = false;
  } catch { docsFailed.value = true; }
}
async function removeDoc(d: Doc) {
  const res = await fetch(`${BASE}/api/hm/items/document/${d.id}`, { method: "DELETE" }).catch(() => null);
  if (res?.ok) docs.value = docs.value?.filter((x) => x.id !== d.id) ?? null; else docsFailed.value = true;
}
const waiting = computed(() => messages.value.length + schedules.value.length + singles.value.length);
const NAMES = { waiting: "review.show_waiting", decided: "review.show_decided", documents: "review.show_documents", changes: "review.source_history" };
const choice = (key: keyof typeof NAMES) => ({ key, label: t(NAMES[key]), on: kept.view === key, act: () => { kept.view = key; } });
useBars(() => ({
  context: kept.view === "waiting" ? (pendingLoading.value ? "" : t("review.n_waiting", { count: waiting.value })) : t(NAMES[kept.view]),
  options: [choice("waiting"), choice("decided"), choice("documents"), null, choice("changes")],
  add: { label: t("review.add_title"), act: uploadOriginal },
}));
watch(() => kept.view, (v) => { if (v === "documents") void loadDocs(); }, { immediate: true });

/** A proposal in one line: its wall clock as the document says it, and its place. */
function summary(p: Proposal): string {
  const say = (v: string | null, options: Intl.DateTimeFormatOptions) => (v ? formatWith(v.slice(0, 16) + (v.length > 10 ? "Z" : "T00:00Z"), getLocale(), { ...options, timeZone: "UTC" }) : "");
  const day: Intl.DateTimeFormatOptions = { weekday: "short", day: "numeric", month: "long" }, clock: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  const from = p.kind === "event" ? p.item.dtstart : p.item.due_date, to = p.kind === "event" ? p.item.dtend : null;
  if (!from) return p.item.location || t("tasks.no_date");
  const same = !!to && to.slice(0, 10) === from.slice(0, 10);
  const time = p.item.all_day ? "" : say(from, clock) + (same ? ` – ${say(to, clock)}` : "");
  const last = to && !same ? ` – ${say(to, p.item.all_day ? day : { ...day, ...clock })}` : "";
  return [say(from, day), time + last, p.item.location].filter(Boolean).join(", ");
}

const again = () => { void loadPending(); };
onMounted(() => {
  window.addEventListener("hmbi:review-changed", again);
  void Promise.all([loadMessages(), loadPending(), loadDecided(), loadHistory()]);
});
onBeforeUnmount(() => window.removeEventListener("hmbi:review-changed", again));
</script>

<template>
  <div class="view">
    <div v-if="kept.view === 'waiting'" class="view-content">
      <p v-if="pendingFailed || messagesError" class="error" role="alert">{{ messagesError || t("common.connection_failed") }}
        <button type="button" class="btn" @click="refreshReview">{{ t("common.retry") }}</button></p>
      <div v-else-if="pendingLoading && !pending.length" class="wait" aria-hidden="true"><i v-for="n in 3" :key="n"></i></div>
      <div v-else-if="!pending.length && !messages.length" class="empty">
        <p>{{ t("review.pending_empty") }}</p>
        <button type="button" class="btn-primary" @click="uploadOriginal">{{ t("review.add_title") }}</button>
      </div>
      <SourceMessageCard v-for="message in messages" :key="message.config_id + ':' + message.message_id"
        :message="message" @changed="refreshReview" @upload="uploadOriginal" />

      <div class="proposal-list">
        <section v-for="g in schedules" :key="g.key" class="card proposal-card schedule-card">
          <div class="proposal-head">
            <span class="kind-badge">{{ t("review.kind_schedule") }}</span>
            <span class="provider-badge" :class="{ hosted: g.rows[0].hosted }">{{ t("review.read_by", { provider: g.rows[0].provider, model: g.rows[0].model }) }}</span>
          </div>
          <p class="muted">{{ t("review.schedule_hint", { count: g.rows.length }) }}</p>
          <p v-if="g.ref" class="muted source-line">{{ t("review.source") }}: {{ g.ref }}</p>
          <div v-if="scheduleState[g.key].error" class="error" role="alert">{{ scheduleState[g.key].error }}</div>
          <ul class="schedule-rows">
            <li v-for="p in g.rows" :key="p.id" :class="{ skipped: scheduleState[g.key].skip[p.id] }">
              <label class="checkbox-label">
                <input type="checkbox" :checked="!scheduleState[g.key].skip[p.id]"
                  :aria-label="t('review.schedule_keep', { title: p.item.title })"
                  @change="scheduleState[g.key].skip[p.id] = !($event.target as HTMLInputElement).checked" />
                <span class="schedule-day">{{ dayName(p) }}</span>
                <span class="schedule-time">{{ hours(p) }}</span>
              </label>
              <input v-if="openSchedule[g.key]" v-model="p.item.title" type="text" :aria-label="t('events.title')" />
              <span v-else class="schedule-title">{{ p.item.title }}</span>
            </li>
          </ul>
          <div class="form-row">
            <div class="form-group">
              <label>{{ t("review.schedule_from") }}</label>
              <EuropeanDateTime v-model="scheduleState[g.key].from" :label="t('review.schedule_from')" date-only required />
            </div>
            <div class="form-group">
              <label>{{ t("review.schedule_until") }}</label>
              <EuropeanDateTime v-model="scheduleState[g.key].until" :label="t('review.schedule_until')" date-only />
              <small class="muted">{{ t("review.schedule_until_hint") }}</small>
            </div>
          </div>
          <div class="btn-row">
            <button class="btn-primary" :disabled="scheduleState[g.key].busy || !scheduleState[g.key].from" @click="decideSchedule(g, true)">{{ t("review.schedule_accept") }}</button>
            <button type="button" class="btn" :aria-expanded="!!openSchedule[g.key]" @click="openSchedule[g.key] = !openSchedule[g.key]">{{ t("common.edit") }}</button>
            <button class="btn" :disabled="scheduleState[g.key].busy" @click="decideSchedule(g, false)">{{ t("review.schedule_reject") }}</button>
          </div>
        </section>
        <component :is="p.source_change ? 'details' : 'div'" v-for="p in singles" :key="p.id" class="card proposal-card" :class="{ folditem: !!p.source_change }">
          <summary v-if="p.source_change">
            <span>{{ actionText(p.source_change.action) }} · {{ p.item.title || t("review.source_change") }}</span>
            <span class="fold-sub">{{ t("sources.ai_status_review") }}</span>
          </summary>
          <div class="proposal-body" :class="{ 'fold-body': !!p.source_change }">
          <div class="proposal-head">
            <span class="kind-badge" :class="p.kind">{{ p.kind === "event" ? t(p.item.closing ? "review.kind_closing" : "review.kind_event") : t("review.kind_task") }}</span>
            <span v-if="wholeDays(p)" class="muted">{{ p.item.description }}</span>
            <span v-else class="provider-badge" :class="{ hosted: p.hosted }">{{ t("review.read_by", { provider: p.provider, model: p.model }) }}</span>
            <span v-if="p.item.confidence !== null && p.item.confidence !== undefined" class="muted confidence">
              {{ t("review.confidence") }}: {{ confidencePct(p.item.confidence) }}
            </span>
          </div>
          <p v-if="p.source_type && !wholeDays(p)" class="muted source-line">{{ t("review.source") }}: {{ p.source_type }}{{ p.source_ref ? ` · ${p.source_ref}` : "" }}</p>

          <div v-if="cardErrors[p.id]" class="error">{{ cardErrors[p.id] }}</div>

          <template v-if="p.source_change">
            <p v-if="p.item.reason" class="source-reason">{{ reasonText(p.item.reason) }}</p>
            <ul v-if="p.source_change.uncertainties.length" class="source-uncertainties">
              <li v-for="(reason, index) in p.source_change.uncertainties" :key="index">{{ reason }}</li>
            </ul>
            <p v-if="p.source_change.target" class="muted">{{ t("review.target") }}: {{ p.source_change.target }}</p>
            <dl v-if="Object.keys(p.source_change.patch).length" class="change-fields">
              <template v-for="(value, key) in p.source_change.patch" :key="key">
                <dt>{{ fieldLabel(String(key)) }}</dt><dd>{{ fieldValue(value, String(key), p.item.timezone) }}</dd>
              </template>
            </dl>
            <p class="muted">{{ t("review.evidence") }}</p>
            <blockquote v-for="(span, index) in p.evidence" :key="index" class="evidence">{{ span.quote }}</blockquote>
            <p v-if="!p.item.manual_review || p.item.reason" class="muted">{{ t("review.source_edit_hint") }}</p>
            <div class="btn-row">
              <button v-if="p.item.manual_review && !p.item.reason" class="btn-primary" :disabled="cardBusy[p.id]" @click="accept(p, $event)">{{ t("review.accept") }}</button>
              <router-link class="btn" :to="p.event_id ? `/events/${p.event_id}/edit` : '/'">{{ t("review.open_calendar") }}</router-link>
              <button class="btn" :disabled="cardBusy[p.id]" @click="reject(p)">{{ t("review.reject") }}</button>
            </div>
          </template>
          <template v-else-if="wholeDays(p)">
            <p class="closing-line"><strong>{{ p.item.title }}</strong> {{ span(p) }}</p>
            <p class="muted">{{ t("review.closing_hint") }}</p>
            <div class="btn-row">
              <button class="btn-primary" :disabled="cardBusy[p.id]" @click="accept(p, $event)">{{ t("review.accept") }}</button>
              <button class="btn" :disabled="cardBusy[p.id]" @click="reject(p)">{{ t("review.reject") }}</button>
            </div>
          </template>
          <template v-else>
          <p v-if="!editing[p.id]" class="closing-line"><strong>{{ p.item.title }}</strong><br />{{ summary(p) }}</p>
          <div v-else class="edit-form">
          <div class="form-group">
            <label>{{ t("events.title") }}</label>
            <input v-model="p.item.title" type="text" />
          </div>

          <template v-if="p.kind === 'event'">
            <div class="form-row">
              <div class="form-group">
                <label>{{ t("events.start") }}</label>
                <EuropeanDateTime v-model="p.item.dtstart" :label="t('events.start')" required />
                <small v-if="p.item.timezone" class="muted">{{ p.item.timezone }}</small>
              </div>
              <div class="form-group">
                <label>{{ t("events.end") }}</label>
                <EuropeanDateTime v-model="p.item.dtend" :label="t('events.end')" />
              </div>
            </div>
            <div class="form-row">
              <div class="form-group">
                <label>{{ t("events.location") }}</label>
                <input v-model="p.item.location" type="text" />
              </div>
              <label class="checkbox-label">
                <input type="checkbox" v-model="p.item.all_day" />
                <span>{{ t("events.all_day") }}</span>
              </label>
            </div>
          </template>
          <template v-else>
            <div class="form-group">
              <label>{{ t("tasks.due_date") }}</label>
              <EuropeanDateTime v-model="p.item.due_date" :label="t('tasks.due_date')" />
            </div>
          </template>

          <div class="form-group">
            <label>{{ t("events.description") }}</label>
            <textarea v-model="p.item.description" rows="2"></textarea>
          </div>
          </div>

          <div class="btn-row">
            <button class="btn-primary" :disabled="cardBusy[p.id]" @click="accept(p, $event)">{{ t("review.accept") }}</button>
            <button type="button" class="btn" :aria-expanded="!!editing[p.id]" @click="editing[p.id] = !editing[p.id]">{{ t("common.edit") }}</button>
            <button class="btn" :disabled="cardBusy[p.id]" @click="reject(p)">{{ t("review.reject") }}</button>
          </div>
          </template>
          </div>
        </component>
      </div>

    </div>

    <div v-else-if="kept.view === 'decided'" class="view-content">
          <p v-if="!decided.length" class="muted">{{ t("review.decided_empty") }}</p>
          <template v-for="p in decided" :key="p.id">
            <details v-if="p.source_change" class="folditem">
              <summary><span>{{ actionText(p.source_change.action) }} · {{ p.item.title || t("review.source_change") }}</span><span class="fold-sub">{{ t("review.status_rejected") }}</span></summary>
              <div class="fold-body">
                <p v-if="p.item.reason">{{ reasonText(p.item.reason) }}</p>
                <blockquote v-for="(span, index) in p.evidence" :key="index" class="evidence">{{ span.quote }}</blockquote>
              </div>
            </details>
            <div v-else class="decided-row">
              <span class="status-badge" :class="p.status === 'accepted' ? 'available' : 'unavailable'">
                {{ p.status === "accepted" ? t("review.status_accepted") : t("review.status_rejected") }}
              </span>
              <span class="decided-title">{{ p.item.title }}</span>
            </div>
          </template>
    </div>

    <div v-else-if="kept.view === 'documents'" class="view-content">
      <p v-if="docsFailed" class="error" role="alert">{{ t("common.connection_failed") }} <button type="button" class="btn" @click="loadDocs">{{ t("common.retry") }}</button></p>
      <p v-else-if="docs && !docs.length" class="muted">{{ t("review.documents_empty") }}</p>
      <div v-for="d in docs ?? []" :key="d.id" class="card doc">
        <a v-if="d.original" :href="BASE + '/' + d.original.path.replace(/^\//, '')" target="_blank" rel="noopener">{{ d.title }}</a>
        <span v-else>{{ d.title }}</span>
        <ConfirmDelete :question="t('review.document_delete')" @confirm="removeDoc(d)" />
      </div>
    </div>

    <div v-else class="view-content source-history">
          <p v-if="historyError" class="error" role="alert">{{ historyError }}</p>
          <p v-if="!history.length" class="muted">{{ t("review.history_empty") }}</p>
          <details v-for="op in history" :key="op.id" class="folditem">
            <summary>
              <span>{{ actionText(op.action) }} · {{ op.after?.title || op.before?.title || t("review.source_change") }}</span>
              <span class="fold-sub">{{ op.undone_at ? t("review.undone") : t("review.status_accepted") }}</span>
            </summary>
            <div class="fold-body">
              <p class="muted">{{ formatDateTime(op.applied_at, getLocale()) }}</p>
              <p class="muted">{{ t("review.evidence") }}</p>
              <blockquote v-for="(span, index) in op.evidence" :key="index" class="evidence">{{ span.quote }}</blockquote>
              <p class="muted">{{ t("review.undo_hint") }}</p>
              <div class="btn-row">
                <button v-if="!op.undone_at && op.event_id && isLatest(op)" class="btn" :disabled="undoBusy !== null" @click="undo(op)">{{ t("review.undo") }}</button>
                <router-link v-if="op.event_id" class="btn" :to="`/events/${op.event_id}/edit`">{{ t("review.open_calendar") }}</router-link>
              </div>
            </div>
          </details>
    </div>
  </div>
</template>

<style scoped>
.view { padding: var(--space-4) 0; max-width: 760px; margin: 0 auto; }
.empty { padding: 20vh 0 0; text-align: center; color: var(--text-muted); }
.wait i { display: block; height: 128px; margin-bottom: var(--space-3); border-radius: var(--radius); background: var(--bg-sunken); }
.edit-form { display: flex; flex-direction: column; gap: var(--space-3); }
.doc { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); padding: var(--space-2) var(--space-3); }
.doc > a, .doc > span:first-child { flex: 1 1 12rem; min-width: 0; min-height: 44px; display: flex; align-items: center; overflow-wrap: anywhere; }
.view-content { display: flex; flex-direction: column; gap: var(--space-4); }


.muted { color: var(--text-faint); font-size: var(--text-sm); }
.saved { color: var(--success); font-size: var(--text-sm); }
.error { padding: var(--space-2) var(--space-3); background: var(--danger-bg); color: var(--danger); border-radius: var(--radius); font-size: var(--text-sm); }

.form-group { display: flex; flex-direction: column; gap: var(--space-1); }
.form-group label { font-size: var(--text-sm); font-weight: 500; }
.form-row { display: flex; gap: var(--space-4); flex-wrap: wrap; }
.form-row .form-group { flex: 1; min-width: 160px; }
input, select, textarea { padding: var(--space-2) var(--space-3); border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg); color: var(--text); font-size: var(--text-md); box-sizing: border-box; width: 100%; }
textarea { resize: vertical; font-family: inherit; }
.checkbox-label { display: flex; align-items: center; gap: var(--space-2); font-size: var(--text-sm); }
.checkbox-label input { width: auto; }
.form-row > .checkbox-label { align-self: end; min-height: 44px; }

.proposal-list { display: flex; flex-direction: column; gap: var(--space-3); }
.schedule-rows { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--space-2); }
.schedule-rows li { display: flex; flex-wrap: wrap; gap: var(--space-2); align-items: center; }
.schedule-rows li > input[type="text"] { flex: 1 1 10rem; width: auto; min-width: 0; }
.schedule-title { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.schedule-rows li.skipped input[type="text"], .schedule-rows li.skipped .schedule-title { text-decoration: line-through; color: var(--text-faint); }
.schedule-day { min-width: 2.5rem; font-weight: 600; }
.schedule-time { min-width: 6.5rem; font-variant-numeric: tabular-nums; color: var(--text-muted); }
.proposal-card { padding: var(--space-4); display: flex; flex-direction: column; gap: var(--space-2); }
.proposal-head { display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap; }
.kind-badge { padding: 0.1rem var(--space-2); border-radius: 9999px; font-size: var(--text-xs); font-weight: 600; background: var(--accent-quiet); color: var(--accent-text); }
.kind-badge.task { background: var(--bg-hover); color: var(--text); }
.provider-badge { padding: 0.1rem var(--space-2); border-radius: 9999px; font-size: var(--text-xs); font-weight: 600; background: var(--success-bg); color: var(--success); }
.provider-badge.hosted { background: var(--danger-bg); color: var(--danger); }
.confidence { margin-left: auto; }
.source-line, .closing-line { margin: 0; }

.btn-row { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.decided-row { display: flex; align-items: center; gap: var(--space-2); font-size: var(--text-sm); }
.decided-title { color: var(--text-muted); }
.status-badge { padding: 0.1rem var(--space-2); border-radius: 9999px; font-size: var(--text-xs); font-weight: 600; }
.status-badge.available { background: var(--success-bg); color: var(--success); }
.status-badge.unavailable { background: var(--danger-bg); color: var(--danger); }
</style>

<style scoped>
.evidence { margin: 0; padding: var(--space-3); border-left: 3px solid var(--border); white-space: pre-wrap; overflow-wrap: anywhere; }
.source-reason { color: var(--text); }
.source-uncertainties { margin: 0; padding-left: var(--space-4); overflow-wrap: anywhere; }
.proposal-card h2 { font-size: var(--text-md); margin: var(--space-2) 0; }
.change-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: var(--space-2); margin: 0; }
.change-fields dt { color: var(--text-faint); }
.change-fields dd { margin: 0; overflow-wrap: anywhere; }
.proposal-card.folditem { padding: 0; display: block; }
.proposal-body { display: flex; flex-direction: column; gap: var(--space-2); }
.proposal-list summary > span:first-child, .source-history summary > span:first-child { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.proposal-list .fold-sub, .source-history .fold-sub { flex-shrink: 0; }
</style>
