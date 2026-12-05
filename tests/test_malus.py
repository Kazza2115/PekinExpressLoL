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
    assert len(keys) == len(set(keys)) == len(malus.CARDS) == 17
    assert all(re.fullmatch(r"[a-z_]+", key) for key in keys)
    for card in data["cards"]:
        assert card["kind"] in malus.KIND_LABELS and card["rarity"] in malus.RARITY_LABELS
        assert card["check"] in malus.CHECK_LABELS
        assert card["check_label"] == malus.CHECK_LABELS[card["check"]]
        for field in ("emoji", "name", "tagline", "effect", "duration", "penalty", "check_rule"):
            assert card[field].strip(), (card["key"], field)
        assert len(card["tagline"]) <= 60, card["key"]
    kinds = [card["kind"] for card in data["cards"]]
    assert kinds.count(malus.KIND_PROTECTION) == 3 and kinds.count(malus.KIND_MALUS) == 14
    # 13 malus sur 14 vérifiables avec les stats (la Carte postale reste sur l'honneur) ; les protections
    # ne se contrôlent qu'à l'heure, et leur fiche n'affiche pas de puce de contrôle (race-sections.js)
    maluses = [card for card in data["cards"] if card["kind"] == malus.KIND_MALUS]
    assert sum(1 for card in maluses if card["check"] == malus.CHECK_BOT) == 13
    assert [card["key"] for card in maluses if card["check"] == malus.CHECK_HONOR] == ["carte_postale"]
    assert set(data["rules"]) == {"earn", "play", "limits"} and all(data["rules"].values())
    assert len(data["summary"]) == 3 and all(line.strip() for line in data["summary"])
    assert data["intro"].strip() and "partie blanche" in data["blank_game"]
    # La partie blanche est définie une fois (note), les fiches ne font que la nommer
    for card in data["cards"]:
        assert data["blank_game"] not in card["penalty"], card["key"]
    assert all(data["blank_game"] not in line for lines in data["rules"].values() for line in lines)
    assert malus.get_card("amulette").kind == malus.KIND_PROTECTION and malus.get_card("inconnue") is None


