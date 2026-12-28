/**
 * Street map or satellite — one choice for every interactive map in the
 * portal, remembered in this browser (the same localStorage idiom as the
 * Containers page's view). It lives in one place so maps showing at the
 * same time agree: the two on the main dashboard, or a map and its
 * Fullscreen view.
 */

import { useSyncExternalStore } from 'react';

export type MapView = 'street' | 'satellite';

const STORAGE_KEY = 'map.view';

function load(): MapView {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'satellite' ? 'satellite' : 'street';
  } catch {
    return 'street';
  }
}

let current: MapView = load();
const listeners = new Set<() => void>();

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

export function setMapView(view: MapView) {
  current = view;
  try { localStorage.setItem(STORAGE_KEY, view); } catch { /* ignore */ }
  listeners.forEach((fn) => fn());
}

export function useMapView(): MapView {
  return useSyncExternalStore(subscribe, () => current);
}
