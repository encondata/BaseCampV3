import { describe, expect, it } from 'vitest';

import type { FtChanges } from './api';
import { ftChangeList, ftChangesText } from './ftChanges';

const changes = (fields: Record<string, unknown>): FtChanges =>
  ({ job_id: 'j1', status: 'racked', fields } as FtChanges);
const to = (from: unknown, next: unknown) => ({ from, to: next });

/** Every field the importer records, in the order its JSON column hands them back (not ours). */
const ALL = changes({
  owner: to('Platform', null), source_ru: to(12, null), cable_info: { changed: true },
  source_pod: to('14', null), disposition: to('Relocate', null), source_rack: to('A1', null),
  priority_wave: to('Wave 1', null), destination_ru: to(24.5, 3), destination_pod: to('9', null),
  source_position: to('Front', null), vendor_involved: to(true, false),
  destination_rack: to('B1', 'B2'), destination_position: to(null, 'Rear'),
});

describe('ftChangesText', () => {
  it("says every change in the words and the order of the importer's message, one per line", () => {
    // "; " joins them in the message: api/tests/test_move_asset_import_updates.py
    expect(ftChangesText(ALL).split('\n')).toEqual([
      'Source Pod: 14 → blank', 'Source Rack: A1 → blank', 'Source RU: 12 → blank',
      'Source Position: Front → blank', 'Destination Pod: 9 → blank', 'Destination Rack: B1 → B2',
      'Destination RU: 24.5 → 3', 'Destination Position: blank → Rear', 'Wave: Wave 1 → blank',
      'Disposition: Relocate → blank', 'Owner: Platform → blank', 'Cable info changed',
      'Vendor Involvement: Yes → No',
    ]);
  });

  it('is empty when there is no record', () => {
    expect(ftChangesText(null)).toBe('');
  });
});

describe('ftChangeList', () => {
  const values = (fields: Record<string, unknown>) =>
    ftChangeList(changes(fields)).map((c) => [c.label, c.values]);

  it('writes values as the importer does', () => {
    expect(values({
      destination_ru: to(12, 3.5), destination_rack: to(null, 'B2'), owner: to('', 'Ops'),
      vendor_involved: to(null, true),
    })).toEqual([
      ['Destination Rack', 'blank → B2'], ['Destination RU', '12 → 3.5'], ['Owner', 'blank → Ops'],
      ['Vendor Involvement', 'blank → Yes'],
    ]);
  });

  it('never has the values of the cable info, whatever the record holds', () => {
    expect(values({ cable_info: { changed: true } })).toEqual([['Cable info', null]]);
    const held = changes({ cable_info: to('{"data_1": "sw1:eth1/1"}', '{"data_1": "sw2:eth4/7"}') });
    expect(ftChangeList(held)).toEqual([{ field: 'cable_info', label: 'Cable info', values: null }]);
    expect(ftChangesText(held)).toBe('Cable info changed');
  });

  it('shows a field it does not know last, by its own key with spaces', () => {
    expect(values({ asset_tag_note: to('a', 'b'), vendor_involved: to(false, true), power: { changed: true } })).toEqual([
      ['Vendor Involvement', 'No → Yes'], ['asset tag note', 'a → b'], ['power', null],
    ]);
  });
});
