/** Step 5 — review and create. A summary of every step ("Skipped" for a
 *  skipped one), then Create move: queue the draft, poll it every 1.5 s
 *  ("Creating… N of M"), and show the finish screen. A failure shows its
 *  reason as sentences and the draft stays editable (Back, then Create again).
 *  An answer can be lost on the way here, so the check on the page may not be
 *  the draft's. The draft says which one it has, that one is shown, and Create
 *  is there once it is: nobody creates a move from a check they haven't seen.
 *  A polling 5xx or 429 is treated like a network blip and keeps polling; a
 *  404 or 403 (the draft is gone, or access was lost) stops polling, shows
 *  the error, re-enables Back, and offers "Check again" to resume. */
import { useEffect, useState } from 'react';

import {
  ApiError, createMoveFromSetup, getMoveSetup, getMoveSetupCheck, type ImportJobOut, type MoveSetupDraft,
} from '../../lib/api';
import { assignTags, summaryText, type TagCounts } from '../../lib/bulkContainers';
import { TAG_TYPES, type TagKey } from '../../labels/tagTypes';
import type { InitiativeFormState } from '../../lib/initiatives';
import { jobIsActive } from '../../lib/moveAssetImport';
import {
  MOVE_SETUP_ERRORS, moveSetupError, moveSummaryRows, setupReasons, type MoveSetupLookups,
} from '../../lib/moveSetup';
import { CRATE_MAX, generateNames, TRUCK_MAX } from '../../lib/namingConvention';
import DataTable from '../DataTable';
import WizardFooter from '../common/WizardFooter';
import ImportReport from '../imports/ImportReport';
import MoveSetupFinish from './MoveSetupFinish';
import { useCheckPoll } from './useCheckPoll';

const POLL_MS = 1500;
const LIST_LIMIT = 100;
const NO_FIXES = new Set<string>();
const LOAD_FAILED = "Couldn't load the review.";

/** Why the review couldn't be read, with the draft's own reason if there is one. */
const loadError = (err: unknown) =>
  (err instanceof ApiError && MOVE_SETUP_ERRORS[err.code]) || LOAD_FAILED;

interface Props {
  draft: MoveSetupDraft;
  onDraft: (draft: MoveSetupDraft) => void;
  form: InitiativeFormState;
  lookups: MoveSetupLookups;
  assetJob: ImportJobOut | null;
  /** The draft has this check, or none. `asked` is the page's check when it was asked for. */
  onCheck: (check: ImportJobOut | null, asked: string | null) => void;
  onBack: () => void;
  onFinished: () => void;
}

