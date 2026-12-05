"""Base de démo pour tests/test_caisse_browser.py, construite dans un processus à part (la base de
l'application est choisie à l'import) : course de 5 étapes commencée il y a 3 soirs (étapes 1 à 3
définitives), 12 joueurs démo, 6 duos, des parties en duo à l'étape 1 pour chaque duo.
Avec `live` : l'étape 1 est EN COURS (commencée il y a 2 h, finie dans 2 h ; les suivantes, les soirs
d'après) : aucune caisse n'est due, pour la caisse d'essai.
Usage : python -m tests.caisse_browser_seed <chemin.db> <mot de passe admin> [live]"""

from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


def main(db: Path, password: str, live: bool = False) -> None:
    os.environ.update(
        DEMO_MODE="1", ADMIN_PASSWORD=password, DATABASE_URL=f"sqlite:///{db}", PEKIN_DISABLE_POLLER="1",
        CHALLENGE_START="", CHALLENGE_END="", DISCORD_WEBHOOK_URL="", KLIPY_API_KEY="", DISCORD_GIF_START="off",
        RIOT_API_KEY="",
    )
    import random

    from fastapi.testclient import TestClient
    from sqlmodel import Session, select

    from app import riot as riot_pkg
    from app.db.models import Match, MatchParticipant, Player, Stage, Team
    from app.db.session import as_utc, get_engine
    from app.main import app
    from app.riot.demo import DemoRiotClient

    headers = {"X-Admin-Password": password}

    def ok(response):
        assert response.status_code == 200, (response.status_code, response.text[:400])
        return response.json()

    riot_pkg._api = DemoRiotClient(start_chance=0.0, rng=random.Random(7))
    with TestClient(app) as client:
        ok(client.patch("/api/admin/race", headers=headers, json={"format": "race", "duo_rank_check": False, "games_per_day": 4}))
        first = (date.today() + timedelta(days=1) if live else date.today() - timedelta(days=3)).isoformat()
        ok(client.post("/api/admin/race/stages/generate", headers=headers, json={"first_date": first, "count": 5}))
        if live:  # l'étape 1 en cours : ni provisoire, ni définitive
            now = datetime.now(timezone.utc).replace(microsecond=0)
            window = {"starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now + timedelta(hours=2)).isoformat()}
            ok(client.patch("/api/admin/race/stages/1", headers=headers, json=window))
        ok(client.post("/api/demo/fill"))
        ok(client.post("/api/admin/draw", headers=headers, json={}))
        ok(client.post("/api/admin/challenge/start", headers=headers, json={}))
        with Session(get_engine()) as session:
            stage = session.exec(select(Stage).where(Stage.number == 1)).one()
            teams = session.exec(select(Team).order_by(Team.slot)).all()
            start = as_utc(stage.starts_at)
            for t_index, team in enumerate(teams):
                members = session.exec(select(Player).where(Player.team_id == team.id).order_by(Player.id)).all()
                for g in range(2):
                    match_id = f"EUW1_CX{t_index}{g}"
                    end = start + timedelta(minutes=40 + 35 * g + 3 * t_index)
                    win = (t_index + g) % 3 != 0
                    session.add(Match(match_id=match_id, queue_id=420, game_start=end - timedelta(seconds=1800),
                                      game_end=end, game_duration=1800, raw_json="{}"))
                    for player in members:
                        session.add(MatchParticipant(
                            match_id=match_id, player_id=player.id, game_start=end - timedelta(seconds=1800),
                            game_end=end, game_duration=1800, champion_name="Ashe", team_side=100, win=win,
                            kills=5, deaths=4, assists=6, lp_change=20 if win else -18,
                        ))
            session.commit()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2], live=sys.argv[3:4] == ["live"])
