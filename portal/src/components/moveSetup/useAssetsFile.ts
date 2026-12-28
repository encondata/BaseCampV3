/**
 * useAssetsFile — the From-To file of Create a move in steps. The page holds
 * it, so that Back and Next keep the file with its matches and options, and
 * what was said of the one that was checked. The client's own file never
 * leaves the browser: `send` uploads the cleaned copy.
 *
 * An upload can get no answer and still be taken, and the draft has its check
 * then. So the server is asked which check the draft has, and while that gets
 * no answer either, `isLost` says that the page's own may be an old one. An
 * answer can be lost elsewhere too, or an upload be taken after that question,
 * so the last step looks at the draft's check once more (`onOtherCheck`).
 */
import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';

import {
  ApiError, getMoveSetup, getMoveSetupCheck, uploadMoveSetupAssets,
  type FtMatches, type FtUpload, type ImportJobOut, type MoveSetupDraft,
} from '../../lib/api';
import { compareOrdinal } from '../../lib/naturalSort';
import { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import { matchLines, type MatchLines } from '../imports/FtFileNotes';
import { useFtSetup } from '../imports/useFtSetup';

/** A file that was sent: how it was matched, and its options. */
interface SentFile {
  lines: MatchLines | null;
  mode: string;
  generateSerials: boolean;
  key: string;
}

/** What a file was sent with, to tell which one a check is for. The server keeps the names in
 *  an order of its own. */
const sentKey = (name: string, mode?: string, generateSerials?: boolean, names: FtUpload['names'] = {}) =>
  JSON.stringify([name, mode, generateSerials, Object.entries(names).sort(([a], [b]) => compareOrdinal(a, b))]);
const checkKey = ({ filename, options }: ImportJobOut) =>
  sentKey(filename, options.make_model_mode, options.generate_serials, options.ft_names);

/** Statuses the proxy in front of the server gives when it got no answer itself. */
const GATEWAY = [502, 503, 504];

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
  // The file of the draft's check. `isHere` is whether it is still the one in the page.
  const [checked, setChecked] = useState<(SentFile & { isHere: boolean }) | null>(null);
  // Uploads that got no answer, the last one first, while there is no telling whether the
  // server took one. `error` is what to say if it did not.
  const [lost, setLost] = useState<{ files: SentFile[]; error: unknown } | null>(null);

  const lines = matchLines(convert);

  const onFile = (file: File | null) => {
    setChecked((c) => c && { ...c, isHere: false });
    void convert.onFile(file);
  };

  const onTaken = (sent: SentFile) => {
    setLost(null);
    setChecked({ ...sent, isHere: convert.file !== null });
    setup.readSaved();
  };

  /** The draft has another check than the page's. If it is the same file, checked again, what was
   *  said of that still holds; if it is another one, it doesn't. */
  const onOtherCheck = useCallback(
    (check: ImportJobOut) => setChecked((c) => (c?.key === checkKey(check) ? c : null)), []);

  /** Ask which check the draft has, after uploads without an answer. One that isn't the page's
   *  (`checkId`) is for one of `files`, and is given. Without one, or without an answer to
   *  this either, it fails with the upload's own error. */
  const settle = async (files: SentFile[], error: unknown, checkId?: string): Promise<ImportJobOut> => {
    let check: ImportJobOut | null;
    try {
      check = await getMoveSetupCheck(draftId!).catch((err) => {
        if (err instanceof ApiError && err.code === 'no_asset_check') return null;
        throw err;
      });
    } catch {
      setLost({ files, error });
      throw error;
    }
    if (!check || check.id === checkId) {
      setLost(null);
      throw error;
    }
    const key = checkKey(check);
    const taken = files.find((f) => f.key === key);
    if (taken) onTaken(taken);
    else {
      setLost(null);
      onOtherCheck(check);
    }
    return check;
  };

  /** Gives the file's check, or null when there is no file to send. `checkId` is the check the page has. */
  const send = async (checkId?: string): Promise<ImportJobOut | null> => {
    const cleaned = convert.upload();
    if (!draftId || !cleaned) return null;
    const sent = { lines, mode, generateSerials, key: sentKey(cleaned.file.name, mode, generateSerials, cleaned.ft.names) };
    let check: ImportJobOut;
    try {
      check = await uploadMoveSetupAssets(draftId, cleaned.file, { makeModelMode: mode, generateSerials, ft: cleaned.ft });
    } catch (err) {
      // the server's own answer: not taken
      if (err instanceof ApiError && !GATEWAY.includes(err.status)) throw err;
      return settle([sent, ...(lost?.files ?? [])], err, checkId);
    }
    onTaken(sent);
    return check;
  };

  /** Ask again about the uploads without an answer; as `send`. */
  const askAgain = async (checkId?: string) => (lost ? settle(lost.files, lost.error, checkId) : null);

  /** To send the checked file again with other matches: with the options it had. */
  const restoreOptions = () => {
    if (!checked) return;
    setMode(checked.mode);
    setGenerateSerials(checked.generateSerials);
  };

  /** The step is skipped: the file goes, and the draft keeps its matches. */
  const drop = () => {
    setChecked(null);
    setLost(null);
    convert.reset();
  };

  return {
    setup, convert, lines, mode, setMode, generateSerials, setGenerateSerials,
    /** The lines of the file that was checked, for its Review. */
    checkedLines: checked?.lines ?? null,
    /** The file in the page is the one that was checked. */
    isCheckedHere: checked?.isHere ?? false,
    /** An upload may have been taken, so the check the page has may not be the draft's. */
    isLost: lost !== null,
    onFile, send, askAgain, onOtherCheck, restoreOptions, drop,
  };
}
