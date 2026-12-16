import ToolList, { type ToolListItem } from '../components/common/ToolList';

const DEV_TOOLS: ToolListItem[] = [
  {
    key: 'matching-rules', title: 'Matching rules',
    description: 'Edit, test and deploy how a scanned or typed value finds its asset.',
    to: '/dev/matching-rules',
  },
  {
    key: 'reprocess-scans', title: 'Reprocess scans',
    description: "Run a move's device scans from the last 24 hours through the status rules again, oldest first, after reviewing what would change.",
    to: '/dev/reprocess-scans',
  },
];

export default function Dev() {
  return (
    <div className="portal-page">
      <div className="dir-head">
        <div>
          <div className="eyebrow">Developer</div>
          <h1 className="page-title">Developer tools</h1>
          <p className="page-hint">
            Developer tooling lands here. This section is revealed by god mode and
            gated on the developer-only <code>devtools</code> permission.
          </p>
        </div>
      </div>

      <ToolList listKey="dev-tools" tools={DEV_TOOLS} />
    </div>
  );
}
