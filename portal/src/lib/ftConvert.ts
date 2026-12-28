/**
 * ftConvert — the pure half of every page that takes a client's raw From-To
 * (F-T): read their workbook into text rows, find the header row, list their
 * columns, suggest which of our From-To template columns each one is, and
 * build the cleaned workbook, which has their other columns too but never a
 * sensitive one (ftSensitive.ts). No React, no network: the client's own file
 * never leaves the browser.
 * Specs: docs/superpowers/specs/2026-10-05-convert-customer-from-to-design.md,
 *        docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md
 */
import * as XLSX from 'xlsx';

import type { MoveAssetTemplateColumn } from './api';
import { hasIp, isBareSensitiveLabel, isPlaceholder, mostlyIps, sensitiveKind } from './ftSensitive';

export interface SheetData {
  name: string;
  /** A merged cell's text is in its top left cell; the others it covers are blank. */
  rows: string[][];
  merges: XLSX.Range[];
}
export interface SourceColumn {
  index: number;
  /** Their header, or `Column F` for a blank one; no two columns share it, ignoring case. */
  header: string;
  samples: string[];
  /** The header is blank in their file, so it is known only by its position. */
  unnamed: boolean;
  /** Most of its filled cells are IP addresses, or were before a person said
   *  that more rows are in the list. */
  ipValues: boolean;
  /** Not named as sensitive itself, but a DATA, MGMT or IP title stands over it or beside it. */
  underSensitive: boolean;
  /** Left out of the cleaned file the last time this move had it (ftMatches.ts). */
  wasStripped?: boolean;
}
/** Customer column index → template header; a missing or '' entry means Skip. */
export type ColumnMapping = Record<number, string>;
/** What becomes of a column: under one of our headers in the cleaned file,
 *  under its own, or not in it at all. */
export type ColumnFate = 'matched' | 'kept' | 'stripped';
export interface Conversion {
  header: string[];
  /** One per row below their header, in place: a blank row is []. */
  rows: string[][];
  /** Each header in the file → the client's own; null for the Serial Number column we add. */
  names: Record<string, string | null>;
  blankRows: number;
  /** The client's row number where a second table starts, which ends `rows`:
   *  its header, or the group titles right above it. */
  secondTableRow: number | null;
  /** The row number of that header itself. */
  secondTableHeader: number | null;
  /** The client's headers of the columns kept as extras, and of those left out. */
  kept: string[];
  stripped: string[];
}

export const CONVERTED_SHEET = 'Move Assets';

const pad = (n: number) => String(n).padStart(2, '0');

/** One cell as the text the From-To import would read. Numbers use the raw
 *  value (formatted text turns long serials into 1.2E+11); date-formatted
 *  numbers become YYYY-MM-DD straight from the serial, no time zone. */
export function cellText(cell: XLSX.CellObject | undefined, date1904 = false): string {
  if (!cell || cell.v === undefined || cell.v === null || cell.t === 'e') return '';
  const v = cell.v;
  if (typeof v === 'number') {
    // a value under 1 has no date part (a time-only format): keep its number
    if (v >= 1 && cell.z !== undefined && XLSX.SSF.is_date(cell.z)) {
      const d = XLSX.SSF.parse_date_code(v, { date1904 });
      return `${d.y}-${pad(d.m)}-${pad(d.d)}`;
    }
    return String(v);
  }
  if (typeof v === 'boolean') return v ? 'TRUE' : 'FALSE';
  // a CSV cell can hold \r\n, which the import would read back as "_x000d_\n"
  return String(v).replace(/\r\n?/g, '\n').trim();
}

