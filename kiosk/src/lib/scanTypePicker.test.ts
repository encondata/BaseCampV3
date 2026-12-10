// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { submitKioskSetup } = vi.hoisted(() => ({ submitKioskSetup: vi.fn() }));

vi.mock('./api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api')>();
  return { ...actual, submitKioskSetup };
});

import { ApiError, type KioskSetupResult } from './api';
import { getIdentity } from './identity';
import { clearKioskSetup, readKioskSetup, writeKioskSetup, type KioskSetupSelection } from './kioskSetup';
import { SAVE_TIMEOUT_MS, saveScanType, webScanTypes } from './scanTypePicker';

const SETUP: KioskSetupSelection = {
  initiativeId: 'init-1',
  initiativeName: 'Acme DC Move',
  siteId: 'site-1',
  siteName: 'Cage 12',
  siteRole: 'source',
  scanStatus: 'packed',
  scanLabel: 'Packed',
};

const ANSWER: KioskSetupResult = {
  device_id: 'dev-1',
  initiative_id: 'init-1',
  initiative_name: 'Acme DC Move',
  site_id: 'site-1',
  site_name: 'Cage 12',
  site_role: 'source',
  scan_status: 'staged',
  scan_status_label: 'Staged',
};

beforeEach(() => {
  submitKioskSetup.mockReset();
  writeKioskSetup(SETUP);
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('webScanTypes', () => {
  it('drops Active and every type with RFID in its label, keeping order', () => {
    const types = [
      { key: 'active', label: 'Active', color: '#111' },
      { key: 'packed', label: 'Packed', color: '#222' },
      { key: 'rfid_1', label: 'RFID 1 - Cage Exit', color: '#333' },
      { key: 'staged', label: 'Staged', color: '#444' },
      { key: 'x', label: 'Rfid lower', color: '#555' },
    ];
    expect(webScanTypes(types).map((t) => t.key)).toEqual(['packed', 'staged']);
  });
});

describe('saveScanType', () => {
  it('posts the saved move and site with the new key', async () => {
    submitKioskSetup.mockResolvedValue(ANSWER);
    await saveScanType('staged');
    expect(submitKioskSetup).toHaveBeenCalledTimes(1);
    expect(submitKioskSetup).toHaveBeenCalledWith({
      serial: getIdentity().serial,
      initiative_id: 'init-1',
      site_id: 'site-1',
      scan_status: 'staged',
    }, { signal: expect.any(AbortSignal) });
  });

  it("on success it writes the answer's move, site, role and scan type, keeping the rest", async () => {
    submitKioskSetup.mockResolvedValue({ ...ANSWER, site_name: 'Cage 12A' });
    const expected = { ...SETUP, siteName: 'Cage 12A', scanStatus: 'staged', scanLabel: 'Staged' };
    await expect(saveScanType('staged')).resolves.toEqual(expected);
    expect(readKioskSetup()).toEqual(expected);
  });

  it('a missing label falls back to the key', async () => {
    submitKioskSetup.mockResolvedValue({ ...ANSWER, scan_status_label: null });
    await saveScanType('staged');
    expect(readKioskSetup()?.scanLabel).toBe('staged');
  });

  it('on failure the old type stays and the ApiError rejects', async () => {
    submitKioskSetup.mockRejectedValue(new ApiError(422, 'bad_initiative'));
    await expect(saveScanType('staged')).rejects.toMatchObject({ code: 'bad_initiative' });
    expect(readKioskSetup()?.scanStatus).toBe('packed');
  });

  it('a setup cleared while saving stays cleared', async () => {
    submitKioskSetup.mockImplementation(async () => {
      clearKioskSetup();
      return ANSWER;
    });
    await expect(saveScanType('staged')).resolves.toBeNull();
    expect(readKioskSetup()).toBeNull();
  });

  it('a refused write rejects storage_error', async () => {
    submitKioskSetup.mockResolvedValue(ANSWER);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    await expect(saveScanType('staged')).rejects.toMatchObject({ code: 'storage_error' });
    expect(readKioskSetup()).toEqual(SETUP);
  });

  it('with no saved setup it rejects no_setup and posts nothing', async () => {
    clearKioskSetup();
    await expect(saveScanType('staged')).rejects.toMatchObject({ code: 'no_setup' });
    expect(submitKioskSetup).not.toHaveBeenCalled();
  });

  it('gives up after 30 s: rejects network, aborts the request, writes nothing', async () => {
    vi.useFakeTimers();
    try {
      submitKioskSetup.mockReturnValue(new Promise(() => {}));
      const p = saveScanType('staged');
      const assertion = expect(p).rejects.toMatchObject({ code: 'network' });
      await vi.advanceTimersByTimeAsync(SAVE_TIMEOUT_MS);
      await assertion;
      const signal = submitKioskSetup.mock.calls[0][1].signal as AbortSignal;
      expect(signal.aborted).toBe(true);
      expect(readKioskSetup()).toEqual(SETUP);
    } finally {
      vi.useRealTimers();
    }
  });
});
