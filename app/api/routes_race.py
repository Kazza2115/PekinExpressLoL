"""Routes de la course par étapes (format « race », `services.race`).

- public : `GET /api/race` (étapes, résultats, classement général) et `GET /api/race/teams/{id}`
  (un duo sur l'étape en cours : application compagnon) ;
- organisateur (`/api/admin/race`, en-tête `X-Admin-Password`) : réglages (format, barème), génération
  et édition des étapes. Après chaque modification des étapes, la fenêtre du challenge suit les
  étapes (`sync_challenge_window`) et l'événement `race_updated` prévient les pages ouvertes.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.deps import get_challenge, require_admin
from app.api.routes_admin import parse_datetime
from app.api.serializers import challenge_to_dict
from app.config import get_settings
from app.db.models import Challenge, ChallengeStatus, Stage
from app.db.session import as_utc, get_session
from app.events import bus
from app.services import crates, missions, monuments, race

router = APIRouter()
admin_router = APIRouter(prefix="/api/admin/race", dependencies=[Depends(require_admin)])

TeamId = Annotated[int, Path(ge=1, le=2**31 - 1)]
StageNumber = Annotated[int, Path(ge=1, le=race.MAX_STAGES)]
STAGE_NOT_FOUND = "Étape introuvable."
CRATES_STAGE_LOCKED = (
    "Des caisses ont déjà été préparées pour cette étape ou une suivante : la supprimer décalerait leurs étapes."
)
CRATES_GENERATE_LOCKED = "Des caisses ont déjà été préparées : régénérer les étapes les mélangerait."


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------


@router.get("/api/race")
def get_race(session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)) -> dict[str, Any]:
    """La course : barème, étapes (statut, mission, monument, résultats) et classement général."""
    return race.race_payload(race.load_race(session, challenge))


@router.get("/api/race/teams/{team_id}")
def get_race_team(
    team_id: TeamId, session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Un duo sur l'étape en cours (sinon à venir) : place, points, mission, monument, parties restantes."""
    payload = race.team_payload(race.load_race(session, challenge), team_id)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Duo introuvable.")
    return payload


# ---------------------------------------------------------------------------
# Organisateur
# ---------------------------------------------------------------------------


class RacePatch(BaseModel):
    format: Literal["classic", "race"] | None = None
    stage_points: list[Annotated[int, Field(ge=0, le=1000)]] | None = Field(default=None, min_length=1, max_length=20)
    mission_points: int | None = Field(default=None, ge=0, le=1000)
    monument_points: int | None = Field(default=None, ge=0, le=1000)
    duo_rank_check: bool | None = None
    games_per_day: int | None = Field(default=None, ge=1, le=100)  # parties par duo et par étape


class GenerateIn(BaseModel):
    first_date: str  # « AAAA-MM-JJ » (ou « JJ/MM/AAAA »)
    start: str = race.DEFAULT_START
    end: str = race.DEFAULT_END  # ≤ début : le lendemain
    count: int = Field(default=race.DEFAULT_STAGE_COUNT, ge=1, le=race.MAX_STAGES)


class StageIn(BaseModel):
    city: str | None = Field(default=None, max_length=40)
    landmark: str | None = Field(default=None, max_length=60)
    starts_at: str | None = None  # ISO 8601 ou « JJ/MM/AAAA HH:MM » ; null / "" : efface
    ends_at: str | None = None
    mission_key: str | None = None  # null : tirée au sort au départ de l'étape
    monument_key: str | None = None
    monument_params: dict[str, Any] | None = None  # null / {} : paramètres par défaut


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _config(session: Session, challenge: Challenge) -> dict[str, Any]:
    return race.race_config(challenge, race.load_stages(session))


def _publish(session: Session, challenge: Challenge) -> dict[str, Any]:
    """Fenêtre du challenge alignée sur les étapes, validation, événement ; renvoie la config."""
    stages = race.load_stages(session)
    race.sync_challenge_window(challenge, stages)
    session.add(challenge)
    session.commit()
    session.refresh(challenge)
    config = race.race_config(challenge, race.load_stages(session))
    bus.publish("race_updated", {"challenge": challenge_to_dict(challenge)})
    return {**config, "challenge": challenge_to_dict(challenge)}


def _parse_first_date(value: str) -> date:
    raw = (value or "").strip()
    try:
        if "/" in raw:
            day, month, year = (int(part) for part in raw.split("/"))
            return date(year, month, day)
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        raise _bad_request(f"Date invalide : « {value} » (format AAAA-MM-JJ).") from None