function sheetRows(ws: XLSX.WorkSheet | undefined, date1904 = false): string[][] {
  if (!ws || !ws['!ref']) return [];
  const range = XLSX.utils.decode_range(ws['!ref']);
  const rows: string[][] = [];
  // from row/column 0 so an index + 1 is the sheet's own row number and letter
  for (let r = 0; r <= range.e.r; r++) {
    const row: string[] = [];
    for (let c = 0; c <= range.e.c; c++) {
      row.push(cellText(ws[XLSX.utils.encode_cell({ r, c })] as XLSX.CellObject | undefined, date1904));
    }
    rows.push(row);
  }
  while (rows.length && rows[rows.length - 1].every((v) => v === '')) rows.pop();
  return rows;
}

const startsWith = (b: Uint8Array, sig: number[]) => sig.every((x, i) => b[i] === x);

/** Text input (CSV) is neither a zip (.xlsx) nor an OLE/CFB container (.xls). */
function isText(b: Uint8Array): boolean {
  return !startsWith(b, [0x50, 0x4b, 0x03, 0x04])
    && !startsWith(b, [0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]);
}

/** CSV bytes → text: UTF-16 when it opens with a byte-order mark; else UTF-8
 *  when valid (a leading BOM dropped); else Windows-1252, which is what
 *  Excel's "CSV" save writes on a Western Windows machine. */
function decodeText(b: Uint8Array): string {
  if (startsWith(b, [0xff, 0xfe])) return new TextDecoder('utf-16le').decode(b);
  if (startsWith(b, [0xfe, 0xff])) return new TextDecoder('utf-16be').decode(b);
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(b);
  } catch {
    text = new TextDecoder('windows-1252').decode(b);
  }
  return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
}

export function readWorkbook(data: ArrayBuffer): SheetData[] {
  // raw keeps CSV text such as 00123 as typed; nodim reads a sheet's real cells,
  // not a declared range (some files claim A1:XFD1048576).
  const opts = { cellNF: true, raw: true, nodim: true };
  const bytes = new Uint8Array(data);
  const wb = isText(bytes)
    ? XLSX.read(decodeText(bytes), { ...opts, type: 'string' })
    : XLSX.read(data, { ...opts, type: 'array' });
  const date1904 = !!wb.Workbook?.WBProps?.date1904;
  return wb.SheetNames.map((name) => ({
    name, rows: sheetRows(wb.Sheets[name], date1904), merges: wb.Sheets[name]?.['!merges'] ?? [],
  }));
}

export function sheetHasData(s: SheetData): boolean {
  return s.rows.some((r) => r.some((v) => v !== ''));
}

/** The header row, within the first 20: the earliest row with at least two
 *  filled cells and at least 60% as many as the fullest row. A merged group
 *  row above the real headers falls short, and a header with a few blank
 *  cells still beats a fuller data row below it. Else row 1. */
export function detectHeaderRow(rows: string[][]): number {
  const counts = rows.slice(0, 20).map((r) => r.filter((v) => v !== '').length);
  const most = Math.max(0, ...counts);
  const at = counts.findIndex((n) => n >= 2 && n >= most * 0.6);
  return at === -1 ? 0 : at;
}

/** The name, or the first of "name (2)", "name (3)"… that isn't taken yet
 *  (`taken` is in lower case, and gains the one returned). */
function freeName(name: string, taken: Set<string>): string {
  let free = name;
  for (let n = 2; taken.has(free.toLowerCase()); n++) free = `${name} (${n})`;
  taken.add(free.toLowerCase());
  return free;
}

/** Labels that name one asset. One of them is enough to tell a header row by. */
const IDENTITY_LABELS = ['hostname', 'host name', 'server name', 'device name', 'switch name', 'asset name',
  'serial number', 'serial no', 's n', 'sn', 'service tag'];

/** Other labels that are never a value in a column, as our own headers are. */
const STRONG_LABELS = ['name', 'make', 'manufacturer', 'model'];

/** Labels that can be values too: a type of Host, a form factor of Rack. */
const WEAK_LABELS = ['host', 'rack', 'ru', 'serial', 'server', 'switch', 'device', 'port', 'address'];

