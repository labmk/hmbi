// /api/reminders/due returns a ledger split into fired and upcoming entries.
// Calendar and wall need one list; the popup retains the two sections.
export function reminderItems(data: { fired?: any[]; upcoming?: any[] }): any[] {
  return [...(data.fired || []), ...(data.upcoming || [])].map(row => ({
    ...row, trigger_at: row.fire_at,
  }));
}
