/* La caisse Fret Express (/caisse) : la scène en direct (CaisseStage), la tournée de l'étape, les
   mains publiques, les chances, le journal (avec « Revoir ») et l'espace organisateur (préparer,
   ouvrir une par une, annuler les caisses scellées, marquer une fiche jouée ou défaussée).
   État de départ : #caisse-state (= GET /api/crates) ; catalogue : #caisse-catalogue.
   Direct : file d'animation comme la roue (une ouverture à la fois, maintien après chaque
   révélation, puis la présentation de la caisse suivante) ; une caisse en file ou en cours
   d'animation n'est dévoilée nulle part avant le tapis. L'organisateur suit le même rythme que les
   spectateurs (son bouton attend la fin du maintien), et un spectateur en retard raccourcit son
   maintien pour le rattraper. Le résultat est tiré par le serveur (POST /api/admin/crates/open) : la
   scène ne fait que le montrer.
   Caisse d'essai (« 🧪 Caisse d'essai », organisateur, hors tournée) : POST /api/admin/crates/trial,
   puis l'événement `crate_trial` ; elle passe dans la même file que les vraies (après le maintien
   entier de la révélation en cours, jamais écourtée pour un essai), en mode 'trial', et ne touche ni
   à l'état (tournée, mains, journal, compteurs) ni au chiffre « à ouvrir ». Toutes les pages partent
   ensemble à son `starts_at` (horloge du serveur ; une page en retard entre dans le tapis au bon
   endroit) et la révélation reste jusqu'à son `ends_at`, puis la scène revient à l'attente. Un essai
   reçu trop tard (tapis arrêté partout) n'est pas joué : pas d'essai fantôme. Le bouton d'essai suit
   l'horloge du serveur (fin de l'essai, fin de la révélation d'une vraie caisse), comme le serveur
   qui refuse avant (409). */
