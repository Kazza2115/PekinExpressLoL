"""Fiches malus de la course par étapes : catalogue et règles.

Un duo gagne des fiches à l'arrivée des étapes et les joue sur un AUTRE duo pour l'étape suivante.
Ce module ne porte que le catalogue (textes affichés sur l'accueil et la page Règles). Le moteur
(pioche, main, fiche jouée, riposte, contrôle des parties, annonces Discord) n'existe pas encore :
en attendant, l'organisateur distribue, annonce et contrôle les fiches, et les textes le disent.
Le futur moteur s'appuiera sur les clés et sur `check_rule`, qui décrit le contrôle exact à partir
des données d'une partie.

Principes retenus (voir docs/v2-course.md) :
- un malus pimente mais ne décide pas seul de la course (de l'ordre d'une place d'étape au plus) ;
- jamais de sabotage : les 3 coéquipiers aléatoires passent avant la course (ni AFK, ni feed, ni
  build troll, rien qui viole les règles Riot) ;
- 9 fiches sur 10 vérifiables avec les champs stockés (`MatchParticipant`) ;
- une seule sanction : la « partie blanche » (quota consommé, victoire à 0 LP, défaite qui fait
  perdre ses LP normalement, ni mission ni monument).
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
CHECK_BOT = "bot"
CHECK_HONOR = "honneur"

KIND_LABELS = {KIND_MALUS: "Malus", KIND_PROTECTION: "Protection"}
RARITY_LABELS = {RARITY_COMMON: "Commune", RARITY_RARE: "Rare"}
# Le contrôle automatique n'existe pas encore : « vérifiable », pas « vérifiée par le bot »
CHECK_LABELS = {CHECK_BOT: "Vérifiable par les stats", CHECK_HONOR: "Sur l'honneur"}

# Définition (une seule fois, en note sous les règles) et sanction des fiches qui la mettent en jeu
BLANK_GAME = (
    "Une partie qui enfreint un malus devient une « partie blanche » : elle compte dans le quota, une "
    "victoire rapporte 0 LP, une défaite fait perdre ses LP normalement, et elle ne valide ni mission "
    "ni monument."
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
        key="depart_decale",
        emoji="⏰",
        name="Départ décalé",
        tagline="Le bus part sans vous : rendez-vous 1 h plus tard !",
        effect=(
            "Comme une pénalité de l'émission, le duo visé part 1 h après les autres : seules ses "
            "parties lancées au moins 1 h après le départ de l'étape comptent."
        ),
        duration=WHOLE_STAGE,
        penalty="Une partie lancée trop tôt est ignorée : ni LP, ni place dans le quota. Juste du temps perdu.",
        check=CHECK_BOT,
        check_rule=(
            "Début de partie = game_end − game_duration. Toute partie du duo visé commencée avant "
            "Stage.starts_at + 60 min est ignorée (comme une partie hors étape)."
        ),
    ),
    MalusCard(
        key="sac_a_dos_leste",
        emoji="🎒",
        name="Sac à dos lesté",
        tagline="Des cailloux dans le sac : trois parties de moins.",
        effect=(
            "Le duo visé a 3 parties comptées de moins sur l'étape (par exemple 10 → 7). Le joker "
            "fonctionne normalement."
        ),
        duration=WHOLE_STAGE,
        penalty="Les parties au-delà du quota réduit sont hors quota : ni LP, ni mission, ni monument.",
        check=CHECK_BOT,
        check_rule=(
            "Pour ce duo et cette étape, split_stage_quota utilise games_per_day − 3 (au moins 1), "
            "plus les parties du joker s'il est activé."
        ),
    ),
    MalusCard(
        key="valise_perdue",
        emoji="🧳",
        name="Valise perdue",
        tagline="Votre main est resté à la consigne.",
        effect=(
            "Le lanceur confisque un champion à chaque joueur du duo visé, choisi parmi ceux qu'il a "
            "déjà joués pendant la course : ce champion lui est interdit toute l'étape."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "Pour chaque partie du duo visé, champion_name ≠ champion confisqué au joueur (player_id). "
            "Le champion choisi doit figurer dans ses parties Solo/Duo de la course, hors remake."
        ),
        choice="Un champion par joueur visé",
    ),
    MalusCard(
        key="peage",
        emoji="🛣️",
        name="Péage",
        tagline="Pas d'autoroute sans payer : 2 pinks chacun.",
        effect=(
            "Dans chaque partie, chacun des deux joueurs visés achète au moins 2 balises de contrôle. "
            "Ça coûte de l'or au duo, et les coéquipiers y gagnent de la vision. Pas d'obligation si "
            "la partie dure moins de 20 minutes."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule="En règle si game_duration < 1200 s, ou si control_wards_bought ≥ 2 pour les deux joueurs.",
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
            "le Discord de la course : « Bons baisers de [ville] », la capture de fin de partie et "
            "une phrase taquine (mais gentille) écrite par le lanceur et validée par l'organisateur."
        ),
        duration=WHOLE_STAGE,
        penalty="−1 point au classement général par carte postale oubliée (−3 au plus sur l'étape).",
        check=CHECK_HONOR,
        check_rule=(
            "Sur l'honneur : les défaites (win = false) sont connues et le duo peut être rappelé, mais "
            "personne ne lit le salon automatiquement ; l'organisateur relève les oublis."
        ),
        choice="La phrase de la carte postale",
    ),
    MalusCard(
        key="visa_refuse",
        emoji="🛂",
        name="Visa refusé",
        tagline="Désolé, ce rôle n'est pas sur votre passeport.",
        effect=(
            "Le lanceur interdit un rôle (Top, Jungle, Mid, ADC ou Support) aux deux joueurs du duo "
            "visé pendant toute l'étape. Ne choisissez pas ce rôle en file. Si l'autofill vous y "
            "place, la partie est blanche quand même."
        ),
        duration=WHOLE_STAGE,
        penalty=BLANK_PENALTY,
        check=CHECK_BOT,
        check_rule=(
            "Partie blanche si la position (TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY) d'un des deux joueurs "
            "est le rôle interdit ; une position inconnue est tolérée."
        ),
        rarity=RARITY_RARE,
        choice="Le rôle interdit",
    ),
    MalusCard(
        key="auto_stop",
        emoji="👍",
        name="Auto-stop",
        tagline="On monte dans votre voiture, merci pour les LP !",
        effect=(
            "Le lanceur fait du stop dans la voiture du duo visé : les LP de la première victoire "
            "comptée du duo visé sur l'étape passent au compteur d'étape du lanceur (30 LP au maximum)."
        ),
        duration="Toute l'étape, jusqu'à la première victoire comptée du duo visé",
        penalty="Sans victoire comptée, rien ne se passe. Le transfert compte au classement de l'étape.",
        penalty_label="À savoir",
        check=CHECK_BOT,
        check_rule=(
            "Première partie comptée du duo visé avec win = true (ordre de game_end, hors parties "
            "blanches) : X = min(LP du duo, 30), un LP en attente compte 0. X passe du duo visé au lanceur."
        ),
        rarity=RARITY_RARE,
    ),
    MalusCard(
        key="amulette",
        emoji="🧿",
        name="L'Amulette",
        tagline="Pas aujourd'hui : l'Amulette brille.",
        effect=(
            "Annule un malus joué contre ton duo. Le malus est défaussé, et le lanceur a quand même "
            "utilisé son malus de l'étape."
        ),
        duration=RIPOSTE,
        penalty="Jouée après le départ : trop tard, le malus s'applique et l'Amulette reste en main.",
        check=CHECK_BOT,
        check_rule="Jouée avant Stage.starts_at : le malus est marqué annulé et n'est pas contrôlé.",
        kind=KIND_PROTECTION,
    ),
    MalusCard(
        key="retour_a_l_envoyeur",
        emoji="🪃",
        name="Retour à l'envoyeur",
        tagline="Colis refusé : retour à l'expéditeur !",
        effect=(
            "Le malus joué contre ton duo frappe le duo qui l'a envoyé, pour la même étape, et c'est "
            "toi qui fais les choix de la fiche. Un malus renvoyé ne peut plus être annulé ni renvoyé."
        ),
        duration=f"{RIPOSTE} Le malus renvoyé dure toute l'étape.",
        penalty="Jouée après le départ : trop tard, le malus s'applique à ton duo et la fiche reste en main.",
        check=CHECK_BOT,
        check_rule=(
            "Jouée avant Stage.starts_at : la cible devient le lanceur ; si le lanceur a déjà reçu un "
            "malus pour l'étape, le malus renvoyé est annulé (un malus reçu par étape)."
        ),
        kind=KIND_PROTECTION,
        rarity=RARITY_RARE,
    ),
)

# Les fiches en trois temps, avant le détail des règles (« En bref »)
SUMMARY: tuple[str, ...] = (
    "Gagne une fiche à l'arrivée d'une étape.",
    "Joue-la sur un autre duo avant le départ suivant.",
    "Il subit la contrainte toute l'étape, sauf s'il riposte avec une protection.",
)

RULES: dict[str, list[str]] = {
    "earn": [
        "La 1re étape se court sans fiche : tout le monde découvre le format.",
        "🥇 Vainqueur de l'étape : 1 fiche commune, tirée au sort.",
        "🏛️ Conquérant du monument : 1 fiche rare, tirée au sort, en plus de ses points.",
        "🏮 Lanterne rouge (dernier de l'étape parmi ceux qui ont joué) : choisit sa fiche commune, Amulette comprise. C'est la fiche de la revanche.",
        "L'organisateur distribue les fiches à l'arrivée, une fois l'étape définitive. Rien n'est distribué à l'arrivée finale.",
        "2 fiches en main au maximum, gardées secrètes jusqu'à ce qu'on les joue : au-delà, on choisit laquelle défausser. Les fiches non jouées sont perdues à l'arrivée finale.",
    ],
    "play": [
        "Le lanceur, c'est le duo qui joue la fiche ; le duo visé, celui qui la subit.",
        "Avant l'étape suivante, au plus tard 1 h avant le départ : le lanceur donne à l'organisateur la fiche, le duo visé et son choix (rôle, champions, phrase).",
        "1 h avant le départ, les fiches sont dévoilées : chaque malus est annoncé sur Discord avec son expéditeur. Il faut assumer !",
        "Pendant cette heure, le duo visé peut riposter avec l'Amulette ou Retour à l'envoyeur.",
        "Au départ, le malus s'applique pour toute l'étape. L'organisateur contrôle les parties avec les données du site et crie « 🚓 Contrôle de police ! » en cas d'infraction.",
        "Une fiche ne sert qu'une fois.",
    ],
    "limits": [
        "Un duo joue au plus 1 malus par étape (les protections en plus) et en reçoit au plus 1 : le premier envoyé s'applique, les suivants reviennent dans la main de leur lanceur.",
        "Jamais deux fois la même cible d'affilée, jamais son propre duo.",
        "Le dernier du classement général est intouchable : pas d'acharnement.",
        "Fair-play d'abord : aucune fiche ne demande de perdre, de feeder, d'être AFK ou de faire un build troll. Tout anti-jeu rend la partie blanche.",
        "L'organisateur tranche les cas imprévus (remake, champion désactivé par Riot, phrase trop méchante…).",
    ],
}

INTRO = (
    "Nouveauté de cette édition : une fiche malus se joue sur un autre duo et lui impose une contrainte "
    "pour toute une étape. À lui de s'en sortir quand même."
)


def get_card(key: str | None) -> MalusCard | None:
    return next((card for card in CARDS if card.key == key), None)


def catalogue() -> dict[str, Any]:
    """Catalogue affiché (accueil, Règles) : fiches, règles, résumé, libellés."""
    return {
        "intro": INTRO,
        "summary": list(SUMMARY),
        "cards": [card.to_dict() for card in CARDS],
        "rules": {name: list(lines) for name, lines in RULES.items()},
        "labels": {"kind": KIND_LABELS, "rarity": RARITY_LABELS, "check": CHECK_LABELS},
        "blank_game": BLANK_GAME,
    }
