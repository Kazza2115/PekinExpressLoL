"""Fiches malus de la course par étapes : catalogue, règles et chances des caisses.

Un duo tire ses fiches dans des caisses à l'arrivée des étapes et les joue sur un AUTRE duo pour
l'étape suivante. Ce module porte le catalogue (textes affichés sur l'accueil, la page Règles et la
page Caisse) et les chances des caisses (`CRATE_KINDS`, `effective_odds`, `card_pool`), source
unique des pourcentages affichés et du tirage (`services.crates`). Le moteur des effets (fiche
jouée, riposte, contrôle des parties) n'existe pas encore : l'organisateur annonce et contrôle les
fiches jouées, et les textes le disent.
Le futur moteur s'appuiera sur les clés et sur `check_rule`, qui décrit le contrôle exact à partir
des données d'une partie (il devra aussi stocker, pour la légendaire, le joueur visé, la liste
ordonnée des champions, rayures et remplaçants compris, telle qu'annoncée 30 min avant le départ).

Principes retenus (voir docs/v2-course.md) :
- un malus pimente mais ne décide pas seul de la course (de l'ordre d'une place d'étape au plus) ;
- jouer autrement plutôt que jouer moins : la plupart des malus sortent le duo de sa zone de confort
  (rôle interdit ou imposé, champion confisqué ou imposé, contrainte de jeu, objectif) sans
  l'empêcher de jouer. Une seule fiche retire une partie (Sac à dos lesté, −1), aucune ne retire
  du temps de jeu, hors esquive choisie par le duo ;
- jamais de sabotage : les 3 coéquipiers aléatoires passent avant la course (ni AFK, ni feed, ni
  build troll, rien qui viole les règles Riot). Rôle ou champion imposé, on joue pour gagner ;
- 9 malus sur 10 vérifiables avec les données stockées (`MatchParticipant`, et `Match.raw_json`
  pour les bans et les champions des 10 joueurs) ; la Carte postale reste sur l'honneur. Les deux
  protections ne se contrôlent qu'à l'heure (`Stage.starts_at`) : leur fiche n'affiche pas la puce
  « Vérifiable par les stats » ;
- une seule sanction : la « partie blanche » (quota consommé, victoire à 0 LP, défaite qui fait
  perdre ses LP normalement, ni mission ni monument) ;
- trois raretés : commune, rare, et une légendaire (Voyage organisé : le lanceur choisit le champion
  d'un joueur du duo visé pour une partie), que tout duo peut tirer dans une caisse (une seule par
  duo, 3 au plus et au moins une par course) et qu'aucune protection n'arrête. Ses cas limites sont
  dans `LEGENDARY_GUIDE`.
Vocabulaire : « vous » s'adresse au duo visé (accroches, consignes), « tu » au joueur qui tient
la fiche (protections, résumé).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

KIND_MALUS = "malus"
KIND_PROTECTION = "protection"
RARITY_COMMON = "commune"
RARITY_RARE = "rare"
RARITY_LEGENDARY = "légendaire"
CHECK_BOT = "bot"
CHECK_HONOR = "honneur"

KIND_LABELS = {KIND_MALUS: "Malus", KIND_PROTECTION: "Protection"}
# Ordre d'affichage des fiches (race-sections.js les trie dans cet ordre, transmis en liste par
# catalogue()["order"]) : la légendaire en dernier
RARITY_LABELS = {RARITY_COMMON: "Commune", RARITY_RARE: "Rare", RARITY_LEGENDARY: "Légendaire"}
# Le contrôle automatique n'existe pas encore : « vérifiable », pas « vérifiée par le bot »
CHECK_LABELS = {CHECK_BOT: "Vérifiable par les stats", CHECK_HONOR: "Sur l'honneur"}

# --------------------------------------------------------------------------- #
# Caisses (« La caisse Fret Express ») : chances par rareté, source unique des textes et du tirage
# --------------------------------------------------------------------------- #
CRATE_TRAVEL, CRATE_REVENGE, CRATE_MONUMENT = "voyage", "revanche", "monument"
CRATE_NAME = "La caisse Fret Express"


@dataclass(frozen=True)
class CrateKind:
    """Une sorte de caisse : qui l'ouvre et ses chances par rareté (en %, somme 100)."""

    key: str
    emoji: str
    name: str
    who: str  # qui l'ouvre (texte affiché)
    odds: tuple[tuple[str, int], ...]  # (rareté, %) dans l'ordre de RARITY_LABELS

    def pct(self, rarity: str) -> int:
        return next((pct for key, pct in self.odds if key == rarity), 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "emoji": self.emoji,
            "name": self.name,
            "who": self.who,
            "odds": [
                {
                    "rarity": rarity,
                    "label": RARITY_LABELS[rarity],
                    "pct": pct,
                    "cards": sum(1 for card in CARDS if card.rarity == rarity),
                }
                for rarity, pct in self.odds
            ],
        }