/** A digit, as an asset's cells have, but not in a heading such as PDU 1 or DATA1. */
const isValue = (v: string) => /\d/.test(v) && !/\s/.test(v) && !sensitiveKind(v);

interface TableBody {
  rows: string[][];
  secondTableRow: number | null;
  secondTableHeader: number | null;
  /** The table's own header comes again further down. */
  repeatsHeader: boolean;
}

/** The rows of the table under a header: up to the header of a second table on
 *  the sheet, or the group titles over it, whose values would land under the
 *  wrong columns. The same header repeated counts as a blank row, and so do its
 *  group titles right above it. A row that would be reported as the second
 *  table's is read as any other when it is in `listRows`: a person says it is
 *  in the list. So is the header under it, if it holds group titles. */
function tableBody(
  rows: string[][], headerIndex: number, template: MoveAssetTemplateColumn[], listRows?: ReadonlySet<number>,
): TableBody {
  const ours = template.filter((t) => !isCableHeader(t.header)).flatMap((t) => [t.header, ...t.aliases]);
  const strong = new Set([...IDENTITY_LABELS, ...STRONG_LABELS, ...ours.map(normalize)]);
  const labels = new Set([...strong, ...WEAK_LABELS]);
  const hasAddressBelow = (r: number, c: number) => {
    let next = r + 1;
    while (next < rows.length && isPlaceholder(rows[next][c] ?? '')) next++;
    return hasIp(rows[next]?.[c] ?? '');
  };
  const isHeader = (r: number) => {
    const row = rows[r] ?? [];
    if (row.filter((v) => v !== '').length < 2) return false;
    const names = row.map(normalize);
    if (names.some((n) => IDENTITY_LABELS.includes(n))) return true;
    // an asset, whatever else is in its row: Server, Rack, No iLO
    if (row.some(isValue)) return false;
    const isLabel = (_: string, c: number) => labels.has(names[c]);
    if (names.some((n) => strong.has(n)) && row.filter((v, c) => isLabel(v, c) || headingKind(v)).length >= 2) return true;
    const isTitle = (v: string, c: number) => isLabel(v, c) || isBareTitle(v);
    // a row of values has some other text in it
    if (row.every((v, c) => v === '' || isTitle(v, c))) return true;
    // a console can be Serial and a country RU, but not beside a title such as DATA 1
    if (names.some((n) => n === 'serial' || n === 'ru') && row.some(isBareTitle)) return true;
    // an IP name with an address below it: Host IP beside a label, IDRAC IP by itself
    const labelled = row.some(isLabel);
    if (row.some((v, c) => headingKind(v) === 'ip' && (labelled || isBareTitle(v)) && hasAddressBelow(r, c))) return true;
    // what can be a value too labels a column only where a table can start
    return (isBlankRow(rows[r - 1]) || isGroupRow(rows[r - 1])) && row.filter(isTitle).length >= 2;
  };

  const header = rows[headerIndex] ?? [];
  const titles = rows[headerIndex - 1];
  const repeats = (row: string[], other: string[]) =>
    row.every((v, c) => v === '' || v.toLowerCase() === (other[c] ?? '').toLowerCase());
  const isHeaderAgain = (row: string[] = []) => row.filter((v) => v !== '').length >= 2 && repeats(row, header);
  const isTitlesAgain = (row: string[], r: number) => titles !== undefined
    && repeats(row, titles) && repeats(titles, row) && isHeaderAgain(rows[r + 1]);

  const body: string[][] = [];
  let repeatsHeader = false;
  for (let r = headerIndex + 1; r < rows.length; r++) {
    const row = rows[r];
    if (isHeaderAgain(row) || isTitlesAgain(row, r)) {
      repeatsHeader = true;
      body.push([]);
    } else if (!isHeader(r)) body.push(row);
    else {
      const titled = body.length > 0 && isGroupRow(rows[r - 1]);
      const secondTableRow = titled ? r : r + 1;
      if (listRows?.has(secondTableRow)) body.push(row);
      else {
        if (titled) body.pop();
        const headerBelow = titled || (isGroupRow(row) && isHeader(r + 1));
        return { rows: body, secondTableRow, secondTableHeader: secondTableRow + (headerBelow ? 1 : 0), repeatsHeader };
      }
    }
  }
  return { rows: body, secondTableRow: null, secondTableHeader: null, repeatsHeader };
}

