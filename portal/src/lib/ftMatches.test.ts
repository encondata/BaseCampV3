import * as XLSX from 'xlsx';
import { describe, expect, it } from 'vitest';

import type { FtMatches, MoveAssetTemplateColumn } from './api';
import {
  convertRows, convertedWorkbook, sourceColumns, suggestMapping,
  type ColumnMapping, type SheetData, type SourceColumn,
} from './ftConvert';
import { applyMatches, buildMatches, matchingSheets, pickHeaderRow, pickSheet } from './ftMatches';

const HEADERS = ['Serial Number', 'Asset Name', 'Asset Make', 'Asset Model', 'RFID Tag',
  'Priority', 'Disposition', 'Owner', 'Source Pod', 'Source Rack', 'Source RU',
  'Source Position', 'Destination Pod', 'Destination Rack', 'Destination RU',
  'Destination Position', 'Data 1', 'Data 2', 'Data 3', 'Data 4', 'Data 5', 'Data 6',
  'Mgmt 1', 'Mgmt 2', 'Vendor Involvement'];
const TEMPLATE: MoveAssetTemplateColumn[] = HEADERS.map((header, i) => ({
  header, field: header.toLowerCase().replace(/ /g, '_'), aliases: [header.toLowerCase()],
  required: i === 0, accepts: 'x', example: '',
}));
TEMPLATE[8].aliases.push('pod', 'pod #');
/** The importer's own table of headers, imports/parsing.py. */
const HEADER_MAP = new Map(TEMPLATE.flatMap((t) => t.aliases.map((a) => [a, t.field] as const)));

const sheetOf = (rows: string[][], name = 'F-T'): SheetData => ({ name, rows, merges: [] });
const valuesFor = (headers: string[]) => headers.map((_, i) => `v${i}`);
const columnsOf = (...headers: string[]) =>
  sourceColumns(sheetOf([headers, valuesFor(headers)]), 0, TEMPLATE);

/** The mapping when a person picks these: their header → ours. */
const picked = (columns: SourceColumn[], picks: Record<string, string>): ColumnMapping =>
  Object.fromEntries(columns.filter((c) => Object.hasOwn(picks, c.header)).map((c) => [c.index, picks[c.header]]));
/** The other way round, to read a mapping by. */
const picksOf = (columns: SourceColumn[], mapping: ColumnMapping): Record<string, string> =>
  Object.fromEntries(columns.filter((c) => mapping[c.index]).map((c) => [c.header, mapping[c.index]]));
const headersAt = (columns: SourceColumn[], indexes: number[]) =>
  columns.filter((c) => indexes.includes(c.index)).map((c) => c.header);

const build = (columns: SourceColumn[], picks: Record<string, string>) =>
  buildMatches(columns, picked(columns, picks), TEMPLATE, 'F-T', 1, false);

/** The server's join of a version's matches to the saved ones: `merge` in
 *  api/src/serversherpa/imports/ft_matches.py. */
function merge(saved: FtMatches | null, sent: FtMatches): FtMatches {
  const listed = new Set(Object.values(sent.columns).flatMap((c) => c.target ?? []));
  const filled = new Set(sent.last_targets ?? []);
  const kept = Object.entries(saved?.columns ?? {}).filter(([key, { target }]) => {
    const own = HEADER_MAP.get(key);
    return !Object.hasOwn(sent.columns, key)
      && !(target && (listed.has(target) || filled.has(target)))
      && !(own && filled.has(own) && !listed.has(own));
  });
  const added = Object.entries(sent.columns).map(([key, column]) => {
    const before = Object.hasOwn(saved?.columns ?? {}, key) ? saved!.columns[key] : null;
    return [key, column.target === null && before?.stripped ? { ...column, stripped: true } : column] as const;
  });
  const latest = sent.last_targets === null ? saved : sent;
  return {
    columns: Object.fromEntries([...kept, ...added]),
    last_targets: latest?.last_targets ?? null,
    sheet: latest?.sheet ?? null,
    header_row: latest?.header_row ?? null,
    saved_at: '2026-12-28T15:00:00+00:00',
  };
}

/** What the move has saved after a person matched a version this way. */
const saveVersion = (saved: FtMatches | null, columns: SourceColumn[], picks: Record<string, string>) =>
  merge(saved, build(columns, picks));

