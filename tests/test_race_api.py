"""API de la course (`/api/race`, `/api/admin/race`) et intégration au classement, aux fiches, au
palmarès, à la réinitialisation et à l'amorçage d'une base neuve."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.leaderboard import build_leaderboard, compute_single_player_stats, counts_for_challenge
from app.db.models import Challenge, ChallengeStatus, Joker, MatchParticipant, Player, Stage, Team, utcnow
from app.db.session import as_utc
from app.events import bus
from app.services import race
from app.services.bootstrap import apply_default_schedule, database_is_new, ensure_challenge
from tests.test_race_engine import add_stages, game, make_team

ADMIN_ROUTES = (
    ("get", "/api/admin/race", None),
    ("patch", "/api/admin/race", {"mission_points": 4}),
    ("post", "/api/admin/race/stages/generate", {"first_date": "2026-12-10"}),
    ("post", "/api/admin/race/stages", {}),
    ("patch", "/api/admin/race/stages/1", {"city": "Lyon"}),
    ("delete", "/api/admin/race/stages/1", None),
)


def _call(client: TestClient, method: str, path: str, body: Any = None, headers: dict | None = None):
    kwargs: dict[str, Any] = {"headers": headers or {}}
    if body is not None:
        kwargs["json"] = body
    return getattr(client, method)(path, **kwargs)


def _ok(response, code: int = 200) -> dict:
    assert response.status_code == code, response.text
    return response.json()


def _challenge(session: Session) -> Challenge:
    session.expire_all()
    return session.exec(select(Challenge)).first()  # type: ignore[return-value]


@pytest.fixture
def live_race(client: TestClient, session: Session):
    """Course en cours : étape 1 finie (hier), étape 2 en cours (depuis 1 h), étape 3 demain."""
    now = utcnow().replace(microsecond=0)
    first = now - timedelta(days=1, hours=1)
    challenge = _challenge(session)
    challenge.format = race.FORMAT_RACE
    challenge.status = ChallengeStatus.RUNNING
    challenge.games_per_day = 3
    stages = add_stages(session, 3, first=first, monument="miracle")
    race.sync_challenge_window(challenge, stages)
    session.add(challenge)
    session.commit()
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    bleu = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    vert = make_team(session, "Duo Vert", "#22c55e", 3, ["Emma", "Félix"])
    # Étape 1 : Bleu (+60) devant Rouge (+40) ; Bleu conquiert le miracle ; Alice joue seule
    game(session, "EUW1_101", rouge[1], first + timedelta(minutes=40), lp=[20, 20])
    game(session, "EUW1_102", bleu[1], first + timedelta(minutes=50), lp=[30, 30], kda=[(10, 0, 10), (2, 2, 2)])
    game(session, "EUW1_103", [rouge[1][0]], first + timedelta(minutes=90), lp=[25])
    # Étape 2 (en cours) : Rouge 2 parties dont une à LP inconnus, Vert 1 défaite
    game(session, "EUW1_201", rouge[1], now - timedelta(minutes=40), lp=[18, 18])
    game(session, "EUW1_202", rouge[1], now - timedelta(minutes=5), lp=[15, None])
    game(session, "EUW1_203", vert[1], now - timedelta(minutes=20), win=False, lp=[-17, -17])
    return {"now": now, "first": first, "stages": stages, "rouge": rouge, "bleu": bleu, "vert": vert}


# --------------------------------------------------------------------------- #
# Authentification et réglages
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_require_the_password(client: TestClient, method: str, path: str, body: Any):
    assert _call(client, method, path, body).status_code == 401
    assert _call(client, method, path, body, {"X-Admin-Password": "faux"}).status_code == 401


def test_public_race_in_classic_format(client: TestClient):
    data = _ok(client.get("/api/race"))
    assert data["format"] == "classic" and data["stages"] == [] and data["current_stage"] is None
    assert data["points"] == {"places": [10, 7, 5, 3, 2, 1], "mission": 3, "monument": 10}
    assert client.get("/api/race/teams/1").status_code == 404
    assert client.get("/api/race/teams/0").status_code == 422


def test_switch_to_race_creates_default_stages_and_config(client: TestClient, admin_headers: dict):
    config = _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    assert config["format"] == "race" and config["challenge"]["format"] == "race"
    assert [s["city"] for s in config["stages"]] == ["Genève", "Lyon", "Paris", "Bruxelles", "Amsterdam"]
    assert config["stages"][0]["monument_params"] == {"streak": 3, "kda": 4}
    assert config["stages"][0]["status"] == "unplanned" and config["stages"][0]["known_city"] is True
    assert len(config["missions"]) == 8 and len(config["monuments"]) == 5 and "Genève" in config["cities"]
    again = _ok(client.get("/api/admin/race", headers=admin_headers))
    assert again["stage_points"] == [10, 7, 5, 3, 2, 1] and again["duo_rank_check"] is True
    assert any(e["type"] == "race_updated" for e in bus.recent(limit=20))
    state = _ok(client.get("/api/state"))["challenge"]
    assert {k: state[k] for k in ("format", "stage_points", "mission_points", "monument_points", "duo_rank_check")} == {
        "format": "race", "stage_points": [10, 7, 5, 3, 2, 1], "mission_points": 3, "monument_points": 10,
        "duo_rank_check": True}


def test_patch_race_config_and_validation(client: TestClient, admin_headers: dict):
    body = {"stage_points": [12, 8, 4], "mission_points": 5, "monument_points": 15, "duo_rank_check": False,
            "games_per_day": 6}
    config = _ok(client.patch("/api/admin/race", json=body, headers=admin_headers))
    assert (config["stage_points"], config["mission_points"], config["monument_points"]) == ([12, 8, 4], 5, 15)
    assert config["duo_rank_check"] is False and config["games_per_day"] == 6 and config["format"] == "classic"
    for bad in ({"stage_points": []}, {"stage_points": [-1]}, {"format": "relais"}, {"mission_points": -2},
                {"games_per_day": 0}, {"stage_points": list(range(21))}):
        assert client.patch("/api/admin/race", json=bad, headers=admin_headers).status_code == 422, bad


def test_generate_stages_syncs_the_challenge_window(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    config = _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10", "count": 3},
                             headers=admin_headers))
    assert [(s["number"], s["city"], s["starts_at"], s["ends_at"]) for s in config["stages"]] == [
        (1, "Genève", "2026-12-10T17:00:00+00:00", "2026-12-10T23:00:00+00:00"),
        (2, "Lyon", "2026-12-11T17:00:00+00:00", "2026-12-11T23:00:00+00:00"),
        (3, "Paris", "2026-12-12T17:00:00+00:00", "2026-12-12T23:00:00+00:00"),
    ]
    challenge = _challenge(session)
    assert as_utc(challenge.start_at) == datetime(2026, 12, 10, 17, tzinfo=timezone.utc)
    assert as_utc(challenge.end_at) == datetime(2026, 12, 12, 23, tzinfo=timezone.utc)
    custom = _ok(client.post("/api/admin/race/stages/generate",
                             json={"first_date": "11/12/2026", "start": "20h", "end": "23:30", "count": 2}, headers=admin_headers))
    assert custom["stages"][0]["starts_at"] == "2026-12-11T19:00:00+00:00"
    assert custom["stages"][1]["ends_at"] == "2026-12-12T22:30:00+00:00"
    for bad, code in (({"first_date": "demain"}, 400), ({"first_date": "2026-12-10", "start": "25:00"}, 400),
                      ({"first_date": "2026-12-10", "count": 0}, 422), ({"first_date": "2026-12-10", "count": 21}, 422)):
        assert client.post("/api/admin/race/stages/generate", json=bad, headers=admin_headers).status_code == code, bad


def test_add_patch_and_delete_stages(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10", "count": 2}, headers=admin_headers))
    added = _ok(client.post("/api/admin/race/stages", json={}, headers=admin_headers), 201)
    third = added["stages"][2]
    assert (third["number"], third["city"], third["monument_key"]) == (3, "Paris", "piliers")
    assert third["starts_at"] == "2026-12-12T17:00:00+00:00"  # le lendemain de la dernière étape
    unknown = _ok(client.post("/api/admin/race/stages", json={"city": "Pékin", "landmark": "Cité interdite",
                                                               "starts_at": None, "ends_at": None}, headers=admin_headers), 201)
    assert unknown["stages"][3]["known_city"] is False and unknown["stages"][3]["starts_at"] is None

    patch = {"city": "Annecy", "landmark": "Lac", "mission_key": "kp_win", "monument_key": "chefs",
             "monument_params": {"count": 2}}
    stage = _ok(client.patch("/api/admin/race/stages/2", json=patch, headers=admin_headers))["stages"][1]
    assert (stage["city"], stage["mission_key"], stage["mission_drawn"], stage["monument_key"]) == ("Annecy", "kp_win", False, "chefs")
    assert stage["monument_params"] == {"count": 2, "kda": 8} and stage["monument_params_custom"] == {"count": 2}
    # Changer de quête oublie les paramètres de l'ancienne
    stage = _ok(client.patch("/api/admin/race/stages/2", json={"monument_key": "jet"}, headers=admin_headers))["stages"][1]
    assert stage["monument_params"] == {"streak": 3, "kda": 4} and stage["monument_params_custom"] is None
    stage = _ok(client.patch("/api/admin/race/stages/2", json={"mission_key": None}, headers=admin_headers))["stages"][1]
    assert stage["mission_key"] is None  # tirage au sort au départ
    moved = _ok(client.patch("/api/admin/race/stages/3", json={"starts_at": "2026-12-14T18:00", "ends_at": "15/12/2026 00:00"},
                             headers=admin_headers))["stages"][2]
    assert (moved["starts_at"], moved["ends_at"]) == ("2026-12-14T17:00:00+00:00", "2026-12-14T23:00:00+00:00")
    assert as_utc(_challenge(session).end_at) == datetime(2026, 12, 14, 23, tzinfo=timezone.utc)

    errors = (
        (2, {"city": "  "}, "La ville ne peut pas être vide."),
        (2, {"starts_at": "2026-12-11T23:30", "ends_at": "2026-12-11T20:00"}, "La fin de l'étape doit être après son début."),
        (2, {"starts_at": "2026-12-10T20:00", "ends_at": "2026-12-11T01:00"}, "Cette étape chevauche l'étape 1 (Genève)."),
        (2, {"ends_at": None}, "Renseigne le début et la fin de l'étape (ou aucun des deux)."),
        (2, {"mission_key": "nope"}, "Mission inconnue : nope."),
        (2, {"monument_key": "nope"}, "Monument inconnu : nope."),
        (2, {"monument_params": {"streak": 99}}, "« streak » doit être entre 1 et 20."),
        (2, {"starts_at": "pas une date"}, "Date invalide pour « starts_at » : pas une date"),
    )
    for number, body, detail in errors:
        response = client.patch(f"/api/admin/race/stages/{number}", json=body, headers=admin_headers)
        assert response.status_code == 400 and response.json()["detail"] == detail, (body, response.text)
    assert client.patch("/api/admin/race/stages/9", json={"city": "X"}, headers=admin_headers).status_code == 404
    assert client.patch("/api/admin/race/stages/21", json={"city": "X"}, headers=admin_headers).status_code == 422

    after = _ok(client.delete("/api/admin/race/stages/1", headers=admin_headers))
    assert [(s["number"], s["city"]) for s in after["stages"]] == [(1, "Annecy"), (2, "Paris"), (3, "Pékin")]
    assert as_utc(_challenge(session).start_at) == datetime(2026, 12, 11, 17, tzinfo=timezone.utc)
    assert client.delete("/api/admin/race/stages/7", headers=admin_headers).status_code == 404
    for _ in range(2):
        _ok(client.delete("/api/admin/race/stages/1", headers=admin_headers))
    response = client.delete("/api/admin/race/stages/1", headers=admin_headers)
    assert response.status_code == 400 and response.json()["detail"] == "Il faut au moins une étape."


def test_cannot_add_more_than_the_maximum(client: TestClient, admin_headers: dict):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10", "count": race.MAX_STAGES},
                    headers=admin_headers))
    response = client.post("/api/admin/race/stages", headers=admin_headers)
    assert response.status_code == 400 and "20 étapes au plus" in response.json()["detail"]


def test_window_not_resynced_once_finished(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10", "count": 2}, headers=admin_headers))
    challenge = _challenge(session)
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    # Course terminée : les étapes sont figées (le palmarès ne bouge plus) et la fenêtre ne change pas
    refused = client.patch("/api/admin/race/stages/2", json={"starts_at": "2026-12-20T18:00", "ends_at": "2026-12-20T23:00"},
                           headers=admin_headers)
    assert refused.status_code == 400 and "Course terminée" in refused.json()["detail"]
    assert client.post("/api/admin/race/stages", json={}, headers=admin_headers).status_code == 400
    assert client.delete("/api/admin/race/stages/2", headers=admin_headers).status_code == 400
    assert client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10", "count": 2},
                       headers=admin_headers).status_code == 400
    assert as_utc(_challenge(session).end_at) == datetime(2026, 12, 11, 23, tzinfo=timezone.utc)


def test_format_locked_once_started(client: TestClient, admin_headers: dict, session: Session):
    challenge = _challenge(session)
    challenge.status = ChallengeStatus.RUNNING
    session.add(challenge)
    session.commit()
    refused = client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers)
    assert refused.status_code == 400 and "avant le départ" in refused.json()["detail"]
    # Re-choisir le format actuel n'est pas un changement : accepté
    _ok(client.patch("/api/admin/race", json={"format": "classic"}, headers=admin_headers))


# --------------------------------------------------------------------------- #
# Vue publique
# --------------------------------------------------------------------------- #


def test_public_race_view(client: TestClient, live_race: dict):
    data = _ok(client.get("/api/race"))
    assert data["format"] == "race" and data["status"] == "running"
    assert (data["current_stage"], data["next_stage"]) == (2, 3)
    assert data["games_per_stage"] == 3
    s1, s2, s3 = data["stages"]
    assert [s["status"] for s in data["stages"]] == ["final", "live", "upcoming"]
    assert (s1["city"], s1["lat"], s1["lon"], s1["approx"]) == ("Genève", 46.2044, 6.1432, False)
    assert s1["mission"] == {"key": "long_win", "title": "Marathon", "description": "Gagnez une partie de plus de 35 minutes.",
                             "points": 3, "drawn": False}
    assert [(r["name"], r["position"], r["lp"], r["points"], r["played"]) for r in s1["results"]] == [
        ("Duo Bleu", 1, 60, 20, True), ("Duo Rouge", 2, 40, 7, True), ("Duo Vert", None, 0, 0, False)]
    bleu_id = live_race["bleu"][0].id
    assert s1["monument"]["conquered"][0]["team_id"] == bleu_id and s1["monument"]["conquered"][0]["detail"].startswith("Chloé")
    rouge = next(r for r in s2["results"] if r["name"] == "Duo Rouge")
    assert (rouge["position"], rouge["lp"], rouge["lp_pending"], rouge["games"]) == (1, 51, True, 2)
    assert s3["results"] == [] and s3["monument"]["progress"] == {}
    standings = data["standings"]
    assert [(s["name"], s["points"], s["per_stage"], s["provisional"]) for s in standings] == [
        ("Duo Bleu", 20, [20, None, None], True), ("Duo Rouge", 17, [7, 10, None], True), ("Duo Vert", 7, [None, 7, None], True)]
    assert [p["display_name"] for p in standings[0]["players"]] == ["Chloé", "David"]
    assert set(standings[0]["players"][0]) == {"player_id", "display_name", "icon_url"}


def test_team_view_for_the_companion_app(client: TestClient, live_race: dict, session: Session):
    rouge_id = live_race["rouge"][0].id
    data = _ok(client.get(f"/api/race/teams/{rouge_id}"))
    assert data["team"]["name"] == "Duo Rouge" and [p["display_name"] for p in data["team"]["players"]] == ["Alice", "Bob"]
    assert data["stage"]["number"] == 2 and data["stage"]["status"] == "live"
    assert (data["position"], data["points"], data["remaining_games"]) == (1, 10, 1)
    assert data["mission"]["key"] == "long_win" and data["mission"]["done"] is False
    assert data["monument"]["progress"]["label"] == "0/20 K+A sans mourir"  # 5/3/7 : toujours mort
    assert data["monument"]["conquered_by_other"] is False and data["standing"]["position"] == 2
    # Joker activé pendant l'étape : 2 parties de plus
    session.add(Joker(team_id=rouge_id, day=live_race["now"].astimezone(race.get_settings().tz).strftime("%Y-%m-%d"),
                      activated_at=live_race["now"] - timedelta(minutes=1), extra_games=2))
    session.commit()
    assert _ok(client.get(f"/api/race/teams/{rouge_id}"))["remaining_games"] == 3
    assert client.get("/api/race/teams/999").status_code == 404


def test_team_view_after_the_last_stage_and_monument_missed(client: TestClient, live_race: dict, session: Session):
    """Monument de l'étape en cours conquis par un autre duo : « raté » pour les autres."""
    vert = live_race["vert"]
    game(session, "EUW1_204", vert[1], live_race["now"] - timedelta(minutes=2), kda=[(12, 0, 9), (1, 1, 1)])
    rouge = _ok(client.get(f"/api/race/teams/{live_race['rouge'][0].id}"))
    assert rouge["monument"]["conquered_by_other"] is True and rouge["monument"]["conquered_by_me"] is False
    green = _ok(client.get(f"/api/race/teams/{vert[0].id}"))
    assert green["monument"]["conquered_by_me"] is True and green["monument"]["progress"]["done"] is True
    # Toutes les étapes finies : la dernière commencée, plus de partie à jouer
    for stage in session.exec(select(Stage)).all():
        stage.starts_at = as_utc(stage.starts_at) - timedelta(days=5)
        stage.ends_at = as_utc(stage.ends_at) - timedelta(days=5)
        session.add(stage)
    session.commit()
    done = _ok(client.get(f"/api/race/teams/{vert[0].id}"))
    assert done["stage"]["number"] == 3 and done["stage"]["status"] == "final" and done["remaining_games"] == 0


