// @vitest-environment jsdom
/** The kiosk transport keeps the portal's session rules: token in memory
 *  only, single-flight refresh, one refresh-and-retry on 401 then the
 *  session-ended signal, login tagged client=kiosk. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import * as api from './api';

const SESSION = {
  access_token: 'tok1', expires_in: 900, session_expires_at: '2030-01-01T00:00:00Z',
  person: { id: 'p', first_name: 'A', last_name: 'B', preferred_name: null, display_name: 'A B',
            email: 'a@x', job_title: null, avatar_key: null, avatar_url: null },
  roles: ['worker'], must_change_password: false, preferences: {}, perms: { kiosk: { view: true } },
  max_rank: 10, scope: { global: false, client_ids: [], partner_ids: [] }, password_min_length: 8,
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
type Call = [string, RequestInit | undefined];

beforeEach(() => {
  api.clearLocalSession();
  window.__KIOSK_CONFIG__ = { apiUrl: 'http://api.test' };
});
afterEach(() => vi.unstubAllGlobals());

it('loginRequest posts client=kiosk with credentials and stores the token for apiFetch', async () => {
  const fetchMock = vi.fn(async () => json(SESSION));
  vi.stubGlobal('fetch', fetchMock);
  const data = await api.loginRequest('a@x', 'pw');
  expect(data.access_token).toBe('tok1');
  const [url, init] = fetchMock.mock.calls[0] as unknown as Call;
  expect(url).toBe('http://api.test/auth/login');
  expect(init?.credentials).toBe('include');
  expect(JSON.parse(String(init?.body))).toEqual({ email: 'a@x', password: 'pw', client: 'kiosk' });

  await api.apiFetch('/kiosk/heartbeat', { method: 'POST' });
  const [, second] = fetchMock.mock.calls[1] as unknown as Call;
  expect((second?.headers as Record<string, string>).Authorization).toBe('Bearer tok1');
  expect(fetchMock).toHaveBeenCalledTimes(2);        // no refresh while the token is fresh
  expect(api.getSessionExpiresAt()).toBe('2030-01-01T00:00:00Z');
});

it('loginRequest surfaces the API error code and status', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ detail: { code: 'kiosk_not_allowed' } }, 403)));
  await expect(api.loginRequest('a@x', 'pw')).rejects.toMatchObject({ code: 'kiosk_not_allowed', status: 403 });
});

it('network failures become ApiError network', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('offline'); }));
  await expect(api.loginRequest('a@x', 'pw')).rejects.toMatchObject({ code: 'network', status: 0 });
});

it('apiFetch refreshes once on 401, retries, and ends the session when refresh fails', async () => {
  const ended = vi.fn();
  const off = api.onSessionEnded(ended);
  const fetchMock = vi.fn(async (url: string) => {
    if (String(url).endsWith('/auth/login')) return json(SESSION);
    return json({ detail: { code: 'invalid_session' } }, 401);
  });
  vi.stubGlobal('fetch', fetchMock);
  await api.loginRequest('a@x', 'pw');
  const resp = await api.apiFetch('/x');
  expect(resp.status).toBe(401);
  const urls = fetchMock.mock.calls.map(([u]) => String(u));
  expect(urls).toEqual(['http://api.test/auth/login', 'http://api.test/x', 'http://api.test/auth/refresh?client=kiosk']);
  expect(ended).toHaveBeenCalledTimes(1);
  expect(api.getSessionExpiresAt()).toBeNull();
  off();
});

it('refreshSession is single-flight', async () => {
  let calls = 0;
  vi.stubGlobal('fetch', vi.fn(async () => {
    calls += 1;
    await new Promise((r) => setTimeout(r, 5));
    return json(SESSION);
  }));
  const [a, b] = await Promise.all([api.refreshSession(), api.refreshSession()]);
  expect(calls).toBe(1);
  expect(a?.access_token).toBe('tok1');
  expect(b?.access_token).toBe('tok1');
});

it('createPairRequest posts serial+name without credentials; pollPair sends the token, stores an approved session, and maps 404 to expired', async () => {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith('/kiosk/pair')) return json({ code: 'ABCD2345', poll_token: 'pt', link_url: 'http://p/link/ABCD2345', expires_at: '2030-01-01T00:00:00Z' }, 201);
    if (u.endsWith('/kiosk/pair/ABCD2345/poll')) {
      expect(JSON.parse(String(init?.body))).toEqual({ poll_token: 'pt' });
      expect(init?.credentials).toBe('include');
      return json({ status: 'approved', session: SESSION });
    }
    return json({ detail: { code: 'pair_not_found' } }, 404);
  });
  vi.stubGlobal('fetch', fetchMock);
  const created = await api.createPairRequest({ serial: 's', name: 'Dock 3' });
  expect(created.code).toBe('ABCD2345');
  expect(JSON.parse(String((fetchMock.mock.calls[0] as Call)[1]?.body))).toEqual({ serial: 's', name: 'Dock 3' });
  const polled = await api.pollPair('ABCD2345', 'pt');
  expect(polled.status).toBe('approved');
  expect(api.getSessionExpiresAt()).toBe('2030-01-01T00:00:00Z');
  const gone = await api.pollPair('ZZZZZZZZ', 'pt');
  expect(gone).toEqual({ status: 'expired', session: null });
});

it('pollPair throws on a forbidden token', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ detail: { code: 'pair_forbidden' } }, 403)));
  await expect(api.pollPair('ABCD2345', 'bad')).rejects.toMatchObject({ code: 'pair_forbidden' });
});

it('heartbeatRequest posts the body with the bearer and returns the registration state', async () => {
  const fetchMock = vi.fn(async (url: string) => {
    if (String(url).endsWith('/auth/login')) return json(SESSION);
    return json({ device_id: 'd', name: 'Dock 3', registration: 'none', token_expires_at: null });
  });
  vi.stubGlobal('fetch', fetchMock);
  await api.loginRequest('a@x', 'pw');
  const r = await api.heartbeatRequest({ serial: 's', name: 'Dock 3', mode: 'web', version: '0.1.0' });
  expect(r.registration).toBe('none');
  const [url, init] = fetchMock.mock.calls[1] as unknown as Call;
  expect(url).toBe('http://api.test/kiosk/heartbeat');
  expect(init?.method).toBe('POST');
  expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer tok1');
});

it('getSystemStatus fetches without auth', async () => {
  const fetchMock = vi.fn(async () => json({ read_only: true, read_only_message: 'Cutover', workers_paused: false, banner: null }));
  vi.stubGlobal('fetch', fetchMock);
  const s = await api.getSystemStatus();
  expect(s.read_only).toBe(true);
  expect((fetchMock.mock.calls[0] as unknown as Call)[0]).toBe('http://api.test/system/status');
});

it('cloud_sign_in_required keeps its own code and never ends the edge session', async () => {
  const ended = vi.fn();
  const off = api.onSessionEnded(ended);
  vi.stubGlobal('fetch', vi.fn(async (url: string) => (String(url).endsWith('/auth/login')
    ? json(SESSION)
    : json({ detail: { code: 'cloud_sign_in_required' } }, 403))));
  await api.loginRequest('a@x', 'pw');
  await expect(api.getSetupOptions()).rejects.toMatchObject({
    status: 403, code: 'cloud_sign_in_required',
  });
  expect(ended).not.toHaveBeenCalled();
  expect(api.CLOUD_SIGN_IN_TEXT).toBe('Sign in again while online to do this.');
  off();
});

it('maps the edge_offline code to the network error the screens already handle', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(
    JSON.stringify({ detail: { code: 'edge_offline' } }), { status: 503 })));
  await expect(api.getSetupOptions()).rejects.toMatchObject({ status: 0, code: 'network' });
});

// ── RFID reader setup (laptop edge) ─────────────────────────────────

it('the RFID helpers call the edge reader endpoints with the session token', async () => {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith('/auth/login')) return json(SESSION);
    if (u.endsWith('/edge/rfid/scan') && init?.method === 'POST') return json({ scan_id: 'sc1' });
    if (u.endsWith('/edge/rfid/scan')) {
      return json({ scan_id: 'sc1', state: 'done', probed: 3, total: 3, readers: [],
                    host: { ips: ['10.0.0.9'], fresh: true } });
    }
    if (u.endsWith('/edge/rfid/connect')) return json({ ip: '10.0.0.5', serial: 'S1' });
    if (u.endsWith('/edge/rfid/pair')) return json({ paired: true, reader: {}, endpoint_url: 'http://x/…' });
    if (u.endsWith('/edge/setup')) return json(null);
    return json({}, 404);
  });
  vi.stubGlobal('fetch', fetchMock);
  await api.loginRequest('a@x', 'pw');

  expect(await api.startReaderScan()).toEqual({ scan_id: 'sc1' });
  expect((await api.getReaderScan()).state).toBe('done');
  expect((await api.connectReader('10.0.0.5')).serial).toBe('S1');
  expect((await api.pairReader({ ip: '10.0.0.5', laptop_ip: '10.0.0.9', confirm_takeover: true })).paired)
    .toBe(true);
  expect(await api.getEdgeSetup()).toBeNull();

  const calls = fetchMock.mock.calls as unknown as Call[];
  const connect = calls.find(([u]) => String(u).endsWith('/edge/rfid/connect'))!;
  expect(connect[1]?.method).toBe('POST');
  expect(JSON.parse(String(connect[1]?.body))).toEqual({ ip: '10.0.0.5' });
  expect((connect[1]?.headers as Record<string, string>).Authorization).toBe('Bearer tok1');
  const pair = calls.find(([u]) => String(u).endsWith('/edge/rfid/pair'))!;
  expect(JSON.parse(String(pair[1]?.body)))
    .toEqual({ ip: '10.0.0.5', laptop_ip: '10.0.0.9', confirm_takeover: true });
});

it('a reader error keeps its code and the detail (name, message)', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(
    { detail: { code: 'reader_paired_elsewhere', name: 'Kiosk ABCD' } }, 409)));
  await expect(api.pairReader({ ip: '10.0.0.5' })).rejects.toMatchObject({
    status: 409, code: 'reader_paired_elsewhere', detail: { name: 'Kiosk ABCD' },
  });
});

it('submitKioskSetup passes station_type through', async () => {
  const fetchMock = vi.fn(async () => json({}));
  vi.stubGlobal('fetch', fetchMock);
  await api.submitKioskSetup({
    serial: 's', initiative_id: 'i', site_id: 'x', scan_status: 'k', station_type: 'rfid',
  });
  const [, init] = (fetchMock.mock.calls as unknown as Call[]).at(-1)!;
  expect(JSON.parse(String(init?.body)).station_type).toBe('rfid');
});

it('refreshSession posts to /auth/refresh?client=kiosk and a wrong_client 401 signs out', async () => {
  const fetchMock = vi.fn(async () => json({ detail: { code: 'wrong_client' } }, 401));
  vi.stubGlobal('fetch', fetchMock);
  expect(await api.refreshSession()).toBeNull();
  const [url, init] = fetchMock.mock.calls[0] as unknown as Call;
  expect(url).toBe('http://api.test/auth/refresh?client=kiosk');
  expect(init?.method).toBe('POST');
  expect(init?.credentials).toBe('include');
  expect(api.getSessionExpiresAt()).toBeNull();
});

it('logoutRequest posts to /auth/logout?client=kiosk', async () => {
  const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
  vi.stubGlobal('fetch', fetchMock);
  await api.logoutRequest();
  const [url, init] = fetchMock.mock.calls[0] as unknown as Call;
  expect(url).toBe('http://api.test/auth/logout?client=kiosk');
  expect(init?.method).toBe('POST');
  expect(init?.credentials).toBe('include');
});

it('the raw sync fetchers hand back the response text untouched beside the parsed body', async () => {
  // `2.0` and the spacing only survive as text; JSON.parse + stringify would lose both.
  const assetsText = '{"initiative_id":"i 1", "assets":[{"id":"a1","x":2.0}]}';
  const templatesText = '{"initiative_id":"i 1","templates":[{"id":"lt-1","w":4.0}]}';
  const fetchMock = vi.fn(async (url: string) => {
    if (String(url).endsWith('/auth/login')) return json(SESSION);
    return new Response(
      String(url).includes('/kiosk/sync/assets') ? assetsText : templatesText, { status: 200 });
  });
  vi.stubGlobal('fetch', fetchMock);
  await api.loginRequest('a@x', 'pw');

  const assets = await api.fetchAssetsSyncRaw('i 1');
  const templates = await api.fetchLabelTemplatesSyncRaw('i 1');

  expect(assets.text).toBe(assetsText);
  expect(assets.body).toEqual({ initiative_id: 'i 1', assets: [{ id: 'a1', x: 2 }] });
  expect(templates.text).toBe(templatesText);
  expect(templates.body).toEqual({ initiative_id: 'i 1', templates: [{ id: 'lt-1', w: 4 }] });
  expect(fetchMock.mock.calls.slice(1).map((c) => (c as unknown as Call)[0])).toEqual([
    'http://api.test/kiosk/sync/assets?initiative_id=i%201',
    'http://api.test/kiosk/sync/label-templates?initiative_id=i%201',
  ]);
});

it('the raw sync fetchers map a failed status to the same ApiError as the others', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) =>
    String(url).endsWith('/auth/login') ? json(SESSION) : json({ detail: { code: 'server_error' } }, 500)));
  await api.loginRequest('a@x', 'pw');
  await expect(api.fetchAssetsSyncRaw('i-1')).rejects.toMatchObject({ code: 'server_error', status: 500 });
  await expect(api.fetchLabelTemplatesSyncRaw('i-1'))
    .rejects.toMatchObject({ code: 'server_error', status: 500 });
});

it('lookupAssets encodes the serial and query', async () => {
  const fetchMock = vi.fn(async () => json({ matches: [], truncated: false }));
  vi.stubGlobal('fetch', fetchMock);
  await api.lookupAssets('k 1', '10 2&3');
  const urls = (fetchMock.mock.calls as unknown as Call[]).map((c) => c[0]);
  expect(urls).toContain('http://api.test/kiosk/assets/lookup?serial=k%201&q=10%202%263');
});

it('getSetupOptions asks as kiosk_web', async () => {
  const fetchMock = vi.fn(async () => json({ initiatives: [], scan_types: [], sites: [] }));
  vi.stubGlobal('fetch', fetchMock);
  await api.getSetupOptions();
  const urls = (fetchMock.mock.calls as unknown as Call[]).map((c) => c[0]);
  expect(urls).toContain('http://api.test/kiosk/setup-options?surface=kiosk_web');
});
