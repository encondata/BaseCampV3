// @vitest-environment jsdom
/**
 * A client's raw From-To (F-T) and its next version, through the code behind
 * the pages that import one, up to what they send. The API's own test imports
 * the result for real (api/tests/test_raw_ft_end_to_end.py), so each version is
 * kept in api/tests/fixtures as the uploaded .xlsx and a .json with
 *
 *   ft         what goes up with the file
 *   held_back  the values of the columns that must not: IDRAC IP, MGMT 1, DATA 1
 *
 * These tests fail when the portal builds something else than what is kept.
 * After a deliberate change, write the files again (from portal/):
 *
 *     REGEN_RAW_FT=1 npx vitest run src/lib/ftConvert.fixture.test.ts
 *
 * and run the API's test. Everything in the lists is made up.
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { act, renderHook } from '@testing-library/react';
import * as XLSX from 'xlsx';
import { expect, it } from 'vitest';

import { useRawFtConvert } from '../components/bulk/rawFt/useRawFtConvert';
import { FT_TEMPLATE, xlsxFile } from '../test/rawFt';
import type { FtMatches } from './api';

const FIXTURES = join(__dirname, '../../../api/tests/fixtures');

const HEADERS = ['Hostname', 'Serial Number', 'Make', 'Model', 'Current Rack', 'Current RU', 'Future Rack', 'Future RU',
  'DCIM/Ownership', 'Notes', 'IDRAC IP', 'MGMT 1', 'DATA 1'];
const HELD_BACK = ['IDRAC IP', 'MGMT 1', 'DATA 1'];

/** The client's list, with the rack that db-01 goes to. */
const clientRows = (db01Rack: string): (string | number)[][] => [
  ['Example Corp move list'],
  [],
  HEADERS,
  ['db-01', 'EX-7001', 'Dell', 'PowerEdge R640', 'A01', 12, db01Rack, 20,
    'Database Team', 'Two power cords', '198.51.100.41', 'mgmt-zq7:gi0/41', 'core-zq7:eth1/41'],
  [],
  ['web-01', 'EX-7002', 'Dell', 'PowerEdge R640', 'A01', 3.5, 'F11', 22,
    'Web Team', '', '198.51.100.42', 'mgmt-zq7:gi0/42', 'core-zq7:eth1/42'],
  ['web-02', 700123456789, 'Dell', 'PowerEdge R640', 'A02', 8, 'F11', 24,
    'Web Team', 'Keep the rails', '198.51.100.43', 'mgmt-zq7:gi0/43', 'core-zq7:eth1/43'],
];

const heldBack = (rows: (string | number)[][]) =>
  rows.slice(3).flatMap((row) => HELD_BACK.map((h) => row[HEADERS.indexOf(h)])).filter((v) => v !== undefined);

/** The list dropped on the page of a move that remembers `saved`, with the matches it starts with. */
async function dropped(rows: (string | number)[][], saved: FtMatches | null) {
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(rows), 'Servers');
  const { result } = renderHook(() => useRawFtConvert(FT_TEMPLATE, saved));
  await act(async () => { await result.current.onFile(xlsxFile(wb, 'Example Corp F-T.xlsx')); });
  return result.current;
}

/** What is kept of a version is what the page sends for it now. */
async function expectKept(name: string, rows: (string | number)[][], page: ReturnType<typeof useRawFtConvert>) {
  const { file, ft } = page.upload()!;
  const bytes = new Uint8Array(await file.arrayBuffer());
  const fields = { ft, held_back: heldBack(rows) };
  const [xlsx, json] = [`${name}.xlsx`, `${name}.json`].map((f) => join(FIXTURES, f));
  if (process.env.REGEN_RAW_FT) {
    writeFileSync(xlsx, bytes);
    writeFileSync(json, `${JSON.stringify(fields, null, 2)}\n`);
  }
  // every cell with its type; how SheetJS packs them into a file is its own affair
  const cells = (data: Uint8Array) => XLSX.read(data, { type: 'array' }).Sheets;
  expect(cells(new Uint8Array(readFileSync(xlsx)))).toEqual(cells(bytes));
  expect(JSON.parse(readFileSync(json, 'utf8'))).toEqual(fields);
}

const FIRST = clientRows('F11');
const SECOND = clientRows('F12');

it('sends a first version as it is matched to start with', async () => {
  const page = await dropped(FIRST, null);
  expect(page.needsMatch).toBe(true);
  expect(page.conversion).toMatchObject({ kept: ['Notes'], stripped: HELD_BACK, blankRows: 1 });
  await expectKept('raw_ft_cleaned', FIRST, page);
});

it('sends the next version by the matches the move remembers, without asking', async () => {
  const { matches } = (await dropped(FIRST, null)).upload()!.ft;
  const page = await dropped(SECOND, { ...matches!, saved_at: '2026-12-28T15:00:00Z' });
  expect(page.autoMatched).toBe(true);
  await expectKept('raw_ft_cleaned_v2', SECOND, page);
});