CRATE_KINDS: tuple[CrateKind, ...] = (
    CrateKind(
        CRATE_TRAVEL,
        "📦",
        "Caisse de voyage",
        "Chaque duo qui a joué l'étape",
        ((RARITY_COMMON, 70), (RARITY_RARE, 24), (RARITY_LEGENDARY, 6)),
    ),
    CrateKind(
        CRATE_REVENGE,
        "🏮",
        "Caisse de la revanche",
        "La lanterne rouge, à la place de sa caisse de voyage",
        ((RARITY_COMMON, 50), (RARITY_RARE, 38), (RARITY_LEGENDARY, 12)),
    ),
    CrateKind(
        CRATE_MONUMENT,
        "🏛️",
        "Caisse du monument",
        "Le conquérant du monument, en plus de sa caisse",
        ((RARITY_COMMON, 0), (RARITY_RARE, 88), (RARITY_LEGENDARY, 12)),
    ),
)
LEGENDARY_MAX = 3  # légendaires tirées au plus sur la course
LEGENDARY_ONCE_PER_TEAM = True  # un duo ne la tire qu'une fois (même jouée ou défaussée)
LEGENDARY_GUARANTEED = True  # toute dernière caisse de la course si aucune n'est sortie
HAND_LIMIT = 2  # fiches en main au plus (une caisse peut faire déborder la main)
# Le tapis : 64 tuiles, la gagnante en 56, départ sous le portique en 5, arrêt décalé d'au plus
# 0,38 tuile autour du centre de la gagnante
REEL_LENGTH, REEL_WIN_INDEX, REEL_START_INDEX, REEL_STOP_MAX = 64, 56, 5, 0.38
CRATE_TIMING_MS = {"intro_ms": 2400, "roll_ms": 7000, "settle_ms": 800, "hold_ms": 4000, "legendary_hold_ms": 6000}

# Définition (une seule fois, en note sous les règles) et sanction des fiches qui la mettent en jeu
BLANK_GAME = (
    "Une partie qui enfreint un malus devient une « partie blanche » : elle compte dans le quota, une "
    "victoire rapporte 0 LP, une défaite fait perdre ses LP normalement, et elle ne valide ni mission "
    "ni monument (elle ne compte pas dans la progression d'un monument en plusieurs parties)."
)
BLANK_PENALTY = "Partie blanche pour chaque partie en infraction."
WHOLE_STAGE = "Toute l'étape"
RIPOSTE = "En riposte, dans l'heure avant le départ (gardée en main sinon)."


@dataclass(frozen=True)
class MalusCard:
    key: str
    emoji: str
    name: str
    tagline: str
    effect: str
    duration: str
    penalty: str
    check: str  # CHECK_BOT / CHECK_HONOR
    check_rule: str  # contrôle exact (pour le moteur et l'organisateur)
    kind: str = KIND_MALUS
    rarity: str = RARITY_COMMON
    choice: str | None = None  # ce que le lanceur choisit en jouant la fiche
    penalty_label: str | None = None  # intitulé de `penalty` (« Sanction » ou « Attention » sinon)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind_label"] = KIND_LABELS[self.kind]
        data["rarity_label"] = RARITY_LABELS[self.rarity]
        data["check_label"] = CHECK_LABELS[self.check]
        return data


