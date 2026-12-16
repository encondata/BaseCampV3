// @vitest-environment jsdom
import { cleanup, fireEvent, render as rtlRender, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/** EdgePanel navigates to /login after a wipe, so it needs a router. */
const render = (ui: ReactElement) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>);

const status = {
  version: '1.2.3',
  cloud: { online: false, last_contact: '2026-10-01T12:00:00+00:00' },
  sync: { initiative_id: 'm-1', synced_at: '2026-10-01T11:00:00+00:00', last_error: null },
  outbox: { queued: 3, sending: 0, sent: 10, rejected: 1, failed: 2, needs_sign_in: 3 },
  waiting: [{ person_name: 'Jane Doe', count: 3 }],
  session: { offline: true }, identity: { serial: 's', name: 'n' },
};
const refresh = vi.fn(async () => {});
vi.mock('../lib/edgeStatus', () => ({ useEdgeStatus: () => ({ status, refresh }) }));
const api = vi.hoisted(() => ({
  edgeSyncNow: vi.fn(), edgeRetryFailed: vi.fn(), edgeWipe: vi.fn(),
}));
vi.mock('../lib/api', async (orig) => ({ ...(await orig<object>()), ...api }));
const auth = vi.hoisted(() => ({ isAdmin: false, logout: vi.fn(async () => {}) }));
vi.mock('../auth/KioskAuthContext', () => ({ useKioskAuth: () => auth }));
vi.mock('../lib/localDb', () => ({ clearDb: vi.fn(async () => {}) }));
vi.mock('../lib/sync', () => ({ resetSyncStatus: vi.fn() }));

import { dateTime } from '../lib/clock';
import EdgePanel from './EdgePanel';

beforeEach(() => {
  vi.clearAllMocks();
  // clearAllMocks keeps queued once-results; empty the api mocks so a test that
  // fails early cannot hand its leftovers to the next one. (Not auth or refresh.)
  Object.values(api).forEach((m) => m.mockReset());
  auth.isAdmin = false;
});
afterEach(cleanup);

describe('EdgePanel', () => {
  it('shows cloud, sync and queue state with the waiting list', () => {
    render(<EdgePanel />);
    expect(screen.getByText('1.2.3')).toBeTruthy();
    expect(screen.getByText('Offline')).toBeTruthy();
    expect(screen.getByText(/3 scans waiting for Jane Doe to sign in online/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Wipe this laptop' })).toBeNull();
    expect(screen.getByText(`Last contact ${dateTime(status.cloud.last_contact)}`)).toBeTruthy();
    expect(screen.getByText(new RegExp(`^Synced ${dateTime(status.sync.synced_at)}`))).toBeTruthy();
  });

  it('Sync now and Retry failed call the edge then refresh', async () => {
    api.edgeSyncNow.mockResolvedValue(status);
    api.edgeRetryFailed.mockResolvedValue({ requeued: 5 });
    render(<EdgePanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    // Both buttons disable while one action runs, so wait for the first to finish.
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Retry failed' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Retry failed' }));
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
    expect(api.edgeSyncNow).toHaveBeenCalledTimes(1);
    expect(api.edgeRetryFailed).toHaveBeenCalledTimes(1);
  });

  it('admin wipe asks for WIPE when uploads are pending', async () => {
    auth.isAdmin = true;
    const { ApiError } = await import('../lib/api');
    api.edgeWipe.mockRejectedValueOnce(new ApiError(409, 'outbox_not_empty', { code: 'outbox_not_empty', pending: 6 }))
      .mockResolvedValueOnce({ cleared_move_data: true });
    render(<EdgePanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Wipe this laptop' }));
    await screen.findByText(/6 queued items have not reached the portal/);
    const wipeAnyway = () => screen.getByRole('button', { name: 'Wipe anyway' }) as HTMLButtonElement;
    // the gate: disabled until exactly WIPE is typed
    expect(wipeAnyway().disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Type WIPE to confirm'), { target: { value: 'wipe' } });
    expect(wipeAnyway().disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Type WIPE to confirm'), { target: { value: 'WIPE' } });
    expect(wipeAnyway().disabled).toBe(false);
    fireEvent.click(wipeAnyway());
    await waitFor(() => expect(api.edgeWipe).toHaveBeenLastCalledWith('WIPE'));
    await waitFor(() => expect(auth.logout).toHaveBeenCalled());
  });

  it('the wipe confirm is a warning line, a label over its input, then the button, each across the form', async () => {
    auth.isAdmin = true;
    const { ApiError } = await import('../lib/api');
    api.edgeWipe.mockRejectedValueOnce(new ApiError(409, 'outbox_not_empty', { code: 'outbox_not_empty', pending: 6 }));
    render(<EdgePanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Wipe this laptop' }));
    const warning = await screen.findByRole('alert');
    // .pf-form is a two-column grid: each of its children spans both columns
    const form = warning.parentElement!;
    expect(form.classList.contains('pf-form')).toBe(true);
    expect(warning.classList.contains('full')).toBe(true);
    const cell = screen.getByLabelText('Type WIPE to confirm').parentElement!;
    expect(cell.tagName).toBe('DIV');
    expect(cell.classList.contains('full')).toBe(true);
    expect(Array.from(cell.children).map((el) => el.tagName)).toEqual(['LABEL', 'INPUT']);
    // the button sits in the portal's actions row, at its own width, not in a grid cell of its own
    const actions = screen.getByRole('button', { name: 'Wipe anyway' }).parentElement!;
    expect(actions.classList.contains('pf-form-actions')).toBe(true);
    expect(Array.from(form.children)).toEqual([warning, cell, actions]);
  });

  it('opening the wipe confirm scrolls its Wipe anyway button into view', async () => {
    auth.isAdmin = true;
    const { ApiError } = await import('../lib/api');
    api.edgeWipe.mockRejectedValueOnce(new ApiError(409, 'outbox_not_empty', { code: 'outbox_not_empty', pending: 6 }));
    // jsdom has no scrollIntoView; record which element asks to be shown
    const scrolled: Array<{ el: Element; arg: unknown }> = [];
    const proto = Element.prototype as unknown as { scrollIntoView?: (arg?: unknown) => void };
    const had = Object.prototype.hasOwnProperty.call(proto, 'scrollIntoView');
    const prev = proto.scrollIntoView;
    proto.scrollIntoView = function (this: Element, arg?: unknown) { scrolled.push({ el: this, arg }); };
    try {
      render(<EdgePanel />);
      fireEvent.click(screen.getByRole('button', { name: 'Wipe this laptop' }));
      const actions = (await screen.findByRole('button', { name: 'Wipe anyway' })).parentElement!;
      await waitFor(() => expect(scrolled.map((s) => s.el)).toEqual([actions]));
      // only as far as needed: the warning and field above it stay on screen
      expect(scrolled[0].arg).toEqual({ block: 'nearest' });
    } finally {
      if (had) proto.scrollIntoView = prev; else delete proto.scrollIntoView;
    }
  });
});
