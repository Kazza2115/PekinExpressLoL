/* Sections de présentation de la course par étapes, partagées par la page Règles (/regles) et
   l'accueil en format « race » (présentation du soir de la roue).
   Expose `window.RaceSections` :
   - `render(name, data)` → HTML d'une section (`hero`, `oneliner`, `steps`, `points`, `route`,
     `monuments`, `missions`, `malus`, `counts`, `essentiel`, `cta`, `notice`), '' si rien à montrer ;
   - `context(data)` → valeurs calculées (étapes, horaires, barème, duos…), `statTiles`, `title`, `lead` ;
   - `readCatalogue(id)` → catalogue JSON intégré à la page (missions, monuments, fiches malus) ;
   - `typo(text)` → typographie française (espaces insécables avant : ; ? ! », après «, entre un
     nombre et son unité, apostrophe courbe) ; `typography(root)` l'applique au texte affiché sous
     `root`, rendu par le serveur ou par le JS, et à chaque changement (MutationObserver).
   `data` = { race (GET /api/race), state (GET /api/state), catalogue, page ('regles' | 'home'),
   edition (numéro de l'édition en cours), kickers (surtitre au-dessus des titres de section) }.
   Toute valeur venue de l'API ou du catalogue est échappée (App.escapeHtml). Dépend de RaceUI. */
