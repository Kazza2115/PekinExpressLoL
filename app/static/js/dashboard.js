/* Classement : duos, tableau joueurs, graphe LP, feed, panneau live. SSE + fallback 60 s.
   Format « race » : en haut, la course (carte de la route, étape en cours ou à venir, classement
   général par points, barème) rendue par `RaceUI` (race-ui.js) depuis `/api/race`. */
(function () {
  'use strict';
  const App = window.App;
  const { $, $$, api, toast, escapeHtml: esc, avatar } = App;

  const els = {
    name: $('#dash-name'),
    status: $('#dash-status'),
    updated: $('#dash-updated'),
    day: $('#dash-day'),
    actions: $('#dash-actions'),
    teamsGrid: $('#teams-grid'),
    playersBody: $('#players-body'),
    feed: $('#feed'),
    liveList: $('#live-list'),
    liveBadge: $('#live-badge'),
    liveStage: $('#live-stage'),
    liveBoards: $('#live-boards'),
    liveStageHint: $('#live-stage-hint'),
    legend: $('#lp-legend'),
    chartEmpty: $('#chart-empty'),
    chartHint: $('#chart-hint'),
    chartCanvas: $('#lp-chart'),
    topRanks: $('#top-ranks-list'),
    raceTop: $('#race-top'),
    raceMap: $('#race-map'),
    raceSteps: $('#race-steps'),
    raceStage: $('#race-stage'),
    raceStandings: $('#race-standings'),
    raceLegend: $('#race-legend'),
    racePoints: $('#race-points'),
    raceRouteHint: $('#race-route-hint'),
    teamsHead: $('#teams-head'),
  };
  const RaceUI = window.RaceUI || null;

  let leaderboard = null;
  let history = null;
  let feed = null;
  let live = null;
  let rankings = null;
  let sortKey = 'lp_net';
  let lastUpdated = null;
  let chart = null;
  let gamesPerDay = App.gamesPerDay;
  let race = null; // GET /api/race (format « race » seulement)
  let raceFormatUsed = null; // format pour lequel la course a été chargée
  const initialFormat = document.body.dataset.format || 'classic';

  /* Format du challenge : celui du classement chargé, sinon celui de la page (gabarit). */
  function currentFormat() {
    return (leaderboard && leaderboard.challenge && leaderboard.challenge.format) || initialFormat;
  }
  const isRace = () => currentFormat() === 'race' && !!RaceUI;

  /* ------------------------------------------------------------------ */
  /* Chargement                                                           */
  /* ------------------------------------------------------------------ */
  async function loadLeaderboard() {
    leaderboard = await api(`/api/leaderboard?sort=${encodeURIComponent(sortKey)}`);
    if (leaderboard && leaderboard.challenge && leaderboard.challenge.games_per_day) gamesPerDay = leaderboard.challenge.games_per_day;
    renderHeader();
    renderTeams();
    renderPlayers();
    // Format changé (Admin → Course) : la course suit
    if (currentFormat() !== raceFormatUsed) loadRace().catch((e) => console.warn(e));
  }
  async function loadRace() {
    const format = currentFormat();
    raceFormatUsed = format;
    race = format === 'race' && RaceUI ? await api('/api/race') : null;
    renderRace();
    if (leaderboard) renderHeader();
  }
  async function loadHistory() {
    history = await api('/api/lp-history');
    renderChart();
  }
  async function loadFeed() {
    feed = await api('/api/feed?limit=30');
    renderFeed();
  }
  async function loadLive() {
    live = await api('/api/live');
    App.setLive(live); // bandeau, compteur, fenêtres ouvertes → puis `pekin:live` redessine la scène
    renderLive();
  }

  async function loadRanks() {
    if (!els.topRanks) return;
    rankings = await api('/api/rankings');
    renderTopRanks();
  }

  async function loadAll() {
    const results = await Promise.allSettled([loadLeaderboard(), loadRace(), loadHistory(), loadFeed(), loadLive(), loadRanks()]);
    const failed = results.filter((r) => r.status === 'rejected');
    if (failed.length) {
      els.updated.classList.add('is-offline');
      els.updated.textContent = 'Hors ligne';
      toast(failed[0].reason && failed[0].reason.message ? failed[0].reason.message : 'Erreur de chargement', { type: 'error' });
      if (!leaderboard) {
        els.teamsGrid.innerHTML = `<div class="empty" style="grid-column:1/-1"><div class="empty-icon">⚠️</div><div class="empty-title">Impossible de charger le classement</div>${esc(failed[0].reason && failed[0].reason.message)}<br><button type="button" class="btn mt-sm" onclick="location.reload()">Réessayer</button></div>`;
        els.playersBody.innerHTML = '<tr><td colspan="9" class="muted center">—</td></tr>';
      }
    } else {
      lastUpdated = Date.now();
      els.updated.classList.remove('is-offline');
      tickUpdated();
    }
  }

  /* ------------------------------------------------------------------ */
  /* En-tête                                                              */
  /* ------------------------------------------------------------------ */
  function renderHeader() {
    const c = leaderboard.challenge || {};
    els.name.textContent = c.name || 'Pékin Express LoL';
    els.status.innerHTML = App.statusChip(c.status, c.start_at);
    if (isRace() && race && race.format === 'race') {
      els.day.textContent = raceDayText();
    } else if (c.status === 'running' && c.end_at && Date.now() >= Date.parse(c.end_at)) {
      els.day.textContent = 'Fin atteinte · classement en cours de finalisation';
    } else if (c.status === 'running' && c.start_at) {
      // Jours du calendrier de Paris (le quota de 10 parties repart à minuit, heure de Paris)
      const parisDay = (ms) => Date.parse(`${new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Paris' }).format(new Date(ms))}T00:00:00Z`);
      const day = Date.now() >= Date.parse(c.start_at) ? Math.round((parisDay(Date.now()) - parisDay(Date.parse(c.start_at))) / 86400000) + 1 : 0;
      els.day.textContent = day >= 1 ? `Jour ${day} · objectif ${gamesPerDay} games par joueur` : `Objectif ${gamesPerDay} games par jour`;
    } else if (c.status === 'finished') {
      els.day.textContent = c.end_at ? `Terminé ${App.formatDateTime(c.end_at)}` : 'Terminé';
    } else {
      els.day.textContent = `Objectif ${gamesPerDay} games par jour et par joueur`;
    }
    const rules = isRace() ? '<a class="btn" href="/regles">📜 Les règles</a>' : '';
    if (c.status === 'registration') {
      els.actions.innerHTML = `${rules}<a class="btn" href="/">Inscriptions</a><a class="btn btn-primary" href="/duos">🤝 Voir les duos</a>`;
    } else if (c.status === 'drawn') {
      els.actions.innerHTML = `${rules}<a class="btn" href="/duos">🤝 Voir les duos</a><a class="btn btn-primary" href="/admin" title="Réservé à l’organisateur">🚀 Démarrer le challenge</a>`;
    } else {
      els.actions.innerHTML = `${rules}<a class="btn" href="/duos">🤝 Voir les duos</a>`;
    }
  }

  /* Sous-titre en format « race » : étape en cours, sinon la prochaine, sinon la fin. */
  function raceDayText() {
    const stages = race.stages || [];
    const quota = race.games_per_stage ? ` · ${race.games_per_stage} parties par duo et par étape` : '';
    if (!stages.length) return 'Course par étapes · aucune étape planifiée';
    const current = RaceUI.stageByNumber(race, race.current_stage);
    if (current) {
      return current.status === 'live'
        ? `Étape ${current.number}/${stages.length} · ${current.city}${quota}`
        : `Étape ${current.number}/${stages.length} · ${current.city} · résultats provisoires`;
    }
    const next = RaceUI.stageByNumber(race, race.next_stage);
    if (next) return `Prochaine étape : ${next.city} · ${RaceUI.whenLabel(next.starts_at)}${quota}`;
    if (stages.every((s) => s.status === 'final')) return `Course terminée · ${stages.length} étapes`;
    return `Course par étapes · ${stages.length} étapes${quota}`;
  }

  /* ------------------------------------------------------------------ */
  /* La course (format « race »)                                          */
  /* ------------------------------------------------------------------ */
  function renderRace() {
    const on = !!(race && race.format === 'race' && RaceUI);
    if (els.raceTop) els.raceTop.hidden = !on;
    if (els.teamsHead) els.teamsHead.hidden = !on;
    if (!on || !els.raceTop) return;
    const stages = race.stages || [];
    const done = stages.filter(RaceUI.isDone).length;
    els.raceRouteHint.textContent = stages.length ? `Étapes courues : ${done}/${stages.length}` : '';
    els.raceMap.innerHTML = RaceUI.routeMap(race);
    els.raceSteps.innerHTML = RaceUI.routeList(race) || '<div class="empty rs-empty"><div class="empty-title">Aucune étape</div>L’organisateur prépare la route dans <a href="/admin">Admin → Course</a>.</div>';
    const focus = RaceUI.focusStage(race);
    els.raceStage.innerHTML = focus
      ? RaceUI.stageCard(race, focus)
      : '<div class="empty rs-empty"><div class="empty-icon">🗺️</div><div class="empty-title">La route n’est pas encore tracée</div>Les étapes apparaîtront ici dès que l’organisateur les aura planifiées. <a href="/regles">Lire les règles →</a></div>';
    els.raceStandings.innerHTML = RaceUI.standingsTable(race);
    els.raceLegend.innerHTML = stages.length ? RaceUI.standingsLegend(race) : '';
    els.racePoints.innerHTML = RaceUI.pointsBar(race);
  }

  function tickUpdated() {
    if (!lastUpdated) return;
    const s = Math.round((Date.now() - lastUpdated) / 1000);
    els.updated.textContent = s < 5 ? "Mis à jour à l'instant" : `Mis à jour il y a ${s < 60 ? s + ' s' : App.timeAgoSeconds(s).replace('il y a ', '')}`;
  }

  /* ------------------------------------------------------------------ */
  /* Duos                                                                 */
  /* ------------------------------------------------------------------ */
  function liveBadgeHtml(liveInfo, playerId) {
    return App.liveBadgeHtml(liveInfo, { playerId });
  }

  function playerRowHtml(p, color) {
    const today = p.games_today || 0;
    const limit = p.games_limit_today || p.games_limit || gamesPerDay;
    const pct = Math.min(100, Math.round((today / Math.max(1, limit)) * 100));
    const rankColor = p.rank_color || App.rankColor(p.tier);
    return `<div class="team-player${p.live ? ' is-live' : ''}">
      <div class="tp-row">
        ${avatar({ name: p.display_name, src: p.icon_url, color, size: 'sm', className: p.live ? 'is-live' : '' })}
        <div class="grow truncate"><div class="tp-line"><a class="tp-name" href="/player/${p.player_id}">${esc(p.display_name)}</a>${p.top_champion ? App.champIcon({ name: p.top_champion, src: p.top_champion_icon_url, size: 'xs', className: 'tp-champ', title: `Champion favori : ${p.top_champion} · ${p.top_champion_games || 0} ${p.top_champion_games > 1 ? 'parties' : 'partie'}` }) : ''}</div>
          <div class="tp-rank rank" style="--rank-color:${esc(rankColor)}">${App.rankEmblem(p.rank_emblem_url, 'sm', App.tierName(p.tier))}${esc(p.rank_label || App.formatRank(p.tier, p.rank, p.lp))}</div></div>
        ${App.lpHtml(p.lp_net, 'tp-lp')}
      </div>
      <div class="tp-today"><span>${isRace() ? 'étape' : "aujourd'hui"} ${today}/${limit}${p.games_today_over_quota ? ` · <span class="lp-neg" title="Parties au-delà du quota : elles ne comptent pas">+${p.games_today_over_quota} hors quota</span>` : ''}</span><div class="progress ${today >= limit ? 'done' : ''}"><span style="width:${pct}%"></span></div></div>
      ${p.live ? liveBadgeHtml(p.live, p.player_id) : ''}
    </div>`;
  }

  function renderTeams() {
    const teams = (leaderboard.teams || []).slice().sort((a, b) => (a.position || 99) - (b.position || 99));
    if (!teams.length) {
      const status = leaderboard.challenge && leaderboard.challenge.status;
      els.teamsGrid.innerHTML = `<div class="empty" style="grid-column:1/-1"><div class="empty-icon">🤝</div><div class="empty-title">Aucun duo pour l'instant</div>${status === 'running' || status === 'finished' ? 'Les duos apparaîtront ici.' : 'L\'organisateur compose les duos dans <a href="/admin#duos">Admin → Duos</a>.'}<br><a class="btn btn-primary" href="/duos">Voir les duos</a></div>`;
      return;
    }
    const racing = isRace();
    els.teamsGrid.innerHTML = teams.map((t) => {
      const wr = App.formatPct(t.winrate);
      const big = racing
        ? `<div class="team-lp is-points" title="Points au classement général${t.race_provisional ? ' (provisoires)' : ''}">${esc(String(t.race_points || 0))}<small>pts</small></div>`
        : `<div class="team-lp ${App.lpClass(t.lp_net)}">${esc(App.formatLp(t.lp_net).replace(' LP', ''))}<small>LP</small></div>`;
      const record = racing
        ? `<div class="team-record is-race"><span title="LP gagnés en duo sur les parties comptées">${App.lpHtml(t.lp_net)}</span><span><strong>${t.wins}</strong> V – <strong>${t.losses}</strong> D</span>${t.race_stages_won ? `<span><strong>${t.race_stages_won}</strong> ${t.race_stages_won > 1 ? 'étapes gagnées' : 'étape gagnée'}</span>` : ''}</div>`
        : `<div class="team-record"><span><strong>${t.wins}</strong> V – <strong>${t.losses}</strong> D</span><span>${wr === '—' ? 'Pas de partie' : `<strong>${wr}</strong> winrate`}</span><span><strong>${t.games}</strong> ${t.games > 1 ? 'parties' : 'partie'}</span></div>`;
      return `<article class="card team-card is-link pos-${t.position}${t.live_count ? ' is-live' : ''}" style="--team-color:${esc(t.color)}" data-href="/duos#duo-${t.team_id}" tabindex="0" role="link" aria-label="${esc(t.name)} : voir les stats du duo">
        <div class="team-head"><span class="pos-badge pos-${t.position}">${t.position}</span><span class="team-name truncate">${esc(t.name)}</span>${t.live_count ? `<span class="badge-live" title="${t.live_count} en partie"><span class="dot"></span>${t.live_count}</span>` : ''}${t.joker_today ? `<span class="chip chip-gold team-joker" title="Joker actif aujourd'hui : ${gamesPerDay + (t.joker_extra_games || 0)} parties comptées">🃏</span>` : ''}<span class="team-more" aria-hidden="true" title="Voir le détail du duo">→</span></div>
        ${big}
        ${record}
        <div class="team-players">${(t.players || []).map((p) => playerRowHtml(p, t.color)).join('')}</div>
      </article>`;
    }).join('');
  }

  /* Clic (ou Entrée) sur une carte de duo → page Duos, sauf sur un lien interne (fiche joueur). */
  function cardNavigate(e) {
    const card = e.target.closest('.team-card[data-href]');
    if (!card || e.target.closest('a, button')) return;
    if (e.type === 'keydown' && e.key !== 'Enter') return;
    window.location.href = card.dataset.href;
  }
  els.teamsGrid.addEventListener('click', cardNavigate);
  els.teamsGrid.addEventListener('keydown', cardNavigate);

  /* ------------------------------------------------------------------ */
  /* Tableau joueurs                                                      */
  /* ------------------------------------------------------------------ */
  function sortPlayers(players) {
    const val = (p) => {
      switch (sortKey) {
        case 'winrate': return p.winrate === null || p.winrate === undefined ? -1 : p.winrate;
        case 'games': return p.games || 0;
        case 'kda': return p.avg_kda === null || p.avg_kda === undefined ? -1 : p.avg_kda;
        default: return p.lp_net || 0;
      }
    };
    return players.slice().sort((a, b) => val(b) - val(a) || (b.lp_net || 0) - (a.lp_net || 0) || (b.games || 0) - (a.games || 0));
  }

  function teamOf(teamId) {
    return (leaderboard.teams || []).find((t) => t.team_id === teamId);
  }

  function renderPlayers() {
    const players = sortPlayers(leaderboard.players || []);
    $$('#players-table th.sortable').forEach((th) => th.classList.toggle('is-active', th.dataset.sort === sortKey));
    if (!players.length) {
      els.playersBody.innerHTML = '<tr><td colspan="9"><div class="empty" style="border:0"><div class="empty-title">Aucun joueur inscrit</div><a class="btn btn-primary" href="/">Inscrire les joueurs</a></div></td></tr>';
      return;
    }
    const racing = isRace();
    els.playersBody.innerHTML = players.map((p, i) => {
      const team = teamOf(p.team_id);
      const color = team ? team.color : (p.rank_color || App.rankColor(p.tier));
      const streak = p.streak && p.streak !== '—' ? `<span class="chip ${p.streak.startsWith('W') ? 'chip-green' : 'chip-red'}">${esc(p.streak)}${p.hot_streak ? ' 🔥' : ''}</span>` : '<span class="muted">—</span>';
      return `<tr class="${p.active === false ? 'is-stale' : ''}${p.live ? ' is-live' : ''}">
        <td class="muted tnum">${i + 1}</td>
        <td><div class="cell-player">${avatar({ name: p.display_name, src: p.icon_url, color, size: 'sm', className: p.live ? 'is-live' : '' })}<a href="/player/${p.player_id}">${esc(p.display_name)}</a>${p.top_champion ? App.champIcon({ name: p.top_champion, src: p.top_champion_icon_url, size: 'sm', title: `Champion favori : ${p.top_champion} · ${p.top_champion_games || 0} ${p.top_champion_games > 1 ? 'parties' : 'partie'}` }) : ''}${team ? `<span class="chip chip-team" style="--team-color:${esc(team.color)}" title="${esc(team.name)}"><span class="swatch"></span>${esc(team.name.replace(/^Duo\s+/i, ''))}</span>` : ''}${p.live ? App.liveBadgeHtml(p.live, { compact: true, playerId: p.player_id }) : ''}</div></td>
        <td><span class="cell-rank">${App.rankEmblem(p.rank_crest_url, 'sm', App.tierName(p.tier))}<span class="rank" style="--rank-color:${esc(p.rank_color || App.rankColor(p.tier))}">${esc(p.rank_label || App.formatRank(p.tier, p.rank, p.lp))}</span></span></td>
        <td class="num">${App.lpHtml(p.lp_net)}</td>
        <td class="num">${p.games || 0}<span class="muted"> · ${p.games_today || 0}/${p.games_limit_today || p.games_limit || gamesPerDay} ${racing ? 'étape' : 'auj.'}</span></td>
        <td class="num"><span class="lp-pos">${p.wins || 0}</span> – <span class="lp-neg">${p.losses || 0}</span></td>
        <td class="num">${App.formatPct(p.winrate)}</td>
        <td class="num">${p.avg_kda === null || p.avg_kda === undefined ? '—' : Number(p.avg_kda).toFixed(2)}</td>
        <td class="num">${streak}</td>
      </tr>`;
    }).join('');
  }

  $$('#players-table th.sortable').forEach((th) => {
    th.addEventListener('click', () => {
      sortKey = th.dataset.sort;
      if (leaderboard) renderPlayers();
    });
  });

  /* ------------------------------------------------------------------ */
  /* Graphe LP (Chart.js, axe x linéaire sur timestamps)                  */
  /* ------------------------------------------------------------------ */
  const hidden = new Set(); // player_id masqués via la légende

  function tickTime(v, range) {
    const d = new Date(v);
    if (isNaN(d.getTime())) return '';
    if (range > 2 * 86400000) return d.toLocaleDateString('fr-FR', { weekday: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
    return d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
  }

  function buildDatasets() {
    const series = (history && history.series) || [];
    const seenTeam = {};
    return series.map((s) => {
      const key = s.team_id === null || s.team_id === undefined ? `p${s.player_id}` : `t${s.team_id}`;
      const nth = (seenTeam[key] = (seenTeam[key] || 0) + 1);
      const color = s.color || App.rankColor(null);
      const points = (s.points || []).map((pt) => ({ x: Date.parse(pt.t), y: pt.absolute_lp, tier: pt.tier, rank: pt.rank, lp: pt.lp })).filter((pt) => !isNaN(pt.x) && pt.y !== null && pt.y !== undefined);
      return {
        label: s.display_name,
        playerId: s.player_id,
        data: points,
        borderColor: color,
        backgroundColor: color,
        borderWidth: 2,
        borderDash: nth > 1 ? [6, 4] : [],
        pointRadius: points.length > 60 ? 0 : 2.5,
        pointHoverRadius: 5,
        pointBorderColor: '#121722',
        pointBorderWidth: 2,
        tension: 0.15,
        stepped: false,
        spanGaps: true,
        hidden: hidden.has(s.player_id),
      };
    });
  }

  function renderLegend(datasets) {
    els.legend.innerHTML = datasets.map((d) => `<button type="button" class="${d.hidden ? 'is-off' : ''}" data-player="${d.playerId}" style="--key-color:${esc(d.borderColor)}"><span class="key ${d.borderDash.length ? 'dashed' : ''}"></span>${esc(d.label)}</button>`).join('');
    $$('button', els.legend).forEach((b) => b.addEventListener('click', () => {
      const id = parseInt(b.dataset.player, 10);
      if (hidden.has(id)) hidden.delete(id); else hidden.add(id);
      b.classList.toggle('is-off', hidden.has(id));
      if (chart) {
        chart.data.datasets.forEach((d) => { d.hidden = hidden.has(d.playerId); });
        chart.update();
      }
    }));
  }

  function renderChart() {
    const datasets = buildDatasets();
    const hasData = datasets.some((d) => d.data.length > 0);
    if (!hasData || typeof window.Chart === 'undefined') {
      els.chartEmpty.hidden = false;
      els.chartEmpty.innerHTML = typeof window.Chart === 'undefined'
        ? '<div class="empty-title">Graphe indisponible</div>La bibliothèque de graphes n\'a pas pu être chargée.'
        : '<div class="empty-icon">📈</div><div class="empty-title">Pas encore de données</div>Les LP apparaîtront dès les premières parties.';
      els.chartCanvas.parentElement.hidden = true;
      els.legend.innerHTML = '';
      if (chart) { chart.destroy(); chart = null; }
      return;
    }
    els.chartEmpty.hidden = true;
    els.chartCanvas.parentElement.hidden = false;
    renderLegend(datasets);
    els.chartHint.textContent = 'LP absolus · trait pointillé = 2ᵉ joueur du duo';

    const xs = datasets.flatMap((d) => d.data.map((p) => p.x));
    const range = Math.max(...xs) - Math.min(...xs);

    if (chart) {
      chart.data.datasets = datasets;
      chart.options.scales.x.ticks.callback = (v) => tickTime(v, range);
      chart.update('none');
      return;
    }
    chart = new window.Chart(els.chartCanvas.getContext('2d'), {
      type: 'line',
      data: { datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: App.reducedMotion ? false : { duration: 300 },
        interaction: { mode: 'nearest', axis: 'x', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: '#1d2434',
            titleColor: '#e6e9ef',
            bodyColor: '#e6e9ef',
            borderColor: 'rgba(255,255,255,0.12)',
            borderWidth: 1,
            padding: 10,
            displayColors: true,
            boxPadding: 4,
            callbacks: {
              title: (items) => (items.length ? App.formatDateTime(items[0].parsed.x) : ''),
              label: (item) => {
                const raw = item.raw || {};
                const rank = raw.tier ? App.formatRank(raw.tier, raw.rank, raw.lp) : App.rankFromAbsolute(item.parsed.y);
                return ` ${item.dataset.label} · ${rank}`;
              },
            },
          },
        },
        scales: {
          x: {
            type: 'linear',
            grid: { color: 'rgba(255,255,255,0.05)', drawTicks: false },
            border: { color: 'rgba(255,255,255,0.08)' },
            ticks: { color: '#8b93a7', maxTicksLimit: 8, maxRotation: 0, autoSkip: true, padding: 8, callback: (v) => tickTime(v, range), font: { size: 11 } },
          },
          y: {
            grid: { color: 'rgba(255,255,255,0.05)', drawTicks: false },
            border: { color: 'rgba(255,255,255,0.08)' },
            ticks: { color: '#8b93a7', maxTicksLimit: 7, padding: 8, callback: (v) => App.rankFromAbsolute(v), font: { size: 11 } },
          },
        },
      },
    });
  }

  /* ------------------------------------------------------------------ */
  /* Feed                                                                 */
  /* ------------------------------------------------------------------ */
  function renderFeed() {
    const items = (feed && feed.items) || [];
    if (!items.length) {
      els.feed.innerHTML = '<div class="empty" style="border:0;padding:24px 0"><div class="empty-icon">🕹️</div><div class="empty-title">Pas encore de partie enregistrée</div>Les parties classées apparaîtront ici dès qu\'elles seront terminées.</div>';
      return;
    }
    els.feed.innerHTML = items.map((m) => {
      const ago = m.ago_s !== undefined && m.ago_s !== null ? App.timeAgoSeconds(m.ago_s) : App.timeAgo(m.game_start);
      const kda = `${m.kills}/${m.deaths}/${m.assists}`;
      const hasItems = Array.isArray(m.item_urls) && m.item_urls.some(Boolean);
      const rc = m.race || null; // format « race » : la partie compte-t-elle pour la course ?
      const stageTag = rc && rc.counted && rc.stage ? `<span class="feed-stage" title="${esc(rc.detail || '')}">🏁 Étape ${esc(String(rc.stage))}</span>` : '';
      const lpCell = m.is_remake ? '<span class="chip">Remake</span>'
        : rc && !rc.counted ? `<span class="chip feed-race-chip${rc.reason === 'over_quota' ? ' chip-red' : ''}" title="${esc(`${rc.detail || 'Ne compte pas pour la course.'} (${App.formatLp(m.lp_change)})`)}">${esc(capitalize(rc.label || 'ne compte pas'))}</span>`
          : !rc && m.outside_window ? `<span class="chip" title="Partie terminée hors des heures du challenge : ne compte pas (${esc(App.formatLp(m.lp_change))})">Hors délai</span>`
            : !rc && m.over_quota ? `<span class="chip chip-red" title="Au-delà des parties autorisées ce jour-là : ne compte pas (${esc(App.formatLp(m.lp_change))})">Hors quota</span>`
              : `${App.lpHtml(m.lp_change)}${m.lp_bonus > 0 ? `<span class="chip chip-gold feed-double" title="Double LP (Aegis of Valor) : ${esc(String(m.lp_bonus))} LP bonus retirés des LP nets">⚡ x2</span>` : ''}`;
      return `<div class="feed-item ${m.is_remake ? 'is-remake' : ''}">
        ${App.champIcon({ name: m.champion_name || '?', src: m.champion_icon_url, size: 'md', level: m.champ_level, title: m.champion_name })}
        <div class="feed-main">
          <div class="feed-line"><a class="feed-name" href="/player/${m.player_id}">${esc(m.display_name)}</a>${m.team_color ? `<span class="swatch" style="--team-color:${esc(m.team_color)}"></span>` : ''}<span class="wl-pill ${m.is_remake ? 'remake' : m.win ? 'win' : 'loss'}">${m.is_remake ? 'R' : m.win ? 'V' : 'D'}</span></div>
          <div class="feed-sub"><span>${esc(m.champion_name || '')}</span>${m.position ? App.posIcon(m.position_icon_url, m.position) : ''}<span class="tnum">${kda}</span><span>${App.formatDuration(m.game_duration)}</span>${m.surrendered && !m.is_remake ? (m.win ? '<span class="feed-ff is-win" title="L\'équipe adverse a abandonné : victoire, pas comptée comme abandon">🏳️ abandon adverse</span>' : '<span class="feed-ff" title="Son équipe a abandonné (/ff)">🏳️ abandon</span>') : ''}${m.queue && m.queue !== 'SOLO' ? `<span>${esc(App.queueLabel(m.queue))}</span>` : ''}${stageTag}</div>
          ${hasItems ? `<div class="feed-items">${App.itemRow(m.item_urls, { size: 'sm' })}</div>` : ''}
        </div>
        <div class="feed-lp">${lpCell}<span class="ago">${esc(ago)}</span>${m.match_id ? `<button type="button" class="feed-detail" data-match="${esc(m.match_id)}" data-player="${m.player_id}" title="Tableau des scores de la partie (10 joueurs)">📊 Tableau</button>` : ''}</div>
      </div>`;
    }).join('');
  }

  function capitalize(text) {
    const t = String(text || '');
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : t;
  }

  /* ------------------------------------------------------------------ */
  /* Live                                                                 */
  /* ------------------------------------------------------------------ */
  function renderLive() {
    const items = (live && live.live) || [];
    els.liveBadge.hidden = !items.length;
    if (!items.length) {
      els.liveList.innerHTML = '<div class="empty" style="border:0;padding:20px 0"><div class="empty-icon">💤</div><div class="empty-title">Personne en game</div>Tu seras prévenu dès qu\'un joueur lance une partie.</div>';
      return;
    }
    els.liveList.innerHTML = items.map((l) => {
      const start = l.game_start ? Date.parse(l.game_start) : NaN;
      const startMs = !isNaN(start) && start > 0 ? start : Date.now() - (l.elapsed_s || 0) * 1000;
      return `<div class="live-item is-action" data-live-game="${esc(l.game_id)}" data-live-player="${esc(l.player_id)}" role="button" tabindex="0" title="Voir la partie en direct" style="--team-color:${esc(l.team_color || '#f05a5a')}">
        ${App.loadingArt({ name: l.champion_name || '?', src: l.champion_loading_url, iconSrc: l.champion_icon_url, title: l.champion_name })}
        <div class="live-main truncate">
          <div class="live-name"><a href="/player/${l.player_id}" style="color:inherit">${esc(l.display_name)}</a>${l.team_name ? ` <span class="chip chip-team" style="--team-color:${esc(l.team_color || '#e5b64d')}"><span class="swatch"></span>${esc(l.team_name)}</span>` : ''}</div>
          <div class="live-sub">${esc(l.champion_name || 'Champion inconnu')} · ${esc(App.queueLabel(l.queue_id, l.game_mode))}</div>
        </div>
        <div class="live-time" data-elapsed-start="${startMs}">${App.formatDuration(l.elapsed_s || 0)}</div>
      </div>`;
    }).join('');
  }

  /* Scène « En direct » en haut du classement. Jusqu'à 2 parties : tableaux complets. Au-delà :
     une carte compacte par partie (qui, champions, durée), dépliable, pour que le classement reste
     visible même quand les 8 joueurs sont en game. Chaque carte n'est redessinée que si sa partie
     (ou son état plié/déplié) change ; les durées défilent toutes seules. */
  const FULL_BOARDS_MAX = 2;
  const stageSigs = new Map();
  const stageOpen = new Map(); // game_id → choix de l'utilisateur (déplié ou non)
  function isOpen(gameId, count) {
    const key = String(gameId);
    return stageOpen.has(key) ? stageOpen.get(key) : count <= FULL_BOARDS_MAX;
  }
  function summaryHtml(g, open) {
    const cps = g.challenge_players || [];
    const rows = (g.teams || []).flatMap((t) => t.players || []);
    const icons = cps.map((cp) => {
      const row = rows.find((p) => p.player_id === cp.player_id);
      return App.champIcon({ name: cp.champion_name || '?', src: row && row.champion_icon_url, size: 'sm', title: `${cp.display_name} · ${cp.champion_name || ''}` });
    }).join('');
    const startMs = App.liveStartMs(g);
    return `<div class="lb-summary">
      <span class="lb-summary-icons">${icons}</span>
      <span class="lb-summary-main"><span class="lb-title">${App.liveTitle(g)}</span>
        <span class="lb-summary-sub"><span class="badge-live"><span class="dot"></span>En direct</span> ${esc(g.queue_label || App.queueLabel(g.queue_id, g.game_mode))} · <span class="tnum lb-time" data-elapsed-start="${startMs}">${App.formatDuration((Date.now() - startMs) / 1000)}</span></span></span>
      <button type="button" class="btn btn-sm${open ? ' btn-ghost' : ''}" data-live-toggle="${esc(g.game_id)}" aria-expanded="${open}">${open ? 'Réduire' : 'Voir le tableau'}</button>
    </div>`;
  }
  function renderLiveStage() {
    if (!els.liveStage || !els.liveBoards) return;
    const games = App.live.games || [];
    els.liveStage.hidden = !games.length;
    if (els.liveStageHint) {
      const n = App.live.items.length;
      els.liveStageHint.textContent = games.length ? `${n} joueur${n > 1 ? 's' : ''} en partie` : '';
    }
    const many = games.length > FULL_BOARDS_MAX;
    const keep = new Set();
    games.forEach((g, index) => {
      const id = `live-game-${g.game_id}`;
      keep.add(id);
      const open = isOpen(g.game_id, games.length);
      const sig = JSON.stringify([open, many, g.game_start, g.loading, g.challenge_players, (g.teams || []).map((t) => (t.players || []).map((p) => [p.champion_id, p.rank_label]))]);
      let card = document.getElementById(id);
      if (!card) {
        card = document.createElement('article');
        card.id = id;
        els.liveBoards.appendChild(card);
      }
      card.className = `card lb-card is-live${open ? ' is-open' : ' is-compact'}`;
      const color = ((g.challenge_players || [])[0] || {}).team_color;
      if (color) card.style.setProperty('--team-color', color);
      if (stageSigs.get(id) !== sig) {
        stageSigs.set(id, sig);
        card.innerHTML = open
          ? `${App.liveBoardHtml(g)}${many ? `<div class="lb-foot"><button type="button" class="btn btn-ghost btn-sm" data-live-toggle="${esc(g.game_id)}" aria-expanded="true">Réduire</button></div>` : ''}`
          : summaryHtml(g, false);
      }
      if (els.liveBoards.children[index] !== card) els.liveBoards.insertBefore(card, els.liveBoards.children[index] || null);
    });
    Array.from(els.liveBoards.children).forEach((card) => {
      if (!keep.has(card.id)) { stageSigs.delete(card.id); card.remove(); }
    });
    Array.from(stageOpen.keys()).forEach((key) => { if (!keep.has(`live-game-${key}`)) stageOpen.delete(key); });
  }
  document.addEventListener('pekin:live', renderLiveStage);
  els.liveBoards.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-live-toggle]');
    if (!btn) return;
    const key = btn.dataset.liveToggle;
    stageOpen.set(key, !isOpen(key, (App.live.games || []).length));
    renderLiveStage();
    const card = document.getElementById(`live-game-${key}`);
    const again = card && card.querySelector('[data-live-toggle]');
    if (again) again.focus();
  });
  // Badge « En game » cliqué ailleurs sur la page : la carte de la partie se déplie
  document.addEventListener('pekin:live-focus', (e) => {
    const key = e.detail && e.detail.gameId;
    if (!key || isOpen(key, (App.live.games || []).length)) return;
    stageOpen.set(String(key), true);
    renderLiveStage();
  });
  els.liveList.addEventListener('keydown', (e) => {
    const item = e.target.closest('[data-live-game]');
    if (!item || e.target !== item) return; // un lien dans la ligne garde son comportement
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); item.click(); }
  });

  /* Top 5 des rangs actuels (détail sur /rankings). */
  function renderTopRanks() {
    const list = ((rankings && rankings.players) || []).filter((p) => p.position !== null && p.position !== undefined).slice(0, 5);
    if (!list.length) {
      els.topRanks.innerHTML = '<div class="empty" style="border:0;padding:16px 0"><div class="empty-icon">🎖️</div><div class="empty-title">Aucun joueur classé</div>Les rangs Solo/Duo apparaissent ici.</div>';
      return;
    }
    const rk = App.rk;
    els.topRanks.innerHTML = list.map((p) => {
      const tier = rk ? rk.normTier(p.tier) : null;
      const color = p.rank_color || App.rankColor(tier);
      const emblem = rk ? rk.emblem({ tier, src: p.rank_emblem_url, size: 'md', color }) : App.rankEmblem(p.rank_emblem_url, 'md', App.tierName(p.tier));
      return `<a class="rk-top-item${p.position === 1 ? ' is-first' : ''}" href="/player/${encodeURIComponent(p.player_id)}">
        <span class="rk-top-pos">${p.position === 1 ? '👑' : esc(String(p.position))}</span>
        ${emblem}
        <span class="rk-top-main"><span class="rk-top-name">${esc(p.display_name)}</span><span class="rank" style="--rank-color:${esc(color)}">${esc(p.rank_label || '—')}</span></span>
        ${rk ? rk.moveHtml(p) : ''}
      </a>`;
    }).join('');
  }

  function tickElapsed() {
    const now = Date.now();
    $$('[data-elapsed-start]').forEach((el) => {
      const start = parseInt(el.dataset.elapsedStart, 10);
      if (!isNaN(start)) el.textContent = App.formatDuration((now - start) / 1000);
    });
  }

  /* ------------------------------------------------------------------ */
  /* Rafraîchissements                                                    */
  /* ------------------------------------------------------------------ */
  const safe = (fn) => () => fn().then(() => { lastUpdated = Date.now(); tickUpdated(); }).catch((e) => { els.updated.classList.add('is-offline'); els.updated.textContent = 'Hors ligne'; console.warn(e); });
  const refreshScores = App.debounce(safe(() => Promise.all([loadLeaderboard(), loadRace(), loadHistory(), loadFeed(), loadRanks()])), 1000);
  const refreshRace = App.debounce(safe(() => Promise.all([loadLeaderboard(), loadRace(), loadFeed()])), 1000);
  const refreshLive = App.debounce(safe(() => Promise.all([loadLive(), loadLeaderboard()])), 1000);
  const refreshAll = App.debounce(safe(loadAll), 1000);

  els.feed.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-match]');
    if (btn) App.openMatch(btn.dataset.match, parseInt(btn.dataset.player, 10) || null);
  });

  App.connectEvents({
    match_recorded: refreshScores,
    double_lp: refreshScores,
    double_lp_changed: refreshScores,
    rank_changed: refreshScores,
    poll_done: refreshScores,
    live_start: refreshLive,
    live_end: refreshLive,
    draw_done: refreshAll,
    challenge_started: refreshAll,
    challenge_finished: refreshAll,
    challenge_reset: refreshAll,
    teams_changed: refreshAll,
    player_registered: refreshAll,
    player_linked: refreshAll,
    joker_used: refreshAll,
    joker_cancelled: refreshAll,
    race_updated: refreshAll,
    stage_started: refreshRace,
    stage_finished: refreshRace,
    monument_conquered: refreshRace,
  });
  document.addEventListener('pekin:connected', () => { if (leaderboard) refreshAll(); });

  setInterval(() => { if (!document.hidden) loadAll(); }, 60000);
  setInterval(() => { tickElapsed(); }, 1000);
  setInterval(tickUpdated, 5000);
  // Compte à rebours de l'étape ; départ, arrivée ou résultats définitifs : la course se recharge
  if (RaceUI) RaceUI.startClock(() => race, refreshRace);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadAll(); });

  loadAll();
})();
