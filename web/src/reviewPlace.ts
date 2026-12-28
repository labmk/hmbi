// Which part of Review is open, kept for the tab: the section comes back as it was left.
import { reactive } from "vue";

export const reviewKept = reactive({ view: "waiting" as "waiting" | "decided" | "documents" | "changes" });
