"""Annonces Discord de la course : départ d'étape, monument conquis, arrivée d'étape (une seule fois
chacune, rattrapage limité, jamais d'exception), limites Discord, et plus de « c'est parti » v1."""

from __future__ import annotations

from typing import Any

import pytest
from sqlmodel import Session, select

from app.config import DEFAULT_START_GIF
from app.db.models import ChallengeStatus, Stage
from app.events import bus
from app.services import announce, notifications, race, race_announce
from app.services.poller import Poller
from app.state import AppState
from tests.test_discord_embeds import make_settings
from tests.test_poller import ScriptedAPI
from tests.test_race_engine import STAGE_HOURS, T0, add_stages, at, game, make_team, race_challenge

pytestmark = pytest.mark.anyio

MIRACLE = [(10, 0, 10), (1, 5, 1)]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[dict[str, Any]]]]:
    messages: list[tuple[str, list[dict[str, Any]]]] = []

    async def fake_post(content: str, *, embeds=None, **_: Any) -> notifications.DiscordSendResult:
        messages.append((content, embeds or []))
        return notifications.DiscordSendResult(sent=True, status=204)

    monkeypatch.setattr(notifications, "post_discord", fake_post)
    return messages


@pytest.fixture
def course(session: Session):
    challenge = race_challenge(session, games_per_day=4)
    stages = add_stages(session, 3, mission=None, monument="miracle")
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    bleu = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    return challenge, stages, rouge, bleu


def _stage(session: Session, number: int) -> Stage:
    session.expire_all()
    return session.exec(select(Stage).where(Stage.number == number)).first()  # type: ignore[return-value]


def _size(embeds: list[dict[str, Any]]) -> int:
    return sum(race_announce._embed_size(e) for e in embeds)  # noqa: SLF001


def _assert_discord_limits(content: str, embeds: list[dict[str, Any]]) -> None:
    assert len(content) <= 2000
    assert len(embeds) <= notifications.MAX_EMBEDS
    assert _size(embeds) <= race_announce.EMBEDS_TOTAL_LIMIT
    for embed in embeds:
        assert len(embed.get("title") or "") <= 256 and len(embed.get("description") or "") <= 4096
        assert len(embed.get("fields") or []) <= 25
        for field in embed.get("fields") or []:
            assert len(field["name"]) <= 256 and len(field["value"]) <= 1024


# --------------------------------------------------------------------------- #
# Messages
# --------------------------------------------------------------------------- #


