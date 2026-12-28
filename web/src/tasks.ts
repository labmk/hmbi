// The task lists and how they are shown, kept for the tab: a section comes back as it was left.
import { reactive } from "vue";

export interface Task { id: number; title: string; due_date: string | null; completed: boolean }
export const kept = reactive({
  open: null as Task[] | null, closed: null as Task[] | null, done: false, byName: false,
});
