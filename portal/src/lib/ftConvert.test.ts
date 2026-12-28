import * as XLSX from 'xlsx';
import { describe, expect, it, vi } from 'vitest';

import type { MoveAssetTemplateColumn } from './api';
import {
  CONVERTED_SHEET, columnFate, convertRows, convertedFilename, convertedWorkbook, detectHeaderRow,
  keywordField, normalize, ourField, readWorkbook, readyForImport, secondTableHeadings, secondTableIpColumns,
  sheetHasData, sourceColumns, suggestMapping, targetsFor, type ColumnMapping, type SourceColumn,
} from './ftConvert';

const HEADERS = ['Serial Number', 'Asset Name', 'Asset Make', 'Asset Model', 'RFID Tag',
  'Priority', 'Disposition', 'Owner', 'Source Pod', 'Source Rack', 'Source RU',
  'Source Position', 'Destination Pod', 'Destination Rack', 'Destination RU',
  'Destination Position', 'Data 1', 'Data 2', 'Data 3', 'Data 4', 'Data 5', 'Data 6',
  'Mgmt 1', 'Mgmt 2', 'Vendor Involvement'];
const FIELDS = HEADERS.map((h) => h.toLowerCase().replace(/ /g, '_'));
const TEMPLATE: MoveAssetTemplateColumn[] = HEADERS.map((header, i) => ({
  header, field: FIELDS[i], aliases: [header.toLowerCase()],
  required: i === 0, accepts: 'x', example: '',
}));
TEMPLATE[8].aliases.push('pod', 'pod #');           // the import's lone-pod aliases

const sheetOf = (rows: string[][]) => ({ name: 'S', rows, merges: [] });
const columnsOf = (rows: string[][], headerIndex: number) => sourceColumns(sheetOf(rows), headerIndex, TEMPLATE);

function xlsxBuffer(sheets: Record<string, unknown[][]>): ArrayBuffer {
  const wb = XLSX.utils.book_new();
  for (const [name, aoa] of Object.entries(sheets)) {
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(aoa), name);
  }
  return XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
}

describe('readWorkbook', () => {
  it('keeps sheet order and names, trims trailing blank rows, flags empty sheets', () => {
    const sheets = readWorkbook(xlsxBuffer({
      Second: [['a', 'b'], ['1', '2'], [], ['', '']],
      First: [],
      Third: [['x']],
    }));
    expect(sheets.map((s) => s.name)).toEqual(['Second', 'First', 'Third']);
    expect(sheets[0].rows).toEqual([['a', 'b'], ['1', '2']]);
    expect(sheets[1].rows).toEqual([]);
    expect(sheetHasData(sheets[0])).toBe(true);
    expect(sheetHasData(sheets[1])).toBe(false);
    expect(sheetHasData({ name: 'blank', rows: [['', ''], ['']], merges: [] })).toBe(false);
  });

  it('reads cells as text', () => {
    const ws = XLSX.utils.aoa_to_sheet([['n', 'v'], [0, 0]]);
    ws.A2 = { t: 'n', v: 45658, z: 'yyyy-mm-dd' };
    ws.B2 = { t: 'n', v: 123456789012 };
    ws.A3 = { t: 'n', v: 12.5 };
    ws.B3 = { t: 'b', v: true };
    ws.A4 = { t: 's', v: '  web-01 ' };
    ws['!ref'] = 'A1:B4';
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'S');
    const buf = XLSX.write(wb, { type: 'array', bookType: 'xlsx', cellDates: false }) as ArrayBuffer;
    const rows = readWorkbook(buf)[0].rows;
    expect(rows[1][0]).toBe('2025-01-01');
    expect(rows[1][1]).toBe('123456789012');
    expect(rows[2][0]).toBe('12.5');
    expect(rows[2][1]).toBe('TRUE');
    expect(rows[3][0]).toBe('web-01');
  });

  it('reads UTF-8 CSV text and drops a leading BOM', () => {
    const enc = (t: string) => new TextEncoder().encode(t).buffer as ArrayBuffer;
    expect(readWorkbook(enc('Name,City\ncafé,Zürich\n'))[0].rows)
      .toEqual([['Name', 'City'], ['café', 'Zürich']]);
    expect(readWorkbook(enc('\uFEFFName,City\ncafé,Zürich\n'))[0].rows[0][0]).toBe('Name');
  });

  it('reads a Windows-1252 CSV that is not valid UTF-8', () => {
    // caf\xe9,Z\xfcrich as single bytes
    const bytes = Uint8Array.from([...'Name,City\ncaf', 0xe9, ',Z', 0xfc, 'rich\n']
      .flatMap((x) => (typeof x === 'number' ? [x] : [...x].map((ch) => ch.charCodeAt(0)))));
    expect(readWorkbook(bytes.buffer as ArrayBuffer)[0].rows)
      .toEqual([['Name', 'City'], ['café', 'Zürich']]);
  });

  it('reads a UTF-16BE CSV with a BOM', () => {
    const text = 'Name,City\ncafé,Zürich\n';
    const bytes = new Uint8Array(2 + text.length * 2);
    bytes[0] = 0xfe; bytes[1] = 0xff;
    for (let i = 0; i < text.length; i++) {
      bytes[2 + i * 2] = text.charCodeAt(i) >> 8;
      bytes[3 + i * 2] = text.charCodeAt(i) & 0xff;
    }
    expect(readWorkbook(bytes.buffer as ArrayBuffer)[0].rows)
      .toEqual([['Name', 'City'], ['café', 'Zürich']]);
  });

  it('reads a UTF-16LE CSV with a BOM', () => {
    const text = 'Name,City\ncafé,Zürich\n';
    const bytes = new Uint8Array(2 + text.length * 2);
    bytes[0] = 0xff; bytes[1] = 0xfe;
    for (let i = 0; i < text.length; i++) {
      bytes[2 + i * 2] = text.charCodeAt(i) & 0xff;
      bytes[3 + i * 2] = text.charCodeAt(i) >> 8;
    }
    expect(readWorkbook(bytes.buffer as ArrayBuffer)[0].rows)
      .toEqual([['Name', 'City'], ['café', 'Zürich']]);
  });

  it('does not log a codepage warning when reading', () => {
    const warn = vi.spyOn(console, 'error').mockImplementation(() => {});
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});
    readWorkbook(new TextEncoder().encode('a,b\n1,2\n').buffer as ArrayBuffer);
    readWorkbook(xlsxBuffer({ S: [['a', 'b'], ['1', '2']] }));
    const calls = [...warn.mock.calls, ...log.mock.calls].flat().join(' ');
    warn.mockRestore(); log.mockRestore();
    expect(calls).not.toContain('Codepage');
  });

  it('reads only the real extent of a sheet that declares A1:XFD1048576', () => {
    const ws = XLSX.utils.aoa_to_sheet([['Serial', 'Name'], ['s1', 'a'], ['s2', 'b']]);
    // The writer loops over the declared range, so declare the huge one only for the
    // <dimension> element (the writer's 5th read of !ref) and the real one everywhere else.
    let reads = 0;
    Object.defineProperty(ws, '!ref', {
      enumerable: true,
      get: () => (++reads === 5 ? 'A1:XFD1048576' : 'A1:B3'),
    });
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'S');
    reads = 0;
    const buf = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
    // precondition: the file really declares the oversized range
    expect(XLSX.read(buf, { type: 'array' }).Sheets.S['!ref']).toBe('A1:XFD1048576');
    const t0 = Date.now();
    const rows = readWorkbook(buf)[0].rows;
    expect(Date.now() - t0).toBeLessThan(2000);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveLength(2);
    expect(rows).toEqual([['Serial', 'Name'], ['s1', 'a'], ['s2', 'b']]);
  });

  it('reads a legacy .xls workbook', () => {
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([['Serial', 'Name'], ['00123', 'web-01']]), 'Old');
    const buf = XLSX.write(wb, { type: 'array', bookType: 'biff8' }) as ArrayBuffer;
    expect(readWorkbook(buf)).toEqual([
      { name: 'Old', rows: [['Serial', 'Name'], ['00123', 'web-01']], merges: [] }]);
  });

  it('returns time-only numbers as their value, not a date', () => {
    const ws = XLSX.utils.aoa_to_sheet([['t'], [0]]);
    ws.A2 = { t: 'n', v: 0.5, z: 'h:mm' };
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'S');
    const buf = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
    expect(readWorkbook(buf)[0].rows[1][0]).toBe('0.5');
  });

  it('honors the 1904 date system', () => {
    const ws = XLSX.utils.aoa_to_sheet([['d'], [0]]);
    ws.A2 = { t: 'n', v: 43196, z: 'yyyy-mm-dd' };
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'S');
    wb.Workbook = { WBProps: { date1904: true } };
    const buf = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
    // serial 43196 is 2018-04-06 in the 1900 system, 1462 days later in the 1904 one
    expect(readWorkbook(buf)[0].rows[1][0]).toBe('2022-04-07');
  });

  it('keeps CSV text as typed', () => {
    const buf = new TextEncoder().encode('Serial,Name\n00123,web-01\n').buffer as ArrayBuffer;
    expect(readWorkbook(buf)[0].rows).toEqual([['Serial', 'Name'], ['00123', 'web-01']]);
  });

  it('reads a line break inside a cell the same way from a CSV as from a workbook', () => {
    const buf = new TextEncoder().encode('"Rack\r\nName",U\r\n"a\r\nb",2\r\n').buffer as ArrayBuffer;
    expect(readWorkbook(buf)[0].rows).toEqual([['Rack\nName', 'U'], ['a\nb', '2']]);
  });
});

describe('detectHeaderRow', () => {
  it('skips title and blank rows', () => {
    expect(detectHeaderRow([['Acme Corp move list'], [], ['Hostname', 'Serial'], ['a', 'b']])).toBe(2);
  });
  it('picks the row with the most filled cells, not a merged group row above it', () => {
    expect(detectHeaderRow([
      ['', 'From', '', 'To', ''],
      ['Hostname', 'Rack', 'U', 'Rack', 'U'],
      ['web-01', 'R1', '4', 'R2', '8'],
    ])).toBe(1);
  });
  it('keeps a header with a few blank cells over a fuller data row below it', () => {
    expect(detectHeaderRow([
      ['Hostname', 'Serial', 'Rack', '', 'U', 'Notes', '', 'Owner'],
      ['web-01', 'SN1', 'R1', 'x', '4', 'n', 'y', 'ops'],
    ])).toBe(0);
  });
  it('breaks ties toward the earliest row', () => {
    expect(detectHeaderRow([['a', 'b'], ['c', 'd']])).toBe(0);
  });
  it('falls back to the first row', () => {
    expect(detectHeaderRow([['a'], ['b'], ['c']])).toBe(0);
  });
});

