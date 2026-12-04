"""Poller : cycle périodique Riot → base de données + événements.

Ordre d'un cycle (regroupé par endpoint pour ménager les rate limits) :
  A. League-V4 pour tous les joueurs → `RankSnapshot` si le rang a changé, `rank_changed` ;
  B. Match-V5 pour tous → `Match` + `MatchParticipant` (challenge `running` uniquement),
     `match_recorded` + Discord ; `lp_change` calculé par diff de snapshots ;
  C. Spectator-V5 une fois par joueur → `state.live_games`, `live_start` / `live_end` + Discord.
Chaque étape par joueur est isolée : une erreur est consignée dans `PollReport.errors`
et loggée, jamais propagée. Un seul cycle à la fois (verrou asyncio) ; un appel
concurrent à `poll_once()` attend le cycle en cours et renvoie son rapport.
"""

from __future__ import annotations

import asyncio
import httpx
import json
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import Session, col, select

from app.config import Settings, get_settings
from app.db.models import (
    QUEUE_BY_ID,
    QUEUE_IDS,
    QUEUE_TYPES,
    Challenge,
    Joker,
    ChallengeStatus,
    Match,
    MatchParticipant,
    Player,
    Queue,
    RankSnapshot,
    Team,
    game_end_of,
    is_remake_game,
)
from app.db.session import as_utc, session_scope
from app.events import EventBus
from app.riot import ddragon
from app.riot.base import (
    ActiveGameDTO,
    LeagueEntryDTO,
    RiotAPI,
    RiotError,
    RiotNotFound,
    RiotRateLimited,
    RiotUnauthorized,
    RiotUnreachable,
)
from app.services import gifs
from app.services.announce import announce_palmares_if_due, announce_placements, announce_start_if_due
from app.services.double_lp import assess_double_lp, lp_bonus
from app.services.notifications import (
    MAX_EMBEDS,
    DoubleLpNotice,
    LiveNotice,
    MatchNotice,
    build_double_lp_message,
    build_live_message,
    build_match_message,
    group_match_notices,
    send_discord,
)
from app.services import race as race_engine
from app.services.race_announce import announce_race
from app.services.race_flags import race_game_flags, rows_by_match
from app.services.scoreboard import player_highlights
from app.services.stats import absolute_lp, day_key, format_rank, split_daily_quota
from app.state import AppState, LiveGameState, PollReport

log = logging.getLogger(__name__)

# Files classées (420 solo, 440 flex) : les seules « ranked » pour le challenge
RANKED_QUEUE_IDS = frozenset(QUEUE_IDS.values())
# Fin automatique : 15 min après la fin programmée (les derniers LP arrivent 1 à 3 min après la partie)
AUTO_FINISH_DELAY = timedelta(minutes=15)
# Parties encore enregistrées après la fin (Match-V5 en retard), pour retirer correctement leurs LP
LATE_MATCHES_AFTER_END = timedelta(minutes=30)
# Tiers sans division : `rank` stocké à None (cf. models.RankSnapshot)
APEX_TIERS = frozenset({"MASTER", "GRANDMASTER", "CHALLENGER"})
# Une partie terminée depuis plus longtemps n'est plus annoncée sur Discord
# (évite le spam si le challenge démarre avec une date de début dans le passé)
NOTIFY_MAX_AGE = timedelta(minutes=30)
# Icône et niveau d'invocateur relus au plus tous les 15 min (1 requête Summoner-V4 par joueur)
SUMMONER_REFRESH_INTERVAL_S = 15 * 60
# Préfixe des puuid inventés par le client démo (app/riot/demo.py)
DEMO_PUUID_PREFIX = "demo-"
# Nombre d'IDs de parties demandés par joueur et par file à chaque cycle, et pages max
MATCH_IDS_COUNT = 20
MATCH_IDS_MAX_PAGES = 5
# Garde-fou : au-delà, `gameDuration` est forcément en millisecondes (> 27 h de partie)
DURATION_MS_THRESHOLD = 100_000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def public_error_label(exc: Exception) -> str:
    """Libellé d'erreur affichable à tous (le détail complet reste dans les logs)."""
    if isinstance(exc, RiotUnauthorized):
        return "clé Riot invalide ou expirée"
    if isinstance(exc, RiotRateLimited):
        return "API Riot saturée (limite de requêtes)"
    if isinstance(exc, RiotNotFound):
        return "introuvable côté Riot"
    if isinstance(exc, (RiotUnreachable, httpx.HTTPError)):
        # RiotClient convertit toute erreur réseau épuisée en RiotUnreachable (status None) ;
        # une httpx.HTTPError brute ne vient que d'un client tiers
        return "API Riot injoignable"
    if isinstance(exc, RiotError):
        return f"erreur API Riot ({exc.status or '?'})"
    return type(exc).__name__


def _queue_of(value: Any) -> Queue:
    """Normalise une valeur de colonne `queue` (membre d'enum ou chaîne)."""
    return value if isinstance(value, Queue) else Queue(str(value))


def _game_end(participant: MatchParticipant) -> datetime:
    return game_end_of(participant)


def _int_or_none(value: Any) -> int | None:
    """Entier depuis une valeur JSON (bool exclu) ; None si absent ou invalide."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _team_side_of(part: dict[str, Any]) -> int | None:
    """`teamId` Match-V5 d'un participant (100 / 200) ; None si absent ou invalide."""
    side = _int_or_none(part.get("teamId"))
    return side if side in (100, 200) else None


# Emplacements d'objets Match-V5 (6 objets + bibelot)
ITEM_SLOTS = tuple(f"item{i}" for i in range(7))


def _items_json(part: dict[str, Any]) -> str | None:
    """`item0`..`item6` → JSON "[3031,3006,0,0,0,0,3340]" ; None si aucun emplacement n'est renseigné."""
    if not any(slot in part for slot in ITEM_SLOTS):
        return None
    return json.dumps([_int_or_none(part.get(slot)) or 0 for slot in ITEM_SLOTS], separators=(",", ":"))


def _spells_of(part: dict[str, Any]) -> str | None:
    """`summoner1Id,summoner2Id` → "4,14" ; None si absents."""
    first = _int_or_none(part.get("summoner1Id"))
    second = _int_or_none(part.get("summoner2Id"))
    if first is None and second is None:
        return None
    return f"{first or 0},{second or 0}"


def _team_kills(parts: list[dict[str, Any]]) -> dict[int, int]:
    """Kills cumulés par côté (`teamId`) à partir des participants."""
    totals: dict[int, int] = {}
    for part in parts:
        side = _team_side_of(part)
        if side is None:
            continue
        totals[side] = totals.get(side, 0) + (_int_or_none(part.get("kills")) or 0)
    return totals


def _kill_participation(kills: int, assists: int, team_kills: int | None) -> float | None:
    """(K + A) / kills de l'équipe × 100, 1 décimale, borné à 100 ; None si l'équipe n'a aucun kill."""
    if not team_kills or team_kills <= 0:
        return None
    return round(min(100.0, (kills + assists) / team_kills * 100), 1)


def _bool_or_none(value: Any) -> bool | None:
    """Booléen depuis une valeur JSON ; None si absent ou d'un autre type."""
    return value if isinstance(value, bool) else None