def test_rarities_epics_and_the_three_legendaries():
    # Ordre d'affichage : commune, rare, épique, puis les légendaires en dernier (race-sections.js trie ainsi)
    assert list(malus.RARITY_LABELS) == [malus.RARITY_COMMON, malus.RARITY_RARE, malus.RARITY_EPIC,
                                         malus.RARITY_LEGENDARY] == ["commune", "rare", "épique", "légendaire"]
    assert malus.RARITY_LABELS[malus.RARITY_EPIC] == "Épique"
    assert malus.RARITY_LABELS[malus.RARITY_LEGENDARY] == "Légendaire"
    # Transmis en liste : le filtre `tojson` de Jinja trie les clés (« épique », « légendaire » < « rare »)
    assert malus.catalogue()["order"] == {"rarity": list(malus.RARITY_LABELS), "kind": list(malus.KIND_LABELS)}
    rarities = [card.rarity for card in malus.CARDS]
    assert [rarities.count(r) for r in malus.RARITY_LABELS] == [8, 3, 3, 3]
    # Le catalogue est rangé par rareté (l'ordre des fiches dans une rareté est celui de l'affichage)
    assert rarities == sorted(rarities, key=list(malus.RARITY_LABELS).index)
    epics = [card for card in malus.CARDS if card.rarity == malus.RARITY_EPIC]
    assert [card.key for card in epics] == ["depaysement", "siege_attribue", "assurance_tous_risques"]
    assert [card.kind for card in epics] == [malus.KIND_MALUS, malus.KIND_MALUS, malus.KIND_PROTECTION]
    legendary = [card for card in malus.CARDS if card.rarity == malus.RARITY_LEGENDARY]
    assert tuple(card.key for card in legendary) == malus.LEGENDARY_KEYS == ("voyage_organise", "lune_de_miel",
                                                                             "circuit_impose")
    assert not hasattr(malus, "LEGENDARY_KEY")  # plus une seule légendaire : on nomme la fiche tirée
    for card in legendary:
        assert card.kind == malus.KIND_MALUS and card.check == malus.CHECK_BOT and card.choice, card.key
    voyage, lune, circuit = legendary
    # Voyage organisé : le champion d'un des deux joueurs, pour une seule partie
    assert voyage.duration.startswith("1 partie") and "3 champions" in (voyage.choice or "")
    assert "info.teams[].bans[]" in voyage.check_rule  # bans des deux équipes (Match.raw_json)
    # Lune de miel : les deux joueurs, deux listes sans champion commun, la même partie
    assert lune.duration.startswith("1 partie") and "chaque joueur" in (lune.choice or "")
    assert "jamais le même sur les deux listes" in lune.effect and "des deux joueurs" in lune.effect
    assert "aucun champion sur les deux listes" in lune.check_rule and "info.teams[].bans[]" in lune.check_rule
    assert "8 joueurs hors de votre duo" in lune.effect and "partenaire ne compte pas" in lune.check_rule
    # Circuit imposé : un rôle à chacun (deux rôles différents), pour 2 parties, rôle réellement joué
    assert circuit.duration.startswith("2 parties") and "deux rôles différents" in (circuit.choice or "")
    assert "vos 2 premières parties comptées commencées après le départ" in circuit.effect
    assert "MatchParticipant.position" in circuit.check_rule and "moins de 2" in circuit.duration
    assert "seul compte le rôle réellement joué" in circuit.effect and circuit.penalty == malus.BLANK_PENALTY
    # Protections : l'Amulette et Retour à l'envoyeur jusqu'à l'épique, l'Assurance contre tout
    amulette, retour = malus.get_card("amulette"), malus.get_card("retour_a_l_envoyeur")
    assurance = malus.get_card("assurance_tous_risques")
    assert "commun, rare ou épique" in amulette.effect and "jamais une légendaire" in amulette.effect
    assert "Contre une légendaire, elle ne fait rien" in amulette.penalty
    assert "Sans effet contre une légendaire" in retour.effect
    for card in (amulette, retour):
        assert "commun, rare ou épique" in card.check_rule and "Contre une légendaire : refusée" in card.check_rule
    assert "même une légendaire" in assurance.effect and "seule parade" in assurance.effect
    assert assurance.duration == amulette.duration == malus.RIPOSTE and "trop tard" in assurance.penalty
    assert "légendaire comprise" in assurance.check_rule and "Stage.starts_at" in assurance.check_rule
    # Règles de la rareté : tout duo peut en tirer une, une seule par duo, 3 au plus, au moins une
    earn = " ".join(malus.RULES["earn"])
    for rule in ("tout le monde peut en tirer une, même le 1er du général", "Une seule par duo, toutes légendaires confondues",
                 "3 au plus", "au moins une par course", "leur part passe aux épiques"):
        assert rule in earn, rule
    assert "la légendaire" not in json.dumps(malus.catalogue(), ensure_ascii=False)  # plus jamais au singulier
    # Leur mode d'emploi : des questions courtes et leurs réponses, dans le catalogue affiché
    guide = malus.catalogue()["legendary"]
    assert guide["keys"] == list(malus.LEGENDARY_KEYS) and "key" not in guide
    assert guide["title"] == "Les légendaires, le mode d'emploi"
    assert len(guide["rules"]) == len(malus.LEGENDARY_GUIDE) >= 25
    for rule in guide["rules"]:
        assert rule["title"].strip() and len(rule["title"]) <= 60 and rule["text"].strip(), rule
        assert rule["text"][0].islower() or rule["text"][0].isdigit(), rule  # « Question : réponse »
    titles = [rule["title"] for rule in guide["rules"]]
    for topic in ("Trois légendaires", "Quel joueur", "Quelle partie", "Quel champion", "Banni", "Remake",
                  "Lune de miel, deux listes", "Circuit imposé, quelles parties", "Protections"):
        assert topic in titles


