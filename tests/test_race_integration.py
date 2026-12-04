"""Course par étapes : intégration au bot (cartes de résultat, notification du site) et fin anticipée."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlmodel import Session, select

from app.db.models import Challenge, ChallengeStatus, Stage, Team, utcnow
from app.db.session import as_utc
from app.events import bus
from app.services import gifs, notifications, race
from app.services.notifications import MatchNotice, build_match_message, match_embed
from app.services.poller import Poller
from app.state import state
from tests.test_discord_embeds import duo_rouge, lea, make_settings, mike
from tests.test_discord_embeds import part as discord_part
from tests.test_poller import ScriptedAPI, events_of, gold_iv, make_player, match_json
from tests.test_race_poller import _with_sides

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --------------------------------------------------------------------------- #
# Cartes de résultat Discord
# --------------------------------------------------------------------------- #

SOLO = {"counted": False, "stage": 3, "city": "Paris", "reason": "solo", "label": "partie en solo",
        "detail": "Toujours en duo : Mike a joué sans Léa, la partie ne compte pas.", "index": None, "limit": 10}
COUNTED = {"counted": True, "stage": 3, "city": "Paris", "reason": None, "label": "Étape 3 · Paris",
           "detail": "Partie en duo comptée pour la course (étape 3, Paris).", "index": 4, "limit": 10}


def test_race_card_explains_why_a_game_does_not_count():
    notice = MatchNotice(player=mike(), team=None, participant=discord_part(1), lp_change=21, race=SOLO)
    embed = match_embed(notice, settings=make_settings())
    assert "🚫 **Ne compte pas pour la course** : Toujours en duo : Mike a joué sans Léa" in embed["description"]
    assert not any(f["name"] in ("Partie du jour", "Étape") for f in embed["fields"])
    content, _ = build_match_message([notice], settings=make_settings())
    assert content.endswith("🚫 ne compte pas (partie en solo)")
    assert notice.counts is False


def test_race_card_shows_the_stage_and_the_duo_game_number():
    notice = MatchNotice(player=mike(), team=None, participant=discord_part(1), lp_change=21, race=COUNTED,
                         day_number=None)
    embed = match_embed(notice, settings=make_settings())
    stage = next(f for f in embed["fields"] if f["name"] == "Étape")
    assert stage["value"] == "3 · Paris · 4e partie du duo / 10"
    assert "Ne compte pas" not in embed["description"]
    content, _ = build_match_message([notice], settings=make_settings())
    assert "ne compte pas" not in content and notice.counts is True


def test_duo_headline_says_when_the_game_does_not_count():
    over = {**COUNTED, "counted": False, "reason": "over_quota", "label": "hors quota", "index": None}
    notices = [
        MatchNotice(player=mike(), team=duo_rouge(), participant=discord_part(1), lp_change=21, race=over),
        MatchNotice(player=lea(), team=duo_rouge(), participant=discord_part(2), lp_change=19, race=over),
    ]
    content, _ = build_match_message(notices, settings=make_settings())
    assert "gagne en duo" in content and content.endswith("🚫 ne compte pas (hors quota)")
    counted = [MatchNotice(player=n.player, team=n.team, participant=n.participant, lp_change=n.lp_change, race=COUNTED)
               for n in notices]
    content, _ = build_match_message(counted, settings=make_settings())
    assert "ne compte pas" not in content
    classic = [MatchNotice(player=n.player, team=n.team, participant=n.participant, lp_change=n.lp_change, over_quota=True)
               for n in notices]
    content, _ = build_match_message(classic, settings=make_settings())
    assert content.endswith("⛔ hors quota (ne compte pas)")


def test_double_lp_line_only_for_a_counted_race_game():
    win = discord_part(1, win=True)
    win.lp_change, win.double_lp = 46, True
    counted = match_embed(MatchNotice(player=mike(), team=None, participant=win, lp_change=46, race=COUNTED),
                          settings=make_settings())
    solo = match_embed(MatchNotice(player=mike(), team=None, participant=win, lp_change=46, race=SOLO),
                       settings=make_settings())
    assert "Double LP" in counted["description"] and "Double LP" not in solo["description"]


# --------------------------------------------------------------------------- #
# Poller : drapeaux de la course sur les cartes et sur la notification du site
# --------------------------------------------------------------------------- #


async def test_poller_cards_and_events_follow_race_rules(session: Session, monkeypatch: pytest.MonkeyPatch):
    posted: list[str] = []

    async def fake_post(content: str, **_: Any) -> notifications.DiscordSendResult:
        posted.append(content)
        return notifications.DiscordSendResult(sent=True, status=204)

    async def no_gif(win: bool, **_: Any) -> None:
        return None

    monkeypatch.setattr(notifications, "post_discord", fake_post)
    monkeypatch.setattr(gifs, "find_gif", no_gif)
    now = utcnow()
    stage_start = now - timedelta(hours=1)
    session.add(Challenge(status=ChallengeStatus.RUNNING, format=race.FORMAT_RACE, start_at=stage_start,
                          end_at=stage_start + timedelta(hours=6)))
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
    await poller.poll_once()
    posted.clear()

    # Deux parties récentes (< 30 min) : en duo (compte), puis Mike seul (ne compte pas)
    api.match_ids["p-mike"] = ["EUW1_2", "EUW1_1"]
    api.match_ids["p-jean"] = ["EUW1_1"]
    api.matches["EUW1_1"] = _with_sides(
        match_json("EUW1_1", [("p-mike", "Ahri", True), ("p-jean", "Lux", True)], now - timedelta(minutes=40), 900),
        {"p-mike": 100, "p-jean": 100},
    )
    api.matches["EUW1_2"] = _with_sides(
        match_json("EUW1_2", [("p-mike", "Zed", True)], now - timedelta(minutes=20), 900), {"p-mike": 100}
    )
    report = await poller.poll_once()
    assert report.errors == []

    recorded = {(e["data"]["display_name"], e["data"]["match_id"]): e["data"] for e in events_of("match_recorded")}
    duo = recorded[("Mike", "EUW1_1")]["race"]
    assert (duo["counted"], duo["stage"], duo["index"]) == (True, 1, 1)
    solo = recorded[("Mike", "EUW1_2")]["race"]
    assert (solo["counted"], solo["reason"]) == (False, "solo")
    assert recorded[("Mike", "EUW1_2")]["over_quota"] is False  # pas la règle classique du quota du jour
    solo_cards = [c for c in posted if "Zed" in c]
    assert solo_cards and solo_cards[0].endswith("🚫 ne compte pas (partie en solo)")
    assert not any("hors quota" in c for c in posted)


# --------------------------------------------------------------------------- #
# « Terminer » avant la fin prévue
# --------------------------------------------------------------------------- #


def test_finishing_early_stops_the_stages_at_the_real_end(session: Session):
    now = utcnow()
    challenge = Challenge(status=ChallengeStatus.FINISHED, format=race.FORMAT_RACE, start_at=now - timedelta(days=1),
                          end_at=now)
    session.add(challenge)
    session.add(Stage(number=1, city="Genève", landmark="Jet d'eau", starts_at=now - timedelta(days=1),
                      ends_at=now - timedelta(days=1) + timedelta(hours=6), monument_key="jet"))
    session.add(Stage(number=2, city="Lyon", landmark="Fourvière", starts_at=now - timedelta(hours=2),
                      ends_at=now + timedelta(hours=4), monument_key="miracle"))
    session.add(Stage(number=3, city="Paris", landmark="Tour Eiffel", starts_at=now + timedelta(days=1),
                      ends_at=now + timedelta(days=1, hours=6), monument_key="piliers"))
    session.commit()
    assert race.close_stages_at(session, challenge) == 2
    session.commit()
    stages = {s.number: s for s in session.exec(select(Stage)).all()}
    assert as_utc(stages[2].ends_at) == as_utc(challenge.end_at)  # l'étape en cours s'arrête à la fin
    assert as_utc(stages[1].ends_at) < as_utc(challenge.end_at)  # étape déjà finie : inchangée
    assert race.stage_status(stages[2], now + timedelta(hours=1)) != race.LIVE  # plus « en cours » pour toujours
    assert (stages[3].starts_at, stages[3].ends_at) == (None, None)

    challenge.format = race.FORMAT_CLASSIC
    assert race.close_stages_at(session, challenge) == 0  # format classique : rien à faire


def test_finish_route_stops_the_live_stage(client, session: Session, admin_headers: dict):
    now = utcnow()
    challenge = session.exec(select(Challenge)).first()
    if challenge is None:
        challenge = Challenge()
        session.add(challenge)
    challenge.status, challenge.format = ChallengeStatus.RUNNING, race.FORMAT_RACE
    challenge.start_at, challenge.end_at = now - timedelta(hours=2), now + timedelta(hours=4)
    session.add(challenge)
    for stage in session.exec(select(Stage)).all():
        session.delete(stage)
    session.add(Stage(number=1, city="Genève", landmark="Jet d'eau", starts_at=now - timedelta(hours=2),
                      ends_at=now + timedelta(hours=4), monument_key="jet"))
    session.commit()
    response = client.post("/api/admin/challenge/finish", headers=admin_headers)
    assert response.status_code == 200
    session.expire_all()
    stage = session.exec(select(Stage)).one()
    end = session.exec(select(Challenge)).one().end_at
    assert as_utc(stage.ends_at) == as_utc(end)  # l'étape en cours s'arrête à la fin réelle
