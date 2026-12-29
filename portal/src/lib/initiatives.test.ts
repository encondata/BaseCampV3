import { afterEach, describe, expect, it, vi } from 'vitest';

import type { InitiativeAssetRow, InitiativeItem, StatusValue } from './api';
import {
  buildInitiativeTree, COLLAPSED_KEY, compareMoveAssetTimes, derivedSpan, deviceListRows, formFromInitiative,
  initiativeCellText, initiativePayload, initiativeSearchText, legendCategories,
  MOVE_ASSET_COLUMNS, MOVE_ASSET_EDIT_FIELDS, moveAssetCellText, moveAssetProgress, moveAssetStatusBreakdown,
  nodeBlocks, partnerOptionsForRole, rackLayout, readCollapsed, ruSlot, sectionsForType,
  siteOptionsForClient, writeCollapsed,
} from './initiatives';
import type { InitiativeTreeRow, RackBlock, RackChild, TreeItem } from './initiatives';

const row: InitiativeItem = {
  id: 'i1', name: 'Denver DC migration', description: null,
  initiative_type: 'move', type_label: 'Move', type_color: '#a36207',
  sub_type: 'migration', sub_type_label: 'Migration', sub_type_color: '#0f7c86',
  status: 'in_progress', status_label: 'In progress', status_color: '#1668a7',
  color: null,
  client_id: 'c1', client_name: 'Acme', site_id: null, site_name: null,
  location: 'Denver, CO',
  scheduled_start: '2026-09-01T00:00:00Z', scheduled_end: null,
  sky_command_project_id: null,
  origin_site_id: 's1', origin_site_name: 'DC-East',
  destination_site_id: 's2', destination_site_name: 'DC-West',
  real_start_at: null, real_end_at: null, priority_devices: true,
  shipping_types: ['truck', 'rail'],
  shipping_partner_id: null, shipping_partner_name: null,
  origin_tech_partner_id: null, origin_cable_partner_id: null,
  origin_logistics_partner_id: null, destination_tech_partner_id: null,
  destination_cable_partner_id: null, destination_logistics_partner_id: null,
  origin_vendor_involved: null, destination_vendor_involved: null,
  people_count: 3, links_count: 1,
  parent_id: null, parent_role: null,
  archived_at: null, created_at: '2026-08-24T00:00:00Z',
};

describe('initiativeSearchText', () => {
  it('joins the searchable fields lowercased', () => {
    const t = initiativeSearchText(row);
    expect(t).toContain('denver dc migration');
    expect(t).toContain('move');
    expect(t).toContain('acme');
    expect(t).toContain('dc-east');
    expect(t).toContain('in progress');
  });
});

describe('initiativeCellText', () => {
  it('mirrors cell rendering including dashes', () => {
    expect(initiativeCellText(row, 'primary')).toBe('Denver DC migration');
    expect(initiativeCellText(row, 'type')).toBe('Move');
    expect(initiativeCellText(row, 'sub_type')).toBe('Migration');
    expect(initiativeCellText(row, 'status')).toBe('In progress');
    expect(initiativeCellText(row, 'client')).toBe('Acme');
    expect(initiativeCellText(row, 'site')).toBe('');
    expect(initiativeCellText(row, 'start')).toBe('2026-09-01');
    expect(initiativeCellText({ ...row, scheduled_start: null }, 'start'))
      .toBe('—');
    expect(initiativeCellText(row, 'origin')).toBe('DC-East');
    expect(initiativeCellText(row, 'people')).toBe('3');
    expect(initiativeCellText(row, 'archived')).toBe('No');
  });

  it('maps shipping keys to labels via the vocab map', () => {
    const labels = { truck: 'Truck', rail: 'Rail' };
    expect(initiativeCellText(row, 'shipping', labels)).toBe('Truck, Rail');
    expect(initiativeCellText({ ...row, shipping_types: [] }, 'shipping', labels))
      .toBe('—');
  });

  it('falls back to the raw key when a label is missing', () => {
    expect(initiativeCellText(row, 'shipping', { truck: 'Truck' }))
      .toBe('Truck, rail');
    expect(initiativeCellText(row, 'shipping')).toBe('truck, rail');
  });
});

describe('sectionsForType', () => {
  it('shows the project field only for projects, move block only for moves', () => {
    expect(sectionsForType('project')).toEqual({ project: true, move: false });
    expect(sectionsForType('move')).toEqual({ project: false, move: true });
    expect(sectionsForType('event')).toEqual({ project: false, move: false });
  });
});

describe('form round-trip', () => {
  it('defaults for create mode', () => {
    const f = formFromInitiative(null);
    expect(f.initiative_type).toBe('project');
    expect(f.status).toBe('planned');
    expect(f.shipping_types).toEqual([]);
    expect(f.priority_devices).toBe(false);
  });

  it('loads dates as YYYY-MM-DD and rebuilds a payload with nulls', () => {
    const f = formFromInitiative(row);
    expect(f.scheduled_start).toBe('2026-09-01');
    const p = initiativePayload({ ...f, location: '  ' });
    expect(p.name).toBe('Denver DC migration');
    expect(p.location).toBeNull();
    expect(p.scheduled_start).toBe('2026-09-01');
    expect(p.scheduled_end).toBeNull();
    expect(p.shipping_types).toEqual(['truck', 'rail']);
    expect(p.priority_devices).toBe(true);
  });

  it('starts create mode with no color and reads the stored one back', () => {
    expect(formFromInitiative(null).color).toBe('');
    expect(formFromInitiative({ ...row, color: '#8b3fb8' }).color)
      .toBe('#8b3fb8');
    // an initiative that has never been colored stays "never set" — the
    // modal does the status-color falling back, the form state does not
    expect(formFromInitiative({ ...row, color: null }).color).toBe('');
  });

  it('carries the color in the payload, blank meaning "no color"', () => {
    const f = formFromInitiative({ ...row, color: '#8b3fb8' });
    expect(initiativePayload(f).color).toBe('#8b3fb8');
    // same contract as every other optional field here: the whole form
    // goes on the wire, blank as null (POST drops it, PATCH clears)
    expect(initiativePayload({ ...f, color: '' }).color).toBeNull();
    expect(initiativePayload({ ...f, color: '   ' }).color).toBeNull();
  });
});

describe('siteOptionsForClient', () => {
  const site = (id: string, name: string, clientIds: string[],
                archived = false) => ({
    id, name, archived_at: archived ? '2026-01-01T00:00:00Z' : null,
    clients: clientIds.map((c) => ({ client_id: c, name: `Org ${c}` })),
  }) as unknown as import('./api').SiteItem;

  const sites = [
    site('s1', 'DC-East', ['acme']),
    site('s2', 'DC-West', []),
    site('s3', 'DC-North', ['acme']),
    site('s4', 'DC-Old', ['acme'], true),
  ];

  it('lists the selected client\'s sites first, everything still present', () => {
    const opts = siteOptionsForClient(sites, 'acme');
    expect(opts.map((o) => o.value)).toEqual(['s1', 's3', 's2']);
    expect(opts[0].sub).toBe('Client site');
    expect(opts[2].sub).toBeUndefined();
  });

  it('plain alphabetical-ish passthrough with no client selected', () => {
    const opts = siteOptionsForClient(sites, '');
    expect(opts.map((o) => o.value)).toEqual(['s1', 's2', 's3']);
    expect(opts.every((o) => o.sub === undefined)).toBe(true);
  });

  it('hides archived sites unless one is the current value', () => {
    expect(siteOptionsForClient(sites, 'acme').map((o) => o.value))
      .not.toContain('s4');
    expect(siteOptionsForClient(sites, 'acme', 's4').map((o) => o.value))
      .toContain('s4');
  });

  it('falls back to the plain list when the client has no assigned sites', () => {
    const opts = siteOptionsForClient(sites, 'globex');
    expect(opts.map((o) => o.value)).toEqual(['s1', 's2', 's3']);
    expect(opts.every((o) => o.sub === undefined)).toBe(true);
  });
});

