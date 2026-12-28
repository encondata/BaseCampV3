/** Move-assets bulk import: upload -> match -> validate report -> commit ->
 *  results. The heavy lifting happens in the separate API worker, and the
 *  check and the import render from the polled import job.
 *
 *  The page reads as a true four-step sequence: Upload, Match, Review, Import
 *  (see `currentStep` below). A client's raw F-T is read and matched in this
 *  browser (useRawFtConvert), and only a cleaned copy is uploaded; the move
 *  remembers the matches, so the client's next version goes through without
 *  asking. A file in our own template has nothing to match.
 *  Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';
import { useRawFtConvert } from '../components/bulk/rawFt/useRawFtConvert';
import FtMatchCard, { NO_SERIAL_NOTE } from '../components/imports/FtMatchCard';
import FtMatchLines from '../components/imports/FtMatchLines';
import ImportProgress from '../components/imports/ImportProgress';
import ImportReport from '../components/imports/ImportReport';
import ImportUploadFields, { ImportTemplateLinks } from '../components/imports/ImportUploadFields';
import FixMakeModelDialog from '../components/initiatives/FixMakeModelDialog';
import {
  cancelImportJob, commitImportJob, createMoveAssetImportJob, getFtMatches,
  getImportJob, getInitiative, getMoveAssetTemplateColumns, reprocessImportJob,
  type ClientChoice, type FtMatches, type ImportJobOut, type InitiativeDetail, type MoveAssetTemplateColumn,
} from '../lib/api';
import {
  CHOICES_HINT, conflictSerials, countDetails, etaSeconds, importErrorMessage, jobFailure, jobIsActive,
  rowsPerSecond, type SpeedSample,
} from '../lib/moveAssetImport';
import { clearHandedOffImportFile, peekHandedOffImportFile } from '../lib/importHandoff';
import '../styles/directory.css';
import '../styles/initiatives.css';
import '../styles/profile.css';

const POLL_MS = 2000;
const FT_SETUP_LOADING = 'Loading the column matches…';
const FT_SETUP_FAILED = "Couldn't load the column matches. Reload the page to try again.";

type Step = 1 | 2 | 3 | 4;

const STEPS: { n: Step; label: string }[] = [
  { n: 1, label: 'Upload' },
  { n: 2, label: 'Match' },
  { n: 3, label: 'Review' },
  { n: 4, label: 'Import' },
];

/** Which of the four steps is current. `matching` is whether the match card is
 *  open, which it never is with a job on the page; the rest is by the polled job.
 *  - no job, or a check that failed or was cancelled: step 1, there is
 *    nothing to review.
 *  - a check that is running or done: step 3, a file that needs no
 *    matching has passed step 2.
 *  - any commit-phase status (queued/running/completed/failed/cancelled):
 *    step 4 — once a commit job exists the user has moved on to
 *    importing, whether it's still running, finished, or ended badly. */
function currentStep(job: ImportJobOut | null, matching: boolean): Step {
  if (matching) return 2;
  if (!job) return 1;
  if (job.phase === 'commit') return 4;
  return jobIsActive(job) || job.status === 'completed' ? 3 : 1;
}

function ImportStepper({ step }: { step: Step }) {
  return (
    <div className="imp-stepper">
      {STEPS.map((s, i) => (
        <div key={s.n} className="imp-stepper-item">
          <span className={`imp-stepper-dot${
            s.n < step ? ' done' : s.n === step ? ' active' : ''}`}>
            {s.n < step ? (
              <svg viewBox="0 0 12 12" fill="none" stroke="currentColor"
                   strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                <path d="M2 6.5 4.8 9.5 10 2.8" />
              </svg>
            ) : s.n}
          </span>
          <span className={`imp-stepper-label${s.n === step ? ' active' : ''}`}>
            {s.label}
          </span>
          {i < STEPS.length - 1 && <span className="imp-stepper-line" />}
        </div>
      ))}
    </div>
  );
}

const NO_COLUMNS: MoveAssetTemplateColumn[] = [];

