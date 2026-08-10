"""
main.py  ─  SQLSense FastAPI backend (redesigned)

Two-database architecture:
  app.db      → history, metadata (internal, never replaced)
  uploaded.db → user's SQLite file (read-only, swapped on each upload)

No hardcoded schema. Works with ANY valid SQLite database.
"""
from __future__ import annotations

import os
import sqlite3
import shutil
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional

import db as database
from db import (
    init_app_db,
    run_query,
    save_history,
    get_history,
    get_history_item,
    delete_history_item,
    set_uploaded_database,
    get_uploaded_database,
    has_uploaded_database,
    BASE_DIR,
)
from schema_parser import get_schema_string, get_schema_with_samples, get_table_names
from gemini import generate_sql, correct_sql, suggest_questions
from formatter import format_result

# ── Paths ─────────────────────────────────────────────────────────────────────
UPLOADED_DB_PATH = os.path.join(BASE_DIR, "uploaded.db")
DEMO_DB_PATH     = os.path.join(BASE_DIR, "demo.db")

app = FastAPI(
    title="SQLSense API",
    version="3.0.0",
    description="Natural language → SQL for ANY SQLite database",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    tb = traceback.format_exc()
    print(f"\n[ERROR] {request.method} {request.url}\n{tb}")
    return JSONResponse(
        status_code=500,
        content={"detail": str(exc), "traceback": tb.splitlines()[-5:]},
    )


@app.on_event("startup")
def startup():
    # Only initialise app.db — never touch uploaded.db on startup
    init_app_db()

    # If an uploaded.db already exists from a previous session, reconnect to it
    if os.path.exists(UPLOADED_DB_PATH):
        set_uploaded_database(UPLOADED_DB_PATH)
        print(f"[startup] Reconnected to existing uploaded.db")


# ── Models ────────────────────────────────────────────────────────────────────

class QueryRequest(BaseModel):
    question: str
    max_retries: Optional[int] = 2


# ── Helper ────────────────────────────────────────────────────────────────────

def _require_uploaded_db():
    """Raise a clean 400 if no database has been uploaded yet."""
    if not has_uploaded_database():
        raise HTTPException(
            status_code=400,
            detail="No database uploaded yet. Please upload a SQLite .db file first."
        )


# ── Meta endpoints ────────────────────────────────────────────────────────────

@app.get("/", tags=["meta"])
def root():
    return {
        "message": "SQLSense API v3 is running",
        "docs": "/docs",
        "has_uploaded_db": has_uploaded_database(),
    }


@app.get("/status", tags=["meta"])
def status():
    """Current state of the two databases."""
    uploaded_path = get_uploaded_database()
    return {
        "app_db":       database.APP_DB_PATH,
        "uploaded_db":  uploaded_path,
        "has_uploaded": has_uploaded_database(),
        "tables":       get_table_names() if has_uploaded_database() else [],
    }


@app.get("/schema", tags=["meta"])
def get_schema():
    """Return the schema of the currently uploaded database."""
    _require_uploaded_db()
    try:
        return {
            "schema": get_schema_string(with_samples=False),
            "tables": get_table_names(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/upload-db", tags=["meta"])
async def upload_db(file: UploadFile = File(...)):
    """
    Accept any SQLite .db file from the user.

    Steps:
    1. Validate file extension
    2. Write to a temp file
    3. Verify it is a real SQLite database (magic bytes + readable tables)
    4. Copy to uploaded.db (does NOT touch app.db)
    5. Point the active connection at uploaded.db
    6. Return schema so the frontend can show it immediately

    Windows-safe: never uses os.replace() on an open file.
    """
    # 1. Extension check
    if not (file.filename or "").lower().endswith(".db"):
        raise HTTPException(
            status_code=400,
            detail="Only .db files are supported. Please export your database as SQLite (.db)."
        )

    # 2. Write to temp path
    tmp_path = UPLOADED_DB_PATH + ".tmp"
    try:
        with open(tmp_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not save uploaded file: {e}")

    # 3a. Check SQLite magic bytes
    try:
        with open(tmp_path, "rb") as f:
            magic = f.read(16)
        if not magic.startswith(b"SQLite format 3"):
            os.remove(tmp_path)
            raise HTTPException(
                status_code=400,
                detail="File is not a valid SQLite database. "
                       "Make sure you export as .db from DB Browser, DBeaver, or similar."
            )
    except HTTPException:
        raise
    except Exception as e:
        _safe_remove(tmp_path)
        raise HTTPException(status_code=400, detail=f"Could not read uploaded file: {e}")

    # 3b. Try opening and reading tables
    try:
        conn = sqlite3.connect(tmp_path)
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        conn.close()
    except Exception as e:
        _safe_remove(tmp_path)
        raise HTTPException(status_code=400, detail=f"Cannot read database: {e}")

    if not tables:
        _safe_remove(tmp_path)
        raise HTTPException(
            status_code=400,
            detail="The uploaded database has no tables. "
                   "Please upload a database that contains data."
        )

    # 4. Safe copy to uploaded.db
    #    We copy the tmp file instead of renaming so we avoid PermissionError
    #    on Windows when the old uploaded.db is still open.
    try:
        # Close any existing connection by switching pointer away temporarily
        set_uploaded_database(None)

        # Now safe to overwrite
        shutil.copy2(tmp_path, UPLOADED_DB_PATH)
        _safe_remove(tmp_path)
    except Exception as e:
        _safe_remove(tmp_path)
        raise HTTPException(status_code=500, detail=f"Could not install uploaded database: {e}")

    # 5. Activate the new database
    set_uploaded_database(UPLOADED_DB_PATH)

    # 6. Parse and return schema
    try:
        schema = get_schema_string(with_samples=False)
        schema_samples = get_schema_with_samples()
        table_names = [t[0] for t in tables]
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Database installed but schema parsing failed: {e}"
        )

    return {
        "message":     f"'{file.filename}' uploaded successfully.",
        "tables":      table_names,
        "table_count": len(table_names),
        "schema":      schema,
    }


@app.delete("/upload-db", tags=["meta"])
def remove_uploaded_db():
    """Remove the currently uploaded database and reset to clean state."""
    set_uploaded_database(None)
    if os.path.exists(UPLOADED_DB_PATH):
        try:
            os.remove(UPLOADED_DB_PATH)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not remove uploaded.db: {e}")
    return {"message": "Uploaded database removed. Please upload a new database to continue."}


@app.post("/demo", tags=["meta"])
def load_demo():
    """
    Load the built-in demo database (company HR + projects).
    No file upload needed — works instantly.
    Sets uploaded.db to a copy of demo.db.
    """
    if not os.path.exists(DEMO_DB_PATH):
        raise HTTPException(
            status_code=404,
            detail="demo.db not found on server. Make sure demo.db is in the backend folder."
        )
    try:
        # Copy demo.db → uploaded.db so it goes through the same code path
        set_uploaded_database(None)
        shutil.copy2(DEMO_DB_PATH, UPLOADED_DB_PATH)
        set_uploaded_database(UPLOADED_DB_PATH)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not load demo database: {e}")

    try:
        schema     = get_schema_string(with_samples=False)
        table_names = get_table_names()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Demo loaded but schema parse failed: {e}")

    return {
        "message":     "Demo database loaded — company HR & projects data.",
        "tables":      table_names,
        "table_count": len(table_names),
        "schema":      schema,
        "demo_questions": [
            "Who are the top 5 highest paid employees?",
            "Show total salary cost by department",
            "Which projects are currently active?",
            "Who has the highest average performance rating?",
            "Show headcount per department",
            "Which employees work on more than one project?",
        ]
    }


@app.get("/suggest", tags=["meta"])
def suggest_endpoint():
    """Return 6 AI-generated sample questions based on the uploaded schema."""
    _require_uploaded_db()
    try:
        schema = get_schema_string()
        return {"suggestions": suggest_questions(schema, n=6)}
    except Exception as e:
        return {"suggestions": [], "warning": str(e)}


# ── Main query endpoint ───────────────────────────────────────────────────────

@app.post("/query", tags=["query"])
def query_endpoint(body: QueryRequest):
    """
    Full AI query pipeline:
    1. Require an uploaded database
    2. Read its schema (with sample values)
    3. Ask Gemini to generate SQL
    4. Run SQL on uploaded.db (read-only)
    5. Auto-correct up to max_retries times on failure
    6. Format results + infer chart type
    7. Save to app.db history
    8. Return everything to frontend
    """
    _require_uploaded_db()

    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    if len(question) > 500:
        raise HTTPException(status_code=400, detail="Question too long (max 500 chars).")

    max_retries = max(1, min(body.max_retries or 2, 3))

    # Schema with sample values gives Gemini better context
    schema = get_schema_with_samples()

    # Current uploaded db filename for history record
    db_name = os.path.basename(get_uploaded_database() or "uploaded.db")

    # ── Generate SQL ──────────────────────────────────────────────────────────
    try:
        sql = generate_sql(schema, question)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=f"Gemini error: {e}")

    # ── Run + auto-correct loop ───────────────────────────────────────────────
    result        = run_query(sql)
    final_sql     = sql
    was_corrected = False
    attempts      = 1

    for attempt in range(1, max_retries + 1):
        if result["error"] is None:
            break
        try:
            corrected = correct_sql(schema, question, final_sql, result["error"], attempt)
        except RuntimeError as e:
            result["error"] = f"Auto-correction failed: {e}. Original error: {result['error']}"
            break
        retry   = run_query(corrected)
        attempts += 1
        final_sql = corrected
        was_corrected = True
        if retry["error"] is None:
            result = retry
            break
        result = retry

    # ── Format ────────────────────────────────────────────────────────────────
    if result["error"] is None:
        formatted = format_result(result["columns"], result["rows"])
    else:
        formatted = {
            "columns": [], "rows": [], "row_count": 0,
            "chart_type": "none", "chart_config": None,
        }

    # ── Save to app.db ────────────────────────────────────────────────────────
    history_id = save_history(
        question=question,
        sql=final_sql,
        success=result["error"] is None,
        row_count=formatted["row_count"],
        was_corrected=was_corrected,
        attempts=attempts,
        db_name=db_name,
    )

    return {
        "question":      question,
        "sql":           final_sql,
        "was_corrected": was_corrected,
        "attempts":      attempts,
        **formatted,
        "error":         result["error"],
        "history_id":    history_id,
        "db_name":       db_name,
    }


# ── History endpoints (app.db) ────────────────────────────────────────────────

@app.get("/history", tags=["history"])
def history_list(limit: int = Query(default=20, ge=1, le=100)):
    try:
        return {"history": get_history(limit)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/history/{item_id}", tags=["history"])
def history_detail(item_id: int):
    item = get_history_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"History item {item_id} not found.")
    return item


@app.delete("/history/{item_id}", tags=["history"])
def history_delete(item_id: int):
    if not delete_history_item(item_id):
        raise HTTPException(status_code=404, detail=f"History item {item_id} not found.")
    return {"deleted": True, "id": item_id}


# ── Internal helpers ──────────────────────────────────────────────────────────

def _safe_remove(path: str) -> None:
    """Delete a file without raising if it doesn't exist."""
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
