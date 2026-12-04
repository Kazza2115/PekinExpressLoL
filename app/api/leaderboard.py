"""Construction du classement : chargement des données puis calculs purs (`services.stats`).

La fenêtre d'un joueur est celle de son duo (`Team.window_*`) sinon celle du challenge.
Tant que le challenge n'a pas démarré, la fenêtre est ouverte (`None`) : les pages
montrent alors les stats sur tout l'historique connu.

Format « race » (course par étapes, `services.race`) : les stats ne portent que sur les parties
comptées (en duo, dans une étape, dans le quota de l'étape), sans fenêtre ni quota quotidien ;
les LP nets d'un joueur sont la somme de ses `counted_lp` et les duos sont classés aux points.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlmodel import Session, col, select

from app.config import get_settings
from app.db.models import (
    Challenge,
    ChallengeStatus,
    Joker,
    MatchParticipant,
    Player,
    Queue,
    RankSnapshot,
    Stage,
    Team,
    game_end_of,
    utcnow,
)
from app.db.session import as_utc
from app.riot import ddragon
from app.services import race as race_engine
from app.services.double_lp import counted_lp
from app.services.race import DuoGame, RaceState
from app.services.stats import (
    Jokers,
    PlayerStats,
    TeamStats,
    compute_player_stats,
    compute_team_stats,
    day_key,
    fr_day_label,
    partner_record,
    rank_teams,
    rank_teams_race,
    sort_players,
    surrendered_by_them,
    surrendered_by_us,
)
from app.state import state

SORT_KEYS = ("lp_net", "winrate", "games", "kda")
STARTED_STATUSES = (ChallengeStatus.RUNNING, ChallengeStatus.FINISHED)


def challenge_window(challenge: Challenge) -> tuple[datetime | None, datetime | None]:
    """Fenêtre du challenge (UTC) ; (None, None) tant qu'il n'a pas démarré."""
    if challenge.status not in STARTED_STATUSES:
        return None, None
    return as_utc(challenge.start_at), as_utc(challenge.end_at)


def team_window(challenge: Challenge, team: Team | None) -> tuple[datetime | None, datetime | None]:
    """Fenêtre d'un duo : ses propres bornes si définies, sinon celles du challenge."""
    start, end = challenge_window(challenge)
    if team is not None:
        start = as_utc(team.window_start) or start
        end = as_utc(team.window_end) or end
    return start, end


def load_history(
    session: Session, player_ids: list[int]
) -> tuple[dict[int, list[RankSnapshot]], dict[int, list[MatchParticipant]]]:
    """Snapshots et participations des joueurs, triés par date croissante, groupés par joueur."""
    snapshots_by: dict[int, list[RankSnapshot]] = defaultdict(list)
    participants_by: dict[int, list[MatchParticipant]] = defaultdict(list)
    if not player_ids:
        return snapshots_by, participants_by
    snapshots = session.exec(
        select(RankSnapshot)
        .where(col(RankSnapshot.player_id).in_(player_ids))
        .order_by(col(RankSnapshot.captured_at), col(RankSnapshot.id))
    ).all()
    for snapshot in snapshots:
        snapshots_by[snapshot.player_id].append(snapshot)
    participants = session.exec(
        select(MatchParticipant)
        .where(col(MatchParticipant.player_id).in_(player_ids))
        .order_by(col(MatchParticipant.game_start), col(MatchParticipant.id))
    ).all()
    for participant in participants:
        participants_by[participant.player_id].append(participant)
    return snapshots_by, participants_by


