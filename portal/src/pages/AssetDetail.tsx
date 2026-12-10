/**
 * Asset Details — full read view of a single asset: identity, location &
 * status, notes/files, scan history. Editable via the shared
 * AssetEditModal; chrome mirrors MoveAssetDetail (idet- classes, init-panel).
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';
import AssetEditModal from '../components/assets/AssetEditModal';
import AssetLocation from '../components/assets/AssetLocation';
import AssetMoveHistory from '../components/assets/AssetMoveHistory';
import NotesFilesPanel from '../components/NotesFilesPanel';
import AssetWatchButton from '../components/notifications/AssetWatchButton';
import ScanHistoryTable from '../components/scans/ScanHistoryTable';
import {
  getAsset, listAssetStatuses, listAssets, listClients, listSites,
  type AssetItem, type OrgRef, type SiteItem, type StatusValue,
} from '../lib/api';
import { statusChip as chip } from '../lib/chips';
import '../styles/directory.css';
import '../styles/initiatives.css';
import '../styles/system.css';

import StatusHover from '../components/StatusHover';
import { displayRfid, fullDateTime } from '../lib/format';
import { assetWatchName } from '../lib/watches';

export default function AssetDetail() {
  const { assetId } = useParams<{ assetId: string }>();
  const { can } = useAuth();
  const canChange = can('assets', 'change');
  const canViewScans = can('scans', 'view');
  const canViewSites = can('sites', 'view');

  const navigate = useNavigate();
  const { pathname } = useLocation();
  const tab: 'overview' | 'history' = pathname.endsWith('/history') ? 'history' : 'overview';
  const base = `/assets/${assetId}`;

  const [asset, setAsset] = useState<AssetItem | null>(null);
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState(false);

  const [statuses, setStatuses] = useState<StatusValue[]>([]);
  const [clients, setClients] = useState<OrgRef[]>([]);
  const [sites, setSites] = useState<SiteItem[]>([]);
  const [allAssets, setAllAssets] = useState<AssetItem[]>([]);

  const load = useCallback(async () => {
    if (!assetId) return;
    try {
      setAsset(await getAsset(assetId));
      setMissing(false);
    } catch {
      setMissing(true);
    }
  }, [assetId]);

  useEffect(() => {
    void load();
    if (canChange) {
      void listAssetStatuses('portal').then(setStatuses).catch(() => {});
      void listClients().then(setClients).catch(() => {});
      if (canViewSites) void listSites().then(setSites).catch(() => {});
      void listAssets().then(setAllAssets).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [assetId]);

  const existingSerials = useMemo(() => new Set(
    allAssets.map((a) => a.serial_number?.trim().toLowerCase()).filter((s): s is string => !!s),
  ), [allAssets]);

  const back = <Link to="/assets" className="idet-back">← Assets</Link>;

  if (missing) {
    return (
      <div className="portal-page">
        {back}
        <div className="dir-empty" style={{ marginTop: 16 }}>
          <b>Asset not found</b>This asset does not exist or was removed.
        </div>
      </div>
    );
  }
  if (!asset) {
    return <div className="portal-page">{back}<p className="page-hint">Loading…</p></div>;
  }

  const title = asset.name ?? asset.serial_number ?? 'Asset';

  return (
    <div className="portal-page">
      {back}
      <div className="idet-header">
        <div className="idet-heading">
          <h1 className="page-title">{title}</h1>
          <p className="page-hint">
            {[asset.model ? `${asset.model.make} ${asset.model.model}` : null, asset.status_label]
              .filter(Boolean).join(' · ') || '—'}
          </p>
        </div>
        <div className="idet-header-actions">
          {/* Watching is for everyone who can open the page, so it sits outside the gate. */}
          <AssetWatchButton assetId={asset.id} assetName={assetWatchName(asset)}
                            currentStatus={asset.status} currentStatusLabel={asset.status_label} />
          {canChange && (
            <button className="btn-solid" onClick={() => setEditing(true)}>Edit</button>
          )}
        </div>
      </div>

      <div className="segmented" role="tablist">
        {([['overview', 'Overview', base],
           ['history', 'History', `${base}/history`]] as const).map(([key, label, to]) => (
          <button key={key} role="tab" aria-selected={tab === key}
                  className={tab === key ? 'on' : ''}
                  onClick={() => navigate(to)}>
            {label}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        <>
          <div className="init-panel">
            <p className="eyebrow-sm">Identity</p>
            <dl className="kv">
              <dt>Serial</dt><dd className="mono">{asset.serial_number ?? '—'}</dd>
              <dt>Name</dt><dd>{asset.name ?? '—'}</dd>
              <dt>RFID tag</dt><dd className="mono" title={asset.rfid_tag ?? undefined}>{displayRfid(asset.rfid_tag)}</dd>
              <dt>Pod #</dt><dd className="mono">{asset.pod_number ?? '—'}</dd>
              <dt>Model</dt>
              <dd>{asset.model ? `${asset.model.make} ${asset.model.model}` : '—'}</dd>
              <dt>Category</dt><dd>{asset.model?.category_label ?? '—'}</dd>
              <dt>RU</dt><dd>{asset.model?.ru_size ?? '—'}</dd>
              <dt>Rails present</dt>
              <dd>{asset.has_rails === null ? 'Unknown' : asset.has_rails ? 'Yes' : 'No'}</dd>
            </dl>
          </div>

          <div className="init-panel">
            <p className="eyebrow-sm">Location & status</p>
            <dl className="kv">
              <dt>Status</dt>
              <dd>
                <StatusHover entityType="asset" entityId={asset.id} status={asset.status}>
                  {chip(asset.status_label, asset.status_color)}
                </StatusHover>
              </dd>
              <dt>Client</dt><dd>{asset.client_name ?? 'House'}</dd>
              <dt>Site</dt><dd>{asset.site_name ?? '—'}</dd>
              <dt>Location</dt><dd><AssetLocation asset={asset} /></dd>
              <dt>Last seen</dt>
              <dd>{asset.last_seen_at ? fullDateTime(asset.last_seen_at) : '—'}</dd>
              <dt>Created</dt><dd>{new Date(asset.created_at).toLocaleDateString()}</dd>
            </dl>
          </div>

          <div className="init-panel">
            <NotesFilesPanel entityType="asset" entityId={asset.id} canWrite={canChange} />
          </div>
        </>
      )}

      {tab === 'history' && (
        <>
          <div className="init-panel">
            <p className="eyebrow-sm">Move history</p>
            <AssetMoveHistory assetId={asset.id} />
          </div>
          {canViewScans && (
            <div className="init-panel">
              <p className="eyebrow-sm">Scan History</p>
              <ScanHistoryTable assetId={asset.id} />
            </div>
          )}
        </>
      )}

      {editing && (
        <AssetEditModal
          asset={asset}
          statuses={statuses}
          clients={clients}
          sites={sites}
          existingSerials={existingSerials}
          canChange={canChange}
          onClose={() => setEditing(false)}
          onSaved={() => load()}
        />
      )}
    </div>
  );
}