# --------------------------------------------------------------------------- #
# Intégration : classement, fiche joueur, palmarès
# --------------------------------------------------------------------------- #


def test_leaderboard_ranks_duos_by_points_on_counted_games(client: TestClient, live_race: dict):
    data = _ok(client.get("/api/leaderboard"))
    teams = data["teams"]
    assert [(t["name"], t["position"], t["race_points"], t["race_stages_won"], t["race_lp"]) for t in teams] == [
        ("Duo Bleu", 1, 20, 1, 60), ("Duo Rouge", 2, 17, 1, 91), ("Duo Vert", 3, 7, 0, -34)]
    rouge = teams[1]
    assert rouge["race_per_stage"] == [7, 10, None] and rouge["race_provisional"] is True
    assert (rouge["games"], rouge["wins"], rouge["together_games"], rouge["lp_net"]) == (3, 3, 3, 91)
    players = {p["display_name"]: p for p in data["players"]}
    # Alice : sa partie seule (+25) ne compte pas ; LP = 20 + 18 + 15
    assert (players["Alice"]["lp_net"], players["Alice"]["games"]) == (53, 3)
    assert (players["Bob"]["lp_net"], players["Bob"]["games"]) == (38, 3)  # LP inconnus : 0
    assert players["Alice"]["games_today"] == 2 and players["Alice"]["games_limit"] == 3
    assert players["Alice"]["partner"]["together_games"] == 3
    assert players["Emma"]["lp_net"] == -17


def test_leaderboard_counts_over_quota_duo_games(client: TestClient, live_race: dict, session: Session):
    rouge = live_race["rouge"]
    for i in range(2):  # 3e partie comptée puis une hors quota (quota 3 par étape)
        game(session, f"EUW1_29{i}", rouge[1], live_race["now"] - timedelta(minutes=4 - i), lp=[10, 10])
    teams, players = build_leaderboard(session, _challenge(session))
    alice = next(p for p in players if p.display_name == "Alice")
    assert alice.games_over_quota == 1 and alice.over_quota_match_ids == ["EUW1_291"]
    assert alice.games_today == 3 and alice.games_today_over_quota == 1 and alice.lp_net == 63
    assert next(t for t in teams if t.name == "Duo Rouge").games_over_quota == 2  # une par joueur


def test_player_profile_uses_counted_games(client: TestClient, live_race: dict, session: Session):
    alice = live_race["rouge"][1][0]
    data = _ok(client.get(f"/api/players/{alice.id}"))
    assert data["stats"]["lp_net"] == 53 and data["stats"]["games"] == 3
    assert data["stats"]["partner"]["display_name"] == "Bob" and data["stats"]["partner"]["together_games"] == 3
    team = session.get(Team, alice.team_id)
    stats = compute_single_player_stats(session, _challenge(session), alice, team)
    assert stats.lp_net == 53 and stats.games_today == 2 and stats.games_limit_today == 3
    lonely = Player(display_name="Seul", puuid="puuid-seul")
    session.add(lonely)
    session.commit()
    assert compute_single_player_stats(session, _challenge(session), lonely, None).games == 0


