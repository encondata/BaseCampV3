// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const helper = vi.hoisted(() => ({
  getWifiNetworks: vi.fn(),
  joinWifi: vi.fn(),
  openSignin: vi.fn(),
}));
vi.mock('../../lib/hostHelper', async (orig) => ({
  ...(await orig<typeof import('../../lib/hostHelper')>()),
  getWifiNetworks: helper.getWifiNetworks,
  joinWifi: helper.joinWifi,
  openSignin: helper.openSignin,
}));

import { HelperError, type Connectivity } from '../../lib/hostHelper';
import NetworkModal, { WIFI_LIST_MS } from './NetworkModal';

const NETWORKS = {
  networks: [
    { ssid: 'CSG-Ops', signal: 72, secure: true, active: true },
    { ssid: 'Lobby', signal: 40, secure: false, active: false },
  ],
  wired: { connected: false, device: 'enp0s31f6' },
};

let visibility: DocumentVisibilityState = 'visible';
const setVisibility = (v: DocumentVisibilityState) => {
  visibility = v;
  act(() => { document.dispatchEvent(new Event('visibilitychange')); });
};

beforeEach(() => {
  vi.useFakeTimers();
  visibility = 'visible';
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
  helper.getWifiNetworks.mockReset().mockResolvedValue(NETWORKS);
  helper.joinWifi.mockReset();
  helper.openSignin.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  delete (document as { visibilityState?: unknown }).visibilityState;
});

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const renderModal = () => render(<NetworkModal onClose={() => {}} onChanged={() => {}} />);

it('lists again every 15 s', async () => {
  renderModal();
  await flush();
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  expect(WIFI_LIST_MS).toBe(15_000);
  await wait(WIFI_LIST_MS - 1);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  await wait(1);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(2);
  await wait(WIFI_LIST_MS);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(3);
});

it('a slow list never overlaps the next one: the 15 s start after it settles', async () => {
  let answer!: (v: typeof NETWORKS) => void;
  helper.getWifiNetworks.mockReturnValueOnce(new Promise((r) => { answer = r; }));
  renderModal();
  await flush();
  await wait(WIFI_LIST_MS * 3);                     // a rescan that takes 45 s
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  await act(async () => { answer(NETWORKS); });
  await wait(WIFI_LIST_MS - 1);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  await wait(1);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(2);
});

it('does not list while a join is under way', async () => {
  let joined!: (v: { ok: true }) => void;
  helper.joinWifi.mockReturnValueOnce(new Promise((r) => { joined = r; }));
  renderModal();
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Lobby/ }));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Join' }));
  expect(helper.joinWifi).toHaveBeenCalledWith('Lobby', '');
  await wait(WIFI_LIST_MS * 3);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  await act(async () => { joined({ ok: true }); });
  await flush();
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(2);   // once, right after the join
});

it('stops listing once closed', async () => {
  const { unmount } = renderModal();
  await flush();
  unmount();
  await wait(WIFI_LIST_MS * 3);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  expect(vi.getTimerCount()).toBe(0);
});

it('pauses while the page is hidden and lists again when it is back', async () => {
  renderModal();
  await flush();
  setVisibility('hidden');
  await wait(WIFI_LIST_MS * 3);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(1);
  setVisibility('visible');
  await flush();
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(2);
  await wait(WIFI_LIST_MS);
  expect(helper.getWifiNetworks).toHaveBeenCalledTimes(3);
});

it('when the first list fails, the wired line does not claim there is no adapter', async () => {
  helper.getWifiNetworks.mockRejectedValueOnce(new Error('down'));
  renderModal();
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  expect(within(dialog).queryByText('No wired adapter')).toBeNull();
  expect(within(dialog).getByText("Couldn't read the wired status.")).toBeTruthy();
  await wait(WIFI_LIST_MS);
  expect(within(dialog).getByText('Not connected (enp0s31f6)')).toBeTruthy();
});

const renderWith = (connectivity?: Connectivity, signinSsid?: string) =>
  render(<NetworkModal onClose={() => {}} onChanged={() => {}} connectivity={connectivity}
                       signinSsid={signinSsid} />);

it('shows the sign-in notice and button when the network needs a sign-in', async () => {
  renderWith('portal', 'CSG-Ops');
  await flush();
  expect(screen.getByText('CSG-Ops needs you to sign in.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Open sign-in page' })).toBeTruthy();
});

it('names the network from the tray, before the list has loaded', async () => {
  helper.getWifiNetworks.mockReturnValueOnce(new Promise(() => {}));   // a rescan still running
  renderWith('portal', 'Lobby');
  await flush();
  expect(screen.getByText('Looking for Wi-Fi networks…')).toBeTruthy();
  expect(screen.getByText('Lobby needs you to sign in.')).toBeTruthy();
});

it('says "This network" without a Wi-Fi name, whatever the list says', async () => {
  renderWith('portal', undefined);
  await flush();
  expect(screen.getByText('This network needs you to sign in.')).toBeTruthy();
});

