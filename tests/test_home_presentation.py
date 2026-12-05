"""Accueil de la course (format « race ») : la page de présentation de l'édition (hero, sections de la
course, fiches malus, coureurs, roue des duos intégrée), /roue inchangée, accueil classique inchangé,
/regles et ses fiches malus, et rendu `RaceSections` (node) : fiches complètes, texte échappé."""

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

from app.api.routes_pages import race_catalogue
from app.db.models import Challenge, Edition, utcnow
from app.services import malus, race
from tests.test_race_engine import add_stages

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("js") / "race_sections_harness.js"

# Sections de la présentation : id → section rendue par RaceSections (data-section), None si serveur
SECTIONS = {
    "pe-hero": None, "pe-toc": None, "course": None, "principe": "oneliner", "route": "route",
    "etape": "steps", "points": "points", "monuments": "monuments", "missions": "missions",
    "malus": "malus", "essentiel": "essentiel", "coureurs": None, "roue": None, "arrivee": "cta",
}
HOSTILE = '<img src=x onerror="alert(1)">'


def _ok(response, code: int = 200) -> dict:
    assert response.status_code == code, response.text
    return response.json()


@pytest.fixture
def race_home(client: TestClient, admin_headers: dict) -> str:
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    return client.get("/").text


def _embedded(html: str, element_id: str) -> dict:
    match = re.search(rf'<script type="application/json" id="{element_id}">(.*?)</script>', html, re.S)
    assert match, element_id
    return json.loads(match.group(1))


def _between(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i:html.index(end, i)]


# --------------------------------------------------------------------------- #
# Accueil « race » : la page de présentation
# --------------------------------------------------------------------------- #


def test_race_home_has_every_section_once(race_home: str):
    html = race_home
    assert re.search(r'<div class="pe-home" id="pe-home" data-status="registration" data-edition="1"', html)
    for element_id, section in SECTIONS.items():
        assert html.count(f'id="{element_id}"') == 1, element_id
        if section:
            assert re.search(rf'id="{element_id}" data-section="{section}"', html), element_id
    # Sommaire : chaque pastille vise une section de la page
    toc = _between(html, 'id="pe-toc-links"', "</div>")
    targets = re.findall(r'data-target="([\w-]+)"', toc)
    assert targets and set(targets) <= set(SECTIONS)
    assert "malus" in targets and "roue" in targets and "coureurs" in targets
    assert 'id="pe-present-toggle"' in html
    # Hero rendu côté serveur (lisible avant le JS), titré par la route
    assert re.search(r'<h1 class="rg-title" id="hero-name">La course de .+ à .+</h1>', html)
    assert "Nouveauté : les fiches malus" in html
    # Inscription et places : mêmes ids que l'accueil classique (home.js)
    for element_id in ("register-form", "register-card", "players-section", "slots", "duos-section",
                       "duos-grid", "hero-status", "hero-count", "hero-cta", "home-root", "home-side"):
        assert html.count(f'id="{element_id}"') == 1, element_id


def test_race_home_embeds_the_catalogue_and_loads_the_presentation(race_home: str):
    html = race_home
    data = _embedded(html, "home-catalogue")
    assert data["malus"] == json.loads(json.dumps(malus.catalogue()))
    assert {card["key"] for card in data["malus"]["cards"]} == {card.key for card in malus.CARDS}
    assert data["missions"] and data["monuments"]
    head = html[:html.index("</head>")]
    assert "/static/css/roue.css" in head and "/static/css/presentation.css" in head
    order = [html.index(f"/static/js/{name}") for name in ("race-ui.js", "race-sections.js", "home.js", "roue.js")]
    assert order == sorted(order)


