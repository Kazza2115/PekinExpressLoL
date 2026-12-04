"""Tests d'intégration de l'API JSON (TestClient, client Riot démo, poller désactivé)."""

from __future__ import annotations

import logging
from datetime import timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ADMIN_PASSWORD

MIKE = ("Mike", "La Peace#CHILL")
LEA = ("Léa", "Lea#0001")

MATCH_ROW_KEYS = {
    "match_id", "player_id", "queue", "game_start", "game_duration", "champion_name", "champion_icon_url",
    "champion_splash_url", "champion_loading_url", "position", "position_icon_url", "team_side", "champ_level",
    "kill_participation", "items", "item_urls", "spells", "spell_urls",
    "win", "kills", "deaths", "assists", "kda", "cs", "cs_per_min", "gold", "damage_to_champions",
    "vision_score", "lp_change", "is_remake", "opgg_url",
}
FEED_EXTRA_KEYS = {"display_name", "team_id", "team_name", "team_color", "ago_s"}
LIVE_KEYS = {
    "player_id", "display_name", "team_id", "team_name", "team_color", "champion_name", "champion_icon_url",
    "champion_loading_url", "champion_splash_url", "game_start", "elapsed_s", "queue_id", "game_mode",
}
PLAYER_PUBLIC_KEYS = {
    "id", "display_name", "riot_id", "game_name", "tag_line", "is_linked", "link_error", "active", "team_id",
    "profile_icon_id", "icon_url", "summoner_level", "tier", "rank", "lp", "rank_label", "rank_color",
    "rank_emblem_url", "rank_crest_url", "created_at", "linked_at",
}
TEAM_PUBLIC_KEYS = {"id", "name", "color", "slot", "window_start", "window_end", "player_ids"}
TEAM_STATS_NEW_KEYS = {
    "mvp_player_id", "avg_kda", "avg_cs_per_min", "avg_vision", "avg_damage", "together_games", "together_wins",
    "together_losses", "together_winrate", "mvp_top_champion_splash_url",
}
POINT_KEYS = {"t", "absolute_lp", "tier", "rank", "lp"}
SAM = ("Sam", "Sam#EUW")
ZOE = ("Zoé", "Zoe#EUW")
TEAMS_LOCKED = "Le challenge est terminé : les duos sont figés (« Réinitialiser » pour recomposer)."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _register(client: TestClient, display_name: str, riot_id: str | None = None, expected: int = 201) -> dict:
    body: dict[str, Any] = {"display_name": display_name}
    if riot_id is not None:
        body["riot_id"] = riot_id
    response = client.post("/api/players", json=body)
    assert response.status_code == expected, response.text
    return response.json()


def _admin_post(client: TestClient, headers: dict, path: str, json: Any = None, expected: int = 200) -> dict:
    response = client.post(path, json=json, headers=headers)
    assert response.status_code == expected, response.text
    return response.json()


def _setup_duo(client: TestClient, headers: dict) -> tuple[dict, dict, dict, dict]:
    """Deux joueurs liés → tirage → démarrage du challenge."""
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    draw = _admin_post(client, headers, "/api/admin/draw")
    started = _admin_post(client, headers, "/api/admin/challenge/start")
    return p1, p2, draw, started


# ---------------------------------------------------------------------------
# Santé et inscription
# ---------------------------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["demo_mode"] is True
    assert data["challenge_status"] == "registration"
    assert data["last_poll"] is None
    assert data["live_count"] == 0


def test_register_linked_and_unlinked(client: TestClient) -> None:
    linked = _register(client, *MIKE)["player"]
    assert PLAYER_PUBLIC_KEYS <= set(linked)
    assert linked["display_name"] == "Mike"
    assert linked["is_linked"] is True
    assert linked["riot_id"] == "La Peace#CHILL"
    assert linked["game_name"] == "La Peace" and linked["tag_line"] == "CHILL"
    assert linked["link_error"] is None
    assert linked["rank_label"] and linked["rank_label"] != "Unranked"
    assert linked["rank_color"].startswith("#")
    assert linked["linked_at"] is not None

    unlinked = _register(client, "Sam")["player"]
    assert unlinked["is_linked"] is False
    assert unlinked["riot_id"] is None
    assert unlinked["rank_label"] == "Unranked"
    assert unlinked["linked_at"] is None

    # Liaison a posteriori
    response = client.post(f"/api/players/{unlinked['id']}/link", json={"riot_id": "Sam#EUW"})
    assert response.status_code == 200, response.text
    player = response.json()["player"]
    assert player["id"] == unlinked["id"]
    assert player["is_linked"] is True
    assert player["game_name"] == "Sam" and player["tag_line"] == "EUW"
    assert player["rank_label"] != "Unranked"


def test_register_duplicate_pseudo(client: TestClient) -> None:
    _register(client, "Mike")
    data = _register(client, "mike", expected=400)  # insensible à la casse
    assert isinstance(data["detail"], str) and data["detail"]


def test_register_invalid_riot_id(client: TestClient) -> None:
    response = client.post("/api/players", json={"display_name": "Bob", "riot_id": "sans-tag"})
    assert response.status_code == 400, response.text
    assert isinstance(response.json()["detail"], str)

    player = _register(client, "Alice")["player"]
    response = client.post(f"/api/players/{player['id']}/link", json={"riot_id": "toujours-sans-tag"})
    assert response.status_code == 400, response.text

    response = client.post("/api/players/9999/link", json={"riot_id": "A#B"})
    assert response.status_code == 404


def test_state_counts(client: TestClient) -> None:
    _register(client, *MIKE)
    _register(client, "Sam")
    data = client.get("/api/state").json()
    assert data["challenge"]["status"] == "registration"
    assert len(data["players"]) == 2
    assert sum(1 for p in data["players"] if p["is_linked"]) == 1
    assert data["teams"] == []
    assert data["demo_mode"] is True
    assert data["games_per_day"] == 10
    assert data["live_count"] == 0
    assert data["last_poll"] is None


# ---------------------------------------------------------------------------
# Admin : authentification, tirage, démarrage
# ---------------------------------------------------------------------------


def test_admin_requires_password(client: TestClient) -> None:
    response = client.post("/api/admin/login")
    assert response.status_code == 401
    assert response.json()["detail"] == "Mot de passe administrateur incorrect."

    response = client.post("/api/admin/login", headers={"X-Admin-Password": "pas-le-bon"})
    assert response.status_code == 401
    response = client.post("/api/admin/draw", headers={"X-Admin-Password": "pas-le-bon"})
    assert response.status_code == 401

    response = client.post("/api/admin/login", headers={"X-Admin-Password": ADMIN_PASSWORD})
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_draw_odd_player_count(client: TestClient, admin_headers: dict) -> None:
    _register(client, *MIKE)
    response = client.post("/api/admin/draw", headers=admin_headers)
    assert response.status_code == 400, response.text
    assert isinstance(response.json()["detail"], str)


