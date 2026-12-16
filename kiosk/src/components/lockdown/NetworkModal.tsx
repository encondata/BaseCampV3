/** This laptop's network: the wired status, then the Wi-Fi networks to join
 *  (NetworkManager, through the kiosk helper). A secured network takes its
 *  password in the pinned footer, next to Join, so it never scrolls away.
 *  The password goes to the helper and on to nmcli's stdin, nowhere else.
 *  An empty one uses a network the laptop already knows.
 *  The list is read again WIFI_LIST_MS after the last read settles (a slow
 *  rescan never overlaps the next), never during a join, and not while the
 *  page is hidden (it reads at once when the page is back).
 *  The sign-in notice names the network the tray shows (signinSsid), as the
 *  startup screen does, so it is right before the list has loaded. */

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';

import {
  getWifiNetworks, HelperError, joinWifi, openSignin, type Connectivity, type WifiNetwork, type Wired,
} from '../../lib/hostHelper';
import { ChoiceCard } from '../printers/ChoiceCard';

export const WIFI_LIST_MS = 15_000;   // assumption

function wiredLine(networks: WifiNetwork[] | null, listFailed: boolean, wired: Wired | null): string {
  if (networks === null) return listFailed ? "Couldn't read the wired status." : 'Checking…';
  return wiredText(wired);
}

function wiredText(wired: Wired | null): string {
  if (!wired) return 'No wired adapter';
  return `${wired.connected ? 'Connected' : 'Not connected'} (${wired.device})`;
}

function describe(n: WifiNetwork): string {
  return `${n.signal}% signal · ${n.secure ? 'Secured' : 'Open'}${n.active ? ' · Connected' : ''}`;
}

function joinErrorText(code: string, ssid: string): string {
  switch (code) {
    case 'wrong_password': return `Couldn't join ${ssid}. Check the password and try again.`;
    case 'password_required': return `${ssid} needs a password.`;
    case 'not_found': return `${ssid} is out of range.`;
    case 'unreachable': return "Couldn't reach the kiosk helper on this laptop. Try again.";
    default: return `Couldn't join ${ssid}.`;
  }
}

