"""La roue des duos (« le jour des choix ») : bans, préférences et tirage pondéré sans blocage.

- Choix (`DraftChoice`) : pour chaque joueur actif, l'organisateur saisit 1 ban et 1 préférence.
  Ni l'un ni l'autre n'interdit un duo : ce sont des poids, appliqués en secret au tirage.
- Seule contrainte : si `Challenge.duo_rank_check` (défaut vrai), deux joueurs à plus de
  `Settings.duo_max_tier_gap` tiers Solo/Duo d'écart ne peuvent pas être ensemble (Master, Grand
  Maître et Challenger = un seul tier au-dessus de Diamant ; sans rang = compatible).
- Poids d'un duo : 1 ; préférence d'un seul côté × 1,3, réciproque × 1,6 ; ban d'un seul côté
  × 0,25, réciproque × 0,1 (les deux se multiplient : A bannit B qui préfère A → 1,3 × 0,25).
- Secret : la roue publique montre chaque partenaire possible avec une part ÉGALE (`share`) ; les
  vrais poids ne servent qu'au tirage côté serveur (`weighted_pick`) et ne sont jamais envoyés ni
  enregistrés là où une vue publique les lit. Aucune donnée publique (vue, événements) ne dépend
  des choix avant la révélation.
- Jamais de blocage : la roue ne propose que les partenaires qui laissent un couplage parfait
  des joueurs restants (recherche exacte, mémo sur bitmask), et l'existence d'une répartition
  complète est vérifiée avant le lancement (sinon : quels joueurs restent sans partenaire, à
  cause de l'écart de rang).
- Déroulé (`WheelState`, une seule ligne) : `start` fige joueurs, choix, tiers et ordre de
  passage ; `spin` fait tourner le prochain joueur non apparié (tirage côté serveur) ; `finish`
  crée les duos comme `perform_draw` ; `cancel` revient au départ. Événements `wheel_started`,
  `wheel_spin`, `wheel_done` (avec la révélation) et `wheel_cancelled`.
- Révélation (après `finish`, site et Discord) : préférences puis bans, jamais avant la validation.
  L'organisateur voit seul, dans `draft_view`, les duos formés malgré un ban (« ban bravé »).
"""

from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, or_
from sqlmodel import Session, col, select

from app.config import Settings, get_settings
from app.db.models import (
    Challenge,
    DraftChoice,
    Player,
    Queue,
    RankSnapshot,
    Team,
    WheelState,
    utcnow,
)
from app.db.session import as_utc
from app.events import bus
from app.riot import ddragon
from app.services import notifications
from app.services.draw import EVEN_COUNT_MESSAGE, DrawResult, apply_pairs, drawable_players, team_identity
from app.services.portal import share_link
from app.services.stats import format_rank, rank_color

log = logging.getLogger(__name__)

STATUS_IDLE = "idle"
STATUS_SPINNING = "spinning"
STATUS_DONE = "done"

WEIGHT_BASE = 1.0
WEIGHT_ONE_WAY = 1.3  # préférence d'un seul côté
WEIGHT_MUTUAL = 1.6  # préférence réciproque (« petit bonus »)
WEIGHT_BAN_ONE_WAY = 0.25  # l'un a banni l'autre : beaucoup moins de chances, jamais impossible
WEIGHT_BAN_MUTUAL = 0.1  # ils se sont bannis l'un l'autre
# Règles publiques (les facteurs, jamais qui a choisi qui)
PUBLIC_WEIGHTS: dict[str, float] = {
    "base": WEIGHT_BASE,
    "one_way": WEIGHT_ONE_WAY,
    "mutual": WEIGHT_MUTUAL,
    "ban_one_way": WEIGHT_BAN_ONE_WAY,
    "ban_mutual": WEIGHT_BAN_MUTUAL,
}

# Niveau de chaque tier pour l'écart de rang : Master, Grand Maître et Challenger comptent pour un
TIER_LEVELS: dict[str, int] = {
    "IRON": 0,
    "BRONZE": 1,
    "SILVER": 2,
    "GOLD": 3,
    "PLATINUM": 4,
    "EMERALD": 5,
    "DIAMOND": 6,
    "MASTER": 7,
    "GRANDMASTER": 7,
    "CHALLENGER": 7,
}
SHARE_DIGITS = 4

# Révélation : ordre d'affichage et émojis
REVEAL_KINDS: tuple[str, ...] = ("mutual", "granted", "triangle", "rateau")
REVEAL_EMOJIS = {"mutual": "💞", "granted": "💘", "triangle": "🙃", "rateau": "💔"}
# Bans révélés à la fin (jamais avant) : ceux que la roue n'a pas respectés d'abord
BAN_KINDS: tuple[str, ...] = ("ban_braved", "ban_mutual", "ban")
BAN_EMOJIS = {"ban_braved": "😈", "ban_mutual": "⚔️", "ban": "🚫"}
COLOR_REVEAL = 0xEC4899
REVEAL_DESCRIPTION_LIMIT = 4000  # marge sous la limite Discord de 4096

# Les actions de la roue lisent puis réécrivent l'état : une à la fois
_LOCK = threading.Lock()
_SYSTEM_RNG = random.SystemRandom()


class WheelError(ValueError):
    """Erreur affichable (message FR) ; `status_code` : code HTTP renvoyé par l'API."""

    status_code = 400


class WheelConflict(WheelError):
    """Action incompatible avec l'état actuel de la roue."""

    status_code = 409


class WheelNotFound(WheelError):
    status_code = 404


# --------------------------------------------------------------------------- #
# Règles (pures)
# --------------------------------------------------------------------------- #
def tier_level(tier: str | None) -> int | None:
    """Niveau du tier pour l'écart de rang ; None si sans rang (ou tier inconnu)."""
    if not tier:
        return None
    return TIER_LEVELS.get(str(tier).strip().upper())


def ranks_compatible(tier_a: str | None, tier_b: str | None, max_gap: int) -> bool:
    """Vrai si les deux tiers sont à au plus `max_gap` d'écart (un joueur sans rang : toujours)."""
    a, b = tier_level(tier_a), tier_level(tier_b)
    if a is None or b is None:
        return True
    return abs(a - b) <= max_gap


@dataclass(frozen=True)
class Choice:
    ban: int | None = None
    pref: int | None = None


