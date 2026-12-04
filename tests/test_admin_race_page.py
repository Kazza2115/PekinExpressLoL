"""Page Admin (format « race ») : section Course, entrée Roue des duos, choix du format à la
réinitialisation. Le comportement est vérifié dans un navigateur ; ici, les points d'accroche que
le JavaScript de la page suppose côté serveur."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
ADMIN_JS = (ROOT / "app" / "static" / "js" / "admin.js").read_text(encoding="utf-8")


def test_admin_page_has_the_course_and_wheel_sections(client: TestClient):
    page = client.get("/admin")
    assert page.status_code == 200
    html = page.text
    assert "/static/css/admin-race.css" in html
    for anchor in ('id="course"', 'data-format="race"', 'data-format="classic"', 'id="ar-settings"',
                   'id="ar-generate"', 'id="ar-stages"', 'id="ar-add"', 'id="roue-admin"', 'id="btn-team-wheel"'):
        assert anchor in html, anchor
    assert html.count('href="/roue"') >= 2  # entrée « Roue des duos » et bouton de la section Duos
    assert (ROOT / "app" / "static" / "css" / "admin-race.css").is_file()


def test_admin_js_uses_the_race_endpoints_it_needs(client: TestClient, admin_headers: dict):
    for route in ("/api/admin/race/stages/generate", "/api/admin/race/stages/${s.number}",
                  "/api/admin/race/stages/${number}", "'/api/admin/race/stages'", "'/api/admin/race'", "'/api/wheel'"):
        assert route in ADMIN_JS, route
    # Les réglages lus par la page existent bien dans la réponse de l'API
    config = client.get("/api/admin/race", headers=admin_headers).json()
    for key in ("format", "stage_points", "mission_points", "monument_points", "games_per_day", "duo_rank_check",
                "stages", "missions", "monuments", "cities"):
        assert key in config, key
    assert "max_tier_gap" in client.get("/api/wheel").json()
    monument = config["monuments"][0]
    assert {"key", "title", "landmark", "city", "rule", "params", "bounds"} <= set(monument)


def test_reset_dialog_sends_the_chosen_format(client: TestClient, admin_headers: dict):
    # Le choix est recopié dans un champ caché « format » (App.confirm lit tous les champs nommés)
    assert '<input type="hidden" name="format" value="race">' in ADMIN_JS
    assert "body: { keep_players: !!res.form.keep_players, format }" in ADMIN_JS
    r = client.post("/api/admin/challenge/reset", headers=admin_headers, json={"keep_players": True, "format": "classic"})
    assert r.status_code == 200 and r.json()["challenge"]["format"] == "classic"
    r = client.post("/api/admin/challenge/reset", headers=admin_headers, json={"keep_players": True, "format": "race"})
    assert r.json()["challenge"]["format"] == "race"
    assert len(client.get("/api/admin/race", headers=admin_headers).json()["stages"]) == 5
