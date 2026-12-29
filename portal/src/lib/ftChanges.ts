/** What an updated From-To changed on a move's asset, in the words of the import's own message (the API's
 *  imports/ft_record.py: LABELS, TRACKED and _shown). The asset list's FT updated chip and the asset page's
 *  From-To update block both read it here, so that they say the same as the message and the report. */

import type { FtChanges } from './api';

/** The fields an updated F-T can change, in the order they are told: the record's JSON doesn't keep one. */
const LABELS: Record<string, string> = {
  source_pod: 'Source Pod',
  source_rack: 'Source Rack',
  source_ru: 'Source RU',
  source_position: 'Source Position',
  destination_pod: 'Destination Pod',
  destination_rack: 'Destination Rack',
  destination_ru: 'Destination RU',
  destination_position: 'Destination Position',
  priority_wave: 'Wave',
  disposition: 'Disposition',
  owner: 'Owner',
  cable_info: 'Cable info',
  vendor_involved: 'Vendor Involvement',
};

export interface FtChange {
  field: string;
  label: string;
  /** "B1 → B2"; null for a change told without its values. */
  values: string | null;
}

function shown(value: unknown): string {
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return value === null || value === undefined || value === '' ? 'blank' : String(value);
}

/** The recorded changes in order; a field that isn't in LABELS comes last, by its own key with spaces. */
export function ftChangeList(changes: FtChanges | null): FtChange[] {
  const fields = changes?.fields ?? {};
  const known = Object.keys(LABELS).filter((field) => field in fields);
  const others = Object.keys(fields).filter((field) => !(field in LABELS));
  return [...known, ...others].map((field) => {
    const change = fields[field];
    // cable info holds switch ports: its values are never shown, whatever the record has
    const values = field === 'cable_info' || !('from' in change)
      ? null : `${shown(change.from)} → ${shown(change.to)}`;
    return { field, label: LABELS[field] ?? field.replace(/_/g, ' '), values };
  });
}

/** The changes as the message lists them, one per line: "Destination Rack: B1 → B2", "Cable info changed". */
export function ftChangesText(changes: FtChanges | null): string {
  return ftChangeList(changes)
    .map(({ label, values }) => (values === null ? `${label} changed` : `${label}: ${values}`))
    .join('\n');
}