def test_race_home_embeds_the_wheel_once_with_folded_organizer(client: TestClient, race_home: str):
    html = race_home
    roue_ids = set(re.findall(r'id="(roue-[\w-]+)"', client.get("/roue").text))
    assert {"roue-status", "roue-sub", "roue-svg", "roue-org", "roue-gate", "roue-draft"} <= roue_ids
    for element_id in roue_ids:
        assert html.count(f'id="{element_id}"') == 1, element_id
    roue = html[html.index('id="roue"'):]
    assert 'id="roue-status"' in roue and 'id="roue-sub"' in roue  # en-tête de la section, pour roue.js
    # Espace organisateur et tableau des bans : deux <details> fermés, les bans dans le second
    assert re.search(r'<details class="pe-org" id="pe-org">\s*<summary class="pe-fold-summary">Espace organisateur', html)
    assert re.search(
        r'<details class="roue-secret pe-secret" id="roue-secret">\s*<summary class="roue-secret-summary pe-fold-summary">Bans et préférences',
        html,
    )
    assert not re.search(r"<details[^>]*\bopen\b[^>]*id=\"(pe-org|roue-secret)\"", html)
    org = _between(html, 'id="pe-org"', 'id="arrivee"')
    assert org.index('id="roue-org"') < org.index('id="roue-secret"') < org.index('id="roue-braved"') < org.index('id="roue-draft"')
    assert '<h3 id="roue-org-title">Organisateur</h3>' in html
    # Les choix ne sont jamais dans la page servie : le tableau est vide, rempli volet ouvert par roue.js
    assert re.search(r'<div class="roue-draft" id="roue-draft" role="table" aria-label="Bans et préférences"></div>', html)


def test_race_home_kicker_counts_archived_editions(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    html = client.get("/").text
    assert "· édition 1</span>" in html and "de l’édition" not in html
    session.add(Edition(number=1, name="Pékin Express LoL", payload="{}"))
    session.commit()
    html = client.get("/").text
    assert re.search(r'<span class="rg-kicker" id="pe-kicker">[^<]+ · édition 2</span>', html)
    assert 'data-edition="2"' in html and "Nouveauté de l’édition 2 : les fiches malus" in html


def test_race_home_title_follows_the_planned_stages(client: TestClient, admin_headers: dict, session: Session):
    add_stages(session, 3, first=utcnow().replace(microsecond=0) + timedelta(days=2))
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))  # garde ces étapes
    cities = [race.default_stage_spec(n)[0] for n in (1, 3)]
    html = client.get("/").text
    assert f'id="hero-name">La course de {cities[0]} à {cities[1]}</h1>' in html
    assert "3 soirs, 3 villes" in html
    # Première étape datée : le bandeau de la course est visible dès les inscriptions
    assert re.search(r'<section class="pe-section" id="course" aria-label="La course en ce moment">', html)


def test_race_home_status_drives_the_layout(client: TestClient, admin_headers: dict, session: Session):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    html = client.get("/").text
    assert re.search(r'id="course" aria-label="La course en ce moment" hidden>', html)  # route non datée
    challenge = session.exec(select(Challenge)).first()
    assert challenge is not None
    challenge.status = "drawn"
    session.add(challenge)
    session.commit()
    assert 'data-status="drawn"' in client.get("/").text
    css = (STATIC / "css" / "presentation.css").read_text(encoding="utf-8")
    assert '.pe-home[data-status="drawn"] > #roue { order: 3; }' in css
    assert '.pe-home[data-status="running"] > #coureurs { order: 3; }' in css


# --------------------------------------------------------------------------- #
# /roue, accueil classique et /regles : inchangés (ou presque)
# --------------------------------------------------------------------------- #


def test_roue_page_is_unchanged(client: TestClient, admin_headers: dict):
    for fmt in ("classic", "race"):
        _ok(client.patch("/api/admin/race", json={"format": fmt}, headers=admin_headers))
        html = client.get("/roue").text
        assert 'data-page="roue"' in html and '<h2 id="roue-org-title">Organisateur</h2>' in html
        for absent in ('id="pe-org"', "pe-secret", "presentation.css", "race-sections.js", "home.js"):
            assert absent not in html, (fmt, absent)
        assert html.count('id="roue-status"') == 1 and html.count('id="roue-draft"') == 1
        # Les bans et préférences dans un volet secret fermé, comme sur l'accueil
        assert re.search(r'<details class="roue-secret" id="roue-secret">\s*<summary class="roue-secret-summary">Bans et préférences', html)
        assert html.index('id="roue-secret"') < html.index('id="roue-draft"')


