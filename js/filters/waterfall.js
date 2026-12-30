const MINIMUM_RADIUS_KM = 1;
const MAXIMUM_RADIUS_KM = 50;
const DEFAULT_RADIUS_KM = 10;

/** Proximity-to-waterfalls control for the shared geographic mask. */
export const waterfallFilter = {
  id: 'waterfall',
  label: 'Proximité des cascades',
  icon: '💧',
  description: 'Afficher les zones proches d’une cascade répertoriée.',

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend', `
      <div class="waterfall-controls">
        <label class="waterfall-field" for="waterfall-radius-number">
          <span>Rayon maximal</span>
          <span class="waterfall-input-wrap"><input class="waterfall-number" id="waterfall-radius-number" type="number"
            min="${MINIMUM_RADIUS_KM}" max="${MAXIMUM_RADIUS_KM}" step="1" value="${DEFAULT_RADIUS_KM}"
            inputmode="numeric" aria-label="Rayon maximal autour d’une cascade en kilomètres" /><span>km</span></span>
        </label>
        <input class="waterfall-range" id="waterfall-radius" type="range"
          min="${MINIMUM_RADIUS_KM}" max="${MAXIMUM_RADIUS_KM}" step="1" value="${DEFAULT_RADIUS_KM}"
          aria-label="Curseur du rayon maximal autour d’une cascade" />
        <label class="waterfall-detail-toggle">
          <input class="waterfall-described-only" type="checkbox" checked />
          <span>Uniquement avec un nom ou une hauteur (1 187 cascades)</span>
        </label>
        <p class="waterfall-status" role="status" aria-live="polite">Activez le critère pour afficher les zones à ${DEFAULT_RADIUS_KM} km ou moins d’une cascade.</p>
      </div>`);

    const toggle = card.querySelector('.switch input');
    const radiusInput = card.querySelector('.waterfall-range');
    const radiusNumber = card.querySelector('.waterfall-number');
    const describedOnlyInput = card.querySelector('.waterfall-described-only');
    const status = card.querySelector('.waterfall-status');
    let enabled = false;

    const radius = () => Number(radiusInput.value);
    const isValidRadius = (value) =>
      Number.isInteger(value) && value >= MINIMUM_RADIUS_KM && value <= MAXIMUM_RADIUS_KM;
    const validate = () => {
      const valid = isValidRadius(radius());
      radiusNumber.setCustomValidity(valid ? '' : 'Saisissez un nombre entier compris entre 1 et 50 km.');
      if (!valid) status.textContent = 'Saisissez un nombre entier compris entre 1 et 50 km.';
      return valid;
    };
    const publish = () => {
      if (!enabled) {
        validate();
        return true;
      }
      if (!validate()) return false;
      const radiusKm = radius();
      radiusNumber.value = String(radiusKm);
      criteriaOverlay.stageCriterion('waterfall', {
        enabled: true,
        radiusKm,
        describedOnly: describedOnlyInput.checked,
      });
      status.textContent = `Modification en attente : rayon de ${radiusKm} km.`;
      return true;
    };
    const syncBound = (source) => {
      if (source === radiusInput) radiusNumber.value = String(radius());
      else radiusInput.value = radiusNumber.value;
      return publish();
    };

    return {
      input(event) {
        if (event.target !== radiusInput && event.target !== radiusNumber) return true;
        return syncBound(event.target);
      },
      change(event) {
        if (event.target !== describedOnlyInput) return true;
        return publish();
      },
      toggle(checked) {
        enabled = checked;
        toggle.checked = checked;
        if (!enabled) {
          criteriaOverlay.stageCriterion('waterfall', { enabled: false });
          status.textContent = 'Critère cascades désactivé.';
          return true;
        }
        if (!validate()) {
          enabled = false;
          toggle.checked = false;
          criteriaOverlay.stageCriterion('waterfall', { enabled: false });
          return true;
        }
        return publish();
      },
    };
  },
};
