// @vitest-environment jsdom
/**
 * FtMatchPanel — the match step of every page that takes a raw F-T, on the
 * real hook: what each row says happens to a column, and the lines that say
 * why the step is there. What a row says is held against the workbook that
 * upload() writes.
 */
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import * as XLSX from 'xlsx';
import { afterEach, beforeAll, describe, expect, it } from 'vitest';

import type { FtMatches, MoveAssetTemplateColumn } from '../../lib/api';
import { readWorkbook } from '../../lib/ftConvert';
import { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import FtMatchPanel from './FtMatchPanel';

const HEADERS = ['Serial Number', 'Asset Name', 'Asset Make', 'Asset Model', 'RFID Tag',
  'Priority', 'Disposition', 'Owner', 'Source Pod', 'Source Rack', 'Source RU',
  'Source Position', 'Destination Pod', 'Destination Rack', 'Destination RU',
  'Destination Position', 'Data 1', 'Data 2', 'Data 3', 'Data 4', 'Data 5', 'Data 6',
  'Mgmt 1', 'Mgmt 2', 'Vendor Involvement'];
const TEMPLATE: MoveAssetTemplateColumn[] = HEADERS.map((header, i) => ({
  header, field: header.toLowerCase().replace(/ /g, '_'), aliases: [header.toLowerCase()],
  required: i === 0, accepts: 'x', example: '',
}));
const PORTS = HEADERS.filter((h) => /^(Data|Mgmt)/.test(h));

beforeAll(() => {
  if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};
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
afterEach(cleanup);

type Sheets = Record<string, string[][]>;

function workbookFile(sheets: Sheets): File {
  const wb = XLSX.utils.book_new();
  for (const [n, aoa] of Object.entries(sheets)) XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(aoa), n);
  return new File([XLSX.write(wb, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer], 'Acme FT.xlsx');
}

let convert: ReturnType<typeof useRawFtConvert>;

function Harness({ saved }: { saved: FtMatches | null }) {
  convert = useRawFtConvert(TEMPLATE, saved);
  return convert.sheet && <FtMatchPanel convert={convert} template={TEMPLATE} />;
}

/** Read a file on a move with these saved matches, and show its match step. */
async function open(sheets: Sheets | string[][], saved: FtMatches | null = null) {
  cleanup();
  render(<Harness saved={saved} />);
  await act(async () => { await convert.onFile(workbookFile(Array.isArray(sheets) ? { 'F-T': sheets } : sheets)); });
  await screen.findByRole('table', { name: 'Column matches' });
}

const table = () => screen.getByRole('table', { name: 'Column matches' });
const bodyRows = () => within(table()).getAllByRole('row').slice(1);
/** The client's columns, in the order they are shown. */
const shown = () => bodyRows().map((r) => r.querySelector('td')!.textContent);
const rowOf = (header: string) => within(table()).getByText(header).closest('tr') as HTMLElement;
const chipsOf = (header: string) => [...rowOf(header).querySelectorAll('.chip')].map((c) => c.textContent);
const comboOf = (header: string) => screen.getByLabelText(`Our column for ${header}`) as HTMLInputElement;
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
/** The lines between the fields and the table. */
const lines = () => [...document.querySelectorAll('.set-note')].map((p) => p.textContent)
  .filter((t) => !/columns matched$/.test(t!));

function optionsOf(header: string): string[] {
  fireEvent.focus(comboOf(header));
  const labels = [...document.querySelectorAll('.combo-menu button')].map((b) => b.textContent ?? '');
  fireEvent.keyDown(comboOf(header), { key: 'Escape' });
  return labels;
}

function pick(header: string, target: string) {
  fireEvent.focus(comboOf(header));
  fireEvent.mouseDown(within(document.querySelector('.combo-menu') as HTMLElement).getByText(target));
}

/** The workbook that upload() writes, as the importer reads it. */
async function written(): Promise<string[][]> {
  return readWorkbook(await convert.upload()!.file.arrayBuffer())[0].rows;
}

/** Match a file by hand, and give what the move then remembers. */
async function remember(sheets: Sheets | string[][], picks: Record<string, string> = {}): Promise<FtMatches> {
  await open(sheets);
  for (const [theirs, target] of Object.entries(picks)) pick(theirs, target);
  return convert.upload()!.ft!.matches!;
}

/** Each value says which column it is from. */
const LIST = [
  ['Hostname', 'S/N', 'Future Rack', 'Notes', 'DATA 1', 'iDRAC IP', 'Console'],
  ['web-01', 'SN1', 'R1', 'keep-1', 'gi1/0/1', '10.0.0.1', '10.9.0.1'],
  ['web-02', 'SN2', 'R2', 'keep-2', 'gi1/0/2', '10.0.0.2', '10.9.0.2'],
];
/** A row with another value in one place (-1: the last). */
const put = (row: string[], at: number, value: string) => {
  const next = [...row];
  next[at < 0 ? row.length + at : at] = value;
  return next;
};
/** The same columns with one more, or without some. */
const plus = (rows: string[][], ...column: string[]) => rows.map((r, i) => [...r, column[i] ?? '']);
const without = (rows: string[][], ...headers: string[]) => rows.map((r) => r.filter((_, i) => !headers.includes(rows[0][i])));

describe('the markers', () => {
  it('say what happens to each column of a first F-T', async () => {
    await open(LIST);
    expect(shown()).toEqual(LIST[0]);
    expect(Object.fromEntries(LIST[0].map((h) => [h, chipsOf(h)]))).toEqual({
      Hostname: ['Suggested'], 'S/N': ['Suggested'], 'Future Rack': ['Suggested'], Notes: ['Kept as extra'],
      'DATA 1': ['Not saved'], 'iDRAC IP': ['Not saved'], Console: ['Not saved'],
    });
    expect(comboOf('Future Rack').value).toBe('Destination Rack');
    expect(screen.getByText('3 of 7 columns matched')).toBeTruthy();
    expect(lines()).toEqual([]);
  });

  it('have the colors of their kind', async () => {
    const saved = await remember(LIST);
    await open(plus(LIST, 'Building', 'b-1', 'b-2', 'Make'), saved);
    const tone = (header: string, text: string) => within(rowOf(header)).getByText(text).className;
    expect(tone('Hostname', 'Remembered')).toBe('chip c-green');
    expect(tone('Building', 'New')).toBe('chip c-amber');
    expect(tone('Notes', 'Kept as extra')).toBe('chip c-slate');
    expect(tone('DATA 1', 'Not saved')).toBe('chip c-slate');
    await open(LIST);
    expect(tone('Hostname', 'Suggested')).toBe('chip c-blue');
  });

  it('name no one for a match a person made, until it is the one from before again', async () => {
    await open(LIST);
    pick('Hostname', 'Owner');
    expect(chipsOf('Hostname')).toEqual([]);
    pick('Hostname', 'Skip');
    expect(chipsOf('Hostname')).toEqual(['Kept as extra']);
    pick('Hostname', 'Asset Name');
    expect(chipsOf('Hostname')).toEqual(['Suggested']);
    pick('DATA 1', 'Data 2');
    expect(chipsOf('DATA 1')).toEqual([]);
  });

  it('show an IP column as Stripped, with nothing to pick', async () => {
    await open(LIST);
    expect(within(rowOf('iDRAC IP')).queryByRole('combobox')).toBeNull();
    expect(within(rowOf('iDRAC IP')).getByText('Stripped')).toBeTruthy();
    expect(within(table()).getAllByText('Stripped')).toHaveLength(1);
  });

  it('put New before the suggestion or the skip of a column the move has not had', async () => {
    const saved = await remember(LIST);
    const v2 = plus(plus(plus(LIST, 'Building', 'b-1', 'b-2'), 'Make', 'Dell', 'HP'), 'BMC IP', '10.8.0.1', '10.8.0.2');
    await open(v2, saved);
    expect(chipsOf('Building')).toEqual(['New', 'Kept as extra']);
    expect(chipsOf('Make')).toEqual(['New', 'Suggested']);
    expect(chipsOf('BMC IP')).toEqual(['New', 'Not saved']);
    expect(chipsOf('Hostname')).toEqual(['Remembered']);
    expect(chipsOf('Notes')).toEqual(['Kept as extra']);
  });

  it('call a column spelled like ours Suggested, with nothing saved and with matches saved', async () => {
    const v1 = [['Asset Name', 'S/N'], ['web-01', 'SN1']];
    await open(v1);
    expect(chipsOf('Asset Name')).toEqual(['Suggested']);
    await open(v1, await remember(v1));
    expect(chipsOf('Asset Name')).toEqual(['Suggested']);
    expect(chipsOf('S/N')).toEqual(['Remembered']);
  });
});

describe('the pickers', () => {
  it('offer Skip, and the targets no other column has', async () => {
    await open(LIST);
    expect(optionsOf('Notes')[0]).toBe('Skip');
    expect(optionsOf('Notes')).toContain('Owner');
    expect(optionsOf('Notes')).not.toContain('Asset Name');
    pick('Hostname', 'Skip');
    expect(optionsOf('Notes')).toContain('Asset Name');
  });

  it('offer only Data and Mgmt for a port column, and everything for a column of addresses', async () => {
    await open(LIST);
    expect(optionsOf('DATA 1')).toEqual(['Skip', ...PORTS]);
    expect(optionsOf('Console')).toContain('Owner');
  });

  it('Clear all skips every column, and Use suggestions brings back what the step opened with', async () => {
    const saved = await remember(LIST, { Notes: 'Owner' });
    await open(LIST, saved);
    click('Clear all');
    expect(screen.getByText('0 of 7 columns matched')).toBeTruthy();
    expect(chipsOf('Notes')).toEqual(['Kept as extra']);
    click('Use suggestions');
    expect(comboOf('Notes').value).toBe('Owner');
    expect(chipsOf('Notes')).toEqual(['Remembered']);
  });
});

describe('the order', () => {
  it('has the columns that need a look first, then the new ones, then the rest as the client has them', async () => {
    const v1 = plus(LIST, 'Site contact', 'Ann', 'Bo');
    const saved = await remember(v1, { 'Site contact': 'Owner' });
    const v2 = [
      ['Building', ...v1[0], 'Floor'],
      ['b-1', ...put(v1[1], -1, '10.7.0.1'), 'f-1'],
      ['b-2', ...put(v1[2], -1, '10.7.0.2'), 'f-2'],
    ];
    await open(v2, saved);
    expect(shown()).toEqual(['Site contact', 'Building', 'Floor', ...LIST[0]]);
    pick('Site contact', 'Skip');
    pick('Building', 'Disposition');
    expect(shown()).toEqual(['Site contact', 'Building', 'Floor', ...LIST[0]]);      // rows don't move under a person
  });

  it('has the ports first in a file in our template', async () => {
    await open([HEADERS, HEADERS.map((h) => `${h} value`)]);
    expect(convert.ready).toBe('cables');
    expect(shown()).toEqual([...PORTS, ...HEADERS.filter((h) => !PORTS.includes(h))]);
    expect(chipsOf('Data 1')).toEqual(['Not saved']);
  });
});

describe('why the step is there', () => {
  it('names what was matched last time and is not in this file', async () => {
    const saved = await remember(LIST);
    await open(without(LIST, 'Future Rack'), saved);
    expect(lines()).toEqual(["Future Rack was matched to Destination Rack last time and isn't in this file."]);
  });

  it('names a matched column that is mostly addresses, a remembered match or one made here', async () => {
    const saved = await remember(LIST);
    const addresses = LIST.map((r, i) => (i ? put(r, 0, `10.5.0.${i}`) : r));
    await open(addresses, saved);
    const line = "Hostname is mostly IP addresses and is matched to Asset Name. Skip it if they shouldn't be saved.";
    expect(convert.needsMatch).toBe(true);
    expect(lines()).toEqual([line]);
    pick('Hostname', 'Skip');
    expect(lines()).toEqual([]);
    expect(chipsOf('Hostname')).toEqual(['Not saved']);

    pick('Console', 'Source Pod');
    expect(lines()).toEqual(["Console is mostly IP addresses and is matched to Source Pod. Skip it if they shouldn't be saved."]);
    pick('Console', 'Source Rack');          // racks can be named like addresses
    expect(lines()).toEqual([]);
  });

  it('says nothing of addresses in a port column: matching it was a choice to save them', async () => {
    await open(LIST.map((r, i) => (i ? put(r, 4, `10.6.0.${i}`) : r)));
    pick('DATA 1', 'Data 1');
    expect(lines()).toEqual([]);
    expect((await written()).flat()).toContain('10.6.0.1');
  });

  it('names a matched column under a DATA, MGMT or IP heading, unless it goes to Data or Mgmt', async () => {
    const under = [['', '', 'MGMT', ''], ['Hostname', 'S/N', 'Switch', 'Port'], ['web-01', 'SN1', 'sw-1', 'gi-1'], ['web-02', 'SN2', 'sw-2', 'gi-2']];
    const saved = await remember(under, { Switch: 'Owner', Port: 'Mgmt 1' });
    const line = "Switch is under a DATA, MGMT or IP heading and is matched to Owner. Skip it if it shouldn't be saved.";
    expect(lines()).toEqual([line]);
    await open(under, saved);
    expect(convert.needsMatch).toBe(true);
    expect(lines()).toEqual([line]);
    expect(shown()[0]).toBe('Switch');
    pick('Switch', 'Mgmt 2');
    expect(lines()).toEqual([]);
  });

  it('names a remembered match on a column with no heading, but not one made here', async () => {
    const unnamed = [['Hostname', 'S/N', ''], ['web-01', 'SN1', 'R1'], ['web-02', 'SN2', 'R2']];
    const saved = await remember(unnamed, { 'Column C': 'Destination Rack' });
    expect(lines()).toEqual([]);
    await open(unnamed, saved);
    expect(convert.needsMatch).toBe(true);
    expect(lines()).toEqual(["Column C has no heading in the file. Check that it's still Destination Rack."]);
    pick('Column C', 'Source Rack');
    expect(lines()).toEqual([]);
  });

  it('names the sheets when more than one could be the list, under the Sheet field', async () => {
    const saved = await remember({ New: LIST });
    await open({ New: LIST, Old: LIST, Cover: [['Acme']] }, saved);
    const line = screen.getByText('More than one sheet could be the list: New, Old. Check that the right one is picked.');
    expect(screen.getByLabelText('Sheet').compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(line.compareDocumentPosition(table()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe('the sheet and header row', () => {
  it('are picked here too, and what was matched before is gone', async () => {
    await open({ First: [['Alpha', 'Beta'], ['a1', 'b1'], ['a2', 'b2']], Second: LIST });
    pick('Alpha', 'Owner');
    fireEvent.focus(screen.getByLabelText('Sheet'));
    fireEvent.mouseDown(within(document.querySelector('.combo-menu') as HTMLElement).getByText('Second'));
    expect(shown()).toEqual(LIST[0]);
    expect(comboOf('Hostname').value).toBe('Asset Name');
    const header = screen.getByLabelText('Header row') as HTMLInputElement;
    fireEvent.change(header, { target: { value: '2' } });
    expect(shown()).toEqual(LIST[1]);
    fireEvent.change(header, { target: { value: '' } });
    expect(shown()).toEqual(LIST[1]);
    fireEvent.blur(header);
    expect(header.value).toBe('2');
  });

  it('has no Sheet field for a file with one sheet', async () => {
    await open(LIST);
    expect(screen.queryByLabelText('Sheet')).toBeNull();
    expect((screen.getByLabelText('Header row') as HTMLInputElement).value).toBe('1');
  });
});

describe('a second table', () => {
  /** The line about a matched column with a heading like that in the rows that joined. */
  const headed = (theirs: string, row: number, target: string) =>
    `${theirs} has a DATA, MGMT or IP heading in row ${row} and is matched to ${target}. Skip it if it shouldn't be saved.`;

  it('is named with what is in its first row, and read on from there when a person says so', async () => {
    await open([...without(LIST, 'iDRAC IP', 'Console', 'DATA 1'), [],
      ['Device Name', 'Serial', 'Rack', 'Notes'], ['core-01', 'SN3', 'R3', 'keep-3']]);
    expect(lines()).toEqual([
      "Row 5 starts another table. Rows from there on aren't included.",
      'Row 5: Device Name · Serial · Rack · Notes',
    ]);
    expect((await written()).flat()).not.toContain('core-01');
    pick('Notes', 'Owner');
    click('Row 5 is part of this list');
    expect(lines()).toEqual([]);
    expect(screen.queryByRole('button', { name: /part of this list/ })).toBeNull();
    expect(comboOf('Notes').value).toBe('Owner');
    expect((await written()).flat()).toContain('core-01');
  });

  it('is named with its titles and its header when it has both', async () => {
    await open([...LIST, [], ['DATA', '', 'MGMT'], ['Device Name', 'Switch', 'Port'], ['core-01', 'x', 'y']]);
    expect(lines()).toEqual([
      "Row 5 starts another table. Rows from there on aren't included.",
      'Row 5: DATA · MGMT',
      'Row 6: Device Name · Switch · Port',
    ]);
    click('Rows 5 and 6 are part of this list');
    // DATA is typed over the first two columns, MGMT over the third
    expect(lines()).toEqual([['Hostname', 'Asset Name'], ['S/N', 'Serial Number'], ['Future Rack', 'Destination Rack']].map(
      ([theirs, target]) => headed(theirs, 5, target)));
  });

  it('names a matched column with a DATA, MGMT or IP heading of its own in there, unless it goes to Data or Mgmt', async () => {
    await open([['Hostname', 'S/N', 'Rack', 'Notes'], ['web-01', 'SN1', 'R1', 'n1'], ['web-02', 'SN2', 'R2', 'n2'],
      ['Device Name', 'Serial', 'DATA 1', 'iDRAC IP'], ['core-01', 'SN3', 'gi1/0/1', '10.0.0.1']]);
    expect(comboOf('Rack').value).toBe('Source Rack');
    click('Row 4 is part of this list');
    expect(comboOf('Rack').value).toBe('Source Rack');
    expect(chipsOf('Rack')).toEqual(['Suggested']);
    expect(lines()).toEqual([headed('Rack', 4, 'Source Rack')]);
    expect((await written()).flat()).toContain('gi1/0/1');

    pick('Rack', 'Skip');
    expect(lines()).toEqual([]);
    expect(chipsOf('Rack')).toEqual(['Not saved']);
    expect((await written()).flat()).not.toContain('gi1/0/1');
    pick('Rack', 'Data 1');
    expect(lines()).toEqual([]);
    pick('Rack', 'Skip');
    pick('Notes', 'Owner');                  // a match made after the click
    expect(lines()).toEqual([headed('Notes', 4, 'Owner')]);
  });

  it('names it with the row of its heading, for a match from last time too, and no longer in another file', async () => {
    const saved = await remember(without(LIST, 'DATA 1', 'iDRAC IP', 'Console'), { Notes: 'Owner' });
    const v2 = [...without(LIST, 'DATA 1', 'iDRAC IP', 'Console'), [], ['', '', '', 'MGMT'], ['Device Name', 'Serial', 'Rack', 'Port'],
      ['core-01', 'SN3', 'R3', 'gi1/0/1'], ['Host name', 'Serial', 'Rack', 'DATA 2'], ['core-02', 'SN4', 'R4', 'gi1/0/2']];
    await open(v2, saved);
    click('Rows 5 and 6 are part of this list');
    expect(chipsOf('Notes')).toEqual(['Remembered']);
    expect(lines()[0]).toBe(headed('Notes', 5, 'Owner'));
    click('Row 8 is part of this list');
    expect(lines()).toEqual([headed('Notes', 5, 'Owner')]);
    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '1' } });
    expect(comboOf('Notes').value).toBe('Owner');
    expect(lines().filter((l) => l!.startsWith('Notes'))).toEqual([]);
  });

  describe('with addresses in a column that has a harmless name', () => {
    const fromRow = (theirs: string, row: number, target: string) =>
      `${theirs} is mostly IP addresses from row ${row} on and is matched to ${target}. Skip it if they shouldn't be saved.`;
    /** Four assets, and a second table with its header on row 6. */
    const listOf = (header: string, heading: string, ips: string[], first = ['a', 'b', 'c', 'd']) => [
      ['Hostname', 'S/N', header], ...first.map((v, i) => [`web-0${i}`, `SN${i}`, v]),
      ['Device Name', 'Serial', heading], ...ips.map((ip, i) => [`core-0${i}`, `C${i}`, ip])];
    const IPS = ['10.9.0.1', '10.9.0.2'];

    it('names the column when it is matched, before or after, and not once it is skipped', async () => {
      await open(listOf('Notes', 'Rack', IPS));
      click('Row 6 is part of this list');
      expect(lines()).toEqual([]);
      expect(chipsOf('Notes')).toEqual(['Not saved']);
      expect((await written()).flat().join()).not.toContain('10.9.0');
      pick('Notes', 'Owner');
      expect(lines()).toEqual([fromRow('Notes', 6, 'Owner')]);
      expect((await written()).flat()).toContain('10.9.0.2');
      pick('Notes', 'Data 1');
      expect(lines()).toEqual([fromRow('Notes', 6, 'Data 1')]);
      pick('Notes', 'Skip');
      expect(lines()).toEqual([]);

      await open(listOf('Notes', 'Rack', IPS), await remember(listOf('Notes', 'Rack', []).slice(0, 5), { Notes: 'Owner' }));
      expect(lines()).not.toContain(fromRow('Notes', 6, 'Owner'));
      click('Row 6 is part of this list');
      expect(chipsOf('Notes')).toEqual(['Remembered']);
      expect(lines()).toEqual([fromRow('Notes', 6, 'Owner')]);
    });

    it('says nothing of racks, nor of a port column', async () => {
      await open(listOf('Rack', 'Rack', ['14.2.3.10', '14.2.3.11']));
      click('Row 6 is part of this list');
      expect(comboOf('Rack').value).toBe('Source Rack');
      expect(lines()).toEqual([]);
      pick('Rack', 'Owner');
      expect(lines()).toEqual([fromRow('Rack', 6, 'Owner')]);

      await open(listOf('DATA 1', 'Rack', IPS));
      click('Row 6 is part of this list');
      pick('DATA 1', 'Data 1');
      expect(lines()).toEqual([]);
    });

    it('has one line for a column that has another about its addresses or its heading', async () => {
      await open(listOf('Notes', 'iDRAC IP', IPS));
      pick('Notes', 'Owner');
      click('Row 6 is part of this list');
      expect(lines()).toEqual([headed('Notes', 6, 'Owner')]);

      await open(listOf('Notes', 'Rack', IPS, ['a', '10.9.0.7', '10.9.0.8']));
      pick('Notes', 'Owner');
      const ofAll = "Notes is mostly IP addresses and is matched to Owner. Skip it if they shouldn't be saved.";
      expect(lines()).toContain(ofAll);
      click('Row 5 is part of this list');
      expect(lines()).toEqual([ofAll]);
    });
  });

  it('keeps the line about addresses, whatever other values join them, until the column is skipped or read again', async () => {
    const more = (name: string, n: number) => [[name, 'Serial', 'Rack'],
      ...Array.from({ length: n }, (_, i) => [`${name}-${i}`, `C${i}`, `x${i}`])];
    const ofAll = "Notes is mostly IP addresses and is matched to Owner. Skip it if they shouldn't be saved.";
    await open([['Hostname', 'S/N', 'Notes'], ['web-01', 'SN1', '10.9.0.1'], ['web-02', 'SN2', '10.9.0.2'],
      ...more('Device Name', 9), ...more('Host name', 9)]);
    pick('Notes', 'Owner');
    expect(lines()).toContain(ofAll);
    click('Row 4 is part of this list');
    expect(lines()[0]).toBe(ofAll);
    click('Row 14 is part of this list');
    expect(lines()).toEqual([ofAll]);
    expect((await written()).flat()).toContain('10.9.0.1');
    pick('Notes', 'Skip');
    expect(lines()).toEqual([]);
    expect(chipsOf('Notes')).toEqual(['Not saved']);

    fireEvent.change(screen.getByLabelText('Header row'), { target: { value: '4' } });
    pick('Rack', 'Owner');
    expect(lines()).not.toContain(ofAll.replace('Notes', 'Rack'));
  });

  it('says how to read a heading of two rows, and shows six cells at most', async () => {
    await open([LIST[0], ['Name', 'Serial', 'Rack', 'Model', 'Make', 'Host', 'Port'], ...LIST.slice(1)]);
    expect(lines()).toEqual([
      "Row 2 starts another table. Rows from there on aren't included.",
      'If the headings take two rows, set the header row to 2.',
      'Row 2: Name · Serial · Rack · Model · Make · Host · …',
    ]);
  });

  it('shows a column that is only in those rows as it was matched last time', async () => {
    const v1 = [['Hostname', 'S/N', 'Notes', ''], ['web-01', 'SN1', 'n1', 'Ann'], ['web-02', 'SN2', 'n2', 'Bo']];
    const saved = await remember(v1, { 'Column D': 'Owner' });
    const v2 = [v1[0], ['web-01', 'SN1', 'n1', ''], ['Device Name', 'Serial', 'Rack', ''], ['core-01', 'SN3', 'n3', 'Cy']];
    await open(v2, saved);
    expect(lines()).toContain("Column D was matched to Owner last time and isn't in this file.");
    click('Row 3 is part of this list');
    expect(lines()).toEqual(["Column D has no heading in the file. Check that it's still Owner."]);
    expect(shown()).toEqual(['Column D', 'Hostname', 'S/N', 'Notes']);
    expect(comboOf('Column D').value).toBe('Owner');
    expect(chipsOf('Column D')).toEqual(['Remembered']);

    // Owner given to another column first
    await open(v2, saved);
    pick('Notes', 'Owner');
    click('Row 3 is part of this list');
    expect(lines()).toEqual([]);
    expect(comboOf('Notes').value).toBe('Owner');
    expect(chipsOf('Column D')).toEqual(['New', 'Kept as extra']);
    click('Use suggestions');
    expect(chipsOf('Notes')).toEqual(['Kept as extra']);
    expect(chipsOf('Column D')).toEqual(['Remembered']);

    // one that nobody has seen before
    await open(v2, await remember(v1.map((r) => r.slice(0, 3))));
    click('Row 3 is part of this list');
    expect(chipsOf('Column D')).toEqual(['New', 'Kept as extra']);
    expect(shown()[0]).toBe('Column D');
  });

  it("doesn't confirm the next one with a double-click", async () => {
    const again = ['Device Name', 'Serial', 'Rack'];
    await open([...LIST, again, ['core-01', 'SN3', 'R3'], put(again, 0, 'Host name'), ['core-02', 'SN4', 'R4']]);
    await userEvent.dblClick(screen.getByRole('button', { name: 'Row 4 is part of this list' }));
    expect(screen.getByRole('button', { name: 'Row 6 is part of this list' })).toBeTruthy();
  });
});

describe('what a row says against the file', () => {
  const SHAPES: Record<string, { rows: string[][]; saved?: () => Promise<FtMatches> }> = {
    'a first F-T': { rows: LIST },
    'a later one, with columns that no longer look like addresses': {
      rows: LIST.map((r, i) => (i ? put(r, 6, `console-${i}`) : r)), saved: () => remember(LIST),
    },
    'one with titles over its columns': {
      rows: [['', '', '', '', 'DATA', '', ''], ...LIST.map((r, i) => (i ? r : put(put(r, 4, 'Switch'), 5, 'Port')))],
    },
    'one with a second table': {
      rows: [...LIST, [], ['Device Name', 'Serial', 'Rack', 'Zone'], ['core-01', 'SN3', 'R3', 'keep-3', 'gi1/0/3', '10.0.0.3', 'console-3', 'late-3']],
    },
    'a file in our template': { rows: [HEADERS, HEADERS.map((h) => `${h} value`)] },
  };

  /** No value of a column shown as Not saved or Stripped is in the file, and every other is. */
  async function check(rows: string[][]) {
    const header = rows.find((r) => r.includes('S/N') || r.includes('Serial Number'))!;
    const body = rows.slice(rows.indexOf(header) + 1);
    const cells = (await written()).flat();
    let out = 0;
    for (const row of bodyRows()) {
      const theirs = row.querySelector('td')!.textContent!;
      const at = header.indexOf(theirs);
      const values = body.map((r) => r[at === -1 ? header.length : at] ?? '').filter((v) => v);
      const left = within(row).queryByText('Not saved') !== null;
      if (left) {
        out++;
        for (const v of values) expect(cells, `${theirs}: ${v}`).not.toContain(v);
        expect(convert.stripped).toContain(theirs);
      } else expect(cells, theirs).toContain(values[0]);
      if (within(row).queryByText('Stripped')) expect(left).toBe(true);
    }
    expect(convert.stripped).toHaveLength(out);
    expect(out).toBeGreaterThan(0);
  }

  it.each(Object.keys(SHAPES))('%s', async (name) => {
    const { rows, saved } = SHAPES[name];
    await open(rows, saved ? await saved() : null);
    await check(rows);
    const more = screen.queryByRole('button', { name: /part of this list/ });
    if (more) { fireEvent.click(more); await check(rows); }
    click('Clear all');
    await check(rows);
    click('Use suggestions');
    await check(rows);
  });
});
