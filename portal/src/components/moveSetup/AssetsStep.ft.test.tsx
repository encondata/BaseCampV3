// @vitest-environment jsdom
/** The assets step with a client's raw From-To (F-T): matched in the browser,
 *  uploaded cleaned, and remembered on the draft. The page's own part of it,
 *  Back, Next and Skip, is in BulkNewMove.test.tsx. */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as XLSX from 'xlsx';

import {
  ApiError, type FtMatches, type FtUpload, type ImportJobOut, type MoveAssetUploadOptions, type MoveSetupDraft,
} from '../../lib/api';
import { longDate } from '../../lib/format';
import { FT_TEMPLATE, later, RAW_FT, RAW_FT_SAVED, rowsOf, sheetFile, xlsxFile } from '../../test/rawFt';

vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ can: () => true }) }));
const api = vi.hoisted(() => ({
  uploadMoveSetupAssets: vi.fn(), recheckMoveSetupAssets: vi.fn(), getMoveSetupCheck: vi.fn(),
  putMoveSetupChoices: vi.fn(), getMoveSetup: vi.fn(), getMoveAssetTemplateColumns: vi.fn(),
}));
vi.mock('../../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api')>()), ...api,
}));
const { default: AssetsStep } = await import('./AssetsStep');
const { useAssetsFile } = await import('./useAssetsFile');

const NOW = '2026-12-28T15:00:00Z';
const LOADING = 'Loading the column matches…';
const LOAD_FAILED = "Couldn't load the column matches.";
const NOT_SAVED = 'Not saved: DATA 1, iDRAC IP';
const NO_SERIAL = "Serial Number isn't matched. With Generate serial numbers on, a row updates an asset on the move only "
  + 'when it has the same name and a generated serial number. Every other row is added as a new asset. '
  + 'With it off, the rows are rejected.';
const SECRET = /DATA 1|iDRAC|gi1\/0|10\.0\.0/;
const lastTime = (at: string) => `Matched the same way as last time (${longDate(at)})`;
const LAST_TIME = lastTime(RAW_FT_SAVED.saved_at!);

function draftWith(ft_matches: FtMatches | null): MoveSetupDraft {
  return {
    id: 'd1', status: 'preview', error: null, initiative_id: null, total_rows: 0, processed_rows: 0,
    results: null, created_at: '', previews: null,
    payload: { move: { client_id: 'c1' }, assets: null, ft_matches, crates: null, trucks: null },
  };
}

function check(over: Partial<ImportJobOut> = {}): ImportJobOut {
  return {
    id: 'check-1', initiative_id: null, kind: 'move_assets', filename: 'Acme FT.xlsx', options: { client_id: 'c1' },
    phase: 'validate', status: 'completed', total_rows: 2, processed_rows: 2, created_count: 2, updated_count: 0,
    error_count: 0, error: null, created_at: '', started_at: null, finished_at: null,
    results: { summary: {}, details: [
      { row: 3, serial_number: 'sn1', status: 'created', message: 'Asset added to move' },
      { row: 4, serial_number: 'sn2', status: 'created', message: 'Asset added to move' },
    ] },
    ...over,
  } as ImportJobOut;
}

/** The uploads answer at once, and the draft remembers their matches, as the
 *  server does. `status` is how each check ends. */
function serve(saved: FtMatches | null = null, status: ImportJobOut['status'] = 'completed') {
  let remembered = saved;
  let n = 0;
  const next = (over: Partial<ImportJobOut>) => { n += 1; return check({ id: `check-${n}`, ...over }); };
  api.getMoveSetup.mockImplementation(async () => draftWith(remembered));
  api.uploadMoveSetupAssets.mockImplementation(async (_id: string, file: File, opts: MoveAssetUploadOptions) => {
    if (opts.ft?.matches) remembered = { ...opts.ft.matches, saved_at: NOW };
    return next({ filename: file.name, status });
  });
  api.recheckMoveSetupAssets.mockImplementation(async () => next({}));
  return draftWith(saved);
}