@dataclass
class DraftRules:
    """Données figées d'un tirage : joueurs, choix, tiers et contrôle des rangs."""

    player_ids: list[int]
    choices: dict[int, Choice] = field(default_factory=dict)
    tiers: dict[int, str | None] = field(default_factory=dict)
    rank_check: bool = True
    max_tier_gap: int = 1

    def bans(self, a: int, b: int) -> bool:
        """Vrai si `a` a banni `b`."""
        choice = self.choices.get(a)
        return choice is not None and choice.ban == b

    def banned(self, a: int, b: int) -> bool:
        """Un ban entre `a` et `b`, dans un sens ou dans l'autre (un poids, pas une interdiction)."""
        return self.bans(a, b) or self.bans(b, a)

    def rank_blocked(self, a: int, b: int) -> bool:
        return self.rank_check and not ranks_compatible(self.tiers.get(a), self.tiers.get(b), self.max_tier_gap)

    def allowed(self, a: int, b: int) -> bool:
        """Seul l'écart de rang interdit un duo ; un ban baisse seulement ses chances (`weight`)."""
        return a != b and not self.rank_blocked(a, b)

    def prefers(self, a: int, b: int) -> bool:
        choice = self.choices.get(a)
        return choice is not None and choice.pref == b

    def weight(self, a: int, b: int) -> float:
        """Vrai poids du duo (secret) : préférence × 1,3 / × 1,6, ban × 0,25 / × 0,1, multipliés."""
        a_wants, b_wants = self.prefers(a, b), self.prefers(b, a)
        factor = 1.0
        if a_wants and b_wants:
            factor = WEIGHT_MUTUAL
        elif a_wants or b_wants:
            factor = WEIGHT_ONE_WAY
        a_bans, b_bans = self.bans(a, b), self.bans(b, a)
        if a_bans and b_bans:
            factor *= WEIGHT_BAN_MUTUAL
        elif a_bans or b_bans:
            factor *= WEIGHT_BAN_ONE_WAY
        return WEIGHT_BASE * factor

    def graph(self) -> PairingGraph:
        return PairingGraph(self.player_ids, self.allowed)


class PairingGraph:
    """Duos possibles entre joueurs ; couplage parfait exact par recherche mémoïsée sur bitmask."""

    def __init__(self, player_ids: Sequence[int], allowed: Callable[[int, int], bool]) -> None:
        self.ids = list(player_ids)
        self._bit = {pid: 1 << index for index, pid in enumerate(self.ids)}
        self._adj = [0] * len(self.ids)
        for i, a in enumerate(self.ids):
            for j in range(i + 1, len(self.ids)):
                if allowed(a, self.ids[j]):
                    self._adj[i] |= 1 << j
                    self._adj[j] |= 1 << i
        self._perfect: dict[int, bool] = {0: True}
        self._best: dict[int, int] = {0: 0}

    def mask(self, player_ids: Iterable[int]) -> int:
        value = 0
        for pid in player_ids:
            value |= self._bit[pid]
        return value

    def has_perfect_matching(self, player_ids: Iterable[int]) -> bool:
        """Vrai si `player_ids` peuvent tous être répartis en duos autorisés."""
        return self._perfect_mask(self.mask(player_ids))

    def _perfect_mask(self, mask: int) -> bool:
        known = self._perfect.get(mask)
        if known is not None:
            return known
        result = False
        if mask.bit_count() % 2 == 0:
            low = mask & -mask  # le plus petit joueur restant doit avoir un partenaire
            rest = mask ^ low
            candidates = self._adj[low.bit_length() - 1] & rest
            while candidates:
                bit = candidates & -candidates
                if self._perfect_mask(rest ^ bit):
                    result = True
                    break
                candidates ^= bit
        self._perfect[mask] = result
        return result

    def _best_mask(self, mask: int) -> int:
        """Nombre maximal de duos autorisés parmi `mask`."""
        known = self._best.get(mask)
        if known is not None:
            return known
        low = mask & -mask
        rest = mask ^ low
        ceiling = mask.bit_count() // 2
        best = self._best_mask(rest)  # le plus petit joueur reste seul
        candidates = self._adj[low.bit_length() - 1] & rest
        while candidates and best < ceiling:
            bit = candidates & -candidates
            best = max(best, 1 + self._best_mask(rest ^ bit))
            candidates ^= bit
        self._best[mask] = best
        return best

    def unmatched(self, player_ids: Iterable[int]) -> list[int]:
        """Joueurs laissés seuls par un couplage maximum (déterministe, ordre des ids)."""
        mask = self.mask(player_ids)
        alone: list[int] = []
        while mask:
            target = self._best_mask(mask)
            low = mask & -mask
            rest = mask ^ low
            candidates = self._adj[low.bit_length() - 1] & rest
            chosen = 0
            while candidates:
                bit = candidates & -candidates
                if 1 + self._best_mask(rest ^ bit) == target:
                    chosen = bit
                    break
                candidates ^= bit
            if chosen:
                mask = rest ^ chosen
            else:
                alone.append(self.ids[low.bit_length() - 1])
                mask = rest
        return alone


def french_join(names: Sequence[str]) -> str:
    """« A », « A et B », « A, B et C »."""
    names = [str(n) for n in names]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " et " + names[-1]


def feasibility_problem(
    rules: DraftRules, names: Mapping[int, str], graph: PairingGraph | None = None
) -> tuple[str | None, list[int]]:
    """(message FR, joueurs bloqués) si aucune répartition complète n'existe, sinon (None, [])."""
    ids = rules.player_ids
    if len(ids) < 2 or len(ids) % 2 != 0:
        return EVEN_COUNT_MESSAGE, []
    graph = graph if graph is not None else rules.graph()
    if graph.has_perfect_matching(ids):
        return None, []
    label = lambda pids: french_join([names.get(pid, f"Joueur {pid}") for pid in pids])  # noqa: E731
    lonely = [pid for pid in ids if not any(rules.allowed(pid, other) for other in ids)]
    # Les bans ne bloquent jamais : seul l'écart de rang peut rendre le tirage impossible
    hint = " Assouplis le contrôle des rangs (Admin → Course) puis réessaie."
    if lonely:
        verb = "n'a" if len(lonely) == 1 else "n'ont"
        return (
            f"Impossible de former tous les duos : {label(lonely)} {verb} aucun partenaire possible"
            f" (écart de rang).{hint}",
            lonely,
        )
    blocked = graph.unmatched(ids)
    return (
        f"Impossible de former tous les duos : avec l'écart de rang, {label(blocked)}"
        f" resteraient sans partenaire possible.{hint}",
        blocked,
    )