def test_counts_for_challenge_in_race_format(client: TestClient, live_race: dict, session: Session):
    challenge = _challenge(session)
    alice = live_race["rouge"][1][0]
    rows = {r.match_id: r for r in session.exec(select(MatchParticipant).where(MatchParticipant.player_id == alice.id)).all()}
    assert counts_for_challenge(session, challenge, alice, rows["EUW1_101"]) is True
    assert counts_for_challenge(session, challenge, alice, rows["EUW1_103"]) is False  # seule
    # Bob désactivé en cours de course (il reste membre du duo) : leurs parties ensemble comptent toujours
    bob = live_race["rouge"][1][1]
    bob.active = False
    session.add(bob)
    session.commit()
    bob_rows = {r.match_id: r for r in session.exec(select(MatchParticipant).where(MatchParticipant.player_id == bob.id)).all()}
    assert counts_for_challenge(session, challenge, alice, rows["EUW1_101"]) is True
    assert counts_for_challenge(session, challenge, bob, bob_rows["EUW1_101"]) is True
    # Sans duo : rien ne compte
    lonely = Player(display_name="Seul", puuid="puuid-seul-2", active=True)
    session.add(lonely)
    session.commit()
    assert counts_for_challenge(session, challenge, lonely, rows["EUW1_101"]) is False


