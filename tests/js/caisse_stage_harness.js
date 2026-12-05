// Harnais node pour tests/test_caisse_stage_js.py : charge caisse-stage.js sans DOM (fonctions pures de
// window.CaisseStage) et lit sur stdin un JSON { malus (catalogue malus), geometries, stops, seed, draws }.
// Sortie (JSON sur stdout) :
//  - phases : phaseAt aux bornes de la chronologie ;
//  - strips : pour chaque géométrie × arrêt, la position du tapis (départ, fin du roulement, arrêt
//    final, monotonie, nombre de changements de tuile sous le portique, tuile finale) ;
//  - demo : tirages de démonstration (générateur à graine) : tapis, gagnante, voisines, fréquences ;
//  - formatPct, cardOdds (caisse de voyage), slug ;
//  - trial : textes de la caisse d'essai (mode, bandeau, verdict), sa légende (jamais de duo) et la caisse
//    dessinée avec et sans le tampon « ESSAI » ;
//  - timing : horaire d'un essai (data.trialCrate, payload du serveur) vu par des pages à différentes
//    heures du serveur (data.trialClock) : départ, fin, retard, périmé ;
//  - holds : fin du maintien avant l'ouverture suivante (data.holds : vraie caisse ou essai, en retard
//    ou non) ;
//  - skins : la caisse dessinée pour chaque sorte (voyage, revanche, monument, sorte inconnue), vraie et
//    d'essai, avec une étiquette hostile ; rarity : maintien par rareté, lignes de chances (catalogue et
//    défaut), noms courts des sortes, aperçus forcés (épique, légendaires) de la démo.
// Usage : node caisse_stage_harness.js <caisse-stage.js> < data.json
'use strict';
const path = require('path');

const [STAGE] = process.argv.slice(2);
if (!STAGE) {
  console.error('usage: node caisse_stage_harness.js <caisse-stage.js> < data.json');
  process.exit(2);
}
global.window = global;
require(path.resolve(STAGE));

