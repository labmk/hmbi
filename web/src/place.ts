// Back means the place you left (hmkit design/webapp.md §7, hmbi#18).
// The days on screen live in the calendar's URL (?mode=&d=), so a reload and a shared link keep
// them; the hours' scroll offset and the section a page was opened from live only here, for the tab.
import { reactive } from "vue";

export const calendarPlace = reactive({
  path: "/",
  gridY: null as number | null,   // the hours' own scroll; null opens them at 8:00
});

export type Section = "calendar" | "tasks" | "review";
export const place = reactive({ section: "calendar" as Section });

/** Where Back leads: `from` is the section the page was opened from, as it was. */
export function backTarget(back: string): string {
  if (back !== "from") return back === "/" ? calendarPlace.path : back;
  return place.section === "calendar" ? calendarPlace.path : `/${place.section}`;
}
