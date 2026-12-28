/**
 * The background of an interactive map — street map or satellite — and
 * the Map | Satellite switch in its bottom-left corner. Put it inside the
 * <MapContainer> in place of a <TileLayer>. The choice is shared by every
 * map and remembered (lib/mapView.ts). Satellite draws roads and place
 * names over the imagery, so a truck or site can still be placed.
 *
 * Fixed previews (a site's thumbnail, the location hover card) have no
 * room for a switch and stay on the street map.
 */

import { useEffect, useRef } from 'react';
import L from 'leaflet';
import { TileLayer } from 'react-leaflet';

import {
  MAP_TILE_ATTRIBUTION, MAP_TILE_URL,
  SATELLITE_ATTRIBUTION, SATELLITE_PLACES_URL, SATELLITE_ROADS_URL, SATELLITE_URL,
} from '../../lib/mapTiles';
import { setMapView, useMapView, type MapView } from '../../lib/mapView';

/** Esri draws its roads for use on their own. At full strength they bury the
 *  imagery, and a truck's trail along with it. */
const ROADS_OPACITY = 0.45;

const VIEWS: { view: MapView; label: string }[] = [
  { view: 'street', label: 'Map' },
  { view: 'satellite', label: 'Satellite' },
];

export default function MapBaseLayers() {
  const view = useMapView();
  const switchRef = useRef<HTMLDivElement>(null);

  // Without this a double-click on the switch zooms the map, and pressing
  // on it starts a drag.
  useEffect(() => {
    if (switchRef.current) L.DomEvent.disableClickPropagation(switchRef.current);
  }, []);

  return (
    <>
      {view === 'satellite' ? (
        <>
          {/* map-satellite: dark mode's tile inversion skips these */}
          <TileLayer key="imagery" url={SATELLITE_URL} attribution={SATELLITE_ATTRIBUTION}
                     className="map-satellite" zIndex={1} />
          <TileLayer key="roads" url={SATELLITE_ROADS_URL} className="map-satellite" zIndex={2}
                     opacity={ROADS_OPACITY} />
          <TileLayer key="places" url={SATELLITE_PLACES_URL} className="map-satellite" zIndex={3} />
        </>
      ) : (
        <TileLayer key="street" url={MAP_TILE_URL} attribution={MAP_TILE_ATTRIBUTION} />
      )}
      <div ref={switchRef} className="segmented map-view-switch" role="group" aria-label="Map view">
        {VIEWS.map((v) => (
          <button key={v.view} type="button" aria-pressed={view === v.view}
                  className={view === v.view ? 'on' : ''} onClick={() => setMapView(v.view)}>
            {v.label}
          </button>
        ))}
      </div>
    </>
  );
}
