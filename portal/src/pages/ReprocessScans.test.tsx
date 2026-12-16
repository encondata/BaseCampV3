// @vitest-environment jsdom
/**
 * Developer › Reprocess scans. Covers: the page header; the empty state when
 * no move has device scans; the move picker (the house ComboBox) listing
 * "<name> · <n> scans"; picking a move showing its latest job; a dry run
 * waiting, then replaying, polled every 2 s until done, then the Changes
 * table (before → after with status labels, "—" when unchanged, the
 * Overwritten chip) and the skipped actions in plain words; "Nothing would
 * change."; the Apply confirm (house header copy, Apply queues an apply job
 * and the page follows it); a failed job's error; the 409 refusal; and
 * polling stopping once the job is done and when the page goes away.
 */

import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import {
  ApiError,
  type ScanReprocessChange, type ScanReprocessJob, type ScanReprocessMove, type ScanReprocessResults,
  type StatusValue,
} from '../lib/api';

const api = vi.hoisted(() => ({
  listScanReprocessMoves: vi.fn(),
  createScanReprocess: vi.fn(),
  getScanReprocess: vi.fn(),
  latestScanReprocess: vi.fn(),
  listStatusValues: vi.fn(),
}));

vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()),
  ...api,
}));

const { default: ReprocessScans } = await import('./ReprocessScans');

const MOVES: ScanReprocessMove[] = [
  { initiative_id: 'm1', name: 'Dallas lift', status: 'in_progress', scans: 70 },
  { initiative_id: 'm2', name: 'Austin lift', status: 'in_progress', scans: 12 },
];

const sv = (record_type: string, key: string, label: string) => ({
  record_type, key, label, description: '', color: '', sort_order: 0, is_active: true,
  usage_count: null, progress_weight: null, availability: null,
}) as StatusValue;

const STATUSES: StatusValue[] = [
  sv('asset', 'loaded', 'Loaded in system'),
  sv('asset', 'in_transit', 'In transit'),
  sv('asset', 'delivered', 'Delivered'),
  sv('asset', 'active', 'Active'),
  // another record type's label for the same key is never used
  sv('site', 'in_transit', 'Wrong label'),
];

const CHANGES: ScanReprocessChange[] = [
  {
    asset_id: 'a1', name: 'srv-01', serial_number: 'SN1',
    move_status: ['loaded', 'in_transit'], asset_status: ['active', 'active'],
    site: ['DC A', 'DC A'], location_detail: ['R1', 'R1'],
    source_verified: [false, false], destination_verified: [null, null],
    hand_edit_overwritten: false,
  },
  {
    asset_id: 'a2', name: 'srv-02', serial_number: null,
    move_status: [null, 'delivered'], asset_status: ['active', 'retired_x'],
    site: ['DC A', 'DC B'], location_detail: ['R1', null],
    source_verified: [false, true], destination_verified: [false, false],
    hand_edit_overwritten: true,
  },
];

function results(overrides: Partial<ScanReprocessResults> = {}): ScanReprocessResults {
  return {
    scans: 70, assets_touched: 5, assets_changed: 2, assets_unchanged: 3,
    hand_edits_overwritten: 1, containers_changed: 0, executions: 140,
    skipped: { not_sent_on_reprocess: 4, no_scan_location: 2 },
    changed: CHANGES,
    ...overrides,
  };
}

function job(overrides: Partial<ScanReprocessJob> = {}): ScanReprocessJob {
  return {
    id: 'job-1', initiative_id: 'm1', initiative_name: 'Dallas lift', mode: 'dry_run',
    status: 'queued', scans_total: 0, scans_done: 0, results: null, error: null,
    created_by_name: 'Dev User', created_at: '2026-12-16T10:00:00Z',
    started_at: null, finished_at: null,
    ...overrides,
  };
}

const DONE = job({ status: 'done', scans_total: 70, scans_done: 70, results: results() });

type User = ReturnType<typeof userEvent.setup>;

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true });
  Element.prototype.scrollIntoView = vi.fn();   // jsdom has none; ComboBox scrolls its active option
  api.listScanReprocessMoves.mockResolvedValue(MOVES);
  api.listStatusValues.mockResolvedValue(STATUSES);
  api.latestScanReprocess.mockResolvedValue(null);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const setup = () => userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

/** Let the 2 s poll fire and its answer land. */
const tick = () => act(() => vi.advanceTimersByTimeAsync(2000));

async function pickMove(user: User, label: string) {
  await user.click(await screen.findByRole('combobox', { name: 'Move' }));
  await user.click(await screen.findByRole('button', { name: label }));
}

