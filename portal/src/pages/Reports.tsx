/**
 * /reports — two tabs: Available (report definitions; Generate / Edit /
 * Clone / Delete per row) and History (report runs; Task 9). Standard
 * directory list scaffolding, same as LabelTemplates.
 */
import { compareValues } from '../lib/naturalSort';
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';
import {
  ApiError, cloneReportDefinition, deleteReportDefinition, listReportDefinitions,
  type ReportDefinition,
} from '../lib/api';
import {
  ColumnMenu, EmptyClearFilters, FilterSummaryChip, passesColumnFilters,
  usePersistentListState, type CellText,
} from '../lib/columnMenu';
import {
  ColHead, ColumnsButton, applyColumnOrder, listGridStyle, listScale, moveKey, titleFor,
  useReorderDrag,
  useSearchHaystacks, visibleColumnsFor, type ColumnDef,
} from '../lib/listTools';
import { useToast } from '../lib/notificationsContext';
import { sectionCount } from '../lib/reports';
import { useLearningShown } from '../lib/useLearningShown';
import { VirtualRows } from '../lib/virtualRows';
import { RowActionsMenu } from '../components/hardware/RowActionsMenu';
import { useLearningAccess } from '../components/learning/useLearningAccess';
import EditDefinitionModal from '../components/reports/EditDefinitionModal';
import GenerateReportModal from '../components/reports/GenerateReportModal';
import HistoryTab from '../components/reports/HistoryTab';
import '../styles/directory.css';
import '../styles/profile.css';   /* .pf-form, .pf-error, .btn-solid (Edit modal) */
import '../styles/settings.css';  /* .switch (Edit modal) */
import '../styles/assets.css';    /* .nf-list/.nf-item/.nf-body/.nf-meta (Edit modal's Files list) */
import '../styles/dashboard.css'; /* .dash-kpis (Move Scan History Generate options' preview card) */
import '../styles/reports.css';

// Fit: default columns + trailing ≤ LIST_FIT.page
// (1172px — .portal-page at a 1512px window, nav expanded).
const COLUMNS: ColumnDef[] = [
  { key: 'name', label: 'Name', width: '1.6fr', default: true, min: 140 },
  { key: 'report_type', label: 'Type', width: '1fr', default: true },
  { key: 'description', label: 'Description', width: '2fr', default: true },
  { key: 'sections', label: 'Sections', width: '0.8fr', default: true },
  { key: 'updated_at', label: 'Updated', width: '1fr', default: true, min: 96 },
  { key: 'is_system', label: 'Kind', width: '0.7fr', default: true },
];
const ALL_COLUMN_KEYS = new Set<string>(COLUMNS.map((c) => c.key));
const DEFAULT_VISIBLE = new Set<string>(COLUMNS.filter((c) => c.default).map((c) => c.key));

const TYPE_LABELS: Record<string, string> = {
  move_report: 'Move Report', site_move_survey: 'Site & Move Survey',
  timesheet: 'Timesheet', learning_compliance: 'Learning compliance', project_plan: 'Project plan',
};
const TOTAL_SECTIONS = 8;

const msgFor = (err: unknown): string =>
  err instanceof ApiError ? err.message || `Request failed (${err.code}).` : "Couldn't complete that action.";

type Tab = 'available' | 'history';

