"""Course par étapes (format « race », v2 : `docs/v2-course.md` §1–2, §5–6).

- Une partie compte si les **deux** joueurs du duo y sont, du même côté (`team_side` égal et connu),
  en Solo/Duo, hors remake, et si elle se termine dans la fenêtre `[starts_at, ends_at)` d'une
  étape ; au plus `Challenge.games_per_day` parties par duo et par étape, dans l'ordre de fin (le
  joker activé le jour de l'étape en ajoute, pour les parties terminées après son activation).
- LP d'étape d'un duo = somme des `counted_lp` des deux joueurs (inconnus : 0, « LP en attente »).
- Points d'étape = place (barème `Challenge.stage_points`) + mission + monument ; un duo qui n'a
  pas joué ne marque rien. Général = somme des points, départagé par étapes gagnées, LP, slot.
- Une étape est provisoire jusqu'à `ends_at + 30 min`, puis définitive.

Tout est calculé en mémoire (`compute_race`) à partir d'un seul chargement des données
(`load_race`, ou celles déjà chargées par le classement) : jamais de requête par partie ni de
lecture de `Match.raw_json`.
"""

from __future__ import annotations

import json
import random
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any

from sqlmodel import Session, col, select

from app.config import get_settings
from app.db.models import (
    Challenge,
    ChallengeStatus,
    Joker,
    MatchParticipant,
    Player,
    Queue,
    Stage,
    Team,
    game_end_of,
    utcnow,
)
from app.db.session import as_utc
from app.riot import ddragon
from app.services import missions, monuments
from app.services.double_lp import counted_lp
from app.services.missions import Mission, MissionContext
from app.services.monuments import Monument, MonumentProgress
from app.services.stats import day_key, race_sort_key

FORMAT_CLASSIC = "classic"
FORMAT_RACE = "race"
FORMATS = (FORMAT_CLASSIC, FORMAT_RACE)
DEFAULT_STAGE_POINTS: tuple[int, ...] = (10, 7, 5, 3, 2, 1)
# Les derniers résultats Riot arrivent après la fin : l'étape reste provisoire pendant ce délai
PROVISIONAL_DELAY = timedelta(minutes=30)
DEFAULT_STAGE_COUNT = 5
MAX_STAGES = 20
DEFAULT_START = "18:00"
DEFAULT_END = "00:00"

# Statuts d'une étape
UNPLANNED, UPCOMING, LIVE, PROVISIONAL, FINAL = "unplanned", "upcoming", "live", "provisional", "final"
STARTED_STATUSES = (LIVE, PROVISIONAL, FINAL)

# Coordonnées (lat, lon) des villes connues de la carte
CITY_COORDS: dict[str, tuple[float, float]] = {
    "Genève": (46.2044, 6.1432),
    "Lyon": (45.7640, 4.8357),
    "Paris": (48.8566, 2.3522),
    "Bruxelles": (50.8503, 4.3517),
    "Amsterdam": (52.3676, 4.9041),
    "Londres": (51.5074, -0.1278),
    "Lausanne": (46.5197, 6.6323),
    "Zurich": (47.3769, 8.5417),
    "Annecy": (45.8992, 6.1294),
    "Marseille": (43.2965, 5.3698),
    "Milan": (45.4642, 9.1900),
    "Turin": (45.0703, 7.6869),
    "Barcelone": (41.3874, 2.1686),
    "Berlin": (52.5200, 13.4050),
    "Rome": (41.9028, 12.4964),
    "Munich": (48.1351, 11.5820),
    "Strasbourg": (48.5734, 7.7521),
    "Bordeaux": (44.8378, -0.5792),
    "Lille": (50.6292, 3.0573),
    "Nice": (43.7102, 7.2620),
}
# Villes proposées au-delà des 5 étapes par défaut (monuments en boucle)
EXTRA_CITIES: tuple[tuple[str, str], ...] = (
    ("Londres", "Big Ben"),
    ("Berlin", "Porte de Brandebourg"),
    ("Munich", "Marienplatz"),
    ("Zurich", "Grossmünster"),
    ("Milan", "Duomo"),
    ("Rome", "Colisée"),
    ("Barcelone", "Sagrada Família"),
    ("Marseille", "Notre-Dame-de-la-Garde"),
    ("Nice", "Promenade des Anglais"),
    ("Bordeaux", "Place de la Bourse"),
    ("Strasbourg", "Cathédrale Notre-Dame"),
    ("Lille", "Grand-Place"),
    ("Lausanne", "Cathédrale"),
    ("Annecy", "Palais de l'Isle"),
    ("Turin", "Mole Antonelliana"),
)
# Tracé schématique des villes inconnues : départ et pas (degrés) quand aucune voisine n'est connue
SCHEMATIC_ORIGIN = (46.0, 3.0)
SCHEMATIC_STEP = (0.9, 1.2)

_draw_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


def is_race(challenge: Challenge | None) -> bool:
    return challenge is not None and (challenge.format or FORMAT_CLASSIC) == FORMAT_RACE


def parse_stage_points(raw: str | Sequence[int] | None) -> list[int]:
    """Barème des places (`Challenge.stage_points`, JSON) ; illisible → défaut."""
    value: Any = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        return list(DEFAULT_STAGE_POINTS)
    return [max(0, int(v)) for v in value]


