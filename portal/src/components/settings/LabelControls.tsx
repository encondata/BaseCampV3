/**
 * LabelControls — System settings › Labels. One switch: whether a change to
 * an asset's source or destination on an initiative generates its labels
 * again.
 */
import { useEffect, useState } from 'react';

import { ApiError, getLabelSettings, updateLabelSettings, type LabelSettings } from '../../lib/api';
import { Switch } from '../Switch';

const TITLE = 'Auto generate labels on location update';

export default function LabelControls({ canChange = true }: { canChange?: boolean }) {
  const [cfg, setCfg] = useState<LabelSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    void getLabelSettings()
      .then(setCfg)
      .catch(() => setError('Could not load label settings.'));
  }, []);

  const patch = async (p: Partial<LabelSettings>) => {
    setBusy(true); setError('');
    try { setCfg(await updateLabelSettings(p)); }
    catch (err) {
      // Only read-only mode carries a sentence; any other message is a raw code.
      setError(err instanceof ApiError && err.code === 'read_only_mode' ? err.message : 'Could not save.');
    }
    finally { setBusy(false); }
  };

  return (
    <>
      <div className="set-row">
        <div className="set-label">
          <b>{TITLE}</b>
          <span>When an asset's source or destination is set or changed on an initiative, generate its labels with the new location. Covers the label types and printer DPIs that initiative already has, or Top and Front at 300 DPI when it has none yet. When off, labels are only made on Generate Labels.</span>
        </div>
        <Switch label={TITLE} checked={Boolean(cfg?.auto_generate_on_location_update)}
                disabled={busy || !canChange || cfg === null}
                onChange={(v) => void patch({ auto_generate_on_location_update: v })} />
      </div>
      {error && <p className="pf-error" style={{ margin: '0 20px 14px' }}>{error}</p>}
    </>
  );
}
