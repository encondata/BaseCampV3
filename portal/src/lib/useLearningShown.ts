/** Whether this environment runs Learning (`apps.learn` from /system/status).
 *  False until the status loads. Kept apart from systemStatusContext.tsx:
 *  tests that mock that module with only `useSystemStatus` still control
 *  this hook through `status.apps.learn`. */
import { learningOn } from './systemStatus';
import { useSystemStatus } from './systemStatusContext';

export function useLearningShown(): boolean {
  return learningOn(useSystemStatus().status);
}
