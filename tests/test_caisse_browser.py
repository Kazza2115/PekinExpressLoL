"""La caisse Fret Express dans un vrai navigateur (Chromium via Playwright, harnais node) : l'organisateur
ouvre une vraie caisse (API) et, sur deux onglets spectateurs, le tapis s'arrête sous le portique sur la
fiche tirée par le serveur ; mouvement réduit ; aucun défilement horizontal à 390 px (/caisse et démo de
l'accueil, qui n'écrit rien) ; légendaire de démo entière dans sa scène en mode présentation.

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
HARNESS = Path(__file__).with_name("js") / "caisse_browser.js"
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


@pytest.fixture(scope="module")
def caisse_server(tmp_path_factory: pytest.TempPathFactory):
    """Serveur réel : course commencée il y a 3 soirs, 6 duos, étape 1 jouée et définitive."""
    port = _free_port()
    db = tmp_path_factory.mktemp("caisse") / "caisse.db"
    seed = subprocess.run(
        [sys.executable, "-m", "tests.caisse_browser_seed", str(db), PASSWORD],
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
        prepared = _call(base, "POST", "/api/admin/crates/prepare", {"stage_number": 1})
        assert prepared["public"]["round"]["total"] >= 6
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_crate_opening_in_a_real_browser(caisse_server: str):
    result = subprocess.run(
        [NODE, str(HARNESS), caisse_server, PASSWORD], capture_output=True, text=True, timeout=300, check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    if out.get("skip"):
        pytest.skip(out["skip"])
    assert out["errors"] == []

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

    # 4. Accueil projeté : la légendaire de démo tient entière dans sa scène
    for fit in out["present"]:
        assert fit["present"] is True and fit["legendary"] is True, fit
        assert fit["scrollHeight"] <= fit["clientHeight"] + 1 and fit["prizeInside"], fit
        assert fit["gate"]["rarity"] == "legendaire" and fit["gate"]["index"] == "56", fit
