"""Course par étapes de bout en bout : parties rapatriées par le poller (API Riot scriptée), comptées
en duo dans l'étape en cours, annonce de départ envoyée par le cycle (une seule fois)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlmodel import Session, select

from app.db.models import Challenge, ChallengeStatus, MatchParticipant, Stage, Team, utcnow
from app.events import bus
from app.services import notifications, race
from app.services.poller import Poller
from app.state import state
from tests.test_discord_embeds import make_settings
from tests.test_poller import ScriptedAPI, gold_iv, make_player, match_json

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _with_sides(data: dict[str, Any], sides: dict[str, int]) -> dict[str, Any]:
    for part in data["info"]["participants"]:
        part["teamId"] = sides.get(part["puuid"], 200)
    return data


async def test_poller_feeds_the_race_and_announces_the_stage_start(session: Session, monkeypatch: pytest.MonkeyPatch):
    posted: list[str] = []

    async def fake_post(content: str, **_: Any) -> notifications.DiscordSendResult:
        posted.append(content)
        return notifications.DiscordSendResult(sent=True, status=204)

    monkeypatch.setattr(notifications, "post_discord", fake_post)
    now = utcnow()
    stage_start = now - timedelta(hours=1)
    challenge = Challenge(status=ChallengeStatus.RUNNING, format=race.FORMAT_RACE, start_at=stage_start,
                          end_at=stage_start + timedelta(hours=6))
    session.add(challenge)
    session.add(Stage(number=1, city="Genève", landmark="Jet d'eau", starts_at=stage_start,
                      ends_at=stage_start + timedelta(hours=6), mission_key="long_win", monument_key="jet"))
    team = Team(name="Duo Rouge", color="#ef4444", slot=1)
    session.add(team)
    session.commit()
    session.refresh(team)
    make_player(session, "Mike", "p-mike", team_id=team.id)
    make_player(session, "Jean", "p-jean", team_id=team.id)

    api = ScriptedAPI()
    api.entries["p-mike"] = gold_iv(50)
    api.entries["p-jean"] = gold_iv(30)
    poller = Poller(api, bus, state, settings=make_settings())
    await poller.poll_once()  # relevés de référence + départ de l'étape annoncé
    assert len(posted) == 1 and "la course commence" in posted[0]

    # Parties de 15 min dans l'étape : ensemble, même côté (compte) ; ensemble mais l'un contre
    # l'autre (ne compte pas) ; Mike seul (ne compte pas)
    api.match_ids["p-mike"] = ["EUW1_3", "EUW1_2", "EUW1_1"]
    api.match_ids["p-jean"] = ["EUW1_2", "EUW1_1"]
    api.matches["EUW1_1"] = _with_sides(
        match_json("EUW1_1", [("p-mike", "Ahri", True), ("p-jean", "Lux", True)], stage_start + timedelta(minutes=2), 900),
        {"p-mike": 100, "p-jean": 100},
    )
    api.matches["EUW1_2"] = _with_sides(
        match_json("EUW1_2", [("p-mike", "Ahri", True), ("p-jean", "Lux", False)], stage_start + timedelta(minutes=18), 900),
        {"p-mike": 100, "p-jean": 200},
    )
    api.matches["EUW1_3"] = _with_sides(
        match_json("EUW1_3", [("p-mike", "Zed", True)], stage_start + timedelta(minutes=34), 900), {"p-mike": 100}
    )
    report = await poller.poll_once()
    assert report.errors == [] and report.new_matches == 3
    session.expire_all()
    assert len(session.exec(select(MatchParticipant)).all()) == 5
    state_ = race.load_race(session, session.exec(select(Challenge)).one())
    assert [g.match_id for g in state_.counted[team.id]] == ["EUW1_1"]
    result = state_.stage(1).result(team.id)
    assert (result.position, result.games, result.wins, result.place_points) == (1, 1, 1, 10)
    # Le départ n'est annoncé qu'une fois (les autres messages : cartes de résultat, inchangées)
    assert sum("la course commence" in content for content in posted) == 1
