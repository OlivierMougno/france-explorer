const DEFAULT_MINIMUM = 500;
const DEFAULT_MAXIMUM = 800;

/** Altitude criterion: UI and enable/disable state for the shared raster renderer. */
export const altitudeFilter = {
  id: 'altitude',
  label: 'Altitude',
  icon: '⌁',
  description: 'Afficher uniquement les zones dans l’intervalle choisi.',

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend', `
      <div class="altitude-controls">
        <label class="altitude-field">
          <span>Minimum</span>
          <span class="altitude-input-wrap"><input class="altitude-number" data-bound="min" type="number" min="-100" max="5000" step="1" value="${DEFAULT_MINIMUM}" aria-label="Altitude minimale en mètres" /><span>m</span></span>
        </label>
        <input class="altitude-range" data-bound="min" type="range" min="-100" max="5000" step="10" value="${DEFAULT_MINIMUM}" aria-label="Curseur d’altitude minimale" />
        <label class="altitude-field">
          <span>Maximum</span>
          <span class="altitude-input-wrap"><input class="altitude-number" data-bound="max" type="number" min="-100" max="5000" step="1" value="${DEFAULT_MAXIMUM}" aria-label="Altitude maximale en mètres" /><span>m</span></span>
        </label>
        <input class="altitude-range" data-bound="max" type="range" min="-100" max="5000" step="10" value="${DEFAULT_MAXIMUM}" aria-label="Curseur d’altitude maximale" />
        <p class="altitude-status" role="status" aria-live="polite">Activez le critère pour afficher les zones de 500 à 800 m.</p>
      </div>`);

    const toggle = card.querySelector('.switch input');
    const numberInputs = [...card.querySelectorAll('.altitude-number')];
    const rangeInputs = [...card.querySelectorAll('.altitude-range')];
    const status = card.querySelector('.altitude-status');
    let enabled = false;

    const currentRange = () => ({
      minimum: Number(card.querySelector('[data-bound="min"].altitude-number').value),
      maximum: Number(card.querySelector('[data-bound="max"].altitude-number').value),
    });
    const validateRange = () => {
      const { minimum, maximum } = currentRange();
      const valid = Number.isFinite(minimum) && Number.isFinite(maximum) && minimum <= maximum;
      numberInputs.forEach((input) => input.setCustomValidity(valid ? '' : 'Le minimum doit être inférieur ou égal au maximum.'));
      if (!valid) status.textContent = 'Le minimum doit être inférieur ou égal au maximum.';
      return valid;
    };
    const publish = () => {
      if (!enabled) {
        validateRange();
        return true;
      }
      if (!validateRange()) return false;
      const { minimum, maximum } = currentRange();
      criteriaOverlay.stageCriterion('altitude', { enabled: true, minimum, maximum });
      status.textContent = `Modification en attente : ${minimum} à ${maximum} m.`;
      return true;
    };
    const syncBound = (source) => {
      const bound = source.dataset.bound;
      [...numberInputs, ...rangeInputs]
        .filter((input) => input !== source && input.dataset.bound === bound)
        .forEach((input) => { input.value = source.value; });
      return publish();
    };

    return {
      input(event) {
        if (!numberInputs.includes(event.target) && !rangeInputs.includes(event.target)) return true;
        return syncBound(event.target);
      },
      toggle(checked) {
        enabled = checked;
        toggle.checked = checked;
        if (!enabled) {
          criteriaOverlay.stageCriterion('altitude', { enabled: false });
          status.textContent = 'Critère d’altitude désactivé.';
          return true;
        }
        if (!validateRange()) {
          enabled = false;
          toggle.checked = false;
          criteriaOverlay.stageCriterion('altitude', { enabled: false });
          return true;
        }
        return publish();
      },
    };
  },
};
