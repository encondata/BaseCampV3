/** The web kiosk's Scan type dialog: opened from the footer on the Scanning
 *  page. Lists the scan types a web kiosk offers (Kiosk Setup's list) and
 *  saves a pick server first. The card, not a row, takes focus on open, so a
 *  scanner's keystrokes and Enter pick nothing. */

import { createContext, useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, getSetupOptions, type SetupOptionScanType } from '../lib/api';
import { useKioskSetup } from '../lib/kioskSetup';
import { saveScanType, webScanTypes } from '../lib/scanTypePicker';

/** True while the dialog is open. The footer provides it, and the Scanning
 *  page reads it to stop pulling focus. */
export const ScanTypePickerOpenContext = createContext(false);

export default function ScanTypeDialog({ onClose }: { onClose: () => void }) {
  const [setup] = useKioskSetup();
  const current = setup?.scanStatus ?? '';
  const [types, setTypes] = useState<SetupOptionScanType[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState<string | null>(null);
  const [error, setError] = useState('');
  const cardRef = useRef<HTMLDivElement>(null);
  const alive = useRef(true);
  const loadSeq = useRef(0);
  const savingRef = useRef<string | null>(null);

  const load = useCallback(() => {
    const seq = ++loadSeq.current;
    setTypes(null);
    setLoadFailed(false);
    getSetupOptions().then(
      (o) => {
        if (!alive.current || seq !== loadSeq.current) return;
        setTypes(webScanTypes(o.scan_types));
      },
      () => {
        if (!alive.current || seq !== loadSeq.current) return;
        setLoadFailed(true);
      },
    );
  }, []);

  useEffect(() => {
    alive.current = true;
    cardRef.current?.focus();
    load();
    return () => { alive.current = false; };
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (e.key === 'Escape' && savingRef.current === null) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const pick = (key: string) => {
    if (savingRef.current !== null) return;
    if (key === current) { onClose(); return; }
    savingRef.current = key;
    setSaving(key);
    setError('');
    saveScanType(key).then(
      () => {
        savingRef.current = null;
        if (!alive.current) return;
        setSaving(null);
        onClose();
      },
      (e: unknown) => {
        savingRef.current = null;
        if (!alive.current) return;
        setSaving(null);
        const code = e instanceof ApiError ? e.code : 'unknown_error';
        setError(`Couldn't change the scan type (${code}). Try again.`);
      },
    );
  };

  const busy = saving !== null;
  return (
    <div className="modal-scrim"
         onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div ref={cardRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label="Scan type"
           className="modal-card reports-modal-card rgm-card stp-card">
        <div className="modal-head">
          <h3>Scan type</h3>
        </div>
        <div className="modal-body stp-body">
          {error && <p className="form-error" role="alert">{error}</p>}
          {loadFailed ? (
            <>
              <p className="form-error" role="alert">Couldn&apos;t load the scan types.</p>
              <button type="button" className="mini-btn" onClick={load}>Retry</button>
            </>
          ) : types === null ? (
            <p className="page-hint">Loading scan types…</p>
          ) : (
            <div className="stp-list">
              {types.map((t) => (
                <button key={t.key} type="button" className="stp-row" disabled={busy}
                        aria-current={t.key === current ? 'true' : undefined}
                        onClick={() => pick(t.key)}>
                  <span className="stp-dot" style={{ background: t.color }} />
                  <span className="stp-label">{saving === t.key ? 'Saving…' : t.label}</span>
                  {t.key === current && <span className="stp-check">✓</span>}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="modal-foot">
          <button type="button" className="mini-btn" disabled={busy} onClick={onClose}>Cancel</button>
        </div>
      </div>
    </div>
  );
}
