/** What the latest updated From-To changed on an asset of a move, as one more block of the asset page's
 *  Move Details. Nothing is drawn until an updated F-T has changed the asset. */
import { Fragment } from 'react';

import type { InitiativeAssetRow } from '../../lib/api';
import { fullDateTime } from '../../lib/format';
import { ftChangeList } from '../../lib/ftChanges';

export default function FtUpdateBlock({ row }: { row: InitiativeAssetRow }) {
  if (row.ft_updated_at === null) return null;
  return (
    <div className="detail-block">
      <p className="eyebrow-sm">From-To update</p>
      <dl className="kv">
        <dt>Updated</dt><dd>{fullDateTime(row.ft_updated_at)}</dd>
        <dt>Location changed</dt><dd>{row.ft_location_changed ? 'Yes' : 'No'}</dd>
        {ftChangeList(row.ft_changes).map(({ field, label, values }) => (
          <Fragment key={field}><dt>{label}</dt><dd>{values ?? 'Changed'}</dd></Fragment>
        ))}
      </dl>
    </div>
  );
}
