const MIN_THRESHOLD = -50;
const MAX_THRESHOLD = 50;
const THRESHOLD_STEP = 0.1;
const DEFAULT_THRESHOLD = 2;

/** Communes whose 2019–2025 CAGR is strictly above the chosen threshold. */
export const populationEvolutionFilter = {
  id: 'population_growth',
  label: 'Croissance démographique moyenne 2019–2025',
  icon: 'P',
  iconSvg: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 17l5-5 4 3 7-8"/><path d="M14 7h5v5"/></svg>`,
  description: 'Conserver les communes dont la croissance annuelle moyenne dépasse le seuil.',

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend', `
      <div class="population-controls">
        <label class="population-field" for="population-growth-number">
          <span>Seuil de croissance</span>
          <span class="population-input-wrap"><input class="population-number" id="population-growth-number" type="number"
            min="${MIN_THRESHOLD}" max="${MAX_THRESHOLD}" step="${THRESHOLD_STEP}" value="${DEFAULT_THRESHOLD}"
            inputmode="decimal" aria-label="Seuil de croissance démographique en pourcentage" /><span>%</span></span>
        </label>
        <input class="population-range" id="population-growth-range" type="range"
          min="${MIN_THRESHOLD}" max="${MAX_THRESHOLD}" step="${THRESHOLD_STEP}" value="${DEFAULT_THRESHOLD}"
          aria-label="Curseur du seuil de croissance démographique" />
        <p class="population-median">Médiane des communes : calcul…</p>
        <p class="population-status" role="status" aria-live="polite">Communes avec une croissance &gt; ${DEFAULT_THRESHOLD} %.</p>
      </div>`);

    const toggle = card.querySelector('.switch input');
    const number = card.querySelector('.population-number');
    const range = card.querySelector('.population-range');
    const status = card.querySelector('.population-status');
    const median = card.querySelector('.population-median');
    let enabled = false;

    const formatPercent = (value) => new Intl.NumberFormat('fr-FR', {
      maximumFractionDigits: 2,
    }).format(value);
    fetch('/data/population_evolution/processed/metadata.json', { cache: 'no-store' })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then((metadata) => {
        const value = metadata.median_commune_growth_cagr_pct;
        if (value !== null && value !== undefined && Number.isFinite(Number(value))) {
          median.textContent = `Médiane des communes : ${formatPercent(Number(value))} %`;
        } else {
          median.textContent = 'Médiane des communes : non disponible';
        }
      })
      .catch(() => {
        median.textContent = 'Médiane des communes : indisponible';
      });

    const currentThreshold = () => Number(number.value);
    const validate = () => {
      const value = currentThreshold();
      const valid = Number.isFinite(value) && value >= MIN_THRESHOLD && value <= MAX_THRESHOLD;
      number.setCustomValidity(valid ? '' : `Saisissez une valeur entre ${MIN_THRESHOLD} et ${MAX_THRESHOLD} %.`);
      if (!valid) status.textContent = `Le seuil doit être compris entre ${MIN_THRESHOLD} et ${MAX_THRESHOLD} %.`;
      return valid;
    };
    const publish = () => {
      if (!validate()) return enabled ? false : true;
      const threshold = currentThreshold();
      range.value = String(threshold);
      if (!enabled) {
        status.textContent = `Communes avec une croissance > ${threshold} % · critère désactivé`;
        return true;
      }
      criteriaOverlay.stageCriterion('population_growth', { enabled: true, threshold });
      status.textContent = `Modification en attente : croissance > ${threshold} %.`;
      return true;
    };
    const sync = (source) => {
      const target = source === number ? range : number;
      target.value = source.value;
      return publish();
    };

    return {
      input(event) {
        if (event.target !== number && event.target !== range) return true;
        return sync(event.target);
      },
      toggle(checked) {
        enabled = checked;
        toggle.checked = checked;
        if (!enabled) {
          criteriaOverlay.stageCriterion('population_growth', { enabled: false });
          status.textContent = `Critère de croissance désactivé (seuil ${currentThreshold()} %).`;
          return true;
        }
        if (!validate()) {
          enabled = false;
          toggle.checked = false;
          criteriaOverlay.stageCriterion('population_growth', { enabled: false });
          return true;
        }
        return publish();
      },
    };
  },
};
