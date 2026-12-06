"""Route tests for the read-only control panel shell."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import asyncio
import json
import re
import sys

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import ConfigurationLifecycleService  # noqa: E402
from app.database_migration import (  # noqa: E402
    BackupPackageSummary,
    CurrentDatabaseSummary,
    MigrationOperationStatus,
)
from app.exports.student_dataset.service import StudentDatasetExportService  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import TournamentEvent, TournamentSubmission  # noqa: E402
from app.tournament_simulation import TournamentService  # noqa: E402
from app.web.routes import get_configuration_lifecycle  # noqa: E402
import app.web.routes as routes_module  # noqa: E402
from app.web.control_panel_queries import ControlPanelQueries  # noqa: E402
import app.web.control_panel_queries as queries_module  # noqa: E402


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys = ON")
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS ops")
        conn.exec_driver_sql(
            """
            CREATE TABLE raw_seed_load_runs (
                id integer primary key autoincrement,
                job_status_id bigint,
                dataset_type varchar(80) not null,
                source_path varchar(1000) not null,
                source_file_count integer not null default 0,
                source_checksum varchar(128),
                started_at datetime,
                completed_at datetime,
                status varchar(30) not null default 'pending',
                rows_read integer not null default 0,
                rows_loaded integer not null default 0,
                rows_rejected integer not null default 0,
                error_message text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE regions (
                id integer primary key autoincrement,
                country_code varchar(10) not null,
                region_type varchar(20),
                region_name varchar(255) not null,
                state_province_code varchar(10),
                population bigint,
                selection_probability numeric(12,8),
                competitiveness_multiplier numeric(8,4) default 1.0,
                latitude numeric(10,6),
                longitude numeric(10,6),
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE clubs (
                id integer primary key,
                club_name varchar(255) not null,
                region_id bigint not null,
                club_type varchar(50),
                competitiveness_level varchar(50),
                member_capacity integer,
                founding_date date,
                indoor_court_count integer default 0,
                outdoor_court_count integer default 0,
                generation_run_id bigint,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                foreign key(region_id) references regions(id),
                foreign key(generation_run_id) references generation_runs(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE first_names (
                id integer primary key,
                country_code varchar(2) not null,
                state_province_code varchar(2) not null,
                birth_year integer not null,
                gender varchar(1) not null,
                first_name varchar(100) not null,
                frequency_count integer not null,
                normalized_probability numeric(12,8),
                source_dataset varchar(255),
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE last_names (
                id integer primary key,
                country_code varchar(2) not null,
                state_province_code varchar(2) not null,
                last_name varchar(100) not null,
                frequency_count integer not null,
                bias_multiplier numeric(10,4),
                adjusted_frequency_count numeric(18,4),
                normalized_probability numeric(12,8),
                source_dataset varchar(255),
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE configuration_profiles (
                id integer primary key autoincrement,
                profile_name varchar(255) not null unique,
                description text,
                is_active boolean not null default true,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE configuration_profile_versions (
                id integer primary key autoincrement,
                profile_id bigint not null,
                version_number integer not null,
                title varchar(255) not null,
                notes text,
                config_schema_version varchar(50) not null,
                config_hash varchar(128),
                config_payload json not null,
                created_by varchar(255),
                lifecycle_status varchar(30) not null default 'valid',
                last_used_at datetime,
                deprecated_at datetime,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                unique (profile_id, version_number),
                foreign key(profile_id) references configuration_profiles(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE generation_runs (
                id integer primary key autoincrement,
                generation_name varchar(255) not null,
                seed_value bigint not null,
                simulation_version varchar(100),
                parameter_snapshot text,
                started_at datetime,
                completed_at datetime,
                status varchar(30) not null default 'not_started',
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE monthly_batches (
                id integer primary key autoincrement,
                generation_run_id bigint not null,
                batch_month date not null,
                batch_sequence integer not null,
                batch_type varchar(30) not null default 'future_increment',
                active_player_count_start integer,
                new_player_count integer,
                active_player_count_end integer,
                match_count_generated integer,
                rating_update_count integer,
                assessment_update_count integer,
                processing_status varchar(30) not null default 'pending',
                started_at datetime,
                completed_at datetime,
                error_message text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                unique (generation_run_id, batch_month),
                foreign key(generation_run_id) references generation_runs(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE job_status (
                id integer primary key autoincrement,
                job_type varchar(50) not null,
                job_id varchar(100) not null unique,
                status varchar(30) not null default 'pending',
                current_phase varchar(100),
                percent_complete numeric(5,2),
                current_message text,
                started_at datetime,
                completed_at datetime,
                error_message text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE job_stage_progress (
                id integer primary key autoincrement,
                job_status_id bigint not null,
                generation_run_id bigint,
                batch_id bigint,
                stage_name varchar(100) not null,
                stage_sequence integer,
                status varchar(30) not null default 'pending',
                progress_current bigint not null default 0,
                progress_total bigint,
                progress_unit varchar(100),
                progress_percent numeric(5,2),
                last_heartbeat_at datetime,
                progress_message text,
                started_at datetime,
                completed_at datetime,
                error_message text,
                metadata_json text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                unique(job_status_id, batch_id, stage_name),
                foreign key(job_status_id) references job_status(id),
                foreign key(generation_run_id) references generation_runs(id),
                foreign key(batch_id) references monthly_batches(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE ops.realism_audit_query_runs (
                id integer primary key autoincrement,
                job_status_id bigint not null,
                generation_run_id bigint,
                batch_id bigint,
                query_index integer not null,
                query_name varchar(255) not null,
                status varchar(30) default 'pending' not null,
                started_at datetime,
                completed_at datetime,
                elapsed_ms bigint,
                row_count bigint,
                result_json json,
                error_message text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                unique (job_status_id, query_name)
            )
            """
        )
        conn.exec_driver_sql(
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
            """
        )
        conn.exec_driver_sql(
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
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE tournament_student_groups (
                id integer primary key autoincrement,
                event_id bigint not null,
                group_name varchar(255) not null,
                external_group_key varchar(255),
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null
            )
            """
        )
        conn.exec_driver_sql(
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
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE tournament_team_results (
                id integer primary key autoincrement,
                simulation_run_id bigint not null,
                slot_country_code varchar(2) not null,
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
            """
        )
        conn.exec_driver_sql(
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
            """
        )
        conn.exec_driver_sql(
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
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE student_dataset_releases (
                id integer primary key autoincrement,
                release_name varchar(255) not null,
                release_type varchar(50) not null,
                release_month date,
                generation_run_id bigint not null,
                data_quality_level varchar(50),
                output_path text not null,
                status varchar(30) not null default 'pending',
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                completed_at datetime,
                error_message text,
                foreign key(generation_run_id) references generation_runs(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE student_dataset_release_files (
                id integer primary key autoincrement,
                release_id bigint not null,
                table_name varchar(255) not null,
                file_path text not null,
                row_count bigint,
                schema_hash varchar(128),
                checksum varchar(128),
                created_at datetime default current_timestamp not null,
                foreign key(release_id) references student_dataset_releases(id)
            )
            """
        )
        conn.exec_driver_sql(
            """
            CREATE TABLE student_dataset_comparisons (
                id integer primary key autoincrement,
                clean_export_path text not null,
                tainted_export_path text not null,
                clean_generation_run_id bigint,
                tainted_generation_run_id bigint,
                compared_release_count bigint not null default 0,
                total_issue_count bigint not null default 0,
                missing_clean_release_count bigint not null default 0,
                missing_tainted_release_count bigint not null default 0,
                status varchar(30) not null default 'succeeded',
                summary_payload text not null,
                error_message text,
                created_at datetime default current_timestamp not null,
                updated_at datetime default current_timestamp not null,
                foreign key(clean_generation_run_id) references generation_runs(id),
                foreign key(tainted_generation_run_id) references generation_runs(id)
            )
            """
        )
    yield sessionmaker(bind=engine, autoflush=False, future=True)


def _seed_snapshot_state(session_factory):
    session = session_factory()
    try:
        lifecycle = ConfigurationLifecycleService()
        lifecycle.save_new_version(
            session,
            title="Read only config",
            notes=None,
            payload={
                "runtime": {},
                "simulation": {
                    "simulation_name": "Route Test",
                    "simulation_version": "v1",
                    "master_seed": 11,
                    "historical_batch_count": 2,
                    "first_batch_month": "2026-01-01",
                },
                "player_generation": {
                    "player_count": 1000,
                },
            },
        )
        _seed_ready_reference_data(session)
        session.execute(
            text(
                """
                INSERT INTO generation_runs (
                    id, generation_name, seed_value, simulation_version, status, started_at, created_at, updated_at
                ) VALUES (
                    1, 'UI run', 11, 'v1', 'running', '2026-05-20 09:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO monthly_batches (
                    id, generation_run_id, batch_month, batch_sequence, batch_type, processing_status, created_at, updated_at
                ) VALUES
                    (1, 1, '2026-01-01', 1, 'historical_initial', 'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (2, 1, '2026-02-01', 2, 'historical_initial', 'running', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message, created_at, updated_at
                ) VALUES (
                    1, 'generation_run', 'generation-run-1-test', 'running', 'matches', 40.00, 'matches running',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name, stage_sequence, status,
                    progress_current, progress_total, progress_unit, progress_percent, progress_message,
                    metadata_json, started_at, completed_at, created_at, updated_at
                ) VALUES
                    (1, 1, 1, 1, 'players', 1, 'succeeded', 1, 1, 'stage', 100.00, 'players succeeded', '{"rows_loaded": 1250}', '2026-05-20 11:00:00', '2026-05-20 11:01:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (2, 1, 1, 2, 'matches', 4, 'running', 0, 1, 'stage', 0.00, 'matches running', NULL, '2026-05-20 11:15:00', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_completed_generation_state(session_factory):
    session = session_factory()
    try:
        lifecycle = ConfigurationLifecycleService()
        lifecycle.save_new_version(
            session,
            title="Completed config",
            notes=None,
            payload={
                "runtime": {},
                "simulation": {
                    "simulation_name": "Completed Route Test",
                    "simulation_version": "v1",
                    "master_seed": 11,
                    "historical_batch_count": 2,
                    "first_batch_month": "2026-01-01",
                },
                "player_generation": {
                    "player_count": 1000,
                },
            },
        )
        _seed_ready_reference_data(session)
        session.execute(
            text(
                """
                INSERT INTO generation_runs (
                    id, generation_name, seed_value, simulation_version, status, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    2, 'Completed UI run', 11, 'v1', 'succeeded', '2026-05-20 09:00:00', '2026-05-20 10:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO monthly_batches (
                    id, generation_run_id, batch_month, batch_sequence, batch_type, active_player_count_end,
                    match_count_generated, processing_status, completed_at, created_at, updated_at
                ) VALUES
                    (21, 2, '2026-01-01', 1, 'historical_initial', 1000, 480, 'succeeded', '2026-05-20 09:30:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (22, 2, '2026-02-01', 2, 'historical_initial', 1020, 520, 'succeeded', '2026-05-20 10:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    2, 'generation_run', 'generation-run-2-test', 'succeeded', 'completed', 100.00, 'Generation run completed successfully.',
                    '2026-05-20 09:00:00', '2026-05-20 10:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name, stage_sequence, status,
                    progress_current, progress_total, progress_unit, progress_percent, progress_message,
                    created_at, updated_at
                ) VALUES
                    (201, 2, 2, 21, 'players', 1, 'succeeded', 1, 1, 'stage', 100.00, 'players succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (202, 2, 2, 22, 'matches', 4, 'succeeded', 1, 1, 'stage', 100.00, 'matches succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_tournament_event_state(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO tournament_events (
                    id, event_name, generation_run_id, source_batch_id,
                    tournament_date, config_snapshot, status, created_at, updated_at
                ) VALUES (
                    301, 'Saved Class Tournament', 2, 22,
                    '2026-02-01', '{}', 'ready', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    302, 'tournament_monte_carlo', 'tournament-mc-302',
                    'succeeded', 'completed', 100.00,
                    'Monte Carlo completed.', '2026-02-01 09:00:00', '2026-02-01 09:03:15',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_simulation_runs (
                    id, event_id, run_type, status, seed, iteration_count,
                    config_snapshot, job_status_id, created_at, updated_at
                ) VALUES (
                    303, 301, 'monte_carlo', 'succeeded', 7, 250,
                    '{}', 302, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_student_groups (
                    id, event_id, group_name, external_group_key, created_at, updated_at
                ) VALUES
                    (401, 301, 'Group 1', '1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (402, 301, 'Group 2', '2', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_submissions (
                    id, event_id, student_group_id, slot_country_code, slot_division,
                    team_id, validation_status, created_at, updated_at
                ) VALUES
                    (501, 301, 401, 'CA', 'mens_doubles', 9001, 'valid', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (502, 301, 402, 'CA', 'mens_doubles', 9001, 'valid', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (503, 301, 401, 'US', 'mixed_doubles', 9002, 'valid', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_division_results (
                    id, simulation_run_id, slot_country_code, slot_division,
                    iteration_count, unique_team_count, match_count, created_at, updated_at
                ) VALUES
                    (601, 303, 'ALL', 'mens_doubles', 250, 5, 10, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (602, 303, 'ALL', 'mixed_doubles', 250, 4, 6, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_team_results (
                    id, simulation_run_id, slot_country_code, slot_division, team_id,
                    championship_probability, top_three_probability, average_finish,
                    win_percentage, created_at, updated_at
                ) VALUES
                    (701, 303, 'CA', 'mens_doubles', 9001, 0.42000, 0.78000, 1.850, 0.62000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (702, 303, 'US', 'mens_doubles', 9002, 0.33000, 0.74000, 2.100, 0.56000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (703, 303, 'US', 'mens_doubles', 9003, 0.25000, 0.68000, 2.700, 0.51000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (704, 303, 'US', 'mixed_doubles', 9004, 0.18000, 0.51000, 3.200, 0.48000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_group_results (
                    id, simulation_run_id, student_group_id, expected_score,
                    average_rank, rank_distribution, created_at, updated_at
                ) VALUES
                    (801, 303, 401, 31.250, 1.400, '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (802, 303, 402, 28.500, 2.100, '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_idle_config_state(session_factory):
    session = session_factory()
    try:
        lifecycle = ConfigurationLifecycleService()
        lifecycle.save_new_version(
            session,
            title="Editable config",
            notes="base",
            payload={
                "runtime": {},
                "simulation": {
                    "simulation_name": "Editable Route Test",
                    "simulation_version": "v1",
                    "master_seed": 21,
                    "historical_batch_count": 2,
                    "first_batch_month": "2026-03-01",
                },
                "player_generation": {
                    "player_count": 1000,
                },
            },
        )
        _seed_ready_reference_data(session)
        session.commit()
    finally:
        session.close()


def _seed_stale_seed_job_state(session_factory):
    _seed_idle_config_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, created_at, updated_at
                ) VALUES (
                    31, 'seed_refresh', 'seed-refresh-stale', 'running',
                    'seed_normalization', 50.00, 'Stale seed job.',
                    '2026-05-20 09:00:00', '2026-05-20 09:00:00',
                    '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name,
                    stage_sequence, status, progress_current, progress_total,
                    progress_unit, progress_percent, last_heartbeat_at,
                    progress_message, started_at, created_at, updated_at
                ) VALUES (
                    31, 31, NULL, NULL, 'seed_normalization', 2, 'pending',
                    0, 4, 'dataset', 0.00, NULL,
                    'Pending execution.', NULL,
                    '2026-05-20 09:00:00', '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_stale_generation_job_state(session_factory):
    _seed_idle_config_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO generation_runs (
                    id, generation_name, seed_value, simulation_version, status,
                    started_at, created_at, updated_at
                ) VALUES (
                    41, 'Stale generation run', 11, 'v1', 'running',
                    '2026-05-20 09:00:00', '2026-05-20 09:00:00',
                    '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO monthly_batches (
                    id, generation_run_id, batch_month, batch_sequence,
                    batch_type, processing_status, created_at, updated_at
                ) VALUES (
                    41, 41, '2026-01-01', 1, 'historical_initial',
                    'running', '2026-05-20 09:00:00', '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, created_at, updated_at
                ) VALUES (
                    41, 'generation_run', 'generation-run-stale', 'running',
                    'matches', 20.00, 'Stale generation job.',
                    '2026-05-20 09:00:00', '2026-05-20 09:00:00',
                    '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name,
                    stage_sequence, status, progress_current, progress_total,
                    progress_unit, progress_percent, last_heartbeat_at,
                    progress_message, started_at, created_at, updated_at
                ) VALUES (
                    41, 41, 41, 41, 'matches', 4, 'running',
                    0, 1, 'stage', 0.00, '2026-05-20 09:01:00',
                    'Stale generation job.', '2026-05-20 09:00:00',
                    '2026-05-20 09:00:00', '2026-05-20 09:00:00'
                )
                """
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_ready_reference_data(session):
    session.execute(
        text(
            """
            INSERT INTO regions (
                id, country_code, region_type, region_name, state_province_code, created_at, updated_at
            ) VALUES (1, 'US', 'MSA', 'Phoenix, AZ', 'AZ', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
    )
    session.execute(
        text(
            """
            INSERT INTO clubs (
                id, club_name, region_id, club_type, created_at, updated_at
            ) VALUES (1, 'Phoenix Pickleball Club', 1, 'public_park', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
    )
    session.execute(
        text(
            """
            INSERT INTO first_names (
                id, country_code, state_province_code, birth_year, gender, first_name, frequency_count, created_at, updated_at
            ) VALUES (1, 'US', 'AZ', 1990, 'M', 'Alex', 10, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
    )
    session.execute(
        text(
            """
            INSERT INTO last_names (
                id, country_code, state_province_code, last_name, frequency_count, created_at, updated_at
            ) VALUES (1, 'US', 'AZ', 'Smith', 10, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
    )
    session.execute(
        text(
            """
            INSERT INTO raw_seed_load_runs (
                id, dataset_type, source_path, source_file_count, status, rows_read, rows_loaded, rows_rejected, created_at, updated_at
            ) VALUES (
                1, 'metro_areas_us', 'data/raw/metro_areas/us.csv', 1, 'completed', 100, 100, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            """
        )
    )


def _request(path: str, *, method: str = "GET") -> Request:
    return Request({"type": "http", "method": method, "path": path, "headers": []})


def _route_map(app):
    route_map = {}

    def collect(routes):
        for route in routes:
            path = getattr(route, "path", None)
            endpoint = getattr(route, "endpoint", None)
            if path is not None and endpoint is not None:
                route_map[path] = endpoint
                continue
            original_router = getattr(route, "original_router", None)
            nested_routes = getattr(original_router, "routes", None)
            if nested_routes is not None:
                collect(nested_routes)

    collect(app.router.routes)
    return route_map


class FakeGenerationRunService:
    def __init__(self, *, error: str | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def register_generation_run(self, generation_name: str, *, session=None):
        del session
        self.calls.append(generation_name)
        if self.error is not None:
            raise ValueError(self.error)
        return type(
            "Registration",
            (),
            {
                "configuration_version": type("ConfigVersion", (), {"id": 1})(),
                "generation_run": type("GenerationRun", (), {"id": 2})(),
                "job_status": type("JobStatus", (), {"id": 3})(),
            },
        )()

    def execute_registered_generation_run_in_background(self, **kwargs):
        return kwargs


class FakeDatabaseMigrationService:
    def __init__(self) -> None:
        self.backup_labels: list[str | None] = []
        self.restore_requests: list[tuple[str, str | None]] = []
        self.raise_on_backup: str | None = None
        self.raise_on_restore: str | None = None
        self.package = BackupPackageSummary(
            slug="napa_pickleball_2026-08-05_120000",
            path="/tmp/backups/napa_pickleball_2026-08-05_120000",
            relative_path="backups/napa_pickleball_2026-08-05_120000",
            database_name="pickleball",
            postgres_version="16.1",
            backup_timestamp="20260805T120000Z",
            verification_status="VERIFIED",
            certification_status="PASS",
            certification_timestamp="20260805T121000Z",
            git_commit="abc123",
            git_branch="main",
            database_size="1 GB",
            total_size_bytes=1024,
            has_freeze_manifest=True,
            is_safety_backup=False,
            is_restore_eligible=True,
            restore_blocker=None,
        )
        self.current_database = CurrentDatabaseSummary(
            database_name="pickleball",
            postgres_version="16.1",
            docker_container="pickleball-postgres",
            database_size="1 GB",
            git_commit="abc123",
            git_branch="feat/backup-ui-integration",
            certification_status="PASS",
            certification_timestamp="20260805T121000Z",
            connection_status="HEALTHY",
            connection_error=None,
        )
        self.operation = MigrationOperationStatus(
            operation_id="20260805T121500Z",
            operation_type="backup",
            status="running",
            current_step="create_archive",
            message="Creating PostgreSQL archive.",
            started_at="2026-08-05T12:15:00Z",
            updated_at="2026-08-05T12:16:00Z",
            completed_at=None,
            incoming_backup=None,
            created_backup=None,
            safety_backup=None,
            log_path="/tmp/logs/database_migration_20260805T121500Z.log",
            error=None,
            pid=1234,
            requires_manual_rollback=False,
        )

    def latest_status_view(self) -> dict[str, object]:
        return {
            "current_database": self.current_database,
            "packages": (self.package,),
            "operation": self.operation,
            "operation_log_tail": "[backup_database] Creating database.dump...",
            "active_operation": self.operation,
            "restore_blockers": (),
            "backup_root": "/tmp/backups",
        }

    def start_backup(self, *, backup_label: str | None = None):
        self.backup_labels.append(backup_label)
        if self.raise_on_backup is not None:
            raise ValueError(self.raise_on_backup)
        return type("Operation", (), {"operation_id": "backup-op-1"})()

    def start_restore(self, *, backup_path: str, confirm_destructive: str | None):
        self.restore_requests.append((backup_path, confirm_destructive))
        if self.raise_on_restore is not None:
            raise ValueError(self.raise_on_restore)
        return type("Operation", (), {"operation_id": "restore-op-1"})()


class FakeSeedRefreshService:
    def __init__(self, *, error: str | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def register_raw_seed_ingest(self, *, session=None):
        del session
        self.calls.append("load")
        if self.error is not None:
            raise ValueError(self.error)
        return type(
            "Registration",
            (),
            {
                "configuration_version": type("ConfigVersion", (), {"id": 10})(),
                "job_status": type("JobStatus", (), {"id": 11})(),
                "mode": "load",
            },
        )()

    def register_seed_normalization(self, *, session=None):
        del session
        self.calls.append("normalize")
        if self.error is not None:
            raise ValueError(self.error)
        return type(
            "Registration",
            (),
            {
                "configuration_version": type("ConfigVersion", (), {"id": 10})(),
                "job_status": type("JobStatus", (), {"id": 11})(),
                "mode": "normalize",
            },
        )()

    def register_seed_refresh(self, *, session=None):
        del session
        self.calls.append("refresh")
        if self.error is not None:
            raise ValueError(self.error)
        return type(
            "Registration",
            (),
            {
                "configuration_version": type("ConfigVersion", (), {"id": 10})(),
                "job_status": type("JobStatus", (), {"id": 11})(),
                "mode": "refresh",
            },
        )()

    def execute_registered_seed_job_in_background(self, **kwargs):
        return kwargs


class FakeStudentDatasetExportService:
    def __init__(self, *, error: str | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []

    def register_export_job(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise ValueError(self.error)
        return type(
            "Registration",
            (),
            {"job_status": type("JobStatus", (), {"id": 91})()},
        )()

    def execute_registered_export_in_background(self, **kwargs):
        return kwargs


class FakeBackgroundRunner:
    def __init__(self) -> None:
        self.submissions: list[tuple[object, tuple[object, ...], dict[str, object]]] = []

    def submit(self, fn, /, *args, **kwargs):
        self.submissions.append((fn, args, kwargs))
        return object()


class _FakeTournamentService:
    def __init__(self) -> None:
        self.created_event_name: str | None = None
        self.submission_count = 0
        self.registered_event_id: int | None = None
        self.registered_iterations: int | None = None
        self.registered_seed: int | None = None

    def create_event(self, **kwargs):
        self.created_event_name = kwargs["event_name"]
        self.submission_count = len(kwargs["submissions"])
        return SimpleNamespace(event=SimpleNamespace(id=777))

    def validate_event(self, **kwargs):
        return SimpleNamespace(is_valid=True, issues=())

    def register_monte_carlo_run(self, **kwargs):
        self.registered_event_id = kwargs["event_id"]
        self.registered_iterations = kwargs["iterations"]
        self.registered_seed = kwargs["seed"]
        return SimpleNamespace(
            simulation_run=SimpleNamespace(id=888),
            job_status=SimpleNamespace(id=889),
        )

    def execute_run_in_background(self, **kwargs):
        return kwargs


def _full_tournament_payload_json() -> str:
    team_ids = {}
    team_id = 100
    for group_index in range(1, routes_module.TOURNAMENT_GROUP_COUNT + 1):
        for slot in routes_module.TOURNAMENT_PORTFOLIO_SLOTS:
            team_ids[
                f"group_{group_index}_{slot.country_code}_{slot.division}"
            ] = str(team_id)
            team_id += 1
    return json.dumps(
        {
            "group_count": routes_module.TOURNAMENT_GROUP_COUNT,
            "group_names": {
                str(index): f"Group {index}"
                for index in range(1, routes_module.TOURNAMENT_GROUP_COUNT + 1)
            },
            "team_ids": team_ids,
        }
    )


def _tournament_team_input(body: str, field_key: str) -> str:
    field = re.search(rf'<input\b[^>]*\bname="{re.escape(field_key)}"[^>]*>', body)
    assert field is not None
    return field.group()


def test_control_panel_shell_renders_tabs_and_initial_content(session_factory):
    _seed_snapshot_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control"](
            request=_request("/control"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "/control" in routes
    assert "/control/partials/config" in routes
    assert "/control/partials/config/seed" in routes
    assert "/control/partials/config/player-match" in routes
    assert "/control/partials/config/instrumentation" in routes
    assert "/control/partials/config/tournament" in routes
    assert "/control/partials/tournament" in routes
    assert "/control/partials/tournament/simulation" in routes
    assert "/control/tournaments/submissions/save" in routes
    assert "/control/tournaments/monte-carlo/start" in routes
    assert "/control/partials/overall-progress" in routes
    assert "Simulation Control Panel" in body
    assert '<script src="/static/vendor/htmx/htmx-2.0.4.min.js"></script>' in body
    assert "unpkg.com/htmx" not in body
    assert "Seed Data Config" in body
    assert "Player and Match Config" in body
    assert "Instrumentation" in body
    assert "Orchestration" in body
    assert "Database Migration" in body
    assert "Tournament Config" in body
    assert "Tournament" in body
    assert 'data-tab-url="/control/partials/config/seed"' in body
    assert 'data-tab-url="/control/partials/config/player-match"' in body
    assert 'data-tab-url="/control/partials/config/instrumentation"' in body
    assert 'data-tab-url="/control/partials/orchestration"' in body
    assert 'data-tab-url="/control/partials/database-migration"' in body
    assert 'data-tab-url="/control/partials/config/tournament"' in body
    assert 'data-tab-url="/control/partials/tournament"' in body
    assert "window.loadControlPanelTab" in body
    assert "window.htmx?.process?.(target)" in body
    assert "window.copyControlPanelText" in body
    assert "window.openControlPanelFolder" in body
    assert "window.downloadControlPanelReleasePackage" in body
    assert "window.runControlPanelReleaseQc" in body
    assert "window.initializeStudentExportCompletionModal" in body
    assert "student-dataset-export-complete:v3:" in body
    assert 'document.body.addEventListener("htmx:afterSwap"' in body
    assert 'document.body.addEventListener("htmx:beforeRequest"' in body
    assert "Read only config" in body


def test_control_panel_static_mount_resolves_the_pinned_htmx_asset():
    app = create_app()
    asset = "vendor/htmx/htmx-2.0.4.min.js"
    mount = next(route for route in app.routes if getattr(route, "name", None) == "static")

    assert app.url_path_for("static", path=asset) == f"/static/{asset}"
    path, metadata = mount.app.lookup_path(asset)
    assert metadata is not None
    assert sha256(Path(path).read_bytes()).hexdigest() == (
        "e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447"
    )


def test_control_panel_partials_render_run_status_batch_table_and_progress(session_factory):
    _seed_snapshot_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        run_status = routes["/control/partials/run-status"](
            request=_request("/control/partials/run-status"),
            session=session,
            queries=ControlPanelQueries(),
        )
        batch_table = routes["/control/partials/batch-table"](
            request=_request("/control/partials/batch-table"),
            session=session,
            queries=ControlPanelQueries(),
        )
        overall_progress = routes["/control/partials/overall-progress"](
            request=_request("/control/partials/overall-progress"),
            session=session,
            queries=ControlPanelQueries(),
        )
        progress = routes["/control/partials/progress-bars"](
            request=_request("/control/partials/progress-bars"),
            session=session,
            queries=ControlPanelQueries(),
        )
        orchestration = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
        tournament_config = routes["/control/partials/config/tournament"](
            request=_request("/control/partials/config/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
        tournament = routes["/control/partials/tournament"](
            request=_request("/control/partials/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    assert run_status.status_code == 200
    assert "UI run" in run_status.body.decode()
    assert "running" in run_status.body.decode()

    assert batch_table.status_code == 200
    assert "Monthly Batches" in batch_table.body.decode()
    assert "2026-02-01" in batch_table.body.decode()
    assert "Total Duration" in batch_table.body.decode()
    assert "Type" not in batch_table.body.decode()
    assert "Stages" not in batch_table.body.decode()
    assert 'hx-get="/control/partials/batch-table"' in batch_table.body.decode()
    assert 'hx-trigger="every 10s"' in batch_table.body.decode()

    assert overall_progress.status_code == 200
    assert "Overall Progress" in overall_progress.body.decode()
    assert "1 of 2 stages completed" in overall_progress.body.decode()
    assert 'hx-get="/control/partials/overall-progress"' in overall_progress.body.decode()
    assert 'hx-trigger="every 10s"' in overall_progress.body.decode()

    assert progress.status_code == 200
    assert "Stage Progress" in progress.body.decode()
    assert "matches" in progress.body.decode()
    assert "Rows created: 1,250 | Duration 1m 00s" in progress.body.decode()

    assert orchestration.status_code == 200
    assert "Raw Ingest &amp; Normalization" in orchestration.body.decode()
    assert "Player &amp; Match Generation" in orchestration.body.decode()
    assert "Release Certification" in orchestration.body.decode()
    assert "Last current run:" in orchestration.body.decode()
    assert "UI run" in orchestration.body.decode()
    assert "running" in orchestration.body.decode()
    assert "Run Release Certification - Not Available" in orchestration.body.decode()
    assert "Not Available" in orchestration.body.decode()
    assert "Data Export" in orchestration.body.decode()
    assert "Data Quality Comparison" in orchestration.body.decode()
    assert "<details open" not in orchestration.body.decode()
    assert "Generate seed data" in orchestration.body.decode()
    assert "Generate player and match data" in orchestration.body.decode()
    assert "Start Student Dataset Baseline + Incremental Export" in orchestration.body.decode()
    assert "Start Generation Run" in orchestration.body.decode()
    assert "Estimated Dataset Size" in orchestration.body.decode()
    assert "Estimated Players" in orchestration.body.decode()
    assert "1,020" in orchestration.body.decode()
    assert "Estimated Teams" in orchestration.body.decode()
    assert "982" in orchestration.body.decode()
    assert "Estimated Matches" in orchestration.body.decode()
    assert "1,964" in orchestration.body.decode()
    assert "Estimated Games" in orchestration.body.decode()
    assert "2,750" in orchestration.body.decode()
    assert "Overall Progress" in orchestration.body.decode()
    assert "1 of 2 stages completed" in orchestration.body.decode()
    assert 'id="seed-destructive-confirm"' in orchestration.body.decode()
    assert 'hx-include="#seed-destructive-confirm"' in orchestration.body.decode()
    assert 'hx-post="/control/seed/load"' in orchestration.body.decode()
    assert 'hx-post="/control/seed/normalize"' in orchestration.body.decode()
    assert 'hx-post="/control/seed/refresh"' in orchestration.body.decode()
    assert 'hx-get="/control/partials/orchestration"' in orchestration.body.decode()
    assert 'hx-trigger="every 10s"' in orchestration.body.decode()
    assert 'id="control-panel-warnings"' in orchestration.body.decode()
    assert 'hx-swap-oob="outerHTML"' in orchestration.body.decode()
    assert 'data-orchestration-section="raw-ingest"' in orchestration.body.decode()
    assert (
        'data-orchestration-section="player-match-generation"'
        in orchestration.body.decode()
    )
    assert 'data-orchestration-section="release-certification"' in orchestration.body.decode()
    assert 'data-orchestration-section="data-export"' in orchestration.body.decode()
    assert 'data-orchestration-section="data-quality-compare"' in orchestration.body.decode()
    assert 'id="generation-run-name"' in orchestration.body.decode()
    assert 'id="export-config-form"' in orchestration.body.decode()
    assert 'hx-post="/control/export/student-dataset/start"' in orchestration.body.decode()
    assert 'hx-post="/control/release-certification/run"' in orchestration.body.decode()
    assert 'action="/control/release-certification/download"' in orchestration.body.decode()
    assert 'id="release-certification-report-output-dir"' in orchestration.body.decode()
    assert 'name="distribution_drift_warning_pct_points"' in orchestration.body.decode()
    assert 'name="rating_large_delta_error_pct"' in orchestration.body.decode()
    assert "Assessment Thresholds" in orchestration.body.decode()
    assert 'name="output_root"' in orchestration.body.decode()
    assert 'name="clean_subfolder"' in orchestration.body.decode()
    assert 'name="tainted_subfolder"' in orchestration.body.decode()
    assert "Data Quality Issue Injection Level" in orchestration.body.decode()
    assert "Compare Exported Data" in orchestration.body.decode()
    assert "Open Export Configuration" not in orchestration.body.decode()
    assert "hx-preserve" in orchestration.body.decode()
    assert "control-panel-orchestration-section:" in orchestration.body.decode()

    assert tournament_config.status_code == 200
    assert "Tournament Configuration" in tournament_config.body.decode()
    assert "Tournament Simulation Rules" in tournament_config.body.decode()
    assert "Student Leaderboard Scoring" in tournament_config.body.decode()
    assert "Tournament Match Structure" in tournament_config.body.decode()
    assert "Tournament Hidden Performance Bias" in tournament_config.body.decode()

    assert tournament.status_code == 200
    assert "Instructor tournament workflow" in tournament.body.decode()
    assert "No completed generated history is available" in tournament.body.decode()
    assert "Open Orchestration" in tournament.body.decode()


def test_database_migration_partial_renders_status_panel():
    app = create_app()
    routes = _route_map(app)
    service = FakeDatabaseMigrationService()

    response = routes["/control/partials/database-migration"](
        request=_request("/control/partials/database-migration"),
        migration_service=service,
    )

    body = response.body.decode()
    assert response.status_code == 200
    assert "Database Migration" in body
    assert "Create Migration Backup" in body
    assert "Backup Current DB and Restore" in body
    assert "Creating PostgreSQL archive." in body
    assert "napa_pickleball_2026-08-05_120000" in body


def test_database_migration_backup_route_starts_operation():
    app = create_app()
    routes = _route_map(app)
    service = FakeDatabaseMigrationService()

    response = routes["/control/database-migration/backup"](
        request=_request("/control/database-migration/backup", method="POST"),
        backup_label="NAPA_250K_Final",
        migration_service=service,
    )

    assert response.status_code == 200
    assert service.backup_labels == ["NAPA_250K_Final"]
    assert "Migration backup operation backup-op-1 started." in response.body.decode()


def test_database_migration_restore_route_surfaces_confirmation_error():
    app = create_app()
    routes = _route_map(app)
    service = FakeDatabaseMigrationService()
    service.raise_on_restore = "Explicit confirmation is required before replacing the current database."

    response = routes["/control/database-migration/restore"](
        request=_request("/control/database-migration/restore", method="POST"),
        backup_path=service.package.path,
        destructive_confirm=None,
        migration_service=service,
    )

    body = response.body.decode()
    assert response.status_code == 200
    assert service.restore_requests == [(service.package.path, None)]
    assert "Explicit confirmation is required before replacing the current database." in body


def test_control_panel_marks_export_completion_seen_only_on_close(session_factory):
    _seed_snapshot_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control"](
            request=_request("/control"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200

    initialize_match = re.search(
        r"window\.initializeStudentExportCompletionModal = function initializeStudentExportCompletionModal\(\) \{(?P<body>.*?)\n            \};",
        body,
        re.DOTALL,
    )
    close_match = re.search(
        r"window\.closeStudentExportCompletionModal = function closeStudentExportCompletionModal\(\) \{(?P<body>.*?)\n            \};",
        body,
        re.DOTALL,
    )

    assert initialize_match is not None
    assert close_match is not None
    assert "studentExportCompletionStorageSet(" not in initialize_match.group("body")
    assert "markStudentExportCompletionSeen(modal);" in close_match.group("body")


def test_tournament_partial_renders_empty_state_without_generation_run(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/tournament"](
            request=_request("/control/partials/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "No completed generated history is available" in body
    assert "Open Orchestration" in body


def test_tournament_partial_renders_ready_state_for_completed_generation(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/tournament"](
            request=_request("/control/partials/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Source Run" in body
    assert "Completed UI run" in body
    assert "Submission form" in body
    assert 'hx-post="/control/tournaments/submissions/save"' in body
    assert "Validate and Save Submissions" in body
    assert 'id="tournament-group-count"' in body
    assert 'data-tournament-group-count="true"' in body
    assert 'value="2"' in body
    assert "Student Group 2" in body
    assert "Student Group 3" in body
    assert 'data-tournament-team-id="group_1_CA_mens_doubles"' in body
    assert 'id="tournament-save-status"' in body
    assert 'id="tournament-team-grid-shell"' in body
    assert 'data-tournament-dirty="false"' in body
    assert 'name="group_1_CA_mens_doubles"' in body
    assert 'hx-include="closest .tournament-team-field, #tournament-submission-form [name=' in body
    assert "field_key,group_index,country_code,division" in body
    form = re.search(r'<form\b[^>]*\bid="tournament-submission-form"[^>]*>', body)
    assert form is not None
    assert 'hx-sync="this:replace"' in form.group()
    active_field = _tournament_team_input(body, "group_1_CA_mens_doubles")
    assert 'hx-sync="closest form:abort"' in active_field
    assert 'data-validation-state="neutral"' in active_field
    assert re.search(r"\sdisabled\b", active_field) is None
    assert 'data-tournament-group-card="3"' in body
    assert re.search(r"\sdisabled\b", _tournament_team_input(body, "group_6_US_mixed_doubles"))
    assert 'value="39134"' not in body
    assert 'value="34722"' not in body
    assert "serializeTournamentSubmissionForm" in body
    assert "Simulation controls" in body
    assert "Save and validate submissions" in body
    assert 'id="tournament-monte-carlo-panel"' in body
    assert 'data-saved-ready="false"' in body
    assert 'id="tournament-monte-carlo-button"' not in body


def test_tournament_partial_renders_monte_carlo_controls_for_saved_event(session_factory):
    _seed_tournament_event_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/tournament"](
            request=_request("/control/partials/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Saved Class Tournament" in body
    assert 'id="tournament-group-count"' in body
    assert 'value="2"' in body
    assert "Start Monte Carlo" in body
    assert 'id="tournament-monte-carlo-button"' in body
    assert 'hx-post="/control/tournaments/monte-carlo/start"' in body
    assert 'name="event_id" value="301"' in body
    assert "Run 303" in body
    assert "250 iterations | seed 7" in body
    assert "Monte Carlo completed. Elapsed time: 3m 15s." in body
    assert 'value="9001"' in body
    assert 'value="9002"' in body
    assert 'value="39134"' not in body
    assert 'data-tournament-results-stale="false"' in body
    assert 'id="tournament-results-content" style="display:grid' in body
    assert 'id="tournament-results-mode"' in body
    assert 'data-results-mode="official" hidden' in body
    results = body.split('data-results-mode="monte_carlo"', 1)[1]
    assert "Monte Carlo simulation estimates" in results
    assert "Teams 5 · Matches per run 10" in results
    assert "Teams 4 · Matches per run 6" in results
    assert "Shared team credit" in results
    assert "Team 9001 · CA · Men’s doubles · 2 groups: Group 1, Group 2" in results
    probabilities = results.split('aria-label="Championship and medal probabilities"', 1)[1].split("</table>", 1)[0]
    assert probabilities.index("Team 9001") < probabilities.index("Team 9002")
    team_row = re.search(r'<tr class="result-winner">\s*<th[^>]*>Team 9001\b.*?</tr>', probabilities, re.S)
    assert team_row is not None
    assert "Group 1, Group 2" in team_row.group()
    assert "<td>42.0%</td>" in team_row.group()
    assert "<td>78.0%</td>" in team_row.group()
    leaderboard = results.split('aria-label="Consulting group leaderboard"', 1)[1].split("</table>", 1)[0]
    assert leaderboard.index("Group 1") < leaderboard.index("Group 2")
    assert re.search(r"Group 1</th>\s*<td>[^<]*</td>\s*<td>31\.250</td>\s*<td>1\.400</td>", leaderboard)
    assert "Consulting group scoring details" in results
    assert "<summary>Group 1 scoring details</summary>" in results


def test_tournament_running_monte_carlo_polling_is_pinned_to_event(session_factory):
    _seed_tournament_event_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, created_at, updated_at
                ) VALUES (
                    309, 'tournament_monte_carlo', 'tournament-mc-309',
                    'running', 'simulating', 50.00,
                    'Tournament simulation running.', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO tournament_simulation_runs (
                    id, event_id, run_type, status, seed, iteration_count,
                    config_snapshot, job_status_id, created_at, updated_at
                ) VALUES (
                    309, 301, 'monte_carlo', 'running', 8, 500,
                    '{}', 309, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()
        response = routes["/control/partials/tournament"](
            request=_request("/control/partials/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'hx-get="/control/partials/tournament/simulation?event_id=301"' in body
    controls, results = body.split('data-result-disclosure="results">', 1)
    assert "Tournament simulation running." in controls
    assert "<summary><h3>Tournament results</h3></summary>" in results


def test_tournament_results_disclosures_render_closed_on_page_and_poll(session_factory, monkeypatch):
    _seed_tournament_event_state(session_factory)
    monkeypatch.setattr(
        routes_module, "official_results",
        lambda *args, **kwargs: {
            "simulation_run_id": 304, "run_type": "official",
            "completed_at": "2026-01-02", "seed": 98765,
            "group_results": [{"group_name": "Private winner", "official_score": 62, "contributions": []}],
            "division_results": [{"slot_division": "mens_doubles", "matches": []}],
        },
    )
    routes = _route_map(create_app())
    page = "/control/partials/tournament"
    poll = "/control/partials/tournament/simulation"
    with session_factory() as session:
        before = session.execute(text(
            "SELECT (SELECT count(*) FROM tournament_events), "
            "(SELECT count(*) FROM tournament_simulation_runs), "
            "(SELECT count(*) FROM job_status)"
        )).one()
        for path in (page, poll, page):
            kwargs = {"event_id": 301} if path == poll else {}
            body = routes[path](
                request=_request(path), session=session, queries=ControlPanelQueries(), **kwargs,
            ).body.decode()
            outer = re.search(r'<details[^>]+data-result-disclosure="results"[^>]*>', body)
            assert outer and " open" not in outer.group()
            assert "Private winner" not in body[:outer.start()]
            results = body[outer.end():]
            assert results.lstrip().startswith("<summary><h3>Tournament results</h3></summary>")
            for key, title in (
                ("monte-probabilities", "Championship and medal probabilities"),
                ("monte-leaderboard", "Consulting group leaderboard"),
                ("official-leaderboard", "Consulting group leaderboard"),
                ("official-divisions", "Division standings"),
            ):
                section = re.search(
                    rf'<details[^>]+data-result-disclosure="{key}"[^>]*>\s*<summary><h5>{title}</h5></summary>',
                    results,
                )
                assert section and " open" not in section.group()
            assert "Private winner" in results
            assert "Match results (0)" in results
        after = session.execute(text(
            "SELECT (SELECT count(*) FROM tournament_events), "
            "(SELECT count(*) FROM tournament_simulation_runs), "
            "(SELECT count(*) FROM job_status)"
        )).one()
        assert before == after


def test_tournament_comparison_only_reads_eligible_runs_and_aligns_saved_results(session_factory):
    _seed_tournament_event_state(session_factory)
    routes = _route_map(create_app())
    path = "/control/partials/tournament/comparison"
    with session_factory() as session:
        page_path = "/control/partials/tournament"
        page = routes[page_path](
            request=_request(page_path), session=session, queries=ControlPanelQueries(),
        ).body.decode()
        assert page.index('id="tournament-results-panel"') < page.index('id="tournament-comparison"')
        assert '<details class="result-disclosure" id="tournament-comparison-disclosure">' in page
        assert "comparison_run" not in page.split('id="tournament-comparison-content">', 1)[0]

        session.execute(text("""
            INSERT INTO tournament_events
                (id, event_name, generation_run_id, source_batch_id, tournament_date, config_snapshot, status)
            VALUES (300, 'Earlier event', 2, 22, '2026-02-01', '{}', 'ready')
        """))
        session.execute(text("""
            UPDATE tournament_simulation_runs
            SET completed_at = '2026-02-01 09:03:15' WHERE id = 303
        """))
        session.execute(text("""
            INSERT INTO tournament_simulation_runs
                (id, event_id, run_type, status, seed, iteration_count, config_snapshot, completed_at)
            VALUES
                (304, 301, 'monte_carlo', 'succeeded', 7, 250, '{}', '2026-02-01 10:00:00'),
                (305, 301, 'monte_carlo', 'succeeded', 8, 5000, '{}', '2026-02-01 10:01:00'),
                (306, 300, 'monte_carlo', 'succeeded', 7, 250, '{}', '2026-02-01 10:02:00'),
                (307, 301, 'official', 'succeeded', 7, 1, '{}', '2026-02-01 10:03:00'),
                (308, 301, 'monte_carlo', 'failed', 7, 250, '{}', '2026-02-01 10:04:00'),
                (309, 301, 'monte_carlo', 'running', 7, 250, '{}', NULL),
                (310, 301, 'monte_carlo', 'succeeded', 7, 250, '{"different": true}', '2026-02-01 10:05:00'),
                (311, 301, 'monte_carlo', 'pending', 7, 250, '{}', NULL),
                (312, 301, 'monte_carlo', 'succeeded', 7, 1000, '{}', '2026-02-01 10:00:00')
        """))
        session.execute(text("""
            INSERT INTO tournament_group_results
                (simulation_run_id, student_group_id, expected_score, rank_distribution)
            VALUES (305, 402, 17, '{"2": 5000}'),
                   (305, 401, 0, '{"1": 1,"2": 4999}'),
                   (304, 401, 11, '{"1": 250}')
        """))
        session.execute(text("""
            INSERT INTO tournament_team_results
                (simulation_run_id, slot_country_code, slot_division, team_id,
                 championship_probability, top_three_probability)
            VALUES (305, 'US', 'mixed_doubles', 9002, 0.4, 0.9),
                   (305, 'CA', 'mens_doubles', 9001, 0.00020, NULL)
        """))
        session.commit()

        def get(ids=(), event_id=301):
            return routes[path](
                request=_request(path), event_id=event_id, run_id=list(ids), session=session,
                queries=ControlPanelQueries(), tournament_service=TournamentService(),
            )

        session.connection().exec_driver_sql("PRAGMA query_only = ON")
        try:
            empty = get().body.decode()
            assert re.findall(r'name="comparison_run" value="(\d+)"', empty) == ["305", "312", "304", "303"]
            assert "0 of 3 runs selected" in empty and 'data-comparison-tables' not in empty
            assert 'data-comparison-tables' not in get([303]).body.decode()
            pair = get([304, 303]).body.decode()
            assert "different random seeds" not in pair
            comparison = get([305, 304, 303]).body.decode()
            assert "3 of 3 runs selected" in comparison and "Clear Selection" in comparison
            assert re.search(r'name="comparison_run" value="312"\s+disabled', comparison)
            assert "different random seeds" in comparison
            assert "2026-02-01 10:00:00 UTC" in comparison
            headings = comparison.split('<thead>', 1)[1].split('</thead>', 1)[0]
            assert headings.index("Run 303") < headings.index("Run 304") < headings.index("Run 305")
            headings = get([305, 312]).body.decode().split('<thead>', 1)[1].split('</thead>', 1)[0]
            assert headings.index("Run 312") < headings.index("Run 305")
            assert re.findall(r'<details[^>]+data-comparison-detail="([^"]+)"', comparison) == [
                "championship", "points", "teams",
            ]
            assert "0.02%" in comparison and "0.02% / Unavailable" in comparison
            assert re.search(r'Group 1</th>\s*<td>31\.250</td><td>11\.000</td><td>0\.000</td>', comparison)
            assert re.search(r'Group 2</th>\s*<td>28\.500</td><td>Unavailable</td><td>17\.000</td>', comparison)
            assert "0 of 3 runs selected" in get().body.decode()  # Clear uses the same GET with no IDs.
            for ids in ([303, 303], [303, 304, 305, 312], [0], [999], [306], [307], [308], [309], [310], [311]):
                rejected = get(ids)
                assert rejected.status_code == 400
                assert b"data-comparison-tables" not in rejected.body
            assert get(event_id=300).status_code == 400
        finally:
            session.connection().exec_driver_sql("PRAGMA query_only = OFF")

        session.execute(text("""
            INSERT INTO tournament_events
                (id, event_name, generation_run_id, source_batch_id, tournament_date, config_snapshot, status)
            SELECT 312, 'New saved event', generation_run_id, source_batch_id, tournament_date, config_snapshot, status
            FROM tournament_events WHERE id = 301
        """))
        session.execute(text("""
            INSERT INTO tournament_submissions
                (event_id, student_group_id, slot_country_code, slot_division, team_id, validation_status)
            VALUES (312, 401, 'CA', 'mens_doubles', 9001, 'valid')
        """))
        session.commit()
        assert get([303]).status_code == 400
        assert get([303], event_id=312).status_code == 400
        assert b"No eligible completed Monte Carlo runs" in get(event_id=312).body


def test_tournament_team_field_validation_shows_error_for_invalid_team_id(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = asyncio.run(
            routes["/control/tournaments/submissions/validate-field"](
                request=_request(
                    "/control/tournaments/submissions/validate-field",
                    method="POST",
                ),
                team_id="not-a-number",
                tournament_date="2026-02-01",
                group_index=1,
                country_code="CA",
                division="mens_doubles",
                session=session,
                queries=ControlPanelQueries(),
            )
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'data-tournament-team-id="group_1_CA_mens_doubles"' in body
    field = _tournament_team_input(body, "group_1_CA_mens_doubles")
    assert 'value="not-a-number"' in field
    assert 'data-validation-state="invalid"' in field
    assert 'aria-invalid="true"' in field
    assert 'aria-describedby="group_1_CA_mens_doubles-validation"' in field
    assert re.search(
        r'<span id="group_1_CA_mens_doubles-validation" data-field-validation-message aria-live="polite"'
        r'[^>]*>Team ID must be a whole number\.</span>',
        body,
    )


def test_tournament_team_field_validation_is_silent_for_valid_team(session_factory, monkeypatch):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)

    def _fake_validation(*args, **kwargs):
        return ()

    monkeypatch.setattr(routes_module, "validate_tournament_submission", _fake_validation)

    session = session_factory()
    try:
        response = asyncio.run(
            routes["/control/tournaments/submissions/validate-field"](
                request=_request(
                    "/control/tournaments/submissions/validate-field",
                    method="POST",
                ),
                team_id="39134",
                tournament_date="2026-02-01",
                group_index=1,
                country_code="CA",
                division="mens_doubles",
                session=session,
                queries=ControlPanelQueries(),
            )
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'data-tournament-team-id="group_1_CA_mens_doubles"' in body
    field = _tournament_team_input(body, "group_1_CA_mens_doubles")
    assert 'value="39134"' in field
    assert 'data-validation-state="valid"' in field
    assert 'aria-invalid="false"' in field
    assert re.search(r"<span[^>]*data-field-validation-message[^>]*>\s*</span>", body)


def test_tournament_monte_carlo_start_queues_background_run(session_factory):
    _seed_tournament_event_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    fake_service = _FakeTournamentService()
    background_runner = FakeBackgroundRunner()
    session = session_factory()
    try:
        response = routes["/control/tournaments/monte-carlo/start"](
            request=_request("/control/tournaments/monte-carlo/start", method="POST"),
            event_id=301,
            iterations=500,
            seed=42,
            session=session,
            queries=ControlPanelQueries(),
            tournament_service=fake_service,
            background_runner=background_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'id="tournament-simulation-panels"' in body
    assert 'id="tournament-submission-form"' not in body
    assert "Monte Carlo run 888 queued." in body
    assert fake_service.registered_event_id == 301
    assert fake_service.registered_iterations == 500
    assert fake_service.registered_seed == 42
    assert len(background_runner.submissions) == 1
    assert background_runner.submissions[0][2] == {"simulation_run_id": 888}


def test_tournament_submission_save_renders_field_errors(session_factory, monkeypatch):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    slot = routes_module.PortfolioSlot(country_code="CA", division="mens_doubles")

    monkeypatch.setattr(
        routes_module,
        "load_validated_tournament_input",
        lambda *args, **kwargs: SimpleNamespace(
            is_valid=False,
            issues=(
                SimpleNamespace(
                    group_id=1,
                    slot=slot,
                    team_id=999,
                    field="team_id",
                    code="team_not_found",
                    message="Team 999 does not exist.",
                ),
            ),
        ),
    )

    session = session_factory()
    try:
        response = routes["/control/tournaments/submissions/save"](
            request=_request("/control/tournaments/submissions/save", method="POST"),
            event_name="Class Tournament",
            tournament_date="2026-02-01",
            tournament_payload_json=_full_tournament_payload_json(),
            session=session,
            queries=ControlPanelQueries(),
            tournament_service=_FakeTournamentService(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Fix the highlighted team submissions" in body
    assert "Team 999 does not exist." in body
    assert 'data-tournament-dirty="true"' in body


def test_tournament_submission_save_hides_saved_results_when_revalidation_is_required(
    session_factory,
    monkeypatch,
):
    _seed_tournament_event_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    slot = routes_module.PortfolioSlot(country_code="CA", division="mens_doubles")
    fake_service = _FakeTournamentService()

    monkeypatch.setattr(
        routes_module,
        "load_validated_tournament_input",
        lambda *args, **kwargs: SimpleNamespace(
            is_valid=False,
            issues=(
                SimpleNamespace(
                    group_id=1,
                    slot=slot,
                    team_id=999,
                    field="team_id",
                    code="team_not_found",
                    message="Team 999 does not exist.",
                ),
            ),
        ),
    )

    session = session_factory()
    try:
        response = routes["/control/tournaments/submissions/save"](
            request=_request("/control/tournaments/submissions/save", method="POST"),
            event_name="Saved Class Tournament",
            tournament_date="2026-02-01",
            tournament_payload_json=_full_tournament_payload_json(),
            session=session,
            queries=ControlPanelQueries(),
            tournament_service=fake_service,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Team 999 does not exist." in body
    assert 'data-tournament-dirty="true"' in body
    assert 'data-tournament-locked="true"' in body
    assert 'data-tournament-results-stale="true"' in body
    assert 'id="tournament-results-stale-message" style="display:block' in body
    assert "Results are stale for these edits. Validate and save before running again." in body
    assert 'id="tournament-results-content" style="display:none' in body
    assert fake_service.created_event_name is None
    assert fake_service.submission_count == 0
    with session_factory() as saved_session:
        assert saved_session.get(TournamentEvent, 301).status == "ready"
        assert saved_session.execute(
            text("SELECT status FROM tournament_simulation_runs WHERE id = 303")
        ).scalar_one() == "succeeded"
        assert saved_session.execute(
            text("SELECT count(*) FROM tournament_group_results WHERE simulation_run_id = 303")
        ).scalar_one() == 2


def test_tournament_submission_save_persists_valid_event(session_factory, monkeypatch):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)

    monkeypatch.setattr(
        routes_module,
        "load_validated_tournament_input",
        lambda *args, **kwargs: SimpleNamespace(is_valid=True, issues=()),
    )

    session = session_factory()
    try:
        response = routes["/control/tournaments/submissions/save"](
            request=_request("/control/tournaments/submissions/save", method="POST"),
            event_name="Class Tournament",
            tournament_date="2026-02-01",
            tournament_payload_json=_full_tournament_payload_json(),
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=ConfigurationLifecycleService(),
            tournament_service=TournamentService(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    with session_factory() as saved_session:
        saved = saved_session.scalars(select(TournamentEvent)).one()
        submissions = saved_session.scalars(
            select(TournamentSubmission).where(TournamentSubmission.event_id == saved.id)
        ).all()
        assert (saved.event_name, str(saved.tournament_date), saved.status) == (
            "Class Tournament", "2026-02-01", "ready",
        )
        assert {submission.team_id for submission in submissions} == set(range(100, 136))
        assert len(submissions) == 36
        assert all(submission.validation_status == "valid" for submission in submissions)
        assert f"Validation complete. Tournament event {saved.id} saved." in body
        assert f'name="event_id" value="{saved.id}"' in body
    assert 'data-tournament-dirty="false"' in body
    assert 'data-saved-ready="true"' in body
    field = _tournament_team_input(body, "group_1_CA_mens_doubles")
    assert 'value="100"' in field
    assert 'data-validation-state="valid"' in field
    assert re.search(r"\sdisabled\b", field) is None


def test_tournament_submission_save_rejects_group_count_below_minimum(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    payload = json.loads(_full_tournament_payload_json())
    payload["group_count"] = 1
    session = session_factory()
    try:
        response = routes["/control/tournaments/submissions/save"](
            request=_request("/control/tournaments/submissions/save", method="POST"),
            event_name="Class Tournament",
            tournament_date="2026-02-01",
            tournament_payload_json=json.dumps(payload),
            session=session,
            queries=ControlPanelQueries(),
            tournament_service=_FakeTournamentService(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Group count must be between 2 and 6." in body
    assert 'data-tournament-dirty="true"' in body


def test_orchestration_partial_renders_raw_load_duration_column(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (
                    71, 'seed_refresh', 'seed-refresh-71', 'succeeded', 'completed', 100.00,
                    'Seed refresh completed successfully.',
                    '2026-05-20 08:00:00', '2026-05-20 08:10:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO raw_seed_load_runs (
                    id, job_status_id, dataset_type, source_path, source_file_count, status,
                    rows_read, rows_loaded, rows_rejected, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    71, 71, 'metro_areas_us', 'data/raw/metro/us.csv', 1, 'completed',
                    100, 98, 2, '2026-05-20 08:01:00', '2026-05-20 08:06:30', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()

        orchestration = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(now_fn=lambda: datetime(2026, 5, 20, 8, 11, 0)),
        )
    finally:
        session.close()

    body = orchestration.body.decode()
    assert orchestration.status_code == 200
    assert "Total Duration" in body
    assert "5m 30s" in body


def test_completed_generation_run_renders_completion_popup_script(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        orchestration = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = orchestration.body.decode()
    assert orchestration.status_code == 200
    assert "Generation run finished." in body
    assert 'const isComplete = true;' in body
    assert "2 of 2 stages completed - Duration 1:00:00" in body
    assert 'const runId = 2;' in body
    assert 'const playerCount = 1020;' in body
    assert 'const matchCount = 1000;' in body
    assert 'popupState.pendingRunId === String(runId)' in body
    assert '`Run ID: ${runId}`' in body
    assert '`Elapsed time: ${elapsedTime || "n/a"}`' in body


def test_completed_generation_run_marks_student_dataset_export_ready(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        orchestration = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = orchestration.body.decode()
    assert orchestration.status_code == 200
    assert "Data Export" in body
    assert "Completed UI run" in body
    assert "succeeded" in body
    assert "Run Release Certification - Available" in body
    assert "Available" in body
    assert "Ready to export" in body
    assert "Open Export Configuration" not in body
    assert 'id="export-config-form"' in body
    assert "Confirm deletion of the expected release folder if it already exists" in body
    assert "Generate Student Dataset (coming soon)" not in body


def test_release_certification_run_route_saves_snapshot_and_downloads_markdown(
    session_factory,
    tmp_path,
    monkeypatch,
):
    _seed_completed_generation_state(session_factory)
    snapshot_root = tmp_path / "realism_audit_snapshots"
    report_root = tmp_path / "realism_audit_reports"
    monkeypatch.setattr(
        routes_module,
        "DEFAULT_REALISM_AUDIT_SNAPSHOT_DIR",
        snapshot_root,
    )
    monkeypatch.setattr(
        queries_module,
        "DEFAULT_REALISM_AUDIT_SNAPSHOT_DIR",
        snapshot_root,
    )

    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/release-certification/run"](
            request=_request("/control/release-certification/run", method="POST"),
            report_output_dir=str(report_root),
            session=session,
            queries=ControlPanelQueries(),
        )
        target_dir = snapshot_root / "generation_run_000002"
        target_dir.mkdir(parents=True)
        target_path = target_dir / "run_000002_batch_000022_2026-02-01_test.json"
        target_path.write_text(
            json.dumps(
                {
                    "executed_at": "2026-06-18T12:00:00+00:00",
                    "generation_run_id": 2,
                    "batch_id": 22,
                    "batch_month": "2026-02-01",
                    "query_count": 1,
                    "snapshot_path": str(target_path),
                    "results": [
                        {
                            "query": "player_roster_summary",
                            "scope": "generation_run",
                            "category": "players",
                            "description": "Top-line player counts.",
                            "tags": ["players"],
                            "related_config_keys": [],
                            "rows": [
                                {
                                    "generation_run_id": 2,
                                    "player_count": 1020,
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        session.execute(
            text(
                """
                UPDATE job_status
                SET status = 'succeeded',
                    current_phase = 'completed',
                    percent_complete = 100.00,
                    current_message = 'Release certification completed successfully.',
                    started_at = '2026-06-18 12:00:00',
                    completed_at = '2026-06-18 12:01:00'
                WHERE job_type = 'realism_audit'
                """
            )
        )
        checkpoint_count = session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.realism_audit_query_runs
                WHERE job_status_id = (
                    SELECT id
                    FROM job_status
                    WHERE job_type = 'realism_audit'
                    LIMIT 1
                )
                AND generation_run_id = 2
                AND batch_id = 22
                AND status = 'pending'
                """
            )
        ).scalar_one()
        session.execute(
            text(
                """
                UPDATE job_stage_progress
                SET status = 'succeeded',
                    progress_current = 1,
                    progress_total = 1,
                    progress_unit = 'query',
                    progress_percent = 100.00,
                    progress_message = 'Release certification completed successfully.',
                    started_at = '2026-06-18 12:00:00',
                    completed_at = '2026-06-18 12:01:00',
                    last_heartbeat_at = '2026-06-18 12:01:00'
                WHERE stage_name = 'run_realism_audit'
                """
            )
        )
        session.commit()
        download = routes["/control/release-certification/download"](
            report_output_dir=str(report_root),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert checkpoint_count > 0
    assert "Release certification queued for durable worker." in body
    assert "Certification queued" in body
    assert "Certification Progress" in body
    assert "Run Release Certification - Not Available" in body
    assert "Assessment Thresholds" in body

    report_path = Path(download.path)
    assert download.status_code == 200
    assert report_path.parent == report_root
    report_text = report_path.read_text(encoding="utf-8")
    assert "# Release Certification Report" in report_text
    assert "player_roster_summary" in report_text
    assert "player_count" in report_text


def test_orchestration_partial_renders_phase_6_release_certification_sections(
    session_factory,
    tmp_path,
    monkeypatch,
):
    _seed_completed_generation_state(session_factory)
    snapshot_root = tmp_path / "realism_audit_snapshots"
    monkeypatch.setattr(
        queries_module,
        "DEFAULT_REALISM_AUDIT_SNAPSHOT_DIR",
        snapshot_root,
    )
    target_dir = snapshot_root / "generation_run_000002"
    target_dir.mkdir(parents=True)
    target_dir.joinpath("run_000002_batch_000022_previous.json").write_text(
        json.dumps(
            {
                "executed_at": "2026-06-17T12:00:00+00:00",
                "generation_run_id": 2,
                "batch_id": 22,
                "batch_month": "2026-02-01",
                "query_count": 1,
                "results": [
                    {
                        "query": "historical_run_size_regression",
                        "category": "historical",
                        "pillar": "historical_regression",
                        "rows": [{"run_size_delta_pct": 12.0}],
                    }
                ],
                "assessment": {
                    "overall_status": "review_recommended",
                    "finding_count": 1,
                    "severity_counts": {"info": 0, "warning": 1, "error": 0, "blocker": 0},
                    "certification_score": 90.0,
                    "certification_decision": "PASS_WITH_WARNINGS",
                    "findings": [
                        {
                            "query": "historical_run_size_regression",
                            "pillar": "historical_regression",
                            "category": "historical",
                            "severity": "warning",
                            "title": "Historical Run Size Regression",
                            "summary": "Current release differs from the previous scale target.",
                            "evidence": "Run size delta was 12.0%.",
                        }
                    ],
                    "pillar_assessments": [
                        {
                            "pillar": "historical_regression",
                            "label": "Historical Regression",
                            "implementation_status": "implemented",
                            "query_count": 1,
                            "finding_count": 1,
                            "severity_counts": {"info": 0, "warning": 1, "error": 0, "blocker": 0},
                            "score": 90.0,
                            "decision": "PASS_WITH_WARNINGS",
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    target_dir.joinpath("run_000002_batch_000022_latest.json").write_text(
        json.dumps(
            {
                "executed_at": "2026-06-18T12:00:00+00:00",
                "generation_run_id": 2,
                "batch_id": 22,
                "batch_month": "2026-02-01",
                "query_count": 1,
                "results": [
                    {
                        "query": "weekend_match_share",
                        "category": "matches",
                        "pillar": "operational_realism",
                        "rows": [{"weekend_match_share": 0.58}],
                    }
                ],
                "assessment": {
                    "overall_status": "review_recommended",
                    "finding_count": 1,
                    "severity_counts": {"info": 0, "warning": 1, "error": 0, "blocker": 0},
                    "certification_score": 95.0,
                    "certification_decision": "PASS_WITH_WARNINGS",
                    "findings": [
                        {
                            "query": "weekend_match_share",
                            "pillar": "operational_realism",
                            "category": "matches",
                            "severity": "warning",
                            "title": "Weekend Match Share",
                            "summary": "Weekend concentration remained above target.",
                            "evidence": "Observed share was 0.58.",
                        }
                    ],
                    "pillar_assessments": [
                        {
                            "pillar": "operational_realism",
                            "label": "Operational Realism",
                            "implementation_status": "implemented",
                            "query_count": 1,
                            "finding_count": 1,
                            "severity_counts": {"info": 0, "warning": 1, "error": 0, "blocker": 0},
                            "score": 90.0,
                            "decision": "PASS_WITH_WARNINGS",
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    801, 'realism_audit', 'realism-audit-801', 'succeeded',
                    'completed', 100.00, 'Release certification completed successfully.',
                    '2026-06-18 11:45:00', '2026-06-18 12:00:00',
                    '2026-06-18 11:45:00', '2026-06-18 12:00:00'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO ops.realism_audit_query_runs (
                    job_status_id, generation_run_id, batch_id, query_index, query_name,
                    status, started_at, completed_at, elapsed_ms, row_count
                ) VALUES
                    (801, 2, 22, 1, 'weekend_match_share', 'succeeded', '2026-06-18 11:45:00', '2026-06-18 11:45:05', 5000, 1),
                    (801, 2, 22, 2, 'repeat_opponent_rate', 'succeeded', '2026-06-18 11:45:05', '2026-06-18 11:47:20', 135000, 4)
                """
            )
        )
        session.commit()
    finally:
        session.close()

    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        orchestration = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = orchestration.body.decode()
    assert orchestration.status_code == 200
    assert "Pillar Drill-Down" in body
    assert "Regression Comparison" in body
    assert "Certification History" in body
    assert "Weekend Match Share" in body
    assert "Previous Snapshot" in body
    assert "Score Delta" in body
    assert "release-certification-completion-modal" in body
    assert "Release certification finished" in body
    assert "Longest Query" in body


def test_realism_audit_success_hides_older_stale_clear_button(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, created_at, updated_at
                ) VALUES (
                    107, 'realism_audit', 'realism-audit-stale-old', 'running',
                    'run_realism_audit', 53.33, 'Older audit stalled.',
                    '2026-06-20 21:24:51', '2026-06-20 21:24:49', '2026-06-20 21:24:49'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name, stage_sequence,
                    status, progress_current, progress_total, progress_unit, progress_percent,
                    last_heartbeat_at, progress_message, started_at, created_at, updated_at
                ) VALUES (
                    107, 107, 2, 22, 'run_realism_audit', 1, 'running',
                    24, 45, 'query', 53.33, '2026-06-20 21:25:21',
                    'Older audit stalled.', '2026-06-20 21:24:51',
                    '2026-06-20 21:24:49', '2026-06-20 21:24:49'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    108, 'realism_audit', 'realism-audit-success-new', 'succeeded',
                    'completed', 100.00, 'Realism audit completed successfully.',
                    '2026-06-21 00:26:59', '2026-06-21 01:59:53',
                    '2026-06-21 00:26:58', '2026-06-21 00:26:58'
                )
                """
            )
        )
        session.commit()
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Certification completed" in body
    assert "Reset stalled run" not in body
    assert "Certification recoverable" not in body


def test_realism_audit_newer_stale_job_shows_clear_button(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    108, 'realism_audit', 'realism-audit-success-old', 'succeeded',
                    'completed', 100.00, 'Realism audit completed successfully.',
                    '2026-06-21 00:26:59', '2026-06-21 01:59:53',
                    '2026-06-21 00:26:58', '2026-06-21 00:26:58'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, created_at, updated_at
                ) VALUES (
                    109, 'realism_audit', 'realism-audit-stale-new', 'running',
                    'run_realism_audit', 53.33, 'Newest audit stalled.',
                    '2026-06-21 02:30:00', '2026-06-21 02:29:59', '2026-06-21 02:29:59'
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name, stage_sequence,
                    status, progress_current, progress_total, progress_unit, progress_percent,
                    last_heartbeat_at, progress_message, started_at, created_at, updated_at
                ) VALUES (
                    109, 109, 2, 22, 'run_realism_audit', 1, 'running',
                    24, 45, 'query', 53.33, '2026-06-21 02:30:01',
                    'Newest audit stalled.', '2026-06-21 02:30:00',
                    '2026-06-21 02:29:59', '2026-06-21 02:29:59'
                )
                """
            )
        )
        session.commit()
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(
                now_fn=lambda: datetime(2026, 6, 21, 3, 30, 0),
            ),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Reset stalled run" in body
    assert "Certification recoverable" in body
    assert "Release certification completed successfully." not in body


def test_realism_audit_failed_job_shows_reset_stalled_run_button(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, error_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    110, 'realism_audit', 'realism-audit-failed-new', 'failed',
                    'team_age_distribution', 78.26, 'Running realism audit query 55 of 69: team_age_distribution.',
                    'Release certification failed at query team_age_distribution: column team_age_band does not exist.',
                    '2026-07-27 01:28:38', '2026-07-27 08:11:05',
                    '2026-07-27 01:28:34', '2026-07-27 08:11:05'
                )
                """
            )
        )
        session.commit()
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Reset stalled run" in body
    assert "Release certification failed at query team_age_distribution" in body


def test_student_dataset_export_start_route_queues_background_job(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    export_service = FakeStudentDatasetExportService()
    background_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/export/student-dataset/start"](
            request=_request("/control/export/student-dataset/start", method="POST"),
            generation_run_id=2,
            initial_history_month_count=2,
            subsequent_month_count=0,
            output_root="data/student_dataset_exports",
            release_name="ui_export",
            data_quality_level="none",
            clean_subfolder="clean",
            tainted_subfolder="tainted",
            overwrite_existing=None,
            session=session,
            queries=ControlPanelQueries(),
            export_service=export_service,
            background_runner=background_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "ui_export" in body
    assert "baseline and incremental export" in body
    assert "started in background" in body
    assert export_service.calls[0]["generation_run_id"] == 2
    assert export_service.calls[0]["release_name"] == "ui_export"
    assert export_service.calls[0]["output_root"] == (
        routes_module.PROJECT_ROOT / "data/student_dataset_exports"
    )
    assert export_service.calls[0]["clean_subfolder"] == "clean"
    assert export_service.calls[0]["tainted_subfolder"] == "tainted"
    assert export_service.calls[0]["overwrite_existing"] is False
    assert len(background_runner.submissions) == 1
    assert background_runner.submissions[0][2]["job_status_id"] == 91
    assert background_runner.submissions[0][2]["release_name"] == "ui_export"
    assert background_runner.submissions[0][2]["output_root"] == str(
        routes_module.PROJECT_ROOT / "data/student_dataset_exports"
    )
    assert background_runner.submissions[0][2]["clean_subfolder"] == "clean"
    assert background_runner.submissions[0][2]["tainted_subfolder"] == "tainted"


def test_student_dataset_export_start_route_can_return_orchestration_partial(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    export_service = FakeStudentDatasetExportService()
    background_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/export/student-dataset/start"](
            request=_request("/control/export/student-dataset/start", method="POST"),
            generation_run_id=2,
            initial_history_month_count=2,
            subsequent_month_count=0,
            output_root="data/student_dataset_exports",
            release_name="ui_export",
            data_quality_level="none",
            clean_subfolder="clean",
            tainted_subfolder="tainted",
            overwrite_existing=None,
            return_target="orchestration",
            session=session,
            queries=ControlPanelQueries(),
            export_service=export_service,
            background_runner=background_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Data Export" in body
    assert "Start Student Dataset Baseline + Incremental Export" in body
    assert "ui_export" in body
    assert "started in background" in body


def test_student_dataset_export_start_route_passes_delete_confirmation(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    export_service = FakeStudentDatasetExportService()
    background_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/export/student-dataset/start"](
            request=_request("/control/export/student-dataset/start", method="POST"),
            generation_run_id=2,
            initial_history_month_count=2,
            subsequent_month_count=0,
            output_root="data/student_dataset_exports",
            release_name="ui_export",
            data_quality_level="none",
            clean_subfolder="clean",
            tainted_subfolder="tainted",
            overwrite_existing="yes",
            session=session,
            queries=ControlPanelQueries(),
            export_service=export_service,
            background_runner=background_runner,
        )
    finally:
        session.close()

    assert response.status_code == 200
    assert export_service.calls[0]["overwrite_existing"] is True
    assert background_runner.submissions[0][2]["overwrite_existing"] is True


def test_export_progress_shows_elapsed_time_for_completed_export(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (
                    81, 'student_dataset_export', 'student-dataset-export-81', 'succeeded', 'completed', 100.00,
                    'Student dataset baseline and incremental export completed successfully.',
                    '2026-05-20 10:00:00', '2026-05-20 10:07:30', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Student dataset baseline and incremental export completed successfully." in body
    assert "Duration 7m 30s" in body


def test_export_progress_renders_completion_popup_summary(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (
                    86, 'student_dataset_export', 'student-dataset-export-86', 'succeeded', 'completed', 100.00,
                    'Student dataset baseline and incremental export completed successfully.',
                    '2026-05-20 10:00:00', '2026-05-20 10:02:03', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO student_dataset_releases (
                    id, release_name, release_type, release_month, generation_run_id,
                    data_quality_level, output_path, status, created_at, updated_at, completed_at
                ) VALUES
                    (861, 'student_release_initial_history', 'initial_snapshot', '2026-05-01', 2,
                     'none', 'data/student_dataset_exports/student_release/clean/student_release_initial_history',
                     'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '2026-05-20 10:02:01'),
                    (862, 'student_release_initial_history', 'initial_snapshot', '2026-05-01', 2,
                     'medium', 'data/student_dataset_exports/student_release/tainted/student_release_initial_history',
                     'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '2026-05-20 10:02:02')
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO student_dataset_release_files (
                    release_id, table_name, file_path, row_count, schema_hash, checksum, created_at
                ) VALUES
                    (861, 'player_master', 'clean/player_master.parquet', 1000, 'a', 'a', CURRENT_TIMESTAMP),
                    (861, 'matches', 'clean/matches.parquet', 2000, 'b', 'b', CURRENT_TIMESTAMP),
                    (862, 'player_master', 'tainted/player_master.parquet', 1100, 'c', 'c', CURRENT_TIMESTAMP),
                    (862, 'matches', 'tainted/matches.parquet', 2100, 'd', 'd', CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'id="student-export-completion-modal"' in body
    assert 'data-completed-at="2026-05-20T10:02:03"' in body
    assert "student-dataset-export-complete:" not in body
    assert "Job 86 completed" in body
    assert "123 seconds" in body
    assert "Rows exported" in body
    assert "6,200" in body
    assert "Clean" in body
    assert "3,000" in body
    assert "Tainted" in body
    assert "3,200" in body
    assert "data/student_dataset_exports/student_release/tainted/student_release_initial_history" in body


def test_export_progress_reports_failed_export_job(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (
                    82, 'student_dataset_export', 'student-dataset-export-82', 'failed', 'failed', 33.33,
                    'Data quality injection validation failed: required:matches.match_format',
                    '2026-05-20 10:00:00', '2026-05-20 10:01:30', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    job_status_id, generation_run_id, batch_id, stage_name, stage_sequence,
                    status, progress_current, progress_total, progress_unit, progress_percent,
                    progress_message, error_message, started_at, completed_at, created_at, updated_at
                ) VALUES
                    (82, 2, NULL, 'preflight', 1, 'succeeded', 1, 1, 'check', 100.00,
                     'Planned 1 release folder.', NULL, '2026-05-20 10:00:00', '2026-05-20 10:00:05', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                    (82, 2, NULL, 'write_validate_parquet', 2, 'failed', 0, 1, 'release_family', 0.00,
                     'Writing staged Parquet files and validating with DuckDB.',
                     'Data quality injection validation failed: required:matches.match_format',
                     '2026-05-20 10:00:05', '2026-05-20 10:01:30', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Failed at 33.33%" in body
    assert "Export failed. Review the failed stage details below" in body
    assert "required:matches.match_format" in body


def test_export_progress_renders_release_actions(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO student_dataset_releases (
                    id, release_name, release_type, release_month, generation_run_id,
                    data_quality_level, output_path, status, created_at, updated_at, completed_at
                ) VALUES (
                    61, 'student_release_initial_history', 'initial_snapshot', '2026-05-01', 2,
                    'none', 'data/student_dataset_exports/student_release/student_release_initial_history',
                    'succeeded', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO student_dataset_release_files (
                    release_id, table_name, file_path, row_count, schema_hash, checksum, created_at
                ) VALUES
                    (61, 'player_master', 'data/student_dataset_exports/student_release/student_release_initial_history/player_master.parquet', 1000, 'abc', 'def', CURRENT_TIMESTAMP)
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Download Package" in body
    assert "Open Folder" in body
    assert "Run QC" in body
    assert "Copy Path" in body
    assert "Current published dataset set" in body


def test_export_progress_deduplicates_and_orders_release_cards(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO student_dataset_releases (
                    id, release_name, release_type, release_month, generation_run_id,
                    data_quality_level, output_path, status, created_at, updated_at, completed_at
                ) VALUES
                    (71, 'student_release_initial_history', 'initial_snapshot', '2026-05-01', 2,
                     'none', 'data/student_dataset_exports/run/clean/student_release_initial_history',
                     'succeeded', '2026-05-20 10:10:00', '2026-05-20 10:10:00', '2026-05-20 10:10:00'),
                    (72, 'student_release_snapshot_2026_06', 'monthly_incremental', '2026-06-01', 2,
                     'none', 'data/student_dataset_exports/run/clean/student_release_snapshot_2026_06',
                     'succeeded', '2026-05-20 10:11:00', '2026-05-20 10:11:00', '2026-05-20 10:11:00'),
                    (73, 'student_release_initial_history', 'initial_snapshot', '2026-05-01', 2,
                     'medium', 'data/student_dataset_exports/run/tainted/student_release_initial_history',
                     'succeeded', '2026-05-20 10:12:00', '2026-05-20 10:12:00', '2026-05-20 10:12:00'),
                    (74, 'student_release_snapshot_2026_06', 'monthly_incremental', '2026-06-01', 2,
                     'medium', 'data/student_dataset_exports/run/tainted/student_release_snapshot_2026_06',
                     'succeeded', '2026-05-20 10:13:00', '2026-05-20 10:13:00', '2026-05-20 10:13:00'),
                    (75, 'student_release_snapshot_2026_06', 'monthly_incremental', '2026-06-01', 2,
                     'medium', 'data/student_dataset_exports/run/tainted/student_release_snapshot_2026_06',
                     'succeeded', '2026-05-20 10:13:00', '2026-05-20 10:14:00', '2026-05-20 10:14:00')
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Current release package" in body
    assert "These cards represent the current published dataset package variants" in body
    assert "Historical release packages" not in body
    assert body.find(">Clean</div>") < body.find(">Tainted</div>")
    assert body.find("Through 2026-06-01") != -1
    assert body.find("Release folders") != -1


def test_export_progress_renders_refresh_and_clear_stalled_controls(session_factory):
    _seed_completed_generation_state(session_factory)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, created_at, updated_at
                ) VALUES (
                    83, 'student_dataset_export', 'student-dataset-export-83', 'running', 'write_validate_parquet', 14.29,
                    'Executing source query for student_release_snapshot_2026_05: clubs.',
                    '2026-05-20 10:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    job_status_id, generation_run_id, batch_id, stage_name, stage_sequence,
                    status, progress_current, progress_total, progress_unit, progress_percent,
                    progress_message, last_heartbeat_at, started_at, created_at, updated_at
                ) VALUES (
                    83, 2, NULL, 'write_validate_parquet', 2,
                    'running', 1, 7, 'release_family', 14.29,
                    'Executing source query for student_release_snapshot_2026_05: clubs.',
                    '2026-05-20 10:10:00', '2026-05-20 10:00:05', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()
        app = create_app()
        routes = _route_map(app)
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(
                now_fn=lambda: datetime(2026, 5, 20, 11, 0, 0)
            ),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Refresh export status" in body
    assert "Clear stalled job" in body
    assert 'hx-trigger="every 10s"\n        hx-target="#control-tab-content"' not in body


def test_export_progress_prefers_newer_succeeded_job_over_older_failed_job(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete, current_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES
                    (
                        84, 'student_dataset_export', 'student-dataset-export-84', 'failed', 'failed', 50.00,
                        'Older export failed at 50%.',
                        '2026-05-20 10:00:00', '2026-05-20 11:00:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                    ),
                    (
                        85, 'student_dataset_export', 'student-dataset-export-85', 'succeeded', 'completed', 100.00,
                        'Student dataset baseline and incremental export completed successfully.',
                        '2026-05-20 12:00:00', '2026-05-20 12:25:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                    )
                """
            )
        )
        session.commit()
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Student dataset baseline and incremental export completed successfully." in body
    assert "Failed at 50.00%" not in body


def test_orchestration_partial_polls_even_when_no_jobs_are_active(session_factory):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert 'hx-trigger="every 30s"' in body


def test_default_export_config_prefers_twelve_month_baseline():
    snapshot = SimpleNamespace(
        generation_run_summary=SimpleNamespace(
            generation_run_id=9,
            generation_name="QA Export Run",
            succeeded_batch_count=18,
        ),
        config_summary=SimpleNamespace(historical_batch_count=4),
    )

    config = routes_module._default_export_config(snapshot)

    assert config["generation_run_id"] == 9
    assert config["initial_history_month_count"] == 12
    assert config["subsequent_month_count"] == 6
    assert config["release_name"] == "qa_export_run"


def test_student_dataset_export_start_route_records_incremental_export_metadata(
    session_factory,
):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    background_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/export/student-dataset/start"](
            request=_request("/control/export/student-dataset/start", method="POST"),
            generation_run_id=2,
            initial_history_month_count=12,
            subsequent_month_count=3,
            output_root="data/student_dataset_exports",
            release_name="ui_export",
            data_quality_level="none",
            clean_subfolder="clean",
            tainted_subfolder="tainted",
            overwrite_existing=None,
            session=session,
            queries=ControlPanelQueries(),
            export_service=StudentDatasetExportService(),
            background_runner=background_runner,
        )

        queued_job_id = background_runner.submissions[0][2]["job_status_id"]
        stage_rows = session.execute(
            text(
                """
                SELECT stage_name, metadata_json
                FROM job_stage_progress
                WHERE job_status_id = :job_status_id
                ORDER BY stage_sequence
                """
            ),
            {"job_status_id": queued_job_id},
        ).mappings().all()
        job_row = session.execute(
            text(
                """
                SELECT current_message
                FROM job_status
                WHERE id = :job_status_id
                """
            ),
            {"job_status_id": queued_job_id},
        ).mappings().one()
    finally:
        session.close()

    assert response.status_code == 200
    assert len(background_runner.submissions) == 1
    assert job_row["current_message"] == "Queued student dataset baseline and incremental export."
    assert len(stage_rows) == 3
    for row in stage_rows:
        metadata = (
            row["metadata_json"]
            if isinstance(row["metadata_json"], dict)
            else json.loads(row["metadata_json"])
        )
        assert metadata["release_family_mode"] == "baseline_plus_monthly_incrementals"
        assert metadata["baseline_month_count"] == 12
        assert metadata["incremental_month_count"] == 3


def test_student_dataset_compare_route_renders_comparison_summary(session_factory, monkeypatch):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    compare_calls: list[dict[str, Path]] = []
    try:
        monkeypatch.setattr(
            routes_module,
            "_resolve_control_panel_path",
            lambda value: Path(f"/tmp/{value}"),
        )

        def fake_compare_export_locations(**kwargs):
            compare_calls.append(kwargs)
            return SimpleNamespace(
                compared_release_count=1,
                total_issue_count=3,
                missing_clean_releases=(),
                missing_tainted_releases=(),
                releases=(
                    SimpleNamespace(
                        release_type="initial_snapshot",
                        release_month=None,
                        clean_release_path="/tmp/clean_release",
                        tainted_release_path="/tmp/tainted_release",
                        issue_count=3,
                        tables=(
                            SimpleNamespace(
                                table_name="player_master",
                                clean_row_count=10,
                                tainted_row_count=10,
                                row_delta=0,
                                schema_match=True,
                                issue_labels=("dominant_hand: missing_optional_values (1)",),
                                issue_count=1,
                            ),
                        ),
                    ),
                ),
            )

        monkeypatch.setattr(
            routes_module,
            "compare_export_locations",
            fake_compare_export_locations,
        )
        response = routes["/control/export/student-dataset/compare"](
            request=_request("/control/export/student-dataset/compare", method="POST"),
            export_path="paired_release",
            clean_subfolder="/clean",
            tainted_subfolder="/tainted",
            return_target="orchestration",
            session=session,
            queries=ControlPanelQueries(),
        )
        session.commit()
        history_row = session.execute(
            text(
                """
                SELECT clean_export_path, tainted_export_path, status, compared_release_count, total_issue_count
                FROM student_dataset_comparisons
                ORDER BY id DESC
                LIMIT 1
                """
            )
        ).mappings().one()
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Compare clean and injected exports" in body
    assert "Comparison History" in body
    assert "Compared 1 release pair(s) and detected 3 issue signal(s)." in body
    assert "/tmp/paired_release/clean" in body
    assert "/tmp/paired_release/tainted" in body
    assert compare_calls[0]["clean_path"] == Path("/tmp/paired_release/clean")
    assert compare_calls[0]["tainted_path"] == Path("/tmp/paired_release/tainted")
    assert history_row["clean_export_path"] == "/tmp/paired_release/clean"
    assert history_row["tainted_export_path"] == "/tmp/paired_release/tainted"
    assert history_row["status"] == "succeeded"
    assert history_row["compared_release_count"] == 1
    assert history_row["total_issue_count"] == 3


def test_student_dataset_compare_route_creates_missing_history_table(
    session_factory,
    monkeypatch,
):
    _seed_completed_generation_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(text("DROP TABLE student_dataset_comparisons"))
        session.commit()
        monkeypatch.setattr(
            routes_module,
            "_resolve_control_panel_path",
            lambda value: Path(f"/tmp/{value}"),
        )
        monkeypatch.setattr(
            routes_module,
            "compare_export_locations",
            lambda **kwargs: SimpleNamespace(
                compared_release_count=1,
                total_issue_count=0,
                missing_clean_releases=(),
                missing_tainted_releases=(),
                releases=(),
            ),
        )

        response = routes["/control/export/student-dataset/compare"](
            request=_request("/control/export/student-dataset/compare", method="POST"),
            export_path="paired_release",
            clean_subfolder="/clean",
            tainted_subfolder="/tainted",
            return_target="orchestration",
            session=session,
            queries=ControlPanelQueries(),
        )
        history_count = session.execute(
            text("SELECT COUNT(*) FROM student_dataset_comparisons")
        ).scalar_one()
    finally:
        session.close()

    assert response.status_code == 200
    assert history_count == 1


def test_comparison_readiness_requires_clean_and_tainted_data(tmp_path):
    export_root = tmp_path / "student_export" / "20260617" / "183022Z"
    (export_root / "clean" / "release").mkdir(parents=True)
    (export_root / "tainted" / "release").mkdir(parents=True)
    (export_root / "clean" / "release" / "player_master.parquet").write_bytes(b"clean")
    (export_root / "tainted" / "release" / "player_master.parquet").write_bytes(b"tainted")
    snapshot = SimpleNamespace(
        student_dataset_export_summary=SimpleNamespace(
            latest_export_job_is_active=False,
        ),
    )

    readiness = routes_module._comparison_readiness_context(
        snapshot,
        {
            "export_path": str(export_root),
            "clean_subfolder": "/clean",
            "tainted_subfolder": "/tainted",
        },
    )

    assert readiness["compare_ready"] is True
    assert "contain Parquet data" in readiness["compare_readiness_message"]


def test_comparison_readiness_blocks_missing_tainted_data(tmp_path):
    export_root = tmp_path / "student_export" / "20260617" / "183022Z"
    (export_root / "clean" / "release").mkdir(parents=True)
    (export_root / "tainted").mkdir(parents=True)
    (export_root / "clean" / "release" / "player_master.parquet").write_bytes(b"clean")
    snapshot = SimpleNamespace(
        student_dataset_export_summary=SimpleNamespace(
            latest_export_job_is_active=False,
        ),
    )

    readiness = routes_module._comparison_readiness_context(
        snapshot,
        {
            "export_path": str(export_root),
            "clean_subfolder": "/clean",
            "tainted_subfolder": "/tainted",
        },
    )

    assert readiness["compare_ready"] is False
    assert str(export_root / "tainted") in readiness["compare_readiness_message"]


def test_comparison_readiness_blocks_active_export_job(tmp_path):
    export_root = tmp_path / "student_export" / "20260617" / "183022Z"
    (export_root / "clean" / "release").mkdir(parents=True)
    (export_root / "tainted" / "release").mkdir(parents=True)
    (export_root / "clean" / "release" / "player_master.parquet").write_bytes(b"clean")
    (export_root / "tainted" / "release" / "player_master.parquet").write_bytes(b"tainted")
    snapshot = SimpleNamespace(
        student_dataset_export_summary=SimpleNamespace(
            latest_export_job_is_active=True,
        ),
    )

    readiness = routes_module._comparison_readiness_context(
        snapshot,
        {
            "export_path": str(export_root),
            "clean_subfolder": "/clean",
            "tainted_subfolder": "/tainted",
        },
    )

    assert readiness["compare_ready"] is False
    assert "active student dataset export" in readiness["compare_readiness_message"]


def test_copy_path_route_uses_windows_clipboard_helper(monkeypatch):
    app = create_app()
    routes = _route_map(app)
    captured: dict[str, str] = {}

    def fake_copy(value: str) -> None:
        captured["value"] = value

    monkeypatch.setattr(routes_module, "_copy_to_windows_clipboard", fake_copy)

    response = routes["/control/system/copy-path"](path="C:/exports/release")

    assert response.status_code == 200
    assert response.body.decode() == '{"ok":true}'
    assert captured["value"] == "C:/exports/release"


def test_open_folder_route_uses_host_folder_helper(monkeypatch):
    app = create_app()
    routes = _route_map(app)
    captured: dict[str, object] = {}

    def fake_resolve(value: str):
        captured["raw"] = value
        return Path("/tmp/student-release")

    def fake_open(path: Path) -> None:
        captured["path"] = path

    monkeypatch.setattr(routes_module, "_resolve_control_panel_path", fake_resolve)
    monkeypatch.setattr(routes_module, "_open_folder_in_host", fake_open)

    response = routes["/control/system/open-folder"](path="data/student_dataset_exports/release")

    assert response.status_code == 200
    assert captured["raw"] == "data/student_dataset_exports/release"
    assert captured["path"] == Path("/tmp/student-release")
    assert "Opened folder: /tmp/student-release" in response.body.decode()


def test_select_folder_route_uses_host_folder_picker(monkeypatch):
    app = create_app()
    routes = _route_map(app)
    captured: dict[str, object] = {}

    def fake_resolve(value: str):
        captured["raw"] = value
        return Path("/tmp/current-folder")

    def fake_select(path: Path | None) -> Path:
        captured["path"] = path
        return Path("/tmp/selected-folder")

    monkeypatch.setattr(routes_module, "_resolve_control_panel_path", fake_resolve)
    monkeypatch.setattr(routes_module, "_select_folder_in_host", fake_select)

    response = routes["/control/system/select-folder"](
        current_path="data/student_dataset_exports/current"
    )

    assert response.status_code == 200
    assert captured["raw"] == "data/student_dataset_exports/current"
    assert captured["path"] == Path("/tmp/current-folder")
    assert response.body.decode() == '{"ok":true,"path":"/tmp/selected-folder"}'


def test_run_qc_route_returns_qc_summary(monkeypatch):
    app = create_app()
    routes = _route_map(app)
    captured: dict[str, object] = {}

    def fake_resolve(value: str):
        captured["raw"] = value
        return Path("/tmp/student-release")

    def fake_qc(path: Path):
        captured["path"] = path
        return {
            "ok": True,
            "message": "QC passed for student-release. Executed 88 checks with 0 failures.",
            "check_count": 88,
            "failed_check_count": 0,
        }

    monkeypatch.setattr(routes_module, "_resolve_control_panel_path", fake_resolve)
    monkeypatch.setattr(routes_module, "_run_student_dataset_qc", fake_qc)

    response = routes["/control/export/student-dataset/run-qc"](
        path="data/student_dataset_exports/release"
    )

    assert response.status_code == 200
    assert captured["raw"] == "data/student_dataset_exports/release"
    assert captured["path"] == Path("/tmp/student-release")
    assert "QC passed for student-release" in response.body.decode()


def test_run_qc_route_returns_422_for_failed_qc(monkeypatch):
    app = create_app()
    routes = _route_map(app)

    monkeypatch.setattr(
        routes_module,
        "_resolve_control_panel_path",
        lambda value: Path("/tmp/student-release"),
    )
    monkeypatch.setattr(
        routes_module,
        "_run_student_dataset_qc",
        lambda path: {
            "ok": False,
            "message": "QC failed for student-release. 2 of 88 checks failed.",
            "check_count": 88,
            "failed_check_count": 2,
            "failed_checks": [
                {"check_name": "row_count:player_master", "details": "manifest=10 actual=9"},
            ],
        },
    )

    response = routes["/control/export/student-dataset/run-qc"](
        path="data/student_dataset_exports/release"
    )

    assert response.status_code == 422
    assert "QC failed for student-release" in response.body.decode()


def test_download_package_route_returns_zip_attachment(monkeypatch, tmp_path):
    app = create_app()
    routes = _route_map(app)
    archive_path = tmp_path / "student_release_initial_history.zip"
    archive_path.write_bytes(b"zip-bytes")
    captured: dict[str, object] = {}

    def fake_resolve(value: str):
        captured["raw"] = value
        return Path("/tmp/student_release_initial_history")

    def fake_build(path: Path):
        captured["path"] = path
        return archive_path

    monkeypatch.setattr(routes_module, "_resolve_control_panel_path", fake_resolve)
    monkeypatch.setattr(routes_module, "_build_student_dataset_release_package", fake_build)

    response = routes["/control/export/student-dataset/download-package"](
        path="data/student_dataset_exports/student_release_initial_history"
    )

    assert response.status_code == 200
    assert captured["raw"] == "data/student_dataset_exports/student_release_initial_history"
    assert captured["path"] == Path("/tmp/student_release_initial_history")
    assert response.media_type == "application/zip"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="student_release_initial_history.zip"'
    )


def test_clear_stalled_seed_job_route_marks_job_failed(session_factory):
    _seed_stale_seed_job_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        before = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
        response = routes["/control/jobs/clear-stalled"](
            request=_request("/control/jobs/clear-stalled", method="POST"),
            job_status_id=31,
            session=session,
            queries=ControlPanelQueries(),
        )
        job_status = session.execute(
            text("SELECT status, current_phase FROM job_status WHERE id = 31")
        ).one()
        stage_status = session.execute(
            text("SELECT status FROM job_stage_progress WHERE id = 31")
        ).scalar_one()
    finally:
        session.close()

    assert before.status_code == 200
    assert "Clear stalled job" in before.body.decode()
    assert response.status_code == 200
    assert "Cleared stalled seed_refresh job seed-refresh-stale." in response.body.decode()
    assert job_status == ("failed", "failed")
    assert stage_status == "failed"


def test_clear_stalled_generation_job_route_marks_run_and_batch_failed(session_factory):
    _seed_stale_generation_job_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        before = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
        response = routes["/control/jobs/clear-stalled"](
            request=_request("/control/jobs/clear-stalled", method="POST"),
            job_status_id=41,
            session=session,
            queries=ControlPanelQueries(),
        )
        run_status = session.execute(
            text("SELECT status FROM generation_runs WHERE id = 41")
        ).scalar_one()
        batch_status = session.execute(
            text("SELECT processing_status FROM monthly_batches WHERE id = 41")
        ).scalar_one()
        job_status = session.execute(
            text("SELECT status FROM job_status WHERE id = 41")
        ).scalar_one()
    finally:
        session.close()

    assert before.status_code == 200
    assert "Clear stalled job" in before.body.decode()
    assert response.status_code == 200
    assert "Cleared stalled generation_run job generation-run-stale." in response.body.decode()
    assert run_status == "failed"
    assert batch_status == "failed"
    assert job_status == "failed"


def test_clear_stalled_job_route_refuses_active_job(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, created_at, updated_at
                ) VALUES (
                    51, 'seed_refresh', 'seed-refresh-active', 'running',
                    'raw_seed_ingest', 0.00, 'Fresh seed job.',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name,
                    stage_sequence, status, progress_current, progress_total,
                    progress_unit, progress_percent, last_heartbeat_at,
                    progress_message, started_at, created_at, updated_at
                ) VALUES (
                    51, 51, NULL, NULL, 'raw_seed_ingest', 1, 'running',
                    0, 4, 'dataset', 0.00, CURRENT_TIMESTAMP,
                    'Fresh seed job.', CURRENT_TIMESTAMP,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()
        response = routes["/control/jobs/clear-stalled"](
            request=_request("/control/jobs/clear-stalled", method="POST"),
            job_status_id=51,
            session=session,
            queries=ControlPanelQueries(),
        )
        job_status = session.execute(
            text("SELECT status FROM job_status WHERE id = 51")
        ).scalar_one()
    finally:
        session.close()

    assert response.status_code == 200
    assert "still has a fresh activity signal" in response.body.decode()
    assert job_status == "running"


def test_dismiss_failed_job_route_removes_failed_seed_job_from_snapshot(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        session.execute(
            text(
                """
                INSERT INTO job_status (
                    id, job_type, job_id, status, current_phase, percent_complete,
                    current_message, started_at, completed_at, error_message, created_at, updated_at
                ) VALUES (
                    61, 'seed_refresh', 'seed-refresh-failed', 'failed',
                    'failed', 0.00, 'Seed refresh failed.',
                    '2026-05-20 09:00:00', '2026-05-20 09:05:00', 'Seed refresh failed.',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO job_stage_progress (
                    id, job_status_id, generation_run_id, batch_id, stage_name,
                    stage_sequence, status, progress_current, progress_total,
                    progress_unit, progress_percent, last_heartbeat_at,
                    progress_message, error_message, started_at, completed_at, created_at, updated_at
                ) VALUES (
                    61, 61, NULL, NULL, 'seed_normalization', 2, 'failed',
                    0, 4, 'dataset', 0.00, CURRENT_TIMESTAMP,
                    'Seed refresh failed.', 'Seed refresh failed.',
                    '2026-05-20 09:00:00', '2026-05-20 09:05:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO raw_seed_load_runs (
                    id, job_status_id, dataset_type, source_path, source_file_count, status,
                    rows_read, rows_loaded, rows_rejected, error_message,
                    started_at, completed_at, created_at, updated_at
                ) VALUES (
                    61, 61, 'first_names_us', 'data/raw/first_names/us.txt', 1, 'failed',
                    100, 0, 100, 'parse failed',
                    '2026-05-20 09:00:00', '2026-05-20 09:01:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        session.commit()

        before = routes["/control/partials/orchestration"](
            request=_request("/control/partials/orchestration"),
            session=session,
            queries=ControlPanelQueries(),
        )
        response = routes["/control/jobs/dismiss-failed"](
            request=_request("/control/jobs/dismiss-failed", method="POST"),
            job_status_id=61,
            session=session,
            queries=ControlPanelQueries(),
        )
        remaining_job_count = session.execute(
            text("SELECT COUNT(*) FROM job_status WHERE id = 61")
        ).scalar_one()
        orphaned_load_job_id = session.execute(
            text("SELECT job_status_id FROM raw_seed_load_runs WHERE id = 61")
        ).scalar_one()
    finally:
        session.close()

    assert before.status_code == 200
    assert "Dismiss failed job" in before.body.decode()
    assert response.status_code == 200
    assert "Dismissed failed seed_refresh job seed-refresh-failed." in response.body.decode()
    assert remaining_job_count == 0
    assert orphaned_load_job_id is None


def test_control_panel_config_validate_renders_validation_success(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        response = routes["/control/config/validate"](
            request=_request("/control/config/validate", method="POST"),
            config_title="March tuning",
            config_notes="adjusted player count",
            active_config_scope="synthetic",
            seed_config_json='{"raw_seed_data": {"raw_data_root": "data/raw", "supported_datasets": ["metro_areas_us"]}}',
            synthetic_config_json='{"runtime": {}, "simulation": {"simulation_name": "Editable Route Test", "simulation_version": "v2", "master_seed": 21, "historical_batch_count": 3, "first_batch_month": "2026-03-01"}, "player_generation": {"player_count": 1200}}',
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Validation passed." in body
    assert "Draft validated successfully and is ready to save." in body
    assert "Validate and Save" in body
    assert "March tuning" in body
    assert "Synthetic Workload Configuration" in body
    assert "Player and Match Generation" in body
    assert 'type="date"' in body
    assert 'value="v2"' in body
    assert "Valid input: whole number." in body
    assert "Monthly player growth rate" in body
    assert "Monthly player inactivation rate" in body
    assert 'data-config-section="synthetic:synthetic_simulation_identity"' in body


def test_control_panel_config_save_highlights_invalid_fields_without_persisting(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        response = routes["/control/config/save"](
            request=_request("/control/config/save", method="POST"),
            config_title="Broken tuning",
            config_notes="invalid month count",
            active_config_scope="synthetic",
            seed_config_json='{"raw_seed_data": {"raw_data_root": "data/raw", "supported_datasets": ["metro_areas_us"]}}',
            synthetic_config_json='{"runtime": {}, "simulation": {"simulation_name": "Editable Route Test", "simulation_version": "v2", "master_seed": 21, "historical_batch_count": 37, "first_batch_month": "2026-03-01"}, "player_generation": {"player_count": 1200}}',
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
        current_version = lifecycle.load_current_valid_version(session)
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Validation failed" in body
    assert "Validate and Save again" in body
    assert re.search(
        r'data-config-control[^>]*data-config-path="simulation.historical_batch_count"[^>]*data-config-invalid="true"',
        body,
    )
    assert re.search(
        r'data-config-section="synthetic:synthetic_simulation_identity"[^>]*data-config-section-invalid="true"',
        body,
    )
    assert "live monthly pipeline" in body
    assert current_version.title == "Editable config"
    assert current_version.version_number == 1


def test_control_panel_config_save_persists_new_version_when_idle(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        response = routes["/control/config/save"](
            request=_request("/control/config/save", method="POST"),
            config_title="April tuning",
            config_notes="saved",
            active_config_scope="synthetic",
            seed_config_json='{"raw_seed_data": {"raw_data_root": "data/raw", "supported_datasets": ["metro_areas_us", "first_names_us"]}}',
            synthetic_config_json='{"runtime": {}, "simulation": {"simulation_name": "Editable Route Test", "simulation_version": "v3", "master_seed": 21, "historical_batch_count": 4, "first_batch_month": "2026-03-01"}, "player_generation": {"player_count": 1400}}',
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
        current_version = lifecycle.load_current_valid_version(session)
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Configuration validated and saved as the current valid version." in body
    assert "April tuning" in body
    assert "Simulation Scale and Determinism" in body
    assert current_version.title == "April tuning"
    assert current_version.version_number == 2
    assert current_version.config_payload["simulation"]["simulation_version"] == "v3"


def test_control_panel_config_save_requires_title_and_marks_title_field(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        response = routes["/control/config/save"](
            request=_request("/control/config/save", method="POST"),
            config_title="",
            config_notes="missing title",
            active_config_scope="synthetic",
            seed_config_json='{"raw_seed_data": {"raw_data_root": "data/raw", "supported_datasets": ["metro_areas_us"]}}',
            synthetic_config_json='{"runtime": {}, "simulation": {"simulation_name": "Editable Route Test", "simulation_version": "v3", "master_seed": 21, "historical_batch_count": 4, "first_batch_month": "2026-03-01"}, "player_generation": {"player_count": 1400}}',
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
        current_version = lifecycle.load_current_valid_version(session)
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Configuration version title is required." in body
    assert re.search(
        r'<input[^>]*name="config_title"[^>]*border:1px solid #e07a75',
        body,
    )
    assert current_version.title == "Editable config"
    assert current_version.version_number == 1


def test_control_panel_config_save_is_blocked_while_run_active(session_factory):
    _seed_snapshot_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        response = routes["/control/config/save"](
            request=_request("/control/config/save", method="POST"),
            config_title="Blocked save",
            config_notes="should not persist",
            active_config_scope="seed",
            seed_config_json='{"raw_seed_data": {"raw_data_root": "data/raw"}}',
            synthetic_config_json='{"runtime": {}, "simulation": {"simulation_name": "Route Test", "simulation_version": "v2", "master_seed": 11, "historical_batch_count": 2, "first_batch_month": "2026-01-01"}, "player_generation": {"player_count": 1000}}',
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
        current_version = lifecycle.load_current_valid_version(session)
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Configuration editing is blocked while a generation run is active." in body
    assert "Seed Data Ingest and Preparation" in body
    assert current_version.title == "Read only config"


def test_control_panel_seed_config_partial_renders_current_values_in_controls(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/config/seed"](
            request=_request("/control/partials/config/seed"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Seed Data Configuration" in body
    assert "Current draft matches the saved configuration." in body
    assert 'name="config_title"' in body
    assert 'value="Editable config"' in body
    assert "Supported raw seed datasets" in body
    assert "Club Facilities and Membership Policy" in body
    assert "Club size distribution and capacity ranges" in body
    assert "Distribution" in body
    assert "Club court ranges" in body
    assert "Allow cross-region club assignment" in body
    assert "Multi-club membership rate" in body
    assert "Name Assignment" not in body
    assert 'data-config-section="seed:seed_raw_ingest"' in body
    assert re.search(
        r'<details[^>]*data-config-section="seed:seed_raw_ingest"[^>]*open',
        body,
    )
    assert "Raw seed data root" not in body


def test_control_panel_config_partial_renders_saved_version_recall_table(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/config/seed"](
            request=_request("/control/partials/config/seed"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Saved Configuration Versions" in body
    assert "Load into Editor" in body
    assert "Editable config" in body
    assert "Version 1" in body
    assert 'hx-post="/control/config/load-version"' in body


def test_control_panel_config_load_version_populates_editor_without_promoting_version(
    session_factory,
):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    lifecycle = get_configuration_lifecycle()
    try:
        lifecycle.save_new_version(
            session,
            title="Current config",
            notes="new active version",
            payload={
                "runtime": {},
                "simulation": {
                    "simulation_name": "Editable Route Test",
                    "simulation_version": "v2",
                    "master_seed": 99,
                    "historical_batch_count": 4,
                    "first_batch_month": "2026-04-01",
                },
                "player_generation": {
                    "player_count": 2400,
                },
            },
        )
        session.commit()
        deprecated_version_id = session.execute(
            text(
                """
                SELECT id FROM configuration_profile_versions
                WHERE version_number = 1 AND lifecycle_status = 'deprecated'
                """
            )
        ).scalar_one()

        response = routes["/control/config/load-version"](
            request=_request("/control/config/load-version", method="POST"),
            config_version_id=deprecated_version_id,
            active_config_scope="synthetic",
            session=session,
            queries=ControlPanelQueries(),
            lifecycle=lifecycle,
        )
        current_version = lifecycle.load_current_valid_version(session)
        version_statuses = session.execute(
            text(
                """
                SELECT version_number, lifecycle_status
                FROM configuration_profile_versions
                ORDER BY version_number
                """
            )
        ).all()
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Loaded default version 1 into the editor draft." in body
    assert 'value="Editable config copy"' in body
    assert 'value="v1"' in body
    assert current_version.title == "Current config"
    assert current_version.version_number == 2
    assert version_statuses == [(1, "deprecated"), (2, "valid")]


def test_control_panel_player_match_config_partial_renders_current_values_in_controls(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/config/player-match"](
            request=_request("/control/partials/config/player-match"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Synthetic Workload Configuration" in body
    assert "Simulation Scale and Determinism" in body
    assert 'value="v1"' in body
    assert 'value="2026-03-01"' in body
    assert "Player Traits and Skill Seeding" in body
    assert "Dominant hand weights" in body
    assert "Player status weights" in body
    assert "Initial skill mean" in body
    assert "Games and Score Dynamics" in body
    assert "Games per match" in body
    assert "Win-by-two extension rate" in body
    assert "Upset probability boost" in body
    assert "Rating Initialization and Updates" in body
    assert "New-player K factor" in body
    assert "Confidence increment per match" in body
    assert "Matchmaking locality weight" in body
    assert "Match Scheduling" in body
    assert "Matches per team per month" in body
    assert "Saturday scheduling weight" in body
    assert "Max daily matches per team" in body
    assert "Generation run mode" not in body
    assert "Commit strategy" not in body
    assert "Batch retry max attempts" not in body
    assert "Allow destructive rerun" not in body
    assert "Multi-team player rate" not in body
    assert "Rating gap max" in body
    assert "Monthly team dissolution rate" not in body
    assert re.search(
        r'<details[^>]*data-config-section="synthetic:synthetic_simulation_identity"[^>]*open',
        body,
    )
    assert "Simulation version" in body
    assert "Supported raw seed datasets" not in body


def test_control_panel_instrumentation_config_partial_renders_export_controls(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/config/instrumentation"](
            request=_request("/control/partials/config/instrumentation"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Instrumentation Configuration" in body
    assert "Runtime and Export Instrumentation" in body
    assert "Runtime Instrumentation" in body
    assert "Student Dataset Export Instrumentation" in body
    assert "Student export query instrumentation" in body
    assert "Capture export SQL text" in body
    assert 'data-config-section="instrumentation:instrumentation_runtime_generation"' in body
    assert "Simulation Scale and Determinism" not in body


def test_control_panel_tournament_config_partial_renders_current_values_in_controls(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    try:
        response = routes["/control/partials/config/tournament"](
            request=_request("/control/partials/config/tournament"),
            session=session,
            queries=ControlPanelQueries(),
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Tournament Configuration" in body
    assert "Tournament Simulation Rules" in body
    assert "Tournament Match Structure" in body
    assert "Tournament games per match" in body
    assert "Student Leaderboard Scoring" in body
    assert "Champion points" in body
    assert "Match win points" in body
    assert "Tournament Hidden Performance Bias" in body
    assert "Enable hidden performance bias" in body
    assert 'data-config-section="tournament:tournament_match_structure"' in body
    assert re.search(
        r'<details[^>]*data-config-section="tournament:tournament_match_structure"[^>]*open',
        body,
    )


def test_control_panel_generation_start_requires_destructive_confirmation(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeGenerationRunService()
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/generation/start"](
            request=_request("/control/generation/start", method="POST"),
            generation_name="UI launch",
            destructive_confirm=None,
            session=session,
            queries=ControlPanelQueries(),
            run_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Destructive reset confirmation is required before starting a generation run." in body
    assert fake_service.calls == []


def test_control_panel_seed_refresh_requires_destructive_confirmation(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeSeedRefreshService()
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/seed/refresh"](
            request=_request("/control/seed/refresh", method="POST"),
            destructive_confirm=None,
            session=session,
            queries=ControlPanelQueries(),
            seed_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Destructive reset confirmation is required before starting a seed data load." in body
    assert fake_service.calls == []
    assert fake_runner.submissions == []


def test_control_panel_seed_refresh_launches_when_allowed(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeSeedRefreshService()
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/seed/refresh"](
            request=_request("/control/seed/refresh", method="POST"),
            destructive_confirm="yes",
            session=session,
            queries=ControlPanelQueries(),
            seed_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "Full seed refresh started in background." in body
    assert fake_service.calls == ["refresh"]
    assert len(fake_runner.submissions) == 1


def test_control_panel_seed_refresh_surfaces_service_failure(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeSeedRefreshService(error="seed refresh failed")
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/seed/normalize"](
            request=_request("/control/seed/normalize", method="POST"),
            destructive_confirm="yes",
            session=session,
            queries=ControlPanelQueries(),
            seed_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "seed refresh failed" in body
    assert fake_service.calls == ["normalize"]


def test_control_panel_generation_start_launches_run_when_allowed(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeGenerationRunService()
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/generation/start"](
            request=_request("/control/generation/start", method="POST"),
            generation_name="UI launch",
            destructive_confirm="yes",
            session=session,
            queries=ControlPanelQueries(),
            run_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "started in background" in body
    assert "UI launch" in body
    assert fake_service.calls == ["UI launch"]
    assert len(fake_runner.submissions) == 1


def test_control_panel_generation_start_surfaces_service_failure(session_factory):
    _seed_idle_config_state(session_factory)
    app = create_app()
    routes = _route_map(app)
    session = session_factory()
    fake_service = FakeGenerationRunService(error="pipeline failed")
    fake_runner = FakeBackgroundRunner()
    try:
        response = routes["/control/generation/start"](
            request=_request("/control/generation/start", method="POST"),
            generation_name="UI launch",
            destructive_confirm="yes",
            session=session,
            queries=ControlPanelQueries(),
            run_service=fake_service,
            background_runner=fake_runner,
        )
    finally:
        session.close()

    body = response.body.decode()
    assert response.status_code == 200
    assert "pipeline failed" in body
    assert fake_service.calls == ["UI launch"]