describe('applyMatches', () => {
  it('only suggests when the move has nothing saved', () => {
    const columns = columnsOf('Hostname', 'Serial Number', 'Future Rack', 'Notes');
    const applied = applyMatches(columns, TEMPLATE, null);
    expect(applied.mapping).toEqual(suggestMapping(columns, TEMPLATE));
    expect(picksOf(columns, applied.mapping)).toEqual({
      Hostname: 'Asset Name', 'Serial Number': 'Serial Number', 'Future Rack': 'Destination Rack',
    });
    expect(headersAt(columns, applied.fresh)).toEqual(['Hostname', 'Future Rack', 'Notes']);
    expect(applied).toMatchObject({ remembered: [], missing: [], complete: false });
  });

  it('is never complete without saved matches, even when every column is spelled like ours', () => {
    const applied = applyMatches(columnsOf('Serial Number', 'Owner'), TEMPLATE, null);
    expect(applied).toMatchObject({ fresh: [], missing: [], complete: false });
  });

  it('passes when every column is remembered, with the same matches and Skips', () => {
    const columns = columnsOf('Name', 'S/N', 'Rack', 'Notes', 'DATA 1', 'DATA 2', 'iDRAC IP');
    // not what we would suggest: a rack to the destination, a chosen DATA column, a skipped name
    const picks = { 'S/N': 'Serial Number', Rack: 'Destination Rack', 'DATA 2': 'Data 1' };
    const applied = applyMatches(columns, TEMPLATE, saveVersion(null, columns, picks));
    expect(picksOf(columns, applied.mapping)).toEqual(picks);
    expect(applied.remembered).toEqual(columns.map((c) => c.index));
    expect(applied).toMatchObject({ fresh: [], missing: [], complete: true });
  });

  it('finds a saved column in another case, and wherever it now stands', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Future Rack'),
      { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const columns = columnsOf('FUTURE RACK', 'serial');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping))
      .toEqual({ 'FUTURE RACK': 'Destination Rack', serial: 'Serial Number' });
    expect(applied.complete).toBe(true);
  });

  it('asks about a new column, with a suggestion that takes no remembered target', () => {
    const v1 = columnsOf('Serial', 'Rack');
    const saved = saveVersion(null, v1, { Serial: 'Serial Number', Rack: 'Destination Rack' });
    const columns = columnsOf('New Rack', 'Current Rack', 'Rack', 'Serial');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping)).toEqual({
      Serial: 'Serial Number', Rack: 'Destination Rack', 'Current Rack': 'Source Rack',
    });
    expect(headersAt(columns, applied.fresh)).toEqual(['New Rack', 'Current Rack']);
    expect(headersAt(columns, applied.remembered)).toEqual(['Rack', 'Serial']);
    expect(applied.complete).toBe(false);
  });

  it('suggests Owner for a new Owner Name when Asset Name is remembered', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Box'), { Serial: 'Serial Number', Box: 'Asset Name' });
    const columns = columnsOf('Serial', 'Box', 'Owner Name');
    expect(picksOf(columns, applyMatches(columns, TEMPLATE, saved).mapping))
      .toEqual({ Serial: 'Serial Number', Box: 'Asset Name', 'Owner Name': 'Owner' });
  });

  it('names the old column of a target that nothing fills now', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Future Rack', 'Future RU', 'Owner'), {
      Serial: 'Serial Number', 'Future Rack': 'Destination Rack', 'Future RU': 'Destination RU', Owner: 'Owner',
    });
    const applied = applyMatches(columnsOf('Serial'), TEMPLATE, saved);
    expect(applied.fresh).toEqual([]);
    expect(applied.missing).toEqual([                           // in our order, ours by our own name
      { header: 'Owner', target: 'Owner' },
      { header: 'Future Rack', target: 'Destination Rack' },
      { header: 'Future RU', target: 'Destination RU' },
    ]);
    expect(applied.complete).toBe(false);
  });

  it('names it too when a new column is suggested in its place', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Future Rack'),
      { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const columns = columnsOf('Serial', 'New Rack');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping)).toEqual({ Serial: 'Serial Number', 'New Rack': 'Destination Rack' });
    expect(applied.missing).toEqual([{ header: 'Future Rack', target: 'Destination Rack' }]);
  });

  it('misses nothing when a column spelled like ours fills the target instead', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Future Rack'),
      { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const applied = applyMatches(columnsOf('Serial', 'Destination Rack'), TEMPLATE, saved);
    expect(applied).toMatchObject({ missing: [], fresh: [], complete: true });
  });

  it('asks when a column spelled like ours claims a remembered target', () => {
    const saved = saveVersion(null, columnsOf('Serial', 'Future Rack'),
      { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const columns = columnsOf('Destination Rack', 'Serial', 'Future Rack');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping)).toEqual({ Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    expect(headersAt(columns, applied.fresh)).toEqual(['Destination Rack']);
    expect(applied).toMatchObject({ missing: [], complete: false });
  });

  it('asks when two columns are spelled like the same one of ours; the left one keeps it', () => {
    const saved = saveVersion(null, columnsOf('Serial Number'), { 'Serial Number': 'Serial Number' });
    const columns = columnsOf('Serial Number', 'Pod', 'Source Pod');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping)).toEqual({ 'Serial Number': 'Serial Number', Pod: 'Source Pod' });
    expect(headersAt(columns, applied.fresh)).toEqual(['Source Pod']);
    expect(applied.complete).toBe(false);
  });

  it('asks about a saved column whose target it can no longer have', () => {
    const saved: FtMatches = {
      columns: {
        'data 1': { header: 'DATA 1', target: 'owner' },        // not offered for a DATA column
        box: { header: 'Box', target: 'gone' },                 // no longer in the template
        notes: { header: 'Notes', target: null },
      },
      last_targets: [], sheet: 'F-T', header_row: 1,
    };
    const columns = columnsOf('DATA 1', 'Box', 'Notes');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(applied.mapping).toEqual({});
    expect(headersAt(columns, applied.fresh)).toEqual(['DATA 1', 'Box']);
    expect(headersAt(columns, applied.remembered)).toEqual(['Notes']);
    expect(applied.complete).toBe(false);
  });

  it('matches a column spelled like ours without it being saved, unless a person skipped it', () => {
    const v1 = columnsOf('Serial Number', 'Owner', 'Notes');
    const saved = saveVersion(null, v1, { 'Serial Number': 'Serial Number' });
    const columns = columnsOf('Serial Number', 'Owner', 'Notes', 'source rack', 'Pod #');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping))
      .toEqual({ 'Serial Number': 'Serial Number', 'source rack': 'Source Rack', 'Pod #': 'Source Pod' });
    expect(headersAt(columns, applied.remembered)).toEqual(['Owner', 'Notes']);
    expect(applied).toMatchObject({ fresh: [], complete: true });
  });

  it('asks about a header that is only close to one of ours', () => {
    const saved = saveVersion(null, columnsOf('Serial Number'), { 'Serial Number': 'Serial Number' });
    const columns = columnsOf('Serial Number', 'Source-Rack');
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(headersAt(columns, applied.fresh)).toEqual(['Source-Rack']);
    expect(applied.mapping[1]).toBe('Source Rack');
    expect(applied.complete).toBe(false);
  });

  it.each(['Data 1', 'Mgmt 2', 'iLO IP'])('asks about %s until it is saved', (header) => {
    const v1 = columnsOf('Serial Number');
    const saved = saveVersion(null, v1, { 'Serial Number': 'Serial Number' });
    const columns = columnsOf('Serial Number', header);
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(applied.mapping).toEqual({ 0: 'Serial Number' });
    expect(applied).toMatchObject({ fresh: [1], complete: false });
    expect(applyMatches(columns, TEMPLATE, saveVersion(saved, columns, { 'Serial Number': 'Serial Number' })))
      .toMatchObject({ fresh: [], remembered: [1], complete: true });
  });

  it('passes a remembered Skip of an unnamed column, and always asks about a remembered match', () => {
    const columns = columnsOf('Serial Number', '');
    expect(columns[1]).toMatchObject({ header: 'Column B', unnamed: true });
    const picks: Record<string, string> = { 'Serial Number': 'Serial Number' };
    expect(applyMatches(columns, TEMPLATE, saveVersion(null, columns, picks)))
      .toMatchObject({ remembered: [1], fresh: [], complete: true });

    picks['Column B'] = 'Owner';
    const applied = applyMatches(columns, TEMPLATE, saveVersion(null, columns, picks));
    expect(picksOf(columns, applied.mapping)).toEqual(picks);
    expect(applied).toMatchObject({ remembered: [1], check: [1], fresh: [], missing: [], complete: false });
  });

  describe('when a matched column can hold something else now', () => {
    /** A version whose column B is this one, after one where a person matched it to `target`. */
    const nextVersion = (header: string, target: string, values: string[], title?: string) => {
      const picks: Record<string, string> = { Serial: 'Serial Number', ...(target ? { [header]: target } : {}) };
      const saved = saveVersion(null, columnsOf('Serial', header), picks);
      const list = [['Serial', header], ...values.map((v, i) => [`SN${i}`, v])];
      const columns = sourceColumns(sheetOf(title ? [['', title], ...list] : list), title ? 1 : 0, TEMPLATE);
      const applied = applyMatches(columns, TEMPLATE, saved);
      expect(picksOf(columns, applied.mapping)).toEqual(picks);           // it always keeps its match
      expect(applied).toMatchObject({ fresh: [], missing: [] });
      return { column: columns[1], applied };
    };

    it('asks about a column that is full of addresses', () => {
      const { column, applied } = nextVersion('Hostname', 'Asset Name', ['10.1.2.3', '10.1.2.4']);
      expect(column.ipValues).toBe(true);
      expect(applied).toMatchObject({ remembered: [0, 1], check: [1], complete: false });
    });

    it('asks about one spelled like ours too', () => {
      const { applied } = nextVersion('Owner', 'Owner', ['10.1.2.3', '10.1.2.4']);
      expect(applied).toMatchObject({ remembered: [0], check: [1], complete: false });
    });

    it('passes a port column under a title that a person matched to Data or Mgmt, until it holds addresses', () => {
      for (const target of ['Data 1', 'Mgmt 1']) {
        const ports = nextVersion('Port', target, ['sw1:1', 'sw1:2'], 'DATA');
        expect(ports.column.underSensitive).toBe(true);
        expect(ports.applied).toMatchObject({ remembered: [0, 1], check: [], complete: true });
        expect(nextVersion('Port', target, ['10.1.2.3', '10.1.2.4'], 'DATA').applied)
          .toMatchObject({ remembered: [0, 1], check: [1], complete: false });
      }
    });

    it('asks about a column under a MGMT title that is matched to anything else', () => {
      const { column, applied } = nextVersion('Console', 'Asset Name', ['web-01', 'web-02'], 'MGMT');
      expect(column).toMatchObject({ underSensitive: true, ipValues: false });
      expect(applied).toMatchObject({ remembered: [0, 1], check: [1], complete: false });
    });

    it.each([
      ['a rack whose names look like addresses', 'Future Rack', 'Destination Rack'],
      ['a rack of ours whose names do', 'Source Rack', 'Source Rack'],
      ['a MGMT column that a person chose to save', 'Mgmt 1', 'Mgmt 1'],
      ['a skipped column', 'Hostname', ''],
    ])('passes %s', (_what, header, target) => {
      const { column, applied } = nextVersion(header, target, ['14.2.3.10', '14.2.3.11']);
      expect(column.ipValues).toBe(true);
      expect(applied).toMatchObject({ check: [], complete: true });
    });
  });

  it('keeps Rack and Rack #, and a header used twice, apart', () => {
    const columns = columnsOf('Serial', 'Rack', 'Rack #', 'Rack');
    const picks = { Serial: 'Serial Number', 'Rack #': 'Source Rack', 'Rack (2)': 'Destination Rack' };
    const saved = saveVersion(null, columns, picks);
    expect(Object.keys(saved.columns)).toEqual(['serial', 'rack', 'rack #', 'rack (2)']);
    const applied = applyMatches(columns, TEMPLATE, saved);
    expect(picksOf(columns, applied.mapping)).toEqual(picks);
    expect(applied.complete).toBe(true);
  });

  it('is not fooled by a header that every object has', () => {
    const saved = saveVersion(null, columnsOf('Serial Number'), { 'Serial Number': 'Serial Number' });
    const columns = columnsOf('Serial Number', 'Constructor', '__proto__');
    expect(applyMatches(columns, TEMPLATE, saved)).toMatchObject({ fresh: [1, 2], remembered: [], complete: false });
    const next = saveVersion(saved, columns, { 'Serial Number': 'Serial Number' });
    expect(applyMatches(columns, TEMPLATE, next)).toMatchObject({ fresh: [], remembered: [1, 2], complete: true });
  });

  it('gives a column under a DATA title no suggestion, and remembers what a person chose', () => {
    const columns = sourceColumns(
      sheetOf([['', 'DATA', ''], ['Serial Number', 'Switch', 'Port'], ['v0', 'v1', 'v2']]), 1, TEMPLATE);
    expect(columns.map((c) => c.underSensitive)).toEqual([false, true, true]);
    const saved = saveVersion(null, columnsOf('Serial Number'), { 'Serial Number': 'Serial Number' });
    expect(applyMatches(columns, TEMPLATE, saved))
      .toMatchObject({ mapping: { 0: 'Serial Number' }, fresh: [1, 2], complete: false });

    const picks = { 'Serial Number': 'Serial Number', Port: 'Data 1' };
    const applied = applyMatches(columns, TEMPLATE, saveVersion(saved, columns, picks));
    expect(picksOf(columns, applied.mapping)).toEqual(picks);
    expect(applied).toMatchObject({ remembered: [1, 2], check: [], fresh: [], complete: true });
  });

  describe('of a file in our own template', () => {
    const columns = columnsOf('Serial Number', 'Owner', 'Data 1', 'Mgmt 1');
    const cablesOnly = (picks: Record<string, string>) =>
      buildMatches(columns, picked(columns, picks), TEMPLATE, 'Move Assets', 1, true);

    it('needs only the Data and Mgmt choices', () => {
      expect(applyMatches(columns, TEMPLATE, null, true)).toMatchObject({ fresh: [2, 3], complete: false });
      const saved = merge(null, cablesOnly({ 'Serial Number': 'Serial Number', 'Data 1': 'Data 1' }));
      const applied = applyMatches(columns, TEMPLATE, saved, true);
      expect(picksOf(columns, applied.mapping))
        .toEqual({ 'Serial Number': 'Serial Number', Owner: 'Owner', 'Data 1': 'Data 1' });
      expect(applied).toMatchObject({ remembered: [2, 3], fresh: [], missing: [], complete: true });
    });

    it('misses nothing that a raw version had', () => {
      const saved = merge(
        saveVersion(null, columnsOf('Serial', 'Future Rack'), { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' }),
        cablesOnly({}));
      expect(applyMatches(columns, TEMPLATE, saved, true)).toMatchObject({ missing: [], complete: true });
    });

    it('takes only the Data and Mgmt choices of a raw version: every other column matches itself', () => {
      const raw = columnsOf('Serial Number', 'Owner', 'DCIM/Ownership', 'Source Rack', 'DATA 1', 'MGMT 1');
      const saved = saveVersion(null, raw, {
        'Serial Number': 'Serial Number', 'DCIM/Ownership': 'Owner', 'Source Rack': 'Destination Rack', 'DATA 1': 'Data 1',
      });
      expect(saved.columns).toMatchObject({ owner: { target: null }, 'source rack': { target: 'destination_rack' } });

      const ours = columnsOf('Serial Number', 'Owner', 'Source Rack', 'Destination Rack', 'Data 1', 'Mgmt 1');
      const applied = applyMatches(ours, TEMPLATE, saved, true);
      expect(picksOf(ours, applied.mapping)).toEqual({
        'Serial Number': 'Serial Number', Owner: 'Owner', 'Source Rack': 'Source Rack',
        'Destination Rack': 'Destination Rack', 'Data 1': 'Data 1',
      });
      expect(headersAt(ours, applied.remembered)).toEqual(['Data 1', 'Mgmt 1']);
      expect(applied).toMatchObject({ fresh: [], missing: [], complete: true });

      // the raw version itself still has its own
      expect(picksOf(raw, applyMatches(raw, TEMPLATE, saved).mapping))
        .toMatchObject({ 'DCIM/Ownership': 'Owner', 'Source Rack': 'Destination Rack' });
    });

    it('does not let the first raw F-T pass', () => {
      const saved = merge(null, cablesOnly({}));
      expect(applyMatches(columns, TEMPLATE, saved))
        .toMatchObject({ fresh: [], missing: [], complete: false });
    });
  });
});