def spin_options(rules: DraftRules, graph: PairingGraph, chooser: int, remaining: Sequence[int]) -> list[tuple[int, float]]:
    """Partenaires de `chooser` (avec leur VRAI poids, secret) qui laissent une répartition complète du reste.

    La liste (et son ordre) ne dépend que des joueurs restants et de l'écart de rang, jamais des
    bans ni des préférences : seuls les poids en dépendent, et ils ne quittent pas le serveur.
    """
    rest = [pid for pid in remaining if pid != chooser]
    options: list[tuple[int, float]] = []
    for partner in rest:
        if not rules.allowed(chooser, partner):
            continue
        if graph.has_perfect_matching(pid for pid in rest if pid != partner):
            options.append((partner, rules.weight(chooser, partner)))
    return options


def equal_shares(partner_ids: Iterable[int]) -> list[tuple[int, float]]:
    """Parts AFFICHÉES de la roue : égales (somme 1, arrondies). Les vrais poids restent secrets."""
    ids = list(partner_ids)
    if not ids:
        return []
    share = round(1 / len(ids), SHARE_DIGITS)
    return [(pid, share) for pid in ids]


def weighted_pick(options: Sequence[tuple[int, float]], rng: random.Random) -> int:
    """Tirage proportionnel aux vrais poids (côté serveur uniquement)."""
    if not options:
        raise WheelError("Aucun partenaire possible.")
    total = sum(weight for _, weight in options)
    target = rng.random() * total
    acc = 0.0
    for pid, weight in options:
        acc += weight
        if target < acc:
            return pid
    return options[-1][0]


def draw_constrained_pairs(
    rules: DraftRules, names: Mapping[int, str] | None = None, *, rng: random.Random | None = None
) -> list[tuple[int, int]]:
    """Tirage complet sans animation : ordre aléatoire, chacun « tourne » à son tour.

    Paire i = (joueur qui tourne, partenaire tiré). WheelError si aucune répartition n'existe.
    """
    rng = rng if rng is not None else _SYSTEM_RNG
    graph = rules.graph()
    message, _ = feasibility_problem(rules, names or {}, graph)
    if message:
        raise WheelError(message)
    remaining = list(rules.player_ids)
    rng.shuffle(remaining)
    pairs: list[tuple[int, int]] = []
    while remaining:
        chooser = remaining[0]
        partner = weighted_pick(spin_options(rules, graph, chooser, remaining), rng)
        pairs.append((chooser, partner))
        remaining = [pid for pid in remaining if pid not in (chooser, partner)]
    return pairs


# --------------------------------------------------------------------------- #
# Révélation (pure)
# --------------------------------------------------------------------------- #
def _seg(pid: int, names: Mapping[int, str]) -> dict[str, Any]:
    return {"player_id": pid, "text": names.get(pid, f"Joueur {pid}")}


def _txt(text: str) -> dict[str, Any]:
    return {"text": text}


def compute_reveal(
    pairs: Sequence[tuple[int, int]], choices: Mapping[int, Choice], names: Mapping[int, str]
) -> dict[str, Any]:
    """Qui voulait qui, et qui ne voulait pas qui, une fois les duos validés (jamais avant).

    `entries` : une ligne par préférence (une seule pour une préférence réciproque) :
    💞 réciproque et réunis · 💘 exaucée · 🙃 triangle (A voulait B, qui voulait C) · 💔 râteau.
    `bans` : une ligne par ban (une seule pour un ban réciproque) : 😈 ban que la roue n'a pas
    respecté (ils sont ensemble) · ⚔️ ban réciproque respecté · 🚫 ban respecté.
    Chaque ligne : `segments` (texte et joueurs, pour la mise en forme) et `text` (texte brut).
    """
    partner: dict[int, int] = {}
    order: list[int] = []
    for a, b in pairs:
        partner[a], partner[b] = b, a
        order.extend((a, b))
    pref = {pid: c.pref for pid, c in choices.items() if c.pref in partner and c.pref != pid}

    entries: list[dict[str, Any]] = []
    seen_mutual: set[frozenset[int]] = set()
    for a in order:
        b = pref.get(a)
        if b is None:
            continue
        mutual = pref.get(b) == a
        together = partner[a] == b
        via: int | None = None
        if mutual:
            key = frozenset((a, b))
            if key in seen_mutual:
                continue
            seen_mutual.add(key)
            if together:
                kind = "mutual"
                segments = [_seg(a, names), _txt(" et "), _seg(b, names), _txt(" se sont choisis… et la roue les a réunis !")]
            else:
                kind = "rateau"
                segments = [
                    _seg(a, names), _txt(" et "), _seg(b, names),
                    _txt(" se voulaient… mais la roue en a décidé autrement : "),
                    _seg(a, names), _txt(" repart avec "), _seg(partner[a], names), _txt(", "),
                    _seg(b, names), _txt(" avec "), _seg(partner[b], names), _txt("."),
                ]  # fmt: skip
        elif together:
            kind = "granted"
            segments = [_seg(a, names), _txt(" voulait "), _seg(b, names), _txt(" : vœu exaucé !")]
        elif pref.get(b) is not None:
            kind = "triangle"
            via = pref[b]
            got_it = " (et l'a eu)" if partner[b] == via else ""
            segments = [
                _seg(a, names), _txt(" voulait "), _seg(b, names), _txt(", qui voulait "), _seg(via, names),
                _txt(f"{got_it}… "), _seg(a, names), _txt(" repart avec "), _seg(partner[a], names), _txt("."),
            ]  # fmt: skip
        else:
            kind = "rateau"
            segments = [
                _seg(a, names), _txt(" voulait "), _seg(b, names), _txt("… râteau ! "),
                _seg(a, names), _txt(" repart avec "), _seg(partner[a], names), _txt("."),
            ]  # fmt: skip
        involved = [a, b] + ([via] if via is not None else [])
        entries.append(
            {
                "kind": kind,
                "emoji": REVEAL_EMOJIS[kind],
                "from_id": a,
                "to_id": b,
                "partner_id": partner[a],
                "via_id": via,
                "mutual": mutual,
                "together": together,
                "player_ids": involved,
                "segments": segments,
                "text": f"{REVEAL_EMOJIS[kind]} " + "".join(s["text"] for s in segments),
            }
        )
    entries.sort(key=lambda e: REVEAL_KINDS.index(e["kind"]))  # tri stable : ordre des duos gardé
    counts = {kind: sum(1 for e in entries if e["kind"] == kind) for kind in REVEAL_KINDS}
    granted_players = sum(2 if e["kind"] == "mutual" else 1 for e in entries if e["together"])
    bans = compute_ban_reveal(partner, order, choices, names)
    ban_counts = {kind: sum(1 for e in bans if e["kind"] == kind) for kind in BAN_KINDS}
    return {
        "entries": entries,
        "bans": bans,
        "summary": {
            **counts,
            "wishes": len(pref),
            "fulfilled": granted_players,
            **ban_counts,
            "bans": sum(1 for pid in order if pid in choices and choices[pid].ban in partner and choices[pid].ban != pid),
            "braved": ban_counts["ban_braved"],
        },
    }


