from __future__ import annotations

import os
import re
import time
import requests

GEMINI_MODEL = "gemini-3.1-flash-lite"

def _get_url() -> str:
    key = os.environ.get("GEMINI_API_KEY", "")
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={key}"
    )

_FEW_SHOT_EXAMPLES = """
EXAMPLE 1
Question: How many customers are there?
SQL: SELECT COUNT(*) AS total_customers FROM customers;

EXAMPLE 2
Question: Show me all products in the Electronics category with their prices.
SQL: SELECT name, price FROM products WHERE category = 'Electronics' ORDER BY price DESC;

EXAMPLE 3
Question: What are the top 3 customers by total revenue?
SQL: SELECT c.name, ROUND(SUM(o.total_amount), 2) AS total_revenue
     FROM customers c
     JOIN orders o ON c.customer_id = o.customer_id
     WHERE o.status = 'completed'
     GROUP BY c.customer_id, c.name
     ORDER BY total_revenue DESC
     LIMIT 3;

EXAMPLE 4
Question: Show total sales per product category this month.
SQL: SELECT p.category, ROUND(SUM(oi.quantity * oi.unit_price), 2) AS revenue
     FROM order_items oi
     JOIN products p ON oi.product_id = p.product_id
     JOIN orders o ON oi.order_id = o.order_id
     WHERE strftime('%Y-%m', o.ordered_at) = strftime('%Y-%m', 'now')
       AND o.status = 'completed'
     GROUP BY p.category
     ORDER BY revenue DESC;

EXAMPLE 5
Question: Which orders were placed in the last 30 days?
SQL: SELECT o.order_id, c.name, o.total_amount, o.ordered_at, o.status
     FROM orders o
     JOIN customers c ON o.customer_id = c.customer_id
     WHERE o.ordered_at >= DATE('now', '-30 days')
     ORDER BY o.ordered_at DESC;
""".strip()


def _call_gemini(
    prompt: str,
    temperature: float = 0.1,
    max_tokens: int = 1024,
    _attempt: int = 1,
) -> str:
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. "
            "In PowerShell run: $env:GEMINI_API_KEY = 'your_key_here'"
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
        if _attempt <= 3:
            wait = _attempt * 30   # 30s, 60s, 90s
            print(f"[gemini] Rate limited (429) — waiting {wait}s then retrying (attempt {_attempt}/3)...")
            time.sleep(wait)
            return _call_gemini(prompt, temperature, max_tokens, _attempt=_attempt + 1)
        raise RuntimeError(
            "Gemini rate limit hit. Tried 3 times with backoff. "
            "Wait a few minutes and try again."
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


def _extract_sql(raw: str) -> str:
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


def generate_sql(schema: str, question: str) -> str:
    prompt = f"""You are an expert SQLite query writer for an e-commerce analytics app.

DATABASE SCHEMA:
{schema}

SQLITE RULES:
- Write exactly ONE valid SQLite SELECT query. No DDL, no multiple statements.
- Use ONLY table and column names from the schema — never invent names.
- Date arithmetic: DATE('now'), DATE('now','-30 days'), strftime('%Y-%m', col).
  Never use NOW(), CURDATE(), INTERVAL.
- Use ROUND(value, 2) for monetary amounts.
- Always GROUP BY when using aggregates with other columns.
- For "last month": strftime('%Y-%m', col) = strftime('%Y-%m', DATE('now','-1 month')).
- For "this month": strftime('%Y-%m', col) = strftime('%Y-%m', 'now').
- For "top N": always ORDER BY ... DESC LIMIT N.
- Do NOT use: ILIKE, ::cast, window functions, FETCH FIRST.
- Return ONLY the raw SQL — no explanation, no markdown, no comments.

EXAMPLES:
{_FEW_SHOT_EXAMPLES}

QUESTION: {question}

SQL QUERY:"""

    return _extract_sql(_call_gemini(prompt, temperature=0.05, max_tokens=1024))


def correct_sql(schema: str, question: str, bad_sql: str, error: str, attempt: int = 1) -> str:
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
Return ONLY the corrected raw SQL — no explanation, no fences.

CORRECTED SQL:"""

    return _extract_sql(_call_gemini(prompt, temperature=0.1, max_tokens=1024))


def suggest_questions(schema: str, n: int = 3) -> list[str]:
    """
    Generate n sample questions using Gemini with a minimal prompt.
    Falls back to empty list — caller handles fallback via get_suggestions().
    """
    # Extract only table names — absolute minimum context
    table_names = [
        line.split()[1]
        for line in schema.splitlines()
        if line.startswith("TABLE") and len(line.split()) > 1
    ]
    tables_str = ", ".join(table_names)

    # Ultra-short prompt — leaves maximum token budget for output
    prompt = f"Tables: {tables_str}\nWrite {n} questions ending with ? each on a new line:"

    try:
        raw = _call_gemini(prompt, temperature=0.5, max_tokens=200)
    except Exception:
        return []

    questions = []
    for line in raw.splitlines():
        line = line.strip()
        # Strip numbering like "1." "2)" "- "
        line = re.sub(r"^[\d]+[.)]\s*", "", line).strip()
        line = re.sub(r"^[-•*]\s*", "", line).strip()
        if len(line) < 5:
            continue
        if not line.endswith("?"):
            line += "?"
        questions.append(line)
        if len(questions) >= n:
            break

    return questions