CARDS: tuple[MalusCard, ...] = (
    MalusCard(
        key="visa_refuse",
        emoji="🛂",
        name="Visa refusé",
        tagline="Désolé, ce rôle n'est pas sur votre passeport.",
        effect=(
            "Le lanceur interdit un rôle (Top, Jungle, Mid, ADC ou Support) aux deux joueurs du duo "
            "visé pendant toute l'étape. Évitez-le en file. Si l'autofill vous y envoie, échangez "
            "de rôle en sélection des champions avec un coéquipier d'accord, ou esquivez (les LP et "
            "l'attente de l'esquive restent à votre charge) : seul compte le rôle réellement joué."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "Partie blanche si la position d'un des deux joueurs (MatchParticipant.position, "
            "c'est-à-dire le teamPosition enregistré par Riot : TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY) "
            "est le rôle interdit ; une position vide ou inconnue est en règle. Seul compte le rôle "
            "joué, pas celui demandé en file : un échange de rôle en sélection est donc permis."
        ),
        choice="Le rôle interdit",
    ),
    MalusCard(
        key="valise_perdue",
        emoji="🧳",
        name="Valise perdue",
        tagline="Votre champion fétiche est resté à la consigne.",
        effect=(
            "Le lanceur confisque à chaque joueur du duo visé un champion que ce joueur a déjà joué en "
            "Solo/Duo pendant la course : ce champion lui est interdit toute l'étape."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "Pour chaque partie comptée du duo visé, champion_name ≠ champion confisqué au joueur "
            "(player_id). Le champion choisi doit figurer dans ses parties Solo/Duo de la course, hors "
            "remake ; un joueur sans partie Solo/Duo pendant la course n'a rien à confisquer."
        ),
        choice="Un champion par joueur visé",
    ),
    MalusCard(
        key="globe_trotter",
        emoji="🌍",
        name="Globe-trotter",
        tagline="Jamais plus de deux nuits dans le même hôtel !",
        effect=(
            "Sur l'étape, chaque joueur du duo visé ne peut jouer un même champion que dans 2 parties "
            "comptées : pour 10 parties, il lui faut au moins 5 champions."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "Pour chaque joueur du duo visé, dans l'ordre de game_end des parties comptées de l'étape : "
            "partie blanche si son champion_name figure déjà dans 2 de ses parties comptées précédentes "
            "de l'étape (parties blanches comprises)."
        ),
    ),
    MalusCard(
        key="peage",
        emoji="🛣️",
        name="Péage",
        tagline="Pas d'autoroute sans payer : une pink toutes les 10 min.",
        effect=(
            "Dans chaque partie, chacun des deux joueurs visés achète au moins 1 balise de contrôle par "
            "tranche complète de 10 minutes de jeu (2 pour une partie de 25 minutes, 3 pour 30). Ça "
            "coûte de l'or au duo, et les coéquipiers y gagnent de la vision."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "En règle si control_wards_bought ≥ game_duration // 600 pour les deux joueurs (donnée "
            "absente : en règle)."
        ),
    ),
    MalusCard(
        key="enveloppe_piegee",
        emoji="✉️",
        name="Enveloppe piégée",
        tagline="La mission du soir ? Faites-la deux fois.",
        effect=(
            "Le duo visé doit réussir la mission du soir dans deux parties comptées différentes pour "
            "toucher ses points de mission."
        ),
        duration=WHOLE_STAGE,
        penalty="Une seule réussite (ou aucune) : pas de points de mission pour l'étape.",
        check=CHECK_BOT,
        check_rule="Points de mission seulement si mission.check est vrai sur au moins 2 parties comptées distinctes de l'étape.",
    ),
    MalusCard(
        key="carte_postale",
        emoji="📮",
        name="Carte postale",
        tagline="Bons baisers de la défaite !",
        effect=(
            "Après chaque défaite comptée, le duo visé poste dans les 10 minutes une carte postale sur "
            "le Discord de la course : « Bons baisers de [ville] », une capture de la fin de partie "
            "(ou du 📊 Tableau du site) et une phrase taquine (mais gentille) écrite par le lanceur et "
            "validée par l'organisateur."
        ),
        duration=WHOLE_STAGE,
        penalty=(
            "Le lanceur la poste à votre place, avec la capture du 📊 Tableau de la partie sur le site "
            "et une phrase de son cru, cette fois sans obligation d'être gentille (l'organisateur "
            "n'écarte que l'insulte). Aucun point en jeu."
        ),
        penalty_label="Carte oubliée",
        check=CHECK_HONOR,
        check_rule=(
            "Sur l'honneur : les défaites (win = false) sont connues et le duo peut être rappelé, mais "
            "personne ne lit le salon automatiquement. L'organisateur relève les oublis, et le lanceur "
            "poste alors la carte à la place du duo."
        ),
        choice="La phrase de la carte postale",
    ),
    MalusCard(
        key="sac_a_dos_leste",
        emoji="🎒",
        name="Sac à dos lesté",
        tagline="Un caillou dans le sac : une partie de moins.",
        effect=(
            "Le duo visé a 1 partie comptée de moins sur l'étape (par exemple 10 → 9). Le joker "
            "fonctionne normalement."
        ),
        duration=WHOLE_STAGE,
        penalty=(
            "Ne pèse que si vous atteignez le quota : au-delà du quota réduit (9 pour un quota de 10), "
            "les parties sont hors quota, sans LP, mission ni monument."
        ),
        penalty_label="À savoir",
        check=CHECK_BOT,
        check_rule=(
            "Pour ce duo et cette étape, split_stage_quota utilise games_per_day − 1 (au moins 1), "
            "plus les parties du joker s'il est activé. À la main, sans joker : si le duo a N parties "
            "comptées sur le site (N = quota), la N-ième dans l'ordre de game_end passe hors quota et "
            "sort du total de l'étape (LP gagnés ou perdus, mission, monument) ; avec moins de N "
            "parties comptées, rien ne change. Avec joker : refaire le décompte avec N − 1 parties, "
            "puis celles du joker terminées après son activation. Quota désactivé "
            "(games_per_day ≤ 0) : la fiche est retirée des caisses."
        ),
    ),
    MalusCard(
        key="amulette",
        emoji="🧿",
        name="L'Amulette",
        tagline="Pas aujourd'hui : l'Amulette brille.",
        effect=(
            "Annule un malus joué contre ton duo, sauf la légendaire. Le malus est défaussé, et le "
            "lanceur a quand même utilisé son malus de l'étape."
        ),
        duration=RIPOSTE,
        penalty=(
            "Jouée après le départ : trop tard, le malus s'applique et l'Amulette reste en main. "
            "Contre la légendaire, elle ne fait rien : garde-la."
        ),
        check=CHECK_BOT,
        check_rule=(
            "Jouée avant Stage.starts_at contre un malus commun ou rare : le malus est marqué annulé et "
            "n'est pas contrôlé. Contre la légendaire : refusée, l'Amulette reste en main."
        ),
        kind=KIND_PROTECTION,
    ),
    MalusCard(
        key="place_reservee",
        emoji="💺",
        name="Place réservée",
        tagline="Une place vous attend, et ce n'est pas la vôtre.",
        effect=(
            "Le lanceur réserve un rôle (Top, Jungle, Mid, ADC ou Support) au duo visé : dans chaque "
            "partie, l'un de vous deux doit le jouer, peu importe lequel (ça peut changer d'une partie "
            "à l'autre). Mettez-le en premier choix en file ; si l'autofill vous en écarte, échangez de "
            "rôle en sélection des champions avec un coéquipier d'accord, ou esquivez (les LP et "
            "l'attente de l'esquive restent à votre charge)."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "En règle si la position (MatchParticipant.position, teamPosition) d'au moins un des deux "
            "joueurs est le rôle réservé, ou si l'une des deux positions est vide ou inconnue ; sinon, "
            "partie blanche."
        ),
        rarity=RARITY_RARE,
        choice="Le rôle réservé",
    ),
    MalusCard(
        key="auto_stop",
        emoji="👍",
        name="Auto-stop",
        tagline="On monte dans votre voiture, merci pour les LP !",
        effect=(
            "Le lanceur monte en stop dans la voiture du duo visé : les LP de la première victoire "
            "comptée de ce duo sur l'étape passent au compteur d'étape du lanceur (30 LP au maximum)."
        ),
        duration="Toute l'étape, jusqu'à la première victoire comptée du duo visé",
        penalty=(
            "Sans victoire comptée du duo visé, ou si le lanceur ne joue aucune partie comptée de "
            "l'étape, rien ne se passe. Le transfert compte au classement de l'étape."
        ),
        penalty_label="À savoir",
        check=CHECK_BOT,
        check_rule=(
            "Première partie comptée du duo visé avec win = true (ordre de game_end, hors parties "
            "blanches) : X = min(somme des counted_lp des deux joueurs, double LP déjà retiré, 30) ; "
            "un LP en attente compte 0. X passe du duo visé au lanceur. Pas de transfert si le "
            "lanceur n'a aucune partie comptée sur l'étape."
        ),
        rarity=RARITY_RARE,
    ),
    MalusCard(
        key="retour_a_l_envoyeur",
        emoji="🪃",
        name="Retour à l'envoyeur",
        tagline="Colis refusé : retour à l'expéditeur !",
        effect=(
            "Le malus joué contre ton duo frappe le duo qui l'a envoyé, pour la même étape, et c'est "
            "toi qui fais les choix de la fiche. Un malus renvoyé ne peut plus être annulé ni renvoyé. "
            "Sans effet contre la légendaire."
        ),
        duration=f"{RIPOSTE} Le malus renvoyé dure toute l'étape.",
        penalty="Jouée après le départ : trop tard, le malus s'applique à ton duo et la fiche reste en main.",
        check=CHECK_BOT,
        check_rule=(
            "Jouée avant Stage.starts_at contre un malus commun ou rare : la cible devient le lanceur, "
            "et le duo qui renvoie prend sa place (il donne ses choix à l'organisateur avant le départ ; "
            "c'est lui qui touche les LP d'un Auto-stop renvoyé). Le malus renvoyé est annulé si le "
            "lanceur a déjà reçu un malus pour l'étape (un malus reçu par étape) ou s'il est dernier du "
            "classement général (intouchable). Contre la légendaire : refusée, la fiche reste en main."
        ),
        kind=KIND_PROTECTION,
        rarity=RARITY_RARE,
    ),
    MalusCard(
        key="voyage_organise",
        emoji="🗺️",
        name="Voyage organisé",
        tagline="Le guide a déjà choisi votre champion.",
        effect=(
            "Le lanceur désigne l'un des deux joueurs du duo visé et choisit son champion pour une "
            "partie. Il en donne 3, dans l'ordre : le joueur visé joue le premier qui n'est ni banni "
            "ni pris par l'un des 8 joueurs hors de votre duo. Rôle où il se joue, runes et build "
            "sérieux : on le joue pour gagner."
        ),
        duration=(
            "1 partie : la première partie comptée du duo visé commencée après le départ (reportée à "
            "la suivante si aucun champion de la liste n'est disponible)."
        ),
        penalty=(
            "Partie blanche si le joueur visé joue un autre champion que le premier disponible de sa "
            "liste. La fiche est alors consommée."
        ),
        check=CHECK_BOT,
        check_rule=(
            "Partie du Voyage = première partie comptée du duo visé sur l'étape avec game_start ≥ "
            "Stage.starts_at (ordre de game_end ; un remake, une partie hors étape ou une esquive n'en "
            "sont pas). Liste = la liste définitive annoncée 30 min avant le départ : les 3 champions "
            "du lanceur, dans l'ordre, moins ceux rayés (non possédés, refusés, désactivés par Riot, "
            "confisqués par Valise perdue, injouables dans les rôles laissés par un autre malus), plus "
            "les remplaçants en fin de liste. Dans Match.raw_json, un champion est indisponible s'il "
            "figure dans info.teams[].bans[].championId (l'une ou l'autre équipe ; −1 = pas de ban) ou "
            "chez l'un des 8 participants hors du duo (info.participants[].championId ; Data Dragon "
            "fait le lien entre id et nom) ; le champion du partenaire ne compte pas. En règle si le "
            "championId du joueur visé est le premier disponible de la liste ; si aucun n'est "
            "disponible, partie en règle et le Voyage passe à la partie comptée suivante ; dans tous "
            "les autres cas, partie blanche et fiche consommée."
        ),
        rarity=RARITY_LEGENDARY,
        choice="Le joueur visé et 3 champions, dans l'ordre",
    ),
)