describe('buildMatches', () => {
  it('lists every column but those spelled like ours and matched to themselves', () => {
    const columns = columnsOf('Future Rack', 'Serial Number', 'pod #', 'Owner', 'Notes', 'Data 1', 'Mgmt 1', 'iLO IP');
    const mapping = picked(columns, {
      'Future Rack': 'Destination Rack', 'Serial Number': 'Serial Number', 'pod #': 'Source Pod', 'Data 1': 'Data 1',
    });
    expect(buildMatches(columns, mapping, TEMPLATE, 'Sheet 2', 4, false)).toEqual({
      columns: {
        'future rack': { header: 'Future Rack', target: 'destination_rack' },
        owner: { header: 'Owner', target: null },
        notes: { header: 'Notes', target: null },
        'data 1': { header: 'Data 1', target: 'data_1' },
        'mgmt 1': { header: 'Mgmt 1', target: null, stripped: true },
        'ilo ip': { header: 'iLO IP', target: null, stripped: true },
      },
      last_targets: ['serial_number', 'source_pod', 'destination_rack', 'data_1'],
      sheet: 'Sheet 2',
      header_row: 4,
    });
  });

  it('lists a column spelled like ours that is matched to another of ours', () => {
    expect(build(columnsOf('Source Rack'), { 'Source Rack': 'Destination Rack' })).toMatchObject({
      columns: { 'source rack': { header: 'Source Rack', target: 'destination_rack' } },
      last_targets: ['destination_rack'],
    });
  });

  it('has only the Data and Mgmt columns of a file in our own template', () => {
    const columns = columnsOf('Serial Number', 'Owner', 'Data 1', 'Mgmt 1');
    const mapping = picked(columns, { 'Serial Number': 'Serial Number', 'Mgmt 1': 'Mgmt 1' });
    expect(buildMatches(columns, mapping, TEMPLATE, 'Move Assets', 1, true)).toEqual({
      columns: {
        'data 1': { header: 'Data 1', target: null, stripped: true },
        'mgmt 1': { header: 'Mgmt 1', target: 'mgmt_1' },
      },
      last_targets: null, sheet: null, header_row: null,
    });
  });

  it('says what the cleaned file has: one column a target, and nothing that is stripped', () => {
    const headers = ['Rack', 'New Rack', 'Pod', 'Source Pod', 'DATA 1', 'DATA 2', 'MGMT IP', 'S/N', 'Room'];
    const sheet = sheetOf([headers, valuesFor(headers)]);
    const columns = sourceColumns(sheet, 0, TEMPLATE);
    const mapping = picked(columns, {
      Rack: 'Destination Rack', 'New Rack': 'Destination Rack',         // the second one gets nothing
      Pod: 'Source Pod', 'Source Pod': 'Source Pod',
      'DATA 1': 'Owner', 'DATA 2': 'Data 1', 'MGMT IP': 'Mgmt 1',       // only DATA 2 may have its target
      'S/N': 'Serial Number', Room: 'Not one of ours',
    });
    const built = buildMatches(columns, mapping, TEMPLATE, 'F-T', 1, false);
    expect(Object.fromEntries(Object.values(built.columns).map((c) => [c.header, c.target]))).toEqual({
      Rack: 'destination_rack', 'New Rack': null, 'Source Pod': null,
      'DATA 1': null, 'DATA 2': 'data_1', 'MGMT IP': null, 'S/N': 'serial_number', Room: null,
    });

    const { names, stripped } = convertRows(sheet, 0, columns, mapping, TEMPLATE);
    const inFile = TEMPLATE.filter((t) => names[t.header]).map((t) => [t.field, names[t.header]]);
    expect(built.last_targets).toEqual(inFile.map(([field]) => field));
    expect(Object.values(built.columns).filter((c) => c.stripped).map((c) => c.header)).toEqual(stripped);
    expect(stripped).toEqual(['DATA 1', 'MGMT IP']);
    expect(inFile).toEqual([
      ['serial_number', 'S/N'], ['source_pod', 'Pod'], ['destination_rack', 'Rack'], ['data_1', 'DATA 2'],
    ]);
  });
});

