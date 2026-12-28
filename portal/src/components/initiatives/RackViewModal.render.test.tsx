// @vitest-environment jsdom
/**
 * Smoke-mounts the actual RackViewModal (not just its pure helpers) so a
 * runtime SVG-rendering bug — bad JSX nesting, a NaN geometry value, a
 * missing key — fails a test instead of only showing up visually. Covers
 * the redesign's render branches (populated elevation, empty elevation,
 * decimal-RU / overlapping-lane blocks), the front/rear SPLIT-ELEVATIONS
 * follow-up (two independent frames, REAR omitted entirely when nothing is
 * rear-mounted, per-elevation lane collisions), the per-cluster width fix,
 * the light-theme hover tooltip, round 3 (cage-nut holes removed,
 * cross-side ghost blocks, tooltip Position-row suppression), and round 4
 * (U numbers mirrored onto both rails with no every-5 emphasis, legend
 * chips moved from the modal header to its footer).
 */
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const rackPdf = vi.hoisted(() => ({ exportRackPdf: vi.fn() }));
vi.mock('../../lib/rackPdf', () => rackPdf);

import RackViewModal, { FACEPLATE_USABLE_WIDTH } from './RackViewModal';
import type { InitiativeAssetRow, InitiativeAssetSummary } from '../../lib/api';

afterEach(cleanup);

function makeAsset(overrides: Partial<InitiativeAssetSummary> = {}): InitiativeAssetSummary {
  return {
    id: 'asset-1', legacy_id: null, serial_number: 'SN-1', name: 'w1-hs4-m0407',
    rfid_tag: null, pod_number: null, model_make: null, model_name: null, ru_size: 1,
    model_form_factor: null, location_detail: null, client_name: null,
    model_category: null, model_category_label: null, model_category_color: null,
    status: 'active', status_label: 'Active', status_color: '#000',
    ...overrides,
  };
}

function makeRow(overrides: Partial<InitiativeAssetRow> = {}): InitiativeAssetRow {
  return {
    id: 'row-1', asset_id: 'asset-1',
    priority_wave: null, disposition: null, owner: null,
    source_pod: null, destination_pod: null,
    source_rack: 'R1', source_ru: 10, source_verified: true, source_position: 'rear',
    destination_rack: null, destination_ru: null,
    destination_verified: null, destination_position: null,
    cable_info: null, vendor_involved: null,
    status: 'active', status_label: 'Active', status_color: '#000',
    created_at: '2026-01-01', updated_at: '2026-01-01',
    ft_updated_at: null, ft_location_changed: false, ft_changes: null, ft_flagged: false,
    asset: makeAsset(),
    ...overrides,
  };
}

