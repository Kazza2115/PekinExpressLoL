"""Roue des duos (`app.services.wheel`) : règles (seul l'écart de rang interdit, les bans et les
préférences sont des poids secrets), couplage parfait, tirage pondéré, parts publiques égales,
révélation, déroulé start/spin/finish/cancel en base, bans bravés (organisateur) et tirage
instantané (`perform_draw`)."""

from __future__ import annotations

import itertools
import json
import random
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from app.db.models import (
    Challenge,
    ChallengeStatus,
    DraftChoice,
    Player,
    Queue,
    RankSnapshot,
    Team,
    WheelState,
    utcnow,
)
from app.events import bus
from app.services import wheel
from app.services.draw import EVEN_COUNT_MESSAGE, TEAM_PALETTE, draw_pairs, perform_draw
from app.services.wheel import (
    Choice,
    DraftRules,
    PairingGraph,
    WheelConflict,
    WheelError,
    WheelNotFound,
    compute_reveal,
    draw_constrained_pairs,
    equal_shares,
    feasibility_problem,
    french_join,
    ranks_compatible,
    spin_options,
    tier_level,
    weighted_pick,
)

# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------


def setup_players(
    session: Session,
    count: int = 8,
    *,
    tiers: dict[int, str | None] | None = None,
    status: ChallengeStatus = ChallengeStatus.REGISTRATION,
    unlinked: set[int] | None = None,
    inactive: set[int] | None = None,
) -> tuple[Challenge, list[Player]]:
    """Challenge + `count` joueurs « J1 »… ; `tiers` (index → tier) crée un relevé Solo/Duo."""
    challenge = Challenge(status=status)
    session.add(challenge)
    players = []
    for i in range(1, count + 1):
        player = Player(
            display_name=f"J{i}",
            game_name=f"J{i}",
            tag_line="EUW",
            puuid=None if i in (unlinked or set()) else f"puuid-{i}",
            linked_at=None if i in (unlinked or set()) else utcnow(),
            active=i not in (inactive or set()),
        )
        session.add(player)
        players.append(player)
    session.commit()
    for player in players:
        session.refresh(player)
    for index, tier in (tiers or {}).items():
        add_tier(session, players[index - 1], tier)
    session.refresh(challenge)
    return challenge, players


def add_tier(session: Session, player: Player, tier: str | None, *, queue: Queue = Queue.SOLO, ago_min: int = 0) -> None:
    session.add(
        RankSnapshot(
            player_id=player.id,
            queue=queue,
            tier=tier,
            rank=None if tier in (None, "MASTER", "GRANDMASTER", "CHALLENGER") else "II",
            lp=40,
            captured_at=utcnow() - timedelta(minutes=ago_min),
        )
    )
    session.commit()


def choose(session: Session, player: Player, ban: Player | None = None, pref: Player | None = None) -> None:
    wheel.set_choice(
        session, player.id, ban_player_id=ban.id if ban else None, pref_player_id=pref.id if pref else None
    )


def run_wheel(session: Session, seed: int = 0) -> tuple:
    """Lance la roue et la fait tourner jusqu'au bout (sans valider)."""
    rng = random.Random(seed)
    wheel.start_wheel(session, rng=rng)
    spins = []
    while True:
        view = wheel.public_view(session)
        if not view["remaining"]:
            return view, spins
        spins.append(wheel.spin_wheel(session, rng=rng))


def brute_force_perfect(ids: list[int], allowed) -> bool:
    if not ids:
        return True
    first, rest = ids[0], ids[1:]
    return any(allowed(first, other) and brute_force_perfect([x for x in rest if x != other], allowed) for other in rest)


# ---------------------------------------------------------------------------
# Rangs
# ---------------------------------------------------------------------------


class TestRanks:
    def test_tier_levels(self):
        assert tier_level("IRON") == 0
        assert tier_level("gold") == 3
        assert tier_level("DIAMOND") == 6
        assert tier_level("MASTER") == tier_level("GRANDMASTER") == tier_level("CHALLENGER") == 7
        assert tier_level(None) is None
        assert tier_level("") is None
        assert tier_level("UNRANKED") is None

    @pytest.mark.parametrize(
        ("a", "b", "gap", "ok"),
        [
            ("GOLD", "PLATINUM", 1, True),
            ("GOLD", "GOLD", 0, True),
            ("GOLD", "PLATINUM", 0, False),
            ("GOLD", "EMERALD", 1, False),
            ("GOLD", "EMERALD", 2, True),
            ("DIAMOND", "MASTER", 1, True),
            ("DIAMOND", "CHALLENGER", 1, True),  # Master+ = un seul tier au-dessus de Diamant
            ("EMERALD", "MASTER", 1, False),
            ("MASTER", "CHALLENGER", 0, True),
            ("IRON", None, 0, True),  # sans rang : compatible avec tout le monde
            (None, "CHALLENGER", 0, True),
            (None, None, 0, True),
        ],
    )
    def test_ranks_compatible(self, a, b, gap, ok):
        assert ranks_compatible(a, b, gap) is ok
        assert ranks_compatible(b, a, gap) is ok


# ---------------------------------------------------------------------------
# Règles et poids
# ---------------------------------------------------------------------------


class TestDraftRules:
    def test_ban_is_a_weight_never_a_wall(self):
        rules = DraftRules([1, 2, 3], choices={1: Choice(ban=2)})
        assert rules.banned(1, 2) and rules.banned(2, 1)
        assert rules.bans(1, 2) and not rules.bans(2, 1)
        # Le duo reste possible, dans les deux sens, mais bien moins probable
        assert rules.allowed(1, 2) and rules.allowed(2, 1)
        assert rules.allowed(1, 3) and rules.allowed(2, 3)
        assert not rules.allowed(1, 1)
        assert rules.weight(1, 2) == pytest.approx(0.25) == rules.weight(2, 1)
        assert rules.weight(1, 3) == pytest.approx(1.0)

    def test_rank_check_can_be_disabled(self):
        tiers = {1: "IRON", 2: "DIAMOND"}
        assert not DraftRules([1, 2], tiers=tiers, rank_check=True, max_tier_gap=1).allowed(1, 2)
        assert DraftRules([1, 2], tiers=tiers, rank_check=False, max_tier_gap=1).allowed(1, 2)
        assert DraftRules([1, 2], tiers=tiers, rank_check=True, max_tier_gap=6).allowed(1, 2)

    def test_weights(self):
        rules = DraftRules([1, 2, 3, 4], choices={1: Choice(pref=2), 2: Choice(pref=1), 3: Choice(pref=1)})
        assert rules.weight(1, 2) == pytest.approx(1.6) == rules.weight(2, 1)
        assert rules.weight(1, 3) == pytest.approx(1.3) == rules.weight(3, 1)
        assert rules.weight(3, 4) == pytest.approx(1.0)

    def test_ban_weights_multiply_with_preferences(self):
        assert (wheel.WEIGHT_BAN_ONE_WAY, wheel.WEIGHT_BAN_MUTUAL) == (0.25, 0.1)
        rules = DraftRules(
            [1, 2, 3, 4, 5, 6],
            choices={
                1: Choice(ban=2),
                2: Choice(ban=1),  # 1 ↔ 2 : ban réciproque
                3: Choice(ban=4),
                4: Choice(pref=3),  # 3 bannit 4 qui veut 3 : 1,3 × 0,25
                5: Choice(ban=6, pref=1),
            },
        )
        assert rules.weight(1, 2) == pytest.approx(0.1) == rules.weight(2, 1)
        assert rules.weight(3, 4) == pytest.approx(1.3 * 0.25) == rules.weight(4, 3)
        assert rules.weight(5, 6) == pytest.approx(0.25)
        assert rules.weight(5, 1) == pytest.approx(1.3)
        # Aucun ban n'interdit un duo : tout le monde peut aller avec tout le monde
        assert all(rules.allowed(a, b) for a, b in itertools.permutations(range(1, 7), 2))

    def test_sanitize_choices_drops_outsiders(self):
        clean = wheel.sanitize_choices(
            {1: Choice(ban=9, pref=2), 2: Choice(ban=2, pref=2), 3: Choice(ban=4, pref=4), 9: Choice(pref=1)}, [1, 2, 3, 4]
        )
        assert clean == {1: Choice(None, 2), 3: Choice(4, None)}

    def test_french_join(self):
        assert french_join([]) == ""
        assert french_join(["A"]) == "A"
        assert french_join(["A", "B"]) == "A et B"
        assert french_join(["A", "B", "C"]) == "A, B et C"


