/**
 * TruckBulkUpload — the /bulk/trucks upload pane: the shared BulkUpload
 * configured for trucks (match by name, per-row update or skip, a note for
 * each crate that comes off another truck, summary linking to each truck's
 * page).
 */
import {
  commitTruckBulk,
  previewTruckBulk,
  type TruckBulkAppliedRow,
  type TruckBulkCommitResult,
  type TruckBulkRowResult,
} from '../../lib/api';
import { TRUCK_BULK_ERRORS } from '../../lib/truckBulk';
import BulkUpload, { type BulkUploadConfig } from '../bulk/BulkUpload';

// Wrap preview/commit in closures instead of referencing the imports directly:
// tests that stub lib/api with a partial mock still import App, so the api
// functions must not be dereferenced at module load.
const CONFIG: BulkUploadConfig<TruckBulkRowResult, TruckBulkAppliedRow> = {
  idPrefix: 'truck',
  noun: 'truck',
  newLabel: 'new truck',
  errors: TRUCK_BULK_ERRORS,
  preview: async (file, name) => {
    const result = await previewTruckBulk(file, name);
    return { ...result, rows: result.rows.map((r) => ({
      ...r, notes: r.crate_moves.map((m) => `${m.container} comes off ${m.from_truck}`),
    })) };
  },
  commit: (rows, approved, source) => commitTruckBulk(rows, approved, source),
  idOf: (r) => r.truck_id,
  summary: {
    entityLabel: 'Truck',
    linkFor: (r) => `/logistics/trucks/${r.truck_id}`,
    filename: 'trucks-bulk-summary',
    openTo: '/logistics/trucks',
    openLabel: 'Open Trucks',
  },
};

export default function TruckBulkUpload({ onDone }: { onDone?(result: TruckBulkCommitResult): void }) {
  return <BulkUpload config={CONFIG} onDone={onDone} />;
}
