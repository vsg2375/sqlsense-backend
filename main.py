"""
main.py — SQLSense FastAPI backend
Two-database architecture:
  app.db      → query history (never replaced)
  uploaded.db → user's SQLite file (read-only)
Suggestions: instant schema-based, no Gemini call needed.
"""
from __future__ import annotations

import os
import sqlite3
import shutil
import traceback

from fastapi import FastAPI, HTTPException, Query, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional

from db import (
    init_app_db, run_query, save_history,
    get_history, get_history_item, delete_history_item,
    set_uploaded_database, get_uploaded_database,
    has_uploaded_database, BASE_DIR,
)
from schema_parser import (
    get_schema_string, get_schema_with_samples,
    get_table_names, get_suggestions,
)
from gemini import generate_sql, correct_sql
from formatter import format_result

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
    init_app_db()
    # Reconnect to uploaded.db if it exists from a previous session
    if os.path.exists(UPLOADED_DB_PATH):
        set_uploaded_database(UPLOADED_DB_PATH)
        print("[startup] Reconnected to existing uploaded.db")


class QueryRequest(BaseModel):
    question: str
    max_retries: Optional[int] = 2


def _require_uploaded_db():
    if not has_uploaded_database():
        raise HTTPException(
            status_code=400,
            detail="No database uploaded yet. Please upload a SQLite .db file first."
        )


def _safe_remove(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


# ── Meta endpoints ────────────────────────────────────────────────────────────

@app.get("/")
def root():
    return {
        "message": "SQLSense API v3 is running",
        "docs": "/docs",
        "has_uploaded_db": has_uploaded_database(),
    }


@app.get("/status")
def status():
    return {
        "app_db":      BASE_DIR + "/app.db",
        "uploaded_db": get_uploaded_database(),
        "has_uploaded": has_uploaded_database(),
        "tables":      get_table_names() if has_uploaded_database() else [],
    }


@app.get("/schema")
def get_schema():
    _require_uploaded_db()
    try:
        return {
            "schema": get_schema_string(with_samples=False),
            "tables": get_table_names(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/suggest")
def suggest_endpoint():
    """
    Return 3 instant sample questions built from the uploaded schema.
    No Gemini call — works for any database, always fast, always complete.
    """
    _require_uploaded_db()
    try:
        return {"suggestions": get_suggestions(n=3)}
    except Exception as e:
        return {"suggestions": [], "warning": str(e)}


@app.post("/upload-db")
async def upload_db(file: UploadFile = File(...)):
    """
    Accept any SQLite .db file. Validates, saves as uploaded.db, returns schema + suggestions.
    Windows-safe: uses shutil.copy2 instead of os.replace.
    """
    if not (file.filename or "").lower().endswith(".db"):
        raise HTTPException(status_code=400, detail="Only .db files are supported.")

    tmp_path = UPLOADED_DB_PATH + ".tmp"

    # Save to temp
    try:
        with open(tmp_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not save file: {e}")

    # Validate SQLite magic bytes
    try:
        with open(tmp_path, "rb") as f:
            magic = f.read(16)
        if not magic.startswith(b"SQLite format 3"):
            _safe_remove(tmp_path)
            raise HTTPException(status_code=400, detail="File is not a valid SQLite database.")
    except HTTPException:
        raise
    except Exception as e:
        _safe_remove(tmp_path)
        raise HTTPException(status_code=400, detail=f"Could not read file: {e}")

    # Check it has tables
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
        raise HTTPException(status_code=400, detail="Database has no tables. Please upload a database with data.")

    # Install as uploaded.db (Windows-safe copy)
    try:
        set_uploaded_database(None)
        shutil.copy2(tmp_path, UPLOADED_DB_PATH)
        _safe_remove(tmp_path)
        set_uploaded_database(UPLOADED_DB_PATH)
    except Exception as e:
        _safe_remove(tmp_path)
        raise HTTPException(status_code=500, detail=f"Could not install database: {e}")

    # Return schema + instant suggestions
    try:
        schema      = get_schema_string(with_samples=False)
        table_names = [t[0] for t in tables]
        suggestions = get_suggestions(n=3)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database installed but schema parse failed: {e}")

    return {
        "message":     f"'{file.filename}' uploaded successfully.",
        "tables":      table_names,
        "table_count": len(table_names),
        "schema":      schema,
        "suggestions": suggestions,
    }


@app.post("/demo")
def load_demo():
    """Load the built-in demo database instantly. Returns schema + suggestions."""
    if not os.path.exists(DEMO_DB_PATH):
        raise HTTPException(status_code=404, detail="demo.db not found on server.")
    try:
        set_uploaded_database(None)
        shutil.copy2(DEMO_DB_PATH, UPLOADED_DB_PATH)
        set_uploaded_database(UPLOADED_DB_PATH)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not load demo: {e}")

    try:
        schema      = get_schema_string(with_samples=False)
        table_names = get_table_names()
        suggestions = get_suggestions(n=3)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Demo loaded but schema parse failed: {e}")

    return {
        "message":     "Demo database loaded — company HR & projects data.",
        "tables":      table_names,
        "table_count": len(table_names),
        "schema":      schema,
        "suggestions": suggestions,
    }


@app.delete("/upload-db")
def remove_uploaded_db():
    set_uploaded_database(None)
    if os.path.exists(UPLOADED_DB_PATH):
        try:
            os.remove(UPLOADED_DB_PATH)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not remove uploaded.db: {e}")
    return {"message": "Uploaded database removed."}


# ── Query endpoint ────────────────────────────────────────────────────────────

@app.post("/query")
def query_endpoint(body: QueryRequest):
    _require_uploaded_db()

    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    if len(question) > 500:
        raise HTTPException(status_code=400, detail="Question too long (max 500 chars).")

    max_retries = max(1, min(body.max_retries or 2, 3))
    schema      = get_schema_with_samples()
    db_name     = os.path.basename(get_uploaded_database() or "uploaded.db")

    # Generate SQL
    try:
        sql = generate_sql(schema, question)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=f"Gemini error: {e}")

    # Run + auto-correct loop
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
            result["error"] = f"Auto-correction failed: {e}. Original: {result['error']}"
            break
        retry         = run_query(corrected)
        attempts     += 1
        final_sql     = corrected
        was_corrected = True
        if retry["error"] is None:
            result = retry
            break
        result = retry

    # Format
    if result["error"] is None:
        formatted = format_result(result["columns"], result["rows"])
    else:
        formatted = {"columns": [], "rows": [], "row_count": 0, "chart_type": "none", "chart_config": None}

    # Save to history
    history_id = save_history(
        question=question, sql=final_sql,
        success=result["error"] is None,
        row_count=formatted["row_count"],
        was_corrected=was_corrected,
        attempts=attempts,
        db_name=db_name,
    )

    return {
        "question": question, "sql": final_sql,
        "was_corrected": was_corrected, "attempts": attempts,
        **formatted,
        "error": result["error"],
        "history_id": history_id,
        "db_name": db_name,
    }


# ── History endpoints ─────────────────────────────────────────────────────────

@app.get("/history")
def history_list(limit: int = Query(default=20, ge=1, le=100)):
    try:
        return {"history": get_history(limit)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/history/{item_id}")
def history_detail(item_id: int):
    item = get_history_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"History item {item_id} not found.")
    return item


@app.delete("/history/{item_id}")
def history_delete(item_id: int):
    if not delete_history_item(item_id):
        raise HTTPException(status_code=404, detail=f"History item {item_id} not found.")
    return {"deleted": True, "id": item_id}