/** The page around the step: it has the draft, the check and the file, and can leave the step and come back. */
function Page({ start, onSkip }: { start: MoveSetupDraft; onSkip: () => Promise<void> }) {
  const [draft, setDraft] = useState<MoveSetupDraft | null>(start);
  const [isOpen, setOpen] = useState(true);
  const assetsFile = useAssetsFile(draft, setDraft, isOpen);
  return (
    <MemoryRouter>
      <button type="button" onClick={() => setOpen(!isOpen)}>Leave or return</button>
      {isOpen && (
        <AssetsStep draft={draft!} assetsFile={assetsFile} clientName="Acme"
                    onBack={vi.fn()} onSkip={onSkip} onNext={vi.fn()} />
      )}
    </MemoryRouter>
  );
}
async function open(start: MoveSetupDraft, onSkip = vi.fn(async () => {})) {
  render(<Page start={start} onSkip={onSkip} />);
  await act(async () => {});
}

const fileInput = () => document.querySelector('input[type="file"]') as HTMLInputElement;
/** Drop a file once the step takes one, and wait until it is read. */
async function read(file: File) {
  await waitFor(() => expect(fileInput().disabled).toBe(false));
  await userEvent.upload(fileInput(), file);
  await waitFor(() => expect(screen.queryByText('Reading the file…')).toBeNull());
}
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const press = (name: string) => userEvent.click(button(name));
const cards = () => [...document.querySelectorAll('.imp-card')] as HTMLElement[];
const inReview = () => screen.findByRole('button', { name: 'Upload a different file' });
const matchTable = () => screen.queryByRole('table', { name: 'Column matches' });
const comboOf = (header: string) => screen.getByLabelText(`Our column for ${header}`) as HTMLInputElement;
function pick(header: string, target: string) {
  fireEvent.focus(comboOf(header));
  fireEvent.mouseDown(within(document.querySelector('.combo-menu') as HTMLElement).getByText(target));
}

/** What went to the server with the nth upload. */
async function sent(n = 0) {
  await waitFor(() => expect(api.uploadMoveSetupAssets.mock.calls.length).toBeGreaterThan(n));
  const [id, file, opts] = api.uploadMoveSetupAssets.mock.calls[n] as [string, File, MoveAssetUploadOptions & { ft: FtUpload }];
  expect(id).toBe('d1');
  return { file, opts, ft: opts.ft, rows: await rowsOf(file) };
}

beforeEach(() => { api.getMoveAssetTemplateColumns.mockResolvedValue(FT_TEMPLATE); });
afterEach(() => { cleanup(); vi.resetAllMocks(); });

describe('before a file can be dropped', () => {
  it('waits for the template columns, and takes the saved matches from the draft', async () => {
    const answer = later<typeof FT_TEMPLATE>();
    api.getMoveAssetTemplateColumns.mockReturnValue(answer.promise);
    await open(serve(RAW_FT_SAVED));
    expect(fileInput().disabled).toBe(true);
    expect(screen.getByText(LOADING).closest('.imp-card')).toBe(cards()[0]);
    await act(async () => { answer.resolve(FT_TEMPLATE); });
    expect(fileInput().disabled).toBe(false);
    expect(screen.queryByText(LOADING)).toBeNull();
    await read(sheetFile(RAW_FT));
    expect(screen.getByText(LAST_TIME)).toBeTruthy();
    expect(api.getMoveSetup).not.toHaveBeenCalled();
  });

  it('offers to try again when the template columns fail, until they are there', async () => {
    const start = serve(RAW_FT_SAVED);
    api.getMoveAssetTemplateColumns.mockRejectedValueOnce(new ApiError(500, 'x'));
    await open(start);
    const again = later<typeof FT_TEMPLATE>();
    api.getMoveAssetTemplateColumns.mockReturnValueOnce(again.promise);
    expect(screen.getByText(LOAD_FAILED).closest('.imp-card')).toBe(cards()[0]);
    expect(document.body.textContent).not.toMatch(/reload/i);
    expect(fileInput().disabled).toBe(true);
    for (const name of ['Back', 'Skip this step']) expect(button(name).disabled).toBe(false);

    await press('Try again');                                  // and fails once more
    expect(button('Try again').disabled).toBe(true);
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(screen.queryByText(LOADING)).toBeNull();
    await act(async () => { again.reject(new ApiError(500, 'x')); });
    expect(button('Try again').disabled).toBe(false);
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(fileInput().disabled).toBe(true);

    await press('Try again');
    await waitFor(() => expect(screen.queryByText(LOAD_FAILED)).toBeNull());
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(api.getMoveAssetTemplateColumns).toHaveBeenCalledTimes(3);
    expect(api.getMoveSetup).not.toHaveBeenCalled();           // that one hadn't failed
    await read(sheetFile(RAW_FT));
    expect(screen.getByText(LAST_TIME)).toBeTruthy();          // the draft's matches are still there
    await press('Check file');
    expect((await sent()).rows).toHaveLength(3);
  });
});