def compute_ban_reveal(
    partner: Mapping[int, int], order: Sequence[int], choices: Mapping[int, Choice], names: Mapping[int, str]
) -> list[dict[str, Any]]:
    """Les bans, révélés avec les préférences (duos validés) : une ligne par ban, une seule s'il
    est réciproque ; d'abord ceux que la roue n'a pas respectés."""
    ban = {pid: c.ban for pid, c in choices.items() if c.ban in partner and c.ban != pid}
    lines: list[dict[str, Any]] = []
    seen_mutual: set[frozenset[int]] = set()
    for a in order:
        b = ban.get(a)
        if b is None:
            continue
        mutual = ban.get(b) == a
        if mutual:
            key = frozenset((a, b))
            if key in seen_mutual:
                continue
            seen_mutual.add(key)
        together = partner.get(a) == b
        if together and mutual:
            kind = "ban_braved"
            segments = [_seg(a, names), _txt(" et "), _seg(b, names), _txt(" s'étaient bannis l'un l'autre… et la roue les a mis en duo !")]
        elif together:
            kind = "ban_braved"
            segments = [_seg(a, names), _txt(" avait banni "), _seg(b, names), _txt("… et la roue les a mis en duo !")]
        elif mutual:
            kind = "ban_mutual"
            segments = [_seg(a, names), _txt(" et "), _seg(b, names), _txt(" se sont bannis l'un l'autre : chacun de son côté.")]
        else:
            kind = "ban"
            segments = [_seg(a, names), _txt(" avait banni "), _seg(b, names), _txt(" : ban respecté.")]
        lines.append(
            {
                "kind": kind,
                "emoji": BAN_EMOJIS[kind],
                "from_id": a,
                "to_id": b,
                "mutual": mutual,
                "together": together,
                "player_ids": [a, b],
                "segments": segments,
                "text": f"{BAN_EMOJIS[kind]} " + "".join(seg["text"] for seg in segments),
            }
        )
    lines.sort(key=lambda e: BAN_KINDS.index(e["kind"]))  # tri stable : ordre des duos gardé
    return lines


# --------------------------------------------------------------------------- #
# Messages Discord de la révélation
# --------------------------------------------------------------------------- #
_MD_SPECIALS = "\\*_~`|"


def _md_escape(text: str) -> str:
    """Échappe le markdown Discord dans un pseudo."""
    return "".join(f"\\{ch}" if ch in _MD_SPECIALS else ch for ch in str(text))


def reveal_line_markdown(entry: Mapping[str, Any]) -> str:
    """Ligne Discord d'une révélation : pseudos en gras."""
    body = "".join(
        f"**{_md_escape(seg.get('text', ''))}**" if seg.get("player_id") is not None else str(seg.get("text", ""))
        for seg in entry.get("segments") or []
    )
    return f"{entry.get('emoji', '')} {body}".strip()


def _more_line(count: int) -> str:
    return f"… et {count} autre{'s' if count > 1 else ''} révélation{'s' if count > 1 else ''} sur le site"


def _fit_lines(lines: Sequence[str], limit: int) -> str:
    """Lignes jointes sans dépasser `limit` : si tout ne tient pas, « … et N autres » à la fin.

    Une ligne n'est gardée que s'il reste ensuite la place de cette mention (sauf la dernière).
    """
    kept: list[str] = []
    size = 0
    for index, line in enumerate(lines):
        extra = len(line) + (1 if kept else 0)
        after = len(lines) - index - 1
        reserve = len(_more_line(after)) + 1 if after else 0
        if size + extra + reserve <= limit:
            kept.append(line)
            size += extra
            continue
        more = _more_line(len(lines) - index)
        if size + len(more) + (1 if kept else 0) <= limit:
            kept.append(more)
        break
    return "\n".join(kept)


def build_reveal_message(
    reveal: Mapping[str, Any], *, settings: Settings | None = None
) -> tuple[str, list[dict[str, Any]]] | None:
    """(texte, cartes) de la révélation des préférences et des bans ; None si personne n'avait rien
    choisi."""
    entries = list(reveal.get("entries") or [])
    bans = list(reveal.get("bans") or [])
    if not entries and not bans:
        return None
    settings = settings if settings is not None else get_settings()
    summary = reveal.get("summary") or {}
    wishes = int(summary.get("wishes") or 0)
    fulfilled = int(summary.get("fulfilled") or 0)
    counts = " · ".join(
        f"{REVEAL_EMOJIS[kind]} {summary.get(kind, 0)}" for kind in REVEAL_KINDS if summary.get(kind)
    )
    head = f"**{fulfilled}/{wishes}** vœu{'x' if wishes > 1 else ''} exaucé{'s' if fulfilled > 1 else ''}" + (
        f" · {counts}" if counts else ""
    )
    lines = [head, ""] + [reveal_line_markdown(e) for e in entries] if entries else []
    if bans:
        braved = sum(1 for e in bans if e["kind"] == "ban_braved")
        ban_head = f"**🚫 Les bans** · {len(bans)} révélé{'s' if len(bans) > 1 else ''}" + (
            f" · 😈 {braved} non respecté{'s' if braved > 1 else ''} par la roue" if braved else ""
        )
        lines += ([""] if lines else []) + [ban_head, ""] + [reveal_line_markdown(e) for e in bans]
    description = _fit_lines(lines, REVEAL_DESCRIPTION_LIMIT)
    content = "💌 **La roue a parlé : place aux aveux !** Qui voulait faire équipe avec qui" + (
        "… et qui ne voulait surtout pas ?" if bans else " ?"
    )
    embed = {
        "title": "💌 Qui voulait qui ?" + (" 🚫 Qui a banni qui ?" if bans else ""),
        "url": share_link("/roue", settings),
        "description": description,
        "color": COLOR_REVEAL,
        "footer": {"text": notifications.FOOTER_TEXT},
    }
    return content, [embed]