describe('sourceColumns', () => {
  it('names blank headers, drops empty ones, numbers duplicates, samples distinct values', () => {
    const rows = [
      ['Serial', '', '', 'serial', 'Serial'],
      ['s1', 'x', '', 's1', 'q'],
      ['s2', 'y', '', 's1', 'q'],
      ['s1', 'x', '', 's3', 'r'],
      ['s4', 'z', '', 's4', 's'],
      ['s5', '', '', 's5', 't'],
    ];
    const cols = columnsOf(rows, 0);
    expect(cols.map((c) => c.header)).toEqual(
      ['Serial', 'Column B', 'serial (2)', 'Serial (3)']);
    expect(cols.map((c) => c.index)).toEqual([0, 1, 3, 4]);
    expect(cols[0].samples).toEqual(['s1', 's2', 's4']);
    expect(cols[1].samples).toEqual(['x', 'y', 'z']);
    expect(cols[2].samples).toEqual(['s1', 's3', 's4']);
  });

  it('handles hundreds of thousands of rows', () => {
    const rows: string[][] = [['Serial', 'Name']];
    for (let i = 0; i < 300000; i++) rows.push([`s${i}`, 'x']);
    const cols = columnsOf(rows, 0);
    expect(cols.map((c) => c.header)).toEqual(['Serial', 'Name']);
    expect(cols[0].samples).toEqual(['s0', 's1', 's2']);
  });

  it('numbers a duplicate exactly', () => {
    const cols = columnsOf([['Serial', 'Serial'], ['a', 'b']], 0);
    expect(cols.map((c) => c.header)).toEqual(['Serial', 'Serial (2)']);
  });

  it('names a blank header with data Column C when it is the third column', () => {
    const cols = columnsOf([['a', 'b', ''], ['1', '2', '3']], 0);
    expect(cols.map((c) => c.header)).toEqual(['a', 'b', 'Column C']);
    expect(cols.map((c) => c.unnamed)).toEqual([false, false, true]);
  });

  it('never gives two columns one name, even when the client numbered one themselves', () => {
    const cols = columnsOf([['Rack', 'rack (2)', 'Rack', 'Column E', ''],
      ['a', 'b', 'c', 'd', 'e']], 0);
    expect(cols.map((c) => c.header)).toEqual(['Rack', 'rack (2)', 'Rack (3)', 'Column E', 'Column E (2)']);
  });

  it('judges addresses by every filled cell, not by the samples', () => {
    const cols = columnsOf([
      ['OOB', 'Host', 'Link'],
      ['a', '10.0.0.1', '10.0.0.1'],
      ['b', '10.0.0.2', ''],
      ['c', '10.0.0.3', ''],
      ['10.0.0.1', 'd', '10.0.0.2'],
      ['10.0.0.2', 'e', ''],
      ['10.0.0.3', 'f', ''],
      ['10.0.0.4', 'g', ''],
    ], 0);
    expect(cols.map((c) => c.ipValues)).toEqual([true, false, true]);
  });
});

describe('normalize', () => {
  it('lowercases and collapses punctuation', () => {
    expect(normalize('S/N #')).toBe('s n');
  });
});

describe('keywordField', () => {
  const table: [string, string | null][] = [
    ['Hostname', 'asset_name'],
    ['S/N', 'serial_number'],
    ['Service Tag', 'serial_number'],
    ['EPC', 'rfid_tag'],
    ['Manufacturer', 'asset_make'],
    ['Vendor', 'asset_make'],
    ['Vendor Involved', 'vendor_involvement'],
    ['Model Name', 'asset_model'],
    ['Rack Name', 'source_rack'],
    ['From Cabinet', 'source_rack'],
    ['To Rack', 'destination_rack'],
    ['New U', 'destination_ru'],
    ['Rack Position', 'source_ru'],
    ['Dest Side', 'destination_position'],
    ['Pod', 'source_pod'],
    ['Data 3', null],
    ['Management 2', null],
    ['Future Rack', 'destination_rack'],
    ['Future RU', 'destination_ru'],
    ['Future Position', 'destination_position'],
    ['Future Pod', 'destination_pod'],
    ['Current Rack', 'source_rack'],
    ['DCIM/Ownership', 'owner'],
    ['Wave', 'priority'],
    ['Notes', null],
    ['U Height', null],
    ['Rack Size', 'source_rack'],
    ['Owner Name', 'asset_name'],
  ];
  it.each(table)('%s -> %s', (header, field) => {
    expect(keywordField(header)).toBe(field);
  });
});

const col = (index: number, header: string, more: Partial<SourceColumn> = {}): SourceColumn =>
  ({ index, header, samples: [], unnamed: false, ipValues: false, underSensitive: false, ...more });

describe('suggestMapping', () => {
  it('exact beats keyword', () => {
    expect(suggestMapping([col(0, 'Hostname'), col(1, 'Asset Name')], TEMPLATE))
      .toEqual({ 1: 'Asset Name' });
  });
  it('gives each target to one column', () => {
    expect(suggestMapping([col(0, 'Serial'), col(1, 'Serial (2)')], TEMPLATE))
      .toEqual({ 0: 'Serial Number' });
  });
  it('a specific Hostname beats the generic Name word, whatever the column order', () => {
    expect(suggestMapping([col(0, 'Owner Name'), col(1, 'Hostname')], TEMPLATE))
      .toEqual({ 0: 'Owner', 1: 'Asset Name' });
    expect(suggestMapping([col(0, 'Hostname'), col(1, 'Owner Name')], TEMPLATE))
      .toEqual({ 0: 'Asset Name', 1: 'Owner' });
  });
  it('suggests nothing that is taken already, and reads Owner Name knowing that Asset Name is', () => {
    const columns = [col(0, 'Hostname'), col(1, 'Owner Name'), col(2, 'Future Rack'), col(3, 'Rack')];
    expect(suggestMapping(columns, TEMPLATE, ['Asset Name', 'Destination Rack']))
      .toEqual({ 1: 'Owner', 3: 'Source Rack' });
  });
  it('a plain Name column still matches Asset Name when no host column exists', () => {
    expect(suggestMapping([col(0, 'Name')], TEMPLATE)).toEqual({ 0: 'Asset Name' });
  });
  it('does not take U Height for RU', () => {
    expect(suggestMapping([col(0, 'U Height'), col(1, 'U')], TEMPLATE)).toEqual({ 1: 'Source RU' });
  });
  it('matches Pod # to Source Pod by alias', () => {
    expect(suggestMapping([col(0, 'Pod #')], TEMPLATE)).toEqual({ 0: 'Source Pod' });
  });
  it('takes Future for the destination, also to the left of the current location', () => {
    const headers = ['Future Rack', 'Future RU', 'Future Position', 'Future Pod', 'Rack', 'RU', 'Position', 'Pod'];
    expect(suggestMapping(headers.map((h, i) => col(i, h)), TEMPLATE)).toEqual({
      0: 'Destination Rack', 1: 'Destination RU', 2: 'Destination Position', 3: 'Destination Pod',
      4: 'Source Rack', 5: 'Source RU', 6: 'Source Position', 7: 'Source Pod',
    });
  });
  it('takes Ownership for the owner, unless there is an Owner column', () => {
    expect(suggestMapping([col(0, 'DCIM/Ownership')], TEMPLATE)).toEqual({ 0: 'Owner' });
    expect(suggestMapping([col(0, 'DCIM/Ownership'), col(1, 'Owner')], TEMPLATE)).toEqual({ 1: 'Owner' });
  });
  it('suggests nothing for a DATA, MGMT or IP column, even one spelled like ours', () => {
    const headers = ['DATA 1', 'DATA1', 'MGMT 2', 'Data 1', 'Mgmt 1', 'Data Port Position', 'Host IP', 'iDRAC Name'];
    expect(suggestMapping(headers.map((h, i) => col(i, h)), TEMPLATE)).toEqual({});
  });
  it('suggests nothing for a column of addresses, and strips it', () => {
    const headers = ['Serial Console', 'Vendor Access', 'Model URL', 'Hostname', 'Asset-Name'];
    const rows = [headers, headers.map((_, i) => `https://10.20.30.${i}/ui`)];
    const cols = columnsOf(rows, 0);
    expect(suggestMapping(cols, TEMPLATE)).toEqual({});
    const conv = convertRows(sheetOf(rows), 0, cols, suggestMapping(cols, TEMPLATE), TEMPLATE);
    expect(conv.stripped).toEqual(headers);
    expect(JSON.stringify(conv)).not.toContain('10.20');
  });
  it('leaves the target of a column of addresses to the next column', () => {
    expect(suggestMapping([col(0, 'Host', { ipValues: true }), col(1, 'Name')], TEMPLATE)).toEqual({ 1: 'Asset Name' });
  });
  it('still matches a column of addresses whose header is ours', () => {
    expect(suggestMapping([col(0, 'asset name', { ipValues: true })], TEMPLATE)).toEqual({ 0: 'Asset Name' });
  });
  it('still suggests a rack whose names look like addresses', () => {
    const cols = columnsOf([['Current Rack', 'Future Rack'], ['14.2.3.10', '14.2.3.11'], ['14.2.4.1', '9.1.1.2']], 0);
    expect(cols.map((c) => c.ipValues)).toEqual([true, true]);
    expect(suggestMapping(cols, TEMPLATE)).toEqual({ 0: 'Source Rack', 1: 'Destination Rack' });
  });
  it('suggests nothing for a column with no header, whatever its position is called', () => {
    const header = Array.from({ length: 21 }, (_, i) => (i === 20 ? '' : `Extra ${i}`));
    const cols = columnsOf([header, header.map(() => 'x')], 0);
    expect(cols[20]).toMatchObject({ header: 'Column U', unnamed: true });
    expect(suggestMapping(cols, TEMPLATE)).toEqual({});
    // a header the client typed that way is still read
    expect(suggestMapping([col(20, 'Column U')], TEMPLATE)).toEqual({ 20: 'Source RU' });
  });
});

describe('ourField', () => {
  it('accepts a header or alias, trimmed and in any case, and nothing looser', () => {
    expect(ourField('Serial Number', TEMPLATE)).toBe('serial_number');
    expect(ourField('  POD # ', TEMPLATE)).toBe('source_pod');
    expect(ourField('Serial-Number', TEMPLATE)).toBeNull();
    expect(ourField('Serial Number (2)', TEMPLATE)).toBeNull();
    expect(ourField('', TEMPLATE)).toBeNull();
  });
});

const CABLES = HEADERS.slice(16, 24);

