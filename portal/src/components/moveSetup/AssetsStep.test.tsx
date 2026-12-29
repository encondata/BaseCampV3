// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useEffect, useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { ImportJobOut, MoveSetupDraft } from '../../lib/api';
import { FT_TEMPLATE, ourFile, rowsOf } from '../../test/rawFt';

vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ can: () => true }) }));
const api = vi.hoisted(() => ({
  uploadMoveSetupAssets: vi.fn(), recheckMoveSetupAssets: vi.fn(), getMoveSetupCheck: vi.fn(),
  getMoveSetup: vi.fn(), getMoveAssetTemplateColumns: vi.fn(),
}));
vi.mock('../../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api')>()), ...api,
}));
const { default: AssetsStep } = await import('./AssetsStep');
const { useAssetsFile } = await import('./useAssetsFile');

const DRAFT = { id: 'd1' } as MoveSetupDraft;
const job = (over: Partial<ImportJobOut>): ImportJobOut => ({
  id: 'c1', initiative_id: null, kind: 'move_assets', filename: 'ft.csv', options: {},
  phase: 'validate', status: 'queued', total_rows: 2, processed_rows: 0, created_count: 0,
  updated_count: 0, error_count: 0, results: null, error: null, created_at: '',
  started_at: null, finished_at: null, ...over,
});
const DONE = job({ status: 'completed', processed_rows: 2, results: { summary: {}, details: [
  { row: 2, serial_number: 'sn-1', status: 'created', message: 'Asset added to move' },
  { row: 3, serial_number: 'sn-2', status: 'created', message: 'Asset added to move' },
] } });

function Harness({ onNext = vi.fn(), onSkip = vi.fn(async () => {}), start = null, onTake }: {
  onNext?: () => void; onSkip?: () => Promise<void>;
  start?: ImportJobOut | null; onTake?: () => void;
}) {
  const [draft, setDraft] = useState<MoveSetupDraft | null>(DRAFT);
  const assetsFile = useAssetsFile(draft, setDraft, true);
  useEffect(() => { if (start) assetsFile.take(start); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <MemoryRouter>
      <AssetsStep draft={draft!} assetsFile={onTake ? { ...assetsFile, take: onTake } : assetsFile} onBack={vi.fn()}
                  onSkip={onSkip} onNext={onNext} />
    </MemoryRouter>
  );
}

/** Drop a file once the step takes one, read it, and send it to be checked. */
async function checkFile(user: ReturnType<typeof userEvent.setup>) {
  const input = document.querySelector('input[type=file]') as HTMLInputElement;
  await waitFor(() => expect(input.disabled).toBe(false));
  await user.upload(input, ourFile());
  const button = screen.getByRole('button', { name: 'Check file' }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  await user.click(button);
}

beforeEach(() => {
  vi.clearAllMocks(); vi.useRealTimers();
  api.getMoveAssetTemplateColumns.mockResolvedValue(FT_TEMPLATE);
  api.getMoveSetup.mockResolvedValue(DRAFT);
});
afterEach(cleanup);

it('uploads, polls the check every 1.5 s, and unlocks Next once it completes', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  api.uploadMoveSetupAssets.mockResolvedValue(job({ status: 'queued' }));
  api.getMoveSetupCheck.mockResolvedValueOnce(job({ status: 'running', processed_rows: 1 }))
    .mockResolvedValueOnce(DONE);
  const onNext = vi.fn();
  render(<Harness onNext={onNext} />);
  const next = () => screen.getByRole('button', { name: 'Next' }) as HTMLButtonElement;
  expect(next().disabled).toBe(true);
  expect(screen.getByText('Upload a From-To file, or skip this step.')).toBeTruthy();

  await checkFile(user);
  await waitFor(() => expect(api.uploadMoveSetupAssets).toHaveBeenCalledWith(
    'd1', expect.any(File), expect.objectContaining({ makeModelMode: 'fuzzy', generateSerials: true })));
  expect(await rowsOf(api.uploadMoveSetupAssets.mock.calls[0][1])).toEqual([['Serial Number', 'Asset Name'], ['SN1', 'web-01']]);
  expect(await screen.findByText('Checking the file…')).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(await screen.findByText('1 of 2 rows')).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(await screen.findByText('2 rows will be imported when the move is created')).toBeTruthy();
  expect(api.getMoveSetupCheck).toHaveBeenCalledTimes(2);
  await user.click(next());
  expect(onNext).toHaveBeenCalled();
});

it.each([
  [2, 40, '2 rows will be imported when the move is created, 40 unchanged'],
  [1, 1, '1 row will be imported when the move is created, 1 unchanged'],
  [0, 40, 'No changes in 40 rows'],
  [0, 0, 'Nothing in this file will be imported'],
])('names unchanged rows after the ones to import (%i and %i)', async (created, unchanged, text) => {
  const rows = [...Array<'created'>(created).fill('created'), ...Array<'unchanged'>(unchanged).fill('unchanged')];
  render(<Harness start={job({ status: 'completed', results: { summary: {}, details: rows.map((status, i) => (
    { row: i + 2, serial_number: `sn-${i}`, status, message: status })) } })} />);
  expect(document.querySelector('.imp-report-headline')?.textContent).toBe(text);
  expect((screen.getByRole('button', { name: 'Next' }) as HTMLButtonElement).disabled).toBe(false);
});

it('Check again queues a new check over the same file', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValue(DONE);
  api.recheckMoveSetupAssets.mockResolvedValue(job({ id: 'c2', status: 'queued' }));
  api.getMoveSetupCheck.mockResolvedValue(job({ id: 'c2', status: 'running' }));
  render(<Harness />);
  await checkFile(user);
  await user.click(await screen.findByRole('button', { name: 'Check again' }));
  expect(api.recheckMoveSetupAssets).toHaveBeenCalledWith('d1');
  expect(await screen.findByText('Checking the file…')).toBeTruthy();
});

