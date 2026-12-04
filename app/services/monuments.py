"""Monuments (format « race ») : la quête de chaque étape, `+Challenge.monument_points` pour le
**premier** duo qui la réussit dans une partie comptée de l'étape.

Chaque quête a des paramètres réglables (`Stage.monument_params`, JSON ; None = défauts) et un
évaluateur sur les parties comptées de l'étape d'un duo, dans l'ordre de fin : il renvoie
`done`, `done_at` (fin de la partie qui valide), une progression affichable (« Série 2/3 ») et le
détail de la partie qui valide (« Mike · Ahri 12/0/9 »).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.db.models import MatchParticipant
from app.services.stats import kda

if TYPE_CHECKING:
    from app.services.race import DuoGame


@dataclass
class MonumentProgress:
    done: bool = False
    done_at: datetime | None = None  # fin de la partie qui valide la quête
    value: float = 0
    target: float = 0
    label: str = ""
    detail: str | None = None  # partie qui valide : « Mike · Ahri 12/0/9 »

    def to_dict(self) -> dict[str, Any]:
        return {"done": self.done, "label": self.label, "value": self.value, "target": self.target}


Evaluator = Callable[[Sequence["DuoGame"], Mapping[str, float], Mapping[int, str]], MonumentProgress]


@dataclass(frozen=True)
class Monument:
    key: str
    city: str  # ville par défaut
    landmark: str
    title: str
    rule_template: str  # règle (FR), paramètres entre accolades
    defaults: Mapping[str, float]
    bounds: Mapping[str, tuple[float, float]]
    evaluate: Evaluator

    def rule(self, params: Mapping[str, float] | None = None) -> str:
        """Règle avec les paramètres effectifs (`{nom}` : valeur, `{nom_s}` : « s » du pluriel)."""
        values: dict[str, str] = {}
        for name, value in effective_params(self.key, params).items():
            values[name] = fmt_number(value)
            values[f"{name}_s"] = "s" if value > 1 else ""
        return self.rule_template.format(**values)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "city": self.city,
            "landmark": self.landmark,
            "title": self.title,
            "rule": self.rule(),
            "params": dict(self.defaults),
            "bounds": {name: list(bound) for name, bound in self.bounds.items()},
        }


def fmt_number(value: float) -> str:
    """4 → « 4 », 4.5 → « 4,5 »."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}".replace(".", ",")


def _name(names: Mapping[int, str], part: MatchParticipant) -> str:
    return names.get(int(part.player_id)) or "?"


def _score(part: MatchParticipant) -> str:
    return f"{int(part.kills or 0)}/{int(part.deaths or 0)}/{int(part.assists or 0)}"


def _line(names: Mapping[int, str], part: MatchParticipant) -> str:
    return f"{_name(names, part)} · {part.champion_name} {_score(part)}"


def _kda(part: MatchParticipant) -> float:
    return kda(int(part.kills or 0), int(part.deaths or 0), int(part.assists or 0))


def _ka(part: MatchParticipant) -> int:
    return int(part.kills or 0) + int(part.assists or 0)


# --------------------------------------------------------------------------- #
# Évaluateurs
# --------------------------------------------------------------------------- #


def _eval_jet(games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]) -> MonumentProgress:
    """Série de victoires à KDA ≥ `kda`, par joueur ; une défaite ou un KDA plus bas la remet à zéro."""
    target = int(params["streak"])
    counters: dict[int, int] = {}
    progress = MonumentProgress(target=target)
    for game in games:
        for part in game.players:
            pid = int(part.player_id)
            counters[pid] = counters.get(pid, 0) + 1 if game.win and _kda(part) >= params["kda"] else 0
            if not progress.done and counters[pid] >= target:
                progress.done, progress.done_at = True, game.end
                wins = f"{target} victoire" + ("s" if target > 1 else "")
                progress.detail = f"{_name(names, part)} : {wins} d'affilée, la dernière avec {part.champion_name} {_score(part)}"
    progress.value = target if progress.done else max(counters.values(), default=0)
    progress.label = f"Série {progress.value}/{target}"
    return progress