const runButton = () => screen.getByRole('button', { name: 'Run dry run' }) as HTMLButtonElement;

/** Every body row of a table, as its cells' text. */
function bodyRows(name: string): string[][] {
  const table = screen.getByRole('table', { name });
  return [...table.querySelectorAll('tbody tr')].map((tr) =>
    [...tr.querySelectorAll('td')].map((td) => td.textContent ?? ''));
}

it('has the Developer header and hint', async () => {
  render(<ReprocessScans />);
  expect(screen.getByRole('heading', { level: 1, name: 'Reprocess scans' })).not.toBeNull();
  expect(document.querySelector('.dir-head .eyebrow')?.textContent).toBe('Developer');
  expect(document.querySelector('.dir-head .page-hint')?.textContent).toBe(
    "Run a move's device scans from the last 24 hours through the current status rules again, oldest first. "
    + "Portal status edits and off-move sightings aren't replayed, and no notifications are sent. "
    + "Rules with conditions are checked against today's statuses.",
  );
  await screen.findByRole('combobox', { name: 'Move' });
});

it('says there is nothing to replay when no move has device scans', async () => {
  api.listScanReprocessMoves.mockResolvedValue([]);
  render(<ReprocessScans />);
  const empty = (await screen.findByText('Nothing to replay')).closest('.dir-empty') as HTMLElement;
  expect(empty).not.toBeNull();
  expect(empty.textContent).toContain('No move has device scans from the last 24 hours.');
  expect(screen.queryByRole('combobox', { name: 'Move' })).toBeNull();
});

it('the picker is the house dropdown, listing each move with its scan count', async () => {
  const user = setup();
  render(<ReprocessScans />);
  await user.click(await screen.findByRole('combobox', { name: 'Move' }));
  expect(screen.getByRole('button', { name: 'Dallas lift · 70 scans' })).not.toBeNull();
  expect(screen.getByRole('button', { name: 'Austin lift · 12 scans' })).not.toBeNull();
  expect(document.querySelector('select')).toBeNull();
  expect(runButton().disabled).toBe(true);
});

it('picking a move shows its latest job', async () => {
  const user = setup();
  api.latestScanReprocess.mockResolvedValue(DONE);
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');

  expect(api.latestScanReprocess).toHaveBeenCalledWith('m1');
  expect(await screen.findByRole('table', { name: 'Changes' })).not.toBeNull();
  expect(runButton().disabled).toBe(false);
});

it('a dry run waits, replays, and lands on the Changes table, polled every 2 s', async () => {
  const user = setup();
  api.createScanReprocess.mockResolvedValue(job());
  api.getScanReprocess
    .mockResolvedValueOnce(job({ status: 'running', scans_total: 70, scans_done: 40 }))
    .mockResolvedValueOnce(DONE);
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(runButton());

  expect(api.createScanReprocess).toHaveBeenCalledWith('m1', 'dry_run');
  expect(await screen.findByText('Waiting for the scan worker…')).not.toBeNull();
  expect(runButton().disabled).toBe(true);
  expect(api.getScanReprocess).not.toHaveBeenCalled();

  await tick();
  expect(api.getScanReprocess).toHaveBeenCalledWith('job-1');
  expect(await screen.findByText('Replaying 40 of 70 scans…')).not.toBeNull();
  expect(runButton().disabled).toBe(true);

  await tick();
  expect(await screen.findByRole('table', { name: 'Changes' })).not.toBeNull();
  expect(screen.getByText(
    'Dry run · 70 scans · 2 assets would change · 3 unchanged · 1 hand edit overwritten · 0 containers changed',
  )).not.toBeNull();
  expect(bodyRows('Changes')).toEqual([
    ['srv-01', 'SN1', 'Loaded in system → In transit', '—', '—', '—'],
    ['srv-02', '—', '— → Delivered', 'Active → retired_x', 'DC A, R1 → DC B', 'Overwritten'],
  ]);
  const table = screen.getByRole('table', { name: 'Changes' });
  expect([...table.querySelectorAll('th')].map((th) => th.textContent)).toEqual([
    'Asset', 'Serial', 'Move status', 'Asset status', 'Location', 'Hand edit',
  ]);
  const chip = within(table).getByText('Overwritten');
  expect(chip.className).toBe('chip c-amber');
  expect(within(table).getByText('srv-01').tagName).toBe('B');

  expect(bodyRows('Skipped actions')).toEqual([
    ['Not sent during a reprocess', '4'],
    ['The scan had no site or location', '2'],
  ]);
  expect(runButton().disabled).toBe(false);
  expect(screen.getByRole('button', { name: 'Apply to move…' })).not.toBeNull();
});

