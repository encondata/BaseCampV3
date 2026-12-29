// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  ApiError, type ClientChoice, type CrateEstimate, type FtMatches, type ImportJobOut, type ImportRowDetail,
  type MoveAssetUploadOptions, type MoveSetupDraft, type MoveSetupPatch, type SiteItem, type StatusValue,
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
  recheckMoveSetupAssets: vi.fn(), putMoveSetupChoices: vi.fn(),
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

const LOST = new TypeError('Failed to fetch');

/** The draft and its check as the server has them: every call works on them.
 *  `loses` is what goes missing (an upload itself, or else the answer to something),
 *  `fault` how that looks to the page, and `offline` fails what is read. */
function serveDraft(ft_matches: FtMatches | null = null) {
  let stored = draft();
  stored = { ...stored, payload: { ...stored.payload!, ft_matches } };
  let n = 0;
  const server = {
    stored: () => stored, check: null as ImportJobOut | null, details: [] as ImportRowDetail[],
    loses: null as 'upload' | 'answer' | 'recheck' | 'skip' | null, fault: LOST as Error, offline: false,
    start: (filename: string, options: Record<string, unknown>) => start(filename, options),
    /** The last upload that went missing gets there after all. */
    land: () => {},
  };
  const put = (payload: Partial<MoveSetupDraft['payload']>) => {
    stored = { ...stored, payload: { ...stored.payload!, ...payload } };
    return stored;
  };
  const start = (filename: string, options: Record<string, unknown>) => {
    n += 1;
    const job = checked(4);
    server.check = { ...job, id: `check-${n}`, filename, options, results: { ...job.results!, details: server.details } };
    put({ assets: { check_job_id: server.check.id, filename } });
    return server.check;
  };
  const read = async <T,>(value: () => T) => {
    if (server.offline) throw LOST;
    return value();
  };
  api.createMoveSetup.mockImplementation(async () => stored);
  api.getMoveSetup.mockImplementation(() => read(() => stored));
  api.getMoveSetupCheck.mockImplementation(() => read(() => {
    if (!server.check) throw new ApiError(404, 'no_asset_check');
    return server.check;
  }));
  api.patchMoveSetup.mockImplementation(async (_id: string, { skip = [], ...body }: MoveSetupPatch) => {
    if (skip.includes('assets')) server.check = null;
    const saved = put({ ...body, ...Object.fromEntries(skip.map((section) => [section, null])) } as Partial<MoveSetupDraft['payload']>);
    if (server.loses === 'skip' && skip.includes('assets')) throw server.fault;
    return saved;
  });
  api.uploadMoveSetupAssets.mockImplementation(async (_id: string, file: File, opts: MoveAssetUploadOptions) => {
    const arrive = () => {
      // jsonb keeps an object's keys in an order of its own
      const ft_names = Object.fromEntries(Object.entries(opts.ft!.names).reverse());
      const job = start(file.name.replaceAll('"', '%22'), {      // how a browser sends a quote
        make_model_mode: opts.makeModelMode, generate_serials: opts.generateSerials, header_row: opts.ft!.header_row, ft_names });
      if (opts.ft!.matches) put({ ft_matches: { ...opts.ft!.matches, saved_at: NOW } });
      return job;
    };
    if (server.loses === 'upload') { server.land = arrive; throw server.fault; }
    const job = arrive();
    if (server.loses === 'answer') throw server.fault;
    return job;
  });
  api.recheckMoveSetupAssets.mockImplementation(async () => {
    const job = start(server.check!.filename, server.check!.options);
    if (server.loses === 'recheck') throw server.fault;
    return job;
  });
  api.putMoveSetupChoices.mockImplementation(async (_id: string, choices: Record<string, ClientChoice>) => {
    const client_choices = Object.fromEntries(Object.entries(choices).map(([k, choice]) => [k, { choice, from_client_id: 'c9' }]));
    server.check = { ...server.check!, options: { ...server.check!.options, client_choices } };
    return server.check;
  });
  return server;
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
  expect(server.stored().payload!.assets).toEqual({ check_job_id: 'check-1', filename: 'assets.xlsx' });
  expect(api.createMoveSetup).toHaveBeenCalledTimes(1);
  await back(user, 'Step 1 of 5 · The move');
  expect((screen.getAllByRole('textbox')[0] as HTMLInputElement).value).toBe('SJC to DAL');
});

// ── The check on the page is the one the draft has ───────────────────

type User = ReturnType<typeof userEvent.setup>;
const press = (user: User, name: string) => user.click(button(name));
const inReview = () => screen.findByRole('button', { name: 'Upload a different file' });
const matchCard = () => screen.queryByRole('table', { name: 'Column matches' })?.closest('.imp-card') ?? null;
const UNKNOWN = /We couldn't tell whether the file was uploaded\./;
const NETWORK_ERROR = /Network error/;
const file = () => document.querySelector('input[type=file]') as HTMLInputElement;
/** One asset that belongs to another client, to choose Continue or Skip for. */
const FLAGGED = [{ row: 3, serial_number: 'sn1', status: 'conflict', message: 'x',
  current_client: { id: 'c9', name: 'Initech' } }] as unknown as ImportRowDetail[];