export default function NetworkModal({ onClose, onChanged, connectivity, signinSsid }: {
  onClose: () => void; onChanged: () => void; connectivity?: Connectivity;
  /** The connected Wi-Fi network's name (system.wifi), when the laptop is on Wi-Fi. */
  signinSsid?: string;
}) {
  const [networks, setNetworks] = useState<WifiNetwork[] | null>(null);
  const [wired, setWired] = useState<Wired | null>(null);
  const [listFailed, setListFailed] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [signinBusy, setSigninBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [signinMsg, setSigninMsg] = useState(false);   // the error or note shown is the sign-in request's
  const live = useRef(true);
  const loading = useRef(false);
  const again = useRef(false);       // a read was asked for while one ran: one more after it
  const joining = useRef(false);

  const load = useCallback(async () => {
    if (loading.current) { again.current = true; return; }
    loading.current = true;
    try {
      do {
        again.current = false;
        try {
          const out = await getWifiNetworks();
          if (!live.current) return;
          setNetworks(out.networks);
          setWired(out.wired);
          setListFailed(false);
        } catch {
          if (live.current) setListFailed(true);
        }
      } while (again.current && live.current);
    } finally {
      loading.current = false;
    }
  }, []);

  useEffect(() => {
    live.current = true;
    let timer: number | null = null;
    const clear = () => { if (timer !== null) { window.clearTimeout(timer); timer = null; } };
    const next = () => {
      clear();
      if (!live.current || document.visibilityState === 'hidden') return;
      timer = window.setTimeout(tick, WIFI_LIST_MS);
    };
    function tick() {
      timer = null;
      if (joining.current) { next(); return; }   // skipped during a join; the join reads it after
      void load().finally(next);
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') clear();
      else if (timer === null && !loading.current) tick();
    };
    if (document.visibilityState !== 'hidden') void load().finally(next);   // hidden: when it's shown
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      live.current = false;
      clear();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented && !busy) onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  // The sign-in's message goes with its button once the network no longer needs a sign-in.
  const offersSignin = connectivity === 'portal' || connectivity === 'limited';
  useEffect(() => {
    if (offersSignin || !signinMsg) return;
    setSigninMsg(false);
    setError(null);
    setNote(null);
  }, [offersSignin, signinMsg]);

  const pick = networks?.find((n) => n.ssid === selected) ?? null;

  const choose = (ssid: string) => {
    if (ssid === selected) return;   // the picked one again: keep what was typed
    setSelected(ssid);
    setPassword('');
    setError(null);
    setNote(null);
    setSigninMsg(false);
  };

  const signin = () => {
    if (busy || signinBusy) return;
    setSigninBusy(true);
    setError(null);
    setNote(null);
    openSignin().then(
      () => {
        if (!live.current) return;
        setSigninBusy(false);
        setSigninMsg(true);
        setNote("Opening the sign-in page. The kiosk comes back once you're signed in or you close that window.");
      },
      () => {
        if (!live.current) return;
        setSigninBusy(false);
        setSigninMsg(true);
        setError("Couldn't open the sign-in page. Try again.");
      },
    );
  };

  const join = (e: FormEvent) => {
    e.preventDefault();
    if (!pick || pick.active || busy || signinBusy) return;
    const ssid = pick.ssid;
    joining.current = true;
    setBusy(true);
    setError(null);
    setNote(null);
    setSigninMsg(false);
    joinWifi(ssid, pick.secure ? password : '').then(
      () => {
        joining.current = false;
        if (!live.current) return;
        setBusy(false);
        setPassword('');
        setNote(`Connected to ${ssid}.`);
        onChanged();
        void load();
      },
      (err: unknown) => {
        joining.current = false;
        if (!live.current) return;
        setBusy(false);
        const code = err instanceof HelperError ? err.code : 'failed';
        setPassword('');   // the password is never kept after its request, whatever the answer
        setError(joinErrorText(code, ssid));
      },
    );
  };

  return (
    <div className="modal-scrim" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <form className="modal-card reports-modal-card rgm-card confirm-card" role="dialog" aria-modal="true"
            aria-label="Network" onSubmit={join} noValidate>
        <div className="modal-head">
          <div className="rgm-head-text">
            <div className="eyebrow">This laptop</div>
            <h3>Network</h3>
            <p className="page-hint">Pick a Wi-Fi network to join.</p>
          </div>
          <button type="button" className="modal-close" aria-label="Close" onClick={onClose} disabled={busy}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"
                 strokeLinecap="round"><path d="M5 5l14 14M19 5L5 19" /></svg>
          </button>
        </div>
        <div className="modal-body">
          <div className="modal-section">Wired</div>
          <p className="page-hint">{wiredLine(networks, listFailed, wired)}</p>
          <div className="modal-section">Wi-Fi</div>
          {networks === null && !listFailed && <p className="page-hint">Looking for Wi-Fi networks…</p>}
          {listFailed && networks === null && (
            <p className="page-hint">Couldn&apos;t read the Wi-Fi networks. Trying again…</p>
          )}
          {networks?.length === 0 && <p className="page-hint">No Wi-Fi networks found.</p>}
          {networks && networks.length > 0 && (
            <div className="rgm-choice-cards" role="radiogroup" aria-label="Wi-Fi networks">
              {networks.map((n) => (
                <ChoiceCard key={n.ssid} title={n.ssid} description={describe(n)}
                            selected={selected === n.ssid} onSelect={() => choose(n.ssid)} />
              ))}
            </div>
          )}
        </div>
        <div className="modal-foot">
          <div className="kiosk-net-foot">
            {pick?.secure && !pick.active && (
              <div className="pf-form kiosk-wifi-pass">
                <div className="full">
                  <label htmlFor="kiosk-wifi-pass">Password</label>
                  <input id="kiosk-wifi-pass" type="password" autoComplete="new-password" spellCheck={false}
                         maxLength={128} value={password} disabled={busy}
                         onChange={(e) => setPassword(e.target.value)} />
                </div>
              </div>
            )}
            {connectivity === 'portal' && (
              <p className="page-hint">{signinSsid || 'This network'} needs you to sign in.</p>
            )}
            {offersSignin && (
              <div>
                <button type="button" className="mini-btn" disabled={busy || signinBusy} onClick={signin}>
                  Open sign-in page
                </button>
              </div>
            )}
            {error && <p className="form-error" role="alert">{error}</p>}
            {note && <p className="form-notice" role="status">{note}</p>}
          </div>
          <button type="button" className="mini-btn" disabled={busy} onClick={onClose}>Close</button>
          <button type="submit" className="btn-solid" disabled={!pick || pick.active || busy || signinBusy}>
            {busy ? 'Joining…' : 'Join'}
          </button>
        </div>
      </form>
    </div>
  );
}
