"""
db.py  ─  SQLSense database layer (redesigned)

Two separate databases:
  app.db       → query_history, app metadata (never touched by user uploads)
  uploaded.db  → user-uploaded SQLite file (read-only, SELECT only)

No hardcoded schema assumptions anywhere.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from threading import Lock

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
APP_DB_PATH = os.path.join(BASE_DIR, "app.db")          # internal app data
_uploaded_db_path: str | None = None                    # set after upload
_uploaded_lock = Lock()


# ── Uploaded DB state ─────────────────────────────────────────────────────────

def set_uploaded_database(path: str) -> None:
    """Point the active query target at a new uploaded .db file."""
    global _uploaded_db_path
    with _uploaded_lock:
        _uploaded_db_path = path
    print(f"[db] Active uploaded database → {path}")


def get_uploaded_database() -> str | None:
    """Return the path of the currently active uploaded database, or None."""
    with _uploaded_lock:
        return _uploaded_db_path


def has_uploaded_database() -> bool:
    path = get_uploaded_database()
    return path is not None and os.path.exists(path)


# ── Connections ───────────────────────────────────────────────────────────────

def get_app_connection() -> sqlite3.Connection:
    """Read-write connection to app.db (history, metadata)."""
    conn = sqlite3.connect(APP_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_uploaded_connection() -> sqlite3.Connection:
    """
    Read-only connection to the currently uploaded database.
    Uses SQLite URI mode so the file is opened read-only at the OS level —
    this means we can never accidentally write to the user's database.
    Raises RuntimeError if no database has been uploaded yet.
    """
    path = get_uploaded_database()
    if not path or not os.path.exists(path):
        raise RuntimeError(
            "No database uploaded yet. "
            "Please upload a SQLite .db file first using the upload button."
        )
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ── App DB initialisation ─────────────────────────────────────────────────────

def init_app_db() -> None:
    """
    Create app.db tables on first run.
    This is the ONLY place CREATE TABLE is ever called.
    We never touch the uploaded database schema.
    """
    conn = get_app_connection()
    cur  = conn.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS query_history (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        question      TEXT    NOT NULL,
        sql           TEXT    NOT NULL,
        success       INTEGER NOT NULL DEFAULT 1,
        row_count     INTEGER NOT NULL DEFAULT 0,
        was_corrected INTEGER NOT NULL DEFAULT 0,
        attempts      INTEGER NOT NULL DEFAULT 1,
        db_name       TEXT    NOT NULL DEFAULT 'unknown',
        created_at    TEXT    NOT NULL
    );
    """)
    conn.commit()
    conn.close()
    print(f"[db] app.db ready → {APP_DB_PATH}")


# ── Query runner (uploaded DB only) ──────────────────────────────────────────

def run_query(sql: str) -> dict:
    """
    Execute a SELECT query on the uploaded database.
    Returns {"columns": [...], "rows": [...], "error": None} on success.
    Returns {"columns": [], "rows": [], "error": "..."} on failure.
    Never writes to the uploaded database.
    """
    try:
        conn     = get_uploaded_connection()
        cur      = conn.cursor()
        cur.execute(sql)
        rows_raw = cur.fetchall()
        columns  = [d[0] for d in cur.description] if cur.description else []
        rows     = [dict(row) for row in rows_raw]
        conn.close()
        return {"columns": columns, "rows": rows, "error": None}
    except RuntimeError as e:
        # No database uploaded
        return {"columns": [], "rows": [], "error": str(e)}
    except sqlite3.OperationalError as e:
        # SQL error — return to caller for auto-correction
        return {"columns": [], "rows": [], "error": str(e)}
    except Exception as e:
        return {"columns": [], "rows": [], "error": str(e)}


# ── History (app.db only) ─────────────────────────────────────────────────────

def save_history(
    question: str,
    sql: str,
    success: bool,
    row_count: int,
    was_corrected: bool = False,
    attempts: int = 1,
    db_name: str = "unknown",
) -> int:
    """Save a completed query to app.db query_history. Returns new row id."""
    conn = get_app_connection()
    cur  = conn.cursor()
    cur.execute(
        """INSERT INTO query_history
               (question, sql, success, row_count, was_corrected, attempts, db_name, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            question, sql, int(success), row_count,
            int(was_corrected), attempts, db_name,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )
    new_id = cur.lastrowid
    conn.commit()
    conn.close()
    return new_id


def get_history(limit: int = 20) -> list:
    conn = get_app_connection()
    cur  = conn.cursor()
    rows = cur.execute(
        """SELECT id, question, sql, success, row_count,
                  was_corrected, attempts, db_name, created_at
           FROM query_history ORDER BY id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_history_item(item_id: int) -> dict | None:
    conn = get_app_connection()
    cur  = conn.cursor()
    row  = cur.execute(
        """SELECT id, question, sql, success, row_count,
                  was_corrected, attempts, db_name, created_at
           FROM query_history WHERE id = ?""",
        (item_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_history_item(item_id: int) -> bool:
    conn = get_app_connection()
    cur  = conn.cursor()
    cur.execute("DELETE FROM query_history WHERE id = ?", (item_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted
