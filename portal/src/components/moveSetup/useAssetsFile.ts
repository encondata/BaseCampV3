/**
 * useAssetsFile — the From-To file of Create a move in steps. The page holds
 * it, so that Back and Next keep the file with its matches and options, and
 * what was said of the one that was checked. The client's own file never
 * leaves the browser: `send` uploads the cleaned copy.
 *
 * It holds the draft's file check too, as far as the page knows it. Several
 * things answer with a check: an upload, Check again, a save of choices, a
 * poll, the last step. An answer can be lost, and the draft then has a check
 * the page doesn't know of, which the next answer brings. So `take` gets all of
 * them, and sets the check and what is said of its file together.
 *
 * After an upload without an answer the server is asked which check the draft
 * has. While that gets no answer either, `isLost` says that the page's own may
 * be an old one.
 */
import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';

import {
  ApiError, getMoveSetup, getMoveSetupCheck, recheckMoveSetupAssets, uploadMoveSetupAssets,
  type FtMatches, type FtUpload, type ImportJobOut, type MoveSetupDraft,
} from '../../lib/api';
import { compareOrdinal } from '../../lib/naturalSort';
import { useRawFtConvert } from '../bulk/rawFt/useRawFtConvert';
import { matchLines, type MatchLines } from '../imports/FtFileNotes';
import { useFtSetup } from '../imports/useFtSetup';

/** A file that was sent: how it was matched, its options, and whether it is still the one in the page. */
interface SentFile {
  lines: MatchLines | null;
  mode: string;
  generateSerials: boolean;
  key: string;
  isHere: boolean;
}

/** What the page knows of the draft's check, in one state so that its parts always agree. */
interface Known {
  check: ImportJobOut | null;
  /** The file it is for; null when the page can't tell. */
  file: SentFile | null;
  /** Uploads that got no answer, the last one first, while there is no telling whether the
   *  server took one. `error` is what to say if it did not. */
  lost: { files: SentFile[]; error: unknown } | null;
}
const NOTHING: Known = { check: null, file: null, lost: null };
const idOf = ({ check }: Known) => check?.id ?? null;

/** What a file was sent with, to tell which one a check is for. The server keeps the names in
 *  an order of its own, and a browser sends a quote in the file's name as %22. */
const sentKey = (name: string, mode?: string, generateSerials?: boolean, names: FtUpload['names'] = {}) =>
  JSON.stringify([name.replaceAll('"', '%22'), mode, generateSerials, Object.entries(names).sort(([a], [b]) => compareOrdinal(a, b))]);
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
  const [known, setKnown] = useState(NOTHING);
  const checkId = idOf(known);

  const lines = matchLines(convert);

  const onFile = (file: File | null) => {
    setKnown((now) => ({ ...now, file: now.file && { ...now.file, isHere: false } }));
    void convert.onFile(file);
  };

  /** Every answer that carries a check ends here.
   *  `asked` is the check the page had when it asked, or null for none. With another one now, or
   *  none, the answer comes too late and is dropped. It goes by that and not by the answer's own
   *  id, which can be one the page doesn't know yet. Left out for an upload and Check again: the
   *  step is locked until they answer, so nothing on the page is newer.
   *  `sent` is the file the check is for, when that is known. */
  const take = (check: ImportJobOut, { asked, sent }: { asked?: string | null; sent?: SentFile } = {}) => {
    const key = checkKey(check);
    // the draft has the matches that came with a file: with this one, or with one the page doesn't know
    if (sent || (check.id !== checkId && key !== known.file?.key)) setup.readSaved();
    setKnown((now) => {
      if (asked !== undefined && asked !== idOf(now)) return now;
      if (check.id === idOf(now) && !sent) return { ...now, check };
      const found = sent ?? now.lost?.files.find((f) => f.key === key);
      const file = found ?? (now.file?.key === key ? now.file : null);      // or the same file, checked again
      // with the key as the server has it, for the next Check again
      return { check, file: file && { ...file, key }, lost: found ? null : now.lost };
    });
  };

  /** Ask which check the draft has, after uploads without an answer. Unless it is for one of
   *  `files`, this fails with the upload's own error; so it does without an answer to this either. */
  const settle = async (files: SentFile[], error: unknown) => {
    let check: ImportJobOut | null;
    try {
      check = await getMoveSetupCheck(draftId!).catch((err) => {
        if (err instanceof ApiError && err.code === 'no_asset_check') return null;
        throw err;
      });
    } catch {
      setKnown((now) => ({ ...now, lost: { files, error } }));
      throw error;
    }
    const other = check?.id === checkId ? null : check;
    const sent = other ? files.find((f) => f.key === checkKey(other)) : undefined;
    if (other) take(other, { sent });
    if (!sent) {
      setKnown((now) => ({ ...now, lost: null }));
      throw error;
    }
    return true;
  };

  /** Send the file to be checked. False when there is none to send. */
  const send = async () => {
    const cleaned = convert.upload();
    if (!draftId || !cleaned) return false;
    const key = sentKey(cleaned.file.name, mode, generateSerials, cleaned.ft.names);
    const sent = { lines, mode, generateSerials, key, isHere: true };
    let check: ImportJobOut;
    try {
      check = await uploadMoveSetupAssets(draftId, cleaned.file, { makeModelMode: mode, generateSerials, ft: cleaned.ft });
    } catch (err) {
      // the server's own answer: not taken
      if (err instanceof ApiError && !GATEWAY.includes(err.status)) throw err;
      return settle([sent, ...(known.lost?.files ?? [])], err);
    }
    take(check, { sent });
    return true;
  };

  /** Ask again about the uploads without an answer. */
  const askAgain = async () => known.lost !== null && settle(known.lost.files, known.lost.error);

  /** Check the draft's file again. */
  const recheck = async () => {
    take(await recheckMoveSetupAssets(draftId!));
    return true;
  };

  /** To send the checked file again with other matches: with the options it had. */
  const restoreOptions = () => {
    if (!known.file) return;
    setMode(known.file.mode);
    setGenerateSerials(known.file.generateSerials);
  };

  /** The step is skipped: the file goes, and the draft keeps its matches. */
  const drop = () => {
    setKnown(NOTHING);
    convert.reset();
  };

  return {
    setup, convert, lines, mode, setMode, generateSerials, setGenerateSerials,
    check: known.check,
    /** The lines of the file that was checked, for its Review. */
    checkedLines: known.file?.lines ?? null,
    /** The file in the page is the one that was checked. */
    isCheckedHere: known.file?.isHere ?? false,
    /** An upload may have been taken, so the check the page has may not be the draft's. */
    isLost: known.lost !== null,
    onFile, take, send, askAgain, recheck, restoreOptions, drop,
  };
}