describe('columnFate and targetsFor', () => {
  it('always strips a column that is IP by name', () => {
    for (const header of ['IDRAC IP', 'MGMT IP', 'DATA 1 IP']) {
      expect(columnFate(col(0, header), undefined)).toBe('stripped');
      expect(columnFate(col(0, header), 'Asset Name')).toBe('stripped');
      expect(columnFate(col(0, header), 'Data 1')).toBe('stripped');
      expect(targetsFor(col(0, header), TEMPLATE)).toEqual([]);
    }
  });
  it('saves a DATA or MGMT column only in one of our Data and Mgmt columns', () => {
    for (const header of ['DATA 1', 'Data 1', 'MGMT', 'Management Port']) {
      expect(columnFate(col(0, header), undefined)).toBe('stripped');
      expect(columnFate(col(0, header), '')).toBe('stripped');
      expect(columnFate(col(0, header), 'Asset Name')).toBe('stripped');
      for (const target of CABLES) expect(columnFate(col(0, header), target)).toBe('matched');
      expect(targetsFor(col(0, header), TEMPLATE).map((t) => t.header)).toEqual(CABLES);
    }
  });
  it('strips a skipped column of addresses, and saves one a person matched', () => {
    expect(columnFate(col(0, 'OOB', { ipValues: true }), undefined)).toBe('stripped');
    expect(columnFate(col(0, 'OOB', { ipValues: true }), 'Asset Name')).toBe('matched');
    expect(targetsFor(col(0, 'OOB', { ipValues: true }), TEMPLATE)).toEqual(TEMPLATE);
  });
  it('treats a column under a sensitive title the same way', () => {
    const port = col(0, 'Port', { underSensitive: true });
    expect(columnFate(port, undefined)).toBe('stripped');
    expect(columnFate(port, 'Asset Name')).toBe('matched');
    expect(targetsFor(port, TEMPLATE)).toEqual(TEMPLATE);
    expect(suggestMapping([col(0, 'Rack Port', { underSensitive: true })], TEMPLATE)).toEqual({});
  });
  it('treats a column that was not saved last time the same way', () => {
    expect(columnFate(col(0, 'Console', { wasStripped: true }), undefined)).toBe('stripped');
    expect(columnFate(col(0, 'Console', { wasStripped: true }), 'Owner')).toBe('matched');
  });
  it('keeps any other skipped column', () => {
    expect(columnFate(col(0, 'Notes'), undefined)).toBe('kept');
    expect(columnFate(col(0, 'Notes'), '')).toBe('kept');
    expect(columnFate(col(0, 'Notes'), 'Owner')).toBe('matched');
    expect(targetsFor(col(0, 'Notes'), TEMPLATE)).toEqual(TEMPLATE);
  });
});

/** Second tables whose only label is Serial or RU, which can be values too. */
const SERIAL_OR_RU: [string, string[][]][] = [
  ['Serial #, Description, DATA 1, MGMT', [['Serial #', 'Description', 'DATA 1', 'MGMT'], ['SN7', 'web', 'sw1:1', 'sw2:1']]],
  ['Serial #, Asset, DATA 1', [['Serial #', 'Asset', 'DATA 1'], ['SN7', 'web-07', 'sw1:1']]],
  ['RU, Asset, DATA 1', [['RU', 'Asset', 'DATA 1'], ['4', 'web-07', 'sw1:1']]],
  ['Rack, RU, Asset, DATA 1, MGMT', [['Rack', 'RU', 'Asset', 'DATA 1', 'MGMT'], ['R1', '4', 'web-07', 'sw1:1', 'sw2:1']]],
];

/** Second tables with an IP under the first one's own iLO, IP, DATA or MGMT column. */
const HOST_AND_IP: [string, string[][]][] = [
  ['Host, Host IP, DATA 1', [['Host', 'Host IP', 'DATA 1'], ['web-07', '10.0.0.1', 'sw1:1']]],
  ['Host, Host IP, Zone, MGMT', [['Host', 'Host IP', 'Zone', 'MGMT'], ['web-07', '10.0.0.1', 'z', 'sw1:1']]],
  ['Host, Host IP, DATA 1 To', [['Host', 'Host IP', 'DATA 1 To'], ['web-07', '10.0.0.1', 'sw1:1']]],
  ['Host, Primary IP, Gateway', [['Host', 'Primary IP', 'Gateway'], ['web-07', '10.0.0.1', '10.0.0.254']]],
  ['Server, Old IP, New IP', [['Server', 'Old IP', 'New IP'], ['web-07', '10.0.0.1', 'same'], ['web-08', '10.0.0.2', '10.0.0.3']]],
];

/** Second tables with a number in a heading that isn't a cable's. */
const NUMBERED: [string, string[][]][] = [
  ['Host, Host IP, PDU 1, DATA 1', [['Host', 'Host IP', 'PDU 1', 'DATA 1'], ['web-07', '10.0.0.1', 'p1', 'sw1:1']]],
  ['Host, Host IP, 10G Port', [['Host', 'Host IP', '10G Port'], ['web-07', '10.0.0.1', 'sw1:1']]],
  ['Host, Host IP, VLAN 10', [['Host', 'Host IP', 'VLAN 10'], ['web-07', '10.0.0.1', '10.0.0.2']]],
  ['Name, Zone, DATA 1, NIC 1', [['Name', 'Zone', 'DATA 1', 'NIC 1'], ['web-07', 'z', 'sw1:1', 'sw2:1']]],
];

describe('readyForImport', () => {
  const sheet = (rows: string[][], name = 'Sheet1') => ({ name, rows, merges: [] });
  const OURS = [['Serial Number', 'Asset Name', 'Data 1', 'Mgmt 2'], ['SN1', 'web-01', '', '']];
  const REFERENCE = sheet([['Required column'], ['Serial Number']], 'Reference');
  const ready = (rows: string[][], ...others: ReturnType<typeof sheet>[]) =>
    readyForImport([sheet(rows), ...others], TEMPLATE);

  it('takes our template, or part of it, as it is', () => {
    expect(ready([HEADERS, HEADERS.map((h) => (CABLES.includes(h) ? '' : 'x'))])).toBe('as-is');
    expect(ready([['asset name', 'Pod #', 'SERIAL NUMBER', ''], ['web-01', '4', 'SN1', '']])).toBe('as-is');
    expect(ready(OURS)).toBe('as-is');
    expect(ready([['Serial Number']])).toBe('as-is');
  });
  it('ignores our Reference sheet and empty sheets', () => {
    expect(ready(OURS, REFERENCE, sheet([], 'Sheet3'))).toBe('as-is');
  });
  it('asks about Data and Mgmt columns that have values', () => {
    expect(ready([OURS[0], ['SN1', 'web-01', 'sw1:1', '']])).toBe('cables');
    expect(ready([OURS[0], ['SN1', '', '', ''], ['SN2', '', '', 'm:1']], REFERENCE)).toBe('cables');
  });
  it.each<[string, string[][]]>([
    ['a header that is not ours', [['Serial Number', 'Notes'], ['SN1', '']]],
    ['a spelling the importer does not accept', [['Serial Number', 'Asset-Name'], ['SN1', 'a']]],
    ['a headerless column with data', [['Serial Number', ''], ['SN1', 'x']]],
    ['a title row', [['Acme move list'], ['Serial Number'], ['SN1']]],
    ['a blank first row', [[''], ['Serial Number'], ['SN1']]],
    ['no Serial Number', [['Asset Name'], ['web-01']]],
    ['two headers for one field', [['Serial Number', 'Pod', 'Source Pod'], ['SN1', '1', '2']]],
    ['one header twice', [['Serial Number', 'Owner', 'Owner'], ['SN1', 'a', 'b']]],
    ['no data at all', []],
  ])('is not ready with %s', (_, rows) => {
    expect(ready(rows)).toBeNull();
  });
  it('is not ready with a second table, or its header repeated, further down', () => {
    for (const name of ['IDRAC IP', 'Host IP', 'Server IP', 'New IP', 'VM IP']) {
      const second = [['Host', name, '', ''], ['web-01', '10.0.0.1', '', '']];
      expect(ready([...OURS, ['', '', '', ''], ...second])).toBeNull();
      expect(ready([...OURS, ...second])).toBeNull();
    }
    expect(ready([...OURS, OURS[0], ['SN2', 'web-02', '', '']])).toBeNull();
  });
  it.each([...SERIAL_OR_RU, ...NUMBERED])('is not ready with a second table: %s', (_, second) => {
    const ours = [['Serial Number', 'Asset Name', 'Owner', 'Source Rack', 'Source RU'], ['SN1', 'web-01', 'ann', 'R1', '4']];
    expect(ready(ours)).toBe('as-is');
    expect(ready([...ours, ['', '', '', '', ''], ...second])).toBeNull();
    expect(ready([...ours, ...second])).toBeNull();
  });
  it.each(HOST_AND_IP)('is not ready with a second table with an IP under Mgmt 1: %s', (_, second) => {
    const ours = [['Asset Name', 'Mgmt 1', 'Serial Number', 'Owner'], ['web-01', '', 'SN1', 'ann']];
    expect(ready(ours)).toBe('as-is');
    expect(ready([...ours, ['', '', '', ''], ...second])).toBeNull();
    expect(ready([...ours, ...second])).toBeNull();
  });
  it('is not ready with a second sheet of data', () => {
    expect(ready(OURS, sheet([['x']], 'Sheet2'))).toBeNull();
    expect(ready(OURS, sheet([['Host', 'IDRAC IP']], 'Reference'))).toBeNull();
    expect(ready(OURS, sheet([['Required column']], 'Notes'))).toBeNull();
  });
  it('looks at the first sheet, which is the one the importer reads', () => {
    expect(ready([], sheet(OURS, 'Sheet2'))).toBeNull();
    expect(readyForImport([REFERENCE, sheet(OURS)], TEMPLATE)).toBeNull();
    expect(readyForImport([], TEMPLATE)).toBeNull();
  });
});

/** A raw F-T's conversion, with the suggestions and then `over` applied ('' is Skip). */
function convert(rows: string[][], over: Record<string, string> = {}, headerIndex = 0) {
  const columns = columnsOf(rows, headerIndex);
  const mapping: ColumnMapping = suggestMapping(columns, TEMPLATE);
  for (const c of columns) if (c.header in over) mapping[c.index] = over[c.header];
  return convertRows(sheetOf(rows), headerIndex, columns, mapping, TEMPLATE);
}

const written = (conv: ReturnType<typeof convert>) => readWorkbook(
  XLSX.write(convertedWorkbook(conv), { type: 'array', bookType: 'xlsx', compression: true }) as ArrayBuffer);

