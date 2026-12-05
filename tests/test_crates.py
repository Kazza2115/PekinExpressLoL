"""Caisses de fiches malus (`services.crates`) : tirage (pur), tapis, caisses dues, tournées,
ouverture, règles des légendaires (une par duo toutes confondues, plafond, garantie ; fermée, leur part
passe aux épiques) et vues JSON."""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.db.models import ChallengeStatus, MalusCrate, Stage
from app.events import bus
from app.services import crates, malus, race
from tests.test_race_engine import STAGE_HOURS, T0, add_stages, after_all, at, game, make_team, race_challenge

C, R, E, L = malus.RARITY_COMMON, malus.RARITY_RARE, malus.RARITY_EPIC, malus.RARITY_LEGENDARY
LEGENDS = set(malus.LEGENDARY_KEYS)
MIRACLE = [(10, 0, 10), (2, 2, 2)]  # victoire sans mourir avec 20 kills + assists : monument « miracle »
NOW = after_all(3)  # les 3 étapes sont définitives


class Always(random.Random):
    """Tirage truqué : `randrange` renvoie toujours la même valeur (99 : légendaire si elle est
    ouverte, épique sinon ; 0 : commune, ou rare dans la caisse du monument). Le reste (la fiche dans
    la rareté, le tapis) reste aléatoire (graine)."""

    def __init__(self, value: int, seed: int = 7) -> None:
        super().__init__(seed)
        self.value = value

    def randrange(self, *args, **kwargs) -> int:  # noqa: ARG002
        return self.value


# --------------------------------------------------------------------------- #
# Décor : 3 étapes (1 et 2 distribuent), 4 duos
# --------------------------------------------------------------------------- #
@pytest.fixture
def course(session: Session):
    """Étape 1 : Bleu 1er (monument), Rouge 2e, Jaune 3e, Vert dernier (lanterne rouge), Rose absent.
    Étape 2 : Rouge 1er, Bleu 2e, Vert 3e. Étape 3 (arrivée finale) : Rouge seul."""
    challenge = race_challenge(session, games_per_day=3)
    stages = add_stages(session, 3, monument="miracle")
    teams = {
        "rouge": make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"]),
        "bleu": make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"]),
        "vert": make_team(session, "Duo Vert", "#22c55e", 3, ["Emma", "Félix"]),
        "jaune": make_team(session, "Duo Jaune", "#eab308", 4, ["Gaël", "Hugo"]),
        "rose": make_team(session, "Duo Rose", "#ec4899", 5, ["Inès", "Jules"]),
    }
    game(session, "S1_B", teams["bleu"][1], at(1, 50), lp=[30, 30], kda=MIRACLE)
    game(session, "S1_R", teams["rouge"][1], at(1, 60), lp=[20, 20])
    game(session, "S1_J", teams["jaune"][1], at(1, 70), lp=[5, 5])
    game(session, "S1_V", teams["vert"][1], at(1, 80), win=False, lp=[-17, -17])
    game(session, "S2_R", teams["rouge"][1], at(2, 60), lp=[25, 25])
    game(session, "S2_B", teams["bleu"][1], at(2, 65), lp=[20, 20])
    game(session, "S2_V", teams["vert"][1], at(2, 70), win=False, lp=[-15, -15])
    game(session, "S3_R", teams["rouge"][1], at(3, 60), lp=[20, 20])
    ids = {name: team.id for name, (team, _players) in teams.items()}
    return {"challenge": challenge, "stages": stages, "ids": ids, "teams": teams}


def _rows(session: Session, stage: int | None = None) -> list[MalusCrate]:
    session.expire_all()
    query = select(MalusCrate).order_by(MalusCrate.stage_number, MalusCrate.seq, MalusCrate.id)
    if stage is not None:
        query = query.where(MalusCrate.stage_number == stage)
    return list(session.exec(query).all())


def _reorder(session: Session, stage: int, keys: list[str]) -> None:
    """Fixe l'ordre d'ouverture d'une tournée (tiré au sort d'habitude)."""
    rows = {r.due_key: r for r in _rows(session, stage)}
    assert set(keys) == set(rows), sorted(rows)
    for seq, key in enumerate(keys, start=1):
        rows[key].seq = seq
        session.add(rows[key])
    session.commit()


def _open_all(session: Session, rng: random.Random, now=NOW) -> list[dict]:
    out = []
    while any(r.status == crates.SEALED for r in _rows(session)):
        out.append(crates.open_next(session, now=now, rng=rng))
    return out


def _outcome(session: Session, challenge, number: int, now=NOW) -> race.StageOutcome:
    return race.load_race(session, challenge, now=now).stage(number)  # type: ignore[return-value]


# --------------------------------------------------------------------------- #
# Tirage (pur)
# --------------------------------------------------------------------------- #
def test_draw_follows_the_odds_and_cards_are_uniform_within_a_rarity():
    rng = random.Random(20261205)
    draws = 20_000
    for kind in malus.CRATE_KINDS:
        rarities: Counter[str] = Counter()
        cards: Counter[str] = Counter()
        for _ in range(draws):
            rarity, key = crates.draw_card(kind.odds, rng)
            assert malus.get_card(key).rarity == rarity
            rarities[rarity] += 1
            cards[key] += 1
        for rarity, pct in kind.odds:
            share = 100 * rarities[rarity] / draws
            tolerance = 0.6 if rarity in (E, L) else 1.0
            assert abs(share - pct) <= tolerance, (kind.key, rarity, share)
        # Dans une rareté, toutes les fiches ont la même chance (doublons permis)
        for rarity, expected, tolerance in ((C, 12.5, 1.5), (R, 100 / 3, 2.0), (E, 100 / 3, 3.5), (L, 100 / 3, 5.0)):
            if not rarities[rarity]:
                continue
            for key in malus.card_pool(rarity):
                share = 100 * cards[key] / rarities[rarity]
                assert abs(share - expected) <= tolerance, (kind.key, key, share)
        assert kind.key != malus.CRATE_MONUMENT or rarities[C] == 0  # « sans commune »