def test_classic_home_is_unchanged(client: TestClient):
    html = client.get("/").text  # format classique par défaut
    assert 'id="pe-home"' not in html and "presentation.css" not in html
    assert "/static/js/race-sections.js" not in html and "/static/js/roue.js" not in html
    assert "games par jour max" in html and '<h1 id="hero-name">' in html
    for element_id in ("hero-status", "hero-count", "hero-cta", "register-form", "register-card", "slots",
                       "duos-section", "duos-grid", "players-section", "home-root", "home-side"):
        assert html.count(f'id="{element_id}"') == 1, element_id
    assert html.index("/static/js/race-ui.js") < html.index("/static/js/home.js")
    assert '"retour_a_l_envoyeur"' in html  # catalogue intégré dans les deux formats


def test_regles_shares_the_sections_and_the_malus_catalogue(client: TestClient):
    html = client.get("/regles").text
    order = [html.index(f"/static/js/{name}") for name in ("race-ui.js", "race-sections.js", "regles.js")]
    assert order == sorted(order)
    assert "/static/css/presentation.css" in html[:html.index("</head>")]
    data = _embedded(html, "regles-catalogue")
    assert len(data["malus"]["cards"]) == len(malus.CARDS)
    assert client.get("/static/js/race-sections.js").status_code == 200
    assert client.get("/static/css/presentation.css").status_code == 200


# --------------------------------------------------------------------------- #
# Rendu RaceSections (node)
# --------------------------------------------------------------------------- #


def _render(payload: dict) -> dict:
    assert NODE is not None
    result = subprocess.run(
        [NODE, str(HARNESS), str(STATIC / "js" / "race-ui.js"), str(STATIC / "js" / "race-sections.js")],
        # Clés triées, comme le filtre `tojson` de Jinja qui intègre le catalogue aux pages
        input=json.dumps(payload, sort_keys=True), capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def _state(players: int) -> dict:
    return {
        "challenge": {"name": "Pékin Express LoL", "status": "registration", "format": "race"},
        "players": [{"id": i, "display_name": f"J{i}", "active": True, "is_linked": True} for i in range(players)],
        "teams": [],
    }


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
@pytest.mark.parametrize("page", ["home", "regles"])
def test_sections_render_every_malus_card(page: str):
    catalogue = race_catalogue()
    out = _render({"catalogue": catalogue, "state": _state(5), "race": None, "page": page,
                   "edition": 2, "kickers": page == "home", "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert 'id="rg-malus-title"' in html and "Les fiches malus" in html
    cards = catalogue["malus"]["cards"]
    assert html.count('<article class="mc-card') == len(cards) == len(malus.CARDS) == 17
    for card in cards:
        for field in ("name", "tagline", "effect", "duration", "penalty", "check_label"):
            assert _esc(card[field]) in html, (card["key"], field)
        if card.get("choice"):
            assert _esc(card["choice"]) in html, card["key"]
        assert _esc(card["check_rule"]) not in html, card["key"]  # contrôle de l'orga : jamais affiché
    for rules in catalogue["malus"]["rules"].values():
        for rule in rules:
            assert _esc(rule) in html
    # Classées par rareté (ordre des raretés du catalogue, en liste : les clés du JSON intégré sont
    # triées), puis dans l'ordre du catalogue
    rarity_order = catalogue["malus"]["order"]["rarity"]
    assert rarity_order == list(malus.RARITY_LABELS) and rarity_order[-1] == malus.RARITY_LEGENDARY
    expected = sorted(cards, key=lambda card: (rarity_order.index(card["rarity"]), cards.index(card)))
    shown = re.findall(r'<h3 class="mc-name" id="[^"]+">(.*?)</h3>', html)
    assert shown == [_esc(card["name"]) for card in expected]
    assert ("rg-kicker" in html) is (page == "home")
    assert all(out["sections"][name] for name in ("oneliner", "steps", "points", "monuments", "missions", "cta"))
    assert out["sections"]["route"] == ""  # la carte attend GET /api/race
    assert '"/roue"' in out["sections"]["cta"] if page == "regles" else '"#coureurs"' in out["sections"]["cta"]
    # Chiffres clés : le décompte suit le catalogue (rien en dur)
    parades = sum(1 for card in cards if card["kind"] == malus.KIND_PROTECTION)
    assert f"{len(cards)} fiches" in out["stats"] and "5 joueurs" in out["stats"]
    # Nombre et mot insécables : « 2 parades » n'est jamais coupé en fin de ligne
    assert f"malus : {len(cards) - parades}\u00a0pièges, {parades}\u00a0parades" in out["stats"]
    assert "Nouveauté de l’édition 2 : les fiches malus" in out["lead"]
    # Les protections ne se vérifient pas avec les stats (seule l'heure compte) : pas de puce
    for card in cards:
        body = _between(html, f'aria-labelledby="mc-{card["key"].replace("_", "-")}">', "</article>")
        assert ("mc-foot" in body) is (card["kind"] != malus.KIND_PROTECTION), card["key"]
    # Une légendaire ne se riposte qu'avec l'Assurance tous risques, et le joueur visé déclare ses
    # champions non possédés
    assert ("riposter jusqu’au départ, et contre une légendaire seulement avec la fiche Assurance tous risques."
            in out["sections"]["steps"])
    assert "(et les champions que vous ne possédez pas, si une légendaire vous en impose)" in out["sections"]["oneliner"]
    assert "la légendaire" not in json.dumps(out, ensure_ascii=False)


def _count(n: int, label: str) -> str:
    """Même accord que countLabel (race-sections.js) : « 3 légendaires », « 8 communes », « 14 malus »."""
    word = label.lower()
    return f"{n} {word}s" if n >= 2 and not word.endswith(("s", "x")) else f"{n} {word}"


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_legendary_card_chips_and_guide():
    catalogue = race_catalogue()
    data = catalogue["malus"]
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    # Classe de rareté sûre malgré l'accent : « épique » → is-epique, « légendaire » → is-legendaire
    classes = re.findall(r'<article class="mc-card ([^"]+)"', html)
    assert len(classes) == len(data["cards"]) and all(re.fullmatch(r"[a-z0-9 -]+", c) for c in classes)
    assert sum("is-legendaire" in c for c in classes) == 3 and sum("is-epique" in c for c in classes) == 3
    assert classes[-3:] == ["is-legendaire is-malus"] * 3  # les légendaires ferment la grille
    assert classes[-6:-3] == ["is-epique is-malus", "is-epique is-malus", "is-epique is-protection"]
    for key in malus.LEGENDARY_KEYS:
        slug = key.replace("_", "-")
        assert f'<article class="mc-card is-legendaire is-malus" role="listitem" aria-labelledby="mc-{slug}">' in html
    legendary = [card for card in data["cards"] if card["rarity"] == malus.RARITY_LEGENDARY]
    epic = next(card for card in data["cards"] if card["rarity"] == malus.RARITY_EPIC)
    assert f'<span class="mc-rarity">{_esc(legendary[0]["rarity_label"])}</span>' in html
    assert '<span class="mc-rarity">Épique</span>' in html and epic["rarity_label"] == "Épique"
    # Une puce par rareté, dans l'ordre du catalogue, et une puce par sorte (pièges, parades)
    chips = re.findall(r'<span class="chip chip-lg mc-chip is-([a-z0-9-]+)">([^<]+)</span>', html)
    labels = data["labels"]["rarity"]
    expected = [(key, _count(sum(1 for c in data["cards"] if c["rarity"] == key), labels[key]))
                for key in data["order"]["rarity"]]
    assert [(slug, text) for slug, text in chips] == [
        (key.replace("é", "e"), text) for key, text in expected
    ] == [("commune", "8 communes"), ("rare", "3 rares"), ("epique", "3 épiques"), ("legendaire", "3 légendaires")]
    # Le total en neutre : les légendaires gardent la seule puce dorée
    assert '<span class="chip chip-lg">17 fiches</span>' in html and "chip-gold" not in _between(html, '<div class="mc-count">', "</div>")
    assert '<span class="chip chip-lg">14 malus · 3 protections</span>' in html
    # Mode d'emploi des légendaires : replié sous la grille, leurs emojis, chaque question et sa réponse
    guide = _between(html, '<details class="mc-guide is-legendaire">', "</details>")
    assert html.index('<div class="mc-grid"') < html.index('<details class="mc-guide')
    assert html.count('<details class="mc-guide') == 1
    assert "<details" in html and " open" not in guide.split(">")[0]
    assert _esc(data["legendary"]["title"]) in guide
    emojis = " ".join(card["emoji"] for card in legendary)
    assert f'<span class="mc-guide-emoji" aria-hidden="true">{_esc(emojis)}</span>' in guide
    assert '<span class="mc-guide-rarity">Légendaire</span>' in guide
    assert guide.count("<li>") == len(data["legendary"]["rules"]) == len(malus.LEGENDARY_GUIDE)
    for rule in data["legendary"]["rules"]:
        assert f'<li><strong>{_esc(rule["title"])}</strong> : {_esc(rule["text"])}</li>' in guide


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_guide_follows_the_legendaries_of_the_catalogue():
    """Le mode d'emploi s'affiche dès qu'une légendaire est au catalogue (ses emojis seulement), et
    l'ancienne forme du catalogue (`legendary.key`, une seule clé) marche encore."""
    catalogue = race_catalogue()
    data = catalogue["malus"]
    data["cards"] = [card for card in data["cards"] if card["key"] != "lune_de_miel"]
    html = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                    "kickers": True, "maxPlayers": 12})["sections"]["malus"]
    assert '<span class="mc-guide-emoji" aria-hidden="true">🗺️ 🚌</span>' in html
    data["legendary"].pop("keys")
    data["legendary"]["key"] = "circuit_impose"
    html = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                    "kickers": True, "maxPlayers": 12})["sections"]["malus"]
    assert '<span class="mc-guide-emoji" aria-hidden="true">🚌</span>' in html


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_without_the_legendary_card_hide_its_chip_and_guide():
    catalogue = race_catalogue()
    data = catalogue["malus"]
    data["cards"] = [card for card in data["cards"] if card["rarity"] != malus.RARITY_LEGENDARY]
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert "mc-guide" not in html and "is-legendaire" not in html and "légendaire</span>" not in html
    assert html.count('<article class="mc-card') == len(data["cards"]) == 14
    assert "14 fiches" in out["stats"] and "malus : 11\u00a0pièges, 3\u00a0parades" in out["stats"]
    # Sans légendaire au catalogue, la riposte n'a pas d'exception
    assert "riposter jusqu’au départ." in out["sections"]["steps"] and "légendaire" not in out["sections"]["steps"]
    assert "ne possédez pas" not in out["sections"]["oneliner"]
    # Légendaires sans leur parade au catalogue : jamais de riposte contre elles
    catalogue = race_catalogue()
    catalogue["malus"]["cards"] = [c for c in catalogue["malus"]["cards"] if c["key"] != "assurance_tous_risques"]
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    assert "riposter jusqu’au départ, sauf contre une légendaire." in out["sections"]["steps"]


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_kind_chip_follows_the_catalogue_order():
    """L'ordre des sortes vient de catalogue()["order"]["kind"], pas de la première fiche affichée."""
    catalogue = race_catalogue()
    cards = catalogue["malus"]["cards"]
    # Une protection en tête des communes : la puce garde « malus » d'abord
    cards.sort(key=lambda card: card["kind"] != malus.KIND_PROTECTION)
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert re.findall(r'<h3 class="mc-name" id="[^"]+">(.*?)</h3>', html)[0] == _esc(malus.get_card("amulette").name)
    assert '<span class="chip chip-lg">14 malus · 3 protections</span>' in html