# ---------------------------------------------------------------------------
# Couplage parfait (bitmask)
# ---------------------------------------------------------------------------


class TestPairingGraph:
    def test_complete_graph(self):
        graph = PairingGraph(list(range(1, 9)), lambda a, b: True)
        assert graph.has_perfect_matching(range(1, 9))
        assert graph.has_perfect_matching([])
        assert not graph.has_perfect_matching([1, 2, 3])

    def test_isolated_player(self):
        graph = PairingGraph([1, 2, 3, 4], lambda a, b: 4 not in (a, b))
        assert not graph.has_perfect_matching([1, 2, 3, 4])
        assert graph.has_perfect_matching([1, 2])
        assert graph.unmatched([1, 2, 3, 4]) in ([3, 4], [1, 4], [2, 4])

    def test_star_has_no_perfect_matching(self):
        # 1, 2 et 3 ne peuvent aller qu'avec 4 ; 5 et 6 entre eux
        edges = {frozenset(e) for e in [(1, 4), (2, 4), (3, 4), (5, 6)]}
        graph = PairingGraph([1, 2, 3, 4, 5, 6], lambda a, b: frozenset((a, b)) in edges)
        assert not graph.has_perfect_matching([1, 2, 3, 4, 5, 6])
        assert len(graph.unmatched([1, 2, 3, 4, 5, 6])) == 2

    @pytest.mark.parametrize("seed", range(40))
    def test_matches_brute_force(self, seed):
        rng = random.Random(seed)
        n = rng.choice([2, 4, 6, 8])
        ids = list(range(10, 10 + n))
        density = rng.uniform(0.15, 0.8)
        edges = {frozenset(p) for p in itertools.combinations(ids, 2) if rng.random() < density}
        allowed = lambda a, b: frozenset((a, b)) in edges  # noqa: E731
        graph = PairingGraph(ids, allowed)
        assert graph.has_perfect_matching(ids) == brute_force_perfect(ids, allowed)
        # Sous-ensembles : même réponse que la recherche exhaustive
        subset = [pid for pid in ids if rng.random() < 0.7]
        assert graph.has_perfect_matching(subset) == (len(subset) % 2 == 0 and brute_force_perfect(subset, allowed))
        # Les joueurs laissés seuls : un couplage maximum
        alone = graph.unmatched(ids)
        assert (not alone) == graph.has_perfect_matching(ids)
        assert len(alone) % 2 == 0

    def test_twenty_players_is_fast(self):
        ids = list(range(20))
        graph = PairingGraph(ids, lambda a, b: (a + b) % 3 != 0)
        assert graph.has_perfect_matching(ids) in (True, False)


class TestFeasibility:
    def test_ok(self):
        assert feasibility_problem(DraftRules([1, 2, 3, 4]), {}) == (None, [])

    @pytest.mark.parametrize("ids", [[], [1], [1, 2, 3]])
    def test_odd_or_empty(self, ids):
        assert feasibility_problem(DraftRules(ids), {}) == (EVEN_COUNT_MESSAGE, [])

    def test_names_lonely_players(self):
        rules = DraftRules([1, 2, 3, 4], tiers={1: "IRON", 2: "DIAMOND", 3: "DIAMOND", 4: "DIAMOND"}, max_tier_gap=1)
        message, blocked = feasibility_problem(rules, {1: "Alice", 2: "Bob", 3: "Chloé", 4: "Dan"})
        assert blocked == [1]
        assert "Alice n'a aucun partenaire possible" in message

    def test_names_several_lonely_players(self):
        rules = DraftRules(
            [1, 2, 3, 4], tiers={1: "IRON", 2: "CHALLENGER", 3: "GOLD", 4: "GOLD"}, choices={3: Choice(pref=4)}
        )
        message, blocked = feasibility_problem(rules, {1: "Alice", 2: "Bob", 3: "Chloé", 4: "Dan"})
        assert sorted(blocked) == [1, 2]
        assert "Alice et Bob n'ont aucun partenaire possible" in message

    def test_names_leftovers_without_lonely_player(self):
        # Fer et Argent ne peuvent aller qu'avec Bronze ; les trois Diamant entre eux : 2 restent seuls
        tiers = {1: "IRON", 2: "BRONZE", 3: "SILVER", 4: "DIAMOND", 5: "DIAMOND", 6: "DIAMOND"}
        rules = DraftRules([1, 2, 3, 4, 5, 6], tiers=tiers)
        names = {1: "Alice", 2: "Bob", 3: "Chloé", 4: "Dan", 5: "Eve", 6: "Fred"}
        message, blocked = feasibility_problem(rules, names)
        assert len(blocked) == 2
        assert "avec l'écart de rang" in message and "resteraient sans partenaire possible" in message
        assert "Assouplis le contrôle des rangs" in message
        assert "ban" not in message

    def test_bans_never_make_the_draw_impossible(self):
        # Tout le monde bannit tout le monde (un ban chacun, en cercle et réciproques) : faisable
        circle = DraftRules([1, 2, 3, 4], choices={1: Choice(ban=2), 2: Choice(ban=3), 3: Choice(ban=1)})
        assert feasibility_problem(circle, {}) == (None, [])
        mutual = DraftRules([1, 2], choices={1: Choice(ban=2), 2: Choice(ban=1)})
        assert feasibility_problem(mutual, {}) == (None, [])
        # Seul l'écart de rang peut bloquer
        ranked = DraftRules([1, 2], tiers={1: "IRON", 2: "DIAMOND"}, choices={1: Choice(pref=2)})
        message, blocked = feasibility_problem(ranked, {1: "Alice", 2: "Bob"})
        assert "Alice et Bob n'ont aucun partenaire possible (écart de rang)" in message
        assert sorted(blocked) == [1, 2]
        assert feasibility_problem(DraftRules([1, 2], tiers={1: "IRON", 2: "DIAMOND"}, rank_check=False), {}) == (None, [])


# ---------------------------------------------------------------------------
# Tours de roue
# ---------------------------------------------------------------------------