describe('what goes to the server', () => {
  it("is never the client's file: a raw F-T goes up cleaned, with its matches", async () => {
    await open(serve());
    const dropped = sheetFile(RAW_FT);
    await read(dropped);
    await press('Match columns');
    await press('Check file');
    const { file, ft, opts, rows } = await sent();
    expect(file).not.toBe(dropped);
    expect(file.name).toBe('Acme FT.xlsx');
    expect(rows).toEqual([
      ['Serial Number', 'Asset Name', 'Destination Rack', 'Notes'],
      ['SN1', 'web-01', 'R1', 'keep-1'],
      ['SN2', 'web-02', 'R2', 'keep-2'],
    ]);
    expect(JSON.stringify(rows)).not.toMatch(SECRET);
    expect(ft.header_row).toBe(2);
    expect(ft.matches).toEqual({ ...RAW_FT_SAVED, saved_at: undefined });
    expect(JSON.stringify(ft)).not.toMatch(/gi1\/0|10\.0\.0/);
    expect(opts).toMatchObject({ makeModelMode: 'fuzzy', generateSerials: true });
  });

  it('is a file in our template rebuilt, with the same cells and nothing hidden, and no match card', async () => {
    await open(serve());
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
    await press('Check file');
    const { file, ft, rows } = await sent();
    expect(file).not.toBe(dropped);
    expect(rows).toEqual(cells);
    expect(await everything(file)).not.toContain('10.1.2.3');
    expect(ft.matches).toBeNull();
    await inReview();
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
  });

  it('has a port column only while a person has it matched', async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    pick('DATA 1', 'Data 1');
    pick('DATA 1', 'Skip');
    await press('Check file');
    expect(JSON.stringify((await sent()).rows)).not.toMatch(SECRET);
    await inReview();
    await press('Change matches');
    pick('DATA 1', 'Data 1');
    await press('Check file');
    const { rows } = await sent(1);
    expect(rows.flat()).toContain('gi1/0/1');
    expect(rows.flat()).not.toContain('10.0.0.1');
  });

  it('is nothing while the step is being skipped', async () => {
    const answer = later<void>();
    await open(serve(RAW_FT_SAVED), vi.fn(() => answer.promise));
    await read(sheetFile(RAW_FT));
    await press('Skip this step');
    for (const name of ['Check file', 'Change matches']) expect(button(name).disabled).toBe(true);
    expect(fileInput().disabled).toBe(true);
    await act(async () => { answer.reject(new ApiError(500, 'x')); });
    expect(button('Check file').disabled).toBe(false);
  });

  it('is nothing when the file cannot be read or is empty', async () => {
    await open(serve());
    const broken = sheetFile(RAW_FT, 'broken.xlsx');
    const answer = later<ArrayBuffer>();
    Object.defineProperty(broken, 'arrayBuffer', { value: () => answer.promise });
    await userEvent.upload(fileInput(), broken);
    expect(screen.getByText('Reading the file…').closest('.imp-card')).toBe(cards()[0]);
    expect(fileInput().disabled).toBe(true);
    expect(button('Check file').disabled).toBe(true);
    await act(async () => { answer.reject(new Error('no')); });
    expect(screen.getByText('That file could not be read.')).toBeTruthy();
    expect(button('Check file').disabled).toBe(true);
    await read(sheetFile([], 'empty.xlsx'));
    expect(screen.getByText('That file has no data.')).toBeTruthy();
    expect(button('Check file').disabled).toBe(true);
    expect(api.uploadMoveSetupAssets).not.toHaveBeenCalled();
  });
});

