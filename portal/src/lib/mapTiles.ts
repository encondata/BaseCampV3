/**
 * The tile sources for every Leaflet map in the portal: Esri's street map,
 * and Esri's satellite imagery with its roads and place names as separate
 * layers on top. Interactive maps draw them through
 * components/maps/MapBaseLayers, which has the Map | Satellite switch.
 *
 * Esri World Street Map rather than openstreetmap.org: OSM's raster
 * tiles label places in each region's local language/script with no way
 * to override, while Esri's street basemap uses English/anglicized
 * names for most of the world. (A guaranteed-English map everywhere
 * would need vector tiles + MapLibre — revisit if this basemap isn't
 * English enough.)
 */

export const MAP_TILE_URL =
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}';

export const MAP_TILE_ATTRIBUTION =
  'Tiles &copy; Esri &mdash; Sources: Esri, HERE, Garmin, OpenStreetMap contributors';

const ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services';

export const SATELLITE_URL = `${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`;
export const SATELLITE_ROADS_URL =
  `${ESRI}/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}`;
export const SATELLITE_PLACES_URL =
  `${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`;

/** Every source named in the three services' own copyright text, kept short
 *  because it shares the bottom of the map with the switch. */
export const SATELLITE_ATTRIBUTION =
  '&copy; Esri, Vantor, Earthstar Geographics, HERE, Garmin, OpenStreetMap contributors, '
  + 'GIS User Community';
