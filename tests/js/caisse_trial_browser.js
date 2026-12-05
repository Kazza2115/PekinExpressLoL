// Harnais navigateur pour tests/test_caisse_browser.py : la caisse d'essai dans Chromium (Playwright),
// sur une course dont l'étape 1 est EN COURS (aucune vraie caisse due).
//  1. /caisse : un spectateur au bureau (1366×768), un spectateur au téléphone (390×844), l'organisateur
//     (1366×768) et son téléphone (390×844, organisateur aussi, en mouvement réduit comme beaucoup
//     d'iPhone) ; deux spectateurs dont le relevé des événements est coupé au moment de l'essai ;
//  2. l'organisateur choisit « Caisse de la revanche » et lance une caisse d'essai (double clic) : une
//     seule requête, bouton « Ça roule… » ; chaque écran joue l'essai (mode « Essai », bandeau, « ESSAI »
//     sur la caisse, aucun duo), tous partent au départ commun et s'arrêtent EN MÊME TEMPS sous le
//     portique sur la fiche tirée par le serveur ;
//  3. verdict « Essai · rien n'est gagné » ; tournée, mains, journal, compteurs et GET /api/crates
//     inchangés ; puis la scène revient à l'attente ;
//  4. pas d'essai fantôme : ni chez un spectateur arrivé après, ni chez celui dont le relevé revient
//     après la fin du tapis ; celui dont le relevé revient tôt rattrape l'essai (même révélation) ;
//  5. le bouton revient à la fin commune de l'essai (`ends_at`), mouvement réduit compris, et un essai
//     lancé à cet instant depuis le téléphone est accepté (pas de 409).
// Sortie : un JSON sur stdout ; { skip: raison } si Playwright ou Chromium manquent. Avec un 3e argument
// (dossier), des captures des écrans 1366 et 390 pendant et après l'essai y sont enregistrées.
// Usage : node caisse_trial_browser.js <url de base> <mot de passe admin> [dossier des captures]
'use strict';

function out(data) { process.stdout.write(JSON.stringify(data) + '\n'); }