/** The assets step with RAW_FT checked: its ports and addresses are not saved. */
async function toReviewOfFile(user: User) {
  await toAssets(user);
  await drop(user, sheetFile(RAW_FT));
  await press(user, 'Check file');
  await inReview();
}

describe('the second click of a double-click', () => {
  it.each(['Upload', 'Review'])("on the match card's Back, opened from %s, does nothing", async (from) => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    if (from === 'Review') await toReviewOfFile(user);
    else {
      await toAssets(user);
      await drop(user, sheetFile(RAW_FT));
    }
    await press(user, 'Change matches');
    await press(user, 'Back');
    const here = from === 'Review' ? ['Skip this step', 'Check again'] : ['Skip this step', 'Check file'];
    for (const name of here) fireEvent.click(button(name), { detail: 2 });
    await settle(20);
    await heading('Step 2 of 5 · From-To assets');
    expect(api.patchMoveSetup).not.toHaveBeenCalled();
    expect(api.recheckMoveSetupAssets).not.toHaveBeenCalled();
    expect(api.uploadMoveSetupAssets).toHaveBeenCalledTimes(from === 'Review' ? 1 : 0);
    expect(server.check?.id).toBe(from === 'Review' ? 'check-1' : undefined);
    await press(user, 'Skip this step');
    await heading('Step 3 of 5 · Crates');
  });
});

