import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

from game_data_schema import GAME_DATA_POSTGRES_DDL


TABLE_COLUMNS = {
    "game_sessions": ("session_id", "state_json"),
    "puzzle_reports": (
        "report_id",
        "game_id",
        "level",
        "puzzle_title",
        "puzzle_introduction",
        "puzzle_question",
        "puzzle_answer",
        "puzzle_explanation",
        "puzzle_type",
        "category",
        "details",
        "created_at",
    ),
}

SQLITE_COLUMN_TYPES = {
    "game_sessions": {
        "session_id": "TEXT",
        "state_json": "TEXT",
    },
    "puzzle_reports": {
        "report_id": "INTEGER",
        "game_id": "TEXT",
        "level": "INTEGER",
        "puzzle_title": "TEXT",
        "puzzle_introduction": "TEXT",
        "puzzle_question": "TEXT",
        "puzzle_answer": "TEXT",
        "puzzle_explanation": "TEXT",
        "puzzle_type": "TEXT",
        "category": "TEXT",
        "details": "TEXT",
        "created_at": "TEXT",
    },
}

SQLITE_PRIMARY_KEYS = {
    "game_sessions": ("session_id",),
    "puzzle_reports": ("report_id",),
}

SQLITE_UNIQUE_KEYS = {
    "game_sessions": {("session_id",)},
    "puzzle_reports": {("game_id", "level")},
}

POSTGRES_COLUMN_TYPES = {
    "game_sessions": {
        "session_id": ("text", "NO", "NO"),
        "state_json": ("text", "NO", "NO"),
    },
    "puzzle_reports": {
        "report_id": ("bigint", "NO", "YES"),
        "game_id": ("text", "NO", "NO"),
        "level": ("integer", "NO", "NO"),
        "puzzle_title": ("text", "NO", "NO"),
        "puzzle_introduction": ("text", "NO", "NO"),
        "puzzle_question": ("text", "NO", "NO"),
        "puzzle_answer": ("text", "NO", "NO"),
        "puzzle_explanation": ("text", "NO", "NO"),
        "puzzle_type": ("text", "NO", "NO"),
        "category": ("text", "NO", "NO"),
        "details": ("text", "NO", "NO"),
        "created_at": ("text", "NO", "NO"),
    },
}

POSTGRES_CONSTRAINTS = {
    "game_sessions": {
        ("PRIMARY KEY", ("session_id",)),
    },
    "puzzle_reports": {
        ("PRIMARY KEY", ("report_id",)),
        ("UNIQUE", ("game_id", "level")),
    },
}

POSTGRES_DDL = GAME_DATA_POSTGRES_DDL

PROTECTED_TABLES = ("leaderboard_scores", "feedback_entries")
BATCH_SIZE = 200


class MigrationError(RuntimeError):
    pass


class MigrationConflictError(MigrationError):
    pass


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def open_sqlite_readonly(sqlite_path):
    path = Path(sqlite_path).resolve()
    if not path.is_file():
        raise MigrationError("SQLite source file does not exist.")

    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _sqlite_table_info(connection, table):
    quoted_table = _quote_identifier(table)
    return connection.execute(
        f"PRAGMA table_info({quoted_table})"
    ).fetchall()


def _sqlite_unique_keys(connection, table):
    quoted_table = _quote_identifier(table)
    keys = set()
    for index in connection.execute(
        f"PRAGMA index_list({quoted_table})"
    ).fetchall():
        if not index[2]:
            continue
        quoted_index = _quote_identifier(index[1])
        columns = tuple(
            row[2]
            for row in connection.execute(
                f"PRAGMA index_info({quoted_index})"
            ).fetchall()
        )
        keys.add(columns)
    return keys


