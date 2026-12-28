// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import {
  ApiError, type CrateEstimate, type FtMatches, type ImportJobOut, type MoveSetupDraft, type MoveSetupPatch, type SiteItem,
  type StatusValue,
} from '../lib/api';
import { longDate } from '../lib/format';
import { FT_TEMPLATE, later, ourFile, RAW_FT, RAW_FT_SAVED, rowsOf, sheetFile } from '../test/rawFt';

const denied = vi.hoisted(() => new Set<string>());      // resource:action pairs refused
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    person: { id: 'me-1', display_name: 'Me' }, roles: ['admin'], maxRank: 60, godMode: false,
    can: (resource: string, action = 'view') => !denied.has(`${resource}:${action}`),
    preferences: { list_prefs: {} }, updatePreferences: vi.fn(),
  }),
}));
const api = vi.hoisted(() => ({
  listSites: vi.fn(), listClients: vi.fn(), listPartners: vi.fn(),
  listInitiativeStatuses: vi.fn(), listInitiativeTypes: vi.fn(), listInitiativeSubTypes: vi.fn(),
  listShippingTypes: vi.fn(), listContainerTypes: vi.fn(),
  getNextInitiativeColor: vi.fn(), createMoveSetup: vi.fn(), patchMoveSetup: vi.fn(),
  getMoveSetup: vi.fn(), deleteMoveSetup: vi.fn(), createMoveFromSetup: vi.fn(),
  uploadMoveSetupAssets: vi.fn(), getMoveSetupCheck: vi.fn(), getMoveAssetTemplateColumns: vi.fn(),
}));
vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()), ...api,
}));
if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};
const { default: BulkNewMove } = await import('./BulkNewMove');

const SITES = [
  { id: 's-sjc', name: 'San Jose DC', code: 'SJC', archived_at: null, clients: [] },
  { id: 's-dal', name: 'Dallas DC', code: 'DAL', archived_at: null, clients: [] },
] as unknown as SiteItem[];

function draft(over: Partial<MoveSetupDraft> = {}): MoveSetupDraft {
  return {
    id: 'd1', status: 'preview', error: null, initiative_id: null, total_rows: 0,
    processed_rows: 0, results: null, created_at: '2026-09-24T00:00:00Z', previews: null,
    payload: { move: { name: 'SJC to DAL' }, assets: null, crates: null, trucks: null },
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listSites.mockResolvedValue(SITES);
  for (const fn of [api.listClients, api.listPartners, api.listInitiativeStatuses,
    api.listInitiativeSubTypes, api.listShippingTypes, api.listContainerTypes]) {
    fn.mockResolvedValue([]);
  }
  api.listInitiativeTypes.mockResolvedValue([{ key: 'move', label: 'Move' }] as StatusValue[]);
  api.getNextInitiativeColor.mockResolvedValue('#8b3fb8');
  api.createMoveSetup.mockResolvedValue(draft());
  api.patchMoveSetup.mockResolvedValue(draft());
  api.deleteMoveSetup.mockResolvedValue(undefined);
  api.getMoveSetup.mockResolvedValue(draft());
  api.createMoveFromSetup.mockResolvedValue(draft({ status: 'running', total_rows: 10 }));
  api.getMoveAssetTemplateColumns.mockResolvedValue(FT_TEMPLATE);
});
afterEach(() => { cleanup(); denied.clear(); });

