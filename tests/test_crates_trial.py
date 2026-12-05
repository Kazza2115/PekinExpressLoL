"""Caisse d'essai (`crates.open_trial`, `POST /api/admin/crates/trial`, événement `crate_trial`) : tirage
côté serveur avec les chances de base de la sorte, tapis construit comme pour une vraie caisse, diffusé
à toutes les pages ; RIEN n'est écrit (ni caisse, ni main, ni journal, ni compteur, ni plafond, ni
garantie, ni Discord) ; disponible à tout moment en course par étapes, sauf course finie ou tournée en
cours ; départ commun (`starts_at`) et fin (`ends_at`) fixés par le serveur ; une seule chose à la fois
sur les écrans (double clic, deux appareils, révélation d'une vraie caisse qui vient de s'ouvrir)."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel

from app.db.models import Challenge, ChallengeStatus
from app.events import bus
from app.services import crates, malus, race
from tests.test_crates import NOW, Always, _open_all, _rows, course  # noqa: F401 — décor partagé
from tests.test_crates_api import no_announce  # noqa: F401 — décor partagé
from tests.test_race_api import _challenge, _ok, live_race  # noqa: F401 — décor partagé
from tests.test_race_engine import race_challenge

C, R, E, L = malus.RARITY_COMMON, malus.RARITY_RARE, malus.RARITY_EPIC, malus.RARITY_LEGENDARY
TIMING = malus.CRATE_TIMING_MS
# Un essai entier, au plus long (légendaire) : départ commun, tapis, maintien et son supplément
SPAN = timedelta(
    milliseconds=crates.TRIAL_LEAD_MS + crates.REEL_MS + TIMING["legendary_hold_ms"] + crates.TRIAL_EXTRA_HOLD_MS
)
STEP = SPAN + timedelta(seconds=1)  # un essai après l'autre (ou après une vraie révélation), sans double clic
LATER = NOW + STEP  # après la révélation des vraies caisses ouvertes à NOW
OTHER_EVENTS = {"crate_opened", "crates_ready", "crate_updated", "crates_cancelled"}


def _snapshot(session: Session) -> dict[str, list[str]]:
    """Toutes les lignes de toutes les tables (pour vérifier qu'un essai n'écrit rien)."""
    session.expire_all()
    return {
        table.name: sorted(repr(tuple(row)) for row in session.execute(table.select()).all())
        for table in SQLModel.metadata.sorted_tables
    }


@contextmanager
def _statements(engine) -> Iterator[list[str]]:
    """Requêtes SQL envoyées à la base pendant le bloc."""
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        seen.append(statement.strip().split(None, 1)[0].upper())

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


WRITES = {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"}


def _without_now(view: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in view.items() if k != "now"}
    if isinstance(out.get("public"), dict):
        out["public"] = _without_now(out["public"])
    return out


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #
def test_trial_draws_a_card_and_a_reel_like_a_real_crate(session: Session, course):
    payload = crates.open_trial(session, malus.CRATE_REVENGE, now=NOW, rng=random.Random(42))
    crate = payload["crate"]
    assert payload["trial"] is True and payload["now"] == NOW.isoformat()
    assert crate["trial"] is True and isinstance(crate["id"], str) and crate["id"].startswith("essai-")
    # Ni duo, ni numéro, ni étape : rien n'est gardé
    assert crate["team"] is None and crate["number"] is None and crate["stage_number"] is None
    assert crate["status"] == "trial" and crate["rule"] is None and crate["reason"] is None
    assert (crate["kind"], crate["kind_name"], crate["kind_emoji"]) == ("revanche", "Caisse de la revanche", "🏮")
    assert crate["odds"] == [{"rarity": C, "pct": 40}, {"rarity": R, "pct": 32}, {"rarity": E, "pct": 16},
                             {"rarity": L, "pct": 12}]
    assert crate["opened_at"] == NOW.isoformat()
    # Départ commun sur toutes les pages, puis fin du maintien (tapis, maintien de la rareté, supplément)
    starts = NOW + timedelta(milliseconds=crates.TRIAL_LEAD_MS)
    assert crate["starts_at"] == starts.isoformat()
    hold = {L: TIMING["legendary_hold_ms"], E: TIMING["epic_hold_ms"]}.get(crate["rarity"], TIMING["hold_ms"])
    assert hold == crates.hold_ms(crate["rarity"])
    ends = starts + timedelta(milliseconds=crates.REEL_MS + hold + crates.TRIAL_EXTRA_HOLD_MS)
    assert crate["ends_at"] == ends.isoformat()
    assert crates.REEL_MS == TIMING["intro_ms"] + TIMING["roll_ms"] + TIMING["settle_ms"]
    # Le tapis d'une vraie caisse : 64 tuiles, la gagnante en 56 (la fiche tirée), arrêt décalé
    reel = crate["reel"]
    assert len(reel) == malus.REEL_LENGTH and reel[malus.REEL_WIN_INDEX] == crate["card_key"]
    assert crate["win_index"] == malus.REEL_WIN_INDEX and crate["start_index"] == malus.REEL_START_INDEX
    assert abs(crate["stop_offset"]) <= malus.REEL_STOP_MAX and reel[55] != crate["card_key"]
    assert all(a != b for a, b in zip(reel, reel[1:], strict=False))
    assert malus.get_card(crate["card_key"]).rarity == crate["rarity"]
    # Même graine : exactement le tirage d'une vraie caisse (draw_card puis build_reel), chances de base
    rng = random.Random(42)
    odds = malus.effective_odds(malus.CRATE_REVENGE)
    rarity, key = crates.draw_card(odds, rng, 3)
    assert (crate["rarity"], crate["card_key"]) == (rarity, key)
    assert (reel, crate["stop_offset"]) == crates.build_reel(key, odds, rng, 3)
    # Diffusé tel quel, et aucun autre événement des caisses
    assert [e["data"] for e in bus.recent(types={crates.TRIAL_EVENT})] == [payload]
    assert bus.recent(types=OTHER_EVENTS) == []


def test_trial_follows_the_base_odds_of_each_kind(session: Session, course):
    rng = random.Random(20261205)
    draws = 2500
    now = NOW
    for kind in malus.CRATE_KINDS:
        rarities: Counter[str] = Counter()
        for _ in range(draws):
            crate = crates.open_trial(session, kind.key, now=now, rng=rng)["crate"]
            now += STEP
            rarities[crate["rarity"]] += 1
            assert crate["reel"][56] == crate["card_key"] and crate["kind"] == kind.key
        for rarity, pct in kind.odds:
            share = 100 * rarities[rarity] / draws
            assert abs(share - pct) <= 2.5, (kind.key, rarity, share, pct)  # graine fixe : reproductible
        assert kind.key != malus.CRATE_MONUMENT or rarities[C] == 0  # « sans commune »
    assert _rows(session) == []


def test_trials_neither_follow_nor_touch_the_legendary_rules(session: Session, course):
    """Plafond atteint : l'essai garde ses chances de base (une légendaire peut sortir) et ne compte pas."""
    challenge = course["challenge"]
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(99))  # 3 légendaires sur la course : plafond atteint
    before_public = crates.public_view(session, now=NOW)
    before_admin = crates.admin_view(session, challenge, now=NOW)
    assert before_public["legendary"]["drawn"] == malus.LEGENDARY_MAX
    now = LATER
    for kind in malus.CRATE_KINDS:
        crate = crates.open_trial(session, kind.key, now=now, rng=Always(99))["crate"]
        now += STEP
        assert crate["rarity"] == L and crate["card_key"] in malus.LEGENDARY_KEYS and crate["rule"] is None
    assert crates.public_view(session, now=NOW) == before_public
    assert crates.admin_view(session, challenge, now=NOW) == before_admin


