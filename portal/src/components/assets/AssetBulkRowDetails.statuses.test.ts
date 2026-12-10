import { expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ listAssetStatuses: vi.fn() }));
vi.mock('../../lib/api', async (orig) => ({ ...(await orig<typeof import('../../lib/api')>()), ...api }));

import { FIELD_LOADERS } from './AssetBulkRowDetails';

it('the status loader asks portal and does not filter is_active itself', async () => {
  api.listAssetStatuses.mockResolvedValue([
    { key: 'a', label: 'A', is_active: true }, { key: 'b', label: 'B', is_active: false }]);
  const opts = await FIELD_LOADERS.status();
  expect(api.listAssetStatuses).toHaveBeenCalledWith('portal');
  expect(opts.map((o) => o.value)).toEqual(['a', 'b']);
});