async def test_stage_one_start_message_replaces_the_v1_announcement(session: Session, course):
    challenge, stages, _rouge, _bleu = course
    stages[0].mission_key = "fast_win"
    session.add(stages[0])
    session.commit()
    state = race.load_race(session, challenge, now=at(1, 1))
    content, embeds = race_announce.build_stage_start(state, state.stage(1), settings=make_settings())
    assert "la course commence" in content and "Genève" in content
    embed = embeds[0]
    assert embed["title"] == "🏁 Étape 1/3 · Genève · Jet d'eau"
    assert "jeu. 10 déc. · 18:00 → 00:00" in embed["description"] and "4 premières parties" in embed["description"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert fields["✉️ Mission du soir (+3 pts)"] == "**Express** — Gagnez une partie en moins de 25 minutes."
    assert "sans mourir avec au moins 20 kills + assists" in fields["🏛️ Monument : Le Miracle de Fourvière (+10 pts)"]
    assert fields["📊 Barème de l'étape"] == "1er 10 · 2e 7 · 3e 5 · 4e 3 · 5e 2 · 6e 1 · mission +3 · monument +10"
    assert fields["Duo Rouge"] == "Alice & Bob" and fields["Duo Bleu"] == "Chloé & David"
    _assert_discord_limits(content, embeds)


async def test_later_stage_start_shows_the_overall_standings(session: Session, course):
    challenge, stages, rouge, _bleu = course
    stages[0].mission_key = "long_win"  # jamais réussie par une partie de 30 min
    session.add(stages[0])
    session.commit()
    game(session, "EUW1_1", rouge[1], at(1, 40))
    state = race.load_race(session, challenge, now=at(2, 1))
    content, embeds = race_announce.build_stage_start(state, state.stage(2), settings=make_settings())
    assert content.startswith("🏁 **Étape 2 · Lyon**")
    general = next(f for f in embeds[0]["fields"] if f["name"] == "🏆 Classement général")["value"]
    assert general.splitlines()[0] == "🥇 **Duo Rouge** — 10 pts · 1 étape · +40 LP"
    assert "✉️ Mission du soir (+3 pts)" in [f["name"] for f in embeds[0]["fields"]]


async def test_monument_message_single_and_shared(session: Session, course):
    challenge, _stages, rouge, bleu = course
    game(session, "EUW1_1", rouge[1], at(1, 40), kda=MIRACLE)
    state = race.load_race(session, challenge, now=at(1, 45))
    content, embeds = race_announce.build_monument_conquered(state, state.stage(1), settings=make_settings())
    assert content == "🏛️ **Duo Rouge** conquiert le monument de **Genève** (Jet d'eau) ! +10 pts"
    assert embeds[0]["fields"][0]["name"] == "Duo Rouge (Alice & Bob)"
    assert embeds[0]["fields"][0]["value"] == "Alice · Champ1 10/0/10\n**+10 pts**"
    assert embeds[0]["color"] == 0xEF4444
    game(session, "EUW1_2", bleu[1], at(1, 40), kda=MIRACLE)
    state = race.load_race(session, challenge, now=at(1, 45))
    content, _embeds = race_announce.build_monument_conquered(state, state.stage(1), settings=make_settings())
    assert "**Duo Rouge** et **Duo Bleu** se partagent le monument" in content and "chacun" in content


async def test_stage_end_message(session: Session, course):
    challenge, stages, rouge, bleu = course
    stages[0].mission_key = "fast_win"
    session.add(stages[0])
    session.commit()
    game(session, "EUW1_1", rouge[1], at(1, 40), duration=20 * 60, lp=[20, None])
    state = race.load_race(session, challenge, now=at(1, STAGE_HOURS * 60 + 31))
    content, embeds = race_announce.build_stage_end(state, state.stage(1), settings=make_settings())
    assert content == "🏁 **Arrivée à Genève** (étape 1) : victoire de **Duo Rouge** (Alice & Bob) avec 13 pts !"
    lines = embeds[0]["description"].splitlines()
    assert lines[0] == "🥇 **Duo Rouge** — **13 pts** (10 pts place +3 mission) · +20 LP (LP en attente) · 1 V / 0 D"
    assert lines[1] == "😴 Pas joué : Duo Bleu"
    fields = {f["name"]: f["value"] for f in embeds[0]["fields"]}
    assert fields["✉️ Mission : Express"] == "Réussie par **Duo Rouge**"
    assert fields["🏛️ Le Miracle de Fourvière"] == "Invaincu : personne n'a réussi la quête."
    assert fields["➡️ Prochaine étape"] == "**Lyon** · Basilique de Fourvière — ven. 11 déc. · 18:00 → 00:00"
    last = race.load_race(session, challenge, now=at(3, STAGE_HOURS * 60 + 31))
    content, embeds = race_announce.build_stage_end(last, last.stage(3), settings=make_settings())
    assert "aucun duo n'a joué" in content
    assert embeds[0]["fields"][-1]["value"] == "C'était la dernière étape : place au palmarès !"


async def test_stage_end_after_an_early_finish(session: Session, course):
    challenge, stages, rouge, _bleu = course
    game(session, "EUW1_1", rouge[1], at(2, 40), lp=[20, 20])
    # « Terminer » pendant l'étape 2 : elle s'arrête là, l'étape 3 n'aura pas lieu
    challenge.status = ChallengeStatus.FINISHED
    challenge.end_at = at(2, 60)
    session.add(challenge)
    race.close_stages_at(session, challenge)
    session.commit()
    state = race.load_race(session, challenge, now=at(2, 60 + 31))
    content, embeds = race_announce.build_stage_end(state, state.stage(2), settings=make_settings())
    assert "Arrivée à Lyon" in content and "étape 2/2" in embeds[0]["title"]
    assert embeds[0]["fields"][-1]["value"] == "C'était la dernière étape : place au palmarès !"
    assert "date à venir" not in str(embeds)


async def test_messages_stay_within_discord_limits(session: Session):
    challenge = race_challenge(session, games_per_day=0)
    stages = add_stages(session, 2, monument="spheres")
    for stage in stages:
        stage.city, stage.landmark = "V" * 40, "M" * 60
        session.add(stage)
    session.commit()
    for slot in range(1, 21):
        team, players = make_team(session, f"{slot:02d}" + "Ж" * 38, "#123456", slot, [f"J{slot}a" + "x" * 15, f"J{slot}b" + "y" * 15])
        for i in range(3):
            game(session, f"EUW1_{slot}_{i}", players, at(1, 10 + slot + i * 30), kda=[(9, 0, 9), (9, 1, 9)])
    state = race.load_race(session, challenge, now=at(1, STAGE_HOURS * 60 + 40))
    settings = make_settings()
    for content, embeds in (
        race_announce.build_stage_start(state, state.stage(1), settings=settings),
        race_announce.build_stage_start(state, state.stage(2), settings=settings),
        race_announce.build_monument_conquered(state, state.stage(1), settings=settings),
        race_announce.build_stage_end(state, state.stage(1), settings=settings),
    ):
        _assert_discord_limits(content, embeds)
    assert len(state.stage(1).conquerors) >= 1


def test_fit_embeds_trims_the_longest_texts():
    embeds = [{"title": "t", "description": "\n".join("ligne " * 20 for _ in range(60)),
               "fields": [{"name": "f", "value": "\n".join("x" * 40 for _ in range(20))}]}]
    fitted = race_announce.fit_embeds(embeds)
    assert _size(fitted) <= race_announce.EMBEDS_TOTAL_LIMIT
    assert fitted[0]["description"].endswith("…")
    one_line = race_announce.fit_embeds([{"title": "t", "description": "z" * 4000, "fields": [{"name": "n", "value": "w" * 1000},
                                         {"name": "n", "value": "v" * 1000}, {"name": "n", "value": "u" * 1000}]}])
    assert _size(one_line) <= race_announce.EMBEDS_TOTAL_LIMIT
    names = race_announce.fit_embeds([{"title": "t", "fields": [{"name": "N" * 256, "value": "v"} for _ in range(25)]}])
    assert _size(names) <= race_announce.EMBEDS_TOTAL_LIMIT and len(names[0]["fields"]) < 25


# --------------------------------------------------------------------------- #
# Déclenchement
# --------------------------------------------------------------------------- #


async def test_start_announced_once_with_the_drawn_mission(session: Session, course, sent):
    settings = make_settings()
    assert await race_announce.announce_race(settings=settings, now=at(1, -1)) == 0  # pas encore
    assert await race_announce.announce_race(settings=settings, now=at(1, 2)) == 1
    assert await race_announce.announce_race(settings=settings, now=at(1, 3)) == 0  # une seule fois
    stage = _stage(session, 1)
    assert stage.start_announced_at is not None and stage.mission_key is not None and stage.mission_drawn
    mission_title = race.missions.get_mission(stage.mission_key).title
    assert any(mission_title in f["value"] for f in sent[0][1][0]["fields"])  # mission révélée à l'annonce
    assert any(e["type"] == "stage_started" and e["data"]["number"] == 1 for e in bus.recent(limit=20))


async def test_start_catch_up_is_limited_to_three_hours(session: Session, course, sent):
    settings = make_settings()
    assert await race_announce.announce_race(settings=settings, now=at(1, 3 * 60 + 1)) == 0
    assert sent == [] and _stage(session, 1).start_announced_at is not None  # abandonnée
    assert await race_announce.announce_race(settings=settings, now=at(1, 3 * 60 + 2)) == 0


async def test_rescheduled_stage_is_announced_again(session: Session, course, sent):
    settings = make_settings()
    assert await race_announce.announce_race(settings=settings, now=at(1, 1)) == 1
    stage = _stage(session, 1)
    stage.starts_at = at(1, 120)  # reportée de 2 h
    session.add(stage)
    session.commit()
    assert await race_announce.announce_race(settings=settings, now=at(1, 60)) == 0
    assert await race_announce.announce_race(settings=settings, now=at(1, 121)) == 1


async def test_no_start_announcement_before_the_challenge_is_started(session: Session, course, sent):
    challenge = course[0]
    challenge.status = ChallengeStatus.DRAWN
    session.add(challenge)
    session.commit()
    assert await race_announce.announce_race(settings=make_settings(), now=at(1, 1)) == 0
    assert sent == [] and _stage(session, 1).start_announced_at is None and _stage(session, 1).mission_key is None


async def test_monument_announced_once_when_conquered(session: Session, course, sent):
    _challenge, _stages, rouge, _bleu = course
    settings = make_settings()
    await race_announce.announce_race(settings=settings, now=at(1, 1))  # départ
    assert await race_announce.announce_race(settings=settings, now=at(1, 30)) == 0
    game(session, "EUW1_1", rouge[1], at(1, 40), kda=MIRACLE)
    assert await race_announce.announce_race(settings=settings, now=at(1, 42)) == 1
    assert "conquiert le monument de **Genève**" in sent[-1][0]
    assert await race_announce.announce_race(settings=settings, now=at(1, 50)) == 0
    assert _stage(session, 1).monument_announced_at is not None
    assert any(e["type"] == "monument_conquered" and e["data"]["teams"] == ["Duo Rouge"] for e in bus.recent(limit=20))


async def test_end_announced_after_the_provisional_period(session: Session, course, sent):
    _challenge, _stages, rouge, _bleu = course
    settings = make_settings()
    end = STAGE_HOURS * 60
    await race_announce.announce_race(settings=settings, now=at(1, 1))
    game(session, "EUW1_1", rouge[1], at(1, 40))
    assert await race_announce.announce_race(settings=settings, now=at(1, end + 29)) == 0
    assert await race_announce.announce_race(settings=settings, now=at(1, end + 31)) == 1
    assert sent[-1][0].startswith("🏁 **Arrivée à Genève**")
    assert await race_announce.announce_race(settings=settings, now=at(1, end + 40)) == 0
    assert _stage(session, 1).end_announced_at is not None
    assert any(e["type"] == "stage_finished" for e in bus.recent(limit=20))


async def test_monument_found_late_is_told_by_the_end_message_only(session: Session, course, sent):
    _challenge, _stages, rouge, _bleu = course
    settings = make_settings()
    game(session, "EUW1_1", rouge[1], at(1, 40), kda=MIRACLE)
    # Site éteint pendant toute l'étape : départ abandonné, arrivée avec le monument, pas de doublon
    assert await race_announce.announce_race(settings=settings, now=at(1, STAGE_HOURS * 60 + 35)) == 1
    assert len(sent) == 1 and "Conquis par **Duo Rouge**" in str(sent[0][1])
    stage = _stage(session, 1)
    assert stage.monument_announced_at is not None and stage.start_announced_at is not None
    assert await race_announce.announce_race(settings=settings, now=at(1, STAGE_HOURS * 60 + 40)) == 0


async def test_end_still_announced_when_the_challenge_is_finished_but_not_a_day_late(session: Session, course, sent):
    challenge = course[0]
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    settings = make_settings()
    late = at(3, STAGE_HOURS * 60 + 31)
    # Étapes 1 et 2 finies depuis plus de 24 h : abandonnées ; étape 3 annoncée
    assert await race_announce.announce_race(settings=settings, now=late) == 1
    assert "Arrivée à Paris" in sent[0][0]
    assert all(_stage(session, n).end_announced_at is not None for n in (1, 2, 3))
    assert _stage(session, 3).start_announced_at is None  # pas de départ une fois le challenge terminé


async def test_failed_send_is_retried(session: Session, course, monkeypatch: pytest.MonkeyPatch):
    calls = {"n": 0}

    async def flaky(content: str, **_: Any) -> notifications.DiscordSendResult:
        calls["n"] += 1
        return notifications.DiscordSendResult(sent=calls["n"] > 1, error="HTTP 500")

    monkeypatch.setattr(notifications, "post_discord", flaky)
    settings = make_settings()
    assert await race_announce.announce_race(settings=settings, now=at(1, 1)) == 0
    assert _stage(session, 1).start_announced_at is None
    assert await race_announce.announce_race(settings=settings, now=at(1, 2)) == 1


async def test_nothing_without_webhook_or_in_classic_format(session: Session, course, sent):
    challenge = course[0]
    assert await race_announce.announce_race(settings=make_settings(discord_webhook_url=""), now=at(1, 1)) == 0
    assert _stage(session, 1).start_announced_at is None
    challenge.format = "classic"
    session.add(challenge)
    session.commit()
    assert await race_announce.announce_race(settings=make_settings(), now=at(1, 1)) == 0
    assert sent == []


async def test_never_raises(session: Session, course, sent, monkeypatch: pytest.MonkeyPatch):
    def boom(*_: Any, **__: Any):
        raise RuntimeError("base cassée")

    monkeypatch.setattr(race, "load_race", boom)
    assert await race_announce.announce_race(settings=make_settings(), now=at(1, 1)) == 0
    assert sent == []


async def test_poller_cycle_runs_race_announcements_and_survives_failures(session: Session, course, sent, monkeypatch):
    poller = Poller(ScriptedAPI(), bus, AppState(), settings=make_settings())
    calls: list[str] = []

    async def fake_announce(**_: Any) -> int:
        calls.append("race")
        raise RuntimeError("imprévu")

    monkeypatch.setattr("app.services.poller.announce_race", fake_announce)
    report = await poller.poll_once()
    assert calls == ["race"] and report is not None  # le cycle se termine quand même


# --------------------------------------------------------------------------- #
# Plus de « c'est parti » v1 en format « race »
# --------------------------------------------------------------------------- #


async def test_v1_start_announcement_is_not_sent_in_race_format(session: Session, course, sent):
    challenge = course[0]
    challenge.start_at = T0
    session.add(challenge)
    session.commit()
    settings = make_settings(gif_start=DEFAULT_START_GIF)
    assert await announce.announce_start_if_due(settings=settings, now=at(1, 1)) is False
    assert sent == []
    status = announce.announce_status(settings=settings)
    assert status["state"] == "race" and "départ de chaque étape" in status["message"]
    result = await announce.announce_start_now(settings=settings)
    assert result["sent"] is False and sent == []
    session.refresh(challenge)
    assert challenge.start_announced_at is None