function mount() {
  return render(
    <MemoryRouter initialEntries={['/bulk/new-move']}>
      <Routes>
        <Route path="/bulk/new-move" element={<><Link to="/initiatives">Elsewhere</Link><BulkNewMove /></>} />
        <Route path="/initiatives" element={<p>Initiatives page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const heading = (text: string) => screen.findByRole('heading', { name: text });

async function fillMove(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getAllByRole('textbox')[0]!, 'SJC to DAL');
  const [origin, destination] = screen.getAllByPlaceholderText('Type to search sites…');
  await user.click(origin!);
  await user.click(await screen.findByText('San Jose DC'));
  await user.click(destination!);
  await user.click(await screen.findByText('Dallas DC'));
}

it('step 1 names what is missing, then creates the draft as a move', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  expect(screen.queryByRole('button', { name: 'Skip this step' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Next' }));
  expect(await screen.findByText('The move needs a name, an origin site, and a destination site.')).toBeTruthy();
  expect(api.createMoveSetup).not.toHaveBeenCalled();

  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  expect(api.createMoveSetup).toHaveBeenCalledWith(expect.objectContaining({
    initiative_type: 'move', name: 'SJC to DAL',
    origin_site_id: 's-sjc', destination_site_id: 's-dal',
  }));
});

it('Back keeps what was entered and Next then updates the same draft', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 1 of 5 · The move');
  expect((screen.getAllByRole('textbox')[0] as HTMLInputElement).value).toBe('SJC to DAL');
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  expect(api.createMoveSetup).toHaveBeenCalledTimes(1);
  expect(api.patchMoveSetup).toHaveBeenCalledWith('d1', { move: expect.objectContaining({ name: 'SJC to DAL' }) });
});

it('Skip this step saves the skip and moves on, with crates prefilled from the site codes', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 3 of 5 · Crates');
  expect(api.patchMoveSetup).toHaveBeenCalledWith('d1', { skip: ['assets'] });
  expect((screen.getByLabelText('Naming convention') as HTMLInputElement).value).toBe('CRT-SJC-DAL-xxx');
});

function checked(crates: number): ImportJobOut {
  const crate_estimate: CrateEstimate = { crates, uncapped: crates, needed: crates, devices: 9,
    ru: 18, over_10u: 0, unknown_size: 0, racks: 0, nodes: 0 };
  return {
    id: `c${crates}`, initiative_id: null, kind: 'move_assets', filename: 'ft.csv', options: {},
    phase: 'validate', status: 'completed', total_rows: 9, processed_rows: 9, created_count: 9,
    updated_count: 0, error_count: 0, error: null, created_at: '', started_at: null, finished_at: null,
    results: { summary: { created: 9 }, details: [], crate_estimate },
  } as ImportJobOut;
}

/** Drop a file once the step takes one, and wait until it is read. */
async function drop(user: ReturnType<typeof userEvent.setup>, file: File) {
  const input = document.querySelector('input[type=file]') as HTMLInputElement;
  await waitFor(() => expect(input.disabled).toBe(false));
  await user.upload(input, file);
  await waitFor(() => expect(screen.queryByText('Reading the file…')).toBeNull());
}

async function uploadFt(user: ReturnType<typeof userEvent.setup>) {
  await drop(user, ourFile());
  await user.click(screen.getByRole('button', { name: 'Check file' }));
}

it('the crate count starts from the From-To estimate and follows it until a count is typed', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValueOnce(checked(4)).mockResolvedValueOnce(checked(6))
    .mockResolvedValueOnce(checked(8));
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await uploadFt(user);
  await waitFor(() => expect((screen.getByRole('button', { name: 'Next' }) as HTMLButtonElement).disabled).toBe(false));
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 3 of 5 · Crates');
  const count = () => screen.getByLabelText('Count') as HTMLInputElement;
  expect(count().value).toBe('4');
  expect(screen.getByText(/^Estimated 4 crates from 9 devices/)).toBeTruthy();

  // a new file before any count is typed: the count follows the estimate
  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: "Upload a different file" }));
  await uploadFt(user);
  await waitFor(() => expect((screen.getByRole('button', { name: 'Next' }) as HTMLButtonElement).disabled).toBe(false));
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 3 of 5 · Crates');
  expect(count().value).toBe('6');

  // a typed count is kept; the newer estimate is offered instead
  await user.clear(count());
  await user.type(count(), '10');
  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: "Upload a different file" }));
  await uploadFt(user);
  await waitFor(() => expect((screen.getByRole('button', { name: 'Next' }) as HTMLButtonElement).disabled).toBe(false));
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 3 of 5 · Crates');
  expect(count().value).toBe('10');
  expect(screen.getByRole('button', { name: 'Use estimate (8)' })).toBeTruthy();
});

it('leaving with a draft open asks first, and Discard deletes the draft', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  await user.click(screen.getByText('Elsewhere'));              // no draft yet: just leaves
  expect(await screen.findByText('Initiatives page')).toBeTruthy();
  cleanup();

  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByText('Elsewhere'));
  expect(await screen.findByRole('heading', { name: 'Discard this move setup?' })).toBeTruthy();
  await user.click(screen.getByRole('button', { name: 'Keep editing' }));
  expect(screen.queryByText('Discard this move setup?')).toBeNull();
  await user.click(screen.getByText('Elsewhere'));
  await user.click(await screen.findByRole('button', { name: 'Discard' }));
  expect(await screen.findByText('Initiatives page')).toBeTruthy();
  await waitFor(() => expect(api.deleteMoveSetup).toHaveBeenCalledWith('d1'));
});