class TestSpinOptions:
    def test_only_partners_keeping_a_full_pairing(self):
        # Écart de rang : 3 (Fer) ne peut aller qu'avec 1 (Bronze) ; quand 1 tourne, sa seule option est 3
        rules = DraftRules([1, 2, 3, 4], tiers={1: "BRONZE", 2: "SILVER", 3: "IRON", 4: "SILVER"}, choices={1: Choice(ban=3)})
        graph = rules.graph()
        assert spin_options(rules, graph, 1, [1, 2, 3, 4]) == [(3, pytest.approx(0.25))]  # banni, mais forcé
        assert [pid for pid, _ in spin_options(rules, graph, 2, [1, 2, 3, 4])] == [4]

    def test_weights_in_options(self):
        rules = DraftRules([1, 2, 3, 4], choices={1: Choice(pref=2), 2: Choice(pref=1), 3: Choice(pref=1)})
        options = dict(spin_options(rules, rules.graph(), 1, [1, 2, 3, 4]))
        assert options == {2: pytest.approx(1.6), 3: pytest.approx(1.3), 4: pytest.approx(1.0)}

    def test_banned_partner_stays_on_the_wheel(self):
        rules = DraftRules([1, 2, 3, 4], choices={1: Choice(ban=2), 2: Choice(ban=1), 3: Choice(ban=1)})
        options = dict(spin_options(rules, rules.graph(), 1, [1, 2, 3, 4]))
        assert options == {2: pytest.approx(0.1), 3: pytest.approx(0.25), 4: pytest.approx(1.0)}

    def test_options_do_not_depend_on_choices(self):
        """Mêmes partenaires, dans le même ordre, avec ou sans choix : seul le poids (secret) change."""
        ids = list(range(1, 9))
        tiers = {1: "GOLD", 2: "GOLD", 3: "PLATINUM", 4: "SILVER", 5: "IRON", 6: "BRONZE", 7: None, 8: "GOLD"}
        plain = DraftRules(ids, tiers=tiers)
        rng = random.Random(5)
        for _ in range(30):
            choices = {}
            for pid in ids:
                others = [o for o in ids if o != pid]
                ban = rng.choice(others)
                choices[pid] = Choice(ban, rng.choice([o for o in others if o != ban]))
            secret = DraftRules(ids, choices=choices, tiers=tiers)
            remaining = rng.sample(ids, len(ids))
            for chooser in remaining:
                with_choices = [pid for pid, _ in spin_options(secret, secret.graph(), chooser, remaining)]
                without = [pid for pid, _ in spin_options(plain, plain.graph(), chooser, remaining)]
                assert with_choices == without

    def test_equal_shares(self):
        assert equal_shares([2, 3, 4]) == [(2, 0.3333), (3, 0.3333), (4, 0.3333)]
        assert equal_shares([7, 8]) == [(7, 0.5), (8, 0.5)]
        assert equal_shares([9]) == [(9, 1.0)]
        assert equal_shares([]) == []

    def test_weighted_pick_honours_the_true_weights(self):
        """Tirage côté serveur (graine fixe) : ban × 0,25, ban réciproque × 0,1, préférence × 1,3 /
        × 1,6, ban × préférence, par rapport à un partenaire neutre."""
        draws = 120_000
        rng = random.Random(2024)
        # 1 tourne : 2, 7, 8 neutres ; 3 a banni 1 ; 1 et 4 se sont bannis ; 5 veut 1 ; 1 et 6 se veulent
        rules = DraftRules(
            list(range(1, 9)),
            choices={1: Choice(ban=4, pref=6), 3: Choice(ban=1), 4: Choice(ban=1), 5: Choice(pref=1), 6: Choice(pref=1)},
        )
        options = spin_options(rules, rules.graph(), 1, list(range(1, 9)))
        counts = Counter(weighted_pick(options, rng) for _ in range(draws))
        neutral = (counts[2] + counts[7] + counts[8]) / 3
        for partner, factor in ((3, 0.25), (4, 0.1), (5, 1.3), (6, 1.6)):
            assert counts[partner] / neutral == pytest.approx(factor, rel=0.08), partner
        # A bannit B, qui veut A : 1,3 × 0,25
        combo = DraftRules([1, 2, 3, 4], choices={1: Choice(ban=2), 2: Choice(pref=1)})
        options = spin_options(combo, combo.graph(), 1, [1, 2, 3, 4])
        counts = Counter(weighted_pick(options, rng) for _ in range(draws))
        assert counts[2] / ((counts[3] + counts[4]) / 2) == pytest.approx(1.3 * 0.25, rel=0.06)

    def test_weighted_pick_distribution(self):
        rng = random.Random(3)
        counts = Counter(weighted_pick([(1, 1.0), (2, 3.0)], rng) for _ in range(4000))
        assert 0.70 < counts[2] / 4000 < 0.80

    def test_weighted_pick_without_options(self):
        with pytest.raises(WheelError):
            weighted_pick([], random.Random(0))


class TestConstrainedDraw:
    def test_all_players_once_and_rules_respected(self):
        rules = DraftRules(
            list(range(1, 9)),
            choices={1: Choice(ban=2, pref=3), 4: Choice(ban=5), 6: Choice(ban=1, pref=7)},
            tiers={1: "IRON", 2: "IRON", 3: "BRONZE", 4: "GOLD", 5: "PLATINUM", 6: "GOLD", 7: None, 8: "SILVER"},
        )
        for seed in range(150):
            pairs = draw_constrained_pairs(rules, rng=random.Random(seed))
            flat = [pid for pair in pairs for pid in pair]
            assert sorted(flat) == list(range(1, 9))
            assert all(rules.allowed(a, b) for a, b in pairs)

    def test_infeasible_raises_with_names(self):
        rules = DraftRules([1, 2], tiers={1: "IRON", 2: "DIAMOND"})
        with pytest.raises(WheelError, match="Alice et Bob n'ont aucun partenaire"):
            draw_constrained_pairs(rules, {1: "Alice", 2: "Bob"}, rng=random.Random(0))

    def test_banned_pair_can_still_be_drawn(self):
        # Ban réciproque et 2 joueurs : le duo est forcé, jamais d'erreur
        rules = DraftRules([1, 2], choices={1: Choice(ban=2), 2: Choice(ban=1)})
        for seed in range(5):
            assert [set(pair) for pair in draw_constrained_pairs(rules, rng=random.Random(seed))] == [{1, 2}]

    @pytest.mark.parametrize(
        ("choices", "expected"),
        [
            ({}, 1 / 11),  # 12 joueurs, aucun choix : 1 chance sur 11
            ({1: Choice(ban=2)}, 0.0371),  # ban d'un seul côté : ≈ 2,5 fois moins
            ({1: Choice(ban=2), 2: Choice(ban=1)}, 0.0242),  # ban réciproque : ≈ 3,8 fois moins
        ],
    )
    def test_ban_lowers_the_odds_end_to_end(self, choices, expected):
        """De bout en bout, à 12 joueurs (graine fixe) : les chiffres de la doc (README, docs/v2-course.md)."""
        rules = DraftRules(list(range(1, 13)), choices=choices)
        rng = random.Random(77)
        draws = 30_000
        together = sum(1 for _ in range(draws) if any({a, b} == {1, 2} for a, b in draw_constrained_pairs(rules, rng=rng)))
        assert together > 0  # jamais impossible
        assert together / draws == pytest.approx(expected, rel=0.12)

    def test_mutual_preference_is_a_small_bonus(self):
        rules = DraftRules([1, 2, 3, 4], choices={1: Choice(pref=2), 2: Choice(pref=1)})
        rng = random.Random(11)
        draws = 4000
        together = sum(1 for _ in range(draws) if any({a, b} == {1, 2} for a, b in draw_constrained_pairs(rules, rng=rng)))
        # Uniforme : 1/3 ; avec le bonus ×1,6 : ≈ 0,389 (petit bonus, pas une garantie)
        assert 0.36 < together / draws < 0.42

    def test_never_stuck_on_random_constraints(self):
        tiers_pool = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", None]
        checked = 0
        for seed in range(300):
            rng = random.Random(seed)
            n = rng.choice([4, 6, 8, 10])
            ids = list(range(1, n + 1))
            choices = {}
            for pid in ids:
                others = [o for o in ids if o != pid]
                ban = rng.choice(others + [None])
                pref = rng.choice([o for o in others if o != ban] + [None])
                choices[pid] = Choice(ban, pref)
            rules = DraftRules(ids, choices=choices, tiers={pid: rng.choice(tiers_pool) for pid in ids}, max_tier_gap=rng.choice([1, 2]))
            if feasibility_problem(rules, {})[0]:
                with pytest.raises(WheelError):
                    draw_constrained_pairs(rules, rng=rng)
                continue
            checked += 1
            pairs = draw_constrained_pairs(rules, rng=rng)
            assert sorted(pid for pair in pairs for pid in pair) == ids
            assert all(rules.allowed(a, b) for a, b in pairs)
        assert checked > 50