# Aides du texte des règles (les fonctions publiques `get_crate_kind`, `odds_text`… sont plus bas)
def _crate(key: str) -> CrateKind:
    return next(kind for kind in CRATE_KINDS if kind.key == key)


def _pct(kind_key: str, rarity: str) -> int:
    return _crate(kind_key).pct(rarity)


def _odds(kind_key: str) -> str:
    return ", ".join(f"{pct} % {rarity}" for rarity, pct in _crate(kind_key).odds if pct > 0)


_TRAVEL, _REVENGE, _MONUMENT = _crate(CRATE_TRAVEL), _crate(CRATE_REVENGE), _crate(CRATE_MONUMENT)

# Les fiches en trois temps, avant le détail des règles (« En bref »)
SUMMARY: tuple[str, ...] = (
    "Ouvre ta caisse à l'arrivée d'une étape : elle te donne une fiche au hasard.",
    "Joue-la sur un autre duo avant le départ suivant.",
    "Il joue sous la contrainte, sauf s'il riposte avec une protection (rien n'arrête la légendaire).",
)

# Les pourcentages et le plafond de la légendaire viennent de CRATE_KINDS et LEGENDARY_MAX (« 2 fois
# plus » est écrit en dur : un test vérifie que la revanche double bien la chance de légendaire)
RULES: dict[str, list[str]] = {
    "earn": [
        "La 1re étape se court sans fiche : tout le monde découvre le format.",
        f"{_TRAVEL.emoji} À chaque arrivée, sauf la dernière, chaque duo qui a joué l'étape (au moins une partie comptée) ouvre une caisse de voyage : {_odds(CRATE_TRAVEL)}. Dans la rareté tirée, toutes les fiches ont la même chance, et on peut tirer deux fois la même (sauf la légendaire).",
        f"{_REVENGE.emoji} Lanterne rouge (dernier de l'étape parmi ceux qui ont joué) : caisse de la revanche à la place de la caisse de voyage, avec 2 fois plus de chances de légendaire ({_odds(CRATE_REVENGE)}).",
        f"{_MONUMENT.emoji} Conquérant du monument : en plus de ses points et de sa caisse, une caisse du monument, sans commune ({_odds(CRATE_MONUMENT)}).",
        f"🌟 Légendaire : tout le monde peut la tirer, même le 1er du général. Une seule par duo et {LEGENDARY_MAX} au plus sur la course : ensuite, sa part passe aux rares. Et au moins une par course : si aucune n'est sortie avant, la toute dernière caisse de la course la donne.",
        "L'organisateur ouvre les caisses en direct sur la page Caisse, une par une, dans un ordre tiré au sort, une fois l'étape définitive et le classement d'étape corrigé publié (au plus tard 2 h avant le départ suivant). C'est le site qui tire la fiche, et une caisse ouverte est acquise.",
        "Tout est public : chacun voit ce que les autres tirent et gardent en main. Seul reste secret ce qu'on joue (la fiche, sa cible, ses choix), jusqu'au dévoilement.",
        "2 fiches en main au maximum, légendaire comprise. Une caisse peut faire déborder la main : il faut revenir à 2 au plus tard 1 h avant le départ, en jouant ou en défaussant (au choix). Une fiche défaussée est perdue, comme les fiches non jouées à l'arrivée finale.",
    ],
    "play": [
        "Le lanceur, c'est le duo qui joue la fiche ; le duo visé, celui qui la subit.",
        "Avant l'étape suivante, au plus tard 1 h avant le départ : le lanceur donne en privé à l'organisateur la fiche, le duo visé et ses choix (rôle, champions, phrase ; pour la légendaire, le joueur visé et 3 champions dans l'ordre).",
        "1 h avant le départ, les fiches sont dévoilées : chaque malus est annoncé sur Discord avec son expéditeur. Il faut assumer !",
        "Pendant cette heure, le duo visé peut riposter avec l'Amulette ou Retour à l'envoyeur, sauf contre la légendaire. Visé par la légendaire, le joueur signale à l'organisateur, au plus tard 40 min avant le départ, les champions de sa liste qu'il ne possède pas.",
        "Au départ, le malus s'applique pour toute l'étape, la légendaire pour une seule partie. L'organisateur contrôle les parties comptées avec les données du site et crie « 🚓 Contrôle de police ! » en cas d'infraction.",
        "Le site tire les caisses mais n'applique pas encore les fiches : à l'arrivée, l'organisateur publie sur Discord le classement d'étape corrigé (parties blanches, Sac à dos lesté, Auto-stop, Enveloppe piégée) et le général qui en découle. Un monument conquis dans une partie blanche passe, avec sa caisse du monument, au duo suivant qui l'a réussi, sinon personne ne le marque. C'est ce classement qui fait foi, pour les points comme pour les caisses.",
        "Une fiche ne sert qu'une fois.",
    ],
    "limits": [
        "Un duo joue au plus 1 malus par étape (les protections en plus) et en reçoit au plus 1 : le premier envoyé s'applique, les suivants reviennent dans la main de leur lanceur.",
        "La légendaire est à part : elle se joue en plus du malus de l'étape, sur un autre duo, avec les mêmes limites qu'un malus et jamais sur celui que vise son autre malus. Elle peut s'ajouter au malus que ce duo reçoit. Un duo reçoit au plus une légendaire par étape : une deuxième revient dans la main de son lanceur.",
        "Jamais deux fois la même cible d'affilée, jamais son propre duo, légendaire comprise.",
        "Le dernier du classement général est intouchable, légendaire comprise : pas d'acharnement.",
        "Fair-play d'abord : aucune fiche ne demande de perdre, de feeder, d'être AFK ou de faire un build troll. Rôle ou champion imposé, on joue pour gagner. Tout anti-jeu rend la partie blanche.",
        "Fait foi ce que Riot enregistre pour la partie (champion, rôle joué, bans, achats, durée), et une donnée absente profite au duo visé. Seules les parties comptées sont contrôlées : un remake ou une partie hors quota ne compte ni pour ni contre.",
        "L'organisateur tranche les cas imprévus (champion désactivé par Riot, phrase trop méchante…).",
    ],
}