def together_games(
    participants_a: list[MatchParticipant],
    participants_b: list[MatchParticipant],
    window_start: datetime | None,
    window_end: datetime | None,
    *,
    queue: Queue | None = Queue.SOLO,
    exclude_match_ids: set[str] | None = None,
) -> list[MatchParticipant]:
    """Participations du joueur A aux parties jouées *ensemble* avec le joueur B.

    Une partie compte si les deux y étaient, du même côté (`team_side` égal et connu),
    hors remake, et si elle se termine dans la fenêtre (`game_end_of`). Comme les stats
    joueur, seule la file `queue` est prise en compte (None → toutes les files).
    `exclude_match_ids` : parties hors quota quotidien de l'un ou l'autre (non comptées).
    """
    excluded = exclude_match_ids or set()
    start_utc = as_utc(window_start)
    end_utc = as_utc(window_end)

    def eligible(p: MatchParticipant) -> bool:
        if p.is_remake or p.team_side is None:
            return False
        return queue is None or p.queue == queue

    sides_a = {p.match_id: p for p in participants_a if eligible(p)}
    shared: list[MatchParticipant] = []
    seen: set[str] = set()
    for part_b in participants_b:
        if not eligible(part_b) or part_b.match_id in seen or part_b.match_id in excluded:
            continue
        part_a = sides_a.get(part_b.match_id)
        if part_a is None or part_a.team_side != part_b.team_side:
            continue
        ended_at = game_end_of(part_b)
        if start_utc is not None and ended_at < start_utc:
            continue
        if end_utc is not None and ended_at > end_utc:
            continue
        seen.add(part_b.match_id)
        shared.append(part_a)
    return shared


def together_record(
    participants_a: list[MatchParticipant],
    participants_b: list[MatchParticipant],
    window_start: datetime | None,
    window_end: datetime | None,
    *,
    queue: Queue | None = Queue.SOLO,
    exclude_match_ids: set[str] | None = None,
) -> tuple[int, int, int]:
    """(parties, victoires, défaites) jouées *ensemble* par deux joueurs (voir `together_games`)."""
    shared = together_games(
        participants_a, participants_b, window_start, window_end, queue=queue, exclude_match_ids=exclude_match_ids
    )
    wins = sum(1 for part in shared if part.win)
    return len(shared), wins, len(shared) - wins


def together_surrenders(
    participants_a: list[MatchParticipant],
    participants_b: list[MatchParticipant],
    window_start: datetime | None,
    window_end: datetime | None,
    *,
    queue: Queue | None = Queue.SOLO,
    exclude_match_ids: set[str] | None = None,
) -> tuple[int, int]:
    """(défaites, victoires) par abandon parmi les parties jouées ensemble : le duo ne les compte
    qu'une fois (les deux joueurs portent chacun l'abandon dans leurs stats)."""
    shared = together_games(
        participants_a, participants_b, window_start, window_end, queue=queue, exclude_match_ids=exclude_match_ids
    )
    return sum(1 for part in shared if surrendered_by_us(part)), sum(1 for part in shared if surrendered_by_them(part))


def load_jokers(session: Session, team_ids: list[int]) -> dict[int, list[Joker]]:
    """Jokers activés, par duo (ordre d'activation)."""
    if not team_ids:
        return {}
    rows = session.exec(
        select(Joker).where(col(Joker.team_id).in_(team_ids)).order_by(col(Joker.activated_at), col(Joker.id))
    ).all()
    by_team: dict[int, list[Joker]] = defaultdict(list)
    for joker in rows:
        by_team[joker.team_id].append(joker)
    return dict(by_team)


def jokers_by_day(jokers: list[Joker]) -> Jokers:
    """Jokers d'un duo → {journée : (activé à (UTC), parties en plus)} pour `split_daily_quota`."""
    days: Jokers = {}
    for joker in jokers:
        activated = as_utc(joker.activated_at)
        assert activated is not None
        if joker.day in days:  # deux jokers le même jour : les parties en plus s'additionnent
            first, extra = days[joker.day]
            days[joker.day] = (min(first, activated), extra + int(joker.extra_games))
        else:
            days[joker.day] = (activated, int(joker.extra_games))
    return days


def joker_summary(
    challenge: Challenge, team: Team, jokers: list[Joker], players: dict[int, str], now: datetime
) -> dict:
    """État du joker d'un duo pour l'interface : combien il en reste, s'il est actif aujourd'hui,
    s'il peut être activé maintenant (challenge en cours, dans la fenêtre du duo)."""
    tz = get_settings().tz
    today = day_key(now, tz)
    total = max(0, int(challenge.jokers_per_team or 0))
    used = len(jokers)
    start, end = team_window(challenge, team)
    now_utc = as_utc(now)
    in_window = (
        challenge.status == ChallengeStatus.RUNNING
        and start is not None
        and now_utc is not None
        and start <= now_utc
        and (end is None or now_utc < end)
    )
    active_today = any(joker.day == today for joker in jokers)
    return {
        "jokers_total": total,
        "jokers_used": used,
        "jokers_left": max(0, total - used),
        "joker_today": active_today,
        "joker_extra_games": int(challenge.joker_extra_games or 0),
        "can_use_joker": bool(in_window and used < total and not active_today and challenge.joker_extra_games),
        "jokers": [
            {
                "id": joker.id,
                "day": joker.day,
                "day_label": fr_day_label(joker.day),
                "activated_at": as_utc(joker.activated_at).isoformat(),  # type: ignore[union-attr]
                "player_id": joker.player_id,
                "player_name": players.get(joker.player_id) if joker.player_id is not None else None,
                "extra_games": joker.extra_games,
                "today": joker.day == today,
            }
            for joker in jokers
        ],
    }