def place_points(table: Sequence[int], position: int | None) -> int:
    """Points de la `position`-ième place ; au-delà du barème (ou sans place) : 0."""
    if position is None or position < 1 or position > len(table):
        return 0
    return int(table[position - 1])


def _norm(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip().lower()


_COORDS_BY_NORM = {_norm(city): coords for city, coords in CITY_COORDS.items()}


def city_coords(city: str | None) -> tuple[float, float] | None:
    """Coordonnées d'une ville connue (casse et accents ignorés) ; None sinon."""
    return _COORDS_BY_NORM.get(_norm(city or ""))


def default_stage_spec(number: int) -> tuple[str, str, str]:
    """(ville, monument, quête) par défaut de l'étape `number` (1..N)."""
    index = max(0, number - 1)
    quests = monuments.MONUMENTS
    if index < len(quests):
        quest = quests[index]
        return quest.city, quest.landmark, quest.key
    city, landmark = EXTRA_CITIES[(index - len(quests)) % len(EXTRA_CITIES)]
    return city, landmark, quests[index % len(quests)].key


def stage_status(stage: Stage, now: datetime) -> str:
    start, end = as_utc(stage.starts_at), as_utc(stage.ends_at)
    if start is None or end is None:
        return UNPLANNED
    if now < start:
        return UPCOMING
    if now < end:
        return LIVE
    if now < end + PROVISIONAL_DELAY:
        return PROVISIONAL
    return FINAL


def close_stages_at(session: Session, challenge: Challenge) -> int:
    """Challenge terminé avant la fin prévue (« Terminer ») : les étapes s'arrêtent à `end_at`.

    L'étape en cours finit à cette heure ; une étape pas encore commencée perd ses dates (elle
    n'aura pas lieu). Ne fait rien en format classique. Renvoie le nombre d'étapes modifiées
    (sans commit).
    """
    end = as_utc(challenge.end_at)
    if end is None or not is_race(challenge):
        return 0
    changed = 0
    for stage in load_stages(session):
        start, stop = as_utc(stage.starts_at), as_utc(stage.ends_at)
        if start is None or stop is None or stop <= end:
            continue
        if start >= end:
            stage.starts_at = None
            stage.ends_at = None
        else:
            stage.ends_at = end
        session.add(stage)
        changed += 1
    return changed


def live_stage(stages: Sequence[Stage], now: datetime) -> Stage | None:
    """Étape en cours (`[starts_at, ends_at)` contient `now`)."""
    return next((s for s in stages if stage_status(s, now) == LIVE), None)


def load_stages(session: Session) -> list[Stage]:
    return list(session.exec(select(Stage).order_by(col(Stage.number), col(Stage.id))).all())


def create_default_stages(session: Session, count: int = DEFAULT_STAGE_COUNT) -> list[Stage]:
    """Remplace les étapes par `count` étapes par défaut, sans dates (Genève → Amsterdam…)."""
    for stage in load_stages(session):
        session.delete(stage)
    session.flush()
    stages = []
    for number in range(1, count + 1):
        city, landmark, quest = default_stage_spec(number)
        stage = Stage(number=number, city=city, landmark=landmark, monument_key=quest)
        session.add(stage)
        stages.append(stage)
    session.flush()
    return stages


def sync_challenge_window(challenge: Challenge, stages: Sequence[Stage]) -> bool:
    """Fenêtre du challenge = début de la première étape → fin de la dernière (format « race », tant
    que le challenge n'est pas terminé ; sans étape planifiée, rien ne change). True si modifiée."""
    if not is_race(challenge) or challenge.status == ChallengeStatus.FINISHED:
        return False
    planned = [s for s in stages if s.starts_at is not None and s.ends_at is not None]
    if not planned:
        return False
    start = min(as_utc(s.starts_at) for s in planned)  # type: ignore[type-var]
    end = max(as_utc(s.ends_at) for s in planned)  # type: ignore[type-var]
    if as_utc(challenge.start_at) == start and as_utc(challenge.end_at) == end:
        return False
    challenge.start_at, challenge.end_at = start, end
    return True


def reset_race(session: Session, challenge: Challenge, fmt: str = FORMAT_RACE) -> None:
    """Réinitialisation : format choisi ; en « race », les 5 étapes par défaut (sans dates). Ne
    valide pas la transaction (l'appelant le fait)."""
    if fmt not in FORMATS:
        raise ValueError(f"Format inconnu : {fmt}")
    challenge.format = fmt
    if fmt == FORMAT_RACE:
        create_default_stages(session)
    else:
        for stage in load_stages(session):
            session.delete(stage)
        session.flush()
    session.add(challenge)


def parse_hhmm(value: str) -> time:
    """« 18:00 » / « 18h » / « 9h30 » → time ; ValueError (message FR) sinon."""
    raw = (value or "").strip().lower().replace("h", ":")
    if raw.endswith(":"):
        raw += "00"
    try:
        hours, minutes = (int(part) for part in raw.split(":"))
        return time(hours, minutes)
    except (ValueError, TypeError):
        raise ValueError(f"Heure invalide : « {value} » (format HH:MM).") from None


def stage_window(day: date, start: time, end: time, tz: tzinfo) -> tuple[datetime, datetime]:
    """Fenêtre UTC d'un soir : `end` ≤ `start` → le lendemain."""
    starts = datetime.combine(day, start, tzinfo=tz)
    ends_day = day + timedelta(days=1) if (end.hour, end.minute) <= (start.hour, start.minute) else day
    ends = datetime.combine(ends_day, end, tzinfo=tz)
    return starts.astimezone(timezone.utc), ends.astimezone(timezone.utc)


def generate_stages(
    session: Session, *, first_date: date, start: time, end: time, count: int, tz: tzinfo
) -> list[Stage]:
    """Crée ou replanifie `count` étapes consécutives (un soir par jour) en gardant villes, monuments
    et missions existants par numéro ; les étapes au-delà de `count` sont supprimées."""
    existing = {stage.number: stage for stage in load_stages(session)}
    stages: list[Stage] = []
    for number in range(1, count + 1):
        stage = existing.pop(number, None)
        if stage is None:
            city, landmark, quest = default_stage_spec(number)
            stage = Stage(number=number, city=city, landmark=landmark, monument_key=quest)
        stage.starts_at, stage.ends_at = stage_window(first_date + timedelta(days=number - 1), start, end, tz)
        session.add(stage)
        stages.append(stage)
    for extra in existing.values():
        session.delete(extra)
    session.flush()
    return stages


def renumber_stages(session: Session, stages: Sequence[Stage]) -> None:
    """Numéros 1..N dans l'ordre donné (en deux temps : `number` est unique)."""
    for index, stage in enumerate(stages, start=1):
        stage.number = -index
        session.add(stage)
    session.flush()
    for index, stage in enumerate(stages, start=1):
        stage.number = index
        session.add(stage)
    session.flush()


def ensure_missions_drawn(
    session: Session, challenge: Challenge, stages: Sequence[Stage], now: datetime, rng: random.Random | None = None
) -> list[Stage]:
    """Tire au sort (et enregistre) la mission des étapes commencées qui n'en ont pas encore (format
    « race », challenge démarré). Renvoie les étapes tirées."""
    if not is_race(challenge) or challenge.status not in (ChallengeStatus.RUNNING, ChallengeStatus.FINISHED):
        return []
    pending = [s for s in stages if s.mission_key is None and s.starts_at is not None and as_utc(s.starts_at) <= now]  # type: ignore[operator]
    if not pending:
        return []
    drawn: list[Stage] = []
    with _draw_lock:
        for stage in sorted(pending, key=lambda s: s.number):
            session.refresh(stage)  # un autre calcul vient peut-être de la tirer
            if stage.mission_key is not None:
                continue
            stage.mission_key = missions.draw_mission((s.mission_key for s in stages if s is not stage), rng)
            stage.mission_drawn = True
            session.add(stage)
            drawn.append(stage)
        if drawn:
            session.commit()
    return drawn


# --------------------------------------------------------------------------- #
# Parties en duo, quota par étape
# --------------------------------------------------------------------------- #


@dataclass
class DuoGame:
    """Une partie jouée ensemble par les deux joueurs d'un duo (même côté, Solo/Duo, hors remake)."""

    match_id: str
    team_id: int
    end: datetime
    a: MatchParticipant
    b: MatchParticipant
    stage_number: int | None = None
    counted: bool = False  # dans le quota de l'étape

    @property
    def players(self) -> tuple[MatchParticipant, MatchParticipant]:
        return self.a, self.b

    @property
    def win(self) -> bool:
        return bool(self.a.win)

    @property
    def duration(self) -> int:
        return int(self.a.game_duration or 0)

    @property
    def lp(self) -> int:
        return sum(counted_lp(p) or 0 for p in self.players)

    @property
    def lp_pending(self) -> bool:
        return any(counted_lp(p) is None for p in self.players)


def _is_solo(part: MatchParticipant) -> bool:
    return part.queue in (Queue.SOLO, Queue.SOLO.value)


def duo_games(team_id: int, parts_a: Iterable[MatchParticipant], parts_b: Iterable[MatchParticipant]) -> list[DuoGame]:
    """Parties jouées ensemble par les joueurs A et B, dans l'ordre de fin."""

    def eligible(part: MatchParticipant) -> bool:
        return not part.is_remake and part.team_side is not None and _is_solo(part)

    by_match = {p.match_id: p for p in parts_a if eligible(p)}
    games: dict[str, DuoGame] = {}
    for part_b in parts_b:
        part_a = by_match.get(part_b.match_id)
        if part_a is None or not eligible(part_b) or part_a.team_side != part_b.team_side:
            continue
        if part_b.match_id not in games:
            games[part_b.match_id] = DuoGame(part_b.match_id, team_id, game_end_of(part_a), part_a, part_b)
    return sorted(games.values(), key=lambda g: (g.end, g.match_id))


def team_duo_games(team_id: int, member_parts: Sequence[Iterable[MatchParticipant]]) -> list[DuoGame]:
    """Parties jouées ensemble (même camp) par deux membres du duo, toutes paires confondues.

    Un duo garde ses membres partis (désactivés en cours de course) : les parties jouées avec eux
    restent au duo, et celles du remplaçant avec le joueur resté s'y ajoutent."""
    lists = [list(parts) for parts in member_parts]
    games: dict[str, DuoGame] = {}
    for i in range(len(lists)):
        for j in range(i + 1, len(lists)):
            for game in duo_games(team_id, lists[i], lists[j]):
                games.setdefault(game.match_id, game)
    return sorted(games.values(), key=lambda g: (g.end, g.match_id))


def stage_at(end: datetime, stages: Sequence[Stage]) -> Stage | None:
    """Étape dont la fenêtre `[starts_at, ends_at)` contient la fin de partie."""
    for stage in stages:
        start, stop = as_utc(stage.starts_at), as_utc(stage.ends_at)
        if start is not None and stop is not None and start <= end < stop:
            return stage
    return None


def stage_jokers(jokers: Iterable[Joker], stages: Sequence[Stage], tz: tzinfo) -> dict[int, tuple[datetime, int]]:
    """Jokers d'un duo → {numéro d'étape : (activé à, parties en plus)} : l'étape dont la fenêtre
    contient l'activation, sinon celle qui commence le jour du joker."""
    out: dict[int, tuple[datetime, int]] = {}
    for joker in jokers:
        activated = as_utc(joker.activated_at)
        if activated is None:
            continue
        stage = stage_at(activated, stages) or next(
            (s for s in stages if s.starts_at is not None and day_key(s.starts_at, tz) == joker.day), None
        )
        if stage is None:
            continue
        if stage.number in out:  # deux jokers sur la même étape : les parties en plus s'additionnent
            first, extra = out[stage.number]
            out[stage.number] = (min(first, activated), extra + int(joker.extra_games))
        else:
            out[stage.number] = (activated, int(joker.extra_games))
    return out


def split_stage_quota(
    games: Sequence[DuoGame], limit: int, joker: tuple[datetime, int] | None = None
) -> tuple[list[DuoGame], list[DuoGame]]:
    """(comptées, hors quota) d'une étape : les `limit` premières parties terminées comptent (≤ 0 :
    pas de quota) ; le joker en ajoute, parmi celles terminées après son activation (même règle que
    `stats.split_daily_quota`)."""
    counted: list[DuoGame] = []
    over: list[DuoGame] = []
    extra_used = 0
    for game in sorted(games, key=lambda g: (g.end, g.match_id)):
        if limit <= 0 or len(counted) < limit:
            counted.append(game)
        elif joker is not None and game.end >= joker[0] and extra_used < joker[1]:
            counted.append(game)
            extra_used += 1
        else:
            over.append(game)
    return counted, over


def team_stage_games(
    team_id: int,
    member_parts: Sequence[Iterable[MatchParticipant]],
    stages: Sequence[Stage],
    jokers: Iterable[Joker],
    limit: int,
    tz: tzinfo,
) -> tuple[list[DuoGame], list[DuoGame]]:
    """(comptées, hors quota) d'un duo sur toutes les étapes ; `DuoGame.stage_number` renseigné.

    `member_parts` : participations de chaque membre du duo (anciens membres compris)."""
    planned = [s for s in stages if s.starts_at is not None and s.ends_at is not None]
    by_stage: dict[int, list[DuoGame]] = defaultdict(list)
    for game in team_duo_games(team_id, member_parts):
        stage = stage_at(game.end, planned)
        if stage is not None:
            game.stage_number = stage.number
            by_stage[stage.number].append(game)
    joker_by_stage = stage_jokers(jokers, planned, tz)
    counted: list[DuoGame] = []
    over: list[DuoGame] = []
    for number in sorted(by_stage):
        ok, ko = split_stage_quota(by_stage[number], int(limit), joker_by_stage.get(number))
        for game in ok:
            game.counted = True
        counted.extend(ok)
        over.extend(ko)
    return counted, over


# --------------------------------------------------------------------------- #
# Résultats
# --------------------------------------------------------------------------- #


@dataclass
class RaceTeam:
    team_id: int
    name: str
    color: str
    slot: int
    players: list[Player] = field(default_factory=list)  # joueurs actifs du duo (ordre des id)
    jokers: dict[int, tuple[datetime, int]] = field(default_factory=dict)  # par numéro d'étape


@dataclass
class StageResult:
    team_id: int
    name: str
    color: str
    slot: int
    position: int | None = None  # None : pas joué
    lp: int = 0
    lp_pending: bool = False
    games: int = 0
    wins: int = 0
    over_quota: int = 0
    place_points: int = 0
    mission_done: bool = False
    mission_points: int = 0
    monument_points: int = 0
    points: int = 0

    @property
    def played(self) -> bool:
        return self.games > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "position": self.position,
            "team_id": self.team_id,
            "name": self.name,
            "color": self.color,
            "lp": self.lp,
            "lp_pending": self.lp_pending,
            "games": self.games,
            "wins": self.wins,
            "over_quota": self.over_quota,
            "place_points": self.place_points,
            "mission_done": self.mission_done,
            "mission_points": self.mission_points,
            "monument_points": self.monument_points,
            "points": self.points,
            "played": self.played,
        }


