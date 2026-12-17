/**
 * Developer › Reprocess scans — replay one move's device scans from the last
 * 24 hours through the current status rules, oldest first. A dry run reports
 * what would change; Apply makes the change, all or nothing. The scan worker
 * runs the job, so this page queues it and polls it every 2 s until it is
 * done or failed (and stops when the page goes away).
 *
 * Picking a move shows its latest job, so the page reopens on the last run.
 * After a done dry run with changes, "Apply to move…" confirms in the house
 * dialog and queues an apply job, which the page then follows the same way.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import ComboBox, { type ComboOption } from '../components/ComboBox';
import DataTable, { type DataTableColumn, type DataTableRow } from '../components/DataTable';
import StandardModal from '../components/StandardModal';
import { SKIP_REASONS } from '../components/statusRules/ExecutionDetail';
import {
  ApiError, createScanReprocess, getScanReprocess, latestScanReprocess, listScanReprocessMoves,
  listStatusValues,
  type ScanReprocessChange, type ScanReprocessJob, type ScanReprocessMode, type ScanReprocessMove,
  type ScanReprocessResults,
} from '../lib/api';
import { clockTime } from '../lib/format';
import '../styles/directory.css';
import '../styles/profile.css'; /* .btn-solid, .pf-error */
import '../styles/reprocess-scans.css';

const POLL_MS = 2000;
const IN_PROGRESS = "A reprocess for this move is already running.";

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const isActive = (job: ScanReprocessJob | null) => job?.status === 'queued' || job?.status === 'running';

const CHANGE_COLUMNS: DataTableColumn[] = [
  { key: 'asset', label: 'Asset' },
  { key: 'serial', label: 'Serial', mono: true },
  { key: 'move_status', label: 'Move status' },
  { key: 'asset_status', label: 'Asset status' },
  { key: 'location', label: 'Location' },
  { key: 'verified', label: 'Verified' },
  { key: 'hand_edit', label: 'Hand edit', width: '120px' },
];

const SKIP_COLUMNS: DataTableColumn[] = [
  { key: 'why', label: 'Why' },
  { key: 'n', label: 'Actions', width: '100px', align: 'right', mono: true },
];

/** "before → after", or "—" when the pair didn't change. */
function pairText<T>(pair: [T | null, T | null], show: (v: T | null) => string): string {
  if (pair[0] === pair[1]) return '—';
  return `${show(pair[0])} → ${show(pair[1])}`;
}

const isSet = (v: string | null) => v != null && v !== '';

/** Site and detail joined by a comma; "—" for a missing site, and alone
 *  when neither is set. */
function placeText(site: string | null, detail: string | null): string {
  if (!isSet(detail)) return isSet(site) ? site as string : '—';
  return `${isSet(site) ? site : '—'}, ${detail}`;
}

function locationCell(c: ScanReprocessChange): string {
  const before = placeText(c.site[0], c.location_detail[0]);
  const after = placeText(c.site[1], c.location_detail[1]);
  return before === after ? '—' : `${before} → ${after}`;
}

/** The verified flags that changed, one line each ("Source: No → Yes");
 *  "—" when neither did. A flag that was never set reads No. */
function verifiedCell(c: ScanReprocessChange) {
  const yesNo = (v: boolean | null) => (v ? 'Yes' : 'No');
  const lines = ([['Source', c.source_verified], ['Destination', c.destination_verified]] as const)
    .filter(([, pair]) => yesNo(pair[0]) !== yesNo(pair[1]))
    .map(([side, pair]) => `${side}: ${yesNo(pair[0])} → ${yesNo(pair[1])}`);
  if (lines.length === 0) return '—';
  return <>{lines.map((line) => <div key={line}>{line}</div>)}</>;
}

/** Assets and containers the run changed (or would change). */
const changeCount = (r: ScanReprocessResults) => r.assets_changed + r.containers_changed;

function summary(job: ScanReprocessJob, r: ScanReprocessResults): string {
  const dry = job.mode === 'dry_run';
  const at = job.finished_at ? ` at ${clockTime(job.finished_at)}` : '';
  return [
    `${dry ? 'Dry run' : 'Applied'}${at}`,
    count(r.scans, 'scan'),
    `${count(r.assets_changed, 'asset')} ${dry ? 'would change' : 'changed'}`,
    `${r.assets_unchanged} unchanged`,
    `${count(r.hand_edits_overwritten, 'hand edit')} overwritten`,
    `${count(r.containers_changed, 'container')} changed`,
  ].join(' · ');
}

