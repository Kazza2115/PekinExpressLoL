"""Missions du soir (format « race ») : un défi par étape, `+Challenge.mission_points` pour chaque
duo qui le réussit dans une partie comptée de l'étape.

Une mission teste une partie comptée du duo (`race.DuoGame` : les deux lignes `MatchParticipant`,
même partie, même côté) avec l'historique des joueurs (`MissionContext`). Toutes demandent une
victoire (« Gagnez … »). Sans choix de l'organisateur (`Stage.mission_key` à None), la mission est
tirée au sort au départ de l'étape (`draw_mission`), sans répéter une mission déjà tirée dans le
challenge tant que c'est possible.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.db.models import MatchParticipant, Queue, game_end_of
from app.db.session import as_utc
from app.services.stats import kda

if TYPE_CHECKING:
    from app.services.race import DuoGame

LONG_WIN_MIN_S = 35 * 60
FAST_WIN_MAX_S = 25 * 60
BOTH_KDA_MIN = 4
VISION_MIN = 60  # « dépasse 60 » : strictement plus
DAMAGE_SHARE_MIN = 35.0  # % des dégâts de l'équipe
KILL_PARTICIPATION_MIN = 65.0  # % chacun


@dataclass
class MissionContext:
    """Historique utile aux missions : première fin de partie Solo/Duo (hors remake, depuis le début
    du challenge) de chaque joueur sur chaque champion."""

    first_game_end: dict[tuple[int, str], datetime] = field(default_factory=dict)

    @classmethod
    def build(cls, participants: Iterable[MatchParticipant], start_at: datetime | None) -> MissionContext:
        start = as_utc(start_at)
        first: dict[tuple[int, str], datetime] = {}
        for part in participants:
            if part.is_remake or part.queue not in (Queue.SOLO, Queue.SOLO.value):
                continue
            ended = game_end_of(part)
            if start is not None and ended < start:
                continue
            key = (int(part.player_id), part.champion_name)
            if key not in first or ended < first[key]:
                first[key] = ended
        return cls(first_game_end=first)

    def is_new_champion(self, part: MatchParticipant) -> bool:
        """Aucune partie Solo/Duo de ce joueur sur ce champion terminée avant celle-ci."""
        first = self.first_game_end.get((int(part.player_id), part.champion_name))
        return first is None or first >= game_end_of(part)


@dataclass(frozen=True)
class Mission:
    key: str
    title: str
    description: str  # une phrase « Gagnez … »
    test: Callable[[DuoGame, MissionContext], bool]

    def check(self, game: DuoGame, context: MissionContext) -> bool:
        """Réussie par cette partie comptée (une victoire qui remplit la condition)."""
        return bool(game.win) and bool(self.test(game, context))

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.title, "description": self.description}


def _both(game: DuoGame) -> tuple[MatchParticipant, MatchParticipant]:
    return game.a, game.b


def _kda(part: MatchParticipant) -> float:
    return kda(int(part.kills or 0), int(part.deaths or 0), int(part.assists or 0))


MISSIONS: tuple[Mission, ...] = (
    Mission(
        "new_champion",
        "Terre inconnue",
        "Gagnez une partie avec un champion que l'un de vous n'a jamais joué pendant la course.",
        lambda g, ctx: any(ctx.is_new_champion(p) for p in _both(g)),
    ),
    Mission(
        "both_kda",
        "Duo impeccable",
        f"Gagnez une partie où vous avez tous les deux un KDA d'au moins {BOTH_KDA_MIN}.",
        lambda g, ctx: all(_kda(p) >= BOTH_KDA_MIN for p in _both(g)),
    ),
    Mission(
        "first_blood",
        "Premier sang",
        "Gagnez une partie où l'un de vous fait le premier sang.",
        lambda g, ctx: any(bool(p.first_blood_kill) for p in _both(g)),
    ),
    Mission(
        "long_win",
        "Marathon",
        "Gagnez une partie de plus de 35 minutes.",
        lambda g, ctx: int(g.duration) > LONG_WIN_MIN_S,
    ),
    Mission(
        "fast_win",
        "Express",
        "Gagnez une partie en moins de 25 minutes.",
        lambda g, ctx: int(g.duration) < FAST_WIN_MAX_S,
    ),
    Mission(
        "vision_win",
        "Phare dans la nuit",
        f"Gagnez une partie où l'un de vous a un score de vision supérieur à {VISION_MIN}.",
        lambda g, ctx: any(int(p.vision_score or 0) > VISION_MIN for p in _both(g)),
    ),
    Mission(
        "damage_win",
        "Artillerie lourde",
        "Gagnez une partie où l'un de vous fait au moins 35 % des dégâts de son équipe.",
        lambda g, ctx: any(p.damage_share is not None and p.damage_share >= DAMAGE_SHARE_MIN for p in _both(g)),
    ),
    Mission(
        "kp_win",
        "Toujours ensemble",
        "Gagnez une partie avec au moins 65 % de participation aux kills chacun.",
        lambda g, ctx: all(
            p.kill_participation is not None and p.kill_participation >= KILL_PARTICIPATION_MIN for p in _both(g)
        ),
    ),
)
MISSIONS_BY_KEY: dict[str, Mission] = {mission.key: mission for mission in MISSIONS}
MISSION_KEYS: tuple[str, ...] = tuple(MISSIONS_BY_KEY)


def get_mission(key: str | None) -> Mission | None:
    return MISSIONS_BY_KEY.get(key) if key else None


def catalogue() -> list[dict[str, Any]]:
    """Catalogue public (Admin, page des règles)."""
    return [mission.to_dict() for mission in MISSIONS]


def draw_mission(already: Iterable[str | None], rng: random.Random | None = None) -> str:
    """Tire une mission au sort parmi les moins tirées jusqu'ici (`already` : missions des autres
    étapes) : pas de répétition tant qu'il reste des missions jamais tirées."""
    rng = rng or random.Random()
    counts = {key: 0 for key in MISSION_KEYS}
    for key in already:
        if key in counts:
            counts[key] += 1
    fewest = min(counts.values())
    return rng.choice(sorted(key for key, count in counts.items() if count == fewest))


def mission_done(mission: Mission | None, games: Iterable[DuoGame], context: MissionContext) -> DuoGame | None:
    """Première partie comptée (ordre de fin) qui réussit la mission ; None sinon."""
    if mission is None:
        return None
    return next((game for game in games if mission.check(game, context)), None)
