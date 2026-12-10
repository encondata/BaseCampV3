import { describe, expect, it } from 'vitest';

import { clockTime, dateTime, scanTime } from './clock';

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

describe('clockTime', () => {
  it('shows an afternoon time as HH:MM on a 24-hour clock', () => {
    expect(clockTime(at(14, 2, 30))).toBe('14:02');
  });

  it('keeps the leading zero in the morning and at midnight', () => {
    expect(clockTime(at(8, 2, 0))).toBe('08:02');
    expect(clockTime(at(0, 0, 59))).toBe('00:00');
  });

  it('takes a Date as well as an ISO string', () => {
    expect(clockTime(new Date(2026, 11, 10, 22, 0))).toBe('22:00');
  });
});

describe('dateTime', () => {
  it('is the local date, then the time on a 24-hour clock', () => {
    const iso = at(13, 5, 9);
    const text = dateTime(iso);
    expect(text).toContain(new Date(iso).toLocaleDateString());
    expect(text).toMatch(/ 13:05:09$/);
    expect(text).not.toMatch(/AM|PM/i);
  });

  it('keeps the leading zero in the morning', () => {
    expect(dateTime(at(7, 4, 3))).toMatch(/ 07:04:03$/);
  });
});
