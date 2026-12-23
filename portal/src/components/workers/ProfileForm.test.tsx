// @vitest-environment jsdom
/** ProfileForm — the Trade box is a chips input; the PUT carries the trades as
 *  one comma-separated string, or null when there are none. */

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { WorkerItem } from '../../lib/workers';

const api = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('../../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api')>()), ...api,
}));

const auth = vi.hoisted(() => ({ global: true }));
vi.mock('../../auth/AuthContext', () => ({
  useAuth: () => ({ scope: { global: auth.global, client_ids: [], partner_ids: [] } }),
}));

const { default: ProfileForm } = await import('./ProfileForm');

const WORKER: WorkerItem = {
  person_id: 'w1', display_name: 'Wes Worker', first_name: 'Wes', last_name: 'Worker',
  contact_email: null, phone: null, avatar_url: null, has_account: false,
  trade: 'Cable, Hardware', level: null, status: 'active', status_label: 'Active',
  status_color: '#178a4c', status_note: null, will_travel: null, travel_region: null, travel_restrictions: null, partner: null, cert_count: 0, certs_expired: 0,
};

beforeEach(() => {
  vi.clearAllMocks();
  auth.global = true;
  api.apiFetch.mockImplementation(async (path: string) => (
    { ok: true, json: async () => (path === '/partners' ? [] : {}) } as unknown as Response));
});
afterEach(cleanup);

function renderForm(worker: WorkerItem = WORKER, tradeSuggestions?: string[]) {
  const onDone = vi.fn();
  render(
    <ProfileForm worker={worker} levels={[]} statuses={[{ key: 'active', label: 'Active' } as never]}
                 tradeSuggestions={tradeSuggestions} onDone={onDone} onCancel={() => {}} />,
  );
  return { onDone };
}

const tradeBox = () => within(document.querySelector('.tag-input-box') as HTMLElement);
const tradeInput = () => document.querySelector('.tag-input-field') as HTMLInputElement;

async function savedTrade(): Promise<unknown> {
  await waitFor(() => expect(api.apiFetch).toHaveBeenCalled());
  const [path, init] = api.apiFetch.mock.calls[0] as [string, RequestInit];
  expect(path).toBe('/workers/w1/profile');
  expect(init.method).toBe('PUT');
  return JSON.parse(init.body as string).trade;
}

it('seeds the Trade box with one chip per trade', () => {
  renderForm();
  expect(screen.getByText('Trade / specialty')).toBeTruthy();
  expect(tradeBox().getByText('Cable')).toBeTruthy();
  expect(tradeBox().getByText('Hardware')).toBeTruthy();
  expect(document.querySelectorAll('.tag-input-box .tag-chip')).toHaveLength(2);
});

