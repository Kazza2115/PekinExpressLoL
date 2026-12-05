"""Caisses de fiches malus (« La caisse Fret Express ») : tournées, tirage côté serveur, mains publiques.

Règles (chances et textes : `services.malus`, `CRATE_KINDS`, source unique des pourcentages) :
- À chaque arrivée sauf la dernière (`distributing_numbers`), chaque duo qui a joué l'étape (au moins
  une partie comptée) reçoit une caisse de voyage ; la lanterne rouge (dernier de l'étape parmi ceux
  qui ont joué, s'ils sont au moins deux) reçoit la caisse de la revanche à la place ; chaque
  conquérant du monument reçoit en plus une caisse du monument. Un duo qui n'a pas joué ne reçoit rien.
- Tournée (`prepare_round`) : une fois l'étape définitive, l'organisateur vérifie la lanterne rouge et
  le monument (il peut les corriger d'après son classement d'étape corrigé) ; les caisses dues qui
  manquent sont scellées dans un ordre d'ouverture tiré au sort (`seq`). `due_key` rend la préparation
  idempotente. Une seule tournée à la fois.
- Ouverture (`open_next`) : une par une, dans l'ordre ; la rareté (commune, rare, épique, légendaire)
  puis la fiche (même chance pour chaque fiche de la rareté, doublons permis) sont tirées ici avec `random.SystemRandom`, et le tapis
  est figé en base. Une caisse ouverte est acquise : jamais de nouveau tirage. Garde « id attendu »
  contre le double clic et les deux onglets.
- Légendaires (règles de la rareté, pas d'une fiche : il y en a trois, tirées au hasard dans la
  rareté) : une par duo sur la course, toutes confondues (même jouée ou défaussée), `LEGENDARY_MAX` au
  plus sur la course (fermée, sa part passe aux épiques), et au moins une : la toute dernière caisse
  de la dernière tournée en donne une si aucune n'est sortie avant. Aucun contrôle de classement : le
  1er du général en tire et en joue. Les épiques n'ont ni plafond ni limite par duo.
- Mains publiques : en main, jouée ou défaussée (`set_status`, registre tenu par l'organisateur ; les
  effets des fiches restent contrôlés à la main). `cancel_round` retire les caisses non ouvertes.
- Événements `crates_ready`, `crate_opened` (tapis compris), `crate_updated`, `crates_cancelled` ;
  récapitulatif Discord de chaque tournée (`announce_round`), `ANNOUNCE_DELAY_S` après la dernière
  ouverture (jamais avant la fin des animations chez les spectateurs).
- Caisse d'essai (`open_trial`) : pour tester le direct à tout moment de la course par étapes (sauf
  pendant une tournée ou course finie), le serveur tire une fiche avec les chances de base de la sorte
  choisie (ni plafond, ni garantie, ni « une par duo ») et construit le tapis comme pour une vraie
  caisse, puis le diffuse (`crate_trial`, un événement à part que les anciens clients ignorent) avec un
  départ commun (`starts_at`) et une fin (`ends_at`, heure du serveur) : toutes les pages le jouent en
  même temps. Une seule chose à la fois sur les écrans : refusé tant qu'un essai passe encore ou que
  la révélation d'une vraie caisse n'est pas finie. RIEN n'est écrit : ni caisse, ni main, ni
  journal, ni compteur, ni Discord.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import secrets
import threading
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.config import Settings, get_settings
from app.db.models import Challenge, ChallengeStatus, MalusCrate, MatchParticipant, Player, Stage, Team, utcnow
from app.db.session import as_utc, session_scope
from app.events import bus
from app.services import malus, notifications, race, wheel
from app.services.portal import share_link
from app.services.race_announce import fit_embeds

log = logging.getLogger(__name__)

SEALED, IN_HAND, PLAYED, DISCARDED = "sealed", "in_hand", "played", "discarded"
OPEN_STATUSES = (IN_HAND, PLAYED, DISCARDED)
RULE_ONCE, RULE_CAP, RULE_PITY = "une_par_duo", "plafond", "garantie"
REASON_PLAYED, REASON_LAST, REASON_MONUMENT = "played", "last", "monument"
# Récapitulatif Discord : après la dernière animation chez tous les spectateurs (environ 10 s de tapis,
# jusqu'à 2 s de relevé, puis le maintien de la révélation), pour ne rien dévoiler avant le tapis
ANNOUNCE_DELAY_S = 30
HISTORY_LIMIT = 100
RECENT_LIMIT = 10
NEXT_START_WARNING = timedelta(hours=2)
COLOR_LEGENDARY = 0xE5B64D
COLOR_EPIC = 0xB465F0
UNKNOWN_COLOR = "#8b93a7"

NOT_RACE = "Les caisses n'existent qu'en course par étapes."
CLOSED = "Course terminée : les fiches non jouées sont perdues."
NOT_RUNNING = "La course n'est pas en cours."
ALREADY_OPENED = "Cette caisse est déjà ouverte : la page va se mettre à jour."

# Caisse d'essai : rien n'est écrit, un événement à part (les clients d'avant l'ignorent)
TRIAL_EVENT = "crate_trial"
TRIAL_CLOSED = "La course est finie : plus de caisse, même d'essai."
TRIAL_BUSY = "Une tournée est en cours d'ouverture : ouvre ses caisses (ou annule-la) avant une caisse d'essai."
TRIAL_ROLLING = "Une caisse d'essai passe encore sur les écrans : réessaie dans {s} s."
TRIAL_AFTER_OPENING = "Une caisse vient de s'ouvrir : laisse finir sa révélation sur tous les écrans (réessaie dans {s} s)."
TRIAL_UNKNOWN = "Sorte de caisse inconnue : voyage, revanche ou monument."
# Départ commun de l'essai (`starts_at`), après la réponse : le temps qu'un relevé des événements (2 à
# 5 s) l'apporte aux autres pages, qui partent ensemble (une page en retard entre dans le tapis au bon
# endroit). Puis la révélation reste le maintien normal plus `TRIAL_EXTRA_HOLD_MS` (aucune main ne
# reçoit la fiche) ; `ends_at` : fin de ce maintien, partout. Le bouton de l'organisateur attend
# `ends_at` (heure du serveur), quel que soit son rythme (mouvement réduit compris).
TRIAL_LEAD_MS = 2500
TRIAL_EXTRA_HOLD_MS = 4000
REEL_MS = sum(malus.CRATE_TIMING_MS[k] for k in ("intro_ms", "roll_ms", "settle_ms"))  # caisse, tapis, arrêt

C, R, E, L = malus.RARITY_COMMON, malus.RARITY_RARE, malus.RARITY_EPIC, malus.RARITY_LEGENDARY
RARITY_ORDER: tuple[str, ...] = tuple(malus.RARITY_LABELS)

# Les actions lisent puis réécrivent les caisses : une à la fois
_LOCK = threading.Lock()
_SYSTEM_RNG = random.SystemRandom()
_ANNOUNCE_LOCK = asyncio.Lock()
_sleep = asyncio.sleep  # attente du récapitulatif (remplaçable dans les tests sans toucher à asyncio)


class CrateError(ValueError):
    """Erreur affichable (message FR) ; `status_code` : code HTTP renvoyé par l'API."""

    status_code = 400


