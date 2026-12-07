// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { ReportDefinition, ReportRun, UiPreferences } from '../lib/api';
import { LIST_FIT } from '../lib/listTools';

const auth = vi.hoisted(() => ({ can: (_r: string, _a?: string): boolean => true }));
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    can: auth.can, godMode: false,
    preferences: { accent: 'blue', theme: 'dark', density: 'comfortable', list_size: 'default', motion: true, nav_mode: 'expanded', nav_bg: 'default', nav_size: 'default', list_view: 'expanded',
      notif: { sound: 'chime', switches: {}, schedule: { timezone: null, days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], quiet_start: null, quiet_end: null } }, list_prefs: {} } satisfies UiPreferences,
    updatePreferences: vi.fn(() => Promise.resolve()),
  }),
}));
const sys = vi.hoisted(() => ({ learn: true }));
vi.mock('../lib/systemStatusContext', () => ({
  useSystemStatus: () => ({ status: { read_only: false, read_only_message: '', workers_paused: false, banner: null,
                                      apps: { wiki: true, kiosk: true, learn: sys.learn } }, refresh: vi.fn() }),
}));
const api = vi.hoisted(() => ({
  listReportDefinitions: vi.fn(), cloneReportDefinition: vi.fn(), updateReportDefinition: vi.fn(),
  deleteReportDefinition: vi.fn(), listReportRuns: vi.fn(), getReportRun: vi.fn(),
  getReportRunDownloadUrl: vi.fn(), createReportRun: vi.fn(), setReportRunNotify: vi.fn(),
  listInitiatives: vi.fn(),
}));
vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()), ...api,
}));

const DEFS: ReportDefinition[] = [
  { id: 'd1', name: 'Move Report', description: 'The full move report', report_type: 'move_report',
    options: { summary: true, assets_by_source: true, assets_by_destination: true, size_weight: true,
      rail_usage: true, collisions: true, source_racks: true, destination_racks: true },
    is_system: true, updated_at: '2026-09-09T10:00:00Z' },
  { id: 'd2', name: 'Racks only', description: '', report_type: 'move_report',
    options: { summary: false, assets_by_source: false, assets_by_destination: false, size_weight: false,
      rail_usage: false, collisions: false, source_racks: true, destination_racks: true },
    is_system: false, updated_at: '2026-09-09T11:00:00Z' },
];
const RUNS: ReportRun[] = [];

const { default: Reports } = await import('./Reports');

function renderPage(path = '/reports') {
  return render(<MemoryRouter initialEntries={[path]}><Reports /></MemoryRouter>);
}

beforeEach(() => {
  auth.can = () => true;
  sys.learn = true;
  api.listReportDefinitions.mockResolvedValue(DEFS);
  api.listReportRuns.mockResolvedValue(RUNS);
  api.listInitiatives.mockResolvedValue([]);
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.useRealTimers(); });

it('lists definitions with section counts and a System badge', async () => {
  renderPage();
  await screen.findByText('Move Report', { selector: '.cell-primary' });
  expect(screen.getByText('Racks only')).toBeTruthy();
  expect(screen.getAllByText('8 of 8')[0]).toBeTruthy();
  expect(screen.getByText('2 of 8')).toBeTruthy();
  expect(screen.getAllByText('System')).toHaveLength(1);
});

it('labels a Timesheet definition by its type and shows a dash for sections', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, {
    id: 'd9', name: 'Hours by person', description: '', report_type: 'timesheet',
    options: { default_format: 'xlsx', default_views: ['day', 'punch'], default_statuses: ['approved', 'pending'] },
    is_system: false, updated_at: '2026-10-06T10:00:00Z',
  }]);
  renderPage();
  const row = (await screen.findByText('Hours by person', { selector: '.cell-primary' }))
    .closest('.dir-row') as HTMLElement;
  expect(within(row).getByText('Timesheet')).toBeTruthy();
  expect(within(row).queryByText('timesheet')).toBeNull();
});

it('definitions: column floors, shared template + minimum, sideways-scroll card', async () => {
  renderPage();
  const row = (await screen.findByText('Move Report', { selector: '.cell-primary' }))
    .closest('.dir-row') as HTMLElement;
  const card = row.closest('.dir-list') as HTMLElement;
  expect(card.classList.contains('list-scroll')).toBe(true);
  const head = card.querySelector('.list-head') as HTMLElement;
  const main = row.querySelector('.row-main') as HTMLElement;
  expect(head.style.gridTemplateColumns).toMatch(/^minmax\(\d+px, [\d.]+fr\)/);
  expect(main.style.gridTemplateColumns).toBe(head.style.gridTemplateColumns);
  expect(row.style.minWidth).toBe(head.style.minWidth);
  expect(parseInt(head.style.minWidth, 10)).toBeLessThanOrEqual(LIST_FIT.page);
});

