// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';

const authMock = vi.hoisted(() => ({
  canSites: true, canWorkers: true, canTrucks: true, canInitiatives: true, canAssets: true,
  canTime: true,
  denied: new Set<string>(),       // resource:action pairs refused on top of the flags
}));
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    person: { id: 'me-1', display_name: 'Me' }, roles: ['admin'], maxRank: 60, godMode: false,
    can: (resource: string, action = 'view') => !authMock.denied.has(`${resource}:${action}`) &&
      (resource === 'sites' ? authMock.canSites
        : resource === 'workers' ? authMock.canWorkers
        : resource === 'trucks' ? authMock.canTrucks
        : resource === 'initiatives' ? authMock.canInitiatives
        : resource === 'assets' ? authMock.canAssets
        : resource === 'time' ? authMock.canTime : true),
    preferences: { list_prefs: {} }, updatePreferences: vi.fn(),
  }),
}));
afterEach(() => {
  cleanup();
  authMock.canSites = true;
  authMock.canWorkers = true;
  authMock.canTrucks = true;
  authMock.canInitiatives = true;
  authMock.canAssets = true;
  authMock.canTime = true;
  authMock.denied.clear();
});
const { default: BulkActions } = await import('./BulkActions');
const { LIST_FIT } = await import('../lib/listTools');

/** A tool's row in the list, found by its name cell. */
const rowOf = (title: string) =>
  screen.getByText(title, { selector: '.cell-primary' }).closest('.dir-row') as HTMLElement;
/** Click a tool's row (not its Actions button). */
const clickRow = (title: string) => fireEvent.click(rowOf(title).querySelector('.row-main') as HTMLElement);

it('renders the empty state until tools are added', () => {
  authMock.canSites = false;
  authMock.canWorkers = false;
  authMock.canTrucks = false;
  authMock.canInitiatives = false;
  authMock.canAssets = false;
  authMock.canTime = false;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByRole('heading', { name: 'Bulk Actions' })).toBeTruthy();
  expect(screen.getByText('Nothing here yet')).toBeTruthy();
  expect(screen.getByText('Bulk tools will appear here as they are added.')).toBeTruthy();
});

it('lists every tool as a row of the standard list when the viewer can run them all', () => {
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByText('Add or update sites in bulk')).toBeTruthy();
  expect(document.querySelectorAll('.dir-list .dir-row')).toHaveLength(9);
  expect(screen.getAllByRole('button', { name: 'Actions' })).toHaveLength(9);
  expect(screen.getByText('9 of 9 shown')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();     // no row buttons left
  expect(document.querySelector('.bulk-card')).toBeNull();
});

it('shows each tool\'s Works on chip and description in its row', () => {
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  const sites = rowOf('Add or update sites in bulk');
  expect(within(sites).getByText('Sites', { selector: '.chip' })).toBeTruthy();
  expect(within(sites).getByText(
    'Download a template or the current list, fill it in, upload it, and review adds and updates before applying.',
  )).toBeTruthy();
  expect(within(rowOf('Convert Raw F-T')).getByText('Initiatives', { selector: '.chip' })).toBeTruthy();
  expect(within(rowOf('Add time punches in bulk')).getByText('Time', { selector: '.chip' })).toBeTruthy();
});

it('the search box narrows the rows by name, Works on, or description', () => {
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  fireEvent.change(screen.getByPlaceholderText('Filter this list…'), { target: { value: 'fleet' } });
  expect(document.querySelectorAll('.dir-list .dir-row')).toHaveLength(1);
  expect(rowOf('Add or update trucks in bulk')).toBeTruthy();
  expect(screen.getByText('1 of 9 shown')).toBeTruthy();
  fireEvent.change(screen.getByPlaceholderText('Filter this list…'), { target: { value: 'initiatives' } });
  expect(document.querySelectorAll('.dir-list .dir-row')).toHaveLength(4);
  fireEvent.change(screen.getByPlaceholderText('Filter this list…'), { target: { value: 'zzz' } });
  expect(screen.getByText('No matches')).toBeTruthy();
});

