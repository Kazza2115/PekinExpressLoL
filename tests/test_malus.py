"""Fiches malus : catalogue cohérent (clés, libellés, contrôle) et intégré aux pages."""

from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from app.services import malus


def test_catalogue_is_consistent():
    data = malus.catalogue()
    keys = [card["key"] for card in data["cards"]]
    assert len(keys) == len(set(keys)) == len(malus.CARDS) == 12
    assert all(re.fullmatch(r"[a-z_]+", key) for key in keys)
    for card in data["cards"]:
        assert card["kind"] in malus.KIND_LABELS and card["rarity"] in malus.RARITY_LABELS
        assert card["check"] in malus.CHECK_LABELS
        assert card["check_label"] == malus.CHECK_LABELS[card["check"]]
        for field in ("emoji", "name", "tagline", "effect", "duration", "penalty", "check_rule"):
            assert card[field].strip(), (card["key"], field)
        assert len(card["tagline"]) <= 60, card["key"]
    kinds = [card["kind"] for card in data["cards"]]
    assert kinds.count(malus.KIND_PROTECTION) == 2 and kinds.count(malus.KIND_MALUS) == 10
    # 9 malus sur 10 vérifiables avec les stats (la Carte postale reste sur l'honneur) ; les protections
    # ne se contrôlent qu'à l'heure, et leur fiche n'affiche pas de puce de contrôle (race-sections.js)
    maluses = [card for card in data["cards"] if card["kind"] == malus.KIND_MALUS]
    assert sum(1 for card in maluses if card["check"] == malus.CHECK_BOT) == 9
    assert set(data["rules"]) == {"earn", "play", "limits"} and all(data["rules"].values())
    assert len(data["summary"]) == 3 and all(line.strip() for line in data["summary"])
    assert data["intro"].strip() and "partie blanche" in data["blank_game"]
    # La partie blanche est définie une fois (note), les fiches ne font que la nommer
    for card in data["cards"]:
        assert data["blank_game"] not in card["penalty"], card["key"]
    assert all(data["blank_game"] not in line for lines in data["rules"].values() for line in lines)
    assert malus.get_card("amulette").kind == malus.KIND_PROTECTION and malus.get_card("inconnue") is None


def test_rarities_and_the_single_legendary_card():
    # Ordre d'affichage : commune, rare, puis la légendaire en dernier (race-sections.js trie ainsi)
    assert list(malus.RARITY_LABELS) == [malus.RARITY_COMMON, malus.RARITY_RARE, malus.RARITY_LEGENDARY]
    assert malus.RARITY_LABELS[malus.RARITY_LEGENDARY] == "Légendaire"
    # Transmis en liste : le filtre `tojson` de Jinja trie les clés (« légendaire » < « rare »)
    assert malus.catalogue()["order"] == {"rarity": list(malus.RARITY_LABELS), "kind": list(malus.KIND_LABELS)}
    rarities = [card.rarity for card in malus.CARDS]
    assert (rarities.count(malus.RARITY_COMMON), rarities.count(malus.RARITY_RARE),
            rarities.count(malus.RARITY_LEGENDARY)) == (8, 3, 1)
    legendary = [card for card in malus.CARDS if card.rarity == malus.RARITY_LEGENDARY]
    assert [card.key for card in legendary] == [malus.LEGENDARY_KEY] == ["voyage_organise"]
    voyage = legendary[0]
    # Le lanceur choisit le champion d'un des deux joueurs, pour une seule partie
    assert voyage.kind == malus.KIND_MALUS and voyage.check == malus.CHECK_BOT
    assert voyage.duration.startswith("1 partie") and "3 champions" in (voyage.choice or "")
    assert "info.teams[].bans[]" in voyage.check_rule  # bans des deux équipes (Match.raw_json)
    # Aucune protection ne l'arrête, et elle est rare : 2 exemplaires, réservés au bas du classement
    assert "sauf la légendaire" in malus.get_card("amulette").effect
    assert "Sans effet contre la légendaire" in malus.get_card("retour_a_l_envoyeur").effect
    earn = " ".join(malus.RULES["earn"])
    assert "2 exemplaires pour toute la course" in earn and "3 derniers du classement général" in earn
    # Son mode d'emploi : des questions courtes et leurs réponses, dans le catalogue affiché
    guide = malus.catalogue()["legendary"]
    assert guide["key"] == voyage.key and guide["title"].strip()
    assert len(guide["rules"]) == len(malus.LEGENDARY_GUIDE) >= 15
    for rule in guide["rules"]:
        assert rule["title"].strip() and len(rule["title"]) <= 60 and rule["text"].strip(), rule
        assert rule["text"][0].islower() or rule["text"][0].isdigit(), rule  # « Question : réponse »
    titles = [rule["title"] for rule in guide["rules"]]
    for topic in ("Quel joueur", "Quelle partie", "Quel champion", "Banni", "Remake", "Protections"):
        assert topic in titles


