// Dates to skip and extra dates, one a line: shown day first as everywhere, sent as the server's
// YYYY-MM-DD. A line that is neither goes out as typed, and the server says what is wrong with it.
export const showDays = (days: string[] | null | undefined) => (days ?? []).map((d) =>
  d.replace(/^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d:\d\d).*)?$/, (_, y, m, day, time) => `${day}.${m}.${y}${time ? ` ${time}` : ""}`)).join("\n");

export const readDays = (text: string) => text.split(/[\n,;]+/).map((x) => x.trim()).filter(Boolean).map((x) =>
  x.replace(/^(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d\d:\d\d))?$/, (_, day, m, y, time) =>
    `${y}-${m.padStart(2, "0")}-${day.padStart(2, "0")}${time ? `T${time}` : ""}`));