def test_presentation_css_follows_the_catalogue():
    """Chaque rareté du catalogue a sa couleur (classes sans accent), et les légendaires se distinguent,
    sans animation pour qui la refuse. (17 fiches : un nombre premier, la grille ne peut plus tomber
    juste ; elle garde au plus 4 colonnes.)"""
    css = (STATIC / "css" / "presentation.css").read_text(encoding="utf-8")
    columns = [int(n) for n in re.findall(r"\.mc-grid \{ grid-template-columns: repeat\((\d+),", css)]
    assert columns and all(2 <= n <= 4 for n in columns), columns
    for rarity in ("rare", "epique", "legendaire"):
        assert f".mc-card.is-{rarity}" in css and f".mc-chip.is-{rarity}" in css, rarity
    assert ".mc-card.is-legendaire {" in css and ".mc-card.is-legendaire::after" in css
    reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".mc-card.is-legendaire::after { animation: none" in reduced
    # Le mode présentation garde le cadre or des légendaires
    assert ".is-present .mc-card:not(.is-legendaire) { border-color" in css


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_escape_the_catalogue_text():
    catalogue = race_catalogue()
    data = catalogue["malus"]
    data["intro"] = HOSTILE
    data["rules"] = {key: [HOSTILE] for key in data["rules"]}
    data["legendary"]["title"] = HOSTILE
    data["legendary"]["rules"] = [{"title": HOSTILE, "text": HOSTILE}]
    for card in data["cards"]:
        for field in ("emoji", "name", "tagline", "effect", "duration", "penalty", "choice", "check_label",
                      "kind_label", "rarity_label"):
            card[field] = HOSTILE
        card["rarity"] = HOSTILE
        card["kind"] = HOSTILE
    for item in catalogue["missions"] + catalogue["monuments"]:
        for key in ("title", "rule", "city", "landmark"):
            if key in item:
                item[key] = HOSTILE
    state = _state(3)
    state["challenge"]["name"] = HOSTILE
    state["players"][0]["display_name"] = HOSTILE
    out = _render({"catalogue": catalogue, "state": state, "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    for name, html in out["sections"].items():
        assert "<img" not in html and "onerror=\"" not in html, name
    assert "&lt;img" in out["sections"]["malus"]
    assert "<img" not in out["stats"]
    # Rareté hostile : la classe CSS reste un mot sûr ; le mode d'emploi est échappé lui aussi
    assert re.findall(r'<article class="mc-card ([^"]+)"', out["sections"]["malus"])[0] == "is-img-src-x-onerror-alert-1 is-img-src-x-onerror-alert-1"
    guide_cards = [card for card in data["cards"] if card["key"] in data["legendary"]["keys"]]
    assert guide_cards and "mc-guide" in out["sections"]["malus"]


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_show_card_backs_without_catalogue():
    catalogue = race_catalogue()
    catalogue.pop("malus")
    out = _render({"catalogue": catalogue, "state": _state(0), "race": None, "page": "home", "edition": 1,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert "Les fiches malus seront dévoilées avant le départ." in html and "mc-back" in html
    assert "Nouveauté" not in out["lead"] and "fiches" not in out["stats"]


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_sections_malus_summary_blank_game_and_labels():
    catalogue = race_catalogue()
    data = catalogue["malus"]
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    # « En bref » : le principe en trois lignes, avant le détail des règles
    summary = _between(html, '<div class="mc-summary">', "</ol>")
    assert len(data["summary"]) == 3 and all(_esc(line) in summary for line in data["summary"])
    # La partie blanche est définie une seule fois, en note, puis seulement nommée sur les fiches
    assert f'<p class="rg-note mc-blank">{_esc(data["blank_game"])}</p>' in html
    assert html.count(_esc(data["blank_game"])) == 1
    # Libellés : « Quand la jouer » pour les protections, intitulé propre à l'Auto-stop
    protections = [card for card in data["cards"] if card["kind"] == malus.KIND_PROTECTION]
    assert html.count("Quand la jouer") == len(protections) == 3
    auto_stop = malus.get_card("auto_stop")
    assert auto_stop is not None and auto_stop.penalty_label == "À savoir"
    assert "À savoir" in html
    # La journée type annonce les fiches dévoilées, sur une grille de 4 cartes
    steps = out["sections"]["steps"]
    assert "Les fiches malus sont dévoilées" in steps and "rg-cards rg-cards-4" in steps


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
@pytest.mark.parametrize("edition", [1, 2, 3])
def test_sections_mention_previous_editions_only_when_there_are_some(edition: int):
    out = _render({"catalogue": race_catalogue(), "state": _state(12), "race": None, "page": "home",
                   "edition": edition, "kickers": True, "maxPlayers": 12})
    essentiel, cta = out["sections"]["essentiel"], out["sections"]["cta"]
    assert ("édition précédente" in essentiel) is (edition > 1)
    assert ("à côté de l’édition 1" in cta) is (edition == 2)
    assert ("à côté des éditions précédentes" in cta) is (edition >= 3)
    if edition == 1:
        assert "à côté de" not in cta and "emporte l’édition 1" in cta  # aucune édition avant la 1re


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_typo_applies_french_spacing_idempotently():
    nbsp, nnbsp = " ", " "
    cases = {
        "Départ : 17 h": f"Départ{nbsp}: 17{nbsp}h",
        "Qui voulait qui ? Personne !": f"Qui voulait qui{nnbsp}? Personne{nnbsp}!",
        "une « partie blanche »": f"une «{nnbsp}partie blanche{nnbsp}»",
        "l'étape ; ensuite": f"l’étape{nnbsp}; ensuite",
        "20 LP, 3 pts, 50 % et 10 min": f"20{nbsp}LP, 3{nbsp}pts, 50{nbsp}% et 10{nbsp}min",
        "5 heures, 2 hivers": "5 heures, 2 hivers",  # « h » suivi d'une lettre : pas une unité
        "ven. 17 h → 23 h · Genève": f"ven. 17{nbsp}h{nbsp}→ 23{nbsp}h{nbsp}· Genève",
        "17:00 et https://exemple.fr": "17:00 et https://exemple.fr",
    }
    out = _render({"catalogue": race_catalogue(), "state": _state(0), "race": None, "page": "home",
                   "edition": 2, "kickers": True, "maxPlayers": 12, "typo": list(cases)})
    assert out["typo"] == list(cases.values())
    again = _render({"catalogue": race_catalogue(), "state": _state(0), "race": None, "page": "home",
                     "edition": 2, "kickers": True, "maxPlayers": 12, "typo": out["typo"]})
    assert again["typo"] == out["typo"]


def test_home_full_registration_note_and_typography_hooks(race_home: str):
    assert 'id="pe-full-note" hidden' in race_home and "Préviens l’organisateur" in race_home
    js = (STATIC / "js" / "home.js").read_text(encoding="utf-8")
    assert "Sections.typography(peRoot)" in js
    assert "Sections.typography(root)" in (STATIC / "js" / "regles.js").read_text(encoding="utf-8")


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
@pytest.mark.parametrize("page", ["home", "regles"])
def test_final_button_never_offers_to_join_once_duos_are_drawn(page: str):
    """Duos formés (course complète) : « Voir les duos », jamais « Rejoindre la course »."""
    state = _state(12)
    state["challenge"]["status"] = "drawn"
    state["teams"] = [{"id": t, "name": f"Duo {t}", "player_ids": [2 * t, 2 * t + 1]} for t in range(6)]
    out = _render({"catalogue": race_catalogue(), "state": state, "race": None, "page": page,
                   "edition": 2, "kickers": page == "home", "maxPlayers": 12})
    cta = out["sections"]["cta"]
    assert "Rejoindre la course" not in cta and "Voir les duos" in cta
    # Inscriptions complètes sans duos : « Voir les coureurs » ; places libres : « Rejoindre la course »
    full = _render({"catalogue": race_catalogue(), "state": _state(12), "race": None, "page": page,
                    "edition": 2, "kickers": False, "maxPlayers": 12})["sections"]["cta"]
    assert "Voir les coureurs" in full and "Rejoindre la course" not in full
    open_ = _render({"catalogue": race_catalogue(), "state": _state(5), "race": None, "page": page,
                     "edition": 2, "kickers": False, "maxPlayers": 12})["sections"]["cta"]
    assert "Rejoindre la course" in open_


def test_start_button_is_reserved_to_the_organizer():
    """Le bouton « Démarrer » de l'accueil course n'est rendu que si l'organisateur est connecté."""
    source = (STATIC / "js" / "home.js").read_text(encoding="utf-8")
    assert "App.getAdminPassword() ? '<button type=\"button\" class=\"btn btn-lg pe-present-hide\" id=\"cta-start\">" in source
    assert "document.addEventListener('pekin:organizer'" in source
    roue = (STATIC / "js" / "roue.js").read_text(encoding="utf-8")
    assert roue.count("new CustomEvent('pekin:organizer'") == 2  # unlock + lock


# --------------------------------------------------------------------------- #
# La caisse Fret Express en démonstration (section des fiches malus)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
@pytest.mark.parametrize("page", ["home", "regles"])
def test_malus_section_has_the_crate_demo(page: str):
    catalogue = race_catalogue()
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": page, "edition": 2,
                   "kickers": page == "home", "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert html.count('<div class="cx-demo" data-caisse-demo>') == 1
    assert html.count('<div class="cx-demo-stage"></div>') == 1
    # Après la note sur la partie blanche, avant la grille des fiches (toujours 17)
    assert html.index("mc-blank") < html.index("cx-demo") < html.index('<div class="mc-grid"')
    assert html.count('<article class="mc-card') == len(malus.CARDS) == 17
    demo = _between(html, '<div class="cx-demo"', '<div class="mc-grid"')
    assert '<h3 class="cx-demo-title">La caisse Fret Express</h3>' in demo
    assert ('<span class="rg-kicker">Comment on gagne une fiche</span>' in demo) is (page == "home")
    assert demo.count('<li class="cx-kind"') == len(malus.CRATE_KINDS) == 3
    for kind in malus.CRATE_KINDS:
        assert f'data-kind="{kind.key}"' in demo and _esc(kind.name) in demo
    assert "60 % commune · 24 % rare · 10 % épique · 6 % légendaire" in demo
    assert "40 % commune · 32 % rare · 16 % épique · 12 % légendaire" in demo
    assert "70 % rare · 18 % épique · 12 % légendaire" in demo  # la part nulle (commune du monument) n'est pas affichée
    # Une barre par sorte, une part par rareté non nulle (classe sans accent)
    assert demo.count('<span class="is-epique" style="--pct:') == 3
    assert 'style="--pct:0"' not in demo
    assert "Démo : rien n’est gagné, rien n’est compté." in demo and 'href="/caisse"' in demo
    # Le déroulé d'une étape annonce l'ouverture des caisses à l'arrivée
    assert "Une fois le classement corrigé publié, les caisses s’ouvrent en direct : une caisse par duo qui a joué (sauf à l’arrivée finale)." in out["sections"]["steps"]


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_malus_section_without_crates_has_no_demo():
    catalogue = race_catalogue()
    catalogue["malus"].pop("crates")
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    assert "cx-demo" not in out["sections"]["malus"] and "data-caisse-demo" not in out["sections"]["malus"]
    assert out["sections"]["malus"].count('<article class="mc-card') == 17
    assert "les caisses s’ouvrent" not in out["sections"]["steps"]


@pytest.mark.skipif(NODE is None, reason="node introuvable : test du front ignoré")
def test_crate_demo_escapes_the_catalogue():
    catalogue = race_catalogue()
    catalogue["malus"]["crates"]["name"] = HOSTILE
    for kind in catalogue["malus"]["crates"]["kinds"]:
        for field in ("key", "emoji", "name", "who"):
            kind[field] = HOSTILE
        for odd in kind["odds"]:
            odd["rarity"] = HOSTILE
            odd["pct"] = HOSTILE
    catalogue["malus"]["crates"]["kinds"][0]["odds"][0] = {"rarity": "commune", "pct": 250}
    catalogue["malus"]["crates"]["kinds"][1]["odds"][0] = {"rarity": HOSTILE, "pct": 10}
    catalogue["malus"]["cards"][0]["rarity"] = HOSTILE  # une rareté hostile, mais présente au catalogue
    out = _render({"catalogue": catalogue, "state": _state(12), "race": None, "page": "home", "edition": 2,
                   "kickers": True, "maxPlayers": 12})
    html = out["sections"]["malus"]
    assert "<img" not in html and 'onerror="' not in html
    assert "&lt;img" in html and "cx-demo" in html
    # Pourcentages : des nombres bornés (une valeur non numérique compte pour 0, donc absente)
    assert re.findall(r"--pct:([^\"]*)\"", html) == ["100", "10"]
    assert re.findall(r'<span class="(is-[^"]+)" style="--pct:10"', html) == ["is-img-src-x-onerror-alert-1"]
    assert "10 % &lt;img" in html
    assert html.count('class="cx-kind"') == 3


def test_home_and_regles_load_the_crate_stage(client: TestClient, admin_headers: dict):
    _ok(client.patch("/api/admin/race", json={"format": "race"}, headers=admin_headers))
    for path in ("/", "/regles"):
        html = client.get(path).text
        assert "/static/js/caisse-stage.js?v=" in html and "/static/css/caisse.css?v=" in html, path
        assert html.index("caisse-stage.js") < html.index("home.js" if path == "/" else "regles.js"), path
    home = (STATIC / "js" / "home.js").read_text(encoding="utf-8")
    assert "CaisseStage.mountAll(peRoot, { catalogue })" in home
    assert "'#roue .roue-layout, #malus .cx-demo, #malus .mc-grid, #malus .mc-card.is-legendaire'" in home
    assert "'crate_opened', 'crates_ready'" in home  # pas de toast de caisse sur l'accueil projeté
    assert "CaisseStage.mountAll(root, { catalogue })" in (STATIC / "js" / "regles.js").read_text(encoding="utf-8")
