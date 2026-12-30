import { createMap } from './map/map.js';
import { createCriteriaOverlay } from './map/criteria-overlay.js';
import { createPointInspector } from './map/point-inspector.js';
import { filterDefinitions } from './filters/index.js';

const filterList = document.querySelector('#filter-list');
const activeCount = document.querySelector('#filter-count');
const resultSummary = document.querySelector('#result-summary');
const applyButton = document.querySelector('#apply-filters');
const cards = new Map();
const invalidFilters = new Set();
let latestSnapshot = null;
let criteriaOverlay;

const summaryFor = (criteria) => {
  const count = Object.values(criteria).filter((criterion) => criterion.enabled).length;
  if (!count) return 'La carte est prête à explorer.';
  return count > 1
    ? 'Intersection des critères géographiques actifs.'
    : 'Un critère géographique est actif.';
};

const updateActiveCount = (criteria) => {
  const count = Object.values(criteria).filter((criterion) => criterion.enabled).length;
  activeCount.textContent = count + ' actif' + (count > 1 ? 's' : '');
};

const refreshApplyButton = () => {
  if (applyButton) {
    applyButton.disabled = invalidFilters.size > 0 || !criteriaOverlay?.hasPendingChanges();
  }
};

const syncDraft = (snapshot) => {
  latestSnapshot = snapshot;
  updateActiveCount(snapshot.applied);
  for (const [name, card] of cards) {
    card.classList.toggle('is-pending', snapshot.changedCriteria.includes(name));
    card.classList.toggle('is-active', snapshot.draft[name].enabled);
  }
  if (applyButton) applyButton.disabled = invalidFilters.size > 0 || !snapshot.pending;
  resultSummary.textContent = snapshot.pending
    ? 'Modifications en attente d’application.'
    : summaryFor(snapshot.applied);
};

const map = createMap('map');
criteriaOverlay = createCriteriaOverlay(map, {
  onDraftChange: syncDraft,
  onAppliedChange(applied) {
    updateActiveCount(applied);
    if (!latestSnapshot?.pending) resultSummary.textContent = summaryFor(applied);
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

applyButton?.addEventListener('click', () => {
  if (invalidFilters.size === 0) criteriaOverlay.applyCriteria();
});

createPointInspector(map, {
  getWaterfallDescribedOnly: () => criteriaOverlay.getAppliedState().waterfall.describedOnly,
  getAplUnder62Only: () => criteriaOverlay.getAppliedState().apl.under62,
});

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
      <span class="filter-pending-indicator" title="Modification non appliquée" aria-label="Modification non appliquée"></span>
      <label class="switch">
        <input type="checkbox" aria-labelledby="${titleId}" />
        <span class="switch-track" aria-hidden="true"></span>
      </label>
    </div>
    <p class="filter-placeholder">${filter.description}</p>`;
  cards.set(filter.id, card);

  const controller = filter.mount?.({ card, criteriaOverlay });
  if (controller) {
    card.addEventListener('input', (event) => {
      const valid = controller.input?.(event);
      if (valid === false) invalidFilters.add(filter.id);
      else invalidFilters.delete(filter.id);
      refreshApplyButton();
    });
    card.addEventListener('change', (event) => {
      const valid = event.target.matches('.switch input')
        ? controller.toggle?.(event.target.checked, event)
        : controller.change?.(event);
      if (valid === false) invalidFilters.add(filter.id);
      else invalidFilters.delete(filter.id);
      refreshApplyButton();
    });
  }
  filterList.append(card);
});

syncDraft({
  draft: criteriaOverlay.getDraftState(),
  applied: criteriaOverlay.getAppliedState(),
  pending: criteriaOverlay.hasPendingChanges(),
  changedCriteria: criteriaOverlay.getPendingCriteria(),
});