# ---------------------------------------------------------------------------
# Révélation
# ---------------------------------------------------------------------------

NAMES = {1: "Alice", 2: "Bob", 3: "Chloé", 4: "Dan", 5: "Eve", 6: "Fred"}


def kinds(reveal):
    return [e["kind"] for e in reveal["entries"]]


class TestReveal:
    def test_mutual_together(self):
        reveal = compute_reveal([(1, 2), (3, 4)], {1: Choice(pref=2), 2: Choice(pref=1)}, NAMES)
        assert kinds(reveal) == ["mutual"]
        entry = reveal["entries"][0]
        assert entry["emoji"] == "💞"
        assert entry["text"] == "💞 Alice et Bob se sont choisis… et la roue les a réunis !"
        assert reveal["summary"]["fulfilled"] == 2 and reveal["summary"]["wishes"] == 2

    def test_granted(self):
        reveal = compute_reveal([(1, 2), (3, 4)], {1: Choice(pref=2)}, NAMES)
        assert kinds(reveal) == ["granted"]
        assert reveal["entries"][0]["text"] == "💘 Alice voulait Bob : vœu exaucé !"

    def test_rateau_says_who_they_got(self):
        reveal = compute_reveal([(1, 3), (2, 4)], {1: Choice(pref=2)}, NAMES)
        assert kinds(reveal) == ["rateau"]
        assert reveal["entries"][0]["text"] == "💔 Alice voulait Bob… râteau ! Alice repart avec Chloé."
        assert reveal["entries"][0]["partner_id"] == 3

    def test_triangle(self):
        # Alice → Bob → Chloé ; Bob a eu Chloé, Alice repart avec Dan
        reveal = compute_reveal([(1, 4), (2, 3)], {1: Choice(pref=2), 2: Choice(pref=3)}, NAMES)
        assert kinds(reveal) == ["granted", "triangle"]
        triangle = reveal["entries"][1]
        assert triangle["via_id"] == 3
        assert triangle["text"] == "🙃 Alice voulait Bob, qui voulait Chloé (et l'a eu)… Alice repart avec Dan."

    def test_triangle_without_happy_end(self):
        reveal = compute_reveal([(1, 4), (2, 5), (3, 6)], {1: Choice(pref=2), 2: Choice(pref=3)}, NAMES)
        assert kinds(reveal) == ["triangle", "rateau"]
        assert "(et l'a eu)" not in reveal["entries"][0]["text"]

    def test_mutual_but_separated(self):
        reveal = compute_reveal([(1, 3), (2, 4)], {1: Choice(pref=2), 2: Choice(pref=1)}, NAMES)
        assert kinds(reveal) == ["rateau"]
        entry = reveal["entries"][0]
        assert entry["mutual"] is True
        assert entry["text"] == (
            "💔 Alice et Bob se voulaient… mais la roue en a décidé autrement : Alice repart avec Chloé, Bob avec Dan."
        )

    def test_order_and_summary(self):
        choices = {1: Choice(pref=2), 2: Choice(pref=1), 3: Choice(pref=1), 4: Choice(pref=5), 5: Choice(pref=6), 6: Choice(pref=4)}
        reveal = compute_reveal([(1, 2), (3, 4), (5, 6)], choices, NAMES)
        # 1↔2 réunis ; 5 a eu 6 ; 3 → 1 → 2, 4 → 5 → 6 et 6 → 4 → 5 : triangles
        assert kinds(reveal) == ["mutual", "granted", "triangle", "triangle", "triangle"]
        summary = reveal["summary"]
        assert summary == {
            "mutual": 1, "granted": 1, "triangle": 3, "rateau": 0, "wishes": 6, "fulfilled": 3,
            "ban_braved": 0, "ban_mutual": 0, "ban": 0, "bans": 0, "braved": 0,
        }  # fmt: skip
        assert reveal["bans"] == []

    def test_bans_are_revealed_at_the_end(self):
        reveal = compute_reveal([(1, 2), (3, 4)], {1: Choice(ban=3), 2: Choice(ban=4)}, NAMES)
        assert reveal["entries"] == []
        assert reveal["summary"]["wishes"] == 0
        assert [(e["kind"], e["from_id"], e["to_id"]) for e in reveal["bans"]] == [("ban", 1, 3), ("ban", 2, 4)]
        assert reveal["bans"][0]["text"] == "🚫 Alice avait banni Chloé : ban respecté."
        assert reveal["summary"]["bans"] == 2 and reveal["summary"]["braved"] == 0

    def test_ban_kinds_and_order(self):
        # 1↔3 bannis l'un l'autre mais réunis ; 2 a banni 4, réunis ; 5↔6 bannis l'un l'autre, séparés
        choices = {1: Choice(ban=3), 3: Choice(ban=1), 2: Choice(ban=4), 5: Choice(ban=6), 6: Choice(ban=5)}
        reveal = compute_reveal([(1, 3), (2, 4), (5, 7), (6, 8)], choices, {**NAMES, 7: "Gus", 8: "Hana"})
        bans = reveal["bans"]
        assert [e["kind"] for e in bans] == ["ban_braved", "ban_braved", "ban_mutual"]
        assert bans[0]["mutual"] is True and bans[0]["together"] is True and bans[0]["player_ids"] == [1, 3]
        assert bans[1]["text"].endswith("… et la roue les a mis en duo !")
        assert reveal["summary"]["braved"] == 2 and reveal["summary"]["bans"] == 5
        assert len(bans) == 3  # un ban réciproque : une seule ligne

    def test_preference_outside_the_wheel_is_ignored(self):
        reveal = compute_reveal([(1, 2)], {1: Choice(pref=9), 9: Choice(pref=1)}, NAMES)
        assert reveal["entries"] == []

    def test_segments_mark_players(self):
        entry = compute_reveal([(1, 2)], {1: Choice(pref=2)}, NAMES)["entries"][0]
        players = [s["player_id"] for s in entry["segments"] if s.get("player_id") is not None]
        assert players == [1, 2]
        assert entry["player_ids"] == [1, 2]


