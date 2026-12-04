"""Annonces Discord de la course par étapes (format « race ») : départ d'étape, monument conquis,
arrivée d'étape (`docs/v2-course.md` §8).

Le poller appelle `announce_race` à la fin de chaque cycle. Chaque annonce part une seule fois
(dates `Stage.start_announced_at`, `monument_announced_at`, `end_announced_at`), rôle mentionné :

- **départ** à `starts_at` (rattrapage jusqu'à 3 h après, sinon abandonnée), challenge démarré :
  ville, horaire, mission (tirée au sort à ce moment si besoin), monument et sa quête, barème ;
- **monument conquis** dès qu'il est détecté pendant l'étape : duo, ville, partie, points ;
- **arrivée** à `ends_at + 30 min` (étape définitive ; abandonnée au-delà de 24 h) : podium de
  l'étape, missions réussies, monument, classement général, prochaine ville.

Sans webhook Discord rien n'est envoyé ni marqué (les annonces restent à faire). Un envoi refusé
est retenté au cycle suivant. Jamais d'exception : le suivi des parties passe avant.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import col, select

from app.config import Settings, get_settings
from app.db.models import Challenge, ChallengeStatus, Stage, utcnow
from app.db.session import as_utc, session_scope
from app.events import bus
from app.services import notifications, race
from app.services.portal import share_link
from app.services.race import RaceState, StageOutcome
from app.services.stats import fr_day_label

log = logging.getLogger(__name__)

START_MAX_DELAY = timedelta(hours=3)
END_MAX_DELAY = timedelta(hours=24)
MEDALS = ("🥇", "🥈", "🥉")
COLOR_START = 0x3498DB
COLOR_MONUMENT = 0x9B59B6
# Discord refuse un message dont les cartes dépassent 6000 caractères au total
EMBEDS_TOTAL_LIMIT = 5800
_lock = asyncio.Lock()


# --------------------------------------------------------------------------- #
# Mise en forme
# --------------------------------------------------------------------------- #


def _local(value: datetime | None, settings: Settings, fmt: str) -> str:
    aware = as_utc(value)
    return aware.astimezone(settings.tz).strftime(fmt) if aware is not None else "?"


def _day(value: datetime | None, settings: Settings) -> str:
    aware = as_utc(value)
    return fr_day_label(aware.astimezone(settings.tz).strftime("%Y-%m-%d")) if aware is not None else "?"


def _schedule(stage: Stage, settings: Settings) -> str:
    """« ven. 11 déc. · 18:00 → 00:00 »."""
    return f"{_day(stage.starts_at, settings)} · {_local(stage.starts_at, settings, '%H:%M')} → {_local(stage.ends_at, settings, '%H:%M')}"


def _points(value: int) -> str:
    return f"{value} pt" + ("s" if abs(value) > 1 else "")


def _place(number: int) -> str:
    return "1er" if number == 1 else f"{number}e"


def scale_line(state: RaceState) -> str:
    """« 1er 10 · 2e 7 · 3e 5 … · mission +3 · monument +10 »."""
    places = " · ".join(f"{_place(i)} {p}" for i, p in enumerate(state.places, start=1)) or "—"
    challenge = state.challenge
    return f"{places} · mission +{int(challenge.mission_points or 0)} · monument +{int(challenge.monument_points or 0)}"


def _members(state: RaceState, team_id: int) -> str:
    team = state.teams.get(team_id)
    return " & ".join(p.display_name for p in team.players) if team is not None and team.players else ""


def _team_color(state: RaceState, team_id: int | None, fallback: int) -> int:
    team = state.teams.get(team_id) if team_id is not None else None
    color = (team.color if team is not None else "") or ""
    digits = color.lstrip("#")
    try:
        return int(digits, 16) if len(digits) == 6 else fallback
    except ValueError:
        return fallback


def standings_lines(state: RaceState, limit: int = 10) -> list[str]:
    lines = []
    for standing in state.standings[:limit]:
        medal = MEDALS[standing.position - 1] if standing.position <= len(MEDALS) else f"{standing.position}."
        won = f" · {standing.stages_won} étape" + ("s" if standing.stages_won > 1 else "") if standing.stages_won else ""
        lines.append(f"{medal} **{standing.team.name}** — {_points(standing.points)}{won} · {notifications.format_lp_delta(standing.lp)}")
    if len(state.standings) > limit:
        lines.append(f"… et {len(state.standings) - limit} autre(s)")
    return lines


def _embed_size(embed: Mapping[str, Any]) -> int:
    size = len(str(embed.get("title") or "")) + len(str(embed.get("description") or ""))
    size += len(str((embed.get("footer") or {}).get("text") or ""))
    return size + sum(len(str(f.get("name") or "")) + len(str(f.get("value") or "")) for f in embed.get("fields") or [])


def fit_embeds(embeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cartes dans les limites Discord : champs et textes tronqués (`clamp_embed`), total des cartes
    ≤ `EMBEDS_TOTAL_LIMIT` (les lignes de fin des textes les plus longs sautent)."""
    cards = [notifications.clamp_embed(embed) for embed in embeds[: notifications.MAX_EMBEDS]]
    while sum(_embed_size(card) for card in cards) > EMBEDS_TOTAL_LIMIT:
        # Texte le plus long (description ou valeur de champ) : on retire sa dernière ligne
        candidates: list[tuple[int, dict[str, Any], str]] = []
        for card in cards:
            if isinstance(card.get("description"), str):
                candidates.append((len(card["description"]), card, "description"))
            for field in card.get("fields") or []:
                candidates.append((len(str(field.get("value") or "")), field, "value"))
        size, holder, key = max(candidates, key=lambda c: c[0], default=(0, {}, ""))
        if size <= 40:  # plus rien de long : les derniers champs sautent
            card = next((c for c in reversed(cards) if c.get("fields")), None)
            if card is None:
                break
            card["fields"].pop()
            continue
        lines = str(holder[key]).split("\n")
        if len(lines) > 2:
            holder[key] = "\n".join(lines[:-2] + ["…"])
        else:
            holder[key] = notifications.truncate(str(holder[key]), max(1, size // 2))
    return cards


def _base_embed(title: str, description: str, color: int, settings: Settings) -> dict[str, Any]:
    return {
        "title": title,
        "url": share_link("/dashboard", settings),
        "description": description,
        "color": color,
        "fields": [],
        "footer": {"text": notifications.FOOTER_TEXT},
        "timestamp": utcnow().isoformat(),
    }


def build_stage_start(
    state: RaceState, outcome: StageOutcome, *, settings: Settings | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """Départ d'une étape : ville, horaire, mission, monument et quête, barème (+ duos à l'étape 1)."""
    settings = settings if settings is not None else get_settings()
    stage = outcome.stage
    challenge = state.challenge
    total = len(state.stages)
    landmark = f" · {stage.landmark}" if stage.landmark else ""
    if outcome.number == 1:
        content = f"🚀 **{challenge.name}** : la course commence ! Étape 1 · **{stage.city}**{landmark}, départ maintenant."
    else:
        content = f"🏁 **Étape {outcome.number} · {stage.city}**{landmark} : c'est parti, départ maintenant !"
    limit = int(challenge.games_per_day or 0)
    lines = [f"🕕 **{_schedule(stage, settings)}**"]
    if limit > 0:
        lines.append(f"🎮 Les **{limit} premières parties** de chaque duo comptent, à deux dans la même équipe en Solo/Duo.")
    else:
        lines.append("🎮 Toutes les parties à deux dans la même équipe en Solo/Duo comptent.")
    embed = _base_embed(f"🏁 Étape {outcome.number}/{total} · {stage.city}{landmark}", "\n".join(lines), COLOR_START, settings)
    mission = outcome.mission
    mission_points = int(challenge.mission_points or 0)
    embed["fields"].append(
        {
            "name": f"✉️ Mission du soir (+{_points(mission_points)})",
            "value": f"**{mission.title}** — {mission.description}" if mission is not None else "Pas de mission ce soir.",
            "inline": False,
        }
    )
    if outcome.monument is not None:
        embed["fields"].append(
            {
                "name": f"🏛️ Monument : {outcome.monument.title} (+{_points(int(challenge.monument_points or 0))})",
                "value": f"{outcome.monument.rule(outcome.params)}\nLe premier duo qui réussit la quête le conquiert.",
                "inline": False,
            }
        )
    embed["fields"].append({"name": "📊 Barème de l'étape", "value": scale_line(state), "inline": False})
    if outcome.number == 1:
        for team in sorted(state.teams.values(), key=lambda t: t.slot):
            embed["fields"].append({"name": team.name, "value": _members(state, team.team_id) or "—", "inline": True})
    else:
        lines = standings_lines(state)
        if lines:
            embed["fields"].append({"name": "🏆 Classement général", "value": "\n".join(lines), "inline": False})
    return content, fit_embeds([embed])


def build_monument_conquered(
    state: RaceState, outcome: StageOutcome, *, settings: Settings | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """Monument conquis : duo(s), ville, partie qui valide, points."""
    settings = settings if settings is not None else get_settings()
    stage = outcome.stage
    monument = outcome.monument
    title = monument.title if monument is not None else "Monument"
    points = int(state.challenge.monument_points or 0)
    names = [state.teams[team_id].name for team_id in outcome.conquerors if team_id in state.teams]
    landmark = stage.landmark or title
    if len(names) > 1:
        who = " et ".join(f"**{name}**" for name in names)
        content = f"🏛️ {who} se partagent le monument de **{stage.city}** ({landmark}) ! +{_points(points)} chacun"
    else:
        content = f"🏛️ **{names[0] if names else '?'}** conquiert le monument de **{stage.city}** ({landmark}) ! +{_points(points)}"
    rule = monument.rule(outcome.params) if monument is not None else ""
    embed = _base_embed(
        f"🏛️ {landmark} conquis · {title}",
        f"Étape {outcome.number} · {stage.city}\n{rule}",
        _team_color(state, outcome.conquerors[0] if outcome.conquerors else None, COLOR_MONUMENT),
        settings,
    )
    for team_id in outcome.conquerors:
        team = state.teams.get(team_id)
        progress = outcome.progress.get(team_id)
        detail = progress.detail if progress is not None and progress.detail else "Quête réussie"
        members = _members(state, team_id)
        embed["fields"].append(
            {
                "name": f"{team.name if team is not None else '?'}" + (f" ({members})" if members else ""),
                "value": f"{detail}\n**+{_points(points)}**",
                "inline": False,
            }
        )
    return content, fit_embeds([embed])


def _result_line(state: RaceState, outcome: StageOutcome, index: int) -> str:
    result = outcome.results[index]
    medal = MEDALS[result.position - 1] if result.position is not None and result.position <= len(MEDALS) else f"{result.position}."
    parts = [f"{_points(result.place_points)} place"]
    if result.mission_points:
        parts.append(f"+{result.mission_points} mission")
    if result.monument_points:
        parts.append(f"+{result.monument_points} monument")
    pending = " (LP en attente)" if result.lp_pending else ""
    return (
        f"{medal} **{result.name}** — **{_points(result.points)}** ({' '.join(parts)}) · "
        f"{notifications.format_lp_delta(result.lp)}{pending} · {result.wins} V / {result.games - result.wins} D"
    )


def build_stage_end(
    state: RaceState, outcome: StageOutcome, *, settings: Settings | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """Arrivée d'une étape : podium avec points, missions réussies, monument, général, prochaine ville."""
    settings = settings if settings is not None else get_settings()
    stage = outcome.stage
    winner = outcome.winner
    if winner is not None:
        members = _members(state, winner.team_id)
        content = (
            f"🏁 **Arrivée à {stage.city}** (étape {outcome.number}) : victoire de **{winner.name}**"
            + (f" ({members})" if members else "")
            + f" avec {_points(winner.points)} !"
        )
    else:
        content = f"🏁 **Arrivée à {stage.city}** (étape {outcome.number}) : aucun duo n'a joué ce soir."
    played = [i for i, r in enumerate(outcome.results) if r.played]
    lines = [_result_line(state, outcome, i) for i in played]
    absent = [r.name for r in outcome.results if not r.played]
    if absent:
        lines.append(f"😴 Pas joué : {', '.join(absent)}")
    # Course terminée avant la fin prévue (« Terminer ») : les étapes non courues n'existent plus
    # (dates effacées) ; ni « Prochaine étape », ni « x/N » qui les compte.
    finished = state.challenge.status == ChallengeStatus.FINISHED
    route = [o for o in state.stages if o.stage.starts_at is not None and o.stage.ends_at is not None] if finished else list(state.stages)
    total = len(route) or len(state.stages)
    embed = _base_embed(
        f"🏁 Arrivée à {stage.city} · étape {outcome.number}/{total}",
        "\n".join(lines) or "Aucune partie comptée.",
        _team_color(state, winner.team_id if winner is not None else None, notifications.COLOR_GOLD),
        settings,
    )
    if outcome.mission is not None:
        done = [r.name for r in outcome.results if r.mission_done]
        embed["fields"].append(
            {
                "name": f"✉️ Mission : {outcome.mission.title}",
                "value": f"Réussie par {', '.join(f'**{n}**' for n in done)}" if done else "Personne ne l'a réussie.",
                "inline": False,
            }
        )
    if outcome.monument is not None:
        if outcome.conquerors:
            value = "\n".join(
                f"Conquis par **{state.teams[t].name}** — {outcome.progress[t].detail or 'quête réussie'}"
                for t in outcome.conquerors
                if t in state.teams
            )
        else:
            value = "Invaincu : personne n'a réussi la quête."
        embed["fields"].append({"name": f"🏛️ {outcome.monument.title}", "value": value, "inline": False})
    general = standings_lines(state)
    if general:
        embed["fields"].append({"name": "🏆 Classement général", "value": "\n".join(general), "inline": False})
    following = next((o for o in route if o.number > outcome.number), None)
    if following is not None:
        when = _schedule(following.stage, settings) if following.stage.starts_at is not None else "date à venir"
        value = f"**{following.stage.city}**" + (f" · {following.stage.landmark}" if following.stage.landmark else "") + f" — {when}"
    else:
        value = "C'était la dernière étape : place au palmarès !"
    embed["fields"].append({"name": "➡️ Prochaine étape", "value": value, "inline": False})
    return content, fit_embeds([embed])


# --------------------------------------------------------------------------- #
# Déclenchement (poller)
# --------------------------------------------------------------------------- #


def start_due(stage: Stage, now: datetime) -> bool:
    start = as_utc(stage.starts_at)
    if start is None or stage.ends_at is None or now < start:
        return False
    done = as_utc(stage.start_announced_at)
    return done is None or done < start  # étape reprogrammée plus tard : nouvelle annonce


def end_due(stage: Stage, now: datetime) -> bool:
    end = as_utc(stage.ends_at)
    if end is None or stage.starts_at is None or now < end + race.PROVISIONAL_DELAY:
        return False
    done = as_utc(stage.end_announced_at)
    return done is None or done < end


def monument_due(outcome: StageOutcome) -> bool:
    stage = outcome.stage
    if not outcome.conquerors or outcome.monument is None:
        return False
    start, end = as_utc(stage.starts_at), as_utc(stage.ends_at)
    done = as_utc(stage.monument_announced_at)
    if done is not None and (start is None or done >= start):
        return False
    ended = as_utc(stage.end_announced_at)
    return ended is None or (end is not None and ended < end)  # l'arrivée le dira sinon


def _may_be_due(stages: Sequence[Stage], challenge: Challenge, now: datetime) -> bool:
    """Pré-contrôle sans calcul : une annonce peut-elle partir ? (évite de charger la course)."""
    for stage in stages:
        if challenge.status == ChallengeStatus.RUNNING and start_due(stage, now):
            return True
        if end_due(stage, now):
            return True
        done = as_utc(stage.monument_announced_at)
        if race.stage_status(stage, now) in (race.LIVE, race.PROVISIONAL) and (done is None or done < as_utc(stage.starts_at)):  # type: ignore[operator]
            return True
    return False


_FLAGS = {"start": "start_announced_at", "monument": "monument_announced_at", "end": "end_announced_at"}
_EVENTS = {"start": "stage_started", "monument": "monument_conquered", "end": "stage_finished"}


def _mark(number: int, kind: str, now: datetime, *, with_monument: bool = False) -> None:
    with session_scope() as session:
        stage = session.exec(select(Stage).where(col(Stage.number) == number)).first()
        if stage is None:
            return
        setattr(stage, _FLAGS[kind], now)
        if with_monument and stage.monument_announced_at is None:
            stage.monument_announced_at = now
        session.add(stage)
        session.commit()


async def announce_race(*, settings: Settings | None = None, now: datetime | None = None) -> int:
    """Envoie les annonces de la course qui sont dues (départs, monuments, arrivées), une seule fois
    chacune. Renvoie le nombre de messages envoyés. Jamais d'exception."""
    settings = settings if settings is not None else get_settings()
    now = as_utc(now) or utcnow()
    try:
        if not (settings.discord_webhook_url or "").strip():
            return 0  # pas de Discord : rien d'envoyé, les annonces restent à faire
        async with _lock:
            pending: list[tuple[str, int, str, list[dict[str, Any]], bool, dict[str, Any]]] = []
            with session_scope() as session:
                challenge = session.exec(select(Challenge).order_by(col(Challenge.id))).first()
                if not race.is_race(challenge) or challenge.status not in (ChallengeStatus.RUNNING, ChallengeStatus.FINISHED):  # type: ignore[union-attr]
                    return 0
                assert challenge is not None
                stages = race.load_stages(session)
                if not _may_be_due(stages, challenge, now):
                    return 0
                state = race.load_race(session, challenge, now=now)  # tire aussi les missions dues
                dropped: list[tuple[int, str, bool]] = []
                for outcome in state.stages:
                    stage = outcome.stage
                    start, end = as_utc(stage.starts_at), as_utc(stage.ends_at)
                    info = {"number": outcome.number, "city": stage.city}
                    if challenge.status == ChallengeStatus.RUNNING and start_due(stage, now):
                        if now - start > START_MAX_DELAY or now >= end:  # type: ignore[operator]
                            dropped.append((outcome.number, "start", False))
                        else:
                            pending.append(("start", outcome.number, *build_stage_start(state, outcome, settings=settings), False, info))
                    ending = end_due(stage, now)
                    if ending:
                        if now > end + race.PROVISIONAL_DELAY + END_MAX_DELAY:  # type: ignore[operator]
                            dropped.append((outcome.number, "end", True))
                        else:
                            pending.append(("end", outcome.number, *build_stage_end(state, outcome, settings=settings), True, info))
                    elif monument_due(outcome):
                        names = [state.teams[t].name for t in outcome.conquerors if t in state.teams]
                        pending.append(
                            ("monument", outcome.number, *build_monument_conquered(state, outcome, settings=settings), False,
                             {**info, "teams": names})
                        )
            for number, kind, with_monument in dropped:
                _mark(number, kind, now, with_monument=with_monument)
                log.info("Annonce %s de l'étape %d abandonnée (trop tard)", kind, number)
            sent = 0
            for kind, number, content, embeds, with_monument, info in pending:
                result = await notifications.post_discord(content, embeds=embeds, settings=settings)
                if not result.sent:
                    log.warning("Annonce %s de l'étape %d : %s", kind, number, result.error or "envoi refusé")
                    continue  # nouvel essai au prochain cycle
                _mark(number, kind, now, with_monument=with_monument)
                bus.publish(_EVENTS[kind], info)
                sent += 1
            return sent
    except Exception:  # noqa: BLE001 — l'annonce ne doit jamais casser le suivi des parties
        log.warning("Annonces de la course impossibles", exc_info=True)
        return 0
