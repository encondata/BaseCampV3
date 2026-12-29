// @vitest-environment jsdom
/**
 * Move-assets bulk import page — covers the fix-surface + reprocess flow
 * added on top of the existing upload -> validate -> commit sequence: the
 * missing-make/models card grouping review rows by their unmatched text,
 * the footer's "Reprocess N flagged" action (which swaps the polled job
 * for the reprocess child job the API hands back), and the child-job
 * banner shown once a job carries options.reprocess_of. Mocking style
 * mirrors NotificationGroupDetail.test.tsx (hoisted react-router-dom /
 * AuthContext / lib/api mocks).
 */

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as XLSX from 'xlsx';

import {
  ApiError, type FtMatches, type FtUpload, type ImportJobOut, type ImportRowDetail, type InitiativeDetail,
} from '../lib/api';
import { longDate } from '../lib/format';
import type { ImportReportFile } from '../lib/importReport';
import { clearHandedOffImportFile, handOffImportFile, peekHandedOffImportFile } from '../lib/importHandoff';
import { LIST_FIT } from '../lib/listTools';
import { FT_TEMPLATE, rowsOf, sheetFile, xlsxFile } from '../test/rawFt';
import ImportMoveAssets from './ImportMoveAssets';

const state = vi.hoisted(() => ({ id: 'i1' }));

vi.mock('react-router-dom', async (importActual) => ({
  ...(await importActual<typeof import('react-router-dom')>()),
  useParams: () => ({ id: state.id }),
}));

const auth = vi.hoisted(() => {
  const s: { can: (resource: string, action: string) => boolean } = { can: () => true };
  return s;
});

const session = vi.hoisted(() => ({ person: { display_name: 'Jimmy Henderson' } }));

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ can: auth.can, person: session.person }),
}));

const report = vi.hoisted(() => ({ downloadImportReport: vi.fn() }));

vi.mock('../lib/importReport', async (importActual) => ({
  ...(await importActual<typeof import('../lib/importReport')>()),
  ...report,
}));

const api = vi.hoisted(() => ({
  getInitiative: vi.fn(),
  getImportJob: vi.fn(),
  commitImportJob: vi.fn(),
  cancelImportJob: vi.fn(),
  createMoveAssetImportJob: vi.fn(),
  downloadMoveAssetTemplate: vi.fn(),
  reprocessImportJob: vi.fn(),
  getMoveAssetTemplateColumns: vi.fn(),
  getFtMatches: vi.fn(),
}));

vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()),
  ...api,
}));

beforeEach(() => {
  api.getMoveAssetTemplateColumns.mockResolvedValue(FT_TEMPLATE);
  api.getFtMatches.mockResolvedValue(null);
});

afterEach(() => {
  cleanup();
  clearHandedOffImportFile('i1');
  clearHandedOffImportFile('i2');
  vi.resetAllMocks();
  auth.can = () => true;
});

const fileInput = () => document.querySelector('input[type="file"]') as HTMLInputElement;

/** Drop a file once the page takes one. */
async function drop(file: File) {
  await waitFor(() => expect(fileInput().disabled).toBe(false));
  await userEvent.upload(fileInput(), file);
}

/** A file in our own template. */
const ourFile = () => sheetFile([['Serial Number', 'Asset Name'], ['SN1', 'web-01']], 'assets.xlsx');

const INITIATIVE: InitiativeDetail = {
  id: 'i1', name: 'NAP11 Move', initiative_type: 'move',
} as unknown as InitiativeDetail;

/** A completed commit job: 1 created row + 2 review rows sharing one
 *  unmatched make/model string ("Dell Dell PowerEdge R720"). */
function commitJob(overrides: Partial<ImportJobOut> = {}): ImportJobOut {
  return {
    id: 'job-1', initiative_id: 'i1', kind: 'move_assets', filename: 'assets.csv',
    options: { make_model_mode: 'fuzzy', generate_serials: false },
    phase: 'commit', status: 'completed',
    total_rows: 3, processed_rows: 3, created_count: 1, updated_count: 0, error_count: 0,
    results: {
      summary: { created: 1, updated: 0, review: 2, error: 0 },
      details: [
        { row: 1, serial_number: 'SN1', status: 'created', message: 'Created' },
        {
          row: 2, serial_number: 'SN2', status: 'review',
          message: "Make/Model 'Dell Dell PowerEdge R720' not found",
        },
        {
          row: 3, serial_number: 'SN3', status: 'review',
          message: "Make/Model 'Dell Dell PowerEdge R720' not found",
        },
      ],
    },
    error: null, created_at: '2026-09-01T00:00:00Z',
    started_at: '2026-09-01T00:00:01Z', finished_at: '2026-09-01T00:00:02Z',
    ...overrides,
  } as ImportJobOut;
}

it('groups review rows into a missing-make/models card', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  // Drive the page into the completed-job view the same way a real user
  // would — drop a file and validate — with createMoveAssetImportJob mocked
  // straight to a completed commit-phase job.
  const job = commitJob();
  api.createMoveAssetImportJob.mockResolvedValue(job);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');

  // Drive the page into the completed-job view via drop-in file + validate,
  // matching how a real user reaches this screen.
  await drop(ourFile());
  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));

  await screen.findByText('1 missing make/model');
  expect(screen.getByText('Dell Dell PowerEdge R720')).toBeTruthy();
  expect(screen.getByText('2 rows')).toBeTruthy();
  expect(screen.getAllByText('Fix…')).toHaveLength(2);
});

it('reprocess swaps the polled job for the child job and shows its banner', { timeout: 10000 }, async () => {
  const parent = commitJob();
  const child = commitJob({
    id: 'job-2', phase: 'validate', status: 'queued',
    options: { ...parent.options, reprocess_of: 'job-1', only_rows: [2, 3] },
    results: null, processed_rows: 0,
  });
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(parent);
  api.reprocessImportJob.mockResolvedValue(child);
  api.getImportJob.mockResolvedValue(child);

  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');

  await drop(ourFile());
  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));

  const reprocessBtn = await screen.findByRole('button', { name: 'Reprocess 2 flagged' });
  await userEvent.click(reprocessBtn);

  await waitFor(() => expect(api.reprocessImportJob).toHaveBeenCalledWith('job-1'));
  // the page now polls the CHILD id, not the parent's — the poll interval
  // is 2s, so give this a longer-than-default waitFor window.
  await waitFor(() => expect(api.getImportJob).toHaveBeenCalledWith('job-2'), { timeout: 4000 });
  expect(api.getImportJob).not.toHaveBeenCalledWith('job-1');

  await screen.findByText('Reprocessing 2 flagged rows from the earlier run.');
});