def test_draw_rarity_reads_the_cumulative_odds_in_rarity_order():
    odds = malus.effective_odds(malus.CRATE_TRAVEL)
    rolls = (0, 59, 60, 83, 84, 93, 94, 99)
    assert [crates.draw_rarity(odds, Always(v)) for v in rolls] == [C, C, R, R, E, E, L, L]
    closed = malus.effective_odds(malus.CRATE_MONUMENT, legendary_open=False)
    assert crates.draw_rarity(closed, Always(0)) == R and crates.draw_rarity(closed, Always(69)) == R
    assert crates.draw_rarity(closed, Always(70)) == E and crates.draw_rarity(closed, Always(99)) == E
    assert crates.draw_rarity({L: 100}, Always(0)) == L
    with pytest.raises(crates.CrateError):
        crates.draw_rarity([(C, 50), (R, 40)], Always(0))
    with pytest.raises(crates.CrateError):
        crates.draw_rarity({"mythique": 100}, Always(0))
    # Sans quota, Sac à dos lesté ne sort jamais
    rng = random.Random(3)
    assert all(crates.draw_card({C: 100}, rng, 0)[1] != "sac_a_dos_leste" for _ in range(500))


@pytest.mark.parametrize(
    ("kind", "legendary_open", "games_per_day"),
    [
        (malus.CRATE_TRAVEL, True, 10),
        (malus.CRATE_REVENGE, False, 10),
        (malus.CRATE_MONUMENT, False, 10),  # 3 rares seulement : jamais deux voisines identiques quand même
        (malus.CRATE_TRAVEL, True, 0),
    ],
)
def test_build_reel(kind: str, legendary_open: bool, games_per_day: int):
    odds = malus.effective_odds(kind, legendary_open=legendary_open)
    for seed in range(150):
        rng = random.Random(seed)
        rarity, winner = crates.draw_card(odds, rng, games_per_day)
        reel, stop = crates.build_reel(winner, odds, rng, games_per_day)
        assert len(reel) == malus.REEL_LENGTH == 64 and reel[malus.REEL_WIN_INDEX] == winner
        assert all(a != b for a, b in zip(reel, reel[1:])), reel
        assert abs(stop) <= malus.REEL_STOP_MAX and round(stop, 3) == stop
        assert all(malus.get_card(key) is not None for key in reel)
        filler = reel[: malus.REEL_WIN_INDEX] + reel[malus.REEL_WIN_INDEX + 1 :]
        if not legendary_open:
            assert not LEGENDS & set(filler)
        if games_per_day <= 0:
            assert "sac_a_dos_leste" not in reel
    # Même graine, même tapis
    first = crates.build_reel("peage", odds, random.Random(42), games_per_day)
    assert crates.build_reel("peage", odds, random.Random(42), games_per_day) == first


def test_build_reel_never_repeats_the_winner_next_to_itself_even_with_a_single_card(
    monkeypatch: pytest.MonkeyPatch,
):
    # Remplissage 100 % légendaire : jamais deux voisines identiques
    reel, _ = crates.build_reel("lune_de_miel", {L: 100}, Always(99))
    assert all(a != b for a, b in zip(reel, reel[1:])) and set(reel) <= LEGENDS
    assert reel[malus.REEL_WIN_INDEX] == "lune_de_miel"
    # Une rareté à une seule fiche : les voisines prennent d'autres fiches
    real_pool = malus.card_pool
    monkeypatch.setattr(malus, "card_pool", lambda rarity, games_per_day=10: (
        ["circuit_impose"] if rarity == L else real_pool(rarity, games_per_day)))
    reel, _ = crates.build_reel("circuit_impose", {L: 100}, Always(99))
    assert all(a != b for a, b in zip(reel, reel[1:]))
    assert reel[malus.REEL_WIN_INDEX] == "circuit_impose" and reel.count("circuit_impose") > 1


def test_draw_plan_rules():
    plan = crates.draw_plan("voyage", 1, 1, holders=[], drawn=0, last_distributing=2, others_sealed=3)
    assert plan.odds == list(malus.CRATE_KINDS[0].odds) and plan.rule is None and plan.legendary_open
    once = crates.draw_plan("revanche", 1, 1, holders=[1], drawn=1, last_distributing=2, others_sealed=0)
    # Fermée pour ce duo : la part légendaire passe aux épiques
    assert once.rule == crates.RULE_ONCE and once.odds == [(C, 40), (R, 32), (E, 28), (L, 0)] and not once.legendary_open
    assert once.filler == once.odds  # pas d'or sur le tapis d'un duo qui ne peut plus l'avoir
    cap = crates.draw_plan("monument", 2, 1, holders=[1, 3, 4], drawn=3, last_distributing=2, others_sealed=0)
    assert cap.rule == crates.RULE_CAP and cap.odds == [(C, 0), (R, 70), (E, 30), (L, 0)]
    # Plafond : fermé pour tous, même un duo qui n'en a jamais tiré
    travel_cap = crates.draw_plan("voyage", 9, 1, holders=[1, 3, 4], drawn=3, last_distributing=2, others_sealed=2)
    assert travel_cap.rule == crates.RULE_CAP and travel_cap.odds == [(C, 60), (R, 24), (E, 16), (L, 0)]
    pity = crates.draw_plan("voyage", 2, 2, holders=[], drawn=0, last_distributing=2, others_sealed=0)
    assert pity.rule == crates.RULE_PITY and pity.guaranteed and pity.odds == [(C, 0), (R, 0), (E, 0), (L, 100)]
    assert pity.filler == list(malus.CRATE_KINDS[0].odds)  # le tapis garde les chances de base
    # Pas de garantie avant la dernière caisse de la dernière tournée
    assert crates.draw_plan("voyage", 2, 2, holders=[], drawn=0, last_distributing=2, others_sealed=1).rule is None
    assert crates.draw_plan("voyage", 2, 1, holders=[], drawn=0, last_distributing=2, others_sealed=0).rule is None