describe('partnerOptionsForRole', () => {
  const partner = (id: string, name: string, tags: string[],
                   archived = false) => ({
    id, name, archived_at: archived ? '2026-01-01T00:00:00Z' : null,
    partner_types: tags,
  });

  const partners = [
    partner('p1', 'CableCo', ['Cable', 'Staffing']),
    partner('p2', 'FreightFast', ['Logistics']),
    partner('p3', 'GeneralCo', []),
    partner('p4', 'OldCable', ['Cable'], true),
  ];

  it('lists role-matching partners first, tagged with the matching function', () => {
    const opts = partnerOptionsForRole(partners, ['cable']);
    expect(opts.map((o) => o.value)).toEqual(['p1', 'p2', 'p3']);
    expect(opts[0].sub).toBe('Cable');
    expect(opts[1].sub).toBeUndefined();
  });

  it('shipping matches logistics-tagged partners too', () => {
    const opts = partnerOptionsForRole(partners, ['shipping', 'logistics']);
    expect(opts[0].value).toBe('p2');
    expect(opts[0].sub).toBe('Logistics');
  });

  it('plain list when nothing matches; archived hidden unless current', () => {
    const opts = partnerOptionsForRole(partners, ['tech']);
    expect(opts.map((o) => o.value)).toEqual(['p1', 'p2', 'p3']);
    expect(opts.every((o) => o.sub === undefined)).toBe(true);
    expect(partnerOptionsForRole(partners, ['cable'], 'p4').map((o) => o.value))
      .toContain('p4');
  });
});

/* ── move assets ──────────────────────────────────────────────────── */

function assetRow(overrides: Partial<InitiativeAssetRow> = {}): InitiativeAssetRow {
  return {
    id: 'ia1', asset_id: 'a1',
    priority_wave: 'Wave 1', disposition: 'Relocate', owner: 'Jane Doe',
    source_pod: null, destination_pod: null,
    source_rack: 'BJ08', source_ru: 12, source_verified: true,
    source_position: 'front',
    destination_rack: '11.01.01.01A.02', destination_ru: 8.5,
    destination_verified: false, destination_position: null,
    cable_info: 'patched', vendor_involved: true,
    status: 'racked', status_label: 'Racked', status_color: '#273FF5',
    created_at: '2026-08-20T00:00:00Z', updated_at: '2026-08-21T00:00:00Z',
    ft_updated_at: null, ft_location_changed: false, ft_changes: null, ft_flagged: false,
    asset: {
      id: 'a1', legacy_id: 4021, serial_number: 'SN-001', name: 'Server A',
      rfid_tag: 'RFID-1', pod_number: null, model_make: 'Dell', model_name: 'R740',
      ru_size: 2, model_form_factor: null, location_detail: 'Row 3', client_name: 'Acme',
      model_category: null, model_category_label: null, model_category_color: null,
      status: 'active', status_label: 'Active', status_color: '#31F527',
    },
    ...overrides,
  };
}

function statusValue(key: string, progress_weight: number | null): StatusValue {
  return {
    record_type: 'asset', key, label: key, description: '',
    color: '#000000', sort_order: 0, is_active: true, usage_count: null,
    progress_weight, availability: null,
  };
}

describe('moveAssetProgress', () => {
  it('is all-zero for no rows', () => {
    expect(moveAssetProgress([], [])).toEqual({ pct: 0, countable: 0 });
  });

  it('averages weights across mixed statuses', () => {
    const statuses = [statusValue('racked', 40), statusValue('staged', 60)];
    const rows = [assetRow({ status: 'racked' }), assetRow({ status: 'staged' })];
    expect(moveAssetProgress(rows, statuses)).toEqual({ pct: 50, countable: 2 });
  });

  it('excludes null-weight rows from BOTH numerator and denominator', () => {
    // If the null-weight row were merely zero-weighted (not excluded), pct
    // would be (50 + 0) / 2 = 25 and countable would be 2. Exclusion means
    // the excluded row disappears entirely: pct = 50/1 = 50, countable = 1.
    const statuses = [statusValue('racked', 50), statusValue('historical', null)];
    const rows = [assetRow({ status: 'racked' }), assetRow({ status: 'historical' })];
    expect(moveAssetProgress(rows, statuses)).toEqual({ pct: 50, countable: 1 });
  });

  it('counts a stale status key (absent from statuses) as weight 0, but countable', () => {
    // Distinct from null-weight exclusion above: a stale key IS countable
    // (contributes 0 to the sum, +1 to the denominator), so it drags the
    // average down rather than disappearing from it.
    const statuses = [statusValue('racked', 80)];
    const rows = [assetRow({ status: 'racked' }), assetRow({ status: 'retired_v1' })];
    expect(moveAssetProgress(rows, statuses)).toEqual({ pct: 40, countable: 2 });
  });

  it('is countable: 0 when every row has a null-weight status', () => {
    const statuses = [statusValue('historical', null), statusValue('location_collision', null)];
    const rows = [
      assetRow({ status: 'historical' }),
      assetRow({ status: 'location_collision' }),
    ];
    expect(moveAssetProgress(rows, statuses)).toEqual({ pct: 0, countable: 0 });
  });

  it('rounds a non-integer average to the nearest percent', () => {
    const statuses = [statusValue('a', 33), statusValue('b', 34), statusValue('c', 34)];
    const rows = [
      assetRow({ status: 'a' }), assetRow({ status: 'b' }), assetRow({ status: 'c' }),
    ];
    // (33 + 34 + 34) / 3 = 33.66... -> rounds to 34
    expect(moveAssetProgress(rows, statuses)).toEqual({ pct: 34, countable: 3 });
  });
});

/** Same StatusValue fixture as `statusValue` above, but with label/color/
 *  sort_order overridable — the breakdown tests care about ordering and
 *  vocab-sourced label/color, which `statusValue`'s plain (key, weight)
 *  signature doesn't expose. */
function vocabStatus(
  key: string, label: string, color: string, sort_order: number,
): StatusValue {
  return { ...statusValue(key, null), label, color, sort_order };
}