const settle = (ms: number) => new Promise((resolve) => { setTimeout(resolve, ms); });

/** Step 1 → Review with every optional step skipped. */
async function toReview(user: ReturnType<typeof userEvent.setup>) {
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 3 of 5 · Crates');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 4 of 5 · Trucks');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 5 of 5 · Review and create');
}

async function startCreate(user: ReturnType<typeof userEvent.setup>) {
  api.getMoveSetup.mockResolvedValue(draft({ status: 'running', total_rows: 10 }));
  await user.click(screen.getByRole('button', { name: 'Create move' }));
  await screen.findByRole('button', { name: 'Creating…' });
}

it('leaving during Create warns it will finish without you, and Leave deletes nothing', async () => {
  const user = userEvent.setup();
  mount();
  await toReview(user);
  await startCreate(user);
  await user.click(screen.getByText('Elsewhere'));
  expect(await screen.findByText(
    'The move is being created and will finish without you. Leave anyway?')).toBeTruthy();
  expect(screen.queryByText('Discard this move setup?')).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Stay' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  await user.click(screen.getByText('Elsewhere'));
  await user.click(await screen.findByRole('button', { name: 'Leave' }));
  expect(await screen.findByText('Initiatives page')).toBeTruthy();
  await settle(50);
  expect(api.deleteMoveSetup).not.toHaveBeenCalled();
});

it('unmounting while the move is being created deletes nothing; before Create it deletes', async () => {
  const user = userEvent.setup();
  const view = mount();
  await toReview(user);
  view.unmount();                                  // the back button, before Create
  expect(api.deleteMoveSetup).toHaveBeenCalledWith('d1', { keepalive: true });

  vi.clearAllMocks();
  api.patchMoveSetup.mockResolvedValue(draft());
  api.createMoveSetup.mockResolvedValue(draft());
  api.createMoveFromSetup.mockResolvedValue(draft({ status: 'running', total_rows: 10 }));
  const again = mount();
  await toReview(user);
  await startCreate(user);
  again.unmount();                                 // the back button, while running
  await settle(50);
  expect(api.deleteMoveSetup).not.toHaveBeenCalled();
});

it('going Back through a skipped crates step never saves it, and Review still shows Skipped', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 3 of 5 · Crates');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 4 of 5 · Trucks');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 5 of 5 · Review and create');
  api.patchMoveSetup.mockClear();

  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 4 of 5 · Trucks');
  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 3 of 5 · Crates');
  await settle(600);                               // past the 400 ms auto-save
  expect(api.patchMoveSetup).not.toHaveBeenCalled();
  expect(screen.getByText('This step is skipped. Change any field to include it.')).toBeTruthy();

  await user.click(screen.getByRole('button', { name: 'Next' }));      // no edits: still skipped
  await heading('Step 4 of 5 · Trucks');
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 5 of 5 · Review and create');
  await settle(600);
  expect(api.patchMoveSetup).not.toHaveBeenCalled();
  const crates = screen.getByText('Crates', { selector: '.eyebrow-sm' }).closest('section') as HTMLElement;
  expect(crates.textContent).toContain('Skipped');
});

it('editing a skipped step includes it again', async () => {
  const user = userEvent.setup();
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await heading('Step 2 of 5 · From-To assets');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 3 of 5 · Crates');
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  await heading('Step 4 of 5 · Trucks');
  await user.click(screen.getByRole('button', { name: 'Back' }));
  await heading('Step 3 of 5 · Crates');
  api.patchMoveSetup.mockClear();
  const convention = screen.getByLabelText('Naming convention');
  await user.clear(convention);
  await user.type(convention, 'CRATE-xx');
  expect(screen.queryByText('This step is skipped. Change any field to include it.')).toBeNull();
  await waitFor(() => expect(api.patchMoveSetup).toHaveBeenCalledWith(
    'd1', { crates: expect.objectContaining({ convention: 'CRATE-xx' }) }));
});

it('says which permissions are missing instead of opening the wizard', async () => {
  denied.add('containers:add');
  mount();
  expect(await screen.findByText(
    'You need permission to add initiatives, containers, and trucks to create a move here.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Next' })).toBeNull();
  expect(api.listSites).not.toHaveBeenCalled();
});

// ── A client's raw From-To (F-T) ─────────────────────────────────────

