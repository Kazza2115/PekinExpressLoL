// Harnais navigateur pour tests/test_roue_browser.py : la roue des duos (/roue) ne laisse rien
// voir des bans ni des préférences.
//  - spectateur : aucune réponse réseau ni aucun élément de la page ne contient de choix ;
//  - organisateur connecté, volet « Bans et préférences » fermé : la page ne charge que l'état du
//    lancement, le tableau est vide ; ouvert : le tableau est chargé ; refermé : il est vidé ;
//  - pendant un tour (spectateur) : parts égales, pas de pourcentage, la roue s'arrête dans la
//    part du partenaire tiré par le serveur ;
//  - après un tirage instantané qui réunit un duo banni : « Ban bravé » dans le volet ouvert
//    seulement (jamais côté spectateur).
// Sortie : un JSON sur stdout ; { skip: raison } si Playwright ou Chromium manquent.
// Usage : node roue_secret_browser.js <url du site> <mot de passe organisateur>
'use strict';

function out(data) { process.stdout.write(JSON.stringify(data) + '\n'); }

const SECRET_MARKERS = ['ban_player_id', 'pref_player_id', 'bans_braved', 'banned_with_ids', 'preferred_by_ids', 'bravé'];

async function main() {
  const [base, password] = process.argv.slice(2);
  if (!base || !password) { console.error('usage: node roue_secret_browser.js <url> <mot de passe>'); process.exit(2); }
  let chromium;
  try { ({ chromium } = require('playwright')); } catch (e) { out({ skip: 'playwright introuvable' }); return; }
  let browser;
  try { browser = await chromium.launch(); } catch (e) { out({ skip: `chromium indisponible : ${String(e.message).split('\n')[0]}` }); return; }
  const errors = [];
  const api = async (method, path, body) => {
    const res = await fetch(`${base}${path}`, {
      method, headers: { 'Content-Type': 'application/json', 'X-Admin-Password': password },
      body: method === 'GET' ? undefined : JSON.stringify(body || {}),
    });
    return { status: res.status, data: await res.json().catch(() => null) };
  };

  /* Une page qui garde le texte de chaque réponse /api/* (hors flux d'événements). */
  async function openPage(label, options) {
    const context = await browser.newContext(Object.assign({ viewport: { width: 1366, height: 900 }, deviceScaleFactor: 1 }, options || {}));
    const page = await context.newPage();
    const responses = [];
    page.on('pageerror', (e) => errors.push(`${label}: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/ERR_FAILED|net::/.test(m.text())) errors.push(`${label}: ${m.text()}`); });
    page.on('response', async (r) => {
      const url = r.url();
      if (!url.includes('/api/') || url.includes('/api/events')) return;
      try { responses.push({ path: new URL(url).pathname, body: await r.text() }); } catch (e) { /* corps indisponible */ }
    });
    await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (r) => r.abort()); // rien hors de la machine
    await page.goto(`${base}/roue`, { waitUntil: 'networkidle' });
    return { page, responses, context };
  }

  const leaks = (responses) => responses.filter((r) => SECRET_MARKERS.some((m) => r.body.includes(m))).map((r) => r.path);
  /* Ce que la page contient (DOM entier) : des listes de choix ? un « ban bravé » ? */
  const domProbe = (page) => page.evaluate(() => ({
    selects: document.querySelectorAll('select[data-field]').length,
    draftHtml: document.getElementById('roue-draft').innerHTML,
    bravedHtml: document.getElementById('roue-braved').innerHTML,
    bravedHidden: document.getElementById('roue-braved').hidden,
    secretOpen: document.getElementById('roue-secret').open,
    braveText: document.documentElement.outerHTML.includes('bravé'),
    shareLabels: document.querySelectorAll('.roue-share').length,
  }));

  try {
    const spectator = await openPage('spectateur');
    const org = await openPage('organisateur', { reducedMotion: 'reduce' });
    const { page } = org;

    // Connexion de l'organisateur : volet secret fermé, seul l'état du lancement est chargé
    await page.fill('#roue-pw', password);
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/api/admin/wheel/status')),
      page.click('#roue-gate-submit'),
    ]);
    await page.waitForTimeout(400);
    const closed = await domProbe(page);
    const draftCallsClosed = org.responses.filter((r) => r.path === '/api/admin/draft').length;
    const startEnabled = await page.evaluate(() => !document.getElementById('roue-btn-start').disabled);

    // Volet ouvert : le tableau des choix arrive
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/admin/draft')),
      page.click('#roue-secret > summary'),
    ]);
    await page.waitForSelector('select[data-field="ban"]');
    const opened = await domProbe(page);
    const chosen = await page.evaluate(() => Array.from(document.querySelectorAll('select[data-field]')).filter((s) => s.value).length);

    // Volet refermé : plus rien
    await page.click('#roue-secret > summary');
    await page.waitForTimeout(200);
    const reclosed = await domProbe(page);

    // Un tour, côté spectateur : parts égales et arrêt dans la part du partenaire tiré
    await page.click('#roue-btn-start');
    await spectator.page.waitForFunction(() => document.querySelectorAll('#roue-rotor .roue-slice').length > 1);
    const spin = await api('POST', '/api/admin/wheel/spin', { index: 1 });
    await spectator.page.waitForFunction(() => /fait tourner la roue/.test(document.getElementById('roue-chooser').textContent));
    await spectator.page.waitForTimeout(1200);
    const midSpin = await spectator.page.evaluate(() => {
      const paths = Array.from(document.querySelectorAll('#roue-rotor .roue-slice path'));
      const angle = (x, y) => ((Math.atan2(x, -y) * 180) / Math.PI + 360) % 360;
      const spans = paths.map((p) => {
        const nums = p.getAttribute('d').match(/-?\d+(\.\d+)?/g).map(Number); // M0 0 L x0 y0 A R R 0 f 1 x1 y1
        const a0 = angle(nums[2], nums[3]);
        const a1 = angle(nums[nums.length - 2], nums[nums.length - 1]);
        return ((a1 - a0) + 360) % 360;
      });
      return { slices: paths.length, spans, rotation: document.getElementById('roue-rotor').getAttribute('transform') };
    });
    await spectator.page.waitForFunction(() => document.querySelector('#roue-rotor .roue-slice.is-winner'), null, { timeout: 15000 });
    const landing = await spectator.page.evaluate(() => {
      const rotor = document.getElementById('roue-rotor');
      const rotation = parseFloat((rotor.getAttribute('transform').match(/rotate\((-?[\d.]+)\)/) || [0, 0])[1]);
      const slices = Array.from(rotor.querySelectorAll('.roue-slice'));
      const n = slices.length;
      const winner = slices.findIndex((g) => g.classList.contains('is-winner'));
      const pointer = (((-rotation) % 360) + 360) % 360; // l'aiguille (en haut) dans le repère de la roue
      return { winnerId: Number(slices[winner].dataset.player), inside: pointer >= (winner * 360) / n && pointer <= ((winner + 1) * 360) / n };
    });

    // L'organisateur n'a toujours rien chargé de secret (volet fermé)
    const orgAfterSpin = await domProbe(page);

    // Roue annulée, puis tirages instantanés jusqu'à réunir un duo banni
    await api('POST', '/api/admin/wheel/cancel');
    let braved = [];
    for (let i = 0; i < 40 && !braved.length; i += 1) {
      await api('POST', '/api/admin/draw');
      braved = (await api('GET', '/api/admin/draft')).data.bans_braved || [];
    }
    await page.waitForTimeout(600);
    const orgClosedAfterDraw = await domProbe(page);
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/api/admin/draft')),
      page.click('#roue-secret > summary'),
    ]);
    await page.waitForSelector('#roue-braved:not([hidden])');
    const orgBraved = await domProbe(page);
    const bravedText = await page.evaluate(() => document.getElementById('roue-braved').textContent);
    await page.click('#roue-secret > summary');
    await page.waitForTimeout(200);
    const orgReclosedAfterDraw = await domProbe(page);
    await spectator.page.waitForTimeout(400);
    const spectatorEnd = await domProbe(spectator.page);

    out({
      closed, draftCallsClosed, startEnabled, opened, chosen, reclosed,
      spin: { status: spin.status, partner: spin.data && spin.data.partner_id, shares: spin.data && spin.data.options.map((o) => o.share) },
      midSpin, landing, orgAfterSpin,
      braved: braved.length, orgClosedAfterDraw, orgBraved, bravedText, orgReclosedAfterDraw, spectatorEnd,
      spectatorLeaks: leaks(spectator.responses),
      spectatorPaths: [...new Set(spectator.responses.map((r) => r.path))],
      orgClosedLeaks: leaks(org.responses.filter((r) => r.path !== '/api/admin/draft' && !r.path.startsWith('/api/admin/draft/'))),
      errors,
    });
  } finally {
    await browser.close();
  }
}

main().catch((e) => { console.error(e && e.stack ? e.stack : String(e)); process.exit(1); });
