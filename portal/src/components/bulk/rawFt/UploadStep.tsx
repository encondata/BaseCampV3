/**
 * UploadStep — step 1 of Convert Raw F-T: the drop zone, the Sheet and
 * Header row controls once a file is read, the template downloads and the
 * collapsed guide to our template's columns.
 */
import { useState } from 'react';

import { downloadMoveAssetTemplate, type MoveAssetTemplateColumn } from '../../../lib/api';
import CollapsePanel from '../../CollapsePanel';
import DataTable from '../../DataTable';
import FileDropzone from '../../FileDropzone';
import FtSheetFields from '../../imports/FtSheetFields';
import type { useRawFtConvert } from './useRawFtConvert';

export default function UploadStep({ convert, template }: {
  convert: ReturnType<typeof useRawFtConvert>;
  template: MoveAssetTemplateColumn[];
}) {
  const { file, busy, error, inputRef } = convert;
  const [busyKey, setBusyKey] = useState('');
  const [downloadError, setDownloadError] = useState('');

  const downloadTemplate = async (key: 'xlsx' | 'csv') => {
    setBusyKey(key);
    setDownloadError('');
    try { await downloadMoveAssetTemplate(key); } catch { setDownloadError('Download failed — try again.'); } finally { setBusyKey(''); }
  };

  return (
    <div className="bulk-import ftc-pane">
      <FileDropzone file={file} onFile={(f) => void convert.onFile(f)} busy={busy} inputRef={inputRef} />
      {busy && <p className="page-hint">Reading the file…</p>}
      {error && <p className="pf-error">{error}</p>}

      <FtSheetFields convert={convert} />

      <div className="bulk-actions">
        <button type="button" className="mini-btn" disabled={!!busyKey} onClick={() => void downloadTemplate('xlsx')}>
          Template (.xlsx)
        </button>
        <button type="button" className="mini-btn" disabled={!!busyKey} onClick={() => void downloadTemplate('csv')}>
          Template (.csv)
        </button>
        {downloadError && <span className="pf-error">{downloadError}</span>}
      </div>
      <p className="set-note">The converted file is built in your browser. The From-To import accepts files up to 20 MB.</p>

      <CollapsePanel title="Our template columns" badge={<span className="badge-count">{template.length}</span>}>
        <DataTable
          ariaLabel="Template columns"
          columns={[
            { key: 'key', label: 'Column', mono: true },
            { key: 'required', label: 'Required' },
            { key: 'accepts', label: 'Accepts' },
            { key: 'example', label: 'Example', mono: true },
          ]}
          rows={template.map((c) => ({
            key: c.header, cells: [c.header, c.required ? 'Yes' : '', c.accepts, c.example || '—'],
          }))}
        />
      </CollapsePanel>
    </div>
  );
}