# ---------------------------------------------------------------------------
# Base : choix de l'organisateur
# ---------------------------------------------------------------------------


class TestChoices:
    def test_set_and_update(self, session: Session):
        _, players = setup_players(session, 4)
        choose(session, players[0], ban=players[1], pref=players[2])
        choose(session, players[0], ban=players[3], pref=None)
        rows = session.exec(select(DraftChoice)).all()
        assert len(rows) == 1
        assert (rows[0].ban_player_id, rows[0].pref_player_id) == (players[3].id, None)

    @pytest.mark.parametrize(
        ("ban", "pref", "message"),
        [
            (0, None, "se bannir lui-même"),
            (None, 0, "se choisir lui-même"),
            (1, 1, "aussi le ban"),
            (99, None, "introuvable ou inactif"),
            (None, 3, "introuvable ou inactif"),  # J4 inactif
        ],
    )
    def test_validation(self, session: Session, ban, pref, message):
        _, players = setup_players(session, 4, inactive={4})
        ids = [p.id for p in players]
        to_id = lambda i: None if i is None else (99 if i == 99 else ids[i])  # noqa: E731
        with pytest.raises(WheelError, match=message):
            wheel.set_choice(session, ids[0], ban_player_id=to_id(ban), pref_player_id=to_id(pref))

    def test_unknown_or_inactive_player(self, session: Session):
        _, players = setup_players(session, 4, inactive={4})
        with pytest.raises(WheelNotFound):
            wheel.set_choice(session, 999, ban_player_id=None, pref_player_id=None)
        with pytest.raises(WheelNotFound):
            wheel.set_choice(session, players[3].id, ban_player_id=None, pref_player_id=None)

    def test_frozen_while_spinning(self, session: Session):
        _, players = setup_players(session, 4)
        wheel.start_wheel(session, rng=random.Random(0))
        with pytest.raises(WheelConflict, match="figés"):
            choose(session, players[0], ban=players[1])

    def test_draft_view(self, session: Session):
        _, players = setup_players(session, 4, tiers={1: "IRON", 2: "GOLD", 3: "GOLD", 4: None})
        choose(session, players[1], ban=players[2], pref=players[3])
        view = wheel.draft_view(session)
        rows = {r["player_id"]: r for r in view["players"]}
        j1, j2, j3, j4 = (p.id for p in players)
        assert rows[j1]["rank_blocked_ids"] == [j2, j3]
        assert rows[j1]["partners"] == 1  # seulement J4 (sans rang)
        assert rows[j2]["partners"] == 2  # J3 (banni : plus rare, pas interdit) et J4
        assert rows[j2]["ban_player_id"] == j3 and rows[j2]["pref_player_id"] == j4
        assert rows[j3]["banned_with_ids"] == [j2]
        assert rows[j4]["preferred_by_ids"] == [j2]
        assert rows[j1]["rank_label"].startswith("Iron")
        # J1 ne peut aller qu'avec J4 ; J2 et J3 se sont bannis, mais le ban n'interdit rien : faisable
        assert view["feasibility"] == {"ok": True, "message": None, "blocked_player_ids": []}
        assert view["start_problem"] is None
        assert view["locked"] is False and view["wheel_status"] == "idle"
        assert view["rank_check"] is True and view["max_tier_gap"] == 1
        assert view["weights"]["ban_one_way"] == 0.25 and view["weights"]["ban_mutual"] == 0.1
        assert view["bans_braved"] == []  # pas encore de duos

    def test_draft_view_infeasible_only_by_rank(self, session: Session):
        _, players = setup_players(session, 4, tiers={1: "IRON", 2: "MASTER", 3: "MASTER", 4: "MASTER"})
        choose(session, players[1], ban=players[2])
        choose(session, players[2], ban=players[1])
        choose(session, players[3], ban=players[1])
        view = wheel.draft_view(session)
        assert view["feasibility"]["ok"] is False
        assert view["feasibility"]["blocked_player_ids"] == [players[0].id]
        assert view["start_problem"] == view["feasibility"]["message"]
        assert "J1 n'a aucun partenaire possible (écart de rang)" in view["start_problem"]

    def test_launch_status_carries_no_choice(self, session: Session):
        """Ce que la page de l'organisateur montre hors du volet secret : identique avec ou sans choix."""
        _, players = setup_players(session, 6, tiers={1: "IRON", 2: "GOLD"})
        before = wheel.launch_status(session)
        assert set(before) == {
            "rank_check", "max_tier_gap", "weights", "feasibility", "start_problem", "wheel_status", "locked",
            "challenge_status",
        }
        for index, player in enumerate(players):
            choose(session, player, ban=players[(index + 1) % 6], pref=players[(index + 2) % 6])
        assert wheel.launch_status(session) == before
        draft = wheel.draft_view(session)
        assert {key: draft[key] for key in before} == before

    def test_draft_view_start_problem(self, session: Session):
        setup_players(session, 4, unlinked={2})
        view = wheel.draft_view(session)
        assert view["feasibility"]["ok"] is True
        assert view["start_problem"] is None  # un compte non lié ne bloque pas la roue

    def test_choice_on_inactive_target_is_ignored(self, session: Session):
        _, players = setup_players(session, 4)
        choose(session, players[0], ban=players[1], pref=players[2])
        players[1].active = False
        session.add(players[1])
        session.commit()
        row = next(r for r in wheel.draft_view(session)["players"] if r["player_id"] == players[0].id)
        assert row["ban_player_id"] is None and row["pref_player_id"] == players[2].id

    def test_latest_solo_tier_is_used(self, session: Session):
        _, players = setup_players(session, 2)
        add_tier(session, players[0], "IRON", ago_min=60)
        add_tier(session, players[0], "GOLD", ago_min=5)
        add_tier(session, players[0], "CHALLENGER", queue=Queue.FLEX, ago_min=1)
        assert wheel.latest_solo_tiers(session, [players[0].id, players[1].id]) == {players[0].id: "GOLD", players[1].id: None}

    def test_rank_check_switch_and_gap_setting(self, session: Session, monkeypatch):
        _, players = setup_players(session, 2, tiers={1: "IRON", 2: "GOLD"})
        ids = [p.id for p in players]
        assert not wheel.build_rules(session, SimpleNamespace(), ids).allowed(*ids)  # défaut : contrôle actif
        assert wheel.build_rules(session, SimpleNamespace(duo_rank_check=False), ids).allowed(*ids)
        monkeypatch.setenv("DUO_MAX_TIER_GAP", "3")
        from app.config import reload_settings

        reload_settings()
        assert wheel.build_rules(session, SimpleNamespace(duo_rank_check=True), ids).allowed(*ids)

    def test_reset_and_forget_player(self, session: Session):
        _, players = setup_players(session, 4)
        choose(session, players[0], ban=players[1], pref=players[2])
        choose(session, players[1], ban=players[0])
        choose(session, players[2], pref=players[1])
        wheel.forget_player(session, players[1].id)
        session.commit()
        rows = {r.player_id: r for r in session.exec(select(DraftChoice)).all()}
        assert players[1].id not in rows
        assert (rows[players[0].id].ban_player_id, rows[players[0].id].pref_player_id) == (None, players[2].id)
        assert rows[players[2].id].pref_player_id is None
        wheel.start_wheel(session, rng=random.Random(0))
        wheel.reset_wheel(session)
        session.commit()
        assert session.exec(select(DraftChoice)).all() == []
        assert session.exec(select(WheelState)).all() == []
        assert wheel.public_view(session)["status"] == "idle"