it('read-only users see a hint instead of fix actions', async () => {
  auth.can = () => false;
  const job = commitJob();
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(job);

  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');

  await drop(ourFile());
  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));

  await screen.findByText('1 missing make/model');
  expect(screen.getByText('Ask an admin to add these models.')).toBeTruthy();
  expect(screen.queryByText('Create model…')).toBeNull();
  expect(screen.queryByText('Map to existing…')).toBeNull();
  expect(screen.queryByText('Fix…')).toBeNull();
});

it('report list: column floors, shared template + minimum, sideways-scroll card', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(commitJob());

  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');

  await drop(ourFile());
  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));

  const row = (await screen.findByText('SN1')).closest('.dir-row') as HTMLElement;
  const card = row.closest('.dir-list') as HTMLElement;
  expect(card.classList.contains('list-scroll')).toBe(true);
  const head = card.querySelector('.list-head') as HTMLElement;
  const main = row.querySelector('.row-main') as HTMLElement;
  expect(head.style.gridTemplateColumns).toBe('70px 160px 130px minmax(220px, 1fr)');
  expect(main.style.gridTemplateColumns).toBe(head.style.gridTemplateColumns);
  expect(row.style.minWidth).toBe(head.style.minWidth);
  // Fit: default columns ≤ LIST_FIT.initPanel (1134px — the report card is an
  // .init-panel, 18px padding plus a 1px border each side off the measured
  // 1174px page width).
  expect(parseInt(head.style.minWidth, 10)).toBeLessThanOrEqual(LIST_FIT.initPanel);
});

// ── From-To import report (.xlsx) ────────────────────────────────────

afterEach(() => { vi.useRealTimers(); });

const REPORT_BUTTON = { name: 'Download report (.xlsx)' };

/** Upload + validate, with createMoveAssetImportJob answering `next`. */
async function showJob(next: ImportJobOut) {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(next);
  api.getImportJob.mockResolvedValue(next);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
  await drop(ourFile());
  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));
}

it('offers the report after a completed check', async () => {
  await showJob(commitJob({ phase: 'validate' }));
  expect(await screen.findByRole('button', REPORT_BUTTON)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Start over' })).toBeTruthy();
});

it('offers the report after a completed import', async () => {
  await showJob(commitJob());
  await screen.findByText('Import complete');
  expect(screen.getByRole('button', REPORT_BUTTON)).toBeTruthy();
});

it('hides the report while a job is running', async () => {
  await showJob(commitJob({
    phase: 'validate', status: 'running', processed_rows: 1, results: null,
  }));
  await screen.findByText('Checking the file…');
  expect(screen.queryByRole('button', REPORT_BUTTON)).toBeNull();
});

it.each([
  ['failed', 'Import failed'],
  ['cancelled', 'Validation cancelled.'],
] as const)('hides the report on a %s job', async (status, shown) => {
  await showJob(commitJob({
    phase: 'validate', status, error: status === 'failed' ? 'invalid_csv' : null,
  }));
  await screen.findByText(shown);
  expect(screen.queryByRole('button', REPORT_BUTTON)).toBeNull();
});

/** Rows with these results, numbered from 2 on. */
const results = (counts: Partial<Record<ImportRowDetail['status'], number>>) => {
  const statuses = (Object.keys(counts) as ImportRowDetail['status'][]).flatMap(
    (status) => Array.from({ length: counts[status]! }, () => status));
  return { summary: {}, details: statuses.map((status, i): ImportRowDetail => (
    { row: i + 2, serial_number: `SN${i + 2}`, status, message: status })) };
};
const headline = () => document.querySelector('.imp-report-headline')?.textContent;
const importButton = () => screen.getByRole('button', { name: /^Import( \d+ rows)?$/ }) as HTMLButtonElement;

describe('unchanged rows', () => {
  it.each([
    [{ created: 2, updated: 10, unchanged: 40 }, 'Ready to import 12 rows, 40 unchanged', 'Import 12 rows'],
    [{ updated: 1, unchanged: 40, review: 3 }, 'Ready to import 1 row, 40 unchanged', 'Import 1 rows'],
    [{ created: 2, review: 1 }, 'Ready to import 2 rows', 'Import 2 rows'],
  ] as const)('are named after the rows to import: %o', async (counts, text, button) => {
    await showJob(commitJob({ phase: 'validate', results: results(counts) }));
    await screen.findByText('Review', { selector: '.eyebrow-sm' });
    expect(headline()).toBe(text);
    expect(importButton().textContent).toBe(button);
    expect(importButton().disabled).toBe(false);
  });

  it('can be imported on their own: this version of each row is still stored', async () => {
    api.commitImportJob.mockResolvedValue(commitJob({ results: results({ unchanged: 40 }) }));
    await showJob(commitJob({ phase: 'validate', results: results({ unchanged: 40 }) }));
    await screen.findByText('No changes in 40 rows');
    expect(importButton().textContent).toBe('Import');
    expect(importButton().disabled).toBe(false);
    await userEvent.click(importButton());
    await screen.findByText('Import complete');
    expect(api.commitImportJob).toHaveBeenCalledWith('job-1', undefined);
    expect(headline()).toBe('Imported: 0 created, 0 updated, 40 unchanged');
  });

  it("don't open Import while a flagged row has no choice", async () => {
    const some = results({ unchanged: 3, conflict: 1 });
    await showJob(commitJob({ phase: 'validate', results: some }));
    await screen.findByText('No changes in 3 rows');
    expect(importButton().disabled).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Skip all' }));
    expect(importButton().disabled).toBe(false);
    expect(importButton().textContent).toBe('Import');
    await userEvent.click(screen.getByRole('button', { name: 'Continue all' }));
    expect(headline()).toBe('Ready to import 1 row, 3 unchanged');
    expect(importButton().textContent).toBe('Import 1 rows');
  });

  it('are not there: nothing to import stays so', async () => {
    await showJob(commitJob({ phase: 'validate', results: results({ review: 2 }) }));
    await screen.findByText('Nothing to import');
    expect(importButton().disabled).toBe(true);
    expect(importButton().textContent).toBe('Import 0 rows');
  });

  it.each([
    [{ created: 3, updated: 2, unchanged: 40, skipped: 1 }, 'Imported: 3 created, 2 updated, 40 unchanged, 1 skipped'],
    [{ created: 3, updated: 2 }, 'Imported: 3 created, 2 updated'],
  ] as const)('are counted after the import: %o', async (counts, text) => {
    await showJob(commitJob({ results: results(counts) }));
    await screen.findByText('Import complete');
    expect(headline()).toBe(text);
  });
});

it('says what an interrupted import kept, how to finish it, and what to check after', async () => {
  await showJob(commitJob({ status: 'failed', error: 'interrupted', results: null }));
  await screen.findByText('Import failed');
  expect(screen.getByText('The import stopped partway and was not restarted. Rows saved before it '
    + 'stopped are kept. Upload the file again to finish. Rows without a serial number may be '
    + 'added twice, so check those afterward.')).toBeTruthy();
});

it('says that an interrupted check imported nothing', async () => {
  await showJob(commitJob({
    phase: 'validate', status: 'failed', error: 'interrupted', results: null,
  }));
  await screen.findByText('Import failed');
  expect(screen.getByText('The check stopped partway and was not restarted. Nothing was imported. '
    + 'Upload the file again.')).toBeTruthy();
});

it('downloads the report under the move name and today\'s local date', async () => {
  await showJob(commitJob());
  const button = await screen.findByRole('button', REPORT_BUTTON);

  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(2026, 8, 25, 9, 30));
  await userEvent.click(button);

  await waitFor(() => expect(report.downloadImportReport).toHaveBeenCalledTimes(1));
  const file = report.downloadImportReport.mock.calls[0][0] as ImportReportFile;
  expect(file.filename).toBe('nap11-move-from-to-import-2026-09-25.xlsx');
  const summary = XLSX.utils.sheet_to_json<[string, string | number]>(
    file.workbook.Sheets.Summary, { header: 1 });
  expect(summary).toContainEqual(['Move', 'NAP11 Move']);
  expect(summary).toContainEqual(['File', 'assets.csv']);
  expect(summary).toContainEqual(['Report', 'Import']);
  expect(summary).toContainEqual(['Generated by', 'Jimmy Henderson']);
});

