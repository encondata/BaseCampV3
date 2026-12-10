/**
 * The Active cell for an asset status row: the three picker settings as
 * compact chips on one line (Portal ✓ · Web Dev · App ✕). Green = Yes,
 * amber = Developers only, plain tag = No. `.cell-line` keeps the row on one
 * line and ellipsizes if the column is ever squeezed.
 */
import type { Availability, AvailabilityValue, StatusValue } from '../../lib/api';
import { AVAILABILITY_LABEL, SURFACE_LABEL, SURFACES } from '../../lib/variables';

const SHORT_LABEL: Record<keyof Availability, string> = {
  portal: 'Portal', kiosk_web: 'Web', kiosk_app: 'App',
};
const MARK: Record<AvailabilityValue, string> = { yes: '✓', dev: 'Dev', no: '✕' };
const CHIP: Record<AvailabilityValue, string> = {
  yes: 'chip c-green', dev: 'chip c-amber', no: 'chip tag',
};

export default function AvailabilityCell({ availability }: { availability: Availability }) {
  return (
    <span className="cell-line">
      {SURFACES.map((s, i) => (
        <span key={s}>
          {i > 0 && ' · '}
          <span className={CHIP[availability[s]]}
                title={`${SURFACE_LABEL[s]}: ${AVAILABILITY_LABEL[availability[s]]}`}>
            {SHORT_LABEL[s]} {MARK[availability[s]]}
          </span>
        </span>
      ))}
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
