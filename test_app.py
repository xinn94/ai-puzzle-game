import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch


_TEST_ENVIRONMENT = {
    "APP_ENV": "development",
    "DATABASE_URL": "",
    "FEEDBACK_ADMIN_TOKEN": "",
    "FLASK_SECRET_KEY": "test-only-flask-secret",
    "GAME_DB_PATH": "",
    "GROQ_API_KEY": "test-only-not-a-real-key",
    "RENDER": "",
}

with patch.dict(os.environ, _TEST_ENVIRONMENT):
    with patch("dotenv.load_dotenv", return_value=False):
        with patch("builtins.print"):
            import app as app_module


class MultiLevelGameTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.environment_patch = patch.dict(os.environ, _TEST_ENVIRONMENT)
        self.environment_patch.start()
        self.game_schema_keys_patch = patch.object(
            app_module,
            "_GAME_SCHEMA_KEYS",
            set()
        )
        self.game_schema_keys_patch.start()
        self.config_patch = patch.dict(
            app_module.app.config,
            {
                "TESTING": True,
                "SECRET_KEY": "test-only-flask-secret",
                "SESSION_COOKIE_SECURE": False,
                "GAME_DB_PATH": str(Path(self.temp_dir.name) / "games.sqlite3")
            }
        )
        self.production_patch = patch.object(app_module, "IS_PRODUCTION", False)
        self.postgres_guard_patch = patch.object(
            app_module.psycopg,
            "connect",
            side_effect=AssertionError(
                "test_app must not open a PostgreSQL connection"
            )
        )
        self.database_path = Path(self.temp_dir.name) / "games.sqlite3"
        self.production_patch.start()
        self.config_patch.start()
        self.postgres_guard_patch.start()
        self.client = app_module.app.test_client()
        self.generated_count = 0
        self.generation_queue = []
        self.generation_calls = []
        self.generator_patch = patch(
            "app.generate_puzzle",
            side_effect=self.generate_puzzle
        )
        self.generator_patch.start()

    def tearDown(self):
        self.generator_patch.stop()
        self.postgres_guard_patch.stop()
        self.config_patch.stop()
        self.production_patch.stop()
        self.game_schema_keys_patch.stop()
        self.environment_patch.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def puzzle(title, content_warning=None):
        return {
            "title": title,
            "introduction": "A short introduction.",
            "question": f"Question with enough information: {title}.",
            "answer": "SOLUTION",
            "hints": ["Hint one.", "Hint two.", "Hint three."],
            "explanation": "A complete explanation.",
            "content_warning": content_warning,
            "encoding_rule": None
        }

    def generate_puzzle(self, **kwargs):
        self.generation_calls.append(kwargs)
        if self.generation_queue:
            puzzle = self.generation_queue.pop(0)
            if isinstance(puzzle, Exception):
                raise puzzle
            return puzzle

        self.generated_count += 1
        return self.puzzle(f"Generated puzzle {self.generated_count}")

    def persist_disabled_puzzle(self, puzzle):
        fingerprint = app_module._puzzle_fingerprint(puzzle)
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            connection.execute(
                """INSERT INTO disabled_puzzles (
                    fingerprint, fingerprint_version, puzzle_type, puzzle_title,
                    puzzle_question, puzzle_answer, source_game_id, source_level,
                    report_category, report_details, disabled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fingerprint,
                    app_module.PUZZLE_FINGERPRINT_VERSION,
                    "type",
                    puzzle["title"],
                    puzzle["question"],
                    puzzle["answer"],
                    "source",
                    1,
                    next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES)),
                    "test",
                    "2026-01-01T00:00:00+00:00"
                )
            )
        return fingerprint

    def saved_game_state(self):
        with closing(sqlite3.connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT state_json FROM game_sessions ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return json.loads(row[0]) if row else None

    def start_game(self, total_levels=3, mode="general", difficulty="中等"):
        return self.client.post("/start_game", json={
            "mode": mode,
            "puzzle_type": "混合推理",
            "difficulty": difficulty,
            "generation_mode": "混合",
            "total_levels": total_levels,
            "extra_requirements": "Keep it concise."
        })

    def test_general_question_count_limits_and_existing_generator(self):
        for count in (1, 3, 5, 10, 50):
            with self.subTest(total_levels=count):
                response = self.start_game(count)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["game"]["total_levels"], count)
                self.assertEqual(response.json["game"]["level"], 1)
                self.assertEqual(response.json["game"]["maximum_score"], 500)

        self.assertEqual(len(self.generation_calls), 5)
        self.assertTrue(all(call["generation_mode"] == "混合" for call in self.generation_calls))
        for count in (0, 51):
            invalid = self.client.post("/start_game", json={"total_levels": count})
            self.assertEqual(invalid.status_code, 400)

    def test_letter_reference_uses_rule_or_a1_fallback_and_hides_for_other_types(self):
        mapped_puzzle = self.puzzle("Letter puzzle")
        mapped_puzzle["question"] = "Use A=0, B=1 ... Z=25."
        mapped_puzzle["encoding_rule"] = "A=0"
        self.generation_queue.append(mapped_puzzle)
        letter_game = self.client.post("/start_game", json={
            "puzzle_type": "字母密碼",
            "difficulty": "簡單",
            "generation_mode": "混合",
            "total_levels": 3
        }).json["game"]
        pairs = letter_game["puzzle"]["letter_number_mapping"]["pairs"]
        self.assertEqual(len(pairs), 26)
        self.assertEqual(pairs[0], {"letter": "A", "number": 0})
        self.assertEqual(pairs[-1], {"letter": "Z", "number": 25})
        self.assertTrue(letter_game["puzzle"]["letter_number_mapping"]["applies_to_puzzle"])

        mapped_puzzle["question"] = "Use A=1 ... Z=26."
        self.generation_queue.append(mapped_puzzle)
        mismatched_game = self.client.post("/start_game", json={
            "puzzle_type": "字母密碼",
            "difficulty": "簡單",
            "generation_mode": "混合",
            "total_levels": 3
        })
        default_mapping = mismatched_game.json["game"]["puzzle"][
            "letter_number_mapping"
        ]
        self.assertEqual(default_mapping["rule"], "A=1")
        self.assertFalse(default_mapping["applies_to_puzzle"])
        self.assertEqual(default_mapping["pairs"][0], {"letter": "A", "number": 1})
        self.assertEqual(default_mapping["pairs"][-1], {"letter": "Z", "number": 26})

        shifted_puzzle = self.puzzle("Letter shift puzzle")
        shifted_puzzle["encoding_rule"] = None
        self.generation_queue.append(shifted_puzzle)
        shifted_game = self.client.post("/start_game", json={
            "puzzle_type": "字母密碼",
            "difficulty": "簡單",
            "generation_mode": "混合",
            "total_levels": 3
        }).json["game"]
        self.assertEqual(
            shifted_game["puzzle"]["letter_number_mapping"]["rule"],
            "A=1"
        )
        self.assertFalse(
            shifted_game["puzzle"]["letter_number_mapping"]["applies_to_puzzle"]
        )

        non_letter_puzzle = self.puzzle("Number puzzle")
        self.generation_queue.append(non_letter_puzzle)
        non_letter_game = self.client.post("/start_game", json={
            "puzzle_type": "數字推理",
            "difficulty": "簡單",
            "generation_mode": "混合",
            "total_levels": 3
        }).json["game"]
        self.assertIsNone(
            non_letter_game["puzzle"]["letter_number_mapping"]
        )

    def test_warning_must_be_acknowledged_before_question_is_revealed(self):
        self.generation_queue.append(
            self.puzzle("Sensitive puzzle", "Content warning.")
        )
        started = self.start_game().json["game"]
        self.assertEqual(started["phase"], "awaiting_warning")
        self.assertNotIn("question", started["puzzle"])

        continued = self.client.post("/continue_puzzle").json["game"]
        self.assertEqual(continued["phase"], "question")
        self.assertIn("question", continued["puzzle"])
        self.assertEqual(self.client.post("/skip_puzzle").status_code, 409)

    def test_hints_scoring_answer_idempotency_and_final_summary(self):
        self.assertEqual(self.start_game().status_code, 200)

        wrong = self.client.post("/check_answer", json={"answer": "WRONG"}).json
        self.assertFalse(wrong["correct"])
        self.assertEqual(wrong["game"]["current_level_score"], 166.7)
        self.assertEqual(wrong["game"]["total_score"], 0)

        first_hint = self.client.post("/hint", json={"hint_number": 1}).json
        repeated_hint = self.client.post("/hint", json={"hint_number": 1}).json
        self.assertTrue(first_hint["score_deducted"])
        self.assertFalse(repeated_hint["score_deducted"])
        self.assertEqual(repeated_hint["game"]["hints_used"], 1)
        self.assertEqual(repeated_hint["game"]["current_level_score"], 158.3)
        self.assertEqual(repeated_hint["game"]["total_hint_uses"], 1)

        correct = self.client.post("/check_answer", json={"answer": "SOLUTION"}).json
        self.assertTrue(correct["correct"])
        self.assertEqual(correct["game"]["phase"], "solved")
        self.assertEqual(correct["game"]["result"]["level_score"], 158.3)
        self.assertEqual(correct["game"]["total_score"], 158.3)
        self.assertEqual(correct["game"]["level"], 1)

        duplicate_answer = self.client.post(
            "/check_answer",
            json={"answer": "SOLUTION"}
        ).json
        self.assertEqual(duplicate_answer["game"]["total_score"], 158.3)
        self.assertEqual(duplicate_answer["game"]["completed_count"], 1)
        self.assertEqual(self.client.post("/hint", json={"hint_number": 2}).status_code, 409)

        next_round = self.client.post("/next_level").json["game"]
        self.assertEqual(next_round["level"], 2)
        self.assertNotEqual(next_round["puzzle"]["title"], "Generated puzzle 1")
        self.assertEqual(next_round["hints_used"], 0)
        self.assertEqual(next_round["current_level_score"], 166.7)
        self.assertEqual(next_round["total_score"], 158.3)

        self.client.post("/check_answer", json={"answer": "SOLUTION"})
        self.client.post("/next_level")
        for hint_number in (1, 2, 3):
            response = self.client.post(
                "/hint",
                json={"hint_number": hint_number}
            ).json
            self.assertTrue(response["score_deducted"])

        final = self.client.post(
            "/check_answer",
            json={"answer": "SOLUTION"}
        ).json["game"]
        self.assertEqual(final["phase"], "finished")
        self.assertEqual(final["summary"]["total_score"], 441.7)
        self.assertEqual(final["summary"]["maximum_score"], 500)
        self.assertEqual(final["summary"]["completed_levels"], 3)
        self.assertEqual(final["summary"]["correct_count"], 3)
        self.assertEqual(final["summary"]["total_hint_uses"], 4)
        self.assertEqual(
            [round_score["score"] for round_score in final["summary"]["round_scores"]],
            [158.3, 166.7, 116.7]
        )

    def test_next_level_retries_ai_output_that_repeats_a_previous_question(self):
        first = self.start_game().json["game"]
        duplicate = self.puzzle("Duplicate title")
        duplicate["question"] = first["puzzle"]["question"]
        unique = self.puzzle("New AI question")
        self.generation_queue.extend([duplicate, unique])

        self.client.post("/check_answer", json={"answer": "SOLUTION"})
        next_round = self.client.post("/next_level").json["game"]

        self.assertEqual(next_round["level"], 2)
        self.assertEqual(next_round["puzzle"]["question"], unique["question"])
        self.assertEqual(len(self.generation_calls), 3)

    def test_skip_level_scores_zero_is_idempotent_and_skips_last_level_to_summary(self):
        first = self.puzzle("First question")
        second = self.puzzle("Skipped question")
        third = self.puzzle("Final question")
        second["answer"] = "CURRENT-ANSWER"
        third["answer"] = "FINAL-ANSWER"
        self.generation_queue.extend([first, second])
        self.start_game()
        self.client.post("/check_answer", json={"answer": "SOLUTION"})
        second = self.client.post("/next_level").json["game"]
        self.assertEqual(second["level"], 2)
        self.client.post("/hint", json={"hint_number": 1})
        second = self.client.get("/game_state").json["game"]

        skip_payload = {
            "game_id": second["game_id"],
            "level": second["level"],
            "version": second["version"]
        }
        skipped = self.client.post("/skip_level", json=skip_payload)
        self.assertEqual(skipped.status_code, 200)
        skipped_game = skipped.json["game"]
        self.assertEqual(skipped_game["phase"], "solved")
        self.assertEqual(skipped_game["level"], 2)
        self.assertEqual(skipped_game["puzzle"]["question"], second["puzzle"]["question"])
        self.assertEqual(skipped_game["result"]["status"], "skipped")
        self.assertEqual(skipped_game["result"]["answer"], "CURRENT-ANSWER")
        self.assertEqual(skipped_game["result"]["explanation"], "A complete explanation.")
        self.assertEqual(skipped_game["result"]["level_score"], 0)
        self.assertEqual(skipped_game["completed_count"], 2)
        self.assertEqual(skipped_game["total_score"], 166.7)
        self.assertEqual(skipped_game["total_hint_uses"], 1)
        self.assertEqual(len(self.generation_calls), 2)

        repeated = self.client.post("/skip_level", json=skip_payload)
        self.assertEqual(repeated.status_code, 409)
        self.assertEqual(repeated.json["game"]["level"], 2)
        self.assertEqual(repeated.json["game"]["total_score"], 166.7)
        repeated_answer = self.client.post(
            "/check_answer",
            json={"answer": "SOLUTION"}
        ).json["game"]
        self.assertEqual(repeated_answer["result"]["status"], "skipped")
        self.assertEqual(repeated_answer["completed_count"], 2)
        self.assertEqual(repeated_answer["total_score"], 166.7)

        self.generation_queue.append(third)
        third_game = self.client.post("/next_level").json["game"]
        self.assertEqual(third_game["level"], 3)
        self.assertIsNone(third_game["result"])
        self.assertEqual(len(self.generation_calls), 3)

        final_skip_response = self.client.post("/skip_level", json={
            "game_id": third_game["game_id"],
            "level": third_game["level"],
            "version": third_game["version"]
        })
        final_skip = final_skip_response.json["game"]
        self.assertEqual(final_skip["phase"], "solved")
        self.assertEqual(final_skip["level"], 3)
        self.assertEqual(final_skip["result"]["answer"], "FINAL-ANSWER")
        self.assertIsNone(final_skip["summary"])
        self.assertEqual(len(self.generation_calls), 3)

        completed = self.client.post("/next_level").json["game"]
        summary = completed["summary"]
        self.assertEqual(final_skip_response.status_code, 200)
        self.assertEqual(completed["phase"], "finished")
        self.assertEqual(summary["completed_levels"], 3)
        self.assertEqual(summary["correct_count"], 1)
        self.assertEqual(summary["total_score"], 166.7)
        self.assertEqual(summary["total_hint_uses"], 1)
        self.assertEqual(
            [round_score["score"] for round_score in summary["round_scores"]],
            [166.7, 0.0, 0.0]
        )
        self.assertEqual(
            [round_score["status"] for round_score in summary["round_scores"]],
            ["solved", "skipped", "skipped"]
        )
        self.assertEqual(len(self.generation_calls), 3)

    def test_problem_report_is_saved_once_with_puzzle_context_and_redacted_details(self):
        game = self.start_game().json["game"]
        report_payload = {
            "category": "題目條件互相矛盾",
            "details": "請檢查這個線索 gsk_TEST_ONLY_FAKE_REDACTION_TOKEN_123456"
        }

        response = self.client.post("/report_problem", json=report_payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json.get("puzzle_replaced"))
        self.assertTrue(response.json["game"]["report_submitted"])

        duplicate = self.client.post("/report_problem", json=report_payload)
        self.assertEqual(duplicate.status_code, 409)
        connection = sqlite3.connect(self.database_path)
        try:
            reports = connection.execute(
                """
                SELECT game_id, level, puzzle_title, puzzle_introduction,
                       puzzle_question, puzzle_answer, puzzle_explanation,
                       puzzle_type, category, details
                FROM puzzle_reports
                """
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(len(reports), 1)
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            disabled_count = connection.execute(
                "SELECT COUNT(*) FROM disabled_puzzles"
            ).fetchone()[0]
        self.assertEqual(disabled_count, 1)
        report = reports[0]
        self.assertEqual(report[0], game["game_id"])
        self.assertEqual(report[1], 1)
        self.assertEqual(report[2], game["puzzle"]["title"])
        self.assertEqual(report[3], game["puzzle"]["introduction"])
        self.assertEqual(report[4], game["puzzle"]["question"])
        self.assertEqual(report[5], "SOLUTION")
        self.assertEqual(report[6], "A complete explanation.")
        self.assertEqual(report[7], "混合推理")
        self.assertEqual(report[8], report_payload["category"])
        self.assertNotIn("gsk_", report[9])

    def test_problem_report_and_state_update_roll_back_together(self):
        self.start_game()
        payload = {
            "category": "題目條件互相矛盾",
            "details": "測試交易原子性"
        }

        with patch(
            "app._save_state",
            side_effect=RuntimeError("forced state update failure")
        ):
            with self.assertRaises(RuntimeError):
                self.client.post("/report_problem", json=payload)

        connection = sqlite3.connect(self.database_path)
        try:
            report_count = connection.execute(
                "SELECT COUNT(*) FROM puzzle_reports"
            ).fetchone()[0]
        finally:
            connection.close()

        state = self.client.get("/game_state").json["game"]
        self.assertEqual(report_count, 0)
        self.assertFalse(state["report_submitted"])

    def test_question_error_categories_disable_but_other_categories_do_not(self):
        disabling = sorted(app_module.QUESTION_ERROR_REPORT_CATEGORIES)
        non_disabling = app_module.REPORT_CATEGORIES - app_module.QUESTION_ERROR_REPORT_CATEGORIES

        for index, category in enumerate(disabling + sorted(non_disabling)):
            with self.subTest(category=category):
                candidate = self.puzzle(f"Report category {index}")
                self.generation_queue = [candidate]
                started = self.start_game()
                self.assertEqual(started.status_code, 200)
                fingerprint = app_module._puzzle_fingerprint(candidate)
                response = self.client.post("/report_problem", json={
                    "category": category,
                    "details": "test"
                })
                self.assertEqual(response.status_code, 200)

                with closing(sqlite3.connect(self.database_path)) as connection, connection:
                    found = connection.execute(
                        "SELECT report_category FROM disabled_puzzles WHERE fingerprint = ?",
                        (fingerprint,)
                    ).fetchone()
                if category in app_module.QUESTION_ERROR_REPORT_CATEGORIES:
                    self.assertEqual(found, (category,))
                else:
                    self.assertIsNone(found)

    def test_puzzle_fingerprint_normalizes_case_unicode_and_whitespace(self):
        first = {
            "introduction": "Lead-in\r\nText",
            "question": "Which Ａ, 2?",
            "answer": "ＦＯＯ!"
        }
        equivalent = {
            "introduction": "lead-in text",
            "question": "which a, 2?",
            "answer": "foo!"
        }
        changed_punctuation = {**equivalent, "answer": "foo"}

        self.assertEqual(
            app_module._puzzle_fingerprint(first),
            app_module._puzzle_fingerprint(equivalent)
        )
        self.assertNotEqual(
            app_module._puzzle_fingerprint(first),
            app_module._puzzle_fingerprint(changed_punctuation)
        )

    def test_duplicate_reports_for_same_puzzle_keep_one_disable_record(self):
        shared_puzzle = self.puzzle("Shared reported puzzle")
        self.generation_queue = [shared_puzzle, shared_puzzle]
        first_client = self.client
        second_client = app_module.app.test_client()
        self.assertEqual(self.start_game().status_code, 200)
        with patch.object(self, "client", second_client):
            self.assertEqual(self.start_game().status_code, 200)

        category = next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES))
        first_response = first_client.post("/report_problem", json={
            "category": category,
            "details": "duplicate fingerprint"
        })
        self.assertEqual(first_response.status_code, 200)
        second_response = second_client.post("/report_problem", json={
            "category": category,
            "details": "duplicate fingerprint"
        })
        self.assertEqual(second_response.status_code, 200)
        self.assertTrue(second_response.json.get("puzzle_replaced"))

        fingerprint = app_module._puzzle_fingerprint(shared_puzzle)
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            disabled_count = connection.execute(
                "SELECT COUNT(*) FROM disabled_puzzles WHERE fingerprint = ?",
                (fingerprint,)
            ).fetchone()[0]
            reports_count = connection.execute(
                "SELECT COUNT(*) FROM puzzle_reports WHERE category = ?",
                (category,)
            ).fetchone()[0]
        self.assertEqual(disabled_count, 1)
        self.assertEqual(reports_count, 1)

    def test_disabled_puzzle_is_shared_across_modes_and_can_be_reenabled(self):
        disabled = self.puzzle("Shared disabled puzzle")
        allowed = self.puzzle("Allowed replacement")
        fingerprint = app_module._puzzle_fingerprint(disabled)
        with app_module._transaction():
            pass
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            connection.execute(
                """INSERT INTO disabled_puzzles (
                    fingerprint, fingerprint_version, puzzle_type, puzzle_title,
                    puzzle_question, puzzle_answer, source_game_id, source_level,
                    report_category, report_details, disabled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (fingerprint, app_module.PUZZLE_FINGERPRINT_VERSION, "type",
                 disabled["title"], disabled["question"], disabled["answer"],
                 "source", 1, next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES)), "test", "2026-01-01T00:00:00+00:00")
            )

        for mode in ("general", "infinite", "competition"):
            self.generation_queue = [disabled, allowed]
            response = self.start_game(mode=mode)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["game"]["puzzle"]["title"], allowed["title"])

        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            connection.execute(
                "DELETE FROM disabled_puzzles WHERE fingerprint = ?", (fingerprint,)
            )
        self.generation_queue = [disabled]
        response = self.start_game(mode="competition")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["game"]["puzzle"]["title"], disabled["title"])

    def test_three_disabled_candidates_fail_without_saving_a_game(self):
        disabled = self.puzzle("Repeated disabled candidate")
        fingerprint = app_module._puzzle_fingerprint(disabled)
        with app_module._transaction():
            pass
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            connection.execute(
                """INSERT INTO disabled_puzzles (
                    fingerprint, fingerprint_version, puzzle_type, puzzle_title,
                    puzzle_question, puzzle_answer, source_game_id, source_level,
                    report_category, report_details, disabled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (fingerprint, app_module.PUZZLE_FINGERPRINT_VERSION, "type",
                 disabled["title"], disabled["question"], disabled["answer"],
                 "source", 1, next(iter(app_module.QUESTION_ERROR_REPORT_CATEGORIES)), "test", "2026-01-01T00:00:00+00:00")
            )
        self.generation_queue = [disabled, disabled, disabled]

        response = self.start_game()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(self.generation_calls), 3)
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM game_sessions"
            ).fetchone()[0], 0)

    def test_already_issued_unanswered_disabled_puzzle_is_replaced_in_place(self):
        shared_puzzle = self.puzzle("Already issued puzzle")
        reporter = app_module.app.test_client()
        victim = app_module.app.test_client()
        self.generation_queue = [shared_puzzle, shared_puzzle]
        with patch.object(self, "client", reporter):
            self.assertEqual(self.start_game(mode="competition").status_code, 200)
        with patch.object(self, "client", victim):
            started = self.start_game(mode="competition")
        original = started.json["game"]

        with patch.object(self, "client", reporter):
            reported = reporter.post("/report_problem", json={
                "category": "題目沒有正確答案",
                "details": "test"
            })
        self.assertEqual(reported.status_code, 200)
        self.generation_queue = [self.puzzle("Safe replacement")]

        refreshed = victim.get("/game_state")

        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(refreshed.json.get("puzzle_replaced"))
        replacement = refreshed.json["game"]
        self.assertEqual(replacement["puzzle"]["title"], "Safe replacement")
        self.assertEqual(replacement["level"], original["level"])
        self.assertEqual(replacement["mode"], original["mode"])
        self.assertEqual(replacement["total_score"], original["total_score"])
        self.assertEqual(replacement["phase"], "question")
        self.assertEqual(replacement["deadline"], original["deadline"])

    def test_session_row_is_locked_before_registry_for_new_game_and_report(self):
        original_load = app_module._load_state
        original_lock = app_module._lock_puzzle_registry
        events = []

        def record_load(connection, session_id):
            events.append("session")
            return original_load(connection, session_id)

        def record_registry_lock(connection):
            events.append("registry")
            return original_lock(connection)

        with patch.object(app_module, "_load_state", side_effect=record_load):
            with patch.object(
                app_module,
                "_lock_puzzle_registry",
                side_effect=record_registry_lock
            ):
                self.assertEqual(self.start_game().status_code, 200)
        self.assertEqual(events[:2], ["session", "registry"])

        events.clear()
        with patch.object(app_module, "_load_state", side_effect=record_load):
            with patch.object(
                app_module,
                "_lock_puzzle_registry",
                side_effect=record_registry_lock
            ):
                response = self.client.post("/report_problem", json={
                    "category": next(iter(
                        app_module.REPORT_CATEGORIES
                        - app_module.QUESTION_ERROR_REPORT_CATEGORIES
                    )),
                    "details": "lock ordering test"
                })
        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(events.count("session"), 1)
        self.assertGreaterEqual(events.count("registry"), 1)
        self.assertLess(events.index("session"), events.index("registry"))

    def test_mock_postgres_lock_sql_orders_session_before_registry_for_new_session(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = None

        state = app_module._lock_session_then_puzzle_registry(
            connection,
            "new-session-without-row"
        )

        self.assertIsNone(state)
        statements = [call.args[0] for call in connection.execute.call_args_list]
        self.assertIn("FOR UPDATE", statements[0])
        self.assertIn("pg_advisory_xact_lock", statements[1])

    def test_disabled_answer_hint_and_skip_are_rejected_without_state_change(self):
        for operation in ("answer", "hint", "skip_level"):
            with self.subTest(operation=operation):
                puzzle = self.puzzle(f"Disabled operation {operation}")
                self.generation_queue = [puzzle]
                started = self.start_game()
                game = started.json["game"]
                self.persist_disabled_puzzle(puzzle)
                state_before = self.saved_game_state()

                payloads = {
                    "answer": {"answer": "SOLUTION"},
                    "hint": {"hint_number": 1},
                    "skip_level": {
                        "game_id": game["game_id"],
                        "level": game["level"],
                        "version": game["version"]
                    }
                }
                with patch.object(
                    app_module,
                    "_replace_disabled_active_puzzle",
                    return_value=None
                ):
                    response = self.client.post(
                        {
                            "answer": "/check_answer",
                            "hint": "/hint",
                            "skip_level": "/skip_level"
                        }[operation],
                        json=payloads[operation]
                    )

                self.assertEqual(response.status_code, 409)
                self.assertTrue(response.json["puzzle_disabled"])
                state_after = self.saved_game_state()
                self.assertEqual(state_after["current_level"], state_before["current_level"])
                self.assertEqual(state_after["completed_levels"], state_before["completed_levels"])
                self.assertEqual(state_after["hints_used"], state_before["hints_used"])
                self.assertEqual(state_after["total_hint_uses"], state_before["total_hint_uses"])
                self.assertEqual(state_after["current_attempts"], state_before["current_attempts"])

                self.generation_queue = [self.puzzle(f"Replacement {operation}")]
                refreshed = self.client.get("/game_state")
                self.assertTrue(refreshed.json.get("puzzle_replaced"))
                self.assertEqual(refreshed.json["game"]["level"], game["level"])

    def test_disabled_warning_skip_is_replaced_before_skip_can_change_state(self):
        puzzle = self.puzzle("Disabled warning skip", content_warning="warning")
        self.generation_queue = [puzzle]
        game = self.start_game().json["game"]
        self.persist_disabled_puzzle(puzzle)
        state_before = self.saved_game_state()

        with patch.object(
            app_module,
            "_replace_disabled_active_puzzle",
            return_value=None
        ):
            response = self.client.post("/skip_puzzle")

        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json["puzzle_disabled"])
        state_after = self.saved_game_state()
        self.assertEqual(state_after["current_level"], state_before["current_level"])
        self.assertEqual(state_after["completed_levels"], state_before["completed_levels"])
        self.assertEqual(state_after["puzzle"], state_before["puzzle"])

        self.generation_queue = [self.puzzle("Warning replacement")]
        refreshed = self.client.get("/game_state")
        self.assertTrue(refreshed.json.get("puzzle_replaced"))
        self.assertEqual(refreshed.json["game"]["level"], game["level"])

    def test_failed_disabled_replacement_hides_state_and_does_not_advance_game(self):
        puzzle = self.puzzle("Replacement failure source")
        self.generation_queue = [puzzle]
        self.start_game()
        self.persist_disabled_puzzle(puzzle)
        state_before = self.saved_game_state()
        self.generation_queue = [puzzle, puzzle, puzzle]

        response = self.client.get("/game_state")

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json["puzzle_disabled"])
        self.assertNotIn("game", response.json)
        state_after = self.saved_game_state()
        self.assertEqual(state_after["version"], state_before["version"])
        self.assertEqual(state_after["current_level"], state_before["current_level"])

    def test_utc_disabled_at_storage_is_explicit_in_sqlite_and_postgres(self):
        local_time = app_module.datetime(
            2026, 12, 21, 20, 0, tzinfo=app_module.timezone(app_module.timedelta(hours=8))
        )
        with closing(sqlite3.connect(":memory:")) as sqlite_connection:
            sqlite_value = app_module._database_utc_timestamp(
                sqlite_connection,
                local_time
            )
        postgres_value = app_module._database_utc_timestamp(
            MagicMock(),
            local_time
        )

        self.assertEqual(sqlite_value, "2026-12-21T12:00:00+00:00")
        self.assertIsInstance(postgres_value, app_module.datetime)
        self.assertEqual(postgres_value.tzinfo, app_module.timezone.utc)

    def test_failed_restart_hides_old_prompt_but_keeps_server_session(self):
        original_puzzle = self.puzzle("Existing game before failed restart")
        self.generation_queue = [original_puzzle]
        original_game = self.start_game().json["game"]
        disabled_candidate = self.puzzle("Disabled restart candidate")
        self.persist_disabled_puzzle(disabled_candidate)
        self.generation_queue = [disabled_candidate] * 3

        failed_restart = self.start_game()

        self.assertEqual(failed_restart.status_code, 503)
        state_after = self.saved_game_state()
        self.assertEqual(state_after["game_id"], original_game["game_id"])
        script = (Path(__file__).parent / "static" / "script.js").read_text(
            encoding="utf-8"
        )
        start_game_source = script.split("async function startGame()", 1)[1].split(
            "async function continuePuzzle()", 1
        )[0]
        self.assertIn('roundContent.classList.add("hidden")', start_game_source)

    def test_browser_history_tracks_major_screens_without_replaying_game_requests(self):
        script = (Path(__file__).parent / "static" / "script.js").read_text(
            encoding="utf-8"
        )
        self.assertIn('"pushState"', script)
        self.assertIn("window.history.replaceState(", script)
        self.assertIn(
            'window.addEventListener("popstate", handleNavigationPopState)',
            script
        )
        for screen in ("home", "settings", "game", "summary", "statistics", "feedback"):
            self.assertIn(f'"{screen}"', script)

        pop_handler = script.split(
            "function handleNavigationPopState(event) {", 1
        )[1].split("\nfunction initializeNavigation()", 1)[0]
        self.assertNotIn("requestJson(", pop_handler)
        self.assertNotIn("postJson(", pop_handler)
        self.assertIn("showNavigationScreen(entry.screen", pop_handler)

    def test_feedback_is_persisted_with_taipei_time_and_duplicate_safe(self):
        payload = {
            "category": "修改建議",
            "title": "想分享一個建議",
            "details": "請考慮這項調整。",
            "submission_id": "0123456789abcdef0123456789abcdef"
        }

        response = self.client.post("/api/feedback", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["duplicate"])
        self.assertTrue(response.json["created_at"].endswith("+08:00"))

        duplicate = self.client.post("/api/feedback", json=payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.json["duplicate"])

        changed_payload = {**payload, "details": "另一段內容"}
        conflict = self.client.post("/api/feedback", json=changed_payload)
        self.assertEqual(conflict.status_code, 409)

        connection = sqlite3.connect(self.database_path)
        try:
            rows = connection.execute(
                """
                SELECT category, title, details, created_at
                FROM feedback_entries
                """
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], (
            payload["category"],
            payload["title"],
            payload["details"]
        ))
        self.assertTrue(rows[0][3].endswith("+08:00"))

    def test_feedback_rejects_missing_or_invalid_fields(self):
        submission_id = "0123456789abcdef0123456789abcdef"
        invalid_payloads = [
            {"category": "不支援的類型", "title": "標題", "details": "內容"},
            {"category": "題目問題", "title": "   ", "details": "內容"},
            {"category": "題目問題", "title": "標題", "details": " \n "}
        ]
        for payload in invalid_payloads:
            response = self.client.post(
                "/api/feedback",
                json={**payload, "submission_id": submission_id}
            )
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json["success"])

    def test_feedback_storage_failure_is_reported_without_success(self):
        payload = {
            "category": "其他",
            "title": "儲存測試",
            "details": "回饋內容",
            "submission_id": "0123456789abcdef0123456789abcdef"
        }
        with patch(
            "app._portal_transaction",
            side_effect=sqlite3.OperationalError("database unavailable")
        ):
            response = self.client.post("/api/feedback", json=payload)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json["success"])
        self.assertIn("無法儲存", response.json["message"])

    def test_health_checks_database_and_reports_unhealthy_on_failure(self):
        with patch.dict(
            "os.environ",
            {"APP_ENV": "production", "DATABASE_URL": ""}
        ):
            production_without_database = self.client.get("/health")
        self.assertEqual(production_without_database.status_code, 503)
        self.assertFalse(self.database_path.exists())

        healthy = self.client.get("/health")
        self.assertEqual(healthy.status_code, 200)
        self.assertEqual(healthy.json["status"], "ok")
        self.assertEqual(healthy.json["database"], "sqlite-development")

        with patch(
            "app._portal_transaction",
            side_effect=sqlite3.OperationalError("database unavailable")
        ):
            unhealthy = self.client.get("/health")
        self.assertEqual(unhealthy.status_code, 503)
        self.assertEqual(unhealthy.json["status"], "unhealthy")

    def test_local_database_ignores_database_url(self):
        with patch.dict("os.environ", {
            "APP_ENV": "development",
            "DATABASE_URL": "postgresql://not-used"
        }):
            started = self.start_game()
            self.assertEqual(started.status_code, 200)

            feedback = self.client.post("/api/feedback", json={
                "category": "其他",
                "title": "SQLite 隔離測試",
                "details": "使用本機資料庫",
                "submission_id": "1123456789abcdef0123456789abcdef"
            })
            self.assertEqual(feedback.status_code, 200)

            with app_module._transaction() as connection:
                self.assertIsInstance(connection, sqlite3.Connection)
            with app_module._portal_transaction() as connection:
                self.assertIsInstance(connection, sqlite3.Connection)

        self.assertTrue(self.database_path.exists())
        self.assertEqual(
            self.client.get("/health").json["database"],
            "sqlite-development"
        )

    def test_production_without_database_url_fails_for_game_and_portal(self):
        with patch.dict("os.environ", {
            "APP_ENV": "production",
            "DATABASE_URL": ""
        }):
            with self.assertRaises(app_module.DatabaseConfigurationError):
                with app_module._transaction():
                    pass
            with self.assertRaises(app_module.DatabaseConfigurationError):
                with app_module._portal_transaction():
                    pass

        self.assertFalse(self.database_path.exists())

    def test_postgres_game_transaction_uses_shared_schema_and_locks_session(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = {
            "state_json": json.dumps({"puzzle": {"question": "Stored question"}})
        }
        with patch.dict("os.environ", {
            "APP_ENV": "production",
            "DATABASE_URL": "postgres://mock-host/mock-db"
        }):
            with patch.object(
                app_module.psycopg,
                "connect",
                return_value=connection
            ) as connect:
                with app_module._transaction() as transaction:
                    state = app_module._load_state(transaction, "session-1")
                    app_module._save_state(transaction, "session-1", state)

        connect.assert_called_once_with(
            "postgresql://mock-host/mock-db",
            row_factory=app_module.dict_row,
            connect_timeout=5
        )
        statements = [
            call.args[0] for call in connection.execute.call_args_list
        ]
        self.assertEqual(
            statements[:len(app_module.GAME_DATA_POSTGRES_DDL)],
            list(app_module.GAME_DATA_POSTGRES_DDL.values())
        )
        self.assertTrue(any("FOR UPDATE" in statement for statement in statements))
        self.assertTrue(any("VALUES (%s, %s)" in statement for statement in statements))
        self.assertEqual(connection.commit.call_count, 2)
        connection.rollback.assert_not_called()
        connection.close.assert_called_once()

    def test_postgres_game_transaction_rolls_back_on_failure(self):
        connection = MagicMock()
        database_url = "postgresql://mock-host/mock-db"
        app_module._GAME_SCHEMA_KEYS.add((
            "postgresql",
            app_module.hashlib.sha256(database_url.encode("utf-8")).hexdigest()
        ))
        with patch.dict("os.environ", {
            "APP_ENV": "production",
            "DATABASE_URL": database_url
        }):
            with patch.object(
                app_module.psycopg,
                "connect",
                return_value=connection
            ):
                with self.assertRaisesRegex(RuntimeError, "forced failure"):
                    with app_module._transaction():
                        raise RuntimeError("forced failure")

        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()

    def test_postgres_portal_transaction_uses_app_env_target(self):
        connection = MagicMock()
        with patch.dict("os.environ", {
            "APP_ENV": "production",
            "DATABASE_URL": "postgres://mock-host/mock-db"
        }):
            with patch.object(
                app_module.psycopg,
                "connect",
                return_value=connection
            ) as connect:
                with patch("app._ensure_portal_schema") as ensure_schema:
                    with app_module._portal_transaction() as transaction:
                        app_module._portal_execute(
                            transaction,
                            "SELECT %s",
                            ("portal-value",)
                        )

        connect.assert_called_once_with(
            "postgresql://mock-host/mock-db",
            row_factory=app_module.dict_row,
            connect_timeout=5
        )
        self.assertTrue(ensure_schema.call_args.args[1])
        connection.execute.assert_called_once_with(
            "SELECT %s",
            ("portal-value",)
        )
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    def test_feedback_admin_requires_auth_and_filters_stored_feedback(self):
        payload = {
            "category": "修改建議",
            "title": "<script>alert(1)</script>",
            "details": "回饋內容",
            "submission_id": "0123456789abcdef0123456789abcdef"
        }
        self.assertEqual(self.client.post("/api/feedback", json=payload).status_code, 200)
        self.assertEqual(self.client.get("/admin/feedback").status_code, 503)

        with patch.dict("os.environ", {"FEEDBACK_ADMIN_TOKEN": "test-admin-token"}):
            unauthorized = self.client.get("/admin/feedback")
            self.assertEqual(unauthorized.status_code, 401)

            authorized = self.client.get(
                "/admin/feedback?category=%E4%BF%AE%E6%94%B9%E5%BB%BA%E8%AD%B0",
                headers={"Authorization": "Basic YWRtaW46dGVzdC1hZG1pbi10b2tlbg=="}
            )
        self.assertEqual(authorized.status_code, 200)
        self.assertIn(b"&lt;script&gt;", authorized.data)
        self.assertNotIn(b"<script>alert(1)</script>", authorized.data)
        self.assertIn("回饋內容".encode("utf-8"), authorized.data)

    def test_warning_skip_and_generation_failures_preserve_game_state(self):
        self.generation_queue.extend([
            self.puzzle("Sensitive puzzle", "Content warning."),
            RuntimeError("start generation failed"),
            RuntimeError("skip generation failed"),
            self.puzzle("Replacement puzzle"),
            RuntimeError("next level generation failed")
        ])

        started = self.start_game().json["game"]
        self.assertEqual(started["phase"], "awaiting_warning")
        self.assertNotIn("question", started["puzzle"])
        self.assertNotIn("SOLUTION", json.dumps(started, ensure_ascii=False))
        self.assertEqual(self.start_game().status_code, 503)
        unchanged_start = self.client.get("/game_state").json["game"]
        self.assertEqual(unchanged_start["puzzle"]["title"], "Sensitive puzzle")
        self.assertEqual(self.client.post("/hint", json={"hint_number": 1}).status_code, 409)

        failed_skip = self.client.post("/skip_puzzle")
        self.assertEqual(failed_skip.status_code, 503)
        unchanged = self.client.get("/game_state").json["game"]
        self.assertEqual(unchanged["level"], 1)
        self.assertEqual(unchanged["puzzle"]["title"], "Sensitive puzzle")
        self.assertEqual(unchanged["phase"], "awaiting_warning")

        replacement = self.client.post("/skip_puzzle").json["game"]
        self.assertEqual(replacement["level"], 1)
        self.assertEqual(replacement["phase"], "question")
        self.assertEqual(replacement["total_score"], 0)
        self.assertEqual(replacement["total_hint_uses"], 0)

        self.client.post("/check_answer", json={"answer": "SOLUTION"})
        failed_next = self.client.post("/next_level")
        self.assertEqual(failed_next.status_code, 503)
        preserved = self.client.get("/game_state").json["game"]
        self.assertEqual(preserved["level"], 1)
        self.assertEqual(preserved["phase"], "solved")
        self.assertEqual(preserved["total_score"], 166.7)

    def test_browser_sessions_are_isolated_and_restart_clears_only_own_game(self):
        first = self.start_game().json["game"]
        self.assertNotIn("SOLUTION", json.dumps(first, ensure_ascii=False))
        first_cookie = self.client.get_cookie("session").value
        self.assertNotIn("SOLUTION", first_cookie)

        second_client = app_module.app.test_client()
        self.assertIsNone(second_client.get("/game_state").json["game"])
        second = second_client.post("/start_game", json={
            "puzzle_type": "邏輯推理",
            "difficulty": "困難",
            "generation_mode": "混合",
            "total_levels": 5
        }).json["game"]
        self.assertEqual(second["level"], 1)
        self.assertNotEqual(first["puzzle"]["title"], second["puzzle"]["title"])

        self.assertEqual(self.client.post("/restart").status_code, 200)
        self.assertIsNone(self.client.get("/game_state").json["game"])
        self.assertIsNotNone(second_client.get("/game_state").json["game"])

    def test_general_scores_use_unrounded_fraction_for_all_hint_counts(self):
        from fractions import Fraction

        multipliers = (Fraction(1), Fraction(19, 20), Fraction(4, 5), Fraction(7, 10))
        for hints_used, multiplier in enumerate(multipliers):
            with self.subTest(hints_used=hints_used):
                game = self.start_game(total_levels=7).json["game"]
                for hint_number in range(1, hints_used + 1):
                    response = self.client.post(
                        "/hint",
                        json={"hint_number": hint_number}
                    )
                    self.assertEqual(response.status_code, 200)

                answered = self.client.post(
                    "/check_answer",
                    json={"answer": "SOLUTION"}
                ).json["game"]
                exact_score = Fraction(500, 7) * multiplier
                self.assertEqual(
                    answered["result"]["score_exact"],
                    f"{exact_score.numerator}/{exact_score.denominator}"
                )
                self.assertEqual(
                    answered["current_level_score"],
                    round(float(exact_score) + 1e-10, 1)
                )
                self.assertEqual(answered["total_score"], answered["current_level_score"])
                self.client.post("/restart")

    def test_general_final_total_sums_exact_scores_before_display_rounding(self):
        self.start_game(total_levels=7)
        final = None
        for question_number in range(7):
            final = self.client.post(
                "/check_answer",
                json={"answer": "SOLUTION"}
            ).json["game"]
            if question_number < 6:
                final = self.client.post("/next_level").json["game"]

        self.assertEqual(final["phase"], "finished")
        self.assertEqual(final["summary"]["total_score"], 500)
        self.assertEqual(final["summary"]["score_exact"], "500/1")
        self.assertEqual(
            [level["score"] for level in final["summary"]["round_scores"]],
            [71.4] * 7
        )

    def test_infinite_mode_adjusts_difficulty_one_step_and_scores_25_per_solve(self):
        game = self.start_game(
            mode="infinite",
            difficulty="中等"
        ).json["game"]
        self.assertEqual(game["total_levels"], None)
        self.assertEqual(self.generation_calls[-1]["puzzle_type"], "混合推理")
        self.assertEqual(self.generation_calls[-1]["difficulty"], "中等")

        solved = self.client.post(
            "/check_answer",
            json={"answer": "SOLUTION"}
        ).json["game"]
        self.assertEqual(solved["result"]["level_score"], 25)
        harder = self.client.post("/next_level").json["game"]
        self.assertEqual(harder["difficulty"], "困難")
        self.assertEqual(self.generation_calls[-1]["difficulty"], "困難")

        for hint_number in (1, 2, 3):
            self.client.post("/hint", json={"hint_number": hint_number})
        solved_after_hints = self.client.post(
            "/check_answer",
            json={"answer": "SOLUTION"}
        ).json["game"]
        self.assertEqual(solved_after_hints["result"]["level_score"], 25)
        medium = self.client.post("/next_level").json["game"]
        self.assertEqual(medium["difficulty"], "中等")
        self.assertEqual(self.generation_calls[-1]["difficulty"], "中等")

        skipped = self.client.post("/skip_level", json={
            "game_id": medium["game_id"],
            "level": medium["level"],
            "version": medium["version"]
        }).json["game"]
        self.assertEqual(skipped["phase"], "solved")
        self.assertEqual(skipped["difficulty"], "中等")
        self.assertEqual(skipped["result"]["status"], "skipped")
        self.assertEqual(skipped["total_score"], 50)
        self.assertEqual(self.generation_calls[-1]["difficulty"], "中等")

        easier = self.client.post("/next_level").json["game"]
        self.assertEqual(easier["difficulty"], "簡單")
        self.assertEqual(self.generation_calls[-1]["difficulty"], "簡單")

        skipped_again = self.client.post("/skip_level", json={
            "game_id": easier["game_id"],
            "level": skipped["level"],
            "version": skipped["version"]
        }).json["game"]
        self.assertEqual(skipped_again["level"], easier["level"])
        self.assertEqual(self.generation_calls[-1]["difficulty"], "簡單")

    def test_infinite_mode_finishes_at_500_points(self):
        self.start_game(mode="infinite", difficulty="簡單")
        final = None
        for question_number in range(20):
            response = self.client.post(
                "/check_answer",
                json={"answer": "SOLUTION"}
            )
            final = response.json["game"]
            if question_number < 19:
                final = self.client.post("/next_level").json["game"]

        self.assertEqual(final["phase"], "finished")
        self.assertEqual(final["summary"]["total_score"], 500)
        self.assertEqual(final["summary"]["maximum_score"], 500)
        self.assertEqual(final["summary"]["correct_count"], 20)
        self.assertEqual(final["summary"]["total_questions"], 20)
        self.assertEqual(len(self.generation_calls), 20)

    def test_competition_skip_reveals_current_answer_before_next_level(self):
        clock = {"now": 1000.0}
        current = self.puzzle("Competition current")
        current["answer"] = "CURRENT-ANSWER"
        following = self.puzzle("Competition following")
        following["answer"] = "NEXT-ANSWER"
        self.generation_queue.extend([current, following])

        with patch.object(app_module.time, "time", side_effect=lambda: clock["now"]):
            started = self.start_game(mode="competition").json["game"]
            skipped_response = self.client.post("/skip_level", json={
                "game_id": started["game_id"],
                "level": started["level"],
                "version": started["version"]
            })
            skipped = skipped_response.json["game"]
            self.assertEqual(skipped["phase"], "solved")
            self.assertEqual(skipped["level"], started["level"])
            self.assertEqual(skipped["result"]["answer"], "CURRENT-ANSWER")
            self.assertEqual(skipped["result"]["status"], "skipped")
            self.assertEqual(skipped["deadline"], started["deadline"])
            self.assertEqual(len(self.generation_calls), 1)

            following_game = self.client.post("/next_level").json["game"]
            self.assertEqual(following_game["level"], 2)
            self.assertEqual(
                following_game["puzzle"]["question"],
                following["question"]
            )
            self.assertIsNone(following_game["result"])
            self.assertEqual(following_game["deadline"], started["deadline"])
            self.assertEqual(len(self.generation_calls), 2)

    def test_competition_uses_server_deadline_and_disables_hints(self):
        clock = {"now": 1000.0}
        with patch.object(app_module.time, "time", side_effect=lambda: clock["now"]):
            started = self.start_game(
                mode="competition",
                difficulty="困難"
            ).json["game"]
            self.assertEqual(started["mode"], "competition")
            self.assertEqual(started["deadline"], 1600.0)
            self.assertEqual(self.generation_calls[-1]["puzzle_type"], "混合推理")
            self.assertEqual(self.generation_calls[-1]["difficulty"], "中等")
            self.assertEqual(
                self.client.post("/hint", json={"hint_number": 1}).status_code,
                409
            )

            clock["now"] = 1012.0
            solved = self.client.post(
                "/check_answer",
                json={"answer": "SOLUTION"}
            ).json["game"]
            self.assertEqual(solved["result"]["level_score"], 25)
            deadline_before_next = solved["deadline"]

            clock["now"] = 1090.0
            next_question = self.client.post("/next_level").json["game"]
            self.assertEqual(next_question["deadline"], deadline_before_next)
            self.assertEqual(self.generation_calls[-1]["difficulty"], "中等")

            clock["now"] = 1601.0
            finished = self.client.get("/game_state").json["game"]
            self.assertEqual(finished["phase"], "finished")
            self.assertEqual(finished["summary"]["total_score"], 25)
            self.assertEqual(finished["summary"]["correct_count"], 1)
            self.assertEqual(finished["summary"]["unfinished_count"], 1)
            self.assertEqual(finished["summary"]["duration_seconds"], 600.0)

            rejected = self.client.post(
                "/check_answer",
                json={"answer": "SOLUTION"}
            ).json
            self.assertFalse(rejected["correct"])
            self.assertEqual(rejected["game"]["summary"]["total_score"], 25)

    def test_competition_generation_time_counts_against_deadline(self):
        clock = {"now": 3000.0}
        with patch.object(app_module.time, "time", side_effect=lambda: clock["now"]):
            self.start_game(mode="competition")
            self.client.post("/check_answer", json={"answer": "SOLUTION"})

            def slow_generation(**kwargs):
                self.generation_calls.append(kwargs)
                clock["now"] = 3601.0
                return self.puzzle("Generated after deadline")

            with patch("app.generate_puzzle", side_effect=slow_generation):
                finished = self.client.post("/next_level").json["game"]
            self.assertEqual(finished["phase"], "finished")
            self.assertEqual(finished["level"], 1)
            self.assertEqual(finished["summary"]["duration_seconds"], 600.0)
            self.assertEqual(finished["summary"]["unfinished_count"], 0)

    def test_leaderboard_is_shared_validated_and_duplicate_safe(self):
        first_game = self.start_game(total_levels=1).json["game"]
        self.client.post("/check_answer", json={"answer": "SOLUTION"})
        first_summary = self.client.get("/game_state").json["game"]["summary"]
        submitted = self.client.post("/api/leaderboard", json={
            "game_id": first_game["game_id"],
            "nickname": "偵探小星"
        })
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.json["entry"]["score"], 500)
        duplicate = self.client.post("/api/leaderboard", json={
            "game_id": first_game["game_id"],
            "nickname": "偵探小星"
        })
        self.assertEqual(duplicate.status_code, 409)

        second_client = app_module.app.test_client()
        second_game = second_client.post("/start_game", json={
            "mode": "general",
            "total_levels": 1,
            "puzzle_type": "混合推理",
            "difficulty": "中等"
        }).json["game"]
        second_client.post("/check_answer", json={"answer": "SOLUTION"})
        second_client.post("/api/leaderboard", json={
            "game_id": second_game["game_id"],
            "nickname": "另一位玩家"
        })

        board = self.client.get(
            "/api/leaderboard?mode=general&date=" + submitted.json["entry"]["played_date"]
        )
        self.assertEqual(board.status_code, 200)
        self.assertEqual(len(board.json["entries"]), 2)
        self.assertEqual([entry["rank"] for entry in board.json["entries"]], [1, 2])
        self.assertTrue(all(entry["score"] == 500 for entry in board.json["entries"]))
        mine = self.client.get("/api/leaderboard/mine").json["entries"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["nickname"], "偵探小星")

        invalid_nickname = self.client.post("/api/leaderboard", json={
            "game_id": first_game["game_id"],
            "nickname": "<script>alert(1)</script>"
        })
        self.assertEqual(invalid_nickname.status_code, 400)
        self.assertEqual(first_summary["score_exact"], "500/1")

    def test_leaderboard_requires_completed_game_and_valid_date(self):
        game = self.start_game(total_levels=1).json["game"]
        response = self.client.post("/api/leaderboard", json={
            "game_id": game["game_id"],
            "nickname": "Puzzle Fan"
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self.client.get("/api/leaderboard?mode=unknown").status_code,
            400
        )
        self.assertEqual(
            self.client.get("/api/leaderboard?mode=general&date=2026-99-99").status_code,
            400
        )

    def test_leaderboard_ties_use_shorter_duration_and_taipei_calendar_date(self):
        first_client = self.client
        second_client = app_module.app.test_client()
        clock = {"now": 1000.0}
        with patch.object(app_module.time, "time", side_effect=lambda: clock["now"]):
            first = self.start_game(total_levels=1).json["game"]
            clock["now"] = 1002.0
            first_client.post("/check_answer", json={"answer": "SOLUTION"})
            first_client.post("/api/leaderboard", json={
                "game_id": first["game_id"],
                "nickname": "較慢玩家"
            })

            clock["now"] = 2000.0
            second = second_client.post("/start_game", json={
                "mode": "general",
                "total_levels": 1,
                "puzzle_type": "混合推理",
                "difficulty": "中等"
            }).json["game"]
            clock["now"] = 2001.0
            second_client.post("/check_answer", json={"answer": "SOLUTION"})
            second_client.post("/api/leaderboard", json={
                "game_id": second["game_id"],
                "nickname": "較快玩家"
            })

        self.assertEqual(
            app_module._taipei_date(15 * 60 * 60 + 59 * 60),
            "1970-01-01"
        )
        self.assertEqual(app_module._taipei_date(16 * 60 * 60), "1970-01-02")
        response = first_client.get("/api/leaderboard?mode=general&date=1970-01-01")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["entries"][0]["nickname"], "較快玩家")
        self.assertEqual(response.json["entries"][0]["duration_ms"], 1000)
        self.assertEqual(response.json["entries"][1]["duration_ms"], 2000)


if __name__ == "__main__":
    unittest.main()