def _simulate_race(rng: random.Random, monuments: int = 1) -> list[tuple[int, str, str, str]]:
    """Une course de 6 duos qui jouent tout, 4 arrivées qui distribuent (lanterne rouge au hasard,
    `monuments` caisses du monument), tirée avec `draw_plan` et `draw_card` comme `open_next` :
    [(duo, sorte, rareté, fiche)] dans l'ordre des ouvertures."""
    opened: list[tuple[int, str, str, str]] = []
    with_monument = set(rng.sample(range(1, 5), monuments))
    for stage in range(1, 5):
        last = rng.randrange(6)
        sealed = [(team, "revanche" if team == last else "voyage") for team in range(6)]
        if stage in with_monument:
            sealed.append((rng.randrange(6), "monument"))
        rng.shuffle(sealed)
        for index, (team, kind) in enumerate(sealed):
            legendary = [o for o in opened if o[2] == L]
            plan = crates.draw_plan(kind, team, stage, holders=[o[0] for o in legendary], drawn=len(legendary),
                                    last_distributing=4, others_sealed=len(sealed) - index - 1)
            rarity, key = crates.draw_card(plan.odds, rng)
            opened.append((team, kind, rarity, key))
    return opened


def test_simulated_races_follow_the_legendary_rules_and_the_documented_numbers():
    """Course simulée (graine fixe) : 1 à 3 légendaires, jamais deux pour un duo (même deux fiches
    différentes), les trois légendaires à parts égales ; ordres de grandeur de docs/v2-course.md
    (1 monument : 25 caisses, 1,71 légendaire, 3,05 épiques, un duo sur 3,5 tire une légendaire)."""
    rng = random.Random(20261205)
    races = 3000
    legendary_total = epic_total = teams_with_legendary = 0
    per_card: Counter[str] = Counter()
    for _ in range(races):
        opened = _simulate_race(rng)
        assert len(opened) == 25
        legendary = [(team, key) for team, _kind, rarity, key in opened if rarity == L]
        assert 1 <= len(legendary) <= malus.LEGENDARY_MAX
        holders = [team for team, _ in legendary]
        assert len(holders) == len(set(holders)), legendary  # une par duo, toutes légendaires confondues
        assert all(key in LEGENDS for _, key in legendary)
        legendary_total += len(legendary)
        teams_with_legendary += len(set(holders))
        epic_total += sum(1 for o in opened if o[2] == E)
        per_card.update(key for _, key in legendary)
    assert abs(legendary_total / races - 1.71) < 0.06, legendary_total / races
    assert abs(epic_total / races - 3.05) < 0.15, epic_total / races
    assert abs(teams_with_legendary / races / 6 - 0.284) < 0.015
    for key in malus.LEGENDARY_KEYS:
        assert abs(per_card[key] / legendary_total - 1 / 3) < 0.03, (key, per_card)


def test_closed_legendary_goes_to_the_epics_only():
    """Légendaire fermée (une par duo ou plafond) : seules les épiques gagnent sa part, au tirage."""
    rng = random.Random(7)
    draws = 30_000
    for kind in malus.CRATE_KINDS:
        plan = crates.draw_plan(kind.key, 1, 1, holders=[1], drawn=1, last_distributing=2, others_sealed=3)
        counts = Counter(crates.draw_card(plan.odds, rng)[0] for _ in range(draws))
        assert counts[L] == 0, kind.key
        for rarity, pct in kind.odds:
            expected = pct + kind.pct(L) if rarity == E else (0 if rarity == L else pct)
            assert abs(100 * counts[rarity] / draws - expected) < 1.0, (kind.key, rarity, counts)


def test_hold_ms_grows_with_the_rarity():
    timing = malus.CRATE_TIMING_MS
    assert [crates.hold_ms(r) for r in (C, R, E, L, None)] == [
        timing["hold_ms"], timing["hold_ms"], timing["epic_hold_ms"], timing["legendary_hold_ms"], timing["hold_ms"]
    ] == [4000, 4000, 5000, 6000, 4000]


# --------------------------------------------------------------------------- #
# Caisses dues
# --------------------------------------------------------------------------- #
def test_due_for_stage_defaults(session: Session, course):
    ids = course["ids"]
    outcome = _outcome(session, course["challenge"], 1)
    due = crates.due_for_stage(outcome)
    assert [(d.team_id, d.kind, d.reason) for d in due] == [
        (ids["bleu"], "voyage", "played"),
        (ids["rouge"], "voyage", "played"),
        (ids["jaune"], "voyage", "played"),
        (ids["vert"], "revanche", "last"),  # dernier de l'étape parmi ceux qui ont joué
        (ids["bleu"], "monument", "monument"),
    ]
    assert ids["rose"] not in {d.team_id for d in due}  # n'a pas joué : rien
    # Même clé de base pour la caisse de voyage et celle de la revanche
    assert [d.key for d in due][3:] == [f"s1:t{ids['vert']}:base", f"s1:t{ids['bleu']}:monument"]
    assert crates.DueCrate(1, 5, "revanche", "last").key == crates.DueCrate(1, 5, "voyage", "played").key == "s1:t5:base"


def test_due_for_stage_overrides(session: Session, course):
    ids = course["ids"]
    outcome = _outcome(session, course["challenge"], 1)
    no_last = crates.due_for_stage(outcome, last_team_id=None, monument_team_ids=[])
    assert {d.kind for d in no_last} == {"voyage"} and len(no_last) == 4
    other = crates.due_for_stage(outcome, last_team_id=ids["jaune"], monument_team_ids=[ids["rouge"]])
    kinds = {(d.team_id, d.kind) for d in other}
    assert (ids["jaune"], "revanche") in kinds and (ids["vert"], "voyage") in kinds
    assert (ids["rouge"], "monument") in kinds and (ids["bleu"], "monument") not in kinds
    # Un duo qui n'a pas joué ne reçoit rien, même désigné
    assert all(d.team_id != ids["rose"] for d in crates.due_for_stage(outcome, monument_team_ids=[ids["rose"]]))