def _validate_sqlite_schema(connection, table):
    rows = _sqlite_table_info(connection, table)
    if not rows:
        raise MigrationError(f"SQLite table is missing: {table}")

    actual_columns = tuple(row[1] for row in rows)
    expected_columns = TABLE_COLUMNS[table]
    if actual_columns != expected_columns:
        raise MigrationError(f"SQLite columns do not match expected schema: {table}")

    for row in rows:
        column_name = row[1]
        column_type = (row[2] or "").upper()
        if column_type != SQLITE_COLUMN_TYPES[table][column_name]:
            raise MigrationError(
                f"SQLite column type does not match expected schema: {table}.{column_name}"
            )

    primary_key = tuple(
        row[1]
        for row in sorted(rows, key=lambda item: item[5])
        if row[5]
    )
    if primary_key != SQLITE_PRIMARY_KEYS[table]:
        raise MigrationError(f"SQLite primary key does not match expected schema: {table}")

    required_not_null = set(expected_columns) - set(primary_key)
    actual_not_null = {row[1] for row in rows if row[3]}
    if not required_not_null.issubset(actual_not_null):
        raise MigrationError(f"SQLite NOT NULL constraints are missing: {table}")

    if not SQLITE_UNIQUE_KEYS[table].issubset(
        _sqlite_unique_keys(connection, table)
    ):
        raise MigrationError(f"SQLite unique constraints are missing: {table}")

    if table == "puzzle_reports":
        definition = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if not definition or "AUTOINCREMENT" not in (definition[0] or "").upper():
            raise MigrationError("SQLite puzzle_reports must retain AUTOINCREMENT.")


def _source_table_exists(connection, table):
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone() is not None


def _source_count(connection, table):
    if not _source_table_exists(connection, table):
        return None
    _validate_sqlite_schema(connection, table)
    return connection.execute(
        f"SELECT COUNT(*) FROM {_quote_identifier(table)}"
    ).fetchone()[0]


def _source_rows(connection, table):
    _validate_sqlite_schema(connection, table)
    columns = ", ".join(_quote_identifier(name) for name in TABLE_COLUMNS[table])
    order_by = ", ".join(
        _quote_identifier(name)
        for name in SQLITE_PRIMARY_KEYS[table]
    )
    cursor = connection.execute(
        f"SELECT {columns} FROM {_quote_identifier(table)} ORDER BY {order_by}"
    )
    while True:
        batch = cursor.fetchmany(BATCH_SIZE)
        if not batch:
            break
        for row in batch:
            yield tuple(row)


def inspect_sqlite(sqlite_path):
    report = {}
    with closing(open_sqlite_readonly(sqlite_path)) as connection:
        for table in TABLE_COLUMNS:
            count = _source_count(connection, table)
            report[table] = count
            if count is None:
                print(f"SQLite {table}: missing")
                continue
            columns = _sqlite_table_info(connection, table)
            indexes = _sqlite_unique_keys(connection, table)
            print(f"SQLite {table}: rows={count}")
            for column in columns:
                print(
                    "  column="
                    f"{column[1]} type={column[2]} not_null={bool(column[3])} "
                    f"primary_key_order={column[5]}"
                )
            for key in sorted(indexes):
                print("  unique_key=" + ",".join(key))
    return report


def _postgres_schema(connection):
    return connection.execute("SELECT current_schema()").fetchone()[0]


def _postgres_table_exists(connection, schema, table):
    return connection.execute(
        """
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = %s AND table_name = %s
        """,
        (schema, table),
    ).fetchone() is not None