class TestSettings:
    @pytest.mark.parametrize(("raw", "expected"), [("", 1), ("2", 2), ("0", 0), ("-3", 0), ("abc", 1)])
    def test_duo_max_tier_gap(self, monkeypatch, raw, expected):
        from app.config import reload_settings

        monkeypatch.setenv("DUO_MAX_TIER_GAP", raw)
        assert reload_settings().duo_max_tier_gap == expected


# ---------------------------------------------------------------------------
# Base : déroulé de la roue
# ---------------------------------------------------------------------------


class TestWheelFlow:
    def test_start_freezes_everything(self, session: Session):
        _, players = setup_players(session, 6)
        view = wheel.start_wheel(session, rng=random.Random(4))
        assert view["status"] == "spinning"
        assert sorted(view["order"]) == sorted(p.id for p in players)
        assert view["next"]["chooser"]["player_id"] == view["order"][0]
        assert view["next"]["index"] == 1
        assert view["remaining"] == 6 and view["total_pairs"] == 3
        events = bus.recent(types={"wheel_started"})
        assert len(events) == 1 and events[0]["data"]["order"] == view["order"]
        with pytest.raises(WheelConflict, match="déjà lancée"):
            wheel.start_wheel(session)

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"count": 3}, "nombre pair"),
            ({"count": 4, "status": ChallengeStatus.RUNNING}, "déjà démarré"),
            ({"count": 4, "tiers": {1: "IRON", 2: "MASTER", 3: "MASTER", 4: "MASTER"}}, "J1 n'a aucun partenaire possible"),
        ],
    )
    def test_start_refused(self, session: Session, kwargs, message):
        setup_players(session, **kwargs)
        with pytest.raises(ValueError, match=message):
            wheel.start_wheel(session)
        assert wheel.public_view(session)["status"] == "idle"

    def test_full_wheel_with_unlinked_accounts(self, session: Session):
        # En test, sans comptes liés : la roue tourne et forme les duos (le départ exigera les comptes)
        _, players = setup_players(session, 4, unlinked={1, 2, 3, 4})
        view = wheel.start_wheel(session, rng=random.Random(1))
        assert len(view["order"]) == 4
        wheel.spin_wheel(session, rng=random.Random(2))
        wheel.spin_wheel(session, rng=random.Random(3))
        result, _ = wheel.finish_wheel(session)
        assert sorted(result.order) == sorted(p.id for p in players)

    def test_spin_payload(self, session: Session):
        _, players = setup_players(session, 4)
        choose(session, players[0], pref=players[1])
        start = wheel.start_wheel(session, rng=random.Random(1))
        payload = wheel.spin_wheel(session, rng=random.Random(2))
        assert payload["index"] == 1
        assert payload["chooser"]["player_id"] == start["order"][0]
        assert set(payload["chooser"]) == {"player_id", "display_name", "icon_url"}
        assert payload["options"] == start["next"]["options"]
        for option in payload["options"]:
            assert set(option) == {"player_id", "display_name", "icon_url", "share"}
        assert sum(o["share"] for o in payload["options"]) == pytest.approx(1, abs=1e-3)
        assert payload["partner_id"] in {o["player_id"] for o in payload["options"]}
        assert payload["pairs"] == [
            {"slot": 1, "name": TEAM_PALETTE[0][0], "color": TEAM_PALETTE[0][1], "player_ids": [payload["chooser"]["player_id"], payload["partner_id"]]}
        ]
        assert payload["remaining"] == 2 and payload["total_pairs"] == 2
        assert payload["next"]["index"] == 2 and len(payload["next"]["options"]) == 1
        event = bus.recent(types={"wheel_spin"})[-1]["data"]
        assert event == payload
        assert "ban" not in json.dumps(payload) and "pref" not in json.dumps(payload)

    def test_chooser_is_next_unpaired_in_order(self, session: Session):
        setup_players(session, 8)
        view = wheel.start_wheel(session, rng=random.Random(9))
        order = view["order"]
        for _ in range(4):
            paired = {pid for pair in wheel.public_view(session)["pairs"] for pid in pair["player_ids"]}
            expected = next(pid for pid in order if pid not in paired)
            assert wheel.spin_wheel(session, rng=random.Random(0))["chooser"]["player_id"] == expected
        with pytest.raises(WheelConflict, match="il ne reste qu'à les valider"):
            wheel.spin_wheel(session)

    def test_expected_index_guards_double_clicks(self, session: Session):
        setup_players(session, 4)
        wheel.start_wheel(session, rng=random.Random(0))
        wheel.spin_wheel(session, expected_index=1, rng=random.Random(0))
        with pytest.raises(WheelConflict, match="déjà été joué"):
            wheel.spin_wheel(session, expected_index=1)
        assert wheel.spin_wheel(session, expected_index=2)["index"] == 2

    def test_spin_and_finish_need_a_running_wheel(self, session: Session):
        setup_players(session, 4)
        for action in (wheel.spin_wheel, wheel.finish_wheel, wheel.cancel_wheel):
            with pytest.raises(WheelConflict):
                action(session)

    def test_choices_and_ranks_are_frozen_at_start(self, session: Session):
        _, players = setup_players(session, 4)
        wheel.start_wheel(session, rng=random.Random(0))
        # Changements après le lancement : ignorés par la roue en cours
        session.add(DraftChoice(player_id=players[0].id, ban_player_id=players[1].id))
        session.commit()
        for player in players:
            add_tier(session, player, "IRON" if player is players[0] else "CHALLENGER")
        options = {o["player_id"] for o in wheel.public_view(session)["next"]["options"]}
        assert len(options) == 3

    def test_rules_respected_and_never_stuck(self, session: Session):
        tiers = {1: "IRON", 2: "BRONZE", 3: "SILVER", 4: "GOLD", 5: "GOLD", 6: "PLATINUM", 7: "EMERALD", 8: "DIAMOND"}
        _, players = setup_players(session, 8, tiers=tiers)
        p = {i + 1: player for i, player in enumerate(players)}
        choose(session, p[1], ban=p[3], pref=p[2])
        choose(session, p[4], ban=p[5], pref=p[3])
        choose(session, p[6], ban=p[7], pref=p[5])
        rules = wheel.build_rules(session, None, [pl.id for pl in players])
        for seed in range(25):
            view, spins = run_wheel(session, seed)
            assert len(spins) == 4
            for pair in view["pairs"]:
                assert rules.allowed(*pair["player_ids"])
            for spin in spins:
                assert len(spin["options"]) >= 1
            wheel.cancel_wheel(session)

    def test_finish_creates_teams_like_perform_draw(self, session: Session):
        challenge, players = setup_players(session, 4)
        choose(session, players[0], pref=players[1])
        choose(session, players[1], pref=players[0])
        view, _ = run_wheel(session, seed=3)
        result, reveal = wheel.finish_wheel(session)
        teams = session.exec(select(Team).order_by(Team.slot)).all()  # type: ignore[arg-type]
        assert [t.name for t in teams] == [TEAM_PALETTE[0][0], TEAM_PALETTE[1][0]]
        assert [t["player_ids"] for t in result.teams] == [pair["player_ids"] for pair in view["pairs"]]
        for team in result.teams:
            for pid in team["player_ids"]:
                assert session.get(Player, pid).team_id == team["id"]
        session.refresh(challenge)
        assert challenge.status == ChallengeStatus.DRAWN
        assert bus.recent(types={"draw_done"})[-1]["data"] == result.to_dict()
        done = bus.recent(types={"wheel_done"})[-1]["data"]
        assert done["teams"] == result.teams and done["reveal"] == reveal
        final = wheel.public_view(session)
        assert final["status"] == "done"
        assert final["teams"] == result.teams
        assert final["reveal"] == reveal
        assert final["next"] is None
        assert reveal["summary"]["wishes"] == 2

    def test_finish_before_the_end(self, session: Session):
        setup_players(session, 4)
        wheel.start_wheel(session, rng=random.Random(0))
        wheel.spin_wheel(session, rng=random.Random(0))
        with pytest.raises(WheelConflict, match="Encore 2 joueurs"):
            wheel.finish_wheel(session)

    def test_finish_refused_when_players_changed(self, session: Session):
        _, players = setup_players(session, 4)
        run_wheel(session)
        session.add(Player(display_name="Nouveau", puuid="puuid-new", linked_at=utcnow()))
        session.add(Player(display_name="Nouveau2", puuid="puuid-new2", linked_at=utcnow()))
        session.commit()
        with pytest.raises(WheelConflict, match="Les joueurs ont changé"):
            wheel.finish_wheel(session)
        assert session.exec(select(Team)).all() == []

    def test_cancel(self, session: Session):
        setup_players(session, 4)
        perform_draw(session, rng=random.Random(0))
        teams_before = [(t.id, t.name) for t in session.exec(select(Team)).all()]
        wheel.start_wheel(session, rng=random.Random(0))
        wheel.spin_wheel(session, rng=random.Random(0))
        view = wheel.cancel_wheel(session)
        assert view["status"] == "idle" and view["pairs"] == []
        assert bus.recent(types={"wheel_cancelled"})[-1]["data"] == {"pairs_dropped": 1}
        assert [(t.id, t.name) for t in session.exec(select(Team)).all()] == teams_before
        with pytest.raises(WheelConflict, match="Aucune roue en cours"):
            wheel.cancel_wheel(session)

    def test_restart_after_done(self, session: Session):
        setup_players(session, 4)
        run_wheel(session)
        wheel.finish_wheel(session)
        view = wheel.start_wheel(session, rng=random.Random(5))
        assert view["status"] == "spinning" and view["spins"] == [] and view["reveal"] is None

    def test_public_view_idle_lists_active_players_linked_or_not(self, session: Session):
        _, players = setup_players(session, 5, unlinked={2}, inactive={3})
        view = wheel.public_view(session)
        assert view["status"] == "idle"
        assert [p["player_id"] for p in view["players"]] == [players[0].id, players[1].id, players[3].id, players[4].id]
        assert view["remaining"] == 4 and view["total_pairs"] == 2

    def test_public_view_never_leaks_bans_nor_early_preferences(self, session: Session):
        _, players = setup_players(session, 4)
        choose(session, players[0], ban=players[1], pref=players[2])
        choose(session, players[3], ban=players[2], pref=players[0])
        for view in (wheel.public_view(session), wheel.start_wheel(session, rng=random.Random(0))):
            assert view["weights"] == wheel.PUBLIC_WEIGHTS  # la règle (facteurs), publique
            dumped = json.dumps(without_rules(view))
            assert "ban" not in dumped and "pref" not in dumped and view["reveal"] is None
        while wheel.public_view(session)["remaining"]:
            assert "ban" not in json.dumps(wheel.spin_wheel(session, rng=random.Random(1)))
        wheel.finish_wheel(session)
        final = wheel.public_view(session)
        # Duos validés : préférences et bans sont révélés, et seulement dans `reveal`
        assert "ban" not in json.dumps({k: v for k, v in without_rules(final).items() if k != "reveal"})
        assert final["reveal"]["summary"]["wishes"] == 2
        assert final["reveal"]["summary"]["bans"] == 2 and len(final["reveal"]["bans"]) == 2

    def test_public_shares_are_equal_even_with_bans_and_preferences(self, session: Session):
        _, players = setup_players(session, 6)
        a = players[0]
        choose(session, a, ban=players[1], pref=players[2])
        choose(session, players[1], ban=a)
        choose(session, players[2], pref=a)
        choose(session, players[3], ban=a, pref=players[4])
        view = wheel.start_wheel(session, rng=random.Random(3))
        spins = []
        while True:
            options = view["next"]["options"] if view.get("next") else []
            if options:
                shares = {o["share"] for o in options}
                assert len(shares) == 1 and shares.pop() == pytest.approx(1 / len(options), abs=1e-4)
            if not wheel.public_view(session)["remaining"]:
                break
            view = wheel.spin_wheel(session, rng=random.Random(len(spins)))
            spins.append(view)
            assert len({o["share"] for o in view["options"]}) == 1
            assert view["partner_id"] in {o["player_id"] for o in view["options"]}
        # Le premier tour : tous les autres joueurs, banni compris, avec la même part
        first = spins[0]
        assert len(first["options"]) == 5 and {o["share"] for o in first["options"]} == {0.2}
        # Rien de secret n'est enregistré là où la vue publique lit les tours
        stored = json.loads(session.exec(select(WheelState)).one().spins)
        assert all(all(isinstance(pid, int) for pid in spin["options"]) for spin in stored)

    def test_public_data_identical_with_or_without_choices(self, session: Session, monkeypatch):
        """Mêmes tirages (rejoués) : vues publiques et événements identiques, que les joueurs aient des
        bans et préférences ou non (seule la révélation finale diffère, et c'est voulu)."""
        _, players = setup_players(session, 8, tiers={1: "IRON", 2: "BRONZE", 3: "GOLD", 4: "PLATINUM"})
        recorded: list[dict] = []

        def run(seed: int, replay: list[int] | None) -> list:
            bus._history.clear()  # noqa: SLF001
            seen: list = []
            picks = iter(replay or [])
            real_pick = wheel.weighted_pick

            def pick(options, rng):
                if replay is None:
                    partner = real_pick(options, rng)
                    recorded.append({"partner": partner, "options": list(options)})
                    return partner
                partner = next(picks)
                assert partner in [pid for pid, _ in options]
                return partner

            monkeypatch.setattr(wheel, "weighted_pick", pick)
            seen.append(wheel.public_view(session))
            seen.append(wheel.start_wheel(session, rng=random.Random(seed)))
            seen.append(wheel.public_view(session))
            while wheel.public_view(session)["remaining"]:
                seen.append(wheel.spin_wheel(session, rng=random.Random(seed + 1)))
                seen.append(wheel.public_view(session))
            seen.append([e["data"] for e in bus.recent(types={"wheel_started", "wheel_spin"})])
            wheel.cancel_wheel(session)
            return normalized(seen)

        for index, player in enumerate(players):
            choose(session, player, ban=players[(index + 1) % 8], pref=players[(index + 3) % 8])
        with_choices = run(11, None)
        # Les vrais poids ont bien servi au tirage : bans et préférences y figuraient
        assert any(weight != 1.0 for spin in recorded for _, weight in spin["options"])
        for row in session.exec(select(DraftChoice)).all():
            session.delete(row)
        session.commit()
        without_choices = run(11, [spin["partner"] for spin in recorded])
        assert json.dumps(with_choices, sort_keys=True) == json.dumps(without_choices, sort_keys=True)


