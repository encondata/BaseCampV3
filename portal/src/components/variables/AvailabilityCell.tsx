/**
 * The Active cell for an asset status row: the surfaces the status is offered
 * on, as compact chips on one line (Portal ✓ · Web Dev). Green = Yes, amber =
 * Developers only; a surface set to No is left out. A status set to No on all
 * three shows the plain Inactive chip, like every other record type.
 * `.cell-line` keeps the row on one line and ellipsizes if the column is ever
 * squeezed.
 */
import type { Availability, StatusValue } from '../../lib/api';
import { AVAILABILITY_LABEL, SURFACE_LABEL, SURFACES } from '../../lib/variables';

const SHORT_LABEL: Record<keyof Availability, string> = {
  portal: 'Portal', kiosk_web: 'Web', kiosk_app: 'App',
};
type Offered = 'yes' | 'dev';
const MARK: Record<Offered, string> = { yes: '✓', dev: 'Dev' };
const CHIP: Record<Offered, string> = { yes: 'chip c-green', dev: 'chip c-amber' };

export default function AvailabilityCell({ availability }: { availability: Availability }) {
  const offered = SURFACES.filter((s) => availability[s] !== 'no');
  if (offered.length === 0) return <span className="chip tag">Inactive</span>;
  return (
    <span className="cell-line">
      {offered.map((s, i) => {
        const v = availability[s] as Offered;
        return (
          <span key={s}>
            {i > 0 && ' · '}
            <span className={CHIP[v]} title={`${SURFACE_LABEL[s]}: ${AVAILABILITY_LABEL[v]}`}>
              {SHORT_LABEL[s]} {MARK[v]}
            </span>
          </span>
        );
      })}
    </span>
  );
}

/** The Active column's cell: three settings for asset rows, the plain
 *  Active/Inactive chip for every other record type. */
export function StatusActiveCell({ value }: { value: StatusValue }) {
  if (value.availability) return <AvailabilityCell availability={value.availability} />;
  return (
    <span className={`chip ${value.is_active ? 'c-green' : 'tag'}`}>
      {value.is_active ? 'Active' : 'Inactive'}
    </span>
  );
}
