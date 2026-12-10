// @vitest-environment jsdom
/**
 * The record-type dropdown is fed by GET /status-values/record-types (the
 * API's frozen registry), not a list kept in the portal — so every record
 * type is offered and a deploy that adds one needs no portal change.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { ApiError } from '../../lib/api';

import type { StatusValue } from '../../lib/api';

const api = vi.hoisted(() => ({
  listStatusRecordTypes: vi.fn(),
  createStatusValue: vi.fn(),
  updateStatusValue: vi.fn(),
}));
vi.mock('../../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api')>()),
  ...api,
}));

import StatusEditModal from './StatusEditModal';

const TYPES = [
  { id: 'site', label: 'Site', resource: 'sites', array: false },
  { id: 'partner_type', label: 'Partner type', resource: 'partners', array: true },
  { id: 'device_type', label: 'Device type', resource: 'scanning_hardware', array: false },
];

beforeEach(() => {
  api.listStatusRecordTypes.mockResolvedValue(TYPES);
});
afterEach(cleanup);

it('create mode offers every record type the API registry returns', async () => {
  render(<StatusEditModal value={null} canChange onClose={() => {}} onSaved={() => {}} />);
  await waitFor(() => expect(api.listStatusRecordTypes).toHaveBeenCalled());
  const select = await screen.findByLabelText(/Record type/) as HTMLSelectElement;
  const labels = [...select.options].map((o) => o.textContent).filter((l) => l && !l.startsWith('Select'));
  expect(labels).toEqual(['Site', 'Partner type', 'Device type']);
  expect([...select.options].map((o) => o.value)).toContain('partner_type');
});

it('edit mode shows the registry label for the existing record type', async () => {
  const value: StatusValue = {
    record_type: 'partner_type', key: 'cable', label: 'Cable', description: '',
    color: '#1668a7', sort_order: 3, is_active: true,
  } as StatusValue;
  render(<StatusEditModal value={value} canChange onClose={() => {}} onSaved={() => {}} />);
  expect(await screen.findByText('Partner type')).toBeTruthy();
});

it('says so when the registry cannot be loaded', async () => {
  api.listStatusRecordTypes.mockRejectedValue(new Error('boom'));
  render(<StatusEditModal value={null} canChange onClose={() => {}} onSaved={() => {}} />);
  expect(await screen.findByText(/Could not load record types/)).toBeTruthy();
});

const assetValue: StatusValue = {
  record_type: 'asset', key: 'racked', label: 'Racked', description: '',
  color: '#1668a7', sort_order: 3, is_active: true, usage_count: 2, progress_weight: 15,
  availability: { portal: 'yes', kiosk_web: 'yes', kiosk_app: 'yes' },
};

const open = (value: StatusValue) => {
  const onSaved = vi.fn(); const onClose = vi.fn();
  render(<StatusEditModal value={value} canChange onClose={onClose} onSaved={onSaved} />);
  return { onSaved, onClose };
};

it('asset status shows three segmented rows instead of the checkbox', async () => {
  open(assetValue);
  for (const name of ['Portal', 'Kiosk web', 'Kiosk app']) {
    const group = await screen.findByRole('group', { name: `${name} availability` });
    for (const b of ['Yes', 'No', 'Developers only']) {
      expect(within(group).getByRole('button', { name: b })).toBeTruthy();
    }
  }
  expect(screen.queryByText('Available in pickers')).toBeNull();
  expect(screen.getByText(/2 records use/)).toBeTruthy();
});

it('site status keeps the checkbox', async () => {
  open({ ...assetValue, record_type: 'site', availability: null });
  expect(await screen.findByLabelText('Available in pickers')).toBeTruthy();
  expect(screen.queryByRole('group', { name: 'Portal availability' })).toBeNull();
});

it('saving sends the chosen availability', async () => {
  api.updateStatusValue.mockResolvedValue({});
  const { onSaved } = open(assetValue);
  const kw = await screen.findByRole('group', { name: 'Kiosk web availability' });
  fireEvent.click(within(kw).getByRole('button', { name: 'Developers only' }));
  expect(within(kw).getByRole('button', { name: 'Developers only' })
    .getAttribute('aria-pressed')).toBe('true');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(api.updateStatusValue).toHaveBeenCalledWith('asset', 'racked', {
    availability: { portal: 'yes', kiosk_web: 'dev', kiosk_app: 'yes' },
  });
});

it.each([
  ['use_availability', "Set this status's availability with Portal, Kiosk web and Kiosk app."],
  ['invalid_availability', 'Each setting must be Yes, No or Developers only.'],
  ['availability_not_supported', 'Only asset statuses have these settings.'],
])('%s error shows its message', async (code, message) => {
  api.updateStatusValue.mockRejectedValue(new ApiError(422, code, 'x'));
  open(assetValue);
  const p = await screen.findByRole('group', { name: 'Portal availability' });
  fireEvent.click(within(p).getByRole('button', { name: 'No' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText(message)).toBeTruthy();
});

it('create mode shows the availability rows once asset is chosen and posts the choice', async () => {
  api.listStatusRecordTypes.mockResolvedValue(
    [...TYPES, { id: 'asset', label: 'Asset', resource: 'assets', array: false }]);
  api.createStatusValue.mockResolvedValue({ ...assetValue, key: 'new' });
  const onSaved = vi.fn();
  render(<StatusEditModal value={null} canChange onClose={() => {}} onSaved={onSaved} />);
  const select = await screen.findByLabelText(/Record type/) as HTMLSelectElement;
  await waitFor(() => expect(select.disabled).toBe(false));
  expect(screen.queryByRole('group', { name: 'Portal availability' })).toBeNull();
  fireEvent.change(select, { target: { value: 'asset' } });
  const ka = await screen.findByRole('group', { name: 'Kiosk app availability' });
  expect(screen.queryByText('Available in pickers')).toBeNull();
  fireEvent.click(within(ka).getByRole('button', { name: 'No' }));
  const [key, label] = screen.getAllByRole('textbox') as HTMLInputElement[];
  fireEvent.change(key, { target: { value: 'new' } });
  fireEvent.change(label, { target: { value: 'New' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create status' }));
  await waitFor(() => expect(api.createStatusValue).toHaveBeenCalled());
  expect(api.createStatusValue.mock.calls[0][0]).toMatchObject({
    record_type: 'asset',
    availability: { portal: 'yes', kiosk_web: 'yes', kiosk_app: 'no' },
  });
});
