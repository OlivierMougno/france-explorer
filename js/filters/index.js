import { altitudeFilter } from './altitude.js';
import { railwayFilter } from './railway.js';
import { waterfallFilter } from './waterfall.js';
import { voteFilter } from './vote.js';
import { populationEvolutionFilter } from './population-evolution.js';
import { aplFilter } from './apl.js';
import { precipitationLiquidFilter, precipitationSolidFilter, solarFilter, temperatureFilter } from './weather.js';

// Add new independent criteria here. Each entry describes its own UI and can
// later expose an apply(records, options) function without changing siblings.
export const filterDefinitions = [
  altitudeFilter, railwayFilter, waterfallFilter, voteFilter, populationEvolutionFilter, aplFilter,
  precipitationLiquidFilter, precipitationSolidFilter, solarFilter, temperatureFilter,
];
