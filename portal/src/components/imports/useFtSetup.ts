/**
 * useFtSetup — what a file is matched by on the pages that import one: our
 * template's columns, and the matches the move or the move setup remembers.
 * Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md
 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { getMoveAssetTemplateColumns, type FtMatches, type MoveAssetTemplateColumn } from '../../lib/api';

const NO_COLUMNS: MoveAssetTemplateColumn[] = [];

/** `retrying` is `reading` after a failure, which it stays until that works. */
type ReadState = 'waiting' | 'reading' | 'done' | 'failed' | 'retrying';

/** Something to read from the server, again when needed. Only the answer to
 *  the last time it was asked for counts: an earlier one can come later.
 *  `read` gives null while there is nothing to ask about. */
function useRead<T>(read: () => Promise<T> | null, onRead: (value: T) => void, first: ReadState) {
  const [state, setState] = useState(first);
  const lastAsked = useRef(0);
  const ask = useCallback((as: 'reading' | 'retrying' = 'reading') => {
    const answer = read();
    if (!answer) return;
    const token = ++lastAsked.current;
    setState(as);
    answer
      .then((value) => {
        if (token !== lastAsked.current) return;
        onRead(value);
        setState('done');
      })
      .catch(() => { if (token === lastAsked.current) setState('failed'); });
  }, [read, onRead]);
  return { state, ask };
}

/** The page keeps the saved matches; this reads them. `ready` is false until
 *  the columns and the matches are both there, and again from `readSaved`, for
 *  after an upload that saved its own, until the new ones are. The page has the
 *  earlier ones meanwhile, for the file that is on it: with none at all, a
 *  column that was held back last time would be sent. */
export function useFtSetup({ read, onSaved, isGiven = false, isOpen = true }: {
  /** Reads the saved matches; null while there is nothing to read them of. */
  read: () => Promise<FtMatches | null> | null;
  /** Takes them as they were just read. */
  onSaved: (matches: FtMatches | null) => void;
  /** The page has them from the start: they are only read after an upload. */
  isGiven?: boolean;
  /** The columns are read once this is true for the first time. */
  isOpen?: boolean;
}) {
  const [template, setTemplate] = useState(NO_COLUMNS);
  const columns = useRead(getMoveAssetTemplateColumns, setTemplate, 'waiting');
  const matches = useRead(read, onSaved, isGiven ? 'done' : 'reading');

  const { state: columnsState, ask: askColumns } = columns;
  useEffect(() => { if (isOpen && columnsState === 'waiting') askColumns(); }, [isOpen, columnsState, askColumns]);
  const { ask: askMatches } = matches;
  useEffect(() => { if (!isGiven) askMatches(); }, [isGiven, askMatches]);
  const readSaved = useCallback(() => askMatches(), [askMatches]);

  const both = [columns, matches];
  return {
    template, readSaved,
    ready: both.every((r) => r.state === 'done'),
    failed: both.some((r) => r.state === 'failed' || r.state === 'retrying'),
    isRetrying: both.some((r) => r.state === 'retrying'),
    /** Read again what failed, and only that. */
    tryAgain: () => both.filter((r) => r.state === 'failed').forEach((r) => r.ask('retrying')),
  };
}