it('the row\'s Actions menu opens the tool too, and opening the menu is not a row click', () => {
  render(
    <MemoryRouter initialEntries={['/bulk']}>
      <Routes>
        <Route path="/bulk" element={<BulkActions />} />
        <Route path="/bulk/trucks" element={<div>trucks bulk page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(within(rowOf('Add or update trucks in bulk')).getByRole('button', { name: 'Actions' }));
  expect(screen.queryByText('trucks bulk page')).toBeNull();
  fireEvent.click(screen.getByRole('menuitem', { name: 'Open' }));
  expect(screen.getByText('trucks bulk page')).toBeTruthy();
});

it('fits the default columns at the page width', () => {
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  const row = rowOf('Add or update sites in bulk');
  const card = row.closest('.dir-list') as HTMLElement;
  expect(card.classList.contains('list-scroll')).toBe(true);
  const head = card.querySelector('.list-head') as HTMLElement;
  const main = row.querySelector('.row-main') as HTMLElement;
  expect(head.style.gridTemplateColumns).toMatch(/^minmax\(\d+px, [\d.]+fr\)/);
  expect(main.style.gridTemplateColumns).toBe(head.style.gridTemplateColumns);
  expect(row.style.minWidth).toBe(head.style.minWidth);
  // Fit: default columns + the 88px Actions track ≤ LIST_FIT.page
  expect(parseInt(head.style.minWidth, 10)).toBeLessThanOrEqual(LIST_FIT.page);
});

it('lists the workers row only when the viewer can add workers', () => {
  authMock.canWorkers = false;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Add or update workers in bulk')).toBeNull();
  cleanup();
  authMock.canWorkers = true;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByText('Add or update workers in bulk')).toBeTruthy();
});

it('lists the trucks row only when the viewer can add trucks', () => {
  authMock.canTrucks = false;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Add or update trucks in bulk')).toBeNull();
  cleanup();
  authMock.canTrucks = true;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByText('Add or update trucks in bulk')).toBeTruthy();
});

it(`links the "Add or update a job's team in bulk" row to /bulk/initiative-people when the viewer can change initiatives`, () => {
  render(
    <MemoryRouter initialEntries={['/bulk']}>
      <Routes>
        <Route path="/bulk" element={<BulkActions />} />
        <Route path="/bulk/initiative-people" element={<div>initiative-people page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  expect(screen.getByText("Add or update a job's team in bulk")).toBeTruthy();
  clickRow("Add or update a job's team in bulk");
  expect(screen.getByText('initiative-people page')).toBeTruthy();
});

it('lists the assets row only when the viewer can change assets, and links it to /bulk/assets', () => {
  authMock.canAssets = false;
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Update assets in bulk')).toBeNull();
  cleanup();
  authMock.canAssets = true;
  render(
    <MemoryRouter initialEntries={['/bulk']}>
      <Routes>
        <Route path="/bulk" element={<BulkActions />} />
        <Route path="/bulk/assets" element={<div>assets bulk page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  expect(screen.getByText('Update assets in bulk')).toBeTruthy();
  clickRow('Update assets in bulk');
  expect(screen.getByText('assets bulk page')).toBeTruthy();
});

it('lists the "Create a move in steps" row and links it to /bulk/new-move', () => {
  render(
    <MemoryRouter initialEntries={['/bulk']}>
      <Routes>
        <Route path="/bulk" element={<BulkActions />} />
        <Route path="/bulk/new-move" element={<div>new move page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  expect(within(rowOf('Create a move in steps')).getByText(
    'The move, its From-To assets, crates, and trucks — reviewed, then created together.')).toBeTruthy();
  clickRow('Create a move in steps');
  expect(screen.getByText('new move page')).toBeTruthy();
});

it('hides the "Create a move in steps" row from an admin without trucks:add or containers:add', () => {
  for (const missing of ['trucks:add', 'containers:add']) {
    authMock.denied.clear();
    authMock.denied.add(missing);
    render(<MemoryRouter><BulkActions /></MemoryRouter>);
    expect(screen.queryByText('Create a move in steps'), missing).toBeNull();
    expect(screen.getByText('Add or update sites in bulk')).toBeTruthy();     // others unchanged
    cleanup();
  }
});

it('lists the time punches row only for time:add', () => {
  authMock.denied.add('time:add');
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Add time punches in bulk')).toBeNull();
  cleanup();
  authMock.denied.clear();
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByText('Add time punches in bulk')).toBeTruthy();
  expect(screen.getByText('Load shifts from a spreadsheet or another timekeeping system. Workers, jobs, and sites are matched by name; review every shift before adding.')).toBeTruthy();
});

it('lists the "Convert Raw F-T" row for initiatives:change and links it to /bulk/convert-raw-ft', () => {
  authMock.denied.add('initiatives:change');
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Convert Raw F-T')).toBeNull();
  cleanup();
  authMock.denied.clear();
  render(
    <MemoryRouter initialEntries={['/bulk']}>
      <Routes>
        <Route path="/bulk" element={<BulkActions />} />
        <Route path="/bulk/convert-raw-ft" element={<div>convert raw ft page</div>} />
      </Routes>
    </MemoryRouter>,
  );
  expect(within(rowOf('Convert Raw F-T')).getByText(
    "Upload a customer's raw F-T, match its columns to ours, and download a file ready for the From-To import.")).toBeTruthy();
  clickRow('Convert Raw F-T');
  expect(screen.getByText('convert raw ft page')).toBeTruthy();
});

it('lists the assign-workers row only with initiatives change plus workers add and change', () => {
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.getByText('Assign workers from a template')).toBeTruthy();
  cleanup();
  authMock.denied.add('workers:change');
  render(<MemoryRouter><BulkActions /></MemoryRouter>);
  expect(screen.queryByText('Assign workers from a template')).toBeNull();
});
