/**
 * ftMatches — reusing the column matches a move remembers, so that a client's
 * next version of the same From-To (F-T) passes without asking, and building
 * what to remember of this one. The server joins a version's matches to the
 * saved ones: api/src/serversherpa/imports/ft_matches.py. Column names and
 * choices only, never a cell's value.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md, section 5
 */
import type { FtMatches, MoveAssetTemplateColumn } from './api';
import {
  columnFate, detectHeaderRow, ourField, sheetHasData, sourceColumns, suggestMapping, targetsFor,
  type ColumnMapping, type SheetData, type SourceColumn,
} from './ftConvert';
import { sensitiveKind } from './ftSensitive';

export interface AppliedMatches {
  /** The columns that were given, with `wasStripped` on those that were left
   *  out of the file last time. Give these to convertRows and buildMatches, or
   *  such a column is kept once it no longer looks sensitive. */
  columns: SourceColumn[];
  mapping: ColumnMapping;
  /** The columns nobody has chosen for yet: neither remembered nor matched to
   *  the column of ours they are spelled like. By `SourceColumn.index`. */
  fresh: number[];
  /** The columns that got their saved match or Skip, by index too. */
  remembered: number[];
  /** The matched columns that can hold something else than when they were
   *  matched. They keep their match, but a person has to see it. By index. */
  check: number[];
  /** What the last raw version filled and this one's known columns don't: our
   *  header, and the client's column that was matched to it. */
  missing: { header: string; target: string }[];
  /** Nothing to ask: the match step can be passed. */
  complete: boolean;
}

/** What a column is saved under. */
const keyOf = (col: SourceColumn) => col.header.toLowerCase();

/** The field of ours that a column is spelled like, and so matches without
 *  being saved. Never for a DATA, MGMT or IP column: saving one is always a
 *  person's choice. */
const ownField = (col: SourceColumn, template: MoveAssetTemplateColumn[]): string | null =>
  (sensitiveKind(col.header) ? null : ourField(col.header, template));

/** A DATA or MGMT column, theirs or ours: all that is remembered of a file in our own template. */
const isCable = (header: string): boolean => {
  const kind = sensitiveKind(header);
  return kind === 'data' || kind === 'mgmt';
};

/** Whether a column that matched without a question needs one after all: it is
 *  known only by its position, which can shift, or it may hold what we never
 *  keep. Racks can be named like addresses, and to save a DATA or MGMT column,
 *  or one under such a title as Data or Mgmt, was a choice about exactly that. */
const needsLook = (col: SourceColumn, target: MoveAssetTemplateColumn): boolean =>
  col.unnamed
  || (col.underSensitive && !isCable(target.header))
  || (col.ipValues && !['source_rack', 'destination_rack'].includes(target.field) && !isCable(col.header));

/** Match a file's columns the way the move's last versions were: the saved
 *  columns first, then those spelled like ours, then suggestions for the rest.
 *  A target goes to the first that claims it. `cablesOnly` is for a file in our
 *  own template: only the saved Data and Mgmt choices apply to it, since what a
 *  person chose for a raw F-T's Owner says nothing about ours. */
export function applyMatches(
  columns: SourceColumn[], template: MoveAssetTemplateColumn[], saved: FtMatches | null, cablesOnly = false,
): AppliedMatches {
  const savedColumns = new Map(Object.entries(saved?.columns ?? {}));
  const mapping: ColumnMapping = {};
  const taken = new Set<string>();
  const check: number[] = [];
  const match = (col: SourceColumn, field: string): boolean => {
    const target = targetsFor(col, template).find((t) => t.field === field);
    if (!target || taken.has(target.header)) return false;
    mapping[col.index] = target.header;
    taken.add(target.header);
    if (needsLook(col, target)) check.push(col.index);
    return true;
  };

  const remembered: number[] = [];
  const unsaved: SourceColumn[] = [];
  for (const c of columns) {
    const choice = cablesOnly && !isCable(c.header) ? undefined : savedColumns.get(keyOf(c));
    if (!choice) unsaved.push(c);
    else if (choice.target === null || match(c, choice.target)) remembered.push(c.index);
  }
  const own: number[] = [];
  const unknown: SourceColumn[] = [];
  for (const c of unsaved) {
    const field = ownField(c, template);
    if (!field) unknown.push(c);
    else if (match(c, field)) own.push(c.index);
  }

  // before the suggestions: a new column suggested for one of these is there because of it
  const lastTargets = (!cablesOnly && saved?.last_targets) || [];
  const missing = template
    .filter((t) => lastTargets.includes(t.field) && !taken.has(t.header))
    .map((t) => ({
      header: [...savedColumns.values()].find((c) => c.target === t.field)?.header ?? t.header,
      target: t.header,
    }));
  Object.assign(mapping, suggestMapping(unknown, template, taken));

  const settled = new Set([...remembered, ...own]);
  const fresh = columns.filter((c) => !settled.has(c.index)).map((c) => c.index);
  return {
    columns: columns.map((c) => (savedColumns.get(keyOf(c))?.stripped ? { ...c, wasStripped: true } : c)),
    mapping,
    fresh,
    remembered,
    check,
    missing,
    complete: saved !== null
      && (cablesOnly || saved.last_targets !== null)          // null: the move has had no raw F-T yet
      && !fresh.length && !check.length && !missing.length,
  };
}

