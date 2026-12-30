const APL_MIN = 0;
const APL_MAX = 10;
const APL_STEP = 0.01;
const APL_DEFAULT_MIN = 0;
const APL_DEFAULT_MAX = 10;

/** Communal APL range, with an optional doctors <=62 indicator. */
export const aplFilter = {
  id: 'apl',
  label: 'Accessibilité potentielle localisée (APL)',
  icon: 'APL',
  iconSvg: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-7-4.5-7-11a7 7 0 0 1 14 0c0 6.5-7 11-7 11Z"/><path d="M12 7v8M8 11h8"/></svg>`,
  description: 'Conserver les communes dont l’APL aux médecins généralistes est dans la plage choisie.',

  mount({ card, criteriaOverlay }) {
    card.querySelector('.filter-placeholder').remove();
    card.insertAdjacentHTML('beforeend', `
      <div class="apl-controls">
        <div class="apl-bounds">
          <label class="apl-field" for="apl-min-number">
            <span>Minimum</span>
            <span class="apl-input-wrap"><input class="apl-number" id="apl-min-number" data-bound="min" type="text"
              value="${APL_DEFAULT_MIN}" inputmode="decimal" autocomplete="off" aria-label="APL minimum" /></span>
          </label>
          <label class="apl-field" for="apl-max-number">
            <span>Maximum</span>
            <span class="apl-input-wrap"><input class="apl-number" id="apl-max-number" data-bound="max" type="text"
              value="${APL_DEFAULT_MAX}" inputmode="decimal" autocomplete="off" aria-label="APL maximum" /></span>
          </label>
        </div>
        <input class="apl-range" data-bound="min" type="range" min="${APL_MIN}" max="${APL_MAX}" step="${APL_STEP}" value="${APL_DEFAULT_MIN}" aria-label="Curseur APL minimum" />
        <input class="apl-range" data-bound="max" type="range" min="${APL_MIN}" max="${APL_MAX}" step="${APL_STEP}" value="${APL_DEFAULT_MAX}" aria-label="Curseur APL maximum" />
        <label class="apl-under62-toggle"><input class="apl-under62" type="checkbox" /> <span>Prendre en compte seulement les médecins ≤ 62 ans</span></label>
        <div class="apl-info">
          <span class="apl-info-trigger" tabindex="0" aria-describedby="apl-info-panel">Explication APL <span class="apl-info-icon" aria-hidden="true">i</span></span>
          <span class="apl-info-panel" id="apl-info-panel" role="tooltip">
            <strong>APL : consultations/visites accessibles par habitant standardisé.</strong>
            <span>&lt; 2,5 : Sous-doté · 2,5 à 4 : Moyennement doté · &gt; 4 : Suffisamment doté.</span>
            <span>Le seuil de 62 ans correspond à l’âge légal de la retraite en France.</span>
            <span>Source : Drees, chiffres 2024.</span>
          </span>
        </div>
        <p class="apl-means">Moyenne par habitant : calcul…</p>
        <p class="apl-status" role="status" aria-live="polite">Plage complète : 0–10.</p>
      </div>`);

    const toggle = card.querySelector('.switch input');
    const under62 = card.querySelector('.apl-under62');
    const numbers = [...card.querySelectorAll('.apl-number')];
    const sliders = [...card.querySelectorAll('.apl-range')];
    const status = card.querySelector('.apl-status');
    const means = card.querySelector('.apl-means');
    let enabled = false;
    let timer;

    const formatApl = (value) => new Intl.NumberFormat('fr-FR', {
      maximumFractionDigits: 2,
    }).format(Number(value));
    let meanValues = null;
    const updateMeanLabel = () => {
      if (!meanValues) return;
      const value = under62.checked
        ? meanValues.apl_62_or_less
        : meanValues.apl_generalists;
      means.textContent = `Moyenne par habitant : ${formatApl(value)}`;
    };
    fetch('/data/apl/processed/metadata.json', { cache: 'no-store' })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then((metadata) => {
        const values = metadata.weighted_means?.source_all;
        if (!values) throw new Error('Moyennes absentes');
        meanValues = values;
        updateMeanLabel();
      })
      .catch(() => {
        means.textContent = 'Moyenne par habitant : indisponible';
      });

    const parseAplNumber = (value) => {
      const normalized = String(value).trim().replace(/\s/g, '').replace(/,/g, '.');
      return normalized ? Number(normalized) : Number.NaN;
    };
    const values = () => ({
      minimum: parseAplNumber(card.querySelector('.apl-number[data-bound="min"]').value),
      maximum: parseAplNumber(card.querySelector('.apl-number[data-bound="max"]').value),
    });
    const updateStatus = () => {
      const { minimum, maximum } = values();
      const valid = Number.isFinite(minimum) && Number.isFinite(maximum)
        && minimum >= APL_MIN && maximum <= APL_MAX && minimum <= maximum;
      numbers.forEach((input) => input.setCustomValidity(valid ? '' : 'Saisissez une plage APL entre 0 et 10.'));
      if (!valid) {
        status.textContent = 'La plage APL doit rester comprise entre 0 et 10.';
        return false;
      }
      const label = under62.checked ? 'APL médecins ≤ 62 ans' : 'APL médecins généralistes';
      status.textContent = `${label} : ${minimum}–${maximum}${enabled ? ' · mise à jour des zones…' : ' · critère désactivé'}`;
      return true;
    };
    const publish = () => {
      if (!updateStatus()) return;
      if (!enabled) return;
      const { minimum, maximum } = values();
      criteriaOverlay.setCriterion('apl', {
        enabled: true,
        minimum,
        maximum,
        under62: under62.checked,
      });
    };
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(publish, 500);
    };
    const sync = (source) => {
      const parsed = parseAplNumber(source.value);
      if (Number.isFinite(parsed)) {
        [...numbers, ...sliders]
          .filter((input) => input !== source && input.dataset.bound === source.dataset.bound)
          .forEach((input) => {
            input.value = input.type === 'range'
              ? String(parsed)
              : String(parsed).replace('.', ',');
          });
      }
      schedule();
    };

    numbers.forEach((input) => input.addEventListener('input', () => sync(input)));
    sliders.forEach((input) => input.addEventListener('input', () => sync(input)));
    under62.addEventListener('change', () => {
      updateMeanLabel();
      if (enabled) publish();
      else updateStatus();
    });
    toggle.addEventListener('change', () => {
      enabled = toggle.checked;
      card.classList.toggle('is-active', enabled);
      if (enabled) {
        publish();
      } else {
        criteriaOverlay.setCriterion('apl', { enabled: false });
        updateStatus();
      }
    });
  },
};
