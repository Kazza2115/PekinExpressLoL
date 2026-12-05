// Harnais navigateur pour tests/test_home_browser.py : ouvre l'accueil « race » dans Chromium
// (Playwright) en mode présentation et rapporte la navigation :
//  - chaque appui sur Page suivante (défilement doux) : position, arrêts posés (sections, roue, caisse de
//    démo, grille et légendaire des fiches) ;
//  - deux appuis rapprochés (pendant le défilement) ;
//  - Page précédente depuis le bas ;
//  - un clic sur une pastille du sommaire (pastille active, section à sa place) ;
//  - « P » tapé dans un champ (aucune bascule), puis hors champ (bascule).
// Sortie : un JSON sur stdout ; { skip: raison } si Playwright ou Chromium manquent.
// Usage : node home_nav_browser.js <url de l'accueil> [largeur] [hauteur]
'use strict';

function out(data) { process.stdout.write(JSON.stringify(data) + '\n'); }

async function main() {
  const [url, width = '1366', height = '768'] = process.argv.slice(2);
  if (!url) { console.error('usage: node home_nav_browser.js <url> [largeur] [hauteur]'); process.exit(2); }
  let chromium;
  try { ({ chromium } = require('playwright')); } catch (e) { out({ skip: 'playwright introuvable' }); return; }
  let browser;
  try { browser = await chromium.launch(); } catch (e) { out({ skip: `chromium indisponible : ${String(e.message).split('\n')[0]}` }); return; }
  try {
    const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('console', (m) => { if (m.type() === 'error' && !/ERR_FAILED|net::/.test(m.text())) errors.push(m.text()); });
    await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (r) => r.abort()); // rien hors de la machine
    await page.goto(`${url}?presentation=1`, { waitUntil: 'networkidle' });
    await page.waitForSelector('#pe-toc-links a[data-target]:not([hidden])');
    await page.waitForTimeout(400);

    // Fin d'un défilement : la position ne bouge plus pendant 300 ms
    async function settle() {
      let last = -1;
      let still = 0;
      for (let i = 0; i < 40 && still < 3; i++) {
        await page.waitForTimeout(100);
        const y = await page.evaluate(() => Math.round(window.scrollY));
        still = y === last ? still + 1 : 0;
        last = y;
      }
      return last;
    }
    // Arrêts de Page suivante (mêmes sélecteurs que home.js) posés à leur place, à 16 px près
    const probe = () => page.evaluate(() => {
      const px = (v) => parseFloat(v) || 0;
      const pad = px(getComputedStyle(document.documentElement).scrollPaddingTop);
      const shown = (el) => !el.hidden && getComputedStyle(el).display !== 'none' && el.getClientRects().length > 0;
      const els = [...document.querySelectorAll('#pe-home .pe-hero, #pe-home .pe-section, #roue .roue-layout, #malus .cx-demo, #malus .mc-grid, #malus .mc-card.is-legendaire')]
        .filter(shown);
      const maxY = document.documentElement.scrollHeight - innerHeight;
      const stops = els.map((el) => {
        const land = pad + px(getComputedStyle(el).scrollMarginTop);
        const top = el.getBoundingClientRect().top;
        return { key: el.id || `${el.parentElement.closest('[id]').id} .${el.classList[0]}`, top: Math.round(top), land: Math.round(land),
          reachable: scrollY + top - land <= maxY - 2 };
      });
      const active = document.querySelector('#pe-toc-links a.is-active');
      return {
        y: Math.round(scrollY), maxY, present: document.body.classList.contains('is-present'),
        active: active ? active.dataset.target : null,
        landed: stops.filter((s) => Math.abs(s.top - s.land) <= 16).map((s) => s.key),
        stops,
      };
    });

    const start = await probe();
    const presses = [];
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press('PageDown');
      await settle();
      const s = await probe();
      presses.push({ y: s.y, landed: s.landed, active: s.active });
      if (i > 0 && presses[i - 1].y === s.y) break; // plus rien à faire défiler (bas de page)
    }
    const bottom = await probe();
    await page.keyboard.press('PageUp');
    const afterUp = await settle();

    // Deux appuis pendant le même défilement doux : on doit arriver où deux appuis séparés mènent
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
    await settle();
    await page.keyboard.press('PageDown');
    await page.waitForTimeout(60);
    await page.keyboard.press('PageDown');
    const doubleY = await settle();

    // Clic sur une pastille du sommaire
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
    await settle();
    await page.click('#pe-toc-links a[data-target="malus"]');
    await settle();
    const afterClick = await probe();

    // « P » dans un champ : on tape, on ne bascule pas ; hors champ, P bascule
    await page.keyboard.press('p');
    await page.waitForTimeout(150);
    const leftWithP = !(await page.evaluate(() => document.body.classList.contains('is-present')));
    await page.evaluate(() => { const d = document.getElementById('pe-org'); if (d) d.open = true; });
    await page.focus('#roue-pw');
    await page.keyboard.type('Pp');
    await page.waitForTimeout(150);
    const typed = await page.evaluate(() => ({
      value: document.getElementById('roue-pw').value,
      present: document.body.classList.contains('is-present'),
    }));
    await page.evaluate(() => document.activeElement.blur());
    await page.keyboard.press('P');
    await page.waitForTimeout(150);
    const backWithP = await page.evaluate(() => document.body.classList.contains('is-present'));

    out({ start, presses, bottom, afterUp, doubleY, afterClick, leftWithP, typed, backWithP, errors });
  } finally {
    await browser.close();
  }
}

main().catch((e) => { console.error(e && e.stack ? e.stack : String(e)); process.exit(1); });
