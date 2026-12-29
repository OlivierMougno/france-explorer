const MINIMUM_RADIUS_KM = 1;
const MAXIMUM_RADIUS_KM = 50;
const RADIUS_STEP_KM = 1;
const DEFAULT_RADIUS_KM = 15;

/** Railway proximity criterion: one radius and the shared geographic mask. */
export const railwayFilter = {
  id: 'railway',
  label: 'Proximité d’une gare',
  icon: '🚉',
  description: 'Afficher les zones proches d’une gare référencée voyageurs.',

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend',
      '<div class="railway-controls">' +
        '<label class="railway-field" for="railway-radius-number">' +
          '<span>Rayon maximal</span>' +
          '<span class="railway-input-wrap">' +
            '<input class="railway-number" id="railway-radius-number" type="number"' +
              ' min="' + MINIMUM_RADIUS_KM + '" max="' + MAXIMUM_RADIUS_KM + '" step="1"' +
              ' value="' + DEFAULT_RADIUS_KM + '" inputmode="numeric"' +
              ' aria-label="Rayon maximal autour d’une gare en kilomètres" />' +
            '<span>km</span>' +
          '</span>' +
        '</label>' +
        '<input class="railway-range" id="railway-radius" type="range"' +
          ' min="' + MINIMUM_RADIUS_KM + '" max="' + MAXIMUM_RADIUS_KM + '" step="' + RADIUS_STEP_KM + '"' +
          ' value="' + DEFAULT_RADIUS_KM + '"' +
          ' aria-label="Rayon maximal autour d’une gare en kilomètres" />' +
        '<p class="railway-status" role="status" aria-live="polite">' +
          'Activez le critère pour afficher les zones à ' + DEFAULT_RADIUS_KM + ' km ou moins d’une gare.' +
        '</p>' +
      '</div>');

    const toggle = card.querySelector('.switch input');
    const radiusInput = card.querySelector('.railway-range');
    const radiusNumber = card.querySelector('.railway-number');
    const status = card.querySelector('.railway-status');
    let enabled = false;
    let updateTimer;

    const radius = () => Number(radiusInput.value);
    const isValidRadius = (value) =>
      Number.isInteger(value) && value >= MINIMUM_RADIUS_KM && value <= MAXIMUM_RADIUS_KM;
    const publish = () => {
      const radiusKm = radius();
      radiusNumber.value = String(radiusKm);
      radiusNumber.setCustomValidity('');
      if (enabled) {
        criteriaOverlay.setCriterion('railway', { enabled: true, radiusKm });
        status.textContent = 'Chargement des tuiles dans un rayon de ' + radiusKm + ' km…';
      }
    };

    radiusInput.addEventListener('input', () => {
      radiusNumber.value = String(radius());
      clearTimeout(updateTimer);
      updateTimer = setTimeout(publish, 500);
    });

    radiusNumber.addEventListener('input', () => {
      const value = Number(radiusNumber.value);
      const valid = isValidRadius(value);
      radiusNumber.setCustomValidity(
        valid ? '' : 'Saisissez un nombre entier compris entre 1 et 50 km.',
      );
      if (!valid) {
        status.textContent = 'Le rayon doit être un nombre entier compris entre 1 et 50 km.';
        return;
      }

      radiusInput.value = String(value);
      clearTimeout(updateTimer);
      updateTimer = setTimeout(publish, 500);
    });

    toggle.addEventListener('change', () => {
      enabled = toggle.checked;
      card.classList.toggle('is-active', enabled);
      if (!enabled) {
        criteriaOverlay.setCriterion('railway', { enabled: false });
        status.textContent = 'Critère ferroviaire désactivé.';
        return;
      }
      publish();
    });
  },
};
