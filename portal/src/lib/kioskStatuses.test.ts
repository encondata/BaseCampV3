import { beforeEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ listAssetStatuses: vi.fn() }));
vi.mock('./api', async (orig) => ({ ...(await orig<typeof import('./api')>()), ...api }));

import { listKioskAssetStatuses } from './kioskStatuses';

const s = (key: string) => ({ key, label: key }) as never;

beforeEach(() => { vi.clearAllMocks(); });

it('a known sub type asks its own surface only', async () => {
  api.listAssetStatuses.mockResolvedValue([s('a')]);
  expect(await listKioskAssetStatuses('ios')).toEqual([s('a')]);
  expect(api.listAssetStatuses).toHaveBeenCalledTimes(1);
  expect(api.listAssetStatuses).toHaveBeenCalledWith('kiosk_app');
});

it('an unknown sub type keeps the statuses offered on both kiosk surfaces', async () => {
  api.listAssetStatuses.mockImplementation(async (surface: string) =>
    (surface === 'kiosk_web' ? [s('a'), s('b')] : [s('b'), s('c')]));
  expect(await listKioskAssetStatuses(null)).toEqual([s('b')]);
});

it('a web kiosk drops Active and RFID-labelled statuses; an android one keeps them', async () => {
  const list = [
    { key: 'active', label: 'Active' }, { key: 'rfid_read', label: 'Tag RFID read' },
    { key: 'racked', label: 'Racked' }] as never[];
  api.listAssetStatuses.mockResolvedValue(list);
  expect((await listKioskAssetStatuses('web')).map((x) => x.key)).toEqual(['racked']);
  expect((await listKioskAssetStatuses('android')).map((x) => x.key))
    .toEqual(['active', 'rfid_read', 'racked']);
});
