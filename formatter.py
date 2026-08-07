"""
formatter.py
────────────
Post-processes raw SQL results before they leave the API:
  1. Infers the best chart type for the frontend (bar, pie, line, scatter, none).
  2. Rounds floats and normalises column name display labels.
  3. Builds a compact chart_config object the React <Chart> component can consume
     directly without any logic on the frontend.
"""

from __future__ import annotations

import re
from typing import Any


# ── Chart type inference ──────────────────────────────────────────────────────

# Keywords in column names that suggest a numeric/metric column
_NUMERIC_HINTS = {
    "revenue", "amount", "total", "sum", "count", "avg", "average",
    "price", "quantity", "qty", "sales", "profit", "cost", "income",
    "orders", "units", "value", "score", "rate", "percent", "pct",
}

# Keywords that suggest a time-series label column
_TIME_HINTS = {
    "date", "month", "year", "week", "day", "time", "period",
    "ordered_at", "created_at", "quarter",
}

# Keywords that suggest categorical label columns
_CATEGORY_HINTS = {
    "category", "name", "city", "country", "status", "type",
    "product", "customer", "region", "group", "label",
}


def _col_lower(col: str) -> str:
    return col.lower().replace(" ", "_")


def _is_numeric_col(col: str, sample_values: list) -> bool:
    """True if the column looks like a numeric metric."""
    cl = _col_lower(col)
    # Name hint
    if any(h in cl for h in _NUMERIC_HINTS):
        return True
    # COUNT(*) aliases
    if re.search(r"\bcount\b|\bsum\b|\bavg\b|\bmin\b|\bmax\b", cl):
        return True
    # Value check
    numeric_vals = [v for v in sample_values if v is not None]
    if numeric_vals:
        try:
            float(numeric_vals[0])
            return True
        except (ValueError, TypeError):
            pass
    return False


def _is_time_col(col: str) -> bool:
    cl = _col_lower(col)
    return any(h in cl for h in _TIME_HINTS)


def _is_category_col(col: str) -> bool:
    cl = _col_lower(col)
    return any(h in cl for h in _CATEGORY_HINTS)


def infer_chart_type(columns: list[str], rows: list[dict]) -> str:
    """
    Returns one of: "bar" | "pie" | "line" | "scatter" | "none"

    Rules (in priority order):
      - 0 or 1 rows             → none
      - 1 column                → none  (nothing to chart against)
      - 2 columns: label + num  → pie if ≤8 rows, else bar
      - time col + numeric col  → line
      - category col + numeric  → bar
      - 2 numeric cols          → scatter
      - fallback                → bar
    """
    if not rows or len(rows) < 2:
        return "none"
    if len(columns) < 2:
        return "none"

    sample = {col: [r.get(col) for r in rows[:5]] for col in columns}

    numeric_cols   = [c for c in columns if _is_numeric_col(c, sample[c])]
    time_cols      = [c for c in columns if _is_time_col(c)]
    category_cols  = [c for c in columns if _is_category_col(c)]
    non_numeric    = [c for c in columns if c not in numeric_cols]

    # Exactly 2 columns, one label one value
    if len(columns) == 2 and len(numeric_cols) == 1 and len(non_numeric) == 1:
        return "pie" if len(rows) <= 8 else "bar"

    # Time series
    if time_cols and numeric_cols:
        return "line"

    # Category vs metric
    if category_cols and numeric_cols:
        return "bar"

    # Two numeric columns → scatter
    if len(numeric_cols) >= 2:
        return "scatter"

    # Fallback
    if len(columns) == 2:
        return "bar"

    return "none"


def build_chart_config(
    columns: list[str],
    rows: list[dict],
    chart_type: str,
) -> dict | None:
    """
    Build a chart_config dict that maps directly to Recharts props:

    {
      "type":       "bar" | "pie" | "line" | "scatter",
      "x_key":      "name_column",
      "y_key":      "value_column",    # bar / line
      "data_key":   "value_column",    # pie
      "name_key":   "label_column",    # pie
      "x_label":    "Category",
      "y_label":    "Revenue (₹)",
    }

    Returns None when chart_type is "none".
    """
    if chart_type == "none" or not rows or len(columns) < 2:
        return None

    sample = {col: [r.get(col) for r in rows[:5]] for col in columns}
    numeric_cols  = [c for c in columns if _is_numeric_col(c, sample[c])]
    non_numeric   = [c for c in columns if c not in numeric_cols]
    time_cols     = [c for c in columns if _is_time_col(c)]

    def pretty(col: str) -> str:
        return col.replace("_", " ").title()

    if chart_type == "pie":
        label_col = non_numeric[0] if non_numeric else columns[0]
        value_col = numeric_cols[0] if numeric_cols else columns[1]
        return {
            "type":      "pie",
            "name_key":  label_col,
            "data_key":  value_col,
            "x_label":   pretty(label_col),
            "y_label":   pretty(value_col),
        }

    if chart_type in ("bar", "line"):
        if time_cols:
            x_col = time_cols[0]
        elif non_numeric:
            x_col = non_numeric[0]
        else:
            x_col = columns[0]
        y_col = numeric_cols[0] if numeric_cols else columns[1]
        return {
            "type":    chart_type,
            "x_key":   x_col,
            "y_key":   y_col,
            "x_label": pretty(x_col),
            "y_label": pretty(y_col),
        }

    if chart_type == "scatter":
        return {
            "type":    "scatter",
            "x_key":   numeric_cols[0],
            "y_key":   numeric_cols[1],
            "x_label": pretty(numeric_cols[0]),
            "y_label": pretty(numeric_cols[1]),
        }

    return None


# ── Row normalisation ─────────────────────────────────────────────────────────

def _round_floats(value: Any, decimals: int = 2) -> Any:
    """Recursively round floats inside dicts/lists."""
    if isinstance(value, float):
        return round(value, decimals)
    return value


def format_rows(rows: list[dict]) -> list[dict]:
    """Round all float values to 2 decimal places for clean JSON output."""
    return [
        {k: _round_floats(v) for k, v in row.items()}
        for row in rows
    ]


def pretty_column_names(columns: list[str]) -> list[dict]:
    """
    Return a list of {key, label} dicts:
      key   → original column name (used for dict lookups)
      label → human-readable display name ("total_revenue" → "Total Revenue")
    """
    return [
        {"key": col, "label": col.replace("_", " ").title()}
        for col in columns
    ]


# ── Main entry point ──────────────────────────────────────────────────────────

def format_result(columns: list[str], rows: list[dict]) -> dict:
    """
    Takes raw columns + rows from run_query() and returns a fully enriched dict:

    {
      "columns":      [{"key": "name", "label": "Name"}, ...],
      "rows":         [...],          # floats rounded
      "row_count":    42,
      "chart_type":   "bar",
      "chart_config": { ... },        # None if not chartable
    }
    """
    clean_rows   = format_rows(rows)
    chart_type   = infer_chart_type(columns, clean_rows)
    chart_config = build_chart_config(columns, clean_rows, chart_type)
    col_meta     = pretty_column_names(columns)

    return {
        "columns":      col_meta,
        "rows":         clean_rows,
        "row_count":    len(clean_rows),
        "chart_type":   chart_type,
        "chart_config": chart_config,
    }
