/* La caisse Fret Express : la scène (caisse, tapis, portique, révélation), partagée par la page
   /caisse (ouvertures en direct, rediffusions, caisses d'essai de l'organisateur) et la démo de la
   section malus (accueil, /regles).
   Expose `window.CaisseStage` :
   - fonctions pures, testables sous node : easeOutCubic, easeInOutQuad, phaseAt, trackX, stripX,
     tileUnder, demoCrate, cardOdds, formatPct, ruleNote, handLine, trialCaption (et les textes TRIAL),
     trialTiming et queueHoldEnd (la file de la page /caisse), holdMs (maintien selon la rareté),
     oddsMiniHtml, kindShort, crateSvg (l'habillage de chaque sorte de caisse : SKINS) ;
   - sound : son synthétisé (WebAudio, aucun fichier), coupé par défaut ;
   - mount(host, { mode, catalogue }) → scène { play(crate, opts), showIdle(info), setActions(html,
     handlers), setNext(text), setOrganizer(on), busy(), onBusyChange, destroy() } ;
   - mountAll(root, { catalogue }) : une démo dans chaque [data-caisse-demo] .cx-demo-stage (idempotent).
   Le tapis vient du serveur (`crate.reel`, figé en base) : la scène ne fait que le montrer, et la
   position ne dépend que du temps écoulé depuis play(). Aucun accès au DOM au chargement. */
