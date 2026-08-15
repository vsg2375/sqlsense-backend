"""
schema_parser.py
Reads any uploaded SQLite database schema dynamically.
No hardcoded table names — works with any .db file.
Also provides instant schema-based suggestions (no Gemini needed).
"""
from __future__ import annotations
import sqlite3
from db import get_uploaded_connection


def _get_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def _get_columns(conn: sqlite3.Connection, table: str) -> list[dict]:
    rows = conn.execute(f"PRAGMA table_info([{table}])").fetchall()
    return [
        {"cid": r[0], "name": r[1], "type": r[2] or "TEXT",
         "notnull": bool(r[3]), "default": r[4], "pk": bool(r[5])}
        for r in rows
    ]


def _get_foreign_keys(conn: sqlite3.Connection, table: str) -> dict[str, tuple[str, str]]:
    rows = conn.execute(f"PRAGMA foreign_key_list([{table}])").fetchall()
    return {r[3]: (r[2], r[4]) for r in rows}


def _sample_values(conn: sqlite3.Connection, table: str, col: str, col_type: str) -> list[str]:
    if col_type.upper() not in ("TEXT", "VARCHAR", "CHAR", ""):
        return []
    try:
        rows = conn.execute(
            f"SELECT DISTINCT [{col}] FROM [{table}] WHERE [{col}] IS NOT NULL LIMIT 5"
        ).fetchall()
        vals = [str(r[0]) for r in rows if r[0] is not None]
        return vals if len(vals) <= 5 else []
    except Exception:
        return []


def get_schema_string(with_samples: bool = False) -> str:
    """Build a compact prompt-friendly schema string from the uploaded database."""
    conn = get_uploaded_connection()
    tables = _get_tables(conn)

    if not tables:
        conn.close()
        return "(No tables found in the uploaded database)"

    parts = []
    for table in tables:
        columns = _get_columns(conn, table)
        fk_map  = _get_foreign_keys(conn, table)

        lines = [f"TABLE {table}"]
        for col in columns:
            parts_line = [f"  {col['name']}", col["type"]]
            if col["pk"]:
                parts_line.append("PK")
            if col["name"] in fk_map:
                ref_table, ref_col = fk_map[col["name"]]
                parts_line.append(f"FK→{ref_table}.{ref_col}")
            if col["notnull"] and not col["pk"]:
                parts_line.append("NOT NULL")
            if with_samples:
                samples = _sample_values(conn, table, col["name"], col["type"])
                if samples:
                    parts_line.append(f"[e.g. {', '.join(samples)}]")
            lines.append(" ".join(parts_line))

        try:
            count = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]
            lines[0] += f"  ({count} rows)"
        except Exception:
            pass

        parts.append("\n".join(lines))

    conn.close()
    return "\n\n".join(parts)


def get_schema_with_samples() -> str:
    return get_schema_string(with_samples=True)


def get_table_names() -> list[str]:
    conn = get_uploaded_connection()
    tables = _get_tables(conn)
    conn.close()
    return tables


def get_suggestions(n: int = 3) -> list[str]:
    """
    Generate smart sample questions from the uploaded schema instantly.
    No Gemini API call — reads column names and types to build relevant questions.
    Works correctly for ANY uploaded database regardless of table names.
    Always returns exactly n complete questions.
    """
    conn = get_uploaded_connection()
    tables = _get_tables(conn)
    questions = []

    for table in tables:
        if len(questions) >= n:
            break

        columns  = _get_columns(conn, table)
        fk_map   = _get_foreign_keys(conn, table)

        # Classify columns
        numeric_cols = [
            c["name"] for c in columns
            if c["type"].upper() in ("REAL", "INTEGER", "NUMERIC", "FLOAT", "DOUBLE", "DECIMAL")
            and not c["pk"]
        ]
        name_col = next(
            (c["name"] for c in columns
             if any(k in c["name"].lower() for k in ("name", "title", "label", "fname", "lname"))),
            None
        )
        cat_col = next(
            (c["name"] for c in columns
             if any(k in c["name"].lower() for k in (
                 "status", "category", "type", "department", "dept",
                 "grade", "role", "gender", "city", "country", "region"
             ))),
            None
        )
        date_col = next(
            (c["name"] for c in columns
             if any(k in c["name"].lower() for k in ("date", "time", "created", "ordered", "joined"))),
            None
        )

        t = table

        # Pick the most meaningful question based on available columns
        if numeric_cols and name_col:
            questions.append(f"Top 5 {t} by {numeric_cols[0]}?")
        elif numeric_cols and cat_col:
            questions.append(f"Total {numeric_cols[0]} per {cat_col} in {t}?")
        elif cat_col:
            questions.append(f"How many {t} per {cat_col}?")
        elif numeric_cols and date_col:
            questions.append(f"Monthly {numeric_cols[0]} trend in {t}?")
        elif fk_map:
            questions.append(f"How many records in {t}?")
        else:
            questions.append(f"Show all data from {t}?")

    # Fill remaining slots from tables if needed
    for table in tables:
        if len(questions) >= n:
            break
        q = f"How many rows in {table}?"
        if q not in questions:
            questions.append(q)

    # Final safety fallbacks
    fallbacks = ["How many total records exist?", "Show the first 10 rows?", "What tables are available?"]
    for fb in fallbacks:
        if len(questions) >= n:
            break
        if fb not in questions:
            questions.append(fb)

    conn.close()
    return questions[:n]
