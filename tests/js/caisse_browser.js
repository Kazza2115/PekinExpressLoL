// Harnais navigateur pour tests/test_caisse_browser.py : la caisse Fret Express dans Chromium (Playwright).
//  1. /caisse, deux onglets spectateurs (1366×768) et l'organisateur : l'organisateur ouvre la caisse
//     suivante ; chaque spectateur voit l'animation partir, le tapis s'arrêter avec, sous le portique,
//     la tuile 56 gagnante, qui est la fiche tirée par le serveur ;
//  2. mouvement réduit : la caisse suivante se dévoile vite, sans faire défiler le tapis ;
//  3. 390 px : pas de défilement horizontal pendant le tapis et la révélation (/caisse, puis la démo de
//     l'accueil), et la démo n'envoie rien au serveur ;
//  4. accueil projeté (1920×1080 et 1366×768) : la légendaire de démo tient dans sa scène.
// Sortie : un JSON sur stdout ; { skip: raison } si Playwright ou Chromium manquent.
// Usage : node caisse_browser.js <url de base> <mot de passe admin>
'use strict';

function out(data) { process.stdout.write(JSON.stringify(data) + '\n'); }

async function main() {
  const [base, password] = process.argv.slice(2);
  if (!base || !password) { console.error('usage: node caisse_browser.js <url> <mot de passe>'); process.exit(2); }
  let chromium;
  try { ({ chromium } = require('playwright')); } catch (e) { out({ skip: 'playwright introuvable' }); return; }
  let browser;
  try { browser = await chromium.launch(); } catch (e) { out({ skip: `chromium indisponible : ${String(e.message).split('\n')[0]}` }); return; }
  const errors = [];
  async function newPage({ width = 1366, height = 768, path = '/caisse', admin = false, reduced = false } = {}) {
    const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1, reducedMotion: reduced ? 'reduce' : 'no-preference' });
    await ctx.route(/^https?:\/\/(?!127\.0\.0\.1)/, (r) => r.abort()); // rien hors de la machine
    if (admin) await ctx.addInitScript((pw) => { try { sessionStorage.setItem('pekin_admin_password', pw); } catch (e) { /* rien */ } }, password);
    const page = await ctx.newPage();
    page.requests = [];
    page.on('pageerror', (e) => errors.push(`${path} ${width}: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/ERR_FAILED|net::/.test(m.text())) errors.push(`${path} ${width}: ${m.text()}`); });
    page.on('request', (r) => page.requests.push(`${r.method()} ${new URL(r.url()).pathname}`));
    await page.goto(`${base}${path}`, { waitUntil: 'load' });
    return page;
  }
  const stateOf = (page, sel = '.cx-stage') => page.evaluate((s) => document.querySelector(s).dataset.state, sel);
  // La tuile sous le centre du portique (fenêtre du tapis)
  const underGate = (page, sel = '.cx-stage') => page.evaluate((s) => {
    const stage = document.querySelector(s);
    const win = stage.querySelector('.cx-window').getBoundingClientRect();
    const marker = stage.querySelector('.cx-marker').getBoundingClientRect();
    const cx = win.left + win.width / 2;
    const tile = Array.from(stage.querySelectorAll('.cx-track .cx-tile')).find((el) => {
      const r = el.getBoundingClientRect();
      return r.left <= cx && r.right >= cx;
    });
    return {
      index: tile ? tile.dataset.index : null, key: tile ? tile.dataset.key : null, rarity: tile ? tile.dataset.rarity : null,
      winner: !!(tile && tile.classList.contains('is-winner')), markerCenter: Math.round(marker.left + marker.width / 2), windowCenter: Math.round(cx),
    };
  }, sel);
  const overflowX = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const waitState = (page, state, timeout, sel = '.cx-stage') => page.waitForFunction(([s, st]) => {
    const el = document.querySelector(s);
    return el && el.dataset.state === st;
  }, [sel, state], { timeout });

  try {
    const result = {};
    // 1. Ouverture en direct, deux spectateurs
    const specA = await newPage();
    const specB = await newPage();
    const org = await newPage({ admin: true });
    await org.waitForSelector('.cx-stage [data-cx-action="open"]:not([disabled])', { timeout: 15000 });
    await specA.waitForTimeout(800);
    result.idle = { a: await stateOf(specA), b: await stateOf(specB) };
    // Tournée en cours : pas de caisse d'essai chez l'organisateur (elle attend la fin de la tournée)
    result.trialButtons = await org.evaluate(() => document.querySelectorAll('[data-cx-action="trial"], #cx-trial-kind').length);
    const [resp] = await Promise.all([
      org.waitForResponse((r) => r.url().includes('/api/admin/crates/open') && r.request().method() === 'POST'),
      org.click('.cx-stage [data-cx-action="open"]'),
    ]);
    const opened = await resp.json();
    const t0 = Date.now();
    result.server = { status: resp.status(), number: opened.crate.number, card_key: opened.crate.card_key, rarity: opened.crate.rarity, reel56: opened.crate.reel[56] };
    await specA.waitForFunction(() => document.querySelector('.cx-stage').dataset.state !== 'idle', null, { timeout: 6000 });
    result.startedAfter = Date.now() - t0;
    await waitState(specA, 'roll', 8000);
    result.rollAfter = Date.now() - t0;
    // Pendant le tapis : rien n'est dévoilé ailleurs sur la page (tournée, mains, journal)
    result.spoiler = await specA.evaluate((key) => {
      const name = Array.from(document.querySelectorAll('.cx-track .cx-tile[data-index="56"] .cx-tile-name')).map((el) => el.textContent)[0] || '';
      const outside = ['#cx-round', '#cx-hands', '#cx-log'].map((id) => (document.querySelector(id) || {}).textContent || '').join(' ');
      return { name, key, pending: outside.includes('Ouverture en cours'), leaked: !!name && outside.includes(name) };
    }, opened.crate.card_key);
    await waitState(specA, 'reveal', 14000);
    await waitState(specB, 'reveal', 14000);
    await waitState(org, 'reveal', 14000);
    result.revealAfter = Date.now() - t0;
    result.gates = { a: await underGate(specA), b: await underGate(specB), org: await underGate(org) };
    await specA.waitForTimeout(400);
    result.afterReveal = await specA.evaluate((key) => ({
      round: (document.querySelector('#cx-round') || {}).textContent || '',
      hasChip: !!document.querySelector(`#cx-hands .cx-chip[data-card="${key}"]`),
    }), opened.crate.card_key);
    await Promise.all([specA.context().close(), specB.context().close()]);

    // 2. Mouvement réduit : la caisse suivante (spectateur en mouvement réduit)
    const reduced = await newPage({ reduced: true });
    await org.waitForSelector('.cx-stage [data-cx-action="open"]:not([disabled])', { timeout: 15000 });
    await reduced.waitForTimeout(500);
    const [resp2] = await Promise.all([
      org.waitForResponse((r) => r.url().includes('/api/admin/crates/open') && r.request().method() === 'POST'),
      org.click('.cx-stage [data-cx-action="open"]'),
    ]);
    const opened2 = await resp2.json();
    await reduced.waitForFunction(() => document.querySelector('.cx-stage').dataset.state !== 'idle', null, { timeout: 6000 });
    const r0 = Date.now();
    const transforms = new Set();
    while (Date.now() - r0 < 4000) {
      const st = await stateOf(reduced);
      transforms.add(await reduced.evaluate(() => document.querySelector('.cx-stage .cx-track').style.transform));
      if (st === 'reveal') break;
      await reduced.waitForTimeout(50);
    }
    result.reduced = {
      revealIn: Date.now() - r0, state: await stateOf(reduced), transforms: Array.from(transforms).filter(Boolean),
      gate: await underGate(reduced), card_key: opened2.crate.card_key,
    };
    await reduced.context().close();

    // 3. 390 px : /caisse pendant le tapis et la révélation
    const phone = await newPage({ width: 390, height: 844 });
    await org.waitForSelector('.cx-stage [data-cx-action="open"]:not([disabled])', { timeout: 15000 });
    await phone.waitForTimeout(500);
    const [resp3] = await Promise.all([
      org.waitForResponse((r) => r.url().includes('/api/admin/crates/open') && r.request().method() === 'POST'),
      org.click('.cx-stage [data-cx-action="open"]'),
    ]);
    const opened3 = await resp3.json();
    await waitState(phone, 'roll', 8000);
    await phone.waitForTimeout(1500);
    const phoneRoll = await overflowX(phone);
    await waitState(phone, 'reveal', 14000);
    await phone.waitForTimeout(300);
    result.phone = { roll: phoneRoll, reveal: await overflowX(phone), gate: await underGate(phone), card_key: opened3.crate.card_key };
    await phone.context().close();
    await org.context().close();

    // 3 bis. 390 px : la démo de l'accueil (aucun appel au serveur hors lecture)
    const home = await newPage({ width: 390, height: 844, path: '/' });
    await home.waitForSelector('#malus .cx-demo .cx-stage [data-cx-action="open"]', { timeout: 15000 });
    const before = home.requests.length;
    await home.click('#malus .cx-demo [data-cx-action="open"]');
    await waitState(home, 'roll', 6000, '#malus .cx-stage');
    await home.waitForTimeout(1500);
    const homeRoll = await overflowX(home);
    await waitState(home, 'reveal', 14000, '#malus .cx-stage');
    await home.waitForTimeout(300);
    const demoGate = await underGate(home, '#malus .cx-stage');
    result.homePhone = {
      roll: homeRoll, reveal: await overflowX(home), gate: demoGate,
      writes: home.requests.slice(before).filter((r) => !r.startsWith('GET ') && !r.includes('/api/presence')),
      mode: await home.evaluate(() => document.querySelector('#malus .cx-stage').dataset.mode),
    };
    // 3 ter. Le choix de la sorte (un habillage par sorte) et l'aperçu d'une épique, toujours sans écrire
    const skins = {};
    for (const kind of await home.evaluate(() => Array.from(document.querySelectorAll('#malus .cx-stage [data-cx-kind]')).map((b) => b.dataset.cxKind))) {
      await home.click(`#malus .cx-stage [data-cx-kind="${kind}"]`);
      skins[kind] = await home.evaluate(() => {
        const s = document.querySelector('#malus .cx-stage');
        return {
          kind: s.dataset.kind, state: s.dataset.state, skin: s.querySelector('.cx-crate svg').dataset.skin,
          pressed: Array.from(s.querySelectorAll('[data-cx-kind][aria-pressed="true"]')).map((b) => b.dataset.cxKind),
          picked: Array.from(document.querySelectorAll('#malus .cx-kind.is-picked')).map((li) => li.dataset.kind),
        };
      });
    }
    result.homePicker = { skins, overflow: await overflowX(home), epic: null };
    if (await home.$('#malus .cx-stage [data-cx-action="epic"]')) {
      await home.click('#malus .cx-stage [data-cx-kind="monument"]');
      await home.click('#malus .cx-stage [data-cx-action="epic"]');
      await waitState(home, 'reveal', 15000, '#malus .cx-stage');
      await home.waitForTimeout(300);
      result.homePicker.epic = await home.evaluate(() => {
        const s = document.querySelector('#malus .cx-stage');
        return {
          kind: s.dataset.kind, rarity: s.dataset.rarity, prize: !!s.querySelector('.cx-prize.is-epique'),
          stamp: s.querySelector('.cx-stamp').textContent, pulse: !!s.querySelector('.cx-pulse'),
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
      });
      result.homePicker.epic.gate = await underGate(home, '#malus .cx-stage');
    }
    result.homePicker.writes = home.requests.slice(before).filter((r) => !r.startsWith('GET ') && !r.includes('/api/presence'));
    await home.context().close();

    // 4. Accueil projeté : la légendaire de démo tient dans sa scène
    result.present = await Promise.all([[1920, 1080], [1366, 768]].map(async ([width, height]) => {
      const page = await newPage({ width, height, path: '/?presentation=1' });
      await page.waitForSelector('#malus .cx-demo .cx-legend-btn', { timeout: 15000 });
      await page.evaluate(() => document.querySelector('#malus .cx-demo').scrollIntoView({ block: 'start' }));
      await page.click('#malus .cx-demo .cx-legend-btn');
      await waitState(page, 'reveal', 15000, '#malus .cx-stage');
      await page.waitForTimeout(400);
      const fit = await page.evaluate(() => {
        const stage = document.querySelector('#malus .cx-stage');
        const prize = stage.querySelector('.cx-prize').getBoundingClientRect();
        const box = stage.getBoundingClientRect();
        return {
          scrollHeight: stage.scrollHeight, clientHeight: stage.clientHeight,
          prizeInside: prize.top >= box.top - 1 && prize.bottom <= box.bottom + 1,
          legendary: !!stage.querySelector('.cx-prize.is-legendaire'),
          present: document.body.classList.contains('is-present'),
        };
      });
      const gate = await underGate(page, '#malus .cx-stage');
      await page.context().close();
      return Object.assign({ width, height, gate }, fit);
    }));

    result.errors = errors;
    out(result);
  } finally {
    await browser.close();
  }
}

main().catch((e) => { console.error(e && e.stack ? e.stack : String(e)); process.exit(1); });
