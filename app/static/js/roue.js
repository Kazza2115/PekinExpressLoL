/* La roue des duos : roue animée (spectateurs et organisateur), duos formés, révélation des
   préférences ; panneau organisateur (bans, préférences, Lancer / Tourner / Valider / Annuler).
   Secret : la roue montre des parts égales (les vrais poids restent sur le serveur) ; bans et
   préférences (GET /api/admin/draft) ne sont demandés et affichés que dans le volet secret
   ouvert, et retirés de la page dès qu'il se referme. Volet fermé, seul l'état du lancement
   (GET /api/admin/wheel/status, sans aucun choix) est chargé. */
(function () {
  'use strict';
  const App = window.App;
  const { $, api, toast, escapeHtml: esc, avatar } = App;

  // 12 couleurs : avec 12 joueurs sur la roue, aucune couleur ne revient (voisines bien contrastées)
  const SLICE_COLORS = ['#ef4444', '#3b82f6', '#22c55e', '#f59e0b', '#a855f7', '#ec4899', '#06b6d4', '#f97316',
    '#84cc16', '#14b8a6', '#6366f1', '#facc15'];
  const SPIN_MS = 5200;
  const TURNS = 5;
  const PAUSE_MS = 1800;
  const R = 104;

  const els = {
    status: $('#roue-status'),
    sub: $('#roue-sub'),
    chooser: $('#roue-chooser'),
    rotor: $('#roue-rotor'),
    result: $('#roue-result'),
    pairs: $('#roue-pairs'),
    progress: $('#roue-progress'),
    order: $('#roue-order'),
    revealSection: $('#roue-reveal-section'),
    reveal: $('#roue-reveal'),
    revealSummary: $('#roue-reveal-summary'),
    bansBlock: $('#roue-bans-block'),
    bans: $('#roue-bans'),
    bansSummary: $('#roue-bans-summary'),
    gate: $('#roue-gate'),
    gateError: $('#roue-gate-error'),
    gateSubmit: $('#roue-gate-submit'),
    logout: $('#roue-logout'),
    panel: $('#roue-org-panel'),
    stageControls: $('#roue-stage-controls'),
    btnStart: $('#roue-btn-start'),
    btnSpin: $('#roue-btn-spin'),
    btnFinish: $('#roue-btn-finish'),
    btnCancel: $('#roue-btn-cancel'),
    notice: $('#roue-org-notice'),
    draft: $('#roue-draft'),
    draftRules: $('#roue-draft-rules'),
    braved: $('#roue-braved'),
    secret: $('#roue-secret'),
    legend: $('#roue-legend'),
  };
  const onRouePage = App.page === 'roue';

  let view = null; // GET /api/wheel
  let draft = null; // GET /api/admin/draft (organisateur, volet secret ouvert seulement)
  let orgStatus = null; // GET /api/admin/wheel/status : lancement possible ? (aucun choix dedans)
  let isOrg = false;
  let lastAnimated = 0; // dernier tour animé (index)
  let animating = false;
  let rotation = 0; // rotation actuelle de la roue (degrés, sens horaire)
  let queue = Promise.resolve();

  // Page /roue : les duos sont annoncés ici même (toast « place aux aveux »), pas de toast global en
  // double. Ailleurs (accueil), le toast et la notification « Les duos sont formés » d'app.js restent :
  // ils préviennent aussi quand l'organisateur forme les duos depuis l'Admin, sans la roue.
  if (onRouePage) App.mutedEvents.add('draw_done');

  /* « de Paul », « d’Inès » (élision devant une voyelle ou un h). */
  const deName = (name) => (/^[aeiouyhàâäéèêëîïôöûüœæ]/i.test(String(name || '')) ? `d’${name}` : `de ${name}`);

  const reduced = () => App.reducedMotion || document.hidden;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const enqueue = (fn) => { queue = queue.then(fn).catch((e) => console.error('[roue]', e)); return queue; };

  /* ------------------------------------------------------------------ */
  /* Dessin de la roue                                                   */
  /* ------------------------------------------------------------------ */
  function point(deg, radius) {
    const rad = (deg * Math.PI) / 180;
    return [radius * Math.sin(rad), -radius * Math.cos(rad)];
  }

  /* Parts égales : la roue affichée ne trahit ni les préférences ni les bans (poids secrets). */
  function slices(options) {
    const span = 360 / Math.max(1, options.length);
    return options.map((o, i) => ({
      option: o, start: i * span, end: (i + 1) * span, color: o.color || SLICE_COLORS[i % SLICE_COLORS.length],
    }));
  }

  function shortName(name) {
    const n = String(name || '?');
    return n.length > 12 ? `${n.slice(0, 11)}…` : n;
  }

  function sliceSvg(s) {
    const o = s.option;
    const span = s.end - s.start;
    const mid = (s.start + s.end) / 2;
    const flip = mid > 180;
    const label = `<g transform="rotate(${(flip ? mid + 90 : mid - 90).toFixed(2)})"><text class="roue-label" x="${flip ? -34 : 34}" y="4" text-anchor="${flip ? 'end' : 'start'}">${esc(shortName(o.display_name))}</text></g>`;
    let shape;
    if (span >= 359.99) {
      shape = `<circle r="${R}" fill="${s.color}"></circle>`;
    } else {
      const [x0, y0] = point(s.start, R);
      const [x1, y1] = point(s.end, R);
      shape = `<path d="M0 0 L${x0.toFixed(2)} ${y0.toFixed(2)} A${R} ${R} 0 ${span > 180 ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)} Z" fill="${s.color}"></path>`;
    }
    return `<g class="roue-slice" data-player="${esc(o.player_id)}">${shape}${label}</g>`;
  }

  function setRotation(deg) {
    rotation = deg;
    els.rotor.setAttribute('transform', `rotate(${deg.toFixed(3)})`);
  }

  function drawWheel(options) {
    const list = options && options.length ? options : [];
    els.rotor.innerHTML = list.length
      ? slices(list).map(sliceSvg).join('')
      : `<circle r="${R}" class="roue-empty"></circle><text class="roue-label" y="${Math.round(R * 0.4)}" text-anchor="middle">En attente</text>`; /* sous le moyeu (r = 16), pas derrière */
    els.rotor.dataset.sig = JSON.stringify(list.map((o) => o.player_id));
    setRotation(0);
  }

  function highlight(playerId) {
    Array.from(els.rotor.querySelectorAll('.roue-slice')).forEach((g) => {
      g.classList.toggle('is-winner', String(g.dataset.player) === String(playerId));
      g.classList.toggle('is-dim', playerId !== null && String(g.dataset.player) !== String(playerId));
    });
  }

  const easeOut = (t) => 1 - Math.pow(1 - t, 4);

  /* Fait tourner la roue jusqu'au partenaire tiré par le serveur (dans sa part, jamais à côté). */
  function spinTo(options, partnerId) {
    const target = slices(options).find((s) => String(s.option.player_id) === String(partnerId));
    if (!target) return Promise.resolve();
    const span = target.end - target.start;
    const landing = (target.start + target.end) / 2 + (Math.random() * 2 - 1) * (span / 2) * 0.6;
    const from = rotation % 360;
    const base = from + 360 * TURNS;
    const to = base + ((((-landing - base) % 360) + 360) % 360);
    if (reduced()) { setRotation(to % 360); return Promise.resolve(); }
    setRotation(from);
    return new Promise((resolve) => {
      const t0 = performance.now();
      const step = (now) => {
        const t = Math.min(1, (now - t0) / SPIN_MS);
        setRotation(from + (to - from) * easeOut(t));
        if (t < 1 && !document.hidden) requestAnimationFrame(step);
        else { setRotation(to % 360); resolve(); }
      };
      requestAnimationFrame(step);
    });
  }

  /* ------------------------------------------------------------------ */
  /* Affichage                                                           */
  /* ------------------------------------------------------------------ */
  const playersById = () => new Map(((view && view.players) || []).map((p) => [p.player_id, p]));

  function who(p, size) {
    if (!p) return '<span class="muted">?</span>';
    return `<span class="roue-who">${avatar({ name: p.display_name, src: p.icon_url, size: size || 'sm', color: p.rank_color })}<strong>${esc(p.display_name)}</strong></span>`;
  }

  function setChooser(html) { els.chooser.innerHTML = html; }

  function renderHeader() {
    const v = view;
    const total = v.total_pairs || 0;
    const formed = (v.pairs || []).length;
    let chip = '<span class="chip chip-lg">En attente</span>';
    let sub = `${(v.players || []).length} joueurs prêts : la roue sera lancée par l'organisateur.`;
    if (v.status === 'spinning') {
      chip = `<span class="chip chip-gold chip-lg">Tour ${Math.min(formed + 1, total)}/${total}</span>`;
      sub = formed >= total ? 'Tous les duos sont tirés : validation par l\'organisateur…' : `${formed} duo${formed > 1 ? 's' : ''} formé${formed > 1 ? 's' : ''} sur ${total}.`;
    } else if (v.status === 'done') {
      chip = '<span class="chip chip-green chip-lg">Duos validés</span>';
      sub = `La roue a parlé${v.finished_at ? ` (${App.formatDateTime(v.finished_at)})` : ''} : place aux aveux ci-dessous.`;
    }
    if (v.rank_check) sub += ` Écart de rang maximal : ${v.max_tier_gap} tier${v.max_tier_gap > 1 ? 's' : ''}.`;
    els.status.innerHTML = chip;
    els.sub.textContent = sub;
    els.progress.textContent = `${formed}/${total}`;
  }

  function renderPairs() {
    const byId = playersById();
    const total = view.total_pairs || 0;
    const items = (view.pairs || []).map((p) => `<li class="roue-pair" style="--team-color:${esc(p.color)}">
        <span class="roue-pair-name"><span class="swatch"></span>${esc(p.name)}</span>
        <span class="roue-pair-players">${who(byId.get(p.player_ids[0]))}<span class="roue-amp">&amp;</span>${who(byId.get(p.player_ids[1]))}</span>
      </li>`);
    for (let i = items.length; i < total && view.status !== 'idle'; i += 1) {
      items.push(`<li class="roue-pair is-pending"><span class="roue-pair-name">Duo ${i + 1}</span><span class="muted">à tirer…</span></li>`);
    }
    els.pairs.innerHTML = items.join('') || '<li class="muted">Les duos apparaîtront ici, tour après tour.</li>';
  }

  function renderOrder() {
    const byId = playersById();
    const paired = new Set((view.pairs || []).flatMap((p) => p.player_ids));
    const next = view.next && view.next.chooser ? view.next.chooser.player_id : null;
    const ids = view.order && view.order.length ? view.order : (view.players || []).map((p) => p.player_id);
    if (!ids.length) { els.order.innerHTML = '<li class="muted">Aucun joueur lié pour l\'instant.</li>'; return; }
    els.order.innerHTML = ids.map((id) => {
      const p = byId.get(id);
      const cls = paired.has(id) ? 'is-paired' : (id === next ? 'is-next' : '');
      return `<li class="${cls}">${who(p)}</li>`;
    }).join('');
    if (!view.order || !view.order.length) els.order.insertAdjacentHTML('beforeend', '<li class="help">L\'ordre de passage sera tiré au lancement.</li>');
  }

  function segmentsHtml(entry) {
    return (entry.segments || []).map((s) => (s.player_id !== undefined && s.player_id !== null ? `<strong>${esc(s.text)}</strong>` : esc(s.text))).join('');
  }

  function renderReveal() {
    const reveal = view.status === 'done' ? view.reveal : null;
    els.revealSection.hidden = !reveal;
    if (!reveal) return;
    const entries = reveal.entries || [];
    const s = reveal.summary || {};
    // « 0/6 vœux exaucés » : le participe s'accorde avec « vœux » (le total)
    els.revealSummary.textContent = s.wishes ? `${s.fulfilled || 0}/${s.wishes} vœu${s.wishes > 1 ? 'x' : ''} exaucé${s.wishes > 1 ? 's' : ''}` : '';
    els.reveal.innerHTML = entries.length
      ? entries.map((e) => `<li class="roue-reveal-item kind-${esc(e.kind)}"><span class="roue-reveal-emoji" aria-hidden="true">${esc(e.emoji)}</span><span>${segmentsHtml(e)}</span></li>`).join('')
      : '<li class="muted">Personne n\'avait de préférence : la roue a tout décidé.</li>';
    // Les bans, révélés eux aussi une fois les duos validés (absents d'une révélation plus ancienne)
    const bans = Array.isArray(reveal.bans) ? reveal.bans : null;
    if (els.bansBlock) els.bansBlock.hidden = !bans;
    if (!bans || !els.bans) return;
    const braved = s.braved || 0;
    els.bansSummary.textContent = bans.length ? `${bans.length} ban${bans.length > 1 ? 's' : ''}${braved ? ` · 😈 ${braved} non respecté${braved > 1 ? 's' : ''} par la roue` : ''}` : '';
    els.bans.innerHTML = bans.length
      ? bans.map((e) => `<li class="roue-reveal-item kind-${esc(e.kind)}"><span class="roue-reveal-emoji" aria-hidden="true">${esc(e.emoji)}</span><span>${segmentsHtml(e)}</span></li>`).join('')
      : '<li class="muted">Personne n\'avait banni personne.</li>';
  }

  function renderStage() {
    const v = view;
    const byId = playersById();
    els.result.innerHTML = '';
    if (v.status === 'spinning' && v.next) {
      drawWheel(v.next.options);
      highlight(null);
      const only = (v.next.options || []).length === 1;
      setChooser(`${who(v.next.chooser, 'lg')}<span class="roue-chooser-text">${only ? 'n\'a plus qu\'un partenaire possible' : 'va faire tourner la roue'}</span>`);
    } else if (v.status === 'spinning') {
      const last = (v.spins || [])[(v.spins || []).length - 1];
      if (last) { drawWheel(last.options); landOn(last); }
      setChooser('<span class="roue-chooser-name">Tous les duos sont tirés ✨</span><span class="roue-chooser-text">validation par l\'organisateur…</span>');
    } else if (v.status === 'done') {
      // Roue figée : les joueurs, colorés par duo (et non le dernier tour, une part unique à 100 %)
      drawWheel(duoOptions(v, byId));
      setChooser('<span class="roue-chooser-name">Les duos sont formés 🎉</span><span class="roue-chooser-text">une couleur par duo</span>');
    } else {
      const list = v.players || [];
      drawWheel(list.map((p) => ({ player_id: p.player_id, display_name: p.display_name })));
      highlight(null);
      setChooser(`<span class="roue-chooser-name">La roue attend l'organisateur</span><span class="roue-chooser-text">${list.length} joueur${list.length > 1 ? 's' : ''} sur la roue</span>`);
    }
    if (v.status === 'spinning') els.result.innerHTML = lastResultHtml(byId);
    // La légende explique les parts et promet la révélation : inutile une fois les duos validés
    if (els.legend) els.legend.hidden = v.status === 'done';
    els.result.hidden = v.status === 'done'; // pas de place réservée sous la roue figée
  }

  /* Duos validés : chaque joueur une part égale, à côté de son partenaire, à la couleur du duo. */
  function duoOptions(v, byId) {
    return (v.pairs || []).flatMap((p) => (p.player_ids || []).map((id) => {
      const pl = byId.get(id);
      return { player_id: id, display_name: pl ? pl.display_name : '?', color: p.color };
    }));
  }

  /* Roue figée sur le dernier partenaire tiré (arrivée en cours de route, rechargement). */
  function landOn(spin) {
    const target = slices(spin.options).find((s) => String(s.option.player_id) === String(spin.partner_id));
    if (target) setRotation((((-(target.start + target.end) / 2) % 360) + 360) % 360);
    highlight(spin.partner_id);
  }

  function lastResultHtml(byId) {
    const last = (view.spins || [])[(view.spins || []).length - 1];
    if (!last) return '';
    const pair = (view.pairs || []).find((p) => p.player_ids[0] === last.chooser.player_id);
    return resultHtml(last, pair, byId);
  }

  function resultHtml(spin, pair, byId) {
    const partner = byId.get(spin.partner_id) || (spin.options || []).find((o) => o.player_id === spin.partner_id);
    const color = pair ? pair.color : 'var(--accent)';
    return `<div class="roue-result-card" style="--team-color:${esc(color)}">
      ${who(byId.get(spin.chooser.player_id) || spin.chooser)}<span class="roue-heart" aria-hidden="true">🤝</span>${who(partner)}
      ${pair ? `<span class="chip chip-team"><span class="swatch"></span>${esc(pair.name)}</span>` : ''}
    </div>`;
  }

  function renderAll() {
    if (!view) return;
    renderHeader();
    renderStage();
    renderPairs();
    renderOrder();
    renderReveal();
    renderControls();
  }

  /* ------------------------------------------------------------------ */
  /* Chargement et événements (spectateurs et organisateur)              */
  /* ------------------------------------------------------------------ */
  let wheelKey; // `started_at` de la roue affichée (une nouvelle roue repart du tour 0)

  /* Un tour : la roue du joueur, l'animation, le duo formé, puis (après une pause) la suite. */
  async function animateSpin(spin) {
    if (!view || spin.index <= lastAnimated) return;
    lastAnimated = spin.index;
    animating = true;
    renderControls();
    try {
      const byId = playersById();
      drawWheel(spin.options);
      highlight(null);
      els.result.innerHTML = '';
      setChooser(`${who(byId.get(spin.chooser.player_id) || spin.chooser, 'lg')}<span class="roue-chooser-text">fait tourner la roue…</span>`);
      await spinTo(spin.options, spin.partner_id);
      highlight(spin.partner_id);
      view.status = 'spinning';
      view.pairs = spin.pairs || view.pairs;
      view.spins = (view.spins || []).filter((s) => s.index < spin.index).concat([spin]);
      view.next = spin.next || null;
      view.remaining = spin.remaining;
      const pair = (view.pairs || []).find((p) => p.player_ids[0] === spin.chooser.player_id);
      els.result.innerHTML = resultHtml(spin, pair, byId);
      renderHeader();
      renderPairs();
      renderOrder();
      if (!reduced()) await sleep(PAUSE_MS);
    } finally {
      animating = false;
    }
    renderStage();
    renderControls();
  }

  /* Nouvel état du serveur : les tours pas encore vus sont animés un par un (`animate`). */
  async function adopt(v, animate) {
    const key = v.started_at || null;
    if (key !== wheelKey) {
      wheelKey = key;
      lastAnimated = animate ? 0 : (v.spins || []).length;
    }
    const spins = v.spins || [];
    const fresh = animate && v.status !== 'idle' ? spins.filter((s) => s.index > lastAnimated) : [];
    if (fresh.length) {
      const first = fresh[0].index;
      view = Object.assign({}, v, {
        status: 'spinning', spins: spins.slice(0, first - 1), pairs: (v.pairs || []).slice(0, first - 1),
        next: { index: first, chooser: fresh[0].chooser, options: fresh[0].options }, reveal: null, teams: null,
      });
      renderAll();
      for (const spin of fresh) {
        const following = spins.find((s) => s.index === spin.index + 1);
        await animateSpin(Object.assign({}, spin, {
          pairs: (v.pairs || []).slice(0, spin.index),
          remaining: Math.max(0, ((v.total_pairs || 0) - spin.index) * 2),
          next: following ? { index: following.index, chooser: following.chooser, options: following.options } : v.next,
        }));
      }
    }
    lastAnimated = Math.max(lastAnimated, spins.length);
    view = v;
    renderAll();
  }

  async function fetchView() {
    try {
      return await api('/api/wheel');
    } catch (e) {
      els.sub.textContent = e.message || 'Roue indisponible.';
      return null;
    }
  }

  /* Recharge l'état (dans la file : jamais au milieu d'une animation). */
  function refresh(animate, after) {
    return enqueue(async () => {
      const v = await fetchView();
      if (v) await adopt(v, animate);
      if (after) after(v);
      if (isOrg) loadOrg();
    });
  }

  App.connectEvents({
    wheel_started: () => refresh(true),
    wheel_spin: () => refresh(true),
    wheel_done: () => refresh(true, (v) => { if (onRouePage && v && v.status === 'done') toast('🎉 Les duos sont formés : place aux aveux !', { type: 'success' }); }),
    wheel_cancelled: () => refresh(true, () => toast('La roue a été annulée par l\'organisateur.', { type: 'warning' })),
    draw_done: () => refresh(false),
    challenge_reset: () => refresh(false),
    player_registered: () => refresh(false),
    player_linked: () => refresh(false),
    hello: () => refresh(false),
  });

  /* ------------------------------------------------------------------ */
  /* Organisateur                                                        */
  /* ------------------------------------------------------------------ */
  function adminCall(path, options) {
    return api(path, Object.assign({ admin: true }, options || {})).catch((e) => {
      if (e && e.status === 401) lock('Mot de passe refusé : reconnecte-toi.');
      throw e;
    });
  }

  function show(btn, visible, disabled) {
    btn.hidden = !visible;
    btn.disabled = !!disabled;
  }

  function renderControls() {
    if (!isOrg || !view) return;
    const spinning = view.status === 'spinning';
    const remaining = spinning ? (view.remaining || 0) : 0;
    const problem = orgStatus && orgStatus.start_problem;
    show(els.btnStart, !spinning, !!problem || animating);
    els.btnStart.textContent = view.status === 'done' ? '🎡 Relancer une roue' : '🎡 Lancer la roue';
    show(els.btnSpin, spinning && remaining > 0, animating);
    els.btnSpin.textContent = animating ? 'La roue tourne…' : (view.next ? `Tourner pour ${view.next.chooser.display_name}` : 'Tourner');
    show(els.btnFinish, spinning && remaining === 0, animating);
    show(els.btnCancel, spinning, animating);
    // Hors du volet secret : rien ici ne dépend des choix (seul l'écart de rang peut bloquer)
    let notice = '';
    let warn = false;
    if (!spinning && problem) { notice = problem; warn = true; }
    else if (spinning) notice = 'La roue tourne : les choix sont figés. « Annuler » revient au départ sans toucher aux duos existants.';
    else if (view.status === 'done') notice = 'Duos validés et annoncés sur Discord. Relancer une roue remplacera ces duos.';
    els.notice.hidden = !notice;
    els.notice.className = `notice${warn ? ' notice-warning' : ''}`;
    els.notice.textContent = notice;
  }

  function optionList(players, selfId, selected, exclude) {
    const opts = players
      .filter((p) => p.player_id !== selfId && p.player_id !== exclude)
      .map((p) => `<option value="${esc(p.player_id)}"${p.player_id === selected ? ' selected' : ''}>${esc(p.display_name)}</option>`)
      .join('');
    return `<option value="">—</option>${opts}`;
  }

  /* Le volet secret est-il vraiment ouvert (lui et, sur l'accueil, l'« Espace organisateur ») ? */
  function secretOpen() {
    if (!els.secret || !els.secret.open || !isOrg) return false;
    for (let d = els.secret.parentElement && els.secret.parentElement.closest('details'); d; d = d.parentElement && d.parentElement.closest('details')) {
      if (!d.open) return false;
    }
    return true;
  }

  /* Volet refermé (ou déconnexion) : plus aucun ban ni préférence dans la page. */
  function clearDraft() {
    draft = null;
    els.draft.innerHTML = '';
    els.draftRules.textContent = '';
    els.braved.innerHTML = '';
    els.braved.hidden = true;
  }

  const STATUS_KEYS = ['start_problem', 'feasibility', 'wheel_status', 'locked', 'rank_check', 'max_tier_gap', 'challenge_status'];
  const statusOf = (d) => Object.fromEntries(STATUS_KEYS.map((k) => [k, d[k]]));

  function renderBraved() {
    const braved = (draft && draft.bans_braved) || [];
    els.braved.hidden = !braved.length;
    els.braved.innerHTML = braved.length
      ? `<p class="roue-braved-title">Pour toi seul (jamais affiché ni révélé ailleurs) :</p><ul>${braved.map((b) => `<li>${esc(b.text)}</li>`).join('')}</ul>`
      : '';
  }

  function renderDraft() {
    if (!draft) return;
    renderBraved();
    const players = draft.players || [];
    const names = new Map(players.map((p) => [p.player_id, p.display_name]));
    const nameList = (ids) => ids.map((id) => esc(names.get(id) || '?')).join(', ');
    els.draftRules.textContent = draft.rank_check
      ? `Contrôle des rangs : ${draft.max_tier_gap} tier${draft.max_tier_gap > 1 ? 's' : ''} d'écart au plus`
      : 'Contrôle des rangs désactivé';
    if (!players.length) { els.draft.innerHTML = '<div class="empty">Aucun joueur actif.</div>'; return; }
    const active = document.activeElement;
    const focusKey = active && active.dataset && active.dataset.field ? `${active.dataset.player}:${active.dataset.field}` : null;
    const locked = draft.locked;
    const head = `<div class="roue-draft-row is-head" role="row"><span role="columnheader">Joueur</span><span role="columnheader">Ban 🚫</span><span role="columnheader">Préférence 💘</span></div>`;
    els.draft.innerHTML = head + players.map((p) => {
      const notes = [];
      notes.push(`<span class="${p.partners ? 'muted' : 'roue-bad'}">${p.partners} partenaire${p.partners > 1 ? 's' : ''} possible${p.partners > 1 ? 's' : ''}</span>`);
      if (p.rank_blocked_ids.length) notes.push(`<span class="muted">écart de rang : ${nameList(p.rank_blocked_ids)}</span>`);
      if (p.preferred_by_ids.length) notes.push(`<span class="muted">💘 voulu par ${nameList(p.preferred_by_ids)}</span>`);
      if (!p.is_linked) notes.push('<span class="roue-bad">compte non lié</span>');
      return `<div class="roue-draft-row${p.blocked ? ' is-blocked' : ''}" role="row" data-player="${esc(p.player_id)}">
        <span class="roue-draft-player" role="cell">${avatar({ name: p.display_name, src: p.icon_url, size: 'sm', color: p.rank_color })}
          <span class="roue-draft-id"><strong>${esc(p.display_name)}</strong><span class="rank" style="--rank-color:${esc(p.rank_color)}">${esc(p.rank_label)}</span></span></span>
        <label class="roue-draft-cell" role="cell"><span class="roue-draft-label" aria-hidden="true">Ban 🚫</span><span class="sr-only">Ban ${esc(deName(p.display_name))}</span>
          <select data-player="${esc(p.player_id)}" data-field="ban"${locked ? ' disabled' : ''}>${optionList(players, p.player_id, p.ban_player_id, null)}</select></label>
        <label class="roue-draft-cell" role="cell"><span class="roue-draft-label" aria-hidden="true">Préférence 💘</span><span class="sr-only">Préférence ${esc(deName(p.display_name))}</span>
          <select data-player="${esc(p.player_id)}" data-field="pref"${locked ? ' disabled' : ''}>${optionList(players, p.player_id, p.pref_player_id, p.ban_player_id)}</select></label>
        <span class="roue-draft-notes" role="cell">${notes.join(' · ')}</span>
      </div>`;
    }).join('');
    const feas = draft.feasibility || {};
    if (!feas.ok && feas.message) {
      els.draft.insertAdjacentHTML('afterbegin', `<div class="notice notice-warning roue-feas">⚠️ ${esc(feas.message)}</div>`);
    }
    if (focusKey) {
      const [pid, field] = focusKey.split(':');
      const again = els.draft.querySelector(`select[data-player="${pid}"][data-field="${field}"]`);
      if (again) again.focus();
    }
  }

  /* Le tableau des choix : seulement volet ouvert (ce qui arrive volet refermé est jeté). */
  async function loadDraft() {
    if (!secretOpen()) return;
    try {
      const d = await adminCall('/api/admin/draft');
      if (!secretOpen()) { clearDraft(); return; }
      draft = d;
      orgStatus = statusOf(d);
      renderDraft();
      renderControls();
    } catch (e) {
      if (e.status !== 401) App.toastError(e);
    }
  }

  /* Volet fermé : seulement l'état du lancement (bouton « Lancer » et son message). */
  async function loadStatus() {
    if (!isOrg) return;
    try {
      orgStatus = await adminCall('/api/admin/wheel/status');
      renderControls();
    } catch (e) {
      if (e.status !== 401) App.toastError(e);
    }
  }

  function loadOrg() { return secretOpen() ? loadDraft() : loadStatus(); }

  if (els.secret) {
    els.secret.addEventListener('toggle', () => { if (secretOpen()) loadDraft(); else clearDraft(); });
    // Accueil : refermer l'« Espace organisateur » referme aussi le volet secret
    const outer = els.secret.parentElement && els.secret.parentElement.closest('details');
    if (outer) outer.addEventListener('toggle', () => { if (!outer.open) els.secret.open = false; });
  }

  els.draft.addEventListener('change', async (e) => {
    const select = e.target.closest('select[data-field]');
    if (!select || !draft) return;
    const pid = parseInt(select.dataset.player, 10);
    const row = (draft.players || []).find((p) => p.player_id === pid);
    if (!row) return;
    // Les deux listes de la ligne (et non l'état serveur) : deux changements rapprochés ne s'écrasent pas
    const pick = (field) => {
      const el = els.draft.querySelector(`select[data-player="${pid}"][data-field="${field}"]`);
      return el && el.value ? parseInt(el.value, 10) : null;
    };
    const ban = pick('ban');
    let pref = pick('pref');
    if (ban !== null && ban === pref) {
      pref = null;
      toast(`Préférence ${deName(row.display_name)} retirée : c'est maintenant son ban.`, { type: 'info', timeout: 4000 });
    }
    const rowSelects = Array.from(els.draft.querySelectorAll(`select[data-player="${pid}"]`));
    rowSelects.forEach((el) => { el.disabled = true; });
    try {
      const d = await adminCall(`/api/admin/draft/${pid}`, { method: 'PUT', body: { ban_player_id: ban, pref_player_id: pref } });
      orgStatus = statusOf(d);
      if (secretOpen()) { draft = d; renderDraft(); } else clearDraft();
      renderControls();
    } catch (err) {
      App.toastError(err);
      rowSelects.forEach((el) => { el.disabled = false; });
      loadDraft();
    }
  });

  async function action(btn, fn) {
    App.setLoading(btn, true);
    try {
      return await fn();
    } catch (e) {
      App.toastError(e);
      if (e && e.status === 409) refresh(true);
      return undefined;
    } finally {
      App.setLoading(btn, false);
      renderControls();
    }
  }

  els.btnStart.addEventListener('click', async () => {
    if (view && view.status === 'done') {
      const { ok } = await App.confirm({ title: 'Relancer une roue ?', message: 'Les duos actuels seront remplacés à la validation de la nouvelle roue.', confirmText: 'Relancer' });
      if (!ok) return;
    }
    const v = await action(els.btnStart, () => adminCall('/api/admin/wheel/start', { method: 'POST', body: {} }));
    if (!v) return;
    enqueue(() => adopt(v, true));
    loadOrg();
    App.pollNow();
  });

  els.btnSpin.addEventListener('click', async () => {
    if (animating || !view || !view.next) return;
    const index = view.next.index;
    const spin = await action(els.btnSpin, () => adminCall('/api/admin/wheel/spin', { method: 'POST', body: { index } }));
    if (!spin) return;
    enqueue(() => animateSpin(spin));
    App.pollNow();
  });

  els.btnFinish.addEventListener('click', async () => {
    const { ok } = await App.confirm({ title: 'Valider les duos ?', message: 'Les duos de la roue remplacent les duos existants, puis sont annoncés sur Discord avec la révélation des préférences.', confirmText: 'Valider les duos' });
    if (!ok) return;
    const res = await action(els.btnFinish, () => adminCall('/api/admin/wheel/finish', { method: 'POST', body: {} }));
    if (!res) return;
    App.pollNow();
    enqueue(() => adopt(res.wheel, true));
    loadOrg();
  });

  els.btnCancel.addEventListener('click', async () => {
    const { ok } = await App.confirm({ title: 'Annuler la roue ?', message: 'Les duos tirés pendant cette roue sont oubliés ; les duos existants ne changent pas.', confirmText: 'Annuler la roue', cancelText: 'Continuer', danger: true });
    if (!ok) return;
    const v = await action(els.btnCancel, () => adminCall('/api/admin/wheel/cancel', { method: 'POST', body: {} }));
    if (!v) return;
    enqueue(() => adopt(v, true));
    loadOrg();
    App.pollNow();
  });

  function unlock() {
    isOrg = true;
    els.gate.hidden = true;
    els.panel.hidden = false;
    els.stageControls.hidden = false;
    els.logout.hidden = false;
    renderControls();
    loadOrg();
    document.dispatchEvent(new CustomEvent('pekin:organizer', { detail: true }));
  }

  function lock(message) {
    isOrg = false;
    orgStatus = null;
    if (els.secret) els.secret.open = false;
    clearDraft();
    els.gate.hidden = false;
    els.panel.hidden = true;
    els.stageControls.hidden = true;
    els.notice.hidden = true;
    els.logout.hidden = true;
    els.gateError.textContent = message || '';
    document.dispatchEvent(new CustomEvent('pekin:organizer', { detail: false }));
  }

  els.gate.addEventListener('submit', async (e) => {
    e.preventDefault();
    els.gateError.textContent = '';
    const pw = els.gate.password.value;
    if (!pw) { els.gateError.textContent = 'Entre le mot de passe.'; return; }
    App.setLoading(els.gateSubmit, true);
    try {
      if (!(await App.verifyAdmin(pw))) { els.gateError.textContent = 'Mot de passe incorrect.'; els.gate.password.select(); return; }
      els.gate.password.value = '';
      unlock();
    } catch (err) {
      els.gateError.textContent = err.message;
    } finally {
      App.setLoading(els.gateSubmit, false);
    }
  });

  els.logout.addEventListener('click', () => { App.setAdminPassword(''); lock(); });

  /* ------------------------------------------------------------------ */
  /* Démarrage                                                           */
  /* ------------------------------------------------------------------ */
  App.ready(async () => {
    await enqueue(async () => { const v = await fetchView(); if (v) await adopt(v, false); });
    const stored = App.getAdminPassword();
    if (stored) {
      try { if (await App.verifyAdmin(stored)) unlock(); } catch (e) { /* hors ligne : panneau fermé */ }
    }
  });
})();
