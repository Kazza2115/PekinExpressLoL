"""Moteur de la course par étapes (format « race ») : parties en duo, étapes, quota, joker, points,
classements, génération des étapes, tirage des missions. Les helpers servent aux autres
`tests/test_race_*.py`."""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import Session, select

from app.db.models import (
    Challenge,
    ChallengeStatus,
    Joker,
    Match,
    MatchParticipant,
    Player,
    Queue,
    Stage,
    Team,
)
from app.services import missions, race

PARIS = ZoneInfo("Europe/Paris")
# Étape 1 : jeudi 10 décembre 2026, 18:00 → 00:00 à Paris (UTC+1)
T0 = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
STAGE_HOURS = 6
# Mission jamais réussie par les parties de 30 min des tests (« plus de 35 minutes »)
NEUTRAL_MISSION = "long_win"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def race_challenge(session: Session, *, status: ChallengeStatus = ChallengeStatus.RUNNING, **fields) -> Challenge:
    challenge = Challenge(status=status, format=race.FORMAT_RACE, start_at=T0, **fields)
    session.add(challenge)
    session.commit()
    session.refresh(challenge)
    return challenge


def add_stages(
    session: Session,
    count: int = 3,
    *,
    first: datetime = T0,
    mission: str | None = NEUTRAL_MISSION,
    monument: str | None = None,
    params: str | None = None,
) -> list[Stage]:
    """`count` étapes consécutives (un soir de 6 h par jour), villes par défaut."""
    stages = []
    for number in range(1, count + 1):
        city, landmark, quest = race.default_stage_spec(number)
        stage = Stage(
            number=number,
            city=city,
            landmark=landmark,
            starts_at=first + timedelta(days=number - 1),
            ends_at=first + timedelta(days=number - 1, hours=STAGE_HOURS),
            mission_key=mission,
            monument_key=monument,
            monument_params=params,
        )
        session.add(stage)
        stages.append(stage)
    session.commit()
    for stage in stages:
        session.refresh(stage)
    return stages


def make_team(session: Session, name: str, color: str, slot: int, members: Sequence[str]) -> tuple[Team, list[Player]]:
    team = Team(name=name, color=color, slot=slot)
    session.add(team)
    session.commit()
    session.refresh(team)
    players = []
    for display_name in members:
        player = Player(display_name=display_name, puuid=f"puuid-{display_name}", team_id=team.id, linked_at=T0)
        session.add(player)
        players.append(player)
    session.commit()
    for player in players:
        session.refresh(player)
    return team, players


def game(
    session: Session,
    match_id: str,
    players: Sequence[Player],
    end: datetime,
    *,
    win: bool = True,
    duration: int = 1800,
    sides: Sequence[int | None] | None = None,
    queue: Queue = Queue.SOLO,
    remake: bool = False,
    lp: Sequence[int | None] | None = None,
    champions: Sequence[str] | None = None,
    kda: Sequence[tuple[int, int, int]] | None = None,
    **extra_by_player,
) -> list[MatchParticipant]:
    """Une partie terminée à `end` avec ces joueurs (même côté par défaut). `lp` : variation de LP de
    chacun (défaut +20 / −20) ; `kda` : (kills, deaths, assists) de chacun ; autres colonnes :
    listes par joueur (`vision_score=[70, 10]`)."""
    start = end - timedelta(seconds=duration)
    if session.get(Match, match_id) is None:
        session.add(Match(match_id=match_id, queue_id=420 if queue == Queue.SOLO else 440, game_start=start,
                          game_end=end, game_duration=duration, raw_json="{}"))
    rows = []
    for index, player in enumerate(players):
        k, d, a = kda[index] if kda is not None else (5, 3, 7)
        row = MatchParticipant(
            match_id=match_id,
            player_id=player.id,
            queue=queue,
            game_start=start,
            game_end=end,
            game_duration=duration,
            is_remake=remake,
            champion_name=champions[index] if champions is not None else f"Champ{player.id}",
            team_side=sides[index] if sides is not None else 100,
            win=win,
            kills=k,
            deaths=d,
            assists=a,
            lp_change=lp[index] if lp is not None else (20 if win else -20),
        )
        for column, values in extra_by_player.items():
            setattr(row, column, values[index])
        session.add(row)
        rows.append(row)
    session.commit()
    return rows


