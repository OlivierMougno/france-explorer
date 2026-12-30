import { createCriteriaState } from './criteria-state.js';

const DEFAULT_CRITERIA = {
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

const DEFAULT_CACHE_ENTRIES = 128;
const DEFAULT_CACHE_BYTES = 16 * 1024 * 1024;
const NAVIGATION_DEBOUNCE_MS = 400;

function buildTileUrl(coords, criteria) {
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
  return url;
}

/** Manage one shared mask layer and the applied criteria used to render it. */
export function createCriteriaOverlay(map, {
  onDraftChange = () => {},
  onAppliedChange = () => {},
  onTileLoad = () => {},
  onTileError = () => {},
  cacheMaxEntries = DEFAULT_CACHE_ENTRIES,
  cacheMaxBytes = DEFAULT_CACHE_BYTES,
} = {}) {
  const state = createCriteriaState(DEFAULT_CRITERIA);
  const calculating = document.querySelector('#map-calculating');
  const controllers = new Set();
  const tileControllers = new WeakMap();
  const tileCache = new Map();
  let tileCacheBytes = 0;
  let appliedRevision = 0;
  let requestGeneration = 0;
  const navigationWaiters = new Set();
  let navigationTimer = null;
  let navigationRevision = 0;

  const hasActiveCriterion = (criteria) => Object.values(criteria).some((criterion) => criterion.enabled);
  const isCurrent = (generation, revision) =>
    generation === requestGeneration && revision === appliedRevision;

  const cancelNavigationWaiters = () => {
    for (const waiter of [...navigationWaiters]) waiter.resolve(false);
    navigationWaiters.clear();
  };

  const cacheGet = (key) => {
    if (!tileCache.has(key)) return undefined;
    const value = tileCache.get(key);
    tileCache.delete(key);
    tileCache.set(key, value);
    return value;
  };
  const cacheSet = (key, blob) => {
    if (cacheMaxEntries <= 0 || cacheMaxBytes <= 0 || blob.size > cacheMaxBytes) return;
    if (tileCache.has(key)) {
      tileCacheBytes -= tileCache.get(key).size;
      tileCache.delete(key);
    }
    tileCache.set(key, blob);
    tileCacheBytes += blob.size;
    while (tileCache.size > cacheMaxEntries || tileCacheBytes > cacheMaxBytes) {
      const oldestKey = tileCache.keys().next().value;
      const oldest = tileCache.get(oldestKey);
      tileCache.delete(oldestKey);
      tileCacheBytes -= oldest.size;
    }
  };

  const updateCalculating = () => {
    const visible = hasActiveCriterion(state.getApplied()) && controllers.size > 0;
    calculating?.classList.toggle('is-visible', visible);
    calculating?.setAttribute('aria-hidden', String(!visible));
  };
  const abortRequests = () => {
    cancelNavigationWaiters();
    for (const controller of controllers) controller.abort();
    controllers.clear();
    updateCalculating();
  };

  const scheduleNavigation = (restart) => {
    if (restart) {
      navigationRevision += 1;
      cancelNavigationWaiters();
    }
    if (navigationTimer !== null) clearTimeout(navigationTimer);
    navigationTimer = setTimeout(() => {
      navigationTimer = null;
      const waiters = [...navigationWaiters];
      navigationWaiters.clear();
      for (const waiter of waiters) waiter.resolve(true);
    }, NAVIGATION_DEBOUNCE_MS);
  };

  const cancelNavigationDebounce = () => {
    if (navigationTimer !== null) {
      clearTimeout(navigationTimer);
      navigationTimer = null;
    }
    navigationRevision += 1;
    cancelNavigationWaiters();
  };

  const layerType = L.GridLayer.extend({
    createTile(coords, done) {
      const tile = document.createElement('canvas');
      tile.width = tile.height = 256;
      const generation = requestGeneration;
      const revision = appliedRevision;
      const tileNavigationRevision = navigationRevision;
      const requestCriteria = state.getApplied();
      const url = buildTileUrl(coords, requestCriteria).href;
      const controller = new AbortController();
      controllers.add(controller);
      tileControllers.set(tile, controller);
      tile._criteriaSnapshot = requestCriteria;
      tile._requestRevision = revision;
      tile._requestGeneration = generation;
      tile._requestCancelled = false;
      let finished = false;

      const finish = (error) => {
        if (finished) return;
        finished = true;
        controllers.delete(controller);
        tileControllers.delete(tile);
        updateCalculating();
        if (!isCurrent(generation, revision) || tile._requestCancelled) {
          done(null, tile);
          return;
        }
        done(error, tile);
      };

      const drawBlob = async (blob) => {
        const bitmap = await createImageBitmap(blob);
        try {
          if (!isCurrent(generation, revision) || tile._requestCancelled) {
            finish(null);
            return;
          }
          tile.getContext('2d').drawImage(bitmap, 0, 0);
          finish(null);
        } finally {
          bitmap.close();
        }
      };

      const startRequest = () => {
        if (tile._requestCancelled || controller.signal.aborted
          || tileNavigationRevision !== navigationRevision) {
          finish(null);
          return;
        }
        const cached = cacheGet(url);
        const request = cached !== undefined
          ? Promise.resolve(cached)
          : fetch(url, { signal: controller.signal })
            .then((response) => {
              if (!response.ok) throw new Error('HTTP ' + response.status);
              return response.blob();
            })
            .then((blob) => {
              cacheSet(url, blob);
              return blob;
            });
        request.then(drawBlob).catch((error) => {
          if (error.name === 'AbortError' || !isCurrent(generation, revision) || tile._requestCancelled) {
            finish(null);
          } else {
            finish(error);
          }
        });
      };

      if (navigationTimer !== null) {
        const waiter = {
          resolve: (proceed) => {
            navigationWaiters.delete(waiter);
            if (proceed) startRequest();
            else finish(null);
          },
        };
        navigationWaiters.add(waiter);
      } else {
        startRequest();
      }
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

  layer.on('loading', () => {
    layer.setOpacity(0);
    updateCalculating();
  });
  layer.on('load', () => {
    if (controllers.size === 0) layer.setOpacity(1);
    updateCalculating();
  });
  layer.on('tileload', (event) => {
    if (event.tile._requestCancelled
      || event.tile._requestRevision !== appliedRevision
      || event.tile._requestGeneration !== requestGeneration) return;
    onTileLoad(structuredClone(event.tile._criteriaSnapshot));
  });
  layer.on('tileerror', (event) => {
    if (event.error?.name === 'AbortError' || event.tile._requestCancelled
      || event.tile._requestRevision !== appliedRevision
      || event.tile._requestGeneration !== requestGeneration) return;
    onTileError(event.error, structuredClone(event.tile._criteriaSnapshot));
  });
  layer.on('tileunload', (event) => {
    const controller = tileControllers.get(event.tile);
    if (!controller) return;
    event.tile._requestCancelled = true;
    controller.abort();
    tileControllers.delete(event.tile);
  });

  const onNavigationStart = () => {
    if (!map.hasLayer(layer)) return;
    abortRequests();
    scheduleNavigation(true);
  };
  const onNavigationEnd = () => {
    if (!map.hasLayer(layer)) return;
    scheduleNavigation(false);
  };
  map.on('movestart zoomstart', onNavigationStart);
  map.on('moveend zoomend', onNavigationEnd);

  const stageCriterion = (name, value) => {
    const snapshot = state.stage(name, value);
    onDraftChange(snapshot);
    return snapshot;
  };

  const applyCriteria = () => {
    const snapshot = state.apply();
    onDraftChange(snapshot);
    if (!snapshot.changed) return false;

    cancelNavigationDebounce();
    appliedRevision += 1;
    requestGeneration += 1;
    abortRequests();
    onAppliedChange(snapshot.applied);
    if (!hasActiveCriterion(snapshot.applied)) {
      if (map.hasLayer(layer)) map.removeLayer(layer);
      layer.setOpacity(1);
    } else if (map.hasLayer(layer)) {
      layer.redraw();
    } else {
      layer.addTo(map);
    }
    updateCalculating();
    return true;
  };

  onDraftChange(state.getSnapshot());
  onAppliedChange(state.getApplied());

  return {
    stageCriterion,
    applyCriteria,
    getDraftState: state.getDraft,
    getAppliedState: state.getApplied,
    getState: state.getApplied,
    hasPendingChanges: state.hasPendingChanges,
    getPendingCriteria: () => state.getSnapshot().changedCriteria,
    getActiveCount: () => Object.values(state.getApplied()).filter((criterion) => criterion.enabled).length,
  };
}