const isBlankRow = (row: string[]) => row.every((v) => v === '');

/** The kind of column a heading names. Text with an address in it is a value: IP 10.1.2.3. */
function headingKind(text: string): ReturnType<typeof sensitiveKind> {
  const kind = sensitiveKind(text);
  return kind === 'ip' && hasIp(text) ? null : kind;
}

const isBareTitle = (text: string) => headingKind(text) !== null && isBareSensitiveLabel(text);

/** A row of nothing but group titles: DATA over some columns, MGMT over others. */
const isGroupRow = (row: string[]) => !isBlankRow(row) && row.every((v) => v === '' || isBareTitle(v));

/** The columns that a sensitive title reaches, in the header row or a group row
 *  above it: all that its merged cell covers, or, typed over the first of its
 *  columns only, each one up to the next title. Typed text with other words in
 *  it counts only in the rows that touch the header, or a line of project
 *  details further up would reach the whole table. In the header row a title
 *  reaches the headerless columns after it, as a CSV leaves of a merged header.
 *  `body` is the rows of the table below the header. By column, the index of
 *  the row that title is in, the lowest when there are more. */
function columnsUnderSensitive(
  { rows, merges }: SheetData, headerIndex: number, body: string[][],
): Map<number, number> {
  const above = rows.slice(0, headerIndex);
  const lastBlank = above.map(isBlankRow).lastIndexOf(true);
  const top = [...above, rows[headerIndex] ?? []];
  let firstUsed = Infinity;
  let lastUsed = -1;
  for (const row of [...top, ...body]) {
    row.forEach((v, c) => {
      if (v !== '') { firstUsed = Math.min(firstUsed, c); lastUsed = Math.max(lastUsed, c); }
    });
  }
  const mergeAt = new Map(merges.map((m) => [XLSX.utils.encode_cell(m.s), m]));
  const mergeOf = (r: number, c: number) => mergeAt.get(XLSX.utils.encode_cell({ r, c }));
  /** The sheet's own title, not a group's: alone in its row, over the first
   *  column, and merged over the whole table or saying more than a group's would. */
  const isSheetTitle = (row: string[], r: number) => {
    if (!row[firstUsed] || row.filter((v) => v !== '').length > 1) return false;
    const merge = mergeOf(r, firstUsed);
    return merge ? merge.e.c >= lastUsed : !isBareSensitiveLabel(row[firstUsed]);
  };

  const reached = new Map<number, number>();
  top.forEach((row, r) => {
    const isHeader = r === headerIndex;
    if (!isHeader && isSheetTitle(row, r)) return;
    let open = false;                                         // a sensitive title reaches this far
    for (let c = 0; c <= lastUsed; c++) {
      if (row[c]) {
        const merge = mergeOf(r, c);
        const sensitive = sensitiveKind(row[c]) !== null;
        if (merge && sensitive) for (let i = c; i <= merge.e.c; i++) reached.set(i, r);
        open = sensitive && (isHeader || (!merge && (r > lastBlank || isBareSensitiveLabel(row[c]))));
      }
      if (open) reached.set(c, r);
    }
  });
  return reached;
}

/** What a row above the header of a second table is. 'serial': an asset, by its
 *  serial. 'asset': one by the rest of the row, which a row of switch names with
 *  a label can look like. 'title': surely titles, with DATA, MGMT or IP where the
 *  list has no column, or in a row with no name and no serial. 'other': the rest,
 *  titles too, as far as anyone can tell. */
type RowKind = 'serial' | 'asset' | 'title' | 'other';

