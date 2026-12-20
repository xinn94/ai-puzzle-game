import hashlib
import json
import os
import secrets
import sys
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql

import migrate_game_data


_ENABLE_TESTS = os.environ.get("RUN_POSTGRES_INTEGRATION_TESTS") == "1"
_HAS_DATABASE_URL = bool(os.environ.get("DATABASE_URL", "").strip())
_APP_WAS_IMPORTED = "app" in sys.modules or "ai" in sys.modules
app_module = None

if _ENABLE_TESTS and _HAS_DATABASE_URL and not _APP_WAS_IMPORTED:
    with patch.dict(os.environ, {
        "APP_ENV": "production",
        "FLASK_SECRET_KEY": "postgres-integration-test-secret",
        "GROQ_API_KEY": "postgres-integration-test-no-api-key",
        "RENDER": "",
    }):
        with patch("dotenv.load_dotenv", return_value=False):
            with patch("builtins.print"):
                with patch("groq.Groq", return_value=object()):
                    import app as app_module


class PostgreSQLIntegrationError(RuntimeError):
    pass


def _connect_postgres(read_only=False):
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise PostgreSQLIntegrationError(
            "DATABASE_URL is unavailable in the process environment."
        )

    connection = None
    try:
        connection = psycopg.connect(database_url, connect_timeout=5)
        if read_only:
            connection.execute("SET TRANSACTION READ ONLY")
        return connection
    except Exception:
        if connection is not None:
            connection.close()
        raise PostgreSQLIntegrationError(
            "PostgreSQL connection failed; details suppressed."
        ) from None


def _execute(connection, query, parameters=()):
    try:
        return connection.execute(query, parameters)
    except psycopg.Error as error:
        raise PostgreSQLIntegrationError(
            f"PostgreSQL operation failed ({type(error).__name__}); "
            "details suppressed."
        ) from None


def _digest_rows(rows):
    digest = hashlib.sha256()
    for row in rows:
        for value in row:
            encoded = str(value).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    return digest.digest()


