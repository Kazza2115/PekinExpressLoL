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
    assert "cx-org-trial" not in html  # ni caisse d'essai
    catalogue = _embedded(html, "caisse-catalogue")
    assert catalogue["malus"]["crates"] == malus.crates_catalogue()
    assert [k["key"] for k in catalogue["malus"]["crates"]["kinds"]] == ["voyage", "revanche", "monument"]
    # Les 4 raretés et le maintien de chacune (épique : 5 s), lus par caisse-stage.js
    assert [o["rarity"] for o in catalogue["malus"]["crates"]["kinds"][0]["odds"]] == list(malus.RARITY_LABELS)
    assert catalogue["malus"]["crates"]["timing"]["epic_hold_ms"] == 5000
    assert catalogue["malus"]["order"]["rarity"] == ["commune", "rare", "épique", "légendaire"]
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
    # Espace organisateur : comment tester avec la caisse d'essai (rien n'est gardé)
    trial_help = re.search(r'<p class="help cx-org-trial">(.*?)</p>', html, re.S)
    assert trial_help is not None
    assert "« 🧪 Caisse d&#39;essai »" in trial_help.group(1) or "« 🧪 Caisse d'essai »" in trial_help.group(1)
    help_text = trial_help.group(1).replace("&#39;", "'")
    assert "rien n'est gardé" in help_text and "partent ensemble" in help_text
    assert "Possible à tout moment de la course, sauf pendant une tournée et le temps de la révélation" in help_text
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


def test_caisse_page_after_the_finish_has_no_trial_help(client: TestClient, session: Session, live_race: dict):
    """Course finie : plus de caisse, même d'essai (le serveur refuse) ; l'aide n'en parle plus."""
    from app.db.models import ChallengeStatus
    from tests.test_race_api import _challenge

    challenge = _challenge(session)
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    html = client.get("/caisse").text
    assert 'id="cx-stage-root"' in html and "La course est finie" in html
    assert "cx-org-trial" not in html
    # Côté page (caisse.js) : l'aide de l'espace organisateur est masquée une fois la course finie
    caisse_js = (STATIC / "js" / "caisse.js").read_text(encoding="utf-8")
    assert "trialHelp.hidden = !!state.closed" in caisse_js