class CrateConflict(CrateError):
    """Action incompatible avec l'état actuel des caisses."""

    status_code = 409


class CrateNotFound(CrateError):
    status_code = 404


# --------------------------------------------------------------------------- #
# Tirage (pur)
# --------------------------------------------------------------------------- #
Odds = Sequence[tuple[str, int]] | Mapping[str, int]


def _odds_pairs(odds: Odds) -> list[tuple[str, int]]:
    """Chances dans l'ordre commune, rare, épique, légendaire (raretés absentes : 0)."""
    values = dict(odds.items()) if isinstance(odds, Mapping) else dict(odds)
    unknown = set(values) - set(RARITY_ORDER)
    if unknown:
        raise CrateError(f"Rareté inconnue : {', '.join(sorted(unknown))}.")
    return [(rarity, int(values.get(rarity, 0))) for rarity in RARITY_ORDER]


def draw_rarity(odds: Odds, rng: random.Random | None = None) -> str:
    """Rareté tirée : un nombre de 0 à 99, puis le cumul dans l'ordre commune, rare, épique, légendaire."""
    rng = rng if rng is not None else _SYSTEM_RNG
    pairs = _odds_pairs(odds)
    if sum(pct for _, pct in pairs) != 100 or any(pct < 0 for _, pct in pairs):
        raise CrateError("Les chances d'une caisse doivent totaliser 100 %.")
    roll = rng.randrange(100)
    acc = 0
    for rarity, pct in pairs:
        acc += pct
        if roll < acc:
            return rarity
    return next(rarity for rarity, pct in reversed(pairs) if pct > 0)  # pragma: no cover — somme 100


def draw_card(odds: Odds, rng: random.Random | None = None, games_per_day: int = 10) -> tuple[str, str]:
    """(rareté, clé de fiche) : la rareté, puis une fiche au hasard dans la rareté (même chance)."""
    rng = rng if rng is not None else _SYSTEM_RNG
    rarity = draw_rarity(odds, rng)
    pool = malus.card_pool(rarity, games_per_day)
    if not pool:  # défensif : une rareté vide se replie sur celles en dessous (épique, rare, commune)
        for fallback in (*reversed(RARITY_ORDER[: RARITY_ORDER.index(rarity)]), R, C):
            pool = malus.card_pool(fallback, games_per_day)
            if pool:
                rarity = fallback
                break
    return rarity, rng.choice(pool)


def build_reel(
    winner: str, filler_odds: Odds, rng: random.Random | None = None, games_per_day: int = 10
) -> tuple[list[str], float]:
    """Le tapis : `REEL_LENGTH` fiches tirées avec les chances de remplissage, la gagnante à
    `REEL_WIN_INDEX`, jamais deux fiches identiques côte à côte ; et l'arrêt décalé (en largeur de
    tuile, ± `REEL_STOP_MAX`). Rien n'est posé exprès à côté de la gagnante."""
    rng = rng if rng is not None else _SYSTEM_RNG
    win = malus.REEL_WIN_INDEX
    pairs = _odds_pairs(filler_odds)
    reel: list[str] = []
    for index in range(malus.REEL_LENGTH):
        if index == win:
            reel.append(winner)
            continue
        forbidden = {reel[-1]} if reel else set()
        if index == win - 1:
            forbidden.add(winner)
        key: str | None = None
        for _ in range(20):
            _, candidate = draw_card(pairs, rng, games_per_day)
            if candidate not in forbidden:
                key = candidate
                break
        if key is None:  # rareté à une seule fiche : n'importe quelle autre fiche possible
            options = [
                k for rarity, pct in pairs if pct > 0 for k in malus.card_pool(rarity, games_per_day) if k not in forbidden
            ] or [
                k for rarity in (C, R, E) for k in malus.card_pool(rarity, games_per_day) if k not in forbidden
            ]
            key = rng.choice(options)
        reel.append(key)
    stop = round(rng.uniform(-malus.REEL_STOP_MAX, malus.REEL_STOP_MAX), 3)
    return reel, stop


@dataclass(frozen=True)
class DrawPlan:
    """Chances appliquées à une caisse : celles du tirage, celles du tapis, et la règle qui joue."""

    odds: list[tuple[str, int]]
    filler: list[tuple[str, int]]
    rule: str | None = None
    guaranteed: bool = False

    @property
    def legendary_open(self) -> bool:
        return dict(self.odds).get(L, 0) > 0


def draw_plan(
    kind: str,
    team_id: int,
    stage_number: int,
    *,
    holders: Collection[int],
    drawn: int,
    last_distributing: int | None,
    others_sealed: int,
) -> DrawPlan:
    """Chances d'une caisse au moment de l'ouvrir.

    `holders` : duos qui ont déjà tiré une légendaire ; `drawn` : légendaires sorties sur la course ;
    `last_distributing` : dernière étape qui distribue ; `others_sealed` : autres caisses encore
    scellées dans la tournée de cette caisse.
    """
    base = malus.effective_odds(kind)
    if (
        malus.LEGENDARY_GUARANTEED
        and malus.LEGENDARY_MAX > 0
        and drawn == 0
        and last_distributing is not None
        and stage_number == last_distributing
        and others_sealed == 0
    ):
        # Garantie : l'une des légendaires ; le tapis garde les chances de base de la sorte (de l'or y passe)
        pity = [(rarity, 100 if rarity == L else 0) for rarity in RARITY_ORDER]
        return DrawPlan(odds=pity, filler=base, rule=RULE_PITY, guaranteed=True)
    if malus.LEGENDARY_ONCE_PER_TEAM and team_id in set(holders):
        closed = malus.effective_odds(kind, legendary_open=False)
        return DrawPlan(odds=closed, filler=closed, rule=RULE_ONCE)
    if drawn >= malus.LEGENDARY_MAX:
        closed = malus.effective_odds(kind, legendary_open=False)
        return DrawPlan(odds=closed, filler=closed, rule=RULE_CAP)
    return DrawPlan(odds=base, filler=base)


# --------------------------------------------------------------------------- #
# Caisses dues (pur)
# --------------------------------------------------------------------------- #
class _Unset:
    def __repr__(self) -> str:  # pragma: no cover — affichage seulement
        return "UNSET"


UNSET: Any = _Unset()


@dataclass(frozen=True)
class DueCrate:
    stage_number: int
    team_id: int
    kind: str  # voyage | revanche | monument
    reason: str  # played | last | monument

    @property
    def key(self) -> str:
        return f"s{self.stage_number}:t{self.team_id}:{'monument' if self.kind == malus.CRATE_MONUMENT else 'base'}"


def distributing_numbers(stages: Sequence[Stage]) -> list[int]:
    """Étapes dont l'arrivée distribue des caisses : les étapes datées, sauf la dernière."""
    dated = sorted(int(s.number) for s in stages if s.starts_at is not None and s.ends_at is not None)
    return dated[:-1]


def default_last_team(outcome: race.StageOutcome) -> int | None:
    """Lanterne rouge proposée : dernier de l'étape parmi ceux qui ont joué (au moins deux)."""
    played = [r for r in outcome.results if r.played]
    return played[-1].team_id if len(played) >= 2 else None


def default_conquerors(outcome: race.StageOutcome) -> list[int]:
    played = {r.team_id for r in outcome.results if r.played}
    return [team_id for team_id in outcome.conquerors if team_id in played]


