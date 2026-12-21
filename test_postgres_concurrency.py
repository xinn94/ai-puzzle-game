"""Opt-in PostgreSQL concurrency integration tests for disabled puzzles.

Run explicitly with ``python test_postgres_concurrency.py`` after setting
CONCURRENCY_TEST_DATABASE_URL and CONCURRENCY_TEST_EXPECTED_HOST to a dedicated
PostgreSQL test endpoint. This module never reads DATABASE_URL and never
creates or migrates database objects.
"""

import argparse
import importlib
import json
import os
import sys
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row


TEST_URL_ENV = "CONCURRENCY_TEST_DATABASE_URL"
EXPECTED_HOST_ENV = "CONCURRENCY_TEST_EXPECTED_HOST"
APPLICATION_NAME = "disabled-puzzles-concurrency-test"
REQUIRED_COLUMNS = {
    "game_sessions": {"session_id", "state_json"},
    "puzzle_reports": {
        "game_id", "level", "puzzle_question", "puzzle_answer", "category"
    },
    "disabled_puzzles": {
        "fingerprint", "fingerprint_version", "puzzle_type", "puzzle_title",
        "puzzle_question", "puzzle_answer", "source_game_id", "source_level",
        "report_category", "report_details", "disabled_at"
    }
}
REQUIRED_TYPES = {
    "disabled_puzzles": {
        "disabled_at": "timestamp with time zone"
    }
}

TEST_DATABASE_URL = os.environ.get(TEST_URL_ENV, "").strip()
EXPECTED_HOST = os.environ.get(EXPECTED_HOST_ENV, "").strip()
PREFLIGHT_CONFIRMED = False
app_module = None
_TRANSACTION_PID_CAPTURE = threading.local()


class MonitoringPermissionError(RuntimeError):
    pass


class DatabasePreflightError(RuntimeError):
    pass


def _validated_host():
    if not TEST_DATABASE_URL:
        raise RuntimeError(f"{TEST_URL_ENV} is not configured.")
    if not EXPECTED_HOST:
        raise RuntimeError(f"{EXPECTED_HOST_ENV} is not configured.")
    parsed = urlsplit(TEST_DATABASE_URL)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise RuntimeError("The test URL must be a PostgreSQL URL with a hostname.")
    actual_host = parsed.hostname.rstrip(".").casefold()
    expected_host = EXPECTED_HOST.rstrip(".").casefold()
    if actual_host != expected_host:
        raise RuntimeError(
            f"Test endpoint hostname mismatch: URL host is {actual_host!r}; "
            f"expected {expected_host!r}. No connection was opened."
        )
    return actual_host


def _current_application_name():
    return f"{APPLICATION_NAME}-{threading.current_thread().name}"[:63]


def _connect_test_database(application_name=APPLICATION_NAME):
    try:
        return psycopg.connect(
            TEST_DATABASE_URL,
            row_factory=dict_row,
            connect_timeout=5,
            application_name=application_name
        )
    except psycopg.Error as error:
        sqlstate = error.sqlstate or "unavailable"
        error_type = type(error).__name__
        if sqlstate.startswith("28"):
            reason = "authentication or authorization rejected"
        elif sqlstate == "3D000":
            reason = "database does not exist"
        elif sqlstate.startswith("08"):
            reason = "PostgreSQL connection failure"
        elif isinstance(error, psycopg.OperationalError):
            reason = "PostgreSQL endpoint is unreachable or connection failed"
        else:
            reason = "PostgreSQL connection failed"
        raise DatabasePreflightError(
            f"{reason} (error type: {error_type}, SQLSTATE: {sqlstate}). "
            "Connection details were suppressed."
        ) from None
    except Exception as error:
        raise DatabasePreflightError(
            f"Connection setup failed (error type: {type(error).__name__}, "
            "SQLSTATE: unavailable). Connection details were suppressed."
        ) from None