def at(stage_number: int, minutes: int) -> datetime:
    """Instant `minutes` après le départ de l'étape `stage_number` (étapes de `add_stages`)."""
    return T0 + timedelta(days=stage_number - 1, minutes=minutes)


def after_all(count: int = 3) -> datetime:
    return T0 + timedelta(days=count, hours=1)


@pytest.fixture
def three_duos(session: Session):
    challenge = race_challenge(session, games_per_day=3)
    stages = add_stages(session, 3)
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    bleu = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    vert = make_team(session, "Duo Vert", "#22c55e", 3, ["Emma", "Félix"])
    return challenge, stages, rouge, bleu, vert


# --------------------------------------------------------------------------- #
# Parties en duo
# --------------------------------------------------------------------------- #


def test_only_duo_games_on_the_same_side_in_solo_queue_count(session: Session, three_duos):
    challenge, _stages, rouge, _bleu, vert = three_duos
    alice, bob = rouge[1]
    emma, felix = vert[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40))  # compte
    game(session, "EUW1_2", [alice], at(1, 80))  # seule
    game(session, "EUW1_3", [alice, bob], at(1, 120), queue=Queue.FLEX)  # Flex
    game(session, "EUW1_4", [alice, bob], at(1, 160), sides=[100, 200])  # l'un contre l'autre
    game(session, "EUW1_5", [alice, bob], at(1, 200), remake=True, duration=200)  # remake
    game(session, "EUW1_6", [alice, bob], at(1, 240), sides=[None, None])  # côté inconnu
    game(session, "EUW1_7", [alice, emma], at(1, 280))  # pas le même duo
    game(session, "EUW1_8", [emma, felix], at(1, 300), sides=[100, 200])
    state = race.load_race(session, challenge, now=after_all())
    assert [g.match_id for g in state.counted[rouge[0].id]] == ["EUW1_1"]
    assert state.counted[vert[0].id] == []
    stage1 = state.stage(1)
    assert stage1.result(rouge[0].id).games == 1
    assert stage1.result(vert[0].id).played is False


def test_game_counts_for_the_stage_where_it_ends(session: Session, three_duos):
    challenge, stages, rouge, _bleu, _vert = three_duos
    alice, bob = rouge[1]
    game(session, "EUW1_1", [alice, bob], T0)  # fin pile au départ : comptée (fenêtre [début, fin))
    game(session, "EUW1_2", [alice, bob], T0 + timedelta(hours=STAGE_HOURS))  # fin pile à l'arrivée : hors étape
    game(session, "EUW1_3", [alice, bob], T0 - timedelta(seconds=1))  # avant
    game(session, "EUW1_4", [alice, bob], at(2, 10), duration=3000)  # commencée avant l'étape 2, finie dedans
    game(session, "EUW1_5", [alice, bob], at(1, -60 * 12))  # entre deux étapes
    state = race.load_race(session, challenge, now=after_all())
    counted = {g.match_id: g.stage_number for g in state.counted[rouge[0].id]}
    assert counted == {"EUW1_1": 1, "EUW1_4": 2}


def test_quota_per_duo_and_per_stage_in_end_order(session: Session, three_duos):
    challenge, _stages, rouge, bleu, _vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    for i in range(5):  # quota 3 : les 2 dernières sont hors quota
        game(session, f"EUW1_{10 + i}", [alice, bob], at(1, 40 * (i + 1)), lp=[10, 10])
    for i in range(3):  # nouvelle étape : nouveau quota
        game(session, f"EUW1_{20 + i}", [alice, bob], at(2, 40 * (i + 1)), lp=[5, 5])
    game(session, "EUW1_30", [chloe, david], at(1, 30), lp=[1, 1])
    state = race.load_race(session, challenge, now=after_all())
    stage1 = state.stage(1).result(rouge[0].id)
    assert (stage1.games, stage1.over_quota, stage1.lp) == (3, 2, 60)
    assert [g.match_id for g in state.over[rouge[0].id]] == ["EUW1_13", "EUW1_14"]
    assert state.stage(2).result(rouge[0].id).games == 3
    assert state.stage(1).result(bleu[0].id).over_quota == 0