@dataclass
class StageOutcome:
    stage: Stage
    status: str
    mission: Mission | None  # None : pas de mission, ou tirage pas encore révélé
    monument: Monument | None
    params: dict[str, float]
    results: list[StageResult] = field(default_factory=list)  # [] tant que l'étape n'a pas commencé
    progress: dict[int, MonumentProgress] = field(default_factory=dict)
    conquerors: list[int] = field(default_factory=list)  # duos qui ont conquis le monument
    games: dict[int, list[DuoGame]] = field(default_factory=dict)  # parties comptées par duo
    over: dict[int, list[DuoGame]] = field(default_factory=dict)  # parties hors quota par duo

    @property
    def number(self) -> int:
        return int(self.stage.number)

    @property
    def started(self) -> bool:
        return self.status in STARTED_STATUSES

    def result(self, team_id: int) -> StageResult | None:
        return next((r for r in self.results if r.team_id == team_id), None)

    @property
    def winner(self) -> StageResult | None:
        return next((r for r in self.results if r.position == 1), None)


@dataclass
class Standing:
    team: RaceTeam
    position: int = 0
    points: int = 0
    stages_won: int = 0
    lp: int = 0
    per_stage: list[int | None] = field(default_factory=list)
    provisional: bool = False


@dataclass
class RaceState:
    challenge: Challenge
    now: datetime
    places: list[int]
    stages: list[StageOutcome]
    standings: list[Standing]
    teams: dict[int, RaceTeam]
    counted: dict[int, list[DuoGame]]  # par duo, toutes étapes
    over: dict[int, list[DuoGame]]
    names: dict[int, str]

    def stage(self, number: int | None) -> StageOutcome | None:
        return next((s for s in self.stages if s.number == number), None) if number is not None else None

    @property
    def current(self) -> StageOutcome | None:
        """Étape en cours, sinon celle qui vient de finir (provisoire)."""
        live = next((s for s in self.stages if s.status == LIVE), None)
        return live or next((s for s in reversed(self.stages) if s.status == PROVISIONAL), None)

    @property
    def next(self) -> StageOutcome | None:
        upcoming = [s for s in self.stages if s.status == UPCOMING]
        return min(upcoming, key=lambda s: as_utc(s.stage.starts_at)) if upcoming else None  # type: ignore[arg-type,return-value]

    @property
    def focus(self) -> StageOutcome | None:
        """Étape à mettre en avant : en cours, sinon à venir, sinon la dernière commencée."""
        started = [s for s in self.stages if s.started]
        return self.current or self.next or (started[-1] if started else None)

    def standing(self, team_id: int) -> Standing | None:
        return next((s for s in self.standings if s.team.team_id == team_id), None)

    def counted_match_ids(self, player_id: int) -> set[str]:
        return {g.match_id for games in self.counted.values() for g in games if player_id in (g.a.player_id, g.b.player_id)}