describe('convertRows', () => {
  const RAW = [
    ['Hostname', 'Owner', 'DCIM/Ownership', 'Future Rack', 'Notes', 'DATA 1', 'IDRAC IP'],
    ['web-01', 'ann', 'Platform', 'R1', 'fragile', 'sw1:eth7', '10.20.30.40'],
    ['web-02', 'bob', 'Storage', 'R2', '', 'sw1:eth8', '10.20.30.41'],
  ];

  it('has the matched columns in template order, then the extras, and no sensitive column', () => {
    const conv = convert(RAW, { Owner: '', 'DCIM/Ownership': 'Owner' });
    expect(conv).toEqual({
      header: ['Serial Number', 'Asset Name', 'Owner', 'Destination Rack', 'Owner (client)', 'Notes'],
      rows: [['', 'web-01', 'Platform', 'R1', 'ann', 'fragile'], ['', 'web-02', 'Storage', 'R2', 'bob', '']],
      names: {
        'Serial Number': null, 'Asset Name': 'Hostname', Owner: 'DCIM/Ownership',
        'Destination Rack': 'Future Rack', 'Owner (client)': 'Owner', Notes: 'Notes',
      },
      blankRows: 0,
      secondTableRow: null,
      secondTableHeader: null,
      kept: ['Owner', 'Notes'],
      stripped: ['DATA 1', 'IDRAC IP'],
    });
    expect(JSON.stringify(conv)).not.toMatch(/sw1|10\.20/);
    expect(JSON.stringify(written(conv))).not.toMatch(/sw1|10\.20|DATA|IDRAC/);
  });

  it('follows the template order, whatever order the client has', () => {
    const conv = convert([['Zone', 'To Rack', 'Rack', 'S/N', 'Aisle'], ['z', 't', 'f', 's', 'a']]);
    expect(conv.header).toEqual(['Serial Number', 'Source Rack', 'Destination Rack', 'Zone', 'Aisle']);
    expect(conv.rows).toEqual([['s', 'f', 't', 'z', 'a']]);
    expect(conv.names['Serial Number']).toBe('S/N');
  });

  it('has a DATA column only when it is matched to one of our Data or Mgmt columns', () => {
    const conv = convert(RAW, { 'DATA 1': 'Data 1' });
    expect(conv.header).toEqual(
      ['Serial Number', 'Asset Name', 'Owner', 'Destination Rack', 'Data 1', 'DCIM/Ownership', 'Notes']);
    expect(conv.rows[0][4]).toBe('sw1:eth7');
    expect(conv.names['Data 1']).toBe('DATA 1');
    expect(conv.stripped).toEqual(['IDRAC IP']);

    const wrong = convert(RAW, { Hostname: '', 'DATA 1': 'Asset Name' });
    expect(wrong.header).not.toContain('Asset Name');
    expect(wrong.stripped).toEqual(['DATA 1', 'IDRAC IP']);
    expect(JSON.stringify(wrong)).not.toContain('sw1');
  });

  it('strips an IP column even when it is given a target', () => {
    const conv = convert(RAW, { Hostname: '', 'IDRAC IP': 'Asset Name' });
    expect(conv.header).not.toContain('Asset Name');
    expect(conv.stripped).toContain('IDRAC IP');
    expect(JSON.stringify(conv)).not.toContain('10.20');
  });

  it('strips a skipped column of addresses, and keeps it when it is matched', () => {
    const rows = [['S/N', 'OOB'], ['SN1', '10.0.0.1'], ['SN2', '10.0.0.2']];
    const skipped = convert(rows);
    expect(skipped.header).toEqual(['Serial Number']);
    expect(skipped.stripped).toEqual(['OOB']);
    expect(JSON.stringify(skipped)).not.toContain('10.0');
    const matched = convert(rows, { OOB: 'Asset Name' });
    expect(matched.header).toEqual(['Serial Number', 'Asset Name']);
    expect(matched.rows).toEqual([['SN1', '10.0.0.1'], ['SN2', '10.0.0.2']]);
    expect(matched.stripped).toEqual([]);
  });

  it('keeps a headerless column under the name it is shown by', () => {
    const conv = convert([['S/N', ''], ['SN1', 'x']]);
    expect(conv.header).toEqual(['Serial Number', 'Column B']);
    expect(conv.names['Column B']).toBe('Column B');
  });

  it('gives every extra a name of its own, ignoring case', () => {
    const conv = convert(
      [['S/N', 'Owner', 'owner (CLIENT)', 'pod', 'Owner (client) (2)'], ['SN1', 'a', 'b', 'c', 'd']],
      { Owner: '', pod: '' });
    expect(conv.header).toEqual(
      ['Serial Number', 'Owner (client) (3)', 'owner (CLIENT)', 'pod (client)', 'Owner (client) (2)']);
    expect(conv.rows).toEqual([['SN1', 'a', 'b', 'c', 'd']]);
    expect(conv.names).toEqual({
      'Serial Number': 'S/N', 'Owner (client) (3)': 'Owner', 'owner (CLIENT)': 'owner (CLIENT)',
      'pod (client)': 'pod', 'Owner (client) (2)': 'Owner (client) (2)',
    });
  });

  it('loses no column when two are given one target: the first has it, the other is an extra', () => {
    const conv = convert([['S/N', 'Name', 'Alias'], ['SN1', 'a', 'b']], { Alias: 'Asset Name' });
    expect(conv.header).toEqual(['Serial Number', 'Asset Name', 'Alias']);
    expect(conv.rows).toEqual([['SN1', 'a', 'b']]);
  });

  it('keeps a blank row in place as an empty one', () => {
    const conv = convert([['S/N', 'IP'], ['', ''], ['SN1', ''], ['', ''], ['', '10.0.0.1'], ['SN2', '']]);
    expect(conv.rows).toEqual([[], ['SN1'], [], [''], ['SN2']]);
    expect(conv.blankRows).toBe(2);
  });
});

/** A client's sheet written with its merged cells, then read and converted
 *  with the suggestions: from a workbook, and from the CSV Excel would save. */
function fromFile(rows: string[][], merges: string[], as: 'xlsx' | 'csv', listRows?: ReadonlySet<number>) {
  const ws = XLSX.utils.aoa_to_sheet(rows.map((r) => r.map((v) => (v === '' ? null : v))));
  ws['!merges'] = merges.map((m) => XLSX.utils.decode_range(m));
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, 'S');
  const data = as === 'xlsx'
    ? XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer
    : new TextEncoder().encode(XLSX.utils.sheet_to_csv(ws)).buffer as ArrayBuffer;
  const [sheet] = readWorkbook(data);
  const headerIndex = detectHeaderRow(sheet.rows);
  const columns = sourceColumns(sheet, headerIndex, TEMPLATE, listRows);
  const mapping = suggestMapping(columns, TEMPLATE);
  const conv = convertRows(sheet, headerIndex, columns, mapping, TEMPLATE, listRows);
  return { sheet, columns, mapping, conv, flagged: columns.filter((c) => c.underSensitive).map((c) => c.header) };
}

