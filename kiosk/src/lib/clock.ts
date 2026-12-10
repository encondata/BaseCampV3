/** The kiosk's times, all on a 24-hour clock with a leading zero
 *  (07:04, 13:05, 00:00), never AM/PM. */

const H23 = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' } as const;

/** The time column of the kiosk's scan lists (Scanning, Enroll, Containers,
 *  Trucks, Printing Station): the scan's local time with seconds
 *  (13:05:09, never 01:05:09 PM). */
export function scanTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { ...H23, second: '2-digit' });
}

/** A local time as HH:MM (14:02): Time Clock punches and its header clock,
 *  "synced 14:02" on Kiosk Setup and Settings. */
export function clockTime(at: string | Date): string {
  return new Date(at).toLocaleTimeString(undefined, H23);
}

/** The local date, then the time with seconds ("12/10/2026, 13:05:09"):
 *  the footer and top-bar hovers, the Edge panel, Local data's syncedAt. */
export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    year: 'numeric', month: 'numeric', day: 'numeric', ...H23, second: '2-digit',
  });
}
