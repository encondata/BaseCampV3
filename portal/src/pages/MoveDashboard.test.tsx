// @vitest-environment jsdom
/**
 * Move Dashboard (/dashboards/move) — narrow coverage: just the summary
 * strip's scheduled window, which is where the date-only off-by-one lived
 * (see lib/timeline.ts's parseApiDay). The roster table, filters, and
 * refresh cadence are exercised in the browser/manually.
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';

import type { InitiativeAssetRow, InitiativeItem, UiPreferences } from '../lib/api';
import { LIST_FIT } from '../lib/listTools';
import { ListPrefsFromAuth } from '../test/ListPrefsFromAuth';

const auth = vi.hoisted(() => ({
  can: (_resource: string, _action?: string) => true,
}));
const mockPrefs = vi.hoisted(() => ({ list_prefs: {} as Record<string, unknown> }));

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    can: auth.can,
    godMode: false,
    // usePersistentListState (the roster table's column/sort/filter
    // persistence) reads preferences.list_prefs unconditionally — an
    // empty object is enough since this file never exercises the table.
    preferences: {
      accent: 'blue', theme: 'dark', density: 'comfortable', list_size: 'default',
      motion: true, nav_mode: 'expanded', nav_bg: 'default', nav_size: 'default',
      notif: { sound: 'chime', switches: {}, schedule: { timezone: null, days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], quiet_start: null, quiet_end: null } },
      list_prefs: mockPrefs.list_prefs,
    } as unknown as UiPreferences,
    updatePreferences: vi.fn(() => Promise.resolve()),
  }),
}));

const api = vi.hoisted(() => ({
  listInitiatives: vi.fn(),
  listInitiativeAssets: vi.fn(),
  listAssetStatuses: vi.fn(),
}));

vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()),
  ...api,
}));

const rackPdf = vi.hoisted(() => ({ exportRackPdf: vi.fn(() => Promise.resolve()) }));
vi.mock('../lib/rackPdf', () => rackPdf);

const { default: MoveDashboard } = await import('./MoveDashboard');

const move = (over: Partial<InitiativeItem> = {}): InitiativeItem => ({
  id: 'm1', name: 'Denver → Austin', description: null,
  initiative_type: 'move', type_label: 'Move', type_color: '#1668a7',
  sub_type: null, sub_type_label: null, sub_type_color: null,
  status: 'in_progress', status_label: 'In Progress', status_color: '#1668a7',
  color: null,
  client_id: null, client_name: null,
  site_id: null, site_name: null, location: null,
  scheduled_start: '2026-09-01', scheduled_end: '2026-09-15',
  sky_command_project_id: null,
  origin_site_id: null, origin_site_name: 'DC1',
  destination_site_id: null, destination_site_name: 'DC2',
  real_start_at: null, real_end_at: null,
  priority_devices: null, shipping_types: [],
  shipping_partner_id: null, shipping_partner_name: null,
  origin_tech_partner_id: null, origin_cable_partner_id: null,
  origin_logistics_partner_id: null,
  destination_tech_partner_id: null, destination_cable_partner_id: null,
  destination_logistics_partner_id: null,
  origin_vendor_involved: null, destination_vendor_involved: null,
  people_count: 0, links_count: 0,
  parent_id: null, parent_role: null,
  archived_at: null, created_at: '2026-01-01T00:00:00Z',
  ...over,
});

const asset = (over: Partial<InitiativeAssetRow> = {}): InitiativeAssetRow => ({
  id: 'ia1', asset_id: 'a1',
  priority_wave: null, disposition: null, owner: null,
  source_pod: null, destination_pod: null,
  source_rack: 'rack-a1', source_ru: null,
  source_verified: null, source_position: null,
  destination_rack: null, destination_ru: null,
  destination_verified: null, destination_position: null,
  cable_info: null, vendor_involved: null,
  status: 'staged', status_label: 'Staged', status_color: '#178a4c',
  created_at: '2026-09-01T10:00:00Z', updated_at: '2026-09-01T10:00:00Z',
  ft_updated_at: null, ft_location_changed: false, ft_changes: null, ft_flagged: false,
  asset: {
    id: 'a1', legacy_id: null, serial_number: 'SN-0001', name: 'switch-01',
    rfid_tag: null, pod_number: null, model_make: 'Cisco', model_name: 'C9300',
    ru_size: 1, model_form_factor: null, location_detail: null, client_name: null,
    model_category: 'network', model_category_label: 'Network',
    model_category_color: '#3b82f6',
    status: 'active', status_label: 'Active', status_color: '#178a4c',
  },
  ...over,
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  auth.can = () => true;
  mockPrefs.list_prefs = {};
});

it("renders the move's scheduled window without shifting it west of UTC", async () => {
  // scheduled_start/scheduled_end are date-only fields, stored as
  // midnight UTC for a plain YYYY-MM-DD input. vitest inherits whatever
  // TZ the shell has, so pin a west-of-UTC zone here — on a UTC host a
  // bare `new Date(iso)` bug and the parseApiDay fix would agree,
  // proving nothing.
  const prevTz = process.env.TZ;
  process.env.TZ = 'America/New_York';
  api.listInitiatives.mockResolvedValue([move()]);
  api.listInitiativeAssets.mockResolvedValue([]);
  api.listAssetStatuses.mockResolvedValue([]);
  try {
    render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });
    expect(await screen.findByText(/Sep 1, 2026/)).toBeTruthy();
    expect(await screen.findByText(/Sep 15, 2026/)).toBeTruthy();
    expect(screen.queryByText(/Aug 31, 2026/)).toBeNull();
  } finally {
    if (prevTz === undefined) delete process.env.TZ; else process.env.TZ = prevTz;
  }
});

it('renders a dash for a move with no scheduled dates', async () => {
  api.listInitiatives.mockResolvedValue([move({ scheduled_start: null, scheduled_end: null })]);
  api.listInitiativeAssets.mockResolvedValue([]);
  api.listAssetStatuses.mockResolvedValue([]);
  render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });
  expect(await screen.findByText('— → —')).toBeTruthy();
});

it('asset roster: column floors, shared template + minimum, sideways-scroll card', async () => {
  api.listInitiatives.mockResolvedValue([move()]);
  api.listInitiativeAssets.mockResolvedValue([asset()]);
  api.listAssetStatuses.mockResolvedValue([]);
  render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });

  const row = (await screen.findByText('switch-01')).closest('.dir-row') as HTMLElement;
  const card = row.closest('.dir-list') as HTMLElement;
  expect(card.classList.contains('list-scroll')).toBe(true);
  const head = card.querySelector('.list-head') as HTMLElement;
  const main = row.querySelector('.row-main') as HTMLElement;
  expect(head.style.gridTemplateColumns).toMatch(/^minmax\(\d+px, [\d.]+fr\)/);
  expect(main.style.gridTemplateColumns).toBe(head.style.gridTemplateColumns);
  expect(row.style.minWidth).toBe(head.style.minWidth);
  // LIST_FIT.dashPanel: .dash-panel (dashboard.css: 18px 20px 20px padding,
  // 1px border) takes 42px off the measured 1174px page width.
  expect(parseInt(head.style.minWidth, 10)).toBeLessThanOrEqual(LIST_FIT.dashPanel);
});

it('roster Location cell links to the container and truck', async () => {
  const { MOVE_ASSET_COLUMNS } = await import('../lib/initiatives');
  mockPrefs.list_prefs = { move_dashboard_assets: {
    visible: ['asset_name', 'location'], seen: MOVE_ASSET_COLUMNS.map((c) => c.key),
    order: [], sortKey: 'asset_name', sortDir: 1,
  } };
  const a = asset();
  a.asset = { ...a.asset, container_id: 'c1', container_name: 'ATL1-W1M-DC-01', truck_id: 't1', truck_name: 'ATL1-T01' };
  api.listInitiatives.mockResolvedValue([move()]);
  api.listInitiativeAssets.mockResolvedValue([a]);
  api.listAssetStatuses.mockResolvedValue([]);
  render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });
  const row = (await screen.findByText('switch-01')).closest('.dir-row') as HTMLElement;
  expect(within(row).getByRole('link', { name: 'ATL1-W1M-DC-01' }).getAttribute('href'))
    .toBe('/logistics/containers?open=c1');
  expect(within(row).getByRole('link', { name: 'ATL1-T01' }).getAttribute('href'))
    .toBe('/logistics/trucks/t1');
  mockPrefs.list_prefs = {};
});

it('roster has the F-T columns, sorted by the time with blanks last, and no FT updated chip', async () => {
  const { MOVE_ASSET_COLUMNS } = await import('../lib/initiatives');
  mockPrefs.list_prefs = { move_dashboard_assets: {
    visible: ['asset_name', 'status', 'ft_updated', 'ft_location_changed'], seen: MOVE_ASSET_COLUMNS.map((c) => c.key),
    order: [], sortKey: 'ft_updated', sortDir: -1,
  } };
  const at = (name: string, ft: string | null, moved = false) => asset({
    id: name, ft_updated_at: ft, ft_location_changed: moved, ft_flagged: ft !== null,
    ft_changes: ft === null ? null : { job_id: 'j1', status: 'staged', fields: { owner: { from: 'A', to: 'B' } } },
    asset: { ...asset().asset, name } });
  api.listInitiatives.mockResolvedValue([move()]);
  api.listInitiativeAssets.mockResolvedValue([
    at('never', null), at('noon', '2026-12-28T12:00:00Z', true), at('one', '2026-12-28T13:00:00Z')]);
  api.listAssetStatuses.mockResolvedValue([]);
  render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });
  await screen.findByText('never');
  const day = (iso: string) => new Date(iso).toLocaleDateString();
  const rows = () => [...document.querySelectorAll('.idet-assets-list .dir-row')]
    .map((r) => [...r.querySelectorAll('.cell')].map((c) => c.textContent));
  expect(rows()).toEqual([
    ['one', 'Staged', day('2026-12-28T13:00:00Z'), 'No'],
    ['noon', 'Staged', day('2026-12-28T12:00:00Z'), 'Yes'],
    ['never', 'Staged', '—', '—'],
  ]);
  fireEvent.click(screen.getByRole('button', { name: /^FT Updated [▲▼]/ }));
  await waitFor(() => expect(rows().map((r) => r[0])).toEqual(['noon', 'one', 'never']));
});

it("a roster rack cell opens the rack view, whose Export PDF names the move", async () => {
  api.listInitiatives.mockResolvedValue([move()]);
  api.listInitiativeAssets.mockResolvedValue([asset({ source_ru: 10 })]);
  api.listAssetStatuses.mockResolvedValue([]);
  render(<MemoryRouter><MoveDashboard /></MemoryRouter>, { wrapper: ListPrefsFromAuth });
  fireEvent.click(await screen.findByRole('button', { name: 'rack-a1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Export PDF' }));
  expect(rackPdf.exportRackPdf).toHaveBeenCalledWith(expect.objectContaining({
    moveName: 'Denver → Austin', rackName: 'rack-a1', sideLabel: 'Source',
  }));
});