it('says that an interrupted check imported nothing', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValue(job({ status: 'failed', error: 'interrupted' }));
  render(<Harness />);
  await checkFile(user);
  await screen.findByText('The check did not finish');
  expect(screen.getByText('The check stopped partway and was not restarted. Nothing was imported. '
    + 'Upload the file again.', { exact: false })).toBeTruthy();
});

it('Skip this step hands off to the page', async () => {
  const user = userEvent.setup();
  const onSkip = vi.fn(async () => {});
  render(<Harness onSkip={onSkip} />);
  await user.click(screen.getByRole('button', { name: 'Skip this step' }));
  expect(onSkip).toHaveBeenCalled();
});

it('keeps the pagination Next and the footer Next distinct past 500 rows', async () => {
  const user = userEvent.setup();
  const details = Array.from({ length: 501 }, (_, i) => ({
    row: i + 2, serial_number: `sn-${i}`, status: 'created' as const,
    message: 'Asset added to move',
  }));
  const big = job({
    status: 'completed', processed_rows: 501, total_rows: 501,
    results: { summary: {}, details },
  });
  api.uploadMoveSetupAssets.mockResolvedValue(big);
  render(<Harness />);
  await checkFile(user);
  await screen.findByText('501 rows will be imported when the move is created');
  expect(screen.getAllByRole('button', { name: 'Next' })).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'Next page' })).toBeTruthy();
});

it('shows the upload hint while replacing the file', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValue(DONE);
  render(<Harness />);
  await checkFile(user);
  await screen.findByText('2 rows will be imported when the move is created');
  await user.click(screen.getByRole('button', { name: 'Upload a different file' }));
  expect(screen.getByText('Upload a From-To file, or skip this step.')).toBeTruthy();
});

it('stops polling on unmount and drops a response that lands after it', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let resolve!: (j: ImportJobOut) => void;
  api.getMoveSetupCheck.mockReturnValue(new Promise<ImportJobOut>((r) => { resolve = r; }));
  const onTake = vi.fn();
  const { unmount } = render(<Harness start={job({ status: 'running' })} onTake={onTake} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(api.getMoveSetupCheck).toHaveBeenCalledWith('d1');
  unmount();
  await act(async () => { resolve(DONE); await vi.advanceTimersByTimeAsync(6000); });
  expect(onTake).not.toHaveBeenCalled();
  expect(api.getMoveSetupCheck).toHaveBeenCalledTimes(1);
});

it('offers no report download: the .xlsx report belongs to the move import page', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValue(DONE);
  render(<Harness />);
  await checkFile(user);
  await screen.findByText('2 rows will be imported when the move is created');
  expect(screen.queryByRole('button', { name: 'Download report (.xlsx)' })).toBeNull();
});

const SERIAL_COPY = 'Rows with a blank serial number get one generated (gnrtd-xxxxxx), unique across every asset.';

it('Generate serial numbers is on by default, with the gnrtd copy, and the check sends it', async () => {
  const user = userEvent.setup();
  api.uploadMoveSetupAssets.mockResolvedValue(DONE);
  render(<Harness />);
  const box = screen.getByRole('checkbox', { name: /Generate serial numbers/ }) as HTMLInputElement;
  expect(box.checked).toBe(true);
  expect(screen.getByText(SERIAL_COPY)).toBeTruthy();
  await checkFile(user);
  await waitFor(() => expect(api.uploadMoveSetupAssets).toHaveBeenCalledWith(
    'd1', expect.any(File), expect.objectContaining({ makeModelMode: 'fuzzy', generateSerials: true })));
});
