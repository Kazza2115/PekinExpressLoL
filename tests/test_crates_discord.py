"""Récapitulatif Discord des caisses : message (ordre, légendaire, garantie, limites, échappement) et
envoi (une seule fois, jamais d'attente sans webhook, jamais d'exception)."""

from __future__ import annotations

import random
from typing import Any

import pytest
from sqlmodel import Session, select

from app.db.models import MalusCrate, Stage, Team
from app.services import crates, malus, notifications
from tests.test_crates import NOW, Always, _open_all, course  # noqa: F401 — décor partagé
from tests.test_discord_embeds import make_settings
from tests.test_race_announce import _assert_discord_limits

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    messages: list[tuple[str, list[dict[str, Any]], dict[str, Any]]] = []

    async def fake_post(content: str, *, embeds=None, **kwargs: Any) -> notifications.DiscordSendResult:
        messages.append((content, embeds or [], kwargs))
        return notifications.DiscordSendResult(sent=True, status=204)

    monkeypatch.setattr(notifications, "post_discord", fake_post)
    monkeypatch.setattr(crates, "ANNOUNCE_DELAY_S", 0)
    return messages


def _crate(seq: int, team_id: int, kind: str, card_key: str, *, rule: str | None = None) -> MalusCrate:
    card = malus.get_card(card_key)
    return MalusCrate(id=seq, due_key=f"s1:t{team_id}:{seq}", stage_number=1, seq=seq, team_id=team_id, kind=kind,
                      status="in_hand", number=seq, rarity=card.rarity, card_key=card_key, rule=rule)


TEAMS = {1: Team(id=1, name="Duo *Rouge*", color="#ef4444", slot=1), 2: Team(id=2, name="Duo_Bleu", color="#3b82f6", slot=2),
         3: Team(id=3, name="Duo Vert", color="#22c55e", slot=3)}
STAGE = Stage(number=1, city="Genève", landmark="Jet d'eau")


async def test_round_message_lines_follow_the_opening_order():
    rows = [_crate(2, 2, "revanche", "auto_stop"), _crate(1, 1, "voyage", "peage"), _crate(3, 2, "monument", "place_reservee")]
    content, embeds = crates.build_round_message(rows, TEAMS, STAGE, legendary_drawn=0, settings=make_settings())
    assert content == "📦 **Les caisses de Genève sont ouvertes** (étape 1) : 3 fiches distribuées."
    embed = embeds[0]
    assert embed["title"] == "📦 Les caisses de Genève" and embed["url"].endswith("/caisse")
    assert embed["description"].split("\n") == [
        "📦 **Duo \\*Rouge\\*** → 🛣️ Péage · commune",
        "🏮 **Duo\\_Bleu** → 👍 Auto-stop · rare",
        "🏛️ **Duo\\_Bleu** → 💺 Place réservée · rare",
    ]
    assert embed["footer"]["text"] == "Légendaires sorties : 0/3 · Pékin Express LoL"
    assert embed["color"] == notifications.COLOR_DRAW
    _assert_discord_limits(content, embeds)


async def test_round_message_names_each_legendary_drawn_and_the_guarantee():
    rows = [_crate(1, 3, "voyage", "lune_de_miel"), _crate(2, 1, "voyage", "visa_refuse")]
    content, embeds = crates.build_round_message(rows, TEAMS, STAGE, legendary_drawn=1, settings=make_settings())
    # Le nom de la fiche réellement tirée, pas celui d'une légendaire « par défaut »
    assert content.endswith("2 fiches distribuées. 🌟 La légendaire **Lune de miel** pour **Duo Vert** !")
    assert "💍 **Lune de miel** · 🌟 Légendaire" in embeds[0]["description"]
    assert "Voyage organisé" not in content + embeds[0]["description"]
    assert embeds[0]["color"] == 0xE5B64D and embeds[0]["footer"]["text"].startswith("Légendaires sorties : 1/3 ·")
    # Plusieurs légendaires dans la tournée : chacune avec son duo, au pluriel
    two = [_crate(1, 3, "voyage", "voyage_organise"), _crate(2, 1, "revanche", "circuit_impose")]
    content, embeds = crates.build_round_message(two, TEAMS, STAGE, legendary_drawn=2, settings=make_settings())
    assert content.endswith(
        "🌟 2 légendaires sont tombées : **Voyage organisé** pour **Duo Vert** et **Circuit imposé** pour **Duo \\*Rouge\\*** !"
    )
    assert embeds[0]["description"].split("\n") == [
        "📦 **Duo Vert** → 🗺️ **Voyage organisé** · 🌟 Légendaire",
        "🏮 **Duo \\*Rouge\\*** → 🚌 **Circuit imposé** · 🌟 Légendaire",
    ]
    same = [_crate(1, 3, "voyage", "voyage_organise"), _crate(2, 2, "voyage", "voyage_organise"),
            _crate(3, 1, "monument", "lune_de_miel")]
    content, _ = crates.build_round_message(same, TEAMS, STAGE, legendary_drawn=3, settings=make_settings())
    assert ("🌟 3 légendaires sont tombées : **Voyage organisé** pour **Duo Vert**, **Voyage organisé** pour "
            "**Duo\\_Bleu** et **Lune de miel** pour **Duo \\*Rouge\\*** !") in content
    pity = [_crate(1, 2, "voyage", "circuit_impose", rule=crates.RULE_PITY)]
    content, _ = crates.build_round_message(pity, TEAMS, STAGE, legendary_drawn=1, settings=make_settings())
    assert content.endswith("1 fiche distribuée. 🌟 La légendaire **Circuit imposé** pour **Duo\\_Bleu** (garantie) !")
    _assert_discord_limits(content, embeds)