describe('moveAssetStatusBreakdown', () => {
  it('is empty for no rows', () => {
    expect(moveAssetStatusBreakdown([], [])).toEqual([]);
  });

  it('orders entries by vocabulary sort_order, one per status with count > 0', () => {
    // Vocab order is staged (0) then racked (1); rows arrive racked-first,
    // so a naive row-order implementation would get this backwards.
    const statuses = [
      vocabStatus('staged', 'Staged', '#111111', 0),
      vocabStatus('racked', 'Racked', '#222222', 1),
    ];
    const rows = [
      assetRow({ status: 'racked' }),
      assetRow({ status: 'staged' }),
      assetRow({ status: 'staged' }),
    ];
    const result = moveAssetStatusBreakdown(rows, statuses);
    expect(result).toEqual([
      { key: 'staged', label: 'Staged', color: '#111111', count: 2, pct: (2 / 3) * 100 },
      { key: 'racked', label: 'Racked', color: '#222222', count: 1, pct: (1 / 3) * 100 },
    ]);
  });

  it('omits a vocab status with zero matching rows', () => {
    const statuses = [
      vocabStatus('racked', 'Racked', '#222222', 0),
      vocabStatus('staged', 'Staged', '#111111', 1),
    ];
    const rows = [assetRow({ status: 'racked' }), assetRow({ status: 'racked' })];
    const result = moveAssetStatusBreakdown(rows, statuses);
    expect(result.map((e) => e.key)).toEqual(['racked']);
    expect(result[0]).toEqual({ key: 'racked', label: 'Racked', color: '#222222', count: 2, pct: 100 });
  });

  it('a stale status key (absent from statuses) gets its own entry via row fallback, appended last', () => {
    const statuses = [vocabStatus('racked', 'Racked', '#222222', 0)];
    const rows = [
      assetRow({ status: 'racked' }),
      assetRow({
        status: 'retired_v1', status_label: 'Retired V1', status_color: '#999999',
      }),
    ];
    const result = moveAssetStatusBreakdown(rows, statuses);
    expect(result).toEqual([
      { key: 'racked', label: 'Racked', color: '#222222', count: 1, pct: 50 },
      { key: 'retired_v1', label: 'Retired V1', color: '#999999', count: 1, pct: 50 },
    ]);
  });
});

describe('moveAssetCellText', () => {
  it('reads default-column values, including nested asset fields', () => {
    const row = assetRow();
    expect(moveAssetCellText(row, 'asset_id')).toBe('4021');
    expect(moveAssetCellText(row, 'asset_name')).toBe('Server A');
    expect(moveAssetCellText(row, 'serial')).toBe('SN-001');
    expect(moveAssetCellText(row, 'make_model')).toBe('Dell R740');
    expect(moveAssetCellText(row, 'status')).toBe('Racked');
    expect(moveAssetCellText(row, 'source_rack')).toBe('BJ08');
    expect(moveAssetCellText(row, 'destination_rack')).toBe('11.01.01.01A.02');
  });

  it('renders RU numbers as plain strings, decimals included', () => {
    const row = assetRow({ source_ru: 12, destination_ru: 8.5 });
    expect(moveAssetCellText(row, 'source_ru')).toBe('12');
    expect(moveAssetCellText(row, 'destination_ru')).toBe('8.5');
  });

  it('falls back to — for missing RU', () => {
    const row = assetRow({ source_ru: null, destination_ru: null });
    expect(moveAssetCellText(row, 'source_ru')).toBe('—');
    expect(moveAssetCellText(row, 'destination_ru')).toBe('—');
  });

  it('renders booleans as Yes/No/—', () => {
    const yes = assetRow({ source_verified: true, destination_verified: false,
                           vendor_involved: null });
    expect(moveAssetCellText(yes, 'source_verified')).toBe('Yes');
    expect(moveAssetCellText(yes, 'destination_verified')).toBe('No');
    expect(moveAssetCellText(yes, 'vendor_involved')).toBe('—');
  });

  it('reads optional-column values, including nested asset fields', () => {
    const row = assetRow();
    expect(moveAssetCellText(row, 'wave')).toBe('Wave 1');
    expect(moveAssetCellText(row, 'disposition')).toBe('Relocate');
    expect(moveAssetCellText(row, 'owner')).toBe('Jane Doe');
    expect(moveAssetCellText(row, 'source_position')).toBe('front');
    expect(moveAssetCellText(row, 'destination_position')).toBe('—');
    expect(moveAssetCellText(row, 'cable_info')).toBe('patched');
    expect(moveAssetCellText(row, 'asset_status')).toBe('Active');
    expect(moveAssetCellText(row, 'rfid_tag')).toBe('RFID-1');
    expect(moveAssetCellText(row, 'location')).toBe('Row 3');
    expect(moveAssetCellText(row, 'client')).toBe('Acme');
    expect(moveAssetCellText(row, 'added')).toBe(new Date(row.created_at).toLocaleDateString());
    expect(moveAssetCellText(row, 'updated')).toBe(new Date(row.updated_at).toLocaleDateString());
  });

  it('falls back to — for missing nested/optional text fields', () => {
    const row = assetRow({
      priority_wave: null, disposition: null, owner: null,
      source_rack: null, destination_rack: null, cable_info: null,
      asset: { ...assetRow().asset, legacy_id: null, name: null,
                serial_number: null, model_make: null, model_name: null,
                rfid_tag: null, location_detail: null, client_name: null },
    });
    expect(moveAssetCellText(row, 'asset_id')).toBe('—');
    expect(moveAssetCellText(row, 'asset_name')).toBe('—');
    expect(moveAssetCellText(row, 'serial')).toBe('—');
    expect(moveAssetCellText(row, 'make_model')).toBe('—');
    expect(moveAssetCellText(row, 'wave')).toBe('—');
    expect(moveAssetCellText(row, 'disposition')).toBe('—');
    expect(moveAssetCellText(row, 'owner')).toBe('—');
    expect(moveAssetCellText(row, 'source_rack')).toBe('—');
    expect(moveAssetCellText(row, 'destination_rack')).toBe('—');
    expect(moveAssetCellText(row, 'cable_info')).toBe('—');
    expect(moveAssetCellText(row, 'rfid_tag')).toBe('—');
    expect(moveAssetCellText(row, 'location')).toBe('—');
    expect(moveAssetCellText(row, 'client')).toBe('—');
  });

  it('returns empty string for an unknown column key', () => {
    expect(moveAssetCellText(assetRow(), 'nonsense')).toBe('');
  });

  it('reads the pod columns, dashing when blank', () => {
    const row = assetRow({ source_pod: '14', destination_pod: null,
                           asset: { ...assetRow().asset, pod_number: '3' } });
    expect(moveAssetCellText(row, 'source_pod')).toBe('14');
    expect(moveAssetCellText(row, 'destination_pod')).toBe('—');
    expect(moveAssetCellText(row, 'pod_number')).toBe('3');
  });
});