def _truncate_second(value: datetime) -> datetime:
    return value.replace(microsecond=0)


def compute_race(
    *,
    challenge: Challenge,
    stages: Sequence[Stage],
    teams: Sequence[Team],
    players: Sequence[Player],
    participants_by: Mapping[int, Sequence[MatchParticipant]],
    jokers_by_team: Mapping[int, Sequence[Joker]],
    tz: tzinfo,
    now: datetime,
) -> RaceState:
    """Résultats de toutes les étapes et classement général (calcul pur, données déjà chargées).

    `players` : joueurs actifs, plus les anciens membres d'un duo (désactivés en cours de course :
    leurs parties avec le duo restent comptées) ; `participants_by` : leurs participations (toutes
    files, triées ou non). `RaceTeam.players` : membres actifs seulement. Les missions doivent avoir
    été tirées avant (`ensure_missions_drawn`).
    """
    now = as_utc(now)  # type: ignore[assignment]
    places = parse_stage_points(challenge.stage_points)
    mission_points = max(0, int(challenge.mission_points or 0))
    monument_points = max(0, int(challenge.monument_points or 0))
    limit = int(challenge.games_per_day or 0)
    ordered_stages = sorted(stages, key=lambda s: s.number)
    names = {int(p.id): p.display_name for p in players if p.id is not None}

    race_teams: dict[int, RaceTeam] = {}
    counted_by: dict[int, list[DuoGame]] = {}
    over_by: dict[int, list[DuoGame]] = {}
    planned = [s for s in ordered_stages if s.starts_at is not None and s.ends_at is not None]
    for team in sorted(teams, key=lambda t: (t.slot, t.id or 0)):
        if team.id is None:
            continue
        roster = sorted((p for p in players if p.team_id == team.id and p.id is not None), key=lambda p: p.id)  # type: ignore[arg-type,return-value]
        members = [p for p in roster if p.active]
        jokers = list(jokers_by_team.get(team.id, []))
        race_teams[team.id] = RaceTeam(
            team.id, team.name, team.color, int(team.slot), members, stage_jokers(jokers, planned, tz)
        )
        if len(roster) >= 2:
            counted, over = team_stage_games(
                team.id,
                [participants_by.get(p.id, []) for p in roster],  # type: ignore[arg-type]
                ordered_stages,
                jokers,
                limit,
                tz,
            )
        else:
            counted, over = [], []  # toujours en duo : un duo incomplet ne marque rien
        counted_by[team.id] = counted
        over_by[team.id] = over

    context = MissionContext.build(
        (part for parts in participants_by.values() for part in parts), challenge.start_at
    )
    outcomes: list[StageOutcome] = []
    for stage in ordered_stages:
        status = stage_status(stage, now)
        started = status in STARTED_STATUSES
        mission = missions.get_mission(stage.mission_key) if (started or not stage.mission_drawn) else None
        monument = monuments.get_monument(stage.monument_key)
        params = monuments.effective_params(stage.monument_key, stage.monument_params)
        outcome = StageOutcome(stage=stage, status=status, mission=mission, monument=monument, params=params)
        if started:
            _score_stage(outcome, race_teams, counted_by, over_by, context, names, places, mission_points, monument_points)
        outcomes.append(outcome)

    standings = _standings(race_teams, outcomes)
    return RaceState(
        challenge=challenge,
        now=now,
        places=places,
        stages=outcomes,
        standings=standings,
        teams=race_teams,
        counted=counted_by,
        over=over_by,
        names=names,
    )


