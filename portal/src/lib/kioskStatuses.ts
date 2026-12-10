import { listAssetStatuses, surfaceForSubType, type StatusValue } from './api';

/** The browser rule for a `web` kiosk: no Active, and none with RFID in the name (a browser
 *  has no reader). The same rule as `webScanTypes` in kiosk/src/lib/scanTypePicker.ts and the
 *  API's setup-options/device scan type filter (kiosk.py): keep the three in step. */
function browserScanStatuses(list: StatusValue[]): StatusValue[] {
  return list.filter((s) => s.key !== 'active' && !s.label.toLowerCase().includes('rfid'));
}

/** Statuses for a kiosk's scan-type picker: the list offered on the kiosk's own
 *  surface (a `web` kiosk without Active or RFID ones), or — when the sub type is
 *  unknown — the statuses offered on both kiosk surfaces. */
export async function listKioskAssetStatuses(
  subType: string | null | undefined,
): Promise<StatusValue[]> {
  const surface = surfaceForSubType(subType);
  if (surface) {
    const list = await listAssetStatuses(surface);
    return subType?.toLowerCase() === 'web' ? browserScanStatuses(list) : list;
  }
  const [web, app] = await Promise.all([
    listAssetStatuses('kiosk_web'), listAssetStatuses('kiosk_app')]);
  const inApp = new Set(app.map((s) => s.key));
  return web.filter((s) => inApp.has(s.key));
}