describe('MOVE_ASSET_EDIT_FIELDS', () => {
  const lookups = { statuses: () => [{ value: 'racked', label: 'Racked' }] };
  const fields = MOVE_ASSET_EDIT_FIELDS(lookups);
  const fieldFor = (column: string) => fields.find((f) => f.column === column)!;

  it('covers exactly the 16 per-move fields, none of the asset-identity columns', () => {
    expect(fields.map((f) => f.column).sort()).toEqual([
      'cable_info', 'destination_pod', 'destination_position', 'destination_rack',
      'destination_ru', 'destination_verified', 'disposition', 'owner',
      'source_pod', 'source_position', 'source_rack', 'source_ru',
      'source_verified', 'status', 'vendor_involved', 'wave',
    ].sort());
  });

  it('maps tri-state booleans to yes/no/blank for fromRow, and back via toPatch', () => {
    const verified = fieldFor('source_verified');
    expect(verified.fromRow(assetRow({ source_verified: true }))).toBe('yes');
    expect(verified.fromRow(assetRow({ source_verified: false }))).toBe('no');
    expect(verified.fromRow(assetRow({ source_verified: null }))).toBe('');
    expect(verified.toPatch?.('yes')).toBe(true);
    expect(verified.toPatch?.('no')).toBe(false);
    expect(verified.toPatch?.('')).toBeNull();

    const vendor = fieldFor('vendor_involved');
    expect(vendor.fromRow(assetRow({ vendor_involved: null }))).toBe('');
    expect(vendor.fromRow(assetRow({ vendor_involved: true }))).toBe('yes');
  });

  it('round-trips RU numbers as plain strings, blank for null, rejects non-numbers', () => {
    const ru = fieldFor('source_ru');
    expect(ru.fromRow(assetRow({ source_ru: 8.5 }))).toBe('8.5');
    expect(ru.fromRow(assetRow({ source_ru: null }))).toBe('');
    expect(ru.toPatch?.('12')).toBe(12);
    expect(ru.toPatch?.('')).toBeNull();
    expect(() => ru.toPatch?.('abc')).toThrow();
  });

  it('status is a select field sourced from the passed-in lookup', () => {
    const status = fieldFor('status');
    expect(status.kind).toBe('select');
    expect(status.fromRow(assetRow({ status: 'complete' }))).toBe('complete');
    expect(status.options?.()).toEqual([{ value: 'racked', label: 'Racked' }]);
  });

  it('plain text fields pass row values straight through, blank for null', () => {
    expect(fieldFor('wave').fromRow(assetRow({ priority_wave: 'Wave 2' }))).toBe('Wave 2');
    expect(fieldFor('wave').fromRow(assetRow({ priority_wave: null }))).toBe('');
    expect(fieldFor('owner').fromRow(assetRow({ owner: null }))).toBe('');
    expect(fieldFor('disposition').fromRow(assetRow({ disposition: null }))).toBe('');
    expect(fieldFor('source_rack').fromRow(assetRow({ source_rack: null }))).toBe('');
    expect(fieldFor('destination_rack').fromRow(assetRow({ destination_rack: null }))).toBe('');
    expect(fieldFor('source_position').fromRow(assetRow({ source_position: null }))).toBe('');
    expect(fieldFor('destination_position')
      .fromRow(assetRow({ destination_position: null }))).toBe('');
    expect(fieldFor('cable_info').fromRow(assetRow({ cable_info: null }))).toBe('');
  });
});

/* ── rack view (Task 6) — pure placement math the RackViewModal renders
      from; TDD'd here per the plan since pages stay thin. ────────────── */

describe('rackLayout', () => {
  it('matches only rows whose rack+side equals the requested name, with a non-null RU', () => {
    const rows = [
      assetRow({ id: 'a', source_rack: 'BJ08', source_ru: 10 }),
      assetRow({ id: 'b', source_rack: 'BJ08', source_ru: null }), // no RU — excluded
      assetRow({ id: 'c', source_rack: 'OTHER', source_ru: 5 }), // wrong rack — excluded
      assetRow({ id: 'd', source_rack: null, source_ru: null,
                 destination_rack: 'BJ08', destination_ru: 3 }), // wrong side
    ];
    expect(rackLayout(rows, 'BJ08', 'source').map((b) => b.id)).toEqual(['a']);
  });

  it('reads the matching side\'s rack/RU (not the other side\'s)', () => {
    const rows = [
      assetRow({ id: 'a', source_rack: 'BJ08', source_ru: 10,
                 destination_rack: 'BJ08', destination_ru: 20 }),
    ];
    expect(rackLayout(rows, 'BJ08', 'destination').map((b) => b.ru)).toEqual([20]);
  });

  it('attaches a node at N.x as a child of the block that starts at N', () => {
    const rows = [
      assetRow({ id: 'ch', source_rack: 'BJ08', source_ru: 33,
                 asset: { ...assetRow().asset, name: 'chassis', ru_size: 4 } }),
      assetRow({ id: 'n2', source_rack: 'BJ08', source_ru: 33.2, source_verified: false,
                 asset: { ...assetRow().asset, name: 'node-2', serial_number: 'S2', ru_size: null } }),
      assetRow({ id: 'n1', source_rack: 'BJ08', source_ru: 33.1, source_verified: true,
                 asset: { ...assetRow().asset, name: 'node-1', serial_number: 'S1', ru_size: null } }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => b.id)).toEqual(['ch']);
    expect(blocks[0].children.map((c) => [c.id, c.slot, c.label, c.serial, c.verified]))
      .toEqual([['n1', 1, 'node-1', 'S1', true], ['n2', 2, 'node-2', 'S2', false]]);
    expect(blocks[0].slot).toBe(0);
    expect(blocks[0].orphan).toBe(null);
  });

  it('draws a node with no block at its RU as a 1U orphan block at the base', () => {
    const rows = [assetRow({ id: 'a', source_rack: 'BJ08', source_ru: 8.5,
                             asset: { ...assetRow().asset, ru_size: 2 } })];
    const [b] = rackLayout(rows, 'BJ08', 'source');
    expect([b.ru, b.slot, b.height, b.orphan, b.children])
      .toEqual([8, 5, 1, 'no_chassis', []]);
  });

  it('two whole-RU blocks at the same base: the first in row order adopts the node', () => {
    const rows = [
      assetRow({ id: 'b1', source_rack: 'BJ08', source_ru: 10, source_position: 'front' }),
      assetRow({ id: 'b2', source_rack: 'BJ08', source_ru: 10, source_position: 'front' }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 10.1, source_position: 'front' }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => b.id)).toEqual(['b1', 'b2']);
    expect(blocks[0].children.map((c) => c.id)).toEqual(['n']);
    expect(blocks[1].children).toEqual([]);
  });

  it('a rear node attaches to the rear block at its base, not the front one', () => {
    const rows = [
      assetRow({ id: 'front', source_rack: 'BJ08', source_ru: 20, source_position: 'front' }),
      assetRow({ id: 'rear', source_rack: 'BJ08', source_ru: 20, source_position: 'rear' }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 20.1, source_position: 'rear' }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => b.id)).toEqual(['front', 'rear']);
    expect(blocks[0].children).toEqual([]);
    expect(blocks[1].children.map((c) => [c.id, c.position])).toEqual([['n', 'rear']]);
  });

  it('a blank-position node attaches to the rear chassis at its base when no front block starts there', () => {
    // A blank position note is UNSTATED, not "front": the node plainly
    // sits in the only chassis that starts at its RU.
    const rows = [
      assetRow({ id: 'ch', source_rack: 'BJ08', source_ru: 25, source_position: 'rear',
                 asset: { ...assetRow().asset, ru_size: 2 } }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 25.1, source_position: null }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => b.id)).toEqual(['ch']);
    expect(blocks[0].children.map((c) => [c.id, c.position])).toEqual([['n', null]]);
  });

  it('a blank-position node prefers the front chassis when both sides have one at that RU', () => {
    const rows = [
      assetRow({ id: 'front', source_rack: 'BJ08', source_ru: 25, source_position: 'front' }),
      assetRow({ id: 'rear', source_rack: 'BJ08', source_ru: 25, source_position: 'rear' }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 25.1, source_position: '  ' }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks[0].children.map((c) => c.id)).toEqual(['n']);
    expect(blocks[1].children).toEqual([]);
  });

  it('a node with only an opposite-side block at its base is an orphan on its own side', () => {
    const rows = [
      assetRow({ id: 'front', source_rack: 'BJ08', source_ru: 30, source_position: 'front' }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 30.2, source_position: 'rear' }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => [b.id, b.orphan, b.position]))
      .toEqual([['front', null, 'front'], ['n', 'no_chassis', 'rear']]);
    expect(blocks[0].children).toEqual([]);
  });

  it('a node-form-factor model at an integer RU draws with the orphan marker', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 12,
      asset: { ...assetRow().asset, ru_size: 2, model_form_factor: 'node' },
    })];
    const [b] = rackLayout(rows, 'BJ08', 'source');
    // it keeps its height and can still be a parent; only the marker changes
    expect([b.ru, b.slot, b.height, b.orphan]).toEqual([12, 0, 2, 'form_factor']);
  });

  it('a standalone-form-factor model at a fractional RU is not adopted and draws as an orphan', () => {
    const rows = [
      assetRow({ id: 'ch', source_rack: 'BJ08', source_ru: 40,
                 asset: { ...assetRow().asset, ru_size: 2, model_form_factor: 'chassis' } }),
      assetRow({ id: 'sa', source_rack: 'BJ08', source_ru: 40.1,
                 asset: { ...assetRow().asset, ru_size: null, model_form_factor: 'standalone' } }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => [b.id, b.ru, b.slot, b.orphan]))
      .toEqual([['ch', 40, 0, null], ['sa', 40, 1, 'form_factor']]);
    expect(blocks[0].children).toEqual([]);
  });

  it('a node whose RU is only covered from below is still an orphan (no block STARTS there)', () => {
    const rows = [
      assetRow({ id: 'srv', source_rack: 'BJ08', source_ru: 32,
                 asset: { ...assetRow().asset, ru_size: 2 } }),
      assetRow({ id: 'n', source_rack: 'BJ08', source_ru: 33.1 }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.map((b) => [b.id, b.orphan]))
      .toEqual([['srv', null], ['n', 'no_chassis']]);
  });

  it('ruSlot splits base and slot', () => {
    expect(ruSlot(33.4)).toEqual({ base: 33, slot: 4 });
    expect(ruSlot(10)).toEqual({ base: 10, slot: 0 });
    expect(ruSlot(5.3000001)).toEqual({ base: 5, slot: 3 });
  });

  it('defaults block height to 1 when the asset model has no ru_size', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 10,
      asset: { ...assetRow().asset, ru_size: null },
    })];
    expect(rackLayout(rows, 'BJ08', 'source')[0].height).toBe(1);
  });

  it('uses the asset model ru_size as block height when present', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 10,
      asset: { ...assetRow().asset, ru_size: 4 },
    })];
    expect(rackLayout(rows, 'BJ08', 'source')[0].height).toBe(4);
  });

  it('maps the matching side\'s verified flag and position note', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 10,
      source_verified: true, source_position: 'front',
      destination_verified: false, destination_position: 'rear',
    })];
    const [block] = rackLayout(rows, 'BJ08', 'source');
    expect(block.verified).toBe(true);
    expect(block.position).toBe('front');
  });

  it('maps the destination side\'s verified flag and position note (not the source side\'s)', () => {
    const rows = [assetRow({
      id: 'a', destination_rack: 'BJ08', destination_ru: 10,
      source_verified: true, source_position: 'front',
      destination_verified: false, destination_position: 'rear',
    })];
    const [block] = rackLayout(rows, 'BJ08', 'destination');
    expect(block.verified).toBe(false);
    expect(block.position).toBe('rear');
  });

  it('treats a null verified flag as unverified (not throwing)', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 10, source_verified: null,
    })];
    expect(rackLayout(rows, 'BJ08', 'source')[0].verified).toBe(false);
  });

  it('labels a block with the asset name, falling back to serial when unnamed', () => {
    const rows = [
      assetRow({ id: 'a', source_rack: 'BJ08', source_ru: 10,
                 asset: { ...assetRow().asset, name: 'Server A' } }),
      assetRow({ id: 'b', source_rack: 'BJ08', source_ru: 11,
                 asset: { ...assetRow().asset, name: null, serial_number: 'SN-9' } }),
    ];
    const blocks = rackLayout(rows, 'BJ08', 'source');
    expect(blocks.find((b) => b.id === 'a')?.label).toBe('Server A');
    expect(blocks.find((b) => b.id === 'b')?.label).toBe('SN-9');
  });

  it('carries make/model text and category label/color from the asset', () => {
    const rows = [assetRow({
      id: 'a', source_rack: 'BJ08', source_ru: 10,
      asset: {
        ...assetRow().asset,
        model_make: 'Dell', model_name: 'R740',
        model_category_label: 'Server', model_category_color: '#1668a7',
      },
    })];
    const [b] = rackLayout(rows, 'BJ08', 'source');
    expect(b.makeModel).toBe('Dell R740');
    expect(b.categoryLabel).toBe('Server');
    expect(b.categoryColor).toBe('#1668a7');
  });
});