def _read_baseline():
    connection = _connect_postgres(read_only=True)
    try:
        schema = _execute(
            connection,
            "SELECT current_schema()"
        ).fetchone()[0]

        for table in (
            "game_sessions",
            "puzzle_reports",
            "leaderboard_scores",
            "feedback_entries",
        ):
            exists = _execute(
                connection,
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = %s AND table_name = %s
                """,
                (schema, table),
            ).fetchone()
            if exists is None:
                raise PostgreSQLIntegrationError(
                    f"Required PostgreSQL table is missing: {table}."
                )

        for table in ("game_sessions", "puzzle_reports"):
            migrate_game_data._validate_postgres_schema(
                connection,
                schema,
                table
            )

        session_rows = _execute(
            connection,
            sql.SQL(
                "SELECT session_id, state_json FROM {} ORDER BY session_id"
            ).format(sql.Identifier(schema, "game_sessions")),
        ).fetchall()
        if len(session_rows) != 3:
            raise PostgreSQLIntegrationError(
                "Expected exactly 3 existing game sessions before testing."
            )

        counts = {}
        for table in (
            "puzzle_reports",
            "leaderboard_scores",
            "feedback_entries",
        ):
            counts[table] = _execute(
                connection,
                sql.SQL("SELECT COUNT(*) FROM {}").format(
                    sql.Identifier(schema, table)
                ),
            ).fetchone()[0]

        if counts["puzzle_reports"] != 0:
            raise PostgreSQLIntegrationError(
                "Expected puzzle_reports to be empty before testing."
            )

        return {
            "schema": schema,
            "game_sessions_count": len(session_rows),
            "game_sessions_digest": _digest_rows(session_rows),
            "table_counts": counts,
        }
    except psycopg.Error as error:
        raise PostgreSQLIntegrationError(
            f"PostgreSQL preflight failed ({type(error).__name__}); "
            "details suppressed."
        ) from None
    finally:
        connection.close()


@unittest.skipUnless(
    _ENABLE_TESTS and _HAS_DATABASE_URL and not _APP_WAS_IMPORTED,
    "Set RUN_POSTGRES_INTEGRATION_TESTS=1 and provide DATABASE_URL in the "
    "process environment; run this module alone."
)
class PostgreSQLSessionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._patches = []
        cls._start_patch(patch.dict(os.environ, {
            "APP_ENV": "production",
            "FLASK_SECRET_KEY": "postgres-integration-test-secret",
            "GROQ_API_KEY": "postgres-integration-test-no-api-key",
            "RENDER": "",
        }))
        cls._start_patch(patch.dict(app_module.app.config, {
            "TESTING": True,
            "SECRET_KEY": "postgres-integration-test-secret",
            "SESSION_COOKIE_SECURE": False,
        }))
        cls._start_patch(patch.object(
            app_module.sqlite3,
            "connect",
            side_effect=AssertionError(
                "Production integration tests must not use SQLite."
            )
        ))
        cls._start_patch(patch.object(
            app_module,
            "generate_puzzle",
            side_effect=AssertionError(
                "AI generation is disabled in PostgreSQL integration tests."
            )
        ))

        try:
            is_postgres, database_url = app_module._database_target()
            if not is_postgres:
                raise PostgreSQLIntegrationError(
                    "APP_ENV did not select PostgreSQL."
                )

            cls.baseline = _read_baseline()
            schema_key = (
                "postgresql",
                hashlib.sha256(database_url.encode("utf-8")).hexdigest()
            )
            app_module._GAME_SCHEMA_KEYS.add(schema_key)
            cls.schema = cls.baseline["schema"]
        except Exception:
            cls._stop_patches()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            current = _read_baseline()
            unchanged = (
                current["game_sessions_count"]
                == cls.baseline["game_sessions_count"]
                and current["game_sessions_digest"]
                == cls.baseline["game_sessions_digest"]
                and current["table_counts"] == cls.baseline["table_counts"]
            )
            if not unchanged:
                raise AssertionError(
                    "Original game session contents or protected table counts changed."
                )
        finally:
            cls._stop_patches()
            super().tearDownClass()

    @classmethod
    def _start_patch(cls, patcher):
        patcher.start()
        cls._patches.append(patcher)

    @classmethod
    def _stop_patches(cls):
        for patcher in reversed(getattr(cls, "_patches", [])):
            patcher.stop()
        cls._patches = []

    def setUp(self):
        token = secrets.token_hex(16)
        self.session_id = "pg-integration-" + token
        self.marker = "postgres-app-test:" + token
        self.allowed_state_json = set()

        self.addCleanup(self._assert_original_data_unchanged)
        self.addCleanup(self._cleanup_test_session)
        self._assert_test_session_absent()

    def _assert_original_data_unchanged(self):
        current = _read_baseline()
        unchanged = (
            current["game_sessions_count"]
            == self.baseline["game_sessions_count"]
            and current["game_sessions_digest"]
            == self.baseline["game_sessions_digest"]
            and current["table_counts"] == self.baseline["table_counts"]
        )
        self.assertTrue(
            unchanged,
            "Original game session contents or protected table counts changed."
        )

    def _assert_test_session_absent(self):
        connection = _connect_postgres(read_only=True)
        try:
            row = _execute(
                connection,
                sql.SQL(
                    "SELECT 1 FROM {} WHERE session_id = %s"
                ).format(sql.Identifier(self.schema, "game_sessions")),
                (self.session_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertIsNone(
            row,
            "The generated test session ID already exists; refusing to write."
        )

    def _cleanup_test_session(self):
        connection = _connect_postgres()
        try:
            with connection.transaction():
                row = _execute(
                    connection,
                    sql.SQL(
                        "SELECT state_json FROM {} "
                        "WHERE session_id = %s FOR UPDATE"
                    ).format(sql.Identifier(self.schema, "game_sessions")),
                    (self.session_id,),
                ).fetchone()

                if row is not None:
                    state_json = row[0]
                    try:
                        state = json.loads(state_json)
                    except (TypeError, json.JSONDecodeError):
                        raise PostgreSQLIntegrationError(
                            "Cleanup refused: test session contents are invalid."
                        ) from None

                    if (
                        not isinstance(state, dict)
                        or state.get("_integration_test_marker") != self.marker
                        or state_json not in self.allowed_state_json
                    ):
                        raise PostgreSQLIntegrationError(
                            "Cleanup refused: session ID, marker, or contents "
                            "do not match this test."
                        )

                    result = _execute(
                        connection,
                        sql.SQL(
                            "DELETE FROM {} "
                            "WHERE session_id = %s AND state_json = %s "
                            "AND position(%s in state_json) > 0"
                        ).format(sql.Identifier(self.schema, "game_sessions")),
                        (self.session_id, state_json, self.marker),
                    )
                    if result.rowcount != 1:
                        raise PostgreSQLIntegrationError(
                            "Cleanup refused: expected exactly one matching test row."
                        )
        except psycopg.Error as error:
            raise PostgreSQLIntegrationError(
                f"Test-session cleanup failed ({type(error).__name__}); "
                "details suppressed."
            ) from None
        finally:
            connection.close()

        verification = _connect_postgres(read_only=True)
        try:
            remaining = _execute(
                verification,
                sql.SQL(
                    "SELECT COUNT(*) FROM {} WHERE session_id = %s"
                ).format(sql.Identifier(self.schema, "game_sessions")),
                (self.session_id,),
            ).fetchone()[0]
        finally:
            verification.close()
        if remaining != 0:
            raise PostgreSQLIntegrationError(
                "Test-session cleanup verification failed."
            )

    def test_real_postgres_session_crud_and_rollback(self):
        state = {
            "mode": "general",
            "puzzle": {"question": "Integration-test-only question"},
            "version": 0,
            "_integration_test_marker": self.marker,
        }
        initial_json = json.dumps(state, ensure_ascii=False)
        self.allowed_state_json.add(initial_json)

        try:
            with app_module._transaction() as connection:
                inserted = connection.execute(
                    sql.SQL(
                        "INSERT INTO {} (session_id, state_json) "
                        "VALUES (%s, %s) ON CONFLICT DO NOTHING "
                        "RETURNING session_id"
                    ).format(sql.Identifier(self.schema, "game_sessions")),
                    (self.session_id, initial_json),
                ).fetchone()
                self.assertIsNotNone(
                    inserted,
                    "The unique test session could not be inserted safely."
                )

            with app_module._transaction() as connection:
                loaded = app_module._load_state(connection, self.session_id)
            self.assertTrue(
                loaded is not None
                and loaded.get("_integration_test_marker") == self.marker
                and loaded.get("version") == 0,
                "The inserted PostgreSQL session did not read back correctly."
            )

            with app_module._transaction() as connection:
                loaded = app_module._load_state(connection, self.session_id)
                self.assertIsNotNone(loaded)
                loaded["version"] = 1
                loaded["updated_test_marker"] = self.marker
                updated_json = json.dumps(loaded, ensure_ascii=False)
                self.allowed_state_json.add(updated_json)
                app_module._save_state(connection, self.session_id, loaded)

            with app_module._transaction() as connection:
                updated = app_module._load_state(connection, self.session_id)
            self.assertTrue(
                updated is not None
                and updated.get("_integration_test_marker") == self.marker
                and updated.get("updated_test_marker") == self.marker
                and updated.get("version") == 1,
                "The PostgreSQL session update did not persist correctly."
            )

            class RollbackProbe(Exception):
                pass

            with self.assertRaises(RollbackProbe):
                with app_module._transaction() as connection:
                    rollback_state = app_module._load_state(
                        connection,
                        self.session_id
                    )
                    rollback_state["version"] = 2
                    app_module._save_state(
                        connection,
                        self.session_id,
                        rollback_state
                    )
                    raise RollbackProbe()

            with app_module._transaction() as connection:
                after_rollback = app_module._load_state(
                    connection,
                    self.session_id
                )
            self.assertTrue(
                after_rollback is not None
                and after_rollback.get("version") == 1,
                "PostgreSQL rollback did not preserve the prior session state."
            )

            with app_module._transaction() as connection:
                row = app_module._game_execute(
                    connection,
                    """
                    SELECT state_json FROM game_sessions
                    WHERE session_id = ? FOR UPDATE
                    """,
                    (self.session_id,),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertTrue(
                    row["state_json"] == updated_json
                    and self.marker in row["state_json"],
                    "Refusing to delete a session with unexpected contents."
                )
                deleted = app_module._game_execute(
                    connection,
                    """
                    DELETE FROM game_sessions
                    WHERE session_id = ? AND state_json = ?
                      AND position(? IN state_json) > 0
                    """,
                    (self.session_id, updated_json, self.marker),
                )
                self.assertEqual(
                    deleted.rowcount,
                    1,
                    "Expected exactly one matching test session to be deleted."
                )

            with app_module._transaction() as connection:
                remaining = app_module._game_execute(
                    connection,
                    "SELECT 1 FROM game_sessions WHERE session_id = ?",
                    (self.session_id,),
                ).fetchone()
            self.assertIsNone(remaining, "The test session still exists.")
        except psycopg.Error as error:
            raise PostgreSQLIntegrationError(
                f"PostgreSQL app operation failed ({type(error).__name__}); "
                "details suppressed."
            ) from None
