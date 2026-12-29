// @vitest-environment jsdom
/** Developer › System Config: the tab strip. */
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  getLoggingConfig: vi.fn(() => new Promise(() => {})),
  getEmailConfig: vi.fn(async () => ({ test_inbox_enabled: false, test_inbox_address: '' })),
}));
vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()),
  ...api,
}));

const { default: SystemConfig } = await import('./SystemConfig');

afterEach(cleanup);

it('shows the four tabs in order', () => {
  render(<SystemConfig />);
  expect(screen.getAllByRole('tab').map((t) => t.textContent))
    .toEqual(['Logging', 'Environment', 'Spec lookup', 'Email']);
});

it('opens the test inbox switch on the Email tab', async () => {
  const user = userEvent.setup();
  render(<SystemConfig />);
  await user.click(screen.getByRole('tab', { name: 'Email' }));
  expect(await screen.findByRole('checkbox', { name: 'Send all email to a test inbox' })).toBeTruthy();
});