(function () {
  'use strict';
  const App = window.App;
  const CS = window.CaisseStage;
  const Sections = window.RaceSections;
  const esc = App.escapeHtml;
  const typo = Sections && Sections.typo ? Sections.typo : (t) => t; // confirmations et toasts, hors de la page
  const page = document.getElementById('cx-page');
  if (!page) return;

  const readJson = (id) => {
    if (Sections && Sections.readCatalogue) return Sections.readCatalogue(id);
    try { return JSON.parse((document.getElementById(id) || {}).textContent || '{}') || {}; } catch (e) { return {}; }
  };
  const catalogue = readJson('caisse-catalogue');
  let state = readJson('caisse-state');
  if (Sections && Sections.typography) Sections.typography(page);
  if (page.dataset.format !== 'race' || !CS) return; // format classique : la page le dit, rien d'autre

  const malus = catalogue.malus || {};
  const cards = (Array.isArray(malus.cards) ? malus.cards : []).filter((c) => c && c.key);
  const byKey = {};
  cards.forEach((c) => { byKey[c.key] = c; });
  const labels = malus.labels || {};
  const rules = malus.crates || {};
  const kinds = (Array.isArray(rules.kinds) ? rules.kinds : []).filter((k) => k && k.key);
  const kindByKey = {};
  kinds.forEach((k) => { kindByKey[k.key] = k; });
  const T = CS.timingOf(rules.timing);
  const HAND_LIMIT = Number(rules.hand_limit) || 2;
  const LEGENDARY_MAX = Number(rules.legendary_max) || 3;
  const FRESH_MS = T.intro_ms + T.roll_ms + T.settle_ms;
  const MIN_HOLD_MS = 1500; // révélation montrée au moins 1,5 s, même pour rattraper un retard
  const CATCHUP_MS = 3000; // spectateur en retard de plus de 3 s sur l'ouverture : maintien raccourci
  const TRIAL_EXTRA_MS = 4000; // essai sans `ends_at` : la révélation reste 4 s de plus (aucune main ne reçoit la fiche)
  const TRIAL_FAST_MS = 120000; // après un essai, relevé rapide (2 s) pendant 2 min : d'autres suivent souvent
  const TRIAL_WAIT_MAX_MS = 6000; // attente du départ commun au plus (horloge mal estimée)
  const CLOCK_MARGIN_MS = 300; // bouton d'essai : marge sur l'heure du serveur (latence de l'estimation)
  const LEGENDARY = 'légendaire';
  const RARITY_MARK = { épique: '◆', [LEGENDARY]: '★' }; // la rareté sans la couleur, comme sur le tapis
  const GAME_EVENTS = ['live_start', 'live_end', 'match_recorded'];

  // Toasts globaux : ici, la scène les montre déjà (et le toast dévoilerait la file)
  App.mutedEvents.add('crate_opened');
  App.mutedEvents.add('crates_ready');

  const els = {
    status: document.getElementById('cx-status'),
    sub: document.getElementById('cx-sub'),
    stageRoot: document.getElementById('cx-stage-root'),
    round: document.getElementById('cx-round'),
    hands: document.getElementById('cx-hands'),
    odds: document.getElementById('cx-odds'),
    log: document.getElementById('cx-log'),
    org: document.getElementById('cx-org'),
    orgBody: document.getElementById('cx-org-body'),
    jump: document.getElementById('cx-jump'),
  };
  const stage = CS.mount(els.stageRoot, { mode: 'live', catalogue });

  let lastNumber = 0; // dernière ouverture connue (animée ou trop ancienne pour l'être)
  let lastOpenedAt = 0; // son heure d'ouverture (horloge du serveur, ms) : repère des réinitialisations
  const queue = []; // ouvertures à animer : { crate, hand }
  const pending = new Set(); // id des caisses en file ou en cours d'animation (jamais dévoilées)
  let playing = null; // ouverture en cours d'animation (direct)
  let running = false;
  let shownLive = null; // dernière révélation en direct (affichée pendant le maintien, ou en fin de tournée)
  let replaying = null; // rediffusion à l'écran (caisse)
  let replayActive = false; // rediffusion en cours d'animation
  let replayHoldUntil = 0;
  let holdUntil = 0; // maintien de la dernière révélation en direct (ms, horloge locale) ; bouton « Ouvrir » compris
  let revealedAt = 0;
  let serverOffset = 0; // horloge du serveur − horloge locale (ms, à la latence près)
  let isOrg = false;
  let admin = null; // GET /api/admin/crates
  const trialsSeen = new Set(); // essais déjà joués ou écartés (la réponse et l'événement arrivent tous deux)
  let trialKind = kinds.some((k) => k.key === 'voyage') ? 'voyage' : ((kinds[0] && kinds[0].key) || 'voyage');
  let fastUntil = 0; // relevé rapide après un essai (ms, horloge locale)
  let screensFreeAt = 0; // le serveur accepte un essai à partir de (ms, horloge locale) : fin d'essai, fin de révélation
  let freeTimer = null;
  let epoch = 0; // réinitialisations (une attente de départ commun ne survit pas à l'une d'elles)
  let logAll = false;
  const orgChoices = {}; // choix de l'organisateur par étape (lanterne rouge, monuments) avant envoi

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const teamOf = (id) => ((state && state.teams) || []).find((t) => t.team_id === id) || null;
  const cardOf = (key) => byKey[key] || { key, name: 'Fiche inconnue', emoji: '❔', rarity: 'commune', rarity_label: 'Commune' };
  const rarityLabel = (r) => ((labels.rarity || {})[r]) || (r ? r.charAt(0).toUpperCase() + r.slice(1) : '');
  const swatch = (color) => `<span class="swatch" aria-hidden="true" style="--team-color:${esc(color || '')}"></span>`;
  const isPending = (id) => pending.has(id) || !!(playing && playing.crate.id === id);
  const PENDING_HTML = '📦 Ouverture en cours…';

  function hhmm(iso) {
    const t = Date.parse(iso || '');
    if (isNaN(t)) return '';
    const d = new Date(t);
    return `${d.getHours()} h ${String(d.getMinutes()).padStart(2, '0')}`;
  }

  function setHtml(el, html) {
    if (!el || el.__cxHtml === html) return false;
    el.innerHTML = html;
    el.__cxHtml = html;
    return true;
  }

  /* ------------------------------------------------------------------ */
  /* La file d'animation                                                 */
  /* ------------------------------------------------------------------ */
  function handFor(teamId) {
    const t = teamOf(teamId);
    const count = t ? (t.hand || []).length : 0;
    return { team_id: teamId, count, limit: HAND_LIMIT, over: count > HAND_LIMIT };
  }

  /* Dernière ouverture connue : son numéro et son heure (serveur). */
  function bump(crate) {
    const number = Number(crate && crate.number) || 0;
    if (number <= lastNumber) return;
    lastNumber = number;
    const at = Date.parse((crate && crate.opened_at) || '');
    if (isNaN(at)) return;
    lastOpenedAt = at;
    // Pas d'essai avant la fin de sa révélation (le serveur refuse : 409)
    freeAt(at - serverOffset + FRESH_MS + CS.holdMs(crate.rarity, T));
  }

  /* Le serveur refuse un essai avant `at` (ms, horloge locale) : le bouton d'essai attend jusque-là. */
  function freeAt(at) {
    if (!Number.isFinite(at)) return;
    const until = at + CLOCK_MARGIN_MS;
    if (until <= screensFreeAt) return;
    screensFreeAt = until;
    clearTimeout(freeTimer);
    const wait = until - Date.now();
    if (wait > 0) freeTimer = setTimeout(renderActions, wait + 30);
  }
  const serverClock = () => Date.now() + serverOffset;
  const trialTiming = (c) => CS.trialTiming(c, serverClock(), T);
  /* Un essai connu (réponse du POST ou événement) : le bouton attend sa fin, partout la même. */
  function noteTrial(c) {
    trialsSeen.add(c.id);
    fastUntil = Date.now() + TRIAL_FAST_MS;
    freeAt(trialTiming(c).end - serverOffset);
  }

  function enqueue(item) {
    if (!item || !item.crate || !Array.isArray(item.crate.reel) || isPending(item.crate.id)) return;
    pending.add(item.crate.id);
    queue.push(item);
    renderAll();
    runQueue();
  }

  // Maintien selon la rareté (légendaire, épique, sinon de base), plus long pour un essai
  const holdFor = (item) => CS.holdMs(item.crate && item.crate.rarity, T) + (item.trial ? TRIAL_EXTRA_MS : 0);
  /* Retard d'un spectateur sur une ouverture (ms), d'après l'horloge du serveur. */
  function lateness(crate) {
    const at = Date.parse((crate && crate.opened_at) || '');
    return isNaN(at) ? 0 : Date.now() + serverOffset - at;
  }
  /* Fin du maintien avant d'animer `item` : le maintien entier, ou raccourci (1,5 s de révélation) si
     ce spectateur a pris du retard sur une vraie caisse (onglet en arrière-plan, relevé lent) ; un
     essai n'écourte jamais la révélation en cours. */
  function holdEnd(item) {
    return CS.queueHoldEnd({
      holdUntil, revealedAt, late: lateness(item.crate), trial: !!item.trial, catchupMs: CATCHUP_MS, minHoldMs: MIN_HOLD_MS,
    });
  }

  /* L'attente du départ commun d'un essai : la caisse marquée ESSAI, sa sorte, « départ dans un instant ». */
  function trialIdle(c) {
    const cap = CS.trialCaption(c);
    return { mode: 'trial', kind: c.kind, label: CS.TRIAL.label, kicker: cap.kicker, title: cap.title, sub: CS.TRIAL.soon, odds: c.odds };
  }

  async function runQueue() {
    if (running) return;
    running = true;
    try {
      while (queue.length) {
        // Retour d'un onglet en arrière-plan : les plus anciennes sont dévoilées sans animation
        while (queue.length > 3) pending.delete(queue.shift().crate.id);
        const wait = holdEnd(queue[0]) - Date.now();
        if (wait > 0) {
          await sleep(Math.min(wait, 250));
          continue;
        }
        const item = queue.shift();
        // Essai dont le tapis est déjà arrêté partout (attente derrière une vraie caisse) : on le saute
        if (item.trial && trialTiming(item.crate).stale) {
          pending.delete(item.crate.id);
          renderAll();
          continue;
        }
        playing = item;
        replaying = null;
        replayActive = false;
        renderAll();
        let opts = { mode: 'live', team: item.crate.team, hand: item.hand };
        if (item.trial) {
          // Départ commun (horloge du serveur) : on attend, la caisse ESSAI à l'écran ; en retard, on
          // entre dans l'animation au bon endroit
          const start = trialTiming(item.crate).start - serverOffset;
          const wait = Math.min(start - Date.now(), TRIAL_WAIT_MAX_MS);
          if (wait > 0) {
            const mine = epoch;
            idleSig = null;
            stage.showIdle(trialIdle(item.crate));
            await sleep(wait);
            if (mine !== epoch || playing !== item) { // réinitialisation pendant l'attente
              pending.delete(item.crate.id);
              if (playing === item) playing = null;
              renderAll();
              continue;
            }
          }
          opts = { mode: 'trial', elapsed: Math.max(0, trialTiming(item.crate).late) };
        }
        const res = await stage.play(item.crate, opts);
        pending.delete(item.crate.id);
        if (playing === item) playing = null;
        if (res && !res.interrupted) {
          shownLive = item;
          revealedAt = Date.now();
          holdUntil = revealedAt + holdFor(item);
          // Essai : la révélation reste jusqu'à sa fin commune (heure du serveur), même en mouvement réduit
          const end = item.trial ? trialTiming(item.crate).end - serverOffset : NaN;
          if (Number.isFinite(end)) holdUntil = Math.max(revealedAt + MIN_HOLD_MS, end);
          setTimeout(renderAll, holdUntil - revealedAt + 30); // fin du maintien : bouton, caisse suivante
        }
        renderAll();
      }
    } finally {
      running = false;
      renderAll();
    }
  }

  /* Réinitialisation (challenge remis à zéro) : la numérotation repart à 1 et les id sont réutilisés ;
     plus rien de l'ancienne course à l'écran. */
  function resetLive() {
    epoch += 1;
    queue.length = 0;
    pending.clear();
    shownLive = null;
    replaying = null;
    replayActive = false;
    holdUntil = 0;
    replayHoldUntil = 0;
    revealedAt = 0;
    lastNumber = 0;
    lastOpenedAt = 0;
    idleSig = null;
    if (playing || stage.playing()) stage.showIdle({}); // interrompt l'animation en cours
  }

  /* Nouvel état du serveur : une ouverture récente qu'on n'a pas encore vue (événement pas encore
     reçu) est animée ; une plus ancienne est simplement affichée. */
  function adopt(view) {
    if (!view || typeof view !== 'object' || !('enabled' in view)) return;
    const serverNow = Date.parse(view.now);
    if (!isNaN(serverNow)) serverOffset = serverNow - Date.now();
    const last = Number(view.last_number) || 0;
    // Numérotation repartie en arrière dans un état plus récent que notre dernière ouverture :
    // réinitialisation manquée (événement perdu). Un état simplement en retard est plus ancien.
    if (last < lastNumber && !isNaN(serverNow) && serverNow > lastOpenedAt) resetLive();
    state = view;
    const now = isNaN(serverNow) ? Date.now() : serverNow;
    (view.recent || [])
      .filter((c) => c && Number(c.number) > lastNumber && now - Date.parse(c.opened_at) < FRESH_MS)
      .sort((a, b) => a.number - b.number)
      .forEach((c) => {
        bump(c);
        enqueue({ crate: c, hand: handFor(c.team && c.team.team_id) });
      });
    if (last > lastNumber) bump((view.history || []).find((c) => Number(c.number) === last) || { number: last });
    renderAll();
  }

  let inflight = null;
  let again = false;
  function refresh() {
    if (inflight) { again = true; return inflight; }
    inflight = App.api('/api/crates')
      .then(adopt)
      .catch((e) => console.warn('[caisse]', e))
      .finally(() => {
        inflight = null;
        if (again) { again = false; refresh(); }
      });
    if (isOrg) loadAdmin();
    return inflight;
  }

  /* ------------------------------------------------------------------ */
  /* Affichage                                                            */
  /* ------------------------------------------------------------------ */
  const historyHas = (id) => ((state && state.history) || []).some((c) => c.id === id);
  const sealedIn = (r) => (r ? (r.order || []).filter((c) => c.status === 'sealed').length : 0);
  /* Caisses de la tournée ouvertes ET montrées (une caisse en file ou en animation compte encore). */
  const shownOpened = (list) => list.filter((c) => c.status !== 'sealed' && !isPending(c.id)).length;
  /* Étape définitive dont les caisses peuvent encore arriver : après la dernière tournée lancée (une
     étape plus ancienne restée sans caisse a été sautée par l'organisateur). */
  function readyStage() {
    const stages = (state && state.stages) || [];
    const started = stages.filter((s) => s.state === 'done' || s.state === 'opening').map((s) => s.number);
    const after = started.length ? Math.max(...started) : 0;
    return stages.find((s) => s.state === 'ready' && s.number > after) || null;
  }
  /* Toutes les étapes qui distribuent sont passées : l'arrivée finale n'en distribue pas. */
  function noMoreCrates() {
    const stages = (state && state.stages) || [];
    const last = stages[stages.length - 1];
    return !!last && (last.state === 'done' || last.state === 'empty') && !readyStage();
  }

  function renderHead() {
    if (!els.status) return;
    let chip = '';
    const r = state && state.round;
    // Pour le spectateur, une caisse en file reste à ouvrir (un essai ne compte pas)
    const left = sealedIn(r) + queue.filter((i) => !i.trial).length;
    if (playing && playing.trial) chip = '<span class="chip chip-trial">🧪 Essai en cours</span>';
    else if (playing) chip = '<span class="chip chip-green">Ouverture en direct</span>';
    else if (left > 0) chip = `<span class="chip chip-gold">${esc(String(left))} à ouvrir</span>`;
    else if (state && ((state.history || []).length || state.closed)) chip = '<span class="chip">Tout est ouvert</span>';
    setHtml(els.status, chip);
    if (els.sub) {
      els.sub.textContent = state && state.closed
        ? 'La course est finie : les fiches non jouées sont perdues.'
        : 'Une caisse par duo à chaque arrivée, sauf la dernière : le tapis défile, ralentit et s’arrête sur sa fiche. Les ouvertures passent en direct sur tous les écrans.';
    }
  }

  /* La prochaine caisse scellée (sans celles déjà en file, si l'état n'est pas encore à jour). */
  function nextSealed() {
    const r = state && state.round;
    if (!r) return null;
    const next = r.next && !isPending(r.next.id) ? r.next : null;
    if (next) return next;
    const item = (r.order || []).find((c) => c.status === 'sealed' && !isPending(c.id));
    return item ? Object.assign({}, item, { odds: null, legendary_open: true, guaranteed: false }) : null;
  }

  /* Le bandeau « À suivre » : la prochaine caisse animée (déjà en file), sinon la prochaine scellée. */
  function nextLabel() {
    if (queue.length && queue[0].trial) return 'À suivre : une caisse d’essai';
    const queued = queue.length ? queue[0].crate : null;
    if (queued && queued.team) return `À suivre : ${queued.team.name}`;
    const next = nextSealed();
    if (next && next.team) return `À suivre : ${next.team.name}`;
    if (playing || !shownLive || shownLive.trial || sealedIn(state && state.round)) return '';
    const c = shownLive.crate;
    return `Toutes les caisses de ${c.city || `l’étape ${c.stage_number}`} sont ouvertes`;
  }

  let idleSig = null;
  function renderStage() {
    // Réinitialisation : la révélation d'une caisse qui n'existe plus laisse place à l'attente (un essai
    // n'est jamais dans le journal : il reste le temps de son maintien)
    if (shownLive && !shownLive.trial && !historyHas(shownLive.crate.id)) shownLive = null;
    if (replaying && !historyHas(replaying.id)) replaying = null;
    const next = nextSealed();
    const r = state && state.round;
    const now = Date.now();
    // La révélation reste le temps du maintien ; ensuite, la caisse suivante est présentée (ses
    // chances et la règle qui joue). Sans caisse suivante, la dernière révélation reste, sauf celle
    // d'un essai : la scène revient alors à l'attente (pas d'essai fantôme à l'écran).
    const showing = playing || queue.length > 0 || replayActive
      || (replaying && (now < replayHoldUntil || !next))
      || (shownLive && (now < holdUntil || (!next && !shownLive.trial)));
    if (showing) {
      idleSig = null;
      stage.setNext(nextLabel());
      return;
    }
    shownLive = null;
    replaying = null;
    stage.setNext('');
    let info;
    if (state && state.closed) {
      info = { kicker: 'Fret Express', title: 'La course est finie', sub: 'Plus aucune caisse à ouvrir.' };
    } else if (next) {
      const where = `${next.kind_emoji || '📦'} ${next.kind_name || 'Caisse'} · étape ${r.stage_number}${r.city ? `, ${r.city}` : ''}`;
      const rule = CS.ruleNote(next.guaranteed ? 'garantie' : next.legendary_open === false ? (next.rule || 'une_par_duo') : null, LEGENDARY_MAX);
      info = { kicker: 'Prochaine caisse', team: next.team, sub: where, kind: next.kind, odds: next.odds, note: rule ? rule.note : '', noteGold: !!(rule && rule.gold) };
    } else {
      const ready = readyStage();
      if (ready) info = { kicker: 'Bientôt', title: `Les caisses de ${ready.city} arrivent`, sub: 'L’organisateur vérifie le classement corrigé, puis les prépare.' };
      else if (noMoreCrates()) info = { kicker: 'Fret Express', title: 'Plus de caisse', sub: 'L’arrivée finale n’en distribue pas : jouez vos fiches, celles qui restent en main à l’arrivée sont perdues.' };
      else info = { kicker: 'Fret Express', title: 'Le tapis attend', sub: 'Les caisses arrivent avec les résultats de l’étape.' };
    }
    const sig = JSON.stringify(info);
    if (sig === idleSig) return;
    idleSig = sig;
    stage.showIdle(info);
  }

  /* La caisse d'essai : la sorte, puis le bouton (organisateur, hors tournée). */
  function trialHtml() {
    const options = kinds.map((k) => `<option value="${esc(k.key)}"${k.key === trialKind ? ' selected' : ''}>${esc(`${k.emoji} ${k.name}`)}</option>`).join('');
    return `<div class="cx-trial" role="group" aria-labelledby="cx-trial-help">
        <label class="sr-only" for="cx-trial-kind">Sorte de la caisse d’essai</label>
        <select id="cx-trial-kind" class="cx-trial-kind" data-cx-trial-kind>${options}</select>
        <button type="button" class="btn btn-ghost cx-trial-btn" data-cx-action="trial">🧪 Caisse d’essai</button>
      </div>
      <p class="help cx-trial-help" id="cx-trial-help">Caisse d’essai : jouée en direct sur tous les écrans, elle ne compte pas (rien n’est gardé).</p>`;
  }

  let actionsKind = null;
  function renderActions() {
    const r = state && state.round;
    const next = r && r.next;
    const closed = !!(state && state.closed);
    let kind = 'none';
    const canAdd = !!(admin && (admin.stages || []).some((s) => s.can_prepare && s.missing > 0));
    // Une tournée en cours passe d'abord (le serveur refuse l'essai) ; sinon, l'essai est toujours là
    if (isOrg && !closed) kind = next ? 'open' : canAdd ? 'help' : 'trial';
    if (kind !== actionsKind) {
      actionsKind = kind;
      const help = kind === 'help' ? '<p class="help">Prépare les caisses dans l’<a href="#cx-org" data-cx-action="org">Espace organisateur ↓</a></p>' : '';
      const html = kind === 'open'
        ? '<button type="button" class="btn btn-primary btn-lg cx-open" data-cx-action="open"></button>'
        : kind === 'help' || kind === 'trial' ? help + trialHtml() : '';
      stage.setActions(html, { open: openNext, trial: openTrial, org: (b, e) => { e.preventDefault(); openOrg(); } });
    }
    stage.setOrganizer(isOrg);
    // Même rythme que les spectateurs : on attend la fin du maintien de la révélation
    const busy = !!playing || queue.length > 0 || Date.now() < holdUntil;
    if (kind === 'open') {
      const btn = stage.actions.querySelector('[data-cx-action="open"]');
      if (btn && !btn.classList.contains('is-loading')) {
        btn.disabled = busy;
        btn.textContent = busy ? 'Ça roule…' : `📦 Ouvrir la caisse suivante (${r.opened + 1}/${r.total})`;
      }
    }
    const trialBtn = stage.actions.querySelector('[data-cx-action="trial"]');
    if (trialBtn && !trialBtn.classList.contains('is-loading')) {
      // … et l'heure du serveur : fin de l'essai en cours, ou de la révélation d'une vraie caisse,
      // sur tous les écrans (mouvement réduit, onglet caché, autre appareil compris)
      const wait = busy || Date.now() < screensFreeAt;
      trialBtn.disabled = wait;
      trialBtn.textContent = wait ? 'Ça roule…' : '🧪 Caisse d’essai';
    }
  }

  function roundItemHtml(c, index) {
    const team = c.team || {};
    let res;
    let cls = '';
    if (isPending(c.id)) { res = PENDING_HTML; cls = 'is-pending'; } else if (c.status === 'sealed') {
      res = '<span class="muted">À ouvrir</span>';
    } else {
      const card = cardOf(c.card_key);
      cls = `is-${CS.slug(c.rarity)}`;
      res = `${esc(card.emoji)} ${esc(card.name)}`;
    }
    const current = playing && playing.crate.id === c.id;
    return `<li class="cx-round-item${current ? ' is-current' : ''}" style="--team-color:${esc(team.color || '')}">
      <span class="cx-round-num">${esc(String(c.seq || index + 1))}</span>
      <span class="cx-round-kind" title="${esc(c.kind_name || '')}" aria-label="${esc(c.kind_name || '')}">${esc(c.kind_emoji || '📦')}</span>
      <span class="cx-round-team">${swatch(team.color)}${esc(team.name || '?')}</span>
      <span class="cx-round-res ${cls}">${res}</span>
    </li>`;
  }

  function renderRound() {
    if (!els.round) return;
    const head = (chip) => `<div class="section-head"><span class="section-label">L’ouverture</span>${chip}</div>`;
    const r = state && state.round;
    let html;
    if (r) {
      html = `${head(`<span class="chip">${esc(`${shownOpened(r.order || [])}/${r.total}`)}</span>`)}
        <h2 class="cx-round-title">Les caisses de ${esc(r.city)} · étape ${esc(String(r.stage_number))}</h2>
        <ol class="cx-round-list">${(r.order || []).map(roundItemHtml).join('')}</ol>`;
    } else {
      // Pas de tournée : la dernière tournée terminée (journal), sinon rien
      const hist = (state && state.history) || [];
      const lastStage = hist.length ? Math.max(...hist.map((c) => c.stage_number || 0)) : 0;
      const items = hist.filter((c) => c.stage_number === lastStage).sort((a, b) => (a.seq || 0) - (b.seq || 0));
      if (items.length) {
        html = `${head(`<span class="chip">${esc(`${shownOpened(items)}/${items.length}`)}</span>`)}
          <h2 class="cx-round-title">Les caisses de ${esc(items[0].city || `l’étape ${lastStage}`)} · étape ${esc(String(lastStage))}</h2>
          <ol class="cx-round-list">${items.map(roundItemHtml).join('')}</ol>`;
      } else {
        html = `${head('')}<p class="muted">${noMoreCrates() ? 'Plus aucune caisse : l’arrivée finale n’en distribue pas.' : 'Aucune caisse en attente. Les prochaines arrivent avec les résultats de l’étape.'}</p>`;
      }
    }
    setHtml(els.round, html);
  }

  function chipHtml(c, teamName) {
    if (isPending(c.id)) return `<span class="cx-chip is-pending">${PENDING_HTML}</span>`;
    const card = cardOf(c.card_key);
    const r = CS.slug(c.rarity || card.rarity);
    const main = `<button type="button" class="cx-chip is-${r}" data-card="${esc(card.key)}" title="${esc(`${card.name} · ${rarityLabel(c.rarity)} : lire la fiche`)}">${esc(card.emoji)} ${esc(card.name)}</button>`;
    if (!isOrg) return main;
    return `<span class="cx-chip-wrap">${main}<button type="button" class="cx-chip-x" data-manage="${esc(String(c.id))}" aria-label="${esc(`Gérer ${card.name} de ${teamName}`)}" title="Jouée, défaussée…">⋯</button></span>`;
  }

  function pastHtml(list, label, teamName) {
    const items = list.filter((c) => !isPending(c.id)).map((c) => {
      const card = cardOf(c.card_key);
      const target = c.target_team_id ? teamOf(c.target_team_id) : null;
      const bits = [];
      if (target) bits.push(`sur ${target.name}`);
      if (c.played_stage) bits.push(`étape ${c.played_stage}`);
      const text = `${card.emoji} ${card.name}${bits.length ? ` (${bits.join(', ')})` : ''}`;
      return isOrg
        ? `<button type="button" class="cx-link cx-past-item" data-manage="${esc(String(c.id))}" aria-label="${esc(`Gérer ${card.name} de ${teamName}`)}">${esc(text)}</button>`
        : `<span class="cx-past-item">${esc(text)}</span>`;
    });
    return items.length ? `${label} : ${items.join(' · ')}` : '';
  }

  function renderHands() {
    if (!els.hands) return;
    const teams = ((state && state.teams) || []).slice().sort((a, b) => (a.slot || 0) - (b.slot || 0));
    if (!teams.length) { setHtml(els.hands, '<li class="muted">Les duos apparaîtront ici.</li>'); return; }
    setHtml(els.hands, teams.map((t) => {
      const hand = t.hand || [];
      const chips = hand.map((c) => chipHtml(c, t.name));
      for (let i = hand.length; i < HAND_LIMIT; i += 1) chips.push('<span class="cx-chip is-empty">Libre</span>');
      const over = hand.length > HAND_LIMIT;
      const past = [pastHtml(t.played || [], 'Jouées', t.name), pastHtml(t.discarded || [], 'Défaussées', t.name)].filter(Boolean).join(' · ');
      const members = (t.members || []).join(' & ');
      return `<li class="cx-hand${over ? ' is-over' : ''}" style="--team-color:${esc(t.color || '')}">
        <div class="cx-hand-head">${swatch(t.color)}<span class="cx-hand-name">${esc(t.name)}</span>${members ? `<span class="cx-hand-members">${esc(members)}</span>` : ''}<span class="cx-hand-count" aria-label="${esc(`${hand.length} fiche${hand.length > 1 ? 's' : ''} en main sur ${HAND_LIMIT}`)}">${esc(`${hand.length}/${HAND_LIMIT}`)}</span></div>
        <div class="cx-hand-cards">${chips.join('')}</div>
        ${over ? `<span class="cx-over">${esc(`${hand.length} fiches : ${hand.length - HAND_LIMIT} à jouer ou défausser au plus tard 1 h avant le départ`)}</span>` : ''}
        ${past ? `<p class="cx-hand-past">${past}</p>` : ''}
      </li>`;
    }).join(''));
  }

  function oddsText(odds) {
    return odds.filter((o) => Number(o.pct) > 0).map((o) => `${CS.formatPct(o.pct)} % ${o.rarity}`).join(' · ');
  }
  function oddsBar(odds) {
    return `<span class="cx-odds-bar" aria-hidden="true">${odds.filter((o) => Number(o.pct) > 0)
      .map((o) => `<span class="is-${CS.slug(o.rarity)}" style="--pct:${Math.max(0, Math.min(100, Number(o.pct) || 0))}"></span>`).join('')}</span>`;
  }

  function renderOdds() {
    if (!els.odds) return;
    const list = kinds.map((k) => `<li class="cx-kind" data-kind="${esc(k.key)}"><span class="cx-kind-emoji" aria-hidden="true">${esc(k.emoji)}</span><span class="cx-kind-text"><strong>${esc(k.name)}</strong><span class="cx-kind-who">${esc(k.who)}</span></span>${oddsBar(k.odds || [])}<span class="cx-odds-text">${esc(oddsText(k.odds || []))}</span></li>`).join('');
    // Légendaires sorties, sans celles encore en file (pas de spoiler)
    const hist = ((state && state.history) || []).filter((c) => c.rarity === LEGENDARY && !isPending(c.id));
    const drawn = Math.max(0, Number((state && state.legendary && state.legendary.drawn) || 0)
      - ((state && state.history) || []).filter((c) => c.rarity === LEGENDARY && isPending(c.id)).length);
    const holders = hist.map((c) => (c.team && c.team.name) || '').filter(Boolean);
    const voyage = kinds.find((k) => k.key === 'voyage') || kinds[0];
    const gpd = App.gamesPerDay;
    const contents = voyage ? CS.cardOdds(cards, voyage, { gamesPerDay: gpd }) : [];
    const tiles = contents.map(({ card, pct }) => `<div class="cx-tile is-mini is-${CS.slug(card.rarity)}"><span class="cx-tile-emoji" aria-hidden="true">${esc(card.emoji)}</span><span class="cx-tile-name">${esc(card.name)}</span><span class="cx-tile-pct">${pct > 0 ? `${esc(CS.formatPct(pct))} %` : '—'}</span></div>`).join('');
    const html = `<div class="section-head"><span class="section-label">Les chances</span></div>
      <ul class="cx-kinds">${list}</ul>
      <p class="cx-legendary-count">Légendaires sorties : <strong>${esc(`${drawn} sur ${LEGENDARY_MAX}`)}</strong>${holders.length ? ` · ${esc(holders.join(', '))}` : ''}</p>
      ${voyage ? `<details class="cx-contents"><summary>Ce que contient la ${esc((voyage.name || 'caisse').toLowerCase())} (${esc(String(cards.length))} fiches)</summary>
        <div class="cx-contents-grid">${tiles}</div>
        <p class="help">Sans quota, Sac à dos lesté est retiré des caisses.</p></details>` : ''}
      <p class="help">Le site tire la fiche au moment où la caisse s’ouvre ; le tapis ne fait que la montrer. Dans une rareté, toutes les fiches ont la même chance.</p>`;
    const details = els.odds.querySelector('details.cx-contents');
    const open = !!(details && details.open);
    if (setHtml(els.odds, html) && open) {
      const again2 = els.odds.querySelector('details.cx-contents');
      if (again2) again2.open = true;
    }
  }

  function renderLog() {
    if (!els.log) return;
    const hist = (state && state.history) || [];
    if (!hist.length) { setHtml(els.log, '<li class="muted">Aucune caisse ouverte pour l’instant.</li>'); return; }
    const busy = !!playing || queue.length > 0;
    const shown = logAll ? hist : hist.slice(0, 30);
    const items = shown.map((c) => {
      const team = c.team || {};
      const when = `<time datetime="${esc(c.opened_at || '')}">${esc(hhmm(c.opened_at))}</time>`;
      const who = `<span class="cx-log-team">${swatch(team.color)}${esc(team.name || '?')}</span>`;
      const kind = `<span class="cx-log-kind" title="${esc(c.kind_name || '')}" aria-label="${esc(c.kind_name || '')}">${esc(c.kind_emoji || '📦')}</span>`;
      if (isPending(c.id)) return `<li class="cx-log-item is-pending">${when}${who}${kind}<span class="cx-log-card">${PENDING_HTML}</span></li>`;
      const card = cardOf(c.card_key);
      const r = CS.slug(c.rarity);
      const rar = RARITY_MARK[c.rarity] ? `${RARITY_MARK[c.rarity]} ${rarityLabel(c.rarity)}` : rarityLabel(c.rarity);
      return `<li class="cx-log-item is-${r}">${when}${who}${kind}<span class="cx-log-card">${esc(card.emoji)} ${esc(card.name)}</span><span class="cx-log-rarity">${esc(rar)}</span>${c.rule === 'garantie' ? '<span class="chip chip-gold">Garantie</span>' : ''}<button type="button" class="btn btn-ghost btn-sm" data-replay="${esc(String(c.id))}"${busy ? ' disabled' : ''}>Revoir</button></li>`;
    }).join('');
    const more = !logAll && hist.length > 30 ? `<li><button type="button" class="btn btn-ghost btn-sm cx-log-more" data-log-all>Tout afficher (${esc(String(hist.length))})</button></li>` : '';
    setHtml(els.log, items + more);
  }

  function renderAll() {
    if (!state || !('enabled' in state)) return;
    renderHead();
    renderStage();
    renderActions();
    renderRound();
    renderHands();
    renderOdds();
    renderLog();
    if (isOrg) renderOrg();
    const trialHelp = els.orgBody && els.orgBody.querySelector('.cx-org-trial');
    if (trialHelp) trialHelp.hidden = !!state.closed; // course finie : plus de caisse, même d'essai
    updateJump();
    // Pas de toast de partie par-dessus le tapis ou la révélation (ils s'affichent après le maintien)
    if (App.holdGameToasts) App.holdGameToasts('caisse', !!playing || queue.length > 0 || Date.now() < holdUntil || replayActive);
  }

  /* ------------------------------------------------------------------ */
  /* Fiches : lire, rejouer, gérer                                        */
  /* ------------------------------------------------------------------ */
  function openCardModal(key) {
    const card = byKey[key];
    if (!card) return;
    const html = Sections && Sections.card ? Sections.card(card, labels) : `<p>${esc(card.effect || '')}</p>`;
    const modal = App.openModal({
      title: card.name, html: `<div class="cx-card-modal-body">${html}</div>`, className: 'cx-card-modal',
      actions: [{ label: 'Fermer', className: 'btn-primary', onClick: ({ close }) => close() }],
    });
    typoModal(modal);
  }

  /* Les modales sont hors de #cx-page : même typographie française que la page */
  function typoModal(modal) {
    if (Sections && Sections.typography && modal && modal.el) Sections.typography(modal.el);
  }

  async function replay(id, btn) {
    if (playing || queue.length) return;
    let crate = ((state && state.recent) || []).find((c) => c.id === id);
    if (!crate) {
      App.setLoading(btn, true);
      try { crate = await App.api(`/api/crates/${encodeURIComponent(id)}`); } catch (e) { App.toastError(e); return; } finally { App.setLoading(btn, false); }
    }
    if (!crate || playing || queue.length) return;
    replaying = crate;
    replayActive = true;
    renderAll();
    if (!stageInView()) scrollToStage();
    const res = await stage.play(crate, { mode: 'replay', team: crate.team });
    if (replaying !== crate) return; // une ouverture en direct l'a interrompue
    replayActive = false;
    if (res && !res.interrupted) {
      const hold = CS.holdMs(crate.rarity, T);
      replayHoldUntil = Date.now() + hold;
      setTimeout(renderAll, hold + 30);
    } else replaying = null;
    renderAll();
  }

  function findCrate(id) {
    for (const t of (state && state.teams) || []) {
      for (const list of [t.hand, t.played, t.discarded]) {
        const c = (list || []).find((x) => x.id === id);
        if (c) return c;
      }
    }
    return ((state && state.history) || []).find((x) => x.id === id) || null;
  }

  function manage(id) {
    const c = findCrate(id);
    if (!c) return;
    const card = cardOf(c.card_key);
    const team = c.team || {};
    const others = ((state && state.teams) || []).filter((t) => t.team_id !== team.team_id);
    const stages = ((admin && admin.stages) || []).map((s) => s.number);
    const maxStage = Math.max(5, ...stages.map((n) => n + 1), c.stage_number + 1);
    const stageOpts = [];
    for (let n = 2; n <= maxStage; n += 1) stageOpts.push(`<option value="${n}"${(c.played_stage || c.stage_number + 1) === n ? ' selected' : ''}>Étape ${n}</option>`);
    const statusLabel = { in_hand: 'en main', played: 'jouée', discarded: 'défaussée' }[c.status] || c.status;
    const html = `<div class="cx-manage">
      <p>${esc(card.emoji)} <strong>${esc(card.name)}</strong> · ${esc(rarityLabel(c.rarity))}, de <strong>${esc(team.name || '?')}</strong> (tirée à l’étape ${esc(String(c.stage_number))}) : ${esc(statusLabel)}.</p>
      <p class="help">Marque-la jouée après le dévoilement (1 h avant le départ), pas avant : tout le monde voit les mains.</p>
      <div class="field"><label for="cx-manage-target">Duo visé (facultatif)</label><select id="cx-manage-target" name="target"><option value="">—</option>${others.map((t) => `<option value="${esc(String(t.team_id))}"${c.target_team_id === t.team_id ? ' selected' : ''}>${esc(t.name)}</option>`).join('')}</select></div>
      <div class="field"><label for="cx-manage-stage">Étape où elle est jouée (facultatif)</label><select id="cx-manage-stage" name="stage"><option value="">—</option>${stageOpts.join('')}</select></div>
    </div>`;
    const send = async (status, modal, close) => {
      const body = { status };
      if (status === 'played') {
        const target = modal.querySelector('#cx-manage-target').value;
        const st = modal.querySelector('#cx-manage-stage').value;
        body.target_team_id = target ? parseInt(target, 10) : null;
        body.played_stage = st ? parseInt(st, 10) : null;
      }
      try {
        const res = await adminCall(`/api/admin/crates/${encodeURIComponent(id)}`, { method: 'PATCH', body });
        close();
        if (res && res.public) adopt(res.public);
        App.toast(typo(`${card.name} : ${{ in_hand: 'remise en main', played: 'marquée jouée', discarded: 'défaussée' }[status]}.`), { type: 'success', timeout: 3000 });
      } catch (e) {
        if (e.status !== 401) App.toastError(e);
      }
    };
    const actions = [{ label: 'Annuler', className: 'btn-ghost', onClick: ({ close }) => close() }];
    if (c.status !== 'in_hand') actions.push({ label: 'Remettre en main', onClick: ({ modal, close }) => send('in_hand', modal, close) });
    if (c.status !== 'discarded') actions.push({ label: 'Défaussée', className: 'btn-danger', onClick: ({ modal, close }) => send('discarded', modal, close) });
    actions.push({ label: c.status === 'played' ? 'Enregistrer' : 'Jouée', className: 'btn-primary', onClick: ({ modal, close }) => send('played', modal, close) });
    typoModal(App.openModal({ title: `Gérer ${card.name}`, html, actions, className: 'cx-manage-modal' }));
  }

  page.addEventListener('click', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    const chip = t.closest('[data-card]');
    if (chip) { openCardModal(chip.dataset.card); return; }
    const m = t.closest('[data-manage]');
    if (m) { manage(parseInt(m.dataset.manage, 10)); return; }
    const r = t.closest('[data-replay]');
    if (r) { replay(parseInt(r.dataset.replay, 10), r); return; }
    if (t.closest('[data-log-all]')) { logAll = true; renderLog(); }
  });

  /* ------------------------------------------------------------------ */
  /* Organisateur                                                         */
  /* ------------------------------------------------------------------ */
  function adminCall(path, options) {
    return App.api(path, Object.assign({ admin: true }, options || {})).catch((e) => {
      if (e && e.status === 401) lock('Mot de passe refusé : reconnecte-toi.');
      throw e;
    });
  }

  function stageInView() {
    const r = stage.section.getBoundingClientRect();
    return r.top >= -40 && r.bottom <= window.innerHeight + 40;
  }
  function scrollToStage() {
    stage.section.scrollIntoView({ block: 'start', behavior: App.reducedMotion ? 'auto' : 'smooth' });
  }

  async function openNext(btn) {
    const r = state && state.round;
    const next = r && r.next;
    if (!next || playing || queue.length) return;
    App.setLoading(btn, true);
    try {
      const res = await adminCall('/api/admin/crates/open', { method: 'POST', body: { crate_id: next.id } });
      if (res && res.crate) {
        // La tournée après ouverture (la caisse suivante) ; le compte des légendaires attend le
        // relevé, qui tient compte des caisses en file (rien n'est dévoilé avant le tapis)
        if (res.round !== undefined) state = Object.assign({}, state, { round: res.round });
        // Sa propre ouverture : animée d'après l'id (le numéro repart à 1 après une réinitialisation)
        const c = res.crate;
        if (!isPending(c.id) && !(shownLive && shownLive.crate.id === c.id)) {
          bump(c);
          enqueue({ crate: c, hand: res.hand });
        }
        stage.section.focus({ preventScroll: true });
        if (!stageInView()) scrollToStage();
      }
    } catch (e) {
      if (e.status === 409) App.toast(typo(e.message), { type: 'warning' });
      else if (e.status !== 401) App.toastError(e);
    } finally {
      App.setLoading(btn, false);
      renderActions();
      refresh();
      App.pollNow();
    }
  }

  /* Caisse d'essai : le serveur tire et diffuse ; on la joue tout de suite (l'événement, arrivé avant ou
     après, est écarté par son id). */
  async function openTrial(btn) {
    if (playing || queue.length || Date.now() < holdUntil || Date.now() < screensFreeAt) return;
    const kind = trialKind;
    App.setLoading(btn, true);
    try {
      const res = await adminCall('/api/admin/crates/trial', { method: 'POST', body: { kind } });
      const c = res && res.crate;
      if (c && c.trial && !trialsSeen.has(c.id)) {
        noteTrial(c);
        enqueue({ crate: c, trial: true });
        stage.section.focus({ preventScroll: true });
        if (!stageInView()) scrollToStage();
      }
    } catch (e) {
      if (e.status === 409 || e.status === 400) App.toast(typo(e.message), { type: 'warning' });
      else if (e.status !== 401) App.toastError(e);
    } finally {
      App.setLoading(btn, false);
      renderActions();
    }
  }
  stage.actions.addEventListener('change', (e) => {
    const sel = e.target && e.target.closest && e.target.closest('[data-cx-trial-kind]');
    if (sel && kindByKey[sel.value]) trialKind = sel.value;
  });

  function openOrg() {
    if (!els.org) return;
    els.org.open = true;
    els.org.scrollIntoView({ block: 'start', behavior: App.reducedMotion ? 'auto' : 'smooth' });
  }

  const ORG_HELP = 'Ouvre les caisses une fois l’étape définitive et ton classement corrigé publié, au plus tard 2 h avant le départ suivant. Touche P pour projeter.';
  const TRIAL_HELP = 'Pour tester avant la fin de l’étape 1 : « 🧪 Caisse d’essai », sous la scène (sorte au choix), joue le vrai déroulé sur tous les écrans ouverts sur cette page (ton PC, ton téléphone, ceux des joueurs), qui partent ensemble deux ou trois secondes après le clic. Le serveur tire la fiche avec les chances de base, mais rien n’est gardé : ni main, ni journal, ni compteur, ni Discord. Possible à tout moment de la course, sauf pendant une tournée et le temps de la révélation d’une caisse qui vient de s’ouvrir.';
  function orgSkeleton() {
    if (!els.orgBody || els.orgBody.__cxOrg) return;
    els.orgBody.__cxOrg = true;
    els.orgBody.innerHTML = `<div class="cx-org-head"><h2>Organisateur</h2><button type="button" class="btn btn-ghost btn-sm" id="cx-logout" hidden>Se déconnecter</button></div>
      <form class="cx-gate" id="cx-gate" autocomplete="off">
        <div class="field"><label for="cx-pw">Mot de passe organisateur</label><input id="cx-pw" type="password" name="password" autocomplete="current-password" required>
          <div class="help">Le même que pour la page Admin. Pas besoin de mot de passe pour regarder les ouvertures.</div></div>
        <div class="form-error" id="cx-gate-error"></div>
        <div><button type="submit" class="btn btn-primary" id="cx-gate-submit">Se connecter</button></div>
      </form>
      <div id="cx-org-panel" class="stack" hidden><div class="cx-org-stages" id="cx-org-stages"></div></div>
      <p class="help">${esc(ORG_HELP)}</p>
      <p class="help cx-org-trial">${esc(TRIAL_HELP)}</p>`;
    const gate = document.getElementById('cx-gate');
    gate.addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = document.getElementById('cx-gate-error');
      const submit = document.getElementById('cx-gate-submit');
      errEl.textContent = '';
      const pw = gate.password.value;
      if (!pw) { errEl.textContent = 'Entre le mot de passe.'; return; }
      App.setLoading(submit, true);
      try {
        if (!(await App.verifyAdmin(pw))) { errEl.textContent = 'Mot de passe incorrect.'; gate.password.select(); return; }
        gate.password.value = '';
        unlock();
      } catch (err) {
        errEl.textContent = err.message;
      } finally {
        App.setLoading(submit, false);
      }
    });
    document.getElementById('cx-logout').addEventListener('click', () => { App.setAdminPassword(''); lock(); });
    document.getElementById('cx-org-stages').addEventListener('change', (e) => {
      const card = e.target.closest('[data-org-stage]');
      if (!card) return;
      const n = parseInt(card.dataset.orgStage, 10);
      const last = card.querySelector('select[data-last]');
      const mons = Array.from(card.querySelectorAll('input[data-monument]:checked')).map((i) => parseInt(i.value, 10));
      orgChoices[n] = { last: last ? last.value : undefined, monuments: mons };
      updateOrgCard(card, n);
    });
    document.getElementById('cx-org-stages').addEventListener('click', (e) => {
      const prep = e.target.closest('[data-prepare]');
      if (prep) { prepare(parseInt(prep.dataset.prepare, 10), prep); return; }
      const cancel = e.target.closest('[data-cancel]');
      if (cancel) cancelRound(parseInt(cancel.dataset.cancel, 10), cancel);
    });
  }

  function unlock(silent) {
    const was = isOrg;
    isOrg = true;
    orgSkeleton();
    document.getElementById('cx-gate').hidden = true;
    document.getElementById('cx-org-panel').hidden = false;
    document.getElementById('cx-logout').hidden = false;
    loadAdmin();
    renderAll();
    if (!was && !silent) document.dispatchEvent(new CustomEvent('pekin:organizer', { detail: true }));
  }

  function lock(message, silent) {
    const was = isOrg;
    isOrg = false;
    admin = null;
    orgSkeleton();
    document.getElementById('cx-gate').hidden = false;
    document.getElementById('cx-org-panel').hidden = true;
    document.getElementById('cx-logout').hidden = true;
    document.getElementById('cx-gate-error').textContent = message || '';
    renderAll();
    if (was && !silent) document.dispatchEvent(new CustomEvent('pekin:organizer', { detail: false }));
  }

  // Connexion ou déconnexion ailleurs dans la page (même événement que la roue)
  document.addEventListener('pekin:organizer', (e) => {
    if (e.detail && !isOrg && App.getAdminPassword()) unlock(true);
    else if (!e.detail && isOrg) lock('', true);
  });

  let adminInflight = false;
  async function loadAdmin() {
    if (!isOrg || adminInflight) return;
    adminInflight = true;
    try {
      admin = await adminCall('/api/admin/crates');
      renderOrg();
    } catch (e) {
      if (e.status !== 401) console.warn('[caisse]', e);
    } finally {
      adminInflight = false;
    }
  }

  const STATE_CHIP = {
    waiting: () => ['', 'En attente du classement définitif'],
    empty: () => ['', 'Personne n’a joué'],
    ready: () => ['chip-gold', 'Prête'],
    opening: (s) => ['chip-green', `En cours (${s.opened}/${s.opened + s.sealed})`],
    done: (s) => ['', `Ouverte (${s.opened}/${s.opened})`],
  };
  const REASON = { played: 'a joué', last: 'lanterne rouge', monument: 'monument, en plus' };
  const kindInfo = (key) => kindByKey[key] || { key, name: key, emoji: '📦' };
  const crates = (k) => (k > 1 ? `${k} caisses` : 'une caisse');
  const stageOf = (n) => ((admin && admin.stages) || []).find((x) => x.number === n) || null;

  /* Choix en vigueur pour une étape : ceux des sélecteurs, sinon ceux du serveur (les caisses déjà
     préparées font foi, sinon le site). */
  function orgChoice(s) {
    const c = orgChoices[s.number] || {};
    const server = s.last_team_id === null || s.last_team_id === undefined ? 'none' : String(s.last_team_id);
    return {
      last: c.last !== undefined ? c.last : server,
      monuments: (c.monuments || s.monument_team_ids || []).map(Number),
    };
  }

  /* Ce que donnerait « Préparer » avec ces choix : les caisses dues (celles déjà en base font foi),
     puis les caisses en base hors de ce plan (annulation, correction). */
  function orgPlan(s) {
    const choice = orgChoice(s);
    const rows = {};
    (s.existing || []).forEach((r) => { rows[r.key] = r; });
    const played = s.played || [];
    const lastId = choice.last === 'none' ? null : Number(choice.last);
    const items = played.map((p) => {
      const want = p.team_id === lastId ? 'revanche' : 'voyage';
      const key = `s${s.number}:t${p.team_id}:base`;
      return { key, team: p, want, why: want === 'revanche' ? 'last' : 'played', row: rows[key] || null };
    });
    played.filter((p) => choice.monuments.includes(p.team_id)).forEach((p) => {
      const key = `s${s.number}:t${p.team_id}:monument`;
      items.push({ key, team: p, want: 'monument', why: 'monument', row: rows[key] || null });
    });
    const keys = new Set(items.map((i) => i.key));
    const teamInfo = (id) => played.find((p) => p.team_id === id) || (s.proposal || []).find((p) => p.team_id === id) || teamOf(id) || { team_id: id, name: '?' };
    const extra = (s.existing || []).filter((r) => !keys.has(r.key))
      .map((r) => ({ key: r.key, team: teamInfo(r.team_id), want: null, why: r.reason, row: r, extra: true }));
    return { items: items.concat(extra), missing: items.filter((i) => !i.row) };
  }

  function planItemHtml(i) {
    const r = i.row;
    const k = kindInfo(r ? r.kind : i.want);
    const why = r ? r.reason : i.why;
    const open = r && r.status !== 'sealed';
    let note = '';
    if (r && i.extra) {
      note = open ? 'Hors de tes choix, mais déjà ouverte : elle reste acquise.' : 'Hors de tes choix : annule les caisses non ouvertes pour la retirer.';
    } else if (r && r.kind !== i.want) {
      const kname = kindInfo(r.kind).name;
      note = open ? `Déjà ouverte en ${kname} : elle reste acquise.` : `Scellée en ${kname} : annule les caisses non ouvertes pour la corriger.`;
    }
    const stateHtml = !r ? '<span class="cx-prop-state is-todo">à préparer</span>'
      : open ? '<span class="cx-prop-state is-open">✓ ouverte</span>' : '<span class="cx-prop-state">scellée</span>';
    const color = (i.team && i.team.color) || '';
    return `<li class="${note ? 'has-note' : ''}" style="--team-color:${esc(color)}"><span class="cx-prop-emoji" aria-hidden="true">${esc(k.emoji)}</span><span class="cx-prop-main"><strong>${swatch(color)}${esc((i.team && i.team.name) || '?')}</strong><span class="muted">${esc(`${k.name} · ${REASON[why] || why}`)}</span>${note ? `<span class="cx-prop-note">${esc(note)}</span>` : ''}</span>${stateHtml}</li>`;
  }

  function orgChipHtml(s, plan) {
    const [cls, text] = (STATE_CHIP[s.state] || STATE_CHIP.waiting)(s);
    const n = s.can_prepare && (s.existing || []).length ? plan.missing.length : 0;
    return `<span class="chip ${n ? 'chip-gold' : cls}">${esc(n ? `${text} · ${n} à préparer` : text)}</span>`;
  }

  function orgActionsHtml(s, plan) {
    const n = plan.missing.length;
    const some = (s.existing || []).length > 0;
    let prepare = '';
    if (n > 0) {
      const label = some ? `Ajouter ${n > 1 ? `les ${n} caisses manquantes` : 'la caisse manquante'}` : `📦 Préparer ${n > 1 ? `les ${n} caisses` : 'la caisse'} de l’étape ${s.number}`;
      prepare = `<button type="button" class="btn btn-primary" id="cx-prep-${esc(String(s.number))}" data-prepare="${esc(String(s.number))}"${s.can_prepare ? '' : ' disabled'}>${esc(label)}</button>`;
    }
    const cancel = s.sealed > 0 ? `<button type="button" class="btn btn-danger" id="cx-cancel-${esc(String(s.number))}" data-cancel="${esc(String(s.number))}">Annuler les caisses non ouvertes</button>` : '';
    const ok = some && !n ? '<p class="cx-org-ok">✓ Toutes les caisses dues sont là.</p>' : '';
    // La raison d'un blocage n'a d'intérêt que s'il reste quelque chose à préparer
    const why = s.blocked && (n > 0 || !some) ? `<p class="help">${esc(s.blocked)}</p>` : '';
    return `${ok}${prepare || cancel ? `<div class="btn-row">${prepare}${cancel}</div>` : ''}${why}`;
  }

  function orgStageHtml(s) {
    const choice = orgChoice(s);
    const played = s.played || [];
    const plan = orgPlan(s);
    const num = esc(String(s.number));
    let selects = '';
    if (played.length && (s.can_prepare || s.state === 'waiting')) {
      const fields = `<div class="field"><label for="cx-last-${num}">Lanterne rouge</label><select id="cx-last-${num}" data-last><option value="none"${choice.last === 'none' ? ' selected' : ''}>Personne</option>${played.map((p) => `<option value="${esc(String(p.team_id))}"${choice.last === String(p.team_id) ? ' selected' : ''}>${esc(`${p.position}. ${p.name}`)}</option>`).join('')}</select></div>
      <fieldset><legend>Conquérant du monument</legend>${played.map((p) => `<label for="cx-mon-${num}-${esc(String(p.team_id))}"><input type="checkbox" id="cx-mon-${num}-${esc(String(p.team_id))}" data-monument value="${esc(String(p.team_id))}"${choice.monuments.includes(p.team_id) ? ' checked' : ''}> ${esc(p.name)}</label>`).join('')}</fieldset>`;
      // Étape déjà distribuée : la correction reste possible, repliée
      const folded = (s.existing || []).length > 0 && !plan.missing.length && !orgChoices[s.number];
      selects = folded ? `<details class="cx-org-fix" data-org-fix="${num}"><summary>Corriger la lanterne rouge ou le monument</summary><div class="stack">${fields}</div></details>` : fields;
    }
    return `<article class="cx-org-stage${s.state === 'ready' ? ' is-ready' : ''}" data-org-stage="${num}">
      <div class="cx-org-stage-head"><h3>${esc(`Étape ${s.number} · ${s.city}`)}</h3><span data-org-chip>${orgChipHtml(s, plan)}</span></div>
      <ul class="cx-proposal" data-org-plan>${plan.items.map(planItemHtml).join('')}</ul>
      ${selects}
      ${(s.warnings || []).length ? `<ul class="cx-warnings">${s.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
      <div class="cx-org-actions" data-org-actions>${orgActionsHtml(s, plan)}</div>
    </article>`;
  }

  /* Un sélecteur a changé : seuls le plan, la pastille et les boutons de la carte sont redessinés. */
  function updateOrgCard(card, n) {
    const s = stageOf(n);
    if (!s || !card) return;
    const plan = orgPlan(s);
    setHtml(card.querySelector('[data-org-chip]'), orgChipHtml(s, plan));
    setHtml(card.querySelector('[data-org-plan]'), plan.items.map(planItemHtml).join(''));
    setHtml(card.querySelector('[data-org-actions]'), orgActionsHtml(s, plan));
  }

  function renderOrg() {
    const box = document.getElementById('cx-org-stages');
    if (!box || !isOrg) return;
    if (!admin) { setHtml(box, '<p class="muted">Chargement…</p>'); return; }
    const active = document.activeElement;
    if (box.contains(active) && active.tagName === 'SELECT') return; // liste peut-être ouverte : on attend
    const focusId = box.contains(active) && active.id ? active.id : null;
    const opened = Array.from(box.querySelectorAll('details[data-org-fix][open]')).map((d) => d.dataset.orgFix);
    const blocked = admin.blocked ? `<p class="notice notice-warning">${esc(admin.blocked)}</p>` : '';
    if (!setHtml(box, blocked + ((admin.stages || []).map(orgStageHtml).join('') || '<p class="muted">Aucune étape datée.</p>'))) return;
    opened.forEach((n) => { const d = box.querySelector(`details[data-org-fix="${n}"]`); if (d) d.open = true; });
    const back = focusId && document.getElementById(focusId);
    if (back && !back.disabled) back.focus({ preventScroll: true });
  }

  async function prepare(n, btn) {
    const s = stageOf(n);
    if (!s) return;
    const plan = orgPlan(s);
    const choice = orgChoice(s);
    const body = { stage_number: n };
    // Choix envoyés seulement s'ils diffèrent du site (le serveur reprend alors les siens)
    const defLast = s.default_last_team_id === null || s.default_last_team_id === undefined ? 'none' : String(s.default_last_team_id);
    if (choice.last !== defLast) body.last_team_id = choice.last === 'none' ? null : parseInt(choice.last, 10);
    const chosen = choice.monuments.slice().sort((a, b) => a - b);
    const defMons = (s.default_monument_team_ids || []).map(Number).sort((a, b) => a - b);
    if (JSON.stringify(chosen) !== JSON.stringify(defMons)) body.monument_team_ids = chosen;
    const count = plan.missing.length;
    if (!count) return;
    const some = (s.existing || []).length > 0;
    const list = plan.missing.map((i) => `<li>${esc(typo(`${kindInfo(i.want).emoji} ${i.team.name} : ${kindInfo(i.want).name} (${REASON[i.why] || i.why})`))}</li>`).join('');
    const { ok } = await App.confirm({
      title: typo(some ? `Ajouter ${crates(count)} à l’étape ${n} ?` : `Préparer ${crates(count)} ?`),
      message: typo('L’ordre d’ouverture est tiré au sort. Vérifie d’abord la lanterne rouge et le monument : une caisse ouverte ne se rouvre pas.'),
      extraHtml: `<ul class="cx-confirm-list">${list}</ul>`,
      confirmText: some ? 'Ajouter' : 'Préparer',
    });
    if (!ok) return;
    App.setLoading(btn, true);
    try {
      const res = await adminCall('/api/admin/crates/prepare', { method: 'POST', body });
      delete orgChoices[n];
      if (res && res.public) adopt(res.public);
      App.toast(typo(some ? `📦 ${count > 1 ? `${count} caisses ajoutées` : 'Une caisse ajoutée'} à ${s.city} : ${count > 1 ? 'ouvre-les une par une' : 'ouvre-la'}.` : `📦 Les caisses de ${s.city} sont prêtes : ouvre-les une par une.`), { type: 'success' });
      scrollToStage();
    } catch (e) {
      if (e.status === 409 || e.status === 400) App.toast(typo(e.message), { type: 'warning' });
      else if (e.status !== 401) App.toastError(e);
    } finally {
      App.setLoading(btn, false);
      loadAdmin();
    }
  }

  async function cancelRound(n, btn) {
    const s = stageOf(n);
    const k = s ? s.sealed : 0;
    const { ok } = await App.confirm({
      title: typo(k ? `Annuler ${k > 1 ? `les ${k} caisses non ouvertes` : 'la caisse non ouverte'} de l’étape ${n} ?` : `Annuler les caisses non ouvertes de l’étape ${n} ?`),
      message: typo('Les caisses déjà ouvertes restent acquises, sans changer de sorte. Pour corriger une lanterne rouge ou un monument, annule, change-les dans la carte de l’étape, puis ajoute les caisses manquantes.'),
      confirmText: 'Annuler les caisses', cancelText: 'Garder', danger: true,
    });
    if (!ok) return;
    App.setLoading(btn, true);
    try {
      const res = await adminCall('/api/admin/crates/cancel', { method: 'POST', body: { stage_number: n } });
      if (res && res.public) adopt(res.public);
      const d = res && res.dropped ? res.dropped : 0;
      App.toast(typo(d ? `${d > 1 ? `${d} caisses retirées` : 'Une caisse retirée'} : corrige la carte de l’étape, puis ajoute les caisses manquantes.` : 'Aucune caisse à retirer.'), { type: 'info' });
    } catch (e) {
      if (e.status === 409) App.toast(typo(e.message), { type: 'warning' });
      else if (e.status !== 401) App.toastError(e);
    } finally {
      App.setLoading(btn, false);
      loadAdmin();
    }
  }

  /* ------------------------------------------------------------------ */
  /* Projecteur (touche P), bouton « voir ↑ » (téléphone), relevé rapide  */
  /* ------------------------------------------------------------------ */
  const isPresent = () => document.body.classList.contains('is-present');
  function setPresent(on) {
    document.body.classList.toggle('is-present', on);
    GAME_EVENTS.forEach((type) => { if (on) App.mutedEvents.add(type); else App.mutedEvents.delete(type); });
    try {
      const url = new URL(window.location.href);
      if (on) url.searchParams.set('presentation', '1');
      else url.searchParams.delete('presentation');
      window.history.replaceState(window.history.state, '', url.toString());
    } catch (e) { /* adresse inchangée */ }
  }
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ''))) return;
    const modal = document.getElementById('modal-root');
    if (modal && modal.children.length) return;
    if (e.key === 'p' || e.key === 'P') { e.preventDefault(); setPresent(!isPresent()); }
  });
  if (/[?&]presentation=1(?:&|$)/.test(window.location.search || '')) setPresent(true);

  let stageVisible = true;
  function updateJump() {
    if (!els.jump) return;
    els.jump.hidden = !(playing && !stageVisible);
    if (playing) setHtml(els.jump, playing.trial ? '🧪 Une caisse d’essai s’ouvre : voir ↑' : '📦 Une caisse s’ouvre : voir ↑');
  }
  if (typeof window.IntersectionObserver === 'function') {
    new window.IntersectionObserver((entries) => {
      entries.forEach((en) => { stageVisible = en.isIntersecting; });
      updateJump();
    }, { threshold: 0.25 }).observe(stage.section);
  }
  if (els.jump) els.jump.addEventListener('click', () => { scrollToStage(); stage.section.focus({ preventScroll: true }); });

  // Tournée en cours, ou essais récents : on relève les nouveautés toutes les 2 s (5 s sinon, 20 s
  // onglet caché)
  setInterval(() => {
    if (!document.hidden && ((state && state.round) || Date.now() < fastUntil)) App.pollNow();
  }, 2000);

  /* ------------------------------------------------------------------ */
  /* Événements et démarrage                                              */
  /* ------------------------------------------------------------------ */
  App.connectEvents({
    crate_opened: (d) => {
      const c = d && d.crate;
      if (c && Number(c.number) > lastNumber && !isPending(c.id)) {
        bump(c);
        enqueue({ crate: c, hand: d.hand || handFor(c.team && c.team.team_id) });
      }
      refresh();
    },
    // Caisse d'essai : jouée comme une ouverture, sans rien relire (rien n'a changé côté serveur). Reçue
    // trop tard (onglet en arrière-plan, reconnexion), elle est finie partout : on ne la joue pas.
    crate_trial: (d) => {
      const c = d && d.crate;
      if (!c || !c.trial || !c.id || !Array.isArray(c.reel) || trialsSeen.has(c.id)) return;
      noteTrial(c);
      if (trialTiming(c).stale) return;
      enqueue({ crate: c, trial: true });
    },
    crates_ready: refresh,
    crate_updated: refresh,
    crates_cancelled: refresh,
    challenge_reset: () => { resetLive(); renderAll(); refresh(); },
    teams_changed: refresh,
    challenge_finished: refresh,
    hello: refresh,
  });

  if (state && 'enabled' in state) adopt(state);
  else refresh();
  App.ready(async () => {
    orgSkeleton();
    const stored = App.getAdminPassword();
    if (stored) {
      try { if (await App.verifyAdmin(stored)) unlock(true); } catch (e) { /* hors ligne : panneau fermé */ }
    }
  });
})();
