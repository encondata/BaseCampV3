// @vitest-environment jsdom
// No jest-dom matchers in this project (see AiLookupControls.test.tsx).
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  getLabelSettings: vi.fn(),
  updateLabelSettings: vi.fn(),
  // Shaped like the real one: the message is the code unless one is given.
  ApiError: class ApiError extends Error {
    constructor(public status: number, public code: string, public detail?: unknown, message?: string) {
      super(message ?? code);
    }
  },
}));
vi.mock('../../lib/api', () => api);

const { default: LabelControls } = await import('./LabelControls');

const TITLE = 'Auto generate labels on location update';

beforeEach(() => {
  vi.clearAllMocks();
  api.getLabelSettings.mockResolvedValue({ auto_generate_on_location_update: false });
});
afterEach(cleanup);

const toggle = () => screen.getByRole('checkbox', { name: TITLE }) as HTMLInputElement;
const loaded = () => waitFor(() => expect(toggle().disabled).toBe(false));

it('shows the server value when off', async () => {
  render(<LabelControls canChange />);
  await loaded();
  expect(toggle().checked).toBe(false);
  expect(screen.getByText(TITLE)).toBeTruthy();
  expect(screen.getByText(/When off, labels are only made on Generate Labels\./)).toBeTruthy();
});

it('shows the server value when on', async () => {
  api.getLabelSettings.mockResolvedValue({ auto_generate_on_location_update: true });
  render(<LabelControls canChange />);
  await waitFor(() => expect(toggle().checked).toBe(true));
});

it('saves a click and shows the answer', async () => {
  api.updateLabelSettings.mockResolvedValue({ auto_generate_on_location_update: true });
  render(<LabelControls canChange />);
  await loaded();
  await userEvent.click(toggle());
  expect(api.updateLabelSettings).toHaveBeenCalledWith({ auto_generate_on_location_update: true });
  await waitFor(() => expect(toggle().checked).toBe(true));
});

it('keeps the old value and shows an error when a save fails', async () => {
  api.updateLabelSettings.mockRejectedValue(new Error('boom'));
  render(<LabelControls canChange />);
  await loaded();
  await userEvent.click(toggle());
  expect(await screen.findByText('Could not save.')).toBeTruthy();
  expect(toggle().checked).toBe(false);
  expect(toggle().disabled).toBe(false);
});

it('shows the plain error, not the code, when the server refuses a save', async () => {
  api.updateLabelSettings.mockRejectedValue(new api.ApiError(500, 'unknown_error'));
  render(<LabelControls canChange />);
  await loaded();
  await userEvent.click(toggle());
  expect(await screen.findByText('Could not save.')).toBeTruthy();
  expect(screen.queryByText('unknown_error')).toBeNull();
  expect(toggle().checked).toBe(false);
});

it('shows the read-only mode message when that refuses a save', async () => {
  api.updateLabelSettings.mockRejectedValue(
    new api.ApiError(503, 'read_only_mode', undefined, 'The system is in read-only mode.'));
  render(<LabelControls canChange />);
  await loaded();
  await userEvent.click(toggle());
  expect(await screen.findByText('The system is in read-only mode.')).toBeTruthy();
});

it('is disabled while a save is pending', async () => {
  api.updateLabelSettings.mockReturnValue(new Promise(() => {}));
  render(<LabelControls canChange />);
  await loaded();
  await userEvent.click(toggle());
  expect(toggle().disabled).toBe(true);
});

it('is disabled until loaded', () => {
  api.getLabelSettings.mockReturnValue(new Promise(() => {}));
  render(<LabelControls canChange />);
  expect(toggle().disabled).toBe(true);
});

it('is read-only without settings:change', async () => {
  api.getLabelSettings.mockResolvedValue({ auto_generate_on_location_update: true });
  render(<LabelControls canChange={false} />);
  await waitFor(() => expect(toggle().checked).toBe(true));
  expect(toggle().disabled).toBe(true);
});

it('shows an error when the settings cannot load', async () => {
  api.getLabelSettings.mockRejectedValue(new Error('boom'));
  render(<LabelControls canChange />);
  expect(await screen.findByText('Could not load label settings.')).toBeTruthy();
  expect(toggle().disabled).toBe(true);
});