function Results({ job, statusLabel, onApply }: {
  job: ScanReprocessJob;
  statusLabel: (v: string | null) => string;
  onApply: (() => void) | null;
}) {
  const r = job.results;
  if (!r) return null;
  const rows: DataTableRow[] = r.changed.map((c) => ({
    key: c.asset_id,
    cells: [
      <b key="n" className="cell-top">{c.name ?? '—'}</b>,
      c.serial_number ?? '—',
      pairText(c.move_status, statusLabel),
      pairText(c.asset_status, statusLabel),
      locationCell(c),
      verifiedCell(c),
      c.hand_edit_overwritten ? <span key="h" className="chip c-amber">Overwritten</span> : '—',
    ],
  }));
  const skipped: DataTableRow[] = Object.entries(r.skipped).map(([reason, n]) => ({
    key: reason, cells: [SKIP_REASONS.get(reason) ?? reason, String(n)],
  }));
  const dry = job.mode === 'dry_run';
  // Containers changed are counted in the summary, not listed.
  let empty = '';
  if (changeCount(r) === 0) empty = dry ? 'Nothing would change.' : 'Nothing changed.';
  else if (rows.length === 0) empty = dry ? 'No asset would change.' : 'No asset changed.';
  return (
    <>
      <div className="rs-bar">
        <p className="rs-summary">{summary(job, r)}</p>
        {onApply && (
          <button type="button" className="btn-solid" onClick={onApply}>Apply to move…</button>
        )}
      </div>
      <div className="detail-block">
        {empty ? (
          <p className="page-hint">{empty}</p>
        ) : (
          <>
            <p className="eyebrow-sm">Changes</p>
            <DataTable ariaLabel="Changes" columns={CHANGE_COLUMNS} rows={rows} />
          </>
        )}
        {skipped.length > 0 && (
          <>
            <p className="eyebrow-sm">Skipped actions</p>
            <DataTable ariaLabel="Skipped actions" columns={SKIP_COLUMNS} rows={skipped} />
          </>
        )}
      </div>
    </>
  );
}

