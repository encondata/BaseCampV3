/**
 * useRawFtConvert — the state and logic behind every page that takes a raw
 * F-T: read the client's workbook in this browser, match its columns to our
 * From-To template columns, the way the move's last version was when it
 * remembers one, let a person edit the matches, and build the cleaned file.
 * The client's own file never leaves the browser: `upload` is what to send.
 * Specs: docs/superpowers/specs/2026-10-06-convert-raw-ft-steps-design.md,
 *        docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md
 */
import { useMemo, useRef, useState } from 'react';
import * as XLSX from 'xlsx';

import type { FtMatches, FtUpload, MoveAssetTemplateColumn } from '../../../lib/api';
import {
  columnFate, convertRows, convertedFilename, convertedWorkbook, readWorkbook, readyForImport, sheetHasData,
  sourceColumns, type ColumnMapping, type Conversion, type SheetData, type SourceColumn,
} from '../../../lib/ftConvert';
import {
  applyMatches, buildMatches, matchingSheets, pickHeaderRow, pickSheet as sheetToRead, type AppliedMatches,
} from '../../../lib/ftMatches';

const XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

/** What is known of a file once it is read, whichever sheet is picked. */
interface Workbook {
  /** Every sheet, empty ones too. */
  sheets: SheetData[];
  ready: ReturnType<typeof readyForImport>;
  /** The sheets that could be the move's list. */
  listNames: string[];
}

/** The list at one sheet and header row, as it was when loaded: what a person
 *  edits after that is kept apart from it. */
interface LoadedList {
  sheet: SheetData;
  headerRow: number;                                          // 1-based, as the person counts
  ready: Workbook['ready'];
  /** What the move remembered at that moment. */
  saved: FtMatches | null;
  applied: AppliedMatches;
  needsMatch: boolean;
}

const NO_WORKBOOK: Workbook = { sheets: [], ready: null, listNames: [] };
const NO_ROWS: ReadonlySet<number> = new Set();
const NOTHING_APPLIED = applyMatches([], [], null);

const xlsxName = (source: string) => `${source.replace(/\.[^./\\]+$/, '') || 'from-to'}.xlsx`;

function xlsxFile(conversion: Conversion, name: string): File {
  const bytes = XLSX.write(convertedWorkbook(conversion),
    { type: 'array', bookType: 'xlsx', compression: true }) as ArrayBuffer;
  return new File([bytes], name, { type: XLSX_TYPE });
}

/** `saved` is what the move remembers, for a page that has a move. It counts
 *  when a file, sheet or header row is loaded: one that comes later, such as
 *  this file's own once it is uploaded, changes nothing on the screen. */