def _eval_miracle(games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]) -> MonumentProgress:
    """Victoire sans mourir avec au moins `ka` kills + assists."""
    target = int(params["ka"])
    progress = MonumentProgress(target=target)
    best = 0
    for game in games:
        if not game.win:
            continue
        for part in game.players:
            if int(part.deaths or 0) != 0:
                continue
            best = max(best, _ka(part))
            if not progress.done and _ka(part) >= target:
                progress.done, progress.done_at, progress.detail = True, game.end, _line(names, part)
    progress.value = best
    progress.label = f"{best}/{target} K+A sans mourir"
    return progress


def _multi(part: MatchParticipant) -> int:
    """5 = pentakill, 4 = quadrakill, 0 sinon."""
    if int(part.penta_kills or 0) >= 1 or int(part.largest_multi_kill or 0) >= 5:
        return 5
    if int(part.quadra_kills or 0) >= 1 or int(part.largest_multi_kill or 0) >= 4:
        return 4
    return 0


def _eval_piliers(games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]) -> MonumentProgress:
    """Victoire avec un quadrakill ou un pentakill, ou avec au moins `assists` assists."""
    target = int(params["assists"])
    progress = MonumentProgress(target=target)
    best = 0
    multi_label: str | None = None
    for game in games:
        if not game.win:
            continue
        for part in game.players:
            assists = int(part.assists or 0)
            best = max(best, assists)
            multi = _multi(part)
            if progress.done:
                continue
            if multi:
                multi_label = "Pentakill !" if multi == 5 else "Quadrakill !"
                progress.done, progress.done_at = True, game.end
                progress.detail = f"{_line(names, part)} · {multi_label.rstrip(' !')}"
            elif assists >= target:
                progress.done, progress.done_at, progress.detail = True, game.end, _line(names, part)
    progress.value = max(best, target) if multi_label else best
    progress.label = multi_label or f"{best}/{target} assists"
    return progress


def _deaths_label(deaths: int) -> str:
    return f"{deaths} mort" + ("s" if deaths > 1 else "")


def _eval_spheres(games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]) -> MonumentProgress:
    """Victoire avec au moins `ka` K+A chacun et `deaths` morts au plus à deux."""
    target = int(params["ka"])
    max_deaths = int(params["deaths"])
    progress = MonumentProgress(target=target)
    best_key: tuple | None = None
    best_label = f"0/{target} · 0/{target}"
    best_value = 0
    for game in games:
        if not game.win:
            continue
        a, b = game.players
        ka_a, ka_b = _ka(a), _ka(b)
        deaths = int(a.deaths or 0) + int(b.deaths or 0)
        ok = ka_a >= target and ka_b >= target and deaths <= max_deaths
        key = (ok, min(ka_a, target) + min(ka_b, target), deaths <= max_deaths, -deaths, min(ka_a, ka_b))
        if best_key is None or key > best_key:
            best_key = key
            best_label = f"{ka_a}/{target} · {ka_b}/{target} · {_deaths_label(deaths)}"
            best_value = min(ka_a, ka_b)
        if ok and not progress.done:
            progress.done, progress.done_at = True, game.end
            progress.detail = f"{_line(names, a)} & {_line(names, b)}"
    progress.value = best_value
    progress.label = best_label
    return progress


def _eval_chefs(games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]) -> MonumentProgress:
    """`count` victoires à KDA ≥ `kda` d'un même joueur, chacune avec un champion différent."""
    target = int(params["count"])
    progress = MonumentProgress(target=target)
    works: dict[int, list[str]] = {}
    for game in games:
        if not game.win:
            continue
        for part in game.players:
            if _kda(part) < params["kda"]:
                continue
            champions = works.setdefault(int(part.player_id), [])
            if part.champion_name in champions:
                continue
            champions.append(part.champion_name)
            if not progress.done and len(champions) >= target:
                progress.done, progress.done_at = True, game.end
                progress.detail = f"{_name(names, part)} : {', '.join(champions)}"
    best = max(works.values(), key=len, default=[])
    progress.value = len(best)
    progress.label = f"{len(best)}/{target}" + (f" : {', '.join(best)}" if best else "")
    return progress


