/**
 * useAssetsFile — the From-To file of Create a move in steps. The page holds
 * it, so that Back and Next keep the file with its matches and options, and
 * what was said of the one that was checked. The client's own file never
 * leaves the browser: `send` uploads the cleaned copy.
 */
import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';

import {
  getMoveSetup, uploadMoveSetupAssets, type FtMatches, type ImportJobOut, type MoveSetupDraft,
} from '../../lib/api';
import { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import { matchLines, type MatchLines } from '../imports/FtFileNotes';
import { useFtSetup } from '../imports/useFtSetup';

/** `isOpen` is whether the assets step is the one on the page. */
export function useAssetsFile(
  draft: MoveSetupDraft | null, setDraft: Dispatch<SetStateAction<MoveSetupDraft | null>>, isOpen: boolean,
) {
  const draftId = draft?.id;
  const read = useCallback(
    () => (draftId ? getMoveSetup(draftId).then((fresh) => fresh.payload?.ft_matches ?? null) : null), [draftId]);
  // Only the matches: the rest of that draft can be older than what was saved while it was on its way.
  const onSaved = useCallback((ft_matches: FtMatches | null) => setDraft((current) => (
    current?.payload ? { ...current, payload: { ...current.payload, ft_matches } } : current)), [setDraft]);
  const setup = useFtSetup({ read, onSaved, isGiven: true, isOpen });
  const convert = useRawFtConvert(setup.template, draft?.payload?.ft_matches ?? null);
  const [mode, setMode] = useState('fuzzy');
  const [generateSerials, setGenerateSerials] = useState(true);
  // The file of the draft's check: how it was matched, and its options.
  // `isHere` is whether that file is still the one in the page.
  const [checked, setChecked] = useState<
    { lines: MatchLines | null; mode: string; generateSerials: boolean; isHere: boolean } | null>(null);

  const lines = matchLines(convert);

  const onFile = (file: File | null) => {
    setChecked((c) => c && { ...c, isHere: false });
    void convert.onFile(file);
  };

  /** Null when there is no file to send. */
  const send = (): Promise<ImportJobOut> | null => {
    const cleaned = convert.upload();
    return draftId && cleaned
      ? uploadMoveSetupAssets(draftId, cleaned.file, { makeModelMode: mode, generateSerials, ft: cleaned.ft }) : null;
  };

  /** The server accepted the file that this render had. */
  const onSent = () => {
    setChecked({ lines, mode, generateSerials, isHere: true });
    setup.readSaved();
  };

  /** To send the checked file again with other matches: with the options it had. */
  const restoreOptions = () => {
    if (!checked) return;
    setMode(checked.mode);
    setGenerateSerials(checked.generateSerials);
  };

  /** The step is skipped: the file goes, and the draft keeps its matches. */
  const drop = () => {
    setChecked(null);
    convert.reset();
  };

  return {
    setup, convert, lines, mode, setMode, generateSerials, setGenerateSerials,
    /** The lines of the file that was checked, for its Review. */
    checkedLines: checked?.lines ?? null,
    /** The file in the page is the one that was checked. */
    isCheckedHere: checked?.isHere ?? false,
    onFile, send, onSent, restoreOptions, drop,
  };
}