describe('an upload without an answer', () => {
  /** Change matches in Review, so that the ports are saved, and send that. */
  async function sendWithPorts(user: User) {
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    await press(user, 'Check file');
  }

  it('that the server took shows its check, with the lines of the file that was sent', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    await toReviewOfFile(user);
    server.loses = 'answer';
    await sendWithPorts(user);
    await inReview();
    expect(server.check!.id).toBe('check-2');
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(screen.queryByText(LAST_TIME)).toBeNull();
    expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
    expect(button('Next').disabled).toBe(false);
    expect(button('Change matches').disabled).toBe(false);
    // the matches it saved are read again, as after an upload with an answer
    await press(user, 'Upload a different file');
    await drop(user, sheetFile(RAW_FT, 'v2.xlsx'));
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(screen.getByText(`Matched the same way as last time (${longDate(NOW)})`)).toBeTruthy();
  });

  it('that the server did not take leaves everything as it was, with the error', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    await toReviewOfFile(user);
    server.loses = 'upload';
    await sendWithPorts(user);
    expect((await screen.findByText(NETWORK_ERROR)).closest('.imp-card')).toBe(matchCard());
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    await press(user, 'Back');
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
    expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
  });

  it('that was the first one is told the same way: taken or not', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    await toAssets(user);
    await drop(user, sheetFile(RAW_FT));
    server.loses = 'upload';
    await press(user, 'Check file');
    await screen.findByText(NETWORK_ERROR);
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Keep the current file' })).toBeNull();
    server.loses = 'answer';
    await press(user, 'Check file');
    await inReview();
    expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
  });

  it('is not asked about when the server said no', async () => {
    const user = userEvent.setup();
    serveDraft(RAW_FT_SAVED);
    await toReviewOfFile(user);
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await sendWithPorts(user);
    await screen.findByText('File is too large (20 MB max).');
    expect(api.getMoveSetupCheck).not.toHaveBeenCalled();
  });

  /** The file with its ports is sent, and neither that nor what the draft has now gets an answer. */
  async function sendAndLoseSight(user: User, loses: 'upload' | 'answer') {
    const server = serveDraft(RAW_FT_SAVED);
    await toReviewOfFile(user);
    server.loses = loses;
    server.offline = true;
    await sendWithPorts(user);
    expect((await screen.findByText(UNKNOWN)).closest('.imp-card')).toBe(matchCard());
    return server;
  }

  it.each(['upload', 'answer'] as const)('keeps the old check out of reach while there is no telling (the %s was lost)', async (loses) => {
    const user = userEvent.setup();
    const server = await sendAndLoseSight(user, loses);
    const outOfReach = () => {
      expect(screen.getByText(UNKNOWN)).toBeTruthy();
      expect(screen.queryByText('Upload a different file')).toBeNull();
      expect(screen.queryByRole('button', { name: 'Keep the current file' })).toBeNull();
      expect(button('Next').disabled).toBe(true);
      expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();   // the file is there to send again
      expect(file().disabled).toBe(true);                      // the matches for another one may be old
      for (const name of ['Check file', 'Skip this step']) expect(button(name).disabled).toBe(false);
    };
    await press(user, 'Back');
    outOfReach();
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    outOfReach();
    await press(user, 'Try again');                            // and that fails too
    await waitFor(() => expect(button('Try again').disabled).toBe(false));
    outOfReach();

    server.offline = false;
    await press(user, 'Try again');
    await waitFor(() => expect(screen.queryByText(UNKNOWN)).toBeNull());
    if (loses === 'answer') {
      await inReview();
      expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
      expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
      expect(button('Next').disabled).toBe(false);
      expect(button('Change matches')).toBeTruthy();
      return;
    }
    // nothing was taken: the file is still there to send, and the old check can be kept again
    expect(screen.getByText(NETWORK_ERROR)).toBeTruthy();
    expect(screen.getByText('Acme FT.xlsx')).toBeTruthy();
    await press(user, 'Keep the current file');
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  it('is asked about from the match card too', async () => {
    const user = userEvent.setup();
    const server = await sendAndLoseSight(user, 'upload');
    server.offline = false;
    await press(user, 'Try again');
    await waitFor(() => expect(screen.queryByText(UNKNOWN)).toBeNull());
    expect(screen.getByText(NETWORK_ERROR).closest('.imp-card')).toBe(matchCard());
    expect(comboOf('DATA 1').value).toBe('Data 1');
    await press(user, 'Back');                                 // to the Review it was opened from
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  it('is over once another one is taken, and not when that is refused', async () => {
    const user = userEvent.setup();
    const server = await sendAndLoseSight(user, 'upload');
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press(user, 'Check file');
    await screen.findByText('File is too large (20 MB max).');
    expect(screen.getByText(UNKNOWN)).toBeTruthy();
    server.loses = null;
    await press(user, 'Check file');
    await inReview();
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  it('is over with Skip this step', async () => {
    const user = userEvent.setup();
    const server = await sendAndLoseSight(user, 'answer');
    await press(user, 'Back');
    await press(user, 'Skip this step');
    await heading('Step 3 of 5 · Crates');
    server.offline = false;
    await back(user, 'Step 2 of 5 · From-To assets');
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
    expect(file().disabled).toBe(false);
  });

  it('has the lines of the one that was taken, when two went without an answer', async () => {
    const user = userEvent.setup();
    const server = await sendAndLoseSight(user, 'answer');
    server.loses = 'upload';
    pick('DATA 1', 'Skip');
    await press(user, 'Check file');                           // this one never arrives
    await waitFor(() => expect(button('Try again').disabled).toBe(false));
    server.offline = false;
    await press(user, 'Try again');
    await inReview();
    expect(server.check!.id).toBe('check-2');
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(screen.queryByText(NOT_SAVED)).toBeNull();
  });
});

describe('an answer about choices that comes late', () => {
  /** Skip is chosen for the flagged asset, and the answer is on its way. */
  async function choose(user: User) {
    const server = serveDraft(RAW_FT_SAVED);
    server.details = FLAGGED;
    await toReviewOfFile(user);
    const answer = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(answer.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    const saved = { ...server.check!, options: {
      ...server.check!.options, client_choices: { sn1: { choice: 'skip', from_client_id: 'c9' } } } } as ImportJobOut;
    return { server, arrive: () => act(async () => { answer.resolve(saved); }) };
  }

  it.each(['before', 'after'])("%s the skip's own answer doesn't bring the check back", async (when) => {
    const user = userEvent.setup();
    const { server, arrive } = await choose(user);
    const skipped = later<MoveSetupDraft>();
    api.patchMoveSetup.mockReturnValueOnce(skipped.promise);
    await press(user, 'Skip this step');
    if (when === 'before') await arrive();
    await act(async () => { skipped.resolve({ ...server.stored(), payload: { ...server.stored().payload!, assets: null } }); });
    await heading('Step 3 of 5 · Crates');
    if (when === 'after') await arrive();
    await back(user, 'Step 2 of 5 · From-To assets');
    expect(screen.queryByText('Upload a different file')).toBeNull();
    expect(button('Next').disabled).toBe(true);
  });

  it.each(['before', 'after'])('%s the answer to a new upload leaves the new check', async (when) => {
    const user = userEvent.setup();
    const { server, arrive } = await choose(user);
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    await press(user, 'Change matches');
    server.details = [];
    pick('DATA 1', 'Data 1');
    const uploaded = later<ImportJobOut>();
    api.uploadMoveSetupAssets.mockReturnValueOnce(uploaded.promise);
    await press(user, 'Check file');
    if (when === 'before') await arrive();
    await act(async () => { uploaded.resolve({ ...checked(4), id: 'new', filename: 'new.xlsx' }); });
    await inReview();
    if (when === 'after') await arrive();
    expect(screen.getByText('Review · new.xlsx')).toBeTruthy();
    expect(screen.queryByLabelText('Choice for sn1')).toBeNull();
    expect(button('Next').disabled).toBe(false);
  });
});

it("a poll that answers together with a skip doesn't bring the check back", async () => {
  const user = userEvent.setup();
  const server = serveDraft(RAW_FT_SAVED);
  await toAssets(user);
  await drop(user, sheetFile(RAW_FT));
  const running = { ...checked(4), id: 'check-1', status: 'running', results: null } as ImportJobOut;
  api.uploadMoveSetupAssets.mockResolvedValueOnce(running);
  const polled = later<ImportJobOut>();
  api.getMoveSetupCheck.mockReturnValueOnce(polled.promise);
  await press(user, 'Check file');
  await waitFor(() => expect(api.getMoveSetupCheck).toHaveBeenCalled(), { timeout: 3000 });
  const skipped = later<MoveSetupDraft>();
  api.patchMoveSetup.mockReturnValueOnce(skipped.promise);
  await press(user, 'Skip this step');
  await act(async () => {
    skipped.resolve(server.stored());
    polled.resolve({ ...checked(4), id: 'check-1' });
  });
  await heading('Step 3 of 5 · Crates');
  await back(user, 'Step 2 of 5 · From-To assets');
  expect(screen.queryByText('Upload a different file')).toBeNull();
  expect(button('Next').disabled).toBe(true);
});

describe('choices for the check on the page', () => {
  const choice = () => screen.getByLabelText('Choice for sn1').querySelector('[aria-selected="true"]')?.textContent;
  const answers = (server: ReturnType<typeof serveDraft>, picked: ClientChoice) => ({
    ...server.check!, options: { ...server.check!.options, client_choices: { sn1: { choice: picked, from_client_id: 'c9' } } },
  }) as ImportJobOut;
  async function start(user: User) {
    const server = serveDraft(RAW_FT_SAVED);
    server.details = FLAGGED;
    await toReviewOfFile(user);
    return server;
  }

  it.each(['first', 'last'])('are the last ones made, when the answer to the ones before comes %s', async (when) => {
    const user = userEvent.setup();
    const server = await start(user);
    const [before, last] = [later<ImportJobOut>(), later<ImportJobOut>()];
    api.putMoveSetupChoices.mockReturnValueOnce(before.promise).mockReturnValueOnce(last.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await user.click(screen.getByRole('tab', { name: /^Continue/ }));
    const arrive = [() => before.resolve(answers(server, 'skip')), () => last.resolve(answers(server, 'continue'))];
    for (const answer of when === 'first' ? arrive : arrive.reverse()) await act(async () => { answer(); });
    expect(button('Next').disabled).toBe(false);
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    expect(choice()).toMatch(/^Continue/);
    expect(button('Next').disabled).toBe(false);
  });

  it('are shown when they were saved while the step was left and opened again', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    const answer = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(answer.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    expect(button('Next').disabled).toBe(true);
    await act(async () => { answer.resolve(answers(server, 'skip')); });
    expect(choice()).toBe('Skip');
    expect(button('Next').disabled).toBe(false);
  });
});

it('Check again waits for a skip that is on its way', async () => {
  const user = userEvent.setup();
  serveDraft(RAW_FT_SAVED);
  await toReviewOfFile(user);
  const answer = later<MoveSetupDraft>();
  api.patchMoveSetup.mockReturnValueOnce(answer.promise);
  await press(user, 'Skip this step');
  expect(button('Check again').disabled).toBe(true);
  await act(async () => { answer.reject(new ApiError(500, 'x')); });
  expect(button('Check again').disabled).toBe(false);
});

describe('choices that could not be saved', () => {
  const FAILED = 'Something went wrong. Try again.';
  async function fail(user: User) {
    serveDraft(RAW_FT_SAVED).details = FLAGGED;
    await toReviewOfFile(user);
    const answer = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(answer.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    return () => act(async () => { answer.reject(new ApiError(500, 'x')); });
  }

  it.each(['before', 'while'])('are said in Review, and only there, when that comes %s the match card is open', async (when) => {
    const user = userEvent.setup();
    const arrive = await fail(user);
    if (when === 'before') await arrive();
    await press(user, 'Change matches');
    if (when === 'while') await arrive();
    expect(matchCard()).toBeTruthy();
    expect(screen.queryByText(FAILED)).toBeNull();
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press(user, 'Check file');                           // the card's own error
    expect((await screen.findByText('File is too large (20 MB max).')).closest('.imp-card')).toBe(matchCard());
    await press(user, 'Back');
    expect(screen.queryByText('File is too large (20 MB max).')).toBeNull();
    expect(screen.getByText(FAILED)).toBeTruthy();
    expect(button('Next').disabled).toBe(true);
    await user.click(screen.getByRole('tab', { name: /^Continue/ }));      // saved this time
    await waitFor(() => expect(button('Next').disabled).toBe(false));
    expect(screen.queryByText(FAILED)).toBeNull();
  });

  it('are still said after another file was tried and not kept', async () => {
    const user = userEvent.setup();
    await (await fail(user))();
    await press(user, 'Upload a different file');
    expect(screen.queryByText(FAILED)).toBeNull();
    await drop(user, ourFile());
    api.uploadMoveSetupAssets.mockRejectedValueOnce(new ApiError(422, 'file_too_large'));
    await press(user, 'Check file');
    await screen.findByText('File is too large (20 MB max).');
    expect(screen.queryByText(FAILED)).toBeNull();
    await press(user, 'Keep the current file');
    expect(screen.getByText(FAILED)).toBeTruthy();
  });

  it('are not said of the check that replaced theirs', async () => {
    const user = userEvent.setup();
    await (await fail(user))();
    await press(user, 'Check again');
    await waitFor(() => expect(button('Check again').disabled).toBe(false));
    expect(screen.queryByText(FAILED)).toBeNull();
  });
});

describe('an answer from the gateway instead of the server', () => {
  it.each([502, 503, 504])('is no answer to an upload (%i)', async (status) => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    server.fault = new ApiError(status, 'unknown_error');
    await toAssets(user);
    await drop(user, sheetFile(RAW_FT));
    server.loses = 'upload';
    await press(user, 'Check file');
    await screen.findByText('Something went wrong. Try again.');            // asked, and not taken
    expect(api.getMoveSetupCheck).toHaveBeenCalledTimes(1);
    server.loses = 'answer';
    await press(user, 'Check file');
    await inReview();
    expect(screen.queryByText('Something went wrong. Try again.')).toBeNull();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
  });
});

describe('the last step', () => {
  const LOADING = 'Loading the review…';
  const LOAD_FAILED = "Couldn't load the review.";
  const LAST = 'Step 5 of 5 · Review and create';
  const added = (serial_number: string) => [{ row: 3, serial_number, status: 'created', message: 'x' }] as unknown as ImportRowDetail[];
  const assets = () => screen.getByText('From-To assets', { selector: '.eyebrow-sm' }).closest('section') as HTMLElement;
  const create = () => button('Create move');
  /** A file is checked, and has one asset: FIRST. */
  async function start(user: User) {
    const server = serveDraft(RAW_FT_SAVED);
    server.details = added('FIRST');
    await toReviewOfFile(user);
    return server;
  }
  /** From the assets step, past crates and trucks. */
  async function toLast(user: User) {
    await next(user, 'Step 3 of 5 · Crates');
    await press(user, 'Skip this step');
    await heading('Step 4 of 5 · Trucks');
    await press(user, 'Skip this step');
    await heading(LAST);
  }
  async function backToAssets(user: User) {
    await back(user, 'Step 4 of 5 · Trucks');
    await back(user, 'Step 3 of 5 · Crates');
    await back(user, 'Step 2 of 5 · From-To assets');
  }

  it('asks for no check when the page has the one that will be imported', async () => {
    const user = userEvent.setup();
    await start(user);
    api.getMoveSetup.mockClear();
    await toLast(user);
    await waitFor(() => expect(create().disabled).toBe(false));
    expect(within(assets()).getByText('FIRST')).toBeTruthy();
    expect(api.getMoveSetup).toHaveBeenCalledTimes(1);
    expect(api.getMoveSetupCheck).not.toHaveBeenCalled();
    await user.click(create());
    await waitFor(() => expect(api.createMoveFromSetup).toHaveBeenCalledWith('d1'));
  });

  it('shows the check of an upload that was taken after the page had asked', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'upload';
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    await press(user, 'Check file');
    await screen.findByText(NETWORK_ERROR);                 // the draft still had the old one
    server.details = added('SECOND');
    server.start('Acme FT.xlsx', { ft_names: { Hostname: 'Hostname' } });
    await press(user, 'Back');
    await toLast(user);
    expect(await within(assets()).findByText('SECOND')).toBeTruthy();
    expect(within(assets()).queryByText('FIRST')).toBeNull();
    expect(create().disabled).toBe(false);
    // the assets step has it too, without the lines that were about the other one
    await backToAssets(user);
    expect(screen.getByText('SECOND')).toBeTruthy();
    expect(screen.queryByText(/^Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    expect(button('Next').disabled).toBe(false);
  });

  it('shows the check of a Check again without an answer, and its file keeps its lines', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'recheck';
    server.details = added('SECOND');
    await press(user, 'Check again');
    await screen.findByText(NETWORK_ERROR);
    await toLast(user);
    expect(await within(assets()).findByText('SECOND')).toBeTruthy();
    expect(create().disabled).toBe(false);
    await backToAssets(user);
    expect(screen.getByText('SECOND')).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Change matches').disabled).toBe(false);
  });

  it('says Skipped after a skip without an answer, and the check is gone from the page', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'skip';
    await press(user, 'Skip this step');
    await screen.findByText(NETWORK_ERROR);
    await toLast(user);
    await waitFor(() => expect(create().disabled).toBe(false));
    expect(within(assets()).getByText('Skipped')).toBeTruthy();
    expect(screen.queryByText('FIRST')).toBeNull();
    expect(api.getMoveSetupCheck).not.toHaveBeenCalled();
    await backToAssets(user);
    expect(screen.queryByText('Upload a different file')).toBeNull();
    expect(screen.queryByText('Acme FT.xlsx')).toBeNull();
    expect(button('Next').disabled).toBe(true);
  });

  it.each(['draft', 'check'])('has no Create while the %s is read or after that fails, and Try again reads it again', async (what) => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'recheck';
    server.details = added('SECOND');
    await press(user, 'Check again');
    await screen.findByText(NETWORK_ERROR);
    const [answer, again] = [later<never>(), later<never>()];
    const read = what === 'draft' ? api.getMoveSetup : api.getMoveSetupCheck;
    read.mockReturnValueOnce(answer.promise);
    await toLast(user);
    expect(screen.getByText(LOADING)).toBeTruthy();
    expect(within(assets()).queryByText('FIRST')).toBeNull();
    expect(create().disabled).toBe(true);
    expect(button('Back').disabled).toBe(false);
    await act(async () => { answer.reject(LOST); });
    expect(screen.getByText(LOAD_FAILED)).toBeTruthy();
    expect(screen.queryByText(LOADING)).toBeNull();
    expect(create().disabled).toBe(true);
    read.mockReturnValueOnce(again.promise);
    await press(user, 'Try again');
    expect(button('Try again').disabled).toBe(true);
    await act(async () => { again.reject(LOST); });         // and that fails too
    expect(button('Try again').disabled).toBe(false);
    expect(create().disabled).toBe(true);
    await press(user, 'Try again');
    expect(await within(assets()).findByText('SECOND')).toBeTruthy();
    expect(screen.queryByText(LOAD_FAILED)).toBeNull();
    expect(create().disabled).toBe(false);
  });

  it('can be left while it reads, and what it read then changes nothing', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    const answer = later<MoveSetupDraft>();
    api.getMoveSetup.mockReturnValueOnce(answer.promise);
    await toLast(user);
    await backToAssets(user);
    // an older draft: of another client, and without the file
    await act(async () => { answer.resolve({ ...server.stored(), payload: { ...server.stored().payload!, move: { client_id: 'c0' }, assets: null } }); });
    expect(screen.getByText('FIRST')).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  it('waits for a check that is not finished', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'recheck';
    server.details = added('SECOND');
    await press(user, 'Check again');
    await screen.findByText(NETWORK_ERROR);
    const finished = server.check!;
    server.check = { ...finished, status: 'running', results: null };
    await toLast(user);
    expect(await screen.findByText('Checking the file…')).toBeTruthy();
    expect(create().disabled).toBe(true);
    server.check = finished;
    expect(await within(assets()).findByText('SECOND', undefined, { timeout: 3000 })).toBeTruthy();
    expect(create().disabled).toBe(false);
    expect(screen.queryByText('Checking the file…')).toBeNull();
  });

  it('has Try again when that wait fails, or when the draft got yet another check', async () => {
    const user = userEvent.setup();
    const server = await start(user);
    server.loses = 'recheck';
    await press(user, 'Check again');
    await screen.findByText(NETWORK_ERROR);
    const finished = server.check!;
    server.check = { ...finished, status: 'running', results: null };
    await toLast(user);
    await screen.findByText('Checking the file…');
    api.getMoveSetupCheck.mockRejectedValueOnce(new ApiError(500, 'x'));
    await screen.findByText(LOAD_FAILED, undefined, { timeout: 3000 });
    expect(create().disabled).toBe(true);
    api.getMoveSetupCheck.mockResolvedValueOnce({ ...finished, id: 'check-9' });
    await press(user, 'Try again');                         // waits again, and gets that one
    await screen.findByText(LOAD_FAILED, undefined, { timeout: 3000 });
    expect(create().disabled).toBe(true);
    server.check = finished;
    await press(user, 'Try again');
    await waitFor(() => expect(create().disabled).toBe(false));
  });

  it('says so when the setup is gone', async () => {
    const user = userEvent.setup();
    await start(user);
    api.getMoveSetup.mockRejectedValue(new ApiError(404, 'draft_not_found'));
    await toLast(user);
    expect(await screen.findByText(
      'This move setup is gone. It may have expired after a day without changes. Start again.')).toBeTruthy();
    expect(create().disabled).toBe(true);
  });
});

// ── Every answer that carries a check ────────────────────────────────

describe('an answer with another check than the page has', () => {
  const row = (serial_number: string) => ({ row: 4, serial_number, status: 'created', message: 'x' }) as unknown as ImportRowDetail;
  const choice = () => screen.getByLabelText('Choice for sn1').querySelector('[aria-selected="true"]')?.textContent;
  const withChoice = (check: ImportJobOut, picked: ClientChoice) => ({
    ...check, options: { ...check.options, client_choices: { sn1: { choice: picked, from_client_id: 'c9' } } } }) as ImportJobOut;
  const orders = (when: string, answers: (() => void)[]) => (when === 'first' ? answers : [...answers].reverse());

  /** The page has check 1, whose row of another client has no choice yet. The draft has
   *  check 2, for the same file: Check again got no answer. */
  async function afterLostCheckAgain(user: User) {
    const server = serveDraft(RAW_FT_SAVED);
    server.details = [...FLAGGED, row('ONE')];
    await toReviewOfFile(user);
    server.details = [...FLAGGED, row('TWO')];
    server.loses = 'recheck';
    await press(user, 'Check again');
    await screen.findByText(NETWORK_ERROR);
    server.loses = null;
    expect(screen.getByText('ONE')).toBeTruthy();
    return server;
  }

  it.each(['first', 'last'])('counts the choices saved with it, when the answer to the ones before comes %s', async (when) => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    const [before, last] = [later<ImportJobOut>(), later<ImportJobOut>()];
    api.putMoveSetupChoices.mockReturnValueOnce(before.promise).mockReturnValueOnce(last.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await user.click(screen.getByRole('tab', { name: /^Continue/ }));
    server.check = withChoice(server.check!, 'continue');
    for (const answer of orders(when, [
      () => before.resolve(withChoice(server.check!, 'skip')), () => last.resolve(server.check!),
    ])) await act(async () => { answer(); });
    expect(screen.getByText('TWO')).toBeTruthy();
    expect(choice()).toMatch(/^Continue/);
    expect(button('Next').disabled).toBe(false);
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();        // the same file, checked again
    expect(button('Change matches').disabled).toBe(false);
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    expect(choice()).toMatch(/^Continue/);
    expect(button('Next').disabled).toBe(false);
  });

  it.each(['first', 'last'])('is dropped with a skip, when it comes %s', async (when) => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    const [saved, skipped] = [later<ImportJobOut>(), later<MoveSetupDraft>()];
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    api.patchMoveSetup.mockReturnValueOnce(skipped.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await press(user, 'Skip this step');
    for (const answer of orders(when, [
      () => saved.resolve(withChoice(server.check!, 'skip')),
      () => skipped.resolve({ ...server.stored(), payload: { ...server.stored().payload!, assets: null } }),
    ])) await act(async () => { answer(); });
    await heading('Step 3 of 5 · Crates');
    await back(user, 'Step 2 of 5 · From-To assets');
    expect(screen.queryByText('Upload a different file')).toBeNull();
    expect(button('Next').disabled).toBe(true);
  });

  it.each(['first', 'last'])('makes way for a new upload, when it comes %s', async (when) => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    const [saved, uploaded] = [later<ImportJobOut>(), later<ImportJobOut>()];
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    api.uploadMoveSetupAssets.mockReturnValueOnce(uploaded.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await back(user, 'Step 1 of 5 · The move');
    await next(user, 'Step 2 of 5 · From-To assets');
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    await press(user, 'Check file');
    const second = server.check!;
    for (const answer of orders(when, [
      () => saved.resolve(withChoice(second, 'skip')), () => uploaded.resolve({ ...checked(4), id: 'new', filename: 'new.xlsx' }),
    ])) await act(async () => { answer(); });
    await inReview();
    expect(screen.getByText('Review · new.xlsx')).toBeTruthy();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(screen.queryByText(NOT_SAVED)).toBeNull();
    expect(button('Next').disabled).toBe(false);
  });

  it.each(['first', 'last'])('makes way for Check again, when it comes %s', async (when) => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    const [saved, again] = [later<ImportJobOut>(), later<ImportJobOut>()];
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    api.recheckMoveSetupAssets.mockReturnValueOnce(again.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await press(user, 'Check again');
    const second = withChoice(server.check!, 'skip');
    server.details = [row('THREE')];
    const third = server.start(second.filename, server.check!.options);
    for (const answer of orders(when, [() => saved.resolve(second), () => again.resolve(third)])) await act(async () => { answer(); });
    expect(screen.getByText('THREE')).toBeTruthy();
    expect(screen.queryByText('TWO')).toBeNull();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  /** The page waits for check 1, and the draft gets check 2, from an upload that landed late. */
  async function waiting(user: User) {
    const server = serveDraft(RAW_FT_SAVED);
    await toAssets(user);
    await drop(user, sheetFile(RAW_FT));
    api.uploadMoveSetupAssets.mockImplementationOnce(async (_id: string, f: File) => {
      server.check = { ...server.start(f.name, {}), status: 'running', results: null };
      return server.check;
    });
    await press(user, 'Check file');
    await screen.findByText('Checking the file…');
    server.details = [row('TWO')];
    const finished = server.start('other.xlsx', {});
    server.check = { ...finished, status: 'running', results: null };
    return { server, finished };
  }

  it('is waited for, when it comes while the page waits for its own', async () => {
    const user = userEvent.setup();
    const { server, finished } = await waiting(user);
    await waitFor(() => expect(api.getMoveSetupCheck).toHaveBeenCalledTimes(1), { timeout: 3000 });
    expect(button('Next').disabled).toBe(true);
    server.check = finished;
    expect(await screen.findByText('TWO', undefined, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByText('Review · other.xlsx')).toBeTruthy();
    expect(screen.queryByText(/^Not saved/)).toBeNull();      // those were about the file of check 1
    expect(button('Next').disabled).toBe(false);
    const calls = api.getMoveSetupCheck.mock.calls.length;
    await settle(1700);
    expect(api.getMoveSetupCheck).toHaveBeenCalledTimes(calls);
  }, 10000);

  it.each(['first', 'last'])('from a poll is dropped with a skip, when it comes %s', async (when) => {
    const user = userEvent.setup();
    const { server, finished } = await waiting(user);
    const [polled, skipped] = [later<ImportJobOut>(), later<MoveSetupDraft>()];
    api.getMoveSetupCheck.mockReturnValueOnce(polled.promise);
    await waitFor(() => expect(api.getMoveSetupCheck).toHaveBeenCalled(), { timeout: 3000 });
    api.patchMoveSetup.mockReturnValueOnce(skipped.promise);
    await press(user, 'Skip this step');
    for (const answer of orders(when, [
      () => polled.resolve(finished),
      () => skipped.resolve({ ...server.stored(), payload: { ...server.stored().payload!, assets: null } }),
    ])) await act(async () => { answer(); });
    await heading('Step 3 of 5 · Crates');
    await back(user, 'Step 2 of 5 · From-To assets');
    expect(screen.queryByText('Upload a different file')).toBeNull();
    expect(button('Next').disabled).toBe(true);
  });

  it.each(['match', 'Upload'])('is shown, and an upload it is not for keeps its error, in the %s card', async (card) => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    server.loses = 'upload';
    if (card === 'match') {
      await press(user, 'Change matches');
      pick('DATA 1', 'Data 1');
    } else {
      await press(user, 'Upload a different file');
      await drop(user, sheetFile(RAW_FT, 'v2.xlsx'));
    }
    await press(user, 'Check file');                          // never arrives
    const error = await screen.findByText(NETWORK_ERROR);
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    if (card === 'match') {
      expect(error.closest('.imp-card')).toBe(matchCard());
      expect(comboOf('DATA 1').value).toBe('Data 1');
      await press(user, 'Back');
    } else {
      expect(screen.getByText('v2.xlsx')).toBeTruthy();       // there to send again
      await press(user, 'Keep the current file');
    }
    expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
    expect(screen.getByText('TWO')).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
  });

  it.each(['alone', 'first', 'last'])("from Check again never gets the lines of the file before (a choice's answer: %s)", async (when) => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    server.details = [...FLAGGED, row('ONE')];
    await toReviewOfFile(user);
    server.loses = 'upload';
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    await press(user, 'Check file');
    await screen.findByText(NETWORK_ERROR);                   // asked: not taken
    server.loses = null;
    server.land();
    await press(user, 'Back');
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();         // still check 1
    const [saved, again] = [later<ImportJobOut>(), later<ImportJobOut>()];
    if (when !== 'alone') {
      api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
      await user.click(screen.getByRole('tab', { name: 'Skip' }));
    }
    api.recheckMoveSetupAssets.mockReturnValueOnce(again.promise);
    await press(user, 'Check again');
    const second = server.check!;
    server.details = [row('THREE')];
    const third = server.start(second.filename, second.options);
    for (const answer of when === 'alone' ? [() => again.resolve(third)] : orders(when, [
      () => saved.resolve(withChoice(second, 'skip')), () => again.resolve(third),
    ])) await act(async () => { answer(); });
    expect(screen.getByText('THREE')).toBeTruthy();
    expect(screen.queryByText(/^Not saved/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Change matches' })).toBeNull();
    expect(button('Next').disabled).toBe(false);
    // the matches that upload saved are the ones for the next file
    await press(user, 'Upload a different file');
    await drop(user, sheetFile(RAW_FT, 'v3.xlsx'));
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
  });

  it('of the check the page has says nothing of an upload of the same file', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    server.details = FLAGGED;
    await toReviewOfFile(user);
    const first = server.check!;
    const saved = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await press(user, 'Change matches');
    server.loses = 'answer';
    server.offline = true;
    await press(user, 'Check file');                          // with the same matches
    await screen.findByText(UNKNOWN);
    await act(async () => { saved.resolve(withChoice(first, 'skip')); });
    expect(screen.getByText(UNKNOWN)).toBeTruthy();
    await press(user, 'Back');
    expect(button('Next').disabled).toBe(true);
  });

  it('that is not for an upload nothing is known of leaves that unknown', async () => {
    const user = userEvent.setup();
    const server = await afterLostCheckAgain(user);
    const saved = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    server.loses = 'upload';
    server.offline = true;
    await press(user, 'Check file');
    await screen.findByText(UNKNOWN);
    await act(async () => { saved.resolve(withChoice(server.check!, 'skip')); });
    expect(screen.getByText(UNKNOWN)).toBeTruthy();
    await press(user, 'Back');
    expect(screen.getByText(UNKNOWN)).toBeTruthy();
    expect(button('Next').disabled).toBe(true);
    server.offline = false;
    await press(user, 'Try again');
    expect(await screen.findByText(NETWORK_ERROR)).toBeTruthy();       // now it is known: not taken
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    await press(user, 'Keep the current file');
    expect(screen.getByText('TWO')).toBeTruthy();
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });

  it('from Check again keeps the lines of a file whose name the server has in another way', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    await toAssets(user);
    await drop(user, sheetFile(RAW_FT, 'Acme "FT".xlsx'));
    server.loses = 'answer';                                  // and it is recognized without one
    await press(user, 'Check file');
    await inReview();
    expect(screen.queryByText(NETWORK_ERROR)).toBeNull();
    await waitFor(() => expect(api.getMoveSetup).toHaveBeenCalledTimes(1));      // the matches it saved
    await press(user, 'Check again');
    await waitFor(() => expect(button('Check again').disabled).toBe(false));
    expect(api.recheckMoveSetupAssets).toHaveBeenCalledTimes(1);
    expect(screen.getByText(NOT_SAVED)).toBeTruthy();
    expect(button('Change matches').disabled).toBe(false);
    expect(api.getMoveSetup).toHaveBeenCalledTimes(1);        // and this saves none
  });

  it('tells what became of an upload nothing was known of', async () => {
    const user = userEvent.setup();
    const server = serveDraft(RAW_FT_SAVED);
    server.details = [...FLAGGED, row('ONE')];
    await toReviewOfFile(user);
    const saved = later<ImportJobOut>();
    api.putMoveSetupChoices.mockReturnValueOnce(saved.promise);
    await user.click(screen.getByRole('tab', { name: 'Skip' }));
    await press(user, 'Change matches');
    pick('DATA 1', 'Data 1');
    server.details = [...FLAGGED, row('TWO')];
    server.loses = 'answer';
    server.offline = true;
    await press(user, 'Check file');
    await screen.findByText(UNKNOWN);
    await press(user, 'Back');
    await act(async () => { saved.resolve(withChoice(server.check!, 'skip')); });
    expect(screen.queryByText(UNKNOWN)).toBeNull();
    expect(screen.getByText('TWO')).toBeTruthy();
    expect(screen.getByText('Not saved: iDRAC IP')).toBeTruthy();
    expect(button('Next').disabled).toBe(false);
  });
});