def _player_stats(
    player: Player,
    challenge: Challenge,
    team: Team | None,
    snapshots: list[RankSnapshot],
    participants: list[MatchParticipant],
    now: datetime,
    jokers: list[Joker] | None = None,
) -> PlayerStats:
    window_start, window_end = team_window(challenge, team)
    return compute_player_stats(
        player=player,
        snapshots=snapshots,
        participants=participants,
        window_start=window_start,
        window_end=window_end,
        games_limit=challenge.games_per_day,
        tz=get_settings().tz,
        now=now,
        live=state.live_games.get(player.id),
        ddragon_version=ddragon.CURRENT_VERSION,
        jokers=jokers_by_day(jokers or []),
    )


def compute_single_player_stats(
    session: Session,
    challenge: Challenge,
    player: Player,
    team: Team | None,
    *,
    now: datetime | None = None,
) -> PlayerStats:
    """Stats d'un seul joueur (fiche), avec son coéquipier (`partner`) s'il a un duo complet."""
    now = now or utcnow()
    mates: list[Player] = []
    if team is not None and team.id is not None:
        mates = list(
            session.exec(
                select(Player)
                .where(col(Player.team_id) == team.id, col(Player.id) != player.id, col(Player.active).is_(True))
                .order_by(col(Player.id))
            ).all()
        )
    partner = mates[0] if len(mates) == 1 and player.active else None
    roster: list[Player] = []
    if race_engine.is_race(challenge) and team is not None and team.id is not None:
        # Course : anciens membres compris (désactivés en cours de course), leurs parties restent au duo
        roster = list(session.exec(select(Player).where(col(Player.team_id) == team.id).order_by(col(Player.id))).all())
    ids = list(dict.fromkeys([player.id] + ([partner.id] if partner is not None else []) + [p.id for p in roster]))
    snapshots_by, participants_by = load_history(session, [pid for pid in ids if pid is not None])
    team_jokers = load_jokers(session, [team.id]).get(team.id, []) if team is not None and team.id is not None else []
    if race_engine.is_race(challenge):
        return _race_single_player_stats(
            challenge,
            player,
            partner,
            team,
            roster,
            snapshots_by,
            participants_by,
            team_jokers,
            race_engine.load_stages(session),
            now,
        )
    stats = _player_stats(
        player, challenge, team, snapshots_by.get(player.id, []), participants_by.get(player.id, []), now, team_jokers
    )
    if partner is not None and partner.id is not None:
        window_start, window_end = team_window(challenge, team)
        partner_stats = _player_stats(
            partner,
            challenge,
            team,
            snapshots_by.get(partner.id, []),
            participants_by.get(partner.id, []),
            now,
            team_jokers,
        )
        stats.partner = partner_record(
            stats,
            partner_id=partner.id,
            display_name=partner.display_name,
            icon_url=ddragon.profile_icon_url(ddragon.CURRENT_VERSION, partner.profile_icon_id),
            together=together_record(
                participants_by.get(player.id, []),
                participants_by.get(partner.id, []),
                window_start,
                window_end,
                exclude_match_ids=set(stats.over_quota_match_ids) | set(partner_stats.over_quota_match_ids),
            ),
        )
    return stats


