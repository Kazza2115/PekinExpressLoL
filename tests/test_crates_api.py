"""API des caisses (`/api/crates`, `/api/admin/crates/*`) : mot de passe, préparation, ouverture (garde
contre le double clic), registre des mains, annulation, réinitialisation, gardes des étapes,
migration et tâches de fond sans attente."""

from __future__ import annotations

import random
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from app.db import session as db_session
from app.db.models import MalusCrate, Team
from app.db.session import init_db
from app.events import bus
from app.services import crates, malus
from tests.test_race_api import _call, _ok, live_race  # noqa: F401 — décor partagé

ADMIN_ROUTES = (
    ("get", "/api/admin/crates", None),
    ("post", "/api/admin/crates/prepare", {"stage_number": 1}),
    ("post", "/api/admin/crates/open", {}),
    ("patch", "/api/admin/crates/1", {"status": "played"}),
    ("post", "/api/admin/crates/cancel", {"stage_number": 1}),
    ("post", "/api/admin/crates/trial", {"kind": "voyage"}),
)


class Always(random.Random):
    def __init__(self, value: int) -> None:
        super().__init__(11)
        self.value = value

    def randrange(self, *args, **kwargs) -> int:  # noqa: ARG002
        return self.value


@pytest.fixture
def no_announce(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Récapitulatifs Discord programmés par les routes (aucun envoi)."""
    calls: list[tuple[Any, ...]] = []

    async def record(*args: Any, **kwargs: Any) -> bool:
        calls.append((args, kwargs))
        return False

    monkeypatch.setattr(crates, "announce_round", record)
    return calls


def _rows(session: Session) -> list[MalusCrate]:
    session.expire_all()
    return list(session.exec(select(MalusCrate).order_by(MalusCrate.stage_number, MalusCrate.seq)).all())


def _prepare(client: TestClient, headers: dict, **body: Any) -> dict:
    return _ok(client.post("/api/admin/crates/prepare", json={"stage_number": 1, **body}, headers=headers))


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_require_the_password(client: TestClient, method: str, path: str, body: Any):
    assert _call(client, method, path, body).status_code == 401
    assert _call(client, method, path, body, {"X-Admin-Password": "faux"}).status_code == 401


def test_public_view_is_public_and_disabled_in_classic(client: TestClient):
    data = _ok(client.get("/api/crates"))
    assert data["enabled"] is False and data["round"] is None and data["teams"] == []
    assert data["rules"]["name"] == "La caisse Fret Express" and len(data["rules"]["kinds"]) == 3
    assert client.get("/api/crates/1").status_code == 404 and client.get("/api/crates/0").status_code == 422


def test_prepare_route(client: TestClient, session: Session, admin_headers: dict, live_race: dict):
    rouge, bleu = live_race["rouge"][0].id, live_race["bleu"][0].id
    admin = _ok(client.get("/api/admin/crates", headers=admin_headers))
    assert [s["number"] for s in admin["stages"]] == [1, 2]
    one, two = admin["stages"]
    assert one["can_prepare"] is True and one["default_last_team_id"] == rouge
    assert one["default_monument_team_ids"] == [bleu] and two["can_prepare"] is False and two["status"] == "live"
    data = _prepare(client, admin_headers)
    assert data["round"]["total"] == 3 and data["public"]["round"]["stage_number"] == 1
    kinds = sorted((r.team_id, r.kind, r.reason) for r in _rows(session))
    assert kinds == sorted([(bleu, "voyage", "played"), (rouge, "revanche", "last"), (bleu, "monument", "monument")])
    again = client.post("/api/admin/crates/prepare", json={"stage_number": 1}, headers=admin_headers)
    assert again.status_code == 409 and "déjà toutes là" in again.json()["detail"]
    # Corps invalides : 422
    for bad in ({"stage_number": 0}, {"stage_number": 1, "monument_team_ids": list(range(1, 14))},
                {"stage_number": 1, "last_team_id": 0}, {}):
        assert client.post("/api/admin/crates/prepare", json=bad, headers=admin_headers).status_code == 422, bad
    assert bus.recent(types={"crates_ready"})[-1]["data"]["total"] == 3


def test_prepare_refuses_a_provisional_stage_or_the_final_arrival(client: TestClient, admin_headers: dict, live_race):
    live = client.post("/api/admin/crates/prepare", json={"stage_number": 2}, headers=admin_headers)
    assert live.status_code == 400 and "pas encore définitive" in live.json()["detail"]
    final = client.post("/api/admin/crates/prepare", json={"stage_number": 3}, headers=admin_headers)
    assert final.status_code == 400 and final.json()["detail"] == "L'arrivée finale ne distribue pas de caisse."
    missing = client.post("/api/admin/crates/prepare", json={"stage_number": 9}, headers=admin_headers)
    assert missing.status_code == 404


def test_prepare_overrides_null_last_and_monument(client: TestClient, session: Session, admin_headers: dict, live_race):
    rouge, vert = live_race["rouge"][0].id, live_race["vert"][0].id
    data = _prepare(client, admin_headers, last_team_id=None, monument_team_ids=[rouge])
    assert data["round"]["total"] == 3
    assert {(r.team_id, r.kind) for r in _rows(session) if r.team_id == rouge} == {(rouge, "voyage"), (rouge, "monument")}
    not_played = client.post("/api/admin/crates/cancel", json={"stage_number": 1}, headers=admin_headers)
    assert not_played.status_code == 200
    bad = client.post("/api/admin/crates/prepare", json={"stage_number": 1, "last_team_id": vert}, headers=admin_headers)
    assert bad.status_code == 400 and bad.json()["detail"] == "Duo Vert n'a pas joué l'étape 1."
    unknown = client.post("/api/admin/crates/prepare", json={"stage_number": 1, "monument_team_ids": [999]},
                          headers=admin_headers)
    assert unknown.status_code == 404


def test_open_route_and_double_click(
    client: TestClient, session: Session, admin_headers: dict, live_race, no_announce: list
):
    data = _prepare(client, admin_headers)
    first = data["round"]["next"]["id"]
    opened = _ok(client.post("/api/admin/crates/open", json={"crate_id": first}, headers=admin_headers))
    crate = opened["crate"]
    assert crate["id"] == first and crate["number"] == 1 and crate["status"] == "in_hand"
    assert len(crate["reel"]) == 64 and crate["reel"][56] == crate["card_key"] and crate["win_index"] == 56
    assert malus.get_card(crate["card_key"]).rarity == crate["rarity"]
    assert opened["hand"]["limit"] == 2 and opened["legendary"]["max"] == 3 and opened["round"]["opened"] == 1
    # Double clic (ou second onglet) : le même corps renvoyé → 409, une seule caisse ouverte
    again = client.post("/api/admin/crates/open", json={"crate_id": first}, headers=admin_headers)
    assert again.status_code == 409 and again.json()["detail"] == crates.ALREADY_OPENED
    assert sum(1 for r in _rows(session) if r.status != "sealed") == 1
    event = bus.recent(types={"crate_opened"})[-1]["data"]
    assert event["crate"]["id"] == first and event["crate"]["reel"][56] == event["crate"]["card_key"]
    assert no_announce == []  # la tournée n'est pas finie
    # Sans corps : la suivante ; la dernière ouverture programme le récapitulatif Discord
    _ok(client.post("/api/admin/crates/open", headers=admin_headers))
    last = _ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))
    assert last["round"]["next"] is None and last["round"]["opened"] == 3
    assert no_announce == [((1,), {})]
    nothing = client.post("/api/admin/crates/open", json={}, headers=admin_headers)
    assert nothing.status_code == 409 and nothing.json()["detail"] == "Aucune caisse à ouvrir."
    # « Revoir » : la caisse ouverte avec son tapis, publique
    replay = _ok(client.get(f"/api/crates/{first}"))
    assert replay["reel"] == crate["reel"] and replay["stop_offset"] == crate["stop_offset"]


def test_open_outside_a_running_race_is_refused(client: TestClient, admin_headers: dict):
    response = client.post("/api/admin/crates/open", json={}, headers=admin_headers)
    assert response.status_code == 400 and response.json()["detail"] == crates.NOT_RACE


def test_patch_route(
    client: TestClient, session: Session, admin_headers: dict, live_race, monkeypatch: pytest.MonkeyPatch,
    no_announce: list,
):
    bleu, rouge = live_race["bleu"][0].id, live_race["rouge"][0].id
    monkeypatch.setattr(crates, "_SYSTEM_RNG", Always(99))  # toujours légendaire quand elle est ouverte
    _prepare(client, admin_headers)
    sealed = _rows(session)[-1].id
    payloads = [_ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers)) for _ in range(2)]
    standings = _ok(client.get("/api/race"))["standings"]
    assert standings[0]["team_id"] == bleu  # Bleu est 1er du général
    legendary = next(p["crate"] for p in payloads if p["crate"]["team"]["team_id"] == bleu)
    assert legendary["rarity"] == malus.RARITY_LEGENDARY
    # Le 1er du général joue sa légendaire : aucun contrôle de classement
    played = _ok(client.patch(f"/api/admin/crates/{legendary['id']}", json={
        "status": "played", "target_team_id": rouge, "played_stage": 2}, headers=admin_headers))
    assert played["crate"]["status"] == "played" and played["crate"]["target_team_id"] == rouge
    assert played["public"]["teams"][1]["played"][0]["id"] == legendary["id"]
    back = _ok(client.patch(f"/api/admin/crates/{legendary['id']}", json={"status": "in_hand"}, headers=admin_headers))
    assert back["crate"]["status"] == "in_hand" and back["crate"]["target_team_id"] is None
    assert client.patch(f"/api/admin/crates/{sealed}", json={"status": "played"}, headers=admin_headers).status_code == 409
    assert client.patch("/api/admin/crates/999", json={"status": "played"}, headers=admin_headers).status_code == 404
    own = client.patch(f"/api/admin/crates/{legendary['id']}", json={"status": "played", "target_team_id": bleu},
                       headers=admin_headers)
    assert own.status_code == 400 and own.json()["detail"] == "Un duo ne peut pas se viser lui-même."
    for bad in ({"status": "volée"}, {"status": "played", "played_stage": 0}, {}):
        assert client.patch(f"/api/admin/crates/{legendary['id']}", json=bad, headers=admin_headers).status_code == 422
    assert bus.recent(types={"crate_updated"})[-1]["data"]["status"] == "in_hand"


def test_cancel_route_keeps_opened_crates(
    client: TestClient, session: Session, admin_headers: dict, live_race, no_announce: list
):
    _prepare(client, admin_headers)
    opened = _ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))["crate"]["id"]
    result = _ok(client.post("/api/admin/crates/cancel", json={"stage_number": 1}, headers=admin_headers))
    assert result["dropped"] == 2 and result["stage_number"] == 1 and result["public"]["round"] is None
    assert [r.id for r in _rows(session)] == [opened]
    # Ce qui a été ouvert part sur Discord, mais après le tapis de la caisse qui vient de s'ouvrir
    assert len(no_announce) == 1 and no_announce[0][0] == (1,)
    assert crates.ANNOUNCE_DELAY_S - 5 < no_announce[0][1]["delay_s"] <= crates.ANNOUNCE_DELAY_S
    again = client.post("/api/admin/crates/cancel", json={"stage_number": 1}, headers=admin_headers)
    assert again.status_code == 409
    assert client.post("/api/admin/crates/cancel", json={"stage_number": 0}, headers=admin_headers).status_code == 422


def test_background_announce_never_sleeps_without_webhook(
    client: TestClient, admin_headers: dict, live_race, monkeypatch: pytest.MonkeyPatch
):
    """La route d'ouverture programme le récapitulatif à la fin de la tournée ; sans webhook, il
    renonce tout de suite (le TestClient exécute les tâches de fond : jamais d'attente)."""
    slept: list[float] = []
    results: list[tuple[tuple[Any, ...], bool]] = []
    real = crates.announce_round

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    async def recorded(*args: Any, **kwargs: Any) -> bool:
        result = await real(*args, **kwargs)
        results.append((args, result))
        return result

    monkeypatch.setattr(crates, "_sleep", fake_sleep)
    monkeypatch.setattr(crates, "announce_round", recorded)
    total = _prepare(client, admin_headers)["round"]["total"]
    for index in range(total):
        _ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))
        expected = [((1,), False)] if index == total - 1 else []
        assert results == expected, index  # programmé une seule fois, après la dernière ouverture
    assert slept == []  # webhook vide : le récapitulatif renonce tout de suite


