"""
schema_parser.py  ─  reads ANY SQLite database schema dynamically.

No hardcoded table names. Works on any .db file the user uploads.
Uses the active uploaded connection from db.py.
"""
from __future__ import annotations

import sqlite3
from db import get_uploaded_connection


def _get_tables(conn: sqlite3.Connection) -> list[str]:
    """Return all user-created table names (excluding SQLite internals)."""
    rows = conn.execute(
        """SELECT name FROM sqlite_master
           WHERE type='table' AND name NOT LIKE 'sqlite_%'
           ORDER BY name"""
    ).fetchall()
    return [r[0] for r in rows]


def _get_columns(conn: sqlite3.Connection, table: str) -> list[dict]:
    """Return column metadata for a table."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [
        {
            "cid":      r[0],
            "name":     r[1],
            "type":     r[2] or "TEXT",
            "notnull":  bool(r[3]),
            "default":  r[4],
            "pk":       bool(r[5]),
        }
        for r in rows
    ]


def _get_foreign_keys(conn: sqlite3.Connection, table: str) -> dict[str, tuple[str, str]]:
    """Return {from_col: (ref_table, ref_col)} for all FKs on a table."""
    rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    # columns: id, seq, table, from, to, on_update, on_delete, match
    return {r[3]: (r[2], r[4]) for r in rows}


def _sample_values(conn: sqlite3.Connection, table: str, col: str, col_type: str) -> list[str]:
    """
    Return up to 5 distinct sample values for text/categorical columns.
    Helps Gemini write accurate WHERE clauses (e.g. WHERE status = 'completed').
    """
    if col_type.upper() not in ("TEXT", "VARCHAR", "CHAR", ""):
        return []
    try:
        rows = conn.execute(
            f"SELECT DISTINCT [{col}] FROM [{table}] WHERE [{col}] IS NOT NULL LIMIT 5"
        ).fetchall()
        vals = [str(r[0]) for r in rows if r[0] is not None]
        # Only show samples for low-cardinality columns (likely categorical)
        return vals if len(vals) <= 5 else []
    except Exception:
        return []


def get_schema_string(with_samples: bool = False) -> str:
    """
    Build a compact, prompt-friendly schema string from the uploaded database.

    Format:
        TABLE students
          student_id INTEGER PK
          name TEXT NOT NULL
          grade TEXT NOT NULL [e.g. 9A, 9B, 10A]
          ...

        TABLE results
          result_id INTEGER PK
          student_id INTEGER FK→students.student_id
          ...

    Args:
        with_samples: If True, append example values for categorical columns.
    """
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

        # Row count hint helps Gemini understand the data scale
        try:
            count = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]
            lines[0] += f"  ({count} rows)"
        except Exception:
            pass

        parts.append("\n".join(lines))

    conn.close()
    return "\n\n".join(parts)


def get_schema_with_samples() -> str:
    """Convenience wrapper — returns schema with sample values included."""
    return get_schema_string(with_samples=True)


def get_table_names() -> list[str]:
    """Return just the table names from the uploaded database."""
    conn = get_uploaded_connection()
    tables = _get_tables(conn)
    conn.close()
    return tables
