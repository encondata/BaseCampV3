/**
 * The signed-in frame: one top bar over a full-width page. No side nav,
 * palette, or notifications — the kiosk is a single-purpose screen.
 * Wrapped in .portal-shell so the person's theme/accent/density
 * preferences apply exactly as in the portal (applyPreferences sets the
 * data-* attributes on it). Signed out (the Kiosk Setup page), the bar
 * shows only the logo, mode chip, and kiosk name.
 */

import { Fragment, useEffect, useState, type ReactNode } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';

import { registrationLabel } from '@portal/lib/devices';
import { applyPreferences, DEFAULT_PREFERENCES } from '@portal/lib/settings';

import { useKioskAuth } from '../auth/KioskAuthContext';
import LabelRegenScreen from '../components/LabelRegenScreen';
import OffMoveAlarm from '../components/OffMoveAlarm';
import ScanFlash from '../components/ScanFlash';
import ScanTypeDialog, { ScanTypePickerOpenContext } from '../components/ScanTypeDialog';
import SystemTray from '../components/lockdown/SystemTray';
import type { RegistrationState } from '../lib/api';
import { kioskVersion } from '../lib/config';
import { useDevMode } from '../lib/devMode';
import { breadcrumbs } from '../lib/breadcrumbs';
import { getIdentity } from '../lib/identity';
import { isReaderStation, stationLabel, useKioskSetup } from '../lib/kioskSetup';
import { webLabelBackend } from '../lib/labelBackend';
import { startLaptopConfigSync } from '../lib/laptopConfig';
import { hydrateLaptopSetup } from '../lib/laptopSetup';
import { isLaptop, platform } from '../lib/platform';
import { useEdgeStatus } from '../lib/edgeStatus';
import { environmentBadge, useEdgeEnvironment } from '../lib/environment';
import { useSyncStatus } from '../lib/sync';
import { useWebLabelPrinting, useWebLabelSettings } from '../lib/webLabelSettings';

const REG_CHIP: Record<RegistrationState, string> = {
  ok: 'c-green', soon: 'c-amber', expired: 'c-red', none: 'c-slate',
};

/** A footer entry. `value` alone renders as a labelled pair; `status`
 *  renders as one coloured word — the word names the thing, the colour
 *  answers it, which is all a glance needs across a cage. `title` carries
 *  the detail that used to sit in the footer itself. */
interface FootItem {
  label: string;
  value?: string;
  status?: 'good' | 'bad';
  title?: string;
  className?: string;
  /** Set: the item renders as a button (the web Scanning page's Scan type). */
  onClick?: () => void;
}

/** Hover detail for the footer's one-word status and the top bar's
 *  person — the wording the footer no longer spells out inline. */
function syncTitle(sync: ReturnType<typeof useSyncStatus>): string {
  if (sync.phase === 'running') return 'Downloading move data…';
  if (sync.phase === 'error') return `Last sync failed (${sync.error ?? 'unknown'}) — re-sync from Kiosk Setup`;
  if (sync.assets === undefined) return 'No move data on this kiosk — sync it from Kiosk Setup';
  const parts = [`${sync.assets} assets`, `${sync.people} people`, `${sync.containers ?? 0} containers`];
  if (sync.trucks !== undefined) parts.push(`${sync.trucks} trucks`);
  return `${parts.join(' · ')}${sync.syncedAt ? ` · synced ${new Date(sync.syncedAt).toLocaleString()}` : ''}`;
}

function sessionTitle(expiresAt: string | null): string | undefined {
  return expiresAt ? `Session ends ${new Date(expiresAt).toLocaleString()}` : undefined;
}

