"""Caisses de fiches malus (« La caisse Fret Express ») : vue publique et pilotage par l'organisateur.

- public : `GET /api/crates` (tournée, mains, journal, chances) et `GET /api/crates/{id}` (une caisse
  ouverte avec son tapis, pour « Revoir ») ;
- organisateur (en-tête `X-Admin-Password`, comme la roue) : `GET /api/admin/crates`,
  `POST /api/admin/crates/prepare|open|cancel`, `PATCH /api/admin/crates/{id}` (en main, jouée,
  défaussée), `POST /api/admin/crates/trial` (caisse d'essai : tirée et diffusée, jamais gardée).
  Le tirage a lieu côté serveur (`services.crates`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.deps import get_challenge, require_admin
from app.db.models import Challenge
from app.db.session import get_session
from app.services import crates, malus, race

router = APIRouter()
ADMIN = [Depends(require_admin)]
EntityId = Annotated[int, Field(ge=1, le=2**31 - 1)]
CrateId = Annotated[int, Path(ge=1, le=2**31 - 1)]


class PrepareIn(BaseModel):
    stage_number: int = Field(ge=1, le=race.MAX_STAGES)
    last_team_id: EntityId | None = None  # présent et null : pas de lanterne rouge ; absent : celle du site
    monument_team_ids: list[EntityId] | None = Field(default=None, max_length=12)  # absent : ceux du site


class OpenIn(BaseModel):
    crate_id: EntityId | None = None  # caisse attendue (double clic, 2 onglets)


class StatusIn(BaseModel):
    status: Literal["in_hand", "played", "discarded"]
    target_team_id: EntityId | None = None
    played_stage: int | None = Field(default=None, ge=1, le=50)


class CancelIn(BaseModel):
    stage_number: int = Field(ge=1, le=50)


class TrialIn(BaseModel):
    kind: str = Field(default=malus.CRATE_TRAVEL, min_length=1, max_length=20)  # voyage | revanche | monument


def _http_error(exc: ValueError) -> HTTPException:
    """Erreur des caisses → HTTP (400 par défaut, 409 état incompatible, 404 introuvable)."""
    return HTTPException(status_code=getattr(exc, "status_code", 400), detail=str(exc))


@router.get("/api/crates")
def get_crates(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Vue publique : tournée en cours, mains (publiques), journal, chances des caisses."""
    return crates.public_view(session)


@router.get("/api/crates/{crate_id}")
def get_crate(crate_id: CrateId, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Une caisse ouverte, tapis compris (404 si inconnue ou encore scellée)."""
    try:
        return crates.crate_view(session, crate_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.get("/api/admin/crates", dependencies=ADMIN)
def get_admin_crates(
    session: Session = Depends(get_session), challenge: Challenge = Depends(get_challenge)
) -> dict[str, Any]:
    """Étapes qui distribuent : duos qui ont joué, lanterne rouge et monument proposés, blocages."""
    return crates.admin_view(session, challenge)


@router.post("/api/admin/crates/prepare", dependencies=ADMIN)
async def prepare(body: PrepareIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    last = body.last_team_id if "last_team_id" in body.model_fields_set else crates.UNSET
    try:
        return crates.prepare_round(
            session, body.stage_number, last_team_id=last, monument_team_ids=body.monument_team_ids
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/admin/crates/open", dependencies=ADMIN)
async def open_crate(
    background_tasks: BackgroundTasks, body: OpenIn | None = None, session: Session = Depends(get_session)
) -> dict[str, Any]:
    try:
        payload = crates.open_next(session, expected_id=body.crate_id if body is not None else None)
    except ValueError as exc:
        raise _http_error(exc) from exc
    if payload["round"]["next"] is None:  # tournée finie : récapitulatif Discord après les animations
        background_tasks.add_task(crates.announce_round, payload["crate"]["stage_number"])
    return payload


@router.post("/api/admin/crates/trial", dependencies=ADMIN)
async def trial(body: TrialIn | None = None, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Caisse d'essai : tirée par le serveur (chances de base de la sorte) et diffusée à toutes les pages
    /caisse (`crate_trial`, départ commun `starts_at`), sans rien écrire en base. 400 hors course par
    étapes ou course finie, 409 pendant une tournée, tant qu'un autre essai passe encore ou que la
    révélation d'une caisse qui vient de s'ouvrir n'est pas finie."""
    try:
        return crates.open_trial(session, body.kind if body is not None else malus.CRATE_TRAVEL)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.patch("/api/admin/crates/{crate_id}", dependencies=ADMIN)
async def patch_crate(crate_id: CrateId, body: StatusIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return crates.set_status(
            session, crate_id, body.status, target_team_id=body.target_team_id, played_stage=body.played_stage
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/admin/crates/cancel", dependencies=ADMIN)
async def cancel(
    body: CancelIn, background_tasks: BackgroundTasks, session: Session = Depends(get_session)
) -> dict[str, Any]:
    try:
        result = crates.cancel_round(session, body.stage_number)
    except ValueError as exc:
        raise _http_error(exc) from exc
    if crates.unannounced_opened(session, body.stage_number):  # tournée close : ce qui est ouvert part,
        # après le tapis de la dernière caisse ouverte (jamais avant la fin des animations)
        delay = crates.announce_delay(session, body.stage_number)
        background_tasks.add_task(crates.announce_round, body.stage_number, delay_s=delay)
    return result