def test_joker_adds_games_finished_after_its_activation(session: Session, three_duos):
    challenge, _stages, rouge, bleu, _vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    # Rouge : joker activé pendant l'étape 1, après sa 3e partie → 2 parties en plus (joker de 2)
    session.add(Joker(team_id=rouge[0].id, day="2026-12-10", activated_at=at(1, 130), extra_games=2))
    # Bleu : joker activé le matin de l'étape 2 (jour de l'étape) → vaut pour l'étape 2
    session.add(Joker(team_id=bleu[0].id, day="2026-12-11", activated_at=at(2, -8 * 60), extra_games=1))
    session.commit()
    for i in range(6):
        game(session, f"EUW1_{10 + i}", [alice, bob], at(1, 40 * (i + 1)))
    for i in range(5):
        game(session, f"EUW1_{20 + i}", [chloe, david], at(2, 40 * (i + 1)))
    for i in range(4):
        game(session, f"EUW1_{30 + i}", [chloe, david], at(1, 40 * (i + 1)))
    state = race.load_race(session, challenge, now=after_all())
    rouge1 = state.stage(1).result(rouge[0].id)
    assert (rouge1.games, rouge1.over_quota) == (5, 1)  # 3 + 2 (joker), la 6e hors quota
    assert (state.stage(2).result(bleu[0].id).games, state.stage(2).result(bleu[0].id).over_quota) == (4, 1)
    assert state.stage(1).result(bleu[0].id).games == 3  # pas de joker sur l'étape 1 pour Bleu


def test_joker_only_counts_games_finished_after_activation(session: Session, three_duos):
    challenge, _stages, rouge, _bleu, _vert = three_duos
    alice, bob = rouge[1]
    for i in range(5):
        game(session, f"EUW1_{10 + i}", [alice, bob], at(1, 40 * (i + 1)))
    # Joker « après coup » : activé après les 5 parties, il ne repêche rien
    session.add(Joker(team_id=rouge[0].id, day="2026-12-10", activated_at=at(1, 250), extra_games=3))
    session.commit()
    state = race.load_race(session, challenge, now=after_all())
    assert state.stage(1).result(rouge[0].id).games == 3
    game(session, "EUW1_20", [alice, bob], at(1, 300))
    state = race.load_race(session, challenge, now=after_all())
    assert state.stage(1).result(rouge[0].id).games == 4


def test_joker_activated_after_midnight_belongs_to_the_running_stage(session: Session):
    challenge = race_challenge(session, games_per_day=1)
    first = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)  # 20:00 → 02:00 à Paris
    stages = add_stages(session, 2, first=first)
    team, (a, b) = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    session.add(Joker(team_id=team.id, day="2026-12-11", activated_at=first + timedelta(hours=4, minutes=30), extra_games=1))
    session.commit()
    game(session, "EUW1_1", [a, b], first + timedelta(hours=1))
    game(session, "EUW1_2", [a, b], first + timedelta(hours=5))  # après le joker (00:30 à Paris)
    jokers = race.stage_jokers(session.exec(select(Joker)).all(), stages, PARIS)
    assert list(jokers) == [1]  # pas l'étape 2 qui commence ce jour-là
    state = race.load_race(session, challenge, now=first + timedelta(days=3))
    assert state.stage(1).result(team.id).games == 2


def test_split_stage_quota_without_limit_counts_everything():
    games = [race.DuoGame(f"m{i}", 1, T0 + timedelta(minutes=i), None, None) for i in range(4)]  # type: ignore[arg-type]
    counted, over = race.split_stage_quota(games, 0)
    assert len(counted) == 4 and over == []
    counted, over = race.split_stage_quota(list(reversed(games)), 2)
    assert [g.match_id for g in counted] == ["m0", "m1"] and [g.match_id for g in over] == ["m2", "m3"]


def test_incomplete_duo_never_scores(session: Session, three_duos):
    challenge, _stages, rouge, _bleu, _vert = three_duos
    alice, bob = rouge[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40))
    bob.team_id = None  # retiré du duo : le duo n'est plus complet
    session.add(bob)
    session.commit()
    state = race.load_race(session, challenge, now=after_all())
    assert state.counted[rouge[0].id] == []
    assert state.stage(1).result(rouge[0].id).played is False


