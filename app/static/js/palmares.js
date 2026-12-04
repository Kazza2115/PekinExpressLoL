/* Palmarès (/palmares) : podium des duos, trophées de duo, trophées individuels (gloire et honte),
   puis les victoires et exploits de chaque joueur. Une édition terminée et archivée reste
   consultable (onglets). Rafraîchissement : événements (debounce 1 s) + repli toutes les 60 s.
   Course par étapes (`format` « race ») : podium aux points, classement général par étape et
   « Les étapes » (vainqueur, mission, monument conquis ou invaincu de chaque ville). */
(function () {
  'use strict';
  const App = window.App;
  const esc = App.escapeHtml;
  const els = {
    title: document.getElementById('pm-title'),
    sub: document.getElementById('pm-sub'),
    editions: document.getElementById('pm-editions'),
    root: document.getElementById('pm-root'),
  };
  const MEDALS = ['🥇', '🥈', '🥉'];
  let data = null;
  let selected = null; // numéro d'édition affiché (null = la plus récente)

  const num = (v) => (v === null || v === undefined || v === '' || isNaN(v) ? null : Number(v));
  const plural = (n, one, many) => `${n} ${Math.abs(n) >= 2 ? (many || `${one}s`) : one}`;

  function dateFr(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'Europe/Paris' });
  }

  function editionsOf(d) {
    const list = [];
    if (d && d.current) list.push(d.current);
    ((d && d.editions) || []).forEach((e) => { if (!list.some((x) => x.edition === e.edition)) list.push(e); });
    return list;
  }

  function avatar(p, size) {
    return App.avatar({ name: p.display_name, src: p.icon_url, color: p.team_color || undefined, size: size || 'sm' });
  }

  function playerLink(p) {
    return p.archived ? esc(p.display_name) : `<a href="/player/${esc(String(p.player_id))}">${esc(p.display_name)}</a>`;
  }

  function teamChip(name, color) {
    if (!name) return '';
    return `<span class="chip chip-team pm-team-chip" style="--team-color:${esc(color || '#e5b64d')}"><span class="swatch"></span><span class="truncate">${esc(name)}</span></span>`;
  }

  /* ------------------------------------------------------------------ */
  /* Course par étapes : points, monuments (icônes au trait)              */
  /* ------------------------------------------------------------------ */
  const isRace = (ed) => !!ed && ed.format === 'race';
  const pts = (n) => `${n} pt${Math.abs(n) > 1 ? 's' : ''}`;
  const STARTED = ['live', 'provisional', 'final'];

  /* Monuments au trait (viewBox 64×64), comme sur la page des règles. */
  const LANDMARK_ICONS = {
    jet: '<path d="M32 52C31.5 40 31.5 24 32 9"/><path d="M32 9c4 2 8 8 9 17"/><path d="M32 14c3 3 5 8 5.5 15"/><path d="M32 9c-3 2-5 6-6 11"/><path d="M6 55c4-3 8-3 12 0s8 3 12 0 8-3 12 0 8 3 12 0 4-2 4-2"/><path d="M26 52h12"/>',
    miracle: '<path d="M4 57c14-6 42-6 56 0"/><path d="M14 52V30h36v22"/><path d="M14 30l18-11 18 11"/><path d="M9 52V22h6v8M49 30v-8h6v30"/><path d="M9 22v-3h2v2h2v-2h2v3M49 22v-3h2v2h2v-2h2v3"/><path d="M32 19v-7M29.5 14.5h5"/><path d="M28 52v-7a4 4 0 0 1 8 0v7"/>',
    piliers: '<path d="M32 4v6"/><path d="M29 10h6l3 14h-12z"/><path d="M25 24h14l4 12H21z"/><path d="M21 36h22l7 19M21 36l-7 19"/><path d="M10 55h10M44 55h10"/><path d="M24 55c0-6 3.5-10 8-10s8 4 8 10"/>',
    spheres: '<path d="M32 12L48 21v18L32 48 16 39V21z"/><path d="M32 12v14M48 21l-16 9M16 21l16 9M32 30v18"/><path d="M24 50l-6 10M40 50l6 10M32 52v8"/>'
      + [[32, 10], [49, 20], [49, 40], [32, 49], [15, 40], [15, 20], [32, 30]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="4" class="pm-lm-fill"/>`).join(''),
    chefs: '<path d="M6 56h52"/><path d="M10 56V28h44v28"/><path d="M14 28V16h8v12M42 28V16h8v12"/><path d="M14 16l4-7 4 7M42 16l4-7 4 7"/><path d="M24 28l8-10 8 10"/><path d="M17 56v-8a3 3 0 0 1 6 0v8M29 56v-8a3 3 0 0 1 6 0v8M41 56v-8a3 3 0 0 1 6 0v8"/><path d="M16 38h6M29 38h6M42 38h6"/>',
  };
  // Monument sans dessin (ville ajoutée) : un fanion d'étape
  const LANDMARK_FALLBACK = '<path d="M20 56V9"/><path d="M20 10h26l-6 9 6 9H20"/><path d="M11 56h18"/>';

  function landmarkSvg(key, size) {
    const body = LANDMARK_ICONS[key] || LANDMARK_FALLBACK;
    return `<svg class="pm-lm-icon" width="${size}" height="${size}" viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
  }

  function stageDate(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return '';
    return d.toLocaleString('fr-FR', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Paris' });
  }

  /* Monument de chaque étape, par numéro (les deux listes du palmarès). */
  function monumentsByNumber(ed) {
    const out = {};
    (ed.monuments || []).forEach((m) => { out[m.number] = m; });
    return out;
  }

  /* ------------------------------------------------------------------ */
  /* Podium des duos                                                      */
  /* ------------------------------------------------------------------ */
  function podiumHtml(ed) {
    const podium = ed.podium || [];
    if (!podium.length) {
      return '<section class="card pm-hero"><div class="empty" style="border:0"><div class="empty-icon">🏆</div><div class="empty-title">Pas encore de duo classé</div>Le palmarès se remplira avec les premières parties.</div></section>';
    }
    const race = isRace(ed);
    // Ordre visuel : 2e, 1er, 3e
    const order = [podium[1], podium[0], podium[2]].filter(Boolean);
    const cards = order.map((t) => {
      const place = podium.indexOf(t);
      const players = (t.players || []).map((p) => `<div class="pm-podium-player">${avatar({ ...p, team_color: t.color }, 'md')}<div><div class="pm-name">${playerLink({ ...p, archived: ed.archived })}</div><div class="muted tnum">${esc(App.formatLp(p.lp_net))} · ${esc(p.rank_label || '')}</div></div></div>`).join('');
      const score = race
        ? `<div class="pm-team-points tnum">${esc(String(t.points || 0))}<span> pt${Math.abs(t.points || 0) > 1 ? 's' : ''}</span></div>
        <div class="pm-team-record muted tnum">${t.stages_won ? `${t.stages_won} étape${t.stages_won > 1 ? 's' : ''} gagnée${t.stages_won > 1 ? 's' : ''} · ` : ''}${App.lpHtml(num(t.race_lp) !== null ? t.race_lp : t.lp_net)} en duo</div>`
        : `<div class="pm-team-lp tnum">${App.lpHtml(t.lp_net)}<span class="muted"> nets</span></div>
        <div class="pm-team-record muted tnum">${t.wins || 0} V · ${t.losses || 0} D${num(t.winrate) !== null ? ` · ${Math.round(t.winrate)} %` : ''}</div>`;
      return `<article class="pm-podium-card place-${place + 1}" style="--team-color:${esc(t.color || '#e5b64d')}">
        <div class="pm-medal" aria-hidden="true">${MEDALS[place]}</div>
        <div class="pm-place">${place === 0 ? 'Vainqueurs' : `${place + 1}e place`}</div>
        <h2 class="pm-team-name">${esc(t.name)}</h2>
        ${score}
        <div class="pm-podium-players">${players}</div>
        <div class="pm-step" aria-hidden="true">${place + 1}</div>
      </article>`;
    }).join('');
    const restScore = (t) => (race ? `<strong>${esc(pts(t.points || 0))}</strong>` : App.lpHtml(t.lp_net));
    const rest = (ed.teams || []).slice(3).map((t) => `<li><span class="pm-rest-pos tnum">${t.position}</span>${teamChip(t.name, t.color)}<span class="muted truncate">${(t.players || []).map((p) => esc(p.display_name)).join(' & ')}</span><span class="pm-rest-lp tnum">${restScore(t)}</span></li>`).join('');
    return `<section class="card pm-hero">
      <div class="pm-podium">${cards}</div>
      ${rest ? `<ol class="pm-rest">${rest}</ol>` : ''}
    </section>`;
  }

  /* ------------------------------------------------------------------ */
  /* Course : classement général par étape                               */
  /* ------------------------------------------------------------------ */
  function standingsHtml(ed) {
    const stages = ed.stages || [];
    const teams = ed.teams || [];
    if (!stages.length || !teams.length) return '';
    const monuments = monumentsByNumber(ed);
    const head = stages.map((s) => `<th class="center${s.status === 'live' ? ' is-live' : ''}" scope="col">${esc(s.city || `Étape ${s.number}`)}</th>`).join('');
    const rows = teams.map((t) => {
      const cells = stages.map((s, i) => {
        const value = (t.per_stage || [])[i];
        if (value === null || value === undefined) return `<td class="center pm-gen-none"${s.status === 'final' || s.status === 'provisional' || s.status === 'live' ? ' title="Pas joué"' : ''}>—</td>`;
        const won = s.winner && s.winner.team_id === t.team_id;
        const conquered = ((monuments[s.number] || {}).conquered || []).some((c) => c.team_id === t.team_id);
        const cls = [won ? 'is-won' : '', s.status === 'final' ? '' : 'is-provisional'].filter(Boolean).join(' ');
        const star = conquered ? ` <span class="pm-gen-star" title="${esc(`${(monuments[s.number] || {}).landmark || 'Monument'} conquis`)}">★</span>` : '';
        return `<td class="center tnum ${cls}">${esc(String(value))}${star}</td>`;
      }).join('');
      return `<tr>
        <td class="pm-gen-pos tnum">${esc(String(t.position || ''))}</td>
        <td>${teamChip(t.name, t.color)}</td>
        ${cells}
        <td class="right tnum pm-gen-total">${esc(String(t.points || 0))}</td>
      </tr>`;
    }).join('');
    const provisional = stages.some((s) => s.status === 'live' || s.status === 'provisional');
    return `<section class="section">
      <div class="section-head"><span class="section-label">Classement général · points</span><span class="muted small">${provisional ? 'En italique : étape provisoire · ' : ''}<span class="pm-gen-star">★</span> monument conquis</span></div>
      <div class="table-wrap card-flat">
        <table class="table pm-gen-table" style="--pm-gen-cols:${stages.length}">
          <thead><tr><th scope="col">#</th><th scope="col">Duo</th>${head}<th class="right" scope="col">Total</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </section>`;
  }

  /* ------------------------------------------------------------------ */
  /* Course : les étapes (vainqueur, mission, monument)                  */
  /* ------------------------------------------------------------------ */
  const STAGE_STATUS = {
    final: ['Terminée', 'chip'],
    provisional: ['Provisoire', 'chip chip-gold'],
    live: ['En cours', 'chip chip-green'],
    upcoming: ['À venir', 'chip chip-blue'],
    unplanned: ['Pas encore planifiée', 'chip'],
  };

  function stageCard(s, monument) {
    const started = STARTED.includes(s.status);
    const [statusLabel, statusCls] = STAGE_STATUS[s.status] || STAGE_STATUS.unplanned;
    const kicker = `Étape ${esc(String(s.number))} · ${esc(s.city || '')}`;
    let winner;
    if (!started) {
      winner = `<span class="muted">${s.starts_at ? `Départ ${esc(stageDate(s.starts_at))}` : 'Date à venir'}</span>`;
    } else if (s.winner) {
      const lead = s.status === 'live' ? 'En tête' : 'Vainqueur';
      winner = `<span class="pm-stage-label">${lead}</span>${teamChip(s.winner.name, s.winner.color)}<span class="pm-stage-points tnum">${esc(pts(s.winner.points || 0))}</span>${num(s.winner.lp) !== null ? `<span class="muted tnum">${App.lpHtml(s.winner.lp)}</span>` : ''}`;
    } else {
      winner = `<span class="muted">${s.status === 'live' ? 'Personne n’a encore marqué' : 'Personne n’a joué'}</span>`;
    }
    let mission = '';
    if (s.mission) {
      const done = (s.mission_teams || []).map((t) => teamChip(t.name, t.color)).join('');
      const outcome = started ? (done ? `<div class="pm-stage-chips"><span class="pm-stage-label">Réussie par</span>${done}</div>` : `<div class="muted small">${s.status === 'live' ? 'Pas encore réussie' : 'Personne ne l’a réussie'}</div>`) : '';
      mission = `<div class="pm-stage-row"><span class="pm-stage-row-icon" aria-hidden="true">✉️</span><div class="pm-stage-row-body"><div><span class="pm-stage-label">Mission</span> <strong>${esc(s.mission.title || '')}</strong></div><div class="muted small">${esc(s.mission.description || '')}</div>${outcome}</div></div>`;
    } else if (!started) {
      mission = '<div class="pm-stage-row"><span class="pm-stage-row-icon" aria-hidden="true">✉️</span><div class="pm-stage-row-body muted small">Mission révélée au départ de l’étape</div></div>';
    }
    let monumentHtml = '';
    if (monument) {
      const conquered = monument.conquered || [];
      let verdict;
      if (conquered.length) {
        verdict = `<div class="pm-stage-chips"><span class="pm-stage-label pm-stage-conquered">Conquis par</span>${conquered.map((c) => teamChip(c.name, c.color)).join('')}</div>${conquered.map((c) => (c.detail ? `<div class="muted small">${esc(c.detail)}</div>` : '')).join('')}`;
      } else if (!started) {
        verdict = '';
      } else if (s.status === 'live') {
        verdict = '<div class="muted small">Pas encore conquis</div>';
      } else {
        verdict = '<div class="pm-stage-unconquered">Invaincu</div>';
      }
      monumentHtml = `<div class="pm-stage-row${conquered.length ? ' is-conquered' : ''}"><span class="pm-stage-row-icon" aria-hidden="true">🏛️</span><div class="pm-stage-row-body"><div><span class="pm-stage-label">Monument</span> <strong class="pm-stage-quest">${esc(monument.title || '')}</strong></div>${started ? '' : `<div class="muted small">${esc(monument.rule || '')}</div>`}${verdict}</div></div>`;
    }
    const classes = ['pm-stage', `is-${esc(s.status || 'unplanned')}`, monument && (monument.conquered || []).length ? 'has-conquest' : ''].filter(Boolean).join(' ');
    return `<article class="${classes}">
      <header class="pm-stage-head">
        <span class="pm-stage-icon">${landmarkSvg(monument && monument.key, 52)}</span>
        <div class="pm-stage-id">
          <div class="pm-stage-kicker">${kicker}</div>
          <h3 class="pm-stage-landmark">${esc(s.landmark || (monument && monument.landmark) || s.city || '')}</h3>
        </div>
        <span class="${statusCls} pm-stage-status">${esc(statusLabel)}</span>
      </header>
      <div class="pm-stage-winner">${winner}</div>
      ${mission}
      ${monumentHtml}
    </article>`;
  }

  function stagesHtml(ed) {
    const stages = ed.stages || [];
    if (!stages.length) return '';
    const monuments = monumentsByNumber(ed);
    const conquered = (ed.monuments || []).filter((m) => (m.conquered || []).length).length;
    const done = stages.filter((s) => STARTED.includes(s.status)).length;
    return `<section class="section">
      <div class="section-head"><span class="section-label">Les étapes</span><span class="muted">${done} étape${done > 1 ? 's' : ''} courue${done > 1 ? 's' : ''} sur ${stages.length} · ${plural(conquered, 'monument conquis', 'monuments conquis')}</span></div>
      <div class="pm-stages">${stages.map((s) => stageCard(s, monuments[s.number])).join('')}</div>
    </section>`;
  }

  /* ------------------------------------------------------------------ */
  /* Trophées                                                             */
  /* ------------------------------------------------------------------ */
  const WINNERS_SHOWN = 4;

  function trophyCard(t, archived) {
    const winners = t.winners || [];
    const shown = winners.slice(0, WINNERS_SHOWN);
    const others = winners.slice(WINNERS_SHOWN).map((w) => w.display_name);
    const body = winners.length
      ? shown.map((w) => `<div class="pm-winner">${avatar(w)}<div class="pm-winner-text"><div class="pm-name">${playerLink({ ...w, archived })}</div><div class="pm-value">${esc(w.label || '')}</div></div></div>`).join('')
      : '<div class="pm-none muted">Non décerné</div>';
    const tie = winners.length > 1
      ? `<span class="pm-tie"${others.length ? ` title="${esc(others.join(', '))}"` : ''}>ex aequo${others.length ? ` · +${others.length} autre${others.length > 1 ? 's' : ''}` : ''}</span>`
      : '';
    return `<article class="pm-trophy${winners.length ? '' : ' is-empty'}${t.category === 'honte' ? ' is-shame' : ''}">
      <div class="pm-trophy-head"><span class="pm-trophy-icon" aria-hidden="true">${esc(t.icon)}</span><div><h3>${esc(t.title)}</h3><p class="muted">${esc(t.description)}</p></div></div>
      <div class="pm-winners">${body}${tie}</div>
    </article>`;
  }

  function teamTrophyCard(t) {
    const winners = t.winners || [];
    const body = winners.length
      ? winners.map((w) => `<div class="pm-winner">${teamChip(w.name, w.color)}<div class="pm-winner-text"><div class="muted">${(w.players || []).map(esc).join(' & ')}</div><div class="pm-value">${esc(w.label || '')}</div></div></div>`).join('')
      : '<div class="pm-none muted">Non décerné</div>';
    return `<article class="pm-trophy${winners.length ? '' : ' is-empty'}">
      <div class="pm-trophy-head"><span class="pm-trophy-icon" aria-hidden="true">${esc(t.icon)}</span><div><h3>${esc(t.title)}</h3><p class="muted">${esc(t.description)}</p></div></div>
      <div class="pm-winners">${body}</div>
    </article>`;
  }

  function trophiesHtml(ed) {
    const glory = (ed.trophies || []).filter((t) => t.category !== 'honte');
    const shame = (ed.trophies || []).filter((t) => t.category === 'honte');
    const awarded = glory.filter((t) => (t.winners || []).length).length;
    return `
      <section class="section">
        <div class="section-head"><span class="section-label">Trophées de duo</span></div>
        <div class="pm-grid pm-grid-duo">${(ed.team_trophies || []).map(teamTrophyCard).join('')}</div>
      </section>
      <section class="section">
        <div class="section-head"><span class="section-label">Trophées individuels</span><span class="muted">${awarded} trophées décernés · ex aequo partagés</span></div>
        <div class="pm-grid">${glory.map((t) => trophyCard(t, ed.archived)).join('')}</div>
      </section>
      <section class="section">
        <div class="section-head"><span class="section-label">Trophées de la honte</span><span class="muted">pour rire 🤡</span></div>
        <div class="pm-grid">${shame.map((t) => trophyCard(t, ed.archived)).join('')}</div>
      </section>`;
  }

  /* ------------------------------------------------------------------ */
  /* Victoires et exploits de chacun                                      */
  /* ------------------------------------------------------------------ */
  function playerCard(p, archived, race) {
    const trophies = (p.trophies || []).map((t) => `<span class="pm-badge${t.category === 'honte' ? ' is-shame' : ''}" title="${esc(t.title)}">${esc(t.icon)} ${esc(t.title)}</span>`).join('');
    const exploits = (p.exploits || []).map((x) => `<li><span aria-hidden="true">${esc(x.icon)}</span><span>${esc(x.text)}</span></li>`).join('');
    const wins = (p.best_wins || []).map((w) => `<li>${App.champIcon({ name: w.champion_name || '?', src: w.champion_icon_url, size: 'sm', title: w.champion_name })}<span class="pm-win-score tnum"><strong>${w.kills}/${w.deaths}/${w.assists}</strong> <span class="muted">KDA ${esc(String(w.kda).replace('.', ','))}</span></span>${num(w.lp) !== null ? `<span class="tnum">${App.lpHtml(w.lp)}</span>` : ''}</li>`).join('');
    const rank = p.start_rank_label && p.start_rank_label !== p.rank_label
      ? `${esc(p.start_rank_label)} → <strong>${esc(p.rank_label || '')}</strong>`
      : `<strong>${esc(p.rank_label || '')}</strong>`;
    return `<article class="card pm-player" style="--team-color:${esc(p.team_color || '#e5b64d')}">
      <header class="pm-player-head">
        <span class="pm-player-pos tnum">${p.position}</span>
        ${avatar(p, 'md')}
        <div class="pm-player-id">
          <div class="pm-name pm-player-name">${playerLink({ ...p, archived })}</div>
          <div class="flex wrap" style="gap:6px">${teamChip(p.team_name, p.team_color)}<span class="muted pm-rank">${rank}</span></div>
        </div>
        <div class="pm-player-lp tnum">${App.lpHtml(p.lp_net)}<span class="muted">${race ? 'LP en duo' : 'LP nets'}</span></div>
      </header>
      <div class="pm-stats tnum">
        <div><span class="pm-stat-value">${p.wins || 0}</span><span class="muted">${(p.wins || 0) > 1 ? 'victoires' : 'victoire'}</span></div>
        <div><span class="pm-stat-value">${p.losses || 0}</span><span class="muted">${(p.losses || 0) > 1 ? 'défaites' : 'défaite'}</span></div>
        <div><span class="pm-stat-value">${num(p.winrate) !== null ? `${Math.round(p.winrate)} %` : '—'}</span><span class="muted">winrate</span></div>
        <div><span class="pm-stat-value">${num(p.avg_kda) !== null ? String(p.avg_kda).replace('.', ',') : '—'}</span><span class="muted">KDA</span></div>
      </div>
      ${trophies ? `<div class="pm-badges">${trophies}</div>` : '<div class="pm-badges muted">Pas de trophée cette fois.</div>'}
      ${exploits ? `<div class="pm-block"><h4>Exploits</h4><ul class="pm-exploits">${exploits}</ul></div>` : ''}
      ${wins ? `<div class="pm-block"><h4>Plus belles victoires</h4><ul class="pm-wins">${wins}</ul></div>` : ''}
    </article>`;
  }

  function playersHtml(ed) {
    const players = ed.players || [];
    if (!players.length) return '';
    return `<section class="section">
      <div class="section-head"><span class="section-label">Victoires et exploits de chacun</span><span class="muted">${plural(players.length, 'joueur')} · classés par ${isRace(ed) ? 'LP gagnés en duo pendant les étapes' : 'LP nets'}</span></div>
      <div class="pm-players">${players.map((p) => playerCard(p, ed.archived, isRace(ed))).join('')}</div>
    </section>`;
  }

  /* ------------------------------------------------------------------ */
  /* Rendu                                                                */
  /* ------------------------------------------------------------------ */
  function renderEditions(list, ed) {
    if (list.length < 2) { els.editions.hidden = true; els.editions.innerHTML = ''; return; }
    els.editions.hidden = false;
    els.editions.innerHTML = list.map((e) => `<button type="button" class="btn btn-sm ${e.edition === ed.edition ? 'btn-primary' : 'btn-ghost'}" role="tab" aria-selected="${e.edition === ed.edition}" data-edition="${e.edition}">${esc(e.edition_label)}</button>`).join('');
  }

  function render() {
    const list = editionsOf(data);
    if (!list.length) {
      els.title.textContent = 'Palmarès';
      els.sub.textContent = 'Le palmarès apparaîtra quand le challenge aura commencé.';
      els.editions.hidden = true;
      els.root.innerHTML = '<section class="card"><div class="empty" style="border:0"><div class="empty-icon">🏆</div><div class="empty-title">Pas encore de palmarès</div>Revenez une fois le challenge lancé : vainqueurs, trophées et exploits de chacun s’afficheront ici.</div></section>';
      return;
    }
    const ed = list.find((e) => e.edition === selected) || list[0];
    renderEditions(list, ed);
    els.title.innerHTML = `🏆 Palmarès · ${esc(ed.edition_label)}`;
    const dates = [dateFr(ed.start_at), dateFr(ed.end_at)].filter(Boolean);
    const when = dates.length === 2 && dates[0] !== dates[1] ? `du ${dates[0]} au ${dates[1]}` : (dates[0] ? `le ${dates[0]}` : '');
    const kind = isRace(ed) ? ' <span class="chip chip-blue">Course par étapes</span>' : '';
    els.sub.innerHTML = `${esc(ed.name || '')}${when ? ` · ${esc(when)}` : ''}${kind} ${ed.final ? '<span class="chip chip-green">Résultats définitifs</span>' : '<span class="chip chip-gold">Provisoire : le challenge est en cours</span>'}`;
    const race = isRace(ed) ? standingsHtml(ed) + stagesHtml(ed) : '';
    els.root.innerHTML = podiumHtml(ed) + race + trophiesHtml(ed) + playersHtml(ed);
  }

  async function load() {
    try {
      data = await App.api('/api/palmares');
      render();
    } catch (e) {
      if (!data) els.root.innerHTML = `<section class="card"><div class="empty" style="border:0"><div class="empty-title">Palmarès indisponible</div>${esc(e.message)}</div></section>`;
    }
  }

  els.editions.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-edition]');
    if (!btn) return;
    selected = parseInt(btn.dataset.edition, 10);
    render();
  });

  const refresh = App.debounce(load, 1000);
  App.connectEvents({
    match_recorded: refresh,
    rank_changed: refresh,
    double_lp: refresh,
    double_lp_changed: refresh,
    teams_changed: refresh,
    challenge_started: refresh,
    challenge_finished: refresh,
    challenge_reset: refresh,
    race_updated: refresh,
    stage_started: refresh,
    stage_finished: refresh,
    monument_conquered: refresh,
  });
  document.addEventListener('pekin:connected', () => { if (data) refresh(); });
  setInterval(() => { if (!document.hidden) load(); }, 60000);
  load();
})();