async function main() {
  const [base, password, shots] = process.argv.slice(2);
  if (!base || !password) { console.error('usage: node caisse_trial_browser.js <url> <mot de passe> [captures]'); process.exit(2); }
  let chromium;
  try { ({ chromium } = require('playwright')); } catch (e) { out({ skip: 'playwright introuvable' }); return; }
  let browser;
  try { browser = await chromium.launch(); } catch (e) { out({ skip: `chromium indisponible : ${String(e.message).split('\n')[0]}` }); return; }
  const errors = [];
  async function newPage({ width = 1366, height = 768, admin = false, reduced = false } = {}) {
    const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1, reducedMotion: reduced ? 'reduce' : 'no-preference' });
    await ctx.route(/^https?:\/\/(?!127\.0\.0\.1)/, (r) => r.abort()); // rien hors de la machine
    if (admin) await ctx.addInitScript((pw) => { try { sessionStorage.setItem('pekin_admin_password', pw); } catch (e) { /* rien */ } }, password);
    const page = await ctx.newPage();
    page.requests = [];
    page.on('pageerror', (e) => errors.push(`${width}: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/ERR_FAILED|net::/.test(m.text())) errors.push(`${width}: ${m.text()}`); });
    page.on('request', (r) => page.requests.push(`${r.method()} ${new URL(r.url()).pathname}`));
    // Relevé des événements coupé à la demande (réseau perdu, onglet en veille)
    page.cutEvents = false;
    await page.route('**/api/events/recent**', (r) => (page.cutEvents ? r.abort() : r.continue()));
    await page.goto(`${base}/caisse`, { waitUntil: 'load' });
    // Journal des états de la scène (même horloge pour toutes les pages : cette machine)
    await page.evaluate(() => {
      const s = document.querySelector('.cx-stage');
      window.__cx = [{ t: Date.now(), state: s.dataset.state, mode: s.dataset.mode }];
      new MutationObserver(() => {
        const last = window.__cx[window.__cx.length - 1];
        if (last.state !== s.dataset.state || last.mode !== s.dataset.mode) window.__cx.push({ t: Date.now(), state: s.dataset.state, mode: s.dataset.mode });
      }).observe(s, { attributes: true, attributeFilter: ['data-state', 'data-mode'] });
    });
    await page.waitForFunction(() => window.App && window.App.connected, null, { timeout: 15000 });
    return page;
  }
  const journal = (page) => page.evaluate(() => window.__cx);
  const revealAt = (log, mode = 'trial') => (log.find((e) => e.state === 'reveal' && e.mode === mode) || {}).t || null;
  // Le bouton d'essai : quand il redevient actif (horloge de cette machine)
  const watchButton = (page, sel) => page.evaluate((s) => new Promise((resolve) => {
    const tick = () => {
      const b = document.querySelector(s);
      if (b && !b.disabled) resolve(Date.now()); else setTimeout(tick, 20);
    };
    tick();
  }), sel);
  const stage = (page) => page.evaluate(() => {
    const s = document.querySelector('.cx-stage');
    const band = s.querySelector('.cx-band');
    return {
      state: s.dataset.state, mode: s.dataset.mode, kind: s.dataset.kind,
      chip: s.querySelector('.cx-mode').textContent,
      band: band && !band.hidden ? band.textContent.trim() : null,
      label: (s.querySelector('.cx-crate .cx-label-no') || {}).textContent || null,
      stamp: !!s.querySelector('.cx-crate .cx-trial-stamp'),
      kicker: s.querySelector('.cx-cap-kicker').textContent,
      title: s.querySelector('.cx-cap-title').textContent,
      verdict: (s.querySelector('.cx-verdict') || {}).textContent || null,
      verdictSub: (s.querySelector('.cx-verdict-sub') || {}).textContent || null,
      prize: (s.querySelector('.cx-prize-name') || {}).textContent || null,
      dashed: getComputedStyle(s).borderTopStyle,
      accent: getComputedStyle(s).borderTopColor,
      stampStroke: (s.querySelector('.cx-crate .cx-trial-stamp rect') || { getAttribute: () => null }).getAttribute('stroke'),
    };
  });
  // Ce qui ne doit pas bouger : la tournée, les mains, le journal, les chances (compteur de légendaires)
  const board = (page) => page.evaluate(async () => {
    const text = (sel) => ((document.querySelector(sel) || {}).textContent || '').replace(/\s+/g, ' ').trim();
    const api = await (await fetch('/api/crates', { cache: 'no-store' })).json();
    delete api.now;
    return {
      round: text('#cx-round'), hands: text('#cx-hands'), log: text('#cx-log'), odds: text('#cx-odds'),
      status: text('#cx-status'), api: JSON.stringify(api),
    };
  });
  const underGate = (page) => page.evaluate(() => {
    const s = document.querySelector('.cx-stage');
    const win = s.querySelector('.cx-window').getBoundingClientRect();
    const marker = s.querySelector('.cx-marker').getBoundingClientRect();
    const cx = win.left + win.width / 2;
    const tile = Array.from(s.querySelectorAll('.cx-track .cx-tile')).find((el) => {
      const r = el.getBoundingClientRect();
      return r.left <= cx && r.right >= cx;
    });
    return {
      index: tile ? tile.dataset.index : null, key: tile ? tile.dataset.key : null,
      winner: !!(tile && tile.classList.contains('is-winner')),
      markerCenter: Math.round(marker.left + marker.width / 2), windowCenter: Math.round(cx),
    };
  });
  const overflowX = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const waitStage = (page, fn, arg, timeout) => page.waitForFunction(fn, arg, { timeout });
  const shot = async (page, name) => {
    if (!shots) return;
    await page.screenshot({ path: `${shots}/${name}.png`, fullPage: false });
  };

  try {
    const result = {};
    const specDesk = await newPage();
    const specPhone = await newPage({ width: 390, height: 844 });
    const org = await newPage({ admin: true });
    const orgPhone = await newPage({ width: 390, height: 844, admin: true, reduced: true });
    const cutLong = await newPage(); // relevé coupé pendant tout le tapis : ne doit jamais jouer l'essai
    const cutShort = await newPage(); // relevé coupé 6 s : rattrape l'essai en cours, en plein tapis
    const trialBtn = '.cx-stage [data-cx-action="trial"]';
    await org.waitForSelector(`${trialBtn}:not([disabled])`, { timeout: 15000 });
    await orgPhone.waitForSelector(`${trialBtn}:not([disabled])`, { timeout: 15000 });
    result.teams = await specDesk.evaluate(() => Array.from(document.querySelectorAll('#cx-hands .cx-hand-name')).map((el) => el.textContent));
    // Spectateurs : aucune commande d'organisateur
    result.spectatorButtons = await specDesk.evaluate(() => document.querySelectorAll('[data-cx-action="trial"], #cx-trial-kind').length);
    result.options = await org.evaluate(() => Array.from(document.querySelectorAll('#cx-trial-kind option')).map((o) => o.value));
    result.idle = { desk: await stage(specDesk), phone: await stage(specPhone) };
    const before = { desk: await board(specDesk), phone: await board(specPhone) };

    // 2. L'organisateur choisit la caisse de la revanche et lance l'essai (double clic)
    cutLong.cutEvents = true;
    cutShort.cutEvents = true;
    await org.selectOption('#cx-trial-kind', 'revanche');
    const [resp] = await Promise.all([
      org.waitForResponse((r) => r.url().includes('/api/admin/crates/trial') && r.request().method() === 'POST'),
      org.click(trialBtn),
    ]);
    await org.click(trialBtn, { force: true, timeout: 2000 }).catch(() => {}); // second clic : bouton désactivé
    const trial = await resp.json();
    const t0 = Date.now();
    result.server = {
      status: resp.status(), trial: trial.trial, id: trial.crate.id, kind: trial.crate.kind, team: trial.crate.team,
      number: trial.crate.number, card_key: trial.crate.card_key, rarity: trial.crate.rarity, reel56: trial.crate.reel[56],
      opened_at: Date.parse(trial.crate.opened_at), starts_at: Date.parse(trial.crate.starts_at), ends_at: Date.parse(trial.crate.ends_at),
    };
    // Attente du départ commun : la caisse ESSAI est déjà là chez l'organisateur
    await waitStage(org, () => document.querySelector('.cx-stage').dataset.mode === 'trial', null, 5000);
    result.orgWaiting = await stage(org);
    const orgReadyAt = watchButton(org, trialBtn);
    setTimeout(() => { cutShort.cutEvents = false; cutShort.evaluate(() => window.App.pollNow()).catch(() => {}); }, 6000);
    const cutLongBack = (async () => {
      await cutLong.waitForTimeout(Math.max(0, result.server.starts_at + 10200 + 1800 - Date.now()));
      cutLong.cutEvents = false;
      await cutLong.evaluate(() => window.App.pollNow());
      await cutLong.waitForTimeout(3000);
      return { log: await journal(cutLong), stage: await stage(cutLong) };
    })();
    result.orgBusy = await org.evaluate((sel) => {
      const b = document.querySelector(sel);
      return { disabled: !!(b && b.disabled), text: b ? b.textContent : null };
    }, trialBtn);
    await waitStage(specDesk, () => document.querySelector('.cx-stage').dataset.mode === 'trial', null, 9000);
    result.startedAfter = Date.now() - t0;
    await waitStage(specPhone, () => document.querySelector('.cx-stage').dataset.mode === 'trial', null, 9000);
    await waitStage(orgPhone, () => document.querySelector('.cx-stage').dataset.mode === 'trial', null, 9000);
    const phoneReadyAt = watchButton(orgPhone, trialBtn);
    result.intro = await stage(specDesk);
    result.orgPhoneBusy = await orgPhone.evaluate((sel) => {
      const b = document.querySelector(sel);
      return { disabled: !!(b && b.disabled), text: b ? b.textContent : null };
    }, trialBtn);
    await waitStage(specDesk, () => document.querySelector('.cx-stage').dataset.state === 'roll', null, 8000);
    await waitStage(specPhone, () => document.querySelector('.cx-stage').dataset.state === 'roll', null, 8000);
    await specDesk.waitForTimeout(1200);
    result.rolling = { desk: await stage(specDesk), board: await board(specDesk), phoneOverflow: await overflowX(specPhone) };
    await Promise.all([shot(specDesk, 'spectateur-1366-pendant'), shot(specPhone, 'spectateur-390-pendant'),
      shot(org, 'organisateur-1366-pendant'), shot(orgPhone, 'organisateur-390-pendant')]);

    // 3. Révélation : même fiche partout, sous le portique ; rien d'autre ne bouge
    for (const page of [specDesk, specPhone, org, orgPhone]) {
      await waitStage(page, () => document.querySelector('.cx-stage').dataset.state === 'reveal', null, 16000);
    }
    await waitStage(cutShort, () => document.querySelector('.cx-stage').dataset.state === 'reveal', null, 16000);
    result.revealAfter = Date.now() - t0;
    // Révélation au même instant partout (départ commun ; la page en retard est entrée dans le tapis)
    const logs = { desk: await journal(specDesk), phone: await journal(specPhone), org: await journal(org), cutShort: await journal(cutShort), orgPhone: await journal(orgPhone) };
    result.sync = {
      reveal: Object.fromEntries(Object.entries(logs).map(([k, log]) => [k, revealAt(log) === null ? null : revealAt(log) - result.server.starts_at])),
      // Premier état animé (intro ou tapis) après le départ commun, et celui de la page en retard
      start: Object.fromEntries(Object.entries(logs).map(([k, log]) => {
        const first = log.find((e) => e.mode === 'trial' && e.state !== 'idle');
        return [k, first ? { at: first.t - result.server.starts_at, state: first.state } : null];
      })),
      orgIdleBeforeStart: logs.org.some((e) => e.mode === 'trial' && e.state === 'idle' && e.t < result.server.starts_at),
    };
    await specDesk.waitForTimeout(500);
    result.gates = {
      desk: await underGate(specDesk), phone: await underGate(specPhone), org: await underGate(org), orgPhone: await underGate(orgPhone),
      cutShort: await underGate(cutShort),
    };
    result.reveal = { desk: await stage(specDesk), phone: await stage(specPhone), org: await stage(org) };
    result.phoneOverflow = await overflowX(specPhone);
    await Promise.all([shot(specDesk, 'spectateur-1366-apres'), shot(specPhone, 'spectateur-390-apres'),
      shot(org, 'organisateur-1366-apres'), shot(orgPhone, 'organisateur-390-apres')]);
    const after = { desk: await board(specDesk), phone: await board(specPhone) };
    result.unchanged = {
      desk: Object.keys(before.desk).filter((k) => k !== 'status' && before.desk[k] !== after.desk[k]),
      phone: Object.keys(before.phone).filter((k) => k !== 'status' && before.phone[k] !== after.phone[k]),
    };
    result.trialRequests = org.requests.filter((r) => r === 'POST /api/admin/crates/trial').length;
    result.writes = [specDesk, specPhone, cutLong, cutShort].map((p) => p.requests.filter((r) => !r.startsWith('GET ') && !r.includes('/api/presence')));

    // 4. Un spectateur arrivé après l'essai : pas d'essai fantôme (ni maintenant, ni au relevé suivant)
    const late = await newPage();
    await late.waitForTimeout(6500);
    result.late = await stage(late);

    // Fin du maintien : la scène revient à l'attente, le bouton de l'organisateur revient
    await waitStage(specDesk, () => {
      const s = document.querySelector('.cx-stage');
      return s.dataset.state === 'idle' && s.dataset.mode === 'live';
    }, null, 16000);
    result.backToIdle = { desk: await stage(specDesk), board: await board(specDesk) };
    result.cutLong = await cutLongBack;
    await org.waitForSelector(`${trialBtn}:not([disabled])`, { timeout: 15000 });
    result.orgReady = await org.evaluate((sel) => document.querySelector(sel).textContent, trialBtn);

    // 5. Le bouton revient à la fin commune (heure du serveur), même en mouvement réduit (téléphone) :
    //    un essai lancé à cet instant depuis le téléphone est accepté
    const phoneAt = await phoneReadyAt;
    result.ready = { org: (await orgReadyAt) - result.server.ends_at, phone: phoneAt - result.server.ends_at };
    result.phoneReveal = revealAt(await journal(orgPhone)) - result.server.starts_at;
    const [resp2] = await Promise.all([
      orgPhone.waitForResponse((r) => r.url().includes('/api/admin/crates/trial') && r.request().method() === 'POST'),
      orgPhone.click(trialBtn),
    ]);
    const second = await resp2.json();
    result.second = { status: resp2.status(), card_key: second.crate && second.crate.card_key, sinceReady: Date.now() - phoneAt };
    // Le second essai passe partout, sur sa propre fiche
    const marks = (await journal(specDesk)).length;
    await waitStage(specDesk, (n) => window.__cx.slice(n).some((e) => e.mode === 'trial' && e.state === 'reveal'), marks, 25000);
    await specDesk.waitForTimeout(300);
    result.second.gate = await underGate(specDesk);
    result.second.orgBusy = await org.evaluate((sel) => document.querySelector(sel).disabled, trialBtn);
    await Promise.all([specDesk, specPhone, org, orgPhone, late, cutLong, cutShort].map((p) => p.context().close()));

    result.errors = errors;
    out(result);
  } finally {
    await browser.close();
  }
}

main().catch((e) => { console.error(e && e.stack ? e.stack : String(e)); process.exit(1); });