describe('the match card', () => {
  it("takes the Upload card's place and the wizard's buttons, and Back keeps the file and the matches", async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    expect(screen.queryByRole('button', { name: 'Check file' })).toBeNull();
    await press('Match columns');
    expect(cards()).toHaveLength(1);
    expect(fileInput()).toBeNull();
    expect(document.querySelector('.wiz-foot')).toBeNull();
    expect(comboOf('Future Rack').value).toBe('Destination Rack');
    pick('Notes', 'Owner');

    await press('Back');                                       // the only one there is
    expect(matchTable()).toBeNull();
    expect(document.querySelector('.wiz-foot')).toBeTruthy();
    expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
    expect(api.uploadMoveSetupAssets).not.toHaveBeenCalled();
    await press('Match columns');
    expect(comboOf('Notes').value).toBe('Owner');
    await press('Check file');
    expect((await sent()).rows[0]).toContain('Owner');
    await inReview();
    expect(matchTable()).toBeNull();
    expect(document.querySelector('.wiz-foot')).toBeTruthy();
  });

  it('cannot be left for the check with no column matched, nor can the file be sent like that', async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    await press('Change matches');
    await press('Clear all');
    expect(button('Check file').disabled).toBe(true);
    await press('Back');
    expect(button('Check file').disabled).toBe(true);
    await press('Change matches');
    pick('Hostname', 'Asset Name');
    await press('Back');
    expect(button('Check file').disabled).toBe(false);
  });

  it('stays open with the error when the upload is refused', async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    pick('Notes', 'Owner');
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press('Check file');
    const error = await screen.findByText('File is too large (20 MB max).');
    expect(error.closest('.imp-card')).toBe(matchTable()!.closest('.imp-card'));
    expect(comboOf('Notes').value).toBe('Owner');
    expect(api.getMoveSetup).not.toHaveBeenCalled();
    await press('Back');
    expect(document.querySelector('.pf-error')).toBeNull();
    await press('Match columns');
    await press('Check file');
    await inReview();
    expect(document.querySelector('.pf-error')).toBeNull();
  });

  it('is closed when a person comes back to a step that was left with it open', async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    pick('Notes', 'Owner');
    await press('Leave or return');
    await press('Leave or return');
    expect(matchTable()).toBeNull();
    await press('Match columns');
    expect(comboOf('Notes').value).toBe('Owner');
  });

  it('says what a list with no serial numbers will do, as the Upload card does for one that needs no card', async () => {
    const names = [['Hostname', 'Future Rack', 'Notes'], ['web-01', 'R1', 'n1'], ['web-02', 'R2', 'n2']];
    await open(serve());
    await read(sheetFile(names));
    expect(screen.queryByText(NO_SERIAL)).toBeNull();
    await press('Match columns');
    expect(screen.getByText(NO_SERIAL).closest('.imp-card')).toBe(matchTable()!.closest('.imp-card'));
    await press('Check file');
    await inReview();
    expect(screen.queryByText(NO_SERIAL)).toBeNull();
    await press('Upload a different file');
    await read(sheetFile(names, 'v2.xlsx'));
    expect(screen.getByText(NO_SERIAL).closest('.imp-card')).toBe(cards()[0]);
  });
});

describe('the lines about how it was matched', () => {
  it('are under the file until it is checked, then in Review, and Check again keeps them', async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    expect(within(cards()[0]).getByText(LAST_TIME)).toBeTruthy();
    expect(within(cards()[0]).getByText(NOT_SAVED)).toBeTruthy();
    await press('Check file');
    expect(matchTable()).toBeNull();
    expect(JSON.stringify((await sent()).rows)).not.toMatch(SECRET);
    await inReview();
    await waitFor(() => expect(api.getMoveSetup).toHaveBeenCalledTimes(1));
    for (const again of [false, true]) {
      if (again) {
        await press('Check again');
        await waitFor(() => expect(button('Check again').disabled).toBe(false));
        expect(api.recheckMoveSetupAssets).toHaveBeenCalledTimes(1);
      }
      expect(cards()).toHaveLength(1);
      // the date is of the matches this file was matched by, not of those just saved
      expect(screen.getAllByText(LAST_TIME)).toHaveLength(1);
      expect(screen.getAllByText(NOT_SAVED)).toHaveLength(1);
      expect(button('Change matches').disabled).toBe(false);
    }
  });

  it("don't say it was matched as last time when a person had to match it", async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    await press('Match columns');
    await press('Check file');
    await inReview();
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Change matches')).toBeTruthy();
  });

  it('are back under the file when its check has failed, and it can be sent again', async () => {
    await open(serve(RAW_FT_SAVED, 'failed'));
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await screen.findByText('The check did not finish');
    expect(cards()).toHaveLength(1);
    expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
    expect(screen.getByText(LAST_TIME)).toBeTruthy();
    expect(button('Change matches')).toBeTruthy();
    await press('Check file');
    expect((await sent(1)).rows).toHaveLength(3);
  });
});

describe('Change matches in Review', () => {
  it("takes the Review's place, and Back returns to that check as it was", async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await inReview();
    await press('Change matches');
    expect(cards()).toHaveLength(1);
    expect(screen.queryByRole('button', { name: 'Upload a different file' })).toBeNull();
    expect(document.querySelector('.wiz-foot')).toBeNull();
    pick('Notes', 'Owner');
    pick('DATA 1', 'Data 1');
    await press('Back');
    expect(screen.getByText('2 rows will be imported when the move is created')).toBeTruthy();
    expect(screen.getByText(LAST_TIME)).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
    expect(api.uploadMoveSetupAssets).toHaveBeenCalledTimes(1);

    await press('Change matches');
    expect(comboOf('Notes').value).toBe('Owner');
    await press('Check file');
    expect((await sent(1)).rows[0]).toEqual(['Serial Number', 'Asset Name', 'Owner', 'Destination Rack', 'Data 1']);
    await inReview();
    expect(screen.queryByText(/Matched the same way/)).toBeNull();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
  });

  it('keeps the check and its lines when the upload is refused', async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await inReview();
    await press('Change matches');
    pick('DATA 1', 'Data 1');
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press('Check file');
    expect((await screen.findByText('File is too large (20 MB max).')).closest('.imp-card'))
      .toBe(matchTable()!.closest('.imp-card'));
    await press('Back');
    expect(screen.getByText('2 rows will be imported when the move is created')).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(document.querySelector('.pf-error')).toBeNull();
    expect(button('Next').disabled).toBe(false);
  });

  it('checks the file with the options it was checked with, not those left in the Upload card', async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    await userEvent.click(screen.getByRole('radio', { name: /Always create/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: /Generate serial numbers/ }));
    await press('Check file');
    await inReview();
    await press('Upload a different file');
    await userEvent.click(screen.getByRole('radio', { name: /Match only/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: /Generate serial numbers/ }));
    await press('Keep the current file');
    await press('Change matches');
    await press('Check file');
    expect((await sent(1)).opts).toMatchObject({ makeModelMode: 'force', generateSerials: false });
  });

  it("keeps the choices for another client's assets that were made so far", async () => {
    const flagged = (n: number) => ({
      row: n, serial_number: `sn${n}`, status: 'conflict', message: 'x', current_client: { id: 'c9', name: 'Initech' } });
    const start = serve(RAW_FT_SAVED);
    api.uploadMoveSetupAssets.mockResolvedValue(check({
      results: { summary: {}, details: [flagged(3), flagged(4)] } } as unknown as Partial<ImportJobOut>));
    await open(start);
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await inReview();
    await userEvent.click(screen.getAllByRole('tab', { name: 'Skip' })[0]);
    await press('Change matches');
    await press('Back');
    expect(screen.getByLabelText('Choice for sn3').querySelector('[aria-selected="true"]')?.textContent).toBe('Skip');
  });

  it("isn't told about choices that couldn't be saved for the check it replaced", async () => {
    const start = serve(RAW_FT_SAVED);
    api.uploadMoveSetupAssets.mockResolvedValueOnce(check({ id: 'old', results: { summary: {}, details: [
      { row: 3, serial_number: 'sn1', status: 'conflict', message: 'x', current_client: { id: 'c9', name: 'Initech' } },
    ] } } as unknown as Partial<ImportJobOut>));
    const answer = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValue(answer.promise);
    await open(start);
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await inReview();
    await userEvent.click(screen.getByRole('tab', { name: 'Skip' }));
    await press('Change matches');
    await press('Check file');
    await screen.findByText('2 rows will be imported when the move is created');
    await act(async () => { answer.reject(new ApiError(409, 'no_completed_check')); });
    expect(document.querySelector('.pf-error')).toBeNull();
    expect(button('Next').disabled).toBe(false);
  });
});

