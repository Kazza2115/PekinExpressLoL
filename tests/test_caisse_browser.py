"""La caisse Fret Express dans un vrai navigateur (Chromium via Playwright, harnais node) : l'organisateur
ouvre une vraie caisse (API) et, sur deux onglets spectateurs, le tapis s'arrête sous le portique sur la
fiche tirée par le serveur ; mouvement réduit ; aucun défilement horizontal à 390 px (/caisse et démo de
l'accueil, qui n'écrit rien) ; légendaire de démo entière dans sa scène en mode présentation. Caisse
d'essai, l'étape 1 encore en cours : l'organisateur la lance, chaque écran (bureau, téléphone, son
téléphone) joue le même tapis, arrêté sur la même fiche, marqué ESSAI, et rien ne change.

Lance de vrais serveurs (uvicorn, mode démo, bases temporaires). Ignoré sans node, Playwright ou Chromium."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.services import crates, malus

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("js") / "caisse_browser.js"
TRIAL_HARNESS = Path(__file__).with_name("js") / "caisse_trial_browser.js"
PASSWORD = "test-caisse-pw"

pytestmark = pytest.mark.skipif(NODE is None, reason="node introuvable : test navigateur ignoré")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"{base}{path}", method=method, data=json.dumps(body or {}).encode() if method != "GET" else None,
        headers={"Content-Type": "application/json", "X-Admin-Password": PASSWORD},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 — serveur local du test
        return json.loads(response.read() or b"{}")


def _status(base: str, method: str, path: str, body: dict | None = None) -> int:
    try:
        _call(base, method, path, body)
    except urllib.error.HTTPError as exc:
        return exc.code
    return 200


def _plain(text: str | None) -> str:
    """Texte affiché, espaces insécables (typographie française) ramenées à des espaces."""
    return (text or "").replace("\u00a0", " ").replace("\u202f", " ")


@contextmanager
def _server(db: Path, *seed_args: str) -> Iterator[str]:
    """Serveur réel (uvicorn) sur une base de démo construite par `tests.caisse_browser_seed`."""
    port = _free_port()
    seed = subprocess.run(
        [sys.executable, "-m", "tests.caisse_browser_seed", str(db), PASSWORD, *seed_args],
        cwd=ROOT, capture_output=True, text=True, timeout=180, check=False,
    )
    assert seed.returncode == 0, seed.stderr[-2000:]
    env = dict(os.environ)
    env.update({
        "DEMO_MODE": "1", "ADMIN_PASSWORD": PASSWORD, "DATABASE_URL": f"sqlite:///{db}",
        "PEKIN_DISABLE_POLLER": "1", "CHALLENGE_START": "", "CHALLENGE_END": "", "RIOT_API_KEY": "",
        "DISCORD_WEBHOOK_URL": "", "KLIPY_API_KEY": "", "DISCORD_GIF_START": "off",
    })
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                _call(base, "GET", "/api/crates")
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("le serveur de test n'a pas démarré")
                time.sleep(0.2)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def caisse_server(tmp_path_factory: pytest.TempPathFactory):
    """Course commencée il y a 3 soirs, 6 duos, étape 1 jouée et définitive : sa tournée est préparée."""
    with _server(tmp_path_factory.mktemp("caisse") / "caisse.db") as base:
        prepared = _call(base, "POST", "/api/admin/crates/prepare", {"stage_number": 1})
        assert prepared["public"]["round"]["total"] >= 6
        yield base


@pytest.fixture(scope="module")
def trial_server(tmp_path_factory: pytest.TempPathFactory):
    """Course en cours, 6 duos, étape 1 EN COURS (pas terminée) : aucune vraie caisse n'est due."""
    with _server(tmp_path_factory.mktemp("essai") / "essai.db", "live") as base:
        yield base


