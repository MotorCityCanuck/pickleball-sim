"""Tests for tournament submission validation and team loading."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.generators.hidden_performance_bias import (  # noqa: E402
    compute_experience_adjustment,
    compute_partnership_affinity_adjustment,
)
from app.generators.matches import MatchGenerationConfig  # noqa: E402
from app.models import (  # noqa: E402
    ClubMembership,
    GenerationRun,
    Match,
    MatchGame,
    MatchTeam,
    MatchTeamPlayer,
    MonthlyBatch,
    Player,
    PlayerRatingHistory,
    Region,
    Team,
    TeamLifecycleEvent,
    TeamMembership,
)
from app.tournament_simulation import (  # noqa: E402
    PortfolioSlot,
    TeamSubmission,
    latest_completed_source_batch,
    load_validated_tournament_input,
    validate_tournament_submission,
)
from app.tournament_simulation.eligibility import team_active_as_of  # noqa: E402


@pytest.fixture()
def session_factory():
    engine = create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as conn:
        for ddl in _schema_ddls():
            conn.exec_driver_sql(ddl)
    return sessionmaker(bind=engine, autoflush=False, future=True)


@pytest.fixture()
def session(session_factory):
    db_session = session_factory()
    try:
        yield db_session
    finally:
        db_session.close()


def test_latest_completed_source_batch_uses_latest_succeeded_batch(session):
    run = _generation_run(1)
    session.add(run)
    session.add_all(
        [
            _batch(1, run_id=1, month=date(2025, 1, 1), sequence=1),
            _batch(2, run_id=1, month=date(2025, 2, 1), sequence=2),
            _batch(3, run_id=1, month=date(2025, 3, 1), sequence=3, status="failed"),
        ]
    )
    session.commit()

    source = latest_completed_source_batch(session, generation_run_id=1)

    assert source.id == 2


def test_load_validated_tournament_input_builds_divisions_and_collapses_duplicates(session):
    _seed_valid_team(session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700")))
    _seed_valid_team(
        session,
        team_id=20,
        player_ids=(201, 202),
        ratings=(Decimal("1500"), Decimal("1550")),
        country_code="CA",
    )

    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
            TeamSubmission(
                group_id=2,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
            TeamSubmission(
                group_id=3,
                slot=PortfolioSlot(country_code="CA", division="mens_doubles"),
                team_id=20,
            ),
        ),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )

    assert result.is_valid
    assert result.source_batch_id == 2
    assert len(result.divisions) == 1
    assert result.divisions[0].slot.country_code == "ALL"
    entries = result.divisions[0].entries
    assert [entry.id for entry in entries] == [10, 20]
    assert entries[0].selected_by_group_ids == (1, 2)
    assert entries[0].average_rating == Decimal("1650")
    assert entries[0].avg_age == Decimal("35.00")
    assert entries[0].region_name == "Austin"


@pytest.mark.parametrize(
    ("country_code", "first_state", "second_state", "missing_key", "expected"),
    [
        ("US", "TX", "TX", None, "10"),
        ("US", "AZ", "AZ", None, "8"),
        ("US", "FL", "FL", None, "15"),
        ("CA", "ON", "ON", None, "4"),
        ("US", "TX", "FL", None, "12.5"),
        ("US", "FL", "TX", None, "12.5"),
        ("US", "AZ", "CA", None, "4"),
        ("US", "WA", "ON", None, "0"),
        ("CA", "TX", "QC", None, "0"),
        ("US", "TX", None, None, "5"),
        ("US", "TX", "FL", "Florida", "5"),
    ],
)
def test_tournament_team_regional_strength(
    session, country_code, first_state, second_state, missing_key, expected
):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
        country_code=country_code,
    )
    for player_id, state in ((101, first_state), (102, second_state)):
        session.add(
            Region(
                id=player_id,
                region_name=f"Test metro {player_id}",
                country_code=country_code,
                state_province_code=state,
            )
        )
        session.get(Player, player_id).home_region_id = player_id
    session.flush()

    config = MatchGenerationConfig.from_payload(None).hidden_performance_bias.regional_strength
    strength_map = {key: value for key, value in config.strength_map.items() if key != missing_key}
    result = load_validated_tournament_input(
        session,
        submissions=(TeamSubmission(1, PortfolioSlot(country_code, "mens_doubles"), 10),),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
        regional_strength_map=strength_map,
    )

    assert result.is_valid
    entry, = result.divisions[0].entries
    assert entry.regional_strength_override == Decimal(expected)


def test_missing_home_region_preserves_roster_validation(session):
    _seed_valid_team(
        session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700"))
    )
    session.get(Player, 102).home_region_id = None
    session.flush()

    result = load_validated_tournament_input(
        session,
        submissions=(TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )

    assert [issue.code for issue in result.issues] == ["invalid_roster"]


@pytest.mark.parametrize(
    ("first_clubs", "second_clubs", "has_shared_club"),
    [
        ((), (), False),
        (((1, True),), (), False),
        (((1, True),), ((2, True),), False),
        (((1, True),), ((1, True),), True),
        (((1, False), (2, True)), ((1, False), (3, True)), True),
        (((1, True), (2, False)), ((1, True), (3, False)), True),
        (((1, False), (2, False)), ((1, False), (2, False)), True),
    ],
    ids=["none", "one-player", "different", "shared", "secondary", "extra", "multiple"],
)
def test_shared_club_bonus_requires_common_active_membership(
    session, first_clubs, second_clubs, has_shared_club
):
    memberships = [
        (player_id, club_id, is_primary, date(2025, 1, 1), None)
        for player_id, clubs in ((101, first_clubs), (102, second_clubs))
        for club_id, is_primary in clubs
    ]
    entry = _load_club_test_entry(session, memberships)
    assert entry.has_shared_club is has_shared_club

    config = MatchGenerationConfig.from_payload(None).hidden_performance_bias.partnership_affinity
    # With no match history the new-team penalty applies in both cases.
    adjustment = compute_partnership_affinity_adjustment(entry, {}, config)
    assert adjustment == Decimal("-5" if has_shared_club else "-10")


@pytest.mark.parametrize(
    ("start_date", "end_date", "has_shared_club"),
    [
        (date(2025, 2, 1), None, True),
        (date(2025, 2, 2), None, False),
        (date(2025, 1, 1), date(2025, 2, 1), False),
        (date(2025, 1, 1), date(2025, 2, 2), True),
    ],
    ids=["starts-on-source-date", "starts-later", "ends-on-source-date", "ends-later"],
)
def test_shared_club_uses_source_batch_membership_boundaries(
    session, start_date, end_date, has_shared_club
):
    entry = _load_club_test_entry(
        session,
        [
            (101, 1, False, date(2025, 1, 1), None),
            (102, 1, False, start_date, end_date),
        ],
    )
    assert entry.has_shared_club is has_shared_club


def _load_club_test_entry(session, memberships):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
        seed_clubs=False,
    )
    for membership_id, (player_id, club_id, is_primary, start_date, end_date) in enumerate(
        memberships, start=1
    ):
        session.add(
            ClubMembership(
                id=membership_id,
                player_id=player_id,
                club_id=club_id,
                membership_type="member",
                start_date=start_date,
                end_date=end_date,
                is_primary=is_primary,
                generation_run_id=1,
            )
        )
    session.flush()
    result = load_validated_tournament_input(
        session,
        submissions=(TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )
    assert result.is_valid
    entry, = result.divisions[0].entries
    return entry


def test_validate_submissions_returns_field_specific_issues(session):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
        country_code="US",
        team_type="mens_doubles",
    )
    _seed_valid_team(
        session,
        team_id=20,
        player_ids=(201, 202),
        ratings=(Decimal("1500"), Decimal("1550")),
        country_code="CA",
        team_type="womens_doubles",
    )

    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="CA", division="mens_doubles"),
                team_id=10,
            ),
            TeamSubmission(
                group_id=2,
                slot=PortfolioSlot(country_code="CA", division="mens_doubles"),
                team_id=20,
            ),
            TeamSubmission(
                group_id=3,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=999,
            ),
        ),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )

    assert not result.is_valid
    assert [(issue.group_id, issue.field, issue.code) for issue in result.issues] == [
        (1, "country_code", "country_mismatch"),
        (2, "division", "division_mismatch"),
        (3, "team_id", "team_not_found"),
    ]
    assert result.divisions == ()


def test_validation_rejects_missing_rating(session):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), None),
    )

    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
        ),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )

    assert [(issue.field, issue.code) for issue in result.issues] == [
        ("team_id", "missing_rating")
    ]


@pytest.mark.parametrize(
    ("tournament_date", "average_rating", "matches", "recent_matches"),
    [
        (date(2026, 1, 1), "1760", 3, 2),
        (date(2026, 1, 15), "1760", 3, 1),
        (date(2026, 2, 1), "1760", 3, 0),
        (date(2025, 12, 15), "1650", 1, 1),
    ],
)
def test_tournament_roster_uses_exclusive_historical_snapshot(
    session, tournament_date, average_rating, matches, recent_matches
):
    _seed_valid_team(session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700")))
    _seed_snapshot_history(session)
    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
        ),
        source_batch_id=3,
        tournament_date=tournament_date,
        recent_pair_window_days=30,
    )

    assert result.is_valid
    entry, = result.divisions[0].entries
    assert entry.average_rating == Decimal(average_rating)
    assert entry.team_total_prior_matches == matches
    assert entry.recent_pair_counts == {(101, 102): recent_matches}


def test_recent_partnership_uses_exact_pair_across_historical_sides(session):
    _seed_valid_team(
        session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700"))
    )
    _seed_valid_team(
        session, team_id=20, player_ids=(103, 104), ratings=(Decimal("1600"), Decimal("1700"))
    )
    session.add(_batch(3, run_id=1, month=date(2025, 12, 1), sequence=3))
    _add_snapshot_match(session, 1, date(2025, 12, 1), 3, 1)
    _add_snapshot_match(
        session, 2, date(2025, 12, 2), 3, 1, player_ids=(102, 101), source_team_id=20
    )
    _add_snapshot_match(session, 3, date(2025, 12, 31), 3, 1)
    _add_snapshot_match(session, 4, date(2026, 1, 1), 3, 1)
    _add_snapshot_match(session, 5, date(2025, 12, 20), 3, 1, player_ids=(101, 103))
    session.add(MatchTeam(id=6, match_id=5, team_number=2, team_score=5, source_team_id=20))
    session.add_all([
        MatchTeamPlayer(id=61, match_team_id=6, player_id=102, player_position=1),
        MatchTeamPlayer(id=62, match_team_id=6, player_id=104, player_position=2),
    ])
    session.flush()

    result = load_validated_tournament_input(
        session,
        submissions=(TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),),
        source_batch_id=3,
        tournament_date=date(2026, 1, 1),
        recent_pair_window_days=30,
    )

    assert result.is_valid
    entry, = result.divisions[0].entries
    assert entry.team_total_prior_matches == 3
    assert entry.recent_pair_counts == {(101, 102): 2}


@pytest.mark.parametrize(
    ("tournament_date", "reverse_roster", "expected_fatigue"),
    [
        (date(2026, 1, 1), False, ("-5", "-15.5")),
        (date(2026, 1, 1), True, ("-5", "-15.5")),
        (date(2026, 1, 15), False, ("0", "0")),
    ],
)
def test_tournament_snapshot_deduplicates_workload_and_averages_player_fatigue(
    session, tournament_date, reverse_roster, expected_fatigue
):
    _seed_valid_team(
        session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700"))
    )
    _seed_valid_team(
        session, team_id=20, player_ids=(103, 104), ratings=(Decimal("1600"), Decimal("1700"))
    )
    _seed_snapshot_history_for_fatigue(session)
    if reverse_roster:
        for membership_id in (101, 102, 201, 202):
            membership = session.get(TeamMembership, membership_id)
            membership.player_position = 3 - membership.player_position
    session.flush()
    config = MatchGenerationConfig.from_payload(None).hidden_performance_bias.fatigue

    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),
            TeamSubmission(2, PortfolioSlot("US", "mens_doubles"), 20),
        ),
        source_batch_id=3,
        tournament_date=tournament_date,
        fatigue_config=config,
    )

    assert result.is_valid
    assert tuple(entry.fatigue_override for entry in result.divisions[0].entries) == tuple(
        Decimal(value) for value in expected_fatigue
    )


def _seed_snapshot_history_for_fatigue(session):
    session.add(_generation_run(2))
    session.add_all([
        _batch(3, run_id=1, month=date(2025, 12, 1), sequence=3),
        _batch(4, run_id=1, month=date(2026, 1, 1), sequence=4),
        _batch(5, run_id=2, month=date(2025, 12, 1), sequence=3),
    ])
    rows = (
        (date(2025, 12, 17), 3, 11, (101, 103), "league"),
        (date(2025, 12, 18), 3, 2, (101, 103), "league"),
        (date(2025, 12, 30), 3, 2, (101, 104), "tournament"),
        (date(2025, 12, 30), 3, 1, (101, 103), "recreational"),
        (date(2025, 12, 29), 3, 13, (102, 104), "league"),
        (date(2025, 12, 31), 3, 0, (101, 102), "league"),
        (date(2026, 1, 1), 3, 2, (101, 102), "league"),
        (date(2025, 12, 31), 4, 10, (101, 103), "league"),
        (date(2025, 12, 31), 5, 10, (101, 103), "league"),
    )
    for match_id, (match_date, batch_id, games, players, match_type) in enumerate(rows, start=1):
        _add_snapshot_match(
            session, match_id, match_date, batch_id, games, player_ids=players, match_type=match_type
        )
    # A player appears on both sides of match 3. Each persisted game counts once for that player.
    session.add(MatchTeam(id=30, match_id=3, team_number=2, team_score=5, source_team_id=20))
    session.add(MatchTeamPlayer(id=301, match_team_id=30, player_id=101, player_position=1))


def test_interactive_validation_does_not_query_player_workload(session):
    _seed_valid_team(
        session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700"))
    )
    _seed_snapshot_history(session)
    statements = []

    def capture_query(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(session.get_bind(), "before_cursor_execute", capture_query)
    issues = validate_tournament_submission(
        session,
        submission=TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),
        source_batch_id=3,
        tournament_date=date(2026, 1, 1),
    )

    assert not issues
    assert all("match_games" not in statement for statement in statements)


@pytest.mark.parametrize(
    ("cumulative", "has_recent_match", "expected_affinity"),
    [
        (0, False, "-10"),
        (10, False, "8"),
        (10, True, "13"),
        (25, False, "12"),
        (25, True, "17"),
    ],
)
def test_recent_partnership_bonus_is_independent_of_cumulative_experience(
    session, cumulative, has_recent_match, expected_affinity
):
    _seed_valid_team(
        session, team_id=10, player_ids=(101, 102), ratings=(Decimal("1600"), Decimal("1700")),
        seed_clubs=False,
    )
    session.add(_batch(3, run_id=1, month=date(2025, 12, 1), sequence=3))
    for match_id in range(1, cumulative + 1):
        match_date = date(2025, 12, 2 if has_recent_match and match_id == 1 else 1)
        _add_snapshot_match(session, match_id, match_date, 3, 1)
    session.flush()
    result = load_validated_tournament_input(
        session,
        submissions=(TeamSubmission(1, PortfolioSlot("US", "mens_doubles"), 10),),
        source_batch_id=3,
        tournament_date=date(2026, 1, 1),
        recent_pair_window_days=30,
    )

    assert result.is_valid
    entry, = result.divisions[0].entries
    assert entry.team_total_prior_matches == cumulative
    assert entry.recent_pair_counts == {(101, 102): int(has_recent_match)}
    baseline = replace(entry, recent_pair_counts={(101, 102): cumulative})
    config = MatchGenerationConfig.from_payload(None).hidden_performance_bias
    affinity = compute_partnership_affinity_adjustment(entry, {}, config.partnership_affinity)
    assert affinity == Decimal(expected_affinity)
    baseline_affinity = compute_partnership_affinity_adjustment(baseline, {}, config.partnership_affinity)
    assert baseline_affinity - affinity == (5 if cumulative and not has_recent_match else 0)
    assert compute_experience_adjustment(entry, entry, {}, config.experience) == (
        compute_experience_adjustment(baseline, entry, {}, config.experience)
    )


def _seed_snapshot_history(session):
    session.add(_generation_run(2))
    session.add_all([
        _batch(3, run_id=1, month=date(2025, 12, 1), sequence=3),
        _batch(4, run_id=1, month=date(2026, 1, 1), sequence=4),
        _batch(5, run_id=2, month=date(2025, 12, 1), sequence=3),
    ])
    # The later-batch and other-run records have eligible dates but ineligible lineage.
    rows = (
        (date(2025, 11, 30), 2, "1600", 1),
        (date(2025, 12, 15), 3, "1790", 1),
        (date(2025, 12, 31), 3, "1820", 2),
        (date(2026, 1, 1), 3, "1900", 1),
        (date(2026, 1, 2), 3, "1910", 1),
        (date(2025, 12, 31), 4, "1920", 1),
        (date(2025, 12, 31), 5, "1930", 1),
    )
    for row_id, (record_date, batch_id, rating, game_count) in enumerate(rows, start=1):
        session.add(PlayerRatingHistory(
            id=row_id, player_id=101, rating_date=record_date, rating_type="doubles",
            rating_value=Decimal(rating), batch_id=batch_id,
        ))
        _add_snapshot_match(session, row_id, record_date, batch_id, game_count)
    session.commit()


def _add_snapshot_match(
    session, match_id, match_date, batch_id, game_count, *,
    player_ids=(101, 102), source_team_id=10, match_type="league",
):
    session.add(Match(id=match_id, match_date=match_date, batch_id=batch_id, match_type=match_type))
    session.add(MatchTeam(
        id=match_id, match_id=match_id, team_number=1, team_score=11, source_team_id=source_team_id,
    ))
    for position, player_id in enumerate(player_ids, start=1):
        session.add(MatchTeamPlayer(
            id=match_id * 10 + position, match_team_id=match_id, player_id=player_id,
            player_position=position,
        ))
    for number in range(1, game_count + 1):
        session.add(MatchGame(
            id=match_id * 100 + number, match_id=match_id, game_number=number,
            team_one_score=11, team_two_score=5, winning_team_number=1, target_score=11, win_by=2,
        ))


def test_lifecycle_events_prefer_reactivation_over_legacy_status(session):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
        team_status="retired",
    )
    session.add(
        TeamLifecycleEvent(
            id=2,
            generation_run_id=1,
            batch_id=2,
            team_id=10,
            event_date=date(2025, 3, 1),
            event_type="reactivated",
        )
    )
    session.commit()

    team = session.get(Team, 10)
    eligibility = team_active_as_of(
        session,
        team,
        tournament_date=date(2025, 3, 15),
    )

    assert eligibility.is_active
    assert eligibility.source == "team_lifecycle_events"


def test_legacy_fallback_handles_retired_team_without_lifecycle(session):
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
        team_status="retired",
        lifecycle_event=False,
    )

    result = load_validated_tournament_input(
        session,
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
        ),
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
    )

    assert [(issue.field, issue.code) for issue in result.issues] == [
        ("team_id", "team_not_active")
    ]


def _seed_valid_team(
    session,
    *,
    team_id: int,
    player_ids: tuple[int, int],
    ratings: tuple[Decimal | None, Decimal | None],
    country_code: str = "US",
    team_type: str = "mens_doubles",
    team_status: str = "active",
    lifecycle_event: bool = True,
    seed_clubs: bool = True,
) -> None:
    if session.get(GenerationRun, 1) is None:
        session.add(_generation_run(1))
        session.add_all(
            [
                _batch(1, run_id=1, month=date(2025, 1, 1), sequence=1),
                _batch(2, run_id=1, month=date(2025, 2, 1), sequence=2),
            ]
        )
    region_id = 1 if country_code == "US" else 2
    region_name = "Austin" if country_code == "US" else "Toronto"
    if session.get(Region, region_id) is None:
        session.add(
            Region(id=region_id, country_code=country_code, region_name=region_name)
        )
    session.add(
        Team(
            id=team_id,
            team_type="competitive",
            team_division=team_type,
            team_status=team_status,
            country_code=country_code,
            formation_date=date(2025, 1, 1),
            generation_run_id=1,
        )
    )
    if lifecycle_event:
        session.add(
            TeamLifecycleEvent(
                id=team_id,
                generation_run_id=1,
                batch_id=1,
                team_id=team_id,
                event_date=date(2025, 1, 1),
                event_type="formed",
            )
        )

    for index, player_id in enumerate(player_ids, start=1):
        session.add(
            Player(
                id=player_id,
                first_name=f"Player{player_id}",
                last_name="Test",
                gender="M",
                birth_date=date(1990, 3, 15),
                home_region_id=region_id,
                registration_date=date(2024, 1, 1),
                player_status="ACTIVE",
                generation_run_id=1,
            )
        )
        session.add(
            TeamMembership(
                id=team_id * 10 + index,
                team_id=team_id,
                player_id=player_id,
                player_position=index,
                joined_date=date(2025, 1, 1),
            )
        )
        if seed_clubs:
            session.add(
                ClubMembership(
                    id=team_id * 10 + index,
                    player_id=player_id,
                    club_id=1,
                    membership_type="member",
                    start_date=date(2025, 1, 1),
                    is_primary=True,
                    generation_run_id=1,
                )
            )
        rating = ratings[index - 1]
        if rating is not None:
            session.add(
                PlayerRatingHistory(
                    id=team_id * 10 + index,
                    player_id=player_id,
                    rating_date=date(2025, 2, 1),
                    rating_type="doubles",
                    rating_value=rating,
                    batch_id=2,
                )
            )
    session.commit()


def _generation_run(run_id: int) -> GenerationRun:
    return GenerationRun(
        id=run_id,
        generation_name=f"run {run_id}",
        seed_value=1,
        simulation_version="test",
        status="succeeded",
    )


def _batch(
    batch_id: int,
    *,
    run_id: int,
    month: date,
    sequence: int,
    status: str = "succeeded",
) -> MonthlyBatch:
    return MonthlyBatch(
        id=batch_id,
        generation_run_id=run_id,
        batch_month=month,
        batch_sequence=sequence,
        batch_type="historical_initial",
        processing_status=status,
    )


def _schema_ddls() -> tuple[str, ...]:
    return (
        """
        CREATE TABLE generation_runs (
            id integer primary key,
            generation_name varchar(255) not null,
            seed_value bigint not null,
            simulation_version varchar(100),
            parameter_snapshot text,
            started_at datetime,
            completed_at datetime,
            status varchar(30) not null default 'succeeded',
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE monthly_batches (
            id integer primary key,
            generation_run_id bigint not null,
            batch_month date not null,
            batch_sequence integer not null,
            batch_type varchar(30) not null default 'historical_initial',
            active_player_count_start integer,
            new_player_count integer,
            active_player_count_end integer,
            match_count_generated integer,
            rating_update_count integer,
            assessment_update_count integer,
            processing_status varchar(30) not null default 'succeeded',
            started_at datetime,
            completed_at datetime,
            error_message text,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE regions (
            id integer primary key,
            country_code varchar(10) not null,
            region_type varchar(20),
            region_name varchar(255) not null,
            state_province_code varchar(10),
            population bigint,
            selection_probability numeric(12, 8),
            competitiveness_multiplier numeric(8, 4) default 1.0,
            latitude numeric(10, 6),
            longitude numeric(10, 6),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE players (
            id integer primary key,
            external_player_key varchar(32) not null default (lower(hex(randomblob(16)))) unique,
            first_name varchar(100) not null,
            last_name varchar(100) not null,
            gender varchar(20),
            birth_date date not null,
            dominant_hand varchar(10),
            home_region_id bigint,
            registration_date date not null,
            initial_skill_seed numeric(8, 4),
            player_status varchar(30) not null default 'ACTIVE',
            generation_run_id bigint,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE teams (
            id integer primary key,
            team_type varchar(30) not null default 'competitive',
            team_division varchar(50) not null default 'open_doubles',
            team_status varchar(30) default 'active',
            country_code varchar(2),
            formation_date date not null,
            dissolution_date date,
            chemistry_score numeric(8, 4),
            persistence_probability numeric(5, 4),
            generation_run_id bigint,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE team_memberships (
            id integer primary key,
            team_id bigint not null,
            player_id bigint not null,
            player_position integer not null,
            joined_date date not null,
            left_date date,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE team_lifecycle_events (
            id integer primary key,
            generation_run_id bigint not null,
            batch_id bigint not null,
            team_id bigint not null,
            event_date date not null,
            event_type varchar(30) not null,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE player_rating_history (
            id integer primary key,
            player_id bigint not null,
            rating_date date not null,
            rating_type varchar(50) not null,
            rating_value numeric(8, 3) not null,
            confidence_score numeric(8, 3),
            volatility_score numeric(8, 3),
            expected_performance numeric(8, 3),
            regional_adjustment_factor numeric(8, 4),
            global_percentile numeric(5, 2),
            match_count_used integer,
            calculation_version varchar(50),
            batch_id bigint not null,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE club_memberships (
            id integer primary key,
            player_id bigint not null,
            club_id bigint not null,
            membership_type varchar(50),
            start_date date not null,
            end_date date,
            is_primary boolean default true,
            generation_run_id bigint,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE matches (
            id integer primary key,
            tournament_id bigint,
            match_date date not null,
            region_id bigint,
            match_type varchar(50) not null,
            court_type varchar(50),
            match_format varchar(50),
            winning_team_id bigint,
            predicted_winning_team_number integer,
            predicted_win_probability numeric(8, 4),
            total_points_played integer,
            expected_competitiveness numeric(8, 3),
            simulation_noise_factor numeric(8, 3),
            batch_id bigint not null,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE match_teams (
            id integer primary key,
            match_id bigint not null,
            team_number integer not null,
            team_score integer not null,
            expected_win_probability numeric(8, 4),
            average_team_rating numeric(8, 3),
            pairing_source varchar(30),
            source_team_id bigint not null,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE match_team_players (
            id integer primary key,
            match_team_id bigint not null,
            player_id bigint not null,
            player_position integer,
            player_rating_at_match numeric(8, 3),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE match_games (
            id integer primary key,
            match_id bigint not null,
            game_number integer not null,
            team_one_score integer not null,
            team_two_score integer not null,
            winning_team_number integer not null,
            target_score integer not null,
            win_by integer not null,
            expected_team_one_score_share numeric(8, 4),
            actual_team_one_score_share numeric(8, 4),
            expected_team_one_score numeric(8, 3),
            expected_team_two_score numeric(8, 3),
            score_noise_factor numeric(8, 3),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
    )
