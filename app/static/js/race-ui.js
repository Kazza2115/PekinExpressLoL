/* Pékin Express LoL — rendu partagé de la course par étapes (format « race »).
   Expose `window.RaceUI` : carte de la route (SVG), liste des étapes, icônes des monuments, carte de
   l'étape (mission, monument, classement d'étape), classement général par points, barème, compte à
   rebours. Toutes les fonctions renvoient du HTML : chaque valeur venue de l'API est échappée. */
(function () {
  'use strict';
  const App = window.App;
  const esc = App.escapeHtml;
  const RaceUI = (window.RaceUI = window.RaceUI || {});

  const STARTED = ['live', 'provisional', 'final'];
  const DONE = ['provisional', 'final'];
  RaceUI.isStarted = (s) => !!s && STARTED.indexOf(s.status) >= 0;
  RaceUI.isDone = (s) => !!s && DONE.indexOf(s.status) >= 0;

  const num = (v) => (v === null || v === undefined || v === '' || isNaN(v) ? null : Number(v));
  const plural = (n, one, many) => `${n} ${Math.abs(n) >= 2 ? (many || `${one}s`) : one}`;
  const ms = (iso) => { const t = iso ? Date.parse(iso) : NaN; return isNaN(t) ? null : t; };

  /* ------------------------------------------------------------------ */
  /* Icônes                                                               */
  /* ------------------------------------------------------------------ */
  /* Monuments : dessins au trait (viewBox 64), un par quête ; repli : un repère générique. */
  const LANDMARKS = {
    jet: '<path d="M32 52C31.5 40 31.5 24 32 9"/><path d="M32 9c4 2 8 8 9 17"/><path d="M32 14c3 3 5 8 5.5 15"/><path d="M32 9c-3 2-5 6-6 11"/><path d="M6 55c4-3 8-3 12 0s8 3 12 0 8-3 12 0 8 3 12 0 4-2 4-2"/><path d="M26 52h12"/>',
    miracle: '<path d="M4 57c14-6 42-6 56 0"/><path d="M14 52V30h36v22"/><path d="M14 30l18-11 18 11"/><path d="M9 52V22h6v8M49 30v-8h6v30"/><path d="M9 22v-3h2v2h2v-2h2v3M49 22v-3h2v2h2v-2h2v3"/><path d="M32 19v-7M29.5 14.5h5"/><path d="M28 52v-7a4 4 0 0 1 8 0v7"/>',
    piliers: '<path d="M32 4v6"/><path d="M29 10h6l3 14h-12z"/><path d="M25 24h14l4 12H21z"/><path d="M21 36h22l7 19M21 36l-7 19"/><path d="M10 55h10M44 55h10"/><path d="M24 55c0-6 3.5-10 8-10s8 4 8 10"/>',
    spheres: '<path d="M32 12L48 21v18L32 48 16 39V21z"/><path d="M32 12v14M48 21l-16 9M16 21l16 9M32 30v18"/><path d="M24 50l-6 10M40 50l6 10M32 52v8"/>'
      + [[32, 10], [49, 20], [49, 40], [32, 49], [15, 40], [15, 20], [32, 30]].map(([x, y]) => `<circle class="rl-fill" cx="${x}" cy="${y}" r="4"/>`).join(''),
    chefs: '<path d="M6 56h52"/><path d="M10 56V28h44v28"/><path d="M14 28V16h8v12M42 28V16h8v12"/><path d="M14 16l4-7 4 7M42 16l4-7 4 7"/><path d="M24 28l8-10 8 10"/><path d="M17 56v-8a3 3 0 0 1 6 0v8M29 56v-8a3 3 0 0 1 6 0v8M41 56v-8a3 3 0 0 1 6 0v8"/><path d="M16 38h6M29 38h6M42 38h6"/>',
  };
  const LANDMARK_FALLBACK = '<path d="M32 58s-17-16-17-31a17 17 0 0 1 34 0c0 15-17 31-17 31z"/><circle class="rl-fill" cx="32" cy="27" r="7"/>';

  RaceUI.landmarkIcon = function (key, opts) {
    opts = opts || {};
    const size = opts.size || 64;
    const label = opts.title ? `role="img" aria-label="${esc(opts.title)}"` : 'aria-hidden="true"';
    return `<svg class="race-landmark ${esc(opts.className || '')}" width="${size}" height="${size}" viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="${opts.stroke || 2}" stroke-linecap="round" stroke-linejoin="round" ${label}>${LANDMARKS[key] || LANDMARK_FALLBACK}</svg>`;
  };

  /* Petites icônes (viewBox 24). */
  const ICONS = {
    mail: '<rect x="3" y="5.5" width="18" height="13" rx="2"/><path d="M3.5 7l8.5 6.5L20.5 7"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    trend: '<path d="M3 17l5-5 4 3 8-8"/><path d="M15 7h5v5"/>',
    flag: '<path d="M5 21V4"/><path d="M5 4h11l-2 4 2 4H5"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    route: '<circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="6" r="2.5"/><path d="M8.5 18H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h6.5"/>',
  };
  RaceUI.icon = function (name, opts) {
    opts = opts || {};
    const size = opts.size || 18;
    const label = opts.title ? `role="img" aria-label="${esc(opts.title)}"` : 'aria-hidden="true"';
    return `<svg class="race-icon ${esc(opts.className || '')}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${opts.stroke || 2}" stroke-linecap="round" stroke-linejoin="round" ${label}>${ICONS[name] || ''}</svg>`;
  };
  const CHECK = (title) => RaceUI.icon('check', { size: 20, stroke: 2.5, className: 'race-check', title: title || 'Mission réussie' });

  /* ------------------------------------------------------------------ */
  /* Dates et durées (heure locale du navigateur)                         */
  /* ------------------------------------------------------------------ */
  function dayStart(t) { const d = new Date(t); d.setHours(0, 0, 0, 0); return d.getTime(); }

  RaceUI.hourLabel = function (iso) {
    const t = ms(iso);
    if (t === null) return '';
    const d = new Date(t);
    const h = d.getHours();
    const m = d.getMinutes();
    if (h === 0 && m === 0) return 'minuit';
    // Espaces insécables : « 23 h » ne se coupe jamais en fin de ligne
    return m ? `${h}\u00A0h\u00A0${String(m).padStart(2, '0')}` : `${h}\u00A0h`;
  };

  RaceUI.dayLabel = function (iso, opts) {
    const t = ms(iso);
    if (t === null) return '';
    const diff = Math.round((dayStart(t) - dayStart(Date.now())) / 86400000);
    if (!(opts && opts.absolute)) {
      if (diff === 0) return new Date(t).getHours() >= 17 ? 'ce soir' : "aujourd'hui";
      if (diff === 1) return 'demain';
      if (diff === -1) return 'hier';
    }
    return new Date(t).toLocaleDateString('fr-FR', { weekday: 'short', day: 'numeric', month: 'short' });
  };

  /* « demain 18 h », « ce soir 18 h », « sam. 6 déc. 18 h ». */
  RaceUI.whenLabel = function (iso) {
    const day = RaceUI.dayLabel(iso);
    const hour = RaceUI.hourLabel(iso);
    if (!day) return '';
    return hour === 'minuit' ? `${day} à minuit` : `${day} ${hour}`;
  };

  /* « ven. 5 déc. · 18 h → minuit ». */
  RaceUI.windowLabel = function (stage) {
    if (!stage || !stage.starts_at || !stage.ends_at) return 'Dates à venir';
    return `${RaceUI.dayLabel(stage.starts_at, { absolute: true })}\u00A0· ${RaceUI.hourLabel(stage.starts_at)}\u00A0→\u00A0${RaceUI.hourLabel(stage.ends_at)}`;
  };

  RaceUI.durationLabel = function (delta) {
    if (delta === null || delta === undefined || isNaN(delta)) return '—';
    const minutes = Math.max(0, Math.round(delta / 60000));
    if (minutes < 1) return "moins d'une minute";
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) {
      const rest = minutes % 60;
      return rest ? `${hours} h ${String(rest).padStart(2, '0')}` : `${hours} h`;
    }
    const days = Math.floor(hours / 24);
    const h = hours % 24;
    return h ? `${days} j ${h} h` : plural(days, 'jour');
  };

  /* Compte à rebours vivant : `RaceUI.tick()` met à jour tous les `[data-race-until]`. */
  function countdown(iso) {
    const t = ms(iso);
    if (t === null) return '';
    return `<span class="race-countdown tnum" data-race-until="${t}">${esc(RaceUI.durationLabel(t - Date.now()))}</span>`;
  }

  function progressPct(stage) {
    const a = ms(stage.starts_at);
    const b = ms(stage.ends_at);
    if (a === null || b === null || b <= a) return 0;
    return Math.max(0, Math.min(100, ((Date.now() - a) / (b - a)) * 100));
  }

  RaceUI.tick = function (root) {
    const now = Date.now();
    (root || document).querySelectorAll('[data-race-until]').forEach((el) => {
      const t = parseInt(el.dataset.raceUntil, 10);
      if (!isNaN(t)) el.textContent = RaceUI.durationLabel(t - now);
    });
    (root || document).querySelectorAll('[data-race-progress-from]').forEach((el) => {
      const a = parseInt(el.dataset.raceProgressFrom, 10);
      const b = parseInt(el.dataset.raceProgressTo, 10);
      if (isNaN(a) || isNaN(b) || b <= a) return;
      const pct = Math.max(0, Math.min(100, ((now - a) / (b - a)) * 100));
      el.style.width = `${pct.toFixed(1)}%`;
      const bar = el.parentNode;
      if (bar && bar.setAttribute) bar.setAttribute('aria-label', `Étape écoulée à ${Math.round(pct)} %`);
    });
  };

  /* Instants où l'état de la course change (départ, arrivée, résultats définitifs). */
  RaceUI.boundaries = function (race) {
    const out = [];
    ((race && race.stages) || []).forEach((s) => {
      [s.starts_at, s.ends_at, s.provisional_until].forEach((iso) => { const t = ms(iso); if (t !== null) out.push(t); });
    });
    return out;
  };

  /* Horloge de page : compte à rebours toutes les 5 s, `onBoundary()` quand une étape change d'état. */
  RaceUI.startClock = function (getRace, onBoundary) {
    let last = Date.now();
    return setInterval(() => {
      const now = Date.now();
      RaceUI.tick();
      const race = getRace();
      if (race && onBoundary && RaceUI.boundaries(race).some((t) => t > last && t <= now)) onBoundary();
      last = now;
    }, 5000);
  };

  /* ------------------------------------------------------------------ */
  /* Lecture de la course                                                 */
  /* ------------------------------------------------------------------ */
  RaceUI.stageByNumber = (race, n) => ((race && race.stages) || []).find((s) => s.number === n) || null;

  /* Étape à mettre en avant : en cours (ou provisoire), sinon à venir, sinon la dernière commencée. */
  RaceUI.focusStage = function (race) {
    if (!race || !(race.stages || []).length) return null;
    const started = race.stages.filter(RaceUI.isStarted);
    return RaceUI.stageByNumber(race, race.current_stage)
      || RaceUI.stageByNumber(race, race.next_stage)
      || started[started.length - 1]
      || race.stages[0];
  };

  RaceUI.isLast = (race, stage) => !!stage && race.stages.length > 1 && stage.number === race.stages[race.stages.length - 1].number;

  RaceUI.winnerOf = (stage) => ((stage && stage.results) || []).find((r) => r.position === 1) || null;

  RaceUI.conquerors = (stage) => ((stage && stage.monument && stage.monument.conquered) || []);

  /* « conquis par Duo Bleu », « invaincu », « à conquérir ce soir »… */
  RaceUI.monumentState = function (stage) {
    const conq = RaceUI.conquerors(stage);
    if (conq.length) return { key: 'conquered', html: `conquis par ${conq.map((c) => `<strong class="race-team-name" style="--team-color:${esc(c.color)}">${esc(c.name)}</strong>`).join(' & ')}`, text: `conquis par ${conq.map((c) => c.name).join(' & ')}` };
    if (!stage.monument) return { key: 'none', html: '', text: '' };
    if (RaceUI.isDone(stage)) return { key: 'unbeaten', html: 'invaincu', text: 'invaincu' };
    if (stage.status === 'live') return { key: 'open', html: 'à conquérir ce soir', text: 'à conquérir ce soir' };
    return { key: 'open', html: 'à conquérir', text: 'à conquérir' };
  };

  RaceUI.stageTitle = (race, stage) => `${RaceUI.isLast(race, stage) ? 'Finale' : `Étape ${stage.number}`} · ${stage.city}`;

  const swatch = (color) => `<span class="race-swatch" style="--team-color:${esc(color || '#6b7280')}"></span>`;
  const teamTag = (r) => `<span class="race-team">${swatch(r.color)}<span class="race-team-label">${esc(r.name)}</span></span>`;

  /* ------------------------------------------------------------------ */
  /* Carte de la route (SVG)                                              */
  /* ------------------------------------------------------------------ */
  // Repères décoratifs (coin gauche du texte), affichés seulement s'ils tombent dans le cadre
  const MAP_LABELS = [
    { text: 'FRANCE', lat: 46.49, lon: 0.69 }, { text: 'SUISSE', lat: 45.29, lon: 6.84 },
    { text: 'BELGIQUE', lat: 50.12, lon: 5.62 }, { text: 'PAYS-BAS', lat: 51.72, lon: 5.79 },
    { text: 'ALLEMAGNE', lat: 50.6, lon: 9.4 }, { text: 'ITALIE', lat: 43.6, lon: 11.2 },
    { text: 'ESPAGNE', lat: 40.6, lon: -3.6 }, { text: 'ROYAUME-UNI', lat: 52.6, lon: -2.2 },
    { text: 'AUTRICHE', lat: 47.5, lon: 13.6 },
    { text: 'MER DU NORD', lat: 52.66, lon: 0.78, sea: true }, { text: 'MANCHE', lat: 50.23, lon: 0.48, sea: true },
    { text: 'MÉDITERRANÉE', lat: 42.4, lon: 4.6, sea: true }, { text: 'ATLANTIQUE', lat: 45.6, lon: -3.2, sea: true },
  ];
  const MAP_W = 400;

  function project(stages) {
    const pts = stages.filter((s) => num(s.lat) !== null && num(s.lon) !== null);
    let minLat = Math.min(...pts.map((s) => s.lat));
    let maxLat = Math.max(...pts.map((s) => s.lat));
    let minLon = Math.min(...pts.map((s) => s.lon));
    let maxLon = Math.max(...pts.map((s) => s.lon));
    const mid = (minLat + maxLat) / 2;
    const kx = Math.cos((mid * Math.PI) / 180);
    // Étendue minimale (une seule ville, villes très proches)
    const MIN_SPAN = 2.2;
    if (maxLat - minLat < MIN_SPAN) { const c = (minLat + maxLat) / 2; minLat = c - MIN_SPAN / 2; maxLat = c + MIN_SPAN / 2; }
    if ((maxLon - minLon) * kx < MIN_SPAN) { const c = (minLon + maxLon) / 2; minLon = c - MIN_SPAN / (2 * kx); maxLon = c + MIN_SPAN / (2 * kx); }
    const mx = 84;
    const my = 48;
    const w = (maxLon - minLon) * kx;
    const h = maxLat - minLat;
    const scale = Math.min((MAP_W - 2 * mx) / w, (560 - 2 * my) / h);
    const height = Math.max(300, Math.round(h * scale + 2 * my));
    const x0 = (MAP_W - w * scale) / 2;
    const y0 = (height - h * scale) / 2;
    const toXY = (lat, lon) => [x0 + (lon - minLon) * kx * scale, y0 + (maxLat - lat) * scale];
    const toLatLon = (x, y) => [maxLat - (y - y0) / scale, minLon + (x - x0) / (kx * scale)];
    return { height, toXY, toLatLon };
  }

  function curve(a, b) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const c = [(a[0] + b[0]) / 2 + dy * 0.15, (a[1] + b[1]) / 2 - dx * 0.15];
    return { c, d: `M${a[0].toFixed(1)} ${a[1].toFixed(1)} Q${c[0].toFixed(1)} ${c[1].toFixed(1)} ${b[0].toFixed(1)} ${b[1].toFixed(1)}` };
  }

  function overlap(a, b) {
    const w = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
    const h = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
    return w > 0 && h > 0 ? w * h : 0;
  }

  function mapSub(race, stage) {
    if (stage.status === 'live') return { text: 'en cours', cls: 'is-live' };
    const winner = RaceUI.winnerOf(stage);
    if (RaceUI.isDone(stage)) return winner ? { text: winner.name, cls: 'is-winner' } : { text: 'pas de vainqueur', cls: 'is-muted' };
    if (stage.status === 'unplanned' || !stage.starts_at) return { text: 'date à venir', cls: 'is-muted' };
    const when = RaceUI.dayLabel(stage.starts_at);
    // L'étiquette dit déjà « Finale · Ville » : pas de « finale » répété sous la ville
    return { text: when, cls: 'is-muted' };
  }

  RaceUI.routeMap = function (race, opts) {
    opts = opts || {};
    const stages = ((race && race.stages) || []).filter((s) => num(s.lat) !== null && num(s.lon) !== null);
    if (!stages.length) return '';
    const P = project(stages);
    const H = P.height;
    const pts = stages.map((s) => P.toXY(s.lat, s.lon));
    const parts = [];
    parts.push(`<rect class="rm-bg" x="0" y="0" width="${MAP_W}" height="${H}" rx="14"/>`);
    // Quadrillage : un trait par degré
    const [latTop, lonLeft] = P.toLatLon(0, 0);
    const [latBottom, lonRight] = P.toLatLon(MAP_W, H);
    let grid = '';
    for (let lat = Math.ceil(latBottom); lat <= Math.floor(latTop); lat++) grid += `M0 ${P.toXY(lat, lonLeft)[1].toFixed(1)}H${MAP_W}`;
    for (let lon = Math.ceil(lonLeft); lon <= Math.floor(lonRight); lon++) grid += `M${P.toXY(latTop, lon)[0].toFixed(1)} 0V${H}`;
    if (grid) parts.push(`<path class="rm-grid" d="${grid}"/>`);
    const decorAt = parts.length; // pays et mers : ajoutés une fois les étiquettes des villes placées
    // Tracé : fait (or) jusqu'à l'étape commencée la plus loin, puis pointillés
    const samples = [];
    for (let i = 0; i < stages.length - 1; i++) {
      const seg = curve(pts[i], pts[i + 1]);
      const done = RaceUI.isStarted(stages[i + 1]);
      parts.push(`<path class="rm-seg ${done ? 'is-done' : 'is-todo'}" d="${seg.d}"/>`);
      for (let k = 1; k < 10; k++) {
        const t = k / 10;
        const u = 1 - t;
        samples.push([u * u * pts[i][0] + 2 * u * t * seg.c[0] + t * t * pts[i + 1][0], u * u * pts[i][1] + 2 * u * t * seg.c[1] + t * t * pts[i + 1][1]]);
      }
    }
    // Repères des villes
    stages.forEach((s, i) => {
      const [x, y] = pts[i];
      const title = `${RaceUI.stageTitle(race, s)}${s.approx ? ' (position approximative)' : ''}`;
      let marker;
      if (s.status === 'live') {
        marker = `<circle class="rm-pulse" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="12"/><circle class="rm-dot is-live" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="10"/>`;
      } else if (RaceUI.isDone(s)) {
        marker = `<circle class="rm-dot is-done" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="9"/>`;
      } else if (RaceUI.isLast(race, s)) {
        marker = `<circle class="rm-dot is-final" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="10"/>`;
      } else {
        marker = `<circle class="rm-dot is-todo${s.status === 'unplanned' ? ' is-unplanned' : ''}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="8"/>`;
      }
      parts.push(`<g class="rm-city"><title>${esc(title)}</title>${marker}</g>`);
    });
    // Étiquettes : la position (droite, gauche, dessous, dessus) qui chevauche le moins
    const placed = [];
    stages.forEach((s, i) => {
      const [x, y] = pts[i];
      const label = `${RaceUI.isLast(race, s) ? 'Finale' : s.number} · ${s.city}`;
      const sub = mapSub(race, s);
      const big = s.status === 'live';
      const w = Math.max(label.length * (big ? 10.2 : 9.4), sub.text.length * 7.6) + 4;
      const neighbours = [pts[i - 1], pts[i + 1]].filter(Boolean);
      const rightFirst = !neighbours.length || neighbours.reduce((acc, p) => acc + (p[0] - x), 0) <= 0;
      const cands = [
        { anchor: 'start', tx: x + 16, ty: y - 1 }, { anchor: 'end', tx: x - 16, ty: y - 1 },
        { anchor: 'start', tx: x + 10, ty: y + 30 }, { anchor: 'end', tx: x - 10, ty: y + 30 },
        { anchor: 'start', tx: x + 10, ty: y - 30 }, { anchor: 'end', tx: x - 10, ty: y - 30 },
      ];
      if (!rightFirst) { [cands[0], cands[1]] = [cands[1], cands[0]]; [cands[2], cands[3]] = [cands[3], cands[2]]; [cands[4], cands[5]] = [cands[5], cands[4]]; }
      let best = null;
      cands.forEach((c, order) => {
        const box = { x1: c.anchor === 'start' ? c.tx : c.tx - w, x2: c.anchor === 'start' ? c.tx + w : c.tx, y1: c.ty - 15, y2: c.ty + 22 };
        let score = order * 0.5;
        const outside = Math.max(0, -box.x1) + Math.max(0, box.x2 - MAP_W) + Math.max(0, 4 - box.y1) + Math.max(0, box.y2 - (H - 4));
        score += outside * 60;
        pts.forEach(([px, py]) => { score += overlap(box, { x1: px - 13, x2: px + 13, y1: py - 13, y2: py + 13 }) * 3; });
        samples.forEach(([sx, sy]) => { score += overlap(box, { x1: sx - 4, x2: sx + 4, y1: sy - 4, y2: sy + 4 }) * 2; });
        placed.forEach((b) => { score += overlap(box, b) * 4; });
        if (!best || score < best.score) best = { score, c, box };
      });
      placed.push(best.box);
      const c = best.c;
      parts.push(`<text class="rm-label${big ? ' is-live' : ''}${RaceUI.isStarted(s) ? '' : ' is-todo'}" x="${c.tx.toFixed(1)}" y="${c.ty.toFixed(1)}" text-anchor="${c.anchor}">${esc(label)}</text>`);
      parts.push(`<text class="rm-sub ${sub.cls}" x="${c.tx.toFixed(1)}" y="${(c.ty + 19).toFixed(1)}" text-anchor="${c.anchor}">${esc(sub.text)}</text>`);
    });
    // Pays et mers (décor), seulement là où ils ne gênent ni une ville, ni le tracé, ni une étiquette
    const decor = [];
    MAP_LABELS.forEach((l) => {
      const [x, y] = P.toXY(l.lat, l.lon);
      const width = l.text.length * (l.sea ? 9.5 : 11);
      const box = { x1: x - 4, x2: x + width + 4, y1: y - 14, y2: y + 5 };
      if (box.x1 < 4 || box.x2 > MAP_W - 4 || box.y1 < 4 || box.y2 > H - 4) return;
      if (placed.some((b) => overlap(box, b) > 0)) return;
      if (pts.some(([px, py]) => overlap(box, { x1: px - 14, x2: px + 14, y1: py - 14, y2: py + 14 }) > 0)) return;
      if (samples.some(([sx, sy]) => overlap(box, { x1: sx - 5, x2: sx + 5, y1: sy - 5, y2: sy + 5 }) > 0)) return;
      decor.push(`<text class="${l.sea ? 'rm-sea' : 'rm-country'}" x="${x.toFixed(1)}" y="${y.toFixed(1)}">${esc(l.text)}</text>`);
    });
    parts.splice(decorAt, 0, ...decor);
    const live = stages.find((s) => s.status === 'live');
    const doneCount = stages.filter(RaceUI.isDone).length;
    const aria = `Carte de la route : ${stages.map((s) => s.city).join(', ')}. ${doneCount ? `${plural(doneCount, 'étape terminée', 'étapes terminées')}. ` : ''}${live ? `Étape ${live.number} à ${live.city} en cours.` : ''}`;
    return `<svg class="race-map${opts.className ? ` ${esc(opts.className)}` : ''}" viewBox="0 0 ${MAP_W} ${H}" role="img" aria-label="${esc(aria)}">${parts.join('')}</svg>`;
  };

  /* « ce soir 18 h », « demain 18 h », sinon « sam. 6 déc. ». */
  function shortWhen(iso) {
    const day = RaceUI.dayLabel(iso);
    return ['ce soir', 'demain', "aujourd'hui"].indexOf(day) >= 0 ? RaceUI.whenLabel(iso) : day;
  }

  /* Liste des étapes sous la carte : monument (conquis / invaincu / à conquérir), vainqueur ou date. */
  RaceUI.routeList = function (race) {
    const stages = (race && race.stages) || [];
    if (!stages.length) return '';
    return `<ol class="race-steps">${stages.map((s) => {
      const state = RaceUI.monumentState(s);
      const winner = RaceUI.winnerOf(s);
      let right;
      if (s.status === 'live') right = '<span class="rs-step-right is-live">En cours</span>';
      else if (RaceUI.isDone(s)) right = winner ? `<span class="rs-step-right is-winner" title="Vainqueur de l'étape${s.status === 'provisional' ? ' (provisoire)' : ''}">${swatch(winner.color)}${esc(winner.name)}${s.status === 'provisional' ? '<span class="rs-prov" title="Provisoire">*</span>' : ''}</span>` : '<span class="rs-step-right">—</span>';
      else if (s.status === 'unplanned' || !s.starts_at) right = '<span class="rs-step-right">à planifier</span>';
      else right = `<span class="rs-step-right" title="${esc(RaceUI.windowLabel(s))}">${esc(shortWhen(s.starts_at))}</span>`;
      const cls = s.status === 'live' ? 'is-live' : RaceUI.isDone(s) ? 'is-done' : RaceUI.isLast(race, s) ? 'is-final' : 'is-todo';
      const landmark = s.landmark ? esc(s.landmark) : '';
      return `<li class="rs-step ${cls}">
        <span class="rs-num" aria-hidden="true">${esc(String(s.number))}</span>
        <span class="rs-step-main"><strong>${esc(s.city)}</strong><span class="rs-step-sub">${landmark}${landmark && state.html ? ' · ' : ''}<span class="rs-mon is-${state.key}">${state.html}</span></span></span>
        ${right}
      </li>`;
    }).join('')}</ol>`;
  };

  /* Bande compacte des étapes (accueil) : un point par ville. */
  RaceUI.routeSteps = function (race) {
    const stages = (race && race.stages) || [];
    if (!stages.length) return '';
    return `<ol class="race-mini" aria-label="Étapes de la course">${stages.map((s) => {
      const cls = s.status === 'live' ? 'is-live' : RaceUI.isDone(s) ? 'is-done' : 'is-todo';
      const winner = RaceUI.winnerOf(s);
      const title = `${RaceUI.stageTitle(race, s)} · ${s.status === 'live' ? 'en cours' : RaceUI.isDone(s) ? (winner ? `gagnée par ${winner.name}` : 'terminée') : RaceUI.windowLabel(s)}`;
      return `<li class="rmini ${cls}" title="${esc(title)}"><span class="rmini-dot"></span><span class="rmini-city">${esc(s.city)}</span></li>`;
    }).join('')}</ol>`;
  };

  /* ------------------------------------------------------------------ */
  /* Carte de l'étape                                                     */
  /* ------------------------------------------------------------------ */
  function stageKicker(race, stage) {
    const finale = RaceUI.isLast(race, stage) ? ' · finale' : '';
    switch (stage.status) {
      case 'live': return { text: `Étape en cours${finale}`, cls: 'is-live' };
      case 'provisional': return { text: 'Étape terminée · résultats provisoires', cls: 'is-prov' };
      case 'final': return race.stages.every((x) => x.status === 'final')
        ? { text: 'Course terminée · la dernière étape', cls: 'is-done' }
        : { text: `Dernière étape courue${finale}`, cls: 'is-done' };
      case 'upcoming': return { text: `Prochaine étape${finale}`, cls: 'is-next' };
      default: return { text: 'Étape à planifier', cls: 'is-next' };
    }
  }

  function timePill(race, stage) {
    const clock = RaceUI.icon('clock', { size: 18 });
    if (stage.status === 'live') {
      return `<div class="race-pill">${clock}<span>Arrivée ${RaceUI.hourLabel(stage.ends_at) === 'minuit' ? 'à minuit' : `à ${esc(RaceUI.hourLabel(stage.ends_at))}`} · encore <strong>${countdown(stage.ends_at)}</strong></span></div>`;
    }
    if (stage.status === 'upcoming') {
      return `<div class="race-pill">${clock}<span>Départ ${esc(RaceUI.whenLabel(stage.starts_at))} · dans <strong>${countdown(stage.starts_at)}</strong></span></div>`;
    }
    if (stage.status === 'provisional') {
      return `<div class="race-pill">${clock}<span>Résultats définitifs dans <strong>${countdown(stage.provisional_until)}</strong></span></div>`;
    }
    if (stage.status === 'final') {
      const next = RaceUI.stageByNumber(race, race.next_stage);
      if (next && next.starts_at) return `<div class="race-pill">${clock}<span>Prochaine étape : ${esc(next.city)} · ${esc(RaceUI.whenLabel(next.starts_at))}</span></div>`;
      return `<div class="race-pill">${RaceUI.icon('flag', { size: 18 })}<span>Arrivée ${esc(RaceUI.dayLabel(stage.ends_at))}</span></div>`;
    }
    return `<div class="race-pill">${clock}<span>Dates à venir</span></div>`;
  }

  function missionBox(race, stage) {
    const pts = num(race.points && race.points.mission) || 0;
    const m = stage.mission;
    const started = RaceUI.isStarted(stage);
    let badges = '';
    if (m && started) {
      const results = stage.results || [];
      const done = results.filter((r) => r.mission_done);
      const over = RaceUI.isDone(stage);
      badges = `<span class="rs-box-foot">${done.length ? plural(done.length, 'duo l’a réussie', 'duos l’ont réussie') : (over ? 'Personne ne l’a réussie' : 'Personne ne l’a encore réussie')} · +${pts} pour chaque duo</span>
        <ul class="rs-duolist" aria-label="Mission par duo">${results.map((r) => `<li class="rs-q${r.mission_done ? ' is-conquered' : ''}">
          <span class="rs-q-name">${swatch(r.color)}<span class="truncate">${esc(r.name)}</span></span>
          ${r.mission_done ? `<span class="rs-q-state is-ok">${RaceUI.icon('check', { size: 14, stroke: 3 })}réussie</span>` : `<span class="rs-q-state is-missed">${over ? 'ratée' : 'pas encore'}</span>`}
        </li>`).join('')}</ul>`;
    }
    const body = m
      ? `<p class="rs-box-title">${esc(m.description)}</p>${badges || `<span class="rs-box-foot">Pour chaque duo qui la réussit${m.drawn ? ' · tirée au sort' : ''}</span>`}`
      : `<p class="rs-box-title">L’enveloppe s’ouvre au départ</p><span class="rs-box-foot">Mission tirée au sort et révélée au départ de l’étape${stage.starts_at ? ` (${esc(RaceUI.whenLabel(stage.starts_at))})` : ''}</span>`;
    return `<div class="rs-box rs-mission">
      ${RaceUI.icon('mail', { size: 30, stroke: 1.8, className: 'rs-box-icon' })}
      <div class="rs-box-main">
        <span class="rs-box-kicker">Mission du soir${m ? ` · ${esc(m.title)}` : ''} · +${pts}</span>
        ${body}
      </div>
    </div>`;
  }

  function monumentBox(race, stage) {
    const mon = stage.monument;
    if (!mon) return '';
    const pts = num(mon.points) !== null ? mon.points : (num(race.points && race.points.monument) || 0);
    const conq = RaceUI.conquerors(stage);
    let status;
    if (conq.length) {
      const when = conq[0].at ? ` à ${RaceUI.hourLabel(conq[0].at)}` : '';
      const details = conq.map((c) => c.detail).filter(Boolean);
      status = `<span class="rs-box-foot is-conquered">${RaceUI.icon('flag', { size: 15 })}Conquis par ${conq.map((c) => `<strong class="race-team-name" style="--team-color:${esc(c.color)}">${esc(c.name)}</strong>`).join(' & ')}${esc(when)}</span>${details.length ? `<span class="rs-box-detail">${esc(details.join(' · '))}</span>` : ''}`;
    } else if (RaceUI.isDone(stage)) {
      status = '<span class="rs-box-foot">Invaincu : personne n’a réussi la quête</span>';
    } else if (stage.status === 'live') {
      status = '<span class="rs-box-foot">Pas encore conquis · seul le premier duo l’emporte</span>';
    } else {
      status = '<span class="rs-box-foot">Seul le premier duo qui réussit la quête l’emporte</span>';
    }
    let rows = '';
    const progress = mon.progress || {};
    if (RaceUI.isStarted(stage) && Object.keys(progress).length) {
      const order = (stage.results || []).map((r) => r);
      rows = `<ul class="rs-duolist is-quest" aria-label="Progression des duos">${order.map((r) => {
        const p = progress[String(r.team_id)];
        if (!p) return '';
        const value = num(p.value) || 0;
        const target = num(p.target) || 0;
        const pct = p.done ? 100 : target > 0 ? Math.max(0, Math.min(100, (value / target) * 100)) : 0;
        const state = p.conquered ? `<span class="rs-q-state is-won" title="Monument conquis">${RaceUI.icon('flag', { size: 14 })}conquis</span>`
          : p.missed ? '<span class="rs-q-state is-missed" title="Un autre duo a conquis le monument">raté</span>'
            : p.done ? '<span class="rs-q-state is-won">réussi</span>' : '';
        return `<li class="rs-q${p.conquered ? ' is-conquered' : ''}${p.missed ? ' is-missed' : ''}" style="--team-color:${esc(r.color)}">
          <span class="rs-q-name">${swatch(r.color)}<span class="truncate">${esc(r.name)}</span></span>
          <span class="rs-q-label">${esc(p.label || '—')}</span>
          ${state || '<span></span>'}
          <span class="rs-q-bar" aria-hidden="true"><span style="width:${pct.toFixed(0)}%"></span></span>
        </li>`;
      }).join('')}</ul>`;
    }
    return `<div class="rs-box rs-monument">
      ${RaceUI.landmarkIcon(mon.key, { size: 40, stroke: 3, className: 'rs-box-icon' })}
      <div class="rs-box-main">
        <span class="rs-box-kicker">Monument${stage.landmark ? ` · ${esc(stage.landmark)}` : ''} · +${esc(String(pts))}</span>
        <p class="rs-box-title">${esc(mon.title)}</p>
        <p class="rs-box-text">${esc(mon.rule)}</p>
        ${status}
        ${rows}
      </div>
    </div>`;
  }

  function stageTable(race, stage) {
    const results = stage.results || [];
    const quota = num(race.games_per_stage) || 0;
    const live = stage.status === 'live';
    const prov = stage.status === 'live' || stage.status === 'provisional';
    const head = live ? 'Classement de l’étape · en direct' : stage.status === 'provisional' ? 'Classement de l’étape · provisoire' : 'Classement de l’étape';
    const hint = live ? 'Points si l’étape s’arrêtait maintenant'
      : stage.status === 'provisional' ? `Définitif ${stage.provisional_until ? `à ${esc(RaceUI.hourLabel(stage.provisional_until))}` : 'bientôt'}`
        : 'Résultats définitifs';
    if (!results.length) {
      return `<div class="rs-table-head"><h3 class="rs-h3">${head}</h3></div><div class="empty rs-empty">Aucun duo pour l’instant.</div>`;
    }
    const rows = results.map((r) => {
      const played = r.played !== false && (r.games || 0) > 0;
      const extras = [];
      if (r.mission_points) extras.push(`<span title="Mission réussie">${esc(String(r.mission_points))}</span>`);
      if (r.monument_points) extras.push(`<span class="rs-star" title="Monument conquis">${esc(String(r.monument_points))}★</span>`);
      const breakdown = extras.length ? `<small class="rs-breakdown">${esc(String(r.place_points || 0))} + ${extras.join(' + ')}</small>` : '';
      const games = played
        ? `<span title="Parties comptées${quota ? ` (quota : ${quota} par duo)` : ''}">${esc(String(r.games))}${quota ? `/${quota}` : ''} ${r.games > 1 ? 'parties' : 'partie'}</span> · <span title="Victoires">${esc(String(r.wins || 0))} V</span>${r.over_quota ? ` · <span class="lp-neg" title="Parties au-delà du quota de l’étape : elles ne comptent pas">+${esc(String(r.over_quota))} hors quota</span>` : ''}`
        : 'pas joué';
      const lp = played
        ? `${App.lpHtml(r.lp)}${r.lp_pending ? '<span class="rs-pending" title="Les LP d’une partie ne sont pas encore connus : ils comptent 0 en attendant">LP en attente</span>' : ''}`
        : '<span class="muted">—</span>';
      return `<tr class="${played ? '' : 'is-unplayed'}${r.position === 1 ? ' is-first' : ''}">
        <td class="rs-pos">${r.position ? esc(String(r.position)) : '—'}</td>
        <td class="rs-duo">${teamTag(r)}<span class="rs-duo-sub">${games}</span></td>
        <td class="num rs-lp">${lp}</td>
        <td class="rs-mis">${r.mission_done ? CHECK() : '<span class="muted">—</span>'}</td>
        <td class="num rs-pts${prov ? ' is-provisional' : ''}"><strong>${esc(String(r.points || 0))}</strong>${breakdown}</td>
      </tr>`;
    }).join('');
    return `<div class="rs-table-head"><h3 class="rs-h3">${head}</h3><span class="muted">${hint}</span></div>
      <div class="rs-table-wrap"><table class="rs-table">
        <thead><tr><th>#</th><th>Duo</th><th class="num"><span class="rs-full">LP en duo</span><span class="rs-short">LP</span></th><th class="center"><span class="rs-full">Mission</span><span class="rs-short" title="Mission">✓</span></th><th class="num">Points</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>`;
  }

  /* Avant le départ d'une étape : les duos sur la ligne de départ (et leur place au général). */
  function startList(race) {
    const standings = race.standings || [];
    if (!standings.length) return '<p class="rs-wait">Les duos apparaîtront ici dès que la roue les aura formés.</p>';
    const scored = standings.some((t) => t.points);
    return `<ul class="rs-start">${standings.map((t) => {
      const names = (t.players || []).map((p) => p.display_name).join(' & ');
      return `<li class="rs-start-item">
        <span class="rs-start-main">${teamTag(t)}${names ? `<span class="rs-duo-sub">${esc(names)}</span>` : ''}</span>
        ${scored ? `<span class="rs-start-pts" title="Place et points au classement général"><strong>${esc(String(t.points))}</strong> pts · ${esc(RaceUI.ordinal(t.position))}</span>` : ''}
      </li>`;
    }).join('')}</ul>`;
  }

  RaceUI.stageCard = function (race, stage) {
    if (!stage) return '';
    const kicker = stageKicker(race, stage);
    const live = stage.status === 'live';
    const bar = live
      ? `<div class="race-progress" role="img" aria-label="Étape écoulée à ${Math.round(progressPct(stage))} %"><span data-race-progress-from="${ms(stage.starts_at)}" data-race-progress-to="${ms(stage.ends_at)}" style="width:${progressPct(stage).toFixed(1)}%"></span></div>`
      : stage.status === 'provisional' ? '<div class="race-progress is-full" role="img" aria-label="Étape terminée"><span style="width:100%"></span></div>' : '';
    const table = RaceUI.isStarted(stage)
      ? stageTable(race, stage)
      : `<div class="rs-table-head"><h3 class="rs-h3">Les duos au départ</h3></div>${startList(race)}<p class="rs-wait">${stage.starts_at ? `Le classement de l’étape démarre ${esc(RaceUI.whenLabel(stage.starts_at))} : les parties en duo terminées entre ${esc(RaceUI.hourLabel(stage.starts_at))} et ${esc(RaceUI.hourLabel(stage.ends_at))} comptent.` : 'L’organisateur n’a pas encore fixé les dates de cette étape.'}</p>`;
    return `<div class="rs-head">
        <div class="rs-head-main">
          <span class="rs-kicker ${kicker.cls}">${esc(kicker.text)}</span>
          <h2 class="rs-title">${esc(RaceUI.stageTitle(race, stage))}</h2>
          <span class="rs-when">${RaceUI.landmarkIcon(stage.monument && stage.monument.key, { size: 18, stroke: 3 })}${esc(stage.landmark || '')}${stage.landmark ? ' · ' : ''}${esc(RaceUI.windowLabel(stage))}</span>
        </div>
        ${timePill(race, stage)}
      </div>
      ${bar}
      <div class="rs-boxes">${missionBox(race, stage)}${monumentBox(race, stage)}</div>
      <div class="rs-ranking">${table}</div>`;
  };

  /* ------------------------------------------------------------------ */
  /* Classement général                                                   */
  /* ------------------------------------------------------------------ */
  RaceUI.standingsTable = function (race) {
    const stages = (race && race.stages) || [];
    const standings = (race && race.standings) || [];
    if (!standings.length) return '<div class="empty rs-empty"><div class="empty-title">Pas encore de duo</div>Le classement général apparaîtra dès que les duos seront formés.</div>';
    const winners = stages.map((s) => { const w = RaceUI.winnerOf(s); return w ? w.team_id : null; });
    const conquerors = stages.map((s) => RaceUI.conquerors(s).map((c) => c.team_id));
    const head = stages.map((s) => `<th class="center rs-city-col${s.status === 'live' ? ' is-live' : ''}" title="${esc(RaceUI.stageTitle(race, s))}"><span class="rs-city-name">${esc(s.city)}</span><span class="rs-city-num">${RaceUI.isLast(race, s) ? 'F' : `É${esc(String(s.number))}`}</span></th>`).join('');
    const rows = standings.map((t) => {
      const cells = stages.map((s, i) => {
        const v = (t.per_stage || [])[i];
        if (v === null || v === undefined) {
          const started = s.status === 'live' || s.status === 'provisional' || s.status === 'final';
          return `<td class="center rs-cell is-empty"${started ? ' title="Pas joué : aucune partie comptée dans cette étape"' : ''}>—</td>`;
        }
        const prov = s.status === 'live' || s.status === 'provisional';
        const win = winners[i] === t.team_id;
        const star = conquerors[i].indexOf(t.team_id) >= 0 ? `<span class="rs-star" title="${esc(s.landmark || 'Monument')} conquis : +${esc(String((s.monument && s.monument.points) || (race.points && race.points.monument) || 0))}">★</span>` : '';
        const title = `${s.city} : ${v} ${Math.abs(v) >= 2 ? 'points' : 'point'}${win ? ' · vainqueur de l’étape' : ''}${prov ? ' · provisoire' : ''}`;
        return `<td class="center rs-cell${prov ? ' is-provisional' : ''}${win ? ' is-winner' : ''}" title="${esc(title)}">${esc(String(v))}${star}</td>`;
      }).join('');
      const names = (t.players || []).map((p) => p.display_name).join(' & ');
      return `<tr class="${t.position === 1 ? 'is-first' : ''}">
        <td class="rs-pos">${esc(String(t.position))}</td>
        <td class="rs-duo">${teamTag(t)}${names ? `<span class="rs-duo-sub">${esc(names)}</span>` : ''}</td>
        ${cells}
        <td class="num rs-total${t.provisional ? ' is-provisional' : ''}" title="${esc(`${plural(t.stages_won || 0, 'étape gagnée', 'étapes gagnées')} · ${App.formatLp(t.lp)} en duo`)}"><strong>${esc(String(t.points))}</strong></td>
      </tr>`;
    }).join('');
    return `<div class="rs-table-wrap"><table class="rs-table rs-general">
      <thead><tr><th>#</th><th>Duo</th>${head}<th class="num">Total</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
  };

  RaceUI.standingsLegend = function (race) {
    const prov = ((race && race.stages) || []).filter((s) => s.status === 'live' || s.status === 'provisional');
    const bits = [];
    if (prov.length) bits.push(`<span><em>${prov.map((s) => esc(s.city)).join(', ')}</em> en italique : provisoire${prov[0].provisional_until ? ` jusqu’à ${esc(RaceUI.hourLabel(prov[0].provisional_until))}` : ''}</span>`);
    bits.push('<span><span class="rs-legend-win">gras</span> vainqueur d’étape</span>');
    bits.push(`<span><span class="rs-star">★</span> monument conquis (+${esc(String((race && race.points && race.points.monument) || 0))})</span>`);
    bits.push('<span>égalité : étapes gagnées, puis LP</span>');
    return bits.join('<span class="rs-sep" aria-hidden="true">·</span>');
  };

  /* ------------------------------------------------------------------ */
  /* Barème                                                               */
  /* ------------------------------------------------------------------ */
  RaceUI.ordinal = (n) => (n === 1 ? '1er' : `${n}e`);

  RaceUI.pointsBar = function (race) {
    const p = (race && race.points) || {};
    const places = (p.places || []).map((v, i) => `<span class="rp-chip${i === 0 ? ' is-first' : ''}">${RaceUI.ordinal(i + 1)} · ${esc(String(v))}${i === 0 ? ' pts' : ''}</span>`).join('');
    return `<strong class="rp-title">Barème d’une étape</strong>${places}
      <span class="rp-chip is-mission">Mission réussie · +${esc(String(p.mission || 0))}</span>
      <span class="rp-chip is-monument">Monument conquis · +${esc(String(p.monument || 0))}</span>`;
  };
})();
