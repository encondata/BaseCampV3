// @vitest-environment jsdom
/**
 * The Learning nav section: where it sits, what it holds, and who sees it.
 * Managers are `learning:view` OR a global role holding `wiki:delete` (the
 * API's is_manager), so a wiki administrator with no learning permission
 * still gets it and a worker never does.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { isNavItemVisible } from '../lib/godmode';
import { NAV_SECTIONS } from './navSections';

const auth = vi.hoisted(() => {
  const state: {
    can: (resource: string, action?: string) => boolean;
    global: boolean;
  } = { can: () => true, global: true };
  return state;
});

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    person: { display_name: 'Ada Lovelace' },
    roles: [],
    logout: vi.fn(),
    preferences: {
      accent: 'blue', theme: 'dark', density: 'comfortable', list_size: 'default',
      motion: true, nav_mode: 'expanded', nav_bg: 'default', nav_size: 'default',
      list_view: 'expanded',
      notif: { sound: 'chime', switches: {}, schedule: { timezone: null, days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], quiet_start: null, quiet_end: null } }, list_prefs: {},
    },
    updatePreferences: vi.fn(async () => true),
    can: auth.can,
    godMode: false,
    godNavColor: null,
    exitGodMode: vi.fn(),
    maxRank: 100,
    scope: { global: auth.global, client_ids: [], partner_ids: [] },
  }),
}));

vi.mock('../lib/api', () => ({
  apiFetch: vi.fn(() => new Promise(() => {})),
  unlockGodMode: vi.fn(),
  onSessionEnded: vi.fn(() => () => {}),
  onSystemStatusRefresh: vi.fn(() => () => {}),
}));

type Apps = { wiki: boolean; kiosk: boolean; learn: boolean };
const sys = vi.hoisted(() => ({
  apps: { wiki: true, kiosk: true, learn: true } as Apps | undefined,
}));
vi.mock('../lib/systemStatusContext', () => ({
  useSystemStatus: () => ({
    status: { read_only: false, read_only_message: '', workers_paused: false, banner: null, apps: sys.apps },
    refresh: vi.fn(),
  }),
}));

const { default: AppShell } = await import('./AppShell');

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({
    matches: false, addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {},
  }));
  auth.can = () => true;
  auth.global = true;
  sys.apps = { wiki: true, kiosk: true, learn: true };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const section = () => NAV_SECTIONS.find((s) => s.label === 'Learning')!;

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AppShell>content</AppShell>
    </MemoryRouter>,
  );
}

it('sits right after People with the five items in order', () => {
  const labels = NAV_SECTIONS.map((s) => s.label);
  expect(labels[labels.indexOf('People') + 1]).toBe('Learning');
  expect(section().items.map((i) => [i.label, i.to])).toEqual([
    ['Dashboard', '/learning'],
    ['Library', '/learning/library'],
    ['Packets', '/learning/packets'],
    ['Assignment rules', '/learning/rules'],
    ['Settings', '/learning/settings'],
  ]);
  expect(section().items[0].end).toBe(true);
  expect(section().items.every((i) => i.resource === 'learning')).toBe(true);
  expect(section().items.every((i) => i.app === 'learn')).toBe(true);
});

const learningAdmin = (resource: string) => resource === 'learning';
const wikiAdmin = (resource: string, action = 'view') =>
  resource === 'wiki' && (action === 'view' || action === 'delete');
const worker = () => false;

const learnOn = () => true;

it('shows every item to a learning admin, a global wiki admin, and nobody else', () => {
  for (const item of section().items) {
    expect(isNavItemVisible(item, learningAdmin, false, 60, true, learnOn)).toBe(true);
    expect(isNavItemVisible(item, wikiAdmin, false, 60, true, learnOn)).toBe(true);
    expect(isNavItemVisible(item, worker, false, 5, false, learnOn)).toBe(false);
  }
});

it('hides every item from a caller that does not say Learning runs', () => {
  for (const item of section().items) {
    expect(isNavItemVisible(item, learningAdmin, false, 60, true)).toBe(false);
  }
});

it('hides it from a wiki admin whose role is client- or partner-anchored', () => {
  for (const item of section().items) {
    expect(isNavItemVisible(item, wikiAdmin, false, 60, false)).toBe(false);
  }
});

it('renders the Learning section in the shell for a learning admin', () => {
  auth.can = learningAdmin;
  renderAt('/learning');
  expect(screen.getByText('Learning')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Dashboard' }).getAttribute('href')).toBe('/learning');
});

it('renders it for a wiki admin without the learning resource', () => {
  auth.can = wikiAdmin;
  renderAt('/learning');
  expect(screen.getByRole('link', { name: 'Library' }).getAttribute('href'))
    .toBe('/learning/library');
});

it('omits it for a worker', () => {
  auth.can = worker;
  auth.global = false;
  renderAt('/');
  expect(screen.queryByText('Learning')).toBeNull();
});

const learningLabels = ['Dashboard', 'Library', 'Packets', 'Assignment rules', 'Settings'];

it('renders all five items when the environment runs Learning', () => {
  auth.can = learningAdmin;
  renderAt('/learning');
  expect(screen.getByText('Learning')).toBeTruthy();
  for (const label of learningLabels) {
    expect(screen.getByRole('link', { name: label })).toBeTruthy();
  }
});

it('opens the Learning section once the status says Learning runs (a hard reload on a Learning page)', () => {
  sys.apps = undefined;
  auth.can = learningAdmin;
  const { rerender } = renderAt('/learning/library');
  expect(screen.queryByRole('button', { name: 'Learning' })).toBeNull();
  sys.apps = { wiki: true, kiosk: true, learn: true };
  rerender(
    <MemoryRouter initialEntries={['/learning/library']}>
      <AppShell>content</AppShell>
    </MemoryRouter>,
  );
  expect(screen.getByRole('button', { name: 'Learning' }).getAttribute('aria-expanded')).toBe('true');
});

it.each([
  ['Learning is off', { wiki: true, kiosk: true, learn: false }],
  ['the status names no apps', undefined],
])('shows no Learning section or item when %s', (_case, apps) => {
  sys.apps = apps;
  auth.can = learningAdmin;
  renderAt('/learning');
  expect(screen.queryByText('Learning')).toBeNull();
  for (const label of learningLabels) {
    expect(screen.queryByRole('link', { name: label })).toBeNull();
  }
  expect(document.querySelector('a[href^="/learning"]')).toBeNull();
});