def test_requested_balance_changes():
    # Sac à dos lesté : une seule partie de moins (plus 3), et ce n'est pas une sanction
    sac = malus.get_card("sac_a_dos_leste")
    assert sac is not None and "1 partie comptée de moins" in sac.effect and "10 → 9" in sac.effect
    assert "games_per_day − 1" in sac.check_rule and "− 3" not in sac.check_rule
    assert "trois" not in sac.tagline and sac.penalty_label == "À savoir"
    # Elle ne pèse qu'au quota, et le texte le dit ; à la main, rien ne change sous le quota
    assert sac.penalty.startswith("Ne pèse que si vous atteignez le quota")
    assert "avec moins de N parties comptées, rien ne change" in sac.check_rule
    # Visa refusé : commune (elle sort souvent), et seul compte le rôle réellement joué
    visa = malus.get_card("visa_refuse")
    assert visa is not None and visa.rarity == malus.RARITY_COMMON
    assert "seul compte le rôle réellement joué" in visa.effect
    # Jouer autrement plutôt que jouer moins : plus de départ décalé, deux fiches d'inconfort en plus
    assert malus.get_card("depart_decale") is None
    assert malus.get_card("globe_trotter").rarity == malus.RARITY_COMMON
    assert malus.get_card("place_reservee").rarity == malus.RARITY_RARE
    removes_games = [card.key for card in malus.CARDS if "de moins" in card.effect]
    assert removes_games == ["sac_a_dos_leste"]
    # Une seule sanction (la partie blanche) : plus aucune fiche ne retire de points au général
    for card in malus.CARDS:
        assert not re.search(r"[−-]\s?\d+\s+points?\b", card.penalty), card.key
    postale = malus.get_card("carte_postale")
    assert "Aucun point en jeu" in postale.penalty and postale.penalty_label == "Carte oubliée"
    # Le lanceur n'était pas dans la partie : sa capture est celle du tableau du site
    assert "📊 Tableau" in postale.penalty
    # L'esquive n'est pas gratuite, et les fiches de rôle le disent
    for key in ("visa_refuse", "place_reservee"):
        assert "restent à votre charge" in malus.get_card(key).effect, key


def test_legendary_rules_agree_with_each_other():
    voyage = malus.get_card(malus.LEGENDARY_KEY)
    guide = dict(malus.LEGENDARY_GUIDE)
    # Une seule règle pour le partenaire : il ne rend jamais un champion indisponible, et seuls les
    # 8 joueurs hors du duo comptent (fiche, contrôle exact et contrôle à la main)
    assert "partenaire" not in voyage.penalty and "8 joueurs hors de votre duo" in voyage.effect
    assert "8 participants hors du duo" in voyage.check_rule and "partenaire ne compte pas" in voyage.check_rule
    assert "9 autres" not in guide["Contrôle à la main"] and "8 joueurs hors du duo" in guide["Contrôle à la main"]
    assert "ne compte jamais comme indisponible" in guide["Pris par le partenaire de duo"]
    # Une liste qui ne bouge plus avant la partie : calendrier, et jamais une partie commencée avant le départ
    assert "30 min avant le départ" in guide["Calendrier"] and "40 min avant le départ" in guide["Calendrier"]
    assert "commencée après le départ" in voyage.duration and "game_start ≥ Stage.starts_at" in voyage.check_rule
    assert "40 min avant le départ" in " ".join(malus.RULES["play"])
    # Le classement qui fait foi est le même partout : le classement d'étape corrigé
    assert "classement d'étape corrigé" in guide["Obtention"]
    assert "classement d'étape corrigé" in " ".join(malus.RULES["earn"])
    play = " ".join(malus.RULES["play"])
    assert "Enveloppe piégée" in play and "avec sa fiche rare" in play
    # Pas de copie des règles générales dans le mode d'emploi : un renvoi
    assert guide["Limites"].startswith("voir « Les limites »")
    assert guide["Main pleine"].startswith("voir « Comment on en gagne »")
    # Personne ne demande à un coéquipier de bannir ou de prendre un champion de la liste
    assert "ni demander à un coéquipier de le bannir ou de le prendre" in guide["Banni"]
    # Aucune riposte n'arrête la légendaire, et le résumé le dit
    assert "rien n'arrête la légendaire" in malus.SUMMARY[2]


def _card_texts() -> str:
    """Ce que lit le duo visé : accroches, consignes, choix, durées, sanctions, et la légendaire."""
    data = malus.catalogue()
    parts = []
    for card in data["cards"]:
        parts += [card[field] or "" for field in ("tagline", "effect", "choice", "duration", "penalty")]
    parts += [rule["text"] for rule in data["legendary"]["rules"]]
    return " ".join(parts).lower().replace("’", "'")


def test_no_card_asks_to_sabotage_a_ranked_game():
    text = json.dumps(malus.catalogue(), ensure_ascii=False).lower()
    for banned in ("flash interdit", "sans flash", "full ap", "afk pendant"):
        assert banned not in text
    # Les 3 coéquipiers sont des inconnus : aucune consigne de perdre, de feed, d'AFK ou de build troll
    orders = _card_texts()
    for banned in ("perdez", "perdre exprès", "feedez", "feeder", "mourez", "restez afk", "soyez afk",
                   "build troll", "n'achetez", "sans acheter", "sans objet", "laissez gagner",
                   "jouez à 4", "quittez", "abandonnez", "ne jouez pas", "sans sort", "sans ward"):
        assert banned not in orders, banned
    limits = " ".join(malus.RULES["limits"])
    assert "aucune fiche ne demande de perdre, de feeder, d'être AFK ou de faire un build troll" in limits
    assert "on joue pour gagner" in limits and "on le joue pour gagner" in malus.get_card("voyage_organise").effect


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
