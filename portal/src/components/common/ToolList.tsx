/**
 * ToolList — the standard directory list for a launcher page's tools
 * (/bulk, /dev): Name / Works on / Description, search, column menus and
 * the Columns button, the same scaffolding as the Reports list. A click
 * on the row opens the tool; the row's Actions ▾ menu offers Open too.
 * The Works on column is only offered when a tool names one.
 */
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { useAuth } from '../../auth/AuthContext';
import {
  ColumnMenu, EmptyClearFilters, FilterSummaryChip, passesColumnFilters,
  usePersistentListState, type CellText,
} from '../../lib/columnMenu';
import {
  ACTIONS_TRACK, ColHead, ColumnsButton, applyColumnOrder, listGridStyle, listScale, moveKey,
  titleFor, useReorderDrag, useSearchHaystacks, visibleColumnsFor, type ColumnDef,
} from '../../lib/listTools';
import { compareValues } from '../../lib/naturalSort';
import { VirtualRows } from '../../lib/virtualRows';
import { RowActionsMenu } from '../hardware/RowActionsMenu';
import '../../styles/directory.css';

export interface ToolListItem {
  key: string;
  title: string;
  description: string;
  /** The kind of record the tool works on (Sites, Workers, Initiatives…). */
  worksOn?: string;
  /** Either navigate somewhere or run something in place. */
  to?: string;
  run?: () => void;
}

// Fit: default columns + the Actions track ≤ LIST_FIT.page
// (1172px — .portal-page at a 1512px window, nav expanded).
export const TOOL_COLUMNS: ColumnDef[] = [
  { key: 'name', label: 'Name', width: '1.6fr', default: true, min: 160 },
  { key: 'works_on', label: 'Works on', width: '0.8fr', default: true },
  { key: 'description', label: 'Description', width: '3fr', default: true },
];

export default function ToolList({ listKey, tools }: {
  /** The list's key in the viewer's saved list settings. */
  listKey: string;
  tools: ToolListItem[];
}) {
  const { preferences } = useAuth();
  const navigate = useNavigate();
  const [query, setQuery] = useState('');

  const columns = useMemo(
    () => (tools.some((t) => t.worksOn) ? TOOL_COLUMNS : TOOL_COLUMNS.filter((c) => c.key !== 'works_on')),
    [tools],
  );
  const allKeys = useMemo(() => new Set(columns.map((c) => c.key)), [columns]);
  const defaultVisible = useMemo(() => new Set(columns.filter((c) => c.default).map((c) => c.key)), [columns]);

  const {
    visibleCols, setVisibleCols, sortKey, sortDir, setSort, toggleSort,
    filters, setFilter, clearFilters, colOrder, setColOrder,
  } = usePersistentListState(listKey, { visible: defaultVisible, sortKey: 'name', sortDir: 1 }, allKeys);

  const cellText: CellText<ToolListItem> = (t, key) => {
    switch (key) {
      case 'works_on': return t.worksOn ?? '';
      case 'description': return t.description;
      default: return t.title;
    }
  };
  const haystack = useSearchHaystacks(tools, (t) =>
    `${t.title} ${t.worksOn ?? ''} ${t.description}`.toLowerCase());

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tools
      .filter((t) => passesColumnFilters(t, filters, cellText) && (!q || haystack(t).includes(q)))
      .sort((a, b) => compareValues(cellText(a, sortKey).toLowerCase(), cellText(b, sortKey).toLowerCase()) * sortDir);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tools, filters, query, sortKey, sortDir, haystack]);

  const orderedCols = applyColumnOrder(columns, colOrder);
  const shownCols = visibleColumnsFor(orderedCols, visibleCols, false);
  const headerDrag = useReorderDrag(
    (src, dst, before) => setColOrder(moveKey(orderedCols.map((c) => c.key), src, dst, before)),
    'x', { ignoreFrom: '.pop-menu' },
  );
  const grid = listGridStyle(shownCols, [ACTIONS_TRACK], undefined, listScale(preferences?.list_size));
  const rowStyle = { gridTemplateColumns: grid.gridTemplateColumns, minWidth: grid.minWidth };

  const open = (t: ToolListItem) => (t.to ? navigate(t.to) : t.run?.());

  const cellFor = (t: ToolListItem, key: string) => {
    switch (key) {
      case 'works_on': return t.worksOn
        ? <span className="chip tag">{t.worksOn}</span>
        : <span className="cell-sub">—</span>;
      // Prose wraps instead of truncating: the description is how a
      // reader tells the tools apart. (Below 768px directory.css clips
      // it to one line, so the title carries the full text.)
      case 'description':
        return <span className="cell-sub tool-desc" title={titleFor(t.description)}>{t.description}</span>;
      default:
        return <b className="cell-primary cell-top cell-line" title={titleFor(t.title)}>{t.title}</b>;
    }
  };

  return (
    <>
      <div className="dir-toolbar">
        <div className="toolbar-right">
          <div className="dir-search" style={{ marginLeft: 0 }}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                 strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            <input placeholder="Filter this list…" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          <span className="result-count">{visible.length} of {tools.length} shown</span>
          <FilterSummaryChip filters={filters} onClear={clearFilters} />
          <ColumnsButton columns={orderedCols} visible={visibleCols} onChange={setVisibleCols}
                         onReorder={setColOrder} />
        </div>
      </div>
      <div className="dir-list list-scroll tool-list">
        <div className="list-head" style={rowStyle}>
          {shownCols.map((c) => (
            <ColHead key={c.key} col={c} sortDir={sortKey === c.key ? sortDir : null}
                     onToggleSort={() => toggleSort(c.key)}
                     className={headerDrag.dropClass(c.key)}
                     dragProps={headerDrag.dragProps(c.key)}>
              <ColumnMenu colKey={c.key} label={c.label} allRows={tools} filters={filters}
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
        <VirtualRows rows={visible} renderRow={(t, vp) => (
          <div key={t.key} className="dir-row" {...vp}
               style={{ ...vp?.style, minWidth: rowStyle.minWidth }}>
            <div className="row-main" style={rowStyle} onClick={() => open(t)}>
              {shownCols.map((c) => <div className="cell" key={c.key}>{cellFor(t, c.key)}</div>)}
              {/* The menu is portaled, but its clicks still bubble through
                  React to the row, so the cell stops them. */}
              <div className="cell" style={{ display: 'flex', justifyContent: 'flex-end' }}
                   onClick={(e) => e.stopPropagation()}>
                <RowActionsMenu actions={[{ key: 'open', label: 'Open', onSelect: () => open(t) }]} />
              </div>
            </div>
          </div>
        )} />
      </div>
    </>
  );
}