export function useRawFtConvert(template: MoveAssetTemplateColumn[], saved: FtMatches | null = null) {
  const [file, setFile] = useState<File | null>(null);
  const [workbook, setWorkbook] = useState(NO_WORKBOOK);
  const [list, setList] = useState<LoadedList | null>(null);
  const [headerText, setHeaderText] = useState('1');          // what the input shows while typing
  const [mapping, setMapping] = useState<ColumnMapping>({});
  const [listRows, setListRows] = useState(NO_ROWS);          // rows a person says don't start another table
  const [columns, setColumns] = useState<SourceColumn[]>([]);  // as they read with those rows in the list
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);                     // a file is being read and parsed
  const inputRef = useRef<HTMLInputElement | null>(null);
  const readToken = useRef(0);

  const applied = list?.applied ?? NOTHING_APPLIED;
  const conversion = useMemo(
    () => (list ? convertRows(list.sheet, list.headerRow - 1, columns, mapping, template, listRows) : null),
    [list, columns, mapping, template, listRows]);

  /** Read a sheet at a header row (1-based) and match its columns. Nothing a
   *  person did for another one is kept. */
  const load = (from: Workbook, sheet: SheetData, headerRow: number) => {
    // only its first sheet, with the header on row 1, is what makes a file ready
    const ready = sheet === from.sheets[0] && headerRow === 1 ? from.ready : null;
    const matches = applyMatches(sourceColumns(sheet, headerRow - 1, template), template, saved, ready !== null);
    const { secondTableRow } = convertRows(sheet, headerRow - 1, matches.columns, matches.mapping, template);
    setList({
      sheet, headerRow, ready, saved, applied: matches,
      needsMatch: ready !== 'as-is'
        && (!matches.complete || secondTableRow !== null || from.listNames.length > 1),
    });
    setHeaderText(String(headerRow));
    setMapping(matches.mapping);
    setListRows(NO_ROWS);
    setColumns(matches.columns);
  };

  const loadSheet = (from: Workbook, sheet: SheetData) =>
    load(from, sheet, from.ready && sheet === from.sheets[0] ? 1 : pickHeaderRow(sheet, template, saved) + 1);

  const onFile = async (f: File | null) => {
    const token = ++readToken.current;
    setFile(f);
    setError('');
    setWorkbook(NO_WORKBOOK);
    setList(null);
    setMapping({});
    setListRows(NO_ROWS);
    setColumns([]);
    setBusy(!!f);
    if (!f) return;
    let sheets: SheetData[];
    try {
      const buffer = await f.arrayBuffer();
      await new Promise((r) => setTimeout(r, 0));             // let "Reading the file…" paint before the parse blocks
      if (token !== readToken.current) return;                // a newer file replaced this one
      sheets = readWorkbook(buffer);
    } catch {
      if (token === readToken.current) { setError('That file could not be read.'); setBusy(false); }
      return;
    }
    if (token !== readToken.current) return;
    setBusy(false);
    if (!sheets.some(sheetHasData)) { setError('That file has no data.'); return; }
    const ready = readyForImport(sheets, template);
    // a file in our template has one list, though its Reference sheet can read like another
    const read = { sheets, ready, listNames: ready ? [] : matchingSheets(sheets, template, saved) };
    setWorkbook(read);
    loadSheet(read, ready ? sheets[0] : sheetToRead(sheets, template, saved));
  };

  const pickSheet = (name: string) => {
    const s = workbook.sheets.find((x) => x.name === name);
    if (s && s !== list?.sheet) loadSheet(workbook, s);
  };

  const changeHeaderRow = (text: string) => {
    setHeaderText(text);
    const n = Number.parseInt(text, 10);
    if (!list || Number.isNaN(n)) return;
    const row = Math.min(Math.max(n, 1), list.sheet.rows.length);
    if (row === list.headerRow) return;                       // the same one typed again: the matches stay
    load(workbook, list.sheet, row);
    setHeaderText(text);                                      // keep what they typed until blur
  };

  const blurHeaderRow = () => setHeaderText(String(list?.headerRow ?? 1));

  /** The row reported as another table's is one of this list: read on from it.
   *  The person's matches stay. So does what is held back: more rows can make a
   *  column of addresses look harmless, and nobody was asked about that. */
  const addSecondTable = () => {
    const row = conversion?.secondTableRow;
    if (!list || !row) return;
    const joined = new Set(listRows).add(row);
    const heldBack = new Set(columns.filter((c) => columnFate(c, '') === 'stripped').map((c) => c.index));
    // a column that was blank until now can be one that was left out last time
    const read = applyMatches(sourceColumns(list.sheet, list.headerRow - 1, template, joined), template, list.saved);
    setListRows(joined);
    setColumns(read.columns.map((c) => (heldBack.has(c.index) ? { ...c, wasStripped: true } : c)));
  };

  const setTarget = (index: number, header: string) =>
    setMapping((prev) => {
      const next = { ...prev };
      if (header) next[index] = header; else delete next[index];
      return next;
    });

  const clearAll = () => setMapping({});
  const useSuggestions = () => setMapping({ ...applied.mapping });

  const matched = columns.filter((c) => mapping[c.index]).length;
  const serialHeader = template.find((t) => t.field === 'serial_number')?.header;
  const serialMatched = !!serialHeader && Object.values(mapping).includes(serialHeader);
  const usedHeaders = new Set(Object.values(mapping).filter(Boolean));
  const previewColumns = !conversion ? [] : template
    .filter((t) => conversion.names[t.header] != null)        // null: the Serial Number column we add
    .map((t) => ({ t, position: conversion.header.indexOf(t.header) }));

  const download = () => {
    if (!file || !conversion) return;
    XLSX.writeFile(convertedWorkbook(conversion), convertedFilename(file.name), { compression: true });
  };

  /** The cleaned file and what to send with it, for an upload or another page;
   *  null while there is none. A file in our own template is rebuilt too: the
   *  client's comments, links and file properties can hold addresses. */
  const upload = (): { file: File; ft: FtUpload } | null => {
    if (!file || !list || !conversion) return null;
    return {
      file: xlsxFile(conversion, xlsxName(file.name)),
      ft: {
        header_row: list.headerRow,
        names: conversion.names,
        matches: list.ready === 'as-is' ? null : buildMatches(
          columns, mapping, template, list.sheet.name, list.headerRow, list.ready === 'cables'),
      },
    };
  };

  /** Start over: drop the file and everything read from it (and the input's DOM value). */
  const reset = () => {
    void onFile(null);
    if (inputRef.current) inputRef.current.value = '';
  };

  return {
    /** The client's own file, to show its name and size. Never send it: see `upload`. */
    file,
    busy, error, inputRef, headerText, columns, mapping, conversion, applied,
    /** The sheets with data, to pick from. */
    sheets: workbook.sheets.filter(sheetHasData),
    sheet: list?.sheet ?? null,
    sheetName: list?.sheet.name ?? '',
    headerRow: list?.headerRow ?? 1,
    rows: list?.sheet.rows ?? [],
    ready: list?.ready ?? null,
    /** The names of the sheets that could be the list: with two or more, only a person can say. */
    listNames: workbook.listNames,
    /** The columns nobody has chosen for on this move, by index; none when it remembers nothing. */
    newColumns: list?.saved ? applied.fresh : [],
    /** A person has to look at the matches before the file is used. Decided when
     *  a file, sheet or header row is loaded, not again as the person edits. */
    needsMatch: list?.needsMatch ?? false,
    /** It was all matched the way it was last time, with nothing to ask. */
    autoMatched: list !== null && list.ready !== 'as-is' && !list.needsMatch,
    /** The client's names of the columns that are left out of the file. */
    stripped: conversion?.stripped ?? [],
    matched, serialMatched, usedHeaders, previewColumns,
    onFile, pickSheet, changeHeaderRow, blurHeaderRow, addSecondTable, setTarget, clearAll, useSuggestions,
    download, upload, reset,
  };
}