def _monitor_query(connection, query, parameters=()):
    try:
        return connection.execute(query, parameters)
    except psycopg.Error as error:
        if error.sqlstate == "42501":
            raise MonitoringPermissionError(
                "PostgreSQL denied access to concurrency monitoring data "
                "(pg_stat_activity/pg_locks/pg_blocking_pids). Grant the test "
                "role visibility to its own test connections, then rerun."
            ) from None
        raise


def _preflight_schema():
    with _connect_test_database() as connection:
        database_info = connection.execute(
            "SELECT current_database() AS database_name, "
            "current_schema() AS schema_name"
        ).fetchone()
        rows = connection.execute(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = ANY(%s)
            """,
            (list(REQUIRED_COLUMNS),)
        ).fetchall()
        table_rows = connection.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = ANY(%s)
            """,
            (list(REQUIRED_COLUMNS),)
        ).fetchall()
        found_tables = {row["table_name"] for row in table_rows}
        found = {}
        found_types = {}
        for row in rows:
            found.setdefault(row["table_name"], set()).add(row["column_name"])
            found_types.setdefault(row["table_name"], {})[
                row["column_name"]
            ] = row["data_type"]

        missing_tables = sorted(set(REQUIRED_COLUMNS) - found_tables)
        missing_columns = {
            table: sorted(columns - found.get(table, set()))
            for table, columns in REQUIRED_COLUMNS.items()
            if table in found_tables and columns - found.get(table, set())
        }
        if missing_tables:
            raise DatabasePreflightError(
                "Required tables are missing from the current schema: "
                + ", ".join(missing_tables)
                + ". No schema changes were made."
            )
        if missing_columns:
            details = "; ".join(
                f"{table}: {', '.join(columns)}"
                for table, columns in missing_columns.items()
            )
            raise DatabasePreflightError(
                "Required columns are missing: " + details +
                ". No schema changes were made."
            )
        wrong_types = {
            f"{table}.{column}": found_types.get(table, {}).get(column)
            for table, types in REQUIRED_TYPES.items()
            for column, expected in types.items()
            if found_types.get(table, {}).get(column) != expected
        }
        if wrong_types:
            details = ", ".join(
                f"{column} is {actual!r}"
                for column, actual in wrong_types.items()
            )
            raise DatabasePreflightError(
                "Required PostgreSQL column types do not match: " + details +
                ". No schema changes were made."
            )
        return database_info


def _preflight_monitoring_permissions():
    with _connect_test_database("disabled-puzzles-monitor-check") as observer:
        with _connect_test_database("disabled-puzzles-monitor-target") as target:
            target_pid = target.execute(
                "SELECT pg_backend_pid() AS pid"
            ).fetchone()["pid"]
            visible_activity = _monitor_query(
                observer,
                "SELECT pid FROM pg_stat_activity WHERE pid = %s",
                (target_pid,)
            ).fetchone()
            visible_lock = _monitor_query(
                observer,
                "SELECT pid FROM pg_locks WHERE pid = %s LIMIT 1",
                (target_pid,)
            ).fetchone()
            _monitor_query(
                observer,
                "SELECT pg_blocking_pids(%s) AS blocker_pids",
                (target_pid,)
            ).fetchone()

            if not visible_activity or not visible_lock:
                raise MonitoringPermissionError(
                    "The test role cannot see another test connection in "
                    "pg_stat_activity/pg_locks. Concurrency monitoring would "
                    "be inconclusive; grant visibility to this role and rerun."
                )


def _load_app_without_database_fallback():
    # ai.py uses "from dotenv import load_dotenv". Patch the dotenv module
    # before importing app so ai.py binds the no-op instead of reading .env.
    with patch.dict(os.environ, {
        "APP_ENV": "test",
        "FLASK_SECRET_KEY": "concurrency-test-only-secret",
        "RENDER": "",
        "GROQ_API_KEY": "concurrency-test-only-placeholder"
    }):
        with patch("dotenv.load_dotenv", return_value=False):
            with patch(
                "psycopg.connect",
                side_effect=AssertionError("app import attempted database access")
            ):
                return importlib.import_module("app")


