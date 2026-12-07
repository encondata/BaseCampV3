// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DEFAULT_SYSTEM_STATUS, appOn, getSystemStatus, learningOn } from './systemStatus';

afterEach(() => vi.unstubAllGlobals());

describe('getSystemStatus', () => {
  it('fetches /system/status without auth and returns the body', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      read_only: true, read_only_message: 'Cutover', workers_paused: false, banner: 'Hi',
    })));
    vi.stubGlobal('fetch', fetchMock);
    const status = await getSystemStatus();
    expect(status).toEqual({ read_only: true, read_only_message: 'Cutover',
                             workers_paused: false, banner: 'Hi' });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit?];
    expect(url).toMatch(/\/system\/status$/);
    expect(init?.headers).toBeUndefined();
  });
  it('throws on a non-2xx so the provider keeps its last value', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('x', { status: 500 })));
    await expect(getSystemStatus()).rejects.toThrow();
    expect(DEFAULT_SYSTEM_STATUS.read_only).toBe(false);
  });
});

describe('learningOn', () => {
  it('is false until the status says Learning runs: defaults, no apps, or learn false', () => {
    expect(learningOn(DEFAULT_SYSTEM_STATUS)).toBe(false);
    expect(learningOn({ ...DEFAULT_SYSTEM_STATUS, apps: undefined })).toBe(false);
    expect(learningOn({ ...DEFAULT_SYSTEM_STATUS, apps: { wiki: true, kiosk: true, learn: false } })).toBe(false);
  });
  it('is true only for an explicit learn: true', () => {
    expect(learningOn({ ...DEFAULT_SYSTEM_STATUS, apps: { wiki: false, kiosk: false, learn: true } })).toBe(true);
  });
  it('leaves the other apps on when apps is missing', () => {
    expect(appOn(DEFAULT_SYSTEM_STATUS, 'wiki')).toBe(true);
    expect(appOn({ ...DEFAULT_SYSTEM_STATUS, apps: undefined }, 'wiki')).toBe(true);
  });
});
