/** The time column of the kiosk's scan lists (Scanning, Enroll, Containers,
 *  Trucks, Printing Station): the scan's local time with seconds, on a
 *  24-hour clock (13:05:09, never 01:05:09 PM). */
export function scanTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
}
