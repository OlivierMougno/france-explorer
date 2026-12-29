/** Manage one shared mask layer so simultaneous criteria are intersected. */
export function createCriteriaOverlay(map, {
  onStateChange = () => {},
  onTileLoad = () => {},
  onTileError = () => {},
} = {}) {
  const criteria = {
    altitude: { enabled: false, minimum: 500, maximum: 800 },
    railway: { enabled: false, radiusKm: 15 },
    waterfall: { enabled: false, radiusKm: 10, describedOnly: true },
    vote: { enabled: false, max: 10 },
    population_growth: { enabled: false, threshold: 2 },
    apl: { enabled: false, minimum: 0, maximum: 10, under62: false },
    precipitation_liquid: { enabled: false, minimum: 354.12, maximum: 2114.52 },
    precipitation_solid: { enabled: false, minimum: 0.0, maximum: 1873.02 },
    solar: { enabled: false, minimum: 3151.9734, maximum: 6485.726 },
    temperature: { enabled: false, minimum: 15.8, maximum: 40 },
  };

  const layerType = L.GridLayer.extend({
    createTile(coords, done) {
      const tile = document.createElement('canvas');
      tile.width = tile.height = 256;
      const url = new URL(
        '/api/criteria/tiles/' + coords.z + '/' + coords.x + '/' + coords.y + '.png',
        window.location.href,
      );
      url.searchParams.set('altitude', criteria.altitude.enabled ? '1' : '0');
      url.searchParams.set('min', String(criteria.altitude.minimum));
      url.searchParams.set('max', String(criteria.altitude.maximum));
      url.searchParams.set('railway', criteria.railway.enabled ? '1' : '0');
      url.searchParams.set('radius_km', String(criteria.railway.radiusKm));
      url.searchParams.set('waterfall', criteria.waterfall.enabled ? '1' : '0');
      url.searchParams.set('waterfall_radius_km', String(criteria.waterfall.radiusKm));
      url.searchParams.set('waterfall_described', criteria.waterfall.describedOnly ? '1' : '0');
      url.searchParams.set('vote_active', criteria.vote.enabled ? '1' : '0');
      url.searchParams.set('vote_max', String(criteria.vote.max));
      url.searchParams.set('population_growth_active', criteria.population_growth.enabled ? '1' : '0');
      url.searchParams.set('population_growth_threshold', String(criteria.population_growth.threshold));
      url.searchParams.set('apl_active', criteria.apl.enabled ? '1' : '0');
      url.searchParams.set('apl_min', String(criteria.apl.minimum));
      url.searchParams.set('apl_max', String(criteria.apl.maximum));
      url.searchParams.set('apl_under62', criteria.apl.under62 ? '1' : '0');
      for (const name of ['precipitation_liquid', 'precipitation_solid', 'solar', 'temperature']) {
        const criterion = criteria[name];
        url.searchParams.set(`${name}_active`, criterion.enabled ? '1' : '0');
        url.searchParams.set(`${name}_min`, String(criterion.minimum));
        url.searchParams.set(`${name}_max`, String(criterion.maximum));
      }

      fetch(url, { cache: 'no-store' })
        .then((response) => {
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.blob();
        })
        .then(createImageBitmap)
        .then((bitmap) => {
          tile.getContext('2d').drawImage(bitmap, 0, 0);
          bitmap.close();
          done(null, tile);
        })
        .catch((error) => done(error, tile));

      return tile;
    },
  });

  const layer = new layerType({
    tileSize: 256,
    updateWhenIdle: true,
    updateWhenZooming: false,
    keepBuffer: 1,
    maxNativeZoom: 14,
  });
  const calculating = document.querySelector('#map-calculating');
  layer.on('loading', () => {
    layer.setOpacity(0);
    calculating?.classList.add('is-visible');
    calculating?.setAttribute('aria-hidden', 'false');
  });
  layer.on('load', () => {
    layer.setOpacity(1);
    calculating?.classList.remove('is-visible');
    calculating?.setAttribute('aria-hidden', 'true');
  });
  layer.on('tileload', () => onTileLoad(structuredClone(criteria)));
  layer.on('tileerror', (event) => onTileError(event.error, structuredClone(criteria)));

  const hasActiveCriterion = () => Object.values(criteria).some((criterion) => criterion.enabled);
  const setCriterion = (name, value) => {
    if (!Object.hasOwn(criteria, name)) throw new Error('Critère inconnu : ' + name);
    Object.assign(criteria[name], value);
    onStateChange(structuredClone(criteria));

    if (!hasActiveCriterion()) {
      if (map.hasLayer(layer)) map.removeLayer(layer);
      calculating?.classList.remove('is-visible');
      calculating?.setAttribute('aria-hidden', 'true');
      return;
    }

    if (map.hasLayer(layer)) layer.redraw();
    else layer.addTo(map);
  };

  return {
    setCriterion,
    getState: () => structuredClone(criteria),
    getActiveCount: () => Object.values(criteria).filter((criterion) => criterion.enabled).length,
  };
}
