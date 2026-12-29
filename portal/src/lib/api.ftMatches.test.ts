// @vitest-environment jsdom
/** The From-To column matches: reading a move's saved ones, and sending a version's with either
 *  upload as the `ft` form field, which is left out when there is nothing to send. */
import { afterEach, expect, it, vi } from 'vitest';

import {
  createMoveAssetImportJob, getFtMatches, uploadMoveSetupAssets, type FtMatches, type FtUpload,
} from './api';

const SESSION = {
  status: 'ok', access_token: 'tok', expires_in: 900, session_expires_at: '2030-01-01T00:00:00Z',
  person: { id: 'p1' }, roles: [], must_change_password: false, preferences: {},
  perms: {}, max_rank: 0, scope: { global: true, client_ids: [], partner_ids: [] },
  password_min_length: 8,
  totp: { enrolled: false, enrolled_at: null, required: false, backup_codes_remaining: 0 },
};

/** apiFetch refreshes the session first (no token yet): answer that, and give
 *  every other call `body`. Returns the non-refresh calls. */
function mockFetch(body: unknown, status = 200) {
  const json = (value: unknown, code: number) =>
    new Response(JSON.stringify(value), { status: code, headers: { 'Content-Type': 'application/json' } });
  const fn = vi.fn(async (url: string, _init?: RequestInit) =>
    (String(url).includes('/auth/refresh') ? json(SESSION, 200) : json(body, status)));
  vi.stubGlobal('fetch', fn);
  return () => fn.mock.calls.filter(([u]) => !String(u).includes('/auth/refresh')) as [string, RequestInit][];
}

const MATCHES: FtMatches = {
  columns: {
    'future rack': { header: 'Future Rack', target: 'destination_rack' },
    notes: { header: 'Notes', target: null },
  },
  last_targets: ['serial_number', 'destination_rack'], sheet: 'Servers', header_row: 3,
};
const FT: FtUpload = {
  header_row: 3, names: { 'Serial Number': null, 'Destination Rack': 'Future Rack' }, matches: MATCHES,
};
const FILE = new File(['x'], 'ft.xlsx');
const OPTIONS = { makeModelMode: 'fuzzy', generateSerials: true };

afterEach(() => vi.unstubAllGlobals());

it("reads a move's saved matches", async () => {
  const calls = mockFetch({ ...MATCHES, saved_at: '2026-12-28T15:00:00+00:00' });
  await expect(getFtMatches('m1')).resolves.toEqual({ ...MATCHES, saved_at: '2026-12-28T15:00:00+00:00' });
  expect(calls()[0][0]).toMatch(/\/initiatives\/m1\/assets\/ft-matches$/);
});

it('reads null for a move that has none, and fails with the code of the API', async () => {
  mockFetch(null);
  await expect(getFtMatches('m1')).resolves.toBeNull();
  mockFetch({ detail: { code: 'not_a_move' } }, 422);
  await expect(getFtMatches('m1')).rejects.toMatchObject({ status: 422, code: 'not_a_move' });
});

it.each([
  ['the move import', createMoveAssetImportJob, /\/initiatives\/x1\/assets\/import-jobs$/],
  ['the move setup', uploadMoveSetupAssets, /\/bulk\/move-setup\/x1\/assets$/],
])('sends the matches with %s, and no field without them', async (_name, send, url) => {
  const calls = mockFetch({ id: 'j1' });
  await send('x1', FILE, { ...OPTIONS, ft: FT });
  await send('x1', FILE, { ...OPTIONS, ft: null });
  await send('x1', FILE, OPTIONS);
  const forms = calls().map(([called, init]) => {
    expect(called).toMatch(url);
    return init.body as FormData;
  });
  expect(JSON.parse(forms[0].get('ft') as string)).toEqual(FT);
  expect(forms.map((f) => f.has('ft'))).toEqual([true, false, false]);
  for (const form of forms) {
    expect((form.get('file') as File).name).toBe('ft.xlsx');
    expect(form.get('make_model_mode')).toBe('fuzzy');
    expect(form.get('generate_serials')).toBe('true');
  }
});
