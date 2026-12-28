/**
 * Ctrl/⌘ + scroll to zoom, for a map that sits on a page — the way an
 * embedded Google Map works. A plain scroll over the map moves the page
 * and shows a short note naming the key; with Ctrl or ⌘ held (a trackpad
 * pinch arrives as Ctrl + scroll) Leaflet zooms as usual. The map's +/−
 * buttons are unaffected.
 *
 * Put it inside the <MapContainer>, leaving scrollWheelZoom at its
 * default. A map in a dialog doesn't need it: there is no page to scroll.
 */

import { useEffect, useState } from 'react';
import { useMap } from 'react-leaflet';

import { detectPlatform } from '../../labels/builder/shortcuts';

const HINT_MS = 1000;

export default function PageScrollZoom() {
  const map = useMap();
  const [hint, setHint] = useState(false);

  useEffect(() => {
    const el = map.getContainer();
    let timer: number | undefined;
    const onWheel = (e: WheelEvent) => {
      window.clearTimeout(timer);
      if (e.ctrlKey || e.metaKey) {
        setHint(false);
        return;
      }
      // Capture phase: stopped here, the event never reaches Leaflet's own
      // wheel handler on this element, which would zoom and block the page
      // scroll. The browser still scrolls the page.
      e.stopPropagation();
      setHint(true);
      timer = window.setTimeout(() => setHint(false), HINT_MS);
    };
    el.addEventListener('wheel', onWheel, { capture: true, passive: true });
    return () => {
      window.clearTimeout(timer);
      el.removeEventListener('wheel', onWheel, { capture: true });
    };
  }, [map]);

  return (
    <div className={hint ? 'map-scroll-hint on' : 'map-scroll-hint'}
         data-testid="map-scroll-hint" aria-hidden="true">
      Use {detectPlatform() === 'mac' ? '⌘' : 'Ctrl'} + scroll to zoom the map
    </div>
  );
}
