// @vitest-environment jsdom
/**
 * useRawFtConvert — the state and logic behind every page that takes a raw
 * F-T: read the client's workbook, match its columns (the way the move's last
 * version was, when it remembers any), and build the cleaned file to download,
 * upload or hand to another page.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import * as XLSX from 'xlsx';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import type { FtMatches, MoveAssetTemplateColumn } from '../../../lib/api';
import { readWorkbook } from '../../../lib/ftConvert';

vi.mock('xlsx', async (orig) => ({ ...(await orig<typeof import('xlsx')>()), writeFile: vi.fn() }));

const { useRawFtConvert } = await import('./useRawFtConvert');

const HEADERS = ['Serial Number', 'Asset Name', 'Asset Make', 'Asset Model', 'RFID Tag',
  'Priority', 'Disposition', 'Owner', 'Source Pod', 'Source Rack', 'Source RU',
  'Source Position', 'Destination Pod', 'Destination Rack', 'Destination RU',
  'Destination Position', 'Data 1', 'Data 2', 'Data 3', 'Data 4', 'Data 5', 'Data 6',
  'Mgmt 1', 'Mgmt 2', 'Vendor Involvement'];
const TEMPLATE: MoveAssetTemplateColumn[] = HEADERS.map((header, i) => ({
  header, field: header.toLowerCase().replace(/ /g, '_'), aliases: [header.toLowerCase()],
  required: i === 0, accepts: 'x', example: '',
}));

beforeAll(() => {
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
});
afterEach(() => { vi.mocked(XLSX.writeFile).mockClear(); });

const MAIN = [
  ['Hostname', 'S/N', 'To Rack', 'Notes'],
  ['web-01', 'SN1', 'R1', 'keep'],
  ['', '', '', ''],
  ['web-02', 'SN2', 'R2', ''],
];

/** `merges` is for every sheet, as ranges: D4:E4. */
function workbookFile(sheets: Record<string, unknown[][]>, name = 'Acme FT.xlsx', merges: string[] = []): File {
  const wb = XLSX.utils.book_new();
  for (const [n, aoa] of Object.entries(sheets)) {
    const ws = XLSX.utils.aoa_to_sheet(aoa);
    ws['!merges'] = merges.map((m) => XLSX.utils.decode_range(m));
    XLSX.utils.book_append_sheet(wb, ws, n);
  }
  const buf = XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
  return new File([buf], name);
}

type Sheets = Record<string, unknown[][]>;

async function loaded(sheets: Sheets = { Sheet1: MAIN }, saved: FtMatches | null = null, merges: string[] = []) {
  const hook = renderHook(() => useRawFtConvert(TEMPLATE, saved));
  await act(async () => { await hook.result.current.onFile(workbookFile(sheets, undefined, merges)); });
  await waitFor(() => expect(hook.result.current.sheet).not.toBeNull());
  return hook;
}

type Convert = ReturnType<typeof useRawFtConvert>;

/** What upload() sends, with the rows of its one sheet as the importer reads them. */
async function uploaded(convert: Convert) {
  const { file, ft } = convert.upload()!;
  const read = readWorkbook(await file.arrayBuffer());
  expect(read).toHaveLength(1);
  return { file, ft: ft!, rows: read[0].rows };
}

/** The matches a move remembers after a person made these ones (their header → ours) for a file. */
async function savedFrom(sheets: Sheets, picks: Record<string, string> = {}): Promise<FtMatches> {
  const { result, unmount } = await loaded(sheets);
  for (const [theirs, ours] of Object.entries(picks)) {
    act(() => result.current.setTarget(result.current.columns.find((c) => c.header === theirs)!.index, ours));
  }
  const { matches } = result.current.upload()!.ft!;
  unmount();
  return matches!;
}

describe('useRawFtConvert', () => {
  it('starts empty', () => {
    const { result } = renderHook(() => useRawFtConvert(TEMPLATE));
    expect(result.current.file).toBeNull();
    expect(result.current.sheet).toBeNull();
    expect(result.current.conversion).toBeNull();
    expect(result.current.matched).toBe(0);
  });

  it('onFile loads the first data sheet with its header row and the suggestions', async () => {
    const { result } = await loaded({ Empty: [], Sheet1: MAIN });
    expect(result.current.sheetName).toBe('Sheet1');
    expect(result.current.sheets.map((s) => s.name)).toEqual(['Sheet1']);
    expect(result.current.headerRow).toBe(1);
    expect(result.current.headerText).toBe('1');
    expect(result.current.columns.map((c) => c.header)).toEqual(['Hostname', 'S/N', 'To Rack', 'Notes']);
    expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 2: 'Destination Rack' });
    expect(result.current.applied.mapping).toEqual(result.current.mapping);
    expect(result.current.matched).toBe(3);
    expect(result.current.serialMatched).toBe(true);
    expect(result.current.conversion?.rows.map((r) => r.length)).toEqual([4, 0, 4]);   // a blank row in place
    expect(result.current.busy).toBe(false);
    expect(result.current.error).toBe('');
  });

  it('skips a title row above the headers', async () => {
    const { result } = await loaded({ Sheet1: [['Acme move list'], ...MAIN] });
    expect(result.current.headerRow).toBe(2);
    act(() => result.current.changeHeaderRow('1'));
    expect(result.current.columns[0].header).toBe('Acme move list');
  });

  it('reports a file with no data', async () => {
    const hook = renderHook(() => useRawFtConvert(TEMPLATE));
    await act(async () => { await hook.result.current.onFile(workbookFile({ Sheet1: [] })); });
    expect(hook.result.current.error).toBe('That file has no data.');
    expect(hook.result.current.sheet).toBeNull();
  });

  it('setTarget, clearAll and useSuggestions edit the matches', async () => {
    const { result } = await loaded();
    act(() => result.current.setTarget(0, 'Owner'));
    expect(result.current.mapping[0]).toBe('Owner');
    expect(result.current.usedHeaders.has('Owner')).toBe(true);
    act(() => result.current.setTarget(0, ''));
    expect(result.current.mapping[0]).toBeUndefined();
    act(() => result.current.clearAll());
    expect(result.current.mapping).toEqual({});
    expect(result.current.matched).toBe(0);
    expect(result.current.serialMatched).toBe(false);
    expect(result.current.previewColumns).toEqual([]);
    act(() => result.current.useSuggestions());
    expect(result.current.mapping).toEqual(result.current.applied.mapping);
    expect(result.current.matched).toBe(3);
  });

  it('download writes the converted workbook with compression', async () => {
    const { result } = await loaded();
    act(() => result.current.download());
    expect(XLSX.writeFile).toHaveBeenCalledTimes(1);
    const [, filename, opts] = vi.mocked(XLSX.writeFile).mock.calls[0] as [XLSX.WorkBook, string, XLSX.WritingOptions];
    expect(filename).toBe('Acme FT-converted.xlsx');
    expect(opts).toEqual({ compression: true });
  });

  it('download does nothing before a file is read', () => {
    const { result } = renderHook(() => useRawFtConvert(TEMPLATE));
    act(() => result.current.download());
    expect(XLSX.writeFile).not.toHaveBeenCalled();
  });

  it('reset clears the file and everything read from it', async () => {
    const { result } = await loaded();
    act(() => result.current.reset());
    expect(result.current.file).toBeNull();
    expect(result.current.sheets).toEqual([]);
    expect(result.current.sheet).toBeNull();
    expect(result.current.mapping).toEqual({});
    expect(result.current.applied.mapping).toEqual({});
    expect(result.current.upload()).toBeNull();
    expect(result.current.conversion).toBeNull();
    expect(result.current.error).toBe('');
    expect(result.current.busy).toBe(false);
  });

  it('reset clears the file input value', async () => {
    const { result } = await loaded();
    const input = document.createElement('input');
    input.type = 'file';
    Object.defineProperty(input, 'value', { value: 'C:\\fakepath\\Acme FT.xlsx', writable: true, configurable: true });
    (result.current.inputRef as { current: HTMLInputElement | null }).current = input;
    act(() => result.current.reset());
    expect(input.value).toBe('');
  });
});

/** Our own template: every column, with these values in one row. */
const ours = (values: Record<string, string> = {}): string[][] => [
  HEADERS, HEADERS.map((h) => values[h] ?? (h === 'Serial Number' ? 'SN1' : '')),
];

/** A client's F-T with a column of each kind we never keep, each value its own. */
const SENSITIVE = [
  ['', '', '', '', 'MGMT', '', ''],
  ['Hostname', 'S/N', 'To Rack', 'Notes', 'Switch', 'DATA 1', 'iDRAC IP', 'Console'],
  ['web-01', 'SN1', 'R1', 'keep-1', 'sw-mgmt-1', 'gi1/0/1', '10.0.0.1', '10.9.0.1'],
  ['web-02', 'SN2', 'R2', 'keep-2', 'sw-mgmt-2', 'gi1/0/2', '10.0.0.2', '10.9.0.2'],
];
const NOT_SAVED = ['Switch', 'DATA 1', 'iDRAC IP', 'Console'];
const SECRETS = ['sw-mgmt-1', 'sw-mgmt-2', 'gi1/0/1', 'gi1/0/2', '10.0.0.1', '10.0.0.2', '10.9.0.1', '10.9.0.2'];