INTRO = (
    "Nouveauté de cette édition, les fiches malus. À l'arrivée des étapes, chaque duo ouvre sa caisse en "
    "direct et y gagne une fiche. Jouée sur un autre duo, elle le sort de sa zone de confort pendant une "
    "étape (rôle interdit, champion confisqué, mission à faire deux fois…). À lui de gagner quand même. Et "
    "la légendaire, que tout le monde peut tirer, choisit le champion d'un adversaire pour une partie."
)

# La légendaire au cas par cas : (question, réponse), affiché replié sous les fiches
LEGENDARY_KEY = "voyage_organise"
LEGENDARY_GUIDE_TITLE = "Voyage organisé, le mode d'emploi"
LEGENDARY_GUIDE: tuple[tuple[str, str], ...] = (
    ("Quel joueur", "le lanceur le nomme en jouant la fiche, et lui seul doit jouer le champion. Son partenaire joue ce qu'il veut, sans prendre le champion que le visé doit jouer."),
    ("Quelle partie", "la première partie comptée du duo visé commencée après le départ, dans l'ordre de fin (jouée à deux en Solo/Duo, dans la même équipe, hors remake). Ni le lanceur ni le duo ne choisissent le moment. Une partie commencée avant le départ et terminée après compte normalement pour l'étape, mais ce n'est jamais celle du Voyage. Une partie jouée sans son partenaire ou en Flex ne compte pas et ne consomme pas la fiche."),
    ("Quel champion", "le lanceur en donne 3, dans l'ordre. Le joueur visé joue le premier de la liste qui n'est ni banni ni pris par l'un des 8 joueurs hors du duo ; jouer le 2e alors que le 1er était libre rend la partie blanche. Le lanceur choisit des champions qui se jouent sérieusement dans au moins un rôle : l'organisateur refuse un choix qui reviendrait à saboter."),
    ("Calendrier", "1 h avant le départ, la liste est dévoilée avec les fiches. Au plus tard 40 min avant le départ, le joueur visé signale ses champions non possédés, et l'organisateur ceux qu'il refuse. Le lanceur a 10 minutes pour remplacer chaque champion rayé ou refusé (le remplaçant va en fin de liste), et le joueur jusqu'à l'annonce pour signaler un remplaçant qu'il ne possède pas. 30 min avant le départ, l'organisateur annonce la liste définitive : elle ne bouge plus, même si un malus qui a rayé un champion est ensuite annulé ou renvoyé."),
    ("Banni", "un ban de l'une ou l'autre équipe rend le champion indisponible, même un ban de votre propre équipe, puisque Riot n'enregistre pas lequel des cinq joueurs a banni. En retour, le duo visé s'engage sur l'honneur à ne jamais bannir un champion de la liste, ni demander à un coéquipier de le bannir ou de le prendre."),
    ("Pris par un autre joueur", "un champion joué par l'un des 8 joueurs hors du duo (coéquipier inconnu ou adversaire) est indisponible, sans chercher qui l'a choisi en premier : Riot n'enregistre pas l'ordre des choix. Le joueur visé peut échanger son ordre de sélection avec un coéquipier pour choisir plus tôt."),
    ("Pris par le partenaire de duo", "il ne compte jamais comme indisponible : si le partenaire prend le champion que le visé doit jouer, la partie est blanche. Les autres champions de la liste lui restent permis."),
    ("Aucun de la liste disponible (bannis ou pris)", "la partie compte normalement, et le Voyage passe à la partie comptée suivante, avec la même liste, jusqu'à la fin de l'étape. Jamais réalisé à l'arrivée : la fiche est consommée."),
    ("Champion non possédé", "le site ne connaît pas les collections, et personne n'est obligé d'acheter un champion. Le joueur visé signale ceux de sa liste qu'il ne possède pas (capture de sa collection si on la lui demande) : ils sont rayés, le suivant monte et le lanceur peut les remplacer (voir Calendrier). Sans signalement à temps, le champion est réputé possédé."),
    ("Liste vide (non possédés ou rayés)", "l'organisateur choisit un champion que le joueur a déjà joué en Solo/Duo pendant la course (sa fiche joueur) et qui n'est pas rayé : il le possède forcément, puisqu'on ne joue en classée que ses propres champions."),
    ("Rayés d'office, et annoncés avec les fiches", "un champion désactivé par Riot, un champion que Valise perdue confisque à ce joueur, ou un champion injouable dans les rôles que lui laisse un autre malus (un pur support sous un Visa refusé « Support »)."),
    ("Rôle", "libre, mais dans un rôle où il se joue sérieusement. La liste est connue 1 h avant le départ : réglez vos rôles en file pour l'accueillir. Si l'autofill vous envoie dans un rôle où il n'a rien à faire, échangez de rôle ou esquivez : le jouer quand même dans ce rôle, c'est de l'anti-jeu (partie blanche)."),
    ("Remake", "ce n'est pas une partie comptée, même avec le bon champion ; le Voyage passe à la partie comptée suivante."),
    ("Esquive (dodge)", "pas de partie, rien à contrôler ; le Voyage attend la partie comptée suivante. Les LP et le temps perdus par l'esquive restent à votre charge."),
    ("Champion respecté", "la partie compte normalement (LP, mission, monument), victoire ou défaite. Une victoire avec un champion jamais joué peut même valider la mission « Terre inconnue », et l'organisateur salue l'exploit sur Discord. Partie blanche pour une autre raison (un autre malus enfreint) avec le bon champion : la fiche est consommée."),
    ("Aucune partie comptée commencée après le départ", "la fiche est consommée sans effet."),
    ("Protections", "aucune ne l'arrête : voir les fiches L'Amulette et Retour à l'envoyeur."),
    ("Limites", "voir « Les limites ». Plusieurs légendaires peuvent être jouées sur la même étape, chacune sur un duo différent."),
    ("Tirée par le 1er du général", "il la joue comme les autres, dans les mêmes limites (voir « Les limites ») : sa place au général ne change rien, ni pour la tirer ni pour la jouer."),
    (
        "Obtention",
        f"elle peut sortir de toutes les caisses : {_pct(CRATE_TRAVEL, RARITY_LEGENDARY)} % dans la caisse de voyage, "
        f"{_pct(CRATE_REVENGE, RARITY_LEGENDARY)} % dans celles de la revanche (lanterne rouge) et du monument. "
        f"Une seule par duo, {LEGENDARY_MAX} au plus sur la course et au moins une : voir « Comment on en gagne ». "
        "La lanterne rouge et le conquérant du monument suivent le classement d'étape corrigé publié par "
        "l'organisateur, celui qui fait foi.",
    ),
    ("Déjà tirée", "un duo qui l'a tirée ne peut plus la tirer, même après l'avoir jouée ou défaussée : dans ses caisses suivantes, sa part passe aux rares."),
    ("Main pleine", f"voir « Comment on en gagne » : elle compte dans les 2 fiches en main. Défaussée, elle est perdue, et elle compte quand même parmi les {LEGENDARY_MAX} de la course."),
    ("Contrôle à la main", "ouvrir le tableau de la première partie comptée du duo visé commencée après le départ (📊 Tableau dans les dernières parties, ou 📊 Détails sur la fiche joueur) et lire le champion du joueur visé. Si c'est le 1er de la liste définitive, c'est en règle. Sinon, regarder les bans des deux équipes et les champions des 8 joueurs hors du duo pour trouver le premier disponible. Deux minutes, sans interprétation."),
)


