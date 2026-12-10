/**
 * Bulk Actions — the launcher for jobs that touch many records at once.
 * Admin rank and up (the route and the nav item are both gated on
 * ADMIN_RANK). Tools are added as BULK_TOOLS entries; each is a row of the
 * standard tool list, which either navigates to an existing page or opens
 * an existing dialog in place.
 */
import { useAuth } from '../auth/AuthContext';
import ToolList, { type ToolListItem } from '../components/common/ToolList';
import type { Action } from '../lib/access';
import { MOVE_SETUP_PERMISSIONS } from '../lib/moveSetup';

export interface BulkTool extends ToolListItem {
  /** Hides the row when the viewer lacks this resource:action. */
  resource?: string;
  action?: Action;
  /** More resource:action pairs the viewer also needs (a tool whose routes
   *  write several kinds of record). */
  also?: readonly (readonly [string, Action])[];
}

export const BULK_TOOLS: BulkTool[] = [
  {
    key: 'sites', title: 'Add or update sites in bulk', worksOn: 'Sites',
    description: 'Download a template or the current list, fill it in, upload it, and review adds and updates before applying.',
    resource: 'sites', action: 'add', to: '/bulk/sites',
  },
  {
    key: 'workers', title: 'Add or update workers in bulk', worksOn: 'Workers',
    description: 'Load a crew list from a spreadsheet. Existing people match by email, phone, or name; update or skip each one.',
    resource: 'workers', action: 'add', to: '/bulk/workers',
  },
  {
    key: 'trucks', title: 'Add or update trucks in bulk', worksOn: 'Trucks',
    description: 'Load a fleet list from a spreadsheet. Existing trucks match by name; update or skip each one.',
    resource: 'trucks', action: 'add', to: '/bulk/trucks',
  },
  {
    key: 'initiative-people', title: 'Add or update a job\'s team in bulk', worksOn: 'Initiatives',
    description: 'Load a job\'s team from a spreadsheet. People already on the job match by worker name; update or skip each one.',
    resource: 'initiatives', action: 'change', to: '/bulk/initiative-people',
  },
  {
    key: 'assign-workers', title: 'Assign workers from a template', worksOn: 'Initiatives',
    description: 'Upload a partner\'s worker sheet. Workers match by name, then email, then phone; review every match and create anyone new.',
    resource: 'initiatives', action: 'change', also: [['workers', 'add'], ['workers', 'change']],
    to: '/bulk/assign-workers',
  },
  {
    key: 'assets', title: 'Update assets in bulk', worksOn: 'Assets',
    description: 'Load changes from a spreadsheet. Rows match existing assets by Asset ID or serial; review every change before applying.',
    resource: 'assets', action: 'change', to: '/bulk/assets',
  },
  {
    key: 'time', title: 'Add time punches in bulk', worksOn: 'Time',
    description: 'Load shifts from a spreadsheet or another timekeeping system. Workers, jobs, and sites are matched by name; review every shift before adding.',
    resource: 'time', action: 'add', to: '/bulk/time',
  },
  {
    key: 'new-move', title: 'Create a move in steps', worksOn: 'Initiatives',
    description: 'The move, its From-To assets, crates, and trucks — reviewed, then created together.',
    resource: 'initiatives', action: 'add', also: MOVE_SETUP_PERMISSIONS,
    to: '/bulk/new-move',
  },
  {
    key: 'convert-raw-ft', title: 'Convert Raw F-T', worksOn: 'Initiatives',
    description: "Upload a customer's raw F-T, match its columns to ours, and download a file ready for the From-To import.",
    resource: 'initiatives', action: 'change', to: '/bulk/convert-raw-ft',
  },
];

export default function BulkActions() {
  const { can } = useAuth();
  const tools = BULK_TOOLS.filter((t) => (!t.resource || can(t.resource, t.action ?? 'view'))
    && (t.also ?? []).every(([resource, action]) => can(resource, action)));

  return (
    <div className="portal-page">
      <div className="dir-head">
        <div>
          <div className="eyebrow">Admin</div>
          <h1 className="page-title">Bulk Actions</h1>
          <p className="page-hint">One place for the jobs that touch many records at once.</p>
        </div>
      </div>

      {tools.length === 0
        ? <div className="dir-empty"><b>Nothing here yet</b>Bulk tools will appear here as they are added.</div>
        : <ToolList listKey="bulk-tools" tools={tools} />}
    </div>
  );
}