def test_due_for_stage_single_player_and_monument_tie(session: Session):
    challenge = race_challenge(session, games_per_day=3)
    add_stages(session, 3, monument="miracle")
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    bleu = make_team(session, "Duo Bleu", "#3b82f6", 2, ["Chloé", "David"])
    game(session, "S1_R", rouge[1], at(1, 50))
    alone = crates.due_for_stage(_outcome(session, challenge, 1))
    assert [(d.team_id, d.kind) for d in alone] == [(rouge[0].id, "voyage")]  # un seul duo : pas de revanche
    # Égalité au monument (même seconde) : une caisse du monument par conquérant
    game(session, "S2_R", rouge[1], at(2, 50), kda=MIRACLE)
    game(session, "S2_B", bleu[1], at(2, 50), kda=MIRACLE)
    tie = crates.due_for_stage(_outcome(session, challenge, 2))
    assert sorted(d.team_id for d in tie if d.kind == "monument") == sorted([rouge[0].id, bleu[0].id])


def test_distributing_numbers():
    stages = [Stage(number=n, city=f"V{n}", starts_at=T0 + timedelta(days=n), ends_at=T0 + timedelta(days=n, hours=6))
              for n in range(1, 6)]
    assert crates.distributing_numbers(stages) == [1, 2, 3, 4]
    stages[4].starts_at = stages[4].ends_at = None  # étape 5 pas datée : la 4 devient l'arrivée finale
    assert crates.distributing_numbers(stages) == [1, 2, 3]
    assert crates.distributing_numbers(stages[:1]) == [] and crates.distributing_numbers([]) == []


# --------------------------------------------------------------------------- #
# Tournée
# --------------------------------------------------------------------------- #
def test_prepare_round_seals_due_crates_in_a_random_order(session: Session, course):
    ids = course["ids"]
    result = crates.prepare_round(session, 1, now=NOW, rng=random.Random(5))
    rows = _rows(session, 1)
    assert len(rows) == 5 and all(r.status == crates.SEALED and r.number is None for r in rows)
    assert sorted(r.seq for r in rows) == [1, 2, 3, 4, 5]
    by_seq = sorted(rows, key=lambda r: r.seq)
    assert [r.id for r in by_seq] == sorted(r.id for r in rows)  # les id croissent avec l'ordre d'ouverture
    assert {r.due_key for r in rows} == {f"s1:t{ids[n]}:base" for n in ("bleu", "rouge", "jaune", "vert")} | {
        f"s1:t{ids['bleu']}:monument"}
    current = result["round"]
    assert current["stage_number"] == 1 and current["city"] == "Genève" and (current["total"], current["opened"]) == (5, 0)
    assert current["next"]["id"] == by_seq[0].id and current["next"]["legendary_open"] is True
    assert current["next"]["guaranteed"] is False and current["next"]["odds"][0]["rarity"] == C
    for item in current["order"]:
        assert item["status"] == "sealed" and "rarity" not in item and "card_key" not in item
    event = bus.recent(types={"crates_ready"})[-1]["data"]
    assert event == {"stage_number": 1, "city": "Genève", "total": 5, "added": 5, "next": current["next"]}
    assert result["public"]["round"]["stage_number"] == 1


def test_prepare_round_refusals(session: Session, course):
    challenge = course["challenge"]
    provisional = at(1, STAGE_HOURS * 60 + 10)  # 10 min après la fin de l'étape 1
    with pytest.raises(crates.CrateError, match="pas encore définitive") as exc:
        crates.prepare_round(session, 1, now=provisional)
    assert exc.value.status_code == 400 and "provisoires jusqu'à 00:30" in str(exc.value)
    with pytest.raises(crates.CrateError, match="L'arrivée finale ne distribue pas de caisse.") as exc:
        crates.prepare_round(session, 3, now=NOW)
    assert exc.value.status_code == 400
    with pytest.raises(crates.CrateNotFound):
        crates.prepare_round(session, 9, now=NOW)
    with pytest.raises(crates.CrateNotFound, match="Duo introuvable."):
        crates.prepare_round(session, 1, last_team_id=999, now=NOW)
    with pytest.raises(crates.CrateError, match="Duo Rose n'a pas joué l'étape 1."):
        crates.prepare_round(session, 1, monument_team_ids=[course["ids"]["rose"]], now=NOW)
    crates.prepare_round(session, 1, now=NOW)
    with pytest.raises(crates.CrateConflict, match="déjà toutes là") as exc:
        crates.prepare_round(session, 1, now=NOW)
    assert exc.value.status_code == 409
    with pytest.raises(crates.CrateConflict, match=r"Termine d'abord les caisses de l'étape 1 \(5 à ouvrir\)."):
        crates.prepare_round(session, 2, now=NOW)
    # Hors course : format classique, course pas partie, course terminée
    for status, fmt, message in (
        (ChallengeStatus.RUNNING, "classic", crates.NOT_RACE),
        (ChallengeStatus.DRAWN, "race", crates.NOT_RUNNING),
        (ChallengeStatus.FINISHED, "race", crates.CLOSED),
    ):
        challenge.status, challenge.format = status, fmt
        session.add(challenge)
        session.commit()
        for action in (lambda: crates.prepare_round(session, 2, now=NOW), lambda: crates.open_next(session, now=NOW)):
            with pytest.raises(crates.CrateError) as exc:
                action()
            assert exc.value.status_code == 400 and str(exc.value) == message


def test_nobody_played_and_undated_stage(session: Session):
    race_challenge(session)
    stages = add_stages(session, 3)
    make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    with pytest.raises(crates.CrateError, match="Personne n'a joué l'étape 1"):
        crates.prepare_round(session, 1, now=NOW)
    stages[1].starts_at = stages[1].ends_at = None
    session.add(stages[1])
    session.commit()
    with pytest.raises(crates.CrateError, match="n'a pas de dates"):
        crates.prepare_round(session, 2, now=NOW)