// ── Generate serial numbers defaults to on ───────────────────────────

it('Generate serial numbers is on by default, with the gnrtd copy, and the check sends it', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(commitJob({ phase: 'validate' }));
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
  await drop(ourFile());

  const box = screen.getByRole('checkbox', { name: /Generate serial numbers/ }) as HTMLInputElement;
  expect(box.checked).toBe(true);
  expect(screen.getByText(
    'Rows with a blank serial number get one generated (gnrtd-xxxxxx), unique across every asset.',
  )).toBeTruthy();

  await userEvent.click(await screen.findByRole('button', { name: /Validate file/ }));
  await waitFor(() => expect(api.createMoveAssetImportJob).toHaveBeenCalledWith(
    'i1', expect.any(File), expect.objectContaining({ makeModelMode: 'fuzzy', generateSerials: true })));
});

// ── File handed off from Convert Raw F-T ─────────────────────────────

const FT: FtUpload = { header_row: 3, names: { 'Asset Name': 'Hostname', 'Serial Number': null }, matches: null };

it('loads a handed-off file, shows the note, clears the handoff, and validates it with its ft', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(commitJob({ phase: 'validate' }));
  const handed = new File(['a,b'], 'acme.xlsx');
  handOffImportFile('i1', handed, FT);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');

  expect(screen.getByText('acme.xlsx')).toBeTruthy();
  const note = screen.getByText('This file came from Convert Raw F-T.');
  // right under the drop zone it describes, above the import options
  expect(note.previousElementSibling?.classList.contains('imp-dropzone')).toBe(true);
  expect(peekHandedOffImportFile('i1')).toBeNull();      // consumed by the mount effect

  await waitFor(() => expect((screen.getByRole('button', { name: 'Validate file' }) as HTMLButtonElement).disabled).toBe(false));
  await userEvent.click(screen.getByRole('button', { name: 'Validate file' }));
  await waitFor(() => expect(api.createMoveAssetImportJob).toHaveBeenCalledWith(
    'i1', handed, { makeModelMode: 'fuzzy', generateSerials: true, ft: FT }));
});

it('shows no note when nothing was handed off', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
  expect(screen.queryByText('This file came from Convert Raw F-T.')).toBeNull();
  expect((screen.getByRole('button', { name: /Validate file/ }) as HTMLButtonElement).disabled).toBe(true);
});

it('ignores a file handed off for a different move', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  handOffImportFile('i2', new File(['a,b'], 'other.xlsx'), FT);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
  expect(screen.queryByText('other.xlsx')).toBeNull();
  expect(screen.queryByText('This file came from Convert Raw F-T.')).toBeNull();
  expect(peekHandedOffImportFile('i2')).not.toBeNull();
});

it('drops the note and the ft once a different file is picked', async () => {
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.createMoveAssetImportJob.mockResolvedValue(commitJob({ phase: 'validate' }));
  handOffImportFile('i1', new File(['a,b'], 'acme.xlsx'), FT);
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
  await drop(ourFile());
  expect(screen.queryByText('This file came from Convert Raw F-T.')).toBeNull();
  await userEvent.click(await screen.findByRole('button', { name: 'Validate file' }));
  await waitFor(() => expect(api.createMoveAssetImportJob).toHaveBeenCalledTimes(1));
  const [, sent, options] = api.createMoveAssetImportJob.mock.calls[0];
  expect(await rowsOf(sent)).toEqual([['Serial Number', 'Asset Name'], ['SN1', 'web-01']]);
  expect(options.ft).not.toBe(FT);
});

// ── A client's raw F-T ───────────────────────────────────────────────

const LOAD_FAILED = "Couldn't load the column matches. Reload the page to try again.";
const NO_SERIAL = "Serial Number isn't matched. With Generate serial numbers on, a row updates an asset on the move only "
  + 'when it has the same name and a generated serial number. Every other row is added as a new asset. '
  + 'With it off, the rows are rejected.';
const SAVED_AT = '2026-12-01T15:00:00Z';
const NOW = '2026-12-28T15:00:00Z';
const lastTime = (at: string) => `Matched the same way as last time (${longDate(at)})`;

/** A client's list, with a column of ports and one of addresses. */
const RAW = [
  ['Acme move list'],
  ['Hostname', 'S/N', 'Future Rack', 'Notes', 'DATA 1', 'iDRAC IP'],
  ['web-01', 'SN1', 'R1', 'keep-1', 'gi1/0/1', '10.0.0.1'],
  ['web-02', 'SN2', 'R2', 'keep-2', 'gi1/0/2', '10.0.0.2'],
];
const LOADING = 'Loading the column matches…';
const NOT_SAVED = 'Not saved: DATA 1, iDRAC IP';
const SECRET = /DATA 1|iDRAC|gi1\/0|10\.0\.0/;
/** What the move remembers once RAW was matched as suggested. */
const SAVED: FtMatches = {
  columns: {
    hostname: { header: 'Hostname', target: 'asset_name' },
    's/n': { header: 'S/N', target: 'serial_number' },
    'future rack': { header: 'Future Rack', target: 'destination_rack' },
    notes: { header: 'Notes', target: null },
    'data 1': { header: 'DATA 1', target: null, stripped: true },
    'idrac ip': { header: 'iDRAC IP', target: null, stripped: true },
  },
  last_targets: ['serial_number', 'asset_name', 'destination_rack'],
  sheet: 'Sheet1', header_row: 2, saved_at: SAVED_AT,
};

/** A promise to settle later. */
function later<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, no) => { resolve = ok; reject = no; });
  return { promise, resolve, reject };
}

/** The jobs answer at once, and the move remembers what is uploaded, as the
 *  server does. `status` is how the check ends. */
function serve(saved: FtMatches | null = null, status: ImportJobOut['status'] = 'completed') {
  let remembered = saved;
  let n = 0;
  api.getInitiative.mockResolvedValue(INITIATIVE);
  api.getFtMatches.mockImplementation(async () => remembered);
  api.createMoveAssetImportJob.mockImplementation(async (_id: string, _file: File, opts: { ft?: FtUpload | null }) => {
    if (opts.ft?.matches) remembered = { ...opts.ft.matches, saved_at: NOW };
    n += 1;
    return commitJob({ id: `job-${n}`, phase: 'validate', status });
  });
  api.commitImportJob.mockImplementation(async (id: string) => commitJob({ id }));
}

async function openPage() {
  render(<MemoryRouter><ImportMoveAssets /></MemoryRouter>);
  await screen.findByText('NAP11 Move');
}

/** Drop a file and wait until it is read. */
async function read(file: File) {
  await drop(file);
  await waitFor(() => expect(screen.queryByText('Reading the file…')).toBeNull());
}

const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const press = (name: string) => userEvent.click(button(name));
const step = () => document.querySelector('.imp-stepper-label.active')!.textContent;
const cards = () => [...document.querySelectorAll('.imp-card')] as HTMLElement[];
const cardOf = (text: string) => screen.getByText(text).closest('.imp-card') as HTMLElement;
const matchTable = () => screen.queryByRole('table', { name: 'Column matches' });
const comboOf = (header: string) => screen.getByLabelText(`Our column for ${header}`) as HTMLInputElement;
function pick(header: string, target: string) {
  fireEvent.focus(comboOf(header));
  fireEvent.mouseDown(within(document.querySelector('.combo-menu') as HTMLElement).getByText(target));
}

/** What went to the server with the nth upload. */
async function sent(n = 0) {
  await waitFor(() => expect(api.createMoveAssetImportJob.mock.calls.length).toBeGreaterThan(n));
  const [, file, opts] = api.createMoveAssetImportJob.mock.calls[n] as [string, File, { ft: FtUpload }];
  return { file, ft: opts.ft, rows: await rowsOf(file) };
}

describe('before anything can be uploaded', () => {
  it.each(['getMoveAssetTemplateColumns', 'getFtMatches'] as const)('waits for %s', async (last) => {
    serve();
    const answer = later<unknown>();
    api[last].mockReturnValue(answer.promise);
    await openPage();
    await act(async () => {});
    expect(fileInput().disabled).toBe(true);
    expect(screen.getByText(LOADING).closest('.imp-card')).toBe(cardOf('Generate serial numbers'));
    await act(async () => { answer.resolve(last === 'getFtMatches' ? null : FT_TEMPLATE); });
    expect(fileInput().disabled).toBe(false);
    expect(screen.queryByText(LOADING)).toBeNull();
  });

  it.each(['getMoveAssetTemplateColumns', 'getFtMatches'] as const)('takes no file when %s fails', async (failing) => {
    serve();
    api[failing].mockRejectedValue(new ApiError(500, 'x'));
    await openPage();
    const error = await screen.findByText(LOAD_FAILED);
    expect(error.closest('.imp-card')).toBe(cardOf('Generate serial numbers'));
    expect(fileInput().disabled).toBe(true);
    fireEvent.drop(document.querySelector('.imp-dropzone')!, { dataTransfer: { files: [sheetFile(RAW)] } });
    await act(async () => {});
    expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
    expect(button('Validate file').disabled).toBe(true);
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(screen.queryByText(LOADING)).toBeNull();
  });

  it('holds a handed-off file back until both are there, and for good when one fails', async () => {
    serve();
    const answer = later<FtMatches | null>();
    api.getFtMatches.mockReturnValue(answer.promise);
    handOffImportFile('i1', new File(['a,b'], 'acme.xlsx'), FT);
    await openPage();
    await act(async () => {});
    expect(button('Validate file').disabled).toBe(true);
    await act(async () => { answer.resolve(null); });
    expect(button('Validate file').disabled).toBe(false);

    cleanup();
    api.getFtMatches.mockRejectedValue(new ApiError(500, 'x'));
    handOffImportFile('i1', new File(['a,b'], 'acme.xlsx'), FT);
    await openPage();
    await screen.findByText(LOAD_FAILED);
    expect(button('Validate file').disabled).toBe(true);
  });
});

