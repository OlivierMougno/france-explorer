/** Open a small information popup when the user right-clicks the map. */
export function createPointInspector(map, {
  getWaterfallDescribedOnly = () => true,
  getAplUnder62Only = () => false,
} = {}) {
  const leaflet = window.L;
  const container = map.getContainer();
  let currentPopup = null;
  let currentController = null;
  let requestSequence = 0;

  const preventNativeMenu = (event) => event.preventDefault();
  container.addEventListener('contextmenu', preventNativeMenu);

  const closeInspector = () => {
    requestSequence += 1;
    currentController?.abort();
    currentController = null;
    if (currentPopup) {
      const popup = currentPopup;
      currentPopup = null;
      map.closePopup(popup);
    }
  };

  const isNumber = (value) => value !== null && value !== undefined && Number.isFinite(Number(value));
  const formatNumber = (value, maximumFractionDigits = 2) => {
    if (!isNumber(value)) return 'Non disponible';
    return new Intl.NumberFormat('fr-FR', { maximumFractionDigits }).format(Number(value));
  };
  const formatValue = (value, unit, maximumFractionDigits = 2) => {
    if (!isNumber(value)) return 'Non disponible';
    return `${formatNumber(value, maximumFractionDigits)} ${unit}`;
  };
  const formatDistance = (value) => {
    if (!isNumber(value)) return 'Non disponible';
    const kilometres = Number(value) / 1000;
    return `${formatNumber(kilometres, kilometres < 10 ? 2 : 1)} km`;
  };

  const makeElement = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };

  const addRow = (content, label, value) => {
    const row = makeElement('div', 'point-inspector-row');
    row.append(
      makeElement('span', 'point-inspector-label', label),
      makeElement('span', 'point-inspector-value', value),
    );
    content.append(row);
  };

  const addLine = (content, text) => {
    content.append(makeElement('div', 'point-inspector-line', text));
  };

  const renderPoint = (content, data) => {
    content.replaceChildren();
    content.classList.remove('is-loading', 'is-error');

    if (!data.in_france) {
      content.append(makeElement(
        'p',
        'point-inspector-note point-inspector-warning',
        'Hors France métropolitaine : les données climatiques ne sont pas disponibles.',
      ));
    }

    const communeData = data.commune || {};
    addRow(content, 'Nom de la commune', communeData.nom || 'Non disponible');
    addRow(content, 'Croissance démographique moyenne', formatValue(data.population_growth_pct, '%', 2));
    addRow(
      content,
      data.apl_variable === '62_or_less' ? 'APL médecins ≤ 62 ans' : 'APL médecins généralistes',
      formatNumber(data.apl_value, 2),
    );
    addRow(content, 'Score extrême droite', formatValue(data.extreme_right_pct, '%', 1));
    addRow(content, 'Altitude (pixel 250 m)', formatValue(data.altitude_m, 'm', 1));

    const climateValues = data.climate || {};
    const climateAvailable = climateValues.available === true;
    addRow(content, 'Précipitations liquides', climateAvailable
      ? formatValue(climateValues.precipitation_liquid_mm_per_year, 'mm/an')
      : 'Non disponible');
    addRow(content, 'Précipitations solides (neige)', climateAvailable
      ? formatValue(climateValues.precipitation_solid_mm_per_year, 'mm/an')
      : 'Non disponible');
    addRow(content, 'Rayonnement solaire', climateAvailable
      ? formatValue(climateValues.solar_MJ_m2_per_year, 'MJ/m²/an', 1)
      : 'Non disponible');
    addRow(content, 'Temp maximale 2021–2025', climateAvailable
      ? formatValue(climateValues.temperature_max_2021_2025_C, '°C', 1)
      : 'Non disponible');

    const stationData = data.nearest_station || {};
    const stationName = stationData.name ? ` de ${stationData.name}` : '';
    addLine(content, `Gare${stationName} à ${formatDistance(stationData.distance_m)}`);

    const waterfallData = data.nearest_waterfall || {};
    const waterfallParts = ['Cascade'];
    if (waterfallData.name) waterfallParts.push(waterfallData.name);
    if (isNumber(waterfallData.height_m)) {
      waterfallParts.push(`de ${formatValue(waterfallData.height_m, 'm')}`);
    }
    waterfallParts.push(`à ${formatDistance(waterfallData.distance_m)}`);
    addLine(content, waterfallParts.join(' '));

    content.append(makeElement(
      'p',
      'point-inspector-note',
      "Toutes les distances sont à vol d'oiseau",
    ));
  };

  const positionPopup = (popup, latlng) => {
    const element = popup.getElement();
    if (!element) return;
    const point = map.latLngToContainerPoint(latlng);
    const mapHeight = map.getSize().y || container.clientHeight;
    const height = element.offsetHeight;
    const requiredHeight = height + 28;
    const spaceAbove = point.y;
    const spaceBelow = mapHeight - point.y;
    const placeBelow = spaceAbove < requiredHeight && (spaceBelow >= requiredHeight || spaceBelow > spaceAbove);
    element.classList.toggle('point-inspector-popup--below', placeBelow);
    popup.options.offset = placeBelow ? [0, height + 12] : [0, 7];
    popup.update();
  };

  const openInspector = (event) => {
    if (!event.latlng) return;
    closeInspector();
    const sequence = ++requestSequence;
    const controller = new AbortController();
    currentController = controller;
    const describedOnly = getWaterfallDescribedOnly();
    const aplUnder62 = getAplUnder62Only();
    const url = new URL('/api/point', window.location.href);
    url.searchParams.set('lon', String(event.latlng.lng));
    url.searchParams.set('lat', String(event.latlng.lat));
    url.searchParams.set('waterfall_described', describedOnly ? '1' : '0');
    url.searchParams.set('apl_under62', aplUnder62 ? '1' : '0');

    const content = makeElement('div', 'point-inspector is-loading', 'Calcul des données…');
    content.setAttribute('role', 'status');
    const popup = leaflet.popup({
      className: 'point-inspector-popup',
      closeButton: true,
      autoPan: false,
      maxWidth: 320,
      minWidth: 250,
    }).setLatLng(event.latlng).setContent(content).openOn(map);
    currentPopup = popup;
    positionPopup(popup, event.latlng);
    popup.on('remove', () => {
      if (currentPopup === popup) {
        currentPopup = null;
        currentController = null;
        controller.abort();
      }
    });

    fetch(url, { signal: controller.signal })
      .then(async (response) => {
        const payload = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(payload?.error || `HTTP ${response.status}`);
        }
        if (!payload || typeof payload !== 'object') {
          throw new Error('réponse serveur invalide');
        }
        return payload;
      })
      .then((data) => {
        if (sequence !== requestSequence || controller.signal.aborted) return;
        renderPoint(content, data);
        positionPopup(popup, event.latlng);
      })
      .catch((error) => {
        if (error.name === 'AbortError' || sequence !== requestSequence) return;
        content.replaceChildren();
        content.classList.remove('is-loading');
        content.classList.add('is-error');
        content.textContent = `Impossible de calculer les données : ${error.message}`;
        positionPopup(popup, event.latlng);
      });
  };

  map.on('contextmenu', openInspector);
  map.on('click movestart zoomstart', closeInspector);

  return { close: closeInspector };
}