def test_overrides_last_and_monument(session: Session, course):
    ids = course["ids"]
    crates.prepare_round(session, 1, last_team_id=None, monument_team_ids=[ids["rouge"]], now=NOW)
    kinds = {(r.team_id, r.kind) for r in _rows(session, 1)}
    assert kinds == {(ids["bleu"], "voyage"), (ids["rouge"], "voyage"), (ids["jaune"], "voyage"),
                     (ids["vert"], "voyage"), (ids["rouge"], "monument")}


def test_cancel_then_prepare_adds_only_the_missing_crates(session: Session, course):
    ids = course["ids"]
    crates.prepare_round(session, 1, now=NOW, rng=random.Random(1))
    opened = [crates.open_next(session, now=NOW, rng=random.Random(2))["crate"]["id"] for _ in range(2)]
    result = crates.cancel_round(session, 1)
    assert result["dropped"] == 3 and result["stage_number"] == 1
    assert bus.recent(types={"crates_cancelled"})[-1]["data"] == {"stage_number": 1, "dropped": 3}
    assert sorted(r.id for r in _rows(session, 1)) == sorted(opened)  # les caisses ouvertes restent acquises
    with pytest.raises(crates.CrateConflict, match="Aucune caisse non ouverte pour l'étape 1."):
        crates.cancel_round(session, 1)
    # Correction de l'organisateur : Jaune lanterne rouge ; seules les caisses manquantes reviennent
    crates.prepare_round(session, 1, last_team_id=ids["jaune"], now=NOW, rng=random.Random(3))
    rows = _rows(session, 1)
    assert len(rows) == 5 and len({r.due_key for r in rows}) == 5
    assert sorted(r.seq for r in rows if r.status == crates.SEALED) == [3, 4, 5]
    jaune_base = next(r for r in rows if r.due_key == f"s1:t{ids['jaune']}:base")
    assert jaune_base.kind == "revanche" or jaune_base.status != crates.SEALED


# --------------------------------------------------------------------------- #
# Ouverture et règles des légendaires
# --------------------------------------------------------------------------- #
def test_open_next_one_per_team_then_the_cap(session: Session, course):
    ids = course["ids"]
    crates.prepare_round(session, 1, now=NOW)
    order = [f"s1:t{ids['bleu']}:base", f"s1:t{ids['bleu']}:monument", f"s1:t{ids['rouge']}:base",
             f"s1:t{ids['vert']}:base", f"s1:t{ids['jaune']}:base"]
    _reorder(session, 1, order)
    payloads = _open_all(session, Always(99))  # toujours légendaire quand elle est ouverte
    got = [(p["crate"]["team"]["team_id"], p["crate"]["rarity"], p["crate"]["rule"], p["crate"]["number"]) for p in payloads]
    assert got == [
        (ids["bleu"], L, None, 1),
        (ids["bleu"], E, crates.RULE_ONCE, 2),  # une par duo : sa part passe aux épiques
        (ids["rouge"], L, None, 3),
        (ids["vert"], L, None, 4),  # la lanterne rouge (caisse de la revanche) la tire aussi
        (ids["jaune"], E, crates.RULE_CAP, 5),  # 3 légendaires sorties : plafond
    ]
    first = payloads[0]
    assert first["crate"]["card_key"] in LEGENDS and first["crate"]["reel"][56] == first["crate"]["card_key"]
    assert first["crate"]["odds"] == [{"rarity": C, "pct": 60}, {"rarity": R, "pct": 24}, {"rarity": E, "pct": 10},
                                      {"rarity": L, "pct": 6}]
    assert payloads[1]["crate"]["odds"] == [{"rarity": C, "pct": 0}, {"rarity": R, "pct": 70}, {"rarity": E, "pct": 30},
                                            {"rarity": L, "pct": 0}]
    assert payloads[1]["crate"]["card_key"] in malus.card_pool(E)
    assert not LEGENDS & set(payloads[1]["crate"]["reel"])  # pas d'or sur son tapis
    assert payloads[1]["hand"] == {"team_id": ids["bleu"], "count": 2, "limit": 2, "over": False}
    assert payloads[-1]["legendary"] == {"drawn": 3, "max": 3} and payloads[-1]["round"]["next"] is None
    assert payloads[-1]["round"]["opened"] == payloads[-1]["round"]["total"] == 5
    with pytest.raises(crates.CrateConflict, match="Aucune caisse à ouvrir."):
        crates.open_next(session, now=NOW)
    events = bus.recent(types={"crate_opened"})
    assert [e["data"]["crate"]["number"] for e in events] == [1, 2, 3, 4, 5]


def test_first_of_the_general_can_draw_the_legendary(session: Session, course):
    ids = course["ids"]
    state = race.load_race(session, course["challenge"], now=NOW)
    leader = state.standings[0].team.team_id
    crates.prepare_round(session, 1, now=NOW)
    rows = {r.team_id: r for r in _rows(session, 1) if r.kind != "monument"}
    _reorder(session, 1, [rows[leader].due_key] + [r.due_key for t, r in rows.items() if t != leader]
             + [f"s1:t{ids['bleu']}:monument"])
    payload = crates.open_next(session, now=NOW, rng=Always(99))
    assert payload["crate"]["team"]["team_id"] == leader and payload["crate"]["rarity"] == L


def test_expected_id_guards_against_double_clicks(session: Session, course):
    crates.prepare_round(session, 1, now=NOW)
    first = _rows(session, 1)[0].id
    crates.open_next(session, expected_id=first, now=NOW)
    with pytest.raises(crates.CrateConflict, match="déjà ouverte") as exc:
        crates.open_next(session, expected_id=first, now=NOW)
    assert exc.value.status_code == 409
    assert sum(1 for r in _rows(session) if r.status != crates.SEALED) == 1


