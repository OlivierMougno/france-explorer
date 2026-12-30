const METRICS = {
  precipitationLiquid: {
    id: 'precipitation_liquid', label: 'Précipitations liquides moyennes annuelles', unit: 'mm/an',
    minimum: 354.12, maximum: 2114.52, step: 0.01,
    nationalMean: 872.87,
  },
  precipitationSolid: {
    id: 'precipitation_solid', label: 'Précipitations solides moyennes annuelles', unit: 'mm/an',
    minimum: 0.0, maximum: 1873.02, step: 0.01,
    nationalMean: 38.07,
  },
  solar: {
    id: 'solar', label: 'Rayonnement solaire moyen annuel', unit: 'MJ/m²/an',
    minimum: 3151.9734, maximum: 6485.726, step: 0.0001,
    nationalMean: 4550.75,
  },
  temperature: {
    id: 'temperature', label: 'Température maximale 2021–2025', unit: '°C',
    minimum: 15.8, maximum: 42.7, step: 0.1, defaultMaximum: 40,
  },
};

const ICONS = {
  precipitation_liquid: '💧',
  precipitation_solid: '❄',
  solar: '☀',
  temperature: '🌡',
};

/** One independent min/max geographic criterion for a climate indicator. */
function createClimateFilter(metric) {
  return {
    id: metric.id,
    label: metric.label,
    icon: ICONS[metric.id] || '📊',
    description: 'Filtrer les zones selon cet indicateur climatique.',

    mount({ card, criteriaOverlay }) {
      card.querySelector('.filter-placeholder').remove();
      const key = metric.id;
      const defaultMaximum = metric.defaultMaximum ?? metric.maximum;
      card.insertAdjacentHTML('beforeend', `
        <div class="weather-controls" data-weather="${key}">
          ${key === 'temperature' ? '' : `<label class="weather-bound"><span>Minimum</span>
            <span class="weather-input-wrap"><input class="weather-number" data-bound="min" type="number" min="${metric.minimum}" max="${metric.maximum}" step="${metric.step}" value="${metric.minimum}" aria-label="Minimum ${metric.label}" /><span>${metric.unit}</span></span>
          </label>
          <input class="weather-range" data-bound="min" type="range" min="${metric.minimum}" max="${metric.maximum}" step="${metric.step}" value="${metric.minimum}" aria-label="Curseur minimum ${metric.label}" />`}
          <label class="weather-bound"><span>Maximum</span>
            <span class="weather-input-wrap"><input class="weather-number" data-bound="max" type="number" min="${metric.minimum}" max="${metric.maximum}" step="${metric.step}" value="${defaultMaximum}" aria-label="Maximum ${metric.label}" /><span>${metric.unit}</span></span>
          </label>
          <input class="weather-range" data-bound="max" type="range" min="${metric.minimum}" max="${metric.maximum}" step="${metric.step}" value="${defaultMaximum}" aria-label="Curseur maximum ${metric.label}" />
          ${metric.nationalMean === undefined ? '' : `<p class="weather-national-mean">Moyenne nationale (moyenne des mailles) : ${metric.nationalMean} ${metric.unit}</p>`}
          <p class="weather-status" role="status" aria-live="polite">${key === 'temperature' ? `Maximum : ${defaultMaximum} ${metric.unit}.` : `Plage complète : ${metric.minimum}–${metric.maximum} ${metric.unit}.`}</p>
        </div>`);

      const toggle = card.querySelector('.switch input');
      const numbers = [...card.querySelectorAll('.weather-number')];
      const sliders = [...card.querySelectorAll('.weather-range')];
      const status = card.querySelector('.weather-status');
      let enabled = false;

      const values = () => ({
        minimum: key === 'temperature' ? metric.minimum : Number(card.querySelector('.weather-number[data-bound="min"]').value),
        maximum: Number(card.querySelector('.weather-number[data-bound="max"]').value),
      });
      const validate = () => {
        const { minimum, maximum } = values();
        const valid = Number.isFinite(minimum) && Number.isFinite(maximum)
          && minimum >= metric.minimum && maximum <= metric.maximum && minimum <= maximum;
        numbers.forEach((input) => input.setCustomValidity(valid ? '' : `Saisissez une plage entre ${metric.minimum} et ${metric.maximum} ${metric.unit}.`));
        if (!valid) {
          status.textContent = key === 'temperature'
            ? `Le maximum doit rester compris entre ${metric.minimum} et ${metric.maximum} ${metric.unit}.`
            : `La plage doit rester comprise entre ${metric.minimum} et ${metric.maximum} ${metric.unit}.`;
        }
        return valid;
      };
      const statusText = ({ minimum, maximum }) => key === 'temperature'
        ? `Maximum ${maximum} ${metric.unit}`
        : `${minimum}–${maximum} ${metric.unit}`;
      const publish = () => {
        if (!validate()) return enabled ? false : true;
        const range = values();
        if (!enabled) {
          status.textContent = `${statusText(range)} · critère désactivé`;
          return true;
        }
        criteriaOverlay.stageCriterion(key, { enabled: true, ...range });
        status.textContent = `Modification en attente : ${statusText(range)}.`;
        return true;
      };
      const sync = (source) => {
        [...numbers, ...sliders]
          .filter((input) => input !== source && input.dataset.bound === source.dataset.bound)
          .forEach((input) => { input.value = source.value; });
        return publish();
      };

      return {
        input(event) {
          if (!numbers.includes(event.target) && !sliders.includes(event.target)) return true;
          return sync(event.target);
        },
        toggle(checked) {
          enabled = checked;
          toggle.checked = checked;
          if (!enabled) {
            criteriaOverlay.stageCriterion(key, { enabled: false });
            const range = values();
            status.textContent = `${statusText(range)} · critère désactivé`;
            return true;
          }
          if (!validate()) {
            enabled = false;
            toggle.checked = false;
            criteriaOverlay.stageCriterion(key, { enabled: false });
            return true;
          }
          return publish();
        },
      };
    },
  };
}

export const precipitationLiquidFilter = createClimateFilter(METRICS.precipitationLiquid);
export const precipitationSolidFilter = createClimateFilter(METRICS.precipitationSolid);
export const solarFilter = createClimateFilter(METRICS.solar);
export const temperatureFilter = createClimateFilter(METRICS.temperature);