describe('Upload a different file', () => {
  const OTHER = [['Hostname', 'S/N', 'Console'], ['web-07', 'SN7', '10.7.0.1'], ['web-08', 'SN8', '10.7.0.2']];

  it('starts with an empty drop zone, and Keep the current file goes back to all there was', async () => {
    await open(serve(RAW_FT_SAVED));
    const file = sheetFile(RAW_FT);
    await read(file);
    await press('Check file');
    await inReview();
    await press('Upload a different file');
    expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
    expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
    expect(button('Check file').disabled).toBe(true);
    await press('Keep the current file');
    expect(screen.getByText(LAST_TIME)).toBeTruthy();
    expect(button('Change matches')).toBeTruthy();

    await press('Upload a different file');
    await read(file);                                          // the same one again
    expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
    expect(button('Check file').disabled).toBe(false);
  });

  it('leaves the Review its own lines, without Change matches, when the new file is not kept', async () => {
    await open(serve(RAW_FT_SAVED));
    await read(sheetFile(RAW_FT));
    await press('Check file');
    await inReview();
    await press('Upload a different file');
    await read(sheetFile(OTHER, 'Other.xlsx'));
    expect(screen.getByText('Not saved: Console')).toBeTruthy();
    await press('Match columns');
    await press('Back');                                       // to the Upload card it was opened from
    expect(screen.getByText('Other.xlsx')).toBeTruthy();
    await press('Keep the current file');
    expect(screen.getByText(LAST_TIME)).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();

    await press('Check again');
    await waitFor(() => expect(button('Check again').disabled).toBe(false));
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();

    await press('Upload a different file');
    await press('Match columns');
    await press('Check file');
    await inReview();
    expect(screen.getByText('Not saved: Console')).toBeTruthy();
    expect(screen.queryByText(NOT_SAVED)).toBeNull();
    expect(button('Change matches')).toBeTruthy();
  });
});

