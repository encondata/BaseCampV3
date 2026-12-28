/**
 * useCheckPoll — read the draft's file check again every 1.5 s while `isOn`:
 * one request at a time, stopped on unmount. A network blip keeps it going; an
 * answer that is an error stops it. Read by the draft's id, not the check's
 * own: GET /bulk/move-setup/{id}/assets serves whichever check the draft has,
 * so this never touches the initiatives:change-gated
 * /initiatives/assets/import-jobs route.
 */
import { useEffect } from 'react';

import { ApiError, getMoveSetupCheck, type ImportJobOut } from '../../lib/api';

const POLL_MS = 1500;

/** `isOn` is for the caller to turn off once a check it was given is done. `onCheck` and
 *  `onError` are the ones of the render that turned it on. */
export function useCheckPoll(
  draftId: string, isOn: boolean, onCheck: (check: ImportJobOut) => void, onError: (err: ApiError) => void,
) {
  useEffect(() => {
    if (!isOn) return undefined;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getMoveSetupCheck(draftId);
        if (stopped) return;
        onCheck(next);
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError) { onError(err); return; }
      }
      timer = setTimeout(() => void tick(), POLL_MS);
    };
    timer = setTimeout(() => void tick(), POLL_MS);
    return () => { stopped = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOn, draftId]);
}
