"""Pages HTML (Jinja2). Les données vivantes sont chargées en JS via `/api/*`.

Chaque page reçoit : `request`, `page` (nom), `challenge` (dict), `demo_mode`,
`games_per_day` et, pour la fiche joueur, `player` (ligne `Player`).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import Challenge, Player, Stage
from app.db.session import as_utc, get_session
from app.version import ASSET_VERSION, SITE_VERSION

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter()
log = logging.getLogger(__name__)

SERVICE_WORKER = Path(__file__).resolve().parent.parent / "static" / "sw.js"


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    """Service worker des notifications, servi à la racine (portée « / »), jamais mis en cache."""
    return FileResponse(
        SERVICE_WORKER,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _default_challenge() -> dict[str, Any]:
    """Challenge « vide » affiché tant que la ligne n'existe pas encore."""
    settings = get_settings()
    return {
        "id": None,
        "name": "Pékin Express LoL",
        "status": "registration",
        "start_at": None,
        "end_at": None,
        "games_per_day": settings.games_per_day,
        "track_flex": settings.track_flex,
    }


def _challenge_dict(challenge: Challenge | None) -> dict[str, Any]:
    """Sérialise le challenge (via `app.api.serializers` si disponible, sinon à la main)."""
    if challenge is None:
        return _default_challenge()
    try:
        from app.api.serializers import challenge_to_dict  # import paresseux : module optionnel

        data = challenge_to_dict(challenge)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001 — on retombe sur la sérialisation locale
        pass
    status = challenge.status.value if hasattr(challenge.status, "value") else str(challenge.status)
    start_at = as_utc(challenge.start_at)
    end_at = as_utc(challenge.end_at)
    return {
        "id": challenge.id,
        "name": challenge.name,
        "status": status,
        "start_at": start_at.isoformat() if start_at else None,
        "end_at": end_at.isoformat() if end_at else None,
        "games_per_day": challenge.games_per_day,
        "track_flex": challenge.track_flex,
    }


def _load_challenge(session: Session) -> Challenge | None:
    try:
        return session.exec(select(Challenge)).first()
    except Exception:  # noqa: BLE001 — table absente (DB pas encore initialisée)
        return None




def _context(request: Request, page: str, session: Session, **extra: Any) -> dict[str, Any]:
    settings = get_settings()
    challenge = _challenge_dict(_load_challenge(session))
    ctx: dict[str, Any] = {
        "request": request,
        "page": page,
        "challenge": challenge,
        "demo_mode": settings.demo_mode,
        "games_per_day": challenge.get("games_per_day") or settings.games_per_day,
        "max_players": challenge.get("max_players") or settings.max_players,
        "asset_v": ASSET_VERSION,
        "site_version": SITE_VERSION,
        "base_url": settings.base_url,
    }
    ctx.update(extra)
    return ctx


def _render(request: Request, name: str, context: dict[str, Any], status_code: int = 200) -> Response:
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def _not_found(request: Request, session: Session, message: str | None = None) -> Response:
    ctx = _context(request, "404", session, message=message or "Cette page n'existe pas.")
    return _render(request, "404.html", ctx, status_code=404)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request, session: Session = Depends(get_session)) -> Response:
    """Accueil. Format « race » : présentation de la course (route, points, quêtes, fiches malus),
    coureurs et roue des duos ; le catalogue de la course est intégré à la page. Format « classic » :
    l'accueil de la v1 (inscription, places, duos)."""
    catalogue = race_catalogue()
    ctx = _context(
        request,
        "home",
        session,
        race_catalogue=catalogue,
        edition_number=_edition_number(session),
        **_route_info(session, catalogue),
    )
    return _render(request, "home.html", ctx)


def _edition_number(session: Session) -> int:
    """Numéro de l'édition en cours (éditions archivées + 1), pour le surtitre de l'accueil."""
    try:
        from app.services.palmares import next_edition_number  # import local : pages seulement

        return next_edition_number(session)
    except Exception:  # noqa: BLE001 — table absente (DB pas encore initialisée)
        return 1


def _route_info(session: Session, catalogue: dict[str, Any]) -> dict[str, Any]:
    """Villes de la route (étapes de la course, sinon route par défaut) et 1re étape datée ou non :
    titre de l'accueil et bandeau de la course rendus sans attendre l'API."""
    try:
        stages = session.exec(select(Stage).order_by(Stage.number)).all()
    except Exception:  # noqa: BLE001 — table absente
        stages = []
    cities = [stage.city for stage in stages if stage.city]
    if not cities:
        cities = [m.get("city", "") for m in catalogue.get("monuments") or [] if m.get("city")]
    return {"route_cities": cities, "route_dated": bool(stages and stages[0].starts_at)}