/** What to remember of a version, for the server to join to what is saved.
 *  `headerRow` counts from 1. A column has its target here exactly when
 *  convertRows writes it under that header. Of a file in our own template
 *  (`cablesOnly`) only the Data and Mgmt choices are remembered. */
export function buildMatches(
  columns: SourceColumn[], mapping: ColumnMapping, template: MoveAssetTemplateColumn[],
  sheet: string, headerRow: number, cablesOnly: boolean,
): FtMatches {
  const filled = new Set<string>();
  const listed: [string, FtMatches['columns'][string]][] = [];
  for (const c of columns) {
    const picked = template.find((t) => t.header === mapping[c.index] && !filled.has(t.field));
    const fate = columnFate(c, picked?.header);
    const target = picked && fate === 'matched' ? picked.field : null;
    if (target) filled.add(target);
    const isListed = cablesOnly ? isCable(c.header) : target === null || target !== ownField(c, template);
    if (isListed) {
      listed.push([keyOf(c), { header: c.header, target, ...(fate === 'stripped' && { stripped: true }) }]);
    }
  }
  return {
    columns: Object.fromEntries(listed),
    last_targets: cablesOnly ? null : template.map((t) => t.field).filter((f) => filled.has(f)),
    sheet: cablesOnly ? null : sheet,
    header_row: cablesOnly ? null : headerRow,
  };
}

/** Whether a sheet's header is at this row: it has a column for every target
 *  the last version filled, or at least half of the saved columns. Half alone
 *  won't do, since columns that are long gone stay saved. One spelled like ours
 *  isn't saved, but shows in `last_targets`. A row past the end of the sheet has
 *  none of them. */
function headerFits(
  sheet: SheetData, headerIndex: number, template: MoveAssetTemplateColumn[], saved: FtMatches,
): boolean {
  const columns = sourceColumns(sheet, headerIndex, template);
  const savedColumns = new Map(Object.entries(saved.columns));
  const filled = new Set(columns.map((c) => {
    const choice = savedColumns.get(keyOf(c));
    return choice ? choice.target : ownField(c, template);
  }));
  const lastTargets = saved.last_targets ?? [];
  if (lastTargets.length && lastTargets.every((f) => filled.has(f))) return true;

  const keys = new Set(columns.map(keyOf));
  const savedTargets = new Set(Object.values(saved.columns).map((c) => c.target));
  const there = [
    ...[...savedColumns.keys()].map((key) => keys.has(key)),
    ...lastTargets.filter((f) => !savedTargets.has(f)).map((f) => filled.has(f)),
  ];
  return there.length > 0 && there.filter(Boolean).length * 2 >= there.length;
}

/** The index of the header row: the remembered one if it fits this sheet, else
 *  the one we detect. */
export function pickHeaderRow(
  sheet: SheetData, template: MoveAssetTemplateColumn[], saved: FtMatches | null,
): number {
  if (saved?.header_row && headerFits(sheet, saved.header_row - 1, template, saved)) return saved.header_row - 1;
  return detectHeaderRow(sheet.rows);
}

/** Whether a sheet reads as the move's F-T. One without data never does. */
const sheetFits = (sheet: SheetData, template: MoveAssetTemplateColumn[], saved: FtMatches): boolean =>
  headerFits(sheet, pickHeaderRow(sheet, template, saved), template, saved);

/** Whether a sheet has a column that says which asset each row is: the serial
 *  number or, when the last version had none, the asset name. The remembered
 *  header row is tried too: where a person had to set it, the one we detect can
 *  be a title row. */
function listsAssets(sheet: SheetData, template: MoveAssetTemplateColumn[], saved: FtMatches): boolean {
  const field = saved.last_targets?.includes('serial_number') ? 'serial_number' : 'asset_name';
  const headerRows = new Set([pickHeaderRow(sheet, template, saved), (saved.header_row ?? 1) - 1]);
  return [...headerRows].some((headerIndex) => {
    const columns = sourceColumns(sheet, headerIndex, template);
    const suggested = Object.values(suggestMapping(columns, template));    // one spelled like ours too
    return columns.some((c) => saved.columns[keyOf(c)]?.target === field)
      || template.some((t) => t.field === field && suggested.includes(t.header));
  });
}

/** The sheets that could be the move's F-T, by name in the file's order: those
 *  that read as it does, and any other list of assets, since the new tab can
 *  have renamed columns while an old one beside it still fits. With two or
 *  more, only a person can say which to import. */
export function matchingSheets(
  sheets: SheetData[], template: MoveAssetTemplateColumn[], saved: FtMatches | null,
): string[] {
  if (!saved) return [];
  return sheets
    .filter((s) => sheetFits(s, template, saved) || listsAssets(s, template, saved))
    .map((s) => s.name);
}

/** The sheet to read: the remembered one if its header row fits, else the first with data. */
export function pickSheet(
  sheets: SheetData[], template: MoveAssetTemplateColumn[], saved: FtMatches | null,
): SheetData {
  const last = saved && sheets.find((s) => s.name === saved.sheet);
  if (last && sheetFits(last, template, saved)) return last;
  return sheets.find(sheetHasData) ?? sheets[0];
}