it('offers only the button on limited connectivity', async () => {
  renderWith('limited');
  await flush();
  expect(screen.queryByText(/needs you to sign in/)).toBeNull();
  expect(screen.getByRole('button', { name: 'Open sign-in page' })).toBeTruthy();
});

it('shows no sign-in parts when the helper sends no connectivity', async () => {
  renderWith(undefined);
  await flush();
  expect(screen.queryByText(/needs you to sign in/)).toBeNull();
  expect(screen.queryByRole('button', { name: 'Open sign-in page' })).toBeNull();
});

it('opens the sign-in page', async () => {
  helper.openSignin.mockResolvedValue({ ok: true });
  renderWith('portal');
  await flush();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open sign-in page' })); });
  expect(helper.openSignin).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Opening the sign-in page. The kiosk comes back once you're signed in or you close that window.")).toBeTruthy();
});

it('says so when the sign-in page cannot open', async () => {
  helper.openSignin.mockRejectedValue(new HelperError('failed'));
  renderWith('portal');
  await flush();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open sign-in page' })); });
  expect(screen.getByText("Couldn't open the sign-in page. Try again.")).toBeTruthy();
});

it('keeps Join and the sign-in button off while the sign-in request runs', async () => {
  let opened!: (v: { ok: true }) => void;
  helper.openSignin.mockReturnValueOnce(new Promise((r) => { opened = r; }));
  renderWith('portal', 'CSG-Ops');
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Lobby/ }));
  const join = within(dialog).getByRole('button', { name: 'Join' }) as HTMLButtonElement;
  const signin = within(dialog).getByRole('button', { name: 'Open sign-in page' }) as HTMLButtonElement;
  expect(join.disabled).toBe(false);
  await act(async () => { fireEvent.click(signin); });
  expect(join.disabled).toBe(true);
  expect(signin.disabled).toBe(true);
  fireEvent.submit(dialog);
  expect(helper.joinWifi).not.toHaveBeenCalled();
  await act(async () => { opened({ ok: true }); });
  expect(join.disabled).toBe(false);
  expect(signin.disabled).toBe(false);
});

it('clears the sign-in message once the network no longer needs a sign-in', async () => {
  helper.openSignin.mockRejectedValue(new HelperError('failed'));
  const { rerender } = renderWith('portal', 'CSG-Ops');
  await flush();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open sign-in page' })); });
  expect(screen.getByText("Couldn't open the sign-in page. Try again.")).toBeTruthy();
  rerender(<NetworkModal onClose={() => {}} onChanged={() => {}} connectivity="full" signinSsid="CSG-Ops" />);
  await flush();
  expect(screen.queryByText("Couldn't open the sign-in page. Try again.")).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

it("keeps a join's message when the network stops needing a sign-in", async () => {
  helper.joinWifi.mockRejectedValueOnce(new HelperError('not_found'));
  const { rerender } = renderWith('portal', 'CSG-Ops');
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Lobby/ }));
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Join' })); });
  expect(within(dialog).getByRole('alert').textContent).toBe('Lobby is out of range.');
  rerender(<NetworkModal onClose={() => {}} onChanged={() => {}} connectivity="full" signinSsid="CSG-Ops" />);
  await flush();
  expect(within(dialog).getByRole('alert').textContent).toBe('Lobby is out of range.');
});

it('picking the network that is already picked keeps the typed password', async () => {
  helper.getWifiNetworks.mockResolvedValue({
    ...NETWORKS,
    networks: [...NETWORKS.networks, { ssid: 'Warehouse', signal: 51, secure: true, active: false }],
  });
  renderModal();
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Warehouse/ }));
  fireEvent.change(within(dialog).getByLabelText('Password'), { target: { value: 'typed' } });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Warehouse/ }));
  expect((within(dialog).getByLabelText('Password') as HTMLInputElement).value).toBe('typed');
  fireEvent.click(within(dialog).getByRole('radio', { name: /Lobby/ }));
  fireEvent.click(within(dialog).getByRole('radio', { name: /Warehouse/ }));
  expect((within(dialog).getByLabelText('Password') as HTMLInputElement).value).toBe('');
});

it('the password field is a label over its input, in one cell across the form', async () => {
  helper.getWifiNetworks.mockResolvedValue({
    ...NETWORKS,
    networks: [...NETWORKS.networks, { ssid: 'Warehouse', signal: 51, secure: true, active: false }],
  });
  renderModal();
  await flush();
  const dialog = screen.getByRole('dialog', { name: 'Network' });
  fireEvent.click(within(dialog).getByRole('radio', { name: /Warehouse/ }));
  const input = within(dialog).getByLabelText('Password');
  // .pf-form is a two-column grid: the label and the input share one cell, which spans both
  const cell = input.parentElement!;
  expect(cell.tagName).toBe('DIV');
  expect(cell.classList.contains('full')).toBe(true);
  expect(cell.parentElement!.classList.contains('pf-form')).toBe(true);
  expect(cell.parentElement!.classList.contains('kiosk-wifi-pass')).toBe(true);
  expect(Array.from(cell.children).map((el) => el.tagName)).toEqual(['LABEL', 'INPUT']);
  expect(cell.parentElement!.children).toHaveLength(1);
});
