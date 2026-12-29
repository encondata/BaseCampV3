/**
 * For the tests of the pages that take a client's From-To (F-T): our template's
 * columns, a workbook to drop, and what a file holds, as the importer reads it.
 */
import * as XLSX from 'xlsx';

import type { FtMatches, MoveAssetTemplateColumn } from '../lib/api';
import { readWorkbook } from '../lib/ftConvert';

// jsdom's File has no arrayBuffer()
if (!File.prototype.arrayBuffer) {
  File.prototype.arrayBuffer = function arrayBuffer(this: File) {
    return new Promise<ArrayBuffer>((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(r.result as ArrayBuffer);
      r.onerror = () => reject(r.error);
      r.readAsArrayBuffer(this);
    });
  };
}

const HEADERS = ['Serial Number', 'Asset Name', 'Asset Make', 'Asset Model', 'RFID Tag',
  'Priority', 'Disposition', 'Owner', 'Source Pod', 'Source Rack', 'Source RU',
  'Source Position', 'Destination Pod', 'Destination Rack', 'Destination RU',
  'Destination Position', 'Data 1', 'Data 2', 'Data 3', 'Data 4', 'Data 5', 'Data 6',
  'Mgmt 1', 'Mgmt 2', 'Vendor Involvement'];

export const FT_TEMPLATE: MoveAssetTemplateColumn[] = HEADERS.map((header, i) => ({
  header, field: header.toLowerCase().replace(/ /g, '_'), aliases: [header.toLowerCase()],
  required: i === 0, accepts: 'x', example: '',
}));

export function xlsxFile(wb: XLSX.WorkBook, name: string): File {
  return new File([XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer], name);
}

export function sheetFile(rows: string[][], name = 'Acme FT.xlsx'): File {
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(rows), 'Sheet1');
  return xlsxFile(wb, name);
}

/** A client's list, with a column of ports and one of addresses. */
export const RAW_FT = [
  ['Acme move list'],
  ['Hostname', 'S/N', 'Future Rack', 'Notes', 'DATA 1', 'iDRAC IP'],
  ['web-01', 'SN1', 'R1', 'keep-1', 'gi1/0/1', '10.0.0.1'],
  ['web-02', 'SN2', 'R2', 'keep-2', 'gi1/0/2', '10.0.0.2'],
];

/** What a move remembers once RAW_FT was matched as suggested. */
export const RAW_FT_SAVED: FtMatches = {
  columns: {
    hostname: { header: 'Hostname', target: 'asset_name' },
    's/n': { header: 'S/N', target: 'serial_number' },
    'future rack': { header: 'Future Rack', target: 'destination_rack' },
    notes: { header: 'Notes', target: null },
    'data 1': { header: 'DATA 1', target: null, stripped: true },
    'idrac ip': { header: 'iDRAC IP', target: null, stripped: true },
  },
  last_targets: ['serial_number', 'asset_name', 'destination_rack'],
  sheet: 'Sheet1', header_row: 2, saved_at: '2026-12-01T15:00:00Z',
};

/** A file in our own template. */
export const ourFile = (name = 'assets.xlsx') => sheetFile([['Serial Number', 'Asset Name'], ['SN1', 'web-01']], name);

/** A promise to settle later. */
export function later<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, no) => { resolve = ok; reject = no; });
  return { promise, resolve, reject };
}

/** The rows of a file's one sheet. */
export async function rowsOf(file: File): Promise<string[][]> {
  const sheets = readWorkbook(await file.arrayBuffer());
  if (sheets.length !== 1) throw new Error(`${sheets.length} sheets`);
  return sheets[0].rows;
}
