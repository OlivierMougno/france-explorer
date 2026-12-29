import { createMap } from './map/map.js';
import { createCriteriaOverlay } from './map/criteria-overlay.js';
import { createPointInspector } from './map/point-inspector.js';
import { filterDefinitions } from './filters/index.js';

const filterList = document.querySelector('#filter-list');
const activeCount = document.querySelector('#filter-count');
const resultSummary = document.querySelector('#result-summary');
const map = createMap('map');
const state = new Map(filterDefinitions.map((filter) => [filter.id, false]));
const criteriaOverlay = createCriteriaOverlay(map, {
  onStateChange(criteria) {
    for (const [name, criterion] of Object.entries(criteria)) state.set(name, criterion.enabled);
    const count = [...state.values()].filter(Boolean).length;
    activeCount.textContent = count + ' actif' + (count > 1 ? 's' : '');
    resultSummary.textContent = count
      ? count > 1 ? 'Intersection des critères géographiques actifs.' : 'Un critère géographique est actif.'
      : 'La carte est prête à explorer.';
  },
  onTileLoad(criteria) {
    if (criteria.altitude.enabled) {
      document.querySelector('.altitude-status').textContent =
        'Zones affichées entre ' + criteria.altitude.minimum + ' et ' + criteria.altitude.maximum + ' m.';
    }
    if (criteria.railway.enabled) {
      document.querySelector('.railway-status').textContent =
        'Zones affichées à ' + criteria.railway.radiusKm + ' km ou moins d’une gare.';
    }
    if (criteria.waterfall.enabled) {
      document.querySelector('.waterfall-status').textContent =
        'Zones affichées à ' + criteria.waterfall.radiusKm + ' km ou moins d’une cascade.';
    }
    if (criteria.vote.enabled) {
      document.querySelector('.vote-status').textContent =
        'Zones retenues : extrême droite < ' + criteria.vote.max + ' %.';
    }
    if (criteria.population_growth.enabled) {
      document.querySelector('.population-status').textContent =
        'Zones retenues : croissance > ' + criteria.population_growth.threshold + ' %.';
    }
    if (criteria.apl.enabled) {
      document.querySelector('.apl-status').textContent =
        'Zones retenues : APL ' + (criteria.apl.under62 ? 'médecins ≤ 62 ans ' : 'généralistes ') +
        criteria.apl.minimum + '–' + criteria.apl.maximum + '.';
    }
    for (const name of ['precipitation_liquid', 'precipitation_solid', 'solar', 'temperature']) {
      const criterion = criteria[name];
      if (criterion.enabled) {
        const status = document.querySelector(`[data-weather="${name}"] .weather-status`);
        status.textContent = name === 'temperature'
          ? `Zones retenues jusqu’à ${criterion.maximum} °C.`
          : `Zones retenues dans la plage ${criterion.minimum}–${criterion.maximum}.`;
      }
    }
  },
  onTileError(error, criteria) {
    const detail = error?.message ?? 'Erreur inconnue';
    if (criteria.altitude.enabled) {
      document.querySelector('.altitude-status').textContent =
        'Erreur de chargement des tuiles d’altitude (' + detail + '). Vérifiez le serveur local.';
    }
    if (criteria.railway.enabled) {
      document.querySelector('.railway-status').textContent =
        'Erreur de chargement des tuiles ferroviaires (' + detail + '). Vérifiez le serveur local.';
    }
    if (criteria.waterfall.enabled) {
      document.querySelector('.waterfall-status').textContent =
        'Erreur de chargement des tuiles de cascades (' + detail + '). Vérifiez le serveur local.';
    }
    if (criteria.vote.enabled) {
      document.querySelector('.vote-status').textContent =
        'Erreur de chargement du critère d’extrême droite (' + detail + '). Vérifiez le serveur local.';
    }
    if (criteria.population_growth.enabled) {
      document.querySelector('.population-status').textContent =
        'Erreur de chargement du critère de croissance (' + detail + '). Vérifiez le serveur local.';
    }
    if (criteria.apl.enabled) {
      document.querySelector('.apl-status').textContent =
        'Erreur de chargement du critère APL (' + detail + '). Vérifiez le serveur local.';
    }
    for (const name of ['precipitation_liquid', 'precipitation_solid', 'solar', 'temperature']) {
      if (criteria[name].enabled) {
        document.querySelector(`[data-weather="${name}"] .weather-status`).textContent =
          'Erreur de chargement des tuiles climatiques (' + detail + '). Vérifiez le serveur local.';
      }
    }
    resultSummary.textContent = 'Erreur de rendu des critères géographiques.';
  },
});

createPointInspector(map, {
  getWaterfallDescribedOnly: () => criteriaOverlay.getState().waterfall.describedOnly,
  getAplUnder62Only: () => document.querySelector('.apl-under62')?.checked === true,
});

// Every criterion owns its metadata and UI. Its data logic can be added later
// without coupling it to the other criteria or the map implementation.
filterDefinitions.forEach((filter) => {
  const card = document.createElement('article');
  card.className = 'filter-card';
  const titleId = `filter-${filter.id}-title`;
  card.innerHTML = `
    <div class="filter-card-head">
      <div class="filter-title" id="${titleId}">
        <span class="filter-icon" aria-hidden="true">${filter.iconSvg || filter.icon}</span>
        <span>${filter.label}</span>
      </div>
      <label class="switch">
        <input type="checkbox" aria-labelledby="${titleId}" />
        <span class="switch-track" aria-hidden="true"></span>
      </label>
    </div>
    <p class="filter-placeholder">${filter.description}</p>`;

  const checkbox = card.querySelector('input');
  checkbox.addEventListener('change', () => {
    state.set(filter.id, checkbox.checked);
    card.classList.toggle('is-active', checkbox.checked);
    const count = [...state.values()].filter(Boolean).length;
    activeCount.textContent = `${count} actif${count > 1 ? 's' : ''}`;
    resultSummary.textContent = count
      ? `${count} critère${count > 1 ? 's' : ''} sélectionné${count > 1 ? 's' : ''} · données à venir`
      : 'La carte est prête à explorer.';
  });
  filter.mount?.({ card, map, criteriaOverlay });
  filterList.append(card);
});