def counts_for_challenge(session: Session, challenge: Challenge, player: Player, participant: MatchParticipant) -> bool:
    """La partie compte pour le challenge : file Solo/Duo, terminée dans la fenêtre du duo et dans
    le quota du jour (joker compris). Format « race » : une des parties comptées du duo."""
    if participant.is_remake or participant.queue not in (Queue.SOLO, Queue.SOLO.value):
        return False
    if race_engine.is_race(challenge):
        return participant.match_id in race_counted_match_ids(session, challenge, player)
    team = session.get(Team, player.team_id) if player.team_id is not None else None
    start, end = team_window(challenge, team)
    ended = game_end_of(participant)
    if (start is not None and ended < start) or (end is not None and ended > end):
        return False
    stats = compute_single_player_stats(session, challenge, player, team)
    return participant.match_id not in set(stats.over_quota_match_ids)


def build_leaderboard(
    session: Session,
    challenge: Challenge,
    *,
    now: datetime | None = None,
    sort: str = "lp_net",
) -> tuple[list[TeamStats], list[PlayerStats]]:
    """Classement des duos (triés via `rank_teams`, ou aux points en format « race ») et des joueurs
    actifs (triés via `sort_players`)."""
    now = now or utcnow()
    if race_engine.is_race(challenge):
        race_teams, race_players, _state = build_race_leaderboard(session, challenge, now=now, sort=sort)
        return race_teams, race_players
    players = session.exec(select(Player).where(col(Player.active).is_(True)).order_by(col(Player.id))).all()
    teams = session.exec(select(Team).order_by(col(Team.slot), col(Team.id))).all()
    teams_by_id = {team.id: team for team in teams}
    snapshots_by, participants_by = load_history(session, [p.id for p in players if p.id is not None])
    jokers_by_team = load_jokers(session, [team.id for team in teams if team.id is not None])

    stats_by_player: dict[int, PlayerStats] = {}
    for player in players:
        assert player.id is not None
        team = teams_by_id.get(player.team_id) if player.team_id is not None else None
        stats_by_player[player.id] = _player_stats(
            player,
            challenge,
            team,
            snapshots_by.get(player.id, []),
            participants_by.get(player.id, []),
            now,
            jokers_by_team.get(team.id, []) if team is not None and team.id is not None else None,
        )
    names = {p.id: p.display_name for p in session.exec(select(Player)).all() if p.id is not None}

    team_stats: list[TeamStats] = []
    for team in teams:
        members = [stats_by_player[p.id] for p in players if p.team_id == team.id and p.id in stats_by_player]
        together = (0, 0, 0)
        surrendered_together = (0, 0)
        if len(members) == 2:
            window_start, window_end = team_window(challenge, team)
            pair = (
                participants_by.get(members[0].player_id, []),
                participants_by.get(members[1].player_id, []),
                window_start,
                window_end,
            )
            excluded = set(members[0].over_quota_match_ids) | set(members[1].over_quota_match_ids)
            together = together_record(*pair, exclude_match_ids=excluded)
            surrendered_together = together_surrenders(*pair, exclude_match_ids=excluded)
            for me, mate in ((members[0], members[1]), (members[1], members[0])):
                me.partner = partner_record(
                    me,
                    partner_id=mate.player_id,
                    display_name=mate.display_name,
                    icon_url=mate.icon_url,
                    together=together,
                )
        stats = compute_team_stats(team, members, together=together, together_surrenders=surrendered_together)
        for key, value in joker_summary(challenge, team, jokers_by_team.get(team.id or 0, []), names, now).items():
            setattr(stats, key, value)
        team_stats.append(stats)
    ranked_teams = rank_teams(team_stats)
    ranked_players = sort_players(list(stats_by_player.values()), key=sort)
    return ranked_teams, ranked_players


# ---------------------------------------------------------------------------
# Format « race » : course par étapes
# ---------------------------------------------------------------------------


def _own_parts(player_id: int, games: list[DuoGame]) -> list[MatchParticipant]:
    """Participations du joueur dans les parties du duo qu'il a jouées (un duo avec remplaçant a
    aussi des parties sans lui)."""
    return [part for game in games for part in game.players if part.player_id == player_id]


def _games_of(player_id: int, games: list[DuoGame]) -> list[DuoGame]:
    return [game for game in games if any(part.player_id == player_id for part in game.players)]