def test_the_last_crate_of_the_race_guarantees_a_legendary(session: Session, course):
    crates.prepare_round(session, 1, now=NOW)
    stage_one = _open_all(session, Always(0))  # jamais de légendaire
    assert all(p["crate"]["rarity"] != L and p["crate"]["rule"] is None for p in stage_one)  # étape 1 : pas la dernière
    crates.prepare_round(session, 2, now=NOW)
    seen = []
    while True:
        view = crates.public_view(session, now=NOW)
        upcoming = view["round"]["next"] if view["round"] else None
        if upcoming is None:
            break
        payload = crates.open_next(session, now=NOW, rng=Always(0))
        seen.append((upcoming["guaranteed"], payload["crate"]["rarity"], payload["crate"]["rule"]))
    assert seen == [(False, C, None), (False, C, None), (True, L, crates.RULE_PITY)]
    last = crates.public_view(session, now=NOW)["history"][0]
    assert last["card_key"] in LEGENDS and last["odds"][-1] == {"rarity": L, "pct": 100}
    assert [o["pct"] for o in last["odds"]] == [0, 0, 0, 100]


def test_no_guarantee_once_a_legendary_is_out(session: Session, course):
    crates.prepare_round(session, 1, now=NOW)
    crates.open_next(session, now=NOW, rng=Always(99))
    _open_all(session, Always(0))
    crates.prepare_round(session, 2, now=NOW)
    last = _open_all(session, Always(0))[-1]["crate"]
    assert last["rarity"] == C and last["rule"] != crates.RULE_PITY


def test_no_guarantee_when_disabled(session: Session, course, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(malus, "LEGENDARY_GUARANTEED", False)
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(0))
    crates.prepare_round(session, 2, now=NOW)
    assert crates.public_view(session, now=NOW)["round"]["next"]["guaranteed"] is False
    assert all(p["crate"]["rarity"] == C for p in _open_all(session, Always(0)))


# --------------------------------------------------------------------------- #
# Mains et vues
# --------------------------------------------------------------------------- #
def test_set_status_moves_cards_freely_without_ranking_checks(session: Session, course):
    ids = course["ids"]
    crates.prepare_round(session, 1, now=NOW)
    sealed_id = _rows(session, 1)[-1].id
    crate = crates.open_next(session, now=NOW)["crate"]
    owner = crate["team"]["team_id"]
    other = next(team_id for team_id in ids.values() if team_id != owner)
    played = crates.set_status(session, crate["id"], crates.PLAYED, target_team_id=other, played_stage=2, now=NOW)
    assert played["crate"]["status"] == "played" and played["crate"]["target_team_id"] == other
    assert played["crate"]["played_stage"] == 2 and played["crate"]["resolved_at"] == NOW.isoformat()
    assert bus.recent(types={"crate_updated"})[-1]["data"] == {"id": crate["id"], "team_id": owner, "status": "played"}
    discarded = crates.set_status(session, crate["id"], crates.DISCARDED)["crate"]
    assert discarded["status"] == "discarded" and discarded["target_team_id"] is None
    back = crates.set_status(session, crate["id"], crates.IN_HAND)["crate"]
    assert back["status"] == "in_hand" and back["resolved_at"] is None and back["played_stage"] is None
    with pytest.raises(crates.CrateError, match="se viser lui-même"):
        crates.set_status(session, crate["id"], crates.PLAYED, target_team_id=owner)
    with pytest.raises(crates.CrateNotFound, match="Duo introuvable."):
        crates.set_status(session, crate["id"], crates.PLAYED, target_team_id=999)
    with pytest.raises(crates.CrateConflict, match="pas encore ouverte"):
        crates.set_status(session, sealed_id, crates.PLAYED)
    with pytest.raises(crates.CrateNotFound, match="Caisse introuvable."):
        crates.set_status(session, 999, crates.PLAYED)
    with pytest.raises(crates.CrateError):
        crates.set_status(session, crate["id"], "volée")
    # Course terminée : le registre se corrige encore
    course["challenge"].status = ChallengeStatus.FINISHED
    session.add(course["challenge"])
    session.commit()
    assert crates.set_status(session, crate["id"], crates.PLAYED, target_team_id=other)["crate"]["status"] == "played"


def test_public_view(session: Session, course):
    ids = course["ids"]
    empty = crates.public_view(session, now=NOW)
    assert empty["enabled"] is True and empty["closed"] is False and empty["round"] is None
    assert empty["history"] == empty["recent"] == [] and empty["last_number"] is None
    assert [s["state"] for s in empty["stages"]] == ["ready", "ready"]  # l'arrivée finale ne distribue pas
    assert empty["rules"] == malus.catalogue()["crates"] and empty["legendary"] == {"drawn": 0, "max": 3, "holders": []}
    assert [t["name"] for t in empty["teams"]] == ["Duo Rouge", "Duo Bleu", "Duo Vert", "Duo Jaune", "Duo Rose"]
    assert empty["teams"][0]["members"] == ["Alice", "Bob"] and empty["teams"][0]["slot"] == 1
    early = crates.public_view(session, now=at(1, 30))
    assert [s["state"] for s in early["stages"]] == ["waiting", "waiting"]

    crates.prepare_round(session, 1, now=NOW)
    _reorder(session, 1, [f"s1:t{ids['bleu']}:base", f"s1:t{ids['rouge']}:base", f"s1:t{ids['bleu']}:monument",
                          f"s1:t{ids['vert']}:base", f"s1:t{ids['jaune']}:base"])
    crates.open_next(session, now=NOW, rng=Always(99))  # Bleu : légendaire
    crates.open_next(session, now=NOW, rng=Always(0))  # Rouge : commune
    view = crates.public_view(session, now=NOW)
    assert [s["state"] for s in view["stages"]] == ["opening", "ready"]
    assert view["stages"][0] | {} == {"number": 1, "city": "Genève", "state": "opening", "total": 5, "opened": 2}
    current = view["round"]
    assert (current["opened"], current["total"]) == (2, 5) and current["next"]["team"]["team_id"] == ids["bleu"]
    assert current["next"]["legendary_open"] is False and current["next"]["rule"] == crates.RULE_ONCE
    assert current["next"]["odds"] == [{"rarity": C, "pct": 0}, {"rarity": R, "pct": 70}, {"rarity": E, "pct": 30},
                                       {"rarity": L, "pct": 0}]
    sealed = [item for item in current["order"] if item["status"] == "sealed"]
    assert len(sealed) == 3 and all("rarity" not in item and "card_key" not in item and "reel" not in item for item in sealed)
    assert set(sealed[0]) == {"id", "seq", "stage_number", "city", "kind", "kind_name", "kind_emoji", "reason", "team", "status"}
    assert view["legendary"] == {"drawn": 1, "max": 3, "holders": [ids["bleu"]]}
    assert [h["number"] for h in view["history"]] == [2, 1] and all("reel" not in h for h in view["history"])
    assert [r["number"] for r in view["recent"]] == [2, 1] and len(view["recent"][0]["reel"]) == 64
    assert view["recent"][1]["reel"][view["recent"][1]["win_index"]] == view["recent"][1]["card_key"]
    assert view["recent"][0]["start_index"] == 5 and abs(view["recent"][0]["stop_offset"]) <= 0.38
    assert view["last_number"] == 2
    bleu = next(t for t in view["teams"] if t["team_id"] == ids["bleu"])
    assert bleu["legendary_drawn"] is True and [c["rarity"] for c in bleu["hand"]] == [L]
    assert bleu["hand"][0]["card_key"] in LEGENDS
    summary = view["history"][1]
    assert summary["team"] == {"team_id": ids["bleu"], "name": "Duo Bleu", "color": "#3b82f6", "members": ["Chloé", "David"]}
    assert (summary["kind"], summary["kind_name"], summary["kind_emoji"], summary["reason"]) == (
        "voyage", "Caisse de voyage", "📦", "played")
    assert summary["opened_at"] == NOW.isoformat() and summary["status"] == "in_hand"