function ApplyModal({ move, results, onClose, onQueued }: {
  move: string;
  results: ScanReprocessResults;
  onClose: () => void;
  onQueued: () => Promise<string | null>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async () => {
    setBusy(true);
    setError('');
    const err = await onQueued();
    if (err) {
      setError(err);
      setBusy(false);
    }
  };
  return (
    <StandardModal eyebrow="Reprocess scans" title={`Apply to ${move}`} cardClass="rs-confirm-card"
      description={`Replays ${count(results.scans, 'scan')} and changes ${count(results.assets_changed, 'asset')}`
        + (results.containers_changed > 0 ? ` and ${count(results.containers_changed, 'container')}` : '')
        + ". This can't be undone."}
      busy={busy} onClose={onClose}
      footer={(
        <>
          <button type="button" className="btn-solid" disabled={busy} onClick={() => void run()}>Apply</button>
          <button type="button" className="mini-btn" disabled={busy} onClick={onClose}>Cancel</button>
        </>
      )}
    >
      {error ? <p className="pf-error" role="alert">{error}</p> : null}
    </StandardModal>
  );
}

export default function ReprocessScans() {
  const [moves, setMoves] = useState<ScanReprocessMove[] | null>(null);
  const [movesError, setMovesError] = useState('');
  const [labels, setLabels] = useState<Map<string, string>>(new Map());
  const [moveLabels, setMoveLabels] = useState<Map<string, string>>(new Map());
  const [moveId, setMoveId] = useState('');
  const [job, setJob] = useState<ScanReprocessJob | null>(null);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  // the dry run's results the open Apply dialog describes
  const [confirming, setConfirming] = useState<ScanReprocessResults | null>(null);
  const [pollRetry, setPollRetry] = useState(0);
  const [pollError, setPollError] = useState('');
  // The move on screen now, so a late answer for one the page left never lands.
  const shownMove = useRef('');
  // Bumped by every latest-job request and every queued job, so a slow
  // latest-job answer never replaces a job queued after it was asked.
  const latestSeq = useRef(0);

  useEffect(() => {
    let alive = true;
    listScanReprocessMoves()
      .then((list) => { if (alive) setMoves(list); })
      .catch(() => { if (alive) setMovesError("Couldn't load the moves."); });
    // the asset vocabulary labels both the move status and the asset status,
    // the initiative vocabulary the move's own status in the picker;
    // without them a status reads as its key
    listStatusValues()
      .then((values) => {
        if (alive) {
          const vocab = (type: string) => new Map(
            values.filter((v) => v.record_type === type).map((v) => [v.key, v.label]),
          );
          setLabels(vocab('asset'));
          setMoveLabels(vocab('initiative'));
        }
      })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  // Poll a queued or running job every 2 s until it is done or failed.
  useEffect(() => {
    if (!job || !isActive(job)) return undefined;
    let alive = true;
    const id = job.id;
    const timer = window.setTimeout(() => {
      getScanReprocess(id)
        .then((next) => {
          if (!alive || shownMove.current !== next.initiative_id) return;
          setJob(next);
          setPollError('');
          // the job is over, so a message from before it (the 409) is stale
          if (!isActive(next)) setError('');
        })
        .catch(() => {
          if (!alive) return;
          setPollError("Couldn't check on the job. Trying again…");
          setPollRetry((n) => n + 1);
        });
    }, POLL_MS);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [job, pollRetry]);

  const loadLatest = useCallback(async (id: string) => {
    const seq = ++latestSeq.current;
    try {
      const latest = await latestScanReprocess(id);
      if (seq === latestSeq.current && shownMove.current === id) setJob(latest);
    } catch {
      if (seq === latestSeq.current && shownMove.current === id) setError("Couldn't load this move's last run.");
    }
  }, []);

  const pick = (id: string) => {
    shownMove.current = id;
    setMoveId(id);
    setJob(null);
    setError('');
    setPollError('');
    if (id) void loadLatest(id);
  };

  /** Queue a job for the move on screen. A move that already has one running
   *  says so on the page and shows that job; any other refusal comes back as
   *  its message (null when queued or already said). */
  const start = async (mode: ScanReprocessMode): Promise<string | null> => {
    const id = moveId;
    try {
      const queued = await createScanReprocess(id, mode);
      latestSeq.current += 1;
      if (shownMove.current === id) {
        setJob(queued);
        setError('');
      }
      return null;
    } catch (err) {
      if (err instanceof ApiError && err.code === 'reprocess_in_progress') {
        if (shownMove.current === id) {
          setError(IN_PROGRESS);
          void loadLatest(id);
        }
        return null;
      }
      return "Couldn't start the reprocess. Try again.";
    }
  };

  const runDry = async () => {
    const id = moveId;
    setStarting(true);
    setError('');
    const err = await start('dry_run');
    if (err && shownMove.current === id) setError(err);
    setStarting(false);
  };

  const apply = async (): Promise<string | null> => {
    const err = await start('apply');
    if (!err) setConfirming(null);
    return err;
  };

  const options = useMemo<ComboOption[]>(() => (moves ?? []).map((m) => {
    const status = m.status ? ` (${moveLabels.get(m.status) ?? m.status})` : '';
    return { value: m.initiative_id, label: `${m.name}${status} · ${count(m.scans, 'scan')}` };
  }), [moves, moveLabels]);

  const statusLabel = useCallback((v: string | null) => (v == null ? '—' : labels.get(v) ?? v), [labels]);

  const moveName = moves?.find((m) => m.initiative_id === moveId)?.name ?? job?.initiative_name ?? '';
  const active = isActive(job);
  const canApply = job?.status === 'done' && job.mode === 'dry_run' && job.results != null
    && changeCount(job.results) > 0;

  return (
    <div className="portal-page">
      <div className="dir-head">
        <div>
          <div className="eyebrow">Developer</div>
          <h1 className="page-title">Reprocess scans</h1>
          <p className="page-hint">
            Run a move&apos;s device scans from the last 24 hours through the current status rules again, oldest
            first. Portal status edits and off-move sightings aren&apos;t replayed, and no notifications are sent.
            Rules with conditions are checked against today&apos;s statuses. Portal edits to these assets wait
            until an Apply finishes.
          </p>
        </div>
      </div>

      {movesError && <p className="pf-error" role="alert">{movesError}</p>}

      {moves === null ? (
        !movesError && <p className="page-hint">Loading…</p>
      ) : moves.length === 0 ? (
        <div className="dir-empty">
          <b>Nothing to replay</b>No move has device scans from the last 24 hours.
        </div>
      ) : (
        <>
          <div className="dir-toolbar">
            <div className="rs-move">
              <ComboBox ariaLabel="Move" placeholder="Pick a move" options={options} value={moveId}
                        onChange={pick} />
            </div>
            <div className="toolbar-right">
              <button type="button" className="btn-solid" disabled={!moveId || active || starting}
                      onClick={() => void runDry()}>
                Run dry run
              </button>
            </div>
          </div>

          {error && <p className="pf-error" role="alert">{error}</p>}
          {pollError && <p className="pf-error" role="alert">{pollError}</p>}

          {job && (
            <section className="rs-panel" aria-label="Last run">
              {job.status === 'queued' && <p className="page-hint">Waiting for the scan worker…</p>}
              {job.status === 'running' && (
                <p className="page-hint">{`Replaying ${job.scans_done} of ${count(job.scans_total, 'scan')}…`}</p>
              )}
              {job.status === 'failed' && (
                <p className="pf-error" role="alert">{job.error ?? 'The reprocess failed.'}</p>
              )}
              {job.status === 'done' && (
                <Results job={job} statusLabel={statusLabel}
                         onApply={canApply ? () => setConfirming(job.results) : null} />
              )}
            </section>
          )}
        </>
      )}

      {confirming && (
        <ApplyModal move={moveName} results={confirming} onClose={() => setConfirming(null)} onQueued={apply} />
      )}
    </div>
  );
}
