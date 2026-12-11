// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';

import AvailabilityCell, { StatusActiveCell } from './AvailabilityCell';
import type { StatusValue } from '../../lib/api';

afterEach(cleanup);

it('asset row Active cell shows only the Yes and Developers-only settings', () => {
  const { container } = render(
    <AvailabilityCell availability={{ portal: 'yes', kiosk_web: 'dev', kiosk_app: 'no' }} />);
  expect(container.textContent).toBe('Portal ✓ · Web Dev');
  expect(screen.getByTitle('Portal: Yes').className).toContain('c-green');
  expect(screen.getByTitle('Kiosk web: Developers only').className).toContain('c-amber');
  expect(screen.queryByTitle('Kiosk app: No')).toBeNull();
  expect(container.firstElementChild!.className).toContain('cell-line');
});

it('asset row offered everywhere shows all three', () => {
  const { container } = render(
    <AvailabilityCell availability={{ portal: 'yes', kiosk_web: 'yes', kiosk_app: 'dev' }} />);
  expect(container.textContent).toBe('Portal ✓ · Web ✓ · App Dev');
});

it('asset row set to No everywhere shows the Inactive chip', () => {
  const { container } = render(
    <AvailabilityCell availability={{ portal: 'no', kiosk_web: 'no', kiosk_app: 'no' }} />);
  expect(container.textContent).toBe('Inactive');
  expect(container.querySelector('.chip')!.className).toContain('tag');
});

const base: StatusValue = {
  record_type: 'site', key: 'planned', label: 'Planned', description: '', color: '#000000',
  sort_order: 1, is_active: true, usage_count: 0, progress_weight: null, availability: null,
};

it('site row keeps the Active chip', () => {
  const { container, rerender } = render(<StatusActiveCell value={base} />);
  expect(container.textContent).toBe('Active');
  rerender(<StatusActiveCell value={{ ...base, is_active: false }} />);
  expect(container.textContent).toBe('Inactive');
});

it('asset row renders the three-settings cell', () => {
  const { container } = render(<StatusActiveCell value={{
    ...base, record_type: 'asset',
    availability: { portal: 'no', kiosk_web: 'no', kiosk_app: 'yes' } }} />);
  expect(container.textContent).toBe('App ✓');
});
