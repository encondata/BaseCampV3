import { describe, expect, it } from 'vitest';

import { passesColumnFilters } from './columnMenu';

import type { ProcessedScanRow, RawScanRow } from './api';
import { fullDateTime } from './format';
import {
  matchedHref, processedScanCellText, processedScanSearchText,
  PROCESSED_SCAN_GOD_FIELDS, rawScanCellText, rawScanSearchText, SCANS_ERRORS,
} from './scans';

const row: ProcessedScanRow = {
  id: 'p1', scanned_value: 'EPC-001', scan_type: 'rfid',
  scan_type_label: 'RFID', scan_type_color: '#1668a7',
  status: 'labeled', status_label: 'Labeled', status_color: '#178a4c',
  scanned_at: '2026-08-27T09:00:00Z', device_id: 'dock-1',
  operator_id: 'op1', operator_name: 'Op Erator',
  site_id: 's1', site_name: 'DC-East', location_detail: 'Dock 3',
  source: 'reader', raw_scan_id: 42, match_type: 'asset',
  match_type_label: 'Asset', match_type_color: '#178a4c',
  asset_id: 'a1', container_id: null, person_id: null,
  matched_name: 'srv-9', processed_at: '2026-08-27T09:01:00Z',
  archived_at: null, created_at: '2026-08-27T09:01:00Z', off_move: false,
};

describe('processedScanSearchText', () => {
  it('joins the searchable fields lowercased', () => {
    const t = processedScanSearchText(row);
    expect(t).toContain('epc-001');
    expect(t).toContain('srv-9');
    expect(t).toContain('dock-1');
    expect(t).toContain('dc-east');
    expect(t).toContain('op erator');
    expect(t).toContain('asset');
    expect(t).toContain('labeled');
  });
});

describe('processedScanCellText', () => {
  it('mirrors cell rendering including dashes', () => {
    expect(processedScanCellText(row, 'primary')).toBe('EPC-001');
    expect(processedScanCellText(row, 'match')).toBe('Asset');
    expect(processedScanCellText(row, 'matched')).toBe('srv-9');
    expect(processedScanCellText(row, 'scan_type')).toBe('RFID');
    expect(processedScanCellText(row, 'device')).toBe('dock-1');
    expect(processedScanCellText(row, 'operator')).toBe('Op Erator');
    expect(processedScanCellText(row, 'site')).toBe('DC-East');
    expect(processedScanCellText(row, 'location')).toBe('Dock 3');
    expect(processedScanCellText(row, 'source')).toBe('reader');
    expect(processedScanCellText(row, 'archived')).toBe('No');
    expect(processedScanCellText(row, 'status')).toBe('Labeled');
    expect(processedScanCellText({ ...row, status_label: null }, 'status')).toBe('—');
    expect(processedScanCellText(
      { ...row, matched_name: null }, 'matched')).toBe('—');
    expect(processedScanCellText(
      { ...row, operator_name: null }, 'operator')).toBe('—');
    expect(processedScanCellText({ ...row, location_detail: '' }, 'location'))
      .toBe('—');
  });
  it('formats the timestamp columns as local date and 24-hour time', () => {
    expect(processedScanCellText(row, 'scanned')).toBe(fullDateTime(row.scanned_at));
    expect(processedScanCellText(row, 'processed')).toBe(fullDateTime(row.processed_at));
    expect(processedScanCellText(row, 'scanned')).not.toMatch(/AM|PM/i);
  });
});

describe('matchedHref', () => {
  it('links each match type to its list page deep-link', () => {
    expect(matchedHref(row)).toBe('/assets?open=a1');
    expect(matchedHref({ ...row, match_type: 'container', asset_id: null,
      container_id: 'c1' })).toBe('/logistics/containers?open=c1');
    expect(matchedHref({ ...row, match_type: 'person', asset_id: null,
      person_id: 'x1' })).toBe('/people/users?open=x1');
    expect(matchedHref({ ...row, asset_id: null })).toBeNull();
  });
});

describe('god fields', () => {
  it('exposes exactly the PATCH surface', () => {
    const fields = PROCESSED_SCAN_GOD_FIELDS({
      sites: () => [{ value: 's1', label: 'DC-East' }],
      people: () => [{ value: 'op1', label: 'Op Erator' }],
    });
    expect(fields.map((f) => f.field).sort())
      .toEqual(['location_detail', 'operator_id', 'site_id']);
    const site = fields.find((f) => f.field === 'site_id')!;
    expect(site.column).toBe('site');
    expect(site.kind).toBe('combo');
    expect(site.fromRow(row)).toBe('s1');
  });
});