def _team_totals(parts: list[dict[str, Any]], key: str) -> dict[int, int]:
    """Somme d'un champ numérique par côté (`teamId`)."""
    totals: dict[int, int] = {}
    for part in parts:
        side = _team_side_of(part)
        if side is None:
            continue
        totals[side] = totals.get(side, 0) + (_int_or_none(part.get(key)) or 0)
    return totals


def _share(value: int | None, team_total: int | None) -> float | None:
    """Part d'un joueur dans le total de son équipe (%, 1 décimale) ; None si le total est nul."""
    if not team_total or team_total <= 0:
        return None
    return round((value or 0) / team_total * 100, 1)


# Champ Match-V5 → colonne `MatchParticipant` (entiers)
_DETAIL_INT_FIELDS: dict[str, str] = {
    "doubleKills": "double_kills",
    "tripleKills": "triple_kills",
    "quadraKills": "quadra_kills",
    "pentaKills": "penta_kills",
    "largestMultiKill": "largest_multi_kill",
    "largestKillingSpree": "largest_killing_spree",
    "turretKills": "turret_kills",
    "inhibitorKills": "inhibitor_kills",
    "dragonKills": "dragon_kills",
    "baronKills": "baron_kills",
    "objectivesStolen": "objectives_stolen",
    "totalDamageTaken": "damage_taken",
    "damageSelfMitigated": "damage_mitigated",
    "totalHeal": "total_heal",
    "totalHealsOnTeammates": "heals_on_teammates",
    "timeCCingOthers": "time_ccing_others",
    "totalTimeSpentDead": "time_spent_dead",
    "wardsPlaced": "wards_placed",
    "wardsKilled": "wards_killed",
    "visionWardsBoughtInGame": "control_wards_bought",
}
# Champ Match-V5 → colonne (booléens)
_DETAIL_BOOL_FIELDS: dict[str, str] = {
    "firstBloodKill": "first_blood_kill",
    "gameEndedInSurrender": "surrendered",
}
# Toutes les colonnes de détail (ordre stable)
DETAIL_COLUMNS: tuple[str, ...] = (
    *_DETAIL_INT_FIELDS.values(),
    *_DETAIL_BOOL_FIELDS.values(),
    "damage_share",
    "gold_share",
)