def _score_stage(
    outcome: StageOutcome,
    teams: Mapping[int, RaceTeam],
    counted_by: Mapping[int, list[DuoGame]],
    over_by: Mapping[int, list[DuoGame]],
    context: MissionContext,
    names: Mapping[int, str],
    places: Sequence[int],
    mission_points: int,
    monument_points: int,
) -> None:
    number = outcome.number
    results: list[StageResult] = []
    for team_id, team in teams.items():
        games = [g for g in counted_by.get(team_id, []) if g.stage_number == number]
        over = [g for g in over_by.get(team_id, []) if g.stage_number == number]
        outcome.games[team_id] = games
        outcome.over[team_id] = over
        result = StageResult(
            team_id=team_id,
            name=team.name,
            color=team.color,
            slot=team.slot,
            lp=sum(g.lp for g in games),
            lp_pending=any(g.lp_pending for g in games),
            games=len(games),
            wins=sum(1 for g in games if g.win),
            over_quota=len(over),
        )
        result.mission_done = missions.mission_done(outcome.mission, games, context) is not None
        result.mission_points = mission_points if result.mission_done else 0
        if outcome.monument is not None:
            progress = outcome.monument.evaluate(games, outcome.params, names)
            outcome.progress[team_id] = progress
        results.append(result)

    played = sorted((r for r in results if r.played), key=lambda r: (-r.lp, -r.wins, r.slot))
    for position, result in enumerate(played, start=1):
        result.position = position
        result.place_points = place_points(places, position)

    done = {team_id: p for team_id, p in outcome.progress.items() if p.done and p.done_at is not None}
    if done:
        first = min(_truncate_second(p.done_at) for p in done.values())  # type: ignore[arg-type]
        outcome.conquerors = sorted(
            (team_id for team_id, p in done.items() if _truncate_second(p.done_at) == first),  # type: ignore[arg-type]
            key=lambda team_id: teams[team_id].slot,
        )
    for result in results:
        if result.team_id in outcome.conquerors:
            result.monument_points = monument_points
        result.points = result.place_points + result.mission_points + result.monument_points
    unplayed = sorted((r for r in results if not r.played), key=lambda r: r.slot)
    outcome.results = played + unplayed