export default function KioskShell({ children }: { children: ReactNode }) {
  const {
    status, person, registration, preferences, sessionExpiresAt, kioskMove, logout,
    setupRedirectPending, consumeSetupRedirect,
  } = useKioskAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const authed = status === 'authed';
  const [devMode] = useDevMode();
  const [kioskSetup] = useKioskSetup();
  const sync = useSyncStatus();
  const { status: edge } = useEdgeStatus();
  const webPrinter = useWebLabelSettings();
  const webPrintsLabels = useWebLabelPrinting();
  const laptop = isLaptop();
  const [pickerOpen, setPickerOpen] = useState(false);
  // A laptop off Prod names its environment in the footer (none on Prod
  // or on the plain web kiosk, whose address already names it).
  const envBadge = environmentBadge(useEdgeEnvironment());

  const onSetup = location.pathname === '/setup' || location.pathname.startsWith('/setup/');
  // Clear Setup from the portal: whoever is signed in goes to Kiosk Setup,
  // once. The flag lives above the router and the shell remounts as routes
  // change shape, so it is consumed here — a later mount sees false.
  useEffect(() => {
    if (!setupRedirectPending) return;
    consumeSetupRedirect();
    if (location.pathname !== '/setup') navigate('/setup', { replace: true });
    // only a newly raised flag acts — not every route change
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setupRedirectPending]);

  useEffect(() => {
    applyPreferences(preferences ?? DEFAULT_PREFERENCES);
  }, [preferences]);

  // A laptop's browsers share its finished setup (GET /edge/setup needs a
  // signed-in edge session): a phone on the LAN starts set up, not blank.
  // A no-op in web mode and once this browser has a complete setup.
  // A move-password session only ever takes its own move's setup.
  const lockedMove = kioskMove?.initiative_id ?? null;
  useEffect(() => {
    if (authed) void hydrateLaptopSetup(lockedMove);
  }, [authed, lockedMove]);

  // A laptop's settings live on the edge (GET/PUT /edge/config need a
  // signed-in edge session): poll its copy and send this browser's edits.
  // A no-op in web mode.
  useEffect(() => (authed ? startLaptopConfigSync() : undefined), [authed]);

  const identity = getIdentity();
  const { mode, label: modeLabel } = platform();
  // The trail back home (lib/breadcrumbs.ts): every level but the last is
  // a link; the last is where you are.
  const crumbs = breadcrumbs(location.pathname);

  // Anything the top bar already shows stays out of here: the kiosk name,
  // the signed-in person, and the registration chip. The session's end
  // moved to a hover on that person. What's left is context (mode,
  // version, what this kiosk is set up for) plus one status word.
  const footItems: FootItem[] = [
    // A laptop names what kind of station setup made it: "RFID · Laptop".
    { label: 'Mode', value: mode === 'laptop' ? stationLabel(kioskSetup?.stationType, modeLabel) : modeLabel },
    { label: 'Version', value: kioskVersion() },
  ];
  const moveName = kioskSetup?.initiativeName ?? kioskMove?.name;
  if (moveName) footItems.push({ label: 'Move', value: moveName });
  if (kioskSetup) {
    footItems.push({ label: 'Site', value: kioskSetup.siteName });
    if (kioskSetup.scanStatus) {
      // The web Scanning page's Scan item opens the Scan type dialog.
      const pickable = !laptop && location.pathname === '/scan';
      footItems.push(pickable
        ? { label: 'Scan', value: `${kioskSetup.scanLabel} \u25BE`, onClick: () => setPickerOpen(true) }
        : { label: 'Scan', value: kioskSetup.scanLabel });
    }
  }
  footItems.push({
    label: 'Data Sync',
    status: sync.phase === 'done' ? 'good' : 'bad',
    title: syncTitle(sync),
  });
  if (edge) {
    const queued = edge.outbox.queued + edge.outbox.sending + edge.outbox.needs_sign_in;
    footItems.push({
      label: 'Cloud',
      status: edge.cloud.online ? 'good' : 'bad',
      title: `${edge.cloud.online ? 'Online' : 'Offline'}`
        + `${edge.cloud.last_contact ? ` · last contact ${new Date(edge.cloud.last_contact).toLocaleString()}` : ''}`
        + ` · ${queued} queued`,
    });
    if (edge.session?.offline) footItems.push({ label: 'Sign-in', value: 'Offline' });
  }

  return (
    <div className="portal-shell kiosk-shell">
      <header className="kiosk-top">
        <div className="kiosk-brand">
          <img className="kiosk-logo" src="/images/serversherpa-logo.png" alt="" />
          <span className="kiosk-wordmark">Server<em>Sherpa</em></span>
          {/* A laptop shows what setup made it ("RFID · Laptop"); until then, "Kiosk · Laptop". */}
          <span className="kiosk-mode">
            {mode === 'laptop' && kioskSetup?.stationType
              ? stationLabel(kioskSetup.stationType, modeLabel)
              : `Kiosk · ${modeLabel}`}
          </span>
          <nav className="kiosk-crumbs" aria-label="Breadcrumb">
            <ol>
              {crumbs.map((crumb, i) => {
                const current = i === crumbs.length - 1;
                return (
                  <li key={crumb.path}>
                    {i > 0 && <span className="kiosk-crumb-sep" aria-hidden="true">›</span>}
                    {current
                      // title (on both): the full name, for when a short bar truncates it
                      ? <span className="kiosk-crumb is-current" aria-current="page" title={crumb.title}>{crumb.title}</span>
                      : <Link className="kiosk-crumb" to={crumb.path} title={crumb.title}>{crumb.title}</Link>}
                  </li>
                );
              })}
            </ol>
          </nav>
        </div>
        <button type="button" className="kiosk-name" title="This kiosk"
                onClick={() => navigate('/settings?tab=this-kiosk')}>
          {identity.name}
        </button>
        <div className="kiosk-user">
          {/* Linux laptop only: battery and network (renders nothing elsewhere). */}
          <SystemTray />
          {authed && registration && (
            <span className={`chip ${REG_CHIP[registration]}`}>
              <span className="dot" />{registrationLabel(registration)}
            </span>
          )}
          {authed && person && (
            <span className="kiosk-person" title={sessionTitle(sessionExpiresAt)}>
              {person.display_name}
            </span>
          )}
          {authed && (
            <button type="button" className="mini-btn"
                    onClick={() => void logout().then(() => navigate('/login'))}>
              Sign out
            </button>
          )}
        </div>
      </header>
      <main className="kiosk-main">
        <ScanTypePickerOpenContext.Provider value={pickerOpen}>{children}</ScanTypePickerOpenContext.Provider>
      </main>
      <footer className="kiosk-foot">
        {envBadge && <span className="chip c-amber"><span className="dot" />{envBadge}</span>}
        {footItems.map((item, i) => (
          <Fragment key={item.label}>
            {i > 0 && <span className="kiosk-foot-sep" aria-hidden="true">·</span>}
            {item.onClick ? (
              <button
                type="button"
                className={`kiosk-foot-item kiosk-foot-btn${item.className ? ` ${item.className}` : ''}`}
                title={item.title}
                aria-haspopup="dialog"
                onClick={item.onClick}
              >
                <b>{item.label}</b><span>{item.value}</span>
              </button>
            ) : (
              <span
                className={`kiosk-foot-item${item.status ? ` is-status is-${item.status}` : ''}`
                  + `${item.className ? ` ${item.className}` : ''}`}
                title={item.title}
              >
                {item.status
                  ? <b>{item.label}</b>
                  : <><b>{item.label}</b><span>{item.value}</span></>}
              </span>
            )}
          </Fragment>
        ))}
        {devMode && (
          <Fragment>
            <span className="kiosk-foot-sep" aria-hidden="true">·</span>
            <span className="kiosk-foot-item kiosk-foot-dev">
              <b>Dev mode</b><span>On</span>
            </span>
          </Fragment>
        )}
      </footer>
      {/* One overlay for the whole kiosk: scan feedback fires from the
          Scanning page but has to paint over the shell, not inside it. */}
      <ScanFlash />
      {pickerOpen && <ScanTypeDialog onClose={() => setPickerOpen(false)} />}
      {/* The Asset Not Part Of Move takeover, over every page of an RFID
          Station or Dock laptop. Only while signed in: every alarm route
          needs an edge session, so a signed-out page would only poll 401s. */}
      {authed && laptop && isReaderStation(kioskSetup?.stationType) && <OffMoveAlarm />}
      {/* The yellow label regeneration takeover, over every page of a
          Label Station laptop while the edge generates labels. Signed in
          only, for the same reason. Never on Kiosk Setup, which has to stay
          usable while the station is being set up. */}
      {authed && laptop && kioskSetup?.stationType === 'label' && !onSetup
        && <LabelRegenScreen />}
      {/* The same takeover on a web kiosk while the browser builds its
          labels, fed by that build's status (in memory, never the edge).
          Only once a printer is saved: a kiosk that never prints never
          builds, and never sees it (nor one set up not to print labels).
          Signed in and off Kiosk Setup, as on the laptop. */}
      {authed && !laptop && webPrinter !== null && webPrintsLabels && !onSetup
        && <LabelRegenScreen getStatus={webLabelBackend.getStatus} deviceWord={webLabelBackend.deviceWord} />}
    </div>
  );
}
