/**
 * FtMatchLines — how the columns of a From-To (F-T) were matched: the same way
 * as last time, and which ones aren't saved, with the way back to the match
 * step. Under the file on every page that takes a raw F-T, and in its Review.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 7
 */
import { longDate } from '../../lib/format';

export default function FtMatchLines({ savedAt, notSaved, onChange, disabled = false }: {
  /** When the matches it was matched by were saved; null when it isn't matched the same way. */
  savedAt: string | null;
  /** The client's names of the columns that are left out of the file. */
  notSaved: string[];
  /** Opens the match step; no button without it. */
  onChange?: () => void;
  disabled?: boolean;
}) {
  if (!savedAt && !notSaved.length && !onChange) return null;
  return (
    <div className="imp-match-lines">
      {(savedAt || notSaved.length > 0) && (
        <div>
          {savedAt && <p className="page-hint">{`Matched the same way as last time (${longDate(savedAt)})`}</p>}
          {notSaved.length > 0 && <p className="page-hint">{`Not saved: ${notSaved.join(', ')}`}</p>}
        </div>
      )}
      {onChange && (
        <button type="button" className="mini-btn" disabled={disabled} onClick={onChange}>Change matches</button>
      )}
    </div>
  );
}