def due_for_stage(
    outcome: race.StageOutcome, *, last_team_id: Any = UNSET, monument_team_ids: Sequence[int] | None = None
) -> list[DueCrate]:
    """Caisses dues pour une arrivée, dans l'ordre du classement d'étape, puis celles du monument.

    `last_team_id` (None : pas de lanterne rouge) et `monument_team_ids` remplacent les valeurs du
    site (le classement d'étape corrigé de l'organisateur fait foi). Un duo qui n'a pas joué ne
    reçoit rien."""
    number = outcome.number
    played = [r.team_id for r in outcome.results if r.played]
    last = default_last_team(outcome) if last_team_id is UNSET else last_team_id
    conquerors = default_conquerors(outcome) if monument_team_ids is None else list(dict.fromkeys(monument_team_ids))
    due = [
        DueCrate(number, team_id, malus.CRATE_REVENGE, REASON_LAST)
        if team_id == last
        else DueCrate(number, team_id, malus.CRATE_TRAVEL, REASON_PLAYED)
        for team_id in played
    ]
    due += [DueCrate(number, team_id, malus.CRATE_MONUMENT, REASON_MONUMENT) for team_id in conquerors if team_id in played]
    return due


# --------------------------------------------------------------------------- #
# Lecture
# --------------------------------------------------------------------------- #
def _challenge(session: Session) -> Challenge | None:
    return session.exec(select(Challenge).order_by(col(Challenge.id))).first()


def guard_message(challenge: Challenge | None) -> str | None:
    """Pourquoi on ne peut ni préparer ni ouvrir de caisse (None : c'est possible)."""
    if not race.is_race(challenge):
        return NOT_RACE
    status = challenge.status  # type: ignore[union-attr]
    if status == ChallengeStatus.FINISHED:
        return CLOSED
    if status != ChallengeStatus.RUNNING:
        return NOT_RUNNING
    return None


def _guard(challenge: Challenge | None) -> Challenge:
    message = guard_message(challenge)
    if message is not None:
        raise CrateError(message)
    return challenge  # type: ignore[return-value]


def _rows(session: Session) -> list[MalusCrate]:
    return list(
        session.exec(
            select(MalusCrate).order_by(col(MalusCrate.stage_number), col(MalusCrate.seq), col(MalusCrate.id))
        ).all()
    )


def _is_legendary(row: MalusCrate) -> bool:
    return row.status != SEALED and row.rarity == L


def _legendary_holders(rows: Sequence[MalusCrate]) -> list[int]:
    """Duos qui ont tiré une légendaire (n'importe laquelle), dans l'ordre des ouvertures."""
    opened = sorted((r for r in rows if _is_legendary(r)), key=lambda r: r.number or 0)
    return list(dict.fromkeys(int(r.team_id) for r in opened))


def _plan_for(row: MalusCrate, rows: Sequence[MalusCrate], stages: Sequence[Stage]) -> DrawPlan:
    numbers = distributing_numbers(stages)
    return draw_plan(
        row.kind,
        int(row.team_id),
        int(row.stage_number),
        holders=_legendary_holders(rows),
        drawn=sum(1 for r in rows if _is_legendary(r)),
        last_distributing=numbers[-1] if numbers else None,
        others_sealed=sum(1 for r in rows if r.status == SEALED and r.stage_number == row.stage_number and r.id != row.id),
    )


@dataclass
class _Ctx:
    """Données partagées par les vues : duos, membres actifs, étapes."""

    teams: dict[int, Team]
    members: dict[int, list[str]]
    stages: list[Stage]
    rows: list[MalusCrate] = field(default_factory=list)

    def city(self, number: int) -> str:
        stage = next((s for s in self.stages if s.number == number), None)
        return stage.city if stage is not None and stage.city else f"Étape {number}"

    def team(self, team_id: int) -> dict[str, Any]:
        team = self.teams.get(team_id)
        return {
            "team_id": team_id,
            "name": team.name if team is not None else f"Duo {team_id}",
            "color": team.color if team is not None else UNKNOWN_COLOR,
            "members": list(self.members.get(team_id, [])),
        }


def _ctx(session: Session) -> _Ctx:
    teams = {int(t.id): t for t in session.exec(select(Team).order_by(col(Team.slot), col(Team.id))).all() if t.id is not None}
    members: dict[int, list[str]] = defaultdict(list)
    for player in session.exec(
        select(Player).where(col(Player.active).is_(True), col(Player.team_id).is_not(None)).order_by(col(Player.id))
    ).all():
        members[int(player.team_id)].append(player.display_name)  # type: ignore[arg-type]
    return _Ctx(teams=teams, members=dict(members), stages=race.load_stages(session), rows=_rows(session))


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