def participant_details(part: dict[str, Any], all_parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Détails d'un participant Match-V5 → colonnes `MatchParticipant` (profil joueur).

    Fonction pure, partagée par `Poller._store_match` et `bootstrap.backfill_match_details`.
    Chaque clé absente ou invalide du JSON donne None (les stats les traitent comme 0).
    `damage_share` / `gold_share` = part du joueur dans le total de son côté (`teamId`),
    None si le côté est inconnu ou si le total de l'équipe est nul.
    """
    details: dict[str, Any] = {column: _int_or_none(part.get(key)) for key, column in _DETAIL_INT_FIELDS.items()}
    for key, column in _DETAIL_BOOL_FIELDS.items():
        details[column] = _bool_or_none(part.get(key))
    side = _team_side_of(part)
    team_damage = _team_totals(all_parts, "totalDamageDealtToChampions").get(side) if side is not None else None
    team_gold = _team_totals(all_parts, "goldEarned").get(side) if side is not None else None
    details["damage_share"] = _share(_int_or_none(part.get("totalDamageDealtToChampions")), team_damage)
    details["gold_share"] = _share(_int_or_none(part.get("goldEarned")), team_gold)
    return details


@dataclass
class _CycleContext:
    """Données partagées par toutes les étapes d'un cycle."""

    now: datetime
    players_by_puuid: dict[str, Player]
    teams_by_id: dict[int, Team]
    unauthorized: bool = False  # clé Riot refusée : on arrête le cycle (loggé une fois)
    unreachable: bool = False  # Riot injoignable : on arrête le cycle (loggé une fois)

    @property
    def aborted(self) -> bool:
        """Cycle à interrompre : inutile d'enchaîner les requêtes (clé refusée ou Riot injoignable)."""
        return self.unauthorized or self.unreachable


# Signature commune des trois étapes par joueur
_Phase = Callable[[Session, Player, Challenge | None, PollReport, _CycleContext], Awaitable[None]]


# --------------------------------------------------------------------------- #
# Calcul des LP gagnés/perdus par partie
# --------------------------------------------------------------------------- #


def last_snapshot(session: Session, player_id: int, queue: Queue) -> RankSnapshot | None:
    """Dernier `RankSnapshot` du joueur pour une file (None si aucun)."""
    statement = (
        select(RankSnapshot)
        .where(RankSnapshot.player_id == player_id, RankSnapshot.queue == queue)
        .order_by(col(RankSnapshot.captured_at).desc(), col(RankSnapshot.id).desc())
    )
    return session.exec(statement).first()


def backfill_lp_changes(session: Session, player: Player) -> int:
    """Renseigne `lp_change` des participations du joueur encore à None.

    Pour chaque partie (hors remake) : `before` = dernier snapshot de la file pris
    avant ou à la fin de la partie, `after` = premier snapshot pris après. Si les
    deux existent et sont classés, `lp_change = after − before`, sauf si une autre
    partie du joueur (même file) s'est terminée entre les deux snapshots : les LP
    seraient alors mélangés → on laisse None (recalculé à chaque cycle, c'est peu
    coûteux). Renvoie le nombre de lignes mises à jour.
    """
    participants = session.exec(
        select(MatchParticipant)
        .where(MatchParticipant.player_id == player.id, MatchParticipant.is_remake == False)  # noqa: E712
        .order_by(col(MatchParticipant.game_start))
    ).all()
    pending = [mp for mp in participants if mp.lp_change is None]
    if not pending:
        return 0

    snapshots = session.exec(
        select(RankSnapshot)
        .where(RankSnapshot.player_id == player.id)
        .order_by(col(RankSnapshot.captured_at), col(RankSnapshot.id))
    ).all()
    snapshots_by_queue: dict[Queue, list[RankSnapshot]] = defaultdict(list)
    for snapshot in snapshots:
        snapshots_by_queue[_queue_of(snapshot.queue)].append(snapshot)
    # Fins de partie par file (pour détecter deux parties dans un même intervalle)
    ends_by_queue: dict[Queue, list[tuple[int | None, datetime]]] = defaultdict(list)
    for mp in participants:
        ends_by_queue[_queue_of(mp.queue)].append((mp.id, _game_end(mp)))

    updated = 0
    for mp in pending:
        queue = _queue_of(mp.queue)
        game_end = _game_end(mp)
        before: RankSnapshot | None = None
        after: RankSnapshot | None = None
        for snapshot in snapshots_by_queue.get(queue, []):
            if as_utc(snapshot.captured_at) <= game_end:
                before = snapshot
            else:
                after = snapshot
                break
        if before is None or after is None:
            continue  # pas encore de snapshot « après » : on réessaiera au prochain cycle
        if before.absolute_lp is None or after.absolute_lp is None:
            continue  # unranked (placements) : différence non définie
        low, high = as_utc(before.captured_at), as_utc(after.captured_at)
        if any(
            other_id != mp.id and low < other_end <= high for other_id, other_end in ends_by_queue[queue]
        ):
            continue  # deux parties dans le même intervalle de polling : indéterminable
        mp.lp_change = after.absolute_lp - before.absolute_lp
        session.add(mp)
        updated += 1
    if updated:
        session.commit()
    return updated


# --------------------------------------------------------------------------- #
# Poller
# --------------------------------------------------------------------------- #


class Poller:
    def __init__(
        self,
        api: RiotAPI,
        bus: EventBus,
        state: AppState,
        settings: Settings | None = None,
    ):
        self.api = api
        self.bus = bus
        self.state = state
        self._settings = settings
        self._lock = asyncio.Lock()
        self._inflight: asyncio.Task[PollReport] | None = None
        # (game_id, player_id) déjà annoncés dans le message de leur duo (début de partie)
        self._live_announced: set[tuple[int, int]] = set()
        # player_id → dernière relecture de l'icône d'invocateur (time.monotonic) ; vide = au 1er cycle
        self._summoner_checked: dict[int, float] = {}

    @property
    def settings(self) -> Settings:
        """Settings injectées (tests) sinon celles en cache, rechargeables à chaud."""
        return self._settings if self._settings is not None else get_settings()

    # ------------------------------------------------------------------ boucle

    async def run_forever(self) -> None:
        """Boucle infinie : un cycle puis `poll_interval_seconds` de pause. Ne crashe jamais."""
        log.info("Poller démarré (intervalle %ss)", self.settings.poll_interval_seconds)
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — la boucle doit survivre à tout
                log.exception("Cycle de polling en échec")
            # Relu à chaque tour : un rechargement du .env change l'intervalle
            await self._wait_for_next_cycle()

    async def _wait_for_next_cycle(self) -> None:
        """Attend `poll_interval_seconds` en détectant les parties en cours toutes les
        `live_poll_seconds` : une partie lancée est annoncée en ~30 s au lieu de 90 s.

        Pas de détection juste avant le cycle complet (il la fait lui-même).
        """
        interval = self.settings.poll_interval_seconds
        live = self.settings.live_poll_seconds
        if live <= 0 or live >= interval:
            await asyncio.sleep(interval)
            return
        end = time.monotonic() + interval
        while True:
            remaining = end - time.monotonic()
            if remaining <= live:
                await asyncio.sleep(max(0.0, remaining))
                return
            await asyncio.sleep(live)
            try:
                await self.poll_live_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — la boucle doit survivre à tout
                log.exception("Détection des parties en cours en échec")

    async def poll_live_once(self, *, wait: bool = False) -> dict[str, Any]:
        """Détection rapide des parties en cours (Spectator-V5 seul, 1 requête par joueur).

        Publie `live_start` / `live_end` comme le cycle complet, sans `poll_done`. Si un cycle
        est déjà en cours, ne fait rien (`skipped`), sauf `wait=True` (diagnostic Admin) qui
        attend la fin du cycle. Renvoie l'état « en partie » de chaque joueur.
        """
        if self._lock.locked() and not wait:
            return {"skipped": True, "checked_at": None, "players": [], "errors": []}
        async with self._lock:
            report = PollReport(started_at=_utcnow())
            results: list[dict[str, Any]] = []
            with session_scope() as session:
                challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
                players = self._load_players(session)
                ctx = _CycleContext(
                    now=_utcnow(),
                    players_by_puuid={p.puuid: p for p in players if p.puuid},
                    teams_by_id={t.id: t for t in session.exec(select(Team)).all() if t.id is not None},
                )
                self._forget_unpolled_live_games(session, players, ctx)
                for player in players:
                    errors_before = len(report.errors)
                    if not ctx.aborted:
                        await self._run_phase("spectator", self._poll_spectator, session, player, challenge, report, ctx)
                    error = report.errors[errors_before] if len(report.errors) > errors_before else None
                    live = self.state.live_games.get(player.id) if player.id is not None else None
                    results.append(
                        {
                            "player_id": player.id,
                            "display_name": player.display_name,
                            "riot_id": player.riot_id,
                            "in_game": live is not None,
                            "champion_name": live.champion_name if live is not None else None,
                            "queue_id": live.queue_id if live is not None else None,
                            "ranked": live is not None and live.queue_id in RANKED_QUEUE_IDS,
                            "game_mode": live.game_mode if live is not None else None,
                            "elapsed_s": live.elapsed_seconds(ctx.now) if live is not None else None,
                            "error": error.split(" : ", 1)[-1] if error else (
                                "cycle interrompu (voir l'erreur précédente)" if ctx.aborted and live is None else None
                            ),
                        }
                    )
            self.state.last_live_check = _utcnow()
        # Toutes les ~30 s : l'annonce « c'est parti » part à l'heure du début, à 30 s près
        await announce_start_if_due(settings=self.settings)
        return {
            "skipped": False,
            "checked_at": self.state.last_live_check.isoformat(),
            "players": results,
            "errors": list(report.errors),
        }

    async def poll_once(self) -> PollReport:
        """Exécute un cycle complet. Si un cycle est déjà en cours, attend son rapport."""
        inflight = self._inflight
        if self._lock.locked() and inflight is not None and not inflight.done():
            log.debug("Cycle déjà en cours : on attend son rapport")
            return await asyncio.shield(inflight)
        async with self._lock:
            task = asyncio.create_task(self._run_cycle(), name="poll-cycle")
            self._inflight = task
            try:
                return await task
            finally:
                if self._inflight is task:
                    self._inflight = None

    # ------------------------------------------------------------------ cycle

    async def _run_cycle(self) -> PollReport:
        # Version Data Dragon rafraîchie avant le cycle (cache 1 h, jamais bloquant) : sans ça, les
        # icônes (avatars, champions, objets) restaient figées sur la version de repli tant
        # qu'aucune partie en cours n'avait été détectée — hors mesure de `duration_s` (Riot seul)
        await ddragon.get_version()
        report = PollReport(started_at=_utcnow())
        started = time.monotonic()
        requests_before = getattr(self.api, "request_count", None)
        self.state.polling = True
        try:
            with session_scope() as session:
                challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
                players = self._load_players(session)
                report.players_polled = len(players)
                ctx = _CycleContext(
                    now=_utcnow(),
                    players_by_puuid={p.puuid: p for p in players if p.puuid},
                    teams_by_id={t.id: t for t in session.exec(select(Team)).all() if t.id is not None},
                )
                self._forget_unpolled_live_games(session, players, ctx)
                # A. rangs, B. parties, C. parties en cours — chaque étape pour tous les joueurs
                for name, phase in self._phases():
                    for player in players:
                        if ctx.aborted:
                            break
                        await self._run_phase(name, phase, session, player, challenge, report, ctx)
        except Exception as exc:  # noqa: BLE001 — ex. base indisponible
            log.exception("Cycle de polling interrompu")
            report.errors.append(f"cycle : {public_error_label(exc)}")
        finally:
            report.duration_s = time.monotonic() - started
            requests_after = getattr(self.api, "request_count", None)
            if isinstance(requests_before, int) and isinstance(requests_after, int):
                report.requests = max(0, requests_after - requests_before)
            self.state.last_poll = report
            self.state.poll_count += 1
            self.state.polling = False
        self.bus.publish("poll_done", report.to_dict())
        try:
            self._auto_finish()
        except Exception:  # noqa: BLE001 — jamais bloquant
            log.exception("Fin automatique du challenge en échec")
        await announce_start_if_due(settings=self.settings)  # « c'est parti » à l'heure du début
        await announce_placements(settings=self.settings)  # duos qui viennent de finir leurs placements
        try:  # course par étapes : départs, monuments conquis, arrivées (avant le palmarès)
            await announce_race(settings=self.settings)
        except Exception:  # noqa: BLE001 — jamais bloquant
            log.exception("Annonces de la course en échec")
        await announce_palmares_if_due(settings=self.settings)  # vainqueurs et trophées, après la fin
        if report.errors:
            log.info("Cycle terminé avec %d erreur(s) en %.2fs", len(report.errors), report.duration_s)
        else:
            log.debug(
                "Cycle terminé : %d joueur(s), %d snapshot(s), %d partie(s), %.2fs",
                report.players_polled,
                report.new_snapshots,
                report.new_matches,
                report.duration_s,
            )
        return report

    def _auto_finish(self) -> bool:
        """Fin programmée passée depuis `AUTO_FINISH_DELAY` : le challenge passe à « terminé ».

        La fin reste celle programmée (les stats sont déjà figées à cette date) ; le délai laisse
        le temps aux derniers résultats Riot d'arriver (période de grâce de 10 min des stats).
        """
        with session_scope() as session:
            challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
            if challenge is None or challenge.status != ChallengeStatus.RUNNING:
                return False
            end = as_utc(challenge.end_at)
            if end is None or _utcnow() < end + AUTO_FINISH_DELAY:
                return False
            challenge.status = ChallengeStatus.FINISHED
            session.add(challenge)
            session.commit()
            session.refresh(challenge)
            from app.api.serializers import challenge_to_dict  # import local : pas de cycle services → api

            payload = challenge_to_dict(challenge)
        log.info("Fin programmée atteinte : challenge terminé automatiquement")
        self.bus.publish("challenge_finished", {"challenge": payload, "automatic": True})
        return True

    async def poll_player(
        self,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext | None = None,
    ) -> None:
        """Les trois étapes pour un seul joueur (rangs → parties → spectator). Ne lève jamais."""
        if ctx is None:
            ctx = self._build_context(session)
        for name, phase in self._phases():
            if ctx.aborted:
                break
            await self._run_phase(name, phase, session, player, challenge, report, ctx)

    def _phases(self) -> list[tuple[str, _Phase]]:
        return [
            ("league", self._poll_league),
            ("matches", self._poll_matches),
            ("spectator", self._poll_spectator),
            ("summoner", self._poll_summoner),
        ]

    def refresh_summoners_soon(self) -> None:
        """L'icône et le niveau de chaque joueur seront relus au prochain cycle (bouton Admin)."""
        self._summoner_checked.clear()

    async def _poll_summoner(
        self,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext,
    ) -> None:
        """Icône d'invocateur et niveau à jour (un joueur peut changer d'icône pendant le challenge)."""
        if player.id is None or not player.puuid:
            return
        checked = self._summoner_checked.get(player.id)
        if checked is not None and time.monotonic() - checked < SUMMONER_REFRESH_INTERVAL_S:
            return
        self._summoner_checked[player.id] = time.monotonic()
        summoner = await self.api.get_summoner_by_puuid(player.puuid)
        changed = False
        if summoner.profile_icon_id is not None and summoner.profile_icon_id != player.profile_icon_id:
            player.profile_icon_id = summoner.profile_icon_id
            changed = True
        if summoner.summoner_level is not None and summoner.summoner_level != player.summoner_level:
            player.summoner_level = summoner.summoner_level
            changed = True
        if changed:
            session.add(player)
            session.commit()
            log.info("Icône / niveau d'invocateur mis à jour : %s", player.display_name)

    async def _run_phase(
        self,
        name: str,
        phase: _Phase,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext,
    ) -> None:
        """Exécute une étape pour un joueur en isolant toute erreur."""
        try:
            await phase(session, player, challenge, report, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            self._record_error(name, player, exc, report, ctx)

    def _record_error(
        self, phase: str, player: Player, exc: Exception, report: PollReport, ctx: _CycleContext
    ) -> None:
        # Le rapport est public (/health, /api/state, SSE) : libellé court, sans détail interne
        report.errors.append(f"{player.display_name} [{phase}] : {public_error_label(exc)}")
        if isinstance(exc, RiotUnauthorized):
            if not ctx.unauthorized:
                log.error("Clé Riot invalide ou expirée — cycle interrompu (%s)", exc)
            ctx.unauthorized = True
        elif isinstance(exc, RiotUnreachable):
            # Chaque requête a déjà épuisé ses retries : on n'enchaîne pas les suivantes
            if not ctx.unreachable:
                log.warning("API Riot injoignable — cycle interrompu (%s)", exc)
            ctx.unreachable = True
        else:
            # Erreurs Riot et réseau : une ligne suffit ; traceback seulement pour l'inattendu
            expected = isinstance(exc, (RiotError, httpx.HTTPError))
            log.warning("Poll %s — %s : %s", phase, player.display_name, exc, exc_info=not expected)

    # ------------------------------------------------------------------ chargement

    def _load_players(self, session: Session) -> list[Player]:
        """Joueurs actifs ET liés (puuid connu), dans l'ordre d'inscription.

        En mode réel, les joueurs créés en mode démo (puuid `demo-…`, identifiants inventés)
        sont ignorés : Riot répondrait 400 à chaque appel. L'Admin propose de les supprimer.
        """
        statement = (
            select(Player)
            .where(Player.active == True, col(Player.puuid).is_not(None), col(Player.puuid) != "")  # noqa: E712
            .order_by(col(Player.id))
        )
        players = list(session.exec(statement).all())
        if not self.settings.demo_mode:
            demo = [p for p in players if (p.puuid or "").startswith(DEMO_PUUID_PREFIX)]
            if demo:
                log.warning(
                    "%d joueur(s) de démo ignoré(s) en mode réel (%s) : supprime-les dans Admin → Joueurs",
                    len(demo),
                    ", ".join(p.display_name for p in demo),
                )
                players = [p for p in players if p not in demo]
        return players

    def _build_context(self, session: Session) -> _CycleContext:
        players = self._load_players(session)
        return _CycleContext(
            now=_utcnow(),
            players_by_puuid={p.puuid: p for p in players if p.puuid},
            teams_by_id={t.id: t for t in session.exec(select(Team)).all() if t.id is not None},
        )

    def _tracked_queues(self, challenge: Challenge | None) -> list[Queue]:
        queues = [Queue.SOLO]
        if (challenge is not None and challenge.track_flex) or self.settings.track_flex:
            queues.append(Queue.FLEX)
        return queues

    def _team_of(self, player: Player, ctx: _CycleContext) -> Team | None:
        return ctx.teams_by_id.get(player.team_id) if player.team_id is not None else None

    def _forget_unpolled_live_games(
        self, session: Session, players: list[Player], ctx: _CycleContext
    ) -> None:
        """Retire de `live_games` les joueurs désactivés/déliés/supprimés depuis le dernier cycle."""
        polled_ids = {p.id for p in players}
        for player_id in [pid for pid in self.state.live_games if pid not in polled_ids]:
            live = self.state.live_games.pop(player_id)
            player = session.get(Player, player_id)
            self._publish_live_end(player, player_id, live, ctx)

    # ------------------------------------------------------------------ A. League-V4

    async def _poll_league(
        self,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext,
    ) -> None:
        entries = await self.api.get_league_entries_by_puuid(player.puuid)
        by_type = {entry.queue_type: entry for entry in entries}
        for queue in self._tracked_queues(challenge):
            previous = last_snapshot(session, player.id, queue)
            snapshot = self._build_snapshot(player, queue, by_type.get(QUEUE_TYPES[queue]), previous)
            if snapshot is None:
                continue
            session.add(snapshot)
            session.commit()
            session.refresh(snapshot)
            report.new_snapshots += 1
            previous_abs = previous.absolute_lp if previous is not None else None
            delta = (
                snapshot.absolute_lp - previous_abs
                if snapshot.absolute_lp is not None and previous_abs is not None
                else None
            )
            self.bus.publish(
                "rank_changed",
                {
                    "player_id": player.id,
                    "display_name": player.display_name,
                    "team_id": player.team_id,
                    "queue": queue.value,
                    "tier": snapshot.tier,
                    "rank": snapshot.rank,
                    "lp": snapshot.lp,
                    "wins": snapshot.wins,
                    "losses": snapshot.losses,
                    "absolute_lp": snapshot.absolute_lp,
                    "previous_absolute_lp": previous_abs,
                    "delta": delta,
                    "captured_at": as_utc(snapshot.captured_at).isoformat(),
                },
            )

    @staticmethod
    def _build_snapshot(
        player: Player,
        queue: Queue,
        entry: LeagueEntryDTO | None,
        previous: RankSnapshot | None,
    ) -> RankSnapshot | None:
        """Nouveau snapshot si le rang a changé (ou premier snapshot de référence), sinon None."""
        if entry is None:
            # Unranked : un seul snapshot « tier None », tant que le joueur reste unranked
            if previous is not None and previous.tier is None:
                return None
            return RankSnapshot(
                player_id=player.id,
                queue=queue,
                tier=None,
                rank=None,
                lp=0,
                wins=0,
                losses=0,
                hot_streak=False,
                absolute_lp=None,
                captured_at=_utcnow(),
            )
        tier = (entry.tier or "").upper() or None
        rank = None if (tier in APEX_TIERS or not entry.rank) else entry.rank.upper()
        lp = int(entry.league_points or 0)
        wins, losses = int(entry.wins or 0), int(entry.losses or 0)
        if previous is not None and (previous.tier, previous.rank, previous.lp, previous.wins, previous.losses) == (
            tier,
            rank,
            lp,
            wins,
            losses,
        ):
            return None
        return RankSnapshot(
            player_id=player.id,
            queue=queue,
            tier=tier,
            rank=rank,
            lp=lp,
            wins=wins,
            losses=losses,
            hot_streak=bool(entry.hot_streak),
            absolute_lp=absolute_lp(tier, rank, lp),
            captured_at=_utcnow(),
        )

    # ------------------------------------------------------------------ B. Match-V5

    async def _poll_matches(
        self,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext,
    ) -> None:
        # Les parties ne sont stockées que pendant le challenge (`running`), et encore 30 min après
        # sa fin (Match-V5 publie parfois une partie quelques minutes après la fin réelle)
        if not self._stores_matches(challenge):
            return
        start_at = as_utc(challenge.start_at)
        if start_at is None:
            return
        start_time = int(start_at.timestamp())

        match_ids: list[str] = []
        for queue in self._tracked_queues(challenge):
            fetched = await self._fetch_match_ids(session, player, QUEUE_IDS[queue], start_time)
            match_ids.extend(match_id for match_id in fetched if match_id not in match_ids)

        # Le statut peut avoir changé pendant le cycle (reset / fin) : on relit la base
        # avant d'écrire, pour ne pas réinsérer des parties juste purgées.
        session.expire(challenge)
        if not self._stores_matches(challenge):
            return

        recorded: list[tuple[Player, MatchParticipant]] = []
        if match_ids:
            existing = set(
                session.exec(select(Match.match_id).where(col(Match.match_id).in_(match_ids))).all()
            )
            # Les IDs arrivent du plus récent au plus ancien : on insère dans l'ordre chronologique
            for match_id in reversed([m for m in match_ids if m not in existing]):
                try:
                    raw = await self.api.get_match(match_id)
                except RiotNotFound:
                    log.warning("Partie %s introuvable (Match-V5) : ignorée", match_id)
                    continue
                recorded.extend(self._store_match(session, match_id, raw, report, ctx))

        # LP par partie : pour ce joueur et pour tout autre joueur du challenge présent dans les parties
        touched: dict[int, Player] = {player.id: player}
        touched.update({p.id: p for p, _ in recorded})
        # Double LP (Aegis of Valor) : jugé dès que les LP de la victoire sont connus
        doubled: list[tuple[Player, MatchParticipant, float | None]] = []
        for touched_player in touched.values():
            backfill_lp_changes(session, touched_player)
            doubled.extend((touched_player, game, usual) for game, usual in assess_double_lp(session, touched_player))
        # Format « course » : la partie compte-t-elle (en duo, dans une étape, dans le quota) ?
        race_flags = self._race_flags(
            session, challenge, [game for _p, game, _u in doubled] + [part for _p, part in recorded]
        )
        # Seules les victoires qui comptent (dans la fenêtre, dans le quota) perdent leur bonus
        counted_doubles: list[DoubleLpNotice] = []
        for doubled_player, game, usual in doubled:
            if race_flags is not None:
                if not (race_flags.get((doubled_player.id, game.match_id)) or {}).get("counted"):
                    continue
            else:
                _number, over_quota, outside = self._quota_position(session, doubled_player, game, challenge, ctx)
                if over_quota or outside:
                    continue
            self._publish_double_lp(doubled_player, game)
            counted_doubles.append(
                DoubleLpNotice(
                    player=doubled_player, team=self._team_of(doubled_player, ctx), participant=game, usual_gain=usual
                )
            )

        notices: list[MatchNotice] = []
        discord = self._discord_enabled()
        for participant_player, participant in recorded:
            race_flag = race_flags.get((participant_player.id, participant.match_id)) if race_flags is not None else None
            if race_flags is not None:
                # Course : le quota est par duo et par étape (drapeaux), pas par joueur et par jour
                day_number, over_quota, outside = None, False, False
            else:
                day_number, over_quota, outside = self._quota_position(
                    session, participant_player, participant, challenge, ctx
                )
            self._publish_match(
                participant_player,
                participant,
                day_number=day_number,
                over_quota=over_quota,
                outside_window=outside,
                race=race_flag,
            )
            if not discord or participant.is_remake or ctx.now - _game_end(participant) > NOTIFY_MAX_AGE:
                continue
            notices.append(
                self._match_notice(
                    session,
                    participant_player,
                    participant,
                    challenge,
                    ctx,
                    day_number=day_number,
                    over_quota=over_quota,
                    outside_window=outside,
                    race=race_flag,
                )
            )
        # Un message par joueur, ou un seul pour les deux joueurs d'un duo dans la même partie
        for group in group_match_notices(notices):
            choice = await gifs.find_gif(bool(group[0].participant.win), settings=self.settings)
            content, embeds = build_match_message(group, gif=choice.url if choice else None, settings=self.settings)
            await self._notify(content, embeds)
            # Le double LP figure sur la carte du résultat : pas de second message
            self._mark_double_lp_announced(
                session,
                [n.participant for n in group if lp_bonus(n.participant) and n.counts],
            )
        # Double LP repéré après l'annonce du résultat (LP connus plus tard, ou jugé quand le joueur a
        # eu assez de victoires pour comparer) : un message récapitulatif, quel que soit l'âge de la partie
        await self._announce_double_lps(
            session, [n for n in counted_doubles if n.participant.double_lp_announced_at is None]
        )

    def _race_flags(
        self, session: Session, challenge: Challenge | None, participants: list[MatchParticipant]
    ) -> dict[tuple[int, str], dict[str, Any]] | None:
        """Format « course » : drapeaux de chaque participation (compte, sinon pourquoi). None en
        format classique, ou si le calcul échoue (on retombe alors sur les règles classiques)."""
        if challenge is None or not race_engine.is_race(challenge):
            return None
        if not participants:
            return {}
        try:
            state = race_engine.load_race(session, challenge, now=_utcnow())
            players = {p.id: p for p in session.exec(select(Player)).all() if p.id is not None}
            return race_game_flags(state, participants, players, rows_by_match(session, participants))
        except Exception:  # noqa: BLE001 — jamais bloquant pour le suivi des parties
            log.warning("Course : impossible de savoir si les parties comptent", exc_info=True)
            return None

    def _publish_double_lp(self, player: Player, participant: MatchParticipant) -> None:
        self.bus.publish(
            "double_lp",
            {
                "match_id": participant.match_id,
                "player_id": player.id,
                "display_name": player.display_name,
                "team_id": player.team_id,
                "champion_name": participant.champion_name,
                "lp_change": participant.lp_change,
                "lp_bonus": lp_bonus(participant),
            },
        )

    @staticmethod
    def _mark_double_lp_announced(session: Session, participants: list[MatchParticipant]) -> None:
        if not participants:
            return
        for participant in participants:
            participant.double_lp_announced_at = _utcnow()
            session.add(participant)
        session.commit()

    async def _announce_double_lps(self, session: Session, notices: list[DoubleLpNotice]) -> None:
        """Message Discord des double LP repérés après coup (une fois chacun, 10 par message au plus)."""
        if not notices or not self._discord_enabled():
            return
        for index in range(0, len(notices), MAX_EMBEDS):
            chunk = notices[index : index + MAX_EMBEDS]
            content, embeds = build_double_lp_message(chunk, settings=self.settings)
            await self._notify(content, embeds)
            self._mark_double_lp_announced(session, [n.participant for n in chunk])

    def _match_notice(
        self,
        session: Session,
        player: Player,
        participant: MatchParticipant,
        challenge: Challenge | None,
        ctx: _CycleContext,
        *,
        day_number: int | None,
        over_quota: bool,
        outside_window: bool,
        race: dict[str, Any] | None = None,
    ) -> MatchNotice:
        """Tout ce qu'il faut pour annoncer une partie : rang actuel, stats du match, quota du jour."""
        snapshot = last_snapshot(session, player.id, _queue_of(participant.queue)) if player.id is not None else None
        highlights = None
        match = session.get(Match, participant.match_id)
        if match is not None:
            try:
                highlights = player_highlights(match, player)
            except Exception:  # noqa: BLE001 — la carte Discord se contente alors des stats de base
                log.debug("Statistiques de %s indisponibles pour Discord", participant.match_id, exc_info=True)
        return MatchNotice(
            player=player,
            team=self._team_of(player, ctx),
            participant=participant,
            lp_change=participant.lp_change,
            rank_label=format_rank(snapshot.tier, snapshot.rank, snapshot.lp) if snapshot is not None else None,
            highlights=highlights,
            day_number=day_number,
            day_limit=self._day_limit(session, player, participant, challenge, ctx) if day_number else None,
            over_quota=over_quota,
            outside_window=outside_window,
            race=race,
        )

    def _day_limit(
        self,
        session: Session,
        player: Player,
        participant: MatchParticipant,
        challenge: Challenge | None,
        ctx: _CycleContext,
    ) -> int | None:
        """Parties comptées le jour de la partie : quota quotidien + joker du duo activé avant sa fin."""
        if challenge is None:
            return None
        limit = int(challenge.games_per_day or 0)
        team = self._team_of(player, ctx)
        if team is None or team.id is None:
            return limit
        ended = _game_end(participant)
        day = day_key(ended, self.settings.tz)
        for joker in session.exec(select(Joker).where(Joker.team_id == team.id, Joker.day == day)).all():
            activated = as_utc(joker.activated_at)
            if activated is not None and activated <= ended:
                limit += int(joker.extra_games)
        return limit

    @staticmethod
    def _stores_matches(challenge: Challenge | None) -> bool:
        if challenge is None:
            return False
        if challenge.status == ChallengeStatus.RUNNING:
            return True
        end = as_utc(challenge.end_at)
        return (
            challenge.status == ChallengeStatus.FINISHED
            and end is not None
            and _utcnow() <= end + LATE_MATCHES_AFTER_END
        )

    def _quota_position(
        self,
        session: Session,
        player: Player,
        participant: MatchParticipant,
        challenge: Challenge | None,
        ctx: _CycleContext,
    ) -> tuple[int | None, bool, bool]:
        """(numéro de la partie dans la journée, hors quota ?, hors fenêtre ?) — même règle que les stats.

        Joker du duo pris en compte. Remake : (None, False, False). Partie terminée avant le début
        ou après la fin du duo : (None, False, True).
        """
        if participant.is_remake or challenge is None:
            return None, False, False
        team = self._team_of(player, ctx)
        start = as_utc(team.window_start if team is not None and team.window_start else challenge.start_at)
        end = as_utc(team.window_end if team is not None and team.window_end else challenge.end_at)
        ended = _game_end(participant)
        if (start is not None and ended < start) or (end is not None and ended > end):
            return None, False, True
        tz = self.settings.tz
        games = [
            mp
            for mp in session.exec(
                select(MatchParticipant).where(
                    MatchParticipant.player_id == player.id,
                    MatchParticipant.is_remake == False,  # noqa: E712
                    MatchParticipant.queue == participant.queue,
                )
            ).all()
            if (start is None or _game_end(mp) >= start) and (end is None or _game_end(mp) <= end)
        ]
        jokers: dict = {}
        if team is not None and team.id is not None:
            for joker in session.exec(select(Joker).where(Joker.team_id == team.id)).all():
                activated = as_utc(joker.activated_at)
                if activated is not None:
                    jokers[joker.day] = (activated, int(joker.extra_games))
        _counted, over = split_daily_quota(games, tz, int(challenge.games_per_day or 0), jokers)
        day = day_key(ended, tz)
        same_day = sorted((mp for mp in games if day_key(_game_end(mp), tz) == day), key=_game_end)
        number = next((i for i, mp in enumerate(same_day, start=1) if mp.match_id == participant.match_id), None)
        return number, any(mp.match_id == participant.match_id for mp in over), False

    async def _fetch_match_ids(
        self, session: Session, player: Player, queue_id: int, start_time: int
    ) -> list[str]:
        """IDs Match-V5 depuis `start_time`, en paginant tant que tout est inconnu.

        Après une coupure du serveur, un joueur peut avoir plus de `MATCH_IDS_COUNT`
        parties non enregistrées : on avance par pages (`start`) jusqu'à retrouver un
        ID déjà en base, une page incomplète, ou `MATCH_IDS_MAX_PAGES`.
        """
        ids: list[str] = []
        for page in range(MATCH_IDS_MAX_PAGES):
            fetched = await self.api.get_match_ids_by_puuid(
                player.puuid, queue_id, start_time=start_time, count=MATCH_IDS_COUNT, start=page * MATCH_IDS_COUNT
            )
            ids.extend(match_id for match_id in fetched if match_id not in ids)
            if len(fetched) < MATCH_IDS_COUNT:
                break
            known = session.exec(select(Match.match_id).where(col(Match.match_id).in_(fetched))).first()
            if known is not None:
                break  # la page contient déjà une partie connue : les suivantes le sont aussi
        return ids

    def _store_match(
        self,
        session: Session,
        match_id: str,
        raw: dict[str, Any],
        report: PollReport,
        ctx: _CycleContext,
    ) -> list[tuple[Player, MatchParticipant]]:
        """Insère `Match` + une `MatchParticipant` par joueur du challenge présent dans la partie."""
        info = raw.get("info") if isinstance(raw, dict) else None
        if not isinstance(info, dict):
            log.warning("Partie %s : JSON Match-V5 sans `info`, ignorée", match_id)
            return []
        if session.get(Match, match_id) is not None:
            return []  # insérée entre-temps (ex. appel direct à poll_player)

        game_start_ms = int(info.get("gameStartTimestamp") or info.get("gameCreation") or 0)
        game_start = datetime.fromtimestamp(game_start_ms / 1000, tz=timezone.utc)
        duration = int(info.get("gameDuration") or 0)
        # Règle Riot : millisecondes si `gameEndTimestamp` est absent (parties < patch 11.20), sinon secondes
        if "gameEndTimestamp" not in info or duration > DURATION_MS_THRESHOLD:
            duration //= 1000
        game_end_ms = int(info.get("gameEndTimestamp") or 0)
        game_end = (
            datetime.fromtimestamp(game_end_ms / 1000, tz=timezone.utc)
            if game_end_ms > 0
            else game_start + timedelta(seconds=duration)
        )
        queue_id = int(info.get("queueId") or 0)
        queue = QUEUE_BY_ID.get(queue_id, Queue.SOLO)

        session.add(
            Match(
                match_id=match_id,
                queue_id=queue_id,
                game_start=game_start,
                game_end=game_end,
                game_duration=duration,
                raw_json=json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
            )
        )
        rows: list[tuple[Player, MatchParticipant]] = []
        all_parts = [part for part in info.get("participants") or [] if isinstance(part, dict)]
        is_remake = is_remake_game(duration, all_parts)
        team_kills = _team_kills(all_parts)
        for part in all_parts:
            participant_player = ctx.players_by_puuid.get(part.get("puuid") or "")
            if participant_player is None:
                continue
            if self._participant_exists(session, match_id, participant_player.id):
                continue
            champion_id = part.get("championId")
            kills = int(part.get("kills") or 0)
            assists = int(part.get("assists") or 0)
            side = _team_side_of(part)
            champ_level = part.get("champLevel")
            participant = MatchParticipant(
                match_id=match_id,
                player_id=participant_player.id,
                queue=queue,
                game_start=game_start,
                game_end=game_end,
                game_duration=duration,
                is_remake=is_remake,
                champion_name=part.get("championName") or f"Champion {champion_id}",
                champion_id=int(champion_id) if champion_id is not None else None,
                position=part.get("teamPosition") or None,
                team_side=side,
                win=bool(part.get("win")),
                kills=kills,
                deaths=int(part.get("deaths") or 0),
                assists=assists,
                cs=int(part.get("totalMinionsKilled") or 0) + int(part.get("neutralMinionsKilled") or 0),
                gold=int(part.get("goldEarned") or 0),
                damage_to_champions=int(part.get("totalDamageDealtToChampions") or 0),
                vision_score=int(part.get("visionScore") or 0),
                lp_change=None,
                items=_items_json(part),
                spells=_spells_of(part),
                champ_level=int(champ_level) if isinstance(champ_level, int) and not isinstance(champ_level, bool) else None,
                kill_participation=_kill_participation(kills, assists, team_kills.get(side) if side is not None else None),
                **participant_details(part, all_parts),
            )
            session.add(participant)
            rows.append((participant_player, participant))
        session.commit()
        report.new_matches += 1
        return rows

    @staticmethod
    def _participant_exists(session: Session, match_id: str, player_id: int) -> bool:
        statement = select(MatchParticipant.id).where(
            MatchParticipant.match_id == match_id, MatchParticipant.player_id == player_id
        )
        return session.exec(statement).first() is not None

    def _publish_match(
        self,
        player: Player,
        participant: MatchParticipant,
        *,
        day_number: int | None = None,
        over_quota: bool = False,
        outside_window: bool = False,
        race: dict[str, Any] | None = None,
    ) -> None:
        self.bus.publish(
            "match_recorded",
            {
                "match_id": participant.match_id,
                "player_id": player.id,
                "display_name": player.display_name,
                "team_id": player.team_id,
                "queue": _queue_of(participant.queue).value,
                "champion_name": participant.champion_name,
                "champion_id": participant.champion_id,
                "position": participant.position,
                "win": participant.win,
                "kills": participant.kills,
                "deaths": participant.deaths,
                "assists": participant.assists,
                "lp_change": participant.lp_change,
                "game_start": as_utc(participant.game_start).isoformat(),
                "game_end": _game_end(participant).isoformat(),
                "game_duration": participant.game_duration,
                "is_remake": participant.is_remake,
                "surrendered": bool(participant.surrendered),
                # Quota quotidien : numéro de la partie dans la journée, et si elle ne compte pas
                "day_game_number": day_number,
                "over_quota": over_quota,
                "outside_window": outside_window,
                # Format « course » : compte pour la course, et sinon pourquoi (None en classique)
                "race": race,
            },
        )

    # ------------------------------------------------------------------ C. Spectator-V5

    async def _poll_spectator(
        self,
        session: Session,
        player: Player,
        challenge: Challenge | None,
        report: PollReport,
        ctx: _CycleContext,
    ) -> None:
        try:
            game = await self.api.get_active_game(player.puuid)
        except RiotNotFound:
            game = None  # 404 = pas en partie
        current = self.state.live_games.get(player.id)

        if game is None:
            if current is not None:
                self.state.live_games.pop(player.id, None)
                self._publish_live_end(player, player.id, current, ctx)
            return

        if current is not None and current.game_id == game.game_id:
            # Même partie : Spectator renvoie gameStartTime = 0 pendant le chargement, on complète
            known_start = as_utc(game.game_start)
            changed = False
            if current.game_start.timestamp() <= 0 and known_start is not None and known_start.timestamp() > 0:
                current.game_start = known_start
                changed = True
            if current.board is None and game.participants:
                current.board = self._shared_board(game.game_id) or await self._prepare_board(game)
                changed = True
            if changed:
                self.bus.publish("live_update", {"player_id": player.id, "game_id": game.game_id})
            return
        if current is not None:
            # Nouvelle partie sans avoir vu la fin de la précédente
            self._publish_live_end(player, player.id, current, ctx)

        champion_name = game.champion_name or await self._champion_name(game.champion_id)
        game_start = as_utc(game.game_start) or datetime.fromtimestamp(0, tz=timezone.utc)
        # Tableau de la partie : partagé avec un autre joueur du challenge déjà vu dans cette partie
        board = self._shared_board(game.game_id) or (await self._prepare_board(game) if game.participants else None)
        live = LiveGameState(
            player_id=player.id,
            game_id=game.game_id,
            champion_id=game.champion_id,
            champion_name=champion_name,
            queue_id=game.queue_id,
            game_mode=game.game_mode,
            game_start=game_start,
            detected_at=ctx.now,
            board=board,
        )
        self.state.live_games[player.id] = live
        ranked = game.queue_id in RANKED_QUEUE_IDS
        self.bus.publish(
            "live_start",
            {
                "player_id": player.id,
                "display_name": player.display_name,
                "team_id": player.team_id,
                "champion_name": champion_name,
                "champion_id": game.champion_id,
                "game_id": game.game_id,
                "queue_id": game.queue_id,
                "game_mode": game.game_mode,
                "game_start": game_start.isoformat(),
                "detected_at": ctx.now.isoformat(),
                "ranked": ranked,
            },
        )
        if ranked and self._discord_enabled():
            await self._notify_live(session, player, game, champion_name, ctx)

    async def _notify_live(
        self, session: Session, player: Player, game: Any, champion_name: str, ctx: _CycleContext
    ) -> None:
        """Annonce Discord d'un début de partie classée ; un seul message si le duo joue ensemble."""
        key = (int(game.game_id), int(player.id or 0))
        if key in self._live_announced:
            self._live_announced.discard(key)  # déjà annoncé avec son coéquipier
            return
        team = self._team_of(player, ctx)
        entries = [self._live_notice(session, player, team, champion_name, game.queue_id)]
        champions = getattr(game, "champions_by_puuid", None) or {}
        # Côté de chaque joueur (Spectator) : un duo dans la même partie mais en face n'est pas « en duo »
        participants = {p.puuid: p for p in getattr(game, "participants", None) or [] if p.puuid}
        if team is not None and champions:
            for mate in ctx.players_by_puuid.values():
                if mate.id == player.id or mate.team_id != player.team_id or mate.puuid not in champions:
                    continue
                mine, theirs = participants.get(player.puuid or ""), participants.get(mate.puuid or "")
                if mine is not None and theirs is not None and mine.team_id != theirs.team_id:
                    continue  # adversaires : chacun son annonce
                current = self.state.live_games.get(mate.id) if mate.id is not None else None
                if current is not None and current.game_id == game.game_id:
                    continue  # coéquipier déjà annoncé (cycle précédent)
                mate_champion = (theirs.champion_name if theirs is not None else None) or await self._champion_name(
                    champions[mate.puuid]
                )
                entries.append(self._live_notice(session, mate, team, mate_champion, game.queue_id))
                if len(self._live_announced) > 200:
                    self._live_announced.clear()
                self._live_announced.add((int(game.game_id), int(mate.id or 0)))
        content, embeds = build_live_message(entries, settings=self.settings, now=ctx.now)
        await self._notify(content, embeds)

    @staticmethod
    def _live_notice(
        session: Session, player: Player, team: Team | None, champion_name: str, queue_id: int | None
    ) -> LiveNotice:
        queue = QUEUE_BY_ID.get(int(queue_id or 0), Queue.SOLO)
        snapshot = last_snapshot(session, player.id, queue) if player.id is not None else None
        return LiveNotice(
            player=player,
            team=team,
            champion_name=champion_name,
            queue_id=queue_id,
            rank_label=format_rank(snapshot.tier, snapshot.rank, snapshot.lp) if snapshot is not None else None,
        )

    def _shared_board(self, game_id: int) -> ActiveGameDTO | None:
        """Tableau déjà connu de la partie `game_id` (coéquipier ou adversaire du challenge)."""
        return next(
            (live.board for live in self.state.live_games.values() if live.game_id == game_id and live.board is not None),
            None,
        )

    @staticmethod
    async def _prepare_board(game: ActiveGameDTO) -> ActiveGameDTO:
        """Noms des champions joués et bannis (Data Dragon, en cache) ; jamais d'exception."""
        names: dict[int, str | None] = {}

        async def name_of(champion_id: int) -> str | None:
            if champion_id not in names:
                try:
                    names[champion_id] = await ddragon.champion_name_from_id(champion_id)
                except Exception:  # noqa: BLE001 — l'icône manquera, le tableau reste affiché
                    names[champion_id] = None
            return names[champion_id]

        for participant in game.participants:
            if not participant.champion_name and participant.champion_id:
                participant.champion_name = await name_of(participant.champion_id)
        for ban in game.bans:
            if not ban.champion_name and ban.champion_id:
                ban.champion_name = await name_of(ban.champion_id)
        return game

    @staticmethod
    async def _champion_name(champion_id: int) -> str:
        """Nom du champion via Data Dragon, sinon libellé générique."""
        try:
            name = await ddragon.champion_name_from_id(champion_id)
        except Exception:  # noqa: BLE001 — Data Dragon n'est jamais bloquant
            name = None
        return name or f"Champion {champion_id}"

    def _publish_live_end(
        self, player: Player | None, player_id: int, live: LiveGameState, ctx: _CycleContext
    ) -> None:
        self.bus.publish(
            "live_end",
            {
                "player_id": player_id,
                "display_name": player.display_name if player is not None else f"Joueur {player_id}",
                "team_id": player.team_id if player is not None else None,
                "game_id": live.game_id,
                "champion_name": live.champion_name,
                "queue_id": live.queue_id,
                "ranked": live.queue_id in RANKED_QUEUE_IDS,
                "duration_s": live.elapsed_seconds(ctx.now),
            },
        )

    # ------------------------------------------------------------------ Discord

    def _discord_enabled(self) -> bool:
        """Webhook configuré : sinon inutile de préparer les messages (requêtes, GIF)."""
        return bool((self.settings.discord_webhook_url or "").strip())

    async def _notify(self, content: str, embeds: list[dict[str, Any]] | None = None) -> None:
        """Envoi Discord sans jamais propager d'erreur (no-op si webhook non configuré)."""
        try:
            await send_discord(content, embeds=embeds, settings=self._settings)
        except Exception as exc:  # noqa: BLE001 — déjà géré dans send_discord, ceinture et bretelles
            log.warning("Notification Discord impossible : %s", exc)
