// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { getSetupOptions, submitKioskSetup } = vi.hoisted(() => ({
  getSetupOptions: vi.fn(),
  submitKioskSetup: vi.fn(),
}));

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>();
  return { ...actual, getSetupOptions, submitKioskSetup };
});

import { ApiError } from '../lib/api';
import { readKioskSetup, writeKioskSetup, type KioskSetupSelection } from '../lib/kioskSetup';
import { SAVE_TIMEOUT_MS } from '../lib/scanTypePicker';
import ScanTypeDialog from './ScanTypeDialog';

const SETUP: KioskSetupSelection = {
  initiativeId: 'init-1',
  initiativeName: 'Acme DC Move',
  siteId: 'site-1',
  siteName: 'Cage 12',
  siteRole: 'source',
  scanStatus: 'packed',
  scanLabel: 'Packed',
};

const OPTIONS = {
  initiatives: [],
  sites: [],
  scan_types: [
    { key: 'packed', label: 'Packed', color: '#2f9e44' },
    { key: 'staged', label: 'Staged', color: '#1971c2' },
    { key: 'active', label: 'Active', color: '#868e96' },
    { key: 'rfid_1', label: 'RFID 1 - Cage Exit', color: '#e8590c' },
  ],
};

const ANSWER = {
  device_id: 'dev-1',
  initiative_id: 'init-1',
  initiative_name: 'Acme DC Move',
  site_id: 'site-1',
  site_name: 'Cage 12',
  site_role: 'source',
  scan_status: 'staged',
  scan_status_label: 'Staged',
};

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const rows = () => Array.from(document.querySelectorAll<HTMLButtonElement>('.stp-row'));

beforeEach(() => {
  getSetupOptions.mockReset();
  submitKioskSetup.mockReset();
  getSetupOptions.mockResolvedValue(OPTIONS);
  writeKioskSetup(SETUP);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});

describe('ScanTypeDialog list', () => {
  it('shows Loading scan types… then the web list with a check on the current type', async () => {
    render(<ScanTypeDialog onClose={vi.fn()} />);
    expect(screen.getByText('Loading scan types…')).toBeTruthy();
    await screen.findByRole('button', { name: /Packed/ });
    expect(rows().map((r) => r.textContent)).toEqual(['Packed✓', 'Staged']);
    const packed = rows()[0];
    expect(packed.getAttribute('aria-current')).toBe('true');
    expect(packed.textContent).toContain('✓');
    expect(rows()[1].textContent).not.toContain('✓');
    expect(rows()[1].hasAttribute('aria-current')).toBe(false);
  });

  it('a failed load shows the error and Retry loads again', async () => {
    getSetupOptions.mockReset();
    getSetupOptions.mockRejectedValueOnce(new ApiError(0, 'network')).mockResolvedValueOnce(OPTIONS);
    render(<ScanTypeDialog onClose={vi.fn()} />);
    await screen.findByText("Couldn't load the scan types.");
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await screen.findByRole('button', { name: /Staged/ });
    expect(getSetupOptions).toHaveBeenCalledTimes(2);
  });
});

