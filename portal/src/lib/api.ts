/**
 * API client with the session behavior committed to in the design:
 *
 * - The refresh token lives in an httpOnly cookie scoped to /auth; the
 *   access token lives only in memory here (never in storage — XSS-safe).
 * - Access-token expiry is a NON-EVENT: any 401 triggers exactly one
 *   silent refresh (single-flight, concurrent calls share it) and the
 *   original request retries.
 * - No timer-based refresh (browsers throttle timers in background tabs —
 *   the classic "kicked to login after minimizing" bug). Instead we
 *   refresh on demand and proactively on tab re-focus (visibilitychange).
 * - Only when the 24h absolute session genuinely ends do we notify the
 *   app, which redirects to login gracefully, preserving location.
 */

import type { BulkDiff } from '../components/bulk/BulkApplySummary';
import type { TagKey } from '../labels/tagTypes';
import type { Action, PermMap, ScopeInfo } from './access';
import type { Flow } from './matchingRules';
import type { Day } from './notifications';
import type { OrgItem } from './orgs';
import { trucksFeedQuery, trucksListQuery, trucksMapQuery } from './shipments';
import { siblingOrigin } from './siblingOrigin';
import type { PagedFetchParams, PagedResponse } from './usePagedList';
import type { Visibility } from './visibility';
import type { WorkerItem } from './workers';

// Default: same host the portal was loaded from, port 8000 — so LAN devices
// (phone/laptop hitting the dev box's IP) reach the API without extra config.
// Read per-request, never at import: module scope runs in test/SSR contexts
// where `window` does not exist, and reading it there breaks every importer.
export function apiUrl(): string {
  return (
    (import.meta.env.VITE_API_URL as string | undefined) ??
    // portal.dev.serversherpa.com → https://api.dev.serversherpa.com, so one
    // build serves any of the subdomain stacks; localhost and LAN IPs fall
    // through to the port below. See lib/siblingOrigin.ts.
    siblingOrigin('api', window.location) ??
    `http://${window.location.hostname}:8000`
  );
}

export interface PersonOut {
  id: string;
  first_name: string;
  last_name: string;
  preferred_name: string | null;
  display_name: string;
  email: string | null;
  job_title: string | null;
  avatar_key: string | null;
  avatar_url: string | null;   // presigned, short-lived
}

export type NotificationSound = 'none' | 'chime' | 'ping' | 'pop' | 'bell';

/** Mirrors notifications/kinds.py CATEGORIES. */
export type NotificationCategory =
  'approvals' | 'reports' | 'wiki' | 'learning' | 'initiatives' | 'assets' | 'plans' | 'trucks'
  | 'devices' | 'status_rules' | 'bulk_actions' | 'security';

/** What the person has chosen about notifications, on their account: the
 *  in-app sound, their own switch values (only those; a category or a value
 *  left out follows the company default) and when email may reach them. */
export interface NotifPrefs {
  sound: NotificationSound; // in-app sound for new inbox items
  switches: NotifSwitches;
  schedule: NotifSchedule;
}

export type NamedAccent = 'amber' | 'aqua' | 'blue' | 'violet' | 'pink' | 'green';

export interface UiPreferences {
  accent: string; // NamedAccent or a custom '#rrggbb'
  theme: 'light' | 'dark';
  density: 'comfortable' | 'compact';
  list_size: 'small' | 'default' | 'large' | 'xlarge';
  motion: boolean;
  nav_mode: 'expanded' | 'rail' | 'hidden';
  nav_bg: string; // 'default' or a custom '#rrggbb'
  nav_size: 'small' | 'default' | 'large' | 'xlarge';
  list_view: 'expanded' | 'collapsed' | 'last'; // how collapsible lists start on open
  notif: NotifPrefs;
  // Per-page list UI state (visible columns, sort, column filters), keyed by
  // page key — free-form on the wire; lib/columnMenu.tsx owns the shape it
  // reads/writes here and sanitizes on hydrate, so this stays loosely typed.
  list_prefs: Record<string, unknown>;
}

export interface PersonDetail {
  id: string;
  first_name: string;
  last_name: string;
  preferred_name: string | null;
  display_name: string;
  email: string | null;
  phone: string | null;
  job_title: string | null;
  address_line1: string | null;
  address_line2: string | null;
  city: string | null;
  region: string | null;
  postal_code: string | null;
  country: string;
  badge_uid: string;
  created_at: string;
  avatar_key: string | null;
  avatar_url: string | null;
  password_updated_at: string | null;
}

export interface MyActivityItem {
  id: string;
  at: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  ip: string | null;
  by_me: boolean;
  actor_name: string | null;
  changes: Record<string, unknown>;
  entity_name: string | null;
  entity_summary: Record<string, string>;
}

export interface AttachmentOut {
  id: string;
  entity_type: string;
  entity_id: string;
  kind: string;
  storage_key: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  created_at: string;
  url: string | null;
  visibility: Visibility;
}

export type ProfileUpdate = Partial<Omit<PersonDetail, 'id' | 'display_name' | 'badge_uid' | 'created_at'>>;

export interface SessionInfo {
  family_id: string;
  started_at: string;
  last_active_at: string;
  expires_at: string;
  ip_address: string | null;
  user_agent: string | null;
  current: boolean;
}

/** One remembered browser (skips the two-factor code until it expires).
 *  `current` is only present on the self-service list. */
export interface TrustedBrowser {
  id: string;
  user_agent: string | null;
  created_at: string;
  last_used_at: string | null;
  expires_at: string;
  current?: boolean;
}

export interface TrustedBrowsers {
  trust_days: number;
  browsers: TrustedBrowser[];
}

export interface TotpStatus {
  enrolled: boolean;
  enrolled_at: string | null;
  required: boolean;                 // by user flag, group, role or site policy
  backup_codes_remaining: number;
}

export interface SessionData {
  status: 'ok';
  access_token: string;
  expires_in: number;
  session_expires_at: string;
  person: PersonOut;
  roles: string[];
  must_change_password: boolean;
  must_change_reason: 'temporary' | 'expired' | null;
  password_expires_at: string | null;
  preferences: UiPreferences;
  perms: PermMap;
  max_rank: number;
  scope: ScopeInfo;
  password_min_length: number;
  totp: TotpStatus;
  /** Set when the session came from a move password: the move it is locked to. */
  kiosk_move: { initiative_id: string; name: string } | null;
}

/** Password accepted; a code (or enrollment) is owed. No session exists yet. */
export interface TotpChallenge {
  status: 'totp_verify' | 'totp_enroll';
  challenge_token: string;
  backup_codes_remaining: number | null;
}

export type LoginResult = SessionData | TotpChallenge;

export function isTotpChallenge(result: LoginResult): result is TotpChallenge {
  return result.status !== 'ok';
}

export const READ_ONLY_MESSAGE =
  "The portal is in read-only maintenance mode — changes are disabled until it's lifted.";

export class ApiError extends Error {
  // `detail` is the raw FastAPI error-detail object (e.g. { code, conflicts }
  // for the container-membership 409) — callers that need more than `code`
  // narrow it themselves, same as ContainerEditModal's mapError does.
  constructor(public status: number, public code: string, public detail?: unknown,
              message?: string) {
    super(message ?? code);
  }
}

export async function errorFrom(resp: Response): Promise<ApiError> {
  let code = 'unknown_error';
  let detail: unknown;
  try {
    const body = await resp.json();
    detail = body?.detail;
    code = body?.detail?.code ?? code;
  } catch {
    /* non-JSON error body */
  }
  if (code === 'read_only_mode') {
    // the banner is the primary signal — make sure it appears at once
    refreshSystemStatus();
    return new ApiError(resp.status, code, detail, READ_ONLY_MESSAGE);
  }
  return new ApiError(resp.status, code, detail);
}

// ── in-memory session state ─────────────────────────────────────────

let accessToken: string | null = null;
let accessTokenExpiresAt = 0; // epoch ms
let sessionExpiresAt: string | null = null;

const sessionEndedListeners = new Set<() => void>();

export function onSessionEnded(listener: () => void): () => void {
  sessionEndedListeners.add(listener);
  return () => sessionEndedListeners.delete(listener);
}

// ── public system status refresh bus (banners) ──────────────────────
const statusRefreshListeners = new Set<() => void>();

export function onSystemStatusRefresh(listener: () => void): () => void {
  statusRefreshListeners.add(listener);
  return () => statusRefreshListeners.delete(listener);
}

export function refreshSystemStatus(): void {
  statusRefreshListeners.forEach((fn) => fn());
}

function notifySessionEnded(): void {
  clearLocalSession();
  sessionEndedListeners.forEach((fn) => fn());
}

function storeSession(data: SessionData): void {
  accessToken = data.access_token;
  accessTokenExpiresAt = Date.now() + data.expires_in * 1000;
  sessionExpiresAt = data.session_expires_at;
}

const sessionClearedHooks = new Set<() => void>();

/** Register clean-up that must run whenever the local session is
 *  cleared (sign-out is a soft reset, so module state such as caches
 *  would otherwise outlive the user). Modules register at init, which
 *  keeps api.ts free of imports back into them. */
export function onLocalSessionCleared(fn: () => void): void {
  sessionClearedHooks.add(fn);
}

export function clearLocalSession(): void {
  accessToken = null;
  accessTokenExpiresAt = 0;
  sessionExpiresAt = null;
  sessionClearedHooks.forEach((fn) => fn());
}

export function getSessionExpiresAt(): string | null {
  return sessionExpiresAt;
}

function tokenIsStale(): boolean {
  // refresh a little early so in-flight requests never carry a dying token
  return !accessToken || Date.now() > accessTokenExpiresAt - 30_000;
}

// ── refresh (single-flight) ─────────────────────────────────────────

let refreshInFlight: Promise<SessionData | null> | null = null;