@contextmanager
def _isolated_test_transaction():
    connection = _connect_test_database(_current_application_name())
    try:
        backend_pid = connection.execute(
            "SELECT pg_backend_pid() AS pid"
        ).fetchone()["pid"]
        captured_pids = getattr(_TRANSACTION_PID_CAPTURE, "pids", None)
        if captured_pids is not None:
            captured_pids.append(backend_pid)
        connection.execute("SET LOCAL lock_timeout = '8s'")
        connection.execute("SET LOCAL statement_timeout = '20s'")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _wait_for_pid_blocking(report_pid, start_pids, start_future, timeout=6):
    deadline = time.monotonic() + timeout
    last_activity = []
    with _connect_test_database() as connection:
        while time.monotonic() < deadline and not start_future.done():
            candidate_pids = list(start_pids)
            if candidate_pids:
                last_activity = _monitor_query(
                    connection,
                    """
                    SELECT pid, state, wait_event_type, wait_event,
                           pg_blocking_pids(pid) AS blocking_pids
                    FROM pg_stat_activity
                    WHERE pid = ANY(%s)
                    """,
                    (candidate_pids,)
                ).fetchall()
                for activity in last_activity:
                    if (
                        activity["wait_event_type"] == "Lock"
                        and report_pid in activity["blocking_pids"]
                    ):
                        return {"blocked": True, "activity": activity}
            threading.Event().wait(0.025)
    return {"blocked": False, "activity": last_activity}


def _format_lock_diagnostics(report_pid, start_pids, observation,
                             start_response, generation_error_type):
    activity = observation["activity"]
    if isinstance(activity, dict):
        activity = [activity]
    states = [
        {
            "pid": row["pid"],
            "state": row["state"],
            "wait_event_type": row["wait_event_type"],
            "wait_event": row["wait_event"],
            "blocking_pids": row["blocking_pids"]
        }
        for row in activity
    ]
    if generation_error_type:
        error_class = f"generation failure ({generation_error_type})"
    elif start_response.status_code == 503:
        error_class = "HTTP 503; generation failure was not confirmed"
    else:
        error_class = "no generation exception was recorded"
    return (
        f"report_pid={report_pid}, request_transaction_pids={list(start_pids)}, "
        f"activity={states}, request_http_status={start_response.status_code}, "
        f"request_error_class={error_class}"
    )