describe('upload', () => {
  it('is null with no file, while one is being read, and when it cannot be read', async () => {
    const { result } = await loaded();
    const slow = workbookFile({ Sheet1: MAIN });
    let fail!: () => void;
    Object.defineProperty(slow, 'arrayBuffer', { value: () => new Promise((_, reject) => { fail = () => reject(new Error('no')); }) });
    let reading!: Promise<void>;
    act(() => { reading = result.current.onFile(slow); });
    expect(result.current.busy).toBe(true);
    expect(result.current.upload()).toBeNull();
    await act(async () => { fail(); await reading; });
    expect(result.current.error).toBe('That file could not be read.');
    expect(result.current.upload()).toBeNull();
    expect(renderHook(() => useRawFtConvert(TEMPLATE)).result.current.upload()).toBeNull();
  });

  it('sends a raw F-T cleaned, named as the client named it, with its matches', async () => {
    const { result } = await loaded({ Sheet1: [['Acme move list'], ...MAIN] });
    expect(result.current.ready).toBeNull();
    const { file, ft, rows } = await uploaded(result.current);
    expect(file.name).toBe('Acme FT.xlsx');
    expect(file.type).toBe('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
    expect(rows).toEqual([
      ['Serial Number', 'Asset Name', 'Destination Rack', 'Notes'],
      ['SN1', 'web-01', 'R1', 'keep'],
      ['', '', '', ''],
      ['SN2', 'web-02', 'R2', ''],
    ]);
    expect(ft).toEqual({
      header_row: 2,
      names: { 'Serial Number': 'S/N', 'Asset Name': 'Hostname', 'Destination Rack': 'To Rack', Notes: 'Notes' },
      matches: {
        columns: {
          hostname: { header: 'Hostname', target: 'asset_name' },
          's/n': { header: 'S/N', target: 'serial_number' },
          'to rack': { header: 'To Rack', target: 'destination_rack' },
          notes: { header: 'Notes', target: null },
        },
        last_targets: ['serial_number', 'asset_name', 'destination_rack'],
        sheet: 'Sheet1',
        header_row: 2,
      },
    });
  });

  it.each(['Acme FT.xls', 'Acme FT.csv', 'Acme FT'])('names the upload of %s Acme FT.xlsx', async (name) => {
    const hook = renderHook(() => useRawFtConvert(TEMPLATE));
    await act(async () => { await hook.result.current.onFile(workbookFile({ Sheet1: MAIN }, name)); });
    expect(hook.result.current.upload()!.file.name).toBe('Acme FT.xlsx');
  });

  it("sends a file in our template rebuilt, without the client's comments, links or properties", async () => {
    const wb = XLSX.utils.book_new();
    const ws = XLSX.utils.aoa_to_sheet(ours({ 'Asset Name': 'web-01', Owner: 'Bob' }));
    ws.B2.c = [{ a: 'Client', t: 'iDRAC 10.1.2.3' }];
    ws.B2.l = { Target: 'https://10.1.2.3/' };
    XLSX.utils.book_append_sheet(wb, ws, 'Move Assets');
    wb.Props = { Title: 'Racks at 10.1.2.3' };
    const original = new File([XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer], 'Ours.xlsx');
    const everything = async (f: File) =>
      JSON.stringify(XLSX.read(await f.arrayBuffer(), { type: 'array', bookFiles: true, cellFormula: true }));
    expect(await everything(original)).toContain('10.1.2.3');

    const { result } = renderHook(() => useRawFtConvert(TEMPLATE));
    await act(async () => { await result.current.onFile(original); });
    expect(result.current.ready).toBe('as-is');
    const { file, ft, rows } = await uploaded(result.current);
    expect(file).not.toBe(original);
    expect(await everything(file)).not.toContain('10.1.2.3');
    expect(ft.header_row).toBe(1);
    expect(ft.matches).toBeNull();
    expect(ft.names).toEqual(Object.fromEntries(rows[0].map((h) => [h, h])));
    expect(rows[1][rows[0].indexOf('Owner')]).toBe('Bob');
  });

  it('leaves the ports of a file in our template out until a person matches them, and remembers only that', async () => {
    const { result } = await loaded({ Sheet1: ours({ 'Data 1': 'gi1/0/1', 'Mgmt 1': 'gi1/0/2', Owner: 'Bob' }) });
    expect(result.current.ready).toBe('cables');
    const before = await uploaded(result.current);
    expect(before.rows.flat()).toContain('Bob');
    expect(before.rows.flat()).not.toContain('gi1/0/1');
    expect(before.rows.flat()).not.toContain('gi1/0/2');

    act(() => result.current.setTarget(HEADERS.indexOf('Data 1'), 'Data 1'));
    const { ft, rows } = await uploaded(result.current);
    expect(rows.flat()).toContain('gi1/0/1');
    expect(rows.flat()).not.toContain('gi1/0/2');
    expect(ft.header_row).toBe(1);
    expect(ft.matches).toMatchObject({ last_targets: null, sheet: null, header_row: null });
    expect(Object.keys(ft.matches!.columns)).toEqual(
      ['data 1', 'data 2', 'data 3', 'data 4', 'data 5', 'data 6', 'mgmt 1', 'mgmt 2']);
    expect(ft.matches!.columns['data 1']).toEqual({ header: 'Data 1', target: 'data_1' });
    expect(ft.matches!.columns['mgmt 1']).toEqual({ header: 'Mgmt 1', target: null, stripped: true });
  });

  it('has none of the values we never keep, and names the columns as the client did', async () => {
    const { result } = await loaded({ Sheet1: SENSITIVE });
    expect(result.current.headerRow).toBe(2);
    expect(result.current.stripped).toEqual(NOT_SAVED);
    const { ft, rows } = await uploaded(result.current);
    expect(rows[0]).toEqual(['Serial Number', 'Asset Name', 'Destination Rack', 'Notes']);
    for (const secret of SECRETS) {
      expect(rows.flat()).not.toContain(secret);
      expect(JSON.stringify(ft)).not.toContain(secret);
    }

    act(() => result.current.setTarget(5, 'Data 1'));
    expect(result.current.stripped).toEqual(['Switch', 'iDRAC IP', 'Console']);
    expect((await uploaded(result.current)).rows.flat()).toContain('gi1/0/1');
    act(() => result.current.setTarget(5, ''));
    expect((await uploaded(result.current)).rows.flat()).not.toContain('gi1/0/1');
  });

  it('downloads the same workbook', async () => {
    const { result } = await loaded({ Sheet1: SENSITIVE });
    act(() => result.current.download());
    const [wb] = vi.mocked(XLSX.writeFile).mock.calls[0];
    const rows = XLSX.utils.sheet_to_json<string[]>(wb.Sheets[wb.SheetNames[0]], { header: 1, defval: '' });
    expect(wb.SheetNames).toHaveLength(1);
    expect(rows).toEqual((await uploaded(result.current)).rows);
  });
});

describe('a match made for one file, sheet or header row', () => {
  /** Two sheets whose first two columns could take each other's match. */
  const TWO = {
    First: [['Alpha', 'Beta'], ['a1', 'b1'], ['a2', 'b2']],
    Second: [['Gamma', 'Delta'], ['c1', 'd1'], ['c2', 'd2']],
  };
  const matched = (convert: Convert) => Object.values(convert.upload()!.ft!.matches!.columns).flatMap((c) => c.target ?? []);

  async function matchedByHand() {
    const { result } = await loaded(TWO);
    act(() => result.current.setTarget(0, 'Owner'));
    expect(matched(result.current)).toEqual(['owner']);
    return result;
  }

  it.each<[string, (convert: Convert) => unknown, string]>([
    ['file', (c) => c.onFile(workbookFile({ Other: TWO.Second })), 'c1'],
    ['sheet', (c) => c.pickSheet('Second'), 'c1'],
    ['header row', (c) => c.changeHeaderRow('2'), 'a2'],
  ])('is dropped by another %s', async (_, change, value) => {
    const result = await matchedByHand();
    await act(async () => { await change(result.current); });
    expect(result.current.mapping).toEqual({});
    expect(matched(result.current)).toEqual([]);
    const { rows } = await uploaded(result.current);
    expect(rows[0]).not.toContain('Owner');
    expect(rows.flat()).toContain(value);
  });

  it('stays when the same sheet or header row is given again', async () => {
    const result = await matchedByHand();
    act(() => result.current.pickSheet('First'));
    act(() => result.current.changeHeaderRow(''));
    act(() => result.current.changeHeaderRow('1'));
    expect(matched(result.current)).toEqual(['owner']);
  });
});

describe('with what the move remembers', () => {
  it('asks for the first raw F-T, and passes the next version by itself', async () => {
    const first = await loaded();
    expect(first.result.current.needsMatch).toBe(true);
    expect(first.result.current.autoMatched).toBe(false);

    const saved = await savedFrom({ Sheet1: MAIN }, { Notes: 'Owner' });
    const { result } = await loaded({ Sheet1: [MAIN[0], ['web-03', 'SN3', 'R3', 'Bob']] }, saved);
    expect(result.current.needsMatch).toBe(false);
    expect(result.current.autoMatched).toBe(true);
    expect((await uploaded(result.current)).rows).toEqual([
      ['Serial Number', 'Asset Name', 'Owner', 'Destination Rack'], ['SN3', 'web-03', 'Bob', 'R3'],
    ]);
  });

  it('never asks about a file in our template, and applies none of its own columns\' saved choices', async () => {
    const saved = await savedFrom({ Sheet1: [['Hostname', 'S/N', 'Owner'], ['web-01', 'SN1', 'Bob']] }, { Owner: '' });
    expect(saved.columns.owner.target).toBeNull();
    const { result } = await loaded({ Sheet1: ours({ Owner: 'Bob' }) }, saved);
    expect(result.current.ready).toBe('as-is');
    expect(result.current.needsMatch).toBe(false);
    expect(result.current.autoMatched).toBe(false);
    const { rows } = await uploaded(result.current);
    expect(rows[0]).toContain('Owner');
    expect(rows.flat()).toContain('Bob');
  });

  it('asks once about the ports of a file in our template', async () => {
    const file = { Sheet1: ours({ 'Data 1': 'gi1/0/1' }) };
    expect((await loaded(file)).result.current.needsMatch).toBe(true);
    const { result } = await loaded(file, await savedFrom(file));
    expect(result.current.ready).toBe('cables');
    expect(result.current.autoMatched).toBe(true);
    expect((await uploaded(result.current)).rows.flat()).not.toContain('gi1/0/1');
  });

  it("doesn't take our own Reference sheet for a second list", async () => {
    const saved = await savedFrom({ Sheet1: [['Acme'], ...MAIN] });      // its header is on row 2
    const { result } = await loaded({
      'Move Assets': ours({ 'Data 1': 'gi1/0/1' }),
      Reference: [['Required column'], ['Serial Number (or enable serial generation)']],
    }, { ...saved, ...(await savedFrom({ Sheet1: ours({ 'Data 1': 'gi1/0/1' }) }).then(({ columns }) => ({ columns }))) });
    expect(result.current.ready).toBe('cables');
    expect(result.current.listNames).toEqual([]);
    expect(result.current.needsMatch).toBe(false);
  });

  it('reads a file in our template from row 1, whatever row fitted last time', async () => {
    const blankHeader = [['Acme', 'move'], ['', ''], ['SN1', 'web-01'], ['SN2', 'web-02']];
    const first = await loaded({ Sheet1: blankHeader });
    act(() => first.result.current.changeHeaderRow('2'));
    act(() => first.result.current.setTarget(0, 'Serial Number'));
    act(() => first.result.current.setTarget(1, 'Asset Name'));
    const saved = first.result.current.upload()!.ft!.matches!;
    const { result } = await loaded({ Sheet1: [['Serial Number', 'Asset Name'], ['', ''], ['SN3', 'web-03']] }, saved);
    expect(result.current.headerRow).toBe(1);
    expect(result.current.ready).toBe('as-is');
  });

  it('is a raw F-T once another header row is read', async () => {
    const { result } = await loaded({ Sheet1: [...ours({ Owner: 'Bob' }), ['SN2', 'web-02']] });
    expect(result.current.ready).toBe('as-is');
    act(() => result.current.changeHeaderRow('2'));
    expect(result.current.ready).toBeNull();
    expect(result.current.needsMatch).toBe(true);
    expect(result.current.upload()!.ft!.header_row).toBe(2);
    act(() => result.current.changeHeaderRow('1'));
    expect(result.current.ready).toBe('as-is');
  });

  it('reads the sheet and header row it had last time', async () => {
    const v1 = { Cover: [['Acme', 'Move'], ['x', 'y']], List: [['Plan', 'of', 'the', 'move'], ...MAIN] };
    const first = await loaded(v1);
    act(() => first.result.current.pickSheet('List'));
    act(() => first.result.current.changeHeaderRow('2'));
    const { result } = await loaded(v1, first.result.current.upload()!.ft!.matches);
    expect(result.current.sheetName).toBe('List');
    expect(result.current.headerRow).toBe(2);
    expect(result.current.headerText).toBe('2');
    act(() => result.current.pickSheet('Cover'));
    expect(result.current.headerRow).toBe(1);
    act(() => result.current.pickSheet('List'));
    expect(result.current.headerRow).toBe(2);
  });

  it('asks when more than one sheet could be the list', async () => {
    const saved = await savedFrom({ New: MAIN });
    const { result } = await loaded({ New: MAIN, Old: MAIN }, saved);
    expect(result.current.applied.complete).toBe(true);
    expect(result.current.listNames).toEqual(['New', 'Old']);
    expect(result.current.needsMatch).toBe(true);
    expect(result.current.autoMatched).toBe(false);
  });

  describe('when that changes while a file is open', () => {
    const TABS = { New: MAIN, Old: MAIN };
    /** Read a file with nothing saved, and then get the matches it was uploaded with. */
    async function uploadedOnce(sheets: Sheets = TABS) {
      const hook = renderHook((props: { saved: FtMatches | null }) => useRawFtConvert(TEMPLATE, props.saved),
        { initialProps: { saved: null } as { saved: FtMatches | null } });
      await act(async () => { await hook.result.current.onFile(workbookFile(sheets)); });
      const saved = hook.result.current.upload()!.ft!.matches!;
      act(() => hook.result.current.setTarget(3, 'Owner'));
      hook.rerender({ saved });
      return { ...hook, saved };
    }

    it('leaves the screen as it is', async () => {
      const { result } = await uploadedOnce();
      expect(result.current.mapping[3]).toBe('Owner');
      expect(result.current.listNames).toEqual([]);
      expect(result.current.newColumns).toEqual([]);
      expect(result.current.needsMatch).toBe(true);
      expect(result.current.autoMatched).toBe(false);
    });

    it.each<[string, (convert: Convert) => void]>([
      ['sheet', (c) => c.pickSheet('Old')],
      ['header row', (c) => { c.changeHeaderRow('2'); }],
    ])('asks about the sheets by the same matches as the columns of another %s', async (_, change) => {
      const { result, saved } = await uploadedOnce();
      act(() => change(result.current));
      expect(result.current.listNames).toEqual(['New', 'Old']);
      expect(result.current.needsMatch).toBe(true);
      expect(result.current.autoMatched).toBe(false);
      // as when the file is dropped again
      expect((await loaded(TABS, saved)).result.current).toMatchObject(
        { listNames: ['New', 'Old'], needsMatch: true, autoMatched: false });
    });

    it('uses what arrives while the file is being read, for all of it', async () => {
      const v1 = [['Hostname', 'S/N', 'Access'], ['web-01', 'SN1', '10.0.0.1'], ['web-02', 'SN2', '10.0.0.2']];
      const v2 = { Cover: [['Acme', 'move'], ['x', 'y']], List: [v1[0], ['web-01', 'SN1', 'secret-a'], ['web-02', 'SN2', 'secret-b']] };
      const file = workbookFile(v2);
      const bytes = await file.arrayBuffer();
      let finish!: () => void;
      Object.defineProperty(file, 'arrayBuffer', { value: () => new Promise((resolve) => { finish = () => resolve(bytes); }) });

      const { result, rerender } = renderHook((props: { saved: FtMatches | null }) => useRawFtConvert(TEMPLATE, props.saved),
        { initialProps: { saved: null } as { saved: FtMatches | null } });
      let reading!: Promise<void>;
      act(() => { reading = result.current.onFile(file); });
      rerender({ saved: await savedFrom({ List: v1 }) });
      await act(async () => { finish(); await reading; });
      expect(result.current.sheetName).toBe('List');
      expect(result.current.autoMatched).toBe(true);
      expect(result.current.stripped).toEqual(['Access']);
      expect((await uploaded(result.current)).rows.flat().join()).not.toContain('secret');
    });
  });

  it('decides whether to ask when the file is loaded, not as the person edits', async () => {
    const { result } = await loaded({ Sheet1: MAIN }, await savedFrom({ Sheet1: MAIN }));
    act(() => result.current.clearAll());
    expect(result.current.needsMatch).toBe(false);
    expect(result.current.autoMatched).toBe(true);
  });

  describe('savedAt, for "Matched the same way as last time"', () => {
    const DEC_21 = '2026-12-21T15:00:00Z';
    const saved = async (sheets: Sheets) => ({ ...(await savedFrom(sheets)), saved_at: DEC_21 });

    it('is when the matches were saved that the file was loaded with', async () => {
      const matches = await saved({ Sheet1: MAIN });
      const { result, rerender } = renderHook((props: { saved: FtMatches }) => useRawFtConvert(TEMPLATE, props.saved),
        { initialProps: { saved: matches } });
      expect(result.current.savedAt).toBeNull();
      await act(async () => { await result.current.onFile(workbookFile({ Sheet1: MAIN })); });
      expect(result.current.savedAt).toBe(DEC_21);
      rerender({ saved: { ...matches, saved_at: '2026-12-28T15:00:00Z' } });    // its own, once it is uploaded
      expect(result.current.savedAt).toBe(DEC_21);
    });

    it('is null from when a person changes a match', async () => {
      const { result } = await loaded({ Sheet1: MAIN }, await saved({ Sheet1: MAIN }));
      act(() => result.current.setTarget(3, 'Owner'));
      expect(result.current.savedAt).toBeNull();
      act(() => result.current.useSuggestions());
      expect(result.current.savedAt).toBe(DEC_21);
      act(() => result.current.clearAll());
      expect(result.current.savedAt).toBeNull();
    });

    it.each<[string, (convert: Convert) => void, (convert: Convert) => void]>([
      ['header row', (c) => c.changeHeaderRow('2'), (c) => c.changeHeaderRow('1')],
      ['sheet', (c) => c.pickSheet('Cover'), (c) => c.pickSheet('Sheet1')],
    ])('is null from when a person picks another %s, also when they go back, until the next file', async (_, away, back) => {
      const sheets = { Sheet1: MAIN, Cover: [['Acme', 'move'], ['x', 'y']] };
      const { result } = await loaded(sheets, await saved({ Sheet1: MAIN }));
      expect(result.current.savedAt).toBe(DEC_21);
      act(() => away(result.current));
      expect(result.current.savedAt).toBeNull();
      act(() => back(result.current));
      expect(result.current.autoMatched).toBe(true);
      expect(result.current.savedAt).toBeNull();
      await act(async () => { await result.current.onFile(workbookFile(sheets)); });
      expect(result.current.savedAt).toBe(DEC_21);
    });

    it('is null for a file with a new column, more than one list, or our own columns', async () => {
      const matches = await saved({ Sheet1: MAIN });
      const files: Sheets[] = [
        { Sheet1: MAIN.map((r, i) => [...r, i ? 'x' : 'Shelf']) }, { New: MAIN, Old: MAIN }, { Sheet1: ours({ Owner: 'Bob' }) }];
      for (const sheets of files) expect((await loaded(sheets, matches)).result.current.savedAt).toBeNull();
    });
  });

  it('keeps a column out that was not saved last time, though it looks harmless now', async () => {
    const v1 = [['Hostname', 'S/N', 'Access'], ['web-01', 'SN1', '10.0.0.1'], ['web-02', 'SN2', '10.0.0.2']];
    const v2 = [v1[0], ['web-01', 'SN1', 'secret-a'], ['web-02', 'SN2', 'secret-b']];
    const { result } = await loaded({ Sheet1: v2 }, await savedFrom({ Sheet1: v1 }));
    expect(result.current.autoMatched).toBe(true);
    expect(result.current.stripped).toEqual(['Access']);
    const { ft, rows } = await uploaded(result.current);
    expect(rows.flat().join()).not.toContain('secret');
    expect(ft.matches!.columns.access).toEqual({ header: 'Access', target: null, stripped: true });
  });
});

describe('a second table', () => {
  /** Rows 5 and 6 are titles and a header; row 8 is a header again. */
  const TABLES = [
    ['Hostname', 'S/N', 'To Rack'],
    ['web-01', 'SN1', 'R1'],
    ['web-02', 'SN2', 'R2'],
    ['', '', ''],
    ['DATA', '', 'MGMT'],
    ['Device Name', 'Switch', 'Port'],
    ['core-01', 'SN3', 'R3'],
    ['Host name', 'Serial', 'Rack', 'Port'],
    ['core-02', 'SN4', 'R4', 'gi1/0/4'],
  ];
  const names = async (convert: Convert) => (await uploaded(convert)).rows.map((r) => r[1]);

  it('asks, though everything is remembered', async () => {
    const { result } = await loaded({ Sheet1: TABLES }, await savedFrom({ Sheet1: TABLES.slice(0, 3) }));
    expect(result.current.applied.complete).toBe(true);
    expect(result.current.needsMatch).toBe(true);
    expect(await names(result.current)).toEqual(['Asset Name', 'web-01', 'web-02']);
  });

  it('is read on when a person says its first row is in the list, and the next one is reported in turn', async () => {
    const { result } = await loaded({ Sheet1: TABLES });
    act(() => result.current.setTarget(2, 'Source Rack'));
    expect(result.current.conversion).toMatchObject({ secondTableRow: 5, secondTableHeader: 6 });
    act(() => result.current.addSecondTable());
    expect(result.current.conversion).toMatchObject({ secondTableRow: 8, secondTableHeader: 8 });
    expect(await names(result.current)).toEqual(['Asset Name', 'web-01', 'web-02', '', 'DATA', 'Device Name', 'core-01']);
    expect(result.current.mapping[2]).toBe('Source Rack');
    act(() => result.current.addSecondTable());
    expect(result.current.conversion?.secondTableRow).toBeNull();
    expect((await names(result.current)).slice(-2)).toEqual(['Host name', 'core-02']);
    expect(result.current.mapping[2]).toBe('Source Rack');
    expect(result.current.needsMatch).toBe(true);
  });

  it.each<[string, (convert: Convert) => unknown]>([
    ['file', (c) => c.onFile(workbookFile({ Sheet1: TABLES }))],
    ['sheet', (c) => c.pickSheet('Copy')],
    ['header row', (c) => c.changeHeaderRow('2')],
  ])('is reported again after another %s', async (_, change) => {
    const { result } = await loaded({ Sheet1: TABLES, Copy: TABLES });
    act(() => result.current.addSecondTable());
    expect(result.current.conversion?.secondTableRow).toBe(8);
    await act(async () => { await change(result.current); });
    expect(result.current.conversion?.secondTableRow).toBe(5);
  });

  it('keeps out what was not saved last time, in the columns that were there and in one that only shows up now', async () => {
    const v1 = [
      ['Hostname', 'S/N', 'Access'],
      ['web-01', 'SN1', '10.0.0.1', '10.9.0.1'],
      ['web-02', 'SN2', '10.0.0.2', '10.9.0.2'],
    ];
    const v2 = [
      v1[0],
      ['web-01', 'SN1', 'secret-a'],
      ['', '', ''],
      ['Host name', 'Serial', 'Rack', 'secret-b'],
      ['web-02', 'SN2', 'secret-c', 'secret-d'],
    ];
    const { result } = await loaded({ Sheet1: v2 }, await savedFrom({ Sheet1: v1 }));
    expect(result.current.columns.map((c) => c.header)).toEqual(['Hostname', 'S/N', 'Access']);
    act(() => result.current.addSecondTable());
    expect(result.current.columns.map((c) => c.header)).toEqual(['Hostname', 'S/N', 'Access', 'Column D']);
    expect(result.current.stripped).toEqual(['Access', 'Column D']);
    const { rows } = await uploaded(result.current);
    expect(rows.flat()).toContain('web-02');
    expect(rows.flat().join()).not.toContain('secret');
  });

  describe('with a column that only shows up when its rows join the list', () => {
    /** The fourth column has no heading, and in the later version nothing in it above the second table. */
    const V1 = [['Hostname', 'S/N', 'Notes'], ['web-01', 'SN1', 'n1', 'Ann'], ['web-02', 'SN2', 'n2', 'Bo']];
    const V2 = [
      V1[0],
      ['web-01', 'SN1', 'n1'],
      ['Device Name', 'Serial', 'Rack'],
      ['core-01', 'SN3', 'n3', 'Cy'],
      ['core-02', 'SN4', 'n4', 'Di'],
    ];
    const lastTime = () => savedFrom({ Sheet1: V1 }, { 'Column D': 'Owner' });

    it('gives it the match it had last time', async () => {
      const { result } = await loaded({ Sheet1: V2 }, await lastTime());
      expect(result.current.applied.missing).toEqual([{ header: 'Column D', target: 'Owner' }]);
      act(() => result.current.setTarget(2, 'Disposition'));
      act(() => result.current.addSecondTable());
      expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 2: 'Disposition', 3: 'Owner' });
      expect(result.current.applied).toMatchObject({ missing: [], check: [3], fresh: [] });
      const { ft, rows } = await uploaded(result.current);
      expect(rows.map((r) => r[rows[0].indexOf('Owner')])).toEqual(['Owner', '', '', 'Cy', 'Di']);
      expect(rows[0]).not.toContain('Column D');
      expect(ft.matches!.columns['column d']).toEqual({ header: 'Column D', target: 'owner' });
      expect(ft.matches!.last_targets).toContain('owner');
      act(() => result.current.clearAll());
      act(() => result.current.useSuggestions());
      expect(result.current.mapping[3]).toBe('Owner');
    });

    it('leaves the target with the column a person gave it to, until they take that back', async () => {
      const { result } = await loaded({ Sheet1: V2 }, await lastTime());
      act(() => result.current.setTarget(2, 'Owner'));
      act(() => result.current.addSecondTable());
      expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 2: 'Owner' });
      expect(result.current.newColumns).toEqual([3]);
      expect(result.current.applied.missing).toEqual([]);
      const { ft, rows } = await uploaded(result.current);
      expect(rows.map((r) => r[rows[0].indexOf('Owner')])).toEqual(['Owner', 'n1', 'Rack', 'n3', 'n4']);
      expect(rows[0]).toContain('Column D');
      expect(ft.matches!.columns).toMatchObject({ notes: { target: 'owner' }, 'column d': { target: null } });

      act(() => result.current.useSuggestions());
      expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 3: 'Owner' });
    });

    it('leaves the target with the column the page suggested it for', async () => {
      const v2 = V2.map((r, i) => [r[0], r[1], i ? r[2] : 'New owner', r[3] ?? '']);
      const { result } = await loaded({ Sheet1: v2 }, await lastTime());
      expect(result.current.mapping[2]).toBe('Owner');
      act(() => result.current.addSecondTable());
      expect(result.current.mapping[2]).toBe('Owner');
      expect(result.current.mapping[3]).toBeUndefined();
      expect(result.current.newColumns).toEqual([2, 3]);
      act(() => result.current.useSuggestions());
      expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 2: 'Owner' });
    });

    it('takes a suggested target the person has freed', async () => {
      const v2 = V2.map((r, i) => [r[0], r[1], i ? r[2] : 'New owner', r[3] ?? '']);
      const { result } = await loaded({ Sheet1: v2 }, await lastTime());
      act(() => result.current.setTarget(2, ''));
      act(() => result.current.addSecondTable());
      expect(result.current.mapping[3]).toBe('Owner');
      act(() => result.current.useSuggestions());
      expect(result.current.mapping).toEqual({ 0: 'Asset Name', 1: 'Serial Number', 3: 'Owner' });
    });

    it('says a column nobody has seen before is new, and a skip from last time is not', async () => {
      const unseen = await loaded({ Sheet1: V2 }, await savedFrom({ Sheet1: V1.map((r) => r.slice(0, 3)) }));
      act(() => unseen.result.current.addSecondTable());
      expect(unseen.result.current.newColumns).toEqual([3]);
      expect(unseen.result.current.mapping[3]).toBeUndefined();
      expect((await uploaded(unseen.result.current)).rows[0]).toContain('Column D');

      const skipped = await loaded({ Sheet1: V2 }, await savedFrom({ Sheet1: V1 }));
      act(() => skipped.result.current.addSecondTable());
      expect(skipped.result.current.newColumns).toEqual([]);
      expect(skipped.result.current.applied.remembered).toContain(3);

      const first = await loaded({ Sheet1: V2 });
      act(() => first.result.current.addSecondTable());
      expect(first.result.current.newColumns).toEqual([]);
    });
  });

  describe('with a DATA, MGMT or IP column of its own', () => {
    const FIRST = [['Hostname', 'S/N', 'Notes'], ['web-01', 'SN1', 'n1'], ['web-02', 'SN2', 'n2']];
    /** A second table over the first's columns, all of it but the first two under other headings. */
    const withTable = (...rows: string[][]) => ({ Sheet1: [...FIRST, ...rows] });
    /** The column is out of the file and of what goes up with it, and its first table's assets are in. */
    async function expectOut(convert: Convert, column: string, ...values: string[]) {
      expect(convert.stripped).toEqual([column]);
      const { ft, rows } = await uploaded(convert);
      expect(rows[0]).not.toContain(column);
      expect(rows.flat()).toEqual(expect.arrayContaining(['web-01', 'web-02', 'core-01']));
      for (const value of values) {
        expect(rows.flat()).not.toContain(value);
        expect(JSON.stringify(ft)).not.toContain(value);
      }
      expect(ft.matches!.columns[column.toLowerCase()]).toEqual({ header: column, target: null, stripped: true });
    }

    it.each<[string, string[][], string[]]>([
      ['ports under DATA 1', [
        ['Device Name', 'Serial', 'Rack', 'DATA 1'],
        ['core-01', 'SN3', 'R3', 'gi1/0/1'],
        ['core-02', 'SN4', 'R4', 'gi1/0/2'],
      ], ['DATA 1', 'gi1/0/1', 'gi1/0/2']],
      ['a single address under iDRAC IP', [
        ['Device Name', 'Serial', 'Rack', 'iDRAC IP'],
        ['core-01', 'SN3', 'R3', '10.0.0.1'],
      ], ['iDRAC IP', '10.0.0.1']],
      ['ports under a MGMT title in the row above its header', [
        ['', '', '', 'MGMT'],
        ['Device Name', 'Serial', 'Rack', 'Port'],
        ['core-01', 'SN3', 'R3', 'gi1/0/1'],
      ], ['MGMT', 'gi1/0/1']],
    ])('keeps %s out of a column that was blank until now', async (_, table, values) => {
      const { result } = await loaded(withTable(...table));
      expect(result.current.columns.map((c) => c.header)).toEqual(['Hostname', 'S/N', 'Notes']);
      act(() => result.current.addSecondTable());
      await expectOut(result.current, 'Column D', ...values);
    });

    it.each<[string, string[][], string[]]>([
      ['a merged MGMT title', [['', '', '', 'MGMT', ''], ['Device Name', 'Serial', 'Rack', 'Switch', 'Port']], ['D4:E4']],
      ['a MGMT title typed over the first of them', [['', '', '', 'MGMT', ''], ['Device Name', 'Serial', 'Rack', 'Switch', 'Port']], []],
      ['a merged MGMT header with blank cells after it', [['Device Name', 'Serial', 'Rack', 'MGMT', '']], ['D4:E4']],
    ])('keeps out both columns under %s', async (_, headings, merges) => {
      const { result } = await loaded(
        withTable(...headings, ['core-01', 'SN3', 'R3', 'sw-1', 'gi1/0/1'], ['core-02', 'SN4', 'R4', 'sw-2', 'gi1/0/2']), null, merges);
      act(() => result.current.addSecondTable());
      expect(result.current.stripped).toEqual(['Column D', 'Column E']);
      const { ft, rows } = await uploaded(result.current);
      expect(rows[0]).toEqual(['Serial Number', 'Asset Name', 'Notes']);
      expect(rows.flat()).toEqual(expect.arrayContaining(['n2', 'core-02', 'R4']));
      expect(JSON.stringify([rows, ft])).not.toMatch(/sw-|gi1|MGMT/);
      expect(ft.matches!.columns).toMatchObject({ 'column d': { stripped: true }, 'column e': { stripped: true } });
    });

    describe('with its titles in a row that has others too', () => {
      const HEADER = ['Device Name', 'Serial', 'Rack', 'Switch', 'Port'];
      const ASSETS = [['core-01', 'SN3', 'R3', 'sw-1', 'gi1/0/1'], ['core-02', 'SN4', 'R4', 'sw-2', 'gi1/0/2']];
      const BLANK = ['', '', '', '', ''];
      /** Say that every row reported is in the list, and give the numbers of those. */
      function addAll({ result }: Awaited<ReturnType<typeof loaded>>): number[] {
        const added: number[] = [];
        while (result.current.conversion!.secondTableRow) {
          added.push(result.current.conversion!.secondTableRow);
          act(() => result.current.addSecondTable());
        }
        return added;
      }

      it.each<[string, string[][], string[]]>([
        ['typed', [['', '', 'SOURCE', 'DATA', '']], []],
        ['merged', [['ASSET INFO', '', '', 'MGMT', '']], ['A5:C5', 'D5:E5']],
        ['typed, with other words in it', [['', '', 'SOURCE', 'Data connections to switch', '']], []],
        ['one of three, with other words in it', [['SOURCE', '', 'DESTINATION', 'Data connections to switch', '']], []],
        ['merged, with other words in it', [['ASSET INFO', '', '', 'Data connections to switch', '']], ['A5:C5', 'D5:E5']],
        ['typed, with a blank row under it', [['', '', 'SOURCE', 'DATA', ''], BLANK], []],
        ['merged, with a blank row under it', [['ASSET INFO', '', '', 'MGMT', ''], BLANK], ['A5:C5', 'D5:E5']],
      ])('keeps out the columns under one that is %s', async (_, titles, merges) => {
        const hook = await loaded(withTable(BLANK, ...titles, HEADER, ...ASSETS), null, merges);
        expect(addAll(hook)).toEqual([5 + titles.length]);
        const convert = hook.result.current;
        expect(convert.stripped).toEqual(['Column D', 'Column E']);
        expect([...convert.joinedHeadings]).toEqual([[3, 5], [4, 5]]);
        const { ft, rows } = await uploaded(convert);
        expect(rows[0]).toEqual(['Serial Number', 'Asset Name', 'Notes']);
        expect(rows.flat()).toEqual(expect.arrayContaining(['n2', 'core-02', 'R4']));
        expect(JSON.stringify([rows, ft])).not.toMatch(/sw-|gi1/);
      });

      const WIDE = [['Hostname', 'S/N', 'Notes', 'Zone', 'Room'], ['web-01', 'SN1', 'n1', 'z1', 'r1'], ['web-02', 'SN2', 'n2', 'z2', 'r2']];
      it.each<[string, string[], string[]]>([
        ['DC1 | MGMT, typed', ['', '', 'DC1', 'MGMT', ''], []],
        ['DC1 | MGMT, merged', ['DC1', '', '', 'MGMT', ''], ['A5:C5', 'D5:E5']],
        ['SITE2 | DATA, typed', ['', '', 'SITE2', 'DATA', ''], []],
        ['SITE2 | DATA, merged', ['SITE2', '', '', 'DATA', ''], ['A5:C5', 'D5:E5']],
      ])('keeps them out under a title with a number beside it: %s', async (_, titles, merges) => {
        const hook = await loaded({ Sheet1: [...WIDE, BLANK, titles, HEADER, ...ASSETS] }, null, merges);
        expect(addAll(hook)).toEqual([6]);
        expect(hook.result.current.stripped).toEqual(['Zone', 'Room']);
        expect([...hook.result.current.joinedHeadings]).toEqual([[3, 5], [4, 5]]);
        const { ft, rows } = await uploaded(hook.result.current);
        expect(rows.flat()).toEqual(expect.arrayContaining(['n2', 'core-02', 'R4']));
        expect(JSON.stringify([rows, ft])).not.toMatch(/sw-|gi1/);
      });

      it.each<[string, string[]]>([
        ['DC1 | MGMT', ['', '', 'DC1', 'MGMT', '']],
        ['NAP11 | NAP7 | DATA', ['NAP11', '', 'NAP7', 'DATA', '']],
      ])('keeps them out in a list that has fewer columns than the second table: %s', async (_, titles) => {
        const hook = await loaded(withTable(BLANK, titles, HEADER, ...ASSETS));
        expect(addAll(hook)).toEqual([6]);
        expect(hook.result.current.stripped).toEqual(['Column D', 'Column E']);
        const { ft, rows } = await uploaded(hook.result.current);
        expect(rows.flat()).toEqual(expect.arrayContaining(['n2', 'core-02', 'R4']));
        expect(JSON.stringify([rows, ft])).not.toMatch(/sw-|gi1/);
      });

      it('keeps them out when the titles fill all but one of the columns: DC1 | MGMT over Host | Switch | Port', async () => {
        const hook = await loaded(withTable(['', '', ''], ['DC1', 'MGMT', ''], ['Host', 'Switch', 'Port'], ['core-01', 'sw-1', 'gi1/0/1']));
        expect(addAll(hook)).toEqual([6]);
        expect([...hook.result.current.joinedHeadings]).toEqual([[1, 5], [2, 5]]);
        expect(hook.result.current.stripped).toEqual(['Notes']);            // S/N is matched, and gets a line
        const { rows } = await uploaded(hook.result.current);
        expect(rows.flat()).toContain('core-01');
        expect(rows.flat()).not.toContain('gi1/0/1');
      });

      it('takes no asset of a wide list for a title, however few of its columns are filled', async () => {
        const header = ['Hostname', 'S/N', 'Rack', 'RU', 'Description', 'Zone', 'Team', 'Phase', 'Status', 'Risk', 'Window', 'Contact', 'Ticket', 'Remarks'];
        const asset = (n: number, description: string) => [`web-0${n}`, `SN${n}`, `R${n}`, `${n}`, description, 'z1'];
        const hook = await loaded({ Sheet1: [header, asset(1, 'App'), asset(2, 'Management switch'), asset(3, 'Data domain'), asset(4, 'App'),
          ['Device Name', 'Serial', 'Rack', 'RU', 'Description', 'Zone', 'Team', 'Phase', 'Status'], asset(5, 'App')] });
        expect(addAll(hook)).toEqual([6]);
        expect(hook.result.current.joinedHeadings.size).toBe(0);
        expect(hook.result.current.stripped).toEqual([]);
        expect((await uploaded(hook.result.current)).rows.flat()).toContain('Data domain');
      });

      /** The letters of the columns with a heading in the rows that joined. */
      const headed = (convert: Convert) => [...convert.joinedHeadings.keys()].map((c) => XLSX.utils.encode_col(c)).sort().join('');

      it.each<[string, string[][], string]>([
        ['NAP11 | NAP7 | DATA over three headings', [['Hostname', 'Rack', 'Notes', 'S/N'], ['web-01', 'R1', 'n1', 'SN1'], ['web-02', 'R2', 'n2', 'SN2'],
          ['NAP11', 'NAP7', 'DATA', ''], ['Host', 'Switch', 'Port', ''], ['core-01', 'sw-1', 'gi1/0/1', '']], 'C'],
        ['NAP11 | NAP7 | Data connections to switch over five', [...WIDE,
          ['NAP11', '', 'NAP7', 'Data connections to switch', ''], HEADER, ...ASSETS], 'DE'],
      ])('keeps them out when the titles fill more than half of the columns: %s', async (_, rows, columns) => {
        const hook = await loaded({ Sheet1: rows });
        addAll(hook);
        expect(headed(hook.result.current)).toBe(columns);
        const sent = JSON.stringify((await uploaded(hook.result.current)).rows);
        expect(sent).toContain('core-01');
        expect(sent).not.toContain('gi1/0/1');
      });

      describe.each<[string, string[][]]>([
        ['with a serial column', WIDE],
        ['with no serial column', WIDE.map((r, i) => [r[0], i ? `r${i}` : 'Row', ...r.slice(2)])],
      ])('in a list %s', (__, list) => {
        it.each<[string, string[], string[][], string]>([
          ['DC1 | MGMT over Host | Switch | Port', ['DC1', 'MGMT', '', '', ''], [['Host', 'Switch', 'Port', '', ''], ['core-01', 'sw-1', 'gi1/0/1', '', '']], 'BC'],
          ['SOURCE | DATA', ['', '', 'SOURCE', 'DATA', ''], [HEADER, ...ASSETS], 'DE'],
          ['DC1 | MGMT | DATA', ['DC1', '', 'MGMT', 'DATA', ''], [HEADER, ...ASSETS], 'CDE'],
          ['Server | Rack | DATA', ['Server', 'Rack', '', 'DATA', ''], [HEADER, ...ASSETS], 'DE'],
          ['SOURCE | DESTINATION | Data connections to switch', ['SOURCE', '', 'DESTINATION', 'Data connections to switch', ''], [HEADER, ...ASSETS], 'DE'],
        ])('finds %s', async (_, titles, table, columns) => {
          const hook = await loaded({ Sheet1: [...list, BLANK, titles, ...table] });
          addAll(hook);
          expect(headed(hook.result.current)).toBe(columns);
          expect((await uploaded(hook.result.current)).rows.flat()).not.toContain('gi1/0/1');
        });
      });

      const MORE = ['Device Name', 'Serial', 'Rack', 'RU', 'Zone', 'Team', 'Phase', 'Status', 'Risk', 'Window'];
      async function expectAllIn(rows: string[][]) {
        const hook = await loaded({ Sheet1: rows });
        expect(addAll(hook)).toHaveLength(1);
        expect(hook.result.current.joinedHeadings.size).toBe(0);
        expect(hook.result.current.stripped).toEqual([]);
        const { rows: sent } = await uploaded(hook.result.current);
        for (const v of rows.slice(1).flat().filter(Boolean)) expect(sent.flat()).toContain(v);
      }

      describe('takes no asset with a serial for a title', () => {
        it.each([[3, 6], [3, 7], [3, 8], [3, 10], [4, 6], [4, 8], [4, 10], [5, 6], [5, 8], [5, 10], [3, 4]])(
          'in a list of %i columns over a table of %i', async (own, second) => {
            const asset = (i: number, role: string) => [`web-${i}`, `SN${i}`, role, `z${i}`, `r${i}`].slice(0, own);
            // near the top, right above the last three, and right above the second header
            for (const [at, role] of [[2, 'MGMT'], [196, 'MGMT'], [199, 'Management switch']] as const) {
              await expectAllIn([['Hostname', 'S/N', 'Role', 'Zone', 'Room'].slice(0, own),
                ...Array.from({ length: 200 }, (_, i) => asset(i, i === at ? role : 'App')),
                MORE.slice(0, second), MORE.slice(0, second).map((_, i) => (i ? `v${i}` : 'core-01'))]);
            }
          });

        it.each([
          ['web-03', 'SN3', '', 'Management switch', 'r3'], ['web-03', 'SN3', '', 'Management switch', ''],
        ])('with blank cells: %s | %s | %s | %s | %s', async (...asset) => {
          await expectAllIn([['Hostname', 'S/N', 'Notes', 'Role', 'Room'], ['web-01', 'SN1', 'n1', 'App', 'r1'], asset, HEADER, ...ASSETS]);
        });
      });

      it("takes no asset for a title by its model's name", async () => {
        const hook = await loaded({ Sheet1: [['Hostname', 'S/N', 'Make', 'Model', 'Zone'], ['web-01', 'SN1', 'Dell', 'R720', 'z1'],
          ['dd-01', 'SN2', 'Dell', 'Data Domain 9800', ''], HEADER, ...ASSETS] });
        expect(addAll(hook)).toEqual([4]);
        expect(hook.result.current.joinedHeadings.size).toBe(0);
        expect(hook.result.current.stripped).toEqual([]);
      });

      it('keeps them out when the title row was taken for a table itself', async () => {
        const hook = await loaded(withTable(BLANK, ['Server', 'Rack', 'DATA', '', ''],
          ['Device Name', 'Serial', 'Switch', 'Floor', 'Port'], ['core-01', 'SN3', 'sw-1', 'F2', 'gi1/0/1']));
        expect(addAll(hook)).toEqual([5, 6]);
        expect(hook.result.current.stripped).toEqual(['Notes', 'Column D', 'Column E']);
        const { ft, rows } = await uploaded(hook.result.current);
        expect(rows.flat()).toContain('core-01');
        expect(JSON.stringify([rows, ft])).not.toMatch(/sw-|gi1|F2/);
      });

      it("takes no asset's Management switch for a title, nor a title of the first table", async () => {
        const roles = [['Hostname', 'S/N', 'Notes', 'Role', 'Zone'], ['web-01', 'SN1', 'n1', 'App', 'z1'], ['web-02', 'SN2', 'n2', 'Management switch', 'z2']];
        const first = await loaded({ Sheet1: [...roles, HEADER, ...ASSETS] });
        expect(addAll(first)).toEqual([4]);
        expect(first.result.current.joinedHeadings.size).toBe(0);
        expect(first.result.current.stripped).toEqual([]);

        const titled = await loaded({ Sheet1: [['', '', '', 'MGMT', ''], ['Hostname', 'S/N', 'Notes', 'Make', 'Model'],
          ['alpha', 'N/A', 'x', 'Dell', 'y'], HEADER, ...ASSETS] });
        expect(titled.result.current.headerRow).toBe(2);
        expect(addAll(titled)).toEqual([4]);
        expect(titled.result.current.joinedHeadings.size).toBe(0);
      });
    });

    describe('with a list whose assets have odd serials or none', () => {
      const LIST = ['Hostname', 'S/N', 'Role', 'Zone'];
      const TABLE = [['Device Name', 'Serial', 'Rack', 'Zone', 'Hall'], ['core-01', 'C1', 'R9', 'z9', 'h9']];
      /** Every row reported joins the list, and no column is held back. */
      async function expectNoneOut(rows: string[][]) {
        const { result } = await loaded({ Sheet1: rows });
        while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
        expect(result.current.stripped).toEqual([]);
        expect(result.current.joinedHeadings.size).toBe(0);
        expect((await uploaded(result.current)).rows.flat()).toEqual(expect.arrayContaining(rows.slice(1).flat().filter(Boolean)));
      }

      it.each(['', 'TBD', 'N/A', 'ABCDEF', 'FOC 1003', 'FOC1003 / FOC1004', 'SN: 1003'])('keeps all of its columns: "%s"', async (serial) => {
        for (const width of [4, 5]) {
          await expectNoneOut([LIST, ...Array.from({ length: 40 }, (_, i) => [`web-${i}`, serial, i === 3 ? 'MGMT' : 'App', `z${i}`]),
            ...TABLE.map((r) => r.slice(0, width))]);
        }
      });

      it.each([3, 10])('keeps them when only the last %i have none, wherever a word like MGMT is above the last three', async (blank) => {
        for (const word of ['MGMT', 'Management switch', 'Data Domain 9800']) {
          for (let at = 10; at < 17; at++) {
            await expectNoneOut([LIST, ['web-x', 'SNX1', 'MGMT', 'zx'],
              ...Array.from({ length: 20 }, (_, i) => [`web-${i}`, i < 20 - blank ? `SN${i}` : '', i === at ? word : 'App', `z${i}`]), ...TABLE]);
          }
        }
      });

      it.each<[string, string[][]]>([
        ['a title', [['', '', 'SOURCE', 'DATA', ''], ['Device Name', 'Serial', 'Rack', 'Switch', 'Port']]],
        ['a header with a blank cell after it', [['Device Name', 'Serial', 'Rack', 'DATA', '']]],
      ])('leaves out no more than what is under %s', async (_, headings) => {
        const { result } = await loaded({ Sheet1: [['Hostname', 'S/N', 'Notes', 'Zone', 'Room', 'Team', 'Phase', 'Status'],
          ...['SN1', 'SN2', ''].map((serial, i) => [`web-${i}`, serial, `n${i}`, `z${i}`, `r${i}`, `t${i}`, `p${i}`, `s${i}`]),
          ...headings, ['core-01', 'C1', 'R9', 'sw-1', 'gi1/0/1']] });
        while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
        expect(result.current.stripped).toEqual(['Zone', 'Room']);
        const { rows } = await uploaded(result.current);
        expect(rows.flat()).toEqual(expect.arrayContaining(['t2', 'p2', 's2', 'core-01']));
        expect(rows.flat()).not.toContain('gi1/0/1');
      });

      it('looks no further up than an asset with a serial and no name', async () => {
        await expectNoneOut([LIST, ['web-01', '', 'Management switch', 'z1'], ['', 'SN2', 'App', 'z2'], ...TABLE]);
      });

      it.each([
        ['Chassis Serial', 'S/N', ''], ['Chassis Service Tag', 'Service Tag', ''], ['Old S/N', 'New S/N', ''], ['Serial Port', 'S/N', 'No'],
      ])('looks at each of two columns like a serial: %s and %s', async (first, second, value) => {
        await expectNoneOut([['Hostname', first, second, 'Role', 'Zone'], ['web-01', value, 'SN1', 'App', 'z1'], ['web-02', value, 'SN2', 'Management switch', 'z2'], ...TABLE]);
      });
    });

    it.each<[string, string, string[]]>([
      ['NAP11 | NAP7 | DATA', 'Make', ['NAP11', '', 'NAP7', 'DATA', '']],
      ['DC1 | MGMT | DATA', 'Make', ['DC1', '', '', 'MGMT', 'DATA']],
      ['DC1 | Data connections to switch', 'Make', ['', '', 'DC1', 'Data connections to switch', '']],
      ['NAP11 | NAP7 | Data connections to switch', 'Make', ['NAP11', 'NAP7', '', 'Data connections to switch', '']],
      ['NAP11 | NAP7 | DATA, one of them over the serials', 'S/N', ['NAP11', 'NAP7', '', 'DATA', '']],
    ])('keeps out what is under a title where the list has no columns: %s', async (_, second, titles) => {
      const { result } = await loaded({ Sheet1: [['Hostname', second, 'Notes'], ['web-01', 'A1', 'n1'], ['web-02', 'A2', 'n2'], titles,
        ['Device Name', 'Serial', 'Rack', 'Switch', 'Port'], ['core-01', 'C1', 'R9', 'sw-1', 'gi1/0/1']] });
      while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
      expect(result.current.stripped).toEqual(['Column D', 'Column E']);
      const sent = JSON.stringify(await uploaded(result.current));
      expect(sent).toContain('core-01');
      expect(sent).not.toMatch(/sw-1|gi1/);
    });

    describe('with a row of switch names under its title', () => {
      const listsWith = (fourth: string) => [['S/N', 'SN'], ['Make', 'Dell']].map(([second, value]) => [['Hostname', second, 'Notes', fourth, 'Room'],
        ...[1, 2].map((i) => [`web-0${i}`, `${value}${i}`, `n${i}`, `z${i}`, `r${i}`]), ['', '', '', '', '']]);
      const LISTS = listsWith('Zone');

      it.each<[string, string, string[]]>([
        ['DATA, typed', 'DATA', []], ['DATA, merged', 'DATA', ['C5:E5']], ['MGMT, typed', 'MGMT', []], ['MGMT, merged', 'MGMT', ['C5:E5']],
      ])('keeps out what is under a title over a row of switch names: %s', async (_, title, merges) => {
        for (const list of LISTS) {
          for (const switches of [['SW1', 'SW2', 'SW3'], ['leaf-101', 'leaf-102', 'leaf-103'], ['DC1-SW1', 'DC1-SW2', 'DC1-SW3']]) {
            const { result } = await loaded({ Sheet1: [...list, ['', '', title, '', ''], ['', '', ...switches],
              ['Device Name', 'Serial', 'Port 1', 'Port 2', 'Port 3'], ['core-01', 'C1', 'gi1/0/1', 'gi1/0/2', 'gi1/0/3']] }, null, merges);
            while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
            expect(result.current.stripped).toEqual(['Notes', 'Zone', 'Room']);
            const sent = JSON.stringify(await uploaded(result.current));
            expect(sent).toContain('core-01');
            expect(sent).not.toMatch(/gi1/);
          }
        }
      });

      it.each<[string, string[][], string[]]>([
        ['Switch, typed', [['', '', 'DATA', '', ''], ['Switch', '', 'SW1', 'SW2', 'SW3']], []],
        ['Switch, merged', [['', '', 'DATA', '', ''], ['Switch', '', 'SW1', 'SW2', 'SW3']], ['C5:E5', 'A6:B6']],
        ['ASSET INFO, typed', [['', '', 'DATA', '', ''], ['ASSET INFO', '', 'SW1', 'SW2', 'SW3']], []],
        ['ASSET INFO, merged', [['', '', 'DATA', '', ''], ['ASSET INFO', '', 'SW1', 'SW2', 'SW3']], ['C5:E5', 'A6:B6']],
        ['two such rows', [['', '', 'DATA', '', ''], ['Switch', '', 'SW1', 'SW2', 'SW3'], ['Slot', '', 'S1', 'S2', 'S3']], []],
        ['one such row under one with no label', [['', '', 'MGMT', '', ''], ['', '', 'SW1', 'SW2', 'SW3'], ['Slot', '', 'S1', 'S2', 'S3']], []],
      ])('keeps it out too with a label in front of the switch names: %s', async (_, titles, merges) => {
        for (const list of [...LISTS, ...listsWith('Switch Name')]) {
          const { result } = await loaded({ Sheet1: [...list, ...titles,
            ['Device Name', 'Serial', 'Port 1', 'Port 2', 'Port 3'], ['core-01', 'C1', 'gi1/0/1', 'gi1/0/2', 'gi1/0/3']] }, null, merges);
          while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
          expect(result.current.stripped).toEqual(['Notes', list[0][3], 'Room']);
          const sent = JSON.stringify(await uploaded(result.current));
          expect(sent).toContain('core-01');
          expect(sent).not.toMatch(/gi1/);
        }
      });

      it('keeps it out in a list with a column of switch names, which reads like one of names', async () => {
        const { result } = await loaded({ Sheet1: [...listsWith('Switch Name')[0], ['', '', 'DATA', '', ''], ['', '', 'SW1', 'SW2', 'SW3'],
          ['Device Name', 'Serial', 'Port 1', 'Port 2', 'Port 3'], ['core-01', 'C1', 'gi1/0/1', 'gi1/0/2', 'gi1/0/3']] });
        while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
        expect(result.current.stripped).toEqual(['Notes', 'Switch Name', 'Room']);
        expect(JSON.stringify(await uploaded(result.current))).not.toMatch(/gi1/);
      });
    });

    describe('with its titles looked for right above it', () => {
      const HEADER = ['Device Name', 'Serial', 'Rack', 'Switch', 'Port'];
      const ASSET = ['core-01', 'C1', 'R9', 'sw-1', 'gi1/0/1'];
      const BLANK = ['', '', '', '', ''];
      const listOf = (names: string, second: string, fourth = 'Zone') => [[names, second, 'Notes', fourth, 'Room'],
        ...[1, 2].map((i) => [`web-0${i}`, second === 'S/N' ? `SN${i}` : 'Dell', `n${i}`, `z${i}`, `r${i}`])];
      const LISTS = [listOf('Hostname', 'S/N'), listOf('Hostname', 'Make')];

      /** Say that every row reported is in the list: what is left out then, the letters of the
       *  columns under a heading of the rows that joined, and the cells of the file. */
      async function joined(rows: string[][], merges: string[] = []) {
        const { result, unmount } = await loaded({ Sheet1: rows }, null, merges);
        while (result.current.conversion!.secondTableRow) act(() => result.current.addSecondTable());
        const { stripped, joinedHeadings } = result.current;
        const sent = (await uploaded(result.current)).rows.flat();
        unmount();
        return { stripped, headed: [...joinedHeadings.keys()].sort().map((c) => XLSX.utils.encode_col(c)).join(''), sent };
      }

      const PORTS = [['Device Name', 'Serial', 'Port 1', 'Port 2', 'Port 3'], ['core-01', 'C1', 'gi1/0/1', 'gi1/0/2', 'gi1/0/3']];
      it.each<[string, string[][], string[], string[][], string]>([
        ['DATA', [['', '', '', 'DATA', '']], ['D:E'], [HEADER, ASSET], 'DE'],
        ['MGMT', [['', '', '', 'MGMT', '']], ['D:E'], [HEADER, ASSET], 'DE'],
        ['SOURCE | DATA', [['SOURCE', '', '', 'DATA', '']], ['A:C', 'D:E'], [HEADER, ASSET], 'DE'],
        ['ASSET INFO | MGMT', [['ASSET INFO', '', '', 'MGMT', '']], ['A:C', 'D:E'], [HEADER, ASSET], 'DE'],
        ['DC1 | MGMT over Host | Switch | Port', [['DC1', 'MGMT', '', '', '']], ['B:C'],
          [['Host', 'Switch', 'Port', '', ''], ['core-01', 'sw-1', 'gi1/0/1', '', '']], 'BC'],
        ['DC1 | MGMT | DATA', [['DC1', '', 'MGMT', 'DATA', '']], ['A:B', 'D:E'], [HEADER, ASSET], 'CDE'],
        ['Server | Rack | DATA', [['Server', 'Rack', '', 'DATA', '']], ['D:E'], [HEADER, ASSET], 'DE'],
        ['DATA over switch names', [['', '', 'DATA', '', ''], ['', '', 'SW1', 'SW2', 'SW3']], ['C:E'], PORTS, 'CDE'],
        ['DATA over switch names with a label', [['', '', 'DATA', '', ''], ['Switch', '', 'SW1', 'SW2', 'SW3']], ['C:E'], PORTS, 'CDE'],
        ['DATA over switch names, a label in both rows', [['SOURCE', '', '', 'DATA', ''], ['Switch', '', '', 'SW1', 'SW2']], ['A:C', 'D:E'],
          [HEADER, ASSET], 'DE'],
      ])('keeps out what is under %s', async (_, titles, merged, table, columns) => {
        for (const list of LISTS) {
          for (const before of [[], [BLANK]]) {
            const at = list.length + before.length + 1;
            for (const merges of [[], merged.map((m) => m.replace(/[A-E]/g, (c) => c + at))]) {
              for (const after of [[], [BLANK]]) {
                const { headed, sent } = await joined([...list, ...before, ...titles, ...after, ...table], merges);
                expect(headed).toBe(columns);
                expect(sent).toEqual(expect.arrayContaining(['web-02', 'core-01']));
                expect(sent.filter((v) => /^gi1/.test(v))).toEqual([]);
              }
            }
          }
        }
      });

      it.each<[string, string[][][], string[][], string[]]>([
        ['DATA over a column of the list with a name like Switch Name', [listOf('Hostname', 'S/N', 'Switch Name'), listOf('Hostname', 'Make', 'Switch Name')],
          [['', '', '', 'DATA', ''], ['Switch', '', '', 'SW1', 'SW2']], ['Switch Name', 'Room']],
        ['a title with other words, a label and a number in its row', [LISTS[1]],
          [['NAP11', '', 'NAP7', 'Data connections to switch', '']], ['Zone', 'Room']],
        ['DATA in a row with every cell filled', [LISTS[1]], [['NAP11', 'SITE', 'NAP7', 'NAP8', 'DATA']], ['Room']],
        ['DATA over switch names, in a list with its names under Server', [listOf('Server', 'Make')],
          [['', '', 'DATA', '', ''], ['', '', 'SW1', 'SW2', 'SW3']], ['Notes', 'Zone', 'Room']],
      ])('keeps out what is under %s', async (_, lists, titles, columns) => {
        for (const list of lists) {
          const { stripped, sent } = await joined([...list, ...titles, HEADER, ASSET]);
          expect(stripped).toEqual(columns);
          expect(sent).toContain('core-01');
          expect(sent).not.toContain('gi1/0/1');
        }
      });

      it.each<[string, string[], string[], string[]]>([
        ['DC1 | … | DATA, serials in column A', ['Serial Number', 'Asset Name'], ['DC1', '', '', 'DATA', ''], ['A:C', 'D:E']],
        ['DC1 | … | Mgmt, serials in column A', ['Serial Number', 'Asset Name'], ['DC1', '', '', 'Mgmt', ''], ['A:C', 'D:E']],
        ['DC1 | … | DATA, serials in column B', ['Hostname', 'S/N'], ['', 'DC1', '', 'DATA', ''], ['B:C', 'D:E']],
        ['DC1 | … | MGMT, serials in column B', ['Hostname', 'S/N'], ['', 'DC1', '', 'MGMT', ''], ['B:C', 'D:E']],
        ['DC1 | NAP7 | DATA, serials in column B', ['Hostname', 'S/N'], ['', 'DC1', 'NAP7', 'DATA', ''], ['D:E']],
      ])('keeps out what is under a title with a number right over the serials beside it: %s', async (_, lead, titles, merged) => {
        for (const merges of [[], merged.map((m) => m.replace(/[A-E]/g, '$&4'))]) {
          const { stripped, sent } = await joined([[...lead, 'Notes', 'Zone', 'Room'], ['X1', 'X2', 'n1', 'z1', 'r1'], ['X3', 'X4', 'n2', 'z2', 'r2'],
            titles, HEADER, ASSET], merges);
          expect(stripped).toEqual(['Zone', 'Room']);
          expect(sent).toContain('core-01');
          expect(sent.filter((v) => /^(sw-1|gi1)/.test(v))).toEqual([]);
        }
      });

      const SECTION = [['Device Name', 'Serial', 'Rack', 'Hall', 'Floor'], ['core-01', 'C1', 'R9', 'h9', 'f9']];
      const wide = (serial: string, second = 'S/N') => [['Hostname', second, 'Notes', 'Zone', 'Room', 'Team'],
        ['web-01', 'SN1', 'n1', 'z1', 'r1', 't1'], ['web-02', serial, 'n2', 'z2', 'r2', 't2']];
      const FIVE = [...LISTS[0].slice(0, 2), ['web-02', '', 'n2', 'z2', 'r2', 'see below']];
      it.each<[string, string[][], string[][], string[][]]>([
        ['the last asset has no serial', wide(''), [], []],
        ['its serial is TBD', wide('TBD'), [], []],
        ['the list has no serials', wide('Dell', 'Make'), [], []],
        ['a blank row is above the title', wide(''), [BLANK], []],
        ['a blank row is under the title', wide(''), [], [BLANK]],
        ['blank rows are around the title', wide(''), [BLANK], [BLANK]],
        ['the last asset has a remark after the last column', FIVE, [], []],
        ['the list ends in a total', [...wide('SN2'), ['Total', '', '', '', '', '', '', '42']], [], []],
      ])('keeps every column under a section title over the whole of a narrower table: %s', async (_, list, before, after) => {
        for (const title of ['Management servers', 'Data Hall 2', 'IP phones', 'MGMT switches']) {
          const at = list.length + before.length + 1;
          const { stripped, sent } = await joined([...list, ...before, [title], ...after, ...SECTION], [`A${at}:E${at}`]);
          expect(stripped).toEqual([]);
          expect(sent).toEqual(expect.arrayContaining(['n1', 'z1', 'r1', 'core-01', 'R9', 'h9', 'f9']));
        }
      });

      it.each(['Management servers', 'Data Hall 2', 'IP phones'])('keeps every column under a section title over a table that starts in column B: %s', async (title) => {
        for (const merges of [[], ['B4:F4']]) {
          const { stripped, sent } = await joined([...wide(''), ['', title], ...SECTION.map((r) => ['', ...r])], merges);
          expect(stripped).toEqual([]);
          expect(sent).toEqual(expect.arrayContaining(['z1', 't1', 'R9', 'h9', 'f9']));
        }
      });

      it.each<[string, string, number, string, string[]]>([
        ['MGMT over the last two of its columns', 'MGMT', 3, 'D4:E4', ['Hall', 'Floor']],
        ['MGMT over the first three', 'MGMT', 0, 'A4:C4', ['Device Name', 'Serial', 'Rack']],
        ['DATA from column A, over two columns of a table that starts in B', 'DATA', 0, 'A4:C4', ['Device Name', 'Serial']],
        ['DATA from column A, over the whole of a table that starts in B', 'DATA', 0, 'A4:F4', []],
      ])('holds back what a merged title does over the same table by itself: %s', async (name, title, at, merge, expected) => {
        const table = [[...Array<string>(at).fill(''), title], ...SECTION.map((r) => (name.endsWith('in B') ? ['', ...r] : r))];
        const alone = await loaded({ Sheet1: table }, null, [merge.replace(/4/g, '1')]);
        expect(alone.result.current.stripped).toEqual(expected);
        for (const list of [wide(''), wide('SN2'), wide('Dell', 'Make')]) {
          const { headed } = await joined([...list, ...table], [merge]);
          expect([...headed].map((c) => table[1][XLSX.utils.decode_col(c)]).filter(Boolean)).toEqual(expected);
        }
      });

      const lists = {
        D: [['Hostname', 'Make', 'Model', 'S/N', 'Notes'], ['web-01', 'Dell', 'R640', 'SN1', 'n1'], ['web-02', 'Dell', 'R640', 'SN2', 'n2']],
        C: [['Hostname', 'Make', 'S/N', 'Zone', 'Room'], ['web-01', 'Dell', 'SN1', 'z1', 'r1'], ['web-02', 'Dell', 'SN2', 'z2', 'r2']],
        B: LISTS[0],
        A: [['Serial Number', 'Asset Name', 'Notes', 'Zone', 'Room'], ['SN1', 'web-01', 'n1', 'z1', 'r1'], ['SN2', 'web-02', 'n2', 'z2', 'r2']],
      };
      it.each<[string, keyof typeof lists, string[], string]>([
        ['switch names, serials in column D', 'D', ['', '', '', 'SW1', 'SW2'], 'DE'],
        ['names like leaf-101, serials in column D', 'D', ['', '', '', 'leaf-101', 'leaf-102'], 'DE'],
        ['switch names from column C on, serials there', 'C', ['', '', 'SW1', 'SW2', 'SW3'], 'CDE'],
        ['Slot | S1 | … | SW1 | SW2, serials in column B', 'B', ['Slot', 'S1', '', 'SW1', 'SW2'], 'DE'],
        ['Row1 | … | SW1 | SW2, serials in column A', 'A', ['Row1', '', '', 'SW1', 'SW2'], 'DE'],
        ['just DC1, serials in column B', 'B', ['', 'DC1', '', '', ''], 'DE'],
      ])('keeps out what is under a title over a row with a number right over the serials: %s', async (_, list, under, columns) => {
        const title = ['', '', '', '', ''].map((v, c) => (c === XLSX.utils.decode_col(columns[0]) ? 'DATA' : v));
        for (const merges of [[], [`${columns[0]}4:E4`]]) {
          const { headed, sent } = await joined([...lists[list], title, under, ...PORTS], merges);
          expect(headed).toBe(columns);                        // the column of the serials is matched, and gets a line
          expect(sent).toContain('core-01');
          expect(sent).not.toContain('gi1/0/3');
        }
      });

      const UNTITLED = [['Device Name', 'Serial', 'Rack', 'Zone', 'Hall'], ['core-01', 'C1', 'R9', 'z9', 'h9']];

      it.each([['MGMT', 'mgmt0'], ['DATA', 'data0']])("keeps the columns next to the list's own merged %s heading", async (title, port) => {
        const { stripped, headed, sent } = await joined([['Hostname', 'S/N', 'Rack', title, '', 'Notes'],
          ...Array.from({ length: 20 }, (_, i) => [`web-${i + 1}`, `SN${i + 1}`, `R${i + 1}`, `sw-${i + 1}`, port, i < 19 ? `n${i + 1}` : '']),
          ...UNTITLED.map((r) => [...r, ''])], ['D1:E1']);
        expect(stripped).toEqual([title, 'Column E']);
        expect(headed).toBe('');
        expect(sent).toEqual(expect.arrayContaining(['Notes', 'n19', 'core-01']));
      });

      it.each(['Server', 'Device', 'Asset', 'System', 'Equipment', 'Asset Tag'])(
        'keeps every column of a list with its names under %s and no serials', async (names) => {
          for (const word of ['MGMT', 'Management switch', 'Data Domain 9800']) {
            for (const at of [3, 36]) {                        // four filled rows above the second header at the nearest
              const { stripped, sent } = await joined([[names, 'S/N', 'Role', 'Zone', ''],
                ...Array.from({ length: 40 }, (_, i) => [`web-${i}`, '', i === at ? word : 'App', `z${i}`, '']), ...UNTITLED]);
              expect(stripped).toEqual([]);
              expect(sent).toEqual(expect.arrayContaining([word, 'core-01']));
            }
          }
        });

      it('holds back what a word like MGMT reaches in one of the last three rows without a serial, but no column of the list alone', async () => {
        const rows = (serial: string) => [['Hostname', 'S/N', 'Role', 'Zone', 'Room', 'Team'],
          ['web-01', serial, 'Management switch', '', '', ''], ...['web-02', 'web-03'].map((n) => [n, '', 'App', 'z1', 'r1', 't1']),
          ...UNTITLED.map((r) => [...r.slice(0, 4), '', ''])];
        expect((await joined(rows(''))).stripped).toEqual(['Role', 'Zone']);
        expect((await joined(rows('SN1'))).stripped).toEqual([]);
      });

      it.each(['MGMT', 'DATA', 'IP'])('holds back what just %s reaches in one of the last three rows with a serial too', async (word) => {
        const rows = (at: number) => [['Hostname', 'S/N', 'Role', '', '', ''],
          ...[0, 1, 2, 3].map((i) => [`web-${i}`, `SN${i}`, i === at ? word : 'App', '', '', '']),
          ['Device Name', 'Serial', 'Rack', 'Zone', 'Hall', ''], ['core-01', 'C1', 'R9', 'z9', 'h9', '']];
        for (const at of [1, 2, 3]) expect((await joined(rows(at))).stripped).toEqual(['Role', 'Column D', 'Column E']);
        expect((await joined(rows(0))).stripped).toEqual([]);
      });
    });

    /** The heading stands over a column that has a name and values of its own in the first table. */
    const OVER_NOTES = withTable(['Device Name', 'Serial', 'DATA 1'], ['core-01', 'SN3', 'gi1/0/1']);

    it('keeps out a column that had a harmless name and values before', async () => {
      const { result } = await loaded(OVER_NOTES);
      expect(result.current.stripped).toEqual([]);
      act(() => result.current.addSecondTable());
      await expectOut(result.current, 'Notes', 'DATA 1', 'gi1/0/1', 'n1', 'n2');
    });

    it('saves it once a person matches it, and holds it back when they skip it again', async () => {
      const { result } = await loaded(OVER_NOTES);
      act(() => result.current.addSecondTable());
      act(() => result.current.setTarget(2, 'Data 1'));
      expect(result.current.stripped).toEqual([]);
      const { ft, rows } = await uploaded(result.current);
      expect(rows.map((r) => r[rows[0].indexOf('Data 1')])).toEqual(['Data 1', 'n1', 'n2', 'DATA 1', 'gi1/0/1']);
      expect(ft.matches!.columns.notes).toEqual({ header: 'Notes', target: 'data_1' });
      act(() => result.current.setTarget(2, ''));
      await expectOut(result.current, 'Notes', 'gi1/0/1', 'n1');
    });

    it('leaves a column that is matched with its match', async () => {
      const { result } = await loaded(OVER_NOTES);
      act(() => result.current.setTarget(2, 'Owner'));
      act(() => result.current.addSecondTable());
      expect(result.current.mapping[2]).toBe('Owner');
      const { rows } = await uploaded(result.current);
      expect(rows.map((r) => r[rows[0].indexOf('Owner')])).toEqual(['Owner', 'n1', 'n2', 'DATA 1', 'gi1/0/1']);
      act(() => result.current.setTarget(2, ''));
      await expectOut(result.current, 'Notes', 'gi1/0/1');
    });

    it('keeps it out of the next version too', async () => {
      const first = await loaded(OVER_NOTES);
      act(() => first.result.current.addSecondTable());
      const saved = first.result.current.upload()!.ft!.matches!;
      const { result } = await loaded({ Sheet1: [...FIRST, ['core-01', 'SN3', 'gi1/0/1']] }, saved);
      expect(result.current.autoMatched).toBe(true);
      await expectOut(result.current, 'Notes', 'gi1/0/1');
    });

    it('changes nothing for a row that has no such heading', async () => {
      const { result } = await loaded(withTable(['Device Name', 'Serial', 'Rack', 'Row'], ['core-01', 'SN3', 'R3', 'x1']));
      act(() => result.current.addSecondTable());
      expect(result.current.stripped).toEqual([]);
      expect(result.current.columns.some((c) => c.wasStripped)).toBe(false);
      const { ft, rows } = await uploaded(result.current);
      expect(rows[0]).toEqual(['Serial Number', 'Asset Name', 'Notes', 'Column D']);
      expect(rows.slice(1).map((r) => r.slice(2))).toEqual([['n1', ''], ['n2', ''], ['Rack', 'Row'], ['R3', 'x1']]);
      expect(ft.matches!.columns['column d']).toEqual({ header: 'Column D', target: null });
    });
  });

  describe('with addresses in a column that has a harmless name and many other values', () => {
    const ADDRESSES = ['10.9.0.1', '10.9.0.2'];
    const MANY = Array.from({ length: 40 }, (_, i) => [`web-${i}`, `SN${i}`, `n${i}`]);
    /** The second table's header is row 42. */
    const LONG = [['Hostname', 'S/N', 'Notes'], ...MANY,
      ['Device Name', 'Serial', 'Rack'], ['core-01', 'C1', ADDRESSES[0]], ['core-02', 'C2', ADDRESSES[1]]];
    async function expectHeldBack(convert: Convert, ...assets: string[]) {
      expect(convert.stripped).toEqual(['Notes']);
      const { ft, rows } = await uploaded(convert);
      expect(rows[0]).toEqual(['Serial Number', 'Asset Name']);
      expect(rows.flat()).toEqual(expect.arrayContaining(assets));
      expect(JSON.stringify([rows, ft])).not.toContain('10.9.0');
      expect(ft.matches!.columns.notes).toEqual({ header: 'Notes', target: null, stripped: true });
    }

    it('holds the column back, by the values of that table alone', async () => {
      const { result } = await loaded({ Sheet1: LONG });
      expect(result.current.stripped).toEqual([]);
      act(() => result.current.addSecondTable());
      expect(result.current.columns[2].ipValues).toBe(false);
      await expectHeldBack(result.current, 'web-39', 'core-02');
    });

    it('holds it back from the table on that has them, and through the next one', async () => {
      const { result } = await loaded({ Sheet1: [...LONG.slice(0, 41), ['Host name', 'Serial', 'Rack'], ['db-01', 'D1', 'x1'],
        ...LONG.slice(41), ['Server name', 'Serial', 'Rack'], ['app-01', 'A1', '10.9.0.3']] });
      act(() => result.current.addSecondTable());
      expect(result.current.stripped).toEqual([]);
      expect((await uploaded(result.current)).rows.flat()).toContain('n39');
      act(() => result.current.addSecondTable());
      await expectHeldBack(result.current, 'db-01', 'core-02');
      act(() => result.current.addSecondTable());
      expect(result.current.conversion?.secondTableRow).toBeNull();
      await expectHeldBack(result.current, 'db-01', 'core-02', 'app-01');
      expect([...result.current.joinedIps]).toEqual([[2, 44]]);
    });

    it('leaves it with its match, and holds it back once it is skipped', async () => {
      const { result } = await loaded({ Sheet1: LONG });
      act(() => result.current.setTarget(2, 'Owner'));
      act(() => result.current.addSecondTable());
      expect(result.current.mapping[2]).toBe('Owner');
      expect([...result.current.joinedIps]).toEqual([[2, 42]]);
      const { ft, rows } = await uploaded(result.current);
      expect(rows.map((r) => r[2]).slice(-3)).toEqual(['Rack', ...ADDRESSES]);
      expect(ft.matches!.columns.notes).toEqual({ header: 'Notes', target: 'owner' });
      act(() => result.current.setTarget(2, ''));
      await expectHeldBack(result.current, 'core-02');
    });

    it('leaves racks whose names look like addresses with their match', async () => {
      const racks = LONG.map((r, i) => [r[0], r[1], i ? r[2].replace('10.9.0.', '14.2.3.1') : 'Rack']);
      const { result } = await loaded({ Sheet1: racks });
      act(() => result.current.addSecondTable());
      expect(result.current.mapping[2]).toBe('Source Rack');
      expect(result.current.stripped).toEqual([]);
      const { rows } = await uploaded(result.current);
      expect(rows.map((r) => r[rows[0].indexOf('Source Rack')]).slice(-2)).toEqual(['14.2.3.11', '14.2.3.12']);
    });

    it('keeps it out of the next version too, and is forgotten with another header row', async () => {
      const first = await loaded({ Sheet1: LONG });
      act(() => first.result.current.addSecondTable());
      const saved = first.result.current.upload()!.ft!.matches!;
      const { result } = await loaded({ Sheet1: LONG.filter((_, i) => i !== 41) }, saved);
      expect(result.current.autoMatched).toBe(true);
      await expectHeldBack(result.current, 'web-39', 'core-02');

      act(() => first.result.current.changeHeaderRow('2'));
      expect(first.result.current.joinedIps.size).toBe(0);
    });
  });

  describe('with a column that looked like addresses until its rows joined the list', () => {
    const ADDRESSES = ['10.9.0.1', '10.9.0.2'];
    /** `Console` is held back at first. Rows 4 and 8 start other tables, which have ordinary text in it. */
    const DILUTED = [
      ['Hostname', 'S/N', 'Console'],
      ['web-01', 'SN1', ADDRESSES[0]],
      ['web-02', 'SN2', ADDRESSES[1]],
      ['Device Name', 'Serial', 'Rack'],
      ['core-01', 'SN3', 'x1'],
      ['core-02', 'SN4', 'x2'],
      ['core-03', 'SN5', 'x3'],
      ['Host name', 'Serial', 'Rack'],
      ['core-04', 'SN6', 'x4'],
      ['core-05', 'SN7', 'x5'],
    ];
    /** The assets that are in the file, and nothing of Console, in it or in what goes up with it. */
    async function expectHeldBack(convert: Convert, ...assets: string[]) {
      expect(convert.stripped).toEqual(['Console']);
      const { ft, rows } = await uploaded(convert);
      expect(rows[0]).toEqual(['Serial Number', 'Asset Name']);
      expect(rows.flat()).toEqual(expect.arrayContaining(assets));
      for (const value of [...ADDRESSES, 'x1', 'x4']) expect(rows.flat()).not.toContain(value);
      expect(JSON.stringify(ft)).not.toContain('10.9.0');
      expect(ft.matches!.columns.console).toEqual({ header: 'Console', target: null, stripped: true });
    }

    it('keeps it out, after one table and after the next', async () => {
      const { result } = await loaded({ Sheet1: DILUTED });
      await expectHeldBack(result.current, 'web-02');
      act(() => result.current.addSecondTable());
      expect(result.current.columns[2].ipValues).toBe(true);           // still, though most of it is other text now
      await expectHeldBack(result.current, 'web-02', 'core-03');
      act(() => result.current.addSecondTable());
      expect(result.current.conversion?.secondTableRow).toBeNull();
      await expectHeldBack(result.current, 'web-02', 'core-03', 'core-05');
    });

    it('keeps it out when it looked like addresses only between two tables', async () => {
      const rows = DILUTED.map((r, i) => [r[0], r[1], ['Console', '', '', 'Rack', ...ADDRESSES, '', 'Rack', 'x4', 'x5'][i]]);
      const { result } = await loaded({ Sheet1: rows });
      expect(result.current.stripped).toEqual([]);
      act(() => result.current.addSecondTable());
      await expectHeldBack(result.current, 'core-03');
      act(() => result.current.addSecondTable());
      expect(result.current.columns[2].ipValues).toBe(true);           // still, though most of it is other text now
      await expectHeldBack(result.current, 'core-03', 'core-05');
    });

    it('keeps it out of the next version too', async () => {
      const first = await loaded({ Sheet1: DILUTED });
      act(() => first.result.current.addSecondTable());
      const saved = first.result.current.upload()!.ft!.matches!;
      const { result } = await loaded({ Sheet1: [DILUTED[0], ['web-01', 'SN1', 'x1'], ['web-02', 'SN2', 'x4']] }, saved);
      expect(result.current.autoMatched).toBe(true);
      await expectHeldBack(result.current, 'web-02');
    });

    it('saves it once a person matches it, before or after', async () => {
      const { result } = await loaded({ Sheet1: DILUTED });
      act(() => result.current.addSecondTable());
      act(() => result.current.setTarget(2, 'Owner'));
      expect(result.current.stripped).toEqual([]);
      const { ft, rows } = await uploaded(result.current);
      expect(rows.map((r) => r[2]).slice(0, 5)).toEqual(['Owner', ...ADDRESSES, 'Rack', 'x1']);
      expect(ft.matches!.columns.console).toEqual({ header: 'Console', target: 'owner' });

      act(() => result.current.addSecondTable());
      expect((await uploaded(result.current)).rows.flat()).toContain('x5');
      act(() => result.current.setTarget(2, ''));
      await expectHeldBack(result.current, 'core-05');
    });

    /** The same columns with nothing in them that looks like an address. */
    const PLAIN = DILUTED.map((r, i) => (i === 1 || i === 2 ? [r[0], r[1], `plain-${i}`] : r));

    it.each<[string, (convert: Convert) => unknown]>([
      ['file', (c) => c.onFile(workbookFile({ Sheet1: PLAIN }))],
      ['sheet', (c) => c.pickSheet('Plain')],
      ['header row', (c) => c.changeHeaderRow('4')],
    ])('starts over with another %s', async (_, change) => {
      const { result } = await loaded({ Sheet1: DILUTED, Plain: PLAIN });
      act(() => result.current.addSecondTable());
      expect(result.current.stripped).toEqual(['Console']);
      await act(async () => { await change(result.current); });
      expect(result.current.stripped).toEqual([]);
      expect(result.current.columns.some((c) => c.wasStripped)).toBe(false);
    });
  });
});
