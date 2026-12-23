// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { makeSystemSettings } from '../lib/plans/planFixtures';

const api = vi.hoisted(() => ({
  getAdminConfig: vi.fn(),
  updateAdminConfig: vi.fn(),
  refreshSystemStatus: vi.fn(),
  getBranding: vi.fn(),
  getLabelSettings: vi.fn(),
}));
vi.mock('../lib/api', async (orig) => ({
  ...(await orig<typeof import('../lib/api')>()),
  ...api,
}));

const plansApi = vi.hoisted(() => ({ getProjectPlanSettings: vi.fn(), putProjectPlanSettings: vi.fn() }));
vi.mock('../lib/plans/api', async (orig) => ({
  ...(await orig<typeof import('../lib/plans/api')>()),
  ...plansApi,
}));

const auth = vi.hoisted(() => ({ can: vi.fn((_resource: string, _action?: string): boolean => true) }));
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ can: auth.can }),
}));

const base = { read_only: false, read_only_message: '', pause_workers: false,
               banner_enabled: false, banner_message: '' };

beforeEach(() => {
  vi.clearAllMocks();
  auth.can.mockReturnValue(true);
  api.getAdminConfig.mockResolvedValue({ ...base });
  api.updateAdminConfig.mockImplementation(async (patch) => ({ ...base, ...patch }));
  api.getBranding.mockResolvedValue({ company_name: 'Cumulus Solutions Group', has_logo: false, logo_url: null });
  api.getLabelSettings.mockResolvedValue({ auto_generate_on_location_update: false });
  plansApi.getProjectPlanSettings.mockResolvedValue(makeSystemSettings());
});
afterEach(cleanup);

const { default: Settings } = await import('./Settings');

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        {['/settings', '/settings/security', '/settings/ai-lookup', '/settings/branding', '/settings/labels',
          '/settings/maintenance',
          '/settings/project-plans', '/settings/about'].map((p) => (
          <Route key={p} path={p} element={<Settings />} />
        ))}
      </Routes>
    </MemoryRouter>,
  );
}

const switches = () => screen.getAllByRole('checkbox') as HTMLInputElement[];

it('renders "System settings" and Administration', async () => {
  renderAt('/settings');
  expect(screen.getByText('System settings')).toBeTruthy();
  expect(screen.getByRole('heading', { name: 'Administration', level: 3 })).toBeTruthy();
  await waitFor(() => expect(api.getAdminConfig).toHaveBeenCalled());
});

it('shows the read-only hint and disables every switch when change is not allowed', async () => {
  auth.can.mockReturnValue(false);
  renderAt('/settings');
  await waitFor(() => expect(api.getAdminConfig).toHaveBeenCalled());

  expect(screen.getByText(/Read-only — you can see the current state/)).toBeTruthy();
  for (const sw of switches()) expect(sw.disabled).toBe(true);
});

it('enables the switches when change is allowed', async () => {
  // read_only: true so the pause-workers switch (independently gated on
  // read-only being on) is enabled too, isolating the canChange effect.
  api.getAdminConfig.mockResolvedValue({ ...base, read_only: true });
  renderAt('/settings');
  await waitFor(() => expect(api.getAdminConfig).toHaveBeenCalled());

  expect(screen.queryByText(/Read-only — you can see the current state/)).toBeNull();
  for (const sw of switches()) expect(sw.disabled).toBe(false);
});

it('contains no Appearance, Notifications, or Account content', async () => {
  renderAt('/settings');
  await waitFor(() => expect(api.getAdminConfig).toHaveBeenCalled());

  expect(screen.queryByText('Appearance')).toBeNull();
  expect(screen.queryByText('Notifications')).toBeNull();
  expect(screen.queryByText('Account')).toBeNull();
});

it('shows eight tabs; placeholder tabs render their placeholder card instead of Administration', async () => {
  renderAt('/settings');
  expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual(
    ['Administration', 'Security', 'AI lookup', 'Branding', 'Labels', 'Maintenance', 'Project plans', 'About']);
  expect(screen.getByRole('tab', { name: 'Administration' }).getAttribute('aria-selected')).toBe('true');
  cleanup();
  renderAt('/settings/maintenance');
  expect(screen.getByRole('tab', { name: 'Maintenance' }).getAttribute('aria-selected')).toBe('true');
  expect(screen.getByRole('heading', { name: 'Maintenance', level: 3 })).toBeTruthy();
  expect(screen.getByText(/placeholder/)).toBeTruthy();
  expect(screen.queryByRole('heading', { name: 'Administration', level: 3 })).toBeNull();
});

it('the Branding tab shows the company name and logo controls', async () => {
  renderAt('/settings/branding');
  expect(screen.getByRole('tab', { name: 'Branding' }).getAttribute('aria-selected')).toBe('true');
  expect(screen.getByRole('heading', { name: 'Branding', level: 3 })).toBeTruthy();
  await waitFor(() => expect((screen.getByLabelText('Company name') as HTMLInputElement).value)
    .toBe('Cumulus Solutions Group'));
  expect(screen.getByRole('button', { name: 'Upload logo…' })).toBeTruthy();
  expect(screen.queryByRole('heading', { name: 'Administration', level: 3 })).toBeNull();
});

it('the Labels tab shows the auto-generate switch', async () => {
  renderAt('/settings/labels');
  expect(screen.getByRole('tab', { name: 'Labels' }).getAttribute('aria-selected')).toBe('true');
  expect(screen.getByRole('heading', { name: 'Labels', level: 3 })).toBeTruthy();
  expect(screen.getByText('How asset labels are generated.')).toBeTruthy();
  expect(screen.getByRole('checkbox', { name: 'Auto generate labels on location update' })).toBeTruthy();
  await waitFor(() => expect(api.getLabelSettings).toHaveBeenCalled());
  expect(screen.queryByRole('heading', { name: 'Administration', level: 3 })).toBeNull();
});

it('the Labels tab switch is disabled without change', async () => {
  auth.can.mockImplementation((_resource, action = 'view') => action === 'view');
  api.getLabelSettings.mockResolvedValue({ auto_generate_on_location_update: true });
  renderAt('/settings/labels');
  const sw = screen.getByRole('checkbox', { name: 'Auto generate labels on location update' }) as HTMLInputElement;
  await waitFor(() => expect(sw.checked).toBe(true));
  expect(sw.disabled).toBe(true);
});

it('the Project plans tab shows the plan defaults, read-only without change', async () => {
  auth.can.mockImplementation((_resource, action = 'view') => action === 'view');
  renderAt('/settings/project-plans');
  expect(screen.getByRole('tab', { name: 'Project plans' }).getAttribute('aria-selected')).toBe('true');
  expect(await screen.findByRole('heading', { name: 'Scheduling', level: 3 })).toBeTruthy();
  expect(screen.getByRole('heading', { name: 'Default calendar', level: 3 })).toBeTruthy();
  expect(screen.queryByRole('heading', { name: 'Administration', level: 3 })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull();
  expect((screen.getByRole('checkbox', { name: 'Honor constraints' }) as HTMLInputElement).disabled).toBe(true);
});