def _holds_granted_advisory_lock(pid):
    with _connect_test_database() as connection:
        row = _monitor_query(
            connection,
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE pid = %s AND locktype = 'advisory' AND granted
            ) AS holds_lock
            """,
            (pid,)
        ).fetchone()
    return row["holds_lock"]


def _decode_state_json(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        return json.loads(value)
    raise TypeError(f"Unsupported state_json value type: {type(value).__name__}")


class PostgreSQLConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global app_module
        if not PREFLIGHT_CONFIRMED:
            raise RuntimeError(
                "Run this file directly and complete its endpoint confirmation "
                "before starting the integration tests."
            )
        app_module = _load_app_without_database_fallback()
        app_module.app.config.update(
            TESTING=True,
            PROPAGATE_EXCEPTIONS=False,
            SECRET_KEY="concurrency-test-only-secret",
            SESSION_COOKIE_SECURE=False
        )

        cls.session_ids = set()
        cls.game_ids = set()
        cls.fingerprints = set()
        cls.transaction_patch = patch.object(
            app_module,
            "_transaction",
            _isolated_test_transaction
        )
        cls.transaction_patch.start()

    @classmethod
    def tearDownClass(cls):
        cleanup_errors = []
        try:
            cls._collect_game_ids()
        except Exception:
            cleanup_errors.append("could not collect all owned game IDs")
        try:
            cls._cleanup_owned_rows()
        except Exception:
            cleanup_errors.append("could not delete all registered test rows")
        finally:
            cls.transaction_patch.stop()
        if cleanup_errors:
            raise RuntimeError(
                "Test cleanup was incomplete: " + "; ".join(cleanup_errors)
            )

    @classmethod
    def _collect_game_ids(cls):
        if not cls.session_ids:
            return
        with _connect_test_database() as connection:
            rows = connection.execute(
                "SELECT state_json FROM game_sessions WHERE session_id = ANY(%s)",
                (list(cls.session_ids),)
            ).fetchall()
            for row in rows:
                state = _decode_state_json(row["state_json"])
                if state.get("game_id"):
                    cls.game_ids.add(state["game_id"])

    @classmethod
    def _cleanup_owned_rows(cls):
        # Each DELETE is scoped to IDs created and registered by this test run.
        with _connect_test_database() as connection:
            if cls.game_ids:
                connection.execute(
                    "DELETE FROM puzzle_reports WHERE game_id = ANY(%s)",
                    (list(cls.game_ids),)
                )
            if cls.fingerprints:
                connection.execute(
                    "DELETE FROM disabled_puzzles WHERE fingerprint = ANY(%s)",
                    (list(cls.fingerprints),)
                )
            if cls.session_ids:
                connection.execute(
                    "DELETE FROM game_sessions WHERE session_id = ANY(%s)",
                    (list(cls.session_ids),)
                )

    def _new_puzzle(self, label):
        token = uuid.uuid4().hex
        return {
            "title": f"Concurrency test {label} {token}",
            "introduction": f"Dedicated concurrency fixture {token}.",
            "question": f"Test-only question {label} {token}?",
            "answer": f"answer-{token}",
            "hints": ["test hint one", "test hint two", "test hint three"],
            "explanation": "Test-only explanation.",
            "content_warning": None,
            "encoding_rule": None
        }

    def _new_client(self, session_id):
        client = app_module.app.test_client()
        with client.session_transaction() as flask_session:
            flask_session["game_session_id"] = session_id
        return client

    def _seed_game(self, mode="general", puzzle=None):
        puzzle = puzzle or self._new_puzzle(mode)
        token = uuid.uuid4().hex
        session_id = f"concurrency-test-session-{token}"
        game_id = f"concurrency-test-game-{token}"
        now = time.time()
        settings = {
            "puzzle_type": next(iter(app_module.PUZZLE_TYPES)),
            "difficulty": next(iter(app_module.DIFFICULTIES)),
            "generation_mode": app_module.GENERATION_MODE,
            "extra_requirements": "",
            "mode": mode
        }
        state = {
            "mode": mode,
            "settings": settings,
            "current_level": 1,
            "total_levels": 4 if mode == "general" else None,
            "puzzle": puzzle,
            "played_questions": [puzzle["question"]],
            "hints_used": 0,
            "total_hint_uses": 0,
            "completed_levels": [],
            "current_attempts": 0,
            "difficulty_counts": {settings["difficulty"]: 1},
            "started_at": now,
            "started_at_text": datetime.fromtimestamp(now, timezone.utc).isoformat(),
            "deadline": now + 300 if mode == "competition" else None,
            "game_id": game_id,
            "reported_levels": [],
            "solved": False,
            "warning_acknowledged": True,
            "finished": False,
            "version": 0
        }
        with _connect_test_database() as connection:
            collision = connection.execute(
                "SELECT 1 FROM game_sessions WHERE session_id = %s",
                (session_id,)
            ).fetchone()
            if collision:
                self.fail("Unexpected collision with test session identifier.")
            connection.execute(
                "INSERT INTO game_sessions (session_id, state_json) VALUES (%s, %s)",
                (session_id, json.dumps(state, ensure_ascii=False))
            )

        self.session_ids.add(session_id)
        self.game_ids.add(game_id)
        return session_id, state, self._new_client(session_id)

    def _disable_puzzle(self, puzzle, game_id):
        fingerprint = app_module._puzzle_fingerprint(puzzle)
        with _connect_test_database() as connection:
            collision = connection.execute(
                "SELECT 1 FROM disabled_puzzles WHERE fingerprint = %s",
                (fingerprint,)
            ).fetchone()
            if collision:
                self.fail("Unexpected collision with test puzzle fingerprint.")
            connection.execute(
                """
                INSERT INTO disabled_puzzles (
                    fingerprint, fingerprint_version, puzzle_type, puzzle_title,
                    puzzle_question, puzzle_answer, source_game_id, source_level,
                    report_category, report_details, disabled_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    fingerprint,
                    app_module.PUZZLE_FINGERPRINT_VERSION,
                    "concurrency-test",
                    puzzle["title"],
                    puzzle["question"],
                    puzzle["answer"],
                    game_id,
                    1,
                    next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES)),
                    "dedicated concurrency integration fixture",
                    datetime.now(timezone.utc)
                )
            )
        self.fingerprints.add(fingerprint)

    def _saved_state(self, session_id):
        with _connect_test_database() as connection:
            row = connection.execute(
                "SELECT state_json FROM game_sessions WHERE session_id = %s",
                (session_id,)
            ).fetchone()
        return _decode_state_json(row["state_json"])

    def test_start_and_report_contend_without_deadlock(self):
        session_id, original_state, reporter = self._seed_game()
        starter = self._new_client(session_id)
        candidate = original_state["puzzle"]
        self.fingerprints.add(app_module._puzzle_fingerprint(candidate))
        report_holds_row = threading.Event()
        allow_report_commit = threading.Event()
        start_name_ready = threading.Event()
        report_pids = []
        start_pids = []
        generation_error_type = {}
        start_holds_advisory_while_blocked = None
        original_save_state = app_module._save_state
        original_generation_error = app_module._generation_error

        def hold_report_transaction(connection, locked_session_id, state):
            original_save_state(connection, locked_session_id, state)
            if locked_session_id == session_id and state["reported_levels"]:
                report_holds_row.set()
                if not allow_report_commit.wait(timeout=10):
                    raise TimeoutError("test did not release report transaction")

        def start_request():
            _TRANSACTION_PID_CAPTURE.pids = start_pids
            start_name_ready.set()
            try:
                return starter.post("/start_game", json={
                    "mode": "general",
                    "puzzle_type": next(iter(app_module.PUZZLE_TYPES)),
                    "difficulty": next(iter(app_module.DIFFICULTIES)),
                    "generation_mode": app_module.GENERATION_MODE,
                    "total_levels": 4,
                    "extra_requirements": ""
                })
            finally:
                _TRANSACTION_PID_CAPTURE.pids = None

        def report_request():
            _TRANSACTION_PID_CAPTURE.pids = report_pids
            try:
                return reporter.post("/report_problem", json={
                    "category": next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES)),
                    "details": "start/report lock-order contention fixture"
                })
            finally:
                _TRANSACTION_PID_CAPTURE.pids = None

        def record_generation_error(title, error):
            generation_error_type["value"] = type(error).__name__
            return original_generation_error(title, error)

        with patch.object(app_module, "generate_puzzle", return_value=candidate):
            with patch.object(
                app_module,
                "_replace_disabled_active_puzzle",
                return_value=None
            ):
                with patch.object(
                    app_module,
                    "_save_state",
                    side_effect=hold_report_transaction
                ):
                    with patch.object(
                        app_module,
                        "_generation_error",
                        side_effect=record_generation_error
                    ), ThreadPoolExecutor(max_workers=2) as executor:
                        report_future = executor.submit(report_request)
                        start_future = None
                        observation = {"blocked": False, "activity": []}
                        try:
                            self.assertTrue(report_holds_row.wait(timeout=8))
                            self.assertTrue(report_pids)
                            report_pid = report_pids[-1]
                            self.assertTrue(_holds_granted_advisory_lock(report_pid))
                            start_future = executor.submit(start_request)
                            self.assertTrue(start_name_ready.wait(timeout=5))
                            observation = _wait_for_pid_blocking(
                                report_pid,
                                start_pids,
                                start_future
                            )
                            if observation["blocked"]:
                                start_holds_advisory_while_blocked = (
                                    _holds_granted_advisory_lock(
                                        observation["activity"]["pid"]
                                    )
                                )
                        finally:
                            allow_report_commit.set()
                        report_response = report_future.result(timeout=16)
                        self.assertIsNotNone(start_future)
                        start_response = start_future.result(timeout=16)

        if not observation["blocked"]:
            self.fail(
                "Could not confirm start PID blocked by report PID; "
                + _format_lock_diagnostics(
                    report_pid,
                    start_pids,
                    observation,
                    start_response,
                    generation_error_type.get("value")
                )
            )
        self.assertFalse(
            start_holds_advisory_while_blocked,
            "start_game acquired advisory lock while still waiting for report's row lock"
        )

        self.assertEqual(report_response.status_code, 200)
        self.assertEqual(start_response.status_code, 503)
        self.assertNotEqual(start_response.status_code, 500)
        self._collect_game_ids()

    def test_report_serializes_before_answer_hint_and_skip_mutations(self):
        operations = ("answer", "hint", "skip_level")
        for operation in operations:
            with self.subTest(operation=operation):
                puzzle = self._new_puzzle(operation)
                session_id, original_state, reporter = self._seed_game(puzzle=puzzle)
                actor = self._new_client(session_id)
                self.fingerprints.add(app_module._puzzle_fingerprint(puzzle))
                report_has_session_lock = threading.Event()
                allow_report_commit = threading.Event()
                report_name_ready = threading.Event()
                operation_name_ready = threading.Event()
                report_pids = []
                operation_pids = []
                original_save_state = app_module._save_state
                operation_holds_advisory_while_blocked = None
                observation = {"blocked": False, "activity": []}

                def hold_report_transaction(connection, locked_session_id, state):
                    original_save_state(connection, locked_session_id, state)
                    if locked_session_id == session_id and state["reported_levels"]:
                        report_has_session_lock.set()
                        if not allow_report_commit.wait(timeout=8):
                            raise TimeoutError("report test did not release transaction")

                paths = {
                    "answer": ("/check_answer", {"answer": puzzle["answer"]}),
                    "hint": ("/hint", {"hint_number": 1}),
                    "skip_level": ("/skip_level", {
                        "game_id": original_state["game_id"],
                        "level": original_state["current_level"],
                        # report_problem increments version once before the
                        # operation obtains its row lock.
                        "version": original_state["version"] + 1
                    })
                }

                def run_operation(operation_path, payload):
                    _TRANSACTION_PID_CAPTURE.pids = operation_pids
                    operation_name_ready.set()
                    try:
                        return actor.post(operation_path, json=payload)
                    finally:
                        _TRANSACTION_PID_CAPTURE.pids = None

                def run_report():
                    _TRANSACTION_PID_CAPTURE.pids = report_pids
                    report_name_ready.set()
                    try:
                        return reporter.post(
                            "/report_problem",
                            json={
                                "category": next(iter(
                                    app_module.QUESTION_ERROR_REPORT_CATEGORIES
                                )),
                                "details": f"concurrency case {operation}"
                            }
                        )
                    finally:
                        _TRANSACTION_PID_CAPTURE.pids = None

                with patch.object(
                    app_module,
                    "_replace_disabled_active_puzzle",
                    return_value=None
                ):
                    with patch.object(
                        app_module,
                        "_save_state",
                        side_effect=hold_report_transaction
                    ):
                        with ThreadPoolExecutor(max_workers=2) as executor:
                            report_future = executor.submit(
                                run_report
                            )
                            operation_future = None
                            try:
                                self.assertTrue(report_name_ready.wait(timeout=5))
                                self.assertTrue(report_has_session_lock.wait(timeout=8))
                                self.assertTrue(report_pids)
                                report_pid = report_pids[-1]
                                self.assertTrue(_holds_granted_advisory_lock(report_pid))
                                operation_path, payload = paths[operation]
                                operation_future = executor.submit(
                                    run_operation,
                                    operation_path,
                                    payload
                                )
                                self.assertTrue(operation_name_ready.wait(timeout=5))
                                observation = _wait_for_pid_blocking(
                                    report_pid,
                                    operation_pids,
                                    operation_future
                                )
                                if observation["blocked"]:
                                    operation_holds_advisory_while_blocked = (
                                        _holds_granted_advisory_lock(
                                            observation["activity"]["pid"]
                                        )
                                    )
                            finally:
                                allow_report_commit.set()
                            report_response = report_future.result(timeout=16)
                            self.assertIsNotNone(operation_future)
                            operation_response = operation_future.result(timeout=16)

                if not observation["blocked"]:
                    self.fail(
                        f"{operation} was not confirmed blocked by report PID; "
                        + _format_lock_diagnostics(
                            report_pids[-1] if report_pids else None,
                            operation_pids,
                            observation,
                            operation_response,
                            None
                        )
                    )
                self.assertFalse(
                    operation_holds_advisory_while_blocked,
                    f"{operation} acquired advisory lock while waiting for report's row lock"
                )

                self.assertEqual(report_response.status_code, 200)
                self.assertEqual(operation_response.status_code, 409)
                self.assertTrue(operation_response.json["puzzle_disabled"])
                after = self._saved_state(session_id)
                self.assertEqual(after["current_level"], original_state["current_level"])
                self.assertEqual(after["completed_levels"], original_state["completed_levels"])
                self.assertEqual(
                    app_module._sum_scores(after["completed_levels"]),
                    app_module._sum_scores(original_state["completed_levels"])
                )
                self.assertEqual(after["hints_used"], original_state["hints_used"])
                self.assertEqual(after["total_hint_uses"], original_state["total_hint_uses"])
                self.assertEqual(after["current_attempts"], original_state["current_attempts"])
                self.assertEqual(after["puzzle"], original_state["puzzle"])
                self.assertEqual(after["solved"], original_state["solved"])
                self.assertEqual(after["finished"], original_state["finished"])
                self.assertEqual(
                    after["difficulty_counts"],
                    original_state["difficulty_counts"]
                )

    def test_competition_replacement_preserves_original_deadline(self):
        puzzle = self._new_puzzle("competition-source")
        session_id, original_state, client = self._seed_game(
            mode="competition",
            puzzle=puzzle
        )
        self._disable_puzzle(puzzle, original_state["game_id"])
        replacement = self._new_puzzle("competition-replacement")

        with patch.object(app_module, "generate_puzzle", return_value=replacement):
            response = client.get("/game_state")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json.get("puzzle_replaced"))
        self.assertEqual(response.json["game"]["mode"], "competition")
        self.assertEqual(response.json["game"]["level"], original_state["current_level"])
        self.assertEqual(response.json["game"]["deadline"], original_state["deadline"])

    def test_failed_restart_keeps_database_session_and_hides_old_prompt(self):
        session_id, original_state, client = self._seed_game()
        disabled_candidate = self._new_puzzle("failed-restart")
        self._disable_puzzle(disabled_candidate, original_state["game_id"])

        with patch.object(
            app_module,
            "generate_puzzle",
            return_value=disabled_candidate
        ):
            response = client.post("/start_game", json={
                "mode": "general",
                "puzzle_type": next(iter(app_module.PUZZLE_TYPES)),
                "difficulty": next(iter(app_module.DIFFICULTIES)),
                "generation_mode": app_module.GENERATION_MODE,
                "total_levels": 4,
                "extra_requirements": ""
            })

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._saved_state(session_id)["game_id"],
            original_state["game_id"]
        )
        script = (Path(__file__).parent / "static" / "script.js").read_text(
            encoding="utf-8"
        )
        start_handler = script.split("async function startGame()", 1)[1].split(
            "async function continuePuzzle()", 1
        )[0]
        self.assertIn('roundContent.classList.add("hidden")', start_handler)