# ---------------------------------------------------------------------------
# Tirage instantané (`perform_draw`)
# ---------------------------------------------------------------------------


class TestInstantDraw:
    def test_classic_without_choices_is_unchanged(self, session: Session):
        _, players = setup_players(session, 8, tiers={1: "IRON", 2: "CHALLENGER"})
        expected = draw_pairs([p.id for p in players], random.Random(5))
        result = perform_draw(session, rng=random.Random(5))
        assert [tuple(t["player_ids"]) for t in result.teams] == expected

    def test_is_race(self):
        assert wheel._is_race(SimpleNamespace(format="race"))
        assert wheel._is_race(SimpleNamespace(format=SimpleNamespace(value="race")))
        assert not wheel._is_race(SimpleNamespace(format="classic"))
        assert not wheel._is_race(SimpleNamespace())
        assert not wheel._is_race(None)

    def test_choices_apply_to_the_instant_draw(self, session: Session):
        """Un ban baisse les chances au tirage instantané, sans l'interdire (graine fixe)."""
        _, players = setup_players(session, 4)
        choose(session, players[0], ban=players[1])
        banned = frozenset((players[0].id, players[1].id))
        draws = 240
        together = sum(
            banned in {frozenset(t["player_ids"]) for t in perform_draw(session, rng=random.Random(seed)).teams}
            for seed in range(draws)
        )
        # Sans ban : 1 chance sur 3 ; avec, ≈ 0,22 (à 4 joueurs le dernier tour est forcé)
        assert 0 < together < draws * 0.29

    def test_braved_bans_for_the_organizer_only(self, session: Session):
        # Écart de rang : J1 (Fer) ne peut aller qu'avec J2 (Bronze), qui l'a banni
        _, players = setup_players(session, 4, tiers={1: "IRON", 2: "BRONZE", 3: "DIAMOND", 4: "DIAMOND"})
        j1, j2, j3, j4 = players
        choose(session, j2, ban=j1, pref=j3)
        choose(session, j3, ban=j4)
        choose(session, j4, ban=j3)
        run_wheel(session, seed=2)
        assert wheel.draft_view(session)["bans_braved"] == []  # rien pendant la roue
        result, reveal = wheel.finish_wheel(session)
        braved = {frozenset(b["player_ids"]): b for b in wheel.draft_view(session)["bans_braved"]}
        assert set(braved) == {frozenset((j1.id, j2.id)), frozenset((j3.id, j4.id))}
        one_way = braved[frozenset((j1.id, j2.id))]
        assert one_way["text"] == "🎲 Ban bravé : J1 et J2 sont ensemble (J2 avait banni J1)"
        assert one_way["mutual"] is False
        mutual = braved[frozenset((j3.id, j4.id))]
        assert mutual["text"] == "🎲 Ban bravé : J3 et J4 sont ensemble (chacun avait banni l'autre)"
        assert mutual["mutual"] is True
        # Jamais côté public : vue, événements, révélation
        public = [wheel.public_view(session), reveal, *[e["data"] for e in bus.recent()]]
        dumped = json.dumps(public, ensure_ascii=False)
        # (les bans sont révélés à la fin, mais jamais l'avertissement de l'organisateur)
        assert "bravé" not in dumped and "🎲" not in dumped
        # Tirage instantané : même avertissement (les duos actuels en base)
        perform_draw(session, rng=random.Random(0))
        assert len(wheel.draft_view(session)["bans_braved"]) == 2

    def test_race_applies_rank_check(self, session: Session, monkeypatch):
        tiers = {1: "IRON", 2: "IRON", 3: "DIAMOND", 4: "MASTER"}
        _, players = setup_players(session, 4, tiers=tiers)
        monkeypatch.setattr(wheel, "_is_race", lambda challenge: True)
        for seed in range(15):
            result = perform_draw(session, rng=random.Random(seed))
            assert {frozenset(t["player_ids"]) for t in result.teams} == {
                frozenset((players[0].id, players[1].id)),
                frozenset((players[2].id, players[3].id)),
            }

    def test_race_infeasible_names_players(self, session: Session, monkeypatch):
        setup_players(session, 4, tiers={1: "IRON", 2: "GOLD", 3: "GOLD", 4: "GOLD"})
        monkeypatch.setattr(wheel, "_is_race", lambda challenge: True)
        with pytest.raises(ValueError, match="J1 n'a aucun partenaire possible"):
            perform_draw(session, rng=random.Random(0))
        assert session.exec(select(Team)).all() == []

    def test_refused_while_wheel_spins_and_clears_a_finished_wheel(self, session: Session):
        setup_players(session, 4)
        wheel.start_wheel(session, rng=random.Random(0))
        with pytest.raises(ValueError, match="La roue est en cours"):
            perform_draw(session)
        while wheel.public_view(session)["remaining"]:
            wheel.spin_wheel(session, rng=random.Random(0))
        wheel.finish_wheel(session)
        assert wheel.public_view(session)["status"] == "done"
        perform_draw(session, rng=random.Random(1))
        assert wheel.public_view(session)["status"] == "idle"


def without_rules(view: dict) -> dict:
    """Vue publique sans `weights` (les facteurs de la règle, publics : « ban_one_way »…)."""
    return {key: value for key, value in view.items() if key != "weights"}


def normalized(data):
    """Sans les horodatages (différents d'une roue à l'autre)."""
    if isinstance(data, dict):
        return {k: normalized(v) for k, v in data.items() if k not in ("at", "started_at", "finished_at")}
    if isinstance(data, list):
        return [normalized(v) for v in data]
    return data


def test_existing_database_gets_the_wheel_tables(tmp_path):
    """Base d'avant la roue : `init_db` crée `DraftChoice` et `WheelState` sans rien casser."""
    from sqlalchemy import inspect, text
    from sqlmodel import SQLModel, create_engine

    from app.db import session as db_session

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE draftchoice"))
        connection.execute(text("DROP TABLE wheelstate"))
    previous = db_session._engine  # noqa: SLF001
    db_session.set_engine(engine)
    try:
        db_session.init_db()
        tables = set(inspect(engine).get_table_names())
        assert {"draftchoice", "wheelstate"} <= tables
        with Session(engine) as session:
            assert wheel.public_view(session)["status"] == "idle"
    finally:
        db_session.set_engine(previous)
        engine.dispose()
