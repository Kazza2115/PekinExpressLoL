"""API de la roue des duos : `/api/wheel` (public), `/api/admin/draft`, `/api/admin/wheel/*`,
mot de passe organisateur, page `/roue` et annonce Discord à la validation."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import Challenge, ChallengeStatus, Player, RankSnapshot, Team, utcnow
from app.services import notifications

ADMIN_ROUTES = [
    ("get", "/api/admin/draft", None),
    ("get", "/api/admin/wheel/status", None),
    ("put", "/api/admin/draft/1", {"ban_player_id": None, "pref_player_id": None}),
    ("post", "/api/admin/wheel/start", {}),
    ("post", "/api/admin/wheel/spin", {}),
    ("post", "/api/admin/wheel/finish", {}),
    ("post", "/api/admin/wheel/cancel", {}),
]


def seed(engine, count: int = 4, tiers: dict[int, str] | None = None) -> list[int]:
    """Challenge + `count` joueurs liés (« P1 »…) ; renvoie leurs ids."""
    with Session(engine) as session:
        if session.exec(select(Challenge)).first() is None:
            session.add(Challenge(status=ChallengeStatus.REGISTRATION))
        players = [
            Player(display_name=f"P{i}", game_name=f"P{i}", tag_line="EUW", puuid=f"pu-{i}", linked_at=utcnow())
            for i in range(1, count + 1)
        ]
        session.add_all(players)
        session.commit()
        ids = [p.id for p in players]
        for index, tier in (tiers or {}).items():
            session.add(RankSnapshot(player_id=ids[index - 1], tier=tier, rank="I", lp=10))
        session.commit()
    return ids


@pytest.fixture()
def discord_calls(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_send(content: str = "", *, embeds=None, mention: bool = True, settings=None, client=None) -> bool:
        calls.append({"content": content, "embeds": embeds or [], "mention": mention})
        return True

    monkeypatch.setattr(notifications, "send_discord", fake_send)
    return calls


def put_choice(client: TestClient, headers: dict, player_id: int, ban: int | None = None, pref: int | None = None):
    return client.put(f"/api/admin/draft/{player_id}", json={"ban_player_id": ban, "pref_player_id": pref}, headers=headers)


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_require_the_password(client: TestClient, method: str, path: str, body: Any) -> None:
    kwargs = {"json": body} if body is not None else {}
    assert getattr(client, method)(path, **kwargs).status_code == 401
    wrong = getattr(client, method)(path, headers={"X-Admin-Password": "faux"}, **kwargs)
    assert wrong.status_code == 401


def test_public_wheel_is_open_to_everyone(client: TestClient, engine) -> None:
    ids = seed(engine, 4)
    data = client.get("/api/wheel").json()
    assert data["status"] == "idle"
    assert [p["player_id"] for p in data["players"]] == ids
    assert data["weights"] == {"base": 1.0, "one_way": 1.3, "mutual": 1.6, "ban_one_way": 0.25, "ban_mutual": 0.1}


def test_roue_page(client: TestClient) -> None:
    response = client.get("/roue")
    assert response.status_code == 200
    html = response.text
    assert 'data-page="roue"' in html
    assert "/static/js/roue.js" in html and "/static/css/roue.css" in html
    for label in ("Lancer la roue", "Tourner", "Valider les duos", "Annuler", "roue-gate"):
        assert label in html
    assert client.get("/static/js/roue.js").status_code == 200
    assert client.get("/static/css/roue.css").status_code == 200


def test_draft_put_and_validation(client: TestClient, engine, admin_headers) -> None:
    a, b, c, d = seed(engine, 4)
    response = put_choice(client, admin_headers, a, ban=b, pref=c)
    assert response.status_code == 200
    rows = {r["player_id"]: r for r in response.json()["players"]}
    assert (rows[a]["ban_player_id"], rows[a]["pref_player_id"]) == (b, c)
    assert client.get("/api/admin/draft", headers=admin_headers).json()["players"][0]["ban_player_id"] == b

    assert put_choice(client, admin_headers, a, ban=a).status_code == 400
    assert put_choice(client, admin_headers, a, pref=a).status_code == 400
    bad = put_choice(client, admin_headers, a, ban=c, pref=c)
    assert bad.status_code == 400 and bad.json()["detail"] == "La préférence ne peut pas être aussi le ban."
    assert put_choice(client, admin_headers, a, ban=9999).status_code == 400
    assert put_choice(client, admin_headers, 9999, ban=a).status_code == 404
    assert put_choice(client, admin_headers, a, ban=0).status_code == 422
    assert client.put("/api/admin/draft/0", json={}, headers=admin_headers).status_code == 422
    # Corps vide : les deux choix sont effacés
    cleared = client.put(f"/api/admin/draft/{a}", json={}, headers=admin_headers).json()
    row = next(r for r in cleared["players"] if r["player_id"] == a)
    assert row["ban_player_id"] is None and row["pref_player_id"] is None


def public_json(data: dict) -> str:
    """JSON public sans `weights` (les facteurs de la règle, publics : « ban_one_way »…)."""
    return json.dumps({key: value for key, value in data.items() if key != "weights"})


def test_full_wheel_flow(client: TestClient, engine, admin_headers, discord_calls) -> None:
    # Écart de rang : A ne peut aller qu'avec C, B qu'avec D (les bans, eux, n'interdisent rien)
    a, b, c, d = seed(engine, 4, tiers={1: "IRON", 2: "DIAMOND", 3: "BRONZE", 4: "MASTER"})
    put_choice(client, admin_headers, a, ban=b, pref=c)
    put_choice(client, admin_headers, c, ban=b, pref=a)
    put_choice(client, admin_headers, d, ban=b)

    start = client.post("/api/admin/wheel/start", headers=admin_headers)
    assert start.status_code == 200
    assert start.json()["status"] == "spinning"
    assert client.post("/api/admin/wheel/start", headers=admin_headers).status_code == 409
    # Choix figés pendant la roue
    assert put_choice(client, admin_headers, b, pref=a).status_code == 409
    assert client.get("/api/admin/draft", headers=admin_headers).json()["locked"] is True
    assert client.post("/api/admin/wheel/finish", headers=admin_headers).status_code == 409
    # Le tirage instantané est refusé pendant la roue
    assert client.post("/api/admin/draw", headers=admin_headers).status_code == 400

    spins = []
    while client.get("/api/wheel").json()["remaining"]:
        index = client.get("/api/wheel").json()["next"]["index"]
        spin = client.post("/api/admin/wheel/spin", json={"index": index}, headers=admin_headers)
        assert spin.status_code == 200
        spins.append(spin.json())
        public = public_json(client.get("/api/wheel").json())
        assert "ban" not in public and "pref" not in public
    assert client.post("/api/admin/wheel/spin", json={}, headers=admin_headers).status_code == 409
    assert len(spins) == 2
    pairs = {frozenset(s["pairs"][-1]["player_ids"]) for s in spins}
    assert pairs == {frozenset((a, c)), frozenset((b, d))}

    finish = client.post("/api/admin/wheel/finish", headers=admin_headers)
    assert finish.status_code == 200
    data = finish.json()
    assert {frozenset(t["player_ids"]) for t in data["teams"]} == pairs
    assert data["wheel"]["status"] == "done"
    assert [e["kind"] for e in data["reveal"]["entries"]] == ["mutual"]
    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "drawn"
    assert len(state["teams"]) == 2
    public = client.get("/api/wheel").json()
    assert public["reveal"] == data["reveal"]
    # Duos validés : les bans sont révélés, dans `reveal` seulement
    assert "ban" not in public_json({k: v for k, v in public.items() if k != "reveal"})
    assert public["reveal"]["summary"]["bans"] >= 1
    # D avait banni B, qui sont ensemble : l'organisateur seul le voit
    draft = client.get("/api/admin/draft", headers=admin_headers).json()
    assert [x["text"] for x in draft["bans_braved"]] == ["🎲 Ban bravé : P2 et P4 sont ensemble (P4 avait banni P2)"]
    assert "bravé" not in json.dumps(public, ensure_ascii=False) and "bravé" not in json.dumps(data, ensure_ascii=False)

    # Discord : l'annonce habituelle des duos (avec mention) puis la révélation (sans 2e mention)
    assert len(discord_calls) == 2
    draw_msg, reveal_msg = discord_calls
    assert draw_msg["content"] == "🎡 **Les duos sont tirés !**" and draw_msg["mention"] is True
    assert draw_msg["embeds"][0]["title"] == "🎡 Les duos sont tirés !"
    assert reveal_msg["mention"] is False
    assert "💞" in reveal_msg["embeds"][0]["description"]
    assert all("bravé" not in json.dumps(call, ensure_ascii=False) for call in discord_calls)


def test_stale_spin_index_is_refused(client: TestClient, engine, admin_headers) -> None:
    seed(engine, 4)
    client.post("/api/admin/wheel/start", headers=admin_headers)
    assert client.post("/api/admin/wheel/spin", json={"index": 1}, headers=admin_headers).status_code == 200
    stale = client.post("/api/admin/wheel/spin", json={"index": 1}, headers=admin_headers)
    assert stale.status_code == 409
    assert "déjà été joué" in stale.json()["detail"]
    assert client.post("/api/admin/wheel/spin", json={"index": 0}, headers=admin_headers).status_code == 422


def test_cancel_endpoint(client: TestClient, engine, admin_headers) -> None:
    seed(engine, 4)
    assert client.post("/api/admin/wheel/cancel", headers=admin_headers).status_code == 409
    client.post("/api/admin/wheel/start", headers=admin_headers)
    client.post("/api/admin/wheel/spin", headers=admin_headers)
    cancelled = client.post("/api/admin/wheel/cancel", headers=admin_headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "idle"
    with Session(engine) as session:
        assert session.exec(select(Team)).all() == []


def test_start_without_full_pairing_names_blocked_players(client: TestClient, engine, admin_headers) -> None:
    seed(engine, 4, tiers={1: "IRON", 2: "MASTER", 3: "MASTER", 4: "MASTER"})
    draft = client.get("/api/admin/draft", headers=admin_headers).json()
    assert draft["feasibility"]["ok"] is False
    assert "P1 n'a aucun partenaire possible" in draft["feasibility"]["message"]
    response = client.post("/api/admin/wheel/start", headers=admin_headers)
    assert response.status_code == 400
    assert "P1 n'a aucun partenaire possible" in response.json()["detail"]


def test_start_needs_an_even_count(client: TestClient, engine, admin_headers) -> None:
    seed(engine, 3)
    response = client.post("/api/admin/wheel/start", headers=admin_headers)
    assert response.status_code == 400
    assert "nombre pair" in response.json()["detail"]


def test_instant_draw_follows_rank_gaps_not_bans(client: TestClient, engine, admin_headers) -> None:
    # A et B se sont bannis, mais l'écart de rang ne leur laisse personne d'autre : duo formé
    a, b, c, d = seed(engine, 4, tiers={1: "IRON", 2: "BRONZE", 3: "MASTER", 4: "MASTER"})
    put_choice(client, admin_headers, a, ban=b)
    put_choice(client, admin_headers, b, ban=a)
    for _ in range(5):
        response = client.post("/api/admin/draw", headers=admin_headers)
        assert response.status_code == 200
        assert {frozenset(t["player_ids"]) for t in response.json()["teams"]} == {frozenset((a, b)), frozenset((c, d))}
    braved = client.get("/api/admin/draft", headers=admin_headers).json()["bans_braved"]
    assert [x["text"] for x in braved] == ["🎲 Ban bravé : P1 et P2 sont ensemble (chacun avait banni l'autre)"]


def test_launch_status_and_public_wheel_hold_no_choice(client: TestClient, engine, admin_headers) -> None:
    """Volet secret fermé : `/api/admin/wheel/status` ; spectateurs : `/api/wheel`. Aucun des deux ne
    change quand on saisit des bans et des préférences."""
    ids = seed(engine, 6)
    status_before = client.get("/api/admin/wheel/status", headers=admin_headers).json()
    public_before = client.get("/api/wheel").json()
    assert status_before["start_problem"] is None and "players" not in status_before
    for index, pid in enumerate(ids):
        assert put_choice(client, admin_headers, pid, ban=ids[(index + 1) % 6], pref=ids[(index + 2) % 6]).status_code == 200
    assert client.get("/api/admin/wheel/status", headers=admin_headers).json() == status_before
    assert client.get("/api/wheel").json() == public_before
    started = client.post("/api/admin/wheel/start", headers=admin_headers).json()
    options = started["next"]["options"]
    assert len(options) == 5 and {o["share"] for o in options} == {0.2}  # parts égales, bannis compris
    status = client.get("/api/admin/wheel/status", headers=admin_headers).json()
    assert status["locked"] is True and status["start_problem"] == "La roue est déjà lancée."
    assert "ban_player_id" not in json.dumps(status) and "pref_player_id" not in json.dumps(status)


def test_unknown_api_path_still_404(client: TestClient) -> None:
    assert client.get("/api/wheel/nope").status_code == 404


def test_challenge_cannot_start_while_the_wheel_spins(client: TestClient, engine, admin_headers) -> None:
    seed(engine, 4)
    assert client.post("/api/admin/wheel/start", headers=admin_headers).status_code == 200
    refused = client.post("/api/admin/challenge/start", headers=admin_headers)
    assert refused.status_code == 409 and "roue est en cours" in refused.json()["detail"]
    with Session(engine) as session:
        assert session.exec(select(Challenge)).one().status == ChallengeStatus.REGISTRATION


def test_race_start_does_not_post_the_classic_rules(client: TestClient, engine, admin_headers, discord_calls) -> None:
    from datetime import timedelta

    ids = seed(engine, 2)
    with Session(engine) as session:
        challenge = session.exec(select(Challenge)).one()
        challenge.format = "race"
        challenge.start_at = utcnow() + timedelta(days=2)  # départ programmé : la v1 postait ses règles
        challenge.end_at = utcnow() + timedelta(days=3)
        session.add(challenge)
        team = Team(name="Duo Rouge", color="#ef4444", slot=1)
        session.add(team)
        session.commit()
        for pid in ids:
            player = session.get(Player, pid)
            player.team_id = team.id
            session.add(player)
        session.commit()
    started = client.post("/api/admin/challenge/start", headers=admin_headers)
    assert started.status_code == 200, started.text
    assert discord_calls == []  # le départ de chaque étape est annoncé à son heure