def _race_player_stats(
    player: Player,
    challenge: Challenge,
    snapshots: list[RankSnapshot],
    counted: list[DuoGame],
    over: list[DuoGame],
    now: datetime,
    *,
    live_number: int | None = None,
    live_joker: tuple[datetime, int] | None = None,
) -> PlayerStats:
    """Stats d'un joueur en format « race » : ses parties comptées seulement (quota désactivé, ces
    parties étant déjà dans le quota de leur étape) ; rang de départ et progression mesurés sur la
    fenêtre de l'édition (début de la 1re étape → fin de la dernière) ; LP nets = somme de ses
    `counted_lp`. « Aujourd'hui » = l'étape en cours (`live_number`) et son quota (joker compris)."""
    assert player.id is not None
    mine = _own_parts(player.id, counted)
    stats = compute_player_stats(
        player=player,
        snapshots=snapshots,
        participants=mine,
        window_start=challenge.start_at,
        window_end=challenge.end_at,
        games_limit=0,
        tz=get_settings().tz,
        now=now,
        live=state.live_games.get(player.id),
        ddragon_version=ddragon.CURRENT_VERSION,
    )
    lp = sum(counted_lp(p) or 0 for p in mine)
    limit = int(challenge.games_per_day or 0)
    stats.lp_net = lp
    stats.lp_net_all_games = lp
    stats.lp_per_game = round(lp / stats.games, 1) if stats.games else None
    stats.lp_over_quota = 0
    stats.lp_outside_window = 0
    stats.lp_over_quota_approx = False
    mine_over = _games_of(player.id, over)
    stats.games_over_quota = len(mine_over)
    stats.over_quota_match_ids = [game.match_id for game in mine_over]
    stats.games_limit = limit
    stats.games_today = sum(1 for game in counted if live_number is not None and game.stage_number == live_number)
    stats.games_today_over_quota = sum(1 for game in over if live_number is not None and game.stage_number == live_number)
    stats.games_limit_today = limit + (int(live_joker[1]) if live_joker is not None else 0)
    stats.joker_today = live_joker is not None
    for entry in stats.by_day:
        entry["limit"] = limit
    return stats


def _together(counted: list[DuoGame]) -> tuple[tuple[int, int, int], tuple[int, int]]:
    """((parties, victoires, défaites), (défaites, victoires) par abandon) des parties comptées."""
    wins = sum(1 for game in counted if game.win)
    surrenders = (
        sum(1 for game in counted if surrendered_by_us(game.a)),
        sum(1 for game in counted if surrendered_by_them(game.a)),
    )
    return (len(counted), wins, len(counted) - wins), surrenders


def _race_single_player_stats(
    challenge: Challenge,
    player: Player,
    partner: Player | None,
    team: Team | None,
    roster: list[Player],
    snapshots_by: dict[int, list[RankSnapshot]],
    participants_by: dict[int, list[MatchParticipant]],
    team_jokers: list[Joker],
    stages: list[Stage],
    now: datetime,
) -> PlayerStats:
    """Fiche d'un joueur en format « race » (avec son coéquipier). `roster` : membres du duo, anciens
    compris."""
    assert player.id is not None
    tz = get_settings().tz
    counted: list[DuoGame] = []
    over: list[DuoGame] = []
    if team is not None and team.id is not None and len(roster) >= 2:
        counted, over = race_engine.team_stage_games(
            team.id,
            [participants_by.get(p.id or 0, []) for p in roster],
            stages,
            team_jokers,
            int(challenge.games_per_day or 0),
            tz,
        )
    live = race_engine.live_stage(stages, as_utc(now))  # type: ignore[arg-type]
    planned = [s for s in stages if s.starts_at is not None and s.ends_at is not None]
    joker = race_engine.stage_jokers(team_jokers, planned, tz).get(live.number) if live is not None else None
    live_number = live.number if live is not None else None
    stats = _race_player_stats(
        player, challenge, snapshots_by.get(player.id, []), counted, over, now, live_number=live_number, live_joker=joker
    )
    if partner is not None and partner.id is not None:
        together, _surrenders = _together(_games_of(partner.id, _games_of(player.id, counted)))
        stats.partner = partner_record(
            stats,
            partner_id=partner.id,
            display_name=partner.display_name,
            icon_url=ddragon.profile_icon_url(ddragon.CURRENT_VERSION, partner.profile_icon_id),
            together=together,
        )
    return stats