/* ── device list + legend helpers (Task 3) ───────────────────────────── */

const block = (over: Partial<RackBlock>): RackBlock => ({
  id: 'b1', label: 'dev', ru: 1, height: 1, verified: false, position: null,
  categoryLabel: null, categoryColor: null, makeModel: '',
  slot: 0, children: [], orphan: null, ...over,
});

const child = (over: Partial<RackChild>): RackChild => ({
  id: 'c1', label: 'node', slot: 1, serial: null, makeModel: '',
  verified: false, position: null, categoryLabel: null, categoryColor: null,
  ...over,
});

describe('nodeBlocks', () => {
  const nodes = (n: number) => Array.from({ length: n }, (_, i) =>
    child({ id: `n${i + 1}`, label: `node-${i + 1}`, slot: i + 1 }));
  const chassis = (children: RackChild[], over: Partial<RackBlock> = {}) =>
    block({ id: 'ch', label: 'chassis-a', ru: 33, height: 4, position: 'front',
            categoryLabel: 'Server', categoryColor: '#1668a7', children, ...over });

  it('gives four nodes in a 4U chassis the full chassis span, one lane each, ascending slot', () => {
    expect(nodeBlocks([chassis(nodes(4))]).map((c) => [c.id, c.ru, c.height, c.lane, c.laneCount]))
      .toEqual([
        ['n1', 33, 4, 0, 4], ['n2', 33, 4, 1, 4], ['n3', 33, 4, 2, 4], ['n4', 33, 4, 3, 4],
      ]);
  });

  it('gives two nodes in a 4U chassis the full chassis span, two lanes', () => {
    expect(nodeBlocks([chassis(nodes(2))]).map((c) => [c.id, c.ru, c.height, c.lane, c.laneCount]))
      .toEqual([['n1', 33, 4, 0, 2], ['n2', 33, 4, 1, 2]]);
  });

  it('gives four nodes in a 1U chassis the full 1U span, no fractional heights anywhere', () => {
    expect(nodeBlocks([chassis(nodes(4), { height: 1 })]).map((c) => [c.ru, c.height, c.lane]))
      .toEqual([[33, 1, 0], [33, 1, 1], [33, 1, 2], [33, 1, 3]]);
  });

  it('orders the cells by the slot order the block carries, not by id', () => {
    const cells = nodeBlocks([chassis([
      child({ id: 'low', slot: 1 }), child({ id: 'high', slot: 4 }),
    ])]);
    expect(cells.map((c) => [c.id, c.slot, c.lane])).toEqual([['low', 1, 0], ['high', 4, 1]]);
  });

  it("keeps the node's own category and falls back to the chassis's", () => {
    const cells = nodeBlocks([chassis([
      child({ id: 'own', slot: 1, categoryLabel: 'Compute', categoryColor: '#0f7c86' }),
      child({ id: 'bare', slot: 2 }),
    ])]);
    expect(cells.map((c) => [c.categoryLabel, c.categoryColor])).toEqual([
      ['Compute', '#0f7c86'], ['Server', '#1668a7'],
    ]);
  });

  it('records the chassis on each cell and leaves the cell itself unflagged', () => {
    const [cell] = nodeBlocks([chassis([
      child({ id: 'n1', label: 'node-1', slot: 1, verified: true, makeModel: 'Dell node' }),
    ])]);
    expect([cell.parentRu, cell.parentLabel, cell.position, cell.orphan]).toEqual(
      [33, 'chassis-a', 'front', null]);
    expect([cell.label, cell.verified, cell.makeModel, cell.children])
      .toEqual(['node-1', true, 'Dell node', []]);
    expect([cell.ru, cell.height, cell.lane, cell.laneCount]).toEqual([33, 4, 0, 1]);
  });

  it('includes nothing for child-less blocks', () => {
    expect(nodeBlocks([block({ id: 'sw' }), block({ id: 'srv', ru: 10 })])).toEqual([]);
    expect(nodeBlocks([block({ id: 'sw' }), chassis(nodes(1))]).map((c) => c.id))
      .toEqual(['n1']);
  });
});

