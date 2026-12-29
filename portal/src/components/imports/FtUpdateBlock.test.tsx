// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';

import type { InitiativeAssetRow } from '../../lib/api';
import { fullDateTime } from '../../lib/format';
import FtUpdateBlock from './FtUpdateBlock';

afterEach(cleanup);

const AT = '2026-12-28T15:04:05Z';
const row = (over: Partial<InitiativeAssetRow>) => ({
  ft_updated_at: AT, ft_location_changed: true, ft_flagged: true,
  ft_changes: { job_id: 'j1', status: 'racked', fields: {
    cable_info: { changed: true }, owner: { from: 'Platform', to: null },
    destination_rack: { from: 'B1', to: 'B2' },
  } },
  ...over,
}) as InitiativeAssetRow;

const shown = (container: HTMLElement) => [...container.querySelectorAll('dl.kv dt')]
  .map((dt) => [dt.textContent, dt.nextElementSibling?.textContent]);

it('says when, whether the destination changed, and each change', () => {
  const { container } = render(<FtUpdateBlock row={row({})} />);
  expect(container.querySelector('.detail-block > .eyebrow-sm')?.textContent).toBe('From-To update');
  expect(shown(container)).toEqual([
    ['Updated', fullDateTime(AT)], ['Location changed', 'Yes'],
    ['Destination Rack', 'B1 → B2'], ['Owner', 'Platform → blank'], ['Cable info', 'Changed'],
  ]);
});

it('says No when the destination stayed', () => {
  const { container } = render(<FtUpdateBlock row={row({ ft_location_changed: false })} />);
  expect(shown(container)[1]).toEqual(['Location changed', 'No']);
});

it('is not there until an updated F-T changed the asset', () => {
  const { container } = render(
    <FtUpdateBlock row={row({ ft_updated_at: null, ft_location_changed: false, ft_changes: null, ft_flagged: false })} />);
  expect(container.childElementCount).toBe(0);
});