def test_epic_malus_cards():
    """Les épiques font jouer ailleurs, sans empêcher de jouer : un rôle retiré ou attribué, toute l'étape,
    contrôlé par la position enregistrée par Riot."""
    depaysement, siege = malus.get_card("depaysement"), malus.get_card("siege_attribue")
    for card in (depaysement, siege):
        assert card.duration == malus.WHOLE_STAGE and card.penalty == malus.BLANK_PENALTY, card.key
        assert "MatchParticipant.position" in card.check_rule and "vide ou inconnue est en règle" in card.check_rule
        assert "restent à votre charge" in card.effect and "seul compte le rôle" in card.effect, card.key
        assert "échange de rôle en sélection est permis" in card.check_rule, card.key
    # Dépaysement : le rôle le plus joué avant le départ, chacun le sien ; égalité au choix du lanceur
    assert "rôle de prédilection" in depaysement.effect and "avant le départ" in depaysement.effect
    assert "le plus joué" in depaysement.effect and "sans partie comptée, rien ne lui est interdit" in depaysement.effect
    assert "annoncés avec les fiches" in depaysement.effect
    assert "terminées avant Stage.starts_at" in depaysement.check_rule and "ex aequo" in depaysement.check_rule
    assert depaysement.choice == "Le rôle en cas d'égalité"
    # Siège attribué : un joueur nommé, un rôle, chaque partie comptée ; le partenaire reste libre
    assert "chaque partie comptée de l'étape" in siege.effect and "son partenaire reste libre" in siege.effect
    assert "du joueur désigné" in siege.check_rule and siege.choice == "Le joueur visé et son rôle"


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
    voyage = malus.get_card("voyage_organise")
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
    play = " ".join(malus.RULES["play"])
    assert "40 min avant le départ" in play and "Visé par Voyage organisé ou Lune de miel" in play
    assert "3 champions dans l'ordre par joueur visé" in play and "(2 pour Circuit imposé)" in play
    # Riposte : qui arrête quoi, dit pareil dans les règles, les fiches et le mode d'emploi
    assert ("l'Amulette ou Retour à l'envoyeur contre un malus commun, rare ou épique, l'Assurance tous risques "
            "contre n'importe lequel, légendaire comprise") in play
    assert guide["Protections"].startswith("seule l'Assurance tous risques (épique) arrête une légendaire")
    # Le classement qui fait foi est le même partout : le classement d'étape corrigé
    assert "classement d'étape corrigé" in guide["Obtention"]
    assert "classement d'étape corrigé" in " ".join(malus.RULES["earn"])
    assert "Enveloppe piégée" in play and "avec sa caisse du monument" in play
    # Pas de copie des règles générales dans le mode d'emploi : un renvoi
    assert guide["Limites"].startswith("voir « Les limites »")
    assert guide["Main pleine"].startswith("voir « Comment on en gagne »")
    # Personne ne demande à un coéquipier de bannir ou de prendre un champion de la liste
    assert "ni demander à un coéquipier de le bannir ou de le prendre" in guide["Banni"]
    # Seule l'Assurance arrête une légendaire, et le résumé le dit
    assert "contre une légendaire, seule l'Assurance tous risques marche" in malus.SUMMARY[2]
    # Lune de miel : tout le mode d'emploi de Voyage organisé, pour chaque joueur, avec sa liste
    assert "s'applique à chaque joueur avec sa propre liste" in guide["Lune de miel, deux listes"]
    assert "ne peut pas figurer sur les deux listes" in guide["Lune de miel, deux listes"]
    assert "chacun joue le premier disponible de sa propre liste" in guide["Lune de miel, le partenaire"]
    assert "seule sa liste passe à la partie comptée suivante" in guide["Lune de miel, une seule liste disponible"]
    assert "chaque joueur sous Lune de miel" in guide["Trois légendaires"]
    # Circuit imposé : 2 parties, rôles en conflit refusés selon le même calendrier
    assert "les 2 premières parties comptées du duo visé commencées après le départ" in guide["Circuit imposé, quelles parties"]
    assert "deux rôles différents" in guide["Circuit imposé, quels rôles"]
    conflict = guide["Circuit imposé, rôles en conflit"]
    assert "40 min avant le départ" in conflict and "30 min avant le départ" in conflict and "Dépaysement" in conflict


def _card_texts() -> str:
    """Ce que lit le duo visé : accroches, consignes, choix, durées, sanctions, et les légendaires."""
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
    assert "on joue pour gagner" in limits
    for key in ("voyage_organise", "lune_de_miel"):
        assert "on le joue pour gagner" in malus.get_card(key).effect, key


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
    "une caisse de voyage : 60 % commune, 24 % rare, 10 % épique, 6 % légendaire. Dans la rareté tirée, toutes "
    "les fiches ont la même chance, et on peut tirer deux fois la même (sauf une légendaire).",
    "🏮 Lanterne rouge (dernier de l'étape parmi ceux qui ont joué) : caisse de la revanche à la place de la "
    "caisse de voyage, avec 2 fois plus de chances de légendaire (40 % commune, 32 % rare, 16 % épique, "
    "12 % légendaire).",
    "🏛️ Conquérant du monument : en plus de ses points et de sa caisse, une caisse du monument, sans commune "
    "(70 % rare, 18 % épique, 12 % légendaire).",
    "🌟 Légendaires : il y en a 3, et tout le monde peut en tirer une, même le 1er du général. Une seule par "
    "duo, toutes légendaires confondues, et 3 au plus sur la course : ensuite, leur part passe aux épiques. Et "
    "au moins une par course : si aucune n'est sortie avant, la toute dernière caisse de la course en donne une.",
]
OBTENTION = (
    "une légendaire peut sortir de toutes les caisses : 6 % dans la caisse de voyage, 12 % dans celles de la "
    "revanche (lanterne rouge) et du monument, puis l'une des 3 au hasard, chacune avec la même chance. Une "
    "seule par duo, 3 au plus sur la course et au moins une : voir « Comment on en gagne ». La lanterne rouge "
    "et le conquérant du monument suivent le classement d'étape corrigé publié par l'organisateur, celui qui "
    "fait foi."
)