def test_trial_legendaries_do_not_spoil_the_guarantee(session: Session, course):
    """Aucune vraie légendaire sortie : des légendaires d'essai n'empêchent pas la garantie de la course."""
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(0))
    now = LATER
    for _ in range(3):
        assert crates.open_trial(session, malus.CRATE_TRAVEL, now=now, rng=Always(99))["crate"]["rarity"] == L
        now += STEP
    crates.prepare_round(session, 2, now=NOW)
    last = _open_all(session, Always(0))[-1]["crate"]
    assert last["rarity"] == L and last["rule"] == crates.RULE_PITY
    assert crates.public_view(session, now=NOW)["legendary"]["drawn"] == 1


def test_trial_writes_nothing(session: Session, engine, course):
    challenge = course["challenge"]
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(99))
    snapshot = _snapshot(session)
    public = crates.public_view(session, now=NOW)
    admin = crates.admin_view(session, challenge, now=NOW)
    with _statements(engine) as seen:
        for index, kind in enumerate(malus.CRATE_KINDS):
            crates.open_trial(session, kind.key, now=LATER + index * STEP)
    assert seen and not WRITES & set(seen), seen  # il lit (statut, tournée), il n'écrit jamais
    assert _snapshot(session) == snapshot
    assert crates.public_view(session, now=NOW) == public
    assert crates.admin_view(session, challenge, now=NOW) == admin