(function () {
  'use strict';
  const App = window.App;
  const esc = App.escapeHtml;
  const RaceUI = () => window.RaceUI;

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
  /* Typographie française, appliquée au texte affiché (jamais aux attributs ni aux saisies)          */
  /* ------------------------------------------------------------------ */
  const NBSP = '\u00A0';
  const NNBSP = '\u202F';
  function typo(text) {
    const str = String(text === null || text === undefined ? '' : text);
    if (!/[ '«]/.test(str)) return str;
    return str
      .replace(/'/g, '’')
      .replace(/ +:/g, `${NBSP}:`)
      .replace(/ +([;?!»])/g, `${NNBSP}$1`)
      .replace(/« +/g, `«${NNBSP}`)
      .replace(/(\d) (h|min|LP|pts?|%)(?![\p{L}\d])/gu, `$1${NBSP}$2`)
      .replace(/ +([→·])/g, `${NBSP}$1`);
  }

  const TYPO_SKIP = 'script, style, code, kbd, pre, textarea, input, select, [data-typo-skip], .slot-riot';
  function typoNode(node) {
    if (node.nodeType === 3) {
      const parent = node.parentElement;
      if (!parent || parent.closest(TYPO_SKIP)) return;
      const next = typo(node.nodeValue);
      if (next !== node.nodeValue) node.nodeValue = next;
      return;
    }
    if (node.nodeType !== 1 || node.matches(TYPO_SKIP)) return;
    const walker = document.createTreeWalker(node, 4 /* NodeFilter.SHOW_TEXT */);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(typoNode);
  }

  /* Texte sous `root` : tout de suite, puis à chaque ajout ou modification (idempotent). */
  function typography(root) {
    if (!root || root.__peTypo) return;
    root.__peTypo = true;
    typoNode(root);
    if (typeof window.MutationObserver !== 'function') return;
    new window.MutationObserver((records) => {
      records.forEach((r) => {
        if (r.type === 'characterData') typoNode(r.target);
        else r.addedNodes.forEach(typoNode);
      });
    }).observe(root, { childList: true, subtree: true, characterData: true });
  }

  function readCatalogue(id) {
    try {
      const el = document.getElementById(id);
      const data = JSON.parse((el && el.textContent) || '{}');
      return data && typeof data === 'object' ? data : {};
    } catch (e) {
      return {};
    }
  }

  function hhmm(text) {
    const m = /^(\d{1,2}):(\d{2})$/.exec(String(text || ''));
    if (!m) return text || '';
    const h = parseInt(m[1], 10);
    const min = parseInt(m[2], 10);
    if (h === 0 && min === 0) return 'minuit';
    return min ? `${h} h ${String(min).padStart(2, '0')}` : `${h} h`;
  }

  /* Fiches malus du catalogue : rien d'inventé ici, une entrée invalide est ignorée. */
  function malusOf(catalogue) {
    const m = catalogue && catalogue.malus;
    const empty = { cards: [], rules: {}, labels: {}, rarityOrder: [], kindOrder: [], intro: '', summary: [], blankGame: '', guide: null, legendaries: [], counter: null, crates: null };
    if (!m || typeof m !== 'object') return empty;
    const labels = m.labels && typeof m.labels === 'object' ? m.labels : {};
    /* Ordre des raretés et des sortes : les listes du catalogue (le JSON intégré par `tojson` a ses
       clés triées, « épique » et « légendaire » y passent avant « rare »), sinon l'ordre des libellés */
    const listOf = (name) => {
      const listed = m.order && Array.isArray(m.order[name]) ? m.order[name].filter((r) => typeof r === 'string') : [];
      return listed.length ? listed : Object.keys(labels[name] || {});
    };
    const order = listOf('rarity');
    const rank = (r) => { const i = order.indexOf(r); return i < 0 ? order.length : i; };
    const cards = (Array.isArray(m.cards) ? m.cards : [])
      .filter((c) => c && typeof c === 'object' && c.name)
      .map((c, i) => ({ c, i }))
      .sort((a, b) => (rank(a.c.rarity) - rank(b.c.rarity)) || (a.i - b.i))
      .map((x) => x.c);
    const rules = m.rules && typeof m.rules === 'object' ? m.rules : {};
    const text = (v) => (typeof v === 'string' ? v : '');
    const summary = (Array.isArray(m.summary) ? m.summary : []).filter((line) => typeof line === 'string' && line);
    /* Mode d'emploi des légendaires (questions et réponses), seulement si l'une d'elles est au
       catalogue (`legendary.keys`, ou l'ancienne clé unique `legendary.key`) */
    const lg = m.legendary && typeof m.legendary === 'object' ? m.legendary : {};
    const guideRules = (Array.isArray(lg.rules) ? lg.rules : [])
      .filter((r) => r && typeof r === 'object' && text(r.text))
      .map((r) => ({ title: text(r.title), text: r.text }));
    const keys = Array.isArray(lg.keys) ? lg.keys.filter((k) => typeof k === 'string') : (typeof lg.key === 'string' ? [lg.key] : []);
    const legendaries = cards.filter((c) => keys.indexOf(c.key) >= 0);
    const guide = guideRules.length && legendaries.length
      ? { cards: legendaries, title: text(lg.title) || legendaries.map((c) => c.name).join(', '), rules: guideRules }
      : null;
    /* La seule parade contre une légendaire (Assurance tous risques), si elle est au catalogue */
    const counter = legendaries.length ? (cards.find((c) => c.key === 'assurance_tous_risques' && c.kind === 'protection') || null) : null;
    /* Caisses Fret Express : les sortes valides du catalogue (nom et chances), sinon rien */
    const cr = m.crates && typeof m.crates === 'object' ? m.crates : null;
    const crateKinds = (cr && Array.isArray(cr.kinds) ? cr.kinds : [])
      .filter((k) => k && typeof k === 'object' && text(k.name))
      .map((k) => ({
        key: text(k.key), emoji: text(k.emoji), name: k.name, who: text(k.who),
        odds: (Array.isArray(k.odds) ? k.odds : [])
          .filter((o) => o && typeof o === 'object' && text(o.rarity))
          .map((o) => ({ rarity: o.rarity, label: text(o.label), pct: Math.max(0, Math.min(100, Number(o.pct) || 0)) })),
      }));
    const crates = crateKinds.length ? { name: text(cr.name), kinds: crateKinds } : null;
    return {
      cards, rules, labels, rarityOrder: order, kindOrder: listOf('kind'), intro: text(m.intro), summary,
      blankGame: text(m.blank_game), guide, legendaries, counter, crates,
    };
  }

  /* ------------------------------------------------------------------ */
  /* Contexte : données de la course et valeurs dérivées                   */
  /* ------------------------------------------------------------------ */
  function context(data) {
    data = data || {};
    const race = data.race || null;
    const state = data.state || null;
    const catalogue = data.catalogue || {};
    const isRace = !!(race && race.format === 'race');
    const challenge = (state && state.challenge) || {};

    /* Étapes à présenter : celles de la course, sinon la route par défaut (catalogue des monuments). */
    const stages = isRace && (race.stages || []).length ? race.stages : (catalogue.monuments || []).map((m, i) => ({
      number: i + 1, city: m.city, landmark: m.landmark, status: 'unplanned', starts_at: null, ends_at: null,
      mission: null, results: [], monument: { key: m.key, title: m.title, rule: m.rule, conquered: [], progress: {} },
    }));

    /* Horaires d'une étape : ceux des étapes planifiées s'ils sont tous identiques, sinon par défaut. */
    let hours;
    const planned = stages.filter((s) => s.starts_at && s.ends_at);
    if (planned.length) {
      const labels = planned.map((s) => `${RaceUI().hourLabel(s.starts_at)}|${RaceUI().hourLabel(s.ends_at)}`);
      const same = labels.every((l) => l === labels[0]);
      const [start, end] = labels[0].split('|');
      const startHour = new Date(Date.parse(planned[0].starts_at)).getHours();
      const before = RaceUI().hourLabel(new Date(Date.parse(planned[0].starts_at) - 3600000).toISOString());
      hours = { start, end, same, evening: startHour >= 16, before };
    } else {
      const start = catalogue.default_start || '18:00';
      const m = /^(\d{1,2}):(\d{2})$/.exec(start);
      const before = m ? hhmm(`${(parseInt(m[1], 10) + 23) % 24}:${m[2]}`) : '';
      hours = { start: hhmm(start), end: hhmm(catalogue.default_end || '00:00'), same: true, evening: true, before };
    }

    const p = (race && race.points) || {};
    const points = {
      places: Array.isArray(p.places) && p.places.length ? p.places : [10, 7, 5, 3, 2, 1],
      mission: p.mission !== undefined ? p.mission : 3,
      monument: p.monument !== undefined ? p.monument : 10,
    };

    const players = ((state && state.players) || []).filter((pl) => pl.active !== false).length;
    const teams = (state && state.teams) || [];
    const duos = teams.length ? teams.length : (players >= 2 ? Math.floor(players / 2) : 0);

    return {
      race, state, catalogue, isRace, challenge, stages, hours, points, players, duos,
      hasTeams: teams.length > 0,
      page: data.page || 'regles',
      edition: Number(data.edition) || null,
      kickers: !!data.kickers,
      maxPlayers: Number(data.maxPlayers) || 0,
      quota: (race && race.games_per_stage) || challenge.games_per_day || App.gamesPerDay || 10,
      malus: malusOf(catalogue),
      delay: catalogue.provisional_minutes || 30,
    };
  }

  /* Titre de section, avec un surtitre (accueil) au-dessus. */
  function head(c, kicker, title, id) {
    return `${c.kickers && kicker ? `<span class="rg-kicker">${esc(kicker)}</span>` : ''}<h2 class="rg-h2"${id ? ` id="${esc(id)}"` : ''}>${esc(title)}</h2>`;
  }

  function title(c) {
    const list = c.stages;
    return list.length >= 2 ? `La course de ${list[0].city} à ${list[list.length - 1].city}` : 'La course par étapes';
  }

  function lead(c, opts) {
    opts = opts || {};
    const n = c.stages.length;
    const h = c.hours;
    const evening = h.evening ? plural(n, 'soir') : plural(n, 'jour');
    let text = `${evening}, ${plural(n, 'ville')}${c.duos ? `, ${plural(c.duos, 'duo')}` : ''}, et on joue toujours à deux. Chaque ${h.evening ? 'soir' : 'jour'} est une étape : les LP de l’étape font la course, et la mission du soir ou le monument de la ville peuvent tout renverser.`;
    if (opts.malus && c.malus.cards.length) {
      text += ` Nouveauté${c.edition > 1 ? ` de l’édition ${c.edition}` : ''} : les fiches malus, pour mettre des bâtons dans les roues des autres duos.`;
    }
    return text;
  }

  /* Tuiles des chiffres clés (valeur, légende). `maxPlayers` (accueil) : tant que toutes les places ne
     sont pas prises et que les duos ne sont pas formés, la 1re tuile compte les inscrits. */
  function statTiles(c) {
    const n = c.stages.length;
    const h = c.hours;
    const monuments = c.stages.filter((s) => s.monument).length;
    let first;
    if (c.maxPlayers && !c.hasTeams && c.players < c.maxPlayers) {
      first = c.players ? [plural(c.players, 'joueur'), 'inscrits pour l’instant'] : [plural(c.maxPlayers, 'place'), 'à prendre'];
    } else if (c.duos) {
      first = [plural(c.duos, 'duo'), c.players ? plural(c.players, 'joueur') : 'tirés à la roue'];
    } else {
      first = [c.players ? plural(c.players, 'joueur') : 'Des duos', c.players ? 'inscrits pour l’instant' : 'tirés à la roue'];
    }
    const tiles = [
      first,
      [plural(n, 'étape'), h.evening ? 'une par soir' : 'une par jour'],
      [h.same ? `${h.start} → ${h.end}` : 'Horaires variables', 'la durée d’une étape'],
      [plural(monuments, 'monument'), 'à conquérir'],
    ];
    if (c.malus.cards.length) {
      const parades = c.malus.cards.filter((card) => card.kind === 'protection').length;
      const traps = c.malus.cards.length - parades;
      const tight = (text) => text.replace(' ', NBSP);
      tiles.push([plural(c.malus.cards.length, 'fiche'), parades && traps ? `malus : ${tight(plural(traps, 'piège'))}, ${tight(plural(parades, 'parade'))}` : 'malus à jouer sur les autres duos']);
    }
    return tiles;
  }

  function statsHtml(c) {
    return `<div class="rg-stats">${statTiles(c).map(([v, l]) => `<div class="rg-stat"><div class="rg-stat-value">${esc(v)}</div><div class="rg-stat-label">${esc(l)}</div></div>`).join('')}</div>`;
  }

  /* ------------------------------------------------------------------ */
  /* Sections                                                             */
  /* ------------------------------------------------------------------ */
  function hero(c) {
    return `<section class="rg-hero">
      <span class="rg-kicker">${esc(c.challenge.name || 'Pékin Express LoL')} · la course par étapes</span>
      <h1 class="rg-title">${esc(title(c))}</h1>
      <p class="rg-lead">${esc(lead(c))}</p>
      ${statsHtml(c)}
    </section>`;
  }

  function oneliner(c) {
    const list = c.stages;
    const last = list[list.length - 1];
    const h = c.hours;
    return `<section class="rg-oneliner">
      <span class="rg-kicker">La règle en une phrase</span>
      ${c.kickers ? '<h2 class="sr-only">Le principe</h2>' : ''}
      <p class="rg-oneliner-text">Chaque ${h.evening ? 'soir' : 'jour'} est une étape. Le duo qui gagne le plus de LP pendant l’étape marque le plus de points. À l’arrivée à ${esc(last ? last.city : 'la dernière ville')}, le duo qui a le plus de points gagne Pékin Express.</p>
      <p class="muted">Seules les parties jouées en duo comptent. ${c.malus.cards.length
        ? `Tout le reste est calculé par le site : à part les fiches malus que vous jouez${c.malus.legendaries.length ? ' (et les champions que vous ne possédez pas, si une légendaire vous en impose)' : ''}, vous n’avez rien à déclarer, il suffit de jouer ensemble.`
        : 'Tout le reste est calculé et vérifié par le site : vous n’avez rien à déclarer, il suffit de jouer ensemble.'}</p>
    </section>`;
  }

  /* Riposte contre une légendaire : seulement avec sa parade (nom du catalogue), sinon jamais */
  function riposteNote(m) {
    if (!m.legendaries.length) return '';
    return m.counter ? `, et contre une légendaire seulement avec la fiche ${esc(m.counter.name)}` : ', sauf contre une légendaire';
  }

  function steps(c) {
    const h = c.hours;
    const p = c.points;
    const endLabel = h.end === 'minuit' ? 'Minuit' : h.end;
    const card = (icon, tone, label, cardTitle, text) => `<article class="rg-card">
        <div class="rg-step-head"><span class="rg-step-icon is-${tone}">${RaceUI().icon(icon, { size: 22 })}</span><strong class="rg-step-label is-${tone}">${label}</strong></div>
        <h3>${cardTitle}</h3>
        <p>${text}</p>
      </article>`;
    const malusCard = c.malus.cards.length
      ? card('clock', 'red', `${esc(h.same && h.before ? h.before : '1 h avant')} · dès l’étape 2`, 'Les fiches malus sont dévoilées', `Chaque malus joué est annoncé sur Discord avec son expéditeur. Le duo visé peut riposter jusqu’au départ${riposteNote(c.malus)}.`)
      : '';
    return `<section class="rg-section">
      ${head(c, h.same ? `${h.start} → ${h.end}` : 'Le déroulé', 'Une étape, comment ça se passe')}
      <div class="rg-cards${malusCard ? ' rg-cards-4' : ''}">
        ${malusCard}
        ${card('mail', 'gold', `${esc(h.same ? h.start : 'Le départ')} · le départ`, 'L’enveloppe s’ouvre', `Le bot annonce l’étape sur Discord : la ville ${h.evening ? 'du soir' : 'du jour'}, sa mission (+${esc(String(p.mission))}) et son monument à conquérir (+${esc(String(p.monument))}).`)}
        ${card('trend', 'green', h.evening ? 'Pendant la soirée' : 'Pendant l’étape', 'Vous jouez, le site compte', 'Parties classées Solo/Duo, toujours à deux dans la même équipe. Le classement de l’étape, la mission et le monument se suivent en direct sur la page <a href="/dashboard">Classement</a>.')}
        ${card('flag', 'blue', `${esc(h.same ? endLabel : 'La fin')} · l’arrivée`, 'Les points tombent', `Le bot poste le podium de l’étape, les missions réussies, le monument conquis et le classement général (${esc(String(c.delay))} min après l’arrivée, le temps que Riot envoie les derniers résultats). ${c.malus.crates ? 'Une fois le classement corrigé publié, les caisses s’ouvrent en direct : une caisse par duo qui a joué (sauf à l’arrivée finale). ' : ''}Rendez-vous à l’étape suivante, dans la ville d’après.`)}
      </div>
    </section>`;
  }

  function points(c) {
    const p = c.points;
    const places = p.places;
    const duos = c.duos;
    let note;
    if (duos && duos <= places.length && places[duos - 1] > 0) note = `Avec ${plural(duos, 'duo')}, même le dernier de l’étape marque ${plural(places[duos - 1], 'point')}, s’il a joué.`;
    else note = `Au-delà de la ${ordinal(places.length)} place : 0 point.`;
    note += ` Un duo qui ne joue pas pendant l’étape ne marque rien. Les LP repartent de zéro à chaque étape : un duo distancé peut se refaire dès ${c.hours.evening ? 'le soir suivant' : 'l’étape suivante'} (ses points au général restent acquis).`;
    let example = '';
    if (places.length >= 2) {
      const total = places[1] + p.mission + p.monument;
      const cmp = total > places[0] ? 'plus que' : total === places[0] ? 'autant que' : 'un peu moins que';
      example = `<p class="rg-example">Exemple : 2e de l’étape (${esc(String(places[1]))}) + mission (${esc(String(p.mission))}) + monument (${esc(String(p.monument))}) = <strong>${esc(String(total))} points</strong>, ${cmp} le vainqueur de l’étape qui n’aurait rien d’autre (${esc(String(places[0]))}).</p>`;
    }
    return `<section class="rg-section">
      ${head(c, 'Le barème', 'Les points')}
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
      ${c.kickers ? '<p class="rg-note">Au général, on additionne les points de toutes les étapes.</p>' : ''}
    </section>`;
  }

  function route(c) {
    if (!c.isRace || !(c.race.stages || []).length) return '';
    const race = c.race;
    const UI = RaceUI();
    const planned = race.stages.filter((s) => s.starts_at).length;
    const first = race.stages[0];
    const last = race.stages[race.stages.length - 1];
    const intro = race.stages.length >= 2
      ? `Départ de ${first.city}, arrivée à ${last.city} : une ville par ${c.hours.evening ? 'soir' : 'jour'}, un monument par ville.`
      : '';
    return `<section class="rg-section">
      ${head(c, c.hours.evening ? `${plural(race.stages.length, 'ville')}, ${plural(race.stages.length, 'soir')}` : plural(race.stages.length, 'ville'), 'La route')}
      ${c.kickers && intro ? `<p class="rg-intro">${esc(intro)}</p>` : ''}
      ${planned ? '' : '<p class="rg-intro">Les dates des étapes ne sont pas encore fixées par l’organisateur.</p>'}
      <div class="rg-route">
        <section class="card race-route-card" aria-label="Carte de la route">${UI.routeMap(race)}</section>
        <section class="card race-route-card rg-calendar" aria-label="Calendrier des étapes">
          <div class="race-card-head"><h3 class="race-h2">Le calendrier</h3><span class="muted">${esc(plural(race.stages.length, 'étape'))}</span></div>
          <ol class="race-steps">${race.stages.map((s) => {
            const st = UI.monumentState(s);
            const mon = st.key === 'open' ? `monument ${st.html}` : st.html;
            const cls = s.status === 'live' ? 'is-live' : UI.isDone(s) ? 'is-done' : UI.isLast(race, s) ? 'is-final' : 'is-todo';
            return `<li class="rs-step ${cls}">
              <span class="rs-num" aria-hidden="true">${esc(String(s.number))}</span>
              <span class="rs-step-main"><strong>${esc(s.city)}${s.landmark ? ` · ${esc(s.landmark)}` : ''}</strong><span class="rs-step-sub">${esc(UI.windowLabel(s))}${mon ? ` · <span class="rs-mon is-${st.key}">${mon}</span>` : ''}</span></span>
              ${s.status === 'live' ? '<span class="rs-step-right is-live">En cours</span>' : ''}
            </li>`;
          }).join('')}</ol>
        </section>
      </div>
    </section>`;
  }

  function monuments(c) {
    const UI = RaceUI();
    const list = c.stages;
    const p = c.points;
    const first = p.places[0];
    const vs = p.monument === first ? 'autant qu’une victoire d’étape'
      : p.monument > first ? `plus qu’une victoire d’étape (${first})` : `une victoire d’étape en rapporte ${first}`;
    const cards = list.map((s, i) => {
      const m = s.monument;
      const finale = list.length > 1 && i === list.length - 1;
      const stageLabel = `${finale ? 'Finale' : `Étape${NBSP}${s.number}`}${NBSP}·${NBSP}${s.city}`;
      if (!m) {
        return `<article class="rg-card rg-monument${finale ? ' is-finale' : ''}">
          <div class="rg-mon-stage">${esc(stageLabel)}</div>
          <div class="rg-mon-head">${UI.landmarkIcon(null, { size: 64 })}<div><div class="rg-mon-name">${esc(s.landmark || s.city)}</div></div></div>
          <p class="rg-rule">Pas de monument à conquérir à cette étape.</p>
        </article>`;
      }
      const conq = UI.conquerors(s);
      let stateHtml = '';
      if (c.isRace) {
        if (conq.length) stateHtml = `<span class="rg-mon-state is-conquered">${UI.icon('flag', { size: 15 })}Conquis par ${conq.map((x) => `<span class="race-team-name">${esc(x.name)}</span>`).join(' & ')}</span>`;
        else if (UI.isDone(s)) stateHtml = '<span class="rg-mon-state">Invaincu</span>';
        else if (s.status === 'live') stateHtml = '<span class="rg-mon-state" style="color:var(--green)">En jeu en ce moment</span>';
      }
      const date = c.isRace ? `<div class="rg-mon-date">${esc(UI.windowLabel(s))}</div>` : '';
      return `<article class="rg-card rg-monument${finale ? ' is-finale' : ''}">
        <div class="rg-mon-stage">${esc(stageLabel)}</div>
        <div class="rg-mon-head">${UI.landmarkIcon(m.key, { size: 64 })}<div><div class="rg-mon-name">${esc(s.landmark || s.city)}</div>${date}</div></div>
        <h3>${esc(m.title)}</h3>
        <p class="rg-rule">${esc(m.rule)}</p>
        ${FLAVOR[m.key] ? `<p class="rg-mon-flavor">${esc(FLAVOR[m.key])}</p>` : ''}
        ${stateHtml}
      </article>`;
    }).join('');
    return `<section class="rg-section">
      ${head(c, 'Les quêtes', 'Les monuments')}
      <p class="rg-intro">Chaque ville cache un monument. Sa quête est très dure : le premier duo qui la réussit pendant l’étape conquiert le monument et gagne <strong>${esc(plural(p.monument, 'point'))}</strong>, ${esc(vs)}. Un seul conquérant par monument. Si personne n’y arrive, le monument reste invaincu.</p>
      <div class="rg-cards">${cards}</div>
      <p class="rg-note">KDA = (kills + assists) ÷ morts, avec au moins 1 mort au dénominateur. Seules les parties comptées de l’étape valent pour la quête. Si plusieurs duos réussissent la quête, c’est la partie terminée la première qui l’emporte ; deux duos qui la réussissent dans des parties terminées au même moment se partagent le monument.</p>
    </section>`;
  }

  function missions(c) {
    const list = c.catalogue.missions || [];
    const p = c.points;
    const picked = {};
    if (c.isRace) {
      (c.race.stages || []).forEach((s) => {
        if (s.mission && s.mission.key) (picked[s.mission.key] = picked[s.mission.key] || []).push(s);
      });
    }
    const hidden = c.isRace ? (c.race.stages || []).filter((s) => !s.mission).length : 0;
    const cards = list.map((m) => {
      const where = picked[m.key] || [];
      return `<div class="rg-mission${where.length ? ' is-picked' : ''}">
        ${where.length ? `<span class="rg-mission-stages">${where.map((s) => esc(`Étape ${s.number} · ${s.city}`)).join(' · ')}</span>` : ''}
        ${c.kickers ? `<span class="rg-mission-icon">${RaceUI().icon('mail', { size: 20 })}</span>` : ''}
        <strong>${esc(m.title)}</strong>
        <span>${esc(m.description)}</span>
      </div>`;
    }).join('');
    return `<section class="rg-section">
      ${head(c, 'L’enveloppe du soir', 'La mission du soir')}
      <p class="rg-intro">Chaque étape a sa mission : <strong>+${esc(String(p.mission))}</strong> pour chaque duo qui la réussit dans une partie comptée de l’étape (une victoire, toujours). L’organisateur peut la choisir à l’avance ; sinon elle est tirée au sort au départ de l’étape (l’enveloppe), sans retomber sur une mission déjà tirée tant qu’il en reste.${hidden ? ` ${esc(plural(hidden, 'enveloppe reste', 'enveloppes restent'))} à ouvrir.` : ''}</p>
      <div class="rg-missions">${cards}</div>
    </section>`;
  }

  /* Fiches malus : tout le texte vient du catalogue (app/services/malus.py). */
  const lower = (s) => String(s || '').toLowerCase();
  const slug = (s) => lower(s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'x';

  function countLabel(n, label) {
    const word = lower(label);
    return `${n} ${n >= 2 && !/[sx]$/.test(word) ? `${word}s` : word}`;
  }

  function malusCard(card, labels) {
    const rarityLabel = card.rarity_label || (labels.rarity || {})[card.rarity] || card.rarity || '';
    const kindLabel = card.kind_label || (labels.kind || {})[card.kind] || '';
    const protection = card.kind === 'protection';
    /* Une protection ne se contrôle qu'à l'heure (avant le départ) : pas de puce « Vérifiable » */
    const checkLabel = protection ? '' : (card.check_label || (labels.check || {})[card.check] || '');
    const facts = [];
    if (card.effect) facts.push(['Effet', card.effect]);
    if (card.choice) facts.push(['Au choix du lanceur', card.choice]);
    if (card.duration) facts.push([protection ? 'Quand la jouer' : 'Durée', card.duration]);
    if (card.penalty) facts.push([card.penalty_label || (protection ? 'Attention' : 'Sanction'), card.penalty]);
    const bot = card.check === 'bot';
    const id = `mc-${slug(card.key || card.name)}`;
    return `<article class="mc-card is-${slug(card.rarity)} is-${slug(card.kind || 'malus')}" role="listitem" aria-labelledby="${id}">
      <div class="mc-top">${rarityLabel ? `<span class="mc-rarity">${esc(rarityLabel)}</span>` : ''}${kindLabel ? `<span class="mc-kind">${esc(kindLabel)}</span>` : ''}</div>
      ${card.emoji ? `<div class="mc-emoji" aria-hidden="true">${esc(card.emoji)}</div>` : ''}
      <h3 class="mc-name" id="${id}">${esc(card.name)}</h3>
      ${card.tagline ? `<p class="mc-tagline">${esc(card.tagline)}</p>` : ''}
      <dl class="mc-facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
      ${checkLabel ? `<div class="mc-foot"><span class="chip ${bot ? 'chip-green' : 'chip-gold'}">${bot ? RaceUI().icon('check', { size: 14, stroke: 2.6 }) : '<span aria-hidden="true">🤝</span>'}${esc(checkLabel)}</span></div>` : ''}
    </article>`;
  }

  /* La caisse Fret Express en démonstration (CaisseStage la monte dans .cx-demo-stage) : rien n'est
     tiré par le serveur, rien n'est gagné. Les vraies caisses s'ouvrent sur la page /caisse. */
  function crateDemo(c, m) {
    const cr = m.crates;
    if (!cr) return '';
    // Une rareté sans fiche au catalogue ne peut pas sortir : on ne l'affiche pas
    const rarities = new Set(m.cards.map((card) => card.rarity));
    const kinds = cr.kinds.map((k) => {
      const odds = k.odds.filter((o) => o.pct > 0 && rarities.has(o.rarity));
      const bar = odds.map((o) => `<span class="is-${slug(o.rarity)}" style="--pct:${o.pct}"></span>`).join('');
      const text = odds.map((o) => `${String(o.pct).replace('.', ',')} % ${o.rarity}`).join(' · ');
      return `<li class="cx-kind" data-kind="${esc(k.key)}"><span class="cx-kind-emoji" aria-hidden="true">${esc(k.emoji || '📦')}</span><span class="cx-kind-text"><strong>${esc(k.name)}</strong>${k.who ? `<span class="cx-kind-who">${esc(k.who)}</span>` : ''}</span><span class="cx-odds-bar" aria-hidden="true">${bar}</span><span class="cx-odds-text">${esc(text)}</span></li>`;
    }).join('');
    return `<div class="cx-demo" data-caisse-demo>
        <div class="cx-demo-stage"></div>
        <aside class="cx-demo-side">
          ${c.kickers ? '<span class="rg-kicker">Comment on gagne une fiche</span>' : ''}
          <h3 class="cx-demo-title">${esc(cr.name || 'La caisse Fret Express')}</h3>
          <p>À l’arrivée des étapes, chaque duo ouvre sa caisse en direct. Le tapis défile, ralentit et s’arrête sous le portique : c’est sa fiche.</p>
          <ul class="cx-kinds">${kinds}</ul>
          <p class="help">Démo : rien n’est gagné, rien n’est compté. Les vraies caisses s’ouvrent sur la page <a href="/caisse">Caisse</a>.</p>
        </aside>
      </div>`;
  }

  function malus(c) {
    const m = c.malus;
    const headHtml = head(c, 'Pièges et parades', 'Les fiches malus', 'rg-malus-title');
    if (!m.cards.length) {
      return `<section class="rg-section pe-malus" aria-labelledby="rg-malus-title">
        ${headHtml}
        <div class="mc-backs" aria-hidden="true"><span class="mc-back">?</span><span class="mc-back">?</span><span class="mc-back">?</span></div>
        <p class="rg-intro">Les fiches malus seront dévoilées avant le départ.</p>
      </section>`;
    }
    const labels = m.labels || {};
    const counts = [];
    counts.push(`<span class="chip chip-lg">${esc(plural(m.cards.length, 'fiche'))}</span>`);
    const byKind = {};
    const byRarity = {};
    m.cards.forEach((card) => {
      byKind[card.kind] = (byKind[card.kind] || 0) + 1;
      byRarity[card.rarity] = (byRarity[card.rarity] || 0) + 1;
    });
    const inOrder = (order, counted) => order.filter((k) => counted[k]).concat(Object.keys(counted).filter((k) => order.indexOf(k) < 0));
    const kindParts = inOrder(m.kindOrder, byKind).map((k) => countLabel(byKind[k], (labels.kind || {})[k] || k));
    const rarityKeys = inOrder(m.rarityOrder, byRarity);
    if (kindParts.length > 1) counts.push(`<span class="chip chip-lg">${esc(kindParts.join(' · '))}</span>`);
    /* Une puce par rareté, dans l'ordre du catalogue, avec la couleur du bandeau de ses fiches */
    rarityKeys.forEach((k) => {
      counts.push(`<span class="chip chip-lg mc-chip is-${slug(k)}">${esc(countLabel(byRarity[k], (labels.rarity || {})[k] || k))}</span>`);
    });
    const rules = [['earn', 'Comment on en gagne'], ['play', 'Comment on la joue'], ['limits', 'Les limites']]
      .filter(([key]) => Array.isArray(m.rules[key]) && m.rules[key].length)
      .map(([key, label]) => `<article class="rg-card mc-rule">
        <h3>${esc(label)}</h3>
        <ul>${m.rules[key].map((line) => `<li>${esc(line)}</li>`).join('')}</ul>
      </article>`).join('');
    const check = labels.check || {};
    const legend = [];
    if (check.bot) legend.push(`<strong>${esc(check.bot)}</strong> : champion, rôle, bans, balises, durée… le site enregistre les stats de chaque partie, l’organisateur n’a qu’à vérifier.`);
    if (check.honneur) legend.push(`<strong>${esc(check.honneur)}</strong> : impossible à vérifier avec les stats de la partie, on vous fait confiance.`);
    const summary = m.summary.length
      ? `<div class="mc-summary"><strong>En bref</strong><ol>${m.summary.map((line) => `<li>${esc(line)}</li>`).join('')}</ol></div>`
      : '';
    /* Légendaires : leurs cas limites, repliés sous les fiches (questions et réponses du catalogue) */
    const g = m.guide;
    const first = g ? g.cards[0] : null;
    const emojis = g ? g.cards.map((card) => card.emoji).filter(Boolean).join(' ') : '';
    const guide = g
      ? `<details class="mc-guide is-${slug(first.rarity)}">
        <summary class="mc-guide-summary">${emojis ? `<span class="mc-guide-emoji" aria-hidden="true">${esc(emojis)}</span>` : ''}<span class="mc-guide-title">${esc(g.title)}</span>${first.rarity_label ? `<span class="mc-guide-rarity">${esc(first.rarity_label)}</span>` : ''}</summary>
        <ul class="mc-guide-list">${g.rules.map((r) => `<li>${r.title ? `<strong>${esc(r.title)}</strong> : ` : ''}${esc(r.text)}</li>`).join('')}</ul>
      </details>`
      : '';
    return `<section class="rg-section pe-malus" aria-labelledby="rg-malus-title">
      ${headHtml}
      ${m.intro ? `<p class="rg-intro">${esc(m.intro)}</p>` : ''}
      ${summary}
      <div class="mc-count">${counts.join('')}</div>
      ${rules ? `<div class="rg-cards mc-rules" role="region" tabindex="0" aria-label="Les règles des fiches">${rules}</div>` : ''}
      ${m.blankGame ? `<p class="rg-note mc-blank">${esc(m.blankGame)}</p>` : ''}
      ${crateDemo(c, m)}
      <div class="mc-grid" role="list" tabindex="0" aria-label="Les ${esc(String(m.cards.length))} fiches">${m.cards.map((card) => malusCard(card, labels)).join('')}</div>
      ${legend.length ? `<p class="rg-note">${legend.join(' ')}</p>` : ''}
      ${guide}
    </section>`;
  }

  function countItems(c, short) {
    const ch = c.challenge;
    const h = c.hours;
    const q = c.quota;
    const items = [
      ['is-key', '<strong>Toujours en duo.</strong> Seules les parties classées Solo/Duo où les deux joueurs sont ensemble, dans la même équipe, comptent. Une partie jouée seul, en Flex ou contre son coéquipier ne compte pas : ni LP, ni mission, ni monument.'],
    ];
    if (ch.duo_rank_check !== false) items.push(['', '<strong>Duos compatibles.</strong> Riot limite l’écart de rang pour jouer en duo (un Argent ne peut pas jouer avec un Diamant) : la roue ne forme que des duos qui peuvent jouer ensemble.']);
    items.push(['', `<strong>Une partie compte pour l’étape</strong> si elle se termine pendant l’étape${h.same ? `, entre ${esc(h.start)} et ${esc(h.end)}` : ''}. Une partie terminée en dehors des étapes ne compte pas.`]);
    let quotaText = `<strong>${esc(plural(q, 'partie comptée', 'parties comptées'))} par duo et par étape.</strong> Les premières terminées comptent ; au-delà, elles ne comptent plus (« hors quota »).`;
    const jokers = Number(ch.jokers_per_team || 0);
    const extra = Number(ch.joker_extra_games || (c.race && c.race.joker_extra_games) || 0);
    if (jokers > 0 && extra > 0) quotaText += ` Joker : ${esc(plural(jokers, 'fois', 'fois'))} par duo, ${esc(plural(extra, 'partie', 'parties'))} de plus sur l’étape, pour les parties terminées après son activation.`;
    items.push(['', quotaText]);
    if (short) {
      items.push(['', `<strong>Les remakes ne comptent pas</strong>, et le bonus de double LP (Aegis) est retiré${c.edition > 1 ? ', comme à l’édition précédente' : ''}.`]);
      items.push(['', '<strong>Égalité au général :</strong> le plus d’étapes gagnées, puis le plus de LP sur toute la course.']);
      return items;
    }
    items.push(['', '<strong>Les remakes ne comptent pas</strong>, ni pour les LP, ni pour les missions, ni pour les monuments.']);
    items.push(['', `<strong>Double LP (Aegis) :</strong> le bonus est retiré${c.edition > 1 ? ', comme à l’édition précédente' : ''}.`]);
    items.push(['', '<strong>LP en attente :</strong> tant que Riot n’a pas donné les LP d’une partie, elle compte 0 LP ; le classement se corrige tout seul ensuite.']);
    items.push(['', `<strong>Résultats provisoires :</strong> une étape reste provisoire ${esc(String(c.delay))} minutes après l’arrivée (les derniers résultats Riot arrivent), puis devient définitive.`]);
    items.push(['', '<strong>Égalité dans une étape :</strong> à LP égaux, le duo qui a le plus de victoires comptées passe devant.']);
    items.push(['', '<strong>Égalité au général :</strong> le plus d’étapes gagnées, puis le plus de LP sur toute la course.']);
    return items;
  }

  function counts(c) {
    return `<section class="rg-section">
      ${head(c, 'Ce qui compte, ce qui ne compte pas', 'Ce qui compte, ce qui ne compte pas')}
      <ul class="rg-rules">${countItems(c, false).map(([cls, html]) => `<li class="${cls}">${html}</li>`).join('')}</ul>
    </section>`;
  }

  /* Version courte (accueil), avec le lien vers la page complète. */
  function essentiel(c) {
    return `<section class="rg-section">
      ${head(c, 'Ce qui compte, ce qui ne compte pas', 'L’essentiel')}
      <ul class="rg-rules">${countItems(c, true).map(([cls, html]) => `<li class="${cls}">${html}</li>`).join('')}</ul>
      <p><a class="btn btn-ghost" href="/regles">Toutes les règles →</a></p>
    </section>`;
  }

  function cta(c) {
    const list = c.stages;
    const last = list[list.length - 1];
    const status = c.challenge.status || 'registration';
    const open = status === 'registration' || status === 'drawn';
    const home = c.page === 'home';
    const edition = c.edition ? `l’édition ${c.edition}` : 'l’édition';
    // Édition 1 : pas d'« éditions précédentes » ; numéro inconnu : formule générale
    let others = 'à côté des éditions précédentes';
    if (c.edition === 1) others = '';
    else if (c.edition === 2) others = 'à côté de l’édition 1';
    const full = !!(c.maxPlayers && c.players >= c.maxPlayers);
    // Duos formés : plus d'inscription, on montre les duos ; course complète : les coureurs
    const join = c.hasTeams ? 'Voir les duos' : full ? 'Voir les coureurs' : 'Rejoindre la course';
    let buttons;
    if (!open) buttons = '<a class="btn btn-primary btn-lg" href="/dashboard">Suivre la course</a><a class="btn btn-lg" href="/palmares">Le palmarès</a>';
    else if (home) buttons = `<a class="btn btn-primary btn-lg" href="#coureurs">${join}</a><a class="btn btn-lg" href="/regles">Toutes les règles</a>`;
    else buttons = `<a class="btn btn-primary btn-lg" href="/">${join}</a><a class="btn btn-lg" href="/roue">La roue des duos</a>`;
    return `<section class="rg-cta">
      <div class="rg-cta-main">
        ${home ? `<span class="rg-kicker">${esc(last ? `Et après ${last.city}` : 'À l’arrivée')}</span>` : ''}
        <h2 class="rg-h2">${home ? 'Le palmarès' : 'À l’arrivée, le palmarès'}</h2>
        <p>Le duo qui a le plus de points à ${esc(last ? last.city : 'l’arrivée')} remporte ${esc(edition)}. Trophées individuels, monuments conquis et exploits de chacun rejoignent la page <a href="/palmares">Palmarès</a>${others ? `, ${esc(others)}` : ''}.</p>
      </div>
      <div class="btn-row">${buttons}</div>
    </section>`;
  }

  function notice(c) {
    if (c.isRace || !c.race) return '';
    return `<div class="rg-notice" role="note"><strong>Format de la prochaine édition.</strong> Le challenge actuel se joue au format classique (les LP nets de chaque duo sur toute la durée, ${esc(plural(c.challenge.games_per_day || App.gamesPerDay || 10, 'partie'))} par jour et par joueur). Les règles ci-dessous sont celles de la course par étapes, avec les villes et les quêtes par défaut.</div>`;
  }

  const SECTIONS = { hero, oneliner, steps, points, route, monuments, missions, malus, counts, essentiel, cta, notice };

  window.RaceSections = {
    names: Object.keys(SECTIONS),
    readCatalogue,
    typo,
    typography,
    context,
    title,
    lead,
    statTiles,
    statsHtml,
    malusOf,
    /* Une fiche malus seule (modale « Lire la fiche » de la caisse) */
    card: (card, labels) => malusCard(card, labels || {}).replace(' role="listitem"', ''),
    render(name, data) {
      const fn = SECTIONS[name];
      if (!fn || !RaceUI()) return '';
      return fn(context(data));
    },
  };
})();
