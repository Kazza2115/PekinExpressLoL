// Harnais node pour tests/test_home_presentation.py : charge race-ui.js puis race-sections.js avec un
// `window.App` minimal (même échappement que app.js), lit sur stdin un JSON
// { race, state, catalogue, page, edition, kickers, maxPlayers, typo? } et rend chaque section de présentation.
// Sortie : un JSON { sections: {nom: html}, title, lead, stats, typo } sur stdout (`typo` : chaque texte
// de `data.typo` passé par RaceSections.typo, la typographie française appliquée au texte affiché).
// Usage : node race_sections_harness.js <race-ui.js> <race-sections.js> < data.json
'use strict';
const path = require('path');

const [RACE_UI, RACE_SECTIONS] = process.argv.slice(2);
if (!RACE_UI || !RACE_SECTIONS) {
  console.error('usage: node race_sections_harness.js <race-ui.js> <race-sections.js> < data.json');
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
  formatDateTime: (iso) => String(iso || ''),
};

require(path.resolve(RACE_UI));
require(path.resolve(RACE_SECTIONS));

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; });
process.stdin.on('end', () => {
  const data = JSON.parse(input);
  const S = window.RaceSections;
  const sections = {};
  S.names.forEach((name) => { sections[name] = S.render(name, data); });
  const ctx = S.context(data);
  process.stdout.write(JSON.stringify({
    sections,
    title: S.title(ctx),
    lead: S.lead(ctx, { malus: true }),
    stats: S.statsHtml(ctx),
    typo: (data.typo || []).map(S.typo),
  }) + '\n');
});
