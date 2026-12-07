// @vitest-environment jsdom
/** The Learning pages' gate: learning:view or a global wiki:delete, and
 *  `app="learn"`: the environment must run Learning at all. */
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({
  can: ((_r: string, _a?: string): boolean => false) as (r: string, a?: string) => boolean,
  global: true,
}));
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    status: 'authed', mustChangePassword: false, maxRank: 60, can: auth.can,
    scope: { global: auth.global, client_ids: [], partner_ids: [] },
  }),
}));

const sys = vi.hoisted(() => ({
  loaded: true,
  apps: { wiki: true, kiosk: true, learn: true } as { wiki: boolean; kiosk: boolean; learn: boolean } | undefined,
}));
vi.mock('../lib/systemStatusContext', () => ({
  useSystemStatus: () => ({
    status: { read_only: false, read_only_message: '', workers_paused: false, banner: null, apps: sys.apps },
    loaded: sys.loaded,
    refresh: vi.fn(),
  }),
}));

const { default: ProtectedRoute } = await import('./ProtectedRoute');

beforeEach(() => {
  sys.loaded = true;
  sys.apps = { wiki: true, kiosk: true, learn: true };
});
afterEach(cleanup);

const show = () => render(
  <MemoryRouter><ProtectedRoute learningManager>page body</ProtectedRoute></MemoryRouter>);

it('lets a learning viewer in', () => {
  auth.can = (r) => r === 'learning';
  auth.global = false;
  show();
  expect(screen.getByText('page body')).toBeTruthy();
});

it('lets a global wiki administrator in without the learning resource', () => {
  auth.can = (r, a) => r === 'wiki' && a === 'delete';
  auth.global = true;
  show();
  expect(screen.getByText('page body')).toBeTruthy();
});

it('refuses a client-scoped wiki administrator and a plain worker', () => {
  auth.can = (r, a) => r === 'wiki' && a === 'delete';
  auth.global = false;
  show();
  expect(screen.getByText('No access')).toBeTruthy();
  cleanup();
  auth.can = () => false;
  show();
  expect(screen.getByText('No access')).toBeTruthy();
});

function Probe() {
  const loc = useLocation();
  return <div data-testid="loc">{loc.pathname}</div>;
}

/** A Learning page behind both gates, with a Probe on every other path. */
const showLearningRoute = () => render(
  <MemoryRouter initialEntries={['/learning/library']}>
    <Routes>
      <Route path="/learning/library" element={
        <ProtectedRoute app="learn" learningManager>page body</ProtectedRoute>
      } />
      <Route path="*" element={<Probe />} />
    </Routes>
  </MemoryRouter>,
);

it('app="learn" renders nothing and stays put while the status is loading', () => {
  auth.can = (r) => r === 'learning';
  sys.loaded = false;
  sys.apps = undefined;
  const { container } = showLearningRoute();
  expect(container.textContent).toBe('');
  expect(screen.queryByTestId('loc')).toBeNull();
});

it('app="learn" sends the user home once the status says Learning is off', () => {
  auth.can = (r) => r === 'learning';
  sys.apps = { wiki: true, kiosk: true, learn: false };
  showLearningRoute();
  expect(screen.getByTestId('loc').textContent).toBe('/');
  expect(screen.queryByText('page body')).toBeNull();
});

it('app="learn" sends the user home when a loaded status names no apps', () => {
  auth.can = (r) => r === 'learning';
  sys.apps = undefined;
  showLearningRoute();
  expect(screen.getByTestId('loc').textContent).toBe('/');
});

it('app="learn" renders the page when the environment runs Learning', () => {
  auth.can = (r) => r === 'learning';
  showLearningRoute();
  expect(screen.getByText('page body')).toBeTruthy();
  expect(screen.queryByTestId('loc')).toBeNull();
});
