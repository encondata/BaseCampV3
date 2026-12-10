/**
 * The web kiosk's scan type picker: which scan types it offers, and how a
 * pick is saved. Server first, like Kiosk Setup; never syncs (same move and
 * site).
 */

import {
  ApiError, submitKioskSetup, type SetupOptionScanType,
} from './api';
import { getIdentity } from './identity';
import { readKioskSetup, writeKioskSetup, type KioskSetupSelection } from './kioskSetup';

/** A web kiosk's Active scan type is never offered (Jimmy, 2026-11-17). */
const WEB_HIDDEN_SCAN_STATUS = 'active';

/** True when the label has RFID in it, in any case. */
export function hasRfid(t: { label: string }): boolean {
  return t.label.toLowerCase().includes('rfid');
}

/** The scan types a web kiosk offers: no Active, and none with RFID in the
 *  name (a web kiosk has no reader). Keeps the server's order. */
export function webScanTypes(types: SetupOptionScanType[]): SetupOptionScanType[] {
  return types.filter((t) => !hasRfid(t) && t.key !== WEB_HIDDEN_SCAN_STATUS);
}

/** How long a save may take before it gives up (a request that never answers
 *  must not lock the kiosk). */
export const SAVE_TIMEOUT_MS = 30_000;

/** Changes the kiosk's scan type on the server, then in the saved setup.
 *  Resolves to the written selection, or null when the saved setup was
 *  cleared while the request was out (it stays cleared). Rejects with an
 *  ApiError, leaving the saved setup unchanged: `no_setup` before posting,
 *  `storage_error` when the write is refused, else the server's error. */
export async function saveScanType(key: string): Promise<KioskSetupSelection | null> {
  const saved = readKioskSetup();
  if (!saved || !saved.initiativeId || !saved.siteId) throw new ApiError(0, 'no_setup');
  // Abort the request and race it against the timer: apiFetch may first await
  // a session refresh that takes no signal. A late answer is ignored.
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      ctrl.abort();
      reject(new ApiError(0, 'network'));
    }, SAVE_TIMEOUT_MS);
  });
  let r: Awaited<ReturnType<typeof submitKioskSetup>>;
  try {
    const call = submitKioskSetup({
      serial: getIdentity().serial,
      initiative_id: saved.initiativeId,
      site_id: saved.siteId,
      scan_status: key,
    }, { signal: ctrl.signal });
    call.catch(() => {}); // a late failure after the timeout is not unhandled
    r = await Promise.race([call, timeout]);
  } finally {
    clearTimeout(timer);
  }
  const now = readKioskSetup();
  if (!now) return null;
  const next: KioskSetupSelection = {
    ...now,
    initiativeId: r.initiative_id ?? now.initiativeId,
    initiativeName: r.initiative_name ?? now.initiativeName,
    siteId: r.site_id ?? now.siteId,
    siteName: r.site_name ?? now.siteName,
    siteRole: r.site_role ?? now.siteRole,
    scanStatus: r.scan_status ?? key,
    scanLabel: r.scan_status_label || r.scan_status || key,
  };
  if (!writeKioskSetup(next)) throw new ApiError(0, 'storage_error');
  return next;
}
