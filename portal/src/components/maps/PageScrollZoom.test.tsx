// @vitest-environment jsdom
/**
 * PageScrollZoom against the real Leaflet (not the DOM stand-ins the map
 * components' own tests use): what matters is which wheel events reach
 * Leaflet's zoom handler and which are left to scroll the page.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';

import { act, cleanup, render, screen } from '@testing-library/react';
import type L from 'leaflet';
import { MapContainer } from 'react-leaflet';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import PageScrollZoom from './PageScrollZoom';

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function renderMap() {
  let map: L.Map | null = null;
  const { container } = render(
    <MapContainer center={[40, -100]} zoom={4} zoomAnimation={false} fadeAnimation={false}
                  minZoom={0} maxZoom={18} ref={(m) => { map = m ?? map; }}>
      <PageScrollZoom />
    </MapContainer>);
  return { map: map as unknown as L.Map, el: container.querySelector<HTMLElement>('.leaflet-container')! };
}

/** Scrolls up (zoom in) over a pane inside the map, as a real pointer
 *  would; returns whether the map claimed the event from the page. */
function wheel(el: HTMLElement, init: WheelEventInit = {}): boolean {
  const e = new WheelEvent('wheel', { deltaY: -120, bubbles: true, cancelable: true, ...init });
  act(() => {
    el.querySelector('.leaflet-map-pane')!.dispatchEvent(e);
    vi.advanceTimersByTime(100); // Leaflet zooms after its 40 ms wheel debounce
  });
  return e.defaultPrevented;
}

const hint = () => screen.getByTestId('map-scroll-hint');
const hintShown = () => hint().classList.contains('on');

describe('PageScrollZoom', () => {
  it('a plain scroll moves the page, not the map, and shows the hint', () => {
    const { map, el } = renderMap();
    expect(hintShown()).toBe(false);
    expect(wheel(el)).toBe(false);
    expect(map.getZoom()).toBe(4);
    expect(hintShown()).toBe(true);
  });

  it.each([['Ctrl', { ctrlKey: true }], ['⌘', { metaKey: true }]])(
    '%s + scroll zooms the map and keeps the page still', (_key, mods) => {
      const { map, el } = renderMap();
      expect(wheel(el, mods)).toBe(true);
      expect(map.getZoom()).toBeGreaterThan(4);
      expect(hintShown()).toBe(false);
    });

  it('the hint goes away shortly after the last scroll, or at once when zooming starts', () => {
    const { el } = renderMap();
    wheel(el);
    act(() => { vi.advanceTimersByTime(700); });
    wheel(el); // still scrolling: the wait starts over
    act(() => { vi.advanceTimersByTime(700); });
    expect(hintShown()).toBe(true);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(hintShown()).toBe(false);

    wheel(el);
    expect(hintShown()).toBe(true);
    wheel(el, { ctrlKey: true });
    expect(hintShown()).toBe(false);
  });

  it('names the key for the viewer’s computer', () => {
    vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel');
    renderMap();
    expect(hint().textContent).toBe('Use ⌘ + scroll to zoom the map');
    cleanup();
    vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32');
    renderMap();
    expect(hint().textContent).toBe('Use Ctrl + scroll to zoom the map');
  });
});

/**
 * Guardrail: no map takes over page scrolling. Leaflet zooms on a plain
 * scroll unless told otherwise, so every <MapContainer> says which it is:
 * <PageScrollZoom /> inside it (a map on a page), or a scrollWheelZoom
 * prop (`false` for a fixed preview; `true` for a map in a dialog, where
 * there is no page to scroll).
 */
describe('every map in the portal', () => {
  const SRC = join(__dirname, '..', '..');
  const maps = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .filter((f) => f.endsWith('.tsx') && !f.endsWith('.test.tsx'))
    .flatMap((f) => {
      const text = readFileSync(join(SRC, f), 'utf8');
      return [...text.matchAll(/<MapContainer\b[\s\S]*?<\/MapContainer>/g)]
        .map((m) => ({ where: `${relative('.', f)}:${text.slice(0, m.index).split('\n').length}`, jsx: m[0] }));
    });

  it('is found by this check', () => { expect(maps.length).toBeGreaterThanOrEqual(7); });

  it.each(maps)('$where says how it scrolls', ({ jsx }) => {
    expect(/<PageScrollZoom\b/.test(jsx) || /\bscrollWheelZoom\b/.test(jsx)).toBe(true);
  });
});
