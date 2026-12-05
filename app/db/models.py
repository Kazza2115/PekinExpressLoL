"""Modèle de données (SQLModel / SQLite).

Toutes les dates sont stockées en UTC (datetime *aware*). Le découpage par
journée (10 games/jour) se fait côté stats avec le fuseau `Settings.timezone`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ChallengeStatus(str, Enum):
    REGISTRATION = "registration"  # les joueurs s'inscrivent et lient leur compte
    DRAWN = "drawn"  # les duos ont été tirés, le challenge n'a pas commencé
    RUNNING = "running"  # challenge en cours (polling + classement)
    FINISHED = "finished"  # challenge terminé (classement figé)


class Queue(str, Enum):
    SOLO = "SOLO"
    FLEX = "FLEX"


# Correspondance file classée Riot ↔ queueId Match-V5 ↔ queueType League-V4
QUEUE_IDS = {Queue.SOLO: 420, Queue.FLEX: 440}
QUEUE_TYPES = {Queue.SOLO: "RANKED_SOLO_5x5", Queue.FLEX: "RANKED_FLEX_SR"}
QUEUE_BY_ID = {v: k for k, v in QUEUE_IDS.items()}
QUEUE_BY_TYPE = {v: k for k, v in QUEUE_TYPES.items()}

# Une partie plus courte que ça est un remake → exclue des stats
REMAKE_MAX_DURATION_S = 5 * 60
# Riot marque les remakes (`gameEndedInEarlySurrender`) : cru jusqu'à 15 min, l'heure du premier
# abandon possible d'une vraie partie (un remake voté tard dépasse parfois les 5 min)
REMAKE_FLAG_MAX_DURATION_S = 15 * 60


def is_remake_game(duration_s: int, participants: Iterable[Any] = ()) -> bool:
    """Remake (« partie annulée ») : très courte, ou marquée comme telle par Riot avant 15 min.

    `participants` : les 10 participants Match-V5 (dict). Un remake ne compte ni dans les stats
    ni dans les parties du jour.
    """
    if duration_s < REMAKE_MAX_DURATION_S:
        return True
    return duration_s < REMAKE_FLAG_MAX_DURATION_S and any(
        isinstance(part, dict) and part.get("gameEndedInEarlySurrender") is True for part in participants
    )


class Challenge(SQLModel, table=True):
    """Il n'y a qu'une ligne : la configuration du challenge en cours."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = "Pékin Express LoL"
    status: ChallengeStatus = Field(default=ChallengeStatus.REGISTRATION)
    start_at: datetime | None = None  # début effectif (clic "Démarrer")
    start_announced_at: datetime | None = None  # annonce Discord « c'est parti » traitée (ce début-là)
    start_announce_dropped: bool = False  # … abandonnée (site démarré plus de 3 h après le début)
    end_at: datetime | None = None  # fin (clic "Terminer") ou None
    games_per_day: int = 10
    track_flex: bool = False
    # Joker : chaque duo peut, `jokers_per_team` fois, s'accorder `joker_extra_games` parties
    # comptées en plus dans la journée (parties terminées après l'activation)
    jokers_per_team: int = 1
    joker_extra_games: int = 3
    created_at: datetime = Field(default_factory=utcnow)
    palmares_announced_at: datetime | None = None  # palmarès (vainqueurs, trophées) posté sur Discord
    # Format : « classic » (v1 : LP nets sur la fenêtre) ou « race » (v2 : course par étapes en duo,
    # voir `services.race`) ; une ligne existante reste « classic »
    format: str = "classic"
    stage_points: str = "[10, 7, 5, 3, 2, 1]"  # JSON : points de place au classement d'une étape
    mission_points: int = 3  # mission du soir réussie (chaque duo)
    monument_points: int = 10  # monument conquis (premier duo)
    duo_rank_check: bool = True  # la roue refuse les duos trop éloignés en rang
    max_players: int | None = None  # places (Admin) ; None : `MAX_PLAYERS` du .env


