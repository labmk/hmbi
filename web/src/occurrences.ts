// The calendar's events, kept while the app is open. The rows of /api/events carry a recurring
// event once, at its first date, so the calendar draws expanded occurrences. They are read in
// pieces of two whole months, inside the endpoint's 62 days, and kept for a few minutes: the days a
// swipe brings in are already filled, and coming back from a form shows the calendar at once.
import { ref } from "vue";
import { BASE } from "./base";
import { dayKey, fromKey } from "./calendar";

const FRESH = 5 * 60 * 1000;
interface Piece { rows: any[]; at: number }
export const pieces = ref<Record<string, Piece>>({});
const reading = new Map<string, Promise<boolean>>();
let round = 0;

export function piecesFor(from: Date, to: Date): string[] {
  const out: string[] = [];
  for (let d = new Date(from.getFullYear(), from.getMonth() & ~1, 1); d <= to; d = new Date(d.getFullYear(), d.getMonth() + 2, 1)) {
    out.push(dayKey(d));
  }
  return out;
}

export function readPiece(key: string): Promise<boolean> {
  const have = pieces.value[key];
  if (have && Date.now() - have.at < FRESH) return Promise.resolve(true);
  const running = reading.get(key);
  if (running) return running;
  const mine = round;
  const first = fromKey(key), last = new Date(first.getFullYear(), first.getMonth() + 2, 1);
  const p = (async () => {
    try {
      const res = await fetch(`${BASE}/api/occurrences?from=${key}T00:00&to=${dayKey(last)}T00:00`);
      if (!res.ok) return false;
      const rows = await res.json();
      // An answer asked for before a move would put the event back. The same rows again change
      // nothing, so the columns are not drawn anew under a swipe.
      if (mine === round) {
        const old = pieces.value[key];
        if (old && JSON.stringify(old.rows) === JSON.stringify(rows)) old.at = Date.now();
        else pieces.value = { ...pieces.value, [key]: { rows, at: Date.now() } };
      }
      return true;
    } catch {
      return false;
    }
  })();
  reading.set(key, p);
  void p.then(() => { if (reading.get(key) === p) reading.delete(key); });
  return p;
}

/** What is kept is old: it stays drawn until it has been read again. */
export function outdate(): void {
  round++;
  reading.clear();
  for (const p of Object.values(pieces.value)) p.at = 0;
}