const LAST_TIME = `Matched the same way as last time (${longDate(RAW_FT_SAVED.saved_at!)})`;
const NOT_SAVED = 'Not saved: DATA 1, iDRAC IP';
const NOW = '2026-12-28T15:00:00Z';
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const comboOf = (header: string) => screen.getByLabelText(`Our column for ${header}`) as HTMLInputElement;
function pick(header: string, target: string) {
  fireEvent.focus(comboOf(header));
  fireEvent.mouseDown(within(document.querySelector('.combo-menu') as HTMLElement).getByText(target));
}

/** The draft as the server has it: every call works on it, and answers with a copy. */
function serveDraft(ft_matches: FtMatches | null = null) {
  let stored = draft();
  stored = { ...stored, payload: { ...stored.payload!, ft_matches } };
  const put = (payload: Partial<MoveSetupDraft['payload']>) => {
    stored = { ...stored, payload: { ...stored.payload!, ...payload } };
    return stored;
  };
  api.createMoveSetup.mockImplementation(async () => stored);
  api.getMoveSetup.mockImplementation(async () => stored);
  api.patchMoveSetup.mockImplementation(async (_id: string, { skip = [], ...body }: MoveSetupPatch) =>
    put({ ...body, ...Object.fromEntries(skip.map((s) => [s, null])) } as Partial<MoveSetupDraft['payload']>));
  api.uploadMoveSetupAssets.mockImplementation(async (_id: string, file: File, opts: { ft: { matches: FtMatches | null } }) => {
    put({ assets: { check_job_id: 'c4', filename: file.name } });
    if (opts.ft.matches) put({ ft_matches: { ...opts.ft.matches, saved_at: NOW } });
    return checked(4);
  });
  return { stored: () => stored };
}

async function toAssets(user: ReturnType<typeof userEvent.setup>) {
  mount();
  await heading('Step 1 of 5 · The move');
  await fillMove(user);
  await user.click(button('Next'));
  await heading('Step 2 of 5 · From-To assets');
}
async function next(user: ReturnType<typeof userEvent.setup>, title: string) {
  await waitFor(() => expect(button('Next').disabled).toBe(false));
  await user.click(button('Next'));
  await heading(title);
}
async function back(user: ReturnType<typeof userEvent.setup>, title: string) {
  await user.click(button('Back'));
  await heading(title);
}

it('reads the template columns when the assets step is first opened, and only then', async () => {
  const user = userEvent.setup();
  serveDraft();
  await toAssets(user);
  expect(api.getMoveAssetTemplateColumns).toHaveBeenCalledTimes(1);
  await back(user, 'Step 1 of 5 · The move');
  await next(user, 'Step 2 of 5 · From-To assets');
  expect(api.getMoveAssetTemplateColumns).toHaveBeenCalledTimes(1);
  expect((document.querySelector('input[type=file]') as HTMLInputElement).disabled).toBe(false);
  expect(api.getMoveSetup).not.toHaveBeenCalled();
  cleanup();

  api.getMoveAssetTemplateColumns.mockClear();
  mount();
  await heading('Step 1 of 5 · The move');
  await settle(20);
  expect(api.getMoveAssetTemplateColumns).not.toHaveBeenCalled();
});

it('Back and Next keep the file with its matches and options, before the check and after it', async () => {
  const user = userEvent.setup();
  serveDraft();
  await toAssets(user);
  await drop(user, sheetFile(RAW_FT));
  await user.click(screen.getByRole('radio', { name: /Always create/ }));
  await user.click(button('Match columns'));
  await heading('Step 2 of 5 · From-To assets');
  pick('Notes', 'Owner');
  await user.click(button('Back'));                            // the card's: still on this step
  await heading('Step 2 of 5 · From-To assets');
  await back(user, 'Step 1 of 5 · The move');
  await next(user, 'Step 2 of 5 · From-To assets');
  expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
  await user.click(button('Match columns'));
  expect(comboOf('Notes').value).toBe('Owner');
  await user.click(button('Check file'));
  await screen.findByRole('button', { name: 'Upload a different file' });

  await next(user, 'Step 3 of 5 · Crates');
  await back(user, 'Step 2 of 5 · From-To assets');
  expect(screen.getByText(NOT_SAVED)).toBeTruthy();
  await user.click(button('Change matches'));
  expect(comboOf('Notes').value).toBe('Owner');
  pick('Notes', 'Disposition');
  await user.click(button('Check file'));
  await waitFor(() => expect(api.uploadMoveSetupAssets).toHaveBeenCalledTimes(2));
  const [, file, options] = api.uploadMoveSetupAssets.mock.calls[1];
  expect((await rowsOf(file))[0]).toContain('Disposition');
  expect(options).toMatchObject({ makeModelMode: 'force', generateSerials: true });
});