describe('what goes to the server', () => {
  it("is never the client's file: a raw F-T goes up cleaned, with its matches", async () => {
    serve();
    await openPage();
    const dropped = sheetFile(RAW);
    await read(dropped);
    await press('Match columns');
    await press('Validate file');
    const { file, ft, rows } = await sent();
    expect(file).not.toBe(dropped);
    expect(file.name).toBe('Acme FT.xlsx');
    expect(rows).toEqual([
      ['Serial Number', 'Asset Name', 'Destination Rack', 'Notes'],
      ['SN1', 'web-01', 'R1', 'keep-1'],
      ['SN2', 'web-02', 'R2', 'keep-2'],
    ]);
    expect(JSON.stringify(rows)).not.toMatch(SECRET);
    expect(ft.header_row).toBe(2);
    expect(ft.matches).toEqual({ ...SAVED, saved_at: undefined });
    expect(JSON.stringify(ft)).not.toMatch(/gi1\/0|10\.0\.0/);
  });

  it('has a port column only while a person has it matched', async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    pick('DATA 1', 'Data 1');
    await press('Back');
    await press('Match columns');
    pick('DATA 1', 'Skip');
    await press('Validate file');
    expect(JSON.stringify((await sent()).rows)).not.toMatch(SECRET);

    await press('Change matches');
    pick('DATA 1', 'Data 1');
    await press('Validate file');
    const { rows } = await sent(1);
    expect(rows.flat()).toContain('gi1/0/1');
    expect(rows.flat()).not.toContain('10.0.0.1');
  });

  it('is a file in our template rebuilt, with the same cells and nothing hidden, and no match card', async () => {
    serve();
    await openPage();
    const cells = [['Serial Number', 'Asset Name', 'Owner'], ['SN1', 'web-01', 'Bob'], ['SN2', 'web-02', 'Ann']];
    const wb = XLSX.utils.book_new();
    const ws = XLSX.utils.aoa_to_sheet(cells);
    ws.B2.c = [{ a: 'Client', t: 'iDRAC 10.1.2.3' }];
    ws.B2.l = { Target: 'https://10.1.2.3/' };
    XLSX.utils.book_append_sheet(wb, ws, 'Move Assets');
    wb.Props = { Title: 'Racks at 10.1.2.3' };
    const dropped = xlsxFile(wb, 'Ours.xlsx');
    const everything = async (f: File) => JSON.stringify(XLSX.read(await f.arrayBuffer(), { type: 'array', bookFiles: true }));
    expect(await everything(dropped)).toContain('10.1.2.3');

    await read(dropped);
    await press('Validate file');
    const { file, ft, rows } = await sent();
    expect(file).not.toBe(dropped);
    expect(rows).toEqual(cells);
    expect(await everything(file)).not.toContain('10.1.2.3');
    expect(ft).toEqual({ header_row: 1, names: { 'Serial Number': 'Serial Number', 'Asset Name': 'Asset Name', Owner: 'Owner' }, matches: null });
    await screen.findByText('Start over');
    expect(step()).toBe('Review');
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
  });

  it('is a handed-off file as it came, not read again and with nothing to say about it', async () => {
    serve();
    const handed = sheetFile(RAW, 'acme.xlsx');
    const reads = vi.spyOn(handed, 'arrayBuffer');
    handOffImportFile('i1', handed, { ...FT, matches: SAVED });
    await openPage();
    await waitFor(() => expect(button('Validate file').disabled).toBe(false));
    await press('Validate file');
    await screen.findByText('Start over');
    const [, file, opts] = api.createMoveAssetImportJob.mock.calls[0];
    expect(file).toBe(handed);
    expect(opts.ft.matches).toBe(SAVED);
    expect(reads).not.toHaveBeenCalled();
    expect(screen.queryByText(/Matched the same way|Not saved|isn't matched/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    await waitFor(() => expect(api.getFtMatches).toHaveBeenCalledTimes(2));
  });

  it('is nothing when the file cannot be read or is empty', async () => {
    serve();
    await openPage();
    const broken = sheetFile(RAW, 'broken.xlsx');
    const answer = later<ArrayBuffer>();
    Object.defineProperty(broken, 'arrayBuffer', { value: () => answer.promise });
    await drop(broken);
    expect(screen.getByText('Reading the file…').closest('.imp-card')).toBe(cards()[0]);
    expect(fileInput().disabled).toBe(true);
    expect(button('Validate file').disabled).toBe(true);
    await act(async () => { answer.reject(new Error('no')); });
    expect(screen.getByText('That file could not be read.').closest('.imp-card')).toBe(cards()[0]);
    expect(button('Validate file').disabled).toBe(true);

    await read(sheetFile([], 'empty.xlsx'));
    expect(screen.getByText('That file has no data.')).toBeTruthy();
    expect(screen.queryByText('That file could not be read.')).toBeNull();
    expect(button('Validate file').disabled).toBe(true);
    expect(api.createMoveAssetImportJob).not.toHaveBeenCalled();
  });
});

describe('the match card', () => {
  it("takes the Upload card's place, and Back keeps the file and the matches", async () => {
    serve();
    await openPage();
    expect(step()).toBe('Upload');
    await read(sheetFile(RAW));
    expect(step()).toBe('Upload');
    expect(screen.queryByRole('button', { name: 'Validate file' })).toBeNull();
    await press('Match columns');
    expect(step()).toBe('Match');
    expect(cards()).toHaveLength(1);
    expect(fileInput()).toBeNull();
    expect(comboOf('Future Rack').value).toBe('Destination Rack');
    pick('Notes', 'Owner');

    await press('Back');
    expect(step()).toBe('Upload');
    expect(matchTable()).toBeNull();
    expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
    expect(api.createMoveAssetImportJob).not.toHaveBeenCalled();
    await press('Match columns');
    expect(comboOf('Notes').value).toBe('Owner');
    await press('Validate file');
    expect((await sent()).rows[0]).toContain('Owner');
    await screen.findByText('Start over');
    expect(matchTable()).toBeNull();
    expect(step()).toBe('Review');
  });

  it('cannot be left for the check with no column matched, nor can the file be sent like that', async () => {
    serve(SAVED);
    await openPage();
    await read(sheetFile(RAW));
    await press('Change matches');
    await press('Clear all');
    expect(button('Validate file').disabled).toBe(true);
    await press('Back');
    expect(button('Validate file').disabled).toBe(true);
    await press('Change matches');
    pick('Hostname', 'Asset Name');
    expect(button('Validate file').disabled).toBe(false);
    await press('Back');
    expect(button('Validate file').disabled).toBe(false);
  });

  it('can be opened with no column matched', async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    await press('Clear all');
    await press('Back');
    expect(button('Match columns').disabled).toBe(false);
  });

  it('is passed by a list the move remembers, with a line that says so', async () => {
    serve(SAVED);
    await openPage();
    await read(sheetFile([...RAW, ['web-03', 'SN3', 'R3', 'keep-3', 'gi1/0/3', '10.0.0.3']]));
    expect(screen.getByText(lastTime(SAVED_AT))).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    await press('Validate file');
    expect(matchTable()).toBeNull();
    const { rows } = await sent();
    expect(rows.flat()).toContain('web-03');
    expect(JSON.stringify(rows)).not.toMatch(SECRET);
  });

  it('stays while a person picks another header row, though nothing needs a look at that one', async () => {
    serve({ ...SAVED, header_row: 3 });
    await openPage();
    // the headers of two versions, one below the other: the old ones are read first
    await read(sheetFile([['Host', 'Tag no', 'Rack', 'Remarks', 'x', 'y'], ...RAW.slice(1)]));
    await press('Match columns');
    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '2' } });
    expect(comboOf('Future Rack').value).toBe('Destination Rack');
    expect(matchTable()).toBeTruthy();
    expect(step()).toBe('Match');
    await press('Back');
    expect(button('Validate file').disabled).toBe(false);
    expect(screen.queryByText(/Matched the same way/)).toBeNull();      // a person said which row it is
  });

  it('stays open with the error when the upload is refused', async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    pick('Notes', 'Owner');
    api.createMoveAssetImportJob.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press('Validate file');
    const error = await waitFor(() => {
      const el = document.querySelector('.pf-error');
      expect(el).not.toBeNull();
      return el!;
    });
    expect(document.querySelectorAll('.pf-error')).toHaveLength(1);
    expect(error.closest('.imp-card')).toBe(matchTable()!.closest('.imp-card'));
    expect(comboOf('Notes').value).toBe('Owner');
    expect(step()).toBe('Match');
    expect(api.getFtMatches).toHaveBeenCalledTimes(1);
    await press('Back');
    expect(document.querySelector('.pf-error')).toBeNull();
    await press('Match columns');
    await press('Validate file');
    await screen.findByText('Start over');
    expect(document.querySelector('.pf-error')).toBeNull();
  });

  it("doesn't send the file with the second click of a double-click on Match columns", async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    fireEvent.click(button('Validate file'), { detail: 2 });
    await act(async () => {});
    expect(api.createMoveAssetImportJob).not.toHaveBeenCalled();
    expect(matchTable()).toBeTruthy();
  });
});