def main():
    global EXPECTED_HOST, PREFLIGHT_CONFIRMED, TEST_DATABASE_URL
    parser = argparse.ArgumentParser(
        description="Run the opt-in PostgreSQL disabled-puzzle concurrency tests."
    )
    test_names = unittest.defaultTestLoader.getTestCaseNames(
        PostgreSQLConcurrencyTests
    )
    parser.add_argument(
        "--test",
        choices=test_names,
        metavar="TEST_NAME",
        help="run only one named PostgreSQLConcurrencyTests method"
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="check connectivity, schema, and monitoring visibility without running tests"
    )
    args = parser.parse_args()

    TEST_DATABASE_URL = os.environ.get(TEST_URL_ENV, "").strip()
    EXPECTED_HOST = os.environ.get(EXPECTED_HOST_ENV, "").strip()
    if not TEST_DATABASE_URL:
        raise SystemExit(
            f"{TEST_URL_ENV} is required. Refusing to fall back to DATABASE_URL."
        )
    if not EXPECTED_HOST:
        raise SystemExit(
            f"{EXPECTED_HOST_ENV} is required; no database connection was opened."
        )

    try:
        actual_host = _validated_host()
    except Exception as error:
        raise SystemExit(f"Endpoint validation failed: {error}") from None

    try:
        database_info = _preflight_schema()
    except DatabasePreflightError as error:
        raise SystemExit(f"Test database preflight failed: {error}") from None
    except psycopg.Error as error:
        raise SystemExit(
            "Test database preflight query failed "
            f"(error type: {type(error).__name__}, "
            f"SQLSTATE: {error.sqlstate or 'unavailable'}). "
            "No schema changes were made; server details were suppressed."
        ) from None
    except Exception as error:
        raise SystemExit(
            "Test database preflight failed unexpectedly "
            f"(error type: {type(error).__name__}, SQLSTATE: unavailable). "
            "No schema changes were made; details were suppressed."
        ) from None

    try:
        _preflight_monitoring_permissions()
    except MonitoringPermissionError as error:
        raise SystemExit(f"Monitoring permission check failed: {error}") from None
    except DatabasePreflightError as error:
        raise SystemExit(f"Monitoring connection failed: {error}") from None
    except psycopg.Error as error:
        raise SystemExit(
            "Monitoring preflight query failed "
            f"(error type: {type(error).__name__}, "
            f"SQLSTATE: {error.sqlstate or 'unavailable'}). "
            "No tests were run; server details were suppressed."
        ) from None
    except Exception as error:
        raise SystemExit(
            "Monitoring preflight failed unexpectedly "
            f"(error type: {type(error).__name__}, SQLSTATE: unavailable). "
            "No tests were run; details were suppressed."
        ) from None

    if args.preflight_only:
        print(
            f"Preflight passed for {actual_host}/{database_info['database_name']} "
            f"(schema: {database_info['schema_name']}); no tests or writes were run."
        )
        raise SystemExit(0)

    database_name = database_info["database_name"]
    schema_name = database_info["schema_name"]
    confirmation = f"CONFIRM {actual_host}/{database_name}"
    print(f"Verified endpoint hostname: {actual_host}")
    print(f"Connected database: {database_name}")
    print(f"Current schema: {schema_name}")
    if not sys.stdin.isatty():
        raise SystemExit(
            "Interactive confirmation is required; no tests were run."
        )
    print(f"Type exactly '{confirmation}' to allow test writes and cleanup.")
    try:
        typed_confirmation = input("> ").strip()
    except EOFError:
        raise SystemExit("Confirmation was not received; no tests were run.") from None
    if typed_confirmation != confirmation:
        raise SystemExit("Endpoint confirmation did not match; no tests were run.")

    PREFLIGHT_CONFIRMED = True

    if args.test:
        suite = unittest.TestSuite([
            PostgreSQLConcurrencyTests(args.test)
        ])
    else:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(
            PostgreSQLConcurrencyTests
        )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