const rawRow: RawScanRow = {
  id: 1, scanned_value: 'EPC-001', scan_type: 'rfid',
  scan_type_label: 'RFID', scan_type_color: '#1668a7',
  status: 'labeled', status_label: 'Labeled', status_color: '#178a4c',
  scanned_at: '2026-08-27T09:00:00Z', device_id: 'dock-1',
  operator_id: 'op1', operator_name: 'Op Erator',
  site_id: 's1', site_name: 'DC-East', location_detail: 'Dock 3',
  source: 'reader', created_at: '2026-08-27T09:01:00Z',
};

describe('rawScanSearchText', () => {
  it('joins the searchable fields lowercased', () => {
    const t = rawScanSearchText(rawRow);
    expect(t).toContain('epc-001');
    expect(t).toContain('rfid');
    expect(t).toContain('dock-1');
    expect(t).toContain('op erator');
    expect(t).toContain('dc-east');
    expect(t).toContain('dock 3');
    expect(t).toContain('reader');
    expect(t).toContain('labeled');
  });
});

describe('rawScanCellText', () => {
  it('mirrors cell rendering including dashes', () => {
    expect(rawScanCellText(rawRow, 'primary')).toBe('EPC-001');
    expect(rawScanCellText(rawRow, 'scan_type')).toBe('RFID');
    expect(rawScanCellText(rawRow, 'device')).toBe('dock-1');
    expect(rawScanCellText(rawRow, 'operator')).toBe('Op Erator');
    expect(rawScanCellText(rawRow, 'site')).toBe('DC-East');
    expect(rawScanCellText(rawRow, 'location')).toBe('Dock 3');
    expect(rawScanCellText(rawRow, 'source')).toBe('reader');
    expect(rawScanCellText({ ...rawRow, device_id: '' }, 'device')).toBe('—');
    expect(rawScanCellText({ ...rawRow, operator_name: null }, 'operator'))
      .toBe('—');
    expect(rawScanCellText({ ...rawRow, location_detail: '' }, 'location'))
      .toBe('—');
    expect(rawScanCellText({ ...rawRow, source: '' }, 'source')).toBe('—');
    expect(rawScanCellText(rawRow, 'status')).toBe('Labeled');
    expect(rawScanCellText({ ...rawRow, status_label: null }, 'status')).toBe('—');
  });
  it('formats the timestamp columns as local date and 24-hour time', () => {
    expect(rawScanCellText(rawRow, 'scanned')).toBe(fullDateTime(rawRow.scanned_at));
    expect(rawScanCellText(rawRow, 'ingested')).toBe(fullDateTime(rawRow.created_at));
    expect(rawScanCellText(rawRow, 'ingested')).not.toMatch(/AM|PM/i);
  });
});

describe('SCANS_ERRORS', () => {
  it('covers the API error codes', () => {
    for (const code of ['processed_scan_not_found', 'site_not_found',
      'operator_not_found', 'location_detail_required', 'forbidden']) {
      expect(SCANS_ERRORS[code]).toBeTruthy();
    }
  });
});

describe('scan value column trims rfid padding only', () => {
  it('processed and raw rows', () => {
    expect(processedScanCellText({ ...row, scanned_value: '000000000000000000100418', scan_type: 'rfid' }, 'primary')).toBe('100418');
    expect(processedScanCellText({ ...row, scanned_value: '000123', scan_type: 'barcode' }, 'primary')).toBe('000123');
    expect(processedScanCellText({ ...row, scanned_value: '0000', scan_type: 'rfid' }, 'primary')).toBe('0');
    expect(rawScanCellText({ ...rawRow, scanned_value: '000000000000000000100418', scan_type: 'rfid' }, 'primary')).toBe('100418');
    expect(rawScanCellText({ ...rawRow, scanned_value: '000123', scan_type: 'barcode' }, 'primary')).toBe('000123');
  });
});

describe('off move', () => {
  const flagged: ProcessedScanRow = { ...row, id: 'p2', off_move: true };

  it('reads Yes/No in the Off move column and finds flagged rows by text', () => {
    expect(processedScanCellText(row, 'off_move')).toBe('No');
    expect(processedScanCellText(flagged, 'off_move')).toBe('Yes');
    expect(processedScanSearchText(flagged)).toContain('off move');
    expect(processedScanSearchText(row)).not.toContain('off move');
  });

  it('the column filter narrows the list to flagged rows', () => {
    const rows = [row, flagged];
    const kept = rows.filter((r) =>
      passesColumnFilters(r, { off_move: { values: ['Yes'] } }, processedScanCellText));
    expect(kept.map((r) => r.id)).toEqual(['p2']);
  });
});
