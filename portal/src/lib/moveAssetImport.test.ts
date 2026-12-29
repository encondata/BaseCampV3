import { describe, expect, it } from 'vitest';

import { ApiError, type ImportJobOut, type ImportRowDetail } from './api';
import {
  checkHeadline, countDetails, etaSeconds, importErrorMessage, jobIsActive,
  jobProgressPct, missingMakeModels, reviewMakeModel, rowsPerSecond,
  suggestSplit,
} from './moveAssetImport';

const detail = (status: ImportRowDetail['status']): ImportRowDetail => ({
  row: 2, serial_number: 'sn', status, message: '',
});

const job = (over: Partial<ImportJobOut>): ImportJobOut => ({
  id: 'j1', initiative_id: 'i1', kind: 'move_assets', filename: 'ft.csv',
  options: {}, phase: 'validate', status: 'queued',
  total_rows: 0, processed_rows: 0, created_count: 0, updated_count: 0,
  error_count: 0, results: null, error: null,
  created_at: '2026-08-26T00:00:00Z', started_at: null, finished_at: null,
  ...over,
});

describe('countDetails', () => {
  it('tallies by status', () => {
    const details = [detail('created'), detail('created'), detail('updated'),
                     detail('review'), detail('error'), detail('conflict'),
                     detail('conflict'), detail('skipped'), detail('unchanged')];
    expect(countDetails(details)).toEqual(
      { created: 2, updated: 1, unchanged: 1, review: 1, error: 1, conflict: 2, skipped: 1 });
  });
  it('handles empty', () => {
    expect(countDetails([])).toEqual(
      { created: 0, updated: 0, unchanged: 0, review: 0, error: 0, conflict: 0, skipped: 0 });
  });
});

describe('checkHeadline', () => {
  const say = (importable: number, unchanged: number) =>
    checkHeadline(importable, unchanged, (rows) => `Ready to import ${rows}`, 'Nothing to import');

  it('names the unchanged rows after the ones to import, and never counts them as those', () => {
    expect(say(12, 40)).toBe('Ready to import 12 rows, 40 unchanged');
    expect(say(1, 1)).toBe('Ready to import 1 row, 1 unchanged');
  });
  it('says that there are only unchanged ones', () => {
    expect(say(0, 40)).toBe('No changes in 40 rows');
    expect(say(0, 1)).toBe('No changes in 1 row');
  });
  it('is as it was without any', () => {
    expect(say(12, 0)).toBe('Ready to import 12 rows');
    expect(say(1, 0)).toBe('Ready to import 1 rows');
    expect(say(0, 0)).toBe('Nothing to import');
  });
});

describe('job state helpers', () => {
  it('active for queued/running only', () => {
    expect(jobIsActive(job({ status: 'queued' }))).toBe(true);
    expect(jobIsActive(job({ status: 'running' }))).toBe(true);
    expect(jobIsActive(job({ status: 'completed' }))).toBe(false);
    expect(jobIsActive(job({ status: 'failed' }))).toBe(false);
    expect(jobIsActive(job({ status: 'cancelled' }))).toBe(false);
  });
  it('progress pct clamps and survives zero totals', () => {
    expect(jobProgressPct(job({ total_rows: 0 }))).toBe(0);
    expect(jobProgressPct(job({ total_rows: 200, processed_rows: 50 })))
      .toBe(25);
    expect(jobProgressPct(job({ total_rows: 10, processed_rows: 20 })))
      .toBe(100);
  });
});

describe('speed + eta', () => {
  it('averages recent samples', () => {
    const speed = rowsPerSecond([
      { at: 0, processed: 0 },
      { at: 2000, processed: 100 },
      { at: 4000, processed: 300 },
    ]);
    expect(speed).toBe(75);   // (50 + 100) / 2
  });
  it('needs two samples', () => {
    expect(rowsPerSecond([{ at: 0, processed: 0 }])).toBe(0);
  });
  it('eta from remaining rows', () => {
    const j = job({ total_rows: 1000, processed_rows: 250 });
    expect(etaSeconds(j, 75)).toBe(10);
    expect(etaSeconds(j, 0)).toBeNull();
  });
});

describe('importErrorMessage', () => {
  it('maps known codes', () => {
    // ApiError's real constructor is (status, code, detail) — api.ts:141 —
    // not (status, { code }) as a nested body; mirrors SiteBulkUpload's
    // mapError, which reads err.code directly.
    const err = new ApiError(422, 'not_a_move');
    expect(importErrorMessage(err)).toMatch(/move/i);
  });
  it('falls back for unknown input', () => {
    expect(importErrorMessage(new Error('boom'))).toMatch(/wrong/i);
  });
});

const R = (over: Record<string, unknown>) => ({
  row: 1, serial_number: 's', status: 'review',
  message: "Make/Model 'X' not found — needs review",
  match_method: 'review', serial_generated: false, ...over,
});

it('reviewMakeModel prefers the field, falls back to the message', () => {
  expect(reviewMakeModel(R({ make_model: 'HPE DL380' }) as never)).toBe('HPE DL380');
  expect(reviewMakeModel(R({
    message: "Make/Model 'Dell Dell PowerEdge R720' not found — needs review",
  }) as never)).toBe('Dell Dell PowerEdge R720');
  expect(reviewMakeModel(R({ message: 'Serial missing' }) as never)).toBeNull();
});

it('suggestSplit strips doubled makes and splits make/model', () => {
  expect(suggestSplit('Dell Dell PowerEdge R720'))
    .toEqual({ make: 'Dell', model: 'PowerEdge R720' });
  expect(suggestSplit('HPE DL380')).toEqual({ make: 'HPE', model: 'DL380' });
  expect(suggestSplit('Arista')).toEqual({ make: 'Arista', model: 'Arista' });
});

it('missingMakeModels groups case-insensitively with row lists', () => {
  const details = [
    R({ row: 5, make_model: 'Dell Dell PowerEdge R720',
        suggested_make: 'Dell', suggested_model: 'PowerEdge R720' }),
    R({ row: 9, message: "Make/Model 'dell dell poweredge r720' not found — needs review" }),
    R({ row: 12, make_model: 'HPE DL380' }),
    R({ row: 2, status: 'created', message: 'ok' }),
  ] as never[];
  const groups = missingMakeModels(details);
  expect(groups).toHaveLength(2);
  expect(groups[0]).toMatchObject({
    text: 'Dell Dell PowerEdge R720', rows: [5, 9],
    make: 'Dell', model: 'PowerEdge R720' });
  expect(groups[1]).toMatchObject({ text: 'HPE DL380', rows: [12] });
});