class Edition(SQLModel, table=True):
    """Palmarès figé d'une édition terminée (gardé quand le challenge est réinitialisé)."""

    id: int | None = Field(default=None, primary_key=True)
    number: int = Field(index=True)  # 1 = première édition
    name: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    archived_at: datetime = Field(default_factory=utcnow)
    payload: str  # JSON du palmarès (`services.palmares.build_palmares`)


class Stage(SQLModel, table=True):
    """Étape de la course (format « race ») : une ville, une fenêtre `[starts_at, ends_at)`, une
    mission du soir et un monument. Une partie compte pour l'étape où elle se termine."""

    id: int | None = Field(default=None, primary_key=True)
    number: int = Field(index=True, unique=True)  # 1..N
    city: str
    landmark: str = ""
    starts_at: datetime | None = None  # UTC ; None tant que l'étape n'est pas planifiée
    ends_at: datetime | None = None
    mission_key: str | None = None  # None : tirée au sort au départ de l'étape (`services.missions`)
    mission_drawn: bool = False  # la mission a été tirée au sort (et non choisie par l'organisateur)
    monument_key: str | None = None  # quête du monument (`services.monuments`)
    monument_params: str | None = None  # JSON des paramètres de la quête ; None = défauts
    start_announced_at: datetime | None = None  # annonces Discord (une seule fois chacune)
    end_announced_at: datetime | None = None
    monument_announced_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Team(SQLModel, table=True):
    """Un duo. `slot` = ordre de tirage (1..n). Fenêtre optionnelle si chaque duo a son propre week-end."""

    id: int | None = Field(default=None, primary_key=True)
    name: str
    color: str  # couleur hex, ex. "#ef4444"
    slot: int
    window_start: datetime | None = None  # None → fenêtre du challenge
    window_end: datetime | None = None
    placements_announced_at: datetime | None = None  # annonce Discord « placements terminés » envoyée
    created_at: datetime = Field(default_factory=utcnow)