async def test_round_message_lists_the_epics():
    rows = [_crate(1, 1, "voyage", "peage"), _crate(2, 2, "revanche", "siege_attribue")]
    content, embeds = crates.build_round_message(rows, TEAMS, STAGE, legendary_drawn=0, settings=make_settings())
    assert content.endswith("2 fiches distribuées. 💜 Épique : **Siège attribué** pour **Duo\\_Bleu**.")
    assert embeds[0]["description"].split("\n")[1] == "🏮 **Duo\\_Bleu** → 🎫 **Siège attribué** · 💜 Épique"
    assert embeds[0]["color"] == crates.COLOR_EPIC == 0xB465F0
    both = [_crate(1, 3, "voyage", "voyage_organise"), _crate(2, 1, "voyage", "depaysement"),
            _crate(3, 2, "monument", "assurance_tous_risques")]
    content, embeds = crates.build_round_message(both, TEAMS, STAGE, legendary_drawn=1, settings=make_settings())
    assert content.endswith(
        "3 fiches distribuées. 🌟 La légendaire **Voyage organisé** pour **Duo Vert** ! 💜 Épiques : "
        "**Dépaysement** pour **Duo \\*Rouge\\*** et **Assurance tous risques** pour **Duo\\_Bleu**."
    )
    assert embeds[0]["color"] == crates.COLOR_LEGENDARY  # l'or passe avant le violet


async def test_round_message_stays_within_discord_limits():
    teams = {i: Team(id=i, name=f"Duo {'x' * 90} {i}", color="#ef4444", slot=i) for i in range(1, 61)}
    rows = [_crate(i, i, "voyage", "globe_trotter") for i in range(1, 61)]
    content, embeds = crates.build_round_message(rows, teams, STAGE, legendary_drawn=0, settings=make_settings())
    _assert_discord_limits(content, embeds)


async def test_announce_round_without_webhook_returns_at_once(monkeypatch: pytest.MonkeyPatch):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(crates.asyncio, "sleep", fake_sleep)
    assert await crates.announce_round(1, settings=make_settings(discord_webhook_url="")) is False
    assert slept == []


async def test_announce_round_once(session: Session, course, sent: list):
    crates.prepare_round(session, 1, now=NOW, rng=random.Random(4))
    _open_all(session, Always(0))
    assert await crates.announce_round(1, settings=make_settings()) is True
    assert len(sent) == 1 and sent[0][2].get("mention") is False
    content, embeds, _ = sent[0]
    assert "Les caisses de Genève sont ouvertes" in content and len(embeds[0]["description"].split("\n")) == 5
    session.expire_all()
    rows = session.exec(select(MalusCrate)).all()
    assert all(r.announced_at is not None for r in rows)
    assert await crates.announce_round(1, settings=make_settings()) is False  # déjà annoncé
    assert await crates.announce_round(2, settings=make_settings()) is False  # rien d'ouvert
    assert len(sent) == 1


async def test_announce_round_never_raises(session: Session, course, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(crates, "ANNOUNCE_DELAY_S", 0)
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(0))

    async def boom(*_args: Any, **_kwargs: Any) -> notifications.DiscordSendResult:
        raise RuntimeError("Discord en panne")

    monkeypatch.setattr(notifications, "post_discord", boom)
    assert await crates.announce_round(1, settings=make_settings()) is False

    async def refused(*_args: Any, **_kwargs: Any) -> notifications.DiscordSendResult:
        return notifications.DiscordSendResult(sent=False, status=500)

    monkeypatch.setattr(notifications, "post_discord", refused)
    assert await crates.announce_round(1, settings=make_settings()) is False
    session.expire_all()
    assert all(r.announced_at is None for r in session.exec(select(MalusCrate)).all())  # retentera plus tard