def _standings(teams: Mapping[int, RaceTeam], outcomes: Sequence[StageOutcome]) -> list[Standing]:
    provisional = any(o.status in (LIVE, PROVISIONAL) for o in outcomes)
    standings = []
    for team_id, team in teams.items():
        standing = Standing(team=team, provisional=provisional)
        for outcome in outcomes:
            result = outcome.result(team_id) if outcome.started else None
            # None : étape pas commencée, ou duo qui n'y a pas joué (« pas joué » ≠ 0 point marqué)
            standing.per_stage.append(result.points if result is not None and result.played else None)
            if result is None:
                continue
            standing.points += result.points
            standing.lp += result.lp
            standing.stages_won += 1 if result.position == 1 else 0
        standings.append(standing)
    standings.sort(key=lambda s: race_sort_key(s.points, s.stages_won, s.lp, s.team.slot))
    for position, standing in enumerate(standings, start=1):
        standing.position = position
    return standings


# --------------------------------------------------------------------------- #
# Chargement
# --------------------------------------------------------------------------- #


def race_players(session: Session) -> list[Player]:
    """Joueurs actifs et anciens membres d'un duo (désactivés, toujours rattachés à leur duo)."""
    return list(
        session.exec(
            select(Player).where(col(Player.active).is_(True) | col(Player.team_id).is_not(None)).order_by(col(Player.id))
        ).all()
    )


def load_race(
    session: Session, challenge: Challenge, *, now: datetime | None = None, rng: random.Random | None = None
) -> RaceState:
    """Charge étapes, duos, joueurs actifs, participations et jokers (une requête chacun), tire les
    missions dues, puis calcule la course."""
    now = as_utc(now) or utcnow()
    stages = load_stages(session)
    ensure_missions_drawn(session, challenge, stages, now, rng)
    teams = list(session.exec(select(Team).order_by(col(Team.slot), col(Team.id))).all())
    players = race_players(session)
    ids = [p.id for p in players if p.id is not None]
    participants_by: dict[int, list[MatchParticipant]] = defaultdict(list)
    if ids:
        for part in session.exec(
            select(MatchParticipant)
            .where(col(MatchParticipant.player_id).in_(ids))
            .order_by(col(MatchParticipant.game_start), col(MatchParticipant.id))
        ).all():
            participants_by[part.player_id].append(part)
    jokers_by_team: dict[int, list[Joker]] = defaultdict(list)
    team_ids = [t.id for t in teams if t.id is not None]
    if team_ids:
        for joker in session.exec(
            select(Joker).where(col(Joker.team_id).in_(team_ids)).order_by(col(Joker.activated_at), col(Joker.id))
        ).all():
            jokers_by_team[joker.team_id].append(joker)
    return compute_race(
        challenge=challenge,
        stages=stages,
        teams=teams,
        players=players,
        participants_by=participants_by,
        jokers_by_team=jokers_by_team,
        tz=get_settings().tz,
        now=now,
    )