@pytest.mark.parametrize("status", [ChallengeStatus.REGISTRATION, ChallengeStatus.DRAWN, ChallengeStatus.RUNNING])
def test_trial_is_available_at_any_time_of_a_race_even_without_duo(session: Session, status: ChallengeStatus):
    race_challenge(session, status=status, games_per_day=0)  # ni étape, ni duo, ni joueur, ni quota
    assert crates.trial_guard(session) is None
    crate = crates.open_trial(session, malus.CRATE_MONUMENT, now=NOW, rng=Always(0))["crate"]
    assert crate["rarity"] == R and crate["kind"] == "monument"  # caisse du monument : jamais de commune
    # Sans quota, Sac à dos lesté n'apparaît ni en gagnante ni sur le tapis, comme dans une vraie caisse
    rng = random.Random(5)
    for index in range(40):
        crate = crates.open_trial(session, malus.CRATE_TRAVEL, now=NOW + (index + 1) * STEP, rng=rng)["crate"]
        assert "sac_a_dos_leste" not in crate["reel"], index


def test_trial_refusals(session: Session):
    with pytest.raises(crates.CrateError) as classic:  # pas de challenge : format classique
        crates.open_trial(session, malus.CRATE_TRAVEL, now=NOW)
    assert str(classic.value) == crates.NOT_RACE and classic.value.status_code == 400
    challenge = race_challenge(session, status=ChallengeStatus.RUNNING)
    with pytest.raises(crates.CrateError) as unknown:
        crates.open_trial(session, "mystère", now=NOW)
    assert str(unknown.value) == crates.TRIAL_UNKNOWN and unknown.value.status_code == 400
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    with pytest.raises(crates.CrateError) as finished:
        crates.open_trial(session, malus.CRATE_TRAVEL, now=NOW)
    assert str(finished.value) == crates.TRIAL_CLOSED and finished.value.status_code == 400
    assert bus.recent(types={crates.TRIAL_EVENT}) == []


def test_trial_waits_for_the_end_of_a_round(session: Session, course):
    crates.prepare_round(session, 1, now=NOW)
    with pytest.raises(crates.CrateConflict) as busy:
        crates.open_trial(session, malus.CRATE_TRAVEL, now=NOW)
    assert str(busy.value) == crates.TRIAL_BUSY and busy.value.status_code == 409
    crates.open_next(session, now=NOW)
    with pytest.raises(crates.CrateConflict) as still:  # encore des caisses scellées
        crates.open_trial(session, malus.CRATE_TRAVEL, now=LATER)
    assert str(still.value) == crates.TRIAL_BUSY
    crates.cancel_round(session, 1)  # tournée retirée : l'essai redevient possible
    assert crates.open_trial(session, malus.CRATE_TRAVEL, now=LATER)["trial"] is True


