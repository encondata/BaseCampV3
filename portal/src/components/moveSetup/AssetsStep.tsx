/** Step 2 — the From-To file. It is read and matched in the browser, as on
 *  the move import page, and only the cleaned copy is uploaded: the match
 *  card takes this step's whole place while it is open. Upload runs the same
 *  background check that page runs (no move yet); the review matches that
 *  page — counts, per-row list, Fix make/model — and Check again re-checks
 *  the whole file. Rows that still need review are not imported.
 *  The file and its matches are the page's (useAssetsFile). While there is no
 *  telling whether an upload was taken, the check the page has can't be used. */
import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react';

import { useAuth } from '../../auth/AuthContext';
import {
  ApiError, getMoveSetupCheck, putMoveSetupChoices, recheckMoveSetupAssets,
  type ClientChoice, type ImportJobOut, type MoveSetupDraft,
} from '../../lib/api';
import {
  CHOICES_HINT, checkClientId, choiceMap, choicesKey, conflictSerials, countDetails,
  IMPORT_ERRORS, jobFailure, jobIsActive,
} from '../../lib/moveAssetImport';
import { moveSetupError } from '../../lib/moveSetup';
import WizardFooter from '../common/WizardFooter';
import FtFileNotes from '../imports/FtFileNotes';
import FtMatchCard, { goToTitle } from '../imports/FtMatchCard';
import FtMatchLines from '../imports/FtMatchLines';
import ImportProgress from '../imports/ImportProgress';
import ImportReport, { type FixTarget } from '../imports/ImportReport';
import ImportUploadFields, { ImportTemplateLinks } from '../imports/ImportUploadFields';
import FixMakeModelDialog from '../initiatives/FixMakeModelDialog';
import type { useAssetsFile } from './useAssetsFile';
import { useSkip } from './useSkip';

const POLL_MS = 1500;
const UNKNOWN = "We couldn't tell whether the file was uploaded.";

/** An answer about a check, which can come late: for the check the page has now, or for none. */
const ifCurrent = (next: ImportJobOut) => (current: ImportJobOut | null) =>
  (current?.id === next.id ? next : current);

interface Props {
  draft: MoveSetupDraft;
  /** the move's client, resolved from the draft's client id */
  clientName?: string | null;
  job: ImportJobOut | null;
  setJob: Dispatch<SetStateAction<ImportJobOut | null>>;
  assetsFile: ReturnType<typeof useAssetsFile>;
  onBack: () => void;
  onSkip: () => Promise<void>;
  onNext: () => void;
}

