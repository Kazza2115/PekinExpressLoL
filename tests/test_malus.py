"""Fiches malus : catalogue cohérent (clés, libellés, contrôle) et intégré aux pages."""

from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from app.services import malus


def test_catalogue_is_consistent():
    data = malus.catalogue()
    keys = [card["key"] for card in data["cards"]]
    assert len(keys) == len(set(keys)) == 10
    assert all(re.fullmatch(r"[a-z_]+", key) for key in keys)
    for card in data["cards"]:
        assert card["kind"] in malus.KIND_LABELS and card["rarity"] in malus.RARITY_LABELS
        assert card["check"] in malus.CHECK_LABELS
        assert card["check_label"] == malus.CHECK_LABELS[card["check"]]
        for field in ("emoji", "name", "tagline", "effect", "duration", "penalty", "check_rule"):
            assert card[field].strip(), (card["key"], field)
        assert len(card["tagline"]) <= 60, card["key"]
    kinds = [card["kind"] for card in data["cards"]]
    assert kinds.count(malus.KIND_PROTECTION) == 2
    assert sum(1 for card in data["cards"] if card["check"] == malus.CHECK_BOT) == 9
    assert set(data["rules"]) == {"earn", "play", "limits"} and all(data["rules"].values())
    assert len(data["summary"]) == 3 and all(line.strip() for line in data["summary"])
    assert data["intro"].strip() and "partie blanche" in data["blank_game"]
    # La partie blanche est définie une fois (note), les fiches ne font que la nommer
    for card in data["cards"]:
        assert data["blank_game"] not in card["penalty"], card["key"]
    assert all(data["blank_game"] not in line for lines in data["rules"].values() for line in lines)
    assert malus.get_card("amulette").kind == malus.KIND_PROTECTION and malus.get_card("inconnue") is None


def test_no_card_asks_to_sabotage_a_ranked_game():
    text = json.dumps(malus.catalogue(), ensure_ascii=False).lower()
    for banned in ("flash interdit", "sans flash", "full ap", "afk pendant"):
        assert banned not in text


def test_texts_do_not_promise_an_engine_that_does_not_exist_yet():
    # Pas encore de moteur : l'organisateur distribue, annonce et contrôle ; rien n'est « vérifié par le bot »
    text = json.dumps(malus.catalogue(), ensure_ascii=False).lower()
    for claim in ("vérifié par le bot", "vérifiée par le bot", "le bot vérifie", "le site vérifie"):
        assert claim not in text
    assert malus.CHECK_LABELS[malus.CHECK_BOT] == "Vérifiable par les stats"
    assert "organisateur" in " ".join(line for lines in malus.RULES.values() for line in lines).lower()


def test_catalogue_is_embedded_in_home_and_rules(client: TestClient):
    for path in ("/", "/regles"):
        html = client.get(path).text
        assert '"retour_a_l_envoyeur"' in html and '"cards"' in html, path  # catalogue JSON intégré