def test_over_limit_at_the_third_card_in_hand(session: Session, course):
    ids = course["ids"]
    crates.prepare_round(session, 1, now=NOW)
    _open_all(session, Always(0))
    crates.prepare_round(session, 2, now=NOW)
    payloads = _open_all(session, Always(0))
    bleu_payload = next(p for p in payloads if p["crate"]["team"]["team_id"] == ids["bleu"])
    assert bleu_payload["hand"] == {"team_id": ids["bleu"], "count": 3, "limit": 2, "over": True}
    teams = {t["team_id"]: t for t in crates.public_view(session, now=NOW)["teams"]}
    assert teams[ids["bleu"]]["over_limit"] is True and len(teams[ids["bleu"]]["hand"]) == 3
    assert teams[ids["rouge"]]["over_limit"] is False and teams[ids["rose"]]["hand"] == []


def test_admin_view(session: Session, course):
    ids = course["ids"]
    data = crates.admin_view(session, course["challenge"], now=NOW)
    assert data["blocked"] is None and data["round"] is None and [s["number"] for s in data["stages"]] == [1, 2]
    one = data["stages"][0]
    assert one["status"] == "final" and one["state"] == "ready" and one["can_prepare"] is True and one["blocked"] is None
    assert [p["team_id"] for p in one["played"]] == [ids["bleu"], ids["rouge"], ids["jaune"], ids["vert"]]
    assert one["played"][0] == {"team_id": ids["bleu"], "name": "Duo Bleu", "color": "#3b82f6", "position": 1}
    assert one["default_last_team_id"] == ids["vert"] and one["default_monument_team_ids"] == [ids["bleu"]]
    assert [(p["team_id"], p["kind"], p["reason"], p["exists"]) for p in one["proposal"]] == [
        (ids["bleu"], "voyage", "played", False), (ids["rouge"], "voyage", "played", False),
        (ids["jaune"], "voyage", "played", False), (ids["vert"], "revanche", "last", False),
        (ids["bleu"], "monument", "monument", False)]
    assert one["proposal"][3]["kind_emoji"] == "🏮" and one["proposal"][3]["key"] == f"s1:t{ids['vert']}:base"
    assert one["last_team_id"] == ids["vert"] and one["monument_team_ids"] == [ids["bleu"]] and one["missing"] == 5
    crates.prepare_round(session, 1, now=NOW)
    data = crates.admin_view(session, course["challenge"], now=NOW)
    one, two = data["stages"]
    # Tournée en cours : rien ne manque, mais on peut encore ajouter une caisse (monument corrigé)
    assert one["state"] == "opening" and one["sealed"] == 5 and one["can_prepare"] is True and one["blocked"] is None
    assert one["missing"] == 0 and all(p["exists"] and p["status"] == "sealed" for p in one["proposal"])
    assert len(one["existing"]) == 5 and not any(w.startswith("Le site propose") for w in one["warnings"])
    assert two["can_prepare"] is False and two["blocked"] == "Termine d'abord les caisses de l'étape 1 (5 à ouvrir)."
    assert data["round"]["stage_number"] == 1 and data["public"]["round"]["stage_number"] == 1
    # Étape en cours : bloquée, avec ses avertissements
    live = crates.admin_view(session, course["challenge"], now=at(2, 30))
    two = live["stages"][1]
    assert two["status"] == "live" and two["can_prepare"] is False
    assert two["blocked"].startswith("L'étape 2 n'est pas encore définitive (résultats provisoires jusqu'à ")
    assert any(w.startswith("Résultats provisoires jusqu'à") for w in two["warnings"])
    # Étape pas encore commencée : on ne parle pas de résultats provisoires
    early = crates.admin_view(session, course["challenge"], now=at(2, -60))
    assert early["stages"][1]["status"] == "upcoming"
    assert early["stages"][1]["blocked"] == "L'étape 2 n'a pas encore commencé."