def test_deactivated_member_keeps_the_duo_history_and_a_substitute_joins(session: Session, three_duos):
    challenge, _stages, rouge, _bleu, _vert = three_duos
    alice, bob = rouge[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40), lp=[20, 22])
    # Bob part en cours de course : désactivé, il reste membre du duo
    bob.active = False
    session.add(bob)
    sub = Player(display_name="Remplaçant", puuid="puuid-sub", team_id=rouge[0].id)
    session.add(sub)
    session.commit()
    session.refresh(sub)
    game(session, "EUW1_2", [alice], at(2, 30))  # Alice seule : ne compte pas
    game(session, "EUW1_3", [alice, sub], at(2, 60), lp=[15, 17])  # avec le remplaçant : compte
    state = race.load_race(session, challenge, now=after_all())
    assert [g.match_id for g in state.counted[rouge[0].id]] == ["EUW1_1", "EUW1_3"]
    assert state.stage(1).result(rouge[0].id).lp == 42 and state.stage(1).result(rouge[0].id).played
    assert state.stage(2).result(rouge[0].id).lp == 32
    assert [p.display_name for p in state.teams[rouge[0].id].players] == ["Alice", "Remplaçant"]


# --------------------------------------------------------------------------- #
# Points et classements
# --------------------------------------------------------------------------- #


def test_stage_lp_is_the_sum_of_both_counted_lp_with_pending_and_double_lp(session: Session, three_duos):
    challenge, _stages, rouge, bleu, _vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40), lp=[20, 22])
    rows = game(session, "EUW1_2", [alice, bob], at(1, 80), lp=[40, 18])
    rows[0].double_lp = True  # double LP : la moitié (20) retirée
    session.add(rows[0])
    session.commit()
    game(session, "EUW1_3", [alice, bob], at(1, 120), win=False, lp=[-15, -16])
    game(session, "EUW1_4", [chloe, david], at(1, 60), lp=[25, None])  # LP pas encore connus
    state = race.load_race(session, challenge, now=after_all())
    r = state.stage(1).result(rouge[0].id)
    assert (r.lp, r.wins, r.games, r.lp_pending) == (20 + 22 + 20 + 18 - 15 - 16, 2, 3, False)
    b = state.stage(1).result(bleu[0].id)
    assert (b.lp, b.lp_pending) == (25, True)


def test_stage_ranking_points_and_not_played(session: Session, three_duos):
    challenge, _stages, rouge, bleu, vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40), lp=[20, 20])
    game(session, "EUW1_2", [chloe, david], at(1, 50), lp=[30, 30])
    state = race.load_race(session, challenge, now=after_all())
    results = state.stage(1).results
    assert [(r.name, r.position, r.place_points, r.points, r.played) for r in results] == [
        ("Duo Bleu", 1, 10, 10, True),
        ("Duo Rouge", 2, 7, 7, True),
        ("Duo Vert", None, 0, 0, False),
    ]
    # Étape 2 : personne n'a joué
    assert all(not r.played and r.points == 0 for r in state.stage(2).results)


def test_stage_ties_broken_by_wins_then_slot(session: Session, three_duos):
    challenge, _stages, rouge, bleu, vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    emma, felix = vert[1]
    # Même LP (+20) : Rouge 1 victoire, Bleu 2 victoires et 1 défaite, Vert 1 victoire (slot 3)
    game(session, "EUW1_1", [alice, bob], at(1, 40), lp=[10, 10])
    game(session, "EUW1_2", [chloe, david], at(1, 40), lp=[10, 10])
    game(session, "EUW1_3", [chloe, david], at(1, 80), lp=[10, 10])
    game(session, "EUW1_4", [chloe, david], at(1, 120), win=False, lp=[-10, -10])
    game(session, "EUW1_5", [emma, felix], at(1, 40), lp=[10, 10])
    state = race.load_race(session, challenge, now=after_all())
    assert [r.name for r in state.stage(1).results] == ["Duo Bleu", "Duo Rouge", "Duo Vert"]


def test_places_beyond_the_scale_get_nothing_and_custom_scale(session: Session, three_duos):
    challenge, _stages, rouge, bleu, vert = three_duos
    challenge.stage_points = "[5, 2]"
    session.add(challenge)
    session.commit()
    for i, (team, players) in enumerate((rouge, bleu, vert)):
        game(session, f"EUW1_{i}", players, at(1, 40), lp=[10 * (3 - i), 0])
    state = race.load_race(session, challenge, now=after_all())
    assert [(r.position, r.place_points) for r in state.stage(1).results] == [(1, 5), (2, 2), (3, 0)]
    assert state.places == [5, 2]


