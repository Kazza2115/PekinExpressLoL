"""Discord de la roue des duos : message de révélation (limites Discord, markdown échappé) et
annonce à la validation (draw + révélation, mention du rôle une seule fois, jamais d'exception)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.services import notifications, wheel
from app.services.draw import DrawResult
from app.services.wheel import Choice, build_reveal_message, compute_reveal, reveal_line_markdown
from tests.test_discord_embeds import ROLE_ID, WEBHOOK_URL, make_settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def recorder(seen: list[httpx.Request], status_code: int = 204) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status_code)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


NAMES = {1: "Alice", 2: "Bob", 3: "Chloé", 4: "Dan"}


def route_posts(monkeypatch, client: httpx.AsyncClient) -> None:
    """Les envois passent par `client` (MockTransport) au lieu du réseau."""
    original = notifications.post_discord

    async def post(content="", **kwargs):
        kwargs["client"] = client
        return await original(content, **kwargs)

    monkeypatch.setattr(notifications, "post_discord", post)


def sample_reveal() -> dict[str, Any]:
    return compute_reveal([(1, 2), (3, 4)], {1: Choice(pref=2), 2: Choice(pref=1), 3: Choice(ban=1, pref=1)}, NAMES)


def big_reveal(count: int = 40, name_len: int = 20) -> dict[str, Any]:
    """Beaucoup de joueurs aux pseudos longs : chacun veut le suivant (triangles et râteaux)."""
    ids = list(range(1, count + 1))
    names = {pid: (f"J{pid}_" + "x" * name_len)[:name_len] for pid in ids}
    pairs = [(ids[i], ids[i + 1]) for i in range(0, count, 2)]
    choices = {pid: Choice(pref=ids[(i + 3) % count]) for i, pid in enumerate(ids)}
    return compute_reveal(pairs, choices, names)


async def test_no_preference_no_message():
    assert build_reveal_message({"entries": [], "summary": {}}, settings=make_settings()) is None
    assert build_reveal_message(compute_reveal([(1, 2)], {}, NAMES), settings=make_settings()) is None


async def test_reveal_message_shape():
    content, embeds = build_reveal_message(sample_reveal(), settings=make_settings())
    assert content.startswith("💌 **La roue a parlé : place aux aveux !**")
    assert len(embeds) == 1
    embed = embeds[0]
    assert embed["title"] == "💌 Qui voulait qui ? 🚫 Qui a banni qui ?"
    assert embed["url"] == "http://localhost:8000/roue"
    assert embed["color"] == wheel.COLOR_REVEAL
    assert "secret" not in embed["footer"]["text"]
    description = embed["description"]
    # Alice et Bob exaucés, Chloé non ; les catégories vides ne sont pas listées
    assert description.splitlines()[0] == "**2/3** vœux exaucés · 💞 1 · 🙃 1"
    assert "💞 **Alice** et **Bob** se sont choisis" in description
    # Chloé voulait Alice : Alice voulait Bob (et l'a eu) → triangle ; son ban est révélé après
    assert "🙃 **Chloé** voulait **Alice**, qui voulait **Bob** (et l'a eu)… **Chloé** repart avec **Dan**." in description
    assert "**🚫 Les bans** · 1 révélé" in description
    assert description.index("Les bans") > description.index("Chloé** voulait")
    assert "🚫 **Chloé** avait banni **Alice** : ban respecté." in description


async def test_names_are_markdown_escaped():
    reveal = compute_reveal([(1, 2)], {1: Choice(pref=2)}, {1: "a*b_c", 2: "x|y`z~"})
    line = reveal_line_markdown(reveal["entries"][0])
    assert line == "💘 **a\\*b\\_c** voulait **x\\|y\\`z\\~** : vœu exaucé !"


async def test_reveal_message_respects_discord_limits():
    reveal = big_reveal(60, 20)
    content, embeds = build_reveal_message(reveal, settings=make_settings())
    assert len(content) <= notifications.DISCORD_MAX_LENGTH
    description = embeds[0]["description"]
    assert len(description) <= 4096
    assert description.endswith("révélations sur le site")
    assert sum(notifications._embed_size(e) for e in embeds) <= notifications.EMBEDS_TOTAL_LIMIT  # noqa: SLF001
    # Les lignes gardées sont entières (jamais coupées au milieu)
    kept = description.splitlines()[2:-1]
    assert all(line in {reveal_line_markdown(e) for e in reveal["entries"]} for line in kept)
    hidden = int(description.splitlines()[-1].split()[2])
    assert len(kept) + hidden == len(reveal["entries"])


async def test_small_reveal_is_complete():
    reveal = big_reveal(8, 12)
    description = build_reveal_message(reveal, settings=make_settings())[1][0]["description"]
    assert "sur le site" not in description
    assert len(description.splitlines()) == 2 + len(reveal["entries"])


async def test_fit_lines_edges():
    assert wheel._fit_lines(["a", "b"], 100) == "a\nb"  # noqa: SLF001
    assert wheel._fit_lines([], 10) == ""  # noqa: SLF001
    fitted = wheel._fit_lines(["x" * 30, "y" * 30, "z" * 30], 75)  # noqa: SLF001
    assert fitted.startswith("x" * 30) and fitted.endswith("2 autres révélations sur le site")
    assert len(fitted) <= 75
    one = wheel._fit_lines(["x" * 500], 100)  # noqa: SLF001
    assert len(one) <= 100


async def test_announce_wheel_done_posts_draw_then_reveal(monkeypatch):
    seen: list[httpx.Request] = []
    settings = make_settings(discord_role_id=ROLE_ID)
    result = DrawResult(order=[1, 2, 3, 4], teams=[
        {"id": 1, "name": "Duo Rouge", "color": "#ef4444", "slot": 1, "player_ids": [1, 2]},
        {"id": 2, "name": "Duo Bleu", "color": "#3b82f6", "slot": 2, "player_ids": [3, 4]},
    ])
    async with recorder(seen) as client:
        route_posts(monkeypatch, client)
        await wheel.announce_wheel_done(result, sample_reveal(), NAMES, settings=settings)
    assert [str(r.url) for r in seen] == [WEBHOOK_URL, WEBHOOK_URL]
    draw, reveal = (json.loads(r.content) for r in seen)
    assert draw["content"].startswith(f"<@&{ROLE_ID}> 🎡 **Les duos sont tirés !**")
    assert draw["allowed_mentions"] == {"parse": [], "roles": [ROLE_ID]}
    assert [f["value"] for f in draw["embeds"][0]["fields"]] == ["Alice & Bob", "Chloé & Dan"]
    assert not reveal["content"].startswith("<@&")
    assert reveal["allowed_mentions"] == {"parse": []}
    assert reveal["embeds"][0]["title"].startswith("💌 Qui voulait qui ?")


async def test_announce_without_preferences_posts_only_the_draw(monkeypatch):
    calls: list[str] = []

    async def fake_send(content="", **kwargs):
        calls.append(content)
        return True

    monkeypatch.setattr(notifications, "send_discord", fake_send)
    result = DrawResult(order=[1, 2], teams=[{"id": 1, "name": "Duo Rouge", "color": "#ef4444", "slot": 1, "player_ids": [1, 2]}])
    await wheel.announce_wheel_done(result, compute_reveal([(1, 2)], {}, NAMES), NAMES, settings=make_settings())
    assert calls == ["🎡 **Les duos sont tirés !**"]


async def test_announce_never_raises(monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("Discord en panne")

    monkeypatch.setattr(notifications, "send_discord", boom)
    result = DrawResult(order=[1, 2], teams=[{"id": 1, "name": "Duo Rouge", "color": "#ef4444", "slot": 1, "player_ids": [1, 2]}])
    await wheel.announce_wheel_done(result, sample_reveal(), NAMES, settings=make_settings())


async def test_webhook_error_is_not_fatal(monkeypatch):
    seen: list[httpx.Request] = []
    async with recorder(seen, status_code=500) as client:
        route_posts(monkeypatch, client)
        result = DrawResult(order=[1, 2], teams=[{"id": 1, "name": "Duo Rouge", "color": "#ef4444", "slot": 1, "player_ids": [1, 2]}])
        await wheel.announce_wheel_done(result, sample_reveal(), NAMES, settings=make_settings())
    assert len(seen) == 2  # la révélation part même si l'annonce des duos a échoué
