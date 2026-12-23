/** An opened row of the Executions tab: a Details | Raw switch (the Admin →
 *  Scans idiom, ScanDetailViews). Details is two real tables, what the scan
 *  matched and how, then every action the rule ran in order: its name (from
 *  /status-rules/schema), Applied or Skipped, and why in plain words. Raw is
 *  the whole execution exactly as the API returned it, engine codes and all,
 *  with Copy, for troubleshooting. Everything comes from the row already
 *  loaded, so opening a row asks the API for nothing. */

import { useState } from 'react';

import type { RuleSchemaAction, StatusRuleExecution } from '../../lib/api';
import DataTable, { type DataTableColumn } from '../DataTable';
import '../../styles/scans.css';

type View = 'details' | 'raw';

/** Why an action was skipped, for every reason the engine writes
 *  (status_rules/catalog.py and notify.py). A reason missing here reads as
 *  the engine's own code. */
export const SKIP_REASONS = new Map([
  ['no_active_initiative', "The asset isn't on a move that's in progress"],
  ['asset_not_on_scan_move', "The asset isn't on the move this scan was for"],
  ['no_scan_location', 'The scan had no site or location'],
  ['no_asset', "The scan didn't match an asset"],
  ['no_container', 'No container to act on'],
  ['no_person', "The scan didn't match a person"],
  ['no_location_on_move_asset', 'The move asset has no rack or RU on that side'],
  ['not_a_presence_read', 'Not a physical read (a portal edit)'],
  ['not_in_container', "The asset isn't in a container"],
  ['older_than_current', 'Skipped: a newer scan or edit already set this'],
  ['nobody_to_tell', 'Nobody to notify'],
  ['notified_within_hour', 'Notified within the hour'],
  ['not_sent_on_reprocess', 'Not sent during a reprocess'],
]);

const MATCH_TYPES: Record<string, string> = {
  asset: 'Asset', container: 'Container', person: 'Person',
};

/** The field the scanned value hit (engine.match_entry's `matched_on`). */
const MATCHED_ON: Record<string, string> = {
  id: 'ID', legacy_id: 'Asset ID', rfid_tag: 'RFID tag', serial_number: 'Serial',
  name: 'Name', manual: 'Portal edit',
};

const MATCH_COLUMNS: DataTableColumn[] = [
  { key: 'type', label: 'Match type', width: '110px' },
  { key: 'on', label: 'Matched on', width: '110px' },
  { key: 'name', label: 'Name' },
  { key: 'serial', label: 'Serial', mono: true },
  { key: 'asset_id', label: 'Asset ID', mono: true },
  { key: 'rfid', label: 'RFID tag', mono: true },
];

const ACTION_COLUMNS: DataTableColumn[] = [
  { key: 'n', label: '#', width: '44px', mono: true },
  { key: 'action', label: 'Action' },
  { key: 'result', label: 'Result', width: '110px' },
  { key: 'why', label: 'Why' },
];

/** A match field as text, '—' when absent or blank. */
function field(match: Record<string, unknown>, key: string): string {
  const v = match[key];
  return v === null || v === undefined || v === '' ? '—' : String(v);
}

function MatchedSection({ match }: { match: StatusRuleExecution['match'] }) {
  return (
    <div className="detail-block">
      <p className="eyebrow-sm">Matched</p>
      {match === null ? (
        <p className="cell-sub">Not recorded for this execution.</p>
      ) : (
        <DataTable
          ariaLabel="Matched"
          columns={MATCH_COLUMNS}
          rows={[{
            key: 'match',
            cells: [
              MATCH_TYPES[field(match, 'match_type')] ?? field(match, 'match_type'),
              MATCHED_ON[field(match, 'matched_on')] ?? field(match, 'matched_on'),
              <b key="name" className="cell-top">{field(match, 'name')}</b>,
              field(match, 'serial_number'),
              field(match, 'asset_id'),
              field(match, 'rfid_tag'),
            ],
          }]}
        />
      )}
    </div>
  );
}

function ActionsSection({ exec, actions }: {
  exec: StatusRuleExecution;
  actions: RuleSchemaAction[] | null;
}) {
  const label = (key: string) => actions?.find((a) => a.key === key)?.label ?? key;
  let empty = 'The rule ran no actions.';
  if (exec.error !== null) empty = 'The rule failed, so nothing it did was kept.';
  else if (!exec.conditions_met) empty = "The rule's conditions weren't met, so no actions ran.";
  return (
    <div className="detail-block">
      <p className="eyebrow-sm">Actions</p>
      {exec.actions_applied.length === 0 ? (
        <p className="cell-sub">{empty}</p>
      ) : (
        <DataTable
          ariaLabel="Actions"
          columns={ACTION_COLUMNS}
          rows={exec.actions_applied.map((a, i) => ({
            key: String(i),
            cells: [
              String(i + 1),
              <b key="action" className="cell-top">{label(a.action_type)}</b>,
              a.applied
                ? <span key="result" className="chip c-green">Applied</span>
                : <span key="result" className="chip c-amber">Skipped</span>,
              a.reason === undefined
                ? '—'
                : <span key="why" className="cell-sub">{SKIP_REASONS.get(a.reason) ?? a.reason}</span>,
            ],
          }))}
        />
      )}
    </div>
  );
}

function RawJson({ exec }: { exec: StatusRuleExecution }) {
  const [copied, setCopied] = useState(false);
  const text = JSON.stringify(exec, null, 2);
  const copy = () => {
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };
  return (
    <div className="scan-json">
      <button type="button" className="mini-btn scan-json-copy" onClick={copy}>
        {copied ? 'Copied' : 'Copy'}
      </button>
      <pre aria-label="Execution as JSON">{text}</pre>
    </div>
  );
}

export default function ExecutionDetail({ exec, actions }: {
  exec: StatusRuleExecution;
  /** The schema's actions, for their names; null (not loaded) shows each action's key. */
  actions: RuleSchemaAction[] | null;
}) {
  const [view, setView] = useState<View>('details');
  return (
    <div className="scan-detail-views exec-detail">
      <div className="segmented" role="tablist" aria-label="Execution view">
        {(['details', 'raw'] as const).map((v) => (
          <button key={v} type="button" role="tab" aria-selected={view === v}
                  className={view === v ? 'on' : ''} onClick={() => setView(v)}>
            {v === 'details' ? 'Details' : 'Raw'}
          </button>
        ))}
      </div>
      {view === 'details' ? (
        <>
          <MatchedSection match={exec.match} />
          <ActionsSection exec={exec} actions={actions} />
        </>
      ) : <RawJson exec={exec} />}
    </div>
  );
}