/** Tells an asset's row from a title row of a second table, which can have a
 *  number in it too (DC1). `header` is the list's own, and `second` that
 *  table's. Titles stand over groups of columns, so their row fills fewer
 *  cells than a header. */
function rowKind(header: string[], second: string[], template: MoveAssetTemplateColumn[]): (row: string[]) => RowKind {
  const filled = (row: string[]) => row.filter((v) => v !== '').length;
  const labels = Math.min(filled(header), filled(second));
  const like = (field: string) => header.map((h) => ourField(h, template) === field || keywordField(h) === field);
  const isSerial = like('serial_number');
  const isName = like('asset_name');
  const named = isSerial.includes(true) || isName.includes(true);
  return (row) => {
    if (row.some((v, c) => !header[c] && sensitiveKind(v))) return 'title';
    if (named && !row.some((v, c) => v && (isSerial[c] || isName[c]))) return row.some(sensitiveKind) ? 'title' : 'other';
    if (filled(row) * 2 <= labels || !row.some(isValue)) return 'other';
    if (row.some((v, c) => isSerial[c] && isValue(v))) return 'serial';
    // a word like MGMT can be an asset's role, but with no serial to say so only in a full row
    const plain = isSerial.includes(true) ? !row.some(sensitiveKind) : !row.some(isBareSensitiveLabel) || filled(row) >= labels;
    return plain ? 'asset' : 'other';
  };
}

/** The first row of a second table's titles, given its header: all the rows
 *  above that up to an asset's. With no serial, a row only looks like an
 *  asset's: it is switch names when a row of sure titles stands above it, with
 *  no asset with a serial between them. */
function firstTitleRow(rows: string[][], headerIndex: number, secondHeader: number, template: MoveAssetTemplateColumn[]): number {
  const kindOf = rowKind(rows[headerIndex], rows[secondHeader], template);
  let top = secondHeader;
  let ended = false;
  for (let r = secondHeader - 1; r > headerIndex; r--) {
    const kind = kindOf(rows[r]);
    if (kind === 'serial') break;
    if (kind === 'asset') ended = true;
    else if (kind === 'title') ended = false;
    if (!ended) top = r;
  }
  return top;
}

/** The columns with a DATA, MGMT or IP heading of a second table over them, by
 *  index, and the client's number of the row it is in. `headerIndex` is the
 *  list's own header; `row` and `header` are the `secondTableRow` and
 *  `secondTableHeader` of a Conversion. That table's titles are all the rows
 *  above its header up to an asset's: `row` can be below them, as a title row
 *  that also says SOURCE was read as an asset. They reach as far as the first
 *  table's do, and as there not over a column that is ours by its own header.
 *  From `row` on, a cell that is such a heading always counts for its own
 *  column. */
export function secondTableHeadings(
  sheet: SheetData, headerIndex: number, row: number, header: number, template: MoveAssetTemplateColumn[],
): Map<number, number> {
  const top = firstTitleRow(sheet.rows, headerIndex, header - 1, template);
  const rows = sheet.rows.slice(top);
  const merges = sheet.merges.map(({ s, e }) => (
    { s: { c: s.c, r: s.r - top }, e: { c: e.c, r: e.r - top } }));
  const ownHeader = header - 1 - top;
  const headings = new Map<number, number>();
  const body = tableBody(rows, ownHeader, template).rows;
  for (const [c, r] of columnsUnderSensitive({ ...sheet, rows, merges }, ownHeader, body)) {
    if (!ourField(rows[ownHeader]?.[c] ?? '', template)) headings.set(c, top + r + 1);
  }
  for (let r = row; r <= header; r++) {
    sheet.rows[r - 1].forEach((v, c) => { if (sensitiveKind(v)) headings.set(c, r); });
  }
  return headings;
}

/** The columns that are mostly addresses in a second table, by index. In the
 *  whole list they can be a few under many other values. `header` is that
 *  table's `secondTableHeader`, and `listRows` has its `secondTableRow`. It
 *  ends at the next header, also where that is the list's own again. */
