/* Règles (/regles) : la présentation de la course par étapes, alimentée par `/api/race` (villes, dates,
   barème, quêtes et leurs paramètres réels, quota) et `/api/state` (duos, joker, contrôle des rangs).
   Catalogues des missions, des monuments et des fiches malus intégrés à la page (`#regles-catalogue`).
   Les sections sont rendues par `window.RaceSections` (race-sections.js), partagé avec l'accueil.
   En format « classic », la page présente la course comme le format de la prochaine édition. */
(function () {
  'use strict';
  const App = window.App;
  const RaceUI = window.RaceUI;
  const Sections = window.RaceSections;
  const esc = App.escapeHtml;
  const root = document.getElementById('regles-root');
  const catalogue = Sections ? Sections.readCatalogue('regles-catalogue') : {};
  const edition = root ? (parseInt(root.dataset.edition, 10) || null) : null;
  if (Sections && Sections.typography) Sections.typography(root);

  let race = null;
  let state = null;

  const ORDER = ['notice', 'hero', 'oneliner', 'steps', 'points', 'route', 'monuments', 'missions', 'malus', 'counts', 'cta'];

  function render() {
    if (!root || !RaceUI || !Sections) return;
    const data = { race, state, catalogue, page: 'regles', edition };
    root.innerHTML = ORDER.map((name) => Sections.render(name, data)).join('');
  }

  async function load() {
    const results = await Promise.allSettled([App.api('/api/race'), App.api('/api/state')]);
    if (results[0].status === 'fulfilled') race = results[0].value;
    if (results[1].status === 'fulfilled') state = results[1].value;
    if (!race && !state) {
      const reason = results[0].reason || results[1].reason;
      if (root) root.innerHTML = `<div class="empty"><div class="empty-icon">⚠️</div><div class="empty-title">Impossible de charger les règles</div>${esc((reason && reason.message) || '')}<br><button type="button" class="btn mt-sm" onclick="location.reload()">Réessayer</button></div>`;
      return;
    }
    render();
  }

  const reload = App.debounce(load, 800);
  App.connectEvents({
    race_updated: reload,
    stage_started: reload,
    stage_finished: reload,
    monument_conquered: reload,
    challenge_started: reload,
    challenge_finished: reload,
    challenge_reset: reload,
    teams_changed: reload,
    draw_done: reload,
    wheel_done: reload,
  });
  if (RaceUI) RaceUI.startClock(() => race, reload);
  load();
})();
