/* Accueil : inscription, liaison des comptes, grille des places, duos. Format « race » : bandeau de
   la course (étape en cours ou à venir, compte à rebours, liens vers les règles et le classement).
   Format « race » avec la page de présentation (#pe-home, home.html) : hero de l'édition, chiffres clés,
   sommaire, sections de la course (window.RaceSections), coureurs puis duos, roue des duos (roue.js) ;
   l'ordre des sections suit data-status, et data-wheel="spinning" pendant la roue (CSS). Mode
   présentation : ?presentation=1 ou touche P. Typographie française du texte affiché : RaceSections.typography. */
(function () {
  'use strict';
  const { $, $$, api, toast, escapeHtml: esc, avatar } = window.App;
  const App = window.App;

  const DEFAULT_MAX_PLAYERS = 12;
  const maxPlayers = () => (state && state.challenge && state.challenge.max_players) || DEFAULT_MAX_PLAYERS;
  const RaceUI = window.RaceUI || null;
  let state = null;
  let race = null; // GET /api/race (format « race » seulement)
  let loading = false;

  /* Page de présentation (format « race ») : absente en format « classic ». */
  const peRoot = $('#pe-home');
  const PE = !!peRoot;
  const Sections = PE ? (window.RaceSections || null) : null;
  const catalogue = Sections ? Sections.readCatalogue('home-catalogue') : {};
  const edition = PE ? (parseInt(peRoot.dataset.edition, 10) || 1) : 1;
  let wheel = null; // GET /api/wheel (présentation seulement : statut de la roue, joueurs dessus)
  let foldState = null; // repli « Tous les coureurs » déjà réglé pour ce statut

  const els = {
    name: $('#hero-name'),
    status: $('#hero-status'),
    count: $('#hero-count'),
    cta: $('#hero-cta'),
    registerCard: $('#register-card'),
    form: $('#register-form'),
    formError: $('#register-error'),
    submit: $('#register-submit'),
    demoFill: $('#btn-demo-fill'),
    demoCard: $('#demo-card'),
    duosSection: $('#duos-section'),
    duosGrid: $('#duos-grid'),
    duosHint: $('#duos-hint'),
    slots: $('#slots'),
    playersHint: $('#players-hint'),
    side: $('#home-side'),
    root: $('#home-root'),
    raceBanner: $('#race-banner'),
  };
  if (PE) {
    Object.assign(els, {
      kicker: $('#pe-kicker'),
      lead: $('#pe-lead'),
      phone: $('#pe-phone'),
      stats: $('#pe-stats'),
      toc: $('#pe-toc'),
      tocLinks: $('#pe-toc-links'),
      presentToggle: $('#pe-present-toggle'),
      course: $('#course'),
      coureursTitle: $('#pe-coureurs-title'),
      coureursCount: $('#pe-coureurs-count'),
      tocCoureurs: $('#pe-toc-coureurs'),
      playersFold: $('#pe-players-fold'),
      playersSummary: $('#pe-players-summary'),
      wheelNote: $('#pe-wheel-note'),
      fullNote: $('#pe-full-note'),
      roueIntro: $('#pe-roue-intro'),
    });
  }

  /* ------------------------------------------------------------------ */
  function linkedPlayers(players) {
    return players.filter((p) => p.active !== false && p.is_linked);
  }

  function playerById(id) {
    return (state.players || []).find((p) => p.id === id);
  }

  function renderHero() {
    if (PE) { renderPeHero(); return; }
    const c = state.challenge || {};
    const players = state.players || [];
    els.name.textContent = c.name || 'Pékin Express LoL';
    els.status.innerHTML = App.statusChip(c.status, c.start_at);
    const active = players.filter((p) => p.active !== false);
    els.count.innerHTML = `<strong>${active.length}</strong> / ${Math.max(maxPlayers(), active.length)} joueurs`;

    const status = c.status || 'registration';
    const linked = linkedPlayers(players);
    const teams = state.teams || [];
    let html = '';
    if (status === 'registration') {
      html += '<a class="btn btn-primary btn-lg" href="/duos" id="cta-duos">🤝 Voir les duos</a>';
      if (teams.length) {
        html += `<span class="help">${teams.length} ${teams.length > 1 ? 'duos formés' : 'duo formé'} · ${linked.length} ${linked.length > 1 ? 'joueurs liés' : 'joueur lié'}. L'organisateur compose les duos dans l'Admin.</span>`;
      } else {
        html += `<span class="help">L'organisateur compose les duos dans <a href="/admin#duos">l'Admin</a>.${linked.length < players.filter((p) => p.active !== false).length ? ' Pense à lier ton compte avant.' : ''}</span>`;
      }
    } else if (status === 'drawn') {
      html += '<div class="btn-row"><a class="btn" href="/duos">🤝 Voir les duos</a><a class="btn" href="/dashboard">Voir le classement</a><button type="button" class="btn btn-primary btn-lg" id="cta-start">🚀 Démarrer le challenge</button></div>';
      html += '<span class="help">Réservé à l\'organisateur : lance le suivi des parties.</span>';
    } else if (status === 'running') {
      html += '<div class="btn-row"><a class="btn" href="/duos">🤝 Les duos</a><a class="btn btn-primary btn-lg" href="/dashboard">Voir le classement</a></div>';
      if (c.start_at) html += `<span class="help">${Date.parse(c.start_at) > Date.now() ? 'Démarre' : 'Démarré'} ${esc(App.formatDateTime(c.start_at))}${c.end_at ? ` · fin ${esc(App.formatDateTime(c.end_at))}` : ''}</span>`;
    } else {
      html += '<div class="btn-row"><a class="btn" href="/duos">🤝 Les duos</a><a class="btn btn-primary btn-lg" href="/dashboard">Voir le classement final</a></div>';
    }
    els.cta.innerHTML = html;

    const startBtn = $('#cta-start');
    if (startBtn) startBtn.addEventListener('click', () => startChallenge(startBtn));
  }

  function renderSlots() {
    const players = (state.players || []).slice().sort((a, b) => (a.id || 0) - (b.id || 0));
    const status = (state.challenge && state.challenge.status) || 'registration';
    const total = Math.max(maxPlayers(), players.length);
    const teamById = {};
    (state.teams || []).forEach((t) => { teamById[t.id] = t; });
    let html = '';
    for (let i = 0; i < total; i++) {
      const p = players[i];
      if (!p) {
        html += `<div class="card slot slot-empty"><span class="slot-num">Place ${i + 1}</span><span>Place libre</span></div>`;
        continue;
      }
      const team = p.team_id ? teamById[p.team_id] : null;
      const color = team ? team.color : (p.rank_color || App.rankColor(p.tier));
      const inactive = p.active === false;
      html += `<div class="card slot ${inactive ? 'is-stale' : ''}" data-player-id="${p.id}">
        <div class="slot-head">
          ${avatar({ name: p.display_name, src: p.icon_url, color, size: 'lg' })}
          <div class="grow">
            <div class="slot-name truncate"><a href="/player/${p.id}" style="color:inherit">${esc(p.display_name)}</a></div>
            <div class="slot-riot truncate">${p.riot_id ? esc(p.riot_id) : '<span class="muted">Compte non renseigné</span>'}</div>
            <div class="rank" style="--rank-color:${esc(p.rank_color || App.rankColor(p.tier))}${PE ? '' : ';font-size:13px'}">${App.rankEmblem(p.rank_emblem_url, 'sm', App.tierName(p.tier))}${esc(p.rank_label || App.formatRank(p.tier, p.rank, p.lp))}</div>
          </div>
        </div>
        ${p.link_error && !p.is_linked ? `<div class="link-error">⚠ ${esc(p.link_error)}</div>` : ''}
        ${!p.is_linked && status !== 'finished' ? `
          <form class="slot-link-form" data-link-form="${p.id}">
            <input type="text" name="riot_id" placeholder="Pseudo#TAG" value="${esc(p.riot_id || '')}" aria-label="Riot ID de ${esc(p.display_name)}" autocapitalize="off" spellcheck="false">
            <button type="submit" class="btn btn-sm btn-primary">Lier mon compte</button>
          </form>` : ''}
        <div class="slot-foot">
          ${team ? `<span class="chip chip-team" style="--team-color:${esc(team.color)}"><span class="swatch"></span>${esc(team.name)}</span>` : inactive ? '<span class="chip">Inactif</span>' : '<span></span>'}
          ${p.is_linked ? '<span class="chip chip-green">✓ Compte lié</span>' : '<span class="chip chip-gold">À lier</span>'}
        </div>
      </div>`;
    }
    if (PE) { placeSlots(html); return; }
    els.slots.innerHTML = html;
    $$('[data-link-form]', els.slots).forEach((form) => form.addEventListener('submit', onLink));
  }

  function renderDuos() {
    const teams = (state.teams || []).slice().sort((a, b) => (a.slot || 0) - (b.slot || 0));
    const status = (state.challenge && state.challenge.status) || 'registration';
    if (!teams.length) {
      els.duosSection.hidden = true;
      return;
    }
    els.duosSection.hidden = false;
    if (PE) { renderPeDuos(teams, status); return; }
    els.duosHint.innerHTML = {
      registration: 'Composés par l\'organisateur · <a href="/duos">toutes les stats →</a>',
      drawn: 'En attente du départ · <a href="/duos">toutes les stats →</a>',
      running: (state.challenge && state.challenge.start_at && Date.parse(state.challenge.start_at) > Date.now()
        ? `Départ ${esc(App.formatDateTime(state.challenge.start_at))}`
        : 'Le challenge est en cours') + ' · <a href="/duos">toutes les stats →</a>',
    }[status] || 'Classement final disponible · <a href="/duos">toutes les stats →</a>';
    els.duosGrid.innerHTML = teams.map(duoCardHtml).join('');
  }

  function duoCardHtml(t) {
    const players = (t.player_ids || []).map(playerById).filter(Boolean);
    return `<a class="card duo-card" href="/duos#duo-${t.id}" style="--team-color:${esc(t.color)}" aria-label="${esc(t.name)} : voir les stats du duo">
        <div class="duo-name"><span class="swatch"></span>${esc(t.name)}</div>
        <div class="duo-players">
          ${players.length ? players.map((p) => `<div class="duo-player">
            ${avatar({ name: p.display_name, src: p.icon_url, color: t.color })}
            <div class="grow truncate"><div class="name">${esc(p.display_name)}</div>
            <div class="sub rank" style="--rank-color:${esc(p.rank_color || App.rankColor(p.tier))}">${App.rankEmblem(p.rank_emblem_url, 'sm', App.tierName(p.tier))}${esc(p.rank_label || App.formatRank(p.tier, p.rank, p.lp))}</div></div>
          </div>`).join('') : '<div class="duo-player muted">Aucun joueur pour l\'instant</div>'}
        </div>
        <div class="duo-arrow">Voir les stats du duo →</div>
      </a>`;
  }

  function renderLayout() {
    if (PE) { renderPeLayout(); return; }
    const status = (state.challenge && state.challenge.status) || 'registration';
    // Même règle que l'API (REGISTRATION_OPEN_STATUSES = registration + drawn + running) : un
    // joueur arrivé en retard peut s'inscrire et lier son compte jusqu'à la fin du challenge.
    const registration = status !== 'finished';
    els.registerCard.hidden = !registration;
    if (els.demoCard) els.demoCard.hidden = !registration;
    els.side.hidden = !registration;
    els.root.classList.toggle('home-layout', registration);
    els.playersHint.textContent = registration
      ? (status === 'running'
        ? 'Challenge en cours : un joueur en retard peut encore s’inscrire, puis l’organisateur le place dans un duo.'
        : 'Chaque joueur lie son compte LoL pour être suivi.')
      : 'Les inscriptions sont closes.';
  }

  function render() {
    if (!state) return;
    if (PE) setStatus();
    renderHero();
    renderLayout();
    renderDuos();
    renderSlots();
    if (PE) {
      renderRaceBanner();
      renderPeRace();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Page de présentation (format « race », #pe-home)                     */
  /* ------------------------------------------------------------------ */
  const statusOf = () => (state && state.challenge && state.challenge.status) || 'registration';

  /* N'écrit que si le HTML change : la page se recharge toutes les 15 s, sans perdre le défilement
     du carrousel des fiches, la saisie en cours ou le focus. */
  function setHtml(el, html) {
    if (!el || el.__peHtml === html) return false;
    el.innerHTML = html;
    el.__peHtml = html;
    return true;
  }

  function sectionData() {
    return { race, state, catalogue, page: 'home', edition, kickers: true, maxPlayers: maxPlayers() };
  }

  /* data-status (ordre des sections) et data-wheel="spinning" : pendant la roue, encore en
     inscriptions, la roue remonte juste après le hero (CSS). */
  function setStatus() {
    const status = statusOf();
    const wheelState = wheel && wheel.status === 'spinning' ? 'spinning' : '';
    if (peRoot.dataset.status === status && (peRoot.dataset.wheel || '') === wheelState) return;
    keepInView(() => {
      peRoot.dataset.status = status;
      if (wheelState) peRoot.dataset.wheel = wheelState;
      else delete peRoot.dataset.wheel;
    });
  }

  /* Les sections changent d'ordre (statut, roue lancée) : la section à l'écran ne doit pas sauter
     (l'organisateur qui vient de lancer la roue la garde sous les yeux). */
  function keepInView(change) {
    let anchor = null;
    if (window.scrollY > 0) {
      const sections = visibleSections();
      const line = sections.length ? landing(sections[0].el) : 0;
      anchor = sections.find((s) => s.el.getBoundingClientRect().bottom > line + 1) || null;
    }
    change();
    if (!anchor) return;
    const delta = anchor.el.getBoundingClientRect().top - anchor.top;
    if (Math.abs(delta) > 1) window.scrollTo({ top: window.scrollY + delta, behavior: 'instant' });
  }

  const isFull = () => (state.players || []).filter((p) => p.active !== false).length >= maxPlayers();

  /* Adresse publique à ouvrir sur les téléphones (jamais l'adresse locale). */
  function publicAddress() {
    const portal = (state && state.portal) || {};
    const pub = (state && state.public_url) || {};
    let url = '';
    // Le lien fixe (GitHub Pages) renvoie vers la dernière adresse publiée : seulement si elle est à
    // jour (publiée, sans erreur, sans adresse en attente), comme la puce « lien fixe » de l'Admin
    const portalLive = portal.enabled && portal.portal_url && portal.published_url && !portal.error && !portal.waiting;
    if (portalLive) url = portal.portal_url;
    else if (pub.url && pub.source && pub.source !== 'local') url = pub.url;
    return /^https?:\/\//i.test(url) ? url : '';
  }

  function renderPeHero() {
    const c = state.challenge || {};
    const status = statusOf();
    const players = state.players || [];
    const active = players.filter((p) => p.active !== false);
    const full = isFull();
    // Toutes les places prises : plus d'« Inscriptions ouvertes » ni de « Je m'inscris » (refusé par l'API)
    els.status.innerHTML = status === 'registration' && full
      ? `<span class="chip chip-gold chip-lg">Complet · ${active.length}/${maxPlayers()}</span>`
      : App.statusChip(c.status, c.start_at);
    els.count.innerHTML = `<strong>${active.length}</strong> / ${Math.max(maxPlayers(), active.length)} joueurs inscrits`;
    els.kicker.textContent = `${c.name || 'Pékin Express LoL'} · édition ${edition}`;
    if (Sections) {
      const ctx = Sections.context(sectionData());
      els.name.textContent = Sections.title(ctx);
      els.lead.textContent = Sections.lead(ctx, { malus: true });
      setHtml(els.stats, Sections.statsHtml(ctx));
    }
    let html;
    if (status === 'registration') {
      const join = full ? '' : '<a class="btn btn-lg pe-present-hide" href="#coureurs">Je m\'inscris</a>';
      html = `<div class="btn-row"><a class="btn btn-primary btn-lg" href="#roue">🎡 La roue des duos</a>${join}<a class="btn btn-ghost btn-lg" href="/regles">Toutes les règles</a></div>`;
    } else if (status === 'drawn') {
      // « Démarrer » : seulement pour l'organisateur connecté (pas sur les téléphones des joueurs)
      const start = App.getAdminPassword() ? '<button type="button" class="btn btn-lg pe-present-hide" id="cta-start">🚀 Démarrer le challenge</button>' : '';
      html = `<div class="btn-row"><a class="btn btn-primary btn-lg" href="#coureurs">🤝 Voir les duos</a><a class="btn btn-lg" href="/regles">Les règles</a>${start}</div>`;
      if (start) html += '<span class="help pe-present-hide">Réservé à l\'organisateur : lance le suivi des parties.</span>';
    } else if (status === 'running') {
      html = '<div class="btn-row"><a class="btn btn-primary btn-lg" href="/dashboard">Suivre l’étape en direct →</a><a class="btn btn-lg" href="/duos">🤝 Les duos</a></div>';
      if (c.start_at && Date.parse(c.start_at) > Date.now()) html += `<span class="help">Démarre ${esc(App.formatDateTime(c.start_at))}</span>`;
    } else {
      html = '<div class="btn-row"><a class="btn btn-primary btn-lg" href="/palmares">🏆 Le palmarès</a><a class="btn btn-lg" href="/dashboard">Le classement final</a></div>';
    }
    if (setHtml(els.cta, html)) {
      const startBtn = $('#cta-start');
      if (startBtn) startBtn.addEventListener('click', () => startChallenge(startBtn));
    }
    const url = publicAddress();
    els.phone.hidden = !url;
    // Adresse lisible de loin : sans « https:// », coupure possible seulement après un « / »
    const shown = url.replace(/^https?:\/\//i, '').replace(/\/$/, '').split('/').map(esc).join('/<wbr>');
    setHtml(els.phone, url ? `Suis la course sur ton téléphone : <a class="pe-phone-url" href="${esc(url)}">${shown}</a>` : '');
  }

  function renderPeLayout() {
    const status = statusOf();
    const players = state.players || [];
    const active = players.filter((p) => p.active !== false);
    const teams = state.teams || [];
    // Même règle que l'API : inscription et liaison ouvertes jusqu'à la fin du challenge
    const open = status !== 'finished';
    const full = isFull();
    els.registerCard.hidden = !open;
    // Complet : l'API refuse toute inscription (et le remplissage démo) ; la carte le dit à la place du formulaire
    els.form.hidden = full;
    if (els.fullNote) {
      els.fullNote.hidden = !full;
      els.fullNote.textContent = `Les ${maxPlayers()} places sont prises. Un désistement ? Préviens l’organisateur.`;
    }
    if (els.demoCard) els.demoCard.hidden = !open || full;
    els.side.hidden = !open;
    els.root.classList.toggle('home-layout', open);
    const duosMode = teams.length > 0 && status !== 'registration';
    peRoot.classList.toggle('has-duos', duosMode);
    const total = Math.max(maxPlayers(), active.length);
    els.coureursTitle.textContent = duosMode ? (teams.length > 1 ? `Les ${teams.length} duos` : 'Le duo') : 'Les coureurs';
    els.coureursCount.textContent = duosMode ? `${active.length} coureurs` : `${active.length} / ${total} inscrits`;
    if (els.tocCoureurs) els.tocCoureurs.textContent = duosMode ? 'Les duos' : 'Les coureurs';
    const unlinked = active.filter((p) => !p.is_linked).length;
    let hint;
    if (!open) hint = 'Les inscriptions sont closes.';
    else if (duosMode) hint = full ? 'Toutes les places sont prises.' : 'Un retardataire peut encore s’inscrire et lier son compte : l’organisateur le place ensuite dans un duo.';
    else hint = `Chaque joueur lie son compte LoL : seuls les comptes liés montent sur la roue.${unlinked ? ` Encore ${unlinked} compte${unlinked > 1 ? 's' : ''} à lier.` : ''}`;
    els.playersHint.textContent = hint;
    els.playersSummary.textContent = `Les ${active.length} coureurs${open && !full ? ' et l’inscription' : ''}`;
    // Repli : ouvert tant que les duos ne sont pas formés, fermé ensuite (une fois par changement)
    const fold = duosMode ? 'closed' : 'open';
    if (fold !== foldState) {
      foldState = fold;
      els.playersFold.open = !duosMode;
    }
    els.wheelNote.hidden = full || !(open && wheel && wheel.status === 'spinning');
    const onWheel = wheel && Array.isArray(wheel.players) ? wheel.players.length : 0;
    const n = onWheel >= 2 ? onWheel : total;
    els.roueIntro.textContent = `${n} joueurs, ${Math.floor(n / 2)} duos : c’est la roue qui décide. Chacun a pu confier en secret à l’organisateur un ban (beaucoup moins de chances de faire équipe avec lui, sans que ce soit impossible) et une préférence (un petit coup de pouce), qui jouent tous les deux en secret sur la roue. Préférences et bans sont tous révélés à la fin, une fois les duos validés.`;
  }

  function renderPeDuos(teams, status) {
    const stats = '<a href="/duos">toutes les stats →</a>';
    const byWheel = wheel && wheel.status === 'done';
    let hint = status === 'registration' ? 'Composés par l’organisateur' : (byWheel ? 'Formés par la roue' : 'Les duos de la course');
    hint += ` · ${stats}`;
    if (status === 'running' || status === 'finished') hint += ' · <a href="/roue">Revoir la roue →</a>';
    setHtml(els.duosHint, hint);
    setHtml(els.duosGrid, teams.map(duoCardHtml).join(''));
  }

  /* Places : la saisie « Pseudo#TAG » en cours et le focus survivent au rafraîchissement. */
  function placeSlots(html) {
    if (els.slots.__peHtml === html) return;
    const typed = {};
    let focused = null;
    $$('[data-link-form]', els.slots).forEach((form) => {
      const input = form.querySelector('input[name="riot_id"]');
      if (!input) return;
      typed[form.dataset.linkForm] = input.value;
      if (document.activeElement === input) focused = form.dataset.linkForm;
    });
    setHtml(els.slots, html);
    $$('[data-link-form]', els.slots).forEach((form) => {
      form.addEventListener('submit', onLink);
      const input = form.querySelector('input[name="riot_id"]');
      const id = form.dataset.linkForm;
      if (input && typed[id] !== undefined) input.value = typed[id];
      if (input && focused === id) input.focus();
    });
  }

  function renderPeSections() {
    if (!Sections) return;
    const data = sectionData();
    $$('[data-section]', peRoot).forEach((el) => {
      const html = Sections.render(el.dataset.section, data);
      setHtml(el, html);
      el.hidden = !html;
    });
    // La caisse de démonstration (fiches malus) : montée une fois, remontée si la section est réécrite
    if (window.CaisseStage) window.CaisseStage.mountAll(peRoot, { catalogue });
  }

  /* Bandeau de la course : en inscriptions, seulement si la 1re étape est datée. */
  function renderPeCourse() {
    if (!els.course) return;
    let show = !!(els.raceBanner && !els.raceBanner.hidden);
    if (show && statusOf() === 'registration') {
      const first = race && (race.stages || [])[0];
      show = !!(first && first.starts_at);
    }
    els.course.hidden = !show;
  }

  function renderPeRace() {
    renderPeSections();
    renderPeCourse();
    syncToc();
  }

  /* Sommaire : une pastille par section visible, dans l'ordre affiché (CSS `order`). */
  const TOC_COURSE = { registration: 'Le départ', drawn: 'Le départ', running: 'L’étape en direct', finished: 'Le résultat' };
  function syncToc() {
    if (!els.tocLinks) return;
    const status = statusOf();
    $$('a[data-target]', els.tocLinks).forEach((a) => {
      const target = document.getElementById(a.dataset.target);
      let visible = !!target && !target.hidden;
      let order = 0;
      if (visible) {
        const cs = window.getComputedStyle(target);
        visible = cs.display !== 'none';
        order = parseInt(cs.order, 10) || 0;
      }
      if (a.dataset.target === 'course') {
        visible = visible && !!TOC_COURSE[status];
        if (TOC_COURSE[status]) a.textContent = TOC_COURSE[status];
      }
      a.hidden = !visible;
      a.style.order = String(order);
    });
    updateActive();
  }

  /* Où s'arrête le haut d'un élément visé (ancre, scrollIntoView, Page suivante) : le
     scroll-padding-top de <html> (barre de navigation) plus son scroll-margin-top (sommaire). */
  const px = (v) => parseFloat(v) || 0;
  function landing(el) {
    return px(window.getComputedStyle(document.documentElement).scrollPaddingTop)
      + px(window.getComputedStyle(el).scrollMarginTop);
  }

  /* Sections affichées, de haut en bas. */
  function visibleSections() {
    return $$('.pe-hero, .pe-section', peRoot)
      .filter((el) => !el.hidden && window.getComputedStyle(el).display !== 'none')
      .map((el) => ({ el, top: el.getBoundingClientRect().top }))
      .sort((a, b) => a.top - b.top);
  }

  /* Arrêts de Page suivante : les sections, plus la roue avec ses commandes, la caisse de démo, la
     grille des fiches et la première légendaire (le haut de leur rangée : projetée, elle tient alors
     entière à l'écran ; les suivantes sont sur la même rangée, un seul arrêt suffit). */
  const INNER_STOPS = '#roue .roue-layout, #malus .cx-demo, #malus .mc-grid, #malus .mc-card.is-legendaire';
  function stops() {
    const sections = visibleSections();
    const list = sections.slice();
    let legendary = false;
    $$(INNER_STOPS, peRoot).forEach((el) => {
      // Plusieurs légendaires : seule la première (le haut de leur rangée) fait un arrêt
      if (el.classList.contains('mc-card')) {
        if (legendary) return;
        legendary = true;
      }
      if (el.getClientRects().length) list.push({ el, top: el.getBoundingClientRect().top });
    });
    return list.sort((a, b) => a.top - b.top)
      .map((s) => Object.assign(s, { land: landing(s.el), empty: emptyAbove(s, sections) }));
  }

  /* Hauteur vide juste au-dessus d'un arrêt (marge, bas rembourré de la section d'avant, sommaire
     collant toujours visible) : Page suivante peut la sauter sans rien cacher. */
  function emptyAbove(stop, sections) {
    const el = stop.el;
    if (sections.indexOf(stop) >= 0) {
      // Section : celle qui finit juste au-dessus à l'écran (l'ordre CSS peut différer du DOM)
      let prev = null;
      sections.forEach((o) => {
        const bottom = o.el.getBoundingClientRect().bottom;
        if (o !== stop && bottom <= stop.top + 1 && (!prev || bottom > prev.bottom)) prev = { el: o.el, bottom };
      });
      return prev ? Math.max(0, stop.top - prev.bottom + px(window.getComputedStyle(prev.el).paddingBottom)) : 0;
    }
    let prev = el.previousElementSibling;
    while (prev && !prev.getClientRects().length) prev = prev.previousElementSibling;
    const parent = el.parentElement;
    const edge = prev ? prev.getBoundingClientRect().bottom
      : parent.getBoundingClientRect().top + px(window.getComputedStyle(parent).paddingTop);
    return Math.max(0, stop.top - edge);
  }

  /* La roue en direct (lancée, ou organisateur connecté) : on vise la roue et ses commandes, pas
     l'en-tête de la section, pour que le joueur, la roue et le bouton « Tourner » tiennent à l'écran. */
  function wheelLive() {
    const controls = document.getElementById('roue-stage-controls');
    return !!((wheel && wheel.status === 'spinning') || (controls && !controls.hidden));
  }

  function onRoueLink(e) {
    const a = e.target.closest && e.target.closest('a[href="#roue"]');
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const layout = $('#roue .roue-layout');
    if (!layout || !wheelLive() || !layout.getClientRects().length) return;
    e.preventDefault();
    layout.scrollIntoView({ behavior: App.reducedMotion ? 'auto' : 'smooth', block: 'start' });
  }

  let activeId = null;
  function updateActive() {
    if (!els.tocLinks) return;
    const links = {};
    $$('a[data-target]', els.tocLinks).forEach((a) => { if (!a.hidden) links[a.dataset.target] = true; });
    const sections = visibleSections();
    let current = null;
    // Section sans pastille (#etape, #arrivee) : la pastille de la section d'avant reste allumée
    sections.forEach((s) => { if (links[s.el.id] && s.top <= landing(s.el) + 24) current = s.el.id; });
    // Bas de page : la dernière section à pastille visible, même si elle n'atteint pas le haut
    const bottom = window.scrollY >= document.documentElement.scrollHeight - window.innerHeight - 2;
    if (bottom && window.scrollY > 0) {
      sections.forEach((s) => { if (links[s.el.id] && s.top < window.innerHeight * 0.6) current = s.el.id; });
    }
    if (current === activeId) return;
    activeId = current;
    let activeLink = null;
    $$('a[data-target]', els.tocLinks).forEach((a) => {
      const on = a.dataset.target === current;
      a.classList.toggle('is-active', on);
      if (on) { a.setAttribute('aria-current', 'location'); activeLink = a; } else a.removeAttribute('aria-current');
    });
    // La pastille active reste visible dans la barre (défilement interne, jamais la page)
    const bar = els.tocLinks;
    if (activeLink && bar.scrollWidth > bar.clientWidth) {
      const box = bar.getBoundingClientRect();
      const item = activeLink.getBoundingClientRect();
      if (item.left < box.left || item.right > box.right) bar.scrollLeft += (item.left - box.left) - (box.width - item.width) / 2;
    }
  }

  /* Mode présentation : une section par écran, Page suivante / Page précédente, rien de privé à l'écran. */
  // Projeté : ni toast de partie, ni toast de caisse (la page Caisse a sa propre scène)
  const GAME_EVENTS = ['live_start', 'live_end', 'match_recorded', 'crate_opened', 'crates_ready'];
  const isPresent = () => document.body.classList.contains('is-present');

  function setPresent(on) {
    document.body.classList.toggle('is-present', on);
    GAME_EVENTS.forEach((type) => { if (on) App.mutedEvents.add(type); else App.mutedEvents.delete(type); });
    if (els.presentToggle) {
      els.presentToggle.setAttribute('aria-pressed', on ? 'true' : 'false');
      els.presentToggle.textContent = on ? 'Quitter la présentation' : 'Mode présentation';
    }
    try {
      const url = new URL(window.location.href);
      if (on) url.searchParams.set('presentation', '1');
      else url.searchParams.delete('presentation');
      window.history.replaceState(window.history.state, '', url.toString());
    } catch (e) { /* adresse inchangée */ }
    activeId = null;
    syncToc();
  }

  /* Page suivante / précédente : l'arrêt suivant (section, roue, fiches) amené à sa position
     d'arrivée s'il paraît déjà à l'écran, sinon un écran de plus (section trop haute). Un arrêt déjà à
     sa place (à STEP_TOL px près) n'est pas « suivant » : sinon la touche n'avance qu'une fois.
     Appui pendant un défilement doux encore en cours : on repart de la position visée, pas de la
     position intermédiaire (la position réelle reprend la main dès que le défilement s'arrête). */
  const STEP_TOL = 8;
  let stepGoal = null; // { y, at }
  let lastScrollAt = 0;
  function stepSection(dir) {
    const list = stops();
    if (!list.length) return;
    const doc = document.documentElement;
    const maxY = Math.max(0, doc.scrollHeight - window.innerHeight);
    let y = window.scrollY;
    const moving = Date.now() - lastScrollAt < 150;
    if (stepGoal && moving && Date.now() - stepGoal.at < 1500 && Math.abs(stepGoal.y - y) > 2) y = stepGoal.y;
    const shift = y - window.scrollY;
    const at = list.map((s) => ({ top: s.top - shift, land: s.land, empty: s.empty }));
    const screen = window.innerHeight - at[0].land; // hauteur visible sous le sommaire
    const usable = Math.max(200, screen - 48); // un écran, en gardant un peu de l'écran précédent
    let to;
    if (dir > 0) {
      const next = at.find((s) => s.top > s.land + STEP_TOL);
      // L'arrêt suivant paraît à l'écran (ou n'en est séparé que par du vide) : on le pose ; 2 px d'arrondi
      to = next && next.top - next.land <= screen + next.empty + 2 ? y + next.top - next.land : y + usable;
    } else {
      const prev = at.slice().reverse().find((s) => s.top < s.land - STEP_TOL);
      if (!prev) to = 0;
      else to = prev.land - prev.top <= screen + 2 ? y + prev.top - prev.land : y - usable;
    }
    to = Math.round(Math.max(0, Math.min(maxY, to)));
    stepGoal = { y: to, at: Date.now() };
    window.scrollTo({ top: to, behavior: App.reducedMotion ? 'auto' : 'smooth' });
  }

  function onKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ''))) return; // saisie en cours
    const modal = document.getElementById('modal-root');
    if (modal && modal.children.length) return;
    if (e.key === 'p' || e.key === 'P') {
      e.preventDefault();
      setPresent(!isPresent());
      return;
    }
    if (!isPresent()) return;
    if (e.key === 'PageDown' || e.key === 'ArrowRight') { e.preventDefault(); stepSection(1); }
    else if (e.key === 'PageUp' || e.key === 'ArrowLeft') { e.preventDefault(); stepSection(-1); }
  }

  /* Format changé dans l'Admin (classic ↔ race) : la page n'a pas la bonne structure, on la recharge. */
  function formatChanged() {
    const format = state && state.challenge && state.challenge.format;
    if (!format || (format === 'race') === PE) return false;
    try {
      const last = Number(window.sessionStorage.getItem('pekin_home_format_reload') || 0);
      if (Date.now() - last < 15000) return false;
      window.sessionStorage.setItem('pekin_home_format_reload', String(Date.now()));
    } catch (e) {
      return false;
    }
    window.location.reload();
    return true;
  }

  function initPresentation() {
    if (Sections && Sections.typography) Sections.typography(peRoot);
    document.addEventListener('keydown', onKey);
    peRoot.addEventListener('click', onRoueLink);
    if (els.presentToggle) els.presentToggle.addEventListener('click', () => setPresent(!isPresent()));
    let ticking = false;
    window.addEventListener('scroll', () => {
      lastScrollAt = Date.now();
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(() => { ticking = false; updateActive(); });
    }, { passive: true });
    window.addEventListener('scrollend', () => { stepGoal = null; });
    window.addEventListener('resize', App.debounce(syncToc, 200));
    if (typeof window.ResizeObserver === 'function' && els.toc) {
      new window.ResizeObserver(() => peRoot.style.setProperty('--pe-toc-h', `${els.toc.offsetHeight}px`)).observe(els.toc);
    }
    if (/[?&]presentation=1(?:&|$)/.test(window.location.search || '')) setPresent(true);
    renderPeSections(); // catalogue intégré : la présentation s'affiche avant même la réponse de l'API
    syncToc();
  }

  /* ------------------------------------------------------------------ */
  /* Bandeau de la course (format « race »)                               */
  /* ------------------------------------------------------------------ */
  const isRace = () => !!(RaceUI && state && state.challenge && state.challenge.format === 'race');

  async function loadRace() {
    if (!isRace()) { race = null; renderRaceBanner(); return; }
    try {
      race = await api('/api/race');
    } catch (e) {
      console.warn('Course indisponible', e);
    }
    renderRaceBanner();
  }

  function renderRaceBanner() {
    const el = els.raceBanner;
    if (!el) return;
    if (!race || race.format !== 'race' || !RaceUI) { el.hidden = true; el.innerHTML = ''; return; }
    el.hidden = false;
    const stages = race.stages || [];
    const actions = `<div class="race-banner-actions">
        <a class="btn btn-primary" href="/dashboard">${race.current_stage ? 'Suivre l’étape en direct' : 'Le classement'} →</a>
        <a class="btn" href="/regles">📜 Les règles</a>
      </div>`;
    const current = RaceUI.stageByNumber(race, race.current_stage);
    const next = RaceUI.stageByNumber(race, race.next_stage);
    const stage = current || next;
    el.classList.toggle('is-live', !!(current && current.status === 'live'));
    if (!stages.length || !stage) {
      const finished = stages.length && stages.every((s) => s.status === 'final');
      const leader = (race.standings || [])[0];
      const unplanned = stages.length && stages.every((s) => s.status === 'unplanned');
      el.innerHTML = `<span class="race-banner-icon">${RaceUI.icon(finished ? 'flag' : 'route', { size: 30 })}</span>
        <div class="race-banner-main">
          <span class="race-kicker">${finished ? 'Course terminée' : 'La course par étapes'}</span>
          <h2 class="race-banner-title">${stages.length ? `${esc(stages[0].city)} → ${esc(stages[stages.length - 1].city)}` : 'La route se prépare'}</h2>
          <div class="race-banner-sub">${finished && leader ? `<span>🏆 <strong>${esc(leader.name)}</strong> termine en tête avec ${esc(String(leader.points))} points</span>` : unplanned || !stages.length ? '<span>Les dates des étapes ne sont pas encore fixées : lis les règles en attendant.</span>' : `<span>${stages.length} étapes · toujours en duo</span>`}</div>
        </div>
        ${finished ? '<div class="race-banner-actions"><a class="btn btn-primary" href="/palmares">🏆 Le palmarès</a><a class="btn" href="/dashboard">Le classement</a></div>' : actions}
        ${RaceUI.routeSteps(race)}`;
      return;
    }
    const live = stage.status === 'live';
    const kicker = live ? `Étape en cours · ${stage.number}/${stages.length}`
      : stage.status === 'provisional' ? `Étape terminée · ${stage.number}/${stages.length}` : `Prochaine étape · ${stage.number}/${stages.length}`;
    let when;
    if (live) when = `<span>Arrivée ${RaceUI.hourLabel(stage.ends_at) === 'minuit' ? 'à minuit' : `à ${esc(RaceUI.hourLabel(stage.ends_at))}`} · encore <strong>${countdownHtml(stage.ends_at)}</strong></span>`;
    else if (stage.status === 'provisional') when = `<span>Résultats définitifs dans <strong>${countdownHtml(stage.provisional_until)}</strong>${next ? ` · prochaine étape : ${esc(next.city)} ${esc(RaceUI.whenLabel(next.starts_at))}` : ''}</span>`;
    else when = `<span>Départ ${esc(RaceUI.whenLabel(stage.starts_at))} · dans <strong>${countdownHtml(stage.starts_at)}</strong></span>`;
    const mission = stage.mission ? `<span>✉️ Mission : <strong>${esc(stage.mission.title)}</strong></span>` : '<span>✉️ Mission révélée au départ</span>';
    const conquered = RaceUI.conquerors(stage);
    const monument = stage.monument
      ? `<span title="${esc(stage.monument.rule)}">🏛️ ${esc(stage.monument.title)}${conquered.length ? ` · conquis par <strong>${esc(conquered.map((c) => c.name).join(' & '))}</strong>` : ''}</span>`
      : '';
    const leader = (race.standings || [])[0];
    const lead = leader && leader.points > 0 ? `<span>En tête : <strong>${esc(leader.name)}</strong> · ${esc(String(leader.points))} pts</span>` : '';
    const progress = live
      ? `<div class="race-progress" role="img" aria-label="Étape en cours"><span data-race-progress-from="${Date.parse(stage.starts_at)}" data-race-progress-to="${Date.parse(stage.ends_at)}" style="width:0%"></span></div>`
      : '';
    el.innerHTML = `<span class="race-banner-icon">${RaceUI.landmarkIcon(stage.monument && stage.monument.key, { size: 40, stroke: 2.6 })}</span>
      <div class="race-banner-main">
        <span class="race-kicker" style="${live ? 'color:var(--green)' : ''}">${esc(kicker)}</span>
        <h2 class="race-banner-title">${esc(stage.city)}${stage.landmark ? ` · ${esc(stage.landmark)}` : ''}</h2>
        <div class="race-banner-sub">${when}${mission}${monument}${lead}</div>
      </div>
      ${actions}
      ${progress}
      ${RaceUI.routeSteps(race)}`;
    RaceUI.tick(el);
  }

  function countdownHtml(iso) {
    const t = Date.parse(iso || '');
    if (isNaN(t)) return '—';
    return `<span class="race-countdown tnum" data-race-until="${t}">${esc(RaceUI.durationLabel(t - Date.now()))}</span>`;
  }

  /* ------------------------------------------------------------------ */
  async function load() {
    if (loading) return;
    loading = true;
    try {
      if (PE) { await loadPresentation(); return; }
      state = await api('/api/state');
      if (formatChanged()) return;
      render();
      loadRace();
    } catch (e) {
      if (!state) {
        els.slots.innerHTML = `<div class="empty" style="grid-column:1/-1"><div class="empty-icon">⚠️</div><div class="empty-title">Impossible de charger les joueurs</div>${esc(e.message)}<br><button type="button" class="btn mt-sm" onclick="location.reload()">Réessayer</button></div>`;
      }
      toast(e.message, { type: 'error' });
    } finally {
      loading = false;
    }
  }

  /* Présentation : état, course et roue chargés ensemble, un seul rendu. */
  async function loadPresentation() {
    const [st, rc, wh] = await Promise.allSettled([api('/api/state'), api('/api/race'), api('/api/wheel')]);
    if (rc.status === 'fulfilled') race = rc.value;
    else console.warn('Course indisponible', rc.reason);
    if (wh.status === 'fulfilled') wheel = wh.value;
    if (st.status !== 'fulfilled') {
      renderPeRace(); // sections de présentation avec la route par défaut
      throw st.reason;
    }
    state = st.value;
    if (formatChanged()) return;
    render();
  }

  async function onRegister(e) {
    e.preventDefault();
    els.formError.textContent = '';
    const display_name = els.form.display_name.value.trim();
    const riot_id = els.form.riot_id.value.trim();
    if (!display_name) { els.formError.textContent = 'Choisis un pseudo.'; els.form.display_name.focus(); return; }
    if (riot_id && !/^.{1,16}#.{2,5}$/.test(riot_id)) {
      els.formError.textContent = 'Le Riot ID a la forme Pseudo#TAG (ex. La Peace#CHILL).';
      els.form.riot_id.focus();
      return;
    }
    App.setLoading(els.submit, true);
    try {
      const res = await api('/api/players', { method: 'POST', body: { display_name, riot_id: riot_id || null } });
      const p = res && res.player;
      els.form.reset();
      if (p && riot_id && !p.is_linked) {
        toast(`Bienvenue ${display_name} ! Le compte n'a pas pu être lié : ${p.link_error || 'réessaie plus tard.'}`, { type: 'warning', timeout: 8000 });
      } else {
        toast(`Bienvenue ${display_name} !`, { type: 'success' });
      }
      await load();
    } catch (err) {
      els.formError.textContent = err.message;
    } finally {
      App.setLoading(els.submit, false);
    }
  }

  async function onLink(e) {
    e.preventDefault();
    const form = e.currentTarget;
    const id = form.dataset.linkForm;
    const riot_id = form.riot_id.value.trim();
    const btn = form.querySelector('button');
    if (!riot_id || !riot_id.includes('#')) { toast('Le Riot ID a la forme Pseudo#TAG.', { type: 'error' }); form.riot_id.focus(); return; }
    App.setLoading(btn, true);
    try {
      const res = await api(`/api/players/${id}/link`, { method: 'POST', body: { riot_id } });
      const p = res && res.player;
      if (p && p.is_linked) toast(`Compte lié : ${p.riot_id}`, { type: 'success' });
      else toast((p && p.link_error) || "Le compte n'a pas pu être lié.", { type: 'error' });
      await load();
    } catch (err) {
      toast(err.message, { type: 'error' });
      App.setLoading(btn, false);
    }
  }

  async function onDemoFill() {
    App.setLoading(els.demoFill, true);
    try {
      await api('/api/demo/fill', { method: 'POST', body: {} });
      toast('Joueurs démo ajoutés.', { type: 'success' });
      await load();
    } catch (err) {
      toast(err.message, { type: 'error' });
    } finally {
      App.setLoading(els.demoFill, false);
    }
  }

  async function startChallenge(btn) {
    try {
      const c = state.challenge || {};
      const fmt = (iso) => new Date(iso).toLocaleString('fr-FR', { weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
      const from = c.start_at ? (Date.parse(c.start_at) > Date.now() ? `à partir du ${fmt(c.start_at)}` : `depuis le ${fmt(c.start_at)}`) : 'à partir de maintenant';
      const until = c.end_at ? ` jusqu'au ${fmt(c.end_at)} (fin automatique)` : '';
      const res = await App.confirm({ title: 'Démarrer le challenge ?', message: `Les parties terminées ${from}${until} compteront pour le classement.`, confirmText: 'Démarrer' });
      if (!res.ok) return;
      App.setLoading(btn, true);
      // adminAction renvoie `undefined` si l'utilisateur annule la modale (api() renvoie null pour un corps vide)
      const r = await App.adminAction(() => api('/api/admin/challenge/start', { method: 'POST', admin: true, body: {} }));
      if (r === undefined) { App.setLoading(btn, false); return; }
      window.location.href = '/dashboard';
    } catch (err) {
      App.setLoading(btn, false);
      toast(err.message, { type: 'error' });
    }
  }

  /* ------------------------------------------------------------------ */
  els.form.addEventListener('submit', onRegister);
  if (els.demoFill) els.demoFill.addEventListener('click', onDemoFill);

  const reload = App.debounce(load, 600);
  App.connectEvents({
    player_registered: reload,
    player_linked: reload,
    draw_done: reload,
    challenge_started: reload,
    challenge_finished: reload,
    challenge_reset: reload,
    teams_changed: reload,
    rank_changed: reload,
    race_updated: reload,
    stage_started: reload,
    stage_finished: reload,
    monument_conquered: reload,
    // Roue des duos (accueil de la course) : joueurs → duos et data-status dès la validation
    wheel_started: reload,
    wheel_done: reload,
    wheel_cancelled: reload,
  });
  // Connexion / déconnexion de l'organisateur dans le panneau de la roue : bouton « Démarrer »
  document.addEventListener('pekin:organizer', () => render());
  if (PE) initPresentation();
  if (RaceUI) RaceUI.startClock(() => race, reload);
  setInterval(() => { if (!document.hidden) load(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
  load();
})();
