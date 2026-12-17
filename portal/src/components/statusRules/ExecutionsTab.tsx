/** Executions tab — per-fire status-rule execution log. Read-only: a
 *  rule-filtered, paged history of every time the scan matcher evaluated
 *  a rule, whether its conditions matched, how many actions fired, and any
 *  error. A row's chevron opens it (ExecutionDetail): what the scan matched,
 *  every action by name with Applied or Skipped and why, and the raw record.
 *  Ordering and paging are server-driven — this tab renders whatever page
 *  `listStatusRuleExecutions` returns.
 *
 *  The rule filter (the house ComboBox) is the page's to hold, since the page
 *  keeps it in the URL: `ruleId` is the rule listed ('' = every rule's) and
 *  a pick is handed to `onRuleChange`. The first page is fetched again
 *  whenever `ruleId` changes, a pick or a link moving the URL. */

import { useEffect, useMemo, useRef, useState } from 'react';

import { useAuth } from '../../auth/AuthContext';
import {
  ApiError, getStatusRuleSchema, listStatusRuleExecutions, listStatusRules,
  type RuleSchemaAction, type StatusRule, type StatusRuleExecution,
} from '../../lib/api';
import { ColHead, listGridStyle, listScale, titleFor, type ColumnDef } from '../../lib/listTools';
import ComboBox, { type ComboOption } from '../ComboBox';
import ExecutionDetail from './ExecutionDetail';
import { fullDateTime } from '../../lib/format';
import '../../styles/status-rules.css';

const PAGE = 100;

// No column registry pre-migration (hand-written header spans) — this
// local COLUMNS mirrors them (recipe R1). Read-only, unsortable list —
// headers render as plain ColHead spans (no onToggleSort).
// Fit: default columns + trailing ≤ LIST_FIT.page (1172px — .portal-page at a
// 1512px window, nav expanded — ExecutionsTab sits directly in .portal-page,
// under the tab bar, with no extra card). The trailing track is the chevron.
const COLUMNS: ColumnDef[] = [
  { key: 'time', label: 'Time', width: '160px', default: true },
  { key: 'rule', label: 'Rule', width: '1.2fr', default: true, min: 140 },
  { key: 'scan', label: 'Scan', width: '1.1fr', default: true },
  // wide enough for a result chip and the Reprocess chip after it
  { key: 'result', label: 'Result', width: '190px', default: true },
  { key: 'actions', label: 'Actions', width: '1fr', default: true },
  { key: 'duration', label: 'Duration', width: '90px', default: true },
];
const TRAILING = ['30px'];

const msgFor = (err: unknown): string =>
  (err instanceof ApiError ? `Request failed (${err.code}).` : "Couldn't load executions.");

function resultChip(exec: StatusRuleExecution): { cls: string; label: string } {
  if (exec.error != null) return { cls: 'chip c-red', label: 'Error' };
  if (exec.conditions_met) return { cls: 'chip c-green', label: 'Executed' };
  return { cls: 'chip', label: 'Conditions not met' };
}

function actionsSummary(applied: StatusRuleExecution['actions_applied']): string {
  const appliedCount = applied.filter((a) => a.applied).length;
  const skipped = applied.length - appliedCount;
  return skipped > 0 ? `${appliedCount} applied · skipped ${skipped}` : `${appliedCount} applied`;
}