/** What a file is matched by: our template's columns, and the matches the move
 *  remembers. `ready` is false until both are there, and again from `readSaved`,
 *  for after an upload that saved its own, until the new ones are. `saved` keeps
 *  the earlier ones meanwhile, for the file that is on the page: with none at
 *  all, a column that was held back last time would be sent. */
function useFtSetup(moveId: string | undefined) {
  const [template, setTemplate] = useState<MoveAssetTemplateColumn[] | null>(null);
  const [templateFailed, setTemplateFailed] = useState(false);
  const [saved, setSaved] = useState<FtMatches | null>(null);
  const [savedIs, setSavedIs] = useState<'loading' | 'current' | 'failed'>('loading');
  const lastRead = useRef(0);

  useEffect(() => {
    getMoveAssetTemplateColumns().then(setTemplate).catch(() => setTemplateFailed(true));
  }, []);

  const readSaved = useCallback(() => {
    if (!moveId) return;
    const token = ++lastRead.current;                         // an earlier answer can come later
    setSavedIs('loading');
    getFtMatches(moveId)
      .then((matches) => {
        if (token !== lastRead.current) return;
        setSaved(matches);
        setSavedIs('current');
      })
      .catch(() => { if (token === lastRead.current) setSavedIs('failed'); });
  }, [moveId]);
  useEffect(readSaved, [readSaved]);

  return {
    template: template ?? NO_COLUMNS, saved, readSaved,
    ready: template !== null && savedIs === 'current',
    failed: templateFailed || savedIs === 'failed',
  };
}