def get_card(key: str | None) -> MalusCard | None:
    return next((card for card in CARDS if card.key == key), None)


def get_crate_kind(key: str | None) -> CrateKind | None:
    return next((kind for kind in CRATE_KINDS if kind.key == key), None)


def _kind(key: str) -> CrateKind:
    kind = get_crate_kind(key)
    if kind is None:
        raise ValueError(f"Caisse inconnue : {key}")
    return kind


def effective_odds(kind_key: str, *, legendary_open: bool = True) -> list[tuple[str, int]]:
    """Chances (rareté, %) d'une caisse ; légendaire fermée : sa part passe aux rares (somme 100)."""
    odds = dict(_kind(kind_key).odds)
    if not legendary_open:
        odds[RARITY_RARE] = odds.get(RARITY_RARE, 0) + odds.get(RARITY_LEGENDARY, 0)
        odds[RARITY_LEGENDARY] = 0
    return [(rarity, int(odds.get(rarity, 0))) for rarity in RARITY_LABELS]


def card_pool(rarity: str, games_per_day: int = 10) -> list[str]:
    """Fiches d'une rareté qui peuvent sortir d'une caisse (sans quota : pas de Sac à dos lesté)."""
    return [
        card.key
        for card in CARDS
        if card.rarity == rarity and not (card.key == "sac_a_dos_leste" and int(games_per_day or 0) <= 0)
    ]