describe('columns under a DATA, MGMT or IP title', () => {
  const PORTS = /eth7|gi0\/3|sw1|sw2/;

  it('reads the merged ranges of a workbook, and leaves the covered cells blank', () => {
    const { sheet } = fromFile([['S/N', 'DATA 1', '', 'Notes'], ['SN1', 'sw1', 'eth7', 'n']], ['B1:C1'], 'xlsx');
    expect(sheet.merges.map((m) => XLSX.utils.encode_range(m))).toEqual(['B1:C1']);
    expect(sheet.rows[0]).toEqual(['S/N', 'DATA 1', '', 'Notes']);
  });

  it.each(['xlsx', 'csv'] as const)('strips every column a DATA header is merged over (%s)', (as) => {
    const { conv, flagged } = fromFile([
      ['S/N', 'Notes', 'DATA 1', '', 'DATA 2', ''],
      ['SN1', 'n', 'sw1', 'eth7', 'sw2', 'gi0/3'],
    ], ['C1:D1', 'E1:F1'], as);
    expect(flagged).toEqual(['Column D', 'Column F']);
    expect(conv.stripped).toEqual(['DATA 1', 'Column D', 'DATA 2', 'Column F']);
    expect(conv.header).toEqual(['Serial Number', 'Notes']);
    expect(JSON.stringify([conv, written(conv)])).not.toMatch(PORTS);
  });

  const GROUPS = [
    ['', '', 'DATA', '', 'MGMT', ''],
    ['S/N', 'Host', 'Switch', 'Port', 'Switch', 'Port'],
    ['SN1', 'web-01', 'sw1', 'eth7', 'sw2', 'gi0/3'],
  ];
  it.each(['xlsx', 'csv'] as const)('strips every column in a DATA or MGMT group (%s)', (as) => {
    const { conv, flagged } = fromFile(GROUPS, ['C1:D1', 'E1:F1'], as);
    expect(flagged).toEqual(['Switch', 'Port', 'Switch (2)', 'Port (2)']);
    expect(conv.stripped).toEqual(flagged);
    expect(conv.rows).toEqual([['SN1', 'web-01']]);
    expect(JSON.stringify([conv, written(conv)])).not.toMatch(PORTS);
  });

  it('saves one that a person matched', () => {
    const { sheet, columns } = fromFile(GROUPS, ['C1:D1', 'E1:F1'], 'xlsx');
    const conv = convertRows(sheet, 1, columns, { 0: 'Serial Number', 3: 'Data 1' }, TEMPLATE);
    expect(conv.header).toEqual(['Serial Number', 'Data 1', 'Host']);
    expect(conv.rows).toEqual([['SN1', 'eth7', 'web-01']]);
  });

  it('ends a merged group where its cell ends', () => {
    const rows = GROUPS.map((r, i) => [...r, ['', 'Notes', 'fragile'][i]]);
    expect(fromFile(rows, ['C1:D1', 'E1:F1'], 'xlsx').conv.kept).toEqual(['Notes']);
    // typed over its first column only, or read from a CSV, nothing says where it ends
    expect(fromFile(rows, [], 'xlsx').conv.stripped).toContain('Notes');
  });

  it('counts a header merged down from the row above', () => {
    const { conv } = fromFile([
      ['', '', 'MGMT', 'Current', ''],
      ['S/N', 'Host', '', 'Rack', 'RU'],
      ['SN1', 'web-01', 'sw1', 'R1', '4'],
    ], ['C1:C2', 'D1:E1'], 'xlsx');
    expect(conv.stripped).toEqual(['Column C']);
    expect(conv.header).toEqual(['Serial Number', 'Asset Name', 'Source Rack', 'Source RU']);
  });

  it.each([['merged', ['A1:D1']], ['not merged', []]])('ignores a title row (%s)', (_, merges) => {
    const { conv, flagged } = fromFile([
      ['IP Migration 2026', '', '', ''],
      ['Hostname', 'S/N', 'To Rack', 'Notes'],
      ['web-01', 'SN1', 'R1', 'n'],
    ], merges, 'xlsx');
    expect(flagged).toEqual([]);
    expect(conv.header).toEqual(['Serial Number', 'Asset Name', 'Destination Rack', 'Notes']);
  });

  it('finds the title in the first used column, wherever the table starts', () => {
    expect(fromFile([
      ['', 'IP Migration 2026', '', ''],
      ['', 'Hostname', 'S/N', 'Notes'],
      ['', 'web-01', 'SN1', 'n'],
    ], ['B1:D1'], 'xlsx').flagged).toEqual([]);
  });

  it.each([['merged', ['A1:B1']], ['not merged', []]])(
    'does not take a lone group title over the leftmost columns for the sheet title (%s)', (_, merges) => {
      for (const title of ['MGMT', 'MGMT side A']) {
        const { conv, flagged } = fromFile([
          [title, '', '', ''],
          ['Switch', 'Port', 'Serial Number', 'Asset Name'],
          ['sw1', 'gi0/3', 'SN1', 'web-01'],
        ], merges, 'xlsx');
        expect(flagged).toEqual(['Switch', 'Port']);
        expect(conv.stripped).toEqual(['Switch', 'Port']);
        expect(conv.rows).toEqual([['SN1', 'web-01']]);
        expect(JSON.stringify([conv, written(conv)])).not.toMatch(PORTS);
      }
    });

  it('takes any title merged over the whole table for the sheet title', () => {
    const table = [['Hostname', 'S/N', 'Notes'], ['web-01', 'SN1', 'n']];
    expect(fromFile([['DATA', '', ''], ...table], ['A1:C1'], 'xlsx').flagged).toEqual([]);
    expect(fromFile([['DATA', '', ''], ...table], ['A1:F1'], 'xlsx').flagged).toEqual([]);
    // merged over a part of it, it is a group's, whatever it says
    expect(fromFile([['IP Migration 2026', '', ''], ...table], ['A1:B1'], 'xlsx').flagged).toEqual(['Hostname', 'S/N']);
  });

  it('measures the table without the second one below it', () => {
    expect(fromFile([
      ['', 'IP Migration 2026', '', ''],
      ['', 'Hostname', 'S/N', 'Notes'],
      ['', 'web-01', 'SN1', 'n'],
      ['Host', 'S/N', 'DATA 1', ''],
      ['web-01', 'SN1', 'sw1', ''],
    ], [], 'xlsx').flagged).toEqual([]);
  });

  it.each([['merged', ['A1:C1']], ['not merged', []]])('keeps a column of ours under one matched (%s)', (_, merges) => {
    const { conv, mapping } = fromFile([
      ['MGMT', '', '', 'Current', ''],
      ['Serial Number', 'Switch', 'Port', 'Rack', 'RU'],
      ['SN1', 'sw1', 'gi0/3', 'R1', '4'],
    ], merges, 'xlsx');
    expect(mapping).toEqual({ 0: 'Serial Number', 3: 'Source Rack', 4: 'Source RU' });
    expect(conv.stripped).toEqual(['Switch', 'Port']);
  });

  it.each(['xlsx', 'csv'] as const)('counts a typed DATA or MGMT title above a blank row too (%s)', (as) => {
    const [groups, ...table] = GROUPS;
    const { conv } = fromFile([groups, ['', '', '', '', '', ''], ...table], [], as);
    expect(conv.stripped).toEqual(['Switch', 'Port', 'Switch (2)', 'Port (2)']);
    expect(JSON.stringify([conv, written(conv)])).not.toMatch(PORTS);
    // and with the group alone in its row, over the leftmost columns
    const alone = fromFile([['MGMT', ''], ['', ''], ['Switch', 'Port'], ['sw1', 'gi0/3']], [], as);
    expect(alone.conv.stripped).toEqual(['Switch', 'Port']);
  });

  it('counts a typed title with other words only in the rows that touch the header', () => {
    const info = [['Client', 'Acme', '', ''], ['Project', 'Data Migration 2026', '', '']];
    const table = [['Hostname', 'S/N', 'Future Rack', 'Notes'], ['web-01', 'SN1', 'R1', 'n']];
    const apart = fromFile([...info, ['', '', '', ''], ...table], [], 'xlsx');
    expect(apart.flagged).toEqual([]);
    expect(apart.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 2: 'Destination Rack' });
    // with no blank row between, it can't be told from a group title
    expect(fromFile([...info, ...table], [], 'xlsx').flagged).toEqual(['S/N', 'Future Rack', 'Notes']);
  });

  it('counts a merged title in any row above the header', () => {
    const [groups, ...table] = GROUPS;
    const { conv } = fromFile([groups, ['', '', '', '', '', ''], ...table], ['C1:D1', 'E1:F1'], 'xlsx');
    expect(conv.stripped).toEqual(['Switch', 'Port', 'Switch (2)', 'Port (2)']);
  });

  it('lets any other group row change nothing', () => {
    const table = [['S/N', 'Rack', 'RU', 'Rack', 'RU'], ['SN1', 'R1', '4', 'R2', '8']];
    const { conv, flagged } = fromFile([['', 'Current', '', 'Future', ''], ...table], ['B1:C1', 'D1:E1'], 'xlsx');
    expect(flagged).toEqual([]);
    expect(conv).toEqual(fromFile(table, [], 'xlsx').conv);
  });
});