export function secondTableIpColumns(
  { rows }: SheetData, headerIndex: number, header: number,
  template: MoveAssetTemplateColumn[], listRows: ReadonlySet<number>,
): number[] {
  const below = tableBody(rows, headerIndex, template, listRows).rows.slice(header - headerIndex - 1);
  const again = below.findIndex((r) => r.length === 0);       // tableBody has the list's own header as []
  const body = again === -1 ? below : below.slice(0, again);
  const width = body.reduce((w, r) => Math.max(w, r.length), 0);
  return Array.from({ length: width }, (_, c) => c).filter((c) => mostlyIps(body.map((r) => r[c] ?? '')));
}

/** The client's columns. `listRows` are the rows, by the client's own number
 *  (`secondTableRow`), that a person says are in the list: give convertRows the
 *  same ones. */
export function sourceColumns(
  sheet: SheetData, headerIndex: number, template: MoveAssetTemplateColumn[], listRows?: ReadonlySet<number>,
): SourceColumn[] {
  const { rows } = sheet;
  const header = rows[headerIndex] ?? [];
  const body = tableBody(rows, headerIndex, template, listRows).rows;
  let width = header.length;
  for (const r of body) if (r.length > width) width = r.length;
  const reached = columnsUnderSensitive(sheet, headerIndex, body);
  const taken = new Set<string>();
  const out: SourceColumn[] = [];
  for (let c = 0; c < width; c++) {
    const values = body.map((r) => r[c] ?? '').filter((v) => v !== '');
    const typed = header[c] ?? '';
    if (!typed && !values.length) continue;
    const name = freeName(typed || `Column ${XLSX.utils.encode_col(c)}`, taken);
    out.push({
      index: c,
      header: name,
      samples: [...new Set(values)].slice(0, 3),
      unnamed: !typed,
      ipValues: mostlyIps(values),
      underSensitive: reached.has(c) && !sensitiveKind(name) && !ourField(name, template),
    });
  }
  return out;
}

export function normalize(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
}

/** The field a header has when the importer reads it as one of ours: one of
 *  our headers or its aliases, trimmed and in any case, but nothing looser. */
export function ourField(header: string, template: MoveAssetTemplateColumn[]): string | null {
  const name = header.trim().toLowerCase();
  return template.find((t) => [t.header, ...t.aliases].some((a) => a.toLowerCase() === name))?.field ?? null;
}

const isCableHeader = (header: string) => /^(Data [1-6]|Mgmt [12])$/.test(header);

/** What becomes of a column set to `target`, one of our headers ('' or
 *  undefined is Skip). Only a person's own choice of a Data or Mgmt column
 *  saves a DATA or MGMT one, and nothing saves one that is IP by name. */
export function columnFate(col: SourceColumn, target: string | undefined): ColumnFate {
  const kind = sensitiveKind(col.header);
  if (kind === 'ip') return 'stripped';
  if (kind) return target && isCableHeader(target) ? 'matched' : 'stripped';
  if (target) return 'matched';
  return col.ipValues || col.underSensitive || col.wasStripped ? 'stripped' : 'kept';
}

/** The columns of ours that a column can be matched to. */
export function targetsFor(col: SourceColumn, template: MoveAssetTemplateColumn[]): MoveAssetTemplateColumn[] {
  const kind = sensitiveKind(col.header);
  if (kind === 'ip') return [];
  return kind ? template.filter((t) => isCableHeader(t.header)) : template;
}

const isOurReference = (s: SheetData) => s.name === 'Reference' && s.rows[0]?.[0] === 'Required column';

/** Whether a file can be uploaded as it is: 'as-is' for one in our template,
 *  'cables' when it also has values in Data or Mgmt columns, which are saved
 *  only if a person says so, and null for a raw F-T. `sheets` is every sheet
 *  of the workbook, empty ones too: the importer reads the first. */
