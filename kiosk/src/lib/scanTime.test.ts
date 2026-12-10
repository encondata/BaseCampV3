import { describe, expect, it } from 'vitest';

import { scanTime } from './scanTime';

/** An ISO timestamp for a local wall-clock time on 2026-12-10. */
const at = (h: number, m: number, s: number) => new Date(2026, 11, 10, h, m, s).toISOString();

describe('scanTime', () => {
  it('shows an afternoon scan on a 24-hour clock', () => {
    expect(scanTime(at(13, 5, 9))).toBe('13:05:09');
  });

  it('keeps the leading zero in the morning, with no AM', () => {
    expect(scanTime(at(7, 4, 3))).toBe('07:04:03');
  });

  it('shows midnight as 00', () => {
    expect(scanTime(at(0, 0, 5))).toBe('00:00:05');
  });
});