it('polling stops once the job is done', async () => {
  const user = setup();
  api.createScanReprocess.mockResolvedValue(job());
  api.getScanReprocess.mockResolvedValue(DONE);
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(runButton());
  await tick();
  expect(await screen.findByRole('table', { name: 'Changes' })).not.toBeNull();
  expect(api.getScanReprocess).toHaveBeenCalledTimes(1);

  await tick();
  await tick();
  await tick();
  expect(api.getScanReprocess).toHaveBeenCalledTimes(1);
});

it('polling stops when the page goes away', async () => {
  const user = setup();
  api.createScanReprocess.mockResolvedValue(job());
  api.getScanReprocess.mockResolvedValue(job({ status: 'running', scans_total: 70, scans_done: 10 }));
  const { unmount } = render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(runButton());
  await tick();
  expect(api.getScanReprocess).toHaveBeenCalledTimes(1);

  unmount();
  await tick();
  await tick();
  expect(api.getScanReprocess).toHaveBeenCalledTimes(1);
});

it('a dry run with nothing to change says so, with no table and no Apply', async () => {
  const user = setup();
  api.latestScanReprocess.mockResolvedValue(job({
    status: 'done', scans_total: 70, scans_done: 70,
    results: results({ assets_changed: 0, assets_unchanged: 5, hand_edits_overwritten: 0, changed: [], skipped: {} }),
  }));
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');

  expect(await screen.findByText('Nothing would change.')).not.toBeNull();
  expect(screen.queryByRole('table', { name: 'Changes' })).toBeNull();
  expect(screen.queryByRole('table', { name: 'Skipped actions' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Apply to move…' })).toBeNull();
});

it('Apply to move… confirms in the house header, then queues an apply job and follows it', async () => {
  const user = setup();
  api.latestScanReprocess.mockResolvedValue(DONE);
  api.createScanReprocess.mockResolvedValue(job({ id: 'job-2', mode: 'apply' }));
  api.getScanReprocess.mockResolvedValue(job({
    id: 'job-2', mode: 'apply', status: 'done', scans_total: 70, scans_done: 70, results: results(),
  }));
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(await screen.findByRole('button', { name: 'Apply to move…' }));

  const dialog = screen.getByRole('dialog', { name: 'Apply to Dallas lift' });
  expect(dialog.className).toContain('modal-card');
  expect(within(dialog).getByText('Reprocess scans').className).toBe('eyebrow');
  expect(within(dialog).getByRole('heading', { level: 3, name: 'Apply to Dallas lift' })).not.toBeNull();
  expect(within(dialog).getByText("Replays 70 scans and changes 2 assets. This can't be undone.").className)
    .toBe('page-hint');
  expect(within(dialog).getByRole('button', { name: 'Cancel' })).not.toBeNull();

  await user.click(within(dialog).getByRole('button', { name: 'Apply' }));
  expect(api.createScanReprocess).toHaveBeenCalledWith('m1', 'apply');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(await screen.findByText('Waiting for the scan worker…')).not.toBeNull();

  await tick();
  expect(api.getScanReprocess).toHaveBeenCalledWith('job-2');
  expect(await screen.findByText(
    'Applied · 70 scans · 2 assets changed · 3 unchanged · 1 hand edit overwritten · 0 containers changed',
  )).not.toBeNull();
  expect(screen.queryByRole('button', { name: 'Apply to move…' })).toBeNull();
});

it('Cancel closes the confirm without queuing anything', async () => {
  const user = setup();
  api.latestScanReprocess.mockResolvedValue(DONE);
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(await screen.findByRole('button', { name: 'Apply to move…' }));
  await user.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(api.createScanReprocess).not.toHaveBeenCalled();
});

it("a failed job shows the job's error", async () => {
  const user = setup();
  api.latestScanReprocess.mockResolvedValue(job({
    status: 'failed', error: 'Rule "Loaded" failed on scan ABC at 10:02', scans_total: 70, scans_done: 12,
  }));
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');

  const err = await screen.findByText('Rule "Loaded" failed on scan ABC at 10:02');
  expect(err.className).toContain('pf-error');
  expect(screen.queryByRole('table', { name: 'Changes' })).toBeNull();
});

it('a move that already has a job running says so', async () => {
  const user = setup();
  api.createScanReprocess.mockRejectedValue(new ApiError(409, 'reprocess_in_progress'));
  render(<ReprocessScans />);
  await pickMove(user, 'Dallas lift · 70 scans');
  await user.click(runButton());

  const err = await screen.findByText('A reprocess for this move is already running.');
  expect(err.className).toContain('pf-error');
});