describe('a second table below the first', () => {
  const FIRST = [['S/N', 'Hostname', 'Future Rack', 'Zone'], ['SN1', 'web-01', 'R9', 'z1'], ['', '', '', '']];

  it('ends the table there, and nothing from it is in the file', () => {
    const { conv, columns } = fromFile([
      ...FIRST, ['Host', 'S/N', 'IDRAC IP', 'DATA 1'], ['web-01', 'SN1', '10.0.0.1', 'sw1:eth7'],
      ['web-02', 'SN2', '10.0.0.2', 'sw1:eth8'],
    ], [], 'xlsx');
    expect(conv.secondTableRow).toBe(4);
    expect(conv.rows).toEqual([['SN1', 'web-01', 'R9', 'z1'], []]);
    expect(columns.map((c) => c.samples)).toEqual([['SN1'], ['web-01'], ['R9'], ['z1']]);
    expect(columns.some((c) => c.ipValues)).toBe(false);
    expect(JSON.stringify([columns, conv, written(conv)])).not.toMatch(/10\.0|sw1|IDRAC|DATA/);
  });

  it('gives its row number in the sheet as the client sent it', () => {
    const rows = [['Acme list', '', '', ''], ...FIRST, ['Hostname', 'iDRAC', '', ''], ['web-01', '10.0.0.1', '', '']];
    expect(convert(rows, {}, 1).secondTableRow).toBe(5);
  });

  it.each<[string, string[][]]>([
    ['one address column', [['Host', 'S/N', 'IDRAC IP', ''], ['web-01', 'SN1', '10.0.0.1', '']]],
    ['a host and its iDRAC', [['Hostname', 'iDRAC', '', ''], ['web-01', '10.0.0.1', '', '']]],
    ['one port column', [['Host', 'S/N', 'DATA 1', 'Notes'], ['web-01', 'SN1', 'sw1:1', 'x']]],
    ['one label and a port column', [['Device Name', 'Vlan', 'MGMT Port', ''], ['web-01', '7', 'gi0/3', '']]],
    ['no label, but addresses', [['Box', 'OOB IP', '', ''], ['web-01', 'N/A', '', ''], ['web-02', '10.0.0.2', '', '']]],
    ['our own headers', [['Serial Number', 'Owner', '', ''], ['SN1', 'ann', '', '']]],
    ['a host and two port columns', [['Host', 'DATA 1', 'MGMT 1', ''], ['web-01', 'sw1:1', 'sw2:1', '']]],
    ['a host and one port column', [['Host', 'Zone', 'DATA 1', ''], ['web-01', 'z', 'sw1:1', '']]],
    ['labels that can be values', [['Server', 'OOB', 'Port', ''], ['web-01', '10.0.0.1', '7', '']]],
  ])('knows one with %s', (_, second) => {
    expect(convert([...FIRST, ...second]).secondTableRow).toBe(4);
  });

  it.each<[string, string[][]]>([
    ['Hostname, iDRAC', [['Hostname', 'iDRAC', '', ''], ['web-01', '10.0.0.1', '', '']]],
    ['Hostname, Switch, Port', [['Hostname', 'Switch', 'Port', ''], ['web-01', 'sw1', 'gi0/3', '']]],
    ['Hostname, Address', [['Hostname', 'Address', '', ''], ['web-01', '10.0.0.1', '', '']]],
    ['Host, S/N, DATA 1', [['Host', 'S/N', 'DATA 1', ''], ['web-01', 'SN1', 'sw1:1', '']]],
    ['Host, IDRAC IP', [['Host', 'IDRAC IP', '', ''], ['web-01', '10.0.0.1', '', '']]],
    ['Host, DATA 1', [['Host', 'DATA 1', '', ''], ['web-01', 'sw1:1', '', '']]],
    ['Name, Zone, DATA 1', [['Name', 'Zone', 'DATA 1', ''], ['web-01', 'z', 'sw1:1', '']]],
    ['Host, Switch, Port', [['Host', 'Switch', 'Port', ''], ['web-01', 'sw1', 'gi0/3', '']]],
  ])('knows one with no blank row above it: %s', (_, second) => {
    expect(convert([...FIRST.slice(0, 2), ...second]).secondTableRow).toBe(3);
  });

  it.each<[string, string[][], string[][]]>([
    ['DATA and MGMT over switches and ports', FIRST, [['', 'DATA', '', 'MGMT', ''],
      ['Hostname', 'Switch', 'Port', 'Switch', 'Port'], ['web-01', 'sw1', 'gi0/3', 'sw2', 'gi0/4']]],
    ['DATA over labels that can be values', FIRST, [['', '', 'DATA', ''],
      ['Host', 'Rack', 'Switch', 'Port'], ['web-01', 'R1', 'sw1', 'gi0/3']]],
    ['DATA over labels and another column', FIRST, [['', '', 'DATA', ''],
      ['Host', 'Zone', 'Switch', 'Port'], ['web-01', 'z', 'sw1', 'gi0/3']]],
    ['ports under a column of addresses', [['S/N', 'OOB'], ['SN1', '10.0.0.1'], ['', '']],
      [['Hostname', 'DATA 1'], ['web-01', 'sw1'], ['web-02', 'sw2']]],
    ['a host and its IP', FIRST, [['Host', 'Host IP'], ['web-01', '10.0.0.1']]],
    ['a server and its IP', FIRST, [['Host', 'Server IP'], ['web-01', '10.0.0.1']]],
    ['an old and a new IP', FIRST, [['Server', 'Old IP', 'New IP'], ['web-01', '10.0.0.1', '10.0.0.2']]],
    ['an IP and its gateway', FIRST, [['Host', 'Primary IP', 'Gateway'], ['web-01', '10.0.0.1', '10.0.0.254']]],
    ['an IP with a note in its name', FIRST, [['Host', 'Mgmt IP (new)'], ['web-01', '10.0.0.1']]],
    ['numbered switches and ports', FIRST, [['Hostname', 'Switch 1', 'Port 1', 'Switch 2'], ['web-01', 'sw1', 'gi0/3', 'sw2']]],
    ['a hostname and a switch port', FIRST, [['Hostname', 'Switch Port'], ['web-01', 'sw1:1']]],
    ['a host name over addresses', FIRST, [['Host Name', 'OOB'], ['web-01', '10.0.0.1']]],
    ...[...SERIAL_OR_RU, ...NUMBERED].map(([name, second]): [string, string[][], string[][]] => [name, FIRST, second]),
    ...[['iLO', '10.0.0.9'], ['MGMT', 'sw9:1']].flatMap(([header, value]) => HOST_AND_IP.map(
      ([name, second]): [string, string[][], string[][]] => [`${name} under ${header}`,
        [['Hostname', header, 'S/N', 'Notes'], ['web-01', value, 'SN1', 'n'], ['', '', '', '']], second])),
    ['more rows than the first, whose own column of addresses stays out',
      [['Hostname', 'iLO', 'S/N', 'OOB'], ['web-01', '10.0.0.9', 'SN1', '10.0.1.9'], ['', '', '', '']],
      [['Host', 'Host IP', 'Zone', 'Description'], ...[1, 2, 3].map((n) => [`web-0${n}`, `10.0.0.${n}`, 'z', 'text'])]],
    ['addresses under racks that look like them', [['S/N', 'Zone', 'Future Rack'], ['SN1', 'z', '14.2.3.10'], ['', '', '']],
      [['Hostname', 'Zone', 'iDRAC'], ['web-01', 'z', '10.0.0.1']]],
  ])('leaves out one with %s, its group titles too', (_, first, second) => {
    for (const main of [first, first.slice(0, 2)]) {
      const { conv } = fromFile([...main, ...second], [], 'xlsx');
      expect(conv.secondTableRow).toBe(main.length + 1);
      expect(conv.rows).toHaveLength(main.length - 1);
      expect(JSON.stringify([conv.rows, written(conv)])).not.toMatch(/10\.0|sw\d|gi0|DATA|MGMT/);
    }
  });

  it('ends at the row below group titles that were taken for the header', () => {
    const conv = convert([['DATA', 'MGMT', ''], ['Switch', 'Port', 'Switch'], ['sw1', 'gi0/3', 'sw2']]);
    expect(conv.secondTableRow).toBe(2);
    expect(conv.rows).toEqual([]);
  });

  it.each<[string, string[][]]>([
    ['our template with management switch names', [['Serial Number', 'Asset Name', 'Mgmt 1', 'Mgmt 2'],
      ['SN1', 'web-01', 'mgmt-sw1:1', 'mgmt-sw2:1']]],
    ['data and management switch names', [['Hostname', 'S/N', 'DATA 1', 'DATA 2', 'MGMT'],
      ['web-01', 'SN1', 'data-sw1:1', 'data-sw2:1', 'mgmt-sw1:1']]],
    ['eight cable columns', [
      ['Hostname', 'S/N', 'Make', 'Model', 'Rack', 'RU', 'Future Rack', 'Future RU',
        'DATA 1', 'DATA 2', 'DATA 3', 'DATA 4', 'DATA 5', 'DATA 6', 'MGMT 1', 'MGMT 2'],
      ['web-01', 'SN1', 'Dell', 'R740', 'R1', '4', 'R9', '8', 'DATA-SW01 p1', 'DATA-SW02 p1', 'DATA-SW03 p1',
        'DATA-SW04 p1', 'DATA-SW05 p1', 'DATA-SW06 p1', 'MGMT-SW01 p1', 'MGMT-SW02 p1']]],
    ['iLO names', [['Hostname', 'S/N', 'iLO Name', 'MGMT'], ['web-01', 'SN1', 'web-01-ilo', 'mgmt-sw1:1']]],
    ['Management as an owner', [['S/N', 'Name', 'Owner'], ['SN1', 'web-01', 'Management']]],
    ['data hosts of a data team', [['Name', 'Owner', 'S/N'], ['data-lake-01', 'Data Platform', 'SN1']]],
    ['a lone label', [['S/N', 'Name'], ['Rack', ''], ['SN1', 'web-01']]],
    ['Rack as a form factor', [['Hostname', 'S/N', 'Form Factor', 'MGMT'], ['web-01', 'SN1', 'Rack', 'mgmt-sw1:1']]],
    ['Host as a type', [['Name', 'S/N', 'Type', 'DATA 1'], ['esx-01', 'SN1', 'Host', 'data-sw1:1']]],
    ['both of them', [['Name', 'S/N', 'Type', 'Form Factor'], ['esx-01', 'SN1', 'Host', 'Rack']]],
    ['an iLO column of names and addresses', [['Hostname', 'S/N', 'iLO'],
      ['web-01', 'SN1', 'web-01-ilo'], ['web-02', 'SN2', '10.0.0.2']]],
    ['the same with a run-together header', [['Hostname', 'S/N', 'HostIP'],
      ['web-01', 'SN1', 'web-01-ilo'], ['web-02', 'SN2', '10.0.0.2']]],
    ['a column of addresses with a name in it', [['Hostname', 'S/N', 'Console'],
      ['web-01', 'SN1', '10.0.0.1'], ['web-02', 'SN2', 'web-02-ilo'], ['web-03', 'SN3', '10.0.0.3']]],
    ['a column of addresses that starts with a name', [['Hostname', 'S/N', 'Console'],
      ['web-01', 'SN1', 'web-01-ilo'], ['web-02', 'SN2', '10.0.0.2'], ['web-03', 'SN3', '10.0.0.3']]],
    ['Rack as the form factor of a management host', [['Hostname', 'S/N', 'Form Factor'], ['mgmt-01', 'SN1', 'Rack']]],
    ['Rack beside a data team', [['Name', 'Form Factor', 'Owner'], ['web-01', 'Rack', 'Data Platform']]],
    ['Rack beside a note about an IP', [['Name', 'Form Factor', 'Notes'], ['web-01', 'Rack', 'needs new IP']]],
    ['Host beside Management', [['Name', 'Type', 'Role'], ['esx-01', 'Host', 'Management']]],
    ['a note about an IP over an address', [['Name', 'S/N', 'Notes'],
      ['web-01', 'SN1', 'Change IP after move'], ['web-02', 'SN2', 'was 10.1.2.3']]],
    ['a serial console', [['Hostname', 'S/N', 'Console', 'MGMT'], ['web-01', 'SN1', 'Serial', 'mgmt-sw1:2']]],
    ['RU as a country', [['Name', 'S/N', 'Country', 'Form Factor'], ['web-01', 'SN1', 'RU', 'Rack']]],
    ['iLO links with the address in them', [['Hostname', 'S/N', 'Type', 'iLO'],
      ['web-01', 'SN1', 'Server', 'http://10.0.0.1/ilo'], ['web-02', 'SN2', 'Server', 'http://10.0.0.2/ilo']]],
    ['addresses with the word IP', [['Hostname', 'Type', 'iLO'],
      ['', 'Server', 'IP 10.0.0.1'], ['web-02', 'Server', 'IP 10.0.0.2'], ['Name', '', 'IP 10.0.0.3']]],
    ['switches in a headerless column beside DATA', [['Hostname', 'Type', 'DATA 1', ''], ['web-01', 'Rack', 'eth1', 'data-sw1']]],
  ])('does not take a row of values for one: %s', (_, rows) => {
    const conv = convert(rows);
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toHaveLength(rows.length - 1);
    expect(conv.blankRows).toBe(0);
  });

  it.each(['No iLO', 'No IP', 'IP TBD', 'needs IP', 'iDRAC9', 'https://web-06-ilo.acme.com'])(
    'does not take a row for one by a note in its column of addresses: %s', (note) => {
      for (const header of ['iLO', 'IDRAC IP', 'MGMT', 'OOB', 'Console']) {
        for (const [type, form] of [['Server', '1U'], ['VM', 'Rack']]) {
          const assets = Array.from({ length: 12 }, (_, i) => i + 1);
          const { conv } = fromFile([['Hostname', 'S/N', 'Type', 'Form Factor', header],
            ...assets.map((n) => [`web-${n}`, `SN${n}`, type, form, n === 6 ? note : `10.0.0.${n}`])], [], 'xlsx');
          expect(conv.secondTableRow).toBeNull();
          expect(written(conv)[0].rows).toEqual([['Serial Number', 'Asset Name', 'Type', 'Form Factor'],
            ...assets.map((n) => [`SN${n}`, `web-${n}`, type, form])]);
        }
      }
    });

  it('still ends an iLO column at a heading that says only IP', () => {
    const conv = convert([['S/N', 'Hostname', 'iLO'], ['SN1', 'web-01', '10.0.0.1'],
      ['Host', 'Zone', 'IDRAC IP'], ['web-01', 'z', '10.0.0.1']]);
    expect(conv.secondTableRow).toBe(3);
  });

  it('does not take switch names under a group title for one', () => {
    const { conv } = fromFile([
      ['', '', '', 'DATA', ''], ['Hostname', 'S/N', 'Form Factor', 'A', 'B'],
      ['web-01', 'SN1', 'Rack', 'data-sw1:1', 'data-sw2:1'],
    ], ['D1:E1'], 'xlsx');
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toEqual([['SN1', 'web-01', 'Rack']]);
  });

  it('does not take the first row after a blank one for one', () => {
    const conv = convert([
      ['Hostname', 'S/N', 'Rack', 'DATA 1', 'MGMT', 'iLO'],
      ['web-01', 'SN1', 'R1', 'data-sw1:1', 'mgmt-sw1:1', 'web-01-ilo'], ['', '', '', '', '', ''],
      ['web-02', 'SN2', 'R2', 'data-sw1:2', 'mgmt-sw1:2', 'web-02-ilo'], ['', '', '', '', '', ''],
      ['web-03', 'SN3', 'R3', 'data-sw1:3', 'mgmt-sw1:3', '10.0.0.3'],
    ]);
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toHaveLength(5);
    expect(conv.blankRows).toBe(2);
  });

  it('does not take the first row of a rack for one by words that head columns too', () => {
    const conv = convert([['Name', 'S/N', 'Type', 'Form Factor', 'Role'],
      ['db-01', 'SN1', 'Server', 'Rack', 'Management'], ['', '', '', '', ''], ['db-02', 'SN2', 'Server', 'Rack', 'Management'],
      ['db-03', 'SN3', 'Server', 'Rack', 'Management'], ['', '', '', '', ''], ['esx-04', 'SN4', 'Host', 'Rack', 'Management']]);
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows.map((r) => r[0])).toEqual(['SN1', undefined, 'SN2', 'SN3', undefined, 'SN4']);
  });

  it('does not take the header repeated for a blank row above values', () => {
    const header = ['Name', 'S/N', 'Type', 'Form Factor'];
    const conv = convert([header, ['esx-01', 'SN1', 'Host', 'Rack'], header, ['esx-02', 'SN2', 'Host', 'Rack']]);
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toHaveLength(3);
  });

  it('ends at the second line of a header whose first line was taken for all of it', () => {
    const { conv } = fromFile([
      ['Hostname', 'S/N', 'Current', '', 'Future', ''], ['', '', 'Rack', 'RU', 'Rack', 'RU'],
      ['web-01', 'SN1', 'R1', '4', 'R2', '8'],
    ], ['A1:A2', 'B1:B2', 'C1:D1', 'E1:F1'], 'xlsx');
    expect(conv.secondTableRow).toBe(2);
    expect(conv.rows).toEqual([]);
  });

  const TITLES: [string, string[], string[], string[]][] = [
    ['DATA and MGMT', ['', '', 'DATA', '', 'MGMT', ''], ['S/N', 'Host', 'Switch', 'Port', 'Switch', 'Port'],
      ['web', 'sw1', 'gi0/3', 'sw2', 'gi0/4']],
    ['one DATA', ['', '', 'DATA', ''], ['S/N', 'Host', 'Switch', 'Port'], ['web', 'sw1', 'gi0/3']],
    ['Current, Future, DATA and MGMT', ['', 'Current', '', 'Future', '', 'DATA', '', 'MGMT', ''],
      ['S/N', 'Rack', 'RU', 'Rack', 'RU', 'Switch', 'Port', 'Switch', 'Port'],
      ['R1', '4', 'R2', '8', 'sw1', 'gi0/3', 'sw2', 'gi0/4']],
  ];

  it.each(TITLES)('reads on past its titles repeated with the header: %s', (_, titles, header, values) => {
    for (const gap of [[], [header.map(() => '')]]) {
      const again = [titles.map((v) => v.toLowerCase()), header];
      const { conv } = fromFile([titles, header, ['SN1', ...values], ['SN2', ...values],
        ...gap, ...again, ['SN3', ...values], ['SN4', ...values]], [], 'xlsx');
      expect(conv.secondTableRow).toBeNull();
      expect(conv.rows.map((r) => r[0])).toEqual(['SN1', 'SN2', ...gap.map(() => undefined), undefined, undefined, 'SN3', 'SN4']);
      expect(conv.blankRows).toBe(2 + gap.length);
      expect(JSON.stringify(written(conv))).not.toMatch(/sw\d|gi0|DATA|MGMT/i);
    }
  });

  it('ends at the same titles over another header', () => {
    const [, titles, header, values] = TITLES[0];
    const { conv } = fromFile([titles, header, ['SN1', ...values], titles,
      ['Host', 'Zone', 'Switch', 'Port', 'Switch', 'Port'], ['web-02', ...values]], [], 'xlsx');
    expect(conv.secondTableRow).toBe(4);
    expect(conv.rows).toHaveLength(1);
  });

  it('reads on past the same header repeated, with every row at its own number', () => {
    const { conv, columns } = fromFile([
      ['S/N', 'Hostname', 'IDRAC IP', 'Notes'], ['SN1', 'web-01', '10.0.0.1', 'a'],
      ['s/n', 'HOSTNAME', 'IDRAC IP', ''], ['SN2', 'web-02', '10.0.0.2', 'b'],
    ], [], 'xlsx');
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toEqual([['SN1', 'web-01', 'a'], [], ['SN2', 'web-02', 'b']]);
    expect(conv.blankRows).toBe(1);
    expect(columns[0].samples).toEqual(['SN1', 'SN2']);
    expect(written(conv)[0].rows[3]).toEqual(['SN2', 'web-02', 'b']);
  });
});