describe('deviceListRows', () => {
  it('sorts each group top of rack first (descending top RU), ties by name', () => {
    const front = [
      block({ id: 'a', label: 'alpha', ru: 10, height: 2 }),  // top 11
      block({ id: 'b', label: 'bravo', ru: 40, height: 1 }),  // top 40
      block({ id: 'c', label: 'chuck', ru: 9, height: 3 }),   // top 11 — tie
    ];
    const rear = [block({ id: 'r', label: 'rear-sw', ru: 50, height: 1 })];
    const rows = deviceListRows(front, rear);
    expect(rows.map((r) => r.id)).toEqual(['b', 'a', 'c', 'r']);
    expect(rows.map((r) => r.group)).toEqual(['FRONT', 'FRONT', 'FRONT', 'REAR']);
  });
  it('formats RU ranges and model fallback', () => {
    const rows = deviceListRows(
      [block({ ru: 40, height: 3, makeModel: 'Dell R740' }),
       block({ id: 'x', ru: 1, height: 1 })], []);
    expect(rows[0].ruText).toBe('40..42');
    expect(rows[0].makeModel).toBe('Dell R740');
    expect(rows[1].ruText).toBe('1');
    expect(rows[1].makeModel).toBe('—');
  });

  it('lists children indented under their block in the order the block carries them, and marks orphans', () => {
    const rows = deviceListRows([
      block({ id: 'ch', label: 'chassis', ru: 33, height: 4, categoryColor: '#123456',
              children: [
                child({
                  id: 'n2', label: 'node-2', slot: 2, makeModel: 'Dell node',
                  categoryColor: '#abcdef',
                }),
                child({ id: 'n1', label: 'node-1', slot: 1, verified: true }),
              ] }),
      block({ id: 'o', label: 'san-01', ru: 3, height: 1, slot: 5, orphan: 'no_chassis' }),
    ], []);
    expect(rows.map((r) => [r.id, r.ruText, r.indent, r.orphan])).toEqual([
      ['ch', '33..36', false, false],
      ['n2', '33.2', true, false],
      ['n1', '33.1', true, false],
      ['o', '3.5', false, true],
    ]);
    // n2 carries its own categoryColor and wins; n1 has none and falls
    // back to the parent chassis's.
    expect(rows[1].categoryColor).toBe('#abcdef');
    expect(rows[2].categoryColor).toBe('#123456');
    expect(rows[2].makeModel).toBe('—');
  });
});

describe('legendCategories', () => {
  it('dedupes by label, sorts, and adds Uncategorized only when present', () => {
    const cats = legendCategories([
      block({ categoryLabel: 'Server', categoryColor: '#1668a7' }),
      block({ id: 'b2', categoryLabel: 'Server', categoryColor: '#1668a7' }),
      block({ id: 'b3', categoryLabel: 'Network', categoryColor: '#0f7c86' }),
      block({ id: 'b4' }), // uncategorized
    ]);
    expect(cats).toEqual([
      { label: 'Network', color: '#0f7c86' },
      { label: 'Server', color: '#1668a7' },
      { label: 'Uncategorized', color: '#eef0f3' },
    ]);
    expect(legendCategories([block({ categoryLabel: 'Power', categoryColor: '#a36207' })]))
      .toEqual([{ label: 'Power', color: '#a36207' }]);
  });
});

describe('moveAssetCellText rfid_tag', () => {
  it('shows the EPC without its zero padding', () => {
    const r = { asset: { rfid_tag: '000000000000000000100418' } } as unknown as InitiativeAssetRow;
    expect(moveAssetCellText(r, 'rfid_tag')).toBe('100418');
  });
});

describe('moveAssetCellText rfid_tag', () => {
  it('shows the EPC without its zero padding', () => {
    const r = { asset: { rfid_tag: '000000000000000000100418' } } as unknown as InitiativeAssetRow;
    expect(moveAssetCellText(r, 'rfid_tag')).toBe('100418');
  });
});

describe('rackLayout ignores unplaced rows', () => {
  it('drops RU 0 and negative RUs, keeps RU 1', () => {
    const base = {
      id: 'r', asset_id: 'a', priority_wave: null, disposition: null, owner: null,
      source_rack: 'R1', source_ru: 1, source_verified: false, source_position: null,
      destination_rack: null, destination_ru: null, destination_verified: null,
      destination_position: null, cable_info: null, vendor_involved: null,
      status: 's', status_label: 'S', status_color: '#000', created_at: '', updated_at: '',
      asset: { id: 'a', legacy_id: null, serial_number: 'SN', name: 'dev', rfid_tag: null,
        model_make: null, model_name: null, ru_size: 1, model_category: null,
        model_category_label: null, model_category_color: null, location_detail: null,
        client_name: null, status: 'active', status_label: 'Active', status_color: '#000' },
    } as unknown as InitiativeAssetRow;
    const rows = [
      { ...base, id: 'zero', source_ru: 0 },
      { ...base, id: 'neg', source_ru: -1 },
      { ...base, id: 'one', source_ru: 1 },
    ] as InitiativeAssetRow[];
    expect(rackLayout(rows, 'R1', 'source').map((b) => b.id)).toEqual(['one']);
  });
});

/* ── Hierarchy: buildInitiativeTree / derivedSpan / the collapsed set ──── */

const n = (id: string, parent_id: string | null,
           over: Partial<TreeItem> = {}): TreeItem => ({ id, parent_id, ...over });

/** Every id matches — the unfiltered case most tests want. */
const allOf = (items: readonly TreeItem[]) => new Set(items.map((i) => i.id));
const NONE: ReadonlySet<string> = new Set<string>();

/** Compact assertion shape: one tuple per emitted row. */
const shape = (rows: InitiativeTreeRow<TreeItem>[]) =>
  rows.map((r) => [r.item.id, r.depth, r.isContext, r.expanded,
                   r.hasChildren, r.childCount]);

