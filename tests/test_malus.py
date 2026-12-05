"""Fiches malus : catalogue cohérent (clés, libellés, contrôle) et intégré aux pages."""

from __future__ import annotations

import json
import re

import pytest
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
    # Aucune protection ne l'arrête, et elle reste rare : tout duo peut la tirer dans une caisse, une
    # seule fois, 3 au plus sur la course, au moins une
    assert "sauf la légendaire" in malus.get_card("amulette").effect
    assert "Sans effet contre la légendaire" in malus.get_card("retour_a_l_envoyeur").effect
    earn = " ".join(malus.RULES["earn"])
    for rule in ("tout le monde peut la tirer, même le 1er du général", "Une seule par duo", "3 au plus",
                 "au moins une par course"):
        assert rule in earn, rule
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
    assert "Enveloppe piégée" in play and "avec sa caisse du monument" in play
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


# --------------------------------------------------------------------------- #
# Caisses : chances par rareté, source unique des textes et du tirage
# --------------------------------------------------------------------------- #
EARN_CRATES = [
    "📦 À chaque arrivée, sauf la dernière, chaque duo qui a joué l'étape (au moins une partie comptée) ouvre "
    "une caisse de voyage : 70 % commune, 24 % rare, 6 % légendaire. Dans la rareté tirée, toutes les fiches ont "
    "la même chance, et on peut tirer deux fois la même (sauf la légendaire).",
    "🏮 Lanterne rouge (dernier de l'étape parmi ceux qui ont joué) : caisse de la revanche à la place de la "
    "caisse de voyage, avec 2 fois plus de chances de légendaire (50 % commune, 38 % rare, 12 % légendaire).",
    "🏛️ Conquérant du monument : en plus de ses points et de sa caisse, une caisse du monument, sans commune "
    "(88 % rare, 12 % légendaire).",
    "🌟 Légendaire : tout le monde peut la tirer, même le 1er du général. Une seule par duo et 3 au plus sur la "
    "course : ensuite, sa part passe aux rares. Et au moins une par course : si aucune n'est sortie avant, la "
    "toute dernière caisse de la course la donne.",
]
OBTENTION = (
    "elle peut sortir de toutes les caisses : 6 % dans la caisse de voyage, 12 % dans celles de la revanche "
    "(lanterne rouge) et du monument. Une seule par duo, 3 au plus sur la course et au moins une : voir « Comment "
    "on en gagne ». La lanterne rouge et le conquérant du monument suivent le classement d'étape corrigé publié "
    "par l'organisateur, celui qui fait foi."
)


def test_crate_kinds_are_consistent():
    kinds = malus.CRATE_KINDS
    keys = [kind.key for kind in kinds]
    assert keys == [malus.CRATE_TRAVEL, malus.CRATE_REVENGE, malus.CRATE_MONUMENT] and len(set(keys)) == 3
    legendary, rare, common = malus.RARITY_LEGENDARY, malus.RARITY_RARE, malus.RARITY_COMMON
    for kind in kinds:
        assert sum(pct for _, pct in kind.odds) == 100, kind.key
        assert [rarity for rarity, _ in kind.odds] == list(malus.RARITY_LABELS), kind.key
        assert all(isinstance(pct, int) and pct >= 0 for _, pct in kind.odds), kind.key
        # La légendaire reste la moins probable : au total, et face à chaque fiche rare
        assert kind.pct(legendary) < kind.pct(rare), kind.key
        assert kind.pct(legendary) < kind.pct(rare) / 3, kind.key
        assert kind.emoji and kind.name and kind.who and malus.get_crate_kind(kind.key) is kind
    travel, revenge, monument = (malus.get_crate_kind(key) for key in keys)
    # « 2 fois plus de chances de légendaire » est écrit en dur dans les règles
    assert revenge.pct(legendary) == 2 * travel.pct(legendary)
    # Le mode d'emploi dit « 12 % dans celles de la revanche et du monument »
    assert revenge.pct(legendary) == monument.pct(legendary)
    assert monument.pct(common) == 0  # « sans commune »
    assert malus.get_crate_kind("coffre") is None
    # Pour le front : collections ordonnées en listes (`tojson` trie les clés des dictionnaires)
    crates = malus.catalogue()["crates"]
    assert crates["name"] == malus.CRATE_NAME == "La caisse Fret Express"
    assert isinstance(crates["kinds"], list) and [k["key"] for k in crates["kinds"]] == keys
    for data, kind in zip(crates["kinds"], kinds):
        assert isinstance(data["odds"], list)
        assert [(o["rarity"], o["pct"]) for o in data["odds"]] == list(kind.odds)
        assert [o["label"] for o in data["odds"]] == list(malus.RARITY_LABELS.values())
        assert [o["cards"] for o in data["odds"]] == [8, 3, 1]
    assert crates["legendary_max"] == malus.LEGENDARY_MAX == 3 and crates["hand_limit"] == malus.HAND_LIMIT == 2
    assert crates["legendary_once_per_team"] is True and crates["legendary_guaranteed"] is True
    assert crates["reel"] == {"length": 64, "win_index": 56, "start_index": 5, "stop_max": 0.38}
    assert crates["timing"] == {"intro_ms": 2400, "roll_ms": 7000, "settle_ms": 800, "hold_ms": 4000,
                                "legendary_hold_ms": 6000}
    # Les textes en pourcentage sont générés depuis CRATE_KINDS et LEGENDARY_MAX
    assert malus.odds_text(malus.CRATE_TRAVEL) == "70 % commune, 24 % rare, 6 % légendaire"
    assert malus.odds_text(malus.CRATE_MONUMENT) == "88 % rare, 12 % légendaire"
    earn = malus.RULES["earn"]
    assert malus.odds_text(malus.CRATE_TRAVEL) in " ".join(earn)
    assert earn[1:5] == EARN_CRATES
    assert dict(malus.LEGENDARY_GUIDE)["Obtention"] == OBTENTION