describe('rows a person says are in the list', () => {
  const LIST = [['Hostname', 'S/N', 'Type', 'Contact', 'MGMT'],
    ['db-01', 'SN1', 'Server', 'JH', 'sw1:1'], ['', '', '', '', ''],
    ['db-02', 'SN2', 'Server', 'SN', 'sw1:2'], ['db-03', 'SN3', 'Server', 'JH', 'sw1:3']];
  const SECOND = [['Hostname', 'iDRAC', '', '', ''], ['web-01', '10.0.0.1', '', '', '']];
  const read = (rows: string[][], ...listRows: number[]) => fromFile(rows, [], 'xlsx', new Set(listRows));

  it('reads on past one that looks like a header, with its own values', () => {
    expect(read(LIST).conv).toMatchObject({ secondTableRow: 4, secondTableHeader: 4 });
    const { conv, columns } = read(LIST, 4);
    expect(conv.secondTableRow).toBeNull();
    expect(conv.rows).toEqual([['SN1', 'db-01', 'Server', 'JH'], [],
      ['SN2', 'db-02', 'Server', 'SN'], ['SN3', 'db-03', 'Server', 'JH']]);
    expect(conv.blankRows).toBe(1);
    expect(columns[0].samples).toEqual(['db-01', 'db-02', 'db-03']);
    expect(written(conv)[0].rows[3]).toEqual(['SN2', 'db-02', 'Server', 'SN']);
    expect(JSON.stringify(written(conv))).not.toMatch(/sw1|MGMT/);
  });

  it('ends at the next one that looks like a header, until that is confirmed too', () => {
    const rows = [...LIST, ...SECOND];
    expect(read(rows).conv.secondTableRow).toBe(4);
    const { conv, columns } = read(rows, 4);
    expect(conv.secondTableRow).toBe(6);
    expect(conv.rows).toHaveLength(4);
    expect(JSON.stringify([columns, conv])).not.toMatch(/iDRAC|10\.0/);
    expect(read(rows, 4, 6).conv.secondTableRow).toBeNull();
    expect(read(rows, 4, 6).conv.rows).toHaveLength(6);
  });

  it.each<[string, string[]]>([['two titles', ['', '', 'DATA', 'MGMT', '']], ['one title', ['', '', 'DATA', '', '']]])(
    'reads on past %s and the header right under them, by the row number of the titles', (_, titles) => {
      const rows = [...LIST.slice(0, 2), titles, ['Host', 'Zone', 'Switch', 'Port', ''], ['db-02', 'SN2', 'VM', '1U', '']];
      expect(read(rows).conv).toMatchObject({ secondTableRow: 3, secondTableHeader: 4 });
      const { conv } = read(rows, 3);
      expect(conv).toMatchObject({ secondTableRow: null, secondTableHeader: null });
      expect(conv.rows).toEqual([['SN1', 'db-01', 'Server', 'JH'], ['', '', titles[2], titles[3]],
        ['Zone', 'Host', 'Switch', 'Port'], ['SN2', 'db-02', 'VM', '1U']]);
      expect(read([...rows, ...SECOND], 3).conv.secondTableRow).toBe(6);
    });

  it('gives the titles as the header row when no header is right under them', () => {
    const titles = ['', '', 'DATA', 'MGMT', ''];
    for (const under of [['', '', '', '', ''], ['db-02', 'SN2', 'VM', '1U', '']]) {
      expect(read([...LIST.slice(0, 2), titles, under, LIST[4]]).conv).toMatchObject({ secondTableRow: 3, secondTableHeader: 3 });
    }
  });

  it('changes nothing by a row that was not reported', () => {
    expect(read([...LIST, ...SECOND], 2, 3, 5, 6).conv).toEqual(read([...LIST, ...SECOND]).conv);
  });
});

describe('convertedWorkbook', () => {
  const rows = [
    ['Acme list'],
    ['Host', 'S/N', 'Make', 'Notes'],
    ['web-01', 'SN1', '', 'n1'],
    ['', '', '', ''],
    ['web-02', '', '', 'n2'],
  ];
  const conv = convert(rows, {}, 1);
  const HEADER = ['Serial Number', 'Asset Name', 'Asset Make', 'Notes'];

  it('has one sheet, headed by the columns of the file', () => {
    const wb = convertedWorkbook(conv);
    expect(wb.SheetNames).toEqual([CONVERTED_SHEET]);
    HEADER.forEach((h, c) =>
      expect(wb.Sheets[CONVERTED_SHEET][XLSX.utils.encode_cell({ r: 0, c })]?.v).toBe(h));
  });

  it('writes no cell for a blank one, nor for a blank row', () => {
    const ws = convertedWorkbook(conv).Sheets[CONVERTED_SHEET];
    expect(Object.keys(ws).filter((k) => !k.startsWith('!')).sort())
      .toEqual(['A1', 'A2', 'B1', 'B2', 'B4', 'C1', 'D1', 'D2', 'D4']);
    expect(ws['!ref']).toBe('A1:D4');
  });

  it('reads back with every row at its own number', () => {
    const back = written(conv);
    expect(back.map((s) => s.name)).toEqual([CONVERTED_SHEET]);
    expect(back[0].rows).toEqual([
      HEADER, ['SN1', 'web-01', '', 'n1'], ['', '', '', ''], ['', 'web-02', '', 'n2']]);
  });
});

describe('convertedFilename', () => {
  it('swaps the extension', () => {
    expect(convertedFilename('Acme FT v3.xlsx')).toBe('Acme FT v3-converted.xlsx');
    expect(convertedFilename('list.csv')).toBe('list-converted.xlsx');
    expect(convertedFilename('noext')).toBe('noext-converted.xlsx');
  });
});