export function readyForImport(
  sheets: SheetData[], template: MoveAssetTemplateColumn[],
): 'as-is' | 'cables' | null {
  const [first, ...others] = sheets;
  if (!first || others.some((s) => sheetHasData(s) && !isOurReference(s))) return null;
  const columns = sourceColumns(first, 0, template);
  const fields = columns.map((c) => ourField(c.header, template));
  if (fields.includes(null) || !fields.includes('serial_number')) return null;
  if (new Set(fields).size < fields.length) return null;     // the importer would keep only the last
  const table = tableBody(first.rows, 0, template);
  if (table.secondTableRow !== null || table.repeatsHeader) return null;
  return columns.some((c) => sensitiveKind(c.header) && c.samples.length) ? 'cables' : 'as-is';
}

const DEST_WORDS = ['to', 'dest', 'destination', 'dst', 'new', 'target', 'future'];

/** The keyword-rule table from the spec, first match wins. `nameWords` are the
 *  tokens the name rule accepts (the suggestion pass narrows them to `name`);
 *  `nameTaken` lets "Owner Name" fall through to Owner once Asset Name is spoken for. */
function keywordRules(header: string, nameWords: string[], nameTaken = false): string | null {
  const t = normalize(header).split(' ').filter(Boolean);
  const has = (w: string) => t.includes(w);
  const any = (ws: string[]) => ws.some(has);
  const side = any(DEST_WORDS) ? 'destination' : 'source';
  const sn = t.some((w, i) => w === 's' && t[i + 1] === 'n');

  if (has('vendor') && any(['involvement', 'involved'])) return 'vendor_involvement';
  if (has('serial') || has('sn') || sn || (has('service') && has('tag'))) return 'serial_number';
  if (any(['rfid', 'epc'])) return 'rfid_tag';
  if (has('model')) return 'asset_model';
  if (any(['make', 'manufacturer', 'mfr', 'mfg', 'brand', 'vendor'])) return 'asset_make';
  // "U Height" / "Rack Size" are measurements, not a position
  if (!any(['height', 'size']) && (any(['ru', 'u', 'elevation']) || (has('rack') && has('position')))) {
    return `${side}_ru`;
  }
  if (any(['position', 'orientation', 'face', 'side'])) return `${side}_position`;
  if (any(['rack', 'cabinet', 'cab'])) return `${side}_rack`;
  if (has('pod')) return `${side}_pod`;
  if (!nameTaken && any(nameWords)) return 'asset_name';
  if (any(['priority', 'wave'])) return 'priority';
  if (has('disposition')) return 'disposition';
  if (any(['owner', 'ownership'])) return 'owner';
  return null;
}

/** The full keyword table, as a single column is read on its own. */
export function keywordField(header: string): string | null {
  return keywordRules(header, ['hostname', 'host', 'name']);
}

/** The specific tier: a hostname/host column is the asset name even when a
 *  generic-name column ("Owner Name") sits to its left. */
function specificField(header: string): string | null {
  const t = normalize(header).split(' ');
  return (t.includes('hostname') || t.includes('host')) && keywordField(header) === 'asset_name'
    ? 'asset_name' : null;
}

/** A target for each column whose header suggests one. A DATA, MGMT or IP
 *  column never gets one, even spelled like ours: saving it is a person's
 *  choice. Nor does a column of addresses, unless its header is ours or
 *  suggests a rack: rack names can look like addresses (14.2.3.10), and a rack
 *  that is skipped without a word is worse. A column under a sensitive title
 *  gets none either. `alreadyTaken` is the targets (our headers) that other
 *  columns have. */
