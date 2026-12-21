import json
import html
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from flask import Flask, Response, jsonify, make_response, render_template, request, session
from psycopg.rows import dict_row

from ai import generate_puzzle
from game import check_answer, get_hint
from game_data_schema import GAME_DATA_POSTGRES_DDL


app = Flask(__name__)
IS_PRODUCTION = (
    os.environ.get("APP_ENV", "").lower() == "production"
    or os.environ.get("RENDER", "").lower() == "true"
)
try:
    TAIPEI_TIMEZONE = ZoneInfo("Asia/Taipei")
except ZoneInfoNotFoundError:
    TAIPEI_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Taipei")

flask_secret_key = os.environ.get("FLASK_SECRET_KEY")
if IS_PRODUCTION and not flask_secret_key:
    raise RuntimeError("正式環境必須設定 FLASK_SECRET_KEY。")

app.config.update(
    SECRET_KEY=flask_secret_key or secrets.token_hex(32),
    GAME_DB_PATH=(
        os.environ.get("GAME_DB_PATH")
        or str(Path(app.instance_path) / "game_sessions.sqlite3")
    ),
    MAX_CONTENT_LENGTH=64 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PRODUCTION
)

PUZZLE_TYPES = {
    "混合推理",
    "字母密碼",
    "數字推理",
    "字詞推理",
    "邏輯推理",
    "符號推理"
}
DIFFICULTIES = {"簡單", "中等", "困難"}
GENERATION_MODE = "混合"
GAME_MODES = {"general", "infinite", "competition"}
MIN_ROUNDS = 1
MAX_ROUNDS = 50
COMPETITION_SECONDS = 600
INFINITE_TARGET_SCORE = 500
INFINITE_LEVELS = ("簡單", "中等", "困難")
HINT_SCORE_MULTIPLIERS = (
    Fraction(1, 1),
    Fraction(19, 20),
    Fraction(4, 5),
    Fraction(7, 10)
)
REPORT_CATEGORIES = {
    "題目沒有正確答案",
    "題目有多個可能答案，且題目所問的答案不唯一",
    "題目條件互相矛盾",
    "題目文字或條件有錯字",
    "正確答案錯誤",
    "解題解析有誤",
    "其他問題"
}
QUESTION_ERROR_REPORT_CATEGORIES = {
    "題目沒有正確答案",
    "題目有多個可能答案，且題目所問的答案不唯一",
    "題目條件互相矛盾",
    "題目文字或條件有錯字",
    "正確答案錯誤"
}
PUZZLE_FINGERPRINT_VERSION = 1
PUZZLE_REGISTRY_LOCK_KEY = 1347762764
FEEDBACK_CATEGORIES = {"題目問題", "修改建議", "鼓勵與肯定", "其他"}
FEEDBACK_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PORTAL_SCHEMA_LOCK = threading.Lock()
_PORTAL_SCHEMA_KEYS = set()
_GAME_SCHEMA_LOCK = threading.Lock()
_GAME_SCHEMA_KEYS = set()
_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:gsk_[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{16,})\b"
)


def _uses_postgres():
    return os.environ.get("APP_ENV", "").strip().lower() == "production"


def _database_target():
    if not _uses_postgres():
        return False, None

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise DatabaseConfigurationError(
            "正式環境必須設定 DATABASE_URL。"
        )
    if database_url.startswith("postgres://"):
        database_url = "postgresql://" + database_url[len("postgres://"):]
    return True, database_url


def _game_execute(connection, query, parameters=()):
    if isinstance(connection, sqlite3.Connection):
        query = query.replace("%s", "?")
    else:
        query = query.replace("?", "%s")
    return connection.execute(query, parameters)


def _ensure_game_schema(connection, database_url):
    schema_key = ("postgresql", hashlib.sha256(
        database_url.encode("utf-8")
    ).hexdigest())
    if schema_key in _GAME_SCHEMA_KEYS:
        return

    with _GAME_SCHEMA_LOCK:
        if schema_key in _GAME_SCHEMA_KEYS:
            return
        for statement in GAME_DATA_POSTGRES_DDL.values():
            connection.execute(statement)
        connection.commit()
        _GAME_SCHEMA_KEYS.add(schema_key)