export function refreshSession(): Promise<SessionData | null> {
  refreshInFlight ??= (async () => {
    try {
      const resp = await fetch(`${apiUrl()}/auth/refresh?client=portal`, {
        method: 'POST',
        credentials: 'include', // sends the httpOnly refresh cookie
      });
      if (!resp.ok) {
        clearLocalSession();
        return null;
      }
      const data: SessionData = await resp.json();
      storeSession(data);
      return data;
    } catch {
      // network hiccup: keep local state, caller's request will surface it
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

/** Re-focus of an idle/minimized tab: refresh BEFORE data requests fire. */
export function installVisibilityRefresh(): () => void {
  const handler = () => {
    if (document.visibilityState === 'visible' && sessionExpiresAt && tokenIsStale()) {
      void refreshSession();
    }
  };
  document.addEventListener('visibilitychange', handler);
  return () => document.removeEventListener('visibilitychange', handler);
}

/** The current access token for a sibling service (the Devices app), refreshed
 *  first when stale through the same single-flight refresh as apiFetch.
 *  null when signed out. */
export async function accessTokenForService(): Promise<string | null> {
  if (tokenIsStale()) {
    await refreshSession();
  }
  return accessToken;
}

// ── authenticated fetch ─────────────────────────────────────────────

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  if (tokenIsStale()) {
    await refreshSession();
  }

  const doFetch = () =>
    fetch(`${apiUrl()}${path}`, {
      ...init,
      headers: {
        ...(init.headers ?? {}),
        ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
      },
    });

  let resp = await doFetch();
  if (resp.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      resp = await doFetch();
    }
    if (!refreshed || resp.status === 401) {
      notifySessionEnded();
    }
  } else if (resp.status === 403 && (await isKioskSession403(resp))) {
    // A kiosk-scoped session reached a portal call (e.g. a stale shared
    // cookie): it can never work here, so sign in again instead of looping.
    notifySessionEnded();
  }
  return resp;
}

/** True for the API's `kiosk_session` refusal. Reads a clone, so the caller
 *  can still read the body. */
async function isKioskSession403(resp: Response): Promise<boolean> {
  try {
    const body = await resp.clone().json();
    return body?.detail?.code === 'kiosk_session';
  } catch {
    return false;
  }
}

// ── auth endpoints ──────────────────────────────────────────────────

export async function loginRequest(email: string, password: string): Promise<LoginResult> {
  const resp = await fetch(`${apiUrl()}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include', // receive the refresh cookie (and send ss_trust)
    body: JSON.stringify({ email, password }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  const data: LoginResult = await resp.json();
  if (!isTotpChallenge(data)) storeSession(data);
  return data;
}

export async function savePreferencesRequest(prefs: UiPreferences): Promise<void> {
  const resp = await apiFetch('/auth/me/preferences', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(prefs),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

// ── two-factor ──────────────────────────────────────────────────────

/** 2FA endpoints run either on a challenge token (mid-login, no session)
 *  or on the signed-in session (My Profile). Plain fetch when a token is
 *  given — apiFetch would try to refresh a session that does not exist. */
async function totpFetch(path: string, body: unknown, token?: string): Promise<Response> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) {
    headers['X-Totp-Challenge'] = token;
    return fetch(`${apiUrl()}${path}`, {
      method: 'POST', headers, credentials: 'include', body: JSON.stringify(body ?? {}),
    });
  }
  return apiFetch(path, { method: 'POST', headers, credentials: 'include', body: JSON.stringify(body ?? {}) });
}

export async function totpVerify(token: string, code: string, remember: boolean): Promise<SessionData> {
  const resp = await totpFetch('/auth/totp/verify', { code, remember }, token);
  if (!resp.ok) throw await errorFrom(resp);
  const data: SessionData = await resp.json();
  storeSession(data);
  return data;
}

export async function totpEnrollStart(token?: string): Promise<{ secret: string; otpauth_uri: string }> {
  const resp = await totpFetch('/auth/totp/enroll/start', {}, token);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function totpEnrollConfirm(
  code: string, opts: { token?: string; remember?: boolean } = {},
): Promise<{ backup_codes: string[]; session: SessionData | null }> {
  const resp = await totpFetch('/auth/totp/enroll/confirm', { code, remember: opts.remember ?? false }, opts.token);
  if (!resp.ok) throw await errorFrom(resp);
  const data: { backup_codes: string[]; session: SessionData | null } = await resp.json();
  if (data.session) storeSession(data.session);
  return data;
}

export async function totpRegenerateBackupCodes(code: string): Promise<{ backup_codes: string[] }> {
  const resp = await totpFetch('/auth/totp/backup-codes/regenerate', { code });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function adminResetTotp(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/totp/reset`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function adminSetTotpRequired(personId: string, required: boolean): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/totp-required`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ required }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function patchAccessGroup(groupId: string, body: { totp_required: boolean }): Promise<void> {
  const resp = await apiFetch(`/access/groups/${groupId}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function patchRole(name: string, body: { totp_required: boolean }): Promise<void> {
  const resp = await apiFetch(`/access/roles/${encodeURIComponent(name)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Global attachment upload — avatars, asset photos, documents, plus the
 *  Site & Move Survey report's `survey_template` (report-definition-only
 *  xlsx — the template a run fills; NOT on partners) and `report_asset`
 *  (also report-definition-only, docx/pdf, e.g. the Transportation
 *  Standards document). FormData: the browser sets the multipart boundary
 *  itself. */
export async function uploadAttachmentRequest(opts: {
  entityType: 'person' | 'client' | 'partner' | 'asset' | 'report_definition';
  entityId: string;
  kind: 'avatar' | 'photo' | 'document' | 'survey_template' | 'report_asset';
  file: File;
  /** Who can read the file (Notes & files); omitted = the API default, Everyone. */
  visibility?: Visibility;
}): Promise<AttachmentOut> {
  const form = new FormData();
  form.set('entity_type', opts.entityType);
  form.set('entity_id', opts.entityId);
  form.set('kind', opts.kind);
  form.set('file', opts.file);
  if (opts.visibility) form.set('visibility', opts.visibility);
  const resp = await apiFetch('/attachments', { method: 'POST', body: form });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getProfileRequest(): Promise<PersonDetail> {
  const resp = await apiFetch('/auth/me/profile');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getMyActivityRequest(): Promise<MyActivityItem[]> {
  const resp = await apiFetch('/auth/me/activity');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── audit log (admin viewer) ────────────────────────────────────────

export interface AuditLogItem {
  id: string;
  at: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  ip: string | null;
  actor_id: string | null;
  actor_name: string | null;
  changes: Record<string, unknown>;
  entity_name: string | null;
  entity_summary: Record<string, string>;
}

export interface AuditQuery {
  entity_type?: string;
  action?: string;
  actor_id?: string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export async function listAuditLog(query: AuditQuery): Promise<AuditLogItem[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const resp = await apiFetch(`/audit?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getAuditFacets(): Promise<{
  entity_types: string[]; actions: string[];
}> {
  const resp = await apiFetch('/audit/facets');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateProfileRequest(patch: ProfileUpdate): Promise<PersonDetail> {
  const resp = await apiFetch('/auth/me/profile', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getSessionsRequest(): Promise<SessionInfo[]> {
  const resp = await apiFetch('/auth/me/sessions');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function revokeSessionRequest(familyId: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/sessions/${familyId}`, { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

export async function listMyTrustedBrowsers(): Promise<TrustedBrowsers> {
  // credentials: 'include' — ss_trust is a cross-origin cookie: without it the
  // browser never sends it (no `current` flag) and ignores the clearing Set-Cookie.
  const resp = await apiFetch('/auth/me/trusted-browsers', { credentials: 'include' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A browser that is already gone (404) counts as forgotten. */
export async function forgetMyTrustedBrowser(id: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/trusted-browsers/${id}`, {
    method: 'DELETE', credentials: 'include',
  });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

export async function forgetAllMyTrustedBrowsers(): Promise<void> {
  const resp = await apiFetch('/auth/me/trusted-browsers', {
    method: 'DELETE', credentials: 'include',
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function changePasswordRequest(
  currentPassword: string, newPassword: string,
): Promise<void> {
  const resp = await apiFetch('/auth/me/password', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── self-service password reset (public, no token) ────────────── */

async function postPublic(path: string, body: unknown): Promise<Response> {
  const resp = await fetch(`${apiUrl()}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp;
}

/** Same answer whether or not the account exists. */
export async function requestPasswordReset(email: string): Promise<void> {
  await postPublic('/auth/password-reset/request', { email });
}

export interface PasswordResetCheck {
  valid: boolean;
  /** The link's account has never had a password (an invite). */
  first_password: boolean;
}

export async function checkPasswordResetToken(token: string): Promise<PasswordResetCheck> {
  const resp = await postPublic('/auth/password-reset/check', { token });
  const body = (await resp.json()) as Partial<PasswordResetCheck>;
  return { valid: !!body.valid, first_password: !!body.first_password };
}

export async function confirmPasswordReset(token: string, newPassword: string): Promise<void> {
  await postPublic('/auth/password-reset/confirm', { token, new_password: newPassword });
}

/* ── admin account actions (Users page) ────────────────────────── */

export async function adminResetPasswordRequest(
  personId: string, tempPassword: string, mustChange: boolean,
): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/reset-password`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ temp_password: tempPassword, must_change_password: mustChange }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Create a login account for an EXISTING person (no-account external
 *  contacts promoted to portal users). With `invite`, the server ignores
 *  `temp_password` and emails a one-time set-password link instead. */
export async function adminCreateAccountRequest(
  personId: string,
  body: {
    login_email: string; temp_password: string | null; must_change_password: boolean;
    invite?: boolean;
  },
): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/account`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Email a fresh invite link to an account that has never had a password
 *  (the new link retires the old one). */
export async function adminResendInviteRequest(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/invite`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Email the person the self-service reset link; their password and
 *  sessions stay as they are until they use it. */
export async function adminSendResetLinkRequest(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/reset-link`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function adminAccountStateRequest(
  personId: string, action: 'disable' | 'enable' | 'unlock',
): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/${action}`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Someone quit: drop their login and every portal access, keep the person. */
export async function adminDemoteRequest(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/demote`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function adminSetRolesRequest(
  personId: string, roles: string[],
): Promise<string[]> {
  const resp = await apiFetch(`/users/${personId}/roles`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ roles }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function adminUpdateProfileRequest(
  personId: string, patch: ProfileUpdate,
): Promise<PersonDetail> {
  const resp = await apiFetch(`/users/${personId}/profile`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── user detail page (GET /users/{id}) ────────────────────────── */

export interface PersonRef { id: string; display_name: string }
export interface OrgRefOut { kind: 'client' | 'partner'; id: string; name: string }

export interface UserDetailPerson extends PersonDetail {
  source: string;
  source_ref: string | null;
  archived_at: string | null;
}

export interface UserDetailAccount {
  login_email: string | null;
  status: string;                 // active | invited | locked | disabled
  must_change_password: boolean;
  last_login_at: string | null;
  created_at: string;
  password_updated_at: string | null;
  totp_enrolled: boolean;
  totp_enrolled_at: string | null;
  totp_required: boolean;
  totp_effective_required: boolean;
  /** The site's two-factor master switch; "Require 2FA" has no effect while off. */
  two_factor_enabled: boolean;
}

export interface UserRoleGrant {
  role: string; label: string; rank: number; scope_anchor: string;
  org: OrgRefOut | null; granted_by: PersonRef | null; granted_at: string;
  /** client grants, global callers only; [] otherwise */
  group_ids?: string[];
}

export interface UserWorkerCard {
  trade: string | null; level: string | null; level_title: string | null;
  level_color: string | null; partner: { id: string; name: string } | null;
  status: string; status_label: string; status_color: string;
}

export interface UserNotificationGroup {
  id: string; name: string; added_at: string;
}

export interface UserAccessGroupRow {
  id: string; name: string; description: string; gate_count: number;
  gated_pages: string[]; added_by: PersonRef | null; added_at: string;
}

export interface UserOverrideRow {
  resource: string; resource_label: string; action: string; allow: boolean;
  set_by: PersonRef | null; set_at: string;
}

export interface UserAccessBlock {
  groups: UserAccessGroupRow[];
  overrides: UserOverrideRow[];
  scope: ScopeInfo;
  scope_orgs: OrgRefOut[];
  cells: Record<string, Record<Action, EffectiveCell>>;
}

export interface UserSessionRow {
  family_id: string; started_at: string; last_active_at: string; expires_at: string;
  ip_address: string | null; user_agent: string | null;
}

export interface UserDetailOut {
  person: UserDetailPerson;
  account: UserDetailAccount;
  roles: UserRoleGrant[];
  max_rank: number;
  worker: UserWorkerCard | null;
  notification_groups: UserNotificationGroup[];
  access: UserAccessBlock | null;
  sessions: UserSessionRow[] | null;
}

export async function getUserDetail(personId: string): Promise<UserDetailOut> {
  const resp = await apiFetch(`/users/${personId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getUserActivity(personId: string): Promise<MyActivityItem[]> {
  const resp = await apiFetch(`/users/${personId}/activity`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function setUserAccessGroups(
  personId: string, groupIds: string[],
): Promise<string[]> {
  const resp = await apiFetch(`/users/${personId}/access-groups`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ group_ids: groupIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return (await resp.json()).group_ids as string[];
}

export async function revokeAllUserSessions(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/sessions/revoke-all`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listUserTrustedBrowsers(personId: string): Promise<TrustedBrowsers> {
  const resp = await apiFetch(`/users/${personId}/trusted-browsers`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function forgetUserTrustedBrowser(personId: string, id: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/trusted-browsers/${id}`, { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

export async function forgetAllUserTrustedBrowsers(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/trusted-browsers`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** One live biometric sign-in key (a personal kiosk phone), newest first. */
export interface BiometricKey {
  id: string;
  device_id: string;
  device_name: string;
  security_level: 'tee' | 'strongbox';
  created_at: string;
  last_used_at: string | null;
  renews_at: string;
}

export async function listUserBiometricKeys(personId: string): Promise<BiometricKey[]> {
  const resp = await apiFetch(`/users/${personId}/biometric-keys`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A key that is already gone (404) counts as forgotten. */
export async function forgetUserBiometricKey(personId: string, keyId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/biometric-keys/${keyId}`, { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

export async function forgetAllUserBiometricKeys(personId: string): Promise<void> {
  const resp = await apiFetch(`/users/${personId}/biometric-keys`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listMyBiometricKeys(): Promise<BiometricKey[]> {
  const resp = await apiFetch('/auth/me/biometric-keys');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A key that is already gone (404) counts as forgotten. */
export async function forgetMyBiometricKey(keyId: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/biometric-keys/${keyId}`, { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

/** Slim projection of GET /users for pickers (the Users page reads the
 *  full payload itself). */
export interface UserSummary {
  person_id: string;
  display_name: string;
  login_email: string | null;
  avatar_url: string | null;
}

export async function listUsers(): Promise<UserSummary[]> {
  const resp = await apiFetch('/users');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function logoutRequest(): Promise<void> {
  try {
    await fetch(`${apiUrl()}/auth/logout?client=portal`, { method: 'POST', credentials: 'include' });
  } finally {
    clearLocalSession();
  }
}

/* ── access control (Access page) ──────────────────────────────── */

export interface AccessRole {
  name: string; label: string; color: string | null; description: string;
  rank: number; scope_anchor: 'global' | 'client' | 'partner' | 'self';
  is_system: boolean; member_count: number;
  matrix: Record<string, Record<Action, boolean>>;
  totp_required: boolean;
}

export interface AccessGroupOut {
  id: string; name: string; description: string; icon: string;
  member_count: number;
  members: { person_id: string; display_name: string; avatar_url: string | null }[];
  totp_required: boolean;
}

export interface AccessResourceOut {
  id: string; label: string; developer_only: boolean;
  always_viewable: boolean; gated_by: string[];
}

export interface AccessSummary {
  /** The site's two-factor master switch; role/group "Require 2FA" has no effect while off. */
  two_factor_enabled: boolean;
  stats: {
    members: number; roles: number; groups: number;
    gated_resources: number; overrides: number;
  };
  resources: AccessResourceOut[];
  roles: AccessRole[];
  groups: AccessGroupOut[];
}

export interface EffectiveCell { value: boolean; source: 'role' | 'override' | 'gate' | 'hard_gate' | 'floor' }

export interface EffectiveOut {
  person_id: string; display_name: string; roles: string[]; max_rank: number;
  groups: { id: string; name: string }[];
  scope: ScopeInfo;
  cells: Record<string, Record<Action, EffectiveCell>>;
}

export async function getAccessSummary(): Promise<AccessSummary> {
  const resp = await apiFetch('/access/summary');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function putRoleMatrix(
  name: string, matrix: Record<string, Record<Action, boolean>>,
): Promise<void> {
  const resp = await apiFetch(`/access/roles/${name}/matrix`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ matrix }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export interface MatrixPreviewMember {
  person_id: string; display_name: string; avatar_url: string | null; max_rank: number;
  flips: { resource: string; action: Action; from: boolean; to: boolean }[];
  masked: { resource: string; action: Action; by: 'override' | 'gate' | 'hard_gate' | 'floor' | 'role' }[];
}
export interface MatrixPreviewOut {
  role: string; granted: string[]; revoked: string[];
  member_count: number; affected_count: number; members: MatrixPreviewMember[];
}

export async function previewRoleMatrix(
  name: string, matrix: Record<string, Record<Action, boolean>>,
): Promise<MatrixPreviewOut> {
  const resp = await apiFetch(`/access/roles/${name}/matrix/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ matrix }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function cloneRole(
  body: { source: string; name: string; label: string; rank: number },
): Promise<void> {
  const resp = await apiFetch('/access/roles', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function deleteRole(name: string): Promise<void> {
  const resp = await apiFetch(`/access/roles/${name}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function createAccessGroup(
  body: { name: string; description?: string; icon?: string },
): Promise<{ id: string }> {
  const resp = await apiFetch('/access/groups', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteAccessGroup(id: string): Promise<void> {
  const resp = await apiFetch(`/access/groups/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function setGroupMembers(id: string, personIds: string[]): Promise<void> {
  const resp = await apiFetch(`/access/groups/${id}/members`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ person_ids: personIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function setResourceGates(resource: string, groupIds: string[]): Promise<void> {
  const resp = await apiFetch(`/access/resources/${resource}/gates`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ group_ids: groupIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function getOverrides(
  personId: string,
): Promise<{ overrides: Record<string, Record<Action, boolean>> }> {
  const resp = await apiFetch(`/access/overrides/${personId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function putOverrides(
  personId: string, overrides: Record<string, Record<Action, boolean | null>>,
): Promise<void> {
  const resp = await apiFetch(`/access/overrides/${personId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ overrides }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function getEffective(personId: string): Promise<EffectiveOut> {
  const resp = await apiFetch(`/access/effective/${personId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export type CopyPart = 'roles' | 'groups' | 'overrides';
export type CopyMode = 'replace' | 'add';
export interface CopyAccessIn {
  source_id: string; target_ids: string[]; parts: CopyPart[]; mode: CopyMode; dry_run: boolean;
}
export interface CopyPlanRow {
  person_id: string; display_name: string; avatar_url: string | null;
  status: 'ok' | 'skipped';
  reason: 'cannot_target_self' | 'rank_too_low' | 'no_account'
    | 'role_rank_too_low' | 'person_not_found' | 'client_worker_conflict' | null;
  roles: { from: string[]; to: string[] } | null;
  groups: { from: string[]; to: string[] } | null;
  overrides: { added: number; removed: number; changed: number } | null;
}
export interface CopyAccessOut { mode: CopyMode; parts: CopyPart[]; targets: CopyPlanRow[]; applied: boolean }

export async function copyAccess(body: CopyAccessIn): Promise<CopyAccessOut> {
  const resp = await apiFetch('/access/copy', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Slim org projection (id/name) for resolving a scope's client/partner
 *  ids to display names — Explorer tab's "Sees: {org names}" line.
 *  `archived_at` rides along on the raw /clients and /partners payloads
 *  (see External.tsx's loadAllOrgs) so callers that need to exclude
 *  archived orgs — e.g. a filter facet — don't need a second fetch. */
export interface OrgRef {
  id: string; name: string; archived_at?: string | null;
  /** partners only: free-form function tags ("Logistics", "Cable", …) */
  partner_types?: string[];
}

export async function listClients(): Promise<OrgRef[]> {
  const resp = await apiFetch('/clients');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listPartners(): Promise<OrgRef[]> {
  const resp = await apiFetch('/partners');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Full /users payload (Members tab needs roles + rank per person — richer
 *  than the slim UserSummary projection used by pickers). */
export interface MemberItem {
  person_id: string;
  display_name: string;
  job_title: string | null;
  login_email: string | null;
  status: string;
  roles: string[];
  max_rank: number;
  avatar_url: string | null;
}

export async function listMembers(): Promise<MemberItem[]> {
  const resp = await apiFetch('/users');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function setUserRoles(personId: string, roles: string[]): Promise<string[]> {
  return adminSetRolesRequest(personId, roles);
}

/* ── external directory (client/partner contacts + external role) ── */

export type ContactTier = 'owner' | 'admin' | 'viewer' | 'individual';
export type OrgKind = 'client' | 'partner';

export interface ExternalLinkItem {
  kind: OrgKind;
  org_id: string;
  org_name: string;
  tier: ContactTier;
  org_title: string | null;
  functions: string[];
}

export interface ExternalPersonItem {
  person_id: string;
  display_name: string;
  first_name: string;
  last_name: string;
  email: string | null;
  phone: string | null;
  avatar_url: string | null;
  has_login: boolean;
  login_status: 'none' | 'active' | 'invited' | 'disabled';
  links: ExternalLinkItem[];
}

export interface ExternalDirectoryOut {
  people: ExternalPersonItem[];
  function_tags: string[];
}

export async function getExternal(): Promise<ExternalDirectoryOut> {
  const resp = await apiFetch('/external');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

function orgContactsBase(kind: OrgKind): string {
  return kind === 'client' ? '/clients' : '/partners';
}

/** GET /clients|partners/{id} — one org row, same OrgItem shape the
 *  directory list (lib/orgs.ts) already renders. Used by StakeholderDetail
 *  to load the org this page is about, distinctly from the list fetch. */
export async function getOrg(kind: OrgKind, id: string): Promise<OrgItem> {
  const resp = await apiFetch(`${orgContactsBase(kind)}/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A person linked to an organization via a scoped role grant — mirrors
 *  OrgDirectory.tsx's page-local ContactItem field-for-field (kept as a
 *  separate declaration there since that page doesn't import this one). */
export interface ContactItem {
  person_id: string;
  display_name: string;
  email: string | null;
  phone: string | null;
  job_title: string | null;
  avatar_url: string | null;
  has_account: boolean;
  granted_at: string;
  tier: ContactTier;
  org_title: string | null;
  functions: string[];
  /** filled only for global callers; [] otherwise */
  group_ids?: string[];
  /** individual, or has group chips (partners: always false) */
  restricted?: boolean;
}

export async function listOrgContacts(kind: OrgKind, id: string): Promise<ContactItem[]> {
  const resp = await apiFetch(`${orgContactsBase(kind)}/${id}/contacts`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /partners/{id}/workers — crews supplied by this partner (same
 *  WorkerItem shape /workers returns; see OrgDirectory.tsx's SuppliedWorker,
 *  a slimmer page-local read of the same endpoint). */
export async function listPartnerWorkers(id: string): Promise<WorkerItem[]> {
  const resp = await apiFetch(`/partners/${id}/workers`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /partners — the full rows (parent_id / parent_name / child_count
 *  included), where `listPartners` returns only the slim id/name projection. */
export async function listPartnerItems(): Promise<OrgItem[]> {
  const resp = await apiFetch('/partners');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /partners/{id}/children — the children visible to the caller, sorted
 *  naturally by name. */
export async function listPartnerChildren(id: string): Promise<OrgItem[]> {
  const resp = await apiFetch(`/partners/${id}/children`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** PATCH /partners/{id} with only `parent_id` (null clears it). Staff only;
 *  422 self_parent | parent_not_found | circular_parent. */
export async function setPartnerParent(id: string, parentId: string | null): Promise<OrgItem> {
  const resp = await apiFetch(`/partners/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ parent_id: parentId }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function addContactLink(
  kind: OrgKind, orgId: string, personId: string, tier: ContactTier,
): Promise<void> {
  const resp = await apiFetch(`${orgContactsBase(kind)}/${orgId}/contacts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ person_id: personId, tier }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export interface ContactUpdatePatch {
  tier?: ContactTier;
  org_title?: string | null;
  functions?: string[];
  /** client links, global staff only; replaces the person's group chips */
  group_ids?: string[];
}

export async function patchContactLink(
  kind: OrgKind, orgId: string, personId: string, patch: ContactUpdatePatch,
): Promise<{ status: string; tier: ContactTier; org_title: string | null; functions: string[] }> {
  const resp = await apiFetch(`${orgContactsBase(kind)}/${orgId}/contacts/${personId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeContactLink(
  kind: OrgKind, orgId: string, personId: string,
): Promise<void> {
  const resp = await apiFetch(`${orgContactsBase(kind)}/${orgId}/contacts/${personId}`,
    { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

/* ── sites (facilities) ──────────────────────────────────────────── */

export interface ClientRef { client_id: string; name: string }

export interface SiteItem {
  id: string; name: string; code: string | null;
  site_type: string | null; type_label: string | null; type_color: string | null;
  status: string; status_label: string; status_color: string;
  address_line1: string | null; address_line2: string | null;
  city: string | null; region: string | null; postal_code: string | null;
  country: string; latitude: number | null; longitude: number | null;
  timezone: string | null; dc_provider: string | null;
  partner_id: string | null; partner_name: string | null;
  notes: string | null; archived_at: string | null; created_at: string;
  clients: ClientRef[];
}

export type SiteDetailOut = SiteItem;

export interface SiteSurveyRow {
  field_key: string; label: string; group: string; group_label: string;
  kind: 'text' | 'textarea' | 'bool' | 'int' | 'select';
  options: string[];
  value: boolean | number | string | null;
  raw_id: number | null;
  updated_by: string | null;
  updated_by_name: string | null;
  updated_at: string | null;
}

export interface RawSurveyRow {
  id: number; field_key: string; registered: boolean;
  value: boolean | number | string | null;
  captured_at: string;
  submitted_by: string | null;
  submitted_by_name: string | null;
  device_id: string; source: string; created_at: string;
}

export interface SiteLookup {
  key: string; label: string; description: string;
  sort_order: number; icon: string | null; color: string | null;
}

export interface SurveyFieldDef {
  key: string; label: string;
  kind: 'text' | 'textarea' | 'bool' | 'int' | 'select';
  options: string[];
}

export interface SurveySchema { groups: { key: string; label: string; fields: SurveyFieldDef[] }[] }

export async function listSites(): Promise<SiteItem[]> {
  const resp = await apiFetch('/sites');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getSite(id: string): Promise<SiteDetailOut> {
  const resp = await apiFetch(`/sites/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createSite(body: Record<string, unknown>): Promise<SiteDetailOut> {
  const resp = await apiFetch('/sites', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateSite(
  id: string, body: Record<string, unknown>,
): Promise<SiteDetailOut> {
  const resp = await apiFetch(`/sites/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveSite(id: string, archived: boolean): Promise<void> {
  const resp = await apiFetch(
    `/sites/${id}/${archived ? 'archive' : 'unarchive'}`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function setSiteClients(id: string, clientIds: string[]): Promise<void> {
  const resp = await apiFetch(`/sites/${id}/clients`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ client_ids: clientIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listSiteSurvey(siteId: string): Promise<SiteSurveyRow[]> {
  const resp = await apiFetch(`/sites/${siteId}/survey`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listSiteSurveyRaw(siteId: string): Promise<RawSurveyRow[]> {
  const resp = await apiFetch(`/sites/${siteId}/survey/raw`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function putSiteSurveyValue(
  siteId: string, fieldKey: string, value: boolean | number | string | null,
): Promise<SiteSurveyRow> {
  const resp = await apiFetch(`/sites/${siteId}/survey/${fieldKey}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function clearSiteSurveyValue(siteId: string, fieldKey: string): Promise<void> {
  const resp = await apiFetch(`/sites/${siteId}/survey/${fieldKey}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function getSurveySchema(): Promise<SurveySchema> {
  const resp = await apiFetch('/sites/survey-schema');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── sites bulk import ───────────────────────────────────────────────

export interface BulkRowResult {
  row: number;
  name: string | null;
  action: 'create' | 'update' | 'unchanged' | 'error';
  matched_by: 'name' | 'address' | null;
  matched_name: string | null;
  errors: string[];
  diff: Record<
    string,
    { old?: unknown; new?: unknown; add?: string[]; remove?: string[] }
  > | null;
  site_id: string | null;
  /** The uploaded cells, normalized but with no defaults filled in — what
   *  the commit replays. `data` is the display shape and must never be
   *  posted back: its status/country defaults would become real writes. */
  cells: Record<string, string>;
  data: Record<string, unknown> | null;
}

export interface BulkPreview {
  rows: BulkRowResult[];
  can_commit: boolean;
}

export interface BulkAppliedRow {
  row: number;
  name: string;
  site_id: string;
  action: 'created' | 'updated' | 'unchanged';
  diff: BulkRowResult['diff'];
}

export interface BulkCommitResult {
  created: number;
  updated: number;
  unchanged: number;
  rows: BulkAppliedRow[];
}

export async function previewSiteBulk(
  file: File | Blob, filename: string,
): Promise<BulkPreview> {
  const fd = new FormData();
  fd.append('file', file, filename);
  // no Content-Type header — the browser sets the multipart boundary
  const resp = await apiFetch('/sites/bulk-import/preview', {
    method: 'POST',
    body: fd,
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitSiteBulk(
  rows: Record<string, unknown>[], approved: string[], source: string,
): Promise<BulkCommitResult> {
  const resp = await apiFetch('/sites/bulk-import/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rows, approved_updates: approved, source }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Hand a blob to the browser as a download named `filename` (a detached,
 *  clicked link to an object URL, revoked once the click has it). */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** The file name a Content-Disposition header gives: its RFC 5987
 *  `filename*` (decoded) when present and readable, else its plain
 *  `filename`; only the last path segment either way. Null for no header
 *  or no usable name. A cross-origin response shows the header only when
 *  the API exposes it (api/app.py, CORS `expose_headers`). */
export function dispositionFilename(header: string | null): string | null {
  if (!header) return null;
  const leaf = (name: string): string | null => name.split(/[\\/]/).pop()?.trim() || null;
  const extended = /filename\*\s*=\s*([^']*)'[^']*'([^;]+)/i.exec(header);
  if (extended) {
    try {
      const name = leaf(decodeURIComponent(extended[2].trim()));
      if (name) return name;
    } catch {
      /* a malformed escape: fall back to the plain name */
    }
  }
  const plain = /(?:^|;)\s*filename\s*=\s*(?:"([^"]*)"|([^;]*))/i.exec(header);
  return plain ? leaf(plain[1] ?? plain[2] ?? '') : null;
}

/** GET an attachment and hand it to the browser as a download. */
export async function downloadAttachment(
  path: string, filename: string, init: RequestInit = {},
): Promise<void> {
  const resp = await apiFetch(path, init);
  if (!resp.ok) throw await errorFrom(resp);
  saveBlob(await resp.blob(), filename);
}

export function downloadSiteTemplate(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/sites/bulk-import/template?format=${format}`, `sites-template.${format}`);
}

export function downloadSiteExport(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/sites/bulk-import/export?format=${format}`, `sites-export.${format}`);
}

// ── workers bulk import ─────────────────────────────────────────────

export interface WorkerBulkRowResult {
  row: number;
  name: string | null;
  action: 'create' | 'update' | 'unchanged' | 'error';
  /** Comma-joined keys that agreed: "email", "phone", "name", "email, name" … */
  matched_by: string | null;
  matched_name: string | null;
  errors: string[];
  diff: BulkDiff | null;
  person_id: string | null;
  /** The uploaded cells, no defaults — what the commit replays. */
  cells: Record<string, unknown>;
  notes: string[];
  data: Record<string, unknown> | null;
}

export interface WorkerBulkPreview {
  rows: WorkerBulkRowResult[];
  can_commit: boolean;
}

export interface WorkerBulkAppliedRow {
  row: number;
  /** null when the row carried no name at all — rendered as an em dash. */
  name: string | null;
  person_id: string;
  action: 'created' | 'updated' | 'skipped' | 'unchanged';
  diff: BulkDiff | null;
}

export interface WorkerBulkCommitResult {
  created: number;
  updated: number;
  skipped: number;
  unchanged: number;
  rows: WorkerBulkAppliedRow[];
}

export async function previewWorkerBulk(
  file: File | Blob, filename: string,
): Promise<WorkerBulkPreview> {
  const fd = new FormData();
  fd.append('file', file, filename);
  const resp = await apiFetch('/workers/bulk-import/preview', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitWorkerBulk(
  rows: Record<string, unknown>[], approved: string[], source: string,
): Promise<WorkerBulkCommitResult> {
  const resp = await apiFetch('/workers/bulk-import/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rows, approved_updates: approved, source }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export function downloadWorkerTemplate(format: 'csv' | 'xlsx' | 'json'): Promise<void> {
  return downloadAttachment(`/workers/bulk-import/template?format=${format}`, `workers-template.${format}`);
}

export function downloadWorkerExport(format: 'csv' | 'xlsx' | 'json'): Promise<void> {
  return downloadAttachment(`/workers/bulk-import/export?format=${format}`, `workers-export.${format}`);
}

// ── trucks bulk import ──────────────────────────────────────────────

export interface TruckBulkRowResult {
  row: number;
  name: string | null;
  action: 'create' | 'update' | 'unchanged' | 'error';
  matched_by: string | null;
  matched_name: string | null;
  errors: string[];
  diff: BulkDiff | null;
  /** The crates this row takes off another truck, and which one. */
  crate_moves: { container: string; from_truck: string }[];
  truck_id: string | null;
  cells: Record<string, string>;
  data: Record<string, unknown> | null;
}

export interface TruckBulkPreview {
  rows: TruckBulkRowResult[];
  can_commit: boolean;
}

export interface TruckBulkAppliedRow {
  row: number;
  name: string | null;
  truck_id: string;
  action: 'created' | 'updated' | 'skipped' | 'unchanged';
  diff: BulkDiff | null;
}

export interface TruckBulkCommitResult {
  created: number;
  updated: number;
  skipped: number;
  unchanged: number;
  rows: TruckBulkAppliedRow[];
}

export async function previewTruckBulk(file: File | Blob, filename: string): Promise<TruckBulkPreview> {
  const fd = new FormData();
  fd.append('file', file, filename);
  const resp = await apiFetch('/trucks/bulk-import/preview', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitTruckBulk(
  rows: Record<string, unknown>[], approved: string[], source: string,
): Promise<TruckBulkCommitResult> {
  const resp = await apiFetch('/trucks/bulk-import/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rows, approved_updates: approved, source }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export function downloadTruckTemplate(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/trucks/bulk-import/template?format=${format}`, `trucks-template.${format}`);
}

export function downloadTruckExport(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/trucks/bulk-import/export?format=${format}`, `trucks-export.${format}`);
}

// ── bulk assign people to a job ─────────────────────────────────────

export interface TeamBulkCandidate { id: string; label: string; detail: string }
export interface TeamBulkIssue {
  field: 'worker' | 'site' | 'role';
  kind: 'unknown' | 'ambiguous';
  value: string;
  candidates: TeamBulkCandidate[];
}
export type TeamBulkAction = 'add' | 'update' | 'unchanged' | 'attention' | 'error' | 'skipped';
export interface TeamBulkRow {
  row: number;
  worker: string | null;
  person_id: string | null; person_name: string | null;
  site_id: string | null; site_name: string | null;
  role_key: string | null; role_label: string | null;
  action: TeamBulkAction;
  errors: string[];
  issues: TeamBulkIssue[];
  diff: BulkDiff | null;
  cells: Record<string, string>;
}
export interface TeamBulkPreview {
  rows: TeamBulkRow[];
  counts: Record<TeamBulkAction, number>;
  can_commit: boolean;
}
export type TeamBulkOverrides = Record<string, Partial<Record<'worker' | 'site' | 'role', string>>>;
export interface TeamBulkPosted {
  rows: Record<string, string>[];
  row_numbers: number[];
  overrides: TeamBulkOverrides;
  skip: number[];
}
export interface TeamBulkAppliedRow {
  row: number;
  name: string | null;
  person_id: string | null;
  action: 'created' | 'updated' | 'skipped' | 'unchanged';
  diff: BulkDiff | null;
}
export interface TeamBulkCommitResult {
  created: number; updated: number; unchanged: number; skipped: number;
  rows: TeamBulkAppliedRow[];
}

const teamBulkBase = (jobId: string) => `/initiatives/${jobId}/people/bulk`;

export async function previewTeamBulkFile(
  jobId: string, file: File | Blob, filename: string,
): Promise<TeamBulkPreview> {
  const fd = new FormData();
  fd.append('file', file, filename);
  const resp = await apiFetch(`${teamBulkBase(jobId)}/preview`, { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function previewTeamBulk(jobId: string, body: TeamBulkPosted): Promise<TeamBulkPreview> {
  const resp = await apiFetch(`${teamBulkBase(jobId)}/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitTeamBulk(
  jobId: string, body: TeamBulkPosted & { approved_updates: number[]; source: string },
): Promise<TeamBulkCommitResult> {
  const resp = await apiFetch(`${teamBulkBase(jobId)}/commit`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export function downloadTeamTemplate(jobId: string, format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`${teamBulkBase(jobId)}/template?format=${format}`, `team-template.${format}`);
}

export function downloadTeamExport(jobId: string, format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`${teamBulkBase(jobId)}/export?format=${format}`, `team-export.${format}`);
}

// ── assign workers from a template (/bulk/assign-workers) ───────────

export type AssignFlagKind =
  | 'needs_match' | 'role_unknown' | 'name_differs' | 'contact' | 'partner'
  | 'status' | 'assignment' | 'shared_contact' | 'no_contact' | 'phone_invalid';
export interface AssignFlag {
  kind: AssignFlagKind;
  decided: boolean;
  lines: { label: string; value: string }[];
  other_person: string | null;
}
export type AssignRowAction = 'assign' | 'create' | 'already_assigned' | 'attention' | 'error';
export interface AssignRow {
  row: number;
  cells: Record<string, string>;
  name: string;
  table: 'matched' | 'unmatched';
  matched_by: 'name' | 'email' | 'phone' | 'pick' | null;
  matched_value: string | null;
  person_id: string | null;
  person_name: string | null;
  create: boolean;
  becomes_worker: boolean;
  role_key: string | null;
  role_label: string | null;
  flags: AssignFlag[];
  action: AssignRowAction;
  errors: string[];
}
export interface AssignPreview {
  rows: AssignRow[];
  counts: Record<'assign' | 'create' | 'already_assigned' | 'attention' | 'error', number>;
  people: { id: string; label: string; detail: string }[];
  roles: { key: string; label: string }[];
  can_commit: boolean;
}
export interface AssignDecision {
  /** A person id, or "new" to create a new worker. */
  person?: string;
  role?: string;
  change?: 'update' | 'ignore';
  acknowledged?: AssignFlagKind[];
}
/** Keyed by sheet row number. */
export type AssignDecisions = Record<string, AssignDecision>;
export interface AssignPosted {
  rows: Record<string, string>[];
  row_numbers: number[];
  partner_id: string;
  site_id: string;
  decisions: AssignDecisions;
}
export interface AssignCommitResult {
  assigned: number; created: number; updated: number; already_assigned: number;
  rows: {
    row: number;
    name: string | null;
    person_id: string | null;
    action: 'created' | 'updated' | 'unchanged';
    diff: BulkDiff | null;
  }[];
}

const assignBulkBase = (jobId: string) => `/initiatives/${jobId}/people/assign`;

export function downloadAssignTemplate(): Promise<void> {
  return downloadAttachment('/workers/bulk-import/assign-template', 'assign-workers-template.xlsx');
}

export async function previewAssignBulkFile(
  jobId: string, file: File, partnerId: string, siteId: string,
): Promise<AssignPreview> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  fd.append('partner_id', partnerId);
  fd.append('site_id', siteId);
  const resp = await apiFetch(`${assignBulkBase(jobId)}/preview`, { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function previewAssignBulk(jobId: string, body: AssignPosted): Promise<AssignPreview> {
  const resp = await apiFetch(`${assignBulkBase(jobId)}/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitAssignBulk(
  jobId: string, body: AssignPosted & { source: string },
): Promise<AssignCommitResult> {
  const resp = await apiFetch(`${assignBulkBase(jobId)}/commit`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── bulk time punches (/bulk/time) ──────────────────────────────────

export type TimeImportField = 'worker' | 'job' | 'site';
export interface TimeImportIssue {
  field: TimeImportField;
  kind: 'unknown' | 'ambiguous';
  value: string;
  candidates: TeamBulkCandidate[];
}
export type TimeImportAction = 'add' | 'duplicate' | 'attention' | 'error' | 'skipped';
export interface TimeImportRow {
  row: number;
  /** The matched worker's name, else the uploaded worker cell. */
  name: string | null;
  person_id: string | null; person_name: string | null;
  matched_by: 'email' | 'phone' | 'name' | 'your pick' | null;
  job_id: string | null; job_name: string | null;
  site_id: string | null; site_name: string | null;
  /** The IANA zone the times were read in. */
  zone: string | null;
  clock_in_at: string | null; clock_out_at: string | null;
  break_minutes: number | null;
  /** Worked minutes, net of break. */
  minutes: number | null;
  /** e.g. "Sep 24, 07:00 – 15:30 PDT". */
  shift: string | null;
  notes: string;
  action: TimeImportAction;
  errors: string[];
  issues: TimeImportIssue[];
  detail: string | null;
  cells: Record<string, string>;
}
export interface TimeImportPreview {
  rows: TimeImportRow[];
  counts: Record<TimeImportAction, number>;
  can_commit: boolean;
}
export type TimeImportOverrides = Record<string, Partial<Record<TimeImportField, string>>>;
export interface TimeImportPosted {
  rows: Record<string, string>[];
  row_numbers: number[];
  overrides: TimeImportOverrides;
  skip: number[];
}
export interface TimeImportAppliedRow {
  row: number;
  name: string | null;
  entry_id: string | null;
  action: 'created' | 'skipped';
  /** The shift for an added row; "Already there." or "Skipped." otherwise. */
  detail: string | null;
}
export interface TimeImportCommitResult {
  summary: { added: number; skipped: number };
  rows: TimeImportAppliedRow[];
}

export async function previewTimeImportFile(file: File | Blob, filename: string): Promise<TimeImportPreview> {
  const fd = new FormData();
  fd.append('file', file, filename);
  const resp = await apiFetch('/time/bulk/preview', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function previewTimeImport(body: TimeImportPosted): Promise<TimeImportPreview> {
  const resp = await apiFetch('/time/bulk/preview', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitTimeImport(
  body: TimeImportPosted & { source: string },
): Promise<TimeImportCommitResult> {
  const resp = await apiFetch('/time/bulk/commit', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export function downloadTimeImportTemplate(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/time/bulk/template?format=${format}`, `time-template.${format}`);
}

// ── assets bulk update ──────────────────────────────────────────────
// Job-based like the team tool, but not scoped to a job: upload creates the
// job and returns its first preview; the page re-previews on every pick or
// skip, then commits. Apply runs in the background (see ImportJobOut below)
// and the page polls getAssetBulkJob until the job is done.

export interface AssetBulkCandidate { id: string; label: string; detail: string }
export interface AssetBulkIssue {
  field: 'asset' | 'model' | 'client' | 'site' | 'status';
  kind: 'unknown' | 'ambiguous';
  value: string;
  candidates: AssetBulkCandidate[];
}
export type AssetBulkAction = 'update' | 'unchanged' | 'attention' | 'error' | 'skipped';
export interface AssetBulkRow {
  row: number;
  name: string | null;
  asset_id: string | null;
  asset_number: number | null;
  matched_by: string | null;
  action: AssetBulkAction;
  errors: string[];
  issues: AssetBulkIssue[];
  diff: BulkDiff | null;
}
export interface AssetBulkListing {
  rows: AssetBulkRow[];
  counts: Record<AssetBulkAction, number>;
  can_commit: boolean;
  total: number;
}
export type AssetBulkOverrides =
  Record<string, Partial<Record<'asset' | 'model' | 'client' | 'site' | 'status', string>>>;
export interface AssetBulkPosted {
  overrides: AssetBulkOverrides;
  skip: number[];
}
export interface AssetBulkUploadResult {
  job_id: string;
  preview: AssetBulkListing;
}

/** One applied line in a completed job — only `updated` and `skipped` lines
 *  are listed; `unchanged` lines are counted in `summary` only. */
export interface AssetBulkResultRow {
  row: number;
  name: string | null;
  asset_id: string | null;
  /** The Asset ID (`legacy_id`) people know the asset by. */
  asset_number: number | null;
  action: 'updated' | 'skipped';
  diff: BulkDiff | null;
}
export interface AssetBulkCompletedResults {
  summary: {
    updated: number; skipped: number; unchanged: number;
    /** Rack placement re-checked for moves holding an asset whose model changed. */
    placement?: { collisions: number; orphans: number; cleared: number };
  };
  rows: AssetBulkResultRow[];
}
export interface AssetBulkRuleFailure { row: number; rule_name: string; message: string }
/** `results` per outcome, narrowed on `error`: completed (`error` null),
 *  or failed with `rows_invalid` (the offending lines), `rule_failed` (the
 *  line and the status rule that stopped it), `apply_conflict`, or
 *  `interrupted` (the worker stopped and the job was given up on). */
export type AssetBulkJobResults =
  | { error: null; results: AssetBulkCompletedResults | null }
  | { error: 'rows_invalid'; results: { rows: AssetBulkRow[] } }
  | { error: 'rule_failed'; results: AssetBulkRuleFailure }
  | { error: 'apply_conflict'; results: { message: string } }
  | { error: 'interrupted'; results: null };
/** The asset bulk-update job: an ImportJobOut whose status also covers the
 *  `preview` stage and whose `results` are typed by `error`. */
export type AssetBulkJob =
  Omit<ImportJobOut, 'status' | 'error' | 'results'>
  & { status: ImportJobStatus | 'preview' }
  & AssetBulkJobResults;

export async function uploadAssetBulk(file: File | Blob, filename: string): Promise<AssetBulkUploadResult> {
  const fd = new FormData();
  fd.append('file', file, filename);
  const resp = await apiFetch('/assets/bulk-update', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function previewAssetBulk(jobId: string, body: AssetBulkPosted): Promise<AssetBulkListing> {
  const resp = await apiFetch(`/assets/bulk-update/${jobId}/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitAssetBulk(
  jobId: string, body: AssetBulkPosted & { approved_updates: number[]; approve_all: boolean },
): Promise<AssetBulkJob> {
  const resp = await apiFetch(`/assets/bulk-update/${jobId}/commit`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getAssetBulkJob(jobId: string): Promise<AssetBulkJob> {
  const resp = await apiFetch(`/assets/bulk-update/${jobId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function cancelAssetBulk(jobId: string): Promise<void> {
  const resp = await apiFetch(`/assets/bulk-update/${jobId}/cancel`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export function downloadAssetBulkTemplate(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/assets/bulk-update/template?format=${format}`, `assets-update-template.${format}`);
}

export function downloadAssetBulkExport(format: 'csv' | 'xlsx'): Promise<void> {
  return downloadAttachment(`/assets/bulk-update/export?format=${format}`, `assets-export.${format}`);
}

export async function listSiteTypes(): Promise<SiteLookup[]> {
  const resp = await apiFetch('/site-types');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The site picker's statuses. Server filters to is_active and omits counts.
 *  SiteLookup is reused so existing callers need no change, but /status-values
 *  carries no `icon` (that's a site-TYPE concept) — don't read `.icon` here. */
export async function listSiteStatuses(): Promise<SiteLookup[]> {
  const resp = await apiFetch('/status-values?record_type=site');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export type AvailabilityValue = 'yes' | 'no' | 'dev';

/** Where an asset status is offered in pickers; null for other record types. */
export interface Availability {
  portal: AvailabilityValue;
  kiosk_web: AvailabilityValue;
  kiosk_app: AvailabilityValue;
}

export interface StatusValue {
  record_type: string;
  key: string;
  label: string;
  description: string;
  color: string;
  sort_order: number;
  is_active: boolean;
  usage_count: number | null;
  progress_weight: number | null;
  availability: Availability | null;
}

/** GET /workers — the full worker-directory projection (same shape the
 *  Workers page's row and this fetcher's `WorkerItem` describe). There is no
 *  single-worker GET; a detail page loads this list and finds its row by
 *  `person_id`, mirroring how MoveAssetDetail reads its row off the roster
 *  list rather than a dedicated endpoint. */
export async function listWorkers(): Promise<WorkerItem[]> {
  const resp = await apiFetch('/workers');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface CertItem {
  id: string;
  name: string;
  issuer: string | null;
  issued_on: string | null;
  expires_on: string | null;
}

export async function listWorkerCertifications(personId: string): Promise<CertItem[]> {
  const resp = await apiFetch(`/workers/${personId}/certifications`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The Workers page's status vocabulary — filter facet and edit select.
 *  Chips do NOT come from here: /workers denormalises status_label/status_color
 *  onto every row, as /sites does. Server filters to is_active, so a worker on a
 *  retired status is absent — see ProfileForm, which seeds it back from the row. */
export async function listWorkerStatuses(): Promise<StatusValue[]> {
  const resp = await apiFetch('/status-values?record_type=worker');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** PUT /workers/{id}/profile (routes/workers.py:upsert_profile) is a partial
 *  upsert — `exclude_unset=True` server-side means only the keys present in
 *  `body` are touched, so a single-field body (as god-edit sends) is a safe
 *  1:1 PATCH-equivalent despite the PUT verb. Returns 204 with no body, so
 *  callers reconstruct the updated row themselves — see lib/workers.ts's
 *  applyWorkerPatch. */
export async function updateWorkerProfile(
  id: string, body: Record<string, unknown>,
): Promise<void> {
  const resp = await apiFetch(`/workers/${id}/profile`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

// The Variables page's view: every record type, including inactive, with counts.
/** One entry of the API's frozen status-record-type registry — every entity
 *  that carries a status vocabulary. Served by the API so the Variables
 *  editor offers new record types the moment a deploy adds them. */
export interface StatusRecordType {
  id: string; label: string; resource: string; array: boolean;
}

export async function listStatusRecordTypes(): Promise<StatusRecordType[]> {
  const resp = await apiFetch('/status-values/record-types');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listStatusValues(): Promise<StatusValue[]> {
  const resp = await apiFetch('/status-values');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createStatusValue(
  body: Record<string, unknown>,
): Promise<StatusValue> {
  const resp = await apiFetch('/status-values', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateStatusValue(
  recordType: string, key: string, body: Record<string, unknown>,
): Promise<StatusValue> {
  const resp = await apiFetch(`/status-values/${recordType}/${key}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateSiteType(
  key: string, body: Record<string, unknown>,
): Promise<SiteLookup> {
  const resp = await apiFetch(`/site-types/${key}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface WorkerLevel {
  level: string;
  rank: number;
  title: string;
  description: string;
  expected_skills: string[];
  color: string;
}

export async function listWorkerLevels(): Promise<WorkerLevel[]> {
  const resp = await apiFetch('/worker-levels');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateWorkerLevel(
  level: string, body: Record<string, unknown>,
): Promise<WorkerLevel> {
  const resp = await apiFetch(`/worker-levels/${level}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createSiteType(
  body: Record<string, unknown>,
): Promise<SiteLookup> {
  const resp = await apiFetch('/site-types', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createWorkerLevel(
  body: Record<string, unknown>,
): Promise<WorkerLevel> {
  const resp = await apiFetch('/worker-levels', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── assets ───────────────────────────────────────────────────────── */

export interface AssetModelRef {
  id: string; make: string; model: string;
  category: string | null; category_label: string | null;
  category_color: string | null; ru_size: number | null;
}

export interface AssetItem {
  id: string; legacy_id: number | null; serial_number: string | null; name: string | null;
  rfid_tag: string | null; pod_number: string | null; model_id: string | null; model: AssetModelRef | null;
  client_id: string | null; client_name: string | null;
  site_id: string | null; site_name: string | null;
  location_detail: string; status: string; status_label: string;
  status_color: string; has_rails: boolean | null;
  last_seen_at: string | null; archived_at: string | null; created_at: string;
  /** Where the asset is now: the container it sits in and, when that container
   *  is on a truck, the truck. All null/absent when it is in neither. */
  container_id?: string | null; container_name?: string | null;
  truck_id?: string | null; truck_name?: string | null;
}

export interface AssetModelItem {
  id: string; make: string; model: string;
  category: string | null; category_label: string | null;
  category_color: string | null; ru_size: number | null;
  weight_lbs: number | null; weight_kg: number | null;
  length_in: number | null; width_in: number | null; height_in: number | null;
  length_cm: number | null; width_cm: number | null; height_cm: number | null;
  mount_type: string | null; rail_type: string | null; form_factor: string | null;
  knowledge: string; aliases: string[];
  review_dismissed_at: string | null;
  private: boolean; spec_lookup_skip: boolean; specs_looked_up_at: string | null;
  created_at: string; updated_at: string;
}

export interface AssetCategoryOut {
  key: string; label: string; description: string;
  sort_order: number; color: string;
}

export interface NoteOut {
  id: string; entity_type: string; entity_id: string; body: string;
  created_by: string | null; author_name: string | null;
  created_at: string; updated_at: string;
  visibility: Visibility;
}

export async function listAssets(): Promise<AssetItem[]> {
  const resp = await apiFetch('/assets');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getAsset(id: string): Promise<AssetItem> {
  const resp = await apiFetch(`/assets/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createAsset(body: Record<string, unknown>): Promise<AssetItem> {
  const resp = await apiFetch('/assets', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAsset(
  id: string, body: Record<string, unknown>,
): Promise<AssetItem> {
  const resp = await apiFetch(`/assets/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveAsset(id: string, archived: boolean): Promise<void> {
  const resp = await apiFetch(
    `/assets/${id}/${archived ? 'archive' : 'unarchive'}`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Which surface a status picker is for: 'portal' = changes an asset's status
 *  in the portal; 'any' = filters/watches (offered on at least one surface). */
export type PickerSurface = 'portal' | 'kiosk_web' | 'kiosk_app' | 'any';

/** Kiosk surface for a device sub type (same mapping as the API's
 *  surface_for_sub_type); undefined when the sub type is unknown. */
export function surfaceForSubType(
  subType: string | null | undefined,
): 'kiosk_web' | 'kiosk_app' | undefined {
  switch ((subType ?? '').toLowerCase()) {
    case 'web': case 'laptop': case 'pi': return 'kiosk_web';
    case 'android': case 'zebra': case 'ios': return 'kiosk_app';
    default: return undefined;
  }
}

export async function listAssetStatuses(surface?: PickerSurface): Promise<StatusValue[]> {
  const resp = await apiFetch(
    `/status-values?record_type=asset${surface ? `&surface=${surface}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listAssetModels(): Promise<AssetModelItem[]> {
  const resp = await apiFetch('/asset-models');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createAssetModel(
  body: Record<string, unknown>,
): Promise<AssetModelItem> {
  const resp = await apiFetch('/asset-models', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAssetModel(
  id: string, body: Record<string, unknown>,
): Promise<AssetModelItem> {
  const resp = await apiFetch(`/asset-models/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function setAssetModelAliases(
  id: string, aliases: string[],
): Promise<AssetModelItem> {
  const resp = await apiFetch(`/asset-models/${id}/aliases`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ aliases }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface ModelSummary extends AssetModelItem { asset_count: number; stock_line_count: number }
export interface ReviewItem extends ModelSummary { reason: 'imported' | 'duplicate'; group_key: string | null }
export interface ReviewOut { imported: ReviewItem[]; duplicates: ReviewItem[][]; dismissed_count: number }
export interface MergeConflict { alias: string; model_id: string; make: string; model: string }
export interface MergePlanOut {
  target: ModelSummary; source: ModelSummary;
  moves: { assets: number; stock_lines: number; aliases: number };
  fills: Record<string, number | string | null>;
  alias_added: string | null; aliases_after: string[];
  conflicts: MergeConflict[]; can_merge: boolean; applied: boolean;
}

export async function reviewAssetModels(includeDismissed = false): Promise<ReviewOut> {
  const resp = await apiFetch(`/asset-models/review?include_dismissed=${includeDismissed}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function dismissAssetModelReview(id: string, dismissed: boolean): Promise<AssetModelItem> {
  const resp = await apiFetch(`/asset-models/${id}/review`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dismissed }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function mergeAssetModel(targetId: string, sourceId: string, dryRun: boolean): Promise<MergePlanOut> {
  const resp = await apiFetch(`/asset-models/${targetId}/merge`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_id: sourceId, dry_run: dryRun }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listAssetCategories(): Promise<AssetCategoryOut[]> {
  const resp = await apiFetch('/asset-categories');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createAssetCategory(
  body: Record<string, unknown>,
): Promise<AssetCategoryOut> {
  const resp = await apiFetch('/asset-categories', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAssetCategory(
  key: string, body: Record<string, unknown>,
): Promise<AssetCategoryOut> {
  const resp = await apiFetch(`/asset-categories/${key}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listNotes(entityType: string, entityId: string): Promise<NoteOut[]> {
  const resp = await apiFetch(`/notes?entity_type=${entityType}&entity_id=${entityId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createNote(
  entityType: string, entityId: string, body: string,
  visibility: Visibility = 'everyone',
): Promise<NoteOut> {
  const resp = await apiFetch('/notes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ entity_type: entityType, entity_id: entityId, body, visibility }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateNote(
  id: string, patch: { body?: string; visibility?: Visibility },
): Promise<NoteOut> {
  const resp = await apiFetch(`/notes/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteNote(id: string): Promise<void> {
  const resp = await apiFetch(`/notes/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** NEW: no list method existed for attachments before assets needed a
 *  panel view — GET /attachments?entity_type=&entity_id= (mirrors the
 *  notes list query shape; matches attachments.py's list_attachments). */
export async function listAttachments(
  entityType: string, entityId: string,
): Promise<AttachmentOut[]> {
  const resp = await apiFetch(
    `/attachments?entity_type=${entityType}&entity_id=${entityId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAttachment(
  id: string, patch: { visibility: Visibility },
): Promise<AttachmentOut> {
  const resp = await apiFetch(`/attachments/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteAttachment(id: string): Promise<void> {
  const resp = await apiFetch(`/attachments/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── containers ───────────────────────────────────────────────────── */

export interface ContainerItem {
  id: string; name: string; rfid_tag: string | null;
  container_type: string | null; type_label: string | null;
  type_color: string | null;
  status: string; status_label: string; status_color: string;
  site_id: string | null; site_name: string | null;
  location_detail: string; asset_count: number;
  last_audit_at: string | null; last_validated_at: string | null;
  archived_at: string | null; created_at: string;
  // Optional (rather than required) so existing `ContainerItem` fixtures
  // elsewhere in the codebase — outside this task's file scope — keep
  // compiling unchanged; the API always returns both (migration 0057).
  initiative_id?: string | null; initiative_name?: string | null;
  // Same optional-field precedent as initiative_id above (migration
  // 0058): the API always returns it, but fixtures elsewhere in the
  // codebase that predate this field shouldn't have to add it to compile.
  label_tag?: TagKey | null;
}

export interface ContainerAssetRow {
  asset_id: string; serial_number: string | null; name: string | null;
  model_name: string | null;
  status: string; status_label: string; status_color: string;
  added_at: string; added_by_name: string | null;
  /** The full asset record, as `GET /assets/{id}` returns it for this
   *  viewer. Null when the viewer cannot view that asset (no assets:view,
   *  or outside their asset scope) — the flat fields above still apply. */
  asset?: AssetItem | null;
}

export async function listContainers(
  params: { initiative_id?: string } = {},
): Promise<ContainerItem[]> {
  const qs = new URLSearchParams();
  if (params.initiative_id) qs.set('initiative_id', params.initiative_id);
  const query = qs.toString();
  const resp = await apiFetch(`/containers${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createContainer(
  body: Record<string, unknown>,
): Promise<ContainerItem> {
  const resp = await apiFetch('/containers', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateContainer(
  id: string, body: Record<string, unknown>,
): Promise<ContainerItem> {
  const resp = await apiFetch(`/containers/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveContainer(
  id: string, archived: boolean,
): Promise<void> {
  const resp = await apiFetch(
    `/containers/${id}/${archived ? 'archive' : 'unarchive'}`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listContainerStatuses(): Promise<StatusValue[]> {
  const resp = await apiFetch('/status-values?record_type=container');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listContainerTypes(): Promise<StatusValue[]> {
  const resp = await apiFetch('/status-values?record_type=container_type');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listContainerAssets(
  id: string,
): Promise<ContainerAssetRow[]> {
  const resp = await apiFetch(`/containers/${id}/assets`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function addContainerAssets(
  id: string, assetIds: string[],
): Promise<ContainerAssetRow[]> {
  const resp = await apiFetch(`/containers/${id}/assets`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ asset_ids: assetIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeContainerAsset(
  id: string, assetId: string,
): Promise<void> {
  const resp = await apiFetch(`/containers/${id}/assets/${assetId}`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Where a container is now (GET /containers/{id}/position): its truck's
 *  last GPS report, the pin of the site it sits at, or nothing known.
 *  A truck that has never reported comes back with null coordinates. */
export interface ContainerPosition {
  kind: 'truck' | 'site' | 'none';
  name: string | null;
  lat: number | null;
  lng: number | null;
  recorded_at: string | null;
  approximate_address: string;
}

export async function getContainerPosition(id: string): Promise<ContainerPosition> {
  const resp = await apiFetch(`/containers/${id}/position`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface ContainerBulkRow {
  row: number; action: 'create' | 'error';
  data: Record<string, unknown>; errors: string[];
}

export async function previewContainerBulk(
  rows: Record<string, unknown>[],
): Promise<{ rows: ContainerBulkRow[] }> {
  const resp = await apiFetch('/containers/bulk-import/preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rows }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitContainerBulk(
  rows: Record<string, unknown>[],
): Promise<{ created: number }> {
  const resp = await apiFetch('/containers/bulk-import/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rows }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function downloadContainerTemplate(): Promise<Blob> {
  const resp = await apiFetch('/containers/bulk-import/template?fmt=csv');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.blob();
}

/** `BulkContainersModal`'s numbered-batch create — distinct from the
 *  CSV/XLSX `bulk-import` flow above (`previewContainerBulk`/
 *  `commitContainerBulk`): one call, all-or-nothing (a `name_collision`
 *  422 carries `detail.names` and creates nothing). */
export async function bulkCreateContainers(body: {
  count: number;
  container_type: string;
  naming: { prefix: string; start: number; pad: number; suffix: string };
  initiative_id: string | null;
  site_id: string | null;
  status: string | null;
  tags: Record<string, number>;
}): Promise<{ created: ContainerItem[] }> {
  const resp = await apiFetch('/containers/bulk', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── trucks ───────────────────────────────────────────────────────── */

export interface TruckLastUpdate {
  recorded_at: string;
  lat: number | null;
  lng: number | null;
  approximate_address: string;
}

export interface TruckItem {
  id: string;
  legacy_id: number | null;
  name: string;
  driver_name: string | null;
  co_driver_name: string | null;
  team_drive: boolean;
  contact_info: string;
  status: string;
  status_label: string;
  status_color: string;
  load_number: string | null;
  seal_id: string | null;
  tracking_type: Record<string, unknown>;
  initiative_id: string | null;
  initiative_name: string | null;
  start_site_id: string | null;
  start_site_name: string | null;
  end_site_id: string | null;
  end_site_name: string | null;
  container_count: number;
  last_update: TruckLastUpdate | null;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface TruckContainerRow {
  id: string;
  name: string;
  status: string;
  status_label: string;
  status_color: string;
  asset_count: number;
}

export interface TruckDetail extends TruckItem {
  containers: TruckContainerRow[];
}

export interface TruckUpdate {
  id: string;
  truck_id: string;
  recorded_at: string;
  location: string;
  lat: number | null;
  lng: number | null;
  approximate_address: string;
  source: string;
}

export interface TruckTrailPoint {
  recorded_at: string;
  lat: number;
  lng: number;
}

export interface TruckMapPoint {
  id: string;
  name: string;
  status: string;
  status_label: string;
  status_color: string;
  driver_name: string | null;
  load_number: string | null;
  seal_id: string | null;
  last_update: TruckLastUpdate;
  trail: TruckTrailPoint[];
  /** The truck's destination site when it has coordinates (the
   *  Shipments dashboard's destination pin); absent on older callers. */
  end_site?: TruckEndSite | null;
}

export interface TruckEndSite {
  name: string;
  latitude: number;
  longitude: number;
}

/** GET /trucks/summary — headline counts over non-archived trucks. */
export interface TruckSummary {
  in_transit: number;
  active: number;
  at_destination: number;
  containers_on_board: number;
}

/** One shipment-feed event; `kind` picks which optional group is filled
 *  (api/schemas.py TruckFeedEvent). */
export interface TruckFeedEvent {
  id: string;
  at: string;
  kind: 'location' | 'status' | 'load' | 'unload' | 'trip';
  truck_id: string;
  truck_name: string;
  load_number: string | null;
  initiative_id: string | null;
  initiative_name: string | null;
  actor_name: string | null;
  location: string | null;
  lat: number | null;
  lng: number | null;
  address: string | null;
  source: string | null;
  event: string | null;
  from_status: string | null;
  from_label: string | null;
  from_color: string | null;
  to_status: string | null;
  to_label: string | null;
  to_color: string | null;
  via: 'kiosk' | 'portal' | 'import' | 'MacroPoint' | null;
  container_id: string | null;
  container_name: string | null;
  asset_count: number | null;
  from_truck: string | null;
  device: string | null;
}

export type MacroPointKind = 'location' | 'trip_event';
export interface MacroPointRow { source: string; kind: MacroPointKind; recorded_at: string; location: string | null; address: string; event: string | null; status_to: string | null; status_to_label: string | null; duplicate: boolean }
export interface MacroPointGroup { group_key: string; id_number: string; order_token: string | null; carrier: string; match: { truck_id: string | null; by: 'order' | 'tracker_id' | null; ambiguous_ids: string[] }; rows: MacroPointRow[]; new: number; duplicates: number }
export interface MacroPointTruckOption { id: string; name: string; status: string; status_label: string; tracker_id: string | null; initiative_name: string | null }
export interface MacroPointPreview { groups: MacroPointGroup[]; errors: { source: string; reason: string }[]; trucks: MacroPointTruckOption[] }
export interface MacroPointResultRow { row: number; source: string; group_key: string | null; id_number: string | null; truck_id: string | null; truck_name: string | null; kind: MacroPointKind | null; recorded_at: string | null; detail: string; result: 'added' | 'duplicate' | 'skipped' | 'error'; status_change: string | null; reason: string | null; note: string | null }
export interface MacroPointApplyResult { added: number; duplicates: number; skipped: number; errors: number; status_changes: number; rows: MacroPointResultRow[] }
export interface TruckEvent { id: string; truck_id: string; recorded_at: string; event: string; event_kind: 'arrived' | 'departed' | null; stop: string | null; source: string }

/** `next_before` is an opaque cursor: pass it back verbatim as `before`. */
export interface TruckFeedPage {
  events: TruckFeedEvent[];
  next_before: string | null;
}

export async function listTrucks(includeArchived = false): Promise<TruckItem[]> {
  const resp = await apiFetch(
    `/trucks${includeArchived ? '?include_archived=true' : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getTruck(id: string): Promise<TruckDetail> {
  const resp = await apiFetch(`/trucks/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createTruck(
  body: Record<string, unknown>,
): Promise<TruckDetail> {
  const resp = await apiFetch('/trucks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateTruck(
  id: string, body: Record<string, unknown>,
): Promise<TruckDetail> {
  const resp = await apiFetch(`/trucks/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveTruck(
  id: string, archived: boolean,
): Promise<void> {
  const resp = await apiFetch(
    `/trucks/${id}/${archived ? 'archive' : 'unarchive'}`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listTruckStatuses(): Promise<StatusValue[]> {
  const resp = await apiFetch('/status-values?record_type=truck');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listTruckUpdates(id: string): Promise<TruckUpdate[]> {
  const resp = await apiFetch(`/trucks/${id}/updates`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function addTruckUpdate(
  id: string,
  body: {
    location: string; approximate_address?: string;
    recorded_at?: string; source?: string;
  },
): Promise<TruckUpdate> {
  const resp = await apiFetch(`/trucks/${id}/updates`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function clearTruckUpdates(id: string): Promise<void> {
  const resp = await apiFetch(`/trucks/${id}/updates`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

function macroPointForm(files: File[], text: string): FormData {
  const fd = new FormData();
  for (const f of files) fd.append('files', f, f.name);
  if (text.trim()) fd.append('text', text);
  return fd;
}

export async function previewMacroPoint(files: File[], text: string): Promise<MacroPointPreview> {
  const resp = await apiFetch('/trucks/manual-update/macropoint/preview', {
    method: 'POST', body: macroPointForm(files, text),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function applyMacroPoint(
  files: File[], text: string, assignments: Record<string, string | null>,
): Promise<MacroPointApplyResult> {
  const fd = macroPointForm(files, text);
  fd.append('assignments', JSON.stringify(assignments));
  const resp = await apiFetch('/trucks/manual-update/macropoint/apply', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listTruckEvents(id: string): Promise<TruckEvent[]> {
  const resp = await apiFetch(`/trucks/${id}/events`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getTrucksMap(trails: boolean): Promise<TruckMapPoint[]> {
  const resp = await apiFetch(`/trucks/map?trails=${trails}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Shipments dashboard table: only the live statuses, optionally one move. */
export async function listShipmentTrucks(initiativeId: string | null): Promise<TruckItem[]> {
  const resp = await apiFetch(`/trucks?${trucksListQuery(initiativeId)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Shipments dashboard map: the live trucks' current-trip tracks. */
export async function getShipmentMap(initiativeId: string | null): Promise<TruckMapPoint[]> {
  const resp = await apiFetch(`/trucks/map?${trucksMapQuery(initiativeId)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getTrucksSummary(initiativeId: string | null): Promise<TruckSummary> {
  const q = initiativeId ? `?initiative_id=${encodeURIComponent(initiativeId)}` : '';
  const resp = await apiFetch(`/trucks/summary${q}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getTrucksFeed(
  opts: { initiativeId: string | null; limit: number; before?: string | null },
): Promise<TruckFeedPage> {
  const resp = await apiFetch(`/trucks/feed?${trucksFeedQuery(opts)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── warehouse ────────────────────────────────────────────────────── */

export interface AssetRef {
  id: string;
  legacy_id: number | null;
  serial_number: string | null;
  name: string | null;
  model_name: string | null;
  status: string;
  status_label: string;
  status_color: string;
  location_detail: string;
  /** Where the asset is now: the container it sits in and, when that container
   *  is on a truck, the truck. All null/absent when it is in neither. */
  container_id?: string | null; container_name?: string | null;
  truck_id?: string | null; truck_name?: string | null;
}

export interface StockLine {
  id: string;
  site_id: string;
  site_name: string;
  container_id: string | null;
  container_name: string | null;
  model_id: string | null;
  model_make: string | null;
  model_model: string | null;
  description: string;
  quantity: number;
  unit: string;
  location_detail: string;
  notes: string;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WarehouseSite {
  id: string;
  name: string;
  code: string | null;
  city: string | null;
  region: string | null;
  status: string;
  status_label: string;
  status_color: string;
  container_count: number;
  asset_count: number;
  stock_line_count: number;
  stock_units: number;
}

export interface WarehouseContainer {
  id: string;
  name: string;
  rfid_tag: string | null;
  container_type: string | null;
  type_label: string | null;
  type_color: string | null;
  status: string;
  status_label: string;
  status_color: string;
  location_detail: string;
  updated_at: string;
  assets: AssetRef[];
  stock: StockLine[];
}

export interface WarehouseInventory {
  site: WarehouseSite;
  containers: WarehouseContainer[];
  loose_assets: AssetRef[];
  loose_stock: StockLine[];
}

export async function listWarehouseSites(): Promise<WarehouseSite[]> {
  const resp = await apiFetch('/warehouse/sites');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getWarehouseInventory(siteId: string): Promise<WarehouseInventory> {
  const resp = await apiFetch(`/warehouse/${siteId}/inventory`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createStockLine(
  body: Record<string, unknown>,
): Promise<StockLine> {
  const resp = await apiFetch('/warehouse/stock', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateStockLine(
  id: string, body: Record<string, unknown>,
): Promise<StockLine> {
  const resp = await apiFetch(`/warehouse/stock/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveStockLine(
  id: string, archived: boolean,
): Promise<void> {
  const resp = await apiFetch(
    `/warehouse/stock/${id}/${archived ? 'archive' : 'unarchive'}`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── scans ────────────────────────────────────────────────────────── */

export interface RawScanRow {
  id: number; scanned_value: string;
  scan_type: string; scan_type_label: string; scan_type_color: string;
  status: string | null; status_label: string | null; status_color: string | null;
  scanned_at: string; device_id: string;
  operator_id: string | null; operator_name: string | null;
  site_id: string | null; site_name: string | null;
  location_detail: string; source: string; created_at: string;
}

export interface ProcessedScanRow {
  id: string; scanned_value: string;
  scan_type: string; scan_type_label: string; scan_type_color: string;
  status: string | null; status_label: string | null; status_color: string | null;
  scanned_at: string; device_id: string;
  operator_id: string | null; operator_name: string | null;
  site_id: string | null; site_name: string | null;
  location_detail: string; source: string;
  raw_scan_id: number | null;
  match_type: string; match_type_label: string; match_type_color: string;
  asset_id: string | null; container_id: string | null;
  person_id: string | null; matched_name: string | null;
  processed_at: string; archived_at: string | null; created_at: string;
  off_move: boolean;
}

export interface RawScanQuery {
  device_id?: string;
  operator_id?: string;
  site_id?: string;
  scan_type?: string;
  since?: string;
  until?: string;
  value?: string;
  limit?: number;
  offset?: number;
}

export async function listRawScans(query: RawScanQuery): Promise<RawScanRow[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const resp = await apiFetch(`/scans/raw?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Sort keys GET /scans/raw/page and /export accept. */
export type RawScanSort =
  | 'primary' | 'scan_type' | 'scanned' | 'device' | 'operator'
  | 'site' | 'location' | 'source' | 'ingested' | 'status';

/** Columns GET /scans/raw/facets can list values for (no scanned/ingested). */
export type RawScanFacetColumn =
  | 'primary' | 'scan_type' | 'status' | 'device' | 'operator'
  | 'site' | 'location' | 'source';

/** One column's filter in the API's `filters` JSON (same shape as the
 *  portal's ColumnFilter, kept structural here so api.ts stays UI-free). */
export interface RawScanColumnFilter { text?: string; values?: string[]; exclude?: string[] }

/** The query params every raw-scans endpoint shares. */
export interface RawScanFilterQuery {
  /** Global search (substring over the row's displayed values). */
  q?: string;
  /** Per-column filters, keyed by column key; sent as one JSON string. */
  filters?: Record<string, RawScanColumnFilter>;
  /** ISO datetimes on scanned_at, inclusive. */
  since?: string;
  until?: string;
}

export interface RawScanPageQuery extends RawScanFilterQuery {
  sort?: RawScanSort;
  dir?: 'asc' | 'desc';
  /** 1..500, default 100 server side. */
  limit?: number;
  /** `next_cursor` of the previous page. */
  cursor?: string | null;
}

export interface RawScanPage {
  rows: RawScanRow[];
  next_cursor: string | null;
  /** All rows matching q/filters/since/until, on every page. */
  total: number;
}

/** One checklist entry; an empty cell comes back as the value "\u2014" (em dash). */
export interface RawScanFacet { value: string; count: number }

function rawScanParams(query: RawScanFilterQuery & {
  sort?: string; dir?: string; limit?: number; cursor?: string | null;
  column?: string; search?: string;
}): URLSearchParams {
  const params = new URLSearchParams();
  const { filters, ...plain } = query;
  for (const [key, value] of Object.entries(plain)) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
  }
  // Drop blank column filters so the URL carries only what narrows the list.
  const active: Record<string, RawScanColumnFilter> = {};
  for (const [col, f] of Object.entries(filters ?? {})) {
    const clean: RawScanColumnFilter = {};
    if (f.text) clean.text = f.text;
    if (f.values && f.values.length) clean.values = f.values;
    if (f.exclude && f.exclude.length) clean.exclude = f.exclude;
    if (clean.text || clean.values || clean.exclude) active[col] = clean;
  }
  if (Object.keys(active).length) params.set('filters', JSON.stringify(active));
  return params;
}

/** One page of raw scans (GET /scans/raw/page), sorted/filtered server side. */
export async function getRawScanPage(
  query: RawScanPageQuery, signal?: AbortSignal,
): Promise<RawScanPage> {
  const resp = await apiFetch(`/scans/raw/page?${rawScanParams(query).toString()}`, { signal });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Distinct displayed values + counts for one column (GET /scans/raw/facets).
 *  The column's own entry in `filters` is ignored by the server. `search`
 *  narrows to values containing that text. */
export async function getRawScanFacets(
  column: RawScanFacetColumn,
  query: RawScanFilterQuery & { search?: string } = {},
  signal?: AbortSignal,
): Promise<RawScanFacet[]> {
  const resp = await apiFetch(
    `/scans/raw/facets?${rawScanParams({ ...query, column }).toString()}`, { signal });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Download every raw scan matching the query as CSV (GET /scans/raw/export),
 *  through the session's bearer token, saved as raw-scans-YYYY-MM-DD.csv. */
export function downloadRawScansCsv(
  query: RawScanFilterQuery & { sort?: RawScanSort; dir?: 'asc' | 'desc' } = {},
): Promise<void> {
  const day = new Date().toISOString().slice(0, 10);
  return downloadAttachment(
    `/scans/raw/export?${rawScanParams(query).toString()}`, `raw-scans-${day}.csv`);
}

/** When (and via what) a row's status became its current value — the
 *  payload behind status-chip hover popups (GET /status/provenance). */
export interface StatusProvenance {
  status: string;
  changed_at: string | null;
  source: 'scan' | 'edit' | null;
  scan_type: string | null;
  scan_type_label: string | null;
  scan_type_color: string | null;
  device_id: string | null;
  site_name: string | null;
  actor_name: string | null;
}

export async function getStatusProvenance(
  entityType: string, entityId: string, status: string,
): Promise<StatusProvenance> {
  const params = new URLSearchParams({
    entity_type: entityType, entity_id: entityId, status,
  });
  const resp = await apiFetch(`/status/provenance?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One UTC day's device-scan count (raw plus matched) — zero-filled, oldest first. */
export interface ScanDailyStat { day: string; count: number }

export async function listScanDailyStats(days: number): Promise<ScanDailyStat[]> {
  const resp = await apiFetch(`/scans/stats/daily?days=${days}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A scan as one JSON document for an entry's Raw view (GET
 *  /scans/raw/{id}/record, /scans/processed/{id}/record): every stored
 *  field, the names behind its ids, the kiosk's own match, the matcher's
 *  trace and, for a processed scan, what it matched and the rules that ran.
 *  A raw scan that has matched since answers 404 `scan_not_found`. */
export async function getScanRecord(
  kind: 'raw' | 'processed', id: string | number, signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  const resp = await apiFetch(`/scans/${kind}/${encodeURIComponent(String(id))}/record`, { signal });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listProcessedScans(): Promise<ProcessedScanRow[]> {
  const resp = await apiFetch('/scans/processed');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateProcessedScan(
  id: string, body: Record<string, unknown>,
): Promise<ProcessedScanRow> {
  const resp = await apiFetch(`/scans/processed/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface AssetScanRow {
  id: string; scanned_value: string;
  scan_type: string; scan_type_label: string; scan_type_color: string;
  status: string | null; status_label: string | null; status_color: string | null;
  scanned_at: string; processed_at: string;
  device_id: string;
  operator_id: string | null; operator_name: string | null;
  site_id: string | null; site_name: string | null;
  location_detail: string; source: string;
  off_move: boolean;
}

export async function listAssetScans(
  assetId: string, limit?: number,
): Promise<AssetScanRow[]> {
  const qs = limit !== undefined ? `?limit=${limit}` : '';
  const resp = await apiFetch(`/scans/asset/${assetId}${qs}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One move roster row an asset has appeared on. Compact by design — rack,
 *  RU, disposition and verification live on the move-row page. */
export interface AssetMoveRow {
  row_id: string;
  initiative_id: string;
  initiative_name: string;
  initiative_status: string;
  initiative_status_label: string;
  initiative_status_color: string;
  asset_status: string;
  asset_status_label: string;
  asset_status_color: string;
  /** date-only, midnight UTC — render with parseApiDay + longDateOf */
  scheduled_start: string | null;
  scheduled_end: string | null;
  added_at: string;
}

export async function listAssetMoves(assetId: string): Promise<AssetMoveRow[]> {
  const resp = await apiFetch(`/assets/${assetId}/moves`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── time ─────────────────────────────────────────────────────────── */

export interface TimeEntryItem {
  id: string; person_id: string; person_name: string;
  initiative_id: string | null; initiative_name: string | null;
  site_id: string | null; site_name: string | null;
  clock_in_at: string; clock_out_at: string | null;
  break_minutes: number; minutes: number;
  status: string; status_label: string; status_color: string;
  source: string; notes: string; adjusted: boolean; adjust_reason: string | null;
  approved_by: string | null; approved_by_name: string | null;
  approved_at: string | null; reject_reason: string | null;
  created_at: string; updated_at: string;
}

export interface TimeSummaryPerson {
  person_id: string; person_name: string;
  approved_minutes: number; pending_minutes: number; entry_count: number;
  last_entry_at: string | null;
}

export interface TimeSummaryOut {
  approved_minutes: number; pending_minutes: number;
  open_count: number; people: TimeSummaryPerson[];
}

export interface PunchOption { id: string; name: string }

export async function clockIn(
  body: { initiative_id?: string; site_id?: string; notes?: string },
): Promise<TimeEntryItem> {
  const resp = await apiFetch('/time/clock-in', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function clockOut(
  body: { notes?: string; break_minutes?: number },
): Promise<TimeEntryItem> {
  const resp = await apiFetch('/time/clock-out', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getMyTime(
  limit?: number,
): Promise<{ open: TimeEntryItem | null; entries: TimeEntryItem[] }> {
  const qs = limit !== undefined ? `?limit=${limit}` : '';
  const resp = await apiFetch(`/time/me${qs}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getPunchOptions(): Promise<{
  initiatives: PunchOption[]; sites: PunchOption[];
}> {
  const resp = await apiFetch('/time/punch-options');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listTimeEntries(q: {
  person_id?: string; initiative_id?: string; site_id?: string; status?: string;
  since?: string; until?: string; limit?: number; offset?: number;
}): Promise<TimeEntryItem[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(q)) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const resp = await apiFetch(`/time/entries?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createTimeEntry(
  body: Record<string, unknown>,
): Promise<TimeEntryItem> {
  const resp = await apiFetch('/time/entries', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateTimeEntry(
  id: string, body: Record<string, unknown>,
): Promise<TimeEntryItem> {
  const resp = await apiFetch(`/time/entries/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function approveTimeEntry(id: string): Promise<TimeEntryItem> {
  const resp = await apiFetch(`/time/entries/${id}/approve`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function rejectTimeEntry(
  id: string, reason: string,
): Promise<TimeEntryItem> {
  const resp = await apiFetch(`/time/entries/${id}/reject`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The Timesheet's server-side filters as the bulk-approve API takes them
 *  (`from` / `to` bound clock-in, inclusive, as ISO instants). */
export interface TimeBulkFilter {
  person_id?: string; initiative_id?: string; site_id?: string; from?: string; to?: string;
  /** The dry run's `as_of`: entries created after the count are left alone. */
  as_of?: string;
}
export interface TimeBulkSkip {
  entry_id: string; person: string | null;
  /** The entry's clock-in instant; null when the id matched nothing. */
  date: string | null;
  reason: string;
}
export interface TimeBulkApproveResult { approved: number; skipped: TimeBulkSkip[] }
export interface TimeBulkRejectResult { rejected: number; skipped: TimeBulkSkip[] }
export type TimeBulkTarget = { entry_ids: string[] } | { filter: TimeBulkFilter };

export async function bulkApproveTimeEntries(target: TimeBulkTarget): Promise<TimeBulkApproveResult> {
  const resp = await apiFetch('/time/entries/approve', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(target),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface TimeBulkCount {
  count: number;
  /** The server's time at the count; pass it back as the filter's `as_of`. */
  as_of: string;
}

/** Dry run: how many entries an approve would approve (own entries left out). */
export async function countBulkApproveTimeEntries(target: TimeBulkTarget): Promise<TimeBulkCount> {
  const resp = await apiFetch('/time/entries/approve?dry_run=1', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(target),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function bulkRejectTimeEntries(
  entryIds: string[], reason: string,
): Promise<TimeBulkRejectResult> {
  const resp = await apiFetch('/time/entries/reject', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ entry_ids: entryIds, reason }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listActiveTimeEntries(): Promise<TimeEntryItem[]> {
  const resp = await apiFetch('/time/active');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getTimeSummary(initiativeId: string): Promise<TimeSummaryOut> {
  const params = new URLSearchParams({ initiative_id: initiativeId });
  const resp = await apiFetch(`/time/summary?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── initiatives ──────────────────────────────────────────────────── */

export interface InitiativeItem {
  id: string; name: string; description: string | null;
  /** The short code labels print (e.g. `LV3`): unique when set, null when
   *  the initiative has none. Optional so older fixtures still type-check. */
  code?: string | null;
  /** Sent on list rows and the detail alike, so the edit modal can offer Reveal from either page. */
  kiosk_password_set?: boolean;
  /** When the learning invites go out (or went out): the timeline marker.
   *  Null when none is scheduled or sent; optional so older fixtures still type-check. */
  learning_send_at?: string | null;
  initiative_type: string; type_label: string; type_color: string;
  sub_type: string | null; sub_type_label: string | null;
  sub_type_color: string | null;
  status: string; status_label: string; status_color: string;
  /** The initiative's own calendar color (`#rrggbb`), as stored — null
   *  means "never set", and every reader falls back to `status_color`
   *  itself rather than the API inventing one. */
  color: string | null;
  client_id: string | null; client_name: string | null;
  site_id: string | null; site_name: string | null;
  location: string | null;
  scheduled_start: string | null; scheduled_end: string | null;
  sky_command_project_id: string | null;
  origin_site_id: string | null; origin_site_name: string | null;
  destination_site_id: string | null; destination_site_name: string | null;
  real_start_at: string | null; real_end_at: string | null;
  priority_devices: boolean | null;
  shipping_types: string[];
  shipping_partner_id: string | null; shipping_partner_name: string | null;
  origin_tech_partner_id: string | null;
  origin_cable_partner_id: string | null;
  origin_logistics_partner_id: string | null;
  destination_tech_partner_id: string | null;
  destination_cable_partner_id: string | null;
  destination_logistics_partner_id: string | null;
  origin_vendor_involved: boolean | null;
  destination_vendor_involved: boolean | null;
  people_count: number; links_count: number;
  /** The parent this initiative is linked under, or null — also null when
   *  that parent is outside the actor's scope, so the id alone never
   *  confirms an out-of-scope initiative exists (the `links_count`
   *  invariant, extended). `parent_role` is that link's role. */
  parent_id: string | null; parent_role: string | null;
  archived_at: string | null; created_at: string;
}

export interface InitiativePersonRow {
  id: string; person_id: string; person_name: string;
  work_type: string | null; work_type_label: string | null;
  work_type_color: string | null;
  site_worked_id: string | null; site_worked_name: string | null;
  rating: number | null; created_at: string;
}

/** Embedded read-only asset summary on a move-asset row — mirrors the API's
 *  InitiativeAssetSummary schema (routes/initiatives.py) field-for-field. */
export interface InitiativeAssetSummary {
  id: string; legacy_id: number | null; serial_number: string | null;
  name: string | null; rfid_tag: string | null; pod_number: string | null;
  model_make: string | null; model_name: string | null;
  ru_size: number | null; model_form_factor: string | null;
  location_detail: string | null;
  client_name: string | null;
  model_category: string | null; model_category_label: string | null;
  model_category_color: string | null;
  status: string; status_label: string; status_color: string;
  /** Where the asset is now: the container it sits in and, when that container
   *  is on a truck, the truck. All null/absent when it is in neither. */
  container_id?: string | null; container_name?: string | null;
  truck_id?: string | null; truck_name?: string | null;
}

/** What the latest updated From-To changed on a roster row. `status` is the
 *  row's status at the time; cable info records only that it changed. */
export interface FtChanges {
  job_id: string | null;
  status: string;
  fields: Record<string, { from: unknown; to: unknown } | { changed: true }>;
}

/** One asset's join row on a move — mirrors the API's InitiativeAssetOut
 *  schema field-for-field. RU fields are plain numbers (the API serializes
 *  its Decimal columns as float). */
export interface InitiativeAssetRow {
  id: string; asset_id: string;
  priority_wave: string | null; disposition: string | null; owner: string | null;
  source_pod: string | null; source_rack: string | null; source_ru: number | null;
  source_verified: boolean | null; source_position: string | null;
  destination_pod: string | null; destination_rack: string | null;
  destination_ru: number | null;
  destination_verified: boolean | null; destination_position: string | null;
  cable_info: string | null; vendor_involved: boolean | null;
  status: string; status_label: string; status_color: string;
  created_at: string; updated_at: string;
  ft_updated_at: string | null; ft_location_changed: boolean;
  ft_changes: FtChanges | null; ft_flagged: boolean;
  asset: InitiativeAssetSummary;
}

export interface InitiativeLinkRow {
  id: string; other_id: string; other_name: string;
  other_type: string; other_type_label: string; other_type_color: string;
  other_status_label: string; other_status_color: string;
  role: string | null; sort_order: number | null; notes: string | null;
  created_at: string;
}

export interface InitiativeDetail extends InitiativeItem {
  people: InitiativePersonRow[];
  links_children: InitiativeLinkRow[];
  links_parents: InitiativeLinkRow[];
  /** A move password (the crews' kiosk sign-in) is set. */
  kiosk_password_set: boolean;
}

export async function listInitiatives(): Promise<InitiativeItem[]> {
  const resp = await apiFetch('/initiatives');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /initiatives/next-color — the color a create would assign right
 *  now, so the create modal can open the wheel on it instead of springing
 *  the assignment after save. Needs `initiatives:add`. */
export async function getNextInitiativeColor(): Promise<string> {
  const resp = await apiFetch('/initiatives/next-color');
  if (!resp.ok) throw await errorFrom(resp);
  const data = await resp.json() as { color: string };
  return data.color;
}

export async function getInitiative(id: string): Promise<InitiativeDetail> {
  const resp = await apiFetch(`/initiatives/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createInitiative(
  body: Record<string, unknown>,
): Promise<InitiativeDetail> {
  const resp = await apiFetch('/initiatives', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateInitiative(
  id: string, body: Record<string, unknown>,
): Promise<InitiativeDetail> {
  const resp = await apiFetch(`/initiatives/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /initiatives/{id}/kiosk-password — admin-only reveal of the move's
 *  kiosk password (audited server-side). `null` when none is set. */
export async function getInitiativeKioskPassword(
  id: string,
): Promise<{ password: string | null }> {
  const resp = await apiFetch(`/initiatives/${id}/kiosk-password`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function archiveInitiative(
  id: string, archived: boolean,
): Promise<void> {
  const resp = await apiFetch(
    `/initiatives/${id}/${archived ? 'archive' : 'unarchive'}`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

async function statusValuesFor(recordType: string): Promise<StatusValue[]> {
  const resp = await apiFetch(`/status-values?record_type=${recordType}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export const listInitiativeStatuses = () => statusValuesFor('initiative');
export const listInitiativeTypes = () => statusValuesFor('initiative_type');
export const listInitiativeSubTypes = () =>
  statusValuesFor('initiative_sub_type');
export const listInitiativeWorkTypes = () =>
  statusValuesFor('initiative_work_type');
export const listShippingTypes = () => statusValuesFor('shipping_type');

/** The Partners picker's type vocabulary (Clients/Partners share OrgDirectory,
 *  but only Partners has a Type column/picker — see cfg.hasType). */
export const listPartnerTypes = () => statusValuesFor('partner_type');

export async function addInitiativePerson(
  id: string, body: Record<string, unknown>,
): Promise<InitiativePersonRow[]> {
  const resp = await apiFetch(`/initiatives/${id}/people`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateInitiativePerson(
  assocId: string, body: Record<string, unknown>,
): Promise<InitiativePersonRow> {
  const resp = await apiFetch(`/initiatives/people/${assocId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeInitiativePerson(assocId: string): Promise<void> {
  const resp = await apiFetch(`/initiatives/people/${assocId}`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** GET /initiatives/{id}/assets — the move's full asset roster (no
 *  pagination this slice, matching V3 list conventions). */
export async function listInitiativeAssets(
  id: string,
): Promise<InitiativeAssetRow[]> {
  const resp = await apiFetch(`/initiatives/${id}/assets`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** POST /initiatives/{id}/assets — attach assets to a move (bulk-import
 *  script + dev seeding path; no interactive picker in the portal). */
export async function addInitiativeAssets(
  id: string, assetIds: string[],
): Promise<InitiativeAssetRow[]> {
  const resp = await apiFetch(`/initiatives/${id}/assets`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ asset_ids: assetIds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateInitiativeAsset(
  assocId: string, body: Record<string, unknown>,
): Promise<InitiativeAssetRow> {
  const resp = await apiFetch(`/initiatives/assets/${assocId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeInitiativeAsset(assocId: string): Promise<void> {
  const resp = await apiFetch(`/initiatives/assets/${assocId}`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export interface PlacementRecheck {
  checked: number; collisions: number; orphans: number; cleared: number;
}

/** POST /initiatives/{id}/assets/recheck-placement — re-run the rack
 *  placement rule over the roster; restates loaded_in_system /
 *  location_collision / orphan_node and never touches progressed rows. */
export async function recheckInitiativePlacement(id: string): Promise<PlacementRecheck> {
  const resp = await apiFetch(`/initiatives/${id}/assets/recheck-placement`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── move-assets bulk import jobs ─────────────────────────────────────
// The API queues the job; a separate worker process runs it. The portal
// polls getImportJob until the job reaches a terminal status.

export type ClientChoice = 'continue' | 'skip';
/** A choice as the API stores it: with the client that owned the serial at
 *  the check (a Continue applies only while it still does). */
export interface StoredClientChoice { choice: ClientChoice; from_client_id: string | null }
export type ImportJobPhase = 'validate' | 'commit';
export type ImportJobStatus =
  'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface ImportRowDetail {
  row: number;
  serial_number: string;
  status: 'created' | 'updated' | 'unchanged' | 'review' | 'error' | 'conflict' | 'skipped';
  message: string;
  /** conflict (check) and skipped (commit) rows: the client the serial belongs to */
  current_client?: { id: string; name: string };
  /** created/updated rows a Continue moved from another client */
  client_moved_from?: { id: string; name: string };
  asset_id?: string | null;
  asset_created?: boolean;
  serial_generated?: boolean;
  match_method?: string;
  make_model_final?: string;
  make_model?: string;
  suggested_make?: string;
  suggested_model?: string;
}

/** Create a move in steps: the From-To check's starting crate count
 *  (imports/crate_estimate.py). */
export interface CrateEstimate {
  crates: number; uncapped: number; needed: number; devices: number; ru: number;
  over_10u: number; unknown_size: number; racks: number; nodes: number;
}

export interface ImportJobResults {
  summary: Record<string, number>;
  details: ImportRowDetail[];
  crate_estimate?: CrateEstimate;
}

export interface ImportJobOut {
  id: string;
  // null on job kinds that are not scoped to a job (e.g. asset_bulk_update)
  initiative_id: string | null;
  kind: string;
  filename: string;
  options: {
    make_model_mode?: string; generate_serials?: boolean;
    // set on a reprocess child job — see reprocessImportJob below
    reprocess_of?: string; only_rows?: number[];
    // set on a Create-a-move-in-steps file check (no move yet)
    move_setup_id?: string;
    // Continue/Skip per flagged serial (lower-cased), stored by the API
    client_choices?: Record<string, StoredClientChoice>;
    // a wizard check: the move's client it ran against
    client_id?: string | null;
    // a committed import: the move's client its check ran against
    check_client_id?: string | null;
    // the names that went up with a From-To file (FtUpload)
    ft_names?: FtUpload['names'];
  };
  phase: ImportJobPhase;
  status: ImportJobStatus;
  total_rows: number;
  processed_rows: number;
  created_count: number;
  updated_count: number;
  error_count: number;
  results: ImportJobResults | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

/** The From-To column matches a move remembers, so that the client's next
 *  version imports the same way (imports/ft_matches.py). */
export interface FtMatches {
  /** Keyed by the client's header in lower case; a null target is Skip. A
   *  column spelled like ours is listed only when it was matched otherwise.
   *  `stripped` is set on a skipped one that was left out of the file. */
  columns: Record<string, { header: string; target: string | null; stripped?: boolean }>;
  /** The fields the latest raw version filled; null until there is one. */
  last_targets: string[] | null;
  sheet: string | null;
  /** Counts from 1. */
  header_row: number | null;
  /** Set by the server. */
  saved_at?: string;
}

/** What goes up with a From-To file that was cleaned in the browser. */
export interface FtUpload {
  /** The header's row number in the client's own file. */
  header_row: number;
  /** Each header in the uploaded file → the client's own; null for one we added. */
  names: Record<string, string | null>;
  matches: FtMatches | null;
}

export interface MoveAssetUploadOptions {
  makeModelMode: string;
  generateSerials: boolean;
  ft?: FtUpload | null;
}

function moveAssetForm(file: File, opts: MoveAssetUploadOptions): FormData {
  const form = new FormData();
  form.append('file', file);
  form.append('make_model_mode', opts.makeModelMode);
  form.append('generate_serials', String(opts.generateSerials));
  if (opts.ft) form.append('ft', JSON.stringify(opts.ft));
  return form;
}

export async function createMoveAssetImportJob(
  initiativeId: string, file: File, opts: MoveAssetUploadOptions,
): Promise<ImportJobOut> {
  const resp = await apiFetch(
    `/initiatives/${initiativeId}/assets/import-jobs`,
    { method: 'POST', body: moveAssetForm(file, opts) });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The column matches saved with the move's uploads; null when it has none. */
export async function getFtMatches(initiativeId: string): Promise<FtMatches | null> {
  const resp = await apiFetch(`/initiatives/${initiativeId}/assets/ft-matches`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getImportJob(jobId: string): Promise<ImportJobOut> {
  const resp = await apiFetch(`/initiatives/assets/import-jobs/${jobId}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function commitImportJob(
  jobId: string, clientChoices?: Record<string, ClientChoice>,
): Promise<ImportJobOut> {
  const resp = await apiFetch(
    `/initiatives/assets/import-jobs/${jobId}/commit`,
    clientChoices
      ? { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ client_choices: clientChoices }) }
      : { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function reprocessImportJob(jobId: string): Promise<ImportJobOut> {
  const resp = await apiFetch(
    `/initiatives/assets/import-jobs/${jobId}/reprocess`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function cancelImportJob(jobId: string): Promise<ImportJobOut> {
  const resp = await apiFetch(
    `/initiatives/assets/import-jobs/${jobId}/cancel`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function downloadMoveAssetTemplate(
  format: 'csv' | 'xlsx',
): Promise<void> {
  const resp = await apiFetch(
    `/initiatives/assets/import-template?format=${format}`);
  if (!resp.ok) throw await errorFrom(resp);
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `move-assets-template.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** One From-To template column, as GET /initiatives/assets/import-template?format=json serves it. */
export interface MoveAssetTemplateColumn {
  header: string;
  field: string;
  aliases: string[];
  required: boolean;
  accepts: string;
  example: string;
}

export async function getMoveAssetTemplateColumns(): Promise<MoveAssetTemplateColumn[]> {
  const resp = await apiFetch('/initiatives/assets/import-template?format=json');
  if (!resp.ok) throw await errorFrom(resp);
  return (await resp.json() as { columns: MoveAssetTemplateColumn[] }).columns;
}

// ── Bulk Actions › Create a move in steps ───────────────────────────
// One server-side draft holds every step; nothing real is created until
// createMoveFromSetup, which the import worker runs as one transaction.

export interface MoveSetupCrates {
  convention: string; count: number; start: number;
  container_type: string | null; tags: Record<string, number>;
}
export interface MoveSetupTrucks { convention: string; count: number; start: number }
export interface MoveSetupPayload {
  move: Record<string, unknown>;
  assets: { check_job_id: string; filename: string } | null;
  /** The From-To's column matches, for the move once it exists. */
  ft_matches?: FtMatches | null;
  crates: MoveSetupCrates | null;
  trucks: MoveSetupTrucks | null;
}
export interface MoveSetupNamesPreview { names: string[]; clashes: string[]; error: string | null }
/** Success carries move_id…trucks; a failure carries only `reasons`. */
export interface MoveSetupResults {
  move_id?: string; assets?: ImportJobResults | null; crates?: number; trucks?: number;
  reasons?: string[];
}
export type MoveSetupStatus = 'preview' | 'queued' | 'running' | 'completed' | 'failed';
export interface MoveSetupDraft {
  id: string; status: MoveSetupStatus; error: string | null;
  payload: MoveSetupPayload | null; initiative_id: string | null;
  total_rows: number; processed_rows: number;
  results: MoveSetupResults | null; created_at: string;
  previews: { crates: MoveSetupNamesPreview | null; trucks: MoveSetupNamesPreview | null } | null;
}
export interface MoveSetupPatch {
  move?: Record<string, unknown>; crates?: MoveSetupCrates; trucks?: MoveSetupTrucks;
  skip?: ('assets' | 'crates' | 'trucks')[];
}

async function moveSetupCall<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await apiFetch(`/bulk/move-setup${path}`, init);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}
const jsonInit = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

export const createMoveSetup = (move: Record<string, unknown>) =>
  moveSetupCall<MoveSetupDraft>('', jsonInit('POST', move));
export const getMoveSetup = (id: string) => moveSetupCall<MoveSetupDraft>(`/${id}`);
export const patchMoveSetup = (id: string, body: MoveSetupPatch) =>
  moveSetupCall<MoveSetupDraft>(`/${id}`, jsonInit('PATCH', body));
export async function uploadMoveSetupAssets(
  id: string, file: File, opts: MoveAssetUploadOptions,
): Promise<ImportJobOut> {
  return moveSetupCall<ImportJobOut>(`/${id}/assets`, { method: 'POST', body: moveAssetForm(file, opts) });
}
export const recheckMoveSetupAssets = (id: string) =>
  moveSetupCall<ImportJobOut>(`/${id}/assets/recheck`, { method: 'POST' });
/** The draft's current check job, however it was uploaded or re-checked —
 *  so the wizard never polls the initiatives:change-gated
 *  /initiatives/assets/import-jobs route (getImportJob), which an
 *  initiatives:add-only admin cannot reach. */
/** Save the Continue/Skip choice for every serial the check flagged as
 *  belonging to another client. */
export const putMoveSetupChoices = (id: string, clientChoices: Record<string, ClientChoice>) =>
  moveSetupCall<ImportJobOut>(`/${id}/assets/choices`,
    jsonInit('PUT', { client_choices: clientChoices }));
export const getMoveSetupCheck = (id: string) => moveSetupCall<ImportJobOut>(`/${id}/assets`);
export const createMoveFromSetup = (id: string) =>
  moveSetupCall<MoveSetupDraft>(`/${id}/create`, { method: 'POST' });
/** A 404 means it is already gone — the goal either way. `keepalive` lets
 *  the request outlive the page (the wizard's unmount cleanup). */
export async function deleteMoveSetup(id: string, opts: { keepalive?: boolean } = {}): Promise<void> {
  const resp = await apiFetch(`/bulk/move-setup/${id}`,
    { method: 'DELETE', keepalive: opts.keepalive });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

export async function addInitiativeLink(
  id: string, body: Record<string, unknown>,
): Promise<InitiativeDetail> {
  const resp = await apiFetch(`/initiatives/${id}/links`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateInitiativeLink(
  linkId: string, body: Record<string, unknown>,
): Promise<InitiativeLinkRow> {
  const resp = await apiFetch(`/initiatives/links/${linkId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeInitiativeLink(linkId: string): Promise<void> {
  const resp = await apiFetch(`/initiatives/links/${linkId}`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Minimal person options for the assignment picker (GET /workers). */
export interface WorkerOption {
  person_id: string; display_name: string;
}

export async function listWorkerOptions(): Promise<WorkerOption[]> {
  const resp = await apiFetch('/workers');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── god mode (developer easter egg) ─────────────────────────────── */

/** Returns the nav color on success, or null when refused. A refusal is
 *  indistinguishable from a wrong word by design — the caller must not
 *  surface it, or it becomes the signal the 404 exists to avoid. */
export async function unlockGodMode(word: string): Promise<string | null> {
  const resp = await apiFetch('/devtools/unlock', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ word }),
  });
  if (!resp.ok) return null;
  const data: { nav_color: string } = await resp.json();
  return data.nav_color;
}

/* ── pending deletes ──────────────────────────────────────────────── */

export interface PendingDeleteItem {
  id: string;
  entity_type: string;
  entity_id: string;
  entity_label: string;
  marked_by: string | null;
  marked_by_name: string | null;
  marked_at: string;
}

export async function listPendingDeletes(): Promise<PendingDeleteItem[]> {
  const resp = await apiFetch('/devtools/pending-deletes');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function markPendingDelete(
  entityType: string, entityId: string, entityLabel: string,
): Promise<PendingDeleteItem> {
  const resp = await apiFetch('/devtools/pending-deletes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      entity_type: entityType, entity_id: entityId, entity_label: entityLabel,
    }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** `markerId` is the pending-delete row's own id, not the entity's — the
 *  API keys the DELETE off the marker so callers must track that mapping
 *  themselves (see usePendingDeletes). */
export async function unmarkPendingDelete(markerId: string): Promise<void> {
  const resp = await apiFetch(`/devtools/pending-deletes/${markerId}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export interface PendingDeleteReference {
  table: string;
  column: string;
  nullable: boolean;
  /** force deletes these rows instead of nulling the column: association
   *  rows the record is a side of (a crate's packing list, but not for the
   *  person who packed it), a client's or partner's contact roles and
   *  profiles, the kiosk sign-ins locked to a move, and rows the database
   *  deletes itself (ON DELETE CASCADE) */
  purgeable: boolean;
  /** a CHECK constraint refuses to null this column on at least one of these
   *  rows even though it's nullable — force can't clear it (a scan matched
   *  to this record) */
  check_guarded: boolean;
  /** the foreign key declares ON DELETE CASCADE or SET NULL, so the
   *  database deletes the rows or clears the column — it never blocked
   *  anything */
  db_handled: boolean;
  count: number;
  labels: string[];
}

export interface PendingDeleteFailure {
  entity_type: string;
  entity_id: string;
  label: string;
  reason: string;
  references: PendingDeleteReference[];
}

export interface PendingDeleteReconcileOut {
  deleted: number;
  failed: PendingDeleteFailure[];
}

/** Hard-deletes every marked target. Each target runs in its own server-side
 *  savepoint, so a handful of FK violations don't block the rest of the
 *  batch — see routes/devtools.py:reconcile_pending_deletes. Failed rows
 *  keep their marker (for a later retry) and come back in `failed`. */
export async function reconcilePendingDeletes(): Promise<PendingDeleteReconcileOut> {
  const resp = await apiFetch('/devtools/pending-deletes/reconcile', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Single-marker variant — same semantics and summary shape, one target.
 *  `force` first detaches what the reference list says it can: it deletes
 *  the purgeable rows and nulls the other nullable references (bulk
 *  reconcile has no such switch — see routes/devtools.py). */
export async function reconcilePendingDelete(
  markerId: string, force = false,
): Promise<PendingDeleteReconcileOut> {
  const resp = await apiFetch(
    `/devtools/pending-deletes/${markerId}/reconcile${force ? '?force=true' : ''}`,
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── cascade delete override ───────────────────────────────────── */

export interface CascadeStep {
  table: string;
  column: string;
  /** purge deletes the rows; clear nulls the column; db_* is the
   *  database's own ON DELETE rule doing it for us */
  action: 'purge' | 'clear' | 'db_cascade' | 'db_set_null';
  count: number;
  labels: string[];
  depth: number;
}

export interface CascadePlan {
  entity_type: string;
  entity_id: string;
  label: string;
  steps: CascadeStep[];
  /** non-empty means the delete will refuse to run, with these reasons */
  blocked: string[];
  total_rows_deleted: number;
  total_rows_cleared: number;
  /** rows the DATABASE destroys via ON DELETE CASCADE — not part of
   *  total_rows_deleted, which is only this walk's own DELETEs */
  total_rows_db_deleted: number;
}

/** Everything a cascade delete would destroy for one marker. Read-only —
 *  the server builds it with the same walk the delete runs. */
export async function getCascadePreview(markerId: string): Promise<CascadePlan> {
  const resp = await apiFetch(`/devtools/pending-deletes/${markerId}/cascade-preview`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Irreversible. `confirmLabel` must equal the marker's own label or the
 *  server refuses with `label_mismatch`. */
export async function cascadeDelete(
  markerId: string, confirmLabel: string,
): Promise<PendingDeleteReconcileOut> {
  const resp = await apiFetch(`/devtools/pending-deletes/${markerId}/cascade-delete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm_label: confirmLabel }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── db backups ───────────────────────────────────────────────────── */

export interface DbBackupItem {
  id: string;
  filename: string;
  size_bytes: number;
  encrypted: boolean;
  created_at: string;
  created_by: string | null;
  created_by_name: string | null;
  // 'testing_snapshot' rows are made by the db-testing worker right before
  // a testing session goes active — the Backups tab tags them so they read
  // as machine-made safety nets, not a manual backup someone requested.
  purpose: 'manual' | 'testing_snapshot';
  // only populated by createDbBackup (a fresh presigned link) — list rows
  // leave this undefined, so downloading an older backup goes through
  // getDbBackupDownload for a freshly-signed URL instead.
  download_url?: string;
}

export async function listDbBackups(): Promise<DbBackupItem[]> {
  const resp = await apiFetch('/devtools/backups');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Runs pg_dump server-side and encrypts the dump with the caller's OWN
 *  account password — the API never sees `password` again after this
 *  call. Errors: 403 `invalid_password`, 500 `pg_dump_unavailable` (or
 *  `pg_dump_failed`) — see ApiError.code. The returned item's
 *  `download_url` is a freshly presigned, attachment-disposition link. */
/** password = null creates a plain (unencrypted) dump. */
export async function createDbBackup(password: string | null): Promise<DbBackupItem> {
  const resp = await apiFetch('/devtools/backups', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(password === null
      ? { encrypt: false }
      : { encrypt: true, password }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getDbBackupDownload(backupId: string): Promise<{ url: string }> {
  const resp = await apiFetch(`/devtools/backups/${backupId}/download`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 409 `snapshot_in_use` while an unfinished DB Testing session
 *  needs this backup to revert. A 404 counts as deleted. */
export async function deleteDbBackup(backupId: string): Promise<void> {
  const resp = await apiFetch(`/devtools/backups/${backupId}`, { method: 'DELETE' });
  if (!resp.ok && resp.status !== 404) throw await errorFrom(resp);
}

/* ── db testing mode ──────────────────────────────────────────────── */

export type DbTestingSessionStatus = 'snapshotting' | 'active' | 'reverting' | 'ended' | 'failed';
export type DbTestingOutcome = 'reverted' | 'kept' | null;

export interface DbTestingSession {
  id: string;
  status: DbTestingSessionStatus;
  started_by_name: string | null;
  started_at: string;
  ended_at: string | null;
  ended_with: DbTestingOutcome;
  snapshot_filename: string | null;
  error: string | null;
}

export interface DbTestingTableDelta {
  table: string;
  before: number;
  after: number;
  delta: number;
}

export interface DbTestingChanges {
  audit_rows: number;
  tables: DbTestingTableDelta[];
  since: string;
}

export interface DbTestingStatusOut {
  // the current non-ended session, or null when idle.
  session: DbTestingSession | null;
  changes: DbTestingChanges | null;
  recent: DbTestingSession[];
  worker_online: boolean;
}

export async function getDbTestingStatus(): Promise<DbTestingStatusOut> {
  const resp = await apiFetch('/devtools/db-testing/status');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 403 `invalid_testing_password`, 429 `too_many_attempts`,
 *  409 `session_active`, 503 `worker_offline`. */
export async function startDbTesting(password: string): Promise<DbTestingSession> {
  const resp = await apiFetch('/devtools/db-testing/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** revert=true tips the session into `reverting` (worker takes over);
 *  revert=false ends it immediately as `ended/kept`. 409 `session_not_active`
 *  when there is no active session to end. */
export async function endDbTesting(password: string, revert: boolean): Promise<DbTestingSession> {
  const resp = await apiFetch('/devtools/db-testing/end', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password, revert }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── data cleanup (Developer › Database › Cleanup) ─────────────────── */

export interface CleanupCategoryPreview {
  key: string;
  label: string;
  description: string;
  rows: number;
  /** stored files that would go with those rows (0 for categories without any) */
  files: number;
}

export interface CleanupGroupPreview {
  key: string;
  label: string;
  description: string;
  needs_age: boolean;
  categories: CleanupCategoryPreview[];
}

export interface CleanupPreviewOut { groups: CleanupGroupPreview[] }

export interface CleanupCategoryResult {
  key: string;
  rows_deleted: number;
  files_deleted: number;
  files_kept: number;
  files_failed: number;
}

export interface CleanupRunOut {
  group: string;
  older_than_days: number | null;
  categories: CleanupCategoryResult[];
}

/** Errors: 422 `invalid_age`. */
export async function getCleanupPreview(olderThanDays: number): Promise<CleanupPreviewOut> {
  const resp = await apiFetch(`/devtools/cleanup/preview?older_than_days=${olderThanDays}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 422 `invalid_age` / `unknown_category`; 500 `cleanup_failed` whose
 *  `detail` is { code, message, categories: CleanupCategoryResult[] } — the
 *  counts for what was already deleted before the run stopped. */
export async function runCleanup(body: {
  group: string; categories: string[]; older_than_days?: number;
}): Promise<CleanupRunOut> {
  const resp = await apiFetch('/devtools/cleanup/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface DuplicateAsset {
  id: string;
  name: string | null;
  serial_number: string | null;
  site_name: string | null;
  status_label: string;
  href: string | null;
}

export interface DuplicatePerson {
  id: string;
  display_name: string;
  email: string | null;
  has_login: boolean;
  is_worker: boolean;
  href: string | null;
}

export interface CleanupDuplicatesOut {
  assets: { serial: string; items: DuplicateAsset[] }[];
  people: { key: string; name: string; items: DuplicatePerson[] }[];
}

export async function getCleanupDuplicates(): Promise<CleanupDuplicatesOut> {
  const resp = await apiFetch('/devtools/cleanup/duplicates');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── database health (Developer › Database › Health) ───────────────── */

export interface HealthSummary {
  database_size_bytes: number;
  /** "16.4" — already trimmed to the version number */
  version: string;
  started_at: string;
  latency_ms: number;
  /** cluster-wide: every database on the server, not just this one */
  connections: number;
  max_connections: number;
  /** 0-1, null when nothing has been read yet */
  cache_hit_ratio: number | null;
}

export interface HealthConnectionGroup {
  /** "Other" for connections that never named themselves */
  application_name: string;
  state: string;
  count: number;
  oldest_query_seconds: number | null;
  oldest_transaction_seconds: number | null;
  waiting_on_lock: number;
}

export interface HealthTable {
  name: string;
  rows: number;
  total_bytes: number;
  table_bytes: number;
  index_bytes: number;
  dead_rows: number;
  dead_ratio: number | null;
  last_vacuum_at: string | null;
  last_analyze_at: string | null;
}

export interface HealthVacuumOut { table: HealthTable; duration_ms: number }

export interface HealthStorageFolder { name: string; objects: number; bytes: number }

export interface HealthStorageOut {
  folders: HealthStorageFolder[];
  total_objects: number;
  total_bytes: number;
  measured_at: string;
}

export async function getHealthSummary(): Promise<HealthSummary> {
  const resp = await apiFetch('/devtools/health/summary');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getHealthConnections(): Promise<{ groups: HealthConnectionGroup[] }> {
  const resp = await apiFetch('/devtools/health/connections');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getHealthTables(): Promise<{ tables: HealthTable[] }> {
  const resp = await apiFetch('/devtools/health/tables');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 404 `unknown_table`; 409 `testing_session_active` / `table_busy`
 *  (each with a plain-English `detail.message`). */
export async function vacuumHealthTable(name: string): Promise<HealthVacuumOut> {
  const resp = await apiFetch(`/devtools/health/tables/${encodeURIComponent(name)}/vacuum`, {
    method: 'POST',
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 502 `storage_unavailable`. */
export async function getHealthStorage(): Promise<HealthStorageOut> {
  const resp = await apiFetch('/devtools/health/storage');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system: sign-in address blocks (SS-487) ─────────────────────────

export type BlockedAddressStatus = 'blocked' | 'permanent' | 'ended';

export type BlockedAddressRoute =
  | 'login' | 'totp_verify' | 'move_login' | 'biometric_sign_in'
  | 'password_reset_check' | 'password_reset_confirm';

export interface BlockedAddress {
  address: string;
  status: BlockedAddressStatus;
  /** 1–4 timed (1 h / 6 h / 12 h / 24 h), 5 permanent. */
  level: number;
  blocked_at: string;
  /** null when permanent. */
  ends_at: string | null;
  ended_at: string | null;
  times_blocked: number;
  failure_count: number;
  last_route: BlockedAddressRoute | string;
  first_blocked_at: string;
  cleared_at: string | null;
  cleared_by_name: string | null;
  made_permanent_at: string | null;
  made_permanent_by_name: string | null;
  /** Sign-in attempts this block turned away, and the latest one's time. */
  attempts_while_blocked: number;
  last_attempt_at: string | null;
}

/** Admin only (403 otherwise). `active` = timed and permanent blocks;
 *  `ended` = blocks that ended in the last 30 days. */
export async function listBlockedAddresses(show: 'active' | 'ended'): Promise<BlockedAddress[]> {
  const resp = await apiFetch(`/system/blocked-addresses?show=${show}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

async function blockedAddressAction(path: string, address: string): Promise<BlockedAddress> {
  const resp = await apiFetch(`/system/blocked-addresses/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ address }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Errors: 404 `block_not_found`, 409 `block_not_active`. */
export function clearAddressBlock(address: string): Promise<BlockedAddress> {
  return blockedAddressAction('clear', address);
}

/** Errors: 404 `block_not_found`, 409 `block_not_active`. */
export function blockAddressPermanently(address: string): Promise<BlockedAddress> {
  return blockedAddressAction('permanent', address);
}

// ── system: process registry + logs ─────────────────────────────────

export interface SystemProcessOut {
  name: string;
  kind: 'service' | 'worker' | 'probe';
  status: 'running' | 'stopped' | 'failed';
  pid: number | null;
  hostname: string;
  started_at: string | null;
  heartbeat_at: string | null;
  stopped_at: string | null;
  uptime_seconds: number | null;
  meta: Record<string, unknown>;
}

export async function listSystemProcesses(): Promise<SystemProcessOut[]> {
  const resp = await apiFetch('/system/processes');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface SystemLogEntry {
  id: number;
  level: string;
  levelno: number;
  logger: string;
  message: string;
  at: string;
}

export interface SystemLogPage {
  entries: SystemLogEntry[];
  has_more: boolean;
}

export async function getProcessLogs(
  name: string,
  opts: { minLevel?: string; q?: string; beforeId?: number; limit?: number } = {},
): Promise<SystemLogPage> {
  const params = new URLSearchParams();
  if (opts.minLevel) params.set('min_level', opts.minLevel);
  if (opts.q) params.set('q', opts.q);
  if (opts.beforeId !== undefined) params.set('before_id', String(opts.beforeId));
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  const suffix = params.size ? `?${params}` : '';
  const resp = await apiFetch(`/system/processes/${name}/logs${suffix}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function clearProcessLogs(
  name: string,
): Promise<{ deleted: number }> {
  const resp = await apiFetch(`/system/processes/${name}/logs`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The live-tail WebSocket URL. The access token is deliberately NOT in
 *  it: query strings land in access logs and proxy logs. Browsers cannot
 *  set Authorization on WebSockets, so the token rides the subprotocol
 *  list instead — see logStreamProtocols. */
export function logStreamUrl(
  name: string,
  opts: { minLevel?: string; q?: string } = {},
): string {
  const params = new URLSearchParams();
  if (opts.minLevel) params.set('min_level', opts.minLevel);
  if (opts.q) params.set('q', opts.q);
  const qs = params.toString();
  return `${apiUrl().replace(/^http/, 'ws')}/system/processes/${name}/logs/stream${qs ? `?${qs}` : ''}`;
}

/** The inbox change-signal WebSocket URL. No query string; the token rides
 *  the subprotocol list (see logStreamProtocols). */
export function inboxStreamUrl(): string {
  return `${apiUrl().replace(/^http/, 'ws')}/notifications/inbox/stream`;
}

/** The subprotocol list that authenticates the live tail — pass it as
 *  the second argument of `new WebSocket(url, protocols)`. The handshake
 *  sends it as `Sec-WebSocket-Protocol: ss-bearer, <token>`; the server
 *  accepts "ss-bearer" on success and closes 4401 otherwise. */
export function logStreamProtocols(token: string): string[] {
  return ['ss-bearer', token];
}

/** Like getAccessTokenForStream, but refreshes first when the in-memory
 *  token is stale. A WebSocket handshake rejected for a bad token shows up
 *  in browsers as a plain 1006 close, so the stream must not rely on a
 *  4401 to learn the token expired. */
export async function getFreshAccessTokenForStream(): Promise<string | null> {
  if (tokenIsStale()) await refreshSession();
  return accessToken;
}

export function getAccessTokenForStream(): string | null {
  return accessToken;
}

// ── system config: logging section ──────────────────────────────────

export interface LoggingConfig {
  mode: 'local' | 'local_remote' | 'remote';
  local_max_rows_per_process: number;
  local_max_age_days: number;
  remote_buffer_rows: number;
  min_level: string;
  transport: 'loki' | 'syslog';
  loki: { url: string; username: string; password?: string;
          password_set?: boolean; tenant_id: string };
  syslog: { host: string; port: number; protocol: 'udp' | 'tcp' | 'tls' };
}

export async function getLoggingConfig(): Promise<LoggingConfig> {
  const resp = await apiFetch('/system/config/logging');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function putLoggingConfig(
  cfg: LoggingConfig,
): Promise<LoggingConfig> {
  const resp = await apiFetch('/system/config/logging', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(cfg),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function testLoggingConfig(): Promise<{
  logged: boolean; forwarded: boolean; error: string | null;
}> {
  const resp = await apiFetch('/system/config/logging/test',
    { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: email section ────────────────────────────────────

/** While enabled, every outgoing email goes to the test inbox and nobody else. */
export interface EmailConfig {
  test_inbox_enabled: boolean;
  test_inbox_address: string;
}

export async function getEmailConfig(): Promise<EmailConfig> {
  const resp = await apiFetch('/system/config/email');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Only the sent keys change. A bad address, or on without one, answers 422
 *  `invalid_email_config`. */
export async function putEmailConfig(cfg: Partial<EmailConfig>): Promise<EmailConfig> {
  const resp = await apiFetch('/system/config/email', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(cfg),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: env tab ──────────────────────────────────────────

/** One row of the repo .env, DB/Spaces keys hidden server-side. Secrets
 *  never carry `value` — only whether one is currently `set`. */
export interface EnvEntry {
  key: string;
  secret: boolean;
  set?: boolean;
  value?: string;
  description: string;
  /** The nearest preceding standalone-comment line's text, or "" if none
   *  precedes this key. Groups entries into ENV-tab section headers. */
  section: string;
}

/** A setting `.env.example` has that this server's `.env` doesn't (yet).
 *  `example` is sent for non-secrets only — a secret's example is never
 *  echoed. */
export interface EnvMissingEntry {
  key: string;
  secret: boolean;
  section: string;
  description: string;
  example?: string;
}

export async function getEnvEntries(): Promise<{
  entries: EnvEntry[]; missing: EnvMissingEntry[];
}> {
  const resp = await apiFetch('/system/env');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function putEnvConfig(config: {
  values: Record<string, string>;
  descriptions: Record<string, string>;
}): Promise<{ changed: string[] }> {
  const resp = await apiFetch('/system/env', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function restartProcesses(): Promise<{ restarting: boolean }> {
  const resp = await apiFetch('/system/env/restart', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: admin controls (read-only mode + broadcast banner) ──

export interface AdminConfig {
  read_only: boolean; read_only_message: string; pause_workers: boolean;
  banner_enabled: boolean; banner_message: string;
}

export interface SecurityConfig {
  two_factor_enabled: boolean;
  two_factor_required: boolean;
  password_expiry_enabled: boolean;
  password_expiry_days: number;
  password_history_count: number;
  password_expiry_since: string | null;
}

export async function getSecurityConfig(): Promise<SecurityConfig> {
  const resp = await apiFetch('/system/security');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateSecurityConfig(patch: Partial<SecurityConfig>): Promise<SecurityConfig> {
  const resp = await apiFetch('/system/security', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function revokeAllSessions(): Promise<{ revoked_sessions: number; revoked_people: number }> {
  const resp = await apiFetch('/system/sessions/revoke-all', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getAdminConfig(): Promise<AdminConfig> {
  const resp = await apiFetch('/system/admin');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAdminConfig(patch: Partial<AdminConfig>): Promise<AdminConfig> {
  const resp = await apiFetch('/system/admin', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: AI lookup (Makes/Models spec lookup) ────────────────

export interface AiLookupConfig {
  background_enabled: boolean; auto_apply: boolean; fields_specs: boolean;
  fields_mounting: boolean; fields_knowledge: boolean; retry_after_days: number;
  /** How hard Claude thinks and how many web searches it may run per model. */
  effort: AiLookupEffort;
}

export type AiLookupEffort = 'low' | 'medium' | 'high';

export async function getAiLookupConfig(): Promise<AiLookupConfig> {
  const resp = await apiFetch('/system/ai-lookup');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateAiLookupConfig(patch: Partial<AiLookupConfig>): Promise<AiLookupConfig> {
  const resp = await apiFetch('/system/ai-lookup', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: Labels (System settings › Labels) ──────────────────

export interface LabelSettings { auto_generate_on_location_update: boolean }

export async function getLabelSettings(): Promise<LabelSettings> {
  const resp = await apiFetch('/system/labels');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateLabelSettings(patch: Partial<LabelSettings>): Promise<LabelSettings> {
  const resp = await apiFetch('/system/labels', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── system config: Branding (the company on staff ID badges) ──────────

/** System settings › Branding: the company name and logo staff ID badges
 *  show. `logo_url` is a short-lived link to the stored original, null
 *  without a logo. Read with settings:view, changed with settings:change. */
export interface Branding { company_name: string; has_logo: boolean; logo_url: string | null }

export async function getBranding(): Promise<Branding> {
  const resp = await apiFetch('/system/branding');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The company name, trimmed; 422 `company_name_required` when blank. */
export async function updateBranding(patch: { company_name: string }): Promise<Branding> {
  const resp = await apiFetch('/system/branding', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Upload or replace the company logo: PNG, JPEG or WebP, 5 MiB at most,
 *  stored as uploaded (uncropped); the logo it replaces is deleted. 413
 *  `file_too_large`; 422 `empty_file`, `invalid_file_type`,
 *  `unreadable_image`, `image_too_large`. */
export async function uploadBrandingLogo(file: File): Promise<Branding> {
  const form = new FormData();
  form.set('file', file);
  const resp = await apiFetch('/system/branding/logo', { method: 'PUT', body: form });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Remove the company logo (the stored file is deleted). */
export async function removeBrandingLogo(): Promise<Branding> {
  const resp = await apiFetch('/system/branding/logo', { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── spec lookup (Makes/Models spec lookup runs + suggestions) ──────── */

export interface SpecLookupStatus {
  configured: boolean; background_enabled: boolean; queued: number;
  running_model: { id: string; make: string; model: string } | null;
  last_finished_at: string | null; pending_count: number;
  /** failed jobs finished since the start of this month */
  failed_this_month: number;
  /** error of the most recent finished job (null when it ended cleanly) */
  last_error: string | null;
  /** the most recent job failed because the API refused the configured key */
  key_rejected: boolean;
  month: { lookups: number; input_tokens: number; output_tokens: number; searches: number; est_cost_usd: number };
}

export interface SpecSuggestion {
  id: string; model_id: string; make: string; model: string; field: string;
  value: string; unit: string | null; current_value: string | null;
  source_url: string; quote: string;
  status: 'pending' | 'applied' | 'approved' | 'rejected' | 'reverted';
  created_at: string; decided_at: string | null;
}

export interface SpecBulkResult {
  id: string; ok: boolean; error: string | null;
  make: string | null; model: string | null; field: string | null; value: string | null;
}

export interface SpecLookupDev {
  model: string; effort: AiLookupEffort;
  key_set: boolean; key_last4: string | null; worker_status: string; worker_heartbeat_at: string | null;
}

export async function getSpecLookupStatus(): Promise<SpecLookupStatus> {
  const resp = await apiFetch('/spec-lookup/status');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function queueSpecLookup(modelIds?: string[]): Promise<{
  queued: number; skipped: { id: string; reason: string }[]; reason?: 'no_fields_enabled';
}> {
  const resp = await apiFetch('/spec-lookup/queue', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(modelIds ? { model_ids: modelIds } : {}),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listSpecSuggestions(status: 'pending' | 'applied' | 'all', modelId?: string): Promise<SpecSuggestion[]> {
  const params = new URLSearchParams({ status });
  if (modelId) params.set('model_id', modelId);
  const resp = await apiFetch(`/spec-lookup/suggestions?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function actOnSpecSuggestion(id: string, action: 'approve' | 'reject' | 'undo'): Promise<SpecSuggestion> {
  const resp = await apiFetch(`/spec-lookup/suggestions/${id}/${action}`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function bulkSpecSuggestions(ids: string[], action: 'approve' | 'reject'): Promise<{ results: SpecBulkResult[] }> {
  const resp = await apiFetch('/spec-lookup/suggestions/bulk', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids, action }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getSpecLookupDev(): Promise<SpecLookupDev> {
  const resp = await apiFetch('/spec-lookup/dev');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function testSpecLookup(): Promise<{ ok: boolean; latency_ms: number | null; error: string | null }> {
  const resp = await apiFetch('/spec-lookup/dev/test', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── notification groups ─────────────────────────────────────────────
 * Mirrors api/src/serversherpa/api/schemas.py's Notification*Out shapes.
 * A group is a name, a description, Active/Paused and its members: it decides
 * nothing about what anyone gets, so it carries no delivery settings and no
 * categories (the API refuses a body that sends either). */

export interface NotificationGroup {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  member_count: number;
  created_at: string;
}

/** A person on a group's list. What they can be reached on is the recipients
 *  picker's business (NotificationRecipient), not the member's. */
export interface NotificationMember {
  person_id: string;
  display_name: string;
  job_title: string | null;
  avatar_url: string | null;
  email: string | null;
  phone: string | null;
  has_account: boolean;
  added_at: string;
}

export interface NotificationGroupDetail extends NotificationGroup {
  members: NotificationMember[];
}

export interface NotificationRecipient {
  person_id: string;
  display_name: string;
  job_title: string | null;
  avatar_url: string | null;
  email: string | null;
  phone: string | null;
  has_account: boolean;
  can_email: boolean;
  can_text: boolean;
  can_push: boolean;
  can_web: boolean;
}

export interface NotificationGroupCreateIn {
  name: string;
  description?: string;
}

/** All fields optional so a caller can send a partial patch. */
export interface NotificationGroupPatchIn {
  name?: string;
  description?: string;
  enabled?: boolean;
}

export async function listNotificationGroups(): Promise<NotificationGroup[]> {
  const resp = await apiFetch('/notifications/groups');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createNotificationGroup(
  body: NotificationGroupCreateIn,
): Promise<NotificationGroup> {
  const resp = await apiFetch('/notifications/groups', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getNotificationGroup(id: string): Promise<NotificationGroupDetail> {
  const resp = await apiFetch(`/notifications/groups/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateNotificationGroup(
  id: string, body: NotificationGroupPatchIn,
): Promise<NotificationGroup> {
  const resp = await apiFetch(`/notifications/groups/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteNotificationGroup(id: string): Promise<void> {
  const resp = await apiFetch(`/notifications/groups/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function addNotificationMember(
  groupId: string, personId: string,
): Promise<NotificationMember> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/members`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ person_id: personId }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function removeNotificationMember(
  groupId: string, personId: string,
): Promise<void> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/members/${personId}`,
    { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listNotificationRecipients(): Promise<NotificationRecipient[]> {
  const resp = await apiFetch('/notifications/recipients');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── notification groups: self-service (My groups / Join a group) ────
 * Mirrors api/src/serversherpa/api/schemas.py's MyNotificationGroupOut /
 * MembershipRequestOut — the /auth/me self-service endpoints (any
 * signed-in person) and the /notifications/requests approval endpoints
 * (gated notifications:change). */

export interface MyPendingRequest {
  id: string;
  action: string; // 'join' | 'leave'
  note: string;
  created_at: string;
}

export interface MyNotificationGroup {
  id: string;
  name: string;
  description: string;
  member_count: number;
  is_member: boolean;
  pending_request: MyPendingRequest | null;
}

export interface MembershipRequest {
  id: string;
  group_id: string;
  group_name: string;
  person_id: string;
  person_name: string;
  action: string; // 'join' | 'leave'
  status: string;
  note: string;
  decided_by_name: string | null;
  decided_at: string | null;
  decision_note: string;
  created_at: string;
}

export async function listMyNotificationGroups(q = ''): Promise<MyNotificationGroup[]> {
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  const resp = await apiFetch(`/auth/me/notification-groups?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function requestGroupMembership(
  groupId: string, action: 'join' | 'leave', note = '',
): Promise<MembershipRequest> {
  const resp = await apiFetch(`/auth/me/notification-groups/${groupId}/requests`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, note }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function cancelMembershipRequest(id: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/notification-groups/requests/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function listMembershipRequests(status = 'pending'): Promise<MembershipRequest[]> {
  const resp = await apiFetch(`/notifications/requests?status=${encodeURIComponent(status)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function approveMembershipRequest(id: string, note = ''): Promise<MembershipRequest> {
  const resp = await apiFetch(`/notifications/requests/${id}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function rejectMembershipRequest(id: string, note = ''): Promise<MembershipRequest> {
  const resp = await apiFetch(`/notifications/requests/${id}/reject`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── status rules ─────────────────────────────────────────────────── */

export interface StatusRuleCondition { field: string; operator: string; value: string | null }
export interface StatusRuleAction { action_type: string; params: Record<string, unknown> }
/** `names`: the name of each person and notification group the rule's Send a notification action
 *  chooses, by id, for a viewer who may not list them. An id with no name is not in it. */
export interface StatusRule {
  id: string; name: string; description: string;
  trigger_status: string; trigger_match_type: string;
  priority: number; enabled: boolean;
  conditions: StatusRuleCondition[]; actions: StatusRuleAction[];
  names: Record<string, string>;
  created_at: string; updated_at: string;
}
export interface StatusRuleIn {
  name: string; description: string; trigger_status: string;
  trigger_match_type: string; priority: number; enabled: boolean;
  conditions: StatusRuleCondition[]; actions: StatusRuleAction[];
}
export interface SchemaOption { value: string; label: string; color?: string }
export interface RuleSchemaOperator { key: string; label: string; needs_value: boolean }
/** `nullable`: a yes/no field whose value can also be empty (unknown), so is null / is not null
 *  mean something on it. Absent reads as false (older payloads). */
export interface RuleSchemaField {
  key: string; label: string; type: string; options?: SchemaOption[]; nullable?: boolean;
}
/** What an action's parameter holds. `status` is one of the vocabulary's keys and `choice` one of
 *  a few strings (both carry `options`), `bool` a yes/no, and `people` and `groups` lists of
 *  person ids and notification group ids (the Send a notification action's). */
export type RuleParamType = 'status' | 'choice' | 'bool' | 'people' | 'groups';
export interface RuleSchemaParam { name: string; type: RuleParamType; options?: (string | SchemaOption)[] }
export interface RuleSchemaAction { key: string; label: string; params: RuleSchemaParam[] }
export interface StatusRuleSchema {
  trigger_statuses: SchemaOption[]; match_types: SchemaOption[];
  operators: RuleSchemaOperator[]; condition_fields: RuleSchemaField[];
  actions: RuleSchemaAction[]; sites: SchemaOption[];
}
export interface StatusRuleExecution {
  id: number; rule_id: string | null; rule_name: string;
  processed_scan_id: string | null; conditions_met: boolean;
  /** What the scan matched and how (match_type, matched_on, the entity's id/name/tags);
   *  null on executions logged before the engine recorded it. */
  match: Record<string, unknown> | null;
  actions_applied: { action_type: string; applied: boolean; reason?: string }[];
  error: string | null; executed_at: string; duration_ms: number;
  scanned_value: string | null; scan_status: string | null;
  /** Set when the execution came from a Developer › Reprocess scans job. */
  reprocess_job_id: string | null;
}
export interface StatusRuleExecStat {
  rule_id: string; run_count: number; met_count: number;
  last_run_at: string | null; avg_duration_ms: number | null;
}

export async function listStatusRules(): Promise<StatusRule[]> {
  const resp = await apiFetch('/status-rules');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createStatusRule(body: StatusRuleIn): Promise<StatusRule> {
  const resp = await apiFetch('/status-rules', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateStatusRule(id: string, body: StatusRuleIn): Promise<StatusRule> {
  const resp = await apiFetch(`/status-rules/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function toggleStatusRule(id: string, enabled: boolean): Promise<StatusRule> {
  const resp = await apiFetch(`/status-rules/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteStatusRule(id: string): Promise<void> {
  const resp = await apiFetch(`/status-rules/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function getStatusRuleSchema(): Promise<StatusRuleSchema> {
  const resp = await apiFetch('/status-rules/schema');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listStatusRuleExecutions(
  params: { ruleId?: string; limit?: number; offset?: number },
): Promise<StatusRuleExecution[]> {
  const qs = new URLSearchParams();
  if (params.ruleId != null) qs.set('rule_id', params.ruleId);
  if (params.limit != null) qs.set('limit', String(params.limit));
  if (params.offset != null) qs.set('offset', String(params.offset));
  const query = qs.toString();
  const resp = await apiFetch(`/status-rules/executions${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getStatusRuleExecStats(): Promise<StatusRuleExecStat[]> {
  const resp = await apiFetch('/status-rules/executions/stats');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── devices ───────────────────────────────────────────────────────── */

export interface DeviceItem {
  id: string; device_type: string; name: string;
  serial: string | null; mac: string | null;
  site_id: string | null; site_name: string | null;
  wan_ip: string | null; lan_ip: string | null;
  uptime_seconds: number | null; last_seen_at: string | null;
  raw_info: Record<string, unknown>; registered_at: string;
  vpn_status: string | null; token_expires_at: string | null;
  connected_count: number;
  model: string | null; antennas_connected: number | null;
  connection_type: string | null;
  scan_status: string | null; scan_status_label: string | null;
  scan_status_color: string | null;
  tags_read_24h: number;
  /** Fixed readers only (null otherwise): maker, derived status, antenna count. */
  make?: string | null;
  reader_status?: 'reading' | 'standby' | 'offline' | null;
  antennas_total?: number | null;
  version: string | null; sub_type: string | null;
  current_initiative_id: string | null; current_initiative_name: string | null;
  session_person_id: string | null; session_person_name: string | null;
  session_login_method: string | null; session_started_at: string | null;
  station_type?: 'label' | 'rfid' | 'timeclock' | 'dock' | null;
  rfid_reader?: DeviceRfidReader | null;
  /** Clear Setup pending since (null = nothing pending) and who asked. */
  setup_clear_requested_at: string | null; setup_clear_requested_by_name: string | null;
  /** Router agent (optional so non-router fixtures stay valid): NULL/absent
   *  approval_state = not an agent router. */
  approval_state?: 'pending' | 'approved' | 'revoked' | null;
  approved_at?: string | null; approved_by_name?: string | null;
  secret_mismatch?: boolean; agent_source_ip?: string | null;
}

export interface DeviceRfidReader {
  ip: string; serial: string | null; model: string | null;
  versions: Record<string, string> | null; paired_at: string | null;
}

export async function listDevices(deviceType?: string): Promise<DeviceItem[]> {
  const qs = new URLSearchParams();
  if (deviceType) qs.set('device_type', deviceType);
  const query = qs.toString();
  const resp = await apiFetch(`/devices${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface DeviceWrite {
  name?: string; sub_type?: string | null; mac?: string | null;
  lan_ip?: string | null; version?: string | null; site_id?: string | null;
  current_initiative_id?: string | null; scan_status?: string | null;
}

export async function createDevice(
  body: DeviceWrite & { device_type: string; name: string },
): Promise<DeviceItem> {
  const resp = await apiFetch('/devices', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function patchDevice(id: string, body: DeviceWrite): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function registerDevice(id: string, days: number): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ days }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deregisterDevice(id: string): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/deregister`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Queue a Clear Setup for a kiosk; it applies on the kiosk's next check-in. */
export async function requestClearSetup(id: string): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/clear-setup`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Withdraw a pending Clear Setup (a no-op when none is pending). */
export async function cancelClearSetup(id: string): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/clear-setup/cancel`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Start storing an agent router's reports (also promotes a changed secret). */
export async function approveRouter(id: string): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/approve`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Stop storing an agent router's reports (the inbox's Reject, too). */
export async function revokeRouter(id: string): Promise<DeviceItem> {
  const resp = await apiFetch(`/devices/${id}/revoke`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteDevice(id: string): Promise<void> {
  const resp = await apiFetch(`/devices/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** One kiosk in a clear-offline preview or result. `registration` is
 *  reported for information only — the match rule is silence alone — so any
 *  of its three values can appear on a cleared row or a skipped one. Mirrors
 *  ClearOfflineKioskItem in api/src/serversherpa/api/schemas.py. */
export interface ClearOfflineKioskItem {
  id: string;
  name: string;
  sub_type: string | null;
  registration: 'unregistered' | 'expired' | 'registered';
  last_seen_at: string | null;
}

/** `kiosks` is what WOULD be deleted on a dry run and what WAS deleted on a
 *  confirm — never both at once, so a caller reporting the outcome reads this
 *  same field back off the confirm response rather than trusting the preview.
 *  `skipped` is empty on a dry run; on a confirm it holds ids that no longer
 *  match the rule. `not_found` counts confirmed ids that matched no kiosk at
 *  all, so len(kiosks) + len(skipped) + not_found reconciles with what the
 *  operator approved. */
export interface ClearOfflineKiosksOut {
  dry_run: boolean;
  kiosks: ClearOfflineKioskItem[];
  skipped: ClearOfflineKioskItem[];
  not_found: number;
}

/** Both the preview and the delete are POSTs, so read-only maintenance mode
 *  rejects the dry run too (423) — callers must handle a failed preview. */
export async function clearOfflineKiosks(
  body: { dry_run: boolean; ids?: string[] },
): Promise<ClearOfflineKiosksOut> {
  const resp = await apiFetch('/devices/kiosks/clear-offline', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface DeviceLease {
  id: string; mac: string; ip: string | null; hostname: string | null;
  reserved: boolean; up: boolean; last_seen_at: string | null;
}

export async function listDeviceLeases(deviceId: string): Promise<DeviceLease[]> {
  const resp = await apiFetch(`/devices/${deviceId}/leases`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── kiosk details page: config, scan type, history, sounds ──────── */

/** A kiosk's whole settings document (`schema: 1`). Sections the portal
 *  doesn't know are kept as-is, so it stays an open record; the typed
 *  sections live in lib/kioskConfig.ts. Mirrors DEFAULT_CONFIG in
 *  api/src/serversherpa/services/kiosk_config.py. */
export type KioskConfigDoc = Record<string, unknown>;

export type KioskSyncState = 'in_sync' | 'pending' | 'waiting_first_report';

export interface DeviceSetup {
  initiative_id: string | null; initiative_name: string | null;
  site_id: string | null; site_name: string | null;
  site_role: 'source' | 'destination' | null;
  station_type: 'label' | 'rfid' | 'timeclock' | 'dock' | null;
  scan_status: string | null; scan_status_label: string | null;
}

export interface ScanTypeOption { key: string; label: string; color: string | null }

/** GET /devices/{id}: a list row plus the config, sync and setup fields. */
export interface DeviceDetail extends DeviceItem {
  config: KioskConfigDoc | null;
  config_version: number;
  config_changed_at: string | null;
  config_source: 'kiosk' | 'portal' | null;
  config_changed_by_name: string | null;
  config_reported_at: string | null;
  config_applied_version: number | null;
  /** null for a device that isn't a kiosk. */
  sync_state: KioskSyncState | null;
  setup: DeviceSetup;
  scan_type_options: ScanTypeOption[];
  /** Biometric sign-in: whose personal phone this is (null when nobody's),
   *  and whether that person's fingerprint key on it is live. Optional so
   *  older fixtures stay valid. */
  personal_person?: PersonalPerson | null;
  personal_biometric?: PersonalBiometric | null;
  /** Whether that person's phone has a push registration on this device.
   *  Optional so older fixtures stay valid. */
  push_registered?: boolean;
  /** A Label, RFID, Dock or Time Clock station, or a kiosk holding a station key:
   *  never anyone's personal phone. Optional so older fixtures stay valid. */
  shared_station?: boolean;
  /** A Time Clock station: the only station that signs in with a fingerprint
   *  key, so its assigned person's key shows and can be forgotten. Optional so
   *  older fixtures stay valid. */
  fingerprint_station?: boolean;
}

export interface PersonalPerson { id: string; display_name: string }
export interface PersonalBiometric { on: boolean; renews_at: string | null }

export interface DeviceConfigHistoryItem {
  at: string;
  source: 'kiosk' | 'portal' | null;
  version: number | null;
  by_name: string | null;
  changes: Record<string, { from: unknown; to: unknown }>;
}

export interface KioskSoundItem {
  id: string; name: string; content_type: string; size: number;
  created_at: string; uploaded_by_name: string | null; in_use: boolean;
}

export async function getDevice(id: string): Promise<DeviceDetail> {
  const resp = await apiFetch(`/devices/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** PUT the WHOLE document. A 422 carries `detail.field` (dotted, e.g.
 *  `appearance.flash_ms`) and `detail.message`. */
const expectedQs = (v?: number) => (v === undefined ? '' : `?expected_version=${v}`);

/** `expectedVersion`: the config_version the editor was built on. A stale one
 *  is 409 `config_changed` (detail.config_version is the current one) and
 *  nothing is stored, so a slow editor can't revert a newer kiosk change. */
export async function putDeviceConfig(
  id: string, config: KioskConfigDoc, expectedVersion?: number,
): Promise<DeviceDetail> {
  const resp = await apiFetch(`/devices/${id}/config${expectedQs(expectedVersion)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function resetDeviceConfig(id: string, expectedVersion?: number): Promise<DeviceDetail> {
  const resp = await apiFetch(`/devices/${id}/config/reset${expectedQs(expectedVersion)}`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function setDeviceScanType(id: string, scanStatus: string): Promise<DeviceDetail> {
  const resp = await apiFetch(`/devices/${id}/scan-type`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scan_status: scanStatus }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One person the Personal device picker may offer (GET
 *  /devices/{id}/personal-candidates): only people the PUT accepts. */
export interface PersonalCandidate { person_id: string; display_name: string; login_email: string }

/** How many people one candidates answer holds (the server's cap). */
export const PERSONAL_CANDIDATE_LIMIT = 50;

/** The people this kiosk can be the personal phone of, natural-sorted by
 *  name, at most PERSONAL_CANDIDATE_LIMIT; `q` searches name and email. */
export async function listPersonalCandidates(id: string, q = ''): Promise<PersonalCandidate[]> {
  const term = q.trim();
  const qs = term ? `?${new URLSearchParams({ q: term })}` : '';
  const resp = await apiFetch(`/devices/${id}/personal-candidates${qs}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Make the kiosk someone's personal phone, or clear it with null. Refused
 *  with 422 `not_eligible` + `detail.reason` (shared_station, no_account,
 *  account_disabled, no_kiosk_view, move_identity). Changing or clearing
 *  revokes the device's live biometric key. */
export async function setDevicePersonal(id: string, personId: string | null): Promise<DeviceDetail> {
  const resp = await apiFetch(`/devices/${id}/personal`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ person_id: personId }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Forget fingerprint: revoke the live biometric key on this kiosk (the
 *  personal assignment stays). Nothing to forget is still a 204. */
export async function forgetDeviceBiometric(id: string): Promise<void> {
  const resp = await apiFetch(`/devices/${id}/biometric`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function getDeviceConfigHistory(id: string): Promise<DeviceConfigHistoryItem[]> {
  const resp = await apiFetch(`/devices/${id}/config/history`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listKioskSounds(): Promise<KioskSoundItem[]> {
  const resp = await apiFetch('/kiosk-sounds');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function uploadKioskSound(
  file: File,
): Promise<{ id: string; name: string; content_type: string; size: number }> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  // no Content-Type header — the browser sets the multipart boundary
  const resp = await apiFetch('/kiosk-sounds', { method: 'POST', body: fd });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The uploaded sound's bytes, fetched with the bearer token for Play. */
export async function getKioskSoundBlob(id: string): Promise<Blob> {
  const resp = await apiFetch(`/kiosk-sounds/${id}/file`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.blob();
}

/* ── kiosk pairing — the phone side of the kiosk's "Link with phone" ─ */

export type PairStatus = 'pending' | 'approved' | 'denied' | 'expired';

export interface PairInfo {
  code: string;
  kiosk_name: string;
  serial: string;
  status: PairStatus;
  expires_at: string;
}

export async function getPairInfo(code: string): Promise<PairInfo> {
  const resp = await apiFetch(`/kiosk/pair/${encodeURIComponent(code)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function approvePair(code: string): Promise<void> {
  const resp = await apiFetch(`/kiosk/pair/${encodeURIComponent(code)}/approve`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function denyPair(code: string): Promise<void> {
  const resp = await apiFetch(`/kiosk/pair/${encodeURIComponent(code)}/deny`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

// ── Labels ───────────────────────────────────────────────────────────

export interface LabelVocab {
  kind: string; key: string; label: string; description: string;
  meta: Record<string, unknown>; sort_order: number; is_active: boolean;
  usage_count: number | null;
}

export interface LabelPlaceholder {
  key: string; label: string; description: string; sample_value: string;
  applies_to: string[]; sort_order: number; is_active: boolean;
  usage_count: number | null;
}

/** V2's `label_generation_code` port: position→token splits (1-based,
 *  applied to the raw destination/source location string split on ".")
 *  plus per-token length limits. Position/limit keys are strings on the
 *  wire (JSON object keys); see `lib/generateLabels.ts` for the editor's
 *  row-based form and its validation. */
export interface LabelGenerationRules {
  destination?: Record<string, string>;
  source?: Record<string, string>;
  length_limits?: Record<string, number>;
}

export interface LabelTemplate {
  id: string; name: string; description: string; label_type: string;
  size_key: string; dpi_key: string; language_key: string;
  kind: 'design' | 'code'; design: Record<string, unknown> | null;
  code: string | null; version: number; is_active: boolean;
  site_ids: string[];
  // Optional so existing fixtures/tests predating this field (which the
  // API always sends, defaulting to `{}`) don't need updating.
  generation_rules?: LabelGenerationRules;
  created_at: string; updated_at: string;
  // The label builder's tree (api labels/templates_tree.py), optional so
  // fixtures predating it still type: a parent is schema_version 2 with no
  // parent_id and owns `dpis` and `samples`; a child names its parent and
  // is version v<generated_from_version>.<child_edits>.
  parent_id?: string | null;
  schema_version?: number;
  samples?: Record<string, string>;
  dpis?: string[];
  generated_from_version?: number | null;
  child_edits?: number;
  customized?: boolean;
  is_old?: boolean;
}

/** PATCH / restore: the saved template, and the parent's customized
 *  children this or an earlier save left out of date. */
export interface LabelTemplateSaved extends LabelTemplate {
  out_of_date?: string[];
}

/** A DPI child in the tree; `out_of_date`: customized, and the parent has
 *  saved past the version it was generated from. */
export interface LabelTemplateChild extends LabelTemplate {
  out_of_date: boolean;
}

/** GET /labels/templates/tree: a top-level template — a builder parent with
 *  its DPI children (current and Old), or an older single row. */
export interface LabelTemplateTreeNode extends LabelTemplate {
  family: string;
  children: LabelTemplateChild[];
}

/** One saved state of a template; `label` reads v7 or v7.2. */
export interface LabelTemplateVersion {
  version: number; child_edits: number; label: string; summary: string; note: string;
  created_by: string | null; created_by_name: string | null; created_at: string;
}

export interface LabelTemplateVersionDetail extends LabelTemplateVersion {
  design: Record<string, unknown> | null; code: string | null; samples: Record<string, string>;
}

/** v7, or v7.2 for a child's second hand edit on parent v7. */
export function templateVersionLabel(t: Pick<LabelTemplate, 'version' | 'parent_id' | 'generated_from_version' | 'child_edits'>): string {
  if (!t.parent_id) return `v${t.version}`;
  const base = t.generated_from_version ?? 0;
  return t.child_edits ? `v${base}.${t.child_edits}` : `v${base}`;
}

export async function listLabelVocab(kind?: string): Promise<LabelVocab[]> {
  const resp = await apiFetch(kind ? `/labels/vocab?kind=${kind}` : '/labels/vocab');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createLabelVocab(
  body: Record<string, unknown>,
): Promise<LabelVocab> {
  const resp = await apiFetch('/labels/vocab', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateLabelVocab(
  kind: string, key: string, body: Record<string, unknown>,
): Promise<LabelVocab> {
  const resp = await apiFetch(`/labels/vocab/${kind}/${key}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listLabelPlaceholders(): Promise<LabelPlaceholder[]> {
  const resp = await apiFetch('/labels/placeholders');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createLabelPlaceholder(
  body: Record<string, unknown>,
): Promise<LabelPlaceholder> {
  const resp = await apiFetch('/labels/placeholders', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateLabelPlaceholder(
  key: string, body: Record<string, unknown>,
): Promise<LabelPlaceholder> {
  const resp = await apiFetch(`/labels/placeholders/${key}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listLabelTemplates(): Promise<LabelTemplate[]> {
  const resp = await apiFetch('/labels/templates');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getLabelTemplate(id: string): Promise<LabelTemplate> {
  const resp = await apiFetch(`/labels/templates/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createLabelTemplate(
  body: Record<string, unknown>,
): Promise<LabelTemplate> {
  const resp = await apiFetch('/labels/templates', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateLabelTemplate(
  id: string, body: Record<string, unknown>,
): Promise<LabelTemplateSaved> {
  const resp = await apiFetch(`/labels/templates/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Deactivates a template. DELETE on a template is now the real,
 *  typed-name delete, so deactivation has its own route. */
export async function deleteLabelTemplate(id: string): Promise<void> {
  const resp = await apiFetch(`/labels/templates/${id}/deactivate`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Turns a top-level template on (a parent with its current children).
 *  422 `active_conflict` (`names`) while another active template prints
 *  the same family, type and DPI: Replace… swaps them instead. A DPI child
 *  follows its parent (409 `child_follows_parent`). */
export async function activateLabelTemplate(id: string): Promise<LabelTemplate> {
  const resp = await apiFetch(`/labels/templates/${encodeURIComponent(id)}/activate`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function convertLabelTemplate(id: string): Promise<LabelTemplate> {
  const resp = await apiFetch(`/labels/templates/${id}/convert-to-code`, {
    method: 'POST',
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── the label builder's template tree: versions, clone, Replace…, delete ──

async function labelTemplatePost<T>(path: string, body?: unknown): Promise<T> {
  const resp = await apiFetch(path, body === undefined ? { method: 'POST' } : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

const templatePath = (id: string) => `/labels/templates/${encodeURIComponent(id)}`;
const versionPath = (id: string, version: number, childEdits: number) =>
  `${templatePath(id)}/versions/${version}/${childEdits}`;

export async function listLabelTemplateTree(): Promise<LabelTemplateTreeNode[]> {
  const resp = await apiFetch('/labels/templates/tree');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One line per save, newest first. */
export async function listLabelTemplateVersions(id: string): Promise<LabelTemplateVersion[]> {
  const resp = await apiFetch(`${templatePath(id)}/versions`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getLabelTemplateVersion(
  id: string, version: number, childEdits: number,
): Promise<LabelTemplateVersionDetail> {
  const resp = await apiFetch(versionPath(id, version, childEdits));
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The author's note on a version, added after the save. */
export async function noteLabelTemplateVersion(
  id: string, version: number, childEdits: number, note: string,
): Promise<LabelTemplateVersionDetail> {
  const resp = await apiFetch(versionPath(id, version, childEdits), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Saves an older version again as the next one. */
export async function restoreLabelTemplateVersion(
  id: string, version: number, childEdits: number,
): Promise<LabelTemplateSaved> {
  return labelTemplatePost(`${versionPath(id, version, childEdits)}/restore`);
}

/** A new, inactive template named `name`: design, samples, sites and (for a
 *  parent) its current children. */
export async function cloneLabelTemplate(id: string, name: string): Promise<LabelTemplate> {
  return labelTemplatePost(`${templatePath(id)}/clone`, { name });
}

/** A customized child gives way to a fresh one from its parent; it stays
 *  nested, inactive, as "… Old". Returns the fresh child. */
export async function updateLabelTemplateFromParent(id: string): Promise<LabelTemplate> {
  return labelTemplatePost(`${templatePath(id)}/update-from-parent`);
}

/** Replace…: deactivates `oldIds` and activates this template in one step. */
export async function replaceLabelTemplates(id: string, oldIds: string[]): Promise<LabelTemplate> {
  return labelTemplatePost(`${templatePath(id)}/replace`, { old_template_ids: oldIds });
}

/** Add DPI: brings a deleted DPI child back, generated from the parent. */
export async function addLabelTemplateDpi(id: string, dpi: string): Promise<LabelTemplate> {
  return labelTemplatePost(`${templatePath(id)}/dpis`, { dpi });
}

export interface LabelTemplateDeleteSummary {
  children: string[];
  generated_labels: number;
  /** The DPIs the delete leaves with no active Generic Rack and RU (Top),
   *  the fallback moves without their own Top template print from. */
  fallback_dpis_lost: string[];
}

/** What POST …/deactivate would turn off (names, natural order) and the
 *  DPIs it would leave with no active Generic Rack and RU (Top). */
export interface LabelTemplateDeactivateSummary { rows: string[]; fallback_dpis_lost: string[] }

/** A child follows its parent: 409 `child_follows_parent`. */
export async function getLabelTemplateDeactivateSummary(id: string): Promise<LabelTemplateDeactivateSummary> {
  const resp = await apiFetch(`${templatePath(id)}/deactivate-summary`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getLabelTemplateDeleteSummary(id: string): Promise<LabelTemplateDeleteSummary> {
  const resp = await apiFetch(`${templatePath(id)}/delete-summary`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Deletes for real: a DPI child alone, or a top-level template (with its
 *  children and generated labels) when `typedName` is exactly its name. */
export async function deleteLabelTemplateForGood(id: string, typedName?: string): Promise<void> {
  const resp = await apiFetch(templatePath(id), typedName === undefined ? { method: 'DELETE' } : {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ typed_name: typedName }),
  });
  if (!resp.ok) throw await errorFrom(resp);
}

// ── Label builder fields (the field panel, Load from asset…) ─────────

/** One field the builder offers (api labels/fields.py `FIELD_GROUPS`). */
export interface LabelFieldDef {
  key: string; label: string; kind: 'text' | 'number' | 'date'; mock: string;
}

export interface LabelFieldGroup {
  key: string; label: string; label_types: string[]; fields: LabelFieldDef[];
}

/** The groups a template of one label type offers, and every From-To
 *  header seen across moves (each is a field keyed `ft:<header>`). */
export interface LabelFields { groups: LabelFieldGroup[]; ft_headers: string[] }

export async function listLabelFields(labelType?: string): Promise<LabelFields> {
  const resp = await apiFetch(labelType
    ? `/labels/fields?label_type=${encodeURIComponent(labelType)}` : '/labels/fields');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /labels/sample-values: one roster asset's field values, {key: text}
 *  for every catalog key plus `ft:<header>` for each From-To column, as its
 *  label prints them (the kiosk sync's values). 404 `initiative_not_found`,
 *  `asset_not_on_move`. */
export async function loadSampleAsset(initiativeId: string, assetId: string): Promise<Record<string, string>> {
  const q = new URLSearchParams({ initiative_id: initiativeId, asset_id: assetId });
  const resp = await apiFetch(`/labels/sample-values?${q.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /labels/sample-people: one staff member or worker Load from person…
 *  can pick. `company` is the one their badge names (Branding's for staff,
 *  a worker's partner), null when none. */
export interface SamplePerson {
  person_id: string; name: string; person_type: 'Staff' | 'Worker'; company: string | null;
  has_photo: boolean; has_logo: boolean;
}

/** Staff and workers whose first, last or preferred name holds every word
 *  of `q`, natural by name, at most `limit` (1-100); archived people and
 *  hidden move identities never appear. Rank 80 + labels:view. */
export async function searchSamplePeople(q: string, limit = 25): Promise<SamplePerson[]> {
  const params = new URLSearchParams({ q, limit: String(limit) });
  const resp = await apiFetch(`/labels/sample-people?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /labels/sample-person: one person's badge values, {key: text} for
 *  every person key ('' for a blank), and whether their badge has a photo
 *  and a logo. 404 `person_not_found`. Rank 80 + labels:view. */
export interface SamplePersonValues {
  person_id: string; values: Record<string, string>; has_photo: boolean; has_logo: boolean;
}

export async function loadSamplePerson(personId: string): Promise<SamplePersonValues> {
  const params = new URLSearchParams({ person_id: personId });
  const resp = await apiFetch(`/labels/sample-person?${params.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── Label font library (Labels → Printers › Install Fonts) ───────────

export interface LabelFontUsedBy { template_id: string; template_name: string }

/** A TrueType font admins uploaded once; `name` is the Zebra object name
 *  it installs under on the printer's E: drive. `family`/`weight` place it
 *  in a label builder family. A `resident` font is built into Zebra
 *  printers: it is never pushed to one and its bytes are never served
 *  (`size_bytes` is 0 until a copy is uploaded for its metrics). */
export interface LabelFont {
  id: string; name: string; display_name: string; size_bytes: number; content_type: string;
  uploaded_by: string | null; uploaded_by_name: string | null; created_at: string;
  used_by: LabelFontUsedBy[];
  family?: string | null; weight?: 'regular' | 'bold' | null;
  resident?: boolean; source_url?: string | null;
}

export async function listLabelFonts(): Promise<LabelFont[]> {
  const resp = await apiFetch('/labels/fonts');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function uploadLabelFont(file: File, name?: string): Promise<LabelFont> {
  const form = new FormData();
  form.set('file', file);
  if (name) form.set('name', name);
  const resp = await apiFetch('/labels/fonts', { method: 'POST', body: form });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteLabelFont(id: string): Promise<void> {
  const resp = await apiFetch(`/labels/fonts/${encodeURIComponent(id)}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** The TTF bytes, for pushing to a printer over WebUSB. */
export async function getLabelFontBytes(id: string): Promise<Uint8Array> {
  const resp = await apiFetch(`/labels/fonts/${encodeURIComponent(id)}/content`);
  if (!resp.ok) throw await errorFrom(resp);
  return new Uint8Array(await resp.arrayBuffer());
}

/** GET /labels/fonts/{id}/metrics: glyph metrics in font units for the
 *  builder canvas (labels/builder/metrics.ts FontMetrics). */
export interface LabelFontMetrics {
  unitsPerEm: number; ascent: number; descent: number; advances: Record<string, number>;
}

export async function getLabelFontMetrics(id: string): Promise<LabelFontMetrics> {
  const resp = await apiFetch(`/labels/fonts/${encodeURIComponent(id)}/metrics`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── Printer maintenance (Labels → Printers › Factory Reset) ──────────

/** POST /labels/printer-events body. The API forbids any other key (a 422
 *  would drop the audit row), so this is exactly its schema. The reset
 *  itself is browser-to-printer over WebUSB; this only leaves the trail.
 *  `printer_serial` is the WebUSB serial, null when the browser has none. */
export interface LabelPrinterEvent {
  event: 'factory_reset';
  outcome: 'completed' | 'failed';
  printer_model: string | null;
  printer_firmware: string | null;
  printer_serial: string | null;
  calibrated: boolean;
  failed_step: string | null;
  error: string | null;
}

/** Reports printer maintenance so it lands on /audit. Resolves to whether
 *  it was recorded and NEVER throws or rejects: the printer work already
 *  happened, so a server that is down or unreachable must not break the
 *  flow that is reporting it — the caller shows a "couldn't record this"
 *  line and carries on. (The kiosk's `postPrinterEvent`, minus the device.) */
export async function postLabelPrinterEvent(body: LabelPrinterEvent): Promise<boolean> {
  try {
    const resp = await apiFetch('/labels/printer-events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return resp.ok;
  } catch {
    return false;
  }
}

/** A design kind compiles `design` (any JSON object: a schema 1 design or
 *  the builder's schema 2 one); `samples` are a schema 2 design's sample
 *  values, printed over the portal's mock values for `label_type` (the
 *  template's: a key of another type prints blank, as on a real label). */
export async function compileLabel(body: {
  kind: 'design' | 'code';
  design?: object | null;
  code?: string | null;
  size_key: string; dpi_key: string; language_key: string;
  mode: 'placeholders' | 'sample';
  samples?: Record<string, string>;
  label_type?: string;
  /** "print" (the default): the real pictures; "placeholder": a placeholder
   *  for each image element (the printer preview: no picture goes to
   *  Labelary). */
  image_mode?: 'print' | 'placeholder';
}): Promise<{ code: string }> {
  const resp = await apiFetch('/labels/templates/compile', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** POST /labels/test-render: one printable template row (a DPI child, or an
 *  older single row) at its own DPI, filled with the portal's fixed sample
 *  values. The API refuses any other key in the body (a 422 list), so this
 *  sends exactly these two. Errors are `{ detail: { code } }`:
 *  `template_not_found`, `not_zpl`, `dpi_mismatch`, `template_unconvertible`. */
export async function renderTestLabel(templateId: string, dpiKey: string): Promise<{ zpl: string; template_name: string }> {
  const resp = await apiFetch('/labels/test-render', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_id: templateId, dpi_key: dpiKey }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── Label images (ID badges: the image element) ──────────────────────

/** POST /labels/images/raster: one image element's picture, prepped as the
 *  compiler preps it (labels/image_prep.py) — fitted to the element's
 *  `w_in` x `h_in` box at `dpi` by `fit`, turned by `rotation` — for the
 *  builder canvas to dither. A photo or logo is `person_id`'s, a static
 *  picture is `image_id`. */
export interface LabelImageRasterBody {
  source: 'photo' | 'logo' | 'static';
  image_id?: string;
  person_id?: string;
  w_in: number;
  h_in: number;
  dpi: number;
  fit: 'cover' | 'contain';
  rotation: 0 | 90 | 180 | 270;
}

/** 8-bit gray levels, row-major (0 black, 255 white), already turned. The
 *  size is the X-Raster-Width / X-Raster-Height headers' (the API exposes
 *  them over CORS), null if they can't be read: the caller knows the size
 *  it asked for. */
export interface LabelImageRaster { width: number | null; height: number | null; gray: Uint8Array }

function rasterSide(resp: Response, header: string): number | null {
  const v = resp.headers.get(header);
  const n = v === null ? NaN : Number(v);
  return Number.isInteger(n) && n >= 0 ? n : null;
}

/** null when there is no picture to draw (404 `no_image`: no sample
 *  person, a person with no photo or logo, a static image missing or
 *  deleted). Refusals are ApiErrors: 422 `bad_field`, `person_not_found`,
 *  `image_too_large` (past 4,000,000 dots), `unreadable_image`; 502
 *  `storage_unavailable`. Rank 80 + labels:view. */
export async function labelImageRaster(body: LabelImageRasterBody): Promise<LabelImageRaster | null> {
  const resp = await apiFetch('/labels/images/raster', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (resp.status === 204) return null;
  if (!resp.ok) {
    const err = await errorFrom(resp);
    if (err.status === 404 && err.code === 'no_image') return null;
    throw err;
  }
  return {
    width: rasterSide(resp, 'X-Raster-Width'),
    height: rasterSide(resp, 'X-Raster-Height'),
    gray: new Uint8Array(await resp.arrayBuffer()),
  };
}

/** A static picture in the label image library (`label_images`): the
 *  original as uploaded, its size in pixels. */
export interface LabelImage {
  id: string; name: string; width: number; height: number; mime: string; created_at: string;
}

export async function listLabelImages(): Promise<LabelImage[]> {
  const resp = await apiFetch('/labels/images');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** PNG, JPEG, WebP or GIF, 5 MiB at most; `name` defaults to the file's. */
export async function uploadLabelImage(file: File, name?: string): Promise<LabelImage> {
  const form = new FormData();
  form.set('file', file);
  if (name) form.set('name', name);
  const resp = await apiFetch('/labels/images', { method: 'POST', body: form });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A soft delete: a template still using it prints no picture there (an
 *  outlined box where Hide when empty is off) until another is picked. */
export async function deleteLabelImage(id: string): Promise<void> {
  const resp = await apiFetch(`/labels/images/${encodeURIComponent(id)}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** The printer-rendered preview (Labelary); `font_ids` are library fonts
 *  embedded ahead of the label so it renders in them. */
export async function previewZplRequest(body: {
  zpl: string; size_key: string; dpi_key: string; font_ids?: string[];
}): Promise<Blob> {
  const resp = await apiFetch('/labels/preview/zpl', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.blob();
}

// ── Generate Labels (worker-driven runs) ──────────────────────────────

export type LabelRunStatus = 'queued' | 'running' | 'completed' | 'failed' | 'canceled';

export interface LabelRunErrorDetail {
  item: string; label_type: string; type: string; message: string;
}

export interface LabelRun {
  id: string;
  initiative_id: string; initiative_name: string;
  label_types: string[];
  regenerate_existing: boolean;
  status: LabelRunStatus;
  cancel_requested: boolean;
  current_label_type: string | null;
  current_item: string | null;
  total: number; processed: number; generated: number; skipped: number; errors: number;
  error_summary: Record<string, number>;
  error_details: LabelRunErrorDetail[];
  error: string | null;
  requested_by: string; requested_by_name: string;
  notify: boolean;
  created_at: string; started_at: string | null; finished_at: string | null;
  progress_pct: number;
  // Optional so existing fixtures/tests predating this field (which the
  // API always sends, defaulting to `{}`) don't need updating — same
  // reasoning as `LabelTemplate.generation_rules`. Keyed by label type;
  // the runs list uses it to mark a chip "manual" when that run's
  // operator overrode (or hand-picked) that type's template.
  template_overrides?: Record<string, string>;
  /** The printer DPI the run generated for. Optional for the same reason
   *  as `template_overrides`; the API always sends it. */
  dpi_key?: string;
}

/** POST /labels/generate/runs — 404 `initiative_not_found`, 422
 *  `invalid_label_types`/`invalid_templates` (the latter's `err.detail`
 *  carries `problems: string[]` alongside `code`)/`invalid_dpi`, 409
 *  `run_active` (`err.detail` carries `run_id` alongside `code` for that
 *  one). */
export async function startLabelRun(body: {
  initiative_id: string; label_types: string[]; regenerate_existing: boolean; notify: boolean;
  /** The printer DPI to generate for (the server defaults to 300). */
  dpi_key?: string;
  /** Only the types the operator resolved themselves — an auto-matched
   *  type with no override never appears here. Omit entirely when empty
   *  rather than sending `{}`. */
  templates?: Record<string, string>;
}): Promise<LabelRun> {
  const resp = await apiFetch('/labels/generate/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listLabelRuns(
  params: { initiative_id?: string; limit?: number } = {},
): Promise<LabelRun[]> {
  const qs = new URLSearchParams();
  if (params.initiative_id) qs.set('initiative_id', params.initiative_id);
  if (params.limit != null) qs.set('limit', String(params.limit));
  const query = qs.toString();
  const resp = await apiFetch(`/labels/generate/runs${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getLabelRun(id: string): Promise<LabelRun> {
  const resp = await apiFetch(`/labels/generate/runs/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** A queued run flips straight to `canceled`; a running one finishes its
 *  current batch first. 409 when the run is no longer queued/running. */
export async function cancelLabelRun(id: string): Promise<LabelRun> {
  const resp = await apiFetch(`/labels/generate/runs/${id}/cancel`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One template Generate Labels' per-type template line can offer the
 *  operator instead of (or in addition to) the auto-match: `scope`
 *  `'site'`/`'global'` mirror `template`'s own scope values, and `'other'`
 *  is a template linked only to sites outside this initiative (never
 *  auto-matched, but still pickable — `site_names` names those sites). */
export interface LabelTemplateCandidate {
  id: string; name: string; version: number;
  scope: 'site' | 'global' | 'other'; site_names: string[];
}

export interface LabelGeneratePreviewType {
  key: string; label: string;
  /** The server's own auto-match — `null` when nothing on the
   *  site/global scopes resolved (including when `candidates` holds only
   *  `'other'`-scope entries, which are never auto-matched). */
  template: { id: string; name: string; version: number; scope: 'site' | 'global' } | null;
  /** Every template of this type the operator could pick instead — the
   *  Label types card's template line shows a chooser from this list
   *  whenever `template` is null but this isn't empty. */
  candidates: LabelTemplateCandidate[];
  current: number; stale: number;
}

export interface LabelGeneratePreview {
  initiative: {
    id: string; name: string; client_name: string | null; status: string;
    scheduled_start: string | null; source_name: string | null; destination_name: string | null;
    asset_count: number;
    /** Live (non-archived) containers on the initiative — what a container
     *  label type's run walks. The asset types label `asset_count` rows. */
    container_count: number;
  };
  types: LabelGeneratePreviewType[];
  active_run_id: string | null;
}

/** What a run at `dpiKey` would do: each type's templates at that DPI and
 *  its labels' counts at that DPI (the server defaults to 300). */
export async function getLabelGeneratePreview(
  initiativeId: string, dpiKey?: string,
): Promise<LabelGeneratePreview> {
  const qs = new URLSearchParams({ initiative_id: initiativeId });
  if (dpiKey) qs.set('dpi_key', dpiKey);
  const resp = await apiFetch(`/labels/generate/preview?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export interface GeneratedLabel {
  id: string; entity_type: 'asset' | 'container'; entity_id: string;
  // the human Asset ID (assets.legacy_id, a BigInteger) — not a UUID.
  asset_id: number | null; serial_number: string | null; name: string | null;
  label_type: string; template_name: string; template_version: number;
  dpi_key: string; generated_at: string; stale: boolean; code: string;
}

export async function listGeneratedLabels(params: {
  initiative_id?: string; label_type?: string; dpi_key?: string; limit?: number;
} = {}): Promise<GeneratedLabel[]> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== undefined) qs.set(k, String(v)); });
  const query = qs.toString();
  const resp = await apiFetch(`/labels/generated${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One row of a label bundle — `generated_labels` plus the template name,
 *  including the language/size/dpi keys the print page needs (a label
 *  compiled for a Brother printer must never be sent to a Zebra). */
export interface GeneratedLabelBundleItem {
  id: string; entity_type: 'asset' | 'container'; entity_id: string;
  template_id: string; template_name: string; template_version: number;
  language_key: string; size_key: string; dpi_key: string;
  stale: boolean; generated_at: string; code: string;
}

/** Every generated asset label of one type on one initiative, at every
 *  DPI it was generated for — the Print Labels page's print payload (it
 *  keeps the connected printer's DPI) and the unit its offline cache
 *  stores. */
export interface GeneratedLabelBundle {
  initiative_id: string; label_type: string; fetched_at: string;
  labels: GeneratedLabelBundleItem[];
}

export async function getGeneratedLabelBundle(
  initiativeId: string, labelType: string,
): Promise<GeneratedLabelBundle> {
  const qs = new URLSearchParams({ initiative_id: initiativeId, label_type: labelType });
  const resp = await apiFetch(`/labels/generated/bundle?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── People dashboard ──────────────────────────────────────────────────

export interface TimeDayStat { day: string; minutes: number }

export interface TimeStatsSummary {
  clocked_in: number; pending_entries: number; minutes_today: number;
  days: TimeDayStat[];
}

export interface PeopleFlowEvent {
  person_id: string; display_name: string; avatar_url: string | null;
  device_id: string; site_name: string | null; scanned_at: string;
}

export interface PeopleFlowOut {
  events: PeopleFlowEvent[];
  distinct_people_today: number;
  person_scans_today: number;
}

export async function getTimeStatsSummary(): Promise<TimeStatsSummary> {
  const resp = await apiFetch('/time/stats/summary');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getPeopleFlow(): Promise<PeopleFlowOut> {
  const resp = await apiFetch('/scans/people-flow');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── Client dashboard ──

export interface ClientActivityItem {
  id: string; scanned_at: string; asset_id: string; asset_name: string | null;
  serial_number: string | null; status: string | null;
  status_label: string | null; status_color: string;
  site_name: string | null; device_id: string;
}

export interface ClientActivityOut {
  events: ClientActivityItem[];
  activity_7d: number;
}

export async function getClientActivity(clientId: string): Promise<ClientActivityOut> {
  const resp = await apiFetch(`/clients/${clientId}/activity`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── AI assistant ─────────────────────────────────────────────────── */

export type AiChatMessage = { role: 'user' | 'assistant'; content: string };
export type AiNavigate = { page: string; id?: string | null };
export type AiChatOut = { reply: string; navigate: AiNavigate | null };

export async function aiChatRequest(
  messages: AiChatMessage[],
): Promise<AiChatOut> {
  const resp = await apiFetch('/ai/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messages }),
  });
  if (resp.status === 503) throw new Error('ai_offline');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── reports ──────────────────────────────────────────────────────── */

export type ReportRunStatus = 'queued' | 'running' | 'completed' | 'failed';

/** Definition options vary by report_type: Move Report's are all
 *  booleans (per-section toggles); Site & Move Survey's mixes a string
 *  (`company_name`) with three booleans — so this stays a loose
 *  `Record<string, unknown>` rather than `Record<string, boolean>`, and
 *  callers that know their type's shape narrow it themselves. */
export interface ReportDefinition {
  id: string; name: string; description: string; report_type: string;
  options: Record<string, unknown>; is_system: boolean; updated_at: string;
}

export interface ReportRun {
  id: string; definition_id: string; definition_name: string; report_type: string;
  // null when the run was generated without an initiative (e.g. a Site &
  // Move Survey run for a partner + manually chosen sites).
  initiative_id: string | null; initiative_name: string | null;
  options: Record<string, unknown>;
  status: ReportRunStatus; error: string | null;
  requested_by: string; requested_by_name: string; requested_rank: number; notify: boolean;
  filename: string | null; size_bytes: number | null;
  started_at: string | null; finished_at: string | null; created_at: string;
}

export async function listReportDefinitions(): Promise<ReportDefinition[]> {
  const resp = await apiFetch('/reports/definitions');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function cloneReportDefinition(id: string): Promise<ReportDefinition> {
  const resp = await apiFetch(`/reports/definitions/${id}/clone`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateReportDefinition(
  id: string, patch: { name?: string; description?: string; options?: Record<string, unknown> },
): Promise<ReportDefinition> {
  const resp = await apiFetch(`/reports/definitions/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteReportDefinition(id: string): Promise<void> {
  const resp = await apiFetch(`/reports/definitions/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function createReportRun(body: {
  definition_id: string; initiative_id: string | null; options: Record<string, unknown>; notify: boolean;
}): Promise<ReportRun> {
  const resp = await apiFetch('/reports/runs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /reports/site-move-survey/partners — logistics partners only. Partners
 *  no longer carry a survey template (it lives on the report definition
 *  instead, alongside the `report_asset` docx — see uploadAttachmentRequest);
 *  the run's Options screen decides template readiness from the definition's
 *  attachments, not from this list. */
export interface SurveyPartnerOption { id: string; name: string }

export async function listSurveyPartners(): Promise<SurveyPartnerOption[]> {
  const resp = await apiFetch('/reports/site-move-survey/partners');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listReportRuns(params: {
  status?: ReportRunStatus; report_type?: string; initiative_id?: string;
  before?: string; limit?: number;
} = {}): Promise<ReportRun[]> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== undefined) qs.set(k, String(v)); });
  const query = qs.toString();
  const resp = await apiFetch(`/reports/runs${query ? `?${query}` : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getReportRun(id: string): Promise<ReportRun> {
  const resp = await apiFetch(`/reports/runs/${id}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getReportRunDownloadUrl(id: string): Promise<string> {
  const resp = await apiFetch(`/reports/runs/${id}/download`);
  if (!resp.ok) throw await errorFrom(resp);
  return (await resp.json() as { url: string }).url;
}

export async function setReportRunNotify(id: string, notify: boolean): Promise<ReportRun> {
  const resp = await apiFetch(`/reports/runs/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ notify }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** One status column in the Move Scan History preview — `all`-mode
 *  order, with `in_pipeline` so the modal can derive both column
 *  modes (see `moveScanHistory.ts`'s `columnsForMode`) without a
 *  second request. */
export interface ScanHistoryPreviewStatus {
  key: string; label: string; color: string | null;
  in_pipeline: boolean; scan_count: number;
}

export interface ScanHistoryPreview {
  initiative: {
    id: string; name: string; client_name: string | null;
    scheduled_start: string | null;
    source_name: string | null; destination_name: string | null;
  };
  total_assets: number; scanned_assets: number; completed: number; completion_pct: number;
  last_scan_at: string | null;
  statuses: ScanHistoryPreviewStatus[];
}

export async function getScanHistoryPreview(initiativeId: string): Promise<ScanHistoryPreview> {
  const resp = await apiFetch(
    `/reports/move-scan-history/preview?initiative_id=${encodeURIComponent(initiativeId)}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** GET /reports/timesheet/preview — the Timesheet report's KPI tiles from
 *  the same gather a run uses. `too_many` replaces the numbers (all zero)
 *  when more entries match than the report can carry. 403
 *  `time_view_required` without time:view; 422 `bad_options` on bad input. */
export interface TimesheetPreview {
  entries: number; people: number; days: number;
  approved_minutes: number; pending_minutes: number; flagged_entries: number;
  too_many: boolean;
}

export async function getTimesheetPreview(params: {
  from: string; to: string; person_id?: string; initiative_id?: string;
  site_id?: string; statuses?: string[]; format?: 'xlsx' | 'pdf';
}): Promise<TimesheetPreview> {
  const qs = new URLSearchParams({ from: params.from, to: params.to });
  if (params.person_id) qs.set('person_id', params.person_id);
  if (params.initiative_id) qs.set('initiative_id', params.initiative_id);
  if (params.site_id) qs.set('site_id', params.site_id);
  if (params.statuses) qs.set('statuses', params.statuses.join(','));
  if (params.format) qs.set('format', params.format);
  const resp = await apiFetch(`/reports/timesheet/preview?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── in-app inbox ─────────────────────────────────────────────────── */

export interface InboxItem {
  id: string; kind: string; title: string; body: string; link: string | null;
  /** The category the item's kind belongs to; null for a kind the registry does not know. */
  category: NotificationCategory | null;
  payload: Record<string, unknown>; created_at: string; read_at: string | null;
}
/** `unread_count` is the person's overall live unread count whatever the filters;
 *  `total` counts the live rows matching `unread_only` and `category`. */
export interface Inbox {
  unread_count: number; items: InboxItem[]; next_cursor: string | null; total: number;
}

export async function listInbox(unreadOnly = false): Promise<Inbox> {
  const resp = await apiFetch(`/notifications/inbox${unreadOnly ? '?unread_only=true' : ''}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** What the /notifications page filters by (the paging itself is usePagedList's). */
export interface InboxPageQuery { category: NotificationCategory | null; unreadOnly: boolean }

const INBOX_PAGE_SIZE = 50;

/** One page of the inbox, newest first, for usePagedList (`items` become `rows`). */
export async function listInboxPage(
  params: PagedFetchParams<InboxPageQuery>, signal?: AbortSignal,
): Promise<PagedResponse<InboxItem>> {
  const qs = new URLSearchParams({ limit: String(INBOX_PAGE_SIZE) });
  if (params.cursor) qs.set('cursor', params.cursor);
  if (params.category) qs.set('category', params.category);
  if (params.unreadOnly) qs.set('unread_only', 'true');
  const resp = await apiFetch(`/notifications/inbox?${qs.toString()}`, { signal });
  if (!resp.ok) throw await errorFrom(resp);
  const body: Inbox = await resp.json();
  return { rows: body.items, next_cursor: body.next_cursor, total: body.total };
}

export async function markInboxRead(id: string): Promise<void> {
  const resp = await apiFetch(`/notifications/inbox/${id}/read`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function markAllInboxRead(): Promise<void> {
  const resp = await apiFetch('/notifications/inbox/read-all', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function markInboxUnread(id: string): Promise<void> {
  const resp = await apiFetch(`/notifications/inbox/${id}/unread`, { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Soft hide — the row keeps its dismissed_at server-side, it is not deleted. */
export async function hideInboxItem(id: string): Promise<void> {
  const resp = await apiFetch(`/notifications/inbox/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function clearReadInbox(): Promise<void> {
  const resp = await apiFetch('/notifications/inbox/clear-read', { method: 'POST' });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── delivery log + Check delivery (super admin and above) ───────────
 * Mirrors api/src/serversherpa/api/schemas.py DeliveryLogEntryOut,
 * DeliveryCheckOut (with DeliveryCheckSwitchesOut and DeliveryCheckScheduleOut)
 * and NotificationKindOut; every call below answers 403 under super admin
 * (global access, rank 80+). */

/** The delivery log's events (notifications/delivery_log.py EVENTS). */
export type DeliveryLogEvent =
  | 'inbox_written' | 'inbox_suppressed'
  | 'email_queued' | 'email_not_queued' | 'email_held' | 'email_summarized'
  | 'email_sent' | 'email_skipped' | 'email_retry' | 'email_failed'
  | 'push_queued' | 'push_not_queued' | 'push_sent' | 'push_dropped' | 'push_failed'
  | 'push_retry' | 'push_token_removed' | 'push_snoozed' | 'push_cleared';

/** One recorded decision with the names it points at. `event`, `channel`,
 *  `reason` and `category` are codes; one a newer API adds shows as itself.
 *  `detail` holds ids, codes and counts only (never an address or a body):
 *  inbox_suppressed, and email_not_queued for category_off or
 *  category_inbox_only → source (default / own: whether the switch that
 *  turned it down follows the company default or is the person's own);
 *  inbox_written, and inbox_suppressed for category_off, from the event sweep
 *  → via (the routes that reached the person: a sorted list of watch, direct,
 *  group:<id> and rule:<id>; a string on email_queued), events (the event ids)
 *  and names (the groups' and rules' names, by route); inbox_suppressed for
 *  no_access → events;
 *  email_queued → template, send_at, deferred, and for notification mail via
 *  (contact / login) plus critical, owner_copy and after_summary when true;
 *  for the summary email itself summary (true) and count; rows from before
 *  Phase 1 may also carry reason (quiet_hours / inactive_day) and groups
 *  (names) on a deferred email; email_held (reason: quiet_hours /
 *  inactive_day) → summary_at; email_summarized → nothing (its `outbox_id`
 *  is the summary email); email_sent → attempt; email_retry → attempt, error
 *  (exception class), smtp_code, next_attempt_at; email_failed → attempts,
 *  error, smtp_code; those three also carry test_inbox when true.
 *  `to_address` and `outbox_status` come from the outbox row. */
export interface DeliveryLogEntry {
  id: number;
  at: string;
  /** A DeliveryLogEvent, or a newer code (shown as itself). */
  event: string;
  channel: string;
  reason: string | null;
  kind: string | null;
  /** The registry label, or the kind / template itself when unregistered. */
  kind_label: string | null;
  category: string | null;
  detail: Record<string, unknown>;
  process: string | null;
  person_id: string | null;
  person_name: string | null;
  notification_id: string | null;
  notification_title: string | null;
  notification_link: string | null;
  outbox_id: string | null;
  to_address: string | null;
  outbox_status: string | null;
}

/** What the Delivery log filters by (the paging is usePagedList's). An empty
 *  `events` list means every event; `since` is an ISO instant. The trail of
 *  one notification (or one template email) is the same call narrowed by
 *  `notificationId` (or `outboxId`). */
export interface DeliveryLogQuery {
  events: DeliveryLogEvent[];
  channel: 'inbox' | 'email' | 'push' | null;
  category: NotificationCategory | null;
  since: string | null;
  notificationId?: string;
  outboxId?: string;
}

/** Rows per page: the API's default page. A trail (one notification's or
 *  one email's entries, a handful at most) always fits in one. */
const DELIVERY_LOG_PAGE_SIZE = 100;

/** One page of the delivery log, newest first (GET /notifications/log).
 *  `search` goes out as `q`; each event is its own `event` parameter. */
export async function getDeliveryLogPage(
  params: PagedFetchParams<DeliveryLogQuery>, signal?: AbortSignal,
): Promise<PagedResponse<DeliveryLogEntry>> {
  const qs = new URLSearchParams({ limit: String(DELIVERY_LOG_PAGE_SIZE) });
  if (params.cursor) qs.set('cursor', params.cursor);
  const q = params.search.trim();
  if (q) qs.set('q', q);
  for (const event of params.events) qs.append('event', event);
  if (params.channel) qs.set('channel', params.channel);
  if (params.category) qs.set('category', params.category);
  if (params.since) qs.set('since', params.since);
  if (params.notificationId) qs.set('notification_id', params.notificationId);
  if (params.outboxId) qs.set('outbox_id', params.outboxId);
  const resp = await apiFetch(`/notifications/log?${qs.toString()}`, { signal });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Where a switch's value comes from: the company default the person
 *  follows, their own choice, or fixed (account security is always on). */
export type SwitchSource = 'default' | 'own' | 'fixed';

/** One of the person's switches for the category: whether it is on, and
 *  where that comes from. */
export interface DeliveryCheckSwitch { on: boolean; source: SwitchSource }

/** The push answer of Check delivery. */
export interface DeliveryCheckPush {
  outcome: 'now' | 'not_sent';
  reason: string | null;
  phones: number;
}

/** The person's schedule as the decision reads it, and where it stands right
 *  now: `timezone` is the reference zone when they set none (or theirs no
 *  longer loads), `days` the days they work in week order, the quiet hours
 *  both "HH:MM" or both null. */
export interface DeliveryCheckSchedule {
  timezone: string;
  days: Day[];
  quiet_start: string | null;
  quiet_end: string | null;
  state: 'open' | 'quiet_hours' | 'inactive_day';
}

/** What would happen right now if this person got a notification of this
 *  kind; nothing is written. `inbox` is whether the row is written,
 *  `inbox_reason` why not, and `inbox_source` where the Inbox switch behind it
 *  comes from. `outcome` is the email's: sent now (`send_at`), held for the
 *  person's summary (due `summary_at`), or not sent; `reason` says why it is
 *  held or does not go. A project plan notice is emailed `direct`: when the
 *  plan sends it, never held by the person's schedule.
 *  `after_summary` marks an email sent now only because it falls in the last
 *  hour before the person is back online, when that morning's summary has
 *  already gone. `owner_copy` is the copy that was modeled; `critical` is
 *  whether the TYPE skips quiet hours, days off and the summary (true for an
 *  admin copy that is not emailed, too). */
export interface DeliveryCheck {
  person_id: string;
  person_name: string;
  kind: string;
  kind_label: string;
  category: string;
  owner_copy: boolean;
  active: boolean;
  has_account: boolean;
  inbox: 'written' | 'suppressed';
  inbox_reason: string | null;
  inbox_source: SwitchSource;
  email_enabled: boolean;
  /** Whether the server can push at all. Optional so older fixtures stay valid. */
  push_enabled?: boolean;
  critical: boolean;
  switches: { inbox: DeliveryCheckSwitch; email: DeliveryCheckSwitch; push?: DeliveryCheckSwitch };
  schedule: DeliveryCheckSchedule;
  outcome: 'now' | 'held' | 'not_sent' | 'direct';
  /** The push answer: sent now to `phones` live phones, or not sent with a
   *  reason code. Optional so older fixtures stay valid. */
  push?: DeliveryCheckPush;
  after_summary: boolean;
  send_at: string | null;
  summary_at: string | null;
  reason: string | null;
  address: string | null;
  address_source: 'contact' | 'login' | null;
  /** Null for a kind nobody can watch for; otherwise the person's watches that
   *  would hear it, their own first, then their groups'. Access is not asked:
   *  whether it reaches them for a particular thing also depends on their
   *  access to that thing. */
  watches: CheckWatch[] | null;
}

/** One registered notification kind, for Check delivery's picker. `email` is
 *  whether it is ever emailed; `critical` whether it skips quiet hours, days
 *  off and the summary; `locked` whether that is fixed (account security is
 *  always critical). `watchable` is whether anyone can watch for it, `reaches`
 *  the kinds of thing they can watch it on, and `everywhere` whether an
 *  Everything watch may name it. */
export interface NotificationKindInfo {
  kind: string;
  label: string;
  category: NotificationCategory;
  email: boolean;
  owner_always: boolean;
  critical: boolean;
  locked: boolean;
  watchable: boolean;
  everywhere: boolean;
  reaches: string[];
}

/** The registered kinds in registry order (GET /notifications/kinds). */
export async function listNotificationKinds(): Promise<NotificationKindInfo[]> {
  const resp = await apiFetch('/notifications/kinds');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** The dry run (GET /notifications/check): 404 person_not_found, 422
 *  invalid_kind. `owner_copy` goes out only when `ownerCopy` is given; for a
 *  kind the owner always gets, false models an admin's copy. */
export async function checkDelivery(
  personId: string, kind: string, ownerCopy?: boolean,
): Promise<DeliveryCheck> {
  const qs = new URLSearchParams({ person_id: personId, kind });
  if (ownerCopy !== undefined) qs.set('owner_copy', String(ownerCopy));
  const resp = await apiFetch(`/notifications/check?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── your switches and schedule, and the company settings ────────────────
 * Mirrors api/src/serversherpa/api/schemas.py SwitchPair, SwitchOverride,
 * NotifSchedule, NotificationKindSettingOut and NotificationSettingsOut. The
 * person's own values live in ui_prefs.notif and are saved through
 * PUT /auth/me/preferences; the company defaults and the critical kinds are
 * the /notifications/settings calls below. */

/** One category's switches: written to the inbox, emailed, and pushed. A pair
 *  with no `push` reads as push off. */
export interface SwitchPair { inbox: boolean; email: boolean; push?: boolean }

/** A person's own switch values (ui_prefs.notif.switches): only what they
 *  changed. A category or a value that is missing follows the company
 *  default. Account security is always on, so it is never here. */
export type NotifSwitches = Partial<Record<NotificationCategory, { inbox?: boolean; email?: boolean; push?: boolean }>>;

/** When email may reach a person (ui_prefs.notif.schedule). `timezone` null
 *  is the company reference zone; `days` are the days they work, at least
 *  one, in week order; the quiet hours are both local "HH:MM" times, or
 *  neither, and differ (the window may run past midnight). */
export interface NotifSchedule {
  timezone: string | null;
  days: Day[];
  quiet_start: string | null;
  quiet_end: string | null;
}

/** One registered kind in the company settings. `email` is whether it is ever
 *  emailed; `critical` whether it skips quiet hours, days off and the summary;
 *  `locked` whether that is fixed (account security is always critical).
 *  `watchable` is whether anyone can watch for it, `reaches` the kinds of thing
 *  they can watch it on (in the order to show them), and `everywhere` whether
 *  an Everything watch may name it. */
export interface NotificationKindSetting {
  kind: string;
  label: string;
  category: NotificationCategory;
  email: boolean;
  owner_always: boolean;
  critical: boolean;
  locked: boolean;
  watchable: boolean;
  everywhere: boolean;
  reaches: string[];
}

/** The company notification settings. `defaults` holds each configurable
 *  category's switches by category key (account security has none);
 *  `critical_kinds` the kinds an admin marked critical (not the always-critical
 *  security kinds); `kinds` every registered kind, in registry order. */
export interface NotificationSettings {
  defaults: Record<string, SwitchPair>;
  critical_kinds: string[];
  kinds: NotificationKindSetting[];
}

/** The company settings (GET /notifications/settings), for any signed-in
 *  person: /me needs the defaults and the critical list to show what a
 *  switch they have not changed follows. */
export async function getNotificationSettings(): Promise<NotificationSettings> {
  const resp = await apiFetch('/notifications/settings');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Change the company settings (PUT /notifications/settings), admin and above.
 *  A partial body: a category in `defaults` replaces both its switches, and
 *  `critical_kinds` replaces the whole list. Answers the whole settings; 422
 *  `invalid_category` / `invalid_kind`, and `read_only_mode` in read-only mode. */
export async function updateNotificationSettings(
  body: { defaults?: Record<string, SwitchPair>; critical_kinds?: string[] },
): Promise<NotificationSettings> {
  const resp = await apiFetch('/notifications/settings', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/* ── watches: a person's own, and a notification group's ─────────────────
 * Mirrors api/src/serversherpa/api/schemas.py WatchIn, WatchKindsIn, WatchOut,
 * WatchStateOut, WatchViaOut and CheckWatchOut. A person (or a group) watches
 * an initiative, a site, a truck, a device, or a library, folder or page of the
 * wiki, or chosen events everywhere (an Everything watch); `kinds` empty means
 * every event that applies to the thing (for a wiki thing, every page update and
 * comment: it names none).
 * Errors carry `detail.code`: 409 `already_watching`; 404 `thing_not_found`,
 * `watch_not_found`, `group_not_found`; 422 `invalid_thing` (a device that is not
 * covered too: a kiosk that is not an RFID or Dock Station, a router that is not
 * approved), `invalid_kind` (any events named for a wiki thing too),
 * `kinds_required`; 423 `read_only_mode`. */

/** What the wiki's things are called in a watch: a library (`wiki_space`), or a
 *  folder or page of one (`wiki_node`). */
export type WikiThing = 'wiki_space' | 'wiki_node';

/** The things a watch can be on. A device is an RFID or Dock Station kiosk, a fixed reader
 *  or an approved router (the ones that check in on their own). */
export type WatchThing = 'initiative' | 'site' | 'truck' | 'device' | WikiThing;

/** What a watch is on: a thing, or Everything (events anywhere, no thing). */
export type WatchTarget = WatchThing | 'everything';

/** A watch with what it is on. `thing_id`, `thing_name`, `thing_label` and `link`
 *  are null for Everything. `thing_label` is what the portal calls the thing's
 *  kind, as its chip says it ("Wiki folder" or "Wiki page" for a wiki node, by
 *  its row); the API sends it for every watch, and a row without one is called by
 *  the portal's own label for its `thing`. `link` is the thing's page: a path in
 *  the portal, or for a wiki thing the absolute URL of its page in the wiki (an
 *  app of its own). `kinds` empty means every event that applies. `via` is whose
 *  watch it is: the person's own (`you`), or a group's with its id and name. */
export interface Watch {
  id: string;
  thing: WatchTarget;
  thing_id: string | null;
  thing_name: string | null;
  thing_label?: string | null;
  link: string | null;
  kinds: string[];
  via: { type: 'you' | 'group'; id?: string | null; name?: string | null };
  created_at: string;
}

/** Whether the person watches a thing themselves (a group's watch of it does
 *  not count), for the Watch button. */
export interface WatchState {
  watching: boolean;
  watch_id: string | null;
  kinds: string[];
}

/** Watch a thing (`id` is its id), or events everywhere (`thing` is
 *  "everything", `id` null, and `kinds` has to name some). */
export interface WatchIn {
  thing: WatchTarget;
  id: string | null;
  kinds: string[];
}

/** A watch of the person that would hear a kind (Check delivery): `thing_id`
 *  and `thing_name` are null for Everything, `kinds` the events it names
 *  (empty: every event that applies) and `via` whose it is. */
export interface CheckWatch {
  thing: WatchTarget;
  thing_id: string | null;
  thing_name: string | null;
  kinds: string[];
  via: Watch['via'];
}

/** The person's own watches, then those of the Active groups they belong to
 *  (GET /auth/me/watches). Only things they can open now are listed. */
export async function listMyWatches(): Promise<Watch[]> {
  const resp = await apiFetch('/auth/me/watches');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Whether the person watches this thing themselves (GET /auth/me/watches/state). */
export async function getWatchState(thing: WatchThing, id: string): Promise<WatchState> {
  const qs = new URLSearchParams({ thing, id });
  const resp = await apiFetch(`/auth/me/watches/state?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Watch something (POST /auth/me/watches). One watch each: 409 `already_watching`
 *  when there is one, and its events are changed with `updateMyWatch`. */
export async function createMyWatch(body: WatchIn): Promise<Watch> {
  const resp = await apiFetch('/auth/me/watches', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Choose the events of one of the person's watches (PATCH /auth/me/watches/{id});
 *  none means every event that applies (an Everything watch has to name some). */
export async function updateMyWatch(id: string, kinds: string[]): Promise<Watch> {
  const resp = await apiFetch(`/auth/me/watches/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kinds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Stop watching (DELETE /auth/me/watches/{id}). */
export async function deleteMyWatch(id: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/watches/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/** Everything a notification group watches, newest first
 *  (GET /notifications/groups/{id}/watches). */
export async function listGroupWatches(groupId: string): Promise<Watch[]> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/watches`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Point a group at a thing, or at events everywhere
 *  (POST /notifications/groups/{id}/watches). 409 `already_watching`. */
export async function createGroupWatch(groupId: string, body: WatchIn): Promise<Watch> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/watches`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Choose the events of one of a group's watches
 *  (PATCH /notifications/groups/{id}/watches/{watchId}). */
export async function updateGroupWatch(
  groupId: string, watchId: string, kinds: string[],
): Promise<Watch> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/watches/${watchId}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kinds }),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Stop the group watching this (DELETE /notifications/groups/{id}/watches/{watchId}). */
export async function deleteGroupWatch(groupId: string, watchId: string): Promise<void> {
  const resp = await apiFetch(`/notifications/groups/${groupId}/watches/${watchId}`, {
    method: 'DELETE',
  });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── asset watches: a person's own, on one asset, heard once ─────────────
 * Mirrors api/src/serversherpa/api/schemas.py AssetWatchIn, AssetWatchPatch,
 * AssetWatchOut and AssetWatchStateOut. A person watches one asset, on its own or
 * on an initiative it is on, for its next update or for a status; they get one
 * notice when that happens, and the watch ends. One watch per person, asset and
 * place.
 * Errors carry `detail.code`: 409 `already_watching`; 404 `thing_not_found`,
 * `watch_not_found`; 422 `not_on_initiative`, `invalid_condition`,
 * `status_required`, `invalid_status`, `already_at_status`; 423 `read_only_mode`. */

/** What an asset watch waits for: the asset's next update, or a status. */
export type AssetWatchCondition = 'next_update' | 'status';

/** An asset watch. `asset_name` is the asset's serial number, else its name, else its id.
 *  The three initiative fields are null for a watch on the asset itself;
 *  `initiative_asset_id` is the asset's row on the initiative, null once it has left.
 *  `status` (and its label) is what a "status" watch waits for: null for "next_update".
 *  `current_status` (and its label) is the status the watch reads now: the asset's own, or
 *  for a watch on an initiative its row's there (null once the row is gone). `link` is where
 *  the watch was set: the move asset page, or the asset's own page (for a watch on the asset,
 *  and once the row is gone). `created_at` is when it was set or last changed. */
export interface AssetWatch {
  id: string;
  asset_id: string;
  asset_name: string;
  initiative_id: string | null;
  initiative_name: string | null;
  initiative_asset_id: string | null;
  condition: AssetWatchCondition;
  status: string | null;
  status_label: string | null;
  current_status: string | null;
  current_status_label: string | null;
  link: string;
  created_at: string;
}

/** Watch an asset on its own (no `initiative_id`), or on an initiative it is on. A "status"
 *  watch names an active asset status; a "next_update" watch names none (422 `invalid_status`
 *  otherwise). */
export interface AssetWatchIn {
  asset_id: string;
  initiative_id?: string | null;
  condition: AssetWatchCondition;
  status?: string | null;
}

/** Whether the person watches an asset in one place, and the watch, for the Watch button. */
export interface AssetWatchState {
  watching: boolean;
  watch: AssetWatch | null;
}

/** The person's asset watches, newest first (GET /auth/me/asset-watches). Only those whose
 *  asset (and initiative, for one set there) they can open now are listed. */
export async function listMyAssetWatches(): Promise<AssetWatch[]> {
  const resp = await apiFetch('/auth/me/asset-watches');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Whether the person watches this asset in this place, on its own or on `initiativeId`
 *  (GET /auth/me/asset-watches/state). */
export async function getAssetWatchState(
  assetId: string, initiativeId?: string | null,
): Promise<AssetWatchState> {
  const qs = new URLSearchParams({ asset_id: assetId });
  if (initiativeId) qs.set('initiative_id', initiativeId);
  const resp = await apiFetch(`/auth/me/asset-watches/state?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Watch an asset (POST /auth/me/asset-watches). One watch for each asset and place: 409
 *  `already_watching` when there is one, and what it waits for is changed with
 *  `updateMyAssetWatch`. */
export async function createMyAssetWatch(body: AssetWatchIn): Promise<AssetWatch> {
  const resp = await apiFetch('/auth/me/asset-watches', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Change what one of the person's asset watches waits for (PATCH /auth/me/asset-watches/{id}).
 *  The watch starts over: a new snapshot of the asset, and a new `created_at`. */
export async function updateMyAssetWatch(
  id: string, body: { condition: AssetWatchCondition; status?: string | null },
): Promise<AssetWatch> {
  const resp = await apiFetch(`/auth/me/asset-watches/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Stop watching an asset (DELETE /auth/me/asset-watches/{id}). */
export async function deleteMyAssetWatch(id: string): Promise<void> {
  const resp = await apiFetch(`/auth/me/asset-watches/${id}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

/* ── the wiki, for the group watch picker ────────────────────────────────
 * The wiki's API (api/src/serversherpa/api/routes/wiki) is on the same API and
 * takes the portal's session; every /wiki route needs `wiki:view` (403 without
 * it). The "Add watch" picker reads two of its answers: the libraries and a
 * search. */

/** A wiki library, from GET /wiki/spaces (the wiki's SpaceOut): the libraries the
 *  person can open, archived ones left out, by name. The picker reads only these
 *  fields; the wiki sends more. */
export interface WikiSpace {
  id: string;
  key: string;
  name: string;
}

export type WikiNodeKind = 'folder' | 'page' | 'file';

/** A hit of GET /wiki/search (the wiki's SearchHit): the node, and the titles of
 *  the folders above it that the person can open, root first (`breadcrumbs`; the
 *  library's own name is `node.space_name`). `snippet_html` is the wiki's
 *  server-escaped markup with `<mark>` in it; the portal never renders it. */
export interface WikiSearchHit {
  node: { id: string; kind: WikiNodeKind; title: string; space_key: string; space_name: string };
  snippet_html: string;
  breadcrumbs: string[];
}

/** The wiki's libraries that the person can open (GET /wiki/spaces), by name. */
export async function listWikiSpaces(): Promise<WikiSpace[]> {
  const resp = await apiFetch('/wiki/spaces');
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/** Search the wiki's folders or pages (GET /wiki/search), the best `limit` hits of
 *  one `kind`. It is a search as the person types, so it is never logged: `log=false`
 *  keeps half-typed words out of the wiki's search analytics, as its own top bar's
 *  live results do. The wiki takes 1-200 characters (else 422 `bad_query`). */
export async function searchWiki(
  q: string, kind: 'folder' | 'page', limit: number,
): Promise<WikiSearchHit[]> {
  const qs = new URLSearchParams({ q, kind, limit: String(limit), log: 'false' });
  const resp = await apiFetch(`/wiki/search?${qs.toString()}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

// ── matching rules (/devtools/matching-rules) ──
// Developer › Matching rules: versioned flows that decide how a scanned value finds an asset.
// Reads need `devtools:view`, writes `devtools:change`. The shapes mirror
// api/src/serversherpa/matching_rules/schemas.py.

export type MatchingPlace = 'printing' | 'scanning';
export type MatchingState = 'draft' | 'standby' | 'live' | 'retired';

export interface MatchingCheckSummary {
  passed: number;
  total: number;
  ok: boolean;
  checked_at: string | null;
}

export interface MatchingProblem {
  message: string;
  node_ids: string[];
}

export interface MatchingCheckItem {
  code: string;
  label: string;
  ok: boolean;
  problems: MatchingProblem[];
}

export interface MatchingTestRowResult {
  row_id: string;
  test_asset_id: string;
  asset_tag: number;
  asset_name: string;
  value: string;
  expected: string;
  outcome: 'found' | 'not_found' | 'stopped';
  found_asset_tag: number | null;
  found_field: string | null;
  passed: boolean;
}

export interface MatchingCheck {
  ok: boolean;
  structure_ok: boolean;
  tests_ok: boolean;
  passed: number;
  total: number;
  structure: MatchingCheckItem[];
  tests: MatchingTestRowResult[];
}

export interface MatchingVersion {
  id: string;
  place: MatchingPlace;
  version: number;
  state: MatchingState;
  based_on_version: number | null;
  saved_by_name: string | null;
  saved_at: string;
  state_changed_at: string | null;
  checked: MatchingCheckSummary | null;
  current: MatchingCheckSummary;
}

export interface MatchingVersionDetail extends MatchingVersion {
  flow: Flow;
  check: MatchingCheck;
}

export interface MatchingHit {
  id: string;
  asset_tag: number | null;
  name: string | null;
  rfid: string | null;
  serial: string | null;
  sits: 'move' | 'client';
}

export interface MatchingTraceStep {
  node_id: string;
  kind: string;
  value_in: string;
  value_out: string | null;
  output: string | null;
  hits: MatchingHit[] | null;
}

export interface MatchingRun {
  outcome: 'found' | 'not_found' | 'stopped';
  stop_reason: string | null;
  end_node_id: string | null;
  asset: MatchingHit | null;
  field: string | null;
  action: string | null;
  message: string | null;
  trace: MatchingTraceStep[];
}

export interface MatchingTestRowIn {
  place: MatchingPlace;
  value: string;
  expected: string;
}

export interface MatchingTestRow extends MatchingTestRowIn {
  id: string;
  test_asset_id: string;
}

export interface MatchingTestAssetIn {
  asset_tag: number;
  name: string;
  rfid?: string | null;
  serial?: string | null;
  sits?: 'move' | 'client';
}

export interface MatchingTestAsset extends MatchingTestAssetIn {
  id: string;
  rfid: string | null;
  serial: string | null;
  sits: 'move' | 'client';
  rows: MatchingTestRow[];
}

const MATCHING = '/devtools/matching-rules';
// Every id goes into its path through encodeURIComponent: an id from the
// address bar is already decoded, and a `../` in it must stay one segment.

async function matchingCall<T>(path: string, method: string, body?: unknown): Promise<T> {
  const resp = await apiFetch(`${MATCHING}${path}`, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.status === 204 ? (undefined as T) : resp.json();
}

export const listMatchingVersions = (place: MatchingPlace): Promise<MatchingVersion[]> =>
  matchingCall(`/versions?place=${encodeURIComponent(place)}`, 'GET');

export const getMatchingVersion = (id: string): Promise<MatchingVersionDetail> =>
  matchingCall(`/versions/${encodeURIComponent(id)}`, 'GET');

export const createMatchingDraft = (
  body: { place: MatchingPlace; flow: Flow; based_on_id?: string | null },
): Promise<MatchingVersionDetail> => matchingCall('/versions', 'POST', body);

export const updateMatchingDraft = (id: string, flow: Flow): Promise<MatchingVersionDetail> =>
  matchingCall(`/versions/${encodeURIComponent(id)}`, 'PUT', { flow });

export const standbyMatchingVersion = (id: string): Promise<MatchingVersionDetail> =>
  matchingCall(`/versions/${encodeURIComponent(id)}/standby`, 'POST');

export const deployMatchingVersion = (id: string): Promise<MatchingVersionDetail> =>
  matchingCall(`/versions/${encodeURIComponent(id)}/deploy`, 'POST');

export const rollbackMatchingVersion = (id: string): Promise<MatchingVersionDetail> =>
  matchingCall(`/versions/${encodeURIComponent(id)}/rollback`, 'POST');

export const checkMatchingFlow = (place: MatchingPlace, flow: Flow): Promise<MatchingCheck> =>
  matchingCall('/check', 'POST', { place, flow });

export const testRunMatchingFlow = (body: {
  place: MatchingPlace; flow: Flow; value: string; against: 'test_set' | 'move'; initiative_id?: string;
}): Promise<MatchingRun> => matchingCall('/test-run', 'POST', body);

export const listMatchingTestAssets = (): Promise<MatchingTestAsset[]> =>
  matchingCall('/test-assets', 'GET');

export const createMatchingTestAsset = (body: MatchingTestAssetIn): Promise<MatchingTestAsset> =>
  matchingCall('/test-assets', 'POST', body);

export const updateMatchingTestAsset = (id: string, body: MatchingTestAssetIn): Promise<MatchingTestAsset> =>
  matchingCall(`/test-assets/${encodeURIComponent(id)}`, 'PATCH', body);

export const deleteMatchingTestAsset = (id: string): Promise<void> =>
  matchingCall(`/test-assets/${encodeURIComponent(id)}`, 'DELETE');

export const createMatchingTestRow = (assetId: string, body: MatchingTestRowIn): Promise<MatchingTestRow> =>
  matchingCall(`/test-assets/${encodeURIComponent(assetId)}/rows`, 'POST', body);

export const updateMatchingTestRow = (id: string, body: MatchingTestRowIn): Promise<MatchingTestRow> =>
  matchingCall(`/test-rows/${encodeURIComponent(id)}`, 'PATCH', body);

export const deleteMatchingTestRow = (id: string): Promise<void> =>
  matchingCall(`/test-rows/${encodeURIComponent(id)}`, 'DELETE');

// ── reprocess scans (/devtools/scan-reprocess) ──
// Developer › Reprocess scans: replay one move's last 24 hours of device
// scans through the status rules, as a dry run or an Apply. The scan worker
// runs the job; these calls queue it and read it back.

export type ScanReprocessMode = 'dry_run' | 'apply';
export type ScanReprocessStatus = 'queued' | 'running' | 'done' | 'failed';

/** A move with device scans from the last 24 hours, for the picker. */
export interface ScanReprocessMove {
  initiative_id: string;
  name: string;
  status: string | null;
  scans: number;
}

/** before → after; a status or site may be null on either side. */
export type ScanReprocessPair<T = string> = [T | null, T | null];

export interface ScanReprocessChange {
  asset_id: string;
  name: string | null;
  serial_number: string | null;
  move_status: ScanReprocessPair;
  asset_status: ScanReprocessPair;
  site: ScanReprocessPair;
  location_detail: ScanReprocessPair;
  source_verified: ScanReprocessPair<boolean>;
  destination_verified: ScanReprocessPair<boolean>;
  hand_edit_overwritten: boolean;
}

export interface ScanReprocessResults {
  scans: number;
  assets_touched: number;
  assets_changed: number;
  assets_unchanged: number;
  hand_edits_overwritten: number;
  containers_changed: number;
  executions: number;
  /** skipped actions, counted by the engine's reason code */
  skipped: Record<string, number>;
  changed: ScanReprocessChange[];
}

export interface ScanReprocessJob {
  id: string;
  initiative_id: string;
  initiative_name: string;
  mode: ScanReprocessMode;
  status: ScanReprocessStatus;
  scans_total: number;
  scans_done: number;
  results: ScanReprocessResults | null;
  error: string | null;
  created_by_name: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

const REPROCESS = '/devtools/scan-reprocess';

async function reprocessCall<T>(path: string, method: string, body?: unknown): Promise<T> {
  const resp = await apiFetch(`${REPROCESS}${path}`, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export const listScanReprocessMoves = (): Promise<ScanReprocessMove[]> =>
  reprocessCall('/moves', 'GET');

/** 409 `reprocess_in_progress` when the move already has a queued or running job. */
export const createScanReprocess = (initiativeId: string, mode: ScanReprocessMode): Promise<ScanReprocessJob> =>
  reprocessCall('', 'POST', { initiative_id: initiativeId, mode });

export const getScanReprocess = (jobId: string): Promise<ScanReprocessJob> =>
  reprocessCall(`/${encodeURIComponent(jobId)}`, 'GET');

/** The move's latest job, or null when it never had one. */
export const latestScanReprocess = (initiativeId: string): Promise<ScanReprocessJob | null> =>
  reprocessCall(`?initiative_id=${encodeURIComponent(initiativeId)}`, 'GET');

/* ── client groups (staff, global scope) ───────────────────────── */

export interface ClientGroup {
  id: string; name: string; aliases: string[]; asset_count: number; people_count: number;
}
export interface ReviewValue {
  value: string; value_key: string; asset_count: number;
  move_ids: string[]; move_names: string[]; dismissed: boolean;
}
export interface MergePlan {
  aliases_added: string[]; rows_moved: number; people_moved: number; conflicts: string[];
}

const jsonPost = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

export async function listClientGroups(clientId: string): Promise<ClientGroup[]> {
  const resp = await apiFetch(`/clients/${clientId}/groups`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function createClientGroup(
  clientId: string, body: { name: string; aliases?: string[] },
): Promise<ClientGroup> {
  const resp = await apiFetch(`/clients/${clientId}/groups`, jsonPost('POST', body));
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function updateClientGroup(
  clientId: string, groupId: string, body: { name?: string; aliases?: string[] },
): Promise<ClientGroup> {
  const resp = await apiFetch(`/clients/${clientId}/groups/${groupId}`, jsonPost('PATCH', body));
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function deleteClientGroup(clientId: string, groupId: string): Promise<void> {
  const resp = await apiFetch(`/clients/${clientId}/groups/${groupId}`, { method: 'DELETE' });
  if (!resp.ok) throw await errorFrom(resp);
}

export async function mergeClientGroups(
  clientId: string, targetId: string, sourceId: string, dryRun: boolean,
): Promise<MergePlan> {
  const resp = await apiFetch(`/clients/${clientId}/groups/${targetId}/merge`,
    jsonPost('POST', { source_id: sourceId, dry_run: dryRun }));
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function listGroupReview(clientId: string, includeDismissed = false): Promise<ReviewValue[]> {
  const resp = await apiFetch(`/clients/${clientId}/groups/review?include_dismissed=${includeDismissed}`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function matchGroupReview(
  clientId: string, body: { value: string; group_id: string },
): Promise<void> {
  const resp = await apiFetch(`/clients/${clientId}/groups/review/match`, jsonPost('POST', body));
  if (!resp.ok) throw await errorFrom(resp);
}

export async function dismissGroupReview(
  clientId: string, body: { value: string; dismissed: boolean },
): Promise<void> {
  const resp = await apiFetch(`/clients/${clientId}/groups/review/dismiss`, jsonPost('POST', body));
  if (!resp.ok) throw await errorFrom(resp);
}

/** True asset counts, unfiltered by client groups — what a restricted login
 *  sees as the totals while its lists are shorter. */
export interface AssetTotals { total: number; by_status: Record<string, number> }

export async function getInitiativeAssetTotals(initiativeId: string): Promise<AssetTotals> {
  const resp = await apiFetch(`/initiatives/${initiativeId}/asset-totals`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

export async function getClientAssetTotals(clientId: string): Promise<AssetTotals> {
  const resp = await apiFetch(`/clients/${clientId}/asset-totals`);
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}