describe('from one version to the next', () => {
  it('asks once about a renamed column', () => {
    const v1 = columnsOf('Serial', 'Future Rack');
    const saved1 = saveVersion(null, v1, { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    expect(applyMatches(v1, TEMPLATE, saved1).complete).toBe(true);

    const v2 = columnsOf('Serial', 'New Rack');
    const asked = applyMatches(v2, TEMPLATE, saved1);
    expect(asked).toMatchObject({
      fresh: [1], missing: [{ header: 'Future Rack', target: 'Destination Rack' }], complete: false,
    });
    // continuing with the suggestion
    const saved2 = merge(saved1, buildMatches(v2, asked.mapping, TEMPLATE, 'F-T', 1, false));

    const v3 = applyMatches(v2, TEMPLATE, saved2);
    expect(picksOf(v2, v3.mapping)).toEqual({ Serial: 'Serial Number', 'New Rack': 'Destination Rack' });
    expect(v3).toMatchObject({ fresh: [], missing: [], complete: true });
  });

  it('asks once about a matched column that is gone', () => {
    const saved1 = saveVersion(null, columnsOf('Serial', 'Future Rack'),
      { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const v2 = columnsOf('Serial');
    const asked = applyMatches(v2, TEMPLATE, saved1);
    expect(asked.complete).toBe(false);
    const saved2 = merge(saved1, buildMatches(v2, asked.mapping, TEMPLATE, 'F-T', 1, false));
    expect(applyMatches(v2, TEMPLATE, saved2)).toMatchObject({ missing: [], complete: true });
  });

  it('follows a person who moves Owner from one column to the other', () => {
    const columns = columnsOf('Serial Number', 'Owner', 'DCIM/Ownership');
    const saved1 = saveVersion(null, columns, { 'Serial Number': 'Serial Number', 'DCIM/Ownership': 'Owner' });
    expect(picksOf(columns, applyMatches(columns, TEMPLATE, saved1).mapping))
      .toEqual({ 'Serial Number': 'Serial Number', 'DCIM/Ownership': 'Owner' });

    const picks = { 'Serial Number': 'Serial Number', Owner: 'Owner' };
    const saved2 = saveVersion(saved1, columns, picks);
    expect(saved2.columns).toEqual({ 'dcim/ownership': { header: 'DCIM/Ownership', target: null } });
    const v3 = applyMatches(columns, TEMPLATE, saved2);
    expect(picksOf(columns, v3.mapping)).toEqual(picks);
    expect(v3.complete).toBe(true);
  });

  it('is not disturbed by a file in our own template in between', () => {
    const raw = columnsOf('Serial', 'Future Rack', 'DATA 1');
    const saved1 = saveVersion(null, raw, { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
    const ours = columnsOf('Serial Number', 'Destination Rack', 'Data 2');
    const saved2 = merge(saved1, buildMatches(ours, {}, TEMPLATE, 'Move Assets', 1, true));
    expect(applyMatches(raw, TEMPLATE, saved2).complete).toBe(true);
  });
});

describe('a column that was not saved last time', () => {
  /** A version as it goes up: matched as remembered, or the way a person picks. */
  const upload = (saved: FtMatches | null, sheet: SheetData, headerRow: number, picks?: Record<string, string>) => {
    const applied = applyMatches(sourceColumns(sheet, headerRow - 1, TEMPLATE), TEMPLATE, saved);
    const mapping = picks ? picked(applied.columns, picks) : applied.mapping;
    const conversion = convertRows(sheet, headerRow - 1, applied.columns, mapping, TEMPLATE);
    const [written] = Object.values(convertedWorkbook(conversion).Sheets);
    return {
      applied,
      conversion,
      text: XLSX.utils.sheet_to_csv(written),
      saved: merge(saved, buildMatches(applied.columns, mapping, TEMPLATE, 'F-T', headerRow, false)),
    };
  };
  const SERIAL = { 'Serial Number': 'Serial Number' };
  const consoles = (...values: string[]) =>
    sheetOf([['Serial Number', 'Console'], ...values.map((v, i) => [`SN${i}`, v])]);

  it('stays out of the file when it no longer looks like addresses', () => {
    const v1 = upload(null, consoles('10.1.2.3', '10.1.2.4', '10.1.2.5'), 1, SERIAL);
    expect(v1.saved.columns).toEqual({ console: { header: 'Console', target: null, stripped: true } });

    const sheet = consoles('10.1.2.3', '10.1.2.4', 'pending', 'pending');
    expect(sourceColumns(sheet, 0, TEMPLATE)[1].ipValues).toBe(false);
    let { saved } = v1;
    for (const version of [2, 3, 4]) {
      const next = upload(saved, sheet, 1);
      expect(next.applied, `version ${version}`).toMatchObject({ remembered: [1], check: [], complete: true });
      expect(next.applied.columns.map((c) => c.wasStripped)).toEqual([undefined, true]);
      expect(next.conversion).toMatchObject({ header: ['Serial Number'], stripped: ['Console'], kept: [] });
      expect(next.text).toContain('SN3');
      expect(next.text).not.toMatch(/10\.1\.2|pending|Console/);
      saved = next.saved;
      expect(saved.columns).toEqual(v1.saved.columns);
    }
  });

  it('stays out of the file when the title over it changes', () => {
    const ports = (title: string) => sheetOf([
      ['', '', title, ''], ['Serial Number', 'Notes', 'Switch', 'Port'], ['SN1', 'rail kit', 'sw-core', 'eth1/1'],
    ]);
    const v1 = upload(null, ports('DATA'), 2, SERIAL);
    expect(v1.conversion.stripped).toEqual(['Switch', 'Port']);

    const v2 = upload(v1.saved, ports('Network'), 2);
    expect(v2.applied.columns.some((c) => c.underSensitive)).toBe(false);
    expect(v2.applied.complete).toBe(true);
    expect(v2.conversion).toMatchObject({ kept: ['Notes'], stripped: ['Switch', 'Port'] });
    expect(v2.text).toContain('rail kit');
    expect(v2.text).not.toMatch(/sw-core|eth1|Switch|Port/);
  });

  it('is saved once a person matches it, and judged afresh after that', () => {
    const v1 = upload(null, consoles('10.1.2.3'), 1, SERIAL);
    const v2 = upload(v1.saved, consoles('rack-a', 'rack-b'), 1);
    expect(v2.text).not.toContain('rack-a');

    const v3 = upload(v2.saved, consoles('rack-a', 'rack-b'), 1, { ...SERIAL, Console: 'Source Rack' });
    expect(v3.text).toContain('rack-a');
    expect(v3.saved.columns).toEqual({ console: { header: 'Console', target: 'source_rack' } });

    const v4 = upload(v3.saved, consoles('rack-a', 'rack-b'), 1, SERIAL);
    expect(v4.conversion).toMatchObject({ kept: ['Console'], stripped: [] });
    expect(v4.saved.columns).toEqual({ console: { header: 'Console', target: null } });
  });

  it('stays out after a version from Convert Raw F-T, which knows nothing of the move', () => {
    const v1 = upload(null, consoles('10.1.2.3', '10.1.2.4', '10.1.2.5'), 1, SERIAL);
    const half = consoles('10.1.2.3', '10.1.2.4', 'pending', 'pending');
    const converted = sourceColumns(half, 0, TEMPLATE);
    const sent = buildMatches(converted, picked(converted, SERIAL), TEMPLATE, 'F-T', 1, false);
    expect(sent.columns).toEqual({ console: { header: 'Console', target: null } });

    const v3 = upload(merge(v1.saved, sent), half, 1);
    expect(v3.applied.complete).toBe(true);
    expect(v3.text).not.toMatch(/10\.1\.2|pending|Console/);
  });

  it('keeps out one of ours that a person skips in a file in our own template', () => {
    const headers = ['Serial Number', 'Owner', 'Data 1'];
    const raw = upload(null, sheetOf([headers, ['SN1', '10.1.2.3', 'sw1:1']]), 1, SERIAL);
    expect(raw.saved.columns.owner).toEqual({ header: 'Owner', target: null, stripped: true });
    const sheet = sheetOf([headers, ['SN1', 'Platform', 'sw1:1']]);
    const { columns, mapping } = applyMatches(sourceColumns(sheet, 0, TEMPLATE), TEMPLATE, raw.saved, true);
    expect(picksOf(columns, mapping)).toEqual({ ...SERIAL, Owner: 'Owner' });
    expect(convertRows(sheet, 0, columns, mapping, TEMPLATE).stripped).toEqual(['Data 1']);
    expect(convertRows(sheet, 0, columns, picked(columns, SERIAL), TEMPLATE).stripped).toEqual(['Owner', 'Data 1']);
  });

  it('leaves the columns it was given as they were', () => {
    const v1 = upload(null, consoles('10.1.2.3'), 1, SERIAL);
    const columns = sourceColumns(consoles('a', 'b'), 0, TEMPLATE);
    const applied = applyMatches(columns, TEMPLATE, v1.saved);
    expect(columns.some((c) => 'wasStripped' in c)).toBe(false);
    expect(applied.columns).toEqual([columns[0], { ...columns[1], wasStripped: true }]);
  });
});

describe('pickHeaderRow, pickSheet and matchingSheets', () => {
  const HEADER = ['Serial', 'Future Rack', 'Notes', 'Owner'];
  const PICKS = { Serial: 'Serial Number', 'Future Rack': 'Destination Rack', Owner: 'Owner' };
  /** Two filled rows of project details above the header: the first is what we would detect. */
  const DETAILS = [['Move', 'Initiative A', 'Rev', '1'], ['Site', 'Site B', 'Room', '2']];
  const listOf = (header: string[]) => [...DETAILS, header, valuesFor(header), valuesFor(header)];
  const columns = sourceColumns(sheetOf(listOf(HEADER)), 2, TEMPLATE);
  const saved = merge(null, buildMatches(columns, picked(columns, PICKS), TEMPLATE, 'Servers', 3, false));

  it('uses the remembered header row, which is counted from 1', () => {
    expect(saved.header_row).toBe(3);
    expect(pickHeaderRow(sheetOf(listOf(HEADER)), TEMPLATE, saved)).toBe(2);
    expect(pickHeaderRow(sheetOf(listOf(HEADER)), TEMPLATE, null)).toBe(0);
  });

  it('needs half of the saved columns there, those spelled like ours included', () => {
    // three are saved, and Owner is known from last_targets: two of four will do
    expect(Object.keys(saved.columns)).toEqual(['serial', 'future rack', 'notes']);
    expect(pickHeaderRow(sheetOf(listOf(['Serial', 'Owner', 'X', 'Y'])), TEMPLATE, saved)).toBe(2);
    expect(pickHeaderRow(sheetOf(listOf(['Serial', 'X', 'Y', 'Z'])), TEMPLATE, saved)).toBe(0);
    const zone = { header: 'Zone', target: null };                       // and two of five won't
    expect(pickHeaderRow(sheetOf(listOf(['Serial', 'Owner', 'X', 'Y'])), TEMPLATE,
      { ...saved, columns: { ...saved.columns, zone } })).toBe(0);
  });

  it('detects the row when the remembered one is past the end or was never saved', () => {
    expect(pickHeaderRow(sheetOf([HEADER, valuesFor(HEADER)]), TEMPLATE, saved)).toBe(0);
    expect(pickHeaderRow(sheetOf(listOf(HEADER)), TEMPLATE, { ...saved, header_row: null })).toBe(0);
    expect(pickHeaderRow(sheetOf(listOf(HEADER)), TEMPLATE,
      { ...saved, columns: {}, last_targets: [] })).toBe(0);
  });

  const cover = sheetOf([['Prepared by', 'Initiative A']], 'Cover');
  const servers = sheetOf(listOf(HEADER), 'Servers');

  it('uses the remembered sheet', () => {
    expect(pickSheet([cover, servers], TEMPLATE, saved)).toBe(servers);
    expect(pickSheet([cover, servers], TEMPLATE, null)).toBe(cover);
  });

  it('uses it when its header row has moved to where we detect it', () => {
    const moved = sheetOf([HEADER, valuesFor(HEADER), valuesFor(HEADER)], 'Servers');
    expect(pickSheet([cover, moved], TEMPLATE, saved)).toBe(moved);
  });

  it('uses the first sheet with data when the remembered one is gone or holds something else', () => {
    const empty = sheetOf([], 'Empty');
    const other = sheetOf([['Name', 'Phone'], ['v0', 'v1']], 'Servers');
    expect(pickSheet([empty, cover, sheetOf(listOf(HEADER), 'Servers v2')], TEMPLATE, saved)).toBe(cover);
    expect(pickSheet([empty, cover, other], TEMPLATE, saved)).toBe(cover);
  });

  describe('when old columns pile up in what is saved', () => {
    const TARGETS = { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' };
    /** What is saved after a sheet is matched like this at a header row, counted from 1. */
    const saveSheet = (before: FtMatches | null, sheet: SheetData, headerRow: number) => {
      const theirs = sourceColumns(sheet, headerRow - 1, TEMPLATE);
      return merge(before, buildMatches(theirs, picked(theirs, TARGETS), TEMPLATE, sheet.name, headerRow, false));
    };

    it('still finds the sheet in every version, by the targets it filled last time', () => {
      let before: FtMatches | null = null;
      for (let week = 1; week <= 5; week++) {
        const headers = ['Serial', 'Future Rack', `Status wk${week}`, `Notes wk${week}`];
        const sheet = sheetOf([headers, valuesFor(headers)], 'Servers');
        if (before) expect(pickSheet([cover, sheet], TEMPLATE, before), `week ${week}`).toBe(sheet);
        before = saveSheet(before, sheet, 1);
        expect(pickSheet([cover, sheet], TEMPLATE, before), `week ${week} again`).toBe(sheet);
      }
      expect(Object.keys(before!.columns)).toHaveLength(12);
    });

    it('still uses the header row a person set, in every version', () => {
      const many = ['Serial', 'Future Rack', ...Array.from({ length: 14 }, (_, i) => `Extra ${i}`)];
      const v1 = saveSheet(null, sheetOf([many, valuesFor(many)], 'Servers'), 1);
      const sheet = sheetOf(listOf(['Serial', 'Future Rack', 'Zone', 'Room', 'Crew']), 'Servers');
      expect(pickHeaderRow(sheet, TEMPLATE, v1)).toBe(0);          // a person sets it to 3
      let before = saveSheet(v1, sheet, 3);
      for (const version of [3, 4]) {
        expect(pickHeaderRow(sheet, TEMPLATE, before), `version ${version}`).toBe(2);
        expect(applyMatches(sourceColumns(sheet, 2, TEMPLATE), TEMPLATE, before).complete).toBe(true);
        before = saveSheet(before, sheet, 3);
      }
    });

    it('needs all of those targets, when fewer than half of the columns are there', () => {
      const extras = Object.fromEntries(['a', 'b', 'c', 'd', 'e'].map((key) => [key, { header: key, target: null }]));
      const crowded = { ...saved, columns: { ...saved.columns, ...extras } };
      expect(crowded.last_targets).toEqual(['serial_number', 'owner', 'destination_rack']);
      expect(pickHeaderRow(sheetOf(listOf(['Future Rack', 'Owner', 'Serial', 'X'])), TEMPLATE, crowded)).toBe(2);
      expect(pickHeaderRow(sheetOf(listOf(['Future Rack', 'Owner', 'Y', 'X'])), TEMPLATE, crowded)).toBe(0);
      // an Owner that is skipped doesn't fill Owner for the column that did
      const skipped = { ...crowded, columns: {
        ...crowded.columns,
        owner: { header: 'Owner', target: null }, 'dcim/ownership': { header: 'DCIM/Ownership', target: 'owner' },
      } };
      expect(pickHeaderRow(sheetOf(listOf(['Future Rack', 'Owner', 'Serial', 'X'])), TEMPLATE, skipped)).toBe(0);
    });
  });

  describe('matchingSheets', () => {
    const empty = sheetOf([], 'Empty');

    it('names every sheet that reads as the F-T, in the order of the file', () => {
      const v2 = sheetOf(listOf(HEADER), 'F-T v2');
      const v1 = sheetOf([HEADER, valuesFor(HEADER)], 'F-T v1');          // its header is where we detect it
      const lastTime = { ...saved, sheet: 'F-T v1' };
      expect(matchingSheets([cover, v2, empty, v1], TEMPLATE, lastTime)).toEqual(['F-T v2', 'F-T v1']);
      expect(pickSheet([cover, v2, empty, v1], TEMPLATE, lastTime)).toBe(v1);
      // most of the saved columns will do, without a serial number
      expect(matchingSheets([sheetOf(listOf(HEADER.slice(1)), 'No serials'), v1], TEMPLATE, lastTime))
        .toEqual(['No serials', 'F-T v1']);
    });

    describe('when a new tab has renamed columns, beside the old one', () => {
      const saveTab = (before: FtMatches | null, headers: string[], picks: Record<string, string>) => {
        const sheet = sheetOf([headers, valuesFor(headers)], 'Old');
        const theirs = sourceColumns(sheet, 0, TEMPLATE);
        return merge(before, buildMatches(theirs, picked(theirs, picks), TEMPLATE, 'Old', 1, false));
      };
      const tab = (name: string, ...headers: string[]) => sheetOf([headers, valuesFor(headers)], name);
      const summary = tab('Summary', 'Rack', 'Total');

      it.each([1, 3, 6])('names both after %i weeks of a list with new columns each week', (weeks) => {
        const week = (n: number, rack: string) => ['Serial', rack, `Status wk${n}`, `Notes wk${n}`];
        let before: FtMatches | null = null;
        for (let n = 1; n <= weeks; n++) {
          before = saveTab(before, week(n, 'Future Rack'), { Serial: 'Serial Number', 'Future Rack': 'Destination Rack' });
        }
        const sheets = [cover, tab('New', ...week(weeks + 1, 'New Rack')), tab('Old', ...week(weeks, 'Future Rack')), summary];
        expect(matchingSheets(sheets, TEMPLATE, before)).toEqual(['New', 'Old']);
        expect(pickSheet(sheets, TEMPLATE, before).name).toBe('Old');
      });

      it('names both when every location column is renamed', () => {
        const before = saveTab(null, ['Serial', 'Current Rack', 'Future Rack'],
          { Serial: 'Serial Number', 'Current Rack': 'Source Rack', 'Future Rack': 'Destination Rack' });
        expect(matchingSheets([
          tab('Old', 'Serial', 'Current Rack', 'Future Rack'), tab('New', 'Serial', 'Old Location', 'New Location'), summary,
        ], TEMPLATE, before)).toEqual(['Old', 'New']);
      });

      it('names both when a person set the header row, under title rows that look like one', () => {
        const headers = ['Serial', 'Current Rack', 'Future Rack'];
        const theirs = sourceColumns(sheetOf(listOf(headers)), 2, TEMPLATE);
        const before = buildMatches(theirs, picked(theirs, {
          Serial: 'Serial Number', 'Current Rack': 'Source Rack', 'Future Rack': 'Destination Rack',
        }), TEMPLATE, 'Old', 3, false);
        const renamed = sheetOf(listOf(['Serial', 'Old Location', 'New Location']), 'New');
        expect(pickHeaderRow(renamed, TEMPLATE, before)).toBe(0);
        expect(matchingSheets([renamed, sheetOf(listOf(headers), 'Old'), cover, summary], TEMPLATE, before))
          .toEqual(['New', 'Old']);
      });

      it('knows the serial column by what it was matched to, too', () => {
        const before = saveTab(null, ['Unit', 'Current Rack', 'Future Rack'],
          { Unit: 'Serial Number', 'Current Rack': 'Source Rack', 'Future Rack': 'Destination Rack' });
        expect(matchingSheets([tab('New', 'Unit', 'Old Location', 'New Location'), summary], TEMPLATE, before))
          .toEqual(['New']);
      });

      it('goes by the asset name when the last version had no serial number', () => {
        const before = saveTab(null, ['Hostname', 'Current Rack', 'Future Rack'],
          { Hostname: 'Asset Name', 'Current Rack': 'Source Rack', 'Future Rack': 'Destination Rack' });
        const sheets = [
          tab('Old', 'Hostname', 'Current Rack', 'Future Rack'), tab('New', 'Host', 'Old Location', 'New Location'),
          tab('Warranty', 'Serial', 'Expires'), summary,
        ];
        expect(matchingSheets(sheets, TEMPLATE, before)).toEqual(['Old', 'New']);
        // with a serial number last time, a name alone won't do
        const serials = saveTab(null, ['Serial', 'Hostname', 'Current Rack', 'Future Rack'],
          { Serial: 'Serial Number', Hostname: 'Asset Name', 'Current Rack': 'Source Rack', 'Future Rack': 'Destination Rack' });
        expect(matchingSheets(sheets.slice(1), TEMPLATE, serials)).toEqual(['Warranty']);
      });
    });

    it('names the only one there is, and none when nothing is saved or nothing fits', () => {
      expect(matchingSheets([cover, servers], TEMPLATE, saved)).toEqual(['Servers']);
      expect(matchingSheets([servers], TEMPLATE, saved)).toEqual(['Servers']);
      expect(matchingSheets([cover, empty], TEMPLATE, saved)).toEqual([]);
      expect(matchingSheets([cover, servers], TEMPLATE, null)).toEqual([]);
    });
  });
});
