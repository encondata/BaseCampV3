// @vitest-environment jsdom
/**
 * Developer › System Config › Email: the switch that sends all outgoing email
 * to one test inbox, and its address. No jest-dom matchers in this project.
 */
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { ApiError, type EmailConfig } from '../../lib/api';

const api = vi.hoisted(() => ({
  getEmailConfig: vi.fn(),
  putEmailConfig: vi.fn(),
}));
vi.mock('../../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api')>()),
  ...api,
}));

const { default: EmailTab } = await import('./EmailTab');

const OFF_LINE = 'Off: email goes to the real people.';
const onLine = (address: string) =>
  `On: every email goes to ${address}. Nobody else receives email from this environment.`;

const OFF: EmailConfig = { test_inbox_enabled: false, test_inbox_address: '' };
const ON: EmailConfig = { test_inbox_enabled: true, test_inbox_address: 'tester@test.example.com' };

/** What the server has stored: a save changes only the fields it is sent. */
let server: EmailConfig;

beforeEach(() => {
  vi.clearAllMocks();
  api.getEmailConfig.mockImplementation(async () => server);
  api.putEmailConfig.mockImplementation(async (cfg: Partial<EmailConfig>) => {
    server = { ...server, ...cfg };
    return server;
  });
});
afterEach(cleanup);

const toggle = () => screen.getByRole('checkbox', { name: 'Send all email to a test inbox' }) as HTMLInputElement;
const box = () => screen.getByLabelText('Test inbox address') as HTMLInputElement;
const saveButton = () => screen.getByRole('button', { name: 'Save address' }) as HTMLButtonElement;
const status = () => screen.getByRole('status').textContent;

async function open(cfg: EmailConfig = OFF) {
  server = cfg;
  render(<EmailTab />);
  await screen.findByRole('status');
  return userEvent.setup();
}

it('shows off and the off status line', async () => {
  await open();
  expect(toggle().checked).toBe(false);
  expect(status()).toBe(OFF_LINE);
  expect(box().type).toBe('email');
  expect(box().maxLength).toBe(254);
  expect(screen.getByText('Test inbox')).toBeTruthy();
  expect(screen.getByText('Send every email from this environment to one address instead of the real person.'))
    .toBeTruthy();
  expect(screen.getByText('Send all email to a test inbox')).toBeTruthy();
});

it('shows on with the saved address in the status line', async () => {
  await open(ON);
  expect(toggle().checked).toBe(true);
  expect(box().value).toBe('tester@test.example.com');
  expect(status()).toBe(onLine('tester@test.example.com'));
});

it('says no email is sent while on with no address', async () => {
  await open({ test_inbox_enabled: true, test_inbox_address: '' });
  expect(toggle().checked).toBe(true);
  expect(status()).toBe('On, but there is no address: no email is sent from this environment.');
});

it('turning on saves at once with the typed address', async () => {
  const user = await open();
  await user.type(box(), 'tester@test.example.com');
  expect(status()).toBe(OFF_LINE);                 // typing alone changes nothing
  await user.click(toggle());
  expect(api.putEmailConfig).toHaveBeenCalledWith(ON);
  await waitFor(() => expect(status()).toBe(onLine('tester@test.example.com')));
  expect(toggle().checked).toBe(true);
  expect(saveButton().disabled).toBe(true);
});

it('turning on with a blank box asks for an address and saves nothing', async () => {
  const user = await open();
  await user.type(box(), '   ');
  await user.click(toggle());
  expect(api.putEmailConfig).not.toHaveBeenCalled();
  expect(api.getEmailConfig).toHaveBeenCalledTimes(1);   // the tab's own check needs no reload
  expect(screen.getByText('Enter an address first.')).toBeTruthy();
  expect(toggle().checked).toBe(false);
  expectTiedToBox('Enter an address first.');
  await user.type(box(), 'a');
  expect(screen.queryByText('Enter an address first.')).toBeNull();
  expectBoxNotMarked();
});

it('turning off sends only the switch and keeps what was typed', async () => {
  const user = await open(ON);
  await user.clear(box());
  await user.type(box(), 'nonsense');
  await user.click(toggle());
  expect(api.putEmailConfig).toHaveBeenCalledWith({ test_inbox_enabled: false });
  await waitFor(() => expect(status()).toBe(OFF_LINE));
  expect(box().value).toBe('nonsense');
});

it('Save address waits for a change and sends only the address', async () => {
  const user = await open(ON);
  expect(saveButton().disabled).toBe(true);
  await user.clear(box());
  await user.type(box(), 'other@test.example.com');
  expect(saveButton().disabled).toBe(false);
  expect(status()).toBe(onLine('tester@test.example.com'));   // still the saved one
  await user.click(saveButton());
  expect(api.putEmailConfig).toHaveBeenCalledWith({ test_inbox_address: 'other@test.example.com' });
  await waitFor(() => expect(status()).toBe(onLine('other@test.example.com')));
  expect(saveButton().disabled).toBe(true);
});

it('Enter in the box does what Save address does', async () => {
  const user = await open(ON);
  await user.clear(box());
  await user.type(box(), 'other@test.example.com{Enter}');
  expect(api.putEmailConfig).toHaveBeenCalledTimes(1);
  expect(api.putEmailConfig).toHaveBeenCalledWith({ test_inbox_address: 'other@test.example.com' });
  await waitFor(() => expect(status()).toBe(onLine('other@test.example.com')));
});

it('a tab that still shows off turns to on after its address save', async () => {
  const user = await open();
  server = ON;                                      // turned on in another tab
  await user.type(box(), 'other@test.example.com');
  await user.click(saveButton());
  await waitFor(() => expect(status()).toBe(onLine('other@test.example.com')));
  expect(toggle().checked).toBe(true);
});

