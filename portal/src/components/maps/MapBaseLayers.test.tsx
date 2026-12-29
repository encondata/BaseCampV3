// @vitest-environment jsdom
/**
 * MapBaseLayers against the real Leaflet: which tiles each view loads,
 * that one choice covers every map and is remembered, and that using the
 * switch never moves the map under it.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';

import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import type L from 'leaflet';
import { MapContainer } from 'react-leaflet';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

beforeEach(() => {
  localStorage.clear();
  vi.resetModules(); // each test starts as a fresh page load would
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function renderMaps(count = 1) {
  const { default: MapBaseLayers } = await import('./MapBaseLayers');
  const maps: L.Map[] = [];
  render(
    <>
      {Array.from({ length: count }, (_, i) => (
        <MapContainer key={i} center={[32.8, -96.8]} zoom={12} zoomAnimation={false}
                      fadeAnimation={false} ref={(m) => { if (m) maps[i] = m; }}>
          <MapBaseLayers />
        </MapContainer>
      ))}
    </>);
  return maps;
}

/** The services a map is showing, bottom to top. */
function layers(map: L.Map): string[] {
  const urls: { z: number; name: string }[] = [];
  map.eachLayer((l) => {
    const { _url: url, options } = l as unknown as { _url?: string; options: { zIndex: number } };
    if (url) urls.push({ z: options.zIndex, name: url.match(/services\/(?:Reference\/)?(\w+)\//)![1] });
  });
  return urls.sort((a, b) => a.z - b.z).map((u) => u.name);
}

const button = (name: string, i = 0) => screen.getAllByRole('button', { name })[i];
const pressed = (name: string, i = 0) => button(name, i).getAttribute('aria-pressed');

const STREET = ['World_Street_Map'];
const SATELLITE = ['World_Imagery', 'World_Transportation', 'World_Boundaries_and_Places'];

describe('MapBaseLayers', () => {
  it('starts on the street map', async () => {
    const [map] = await renderMaps();
    expect(layers(map)).toEqual(STREET);
    expect(pressed('Map')).toBe('true');
    expect(pressed('Satellite')).toBe('false');
  });

  it('Satellite shows the imagery with roads and place names over it; Map goes back', async () => {
    const [map] = await renderMaps();
    fireEvent.click(button('Satellite'));
    expect(layers(map)).toEqual(SATELLITE);
    expect(pressed('Satellite')).toBe('true');
    expect(map.attributionControl.getContainer()!.textContent).toContain('Vantor');
    fireEvent.click(button('Map'));
    expect(layers(map)).toEqual(STREET);
    expect(map.attributionControl.getContainer()!.textContent).not.toContain('Vantor');
  });

  it('draws the roads faintly, so they bury neither the imagery nor a trail', async () => {
    const [map] = await renderMaps();
    fireEvent.click(button('Satellite'));
    const roads = map.getPane('tilePane')!.querySelectorAll<HTMLElement>('.map-satellite')[1];
    expect(Number(roads.style.opacity)).toBeGreaterThan(0);
    expect(Number(roads.style.opacity)).toBeLessThanOrEqual(0.5);
  });

  it('one choice covers every map on the page', async () => {
    const maps = await renderMaps(2);
    fireEvent.click(button('Satellite', 1));
    expect(maps.map(layers)).toEqual([SATELLITE, SATELLITE]);
    expect(pressed('Satellite', 0)).toBe('true');
  });

  it('is remembered for the next visit', async () => {
    await renderMaps();
    fireEvent.click(button('Satellite'));
    cleanup();
    vi.resetModules();
    const [map] = await renderMaps();
    expect(layers(map)).toEqual(SATELLITE);
  });

  it('still switches when the browser will not store anything', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    const [map] = await renderMaps();
    fireEvent.click(button('Satellite'));
    expect(layers(map)).toEqual(SATELLITE);
  });

  it('clicking the switch is not a click on the map', async () => {
    const [map] = await renderMaps();
    const onMap = vi.fn();
    map.on('click dblclick mousedown', onMap);
    act(() => {
      fireEvent.mouseDown(button('Satellite'));
      fireEvent.click(button('Satellite'));
      fireEvent.doubleClick(button('Satellite'));
    });
    expect(onMap).not.toHaveBeenCalled();
    expect(map.getZoom()).toBe(12);
  });
});

/**
 * Guardrail: every map people can move around offers both views. Only the
 * fixed previews (scrollWheelZoom={false}: a site's thumbnail, the
 * location hover card) draw the street tiles themselves.
 */
describe('every interactive map in the portal', () => {
  const SRC = join(__dirname, '..', '..');
  const maps = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .filter((f) => f.endsWith('.tsx') && !f.endsWith('.test.tsx'))
    .flatMap((f) => {
      const text = readFileSync(join(SRC, f), 'utf8');
      return [...text.matchAll(/<MapContainer\b[\s\S]*?<\/MapContainer>/g)]
        .map((m) => ({ where: `${relative('.', f)}:${text.slice(0, m.index).split('\n').length}`, jsx: m[0] }));
    })
    .filter(({ jsx }) => !jsx.includes('scrollWheelZoom={false}'));

  it('is found by this check', () => { expect(maps.length).toBeGreaterThanOrEqual(5); });

  it.each(maps)('$where offers Map and Satellite', ({ jsx }) => {
    expect(jsx).toMatch(/<MapBaseLayers\b/);
    expect(jsx).not.toMatch(/<TileLayer\b/);
  });
});

/** Dark mode inverts the street tiles; the same filter would turn the
 *  imagery into a photo negative. */
it('dark mode never inverts satellite tiles', () => {
  const dir = join(__dirname, '..', '..', 'styles');
  const rules = readdirSync(dir).filter((f) => f.endsWith('.css'))
    .flatMap((f) => [...readFileSync(join(dir, f), 'utf8').matchAll(/([^{}]*\.leaflet-tile[^{}]*)\{([^}]*)\}/g)]
      .filter((m) => m[2].includes('invert(')).map((m) => m[1].trim()))
    .filter((sel) => !sel.includes('.lmp-map')); // the hover card is always the street map
  expect(rules).toHaveLength(2);
  for (const sel of rules) expect(sel).toContain('.leaflet-layer:not(.map-satellite)');
});