def test_legendary_guide_follows_the_crates():
    titles = [title for title, _ in malus.LEGENDARY_GUIDE]
    assert len(titles) == 23 and len(set(titles)) == 23
    assert titles[-7:] == ["Protections", "Limites", "Tirée par le 1er du général", "Obtention", "Déjà tirée",
                           "Main pleine", "Contrôle à la main"]
    guide = dict(malus.LEGENDARY_GUIDE)
    assert "Détenteur passé 1er du général" not in guide
    assert "sa place au général ne change rien" in guide["Tirée par le 1er du général"]
    assert "sa part passe aux rares" in guide["Déjà tirée"]
    assert "parmi les 3 de la course" in guide["Main pleine"]
    limits = " ".join(malus.RULES["limits"])
    # La cible de la légendaire ne dépend pas de la place du lanceur : les limites d'un malus, rien de plus
    assert "avec les mêmes limites qu'un malus" in limits
    assert "devant ou derrière" not in limits and "classé devant" not in limits
    assert "intouchable, légendaire comprise" in limits
    assert "retirée des caisses" in malus.get_card("sac_a_dos_leste").check_rule
    assert "ouvre sa caisse en direct" in malus.INTRO and "que tout le monde peut tirer" in malus.INTRO
    assert malus.SUMMARY[0].startswith("Ouvre ta caisse")


def test_effective_odds_and_pools():
    for key, closed in ((malus.CRATE_TRAVEL, [70, 30, 0]), (malus.CRATE_REVENGE, [50, 50, 0]),
                        (malus.CRATE_MONUMENT, [0, 100, 0])):
        base = malus.effective_odds(key)
        assert base == list(malus.get_crate_kind(key).odds)
        shut = malus.effective_odds(key, legendary_open=False)
        assert [rarity for rarity, _ in shut] == list(malus.RARITY_LABELS)
        assert [pct for _, pct in shut] == closed and sum(closed) == 100
        for legendary_open in (True, False):
            for games_per_day in (10, 0):
                odds = malus.crate_card_odds(key, legendary_open=legendary_open, games_per_day=games_per_day)
                assert abs(sum(p for _, p in odds) - 1) < 1e-9 and all(p > 0 for _, p in odds)
                assert (malus.LEGENDARY_KEY in dict(odds)) is legendary_open
    assert len(malus.card_pool(malus.RARITY_COMMON)) == 8 and len(malus.card_pool(malus.RARITY_RARE)) == 3
    assert "sac_a_dos_leste" in malus.card_pool(malus.RARITY_COMMON, 10)
    assert "sac_a_dos_leste" not in malus.card_pool(malus.RARITY_COMMON, 0)
    assert malus.card_pool(malus.RARITY_LEGENDARY) == [malus.LEGENDARY_KEY]
    # Chances par fiche annoncées : 8,75 % par commune (10 % sans Sac à dos lesté), 8 % par rare, 6 %
    travel = dict(malus.crate_card_odds(malus.CRATE_TRAVEL))
    assert round(travel["peage"], 6) == 0.0875 and round(travel["auto_stop"], 6) == 0.08
    assert round(travel[malus.LEGENDARY_KEY], 6) == 0.06
    assert round(dict(malus.crate_card_odds(malus.CRATE_TRAVEL, games_per_day=0))["peage"], 6) == 0.1
    monument = dict(malus.crate_card_odds(malus.CRATE_MONUMENT))
    assert "peage" not in monument and round(monument["auto_stop"], 4) == 0.2933
    with pytest.raises(ValueError):
        malus.effective_odds("coffre")


def test_no_trace_of_the_old_legendary_rules():
    text = json.dumps(malus.catalogue(), ensure_ascii=False).lower()
    for old in ("exemplaire", "3 derniers", "classé devant", "bas du classement", "détenteur passé",
                "ne la gagne qu'une fois", "restent secrètes", "pioche"):
        assert old not in text, old