/** The names a step will create, the first 100 until "Show all". */
function NamesTable({ label, names, tags }: { label: string; names: string[]; tags?: (TagKey | null)[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? names : names.slice(0, LIST_LIMIT);
  return (
    <>
      <DataTable ariaLabel={label}
                 columns={[{ key: 'name', label: 'Name', mono: true },
                           ...(tags ? [{ key: 'tag', label: 'Label tag' }] : [])]}
                 rows={shown.map((name, i) => {
                   const tag = tags?.[i];
                   return { key: name, cells: [name, ...(tags ? [tag ? TAG_TYPES[tag].label : '—'] : [])] };
                 })} />
      {names.length > shown.length && (
        <div className="bulk-actions">
          <button className="mini-btn" type="button" onClick={() => setAll(true)}>Show all {names.length}</button>
        </div>
      )}
    </>
  );
}

export default function ReviewStep({
  draft, onDraft, form, lookups, assetJob, onCheck, onBack, onFinished,
}: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [reasons, setReasons] = useState<string[]>([]);
  const [pollError, setPollError] = useState('');   // terminal poll error (404/403): stops polling
  const running = draft.status === 'queued' || draft.status === 'running';
  const stalled = running && !!pollError;

  // the draft as the server holds it now (the live-saved crate/truck edits included),
  // and its check when that isn't the page's
  const [attempt, setAttempt] = useState(0);
  const [reading, setReading] = useState(true);
  const [readError, setReadError] = useState('');
  useEffect(() => {
    let alive = true;
    const read = async () => {
      setReading(true);
      try {
        const fresh = await getMoveSetup(draft.id);
        if (!alive) return;
        onDraft(fresh);
        const named = fresh.payload?.assets?.check_job_id ?? null;
        const asked = assetJob?.id ?? null;
        if (named !== asked) {
          const check = named === null ? null : await getMoveSetupCheck(draft.id);
          if (!alive) return;
          onCheck(check, asked);
        }
        setReadError('');
      } catch (err) {
        if (alive) setReadError(loadError(err));
      }
      if (alive) setReading(false);
    };
    void read();
    return () => { alive = false; };
  }, [draft.id, attempt]);   // eslint-disable-line react-hooks/exhaustive-deps

  // the draft can have got yet another check between those two
  const isDrafts = (draft.payload?.assets?.check_job_id ?? null) === (assetJob?.id ?? null);
  const loadFailure = readError || (!reading && !isDrafts ? LOAD_FAILED : '');
  const loaded = !reading && !loadFailure;
  const checking = loaded && assetJob !== null && jobIsActive(assetJob);
  useCheckPoll(draft.id, checking ? assetJob.id : null, onCheck, (err) => setReadError(loadError(err)));

  useEffect(() => {
    if (!running || pollError) return undefined;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getMoveSetup(draft.id);
        if (stopped) return;
        onDraft(next);
        if (next.status !== 'queued' && next.status !== 'running') return;
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError && (err.status === 404 || err.status === 403)) {
          setPollError(moveSetupError(err));
          return;
        }
        // a network blip, or a 5xx/429 response: keep polling
      }
      timer = setTimeout(() => void tick(), POLL_MS);
    };
    timer = setTimeout(() => void tick(), POLL_MS);
    return () => { stopped = true; clearTimeout(timer); };
  }, [running, pollError, draft.id, onDraft]);

  useEffect(() => { if (draft.status === 'completed') onFinished(); }, [draft.status, onFinished]);

  if (draft.status === 'completed') return <MoveSetupFinish draft={draft} moveName={form.name.trim()} />;

  const create = async () => {
    setBusy(true);
    setError('');
    setReasons([]);
    setPollError('');
    try {
      onDraft(await createMoveFromSetup(draft.id));
    } catch (err) {
      setError(moveSetupError(err));
      setReasons(setupReasons(err));
    } finally {
      setBusy(false);
    }
  };

  const payload = draft.payload;
  const crates = payload?.crates ?? null;
  const trucks = payload?.trucks ?? null;
  const crateNames = crates ? generateNames(crates.convention, crates.count, crates.start, CRATE_MAX).names : [];
  const truckNames = trucks ? generateNames(trucks.convention, trucks.count, trucks.start, TRUCK_MAX).names : [];
  const crateTags = (crates?.tags ?? {}) as TagCounts;
  const typeLabel = lookups.containerTypes.find((t) => t.key === crates?.container_type)?.label
    ?? crates?.container_type ?? '';
  const failedReasons = draft.status === 'failed' ? draft.results?.reasons ?? [] : [];
  const progress = draft.total_rows > 0
    ? `Creating… ${draft.processed_rows} of ${draft.total_rows}` : 'Creating the move…';

  return (
    <>
      <section className="bulk-section">
        <p className="eyebrow-sm">The move</p>
        <DataTable ariaLabel="The move" columns={[{ key: 'field', label: 'Field' }, { key: 'value', label: 'Value' }]}
                   rows={moveSummaryRows(form, lookups).map(([k, v]) => ({ key: k, cells: [k, v] }))} />
      </section>

      <section className="bulk-section">
        <p className="eyebrow-sm">From-To assets</p>
        {!payload?.assets ? <p className="page-hint">Skipped</p>
          : isDrafts && assetJob?.results
            ? <ImportReport job={assetJob} fixedTexts={NO_FIXES} onFix={() => undefined}
                            canAddModels={false} canChangeModels={false} readOnly pagingOnlyWhenNeeded />
            : <p className="page-hint">{payload.assets.filename}</p>}
      </section>

      <section className="bulk-section">
        <p className="eyebrow-sm">Crates</p>
        {!crates ? <p className="page-hint">Skipped</p>
          : crateNames.length === 0 ? <p className="page-hint">No crates</p>
          : (<>
              <p className="page-hint">
                {summaryText(crateNames.length, crateTags, 'crate', typeLabel || 'No crate type')}
              </p>
              <NamesTable label="Crates" names={crateNames} tags={assignTags(crateNames.length, crateTags)} />
            </>)}
      </section>

      <section className="bulk-section">
        <p className="eyebrow-sm">Trucks</p>
        {!trucks ? <p className="page-hint">Skipped</p>
          : truckNames.length === 0 ? <p className="page-hint">No trucks</p>
          : <NamesTable label="Trucks" names={truckNames} />}
      </section>

      {draft.status === 'failed' && (
        <div className="dir-empty">
          <b>The move was not created</b>
          {MOVE_SETUP_ERRORS[draft.error ?? ''] ?? MOVE_SETUP_ERRORS.worker_error}
          {failedReasons.length > 0 && (
            <ul className="ms-reasons">{failedReasons.map((r) => <li key={r}>{r}</li>)}</ul>
          )}
        </div>
      )}
      {reasons.length > 0 && (
        <div>
          <p className="pf-error">{error}</p>
          <ul className="ms-reasons">{reasons.map((r) => <li key={r}>{r}</li>)}</ul>
        </div>
      )}
      {running && !stalled && <p className="set-note">{progress}</p>}
      {stalled && (
        <div>
          <p className="pf-error">{pollError}</p>
          <div className="bulk-actions">
            <button className="mini-btn" type="button" onClick={() => setPollError('')}>Check again</button>
          </div>
        </div>
      )}

      {!running && loadFailure && (
        <div className="imp-load-failed">
          <p className="pf-error">{loadFailure}</p>
          <button className="mini-btn" type="button" disabled={reading} onClick={() => setAttempt((n) => n + 1)}>
            Try again
          </button>
        </div>
      )}

      <WizardFooter onBack={stalled || !running ? onBack : undefined} onNext={() => void create()}
                    nextLabel={running ? 'Creating…' : 'Create move'}
                    nextDisabled={stalled || (!running && (!loaded || checking))}
                    note={running ? undefined : reading ? 'Loading the review…' : checking ? 'Checking the file…' : undefined}
                    busy={busy || (running && !stalled)}
                    error={reasons.length > 0 || stalled ? '' : error} />
    </>
  );
}
