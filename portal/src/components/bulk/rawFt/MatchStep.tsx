/**
 * MatchStep — step 2 of Convert Raw F-T: the shared match step, and a word
 * about serial numbers for the import that comes later.
 */
import type { MoveAssetTemplateColumn } from '../../../lib/api';
import FtMatchPanel from '../../imports/FtMatchPanel';
import type { useRawFtConvert } from './useRawFtConvert';

const NO_SERIAL = "Serial Number isn't matched. Turn on Generate serials when you import, or the rows will be rejected.";

export default function MatchStep({ convert, template }: {
  convert: ReturnType<typeof useRawFtConvert>;
  template: MoveAssetTemplateColumn[];
}) {
  return (
    <div className="bulk-import ftc-pane">
      {!convert.serialMatched && <p className="set-note">{NO_SERIAL}</p>}
      <FtMatchPanel convert={convert} template={template} />
    </div>
  );
}
