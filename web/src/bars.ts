// What a view puts into the shared bars (hmkit design/maui.md). The bars are drawn once, in
// App.vue; a view says what is on screen, how it can be shown, and what its corner button does.
import { onBeforeUnmount, shallowRef, ref, watchEffect } from "vue";

export interface Choice { key: string; label: string; on?: boolean; act: () => void }
export interface Bars {
  context: string;                              // P2: the line under the name
  options?: (Choice | null)[];                  // P3: null draws a line
  add?: { label: string; act: () => void };     // P8: the section's one action, instead of Tools
  main?: { label: string; act: () => void };    // P9
  step?: { prev: () => void; next: () => void };
}

const NONE: Bars = { context: "" };
export const bars = shallowRef<Bars>(NONE);
export const tucked = ref(false);               // B2: sections and corner step aside

export function useBars(make: () => Bars): void {
  let mine: Bars = NONE;
  watchEffect(() => { bars.value = mine = make(); });
  tucked.value = false;
  onBeforeUnmount(() => { if (bars.value === mine) bars.value = NONE; tucked.value = false; });
}
