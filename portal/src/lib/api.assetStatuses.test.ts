// @vitest-environment jsdom
/** listAssetStatuses carries the picker surface; surfaceForSubType maps a
 *  device sub type to its kiosk surface (same as the API's surface_for_sub_type). */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { listAssetStatuses, surfaceForSubType } from './api';

const SESSION = {
  status: 'ok', access_token: 'tok', expires_in: 900, session_expires_at: '2030-01-01T00:00:00Z',
  person: { id: 'p1' }, roles: [], must_change_password: false, preferences: {},
  perms: {}, max_rank: 0, scope: { global: true, client_ids: [], partner_ids: [] },
  password_min_length: 8,
  totp: { enrolled: false, enrolled_at: null, required: false, backup_codes_remaining: 0 },
};

function mockFetch() {
  const fn = vi.fn(async (url: string) => (String(url).includes('/auth/refresh')
    ? new Response(JSON.stringify(SESSION), { status: 200, headers: { 'Content-Type': 'application/json' } })
    : new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } })));
  vi.stubGlobal('fetch', fn);
  return () => fn.mock.calls.map(([u]) => String(u)).filter((u) => !u.includes('/auth/refresh'));
}

beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => vi.unstubAllGlobals());

it('listAssetStatuses passes the surface', async () => {
  const urls = mockFetch();
  await listAssetStatuses('portal');
  await listAssetStatuses('any');
  await listAssetStatuses();
  const [a, b, c] = urls().map((u) => new URL(u));
  expect(a.pathname).toBe('/status-values');
  expect(a.searchParams.get('record_type')).toBe('asset');
  expect(a.searchParams.get('surface')).toBe('portal');
  expect(b.searchParams.get('surface')).toBe('any');
  expect(c.searchParams.has('surface')).toBe(false);
});

it('surfaceForSubType matches the API mapping', () => {
  for (const t of ['web', 'laptop', 'pi']) expect(surfaceForSubType(t)).toBe('kiosk_web');
  for (const t of ['android', 'zebra', 'ios']) expect(surfaceForSubType(t)).toBe('kiosk_app');
  expect(surfaceForSubType(null)).toBeUndefined();
  expect(surfaceForSubType(undefined)).toBeUndefined();
  expect(surfaceForSubType('mystery')).toBeUndefined();
});