def test_crate_kinds_are_consistent():
    kinds = malus.CRATE_KINDS
    keys = [kind.key for kind in kinds]
    assert keys == [malus.CRATE_TRAVEL, malus.CRATE_REVENGE, malus.CRATE_MONUMENT] and len(set(keys)) == 3
    legendary, epic, rare, common = malus.RARITY_LEGENDARY, malus.RARITY_EPIC, malus.RARITY_RARE, malus.RARITY_COMMON
    for kind in kinds:
        assert sum(pct for _, pct in kind.odds) == 100, kind.key
        assert [rarity for rarity, _ in kind.odds] == list(malus.RARITY_LABELS), kind.key
        assert all(isinstance(pct, int) and pct >= 0 for _, pct in kind.odds), kind.key
        # Plus rare, moins probable : par rareté, et pour chaque fiche de la rareté
        assert kind.pct(legendary) < kind.pct(epic) < kind.pct(rare), kind.key
        per_card = [kind.pct(r) / len(malus.card_pool(r)) for r in (rare, epic, legendary)]
        assert per_card == sorted(per_card, reverse=True) and len(set(per_card)) == 3, kind.key
        assert kind.emoji and kind.name and kind.who and malus.get_crate_kind(kind.key) is kind
    travel, revenge, monument = (malus.get_crate_kind(key) for key in keys)
    # « 2 fois plus de chances de légendaire » est écrit en dur dans les règles
    assert revenge.pct(legendary) == 2 * travel.pct(legendary)
    assert (travel.odds, revenge.odds, monument.odds) == (
        ((common, 60), (rare, 24), (epic, 10), (legendary, 6)),
        ((common, 40), (rare, 32), (epic, 16), (legendary, 12)),
        ((common, 0), (rare, 70), (epic, 18), (legendary, 12)),
    )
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
        assert [o["cards"] for o in data["odds"]] == [8, 3, 3, 3]
    assert crates["legendary_max"] == malus.LEGENDARY_MAX == 3 and crates["hand_limit"] == malus.HAND_LIMIT == 2
    assert crates["legendary_once_per_team"] is True and crates["legendary_guaranteed"] is True
    assert crates["reel"] == {"length": 64, "win_index": 56, "start_index": 5, "stop_max": 0.38}
    assert crates["timing"] == {"intro_ms": 2400, "roll_ms": 7000, "settle_ms": 800, "hold_ms": 4000,
                                "epic_hold_ms": 5000, "legendary_hold_ms": 6000}
    # Les textes en pourcentage sont générés depuis CRATE_KINDS et LEGENDARY_MAX
    assert malus.odds_text(malus.CRATE_TRAVEL) == "60 % commune, 24 % rare, 10 % épique, 6 % légendaire"
    assert malus.odds_text(malus.CRATE_MONUMENT) == "70 % rare, 18 % épique, 12 % légendaire"
    earn = malus.RULES["earn"]
    assert malus.odds_text(malus.CRATE_TRAVEL) in " ".join(earn)
    assert earn[1:5] == EARN_CRATES
    assert dict(malus.LEGENDARY_GUIDE)["Obtention"] == OBTENTION


def test_legendary_guide_follows_the_crates():
    titles = [title for title, _ in malus.LEGENDARY_GUIDE]
    assert len(titles) == 31 and len(set(titles)) == 31
    assert titles[0] == "Trois légendaires"
    assert titles[-6:] == ["Protections", "Limites", "Tirée par le 1er du général", "Obtention", "Déjà tirée",
                           "Main pleine"]
    # Voyage organisé d'abord (tout son mode d'emploi), puis Lune de miel, puis Circuit imposé
    lune = [i for i, title in enumerate(titles) if title.startswith("Lune de miel")]
    circuit = [i for i, title in enumerate(titles) if title.startswith("Circuit imposé")]
    assert len(lune) == 3 and len(circuit) == 4 and titles.index("Contrôle à la main") < lune[0]
    assert max(lune) < min(circuit) < max(circuit) < titles.index("Protections")
    guide = dict(malus.LEGENDARY_GUIDE)
    assert "Détenteur passé 1er du général" not in guide
    assert "sa place au général ne change rien" in guide["Tirée par le 1er du général"]
    assert "ni la même ni une autre" in guide["Déjà tirée"] and "leur part passe aux épiques" in guide["Déjà tirée"]
    assert "parmi les 3 de la course" in guide["Main pleine"]
    limits = " ".join(malus.RULES["limits"])
    # La cible d'une légendaire ne dépend pas de la place du lanceur : les limites d'un malus, rien de plus
    assert "avec les mêmes limites qu'un malus" in limits and limits.count("Les légendaires sont à part") == 1
    assert "devant ou derrière" not in limits and "classé devant" not in limits
    assert "intouchable, légendaire comprise" in limits
    assert "retirée des caisses" in malus.get_card("sac_a_dos_leste").check_rule
    assert "ouvre sa caisse en direct" in malus.INTRO and "que tout le monde peut tirer" in malus.INTRO
    assert "les trois légendaires" in malus.INTRO and "les épiques" in malus.INTRO
    assert malus.SUMMARY[0].startswith("Ouvre ta caisse")