async def announce_wheel_done(
    result: DrawResult,
    reveal: Mapping[str, Any],
    players_by_id: Mapping[int, Any],
    *,
    settings: Settings | None = None,
) -> None:
    """Discord : l'annonce habituelle des duos puis la révélation (sans 2e mention). Jamais d'exception."""
    try:
        teams = result.teams
        await notifications.send_discord(
            notifications.headline(notifications.format_draw_done(teams, players_by_id)),
            embeds=[notifications.draw_embed(teams, players_by_id)],
            settings=settings,
        )
        message = build_reveal_message(reveal, settings=settings)
        if message is not None:
            content, embeds = message
            # Message de suite, quelques secondes après : le rôle vient déjà d'être notifié
            await notifications.send_discord(content, embeds=embeds, mention=False, settings=settings)
    except Exception:  # noqa: BLE001 — Discord ne doit jamais bloquer la roue
        log.warning("Annonce Discord de la roue impossible", exc_info=True)


# --------------------------------------------------------------------------- #
# Base : choix, rangs, état
# --------------------------------------------------------------------------- #
def _is_race(challenge: Challenge | None) -> bool:
    fmt = getattr(challenge, "format", None)
    return str(getattr(fmt, "value", fmt) or "").lower() == "race"


def rank_check_enabled(challenge: Challenge | None) -> bool:
    """Contrôle des rangs pour le duo (`Challenge.duo_rank_check`, vrai par défaut)."""
    return bool(getattr(challenge, "duo_rank_check", True)) if challenge is not None else True


def current_choices(session: Session) -> dict[int, Choice]:
    rows = session.exec(select(DraftChoice)).all()
    return {int(r.player_id): Choice(r.ban_player_id, r.pref_player_id) for r in rows}


def sanitize_choices(choices: Mapping[int, Choice], player_ids: Iterable[int]) -> dict[int, Choice]:
    """Ne garde que les choix entre joueurs de `player_ids` (cible inactive ou supprimée : ignorée)."""
    ids = set(player_ids)
    clean: dict[int, Choice] = {}
    for pid, choice in choices.items():
        if pid not in ids:
            continue
        ban = choice.ban if choice.ban in ids and choice.ban != pid else None
        pref = choice.pref if choice.pref in ids and choice.pref not in (pid, ban) else None
        if ban is not None or pref is not None:
            clean[pid] = Choice(ban, pref)
    return clean


def latest_solo_snapshots(session: Session, player_ids: Iterable[int]) -> dict[int, RankSnapshot]:
    """Dernier relevé Solo/Duo de chaque joueur (absent : jamais relevé)."""
    ids = list(player_ids)
    if not ids:
        return {}
    rows = session.exec(
        select(RankSnapshot)
        .where(RankSnapshot.queue == Queue.SOLO, col(RankSnapshot.player_id).in_(ids))
        .order_by(col(RankSnapshot.captured_at), col(RankSnapshot.id))
    ).all()
    latest: dict[int, RankSnapshot] = {}
    for row in rows:
        latest[int(row.player_id)] = row
    return latest


def latest_solo_tiers(session: Session, player_ids: Iterable[int]) -> dict[int, str | None]:
    ids = list(player_ids)
    snapshots = latest_solo_snapshots(session, ids)
    return {pid: (snapshots[pid].tier if pid in snapshots else None) for pid in ids}


def build_rules(
    session: Session, challenge: Challenge | None, player_ids: Sequence[int], *, settings: Settings | None = None
) -> DraftRules:
    """Règles actuelles (choix saisis, rangs du moment) pour `player_ids`."""
    settings = settings if settings is not None else get_settings()
    return DraftRules(
        player_ids=list(player_ids),
        choices=sanitize_choices(current_choices(session), player_ids),
        tiers=latest_solo_tiers(session, player_ids),
        rank_check=rank_check_enabled(challenge),
        max_tier_gap=max(0, int(getattr(settings, "duo_max_tier_gap", 1))),
    )


def rules_apply(session: Session, challenge: Challenge | None) -> bool:
    """Le tirage instantané suit les règles de la roue : format `race`, ou bans/préférences saisis."""
    if _is_race(challenge):
        return True
    row = session.exec(
        select(DraftChoice).where(
            or_(col(DraftChoice.ban_player_id).is_not(None), col(DraftChoice.pref_player_id).is_not(None))
        )
    ).first()
    return row is not None


def instant_pairs(
    session: Session, challenge: Challenge | None, player_ids: Sequence[int], *, rng: random.Random | None = None
) -> list[tuple[int, int]]:
    """Paires du tirage instantané (`POST /api/admin/draw`) selon les règles de la roue."""
    rules = build_rules(session, challenge, player_ids)
    return draw_constrained_pairs(rules, _names(session, player_ids), rng=rng)


def _current_state(session: Session) -> WheelState | None:
    return session.exec(select(WheelState).order_by(col(WheelState.id))).first()


def _get_or_create_state(session: Session) -> WheelState:
    state = _current_state(session)
    if state is None:
        state = WheelState()
        session.add(state)
        session.flush()
    return state


def _clear_state(state: WheelState) -> None:
    state.status = STATUS_IDLE
    state.player_order = "[]"
    state.choices = "{}"
    state.tiers = "{}"
    state.spins = "[]"
    state.teams = None
    state.reveal = None
    state.started_at = None
    state.finished_at = None
    state.updated_at = utcnow()


def ensure_no_wheel_running(session: Session) -> None:
    """Refuse un tirage instantané pendant que la roue tourne."""
    state = _current_state(session)
    if state is not None and state.status == STATUS_SPINNING:
        raise WheelConflict("La roue est en cours (page Roue) : valide-la ou annule-la d'abord.")


def forget_finished_wheel(session: Session) -> None:
    """Nouveaux duos tirés autrement : l'ancienne roue terminée (et sa révélation) est effacée."""
    state = _current_state(session)
    if state is not None and state.status == STATUS_DONE:
        _clear_state(state)
        session.add(state)


def reset_wheel(session: Session) -> None:
    """Réinitialisation du challenge : efface les choix et l'état de la roue (flush, sans commit)."""
    session.execute(delete(DraftChoice))
    session.execute(delete(WheelState))
    session.flush()


def forget_player(session: Session, player_id: int) -> None:
    """Joueur supprimé : ses choix et ceux qui le visent disparaissent (flush, sans commit)."""
    for row in session.exec(select(DraftChoice)).all():
        if row.player_id == player_id:
            session.delete(row)
            continue
        if player_id in (row.ban_player_id, row.pref_player_id):
            row.ban_player_id = None if row.ban_player_id == player_id else row.ban_player_id
            row.pref_player_id = None if row.pref_player_id == player_id else row.pref_player_id
            row.updated_at = utcnow()
            session.add(row)
    session.flush()