MONUMENTS: tuple[Monument, ...] = (
    Monument(
        "jet",
        "Genève",
        "Jet d'eau",
        "Le Jet qui ne retombe pas",
        "L'un de vous enchaîne {streak} victoire{streak_s} d'affilée avec un KDA ≥ {kda} à chaque fois ; "
        "une défaite ou un KDA plus bas et le jet retombe à zéro.",
        {"streak": 3, "kda": 4},
        {"streak": (1, 20), "kda": (0, 50)},
        _eval_jet,
    ),
    Monument(
        "miracle",
        "Lyon",
        "Basilique de Fourvière",
        "Le Miracle de Fourvière",
        "L'un de vous gagne sans mourir avec au moins {ka} kills + assists.",
        {"ka": 20},
        {"ka": (1, 200)},
        _eval_miracle,
    ),
    Monument(
        "piliers",
        "Paris",
        "Tour Eiffel",
        "Les 4 piliers de la Dame de fer",
        "L'un de vous gagne avec un quadrakill ou un pentakill, ou avec au moins {assists} assists.",
        {"assists": 33},
        {"assists": (1, 200)},
        _eval_piliers,
    ),
    Monument(
        "spheres",
        "Bruxelles",
        "Atomium",
        "Les 9 sphères de l'Atomium",
        "Gagnez avec au moins {ka} kills + assists chacun et {deaths} mort{deaths_s} maximum à vous deux.",
        {"ka": 9, "deaths": 1},
        {"ka": (1, 200), "deaths": (0, 50)},
        _eval_spheres,
    ),
    Monument(
        "chefs",
        "Amsterdam",
        "Rijksmuseum",
        "Les chefs-d'œuvre du Rijksmuseum",
        "L'un de vous signe {count} victoire{count_s} avec un KDA ≥ {kda}, chacune avec un champion différent.",
        {"count": 3, "kda": 8},
        {"count": (1, 20), "kda": (0, 50)},
        _eval_chefs,
    ),
)
MONUMENTS_BY_KEY: dict[str, Monument] = {monument.key: monument for monument in MONUMENTS}
MONUMENT_KEYS: tuple[str, ...] = tuple(MONUMENTS_BY_KEY)


def get_monument(key: str | None) -> Monument | None:
    return MONUMENTS_BY_KEY.get(key) if key else None


def catalogue() -> list[dict[str, Any]]:
    """Catalogue public (Admin, page des règles)."""
    return [monument.to_dict() for monument in MONUMENTS]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / infini
        return None
    return int(value) if float(value).is_integer() else float(value)


def parse_params(raw: str | Mapping[str, Any] | None) -> dict[str, Any]:
    """`Stage.monument_params` (JSON) → dict ; illisible → {}."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def effective_params(key: str | None, raw: str | Mapping[str, Any] | None) -> dict[str, float]:
    """Paramètres effectifs : défauts de la quête, remplacés par les valeurs enregistrées valides."""
    monument = get_monument(key)
    if monument is None:
        return {}
    values = dict(monument.defaults)
    for name, value in parse_params(raw).items():
        number = _number(value)
        if name not in values or number is None:
            continue
        low, high = monument.bounds.get(name, (0, float("inf")))
        if low <= number <= high:
            values[name] = number
    return values


def validate_params(key: str | None, params: Mapping[str, Any] | None) -> dict[str, float] | None:
    """Paramètres saisis par l'organisateur (seulement ceux qui changent les défauts) ; ValueError
    (message FR) si une clé est inconnue ou une valeur hors bornes. None/{} → None (défauts)."""
    if not params:
        return None
    monument = get_monument(key)
    if monument is None:
        raise ValueError("Choisis d'abord un monument.")
    clean: dict[str, float] = {}
    for name, value in params.items():
        if name not in monument.defaults:
            raise ValueError(f"Paramètre inconnu pour « {monument.title} » : {name}.")
        number = _number(value)
        if number is None:
            raise ValueError(f"« {name} » doit être un nombre.")
        low, high = monument.bounds[name]
        if not low <= number <= high:
            raise ValueError(f"« {name} » doit être entre {fmt_number(low)} et {fmt_number(high)}.")
        clean[name] = number
    return clean or None


def evaluate(
    key: str | None, games: Sequence[DuoGame], params: Mapping[str, float], names: Mapping[int, str]
) -> MonumentProgress | None:
    """Progression d'un duo sur la quête `key` (None si pas de monument)."""
    monument = get_monument(key)
    if monument is None:
        return None
    return monument.evaluate(games, effective_params(key, params), names)