describe('buildInitiativeTree', () => {
  it('returns no rows for no items', () => {
    expect(buildInitiativeTree([], NONE, NONE)).toEqual([]);
  });

  it('nests a three-level chain at depths 0/1/2', () => {
    const items = [n('g', null), n('p', 'g'), n('c', 'p')];
    expect(shape(buildInitiativeTree(items, allOf(items), NONE))).toEqual([
      ['g', 0, false, true, true, 1],
      ['p', 1, false, true, true, 1],
      ['c', 2, false, true, false, 0],
    ]);
  });

  it('keeps sibling order as given, for roots and for children', () => {
    // Input order is deliberately NOT alphabetical: the caller has already
    // sorted, and the builder must never re-sort.
    const items = [n('z', null), n('a', null), n('z2', 'z'), n('z1', 'z')];
    expect(buildInitiativeTree(items, allOf(items), NONE).map((r) => r.item.id))
      .toEqual(['z', 'z2', 'z1', 'a']);
  });

  it('treats a child whose parent is not in the item set as a root', () => {
    // The API nulls an out-of-scope parent_id, but a page-level filter can
    // also drop a parent the child still points at.
    const items = [n('orphan', 'missing'), n('r', null)];
    expect(shape(buildInitiativeTree(items, allOf(items), NONE))).toEqual([
      ['orphan', 0, false, true, false, 0],
      ['r', 0, false, true, false, 0],
    ]);
  });

  it('emits a collapsed node with expanded:false and hides its subtree', () => {
    const items = [n('g', null), n('p', 'g'), n('c', 'p'), n('c2', 'p')];
    const rows = buildInitiativeTree(items, allOf(items), new Set(['p']));
    expect(shape(rows)).toEqual([
      ['g', 0, false, true, true, 1],
      ['p', 1, false, false, true, 2],
    ]);
  });

  it('does not care whether a child arrives before its parent', () => {
    // Every other tree test lists parents first. The builder indexes in a
    // single pass over `items`, so a child-first input (a different sort,
    // a page that appends a freshly linked row) must build the same tree.
    const items = [n('c', 'p'), n('p', 'g'), n('g', null)];
    expect(shape(buildInitiativeTree(items, allOf(items), NONE))).toEqual([
      ['g', 0, false, true, true, 1],
      ['p', 1, false, true, true, 1],
      ['c', 2, false, true, false, 0],
    ]);
  });

  it('pulls unmatched ancestors in as context rows', () => {
    const items = [n('g', null), n('p', 'g'), n('c', 'p')];
    expect(shape(buildInitiativeTree(items, new Set(['c']), NONE))).toEqual([
      ['g', 0, true, true, true, 1],
      ['p', 1, true, true, true, 1],
      ['c', 2, false, true, false, 0],
    ]);
  });

  it('force-expands a context ancestor, so a stale collapse cannot hide the only match', () => {
    // The collapsed set persists across sessions and is shared by the list
    // and the timeline: without this, anyone who had ever collapsed 'g'
    // would search, get a single dimmed row, and read a count of 0 (context
    // rows are not counted) while a real match sat inside it.
    const items = [n('g', null), n('p', 'g'), n('c', 'p')];
    const rows = buildInitiativeTree(items, new Set(['c']), new Set(['g']));
    expect(shape(rows)).toEqual([
      ['g', 0, true, true, true, 1],
      ['p', 1, true, true, true, 1],
      ['c', 2, false, true, false, 0],
    ]);
  });

  it('still honors a collapse on a MATCHED row while filtering', () => {
    // The force-expand is scoped to context rows: a row the user can see
    // as a result of its own keeps its chevron state.
    const items = [n('p', null), n('c', 'p')];
    const rows = buildInitiativeTree(items, new Set(['p', 'c']),
                                     new Set(['p']));
    expect(shape(rows)).toEqual([['p', 0, false, false, true, 1]]);
  });

  it('omits rows that are neither matched nor an ancestor of a match', () => {
    const items = [n('a', null), n('b', null), n('b1', 'b')];
    expect(buildInitiativeTree(items, new Set(['a']), NONE).map((r) => r.item.id))
      .toEqual(['a']);
  });

  it('counts only children that survive the filter', () => {
    // An honest chevron: expanding must reveal something.
    const items = [n('p', null), n('c1', 'p'), n('c2', 'p')];
    const rows = buildInitiativeTree(items, new Set(['p', 'c1']), NONE);
    expect(shape(rows)).toEqual([
      ['p', 0, false, true, true, 1],
      ['c1', 1, false, true, false, 0],
    ]);
  });

  it('places a defensively duplicated child once, under its first parent', () => {
    // Legacy multi-parent rows must never duplicate a row or loop forever.
    const items = [n('p1', null), n('p2', null), n('c', 'p1'), n('c', 'p2')];
    const rows = buildInitiativeTree(items, allOf(items), NONE);
    expect(shape(rows)).toEqual([
      ['p1', 0, false, true, true, 1],
      ['c', 1, false, true, false, 0],
      ['p2', 0, false, true, false, 0],
    ]);
  });

  it("takes each row's role from the item's own parent_role", () => {
    const items = [n('p', null), n('c', 'p', { parent_role: 'Event 1' })];
    expect(buildInitiativeTree(items, allOf(items), NONE).map((r) => r.role))
      .toEqual([null, 'Event 1']);
  });

  it('omits a legacy parent cycle entirely (and does not hang)', () => {
    // Pins OMISSION: neither cycle member is reachable from a root, so the
    // walk never sees them. The `keep` pre-seed inside `decide` is a
    // defensive floor, not what makes this pass -- delete it and this test
    // still passes.
    const items = [n('r', null), n('x', 'y'), n('y', 'x')];
    expect(buildInitiativeTree(items, allOf(items), NONE).map((r) => r.item.id))
      .toEqual(['r']);
  });
});

describe('derivedSpan', () => {
  const dated = (id: string, start: string | null, end: string | null) =>
    n(id, 'p', { scheduled_start: start, scheduled_end: end });

  it('returns null when the node has its own start', () => {
    const node = n('p', null, { scheduled_start: '2026-05-01T00:00:00Z' });
    expect(derivedSpan(node, [dated('c', '2026-01-01T00:00:00Z', null)])).toBeNull();
  });

  it('still derives a span for an end-only node, which draws no real bar', () => {
    // `barFor` keys on scheduled_start, so an end-only node has no bar of
    // its own to protect -- suppressing the envelope here would leave its
    // scheduled descendants looking unscheduled on the timeline. The node's
    // own end contributes nothing; the span is the descendants'.
    const node = n('p', null, { scheduled_end: '2026-05-01T00:00:00Z' });
    expect(derivedSpan(node, [dated('c', '2026-01-01T00:00:00Z', null)])).toEqual({
      start: '2026-01-01T00:00:00Z', end: '2026-01-01T00:00:00Z',
    });
  });

  it('returns null for an end-only node with no scheduled descendant', () => {
    const node = n('p', null, { scheduled_end: '2026-05-01T00:00:00Z' });
    expect(derivedSpan(node, [dated('c', null, null)])).toBeNull();
  });

  it('returns null with no descendants', () => {
    expect(derivedSpan(n('p', null), [])).toBeNull();
  });

  it('returns null when no descendant is scheduled', () => {
    expect(derivedSpan(n('p', null), [dated('c', null, null)])).toBeNull();
  });

  it('spans the earliest start to the latest end across descendants', () => {
    const kids = [
      dated('c1', '2026-03-10T00:00:00Z', '2026-03-12T00:00:00Z'),
      dated('c2', '2026-02-01T00:00:00Z', '2026-02-02T00:00:00Z'),
      dated('c3', null, null),
      dated('c4', '2026-03-01T00:00:00Z', '2026-04-20T00:00:00Z'),
    ];
    expect(derivedSpan(n('p', null), kids)).toEqual({
      start: '2026-02-01T00:00:00Z', end: '2026-04-20T00:00:00Z',
    });
  });

  it('falls back to a descendant start when it has no end', () => {
    const kids = [dated('c1', '2026-06-05T00:00:00Z', null)];
    expect(derivedSpan(n('p', null), kids)).toEqual({
      start: '2026-06-05T00:00:00Z', end: '2026-06-05T00:00:00Z',
    });
  });

  it('compares as dates, not as strings', () => {
    // Both children cover the same two DAYS, spelled differently. Lexically
    // c2's start sorts before c1's ('.' < 'Z') and c2's end sorts after it,
    // so a string min/max returns c2's spellings for both ends, while the
    // day compare ties and keeps the first-seen c1 ones. Asserting the
    // exact strings (not the instants) is what kills the string mutant --
    // the instants are equal by construction, which is why the earlier
    // version of this test passed either way.
    const kids = [
      dated('c1', '2026-03-01T00:00:00Z', '2026-03-05T00:00:00Z'),
      dated('c2', '2026-03-01T00:00:00.000Z', '2026-03-05T23:30:00Z'),
    ];
    expect(derivedSpan(n('p', null), kids)).toEqual({
      start: '2026-03-01T00:00:00Z', end: '2026-03-05T00:00:00Z',
    });
  });

  it('reads an offset-bearing spelling as the day it is drawn on', () => {
    // '2026-02-28T23:00:00-05:00' is Mar 1 04:00 UTC as an instant, but
    // parseApiDay -- and so the timeline bar, and the list's date cell --
    // reads the leading digits and puts it on Feb 28. The span must agree
    // with the pixels, so the February string is the earlier one here.
    const kids = [
      dated('c1', '2026-03-01T00:00:00Z', '2026-03-01T00:00:00Z'),
      dated('c2', '2026-02-28T23:00:00-05:00', '2026-02-28T23:00:00-05:00'),
    ];
    expect(derivedSpan(n('p', null), kids)).toEqual({
      start: '2026-02-28T23:00:00-05:00', end: '2026-03-01T00:00:00Z',
    });
  });
});