@pytest.mark.parametrize(("roll", "rarity", "hold_key"), [
    (0, C, "hold_ms"), (90, E, "epic_hold_ms"), (99, L, "legendary_hold_ms"),
])
def test_a_trial_never_cuts_the_reveal_of_a_real_crate(session: Session, course, roll: int, rarity: str, hold_key: str):
    """Dernière caisse d'une tournée : plus aucune scellée, mais son tapis roule encore sur tous les écrans,
    puis sa révélation reste (plus longtemps pour une épique, plus encore pour une légendaire) ; l'essai
    attend la fin (409)."""
    crates.prepare_round(session, 1, now=NOW)
    rows = _rows(session)
    count = len(rows)
    # La dernière caisse ouverte est une caisse de voyage (90 : épique, 99 : légendaire)
    travel = next(r for r in rows if r.kind == malus.CRATE_TRAVEL)
    rest = [r for r in rows if r.id != travel.id]
    for seq, row in enumerate(rest + [travel], start=1):
        row.seq = seq
        session.add(row)
    session.commit()
    for index in range(count):
        rng = Always(roll) if index == count - 1 else Always(0)
        last = crates.open_next(session, now=NOW + timedelta(seconds=index), rng=rng)
    opened_at = NOW + timedelta(seconds=count - 1)
    assert last["crate"]["rarity"] == rarity and last["round"]["next"] is None
    hold = TIMING[hold_key]
    end = opened_at + timedelta(milliseconds=crates.REEL_MS + hold)
    for at in (opened_at + timedelta(milliseconds=150), end - timedelta(milliseconds=1)):
        with pytest.raises(crates.CrateConflict) as cut:
            crates.open_trial(session, malus.CRATE_TRAVEL, now=at)
        left = -int(-(end - at).total_seconds() // 1)
        assert cut.value.status_code == 409 and str(cut.value) == crates.TRIAL_AFTER_OPENING.format(s=left)
    assert bus.recent(types={crates.TRIAL_EVENT}) == []
    assert crates.open_trial(session, malus.CRATE_TRAVEL, now=end)["trial"] is True


def test_one_trial_at_a_time_until_its_common_end(session: Session, course):
    """Double clic, ou le PC et le téléphone de l'organisateur : un essai passe jusqu'à son `ends_at`
    (départ commun, tapis, maintien), le même pour toutes les pages ; le suivant est refusé avant, avec
    le temps qu'il reste."""
    first = crates.open_trial(session, malus.CRATE_TRAVEL, now=NOW, rng=Always(0))["crate"]
    ends = datetime.fromisoformat(first["ends_at"])
    assert ends - NOW == timedelta(
        milliseconds=crates.TRIAL_LEAD_MS + crates.REEL_MS + TIMING["hold_ms"] + crates.TRIAL_EXTRA_HOLD_MS
    )
    for at in (NOW + timedelta(seconds=5), ends - timedelta(milliseconds=1)):
        with pytest.raises(crates.CrateConflict) as rolling:
            crates.open_trial(session, malus.CRATE_REVENGE, now=at)
        left = -int(-(ends - at).total_seconds() // 1)
        assert str(rolling.value) == crates.TRIAL_ROLLING.format(s=left) and rolling.value.status_code == 409
    assert "réessaie dans 16 s" in crates.TRIAL_ROLLING.format(s=16)
    assert crates.open_trial(session, malus.CRATE_REVENGE, now=ends)["crate"]["kind"] == "revanche"
    assert len(bus.recent(types={crates.TRIAL_EVENT})) == 2


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def test_trial_route_requires_the_password(client: TestClient, live_race):
    for headers in ({}, {"X-Admin-Password": "faux"}):
        response = client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=headers)
        assert response.status_code == 401
    assert bus.recent(types={crates.TRIAL_EVENT}) == []


def test_trial_route_broadcasts_and_writes_nothing(
    client: TestClient, engine, session: Session, admin_headers: dict, live_race, no_announce: list,
    monkeypatch: pytest.MonkeyPatch,
):
    public = _without_now(_ok(client.get("/api/crates")))
    admin = _without_now(_ok(client.get("/api/admin/crates", headers=admin_headers)))
    snapshot = _snapshot(session)
    with _statements(engine) as seen:
        data = _ok(client.post("/api/admin/crates/trial", json={"kind": "monument"}, headers=admin_headers))
    assert seen and not WRITES & set(seen), seen
    crate = data["crate"]
    assert data["trial"] is True and crate["kind"] == "monument" and crate["rarity"] in (R, L)
    assert crate["reel"][56] == crate["card_key"] and crate["team"] is None and crate["number"] is None
    # Diffusé à toutes les pages (même objet), rien d'autre ; aucun récapitulatif Discord
    assert bus.recent(types={crates.TRIAL_EVENT})[-1]["data"] == data
    assert bus.recent(types=OTHER_EVENTS) == [] and no_announce == []
    # Rien n'a bougé : base, vue publique, vue organisateur
    assert _snapshot(session) == snapshot
    assert _without_now(_ok(client.get("/api/crates"))) == public
    assert _without_now(_ok(client.get("/api/admin/crates", headers=admin_headers))) == admin
    # Double clic : refusé tant que l'essai passe sur les écrans (avec le temps qu'il reste)
    again = client.post("/api/admin/crates/trial", json={"kind": "monument"}, headers=admin_headers)
    assert again.status_code == 409
    assert again.json()["detail"].startswith("Une caisse d'essai passe encore sur les écrans : réessaie dans ")
    monkeypatch.setattr(crates, "_last_trial_end", lambda: None)
    # Sans corps : la caisse de voyage ; sorte inconnue : 400 ; vide ou trop longue : 422
    assert _ok(client.post("/api/admin/crates/trial", headers=admin_headers))["crate"]["kind"] == "voyage"
    unknown = client.post("/api/admin/crates/trial", json={"kind": "mystère"}, headers=admin_headers)
    assert unknown.status_code == 400 and unknown.json()["detail"] == crates.TRIAL_UNKNOWN
    for bad in ({"kind": ""}, {"kind": "x" * 21}, {"kind": 3}):
        assert client.post("/api/admin/crates/trial", json=bad, headers=admin_headers).status_code == 422, bad
    # Tournée préparée : l'essai attend qu'elle soit finie (ou annulée)
    _ok(client.post("/api/admin/crates/prepare", json={"stage_number": 1}, headers=admin_headers))
    busy = client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=admin_headers)
    assert busy.status_code == 409 and busy.json()["detail"] == crates.TRIAL_BUSY
    _ok(client.post("/api/admin/crates/cancel", json={"stage_number": 1}, headers=admin_headers))
    assert _ok(client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=admin_headers))["trial"] is True