def test_overall_standings_sum_stages_and_tie_breaks(session: Session, three_duos):
    challenge, _stages, rouge, bleu, vert = three_duos
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    emma, felix = vert[1]
    # Étape 1 : Rouge 1er (10), Bleu 2e (7) ; étape 2 : Bleu 1er (10), Rouge 2e (7) → 17 partout
    game(session, "EUW1_1", [alice, bob], at(1, 40), lp=[30, 30])
    game(session, "EUW1_2", [chloe, david], at(1, 40), lp=[10, 10])
    game(session, "EUW1_3", [chloe, david], at(2, 40), lp=[50, 50])
    game(session, "EUW1_4", [alice, bob], at(2, 40), lp=[1, 1])
    # Étape 3 : Vert seul (10) → 10 points, 1 étape gagnée
    game(session, "EUW1_5", [emma, felix], at(3, 40), lp=[5, 5])
    state = race.load_race(session, challenge, now=after_all())
    standings = [(s.team.name, s.position, s.points, s.stages_won, s.lp, s.per_stage) for s in state.standings]
    # Égalité Rouge / Bleu (17 pts, 1 étape gagnée chacun) : LP d'étape (Bleu 120 > Rouge 62)
    assert standings == [
        ("Duo Bleu", 1, 17, 1, 120, [7, 10, None]),  # None : pas joué
        ("Duo Rouge", 2, 17, 1, 62, [10, 7, None]),
        ("Duo Vert", 3, 10, 1, 10, [None, None, 10]),
    ]
    assert all(s.provisional is False for s in state.standings)


def test_overall_tie_on_everything_falls_back_to_slot(session: Session, three_duos):
    challenge, _stages, rouge, bleu, vert = three_duos
    state = race.load_race(session, challenge, now=after_all())
    assert [s.team.name for s in state.standings] == ["Duo Rouge", "Duo Bleu", "Duo Vert"]
    assert [s.points for s in state.standings] == [0, 0, 0]


def test_unstarted_stages_have_no_results_and_are_null_in_standings(session: Session, three_duos):
    challenge, _stages, rouge, _bleu, _vert = three_duos
    alice, bob = rouge[1]
    game(session, "EUW1_1", [alice, bob], at(1, 40))
    state = race.load_race(session, challenge, now=at(2, 30))  # étape 2 en cours, 3 à venir
    assert [o.status for o in state.stages] == [race.FINAL, race.LIVE, race.UPCOMING]
    assert state.stage(3).results == []
    standing = state.standing(rouge[0].id)
    assert standing.per_stage == [10, None, None] and standing.provisional is True
    assert state.current.number == 2 and state.next.number == 3 and state.focus.number == 2


def test_stage_status_and_provisional_period(session: Session):
    stage = Stage(number=1, city="Paris", starts_at=T0, ends_at=T0 + timedelta(hours=6))
    end = T0 + timedelta(hours=6)
    assert race.stage_status(stage, T0 - timedelta(seconds=1)) == race.UPCOMING
    assert race.stage_status(stage, T0) == race.LIVE
    assert race.stage_status(stage, end - timedelta(seconds=1)) == race.LIVE
    assert race.stage_status(stage, end) == race.PROVISIONAL
    assert race.stage_status(stage, end + timedelta(minutes=29)) == race.PROVISIONAL
    assert race.stage_status(stage, end + timedelta(minutes=30)) == race.FINAL
    assert race.stage_status(Stage(number=2, city="Lyon"), T0) == race.UNPLANNED
    assert race.stage_status(Stage(number=3, city="Lyon", starts_at=T0), T0) == race.UNPLANNED