def test_palmares_in_race_format(client: TestClient, live_race: dict):
    data = _ok(client.get("/api/palmares"))["current"]
    assert data["format"] == "race"
    assert [(t["name"], t["points"], t["stages_won"]) for t in data["podium"]] == [
        ("Duo Bleu", 20, 1), ("Duo Rouge", 17, 1), ("Duo Vert", 7, 0)]
    assert [(s["number"], s["city"], s["status"], (s["winner"] or {}).get("name")) for s in data["stages"]] == [
        (1, "Genève", "final", "Duo Bleu"), (2, "Lyon", "live", "Duo Rouge"), (3, "Paris", "upcoming", None)]
    assert [(m["city"], m["status"], [c["name"] for c in m["conquered"]]) for m in data["monuments"]] == [
        ("Genève", "conquered", ["Duo Bleu"]), ("Lyon", "unconquered", []), ("Paris", "upcoming", [])]
    alice = next(p for p in data["players"] if p["display_name"] == "Alice")
    assert {w["match_id"] for w in alice["best_wins"]} <= {"EUW1_101", "EUW1_201", "EUW1_202"}  # jamais sa partie seule
    assert "EUW1_103" not in {w["match_id"] for w in alice["best_wins"]}


def test_classic_palmares_has_no_race_keys(client: TestClient, admin_headers: dict):
    _ok(client.post("/api/demo/fill"))
    _ok(client.post("/api/admin/draw", headers=admin_headers))
    _ok(client.post("/api/admin/challenge/start", headers=admin_headers))
    data = _ok(client.get("/api/palmares"))["current"]
    assert "format" not in data and "stages" not in data and "points" not in data["teams"][0]


