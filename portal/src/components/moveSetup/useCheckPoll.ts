/**
 * useCheckPoll — wait for a file check: read the draft's again every 1.5 s, one
 * request at a time, stopped on unmount. A network blip keeps it going; an
 * answer that is an error stops it. Read by the draft's id, not the check's
 * own: GET /bulk/move-setup/{id}/assets serves whichever check the draft has,
 * so this never touches the initiatives:change-gated
 * /initiatives/assets/import-jobs route.
 */
import { useEffect } from 'react';

import { ApiError, getMoveSetupCheck, type ImportJobOut } from '../../lib/api';

const POLL_MS = 1500;

/** `checkId` is the check to wait for, null once there is none. The draft can have another by
 *  now, so `onCheck` gets the id that was waited for (`asked`) with the answer. `onCheck` and
 *  `onError` are the ones of the render that began to wait for it. */
export function useCheckPoll(
  draftId: string, checkId: string | null,
  onCheck: (check: ImportJobOut, asked: string) => void, onError: (err: ApiError) => void,
) {
  useEffect(() => {
    if (checkId === null) return undefined;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getMoveSetupCheck(draftId);
        if (stopped) return;
        onCheck(next, checkId);
      } catch (err) {
        if (stopped) return;
        if (err instanceof ApiError) { onError(err); return; }
      }
      timer = setTimeout(() => void tick(), POLL_MS);
    };
    timer = setTimeout(() => void tick(), POLL_MS);
    return () => { stopped = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [checkId, draftId]);
}