def test_realistic_three_evening_race(session: Session, three_duos):
    """Trois soirs, trois duos : parties seul, Flex, quota, mission et monument, classements."""
    challenge, stages, rouge, bleu, vert = three_duos
    stages[1].mission_key = "fast_win"
    stages[1].monument_key = "miracle"
    session.add(stages[1])
    session.commit()
    alice, bob = rouge[1]
    chloe, david = bleu[1]
    emma, felix = vert[1]
    # Soir 1 : Rouge 2 V 1 D, Bleu 1 V ; Vert joue seul et en Flex (rien ne compte)
    game(session, "EUW1_101", [alice, bob], at(1, 35), lp=[21, 19])
    game(session, "EUW1_102", [alice, bob], at(1, 75), lp=[20, 20])
    game(session, "EUW1_103", [alice, bob], at(1, 115), win=False, lp=[-18, -18])
    game(session, "EUW1_104", [chloe, david], at(1, 50), lp=[25, 25])
    game(session, "EUW1_105", [emma], at(1, 40), lp=[30])
    game(session, "EUW1_106", [emma, felix], at(1, 90), queue=Queue.FLEX, lp=[None, None])
    # Soir 2 : Vert gagne vite (mission « Express ») ; Bleu réussit le miracle (0 mort, 20 K+A)
    game(session, "EUW1_201", [emma, felix], at(2, 30), duration=20 * 60, lp=[18, 18])
    game(session, "EUW1_202", [chloe, david], at(2, 45), kda=[(8, 0, 12), (2, 4, 6)], lp=[22, 22])
    game(session, "EUW1_203", [alice, bob], at(2, 50), win=False, lp=[-20, -20])
    for i in range(4):  # Rouge dépasse le quota (3)
        game(session, f"EUW1_21{i}", [alice, bob], at(2, 60 + 40 * i), lp=[15, 15])
    # Soir 3 : en cours
    game(session, "EUW1_301", [chloe, david], at(3, 40), lp=[10, 10])
    state = race.load_race(session, challenge, now=at(3, 60))

    s1 = state.stage(1)
    assert [(r.name, r.position, r.lp, r.points) for r in s1.results] == [
        ("Duo Bleu", 1, 50, 10), ("Duo Rouge", 2, 44, 7), ("Duo Vert", None, 0, 0)]
    s2 = state.stage(2)
    by_name = {r.name: r for r in s2.results}
    assert by_name["Duo Vert"].mission_done and by_name["Duo Vert"].mission_points == 3
    assert by_name["Duo Bleu"].monument_points == 10 and s2.conquerors == [bleu[0].id]
    assert by_name["Duo Rouge"].over_quota == 2 and by_name["Duo Rouge"].lp == -40 + 30 + 30
    # Étape 2 : Bleu 44 LP (1er, 10 + 10 monument), Vert 36 (2e, 7 + 3 mission), Rouge 20 (3e, 5)
    assert [(r.name, r.points) for r in s2.results] == [("Duo Bleu", 20), ("Duo Vert", 10), ("Duo Rouge", 5)]
    assert s2.progress[bleu[0].id].label == "20/20 K+A sans mourir"
    assert s2.progress[vert[0].id].label == "0/20 K+A sans mourir"
    s3 = state.stage(3)
    assert s3.status == race.LIVE and s3.result(bleu[0].id).points == 10
    general = [(s.team.name, s.points, s.per_stage) for s in state.standings]
    assert general == [
        ("Duo Bleu", 40, [10, 20, 10]),
        ("Duo Rouge", 12, [7, 5, None]),
        ("Duo Vert", 10, [None, 10, None]),
    ]
    assert state.standings[0].provisional is True


# --------------------------------------------------------------------------- #
# Étapes : génération, fenêtre du challenge, réinitialisation, carte
# --------------------------------------------------------------------------- #


def test_default_stages_and_reset(session: Session):
    challenge = Challenge()
    session.add(challenge)
    session.commit()
    race.reset_race(session, challenge, race.FORMAT_RACE)
    session.commit()
    stages = race.load_stages(session)
    assert [(s.number, s.city, s.landmark, s.monument_key) for s in stages] == [
        (1, "Genève", "Jet d'eau", "jet"),
        (2, "Lyon", "Basilique de Fourvière", "miracle"),
        (3, "Paris", "Tour Eiffel", "piliers"),
        (4, "Bruxelles", "Atomium", "spheres"),
        (5, "Amsterdam", "Rijksmuseum", "chefs"),
    ]
    assert all(s.starts_at is None and s.mission_key is None for s in stages)
    assert challenge.format == "race"
    race.reset_race(session, challenge, race.FORMAT_CLASSIC)
    session.commit()
    assert challenge.format == "classic" and race.load_stages(session) == []
    with pytest.raises(ValueError):
        race.reset_race(session, challenge, "relay")


