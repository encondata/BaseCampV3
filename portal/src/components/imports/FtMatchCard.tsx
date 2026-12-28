/**
 * FtMatchCard — the match step as a card of an import page: the shared match
 * panel, a word about serial numbers, and the buttons, which stay in view
 * however many columns the client has.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 7
 */
import { useEffect, useRef } from 'react';

import type { MoveAssetTemplateColumn } from '../../lib/api';
import type { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import FtMatchPanel from './FtMatchPanel';
import '../../styles/initiatives.css';

export const NO_SERIAL_NOTE = "Serial Number isn't matched. With Generate serial numbers on, every row is added "
  + 'as a new asset. With it off, the rows are rejected.';

export default function FtMatchCard({ convert, template, submitLabel, busy, error, onBack, onSubmit }: {
  convert: ReturnType<typeof useRawFtConvert>;
  template: MoveAssetTemplateColumn[];
  submitLabel: string;
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onSubmit: () => void;
}) {
  // the button that opened the card went with the card it was on, which may have been scrolled
  const titleRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    titleRef.current?.scrollIntoView?.({ block: 'nearest' });
    titleRef.current?.focus({ preventScroll: true });
  }, []);

  return (
    <div className="init-panel imp-card">
      <div className="imp-card-head">
        <p className="eyebrow-sm imp-match-title" ref={titleRef} tabIndex={-1}>Match columns</p>
      </div>
      <div className="bulk-import ftc-pane">
        {!convert.serialMatched && <p className="set-note">{NO_SERIAL_NOTE}</p>}
        <FtMatchPanel convert={convert} template={template} />
      </div>
      <div className="imp-card-foot imp-match-foot">
        {/* the second click of a double-click on the button that opened this card can land here */}
        <button className="btn-solid" type="button" disabled={busy || convert.matched === 0}
                onClick={(e) => { if (e.detail < 2) onSubmit(); }}>
          {submitLabel}
        </button>
        <button className="mini-btn" type="button" disabled={busy} onClick={onBack}>Back</button>
        {error && <span className="pf-error">{error}</span>}
      </div>
    </div>
  );
}
