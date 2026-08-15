from __future__ import annotations

import os
import re
import time
import requests

# ── Model ─────────────────────────────────────────────────────────────────────
GEMINI_MODEL = "gemini-2.5-flash"

def _get_url() -> str:
    key = os.environ.get("GEMINI_API_KEY", "")
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={key}"
    )

# ── Few-shot examples (generic — not tied to any specific schema) ─────────────
_FEW_SHOT_EXAMPLES = """
EXAMPLE 1
Question: How many rows are in the employees table?
SQL: SELECT COUNT(*) AS total_employees FROM employees;

EXAMPLE 2
Question: Show top 5 records by salary.
SQL: SELECT * FROM employees ORDER BY salary DESC LIMIT 5;

EXAMPLE 3
Question: What is the total revenue grouped by category?
SQL: SELECT category, ROUND(SUM(revenue), 2) AS total_revenue
     FROM sales
     GROUP BY category
     ORDER BY total_revenue DESC;

EXAMPLE 4
Question: Show records from the last 30 days.
SQL: SELECT * FROM orders
     WHERE order_date >= DATE('now', '-30 days')
     ORDER BY order_date DESC;

EXAMPLE 5
Question: Which department has the most employees?
SQL: SELECT department, COUNT(*) AS headcount
     FROM employees
     GROUP BY department
     ORDER BY headcount DESC
     LIMIT 1;
""".strip()


# ── Core API caller ───────────────────────────────────────────────────────────

def _call_gemini(
    prompt: str,
    temperature: float = 0.1,
    max_tokens: int = 1024,
    _attempt: int = 1,
) -> str:
    """Call Gemini REST API. Retries once after 20s on per-minute rate limit."""
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. "
            "Run: $env:GEMINI_API_KEY = 'your_key_here' in PowerShell."
        )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            "candidateCount": 1,
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT",        "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_HATE_SPEECH",       "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_ONLY_HIGH"},
        ],
    }

    try:
        response = requests.post(_get_url(), json=payload, timeout=30)
    except requests.exceptions.Timeout:
        raise RuntimeError("Gemini API timed out after 30s. Try again.")
    except requests.exceptions.ConnectionError as e:
        raise RuntimeError(f"Could not reach Gemini API: {e}")

    if response.status_code == 429:
        if _attempt == 1:
            print("[gemini] Rate limited — waiting 20s and retrying once...")
            time.sleep(20)
            return _call_gemini(prompt, temperature, max_tokens, _attempt=2)
        raise RuntimeError(
            "Gemini rate limit hit. "
            "Check quota at https://aistudio.google.com/app/apikey"
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Gemini API returned HTTP {response.status_code}: {response.text[:300]}"
        )

    data = response.json()
    if data.get("candidates", [{}])[0].get("finishReason", "") == "SAFETY":
        raise RuntimeError("Gemini blocked this request due to safety filters.")

    try:
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError) as e:
        raise RuntimeError(f"Unexpected Gemini response structure: {data}") from e


# ── SQL extractor ─────────────────────────────────────────────────────────────

def _extract_sql(raw: str) -> str:
    """Strip markdown fences and prose, return clean SQL only."""
    cleaned = re.sub(r"```(?:sql)?", "", raw, flags=re.IGNORECASE)
    cleaned = cleaned.replace("```", "").strip()

    sql_keywords = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "EXPLAIN")
    lines = cleaned.splitlines()
    start = 0
    for i, line in enumerate(lines):
        if any(line.strip().upper().startswith(kw) for kw in sql_keywords):
            start = i
            break

    sql = "\n".join(lines[start:]).strip()
    semi_pos = sql.find(";")
    if semi_pos != -1:
        sql = sql[: semi_pos + 1].strip()
    return sql


# ── Public functions ──────────────────────────────────────────────────────────

def generate_sql(schema: str, question: str) -> str:
    """Generate a SQLite SELECT query from plain English using the uploaded schema."""
    prompt = f"""You are an expert SQLite query writer.
The user has uploaded their own database. Use ONLY the schema provided below.

DATABASE SCHEMA:
{schema}

SQLITE RULES (strictly follow):
- Write exactly ONE valid SQLite SELECT query.
- Use ONLY table and column names from the schema above — never invent names.
- Date arithmetic: DATE('now'), DATE('now','-30 days'), strftime('%Y-%m', col).
  Never use NOW(), CURDATE(), INTERVAL.
- Use ROUND(value, 2) for decimal/monetary amounts.
- Always GROUP BY when using aggregates alongside other columns.
- For "last month": strftime('%Y-%m', col) = strftime('%Y-%m', DATE('now','-1 month')).
- For "this month": strftime('%Y-%m', col) = strftime('%Y-%m', 'now').
- For "top N": always add ORDER BY ... DESC LIMIT N.
- Do NOT use: ILIKE, ::cast, window functions (ROW_NUMBER/RANK), FETCH FIRST.
- Return ONLY the raw SQL — no explanation, no markdown fences, no comments.

GENERIC EXAMPLES (these use different table names — follow the pattern, not the names):
{_FEW_SHOT_EXAMPLES}

QUESTION: {question}

SQL QUERY:"""

    return _extract_sql(_call_gemini(prompt, temperature=0.05, max_tokens=1024))


def correct_sql(schema: str, question: str, bad_sql: str, error: str, attempt: int = 1) -> str:
    """Fix a failing SQL query given its error message."""
    retry_note = (
        "\nNOTE: A previous correction attempt also failed. Try a completely different approach.\n"
        if attempt > 1 else ""
    )
    prompt = f"""You are an expert SQLite debugger.{retry_note}

DATABASE SCHEMA:
{schema}

ORIGINAL QUESTION: {question}

FAILED SQL (attempt {attempt}):
{bad_sql}

SQLITE ERROR:
{error}

Fix the SQL so it runs without errors on SQLite 3.x.
Use ONLY table and column names from the schema above.
Return ONLY the corrected raw SQL — no explanation, no fences.

CORRECTED SQL:"""

    return _extract_sql(_call_gemini(prompt, temperature=0.1, max_tokens=1024))