describe('the DATA, MGMT or IP headings of a second table', () => {
  const FIRST = [['Hostname', 'S/N', 'DATA 1', 'Notes'], ['web-01', 'SN1', 'gi1', 'n1'], ['web-02', 'SN2', 'gi2', 'No iLO']];
  /** Column letter → row number, for the table that starts below FIRST. */
  function headings(table: string[][], merges: string[] = [], as: 'xlsx' | 'csv' = 'xlsx') {
    const { sheet, conv } = fromFile([...FIRST, ...table], merges, as);
    const found = secondTableHeadings(sheet, 0, conv.secondTableRow!, conv.secondTableHeader!, TEMPLATE);
    return Object.fromEntries([...found].sort(([a], [b]) => a - b).map(([c, r]) => [XLSX.utils.encode_col(c), r]));
  }
  const asset = ['core-01', 'SN3', 'x', 'y', 'z', 'zz'];

  it.each<[string, string[][], string[], Record<string, number>]>([
    ['none, whatever the first table has', [['Device Name', 'Serial', 'Rack', 'Zone'], asset], [], {}],
    ['its header cells', [['Device Name', 'Serial', 'iDRAC IP', 'Zone', 'DATA 2'], asset.slice(0, 5)], [], { C: 4, E: 4 }],
    ['a header and the blank ones after it', [['Device Name', 'Serial', 'MGMT', '', 'Zone'], asset], [], { C: 4, D: 4 }],
    ['a merged title', [['', '', 'MGMT', '', ''], ['Device Name', 'Serial', 'Switch', 'Port', 'Zone'], asset], ['C4:D4'], { C: 4, D: 4 }],
    ['a typed title, up to the next one', [['', '', 'MGMT', '', 'DATA'], ['Device Name', 'Serial', 'Switch', 'Port', 'Port'], asset], [], { C: 4, D: 4, E: 4, F: 4 }],
    ['the header rather than the title over it', [['', '', 'MGMT', ''], ['Device Name', 'Serial', 'iLO IP', 'Port'], asset.slice(0, 4)], [], { C: 5, D: 4 }],
    ['no column that is ours by its own header', [['', '', 'MGMT', '', ''], ['Device Name', 'Serial', 'Switch', 'Port', 'Owner'], asset.slice(0, 5)], [], { C: 4, D: 4 }],
  ])('are found: %s', (_, table, merges, expected) => {
    expect(headings(table, merges)).toEqual(expected);
  });

  it('reach no further than that table does', () => {
    expect(headings([
      ['', '', 'MGMT', ''], ['Device Name', 'Serial', 'Switch', 'Port'], asset.slice(0, 4),
      ['Host name', 'Serial', 'Rack', 'Row', 'Zone', 'Hall'], asset,
    ])).toEqual({ C: 4, D: 4 });
  });

  it('are looked for above its header up to an asset, but not in the header of the list', () => {
    const table = [['Device Name', 'Serial', 'Rack', 'Zone'], asset.slice(0, 4)];
    expect(headings([['', '', 'MGMT', 'SOURCE'], [], ...table])).toEqual({ C: 4 });
    expect(headings([['', '', 'MGMT', ''], ['web-03', 'SN9', 'x', ''], ...table])).toEqual({});
    // with a serial it is an asset, unless it fills no more than half of the columns
    expect(headings([['web-03', 'SN9', 'MGMT', ''], ...table])).toEqual({});
    expect(headings([['DC1', '', 'MGMT', 'SITE2'], ...table])).toEqual({ C: 4 });
    expect(headings([['', 'DC1', 'MGMT', ''], ...table])).toEqual({ C: 4, D: 4 });
    // the list has DATA 1 over the third column, and no asset with a number
    const { sheet, conv } = fromFile([FIRST[0], ['alpha', 'N/A', 'x', 'y'], ...table], [], 'xlsx');
    expect(conv.secondTableRow).toBe(3);
    expect(secondTableHeadings(sheet, 0, 3, 3, TEMPLATE).size).toBe(0);
  });

  it('are told from an asset by any column that reads like serials', () => {
    const under = (header: string[], row: string[], template = TEMPLATE) => {
      const { sheet } = fromFile([header, ['web-01', 'P1', 'SN1', 'n1'], row,
        ['Device Name', 'Serial', 'Rack', 'Zone'], asset.slice(0, 4)], [], 'xlsx');
      return secondTableHeadings(sheet, 0, 4, 4, template).size;
    };
    expect(under(['Hostname', 'Parent S/N', 'Serial Number', 'Role'], ['web-02', '', 'SN2', 'MGMT'])).toBe(0);
    expect(under(['Hostname', 'Service Tag', 'Parent S/N', 'Role'], ['web-02', 'SN2', '', 'MGMT'])).toBe(0);
    const alias = TEMPLATE.map((t) => (t.field === 'serial_number' ? { ...t, aliases: ['asset code'] } : t));
    expect(under(['Hostname', 'Parent S/N', 'Asset Code', 'Role'], ['web-02', '', 'SN2', 'MGMT'], alias)).toBe(0);
  });

  it('are looked for no further up than an asset with a remark where the list has no heading', () => {
    const { sheet } = fromFile([['Hostname', 'S/N', 'Role'], ['web-01', '', 'MGMT'], ['web-02', 'SN2', 'App', 'spare'],
      ['Device Name', 'Serial', 'Rack', 'Zone'], asset.slice(0, 4)], [], 'xlsx');
    expect(secondTableHeadings(sheet, 0, 4, 4, TEMPLATE).size).toBe(0);
  });

  it('are looked for up to an asset in a list with no names or serials too', () => {
    const { sheet } = fromFile([['Make', 'Model', 'Role', 'Zone'], ['Dell', 'R740', 'MGMT', ''], ['Dell', 'R740', 'App', 'z2'],
      ['Device Name', 'Serial', 'Rack', 'Zone'], asset.slice(0, 4)], [], 'xlsx');
    expect(secondTableHeadings(sheet, 0, 4, 4, TEMPLATE).size).toBe(0);
  });

  it('are looked for past a row with nothing in the columns of names and serials, ours or like ours', () => {
    const alias = TEMPLATE.map((t) => (t.field === 'asset_name' ? { ...t, aliases: ['gear'] } : t));
    for (const [name, template] of [['Asset Name', TEMPLATE], ['Host', TEMPLATE], ['S/N', TEMPLATE], ['Gear', alias]] as const) {
      const { sheet } = fromFile([[name, 'Make', 'Role', 'Zone'], ['web-01', 'Dell', 'App', 'z1'], ['', '', 'DATA', ''],
        ['', 'SW1', 'SW2', 'SW3'], ['Device Name', 'Serial', 'Port 1', 'Port 2'], asset.slice(0, 4)], [], 'xlsx');
      expect([...secondTableHeadings(sheet, 0, 5, 5, template).keys()]).toEqual([2, 3]);
    }
  });

  it('are looked for past a row with a label up to a title that is surely one, and from there up to an asset', () => {
    const LIST = [['Hostname', 'S/N', 'Role', 'Zone', 'Room'], ['web-01', '', 'MGMT', 'z1', 'r1'], ['web-02', '', 'App', 'z2', 'r2']];
    const under = (list: string[][], ...above: string[][]) => {
      const rows = [...list, ...above, ['Switch', '', 'SW1', 'SW2', 'SW3'], ['Device Name', 'Serial', 'Rack', 'Port 1', 'Port 2'], asset.slice(0, 5)];
      return [...secondTableHeadings(fromFile(rows, [], 'xlsx').sheet, 0, rows.length - 1, rows.length - 1, TEMPLATE).keys()];
    };
    expect(under(LIST, ['', '', '', 'DATA', ''])).toEqual([3, 4]);
    // the title is over a column the list has no heading for, or has a label too
    expect(under([['Hostname', 'S/N', 'Role'], ...LIST.slice(1).map((r) => r.slice(0, 3))], ['SOURCE', '', '', 'DATA', ''])).toEqual([3, 4]);
    // an asset with a serial is between them, or the word can be the role of one with none
    expect(under(LIST, ['', '', '', 'DATA', ''], ['web-03', 'SN3', 'App', 'z3', 'r3'])).toEqual([]);
    expect(under(LIST)).toEqual([]);
    // a row with no name, no serial and no such word is no title for sure
    for (const gap of [[], ['', '', 'Spares', '', '']]) {
      expect(under([LIST[0], LIST[2], LIST[1], gap, ['web-03', '', 'App', 'z3', 'r3']])).toEqual([]);
    }
  });

  it('are not a line that names the whole table, as over a first one', () => {
    expect(headings([[], ['Management servers'], ['Device Name', 'Serial', 'Rack', 'Zone'], asset.slice(0, 4)])).toEqual({});
  });

  it('are the same from a CSV, which has no merged cells', () => {
    expect(headings([['', '', 'MGMT', ''], ['Device Name', 'Serial', 'Switch', 'Port'], asset.slice(0, 4)], ['C4:D4'], 'csv'))
      .toEqual({ C: 4, D: 4 });
  });
});

describe('the columns of addresses of a second table', () => {
  const FIRST = [['Hostname', 'S/N', 'Notes'], ...Array.from({ length: 40 }, (_, i) => [`web-${i}`, `SN${i}`, `n${i}`])];
  const SECOND = [['Device Name', 'Serial', 'Rack'], ['core-01', 'C1', '10.0.0.1'], ['core-02', 'C2', '10.0.0.2']];
  const MORE = Array.from({ length: 5 }, (_, i) => [`db-${i}`, `D${i}`, `x${i}`]);
  /** The letters of those of the table that starts below FIRST. */
  function found(...rows: string[][]) {
    const sheet = sheetOf([...FIRST, ...rows]);
    const { secondTableRow, secondTableHeader } = convertRows(sheet, 0, columnsOf(sheet.rows, 0), {}, TEMPLATE);
    return secondTableIpColumns(sheet, 0, secondTableHeader!, TEMPLATE, new Set([secondTableRow!]))
      .map((c) => XLSX.utils.encode_col(c));
  }

  it('are judged by its own values, under a title and a header too', () => {
    expect(found(...SECOND)).toEqual(['C']);
    expect(found([], ['', '', 'MGMT'], ...SECOND)).toEqual(['C']);
    expect(found(SECOND[0], ['core-01', 'C1', '10.0.0.1'], ['core-02', 'C2', 'N/A'])).toEqual(['C']);
    expect(found(SECOND[0], ['core-01', 'C1', '10.0.0.1'], ['core-02', 'C2', 'x'])).toEqual([]);
    expect(found(SECOND[0], ['core-01', 'C1', ''])).toEqual([]);
    expect(found(SECOND[0], ['core-01', 'C1', 'x', '10.0.0.1'])).toEqual(['D']);        // no heading at all
  });

  it('are judged up to the next header: of another table, or of the list or that table again', () => {
    for (const header of [['Host name', 'Serial', 'Rack'], FIRST[0], SECOND[0]]) {
      expect(found(...SECOND, header, ...MORE)).toEqual(['C']);
      expect(found(SECOND[0], ...MORE, header, ...SECOND.slice(1))).toEqual([]);
    }
  });
});
