"""Tests for tournament service persistence workflows."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
import re
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models import (  # noqa: E402
    JobStatus,
    MonthlyBatch,
    Region,
    TournamentDivisionResult,
    TournamentEvent,
    TournamentGroupResult,
    TournamentOfficialGame,
    TournamentOfficialMatch,
    TournamentSimulationRun,
    TournamentSubmission,
    TournamentTeamResult,
)
from app.generators.games import SimulatedMatchGames, score_share  # noqa: E402
from app.tournament_simulation import (  # noqa: E402
    PortfolioSlot,
    StudentGroup,
    TeamSubmission,
    TournamentService,
)
from app.tournament_simulation.monte_carlo import (  # noqa: E402
    MonteCarloGroupAggregate,
    MonteCarloResult,
    MonteCarloTeamAggregate,
)
import app.tournament_simulation.service as service_module  # noqa: E402
import app.tournament_simulation.round_robin_simulator as round_robin_simulator  # noqa: E402
import app.web.routes as tournament_routes  # noqa: E402
from test_tournament_team_loader import _schema_ddls, _seed_snapshot_history, _seed_valid_team  # noqa: E402
from app.web.routes import _latest_tournament_form_state  # noqa: E402


@pytest.fixture()
def session_factory():
    engine = create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as conn:
        for ddl in (*_schema_ddls(), *_service_schema_ddls()):
            conn.exec_driver_sql(ddl)
    return sessionmaker(bind=engine, autoflush=False, future=True)


@pytest.fixture()
def session(session_factory):
    db_session = session_factory()
    try:
        yield db_session
    finally:
        db_session.close()


def test_service_creates_event_and_validates_persisted_submissions(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)

    validation = service.validate_event(event_id=creation.event.id, session=session)

    assert validation.is_valid
    assert creation.event.id is not None
    assert session.scalar(select(func.count()).select_from(TournamentSubmission)) == 2
    statuses = session.execute(select(TournamentSubmission.validation_status)).all()
    assert {status for (status,) in statuses} == {"valid"}


def test_tournament_form_retains_saved_date(session):
    _seed_two_valid_teams(session)
    creation = _create_event(TournamentService(), session)

    state = _latest_tournament_form_state(
        session,
        snapshot=SimpleNamespace(generation_run_summary=None),
        source_batch=session.get(MonthlyBatch, 2),
        event_id=creation.event.id,
    )

    assert state["tournament_date"] == "2025-03-15"


def test_saved_tournament_launch_readiness_survives_reload_and_execution(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    event = _create_event(service, session).event
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(generation_run_id=1, generation_name="Test run"),
    )

    def context(**kwargs):
        return tournament_routes._build_tournament_template_context(session, snapshot=snapshot, **kwargs)

    assert not context()["tournament_saved_ready"]
    service.validate_event(event_id=event.id, session=session)
    session.commit()
    saved = context()
    assert saved["tournament_saved_ready"] and not saved["tournament_submission_dirty"]
    edited = context(form_state={**saved["tournament_form_state"], "group_names": {"1": "Edited"}})
    assert edited["tournament_submission_dirty"]
    service.run_monte_carlo(event_id=event.id, iterations=2, seed=42, session=session)
    session.commit()
    reloaded = context()
    assert reloaded["tournament_saved_ready"] and not reloaded["tournament_submission_dirty"]
    submission = session.scalars(select(TournamentSubmission)).first()
    submission.validation_status = "invalid"
    session.commit()
    assert not context()["tournament_saved_ready"]


def test_tournament_form_saves_current_configuration_as_a_snapshot(session, monkeypatch):
    _seed_two_valid_teams(session)
    for team_id, country, division in (
        (30, "US", "womens_doubles"), (40, "CA", "womens_doubles"),
        (50, "US", "mixed_doubles"), (60, "CA", "mixed_doubles"),
    ):
        _seed_valid_team(
            session, team_id=team_id, player_ids=(team_id * 10 + 1, team_id * 10 + 2),
            ratings=(Decimal("1500"), Decimal("1600")), country_code=country, team_type=division,
        )
    slots = {
        ("US", "mens_doubles"): 10, ("CA", "mens_doubles"): 20,
        ("US", "womens_doubles"): 30, ("CA", "womens_doubles"): 40,
        ("US", "mixed_doubles"): 50, ("CA", "mixed_doubles"): 60,
    }
    form = json.dumps({
        "group_count": 2,
        "team_ids": {
            f"group_{group}_{country}_{division}": team_id
            for group in (1, 2)
            for (country, division), team_id in slots.items()
        },
    })
    selected = SimpleNamespace(config_payload=_event_settings(enabled=False))
    lifecycle = SimpleNamespace(load_current_valid_version=lambda session: selected)
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(generation_run_id=1, generation_name="Test run"),
    )
    queries = SimpleNamespace(get_control_panel_snapshot=lambda session: snapshot)
    templates = SimpleNamespace(TemplateResponse=lambda request, name, context: context)
    monkeypatch.setattr(tournament_routes, "get_templates", lambda: templates)
    save = next(
        route.endpoint for route in tournament_routes.build_control_panel_router().routes
        if route.path == "/control/tournaments/submissions/save"
    )

    for enabled in (False, True):
        selected.config_payload = _event_settings(enabled=enabled)
        if enabled:
            revision = json.loads(form)
            revision["group_names"] = {"1": "Revised Group 1"}
            form = json.dumps(revision)
        context = save(
            request=None, event_name=f"Class Tournament {enabled}", tournament_date="2025-03-15",
            tournament_payload_json=form, session=session, queries=queries,
            tournament_service=TournamentService(), lifecycle=lifecycle,
        )
        assert context["saved_tournament_event_id"], context["tournament_save_error"]
        assert set(context["tournament_form_state"]["team_validation"].values()) == {"valid"}
        if not enabled:
            TournamentService().run_official(
                event_id=context["saved_tournament_event_id"], seed=22, session=session,
            )
            session.commit()
        else:
            assert context["tournament_form_state"]["group_names"]["1"] == "Revised Group 1"
            assert context["official_run"] is None
            assert context["previous_result_types"] == {"official"}

    events = session.scalars(select(TournamentEvent).order_by(TournamentEvent.id)).all()
    assert [event.config_snapshot for event in events] == [
        _event_settings(enabled=False), _event_settings(enabled=True),
    ]


@pytest.mark.parametrize("mode", ("monte_carlo", "official"))
@pytest.mark.parametrize("enabled", (False, True))
def test_tournament_execution_applies_saved_configuration(session, monkeypatch, mode, enabled):
    _seed_two_valid_teams(session)
    service = TournamentService()
    settings = _event_settings(enabled=enabled)
    creation = _create_event(service, session, config_snapshot=settings)
    session.commit()
    simulate = round_robin_simulator.simulate_tournament_match
    matches = []

    def capture_match(*args, **kwargs):
        match = simulate(*args, **kwargs)
        assert kwargs["config"].game_config.win_by_two_rule_enabled is False
        matches.append(match)
        return match

    monkeypatch.setattr(round_robin_simulator, "simulate_tournament_match", capture_match)
    run = getattr(service, f"run_{mode}")
    options = {"iterations": 1} if mode == "monte_carlo" else {}
    start = run(event_id=creation.event.id, seed=22, session=session, **options)

    assert start.simulation_run.status == "succeeded"
    assert start.simulation_run.config_snapshot == settings
    match, = matches
    assert match.probability.applied_hidden_bias is enabled
    if not enabled:
        assert match.probability.final_probability == match.probability.visible_probability
    assert [game.target_score for game in match.games.games] == [15] * 5


def _event_settings(*, enabled: bool) -> dict:
    return {
        "games_and_scores": {
            "game_target_score": 15,
            "games_per_match": {"tournament": 5},
            "win_by_two_rule_enabled": False,
        },
        "hidden_performance_bias": {"enabled": enabled},
    }


@pytest.mark.parametrize(
    ("mode", "iterations"), (("monte_carlo", 1), ("monte_carlo", 5), ("official", 1))
)
def test_tournament_execution_loads_completed_snapshot(session, monkeypatch, mode, iterations):
    _seed_two_valid_teams(session)
    session.get(Region, 1).state_province_code = "TX"
    session.get(Region, 2).state_province_code = "ON"
    _seed_snapshot_history(session)
    service = TournamentService()
    creation = _create_event(
        service,
        session,
        source_batch_id=3,
        tournament_date=date(2026, 1, 1),
        config_snapshot={
            "matchmaking": {"rematch_penalty_window_days": 1},
            "hidden_performance_bias": {
                "enabled": True,
                "fatigue": {
                    "window_days": 2,
                    "points_per_recent_game": 3,
                    "max_rating_penalty": 5,
                    "recovery_days_threshold": 2,
                },
                "regional_strength": {"map": {"Texas": 12, "Ontario": 7}},
            },
        },
    )
    load = service_module.load_validated_tournament_input
    loaded_entries = []
    activity_queries = []

    def capture_snapshot(*args, **kwargs):
        snapshot = load(*args, **kwargs)
        loaded_entries.extend(snapshot.divisions[0].entries)
        return snapshot

    def capture_activity_query(_connection, _cursor, statement, _parameters, _context, _executemany):
        if "FROM match_teams " in statement:
            activity_queries.append("match_teams")
        elif "FROM match_games " in statement:
            activity_queries.append("match_games")

    monkeypatch.setattr(service_module, "load_validated_tournament_input", capture_snapshot)
    event.listen(session.get_bind(), "before_cursor_execute", capture_activity_query)
    if mode == "monte_carlo":
        start = service.run_monte_carlo(
            event_id=creation.event.id, iterations=iterations, seed=22, session=session,
        )
    else:
        start = service.run_official(event_id=creation.event.id, seed=22, session=session)

    assert start.simulation_run.status == "succeeded"
    assert activity_queries == ["match_teams", "match_games"]
    american_entry, canadian_entry = loaded_entries
    assert american_entry.average_rating == Decimal("1760")
    assert american_entry.team_total_prior_matches == 3
    assert american_entry.recent_pair_counts == {(101, 102): 1}
    assert american_entry.fatigue_override == Decimal("-5")
    assert american_entry.regional_strength_override == Decimal("12")
    assert canadian_entry.average_rating == Decimal("1525")
    assert canadian_entry.team_total_prior_matches == 0
    assert canadian_entry.fatigue_override == Decimal("0")
    assert canadian_entry.regional_strength_override == Decimal("7")


def test_monte_carlo_run_persists_aggregate_results_and_summary(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)

    start = service.run_monte_carlo(
        event_id=creation.event.id,
        iterations=5,
        seed=22,
        session=session,
    )
    summary = service.latest_summary(event_id=creation.event.id, session=session)

    assert start.simulation_run.status == "succeeded"
    assert start.job_status.status == "succeeded"
    assert session.scalar(select(func.count()).select_from(TournamentTeamResult)) == 2
    assert {row["team_id"]: row["slot_country_code"] for row in summary["team_results"]} == {
        10: "US",
        20: "CA",
    }
    assert session.scalar(select(func.count()).select_from(TournamentGroupResult)) == 2
    assert session.scalar(select(func.count()).select_from(TournamentDivisionResult)) == 1
    assert summary["simulation_run_id"] == start.simulation_run.id
    assert summary["run_type"] == "monte_carlo"
    assert summary["division_results"][0]["slot_country_code"] == "ALL"


def test_official_run_persists_match_and_game_results(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)

    start = service.run_official(
        event_id=creation.event.id,
        seed=22,
        session=session,
    )
    official_match = session.execute(select(TournamentOfficialMatch)).scalar_one()
    detail = service.official_match_detail(
        official_match_id=official_match.id,
        session=session,
    )

    assert start.simulation_run.status == "succeeded"
    team_countries = session.execute(
        select(TournamentTeamResult.team_id, TournamentTeamResult.slot_country_code)
    ).all()
    assert dict(team_countries) == {10: "US", 20: "CA"}
    division = session.execute(select(TournamentDivisionResult)).scalar_one()
    assert (division.slot_country_code, division.unique_team_count) == ("ALL", 2)
    assert official_match.simulation_run_id == start.simulation_run.id
    assert official_match.slot_country_code == "ALL"
    assert session.scalar(select(func.count()).select_from(TournamentOfficialGame)) == 3
    assert detail["match_number"] == 1
    assert detail["slot_country_code"] == "ALL"
    assert len(detail["games"]) == 3


def test_official_and_one_iteration_monte_carlo_agree_on_exact_group_ties(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = service.create_event(
        event_name="Group tie fixture",
        source_batch_id=2,
        tournament_date=date(2025, 3, 15),
        student_groups=(StudentGroup(1, "First form group"), StudentGroup(9, "Later form group")),
        submissions=tuple(
            TeamSubmission(group_id, PortfolioSlot(country, "mens_doubles"), team_id)
            for group_id in (1, 9)
            for country, team_id in (("US", 10), ("CA", 20))
        ),
        session=session,
    )

    official = service.run_official(event_id=creation.event.id, seed=3, session=session)
    monte = service.run_monte_carlo(
        event_id=creation.event.id, iterations=1, seed=3, session=session
    )
    groups = sorted(creation.student_groups, key=lambda group: group.id)
    assert [(group.id, group.external_group_key) for group in groups] == [(1, "1"), (2, "9")]
    rows = session.scalars(select(TournamentGroupResult)).all()
    official_rows = {
        row.student_group_id: row for row in rows if row.simulation_run_id == official.simulation_run.id
    }
    monte_rows = {
        row.student_group_id: row for row in rows if row.simulation_run_id == monte.simulation_run.id
    }
    assert {group_id: row.final_rank for group_id, row in official_rows.items()} == {1: 2, 2: 1}
    assert official_rows[1].official_score == official_rows[2].official_score
    for group_id, row in official_rows.items():
        aggregate = monte_rows[group_id]
        assert aggregate.expected_score == row.official_score
        assert aggregate.average_rank == row.final_rank
        assert aggregate.rank_distribution == {str(row.final_rank): 1}


def test_official_launch_form_shows_status_and_independent_results(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    event_id = _create_event(service, session).event.id
    service.validate_event(event_id=event_id, session=session)
    start = next(
        route.endpoint for route in tournament_routes.build_control_panel_router().routes
        if route.path == "/control/tournaments/{event_id}/official/start"
    )
    template = tournament_routes.get_templates().get_template("partials/tournament_official_panel.html")
    ready = template.render(tournament_routes._official_tournament_panel_context(session, event_id=event_id))
    assert f'hx-post="/control/tournaments/{event_id}/official/start"' in ready
    assert "hx-confirm=" in ready
    assert 'name="seed"' in ready

    queued = []
    background_runner = SimpleNamespace(submit=lambda fn, **kwargs: queued.append(kwargs))
    request = Request({"type": "http", "method": "POST", "path": f"/control/tournaments/{event_id}/official/start"})
    launch = dict(
        event_id=event_id, request=request, launch=({"seed": "23"}, True),
        session=session, tournament_service=service, background_runner=background_runner,
    )
    pending = start(**launch).body.decode()
    assert "Pending" in pending and 'hx-trigger="load"' in pending
    assert 'data-official-active="true"' in pending and "disabled" in pending

    duplicate = start(**launch).body.decode()
    assert "already in progress" in duplicate
    assert len(queued) == 1
    run_id = queued[0]["simulation_run_id"]
    service._execute_run(simulation_run_id=run_id, session=session)
    session.commit()
    monte = service.run_monte_carlo(event_id=event_id, iterations=1, seed=1, session=session)
    service.register_monte_carlo_run(event_id=event_id, iterations=2, seed=2, session=session)
    service.register_official_run(event_id=event_id, seed=24, session=session)
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(generation_run_id=1, generation_name="Test run"),
    )
    context = tournament_routes._build_tournament_template_context(session, snapshot=snapshot)
    assert context["tournament_results_mode"] == "monte_carlo"
    assert context["tournament_results_summary"]["simulation_run_id"] == monte.simulation_run.id
    official = context["tournament_official_results"]
    assert (official["simulation_run_id"], official["seed"]) == (run_id, 23)
    assert all(
        sum(
            row["champion_points"] + row["runner_up_points"] + row["match_win_points"]
            for row in group["contributions"]
        ) == Decimal(group["official_score"])
        for group in official["group_results"]
    )
    games = official["division_results"][0]["matches"][0]["games"]
    assert [(g.team_one_score, g.team_two_score) for g in games.values()] == [
        (g.team_one_score, g.team_two_score)
        for g in session.scalars(select(TournamentOfficialGame).order_by(TournamentOfficialGame.game_number))
    ]
    panels = tournament_routes.get_templates().get_template("partials/tournament_simulation_panels.html")
    rendered = panels.render(context)
    assert 'data-results-mode="official" hidden' in rendered
    assert '<summary><h5>Division standings</h5></summary>' in rendered
    assert "Overall consulting group standings" in rendered
    assert "Group 1" in rendered and "Group 2" in rendered
    assert rendered.count("Showing the last completed run below.") == 2
    monte_markup = rendered.split('id="tournament-monte-carlo-panel"', 1)[1].split("</section>", 1)[0]
    official_markup = rendered.split('id="tournament-official-panel"', 1)[1].split("</section>", 1)[0]
    assert 'hx-indicator="#tournament-monte-carlo-launching"' in monte_markup
    assert 'hx-indicator="#tournament-official-launching"' in official_markup
    assert "Submitting official" not in monte_markup and "Submitting Monte Carlo" not in official_markup
    assert 'class="htmx-indicator"' not in monte_markup + official_markup
    assert "Match<br>Wins" in rendered and "Point<br>Differential" in rendered
    assert "Game<br>3" in rendered and rendered.count('data-game-number="3"') == 2
    assert 'class="result-table result-matches"' in rendered
    assert all(f"<td>{Decimal(group['official_score']):.0f}</td>" in rendered for group in official["group_results"])
    dirty = panels.render({**context, "tournament_submission_dirty": True})
    assert 'id="tournament-results-content" style="display:none' in dirty


def test_results_render_all_twelve_teams_six_groups_and_match_blocks(session):
    service = TournamentService()
    groups = tuple(StudentGroup(group_id, f"Consulting Group {group_id}") for group_id in range(1, 7))
    submissions = []
    for group in groups:
        for offset, country in enumerate(("CA", "US")):
            team_id = 100 + 2 * group.id + offset
            _seed_valid_team(
                session, team_id=team_id, player_ids=(team_id * 2, team_id * 2 + 1),
                ratings=(Decimal(1500 + team_id), Decimal(1510 + team_id)), country_code=country,
            )
            submissions.append(TeamSubmission(group.id, PortfolioSlot(country, "mens_doubles"), team_id))
    event = service.create_event(
        event_name="Reporting completeness", source_batch_id=2, tournament_date=date(2025, 3, 15),
        student_groups=groups, submissions=tuple(submissions), session=session,
    ).event
    service.run_monte_carlo(event_id=event.id, iterations=1, seed=22, session=session)
    service.run_official(event_id=event.id, seed=23, session=session)
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(generation_run_id=1, generation_name="Test run"),
    )
    context = tournament_routes._build_tournament_template_context(session, snapshot=snapshot)
    template = tournament_routes.get_templates().get_template("partials/tournament_simulation_panels.html")
    markup = template.render(context)
    monte, official = markup.split('data-results-mode="official"', 1)
    official_standings = official.split("<summary>Match results", 1)[0].split('aria-label="Men’s doubles standings"', 1)[1]
    official_leaderboard = official.split('aria-label="Overall consulting group standings"', 1)[1].split("</table>", 1)[0]
    monte_standings = monte.split('aria-label="Championship and medal probabilities"', 1)[1].split("</table>", 1)[0]
    monte_leaderboard = monte.split('aria-label="Consulting group leaderboard"', 1)[1].split("</table>", 1)[0]
    for submission in submissions:
        assert f'>{submission.team_id}</th>' in official_standings
        assert f'>Team {submission.team_id}</th>' in monte_standings
    for group in groups:
        assert f">{group.name}</th>" in official_leaderboard
        assert f">{group.name}</th>" in monte_leaderboard

    matches = re.findall(r'<tbody class="result-match-block" data-official-match-id="(\d+)">(.*?)</tbody>', official, re.S)
    assert len(matches) == 66
    for match_id, block in matches:
        persisted = service.official_match_detail(official_match_id=int(match_id), session=session)
        rows = re.findall(r"<tr[^>]*>.*?</tr>", block, re.S)
        assert len(rows) == 2 and block.count('scope="rowgroup" rowspan="2"') == 1
        assert block.count('class="result-winner"') == 1
        for row, team_id, score_key in zip(
            rows,
            (persisted["team_one_id"], persisted["team_two_id"]),
            ("team_one_score", "team_two_score"),
        ):
            assert ('class="result-winner"' in row) == (team_id == persisted["winning_team_id"])
            assert re.findall(r'data-game-number="(\d+)">(\d+)</td>', row) == [
                (str(game["game_number"]), str(game[score_key])) for game in persisted["games"]
            ]
    assert official.count('<tbody class="result-match-gap"') == 65
    disclosures = re.findall(r'<details[^>]*data-result-disclosure="([^"]+)"[^>]*>', official)
    assert disclosures == [
        "official-leaderboard", *(f"official-group-{i}" for i in range(1, 7)),
        "official-divisions", "official-matches-mens_doubles",
    ]


def _shared_division_results_fixture(session, monkeypatch):
    service = TournamentService()
    team_slots = {}
    for division, team_ids in (
        ("mens_doubles", range(10, 14)),
        ("womens_doubles", range(20, 24)),
    ):
        for team_id in team_ids:
            country = "US" if team_id % 2 == 0 else "CA"
            _seed_valid_team(
                session, team_id=team_id, player_ids=(team_id * 10, team_id * 10 + 1),
                ratings=(Decimal("1500"), Decimal("1500")), country_code=country,
                team_type=division,
            )
            team_slots[team_id] = PortfolioSlot(country, division)

    creation = service.create_event(
        event_name="Shared sporting ranks", source_batch_id=2, tournament_date=date(2025, 3, 15),
        student_groups=tuple(StudentGroup(i, f"Consulting Group {i}") for i in (1, 2, 3)),
        submissions=tuple(
            TeamSubmission(group_id, team_slots[team_id], team_id)
            for group_id, selections in (
                (1, (10, 11, 20, 21)), (2, (12, 13, 22, 23)), (3, (10, 13, 20, 23)),
            )
            for team_id in selections
        ),
        session=session,
    )
    simulate_match = round_robin_simulator.simulate_tournament_match

    def circular_results(rng, *, team_one, team_two, config):
        original = simulate_match(rng, team_one=team_one, team_two=team_two, config=config)
        # Two three-team cycles, one for first place and one for second place.
        one_wins = (team_one.id, team_two.id) not in {(10, 12), (21, 23)}
        scores = ((11, 8), (8, 11), (11, 8)) if one_wins else ((8, 11), (11, 8), (8, 11))
        games = tuple(
            replace(
                game, team_one_score=one, team_two_score=two,
                winning_team_number=1 if one > two else 2,
                actual_team_one_score_share=score_share(one, two),
            )
            for game, (one, two) in zip(original.games.games, scores, strict=True)
        )
        one_games, two_games = (2, 1) if one_wins else (1, 2)
        return replace(
            original, winning_team_id=team_one.id if one_wins else team_two.id,
            losing_team_id=team_two.id if one_wins else team_one.id,
            team_one_games_won=one_games, team_two_games_won=two_games,
            team_one_points=sum(one for one, _ in scores), team_two_points=sum(two for _, two in scores),
            games=SimulatedMatchGames(one_games, two_games, games),
        )

    monkeypatch.setattr(round_robin_simulator, "simulate_tournament_match", circular_results)
    event_id = creation.event.id
    monte = service.run_monte_carlo(event_id=event_id, iterations=1, seed=22, session=session)
    official = service.run_official(event_id=event_id, seed=22, session=session)
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(generation_run_id=1, generation_name="Synthetic fixture"),
    )
    context = tournament_routes._build_tournament_template_context(session, snapshot=snapshot)
    return official.simulation_run.id, monte.simulation_run.id, context


def test_shared_division_results_persist_and_render_in_both_modes(session, monkeypatch):
    official_id, monte_id, context = _shared_division_results_fixture(session, monkeypatch)
    official = context["tournament_official_results"]
    men, women = official["division_results"]
    assert [[(team["team_id"], team["final_rank"]) for team in row["standings"]] for row in (men, women)] == [
        [(10, 1), (11, 1), (12, 1), (13, 4)],
        [(20, 1), (21, 2), (22, 2), (23, 2)],
    ]
    assert men["champion_team_id"] is None
    assert women["champion_team_id"] == 20
    assert not men["runners_up"]
    assert [team["team_id"] for team in men["champions"]] == [10, 11, 12]
    assert [team["team_id"] for team in women["runners_up"]] == [21, 22, 23]
    official_divisions = session.scalars(
        select(TournamentDivisionResult).where(TournamentDivisionResult.simulation_run_id == official_id)
    ).all()
    assert {row.slot_division: [team["rank"] for team in row.summary_payload["standings"]]
            for row in official_divisions} == {"mens_doubles": [1, 1, 1, 4], "womens_doubles": [1, 2, 2, 2]}

    monte_rows = session.scalars(
        select(TournamentTeamResult).where(TournamentTeamResult.simulation_run_id == monte_id)
    ).all()
    assert {team.team_id: team.average_finish for team in monte_rows} == {
        team["team_id"]: team["final_rank"] for team in official["team_results"]
    }
    assert sum(team.championship_probability for team in monte_rows if team.slot_division == "mens_doubles") == 3
    assert {team.team_id: team.top_three_probability for team in monte_rows} == {
        team["team_id"]: int(team["final_rank"] <= 3) for team in official["team_results"]
    }
    assert [(row["group_name"], row["final_rank"], Decimal(row["official_score"]), row["champion_count"],
             row["runner_up_count"]) for row in official["group_results"]] == [
        ("Consulting Group 1", 1, 44, 3, 1),
        ("Consulting Group 3", 2, 32, 2, 1),
        ("Consulting Group 2", 3, 26, 1, 2),
    ]
    monte_groups = {row["student_group_id"]: row for row in context["tournament_results_summary"]["group_results"]}
    for group in official["group_results"]:
        assert Decimal(monte_groups[group["student_group_id"]]["average_rank"]) == group["final_rank"]
        assert Decimal(monte_groups[group["student_group_id"]]["expected_score"]) == Decimal(group["official_score"])
        for credit in group["contributions"]:
            assert credit["champion_points"] == (10 if credit["team"]["final_rank"] == 1 else 0)
            assert credit["runner_up_points"] == (6 if credit["team"]["final_rank"] == 2 else 0)

    panels = tournament_routes.get_templates().get_template("partials/tournament_simulation_panels.html")
    html = panels.render(context)
    assert html.count("<strong>Joint champion</strong>") == 3
    assert html.count("<strong>Joint runner-up</strong>") == 3
    assert html.count("No runner-up · second place skipped") == 1
    assert html.count('data-game-number="3"') == 24


@pytest.mark.parametrize("status", ("pending", "running"))
def test_official_run_blocks_duplicate_registration(session, status):
    _seed_two_valid_teams(session)
    service = TournamentService()
    event_id = _create_event(service, session).event.id
    run = service.register_official_run(event_id=event_id, seed=1, session=session).simulation_run
    run.status = status
    session.commit()

    with pytest.raises(ValueError, match="already in progress"):
        service.register_official_run(event_id=event_id, seed=2, session=session)


@pytest.mark.parametrize(
    ("team_slots", "message"),
    [
        ({10: ("US", "mens_doubles")}, "Missing verified country for team 20"),
        (
            {10: ("US", "mens_doubles"), 20: ("ALL", "mens_doubles")},
            "Invalid verified country 'ALL' for team 20",
        ),
    ],
    ids=("missing-country", "invalid-country"),
)
def test_official_run_rejects_unverified_team_country(session, monkeypatch, team_slots, message):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)
    monkeypatch.setattr(service_module, "_team_slots", lambda validation: team_slots)

    with pytest.raises(ValueError, match=message):
        service.run_official(event_id=creation.event.id, seed=22, session=session)

    assert session.scalar(select(func.count()).select_from(TournamentTeamResult)) == 0
    assert session.scalar(select(func.count()).select_from(TournamentDivisionResult)) == 0


def test_register_run_creates_pending_job_for_background_execution(session):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)

    start = service.register_monte_carlo_run(
        event_id=creation.event.id,
        iterations=10,
        seed=7,
        session=session,
    )

    assert start.simulation_run.status == "pending"
    assert start.job_status.status == "pending"
    assert session.get(TournamentSimulationRun, start.simulation_run.id) is not None
    assert session.get(JobStatus, start.job_status.id) is not None


def test_execute_run_commits_intermediate_monte_carlo_progress(session, session_factory, monkeypatch):
    _seed_two_valid_teams(session)
    service = TournamentService()
    creation = _create_event(service, session)
    start = service.register_monte_carlo_run(
        event_id=creation.event.id,
        iterations=10,
        seed=7,
        session=session,
    )
    session.commit()

    observed_progress: list[tuple[str, str | None]] = []

    def fake_run_monte_carlo(
        divisions,
        *,
        simulation_config,
        scoring_config,
        iterations,
        progress_callback=None,
        stable_group_ids=None,
    ):
        assert iterations == 10
        assert progress_callback is not None
        assert stable_group_ids == {1: 1, 2: 2}
        progress_callback(5, 10)
        probe_session = session_factory()
        try:
            job = probe_session.get(JobStatus, start.job_status.id)
            observed_progress.append((str(job.percent_complete), job.current_message))
        finally:
            probe_session.close()
        return MonteCarloResult(
            iterations=10,
            team_results=(
                MonteCarloTeamAggregate(
                    team_id=10,
                    championship_probability=Decimal("0.500"),
                    top_three_probability=Decimal("1.000"),
                    average_finish=Decimal("1.500"),
                    win_percentage=Decimal("0.600"),
                    upset_count=0,
                ),
                MonteCarloTeamAggregate(
                    team_id=20,
                    championship_probability=Decimal("0.500"),
                    top_three_probability=Decimal("1.000"),
                    average_finish=Decimal("1.500"),
                    win_percentage=Decimal("0.400"),
                    upset_count=0,
                ),
            ),
            group_results=(
                MonteCarloGroupAggregate(
                    group_id=1,
                    expected_score=Decimal("10.000"),
                    average_rank=Decimal("1.000"),
                    rank_distribution={1: 10},
                ),
                MonteCarloGroupAggregate(
                    group_id=2,
                    expected_score=Decimal("8.000"),
                    average_rank=Decimal("2.000"),
                    rank_distribution={2: 10},
                ),
            ),
        )

    monkeypatch.setattr(service_module, "run_monte_carlo", fake_run_monte_carlo)

    service._execute_run(simulation_run_id=start.simulation_run.id, session=session)

    assert observed_progress == [
        ("52.50", "Monte Carlo iteration 5/10 completed.")
    ]


def _seed_two_valid_teams(session) -> None:
    _seed_valid_team(
        session,
        team_id=10,
        player_ids=(101, 102),
        ratings=(Decimal("1600"), Decimal("1700")),
    )
    _seed_valid_team(
        session,
        team_id=20,
        player_ids=(201, 202),
        ratings=(Decimal("1500"), Decimal("1550")),
        country_code="CA",
    )


def _create_event(
    service: TournamentService,
    session,
    *,
    source_batch_id: int = 2,
    tournament_date: date = date(2025, 3, 15),
    config_snapshot: dict | None = None,
):
    return service.create_event(
        event_name="Class Tournament",
        source_batch_id=source_batch_id,
        tournament_date=tournament_date,
        config_snapshot=config_snapshot,
        student_groups=(
            StudentGroup(id=1, name="Group 1"),
            StudentGroup(id=2, name="Group 2"),
        ),
        submissions=(
            TeamSubmission(
                group_id=1,
                slot=PortfolioSlot(country_code="US", division="mens_doubles"),
                team_id=10,
            ),
            TeamSubmission(
                group_id=2,
                slot=PortfolioSlot(country_code="CA", division="mens_doubles"),
                team_id=20,
            ),
        ),
        session=session,
    )


def _service_schema_ddls() -> tuple[str, ...]:
    return (
        """
        CREATE TABLE job_status (
            id integer primary key autoincrement,
            job_type varchar(50) not null,
            job_id varchar(100) not null unique,
            status varchar(30) not null default 'pending',
            current_phase varchar(100),
            percent_complete numeric(5, 2),
            current_message text,
            started_at datetime,
            completed_at datetime,
            error_message text,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_events (
            id integer primary key autoincrement,
            event_name varchar(255) not null,
            generation_run_id bigint not null,
            source_batch_id bigint not null,
            tournament_date date not null,
            config_snapshot json not null,
            status varchar(30) not null default 'draft',
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_student_groups (
            id integer primary key autoincrement,
            event_id bigint not null,
            group_name varchar(255) not null,
            external_group_key varchar(255),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_submissions (
            id integer primary key autoincrement,
            event_id bigint not null,
            student_group_id bigint not null,
            slot_country_code varchar(2) not null,
            slot_division varchar(50) not null,
            team_id bigint not null,
            validation_status varchar(30) not null default 'pending',
            validation_message text,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_simulation_runs (
            id integer primary key autoincrement,
            event_id bigint not null,
            run_type varchar(30) not null,
            status varchar(30) not null default 'pending',
            seed bigint,
            iteration_count integer,
            config_snapshot json not null,
            job_status_id bigint,
            started_at datetime,
            completed_at datetime,
            error_message text,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_team_results (
            id integer primary key autoincrement,
            simulation_run_id bigint not null,
            slot_country_code varchar(3) not null check (slot_country_code in ('US', 'CA')),
            slot_division varchar(50) not null,
            team_id bigint not null,
            championship_probability numeric(8, 5),
            top_three_probability numeric(8, 5),
            average_finish numeric(8, 3),
            win_percentage numeric(8, 5),
            upset_count integer,
            final_rank integer,
            match_wins integer,
            match_losses integer,
            games_won integer,
            games_lost integer,
            point_differential integer,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_group_results (
            id integer primary key autoincrement,
            simulation_run_id bigint not null,
            student_group_id bigint not null,
            expected_score numeric(10, 3),
            official_score numeric(10, 3),
            average_rank numeric(8, 3),
            final_rank integer,
            champion_count integer,
            runner_up_count integer,
            top_four_count integer,
            match_wins integer,
            rank_distribution json,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_division_results (
            id integer primary key autoincrement,
            simulation_run_id bigint not null,
            slot_country_code varchar(2) not null,
            slot_division varchar(50) not null,
            iteration_count integer,
            unique_team_count integer not null,
            match_count integer not null,
            champion_team_id bigint,
            summary_payload json,
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_official_matches (
            id integer primary key autoincrement,
            simulation_run_id bigint not null,
            slot_country_code varchar(2) not null,
            slot_division varchar(50) not null,
            match_number integer not null,
            team_one_id bigint not null,
            team_two_id bigint not null,
            winning_team_id bigint not null,
            team_one_games_won integer not null,
            team_two_games_won integer not null,
            team_one_points integer not null,
            team_two_points integer not null,
            visible_team_one_win_probability numeric(8, 4),
            final_team_one_win_probability numeric(8, 4),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
        """
        CREATE TABLE tournament_official_games (
            id integer primary key autoincrement,
            official_match_id bigint not null,
            game_number integer not null,
            team_one_score integer not null,
            team_two_score integer not null,
            winning_team_number integer not null,
            target_score integer not null default 11,
            win_by integer not null default 2,
            expected_team_one_score_share numeric(8, 4),
            actual_team_one_score_share numeric(8, 4),
            created_at datetime default current_timestamp not null,
            updated_at datetime default current_timestamp not null
        )
        """,
    )