describe('ScanTypeDialog picking', () => {
  it('tapping the current type closes with no save', async () => {
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    await userEvent.click(await screen.findByRole('button', { name: /Packed/ }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(submitKioskSetup).not.toHaveBeenCalled();
  });

  it('picking another type saves it, shows Saving…, disables everything, then closes', async () => {
    const d = deferred<typeof ANSWER>();
    submitKioskSetup.mockReturnValue(d.promise);
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    await userEvent.click(await screen.findByRole('button', { name: /Staged/ }));
    expect(rows()[1].textContent).toContain('Saving…');
    expect(rows().every((r) => r.disabled)).toBe(true);
    expect((screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.mouseDown(document.querySelector('.modal-scrim')!);
    expect(onClose).not.toHaveBeenCalled();
    d.resolve(ANSWER);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(readKioskSetup()?.scanStatus).toBe('staged');
  });

  it('a failed save keeps the old type and shows the code', async () => {
    submitKioskSetup.mockRejectedValue(new ApiError(0, 'network'));
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    await userEvent.click(await screen.findByRole('button', { name: /Staged/ }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe("Couldn't change the scan type (network). Try again.");
    expect(rows().every((r) => !r.disabled)).toBe(true);
    expect((screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement).disabled).toBe(false);
    expect(onClose).not.toHaveBeenCalled();
    expect(readKioskSetup()?.scanStatus).toBe('packed');
  });
});

describe('ScanTypeDialog save timeout', () => {
  it('a save that never answers fails after the timeout and frees the dialog', async () => {
    submitKioskSetup.mockReturnValue(new Promise(() => {}));
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    const staged = await screen.findByRole('button', { name: /Staged/ });
    vi.useFakeTimers();
    try {
      fireEvent.click(staged);
      await vi.advanceTimersByTimeAsync(SAVE_TIMEOUT_MS);
    } finally {
      vi.useRealTimers();
    }
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe("Couldn't change the scan type (network). Try again.");
    expect(rows().every((r) => !r.disabled)).toBe(true);
    expect((screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement).disabled).toBe(false);
    expect(onClose).not.toHaveBeenCalled();
    expect(readKioskSetup()?.scanStatus).toBe('packed');
  });
});

describe('ScanTypeDialog closing', () => {
  it('Cancel, Escape and a scrim mousedown each close it', async () => {
    const closers: Array<() => void> = [
      () => { void userEvent.click(screen.getByRole('button', { name: 'Cancel' })); },
      () => { fireEvent.keyDown(document, { key: 'Escape' }); },
      () => { fireEvent.mouseDown(document.querySelector('.modal-scrim')!); },
    ];
    for (const close of closers) {
      const onClose = vi.fn();
      const { unmount } = render(<ScanTypeDialog onClose={onClose} />);
      await screen.findByRole('button', { name: /Staged/ });
      close();
      await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
      unmount();
    }
  });
});

describe('ScanTypeDialog review focus', () => {
  it("a scanner's keystrokes and Enter neither pick nor close", async () => {
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    await screen.findByRole('button', { name: /Staged/ });
    expect(document.activeElement).toBe(document.querySelector('[role="dialog"]'));
    await userEvent.keyboard('SN-4242{Enter}');
    expect(submitKioskSetup).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
  });

  it('two quick taps send one save', async () => {
    // rfid_1 current, so both Staged and Packed are real picks.
    writeKioskSetup({ ...SETUP, scanStatus: 'rfid_1', scanLabel: 'RFID 1 - Cage Exit' });
    const d = deferred<typeof ANSWER>();
    submitKioskSetup.mockReturnValue(d.promise);
    render(<ScanTypeDialog onClose={vi.fn()} />);
    await userEvent.click(await screen.findByRole('button', { name: /Staged/ }));
    await userEvent.click(screen.getByRole('button', { name: /Packed/ }));
    expect(submitKioskSetup).toHaveBeenCalledTimes(1);
    d.resolve(ANSWER);
    await waitFor(() => expect(readKioskSetup()?.scanStatus).toBe('staged'));
  });

  it('unmounting mid-save still writes the setup', async () => {
    const d = deferred<typeof ANSWER>();
    submitKioskSetup.mockReturnValue(d.promise);
    const onClose = vi.fn();
    const { unmount } = render(<ScanTypeDialog onClose={onClose} />);
    await userEvent.click(await screen.findByRole('button', { name: /Staged/ }));
    unmount();
    d.resolve(ANSWER);
    await waitFor(() => expect(readKioskSetup()?.scanStatus).toBe('staged'));
    expect(onClose).not.toHaveBeenCalled();
  });

  it('a current type outside the web list shows no check and picking still saves', async () => {
    writeKioskSetup({ ...SETUP, scanStatus: 'rfid_1', scanLabel: 'RFID 1 - Cage Exit' });
    submitKioskSetup.mockResolvedValue(ANSWER);
    const onClose = vi.fn();
    render(<ScanTypeDialog onClose={onClose} />);
    await screen.findByRole('button', { name: /Staged/ });
    expect(rows().some((r) => r.hasAttribute('aria-current'))).toBe(false);
    expect(document.body.textContent).not.toContain('✓');
    await userEvent.click(screen.getByRole('button', { name: /Staged/ }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(submitKioskSetup).toHaveBeenCalledWith(expect.objectContaining({ scan_status: 'staged' }), expect.anything());
  });
});
