import json
import os
import sqlite3
import tempfile
import unittest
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
            "details": "請檢查這個線索 gsk_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
        }

        response = self.client.post("/report_problem", json=report_payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["message"], "感謝你的回報！")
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
            statements[:2],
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