describe('the shared collapsed set', () => {
  /** A minimal in-memory Storage — the lib tests run without jsdom. */
  function fakeStorage(): Storage & { map: Map<string, string> } {
    const map = new Map<string, string>();
    return {
      map,
      get length() { return map.size; },
      clear: () => map.clear(),
      getItem: (k: string) => (map.has(k) ? map.get(k)! : null),
      key: (i: number) => [...map.keys()][i] ?? null,
      removeItem: (k: string) => { map.delete(k); },
      setItem: (k: string, v: string) => { map.set(k, v); },
    } as Storage & { map: Map<string, string> };
  }

  afterEach(() => { vi.unstubAllGlobals(); });

  it('round-trips a set through localStorage', () => {
    const store = fakeStorage();
    vi.stubGlobal('localStorage', store);
    writeCollapsed(new Set(['a', 'b']));
    expect(JSON.parse(store.getItem(COLLAPSED_KEY)!)).toEqual(['a', 'b']);
    expect([...readCollapsed()]).toEqual(['a', 'b']);
  });

  it('reads an empty set when nothing is stored', () => {
    vi.stubGlobal('localStorage', fakeStorage());
    expect(readCollapsed().size).toBe(0);
  });

  it('reads an empty set when the stored value is not a string array', () => {
    const store = fakeStorage();
    store.setItem(COLLAPSED_KEY, '{"nope":1}');
    vi.stubGlobal('localStorage', store);
    expect(readCollapsed().size).toBe(0);
  });

  it('reads an empty set when the stored value is not JSON', () => {
    const store = fakeStorage();
    store.setItem(COLLAPSED_KEY, 'not json');
    vi.stubGlobal('localStorage', store);
    expect(readCollapsed().size).toBe(0);
  });

  it('survives storage that throws (a private window, blocked storage)', () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('denied'); },
      setItem: () => { throw new Error('denied'); },
    } as unknown as Storage);
    expect(readCollapsed().size).toBe(0);
    expect(() => writeCollapsed(new Set(['a']))).not.toThrow();
  });

  it('survives no localStorage at all', () => {
    vi.stubGlobal('localStorage', undefined);
    expect(readCollapsed().size).toBe(0);
    expect(() => writeCollapsed(new Set(['a']))).not.toThrow();
  });
});

describe('the From-To update columns', () => {
  const updated = assetRow({ ft_updated_at: '2026-12-28T18:30:00Z', ft_location_changed: true });

  it('are offered but off, with headers that fit a narrow column', () => {
    const cols = MOVE_ASSET_COLUMNS.filter((c) => c.key.startsWith('ft_'));
    expect(cols.map((c) => [c.key, c.label, c.short ?? c.label, c.default])).toEqual([
      ['ft_updated', 'FT Updated', 'FT Updated', false],
      ['ft_location_changed', 'FT Location Changed', 'Loc Changed', false],
    ]);
  });

  it('read like the Updated column, and Yes or No', () => {
    expect(moveAssetCellText(updated, 'ft_updated'))
      .toBe(new Date('2026-12-28T18:30:00Z').toLocaleDateString());
    expect(moveAssetCellText(updated, 'ft_location_changed')).toBe('Yes');
    expect(moveAssetCellText({ ...updated, ft_location_changed: false }, 'ft_location_changed')).toBe('No');
  });

  it('are blank on a row no updated F-T changed: false says nothing about it', () => {
    expect(moveAssetCellText(assetRow(), 'ft_updated')).toBe('—');
    expect(moveAssetCellText(assetRow(), 'ft_location_changed')).toBe('—');
  });

  it('leave the status alone, which the filter and the CSV read', () => {
    expect(moveAssetCellText({ ...updated, ft_flagged: true }, 'status')).toBe('Racked');
  });
});

describe('compareMoveAssetTimes', () => {
  const at = (id: string, ft: string | null) => assetRow({
    id, ft_updated_at: ft, created_at: '2026-08-20T00:00:00Z', updated_at: '2026-08-21T00:00:00Z' });
  const rows = [
    at('never', null), at('noon', '2026-12-28T12:00:00Z'), at('never 2', null),
    at('one', '2026-12-28T13:00:00Z'), at('old', '2025-01-02T00:00:00Z'),
  ];
  const sorted = (key: string, dir: 1 | -1) =>
    [...rows].sort((a, b) => compareMoveAssetTimes(a, b, key, dir)!).map((r) => r.id);

  it('goes by the instant, with rows that never had one last in both directions', () => {
    expect(sorted('ft_updated', 1)).toEqual(['old', 'noon', 'one', 'never', 'never 2']);
    expect(sorted('ft_updated', -1)).toEqual(['one', 'noon', 'old', 'never', 'never 2']);
  });

  it('is for Added and Updated too, and for no other column', () => {
    const later = assetRow({ created_at: '2026-08-20T01:00:00Z', updated_at: '2026-08-20T23:00:00Z' });
    expect(compareMoveAssetTimes(assetRow(), later, 'added', 1)).toBeLessThan(0);
    expect(compareMoveAssetTimes(assetRow(), later, 'updated', 1)).toBeGreaterThan(0);
    expect(compareMoveAssetTimes(assetRow(), later, 'updated', -1)).toBeLessThan(0);
    expect(compareMoveAssetTimes(assetRow(), later, 'status', 1)).toBeNull();
  });
});

describe('moveAssetCellText location placement', () => {
  it('shows the container and truck, else the location text, else the blank', () => {
    const placed = assetRow();
    placed.asset = { ...placed.asset, container_id: 'c1', container_name: 'C1', truck_id: 't1', truck_name: 'T1' };
    expect(moveAssetCellText(placed, 'location')).toBe('C1 · on T1');
    expect(moveAssetCellText(assetRow(), 'location')).toBe('Row 3');
    const blank = assetRow();
    blank.asset = { ...blank.asset, location_detail: null };
    expect(moveAssetCellText(blank, 'location')).toBe('—');
  });
});
