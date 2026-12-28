// The glyphs HMbi draws. The shared vocabulary is the kit's (vendor/icons.js,
// vendored byte-identical, checked by hmkit tools/design-check); this file adds
// only what is HMbi's subject matter - an appointment, a reminder, a place -
// which blocks/ui.md says stays with the app. Same idiom as the set: filled,
// currentColor, 24x24, Material Symbols shapes.
//
// A local name must never shadow a key in the set: a local `warning` beside the
// vendored one is the drift again with an adopted file sitting next to it.
// tests/test_stage_c.py asserts that.
// @ts-ignore - plain ES module, no types shipped with it
import { ICONS } from "./vendor/icons.js";

export const LOCAL: Record<string, string> = {
  // event: a calendar page with rings and a day marked. Material `event`.
  event:
    '<path d="M7 2h2v2h6V2h2v2h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2zM5 9v11h14V9zm8 4h4v4h-4z"/>',
  // reminder: a bell. Material `notifications`. Not an alarm clock: the
  // reminder is the message that arrives, not the time it is set for.
  reminder:
    '<path d="M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2zm6-6V11c0-3.1-1.6-5.6-4.5-6.3V4a1.5 1.5 0 0 0-3 0v.7C7.6 5.4 6 7.9 6 11v5l-2 2v1h16v-1z"/>',
  // place: a map pin. Material `location_on`.
  place:
    '<path d="M12 2a7 7 0 0 0-7 7c0 5.2 7 13 7 13s7-7.8 7-13a7 7 0 0 0-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z"/>',
  // back: an arrow pointing left. Material `arrow_back`.
  back: '<path d="M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z"/>',
  // prev / next: chevrons for stepping a period. Material `chevron_left/right`.
  prev: '<path d="M15.4 7.4 14 6l-6 6 6 6 1.4-1.4L10.8 12z"/>',
  next: '<path d="M8.6 7.4 10 6l6 6-6 6-1.4-1.4 4.6-4.6z"/>',
  // today: a calendar page with the current day marked. Material `today`.
  today:
    '<path d="M19 4h-1V2h-2v2H8V2H6v2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2zm0 16H5V10h14zM7 12h5v5H7z"/>',
};

export function glyph(name: string, size = 20): string {
  const body = (ICONS as Record<string, string>)[name] ?? LOCAL[name];
  if (!body) return "";
  return (
    `<svg class="ic" viewBox="0 0 24 24" width="${size}" height="${size}"` +
    ` fill="currentColor" aria-hidden="true" focusable="false">${body}</svg>`
  );
}