export default function ImportMoveAssets() {
  const { id } = useParams<{ id: string }>();
  const { can, person } = useAuth();
  const canAddModels = can('asset_models', 'add');
  const canChangeModels = can('asset_models', 'change');
  const [initiative, setInitiative] = useState<InitiativeDetail | null>(null);
  // A file Convert Raw F-T handed off for this move: peeked (not consumed) so a
  // StrictMode double-init sees it, then cleared in the mount effect below.
  // It is cleaned and matched already: it goes up as it came, until another
  // file is picked.
  const [handedOff, setHandedOff] = useState(() => peekHandedOffImportFile(id));
  useEffect(() => { clearHandedOffImportFile(id); }, [id]);
  const ftSetup = useFtSetup(id);
  const convert = useRawFtConvert(ftSetup.template, ftSetup.saved);
  const [matching, setMatching] = useState(false);            // the match card is open
  // The job that checks an upload, the client's file it is of, and how that
  // file was matched then; null for one with nothing to say about that.
  const [checked, setChecked] = useState<
    { jobId: string; file: File | null; lines: { savedAt: string | null; notSaved: string[] } | null } | null>(null);
  const [mode, setMode] = useState('fuzzy');
  const [generateSerials, setGenerateSerials] = useState(true);
  const [job, setJob] = useState<ImportJobOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const samplesRef = useRef<SpeedSample[]>([]);
  const [speed, setSpeed] = useState(0);

  // Which unmatched make/model strings have been fixed (created/mapped) this
  // session, keyed lowercase — flips a group's card entry to "ready to
  // reprocess" without waiting on a refetch. Reset whenever the polled job
  // itself changes (a fresh upload or a reprocess child both start clean).
  const [fixedTexts, setFixedTexts] = useState<Set<string>>(new Set());
  useEffect(() => { setFixedTexts(new Set()); }, [job?.id]);

  // Continue/Skip per serial that belongs to another client — held here so
  // Import can wait for every one; cleared with each new polled job.
  const [choices, setChoices] = useState<Record<string, ClientChoice>>({});
  useEffect(() => { setChoices({}); }, [job?.id]);

  // The row/group currently open in FixMakeModelDialog, or null when closed.
  const [fixTarget, setFixTarget] = useState<
    { text: string; make: string; model: string } | null>(null);
  const closeFix = useCallback(() => setFixTarget(null), []);
  const markFixed = useCallback((text: string) => {
    setFixedTexts((s) => new Set(s).add(text.toLowerCase()));
    setFixTarget(null);
  }, []);

  useEffect(() => {
    if (!id) return;
    void getInitiative(id).then(setInitiative)
      .catch((e) => setError(importErrorMessage(e)));
  }, [id]);

  // poll while the job is active
  useEffect(() => {
    if (!job || !jobIsActive(job)) return undefined;
    const timer = setInterval(() => {
      void getImportJob(job.id).then((next) => {
        // not one that was taken off the page while this was on its way
        setJob((current) => (current?.id === next.id ? next : current));
        samplesRef.current = [...samplesRef.current.slice(-5),
          { at: Date.now(), processed: next.processed_rows }];
        setSpeed(rowsPerSecond(samplesRef.current));
      }).catch(() => undefined);   // transient poll failures: keep polling
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [job]);

  /** Start a job and show it. `fn` gives null when there is nothing to start one with. */
  const run = useCallback(async (
    fn: () => Promise<ImportJobOut> | null, onStarted?: (next: ImportJobOut) => void,
  ) => {
    setBusy(true);
    setError(null);
    try {
      const next = await fn();
      if (!next) return;
      samplesRef.current = [];
      setSpeed(0);
      setJob(next);
      onStarted?.(next);
    } catch (e) {
      setError(importErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }, []);

  // convert.reset clears the file-input's DOM value too — a browser won't
  // re-fire onChange for the same path unless the element's value is cleared
  // first, so re-picking the exact same file after "Import another file" /
  // "Start over" would otherwise silently no-op.
  const resetImport = () => {
    setJob(null);
    setError(null);
    setHandedOff(null);
    setMatching(false);
    convert.reset();
  };

  /** Match the file that is on the page. A check that is there, of this file or
   *  an earlier one, leaves the page as with Start over. */
  const openMatch = () => {
    setJob(null);
    setError(null);
    setMatching(true);
  };

  // A file in our own template has nothing to say about how it was matched, and
  // a handed-off one was matched on the page it came from.
  const lines = convert.sheet && convert.ready !== 'as-is'
    ? { savedAt: convert.savedAt, notSaved: convert.stripped } : null;

  /** Send the file to be checked: the cleaned copy, never the client's own. */
  const validate = () => void run(
    () => {
      const cleaned = handedOff ?? convert.upload();
      return id && cleaned
        ? createMoveAssetImportJob(id, cleaned.file, { makeModelMode: mode, generateSerials, ft: cleaned.ft })
        : null;
    },
    (next) => {
      setChecked({ jobId: next.id, file: convert.file, lines });
      setMatching(false);
      ftSetup.readSaved();
    });

  const isMove = !initiative || initiative.initiative_type === 'move';
  const active = job !== null && jobIsActive(job);
  const eta = job && active ? etaSeconds(job, speed) : null;
  const step = currentStep(job, matching);
  // a file that was read here was matched by what was there then; one handed off has to wait for it
  const canGoOn = handedOff ? ftSetup.ready
    : convert.sheet !== null && (convert.needsMatch || convert.matched > 0);

  // The lines about the matches stand under the file, and move to Review with
  // its check; a check that failed or was cancelled has no Review.
  const checkEndedEarly = step === 1 && job?.id === checked?.jobId;
  const isChecked = job !== null && checked?.file === convert.file && !checkEndedEarly;
  const fileLines = isChecked ? null : lines;
  const reviewLines = job?.phase === 'validate' && job.id === checked?.jobId ? checked.lines : null;

  return (
    <div className="portal-page">
      <Link to={id ? `/initiatives/${id}` : '/initiatives'} className="idet-back">
        ← Back to move
      </Link>

      <div className="dir-head">
        <div>
          <div className="eyebrow">Bulk import</div>
          <h1 className="page-title">{initiative?.name ?? 'Loading…'}</h1>
        </div>
      </div>

      {initiative && !isMove && (
        <div className="dir-empty" style={{ marginTop: 16 }}>
          <b>Imports only apply to moves.</b>
        </div>
      )}

      {isMove && (
        <>
          <ImportStepper step={step} />

          {job?.options?.reprocess_of && (
            <p className="page-hint imp-reprocess-banner">
              Reprocessing {job.options.only_rows?.length ?? ''} flagged rows from the earlier run.
            </p>
          )}

          {error && !matching && <p className="pf-error" style={{ marginTop: -6, marginBottom: 16 }}>{error}</p>}

          {matching && (
            <FtMatchCard convert={convert} template={ftSetup.template} busy={busy} error={error}
                         submitLabel={busy ? 'Validating…' : 'Validate file'}
                         onBack={() => { setMatching(false); setError(null); }} onSubmit={validate} />
          )}

          {!active && !matching && (
            <div className="init-panel imp-card">
              <div className="imp-card-head">
                <p className="eyebrow-sm">Upload</p>
                <ImportTemplateLinks busy={busy} />
              </div>

              <ImportUploadFields file={handedOff?.file ?? convert.file}
                                  onFile={(f) => { setHandedOff(null); void convert.onFile(f); }}
                                  mode={mode} onMode={setMode}
                                  generateSerials={generateSerials}
                                  onGenerateSerials={setGenerateSerials}
                                  busy={busy} dropDisabled={!ftSetup.ready || convert.busy}
                                  inputRef={convert.inputRef}
                                  fileNote={(
                                    <>
                                      {handedOff && <p className="page-hint">This file came from Convert Raw F-T.</p>}
                                      {convert.busy && <p className="page-hint">Reading the file…</p>}
                                      {convert.error && <p className="pf-error">{convert.error}</p>}
                                      {ftSetup.failed && <p className="pf-error">{FT_SETUP_FAILED}</p>}
                                      {!ftSetup.ready && !ftSetup.failed && <p className="page-hint">{FT_SETUP_LOADING}</p>}
                                      {fileLines && (
                                        <FtMatchLines {...fileLines} disabled={busy}
                                                      onChange={convert.needsMatch ? undefined : openMatch} />
                                      )}
                                      {fileLines && !convert.needsMatch && !convert.serialMatched && (
                                        <p className="page-hint">{NO_SERIAL_NOTE}</p>
                                      )}
                                    </>
                                  )} />

              <div className="imp-card-foot">
                <button className="btn-solid" type="button"
                        disabled={busy || !canGoOn}
                        onClick={convert.needsMatch ? openMatch : validate}>
                  {busy ? 'Validating…' : convert.needsMatch ? 'Match columns' : 'Validate file'}
                </button>
              </div>
            </div>
          )}

          {job && active && (
            <div className="init-panel imp-card">
              <p className="eyebrow-sm">
                {job.phase === 'commit' ? 'Importing rows…' : 'Checking the file…'}
              </p>

              <ImportProgress job={job} speed={speed} eta={eta} />

              <div className="imp-card-foot">
                <button className="mini-btn" type="button" disabled={busy}
                        onClick={() => void run(() => cancelImportJob(job.id))}>
                  Cancel
                </button>
              </div>
            </div>
          )}

          {job && !active && (
            <div className="init-panel imp-card">
              {job.status === 'failed' && (
                <div className="dir-empty">
                  <b>Import failed</b>
                  {jobFailure(job.error, job.phase, 'Something went wrong — try again.')}
                </div>
              )}

              {job.status === 'cancelled' && (
                <p className="page-hint" style={{ margin: 0 }}>
                  {job.phase === 'commit'
                    ? `Import cancelled — ${job.processed_rows} rows were already committed.`
                    : 'Validation cancelled.'}
                </p>
              )}

              {job.status === 'completed' && job.results && (() => {
                const counts = countDetails(job.results.details);
                const flagged = job.phase === 'validate'
                  ? conflictSerials(job.results.details) : [];
                const flaggedRows = job.results.details.filter((d) => d.status === 'conflict');
                const continued = flaggedRows.filter(
                  (d) => choices[d.serial_number.toLowerCase()] === 'continue').length;
                const choicesDone = flagged.every((x) => choices[x]);
                const committable = counts.created + counts.updated + continued;
                const skippable = counts.review + counts.error;
                const headline = job.phase === 'validate'
                  ? (committable > 0 ? `Ready to import ${committable} rows` : 'Nothing to import')
                  : `Imported: ${counts.created} created, ${counts.updated} updated`
                    + (counts.skipped > 0 ? `, ${counts.skipped} skipped` : '');

                return (
                  <>
                    <div className="imp-card-head">
                      <p className="eyebrow-sm">
                        {job.phase === 'commit' ? 'Import complete' : 'Review'}
                      </p>
                      <span className="imp-missing-actions">
                        <button type="button" className="mini-btn"
                                onClick={async () => {
                                  const m = await import('../lib/importReport');
                                  m.downloadImportReport(m.buildImportReport({
                                    job,
                                    moveName: initiative?.name ?? '',
                                    generatedBy: person?.display_name ?? '',
                                  }));
                                }}>
                          Download report (.xlsx)
                        </button>
                        {job.phase === 'validate' && (
                          <button type="button" className="imp-link-btn" disabled={busy} onClick={resetImport}>
                            Start over
                          </button>
                        )}
                      </span>
                    </div>
                    {reviewLines && (
                      <FtMatchLines {...reviewLines} disabled={busy}
                                    onChange={checked?.file === convert.file ? openMatch : undefined} />
                    )}
                    <h2 className="imp-report-headline">{headline}</h2>

                    <ImportReport job={job} fixedTexts={fixedTexts} onFix={setFixTarget}
                                  canAddModels={canAddModels} canChangeModels={canChangeModels}
                                  choices={choices} onChoicesChange={setChoices}
                                  clientId={initiative?.client_id ?? null}
                                  clientName={initiative?.client_name ?? null} />

                    {job.phase === 'validate' && (
                      <div className="imp-card-foot">
                        <button className="btn-solid" type="button"
                                disabled={busy || committable === 0 || !choicesDone}
                                onClick={() => void run(() => commitImportJob(
                                  job.id, flagged.length > 0
                                    ? Object.fromEntries(flagged.map((x) => [x, choices[x]]))
                                    : undefined))}>
                          {busy ? 'Importing…' : `Import ${committable} rows`}
                        </button>
                        {!choicesDone && <span className="page-hint">{CHOICES_HINT}</span>}
                        {counts.review > 0 && can('initiatives', 'change') && (
                          <button className="mini-btn" type="button" disabled={busy}
                                  onClick={() => {
                                    setFixedTexts(new Set());
                                    void run(() => reprocessImportJob(job.id));
                                  }}>
                            {busy ? 'Reprocessing…' : `Reprocess ${counts.review} flagged`}
                          </button>
                        )}
                        {skippable > 0 && (
                          <span className="page-hint">
                            Review and error rows will be skipped.
                          </span>
                        )}
                      </div>
                    )}

                    {job.phase === 'commit' && (
                      <div className="imp-card-foot">
                        <Link className="imp-link-btn" to={id ? `/initiatives/${id}` : '/initiatives'}>
                          Back to move
                        </Link>
                        <button className="mini-btn" type="button" disabled={busy} onClick={resetImport}>
                          Import another file
                        </button>
                        {counts.review > 0 && can('initiatives', 'change') && (
                          <button className="btn-solid" type="button" disabled={busy}
                                  onClick={() => {
                                    setFixedTexts(new Set());
                                    void run(() => reprocessImportJob(job.id));
                                  }}>
                            {busy ? 'Reprocessing…' : `Reprocess ${counts.review} flagged`}
                          </button>
                        )}
                      </div>
                    )}
                  </>
                );
              })()}
            </div>
          )}
        </>
      )}

      {fixTarget && (
        <FixMakeModelDialog
          text={fixTarget.text}
          make={fixTarget.make}
          model={fixTarget.model}
          onClose={closeFix}
          onFixed={markFixed}
        />
      )}
    </div>
  );
}
