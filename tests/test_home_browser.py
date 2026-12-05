"""Accueil « race » dans un vrai navigateur (Chromium via Playwright, harnais node) : en mode
présentation à 1366×768, Page suivante avance d'un arrêt par appui (sections, roue, caisse de
démonstration, grille des fiches) avec le défilement doux, montre en entier une section plus haute que
l'écran, deux appuis rapprochés avancent de deux arrêts, la pastille active suit, et « P » tapé dans
un champ ne bascule pas le mode présentation.

Lance un vrai serveur (uvicorn, mode démo, base temporaire). Ignoré sans node, Playwright ou Chromium."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("js") / "home_nav_browser.js"
PASSWORD = "test-browser-pw"

pytestmark = pytest.mark.skipif(NODE is None, reason="node introuvable : test navigateur ignoré")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"{base}{path}", method=method, data=json.dumps(body or {}).encode(),
        headers={"Content-Type": "application/json", "X-Admin-Password": PASSWORD},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 — serveur local du test
        return json.loads(response.read() or b"{}")


@pytest.fixture(scope="module")
def race_server(tmp_path_factory: pytest.TempPathFactory):
    """Serveur réel : course par étapes de 5 soirs dans une semaine, inscriptions ouvertes, 12 joueurs démo."""
    port = _free_port()
    db = tmp_path_factory.mktemp("browser") / "home.db"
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
                _call(base, "GET", "/api/state")
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("le serveur de test n'a pas démarré")
                time.sleep(0.2)
        _call(base, "PATCH", "/api/admin/race", {"format": "race"})
        _call(base, "POST", "/api/admin/race/stages/generate", {"first_date": (date.today() + timedelta(days=7)).isoformat()})
        players = _call(base, "POST", "/api/demo/fill")["players"]
        assert len(players) == 12
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_presentation_navigation_in_a_real_browser(race_server: str):
    result = subprocess.run(
        [NODE, str(HARNESS), f"{race_server}/", "1366", "768"],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    if out.get("skip"):
        pytest.skip(out["skip"])
    assert out["errors"] == []
    assert out["start"]["present"] is True

    presses = out["presses"]
    ys = [p["y"] for p in presses]
    # Chaque appui avance (jamais coincé sur une section) jusqu'au bas de page…
    assert len(ys) >= 10 and ys[-1] == ys[-2]
    assert all(b > a for a, b in zip([0, *ys[:-2]], ys[:-1], strict=True)), ys
    # … sans sauter de contenu : jamais plus d'un écran visible (sous la barre et le sommaire collants).
    # Seule exception, un appui qui pose un arrêt peut sauter en plus le vide juste au-dessus de lui
    # (marge avant la caisse de démo ou la grille : `emptyAbove` de home.js), jamais plus de 32 px.
    screen = 768 - max(s["land"] for s in out["bottom"]["stops"])
    for a, press in zip([0, *ys[:-1]], presses, strict=True):
        slack = 32 if press["landed"] else 0
        assert press["y"] - a <= screen + slack, (screen, a, press, ys)
    assert ys[-1] >= out["bottom"]["maxY"] - 1  # bas de page atteint
    # Chaque arrêt atteignable est posé à sa place par un appui (en-tête de section, roue, fiches)
    landed = [key for p in presses for key in p["landed"]]
    expected = {s["key"] for s in out["bottom"]["stops"] if s["reachable"]} - {"pe-hero"}
    assert {"roue .roue-layout", "malus .cx-demo", "malus .mc-grid", "arrivee"} <= expected
    assert expected <= set(landed), sorted(expected - set(landed))
    # La pastille active suit la section posée (#etape n'a pas de pastille : « La route » reste allumée)
    first = {}
    for p in presses:
        for key in p["landed"]:
            first.setdefault(key, p["active"])
    for key in ("course", "principe", "route", "points", "monuments", "missions", "malus", "essentiel", "coureurs", "roue"):
        assert first.get(key) == key, (key, first.get(key))
    assert first["etape"] == "route"

    assert out["afterUp"] < ys[-1]  # Page précédente remonte depuis le bas
    assert abs(out["doubleY"] - ys[1]) <= 16  # deux appuis rapprochés = deux arrêts
    assert out["afterClick"]["active"] == "malus" and "malus" in out["afterClick"]["landed"]
    # « P » : bascule hors des champs, s'écrit dans un champ
    assert out["leftWithP"] is True
    assert out["typed"] == {"value": "Pp", "present": False}
    assert out["backWithP"] is True
