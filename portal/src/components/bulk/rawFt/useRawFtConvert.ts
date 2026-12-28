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
  columnFate, convertRows, convertedFilename, convertedWorkbook, readWorkbook, readyForImport,
  secondTableHeadings, secondTableIpColumns, sheetHasData, sourceColumns, type ColumnMapping, type Conversion, type SheetData,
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
}

/** The list at one sheet and header row, matched by what the move remembered
 *  when it was loaded. The person's own matches are kept apart from it. */
interface LoadedList {
  sheet: SheetData;
  headerRow: number;                                          // 1-based, as the person counts
  /** A person picked this sheet or header row, also when it is the one the file started with. */
  isPicked: boolean;
  ready: Workbook['ready'];
  saved: FtMatches | null;
  /** The sheets that could be the move's list. */
  listNames: string[];
  needsMatch: boolean;
  /** The rows a person says are in the list, and not another table's. */
  listRows: ReadonlySet<number>;
  /** The columns with a DATA, MGMT or IP heading in those rows, by index, and the row it is in. */
  joinedHeadings: ReadonlyMap<number, number>;
  /** The columns that are mostly addresses in one of the tables in those rows, by index, and the row of its header. */
  joinedIps: ReadonlyMap<number, number>;
  /** Its columns are as they read with those rows. */
  applied: AppliedMatches;
}

const NO_WORKBOOK: Workbook = { sheets: [], ready: null };
const NOTHING_APPLIED = applyMatches([], [], null);
const NONE_JOINED: ReadonlyMap<number, number> = new Map();

/** Match the columns that only show up now that more rows are in the list, as
 *  if they had been there when it was loaded; the others keep what they have.
 *  `read` is what applyMatches says of them all, and `mapping` how a person
 *  has them matched. A target that another column has by now stays there: the
 *  one that was matched to it last time is skipped, and new. */
function matchJoined(
  applied: AppliedMatches, read: AppliedMatches, mapping: ColumnMapping,
): { applied: AppliedMatches; mapping: ColumnMapping } {
  const known = new Set(applied.columns.map((c) => c.index));
  const next = {
    ...read, mapping: { ...applied.mapping },
    fresh: [...applied.fresh], remembered: [...applied.remembered], check: [...applied.check],
  };
  const matches = { ...mapping };
  for (const { index } of read.columns.filter((c) => !known.has(c.index))) {
    // it has no heading, or it would have been there before: only a saved match can give it a target
    const target = read.mapping[index];
    if (!target) {
      (read.remembered.includes(index) ? next.remembered : next.fresh).push(index);
      continue;
    }
    const isTaken = Object.values(matches).includes(target);
    if (isTaken) next.fresh.push(index); else matches[index] = target;
    const suggestedFor = applied.columns.find((c) => next.mapping[c.index] === target);
    if (suggestedFor && isTaken) continue;
    // Use suggestions gives it its target, also when a person has that elsewhere now
    if (suggestedFor) delete next.mapping[suggestedFor.index];
    next.mapping[index] = target;
    next.remembered.push(index);
    next.check.push(index);
  }
  return { applied: next, mapping: matches };
}

const xlsxName = (source: string) => `${source.replace(/\.[^./\\]+$/, '') || 'from-to'}.xlsx`;

function xlsxFile(conversion: Conversion, name: string): File {
  const bytes = XLSX.write(convertedWorkbook(conversion),
    { type: 'array', bookType: 'xlsx', compression: true }) as ArrayBuffer;
  return new File([bytes], name, { type: XLSX_TYPE });
}

/** `saved` is what the move remembers, for a page that has a move. Loading a
 *  file, sheet or header row uses the newest there is at that moment, for all
 *  of it. One that comes later, such as this file's own once it is uploaded,
 *  changes nothing until the next load. */
