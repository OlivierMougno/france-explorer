const MINIMUM_MAX = 0;
const MAXIMUM_MAX = 100;
const MAX_STEP = 0.1;
const DEFAULT_MAX = 10;

/** Communes whose extreme-right vote share is strictly below Max. */
export const voteFilter = {
  id: 'vote',
  label: "Résultat de l'extrême droite aux 1er tour des législatives 2024",
  icon: 'ED',
  iconSvg: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M6 10c2-2 4-2 6 0 2-2 4-2 6 0M6 10c0 3 2 4 4 3l2-2 2 2c2 1 4 0 4-3"/></svg>`,
  description: "Conserver les communes dont le score d’extrême droite est inférieur au maximum choisi.",

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend', `
      <div class="vote-controls">
        <label class="vote-field" for="vote-max-number">
          <span>Maximum extrême droite</span>
          <span class="vote-input-wrap"><input class="vote-number" id="vote-max-number" type="number"
            min="${MINIMUM_MAX}" max="${MAXIMUM_MAX}" step="${MAX_STEP}" value="${DEFAULT_MAX}"
            inputmode="decimal" aria-label="Maximum du score d’extrême droite en pourcent" /><span>%</span></span>
        </label>
        <input class="vote-range" id="vote-max-range" type="range"
          min="${MINIMUM_MAX}" max="${MAXIMUM_MAX}" step="${MAX_STEP}" value="${DEFAULT_MAX}"
          aria-label="Curseur du maximum du score d’extrême droite" />
        <p class="vote-status" role="status" aria-live="polite">Communes avec un score d’extrême droite &lt; ${DEFAULT_MAX} %.</p>
      </div>`);

    const toggle = card.querySelector('.switch input');
    const number = card.querySelector('.vote-number');
    const range = card.querySelector('.vote-range');
    const status = card.querySelector('.vote-status');
    let enabled = false;

    const currentMaximum = () => Number(number.value);
    const validate = () => {
      const value = currentMaximum();
      const valid = Number.isFinite(value) && value >= MINIMUM_MAX && value <= MAXIMUM_MAX;
      number.setCustomValidity(valid ? '' : `Saisissez une valeur entre ${MINIMUM_MAX} et ${MAXIMUM_MAX} %.`);
      if (!valid) status.textContent = `Le maximum doit être compris entre ${MINIMUM_MAX} et ${MAXIMUM_MAX} %.`;
      return valid;
    };
    const publish = () => {
      if (!validate()) return enabled ? false : true;
      const maximum = currentMaximum();
      range.value = String(maximum);
      if (!enabled) {
        status.textContent = `Communes avec un score d’extrême droite < ${maximum} % · critère désactivé`;
        return true;
      }
      criteriaOverlay.stageCriterion('vote', { enabled: true, max: maximum });
      status.textContent = `Modification en attente : score < ${maximum} %.`;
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
          criteriaOverlay.stageCriterion('vote', { enabled: false });
          status.textContent = `Critère d’extrême droite désactivé (seuil ${currentMaximum()} %).`;
          return true;
        }
        if (!validate()) {
          enabled = false;
          toggle.checked = false;
          criteriaOverlay.stageCriterion('vote', { enabled: false });
          return true;
        }
        return publish();
      },
    };
  },
};
