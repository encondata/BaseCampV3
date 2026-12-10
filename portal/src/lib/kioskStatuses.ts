import { listAssetStatuses, surfaceForSubType, type StatusValue } from './api';

/** Statuses for a kiosk's scan-type picker: the list offered on the kiosk's own
 *  surface, or — when the sub type is unknown — the statuses offered on both
 *  kiosk surfaces. */
export async function listKioskAssetStatuses(
  subType: string | null | undefined,
): Promise<StatusValue[]> {
  const surface = surfaceForSubType(subType);
  if (surface) return listAssetStatuses(surface);
  const [web, app] = await Promise.all([
    listAssetStatuses('kiosk_web'), listAssetStatuses('kiosk_app')]);
  const inApp = new Set(app.map((s) => s.key));
  return web.filter((s) => inApp.has(s.key));
}
