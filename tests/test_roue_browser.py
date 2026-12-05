"""La roue des duos dans un vrai navigateur (Chromium via Playwright, harnais node) : rien des bans ni
des préférences dans la page ni dans les données reçues par un spectateur ; organisateur connecté,
le volet secret fermé ne contient aucun choix (il n'est chargé qu'ouvert et vidé dès qu'il se
referme) ; pendant un tour, parts égales et arrêt dans la part du partenaire tiré ; « Ban bravé »
seulement dans le volet ouvert.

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
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("js") / "roue_secret_browser.js"
PASSWORD = "test-roue-pw"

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


@pytest.fixture(scope="module")
def roue_server(tmp_path_factory: pytest.TempPathFactory):
    """Serveur réel : 12 joueurs démo, contrôle des rangs coupé, un ban et une préférence chacun."""
    port = _free_port()
    db = tmp_path_factory.mktemp("roue") / "roue.db"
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
        _call(base, "PATCH", "/api/admin/race", {"duo_rank_check": False})
        players = _call(base, "POST", "/api/demo/fill")["players"]
        ids = [p["id"] for p in players]
        assert len(ids) == 12
        for index, pid in enumerate(ids):
            body = {"ban_player_id": ids[(index + 1) % 12], "pref_player_id": ids[(index + 5) % 12]}
            _call(base, "PUT", f"/api/admin/draft/{pid}", body)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_wheel_page_keeps_bans_and_preferences_secret(roue_server: str):
    result = subprocess.run(
        [NODE, str(HARNESS), roue_server, PASSWORD], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    data = json.loads(result.stdout.strip().splitlines()[-1])
    if data.get("skip"):
        pytest.skip(data["skip"])
    assert data["errors"] == []

    # Spectateur : ni dans les réponses (/api/wheel…), ni dans la page
    assert "/api/wheel" in data["spectatorPaths"]
    assert data["spectatorLeaks"] == []
    end = data["spectatorEnd"]
    assert end["selects"] == 0 and end["draftHtml"] == "" and not end["braveText"]

    # Organisateur, volet fermé : état du lancement seulement, aucun choix chargé ni affiché
    closed = data["closed"]
    assert data["draftCallsClosed"] == 0 and data["startEnabled"] is True
    assert closed == {**closed, "selects": 0, "draftHtml": "", "bravedHtml": "", "secretOpen": False, "braveText": False}
    assert data["orgClosedLeaks"] == []
    # Ouvert : 12 lignes (ban + préférence), choix saisis visibles ; refermé : vidé
    assert data["opened"]["selects"] == 24 and data["opened"]["secretOpen"] is True
    assert data["chosen"] == 24
    assert data["reclosed"]["selects"] == 0 and data["reclosed"]["draftHtml"] == ""

    # Un tour : 11 partenaires (bannis compris) à parts égales, pas de pourcentage, arrêt dans la bonne part
    assert data["spin"]["status"] == 200
    assert data["spin"]["shares"] == [0.0909] * 11
    mid = data["midSpin"]
    assert mid["slices"] == 11
    assert max(mid["spans"]) - min(mid["spans"]) < 0.01
    assert data["orgAfterSpin"]["shareLabels"] == 0 and data["spectatorEnd"]["shareLabels"] == 0
    assert data["landing"] == {"winnerId": data["spin"]["partner"], "inside": True}
    assert data["orgAfterSpin"]["selects"] == 0 and data["orgAfterSpin"]["draftHtml"] == ""

    # Tirage instantané avec un duo banni : « Ban bravé » volet ouvert seulement
    assert data["braved"] >= 1
    assert data["orgClosedAfterDraw"]["braveText"] is False and data["orgClosedAfterDraw"]["selects"] == 0
    assert data["orgBraved"]["bravedHidden"] is False and "🎲 Ban bravé" in data["bravedText"]
    assert data["orgReclosedAfterDraw"]["braveText"] is False and data["orgReclosedAfterDraw"]["bravedHtml"] == ""