export function suggestMapping(
  columns: SourceColumn[], template: MoveAssetTemplateColumn[], alreadyTaken: Iterable<string> = [],
): ColumnMapping {
  const byName = new Map<string, string>();
  for (const t of template) {
    for (const a of [t.header, ...t.aliases]) {
      const k = normalize(a);
      if (!byName.has(k)) byName.set(k, t.header);
    }
  }
  const byField = new Map(template.map((t) => [t.field, t.header]));
  const racks = [byField.get('source_rack'), byField.get('destination_rack')];
  const mapping: ColumnMapping = {};
  const taken = new Set(alreadyTaken);
  const assign = (col: SourceColumn, header: string | undefined) => {
    if (!header || taken.has(header) || mapping[col.index]) return;
    if (col.ipValues && !racks.includes(header) && !ourField(col.header, template)) return;
    mapping[col.index] = header;
    taken.add(header);
  };
  // "Column U" is a position, not a rack unit
  const open = columns.filter((c) => !c.unnamed && !c.underSensitive && !sensitiveKind(c.header));
  for (const c of open) assign(c, byName.get(normalize(c.header)));
  for (const c of open) {
    const f = specificField(c.header);
    assign(c, f ? byField.get(f) : undefined);
  }
  for (const c of open) {
    const f = keywordRules(c.header, ['name'], taken.has(byField.get('asset_name') ?? ''));
    assign(c, f ? byField.get(f) : undefined);
  }
  return mapping;
}

/** The cleaned file's columns and rows: our Serial Number and the matched
 *  columns in template order, then the client's other columns in theirs. A
 *  second column with the same target counts as skipped. */
export function convertRows(
  sheet: SheetData, headerIndex: number, columns: SourceColumn[],
  mapping: ColumnMapping, template: MoveAssetTemplateColumn[], listRows?: ReadonlySet<number>,
): Conversion {
  const ours = new Set(template.map((t) => t.header));
  const matched = new Map<string, SourceColumn>();
  const extras: SourceColumn[] = [];
  const stripped: string[] = [];
  for (const c of columns) {
    const picked = mapping[c.index];
    const target = picked && ours.has(picked) && !matched.has(picked) ? picked : '';
    const fate = columnFate(c, target);
    if (fate === 'matched') matched.set(target, c);
    else if (fate === 'kept') extras.push(c);
    else stripped.push(c.header);
  }

  const file: { header: string; source?: SourceColumn }[] = template
    .filter((t) => matched.has(t.header) || t.field === 'serial_number')
    .map((t) => ({ header: t.header, source: matched.get(t.header) }));
  // an extra the importer would read as ours gets a name it doesn't know
  const taken = new Set([...file, ...extras].map((c) => c.header.toLowerCase()));
  for (const c of extras) {
    file.push({
      header: ourField(c.header, template) ? freeName(`${c.header} (client)`, taken) : c.header,
      source: c,
    });
  }

  const table = tableBody(sheet.rows, headerIndex, template, listRows);
  let blankRows = 0;
  const out = table.rows.map((r) => {
    if (columns.every((c) => (r[c.index] ?? '') === '')) { blankRows++; return []; }
    return file.map(({ source }) => (source ? r[source.index] ?? '' : ''));
  });
  return {
    header: file.map((c) => c.header),
    rows: out,
    names: Object.fromEntries(file.map((c) => [c.header, c.source?.header ?? null])),
    blankRows,
    secondTableRow: table.secondTableRow,
    secondTableHeader: table.secondTableHeader,
    kept: extras.map((c) => c.header),
    stripped,
  };
}

/** Blank data cells are left out of the sheet (a null stays absent), which keeps
 *  a 20k-row file well under the import's 20 MB limit; the header row is whole.
 *  A blank row leaves a gap, so every row keeps its number. */
export function convertedWorkbook(conv: Conversion): XLSX.WorkBook {
  const wb = XLSX.utils.book_new();
  const data = conv.rows.map((r) => r.map((v) => (v === '' ? null : v)));
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([conv.header, ...data]), CONVERTED_SHEET);
  return wb;
}

export function convertedFilename(source: string): string {
  const base = source.replace(/\.[^./\\]+$/, '') || 'from-to';
  return `${base}-converted.xlsx`;
}
