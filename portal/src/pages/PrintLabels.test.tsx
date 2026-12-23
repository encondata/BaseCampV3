// portal/src/pages/PrintLabels.test.tsx
// @vitest-environment jsdom
/**
 * /labels/print — wiring of the five-step flow with the API, the printer
 * hook, and the offline cache all mocked: picker filter + summary, type
 * coverage, printer card states, selection → print validation, the
 * inline print path (settings applied, blanks in rack mode), the batch
 * modal path, settings persistence, and the offline fallback.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { ContainerItem, GeneratedLabelBundle, InitiativeAssetRow, InitiativeItem, LabelVocab } from '../lib/api';

const api = vi.hoisted(() => ({
  listInitiatives: vi.fn(), listInitiativeAssets: vi.fn(), listLabelVocab: vi.fn(), getGeneratedLabelBundle: vi.fn(),
  listContainers: vi.fn(),
}));
vi.mock('../lib/api', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api')>()), ...api,
}));

const printer = vi.hoisted(() => ({
  supported: true, connected: false, productName: null as string | null, notice: null,
  clearNotice: vi.fn(), connect: vi.fn(async () => undefined), disconnect: vi.fn(async () => undefined),
  connectTo: vi.fn(async (_device: unknown) => undefined),
  knownDevices: vi.fn(async (): Promise<unknown[]> => []),
  send: vi.fn(async (_zpl: string) => undefined), waitForIdle: vi.fn(async (_n: number, onQueued?: (q: number) => void) => { onQueued?.(0); }),
  // ~HI: a 203 DPI printer (the fixtures' labels) unless a test says otherwise
  identify: vi.fn(async (): Promise<{ dpi: number } | null> => ({ dpi: 203 })),
}));
vi.mock('../lib/useZebraPrinter', () => ({ useZebraPrinter: () => printer }));

const cache = vi.hoisted(() => {
  const inis = new Map<string, unknown>();
  const bundles = new Map<string, unknown>();
  return {
    inis, bundles,
    cacheAvailable: () => true,
    bundleKey: (i: string, t: string) => `${i}:${t}`,
    putInitiative: vi.fn(async (e: { initiative: { id: string } }) => { inis.set(e.initiative.id, { ...e, cached_at: new Date().toISOString() }); }),
    getInitiative: vi.fn(async (id: string) => inis.get(id) ?? null),
    listInitiatives: vi.fn(async () => Array.from(inis.values())),
    putBundle: vi.fn(async (b: { initiative_id: string; label_type: string }, name: string) => { bundles.set(`${b.initiative_id}:${b.label_type}`, { ...b, initiative_name: name, cached_at: new Date().toISOString() }); }),
    getBundle: vi.fn(async (i: string, t: string) => bundles.get(`${i}:${t}`) ?? null),
    listBundles: vi.fn(async () => Array.from(bundles.values())),
    listBundleSummaries: vi.fn(async () => Array.from(bundles.values()).map((b) => {
      const bb = b as { initiative_id: string; initiative_name: string; label_type: string; cached_at: string; labels: unknown[] };
      return { initiative_id: bb.initiative_id, initiative_name: bb.initiative_name, label_type: bb.label_type, cached_at: bb.cached_at, label_count: bb.labels.length };
    })),
    deleteBundle: vi.fn(async (i: string, t: string) => { bundles.delete(`${i}:${t}`); }),
    deleteInitiative: vi.fn(async () => undefined),
    clearAll: vi.fn(async () => { inis.clear(); bundles.clear(); }),
  };
});
vi.mock('../lib/labelCache', () => cache);

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ preferences: { list_prefs: {} }, updatePreferences: vi.fn(async () => true) }),
}));

if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};

const { default: PrintLabels } = await import('./PrintLabels');

const ini = (id: string, name: string, status = 'planned'): InitiativeItem => ({
  id, name, status, status_label: status, status_color: '#000', initiative_type: 'move', type_label: 'Move',
  type_color: '#000', client_name: 'Acme', archived_at: null, scheduled_start: '2026-10-01T00:00:00Z',
  scheduled_end: null, origin_site_name: 'NAP11', destination_site_name: 'NAP22', created_at: '2026-09-01T00:00:00Z',
} as unknown as InitiativeItem);

const row = (n: number, rack: string, ru: number): InitiativeAssetRow => ({
  id: `j${n}`, asset_id: `a${n}`, source_rack: rack, source_ru: ru, status: 'planned', status_label: 'Planned',
  status_color: '#123', asset: { id: `a${n}`, legacy_id: 38000 + n, serial_number: `SN${n}`, name: `asset-${n}`, model_make: 'Dell', model_name: 'R740' },
} as unknown as InitiativeAssetRow);

const vocab: LabelVocab[] = [
  { kind: 'type', key: 'top', label: 'Top Label', description: '', meta: {}, sort_order: 1, is_active: true, usage_count: null },
  { kind: 'type', key: 'front', label: 'Front Label', description: '', meta: {}, sort_order: 2, is_active: true, usage_count: null },
  { kind: 'type', key: 'container', label: 'Container Label', description: '', meta: { default_copies: 5 }, sort_order: 4, is_active: true, usage_count: null },
  { kind: 'size', key: '4x2', label: '4" x 2"', description: '', meta: { width_in: 4, height_in: 2 }, sort_order: 1, is_active: true, usage_count: null },
  { kind: 'dpi', key: '300', label: '300 DPI', description: '', meta: { dots: 300 }, sort_order: 2, is_active: true, usage_count: null },
];

const bundleFor = (ids: string[], type = 'top', staleIds: string[] = []): GeneratedLabelBundle => ({
  initiative_id: 'i1', label_type: type, fetched_at: 'now',
  labels: ids.map((id) => ({
    id: `g-${id}`, entity_type: 'asset', entity_id: id, template_id: 't', template_name: 'T', template_version: 1,
    language_key: 'zpl', size_key: '4x2', dpi_key: '203', stale: staleIds.includes(id), generated_at: 'now', code: `^XA^PW812^FD${id}^FS^XZ`,
  })),
});

const ROWS = [row(1, 'R1', 40), row(2, 'R1', 42), row(3, 'R2', 10)];

const container = (id: string, over: Partial<ContainerItem> = {}): ContainerItem => ({
  id, name: `crate-${id}`, rfid_tag: null, container_type: 'pallet', type_label: 'Pallet', type_color: '#abc',
  status: 'packed', status_label: 'Packed', status_color: '#123', site_id: 's1', site_name: 'NAP11',
  location_detail: '', asset_count: 2, last_audit_at: null, last_validated_at: null, archived_at: null,
  created_at: '2026-09-01T00:00:00Z', initiative_id: 'i1', initiative_name: 'NAP11', label_tag: null, ...over,
});
const CONTAINERS = [container('k1'), container('k2'), container('k3', { archived_at: '2026-01-01T00:00:00Z' })];

beforeEach(() => {
  localStorage.clear();
  cache.inis.clear(); cache.bundles.clear();
  printer.connected = false; printer.productName = null; printer.send.mockClear(); printer.connect.mockClear();
  printer.identify.mockReset(); printer.identify.mockResolvedValue({ dpi: 203 });
  printer.connectTo.mockClear();
  printer.knownDevices.mockReset(); printer.knownDevices.mockResolvedValue([]);
  api.listInitiatives.mockResolvedValue([ini('i1', 'NAP11'), ini('i2', 'Done move', 'completed')]);
  api.listLabelVocab.mockResolvedValue(vocab);
  api.listInitiativeAssets.mockResolvedValue(ROWS);
  api.listContainers.mockResolvedValue(CONTAINERS);
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => (
    t === 'container' ? bundleFor(['k1', 'k2'], t) : bundleFor(t === 'top' ? ['a1', 'a2', 'a3'] : ['a1'], t)));
});
afterEach(cleanup);

const renderPage = () => render(<MemoryRouter><PrintLabels /></MemoryRouter>);

async function pickInitiative() {
  await userEvent.click(screen.getByPlaceholderText('Choose an initiative…'));
  await userEvent.click(await screen.findByText('NAP11'));
  await screen.findByText('Showing 3 of 3 assets');
}

it('renders the header, hides finished initiatives, and shows the summary + coverage after a pick', async () => {
  renderPage();
  expect(screen.getByText('Print Labels')).toBeTruthy();
  await userEvent.click(screen.getByPlaceholderText('Choose an initiative…'));
  expect(await screen.findByText('NAP11')).toBeTruthy();
  expect(screen.queryByText('Done move')).toBeNull();
  await userEvent.click(screen.getByText('NAP11'));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByText('3 assets')).toBeTruthy();
  expect(screen.getByText('3 of 3 assets have a Top Label')).toBeTruthy();
  expect(screen.getByText('Container Label')).toBeTruthy();
  expect(cache.putInitiative).toHaveBeenCalled();
  expect(cache.putBundle).toHaveBeenCalled();
});

it('switching to Front shows its coverage and Custom reveals the raw ZPL box', async () => {
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Front Label/ }));
  expect(await screen.findByText('1 of 3 assets have a Front Label · 2 missing')).toBeTruthy();
  await userEvent.click(screen.getByRole('radio', { name: /Custom/ }));
  expect(screen.getByLabelText('Raw ZPL')).toBeTruthy();
});

it('Custom prints the raw ZPL once with no asset ticked, and once per ticked asset', async () => {
  printer.connected = true; printer.productName = 'ZD421';
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Custom/ }));
  expect(screen.getByText('Send raw ZPL to the printer once, or once per selected asset')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Raw ZPL'), { target: { value: '^XA^FDhello^FS^XZ' } });
  expect(screen.getByText('The ZPL prints once; select assets to print it once per asset')).toBeTruthy();
  const once = screen.getByRole('button', { name: 'Print 1 label' }) as HTMLButtonElement;
  expect(once.disabled).toBe(false);
  await userEvent.click(once);
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(1));
  expect(printer.send).toHaveBeenCalledWith('^XA^FDhello^FS^XZ');
  expect(await screen.findByText('Successfully printed 1 label(s)')).toBeTruthy();

  printer.send.mockClear();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(3));
  expect(new Set(printer.send.mock.calls.map((c) => c[0]))).toEqual(new Set(['^XA^FDhello^FS^XZ']));
});

it('a label type other than Custom still needs a selection', async () => {
  printer.connected = true; printer.productName = 'ZD421';
  renderPage();
  await pickInitiative();
  expect(screen.getByText('Select assets to print labels')).toBeTruthy();
  expect((screen.getByRole('button', { name: 'Print 0 labels' }) as HTMLButtonElement).disabled).toBe(true);
});

it('printer card: connect button calls the hook; unsupported browsers get an explanation', async () => {
  renderPage();
  await userEvent.click(screen.getByRole('button', { name: 'Connect via USB' }));
  expect(printer.connect).toHaveBeenCalledTimes(1);
  cleanup();
  printer.supported = false;
  renderPage();
  expect(screen.getByText('USB printing needs Chrome or Edge on a secure (https or localhost) address.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Connect via USB' })).toBeNull();
  printer.supported = true;
});

it('Step 3 links to Labels › Printers', () => {
  renderPage();
  const step = screen.getByRole('region', { name: 'Printer' });
  const link = within(step).getByRole('link', { name: 'Printer tools' });
  expect(link.getAttribute('href')).toBe('/labels/printers');
  // the last thing in the card, connected or not
  expect(step.querySelector('.plabels-step-body')!.lastElementChild!.contains(link)).toBe(true);
  cleanup();
  printer.connected = true; printer.productName = 'ZD421';
  renderPage();
  const connectedStep = screen.getByRole('region', { name: 'Printer' });
  expect(connectedStep.querySelector('.plabels-step-body')!.lastElementChild!.contains(
    within(connectedStep).getByRole('link', { name: 'Printer tools' }))).toBe(true);
});

it('Step 3 offers known printers while disconnected', async () => {
  const zd = { productName: 'ZD421' };
  const unnamed = {};
  printer.knownDevices.mockResolvedValue([zd, unnamed]);
  renderPage();
  const step = screen.getByRole('region', { name: 'Printer' });
  expect(await within(step).findByText('Known printers:')).toBeTruthy();
  expect(within(step).getByRole('button', { name: 'Connect Zebra printer' })).toBeTruthy();
  // right after the Connect via USB button
  const connect = within(step).getByRole('button', { name: 'Connect via USB' });
  expect(connect.nextElementSibling?.classList.contains('zp-known')).toBe(true);
  await userEvent.click(within(step).getByRole('button', { name: 'Connect ZD421' }));
  expect(printer.connectTo).toHaveBeenCalledTimes(1);
  expect(printer.connectTo).toHaveBeenCalledWith(zd);
  expect(printer.connect).not.toHaveBeenCalled();
});

it('Step 3 shows no known printers when there are none, or while connected', async () => {
  renderPage();
  await waitFor(() => expect(printer.knownDevices).toHaveBeenCalled());
  expect(screen.queryByText('Known printers:')).toBeNull();
  cleanup();
  printer.knownDevices.mockResolvedValue([{ productName: 'ZD421' }]);
  printer.connected = true; printer.productName = 'ZD421';
  renderPage();
  await waitFor(() => expect(printer.knownDevices).toHaveBeenCalledTimes(2));
  expect(screen.queryByText('Known printers:')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Connect ZD421' })).toBeNull();
});

it('the known printers reload after a disconnect', async () => {
  printer.connected = true; printer.productName = 'ZD421';
  const { rerender } = renderPage();
  await waitFor(() => expect(printer.knownDevices).toHaveBeenCalledTimes(1));
  // a printer allowed during this visit: not in the list at mount, in it after the disconnect
  printer.knownDevices.mockResolvedValue([{ productName: 'ZD621' }]);
  printer.connected = false; printer.productName = null;
  rerender(<MemoryRouter><PrintLabels /></MemoryRouter>);
  await waitFor(() => expect(printer.knownDevices).toHaveBeenCalledTimes(2));
  expect(await screen.findByRole('button', { name: 'Connect ZD621' })).toBeTruthy();
});

it('Print is gated and prints selected labels in display order with settings applied', async () => {
  printer.connected = true; printer.productName = 'ZD421';
  renderPage();
  await pickInitiative();
  const print = screen.getByRole('button', { name: /^Print \d/ }) as HTMLButtonElement;
  expect(print.disabled).toBe(true);
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  expect(screen.getByRole('button', { name: 'Print 3 labels' })).toBeTruthy();
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(3));
  // default sort is Source rack asc with RU top-down: a2 (R1/42), a1 (R1/40), a3 (R2/10)
  expect(printer.send.mock.calls.map((c) => c[0])).toEqual([
    '^XA^PW812^FDa2^FS^XZ', '^XA^PW812^FDa1^FS^XZ', '^XA^PW812^FDa3^FS^XZ',
  ]);
  expect(await screen.findByText('Successfully printed 3 label(s)')).toBeTruthy();
});

it('applies offsets/copies from saved settings and feeds blanks between racks in rack mode', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ horizontalOffset: 10, copies: 2, printByRack: true, blanksBetweenRacks: 2 }));
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(4));
  const sent = printer.send.mock.calls.map((c) => c[0]);
  expect(sent[0]).toBe('^XA\n^LS-10^PW822^FDa2^FS^PQ2^XZ');
  expect(sent[1]).toBe('^XA\n^LS-10^PW822^FDa1^FS^PQ2^XZ');
  // rack change R1 → R2: 2 blanks; offsets still apply (V2 ran blanks through the same transform), copies do NOT
  expect(sent[2]).toBe('^XA\n^LS-10^FO10,10^A0N,10,10^FD ^FS^PQ2^XZ');
  expect(sent[3]).toBe('^XA\n^LS-10^PW822^FDa3^FS^PQ2^XZ');
});

it('on Front labels in rack mode, every rack starts with a separator carrying its source rack name', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ copies: 2, printByRack: true, blanksBetweenRacks: 1 }));
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => bundleFor(['a1', 'a2', 'a3'], t));
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Front Label/ }));
  await screen.findByText('3 of 3 assets have a Front Label');
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(5));
  const sent = printer.send.mock.calls.map((c) => c[0]);
  // R1's separator leads the job, R2's comes at the change; each sized to the
  // label (^PW from its code, ^LL from 4x2 at the printer's 203 DPI), and
  // copies multiply the asset labels, not the separators
  expect(sent[0]).toContain('^FH_^FDR1^FS');
  expect(sent[0]).toContain('^PW812\n^LL406');
  expect(sent[0]).toMatch(/\^PQ1\n\^XZ$/);
  expect(sent[1]).toBe('^XA^PW812^FDa2^FS^PQ2^XZ');
  expect(sent[2]).toBe('^XA^PW812^FDa1^FS^PQ2^XZ');
  expect(sent[3]).toContain('^FH_^FDR2^FS');
  expect(sent[4]).toBe('^XA^PW812^FDa3^FS^PQ2^XZ');
  expect(await screen.findByText('Successfully printed 3 label(s)')).toBeTruthy();
});

it('on Front labels, zero blanks between racks feeds no separators at all', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ printByRack: true, blanksBetweenRacks: 0 }));
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => bundleFor(['a1', 'a2', 'a3'], t));
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Front Label/ }));
  await screen.findByText('3 of 3 assets have a Front Label');
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText('Successfully printed 3 label(s)')).toBeTruthy();
  expect(printer.send.mock.calls.map((c) => c[0])).toEqual([
    '^XA^PW812^FDa2^FS^XZ', '^XA^PW812^FDa1^FS^XZ', '^XA^PW812^FDa3^FS^XZ',
  ]);
});

it('blocks printing when selected assets lack labels and offers Deselect missing', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Front Label/ }));
  await screen.findByText('1 of 3 assets have a Front Label · 2 missing');
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText('2 selected asset(s) have no Front Label at 203 DPI — generate at 203 DPI.')).toBeTruthy();
  expect(printer.send).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Deselect missing' }));
  expect(screen.getByRole('button', { name: 'Print 1 label' })).toBeTruthy();
});

it('opens the batch modal above the batch size and walks batches', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ batchSize: 2 }));
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText('Printing labels')).toBeTruthy();
  expect(await screen.findByText('Batch 1 complete! Ready to print next batch.')).toBeTruthy();
  expect(printer.send).toHaveBeenCalledTimes(2);
  expect(printer.waitForIdle).toHaveBeenCalledWith(2, expect.any(Function));
  await userEvent.click(screen.getByRole('button', { name: 'Print next batch (1 labels)' }));
  expect(await screen.findByText('All 3 labels printed successfully!')).toBeTruthy();
  expect(printer.send).toHaveBeenCalledTimes(3);
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(screen.queryByText('Printing labels')).toBeNull();
  expect(screen.getByText('Successfully printed 3 label(s)')).toBeTruthy();
});

it('a failed batch can be reprinted', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ batchSize: 2 }));
  printer.connected = true;
  printer.send.mockRejectedValueOnce(new Error('Printer connection lost. Please reconnect.'));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText('Batch 1 failed: Printer connection lost. Please reconnect.')).toBeTruthy();
  const reprint = screen.getByRole('button', { name: 'Reprint current batch' }) as HTMLButtonElement;
  expect(reprint.disabled).toBe(false);
  await userEvent.click(reprint);
  // 1 failed send (the rejected mock) + 2 successful sends on reprint (batch size 2, both assets resend).
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(3));
  expect(await screen.findByText('Batch 1 complete! Ready to print next batch.')).toBeTruthy();
});

it.each([
  [['a1'], '1 was out of date: the server or the template changed after it was generated. Generate it again for a current label.'],
  [['a1', 'a3'], '2 were out of date: the server or the template changed after they were generated. Generate them again for current labels.'],
])('reports stale labels in the success notice (%j)', async (staleIds, note) => {
  printer.connected = true;
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => bundleFor(['a1', 'a2', 'a3'], t, staleIds));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText(`Successfully printed 3 label(s). ${note}`)).toBeTruthy();
});

it('reports stale labels when the batch window closes', async () => {
  localStorage.setItem('labels.print.settings', JSON.stringify({ batchSize: 2 }));
  printer.connected = true;
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => bundleFor(['a1', 'a2', 'a3'], t, ['a1']));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Print next batch (1 labels)' }));
  expect(await screen.findByText('All 3 labels printed successfully!')).toBeTruthy();
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(await screen.findByText('Successfully printed 3 label(s). 1 was out of date: the server or the template changed after it was generated. Generate it again for a current label.')).toBeTruthy();
});

it('counts only displayed selections', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  await userEvent.type(screen.getByPlaceholderText('Search assets…'), 'asset-3');
  const print = await screen.findByRole('button', { name: 'Print 1 label' });
  expect(screen.getByText(/2 selected asset\(s\) are hidden by the current filters/)).toBeTruthy();
  await userEvent.click(print);
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(1));
  expect(printer.send.mock.calls[0][0]).toBe('^XA^PW812^FDa3^FS^XZ');
});

it('an online refetch keeps the selection', async () => {
  printer.connected = true;
  api.listInitiativeAssets.mockClear();
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  expect(screen.getByRole('button', { name: 'Print 3 labels' })).toBeTruthy();
  expect(api.listInitiativeAssets).toHaveBeenCalledTimes(1);
  window.dispatchEvent(new Event('online'));
  await waitFor(() => expect(api.listInitiativeAssets).toHaveBeenCalledTimes(2));
  expect(screen.getByRole('button', { name: 'Print 3 labels' })).toBeTruthy();
});

it('resets the asset list filters when switching to a different initiative', async () => {
  api.listInitiatives.mockResolvedValueOnce([ini('i1', 'NAP11'), ini('i2', 'Done move', 'completed'), ini('i3', 'NAP22')]);
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('tab', { name: 'Missing' }));
  expect(screen.getByText('Showing 0 of 3 assets')).toBeTruthy();

  await userEvent.click(screen.getByRole('combobox'));
  await userEvent.click(await screen.findByText('NAP22'));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByRole('tab', { name: 'Missing' }).getAttribute('aria-selected')).toBe('false');
});

it('ignores a bundle that arrives after the type changed', async () => {
  printer.connected = true;
  const deferredTop: { resolve?: (b: GeneratedLabelBundle) => void } = {};
  api.getGeneratedLabelBundle.mockImplementation((_i: string, t: string) => {
    if (t === 'top') return new Promise<GeneratedLabelBundle>((resolve) => { deferredTop.resolve = resolve; });
    return Promise.resolve(bundleFor(['a1'], t));
  });
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Front Label/ }));
  await screen.findByText('1 of 3 assets have a Front Label · 2 missing');
  deferredTop.resolve?.(bundleFor(['a1', 'a2', 'a3'], 'top'));
  await waitFor(() => expect(screen.getByText('1 of 3 assets have a Front Label · 2 missing')).toBeTruthy());
});

it('settings modal edits persist to localStorage and mark the gear', async () => {
  renderPage();
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  const copies = screen.getByLabelText('Copies');
  fireEvent.change(copies, { target: { value: '4' } });
  fireEvent.blur(copies);
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(JSON.parse(localStorage.getItem('labels.print.settings') ?? '{}').copies).toBe(4);
  expect(screen.getAllByRole('button', { name: 'Print settings' })[0].querySelector('.plabels-modified')).toBeTruthy();
});

it('falls back to the cache with an offline banner when the API fails', async () => {
  cache.inis.set('i1', { initiative: ini('i1', 'NAP11'), roster: ROWS, cached_at: new Date().toISOString() });
  cache.bundles.set('i1:top', { ...bundleFor(['a1', 'a2', 'a3']), initiative_name: 'NAP11', cached_at: new Date().toISOString() });
  api.listInitiatives.mockRejectedValue(new TypeError('Failed to fetch'));
  api.listInitiativeAssets.mockRejectedValue(new TypeError('Failed to fetch'));
  api.getGeneratedLabelBundle.mockRejectedValue(new TypeError('Failed to fetch'));
  renderPage();
  await userEvent.click(screen.getByPlaceholderText('Choose an initiative…'));
  await userEvent.click(await screen.findByText('NAP11'));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByText(/Offline — using labels downloaded/)).toBeTruthy();
  expect(screen.getByText('3 of 3 assets have a Top Label')).toBeTruthy();
});

it('keeps the offline banner up when the roster comes back online but the bundle is still served from cache', async () => {
  cache.inis.set('i1', { initiative: ini('i1', 'NAP11'), roster: ROWS, cached_at: new Date().toISOString() });
  cache.bundles.set('i1:top', { ...bundleFor(['a1', 'a2', 'a3']), initiative_name: 'NAP11', cached_at: new Date().toISOString() });
  api.listInitiativeAssets.mockClear();
  api.listInitiativeAssets.mockRejectedValueOnce(new TypeError('Failed to fetch'));
  api.getGeneratedLabelBundle.mockRejectedValue(new TypeError('Failed to fetch'));
  renderPage();
  await userEvent.click(screen.getByPlaceholderText('Choose an initiative…'));
  await userEvent.click(await screen.findByText('NAP11'));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByText(/Offline — using labels downloaded/)).toBeTruthy();

  // Roster refetches successfully online; the bundle endpoint keeps failing, so its cached
  // (possibly stale) copy is still on screen — the banner must not disappear.
  window.dispatchEvent(new Event('online'));
  await waitFor(() => expect(api.listInitiativeAssets).toHaveBeenCalledTimes(2));
  expect(screen.getByText(/Offline — using labels downloaded/)).toBeTruthy();
});

it('offline cache modal lists bundles and downloads the checked types', async () => {
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('button', { name: /Offline cache/ }));
  expect(await screen.findByText('Offline labels')).toBeTruthy();
  await userEvent.click(screen.getByRole('button', { name: 'Download' }));
  await waitFor(() => expect(api.getGeneratedLabelBundle).toHaveBeenCalledWith('i1', 'front'));
  expect(await screen.findByText(/Cached 3 types/)).toBeTruthy();
});

it('a container label type lists the initiative\'s live containers and prints by container id', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  // archived containers never reach the list
  expect(await screen.findByText('Showing 2 of 2 containers')).toBeTruthy();
  expect(screen.getByText('Containers to print')).toBeTruthy();
  expect(api.listContainers).toHaveBeenCalledWith({ initiative_id: 'i1' });
  expect(screen.getByText('2 of 2 containers have a Container Label')).toBeTruthy();

  await userEvent.click(screen.getByLabelText('Select all filtered containers'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 2 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(2));
  // Container Label's default_copies (5, migration 0066) was seeded on the type switch.
  expect(printer.send.mock.calls.map((c) => c[0]).sort()).toEqual([
    '^XA^PW812^FDk1^FS^PQ5^XZ', '^XA^PW812^FDk2^FS^PQ5^XZ',
  ]);
});

it("the offline-cache chip counts only the containers the list shows", async () => {
  // The bundle carries a label for the archived container too; the list
  // drops that row, so the chip must not count it (found in live
  // verification: chip said 25 labels over a 24-row list).
  api.getGeneratedLabelBundle.mockImplementation(async (_i: string, t: string) => (
    t === 'container' ? bundleFor(['k1', 'k2', 'k3'], t) : bundleFor(['a1', 'a2', 'a3'], t)));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  await waitFor(() => expect(screen.getByText(/Cached for offline · 2 labels/)).toBeTruthy());
});

it('says so when the account cannot list containers', async () => {
  const denied = Object.assign(new Error('Forbidden'), { status: 403 });
  api.listContainers.mockRejectedValue(denied);
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  expect(await screen.findByText(/You do not have permission to list containers/)).toBeTruthy();
});

it('switching back to an asset type restores the asset list and its own selection', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  expect(screen.getByRole('button', { name: 'Print 3 labels' })).toBeTruthy();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  // container selection starts empty — the asset selection must not leak into it
  expect(screen.getByRole('button', { name: /^Print 0 labels$/ })).toBeTruthy();
  await userEvent.click(screen.getByRole('radio', { name: /Top Label/ }));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByRole('button', { name: 'Print 3 labels' })).toBeTruthy();
});

it("seeds copies from the label type's default_copies on a type change, but never overwrites an edit", async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  // Top Label carries no default_copies — the field keeps V2's default of 1.
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('1');
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));

  // Switching to Container Label seeds copies from its default_copies (5, migration 0066).
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('5');

  // The operator edits copies...
  fireEvent.change(screen.getByLabelText('Copies'), { target: { value: '9' } });
  fireEvent.blur(screen.getByLabelText('Copies'));
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(JSON.parse(localStorage.getItem('labels.print.settings') ?? '{}').copies).toBe(9);

  // ...and it survives a re-render triggered by something else (selecting containers) —
  // the seed must not reapply just because the component rendered again.
  await userEvent.click(screen.getByLabelText('Select all filtered containers'));
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('9');
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));

  // Container → asset: Top Label has no default_copies, so the seed must be
  // dropped and the operator's own 9 come back. Leaving the container seed in
  // place would multiply every asset label sent by 5.
  await userEvent.click(screen.getByRole('radio', { name: /Top Label/ }));
  await screen.findByText('Showing 3 of 3 assets');
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('9');
});

it('a seeded copies value is dropped, not kept, when the type has no default of its own', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();

  // The operator never touches Copies: it stays at V2's default of 1.
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('5');
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));

  await userEvent.click(screen.getByRole('radio', { name: /Top Label/ }));
  await screen.findByText('Showing 3 of 3 assets');
  await userEvent.click(screen.getAllByRole('button', { name: 'Print settings' })[0]);
  expect((screen.getByLabelText('Copies') as HTMLInputElement).value).toBe('1');
  await userEvent.click(screen.getByRole('button', { name: 'Done' }));

  // The seed was never persisted either, so a reload starts from 1 as well.
  expect(JSON.parse(localStorage.getItem('labels.print.settings') ?? '{}').copies ?? 1).toBe(1);
});

it('keeps the container selection when the type goes container \u2192 asset \u2192 container', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  await userEvent.click(screen.getByLabelText('Select all filtered containers'));
  expect(screen.getByRole('button', { name: 'Print 2 labels' })).toBeTruthy();

  // Away to an asset type and back: the reload of the container list must
  // not drop the picks the operator already made.
  await userEvent.click(screen.getByRole('radio', { name: /Top Label/ }));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.getByRole('button', { name: /^Print 0 labels$/ })).toBeTruthy();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  expect(await screen.findByRole('button', { name: 'Print 2 labels' })).toBeTruthy();
});

it('a container that disappeared from the reloaded list drops out of the selection', async () => {
  printer.connected = true;
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  await screen.findByText('Showing 2 of 2 containers');
  await userEvent.click(screen.getByLabelText('Select all filtered containers'));
  expect(screen.getByRole('button', { name: 'Print 2 labels' })).toBeTruthy();

  api.listContainers.mockResolvedValue([CONTAINERS[0]]);
  await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
  await screen.findByText('Showing 1 of 1 containers');
  expect(await screen.findByRole('button', { name: 'Print 1 label' })).toBeTruthy();
});

it('the container offline banner does not follow you back to an asset type', async () => {
  api.listContainers.mockRejectedValue(new TypeError('Failed to fetch'));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  expect(await screen.findByText(/container lists aren't cached/)).toBeTruthy();

  // Nothing about the ASSET list is offline: its roster and bundle both
  // loaded, so the banner must go when the page switches back to assets.
  await userEvent.click(screen.getByRole('radio', { name: /Top Label/ }));
  await screen.findByText('Showing 3 of 3 assets');
  expect(screen.queryByText(/container lists aren't cached/)).toBeNull();
});

it("says plainly that container lists aren't available offline, instead of reading as no containers", async () => {
  api.listContainers.mockRejectedValue(new TypeError('Failed to fetch'));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByRole('radio', { name: /Container Label/ }));
  expect(await screen.findByText(/Container lists aren't available offline/)).toBeTruthy();
  expect(screen.queryByText('No containers found on this initiative')).toBeNull();
  expect(screen.queryByText("Couldn't load the initiative's containers.")).toBeNull();
});

it("print page filters to the connected printer's DPI", async () => {
  const at = (id: string, dpi: string) => ({
    id: `g-${id}-${dpi}`, entity_type: 'asset' as const, entity_id: id, template_id: `t${dpi}`,
    template_name: `T · ${dpi}`, template_version: 1, language_key: 'zpl', size_key: '4x2',
    dpi_key: dpi, stale: false, generated_at: 'now', code: `^XA^FD${id}@${dpi}^FS^XZ`,
  });
  api.getGeneratedLabelBundle.mockResolvedValue({
    initiative_id: 'i1', label_type: 'top', fetched_at: 'now',
    labels: [at('a1', '203'), at('a1', '300'), at('a2', '300'), at('a3', '203'), at('a3', '600')],
  });

  // no printer: every DPI's labels, with a DPI column saying which
  renderPage();
  await pickInitiative();
  expect(screen.getByText('3 of 3 assets have a Top Label')).toBeTruthy();
  const head = document.querySelector('.list-head') as HTMLElement;
  expect(head.textContent).toContain('DPI');
  // the DPI column is the row's last cell
  const dpiCell = (name: string) => {
    const cells = (screen.getByText(name).closest('.dir-row') as HTMLElement)
      .querySelectorAll('.row-main > .cell');
    return cells[cells.length - 1].textContent;
  };
  expect([dpiCell('asset-1'), dpiCell('asset-2'), dpiCell('asset-3')]).toEqual(
    ['203 · 300', '300', '203 · 600']);
  cleanup();

  // a 300 DPI printer: only its labels, so the column goes
  printer.connected = true;
  printer.identify.mockResolvedValue({ dpi: 300 });
  renderPage();
  await pickInitiative();
  expect(await screen.findByText('2 of 3 assets have a Top Label · 1 missing')).toBeTruthy();
  expect(screen.getByText("Showing the labels generated for 300 DPI, this printer's resolution.")).toBeTruthy();
  // the printer's DPI becomes Generate Labels' default
  expect(localStorage.getItem('labels.generate.dpi')).toBe('300');
  expect((document.querySelector('.list-head') as HTMLElement).textContent).not.toContain('DPI');
  await userEvent.click(screen.getByLabelText('Select asset-1'));
  await userEvent.click(screen.getByLabelText('Select asset-2'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 2 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(2));
  // display order: Source rack, RU top-down — a2 (R1/42) before a1 (R1/40)
  expect(printer.send.mock.calls.map((c) => c[0])).toEqual([
    '^XA^FDa2@300^FS^XZ', '^XA^FDa1@300^FS^XZ']);

  expect(await screen.findByText('Successfully printed 2 label(s)')).toBeTruthy();

  // a3 has labels only at 203 and 600: it never prints on this printer
  printer.send.mockClear();
  await userEvent.click(screen.getByLabelText('Select asset-3'));
  await userEvent.click(screen.getByRole('button', { name: 'Print 3 labels' }));
  expect(await screen.findByText('1 selected asset(s) have no Top Label at 300 DPI — generate at 300 DPI.')).toBeTruthy();
  expect(printer.send).not.toHaveBeenCalled();
});

it("a printer whose DPI can't be read prints nothing until its DPI is chosen", async () => {
  const at = (id: string, dpi: string) => ({
    id: `g-${id}-${dpi}`, entity_type: 'asset' as const, entity_id: id, template_id: `t${dpi}`,
    template_name: `T · ${dpi}`, template_version: 1, language_key: 'zpl', size_key: '4x2',
    dpi_key: dpi, stale: false, generated_at: 'now', code: `^XA^FD${id}@${dpi}^FS^XZ`,
  });
  api.getGeneratedLabelBundle.mockResolvedValue({
    initiative_id: 'i1', label_type: 'top', fetched_at: 'now',
    labels: [at('a1', '203'), at('a1', '300'), at('a2', '300'), at('a3', '203')],
  });
  localStorage.setItem('labels.generate.dpi', '600');
  printer.connected = true;
  printer.identify.mockResolvedValue(null);
  renderPage();
  await pickInitiative();
  const choice = await screen.findByRole('radiogroup', { name: 'Printer DPI' });
  expect(screen.getByText("Couldn't read this printer's resolution. Choose its DPI to print its labels.")).toBeTruthy();
  expect(localStorage.getItem('labels.generate.dpi')).toBe('600');     // nothing learned yet
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  const print = screen.getByRole('button', { name: 'Print 3 labels' }) as HTMLButtonElement;
  expect(print.disabled).toBe(true);
  expect(screen.getByText("Choose the printer's DPI (Step 3) to print.")).toBeTruthy();

  await userEvent.click(within(choice).getByRole('radio', { name: '300 DPI' }));
  expect(await screen.findByText('2 of 3 assets have a Top Label · 1 missing')).toBeTruthy();
  expect(localStorage.getItem('labels.generate.dpi')).toBe('300');
  await userEvent.click(screen.getByLabelText('Select asset-3'));     // a3 has no 300 label
  await userEvent.click(screen.getByRole('button', { name: 'Print 2 labels' }));
  await waitFor(() => expect(printer.send).toHaveBeenCalledTimes(2));
  expect(printer.send.mock.calls.map((c) => c[0])).toEqual([
    '^XA^FDa2@300^FS^XZ', '^XA^FDa1@300^FS^XZ']);
});

it("printing waits while the printer's resolution is being read", async () => {
  printer.connected = true;
  printer.identify.mockImplementation(() => new Promise(() => undefined));
  renderPage();
  await pickInitiative();
  await userEvent.click(screen.getByLabelText('Select all filtered assets'));
  expect((screen.getByRole('button', { name: 'Print 3 labels' }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getAllByText("Reading the printer's resolution…").length).toBe(2);   // Step 3 + Step 5
  expect(printer.send).not.toHaveBeenCalled();
});

it('never offers the ID Badge type: badges print from the label builder', async () => {
  api.listLabelVocab.mockResolvedValue([
    { kind: 'type', key: 'id_badge', label: 'ID Badge', description: '', meta: {}, sort_order: 0, is_active: true, usage_count: null },
    ...vocab,
  ]);
  renderPage();
  await pickInitiative();
  // the first type offered is Top, not the badge sorted ahead of it
  expect(await screen.findByText('3 of 3 assets have a Top Label')).toBeTruthy();
  expect(screen.queryByRole('radio', { name: /ID Badge/ })).toBeNull();
  expect(api.getGeneratedLabelBundle.mock.calls.map((c) => c[1])).not.toContain('id_badge');
});