describe('the lines about how it was matched', () => {
  it('are under the file until it is checked, and at the top of Review from then on', async () => {
    serve(SAVED);
    await openPage();
    await read(sheetFile(RAW));
    expect(screen.getByText(lastTime(SAVED_AT)).closest('.imp-card')).toBe(cards()[0]);
    await press('Validate file');
    const review = (await screen.findByText('Start over')).closest('.imp-card') as HTMLElement;
    expect(review).not.toBe(cards()[0]);
    // the date is of the matches this file was matched by, not of those just saved
    await waitFor(() => expect(api.getFtMatches).toHaveBeenCalledTimes(2));
    for (const line of [lastTime(SAVED_AT), NOT_SAVED]) {
      expect(screen.getAllByText(line)).toHaveLength(1);
      expect(within(review).getByText(line)).toBeTruthy();
    }
    expect(screen.queryByText(lastTime(NOW))).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Change matches' })).toHaveLength(1);

    await press('Import 1 rows');
    await screen.findByText('Import complete');
    expect(step()).toBe('Import');
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
  });

  it("don't say it was matched as last time when a person had to match it, or changed a match", async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    await press('Match columns');
    await press('Validate file');
    await screen.findByText('Start over');
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Change matches')).toBeTruthy();

    cleanup();
    serve(SAVED);
    await openPage();
    await read(sheetFile(RAW));
    await press('Change matches');
    pick('DATA 1', 'Data 1');
    await press('Back');
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    await press('Validate file');
    await screen.findByText('Start over');
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
  });

  it.each(['failed', 'cancelled'] as const)('are back under the file when its check has %s', async (status) => {
    serve(SAVED, status);
    await openPage();
    await read(sheetFile(RAW));
    await press('Validate file');
    await waitFor(() => expect(cards()).toHaveLength(2));
    expect(step()).toBe('Upload');
    expect(within(cards()[0]).getByText(lastTime(SAVED_AT))).toBeTruthy();
    expect(within(cards()[0]).getByRole('button', { name: 'Change matches' })).toBeTruthy();
    expect(within(cards()[1]).queryByText(/Matched the same way|Not saved/)).toBeNull();
  });

  it("don't say a first list was matched as last time after its check, with another header row and back", async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    await press('Validate file');
    await screen.findByText('Start over');
    await press('Change matches');
    for (const value of ['3', '2']) fireEvent.change(screen.getByLabelText('Header row'), { target: { value } });
    await press('Validate file');
    const review = (await screen.findByText('Start over')).closest('.imp-card') as HTMLElement;
    expect(within(review).getByText(NOT_SAVED)).toBeTruthy();
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
  });

  it('are not there for the flagged rows checked again', async () => {
    serve(SAVED);
    await openPage();
    await read(sheetFile(RAW));
    await press('Validate file');
    api.reprocessImportJob.mockResolvedValue(commitJob({
      id: 'job-9', phase: 'validate', options: { make_model_mode: 'fuzzy', generate_serials: true, reprocess_of: 'job-1', only_rows: [2, 3] },
    } as Partial<ImportJobOut>));
    await userEvent.click(await screen.findByRole('button', { name: 'Reprocess 2 flagged' }));
    await screen.findByText('Reprocessing 2 flagged rows from the earlier run.');
    expect(step()).toBe('Review');
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
  });

  it('are about the file they stand with, when another one is dropped beside a Review', async () => {
    serve(SAVED);
    await openPage();
    await read(sheetFile(RAW));
    await press('Validate file');
    await screen.findByText('Start over');
    await read(sheetFile([['Hostname', 'S/N', 'Console'], ['web-07', 'SN7', '10.7.0.1'], ['web-08', 'SN8', '10.7.0.2']], 'Other.xlsx'));
    const [upload, review] = cards();
    expect(within(upload).getByText('Not saved: Console')).toBeTruthy();
    expect(within(upload).queryByText(/Matched the same way/)).toBeNull();
    expect(within(review).getByText(NOT_SAVED)).toBeTruthy();
    expect(within(review).getByText(lastTime(SAVED_AT))).toBeTruthy();
    // the first file is gone, so there is nothing to match again
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    await press('Match columns');
    expect(cards()).toHaveLength(1);
    expect(comboOf('Console')).toBeTruthy();
  });
});