export default function ExecutionsTab({ onCount, ruleId, onRuleChange }: {
  onCount: (n: number | null) => void;
  /** The rule whose executions are listed; '' lists every rule's. */
  ruleId: string;
  onRuleChange: (ruleId: string) => void;
}) {
  const { preferences } = useAuth();
  const listGridScale = listScale(preferences?.list_size);
  const [rules, setRules] = useState<StatusRule[] | null>(null);
  const [rows, setRows] = useState<StatusRuleExecution[]>([]);
  const [done, setDone] = useState(true);
  const [error, setError] = useState('');
  const [loadingMore, setLoadingMore] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  // The schema's actions, for the names an opened row shows. Without them (still loading, or
  // the request failed) an action reads as its key; the log itself never waits on them.
  const [actions, setActions] = useState<RuleSchemaAction[] | null>(null);
  useEffect(() => {
    let alive = true;
    getStatusRuleSchema()
      .then((schema) => { if (alive) setActions(schema.actions); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  // Bumped on every first-page load (a new rule included) / load-more so a
  // slow, superseded response can be detected and ignored (see ProcessLogs'
  // `alive` flag for the effect-cleanup equivalent of this guard).
  const seq = useRef(0);

  // The first page of the chosen rule's executions, again whenever the rule changes. The rules
  // (the filter's options) come once, with the first page.
  useEffect(() => {
    const mySeq = ++seq.current;
    (async () => {
      try {
        const [r, execs] = await Promise.all([
          rules ?? listStatusRules(),
          listStatusRuleExecutions({ ruleId: ruleId || undefined, limit: PAGE }),
        ]);
        if (mySeq !== seq.current) return;
        setRules(r);
        setRows(execs);
        setDone(execs.length < PAGE);
        setError('');
        onCount(execs.length);
      } catch (err) {
        if (mySeq !== seq.current) return;
        setError(msgFor(err));
        onCount(null);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ruleId]);

  const ruleOptions = useMemo<ComboOption[]>(() => [
    { value: '', label: 'All rules' },
    ...(rules ?? []).map((r) => ({ value: r.id, label: r.name })),
  ], [rules]);

  const grid = listGridStyle(COLUMNS, TRAILING, undefined, listGridScale);
  const rowStyle = { gridTemplateColumns: grid.gridTemplateColumns, minWidth: grid.minWidth };

  const loadMore = async () => {
    if (loadingMore) return;
    setLoadingMore(true);
    const mySeq = ++seq.current;
    try {
      const execs = await listStatusRuleExecutions({
        ruleId: ruleId || undefined, limit: PAGE, offset: rows.length,
      });
      if (mySeq !== seq.current) return;
      setRows((prev) => [...prev, ...execs]);
      setDone(execs.length < PAGE);
      setError('');
      onCount(rows.length + execs.length);
    } catch (err) {
      if (mySeq !== seq.current) return;
      setError(msgFor(err));
    } finally {
      setLoadingMore(false);
    }
  };

  return (
    <>
      <div className="dir-toolbar">
        <div className="toolbar-right">
          {rules && (
            <div className="exec-rule-filter">
              <ComboBox ariaLabel="Filter by rule" options={ruleOptions} value={ruleId}
                        onChange={onRuleChange} />
            </div>
          )}
          <span className="result-count">{rows.length} executions</span>
        </div>
      </div>

      {error && (
        <div className="dir-empty" style={{ marginBottom: 12 }}>
          <b>Cannot load executions</b>{error}
        </div>
      )}

      {rules && (
        <div className="dir-list list-scroll">
          <div className="list-head" style={rowStyle}>
            {COLUMNS.map((c) => <ColHead key={c.key} col={c} />)}
            <span className="col-head" aria-hidden="true" />
          </div>

          {rows.length === 0 && (
            <div className="dir-empty">
              <b>No executions yet</b>Nothing has run yet.
            </div>
          )}

          {rows.map((exec) => {
            const result = resultChip(exec);
            const open = openId === exec.id;
            const time = fullDateTime(exec.executed_at);
            const scanValue = exec.scanned_value ?? '—';
            const scanStatus = exec.scan_status ?? '—';
            const actionsText = actionsSummary(exec.actions_applied);
            const duration = `${exec.duration_ms}ms`;
            return (
              <div key={exec.id} className={`dir-row ${open ? 'open' : ''}`}
                   style={{ minWidth: rowStyle.minWidth }}>
                <div className="row-main" style={rowStyle} aria-expanded={open}
                     onClick={() => setOpenId(open ? null : exec.id)}>
                  <div className="cell mono cell-line" title={titleFor(time)}>{time}</div>
                  <div className="cell cell-line" title={titleFor(exec.rule_name)}>{exec.rule_name}</div>
                  <div className="cell">
                    {exec.error != null ? '—' : (
                      <>
                        <span className="cell-top mono cell-line" title={titleFor(scanValue)}>{scanValue}</span>
                        <span className="cell-sub cell-line" title={titleFor(scanStatus)}>{scanStatus}</span>
                      </>
                    )}
                  </div>
                  <div className="cell exec-result">
                    <span className={result.cls} title={result.label}>{result.label}</span>
                    {exec.reprocess_job_id && (
                      <span className="chip tag" title="Run by Reprocess scans">Reprocess</span>
                    )}
                  </div>
                  <div className="cell cell-line" title={titleFor(actionsText)}>
                    {actionsText}
                  </div>
                  <div className="cell mono cell-line" title={titleFor(duration)}>{duration}</div>
                  <div className="cell chevron-cell">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                         strokeLinecap="round" strokeLinejoin="round"><path d="m9 6 6 6-6 6" /></svg>
                  </div>
                </div>
                {exec.error != null && (
                  <div className="cell-sub" style={{ padding: '0 20px 10px' }}>{exec.error}</div>
                )}
                <div className="detail">
                  <div className="detail-clip">
                    <div className="detail-inner">
                      {open && <ExecutionDetail exec={exec} actions={actions} />}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {rules && !done && (
        <div style={{ marginTop: 12 }}>
          <button type="button" className="mini-btn" disabled={loadingMore}
                  onClick={() => void loadMore()}>
            {loadingMore ? 'Loading…' : 'Load more'}
          </button>
        </div>
      )}
    </>
  );
}