describe('the matches just saved', () => {
  it('match the next file, which cannot be dropped before they are in', async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    pick('Notes', 'Owner');
    const answer = later<MoveSetupDraft>();
    api.getMoveSetup.mockReturnValueOnce(answer.promise);
    await press('Check file');
    const { ft } = await sent();
    await inReview();
    await press('Upload a different file');
    expect(fileInput().disabled).toBe(true);
    expect(screen.getByText(LOADING)).toBeTruthy();
    await act(async () => { answer.resolve(draftWith({ ...ft.matches!, saved_at: NOW })); });
    await read(sheetFile([RAW_FT[1], ['web-09', 'SN9', 'R9', 'Zoe', 'gi1/0/9', '10.0.0.9']], 'v2.xlsx'));
    expect(screen.getByText(lastTime(NOW))).toBeTruthy();
    await press('Check file');
    expect((await sent(1)).rows).toEqual([
      ['Serial Number', 'Asset Name', 'Owner', 'Destination Rack'], ['SN9', 'web-09', 'Zoe', 'R9'],
    ]);
  });

  it.each<[string, (first: ReturnType<typeof later<MoveSetupDraft>>) => void]>([
    ['answer', (first) => first.resolve(draftWith({ ...RAW_FT_SAVED, saved_at: NOW }))],
    ['failure', (first) => first.reject(new ApiError(500, 'x'))],
  ])('are the last ones asked for: an earlier %s that comes late is not used', async (_, settle) => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    const [first, second] = [later<MoveSetupDraft>(), later<MoveSetupDraft>()];
    api.getMoveSetup.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await press('Check file');
    await inReview();
    await press('Change matches');
    pick('Notes', 'Owner');
    await press('Check file');
    const { ft } = await sent(1);
    await inReview();
    await act(async () => { second.resolve(draftWith({ ...ft.matches!, saved_at: NOW })); });
    await act(async () => { settle(first); });
    await press('Upload a different file');
    expect(screen.queryByText(LOAD_FAILED)).toBeNull();
    await read(sheetFile(RAW_FT, 'v2.xlsx'));
    await press('Change matches');
    expect(comboOf('Notes').value).toBe('Owner');
  });

  it("offer to be read again when they can't be, and only hold back another file meanwhile", async () => {
    await open(serve());
    await read(sheetFile(RAW_FT));
    await press('Match columns');
    pick('Notes', 'Owner');
    api.getMoveSetup.mockRejectedValueOnce(new ApiError(500, 'x')).mockRejectedValueOnce(new ApiError(500, 'x'));
    await press('Check file');
    await inReview();
    expect(button('Next').disabled).toBe(false);
    expect(screen.queryByText(LOAD_FAILED)).toBeNull();
    await press('Upload a different file');
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/reload/i);
    expect(fileInput().disabled).toBe(true);
    await press('Try again');
    await waitFor(() => expect(button('Try again').disabled).toBe(false));
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(fileInput().disabled).toBe(true);
    await press('Keep the current file');
    expect(button('Next').disabled).toBe(false);

    await press('Upload a different file');
    await press('Try again');
    await waitFor(() => expect(screen.queryByText(LOAD_FAILED)).toBeNull());
    expect(api.getMoveSetup).toHaveBeenCalledTimes(3);
    expect(api.getMoveAssetTemplateColumns).toHaveBeenCalledTimes(1);
    await read(sheetFile(RAW_FT, 'v2.xlsx'));
    expect(screen.getByText(lastTime(NOW))).toBeTruthy();
    await press('Check file');
    expect((await sent(1)).rows[0]).toContain('Owner');
  });
});

describe('closing the match card', () => {
  const scrolled = vi.fn();
  beforeEach(() => { Element.prototype.scrollIntoView = function scrollIntoView(this: Element) { scrolled(this.textContent); }; });

  it.each([
    ['the Upload card', 'Upload', false], ['the Review', 'Review · Acme FT.xlsx', true],
  ])('brings the title of %s into view, and gives it the focus', async (_, title, isChecked) => {
    await open(serve(RAW_FT_SAVED));
    expect(document.activeElement).toBe(document.body);                    // the step's heading gets it, on the page
    await read(sheetFile(RAW_FT));
    if (isChecked) {
      await press('Check file');
      await inReview();
    }
    await press('Change matches');
    scrolled.mockClear();
    await press('Back');
    expect(document.activeElement?.textContent).toBe(title);
    expect(scrolled).toHaveBeenCalledWith(title);
  });

  it('does so for the check it started', async () => {
    await open(serve(RAW_FT_SAVED, 'running'));
    await read(sheetFile(RAW_FT));
    await press('Change matches');
    await press('Check file');
    await waitFor(() => expect(document.activeElement?.textContent).toBe('Checking the file…'));
  });
});