describe('Change matches in Review', () => {
  it('opens the match card with the same file, and drops the check from the page only', async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    pick('Notes', 'Owner');
    await press('Validate file');
    await screen.findByText('Start over');
    await press('Change matches');
    expect(cards()).toHaveLength(1);
    expect(step()).toBe('Match');
    expect(comboOf('Notes').value).toBe('Owner');
    expect(api.cancelImportJob).not.toHaveBeenCalled();
    pick('Notes', 'Disposition');
    await press('Validate file');
    expect((await sent(1)).rows[0]).toEqual(['Serial Number', 'Asset Name', 'Disposition', 'Destination Rack']);
    await screen.findByText('Start over');
    await press('Import 1 rows');
    expect(api.commitImportJob).toHaveBeenCalledWith('job-2', undefined);
  });
});

describe('the matches just saved', () => {
  it('match the next file of the same visit, which cannot be dropped before they are in', async () => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    pick('Notes', 'Owner');
    const answer = later<FtMatches>();
    api.getFtMatches.mockReturnValueOnce(answer.promise);
    await press('Validate file');
    const { ft } = await sent();
    await screen.findByText('Start over');
    expect(fileInput().disabled).toBe(true);
    await act(async () => { answer.resolve({ ...ft.matches!, saved_at: NOW }); });
    await press('Import 1 rows');
    await press('Import another file');

    await read(sheetFile([RAW[1], ['web-09', 'SN9', 'R9', 'Zoe', 'gi1/0/9', '10.0.0.9']], 'v2.xlsx'));
    expect(screen.getByText(lastTime(NOW))).toBeTruthy();
    await press('Validate file');
    const second = await sent(1);
    expect(second.rows).toEqual([
      ['Serial Number', 'Asset Name', 'Owner', 'Destination Rack'], ['SN9', 'web-09', 'Zoe', 'R9'],
    ]);
  });

  it.each<[string, (first: ReturnType<typeof later<FtMatches | null>>) => void]>([
    ['answer', (first) => first.resolve({ ...SAVED, saved_at: NOW })],
    ['failure', (first) => first.reject(new ApiError(500, 'x'))],
  ])('are the last ones asked for: an earlier %s that comes late is not used', async (_, settle) => {
    serve();
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    const [first, second] = [later<FtMatches | null>(), later<FtMatches | null>()];
    api.getFtMatches.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await press('Validate file');
    await screen.findByText('Start over');
    await press('Change matches');
    pick('Notes', 'Owner');
    await press('Validate file');
    const { ft } = await sent(1);
    await screen.findByText('Start over');
    await act(async () => { settle(first); });
    expect(fileInput().disabled).toBe(true);
    expect(screen.queryByText(LOAD_FAILED)).toBeNull();
    await act(async () => { second.resolve({ ...ft.matches!, saved_at: NOW }); });
    await read(sheetFile(RAW, 'v2.xlsx'));
    await press('Change matches');
    expect(comboOf('Notes').value).toBe('Owner');
  });

  it("stop another file from being dropped when they can't be read, but not this one's Review and import", async () => {
    // Notes was held back last time, though it looks harmless now
    serve({ ...SAVED, columns: { ...SAVED.columns, notes: { header: 'Notes', target: null, stripped: true } } });
    await openPage();
    await read(sheetFile(RAW));
    api.getFtMatches.mockRejectedValue(new ApiError(500, 'x'));
    await press('Validate file');
    const error = await screen.findByText(LOAD_FAILED);
    expect(error.closest('.imp-card')).toBe(cards()[0]);
    expect(fileInput().disabled).toBe(true);

    // another header row and back is matched by what was read before, not by nothing
    await press('Change matches');
    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '2' } });
    await press('Validate file');
    expect(JSON.stringify((await sent(1)).rows)).not.toContain('keep-1');
    await screen.findByText('Start over');
    await press('Import 1 rows');
    await screen.findByText('Import complete');
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    await press('Import another file');
    expect(fileInput().disabled).toBe(true);
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
  });
});

describe('starting over', () => {
  it.each([
    ['Start over', []], ['Import another file', ['Import 1 rows']],
  ])('%s forgets the file and what was matched', async (last, before) => {
    serve(SAVED);
    await openPage();
    const file = sheetFile(RAW);
    await read(file);
    await press('Change matches');
    pick('Notes', 'Owner');
    await press('Validate file');
    await screen.findByText('Start over');
    for (const name of before) await press(name);
    await userEvent.click(await screen.findByRole('button', { name: last }));
    expect(cards()).toHaveLength(1);
    expect(step()).toBe('Upload');
    expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(button('Validate file').disabled).toBe(true);
    expect(fileInput().value).toBe('');
    await read(file);                        // the same one again
    expect(screen.getByText(lastTime(NOW))).toBeTruthy();
  });

  it.each([
    ['Start over', []], ['Import another file', ['Import 1 rows']],
  ])('%s waits for an upload that is on its way', async (name, before) => {
    serve();
    await openPage();
    await read(ourFile());
    await press('Validate file');
    await screen.findByText('Start over');
    for (const b of before) await press(b);
    await screen.findByRole('button', { name });
    await read(ourFile());
    const answer = later<ImportJobOut>();
    api.createMoveAssetImportJob.mockReturnValue(answer.promise);
    await press('Validate file');
    expect(button(name).disabled).toBe(true);
    await press(name);
    expect(screen.getByText('assets.xlsx')).toBeTruthy();
    await act(async () => { answer.resolve(commitJob({ id: 'job-9', phase: 'validate' })); });
    expect(button('Start over').disabled).toBe(false);
    await press('Start over');
    expect(cards()).toHaveLength(1);
  });

  it('forgets a handed-off file', async () => {
    serve();
    handOffImportFile('i1', new File(['a,b'], 'acme.xlsx'), FT);
    await openPage();
    await waitFor(() => expect(button('Validate file').disabled).toBe(false));
    await press('Validate file');
    await userEvent.click(await screen.findByText('Start over'));
    expect(screen.queryByText('acme.xlsx')).toBeNull();
    expect(screen.queryByText('This file came from Convert Raw F-T.')).toBeNull();
    expect(button('Validate file').disabled).toBe(true);
  });

  it("isn't undone by an answer about the check that comes late", async () => {
    serve(null, 'running');
    const late = later<ImportJobOut>();
    const checked = commitJob({ phase: 'validate' });
    api.getImportJob.mockReturnValueOnce(late.promise).mockResolvedValue(checked);
    await openPage();
    await read(ourFile());
    await press('Validate file');
    await userEvent.click(await screen.findByText('Start over', {}, { timeout: 6000 }));
    await act(async () => { late.resolve(checked); });
    expect(cards()).toHaveLength(1);
    expect(step()).toBe('Upload');
  }, 10000);
});