@contextmanager
def _transaction():
    is_postgres, database_url = _database_target()
    if is_postgres:
        connection = psycopg.connect(
            database_url,
            row_factory=dict_row,
            connect_timeout=5
        )
        try:
            _ensure_game_schema(connection, database_url)
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return

    database_path = Path(app.config["GAME_DB_PATH"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS game_sessions (
                session_id TEXT PRIMARY KEY,
                state_json TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS puzzle_reports (
                report_id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id TEXT NOT NULL,
                level INTEGER NOT NULL,
                puzzle_title TEXT NOT NULL,
                puzzle_introduction TEXT NOT NULL,
                puzzle_question TEXT NOT NULL,
                puzzle_answer TEXT NOT NULL,
                puzzle_explanation TEXT NOT NULL,
                puzzle_type TEXT NOT NULL,
                category TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(game_id, level)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS disabled_puzzles (
                fingerprint TEXT PRIMARY KEY,
                fingerprint_version INTEGER NOT NULL,
                puzzle_type TEXT NOT NULL,
                puzzle_title TEXT NOT NULL,
                puzzle_question TEXT NOT NULL,
                puzzle_answer TEXT NOT NULL,
                source_game_id TEXT NOT NULL,
                source_level INTEGER NOT NULL,
                report_category TEXT NOT NULL,
                report_details TEXT NOT NULL,
                disabled_at TEXT NOT NULL
            )
        """)
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


class DatabaseConfigurationError(RuntimeError):
    pass


def _ensure_portal_schema(connection, is_postgres, schema_key):
    if schema_key in _PORTAL_SCHEMA_KEYS:
        return

    with _PORTAL_SCHEMA_LOCK:
        if schema_key in _PORTAL_SCHEMA_KEYS:
            return

        if is_postgres:
            statements = (
                """
                CREATE TABLE IF NOT EXISTS leaderboard_scores (
                    record_id TEXT PRIMARY KEY,
                    game_id TEXT NOT NULL UNIQUE,
                    owner_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    score_exact TEXT NOT NULL,
                    maximum_score TEXT,
                    duration_ms BIGINT NOT NULL,
                    completed_at TEXT NOT NULL,
                    completed_at_epoch DOUBLE PRECISION NOT NULL,
                    played_date TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS feedback_entries (
                    feedback_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    submission_id VARCHAR(32) NOT NULL UNIQUE,
                    category VARCHAR(32) NOT NULL,
                    title VARCHAR(120) NOT NULL,
                    details TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS leaderboard_mode_date
                ON leaderboard_scores (mode, played_date)
                """,
                """
                CREATE INDEX IF NOT EXISTS leaderboard_owner
                ON leaderboard_scores (owner_id, completed_at_epoch)
                """,
                """
                CREATE INDEX IF NOT EXISTS feedback_category_created_at
                ON feedback_entries (category, created_at)
                """
            )
        else:
            statements = (
                """
                CREATE TABLE IF NOT EXISTS leaderboard_scores (
                    record_id TEXT PRIMARY KEY,
                    game_id TEXT NOT NULL UNIQUE,
                    owner_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    score_exact TEXT NOT NULL,
                    maximum_score TEXT,
                    duration_ms INTEGER NOT NULL,
                    completed_at TEXT NOT NULL,
                    completed_at_epoch REAL NOT NULL,
                    played_date TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS feedback_entries (
                    feedback_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    submission_id TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS leaderboard_mode_date
                ON leaderboard_scores (mode, played_date)
                """,
                """
                CREATE INDEX IF NOT EXISTS leaderboard_owner
                ON leaderboard_scores (owner_id, completed_at_epoch)
                """,
                """
                CREATE INDEX IF NOT EXISTS feedback_category_created_at
                ON feedback_entries (category, created_at)
                """
            )

        for statement in statements:
            connection.execute(statement)
        connection.commit()
        _PORTAL_SCHEMA_KEYS.add(schema_key)


@contextmanager
def _portal_transaction():
    is_postgres, database_url = _database_target()
    if is_postgres:
        connection = psycopg.connect(
            database_url,
            row_factory=dict_row,
            connect_timeout=5
        )
        schema_key = ("postgresql", hashlib.sha256(
            database_url.encode("utf-8")
        ).hexdigest())
    else:
        database_path = Path(app.config["GAME_DB_PATH"])
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        schema_key = ("sqlite", str(database_path.resolve()))

    try:
        _ensure_portal_schema(connection, is_postgres, schema_key)
        if not is_postgres:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _portal_execute(connection, query, parameters=()):
    if isinstance(connection, sqlite3.Connection):
        query = query.replace("%s", "?")
    return connection.execute(query, parameters)


def _load_state(connection, session_id):
    query = "SELECT state_json FROM game_sessions WHERE session_id = ?"
    if not isinstance(connection, sqlite3.Connection):
        query += " FOR UPDATE"
    row = _game_execute(
        connection,
        query,
        (session_id,)
    ).fetchone()
    if not row:
        return None

    state = json.loads(row["state_json"])
    state.setdefault("played_questions", [state["puzzle"]["question"]])
    state.setdefault("version", 0)
    state.setdefault("game_id", session_id)
    state.setdefault("reported_levels", [])
    state.setdefault("mode", "general")
    state.setdefault("total_hint_uses", 0)
    state.setdefault("current_attempts", 0)
    state.setdefault("difficulty_counts", {})
    state.setdefault("started_at", time.time())
    state.setdefault("started_at_text", _utc_iso(state["started_at"]))
    if state["mode"] == "competition":
        state.setdefault(
            "deadline",
            state["started_at"] + COMPETITION_SECONDS
        )
    return state


def _save_state(connection, session_id, state):
    _game_execute(
        connection,
        """
        INSERT INTO game_sessions (session_id, state_json)
        VALUES (?, ?)
        ON CONFLICT(session_id) DO UPDATE SET state_json = excluded.state_json
        """,
        (session_id, json.dumps(state, ensure_ascii=False))
    )


def _read_state():
    session_id = session.get("game_session_id")
    if not isinstance(session_id, str):
        return None

    with _transaction() as connection:
        return _load_state(connection, session_id)


def _question_key(question):
    return re.sub(r"\s+", "", question).casefold()


def _canonical_puzzle_text(value):
    normalized = unicodedata.normalize("NFKC", value)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    return " ".join(normalized.split()).casefold()


def _puzzle_fingerprint(puzzle):
    canonical_content = json.dumps(
        [
            _canonical_puzzle_text(puzzle["introduction"]),
            _canonical_puzzle_text(puzzle["question"]),
            _canonical_puzzle_text(puzzle["answer"])
        ],
        ensure_ascii=False,
        separators=(",", ":")
    )
    fingerprint_input = (
        f"puzzle-v{PUZZLE_FINGERPRINT_VERSION}\0{canonical_content}"
    )
    return hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()


def _lock_puzzle_registry(connection):
    if not isinstance(connection, sqlite3.Connection):
        connection.execute(
            "SELECT pg_advisory_xact_lock(%s)",
            (PUZZLE_REGISTRY_LOCK_KEY,)
        )


def _lock_session_then_puzzle_registry(connection, session_id):
    """Lock an existing session row before the global puzzle registry lock.

    A new session has no row to lock; it still takes the registry lock before
    its first insert. All paths that lock both resources use this order.
    """
    state = _load_state(connection, session_id)
    _lock_puzzle_registry(connection)
    return state


def _database_utc_timestamp(connection, value=None):
    timestamp = value or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise ValueError("disabled_at must be timezone-aware")
    timestamp = timestamp.astimezone(timezone.utc)
    if isinstance(connection, sqlite3.Connection):
        return timestamp.isoformat()
    return timestamp


def _puzzle_is_disabled(connection, puzzle):
    return _game_execute(
        connection,
        "SELECT 1 FROM disabled_puzzles WHERE fingerprint = ?",
        (_puzzle_fingerprint(puzzle),)
    ).fetchone() is not None


def _disabled_puzzle_conflict():
    return jsonify({
        "success": False,
        "puzzle_disabled": True,
        "message": "目前題目已停用，正在取得替代題目。"
    }), 409


def _active_puzzle_is_disabled(connection, state):
    return (
        state is not None
        and not state["solved"]
        and not state["finished"]
        and _puzzle_is_disabled(connection, state["puzzle"])
    )


def _generate_for_settings(settings, excluded_questions=()):
    excluded = {_question_key(question) for question in excluded_questions}
    for _ in range(3):
        puzzle = generate_puzzle(
            puzzle_type=settings["puzzle_type"],
            difficulty=settings["difficulty"],
            generation_mode=settings["generation_mode"],
            extra_requirements=settings["extra_requirements"]
        )
        if _question_key(puzzle["question"]) in excluded:
            continue
        with _transaction() as connection:
            if _puzzle_is_disabled(connection, puzzle):
                continue
        return puzzle
    raise ValueError(
        "AI generated duplicate or disabled puzzles three times; retry later."
    )


def _letter_number_mapping(puzzle_type, puzzle):
    encoding_rule = puzzle.get("encoding_rule")
    question = puzzle["question"]
    if puzzle_type != "字母密碼":
        return None

    first_value = 1
    rule = "A=1"
    applies_to_puzzle = False
    if encoding_rule in ("A=0", "A=1"):
        encoded_first_value = 0 if encoding_rule == "A=0" else 1
        encoded_last_value = encoded_first_value + 25
        normalized_question = question.upper().replace(" ", "")
        if (
            f"A={encoded_first_value}" in normalized_question
            and f"Z={encoded_last_value}" in normalized_question
        ):
            first_value = encoded_first_value
            rule = encoding_rule
            applies_to_puzzle = True

    return {
        "rule": rule,
        "applies_to_puzzle": applies_to_puzzle,
        "pairs": [
            {
                "letter": chr(ord("A") + index),
                "number": first_value + index
            }
            for index in range(26)
        ]
    }


def _utc_iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _fraction_for_level(level):
    if "score_num" in level and "score_den" in level:
        return Fraction(level["score_num"], level["score_den"])
    return Fraction(str(level.get("score", 0)))


def _score_fraction(state, hints_used):
    if state["mode"] == "general":
        base_score = Fraction(500, state["total_levels"])
        return base_score * HINT_SCORE_MULTIPLIERS[min(hints_used, 3)]
    return Fraction(25, 1)


def _sum_scores(levels):
    return sum((_fraction_for_level(level) for level in levels), Fraction(0, 1))


def _display_score(score):
    from decimal import Decimal, ROUND_HALF_UP

    value = Decimal(score.numerator) / Decimal(score.denominator)
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _score_exact(score):
    return f"{score.numerator}/{score.denominator}"


def _public_level(level):
    score = _fraction_for_level(level)
    return {
        **level,
        "score": _display_score(score),
        "score_exact": _score_exact(score)
    }


def _taipei_date(timestamp):
    return datetime.fromtimestamp(
        timestamp,
        TAIPEI_TIMEZONE
    ).date().isoformat()


def _summary(state):
    completed = [_public_level(level) for level in state["completed_levels"]]
    total_score_exact = _sum_scores(state["completed_levels"])
    total_score = _display_score(total_score_exact)
    mode = state["mode"]
    maximum_score = 500 if mode in {"general", "infinite"} else None
    rate = (
        round(float(total_score_exact / maximum_score * 100), 1)
        if maximum_score
        else None
    )
    correct_count = sum(
        1 for level in state["completed_levels"]
        if level.get("status") == "solved"
    )
    skipped_count = sum(
        1 for level in state["completed_levels"]
        if level.get("status") == "skipped"
    )
    unfinished_count = sum(
        1 for level in state["completed_levels"]
        if level.get("status") == "unfinished"
    )
    answered_count = sum(
        1 for level in state["completed_levels"]
        if level.get("attempts", 0) > 0
    )
    accuracy = (
        round(correct_count / answered_count * 100, 1)
        if answered_count
        else 0
    )
    end_time = state.get("end_time", time.time())
    duration_ms = max(0, int(round((end_time - state["started_at"]) * 1000)))
    duration_seconds = round(duration_ms / 1000, 1)
    latest_result = None

    if state["solved"] and completed:
        latest_result = {
            "answer": state["puzzle"]["answer"],
            "explanation": state["puzzle"]["explanation"],
            "level_score": completed[-1]["score"]
        }

    return {
        "game_id": state["game_id"],
        "mode": mode,
        "total_score": total_score,
        "score_exact": _score_exact(total_score_exact),
        "maximum_score": maximum_score,
        "target_score": INFINITE_TARGET_SCORE if mode == "infinite" else None,
        "completed_levels": len(completed),
        "total_questions": (
            state["total_levels"] if mode == "general" else len(completed)
        ),
        "answered_count": answered_count,
        "correct_count": correct_count,
        "skipped_count": skipped_count,
        "unfinished_count": unfinished_count,
        "total_hint_uses": state["total_hint_uses"],
        "score_rate": rate,
        "accuracy": accuracy,
        "round_scores": completed,
        "latest_result": latest_result,
        "started_at": state.get("started_at_text", _utc_iso(state["started_at"])),
        "completed_at": _utc_iso(end_time),
        "duration_seconds": duration_seconds,
        "duration_ms": duration_ms,
        "difficulty_counts": state.get("difficulty_counts", {}),
        "competition_started_at": (
            state.get("started_at_text") if mode == "competition" else None
        ),
        "competition_ended_at": (
            _utc_iso(end_time) if mode == "competition" else None
        )
    }


def _finish_competition(state, now=None):
    if state["finished"]:
        return
    now = time.time() if now is None else now
    if not state["solved"]:
        state["completed_levels"].append({
            "level": state["current_level"],
            "score_num": 0,
            "score_den": 1,
            "hints_used": state["hints_used"],
            "status": "unfinished",
            "attempts": state.get("current_attempts", 0),
            "difficulty": state["settings"]["difficulty"],
            "title": state["puzzle"]["title"],
            "question": state["puzzle"]["question"]
        })
    state["finished"] = True
    state["end_time"] = min(now, state["deadline"])
    state["version"] += 1


def _competition_expired(state, now=None):
    return (
        state["mode"] == "competition"
        and not state["finished"]
        and (time.time() if now is None else now) >= state["deadline"]
    )


def _expired_game_response(state):
    if state is None:
        return jsonify({
            "success": False,
            "message": "遊戲狀態已更新，請重新讀取目前進度。"
        }), 409
    return jsonify({"success": True, "game": _public_game(state)})


def _adjust_difficulty(difficulty, direction):
    current_index = INFINITE_LEVELS.index(difficulty)
    next_index = max(0, min(len(INFINITE_LEVELS) - 1, current_index + direction))
    return INFINITE_LEVELS[next_index]


def _public_game(state):
    puzzle = state["puzzle"]
    warning_pending = bool(puzzle.get("content_warning")) and not state["warning_acknowledged"]

    if state["finished"]:
        phase = "finished"
    elif state["solved"]:
        phase = "solved"
    elif warning_pending:
        phase = "awaiting_warning"
    else:
        phase = "question"

    public_puzzle = {
        "title": puzzle["title"],
        "introduction": puzzle["introduction"],
        "content_warning": puzzle.get("content_warning")
    }
    if not warning_pending:
        public_puzzle["question"] = puzzle["question"]
        public_puzzle["letter_number_mapping"] = _letter_number_mapping(
            state["settings"]["puzzle_type"],
            puzzle
        )

    completed = state["completed_levels"]
    total_score_exact = _sum_scores(completed)
    total_score = _display_score(total_score_exact)
    result = None
    if state["solved"]:
        result_score = _fraction_for_level(completed[-1])
        result = {
            "answer": puzzle["answer"],
            "explanation": puzzle["explanation"],
            "status": completed[-1].get("status", "solved"),
            "level_score": _display_score(result_score),
            "score_exact": _score_exact(result_score),
            "total_score": total_score
        }

    mode = state["mode"]
    if mode == "general":
        progress_percent = round(
            len(completed) / state["total_levels"] * 100,
            1
        )
    elif mode == "infinite":
        progress_percent = round(
            min(total_score, INFINITE_TARGET_SCORE) / INFINITE_TARGET_SCORE * 100,
            1
        )
    else:
        progress_percent = round(
            max(0, min(600, state["deadline"] - time.time())) / 600 * 100,
            1
        )

    current_score = _display_score(_score_fraction(state, state["hints_used"]))
    if mode == "general":
        level_label = f"第 {state['current_level']} / {state['total_levels']} 題"
        progress_label = f"已完成 {len(completed)} / {state['total_levels']} 題"
    elif mode == "infinite":
        level_label = f"第 {state['current_level']} 題・無限模式"
        progress_label = f"距離 500 分目標：{total_score} / 500"
    else:
        level_label = f"第 {state['current_level']} 題・競賽模式"
        progress_label = f"剩餘時間：{max(0, int(state['deadline'] - time.time()))} 秒"

    return {
        "phase": phase,
        "mode": mode,
        "level": state["current_level"],
        "total_levels": state.get("total_levels"),
        "level_label": level_label,
        "progress_label": progress_label,
        "completed_count": len(completed),
        "progress_percent": progress_percent,
        "total_score": total_score,
        "score_exact": _score_exact(total_score_exact),
        "maximum_score": 500 if mode in {"general", "infinite"} else None,
        "current_level_score": (
            result["level_score"] if result else current_score
        ),
        "hints_used": state["hints_used"],
        "total_hint_uses": state["total_hint_uses"],
        "allow_hints": mode != "competition",
        "difficulty": state["settings"]["difficulty"],
        "difficulty_counts": state.get("difficulty_counts", {}),
        "remaining_seconds": (
            max(0, int(state["deadline"] - time.time()))
            if mode == "competition" else None
        ),
        "deadline": state.get("deadline"),
        "current_attempts": state.get("current_attempts", 0),
        "revealed_hints": [
            {
                "hint_number": number,
                "hint": puzzle["hints"][number - 1]
            }
            for number in range(1, state["hints_used"] + 1)
        ],
        "puzzle": public_puzzle,
        "result": result,
        "game_id": state["game_id"],
        "version": state["version"],
        "report_submitted": state["current_level"] in state["reported_levels"],
        "summary": _summary(state) if state["finished"] else None
    }


def _redact_report_text(value):
    api_key = os.environ.get("GROQ_API_KEY")
    if api_key:
        value = value.replace(api_key, "[已隱藏敏感資料]")
    return _SECRET_PATTERN.sub("[已隱藏敏感資料]", value)


def _get_session_game(connection):
    session_id = session.get("game_session_id")
    if not isinstance(session_id, str):
        return None, None
    return session_id, _load_state(connection, session_id)


def _generation_error(action, error):
    app.logger.exception("題目生成失敗（%s）", action)
    detail = str(error).strip() or error.__class__.__name__
    api_key = os.environ.get("GROQ_API_KEY")
    if api_key:
        detail = detail.replace(api_key, "[已隱藏 API 金鑰]")
    return jsonify({
        "success": False,
        "message": f"題目生成失敗（{action}）：{detail}"
    }), 503


def _replace_disabled_active_puzzle(session_id):
    with _transaction() as connection:
        state = _lock_session_then_puzzle_registry(connection, session_id)
        if (
            state is None
            or state["solved"]
            or state["finished"]
            or _competition_expired(state)
            or not _puzzle_is_disabled(connection, state["puzzle"])
        ):
            return None
        expected_version = state["version"]
        settings = dict(state["settings"])
        excluded_questions = list(state["played_questions"])

    replacement = _generate_for_settings(settings, excluded_questions)

    with _transaction() as connection:
        current = _lock_session_then_puzzle_registry(connection, session_id)
        if current is None:
            return None
        if current["version"] != expected_version:
            return current
        if (
            current["solved"]
            or current["finished"]
            or _competition_expired(current)
            or not _puzzle_is_disabled(connection, current["puzzle"])
        ):
            return None
        if _puzzle_is_disabled(connection, replacement):
            raise ValueError("Replacement puzzle was disabled before assignment.")

        current["puzzle"] = replacement
        current["played_questions"].append(replacement["question"])
        current["hints_used"] = 0
        current["current_attempts"] = 0
        current["warning_acknowledged"] = not bool(
            replacement.get("content_warning")
        )
        current["version"] += 1
        _save_state(connection, session_id, current)
        return current


_DISABLED_PUZZLE_GUARD_ENDPOINTS = {
    "game_state",
    "continue_puzzle",
    "skip_puzzle",
    "answer",
    "hint",
    "next_level",
    "skip_level",
    "report_problem"
}


@app.before_request
def guard_disabled_active_puzzle():
    if request.endpoint not in _DISABLED_PUZZLE_GUARD_ENDPOINTS:
        return None
    session_id = session.get("game_session_id")
    if not isinstance(session_id, str):
        return None
    try:
        refreshed = _replace_disabled_active_puzzle(session_id)
    except Exception:
        app.logger.exception("Could not replace a disabled active puzzle")
        return jsonify({
            "success": False,
            "puzzle_disabled": True,
            "message": "目前題目已停用，暫時無法產生替代題目。請稍後重新整理。"
        }), 503
    if refreshed is not None:
        return jsonify({
            "success": True,
            "puzzle_replaced": True,
            "game": _public_game(refreshed)
        })
    return None


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/health", methods=["GET"])
def health():
    try:
        with _portal_transaction() as connection:
            _portal_execute(connection, "SELECT 1").fetchone()
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("健康檢查時資料庫不可用")
        return jsonify({
            "status": "unhealthy",
            "database": "unavailable"
        }), 503
    return jsonify({
        "status": "ok",
        "database": "postgresql" if _uses_postgres() else "sqlite-development",
        "rag": "ready"
    })


@app.route("/admin/feedback", methods=["GET"])
def admin_feedback():
    admin_token = os.environ.get("FEEDBACK_ADMIN_TOKEN", "")
    if not admin_token:
        app.logger.error("FEEDBACK_ADMIN_TOKEN 未設定，回饋管理介面停用")
        return Response("管理介面尚未設定管理者金鑰。", status=503)

    authorization = request.authorization
    supplied_token = (
        (authorization.password or "") if authorization else ""
    )
    if (
        not authorization
        or authorization.username != "admin"
        or not hmac.compare_digest(supplied_token, admin_token)
    ):
        return Response(
            "需要管理者驗證。",
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="Feedback admin"'}
        )

    category = request.args.get("category", "").strip()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    if category and category not in FEEDBACK_CATEGORIES:
        return Response("回饋類型無效。", status=400)

    try:
        parsed_start = _parse_iso_date(start_date) if start_date else None
        parsed_end = _parse_iso_date(end_date) if end_date else None
    except ValueError:
        return Response("日期格式須為 YYYY-MM-DD。", status=400)
    if parsed_start and parsed_end and parsed_start > parsed_end:
        return Response("開始日期不可晚於結束日期。", status=400)

    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        return Response("頁碼無效。", status=400)

    is_postgres = _uses_postgres()
    clauses = []
    parameters = []
    if category:
        clauses.append("category = %s")
        parameters.append(category)
    if parsed_start:
        start_bound = datetime.combine(
            parsed_start,
            datetime.min.time(),
            tzinfo=TAIPEI_TIMEZONE
        )
        clauses.append("created_at >= %s")
        parameters.append(
            start_bound if is_postgres else start_bound.isoformat()
        )
    if parsed_end:
        end_bound = datetime.combine(
            parsed_end + timedelta(days=1),
            datetime.min.time(),
            tzinfo=TAIPEI_TIMEZONE
        )
        clauses.append("created_at < %s")
        parameters.append(
            end_bound if is_postgres else end_bound.isoformat()
        )
    where_clause = " AND ".join(clauses) if clauses else "1 = 1"
    page_size = 50

    try:
        with _portal_transaction() as connection:
            total = _portal_execute(
                connection,
                f"SELECT COUNT(*) AS total FROM feedback_entries WHERE {where_clause}",
                parameters
            ).fetchone()["total"]
            page_count = max(1, (total + page_size - 1) // page_size)
            page = min(page, page_count)
            entries = _portal_execute(
                connection,
                f"""
                SELECT feedback_id, category, title, details, created_at
                FROM feedback_entries
                WHERE {where_clause}
                ORDER BY created_at DESC, feedback_id DESC
                LIMIT %s OFFSET %s
                """,
                (*parameters, page_size, (page - 1) * page_size)
            ).fetchall()
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("讀取回饋管理資料失敗")
        return Response("回饋資料庫暫時無法使用。", status=503)

    formatted_entries = []
    for entry in entries:
        formatted = dict(entry)
        formatted["created_at"] = _format_feedback_timestamp(
            formatted["created_at"]
        )
        formatted_entries.append(formatted)

    response = make_response(render_template(
        "admin_feedback.html",
        entries=formatted_entries,
        categories=sorted(FEEDBACK_CATEGORIES),
        category_filter=category,
        start_date=start_date,
        end_date=end_date,
        page=page,
        page_count=page_count,
        total=total
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _parse_iso_date(value):
    parsed = datetime.strptime(value, "%Y-%m-%d").date()
    if parsed.isoformat() != value:
        raise ValueError("Invalid ISO date.")
    return parsed


@app.route("/game_state", methods=["GET"])
def game_state():
    session_id = session.get("game_session_id")
    state = None
    if isinstance(session_id, str):
        with _transaction() as connection:
            state = _load_state(connection, session_id)
            if state is not None and _competition_expired(state):
                _finish_competition(state)
                _save_state(connection, session_id, state)
    return jsonify({
        "success": True,
        "game": _public_game(state) if state else None
    })


@app.route("/start_game", methods=["POST"])
def start_game():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "遊戲設定格式錯誤。"}), 400

    puzzle_type = data.get("puzzle_type", "混合推理")
    difficulty = data.get("difficulty", "中等")
    generation_mode = data.get("generation_mode", GENERATION_MODE)
    mode = data.get("mode", "general")
    total_levels = data.get("total_levels", 5)
    extra_requirements = data.get("extra_requirements", "")

    if not isinstance(mode, str) or mode not in GAME_MODES:
        return jsonify({"success": False, "message": "請選擇有效的遊戲模式。"}), 400
    if not isinstance(puzzle_type, str) or puzzle_type not in PUZZLE_TYPES:
        return jsonify({"success": False, "message": "請選擇有效的題目類型。"}), 400
    if not isinstance(difficulty, str) or difficulty not in DIFFICULTIES:
        return jsonify({"success": False, "message": "請選擇有效的題目難度。"}), 400
    if generation_mode != GENERATION_MODE:
        return jsonify({"success": False, "message": "目前僅支援混合出題模式。"}), 400
    if mode == "general" and (
        type(total_levels) is not int
        or not MIN_ROUNDS <= total_levels <= MAX_ROUNDS
    ):
        return jsonify({
            "success": False,
            "message": f"一般遊玩題數請設定為 {MIN_ROUNDS} 至 {MAX_ROUNDS} 題。"
        }), 400
    if not isinstance(extra_requirements, str):
        return jsonify({"success": False, "message": "額外出題需求格式錯誤。"}), 400

    if mode == "infinite":
        puzzle_type = "混合推理"
    elif mode == "competition":
        puzzle_type = "混合推理"
        difficulty = "中等"

    settings = {
        "puzzle_type": puzzle_type,
        "difficulty": difficulty,
        "generation_mode": generation_mode,
        "extra_requirements": extra_requirements,
        "mode": mode
    }

    started_at = time.time()
    started_at_text = _utc_iso(started_at)
    try:
        puzzle = _generate_for_settings(settings)
    except Exception as error:
        return _generation_error("開始遊戲", error)

    state = {
        "mode": mode,
        "settings": settings,
        "current_level": 1,
        "total_levels": total_levels if mode == "general" else None,
        "puzzle": puzzle,
        "played_questions": [puzzle["question"]],
        "hints_used": 0,
        "total_hint_uses": 0,
        "completed_levels": [],
        "current_attempts": 0,
        "difficulty_counts": {difficulty: 1},
        "started_at": started_at,
        "started_at_text": started_at_text,
        "deadline": (
            started_at + COMPETITION_SECONDS
            if mode == "competition" else None
        ),
        "game_id": uuid.uuid4().hex,
        "reported_levels": [],
        "solved": False,
        "warning_acknowledged": not bool(puzzle.get("content_warning")),
        "finished": False,
        "version": 0
    }
    session_id = session.get("game_session_id")
    if not isinstance(session_id, str):
        session_id = uuid.uuid4().hex

    with _transaction() as connection:
        _lock_session_then_puzzle_registry(connection, session_id)
        if _puzzle_is_disabled(connection, puzzle):
            return _generation_error(
                "開始遊戲",
                ValueError("題目在派發前已停用，請重新開始。")
            )
        _save_state(connection, session_id, state)
    session["game_session_id"] = session_id

    return jsonify({"success": True, "game": _public_game(state)})


@app.route("/continue_puzzle", methods=["POST"])
def continue_puzzle():
    with _transaction() as connection:
        session_id, state = _get_session_game(connection)
        if state is None:
            return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
        if _competition_expired(state):
            _finish_competition(state)
            _save_state(connection, session_id, state)
            return jsonify({"success": True, "game": _public_game(state)})
        _lock_puzzle_registry(connection)
        if _active_puzzle_is_disabled(connection, state):
            return _disabled_puzzle_conflict()
        if state["solved"] or state["finished"]:
            return jsonify({"success": True, "game": _public_game(state)})
        if state["warning_acknowledged"]:
            return jsonify({"success": True, "game": _public_game(state)})
        if not state["puzzle"].get("content_warning"):
            return jsonify({"success": True, "game": _public_game(state)})

        state["warning_acknowledged"] = True
        state["version"] += 1
        _save_state(connection, session_id, state)

    return jsonify({"success": True, "game": _public_game(state)})


@app.route("/skip_puzzle", methods=["POST"])
def skip_puzzle():
    state = _read_state()
    session_id = session.get("game_session_id")
    if state is None or not isinstance(session_id, str):
        return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
    if _competition_expired(state):
        with _transaction() as connection:
            current = _load_state(connection, session_id)
            if current and _competition_expired(current):
                _finish_competition(current)
                _save_state(connection, session_id, current)
        return _expired_game_response(current)
    if (
        not state["puzzle"].get("content_warning")
        or state["warning_acknowledged"]
        or state["solved"]
        or state["finished"]
    ):
        return jsonify({"success": False, "message": "目前沒有可跳過的警告題目。"}), 409

    expected_version = state["version"]
    try:
        replacement = _generate_for_settings(
            state["settings"],
            state["played_questions"]
        )
    except Exception as error:
        if state["mode"] == "competition" and _competition_expired(state):
            with _transaction() as connection:
                current = _load_state(connection, session_id)
                if current and _competition_expired(current):
                    _finish_competition(current)
                    _save_state(connection, session_id, current)
            return _expired_game_response(current)
        return _generation_error("跳過警告題目", error)

    with _transaction() as connection:
        current = _load_state(connection, session_id)
        if current and _competition_expired(current):
            _finish_competition(current)
            _save_state(connection, session_id, current)
            return _expired_game_response(current)
        if (
            current is None
            or current["version"] != expected_version
            or current["warning_acknowledged"]
            or current["solved"]
            or current["finished"]
        ):
            return jsonify({
                "success": False,
                "message": "遊戲狀態已更新，請重新確認目前關卡。",
                "game": _public_game(current) if current else None
            }), 409

        _lock_puzzle_registry(connection)
        if _active_puzzle_is_disabled(connection, current):
            return _disabled_puzzle_conflict()
        if _puzzle_is_disabled(connection, replacement):
            return _generation_error(
                "跳過警告題目",
                ValueError("替代題目在派發前已停用，請重新嘗試。")
            )
        current["puzzle"] = replacement
        current["played_questions"].append(replacement["question"])
        if current["mode"] == "infinite":
            difficulty = current["settings"]["difficulty"]
            current["difficulty_counts"][difficulty] = (
                current["difficulty_counts"].get(difficulty, 0) + 1
            )
        current["hints_used"] = 0
        current["current_attempts"] = 0
        current["solved"] = False
        current["warning_acknowledged"] = not bool(replacement.get("content_warning"))
        current["version"] += 1
        _save_state(connection, session_id, current)

    return jsonify({"success": True, "game": _public_game(current)})


@app.route("/check_answer", methods=["POST"])
def answer():
    data = request.get_json(silent=True)
    user_answer = data.get("answer", "") if isinstance(data, dict) else ""

    with _transaction() as connection:
        session_id, state = _get_session_game(connection)
        if state is None:
            return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
        if _competition_expired(state):
            _finish_competition(state)
            _save_state(connection, session_id, state)
            return jsonify({
                "success": True,
                "correct": False,
                "message": "競賽時間已結束，已停止接受作答。",
                "game": _public_game(state)
            })
        _lock_puzzle_registry(connection)
        if _active_puzzle_is_disabled(connection, state):
            return _disabled_puzzle_conflict()
        if state["finished"]:
            return jsonify({
                "success": True,
                "correct": False,
                "message": "遊戲已結束，無法繼續作答。",
                "game": _public_game(state)
            })
        if state["warning_acknowledged"] is False:
            return jsonify({"success": False, "message": "請先閱讀題目內容警告。"}), 409
        if state["solved"]:
            return jsonify({"success": True, "correct": True, "game": _public_game(state)})

        if isinstance(user_answer, str) and user_answer.strip():
            state["current_attempts"] += 1
        correct = check_answer(
            user_answer,
            state["puzzle"],
            state["settings"]["puzzle_type"]
        )
        if correct:
            state["solved"] = True
            score = _score_fraction(state, state["hints_used"])
            state["completed_levels"].append({
                "level": state["current_level"],
                "score_num": score.numerator,
                "score_den": score.denominator,
                "hints_used": state["hints_used"],
                "status": "solved",
                "attempts": state["current_attempts"],
                "difficulty": state["settings"]["difficulty"],
                "title": state["puzzle"]["title"],
                "question": state["puzzle"]["question"]
            })
            if state["mode"] == "general":
                state["finished"] = state["current_level"] == state["total_levels"]
            elif state["mode"] == "infinite":
                state["finished"] = (
                    _sum_scores(state["completed_levels"]) >=
                    INFINITE_TARGET_SCORE
                )
            if state["finished"]:
                state["end_time"] = time.time()
        state["version"] += 1
        _save_state(connection, session_id, state)

        game = _public_game(state)

    return jsonify({
        "success": True,
        "correct": correct,
        "message": None if correct else "答案還不正確，再想想看！",
        "game": game
    })


@app.route("/hint", methods=["POST"])
def hint():
    data = request.get_json(silent=True)
    hint_number = data.get("hint_number") if isinstance(data, dict) else None
    if type(hint_number) is not int or hint_number not in (1, 2, 3):
        return jsonify({"success": False, "message": "提示編號必須是 1、2 或 3。"}), 400

    with _transaction() as connection:
        session_id, state = _get_session_game(connection)
        if state is None:
            return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
        if _competition_expired(state):
            _finish_competition(state)
            _save_state(connection, session_id, state)
            return jsonify({
                "success": False,
                "message": "競賽時間已結束，已停止接受提示與作答。",
                "game": _public_game(state)
            }), 409
        _lock_puzzle_registry(connection)
        if _active_puzzle_is_disabled(connection, state):
            return _disabled_puzzle_conflict()
        if state["mode"] == "competition":
            return jsonify({
                "success": False,
                "message": "競賽模式不開放使用提示。"
            }), 409
        if state["finished"] or state["solved"]:
            return jsonify({"success": False, "message": "答對後不能再使用提示。"}), 409
        if not state["warning_acknowledged"]:
            return jsonify({"success": False, "message": "請先閱讀題目內容警告。"}), 409
        if hint_number > state["hints_used"] + 1:
            return jsonify({
                "success": False,
                "message": f"請依序索取提示，下一個提示是第 {state['hints_used'] + 1} 個。"
            }), 409
        score_deducted = False
        if hint_number > state["hints_used"]:
            state["hints_used"] += 1
            state["total_hint_uses"] += 1
            state["version"] += 1
            _save_state(connection, session_id, state)
            score_deducted = True

        hint_text = get_hint(state["puzzle"], hint_number)
        game = _public_game(state)

    return jsonify({
        "success": True,
        "hint_number": hint_number,
        "hint": hint_text,
        "score_deducted": score_deducted,
        "game": game
    })


@app.route("/next_level", methods=["POST"])
def next_level():
    state = _read_state()
    session_id = session.get("game_session_id")
    if state is None or not isinstance(session_id, str):
        return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
    if _competition_expired(state):
        with _transaction() as connection:
            current = _load_state(connection, session_id)
            if current and _competition_expired(current):
                _finish_competition(current)
                _save_state(connection, session_id, current)
        return _expired_game_response(current)
    if not state["solved"] or state["finished"]:
        return jsonify({"success": False, "message": "請先完成目前關卡。"}), 409

    expected_version = state["version"]
    if (
        state["mode"] == "general"
        and state["current_level"] >= state["total_levels"]
    ):
        with _transaction() as connection:
            current = _load_state(connection, session_id)
            if (
                current is None
                or current["version"] != expected_version
                or not current["solved"]
                or current["finished"]
            ):
                return jsonify({
                    "success": False,
                    "message": "遊戲狀態已更新，請重新確認目前關卡。",
                    "game": _public_game(current) if current else None
                }), 409
            current["finished"] = True
            current["end_time"] = time.time()
            current["version"] += 1
            _save_state(connection, session_id, current)
        return jsonify({"success": True, "game": _public_game(current)})

    next_settings = dict(state["settings"])
    if state["mode"] == "infinite":
        was_skipped = bool(
            state["completed_levels"]
            and state["completed_levels"][-1].get("status") == "skipped"
        )
        direction = -1 if was_skipped else (
            1 if state["hints_used"] <= 2 else -1
        )
        next_settings["difficulty"] = _adjust_difficulty(
            state["settings"]["difficulty"],
            direction
        )
    try:
        puzzle = _generate_for_settings(
            next_settings,
            state["played_questions"]
        )
    except Exception as error:
        if state["mode"] == "competition" and _competition_expired(state):
            with _transaction() as connection:
                current = _load_state(connection, session_id)
                if current and _competition_expired(current):
                    _finish_competition(current)
                    _save_state(connection, session_id, current)
            return _expired_game_response(current)
        return _generation_error("生成下一關", error)

    with _transaction() as connection:
        current = _load_state(connection, session_id)
        if current and _competition_expired(current):
            _finish_competition(current)
            _save_state(connection, session_id, current)
            return _expired_game_response(current)
        if (
            current is None
            or current["version"] != expected_version
            or not current["solved"]
            or current["finished"]
        ):
            return jsonify({
                "success": False,
                "message": "遊戲狀態已更新，請重新確認目前關卡。",
                "game": _public_game(current) if current else None
            }), 409

        _lock_puzzle_registry(connection)
        if _puzzle_is_disabled(connection, puzzle):
            return _generation_error(
                "下一題",
                ValueError("題目在派發前已停用，請重新嘗試。")
            )
        current["current_level"] += 1
        current["settings"] = next_settings
        current["puzzle"] = puzzle
        current["played_questions"].append(puzzle["question"])
        current["hints_used"] = 0
        current["current_attempts"] = 0
        current["solved"] = False
        current["warning_acknowledged"] = not bool(puzzle.get("content_warning"))
        difficulty = next_settings["difficulty"]
        current["difficulty_counts"][difficulty] = (
            current["difficulty_counts"].get(difficulty, 0) + 1
        )
        current["version"] += 1
        _save_state(connection, session_id, current)

    return jsonify({"success": True, "game": _public_game(current)})


@app.route("/skip_level", methods=["POST"])
def skip_level():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "跳過關卡資料格式錯誤。"}), 400

    state = _read_state()
    session_id = session.get("game_session_id")
    if state is None or not isinstance(session_id, str):
        return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
    if _competition_expired(state):
        with _transaction() as connection:
            current = _load_state(connection, session_id)
            if current and _competition_expired(current):
                _finish_competition(current)
                _save_state(connection, session_id, current)
        return _expired_game_response(current)
    if (
        data.get("game_id") != state["game_id"]
        or type(data.get("level")) is not int
        or data.get("level") != state["current_level"]
        or type(data.get("version")) is not int
        or data.get("version") != state["version"]
    ):
        return jsonify({
            "success": False,
            "message": "遊戲狀態已更新，請確認目前關卡後再試。",
            "game": _public_game(state)
        }), 409
    if state["solved"] or state["finished"] or not state["warning_acknowledged"]:
        return jsonify({
            "success": False,
            "message": "目前狀態無法跳過此題。",
            "game": _public_game(state)
        }), 409

    expected_version = state["version"]
    with _transaction() as connection:
        current = _load_state(connection, session_id)
        if current and _competition_expired(current):
            _finish_competition(current)
            _save_state(connection, session_id, current)
            return _expired_game_response(current)
        _lock_puzzle_registry(connection)
        if _active_puzzle_is_disabled(connection, current):
            return _disabled_puzzle_conflict()
        if (
            current is None
            or current["game_id"] != state["game_id"]
            or current["version"] != expected_version
            or current["current_level"] != state["current_level"]
            or current["solved"]
            or current["finished"]
            or not current["warning_acknowledged"]
        ):
            return jsonify({
                "success": False,
                "message": "遊戲狀態已更新，請重新確認目前關卡。",
                "game": _public_game(current) if current else None
            }), 409

        current["completed_levels"].append({
            "level": current["current_level"],
            "score_num": 0,
            "score_den": 1,
            "hints_used": current["hints_used"],
            "status": "skipped",
            "attempts": current.get("current_attempts", 0),
            "difficulty": current["settings"]["difficulty"],
            "title": current["puzzle"]["title"],
            "question": current["puzzle"]["question"]
        })
        current["solved"] = True
        current["version"] += 1
        _save_state(connection, session_id, current)

    return jsonify({"success": True, "game": _public_game(current)})


@app.route("/report_problem", methods=["POST"])
def report_problem():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "回報資料格式錯誤。"}), 400

    category = data.get("category")
    details = data.get("details", "")
    if not isinstance(category, str) or category not in REPORT_CATEGORIES:
        return jsonify({"success": False, "message": "請選擇有效的回報類別。"}), 400
    if not isinstance(details, str) or len(details) > 2000:
        return jsonify({"success": False, "message": "補充說明最多可輸入 2000 個字。"}), 400

    session_id = session.get("game_session_id")
    if not isinstance(session_id, str):
        return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400

    with _transaction() as connection:
        state = _lock_session_then_puzzle_registry(connection, session_id)
        if state is None:
            return jsonify({"success": False, "message": "目前沒有進行中的遊戲。"}), 400
        if _active_puzzle_is_disabled(connection, state):
            return _disabled_puzzle_conflict()
        if not state["warning_acknowledged"]:
            return jsonify({"success": False, "message": "請先閱讀題目內容提醒。"}), 409
        if state["current_level"] in state["reported_levels"]:
            return jsonify({
                "success": False,
                "message": "這一關已經回報過問題，感謝你的回報！",
                "game": _public_game(state)
            }), 409

        puzzle = state["puzzle"]
        _game_execute(
            connection,
            """
            INSERT INTO puzzle_reports (
                game_id, level, puzzle_title, puzzle_introduction, puzzle_question,
                puzzle_answer, puzzle_explanation, puzzle_type, category, details,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                state["game_id"],
                state["current_level"],
                _redact_report_text(puzzle["title"]),
                _redact_report_text(puzzle["introduction"]),
                _redact_report_text(puzzle["question"]),
                _redact_report_text(puzzle["answer"]),
                _redact_report_text(puzzle["explanation"]),
                state["settings"]["puzzle_type"],
                category,
                _redact_report_text(details.strip()),
                datetime.now(timezone.utc).isoformat()
            )
        )
        if category in QUESTION_ERROR_REPORT_CATEGORIES:
            _game_execute(
                connection,
                """
                INSERT INTO disabled_puzzles (
                    fingerprint, fingerprint_version, puzzle_type,
                    puzzle_title, puzzle_question, puzzle_answer,
                    source_game_id, source_level, report_category,
                    report_details, disabled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (fingerprint) DO NOTHING
                """,
                (
                    _puzzle_fingerprint(puzzle),
                    PUZZLE_FINGERPRINT_VERSION,
                    state["settings"]["puzzle_type"],
                    _redact_report_text(puzzle["title"]),
                    _redact_report_text(puzzle["question"]),
                    _redact_report_text(puzzle["answer"]),
                    state["game_id"],
                    state["current_level"],
                    category,
                    _redact_report_text(details.strip()),
                    _database_utc_timestamp(connection)
                )
            )
        state["reported_levels"].append(state["current_level"])
        state["version"] += 1
        _save_state(connection, session_id, state)

    if category in QUESTION_ERROR_REPORT_CATEGORIES:
        try:
            refreshed = _replace_disabled_active_puzzle(session_id)
        except Exception:
            app.logger.exception("The report was saved but its puzzle could not be replaced")
            return jsonify({
                "success": True,
                "puzzle_disabled": True,
                "message": "回報已儲存；本題已停用，替代題目暫時無法生成，請稍後重新整理。"
            })
        if refreshed is not None:
            return jsonify({
                "success": True,
                "puzzle_replaced": True,
                "message": "回報已儲存，停用題目已在同一關替換。",
                "game": _public_game(refreshed)
            })

    return jsonify({
        "success": True,
        "message": "感謝你的回報！",
        "game": _public_game(state)
    })


def _format_feedback_timestamp(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(TAIPEI_TIMEZONE).isoformat(timespec="seconds")
    return str(value)


@app.route("/api/feedback", methods=["POST"])
def submit_feedback():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "回饋資料格式錯誤。"}), 400

    category = data.get("category")
    title = data.get("title")
    details = data.get("details")
    submission_id = data.get("submission_id")
    if not isinstance(category, str) or category.strip() not in FEEDBACK_CATEGORIES:
        return jsonify({"success": False, "message": "請選擇有效的回饋類型。"}), 400
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
        return jsonify({"success": False, "message": "回饋標題必填，且不可超過 120 個字。"}), 400
    if not isinstance(details, str) or not details.strip() or len(details.strip()) > 5000:
        return jsonify({"success": False, "message": "詳細內容必填，且不可超過 5000 個字。"}), 400
    if not isinstance(submission_id, str) or not FEEDBACK_ID_PATTERN.fullmatch(submission_id):
        return jsonify({"success": False, "message": "回饋識別資料無效，請重新開啟表單。"}), 400

    category = category.strip()
    title = title.strip()
    details = details.strip()
    created_at = datetime.now(TAIPEI_TIMEZONE).replace(microsecond=0)

    try:
        with _portal_transaction() as connection:
            stored_created_at = (
                created_at.isoformat()
                if isinstance(connection, sqlite3.Connection)
                else created_at
            )
            insert = _portal_execute(
                connection,
                """
                INSERT INTO feedback_entries (
                    submission_id, category, title, details, created_at
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (submission_id) DO NOTHING
                """,
                (submission_id, category, title, details, stored_created_at)
            )
            if insert.rowcount == 0:
                existing = _portal_execute(
                    connection,
                    """
                    SELECT category, title, details, created_at
                    FROM feedback_entries
                    WHERE submission_id = %s
                    """,
                    (submission_id,)
                ).fetchone()
                if existing and (
                    existing["category"] == category
                    and existing["title"] == title
                    and existing["details"] == details
                ):
                    return jsonify({
                        "success": True,
                        "duplicate": True,
                        "message": "感謝你的回饋！我們已收到你的意見，這些建議將幫助我們持續改善遊戲。",
                        "created_at": _format_feedback_timestamp(
                            existing["created_at"]
                        )
                    })
                return jsonify({
                    "success": False,
                    "message": "回饋識別資料已使用，請重新開啟表單再送出。"
                }), 409
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("儲存意見回饋時發生資料庫錯誤")
        return jsonify({
            "success": False,
            "message": "目前無法儲存回饋，請稍後再試。"
        }), 503

    return jsonify({
        "success": True,
        "duplicate": False,
        "message": "感謝你的回饋！我們已收到你的意見，這些建議將幫助我們持續改善遊戲。",
        "created_at": created_at.isoformat(timespec="seconds")
    })


@app.route("/restart", methods=["POST"])
def restart():
    session_id = session.pop("game_session_id", None)
    if isinstance(session_id, str):
        with _transaction() as connection:
            _game_execute(
                connection,
                "DELETE FROM game_sessions WHERE session_id = ?",
                (session_id,)
            )
    return jsonify({"success": True})


def _clean_nickname(raw_nickname):
    if not isinstance(raw_nickname, str):
        return None
    nickname = unicodedata.normalize("NFKC", html.unescape(raw_nickname)).strip()
    if (
        not nickname
        or "<" in nickname
        or ">" in nickname
        or re.search(r"(?i)(?:javascript:|data:text/html)", nickname)
        or any(unicodedata.category(character).startswith("C") for character in nickname)
    ):
        return None
    nickname = re.sub(r"\s+", " ", nickname)
    if len(nickname) > 20:
        return None
    return nickname


def _leaderboard_sort_key(row):
    return (
        -Fraction(row["score_exact"]),
        row["duration_ms"],
        row["completed_at_epoch"]
    )


def _leaderboard_record(row, rank=None):
    score = Fraction(row["score_exact"])
    maximum_score = (
        _display_score(Fraction(row["maximum_score"]))
        if row["maximum_score"]
        else None
    )
    return {
        "rank": rank,
        "record_id": row["record_id"],
        "mode": row["mode"],
        "nickname": row["nickname"],
        "score": _display_score(score),
        "score_exact": _score_exact(score),
        "maximum_score": maximum_score,
        "duration_ms": row["duration_ms"],
        "completed_at": row["completed_at"],
        "played_date": row["played_date"]
    }


def _sorted_leaderboard_rows(rows):
    return sorted(rows, key=_leaderboard_sort_key)


@app.route("/api/leaderboard", methods=["GET"])
def get_leaderboard():
    mode = request.args.get("mode", "general")
    played_date = request.args.get("date", _taipei_date(time.time()))
    if mode not in GAME_MODES:
        return jsonify({"success": False, "message": "排行榜模式無效。"}), 400
    try:
        parsed_date = datetime.strptime(played_date, "%Y-%m-%d").date()
        if parsed_date.isoformat() != played_date:
            raise ValueError
    except ValueError:
        return jsonify({"success": False, "message": "日期格式須為 YYYY-MM-DD。"}), 400

    try:
        with _portal_transaction() as connection:
            rows = _portal_execute(
                connection,
                """
                SELECT record_id, mode, nickname, score_exact, maximum_score,
                       duration_ms, completed_at, completed_at_epoch, played_date
                FROM leaderboard_scores
                WHERE mode = %s AND played_date = %s
                """,
                (mode, played_date)
            ).fetchall()
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("讀取排行榜失敗")
        return jsonify({
            "success": False,
            "message": "排行榜資料庫暫時無法使用，請稍後再試。"
        }), 503
    entries = [
        _leaderboard_record(row, index)
        for index, row in enumerate(_sorted_leaderboard_rows(rows)[:100], start=1)
    ]
    return jsonify({
        "success": True,
        "mode": mode,
        "date": played_date,
        "entries": entries
    })


@app.route("/api/leaderboard", methods=["POST"])
def submit_leaderboard_score():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "排行榜資料格式錯誤。"}), 400
    nickname = _clean_nickname(data.get("nickname"))
    if nickname is None:
        return jsonify({
            "success": False,
            "message": "暱稱請輸入 1 至 20 個一般文字，不可包含 HTML 或指令內容。"
        }), 400
    game_id = data.get("game_id")
    if not isinstance(game_id, str):
        return jsonify({"success": False, "message": "遊戲紀錄識別資料無效。"}), 400

    state = _read_state()
    if state is None or state["game_id"] != game_id or not state["finished"]:
        return jsonify({
            "success": False,
            "message": "只能提交目前工作階段中已完成的遊戲成績。"
        }), 409

    summary = _summary(state)
    completed_epoch = datetime.fromisoformat(
        summary["completed_at"]
    ).timestamp()
    owner_id = session.get("leaderboard_owner_id")
    if not isinstance(owner_id, str):
        owner_id = uuid.uuid4().hex
        session["leaderboard_owner_id"] = owner_id
    record_id = uuid.uuid4().hex
    maximum_score = summary["maximum_score"]
    try:
        with _portal_transaction() as connection:
            _portal_execute(
                connection,
                """
                INSERT INTO leaderboard_scores (
                    record_id, game_id, owner_id, mode, nickname, score_exact,
                    maximum_score, duration_ms, completed_at,
                    completed_at_epoch, played_date
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    record_id,
                    game_id,
                    owner_id,
                    state["mode"],
                    nickname,
                    summary["score_exact"],
                    str(maximum_score) if maximum_score is not None else None,
                    summary["duration_ms"],
                    summary["completed_at"],
                    completed_epoch,
                    _taipei_date(completed_epoch)
                )
            )
    except (sqlite3.IntegrityError, psycopg.IntegrityError):
        return jsonify({
            "success": False,
            "message": "這場遊戲成績已提交過，無法重複提交。"
        }), 409
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("儲存排行榜成績失敗")
        return jsonify({
            "success": False,
            "message": "排行榜暫時無法儲存成績，請保留本機紀錄後稍後重試。"
        }), 503

    return jsonify({
        "success": True,
        "message": "成績已提交至共用排行榜。",
        "entry": {
            "record_id": record_id,
            "game_id": game_id,
            "mode": state["mode"],
            "nickname": nickname,
            "score": summary["total_score"],
            "played_date": _taipei_date(completed_epoch)
        }
    })


@app.route("/api/leaderboard/mine", methods=["GET"])
def get_my_leaderboard_scores():
    owner_id = session.get("leaderboard_owner_id")
    if not isinstance(owner_id, str):
        return jsonify({"success": True, "entries": []})
    try:
        with _portal_transaction() as connection:
            rows = _portal_execute(
                connection,
                """
                SELECT record_id, mode, nickname, score_exact, maximum_score,
                       duration_ms, completed_at, completed_at_epoch, played_date
                FROM leaderboard_scores
                WHERE owner_id = %s
                """,
                (owner_id,)
            ).fetchall()
    except (sqlite3.Error, psycopg.Error, OSError, DatabaseConfigurationError):
        app.logger.exception("讀取個人排行榜提交紀錄失敗")
        return jsonify({
            "success": False,
            "message": "排行榜資料庫暫時無法使用，請稍後再試。"
        }), 503
    rows = sorted(rows, key=lambda row: row["completed_at_epoch"], reverse=True)
    return jsonify({
        "success": True,
        "entries": [_leaderboard_record(row) for row in rows[:100]]
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(
        host="0.0.0.0",
        port=port,
        debug=not IS_PRODUCTION
    )