def test_reset_removes_crates_with_foreign_keys_on(
    client: TestClient, engine, session: Session, admin_headers: dict, live_race, monkeypatch: pytest.MonkeyPatch
):
    with engine.connect() as connection:  # comme en production (PRAGMA foreign_keys=ON)
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    _prepare(client, admin_headers)
    _ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))
    with monkeypatch.context() as patch:  # sans retirer les caisses d'abord, la clé étrangère bloquerait
        patch.setattr(crates, "reset_crates", lambda _session: None)
        with pytest.raises(IntegrityError):
            client.post("/api/admin/challenge/reset", json={}, headers=admin_headers)
    session.rollback()
    assert len(_rows(session)) == 3
    _ok(client.post("/api/admin/challenge/reset", json={}, headers=admin_headers))
    assert _rows(session) == [] and session.exec(select(Team)).all() == []


def test_stage_guards_with_crates(client: TestClient, session: Session, admin_headers: dict, live_race):
    _prepare(client, admin_headers)
    response = client.delete("/api/admin/race/stages/1", headers=admin_headers)
    assert response.status_code == 400 and "décalerait leurs étapes" in response.json()["detail"]
    generate = client.post("/api/admin/race/stages/generate", json={"first_date": "2026-12-20"}, headers=admin_headers)
    assert generate.status_code == 400 and "les mélangerait" in generate.json()["detail"]
    # Une caisse sur une étape suivante protège aussi les étapes d'avant
    _ok(client.post("/api/admin/crates/cancel", json={"stage_number": 1}, headers=admin_headers))
    session.add(MalusCrate(due_key="s2:t1:base", stage_number=2, team_id=live_race["rouge"][0].id, kind="voyage"))
    session.commit()
    assert client.delete("/api/admin/race/stages/1", headers=admin_headers).status_code == 400
    assert client.delete("/api/admin/race/stages/3", headers=admin_headers).status_code == 200


