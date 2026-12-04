"""Missions du soir et monuments de la course : chaque test, progression affichée, paramètres,
conquête du premier duo (ex aequo à la seconde près), quêtes limitées aux parties comptées."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import Session

from app.db.models import MatchParticipant, Queue
from app.services import missions, monuments, race
from app.services.missions import MissionContext
from tests.test_race_engine import T0, add_stages, after_all, at, game, make_team, race_challenge

NAMES = {1: "Alice", 2: "Bob"}


def part(pid: int, *, win: bool = True, k: int = 5, d: int = 3, a: int = 7, champ: str = "Ahri", duration: int = 1800,
         end=T0, queue: Queue = Queue.SOLO, remake: bool = False, **extra) -> MatchParticipant:
    row = MatchParticipant(
        match_id="m", player_id=pid, queue=queue, game_start=end - timedelta(seconds=duration), game_end=end,
        game_duration=duration, is_remake=remake, champion_name=champ, team_side=100, win=win, kills=k, deaths=d,
        assists=a,
    )
    for key, value in extra.items():
        setattr(row, key, value)
    return row


def duo(a: dict | None = None, b: dict | None = None, *, win: bool = True, duration: int = 1800, minute: int = 0,
        match_id: str = "m") -> race.DuoGame:
    end = T0 + timedelta(minutes=minute)
    pa = part(1, win=win, duration=duration, end=end, **(a or {}))
    pb = part(2, win=win, duration=duration, end=end, **{"champ": "Lux", **(b or {})})
    pa.match_id = pb.match_id = match_id
    return race.DuoGame(match_id, 1, end, pa, pb)


CTX = MissionContext()


def check(key: str, game_: race.DuoGame, ctx: MissionContext = CTX) -> bool:
    return missions.get_mission(key).check(game_, ctx)  # type: ignore[union-attr]


# --------------------------------------------------------------------------- #
# Missions
# --------------------------------------------------------------------------- #


def test_catalogue_has_the_eight_missions_in_french():
    keys = [m["key"] for m in missions.catalogue()]
    assert keys == ["new_champion", "both_kda", "first_blood", "long_win", "fast_win", "vision_win", "damage_win", "kp_win"]
    assert all(m["description"].startswith("Gagnez ") and m["description"].endswith(".") for m in missions.catalogue())
    assert missions.get_mission(None) is None and missions.get_mission("nope") is None


def test_every_mission_needs_a_win():
    loss = duo({"first_blood_kill": True, "vision_score": 90, "damage_share": 50.0, "kill_participation": 90.0, "k": 10,
                "d": 0}, {"kill_participation": 90.0, "k": 10, "d": 0}, win=False, duration=20 * 60)
    assert not any(m.check(loss, CTX) for m in missions.MISSIONS)


def test_new_champion_uses_the_history_since_the_start():
    earlier = [
        part(1, champ="Ahri", end=T0 + timedelta(minutes=10)),  # déjà joué pendant le challenge
        part(2, champ="Zed", end=T0 - timedelta(days=1)),  # avant le début : ne compte pas
        part(2, champ="Lux", end=T0 + timedelta(minutes=5), remake=True),  # remake : ne compte pas
        part(2, champ="Sona", end=T0 + timedelta(minutes=5), queue=Queue.FLEX),  # Flex : ne compte pas
    ]
    later = duo({"champ": "Ahri"}, {"champ": "Lux"}, minute=60)
    ctx = MissionContext.build(earlier + list(later.players), T0)
    assert check("new_champion", later, ctx)  # Lux nouveau pour Bob (le remake ne compte pas)
    both_known = duo({"champ": "Ahri"}, {"champ": "Ahri"}, minute=60)
    ctx = MissionContext.build(earlier + [part(2, champ="Ahri", end=T0 + timedelta(minutes=30))] + list(both_known.players), T0)
    assert not check("new_champion", both_known, ctx)
    # Un champion déjà joué avant le début compte comme nouveau ; Flex / remake aussi
    for champion in ("Zed", "Sona"):
        g = duo({"champ": "Ahri"}, {"champ": champion}, minute=60)
        assert check("new_champion", g, MissionContext.build(earlier + list(g.players), T0))
    # Sans `start_at` : tout l'historique compte
    g = duo({"champ": "Ahri"}, {"champ": "Zed"}, minute=60)
    assert not check("new_champion", g, MissionContext.build(earlier + [part(1, champ="Ahri", end=T0 - timedelta(days=2))]
                                                              + list(g.players), None))


def test_both_kda():
    assert check("both_kda", duo({"k": 4, "d": 1, "a": 0}, {"k": 2, "d": 0, "a": 2}))
    assert not check("both_kda", duo({"k": 4, "d": 1, "a": 0}, {"k": 7, "d": 2, "a": 0}))  # 3,5


def test_first_blood():
    assert check("first_blood", duo({"first_blood_kill": False}, {"first_blood_kill": True}))
    assert not check("first_blood", duo({"first_blood_kill": None}, {"first_blood_kill": False}))


def test_long_and_fast_wins_are_strict():
    assert check("long_win", duo(duration=35 * 60 + 1))
    assert not check("long_win", duo(duration=35 * 60))
    assert check("fast_win", duo(duration=25 * 60 - 1))
    assert not check("fast_win", duo(duration=25 * 60))


def test_vision_damage_and_kill_participation():
    assert check("vision_win", duo({"vision_score": 61}))
    assert not check("vision_win", duo({"vision_score": 60}, {"vision_score": 12}))
    assert check("damage_win", duo({"damage_share": 35.0}))
    assert not check("damage_win", duo({"damage_share": 34.9}, {"damage_share": None}))
    assert check("kp_win", duo({"kill_participation": 65.0}, {"kill_participation": 80.0}))
    assert not check("kp_win", duo({"kill_participation": 64.9}, {"kill_participation": 80.0}))
    assert not check("kp_win", duo({"kill_participation": None}, {"kill_participation": 80.0}))


def test_mission_done_returns_the_first_validating_game():
    games = [duo(duration=40 * 60, win=False, match_id="a"), duo(duration=36 * 60, match_id="b", minute=40),
             duo(duration=50 * 60, match_id="c", minute=90)]
    assert missions.mission_done(missions.get_mission("long_win"), games, CTX).match_id == "b"
    assert missions.mission_done(None, games, CTX) is None


# --------------------------------------------------------------------------- #
# Monuments : évaluateurs et progression
# --------------------------------------------------------------------------- #


def evaluate(key: str, games: list[race.DuoGame], params: dict | None = None) -> monuments.MonumentProgress:
    return monuments.evaluate(key, games, params or {}, NAMES)  # type: ignore[return-value]


def test_jet_streak_per_player_resets_on_loss_or_low_kda():
    good = {"k": 8, "d": 2, "a": 0}  # KDA 4
    low = {"k": 3, "d": 1, "a": 0}  # KDA 3
    p = evaluate("jet", [duo(good, low, minute=0), duo(good, good, minute=40)])
    assert (p.done, p.value, p.label) == (False, 2, "Série 2/3")
    p = evaluate("jet", [duo(good, good, minute=0), duo(good, good, minute=40, win=False), duo(good, good, minute=80)])
    assert p.label == "Série 1/3"  # la défaite a fait retomber le jet
    games = [duo(good, low, minute=0), duo(good, good, minute=40), duo(low, good, minute=80), duo(good, good, minute=120)]
    p = evaluate("jet", games)
    # Alice : 2 puis retombe ; Bob : 0, 1, 2, 3 → conquis à la 4e partie
    assert p.done and p.done_at == games[3].end and p.label == "Série 3/3"
    assert p.detail.startswith("Bob : 3 victoires d'affilée")
    assert evaluate("jet", [duo(low, low)], {"streak": 1, "kda": 3}).done


def test_miracle_deathless_win():
    p = evaluate("miracle", [duo({"k": 6, "d": 0, "a": 8}), duo({"k": 20, "d": 1, "a": 20}, minute=40),
                             duo({"k": 15, "d": 0, "a": 15}, win=False, minute=80)])
    assert (p.done, p.value, p.label) == (False, 14, "14/20 K+A sans mourir")
    p = evaluate("miracle", [duo({"k": 6, "d": 0, "a": 8}), duo(None, {"k": 9, "d": 0, "a": 11}, minute=40)])
    assert p.done and p.label == "20/20 K+A sans mourir" and p.detail == "Bob · Lux 9/0/11"
    assert evaluate("miracle", []).label == "0/20 K+A sans mourir"


def test_piliers_multikill_or_assists():
    p = evaluate("piliers", [duo({"a": 21}), duo({"a": 33, "quadra_kills": 1}, win=False, minute=40)])
    assert (p.done, p.label) == (False, "21/33 assists")
    p = evaluate("piliers", [duo({"a": 10}, {"quadra_kills": 1}, minute=10)])
    assert p.done and p.label == "Quadrakill !" and p.detail.endswith("Quadrakill")
    p = evaluate("piliers", [duo({"largest_multi_kill": 5})])
    assert p.done and p.label == "Pentakill !"
    p = evaluate("piliers", [duo({"largest_multi_kill": 4, "penta_kills": None, "quadra_kills": None})])
    assert p.label == "Quadrakill !"
    p = evaluate("piliers", [duo(None, {"a": 34})])
    assert p.done and p.label == "34/33 assists"


def test_spheres_both_players_and_deaths():
    p = evaluate("spheres", [duo({"k": 3, "d": 1, "a": 4}, {"k": 4, "d": 1, "a": 6})])
    assert (p.done, p.label) == (False, "7/9 · 10/9 · 2 morts")
    p = evaluate("spheres", [duo({"k": 3, "d": 1, "a": 4}, {"k": 4, "d": 1, "a": 6}),
                             duo({"k": 5, "d": 0, "a": 4}, {"k": 2, "d": 1, "a": 10}, minute=40)])
    assert p.done and p.label == "9/9 · 12/9 · 1 mort" and "Alice · Ahri 5/0/4 & Bob · Lux 2/1/10" == p.detail
    assert evaluate("spheres", []).label == "0/9 · 0/9"
    assert evaluate("spheres", [duo({"k": 9, "d": 2, "a": 0}, {"k": 9, "d": 0, "a": 0})], {"deaths": 2}).done


def test_chefs_three_different_champions_for_one_player():
    great = {"k": 10, "d": 1, "a": 6}  # KDA 16
    games = [duo({**great, "champ": "Ahri"}), duo({**great, "champ": "Ahri"}, minute=40),
             duo({**great, "champ": "Zed"}, minute=80), duo({"k": 1, "d": 5, "a": 1, "champ": "Lux"}, minute=120)]
    p = evaluate("chefs", games)
    assert (p.done, p.value, p.label) == (False, 2, "2/3 : Ahri, Zed")
    p = evaluate("chefs", games + [duo({**great, "champ": "Lux"}, minute=160)])
    assert p.done and p.detail == "Alice : Ahri, Zed, Lux"
    assert evaluate("chefs", []).label == "0/3"


def test_monument_params_rules_and_validation():
    assert [m["key"] for m in monuments.catalogue()] == ["jet", "miracle", "piliers", "spheres", "chefs"]
    assert monuments.effective_params("jet", None) == {"streak": 3, "kda": 4}
    assert monuments.effective_params("jet", '{"streak": 5, "kda": "x", "other": 1}') == {"streak": 5, "kda": 4}
    assert monuments.effective_params("jet", '{"streak": 500}') == {"streak": 3, "kda": 4}  # hors bornes
    assert monuments.effective_params("jet", "pas du json") == {"streak": 3, "kda": 4}
    assert monuments.effective_params(None, None) == {}
    jet = monuments.get_monument("jet")
    assert jet.rule().startswith("L'un de vous enchaîne 3 victoires d'affilée avec un KDA ≥ 4")
    assert jet.rule({"streak": 1, "kda": 2.5}).startswith("L'un de vous enchaîne 1 victoire d'affilée avec un KDA ≥ 2,5")
    spheres = monuments.get_monument("spheres")
    assert "et 1 mort maximum" in spheres.rule() and "et 2 morts maximum" in spheres.rule({"deaths": 2})
    assert monuments.validate_params("jet", {"streak": 4}) == {"streak": 4}
    assert monuments.validate_params("jet", {}) is None and monuments.validate_params("jet", None) is None
    for key, params, message in (
        ("jet", {"x": 1}, "Paramètre inconnu"),
        ("jet", {"streak": "3"}, "doit être un nombre"),
        ("jet", {"streak": True}, "doit être un nombre"),
        ("jet", {"streak": 0}, "entre 1 et 20"),
        (None, {"streak": 2}, "Choisis d'abord un monument"),
    ):
        with pytest.raises(ValueError, match=message):
            monuments.validate_params(key, params)


# --------------------------------------------------------------------------- #
# Conquête (parties comptées de l'étape, premier duo, ex aequo)
# --------------------------------------------------------------------------- #


@pytest.fixture
def miracle_race(session: Session):
    challenge = race_challenge(session, games_per_day=2)
    stages = add_stages(session, 2, monument="miracle", mission="long_win")
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    bleu = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    vert = make_team(session, "Duo Vert", "#22c55e", 3, ["Emma", "Félix"])
    return challenge, stages, rouge, bleu, vert


MIRACLE = [(10, 0, 10), (1, 5, 1)]


def test_first_duo_conquers_the_monument_others_miss_it(session: Session, miracle_race):
    challenge, _stages, rouge, bleu, vert = miracle_race
    game(session, "EUW1_1", bleu[1], at(1, 50), kda=MIRACLE)
    game(session, "EUW1_2", rouge[1], at(1, 40), kda=MIRACLE)  # terminée avant : Rouge le conquiert
    game(session, "EUW1_3", vert[1], at(1, 30), kda=[(5, 0, 9), (1, 1, 1)])
    outcome = race.load_race(session, challenge, now=after_all(2)).stage(1)
    assert outcome.conquerors == [rouge[0].id]
    by_name = {r.name: r for r in outcome.results}
    assert by_name["Duo Rouge"].monument_points == 10 and by_name["Duo Bleu"].monument_points == 0
    assert outcome.progress[bleu[0].id].done is True  # quête réussie… mais trop tard
    assert outcome.progress[vert[0].id].label == "14/20 K+A sans mourir"


def test_simultaneous_conquest_is_shared(session: Session, miracle_race):
    challenge, _stages, rouge, bleu, _vert = miracle_race
    game(session, "EUW1_1", rouge[1], at(1, 40) + timedelta(microseconds=100), kda=MIRACLE)
    game(session, "EUW1_2", bleu[1], at(1, 40) + timedelta(microseconds=900_000), kda=MIRACLE)  # même seconde
    outcome = race.load_race(session, challenge, now=after_all(2)).stage(1)
    assert sorted(outcome.conquerors) == sorted([rouge[0].id, bleu[0].id])
    assert all(r.monument_points == 10 for r in outcome.results if r.team_id in outcome.conquerors)


def test_monument_only_from_counted_games_and_per_stage(session: Session, miracle_race):
    challenge, _stages, rouge, _bleu, _vert = miracle_race
    game(session, "EUW1_1", rouge[1], at(1, 40))
    game(session, "EUW1_2", rouge[1], at(1, 80))
    game(session, "EUW1_3", rouge[1], at(1, 120), kda=MIRACLE)  # hors quota (2 par étape)
    game(session, "EUW1_4", [rouge[1][0]], at(1, 140), kda=[(30, 0, 30)])  # seule
    game(session, "EUW1_5", rouge[1], at(1, 160), kda=MIRACLE, queue=Queue.FLEX)
    state = race.load_race(session, challenge, now=after_all(2))
    assert state.stage(1).conquerors == []
    assert state.stage(1).result(rouge[0].id).monument_points == 0
    game(session, "EUW1_6", rouge[1], at(2, 40), kda=MIRACLE)  # étape 2 : son propre monument
    state = race.load_race(session, challenge, now=after_all(2))
    assert state.stage(2).conquerors == [rouge[0].id] and state.stage(1).conquerors == []


def test_monument_views_conquered_missed_and_unconquered(session: Session, miracle_race):
    challenge, _stages, rouge, bleu, _vert = miracle_race
    game(session, "EUW1_1", rouge[1], at(1, 40), kda=MIRACLE)
    state = race.load_race(session, challenge, now=after_all(2))
    view = race.monument_view(state.stage(1), state)
    assert view["title"] == "Le Miracle de Fourvière" and view["points"] == 10
    assert view["conquered"] == [{"team_id": rouge[0].id, "name": "Duo Rouge", "color": "#ef4444",
                                  "at": at(1, 40).isoformat(), "detail": "Alice · Champ1 10/0/10"}]
    assert view["progress"][str(rouge[0].id)]["conquered"] is True
    assert view["progress"][str(bleu[0].id)] == {"done": False, "label": "0/20 K+A sans mourir", "value": 0,
                                                 "target": 20, "conquered": False, "missed": True}
    unconquered = race.monument_view(state.stage(2), state)
    assert unconquered["conquered"] == [] and all(not p["missed"] for p in unconquered["progress"].values())


def test_custom_monument_params_apply(session: Session):
    challenge = race_challenge(session)
    add_stages(session, 1, monument="miracle", params='{"ka": 5}')
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    game(session, "EUW1_1", rouge[1], at(1, 40), kda=[(2, 0, 3), (0, 3, 0)])
    outcome = race.load_race(session, challenge, now=after_all(1)).stage(1)
    assert outcome.conquerors == [rouge[0].id]
    assert outcome.progress[rouge[0].id].label == "5/5 K+A sans mourir"
    assert "au moins 5 kills + assists" in race.monument_view(outcome, race.load_race(session, challenge, now=after_all(1)))["rule"]
