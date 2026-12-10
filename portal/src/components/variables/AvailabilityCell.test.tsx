// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';

import AvailabilityCell from './AvailabilityCell';

afterEach(cleanup);

it('asset row Active cell shows the three settings', () => {
  const { container } = render(
    <AvailabilityCell availability={{ portal: 'yes', kiosk_web: 'dev', kiosk_app: 'no' }} />);
  expect(container.textContent).toBe('Portal ✓ Web Dev App ✕');
  expect(screen.getByTitle('Portal: Yes').className).toContain('c-green');
  expect(screen.getByTitle('Kiosk web: Developers only').className).toContain('c-amber');
  expect(screen.getByTitle('Kiosk app: No').className).toContain('tag');
  expect(container.firstElementChild!.className).toContain('cell-line');
});
