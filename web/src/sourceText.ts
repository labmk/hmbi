// Words for the values a mixed source reports (hmbi#60). Every key is a
// literal t() call so tests/test_stage_c.py can see it exists; an unknown
// value from a newer server falls back to a general word, never a raw key.
import t from "./i18n";

export function moduleText(module: string): string {
  switch (module) {
    case "timetable": return t("sources.module_timetable");
    case "exams": return t("sources.module_exams");
    case "homework": return t("sources.module_homework");
    case "letters": return t("sources.module_letters");
    default: return t("sources.module");
  }
}

export function actionText(action: string | undefined): string {
  switch (action) {
    case "create": return t("review.action_create");
    case "update": return t("review.action_update");
    case "cancel": return t("review.action_cancel");
    default: return t("review.source_change");
  }
}

export function reasonText(reason: string): string {
  switch (reason) {
    case "unknown_target": return t("review.reason_unknown_target");
    case "ambiguous_target": return t("review.reason_ambiguous_target");
    case "structured_owned": return t("review.reason_structured_owned");
    case "human_edited": return t("review.reason_human_edited");
    case "recurrence": return t("review.reason_recurrence");
    case "missing_evidence": return t("review.reason_missing_evidence");
    case "explicit_cancel_required": return t("review.reason_explicit_cancel_required");
    case "empty_patch": return t("review.reason_empty_patch");
    case "missing_fields": return t("review.reason_missing_fields");
    case "ambiguous_date": return t("review.reason_ambiguous_date");
    case "invalid_date": return t("review.reason_invalid_date");
    case "cancelled_target": return t("review.reason_cancelled_target");
    case "conflicting_operations": return t("review.reason_conflicting_operations");
    default: return t("review.reason_uncertain");
  }
}

export function aiStatusText(status: string | undefined): string {
  switch (status || "off") {
    case "off": return t("sources.ai_status_off");
    case "ready": return t("sources.ai_status_ready");
    case "ok": return t("sources.ai_status_ok");
    case "blocked": return t("sources.ai_status_blocked");
    case "processing": return t("sources.ai_status_processing");
    case "review": return t("sources.ai_status_review");
    case "paused": return t("sources.ai_status_paused");
    default: return t("sources.ai_status_error");
  }
}

export function aiErrorText(error: string): string {
  switch (error) {
    case "revision_conflict": return t("sources.ai_error_revision_conflict");
    case "settings_changed": return t("sources.ai_error_settings_changed");
    case "incomplete_message": return t("sources.ai_error_incomplete_message");
    case "detail_refused": return t("sources.ai_error_detail_refused");
    case "missing_context": return t("sources.ai_error_missing_context");
    case "account_disabled": return t("sources.ai_error_account_disabled");
    default: return t("sources.ai_error_provider_or_output");
  }
}