def _odds_view(pairs: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
    return [{"rarity": str(rarity), "pct": int(pct)} for rarity, pct in pairs]


def _kind_fields(kind: str) -> dict[str, Any]:
    info = malus.get_crate_kind(kind)
    return {
        "kind": kind,
        "kind_name": info.name if info is not None else kind,
        "kind_emoji": info.emoji if info is not None else "📦",
    }


def _sealed_view(row: MalusCrate, ctx: _Ctx) -> dict[str, Any]:
    return {
        "id": row.id,
        "seq": row.seq,
        "stage_number": row.stage_number,
        "city": ctx.city(row.stage_number),
        **_kind_fields(row.kind),
        "reason": row.reason,
        "team": ctx.team(int(row.team_id)),
        "status": SEALED,
    }


def _summary_view(row: MalusCrate, ctx: _Ctx) -> dict[str, Any]:
    """Caisse ouverte, sans le tapis (journal, mains, tournée)."""
    return {
        "id": row.id,
        "number": row.number,
        "stage_number": row.stage_number,
        "city": ctx.city(row.stage_number),
        "seq": row.seq,
        **_kind_fields(row.kind),
        "reason": row.reason,
        "team": ctx.team(int(row.team_id)),
        "status": row.status,
        "rarity": row.rarity,
        "card_key": row.card_key,
        "rule": row.rule,
        "odds": _odds_view(_load(row.odds, [])),
        "opened_at": _iso(row.opened_at),
        "resolved_at": _iso(row.resolved_at),
        "target_team_id": row.target_team_id,
        "played_stage": row.played_stage,
    }


def _full_view(row: MalusCrate, ctx: _Ctx) -> dict[str, Any]:
    """Caisse ouverte avec son tapis (animation, « Revoir »)."""
    return {
        **_summary_view(row, ctx),
        "reel": list(_load(row.reel, [])),
        "win_index": row.win_index,
        "start_index": malus.REEL_START_INDEX,
        "stop_offset": row.stop_offset,
    }


def _crate_view(row: MalusCrate, ctx: _Ctx) -> dict[str, Any]:
    return _sealed_view(row, ctx) if row.status == SEALED else _summary_view(row, ctx)


def _round_view(ctx: _Ctx, stage_number: int) -> dict[str, Any]:
    """Tournée d'une étape : ordre d'ouverture, avancement et prochaine caisse (chances effectives)."""
    rows = [r for r in ctx.rows if r.stage_number == stage_number]
    sealed = [r for r in rows if r.status == SEALED]
    upcoming: dict[str, Any] | None = None
    if sealed:
        row = sealed[0]
        plan = _plan_for(row, ctx.rows, ctx.stages)
        upcoming = {
            "id": row.id,
            "seq": row.seq,
            "team": ctx.team(int(row.team_id)),
            **_kind_fields(row.kind),
            "odds": _odds_view(plan.odds),
            "legendary_open": plan.legendary_open,
            "guaranteed": plan.guaranteed,
            "rule": plan.rule,
        }
    return {
        "stage_number": stage_number,
        "city": ctx.city(stage_number),
        "total": len(rows),
        "opened": len(rows) - len(sealed),
        "order": [_crate_view(r, ctx) for r in rows],
        "next": upcoming,
    }


def _current_round(ctx: _Ctx) -> dict[str, Any] | None:
    """La tournée en cours : l'étape qui a encore des caisses scellées (None sinon)."""
    numbers = sorted({r.stage_number for r in ctx.rows if r.status == SEALED})
    return _round_view(ctx, numbers[0]) if numbers else None


def _stage_state(stage: Stage, rows: Sequence[MalusCrate], now: datetime, *, played: bool = True) -> str:
    """waiting (pas définitive), ready (définitive, aucune caisse, au moins un duo a joué), empty
    (définitive, personne n'a joué : rien à préparer), opening (caisses scellées), done."""
    if any(r.status == SEALED for r in rows):
        return "opening"
    if rows:
        return "done"
    if race.stage_status(stage, now) != race.FINAL:
        return "waiting"
    return "ready" if played else "empty"


def _played_stage_numbers(session: Session, stages: Sequence[Stage]) -> set[int]:
    """Étapes où au moins un duo a joué une partie ensemble (donc au moins une partie comptée), sans
    calculer toute la course (`load_race`) : vue publique, relevée toutes les 2 s pendant une tournée."""
    planned = [s for s in stages if s.starts_at is not None and s.ends_at is not None]
    players = [p for p in race.race_players(session) if p.id is not None and p.team_id is not None]
    if not planned or not players:
        return set()
    since = min(as_utc(s.starts_at) for s in planned) - timedelta(days=1)  # type: ignore[operator]
    parts: dict[int, list[MatchParticipant]] = defaultdict(list)
    for part in session.exec(
        select(MatchParticipant).where(
            col(MatchParticipant.player_id).in_([p.id for p in players]), col(MatchParticipant.game_start) >= since
        )
    ).all():
        parts[part.player_id].append(part)
    members: dict[int, list[list[MatchParticipant]]] = defaultdict(list)
    for player in players:
        members[int(player.team_id)].append(parts.get(int(player.id), []))  # type: ignore[arg-type]
    numbers: set[int] = set()
    for team_id, member_parts in members.items():
        for duo_game in race.team_duo_games(team_id, member_parts):
            stage = race.stage_at(duo_game.end, planned)
            if stage is not None:
                numbers.add(int(stage.number))
    return numbers


def _local_hhmm(value: datetime | None, settings: Settings | None = None) -> str:
    aware = as_utc(value)
    if aware is None:
        return "?"
    return aware.astimezone((settings or get_settings()).tz).strftime("%H:%M")


def _provisional_until(stage: Stage) -> str:
    end = as_utc(stage.ends_at)
    return _local_hhmm(end + race.PROVISIONAL_DELAY if end is not None else None)


def _not_final_message(stage: Stage, status: str) -> str:
    """Pourquoi une étape ne distribue pas encore ses caisses (étape à venir, ou résultats provisoires)."""
    if status in (race.UPCOMING, race.UNPLANNED):
        return f"L'étape {stage.number} n'a pas encore commencé."
    return f"L'étape {stage.number} n'est pas encore définitive (résultats provisoires jusqu'à {_provisional_until(stage)})."


def public_view(session: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """`GET /api/crates` et `#caisse-state` : tournée, mains publiques, journal, chances.

    Ne lit que les étapes, les duos, les joueurs et les caisses (jamais `load_race`)."""
    now = as_utc(now) or utcnow()
    challenge = _challenge(session)
    ctx = _ctx(session)
    rows = ctx.rows
    holders = _legendary_holders(rows)
    opened = sorted((r for r in rows if r.status != SEALED), key=lambda r: r.number or 0, reverse=True)
    numbers = set(distributing_numbers(ctx.stages))
    # « Prête » seulement si quelqu'un a joué (calculé seulement pour les étapes définitives sans caisse)
    unprepared = [
        s for s in ctx.stages
        if s.number in numbers and race.stage_status(s, now) == race.FINAL and not any(r.stage_number == s.number for r in rows)
    ]
    played_numbers = _played_stage_numbers(session, ctx.stages) if unprepared else set()
    stages = []
    for stage in ctx.stages:
        if stage.number not in numbers:
            continue
        stage_rows = [r for r in rows if r.stage_number == stage.number]
        stages.append(
            {
                "number": stage.number,
                "city": ctx.city(stage.number),
                "state": _stage_state(stage, stage_rows, now, played=stage.number in played_numbers),
                "total": len(stage_rows),
                "opened": sum(1 for r in stage_rows if r.status != SEALED),
            }
        )
    teams = []
    for team_id, team in ctx.teams.items():
        mine = sorted((r for r in rows if r.team_id == team_id and r.status != SEALED), key=lambda r: r.number or 0)
        hand = [_summary_view(r, ctx) for r in mine if r.status == IN_HAND]
        teams.append(
            {
                "team_id": team_id,
                "name": team.name,
                "color": team.color,
                "slot": team.slot,
                "members": list(ctx.members.get(team_id, [])),
                "hand": hand,
                "played": [_summary_view(r, ctx) for r in mine if r.status == PLAYED],
                "discarded": [_summary_view(r, ctx) for r in mine if r.status == DISCARDED],
                "over_limit": len(hand) > malus.HAND_LIMIT,
                "legendary_drawn": team_id in holders,
            }
        )
    status = getattr(challenge, "status", None)
    return {
        "now": now.isoformat(),
        "enabled": race.is_race(challenge),
        "closed": status == ChallengeStatus.FINISHED,
        "rules": malus.crates_catalogue(),
        "legendary": {"drawn": sum(1 for r in rows if _is_legendary(r)), "max": malus.LEGENDARY_MAX, "holders": holders},
        "round": _current_round(ctx),
        "stages": stages,
        "teams": teams,
        "history": [_summary_view(r, ctx) for r in opened[:HISTORY_LIMIT]],
        "recent": [_full_view(r, ctx) for r in opened[:RECENT_LIMIT]],
        "last_number": opened[0].number if opened else None,
    }


def crate_view(session: Session, crate_id: int) -> dict[str, Any]:
    """`GET /api/crates/{id}` : une caisse ouverte avec son tapis (« Revoir »)."""
    row = session.get(MalusCrate, crate_id)
    if row is None or row.status == SEALED:
        raise CrateNotFound("Caisse introuvable.")
    return _full_view(row, _ctx(session))


def opening_payload(session: Session, crate_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    """Réponse de l'ouverture et données de `crate_opened` : la caisse (tapis compris), la tournée
    après ouverture, la main du duo et le compte des légendaires."""
    now = as_utc(now) or utcnow()
    ctx = _ctx(session)
    row = next(r for r in ctx.rows if r.id == crate_id)
    count = sum(1 for r in ctx.rows if r.team_id == row.team_id and r.status == IN_HAND)
    return {
        "crate": _full_view(row, ctx),
        "round": _round_view(ctx, row.stage_number),
        "hand": {"team_id": row.team_id, "count": count, "limit": malus.HAND_LIMIT, "over": count > malus.HAND_LIMIT},
        "legendary": {"drawn": sum(1 for r in ctx.rows if _is_legendary(r)), "max": malus.LEGENDARY_MAX},
        "now": now.isoformat(),
    }


def _sealed_elsewhere(rows: Sequence[MalusCrate], stage_number: int) -> tuple[int, int] | None:
    """(étape, caisses scellées) d'une autre tournée encore en cours."""
    counts: dict[int, int] = defaultdict(int)
    for row in rows:
        if row.status == SEALED and row.stage_number != stage_number:
            counts[row.stage_number] += 1
    if not counts:
        return None
    other = min(counts)
    return other, counts[other]


def _effective_choice(
    number: int, outcome: race.StageOutcome, existing: Mapping[str, MalusCrate]
) -> tuple[int | None, list[int]]:
    """Lanterne rouge et conquérants du monument en vigueur pour une étape : ceux des caisses déjà
    préparées (la revanche, les caisses du monument), sinon ceux proposés par le site."""
    default_last = default_last_team(outcome)
    default_monuments = default_conquerors(outcome)
    rows = list(existing.values())
    if not rows:
        return default_last, default_monuments
    revenge = next((r for r in rows if r.reason == REASON_LAST), None)
    if revenge is not None:
        last: int | None = int(revenge.team_id)
    elif default_last is not None and f"s{number}:t{default_last}:base" in existing:
        last = None  # le duo proposé a déjà une caisse de voyage : l'organisateur en a choisi un autre
    else:
        last = default_last
    monuments = [int(r.team_id) for r in sorted(rows, key=lambda r: (r.seq, r.id or 0)) if r.kind == malus.CRATE_MONUMENT]
    return last, monuments


def admin_view(session: Session, challenge: Challenge | None, *, now: datetime | None = None) -> dict[str, Any]:
    """`GET /api/admin/crates` : pour chaque étape qui distribue, les duos qui ont joué, la lanterne
    rouge et les conquérants proposés par le site et ceux en vigueur (caisses déjà préparées), les
    caisses (celles en base font foi, puis celles qui manquent), ce qui bloque et les avertissements.

    `can_prepare` : le serveur accepterait d'ajouter des caisses à cette étape (avec d'autres choix de
    lanterne rouge ou de monument au besoin) ; `missing` : caisses qui manquent avec les choix en vigueur."""
    now = as_utc(now) or utcnow()
    blocked = guard_message(challenge)
    ctx = _ctx(session)
    state = race.load_race(session, challenge, now=now) if race.is_race(challenge) else None
    numbers = distributing_numbers(ctx.stages)
    out = []
    for stage in ctx.stages:
        if stage.number not in numbers:
            continue
        n = stage.number
        outcome = state.stage(n) if state is not None else None
        status = race.stage_status(stage, now)
        stage_rows = [r for r in ctx.rows if r.stage_number == n]
        existing = {r.due_key: r for r in stage_rows}
        played = [r for r in outcome.results if r.played] if outcome is not None else []
        if outcome is not None:
            last, monuments = _effective_choice(n, outcome, existing)
            due = due_for_stage(outcome, last_team_id=last, monument_team_ids=monuments)
        else:
            last, monuments, due = None, [], []
        warnings: list[str] = []
        reason: str | None = blocked
        state_name = _stage_state(stage, stage_rows, now, played=bool(played))
        if status != race.FINAL:
            reason = reason or _not_final_message(stage, status)
            if status in (race.LIVE, race.PROVISIONAL):
                warnings.append(f"Résultats provisoires jusqu'à {_provisional_until(stage)}.")
        if state_name in ("waiting", "ready", "opening"):
            warnings += [f"LP en attente pour {r.name} : vérifie le classement avant de préparer." for r in played if r.lp_pending]
            if len(played) == 1:
                warnings.append("Un seul duo a joué : pas de lanterne rouge.")
            following = next((s for s in ctx.stages if s.number == n + 1), None)
            start = as_utc(following.starts_at) if following is not None else None
            if start is not None and status == race.FINAL:
                if now >= start:
                    warnings.append(f"Le départ de l'étape {n + 1} est déjà passé.")
                elif start - now < NEXT_START_WARNING:
                    warnings.append(
                        f"Le départ de l'étape {n + 1} est dans moins de 2 h : les duos auront peu de temps pour choisir."
                    )
        if reason is None:
            elsewhere = _sealed_elsewhere(ctx.rows, n)
            if elsewhere is not None:
                reason = f"Termine d'abord les caisses de l'étape {elsewhere[0]} ({elsewhere[1]} à ouvrir)."
            elif not played:
                reason = f"Personne n'a joué l'étape {n} : aucune caisse à préparer."

        def item(team_id: int, kind: str, why: str, key: str, row: MalusCrate | None) -> dict[str, Any]:
            team = ctx.team(team_id)
            return {
                "key": key,
                "team_id": team_id,
                "name": team["name"],
                "color": team["color"],
                **_kind_fields(row.kind if row is not None else kind),
                "reason": row.reason if row is not None else why,
                "exists": row is not None,
                "status": row.status if row is not None else None,
            }

        due_keys = {d.key for d in due}
        proposal = [item(d.team_id, d.kind, d.reason, d.key, existing.get(d.key)) for d in due]
        proposal += [
            item(int(r.team_id), r.kind, r.reason, r.due_key, r)
            for r in sorted(stage_rows, key=lambda r: (r.seq, r.id or 0))
            if r.due_key not in due_keys
        ]
        missing = sum(1 for p in proposal if not p["exists"])
        if outcome is not None and stage_rows and reason is None and (missing or any(r.status == SEALED for r in stage_rows)):
            # Caisses déjà là (annulation, correction) : le site proposait peut-être autre chose
            default_last = default_last_team(outcome)
            if default_last is not None and default_last != last and f"s{n}:t{default_last}:base" not in existing:
                name = ctx.team(default_last)["name"]
                warnings.append(f"Le site propose {name} comme lanterne rouge : vérifie avec ton classement corrigé.")
            for team_id in default_conquerors(outcome):
                if team_id not in monuments:
                    name = ctx.team(team_id)["name"]
                    warnings.append(f"Le site propose aussi {name} pour le monument : coche-le s'il l'a bien conquis.")
        out.append(
            {
                "number": n,
                "city": ctx.city(n),
                "status": status,
                "state": state_name,
                "played": [{"team_id": r.team_id, "name": r.name, "color": r.color, "position": r.position} for r in played],
                "default_last_team_id": default_last_team(outcome) if outcome is not None else None,
                "default_monument_team_ids": default_conquerors(outcome) if outcome is not None else [],
                "last_team_id": last,
                "monument_team_ids": monuments,
                "existing": [
                    {**_kind_fields(r.kind), "key": r.due_key, "team_id": int(r.team_id), "reason": r.reason, "status": r.status}
                    for r in sorted(stage_rows, key=lambda r: (r.seq, r.id or 0))
                ],
                "proposal": proposal,
                "missing": missing,
                "sealed": sum(1 for r in stage_rows if r.status == SEALED),
                "opened": sum(1 for r in stage_rows if r.status != SEALED),
                "can_prepare": reason is None,
                "blocked": reason,
                "warnings": warnings,
            }
        )
    return {
        "now": now.isoformat(),
        "blocked": blocked,
        "stages": out,
        "round": _current_round(ctx),
        "public": public_view(session, now=now),
    }


# --------------------------------------------------------------------------- #
# Actions de l'organisateur (sous _LOCK ; événements publiés après le verrou)
# --------------------------------------------------------------------------- #
def prepare_round(
    session: Session,
    stage_number: int,
    *,
    last_team_id: Any = UNSET,
    monument_team_ids: Sequence[int] | None = None,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Scelle les caisses dues manquantes de l'étape, dans un ordre d'ouverture tiré au sort.

    → {"round", "public"} ; événement `crates_ready`."""
    rng = rng if rng is not None else _SYSTEM_RNG
    now = as_utc(now) or utcnow()
    with _LOCK:
        challenge = _guard(_challenge(session))
        stages = race.load_stages(session)
        stage = next((s for s in stages if s.number == stage_number), None)
        if stage is None:
            raise CrateNotFound("Étape introuvable.")
        n = stage.number
        if stage.starts_at is None or stage.ends_at is None:
            raise CrateError(f"L'étape {n} n'a pas de dates : aucune caisse à préparer.")
        if n not in distributing_numbers(stages):
            raise CrateError("L'arrivée finale ne distribue pas de caisse.")
        state = race.load_race(session, challenge, now=now)
        outcome = state.stage(n)
        if outcome is None or outcome.status != race.FINAL:
            raise CrateError(_not_final_message(stage, outcome.status if outcome is not None else race.UPCOMING))
        rows = _rows(session)
        elsewhere = _sealed_elsewhere(rows, n)
        if elsewhere is not None:
            raise CrateConflict(f"Termine d'abord les caisses de l'étape {elsewhere[0]} ({elsewhere[1]} à ouvrir).")
        played = {r.team_id for r in outcome.results if r.played}
        if not played:
            raise CrateError(f"Personne n'a joué l'étape {n} : aucune caisse à préparer.")
        overrides = ([] if last_team_id is UNSET or last_team_id is None else [last_team_id]) + list(monument_team_ids or [])
        for team_id in overrides:
            team = session.get(Team, team_id)
            if team is None:
                raise CrateNotFound("Duo introuvable.")
            if team_id not in played:
                raise CrateError(f"{team.name} n'a pas joué l'étape {n}.")
        due = due_for_stage(outcome, last_team_id=last_team_id, monument_team_ids=monument_team_ids)
        existing = {r.due_key for r in rows}
        new = [d for d in due if d.key not in existing]
        if not new:
            raise CrateConflict(f"Les caisses de l'étape {n} sont déjà toutes là.")
        rng.shuffle(new)
        seq = max((r.seq for r in rows if r.stage_number == n), default=0)
        try:
            for offset, item in enumerate(new, start=1):
                session.add(
                    MalusCrate(
                        due_key=item.key,
                        stage_number=n,
                        seq=seq + offset,
                        team_id=item.team_id,
                        kind=item.kind,
                        reason=item.reason,
                        created_at=now,
                    )
                )
                session.flush()  # les id croissent avec l'ordre d'ouverture
            session.commit()
        except IntegrityError:
            session.rollback()
            raise CrateConflict("Ces caisses viennent d'être préparées : la page va se mettre à jour.") from None
        ctx = _ctx(session)
        current = _round_view(ctx, n)
        public = public_view(session, now=now)
    bus.publish(
        "crates_ready",
        {"stage_number": n, "city": current["city"], "total": current["total"], "added": len(new), "next": current["next"]},
    )
    return {"round": current, "public": public}


def open_next(
    session: Session, *, expected_id: int | None = None, now: datetime | None = None, rng: random.Random | None = None
) -> dict[str, Any]:
    """Ouvre la prochaine caisse scellée : rareté, fiche et tapis tirés ici, puis figés en base.

    `expected_id` : la caisse que l'organisateur croit ouvrir (double clic, deux onglets → 409).
    → `opening_payload` ; événement `crate_opened`."""
    rng = rng if rng is not None else _SYSTEM_RNG
    now = as_utc(now) or utcnow()
    with _LOCK:
        challenge = _guard(_challenge(session))
        rows = _rows(session)
        sealed = [r for r in rows if r.status == SEALED]
        if not sealed:
            raise CrateConflict("Aucune caisse à ouvrir.")
        row = sealed[0]
        if expected_id is not None and expected_id != row.id:
            raise CrateConflict(ALREADY_OPENED)
        plan = _plan_for(row, rows, race.load_stages(session))
        games_per_day = int(challenge.games_per_day or 0)
        rarity, card_key = draw_card(plan.odds, rng, games_per_day)
        reel, stop = build_reel(card_key, plan.filler, rng, games_per_day)
        number = max((r.number or 0 for r in rows), default=0) + 1
        crate_id = int(row.id)  # type: ignore[arg-type]
        try:
            result = session.execute(
                update(MalusCrate)
                .where(col(MalusCrate.id) == crate_id, col(MalusCrate.status) == SEALED)
                .values(
                    status=IN_HAND,
                    rarity=rarity,
                    card_key=card_key,
                    rule=plan.rule,
                    odds=json.dumps([[r, p] for r, p in plan.odds], ensure_ascii=False),
                    reel=json.dumps(reel),
                    win_index=malus.REEL_WIN_INDEX,
                    stop_offset=stop,
                    number=number,
                    opened_at=now,
                )
            )
            if result.rowcount != 1:
                session.rollback()
                raise CrateConflict(ALREADY_OPENED)
            session.commit()
        except IntegrityError:
            session.rollback()
            raise CrateConflict(ALREADY_OPENED) from None
        payload = opening_payload(session, crate_id, now=now)
    bus.publish("crate_opened", payload)
    return payload


def hold_ms(rarity: str | None) -> int:
    """Maintien de la révélation (ms) : plus long pour une épique, plus encore pour une légendaire
    (comme sur la page /caisse)."""
    timing = malus.CRATE_TIMING_MS
    if rarity == L:
        return timing["legendary_hold_ms"]
    if rarity == E:
        return timing["epic_hold_ms"]
    return timing["hold_ms"]


def _last_trial_end() -> datetime | None:
    """Fin (serveur) du dernier essai diffusé, maintien compris (`ends_at`), d'après le bus (mémoire,
    repart à vide au redémarrage)."""
    for event in bus.recent(limit=1, types={TRIAL_EVENT}):
        try:
            return as_utc(datetime.fromisoformat(event["data"]["crate"]["ends_at"]))
        except (KeyError, TypeError, ValueError):
            return None
    return None


def _last_opening_end(session: Session) -> datetime | None:
    """Fin de la révélation de la dernière vraie caisse ouverte sur l'écran de l'organisateur (tapis,
    puis maintien) ; les spectateurs, jusqu'à un relevé (2 s) derrière, ont fini avant le départ
    commun de l'essai (`TRIAL_LEAD_MS` plus tard)."""
    last = session.exec(
        select(MalusCrate.opened_at, MalusCrate.rarity)
        .where(col(MalusCrate.opened_at).is_not(None))
        .order_by(col(MalusCrate.opened_at).desc())
        .limit(1)
    ).first()
    if last is None:
        return None
    opened_at, rarity = last
    return as_utc(opened_at) + timedelta(milliseconds=REEL_MS + hold_ms(rarity))  # type: ignore[operator]


def _seconds_left(until: datetime, now: datetime) -> int:
    return max(1, math.ceil((until - now).total_seconds()))


def trial_guard(session: Session, challenge: Challenge | None = None) -> str | None:
    """Pourquoi la caisse d'essai est refusée (None : elle est permise). Permise en course par étapes
    à tout moment (inscriptions, roue faite, course en cours, entre deux étapes, même sans duo), sauf
    course finie ou tournée en cours d'ouverture (caisses scellées : le vrai déroulé passe d'abord)."""
    challenge = challenge if challenge is not None else _challenge(session)
    if not race.is_race(challenge):
        return NOT_RACE
    if challenge.status == ChallengeStatus.FINISHED:  # type: ignore[union-attr]
        return TRIAL_CLOSED
    if session.exec(select(MalusCrate.id).where(col(MalusCrate.status) == SEALED)).first() is not None:
        return TRIAL_BUSY
    return None


def open_trial(
    session: Session, kind: str, *, now: datetime | None = None, rng: random.Random | None = None
) -> dict[str, Any]:
    """Caisse d'essai (« 🧪 Caisse d'essai » de la page /caisse) : la rareté, la fiche et le tapis sont
    tirés ici comme pour une vraie caisse (`draw_card`, `build_reel`), avec les chances de base de la
    sorte (`malus.effective_odds`) : ni plafond, ni garantie, ni « une par duo », puisque rien n'est
    gardé. Aucune écriture en base (ni caisse, ni main, ni journal, ni compteur, ni plafond, ni
    Discord) : `public_view` et `admin_view` ne changent pas.

    Toutes les pages partent ensemble à `starts_at` (`TRIAL_LEAD_MS` après le tirage) et la révélation
    reste jusqu'à `ends_at` (heures du serveur). Refusée hors course par étapes, course finie (400),
    pendant une tournée (409), tant que l'essai précédent passe encore (409 jusqu'à son `ends_at` :
    double clic, deux appareils) et tant que la révélation de la dernière vraie caisse n'est pas finie
    (409 : un essai ne l'écourte jamais).
    → {"trial": True, "crate" (vue complète, tapis compris, sans duo ni numéro, `starts_at`,
    `ends_at`), "now"} ; événement `crate_trial` (le même objet), que chaque page /caisse ouverte joue."""
    rng = rng if rng is not None else _SYSTEM_RNG
    now = as_utc(now) or utcnow()
    with _LOCK:
        challenge = _challenge(session)
        reason = trial_guard(session, challenge)
        if reason == TRIAL_BUSY:
            raise CrateConflict(reason)
        if reason is not None:
            raise CrateError(reason)
        info = malus.get_crate_kind(kind)
        if info is None:
            raise CrateError(TRIAL_UNKNOWN)
        trial_end = _last_trial_end()
        if trial_end is not None and now < trial_end:
            raise CrateConflict(TRIAL_ROLLING.format(s=_seconds_left(trial_end, now)))
        opening_end = _last_opening_end(session)
        if opening_end is not None and now < opening_end:
            raise CrateConflict(TRIAL_AFTER_OPENING.format(s=_seconds_left(opening_end, now)))
        odds = malus.effective_odds(info.key)
        games_per_day = int(challenge.games_per_day or 0)  # type: ignore[union-attr]
        rarity, card_key = draw_card(odds, rng, games_per_day)
        reel, stop = build_reel(card_key, odds, rng, games_per_day)
        starts_at = now + timedelta(milliseconds=TRIAL_LEAD_MS)
        ends_at = starts_at + timedelta(milliseconds=REEL_MS + hold_ms(rarity) + TRIAL_EXTRA_HOLD_MS)
        crate = {
            "id": f"essai-{secrets.token_hex(4)}",  # jamais un id de vraie caisse (entier)
            "trial": True,
            "number": None,
            "stage_number": None,
            "city": None,
            **_kind_fields(info.key),
            "reason": None,
            "team": None,
            "status": "trial",
            "rarity": rarity,
            "card_key": card_key,
            "rule": None,
            "odds": _odds_view(odds),
            "opened_at": now.isoformat(),
            "starts_at": starts_at.isoformat(),  # départ commun du tapis sur toutes les pages
            "ends_at": ends_at.isoformat(),  # fin du maintien de la révélation, partout
            "reel": reel,
            "win_index": malus.REEL_WIN_INDEX,
            "start_index": malus.REEL_START_INDEX,
            "stop_offset": stop,
        }
        payload = {"trial": True, "crate": crate, "now": now.isoformat()}
        # Publié sous le verrou : le contrôle de l'essai précédent lit le bus
        bus.publish(TRIAL_EVENT, payload)
    return payload


def set_status(
    session: Session,
    crate_id: int,
    status: str,
    *,
    target_team_id: int | None = None,
    played_stage: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Registre des mains : remet en main, marque jouée (duo visé et étape facultatifs) ou défaussée.

    Transitions libres entre les trois états (pour corriger), aucun contrôle de classement ; permis
    aussi course terminée. → {"crate", "public"} ; événement `crate_updated`."""
    now = as_utc(now) or utcnow()
    with _LOCK:
        row = session.get(MalusCrate, crate_id)
        if row is None:
            raise CrateNotFound("Caisse introuvable.")
        if row.status == SEALED:
            raise CrateConflict("Cette caisse n'est pas encore ouverte.")
        if status not in OPEN_STATUSES:
            raise CrateError("Statut inconnu : en main, jouée ou défaussée.")
        if target_team_id is not None:
            if session.get(Team, target_team_id) is None:
                raise CrateNotFound("Duo introuvable.")
            if target_team_id == row.team_id:
                raise CrateError("Un duo ne peut pas se viser lui-même.")
        if status == IN_HAND:
            row.resolved_at = None
            row.target_team_id = None
            row.played_stage = None
        else:
            if status != row.status or row.resolved_at is None:
                row.resolved_at = now
            row.target_team_id = target_team_id
            row.played_stage = played_stage
        row.status = status
        session.add(row)
        session.commit()
        ctx = _ctx(session)
        row = next(r for r in ctx.rows if r.id == crate_id)
        view = _summary_view(row, ctx)
        public = public_view(session, now=now)
        event = {"id": crate_id, "team_id": row.team_id, "status": status}
    bus.publish("crate_updated", event)
    return {"crate": view, "public": public}


def cancel_round(session: Session, stage_number: int) -> dict[str, Any]:
    """Retire les caisses non ouvertes d'une étape (les caisses ouvertes restent acquises).

    → {"stage_number", "dropped", "public"} ; événement `crates_cancelled`."""
    with _LOCK:
        sealed = [r for r in _rows(session) if r.stage_number == stage_number and r.status == SEALED]
        if not sealed:
            raise CrateConflict(f"Aucune caisse non ouverte pour l'étape {stage_number}.")
        session.execute(
            delete(MalusCrate).where(col(MalusCrate.stage_number) == stage_number, col(MalusCrate.status) == SEALED)
        )
        session.commit()
        public = public_view(session)
    bus.publish("crates_cancelled", {"stage_number": stage_number, "dropped": len(sealed)})
    return {"stage_number": stage_number, "dropped": len(sealed), "public": public}


def announce_delay(session: Session, stage_number: int, *, now: datetime | None = None) -> float:
    """Secondes à attendre avant le récapitulatif d'une étape : `ANNOUNCE_DELAY_S` après sa dernière
    ouverture (une tournée annulée juste après une ouverture n'est pas annoncée avant son tapis)."""
    now = as_utc(now) or utcnow()
    opened = [as_utc(r.opened_at) for r in _rows(session) if r.stage_number == stage_number and r.opened_at is not None]
    if not opened:
        return 0.0
    elapsed = (now - max(opened)).total_seconds()  # type: ignore[type-var]
    return max(0.0, float(ANNOUNCE_DELAY_S) - elapsed)


def unannounced_opened(session: Session, stage_number: int) -> int:
    """Caisses ouvertes de l'étape qui n'ont pas encore eu leur récapitulatif Discord."""
    return sum(
        1
        for r in _rows(session)
        if r.stage_number == stage_number and r.status != SEALED and r.announced_at is None
    )


def reset_crates(session: Session) -> None:
    """Réinitialisation du challenge : toutes les caisses disparaissent (sans commit). À appeler avant
    de supprimer les duos (clé étrangère `maluscrate.team_id`)."""
    session.execute(delete(MalusCrate))


def delete_team_crates(session: Session, team_id: int) -> None:
    """Duo supprimé : ses caisses disparaissent, et il n'est plus la cible d'aucune (sans commit)."""
    session.execute(delete(MalusCrate).where(col(MalusCrate.team_id) == team_id))
    session.execute(
        update(MalusCrate).where(col(MalusCrate.target_team_id) == team_id).values(target_team_id=None)
    )


def crates_exist_from(session: Session, stage_number: int) -> bool:
    """Vrai si une caisse existe pour cette étape ou une suivante."""
    return session.exec(select(MalusCrate.id).where(col(MalusCrate.stage_number) >= stage_number)).first() is not None


def crates_exist(session: Session) -> bool:
    return session.exec(select(MalusCrate.id)).first() is not None


# --------------------------------------------------------------------------- #
# Discord : un récapitulatif par tournée
# --------------------------------------------------------------------------- #
def _french_and(names: Sequence[str]) -> str:
    return wheel.french_join(list(names))


def build_round_message(
    rows: Sequence[MalusCrate],
    teams: Mapping[int, Any],
    stage: Stage,
    *,
    legendary_drawn: int,
    settings: Settings | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """(texte, cartes) du récapitulatif d'une tournée : une ligne par caisse, dans l'ordre d'ouverture,
    les légendaires mises en avant (le nom de chaque fiche tirée), puis les épiques."""
    settings = settings if settings is not None else get_settings()
    ordered = sorted(rows, key=lambda r: (r.seq, r.id or 0))
    city = wheel._md_escape(stage.city or f"Étape {stage.number}")  # noqa: SLF001

    def team_name(team_id: int) -> str:
        team = teams.get(team_id)
        return wheel._md_escape(getattr(team, "name", None) or f"Duo {team_id}")  # noqa: SLF001

    def card_name(row: MalusCrate) -> str:
        card = malus.get_card(row.card_key)
        return wheel._md_escape(card.name if card is not None else str(row.card_key))  # noqa: SLF001

    def won(row: MalusCrate) -> str:
        pity = " (garantie)" if row.rule == RULE_PITY else ""
        return f"**{card_name(row)}** pour **{team_name(row.team_id)}**{pity}"

    count = len(ordered)
    content = (
        f"📦 **Les caisses de {city} sont ouvertes** (étape {stage.number}) : "
        f"{count} fiche{'s' if count > 1 else ''} distribuée{'s' if count > 1 else ''}."
    )
    legendary = [r for r in ordered if r.rarity == L]
    epic = [r for r in ordered if r.rarity == E]
    if len(legendary) == 1:
        content += f" 🌟 La légendaire {won(legendary[0])} !"
    elif legendary:
        content += f" 🌟 {len(legendary)} légendaires sont tombées : {_french_and([won(r) for r in legendary])} !"
    if epic:
        content += f" 💜 Épique{'s' if len(epic) > 1 else ''} : {_french_and([won(r) for r in epic])}."
    lines = []
    for row in ordered:
        kind = malus.get_crate_kind(row.kind)
        emoji = kind.emoji if kind is not None else "📦"
        card = malus.get_card(row.card_key)
        icon = card.emoji if card is not None else "🃏"
        if row.rarity == L:
            prize = f"{icon} **{card_name(row)}** · 🌟 Légendaire"
        elif row.rarity == E:
            prize = f"{icon} **{card_name(row)}** · 💜 Épique"
        else:
            prize = f"{icon} {card_name(row)} · {str(row.rarity or '').lower()}"
        lines.append(f"{emoji} **{team_name(row.team_id)}** → {prize}")
    embed = {
        "title": f"📦 Les caisses de {stage.city or f'Étape {stage.number}'}",
        "url": share_link("/caisse", settings),
        "description": "\n".join(lines) or "Aucune caisse ouverte.",
        "color": COLOR_LEGENDARY if legendary else COLOR_EPIC if epic else notifications.COLOR_DRAW,
        "footer": {"text": f"Légendaires sorties : {legendary_drawn}/{malus.LEGENDARY_MAX} · {notifications.FOOTER_TEXT}"},
    }
    return notifications.truncate(content), fit_embeds([embed])


async def announce_round(stage_number: int, *, settings: Settings | None = None, delay_s: float | None = None) -> bool:
    """Récapitulatif Discord des caisses ouvertes et pas encore annoncées de l'étape (sans mention du
    rôle), `delay_s` après l'appel (défaut `ANNOUNCE_DELAY_S`). Jamais d'exception ; False sans
    webhook (tout de suite, sans attendre), sans caisse à annoncer ou si Discord refuse."""
    try:
        settings = settings if settings is not None else get_settings()
        if not (settings.discord_webhook_url or "").strip():
            return False
        await _sleep(ANNOUNCE_DELAY_S if delay_s is None else delay_s)
        async with _ANNOUNCE_LOCK:
            with session_scope() as session:
                rows = [
                    r
                    for r in _rows(session)
                    if r.stage_number == stage_number and r.status != SEALED and r.announced_at is None
                ]
                stage = session.exec(select(Stage).where(Stage.number == stage_number)).first()
                if not rows or stage is None:
                    return False
                teams = {int(t.id): t for t in session.exec(select(Team)).all() if t.id is not None}
                drawn = sum(1 for r in _rows(session) if _is_legendary(r))
                content, embeds = build_round_message(rows, teams, stage, legendary_drawn=drawn, settings=settings)
                result = await notifications.post_discord(content, embeds=embeds, mention=False, settings=settings)
                if not result.sent:
                    return False
                stamp = utcnow()
                for row in rows:
                    row.announced_at = stamp
                    session.add(row)
                session.commit()
                return True
    except Exception:  # noqa: BLE001 — Discord ne doit jamais bloquer les caisses
        log.warning("Récapitulatif Discord des caisses impossible", exc_info=True)
        return False
