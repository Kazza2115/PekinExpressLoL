"""Pages publiques de la course (format « race ») : pourquoi une partie compte ou non (fil des parties
et fiche joueur), page des règles (/regles), navigation (Règles, Roue, Caisse) et rendu `RaceUI` (node)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import Challenge, ChallengeStatus, Joker, Player, Queue, Stage, utcnow
from app.db.session import as_utc
from app.services import race
from tests.test_race_engine import add_stages, game, make_team

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("js") / "race_ui_harness.js"


def _challenge(session: Session) -> Challenge:
    session.expire_all()
    return session.exec(select(Challenge)).first()  # type: ignore[return-value]


def _ok(response, code: int = 200) -> dict:
    assert response.status_code == code, response.text
    return response.json()


@pytest.fixture
def race_games(client: TestClient, session: Session):
    """Étape 1 finie (hier), étape 2 en cours, étape 3 demain ; quota de 2 parties par duo et par étape.

    Rouge (Alice, Bob) : 2 parties comptées, 1 hors quota, Alice seule, une Flex à deux.
    Bleu (Chloé, David) : une partie l'un contre l'autre, une hors étape, un remake.
    Eve : sans duo.
    """
    now = utcnow().replace(microsecond=0)
    first = now - timedelta(days=1, hours=1)
    challenge = _challenge(session)
    challenge.format = race.FORMAT_RACE
    challenge.status = ChallengeStatus.RUNNING
    challenge.games_per_day = 2
    stages = add_stages(session, 3, first=first)
    race.sync_challenge_window(challenge, stages)
    session.add(challenge)
    session.commit()
    _rouge, (alice, bob) = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    _bleu, (chloe, david) = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    eve = Player(display_name="Eve", puuid="puuid-Eve", linked_at=now)
    session.add(eve)
    session.commit()
    session.refresh(eve)
    game(session, "EUW1_1", [alice, bob], first + timedelta(minutes=30))
    game(session, "EUW1_2", [alice, bob], first + timedelta(minutes=60))
    game(session, "EUW1_3", [alice, bob], first + timedelta(minutes=90))  # 3e : hors quota
    game(session, "EUW1_4", [alice], first + timedelta(minutes=120))  # seule
    game(session, "EUW1_5", [alice, bob], first + timedelta(minutes=150), queue=Queue.FLEX)
    game(session, "EUW1_6", [chloe, david], first + timedelta(minutes=40), sides=[100, 200])  # adversaires
    game(session, "EUW1_7", [chloe, david], first + timedelta(hours=12))  # entre deux étapes
    game(session, "EUW1_8", [chloe, david], now - timedelta(minutes=10), remake=True)
    game(session, "EUW1_9", [eve], first + timedelta(minutes=45))  # sans duo
    return {"alice": alice, "bob": bob, "chloe": chloe, "david": david, "eve": eve}


def _feed_flags(client: TestClient) -> dict[tuple[str, str], dict]:
    items = _ok(client.get("/api/feed?limit=100"))["items"]
    return {(item["display_name"], item["match_id"]): item for item in items}


def test_feed_says_why_a_game_does_not_count_in_race_format(client: TestClient, race_games: dict):
    items = _feed_flags(client)
    counted = items[("Alice", "EUW1_1")]["race"]
    assert counted == {
        "counted": True, "stage": 1, "city": "Genève", "reason": None, "label": "Étape 1 · Genève",
        "detail": "Partie en duo comptée pour la course (étape 1, Genève).", "index": 1, "limit": 2,
    }
    assert items[("Bob", "EUW1_2")]["race"]["counted"] is True
    assert items[("Bob", "EUW1_2")]["race"]["index"] == 2  # 2e partie comptée du duo dans l'étape
    over = items[("Bob", "EUW1_3")]
    assert over["over_quota"] is True
    assert (over["race"]["reason"], over["race"]["label"], over["race"]["stage"]) == ("over_quota", "hors quota", 1)
    assert "Au-delà des 2 parties comptées par duo pour l'étape 1 (Genève)" in over["race"]["detail"]
    solo = items[("Alice", "EUW1_4")]["race"]
    assert (solo["reason"], solo["label"], solo["counted"], solo["stage"]) == ("solo", "partie en solo", False, 1)
    assert solo["detail"] == "Toujours en duo : Alice a joué sans Bob, la partie ne compte pas."
    flex = items[("Bob", "EUW1_5")]["race"]
    assert (flex["reason"], flex["label"]) == ("queue", "partie en Flex")
    versus = items[("Chloé", "EUW1_6")]["race"]
    assert versus["reason"] == "versus" and "Chloé et David" in versus["detail"]
    off = items[("David", "EUW1_7")]["race"]
    assert (off["reason"], off["label"], off["stage"], off["city"]) == ("off_stage", "hors étape", None, None)
    alone = items[("Eve", "EUW1_9")]["race"]
    assert (alone["reason"], alone["label"]) == ("no_duo", "sans duo")
    assert ("Chloé", "EUW1_8") not in items  # remakes : jamais dans le fil


def test_player_matches_carry_the_race_flags(client: TestClient, race_games: dict, session: Session):
    alice = race_games["alice"]
    matches = {m["match_id"]: m for m in _ok(client.get(f"/api/players/{alice.id}"))["matches"]}
    assert [matches[k]["race"]["counted"] for k in ("EUW1_1", "EUW1_2")] == [True, True]
    assert matches["EUW1_3"]["race"]["reason"] == "over_quota" and matches["EUW1_3"]["over_quota"] is True
    assert matches["EUW1_4"]["race"]["reason"] == "solo"
    assert matches["EUW1_5"]["race"]["reason"] == "queue"
    chloe = race_games["chloe"]
    remake = {m["match_id"]: m for m in _ok(client.get(f"/api/players/{chloe.id}"))["matches"]}["EUW1_8"]
    assert remake["is_remake"] is True and remake["race"]["reason"] == "remake" and remake["race"]["stage"] == 2
    # Bob désactivé en cours de course : il reste membre du duo, leurs parties ensemble comptent toujours
    bob = session.get(Player, race_games["bob"].id)
    bob.active = False
    session.add(bob)
    session.commit()
    bench = {m["match_id"]: m for m in _ok(client.get(f"/api/players/{bob.id}"))["matches"]}
    assert bench["EUW1_1"]["race"]["counted"] is True
    # Bob retiré du duo : Alice se retrouve sans duo complet
    bob.team_id = None
    session.add(bob)
    session.commit()
    assert _feed_flags(client)[("Alice", "EUW1_1")]["race"]["reason"] == "no_duo"


def test_classic_format_keeps_the_payload_unchanged(client: TestClient, session: Session):
    """Format « classic » : aucun champ `race` dans le fil ni dans la fiche (comportement de la v1)."""
    challenge = _challenge(session)
    assert challenge.format != race.FORMAT_RACE
    _team, (alice, bob) = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    game(session, "EUW1_1", [alice, bob], utcnow() - timedelta(minutes=5))
    items = _ok(client.get("/api/feed"))["items"]
    assert items and all("race" not in item for item in items)
    assert {"over_quota", "outside_window"} <= set(items[0])
    matches = _ok(client.get(f"/api/players/{alice.id}"))["matches"]
    assert matches and all("race" not in m for m in matches)


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #


def test_regles_page_embeds_the_catalogues(client: TestClient):
    response = client.get("/regles")
    assert response.status_code == 200
    html = response.text
    assert 'data-page="regles"' in html
    for asset in ("/static/js/race-ui.js", "/static/js/regles.js", "/static/css/race.css"):
        assert asset in html, asset
        assert client.get(asset).status_code == 200, asset
    raw = re.search(r'<script type="application/json" id="regles-catalogue">(.*?)</script>', html, re.S)
    assert raw is not None
    catalogue = json.loads(raw.group(1))
    assert len(catalogue["missions"]) == 8 and len(catalogue["monuments"]) == 5
    assert catalogue["monuments"][0]["key"] == "jet" and catalogue["monuments"][0]["city"] == "Genève"
    assert (catalogue["default_start"], catalogue["default_end"], catalogue["provisional_minutes"]) == ("18:00", "00:00", 30)
    # Le lien de la page courante est marqué dans la navigation
    assert re.search(r'<a href="/regles" class="active" aria-current="page">Règles</a>', html)


@pytest.mark.parametrize(
    "path", ["/", "/duos", "/dashboard", "/rankings", "/palmares", "/regles", "/roue", "/caisse", "/admin"]
)
def test_navigation_links_rules_and_wheel(client: TestClient, path: str):
    html = client.get(path).text
    nav = html[html.index('<nav class="nav-links"') : html.index("</nav>")]
    assert [m for m in re.findall(r'href="([^"]+)"', nav)] == [
        "/", "/duos", "/dashboard", "/rankings", "/palmares", "/regles", "/roue", "/caisse", "/admin"]
    assert "/static/css/race.css" in html


def test_dashboard_and_home_load_the_race_ui(client: TestClient):
    dashboard = client.get("/dashboard").text
    assert 'id="race-top"' in dashboard and "/static/js/race-ui.js" in dashboard
    assert dashboard.index("/static/js/race-ui.js") < dashboard.index("/static/js/dashboard.js")
    assert re.search(r'data-format="(classic|race)"', dashboard)
    home = client.get("/").text
    assert 'id="race-banner"' in home and "/static/js/race-ui.js" in home
    assert home.index("/static/js/race-ui.js") < home.index("/static/js/home.js")


def test_home_hero_label_follows_the_format(client: TestClient, admin_headers: dict):
    _ok(client.patch("/api/admin/race", json={"format": "classic"}, headers=admin_headers))
    classic = client.get("/").text
    assert "games par jour max" in classic and 'id="pe-home"' not in classic
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    home = client.get("/").text
    # Format « race » : la page de présentation de l'édition (#pe-home), titrée par la route
    assert 'id="pe-home"' in home and "games par jour max" not in home
    assert re.search(r'<h1 class="rg-title" id="hero-name">La course (de .+ à .+|par étapes)</h1>', home)
    assert "parties par duo et par étape" in home
    assert 'data-format="race"' in client.get("/dashboard").text


# --------------------------------------------------------------------------- #
# Rendu RaceUI (node) : valeurs échappées, carte, classements
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_race_ui_renders_and_escapes_everything(client: TestClient, race_games: dict, session: Session):
    payload = _ok(client.get("/api/race"))
    # Noms hostiles : tout doit ressortir échappé
    evil = '<img src=x onerror="alert(1)">'
    for stage in payload["stages"]:
        stage["city"] = f"{stage['city']}{evil}"
        stage["landmark"] = evil
        if stage["mission"]:
            stage["mission"]["description"] = evil
        for result in stage["results"]:
            result["name"] = evil
            result["color"] = '"><script>alert(1)</script>'
    for standing in payload["standings"]:
        standing["name"] = evil
        for player in standing["players"]:
            player["display_name"] = evil
    result = subprocess.run(
        [NODE, str(HARNESS), str(STATIC / "js" / "race-ui.js")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    for name, html in out.items():
        assert "<img" not in html and "<script" not in html, name
    # Carte : 3 villes, la 2e (en cours) pulse, tracé fait jusqu'à elle, pointillés ensuite
    svg = out["map"]
    assert svg.startswith("<svg") and svg.count('class="rm-city"') == 3
    assert svg.count("rm-pulse") == 1 and svg.count("rm-seg is-done") == 1 and svg.count("rm-seg is-todo") == 1
    assert "Duo Rouge" not in out["list"]  # vainqueur de l'étape 1 : nom (hostile) échappé
    # Carte de l'étape : l'étape en cours, classement d'étape et points
    assert "Étape en cours" in out["stage"] and "Classement de l’étape · en direct" in out["stage"]
    # Classement général : une colonne par ville + total
    assert out["standings"].count('class="center rs-city-col') == 3
    assert "Barème d’une étape" in out["points"] and "1er · 10 pts" in out["points"]


def test_race_flags_limit_includes_the_duo_joker(client: TestClient, race_games: dict, session: Session):
    alice = race_games["alice"]
    stage1 = session.exec(select(Stage).where(Stage.number == 1)).one()
    start = as_utc(stage1.starts_at)
    # Joker de Rouge activé pendant l'étape 1, avant sa 3e partie : 1 partie en plus → elle compte
    session.add(Joker(team_id=alice.team_id, day=start.astimezone(race.get_settings().tz).strftime("%Y-%m-%d"),
                      activated_at=start + timedelta(minutes=70), extra_games=1))
    session.commit()
    matches = {m["match_id"]: m for m in _ok(client.get(f"/api/players/{alice.id}"))["matches"]}
    assert matches["EUW1_3"]["race"]["counted"] is True and matches["EUW1_3"]["race"]["limit"] == 3
    assert matches["EUW1_3"]["race"]["index"] == 3
    # Chloé (Bleu, sans joker) : quota normal
    chloe = {m["match_id"]: m for m in _ok(client.get(f"/api/players/{race_games['chloe'].id}"))["matches"]}
    assert chloe["EUW1_6"]["race"]["limit"] == 2