def test_crate_opening_in_a_real_browser(caisse_server: str):
    result = subprocess.run(
        [NODE, str(HARNESS), caisse_server, PASSWORD], capture_output=True, text=True, timeout=300, check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    if out.get("skip"):
        pytest.skip(out["skip"])
    assert out["errors"] == []
    # Tournée en cours : pas de caisse d'essai (ni bouton, ni route : elle attend la fin de la tournée)
    assert out["trialButtons"] == 0
    assert _status(caisse_server, "POST", "/api/admin/crates/trial", {"kind": "voyage"}) == 409

    # 1. Ouverture en direct : le serveur tire, les deux onglets montrent la même fiche
    server = out["server"]
    assert out["idle"] == {"a": "idle", "b": "idle"}
    assert server["status"] == 200 and server["number"] == 1 and server["reel56"] == server["card_key"]
    assert out["startedAfter"] <= 4000  # relevé rapide pendant une tournée (2 s) + marge
    assert out["rollAfter"] <= 7000
    spoiler = out["spoiler"]
    assert spoiler["pending"] is True and spoiler["leaked"] is False
    for who in ("a", "b", "org"):
        gate = out["gates"][who]
        assert gate["index"] == "56" and gate["winner"] is True, (who, gate)
        # data-rarity : la rareté en classe CSS (sans accent)
        assert gate["key"] == server["card_key"] and gate["rarity"] == server["rarity"].replace("é", "e"), (who, gate)
        assert abs(gate["markerCenter"] - gate["windowCenter"]) <= 2, (who, gate)
    assert out["afterReveal"]["hasChip"] is True and "Ouverture en cours" not in out["afterReveal"]["round"]

    # 2. Mouvement réduit : dévoilée en moins de 2 s, tapis immobile, même fiche
    reduced = out["reduced"]
    assert reduced["state"] == "reveal" and reduced["revealIn"] < 2000, reduced
    assert len(reduced["transforms"]) == 1, reduced["transforms"]
    assert reduced["gate"]["index"] == "56" and reduced["gate"]["key"] == reduced["card_key"]

    # 3. 390 px : aucun défilement horizontal ; la démo n'écrit rien côté serveur
    phone = out["phone"]
    assert phone["roll"] <= 0 and phone["reveal"] <= 0, phone
    assert phone["gate"]["key"] == phone["card_key"]
    home = out["homePhone"]
    assert home["roll"] <= 0 and home["reveal"] <= 0, home
    assert home["writes"] == [] and home["mode"] == "demo"
    assert home["gate"]["index"] == "56" and home["gate"]["winner"] is True
    # Démo : une caisse habillée par sorte (choix dans la barre, sorte surlignée à côté) ; aperçu d'une épique
    picker = out["homePicker"]
    kinds = [kind.key for kind in malus.CRATE_KINDS]
    assert list(picker["skins"]) == kinds
    for kind, skin in picker["skins"].items():
        assert skin == {"kind": kind, "state": "idle", "skin": kind, "pressed": [kind], "picked": [kind]}, skin
    assert picker["overflow"] <= 0 and picker["writes"] == []
    if any(card.rarity == "épique" for card in malus.CARDS):
        epic = picker["epic"]
        assert epic is not None, "bouton « Voir une épique » absent"
        assert epic["kind"] == "monument" and epic["rarity"] == "epique" and epic["prize"] and epic["pulse"], epic
        assert _plain(epic["stamp"]) == "◆ Épique ◆" and epic["overflow"] <= 0, epic
        assert epic["gate"]["rarity"] == "epique" and epic["gate"]["index"] == "56", epic

    # 4. Accueil projeté : la légendaire de démo tient entière dans sa scène
    for fit in out["present"]:
        assert fit["present"] is True and fit["legendary"] is True, fit
        assert fit["scrollHeight"] <= fit["clientHeight"] + 1 and fit["prizeInside"], fit
        assert fit["gate"]["rarity"] == "legendaire" and fit["gate"]["index"] == "56", fit


def test_trial_crate_in_a_real_browser(trial_server: str):
    """L'organisateur lance une caisse d'essai pendant l'étape 1 : tous les écrans jouent le même tapis,
    arrêté sur la même fiche, marqué ESSAI ; tournée, mains, journal et compteurs ne bougent pas ; un
    spectateur arrivé après ne voit aucun essai ; puis la scène revient à l'attente."""
    stages = _call(trial_server, "GET", "/api/race")["stages"]
    assert stages[0]["status"] == "live"  # l'étape 1 n'est pas terminée
    before = _call(trial_server, "GET", "/api/crates")
    result = subprocess.run(
        [NODE, str(TRIAL_HARNESS), trial_server, PASSWORD], capture_output=True, text=True, timeout=300, check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    if out.get("skip"):
        pytest.skip(out["skip"])
    assert out["errors"] == []
    teams = out["teams"]
    assert len(teams) == 6 and out["spectatorButtons"] == 0
    assert out["options"] == ["voyage", "revanche", "monument"]
    assert out["idle"]["desk"]["mode"] == "live" and out["idle"]["desk"]["band"] is None

    # Le serveur tire (la sorte choisie), une seule requête malgré le double clic, bouton « Ça roule… »
    server = out["server"]
    assert server["status"] == 200 and server["trial"] is True and server["kind"] == "revanche"
    assert server["team"] is None and server["number"] is None and server["reel56"] == server["card_key"]
    assert out["trialRequests"] == 1
    assert out["orgBusy"] == {"disabled": True, "text": "Ça roule…"} and out["orgPhoneBusy"]["disabled"] is True
    assert out["startedAfter"] <= 7500  # relevé des événements toutes les 5 s, plus la marge
    # Départ commun fixé par le serveur ; en attendant, la caisse ESSAI chez l'organisateur
    assert server["starts_at"] - server["opened_at"] == crates.TRIAL_LEAD_MS
    waiting = out["orgWaiting"]
    assert waiting["mode"] == "trial" and waiting["state"] == "idle" and waiting["stamp"] is True, waiting
    assert _plain(waiting["band"]) == "🧪 Caisse d’essai · ne compte pas" and waiting["label"] == "ESSAI", waiting

    # Impossible à confondre avec une vraie caisse : mode « Essai », bandeau, « ESSAI » sur la caisse, pas de duo
    for moment in (out["intro"], out["rolling"]["desk"], *out["reveal"].values()):
        assert moment["mode"] == "trial" and moment["chip"] == "Essai" and moment["kind"] == "revanche", moment
        assert _plain(moment["band"]) == "🧪 Caisse d’essai · ne compte pas" and moment["dashed"] == "dashed", moment
        assert moment["label"] == "ESSAI" and moment["stamp"] is True, moment
        # Sarcelle (bordure pointillée, tampon) : le violet est aux épiques, la teinte de la sorte s'efface
        assert moment["accent"].startswith("rgba(45, 212, 191,") and moment["stampStroke"] == "#5eead4", moment
        assert moment["title"] == "🏮 Caisse de la revanche" and moment["kicker"] == "Essai de l’organisateur", moment
        assert not any(team in json.dumps(moment, ensure_ascii=False) for team in teams), moment
    assert _plain(out["rolling"]["board"]["status"]) == "🧪 Essai en cours"

    # Tous ensemble : personne ne part avant le départ commun ; la page dont le relevé est revenu en
    # retard entre dans le tapis ; révélation au même instant partout (mouvement réduit : tout de suite)
    sync = out["sync"]
    assert sync["orgIdleBeforeStart"] is True
    for who in ("desk", "phone", "org", "cutShort"):
        assert sync["start"][who]["at"] >= -80, (who, sync)
    assert sync["start"]["org"]["state"] == "intro" and sync["start"]["cutShort"]["state"] == "roll", sync
    reel = crates.REEL_MS
    reveals = [sync["reveal"][who] for who in ("desk", "phone", "org", "cutShort")]
    assert all(reel - 100 <= at <= reel + 500 for at in reveals), sync
    assert max(reveals) - min(reveals) <= 400, sync
    # Mouvement réduit : la caisse fermée 600 ms dès le départ (ou dès la réception), puis la fiche
    assert 500 <= sync["reveal"]["orgPhone"] <= 6000 and out["phoneReveal"] == sync["reveal"]["orgPhone"], sync

    # Même tapis, même fiche, sous le portique, sur les cinq écrans
    for who, gate in out["gates"].items():
        assert gate["index"] == "56" and gate["winner"] is True and gate["key"] == server["card_key"], (who, gate)
        assert abs(gate["markerCenter"] - gate["windowCenter"]) <= 2, (who, gate)
    name = malus.get_card(server["card_key"]).name
    for who, reveal in out["reveal"].items():
        assert _plain(reveal["verdict"]) == "Essai · rien n’est gagné" and reveal["prize"] == name, (who, reveal)
        assert "ne bougent pas" in _plain(reveal["verdictSub"]), (who, reveal)

    # Rien ne change : tournée, mains, journal, chances, état de l'API ; les spectateurs n'écrivent rien
    assert out["unchanged"] == {"desk": [], "phone": []}
    assert out["writes"] == [[], [], [], []]  # les quatre spectateurs
    after = _call(trial_server, "GET", "/api/crates")
    assert {**after, "now": None} == {**before, "now": None}

    # 390 px : pas de défilement horizontal ; un spectateur en retard ne voit pas d'essai fantôme
    assert out["rolling"]["phoneOverflow"] <= 0 and out["phoneOverflow"] <= 0
    late = out["late"]
    assert late["state"] == "idle" and late["mode"] == "live" and late["band"] is None and late["label"] != "ESSAI"
    # Relevé revenu après la fin du tapis (réseau perdu, onglet en veille) : l'essai périmé n'est pas joué
    cut = out["cutLong"]
    assert not any(e["mode"] == "trial" for e in cut["log"]), cut["log"]
    assert cut["stage"]["mode"] == "live" and cut["stage"]["band"] is None
    # Après le maintien : retour à l'attente, et le bouton revient chez l'organisateur
    back = out["backToIdle"]
    assert back["desk"]["mode"] == "live" and back["desk"]["band"] is None and back["desk"]["verdict"] is None
    assert back["board"]["api"] == out["rolling"]["board"]["api"]
    assert out["orgReady"] == "🧪 Caisse d’essai"
    # Le bouton revient à la fin commune de l'essai, même en mouvement réduit, jamais avant : l'essai
    # suivant, lancé à cet instant depuis le téléphone, est accepté et passe partout
    for who in ("org", "phone"):
        assert -80 <= out["ready"][who] <= 1500, out["ready"]
    second = out["second"]
    assert second["status"] == 200 and second["sinceReady"] <= 3000, second
    assert second["gate"]["index"] == "56" and second["gate"]["key"] == second["card_key"], second
    assert second["orgBusy"] is True