def _check_window(stage: Stage, others: list[Stage]) -> None:
    """Début et fin renseignés ensemble, fin après le début, pas de chevauchement."""
    start, end = as_utc(stage.starts_at), as_utc(stage.ends_at)
    if (start is None) != (end is None):
        raise _bad_request("Renseigne le début et la fin de l'étape (ou aucun des deux).")
    if start is None or end is None:
        return
    if end <= start:
        raise _bad_request("La fin de l'étape doit être après son début.")
    for other in others:
        o_start, o_end = as_utc(other.starts_at), as_utc(other.ends_at)
        if other is stage or o_start is None or o_end is None:
            continue
        if start < o_end and o_start < end:
            raise _bad_request(f"Cette étape chevauche l'étape {other.number} ({other.city}).")


def _apply_stage(stage: Stage, body: StageIn, fields: set[str]) -> None:
    """Applique les champs envoyés (null explicite compris) ; HTTP 400 (message FR) si invalide."""
    if "city" in fields:
        city = (body.city or "").strip()
        if not city:
            raise _bad_request("La ville ne peut pas être vide.")
        stage.city = city
    if "landmark" in fields:
        stage.landmark = (body.landmark or "").strip()
    if "starts_at" in fields:
        stage.starts_at = parse_datetime(body.starts_at, "starts_at")
    if "ends_at" in fields:
        stage.ends_at = parse_datetime(body.ends_at, "ends_at")
    if "mission_key" in fields:
        if body.mission_key is not None and missions.get_mission(body.mission_key) is None:
            raise _bad_request(f"Mission inconnue : {body.mission_key}.")
        stage.mission_key = body.mission_key
        stage.mission_drawn = False
    if "monument_key" in fields:
        if body.monument_key is not None and monuments.get_monument(body.monument_key) is None:
            raise _bad_request(f"Monument inconnu : {body.monument_key}.")
        if body.monument_key != stage.monument_key:
            stage.monument_params = None  # paramètres de l'ancienne quête
        stage.monument_key = body.monument_key
    if "monument_params" in fields:
        try:
            params = monuments.validate_params(stage.monument_key, body.monument_params)
        except ValueError as exc:
            raise _bad_request(str(exc)) from exc
        stage.monument_params = json.dumps(params) if params else None