def test_default_stage_spec_beyond_five_cycles_cities_and_quests():
    assert race.default_stage_spec(6) == ("Londres", "Big Ben", "jet")
    assert race.default_stage_spec(7)[2] == "miracle"
    cities = {race.default_stage_spec(n)[0] for n in range(1, race.MAX_STAGES + 1)}
    assert len(cities) == race.MAX_STAGES and cities <= set(race.CITY_COORDS)


def test_generate_stages_keeps_cities_by_number_and_handles_midnight(session: Session):
    race.create_default_stages(session)
    session.commit()
    stage2 = race.load_stages(session)[1]
    stage2.city, stage2.mission_key = "Annecy", "kp_win"
    session.add(stage2)
    session.commit()
    stages = race.generate_stages(
        session, first_date=date(2026, 12, 10), start=time(18, 0), end=time(0, 0), count=3, tz=PARIS
    )
    session.commit()
    assert [s.number for s in race.load_stages(session)] == [1, 2, 3]  # 4 et 5 supprimées
    assert stages[1].city == "Annecy" and stages[1].mission_key == "kp_win"
    assert stages[0].starts_at == datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
    assert stages[0].ends_at == datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)  # minuit à Paris
    assert stages[2].starts_at == datetime(2026, 12, 12, 17, 0, tzinfo=timezone.utc)
    more = race.generate_stages(session, first_date=date(2026, 12, 10), start=time(20, 30), end=time(23, 0), count=6, tz=PARIS)
    session.commit()
    assert more[5].city == "Londres" and more[5].ends_at - more[5].starts_at == timedelta(hours=2, minutes=30)


def test_stage_window_across_daylight_saving_change():
    starts, ends = race.stage_window(date(2026, 3, 28), time(18, 0), time(4, 0), PARIS)
    assert starts == datetime(2026, 3, 28, 17, 0, tzinfo=timezone.utc)  # 18:00 heure d'hiver
    assert ends == datetime(2026, 3, 29, 2, 0, tzinfo=timezone.utc)  # 04:00 heure d'été


def test_parse_hhmm():
    assert race.parse_hhmm("18:00") == time(18, 0)
    assert race.parse_hhmm("9h") == time(9, 0)
    assert race.parse_hhmm(" 21h30 ") == time(21, 30)
    for bad in ("", "25:00", "abc", "18:61"):
        with pytest.raises(ValueError):
            race.parse_hhmm(bad)


def test_sync_challenge_window_follows_stages_until_finished(session: Session):
    challenge = race_challenge(session, status=ChallengeStatus.DRAWN)
    stages = add_stages(session, 3)
    assert race.sync_challenge_window(challenge, stages) is True
    assert challenge.start_at == T0 and challenge.end_at == T0 + timedelta(days=2, hours=STAGE_HOURS)
    assert race.sync_challenge_window(challenge, stages) is False  # déjà alignée
    assert race.sync_challenge_window(challenge, [Stage(number=1, city="X")]) is False  # rien de planifié
    challenge.status = ChallengeStatus.FINISHED
    stages[2].ends_at = T0 + timedelta(days=9)
    assert race.sync_challenge_window(challenge, stages) is False
    challenge.status, challenge.format = ChallengeStatus.RUNNING, "classic"
    assert race.sync_challenge_window(challenge, stages) is False


def test_renumber_stages_respects_the_unique_number(session: Session):
    stages = add_stages(session, 4)
    session.delete(stages[1])
    session.flush()
    race.renumber_stages(session, [stages[0], stages[2], stages[3]])
    session.commit()
    assert [(s.number, s.city) for s in race.load_stages(session)] == [(1, "Genève"), (2, "Paris"), (3, "Bruxelles")]


def test_city_coords_and_schematic_map():
    assert race.city_coords("geneve") == race.CITY_COORDS["Genève"]
    assert race.city_coords("  PARIS ") == race.CITY_COORDS["Paris"]
    assert race.city_coords("Pékin") is None
    assert len(race.CITY_COORDS) == 20
    stages = [Stage(number=1, city="Paris"), Stage(number=2, city="Pékin"), Stage(number=3, city="Lyon"),
              Stage(number=4, city="Atlantide")]
    points = race.map_points(stages)
    assert points[1] == (*race.CITY_COORDS["Paris"], False)
    lat, lon, approx = points[2]
    assert approx is True
    assert lat == pytest.approx((race.CITY_COORDS["Paris"][0] + race.CITY_COORDS["Lyon"][0]) / 2, abs=1e-3)
    assert points[4][2] is True and points[4][0] > race.CITY_COORDS["Lyon"][0]
    alone = race.map_points([Stage(number=1, city="Mordor"), Stage(number=2, city="Gondor")])
    assert alone[1][:2] != alone[2][:2]