class Player(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    display_name: str = Field(index=True)  # surnom pour le challenge
    game_name: str | None = None  # Riot ID : partie gauche
    tag_line: str | None = None  # Riot ID : partie droite (sans #)
    puuid: str | None = Field(default=None, unique=True, index=True)
    summoner_id: str | None = None
    profile_icon_id: int | None = None
    summoner_level: int | None = None
    team_id: int | None = Field(default=None, foreign_key="team.id", index=True)
    active: bool = True
    linked_at: datetime | None = None  # None → compte LoL non lié
    link_error: str | None = None  # dernier message d'erreur de liaison (affiché à l'utilisateur)
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def riot_id(self) -> str | None:
        if self.game_name and self.tag_line:
            return f"{self.game_name}#{self.tag_line}"
        return None

    @property
    def is_linked(self) -> bool:
        return bool(self.puuid)


class RankSnapshot(SQLModel, table=True):
    """Photo du rang à un instant t. Insérée à chaque poll où quelque chose change."""

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    queue: Queue = Field(default=Queue.SOLO)
    tier: str | None = None  # "GOLD", "MASTER"… ; None → unranked
    rank: str | None = None  # "IV".."I" ; None pour Master+ / unranked
    lp: int = 0
    wins: int = 0
    losses: int = 0
    hot_streak: bool = False
    absolute_lp: int | None = None  # valeur absolue (stats.absolute_lp) ; None si unranked
    captured_at: datetime = Field(default_factory=utcnow, index=True)


class Match(SQLModel, table=True):
    """Cache brut d'une partie (ne change jamais une fois terminée)."""

    match_id: str = Field(primary_key=True)
    queue_id: int
    game_start: datetime = Field(index=True)
    game_end: datetime | None = None  # `gameEndTimestamp` (sinon début + durée)
    game_duration: int  # secondes
    raw_json: str  # JSON Match-V5 complet
    fetched_at: datetime = Field(default_factory=utcnow)


class MatchParticipant(SQLModel, table=True):
    """Ligne d'un joueur du challenge dans une partie."""

    id: int | None = Field(default=None, primary_key=True)
    match_id: str = Field(foreign_key="match.match_id", index=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    queue: Queue = Field(default=Queue.SOLO)
    game_start: datetime = Field(index=True)  # dénormalisé (tri)
    game_end: datetime | None = None  # fin réelle : c'est elle qui place la partie dans la fenêtre
    game_duration: int
    is_remake: bool = False
    champion_name: str
    champion_id: int | None = None
    position: str | None = None  # TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY
    team_side: int | None = None  # `teamId` Match-V5 : 100 (bleu) ou 200 (rouge) ; None si inconnu
    win: bool
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    cs: int = 0
    gold: int = 0
    damage_to_champions: int = 0
    vision_score: int = 0
    lp_change: int | None = None  # calculé par diff de snapshots (approximation)
    # Double LP (« Aegis of Valor », voir `services.double_lp`) : None = pas encore jugée, True =
    # double LP (la moitié du gain est retirée des LP nets), False = victoire normale
    double_lp: bool | None = None
    double_lp_manual: bool = False  # décision de l'organisateur (Admin) : plus jamais revue
    # Gain habituel et seuil retenus au dernier jugement automatique (affichés dans l'Admin)
    double_lp_usual: float | None = None
    double_lp_threshold: int | None = None
    double_lp_announced_at: datetime | None = None  # annonce Discord envoyée
    items: str | None = None  # JSON : liste des 7 ids `item0`..`item6` (0 = emplacement vide)
    spells: str | None = None  # "summoner1Id,summoner2Id", ex. "4,14"
    champ_level: int | None = None
    kill_participation: float | None = None  # (K + A) / kills de l'équipe × 100 ; None si 0 kill
    # --- Détails Match-V5 (profil joueur) : None sur les lignes antérieures à la colonne tant que
    # `bootstrap.backfill_match_details` ne les a pas ré-extraites du `Match.raw_json` ---
    double_kills: int | None = None
    triple_kills: int | None = None
    quadra_kills: int | None = None
    penta_kills: int | None = None
    largest_multi_kill: int | None = None
    largest_killing_spree: int | None = None
    turret_kills: int | None = None
    inhibitor_kills: int | None = None
    dragon_kills: int | None = None
    baron_kills: int | None = None
    objectives_stolen: int | None = None
    damage_taken: int | None = None  # totalDamageTaken
    damage_mitigated: int | None = None  # damageSelfMitigated
    total_heal: int | None = None  # totalHeal
    heals_on_teammates: int | None = None  # totalHealsOnTeammates
    time_ccing_others: int | None = None  # timeCCingOthers (secondes)
    time_spent_dead: int | None = None  # totalTimeSpentDead (secondes)
    wards_placed: int | None = None
    wards_killed: int | None = None
    control_wards_bought: int | None = None  # visionWardsBoughtInGame
    first_blood_kill: bool | None = None
    surrendered: bool | None = None  # gameEndedInSurrender (vrai pour les 10 joueurs de la partie)
    damage_share: float | None = None  # part des dégâts aux champions de son équipe (%, 1 décimale)
    gold_share: float | None = None  # part de l'or de son équipe (%, 1 décimale)


class Joker(SQLModel, table=True):
    """Joker activé par un duo : `extra_games` parties comptées en plus pour ses deux joueurs le
    jour `day` (fuseau du challenge), uniquement pour les parties terminées après `activated_at`."""

    id: int | None = Field(default=None, primary_key=True)
    team_id: int = Field(foreign_key="team.id", index=True)
    day: str  # "YYYY-MM-DD"
    activated_at: datetime = Field(default_factory=utcnow)
    player_id: int | None = Field(default=None, foreign_key="player.id")  # qui l'a activé
    extra_games: int = 3


def game_end_of(row: Match | MatchParticipant) -> datetime:
    """Fin de partie (UTC) : `game_end` si connue, sinon début + durée.

    Une partie compte dans la fenêtre du challenge si elle s'y *termine* (c'est à
    la fin que les LP sont appliqués, en cohérence avec les snapshots de rang).
    """
    from datetime import timedelta  # import local : pas d'autre usage dans le module

    end = row.game_end
    if end is None:
        end = row.game_start + timedelta(seconds=row.game_duration)
    if end.tzinfo is None:  # SQLite renvoie des datetimes naïfs (UTC)
        end = end.replace(tzinfo=timezone.utc)
    return end.astimezone(timezone.utc)


class DraftChoice(SQLModel, table=True):
    """Choix d'un joueur pour la roue des duos, saisis par l'organisateur : 1 ban, 1 préférence.

    Ni l'un ni l'autre n'interdit un duo : ce sont des poids secrets du tirage (`services.wheel`),
    la roue publique montrant des parts égales. Pas de clé étrangère : un choix qui vise un joueur
    supprimé ou inactif est simplement ignoré. Les bans ne sont jamais montrés hors de
    l'organisateur ; les préférences seulement à la révélation, une fois les duos validés.
    """

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(unique=True, index=True)
    ban_player_id: int | None = None  # poids × 0,25 (× 0,1 si réciproque) : rare, jamais impossible
    pref_player_id: int | None = None  # petit bonus de poids secret (× 1,3, × 1,6 si réciproque)
    updated_at: datetime = Field(default_factory=utcnow)


class WheelState(SQLModel, table=True):
    """État de la roue des duos (une seule ligne) : `idle` → `spinning` → `done`.

    Au lancement, joueurs (dans l'ordre de passage), choix et tiers sont figés en JSON : les tours
    suivants ne dépendent plus de la base, la roue ne peut donc jamais se bloquer.
    """

    id: int | None = Field(default=None, primary_key=True)
    status: str = "idle"  # idle | spinning | done
    player_order: str = "[]"  # JSON : ids des joueurs figés, dans l'ordre de passage
    choices: str = "{}"  # JSON : {player_id: {"ban": id|null, "pref": id|null}}
    tiers: str = "{}"  # JSON : {player_id: tier|null} (dernier relevé Solo/Duo au lancement)
    rank_check: bool = True
    max_tier_gap: int = 1
    # JSON : [{index, chooser_id, options: [player_id…], partner_id, at}] ; parts affichées égales,
    # les vrais poids (bans, préférences) ne sont jamais stockés ici
    spins: str = "[]"
    teams: str | None = None  # JSON des duos créés à la validation (`DrawResult.teams`)
    reveal: str | None = None  # JSON de la révélation des préférences (après validation)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class MalusCrate(SQLModel, table=True):
    """Caisse de fiches malus (`services.crates`) : une ligne par caisse, scellée à la préparation de la
    tournée d'une étape, puis ouverte (fiche tirée, tapis figé), puis en main, jouée ou défaussée.
    Statut : sealed → in_hand ⇄ played ⇄ discarded.

    `due_key` (« s2:t5:base », « s2:t5:monument ») rend la préparation idempotente : la clé de base
    est la même pour la caisse de voyage et celle de la revanche, un duo n'a donc jamais deux caisses
    de base pour une même étape.
    """

    id: int | None = Field(default=None, primary_key=True)
    due_key: str = Field(unique=True, index=True)
    stage_number: int = Field(index=True)  # arrivée qui l'a donnée
    seq: int = 0  # rang d'ouverture dans la tournée (tiré au sort)
    team_id: int = Field(foreign_key="team.id", index=True)
    kind: str  # voyage | revanche | monument
    reason: str = "played"  # played | last | monument
    status: str = Field(default="sealed", index=True)  # sealed | in_hand | played | discarded
    number: int | None = Field(default=None, unique=True, index=True)  # n° d'ouverture dans la course
    rarity: str | None = None
    card_key: str | None = None
    rule: str | None = None  # None | une_par_duo | plafond | garantie
    odds: str | None = None  # JSON [[rareté, %], …] appliqués au tirage
    reel: str | None = None  # JSON : les clés du tapis, la gagnante à `win_index`
    win_index: int | None = None
    stop_offset: float | None = None  # −0,38..0,38 de la largeur d'une tuile, autour du centre
    target_team_id: int | None = None  # duo visé (facultatif, sans clé étrangère)
    played_stage: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    opened_at: datetime | None = None
    resolved_at: datetime | None = None  # sortie de la main (jouée ou défaussée)
    announced_at: datetime | None = None  # récapitulatif Discord de la tournée envoyé