describe('RackViewModal (render smoke)', () => {
  it('renders a populated REAR elevation with a verified faceplate and its label', () => {
    render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={[makeRow()]} onClose={() => {}} />,
    );
    expect(screen.getByText('Rack R1 — Source')).toBeTruthy();
    expect(screen.getByText('w1-hs4-m0407 (rear)')).toBeTruthy();
    expect(screen.getByRole('img', { name: /Rack R1 — Source — rear elevation/i })).toBeTruthy();
  });

  it('draws the nodes in a second NODES elevation, not on the chassis faceplate', () => {
    // A tall (8U) chassis so each node's book-spine slab has enough height
    // budget to hold the full node name without truncating it.
    const rows = [
      makeRow({ id: 'ch', source_ru: 33, source_position: null,
                asset: makeAsset({ id: 'a-ch', name: 'nvlarch03-i', ru_size: 8 }) }),
      makeRow({ id: 'n1', source_ru: 33.1, source_position: null,
                asset: makeAsset({ id: 'a-n1', name: 'nvlarch03-mgmt032', ru_size: null }) }),
      makeRow({ id: 'n2', source_ru: 33.2, source_position: null,
                asset: makeAsset({ id: 'a-n2', name: 'nvlarch03-mgmt030', ru_size: null }) }),
    ];
    render(<RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />);
    const devices = screen.getByRole('img', { name: 'Rack R1 — Source — front elevation' });
    const nodes = screen.getByRole('img', { name: 'Rack R1 — Source — front nodes elevation' });
    expect(screen.getByText('FRONT · NODES')).toBeTruthy();
    // the devices frame draws the chassis and nothing of its nodes
    expect(within(devices).getByText('nvlarch03-i')).toBeTruthy();
    expect(within(devices).queryByText('nvlarch03-mgmt032')).toBeNull();
    // the nodes frame draws each node as its own faceplate, spine label
    // rotated to read like a book on the shelf
    const n1Text = within(nodes).getByText('nvlarch03-mgmt032');
    const n2Text = within(nodes).getByText('nvlarch03-mgmt030');
    expect(n1Text).toBeTruthy();
    expect(n2Text).toBeTruthy();
    expect(n1Text.getAttribute('transform')).toMatch(/^rotate\(-90/);
    expect(n2Text.getAttribute('transform')).toMatch(/^rotate\(-90/);
    expect(within(nodes).queryByText('nvlarch03-i')).toBeNull();
    // the slot pills are gone for good
    expect(screen.queryByRole('img', { name: /^Slot / })).toBeNull();
    // device list: chassis, then its nodes indented with dotted RUs
    const list = document.querySelector('.rack-device-list') as HTMLElement;
    const names = [...list.querySelectorAll('.rack-list-name')].map((el) => el.textContent);
    expect(names).toEqual(['nvlarch03-i', 'nvlarch03-mgmt032', 'nvlarch03-mgmt030']);
    expect(list.querySelectorAll('.rack-list-child').length).toBe(2);
    expect(within(list).getByText('33.1')).toBeTruthy();
    // nodes live in blocks[].children, so nothing here is "unplaced"
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('renders one elevation only when no device on the side houses nodes', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'a', source_ru: 5, source_position: null }),
      makeRow({ id: 'b', source_ru: 40, source_position: null,
                asset: makeAsset({ id: 'a2', serial_number: 'SN-9', name: 'top-dev' }) }),
    ]} />);
    expect(screen.getAllByRole('img', { name: /elevation/i })).toHaveLength(1);
    expect(screen.queryByText('FRONT · NODES')).toBeNull();
  });

  it('draws a node with no chassis as a dashed orphan block and names it in the list', () => {
    const rows = [makeRow({ id: 'o', source_ru: 3.5, source_position: null,
                            asset: makeAsset({ id: 'a-o', name: 'san-01', ru_size: 1 }) })];
    render(<RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />);
    expect(document.querySelector('.rack-faceplate-orphan')).toBeTruthy();
    // both the SVG faceplate label and the device-list row carry the "! "
    // prefix for an orphan; check each surface on its own so a regression
    // in either one is caught (an *AllBy* count alone can't tell them apart).
    const svg = document.querySelector('svg.rack-svg') as HTMLElement;
    expect(within(svg).getByText('! san-01')).toBeTruthy();
    const list = document.querySelector('.rack-device-list') as HTMLElement;
    expect(within(list).getByText('! san-01')).toBeTruthy();
    expect(list.querySelector('.rack-list-orphan')).toBeTruthy();
    expect(within(list).getByText('3.5')).toBeTruthy();
  });

  it('hovering a node cell shows the node with its parent and dotted RU', () => {
    const rows = [
      makeRow({ id: 'ch', source_ru: 33, source_position: null,
                asset: makeAsset({ id: 'a-ch', name: 'chassis-a', ru_size: 4 }) }),
      makeRow({ id: 'n1', source_ru: 33.1, source_position: null,
                asset: makeAsset({ id: 'a-n1', name: 'node-a1', serial_number: 'SN-N1', ru_size: null }) }),
    ];
    render(<RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />);
    const nodes = screen.getByRole('img', { name: /front nodes elevation/i });
    fireEvent.mouseEnter(within(nodes).getByText('node-a1').closest('g')!);
    const tip = document.querySelector('.rack-tooltip') as HTMLElement;
    expect(within(tip).getByText('node-a1')).toBeTruthy();
    expect(within(tip).getByText('SN-N1')).toBeTruthy();
    expect(within(tip).getByText('33.1')).toBeTruthy();
    expect(within(tip).getByText('Inside')).toBeTruthy();
    expect(within(tip).getByText('chassis-a')).toBeTruthy();
  });

  it('omits the REAR elevation entirely when nothing is rear-mounted, centering FRONT alone', () => {
    render(
      <RackViewModal moveName="M1"
        rackName="R1" side="source"
        rows={[makeRow({ source_position: 'front' })]} onClose={() => {}}
      />,
    );
    expect(screen.getByRole('img', { name: /Rack R1 — Source — front elevation/i })).toBeTruthy();
    expect(screen.queryByRole('img', { name: /rear elevation/i })).toBeNull();
    expect(screen.queryByText('REAR')).toBeNull();
    expect(screen.getByText('FRONT')).toBeTruthy();
  });

  it('renders the FRONT elevation\'s own empty-state message when the rack/side has no assets at all', () => {
    render(
      <RackViewModal moveName="M1" rackName="R1" side="destination" rows={[makeRow()]} onClose={() => {}} />,
    );
    // makeRow's default row only has a SOURCE placement, so the destination
    // side has nothing -> FRONT renders empty, REAR is omitted (0 blocks).
    expect(screen.getByText('No assets recorded at this rack')).toBeTruthy();
    expect(screen.queryByText('REAR')).toBeNull();
  });

  it('renders overlapping whole-RU blocks in the same elevation (collision lanes) without crashing', () => {
    // Both at whole RU 10 (not a decimal .1/.2 slot, which Task 6 reserves
    // for a node housed in a chassis) so they're two independent real
    // blocks that overlap in RU range, exercising assignLanes/laneGeometry.
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-a', source_ru: 10, // both "rear" -> same elevation -> must share lanes
        asset: makeAsset({ id: 'asset-a', name: 'server-a', ru_size: 2 }),
      }),
      makeRow({
        id: 'row-b', source_ru: 10, source_verified: false,
        asset: makeAsset({ id: 'asset-b', name: null, serial_number: 'SN-B', ru_size: 2 }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    // Squeezed to a 2-lane width here, so the label truncates (exact
    // truncation math is covered by the dedicated `rackLabel` unit tests
    // above) — a prefix match is enough to confirm both blocks rendered.
    // Scoped to the SVG faceplate labels since the device list (Task 5)
    // now also renders each device's full (untruncated) name.
    const labels = [...container.querySelectorAll('.rack-block-label')]
      .map((n) => n.textContent);
    expect(labels.some((t) => /^server-a/.test(t ?? ''))).toBe(true);
    expect(labels.some((t) => /^SN-B/.test(t ?? ''))).toBe(true);
  });

  it('splits front/rear devices at the same RU into two independent elevations, each showing a ghost of the other', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-front', source_ru: 20, source_position: 'front',
        asset: makeAsset({ id: 'asset-front', name: 'front-box', ru_size: 1 }),
      }),
      makeRow({
        id: 'row-rear', source_ru: 20, source_position: 'rear',
        asset: makeAsset({ id: 'asset-rear', name: 'rear-box', ru_size: 1 }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );

    const headings = [...container.querySelectorAll('.rack-elevation-heading')]
      .map((n) => n.textContent);
    expect(headings).toEqual(['FRONT', 'REAR']);
    expect(container.querySelectorAll('.rack-elevation')).toHaveLength(2);
    expect(container.querySelectorAll('svg.rack-svg')).toHaveLength(2);

    // Both real devices AND both ghosts (front-box's ghost on REAR,
    // rear-box's ghost on FRONT) now share the same RU within their own
    // elevation, so each must lane-split against the other -> no longer
    // full width, per the round-3 "ghosts participate in lane collision
    // like real blocks" requirement.
    const realFaceplates = Array.from(container.querySelectorAll('.rack-faceplate'));
    const ghostFaceplates = Array.from(container.querySelectorAll('.rack-faceplate-ghost'));
    expect(realFaceplates).toHaveLength(2);
    expect(ghostFaceplates).toHaveLength(2);
    const squeezedWidth = Math.max(40, (FACEPLATE_USABLE_WIDTH - 14) / 2);
    for (const el of [...realFaceplates, ...ghostFaceplates]) {
      expect(Number(el.getAttribute('width'))).toBe(squeezedWidth);
    }
  });

  it('gives a lone real block the full width again once it has no opposite-side ghost to lane-split against', () => {
    // Same setup as above but at DIFFERENT RUs, so nothing collides: each
    // elevation's real block and its opposite-side ghost sit apart and
    // both get the full elevation width.
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-front', source_ru: 20, source_position: 'front',
        asset: makeAsset({ id: 'asset-front', name: 'front-box', ru_size: 1 }),
      }),
      makeRow({
        id: 'row-rear', source_ru: 40, source_position: 'rear',
        asset: makeAsset({ id: 'asset-rear', name: 'rear-box', ru_size: 1 }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    const realFaceplates = Array.from(container.querySelectorAll('.rack-faceplate'));
    const ghostFaceplates = Array.from(container.querySelectorAll('.rack-faceplate-ghost'));
    expect(realFaceplates).toHaveLength(2);
    expect(ghostFaceplates).toHaveLength(2);
    for (const el of [...realFaceplates, ...ghostFaceplates]) {
      expect(Number(el.getAttribute('width'))).toBe(FACEPLATE_USABLE_WIDTH);
    }
  });

  it('does not let an unrelated collision squeeze an unrelated lone faceplate in the same elevation (visual-review regression)', () => {
    // Mirrors the exact bug reported from a rendered screenshot: a single
    // isolated device (san-arr-04-like, ru 40) shared its elevation with a
    // real collision elsewhere (two devices at ru 20) and was wrongly
    // squeezed to the two-lane width even though nothing overlapped it.
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-lone', source_ru: 40, source_position: 'front',
        asset: makeAsset({ id: 'asset-lone', name: 'san-arr-04', ru_size: 4 }),
      }),
      makeRow({
        id: 'row-c1', source_ru: 20, source_position: 'front',
        asset: makeAsset({ id: 'asset-c1', name: 'net-sw-01', ru_size: 1 }),
      }),
      makeRow({
        id: 'row-c2', source_ru: 20, source_position: 'front',
        asset: makeAsset({ id: 'asset-c2', name: 'net-sw-02', ru_size: 1 }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    const faceplates = Array.from(container.querySelectorAll('.rack-faceplate'));
    expect(faceplates).toHaveLength(3);
    const widths = faceplates.map((el) => Number(el.getAttribute('width')));
    // The lone block must get the full elevation width...
    expect(widths).toContain(FACEPLATE_USABLE_WIDTH);
    // ...while the two that actually collide are still squeezed narrower.
    const squeezed = widths.filter((w) => w < FACEPLATE_USABLE_WIDTH);
    expect(squeezed).toHaveLength(2);
  });

  it('renders posts as clean outlined rails with no cage-nut hole pattern (round 3)', () => {
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={[makeRow()]} onClose={() => {}} />,
    );
    expect(container.querySelectorAll('.rack-rail-hole')).toHaveLength(0);
    // makeRow's default row renders both elevations (FRONT always, REAR
    // because it's rear-mounted) -> 2 elevations x 2 posts each.
    expect(container.querySelectorAll('.rack-post')).toHaveLength(4);
    // U numbers are the only thing left "inside" the rails, mirrored onto
    // both rails (round 4) -> 52 x 2 rails x 2 elevations (52U default).
    expect(container.querySelectorAll('.rack-u-label').length).toBe(52 * 2 * 2);
    // ...and every one of them is the uniform, unemphasized style now.
    expect(container.querySelectorAll('.rack-u-label-major')).toHaveLength(0);
  });

  it('shows an HTML hover tooltip with name/serial/make-model/RU/position on mouseEnter, hides it on mouseLeave', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-1', source_ru: 12, source_position: 'rear', source_verified: true,
        asset: makeAsset({
          id: 'asset-1', name: 'db-primary-01', serial_number: 'SN-XYZ-99',
          model_make: 'Dell', model_name: 'R640', ru_size: 2,
        }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );

    // No tooltip until hovered.
    expect(container.querySelector('.rack-tooltip')).toBeNull();

    const faceplateGroup = container.querySelector('.rack-faceplate')!.parentElement!;
    fireEvent.mouseEnter(faceplateGroup);

    const tooltip = container.querySelector('.rack-tooltip');
    expect(tooltip).toBeTruthy();
    expect(tooltip!.textContent).toContain('db-primary-01');
    expect(tooltip!.textContent).toContain('SN-XYZ-99');
    expect(tooltip!.textContent).toContain('Dell R640');
    expect(tooltip!.textContent).toContain('12'); // RU
    expect(tooltip!.textContent).toContain('rear'); // position note

    fireEvent.mouseLeave(faceplateGroup);
    expect(container.querySelector('.rack-tooltip')).toBeNull();
  });

  it('omits the tooltip Position row when the position note is blank or "front"', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-1', source_ru: 12, source_position: 'front',
        asset: makeAsset({ id: 'asset-1', name: 'db-primary-01', serial_number: 'SN-XYZ-99' }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    const faceplateGroup = container.querySelector('.rack-faceplate')!.parentElement!;
    fireEvent.mouseEnter(faceplateGroup);
    const tooltip = container.querySelector('.rack-tooltip')!;
    expect(tooltip.textContent).toContain('Serial');
    expect(tooltip.textContent).not.toContain('Position');
  });

  it('shows a blank, unlabeled ghost box on FRONT for a rear-mounted device, hoverable with the same detail plus its "rear" position', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-1', source_ru: 30, source_position: 'rear', source_verified: true,
        asset: makeAsset({
          id: 'asset-1', name: 'kvm-rear-01', serial_number: 'SN-KVM-1',
          model_make: 'Raritan', model_name: 'DKX3',
        }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    // FRONT always renders; with a rear-mounted asset, it shows that
    // asset's ghost (blank box, no visible label) rather than staying empty.
    const frontElevation = screen.getByText('FRONT').closest('.rack-elevation')!;
    expect(frontElevation.querySelector('.rack-empty-label')).toBeNull();
    const ghost = frontElevation.querySelector('.rack-faceplate-ghost');
    expect(ghost).toBeTruthy();
    expect(frontElevation.querySelector('.rack-block-label')).toBeNull();

    fireEvent.mouseEnter(ghost!.parentElement!);
    const tooltip = container.querySelector('.rack-tooltip')!;
    expect(tooltip.textContent).toContain('kvm-rear-01');
    expect(tooltip.textContent).toContain('SN-KVM-1');
    expect(tooltip.textContent).toContain('Raritan DKX3');
    expect(tooltip.textContent).toContain('30');
    expect(tooltip.textContent).toContain('rear');
  });

  it('mirrors U numbers onto both rails with no every-5 emphasis (round 4)', () => {
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={[makeRow({ source_position: 'front' })]} onClose={() => {}} />,
    );
    // Only FRONT renders here (no rear-mounted asset) -> one elevation.
    const labels = Array.from(container.querySelectorAll('.rack-u-label'));
    expect(labels).toHaveLength(52 * 2); // every RU, both rails
    const xs = new Set(labels.map((l) => l.getAttribute('x')));
    expect(xs.size).toBe(2); // exactly one left-rail x and one right-rail x
    // No number is styled differently from any other (dropped entirely,
    // not just unused elsewhere) — same class, same size/weight/color.
    expect(container.querySelectorAll('.rack-u-label-major')).toHaveLength(0);
    const u54 = labels.find((l) => l.textContent === '52')!;
    const u50 = labels.find((l) => l.textContent === '50')!; // used to be "major"
    expect(u54.getAttribute('class')).toBe(u50.getAttribute('class'));
  });

  it('moves the Verified/Planned legend from the modal header to the footer', () => {
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={[makeRow()]} onClose={() => {}} />,
    );
    const head = container.querySelector('.modal-head')!;
    const foot = container.querySelector('.modal-foot')!;
    expect(foot).toBeTruthy();
    expect(head.querySelector('.rack-legend')).toBeNull();
    expect(foot.querySelector('.rack-legend')).toBeTruthy();
    expect(foot.textContent).toContain('Verified');
    expect(foot.textContent).toContain('Planned');
  });

  it('fills faceplates with the category color and contrast label', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ source_position: null, asset: makeAsset({
        model_category: 'server', model_category_label: 'Server',
        model_category_color: '#1668a7' }) }),
    ]} />);
    const plate = document.querySelector('rect.rack-faceplate')!;
    expect(plate.getAttribute('fill')).toBe('#1668a7');
    const label = document.querySelector('text.rack-block-label')!;
    expect(label.getAttribute('fill')).toBe('#ffffff'); // dark blue → white text
  });

  it('uses neutral fill + dark text when uncategorized', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}}
           rows={[makeRow({ source_position: null })]} />);
    const plate = document.querySelector('rect.rack-faceplate')!;
    expect(plate.getAttribute('fill')).toBe('#eef0f3');
    expect(document.querySelector('text.rack-block-label')!.getAttribute('fill'))
      .toBe('#111827');
  });

  it('borders: verified solid green, planned dashed dark; no vents or LED', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'v', source_ru: 10, source_verified: true, source_position: null }),
      makeRow({ id: 'p', source_ru: 20, source_verified: false, source_position: null,
                asset: makeAsset({ id: 'a2', serial_number: 'SN-2', name: 'dev-2' }) }),
    ]} />);
    const plates = [...document.querySelectorAll('rect.rack-faceplate')];
    const verified = plates.find((p) => p.getAttribute('stroke') === '#15803d')!;
    expect(verified.getAttribute('stroke-width')).toBe('2');
    expect(verified.hasAttribute('stroke-dasharray')).toBe(false);
    const planned = plates.find((p) => p.getAttribute('stroke') === '#111827')!;
    expect(planned.getAttribute('stroke-dasharray')).toBe('4 3');
    expect(document.querySelector('.rack-faceplate-vent')).toBeNull();
    expect(document.querySelector('.rack-led-verified')).toBeNull();
    expect(document.querySelector('.rack-led-unverified')).toBeNull();
  });

  it('tooltip shows a Category row when the model has one', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-1', source_ru: 12, source_position: 'front',
        asset: makeAsset({
          id: 'asset-1', name: 'db-primary-01', serial_number: 'SN-XYZ-99',
          model_category: 'server', model_category_label: 'Server',
          model_category_color: '#1668a7',
        }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    const faceplateGroup = container.querySelector('.rack-faceplate')!.parentElement!;
    fireEvent.mouseEnter(faceplateGroup);
    const tooltip = within(container.querySelector('.rack-tooltip')!);
    expect(tooltip.getByText('Category')).toBeTruthy();
    expect(tooltip.getByText('Server')).toBeTruthy();
  });

  it('omits the tooltip Category row for an uncategorized asset', () => {
    const rows: InitiativeAssetRow[] = [
      makeRow({
        id: 'row-1', source_ru: 12, source_position: 'front',
        asset: makeAsset({ id: 'asset-1', name: 'db-primary-01', serial_number: 'SN-XYZ-99' }),
      }),
    ];
    const { container } = render(
      <RackViewModal moveName="M1" rackName="R1" side="source" rows={rows} onClose={() => {}} />,
    );
    const faceplateGroup = container.querySelector('.rack-faceplate')!.parentElement!;
    fireEvent.mouseEnter(faceplateGroup);
    expect(screen.queryByText('Category')).toBeNull();
  });

  it('lists devices top-down beside the elevations', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'low', source_ru: 5, source_position: null }),
      makeRow({ id: 'high', source_ru: 40, source_position: null,
                asset: makeAsset({ id: 'a2', serial_number: 'SN-9', name: 'top-dev',
                  model_make: 'Dell', model_name: 'R740', ru_size: 2 }) }),
    ]} />);
    const cells = [...document.querySelectorAll('.rack-list-name')].map((n) => n.textContent);
    expect(cells).toEqual(['top-dev', 'w1-hs4-m0407']);
    expect(document.querySelector('.rack-list-ru')!.textContent).toBe('40..41');
    expect(screen.getByText('Dell R740')).toBeTruthy();
    // no rear devices → no group subheads
    expect(document.querySelector('.rack-list-group')).toBeNull();
  });

  it('groups the list under FRONT/REAR when a rear elevation renders', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'f', source_ru: 5, source_position: null }),
      makeRow({ id: 'r', source_ru: 40, source_position: 'rear',
                asset: makeAsset({ id: 'a2', serial_number: 'SN-9', name: 'rear-dev' }) }),
    ]} />);
    const heads = [...document.querySelectorAll('.rack-list-group')].map((n) => n.textContent);
    expect(heads).toEqual(['FRONT', 'REAR']);
  });

  it('legend shows categories present plus the border key', () => {
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ source_position: null, asset: makeAsset({
        model_category: 'server', model_category_label: 'Server',
        model_category_color: '#1668a7' }) }),
    ]} />);
    expect(screen.getByText('Server')).toBeTruthy();
    expect(screen.getByText('Verified')).toBeTruthy();
    expect(screen.getByText('Planned')).toBeTruthy();
    expect(screen.queryByText('Uncategorized')).toBeNull();
  });

  it('Print layout opens a window and writes the sheet', () => {
    const write = vi.fn();
    const win = { document: { write, close: vi.fn() } };
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(win as unknown as Window);
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}}
           rows={[makeRow({ source_position: null })]} />);
    fireEvent.click(screen.getByText('Print layout'));
    expect(openSpy).toHaveBeenCalledWith('', '_blank');
    expect(write.mock.calls[0][0]).toContain('Rack R1 — Source');
    expect(write.mock.calls[0][0]).toContain('<svg');
    openSpy.mockRestore();
  });
});

