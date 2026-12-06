"""Read-only presentation of the latest completed official tournament."""
from collections import defaultdict
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    TournamentOfficialGame,
    TournamentOfficialMatch,
    TournamentSimulationRun,
    TournamentStudentGroup,
    TournamentSubmission,
)
from app.tournament_simulation.service import TournamentService, _scoring_config

DIVISION_ORDER = {"mens_doubles": 0, "womens_doubles": 1, "mixed_doubles": 2}


def division_order(division: str) -> tuple[int, str]:
    return (DIVISION_ORDER.get(division, len(DIVISION_ORDER)), division)


def official_results(session: Session, *, event_id: int) -> dict[str, Any] | None:
    summary = TournamentService().latest_summary(
        session=session, event_id=event_id, run_type="official", completed_only=True,
    )
    if summary is None:
        return None

    run_id = summary["simulation_run_id"]
    scoring = _scoring_config(session.get(TournamentSimulationRun, run_id).config_snapshot)
    teams = {row["team_id"]: row for row in summary["team_results"]}
    group_names = dict(session.execute(select(
        TournamentStudentGroup.id, TournamentStudentGroup.group_name,
    ).where(TournamentStudentGroup.event_id == event_id)).all())
    credits = defaultdict(list)
    contributions = defaultdict(list)
    for group_id, team_id in session.execute(select(
        TournamentSubmission.student_group_id, TournamentSubmission.team_id,
    ).where(TournamentSubmission.event_id == event_id).order_by(TournamentSubmission.id)):
        team = teams.get(team_id)
        if team is None:
            continue
        credits[team_id].append(group_names[group_id])
        rank = team["final_rank"]
        wins = team["match_wins"]
        contributions[group_id].append({
            "team": team,
            "champion_points": scoring.champion_points if rank == 1 else Decimal(0),
            "runner_up_points": scoring.runner_up_points if rank == 2 else Decimal(0),
            "match_win_points": wins * scoring.match_win_points,
            "top_four_points": scoring.top_four_points if scoring.top_four_points_enabled and rank <= 4 else Decimal(0),
        })
    for team_id, team in teams.items():
        team["credited_groups"] = credits[team_id]
    for group in summary["group_results"]:
        group_id = group["student_group_id"]
        group["group_name"] = group_names[group_id]
        group["contributions"] = contributions[group_id]
    summary["group_results"].sort(key=lambda row: row["final_rank"])

    matches_by_division = defaultdict(dict)
    for match, game in session.execute(
        select(TournamentOfficialMatch, TournamentOfficialGame)
        .outerjoin(TournamentOfficialGame, TournamentOfficialGame.official_match_id == TournamentOfficialMatch.id)
        .where(TournamentOfficialMatch.simulation_run_id == run_id)
        .order_by(TournamentOfficialMatch.match_number, TournamentOfficialGame.game_number)
    ):
        row = matches_by_division[match.slot_division].setdefault(match.id, {
            "match": match,
            "team_one": teams[match.team_one_id],
            "team_two": teams[match.team_two_id],
            "games": {},
        })
        if game is not None:
            row["games"][game.game_number] = game
    for division in summary["division_results"]:
        name = division["slot_division"]
        division["standings"] = sorted(
            (team for team in teams.values() if team["slot_division"] == name),
            key=lambda team: (team["final_rank"], team["team_id"]),
        )
        division["champions"] = [team for team in division["standings"] if team["final_rank"] == 1]
        division["runners_up"] = [team for team in division["standings"] if team["final_rank"] == 2]
        division["matches"] = list(matches_by_division[name].values())
        division["game_numbers"] = sorted({
            number for row in division["matches"] for number in row["games"]
        })
    summary["division_results"].sort(key=lambda row: division_order(row["slot_division"]))
    for group in summary["group_results"]:
        group["contributions"].sort(key=lambda row: division_order(row["team"]["slot_division"]))
    summary["show_top_four_points"] = scoring.top_four_points_enabled
    return summary
