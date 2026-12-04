"""Palmarès d'une course par étapes (format « race ») : message Discord (podium aux points,
vainqueurs d'étape, monuments) dans les limites de Discord, et page `/palmares`."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.services import notifications
from app.services.notifications import build_palmares_message
from tests.test_discord_embeds import make_settings
from tests.test_race_api import live_race  # noqa: F401 — fixture partagée

DISCORD_TOTAL = 6000
DESCRIPTION_LIMIT = 4096


def _check_discord_limits(content: str, embeds: list[dict[str, Any]]) -> None:
    assert len(content) <= notifications.DISCORD_MAX_LENGTH
    assert 1 <= len(embeds) <= notifications.MAX_EMBEDS
    assert sum(notifications._embed_size(e) for e in embeds) <= DISCORD_TOTAL  # noqa: SLF001
    assert all(len(e["description"]) <= DESCRIPTION_LIMIT for e in embeds)
    assert all(len(e["title"]) <= 256 for e in embeds)
    # Discord n'affiche qu'une carte par URL identique : seule la première a un lien
    assert embeds[0]["url"].endswith("/palmares") and all("url" not in e for e in embeds[1:])
    assert embeds[-1]["description"].endswith("/palmares)")
    assert "Victoires et exploits de chacun" in embeds[-1]["description"]


def _team(name: str, points: int, won: int, lp: int, players: tuple[str, ...] = ("A", "B")) -> dict[str, Any]:
    return {
        "name": name,
        "color": "#ef4444",
        "points": points,
        "stages_won": won,
        "race_lp": lp,
        "lp_net": lp,
        "wins": 3,
        "losses": 2,
        "players": [{"display_name": p} for p in players],
    }


def _race_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "format": "race",
        "edition_label": "2e édition",
        "name": "Pékin Express LoL",
        "final": True,
        "podium": [
            _team("Duo Bleu", 42, 2, 120, ("Alice", "Bob")),
            _team("Duo Rouge", 30, 1, -15),
            _team("Duo Vert", 12, 0, 0),
        ],
        "team_trophies": [],
        "trophies": [
            {"icon": "👑", "title": "MVP du challenge", "category": "gloire",
             "winners": [{"display_name": "Alice", "label": "+80 LP nets"}]},
            {"icon": "🪦", "title": "Lanterne rouge", "category": "honte",
             "winners": [{"display_name": "Bob", "label": "−40 LP nets"}]},
        ],
        "stages": [
            {"number": 1, "city": "Genève", "status": "final",
             "winner": {"name": "Duo Bleu", "points": 20, "lp": 60}},
            {"number": 2, "city": "Lyon", "status": "final", "winner": None},
            {"number": 3, "city": "Paris", "status": "upcoming", "winner": None},
        ],
        "monuments": [
            {"number": 1, "city": "Genève", "landmark": "Jet d'eau", "title": "Le Jet qui ne retombe pas",
             "status": "conquered", "conquered": [{"name": "Duo Bleu", "detail": "Alice : 3 victoires"}]},
            {"number": 2, "city": "Lyon", "landmark": "Basilique de Fourvière", "title": "Le Miracle de Fourvière",
             "status": "unconquered", "conquered": []},
            {"number": 3, "city": "Paris", "landmark": "Tour Eiffel", "title": "Les 4 piliers",
             "status": "upcoming", "conquered": []},
        ],
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------- #
# Message Discord
# --------------------------------------------------------------------------- #


def test_race_palmares_message_shows_points_stage_winners_and_monuments():
    content, embeds = build_palmares_message(_race_payload(), settings=make_settings())
    assert content == "🏆 **Palmarès de la 2e édition** du Pékin Express LoL : bravo à **Duo Bleu** (Alice & Bob) !"
    podium = embeds[0]["description"].split("\n")
    assert podium[:3] == [
        "🥇 **Duo Bleu** — Alice & Bob · **42 pts** · 2 étapes gagnées · +120 LP",
        "🥈 **Duo Rouge** — A & B · **30 pts** · 1 étape gagnée · −15 LP",
        "🥉 **Duo Vert** — A & B · **12 pts** · ±0 LP",
    ]
    assert "LP nets" not in embeds[0]["description"]  # pas de LP nets au podium d'une course
    stages = next(e for e in embeds if e["title"].startswith("🗺️"))
    assert stages["description"].split("\n") == [
        "🏁 **1 · Genève** — **Duo Bleu** · 20 pts",
        "🏁 **2 · Lyon** — personne n'a joué",
        "",
        "🏛️ **Jet d'eau** (Genève) — conquis par **Duo Bleu**",
        "🏛️ **Basilique de Fourvière** (Lyon) — invaincu",
    ]  # étape 3 à venir : ni vainqueur ni monument
    assert [e["title"] for e in embeds] == [
        "🏆 Les vainqueurs · 2e édition", "🗺️ Les étapes et les monuments", "🎖️ Trophées individuels",
        "🤡 Trophées de la honte",
    ]
    assert embeds[-1]["footer"] == {"text": notifications.FOOTER_TEXT}
    _check_discord_limits(content, embeds)


def test_race_palmares_message_during_a_live_stage():
    stages = [
        {"number": 1, "city": "Genève", "status": "final", "winner": {"name": "Duo Bleu", "points": 20}},
        {"number": 2, "city": "Lyon", "status": "live", "winner": {"name": "Duo Rouge", "points": 1}},
    ]
    monuments = [
        {"number": 2, "city": "Lyon", "landmark": "Basilique de Fourvière", "status": "unconquered", "conquered": []},
    ]
    content, embeds = build_palmares_message(
        _race_payload(final=False, stages=stages, monuments=monuments), settings=make_settings()
    )
    assert content.startswith("🏆 **Palmarès provisoire (2e édition, challenge en cours)**")
    lines = embeds[1]["description"].split("\n")
    assert lines[1] == "🏁 **2 · Lyon** — en tête : **Duo Rouge** · 1 pt *(en cours)*"
    assert lines[-1] == "🏛️ **Basilique de Fourvière** (Lyon) — pas encore conquis"
    _check_discord_limits(content, embeds)


def test_shared_monument_and_no_stage_started():
    shared = [{"number": 1, "city": "Genève", "landmark": "Jet d'eau", "status": "conquered",
               "conquered": [{"name": "Duo Bleu"}, {"name": "Duo Rouge"}]}]
    stages = [{"number": 1, "city": "Genève", "status": "final", "winner": {"name": "Duo Bleu", "points": 10}}]
    _content, embeds = build_palmares_message(_race_payload(stages=stages, monuments=shared), settings=make_settings())
    assert embeds[1]["description"].endswith("🏛️ **Jet d'eau** (Genève) — conquis par **Duo Bleu** & **Duo Rouge**")

    upcoming = [{"number": 1, "city": "Genève", "status": "upcoming", "winner": None}]
    content, embeds = build_palmares_message(
        _race_payload(stages=upcoming, monuments=[], podium=[], trophies=[]), settings=make_settings()
    )
    assert [e["title"] for e in embeds] == ["🏆 Les vainqueurs · 2e édition", "🎖️ Trophées individuels"]
    assert embeds[0]["description"] == "Pas encore de duo classé."
    assert embeds[1]["description"].startswith("Aucun trophée décerné.")
    _check_discord_limits(content, embeds)


def test_huge_race_palmares_still_fits_discord():
    long = "Nom de duo vraiment très très long " * 2
    stages = [
        {"number": n, "city": f"Ville numéro {n} avec un nom à rallonge", "status": "final",
         "winner": {"name": f"{long}{n}", "points": 20}}
        for n in range(1, 21)
    ]
    monuments = [
        {"number": n, "city": f"Ville {n}", "landmark": f"Monument très célèbre numéro {n} de la ville",
         "status": "conquered", "conquered": [{"name": f"{long}{n}"}, {"name": f"{long}{n + 1}"}]}
        for n in range(1, 21)
    ]
    trophies = [
        {"icon": "🏅", "title": f"Trophée {i} au titre interminable", "category": "honte" if i % 4 == 0 else "gloire",
         "winners": [{"display_name": f"Joueur {i}-{j} au pseudo long", "label": f"label différent {j} " * 4}
                     for j in range(4)]}
        for i in range(40)
    ]
    podium = [_team(f"{long}{i}", 100 - i, 3, 250, (f"{long}a", f"{long}b")) for i in range(3)]
    content, embeds = build_palmares_message(
        _race_payload(stages=stages, monuments=monuments, trophies=trophies, podium=podium), settings=make_settings()
    )
    _check_discord_limits(content, embeds)
    assert embeds[0]["description"].count("\n") == 2  # le podium n'est jamais coupé
    assert any(e["description"].split("\n")[-3:].count("…") for e in embeds[1:])  # des lignes ont sauté
    assert all("\n\n…" not in e["description"] for e in embeds)  # pas de ligne vide avant « … »


def test_classic_palmares_message_has_no_race_card():
    classic = _race_payload()
    for key in ("format", "stages", "monuments"):
        classic.pop(key)
    _content, embeds = build_palmares_message(classic, settings=make_settings())
    assert [e["title"] for e in embeds] == [
        "🏆 Les vainqueurs · 2e édition", "🎖️ Trophées individuels", "🤡 Trophées de la honte",
    ]
    assert embeds[0]["description"].startswith("🥇 **Duo Bleu** — Alice & Bob · **+120 LP** nets · 3 V / 2 D")


def test_race_palmares_message_from_the_api(client: TestClient, live_race: dict):  # noqa: F811
    current = client.get("/api/palmares").json()["current"]
    assert current["format"] == "race"
    content, embeds = build_palmares_message(current, settings=make_settings())
    winner = current["podium"][0]
    mates = " & ".join(p["display_name"] for p in winner["players"])
    assert content.startswith("🏆 **Palmarès provisoire (1re édition, challenge en cours)**")
    assert embeds[0]["description"].startswith(f"🥇 **Duo Bleu** — {mates} · **20 pts** · 1 étape gagnée · +60 LP")
    stages = embeds[1]["description"].split("\n")
    assert stages[0] == "🏁 **1 · Genève** — **Duo Bleu** · 20 pts"
    assert stages[1].startswith("🏁 **2 · Lyon** — en tête : **Duo Rouge** · ") and stages[1].endswith("*(en cours)*")
    assert not any("Paris" in line for line in stages)  # étape 3 à venir
    assert "🏛️ **Jet d'eau** (Genève) — conquis par **Duo Bleu**" in stages
    assert "🏛️ **Basilique de Fourvière** (Lyon) — pas encore conquis" in stages
    _check_discord_limits(content, embeds)


# --------------------------------------------------------------------------- #
# Page
# --------------------------------------------------------------------------- #


def test_palmares_page_loads_its_assets(client: TestClient):
    page = client.get("/palmares")
    assert page.status_code == 200
    assert "/static/js/palmares.js" in page.text and "/static/css/palmares.css" in page.text
