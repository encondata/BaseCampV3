/** Email tab: one switch that sends every outgoing email to a test inbox
 *  instead of the real person, and that inbox's address. The switch saves at
 *  once; each save sends only what it changes, and the switch and the status
 *  line show only what the server answers. */

import { useEffect, useState, type FormEvent } from 'react';

import { ApiError, getEmailConfig, putEmailConfig, type EmailConfig } from '../../lib/api';
import { serverFieldErrors } from '../../lib/systemConfig';
import { Switch } from '../Switch';
import '../../styles/settings.css';   // .switch

const SWITCH_LABEL = 'Send all email to a test inbox';

function statusLine({ test_inbox_enabled: on, test_inbox_address: address }: EmailConfig): string {
  if (!on) return 'Off: email goes to the real people.';
  if (!address) return 'On, but there is no address: no email is sent from this environment.';
  return `On: every email goes to ${address}. Nobody else receives email from this environment.`;
}

export default function EmailTab() {
  const [saved, setSaved] = useState<EmailConfig | null>(null);
  const [address, setAddress] = useState('');
  // aboutAddress: the box is at fault, not the save itself.
  const [error, setError] = useState<{ text: string; aboutAddress: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const loaded = await getEmailConfig();
        if (cancelled) return;
        setSaved(loaded);
        setAddress(loaded.test_inbox_address);
      } catch {
        if (!cancelled) setLoadError('Could not load the email settings.');
      }
    })();
    return () => { cancelled = true; };
  }, []);

  /** Shows what the server has. The box follows too, unless something else was typed in it. */
  const show = (cfg: EmailConfig) => {
    if (address === saved?.test_inbox_address) setAddress(cfg.test_inbox_address);
    setSaved(cfg);
  };

  /** Saves and answers the stored values, or null after showing why not. */
  const save = async (cfg: Partial<EmailConfig>): Promise<EmailConfig | null> => {
    setBusy(true);
    setError(null);
    try {
      const updated = await putEmailConfig(cfg);
      show(updated);
      return updated;
    } catch (e) {
      const field = serverFieldErrors(e).test_inbox_address;
      const readOnly = e instanceof ApiError && e.code === 'read_only_mode';
      setError(field
        ? { text: field, aboutAddress: true }
        : { text: readOnly ? e.message : 'Could not save the email settings.', aboutAddress: false });
      // The tab may be out of date, or the save went through and only its answer was lost.
      const stored = await getEmailConfig().catch(() => null);
      if (stored) show(stored);
      return null;
    } finally {
      setBusy(false);
    }
  };

  if (loadError) {
    return <div className="dir-empty" style={{ marginTop: 16 }}><b>{loadError}</b></div>;
  }

  if (!saved) {
    return <p className="page-hint">Loading…</p>;
  }

  const saveAddress = async (alsoTurnOn = false) => {
    const updated = await save({
      test_inbox_address: address, ...(alsoTurnOn ? { test_inbox_enabled: true } : {}),
    });
    if (updated) setAddress(updated.test_inbox_address);
  };

  const unchanged = address === saved.test_inbox_address;

  // Save address, by its button or by Enter in the box.
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!busy && !unchanged) void saveAddress();
  };

  const toggle = (on: boolean) => {
    if (!on) {
      void save({ test_inbox_enabled: false });
    } else if (!address.trim()) {
      setError({ text: 'Enter an address first.', aboutAddress: true });
    } else {
      void saveAddress(true);
    }
  };

  return (
    <div className="sysconf-tab-body">
      <div className="init-panel sysconf-card">
        <div className="sysconf-card-head">
          <p className="eyebrow-sm">Test inbox</p>
          <p className="sysconf-card-desc">
            Send every email from this environment to one address instead of the real person.
          </p>
        </div>
        <div className="sysconf-inline">
          <Switch label={SWITCH_LABEL} checked={saved.test_inbox_enabled} disabled={busy}
                  onChange={toggle} />
          <span className="sysconf-label">{SWITCH_LABEL}</span>
        </div>
        <div className="sysconf-field">
          <label className="sysconf-label" htmlFor="sc-test-inbox">Test inbox address</label>
          <form className="sysconf-inline" noValidate onSubmit={submit}>
            <input id="sc-test-inbox" type="email" maxLength={254} value={address} disabled={busy}
                   aria-invalid={error?.aboutAddress || undefined}
                   aria-describedby={error?.aboutAddress ? 'sc-test-inbox-error' : undefined}
                   onChange={(e) => { setAddress(e.target.value); setError(null); }} />
            <button type="submit" className="mini-btn" disabled={busy || unchanged}>
              Save address
            </button>
          </form>
          {error && <p id="sc-test-inbox-error" className="pf-error" role="alert">{error.text}</p>}
        </div>
        <p className="sysconf-hint" role="status">{statusLine(saved)}</p>
      </div>
    </div>
  );
}
