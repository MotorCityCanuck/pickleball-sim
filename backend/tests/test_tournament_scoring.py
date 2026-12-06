"""Tests for tournament standings tie-breaks and student scoring."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.generators.games import SimulatedMatchGames  # noqa: E402
from app.generators.match_outcome_probabilities import (  # noqa: E402
    hidden_adjusted_win_probability,
)
from app.tournament_simulation import (  # noqa: E402
    DivisionResult,
    PortfolioSlot,
    TournamentScoringConfig,
    TournamentTeamEntry,
    score_student_groups,
)
from app.tournament_simulation.dtos import StudentGroupScore, TournamentMatchResult  # noqa: E402
from app.tournament_simulation.results_summary import summarize_standings  # noqa: E402
from app.tournament_simulation.student_scoring import rank_student_groups  # noqa: E402


def test_head_to_head_breaks_two_team_match_win_tie():
    teams = tuple(_team(team_id) for team_id in [1, 2, 3, 4])
    matches = (
        _match(1, 2, winner=1),
        _match(1, 3, winner=1),
        _match(1, 4, winner=4),
        _match(2, 3, winner=2),
        _match(2, 4, winner=4),
        _match(3, 4, winner=4),
    )

    standings = summarize_standings(entries=teams, matches=matches, seed=7)

    assert [standing.team_id for standing in standings] == [4, 1, 2, 3]


def test_game_differential_breaks_three_team_circular_tie():
    teams = tuple(_team(team_id) for team_id in [1, 2, 3])
    matches = (
        _match(1, 2, winner=1, one_games=2, two_games=0),
        _match(2, 3, winner=2, one_games=2, two_games=1),
        _match(1, 3, winner=3, one_games=1, two_games=2),
    )

    standings = summarize_standings(entries=teams, matches=matches, seed=7)

    assert [standing.team_id for standing in standings] == [1, 3, 2]
    assert [standing.game_differential for standing in standings] == [1, 0, -1]


def test_point_differential_breaks_remaining_tie():
    teams = tuple(_team(team_id) for team_id in [1, 2, 3])
    matches = (
        _match(1, 2, winner=1, one_games=2, two_games=1, one_points=33, two_points=25),
        _match(2, 3, winner=2, one_games=2, two_games=1, one_points=33, two_points=20),
        _match(1, 3, winner=3, one_games=1, two_games=2, one_points=20, two_points=33),
    )

    standings = summarize_standings(entries=teams, matches=matches, seed=7)

    assert [standing.team_id for standing in standings] == [2, 3, 1]
    assert [standing.point_differential for standing in standings] == [5, 0, -5]


def test_seeded_tiebreak_is_reproducible():
    teams = tuple(_team(team_id) for team_id in [1, 2, 3])
    matches = (
        _match(1, 2, winner=1, one_games=2, two_games=1, one_points=30, two_points=30),
        _match(2, 3, winner=2, one_games=2, two_games=1, one_points=30, two_points=30),
        _match(1, 3, winner=3, one_games=1, two_games=2, one_points=30, two_points=30),
    )

    first = summarize_standings(entries=teams, matches=matches, seed=42)
    second = summarize_standings(entries=teams, matches=matches, seed=42)

    assert first == second


def test_score_student_groups_credits_duplicate_selected_teams():
    result = DivisionResult(
        slot=PortfolioSlot(country_code="US", division="mens"),
        standings=(
            _standing(team_id=10, rank=1, wins=2, group_ids=(1, 2)),
            _standing(team_id=20, rank=2, wins=1, group_ids=(3,)),
        ),
        matches=(),
    )

    scores = score_student_groups(
        (result,),
        config=TournamentScoringConfig(
            champion_points=Decimal("10"),
            runner_up_points=Decimal("5"),
            match_win_points=Decimal("2"),
        ),
    )

    assert [(score.group_id, score.score) for score in scores] == [
        (1, Decimal("14")),
        (2, Decimal("14")),
        (3, Decimal("7")),
    ]
    assert [(score.champion_count, score.runner_up_count, score.match_wins) for score in scores] == [
        (1, 0, 2),
        (1, 0, 2),
        (0, 1, 1),
    ]


@pytest.mark.parametrize(
    ("higher_metrics", "lower_metrics"),
    [
        ((18, 0, 0, 0), (17, 1, 1, 10)),
        ((17, 1, 0, 0), (17, 0, 1, 10)),
        ((17, 1, 2, 0), (17, 1, 1, 10)),
        ((17, 1, 2, 3), (17, 1, 2, 2)),
    ],
    ids=["points", "champions", "runners-up", "match-wins"],
)
def test_consulting_group_rank_respects_sporting_precedence(higher_metrics, lower_metrics):
    points, champions, runners_up, wins = higher_metrics
    higher = StudentGroupScore(2, Decimal(points), champions, runners_up, 0, wins)
    points, champions, runners_up, wins = lower_metrics
    lower = StudentGroupScore(1, Decimal(points), champions, runners_up, 3, wins)

    assert rank_student_groups((lower, higher), seed=4) == ((1, higher), (2, lower))


def test_exact_group_ties_depend_on_seed_and_stable_identity():
    first = StudentGroupScore(1, Decimal("17"), 1, 0, 7, 7)
    second = replace(first, group_id=9, top_four_count=1)
    stable_ids = {1: 249, 9: 333}

    ranked = rank_student_groups((first, second), seed=2, stable_group_ids=stable_ids)
    assert ranked == ((1, second), (2, first))
    assert rank_student_groups((first, second), seed=2, stable_group_ids=stable_ids) == ranked
    assert rank_student_groups((second, first), seed=2, stable_group_ids=stable_ids) == ranked
    assert rank_student_groups((first, second), seed=1, stable_group_ids=stable_ids) == (
        (1, first), (2, second)
    )

    moved_first = replace(first, group_id=9)
    moved_second = replace(second, group_id=1)
    assert rank_student_groups(
        (moved_first, moved_second), seed=2, stable_group_ids={9: 249, 1: 333}
    ) == ((1, moved_second), (2, moved_first))


def _standing(*, team_id: int, rank: int, wins: int, group_ids: tuple[int, ...]):
    from app.tournament_simulation import TeamStanding

    return TeamStanding(
        team_id=team_id,
        rank=rank,
        match_wins=wins,
        match_losses=0,
        games_won=0,
        games_lost=0,
        points_for=0,
        points_against=0,
        game_differential=0,
        point_differential=0,
        selected_by_group_ids=group_ids,
    )


def _match(
    team_one_id: int,
    team_two_id: int,
    *,
    winner: int,
    one_games: int = 2,
    two_games: int = 1,
    one_points: int = 33,
    two_points: int = 30,
) -> TournamentMatchResult:
    probability = hidden_adjusted_win_probability(
        _team(team_one_id),
        _team(team_two_id),
        match_date=date(2025, 1, 1),
        hidden_bias_config=_DisabledHiddenConfig(),
        apply_hidden_bias=False,
    )
    return TournamentMatchResult(
        team_one_id=team_one_id,
        team_two_id=team_two_id,
        winning_team_id=winner,
        losing_team_id=team_two_id if winner == team_one_id else team_one_id,
        team_one_games_won=one_games,
        team_two_games_won=two_games,
        team_one_points=one_points,
        team_two_points=two_points,
        probability=probability,
        games=SimulatedMatchGames(one_games, two_games, ()),
    )


def _team(team_id: int) -> TournamentTeamEntry:
    return TournamentTeamEntry(
        id=team_id,
        country_code="US",
        division="mens",
        average_rating=Decimal("1500"),
    )


class _DisabledHiddenConfig:
    enabled = False