# --------------------------------------------------------------------------- #
# Sérialisation (`GET /api/race`, `GET /api/race/teams/{id}`)
# --------------------------------------------------------------------------- #


def _iso(value: datetime | None) -> str | None:
    aware = as_utc(value)
    return aware.isoformat() if aware is not None else None


def map_points(stages: Sequence[Stage]) -> dict[int, tuple[float, float, bool]]:
    """(lat, lon, approximatif) de chaque étape : ville connue, sinon placée sur un tracé
    schématique entre ses voisines connues."""
    ordered = sorted(stages, key=lambda s: s.number)
    known = {s.number: city_coords(s.city) for s in ordered}
    out: dict[int, tuple[float, float, bool]] = {}
    for index, stage in enumerate(ordered):
        coords = known[stage.number]
        if coords is not None:
            out[stage.number] = (coords[0], coords[1], False)
            continue
        before = next(((i, known[s.number]) for i, s in reversed(list(enumerate(ordered[:index]))) if known[s.number]), None)
        after = next(((i, known[s.number]) for i, s in enumerate(ordered) if i > index and known[s.number]), None)
        if before and after:
            ratio = (index - before[0]) / (after[0] - before[0])
            lat = before[1][0] + (after[1][0] - before[1][0]) * ratio  # type: ignore[index]
            lon = before[1][1] + (after[1][1] - before[1][1]) * ratio  # type: ignore[index]
        elif before:
            steps = index - before[0]
            lat, lon = before[1][0] + SCHEMATIC_STEP[0] * steps, before[1][1] + SCHEMATIC_STEP[1] * steps  # type: ignore[index]
        elif after:
            steps = after[0] - index
            lat, lon = after[1][0] - SCHEMATIC_STEP[0] * steps, after[1][1] - SCHEMATIC_STEP[1] * steps  # type: ignore[index]
        else:
            lat, lon = SCHEMATIC_ORIGIN[0] + SCHEMATIC_STEP[0] * index, SCHEMATIC_ORIGIN[1] + SCHEMATIC_STEP[1] * index
        out[stage.number] = (round(lat, 4), round(lon, 4), True)
    return out


def mission_view(outcome: StageOutcome, challenge: Challenge) -> dict[str, Any] | None:
    if outcome.mission is None:
        return None
    return {**outcome.mission.to_dict(), "points": int(challenge.mission_points or 0), "drawn": bool(outcome.stage.mission_drawn)}


def conquered_view(outcome: StageOutcome, state: RaceState) -> list[dict[str, Any]]:
    out = []
    for team_id in outcome.conquerors:
        team = state.teams[team_id]
        progress = outcome.progress[team_id]
        out.append(
            {"team_id": team_id, "name": team.name, "color": team.color, "at": _iso(progress.done_at), "detail": progress.detail}
        )
    return out


def monument_view(outcome: StageOutcome, state: RaceState) -> dict[str, Any] | None:
    monument = outcome.monument
    if monument is None:
        return None
    progress = {}
    for team_id, p in outcome.progress.items():
        progress[str(team_id)] = {
            **p.to_dict(),
            "conquered": team_id in outcome.conquerors,
            "missed": bool(outcome.conquerors) and team_id not in outcome.conquerors,
        }
    return {
        "key": monument.key,
        "title": monument.title,
        "rule": monument.rule(outcome.params),
        "params": outcome.params,
        "points": int(state.challenge.monument_points or 0),
        "conquered": conquered_view(outcome, state),
        "progress": progress,
    }


def stage_view(outcome: StageOutcome, state: RaceState, coords: Mapping[int, tuple[float, float, bool]]) -> dict[str, Any]:
    stage = outcome.stage
    lat, lon, approx = coords.get(outcome.number, (None, None, True))
    return {
        "number": outcome.number,
        "city": stage.city,
        "landmark": stage.landmark,
        "lat": lat,
        "lon": lon,
        "approx": approx,
        "starts_at": _iso(stage.starts_at),
        "ends_at": _iso(stage.ends_at),
        "status": outcome.status,
        "provisional_until": _iso(as_utc(stage.ends_at) + PROVISIONAL_DELAY) if stage.ends_at is not None else None,  # type: ignore[operator]
        "mission": mission_view(outcome, state.challenge),
        "monument": monument_view(outcome, state),
        "results": [r.to_dict() for r in outcome.results],
    }


def _players_view(team: RaceTeam) -> list[dict[str, Any]]:
    return [
        {
            "player_id": p.id,
            "display_name": p.display_name,
            "icon_url": ddragon.profile_icon_url(ddragon.CURRENT_VERSION, p.profile_icon_id),
        }
        for p in team.players
    ]


def standing_view(standing: Standing) -> dict[str, Any]:
    team = standing.team
    return {
        "position": standing.position,
        "team_id": team.team_id,
        "name": team.name,
        "color": team.color,
        "players": _players_view(team),
        "points": standing.points,
        "stages_won": standing.stages_won,
        "lp": standing.lp,
        "per_stage": list(standing.per_stage),
        "provisional": standing.provisional,
    }


