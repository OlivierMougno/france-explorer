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
    let renderTimer;

    const currentRange = () => ({
      minimum: Number(card.querySelector('[data-bound="min"].altitude-number').value),
      maximum: Number(card.querySelector('[data-bound="max"].altitude-number').value),
    });

    const validateRange = () => {
      const { minimum, maximum } = currentRange();
      const valid = Number.isFinite(minimum) && Number.isFinite(maximum) && minimum <= maximum;
      numberInputs.forEach((input) => input.setCustomValidity(valid ? '' : 'Le minimum doit être inférieur ou égal au maximum.'));
      status.textContent = valid
        ? enabled ? `Zones affichées entre ${minimum} et ${maximum} m.` : `Prêt : ${minimum} à ${maximum} m.`
        : 'Le minimum doit être inférieur ou égal au maximum.';
      return valid;
    };

    const renderRange = () => {
      if (!enabled || !validateRange()) return;
      const { minimum, maximum } = currentRange();
      criteriaOverlay.setCriterion('altitude', { enabled: true, minimum, maximum });
      status.textContent = `Zones affichées entre ${minimum} et ${maximum} m.`;
    };

    const scheduleRender = () => {
      validateRange();
      clearTimeout(renderTimer);
      renderTimer = setTimeout(renderRange, 500);
    };

    const syncBound = (source) => {
      const bound = source.dataset.bound;
      const sameBoundInputs = [...numberInputs, ...rangeInputs].filter((input) => input.dataset.bound === bound);
      sameBoundInputs.forEach((input) => { input.value = source.value; });
      scheduleRender();
    };

    numberInputs.forEach((input) => input.addEventListener('input', () => syncBound(input)));
    rangeInputs.forEach((input) => input.addEventListener('input', () => syncBound(input)));

    toggle.addEventListener('change', async () => {
      enabled = toggle.checked;
      card.classList.toggle('is-active', enabled);

      if (!enabled) {
        criteriaOverlay.setCriterion('altitude', { enabled: false });
        status.textContent = 'Critère d’altitude désactivé.';
        return;
      }

      if (!validateRange()) {
        toggle.checked = false;
        enabled = false;
        card.classList.remove('is-active');
        criteriaOverlay.setCriterion('altitude', { enabled: false });
        return;
      }

      const { minimum, maximum } = currentRange();
      status.textContent = 'Chargement des tuiles d’altitude…';
      criteriaOverlay.setCriterion('altitude', { enabled: true, minimum, maximum });
    });
  },
};