def _names(session: Session, player_ids: Iterable[int]) -> dict[int, str]:
    ids = list(player_ids)
    if not ids:
        return {}
    rows = session.exec(select(Player).where(col(Player.id).in_(ids))).all()
    return {int(p.id): p.display_name for p in rows if p.id is not None}


def _iso(value: datetime | None) -> str | None:
    aware = as_utc(value)
    return aware.isoformat() if aware is not None else None


def _load(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


@dataclass
class _Frozen:
    """Roue lancée, relue depuis `WheelState`."""

    order: list[int]
    rules: DraftRules
    spins: list[dict[str, Any]]

    @property
    def pairs(self) -> list[tuple[int, int]]:
        return [(int(s["chooser_id"]), int(s["partner_id"])) for s in self.spins]

    @property
    def remaining(self) -> list[int]:
        paired = {pid for pair in self.pairs for pid in pair}
        return [pid for pid in self.order if pid not in paired]


def _frozen(state: WheelState) -> _Frozen:
    order = [int(pid) for pid in _load(state.player_order, [])]
    raw_choices = _load(state.choices, {})
    choices = {
        int(pid): Choice(value.get("ban"), value.get("pref"))
        for pid, value in raw_choices.items()
        if isinstance(value, dict)
    }
    tiers = {int(pid): tier for pid, tier in _load(state.tiers, {}).items()}
    rules = DraftRules(
        player_ids=order,
        choices=sanitize_choices(choices, order),
        tiers={pid: tiers.get(pid) for pid in order},
        rank_check=bool(state.rank_check),
        max_tier_gap=int(state.max_tier_gap),
    )
    return _Frozen(order=order, rules=rules, spins=list(_load(state.spins, [])))


# --------------------------------------------------------------------------- #
# Vues JSON
# --------------------------------------------------------------------------- #
def _player_cards(session: Session, player_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Carte publique de chaque joueur : pseudo, icône, rang Solo/Duo (jamais ses choix)."""
    ids = list(player_ids)
    players = {int(p.id): p for p in session.exec(select(Player).where(col(Player.id).in_(ids))).all() if p.id}
    snapshots = latest_solo_snapshots(session, ids)
    cards: dict[int, dict[str, Any]] = {}
    for pid in ids:
        player = players.get(pid)
        snapshot = snapshots.get(pid)
        tier = snapshot.tier if snapshot is not None else None
        rank = snapshot.rank if snapshot is not None else None
        lp = snapshot.lp if snapshot is not None else 0
        cards[pid] = {
            "player_id": pid,
            "display_name": player.display_name if player is not None else f"Joueur {pid}",
            "icon_url": ddragon.profile_icon_url(ddragon.CURRENT_VERSION, player.profile_icon_id) if player else None,
            "tier": tier,
            "rank_label": format_rank(tier, rank, lp),
            "rank_color": rank_color(tier),
        }
    return cards


def _mini(card: Mapping[str, Any]) -> dict[str, Any]:
    return {"player_id": card["player_id"], "display_name": card["display_name"], "icon_url": card["icon_url"]}


def _pairs_public(pairs: Sequence[tuple[int, int]]) -> list[dict[str, Any]]:
    out = []
    for slot, (a, b) in enumerate(pairs, start=1):
        name, color = team_identity(slot)
        out.append({"slot": slot, "name": name, "color": color, "player_ids": [a, b]})
    return out


def _option_ids(raw_options: Iterable[Any]) -> list[int]:
    """Partenaires d'un tour enregistré : `[id, …]` (ou `[[id, part], …]`, format d'avant : part ignorée)."""
    return [int(item[0] if isinstance(item, (list, tuple)) else item) for item in raw_options or []]


def _options_public(partner_ids: Sequence[int], cards: Mapping[int, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """La roue telle qu'affichée : chaque partenaire avec la même part (rien ne trahit les poids)."""
    return [{**_mini(cards[pid]), "share": share} for pid, share in equal_shares(partner_ids)]


def _spin_public(spin: Mapping[str, Any], cards: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "index": int(spin["index"]),
        "chooser": _mini(cards[int(spin["chooser_id"])]),
        "options": _options_public(_option_ids(spin["options"]), cards),
        "partner_id": int(spin["partner_id"]),
        "at": spin.get("at"),
    }


def _next_preview(frozen: _Frozen, cards: Mapping[int, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Le prochain tour : qui tourne et la roue qu'il va lancer (parts égales)."""
    remaining = frozen.remaining
    if not remaining:
        return None
    chooser = remaining[0]
    partners = [pid for pid, _ in spin_options(frozen.rules, frozen.rules.graph(), chooser, remaining)]
    return {"index": len(frozen.spins) + 1, "chooser": _mini(cards[chooser]), "options": _options_public(partners, cards)}


def _challenge_status(challenge: Challenge | None) -> str | None:
    if challenge is None:
        return None
    return str(getattr(challenge.status, "value", challenge.status))


def public_view(session: Session) -> dict[str, Any]:
    """`GET /api/wheel` : la roue telle que la voient les spectateurs.

    Jamais de bans ni de vrais poids (parts égales) ; les préférences seulement dans `reveal`, une
    fois les duos validés. `weights` : les facteurs de la règle, publics, pas les choix.
    """
    challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
    state = _current_state(session)
    status = state.status if state is not None else STATUS_IDLE
    base: dict[str, Any] = {
        "status": status,
        "challenge_status": _challenge_status(challenge),
        "weights": dict(PUBLIC_WEIGHTS),
        "rank_check": rank_check_enabled(challenge),
        "max_tier_gap": max(0, int(get_settings().duo_max_tier_gap)),
    }
    if state is None or status == STATUS_IDLE:
        candidates = session.exec(
            select(Player).where(col(Player.active).is_(True)).order_by(col(Player.id))
        ).all()
        ids = [int(p.id) for p in candidates if p.id is not None]  # comptes non liés compris
        cards = _player_cards(session, ids)
        return {
            **base,
            "players": [cards[pid] for pid in ids],
            "order": [],
            "spins": [],
            "pairs": [],
            "next": None,
            "remaining": len(ids),
            "total_pairs": len(ids) // 2,
            "teams": None,
            "reveal": None,
            "started_at": None,
            "finished_at": None,
        }
    frozen = _frozen(state)
    cards = _player_cards(session, frozen.order)
    base["rank_check"] = frozen.rules.rank_check
    base["max_tier_gap"] = frozen.rules.max_tier_gap
    return {
        **base,
        "players": [cards[pid] for pid in frozen.order],
        "order": list(frozen.order),
        "spins": [_spin_public(spin, cards) for spin in frozen.spins],
        "pairs": _pairs_public(frozen.pairs),
        "next": _next_preview(frozen, cards) if status == STATUS_SPINNING else None,
        "remaining": len(frozen.remaining),
        "total_pairs": len(frozen.order) // 2,
        "teams": _load(state.teams, None) if status == STATUS_DONE else None,
        "reveal": _load(state.reveal, None) if status == STATUS_DONE else None,
        "started_at": _iso(state.started_at),
        "finished_at": _iso(state.finished_at),
    }


def _active_players(session: Session) -> list[Player]:
    return list(session.exec(select(Player).where(col(Player.active).is_(True)).order_by(col(Player.id))).all())


def launch_status(session: Session, *, settings: Settings | None = None) -> dict[str, Any]:
    """`GET /api/admin/wheel/status` : la roue peut-elle être lancée ? Sans aucun ban ni préférence.

    Ce que la page de l'organisateur affiche HORS du volet secret (bouton « Lancer », message) :
    rien ici ne dépend des choix (la faisabilité ne dépend que de l'écart de rang).
    """
    settings = settings if settings is not None else get_settings()
    challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
    players = _active_players(session)
    ids = [int(p.id) for p in players if p.id is not None]
    rules = build_rules(session, challenge, ids, settings=settings)
    names = {int(p.id): p.display_name for p in players if p.id is not None}
    problem, blocked = feasibility_problem(rules, names, rules.graph())
    start_problem = problem
    try:
        drawable_players(session)
    except ValueError as exc:
        start_problem = str(exc)
    state = _current_state(session)
    status = state.status if state is not None else STATUS_IDLE
    if status == STATUS_SPINNING:
        start_problem = "La roue est déjà lancée."
    return {
        "rank_check": rules.rank_check,
        "max_tier_gap": rules.max_tier_gap,
        "weights": dict(PUBLIC_WEIGHTS),
        "feasibility": {"ok": problem is None, "message": problem, "blocked_player_ids": blocked},
        "start_problem": start_problem,
        "wheel_status": status,
        "locked": status == STATUS_SPINNING,
        "challenge_status": _challenge_status(challenge),
    }


def braved_bans(
    pairs: Iterable[Sequence[int]], rules: DraftRules, names: Mapping[int, str]
) -> list[dict[str, Any]]:
    """Organisateur seulement : les duos formés malgré un ban (« 🎲 Ban bravé »).

    Jamais dans la vue publique ni les événements : avant la validation, les bans restent secrets ;
    une fois les duos validés, la révélation publique les montre aussi (`compute_ban_reveal`).
    """
    braved: list[dict[str, Any]] = []
    for pair in pairs:
        a, b = int(pair[0]), int(pair[1])
        a_bans, b_bans = rules.bans(a, b), rules.bans(b, a)
        if not (a_bans or b_bans):
            continue
        name_a, name_b = names.get(a, f"Joueur {a}"), names.get(b, f"Joueur {b}")
        if a_bans and b_bans:
            detail = "chacun avait banni l'autre"
        elif a_bans:
            detail = f"{name_a} avait banni {name_b}"
        else:
            detail = f"{name_b} avait banni {name_a}"
        braved.append(
            {
                "player_ids": [a, b],
                "mutual": a_bans and b_bans,
                "text": f"🎲 Ban bravé : {name_a} et {name_b} sont ensemble ({detail})",
            }
        )
    return braved


def _current_pairs(session: Session) -> list[tuple[int, int]]:
    """Duos actuels en base (deux joueurs), dans l'ordre des duos."""
    pairs: list[tuple[int, int]] = []
    for team in session.exec(select(Team).order_by(col(Team.slot), col(Team.id))).all():
        members = session.exec(select(Player).where(Player.team_id == team.id).order_by(col(Player.id))).all()
        member_ids = [int(p.id) for p in members if p.id is not None]
        if len(member_ids) == 2:
            pairs.append((member_ids[0], member_ids[1]))
    return pairs


def draft_view(session: Session, *, settings: Settings | None = None) -> dict[str, Any]:
    """`GET /api/admin/draft` : choix de chaque joueur actif, écarts de rang, faisabilité, bans bravés.

    Organisateur seulement (volet « Bans et préférences » ouvert) : c'est la seule vue avec les choix.
    """
    settings = settings if settings is not None else get_settings()
    status = launch_status(session, settings=settings)
    challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
    players = _active_players(session)
    ids = [int(p.id) for p in players if p.id is not None]
    rules = build_rules(session, challenge, ids, settings=settings)
    blocked = set(status["feasibility"]["blocked_player_ids"])
    cards = _player_cards(session, ids)
    rows = []
    for player in players:
        pid = int(player.id)  # type: ignore[arg-type]
        choice = rules.choices.get(pid, Choice())
        others = [other for other in ids if other != pid]
        rows.append(
            {
                **cards[pid],
                "is_linked": player.is_linked,
                "ban_player_id": choice.ban,
                "pref_player_id": choice.pref,
                "partners": sum(1 for other in others if rules.allowed(pid, other)),
                "rank_blocked_ids": [other for other in others if rules.rank_blocked(pid, other)],
                "banned_with_ids": [other for other in others if rules.banned(pid, other)],
                "preferred_by_ids": [other for other in others if rules.prefers(other, pid)],
                "blocked": pid in blocked,
            }
        )
    # Duos formés (roue validée, tirage instantané…) malgré un ban ; rien pendant une roue en cours
    braved: list[dict[str, Any]] = []
    if status["wheel_status"] != STATUS_SPINNING:
        all_names = {int(p.id): p.display_name for p in session.exec(select(Player)).all() if p.id is not None}
        active = set(ids)
        pairs = [pair for pair in _current_pairs(session) if set(pair) <= active]
        braved = braved_bans(pairs, rules, all_names)
    return {"players": rows, **status, "bans_braved": braved}


# --------------------------------------------------------------------------- #
# Actions de l'organisateur
# --------------------------------------------------------------------------- #
def set_choice(
    session: Session, player_id: int, *, ban_player_id: int | None, pref_player_id: int | None
) -> dict[str, Any]:
    """Enregistre le ban et la préférence d'un joueur → vue organisateur à jour."""
    state = _current_state(session)
    if state is not None and state.status == STATUS_SPINNING:
        raise WheelConflict("La roue est lancée : les choix sont figés (annule-la pour les modifier).")
    player = session.get(Player, player_id)
    if player is None or not player.active:
        raise WheelNotFound("Joueur introuvable ou inactif.")
    for target, own_message in (
        (ban_player_id, "Un joueur ne peut pas se bannir lui-même."),
        (pref_player_id, "Un joueur ne peut pas se choisir lui-même."),
    ):
        if target is None:
            continue
        if target == player_id:
            raise WheelError(own_message)
        other = session.get(Player, target)
        if other is None or not other.active:
            raise WheelError("Le joueur visé est introuvable ou inactif.")
    if ban_player_id is not None and ban_player_id == pref_player_id:
        raise WheelError("La préférence ne peut pas être aussi le ban.")
    row = session.exec(select(DraftChoice).where(DraftChoice.player_id == player_id)).first()
    if row is None:
        row = DraftChoice(player_id=player_id)
    row.ban_player_id = ban_player_id
    row.pref_player_id = pref_player_id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return draft_view(session)


def start_wheel(session: Session, *, rng: random.Random | None = None) -> dict[str, Any]:
    """Lance la roue : fige joueurs, choix, tiers et ordre de passage → vue publique."""
    rng = rng if rng is not None else _SYSTEM_RNG
    with _LOCK:
        state = _current_state(session)
        if state is not None and state.status == STATUS_SPINNING:
            raise WheelConflict("La roue est déjà lancée.")
        challenge, _all_players, active = drawable_players(session)
        ids = [int(p.id) for p in active if p.id is not None]
        rules = build_rules(session, challenge, ids)
        message, _ = feasibility_problem(rules, {int(p.id): p.display_name for p in active if p.id}, rules.graph())
        if message:
            raise WheelError(message)
        order = list(ids)
        rng.shuffle(order)
        state = _get_or_create_state(session)
        _clear_state(state)
        now = utcnow()
        state.status = STATUS_SPINNING
        state.player_order = json.dumps(order)
        state.choices = json.dumps({str(pid): {"ban": c.ban, "pref": c.pref} for pid, c in rules.choices.items()})
        state.tiers = json.dumps({str(pid): tier for pid, tier in rules.tiers.items()})
        state.rank_check = rules.rank_check
        state.max_tier_gap = rules.max_tier_gap
        state.started_at = now
        state.updated_at = now
        session.add(state)
        session.commit()
        view = public_view(session)
    bus.publish(
        "wheel_started",
        {"order": view["order"], "players": [_mini(p) for p in view["players"]], "next": view["next"], "total_pairs": view["total_pairs"]},
    )
    return view


def spin_wheel(
    session: Session, *, expected_index: int | None = None, rng: random.Random | None = None
) -> dict[str, Any]:
    """Un tour : le prochain joueur non apparié tourne, le partenaire est tiré ici → `wheel_spin`."""
    rng = rng if rng is not None else _SYSTEM_RNG
    with _LOCK:
        state = _current_state(session)
        if state is None or state.status != STATUS_SPINNING:
            raise WheelConflict("La roue n'est pas lancée.")
        frozen = _frozen(state)
        remaining = frozen.remaining
        if not remaining:
            raise WheelConflict("Tous les duos sont formés : il ne reste qu'à les valider.")
        index = len(frozen.spins) + 1
        if expected_index is not None and expected_index != index:
            raise WheelConflict("Ce tour a déjà été joué : la page va se mettre à jour.")
        chooser = remaining[0]
        options = spin_options(frozen.rules, frozen.rules.graph(), chooser, remaining)
        if not options:  # impossible : chaque tour garde une répartition complète possible
            raise WheelError("Plus aucun partenaire possible : annule puis relance la roue.")
        partner = weighted_pick(options, rng)  # vrais poids : jamais enregistrés ni envoyés
        spin = {
            "index": index,
            "chooser_id": chooser,
            "options": [pid for pid, _ in options],  # la roue affichée : parts égales
            "partner_id": partner,
            "at": utcnow().isoformat(),
        }
        frozen.spins.append(spin)
        state.spins = json.dumps(frozen.spins)
        state.updated_at = utcnow()
        session.add(state)
        session.commit()
        cards = _player_cards(session, frozen.order)
        payload = {
            **_spin_public(spin, cards),
            "pairs": _pairs_public(frozen.pairs),
            "remaining": len(frozen.remaining),
            "total_pairs": len(frozen.order) // 2,
            "next": _next_preview(frozen, cards),
        }
    bus.publish("wheel_spin", payload)
    return payload


def finish_wheel(session: Session) -> tuple[DrawResult, dict[str, Any]]:
    """Valide les duos de la roue (créés comme `perform_draw`) → (résultat, révélation)."""
    with _LOCK:
        state = _current_state(session)
        if state is None or state.status != STATUS_SPINNING:
            raise WheelConflict("La roue n'est pas lancée.")
        frozen = _frozen(state)
        left = len(frozen.remaining)
        if left:
            raise WheelConflict(f"Encore {left} joueurs sans duo : continue de tourner la roue.")
        challenge, all_players, active = drawable_players(session)
        if {int(p.id) for p in active if p.id is not None} != set(frozen.order):
            raise WheelConflict(
                "Les joueurs ont changé depuis le lancement de la roue (inscription, désactivation ou"
                " suppression) : annule-la puis relance-la."
            )
        names = {int(p.id): p.display_name for p in all_players if p.id is not None}
        reveal = compute_reveal(frozen.pairs, frozen.rules.choices, names)
        now = utcnow()
        state.status = STATUS_DONE
        state.reveal = json.dumps(reveal)
        state.finished_at = now
        state.updated_at = now
        session.add(state)
        result = apply_pairs(session, challenge, all_players, frozen.pairs)  # commit + `draw_done`
        state = _get_or_create_state(session)
        state.teams = json.dumps(result.teams)
        session.add(state)
        session.commit()
    bus.publish(
        "wheel_done",
        {"teams": result.teams, "order": result.order, "pairs": _pairs_public(frozen.pairs), "reveal": reveal},
    )
    return result, reveal


def cancel_wheel(session: Session) -> dict[str, Any]:
    """Abandonne la roue en cours (les duos existants ne sont pas touchés) → vue publique."""
    with _LOCK:
        state = _current_state(session)
        if state is None or state.status != STATUS_SPINNING:
            raise WheelConflict("Aucune roue en cours.")
        dropped = len(_load(state.spins, []))
        _clear_state(state)
        session.add(state)
        session.commit()
        view = public_view(session)
    bus.publish("wheel_cancelled", {"pairs_dropped": dropped})
    return view