it('takes only the matches from the draft read after an upload, whenever that answer comes', async () => {
  const user = userEvent.setup();
  const server = serveDraft();
  await toAssets(user);
  await drop(user, sheetFile(RAW_FT));
  await user.click(button('Match columns'));
  pick('Notes', 'Owner');
  const answer = later<MoveSetupDraft>();
  api.getMoveSetup.mockReturnValueOnce(answer.promise);
  await user.click(button('Check file'));
  await screen.findByRole('button', { name: 'Upload a different file' });
  const asOfTheUpload = server.stored();
  expect(asOfTheUpload.payload!.crates).toBeNull();

  // crates and trucks are saved before the answer comes
  await next(user, 'Step 3 of 5 · Crates');
  const type = screen.getByLabelText('Count');
  await user.clear(type);
  await user.type(type, '0');
  const convention = screen.getByLabelText('Naming convention');
  await user.clear(convention);
  await user.type(convention, 'CRATE-xx');
  await next(user, 'Step 4 of 5 · Trucks');
  await user.clear(screen.getByLabelText('Count'));
  await user.type(screen.getByLabelText('Count'), '2');
  api.getMoveSetup.mockReturnValue(new Promise(() => {}));     // Review shows what the page has
  await next(user, 'Step 5 of 5 · Review and create');
  const section = (title: string) => screen.getByText(title, { selector: '.eyebrow-sm' }).closest('section')!.textContent;
  const before = ['From-To assets', 'Crates', 'Trucks'].map(section);
  expect(before[1]).toContain('No crates');
  expect(before[2]).toContain('TRK-SJC-DAL-002');
  await act(async () => { answer.resolve(asOfTheUpload); });
  expect(['From-To assets', 'Crates', 'Trucks'].map(section)).toEqual(before);

  // and the matches in it are used for the next file
  await back(user, 'Step 4 of 5 · Trucks');
  await back(user, 'Step 3 of 5 · Crates');
  await back(user, 'Step 2 of 5 · From-To assets');
  await user.click(button('Upload a different file'));
  await drop(user, sheetFile([RAW_FT[1], ['web-09', 'SN9', 'R9', 'Zoe', 'gi1/0/9', '10.0.0.9']], 'v2.xlsx'));
  expect(screen.getByText(`Matched the same way as last time (${longDate(NOW)})`)).toBeTruthy();
}, 15000);

it('Skip this step drops the file and what was said of it, but not the matches', async () => {
  const user = userEvent.setup();
  serveDraft(RAW_FT_SAVED);
  await toAssets(user);
  await drop(user, sheetFile(RAW_FT));
  expect(screen.getByText(LAST_TIME)).toBeTruthy();            // the draft's own, from the start
  await user.click(button('Check file'));
  await screen.findByRole('button', { name: 'Upload a different file' });
  await user.click(button('Skip this step'));
  await heading('Step 3 of 5 · Crates');
  await back(user, 'Step 2 of 5 · From-To assets');
  expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
  expect(screen.queryByText(/Matched the same way|Not saved/)).toBeNull();
  expect(button('Check file').disabled).toBe(true);
  await drop(user, sheetFile(RAW_FT));
  expect(screen.getByText(`Matched the same way as last time (${longDate(NOW)})`)).toBeTruthy();
});

it('Try again after a failed read leaves the setup as it was', async () => {
  const user = userEvent.setup();
  const server = serveDraft();
  api.getMoveAssetTemplateColumns.mockRejectedValueOnce(new ApiError(500, 'x'));
  await toAssets(user);
  await user.click(await screen.findByRole('button', { name: 'Try again' }));
  await drop(user, ourFile());
  await user.click(button('Check file'));
  await screen.findByRole('button', { name: 'Upload a different file' });
  expect(server.stored().payload!.assets).toEqual({ check_job_id: 'c4', filename: 'assets.xlsx' });
  expect(api.createMoveSetup).toHaveBeenCalledTimes(1);
  await back(user, 'Step 1 of 5 · The move');
  expect((screen.getAllByRole('textbox')[0] as HTMLInputElement).value).toBe('SJC to DAL');
});
