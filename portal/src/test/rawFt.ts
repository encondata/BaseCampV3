/**
 * For the tests of the pages that take a client's From-To (F-T): our template's
 * columns, a workbook to drop, and what a file holds, as the importer reads it.
 */
import * as XLSX from 'xlsx';

import type { MoveAssetTemplateColumn } from '../lib/api';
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

/** The rows of a file's one sheet. */
export async function rowsOf(file: File): Promise<string[][]> {
  const sheets = readWorkbook(await file.arrayBuffer());
  if (sheets.length !== 1) throw new Error(`${sheets.length} sheets`);
  return sheets[0].rows;
}