def test_parse_stage_points():
    assert race.parse_stage_points(None) == [10, 7, 5, 3, 2, 1]
    assert race.parse_stage_points("[3, 1]") == [3, 1]
    assert race.parse_stage_points("pas du json") == [10, 7, 5, 3, 2, 1]
    assert race.parse_stage_points('{"a": 1}') == [10, 7, 5, 3, 2, 1]
    assert race.parse_stage_points("[1, true]") == [10, 7, 5, 3, 2, 1]
    assert race.parse_stage_points("[-4, 2]") == [0, 2]
    assert race.place_points([10, 7], 3) == 0 and race.place_points([10, 7], None) == 0


# --------------------------------------------------------------------------- #
# Missions tirées au sort
# --------------------------------------------------------------------------- #


def test_missions_are_drawn_at_start_without_repeat(session: Session):
    challenge = race_challenge(session)
    stages = add_stages(session, 3, mission=None)
    stages[2].mission_key = "kp_win"  # choisie par l'organisateur
    session.add(stages[2])
    session.commit()
    rng = random.Random(7)
    assert race.ensure_missions_drawn(session, challenge, stages, T0 - timedelta(minutes=1), rng) == []
    drawn = race.ensure_missions_drawn(session, challenge, stages, at(2, 1), rng)
    assert [s.number for s in drawn] == [1, 2]
    keys = [s.mission_key for s in stages]
    assert keys[0] != keys[1] and "kp_win" not in keys[:2]
    assert stages[0].mission_drawn and not stages[2].mission_drawn
    assert race.ensure_missions_drawn(session, challenge, stages, at(3, 1), rng) == []  # déjà tirées


def test_missions_not_drawn_before_the_challenge_starts_or_in_classic(session: Session):
    challenge = race_challenge(session, status=ChallengeStatus.DRAWN)
    stages = add_stages(session, 1, mission=None)
    assert race.ensure_missions_drawn(session, challenge, stages, at(1, 5)) == []
    challenge.status, challenge.format = ChallengeStatus.RUNNING, "classic"
    assert race.ensure_missions_drawn(session, challenge, stages, at(1, 5)) == []


def test_drawn_mission_is_hidden_until_the_stage_starts(session: Session):
    challenge = race_challenge(session)
    stages = add_stages(session, 2, mission=None)
    stages[1].mission_key, stages[1].mission_drawn = "kp_win", True  # tirée en avance (cas limite)
    session.add(stages[1])
    session.commit()
    state = race.load_race(session, challenge, now=at(1, 10), rng=random.Random(1))
    assert state.stage(1).mission is not None and state.stage(1).stage.mission_drawn is True
    assert state.stage(2).mission is None  # pas encore révélée
    stages[1].mission_drawn = False  # choisie par l'organisateur : connue d'avance
    session.add(stages[1])
    session.commit()
    assert race.load_race(session, challenge, now=at(1, 10)).stage(2).mission.key == "kp_win"


def test_draw_mission_cycles_through_the_catalogue():
    rng = random.Random(3)
    used: list[str] = []
    for _ in range(len(missions.MISSION_KEYS)):
        used.append(missions.draw_mission(used, rng))
    assert sorted(used) == sorted(missions.MISSION_KEYS)
    nxt = missions.draw_mission(used + ["kp_win"], rng)
    assert nxt != "kp_win"  # catalogue épuisé : les moins tirées d'abord


def test_load_race_never_reads_match_json(session: Session, three_duos, monkeypatch: pytest.MonkeyPatch):
    """Un seul chargement : les colonnes de `MatchParticipant` suffisent (jamais `Match.raw_json`)."""
    challenge, _stages, rouge, _bleu, _vert = three_duos
    game(session, "EUW1_1", rouge[1], at(1, 40))
    statements: list[str] = []
    from sqlalchemy import event

    engine = session.get_bind()

    def capture(conn, cursor, statement, *args):  # noqa: ANN001
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        race.load_race(session, challenge, now=after_all())
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert not any("raw_json" in s for s in statements)
    assert len([s for s in statements if "FROM matchparticipant" in s]) == 1