def test_delete_team_removes_its_crates(client: TestClient, session: Session, admin_headers: dict):
    team = Team(name="Duo Solo", color="#ef4444", slot=1)
    session.add(team)
    session.commit()
    session.refresh(team)
    session.add(MalusCrate(due_key=f"s1:t{team.id}:base", stage_number=1, team_id=team.id, kind="voyage"))
    session.commit()
    _ok(client.delete(f"/api/admin/teams/{team.id}", headers=admin_headers))
    assert _rows(session) == []


def test_init_db_creates_the_crate_table_on_an_old_database(tmp_path, engine):
    old = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    SQLModel.metadata.create_all(old, tables=[t for t in SQLModel.metadata.sorted_tables if t.name != "maluscrate"])
    assert "maluscrate" not in inspect(old).get_table_names()
    db_session.set_engine(old)
    try:
        init_db()
        assert "maluscrate" in inspect(old).get_table_names()
        unique = {tuple(c["column_names"]) for c in inspect(old).get_unique_constraints("maluscrate")}
        indexes = {tuple(i["column_names"]): i["unique"] for i in inspect(old).get_indexes("maluscrate")}
        assert ("due_key",) in unique or indexes.get(("due_key",)) in (1, True)
    finally:
        db_session.set_engine(engine)
        old.dispose()
