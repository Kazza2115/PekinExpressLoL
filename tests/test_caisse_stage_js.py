"""La scène de la caisse (caisse-stage.js) sans navigateur (node) : chronologie des phases, position du
tapis (départ, ralentissement monotone, arrêt sous le portique sur la tuile tirée, quels que soient la
taille des tuiles, de la fenêtre et le décalage d'arrêt), tirages de démonstration (même algorithme que
le serveur : tapis de 64, gagnante en 56, pas de voisines identiques, fréquences conformes aux chances
du catalogue, quatre raretés), format des pourcentages, habillage de chaque sorte de caisse, rareté
épique (maintien, chances, aperçu) et aucune légendaire écrite en dur dans le front."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import malus

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "app" / "static" / "js" / "caisse-stage.js"
HARNESS = Path(__file__).with_name("js") / "caisse_stage_harness.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")

DRAWS = 5000
TIMES = [0, 399, 400, 1199, 1200, 1799, 1800, 2149, 2150, 2399, 2400, 9399, 9400, 10199, 10200, 15000]
GEOMETRIES = [
    {"tileW": tile, "gap": gap, "winW": win}
    for tile in (96, 128, 148, 180)
    for gap in (8, 10, 12)
    for win in (334, 700, 1240, 1880)
]
STOPS = [-0.38, -0.2, 0, 0.17, 0.38]
# Une caisse d'essai telle que le serveur la diffuse (heures ISO avec microsecondes) : départ commun 2,5 s
# après le tirage, fin du maintien 2,5 + 10,2 + 4 + 4 = 20,7 s après
TRIAL_CRATE = {
    "id": "essai-0001", "trial": True, "rarity": "commune", "opened_at": "2026-12-05T20:00:00.000000+00:00",
    "starts_at": "2026-12-05T20:00:02.500000+00:00", "ends_at": "2026-12-05T20:00:20.700000+00:00",
}
TRIAL_CLOCK = [100, 2500, 6000, 12699, 12701, 30000]  # heure de la page (serveur), ms après le tirage
# Maintien en cours jusqu'à 10 000 (révélé à 6 000) ; l'ouverture suivante en retard de 8 s ou à l'heure
HOLDS = [
    {"holdUntil": 10000, "revealedAt": 6000, "late": 8000, "trial": False, "catchupMs": 3000, "minHoldMs": 1500},
    {"holdUntil": 10000, "revealedAt": 6000, "late": 8000, "trial": True, "catchupMs": 3000, "minHoldMs": 1500},
    {"holdUntil": 10000, "revealedAt": 6000, "late": 500, "trial": False, "catchupMs": 3000, "minHoldMs": 1500},
    {"holdUntil": 0, "revealedAt": 0, "late": 8000, "trial": True, "catchupMs": 3000, "minHoldMs": 1500},
]


def _keys(rarity: str) -> list[str]:
    return [card["key"] for card in malus.catalogue()["cards"] if card["rarity"] == rarity]


@pytest.fixture(scope="module")
def out() -> dict:
    catalogue = malus.catalogue()
    payload = {
        "malus": catalogue, "times": TIMES, "geometries": GEOMETRIES, "stops": STOPS, "seed": 20261205,
        "draws": DRAWS, "gamesPerDay": 10, "pcts": [8.75, 10, 6, 0.5, 33.333, 100, 0],
        "slugs": ["légendaire", "commune", "rare", '<img src=x onerror="alert(1)">'],
        "trialCrate": TRIAL_CRATE, "trialClock": TRIAL_CLOCK, "holds": HOLDS,
    }
    result = subprocess.run(
        [NODE, str(HARNESS), str(STAGE)], input=json.dumps(payload, sort_keys=True),
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_timing_comes_from_the_catalogue(out: dict):
    # epic_hold_ms : 5000 par défaut si le catalogue ne le donne pas
    assert out["timing"] == {"epic_hold_ms": 5000, **malus.CRATE_TIMING_MS}


def test_phases_follow_the_timeline(out: dict):
    got = {p["at"]: (p["phase"], p["sub"]) for p in out["phases"]}
    assert got[0] == ("intro", "arrive") and got[399] == ("intro", "arrive")
    assert got[400] == ("intro", "shake1") and got[1199] == ("intro", "shake1")
    assert got[1200] == ("intro", "shake2") and got[1799] == ("intro", "shake2")
    assert got[1800] == ("intro", "shake3") and got[2149] == ("intro", "shake3")
    assert got[2150] == ("intro", "burst") and got[2399] == ("intro", "burst")
    assert got[2400][0] == "roll" and got[9399][0] == "roll"
    assert got[9400][0] == "settle" and got[10199][0] == "settle"
    assert got[10200][0] == "reveal" and got[15000][0] == "reveal"


def test_the_strip_stops_under_the_gate_on_the_drawn_tile(out: dict):
    assert len(out["strips"]) == len(GEOMETRIES) * len(STOPS)
    for s in out["strips"]:
        label = (s["geo"], s["stop"])
        # Départ : la tuile 5 sous le portique, pendant toute l'intro
        assert s["atStart"] == pytest.approx(s["startExpected"]) and s["atIntroEnd"] == pytest.approx(s["startExpected"]), label
        # Roulement : toujours vers la gauche (jamais de retour), jusqu'à la tuile 56 décalée
        assert s["monotone"], label
        assert s["atRollEnd"] == pytest.approx(s["rollEndExpected"], abs=1e-6), label
        # Arrêt final : la tuile 56 centrée sous le portique
        assert s["atEnd"] == pytest.approx(s["finalExpected"], abs=1e-6), label
        assert s["final"] == pytest.approx(s["finalExpected"], abs=1e-6), label
        assert s["finalTile"] == 56 and s["rollEndTile"] == 56, label
        # 51 tuiles défilent sous le portique (de la 5e à la 56e), un « tic » chacune
        assert s["changes"] == 51, label


def test_demo_draws_follow_the_catalogue_odds(out: dict):
    kinds = {kind.key: kind for kind in malus.CRATE_KINDS}
    assert set(out["demo"]) == set(kinds)
    for key, demo in out["demo"].items():
        assert demo["bad"] == [], (key, demo["bad"])
        counts = demo["counts"]
        assert sum(counts.values()) == DRAWS
        for rarity, pct in malus.effective_odds(key):
            share = counts.get(rarity, 0) / DRAWS * 100
            # 5000 tirages : un écart de 2,5 points est très improbable (plus de 4 écarts-types)
            assert abs(share - pct) <= 2.5, (key, rarity, share, pct)
            if pct == 0:
                assert counts.get(rarity, 0) == 0, (key, rarity)
        legendaries = _keys(malus.RARITY_LEGENDARY)
        forced = demo["forced"]
        assert forced["rarity"] == malus.RARITY_LEGENDARY and forced["winner"] == forced["card_key"], forced
        assert forced["card_key"] in legendaries
        # « Voir une légendaire » : n'importe laquelle des légendaires du catalogue, pas toujours la même
        assert set(demo["legendKeys"]) == set(legendaries), demo["legendKeys"]
        epics = _keys("épique")
        if epics:  # « Voir une épique »
            epic = demo["epic"]
            assert epic["rarity"] == "épique" and epic["winner"] == epic["card_key"] and epic["card_key"] in epics, epic


def test_demo_draws_never_use_the_heavy_backpack_without_quota(out: dict):
    assert out["noQuota"]["card_key"] != "sac_a_dos_leste"
    assert "sac_a_dos_leste" not in out["noQuota"]["keys"]


def test_card_odds_and_percentages(out: dict):
    assert out["formatPct"] == ["8,75", "10", "6", "0,5", "33,33", "100", "0"]
    quota = {item["key"]: item["pct"] for item in out["cardOdds"]["quota"]}
    assert sum(quota.values()) == pytest.approx(100)
    expected = {key: share * 100 for key, share in malus.crate_card_odds(malus.CRATE_TRAVEL, games_per_day=10)}
    assert quota == pytest.approx(expected)
    no_quota = {item["key"]: item["pct"] for item in out["cardOdds"]["noQuota"]}
    assert no_quota["sac_a_dos_leste"] == 0 and sum(no_quota.values()) == pytest.approx(100)
    assert out["slug"][:3] == ["legendaire", "commune", "rare"]
    assert all(ch.isalnum() or ch == "-" for ch in out["slug"][3])


def test_stage_script_has_no_dom_access_at_load():
    """La scène se charge sans DOM (node) : elle ne touche au document qu'au montage."""
    result = subprocess.run(
        [NODE, "-e", f"global.window = global; require({json.dumps(str(STAGE))}); "
                     "process.stdout.write(Object.keys(window.CaisseStage).sort().join(','))"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    names = set(result.stdout.split(","))
    assert {"mount", "mountAll", "demoCrate", "stripX", "phaseAt", "tileUnder", "trackX", "sound"} <= names



def test_rule_notes_name_the_legendary(out: dict):
    """La mention sous les chances de la caisse suivante dit de quoi elle parle (la ligne « légendaire »
    disparaît des chances quand sa part passe aux rares)."""
    garantie, plafond, une, none, other = out["ruleNote"]
    assert garantie == {"note": "★ Dernière caisse de la course et aucune légendaire sortie : une légendaire est garantie !", "gold": True}
    assert plafond == {"note": "★ Les 3 légendaires de la course sont sorties : leur part passe aux épiques", "gold": False}
    assert une == {"note": "★ Ce duo a déjà tiré une légendaire : leur part passe aux épiques", "gold": False}
    assert none is None and other is None


def test_hand_line_counts_the_overflow_and_the_deadline(out: dict):
    """Main qui déborde : combien de fiches jouer ou défausser, et l'échéance de la règle."""
    assert out["handLine"][:3] == ["Main : 0 fiche sur 2.", "Main : 1 fiche sur 2.", "Main : 2 fiches sur 2."]
    assert out["handLine"][3] == "Main : 3 fiches sur 2, dont 1 à jouer ou défausser au plus tard 1 h avant le départ."
    assert out["handLine"][4] == "Main : 4 fiches sur 2, dont 2 à jouer ou défausser au plus tard 1 h avant le départ."
    assert any("revenir à 2 au plus tard 1 h avant le départ" in rule for rule in malus.RULES["earn"])

def test_trial_texts_caption_and_crate(out: dict):
    """Caisse d'essai : « Essai » au lieu de « En direct », bandeau « ne compte pas », verdict « rien n'est
    gagné », la sorte en titre et jamais de duo ni de numéro, « ESSAI » sur la caisse."""
    trial = out["trial"]
    assert trial["modeLabel"] == "Essai" and set(trial["modes"]) == {"demo", "live", "replay", "trial"}
    texts = trial["texts"]
    assert texts["label"] == "ESSAI" and texts["band"] == "Caisse d’essai · ne compte pas"
    assert texts["verdict"] == "Essai · rien n’est gagné" and "ne bougent pas" in texts["verdictSub"]
    caption = trial["caption"]
    assert caption == {"kicker": "Essai de l’organisateur", "title": "🏮 Caisse de la revanche", "sub": texts["sub"]}
    assert "Duo Rouge" not in json.dumps(caption, ensure_ascii=False) and "7" not in json.dumps(caption)
    assert trial["captionEmpty"]["title"] == "📦 Caisse"
    assert "cx-trial-stamp" in trial["svg"] and ">ESSAI</text>" in trial["svg"] and "REVANCHE" in trial["svg"]
    # Le tampon d'essai est sarcelle : le violet appartient désormais aux épiques
    assert "#5eead4" in trial["svg"] and "#c9a2ff" not in trial["svg"]
    assert "cx-trial-stamp" not in trial["svgReal"] and "ESSAI" not in trial["svgReal"]
    # Apostrophes courbes dans les textes affichés (les espaces insécables : la typographie de la page)
    for text in (*texts.values(), *caption.values()):
        assert "'" not in text, text


def test_trial_timing_common_start_and_no_ghost(out: dict):
    """Toutes les pages calent l'essai sur l'horloge du serveur : départ commun (`starts_at`), fin commune
    (`ends_at`) ; une page en retard entre dans l'animation (retard positif) ; une fois le tapis arrêté
    partout (retard > intro + tapis + arrêt), l'essai est périmé : pas d'essai fantôme."""
    opened = 1796500800000  # 2026-12-05T20:00:00Z
    timing = {t["at"]: t for t in out["trial"]["timing"]}
    for at, t in timing.items():
        assert t["start"] == opened + 2500 and t["end"] == opened + 20700, t
        assert t["late"] == at - 2500
    assert [timing[at]["stale"] for at in TRIAL_CLOCK] == [False, False, False, False, True, True]
    # Sans `starts_at` ni `ends_at` (ancien serveur) : départ au tirage, fin après le tapis et le maintien
    fallback = out["trial"]["fallback"]
    reel = sum(malus.CRATE_TIMING_MS[k] for k in ("intro_ms", "roll_ms", "settle_ms"))
    assert fallback["start"] == opened and fallback["late"] == 0 and fallback["stale"] is False
    assert fallback["end"] == opened + reel + malus.CRATE_TIMING_MS["legendary_hold_ms"]
    assert out["trial"]["empty"]["late"] == 0 and out["trial"]["empty"]["stale"] is False


def test_a_queued_trial_never_shortens_a_reveal(out: dict):
    """Un spectateur en retard raccourcit le maintien pour rattraper une VRAIE caisse (1,5 s de révélation
    au moins), jamais pour un essai : la révélation de la dernière vraie caisse reste entière."""
    real_late, trial_late, real_on_time, nothing = out["holds"]
    assert real_late == 6000 + 1500
    assert trial_late == 10000 and real_on_time == 10000 and nothing == 0


def test_front_wiring_of_the_crates():
    """Toasts globaux (jamais la fiche tirée), présence « devant la caisse », et la page Caisse qui coupe
    ces toasts (sa scène les montre sans rien dévoiler avant le tapis)."""
    from app import presence

    static = ROOT / "app" / "static" / "js"
    app_js = (static / "app.js").read_text(encoding="utf-8")
    assert "caisse: 'devant la caisse'" in app_js and "caisse" in presence.PAGES
    for event in ("crates_ready", "crate_opened"):
        handler = app_js[app_js.index(f"App.onEvent('{event}'"):]
        handler = handler[:handler.index("});")]
        assert f"if (muted('{event}')) return;" in handler and 'href="/caisse"' in handler
        assert "card" not in handler  # le toast ne dit jamais quelle fiche est sortie
    caisse_js = (static / "caisse.js").read_text(encoding="utf-8")
    assert "App.mutedEvents.add('crate_opened')" in caisse_js and "App.mutedEvents.add('crates_ready')" in caisse_js
    # Caisse d'essai : jouée par la page Caisse seulement (aucun toast ailleurs), en mode « trial »,
    # jamais rejouée en retard (essai fantôme) ; la route de l'organisateur
    # (le comportement : test_caisse_browser.py, essai périmé ignoré et départ commun dans Chromium)
    for name in ("app.js", "home.js", "race-ui.js", "race-sections.js"):
        assert not re.search(r"crate_trial", (static / name).read_text(encoding="utf-8")), name
    handler = caisse_js[caisse_js.index("crate_trial: (d) => {"):]
    handler = handler[:handler.index("},\n")]
    assert "trialsSeen" in handler and "trialTiming(c).stale" in handler and "enqueue({ crate: c, trial: true })" in handler
    assert "'/api/admin/crates/trial'" in caisse_js and "mode: 'trial'" in caisse_js


def test_each_crate_kind_has_its_own_skin(out: dict):
    """Une caisse par sorte : bois et sangle (voyage), laque rouge et lanterne (revanche), marbre, colonnes
    et sceau au laurier (monument) ; la même charpente animée (couvercle, fuites de lumière, étiquette) ;
    une sorte inconnue prend la caisse de voyage ; l'étiquette est échappée ; le tampon ESSAI sur toutes."""
    assert out["skinKeys"] == [kind.key for kind in malus.CRATE_KINDS]
    skins = {s["kind"]: s for s in out["skins"]}
    markers = {
        "voyage": ("FRAGILE", "FRET", "EXPRESS", "cx-wood1-3"),
        "revanche": ("cx-lantern", "cx-lacq-3", "REVANCHE", "cx-paper-3"),
        "monument": ("cx-seal", "cx-marble-3", "MONUMENT", "cx-goldh-3"),
    }
    for kind, needles in markers.items():
        svg = skins[kind]["svg"]
        assert f'data-skin="{kind}"' in svg and f'class="cx-skin-{kind}"' in svg, kind
        for needle in needles:
            assert needle in svg, (kind, needle)
        for other, other_needles in markers.items():
            if other != kind:
                assert other_needles[0] not in svg, (kind, other)
        # La charpente commune : animée de la même façon pour toutes les sortes
        for part in ('class="cx-body-g"', 'class="cx-lid"', 'class="cx-leak"', 'class="cx-label-no"', "cx-ribbon"):
            assert part in svg, (kind, part)
        assert svg.index('class="cx-body-g"') < svg.index('class="cx-lid"'), kind  # le couvercle par-dessus
        assert "<b>" not in svg and "&lt;b&gt;N° 009&lt;/b&gt;" in svg, kind
        assert "cx-trial-stamp" not in svg and "ESSAI" not in svg, kind
        trial = skins[kind]["trial"]
        assert "cx-trial-stamp" in trial and ">ESSAI</text>" in trial and "#5eead4" in trial, kind
    assert 'data-skin="voyage"' in skins["inconnue"]["svg"]
    # Des identifiants de dégradés propres à chaque scène (plusieurs scènes sur une page)
    assert "cx-wood1-3" in skins["voyage"]["svg"] and "cx-wood1-4" in skins["voyage"]["trial"]


def test_epic_rarity_hold_odds_and_order(out: dict):
    """Quatre raretés (commune < rare < épique < légendaire) : maintien propre à l'épique, lignes de chances
    « ◆ Épique 10 % », chances de chaque sorte qui font 100, chances par défaut à quatre raretés."""
    rarity = out["rarity"]
    assert rarity["order"] == ["commune", "rare", "épique", "légendaire"]
    timing = {"epic_hold_ms": 5000, **malus.CRATE_TIMING_MS}
    assert rarity["hold"] == {
        "commune": timing["hold_ms"], "rare": timing["hold_ms"], "épique": timing["epic_hold_ms"],
        "légendaire": timing["legendary_hold_ms"], "inconnue": timing["hold_ms"],
    }
    assert rarity["holdNoEpic"] == 5000  # ancien catalogue sans epic_hold_ms
    default = {o["rarity"]: o["pct"] for o in rarity["defaultOdds"]}
    assert default == {"commune": 60, "rare": 24, "épique": 10, "légendaire": 6}
    assert rarity["defaultMini"] == (
        '<li class="is-commune">Commune 60 %</li><li class="is-rare">Rare 24 %</li>'
        '<li class="is-epique">◆ Épique 10 %</li><li class="is-legendaire">★ Légendaire 6 %</li>'
    )
    assert rarity["short"] == ["Voyage", "Revanche", "Monument"]
    for key, demo in out["demo"].items():
        odds = demo["odds"]
        assert sum(o["pct"] for o in odds) == 100, key
        mini = demo["oddsMini"]
        for o in odds:
            if o["pct"] > 0:
                slug = o["rarity"].replace("é", "e")
                assert f'<li class="is-{slug}">' in mini and f'{o["pct"]} %</li>' in mini, (key, o)
            else:
                assert f'is-{o["rarity"].replace("é", "e")}"' not in mini, (key, o)  # 0 % : pas de ligne
    if "épique" in malus.catalogue()["order"]["rarity"]:
        assert '<li class="is-epique">◆ Épique 10 %</li>' in out["demo"]["voyage"]["oddsMini"]


def test_front_never_hard_codes_a_legendary_card():
    """Plusieurs légendaires : le front n'écrit aucune fiche légendaire en dur (tout vient du catalogue)."""
    static = ROOT / "app" / "static"
    legendaries = [card for card in malus.catalogue()["cards"] if card["rarity"] == malus.RARITY_LEGENDARY]
    assert legendaries
    files = [static / "js" / name for name in ("caisse-stage.js", "caisse.js", "home.js")]
    files += [static / "css" / name for name in ("caisse.css", "presentation.css")]
    for path in files:
        text = path.read_text(encoding="utf-8")
        for card in legendaries:
            assert card["key"] not in text and card["name"] not in text, (path.name, card["key"])


def test_epic_rarity_is_styled_everywhere():
    """L'épique a son style partout où une rareté en a un : tapis, tampon, gain, scène révélée, chances,
    tournée, mains, journal, et les fiches du catalogue (accueil, /regles) ; l'essai n'est plus violet."""
    css = (ROOT / "app" / "static" / "css" / "caisse.css").read_text(encoding="utf-8")
    for selector in (
        ".cx-tile.is-epique {", ".cx-stamp.is-epique {", ".cx-prize.is-epique {", '[data-rarity="epique"]',
        ".cx-odds-mini .is-epique", ".cx-odds-bar > .is-epique", ".cx-round-res.is-epique", ".cx-chip.is-epique",
        ".cx-log-item.is-epique", ".cx-pulse", ".cx-spark.is-epique",
    ):
        assert selector in css, selector
    assert "#a855f7" in css and "#c9a2ff" not in css and "185, 140, 245" not in css
    for kind in ("revanche", "monument"):
        assert f'.cx-stage[data-kind="{kind}"]' in css, kind
    reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".cx-pulse" in reduced and ".cx-motes" in reduced and ".cx-mote" in reduced
    pres = (ROOT / "app" / "static" / "css" / "presentation.css").read_text(encoding="utf-8")
    for selector in (".mc-card.is-epique {", ".mc-card.is-epique .mc-name", ".mc-card.is-epique .mc-rarity", ".mc-chip.is-epique"):
        assert selector in pres, selector


def test_trial_border_wins_over_rarity_reveals():
    """Une caisse d'essai qui révèle une épique ou une légendaire garde sa bordure sarcelle
    pointillée : la règle d'essai vient après celles des raretés, avec une spécificité au moins
    égale (bug vu en vrai : une légendaire d'essai prenait la bordure dorée)."""
    css = (ROOT / "app" / "static" / "css" / "caisse.css").read_text(encoding="utf-8")
    rule = '.cx-stage[data-mode="trial"][data-state][data-rarity] {'
    assert rule in css
    position = css.index(rule)
    assert position > css.index('.cx-stage[data-state="reveal"][data-rarity="legendaire"] {')
    assert position > css.index('.cx-stage[data-state="reveal"][data-rarity="epique"] {')
    assert "border-color: var(--cx-trial-line)" in css[position : position + 200]