describe('the steps', () => {
  const steps = () => [...document.querySelectorAll('.imp-stepper-item')].map((item) =>
    `${item.querySelector('.imp-stepper-label')!.textContent}${item.querySelector('.done') ? ' ✓' : item.querySelector('.active') ? ' *' : ''}`);

  it('are Upload, Match, Review and Import, with Match passed by a file that needs none', async () => {
    serve();
    api.createMoveAssetImportJob.mockResolvedValue(commitJob({ phase: 'validate', status: 'running', results: null }));
    api.commitImportJob.mockResolvedValue(commitJob({ status: 'running', results: null }));
    await openPage();
    expect(steps()).toEqual(['Upload *', 'Match', 'Review', 'Import']);
    await read(ourFile());
    api.getImportJob.mockResolvedValue(commitJob({ phase: 'validate' }));
    await press('Validate file');
    await screen.findByText('Checking the file…');
    expect(steps()).toEqual(['Upload ✓', 'Match ✓', 'Review *', 'Import']);
    await screen.findByText('Start over', {}, { timeout: 4000 });
    expect(steps()).toEqual(['Upload ✓', 'Match ✓', 'Review *', 'Import']);
    await press('Import 1 rows');
    await screen.findByText('Importing rows…');
    expect(steps()).toEqual(['Upload ✓', 'Match ✓', 'Review ✓', 'Import *']);
  }, 10000);
});

describe('the result of a check or an import', () => {
  const scrolled = vi.fn();
  const original = Element.prototype.scrollIntoView;
  beforeEach(() => {
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element, where) { scrolled(this.textContent, where); };
  });
  afterEach(() => { Element.prototype.scrollIntoView = original; });

  /** The title is at the top of the view, was brought there once, and has the focus. */
  function expectAtTop(title: string) {
    expect(scrolled.mock.calls).toEqual([[title, { block: 'start' }]]);
    expect(document.activeElement?.textContent).toBe(title);
    expect(document.activeElement?.closest('.imp-card')).toBe(cards().at(-1));
  }

  it('comes into view when the check ends, and again when the import does', async () => {
    serve(null, 'running');
    api.getImportJob.mockImplementation(async (id: string) => commitJob({ id, phase: 'validate' }));
    await openPage();
    await read(sheetFile(RAW));
    await press('Match columns');
    scrolled.mockClear();                                    // the match card's own title
    await press('Validate file');
    await screen.findByText('Checking the file…');
    expect(scrolled).not.toHaveBeenCalled();
    await screen.findByText('Start over', {}, { timeout: 4000 });
    expectAtTop('Review');

    scrolled.mockClear();
    api.commitImportJob.mockImplementation(async (id: string) => commitJob({ id, status: 'running', results: null }));
    api.getImportJob.mockImplementation(async (id: string) => commitJob({ id }));
    await press('Import 1 rows');
    await screen.findByText('Importing rows…');
    expect(scrolled).not.toHaveBeenCalled();
    await screen.findByText('Import complete', {}, { timeout: 4000 });
    expectAtTop('Import complete');
  }, 10000);

  it('comes into view when it failed', async () => {
    serve(null, 'running');
    api.getImportJob.mockImplementation(async (id: string) => commitJob({ id, phase: 'validate', status: 'failed', results: null }));
    await openPage();
    await read(ourFile());
    await press('Validate file');
    await screen.findByText('Import failed', {}, { timeout: 4000 });
    expectAtTop('Import failed');
  }, 10000);

  it('comes into view when it was cancelled', async () => {
    serve(null, 'running');
    api.cancelImportJob.mockImplementation(async (id: string) => commitJob({ id, phase: 'validate', status: 'cancelled', results: null }));
    await openPage();
    await read(ourFile());
    await press('Validate file');
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    await screen.findByText('Validation cancelled.');
    expectAtTop('Validation cancelled.');
  });

  it('leaves the page where it is when the job was over before the page had it', async () => {
    serve();
    await openPage();
    await read(ourFile());
    await press('Validate file');
    await screen.findByText('Start over');
    expect(scrolled).not.toHaveBeenCalled();
    expect(document.activeElement?.closest('.imp-card-title')).toBeNull();
  });
});

describe('a file with no serial numbers', () => {
  const NAMES = [['Hostname', 'Future Rack', 'Notes'], ['web-01', 'R1', 'n1'], ['web-02', 'R2', 'n2']];

  it('says what the import will do, in the match card and under a file that needs none', async () => {
    serve();
    await openPage();
    await read(sheetFile(NAMES));
    expect(screen.queryByText(NO_SERIAL)).toBeNull();
    await press('Match columns');
    expect(screen.getByText(NO_SERIAL).closest('.imp-card')).toBe(matchTable()!.closest('.imp-card'));
    pick('Notes', 'Serial Number');
    expect(screen.queryByText(NO_SERIAL)).toBeNull();
    pick('Notes', 'Skip');
    await press('Validate file');
    await screen.findByText('Start over');
    expect(screen.queryByText(NO_SERIAL)).toBeNull();
    await press('Start over');
    await read(sheetFile(NAMES, 'v2.xlsx'));
    expect(screen.getByText(lastTime(NOW))).toBeTruthy();
    expect(screen.getByText(NO_SERIAL).closest('.imp-card')).toBe(cards()[0]);
  });
});