def test_effective_odds_and_pools():
    # Légendaire fermée (une par duo, plafond) : sa part passe aux épiques, rien ne change ailleurs
    for key, closed in ((malus.CRATE_TRAVEL, [60, 24, 16, 0]), (malus.CRATE_REVENGE, [40, 32, 28, 0]),
                        (malus.CRATE_MONUMENT, [0, 70, 30, 0])):
        base = malus.effective_odds(key)
        assert base == list(malus.get_crate_kind(key).odds)
        shut = malus.effective_odds(key, legendary_open=False)
        assert [rarity for rarity, _ in shut] == list(malus.RARITY_LABELS)
        assert [pct for _, pct in shut] == closed and sum(closed) == 100
        for legendary_open in (True, False):
            for games_per_day in (10, 0):
                odds = malus.crate_card_odds(key, legendary_open=legendary_open, games_per_day=games_per_day)
                assert abs(sum(p for _, p in odds) - 1) < 1e-9 and all(p > 0 for _, p in odds)
                assert all((k in dict(odds)) is legendary_open for k in malus.LEGENDARY_KEYS)
                assert all(k in dict(odds) for k in malus.card_pool(malus.RARITY_EPIC))
    assert [len(malus.card_pool(r)) for r in malus.RARITY_LABELS] == [8, 3, 3, 3]
    assert "sac_a_dos_leste" in malus.card_pool(malus.RARITY_COMMON, 10)
    assert "sac_a_dos_leste" not in malus.card_pool(malus.RARITY_COMMON, 0)
    assert malus.card_pool(malus.RARITY_LEGENDARY) == list(malus.LEGENDARY_KEYS)
    assert malus.card_pool(malus.RARITY_EPIC) == ["depaysement", "siege_attribue", "assurance_tous_risques"]
    # Chances par fiche annoncées : 7,5 % par commune (60/7 sans Sac à dos lesté), 8 % par rare,
    # 3,33 % par épique, 2 % par légendaire
    travel = dict(malus.crate_card_odds(malus.CRATE_TRAVEL))
    assert round(travel["peage"], 6) == 0.075 and round(travel["auto_stop"], 6) == 0.08
    assert round(travel["depaysement"], 6) == round(0.1 / 3, 6)
    assert all(round(travel[key], 6) == 0.02 for key in malus.LEGENDARY_KEYS)
    assert round(dict(malus.crate_card_odds(malus.CRATE_TRAVEL, games_per_day=0))["peage"], 6) == round(0.6 / 7, 6)
    revenge = dict(malus.crate_card_odds(malus.CRATE_REVENGE))
    assert all(round(revenge[key], 6) == 0.04 for key in malus.LEGENDARY_KEYS)
    monument = dict(malus.crate_card_odds(malus.CRATE_MONUMENT))
    assert "peage" not in monument and round(monument["auto_stop"], 4) == 0.2333
    assert round(monument["assurance_tous_risques"], 6) == 0.06
    # Fermée : chaque épique prend un tiers de la part légendaire (voyage : 16 % / 3)
    closed = dict(malus.crate_card_odds(malus.CRATE_TRAVEL, legendary_open=False))
    assert round(closed["siege_attribue"], 6) == round(0.16 / 3, 6) and round(closed["auto_stop"], 6) == 0.08
    with pytest.raises(ValueError):
        malus.effective_odds("coffre")


def test_no_trace_of_the_old_legendary_rules():
    text = json.dumps(malus.catalogue(), ensure_ascii=False).lower()
    for old in ("exemplaire", "3 derniers", "classé devant", "bas du classement", "détenteur passé",
                "ne la gagne qu'une fois", "restent secrètes", "pioche"):
        assert old not in text, old