def test_admin_view_shows_the_crates_in_base_and_the_correction_path(session: Session, course):
    """Après une correction (lanterne rouge et monument choisis par l'organisateur), puis une annulation
    avec une caisse déjà ouverte : les caisses en base font foi, et les manquantes se préparent à nouveau
    avec d'autres choix."""
    ids = course["ids"]
    crates.prepare_round(session, 1, last_team_id=ids["jaune"], monument_team_ids=[ids["rouge"]], now=NOW)
    one = crates.admin_view(session, course["challenge"], now=NOW)["stages"][0]
    assert one["default_last_team_id"] == ids["vert"] and one["last_team_id"] == ids["jaune"]
    assert one["default_monument_team_ids"] == [ids["bleu"]] and one["monument_team_ids"] == [ids["rouge"]]
    kinds = {(p["team_id"], p["kind"], p["reason"]) for p in one["proposal"]}
    assert (ids["jaune"], "revanche", "last") in kinds and (ids["vert"], "voyage", "played") in kinds
    assert (ids["rouge"], "monument", "monument") in kinds and (ids["bleu"], "monument", "monument") not in kinds
    assert one["missing"] == 0 and all(p["exists"] for p in one["proposal"])
    # Le site proposait autre chose : l'organisateur est prévenu tant que la tournée n'est pas finie
    assert "Le site propose aussi Duo Bleu pour le monument : coche-le s'il l'a bien conquis." in one["warnings"]
    # Une caisse ouverte (Duo Rouge, monument), puis annulation des autres
    keys = [r.due_key for r in _rows(session, 1)]
    first = f"s1:t{ids['rouge']}:monument"
    _reorder(session, 1, [first, *[k for k in keys if k != first]])
    crates.open_next(session, now=NOW, rng=Always(0))
    assert crates.cancel_round(session, 1)["dropped"] == 4
    one = crates.admin_view(session, course["challenge"], now=NOW)["stages"][0]
    assert one["state"] == "done" and one["opened"] == 1 and one["sealed"] == 0
    assert one["can_prepare"] is True and one["blocked"] is None and one["missing"] == 4
    assert one["last_team_id"] == ids["vert"]  # plus de revanche en base : celle du site
    assert one["monument_team_ids"] == [ids["rouge"]]  # la caisse du monument ouverte reste
    assert [(p["team_id"], p["exists"]) for p in one["proposal"] if p["kind"] == "monument"] == [(ids["rouge"], True)]
    # L'organisateur corrige : Jaune lanterne rouge, Bleu aussi au monument
    crates.prepare_round(session, 1, last_team_id=ids["jaune"], monument_team_ids=[ids["rouge"], ids["bleu"]], now=NOW)
    rows = {r.due_key: r for r in _rows(session, 1)}
    assert rows[f"s1:t{ids['jaune']}:base"].kind == "revanche" and rows[f"s1:t{ids['vert']}:base"].kind == "voyage"
    assert rows[f"s1:t{ids['bleu']}:monument"].status == crates.SEALED and len(rows) == 6
    one = crates.admin_view(session, course["challenge"], now=NOW)["stages"][0]
    assert one["last_team_id"] == ids["jaune"] and sorted(one["monument_team_ids"]) == sorted([ids["rouge"], ids["bleu"]])
    assert one["missing"] == 0 and one["state"] == "opening"


def test_public_stage_state_is_empty_when_nobody_played(session: Session):
    challenge = race_challenge(session, games_per_day=3)
    add_stages(session, 3)
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    game(session, "S1_R", rouge[1], at(1, 60), lp=[20, 20])  # étape 1 jouée, étape 2 non
    view = crates.public_view(session, now=after_all(3))
    assert [(s["number"], s["state"]) for s in view["stages"]] == [(1, "ready"), (2, "empty")]
    admin = crates.admin_view(session, challenge, now=after_all(3))
    assert [s["state"] for s in admin["stages"]] == ["ready", "empty"]
    assert admin["stages"][1]["blocked"] == "Personne n'a joué l'étape 2 : aucune caisse à préparer."


def test_admin_view_warnings(session: Session):
    challenge = race_challenge(session, games_per_day=3)
    add_stages(session, 3)
    rouge = make_team(session, "Duo Rouge", "#ef4444", 1, ["Alice", "Bob"])
    game(session, "S1_R", rouge[1], at(1, 60), lp=[20, None])  # LP inconnus pour Bob
    # Étape 1 définitive, départ de l'étape 2 dans 1 h
    now = at(2, -60)
    one = crates.admin_view(session, challenge, now=now)["stages"][0]
    assert one["can_prepare"] is True and one["default_last_team_id"] is None
    assert one["warnings"] == [
        "LP en attente pour Duo Rouge : vérifie le classement avant de préparer.",
        "Un seul duo a joué : pas de lanterne rouge.",
        "Le départ de l'étape 2 est dans moins de 2 h : les duos auront peu de temps pour choisir.",
    ]
    challenge.format = "classic"
    session.add(challenge)
    session.commit()
    classic = crates.admin_view(session, challenge, now=now)
    assert classic["blocked"] == crates.NOT_RACE and all(not s["can_prepare"] for s in classic["stages"])


def test_crate_view_and_helpers(session: Session, course):
    crates.prepare_round(session, 1, now=NOW)
    sealed = _rows(session, 1)[0]
    with pytest.raises(crates.CrateNotFound):
        crates.crate_view(session, sealed.id)
    opened = crates.open_next(session, now=NOW)["crate"]
    full = crates.crate_view(session, opened["id"])
    assert full["reel"] == opened["reel"] and full["win_index"] == 56 and full["number"] == 1
    assert crates.crates_exist(session) and crates.crates_exist_from(session, 1)
    assert not crates.crates_exist_from(session, 2)
    assert crates.unannounced_opened(session, 1) == 1
    row = session.get(MalusCrate, opened["id"])
    assert json.loads(row.reel)[56] == row.card_key and json.loads(row.odds)[0][0] == C
    crates.delete_team_crates(session, row.team_id)
    session.commit()
    assert all(r.team_id != row.team_id for r in _rows(session))
    crates.reset_crates(session)
    session.commit()
    assert _rows(session) == []
