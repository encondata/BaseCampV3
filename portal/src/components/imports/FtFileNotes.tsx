/**
 * FtFileNotes — what there is to say under the drop zone of a page that
 * imports a From-To (F-T): that the file is being read, what went wrong, how
 * its columns were matched, and that it has no serial numbers.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 7
 */
import type { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import { NO_SERIAL_NOTE } from './FtMatchCard';
import FtMatchLines from './FtMatchLines';
import type { useFtSetup } from './useFtSetup';

const LOADING = 'Loading the column matches…';
const FAILED = "Couldn't load the column matches.";

/** How the columns of a file were matched; see FtMatchLines. */
export interface MatchLines { savedAt: string | null; notSaved: string[] }

/** The lines for the file that is read; null without one. A file in our own
 *  template has nothing to say about how it was matched. */
export const matchLines = (convert: ReturnType<typeof useRawFtConvert>): MatchLines | null =>
  (convert.sheet && convert.ready !== 'as-is' ? { savedAt: convert.savedAt, notSaved: convert.stripped } : null);

export default function FtFileNotes({ convert, setup, lines, disabled, onChange, canTryAgain = false }: {
  convert: ReturnType<typeof useRawFtConvert>;
  setup: ReturnType<typeof useFtSetup>;
  /** Null for no lines: there is no file, or its lines are elsewhere on the page. */
  lines: MatchLines | null;
  disabled: boolean;
  /** Opens the match step. */
  onChange: () => void;
  /** Reloading the page would lose what is on it, so a failed read is tried again from here. */
  canTryAgain?: boolean;
}) {
  return (
    <>
      {convert.busy && <p className="page-hint">Reading the file…</p>}
      {convert.error && <p className="pf-error">{convert.error}</p>}
      {setup.failed && (canTryAgain ? (
        <div className="imp-load-failed">
          <p className="pf-error">{FAILED}</p>
          <button type="button" className="mini-btn" disabled={setup.isRetrying} onClick={setup.tryAgain}>
            Try again
          </button>
        </div>
      ) : <p className="pf-error">{`${FAILED} Reload the page to try again.`}</p>)}
      {!setup.ready && !setup.failed && <p className="page-hint">{LOADING}</p>}
      {lines && <FtMatchLines {...lines} disabled={disabled} onChange={convert.needsMatch ? undefined : onChange} />}
      {lines && !convert.needsMatch && !convert.serialMatched && <p className="page-hint">{NO_SERIAL_NOTE}</p>}
    </>
  );
}
