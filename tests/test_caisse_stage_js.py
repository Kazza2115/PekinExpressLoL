"""La scène de la caisse (caisse-stage.js) sans navigateur (node) : chronologie des phases, position du
tapis (départ, ralentissement monotone, arrêt sous le portique sur la tuile tirée, quels que soient la
taille des tuiles, de la fenêtre et le décalage d'arrêt), tirages de démonstration (même algorithme que
le serveur : tapis de 64, gagnante en 56, pas de voisines identiques, fréquences conformes aux chances
du catalogue) et format des pourcentages."""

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
    assert out["timing"] == malus.CRATE_TIMING_MS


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
        forced = demo["forced"]
        assert forced["rarity"] == malus.RARITY_LEGENDARY and forced["winner"] == forced["card_key"] == "voyage_organise"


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
    assert garantie == {"note": "★ Dernière caisse de la course et aucune légendaire sortie : la légendaire est garantie !", "gold": True}
    assert plafond == {"note": "★ Les 3 légendaires sont sorties : leur part passe aux rares", "gold": False}
    assert une == {"note": "★ La légendaire est déjà tirée par ce duo : sa part passe aux rares", "gold": False}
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