def test_trial_route_outside_a_race_or_after_the_finish(client: TestClient, session: Session, admin_headers: dict, live_race):
    challenge: Challenge = _challenge(session)
    challenge.format = race.FORMAT_CLASSIC
    session.add(challenge)
    session.commit()
    classic = client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=admin_headers)
    assert classic.status_code == 400 and classic.json()["detail"] == crates.NOT_RACE
    challenge = _challenge(session)
    challenge.format = race.FORMAT_RACE
    challenge.status = ChallengeStatus.FINISHED
    session.add(challenge)
    session.commit()
    finished = client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=admin_headers)
    assert finished.status_code == 400 and finished.json()["detail"] == crates.TRIAL_CLOSED


def test_trials_do_not_count_for_the_real_crates(
    client: TestClient, admin_headers: dict, live_race, no_announce: list, monkeypatch: pytest.MonkeyPatch
):
    """Des légendaires d'essai avant la tournée : la vraie tournée les ignore (plafond, une par duo)."""
    monkeypatch.setattr(crates, "_SYSTEM_RNG", Always(99))  # toujours légendaire quand elle est ouverte
    monkeypatch.setattr(crates, "_last_trial_end", lambda: None)
    for kind in ("voyage", "revanche", "monument", "voyage"):
        assert _ok(client.post("/api/admin/crates/trial", json={"kind": kind}, headers=admin_headers))["crate"]["rarity"] == L
    view = _ok(client.get("/api/crates"))
    assert view["legendary"]["drawn"] == 0 and view["history"] == [] and all(t["hand"] == [] for t in view["teams"])
    _ok(client.post("/api/admin/crates/prepare", json={"stage_number": 1}, headers=admin_headers))
    opened = [_ok(client.post("/api/admin/crates/open", json={}, headers=admin_headers))["crate"] for _ in range(3)]
    # Bleu (voyage + monument) et Rouge (revanche) : 2 légendaires (une par duo, sa 2e caisse donne une
    # épique), le plafond n'est pas touché
    assert sorted(c["rarity"] for c in opened) == sorted([L, L, E])
    final = _ok(client.get("/api/crates"))
    assert final["legendary"]["drawn"] == 2 and len(final["history"]) == 3
    assert no_announce == [((1,), {})]  # le récapitulatif ne parle que de la vraie tournée
    # Juste après la dernière ouverture : l'essai attend la fin de sa révélation sur tous les écrans
    cut = client.post("/api/admin/crates/trial", json={"kind": "voyage"}, headers=admin_headers)
    assert cut.status_code == 409 and cut.json()["detail"].startswith("Une caisse vient de s'ouvrir : laisse finir")
