/** Public portal status (no auth): read-only maintenance mode + broadcast
 *  banner. Fetched with plain fetch — the login page shows banners before
 *  anyone has a token. */
import { apiUrl } from './api';

export interface SystemStatus {
  read_only: boolean;
  read_only_message: string;
  workers_paused: boolean;
  banner: string | null;
  totp_trust_days: number;
  email_enabled: boolean;
  /** Whether the server can send push (an FCM account is set up). Absent from an older API. */
  push_enabled?: boolean;
  password_reset_ttl_minutes: number;
  password_min_length: number;
  /** Which optional apps this environment runs (SS_APPS). Absent from an older API. */
  apps?: { wiki: boolean; kiosk: boolean; learn: boolean; devices?: boolean };
}

export const DEFAULT_SYSTEM_STATUS: SystemStatus = {
  read_only: false, read_only_message: '', workers_paused: false, banner: null, totp_trust_days: 7,
  email_enabled: false, password_reset_ttl_minutes: 15, password_min_length: 8,
};

export type PortalApp = 'wiki' | 'kiosk' | 'learn' | 'devices';

/** Whether the environment runs Learning. Fails closed: only an explicit
 *  true is on, so Learning stays hidden until the status loads, and from an
 *  older API that doesn't report apps. */
export function learningOn(status: SystemStatus): boolean {
  return status.apps?.learn === true;
}

/** Whether an optional app runs. Only an explicit false is off: until the
 *  status loads (or from an older API) every app counts as on, so links
 *  never vanish and come back. Learning is the exception (learningOn). */
export function appOn(status: SystemStatus, app: PortalApp): boolean {
  if (app === 'learn') return learningOn(status);
  return status.apps?.[app] !== false;
}

export async function getSystemStatus(): Promise<SystemStatus> {
  const resp = await fetch(`${apiUrl()}/system/status`);
  if (!resp.ok) throw new Error(`system status ${resp.status}`);
  return resp.json();
}