def race_catalogue() -> dict[str, Any]:
    """Catalogues de la course intégrés aux pages (missions, monuments, fiches malus, horaires)."""
    from app.services import missions, monuments, race  # import local : pages seulement

    return {
        "missions": missions.catalogue(),
        "monuments": monuments.catalogue(),
        "malus": _malus_catalogue(),
        "default_start": race.DEFAULT_START,
        "default_end": race.DEFAULT_END,
        "default_stage_count": race.DEFAULT_STAGE_COUNT,
        "provisional_minutes": int(race.PROVISIONAL_DELAY.total_seconds() // 60),
    }


def _malus_catalogue() -> dict[str, Any]:
    """Fiches malus : catalogue vide si le module manque (déploiement incomplet). L'accueil et
    /regles restent servis ; le JS affiche alors les dos de cartes (« dévoilées avant le départ »)."""
    try:
        from app.services import malus
    except ImportError:  # pragma: no cover — fichier absent du déploiement
        log.exception("Catalogue des fiches malus indisponible")
        return {}
    return malus.catalogue()


@router.get("/duos", response_class=HTMLResponse, include_in_schema=False)
def duos(request: Request, session: Session = Depends(get_session)) -> Response:
    """Page vedette : toutes les stats par duo (composés à la main dans l'admin)."""
    return _render(request, "duos.html", _context(request, "duos", session))


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
def dashboard(request: Request, session: Session = Depends(get_session)) -> Response:
    return _render(request, "dashboard.html", _context(request, "dashboard", session))


@router.get("/rankings", response_class=HTMLResponse, include_in_schema=False)
def rankings(request: Request, session: Session = Depends(get_session)) -> Response:
    """Classement net des plus hauts rangs (joueurs, duos par rang moyen, répartition par palier)."""
    return _render(request, "rankings.html", _context(request, "rankings", session))


@router.get("/palmares", response_class=HTMLResponse, include_in_schema=False)
def palmares_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """Vainqueurs de chaque édition, trophées individuels, victoires et exploits de chacun."""
    return _render(request, "palmares.html", _context(request, "palmares", session))


@router.get("/player/{player_id}", response_class=HTMLResponse, include_in_schema=False)
def player_page(
    player_id: Annotated[int, PathParam(ge=1, le=2**31 - 1)], request: Request, session: Session = Depends(get_session)
) -> Response:
    player = session.get(Player, player_id)
    if player is None:
        return _not_found(request, session, "Ce joueur n'existe pas (ou a été supprimé).")
    ctx = _context(request, "player", session, player=player)
    return _render(request, "player.html", ctx)


@router.get("/regles", response_class=HTMLResponse, include_in_schema=False)
def rules_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """Règles de la course par étapes (présentation), alimentées par `/api/race` ; les catalogues
    des missions et des monuments sont intégrés à la page (aussi lisible en format « classic »)."""
    ctx = _context(request, "regles", session, race_catalogue=race_catalogue(), edition_number=_edition_number(session))
    return _render(request, "regles.html", ctx)


@router.get("/roue", response_class=HTMLResponse, include_in_schema=False)
def wheel_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """La roue des duos : animation publique, révélation, panneau de l'organisateur."""
    return _render(request, "roue.html", _context(request, "roue", session))


@router.get("/caisse", response_class=HTMLResponse, include_in_schema=False)
def crate_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """La caisse Fret Express : ouverture des caisses de fiches malus en direct (organisateur aux
    commandes, comme la roue), mains publiques, chances, journal. Catalogue et état intégrés."""
    ctx = _context(request, "caisse", session, race_catalogue=race_catalogue(), crates_state=_crates_view(session))
    return _render(request, "caisse.html", ctx)


def _crates_view(session: Session) -> dict[str, Any]:
    """État public des caisses (`GET /api/crates`) ; {} en cas d'erreur : la page reste servie et le
    JS relit l'API."""
    try:
        from app.services import crates  # import local : pages seulement

        return crates.public_view(session)
    except Exception:  # noqa: BLE001 — table absente, données incohérentes : la page s'affiche quand même
        log.exception("État des caisses indisponible")
        return {}


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin(request: Request, session: Session = Depends(get_session)) -> Response:
    return _render(request, "admin.html", _context(request, "admin", session))


@router.get("/{path:path}", include_in_schema=False)
def catch_all(path: str, request: Request, session: Session = Depends(get_session)) -> Response:
    """404 générique : JSON pour `/api/*`, page HTML sinon (déclaré en dernier)."""
    if path.startswith("api/") or path == "api":
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return _not_found(request, session)
