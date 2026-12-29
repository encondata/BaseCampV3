/**
 * FtMatchPanel — the match step for a client's raw F-T, the same on every page
 * that takes one: the sheet and header row, a line for each thing that needs a
 * person's look, and the table of the client's columns, each with the column
 * of ours it fills and a marker that says what happens to it.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 7
 */
import type { MoveAssetTemplateColumn } from '../../lib/api';
import { columnFate, targetsFor, type SourceColumn } from '../../lib/ftConvert';
import { sensitiveKind } from '../../lib/ftSensitive';
import type { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import ComboBox from '../ComboBox';
import DataTable from '../DataTable';
import FtSheetFields from './FtSheetFields';
import '../../styles/bulk.css';

type Convert = ReturnType<typeof useRawFtConvert>;

const PREVIEW_CELLS = 6;
const RACKS = ['source_rack', 'destination_rack'];

/** Whether a match of a column of addresses needs a look: not one to a rack,
 *  whose name can look like one, nor of a port column. An IP column has no target. */
const asksAboutIps = (col: SourceColumn, target: MoveAssetTemplateColumn): boolean =>
  sensitiveKind(col.header) === null && !RACKS.includes(target.field);

/** Why a match needs a look, or null: the reasons of `applied.check`
 *  (lib/ftMatches.ts), for a match the person makes here too. */
function checkLine(col: SourceColumn, target: MoveAssetTemplateColumn, remembered: boolean): string | null {
  if (col.ipValues && asksAboutIps(col, target)) {
    return `${col.header} is mostly IP addresses and is matched to ${target.header}. Skip it if they shouldn't be saved.`;
  }
  if (col.underSensitive && !sensitiveKind(target.header)) {
    return `${col.header} is under a DATA, MGMT or IP heading and is matched to ${target.header}. Skip it if it shouldn't be saved.`;
  }
  if (col.unnamed && remembered) {
    return `${col.header} has no heading in the file. Check that it's still ${target.header}.`;
  }
  return null;
}

/** A matched column that has a DATA, MGMT or IP heading further down, or else
 *  mostly addresses, in rows that were another table's until a person said
 *  they are in the list. checkLine has said so of one that is mostly addresses
 *  in the whole list. */
function joinedLine(
  col: SourceColumn, target: MoveAssetTemplateColumn, { joinedHeadings, joinedIps }: Convert,
): string | null {
  const heading = joinedHeadings.get(col.index);
  if (heading && !sensitiveKind(target.header)) {
    return `${col.header} has a DATA, MGMT or IP heading in row ${heading} and is matched to ${target.header}. Skip it if it shouldn't be saved.`;
  }
  const ips = joinedIps.get(col.index);
  if (ips && !col.ipValues && asksAboutIps(col, target)) {
    return `${col.header} is mostly IP addresses from row ${ips} on and is matched to ${target.header}. Skip it if they shouldn't be saved.`;
  }
  return null;
}

/** Matched as it was last time, and not changed since. */
const isRemembered = (col: SourceColumn, { mapping, applied }: Convert): boolean =>
  applied.remembered.includes(col.index) && mapping[col.index] === applied.mapping[col.index];

/** Where a column's match is from, or what becomes of one that is skipped; null for a person's own match. */
function markerOf(col: SourceColumn, convert: Convert): { tone: string; text: string } | null {
  const target = convert.mapping[col.index];
  if (columnFate(col, target) === 'stripped') return { tone: 'c-slate', text: 'Not saved' };
  if (!target) return { tone: 'c-slate', text: 'Kept as extra' };
  if (isRemembered(col, convert)) return { tone: 'c-green', text: 'Remembered' };
  return target === convert.applied.mapping[col.index] ? { tone: 'c-blue', text: 'Suggested' } : null;
}

/** The columns a person should look at first, then the others as the client has
 *  them. By how the file was loaded, so no row moves while it is edited. */
function inOrder({ columns, applied, ready, newColumns }: Convert): SourceColumn[] {
  const isFirst = ready === 'cables'
    ? (c: SourceColumn) => sensitiveKind(c.header) !== null
    : (c: SourceColumn) => newColumns.includes(c.index);
  const rank = (c: SourceColumn) => (applied.check.includes(c.index) ? 0 : isFirst(c) ? 1 : 2);
  return [...columns].sort((a, b) => rank(a) - rank(b));
}

export default function FtMatchPanel({ convert, template }: {
  convert: Convert;
  template: MoveAssetTemplateColumn[];
}) {
  const { columns, mapping, applied, listNames, newColumns, matched, usedHeaders } = convert;
  const ordered = inOrder(convert);
  const checks = ordered.flatMap((col) => {
    const target = template.find((t) => t.header === mapping[col.index]);
    if (!target) return [];
    return [checkLine(col, target, isRemembered(col, convert)), joinedLine(col, target, convert)].flatMap((l) => l ?? []);
  });
  return (
    <div className="bulk-import ftc-pane">
      <FtSheetFields convert={convert} />
      {listNames.length > 1 && (
        <p className="set-note">
          {`More than one sheet could be the list: ${listNames.join(', ')}. Check that the right one is picked.`}
        </p>
      )}
      {applied.missing.map((m) => (
        <p className="set-note" key={m.target}>
          {`${m.header} was matched to ${m.target} last time and isn't in this file.`}
        </p>
      ))}
      {checks.map((line) => <p className="set-note" key={line}>{line}</p>)}
      <SecondTable convert={convert} />
      <div className="bulk-actions">
        <p className="set-note">{`${matched} of ${columns.length} columns matched`}</p>
        <button type="button" className="mini-btn" onClick={convert.clearAll}>Clear all</button>
        <button type="button" className="mini-btn" onClick={convert.useSuggestions}>Use suggestions</button>
      </div>
      <DataTable
        ariaLabel="Column matches"
        columns={[
          { key: 'theirs', label: 'Their column' },
          { key: 'samples', label: 'Sample values' },
          { key: 'ours', label: 'Our column' },
        ]}
        rows={ordered.map((col) => {
          const marker = markerOf(col, convert);
          return {
            key: String(col.index),
            cells: [
              col.header,
              col.samples.join(' · ') || '—',
              <div className="ftc-target" key="t">
                {sensitiveKind(col.header) === 'ip' ? <span className="ftc-stripped">Stripped</span> : (
                  <ComboBox
                    portal
                    ariaLabel={`Our column for ${col.header}`}
                    value={mapping[col.index] ?? ''}
                    onChange={(v) => convert.setTarget(col.index, v)}
                    options={[
                      { value: '', label: 'Skip' },
                      ...targetsFor(col, template)
                        .filter((t) => t.header === mapping[col.index] || !usedHeaders.has(t.header))
                        .map((t) => ({ value: t.header, label: t.header })),
                    ]}
                  />
                )}
                {newColumns.includes(col.index) && !isRemembered(col, convert) && <span className="chip c-amber">New</span>}
                {marker && <span className={`chip ${marker.tone}`}>{marker.text}</span>}
              </div>,
            ],
          };
        })}
      />
    </div>
  );
}

/** Where the list was cut because another table seems to start, what is in that
 *  row, and the way to say it's one of this list after all. */
function SecondTable({ convert }: { convert: Convert }) {
  const { conversion, headerRow, rows } = convert;
  const row = conversion?.secondTableRow;
  const header = conversion?.secondTableHeader;
  if (!row || !header) return null;
  const inRow = (n: number) => {
    const cells = (rows[n - 1] ?? []).filter((v) => v !== '');
    return [...cells.slice(0, PREVIEW_CELLS), ...(cells.length > PREVIEW_CELLS ? ['…'] : [])].join(' · ');
  };
  return (
    <>
      <p className="set-note">{`Row ${row} starts another table. Rows from there on aren't included.`}</p>
      {row === headerRow + 1 && (
        <p className="set-note">{`If the headings take two rows, set the header row to ${row}.`}</p>
      )}
      {[...new Set([row, header])].map((n) => <p className="set-note" key={n}>{`Row ${n}: ${inRow(n)}`}</p>)}
      <div className="bulk-actions">
        {/* the second click of a double-click would confirm the next table, which nobody has read yet */}
        <button type="button" className="mini-btn" onClick={(e) => { if (e.detail < 2) convert.addSecondTable(); }}>
          {row === header ? `Row ${row} is part of this list` : `Rows ${row} and ${header} are part of this list`}
        </button>
      </div>
    </>
  );
}
