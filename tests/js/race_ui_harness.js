// Harnais node pour tests/test_race_pages.py : charge race-ui.js avec un `window.App` minimal (mêmes
// helpers d'échappement et de LP que app.js), lit une réponse de GET /api/race sur stdin et rend chaque
// morceau de la course. Sortie : un JSON {map, list, steps, stage, standings, legend, points} sur stdout.
// Usage : node race_ui_harness.js <race-ui.js> < race.json
'use strict';
const path = require('path');

const [RACE_UI] = process.argv.slice(2);
if (!RACE_UI) {
  console.error('usage: node race_ui_harness.js <race-ui.js> < race.json');
  process.exit(2);
}

const escapeHtml = (value) => (value === null || value === undefined ? '' : String(value)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'));
const formatLp = (n) => {
  if (n === null || n === undefined || isNaN(n)) return '—';
  n = Math.round(n);
  return n > 0 ? `+${n} LP` : n < 0 ? `−${Math.abs(n)} LP` : '0 LP';
};
global.window = global;
window.App = {
  escapeHtml,
  formatLp,
  lpHtml: (n) => `<span class="lp">${escapeHtml(formatLp(n))}</span>`,
};

require(path.resolve(RACE_UI));

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; });
process.stdin.on('end', () => {
  const race = JSON.parse(input);
  const R = window.RaceUI;
  const focus = R.focusStage(race);
  process.stdout.write(JSON.stringify({
    map: R.routeMap(race),
    list: R.routeList(race),
    steps: R.routeSteps(race),
    stage: R.stageCard(race, focus),
    standings: R.standingsTable(race),
    legend: R.standingsLegend(race),
    points: R.pointsBar(race),
  }) + '\n');
});
