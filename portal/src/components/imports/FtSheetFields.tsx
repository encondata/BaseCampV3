/**
 * FtSheetFields — which sheet of a raw F-T to read, when it has more than one
 * with data, and which row its headers are on. On Convert Raw F-T's Upload
 * step, and in the match step of every page that takes a raw F-T.
 */
import { useId } from 'react';

import type { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import ComboBox from '../ComboBox';

export default function FtSheetFields({ convert }: { convert: ReturnType<typeof useRawFtConvert> }) {
  const { sheets, sheet, sheetName, headerText, rows } = convert;
  const id = useId();
  if (!sheet) return null;
  return (
    <div className="pf-form ftc-setup">
      {sheets.length > 1 && (
        <div>
          <label htmlFor={`${id}-sheet`}>Sheet</label>
          <ComboBox inputId={`${id}-sheet`} ariaLabel="Sheet" value={sheetName} onChange={convert.pickSheet}
                    options={sheets.map((s) => ({ value: s.name, label: s.name }))} />
        </div>
      )}
      <div>
        <label htmlFor={`${id}-header-row`}>Header row</label>
        <input id={`${id}-header-row`} type="number" min={1} max={rows.length} value={headerText}
               onChange={(e) => convert.changeHeaderRow(e.target.value)}
               onBlur={convert.blurHeaderRow} />
      </div>
    </div>
  );
}
