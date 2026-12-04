"""Format « race » : pour chaque partie d'un joueur, compte-t-elle pour la course, et sinon pourquoi.

Partagé par les pages (fil des parties, fiche joueur) et par le bot (cartes de résultat).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from sqlmodel import Session, col, select

from app.db.models import MatchParticipant, Player, Queue, Stage, game_end_of
from app.services import race as race_engine
from app.services.race import DuoGame, RaceState


# Format « race » : pourquoi une partie ne compte pas (libellé court du badge, explication au survol)
RACE_NOT_COUNTED: dict[str, tuple[str, str]] = {
    "remake": ("remake", "Remake : ne compte jamais."),
    "queue": ("hors Solo/Duo", "Seules les parties classées Solo/Duo comptent pour la course."),
    "inactive": ("joueur inactif", "Joueur désactivé par l'organisateur : ses parties ne comptent pas."),
    "no_duo": ("sans duo", "Toujours en duo : ce joueur n'a pas (encore) de duo complet, la partie ne compte pas."),
    "solo": ("partie en solo", "Toujours en duo : {name} a joué sans {partner}, la partie ne compte pas."),
    "versus": ("contre son coéquipier", "{name} et {partner} étaient dans des équipes adverses : la partie ne compte pas."),
    "side_unknown": ("équipe inconnue", "Équipe de {name} ou de {partner} inconnue dans cette partie : elle ne compte pas."),
    "off_stage": ("hors étape", "Partie terminée en dehors des étapes de la course : elle ne compte pas."),
    "over_quota": ("hors quota", "Au-delà des {limit} parties comptées par duo pour l'étape {stage} ({city}) : ne compte pas."),
    "not_counted": ("ne compte pas", "Cette partie ne compte pas pour la course."),
}


def rows_by_match(session: Session, participants: Sequence[MatchParticipant]) -> dict[str, list[MatchParticipant]]:
    """Toutes les lignes (tous joueurs du challenge) des parties données, par partie."""
    match_ids = sorted({p.match_id for p in participants})
    rows: dict[str, list[MatchParticipant]] = defaultdict(list)
    if not match_ids:
        return rows
    for row in session.exec(select(MatchParticipant).where(col(MatchParticipant.match_id).in_(match_ids))).all():
        rows[row.match_id].append(row)
    return rows


def race_game_flags(
    race_state: RaceState,
    participants: Sequence[MatchParticipant],
    players: Mapping[int, Player],
    rows_by_match: Mapping[str, Sequence[MatchParticipant]],
) -> dict[tuple[int, str], dict[str, Any]]:
    """Format « race » : pour chaque (joueur, partie), `{counted, stage, city, reason, label, detail,
    index, limit}`.

    `counted` : partie comptée pour la course (en duo, dans une étape, dans le quota) ; sinon
    `reason` (clé de `RACE_NOT_COUNTED`, la première qui s'applique : remake, file, joueur inactif,
    sans duo, en solo, contre son coéquipier, hors étape, hors quota). `stage` / `city` : étape dans
    laquelle la partie s'est terminée (None : hors étape), même si elle ne compte pas. `index` :
    rang de la partie comptée parmi celles du duo dans l'étape (1 = la première ; None sinon).
    """
    counted: dict[tuple[int, str], DuoGame] = {}
    rank_in_stage: dict[tuple[int, str], int] = {}
    for team_id, games in race_state.counted.items():
        seen: dict[int | None, int] = defaultdict(int)
        for game in sorted(games, key=lambda g: g.end):
            seen[game.stage_number] += 1
            rank_in_stage[(team_id, game.match_id)] = seen[game.stage_number]
    over: dict[tuple[int, str], DuoGame] = {}
    for target, games_by_team in ((counted, race_state.counted), (over, race_state.over)):
        for games in games_by_team.values():
            for game in games:
                for part in game.players:
                    target[(int(part.player_id), game.match_id)] = game
    planned = [o.stage for o in race_state.stages if o.stage.starts_at is not None and o.stage.ends_at is not None]
    base_limit = int(race_state.challenge.games_per_day or 0)

    def limit_for(team_id: int | None, stage_number: int | None) -> int:
        """Quota du duo pour l'étape : parties par étape + parties en plus de son joker."""
        team = race_state.teams.get(team_id) if team_id is not None else None
        joker = team.jokers.get(stage_number) if team is not None and stage_number is not None else None
        return base_limit + (int(joker[1]) if joker is not None else 0)

    names = dict(race_state.names)
    names.update({pid: p.display_name for pid, p in players.items()})
    out: dict[tuple[int, str], dict[str, Any]] = {}
    for part in participants:
        key = (int(part.player_id), part.match_id)
        stage = race_engine.stage_at(game_end_of(part), planned)
        game = counted.get(key) or over.get(key)
        player = players.get(int(part.player_id))
        team_id = game.team_id if game is not None else (player.team_id if player is not None else None)
        limit = limit_for(team_id, stage.number if stage is not None else None)
        flags: dict[str, Any] = {
            "counted": False,
            "stage": stage.number if stage is not None else None,
            "city": stage.city if stage is not None else None,
            "reason": None,
            "label": None,
            "detail": None,
            "index": None,
            "limit": limit,
        }
        context = {
            "name": names.get(int(part.player_id), "Ce joueur"),
            "partner": "son coéquipier",
            "limit": limit,
            "stage": flags["stage"],
            "city": flags["city"],
        }
        if key in counted:
            flags["counted"] = True
            flags["index"] = rank_in_stage.get((counted[key].team_id, part.match_id))
            flags["label"] = f"Étape {stage.number} · {stage.city}" if stage is not None else "Comptée"
            flags["detail"] = "Partie en duo comptée pour la course" + (
                f" (étape {stage.number}, {stage.city})." if stage is not None else "."
            )
            out[key] = flags
            continue
        reason = "over_quota" if key in over else _race_reason(part, race_state, players, rows_by_match, stage, context)
        label, detail = RACE_NOT_COUNTED[reason]
        if reason == "queue" and part.queue in (Queue.FLEX, Queue.FLEX.value):
            label = "partie en Flex"
        flags.update({"reason": reason, "label": label, "detail": detail.format(**context)})
        out[key] = flags
    return out


def _race_reason(
    part: MatchParticipant,
    race_state: RaceState,
    players: Mapping[int, Player],
    rows_by_match: Mapping[str, Sequence[MatchParticipant]],
    stage: Stage | None,
    context: dict[str, Any],
) -> str:
    """Raison (clé de `RACE_NOT_COUNTED`) d'une partie ni comptée ni hors quota."""
    if part.is_remake:
        return "remake"
    if part.queue not in (Queue.SOLO, Queue.SOLO.value):
        return "queue"
    player = players.get(int(part.player_id))
    if player is None or not player.active:
        return "inactive"
    team = race_state.teams.get(player.team_id) if player.team_id is not None else None
    if team is None or len(team.players) != 2:
        return "no_duo"
    partner = next((p for p in team.players if p.id != part.player_id), None)
    if partner is None:
        return "no_duo"
    context["partner"] = partner.display_name
    partner_row = next((r for r in rows_by_match.get(part.match_id, []) if r.player_id == partner.id), None)
    if partner_row is None:
        return "solo"
    if part.team_side is None or partner_row.team_side is None:
        return "side_unknown"
    if part.team_side != partner_row.team_side:
        return "versus"
    if stage is None:
        return "off_stage"
    return "not_counted"