(function (W) {
  'use strict';

  const TIMING = { intro_ms: 2400, roll_ms: 7000, settle_ms: 800, hold_ms: 4000, epic_hold_ms: 5000, legendary_hold_ms: 6000 };
  const REEL = { length: 64, win_index: 56, start_index: 5, stop_max: 0.38 };
  // Sous-phases de l'intro (fin en ms pour une intro de 2400 ms ; proportionnelles sinon)
  const INTRO = [['arrive', 400], ['shake1', 1200], ['shake2', 1800], ['shake3', 2150], ['burst', 2400]];
  const SETTLE_STOP = 300 / 800; // part du recentrage passée à l'arrêt, puis le recentrage (450 ms sur 800)
  const SETTLE_MOVE = 450 / 800;
  const AFTER_REVEAL_MS = 1500;
  const QUICK_MS = 600; // mouvement réduit : la caisse fermée, puis directement la révélation
  const LEGENDARY = 'légendaire';
  const EPIC = 'épique';
  // Raretés, de la plus courante à la plus rare (l'ordre du catalogue quand il en donne un)
  const RARITIES = ['commune', 'rare', EPIC, LEGENDARY];
  // Repère visuel de rareté, en plus de la couleur (lisible sans distinguer les couleurs)
  const RARITY_MARK = { [EPIC]: '◆', [LEGENDARY]: '★' };
  /* L'habillage de chaque sorte de caisse (crate.kind) : la caisse dessinée, sa lueur, ses particules,
     la teinte de la scène et le badge de la barre. Une sorte inconnue prend celui de la caisse de voyage. */
  const SKINS = {
    voyage: { name: 'Fret Express', motes: 0 },
    revanche: { name: 'Laque et lanterne', motes: 14 },
    monument: { name: 'Marbre et laurier', motes: 16 },
  };
  const SAC = 'sac_a_dos_leste'; // retiré des caisses quand le quota est désactivé
  const SOUND_KEY = 'pekin_caisse_son';
  const MODE_LABEL = { demo: 'Démo', live: 'En direct', replay: 'Rediffusion', trial: 'Essai' };
  /* Caisse d'essai (mode 'trial', page /caisse) : tirée par le serveur et jouée sur tous les écrans,
     jamais gardée. Impossible à confondre avec une vraie caisse : « ESSAI » sur la caisse, bandeau,
     verdict, aucun nom de duo, aucun numéro. */
  const TRIAL = {
    label: 'ESSAI',
    band: 'Caisse d’essai · ne compte pas',
    kicker: 'Essai de l’organisateur',
    sub: 'Tirée par le serveur, avec les chances de base de la sorte',
    verdict: 'Essai · rien n’est gagné',
    verdictSub: 'Personne ne garde cette fiche : mains, journal et compteurs ne bougent pas.',
    live: 'Caisse d’essai : ouverture en cours.',
    soon: 'Départ sur tous les écrans dans un instant…',
  };

  const esc = (v) => (v === null || v === undefined ? '' : String(v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'));
  const slug = (s) => String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'x';
  const num = (v, d) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? d : Number(v));
  const plural = (n, one, many) => `${n} ${Math.abs(n) >= 2 ? (many || `${one}s`) : one}`;

  /* ------------------------------------------------------------------ */
  /* Fonctions pures                                                     */
  /* ------------------------------------------------------------------ */
  const easeOutCubic = (t) => 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);
  const easeInOutQuad = (t) => {
    const x = Math.min(1, Math.max(0, t));
    return x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2;
  };

  function timingOf(t) {
    const out = Object.assign({}, TIMING);
    if (t && typeof t === 'object') {
      Object.keys(TIMING).forEach((k) => { const v = num(t[k], null); if (v !== null && v >= 0) out[k] = v; });
    }
    return out;
  }

  /* Phase d'une ouverture `elapsedMs` après play() : intro (et sa sous-phase), roll, settle, reveal ;
     `t` = avancement dans la phase (0..1). */
  function phaseAt(elapsedMs, timing) {
    const T = timingOf(timing);
    const e = Math.max(0, num(elapsedMs, 0));
    if (e < T.intro_ms) {
      const scale = T.intro_ms / 2400;
      for (let i = 0; i < INTRO.length; i += 1) {
        if (e < INTRO[i][1] * scale) return { phase: 'intro', sub: INTRO[i][0], t: e / T.intro_ms };
      }
    }
    const rollAt = T.intro_ms;
    if (e < rollAt + T.roll_ms) return { phase: 'roll', sub: null, t: (e - rollAt) / T.roll_ms };
    const settleAt = rollAt + T.roll_ms;
    if (e < settleAt + T.settle_ms) return { phase: 'settle', sub: null, t: (e - settleAt) / T.settle_ms };
    return { phase: 'reveal', sub: null, t: 1 };
  }

  /* Décalage du tapis qui place sous le portique (centre de la fenêtre) la tuile `index`, décalée de
     `offset` largeur de tuile autour de son centre. geo = { pitch, tileW, winW }. */
  function trackX(index, offset, geo) {
    return geo.winW / 2 - (index * geo.pitch + geo.tileW / 2 + offset * geo.tileW);
  }

  /* Position du tapis à `elapsedMs` : départ (intro), décélération jusqu'à l'arrêt décalé (roll),
     300 ms d'arrêt puis recentrage sur la gagnante (settle), centré ensuite. */
  function stripX(crate, elapsedMs, geo, timing) {
    const T = timingOf(timing);
    const c = crate || {};
    const start = num(c.start_index, REEL.start_index);
    const win = num(c.win_index, REEL.win_index);
    const stop = Math.max(-0.5, Math.min(0.5, num(c.stop_offset, 0)));
    const x0 = trackX(start, 0, geo);
    const x1 = trackX(win, stop, geo);
    const x2 = trackX(win, 0, geo);
    const ph = phaseAt(elapsedMs, T);
    if (ph.phase === 'intro') return x0;
    if (ph.phase === 'roll') return x0 + (x1 - x0) * easeOutCubic(ph.t);
    if (ph.phase === 'settle') {
      const since = num(elapsedMs, 0) - T.intro_ms - T.roll_ms;
      const pause = T.settle_ms * SETTLE_STOP;
      if (since < pause) return x1;
      const k = Math.min(1, (since - pause) / Math.max(1, T.settle_ms * SETTLE_MOVE));
      return x1 + (x2 - x1) * easeInOutQuad(k);
    }
    return x2;
  }

  /* Tuile sous le portique pour une position du tapis (un tic chaque fois qu'elle change). */
  function tileUnder(x, geo) {
    const gap = geo.gap !== undefined ? geo.gap : geo.pitch - geo.tileW;
    return Math.floor((geo.winW / 2 - x + gap / 2) / geo.pitch);
  }

  /* La règle des légendaires qui joue pour une caisse (chances effectives) : la mention affichée sous
     ses chances, ou null. `rule` : null | une_par_duo | plafond | garantie. Fermée, la part des
     légendaires passe aux épiques. */
  function ruleNote(rule, legendaryMax) {
    if (rule === 'garantie') return { note: '★ Dernière caisse de la course et aucune légendaire sortie : une légendaire est garantie !', gold: true };
    if (rule === 'plafond') return { note: `★ Les ${num(legendaryMax, 3)} légendaires de la course sont sorties : leur part passe aux épiques`, gold: false };
    if (rule === 'une_par_duo') return { note: '★ Ce duo a déjà tiré une légendaire : leur part passe aux épiques', gold: false };
    return null;
  }

  /* La main du duo après une ouverture : « Main : 1 fiche sur 2. », et quand elle déborde, combien
     jouer ou défausser, et quand (la règle : au plus tard 1 h avant le départ). */
  function handLine(count, limit) {
    const n = Math.max(0, Math.round(num(count, 0)));
    const max = Math.max(0, Math.round(num(limit, 2)));
    if (n > max) return `Main : ${n} fiches sur ${max}, dont ${n - max} à jouer ou défausser au plus tard 1 h avant le départ.`;
    return `Main : ${plural(n, 'fiche')} sur ${max}.`;
  }

  /* La légende d'une caisse d'essai pendant son ouverture : jamais de duo ni de numéro, la sorte en titre. */
  function trialCaption(crate) {
    const c = crate || {};
    return { kicker: TRIAL.kicker, title: `${c.kind_emoji || '📦'} ${c.kind_name || 'Caisse'}`, sub: TRIAL.sub };
  }

  /* Horaire d'une caisse d'essai, horloge du serveur (ms) : `start` (départ commun `starts_at`, à
     défaut `opened_at`), `end` (fin du maintien `ends_at`, à défaut tapis + maintien), `late` (retard
     de cette page sur le départ, `serverNow` − start) et `stale` : son tapis est déjà arrêté partout,
     la page ne la joue pas (pas d'essai fantôme après une reconnexion ou un onglet en veille). */
  function trialTiming(crate, serverNow, timing) {
    const T = timingOf(timing);
    const c = crate || {};
    const reel = T.intro_ms + T.roll_ms + T.settle_ms;
    let start = Date.parse(c.starts_at || '');
    if (isNaN(start)) start = Date.parse(c.opened_at || '');
    let end = Date.parse(c.ends_at || '');
    if (isNaN(end) && !isNaN(start)) end = start + reel + holdMs(c.rarity, T);
    const late = isNaN(start) ? 0 : num(serverNow, 0) - start;
    return { start, end, late, stale: late > reel };
  }

  /* Maintien de la révélation selon la rareté : légendaire, épique, sinon le maintien de base. */
  function holdMs(rarity, timing) {
    const T = timingOf(timing);
    if (rarity === LEGENDARY) return T.legendary_hold_ms;
    if (rarity === EPIC) return T.epic_hold_ms;
    return T.hold_ms;
  }

  /* File de la page /caisse : quand animer l'ouverture suivante (ms, horloge locale). o = { holdUntil
     (fin du maintien de la révélation montrée, 0 : aucune), revealedAt, late (retard de la page sur
     l'ouverture suivante, ms), trial (l'ouverture suivante est un essai), catchupMs, minHoldMs }.
     Le maintien entier ; raccourci (`minHoldMs` de révélation au moins) seulement pour une VRAIE
     caisse en retard de plus de `catchupMs` : une caisse d'essai attend toujours la fin du maintien,
     elle n'écourte jamais une révélation. */
  function queueHoldEnd(o) {
    const until = num(o && o.holdUntil, 0);
    if (!until) return 0;
    if (o.trial || !(num(o.late, 0) > num(o.catchupMs, 3000))) return until;
    return Math.min(until, num(o.revealedAt, 0) + num(o.minHoldMs, 1500));
  }

  /* fr-FR, 2 décimales au plus : 8.75 → « 8,75 », 8 → « 8 », 10.5 → « 10,5 ». */
  function formatPct(n) {
    const r = Math.round(num(n, 0) * 100) / 100;
    return r.toFixed(2).replace(/\.?0+$/, '').replace('.', ',').replace(/^-0$/, '0');
  }

  function oddsOf(kind) {
    const list = kind && Array.isArray(kind.odds) ? kind.odds : [];
    const pairs = list.filter((o) => o && typeof o.rarity === 'string')
      .map((o) => {
        const pair = { rarity: o.rarity, pct: Math.max(0, Math.min(100, num(o.pct, 0))) };
        if (typeof o.label === 'string' && o.label) pair.label = o.label;
        return pair;
      });
    return pairs.length ? pairs : [
      { rarity: 'commune', pct: 60 }, { rarity: 'rare', pct: 24 }, { rarity: EPIC, pct: 10 }, { rarity: LEGENDARY, pct: 6 },
    ];
  }

  function poolOf(cards, rarity, gamesPerDay) {
    return (Array.isArray(cards) ? cards : [])
      .filter((c) => c && c.key && c.rarity === rarity && !(gamesPerDay <= 0 && c.key === SAC))
      .map((c) => c.key);
  }

  /* Chance de chaque fiche dans une caisse : la part de sa rareté, partagée à égalité. */
  function cardOdds(cards, kind, opts) {
    const gpd = num(opts && opts.gamesPerDay, 10);
    const odds = oddsOf(kind);
    return (Array.isArray(cards) ? cards : []).filter((c) => c && c.key).map((card) => {
      const o = odds.find((x) => x.rarity === card.rarity);
      const pool = poolOf(cards, card.rarity, gpd);
      const pct = o && pool.indexOf(card.key) >= 0 ? o.pct / pool.length : 0;
      return { card, pct };
    });
  }

  function secureRandom() {
    try {
      const c = W.crypto;
      if (c && typeof c.getRandomValues === 'function') {
        const a = new Uint32Array(1);
        c.getRandomValues(a);
        return a[0] / 4294967296;
      }
    } catch (e) { /* page non sécurisée : repli ci-dessous */ }
    return Math.random();
  }

  /* Tirage de démonstration, 100 % dans le navigateur (jamais envoyé au serveur), avec le même
     algorithme que le serveur : rareté (0..99 cumulé), fiche uniforme dans la rareté, tapis sans deux
     fiches identiques côte à côte, gagnante à `win_index`, arrêt décalé de ± stop_max. */
  function demoCrate(cards, kind, opts) {
    opts = opts || {};
    const rng = typeof opts.rng === 'function' ? opts.rng : secureRandom;
    const cfg = Object.assign({}, REEL, opts.reel || {});
    const gpd = num(opts.gamesPerDay, 10);
    const odds = oddsOf(kind);
    const randrange = (n) => Math.min(n - 1, Math.floor(rng() * n));
    const pool = (r) => poolOf(cards, r, gpd);
    const drawRarity = () => {
      const total = odds.reduce((s, o) => s + o.pct, 0) || 100;
      const roll = randrange(total);
      let acc = 0;
      for (let i = 0; i < odds.length; i += 1) {
        acc += odds[i].pct;
        if (roll < acc) return odds[i].rarity;
      }
      return odds.filter((o) => o.pct > 0).slice(-1)[0].rarity;
    };
    const drawCard = () => {
      let rarity = drawRarity();
      let list = pool(rarity);
      if (!list.length) {
        // Rareté sans fiche au catalogue : la rareté juste en dessous qui en a (épique → rare → commune)
        const below = RARITIES.slice(0, Math.max(0, RARITIES.indexOf(rarity))).reverse();
        below.concat(['rare', 'commune']).some((fb) => { list = pool(fb); rarity = fb; return list.length > 0; });
      }
      return [rarity, list.length ? list[randrange(list.length)] : null];
    };
    let rarity;
    let key;
    const forced = opts.force ? pool(opts.force) : [];
    if (forced.length) { rarity = opts.force; key = forced[randrange(forced.length)]; } else [rarity, key] = drawCard();
    const all = (Array.isArray(cards) ? cards : []).filter((c) => c && c.key).map((c) => c.key);
    const reel = [];
    for (let i = 0; i < cfg.length; i += 1) {
      if (i === cfg.win_index) { reel.push(key); continue; }
      const forbidden = new Set(reel.length ? [reel[reel.length - 1]] : []);
      if (i === cfg.win_index - 1) forbidden.add(key);
      let pick = null;
      for (let k = 0; k < 20 && pick === null; k += 1) {
        const candidate = drawCard()[1];
        if (candidate !== null && !forbidden.has(candidate)) pick = candidate;
      }
      if (pick === null) {
        const options = all.filter((k) => !forbidden.has(k));
        pick = options.length ? options[randrange(options.length)] : key;
      }
      reel.push(pick);
    }
    const stop = Math.round((rng() * 2 - 1) * cfg.stop_max * 1000) / 1000;
    return {
      id: null, demo: true, number: null, kind: (kind && kind.key) || 'voyage',
      kind_name: (kind && kind.name) || 'Caisse de voyage', kind_emoji: (kind && kind.emoji) || '📦',
      rarity, card_key: key, rule: null, odds,
      reel, win_index: cfg.win_index, start_index: cfg.start_index, stop_offset: stop,
    };
  }

  /* ------------------------------------------------------------------ */
  /* Le son (WebAudio, synthétisé) : coupé par défaut, préférence locale  */
  /* ------------------------------------------------------------------ */
  function readPref() {
    try { return W.localStorage && W.localStorage.getItem(SOUND_KEY) === '1'; } catch (e) { return false; }
  }
  function writePref(on) {
    try { if (W.localStorage) W.localStorage.setItem(SOUND_KEY, on ? '1' : '0'); } catch (e) { /* stockage bloqué */ }
  }

  const sound = {
    enabled: false,
    ctx: null,
    master: null,
    lastTick: 0,
    watchers: new Set(),
    loaded: false,
    load() {
      if (this.loaded) return;
      this.loaded = true;
      this.enabled = readPref();
    },
    notify() { this.watchers.forEach((fn) => { try { fn(); } catch (e) { /* bouton retiré */ } }); },
    running() { return !!(this.ctx && this.ctx.state === 'running'); },
    set(on) {
      this.load();
      this.enabled = !!on;
      writePref(this.enabled);
      if (this.enabled) this.unlock();
      this.notify();
    },
    /* À appeler dans un geste (clic, touche) : crée ou relance le contexte audio. */
    unlock() {
      this.load();
      if (!this.enabled) return;
      try {
        if (!this.ctx) {
          const AC = W.AudioContext || W.webkitAudioContext;
          if (!AC) return;
          this.ctx = new AC();
          this.master = this.ctx.createGain();
          this.master.gain.value = 0.35;
          this.master.connect(this.ctx.destination);
          this.ctx.onstatechange = () => this.notify();
        }
        if (this.ctx.state !== 'running') this.ctx.resume().then(() => this.notify(), () => {});
        // iOS : un tampon silencieux d'un échantillon débloque la sortie audio
        const buf = this.ctx.createBuffer(1, 1, 22050);
        const src = this.ctx.createBufferSource();
        src.buffer = buf;
        src.connect(this.ctx.destination);
        src.start(0);
      } catch (e) { /* audio indisponible : la scène reste muette */ }
      this.notify();
    },
    ok() { return this.enabled && this.running() && !(W.document && W.document.hidden); },
    env(gain, at, peak, attack, decay) {
      gain.gain.setValueAtTime(0, at);
      gain.gain.linearRampToValueAtTime(peak, at + attack);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + attack + decay);
    },
    tone(freq, at, dur, type, peak) {
      const ctx = this.ctx;
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = type || 'sine';
      osc.frequency.setValueAtTime(freq, at);
      this.env(g, at, peak || 0.5, 0.01, dur);
      osc.connect(g);
      g.connect(this.master);
      osc.start(at);
      osc.stop(at + dur + 0.05);
    },
    /* Tic d'une tuile sous le portique ; `t` = avancement du défilement (plus aigu au début). */
    tick(t) {
      if (!this.ok()) return;
      const now = (W.performance && W.performance.now()) || Date.now();
      if (now - this.lastTick < 38) return;
      this.lastTick = now;
      try {
        const ctx = this.ctx;
        const at = ctx.currentTime;
        const osc = ctx.createOscillator();
        const band = ctx.createBiquadFilter();
        const g = ctx.createGain();
        osc.type = 'square';
        osc.frequency.value = 1300 + 700 * Math.min(1, 3 * Math.pow(1 - Math.min(1, Math.max(0, t)), 2)) + (Math.random() * 80 - 40);
        band.type = 'bandpass';
        band.frequency.value = 2200;
        band.Q.value = 2;
        this.env(g, at, 0.08, 0.002, 0.03);
        osc.connect(band);
        band.connect(g);
        g.connect(this.master);
        osc.start(at);
        osc.stop(at + 0.05);
      } catch (e) { /* tant pis */ }
    },
    /* L'éclatement de la caisse : bruit blanc filtré, balayé de 400 à 4000 Hz. */
    whoosh() {
      if (!this.ok()) return;
      try {
        const ctx = this.ctx;
        const at = ctx.currentTime;
        const len = Math.floor(ctx.sampleRate * 0.35);
        const buf = ctx.createBuffer(1, len, ctx.sampleRate);
        const data = buf.getChannelData(0);
        for (let i = 0; i < len; i += 1) data[i] = Math.random() * 2 - 1;
        const src = ctx.createBufferSource();
        const band = ctx.createBiquadFilter();
        const g = ctx.createGain();
        src.buffer = buf;
        band.type = 'bandpass';
        band.Q.value = 1.2;
        band.frequency.setValueAtTime(400, at);
        band.frequency.exponentialRampToValueAtTime(4000, at + 0.35);
        this.env(g, at, 0.5, 0.02, 0.33);
        src.connect(band);
        band.connect(g);
        g.connect(this.master);
        src.start(at);
        src.stop(at + 0.36);
      } catch (e) { /* tant pis */ }
    },
    reveal(rarity) {
      if (!this.ok()) return;
      try {
        const at = this.ctx.currentTime + 0.02;
        if (rarity === LEGENDARY) {
          [523, 659, 784, 1047].forEach((f, i) => this.tone(f, at + i * 0.11, 0.6, 'triangle', 0.45));
          this.tone(110, at, 0.4, 'sine', 0.6);
        } else if (rarity === EPIC) {
          [587, 880, 1319].forEach((f, i) => this.tone(f, at + i * 0.1, 0.45, 'triangle', 0.42));
          this.tone(147, at, 0.3, 'sine', 0.45);
        } else if (rarity === 'rare') {
          this.tone(784, at, 0.3, 'triangle', 0.45);
          this.tone(1175, at + 0.12, 0.35, 'triangle', 0.45);
        } else {
          this.tone(660, at, 0.35, 'sine', 0.45);
        }
      } catch (e) { /* tant pis */ }
    },
  };

  let gestureHooked = false;
  function hookGestures(doc) {
    if (gestureHooked || !doc) return;
    gestureHooked = true;
    // Son activé mais contexte suspendu (page rechargée) : le premier geste le relance
    const wake = (e) => {
      if (!sound.enabled || sound.running()) return;
      if (e && e.target && e.target.closest && e.target.closest('.cx-sound')) return; // le bouton s'en charge
      sound.unlock();
    };
    doc.addEventListener('pointerdown', wake, true);
    doc.addEventListener('keydown', wake, true);
  }

  /* ------------------------------------------------------------------ */
  /* La caisse (SVG en ligne, sans image) : un habillage par sorte       */
  /* ------------------------------------------------------------------ */
  /* Chaque caisse garde la même charpente (viewBox 260 × 232, ombre, `.cx-body-g` avec les fuites de
     lumière `.cx-leak` et l'étiquette `.cx-label-no`, puis le couvercle `.cx-lid` qui s'envole) : les
     animations de caisse-stage.js et caisse.css valent pour toutes. `.cx-ribbon` prend la couleur du
     duo (sangle, gland de la lanterne, fanion du fronton). */
  const SHADOW = '<ellipse class="cx-shadow" cx="130" cy="222" rx="114" ry="9" fill="rgba(0,0,0,0.45)"/>';
  const GOLD = '<stop offset="0" stop-color="#fbe7a6"/><stop offset="0.45" stop-color="#e5b64d"/><stop offset="1" stop-color="#9a6b1f"/>';
  const svgOpen = (skin) => `<svg class="cx-skin-${skin}" data-skin="${skin}" viewBox="0 0 260 232" role="presentation" focusable="false" aria-hidden="true">`;
  const mirrorX = (inner) => `<g transform="translate(260 0) scale(-1 1)">${inner}</g>`;

  /* Le tampon « ESSAI » en travers de la caisse d'essai : sarcelle (le violet est aux épiques). */
  function trialStampSvg() {
    return `<g class="cx-trial-stamp" transform="translate(130 146) rotate(-12)"><rect x="-86" y="-25" width="172" height="50" rx="6" fill="rgba(4,32,34,0.88)" stroke="#5eead4" stroke-width="4"/>
          <rect x="-78" y="-17" width="156" height="34" rx="3" fill="none" stroke="#5eead4" stroke-width="1.5" stroke-dasharray="6 4"/>
          <text y="11" text-anchor="middle" font-size="30" font-weight="900" textLength="116" lengthAdjust="spacingAndGlyphs" fill="#99f6e4">${esc(TRIAL.label)}</text></g>`;
  }

  /* 📦 Caisse de voyage : la caisse de fret en bois, sangle aux couleurs du duo, tampon FRAGILE. */
  function voyageSvg(id, label, stamp) {
    const plank = (y, h, g) => `<rect x="22" y="${y}" width="216" height="${h}" rx="3" fill="url(#cx-wood${g}-${id})" stroke="#3a2410" stroke-width="2"/>
      <path d="M30 ${y + h * 0.35} q60 -4 120 0 t80 2 M34 ${y + h * 0.7} q70 3 140 -1 t56 1" stroke="rgba(58,36,16,0.35)" stroke-width="1.4" fill="none"/>`;
    const nails = [76, 140, 204].map((y) => `<circle cx="25" cy="${y}" r="2.2" fill="#3a2410"/><circle cx="235" cy="${y}" r="2.2" fill="#3a2410"/>`).join('');
    const stampColor = 'rgba(200,40,40,0.85)';
    return `${svgOpen('voyage')}
      <defs>
        <linearGradient id="cx-wood1-${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#b98149"/><stop offset="1" stop-color="#94612f"/></linearGradient>
        <linearGradient id="cx-wood2-${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#a86f3a"/><stop offset="1" stop-color="#875629"/></linearGradient>
        <linearGradient id="cx-post-${id}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#7a4b22"/><stop offset="1" stop-color="#5f3917"/></linearGradient>
      </defs>
      ${SHADOW}
      <g class="cx-body-g">
        <rect x="20" y="62" width="220" height="156" rx="4" fill="#2a1a0b"/>
        <rect class="cx-leak" x="24" y="108" width="212" height="5" fill="#ffe6a0"/>
        <rect class="cx-leak" x="24" y="160" width="212" height="5" fill="#ffe6a0"/>
        ${plank(64, 44, 1)}${plank(113, 47, 2)}${plank(165, 51, 1)}
        <path d="M34 210 L226 72" stroke="#6e4520" stroke-width="15" stroke-linecap="round"/>
        <path d="M34 210 L226 72" stroke="#8a5a2b" stroke-width="10" stroke-linecap="round"/>
        <rect x="14" y="60" width="22" height="160" rx="3" fill="url(#cx-post-${id})" stroke="#3a2410" stroke-width="2"/>
        <rect x="224" y="60" width="22" height="160" rx="3" fill="url(#cx-post-${id})" stroke="#3a2410" stroke-width="2"/>
        ${nails}
        <rect class="cx-ribbon" x="112" y="62" width="34" height="156"/>
        <rect class="cx-ribbon-shade" x="139" y="62" width="7" height="156"/>
        <text x="74" y="146" text-anchor="middle" font-size="15" font-weight="900" textLength="44" lengthAdjust="spacingAndGlyphs" fill="rgba(35,20,6,0.62)">FRET</text>
        <text x="185" y="146" text-anchor="middle" font-size="15" font-weight="900" textLength="60" lengthAdjust="spacingAndGlyphs" fill="rgba(35,20,6,0.62)">EXPRESS</text>
        <g transform="translate(185 194) rotate(-7)"><rect x="-35" y="-12" width="70" height="22" rx="3" fill="none" stroke="${stampColor}" stroke-width="2.5"/>
          <text y="4.5" text-anchor="middle" font-size="11.5" font-weight="900" textLength="58" lengthAdjust="spacingAndGlyphs" fill="${stampColor}">FRAGILE</text></g>
        <g transform="translate(70 92) rotate(-4)"><rect x="-34" y="-14" width="68" height="28" rx="2" fill="#f3ead6" stroke="#c9b48a"/>
          <text y="-1" text-anchor="middle" font-size="8.5" font-weight="800" textLength="58" lengthAdjust="spacingAndGlyphs" fill="#5a4630">PÉKIN EXPRESS</text>
          <text y="10" text-anchor="middle" font-size="9" font-weight="700" fill="#5a4630" class="cx-label-no">${esc(label)}</text></g>
        <g transform="translate(66 190)" fill="none" stroke="rgba(35,20,6,0.5)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M-8 6 V-6 M-13 -1 L-8 -7 L-3 -1 M8 6 V-6 M3 -1 L8 -7 L13 -1"/></g>
        ${stamp}
        <path d="M14 60 h18 v8 h-10 v10 h-8z M246 60 h-18 v8 h10 v10 h8z M14 220 h18 v-8 h-10 v-10 h-8z M246 220 h-18 v-8 h10 v-10 h8z" fill="#d4a94a" stroke="#6b4e14" stroke-width="1.2"/>
      </g>
      <g class="cx-lid">
        <rect x="10" y="30" width="240" height="34" rx="4" fill="url(#cx-wood1-${id})" stroke="#3a2410" stroke-width="2"/>
        <rect class="cx-ribbon" x="112" y="30" width="34" height="34"/>
        <rect class="cx-ribbon-shade" x="139" y="30" width="7" height="34"/>
        <path class="cx-ribbon" d="M129 30 c-26 -26 -46 -8 -30 4 c8 6 20 2 30 -4 c10 6 22 10 30 4 c16 -12 -4 -30 -30 -4z"/>
        <circle cx="129" cy="30" r="6" class="cx-ribbon"/>
        <circle cx="26" cy="47" r="2.6" fill="#4a3014"/><circle cx="234" cy="47" r="2.6" fill="#4a3014"/>
        <circle cx="70" cy="47" r="2.2" fill="#4a3014"/><circle cx="190" cy="47" r="2.2" fill="#4a3014"/>
      </g>
    </svg>`;
  }

  /* 🏮 Caisse de la revanche : coffre laqué rouge cerclé d'or, une lanterne de papier en façade (son
     gland aux couleurs du duo), plaque « REVANCHE ». */
  function revancheSvg(id, label, stamp) {
    const gold = `url(#cx-gold-${id})`;
    const corner = `<path d="M18 78 h32 c-4 5 -10 7 -16 7 c-6 0 -8 3 -8 8 c0 7 -3 12 -8 15z" fill="${gold}" stroke="#6b4512" stroke-width="1"/>`;
    const corners = `${corner}${mirrorX(corner)}<g transform="translate(0 282) scale(1 -1)">${corner}${mirrorX(corner)}</g>`;
    const handle = `<rect x="10" y="124" width="10" height="18" rx="2" fill="${gold}" stroke="#6b4512"/><circle cx="9" cy="148" r="9" fill="none" stroke="${gold}" stroke-width="3.6"/>`;
    const swirl = (x, y) => `<path d="M${x - 16} ${y + 3} q5 -10 13 -5 q4 -9 13 -3 q7 -5 10 3" fill="none" stroke="${gold}" stroke-width="1.8" stroke-linecap="round" opacity="0.85"/>`;
    return `${svgOpen('revanche')}
      <defs>
        <linearGradient id="cx-lacq-${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#cf3326"/><stop offset="0.55" stop-color="#9c1712"/><stop offset="1" stop-color="#5a0a08"/></linearGradient>
        <linearGradient id="cx-gold-${id}" x1="0" y1="0" x2="0" y2="1">${GOLD}</linearGradient>
        <radialGradient id="cx-paper-${id}" cx="0.45" cy="0.42" r="0.62"><stop offset="0" stop-color="#ffd08a"/><stop offset="0.45" stop-color="#f0562f"/><stop offset="1" stop-color="#a3180f"/></radialGradient>
        <radialGradient id="cx-glow-${id}"><stop offset="0" stop-color="rgba(255,170,80,0.75)"/><stop offset="1" stop-color="rgba(255,120,40,0)"/></radialGradient>
      </defs>
      ${SHADOW}
      <g class="cx-body-g">
        <rect x="18" y="70" width="224" height="142" rx="7" fill="url(#cx-lacq-${id})" stroke="#3a0605" stroke-width="2"/>
        <path d="M24 80 H236 V94 Q130 103 24 94 Z" fill="rgba(255,255,255,0.09)"/>
        <rect x="18" y="70" width="224" height="8" fill="${gold}" stroke="#6b4512" stroke-width="1"/>
        <rect x="18" y="204" width="224" height="8" fill="${gold}" stroke="#6b4512" stroke-width="1"/>
        <rect class="cx-leak" x="20" y="72" width="220" height="5" fill="#ffc27a"/>
        ${corners}
        ${handle}${mirrorX(handle)}
        ${swirl(66, 102)}${swirl(194, 102)}${swirl(66, 182)}${swirl(194, 182)}
        <g transform="translate(66 140)"><rect x="-33" y="-17" width="66" height="34" rx="3" fill="#1c0806" stroke="${gold}" stroke-width="2"/>
          <text y="-2" text-anchor="middle" font-size="8.5" font-weight="800" textLength="54" lengthAdjust="spacingAndGlyphs" fill="#f3d27a">PÉKIN EXPRESS</text>
          <text y="10" text-anchor="middle" font-size="9" font-weight="700" fill="#f6e2a8" class="cx-label-no">${esc(label)}</text></g>
        <g transform="translate(194 140)"><rect x="-33" y="-13" width="66" height="26" rx="3" fill="#1c0806" stroke="${gold}" stroke-width="2"/>
          <text y="4.5" text-anchor="middle" font-size="12" font-weight="900" textLength="54" lengthAdjust="spacingAndGlyphs" fill="#f3d27a">REVANCHE</text></g>
        <g class="cx-lantern">
          <ellipse class="cx-lantern-glow" cx="130" cy="134" rx="46" ry="42" fill="url(#cx-glow-${id})"/>
          <rect x="129" y="78" width="2" height="24" fill="#2a0a06"/>
          <rect x="116" y="100" width="28" height="8" rx="2.5" fill="${gold}" stroke="#6b4512"/>
          <ellipse cx="130" cy="134" rx="26" ry="28" fill="url(#cx-paper-${id})" stroke="#7a1410" stroke-width="1.6"/>
          <path d="M130 107 V161 M118 109 Q106 134 118 159 M142 109 Q154 134 142 159" stroke="rgba(122,20,16,0.55)" stroke-width="1.4" fill="none"/>
          <path d="M105 124 Q130 129 155 124 M105 144 Q130 149 155 144" stroke="rgba(255,226,160,0.6)" stroke-width="1.3" fill="none"/>
          <rect x="118" y="159" width="24" height="7" rx="2.5" fill="${gold}" stroke="#6b4512"/>
          <rect class="cx-ribbon" x="128.8" y="166" width="2.4" height="9"/>
          <circle class="cx-ribbon" cx="130" cy="177" r="3.6"/>
          <path class="cx-ribbon" d="M126 180 H134 L138 199 H122 Z"/>
          <path d="M127 183 L125 199 M130 183 V199 M133 183 L135 199" stroke="rgba(0,0,0,0.28)" stroke-width="1"/>
        </g>
        ${stamp}
      </g>
      <g class="cx-lid">
        <path d="M12 74 V52 Q12 30 36 28 H224 Q248 30 248 52 V74 Z" fill="url(#cx-lacq-${id})" stroke="#3a0605" stroke-width="2"/>
        <path d="M30 41 Q130 31 230 41 V47 Q130 38 30 47 Z" fill="rgba(255,255,255,0.14)"/>
        <path d="M22 50 Q23 37 38 35 H222 Q237 37 238 50" stroke="${gold}" stroke-width="2.6" fill="none"/>
        <rect x="12" y="64" width="236" height="10" fill="${gold}" stroke="#6b4512" stroke-width="1"/>
        <path d="M12 64 V52 Q12 30 36 28 H50 V38 H34 Q24 40 24 52 V64 Z" fill="${gold}" stroke="#6b4512" stroke-width="1"/>
        ${mirrorX(`<path d="M12 64 V52 Q12 30 36 28 H50 V38 H34 Q24 40 24 52 V64 Z" fill="${gold}" stroke="#6b4512" stroke-width="1"/>`)}
        <path d="M117 62 H143 V80 Q130 90 117 80 Z" fill="${gold}" stroke="#6b4512" stroke-width="1.2"/>
        <circle cx="130" cy="75" r="3.2" fill="#5a0a08"/>
      </g>
    </svg>`;
  }

  /* 🏛️ Caisse du monument : bloc de marbre veiné entre deux colonnes dorées, fronton qui sert de
     couvercle (fanion du duo au sommet), frise gravée « MONUMENT » et sceau au laurier. */
  function monumentSvg(id, label, stamp) {
    const gold = `url(#cx-goldh-${id})`;
    const goldV = `url(#cx-goldv-${id})`;
    const marble = `url(#cx-marble-${id})`;
    const column = `<rect x="20" y="84" width="26" height="9" rx="1.5" fill="${goldV}" stroke="#7a5a1c"/>
        <rect x="24" y="93" width="18" height="95" fill="${gold}" stroke="#7a5a1c"/>
        <path d="M28.5 95 V186 M33 95 V186 M37.5 95 V186" stroke="rgba(90,60,15,0.45)" stroke-width="1.2"/>
        <rect x="20" y="188" width="26" height="8" rx="1.5" fill="${goldV}" stroke="#7a5a1c"/>`;
    // Le laurier du sceau : une branche à gauche, la même en miroir
    const leaves = [];
    for (let i = 0; i < 7; i += 1) {
      const a = (100 + i * 25) * Math.PI / 180;
      const x = 130 + 21 * Math.cos(a);
      const y = 150 + 21 * Math.sin(a);
      leaves.push(`<ellipse cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" rx="4.6" ry="1.9" transform="rotate(${((a * 180) / Math.PI + 60).toFixed(0)} ${x.toFixed(1)} ${y.toFixed(1)})"/>`);
    }
    const branch = `<g fill="#fff1c2" stroke="rgba(110,80,20,0.5)" stroke-width="0.5">${leaves.join('')}</g>`;
    const petals = [0, 45, 90, 135].map((r) => `<ellipse cx="187" cy="150" rx="11" ry="3.4" transform="rotate(${r} 187 150)"/>`).join('');
    const acroterion = '<path d="M17 68 Q19 56 24 52 Q29 56 31 68 Z"/>';
    return `${svgOpen('monument')}
      <defs>
        <linearGradient id="cx-marble-${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f4f0e6"/><stop offset="0.6" stop-color="#e2dccd"/><stop offset="1" stop-color="#c8bfa9"/></linearGradient>
        <linearGradient id="cx-goldh-${id}" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8a6420"/><stop offset="0.35" stop-color="#f6d98a"/><stop offset="0.7" stop-color="#c9952f"/><stop offset="1" stop-color="#8a6420"/></linearGradient>
        <linearGradient id="cx-goldv-${id}" x1="0" y1="0" x2="0" y2="1">${GOLD}</linearGradient>
      </defs>
      ${SHADOW}
      <g class="cx-body-g">
        <rect x="8" y="205" width="244" height="11" rx="2" fill="#bdb39c" stroke="#7d7461" stroke-width="1.2"/>
        <rect x="14" y="195" width="232" height="11" rx="1.5" fill="#d3cab5" stroke="#7d7461" stroke-width="1.2"/>
        <rect x="22" y="84" width="216" height="112" fill="${marble}" stroke="#8c8471" stroke-width="2"/>
        <path d="M58 86 q22 20 8 42 t24 54 M176 88 q-10 26 12 40 t2 64 M98 120 q30 6 40 28" stroke="rgba(110,100,85,0.28)" stroke-width="1.3" fill="none"/>
        <rect class="cx-leak" x="24" y="84" width="212" height="5" fill="#fff3c4"/>
        <rect x="48" y="94" width="164" height="20" rx="2" fill="rgba(150,125,80,0.12)" stroke="rgba(130,105,60,0.45)"/>
        <text x="130" y="109.5" text-anchor="middle" font-size="13.5" font-weight="900" textLength="118" lengthAdjust="spacingAndGlyphs" fill="rgba(255,255,255,0.7)">MONUMENT</text>
        <text x="130" y="108.5" text-anchor="middle" font-size="13.5" font-weight="900" textLength="118" lengthAdjust="spacingAndGlyphs" fill="#8a6a2a">MONUMENT</text>
        ${column}${mirrorX(column)}
        <g class="cx-seal">
          <circle cx="130" cy="150" r="31" fill="${goldV}" stroke="#7a5a1c" stroke-width="1.5"/>
          <circle cx="130" cy="150" r="26" fill="#a87a22" stroke="rgba(255,241,194,0.55)" stroke-width="1"/>
          ${branch}${mirrorX(branch)}
          <g fill="#fff1c2"><path d="M119 147 L130 138.5 L141 147 Z"/><rect x="121" y="148.5" width="3" height="9.5"/><rect x="128.5" y="148.5" width="3" height="9.5"/><rect x="136" y="148.5" width="3" height="9.5"/><rect x="118.5" y="158.5" width="23" height="3"/></g>
        </g>
        <g transform="translate(73 150)"><rect x="-25" y="-16" width="50" height="32" rx="2" fill="#ece5d5" stroke="#9c8a62" stroke-width="1.4"/>
          <text y="-2" text-anchor="middle" font-size="7.5" font-weight="800" textLength="42" lengthAdjust="spacingAndGlyphs" fill="#6b5a36">PÉKIN EXPRESS</text>
          <text y="10" text-anchor="middle" font-size="8.5" font-weight="700" fill="#5a4a2a" class="cx-label-no">${esc(label)}</text></g>
        <g fill="none" stroke="rgba(130,105,60,0.5)" stroke-width="1.2"><circle cx="187" cy="150" r="16"/>${petals}<circle cx="187" cy="150" r="3.5" fill="rgba(201,149,47,0.6)"/></g>
        ${stamp}
      </g>
      <g class="cx-lid">
        <path d="M130 27 V5" stroke="#8a6420" stroke-width="2" stroke-linecap="round"/>
        <path class="cx-ribbon" d="M131 6 L153 11.5 L131 17 Z"/>
        <path d="M20 68 L130 25 L240 68 Z" fill="${marble}" stroke="#8c8471" stroke-width="2" stroke-linejoin="round"/>
        <path d="M42 63.5 L130 33 L218 63.5 Z" fill="rgba(150,125,80,0.10)" stroke="${goldV}" stroke-width="1.8" stroke-linejoin="round"/>
        <circle cx="130" cy="51" r="6.5" fill="${goldV}" stroke="#7a5a1c"/>
        <path d="M110 57 q9 -9 15 -4 M150 57 q-9 -9 -15 -4" stroke="#c9952f" stroke-width="2" fill="none" stroke-linecap="round"/>
        <g fill="${goldV}" stroke="#7a5a1c" stroke-width="0.8">${acroterion}${mirrorX(acroterion)}</g>
        <rect x="14" y="67" width="232" height="17" rx="1.5" fill="${marble}" stroke="#8c8471" stroke-width="2"/>
        <path d="M18 79.5 H242" stroke="${goldV}" stroke-width="5" stroke-dasharray="6 3"/>
      </g>
    </svg>`;
  }

  const SKIN_SVG = { voyage: voyageSvg, revanche: revancheSvg, monument: monumentSvg };
  /* La caisse d'une sorte (`kind` du serveur : voyage, revanche, monument ; inconnue → voyage), son
     étiquette (« N° 007 », « DÉMO », « ESSAI ») et, pour une caisse d'essai, le tampon « ESSAI ». */
  function crateSvg(id, kind, label, trial) {
    const draw = SKIN_SVG[kind] || SKIN_SVG.voyage;
    return draw(id, label, trial ? trialStampSvg() : '');
  }
  const skinOf = (kind) => (SKINS[kind] ? kind : 'voyage');

  /* ------------------------------------------------------------------ */
  /* Catalogue                                                           */
  /* ------------------------------------------------------------------ */
  function catalogueParts(catalogue) {
    const m = (catalogue && catalogue.malus) || {};
    const cards = (Array.isArray(m.cards) ? m.cards : []).filter((c) => c && typeof c === 'object' && c.key);
    const byKey = {};
    cards.forEach((c) => { byKey[c.key] = c; });
    const crates = m.crates && typeof m.crates === 'object' ? m.crates : {};
    const kinds = (Array.isArray(crates.kinds) ? crates.kinds : []).filter((k) => k && k.key && Array.isArray(k.odds));
    const labels = m.labels && typeof m.labels === 'object' ? m.labels : {};
    return {
      cards, byKey, kinds, labels,
      timing: timingOf(crates.timing),
      reel: Object.assign({}, REEL, crates.reel || {}),
      handLimit: num(crates.hand_limit, 2),
      legendaryMax: num(crates.legendary_max, 3),
    };
  }

  function rarityLabel(card, labels, rarity) {
    return (card && card.rarity_label) || ((labels.rarity || {})[rarity]) || (rarity ? rarity.charAt(0).toUpperCase() + rarity.slice(1) : '');
  }

  function unknownCard(key) {
    return { key: key || '?', name: 'Fiche inconnue', emoji: '❔', rarity: 'commune', rarity_label: 'Commune' };
  }

  /* Les chances sous la légende : « Commune 60 % · Rare 24 % · ◆ Épique 10 % · ★ Légendaire 6 % »
     (libellés du catalogue ; ◆ et ★ disent la rareté sans la couleur). */
  function oddsMiniHtml(odds) {
    return oddsOf({ odds }).filter((o) => o.pct > 0).map((o) => {
      const r = slug(o.rarity);
      const name = o.label || o.rarity.charAt(0).toUpperCase() + o.rarity.slice(1);
      const label = RARITY_MARK[o.rarity] ? `${RARITY_MARK[o.rarity]} ${name}` : name;
      return `<li class="is-${r}">${esc(label)} ${esc(formatPct(o.pct))} %</li>`;
    }).join('');
  }

  /* Nom court d'une sorte pour le choix de la démo : « Caisse de la revanche » → « Revanche ». */
  function kindShort(name) {
    const s = String(name || '').replace(/^\s*caisse\s+(?:de\s+la\s+|du\s+|des\s+|de\s+l[’']\s*|de\s+|d[’']\s*)/i, '').trim();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : 'Caisse';
  }

  /* Les particules d'un habillage (braises, poussière dorée) : décor, positions par --i. */
  function motesHtml(count) {
    let out = '';
    for (let i = 0; i < count; i += 1) out += `<span class="cx-mote" style="--i:${i}"></span>`;
    return out;
  }

  /* ------------------------------------------------------------------ */
  /* La scène                                                            */
  /* ------------------------------------------------------------------ */
  let counter = 0;
  const mounted = new Set();

  function reducedMotion() {
    if (W.App && typeof W.App.reducedMotion === 'boolean') return W.App.reducedMotion;
    return !!(W.matchMedia && W.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  function mount(host, options) {
    options = options || {};
    const doc = W.document;
    sound.load();
    hookGestures(doc);
    const parts = catalogueParts(options.catalogue);
    const T = parts.timing;
    const baseMode = MODE_LABEL[options.mode] ? options.mode : 'live';
    counter += 1;
    const n = counter;
    host.innerHTML = `<section class="cx-stage" data-mode="${baseMode}" data-state="idle" data-kind="voyage" tabindex="-1" aria-labelledby="cx-cap-${n}">
      <div class="cx-bar">
        <span class="chip cx-mode is-${baseMode}">${MODE_LABEL[baseMode]}</span>
        <span class="chip cx-kind-chip" hidden></span>
        <div class="cx-pick" hidden></div>
        <span class="chip cx-next" hidden></span>
        <button type="button" class="btn btn-ghost btn-sm cx-sound" aria-pressed="false"><span class="cx-sound-icon" aria-hidden="true">🔇</span><span class="cx-sound-label">Son coupé</span></button>
      </div>
      <p class="cx-band" hidden><span class="cx-band-text"><span aria-hidden="true">🧪 </span>${esc(TRIAL.band)}</span></p>
      <div class="cx-body">
        <div class="cx-caption">
          <span class="cx-cap-kicker"></span>
          <strong class="cx-cap-title" id="cx-cap-${n}"></strong>
          <span class="cx-cap-sub"></span>
          <ul class="cx-odds-mini" hidden></ul>
          <span class="cx-cap-note" hidden></span>
          <span class="cx-cap-status" aria-hidden="true"></span>
        </div>
        <div class="cx-floor">
          <div class="cx-skin" aria-hidden="true"><span class="cx-aura"></span><span class="cx-motes"></span></div>
          <div class="cx-crate" aria-hidden="true"></div>
          <div class="cx-window" aria-hidden="true"><div class="cx-track"></div><span class="cx-marker"></span><span class="cx-flash"></span></div>
        </div>
        <div class="cx-reveal" hidden></div>
      </div>
      <div class="cx-actions"></div>
      <p class="sr-only cx-live" aria-live="polite"></p>
    </section>`;
    const q = (sel) => host.querySelector(sel);
    const el = {
      section: q('.cx-stage'), mode: q('.cx-mode'), next: q('.cx-next'), sound: q('.cx-sound'), band: q('.cx-band'),
      kindChip: q('.cx-kind-chip'), pick: q('.cx-pick'), motes: q('.cx-motes'),
      soundIcon: q('.cx-sound-icon'), soundLabel: q('.cx-sound-label'),
      kicker: q('.cx-cap-kicker'), title: q('.cx-cap-title'), sub: q('.cx-cap-sub'), odds: q('.cx-odds-mini'),
      note: q('.cx-cap-note'), status: q('.cx-cap-status'), crate: q('.cx-crate'), win: q('.cx-window'),
      track: q('.cx-track'), marker: q('.cx-marker'), reveal: q('.cx-reveal'), actions: q('.cx-actions'), live: q('.cx-live'),
    };

    let current = null; // ouverture en cours (jeton)
    let shown = null; // dernière ouverture montrée (crate) : tapis et révélation
    let geo = null;
    let x = null;
    let busyUntil = 0;
    let busyTimer = null;
    let handlers = {};
    let actionsHtml = null;
    const api = { host, section: el.section, actions: el.actions, pick: el.pick, onBusyChange: null, destroyed: false };
    let skinKind = null;
    let picking = false; // la démo choisit sa sorte : le choix remplace le badge

    /* --- son : le bouton ---------------------------------------------- */
    function renderSound() {
      const on = sound.enabled;
      const ready = sound.running();
      el.sound.setAttribute('aria-pressed', on ? 'true' : 'false');
      el.soundIcon.textContent = on ? '🔊' : '🔇';
      el.soundLabel.textContent = on ? (ready ? 'Son activé' : 'Touchez pour le son') : 'Son coupé';
      const aria = on && ready ? 'Couper le son' : 'Activer le son';
      el.sound.setAttribute('aria-label', aria);
      el.sound.title = aria;
    }
    el.sound.addEventListener('click', () => {
      if (sound.enabled && !sound.running()) sound.unlock();
      else sound.set(!sound.enabled);
      renderSound();
    });
    sound.watchers.add(renderSound);
    renderSound();

    /* --- actions -------------------------------------------------------- */
    el.actions.addEventListener('click', (e) => {
      const b = e.target.closest && e.target.closest('[data-cx-action]');
      if (!b || b.disabled || !el.actions.contains(b)) return;
      const fn = handlers[b.dataset.cxAction];
      if (fn) fn(b, e);
    });
    el.reveal.addEventListener('click', (e) => {
      const b = e.target.closest && e.target.closest('.cx-full');
      if (!b || !shown) return;
      openCard(shown.card_key);
    });

    function openCard(key) {
      const card = parts.byKey[key];
      if (!card || !W.App || !W.App.openModal) return;
      const S = W.RaceSections;
      const html = S && S.card ? S.card(card, parts.labels) : `<p>${esc(card.effect || '')}</p>`;
      const modal = W.App.openModal({
        title: card.name, html: `<div class="cx-card-modal-body">${html}</div>`, className: 'cx-card-modal',
        actions: [{ label: 'Fermer', className: 'btn-primary', onClick: ({ close }) => close() }],
      });
      if (S && S.typography && modal) S.typography(modal.el); // la modale est hors de la page
    }

    /* --- géométrie du tapis -------------------------------------------- */
    function measure() {
      const tiles = el.track.children;
      if (tiles.length < 2) return null;
      const pitch = tiles[1].offsetLeft - tiles[0].offsetLeft;
      const tileW = tiles[0].offsetWidth;
      const winW = el.win.clientWidth;
      if (!(pitch > 0 && tileW > 0 && winW > 0)) return null;
      return { pitch, tileW, winW, gap: pitch - tileW };
    }
    function ensureGeo() {
      if (!geo) geo = measure();
      return geo;
    }
    function setX(v) {
      if (!Number.isFinite(v)) return;
      x = v;
      el.track.style.transform = `translate3d(${v.toFixed(2)}px,0,0)`;
    }
    let ro = null;
    if (typeof W.ResizeObserver === 'function') {
      ro = new W.ResizeObserver(() => {
        const fresh = measure();
        if (!fresh) return;
        const same = geo && fresh.pitch === geo.pitch && fresh.tileW === geo.tileW && fresh.winW === geo.winW;
        geo = fresh;
        if (same) return;
        if (current && current.crate && !current.revealed) {
          if (!current.quick) setX(stripX(current.crate, now() - current.t0, geo, T));
          else setX(trackX(num(current.crate.win_index, parts.reel.win_index), 0, geo));
        } else if (shown) setX(trackX(num(shown.win_index, parts.reel.win_index), 0, geo));
      });
      ro.observe(el.win);
    }

    const now = () => ((W.performance && W.performance.now) ? W.performance.now() : Date.now());

    /* L'habillage de la sorte : la caisse, sa lueur et ses particules, la teinte de la scène
       (data-kind) et le badge de la barre (`show` : une caisse précise est annoncée). */
    function setKind(kind, label, trial, show, crate) {
      const k = skinOf(kind);
      el.section.dataset.kind = k;
      el.crate.innerHTML = crateSvg(n, k, label, trial);
      if (k !== skinKind) {
        skinKind = k;
        el.motes.innerHTML = motesHtml(SKINS[k].motes);
      }
      const info = parts.kinds.find((x) => x.key === kind) || {};
      const emoji = (crate && crate.kind_emoji) || info.emoji || '📦';
      const name = (crate && crate.kind_name) || info.name || '';
      el.kindChip.textContent = name ? `${emoji} ${name}` : '';
      el.kindChip.className = `chip cx-kind-chip is-${k}`;
      el.kindChip.hidden = picking || !show || !name;
    }
    function setTeamColor(color) {
      if (color && /^#[0-9a-f]{3,8}$/i.test(color)) el.section.style.setProperty('--team-color', color);
      else el.section.style.removeProperty('--team-color');
    }
    function setCaption(c) {
      el.kicker.textContent = c.kicker || '';
      el.title.innerHTML = c.team ? `<span class="swatch" aria-hidden="true"></span>${esc(c.team)}` : esc(c.title || '');
      el.sub.textContent = c.sub || '';
      const odds = c.odds ? oddsMiniHtml(c.odds) : '';
      el.odds.innerHTML = odds;
      el.odds.hidden = !odds;
      el.note.textContent = c.note || '';
      el.note.hidden = !c.note;
      el.note.classList.toggle('is-gold', !!c.noteGold);
    }
    function setMode(mode) {
      const m = MODE_LABEL[mode] ? mode : baseMode;
      el.section.dataset.mode = m;
      el.mode.className = `chip cx-mode is-${m}`;
      el.mode.textContent = MODE_LABEL[m];
      el.band.hidden = m !== 'trial'; // le bandeau « Caisse d'essai · ne compte pas »
    }
    function clearReveal() {
      el.reveal.hidden = true;
      el.reveal.innerHTML = '';
      el.reveal.classList.remove('is-quick');
      Array.from(el.track.querySelectorAll('.is-winner')).forEach((t) => t.classList.remove('is-winner'));
    }
    function setBusy(until) {
      busyUntil = until;
      clearTimeout(busyTimer);
      if (until > now()) {
        busyTimer = setTimeout(() => {
          quiet(api.busy());
          if (api.onBusyChange) api.onBusyChange(false);
        }, until - now() + 5);
      }
      quiet(api.busy());
      if (api.onBusyChange) api.onBusyChange(api.busy());
    }
    api.busy = () => !!(current && !current.revealed) || now() < busyUntil;
    /* Pas de toast de partie par-dessus le tapis ou la révélation : retenus le temps de l'animation */
    function quiet(on) {
      if (W.App && typeof W.App.holdGameToasts === 'function') W.App.holdGameToasts(`cx-stage-${n}`, !!on && !api.destroyed);
    }

    function buildTrack(crate) {
      const reel = Array.isArray(crate.reel) && crate.reel.length ? crate.reel : [crate.card_key];
      el.track.innerHTML = reel.map((key, i) => {
        const card = parts.byKey[key] || unknownCard(key);
        const r = slug(card.rarity);
        return `<div class="cx-tile is-${r}" data-index="${i}" data-key="${esc(card.key)}" data-rarity="${r}"><span class="cx-tile-emoji" aria-hidden="true">${esc(card.emoji)}</span><span class="cx-tile-name">${esc(card.name)}</span><span class="cx-tile-rarity">${esc(rarityLabel(card, parts.labels, card.rarity))}</span></div>`;
      }).join('');
      geo = measure();
    }
    function winnerTile(crate) {
      return el.track.querySelector(`[data-index="${num(crate.win_index, parts.reel.win_index)}"]`);
    }

    /* --- l'attente ------------------------------------------------------- */
    /* info = { kicker, title | team {name, color}, sub, kind, label, odds, note, noteGold } */
    function showIdle(info) {
      info = info || {};
      stop(true);
      shown = null;
      clearReveal();
      setMode(info.mode || baseMode);
      el.section.dataset.state = 'idle';
      delete el.section.dataset.intro;
      delete el.section.dataset.rarity;
      el.section.classList.remove('is-legendary-glow');
      setTeamColor(info.team && info.team.color);
      setKind(info.kind || 'voyage', info.label || (baseMode === 'demo' ? 'DÉMO' : 'N° ???'), el.section.dataset.mode === 'trial', !!info.kind);
      setCaption({
        kicker: info.kicker, title: info.title, team: info.team && info.team.name, sub: info.sub,
        odds: info.odds, note: info.note, noteGold: info.noteGold,
      });
      el.status.textContent = '';
    }

    /* --- l'ouverture ------------------------------------------------------ */
    function stop(interrupted) {
      if (!current) return;
      const c = current;
      current = null;
      if (c.raf) W.cancelAnimationFrame(c.raf);
      clearTimeout(c.timer);
      clearTimeout(c.backup);
      el.track.style.willChange = '';
      if (!c.revealed && c.resolve) c.resolve({ interrupted: !!interrupted, crate: c.crate });
      quiet(api.busy());
    }

    function applyPhase(c, ph) {
      const s = el.section;
      if (ph.phase === 'intro') {
        s.dataset.state = 'intro';
        s.dataset.intro = ph.sub;
        el.status.textContent = ph.sub === 'burst' ? 'Ouverture !' : 'Ouverture…';
        if (ph.sub === 'burst' && !c.burst) { c.burst = true; sound.whoosh(); }
        return;
      }
      delete s.dataset.intro;
      if (ph.phase === 'roll') {
        s.dataset.state = 'roll';
        el.status.textContent = 'Le tapis roule…';
        el.track.style.willChange = 'transform';
      } else if (ph.phase === 'settle') {
        s.dataset.state = 'settle';
        el.status.textContent = '';
        el.track.style.willChange = '';
        const w = winnerTile(c.crate);
        if (w) w.classList.add('is-winner');
      }
    }

    function nudge(c, ph) {
      const t = now();
      if (t - (c.lastNudge || 0) < 38) return;
      c.lastNudge = t;
      sound.tick(ph.phase === 'roll' ? ph.t : 1);
      if (typeof el.marker.animate === 'function') {
        el.marker.animate([{ transform: 'translateY(0)' }, { transform: 'translateY(3px)' }, { transform: 'translateY(0)' }], { duration: 90 });
      }
    }

    function frame(c) {
      if (current !== c || c.revealed) return;
      const e = now() - c.t0;
      const ph = phaseAt(e, T);
      if (ph.phase !== c.phase || ph.sub !== c.sub) {
        c.phase = ph.phase;
        c.sub = ph.sub;
        applyPhase(c, ph);
      }
      if (ph.phase === 'reveal') { reveal(c); return; }
      if (ph.phase !== 'intro' || ph.sub === 'burst') {
        const g = ensureGeo();
        if (g) {
          const pos = stripX(c.crate, e, g, T);
          setX(pos);
          if (ph.phase === 'roll' || ph.phase === 'settle') {
            const idx = tileUnder(pos, g);
            if (c.idx !== undefined && idx !== c.idx) nudge(c, ph);
            c.idx = idx;
          }
        }
      }
      c.raf = W.requestAnimationFrame(() => frame(c));
    }

    function teamName(crate, o) {
      return (o.team && o.team.name) || (crate.team && crate.team.name) || '';
    }

    function revealHtml(c) {
      const crate = c.crate;
      const o = c.opts;
      const card = parts.byKey[crate.card_key] || unknownCard(crate.card_key);
      const r = slug(crate.rarity || card.rarity);
      const rarity = crate.rarity || card.rarity;
      const legendary = rarity === LEGENDARY;
      const label = rarityLabel(card, parts.labels, rarity);
      const mark = RARITY_MARK[rarity];
      const stamp = mark ? `${mark} ${label} ${mark}` : label;
      const team = teamName(crate, o);
      let verdict;
      let sub = '';
      if (c.mode === 'demo') {
        verdict = 'Démo · rien n’est gagné';
        sub = 'C’était pour voir : les vraies caisses s’ouvrent à l’arrivée des étapes.';
      } else if (c.mode === 'trial') {
        verdict = TRIAL.verdict;
        sub = TRIAL.verdictSub;
      } else {
        verdict = `${c.mode === 'replay' ? 'Rediffusion · ' : ''}Pour <strong>${esc(team)}</strong>`;
        const hand = o.hand;
        if (c.mode === 'live' && hand && Number.isFinite(Number(hand.count))) {
          sub = handLine(Number(hand.count), num(hand.limit, parts.handLimit));
        } else if (c.mode === 'replay' && crate.number) {
          sub = `Caisse n° ${String(crate.number).padStart(3, '0')}${crate.city ? `, à l’arrivée de ${crate.city}` : ''}.`;
        }
      }
      const verdictHtml = c.mode === 'demo' || c.mode === 'trial' ? esc(verdict) : verdict;
      const burst = legendary ? '<span class="cx-rays" aria-hidden="true"></span>'
        : rarity === EPIC ? '<span class="cx-pulse" aria-hidden="true"></span>' : '';
      return `${burst}
        <div class="cx-verdict-col">
          <span class="cx-stamp is-${r}">${esc(stamp)}</span>
          <p class="cx-verdict">${verdictHtml}</p>
          ${crate.rule === 'garantie' && c.mode !== 'trial' ? '<p class="cx-guarantee">★ Garantie : aucune légendaire n’était encore sortie.</p>' : ''}
          ${sub ? `<p class="cx-verdict-sub">${esc(sub)}</p>` : ''}
        </div>
        <div class="cx-prize is-${r}">
          <div class="cx-prize-head"><span class="cx-prize-emoji" aria-hidden="true">${esc(card.emoji)}</span>
            <span class="cx-prize-id"><strong class="cx-prize-name">${esc(card.name)}</strong>${card.tagline ? `<span class="cx-prize-tagline">${esc(card.tagline)}</span>` : ''}</span></div>
          ${card.effect ? `<p class="cx-prize-effect">${esc(card.effect)}</p>` : ''}
          <button type="button" class="btn btn-sm cx-full">Lire la fiche</button>
        </div>`;
    }

    /* Éclats autour du gain : légendaire, 24 éclats d'or et loin ; épique, 14 éclats violets, plus près. */
    function sparks(prize, rarity) {
      // Repère des éclats : la révélation, ou (téléphone, révélation dans le flux) son parent positionné
      const ref = W.getComputedStyle(el.reveal).position === 'static' ? (el.reveal.offsetParent || el.reveal) : el.reveal;
      const box = ref.getBoundingClientRect();
      const p = prize.getBoundingClientRect();
      const cx = p.left + p.width / 2 - box.left;
      const cy = p.top + p.height / 2 - box.top;
      const rays = el.reveal.querySelector('.cx-rays, .cx-pulse');
      if (rays) { rays.style.left = `${cx}px`; rays.style.top = `${cy}px`; }
      if (reducedMotion()) return;
      const epic = rarity === EPIC;
      const count = epic ? 14 : 24;
      const frag = W.document.createDocumentFragment();
      for (let i = 0; i < count; i += 1) {
        const a = (i / count) * Math.PI * 2 + (i % 2) * 0.13;
        const d = epic ? 90 + ((i * 37) % 71) : 140 + ((i * 37) % 121);
        const s = W.document.createElement('span');
        s.className = epic ? 'cx-spark is-epique' : 'cx-spark';
        s.setAttribute('aria-hidden', 'true');
        s.style.left = `${cx}px`;
        s.style.top = `${cy}px`;
        s.style.setProperty('--dx', `${(Math.cos(a) * d).toFixed(1)}px`);
        s.style.setProperty('--dy', `${(Math.sin(a) * d).toFixed(1)}px`);
        s.style.animationDelay = `${(i % 4) * 40}ms`;
        frag.appendChild(s);
      }
      el.reveal.appendChild(frag);
      setTimeout(() => Array.from(el.reveal.querySelectorAll('.cx-spark')).forEach((s) => s.remove()), 1700);
    }

    function inView(node) {
      const r = node.getBoundingClientRect();
      return r.bottom > 0 && r.top < (W.innerHeight || 0);
    }

    function reveal(c) {
      if (c.revealed) return;
      c.revealed = true;
      if (c.raf) W.cancelAnimationFrame(c.raf);
      clearTimeout(c.backup);
      const crate = c.crate;
      const s = el.section;
      s.dataset.state = 'reveal';
      delete s.dataset.intro;
      el.status.textContent = '';
      el.track.style.willChange = '';
      const g = ensureGeo();
      if (g) setX(trackX(num(crate.win_index, parts.reel.win_index), 0, g));
      const w = winnerTile(crate);
      if (w) w.classList.add('is-winner');
      const wasVisible = inView(s);
      el.reveal.innerHTML = revealHtml(c);
      el.reveal.classList.toggle('is-quick', !!c.quick);
      el.reveal.hidden = false;
      shown = crate;
      const prize = el.reveal.querySelector('.cx-prize');
      if (prize && (crate.rarity === LEGENDARY || crate.rarity === EPIC)) sparks(prize, crate.rarity);
      sound.reveal(crate.rarity);
      const card = parts.byKey[crate.card_key] || unknownCard(crate.card_key);
      const what = `${card.name}, fiche ${rarityLabel(card, parts.labels, crate.rarity).toLowerCase()}.`;
      const team = teamName(crate, c.opts);
      if (c.mode === 'demo') el.live.textContent = `Démo : ${what}`;
      else if (c.mode === 'trial') el.live.textContent = `Essai, rien n’est gagné : ${what}`;
      else el.live.textContent = `${c.mode === 'replay' ? 'Rediffusion : ' : ''}${team} obtient ${what}`;
      // Téléphone : la révélation passe sous le tapis ; on la montre si la scène était à l'écran
      const narrow = W.matchMedia && W.matchMedia('(max-width: 640px)').matches;
      if (narrow && wasVisible && prize && prize.scrollIntoView) {
        prize.scrollIntoView({ block: 'nearest', behavior: reducedMotion() ? 'auto' : 'smooth' });
      }
      current = null;
      setBusy(now() + AFTER_REVEAL_MS);
      if (c.resolve) c.resolve({ crate, interrupted: false });
    }

    /* Joue une ouverture : `crate` = vue complète (tapis compris) ; opts = { mode: 'live' | 'replay' |
       'demo' | 'trial', team, hand, caption: { kicker, title, sub }, elapsed }. Résolue à la révélation
       (ou à l'interruption par une autre ouverture : { interrupted: true }). En mode 'trial' (caisse
       d'essai) : ni duo, ni numéro, ni main ; « ESSAI » sur la caisse et le bandeau « ne compte pas ».
       `elapsed` (ms) : l'animation est déjà partie ailleurs depuis ce temps (départ commun d'un
       essai) ; la page entre dans l'intro ou le tapis au bon endroit et s'arrête en même temps. */
    function play(crate, opts) {
      opts = opts || {};
      stop(true);
      clearReveal();
      const mode = MODE_LABEL[opts.mode] ? opts.mode : baseMode;
      const skip = Math.max(0, Math.min(num(opts.elapsed, 0), T.intro_ms + T.roll_ms + T.settle_ms));
      const c = { crate: crate || {}, opts, mode, t0: now() - skip, revealed: false };
      current = c;
      shown = null;
      setMode(mode);
      const s = el.section;
      s.dataset.rarity = slug(c.crate.rarity || 'commune');
      const trial = mode === 'trial';
      const team = trial ? null : opts.team || c.crate.team || null;
      setTeamColor(mode === 'demo' || trial ? null : team && team.color);
      const label = mode === 'demo' ? 'DÉMO' : trial ? TRIAL.label : c.crate.number ? `N° ${String(c.crate.number).padStart(3, '0')}` : 'N° ???';
      setKind(c.crate.kind, label, trial, true, c.crate);
      const cap = Object.assign(trial ? trialCaption(c.crate) : {}, opts.caption || {});
      const where = c.crate.stage_number ? ` · étape ${c.crate.stage_number}${c.crate.city ? `, ${c.crate.city}` : ''}` : '';
      const rule = mode === 'demo' || trial ? null : ruleNote(c.crate.rule, parts.legendaryMax);
      setCaption({
        kicker: cap.kicker || 'Caisse pour',
        title: cap.title,
        team: cap.title ? null : (team && team.name) || 'un duo',
        sub: cap.sub || `${c.crate.kind_emoji || '📦'} ${c.crate.kind_name || 'Caisse'}${where}`,
        odds: c.crate.odds,
        note: rule && rule.note, noteGold: rule && rule.gold,
      });
      buildTrack(c.crate);
      if (mode === 'demo') el.live.textContent = 'Caisse de démo : ouverture en cours.';
      else if (trial) el.live.textContent = TRIAL.live;
      else el.live.textContent = `Caisse pour ${teamName(c.crate, opts) || 'un duo'} : ouverture en cours.`;
      const promise = new Promise((resolve) => { c.resolve = resolve; });
      quiet(true);
      if (api.onBusyChange) api.onBusyChange(true);
      const doc = W.document;
      if (reducedMotion() || (doc && doc.hidden)) {
        // Mouvement réduit ou onglet caché : la caisse fermée 600 ms, puis le tapis à sa place
        c.quick = true;
        s.dataset.state = 'intro';
        s.dataset.intro = 'arrive';
        el.status.textContent = 'Ouverture…';
        const g = ensureGeo();
        if (g) setX(trackX(num(c.crate.win_index, parts.reel.win_index), 0, g));
        c.timer = setTimeout(() => reveal(c), QUICK_MS);
        return promise;
      }
      const g = ensureGeo();
      if (g) setX(stripX(c.crate, skip, g, T));
      c.phase = null;
      c.raf = W.requestAnimationFrame(() => frame(c));
      // Onglet caché en cours de route : pas d'image, mais la révélation arrive quand même
      const total = T.intro_ms + T.roll_ms + T.settle_ms;
      c.backup = setTimeout(function backup() {
        if (current !== c || c.revealed) return;
        if (doc && doc.hidden) reveal(c);
        else c.backup = setTimeout(backup, 500);
      }, Math.max(0, total - skip) + 200);
      return promise;
    }

    api.play = play;
    api.showIdle = showIdle;
    api.openCard = openCard;
    api.setNext = (text) => {
      el.next.textContent = text || '';
      el.next.hidden = !text;
    };
    api.setActions = (html, map) => {
      handlers = map || {};
      if (html === actionsHtml) return;
      actionsHtml = html;
      el.actions.innerHTML = html || '';
    };
    api.setOrganizer = (on) => { el.section.classList.toggle('is-org', !!on); };
    /* Le choix de la sorte (démo) dans la barre, à la place du badge ; `onPick(key)` au clic. */
    api.setPicker = (html, onPick) => {
      picking = !!html;
      el.pick.innerHTML = html || '';
      el.pick.hidden = !html;
      el.kindChip.hidden = picking || el.kindChip.hidden;
      el.section.classList.toggle('has-pick', picking);
      el.pick.onclick = (e) => {
        const b = e.target.closest && e.target.closest('[data-cx-kind]');
        if (b && !b.disabled && onPick) onPick(b.dataset.cxKind, b);
      };
    };
    api.shown = () => shown;
    api.playing = () => (current && !current.revealed ? current.crate : null);
    api.destroy = () => {
      if (api.destroyed) return;
      api.destroyed = true;
      stop(true);
      clearTimeout(busyTimer);
      quiet(false);
      if (ro) ro.disconnect();
      sound.watchers.delete(renderSound);
      mounted.delete(api);
    };
    mounted.add(api);
    return api;
  }

  /* ------------------------------------------------------------------ */
  /* La démo (accueil, /regles) : rien n'est envoyé au serveur           */
  /* ------------------------------------------------------------------ */
  function mountDemo(host, catalogue) {
    const parts = catalogueParts(catalogue);
    const stage = mount(host, { mode: 'demo', catalogue });
    const kinds = parts.kinds;
    let kind = kinds.find((k) => k.key === 'voyage') || kinds[0] || null;
    const caption = (kicker) => ({ kicker, title: 'Une caisse pour essayer', sub: 'Elle ne compte pas : personne ne gagne la fiche.' });
    // Les aperçus suivent le catalogue : un bouton par rareté rare qui a des fiches (une ou plusieurs)
    const count = (r) => parts.cards.filter((c) => c.rarity === r).length;
    const nLegendary = count(LEGENDARY);
    const nEpic = count(EPIC);
    const legendLabel = nLegendary > 1 ? '★ Voir une légendaire' : '★ Voir la légendaire';
    const epicLabel = nEpic > 1 ? '◆ Voir une épique' : '◆ Voir l’épique';
    const preview = {
      [LEGENDARY]: nLegendary > 1 ? 'Aperçu d’une légendaire' : 'Aperçu de la légendaire',
      [EPIC]: nEpic > 1 ? 'Aperçu d’une épique' : 'Aperçu de l’épique',
    };
    const demoBox = host.closest ? host.closest('[data-caisse-demo]') : null;
    let opened = false;
    let rolling = false;

    function idle() {
      stage.showIdle(Object.assign(caption('Démonstration'), { kind: kind ? kind.key : 'voyage', label: 'DÉMO', odds: kind ? kind.odds : null }));
    }
    /* Le choix de la sorte : les trois habillages se voient sans rien envoyer au serveur. */
    function pickerHtml() {
      if (kinds.length < 2) return '';
      return kinds.map((k) => `<button type="button" class="cx-pick-btn is-${esc(skinOf(k.key))}" data-cx-kind="${esc(k.key)}" aria-pressed="${kind && k.key === kind.key ? 'true' : 'false'}" title="${esc(k.name)}"><span aria-hidden="true">${esc(k.emoji || '📦')}</span> ${esc(kindShort(k.name))}</button>`).join('');
    }
    function pick(key) {
      const next = kinds.find((k) => k.key === key);
      if (!next || rolling) return;
      kind = next;
      Array.from(stage.pick.querySelectorAll('[data-cx-kind]')).forEach((b) => b.setAttribute('aria-pressed', b.dataset.cxKind === key ? 'true' : 'false'));
      if (demoBox) Array.from(demoBox.querySelectorAll('.cx-kind[data-kind]')).forEach((li) => li.classList.toggle('is-picked', li.dataset.kind === key));
      idle();
      buttons();
    }
    if (kinds.length > 1) {
      stage.setPicker(`<span class="cx-pick-label">Caisse</span><span class="cx-pick-group" role="group" aria-label="Sorte de la caisse de démo">${pickerHtml()}</span>`, pick);
    }
    idle();
    if (demoBox && kind) Array.from(demoBox.querySelectorAll('.cx-kind[data-kind]')).forEach((li) => li.classList.toggle('is-picked', li.dataset.kind === kind.key));
    stage.setActions(`<button type="button" class="btn btn-primary" data-cx-action="open">📦 Ouvrir une caisse de démo</button>${nLegendary ? `<button type="button" class="btn btn-ghost cx-legend-btn" data-cx-action="legend">${legendLabel}</button>` : ''}${nEpic ? `<button type="button" class="btn btn-ghost cx-epic-btn" data-cx-action="epic">${epicLabel}</button>` : ''}`, {
      open: () => go(null),
      legend: () => go(LEGENDARY),
      epic: () => go(EPIC),
    });
    const openBtn = stage.actions.querySelector('[data-cx-action="open"]');
    const extraBtns = Array.from(stage.actions.querySelectorAll('[data-cx-action="legend"], [data-cx-action="epic"]'));
    function buttons() {
      const emoji = (kind && kind.emoji) || '📦';
      openBtn.disabled = rolling;
      openBtn.textContent = rolling ? 'Ça roule…' : `${emoji} ${opened ? 'Rouvrir' : 'Ouvrir'} une caisse de démo`;
      extraBtns.forEach((b) => { b.disabled = rolling; });
      Array.from(stage.pick.querySelectorAll('[data-cx-kind]')).forEach((b) => { b.disabled = rolling; });
    }
    async function go(force) {
      if (rolling || !parts.cards.length) return;
      const hadFocus = stage.actions.contains(W.document.activeElement);
      sound.unlock();
      rolling = true;
      buttons();
      const gpd = W.App && W.App.gamesPerDay !== undefined ? W.App.gamesPerDay : 10;
      const crate = demoCrate(parts.cards, kind, { force, gamesPerDay: gpd, reel: parts.reel });
      const res = await stage.play(crate, { mode: 'demo', caption: caption(preview[force] || 'Démonstration') });
      if (stage.destroyed) return;
      rolling = false;
      opened = opened || !res.interrupted;
      buttons();
      const active = W.document.activeElement;
      if (hadFocus && (!active || active === W.document.body)) openBtn.focus({ preventScroll: true });
    }
    buttons();
    return stage;
  }

  /* Monte une démo dans chaque emplacement ; un emplacement déjà monté est laissé tel quel, un
     emplacement remplacé (section réécrite) reçoit une nouvelle scène et l'ancienne est arrêtée. */
  function mountAll(root, opts) {
    opts = opts || {};
    mounted.forEach((stage) => { if (!stage.host.isConnected) stage.destroy(); });
    if (!root || !root.querySelectorAll) return [];
    const out = [];
    root.querySelectorAll('[data-caisse-demo] .cx-demo-stage').forEach((host) => {
      const known = host.__cx;
      if (known && !known.destroyed && host.contains(known.section)) { out.push(known); return; }
      host.__cx = mountDemo(host, opts.catalogue || {});
      out.push(host.__cx);
    });
    return out;
  }

  W.CaisseStage = {
    TIMING, REEL, TRIAL, MODE_LABEL, RARITIES, SKINS,
    easeOutCubic, easeInOutQuad, phaseAt, trackX, stripX, tileUnder, demoCrate, cardOdds, formatPct, slug, ruleNote, handLine,
    trialCaption, trialTiming, queueHoldEnd, holdMs, oddsMiniHtml, kindShort,
    timingOf, crateSvg, sound, mount, mountAll,
  };
})(typeof window !== 'undefined' ? window : globalThis);