it('row actions: Generate always; Edit/Clone/Delete by permission; Delete hidden on system rows', async () => {
  const user = userEvent.setup();
  renderPage();
  await screen.findByText('Move Report', { selector: '.cell-primary' });
  const triggers = screen.getAllByRole('button', { name: /actions/i });
  await user.click(triggers[0]);                           // Move Report (system)
  expect(screen.getByText('Generate')).toBeTruthy();
  expect(screen.getByText('Edit')).toBeTruthy();
  expect(screen.getByText('Clone')).toBeTruthy();
  expect(screen.queryByText('Delete')).toBeNull();
  await user.keyboard('{Escape}');
  await user.click(triggers[1]);                           // Racks only (custom)
  expect(screen.getByText('Delete')).toBeTruthy();
});

it('hides Edit/Delete without change/delete; Generate and Clone need add', async () => {
  auth.can = (_r, a) => a === 'view' || a === 'add';
  const user = userEvent.setup();
  renderPage();
  await screen.findByText('Move Report', { selector: '.cell-primary' });
  await user.click(screen.getAllByRole('button', { name: /actions/i })[1]);
  expect(screen.getByText('Generate')).toBeTruthy();
  expect(screen.queryByText('Edit')).toBeNull();
  expect(screen.getByText('Clone')).toBeTruthy();
  expect(screen.queryByText('Delete')).toBeNull();
});

it('a Timesheet definition has no Generate without time:view (other rows keep it)', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, {
    id: 'd9', name: 'Hours by person', description: '', report_type: 'timesheet',
    options: { default_format: 'xlsx', default_views: ['day', 'punch'], default_statuses: ['approved', 'pending'] },
    is_system: false, updated_at: '2026-10-06T10:00:00Z',
  }]);
  const menuOf = async (name: string) => {
    const row = (await screen.findByText(name, { selector: '.cell-primary' }))
      .closest('.dir-row') as HTMLElement;
    return within(row).getByRole('button', { name: /actions/i });
  };
  const user = userEvent.setup();
  auth.can = (r, a) => !(r === 'time' && a === 'view');
  renderPage();
  await user.click(await menuOf('Hours by person'));
  expect(screen.queryByText('Generate')).toBeNull();
  expect(screen.getByText('Edit')).toBeTruthy();
  await user.keyboard('{Escape}');
  await user.click(await menuOf('Move Report'));
  expect(screen.getByText('Generate')).toBeTruthy();
  await user.keyboard('{Escape}');
  cleanup();
  auth.can = () => true;                                   // with time:view it is back
  renderPage();
  await user.click(await menuOf('Hours by person'));
  expect(screen.getByText('Generate')).toBeTruthy();
});

it('the Project plan definition: labeled by its type, Generate only with project_plans:view', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, {
    id: 'd-plan', name: 'Project plan', description: '', report_type: 'project_plan', options: {},
    is_system: true, updated_at: '2026-10-28T10:00:00Z',
  }]);
  const menu = async () => {
    const row = (await screen.findByText('Project plan', { selector: '.cell-primary' }))
      .closest('.dir-row') as HTMLElement;
    expect(within(row).queryByText('project_plan')).toBeNull();
    expect(within(row).getAllByText('Project plan').length).toBeGreaterThan(1);    // name and type
    return within(row).getByRole('button', { name: /actions/i });
  };
  const user = userEvent.setup();
  auth.can = (r, a) => !(r === 'project_plans' && a === 'view');
  renderPage();
  await user.click(await menu());
  expect(screen.queryByText('Generate')).toBeNull();
  await user.keyboard('{Escape}');
  cleanup();
  auth.can = () => true;
  renderPage();
  await user.click(await menu());
  expect(screen.getByText('Generate')).toBeTruthy();
});

it('clone calls the API and reloads', async () => {
  const user = userEvent.setup();
  api.cloneReportDefinition.mockResolvedValue({ ...DEFS[1], id: 'd3', name: 'Racks only (copy)' });
  renderPage();
  await screen.findByText('Racks only');
  await user.click(screen.getAllByRole('button', { name: /actions/i })[1]);
  await user.click(screen.getByText('Clone'));
  await waitFor(() => expect(api.cloneReportDefinition).toHaveBeenCalledWith('d2'));
  expect(api.listReportDefinitions).toHaveBeenCalledTimes(2);
});

it('edit modal saves name and toggled defaults', async () => {
  const user = userEvent.setup();
  api.updateReportDefinition.mockResolvedValue({ ...DEFS[1], name: 'Racks!' });
  renderPage();
  await screen.findByText('Racks only');
  await user.click(screen.getAllByRole('button', { name: /actions/i })[1]);
  await user.click(screen.getByText('Edit'));
  const name = screen.getByLabelText('Name');
  await user.clear(name);
  await user.type(name, 'Racks!');
  await user.click(screen.getByLabelText(/^Summary/));    // turn summary on
  await user.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(api.updateReportDefinition).toHaveBeenCalledWith('d2', {
    name: 'Racks!', description: '',
    options: { ...DEFS[1].options, summary: true },
  }));
});

