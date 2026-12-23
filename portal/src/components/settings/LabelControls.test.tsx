// @vitest-environment jsdom
// No jest-dom matchers in this project (see AiLookupControls.test.tsx).
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  getLabelSettings: vi.fn(),
  updateLabelSettings: vi.fn(),
  ApiError: class ApiError extends Error { code = ''; },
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