// Générateur à graine (mulberry32) : des tirages reproductibles
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; });
process.stdin.on('end', () => {
  const data = JSON.parse(input);
  const CS = window.CaisseStage;
  const T = CS.timingOf((data.malus.crates || {}).timing);
  const end = T.intro_ms + T.roll_ms + T.settle_ms;

  const phases = (data.times || []).map((t) => Object.assign({ at: t }, CS.phaseAt(t, T)));

  const strips = [];
  (data.geometries || []).forEach((g) => {
    const geo = { tileW: g.tileW, pitch: g.tileW + g.gap, gap: g.gap, winW: g.winW };
    (data.stops || []).forEach((stop) => {
      const crate = { reel: new Array(64).fill('x'), win_index: 56, start_index: 5, stop_offset: stop };
      let monotone = true;
      let changes = 0;
      let prevX = CS.stripX(crate, T.intro_ms, geo, T);
      let prevTile = CS.tileUnder(prevX, geo);
      for (let t = T.intro_ms + 4; t <= end; t += 4) {
        const x = CS.stripX(crate, t, geo, T);
        if (t <= T.intro_ms + T.roll_ms && x > prevX + 1e-9) monotone = false;
        const tile = CS.tileUnder(x, geo);
        if (tile !== prevTile) changes += 1;
        prevX = x;
        prevTile = tile;
      }
      const final = CS.stripX(crate, end + 5000, geo, T);
      strips.push({
        geo: g, stop,
        atStart: CS.stripX(crate, 0, geo, T), startExpected: CS.trackX(5, 0, geo),
        atIntroEnd: CS.stripX(crate, T.intro_ms, geo, T),
        atRollEnd: CS.stripX(crate, T.intro_ms + T.roll_ms, geo, T), rollEndExpected: CS.trackX(56, stop, geo),
        atEnd: CS.stripX(crate, end, geo, T), final, finalExpected: CS.trackX(56, 0, geo),
        finalTile: CS.tileUnder(final, geo), rollEndTile: CS.tileUnder(CS.trackX(56, stop, geo), geo),
        monotone, changes,
      });
    });
  });

  const cards = data.malus.cards || [];
  const kinds = (data.malus.crates || {}).kinds || [];
  const rng = mulberry32(data.seed || 1);
  const demo = {};
  kinds.forEach((kind) => {
    const counts = {};
    const keyCounts = {};
    let bad = [];
    for (let i = 0; i < (data.draws || 1000); i += 1) {
      const c = CS.demoCrate(cards, kind, { rng, gamesPerDay: data.gamesPerDay || 10 });
      counts[c.rarity] = (counts[c.rarity] || 0) + 1;
      keyCounts[c.card_key] = (keyCounts[c.card_key] || 0) + 1;
      if (c.reel.length !== 64) bad.push(`length ${c.reel.length}`);
      if (c.reel[56] !== c.card_key) bad.push('winner');
      if (c.reel[55] === c.card_key) bad.push('left neighbour');
      for (let j = 1; j < c.reel.length; j += 1) if (c.reel[j] === c.reel[j - 1]) bad.push(`twins ${j}`);
      if (Math.abs(c.stop_offset) > 0.38) bad.push(`stop ${c.stop_offset}`);
      if (c.win_index !== 56 || c.start_index !== 5 || !c.demo || c.id !== null) bad.push('fields');
      if (bad.length > 5) break;
    }
    bad = bad.slice(0, 5);
    const forced = CS.demoCrate(cards, kind, { rng, force: 'légendaire' });
    const epic = CS.demoCrate(cards, kind, { rng, force: 'épique' });
    // Aperçu « Voir une légendaire » : chacune des légendaires du catalogue peut sortir
    const legendKeys = {};
    for (let i = 0; i < 300; i += 1) {
      const k = CS.demoCrate(cards, kind, { rng, force: 'légendaire' }).card_key;
      legendKeys[k] = (legendKeys[k] || 0) + 1;
    }
    demo[kind.key] = {
      counts, keyCounts, bad, legendKeys,
      forced: { rarity: forced.rarity, card_key: forced.card_key, winner: forced.reel[56] },
      epic: { rarity: epic.rarity, card_key: epic.card_key, winner: epic.reel[56], bad: epic.reel.length !== 64 },
      odds: kind.odds,
      oddsMini: CS.oddsMiniHtml(kind.odds),
    };
  });
  const noQuota = CS.demoCrate(cards, kinds[0], { rng, gamesPerDay: 0, force: 'commune' });
  const noQuotaKeys = new Set();
  for (let i = 0; i < 400; i += 1) {
    CS.demoCrate(cards, kinds[0], { rng, gamesPerDay: 0 }).reel.forEach((k) => noQuotaKeys.add(k));
  }

  const voyage = kinds.find((k) => k.key === 'voyage') || kinds[0];
  const odds = (gpd) => CS.cardOdds(cards, voyage, { gamesPerDay: gpd }).map(({ card, pct }) => ({ key: card.key, pct }));
  process.stdout.write(JSON.stringify({
    timing: T,
    phases,
    strips,
    demo,
    noQuota: { card_key: noQuota.card_key, keys: Array.from(noQuotaKeys) },
    formatPct: (data.pcts || []).map(CS.formatPct),
    cardOdds: { quota: odds(10), noQuota: odds(0) },
    slug: (data.slugs || []).map(CS.slug),
    ruleNote: ['garantie', 'plafond', 'une_par_duo', null, 'autre'].map((r) => CS.ruleNote(r, 3)),
    handLine: [[0, 2], [1, 2], [2, 2], [3, 2], [4, 2]].map(([n, max]) => CS.handLine(n, max)),
    trial: {
      texts: CS.TRIAL,
      modeLabel: CS.MODE_LABEL.trial,
      modes: Object.keys(CS.MODE_LABEL),
      caption: CS.trialCaption({ kind: 'revanche', kind_emoji: '🏮', kind_name: 'Caisse de la revanche', team: { name: 'Duo Rouge' }, number: 7 }),
      captionEmpty: CS.trialCaption(null),
      svg: CS.crateSvg(1, 'revanche', CS.TRIAL.label, true),
      svgReal: CS.crateSvg(2, 'revanche', 'N° 001'),
      timing: (data.trialClock || []).map((at) => Object.assign({ at }, CS.trialTiming(data.trialCrate, Date.parse(data.trialCrate.opened_at) + at, T))),
      fallback: CS.trialTiming({ opened_at: data.trialCrate.opened_at, rarity: 'légendaire' }, Date.parse(data.trialCrate.opened_at), T),
      empty: CS.trialTiming(null, 0, T),
    },
    holds: (data.holds || []).map((h) => CS.queueHoldEnd(h)),
    skins: ['voyage', 'revanche', 'monument', 'inconnue'].map((kind) => ({
      kind,
      svg: CS.crateSvg(3, kind, '<b>N° 009</b>', false),
      trial: CS.crateSvg(4, kind, CS.TRIAL.label, true),
    })),
    skinKeys: Object.keys(CS.SKINS),
    rarity: {
      order: CS.RARITIES,
      hold: Object.fromEntries(['commune', 'rare', 'épique', 'légendaire', 'inconnue'].map((r) => [r, CS.holdMs(r, T)])),
      holdNoEpic: CS.holdMs('épique', { hold_ms: 4000, legendary_hold_ms: 6000 }),
      defaultOdds: CS.demoCrate(cards, null, { rng }).odds,
      defaultMini: CS.oddsMiniHtml(null),
      short: kinds.map((k) => CS.kindShort(k.name)),
    },
  }) + '\n');
});