it('delete confirms then calls the API', async () => {
  const user = userEvent.setup();
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  api.deleteReportDefinition.mockResolvedValue(undefined);
  renderPage();
  await screen.findByText('Racks only');
  await user.click(screen.getAllByRole('button', { name: /actions/i })[1]);
  await user.click(screen.getByText('Delete'));
  await waitFor(() => expect(api.deleteReportDefinition).toHaveBeenCalledWith('d2'));
});

it('tab query switches to History', async () => {
  renderPage('/reports?tab=history');
  await waitFor(() => expect(api.listReportRuns).toHaveBeenCalled());
  expect(screen.getByRole('tab', { name: /History/ }).className).toContain('on');
});

const RUN: ReportRun = {
  id: 'r1', definition_id: 'd1', definition_name: 'Move Report', report_type: 'move_report',
  initiative_id: 'i1', initiative_name: 'NAP11', options: DEFS[0].options, status: 'completed',
  error: null, requested_by: 'p1', requested_by_name: 'Alice Anderson', requested_rank: 40,
  notify: false, filename: 'Move Report - NAP11.pdf', size_bytes: 234567,
  started_at: '2026-09-09T12:00:01Z', finished_at: '2026-09-09T12:00:09Z',
  created_at: '2026-09-09T12:00:00Z',
};

it('History lists runs with status, duration, size and a Download action', async () => {
  const user = userEvent.setup();
  // The failed run gets its own initiative and finish time so the
  // NAP11 link and the 8s duration below name exactly one row.
  api.listReportRuns.mockResolvedValue([RUN, { ...RUN, id: 'r2', initiative_id: 'i2',
    initiative_name: 'DAL02', status: 'failed', error: 'boom', filename: null, size_bytes: null,
    finished_at: '2026-09-09T12:00:04Z' }]);
  api.getReportRunDownloadUrl.mockResolvedValue('https://spaces/r1.pdf');
  const tab = { location: { href: '' }, close: vi.fn() };
  const openSpy = vi.spyOn(window, 'open').mockImplementation(() => tab as unknown as Window);
  renderPage('/reports?tab=history');
  await screen.findByText('NAP11', { selector: 'a' });
  expect(screen.getByText('Completed')).toBeTruthy();
  expect(screen.getByText('8s')).toBeTruthy();
  expect(screen.getByText('229 KB')).toBeTruthy();
  expect(screen.getByText('Failed')).toBeTruthy();
  const triggers = screen.getAllByRole('button', { name: /actions/i });
  await user.click(triggers[0]);
  await user.click(screen.getByText('Download'));
  // the tab is claimed synchronously, then pointed at the presigned URL
  expect(openSpy).toHaveBeenCalledWith('', '_blank');
  await waitFor(() => expect(tab.location.href).toBe('https://spaces/r1.pdf'));
  await user.click(triggers[1]);
  await user.click(screen.getByText('View error'));
  expect(await screen.findByText('boom')).toBeTruthy();
});

it('History: column floors, shared template + minimum, sideways-scroll card', async () => {
  api.listReportRuns.mockResolvedValue([RUN]);
  renderPage('/reports?tab=history');
  const row = (await screen.findByText('NAP11', { selector: 'a' })).closest('.dir-row') as HTMLElement;
  const card = row.closest('.dir-list') as HTMLElement;
  expect(card.classList.contains('list-scroll')).toBe(true);
  const head = card.querySelector('.list-head') as HTMLElement;
  const main = row.querySelector('.row-main') as HTMLElement;
  expect(head.style.gridTemplateColumns).toMatch(/^minmax\(\d+px, [\d.]+fr\)/);
  expect(main.style.gridTemplateColumns).toBe(head.style.gridTemplateColumns);
  expect(row.style.minWidth).toBe(head.style.minWidth);
  // Fit: default columns + trailing (the 100px Actions track) ≤ LIST_FIT.page
  // (1172px — .portal-page at a 1512px window, nav expanded).
  expect(parseInt(head.style.minWidth, 10)).toBeLessThanOrEqual(LIST_FIT.page);
});

it('History polls while a run is active and stops when idle', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  api.listReportRuns
    .mockResolvedValueOnce([{ ...RUN, status: 'running', finished_at: null }])
    .mockResolvedValue([RUN]);
  renderPage('/reports?tab=history');
  await waitFor(() => expect(api.listReportRuns).toHaveBeenCalledTimes(1));
  await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
  expect(api.listReportRuns).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(6500); });
  expect(api.listReportRuns).toHaveBeenCalledTimes(2);      // idle: no more polls
  vi.useRealTimers();
});