def _postgres_columns(connection, schema, table):
    return connection.execute(
        """
        SELECT column_name, data_type, is_nullable, is_identity
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema, table),
    ).fetchall()


def _postgres_constraints(connection, schema, table):
    rows = connection.execute(
        """
        SELECT tc.constraint_type, tc.constraint_name,
               kcu.column_name, kcu.ordinal_position
        FROM information_schema.table_constraints AS tc
        JOIN information_schema.key_column_usage AS kcu
          ON kcu.constraint_catalog = tc.constraint_catalog
         AND kcu.constraint_schema = tc.constraint_schema
         AND kcu.constraint_name = tc.constraint_name
         AND kcu.table_schema = tc.table_schema
         AND kcu.table_name = tc.table_name
        WHERE tc.table_schema = %s
          AND tc.table_name = %s
          AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
        ORDER BY tc.constraint_name, kcu.ordinal_position
        """,
        (schema, table),
    ).fetchall()
    grouped = {}
    for constraint_type, constraint_name, column_name, _ in rows:
        grouped.setdefault((constraint_type, constraint_name), []).append(column_name)
    return {
        (constraint_type, tuple(columns))
        for (constraint_type, _), columns in grouped.items()
    }


def _validate_postgres_schema(connection, schema, table):
    if not _postgres_table_exists(connection, schema, table):
        raise MigrationError(f"PostgreSQL table is missing: {table}")

    rows = _postgres_columns(connection, schema, table)
    actual = {
        row[0]: (row[1], row[2], row[3])
        for row in rows
    }
    if tuple(row[0] for row in rows) != TABLE_COLUMNS[table]:
        raise MigrationError(
            f"PostgreSQL columns do not match expected schema: {table}"
        )
    if actual != POSTGRES_COLUMN_TYPES[table]:
        raise MigrationError(
            f"PostgreSQL column types or nullability do not match: {table}"
        )
    if _postgres_constraints(connection, schema, table) != POSTGRES_CONSTRAINTS[table]:
        raise MigrationError(
            f"PostgreSQL primary or unique constraints do not match: {table}"
        )


def inspect_postgres(connection):
    schema = _postgres_schema(connection)
    print("PostgreSQL schema=" + str(schema))
    report = {}
    for table in (*TABLE_COLUMNS.keys(), *PROTECTED_TABLES):
        if not _postgres_table_exists(connection, schema, table):
            report[table] = None
            print(f"PostgreSQL {table}: missing")
            continue

        count = connection.execute(
            sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(schema, table))
        ).fetchone()[0]
        report[table] = count
        print(f"PostgreSQL {table}: rows={count}")
        for column in _postgres_columns(connection, schema, table):
            print(
                "  column="
                f"{column[0]} type={column[1]} nullable={column[2]} "
                f"identity={column[3]}"
            )
        for constraint_type, columns in sorted(
            _postgres_constraints(connection, schema, table)
        ):
            print(
                "  constraint="
                + constraint_type
                + " columns="
                + ",".join(columns)
            )
        indexes = connection.execute(
            """
            SELECT indexname
            FROM pg_catalog.pg_indexes
            WHERE schemaname = %s AND tablename = %s
            ORDER BY indexname
            """,
            (schema, table),
        ).fetchall()
        for (index_name,) in indexes:
            print("  index=" + index_name)
    return report


def _connect_postgres(database_url):
    normalized_url = database_url.strip()
    if normalized_url.startswith("postgres://"):
        normalized_url = "postgresql://" + normalized_url[len("postgres://"):]
    try:
        return psycopg.connect(normalized_url, connect_timeout=5)
    except psycopg.Error:
        raise MigrationError(
            "PostgreSQL connection failed; connection details are suppressed."
        ) from None


def inspect_postgres_readonly(database_url):
    connection = _connect_postgres(database_url)
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        return inspect_postgres(connection)
    finally:
        connection.close()


def _ensure_postgres_schema(connection, schema, table):
    if not _postgres_table_exists(connection, schema, table):
        connection.execute(POSTGRES_DDL[table])
    _validate_postgres_schema(connection, schema, table)


def _insert_statement(table):
    columns = TABLE_COLUMNS[table]
    return sql.SQL(
        "INSERT INTO {} ({}) VALUES ({}) "
        "ON CONFLICT DO NOTHING RETURNING {}"
    ).format(
        sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(name) for name in columns),
        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        sql.SQL(", ").join(sql.Identifier(name) for name in SQLITE_PRIMARY_KEYS[table]),
    )


def _existing_conflict_row(connection, table, values):
    columns = TABLE_COLUMNS[table]
    select_columns = sql.SQL(", ").join(sql.Identifier(name) for name in columns)
    if table == "game_sessions":
        query = sql.SQL(
            "SELECT {} FROM {} WHERE session_id = %s"
        ).format(select_columns, sql.Identifier(table))
        parameters = (values[0],)
    else:
        query = sql.SQL(
            "SELECT {} FROM {} "
            "WHERE report_id = %s OR (game_id = %s AND level = %s)"
        ).format(select_columns, sql.Identifier(table))
        parameters = (values[0], values[1], values[2])
    return connection.execute(query, parameters).fetchall()


def _copy_row(connection, table, values):
    inserted = connection.execute(
        _insert_statement(table),
        values,
    ).fetchone()
    if inserted is not None:
        return "inserted"

    matches = _existing_conflict_row(connection, table, values)
    if len(matches) == 1 and tuple(matches[0]) == values:
        return "already_identical"
    raise MigrationConflictError(
        f"Conflicting destination row detected in {table}; migration rolled back."
    )


def _target_count(connection, schema, table):
    return connection.execute(
        sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(schema, table))
    ).fetchone()[0]


def _advance_report_identity(connection, schema):
    table_name = sql.Identifier(schema, "puzzle_reports").as_string(connection)
    sequence_name = connection.execute(
        "SELECT pg_get_serial_sequence(%s, %s)",
        (table_name, "report_id"),
    ).fetchone()[0]
    if not sequence_name:
        raise MigrationError(
            "puzzle_reports.report_id identity sequence could not be located."
        )

    sequence_parts = sequence_name.split(".")
    if len(sequence_parts) != 2:
        raise MigrationError(
            "Unexpected identity sequence name; migration rolled back."
        )
    sequence_schema, sequence_relation = sequence_parts
    sequence_schema = sequence_schema.strip('"').replace('""', '"')
    sequence_relation = sequence_relation.strip('"').replace('""', '"')

    sequence_row = connection.execute(
        """
        SELECT last_value
        FROM pg_catalog.pg_sequences
        WHERE schemaname = %s AND sequencename = %s
        """,
        (sequence_schema, sequence_relation),
    ).fetchone()
    if sequence_row is None:
        raise MigrationError(
            "puzzle_reports identity sequence state is unavailable."
        )

    maximum_id = _target_count_column(connection, schema)
    last_value = sequence_row[0]
    next_value = max(maximum_id + 1, (last_value + 1) if last_value else 1)
    connection.execute(
        sql.SQL(
            "ALTER TABLE {} ALTER COLUMN {} RESTART WITH {}"
        ).format(
            sql.Identifier(schema, "puzzle_reports"),
            sql.Identifier("report_id"),
            sql.Literal(next_value),
        )
    )


def _target_count_column(connection, schema):
    return connection.execute(
        sql.SQL("SELECT COALESCE(MAX(report_id), 0) FROM {}").format(
            sql.Identifier(schema, "puzzle_reports")
        )
    ).fetchone()[0]


def migrate(sqlite_path, database_url):
    source_counts = {}
    inserted = {table: 0 for table in TABLE_COLUMNS}
    identical = {table: 0 for table in TABLE_COLUMNS}

    with closing(open_sqlite_readonly(sqlite_path)) as source:
        for table in TABLE_COLUMNS:
            count = _source_count(source, table)
            if count is None:
                raise MigrationError(f"SQLite table is missing: {table}")
            source_counts[table] = count

        destination = _connect_postgres(database_url)
        try:
            with destination.transaction():
                schema = _postgres_schema(destination)
                for table in TABLE_COLUMNS:
                    _ensure_postgres_schema(destination, schema, table)
                for table in TABLE_COLUMNS:
                    for values in _source_rows(source, table):
                        result = _copy_row(destination, table, values)
                        if result == "inserted":
                            inserted[table] += 1
                        else:
                            identical[table] += 1
                _advance_report_identity(destination, schema)
                target_counts = {
                    table: _target_count(destination, schema, table)
                    for table in TABLE_COLUMNS
                }
        finally:
            destination.close()

    return {
        "source": source_counts,
        "inserted": inserted,
        "identical": identical,
        "target": target_counts,
    }


def _find_target_row(connection, table, values):
    columns = TABLE_COLUMNS[table]
    select_columns = sql.SQL(", ").join(sql.Identifier(name) for name in columns)
    if table == "game_sessions":
        query = sql.SQL(
            "SELECT {} FROM {} WHERE session_id = %s"
        ).format(select_columns, sql.Identifier(table))
        parameters = (values[0],)
    else:
        query = sql.SQL(
            "SELECT {} FROM {} "
            "WHERE report_id = %s OR (game_id = %s AND level = %s)"
        ).format(select_columns, sql.Identifier(table))
        parameters = (values[0], values[1], values[2])
    rows = connection.execute(query, parameters).fetchall()
    return tuple(rows[0]) if len(rows) == 1 else None


def verify(sqlite_path, database_url):
    matches = {table: 0 for table in TABLE_COLUMNS}
    mismatches = {table: 0 for table in TABLE_COLUMNS}
    source_counts = {}
    target_counts = {}

    with closing(open_sqlite_readonly(sqlite_path)) as source:
        for table in TABLE_COLUMNS:
            count = _source_count(source, table)
            if count is None:
                raise MigrationError(f"SQLite table is missing: {table}")
            source_counts[table] = count

        destination = _connect_postgres(database_url)
        try:
            destination.execute("SET TRANSACTION READ ONLY")
            schema = _postgres_schema(destination)
            for table in TABLE_COLUMNS:
                _validate_postgres_schema(destination, schema, table)
                target_counts[table] = _target_count(destination, schema, table)
                for values in _source_rows(source, table):
                    if _find_target_row(destination, table, values) == values:
                        matches[table] += 1
                    else:
                        mismatches[table] += 1
        finally:
            destination.close()

    return {
        "source": source_counts,
        "target": target_counts,
        "matches": matches,
        "mismatches": mismatches,
    }


def _database_url():
    return os.environ.get("DATABASE_URL", "").strip()


def _print_counts(label, counts):
    for table in TABLE_COLUMNS:
        print(f"{label} {table}: {counts.get(table)}")


def main(argv=None):
    project_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description=(
            "Safely inspect, migrate, or verify game_sessions and puzzle_reports. "
            "This tool never reads .env."
        )
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--inspect", action="store_true")
    actions.add_argument("--migrate", action="store_true")
    actions.add_argument("--verify", action="store_true")
    parser.add_argument(
        "--sqlite-path",
        default=os.environ.get(
            "GAME_DB_PATH",
            str(project_dir / "instance" / "game_sessions.sqlite3"),
        ),
    )
    arguments = parser.parse_args(argv)
    action = "inspect"
    if arguments.migrate:
        action = "migrate"
    elif arguments.verify:
        action = "verify"

    try:
        sqlite_report = inspect_sqlite(arguments.sqlite_path)
        if action == "inspect":
            database_url = _database_url()
            if not database_url:
                print(
                    "Neon inspection skipped: DATABASE_URL is not available "
                    "in the process environment."
                )
                return 0
            connection = _connect_postgres(database_url)
            try:
                connection.execute("SET TRANSACTION READ ONLY")
                inspect_postgres(connection)
            finally:
                connection.close()
            return 0

        database_url = _database_url()
        if not database_url:
            raise MigrationError(
                "DATABASE_URL is not available in the process environment."
            )

        if action == "migrate":
            report = migrate(arguments.sqlite_path, database_url)
            for table in TABLE_COLUMNS:
                print(
                    f"{table}: source={report['source'][table]}, "
                    f"inserted={report['inserted'][table]}, "
                    f"identical_skipped={report['identical'][table]}, "
                    f"target_total={report['target'][table]}"
                )
            return 0

        report = verify(arguments.sqlite_path, database_url)
        for table in TABLE_COLUMNS:
            print(
                f"{table}: source={report['source'][table]}, "
                f"target_total={report['target'][table]}, "
                f"exact_matches={report['matches'][table]}, "
                f"mismatches={report['mismatches'][table]}"
            )
        success = all(value == 0 for value in report["mismatches"].values())
        return 0 if success else 1
    except MigrationError as error:
        print(f"Migration error: {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, psycopg.Error) as error:
        print(
            f"Database operation failed ({type(error).__name__}); "
            "details suppressed.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