export default function Reports() {
  const { can, preferences } = useAuth();
  const listGridScale = listScale(preferences?.list_size);
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get('tab') === 'history' ? 'history' : 'available';
  const setTab = (t: Tab) => {
    const next = new URLSearchParams(params);
    next.set('tab', t);
    next.delete('run');
    setError('');                 // the other tab's failure isn't this tab's
    setParams(next, { replace: true });
  };
  const canAdd = can('reports', 'add');
  // A Timesheet run is hours data: it needs time:view on top of reports:add.
  const canViewTime = can('time', 'view');
  // A Learning compliance run reads sign-offs: it needs learning access on top of reports:add,
  // and an environment that runs Learning.
  const canViewLearning = useLearningAccess()('view');
  const learningShown = useLearningShown();
  // A Project plan run is the plan's data: it needs project_plans:view on top of reports:add.
  const canViewPlans = can('project_plans', 'view');
  const canChange = can('reports', 'change');
  const canDelete = can('reports', 'delete');

  const [defs, setDefs] = useState<ReportDefinition[] | null>(null);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<ReportDefinition | null>(null);
  const [generating, setGenerating] = useState<ReportDefinition | null>(null);
  const [runCount, setRunCount] = useState<number | null>(null);
  const toast = useToast();               // shared ToastHost (AppShell)

  const {
    visibleCols, setVisibleCols, sortKey, sortDir, setSort, toggleSort,
    filters, setFilter, clearFilters, colOrder, setColOrder,
  } = usePersistentListState(
    'reports-definitions', { visible: DEFAULT_VISIBLE, sortKey: 'name', sortDir: 1 }, ALL_COLUMN_KEYS,
  );

  const load = async () => {
    try {
      setDefs(await listReportDefinitions());
      setError('');
    } catch (err) {
      setError(err instanceof ApiError && err.status === 403
        ? "You don't have access to reports." : "Couldn't load reports.");
    }
  };
  useEffect(() => { void load(); }, []);

  const cellText: CellText<ReportDefinition> = (d, key) => {
    switch (key) {
      case 'report_type': return TYPE_LABELS[d.report_type] ?? d.report_type;
      case 'description': return d.description;
      // Move Report is the only type with fixed toggle "sections"; other
      // report types (Site & Move Survey) render a dash in this column.
      case 'sections': return d.report_type === 'move_report'
        ? `${sectionCount(d.options)} of ${TOTAL_SECTIONS}` : '—';
      case 'updated_at': return d.updated_at;
      case 'is_system': return d.is_system ? 'System' : 'Custom';
      default: return d.name;
    }
  };
  const sortValue = (d: ReportDefinition, key: string): string | number =>
    key === 'sections' ? sectionCount(d.options) : cellText(d, key).toLowerCase();
  const haystack = useSearchHaystacks(defs, (d) =>
    `${d.name} ${d.description} ${cellText(d, 'report_type')}`.toLowerCase());

  const visible = useMemo(() => {
    if (!defs) return [];
    const q = query.trim().toLowerCase();
    return defs
      .filter((d) => passesColumnFilters(d, filters, cellText) && (!q || haystack(d).includes(q)))
      .sort((a, b) => {
        const va = sortValue(a, sortKey), vb = sortValue(b, sortKey);
        return compareValues(va, vb) * sortDir;
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [defs, filters, query, sortKey, sortDir, haystack]);

  const orderedCols = applyColumnOrder(COLUMNS, colOrder);
  const shownCols = visibleColumnsFor(orderedCols, visibleCols, false);
  const headerDrag = useReorderDrag(
    (src, dst, before) => setColOrder(moveKey(orderedCols.map((c) => c.key), src, dst, before)),
    'x', { ignoreFrom: '.pop-menu' },
  );
  const grid = listGridStyle(shownCols, ['100px'], undefined, listGridScale);
  const rowStyle = { gridTemplateColumns: grid.gridTemplateColumns, minWidth: grid.minWidth };

  const clone = async (d: ReportDefinition) => {
    setError('');
    try { await cloneReportDefinition(d.id); await load(); } catch (err) { setError(msgFor(err)); }
  };
  const remove = async (d: ReportDefinition) => {
    if (!window.confirm(`Delete "${d.name}"? Past runs keep their PDFs.`)) return;
    setError('');
    try { await deleteReportDefinition(d.id); await load(); } catch (err) { setError(msgFor(err)); }
  };

  const cellFor = (d: ReportDefinition, key: string) => {
    switch (key) {
      case 'name':
        return (
          <b className="cell-primary cell-top cell-line" title={titleFor(d.name)}>{d.name}</b>
        );
      case 'report_type': return <span className="chip tag">{cellText(d, key)}</span>;
      case 'description': {
        const text = d.description || '—';
        return <span className="cell-sub cell-line" title={titleFor(text)}>{text}</span>;
      }
      case 'sections': return <span className="mono">{cellText(d, key)}</span>;
      case 'updated_at': {
        const text = new Date(d.updated_at).toLocaleDateString();
        return <span className="mono cell-line" title={titleFor(text)}>{text}</span>;
      }
      case 'is_system': return d.is_system
        ? <span className="chip c-slate">System</span>
        : <span className="cell-sub">—</span>;
      default: return <span>{cellText(d, key)}</span>;
    }
  };

  return (
    <div className="portal-page">
      <div className="dir-head">
        <div>
          <div className="eyebrow">Reports</div>
          <h1 className="page-title">Reports</h1>
          <p className="page-hint">Generate PDF reports and review what has been generated.</p>
        </div>
      </div>

      <div className="segmented reports-tabs" role="tablist">
        <button type="button" role="tab" aria-selected={tab === 'available'}
                className={tab === 'available' ? 'on' : ''} onClick={() => setTab('available')}>
          Available <span className="n">{defs?.length ?? 0}</span>
        </button>
        <button type="button" role="tab" aria-selected={tab === 'history'}
                className={tab === 'history' ? 'on' : ''} onClick={() => setTab('history')}>
          History {runCount != null && <span className="n">{runCount}</span>}
        </button>
      </div>

      {error && (
        <div className="dir-empty" style={{ marginBottom: 12 }}>
          <b>{defs ? "Couldn't complete that action" : 'Cannot load reports'}</b>{error}
        </div>
      )}

      {tab === 'history' && (
        <HistoryTab highlightRunId={params.get('run')} onCount={setRunCount} />
      )}

      {tab === 'available' && defs && (
        <>
          <div className="dir-toolbar">
            <div className="toolbar-right">
              <div className="dir-search" style={{ marginLeft: 0 }}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                     strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
                <input placeholder="Filter this list…" value={query} onChange={(e) => setQuery(e.target.value)} />
              </div>
              <span className="result-count">{visible.length} of {defs.length} shown</span>
              <FilterSummaryChip filters={filters} onClear={clearFilters} />
              <ColumnsButton columns={orderedCols} visible={visibleCols} onChange={setVisibleCols}
                             onReorder={setColOrder} />
            </div>
          </div>
          <div className="dir-list list-scroll">
            <div className="list-head" style={rowStyle}>
              {shownCols.map((c) => (
                <ColHead key={c.key} col={c} sortDir={sortKey === c.key ? sortDir : null}
                         onToggleSort={() => toggleSort(c.key)}
                         className={headerDrag.dropClass(c.key)}
                         dragProps={headerDrag.dragProps(c.key)}>
                  <ColumnMenu colKey={c.key} label={c.label} allRows={defs} filters={filters}
                              text={cellText} filter={filters[c.key]} onFilter={setFilter}
                              sortDir={sortKey === c.key ? sortDir : null}
                              onSort={(dir) => setSort(c.key, dir)} />
                </ColHead>
              ))}
              <span className="col-head" aria-hidden="true" />
            </div>
            {visible.length === 0 && (
              <div className="dir-empty">
                <b>No matches</b>Try a different filter.
                <EmptyClearFilters filters={filters} onClear={clearFilters} />
              </div>
            )}
            <VirtualRows rows={visible} renderRow={(d, vp) => (
              <div key={d.id} className="dir-row" {...vp}
                   style={{ ...vp?.style, minWidth: rowStyle.minWidth }}>
                <div className="row-main" style={rowStyle}>
                  {shownCols.map((c) => <div className="cell" key={c.key}>{cellFor(d, c.key)}</div>)}
                  <div className="cell" style={{ display: 'flex', justifyContent: 'flex-end' }}>
                    <RowActionsMenu actions={[
                      ...(canAdd && !(d.report_type === 'timesheet' && !canViewTime)
                          && !(d.report_type === 'learning_compliance' && !(canViewLearning && learningShown))
                          && !(d.report_type === 'project_plan' && !canViewPlans)
                        ? [{ key: 'generate', label: 'Generate', onSelect: () => setGenerating(d) }] : []),
                      ...(canChange ? [{ key: 'edit', label: 'Edit', onSelect: () => setEditing(d) }] : []),
                      ...(canAdd ? [{ key: 'clone', label: 'Clone', onSelect: () => void clone(d) }] : []),
                      ...(canDelete && !d.is_system
                        ? [{ key: 'delete', label: 'Delete', destructive: true, onSelect: () => void remove(d) }]
                        : []),
                    ]} />
                  </div>
                </div>
              </div>
            )} />
          </div>
        </>
      )}

      {editing && (
        <EditDefinitionModal definition={editing} onClose={() => setEditing(null)}
                             onSaved={() => { setEditing(null); void load(); }} />
      )}
      {generating && (
        <GenerateReportModal definition={generating} onClose={() => setGenerating(null)}
                             onToast={toast} />
      )}
    </div>
  );
}