it('an untouched box follows the address the server answers', async () => {
  const user = await open(ON);
  server = { ...ON, test_inbox_address: 'other@test.example.com' };   // changed in another tab
  await user.click(toggle());
  await waitFor(() => expect(status()).toBe(OFF_LINE));
  expect(box().value).toBe('other@test.example.com');
  expect(saveButton().disabled).toBe(true);
});

it('Enter does nothing when the address is unchanged', async () => {
  const user = await open(ON);
  await user.type(box(), '{Enter}');
  expect(api.putEmailConfig).not.toHaveBeenCalled();
});

it('Enter does nothing while a save is running', async () => {
  const user = await open(ON);
  api.putEmailConfig.mockReturnValue(new Promise(() => {}));
  await user.clear(box());
  await user.type(box(), 'other@test.example.com{Enter}{Enter}');
  expect(api.putEmailConfig).toHaveBeenCalledTimes(1);
});

it('leaves the switch out of the address form', async () => {
  await open();
  expect(box().form).not.toBeNull();
  expect(toggle().form).toBeNull();
});

/** The input is marked invalid and described by the element showing `message`. */
function expectTiedToBox(message: string) {
  expect(box().getAttribute('aria-invalid')).toBe('true');
  const id = box().getAttribute('aria-describedby');
  expect(id).toBeTruthy();
  expect(document.getElementById(id!)?.textContent).toBe(message);
}
function expectBoxNotMarked() {
  expect(box().hasAttribute('aria-invalid')).toBe(false);
  expect(box().hasAttribute('aria-describedby')).toBe(false);
}

it('disables the controls while saving', async () => {
  const user = await open(ON);
  api.putEmailConfig.mockReturnValue(new Promise(() => {}));
  await user.click(toggle());
  expect(toggle().disabled).toBe(true);
  expect(box().disabled).toBe(true);
  expect(saveButton().disabled).toBe(true);
});

it('shows the server field error under the input and keeps the saved switch value', async () => {
  const user = await open();
  api.putEmailConfig.mockRejectedValue(new ApiError(422, 'invalid_email_config', {
    code: 'invalid_email_config', fields: { test_inbox_address: 'Enter a valid email address.' },
  }));
  await user.type(box(), 'nonsense');
  await user.click(toggle());
  expect(await screen.findByText('Enter a valid email address.')).toBeTruthy();
  expect(toggle().checked).toBe(false);
  expect(status()).toBe(OFF_LINE);
  expect(box().value).toBe('nonsense');
  expectTiedToBox('Enter a valid email address.');
  await user.type(box(), 'x');
  expect(screen.queryByText('Enter a valid email address.')).toBeNull();
});

it('shows a plain failure in words', async () => {
  const user = await open(ON);
  api.putEmailConfig.mockRejectedValue(new ApiError(500, 'unknown_error'));
  await user.click(toggle());
  expect(await screen.findByText('Could not save the email settings.')).toBeTruthy();
  expect(screen.queryByText('unknown_error')).toBeNull();
  expectBoxNotMarked();
  expect(toggle().checked).toBe(true);
  expect(toggle().disabled).toBe(false);
});

it('shows what the server has after a failed save, keeping the error and the typed text', async () => {
  const user = await open();
  api.putEmailConfig.mockImplementation(async () => {
    server = ON;
    throw new TypeError('Failed to fetch');
  });
  await user.type(box(), 'other@test.example.com');
  await user.click(toggle());
  await waitFor(() => expect(status()).toBe(onLine('tester@test.example.com')));
  expect(toggle().checked).toBe(true);
  expect(toggle().disabled).toBe(false);
  expect(screen.getByText('Could not save the email settings.')).toBeTruthy();
  expect(box().value).toBe('other@test.example.com');
});

it('a refused address also shows what the server has, keeping the error and the typed text', async () => {
  const user = await open({ ...ON, test_inbox_enabled: false });
  server = ON;                                      // turned on in another tab
  api.putEmailConfig.mockRejectedValue(new ApiError(422, 'invalid_email_config', {
    code: 'invalid_email_config', fields: { test_inbox_address: 'Enter an address first.' },
  }));
  await user.clear(box());
  await user.click(saveButton());
  await waitFor(() => expect(status()).toBe(onLine('tester@test.example.com')));
  expect(toggle().checked).toBe(true);
  expectTiedToBox('Enter an address first.');
  expect(box().value).toBe('');
});

it('leaves things as they are when loading again fails too', async () => {
  const user = await open(ON);
  api.putEmailConfig.mockRejectedValue(new TypeError('Failed to fetch'));
  api.getEmailConfig.mockRejectedValue(new TypeError('Failed to fetch'));
  await user.clear(box());
  await user.type(box(), 'other@test.example.com{Enter}');
  await waitFor(() => expect(saveButton().disabled).toBe(false));
  expect(api.getEmailConfig).toHaveBeenCalledTimes(2);
  expect(screen.getByText('Could not save the email settings.')).toBeTruthy();
  expect(status()).toBe(onLine('tester@test.example.com'));
  expect(toggle().checked).toBe(true);
  expect(box().value).toBe('other@test.example.com');
});

it('shows the read-only mode message when that refuses a save', async () => {
  const user = await open(ON);
  api.putEmailConfig.mockRejectedValue(
    new ApiError(423, 'read_only_mode', undefined, 'The system is in read-only mode.'));
  await user.click(toggle());
  expect(await screen.findByText('The system is in read-only mode.')).toBeTruthy();
  expectBoxNotMarked();
  expect(toggle().checked).toBe(true);
});

it('says when the settings cannot load', async () => {
  api.getEmailConfig.mockRejectedValue(new Error('boom'));
  render(<EmailTab />);
  expect(await screen.findByText('Could not load the email settings.')).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
});
