/**
 * FtMatchCard — the match step as a card of an import page: the shared match
 * panel, a word about serial numbers, and the buttons, which stay in view
 * however many columns the client has.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 7
 */
import { useEffect, useRef, type ReactNode } from 'react';

import type { MoveAssetTemplateColumn } from '../../lib/api';
import type { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import FtMatchPanel from './FtMatchPanel';
import '../../styles/initiatives.css';

export const NO_SERIAL_NOTE = "Serial Number isn't matched. With Generate serial numbers on, a row updates an asset on "
  + 'the move only when it has the same name and a generated serial number. Every other row is added as a new asset. '
  + 'With it off, the rows are rejected.';

/** Go to the title of a card that took the place of the one that had the
 *  button: that one went with it, and the page may have been scrolled.
 *  `block` is where in the view the title goes: by default the page scrolls
 *  only as far as it has to, and what is under the title can stay out of view. */
export function goToTitle(title: HTMLElement | null, block: ScrollLogicalPosition = 'nearest') {
  title?.scrollIntoView?.({ block });
  title?.focus({ preventScroll: true });
}

export default function FtMatchCard({ convert, template, submitLabel, busy, error, note, onBack, onSubmit }: {
  convert: ReturnType<typeof useRawFtConvert>;
  template: MoveAssetTemplateColumn[];
  submitLabel: string;
  busy: boolean;
  error: string | null;
  /** What else there is to say beside the buttons. */
  note?: ReactNode;
  onBack: () => void;
  onSubmit: () => void;
}) {
  const titleRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => goToTitle(titleRef.current), []);

  return (
    <div className="init-panel imp-card">
      <div className="imp-card-head">
        <p className="eyebrow-sm imp-card-title" ref={titleRef} tabIndex={-1}>Match columns</p>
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
        {note}
      </div>
    </div>
  );
}