export function useRawFtConvert(template: MoveAssetTemplateColumn[], saved: FtMatches | null = null) {
  const [file, setFile] = useState<File | null>(null);
  const [workbook, setWorkbook] = useState(NO_WORKBOOK);
  const [list, setList] = useState<LoadedList | null>(null);
  const [headerText, setHeaderText] = useState('1');          // what the input shows while typing
  const [mapping, setMapping] = useState<ColumnMapping>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);                     // a file is being read and parsed
  const inputRef = useRef<HTMLInputElement | null>(null);
  const readToken = useRef(0);
  const newestSaved = useRef(saved);                           // it can change while a file is being read
  newestSaved.current = saved;

  const applied = list?.applied ?? NOTHING_APPLIED;
  const { columns } = applied;
  const conversion = useMemo(
    () => (list && convertRows(list.sheet, list.headerRow - 1, list.applied.columns, mapping, template, list.listRows)),
    [list, mapping, template]);

  /** Match the columns of a sheet at a header row (1-based), those given or
   *  else the ones to start with. Nothing a person did for another one is kept. */
  const load = (from: Workbook, givenSheet?: SheetData, givenRow?: number) => {
    const remembered = newestSaved.current;
    const sheet = givenSheet ?? (from.ready ? from.sheets[0] : sheetToRead(from.sheets, template, remembered));
    const isReadySheet = from.ready !== null && sheet === from.sheets[0];
    const headerRow = givenRow ?? (isReadySheet ? 1 : pickHeaderRow(sheet, template, remembered) + 1);
    // only its first sheet, with the header on row 1, is what makes a file ready
    const ready = isReadySheet && headerRow === 1 ? from.ready : null;
    // a file in our template has one list, though its Reference sheet can read like another
    const listNames = from.ready ? [] : matchingSheets(from.sheets, template, remembered);
    const matches = applyMatches(sourceColumns(sheet, headerRow - 1, template), template, remembered, ready !== null);
    const { secondTableRow } = convertRows(sheet, headerRow - 1, matches.columns, matches.mapping, template);
    setList({
      sheet, headerRow, isPicked: givenSheet !== undefined, ready, saved: remembered, listNames, listRows: new Set(),
      joinedHeadings: NONE_JOINED, joinedIps: NONE_JOINED, applied: matches,
      needsMatch: ready !== 'as-is' && (!matches.complete || secondTableRow !== null || listNames.length > 1),
    });
    setHeaderText(String(headerRow));
    setMapping(matches.mapping);
  };

  const onFile = async (f: File | null) => {
    const token = ++readToken.current;
    setFile(f);
    setError('');
    setWorkbook(NO_WORKBOOK);
    setList(null);
    setMapping({});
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
    const read = { sheets, ready: readyForImport(sheets, template) };
    setWorkbook(read);
    load(read);
  };

  const pickSheet = (name: string) => {
    const s = workbook.sheets.find((x) => x.name === name);
    if (s && s !== list?.sheet) load(workbook, s);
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
   *  The person's matches stay. So does what is held back, and that a column is
   *  mostly addresses: more rows can make it look harmless, and nobody was asked
   *  about that. What that table has under a DATA, MGMT or IP heading is held
   *  back as well, and so is a column that is mostly addresses in it, whatever
   *  the column is called and has at the top of this list. */
  const addSecondTable = () => {
    const row = conversion?.secondTableRow;
    const header = conversion?.secondTableHeader;
    if (!list || !row || !header) return;
    const listRows = new Set(list.listRows).add(row);
    const joinedHeadings = new Map([
      ...secondTableHeadings(list.sheet, list.headerRow - 1, row, header, template), ...list.joinedHeadings]);
    const joinedIps = new Map([
      ...secondTableIpColumns(list.sheet, list.headerRow - 1, header, template, listRows)
        .map((index): [number, number] => [index, header]),
      ...list.joinedIps]);
    const wasHeldBack = new Set(columns.filter((c) => columnFate(c, '') === 'stripped').map((c) => c.index));
    const read = applyMatches(sourceColumns(list.sheet, list.headerRow - 1, template, listRows), template, list.saved);
    const hadIps = new Set(columns.filter((c) => c.ipValues).map((c) => c.index));
    const marked = read.columns.map((c) => ({
      ...c,
      ipValues: c.ipValues || hadIps.has(c.index),
      wasStripped: c.wasStripped || [wasHeldBack, joinedHeadings, joinedIps].some((held) => held.has(c.index)),
    }));
    const joined = matchJoined(applied, { ...read, columns: marked }, mapping);
    setList({ ...list, listRows, joinedHeadings, joinedIps, applied: joined.applied });
    setMapping(joined.mapping);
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
  const autoMatched = list !== null && list.ready !== 'as-is' && !list.needsMatch;
  const isUnchanged = columns.every((c) => (mapping[c.index] ?? '') === (applied.mapping[c.index] ?? ''));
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
    listNames: list?.listNames ?? [],
    /** The columns nobody has chosen for on this move, by index; none when it remembers nothing. */
    newColumns: list?.saved ? applied.fresh : [],
    /** The columns with a DATA, MGMT or IP heading in the rows that a person added to the list,
     *  by index, and the client's number of the row it is in. */
    joinedHeadings: list?.joinedHeadings ?? NONE_JOINED,
    /** The columns that are mostly addresses in a table that a person added to the list, by index,
     *  and the client's number of its header row. */
    joinedIps: list?.joinedIps ?? NONE_JOINED,
    /** A person has to look at the matches before the file is used. Decided when
     *  a file, sheet or header row is loaded, not again as the person edits. */
    needsMatch: list?.needsMatch ?? false,
    /** It was all matched the way it was last time, with nothing to ask. */
    autoMatched,
    /** For "Matched the same way as last time": when the matches it was loaded with were saved.
     *  Null when it isn't matched that way: a person had to look at it, picked its sheet or
     *  header row, or changed a match. */
    savedAt: autoMatched && isUnchanged && !list.isPicked ? list.saved?.saved_at ?? null : null,
    /** The client's names of the columns that are left out of the file. */
    stripped: conversion?.stripped ?? [],
    matched, serialMatched, usedHeaders, previewColumns,
    onFile, pickSheet, changeHeaderRow, blurHeaderRow, addSecondTable, setTarget, clearAll, useSuggestions,
    download, upload, reset,
  };
}