describe('Export PDF', () => {
  const rows = [
    makeRow({ id: 'f', source_ru: 5, source_position: null }),
    makeRow({ id: 'r', source_ru: 40, source_position: 'rear',
              asset: makeAsset({ id: 'a2', serial_number: 'SN-9', name: 'rear-dev' }) }),
  ];

  it('sits beside Print layout and hands the exporter the move, rack, side and on-screen frames', async () => {
    rackPdf.exportRackPdf.mockResolvedValue(undefined);
    render(<RackViewModal moveName="NAP11 Migration" rackName="R1" side="source"
                          onClose={() => {}} rows={rows} />);
    const button = screen.getByRole('button', { name: 'Export PDF' });
    expect(button.className).toBe('mini-btn');
    expect(button.parentElement).toBe(screen.getByRole('button', { name: 'Print layout' }).parentElement);
    fireEvent.click(button);
    expect(rackPdf.exportRackPdf).toHaveBeenCalledTimes(1);
    const input = rackPdf.exportRackPdf.mock.calls[0][0];
    expect(input).toMatchObject({
      moveName: 'NAP11 Migration', rackName: 'R1', sideLabel: 'Source', grouped: true,
    });
    expect(input.frames.map((f: { heading: string }) => f.heading)).toEqual(['FRONT', 'REAR']);
    for (const f of input.frames) expect(f.svg.tagName.toLowerCase()).toBe('svg');
    expect(input.listRows.map((r: { name: string }) => r.name)).toEqual(['w1-hs4-m0407', 'rear-dev']);
    expect(await screen.findByRole('button', { name: 'Export PDF' })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('reads Exporting… and is disabled while the export runs', async () => {
    let finish: () => void = () => {};
    rackPdf.exportRackPdf.mockReturnValue(new Promise<void>((resolve) => { finish = resolve; }));
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={rows} />);
    fireEvent.click(screen.getByRole('button', { name: 'Export PDF' }));
    const busy = screen.getByRole('button', { name: 'Exporting…' });
    expect((busy as HTMLButtonElement).disabled).toBe(true);
    await act(async () => { finish(); });
    expect((screen.getByRole('button', { name: 'Export PDF' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('shows a one-line alert when the export fails', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    rackPdf.exportRackPdf.mockRejectedValue(new Error('boom'));
    render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={rows} />);
    fireEvent.click(screen.getByRole('button', { name: 'Export PDF' }));
    expect((await screen.findByRole('alert')).textContent)
      .toBe("Couldn't make the PDF. Use Print layout instead.");
    expect(screen.getByRole('button', { name: 'Export PDF' })).toBeTruthy();
    errorSpy.mockRestore();
  });
});

describe('rack height is dynamic', () => {
  it('renders 52U by default and grows to the highest device plus headroom, rounded to even', () => {
    const { container } = render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'top', source_ru: 57, source_position: null,
                asset: makeAsset({ id: 'a-top', serial_number: 'SN-T', name: 'tall', ru_size: 2 }) }),
    ]} />);
    // top RU = 57 + 2 - 1 = 58 -> +1 = 59 -> rounded up to 60
    const labels = [...container.querySelectorAll('.rack-u-label')];
    expect(labels).toHaveLength(60 * 2);
    expect(labels.some((l) => l.textContent === '60')).toBe(true);
    expect(container.querySelector('svg.rack-svg')!.getAttribute('viewBox')).toBe(`0 0 190 ${60 * 16 + 20}`);
  });

  it('never renders a device at RU 0 — it is not a mounting position', () => {
    const { container } = render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
      makeRow({ id: 'zero', source_ru: 0, source_position: null }),
      makeRow({ id: 'one', source_ru: 1, source_position: null,
                asset: makeAsset({ id: 'a1', serial_number: 'SN-1', name: 'bottom-dev' }) }),
    ]} />);
    expect(container.querySelectorAll('rect.rack-faceplate')).toHaveLength(1);
    // the name appears in the SVG label AND the device list — both fine
    expect(screen.getAllByText('bottom-dev').length).toBeGreaterThan(0);
  });
});

it('names the assets that are assigned to the rack but unplaced (RU 0)', () => {
  render(<RackViewModal moveName="M1" rackName="R1" side="source" onClose={() => {}} rows={[
    makeRow({ id: 'z1', source_ru: 0, source_position: null }),
    makeRow({ id: 'z2', source_ru: 0, source_position: null, asset: makeAsset({ id: 'a2', serial_number: 'SN-2', name: 'dev-2' }) }),
    makeRow({ id: 'ok', source_ru: 5, source_position: null, asset: makeAsset({ id: 'a3', serial_number: 'SN-3', name: 'dev-3' }) }),
  ]} />);
  expect(screen.getByRole('status').textContent).toContain('2 assets are assigned to this rack without a RU position (RU 0) and are not drawn.');
});