it('removing a chip and saving sends the remaining trades', async () => {
  renderForm();
  fireEvent.click(tradeBox().getByRole('button', { name: 'Remove Cable' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBe('Hardware');
});

it('removing every chip and saving sends null', async () => {
  renderForm();
  fireEvent.click(tradeBox().getByRole('button', { name: 'Remove Cable' }));
  fireEvent.click(tradeBox().getByRole('button', { name: 'Remove Hardware' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBeNull();
});

it('a trade typed but not committed with Enter is still saved when Save is clicked', async () => {
  const user = userEvent.setup();
  renderForm();
  await user.type(tradeInput(), 'Fiber');
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBe('Cable, Hardware, Fiber');
});

it('a tag holding a comma saves as separate, trimmed trades', async () => {
  renderForm({ ...WORKER, trade: null });
  fireEvent.change(tradeInput(), { target: { value: 'Cable, Fiber' } });
  fireEvent.blur(tradeInput());
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBe('Cable, Fiber');
});

it('keeps every trade of a long existing list', () => {
  const trade = Array.from({ length: 15 }, (_, i) => `T${i + 1}`).join(', ');
  renderForm({ ...WORKER, trade });
  expect(document.querySelectorAll('.tag-input-box .tag-chip')).toHaveLength(15);
});

it('offers the suggestions it is given', () => {
  renderForm({ ...WORKER, trade: null }, ['Cable', 'Fiber']);
  fireEvent.focus(tradeInput());
  fireEvent.change(tradeInput(), { target: { value: 'Fi' } });
  expect(screen.getByRole('button', { name: 'Fiber' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Cable' })).toBeNull();
});

it('saves a typed trade in the suggestion spelling when it matches case-insensitively', async () => {
  renderForm({ ...WORKER, trade: null }, ['Cable', 'Fiber']);
  fireEvent.change(tradeInput(), { target: { value: 'cable' } });
  fireEvent.blur(tradeInput());
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBe('Cable');
});

it('canonical spelling still dedupes case-insensitively', async () => {
  renderForm({ ...WORKER, trade: 'cable, CABLE, Other' }, ['Cable']);
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await savedTrade()).toBe('Cable, Other');
});

async function savedBody(): Promise<Record<string, unknown>> {
  await waitFor(() => expect(api.apiFetch).toHaveBeenCalled());
  const [, init] = api.apiFetch.mock.calls[0] as [string, RequestInit];
  return JSON.parse(init.body as string);
}

const travelSelect = () => screen.getByLabelText('Will travel') as HTMLSelectElement;
const regionInput = () => screen.getByLabelText('Travel region') as HTMLInputElement;
const restrictionsInput = () => screen.getByLabelText('Travel restrictions') as HTMLInputElement;

it('a worker with no travel answers saves them as null', async () => {
  renderForm();
  expect(travelSelect().value).toBe('');
  fireEvent.click(screen.getByText('Save profile'));
  const body = await savedBody();
  expect(body.will_travel).toBeNull();
  expect(body.travel_region).toBeNull();
  expect(body.travel_restrictions).toBeNull();
});

it('saves Will travel, a trimmed region and restrictions', async () => {
  renderForm();
  fireEvent.change(travelSelect(), { target: { value: 'yes' } });
  fireEvent.change(regionInput(), { target: { value: '  Southeast US ' } });
  fireEvent.change(restrictionsInput(), { target: { value: 'No overnight flights' } });
  fireEvent.click(screen.getByText('Save profile'));
  const body = await savedBody();
  expect(body.will_travel).toBe(true);
  expect(body.travel_region).toBe('Southeast US');
  expect(body.travel_restrictions).toBe('No overnight flights');
});

it('seeds the travel fields and No saves as false, distinct from not set', async () => {
  renderForm({ ...WORKER, will_travel: false, travel_region: 'Texas', travel_restrictions: 'Day trips only' });
  expect(travelSelect().value).toBe('no');
  expect(regionInput().value).toBe('Texas');
  expect(restrictionsInput().value).toBe('Day trips only');
  fireEvent.change(regionInput(), { target: { value: '   ' } });
  fireEvent.click(screen.getByText('Save profile'));
  const body = await savedBody();
  expect(body.will_travel).toBe(false);
  expect(body.travel_region).toBeNull();
  expect(body.travel_restrictions).toBe('Day trips only');
});

/* ── supplying partner: only staff may change it ────────────────────── */

const partnerCell = () => screen.getByText(/^Supplying partner/).parentElement as HTMLElement;

it('a login without global scope sees the partner as plain text, and saves the other fields', async () => {
  auth.global = false;
  renderForm({ ...WORKER, partner: { id: 'p1', name: 'Wire Co' } });
  expect(partnerCell().querySelector('.pf-static')?.textContent).toBe('Wire Co');
  expect(partnerCell().querySelector('input, select, button')).toBeNull();
  fireEvent.change(regionInput(), { target: { value: 'Texas' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  const body = await savedBody();
  expect('partner_id' in body).toBe(false);
  expect(body.travel_region).toBe('Texas');
  expect(body.trade).toBe('Cable, Hardware');
  expect(body.status).toBe('active');
  expect(api.apiFetch.mock.calls.some(([path]) => path === '/partners')).toBe(false);
});

it('a login without global scope sees that a worker is a direct hire', () => {
  auth.global = false;
  renderForm();
  expect(partnerCell().querySelector('.pf-static')?.textContent).toBe('Direct hire');
  expect(partnerCell().querySelector('input')).toBeNull();
});

it('staff keep the partner picker, which loads the partners, and partner_id is sent', async () => {
  renderForm({ ...WORKER, partner: { id: 'p1', name: 'Wire Co' } });
  const input = partnerCell().querySelector('input') as HTMLInputElement;
  expect(input.value).toBe('Wire Co');
  fireEvent.focus(input);
  await waitFor(() => expect(api.apiFetch).toHaveBeenCalledWith('/partners'));
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  await waitFor(() => expect(api.apiFetch.mock.calls.some(
    ([path]) => path === '/workers/w1/profile')).toBe(true));
  const call = api.apiFetch.mock.calls.find(([path]) => path === '/workers/w1/profile')!;
  expect(JSON.parse((call[1] as RequestInit).body as string).partner_id).toBe('p1');
});
