/* Règles (/regles) : la présentation de la course par étapes, alimentée par `/api/race` (villes, dates,
   barème, quêtes et leurs paramètres réels, quota) et `/api/state` (duos, joker, contrôle des rangs).
   Catalogues des missions et des monuments intégrés à la page (`#regles-catalogue`). En format
   « classic », la page présente la course comme le format de la prochaine édition. */
(function () {
  'use strict';
  const App = window.App;
  const RaceUI = window.RaceUI;
  const esc = App.escapeHtml;
  const root = document.getElementById('regles-root');
  let catalogue = {};
  try {
    catalogue = JSON.parse((document.getElementById('regles-catalogue') || {}).textContent || '{}') || {};
  } catch (e) { catalogue = {}; }

  let race = null;
  let state = null;

  const plural = (n, one, many) => `${n} ${Math.abs(n) >= 2 ? (many || `${one}s`) : one}`;
  const ordinal = (n) => (n === 1 ? '1er' : `${n}e`);
  const FLAVOR = {
    jet: 'Le jet monte tant que la série tient.',
    miracle: 'Sortir indemne : voilà le miracle.',
    piliers: 'Quatre piliers… ou une tour d’assists.',
    spheres: 'Neuf sphères, reliées et intactes.',
    chefs: 'Un chef-d’œuvre par champion.',
  };

  /* ------------------------------------------------------------------ */
  /* Données                                                              */
  /* ------------------------------------------------------------------ */
  function isRace() { return !!(race && race.format === 'race'); }

  /* Étapes à présenter : celles de la course, sinon la route par défaut (catalogue des monuments). */
  function stages() {
    if (isRace() && (race.stages || []).length) return race.stages;
    return (catalogue.monuments || []).map((m, i) => ({
      number: i + 1, city: m.city, landmark: m.landmark, status: 'unplanned', starts_at: null, ends_at: null,
      mission: null, results: [], monument: { key: m.key, title: m.title, rule: m.rule, conquered: [], progress: {} },
    }));
  }

  function hhmm(text) {
    const m = /^(\d{1,2}):(\d{2})$/.exec(String(text || ''));
    if (!m) return text || '';
    const h = parseInt(m[1], 10);
    const min = parseInt(m[2], 10);
    if (h === 0 && min === 0) return 'minuit';
    return min ? `${h} h ${String(min).padStart(2, '0')}` : `${h} h`;
  }

  /* Horaires d'une étape : ceux des étapes planifiées s'ils sont tous identiques, sinon par défaut. */
  function hours() {
    const planned = stages().filter((s) => s.starts_at && s.ends_at);
    if (planned.length) {
      const labels = planned.map((s) => `${RaceUI.hourLabel(s.starts_at)}|${RaceUI.hourLabel(s.ends_at)}`);
      const same = labels.every((l) => l === labels[0]);
      const [start, end] = labels[0].split('|');
      const startHour = new Date(Date.parse(planned[0].starts_at)).getHours();
      return { start, end, same, evening: startHour >= 16 };
    }
    return { start: hhmm(catalogue.default_start || '18:00'), end: hhmm(catalogue.default_end || '00:00'), same: true, evening: true };
  }

  function points() {
    const p = (race && race.points) || {};
    return {
      places: Array.isArray(p.places) && p.places.length ? p.places : [10, 7, 5, 3, 2, 1],
      mission: p.mission !== undefined ? p.mission : 3,
      monument: p.monument !== undefined ? p.monument : 10,
    };
  }

  function challenge() { return (state && state.challenge) || {}; }

  function quota() {
    return (race && race.games_per_stage) || challenge().games_per_day || App.gamesPerDay || 10;
  }

  function duoCount() {
    const teams = (state && state.teams) || [];
    if (teams.length) return teams.length;
    const active = ((state && state.players) || []).filter((p) => p.active !== false).length;
    return active >= 2 ? Math.floor(active / 2) : 0;
  }

  function playerCount() {
    return ((state && state.players) || []).filter((p) => p.active !== false).length;
  }

  /* ------------------------------------------------------------------ */
  /* Sections                                                             */
  /* ------------------------------------------------------------------ */
  function heroHtml() {
    const list = stages();
    const n = list.length;
    const first = list[0];
    const last = list[n - 1];
    const h = hours();
    const duos = duoCount();
    const players = playerCount();
    const evening = h.evening ? plural(n, 'soir') : plural(n, 'jour');
    const title = n >= 2 ? `La course de ${first.city} à ${last.city}` : 'La course par étapes';
    const lead = `${evening}, ${plural(n, 'ville')}${duos ? `, ${plural(duos, 'duo')}` : ''}, et on joue toujours à deux. Chaque ${h.evening ? 'soir' : 'jour'} est une étape : les LP de l’étape font la course, et la mission du soir ou le monument de la ville peuvent tout renverser.`;
    const monuments = list.filter((s) => s.monument).length;
    const tiles = [
      duos ? [plural(duos, 'duo'), players ? plural(players, 'joueur') : 'tirés à la roue'] : [players ? plural(players, 'joueur') : 'Des duos', players ? 'inscrits pour l’instant' : 'tirés à la roue'],
      [plural(n, 'étape'), h.evening ? 'une par soir' : 'une par jour'],
      [h.same ? `${h.start} → ${h.end}` : 'Horaires variables', 'la durée d’une étape'],
      [plural(monuments, 'monument'), 'à conquérir'],
    ];
    return `<section class="rg-hero">
      <span class="rg-kicker">${esc(challenge().name || 'Pékin Express LoL')} · la course par étapes</span>
      <h1 class="rg-title">${esc(title)}</h1>
      <p class="rg-lead">${esc(lead)}</p>
      <div class="rg-stats">${tiles.map(([v, l]) => `<div class="rg-stat"><div class="rg-stat-value">${esc(v)}</div><div class="rg-stat-label">${esc(l)}</div></div>`).join('')}</div>
    </section>`;
  }

  function onelinerHtml() {
    const list = stages();
    const last = list[list.length - 1];
    const h = hours();
    return `<section class="rg-oneliner">
      <span class="rg-kicker">La règle en une phrase</span>
      <p class="rg-oneliner-text">Chaque ${h.evening ? 'soir' : 'jour'} est une étape. Le duo qui gagne le plus de LP pendant l’étape marque le plus de points. À l’arrivée à ${esc(last ? last.city : 'la dernière ville')}, le duo qui a le plus de points gagne Pékin Express.</p>
      <p class="muted">Seules les parties jouées en duo comptent. Tout le reste est calculé et vérifié par le site : vous n’avez rien à déclarer, il suffit de jouer ensemble.</p>
    </section>`;
  }

  function stepsHtml() {
    const h = hours();
    const p = points();
    const delay = catalogue.provisional_minutes || 30;
    const endLabel = h.end === 'minuit' ? 'Minuit' : h.end;
    const card = (icon, tone, label, title, text) => `<article class="rg-card">
        <div class="rg-step-head"><span class="rg-step-icon is-${tone}">${RaceUI.icon(icon, { size: 22 })}</span><strong class="rg-step-label is-${tone}">${label}</strong></div>
        <h3>${title}</h3>
        <p>${text}</p>
      </article>`;
    return `<section class="rg-section">
      <h2 class="rg-h2">Une étape, comment ça se passe</h2>
      <div class="rg-cards">
        ${card('mail', 'gold', `${esc(h.same ? h.start : 'Le départ')} · le départ`, 'L’enveloppe s’ouvre', `Le bot annonce l’étape sur Discord : la ville ${h.evening ? 'du soir' : 'du jour'}, sa mission (+${esc(String(p.mission))}) et son monument à conquérir (+${esc(String(p.monument))}).`)}
        ${card('trend', 'green', h.evening ? 'Pendant la soirée' : 'Pendant l’étape', 'Vous jouez, le site compte', 'Parties classées Solo/Duo, toujours à deux dans la même équipe. Le classement de l’étape, la mission et le monument se suivent en direct sur le <a href="/dashboard">classement</a>.')}
        ${card('flag', 'blue', `${esc(h.same ? endLabel : 'La fin')} · l’arrivée`, 'Les points tombent', `Le bot poste le podium de l’étape, les missions réussies, le monument conquis et le classement général (${esc(String(delay))} min après l’arrivée, le temps que Riot envoie les derniers résultats). Rendez-vous à l’étape suivante, dans la ville d’après.`)}
      </div>
    </section>`;
  }

  function pointsHtml() {
    const p = points();
    const places = p.places;
    const duos = duoCount();
    let note;
    if (duos && duos <= places.length && places[duos - 1] > 0) note = `Avec ${plural(duos, 'duo')}, même le dernier de l’étape marque ${plural(places[duos - 1], 'point')}, s’il a joué.`;
    else note = `Au-delà de la ${ordinal(places.length)} place : 0 point.`;
    note += ' Un duo qui ne joue pas pendant l’étape ne marque rien ; un duo distancé repart à zéro à l’étape suivante.';
    let example = '';
    if (places.length >= 2) {
      const total = places[1] + p.mission + p.monument;
      const cmp = total > places[0] ? 'plus que' : total === places[0] ? 'autant que' : 'un peu moins que';
      example = `<p class="rg-example">Exemple : 2e de l’étape (${esc(String(places[1]))}) + mission (${esc(String(p.mission))}) + monument (${esc(String(p.monument))}) = <strong>${esc(String(total))} points</strong>, ${cmp} le vainqueur de l’étape qui n’aurait rien d’autre (${esc(String(places[0]))}).</p>`;
    }
    return `<section class="rg-section">
      <h2 class="rg-h2">Les points</h2>
      <div class="rg-points">
        <div class="rg-places">
          <h3>Place dans l’étape (LP gagnés ensemble pendant l’étape)</h3>
          <div class="rg-places-grid" style="--places:${Math.min(places.length, 10)}">${places.map((v, i) => `<div class="rg-place${i === 0 ? ' is-first' : ''}"><div class="rg-place-rank">${ordinal(i + 1)}</div><div class="rg-place-pts">${esc(String(v))}</div></div>`).join('')}</div>
          <p>${esc(note)}</p>
        </div>
        <div class="rg-bonus">
          <div class="rg-bonus-card is-mission"><div class="rg-bonus-value">+${esc(String(p.mission))}</div><div class="rg-bonus-title">Mission du soir réussie</div><div class="rg-bonus-sub">Pour chaque duo qui la réussit</div></div>
          <div class="rg-bonus-card is-monument"><div class="rg-bonus-value">+${esc(String(p.monument))}</div><div class="rg-bonus-title">Monument conquis</div><div class="rg-bonus-sub">Seulement le premier duo à réussir la quête</div></div>
        </div>
      </div>
      ${example}
    </section>`;
  }

  function routeHtml() {
    if (!isRace() || !(race.stages || []).length) return '';
    const planned = race.stages.filter((s) => s.starts_at).length;
    return `<section class="rg-section">
      <h2 class="rg-h2">La route</h2>
      ${planned ? '' : '<p class="rg-intro">Les dates des étapes ne sont pas encore fixées par l’organisateur.</p>'}
      <div class="rg-route">
        <section class="card race-route-card" aria-label="Carte de la route">${RaceUI.routeMap(race)}</section>
        <section class="card race-route-card rg-calendar" aria-label="Calendrier des étapes">
          <div class="race-card-head"><h3 class="race-h2">Le calendrier</h3><span class="muted">${esc(plural(race.stages.length, 'étape'))}</span></div>
          <ol class="race-steps">${race.stages.map((s) => {
            const st = RaceUI.monumentState(s);
            const cls = s.status === 'live' ? 'is-live' : RaceUI.isDone(s) ? 'is-done' : RaceUI.isLast(race, s) ? 'is-final' : 'is-todo';
            return `<li class="rs-step ${cls}">
              <span class="rs-num" aria-hidden="true">${esc(String(s.number))}</span>
              <span class="rs-step-main"><strong>${esc(s.city)}${s.landmark ? ` · ${esc(s.landmark)}` : ''}</strong><span class="rs-step-sub">${esc(RaceUI.windowLabel(s))}${st.html ? ` · <span class="rs-mon is-${st.key}">${st.html}</span>` : ''}</span></span>
              ${s.status === 'live' ? '<span class="rs-step-right is-live">En cours</span>' : ''}
            </li>`;
          }).join('')}</ol>
        </section>
      </div>
    </section>`;
  }

  function monumentsHtml() {
    const list = stages();
    const p = points();
    const first = p.places[0];
    const vs = p.monument === first ? 'autant qu’une victoire d’étape'
      : p.monument > first ? `plus qu’une victoire d’étape (${first})` : `une victoire d’étape en rapporte ${first}`;
    const cards = list.map((s, i) => {
      const m = s.monument;
      const finale = list.length > 1 && i === list.length - 1;
      const stageLabel = `${finale ? 'Finale' : `Étape ${s.number}`} · ${s.city}`;
      if (!m) {
        return `<article class="rg-card rg-monument${finale ? ' is-finale' : ''}">
          <div class="rg-mon-head">${RaceUI.landmarkIcon(null, { size: 64 })}<div><div class="rg-mon-stage">${esc(stageLabel)}</div><div class="rg-mon-name">${esc(s.landmark || s.city)}</div></div></div>
          <p class="rg-rule">Pas de monument à conquérir à cette étape.</p>
        </article>`;
      }
      const conq = RaceUI.conquerors(s);
      let stateHtml = '';
      if (isRace()) {
        if (conq.length) stateHtml = `<span class="rg-mon-state is-conquered">${RaceUI.icon('flag', { size: 15 })}Conquis par ${conq.map((c) => `<span class="race-team-name">${esc(c.name)}</span>`).join(' & ')}</span>`;
        else if (RaceUI.isDone(s)) stateHtml = '<span class="rg-mon-state">Invaincu</span>';
        else if (s.status === 'live') stateHtml = '<span class="rg-mon-state" style="color:var(--green)">En jeu en ce moment</span>';
      }
      const date = isRace() ? `<div class="rg-mon-date">${esc(RaceUI.windowLabel(s))}</div>` : '';
      return `<article class="rg-card rg-monument${finale ? ' is-finale' : ''}">
        <div class="rg-mon-head">${RaceUI.landmarkIcon(m.key, { size: 64 })}<div><div class="rg-mon-stage">${esc(stageLabel)}</div><div class="rg-mon-name">${esc(s.landmark || s.city)}</div>${date}</div></div>
        <h3>${esc(m.title)}</h3>
        <p class="rg-rule">${esc(m.rule)}</p>
        ${FLAVOR[m.key] ? `<p class="rg-mon-flavor">${esc(FLAVOR[m.key])}</p>` : ''}
        ${stateHtml}
      </article>`;
    }).join('');
    return `<section class="rg-section">
      <h2 class="rg-h2">Les monuments</h2>
      <p class="rg-intro">Chaque ville cache un monument. Sa quête est très dure : le premier duo qui la réussit pendant l’étape conquiert le monument et gagne <strong>${esc(plural(p.monument, 'point'))}</strong>, ${esc(vs)}. Un seul conquérant par monument. Si personne n’y arrive, le monument reste invaincu.</p>
      <div class="rg-cards">${cards}</div>
      <p class="rg-note">KDA = (kills + assists) ÷ morts, avec au moins 1 mort au dénominateur. Seules les parties comptées de l’étape valent pour la quête. Le premier duo est départagé à l’heure de fin de partie ; deux duos qui la réussissent dans des parties terminées au même moment se partagent le monument.</p>
    </section>`;
  }

  function missionsHtml() {
    const list = catalogue.missions || [];
    const p = points();
    const picked = {};
    if (isRace()) {
      (race.stages || []).forEach((s) => {
        if (s.mission && s.mission.key) (picked[s.mission.key] = picked[s.mission.key] || []).push(s);
      });
    }
    const hidden = isRace() ? (race.stages || []).filter((s) => !s.mission).length : 0;
    const cards = list.map((m) => {
      const where = picked[m.key] || [];
      return `<div class="rg-mission${where.length ? ' is-picked' : ''}">
        ${where.length ? `<span class="rg-mission-stages">${where.map((s) => esc(`Étape ${s.number} · ${s.city}`)).join(' · ')}</span>` : ''}
        <strong>${esc(m.title)}</strong>
        <span>${esc(m.description)}</span>
      </div>`;
    }).join('');
    return `<section class="rg-section">
      <h2 class="rg-h2">La mission du soir</h2>
      <p class="rg-intro">Chaque étape a sa mission : <strong>+${esc(String(p.mission))}</strong> pour chaque duo qui la réussit dans une partie comptée de l’étape (une victoire, toujours). L’organisateur peut la choisir à l’avance ; sinon elle est tirée au sort au départ de l’étape (l’enveloppe), sans retomber sur une mission déjà tirée tant qu’il en reste.${hidden ? ` ${esc(plural(hidden, 'enveloppe reste', 'enveloppes restent'))} à ouvrir.` : ''}</p>
      <div class="rg-missions">${cards}</div>
    </section>`;
  }

  function countsHtml() {
    const c = challenge();
    const h = hours();
    const q = quota();
    const delay = catalogue.provisional_minutes || 30;
    const items = [
      ['is-key', '<strong>Toujours en duo.</strong> Seules les parties classées Solo/Duo où les deux joueurs sont ensemble, dans la même équipe, comptent. Une partie jouée seul, en Flex ou contre son coéquipier ne compte pas : ni LP, ni mission, ni monument.'],
    ];
    if (c.duo_rank_check !== false) items.push(['', '<strong>Duos compatibles.</strong> Riot limite l’écart de rang pour jouer en duo (un Argent ne peut pas jouer avec un Diamant) : la roue ne forme que des duos qui peuvent jouer ensemble.']);
    items.push(['', `<strong>Une partie compte pour l’étape</strong> si elle se termine pendant l’étape${h.same ? `, entre ${esc(h.start)} et ${esc(h.end)}` : ''}. Une partie terminée en dehors des étapes ne compte pas.`]);
    let quotaText = `<strong>${esc(plural(q, 'partie comptée', 'parties comptées'))} par duo et par étape.</strong> Les premières terminées comptent ; au-delà, elles ne comptent plus (« hors quota »).`;
    const jokers = Number(c.jokers_per_team || 0);
    const extra = Number(c.joker_extra_games || (race && race.joker_extra_games) || 0);
    if (jokers > 0 && extra > 0) quotaText += ` Joker : ${esc(plural(jokers, 'fois', 'fois'))} par duo, ${esc(plural(extra, 'partie', 'parties'))} de plus sur l’étape, pour les parties terminées après son activation.`;
    items.push(['', quotaText]);
    items.push(['', '<strong>Les remakes ne comptent pas</strong>, ni pour les LP, ni pour les missions, ni pour les monuments.']);
    items.push(['', '<strong>Double LP (Aegis) :</strong> le bonus est retiré, comme à l’édition précédente.']);
    items.push(['', '<strong>LP en attente :</strong> tant que Riot n’a pas donné les LP d’une partie, elle compte 0 LP ; le classement se corrige tout seul ensuite.']);
    items.push(['', `<strong>Résultats provisoires :</strong> une étape reste provisoire ${esc(String(delay))} minutes après l’arrivée (les derniers résultats Riot arrivent), puis devient définitive.`]);
    items.push(['', '<strong>Égalité dans une étape :</strong> à LP égaux, le duo qui a le plus de victoires comptées passe devant.']);
    items.push(['', '<strong>Égalité au général :</strong> le plus d’étapes gagnées, puis le plus de LP sur toute la course.']);
    return `<section class="rg-section">
      <h2 class="rg-h2">Ce qui compte, ce qui ne compte pas</h2>
      <ul class="rg-rules">${items.map(([cls, html]) => `<li class="${cls}">${html}</li>`).join('')}</ul>
    </section>`;
  }

  function ctaHtml() {
    const list = stages();
    const last = list[list.length - 1];
    const status = challenge().status || 'registration';
    const open = status === 'registration' || status === 'drawn';
    return `<section class="rg-cta">
      <div class="rg-cta-main">
        <h2 class="rg-h2">À l’arrivée, le palmarès</h2>
        <p>Le duo qui a le plus de points à ${esc(last ? last.city : 'l’arrivée')} remporte l’édition. Trophées individuels, monuments conquis et exploits de chacun rejoignent la page <a href="/palmares">Palmarès</a>, à côté des éditions précédentes.</p>
      </div>
      <div class="btn-row">${open ? '<a class="btn btn-primary btn-lg" href="/">Rejoindre la course</a><a class="btn btn-lg" href="/roue">La roue des duos</a>' : '<a class="btn btn-primary btn-lg" href="/dashboard">Suivre la course</a><a class="btn btn-lg" href="/palmares">Le palmarès</a>'}</div>
    </section>`;
  }

  function noticeHtml() {
    if (isRace() || !race) return '';
    const c = challenge();
    return `<div class="rg-notice" role="note"><strong>Format de la prochaine édition.</strong> Le challenge actuel se joue au format classique (les LP nets de chaque duo sur toute la durée, ${esc(plural(c.games_per_day || App.gamesPerDay || 10, 'partie'))} par jour et par joueur). Les règles ci-dessous sont celles de la course par étapes, avec les villes et les quêtes par défaut.</div>`;
  }

  function render() {
    if (!root || !RaceUI) return;
    root.innerHTML = [noticeHtml(), heroHtml(), onelinerHtml(), stepsHtml(), pointsHtml(), routeHtml(), monumentsHtml(), missionsHtml(), countsHtml(), ctaHtml()].join('');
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