# --------------------------------------------------------------------------- #
# Réinitialisation et amorçage
# --------------------------------------------------------------------------- #


def test_reset_creates_a_race_by_default_or_classic_on_request(client: TestClient, admin_headers: dict, session: Session):
    reset = _ok(client.post("/api/admin/challenge/reset", json={"keep_players": True}, headers=admin_headers))
    assert reset["challenge"]["format"] == "race" and reset["challenge"]["start_at"] is None
    config = _ok(client.get("/api/admin/race", headers=admin_headers))
    assert [s["city"] for s in config["stages"]] == ["Genève", "Lyon", "Paris", "Bruxelles", "Amsterdam"]
    _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10"}, headers=admin_headers))
    reset = _ok(client.post("/api/admin/challenge/reset", json={"keep_players": True, "format": "classic"}, headers=admin_headers))
    assert reset["challenge"]["format"] == "classic"
    assert session.exec(select(Stage)).all() == []
    reset = _ok(client.post("/api/admin/challenge/reset", headers=admin_headers))  # sans corps : course
    assert reset["challenge"]["format"] == "race"
    response = client.post("/api/admin/challenge/reset", json={"format": "relais"}, headers=admin_headers)
    assert response.status_code == 422


def test_reset_of_a_race_resets_stage_dates_and_announcements(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    _ok(client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-10"}, headers=admin_headers))
    stage = session.exec(select(Stage).where(Stage.number == 1)).first()
    stage.start_announced_at, stage.mission_key = utcnow(), "kp_win"
    session.add(stage)
    session.commit()
    _ok(client.post("/api/admin/challenge/reset", json={"keep_players": True}, headers=admin_headers))
    session.expire_all()
    stages = session.exec(select(Stage).order_by(Stage.number)).all()
    assert len(stages) == 5 and all(s.starts_at is None and s.start_announced_at is None and s.mission_key is None
                                    for s in stages)


def test_bootstrap_new_database_starts_a_race(engine):
    fresh = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    assert database_is_new(fresh) is True
    SQLModel.metadata.create_all(fresh)
    assert database_is_new(fresh) is False
    with Session(fresh) as session:
        challenge = ensure_challenge(session, fmt="race")
        assert challenge.format == "race"
        assert [s.city for s in race.load_stages(session)] == ["Genève", "Lyon", "Paris", "Bruxelles", "Amsterdam"]
        assert ensure_challenge(session, fmt="classic").id == challenge.id  # existe déjà : inchangé
        assert apply_default_schedule(session) is False  # la fenêtre d'une course suit ses étapes
    with Session(engine) as session:
        assert ensure_challenge(session).format == "classic"  # défaut : format v1
    fresh.dispose()


def test_lifespan_on_an_empty_database_creates_a_race(demo_api):
    """Base vide (aucune table) : le démarrage du site crée un challenge « race » et ses étapes."""
    from app import riot as riot_pkg
    from app.db import session as db_session
    from app.main import app

    fresh = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    db_session.set_engine(fresh)
    riot_pkg._api = demo_api  # noqa: SLF001
    try:
        with TestClient(app) as client:
            data = _ok(client.get("/api/race"))
            assert data["format"] == "race" and len(data["stages"]) == 5
            assert all(s["status"] == "unplanned" for s in data["stages"])
    finally:
        riot_pkg._api = None  # noqa: SLF001
        db_session.set_engine(None)
        fresh.dispose()


def test_leaderboard_loads_history_once_even_when_drawing_a_mission(client: TestClient, live_race: dict, session: Session):
    from sqlalchemy import event

    stage = session.exec(select(Stage).where(Stage.number == 2)).first()
    stage.mission_key = None  # étape en cours sans mission : tirée pendant le calcul
    session.add(stage)
    session.commit()
    statements: list[str] = []
    engine = session.get_bind()

    def capture(conn, cursor, statement, *args):  # noqa: ANN001
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with Session(engine) as fresh:
            teams, _players = build_leaderboard(fresh, fresh.exec(select(Challenge)).first())
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert teams[0].race_points > 0
    assert len([s for s in statements if "FROM matchparticipant" in s]) == 1
    assert not any("raw_json" in s for s in statements)
    session.expire_all()
    assert session.exec(select(Stage).where(Stage.number == 2)).first().mission_drawn is True


def test_existing_database_keeps_its_classic_challenge(tmp_path):
    """Base v1 (sans les colonnes de la course) : migration légère, la ligne existante reste « classic »."""
    from sqlalchemy import create_engine as sa_engine

    from app.db import session as db_session
    from app.db.session import init_db

    path = tmp_path / "v1.db"
    old = sa_engine(f"sqlite:///{path}")
    with old.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE challenge (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR NOT NULL, status VARCHAR(12) NOT NULL, "
            "start_at DATETIME, end_at DATETIME, games_per_day INTEGER NOT NULL, track_flex BOOLEAN NOT NULL, "
            "created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO challenge (id, name, status, games_per_day, track_flex, created_at) "
            "VALUES (1, 'Édition 1', 'FINISHED', 10, 0, '2026-10-10 09:00:00')"
        )
    old.dispose()
    engine = sa_engine(f"sqlite:///{path}")
    assert database_is_new(engine) is False
    db_session.set_engine(engine)
    try:
        init_db()
        with Session(engine) as session:
            challenge = session.exec(select(Challenge)).one()
            assert challenge.format == "classic" and challenge.name == "Édition 1"
            assert race.parse_stage_points(challenge.stage_points) == [10, 7, 5, 3, 2, 1]
            assert (challenge.mission_points, challenge.monument_points, challenge.duo_rank_check) == (3, 10, True)
            assert session.exec(select(Stage)).all() == []  # table créée, vide
    finally:
        db_session.set_engine(None)
        engine.dispose()


# --------------------------------------------------------------------------- #
# Remplacer un joueur en cours de course
# --------------------------------------------------------------------------- #


def test_replacing_a_player_mid_race_keeps_the_duo_history(
    client: TestClient, live_race: dict, session: Session, admin_headers: dict
):
    team, (alice, bob) = live_race["rouge"]
    before = next(t for t in _ok(client.get("/api/race"))["standings"] if t["team_id"] == team.id)
    # Bob désactivé : il reste membre du duo (« ancien »), ses parties avec Alice restent comptées
    body = _ok(client.patch(f"/api/admin/players/{bob.id}", json={"active": False}, headers=admin_headers))
    assert body["player"]["team_id"] == team.id and body["player"]["active"] is False
    after = next(t for t in _ok(client.get("/api/race"))["standings"] if t["team_id"] == team.id)
    assert after["points"] == before["points"] and after["lp"] == before["lp"]
    # Remplaçant choisi dans l'éditeur du duo : Bob n'est pas éjecté
    sub = Player(display_name="Zoé", puuid="puuid-zoe")
    session.add(sub)
    session.commit()
    session.refresh(sub)
    payload = _ok(client.patch(f"/api/admin/teams/{team.id}", json={"player_ids": [alice.id, sub.id]}, headers=admin_headers))
    assert payload["team"]["player_ids"] == [alice.id, sub.id] and payload["team"]["former_ids"] == [bob.id]
    session.expire_all()
    assert session.get(Player, bob.id).team_id == team.id
    public = next(t for t in _ok(client.get("/api/state"))["teams"] if t["id"] == team.id)
    assert public["player_ids"] == [alice.id, sub.id] and public["former_ids"] == [bob.id]
    # Réactiver Bob : le duo a déjà deux joueurs actifs
    refused = client.patch(f"/api/admin/players/{bob.id}", json={"active": True}, headers=admin_headers)
    assert refused.status_code == 400 and "déjà deux joueurs actifs" in refused.json()["detail"]
    # Supprimer le duo effacerait ses étapes : refusé pendant la course
    refused = client.delete(f"/api/admin/teams/{team.id}", headers=admin_headers)
    assert refused.status_code == 400 and "remplaçant" in refused.json()["detail"]


def test_deactivating_before_the_start_still_releases_the_player(
    client: TestClient, session: Session, admin_headers: dict
):
    challenge = _challenge(session)
    challenge.format = race.FORMAT_RACE
    session.add(challenge)
    session.commit()
    team, (alice, bob) = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    body = _ok(client.patch(f"/api/admin/players/{bob.id}", json={"active": False}, headers=admin_headers))
    assert body["player"]["team_id"] is None


def test_scoring_locked_once_finished(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    challenge = _challenge(session)
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    config = _ok(client.get("/api/admin/race", headers=admin_headers))
    # L'Admin renvoie tout le formulaire : sans changement du barème, accepté
    same = {"stage_points": config["stage_points"], "mission_points": config["mission_points"],
            "monument_points": config["monument_points"], "duo_rank_check": False}
    _ok(client.patch("/api/admin/race", json=same, headers=admin_headers))
    refused = client.patch("/api/admin/race", json={**same, "mission_points": 9}, headers=admin_headers)
    assert refused.status_code == 400 and "barème" in refused.json()["detail"]