@admin_router.get("")
async def get_race_config(
    session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Réglages de la course : format, barème, étapes complètes, catalogues missions et monuments."""
    return _config(session, challenge)


@admin_router.patch("")
async def patch_race_config(
    body: RacePatch, session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Format (« classic » / « race »), barème des places, points mission / monument, contrôle des rangs."""
    fields = body.model_fields_set
    if "format" in fields and body.format is not None and body.format != (challenge.format or race.FORMAT_CLASSIC):
        if challenge.status in (ChallengeStatus.RUNNING, ChallengeStatus.FINISHED):
            # Changer de format recalculerait l'édition (et son palmarès) avec d'autres règles
            raise _bad_request(FORMAT_LOCKED)
        challenge.format = body.format
        if body.format == race.FORMAT_RACE and not race.load_stages(session):
            race.create_default_stages(session)
    if challenge.status == ChallengeStatus.FINISHED and _scoring_changes(body, fields, challenge):
        raise _bad_request(SCORING_LOCKED)  # le classement final (et le palmarès) ne bougent plus
    if "stage_points" in fields and body.stage_points is not None:
        challenge.stage_points = json.dumps([int(v) for v in body.stage_points])
    if "mission_points" in fields and body.mission_points is not None:
        challenge.mission_points = body.mission_points
    if "monument_points" in fields and body.monument_points is not None:
        challenge.monument_points = body.monument_points
    if "duo_rank_check" in fields and body.duo_rank_check is not None:
        challenge.duo_rank_check = body.duo_rank_check
    if "games_per_day" in fields and body.games_per_day is not None:
        challenge.games_per_day = body.games_per_day
    session.add(challenge)
    return _publish(session, challenge)


FORMAT_LOCKED = (
    "Le format se choisit avant le départ : pour la prochaine édition, clique « Réinitialiser » et choisis "
    "le format (l'édition en cours est gardée dans le Palmarès)."
)
STAGES_LOCKED = "Course terminée : les étapes ne se modifient plus. Pour une nouvelle édition, clique « Réinitialiser »."


SCORING_LOCKED = "Course terminée : le barème et le quota ne se modifient plus (le classement final est figé)."


def _scoring_changes(body: RacePatch, fields: set[str], challenge: Challenge) -> bool:
    """Le corps change le barème ou le quota (l'Admin renvoie tout le formulaire : seuls les vrais
    changements comptent)."""
    current = {
        "stage_points": race.parse_stage_points(challenge.stage_points),
        "mission_points": challenge.mission_points,
        "monument_points": challenge.monument_points,
        "games_per_day": challenge.games_per_day,
    }
    for name, value in current.items():
        new = getattr(body, name, None)
        if name in fields and new is not None:
            if name == "stage_points":
                if [int(v) for v in new] != list(value):
                    return True
            elif int(new) != int(value or 0):
                return True
    return False


def _ensure_stages_editable(challenge: Challenge) -> None:
    if challenge.status == ChallengeStatus.FINISHED:
        raise _bad_request(STAGES_LOCKED)


@admin_router.post("/stages/generate")
async def generate_stages(
    body: GenerateIn, session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Planifie `count` étapes consécutives, un soir par jour à partir de `first_date` (villes,
    monuments et missions gardés par numéro)."""
    _ensure_stages_editable(challenge)
    if crates.crates_exist(session):
        raise _bad_request(CRATES_GENERATE_LOCKED)
    first = _parse_first_date(body.first_date)
    try:
        start = race.parse_hhmm(body.start)
        end = race.parse_hhmm(body.end)
    except ValueError as exc:
        raise _bad_request(str(exc)) from exc
    race.generate_stages(session, first_date=first, start=start, end=end, count=body.count, tz=get_settings().tz)
    return _publish(session, challenge)


@admin_router.post("/stages", status_code=status.HTTP_201_CREATED)
async def add_stage(
    body: StageIn | None = None,
    session: Session = Depends(get_session),
    challenge: Challenge = Depends(get_challenge),
) -> dict[str, Any]:
    """Ajoute une étape à la fin (ville par défaut ; sans dates, le lendemain de la dernière étape)."""
    _ensure_stages_editable(challenge)
    body = body or StageIn()
    stages = race.load_stages(session)
    if len(stages) >= race.MAX_STAGES:
        raise _bad_request(f"{race.MAX_STAGES} étapes au plus.")
    number = (stages[-1].number if stages else 0) + 1
    city, landmark, quest = race.default_stage_spec(number)
    stage = Stage(number=number, city=city, landmark=landmark, monument_key=quest)
    fields = body.model_fields_set
    last = next((s for s in reversed(stages) if s.starts_at is not None and s.ends_at is not None), None)
    if last is not None and not {"starts_at", "ends_at"} & fields:
        stage.starts_at = as_utc(last.starts_at) + timedelta(days=1)  # type: ignore[operator]
        stage.ends_at = as_utc(last.ends_at) + timedelta(days=1)  # type: ignore[operator]
    _apply_stage(stage, body, fields)
    _check_window(stage, stages)
    session.add(stage)
    session.flush()
    return _publish(session, challenge)


@admin_router.patch("/stages/{number}")
async def patch_stage(
    number: StageNumber,
    body: StageIn,
    session: Session = Depends(get_session),
    challenge: Challenge = Depends(get_challenge),
) -> dict[str, Any]:
    """Ville, monument, dates, mission (null : tirage au sort), quête et ses paramètres."""
    _ensure_stages_editable(challenge)
    stages = race.load_stages(session)
    stage = next((s for s in stages if s.number == number), None)
    if stage is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=STAGE_NOT_FOUND)
    _apply_stage(stage, body, body.model_fields_set)
    _check_window(stage, stages)
    session.add(stage)
    session.flush()
    return _publish(session, challenge)


@admin_router.delete("/stages/{number}")
async def delete_stage(
    number: StageNumber, session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Supprime une étape ; les suivantes sont renumérotées."""
    _ensure_stages_editable(challenge)
    stages = race.load_stages(session)
    stage = next((s for s in stages if s.number == number), None)
    if stage is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=STAGE_NOT_FOUND)
    if len(stages) == 1:
        raise _bad_request("Il faut au moins une étape.")
    if crates.crates_exist_from(session, number):
        raise _bad_request(CRATES_STAGE_LOCKED)
    session.delete(stage)
    session.flush()
    race.renumber_stages(session, [s for s in stages if s is not stage])
    return _publish(session, challenge)
