"""Roue des duos : vue publique (`GET /api/wheel`) et pilotage par l'organisateur.

Routes organisateur (en-tête `X-Admin-Password`, comme `routes_admin`) :
`GET /api/admin/draft`, `PUT /api/admin/draft/{player_id}` (ban + préférence d'un joueur : les
seules réponses qui contiennent des choix), `GET /api/admin/wheel/status` (lancement possible ?
sans aucun choix, pour le volet secret fermé), `POST /api/admin/wheel/start|spin|finish|cancel`.
Bans et préférences ne pèsent qu'en secret sur le tirage : la roue publique montre des parts
égales ; préférences et bans ne sont montrés qu'à la révélation finale, une fois les duos validés.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.api.deps import require_admin
from app.db.models import Player
from app.db.session import get_session
from app.services import wheel

router = APIRouter()
ADMIN = [Depends(require_admin)]
EntityId = Annotated[int, Path(ge=1, le=2**31 - 1)]
OptionalId = Annotated[int | None, Field(ge=1, le=2**31 - 1)]


class ChoiceIn(BaseModel):
    ban_player_id: OptionalId = None  # null : pas de ban
    pref_player_id: OptionalId = None  # null : pas de préférence


class SpinIn(BaseModel):
    index: int | None = Field(default=None, ge=1, le=10_000)  # tour attendu (double clic, 2 onglets)


def _http_error(exc: ValueError) -> HTTPException:
    """Erreur de la roue → HTTP (400 par défaut, 409 état incompatible, 404 joueur inconnu)."""
    return HTTPException(status_code=getattr(exc, "status_code", 400), detail=str(exc))


@router.get("/api/wheel")
def get_wheel(session: Session = Depends(get_session)) -> dict[str, Any]:
    """État public de la roue : parts égales, ni bans ni vrais poids ; préférences seulement dans la
    révélation finale."""
    return wheel.public_view(session)


@router.get("/api/admin/draft", dependencies=ADMIN)
async def get_draft(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Bans, préférences, écarts de rang et « bans bravés » (volet secret de l'organisateur)."""
    return wheel.draft_view(session)


@router.get("/api/admin/wheel/status", dependencies=ADMIN)
async def get_launch_status(session: Session = Depends(get_session)) -> dict[str, Any]:
    """La roue peut-elle être lancée ? Aucun ban ni préférence dans la réponse."""
    return wheel.launch_status(session)


@router.put("/api/admin/draft/{player_id}", dependencies=ADMIN)
async def put_draft(player_id: EntityId, body: ChoiceIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return wheel.set_choice(
            session, player_id, ban_player_id=body.ban_player_id, pref_player_id=body.pref_player_id
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/admin/wheel/start", dependencies=ADMIN)
async def start(session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return wheel.start_wheel(session)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/admin/wheel/spin", dependencies=ADMIN)
async def spin(body: SpinIn | None = None, session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return wheel.spin_wheel(session, expected_index=body.index if body is not None else None)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/admin/wheel/finish", dependencies=ADMIN)
async def finish(session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        result, reveal = wheel.finish_wheel(session)
    except ValueError as exc:
        raise _http_error(exc) from exc
    players_by_id = {p.id: p for p in session.exec(select(Player)).all()}
    await wheel.announce_wheel_done(result, reveal, players_by_id)
    return {**result.to_dict(), "reveal": reveal, "wheel": wheel.public_view(session)}


@router.post("/api/admin/wheel/cancel", dependencies=ADMIN)
async def cancel(session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return wheel.cancel_wheel(session)
    except ValueError as exc:
        raise _http_error(exc) from exc