def race_counted_match_ids(session: Session, challenge: Challenge, player: Player) -> set[str]:
    """Parties comptées (format « race ») du duo de ce joueur (anciens membres compris)."""
    if player.team_id is None:
        return set()
    roster = list(session.exec(select(Player).where(col(Player.team_id) == player.team_id).order_by(col(Player.id))).all())
    if len(roster) < 2:
        return set()
    _snapshots, participants_by = load_history(session, [p.id for p in roster if p.id is not None])
    jokers = load_jokers(session, [player.team_id]).get(player.team_id, [])
    counted, _over = race_engine.team_stage_games(
        player.team_id,
        [participants_by.get(p.id or 0, []) for p in roster],
        race_engine.load_stages(session),
        jokers,
        int(challenge.games_per_day or 0),
        get_settings().tz,
    )
    return {game.match_id for game in counted}


def build_race_leaderboard(
    session: Session,
    challenge: Challenge,
    *,
    now: datetime | None = None,
    sort: str = "lp_net",
) -> tuple[list[TeamStats], list[PlayerStats], RaceState]:
    """Classement en format « race » : duos aux points (`rank_teams_race`), joueurs sur leurs parties
    comptées, et l'état de la course (un seul chargement de l'historique)."""
    now = now or utcnow()
    now_utc = as_utc(now)
    assert now_utc is not None
    # Tirage des missions dues d'abord : il valide la transaction (objets rechargés ensuite)
    stages = race_engine.load_stages(session)
    race_engine.ensure_missions_drawn(session, challenge, stages, now_utc)
    everyone = race_engine.race_players(session)  # actifs + anciens membres d'un duo
    players = [p for p in everyone if p.active]
    teams = list(session.exec(select(Team).order_by(col(Team.slot), col(Team.id))).all())
    snapshots_by, participants_by = load_history(session, [p.id for p in everyone if p.id is not None])
    jokers_by_team = load_jokers(session, [team.id for team in teams if team.id is not None])
    race = race_engine.compute_race(
        challenge=challenge,
        stages=stages,
        teams=teams,
        players=everyone,
        participants_by=participants_by,
        jokers_by_team=jokers_by_team,
        tz=get_settings().tz,
        now=now_utc,
    )
    live = next((o for o in race.stages if o.status == race_engine.LIVE), None)

    stats_by_player: dict[int, PlayerStats] = {}
    for player in players:
        assert player.id is not None
        race_team = race.teams.get(player.team_id) if player.team_id is not None else None
        counted = race.counted.get(race_team.team_id, []) if race_team is not None else []
        over = race.over.get(race_team.team_id, []) if race_team is not None else []
        stats_by_player[player.id] = _race_player_stats(
            player,
            challenge,
            snapshots_by.get(player.id, []),
            counted,
            over,
            now,
            live_number=live.number if live is not None else None,
            live_joker=race_team.jokers.get(live.number) if race_team is not None and live is not None else None,
        )
    names = {p.id: p.display_name for p in session.exec(select(Player)).all() if p.id is not None}

    team_stats: list[TeamStats] = []
    for team in teams:
        members = [stats_by_player[p.id] for p in players if p.team_id == team.id and p.id in stats_by_player]
        team_counted = race.counted.get(team.id or 0, [])
        together, surrenders = _together(team_counted)
        if len(members) == 2:
            # Parties de ces deux-là ensemble (avec un remplaçant, le duo en a aussi d'autres)
            pair, _pair_surrenders = _together(_games_of(members[0].player_id, _games_of(members[1].player_id, team_counted)))
            for me, mate in ((members[0], members[1]), (members[1], members[0])):
                me.partner = partner_record(
                    me, partner_id=mate.player_id, display_name=mate.display_name, icon_url=mate.icon_url, together=pair
                )
        stats = compute_team_stats(team, members, together=together, together_surrenders=surrenders)
        for key, value in joker_summary(challenge, team, jokers_by_team.get(team.id or 0, []), names, now).items():
            setattr(stats, key, value)
        standing = race.standing(team.id or 0)
        if standing is not None:
            stats.race_points = standing.points
            stats.race_stages_won = standing.stages_won
            stats.race_lp = standing.lp
            stats.race_per_stage = list(standing.per_stage)
            stats.race_provisional = standing.provisional
        team_stats.append(stats)
    return rank_teams_race(team_stats), sort_players(list(stats_by_player.values()), key=sort), race