it('History pins a deep-linked run that is not on the loaded page', async () => {
  api.listReportRuns.mockResolvedValue([RUN]);
  api.getReportRun.mockResolvedValue({ ...RUN, id: 'r9', initiative_id: 'i9',
    initiative_name: 'OLD01', created_at: '2026-01-01T00:00:00Z' });
  renderPage('/reports?tab=history&run=r9');
  expect(await screen.findByText('Linked run')).toBeTruthy();
  expect(api.getReportRun).toHaveBeenCalledWith('r9');
  // pinned above the loaded page, not merged into it
  expect(screen.getAllByRole('link').map((a) => a.textContent)).toEqual(['OLD01', 'NAP11']);
});

it('History ignores a deep-linked run the API will not hand over', async () => {
  api.listReportRuns.mockResolvedValue([RUN]);
  api.getReportRun.mockRejectedValue(new Error('404'));
  renderPage('/reports?tab=history&run=r9');
  await waitFor(() => expect(api.getReportRun).toHaveBeenCalledWith('r9'));
  expect(screen.queryByText('Linked run')).toBeNull();
  expect(screen.getAllByRole('link')).toHaveLength(1);
});

const mkRuns = (n: number, prefix: string): ReportRun[] =>
  Array.from({ length: n }, (_, i) => ({
    ...RUN, id: `${prefix}${i}`, created_at: `2026-09-09T12:${String(i % 60).padStart(2, '0')}:00Z`,
  }));

it('History "Load older" appends a page and disappears on a short one', async () => {
  const user = userEvent.setup();
  const first = mkRuns(100, 'a');
  api.listReportRuns.mockResolvedValueOnce(first).mockResolvedValueOnce(mkRuns(2, 'b'));
  renderPage('/reports?tab=history');
  const older = await screen.findByRole('button', { name: 'Load older' });
  expect(screen.getAllByRole('link')).toHaveLength(100);
  await user.click(older);
  await waitFor(() => expect(screen.getAllByRole('link')).toHaveLength(102));
  expect(api.listReportRuns).toHaveBeenLastCalledWith({ before: first[99].created_at, limit: 100 });
  expect(screen.queryByRole('button', { name: 'Load older' })).toBeNull();
});

const LEARNING_DEF: ReportDefinition = {
  id: 'd11', name: 'Learning compliance', description: 'Who signed what.',
  report_type: 'learning_compliance', options: { default_format: 'xlsx' },
  is_system: true, updated_at: '2026-10-26T10:00:00Z',
};

it('labels a Learning compliance definition by its type', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, LEARNING_DEF]);
  renderPage();
  const row = (await screen.findByText('Learning compliance', { selector: '.cell-primary' }))
    .closest('.dir-row') as HTMLElement;
  expect(within(row).getAllByText('Learning compliance')).toHaveLength(2);   // the name, then the type
  expect(within(row).queryByText('learning_compliance')).toBeNull();
});

it('a Learning compliance definition has no Generate without learning access (other rows keep it)', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, LEARNING_DEF]);
  const menuOf = async (name: string) => {
    const row = (await screen.findByText(name, { selector: '.cell-primary' }))
      .closest('.dir-row') as HTMLElement;
    return within(row).getByRole('button', { name: /actions/i });
  };
  const user = userEvent.setup();
  auth.can = (r) => r !== 'learning' && r !== 'wiki';
  renderPage();
  await user.click(await menuOf('Learning compliance'));
  expect(screen.queryByText('Generate')).toBeNull();
  await user.keyboard('{Escape}');
  await user.click(await menuOf('Move Report'));
  expect(screen.getByText('Generate')).toBeTruthy();
});

it('a learning manager can Generate a Learning compliance definition', async () => {
  api.listReportDefinitions.mockResolvedValue([...DEFS, LEARNING_DEF]);
  const user = userEvent.setup();
  renderPage();
  const row = (await screen.findByText('Learning compliance', { selector: '.cell-primary' }))
    .closest('.dir-row') as HTMLElement;
  await user.click(within(row).getByRole('button', { name: /actions/i }));
  expect(screen.getByText('Generate')).toBeTruthy();
});

it('with Learning off, a Learning compliance definition has no Generate, even for a learning manager', async () => {
  sys.learn = false;
  api.listReportDefinitions.mockResolvedValue([...DEFS, LEARNING_DEF]);
  const user = userEvent.setup();
  renderPage();
  const row = (await screen.findByText('Learning compliance', { selector: '.cell-primary' }))
    .closest('.dir-row') as HTMLElement;
  await user.click(within(row).getByRole('button', { name: /actions/i }));
  expect(screen.queryByText('Generate')).toBeNull();
});
