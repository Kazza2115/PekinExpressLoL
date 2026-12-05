"""Page `/caisse` (« La caisse Fret Express ») : rendu serveur, catalogue et état intégrés, format
classique, navigation, et aucune fiche dévoilée par le HTML avant l'animation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.services import crates, malus
from tests.test_race_api import _ok, live_race  # noqa: F401 — décor partagé

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
ASSETS = ("/static/js/caisse-stage.js", "/static/js/caisse.js", "/static/css/caisse.css")


def _embedded(html: str, element_id: str) -> Any:
    raw = re.search(rf'<script type="application/json" id="{element_id}">(.*?)</script>', html, re.S)
    assert raw is not None, element_id
    return json.loads(raw.group(1))


def _visible(html: str) -> str:
    """Le HTML sans les blocs JSON intégrés (ce que le rendu serveur affiche)."""
    return re.sub(r'<script type="application/json"[^>]*>.*?</script>', "", html, flags=re.S)


def test_caisse_page_in_classic_format(client: TestClient):
    response = client.get("/caisse")
    assert response.status_code == 200
    html = response.text
    assert 'data-page="caisse"' in html and "<title>La caisse ·" in html
    assert "Les caisses n'existent qu'en course par étapes." in html
    assert 'id="cx-stage-root"' not in html  # rien à ouvrir hors course
    catalogue = _embedded(html, "caisse-catalogue")
    assert catalogue["malus"]["crates"] == malus.crates_catalogue()
    assert [k["key"] for k in catalogue["malus"]["crates"]["kinds"]] == ["voyage", "revanche", "monument"]
    state = _embedded(html, "caisse-state")
    assert state["enabled"] is False and state["round"] is None
    assert re.search(r'<a href="/caisse" class="active" aria-current="page">Caisse</a>', html)
    for asset in ("/static/js/race-ui.js", "/static/js/race-sections.js", *ASSETS):
        assert f"{asset}?v=" in html, asset


def test_caisse_assets_are_served(client: TestClient):
    for asset in ASSETS:  # chargés par /caisse : un fichier renommé ou supprimé doit faire échouer
        assert (STATIC / asset.removeprefix("/static/")).is_file(), asset
        assert client.get(asset).status_code == 200, asset


def test_caisse_page_in_race_format_shows_the_round_without_the_cards(
    client: TestClient, session: Session, admin_headers: dict, live_race: dict, monkeypatch: pytest.MonkeyPatch
):
    async def no_announce(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(crates, "announce_round", no_announce)
    _ok(client.post("/api/admin/crates/prepare", json={"stage_number": 1}, headers=admin_headers))
    html = client.get("/caisse").text
    assert 'id="cx-stage-root"' in html and "Les caisses de Genève · étape 1" in html
    assert '<span class="chip chip-gold">3 à ouvrir</span>' in html
    state = _embedded(html, "caisse-state")
    api = _ok(client.get("/api/crates"))
    assert {**state, "now": None} == {**api, "now": None}  # même vue que l'API (à l'horloge près)
    assert state["round"]["opened"] == 0 and state["round"]["total"] == 3

    opened = _ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))
    card = malus.get_card(opened["crate"]["card_key"])
    assert card is not None
    html = client.get("/caisse").text
    assert '<span class="chip chip-gold">2 à ouvrir</span>' in html
    # La fiche est dans l'état JSON (lu par caisse.js), jamais dans le HTML rendu par le serveur
    assert _embedded(html, "caisse-state")["history"][0]["card_key"] == card.key
    assert card.name not in _visible(html).split('id="cx-page"', 1)[1]


def test_caisse_page_survives_a_broken_state(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    def boom(*_args: Any, **_kwargs: Any) -> dict:
        raise RuntimeError("table absente")

    monkeypatch.setattr(crates, "public_view", boom)
    response = client.get("/caisse")
    assert response.status_code == 200 and _embedded(response.text, "caisse-state") == {}