def test_draw_creates_teams(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    data = _admin_post(client, admin_headers, "/api/admin/draw")
    assert sorted(data["order"]) == sorted([p1["id"], p2["id"]])
    assert len(data["teams"]) == 1
    team = data["teams"][0]
    assert team["name"] == "Duo Rouge"
    assert team["color"] == "#ef4444"
    assert team["slot"] == 1
    assert sorted(team["player_ids"]) == sorted([p1["id"], p2["id"]])

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "drawn"
    assert len(state["teams"]) == 1
    assert sorted(state["teams"][0]["player_ids"]) == sorted([p1["id"], p2["id"]])
    assert all(p["team_id"] == team["id"] for p in state["players"])


def test_start_requires_teams(client: TestClient, admin_headers: dict) -> None:
    _register(client, *MIKE)
    _register(client, *LEA)
    response = client.post("/api/admin/challenge/start", headers=admin_headers)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Aucun duo : compose-les dans Admin → Duos."


# ---------------------------------------------------------------------------
# Duos composés à la main
# ---------------------------------------------------------------------------


def _create_team(client: TestClient, headers: dict, json: Any = None, expected: int = 201) -> dict:
    return _admin_post(client, headers, "/api/admin/teams", json=json, expected=expected)


def _patch_team(client: TestClient, headers: dict, team_id: int, json: Any, expected: int = 200) -> dict:
    response = client.patch(f"/api/admin/teams/{team_id}", json=json, headers=headers)
    assert response.status_code == expected, response.text
    return response.json()


def _start(client: TestClient, headers: dict, expected: int = 200) -> dict:
    return _admin_post(client, headers, "/api/admin/challenge/start", expected=expected)


def test_manual_teams_then_start(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    p3 = _register(client, *SAM)["player"]
    p4 = _register(client, *ZOE)["player"]

    # Duo vide : nom et couleur de la palette, slot 1
    assert client.post("/api/admin/teams").status_code == 401
    t1 = _create_team(client, admin_headers, {})["team"]
    assert TEAM_PUBLIC_KEYS <= set(t1)
    assert (t1["name"], t1["color"], t1["slot"], t1["player_ids"]) == ("Duo Rouge", "#ef4444", 1, [])
    # Duo nommé avec deux joueurs : couleur par défaut du slot 2
    t2 = _create_team(client, admin_headers, {"name": " Les Pandas ", "player_ids": [p3["id"], p4["id"]]})["team"]
    assert (t2["name"], t2["color"], t2["slot"]) == ("Les Pandas", "#3b82f6", 2)
    assert sorted(t2["player_ids"]) == sorted([p3["id"], p4["id"]])
    assert _create_team(client, admin_headers, {"color": "bleu"}, expected=400)["detail"]
    # Corps absent : accepté (duo vide)
    t3 = _admin_post(client, admin_headers, "/api/admin/teams", expected=201)["team"]
    assert t3["slot"] == 3 and t3["name"] == "Duo Vert"
    assert client.delete(f"/api/admin/teams/{t3['id']}", headers=admin_headers).status_code == 200

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "registration"  # pas de changement de statut à la main
    assert [t["id"] for t in state["teams"]] == [t1["id"], t2["id"]]
    assert {p["id"]: p["team_id"] for p in state["players"]} == {
        p1["id"]: None, p2["id"]: None, p3["id"]: t2["id"], p4["id"]: t2["id"],
    }

    # Démarrage refusé tant que les duos ne sont pas complets
    assert _start(client, admin_headers, expected=400)["detail"] == "Le duo Duo Rouge est vide."
    _patch_team(client, admin_headers, t1["id"], {"player_ids": [p1["id"]]})
    # Un duo d'un seul joueur est toléré, mais p2 (lié, actif) reste sans duo → refus
    assert _start(client, admin_headers, expected=400)["detail"].startswith("Joueurs sans duo : ")
    updated = _patch_team(client, admin_headers, t1["id"], {"player_ids": [p1["id"], p2["id"]]})["team"]
    assert sorted(updated["player_ids"]) == sorted([p1["id"], p2["id"]])

    # Démarrage direct depuis `registration`
    started = _start(client, admin_headers)
    assert started["challenge"]["status"] == "running"
    assert started["challenge"]["start_at"] is not None
    assert client.get("/api/state").json()["challenge"]["status"] == "running"

    # Pendant le challenge, la composition reste modifiable (joueur arrivé en retard, duo à refaire)
    late = _register(client, "Tardif", None)["player"]
    extra = _create_team(client, admin_headers, {"player_ids": [late["id"]]})["team"]
    swapped = _patch_team(client, admin_headers, t1["id"], {"player_ids": [p1["id"], p3["id"]]})["team"]
    assert sorted(swapped["player_ids"]) == sorted([p1["id"], p3["id"]])  # Sam quitte les Pandas
    _patch_team(client, admin_headers, t2["id"], {"player_ids": [p2["id"], p4["id"]]})
    assert client.delete(f"/api/admin/teams/{extra['id']}", headers=admin_headers).status_code == 200
    assert _patch_team(client, admin_headers, t1["id"], {"name": "Les Loups"})["team"]["name"] == "Les Loups"
    assert _start(client, admin_headers, expected=400)["detail"] == "Le challenge est déjà en cours."

    # Terminé → on peut redémarrer avec les mêmes duos
    _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    restarted = _start(client, admin_headers)
    assert restarted["challenge"]["status"] == "running" and restarted["challenge"]["end_at"] is None


def test_teams_composition_locked_after_finish(client: TestClient, admin_headers: dict) -> None:
    """Challenge terminé : le classement final est figé, donc la composition des duos aussi (comme
    l'affiche l'Admin : « 🔒 Le challenge est terminé : les duos sont figés. »). Création, changement
    de joueurs et suppression sont refusés ; nom / couleur restent modifiables. Seul
    « Réinitialiser » (en gardant les joueurs) rouvre la composition."""
    p1, p2, draw, _ = _setup_duo(client, admin_headers)
    team_id = draw["teams"][0]["id"]
    _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    assert client.get("/api/state").json()["challenge"]["status"] == "finished"

    assert _create_team(client, admin_headers, {}, expected=400)["detail"] == TEAMS_LOCKED
    assert _patch_team(client, admin_headers, team_id, {"player_ids": [p1["id"]]}, 400)["detail"] == TEAMS_LOCKED
    response = client.delete(f"/api/admin/teams/{team_id}", headers=admin_headers)
    assert response.status_code == 400 and response.json()["detail"] == TEAMS_LOCKED
    assert _patch_team(client, admin_headers, team_id, {"name": "Les Loups"})["team"]["name"] == "Les Loups"

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "finished"
    assert [t["id"] for t in state["teams"]] == [team_id]
    assert sorted(state["teams"][0]["player_ids"]) == sorted([p1["id"], p2["id"]])

    # Réinitialiser (en gardant les joueurs) rouvre bien la composition des duos
    reset = _admin_post(client, admin_headers, "/api/admin/challenge/reset", {"keep_players": True})
    assert reset["challenge"]["status"] == "registration"
    team = _create_team(client, admin_headers, {"player_ids": [p1["id"], p2["id"]]})["team"]
    assert sorted(team["player_ids"]) == sorted([p1["id"], p2["id"]])


def test_start_refuses_benched_or_unlinked_players(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    sam = _register(client, *SAM)["player"]
    team = _create_team(client, admin_headers, {"player_ids": [p1["id"], p2["id"]]})["team"]
    assert _start(client, admin_headers, expected=400)["detail"] == "Joueurs sans duo : Sam"

    # Un joueur sans compte lié dans un duo bloque aussi
    nolink = _register(client, "Sans Compte")["player"]
    _patch_team(client, admin_headers, team["id"], {"player_ids": [p1["id"], nolink["id"]]})
    detail = _start(client, admin_headers, expected=400)["detail"]
    assert detail == "Le duo Duo Rouge a un compte non lié : Sans Compte."
    _patch_team(client, admin_headers, team["id"], {"player_ids": [p1["id"], p2["id"]]})

    # Désactiver les joueurs sur le banc débloque le démarrage (un non lié inactif est ignoré)
    for player in (sam, nolink):
        response = client.patch(f"/api/admin/players/{player['id']}", json={"active": False}, headers=admin_headers)
        assert response.status_code == 200
    assert _start(client, admin_headers)["challenge"]["status"] == "running"


def test_deactivating_a_duo_member_releases_him_from_the_duo(client: TestClient, admin_headers: dict) -> None:
    """« Désactiver (exclu du suivi et des duos) » : le duo ne garde pas un membre fantôme.

    Sinon l'éditeur Admin (qui ne liste que les actifs) affichait « — Personne — » sous une légende
    « Alpha & Bravo » et « Enregistrer » sans rien toucher éjectait Bravo en silence.
    """
    from app.events import bus

    alpha = _register(client, "Alpha", "Alpha#EUW")["player"]
    bravo = _register(client, "Bravo", "Bravo#EUW")["player"]
    team = _create_team(client, admin_headers, {"player_ids": [alpha["id"], bravo["id"]]})["team"]

    response = client.patch(f"/api/admin/players/{bravo['id']}", json={"active": False}, headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["player"]["active"] is False
    assert response.json()["player"]["team_id"] is None

    # /api/state (Admin) et /api/duos (public) racontent la même histoire : Alpha seul dans le duo
    assert [t["player_ids"] for t in client.get("/api/state").json()["teams"]] == [[alpha["id"]]]
    changed = bus.recent(types={"teams_changed"})
    assert changed and changed[-1]["data"] == {"action": "updated", "team_id": team["id"], "player_ids": [bravo["id"]]}
    duos = client.get("/api/duos").json()
    assert [p["player_id"] for p in duos["teams"][0]["players"]] == [alpha["id"]]
    assert bravo["id"] not in [p["id"] for p in duos["unassigned_players"]]  # inactif : pas « sans duo »

    # « Enregistrer » sans rien toucher (ce que l'éditeur envoie) ne change plus rien
    _patch_team(client, admin_headers, team["id"], {"player_ids": [alpha["id"]]})
    assert client.get("/api/state").json()["teams"][0]["player_ids"] == [alpha["id"]]

    # Réactivé, Bravo revient « sans duo » et bloque le démarrage tant qu'il n'est pas replacé
    response = client.patch(f"/api/admin/players/{bravo['id']}", json={"active": True}, headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["player"]["team_id"] is None
    assert [p["id"] for p in client.get("/api/duos").json()["unassigned_players"]] == [bravo["id"]]
    assert _start(client, admin_headers, expected=400)["detail"] == "Joueurs sans duo : Bravo"
    _patch_team(client, admin_headers, team["id"], {"player_ids": [alpha["id"], bravo["id"]]})
    assert _start(client, admin_headers)["challenge"]["status"] == "running"


def test_patch_team_player_ids_moves_players(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    p3 = _register(client, *SAM)["player"]
    p4 = _register(client, *ZOE)["player"]
    t1 = _create_team(client, admin_headers, {"player_ids": [p1["id"], p2["id"]]})["team"]
    t2 = _create_team(client, admin_headers, {"player_ids": [p3["id"], p4["id"]]})["team"]

    # p1 passe dans le duo 2 (retiré du duo 1), p4 est désassigné
    moved = _patch_team(client, admin_headers, t2["id"], {"player_ids": [p1["id"], p3["id"]]})["team"]
    assert sorted(moved["player_ids"]) == sorted([p1["id"], p3["id"]])
    state = client.get("/api/state").json()
    teams = {t["id"]: t for t in state["teams"]}
    assert teams[t1["id"]]["player_ids"] == [p2["id"]]
    assert {p["id"]: p["team_id"] for p in state["players"]} == {
        p1["id"]: t2["id"], p2["id"]: t1["id"], p3["id"]: t2["id"], p4["id"]: None,
    }
    # Liste vide : duo vidé
    assert _patch_team(client, admin_headers, t1["id"], {"player_ids": []})["team"]["player_ids"] == []

    # Règles : 2 joueurs max, pas de doublon, joueur existant et actif
    assert "au plus 2" in _patch_team(client, admin_headers, t1["id"], {"player_ids": [p1["id"], p2["id"], p4["id"]]}, 400)["detail"]
    assert _patch_team(client, admin_headers, t1["id"], {"player_ids": [p2["id"], p2["id"]]}, 400)["detail"]
    assert _patch_team(client, admin_headers, t1["id"], {"player_ids": [9999]}, 404)["detail"]
    client.patch(f"/api/admin/players/{p4['id']}", json={"active": False}, headers=admin_headers)
    assert "désactivé" in _patch_team(client, admin_headers, t1["id"], {"player_ids": [p4["id"]]}, 400)["detail"]
    assert _create_team(client, admin_headers, {"player_ids": [p4["id"]]}, expected=400)["detail"]


def test_delete_team_unassigns_players(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    team = _create_team(client, admin_headers, {"player_ids": [p1["id"], p2["id"]]})["team"]
    assert client.delete(f"/api/admin/teams/{team['id']}").status_code == 401
    response = client.delete(f"/api/admin/teams/{team['id']}", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True and response.json()["deleted_id"] == team["id"]
    assert sorted(response.json()["player_ids"]) == sorted([p1["id"], p2["id"]])
    state = client.get("/api/state").json()
    assert state["teams"] == []
    assert all(p["team_id"] is None for p in state["players"])
    assert len(state["players"]) == 2  # les joueurs ne sont pas supprimés
    assert client.delete(f"/api/admin/teams/{team['id']}", headers=admin_headers).status_code == 404
    # Le slot suivant repart après le dernier slot existant
    assert _create_team(client, admin_headers, {})["team"]["slot"] == 1


def test_teams_auto_is_the_draw(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    _create_team(client, admin_headers, {"name": "À remplacer"})
    data = _admin_post(client, admin_headers, "/api/admin/teams/auto")
    assert sorted(data["order"]) == sorted([p1["id"], p2["id"]])
    assert len(data["teams"]) == 1 and data["teams"][0]["name"] == "Duo Rouge"
    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "drawn"
    assert [t["name"] for t in state["teams"]] == ["Duo Rouge"]  # l'ancien duo manuel a été remplacé
    assert _start(client, admin_headers)["challenge"]["status"] == "running"


def test_duos_endpoint(client: TestClient, admin_headers: dict) -> None:
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    sam = _register(client, *SAM)["player"]
    inactive = _register(client, "Inactif")["player"]
    client.patch(f"/api/admin/players/{inactive['id']}", json={"active": False}, headers=admin_headers)
    team = _create_team(client, admin_headers, {"player_ids": [p1["id"], p2["id"]]})["team"]

    data = client.get("/api/duos").json()
    assert set(data) == {
        "challenge", "teams", "unassigned_players", "games_per_day", "comparison", "ladder", "generated_at",
    }
    assert data["challenge"]["status"] == "registration"
    assert data["games_per_day"] == 10 and data["generated_at"]
    assert len(data["teams"]) == 1
    duo = data["teams"][0]
    assert duo["team_id"] == team["id"] and duo["position"] == 1
    assert TEAM_STATS_NEW_KEYS <= set(duo)
    assert duo["mvp_player_id"] in (p1["id"], p2["id"])
    assert (duo["together_games"], duo["together_wins"], duo["together_losses"], duo["together_winrate"]) == (0, 0, 0, None)
    assert duo["avg_kda"] is None and duo["mvp_top_champion_splash_url"] is None
    assert sorted(p["player_id"] for p in duo["players"]) == sorted([p1["id"], p2["id"]])
    for player in duo["players"]:
        assert "champions" in player and player["champions"] == []
        assert player["rank_emblem_url"] is not None and player["rank_crest_url"].endswith(".svg")
    # Joueurs actifs sans duo uniquement (l'inactif n'apparaît pas)
    assert [p["id"] for p in data["unassigned_players"]] == [sam["id"]]
    assert PLAYER_PUBLIC_KEYS <= set(data["unassigned_players"][0])

    # Le classement porte aussi les nouveaux champs de duo
    board = client.get("/api/leaderboard").json()
    assert TEAM_STATS_NEW_KEYS <= set(board["teams"][0])


def test_registration_stays_open_during_the_challenge(client: TestClient, admin_headers: dict) -> None:
    p1, _p2, _draw, _started = _setup_duo(client, admin_headers)
    # Joueur arrivé en retard : il s'inscrit pendant le challenge, l'organisateur le place ensuite
    response = client.post("/api/players", json={"display_name": "Tardif"})
    assert response.status_code == 201, response.text
    # … mais un compte déjà lié ne change pas sans l'organisateur pendant le challenge
    response = client.post(f"/api/players/{p1['id']}/link", json={"riot_id": "Autre Compte#EUW"})
    assert response.status_code == 403
    _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    response = client.post("/api/players", json={"display_name": "Trop tard"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Les inscriptions sont closes."
    # Un compte déjà lié ne change plus sans l'organisateur (l'historique de rang serait remplacé)
    response = client.post(f"/api/players/{p1['id']}/link", json={"riot_id": "Autre Compte#EUW"})
    assert response.status_code == 403
    assert "organisateur" in response.json()["detail"]
    # … mais l'organisateur peut le faire
    response = client.post(
        f"/api/players/{p1['id']}/link", json={"riot_id": "Autre Compte#EUW"}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["player"]["riot_id"] == "Autre Compte#EUW"


def test_unlinked_player_can_still_link_after_start(client: TestClient, admin_headers: dict) -> None:
    """Un joueur inscrit sans compte (puis désactivé pour le tirage) peut encore se lier."""
    _register(client, *MIKE)
    _register(client, *LEA)
    late = _register(client, "Retardataire")["player"]
    assert late["is_linked"] is False
    response = client.patch(f"/api/admin/players/{late['id']}", json={"active": False}, headers=admin_headers)
    assert response.status_code == 200
    _admin_post(client, admin_headers, "/api/admin/draw")
    _admin_post(client, admin_headers, "/api/admin/challenge/start")
    response = client.post(f"/api/players/{late['id']}/link", json={"riot_id": "Retard#EUW"})
    assert response.status_code == 200, response.text
    assert response.json()["player"]["is_linked"] is True


def test_registration_and_linking_stay_open_after_draw(client: TestClient, admin_headers: dict) -> None:
    """`drawn` (duos tirés, challenge pas démarré) : l'inscription et la liaison restent ouvertes
    (REGISTRATION_OPEN_STATUSES = registration + drawn), même sans plus aucun duo. C'est le contrat
    sur lequel s'appuie l'accueil (home.js), qui affiche alors encore le formulaire et « Lier mon
    compte » ; avant, il annonçait « Les inscriptions sont closes. » dès « Former les duos au hasard »,
    et l'organisateur qui avait tiré des duos démo puis supprimé ces joueurs ne pouvait plus inscrire
    personne depuis l'interface alors que l'API acceptait."""
    _register(client, *MIKE)
    _register(client, *LEA)
    team = _admin_post(client, admin_headers, "/api/admin/draw")["teams"][0]
    assert client.get("/api/state").json()["challenge"]["status"] == "drawn"

    late = _register(client, "Retardataire")["player"]
    assert late["is_linked"] is False
    response = client.post(f"/api/players/{late['id']}/link", json={"riot_id": "Retard#EUW"})
    assert response.status_code == 200, response.text
    assert response.json()["player"]["is_linked"] is True
    # L'inscription ne touche pas au tirage ; « Démarrer » dit en clair qui n'a pas de duo
    assert client.get("/api/state").json()["challenge"]["status"] == "drawn"
    assert _start(client, admin_headers, expected=400)["detail"] == "Joueurs sans duo : Retardataire"

    # Duos tirés puis supprimés : le statut reste `drawn` (seul « Réinitialiser » le change) et les
    # inscriptions doivent toujours être acceptées — l'accueil ne doit donc pas les cacher.
    assert client.delete(f"/api/admin/teams/{team['id']}", headers=admin_headers).status_code == 200
    state = client.get("/api/state").json()
    assert state["teams"] == [] and state["challenge"]["status"] == "drawn"
    _register(client, *SAM)
    assert len(client.get("/api/state").json()["players"]) == 4


def test_player_cap(client: TestClient, admin_headers: dict) -> None:
    """Pas plus de MAX_PLAYERS (12 par défaut) joueurs actifs ; « Places » (Admin) le remplace."""
    for index in range(12):
        _register(client, f"Joueur{index}")
    response = client.post("/api/players", json={"display_name": "Treizième"})
    assert response.status_code == 400
    assert "places sont prises (12 joueurs)" in response.json()["detail"]
    assert client.get("/api/state").json()["challenge"]["max_players"] == 12
    # L'organisateur ouvre 2 places de plus, sans toucher au .env
    patched = client.patch("/api/admin/challenge", json={"max_players": 14}, headers=admin_headers)
    assert patched.status_code == 200 and patched.json()["challenge"]["max_players"] == 14
    assert client.post("/api/players", json={"display_name": "Treizième"}).status_code == 201
    assert client.patch("/api/admin/challenge", json={"max_players": 1}, headers=admin_headers).status_code == 422
    assert "/ 14 joueurs" in client.get("/").text


def test_huge_ids_are_rejected_not_500(client: TestClient, admin_headers: dict) -> None:
    assert client.get(f"/api/players/{2**70}").status_code == 422
    assert client.get(f"/api/players/{2**70}/lp-history").status_code == 422
    assert client.delete(f"/api/admin/players/{2**70}", headers=admin_headers).status_code == 422
    response = client.patch(
        "/api/admin/challenge", json={"start_at": "0001-01-01T00:00"}, headers=admin_headers
    )
    assert response.status_code == 400
    response = client.patch("/api/admin/challenge", json={"games_per_day": 10**23}, headers=admin_headers)
    assert response.status_code == 422


def test_finish_runs_a_last_poll_before_freezing(client: TestClient, admin_headers: dict) -> None:
    _setup_duo(client, admin_headers)
    before = client.get("/api/state").json()["last_poll"]["started_at"]
    finished = _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    assert finished["challenge"]["status"] == "finished"
    after = client.get("/api/state").json()["last_poll"]["started_at"]
    assert after > before  # un cycle de clôture a eu lieu
    assert after <= finished["challenge"]["end_at"]


# ---------------------------------------------------------------------------
# Cycle complet : démarrage → poll → classement → fin → reset
# ---------------------------------------------------------------------------


def test_challenge_flow(client: TestClient, admin_headers: dict) -> None:
    p1, p2, draw, started = _setup_duo(client, admin_headers)
    assert started["challenge"]["status"] == "running"
    assert started["challenge"]["start_at"] is not None
    assert isinstance(started["poll_errors"], list)

    # Cycle forcé
    report = _admin_post(client, admin_headers, "/api/admin/refresh")
    assert report["players_polled"] == 2
    assert isinstance(report["requests"], int)
    assert report["errors"] == []
    for _ in range(2):
        _admin_post(client, admin_headers, "/api/admin/refresh")

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "running"
    assert state["last_poll"] is not None and state["last_poll"]["players_polled"] == 2

    # Classement
    board = client.get("/api/leaderboard").json()
    assert board["challenge"]["status"] == "running"
    assert board["generated_at"]
    assert len(board["teams"]) == 1
    team = board["teams"][0]
    assert team["position"] == 1
    assert team["name"] == "Duo Rouge"
    assert len(team["players"]) == 2
    assert isinstance(team["lp_net"], int)
    assert len(board["players"]) == 2
    assert all(isinstance(p["lp_net"], int) for p in board["players"])
    assert all(p["games_limit"] == 10 for p in board["players"])
    for key in ("winrate", "games", "kda"):
        assert client.get(f"/api/leaderboard?sort={key}").status_code == 200
    assert client.get("/api/leaderboard?sort=inconnu").status_code == 400

    # Feed (client démo seedé : chaque joueur joue à chaque tick → des parties sont enregistrées)
    feed = client.get("/api/feed?limit=5").json()
    assert isinstance(feed["items"], list) and 1 <= len(feed["items"]) <= 5
    for item in feed["items"]:
        assert MATCH_ROW_KEYS | FEED_EXTRA_KEYS <= set(item)
        assert item["is_remake"] is False
        assert item["ago_s"] >= 0
        assert item["team_name"] == "Duo Rouge"
        assert item["opgg_url"].startswith("https://www.op.gg/summoners/euw/")
        # Images et détails de partie (client démo : objets, sorts, niveau, KP, côté)
        assert item["team_side"] in (100, 200)
        assert len(item["items"]) == 7 and len(item["item_urls"]) == 7
        assert item["items"][6] > 0 and item["item_urls"][6].endswith(f"/img/item/{item['items'][6]}.png")
        assert len(item["spells"]) == 2 and all(url and url.endswith(".png") for url in item["spell_urls"])
        assert item["champ_level"] and 1 <= item["champ_level"] <= 18
        assert item["kill_participation"] is None or 0 <= item["kill_participation"] <= 100
        assert item["champion_splash_url"].endswith(f"/img/champion/splash/{item['champion_name']}_0.jpg")
        assert item["position_icon_url"].endswith(f"/svg/position-{item['position'].lower()}.svg")
    assert client.get("/api/feed?limit=0").status_code == 200  # borné à 1..100
    assert len(client.get("/api/feed?limit=1000").json()["items"]) <= 100

    # Live
    live = client.get("/api/live").json()
    assert isinstance(live["live"], list)
    for item in live["live"]:
        assert LIVE_KEYS <= set(item)
        assert item["elapsed_s"] >= 0

    # Historique LP global : une courbe par joueur lié, couleur du duo
    history = client.get("/api/lp-history").json()
    assert len(history["series"]) == 2
    for series in history["series"]:
        assert series["color"] == "#ef4444"
        assert series["team_id"] == draw["teams"][0]["id"]
        assert series["points"]
        assert all(POINT_KEYS <= set(point) for point in series["points"])

    # Fiche joueur
    detail = client.get(f"/api/players/{p1['id']}").json()
    assert detail["player"]["id"] == p1["id"]
    assert PLAYER_PUBLIC_KEYS <= set(detail["player"])
    assert detail["player"]["rank_emblem_url"].endswith(f"/emblem-{detail['player']['tier'].lower()}.png")
    assert detail["team"]["name"] == "Duo Rouge"
    assert detail["stats"]["player_id"] == p1["id"]
    assert isinstance(detail["matches"], list)
    assert all(MATCH_ROW_KEYS <= set(row) for row in detail["matches"])
    # Champions joués : liste complète triée (parties desc), avec images
    champions = detail["stats"]["champions"]
    assert isinstance(champions, list) and len(champions) >= 1
    assert sum(c["games"] for c in champions) == detail["stats"]["games"]
    assert [c["games"] for c in champions] == sorted((c["games"] for c in champions), reverse=True)
    # Champion favori : un des plus joués (à égalité, le plus récent ; la liste, elle, départage au winrate)
    top = next(c for c in champions if c["champion_name"] == detail["stats"]["top_champion"])
    assert top["games"] == champions[0]["games"] == detail["stats"]["top_champion_games"]
    assert top["splash_url"] == detail["stats"]["top_champion_splash_url"]
    assert champions[0]["icon_url"].endswith(f"/img/champion/{champions[0]['image_name']}.png")
    assert detail["snapshots"] and all(s["queue"] == "SOLO" for s in detail["snapshots"])
    assert client.get("/api/players/9999").status_code == 404

    points = client.get(f"/api/players/{p1['id']}/lp-history").json()
    assert points["player_id"] == p1["id"]
    assert points["points"] and all(POINT_KEYS <= set(point) for point in points["points"])
    assert client.get("/api/players/9999/lp-history").status_code == 404

    # Renommer un duo
    team_id = draw["teams"][0]["id"]
    response = client.patch(
        f"/api/admin/teams/{team_id}", json={"name": "Les Pandas", "color": "#123456"}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["team"]["name"] == "Les Pandas"
    assert response.json()["team"]["color"] == "#123456"
    assert client.get("/api/state").json()["teams"][0]["name"] == "Les Pandas"
    response = client.patch(f"/api/admin/teams/{team_id}", json={"color": "rouge"}, headers=admin_headers)
    assert response.status_code == 400
    response = client.patch("/api/admin/teams/9999", json={"name": "X"}, headers=admin_headers)
    assert response.status_code == 404

    # Modifier le challenge et un joueur
    response = client.patch(
        "/api/admin/challenge", json={"name": "Pékin 2026", "games_per_day": 5}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["challenge"]["games_per_day"] == 5
    assert client.get("/api/state").json()["games_per_day"] == 5
    response = client.patch(f"/api/admin/players/{p2['id']}", json={"display_name": "Léa B"}, headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["player"]["display_name"] == "Léa B"
    response = client.patch(f"/api/admin/players/{p2['id']}", json={"display_name": "mike"}, headers=admin_headers)
    assert response.status_code == 400

    # Fin puis remise à zéro (en gardant les joueurs)
    finished = _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    assert finished["challenge"]["status"] == "finished"
    assert finished["challenge"]["end_at"] is not None

    reset = _admin_post(client, admin_headers, "/api/admin/challenge/reset", json={"keep_players": True})
    assert reset["challenge"]["status"] == "registration"
    assert reset["challenge"]["start_at"] is None and reset["challenge"]["end_at"] is None
    state = client.get("/api/state").json()
    assert len(state["players"]) == 2
    assert state["teams"] == []
    assert all(p["team_id"] is None for p in state["players"])
    assert state["live_count"] == 0
    assert client.get("/api/lp-history").json()["series"] == []
    assert client.get("/api/feed").json()["items"] == []
    assert client.get("/api/leaderboard").json()["teams"] == []


def test_reset_drops_players(client: TestClient, admin_headers: dict) -> None:
    _register(client, *MIKE)
    _register(client, *LEA)
    _admin_post(client, admin_headers, "/api/admin/challenge/reset", json={"keep_players": False})
    assert client.get("/api/state").json()["players"] == []


def test_delete_player(client: TestClient, admin_headers: dict) -> None:
    player = _register(client, *MIKE)["player"]
    response = client.delete(f"/api/admin/players/{player['id']}", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["deleted_id"] == player["id"]
    assert client.get(f"/api/players/{player['id']}").status_code == 404
    assert client.delete("/api/admin/players/9999", headers=admin_headers).status_code == 404


# ---------------------------------------------------------------------------
# Démo, maintenance, SSE
# ---------------------------------------------------------------------------


def test_demo_fill(client: TestClient) -> None:
    _register(client, *MIKE)
    response = client.post("/api/demo/fill")
    assert response.status_code == 200, response.text
    players = response.json()["players"]
    assert len(players) == 8
    assert all(p["is_linked"] for p in players)
    assert any(p["display_name"] == "Mike" for p in players)
    # Idempotent
    assert len(client.post("/api/demo/fill").json()["players"]) == 8


def test_admin_maintenance(client: TestClient, admin_headers: dict) -> None:
    response = client.post("/api/admin/test-notification", headers=admin_headers)
    assert response.status_code == 200
    # pas de webhook configuré en test (ni rôle à mentionner, ni clé Klipy)
    assert response.json() == {
        "sent": False,
        "error": "DISCORD_WEBHOOK_URL est vide",
        "role_mention": False,
        "role_id": None,
        "role_id_invalid": None,
        "role_recognized": None,
        "klipy": False,
    }

    response = client.post("/api/admin/reload-settings", headers=admin_headers)
    assert response.status_code == 200
    # Même mode (démo) → le client simulé est conservé (sinon les rangs repartiraient de zéro)
    assert response.json() == {"demo_mode": True, "has_api_key": False, "client_replaced": False}


def test_sse_does_not_hold_a_db_connection(client: TestClient) -> None:
    """Le flux SSE ne garde pas de session SQLAlchemy ouverte (un onglet = zéro connexion du pool)."""
    import inspect

    from app.api import routes_api

    params = inspect.signature(routes_api.get_events).parameters
    assert "session" not in params and "challenge" not in params


def test_deactivating_a_live_player_publishes_live_end(client: TestClient, admin_headers: dict) -> None:
    from datetime import datetime, timezone

    from app.events import bus
    from app.state import LiveGameState, state

    player = _register(client, *MIKE)["player"]
    now = datetime.now(timezone.utc)
    state.live_games[player["id"]] = LiveGameState(
        player_id=player["id"], game_id=1, champion_id=103, champion_name="Ahri", queue_id=420,
        game_mode="CLASSIC", game_start=now, detected_at=now,
    )
    response = client.patch(f"/api/admin/players/{player['id']}", json={"active": False}, headers=admin_headers)
    assert response.status_code == 200
    assert player["id"] not in state.live_games
    ends = [e for e in bus.recent(50) if e["type"] == "live_end"]
    assert ends and ends[-1]["data"]["player_id"] == player["id"]


def test_sse_stream_events(engine, monkeypatch) -> None:
    """Le générateur SSE lui-même : hello, ping à vide, événements `id/event/data`, rejeu via `since`."""
    import asyncio

    from app.api import routes_api
    from app.events import bus

    monkeypatch.setattr(routes_api, "PING_INTERVAL_S", 0.05)
    ids: list[int] = []  # le compteur du bus n'est pas remis à zéro entre les tests

    async def scenario() -> list[str]:
        chunks: list[str] = []
        stream = routes_api._event_stream(None, {"live": []}, 3)
        chunks.append(await stream.__anext__())  # hello
        chunks.append(await stream.__anext__())  # ping (rien publié)
        ids.append(bus.publish("live_start", {"player_id": 1, "champion_name": "Ahri"})["id"])
        chunks.append(await stream.__anext__())
        ids.append(bus.publish("rank_changed", {"player_id": 1})["id"])
        chunks.append(await stream.__anext__())  # 3e événement → le flux se ferme
        try:
            await stream.__anext__()
        except StopAsyncIteration:
            chunks.append("<closed>")
        # Rejeu de l'historique après `since` = premier événement → on reçoit le second
        replay = routes_api._event_stream(ids[0], {}, 2)
        await replay.__anext__()
        chunks.append(await replay.__anext__())
        await replay.aclose()
        await asyncio.sleep(0.01)
        chunks.append(f"<subscribers={bus.subscriber_count}>")
        return chunks

    chunks = asyncio.run(scenario())
    first, second = ids
    assert chunks[0] == 'event: hello\ndata: {"live": []}\n\n'
    assert chunks[1] == ": ping\n\n"
    assert chunks[2] == f'id: {first}\nevent: live_start\ndata: {{"player_id": 1, "champion_name": "Ahri"}}\n\n'
    assert chunks[3] == f'id: {second}\nevent: rank_changed\ndata: {{"player_id": 1}}\n\n'
    assert chunks[4] == "<closed>"
    assert chunks[5] == f'id: {second}\nevent: rank_changed\ndata: {{"player_id": 1}}\n\n'
    assert chunks[6] == "<subscribers=0>"


def test_sse_hello(client: TestClient) -> None:
    # `max_events=1` : le flux se ferme juste après `hello` (le TestClient attend la fin de la réponse)
    with client.stream("GET", "/api/events?max_events=1") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers.get("cache-control") == "no-cache"
        received = b""
        for chunk in response.iter_bytes():
            received += chunk
            if b"\n\n" in received:
                break
    assert received.startswith(b"event: hello\n")
    assert b'"challenge_status": "registration"' in received
    assert b'"live": []' in received


def test_demo_players_are_listed_and_removable(client: TestClient, admin_headers: dict, monkeypatch) -> None:
    """Joueurs créés en démo (puuid demo-…) : listés dans /api/state, supprimables en un appel admin."""
    mike_id = _register(client, *MIKE)["player"]["id"]
    _register(client, "Vrai", None)  # inscrit sans compte : pas un joueur démo
    state = client.get("/api/state").json()
    assert state["site_version"]
    demo_ids = state["demo_players"]
    assert len(demo_ids) == 1
    response = client.delete("/api/admin/players/demo/all")
    assert response.status_code == 401
    # Point de repère du polling des pages (app.js) : seuls les événements publiés par la suppression comptent
    since = client.get("/api/events/recent").json()["last_id"]
    response = client.delete("/api/admin/players/demo/all", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["deleted"] == 1 and response.json()["names"] == ["Mike"]
    state = client.get("/api/state").json()
    assert state["demo_players"] == [] and [p["display_name"] for p in state["players"]] == ["Vrai"]
    # Régression : la suppression publiait `challenge_reset`, donc toutes les pages ouvertes affichaient
    # « ♻️ Le challenge a été réinitialisé. » alors que le statut n'avait pas bougé (duos figés, inscriptions
    # closes). Elle publie `teams_changed` (rechargement silencieux des duos) ; `challenge_reset` reste
    # réservé au vrai « Réinitialiser ».
    events = client.get("/api/events/recent", params={"since": since}).json()["events"]
    assert [e["type"] for e in events] == ["teams_changed"], events
    assert events[0]["data"]["action"] == "demo_removed"
    assert events[0]["data"]["player_ids"] == [mike_id] and events[0]["data"]["team_ids"] == []
    assert "challenge_reset" not in _event_types()


def _insert_real_player(engine, display_name: str) -> int:  # noqa: ANN001
    """Joueur lié HORS démo (puuid sans préfixe `demo-`), inséré directement en base :
    le client Riot de test ne sait créer que des puuid `demo-…`."""
    from sqlmodel import Session

    from app.db.models import Player, utcnow

    with Session(engine) as session:
        player = Player(
            display_name=display_name,
            game_name=display_name,
            tag_line="EUW",
            puuid=f"real-{display_name.lower()}",
            summoner_id=f"sum-{display_name.lower()}",
            linked_at=utcnow(),
        )
        session.add(player)
        session.commit()
        session.refresh(player)
        assert player.id is not None
        return player.id


def _delete_demo(client: TestClient, headers: dict) -> dict:
    response = client.delete("/api/admin/players/demo/all", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _event_types() -> list[str]:
    from app.events import bus

    return [e["type"] for e in bus.recent(limit=500)]


def test_demo_removal_drops_emptied_duos_and_unblocks_start(client: TestClient, admin_headers: dict, engine) -> None:  # noqa: ANN001
    """Scénario de l'organisateur : duos tirés avec des joueurs démo → « Supprimer les joueurs de démo »
    → inscription de deux vrais joueurs → Démarrer. Les duos vidés par la suppression disparaissent
    (sinon « Le duo Duo Rouge est vide. ») et le statut revient à `registration`."""
    for who in (MIKE, LEA, SAM, ZOE):
        _register(client, *who)
    _admin_post(client, admin_headers, "/api/admin/draw")
    assert client.get("/api/state").json()["challenge"]["status"] == "drawn"

    result = _delete_demo(client, admin_headers)
    assert result["deleted"] == 4 and result["teams_removed"] == 2
    assert result["status"] == "registration" and result["hint"] is None

    state = client.get("/api/state").json()
    assert state["teams"] == [] and state["players"] == []
    assert state["challenge"]["status"] == "registration"
    assert client.get("/api/duos").json()["teams"] == []

    # Événements : rechargement des duos (teams_changed), jamais le faux « challenge réinitialisé »
    types = _event_types()
    assert "challenge_reset" not in types
    from app.events import bus

    changed = bus.recent(types={"teams_changed"})
    assert len(changed) == 1
    assert changed[0]["data"]["action"] == "demo_removed"
    assert len(changed[0]["data"]["team_ids"]) == 2 and len(changed[0]["data"]["player_ids"]) == 4

    # Deux vrais joueurs liés → duo → le challenge démarre sans avoir à nettoyer quoi que ce soit
    real1 = _insert_real_player(engine, "Alice")
    real2 = _insert_real_player(engine, "Bob")
    team = _create_team(client, admin_headers, {"player_ids": [real1, real2]})["team"]
    assert team["name"] == "Duo Rouge"
    started = _start(client, admin_headers)
    assert started["challenge"]["status"] == "running" and started["warnings"] == []


def test_demo_removal_keeps_mixed_and_manual_empty_duos(client: TestClient, admin_headers: dict, engine) -> None:  # noqa: ANN001
    """Seuls les duos vidés PAR la suppression disparaissent : un duo mixte (1 démo + 1 réel) garde
    son vrai joueur, un duo vide créé à la main (emplacement) est conservé, le statut ne bouge pas."""
    demo = _register(client, *MIKE)["player"]
    real = _insert_real_player(engine, "Alice")
    mixed = _create_team(client, admin_headers, {"player_ids": [demo["id"], real]})["team"]
    placeholder = _create_team(client, admin_headers, {"name": "Duo libre"})["team"]
    demo_only = _create_team(client, admin_headers, {"player_ids": [_register(client, *LEA)["player"]["id"]]})["team"]
    assert client.get("/api/state").json()["challenge"]["status"] == "registration"

    result = _delete_demo(client, admin_headers)
    assert result["deleted"] == 2 and result["teams_removed"] == 1 and result["hint"] is None

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "registration"
    teams = {t["id"]: t for t in state["teams"]}
    assert set(teams) == {mixed["id"], placeholder["id"]}, "le duo 100 % démo disparaît, les autres restent"
    assert demo_only["id"] not in teams
    assert teams[mixed["id"]]["player_ids"] == [real]
    assert teams[placeholder["id"]]["player_ids"] == []
    assert [p["display_name"] for p in state["players"]] == ["Alice"]
    assert "challenge_reset" not in _event_types()


def test_demo_removal_in_drawn_state_keeps_status_when_a_duo_survives(
    client: TestClient, admin_headers: dict, engine
) -> None:  # noqa: ANN001
    """`drawn` : si au moins un duo subsiste après la suppression, le tirage reste valable."""
    _register(client, *MIKE)
    _register(client, *LEA)
    _admin_post(client, admin_headers, "/api/admin/draw")
    real = _insert_real_player(engine, "Alice")
    kept = _create_team(client, admin_headers, {"player_ids": [real]})["team"]

    result = _delete_demo(client, admin_headers)
    assert result["deleted"] == 2 and result["teams_removed"] == 1 and result["status"] == "drawn"
    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "drawn"
    assert [t["id"] for t in state["teams"]] == [kept["id"]]


def test_demo_removal_while_running_keeps_duos_and_hints_reset(
    client: TestClient, admin_headers: dict, engine
) -> None:  # noqa: ANN001
    """Challenge en cours : les duos sont figés (snapshots / parties intacts), rien d'autre n'est
    supprimé ; la réponse explique qu'il faut « Réinitialiser » pour recomposer les duos."""
    _, _, draw, _ = _setup_duo(client, admin_headers)
    team_id = draw["teams"][0]["id"]

    result = _delete_demo(client, admin_headers)
    assert result["deleted"] == 2 and result["teams_removed"] == 0 and result["status"] == "running"
    assert result["hint"] and "Réinitialiser" in result["hint"] and "en cours" in result["hint"]

    state = client.get("/api/state").json()
    assert state["challenge"]["status"] == "running"
    assert [t["id"] for t in state["teams"]] == [team_id] and state["teams"][0]["player_ids"] == []
    types = _event_types()
    assert "challenge_reset" not in types and "teams_changed" in types

    # Terminé : même garde-fou, message adapté (inscriptions closes → joueur démo inséré en base)
    _admin_post(client, admin_headers, "/api/admin/challenge/finish")
    from sqlmodel import Session

    from app.db.models import Player, utcnow

    with Session(engine) as session:
        session.add(Player(display_name="Sam", puuid="demo-late", team_id=team_id, linked_at=utcnow()))
        session.commit()
    result = _delete_demo(client, admin_headers)
    assert result["deleted"] == 1 and result["status"] == "finished"
    assert result["hint"] and "Réinitialiser" in result["hint"] and "terminé" in result["hint"]
    assert client.get("/api/state").json()["challenge"]["status"] == "finished"

    # Réinitialiser (en gardant les joueurs) débloque bien la recomposition des duos
    reset = _admin_post(client, admin_headers, "/api/admin/challenge/reset", {"keep_players": True})
    assert reset["challenge"]["status"] == "registration"
    assert client.get("/api/state").json()["teams"] == []


def test_html_pages_render(client: TestClient) -> None:
    """Chaque page HTML répond 200 avec la version du site et des fichiers statiques versionnés."""
    player = _register(client, *MIKE)["player"]
    for path in ("/", "/duos", "/dashboard", "/rankings", "/admin", f"/player/{player['id']}"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text[:200])
        assert 'class="footer-version"' in response.text, path
        assert "/static/css/app.css?v=" in response.text, path
        assert 'data-asset="' in response.text, path
    assert client.get("/player/999999").status_code == 404
    assert client.get("/nulle-part").status_code == 404


def test_solo_duo_can_start_with_warning(client: TestClient, admin_headers: dict) -> None:
    """Pour tester seul : un duo d'un seul joueur lié démarre, avec un avertissement."""
    p1 = _register(client, *MIKE)["player"]
    team = _admin_post(client, admin_headers, "/api/admin/teams", {"player_ids": [p1["id"]]}, expected=201)["team"]
    started = _admin_post(client, admin_headers, "/api/admin/challenge/start")
    assert started["challenge"]["status"] == "running"
    assert started["warnings"] == [f"Le duo {team['name']} n'a qu'un joueur (Mike)."]


def test_missing_tzdata_falls_back_to_utc(
    client: TestClient, admin_headers: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Windows sans le paquet tzdata : `ZoneInfo("Europe/Paris")` échoue. Les pages de stats doivent
    rester à 200 (repli UTC, journalisé une seule fois) et l'Admin être prévenu au démarrage."""
    import app.config as config

    def _no_tz_database(key: str) -> ZoneInfo:
        raise ZoneInfoNotFoundError(f"No time zone found with key {key}")

    monkeypatch.setattr(config, "ZoneInfo", _no_tz_database)
    settings = config.reload_settings()
    assert settings.timezone == "Europe/Paris"
    p1 = _register(client, *MIKE)["player"]
    p2 = _register(client, *LEA)["player"]
    _admin_post(client, admin_headers, "/api/admin/teams", {"player_ids": [p1["id"], p2["id"]]}, expected=201)
    with caplog.at_level(logging.WARNING, logger="pekin.config"):
        for path in ("/api/duos", "/api/leaderboard", f"/api/players/{p1['id']}", "/api/state"):
            response = client.get(path)
            assert response.status_code == 200, (path, response.text[:200])
        assert settings.tz is timezone.utc and settings.tz_fallback is True
    tz_logs = [r for r in caplog.records if r.name == "pekin.config" and "tzdata" in r.getMessage()]
    assert len(tz_logs) == 1, "l'avertissement de repli doit être journalisé une seule fois"
    started = _admin_post(client, admin_headers, "/api/admin/challenge/start")
    assert started["challenge"]["status"] == "running"
    assert started["warnings"] == [
        "Fuseau horaire Europe/Paris introuvable : installe le paquet tzdata (relance PekinExpress.bat). "
        "En attendant, les journées sont comptées en UTC."
    ]


def test_timezone_resolved_once_without_fallback() -> None:
    """Cas nominal : le fuseau est résolu et mémorisé, sans avertissement ni repli."""
    from app.config import get_settings

    settings = get_settings()
    assert settings.tz is settings.tz and settings.tz.key == "Europe/Paris"  # type: ignore[attr-defined]
    assert settings.tz_fallback is False


def test_recent_events_polling(client: TestClient, admin_headers: dict) -> None:
    """Interrogation des nouveautés : pas de rejeu au premier appel, puis seulement les nouveaux événements."""
    first = client.get("/api/events/recent").json()
    assert first["events"] == [] and "last_id" in first
    assert first["hello"]["asset_version"] and first["hello"]["challenge_status"] == "registration"
    since = first["last_id"]
    _register(client, *MIKE)
    data = client.get(f"/api/events/recent?since={since}").json()
    types = [e["type"] for e in data["events"]]
    assert "player_registered" in types and data["last_id"] > since
    assert client.get(f"/api/events/recent?since={data['last_id']}").json()["events"] == []


def test_recent_events_after_restart_reports_lower_last_id(client: TestClient) -> None:
    """Après un redémarrage le bus repart à 1 : un onglet qui demande `since=230` doit voir le vrai
    `last_id` (plus petit) pour se recaler dessus, sans qu'on lui rejoue l'historique du nouveau processus."""
    from app.events import bus

    previous_counter = bus._counter  # noqa: SLF001
    bus._counter = 0  # noqa: SLF001 — nouveau processus
    try:
        for _ in range(3):
            bus.publish("poll_done", {})
        data = client.get("/api/events/recent?since=230").json()
        assert data["events"] == [] and data["last_id"] == 3
        bus.publish("live_start", {"player_id": 1, "display_name": "Alice"})
        data = client.get("/api/events/recent?since=3").json()
        assert [e["type"] for e in data["events"]] == ["live_start"] and data["last_id"] == 4
    finally:
        bus._counter = max(previous_counter, bus._counter)  # noqa: SLF001


def test_demo_fill_race_format_brings_six_duos(client: TestClient, admin_headers: dict) -> None:
    assert client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers).status_code == 200
    players = client.post("/api/demo/fill").json()["players"]
    assert len(players) == 12 and all(p["is_linked"] for p in players)
    # Places réduites à 10 : la démo s'arrête là
    client.patch("/api/admin/challenge", json={"max_players": 10}, headers=admin_headers)
    assert len(client.post("/api/demo/fill").json()["players"]) == 12  # déjà inscrits : rien de plus