export default function AssetsStep({
  draft, clientName, job, setJob, assetsFile, onBack, onSkip, onNext,
}: Props) {
  const { can } = useAuth();
  const { convert, setup, isLost } = assetsFile;
  const [matching, setMatching] = useState(false);            // the match card is open
  // the Upload card is shown over the Review: for another file, or to send the one in the page again
  const [replacing, setReplacing] = useState<'other' | 'again' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [fixedTexts, setFixedTexts] = useState<Set<string>>(new Set());
  const [fixTarget, setFixTarget] = useState<FixTarget | null>(null);
  const { skipping, skip } = useSkip(onSkip, setError);
  const locked = busy || skipping;
  useEffect(() => { setFixedTexts(new Set()); }, [job?.id]);

  // Continue/Skip per serial that belongs to another client. Saved to the
  // draft once every flagged serial has a choice; Next waits for the save.
  const [choices, setChoices] = useState<Record<string, ClientChoice>>({});
  const [choicesError, setChoicesError] = useState('');       // the last save failed
  const lastSave = useRef(0);
  const stored = choiceMap(job?.options?.client_choices);
  const storedKey = choicesKey(stored);
  const jobKey = job ? `${job.id}:${job.finished_at ?? ''}` : '';
  useEffect(() => {
    lastSave.current += 1;                                    // one for an earlier check is no longer ours
    setChoices(stored);
    setChoicesError('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobKey]);
  // saved before this step was left and opened again, and answered since
  useEffect(() => {
    setChoices((current) => ({ ...stored, ...current }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedKey]);

  // poll the draft's check while it is running: one request at a time,
  // stopped on unmount; a network blip keeps polling, an API error stops.
  // Polled by draft id, not the check job's own id — GET
  // /bulk/move-setup/{id}/assets serves whichever check the draft
  // currently holds, so this never touches the initiatives:change-gated
  // /initiatives/assets/import-jobs route.
  const active = job !== null && jobIsActive(job);
  useEffect(() => {
    if (!active) return undefined;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getMoveSetupCheck(draft.id);
        if (stopped) return;
        setJob(ifCurrent(next));
        if (!jobIsActive(next)) return;
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError) { setError(moveSetupError(err)); return; }
      }
      timer = setTimeout(() => void tick(), POLL_MS);
    };
    timer = setTimeout(() => void tick(), POLL_MS);
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, draft.id, setJob]);

  /** Get a check and show it. `fn` gives null when there is none to get. */
  const run = async (fn: () => Promise<ImportJobOut | null>) => {
    // the file on the Upload card stays there, if it turns out that it has to be sent again
    if (isLost && !matching && job?.status === 'completed') setReplacing('again');
    setBusy(true);
    setError('');
    try {
      const next = await fn();
      if (!next) return;
      setJob(next);
      setReplacing(null);
      setMatching(false);
    } catch (err) {
      setError(moveSetupError(err));
    } finally {
      setBusy(false);
    }
  };

  const checkFile = () => void run(() => assetsFile.send(job?.id));
  const openMatch = () => {
    setError('');
    setMatching(true);
  };
  const closeMatch = () => {
    setError('');
    setMatching(false);
  };
  const titleRef = useRef<HTMLParagraphElement>(null);        // of the card that is shown
  const wasMatching = useRef(false);
  useEffect(() => {
    if (wasMatching.current && !matching) goToTitle(titleRef.current);
    wasMatching.current = matching;
  }, [matching]);

  const showUpload = !active && (job === null || replacing !== null || isLost || job.status !== 'completed');
  const checked = job?.status === 'completed' && !!job.results && !replacing && !isLost;
  // a different file is asked for: the one that was checked stays with its Review
  const isEmpty = replacing === 'other' && assetsFile.isCheckedHere;
  const needsMatch = !isEmpty && convert.needsMatch;
  const canGoOn = !isEmpty && convert.sheet !== null && (needsMatch || convert.matched > 0);
  const counts = checked ? countDetails(job.results!.details) : null;
  // the check ran against the move's client of the time; if the draft's
  // client has changed since, its flags (and Continue's target) are wrong
  const draftClient = typeof draft.payload?.move?.client_id === 'string'
    ? draft.payload.move.client_id : null;
  const stale = checked && checkClientId(job!) !== draftClient;
  const flagged = checked ? conflictSerials(job!.results!.details) : [];
  const choicesDone = flagged.every((x) => choices[x]);
  const currentKey = choicesKey(choices);
  const choicesSaved = flagged.length === 0 || (choicesDone && storedKey === currentKey);
  const continued = checked
    ? job!.results!.details.filter((d) => d.status === 'conflict'
        && choices[d.serial_number.toLowerCase()] === 'continue').length : 0;
  const importable = counts ? counts.created + counts.updated + continued : 0;

  const changeChoices = async (next: Record<string, ClientChoice>) => {
    lastSave.current += 1;
    const save = lastSave.current;
    setChoices(next);
    if (!flagged.every((x) => next[x])) return;
    const payload = Object.fromEntries(flagged.map((x) => [x, next[x]]));
    try {
      const updated = await putMoveSetupChoices(draft.id, payload);
      if (save !== lastSave.current) return;
      setJob(ifCurrent(updated));      // what counts as saved is what the server stored, not what was sent
      setChoicesError('');
    } catch (err) {
      if (save === lastSave.current) setChoicesError(moveSetupError(err));
    }
  };

  const unknown = isLost && (
    <div className="imp-load-failed">
      <p className="pf-error">{UNKNOWN}</p>
      <button type="button" className="mini-btn" disabled={locked}
              onClick={() => void run(() => assetsFile.askAgain(job?.id))}>
        Try again
      </button>
    </div>
  );

  return (
    <>
      {matching && (
        <FtMatchCard convert={convert} template={setup.template} busy={busy} error={error} note={unknown}
                     submitLabel={busy ? 'Uploading…' : 'Check file'}
                     onBack={closeMatch} onSubmit={checkFile} />
      )}

      {showUpload && !matching && (
        <section className="init-panel imp-card">
          <div className="imp-card-head">
            <p className="eyebrow-sm imp-card-title" ref={titleRef} tabIndex={-1}>Upload</p>
            <ImportTemplateLinks busy={busy} />
          </div>
          {job && (job.status === 'failed' || job.status === 'cancelled') && !replacing && !isLost && (
            <div className="dir-empty">
              <b>The check did not finish</b>
              {jobFailure(job.error, 'validate', 'Something went wrong. Upload the file again.')}
            </div>
          )}
          <ImportUploadFields file={isEmpty ? null : convert.file} onFile={assetsFile.onFile}
                              mode={assetsFile.mode} onMode={assetsFile.setMode}
                              generateSerials={assetsFile.generateSerials}
                              onGenerateSerials={assetsFile.setGenerateSerials}
                              busy={locked} dropDisabled={!setup.ready || convert.busy || isLost}
                              inputRef={convert.inputRef}
                              fileNote={(
                                <>
                                  {unknown}
                                  <FtFileNotes convert={convert} setup={setup} lines={isEmpty ? null : assetsFile.lines}
                                               disabled={locked} onChange={openMatch} canTryAgain />
                                </>
                              )} />
          <div className="imp-card-foot">
            {/* as in the match card: the second click of a double-click on its Back can land here */}
            <button className="btn-solid" type="button" disabled={locked || !canGoOn}
                    onClick={(e) => { if (e.detail < 2) (needsMatch ? openMatch : checkFile)(); }}>
              {busy ? 'Uploading…' : needsMatch ? 'Match columns' : 'Check file'}
            </button>
            {replacing && !isLost && (
              <button className="mini-btn" type="button" disabled={busy}
                      onClick={() => { setReplacing(null); setError(''); }}>
                Keep the current file
              </button>
            )}
          </div>
        </section>
      )}

      {job && active && (
        <section className="init-panel imp-card">
          <p className="eyebrow-sm imp-card-title" ref={titleRef} tabIndex={-1}>Checking the file…</p>
          <ImportProgress job={job} speed={0} eta={null} />
        </section>
      )}

      {checked && counts && job && !matching && (
        <section className="init-panel imp-card">
          <div className="imp-card-head">
            <p className="eyebrow-sm imp-card-title" ref={titleRef} tabIndex={-1}>Review · {job.filename}</p>
            <button type="button" className="imp-link-btn" onClick={() => setReplacing('other')}>
              Upload a different file
            </button>
          </div>
          {assetsFile.checkedLines && (
            <FtMatchLines {...assetsFile.checkedLines} disabled={locked}
                          onChange={assetsFile.isCheckedHere
                            ? () => { assetsFile.restoreOptions(); openMatch(); } : undefined} />
          )}
          <h2 className="imp-report-headline">
            {importable > 0
              ? `${importable} rows will be imported when the move is created`
              : 'Nothing in this file will be imported'}
          </h2>
          <ImportReport job={job} fixedTexts={fixedTexts} onFix={setFixTarget}
                        canAddModels={can('asset_models', 'add')}
                        canChangeModels={can('asset_models', 'change')}
                        readyLabel="Ready — check again to apply" pagingOnlyWhenNeeded
                        choices={choices}
                        onChoicesChange={stale ? undefined : (c) => void changeChoices(c)}
                        clientId={draftClient} clientName={clientName} />
          <div className="imp-card-foot">
            <button className="mini-btn" type="button" disabled={locked}
                    onClick={(e) => { if (e.detail < 2) void run(() => recheckMoveSetupAssets(draft.id)); }}>
              {busy ? 'Checking…' : 'Check again'}
            </button>
            {counts.review + counts.error > 0 && (
              <span className="page-hint">
                Rows that need review or have errors are not imported. Fix a make/model, then check again.
              </span>
            )}
          </div>
        </section>
      )}

      {!matching && (
        <WizardFooter onBack={onBack} onSkip={skip} onNext={onNext}
                      nextDisabled={!checked || stale || !choicesSaved}
                      busy={locked} error={error || (checked && !choicesSaved ? choicesError : '')}
                      note={job === null || replacing || isLost
                        ? 'Upload a From-To file, or skip this step.'
                        : stale ? IMPORT_ERRORS.check_stale_client
                          : checked && !choicesSaved ? CHOICES_HINT : undefined} />
      )}

      {fixTarget && (
        <FixMakeModelDialog text={fixTarget.text} make={fixTarget.make} model={fixTarget.model}
                            onClose={() => setFixTarget(null)}
                            onFixed={(text) => {
                              setFixedTexts((s) => new Set(s).add(text.toLowerCase()));
                              setFixTarget(null);
                            }} />
      )}
    </>
  );
}
