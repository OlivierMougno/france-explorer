/** Create the shared Leaflet map, framed around metropolitan France. */
export function createMap(elementId) {
  const leaflet = window.L;
  if (!leaflet) {
    throw new Error('Leaflet is not available. Check the Leaflet script connection.');
  }

  const mapElement = document.getElementById(elementId);
  if (!mapElement) {
    throw new Error(`Map container #${elementId} was not found.`);
  }

  const map = leaflet.map(mapElement, {
    minZoom: 5,
    maxZoom: 15,
    zoomControl: true,
    scrollWheelZoom: true,
    fadeAnimation: false,
  });

  // OpenStreetMap provides a useful basemap while the project datasets remain
  // empty. Tiles are requested by the browser as the user views the map.
  leaflet.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxZoom: 19,
  }).addTo(map);

  // These bounds include Corsica and leave enough margin for Leaflet controls.
  map.fitBounds([[41.25, -5.25], [51.25, 9.75]], { padding: [24, 24] });
  map.setZoom(map.getZoom() + 1);

  // Leaflet listens to window resize by default. Also watch the actual map
  // element so layout changes (for example the responsive sidebar) are covered.
  if ('ResizeObserver' in window) {
    const resizeObserver = new window.ResizeObserver(() => {
      requestAnimationFrame(() => map.invalidateSize({ pan: false }));
    });
    resizeObserver.observe(mapElement);
    map.once('unload', () => resizeObserver.disconnect());
  }

  return map;
}