def race_payload(state: RaceState) -> dict[str, Any]:
    """Réponse de `GET /api/race`."""
    challenge = state.challenge
    coords = map_points([o.stage for o in state.stages])
    current, upcoming = state.current, state.next
    return {
        "format": challenge.format or FORMAT_CLASSIC,
        "status": getattr(challenge.status, "value", challenge.status),
        "points": {
            "places": list(state.places),
            "mission": int(challenge.mission_points or 0),
            "monument": int(challenge.monument_points or 0),
        },
        "games_per_stage": int(challenge.games_per_day or 0),
        "joker_extra_games": int(challenge.joker_extra_games or 0),
        "current_stage": current.number if current is not None else None,
        "next_stage": upcoming.number if upcoming is not None else None,
        "stages": [stage_view(o, state, coords) for o in state.stages],
        "standings": [standing_view(s) for s in state.standings],
        "generated_at": state.now.isoformat(),
    }


def remaining_games(state: RaceState, outcome: StageOutcome | None, team_id: int) -> int | None:
    """Parties encore comptées pour ce duo sur l'étape (quota + joker) ; None sans quota ni étape."""
    limit = int(state.challenge.games_per_day or 0)
    team = state.teams.get(team_id)
    if outcome is None or team is None or limit <= 0 or outcome.status == UNPLANNED:
        return None
    if outcome.status in (PROVISIONAL, FINAL):
        return 0
    joker = team.jokers.get(outcome.number)
    played = len(outcome.games.get(team_id, []))
    return max(0, limit + (joker[1] if joker is not None else 0) - played)


def team_payload(state: RaceState, team_id: int) -> dict[str, Any] | None:
    """Réponse de `GET /api/race/teams/{team_id}` : le duo sur l'étape en cours (sinon à venir,
    sinon la dernière) ; None si le duo n'existe pas."""
    team = state.teams.get(team_id)
    if team is None:
        return None
    outcome = state.focus
    standing = state.standing(team_id)
    coords = map_points([o.stage for o in state.stages])
    result = outcome.result(team_id) if outcome is not None else None
    stage = None
    mission = None
    monument = None
    if outcome is not None:
        view = stage_view(outcome, state, coords)
        stage = {key: value for key, value in view.items() if key not in ("results", "mission", "monument")}
        mission_info = view["mission"]
        if mission_info is not None:
            mission = {**mission_info, "done": bool(result and result.mission_done)}
        monument_info = view["monument"]
        if monument_info is not None:
            progress = outcome.progress.get(team_id)
            monument = {
                **{k: v for k, v in monument_info.items() if k != "progress"},
                "progress": progress.to_dict() if progress is not None else None,
                "conquered_by_me": team_id in outcome.conquerors,
                "conquered_by_other": bool(outcome.conquerors) and team_id not in outcome.conquerors,
            }
    return {
        "team": {"id": team.team_id, "name": team.name, "color": team.color, "slot": team.slot, "players": _players_view(team)},
        "stage": stage,
        "position": result.position if result is not None else None,
        "points": result.points if result is not None else 0,
        "result": result.to_dict() if result is not None else None,
        "mission": mission,
        "monument": monument,
        "remaining_games": remaining_games(state, outcome, team_id),
        "standing": {
            "position": standing.position,
            "points": standing.points,
            "stages_won": standing.stages_won,
            "lp": standing.lp,
        }
        if standing is not None
        else None,
        "generated_at": state.now.isoformat(),
    }


def stage_admin_view(stage: Stage) -> dict[str, Any]:
    """Étape complète pour l'Admin (paramètres du monument effectifs)."""
    return {
        "id": stage.id,
        "number": stage.number,
        "city": stage.city,
        "landmark": stage.landmark,
        "known_city": city_coords(stage.city) is not None,
        "starts_at": _iso(stage.starts_at),
        "ends_at": _iso(stage.ends_at),
        "status": stage_status(stage, utcnow()),
        "mission_key": stage.mission_key,
        "mission_drawn": bool(stage.mission_drawn),
        "monument_key": stage.monument_key,
        "monument_params": monuments.effective_params(stage.monument_key, stage.monument_params),
        "monument_params_custom": monuments.parse_params(stage.monument_params) or None,
        "start_announced_at": _iso(stage.start_announced_at),
        "end_announced_at": _iso(stage.end_announced_at),
        "monument_announced_at": _iso(stage.monument_announced_at),
    }


def race_config(challenge: Challenge, stages: Sequence[Stage]) -> dict[str, Any]:
    """Réponse de `GET /api/admin/race`."""
    return {
        "format": challenge.format or FORMAT_CLASSIC,
        "stage_points": parse_stage_points(challenge.stage_points),
        "mission_points": int(challenge.mission_points or 0),
        "monument_points": int(challenge.monument_points or 0),
        "games_per_day": int(challenge.games_per_day or 0),
        "duo_rank_check": bool(challenge.duo_rank_check),
        "max_tier_gap": int(get_settings().duo_max_tier_gap),
        "stages": [stage_admin_view(s) for s in sorted(stages, key=lambda s: s.number)],
        "missions": missions.catalogue(),
        "monuments": monuments.catalogue(),
        "cities": sorted(CITY_COORDS),
    }