def crate_card_odds(
    kind_key: str, *, legendary_open: bool = True, games_per_day: int = 10
) -> list[tuple[str, float]]:
    """Chance de chaque fiche d'une caisse (somme 1) : la rareté, puis une fiche au hasard dans la
    rareté. Seulement les fiches à chance positive, dans l'ordre du catalogue."""
    out: list[tuple[str, float]] = []
    for rarity, pct in effective_odds(kind_key, legendary_open=legendary_open):
        pool = card_pool(rarity, games_per_day)
        if pct <= 0 or not pool:
            continue
        out.extend((key, pct / 100 / len(pool)) for key in pool)
    return out


def odds_text(kind_key: str) -> str:
    """« 70 % commune, 24 % rare, 6 % légendaire » (les 0 % sont omis)."""
    return _odds(_kind(kind_key).key)


def crates_catalogue() -> dict[str, Any]:
    """Les caisses pour le front (accueil, Règles, page Caisse) : collections ordonnées en listes."""
    return {
        "name": CRATE_NAME,
        "kinds": [kind.to_dict() for kind in CRATE_KINDS],
        "legendary_max": LEGENDARY_MAX,
        "legendary_once_per_team": LEGENDARY_ONCE_PER_TEAM,
        "legendary_guaranteed": LEGENDARY_GUARANTEED,
        "hand_limit": HAND_LIMIT,
        "reel": {
            "length": REEL_LENGTH,
            "win_index": REEL_WIN_INDEX,
            "start_index": REEL_START_INDEX,
            "stop_max": REEL_STOP_MAX,
        },
        "timing": dict(CRATE_TIMING_MS),
    }


def catalogue() -> dict[str, Any]:
    """Catalogue affiché (accueil, Règles, Caisse) : fiches, règles, résumé, libellés, mode d'emploi de
    la légendaire et caisses (chances, tapis, minutage de l'animation)."""
    return {
        "intro": INTRO,
        "summary": list(SUMMARY),
        "cards": [card.to_dict() for card in CARDS],
        "rules": {name: list(lines) for name, lines in RULES.items()},
        "labels": {"kind": KIND_LABELS, "rarity": RARITY_LABELS, "check": CHECK_LABELS},
        # Ordre d'affichage en liste : le filtre `tojson` de Jinja trie les clés des dictionnaires
        # (« légendaire » passerait avant « rare »)
        "order": {"rarity": list(RARITY_LABELS), "kind": list(KIND_LABELS)},
        "blank_game": BLANK_GAME,
        "legendary": {
            "key": LEGENDARY_KEY,
            "title": LEGENDARY_GUIDE_TITLE,
            "rules": [{"title": title, "text": text} for title, text in LEGENDARY_GUIDE],
        },
        "crates": crates_catalogue(),
    }
